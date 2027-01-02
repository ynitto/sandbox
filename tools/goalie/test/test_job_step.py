"""job step: 振り先のセッションに 1 手ずつ渡し、決まった CLI は runner が実行する。"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import report_ticket  # noqa: E402
import runner as job  # noqa: E402
from registration import register  # noqa: E402

FAKE_SKILLS = {
    "persona-use/scripts/load_persona.py": "print('好み: 短く答える')\n",
    "ltm-use/scripts/recall_memory.py": "import sys\nprint('記憶:', ' '.join(sys.argv[1:]))\n",
    "ltm-use/scripts/save_memory.py": (
        "import json, sys, pathlib\n"
        "pathlib.Path(__file__).with_name('saved.json').write_text(json.dumps(sys.argv[1:]), encoding='utf-8')\n"
        "print('保存しました')\n"),
    "persona-use/scripts/update_persona.py": "import sys\nprint('[SKIP] persona_home が未設定です', file=sys.stderr)\n",
}


def call(*argv: str) -> "tuple[int, str, str]":
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = (job.main if argv[0] != "system" else __import__("goalie").main)(list(argv))
    return code, out.getvalue(), err.getvalue()


class StepTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.hub, self.dest, self.home = root / "hub", root / "app", root / "copilot"
        for folder in (self.hub, self.dest):
            folder.mkdir()
        for name, text in FAKE_SKILLS.items():
            (self.home / "skills" / name).parent.mkdir(parents=True, exist_ok=True)
            (self.home / "skills" / name).write_text(text, encoding="utf-8")
        patcher = patch.object(job, "skill_home", lambda box: self.home)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.box = self.hub / job.BOX_NAME
        self.checks = root / "checks"   # 検査のスクリプトは宛先（LLM の作業先）の外に置く
        self.checks.mkdir()
        self.assertEqual(call("system", "targets", "add", "--dir", str(self.hub), "--to", str(self.dest), "--name", "app")[0], 0)
        self.configure({})

    def configure(self, steps, name="app"):
        data = json.loads((self.box / job.TARGETS).read_text(encoding="utf-8"))
        if steps is None:
            data["targets"][name].pop("steps", None)
        else:
            data["targets"][name]["steps"] = steps
        (self.box / job.TARGETS).write_text(json.dumps(data), encoding="utf-8")
        if isinstance(steps, dict) and steps.get("check"):
            register(self.hub, "steps:")   # ウィザードの「検査・設定コマンドを承認・登録する」と同じ明示登録（検査は登録した版だけ動く）

    def script(self, name: str, body: str) -> str:
        path = self.checks / name
        path.write_text(body, encoding="utf-8")
        return str(path)

    def hand(self, **meta) -> "tuple[str, str]":
        job_id = job.submit(self.box, "README を直す", to=str(self.dest), **meta)
        text = call("next", "--dir", str(self.hub))[1]
        self.assertEqual(call("dispatched", "--dir", str(self.hub), "--id", job_id)[0], 0)
        return job_id, text

    def step(self, job_id: str, at: int, *extra: str) -> "tuple[int, str, str]":
        return call("step", "--dir", str(self.hub), "--id", job_id, "--at", str(at), *extra)

    def write(self, job_id: str, kind: str, text: str) -> None:
        """今の手（作業か記録）の報告を、目印ごとの答えのファイルに書く。"""
        data = self.state(job_id)
        self.assertIn(data["at"], (2,) if kind == "work" else (3, 4))
        self.answer(job_id).write_text(text, encoding="utf-8")

    def answer(self, job_id: str) -> Path:
        return report_ticket.answer_file(self.box, job_id, self.state(job_id)["ticket"])

    def report(self, job_id: str, *extra: str, ticket: str = "") -> "tuple[int, str, str]":
        return call("report", "--dir", str(self.hub), "--ticket", ticket or self.state(job_id)["ticket"], *extra)

    def state(self, job_id: str) -> dict:
        return json.loads((self.box / "steps" / f"{job_id}.json").read_text(encoding="utf-8"))

    def result(self, job_id: str) -> str:
        return (self.box / "results" / f"{job_id}.md").read_text(encoding="utf-8")

    def test_report_windows_encodings_preserve_work_and_result(self):
        # Windows PowerShell 5.1 の Set-Content (CP932) と Out-File (UTF-16 BOM)、
        # PowerShell 7/エディタの UTF-8。改行も Windows の CRLF にする。
        report = "調査結果：日本語の報告です。"
        for encoding in ("cp932", "utf-16", "utf-8-sig", "utf-8"):
            with self.subTest(encoding=encoding):
                job_id, _ = self.hand()
                code, out, err = self.step(job_id, 1, "--words", "調査")
                self.assertEqual(code, 0, err)
                self.assertIn(job.REPORT_ENCODING, out)
                self.answer(job_id).write_bytes(("OK\r\n" + report + "\r\n").encode(encoding))
                ticket = self.state(job_id)["ticket"]
                code, out, err = self.report(job_id)
                self.assertEqual(code, 0, err + out)
                self.assertEqual(self.state(job_id)["work"], report)
                # 同じ内容を別の文字コードで送り直しても受領は同じ。
                report_ticket.answer_file(self.box, job_id, ticket).write_bytes(
                    ("OK\n" + report + "\n").encode("utf-8"))
                code, out, err = self.report(job_id, ticket=ticket)
                self.assertEqual(code, 0, err + out)
                self.assertIn("受領済み", out)
                self.answer(job_id).write_bytes("なし\r\n".encode(encoding))
                code, out, err = self.report(job_id)
                self.assertEqual(code, 0, err + out)
                self.assertIn(report, self.result(job_id))

    def test_report_invalid_encoding_keeps_ticket_and_file(self):
        job_id, _ = self.hand()
        self.assertEqual(self.step(job_id, 1, "--words", "調査")[0], 0)
        before = self.state(job_id)
        answer = self.answer(job_id)
        for raw in (b"OK\n\x81", b"\xef\xbb\xbfOK\n\x81", b"\xff\xfeO"):
            with self.subTest(raw=raw):
                answer.write_bytes(raw)
                code, out, err = self.report(job_id)
                self.assertNotEqual(code, 0, out)
                self.assertIn("文字コード", err)
                self.assertEqual(answer.read_bytes(), raw)
                self.assertEqual(self.state(job_id), before)
                self.assertIsNone(report_ticket.lookup(self.box, before["ticket"])["receipt"])
        answer.write_bytes("OK\n修正した報告\n".encode("utf-8"))
        self.assertEqual(self.report(job_id)[0], 0)
        self.assertEqual(self.state(job_id)["work"], "修正した報告")

    def test_dangling_lock_does_not_create_target(self):
        job_id = self.hand()[0]
        lock = self.box / job.STEPS_DIR / f"{job_id}.lock"
        lock.unlink(missing_ok=True)
        target = self.hub / "outside"
        try:
            lock.symlink_to(target)
        except OSError as error:
            self.skipTest(str(error))
        self.assertEqual(self.step(job_id, 1, "--words", "test")[0], job.EXIT_FAILED)
        self.assertFalse(target.exists())

    def test_cancel_before_step_lock(self):
        job_id, _ = self.hand()
        original = job.result_export_lock

        def cancel_first(path, **kwargs):
            with patch.object(job, "result_export_lock", original):
                job.finish(self.box, job_id, "failed", "取消", state="dispatched")
            return original(path, **kwargs)

        with patch.object(job, "result_export_lock", cancel_first):
            code, out, _ = self.step(job_id, 1, "--words", "test")
        self.assertEqual(code, 0)
        self.assertIn("この依頼は終わりました", out)
        self.assertEqual(self.state(job_id)["at"], 1)

    def test_dispatch_hands_only_the_first_step(self):
        job_id, text = self.hand()
        handed = text.split("--- 渡す依頼 ---", 1)[1]
        self.assertIn(f"step --dir \"{self.hub}\" --id {job_id} --at 1 --words", handed)
        self.assertIn("この依頼は終わりました", handed)
        self.assertNotIn("finish --dir", handed)
        self.assertNotIn("persona-use", handed)
        self.assertIn("README を直す", handed)
        self.assertEqual(self.state(job_id)["at"], 1)

    def test_targets_with_steps_false_or_excluded_jobs_keep_the_old_text(self):
        self.configure(False)
        old, text = self.hand()
        self.assertIn("report --dir", text.split("--- 渡す依頼 ---", 1)[1])
        self.assertIn(job.REPORT_ALONE, text.split("--- 渡す依頼 ---", 1)[1])
        self.assertNotIn("step --dir", text)
        call("finish", "--dir", str(self.hub), "--id", old, "--status", "failed", "--note", "x")
        self.configure({})
        # マシンを指名した依頼は 1 ステートずつ渡す（test_machine_steps）。
        for meta in ({"stage": "candidate_generation"},):
            with self.subTest(meta=meta):
                job_id, text = self.hand(**meta)
                self.assertNotIn("step --dir", text)
                self.assertFalse((self.box / "steps" / f"{job_id}.json").exists())
                call("finish", "--dir", str(self.hub), "--id", job_id, "--status", "failed", "--note", "x")
        (self.dest / "state.json").write_text(json.dumps({"name": "目標"}), encoding="utf-8")
        (self.dest / "policy.json").write_text("{}", encoding="utf-8")
        _, text = self.hand()
        self.assertNotIn("step --dir", text)

    def test_proposal_job_is_told_to_run_the_report_alone(self):
        job_id = job.submit(self.box, "提案を書く", to=str(self.dest))
        self.assertEqual(job.claim_next(self.box), job_id)
        meta = job.job_meta(self.box, "running", job_id)
        with patch.object(job, "job_meta", lambda *_: {**meta, "capability": "propose"}), \
                patch.object(job, "start_steps", lambda *_a, **_k: None):
            text = job.job_text(self.box, job_id, job.self_command("python", self.hub, None), 0, 0, "python", hub=self.hub)
        self.assertIn("[2/2 報告]", text)
        self.assertIn(job.REPORT_ALONE, text)

    def test_four_steps_run_the_skills_and_finish_ok(self):
        self.configure({"check": [sys.executable, self.script("ok.py", "print('ok')\n")], "check_timeout_min": 1})
        job_id, _ = self.hand()
        code, out, _ = self.step(job_id, 1, "--words", "README 手順 -x")
        self.assertEqual(code, 0, out)
        self.assertIn("[2/3 実行]", out)
        self.assertIn("好み: 短く答える", out)
        self.assertIn(f"python \"{job.__file__}\" report --dir", out)
        self.assertIn("記憶: --no-track --limit 3 -- README 手順", out)
        self.assertIn("wiki-use: 検索未実施（未導入）", out)
        self.assertIn("「該当なし」とは扱いません", out)
        self.assertIn(str(self.answer(job_id)), out)
        self.assertEqual(out.rstrip("\n").splitlines()[-1].split(" --ticket ")[1], self.state(job_id)["ticket"])
        artifact = self.dest / "README.md"
        artifact.write_text("# 新しい README\n", encoding="utf-8")
        self.write(job_id, "work", f"OK\n見出しを直した\n成果物: {artifact}\n")
        code, out, _ = self.report(job_id)
        self.assertIn("[3/3 記録]", out)
        self.write(job_id, "record", "手順\nREADME の見出し\n見出しは名詞で終える\n本文の詳細\n")
        code, out, _ = self.report(job_id)
        self.assertEqual(code, 0, out)
        self.assertIn("この依頼は終わりました", out)
        result = self.result(job_id)
        self.assertTrue(result.startswith("status: ok"))
        for part in ("見出しを直した", "## 作業の記録", "検索: README 手順", "検査: 通過", "記録: ltm-use"):
            self.assertIn(part, result)
        self.assertNotIn("成果物:", result)
        saved = json.loads((self.home / "skills/ltm-use/scripts/saved.json").read_text(encoding="utf-8"))
        self.assertIn("README の見出し", saved)
        self.assertTrue(job.artifact_manifest(self.box, job_id).exists())
        self.assertEqual(list((self.box / "tmp").glob(f"{job_id}.*")), [])
        self.assertEqual(self.step(job_id, 4)[1], f"この依頼は終わりました（{job_id}）。このセッションはここで終わります。\n")

    def remember(self):
        """ID を表示する ltm-use に差し替える。--ids の呼び出しは used.log に残る。"""
        path = self.home / "skills/ltm-use/scripts/recall_memory.py"
        path.write_text(
            "import sys, pathlib\n"
            "if '--ids' in sys.argv:\n"
            "    with pathlib.Path(__file__).with_name('used.log').open('a', encoding='utf-8') as f:\n"
            "        f.write(' '.join(sys.argv[1:]) + '\\n')\n"
            "else:\n"
            "    print('[1] [home] 手順\\n    ID: mem-20261201-001\\n[2] [home] 別の手順\\n    ID: mem-20261201-002')\n",
            encoding="utf-8")
        return path.with_name("used.log")

    def finish_with(self, work: str) -> "tuple[str, str]":
        job_id, _ = self.hand()
        out = self.step(job_id, 1, "--words", "README")[1]
        self.write(job_id, "work", work)
        self.report(job_id)
        ticket = self.state(job_id)["ticket"]
        self.write(job_id, "record", "なし\n")
        self.assertEqual(self.report(job_id, ticket=ticket)[0], 0)
        self.report(job_id, ticket=ticket)   # 送り直し
        return out, self.result(job_id)

    def test_only_the_memories_reported_as_useful_are_tracked_once(self):
        used = self.remember()
        out, result = self.finish_with(
            "OK\n直した\n役に立った参考: mem-20261201-001、mem-20261201-001, mem-20991231-999\n")
        self.assertIn("役に立った参考: <ID>", out)
        self.assertEqual(used.read_text(encoding="utf-8").splitlines(),
                         ["--scope all --ids mem-20261201-001"])
        self.assertIn("参考: mem-20261201-001", result)
        self.assertNotIn("役に立った参考", result)
        self.assertNotIn("mem-20991231-999", result)

    def test_unreported_or_unknown_memories_are_not_tracked(self):
        used = self.remember()
        for line in ("", "役に立った参考: なし\n", "役に立った参考: --scope\n"):
            with self.subTest(line=line):
                _, result = self.finish_with("OK\n直した\n" + line)
                self.assertFalse(used.exists())
                self.assertNotIn("役に立った参考", result)

    def test_hub_work_never_tracks_memories(self):
        self.remember()
        for hub, expected in ((True, None), (False, ["mem-20261201-001", "mem-20261201-002"])):
            data = {"config": {"hub": hub}}
            self.assertEqual(job._do_search(self.box, data, "README"), "")
            self.assertEqual(data.get("memory_ids"), expected)

    def test_old_recall_output_without_ids_does_not_ask(self):
        out, _ = self.finish_with("OK\n直した\n")
        self.assertNotIn("役に立った参考", out)

    def test_repeating_or_jumping_does_not_skip_a_step(self):
        job_id, _ = self.hand()
        self.step(job_id, 1, "--words", "README")
        for at in (1, 3, 4):
            with self.subTest(at=at):
                code, out, _ = self.step(job_id, at, "--words", "ほか")
                self.assertEqual(code, 0)
                self.assertIn("[2/3 実行]", out)
                self.assertEqual(self.state(job_id)["at"], 2)
        self.assertEqual(self.state(job_id)["words"], ["README"])

    def test_missing_or_malformed_answers_repeat_the_step(self):
        job_id, _ = self.hand()
        out = self.step(job_id, 1)[1]
        self.assertIn("検索語がありません", out)
        self.assertIn("[1/3 検索]", out)
        self.step(job_id, 1, "--words", "README")
        self.assertEqual(self.step(job_id, 2)[1].splitlines()[0], "[2/3 実行] 依頼の作業をします。")   # 報告は report で
        out = self.report(job_id)[1]
        self.assertIn("1 行目は OK か FAILED にします（直し 1/2 回目）", out)   # ファイルが無い
        self.write(job_id, "work", "OK\nした\n成果物: relative.txt\n")
        self.assertIn("成果物は絶対パスで書きます（直し 2/2 回目）", self.report(job_id)[1])
        self.assertEqual(self.state(job_id)["at"], 2)
        self.write(job_id, "work", "完了しました\n")
        self.assertIn("[3/3 記録]", self.report(job_id)[1])   # 3 回目は失敗として先へ進む（二重に実行しない）
        self.assertEqual(self.state(job_id)["outcome"], "failed")
        self.write(job_id, "record", "手順\n題だけ\n")
        self.assertIn("要約", self.report(job_id)[1])
        self.assertEqual(self.state(job_id)["at"], 3)
        self.write(job_id, "record", "なし\n")
        self.assertIn("この依頼は終わりました", self.report(job_id)[1])
        self.assertIn("報告の書式が直りませんでした", self.result(job_id))

    def test_check_failures_retry_then_finish_failed(self):
        self.configure({"check": [sys.executable, self.script("boom.py", "import sys; print('E: boom'); sys.exit(1)\n")]})
        job_id, _ = self.hand()
        self.step(job_id, 1, "--words", "README")
        tickets = []
        for attempt in (1, 2):
            tickets.append(self.state(job_id)["ticket"])
            self.write(job_id, "work", "OK\nした\n")
            out = self.report(job_id)[1]
            self.assertIn("E: boom", out)
            self.assertIn(f"検査に落ちました（{attempt}/3 回）", out)
            self.assertIn("[2/3 実行]", out)
            self.assertNotEqual(self.state(job_id)["ticket"], tickets[-1])   # やり直しは新しい目印
        code, _, err = self.report(job_id, ticket=tickets[0])   # 前のやり直しの目印の送り直しは照会だけ
        self.assertEqual(code, 0)
        self.write(job_id, "work", "OK\nした\n")
        self.assertIn("[3/3 記録]", self.report(job_id)[1])
        self.write(job_id, "record", "なし\n")
        self.report(job_id)
        result = self.result(job_id)
        self.assertTrue(result.startswith("status: failed"))
        self.assertIn("検査: 不合格（3 回）", result)
        self.assertIn("記録: なし", result)

    def test_failed_work_skips_the_check_and_unsaved_persona_is_reported(self):
        self.configure({"check": [sys.executable, self.script("fail.py", "raise SystemExit(1)\n")]})
        job_id, _ = self.hand()
        self.step(job_id, 1, "--words", "README")
        self.write(job_id, "work", "FAILED\n権限がない\n")
        self.assertIn("[3/3 記録]", self.report(job_id)[1])
        self.write(job_id, "record", "利用者\n説明の好み\n短い説明を好む\n")
        self.report(job_id)
        result = self.result(job_id)
        self.assertTrue(result.startswith("status: failed"))
        self.assertIn("権限がない", result)
        self.assertIn("検査: 実行せず", result)
        self.assertIn("記録: persona-use に保存できませんでした", result)

    def test_no_check_is_written_in_the_record(self):
        job_id, _ = self.hand()
        self.step(job_id, 1, "--words", "README")
        self.write(job_id, "work", "OK\nした\n")
        self.report(job_id)
        self.write(job_id, "record", "なし\n")
        self.report(job_id)
        self.assertIn("検査: なし", self.result(job_id))

    def test_corrupt_steps_block_success_but_allow_failure(self):
        job_id, _ = self.hand()
        job.steps_path(self.box, job_id).write_text("{", encoding="utf-8")
        args = ("finish", "--dir", str(self.hub), "--id", job_id, "--note", "x")
        self.assertEqual(call(*args, "--status", "ok")[0], job.EXIT_USAGE)
        self.assertEqual(call(*args, "--status", "failed")[0], 0)

    def test_interrupted_report_can_resume_without_repeating_record(self):
        job_id, _ = self.hand()
        data = self.state(job_id)
        data.update(at=4, outcome="ok", record="なし", work="完了")
        job.save_steps(self.box, job_id, data)
        out = self.step(job_id, 3)[1]
        self.assertIn("完了の記録をやり直します", out)
        self.assertIn(" report --dir ", out)
        self.assertEqual(self.state(job_id)["at"], 4)
        data = self.state(job_id)
        data["pinned"] = {"ticket": data["ticket"], "content": "なし\n", "digest": report_ticket.digest("なし\n")}
        job.save_steps(self.box, job_id, data)
        self.assertEqual(self.report(job_id)[0], 0)   # 答えのファイルが無くても控えで完了だけをやり直す
        self.assertTrue(self.result(job_id).startswith("status: ok"))
        self.assertEqual(self.state(job_id)["at"], 5)

    def test_finish_ok_is_refused_until_the_last_step(self):
        job_id, _ = self.hand()
        code, _, err = call("finish", "--dir", str(self.hub), "--id", job_id, "--status", "ok", "--note", "x")
        self.assertEqual(code, job.EXIT_USAGE)
        self.assertIn("step", err)
        self.assertTrue((self.box / "dispatched" / f"{job_id}.md").exists())
        code, _, _ = call("finish", "--dir", str(self.hub), "--id", job_id, "--status", "failed", "--note", "やめた")
        self.assertEqual(code, 0)
        self.assertTrue(self.result(job_id).startswith("status: failed"))
        self.assertIn("この依頼は終わりました", self.step(job_id, 1)[1])

    def test_a_running_step_is_not_run_twice_and_refreshes_the_dispatch_time(self):
        job_id, _ = self.hand()
        path = self.box / "dispatched" / f"{job_id}.md"
        os.utime(path, (time.time() - 3600, time.time() - 3600))
        with job.result_export_lock(self.box / "steps" / f"{job_id}.lock"):
            out = self.step(job_id, 1, "--words", "README")[1]
        self.assertIn("前の実行が続いています", out)
        self.assertEqual(self.state(job_id)["at"], 1)
        self.step(job_id, 1, "--words", "README")
        self.assertGreater(path.stat().st_mtime, time.time() - 60)

    def test_stalled_job_reports_the_last_step(self):
        job_id, _ = self.hand()
        self.step(job_id, 1, "--words", "README")
        old = time.time() - job.DISPATCH_STALE - 60
        os.utime(self.box / "dispatched" / f"{job_id}.md", (old, old))
        call("next", "--dir", str(self.hub))
        result = self.result(job_id)
        self.assertTrue(result.startswith("status: failed"))
        self.assertIn("1/3 手目まで終えていました", result)

    def test_hub_python_is_kept_in_every_step(self):
        job_id = job.submit(self.box, "README を直す", to=str(self.dest))
        text = call("next", "--dir", str(self.hub), "--python", "py")[1]
        self.assertIn("--at 1 --python py --words", text)
        call("dispatched", "--dir", str(self.hub), "--id", job_id)
        out = self.step(job_id, 1, "--words", "README", "--python", "py")[1]
        self.assertIn(f'py "{job.__file__}" report', out)

    def test_step_for_other_jobs_is_refused(self):
        self.configure(False)
        job_id, _ = self.hand()
        code, _, err = self.step(job_id, 1, "--words", "x")
        self.assertEqual(code, job.EXIT_USAGE)
        self.assertIn("1 手ずつ", err)
        self.assertEqual(self.step("nope", 1)[0], job.EXIT_USAGE)

    def test_scoped_job_needs_the_token(self):
        job_id = job.submit(self.box, "README を直す", to=str(self.dest), scoped=True)
        text = call("next", "--dir", str(self.hub))[1]
        token = text.split("--token ", 1)[1].split()[0]
        self.assertIn(f"--at 1 --words \"<検索語を空白区切りで>\" --token {token}", text)
        self.assertEqual(call("dispatched", "--dir", str(self.hub), "--id", job_id, "--token", token)[0], 0)
        self.assertEqual(self.step(job_id, 1, "--words", "x")[0], job.EXIT_USAGE)
        code, out, _ = self.step(job_id, 1, "--words", "x", "--token", token)
        self.assertEqual(code, 0, out)
        self.assertRegex(out, rf"report --dir \S+ --ticket t[0-9a-f]{{16}} --token {token}\n$")
        self.write(job_id, "work", "OK\nした\n")
        self.assertEqual(self.report(job_id)[0], job.EXIT_USAGE)   # トークンが無ければ受け付けない
        self.assertEqual(self.state(job_id)["at"], 2)
        self.assertIn("[3/3 記録]", self.report(job_id, "--token", token)[1])

    def test_mark_tells_the_discipline_hook(self):
        state = self.hub.parent / "hookstate"
        state.mkdir()
        (state / "profile.json").write_text("{}", encoding="utf-8")
        data = json.loads((self.box / job.TARGETS).read_text(encoding="utf-8"))
        data["discipline"] = {"state_dir": str(state)}
        (self.box / job.TARGETS).write_text(json.dumps(data), encoding="utf-8")
        job_id, _ = self.hand()
        mark = json.loads(job.job_mark_path(state, str(self.dest), job_id).read_text(encoding="utf-8"))
        self.assertEqual((mark["steps"], mark["knowledge"]), (True, False))
        self.step(job_id, 1, "--words", "README")
        self.write(job_id, "work", "OK\nした\n")
        self.report(job_id)
        self.write(job_id, "record", "なし\n")
        self.report(job_id)
        self.assertNotIn("フック未稼働", self.result(job_id))
        self.assertFalse(job.job_mark_path(state, str(self.dest), job_id).exists())


    # ---- 段階 2: 1 手ずつを既定にし、2・3 手目の報告を目印で受ける

    def test_registered_targets_hand_steps_by_default_and_replies_return_only_the_body(self):
        self.configure(None)   # steps を書いていない宛先
        job_id, text = self.hand()
        self.assertIn("--at 1 --words", text.split("--- 渡す依頼 ---", 1)[1])
        self.assertEqual(self.state(job_id)["version"], 2)
        call("finish", "--dir", str(self.hub), "--id", job_id, "--status", "failed", "--note", "x")
        reply = job.submit(self.box, "返信を書く", to=str(self.dest), job_id="ob-thread-1")
        call("next", "--dir", str(self.hub))
        call("dispatched", "--dir", str(self.hub), "--id", reply)
        out = self.step(reply, 1, "--words", "返信")[1]
        self.assertIn("2 行目から: 返信の本文", out)
        self.assertIn(job.REPORT_ALONE, out)
        self.write(reply, "work", "OK\nご連絡ありがとうございます。\n")
        self.assertIn(job.REPORT_ALONE, self.report(reply)[1])   # 学びを残す手
        self.write(reply, "record", "なし\n")
        self.report(reply)
        result = self.result(reply)
        self.assertIn("ご連絡ありがとうございます。", result)
        self.assertNotIn("作業の記録", result)   # 返信の本文に作業の記録を混ぜない
        self.assertIsNone(job.start_steps(self.box, "x-1", str(self.dest), default_ok=False))   # ハブ自身の作業
        self.configure({})
        self.assertIsNotNone(job.start_steps(self.box, "x-2", str(self.dest), default_ok=False))

    def test_resent_step_report_returns_the_receipt_and_does_not_move_on(self):
        job_id, _ = self.hand()
        self.step(job_id, 1, "--words", "README")
        ticket = self.state(job_id)["ticket"]
        self.write(job_id, "work", "OK\nした\n")
        self.assertIn("[3/3 記録]", self.report(job_id, ticket=ticket)[1])
        record_ticket = self.state(job_id)["ticket"]
        code, out, _ = self.report(job_id, ticket=ticket)
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertTrue(lines[0].startswith("受領済み（再送・状態変更なし）"))
        self.assertTrue(lines[1].startswith("次の操作: ") and lines[1].endswith(f"--id {job_id} --at 3"), lines[1])
        self.assertEqual((self.state(job_id)["at"], self.state(job_id)["ticket"]), (3, record_ticket))
        self.answer(job_id).write_text("OK\n別の内容\n", encoding="utf-8")
        report_ticket.answer_file(self.box, job_id, ticket).write_text("OK\n別の内容\n", encoding="utf-8")
        code, _, err = self.report(job_id, ticket=ticket)
        self.assertEqual(code, job.EXIT_USAGE)
        self.assertIn("別の内容で受け付け済み", err)
        self.write(job_id, "record", "なし\n")
        self.assertIn("この依頼は終わりました", self.report(job_id)[1])
        code, out, _ = self.report(job_id, ticket=record_ticket)
        self.assertEqual(out.splitlines()[1], "次の操作: なし（このセッションはここで終わります）")

    def test_a_ticket_for_another_step_or_attempt_is_refused(self):
        job_id, _ = self.hand()
        self.step(job_id, 1, "--words", "README")
        work = self.state(job_id)["ticket"]
        data = self.state(job_id)
        data["ticket"] = None
        job.save_steps(self.box, job_id, data)
        self.step(job_id, 2)   # 出し直すと、目印が無ければ作り直す
        newer = self.state(job_id)["ticket"]
        self.assertNotEqual(newer, work)
        report_ticket.answer_file(self.box, job_id, work).write_text("OK\n古い\n", encoding="utf-8")
        code, _, err = self.report(job_id, ticket=work)
        self.assertEqual(code, job.EXIT_USAGE)
        self.assertIn("古くなっています", err)
        self.assertEqual(self.state(job_id)["at"], 2)

    def test_interrupted_step_report_resumes_once(self):
        job_id, _ = self.hand()
        self.step(job_id, 1, "--words", "README")
        self.write(job_id, "work", "OK\nした\n")
        with patch.object(report_ticket, "_save_receipt", side_effect=OSError("止まった")):
            self.assertEqual(self.report(job_id)[0], job.EXIT_FAILED)
        data = self.state(job_id)
        self.assertEqual(data["at"], 3)   # 手は進んだが受領は無い
        work = data["accepted"][0]
        self.assertEqual(job.step_ticket(self.box, data), data["ticket"])
        code, out, _ = call("report", "--dir", str(self.hub), "--ticket", work)
        self.assertEqual(code, 0, out)
        data = self.state(job_id)
        self.assertEqual((data["at"], data["accepted"]), (3, [work]))
        self.assertEqual(report_ticket.lookup(self.box, work)["receipt"]["status"], "resumed")

    def test_record_report_saves_once_and_finishes_without_a_fourth_command(self):
        job_id, _ = self.hand()
        self.step(job_id, 1, "--words", "README")
        self.write(job_id, "work", "OK\nした\n")
        self.report(job_id)
        self.write(job_id, "record", "手順\n題\n要約\n")
        with patch.object(job, "_complete_steps", side_effect=ValueError("ロック中")):
            code, out, _ = self.report(job_id)
        self.assertEqual(code, job.EXIT_USAGE)
        self.assertIn("完了を記録できませんでした", out)
        self.assertEqual(self.state(job_id)["at"], 4)
        saved = self.home / "skills/ltm-use/scripts/saved.json"
        saved.unlink()
        self.assertIn("この依頼は終わりました", self.report(job_id)[1])   # 同じ報告で完了だけをやり直す
        self.assertFalse(saved.exists())                                    # 学びは二重に保存しない
        self.assertTrue(self.result(job_id).startswith("status: ok"))

    def test_old_step_data_keeps_the_old_commands(self):
        job_id, _ = self.hand()
        data = self.state(job_id)
        data.update(version=1)
        for key in ("ticket", "accepted"):
            data.pop(key)
        job.save_steps(self.box, job_id, data)
        out = self.step(job_id, 1, "--words", "README")[1]
        self.assertIn("[2/4 実行]", out)
        self.assertIn(f"{job_id}.work.md", out)
        (self.box / "tmp" / f"{job_id}.work.md").write_text("OK\nした\n", encoding="utf-8")
        self.assertIn("[3/4 記録]", self.step(job_id, 2)[1])
        (self.box / "tmp" / f"{job_id}.record.md").write_text("なし\n", encoding="utf-8")
        self.assertIn("この依頼は終わりました", self.step(job_id, 3)[1])
        self.assertTrue(self.result(job_id).startswith("status: ok"))

    def test_work_step_carries_the_statemachine_guidance(self):
        job_id, _ = self.hand()
        out = self.step(job_id, 1, "--words", "README")[1]
        self.assertIn("auto_routing.statemachines", out)
        self.assertLess(out.index("auto_routing.statemachines"), out.index("結果を "))

    def test_long_requests_are_handed_in_parts(self):
        body = "\n".join(f"{i:04d} " + "あ" * 95 for i in range(150))   # 約 15,000 字
        parts = job.body_parts(body)
        self.assertEqual(len(parts), 3)
        self.assertTrue(all(len(part) <= job.BODY_PART_LIMIT for part in parts))
        self.assertEqual("".join(parts), body)   # 中身は落とさず、改行も足さない
        for text in ("x" * 13000, "a\n" * 4000, ("y" * 7000 + "\n") * 2, "z\n\n" + "w" * 6001 + "\n"):
            with self.subTest(size=len(text)):
                pieces = job.body_parts(text)
                self.assertEqual("".join(pieces), text)
                self.assertTrue(all(len(piece) <= job.BODY_PART_LIMIT for piece in pieces))
        job_id = job.submit(self.box, body, to=str(self.dest))
        text = call("next", "--dir", str(self.hub))[1]
        handed = text.split("--- 依頼 ---", 1)[1]
        self.assertIn("0000 ", handed)
        self.assertNotIn("0149 ", handed)
        self.assertIn("（依頼文 1/3。", handed)
        self.assertIn(f"step --dir \"{self.hub}\" --id {job_id} --part 2", handed)
        call("dispatched", "--dir", str(self.hub), "--id", job_id)
        code, out, _ = call("step", "--dir", str(self.hub), "--id", job_id, "--part", "2")
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("[依頼文 2/3]"))
        self.assertIn(parts[1], out)
        self.assertIn("--part 3", out)
        out = call("step", "--dir", str(self.hub), "--id", job_id, "--part", "3")[1]
        self.assertIn("依頼文はここまでです", out)
        self.assertEqual(self.state(job_id)["at"], 1)   # 読むだけで手は進まない
        self.assertEqual(call("step", "--dir", str(self.hub), "--id", job_id, "--part", "4")[0], job.EXIT_USAGE)
        self.assertEqual(call("step", "--dir", str(self.hub), "--id", job_id)[0], job.EXIT_USAGE)

    # ---- くもじろうの再現（2026-12-24）: 保存済みの状態を、再開・再送でそのまま信じない

    def finish_work(self, job_id):
        self.step(job_id, 1, "--words", "README")
        self.write(job_id, "work", "OK\nした\n")
        self.report(job_id)

    def test_retry_of_the_last_step_accepts_only_the_saved_record(self):
        job_id, _ = self.hand()
        self.finish_work(job_id)
        self.write(job_id, "record", "手順\n題\n要約\n")
        ticket = self.state(job_id)["ticket"]
        with patch.object(job, "_complete_steps", side_effect=ValueError("ロック中")):
            self.assertEqual(self.report(job_id)[0], job.EXIT_USAGE)
        self.assertEqual(self.state(job_id)["at"], 4)
        self.write(job_id, "record", "手順\n別タイトル\n要約\n")
        code, _, err = self.report(job_id)
        self.assertEqual(code, job.EXIT_USAGE)
        self.assertIn("別の内容で学びを保存済み", err)
        self.assertEqual(self.state(job_id)["at"], 4)
        self.answer(job_id).unlink()   # 答えのファイルが無くても、固定した報告で完了だけをやり直す
        self.assertIn("この依頼は終わりました", self.report(job_id)[1])
        receipt = report_ticket.lookup(self.box, ticket)["receipt"]
        self.assertEqual(receipt["digest"], report_ticket.digest("手順\n題\n要約\n"))
        self.assertIn("記録: ltm-use（題）", self.result(job_id))

    def test_interrupted_completion_resumes_without_the_answer_file(self):
        job_id, _ = self.hand()
        self.finish_work(job_id)
        self.write(job_id, "record", "なし\n")
        with patch.object(job, "_complete_steps", side_effect=RuntimeError("止まった")):
            with self.assertRaises(RuntimeError):
                self.report(job_id)
        self.assertIsNotNone(report_ticket.lookup(self.box, self.state(job_id)["ticket"])["pending"])
        self.answer(job_id).unlink()
        self.assertIn("この依頼は終わりました", self.report(job_id)[1])
        self.assertTrue(self.result(job_id).startswith("status: ok"))

    def test_resent_record_after_another_finish_reports_the_real_result(self):
        job_id, _ = self.hand()
        self.finish_work(job_id)
        self.write(job_id, "record", "なし\n")
        with patch.object(job, "_complete_steps", side_effect=ValueError("ロック中")):
            self.report(job_id)
        call("finish", "--dir", str(self.hub), "--id", job_id, "--status", "failed", "--note", "取り消した")
        ticket = self.state(job_id)["ticket"]
        code, out, _ = self.report(job_id)
        self.assertEqual(code, 0, out)
        self.assertIn("別の報告で書かれています（failed", out)
        self.assertEqual(report_ticket.lookup(self.box, ticket)["receipt"]["status"], "already")
        self.assertTrue(self.result(job_id).startswith("status: failed"))

    def test_completion_is_not_assumed_when_finish_records_nothing(self):
        job_id, _ = self.hand()
        self.finish_work(job_id)
        self.write(job_id, "record", "なし\n")
        with patch.object(job, "finish", return_value=False):
            code, out, _ = self.report(job_id)
        self.assertEqual(code, job.EXIT_USAGE)
        self.assertIn("完了を記録できませんでした", out)
        self.assertEqual(self.state(job_id)["at"], 4)
        self.assertFalse((self.box / "results" / f"{job_id}.md").exists())

    def test_resumed_work_report_is_checked_against_the_current_attempt(self):
        job_id, _ = self.hand()
        self.step(job_id, 1, "--words", "README")
        self.write(job_id, "work", "OK\nした\n")
        ticket = self.state(job_id)["ticket"]
        with patch.object(job, "_judge_work", side_effect=RuntimeError("止まった")):
            with self.assertRaises(RuntimeError):
                self.report(job_id)
        path = self.box / "dispatched" / f"{job_id}.md"
        meta, body = job.split_meta(path.read_text(encoding="utf-8"))
        meta["attempt"] = 2
        job.store_engine_job(self.box, path, meta, body)
        code, _, err = self.report(job_id, ticket=ticket)
        self.assertEqual(code, job.EXIT_USAGE)
        self.assertIn("前の試行", err)
        self.assertEqual(self.state(job_id)["at"], 2)
        self.assertIsNone(report_ticket.lookup(self.box, ticket)["pending"])

    # ---- くもじろうの再レビュー（2026-12-25）: 終わった依頼・壊れた控えでは何も変えずに止まる

    def test_late_record_after_another_finish_saves_nothing(self):
        job_id, _ = self.hand()
        self.finish_work(job_id)
        ticket = self.state(job_id)["ticket"]
        call("finish", "--dir", str(self.hub), "--id", job_id, "--status", "failed", "--note", "取り消した")
        before = self.state(job_id)
        self.write(job_id, "record", "手順\n遅延報告\n要約\n")
        code, out, _ = self.report(job_id)
        self.assertEqual(code, 0, out)
        self.assertIn("学びは保存していません", out)
        self.assertFalse((self.home / "skills/ltm-use/scripts/saved.json").exists())
        self.assertEqual(self.state(job_id), before)
        self.assertEqual(report_ticket.lookup(self.box, ticket)["receipt"]["status"], "already")
        self.assertTrue(self.result(job_id).startswith("status: failed"))

    def test_late_record_for_a_finished_scoped_job_needs_the_token(self):
        job_id = job.submit(self.box, "README を直す", to=str(self.dest), scoped=True)
        text = call("next", "--dir", str(self.hub))[1]
        token = text.split("--token ", 1)[1].split()[0]
        call("dispatched", "--dir", str(self.hub), "--id", job_id, "--token", token)
        self.step(job_id, 1, "--words", "README", "--token", token)
        self.write(job_id, "work", "OK\nした\n")
        self.report(job_id, "--token", token)
        call("finish", "--dir", str(self.hub), "--id", job_id, "--status", "failed", "--note", "x", "--token", token)
        self.write(job_id, "record", "手順\n遅延報告\n要約\n")
        self.assertEqual(self.report(job_id)[0], job.EXIT_USAGE)
        self.assertFalse((self.home / "skills/ltm-use/scripts/saved.json").exists())
        self.assertIsNone(report_ticket.lookup(self.box, self.state(job_id)["ticket"])["receipt"])

    def stop_at_completion(self, job_id):
        self.finish_work(job_id)
        self.write(job_id, "record", "手順\n題\n要約\n")
        with patch.object(job, "_complete_steps", side_effect=ValueError("ロック中")):
            self.report(job_id)
        self.assertEqual(self.state(job_id)["at"], 4)
        return self.state(job_id)["ticket"]

    def test_missing_pinned_record_stops_for_a_person_once(self):
        job_id, _ = self.hand()
        ticket = self.stop_at_completion(job_id)
        for broken in (None, "壊れた", {"ticket": ticket, "digest": "0" * 64, "content": "手順\n別\n要約\n"}):
            with self.subTest(broken=broken):
                data = self.state(job_id)
                data.pop("pinned", None)
                if broken is not None:
                    data["pinned"] = broken
                job.save_steps(self.box, job_id, data)
                self.write(job_id, "record", "手順\n別タイトル\n要約\n")
                code, _, err = self.report(job_id)
                self.assertEqual(code, job.EXIT_FAILED)
                self.assertIn("人の確認が必要です", err)
                self.assertIsNone(report_ticket.lookup(self.box, ticket)["receipt"])
                self.assertEqual(self.state(job_id)["at"], 4)
        flagged = json.loads((self.box / job.ATTENTION_DIR / f"{job_id}.json").read_text(encoding="utf-8"))
        self.assertEqual(flagged["reason"], "pinned-broken")
        with patch.object(job, "write_export_json") as write:
            self.assertEqual(self.report(job_id)[0], job.EXIT_FAILED)
        write.assert_not_called()   # 同じ障害は二度知らせない
        self.assertTrue((self.box / "dispatched" / f"{job_id}.md").exists())

    def test_unreadable_steps_stop_for_a_person(self):
        job_id, _ = self.hand()
        self.step(job_id, 1, "--words", "README")
        self.write(job_id, "work", "OK\nした\n")
        ticket = self.state(job_id)["ticket"]
        job.steps_path(self.box, job_id).write_text("{", encoding="utf-8")
        code, _, err = self.report(job_id, ticket=ticket)
        self.assertEqual(code, job.EXIT_FAILED)
        self.assertIn("人の確認が必要です", err)
        self.assertIsNone(report_ticket.lookup(self.box, ticket)["receipt"])
        flagged = json.loads((self.box / job.ATTENTION_DIR / f"{job_id}.json").read_text(encoding="utf-8"))
        self.assertEqual(flagged["reason"], "steps-unreadable")

    # ---- くもじろうの 3 回目のレビュー（2026-12-25）: 取消と記録の報告を同じ排他に、通知は届くまで

    def test_cancel_waits_for_a_record_report_in_progress(self):
        job_id, _ = self.hand()
        self.finish_work(job_id)
        self.write(job_id, "record", "手順\n題\n要約\n")
        started, release, results = threading.Event(), threading.Event(), []
        original = job._do_record

        def slow(*args, **kwargs):
            started.set()
            release.wait(5)
            return original(*args, **kwargs)

        with patch.object(job, "_do_record", slow), patch.object(job, "STEP_LOCK_WAIT", 0.3):
            worker = threading.Thread(target=lambda: results.append(job.main(
                ["report", "--dir", str(self.hub), "--ticket", self.state(job_id)["ticket"]])))
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                worker.start()
                self.assertTrue(started.wait(5))
                with self.assertRaises(job.FinishLockError):   # 記録の報告の途中では取消を書かない
                    job.finish(self.box, job_id, "failed", "取り消した", state="dispatched")
                release.set()
                worker.join(10)
        self.assertEqual(results, [0])
        self.assertTrue(self.result(job_id).startswith("status: ok"))

    def test_record_report_after_a_cancel_in_progress_has_no_effect(self):
        job_id, _ = self.hand()
        self.finish_work(job_id)
        self.write(job_id, "record", "手順\n題\n要約\n")
        started, release = threading.Event(), threading.Event()
        original = job._write_result

        def slow(*args, **kwargs):
            started.set()
            release.wait(5)
            return original(*args, **kwargs)

        with patch.object(job, "_write_result", slow), patch.object(job, "STEP_LOCK_WAIT", 0.3):
            worker = threading.Thread(target=lambda: job.finish(self.box, job_id, "failed", "取り消した",
                                                                state="dispatched"))
            worker.start()
            self.assertTrue(started.wait(5))
            code, out, _ = self.report(job_id)   # 取消の確定を待ちきれなければ「処理中」で止まる
            release.set()
            worker.join(10)
        self.assertEqual(code, 0)
        self.assertIn("処理中", out)
        code, out, _ = self.report(job_id)
        self.assertIn("学びは保存していません", out)
        self.assertFalse((self.home / "skills/ltm-use/scripts/saved.json").exists())
        self.assertEqual(self.state(job_id)["at"], 3)
        self.assertTrue(self.result(job_id).startswith("status: failed"))

    def test_attention_notice_is_retried_until_reserved(self):
        job_id, _ = self.hand()
        ticket = self.stop_at_completion(job_id)
        data = self.state(job_id)
        data.pop("pinned")
        job.save_steps(self.box, job_id, data)
        config = self.hub / "obsidian.json"   # Obsidian を使うハブとみなす
        config.write_text("{}", encoding="utf-8")
        with patch.object(job.layout, "place", lambda hub, name: config):
            import obsidian_frontend
            with patch.object(obsidian_frontend, "event_link", return_value=None) as link:
                self.assertEqual(self.report(job_id)[0], job.EXIT_FAILED)
            self.assertEqual(link.call_count, 1)
            with patch.object(obsidian_frontend, "event_link", return_value="events/通知.md") as link:
                self.assertEqual(self.report(job_id)[0], job.EXIT_FAILED)
                self.assertEqual(self.report(job_id)[0], job.EXIT_FAILED)
            self.assertEqual(link.call_count, 1)   # 予約できたら、それ以上は出さない
            first = link.call_args.args[1]
        flagged = json.loads((self.box / job.ATTENTION_DIR / f"{job_id}.json").read_text(encoding="utf-8"))
        self.assertEqual((flagged["notified"], flagged["notification_id"]), (True, first))
        self.assertIsNone(report_ticket.lookup(self.box, ticket)["receipt"])

    def test_broken_steps_of_a_scoped_job_need_the_token_before_any_notice(self):
        job_id = job.submit(self.box, "README を直す", to=str(self.dest), scoped=True)
        text = call("next", "--dir", str(self.hub))[1]
        token = text.split("--token ", 1)[1].split()[0]
        call("dispatched", "--dir", str(self.hub), "--id", job_id, "--token", token)
        self.step(job_id, 1, "--words", "README", "--token", token)
        ticket = self.state(job_id)["ticket"]
        job.steps_path(self.box, job_id).write_text("{", encoding="utf-8")
        self.assertEqual(self.report(job_id, ticket=ticket)[0], job.EXIT_USAGE)
        self.assertFalse((self.box / job.ATTENTION_DIR / f"{job_id}.json").exists())
        self.assertEqual(self.report(job_id, "--token", token, ticket=ticket)[0], job.EXIT_FAILED)
        self.assertTrue((self.box / job.ATTENTION_DIR / f"{job_id}.json").exists())

    # ---- くもじろうの 4 回目のレビュー（2026-12-25）: 期限切れも同じ排他で結果を確定する

    def test_expiry_holding_the_lock_makes_a_record_report_wait(self):
        job_id, _ = self.hand()
        self.finish_work(job_id)
        self.write(job_id, "record", "手順\n題\n要約\n")
        started, release = threading.Event(), threading.Event()
        original = job._write_result

        def slow(*args, **kwargs):
            started.set()
            release.wait(5)
            return original(*args, **kwargs)

        later = time.time() + job.DISPATCH_STALE + 60
        with patch.object(job, "_write_result", slow), patch.object(job, "STEP_LOCK_WAIT", 0.3):
            worker = threading.Thread(target=lambda: job.expire_dispatched(self.box, later, job.DISPATCH_STALE))
            worker.start()
            self.assertTrue(started.wait(5))
            code, out, _ = self.report(job_id)
            release.set()
            worker.join(10)
        self.assertEqual(code, 0)
        self.assertIn("処理中", out)
        self.assertIn("学びは保存していません", self.report(job_id)[1])
        self.assertFalse((self.home / "skills/ltm-use/scripts/saved.json").exists())
        self.assertEqual(self.state(job_id)["at"], 3)
        self.assertTrue(self.result(job_id).startswith("status: failed"))

    def test_record_report_holding_the_lock_keeps_the_job_from_expiring(self):
        job_id, _ = self.hand()
        self.finish_work(job_id)
        self.write(job_id, "record", "手順\n題\n要約\n")
        started, release, results = threading.Event(), threading.Event(), []
        original = job._do_record

        def slow(*args, **kwargs):
            started.set()
            release.wait(5)
            return original(*args, **kwargs)

        later = time.time() + job.DISPATCH_STALE + 60
        with patch.object(job, "_do_record", slow):
            worker = threading.Thread(target=lambda: results.append(job.main(
                ["report", "--dir", str(self.hub), "--ticket", self.state(job_id)["ticket"]])))
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                worker.start()
                self.assertTrue(started.wait(5))
                job.expire_dispatched(self.box, later, job.DISPATCH_STALE)   # 報告の処理中は次の回に回す
                self.assertFalse((self.box / "results" / f"{job_id}.md").exists())
                release.set()
                worker.join(10)
        self.assertEqual(results, [0])
        self.assertTrue(self.result(job_id).startswith("status: ok"))
        self.assertTrue((self.home / "skills/ltm-use/scripts/saved.json").exists())

    def test_expiry_also_waits_for_a_job_with_broken_steps(self):
        job_id, _ = self.hand()
        job.steps_path(self.box, job_id).write_text("{", encoding="utf-8")
        later = time.time() + job.DISPATCH_STALE + 60
        with job.step_job_lock(self.box, job_id):
            job.expire_dispatched(self.box, later, job.DISPATCH_STALE)
        self.assertFalse((self.box / "results" / f"{job_id}.md").exists())
        job.expire_dispatched(self.box, later, job.DISPATCH_STALE)
        self.assertTrue(self.result(job_id).startswith("status: failed"))

    # ---- 段階 2 の後半（2026-12-26）

    def test_propose_jobs_are_handed_as_write_and_report(self):
        job_id = job.submit(self.box, "改善案を書く", to=str(self.dest), stage="candidate_generation", stage_approved=True)
        handed = call("next", "--dir", str(self.hub))[1].split("--- 渡す依頼 ---", 1)[1]
        self.assertIn("[1/2 書く]", handed)
        self.assertIn("[2/2 報告]", handed)
        self.assertIn(" report --dir ", handed)
        self.assertNotIn("persona-use", handed)          # ナレッジの検索・記録は渡さない
        self.assertNotIn("auto_routing.statemachines", handed)
        self.assertFalse(job.steps_path(self.box, job_id).exists())

    def test_unreserved_attention_notices_are_sent_again_by_the_next_claim(self):
        job_id, _ = self.hand()
        config = self.hub / "obsidian.json"
        config.write_text("{}", encoding="utf-8")
        import obsidian_frontend
        with patch.object(job.layout, "place", lambda hub, name: config):
            with patch.object(obsidian_frontend, "event_link", return_value=None):
                self.assertTrue(job.flag_job(self.box, job_id, "pinned-broken", "控えが欠けています"))
            with patch.object(obsidian_frontend, "event_link", return_value="events/通知.md") as link:
                call("next", "--dir", str(self.hub))       # セッションが止まったままでも、取得のついでに出し直す
                call("next", "--dir", str(self.hub))
            self.assertEqual(link.call_count, 1)
        flagged = json.loads((self.box / job.ATTENTION_DIR / f"{job_id}.json").read_text(encoding="utf-8"))
        self.assertTrue(flagged["notified"])

    def test_attention_for_a_job_that_finished_is_resolved_without_a_notice(self):
        job_id, _ = self.hand()
        config = self.hub / "obsidian.json"
        config.write_text("{}", encoding="utf-8")
        import obsidian_frontend
        with patch.object(job.layout, "place", lambda hub, name: config):
            with patch.object(obsidian_frontend, "event_link", return_value=None):
                job.flag_job(self.box, job_id, "pinned-broken", "控えが欠けています")
            call("finish", "--dir", str(self.hub), "--id", job_id, "--status", "failed", "--note", "人が直した")
            with patch.object(obsidian_frontend, "event_link", return_value="events/通知.md") as link:
                call("next", "--dir", str(self.hub))
            link.assert_not_called()   # 終わった依頼に「確認が必要です」を新しく出さない
        self.assertFalse((self.box / job.ATTENTION_DIR / f"{job_id}.json").exists())

    def test_completed_steps_clear_the_attention_record(self):
        job_id, _ = self.hand()
        job.flag_job(self.box, job_id, "steps-unreadable", "読めません")
        self.finish_work(job_id)
        self.write(job_id, "record", "なし\n")
        self.assertIn("この依頼は終わりました", self.report(job_id)[1])
        self.assertFalse((self.box / job.ATTENTION_DIR / f"{job_id}.json").exists())

    def test_attention_is_not_resent_while_a_step_report_holds_the_lock(self):
        job_id, _ = self.hand()
        config = self.hub / "obsidian.json"
        config.write_text("{}", encoding="utf-8")
        import obsidian_frontend
        with patch.object(job.layout, "place", lambda hub, name: config):
            with patch.object(obsidian_frontend, "event_link", return_value=None):
                job.flag_job(self.box, job_id, "pinned-broken", "控えが欠けています")
            with patch.object(obsidian_frontend, "event_link", return_value="events/通知.md") as link:
                with job.step_job_lock(self.box, job_id):
                    self.assertEqual(job.resend_attention(self.box), 0)
                link.assert_not_called()
                self.assertEqual(job.resend_attention(self.box), 1)

if __name__ == "__main__":
    unittest.main()
