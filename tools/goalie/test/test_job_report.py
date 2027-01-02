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
        code = (job.main if argv[0] != "system" else __import__("goalie").main)(list(argv))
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
        self.assertEqual(call("system", "targets", "add", "--dir", str(self.hub), "--to", str(self.dest), "--name", "app")[0], 0)
        self.one_message()   # 1 通で渡す形の報告（1 手ずつの報告は test_job_step）

    def one_message(self, name="app"):
        data = json.loads((self.box / job.TARGETS).read_text(encoding="utf-8"))
        data["targets"][name]["steps"] = False
        (self.box / job.TARGETS).write_text(json.dumps(data), encoding="utf-8")

    # ---- 準備

    def hand(self, prompt="README を直す", **kwargs):
        """依頼を置いて next を呼び、振り分けの出力と目印（振る・終える）を返す。"""
        job_id = job.submit(self.box, prompt, to=str(self.dest), **kwargs)
        code, out, err = call("next", "--dir", str(self.hub))
        self.assertEqual(code, 0, err)
        tickets = TICKET.findall(out)
        return job_id, out, tickets

    def report(self, ticket, *extra):
        record = report_ticket.lookup(self.box, ticket)
        if record and record["kind"] == "dispatch" and not record["receipt"]:
            answer = report_ticket.answer_file(self.box, record["job_id"], ticket)
            if not answer.exists():
                self.answer(record["job_id"], ticket, "OK\n")   # ハブがセッションを起こせた
        return self.send(ticket, *extra)

    def send(self, ticket, *extra):
        """ファイルを補わずに、コマンドだけを実行する。"""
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

    def test_one_message_and_legacy_finish_read_windows_reports(self):
        report = "調査結果：日本語の報告です。"
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                job_id, out, (dispatch, finish) = self.hand()
                self.assertIn(job.REPORT_ENCODING, out)
                self.assertEqual(self.report(dispatch)[0], 0)
                path = self.answer(job_id, finish, "")
                path.write_bytes((("" if legacy else "OK\r\n") + report + "\r\n").encode("cp932"))
                if legacy:
                    code, out, err = call("finish", "--dir", str(self.hub), "--id", job_id,
                                          "--status", "ok", "--report-file", str(path))
                else:
                    code, out, err = self.report(finish)
                self.assertEqual(code, 0, err + out)
                self.assertEqual(self.result(job_id), ("ok", report))

    def test_dangling_lock_does_not_create_target(self):
        job_id = self.hand()[0]
        lock = self.box / report_ticket.DIR / f"{job_id}.lock"
        lock.unlink(missing_ok=True)
        target = self.hub / "outside"
        try:
            lock.symlink_to(target)
        except OSError as error:
            self.skipTest(str(error))
        with self.assertRaises(OSError):
            report_ticket.issue(self.box, job_id, "finish")
        self.assertFalse(target.exists())

    def test_missing_ticket_under_lock_is_not_applied(self):
        _, _, tickets = self.hand()
        ticket = tickets[-1]
        record = report_ticket.lookup(self.box, ticket)
        with patch.object(report_ticket, "lookup", side_effect=[record, None]):
            with self.assertRaises(report_ticket.Refused):
                report_ticket.accept(self.box, ticket, "OK", parse=str,
                                     apply=lambda _: self.fail("消えた目印で処理した"), applied=lambda _: False)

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
        # 同じ目印を送り直しても動かさず、前の受領と次の操作だけを返す。
        code, out, err = self.report(dispatch)
        self.assertEqual(code, 0, err)
        self.assertEqual(out.splitlines()[0], f"受領済み（再送・状態変更なし）: {job_id} を振り先に引き渡しました。")
        self.assertRegex(out.splitlines()[1], r"^次の操作: .* next --dir ")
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
        self.assertIn("受領済み（再送・状態変更なし）", out)
        self.assertIn("次の操作: なし", out)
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
        newer = report_ticket.issue(self.box, job_id, "dispatch", body="README を直す")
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
                                     apply=job._apply_finish(self.box, job_id, "", finish)[0],
                                     applied=job._apply_finish(self.box, job_id, "", finish)[1])))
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
        # その後の送り直しは同じ受領（状態は変えない）。
        code, out, _ = self.report(dispatch)
        self.assertEqual(code, 0)
        self.assertIn("受領済み（再送・状態変更なし）", out)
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

    def test_replay_of_a_dispatch_receipt_does_not_take_the_next_job(self):
        """くもじろうの再現 1: 受領の後の送り直しで、別の依頼を取ったり新しい目印を出したりしない。"""
        job_id, _, (dispatch, _finish) = self.hand()
        self.assertEqual(self.report(dispatch)[0], 0)
        other = self.hub / "other"
        other.mkdir()
        self.assertEqual(call("system", "targets", "add", "--dir", str(self.hub), "--to", str(other), "--name", "other")[0], 0)
        second = job.submit(self.box, "別の依頼", to=str(other))
        tickets_before = sorted((self.box / report_ticket.DIR).glob("t*.json"))
        code, out, err = self.report(dispatch, "--until", "100", "--chunk", "0", "--stale", "60")
        self.assertEqual(code, 0, err)
        self.assertIn("受領済み（再送・状態変更なし）", out)
        self.assertIn("次の操作:", out)
        self.assertIn("--until 100", out)
        self.assertNotIn("--ticket", out)
        self.assertTrue((self.box / "pending" / f"{second}.md").exists())
        self.assertFalse((self.box / "running" / f"{second}.md").exists())
        self.assertEqual(sorted((self.box / report_ticket.DIR).glob("t*.json")), tickets_before)

    def test_old_attempt_report_is_refused_even_with_the_same_text(self):
        """くもじろうの再現 2: 本文が同じでも、前の試行の目印では結果を確定しない。"""
        job_id, _, (dispatch, finish) = self.hand()
        self.report(dispatch)
        path = self.box / "dispatched" / f"{job_id}.md"
        meta, body = job.split_meta(path.read_text(encoding="utf-8"))
        meta["attempt"] = 2
        path.write_text(job.meta_line(meta) + body, encoding="utf-8")
        self.answer(job_id, finish, "OK\nold report\n")
        code, _, err = self.report(finish)
        self.assertEqual(code, job.EXIT_USAGE)
        self.assertIn("前の試行の報告", err)
        self.assertFalse((self.box / "results" / f"{job_id}.md").exists())

    def test_resume_does_not_trust_a_state_another_path_changed(self):
        """再開のとき、状態が変わっていても、この目印の処理の印が無ければ受領にしない。"""
        job_id, _, (dispatch, finish) = self.hand()
        self.report(dispatch)
        self.answer(job_id, finish, "OK\n新\n")
        with patch.object(job, "_stamp", side_effect=RuntimeError("止まった")):
            with self.assertRaises(RuntimeError):
                self.report(finish)
        self.assertIsNotNone(report_ticket.lookup(self.box, finish)["pending"])
        # 旧のコマンドが先に結果を書いた（この目印の印は無い）。
        self.assertEqual(call("finish", "--dir", str(self.hub), "--id", job_id, "--status", "ok", "--note", "旧")[0], 0)
        code, out, _ = self.report(finish)
        self.assertEqual(code, 0)
        self.assertNotEqual(self.receipt(finish)["status"], "resumed")
        self.assertIn("既に書かれています", out)
        self.assertEqual(self.result(job_id), ("ok", "旧"))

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

    def test_dispatch_without_a_launch_record_is_refused_without_waiting(self):
        """セッションを起こさず次のコマンドだけ実行しても、引き渡し済みにせず、次の依頼も待たない。"""
        job_id, out, (dispatch, _finish) = self.hand()
        hub_part = out.split("--- 渡す依頼 ---", 1)[0]
        self.assertLess(hub_part.index("create_session"), hub_part.index(f"{job_id}.{dispatch}.md"))
        self.assertLess(hub_part.index(f"{job_id}.{dispatch}.md"), hub_part.index(f"--ticket {dispatch}"))
        with patch.object(job, "print_next") as waiting:
            code, out, _ = self.send(dispatch, "--until", "9999999999", "--chunk", "3000")
        waiting.assert_not_called()
        self.assertEqual(code, job.EXIT_USAGE)
        self.assertIn("セッションを起動した記録がありません", out)
        self.assertIn("create_session", out)
        self.assertTrue((self.box / "running" / f"{job_id}.md").exists())
        self.assertFalse((self.box / "dispatched" / f"{job_id}.md").exists())
        self.answer(job_id, dispatch, "OK\n")
        self.assertEqual(self.send(dispatch)[0], 0)
        self.assertTrue((self.box / "dispatched" / f"{job_id}.md").exists())

    def test_dispatch_never_launched_fails_and_frees_the_folder(self):
        job_id, _, (dispatch, _finish) = self.hand()
        for _ in range(report_ticket.FORMAT_FIXES):
            self.assertEqual(self.send(dispatch)[0], job.EXIT_USAGE)
        self.assertEqual(self.send(dispatch)[0], 0)
        status, report = self.result(job_id)
        self.assertEqual(status, "failed")
        self.assertIn("セッションを起動した記録がありません", report)

    def test_dispatch_give_up_keeps_a_worker_that_already_started(self):
        job_id = job.submit(self.box, "ハブで作業する", stage="candidate_generation")
        out = call("next", "--dir", str(self.hub))[1]
        dispatch, _finish = TICKET.findall(out)
        self.assertEqual(call("start", "--dir", str(self.hub), "--id", job_id)[0], 0)
        for _ in range(report_ticket.FORMAT_FIXES):
            self.assertEqual(self.send(dispatch)[0], job.EXIT_USAGE)
        self.assertEqual(self.send(dispatch)[0], 0)
        self.assertTrue((self.box / "dispatched" / f"{job_id}.md").exists())
        self.assertFalse((self.box / "results" / f"{job_id}.md").exists())

    def test_dispatch_explicit_failure_does_not_end_started_worker(self):
        job_id = job.submit(self.box, "ハブで作業する", stage="candidate_generation")
        dispatch, _finish = TICKET.findall(call("next", "--dir", str(self.hub))[1])
        self.assertEqual(call("start", "--dir", str(self.hub), "--id", job_id)[0], 0)
        self.answer(job_id, dispatch, "FAILED\n応答がありません\n")
        code, out, _ = self.send(dispatch)
        self.assertEqual(code, job.EXIT_USAGE)
        self.assertIn("既に開始", out)
        self.assertIsNone(self.receipt(dispatch))
        self.assertTrue((self.box / "running" / f"{job_id}.md").exists())
        self.assertFalse((self.box / "results" / f"{job_id}.md").exists())
        self.assertNotIn("dispatch", job.job_meta(self.box, "running", job_id).get("applied", {}))
        self.answer(job_id, dispatch, "OK\n")
        self.assertEqual(self.send(dispatch)[0], 0)
        self.assertTrue((self.box / "dispatched" / f"{job_id}.md").exists())

    def test_dispatch_failure_rechecks_worker_at_result_write(self):
        job_id = job.submit(self.box, "ハブで作業する", stage="candidate_generation")
        dispatch, _finish = TICKET.findall(call("next", "--dir", str(self.hub))[1])
        self.answer(job_id, dispatch, "FAILED\n応答がありません\n")
        original = job._write_result

        def start_before_write(*args, **kwargs):
            self.assertEqual(call("start", "--dir", str(self.hub), "--id", job_id)[0], 0)
            return original(*args, **kwargs)

        with patch.object(job, "_write_result", side_effect=start_before_write):
            self.assertEqual(self.send(dispatch)[0], job.EXIT_USAGE)
        self.assertTrue(job.job_meta(self.box, "running", job_id)["worker_started"])
        self.assertFalse((self.box / "results" / f"{job_id}.md").exists())
        self.assertIsNone(self.receipt(dispatch))

    def test_legacy_dispatch_failed_does_not_end_started_worker(self):
        job_id = job.submit(self.box, "ハブで作業する", stage="candidate_generation")
        call("next", "--dir", str(self.hub))
        self.assertEqual(call("start", "--dir", str(self.hub), "--id", job_id)[0], 0)
        code, _, err = call("dispatched", "--dir", str(self.hub), "--id", job_id, "--failed", "応答がありません")
        self.assertEqual(code, job.EXIT_USAGE)
        self.assertIn("既に開始", err)
        self.assertTrue((self.box / "running" / f"{job_id}.md").exists())
        self.assertFalse((self.box / "results" / f"{job_id}.md").exists())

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
