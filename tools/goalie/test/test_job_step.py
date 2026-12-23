"""job step: 振り先のセッションに 1 手ずつ渡し、決まった CLI は runner が実行する。"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import runner as job  # noqa: E402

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
        code = job.main(list(argv))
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
        self.assertEqual(call("target", "add", "--dir", str(self.hub), "--to", str(self.dest), "--name", "app")[0], 0)
        self.configure({})

    def configure(self, steps, name="app"):
        data = json.loads((self.box / job.TARGETS).read_text(encoding="utf-8"))
        if steps is None:
            data["targets"][name].pop("steps", None)
        else:
            data["targets"][name]["steps"] = steps
        (self.box / job.TARGETS).write_text(json.dumps(data), encoding="utf-8")

    def hand(self, **meta) -> "tuple[str, str]":
        job_id = job.submit(self.box, "README を直す", to=str(self.dest), **meta)
        text = call("next", "--dir", str(self.hub))[1]
        self.assertEqual(call("dispatched", "--dir", str(self.hub), "--id", job_id)[0], 0)
        return job_id, text

    def step(self, job_id: str, at: int, *extra: str) -> "tuple[int, str, str]":
        return call("step", "--dir", str(self.hub), "--id", job_id, "--at", str(at), *extra)

    def write(self, job_id: str, kind: str, text: str) -> None:
        (self.box / "tmp" / f"{job_id}.{kind}.md").write_text(text, encoding="utf-8")

    def state(self, job_id: str) -> dict:
        return json.loads((self.box / "steps" / f"{job_id}.json").read_text(encoding="utf-8"))

    def result(self, job_id: str) -> str:
        return (self.box / "results" / f"{job_id}.md").read_text(encoding="utf-8")

    def test_dispatch_hands_only_the_first_step(self):
        job_id, text = self.hand()
        handed = text.split("--- 渡す依頼 ---", 1)[1]
        self.assertIn(f"step --dir \"{self.hub}\" --id {job_id} --at 1 --words", handed)
        self.assertIn("この依頼は終わりました", handed)
        self.assertNotIn("finish --dir", handed)
        self.assertNotIn("persona-use", handed)
        self.assertIn("README を直す", handed)
        self.assertEqual(self.state(job_id)["at"], 1)

    def test_targets_without_steps_or_excluded_jobs_keep_the_old_text(self):
        self.configure(None)
        old, text = self.hand()
        self.assertIn("report --dir", text.split("--- 渡す依頼 ---", 1)[1])
        self.assertNotIn("step --dir", text)
        call("finish", "--dir", str(self.hub), "--id", old, "--status", "failed", "--note", "x")
        self.configure({})
        for meta in ({"machine": "monthly"}, {"stage": "candidate_generation"}):
            with self.subTest(meta=meta):
                job_id, text = self.hand(**meta)
                self.assertNotIn("step --dir", text)
                self.assertFalse((self.box / "steps" / f"{job_id}.json").exists())
                call("finish", "--dir", str(self.hub), "--id", job_id, "--status", "failed", "--note", "x")
        (self.dest / "state.json").write_text(json.dumps({"name": "目標"}), encoding="utf-8")
        (self.dest / "policy.json").write_text("{}", encoding="utf-8")
        _, text = self.hand()
        self.assertNotIn("step --dir", text)

    def test_four_steps_run_the_skills_and_finish_ok(self):
        self.configure({"check": [sys.executable, "-c", "print('ok')"], "check_timeout_min": 1})
        job_id, _ = self.hand()
        code, out, _ = self.step(job_id, 1, "--words", "README 手順 -x")
        self.assertEqual(code, 0, out)
        self.assertIn("[2/4 実行]", out)
        self.assertIn("好み: 短く答える", out)
        self.assertIn(f"python \"{job.__file__}\" step --dir", out)
        self.assertIn("記憶: --no-track --limit 3 -- README 手順", out)
        self.assertIn("wiki-use: 未導入", out)
        self.assertIn(f"{job_id}.work.md", out)
        artifact = self.dest / "README.md"
        artifact.write_text("# 新しい README\n", encoding="utf-8")
        self.write(job_id, "work", f"OK\n見出しを直した\n成果物: {artifact}\n")
        code, out, _ = self.step(job_id, 2)
        self.assertIn("[3/4 記録]", out)
        self.write(job_id, "record", "手順\nREADME の見出し\n見出しは名詞で終える\n本文の詳細\n")
        code, out, _ = self.step(job_id, 3)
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

    def test_repeating_or_jumping_does_not_skip_a_step(self):
        job_id, _ = self.hand()
        self.step(job_id, 1, "--words", "README")
        for at in (1, 3, 4):
            with self.subTest(at=at):
                code, out, _ = self.step(job_id, at, "--words", "ほか")
                self.assertEqual(code, 0)
                self.assertIn("[2/4 実行]", out)
                self.assertEqual(self.state(job_id)["at"], 2)
        self.assertEqual(self.state(job_id)["words"], ["README"])

    def test_missing_or_malformed_answers_repeat_the_step(self):
        job_id, _ = self.hand()
        out = self.step(job_id, 1)[1]
        self.assertIn("検索語がありません", out)
        self.assertIn("[1/4 検索]", out)
        self.step(job_id, 1, "--words", "README")
        out = self.step(job_id, 2)[1]
        self.assertIn(f"{job_id}.work.md がありません", out)
        self.write(job_id, "work", "完了しました\n")
        out = self.step(job_id, 2)[1]
        self.assertIn("1 行目は OK か FAILED", out)
        self.write(job_id, "work", "OK\nした\n成果物: relative.txt\n")
        self.assertIn("成果物", self.step(job_id, 2)[1])
        self.assertEqual(self.state(job_id)["at"], 2)
        self.write(job_id, "work", "OK\nした\n")
        self.step(job_id, 2)
        self.write(job_id, "record", "手順\n題だけ\n")
        self.assertIn("要約", self.step(job_id, 3)[1])
        self.assertEqual(self.state(job_id)["at"], 3)

    def test_check_failures_retry_then_finish_failed(self):
        self.configure({"check": [sys.executable, "-c", "import sys; print('E: boom'); sys.exit(1)"]})
        job_id, _ = self.hand()
        self.step(job_id, 1, "--words", "README")
        self.write(job_id, "work", "OK\nした\n")
        for attempt in (1, 2):
            out = self.step(job_id, 2)[1]
            self.assertIn("E: boom", out)
            self.assertIn(f"検査に落ちました（{attempt}/3 回）", out)
            self.assertIn("[2/4 実行]", out)
        self.assertIn("[3/4 記録]", self.step(job_id, 2)[1])
        self.write(job_id, "record", "なし\n")
        self.step(job_id, 3)
        result = self.result(job_id)
        self.assertTrue(result.startswith("status: failed"))
        self.assertIn("検査: 不合格（3 回）", result)
        self.assertIn("記録: なし", result)

    def test_failed_work_skips_the_check_and_unsaved_persona_is_reported(self):
        self.configure({"check": [sys.executable, "-c", "raise SystemExit(1)"]})
        job_id, _ = self.hand()
        self.step(job_id, 1, "--words", "README")
        self.write(job_id, "work", "FAILED\n権限がない\n")
        self.assertIn("[3/4 記録]", self.step(job_id, 2)[1])
        self.write(job_id, "record", "利用者\n説明の好み\n短い説明を好む\n")
        self.step(job_id, 3)
        result = self.result(job_id)
        self.assertTrue(result.startswith("status: failed"))
        self.assertIn("権限がない", result)
        self.assertIn("検査: 実行せず", result)
        self.assertIn("記録: persona-use に保存できませんでした", result)

    def test_no_check_is_written_in_the_record(self):
        job_id, _ = self.hand()
        self.step(job_id, 1, "--words", "README")
        self.write(job_id, "work", "OK\nした\n")
        self.step(job_id, 2)
        self.write(job_id, "record", "なし\n")
        self.step(job_id, 3)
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
        self.assertIn("--at 4", self.step(job_id, 3)[1])
        self.assertEqual(self.state(job_id)["at"], 4)
        self.assertEqual(self.step(job_id, 4)[0], 0)
        self.assertTrue(self.result(job_id).startswith("status: ok"))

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
        self.assertIn("1/4 手目まで終えていました", result)

    def test_hub_python_is_kept_in_every_step(self):
        job_id = job.submit(self.box, "README を直す", to=str(self.dest))
        text = call("next", "--dir", str(self.hub), "--python", "py")[1]
        self.assertIn("--at 1 --python py --words", text)
        call("dispatched", "--dir", str(self.hub), "--id", job_id)
        out = self.step(job_id, 1, "--words", "README", "--python", "py")[1]
        self.assertIn(f'py "{job.__file__}" step', out)
        self.assertIn("--at 2 --python py", out)

    def test_step_for_other_jobs_is_refused(self):
        self.configure(None)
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
        self.assertIn(f"--at 2 --token {token}", out)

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
        self.step(job_id, 2)
        self.write(job_id, "record", "なし\n")
        self.step(job_id, 3)
        self.assertNotIn("フック未稼働", self.result(job_id))
        self.assertFalse(job.job_mark_path(state, str(self.dest), job_id).exists())


if __name__ == "__main__":
    unittest.main()
