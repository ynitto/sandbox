"""job report: 報告の目印（チケット）と受領。

受け入れの順（2026-12-24 にくもじろう・もふおと合意）:
1. 同じ目印・同じ内容は前の受領、違う内容は conflict。古い目印は断る。
2. 同時の報告と、途中で止まった後の再開。状態と受領は両方あるか、どちらも無いか。状態の変化は 1 回だけ。
3. 書式の直しの上限（3 回目だけ失敗で終える）。
4. 通常の宛先・1 手ずつの宛先・ステートマシンの依頼を通しで流す。
"""

from __future__ import annotations

import contextlib
import io
import json
import re
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import report_ticket  # noqa: E402
import runner as job  # noqa: E402

TICKET = re.compile(r"--ticket (t[0-9a-f]{16})")


def call(*argv: str) -> "tuple[int, str, str]":
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = job.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class ReportTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.hub, self.dest = root / "hub", root / "app"
        for folder in (self.hub, self.dest):
            folder.mkdir()
        self.box = self.hub / job.BOX_NAME
        self.assertEqual(call("target", "add", "--dir", str(self.hub), "--to", str(self.dest), "--name", "app")[0], 0)

    # ---- 準備

    def hand(self, prompt="README を直す", **kwargs):
        """依頼を置いて next を呼び、振り分けの出力と目印（振る・終える）を返す。"""
        job_id = job.submit(self.box, prompt, to=str(self.dest), **kwargs)
        code, out, err = call("next", "--dir", str(self.hub))
        self.assertEqual(code, 0, err)
        tickets = TICKET.findall(out)
        return job_id, out, tickets

    def report(self, ticket, *extra):
        return call("report", "--dir", str(self.hub), "--ticket", ticket, *extra)

    def answer(self, job_id, ticket, text):
        path = report_ticket.answer_file(self.box, job_id, ticket)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def result(self, job_id):
        return job.parse_result((self.box / "results" / f"{job_id}.md").read_text(encoding="utf-8"))

    def receipt(self, ticket):
        return report_ticket.lookup(self.box, ticket)["receipt"]

    # ---- 1. 重複・古い目印

    def test_next_hands_two_tickets_and_the_dispatch_report_moves_the_job_once(self):
        job_id, out, tickets = self.hand()
        self.assertEqual(len(tickets), 2)
        dispatch, finish = tickets
        self.assertNotIn(" dispatched --dir", out)
        self.assertNotIn(" finish --dir", out)
        code, out, err = self.report(dispatch)
        self.assertEqual((code, out), (0, "なし\n"), err)
        self.assertTrue((self.box / "dispatched" / f"{job_id}.md").exists())
        self.assertEqual(self.receipt(dispatch)["status"], "dispatched")
        # 同じ目印を送り直しても動かさず、前の受領を返す（次の依頼を出すだけ）。
        code, out, err = self.report(dispatch)
        self.assertEqual((code, out), (0, "なし\n"), err)
        self.assertEqual(self.receipt(dispatch)["status"], "dispatched")

    def test_same_content_returns_the_receipt_and_other_content_is_a_conflict(self):
        job_id, _, (dispatch, finish) = self.hand()
        self.report(dispatch)
        self.answer(job_id, finish, "OK\n直しました\n")
        code, out, err = self.report(finish)
        self.assertEqual(code, 0, err)
        self.assertIn("終わりを記録しました", out)
        first = (self.box / "results" / f"{job_id}.md").read_bytes()
        # 受領の後はファイルが消える。ファイル無しの送り直しは前の受領。
        self.assertFalse(report_ticket.answer_file(self.box, job_id, finish).exists())
        code, out, _ = self.report(finish)
        self.assertEqual(code, 0)
        self.assertIn("終わりを記録しました", out)
        # 同じ内容を書き直して送っても前の受領。
        self.answer(job_id, finish, "OK\n直しました\n")
        self.assertEqual(self.report(finish)[0], 0)
        # 違う内容は conflict。結果は変えない。
        self.answer(job_id, finish, "FAILED\n別の報告\n")
        code, _, err = self.report(finish)
        self.assertEqual(code, job.EXIT_USAGE)
        self.assertIn("別の内容で受け付け済み", err)
        self.assertEqual((self.box / "results" / f"{job_id}.md").read_bytes(), first)

    def test_a_superseded_ticket_is_refused(self):
        job_id, _, (dispatch, finish) = self.hand()
        newer = report_ticket.issue(self.box, job_id, "dispatch", body="README を直す", attempt=2)
        code, _, err = self.report(dispatch)
        self.assertEqual(code, job.EXIT_USAGE)
        self.assertIn("古くなっています", err)
        self.assertTrue((self.box / "running" / f"{job_id}.md").exists())
        self.assertEqual(self.report(newer)[0], 0)

    def test_a_ticket_for_changed_job_text_is_refused(self):
        job_id, _, (dispatch, _finish) = self.hand()
        path = self.box / "running" / f"{job_id}.md"
        meta, body = job.split_meta(path.read_text(encoding="utf-8"))
        path.write_text(job.meta_line(meta) + "別の依頼\n", encoding="utf-8")
        code, _, err = self.report(dispatch)
        self.assertEqual(code, job.EXIT_USAGE)
        self.assertIn("依頼の中身が変わっています", err)

    def test_unknown_or_malformed_tickets_are_refused(self):
        self.hand()
        for ticket in ("t0000000000000000", "../x", "dispatched"):
            with self.subTest(ticket=ticket):
                code, _, err = self.report(ticket)
                self.assertEqual(code, job.EXIT_USAGE)
                self.assertIn("知りません", err)

    def test_old_commands_cannot_be_overwritten_by_a_later_report(self):
        job_id, _, (dispatch, finish) = self.hand()
        self.report(dispatch)
        self.assertEqual(call("finish", "--dir", str(self.hub), "--id", job_id, "--status", "ok", "--note", "旧")[0], 0)
        self.answer(job_id, finish, "FAILED\n新\n")
        code, out, _ = self.report(finish)
        self.assertEqual(code, 0)
        self.assertIn("既に書かれています", out)
        self.assertEqual(self.result(job_id), ("ok", "旧"))

    # ---- 2. 同時の報告と途中停止からの再開

    def test_concurrent_reports_apply_once_and_share_one_receipt(self):
        job_id, _, (dispatch, finish) = self.hand()
        self.report(dispatch)
        self.answer(job_id, finish, "OK\n同時\n")
        calls = []
        original = job._write_result

        def counted(*args, **kwargs):
            written = original(*args, **kwargs)
            if written:
                calls.append(args[1])
            return written

        results = []
        with patch.object(job, "_write_result", side_effect=counted):
            threads = [threading.Thread(target=lambda: results.append(
                report_ticket.accept(self.box, finish, "OK\n同時\n", parse=job._parse_finish,
                                     apply=job._apply_finish(self.box, job_id, "")[0],
                                     applied=job._apply_finish(self.box, job_id, "")[1])))
                       for _ in range(4)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual(len(results), 4)
        self.assertEqual(sum(not receipt["replay"] for receipt in results), 1)
        self.assertEqual({receipt["digest"] for receipt in results}, {report_ticket.digest("OK\n同時\n")})
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.result(job_id), ("ok", "同時"))

    def assert_invariant(self, job_id, ticket, moved):
        """状態と受領は両方あるか、どちらも無いか。"""
        record = report_ticket.lookup(self.box, ticket)
        self.assertEqual(moved(), record["receipt"] is not None, record)

    def test_stop_after_the_state_change_and_before_the_receipt_resumes_without_moving_again(self):
        job_id, _, (dispatch, _finish) = self.hand()
        running = self.box / "running" / f"{job_id}.md"
        with patch.object(report_ticket, "_save_receipt", side_effect=RuntimeError("止まった")):
            with self.assertRaises(RuntimeError):
                self.report(dispatch)
        record = report_ticket.lookup(self.box, dispatch)
        self.assertIsNotNone(record["pending"])
        self.assertIsNone(record["receipt"])
        self.assertFalse(running.exists())
        # 新しいインスタンスで同じ目印を送り直す。状態は動かし直さず、受領だけを書く。
        with patch.object(job, "write_job_mark") as mark:
            code, out, err = self.report(dispatch)
        self.assertEqual((code, out), (0, "なし\n"), err)
        mark.assert_not_called()
        self.assertEqual(self.receipt(dispatch)["status"], "resumed")
        self.assert_invariant(job_id, dispatch, lambda: not running.exists())
        # その後の送り直しは同じ受領。
        self.assertEqual(self.report(dispatch)[0], 0)
        self.assertEqual(self.receipt(dispatch)["status"], "resumed")

    def test_stop_before_the_state_change_applies_once_on_resume(self):
        job_id, _, (dispatch, finish) = self.hand()
        self.report(dispatch)
        self.answer(job_id, finish, "OK\n前\n")
        with patch.object(job, "_write_result", side_effect=RuntimeError("止まった")):
            with self.assertRaises(RuntimeError):
                self.report(finish)
        record = report_ticket.lookup(self.box, finish)
        self.assertIsNotNone(record["pending"])
        self.assertFalse((self.box / "results" / f"{job_id}.md").exists())
        self.assert_invariant(job_id, finish, lambda: (self.box / "results" / f"{job_id}.md").exists())
        code, out, err = self.report(finish)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.result(job_id), ("ok", "前"))
        self.assert_invariant(job_id, finish, lambda: (self.box / "results" / f"{job_id}.md").exists())
        # 処理中に別の内容で送り直すと conflict（前の内容で送り直す）。

    def test_different_content_while_pending_is_a_conflict(self):
        job_id, _, (dispatch, finish) = self.hand()
        self.report(dispatch)
        self.answer(job_id, finish, "OK\n前\n")
        with patch.object(job, "_write_result", side_effect=RuntimeError("止まった")):
            with self.assertRaises(RuntimeError):
                self.report(finish)
        self.answer(job_id, finish, "OK\n後\n")
        code, _, err = self.report(finish)
        self.assertEqual(code, job.EXIT_USAGE)
        self.assertIn("別の内容で処理中", err)
        self.answer(job_id, finish, "OK\n前\n")
        self.assertEqual(self.report(finish)[0], 0)
        self.assertEqual(self.result(job_id), ("ok", "前"))

    # ---- 3. 書式の直しの上限

    def test_format_errors_are_fixed_twice_and_the_third_fails_the_job(self):
        job_id, _, (dispatch, finish) = self.hand()
        self.report(dispatch)
        for count in (1, 2):
            with self.subTest(count=count):
                self.answer(job_id, finish, f"できました {count}\n")
                code, out, _ = self.report(finish)
                self.assertEqual(code, job.EXIT_USAGE)
                self.assertIn("1 行目は OK か FAILED", out)
                self.assertIn(f"直し {count}/2 回目", out)
                self.assertTrue((self.box / "dispatched" / f"{job_id}.md").exists())
        self.answer(job_id, finish, "できました 3\n")
        code, out, err = self.report(finish)
        self.assertEqual(code, 0, err)
        status, report = self.result(job_id)
        self.assertEqual(status, "failed")
        self.assertIn("報告の書式が直りませんでした", report)
        # 失敗の後に送り直しても、もう一度は実行しない。
        self.assertEqual(self.report(finish)[0], 0)
        self.assertEqual(self.result(job_id)[0], "failed")

    def test_a_fixed_report_after_one_format_error_is_accepted(self):
        job_id, _, (dispatch, finish) = self.hand()
        self.report(dispatch)
        self.answer(job_id, finish, "OK\n成果物: relative.txt\n")
        code, out, _ = self.report(finish)
        self.assertEqual(code, job.EXIT_USAGE)
        self.assertIn("絶対パス", out)
        artifact = self.dest / "result.txt"
        artifact.write_text("x", encoding="utf-8")
        self.answer(job_id, finish, f"OK\n書きました\n成果物: {artifact}\n")
        self.assertEqual(self.report(finish)[0], 0)
        manifest = json.loads(job.artifact_manifest(self.box, job_id).read_text(encoding="utf-8"))
        self.assertEqual(manifest["artifacts"], [artifact.resolve().as_posix()])

    def test_dispatch_failure_is_reported_with_a_file(self):
        job_id, _, (dispatch, _finish) = self.hand()
        self.answer(job_id, dispatch, "FAILED\nアプリが起動しない\n")
        self.assertEqual(self.report(dispatch)[0], 0)
        self.assertEqual(self.result(job_id), ("failed", "振り先でセッションを起こせませんでした: アプリが起動しない"))

    # ---- 4. 通しの流れ

    def test_steps_destination_reports_the_dispatch_and_keeps_step(self):
        data = json.loads((self.box / job.TARGETS).read_text(encoding="utf-8"))
        data["targets"]["app"]["steps"] = {}
        (self.box / job.TARGETS).write_text(json.dumps(data), encoding="utf-8")
        job_id, out, tickets = self.hand()
        self.assertEqual(len(tickets), 1)
        self.assertIn("step --dir", out.split("--- 渡す依頼 ---", 1)[1])
        self.assertEqual(self.report(tickets[0])[0], 0)
        self.assertTrue((self.box / "dispatched" / f"{job_id}.md").exists())

    def test_statemachine_job_finishes_through_report(self):
        job_id, out, (dispatch, finish) = self.hand(machine="monthly")
        self.assertIn("statemachine-use", out)
        self.report(dispatch)
        self.answer(job_id, finish, "OK\nマシン monthly を実行しました\n")
        self.assertEqual(self.report(finish)[0], 0)
        self.assertEqual(self.result(job_id), ("ok", "マシン monthly を実行しました"))

    def test_choosing_a_destination_is_reported_with_a_file(self):
        job_id = job.submit(self.box, "どこかで直す", to=job.AUTO,
                            choices={"default": "app", "choices": {"app": {"dir": str(self.dest)}}})
        code, out, _ = call("next", "--dir", str(self.hub))
        self.assertIn("振り先を選ぶ", out)
        (route,) = TICKET.findall(out)
        self.answer(job_id, route, "app\nアプリの依頼だから\n")
        code, out, err = self.report(route)
        self.assertEqual(code, 0, err)
        # 振り先が決まって待ち行列に戻り、同じ出力で振り分けの指示が出る。
        self.assertIn(f"ローカルフォルダ {self.dest}", out)
        self.assertEqual(len(TICKET.findall(out)), 2)
        self.assertEqual(self.receipt(route)["status"], "routed")
        self.answer(job_id, route, "app\nアプリの依頼だから\n")
        self.assertEqual(self.report(route)[0], 0)   # 送り直しは前の受領


if __name__ == "__main__":
    unittest.main()
