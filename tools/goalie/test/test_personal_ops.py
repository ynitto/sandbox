"""パーソナルエージェントの運用コマンドの回帰テスト。"""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import goalie
import personal_ops
import runner


class PersonalOpsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.hub = self.root / "hub"
        self.box = self.hub / runner.BOX_NAME
        runner.ensure_box(self.box)
        self.outbox = self.root / "outbox"
        self.outbox.mkdir()

    def cli(self, *args):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            code = goalie.main(list(map(str, args)))
        return code, out.getvalue() + err.getvalue()

    def test_doctor_reports_all_categories_for_missing_setup(self):
        code, output = self.cli("doctor", "--dir", self.root / "missing")
        self.assertEqual(code, 1)
        for label in ("Dagu・change-watch 設定", "同期フォルダ", "targets.json", "Copilot プロンプト鮮度",
                      "作法フック", "実行ユーザーの権限", "実行先切替設定"):
            self.assertIn(f"異常 {label}", output)
        self.assertIn("対処", output)
        self.assertFalse((self.root / "missing").exists())

    def test_doctor_and_e2e_with_wizard_generated_setup(self):
        deployment = self.root / "deployment"
        project = deployment / "project"
        project.mkdir(parents=True)
        (project / "goal.md").touch()
        env = {**os.environ, "GOALIE_SETUP_HOME": str(self.root / "home"), "PYTHONIOENCODING": "utf-8"}
        setup = subprocess.run([sys.executable, "-B", str(HERE / "setup_wizard.py"), "--yes",
                                "--root-dir", str(deployment), "--hub", str(self.hub),
                                "--goalie-path", str(HERE / "goalie.py")],
                               env=env, capture_output=True, encoding="utf-8", timeout=60)
        self.assertEqual(setup.returncode, 0, setup.stdout + setup.stderr)
        which = shutil.which
        with patch.object(personal_ops.shutil, "which", side_effect=lambda name: sys.executable if name == "dagu" else which(name)):
            code, output = self.cli("doctor", "--dir", self.hub)
            self.assertEqual(code, 0, output)
            prompt = self.hub / "copilot-automation-prompt.txt"
            prompt.write_text("古いプロンプト", encoding="utf-8")
            (self.box / runner.ENGINE_LEDGER).write_text('{"invalid": {}}', encoding="utf-8")
            config = deployment / "change-watch/change-watch.yaml"
            config.write_text(config.read_text(encoding="utf-8").replace("/sync/inbox", "/wrong/inbox"), encoding="utf-8")
            code, output = self.cli("doctor", "--dir", self.hub)
            self.assertEqual(code, 1)
            for label in ("Dagu・change-watch 設定", "Copilot プロンプト鮮度", "Kiro クレジット台帳"):
                self.assertIn(f"異常 {label}", output)
        code, output = self.cli("e2e", "--dir", self.hub)
        self.assertEqual(code, 0, output)
        self.assertIn("合成 E2E 合格", output)
        self.assertEqual(list((deployment / "sync/outbox").iterdir()), [])
        self.assertEqual(list((self.box / "pending").iterdir()), [])

    def test_e2e_cleans_up_when_intake_fails(self):
        watch = self.root / "broken-watch.py"
        saved_cwd = self.root / "cwd.txt"
        watch.write_text(f"from pathlib import Path\nPath({str(saved_cwd)!r}).write_text(str(Path.cwd()))\n"
                         "raise SystemExit(42)\n", encoding="utf-8")
        code, output = self.cli("e2e", "--change-watch", watch)
        self.assertEqual(code, 1)
        self.assertIn("依頼の検出と受付", output)
        self.assertFalse(Path(saved_cwd.read_text()).exists())

    def test_stuck_notifications_are_idempotent_and_omit_private_text(self):
        runner.save_targets(self.box, {"targets": {}, "engine_switch": {
            "stage_engines": {"investigation": "kiro"},
        }})
        held = runner.submit(self.box, "依頼本文", label="private-label", stage="investigation")
        completed = runner.submit(self.box, "結果が書かれている")
        runner.submit(self.box, "新しい依頼")
        now = int(time.time())
        for folder, name, age in (("pending", held, 3600), ("pending", completed, 3600),
                                  ("running", "legacy", 3600), ("dispatched", "recent", 3599)):
            path = self.box / folder / f"{name}.md"
            path.touch()
            os.utime(path, (now - age, now - age))
        (self.box / "results" / f"{completed}.md").touch()
        options = ("job", "detect-stuck", "--dir", self.hub, "--outbox", self.outbox)
        with patch.object(personal_ops.time, "time", return_value=now):
            code, output = self.cli(*options)
            self.assertEqual(code, 0, output)
            self.assertEqual(json.loads(output), {"stuck": 2, "exported": 2, "cleared": 0})
            code, output = self.cli(*options)
            self.assertEqual(code, 0, output)
            self.assertEqual(json.loads(output), {"stuck": 2, "exported": 0, "cleared": 0})
            code, output = self.cli(*options, "--threshold-sec", "3599")
            self.assertEqual(code, 0, output)
            self.assertEqual(json.loads(output), {"stuck": 3, "exported": 1, "cleared": 0})
        notices = {}
        for file in self.outbox.glob("*.stuck.json"):
            content = file.read_text(encoding="utf-8")
            self.assertNotIn("private-label", content)
            self.assertNotIn("依頼本文", content)
            notice = json.loads(content)
            notices[notice["state"]] = notice
            self.assertEqual(file.name, f'{notice["notification_id"]}.stuck.json')
        self.assertEqual(notices["pending"]["elapsed_sec"], 3600)
        self.assertIn("承認待ち", notices["pending"]["possible_causes"][0])
        self.assertIn("無応答", notices["running"]["possible_causes"][0])
        self.assertEqual(notices["dispatched"]["threshold_sec"], 3599)
        code, output = self.cli(*options, "--threshold-sec", "NaN")
        self.assertEqual(code, 2, output)

    def test_stuck_notification_is_cleared_and_reissued_after_recovery(self):
        job = runner.submit(self.box, "依頼")
        path = self.box / "pending" / f"{job}.md"
        foreign = self.outbox / "other.stuck.json"
        runner.write_export_json(foreign, {"type": "goalie-queue-stuck", "notification_id": "other", "source": "x"})
        now = int(time.time())
        options = ("job", "detect-stuck", "--dir", self.hub, "--outbox", self.outbox)

        def run(age):
            os.utime(path, (now - age, now - age))
            with patch.object(personal_ops.time, "time", return_value=now):
                code, output = self.cli(*options)
            self.assertEqual(code, 0, output)
            return json.loads(output), {file.name for file in self.outbox.glob("*.stuck.json")} - {foreign.name}

        summary, first = run(7200)
        self.assertEqual((summary["exported"], len(first)), (1, 1))
        summary, again = run(7200)
        self.assertEqual((summary["exported"], summary["cleared"], again), (0, 0, first))
        summary, resolved = run(10)  # 依頼が動き、しきい値を下回った
        self.assertEqual((summary["cleared"], resolved), (1, set()))
        summary, reissued = run(3600)
        self.assertEqual(summary["exported"], 1)
        self.assertEqual(len(reissued), 1)
        self.assertNotEqual(reissued, first)
        self.assertTrue(foreign.exists())

    def test_stuck_cleanup_skips_malformed_notification_id(self):
        job = runner.submit(self.box, "依頼")
        path = self.box / "pending" / f"{job}.md"
        now = int(time.time())
        os.utime(path, (now - 3600, now - 3600))
        options = ("job", "detect-stuck", "--dir", self.hub, "--outbox", self.outbox)
        with patch.object(personal_ops.time, "time", return_value=now):
            code, output = self.cli(*options)
            self.assertEqual(code, 0, output)
            notice_path, = self.outbox.glob("*.stuck.json")
            notice = runner.read_export_json(notice_path)
            malformed = self.outbox / "[].stuck.json"
            runner.write_export_json(malformed, {**notice, "notification_id": []})
            os.utime(path, (now, now))
            code, output = self.cli(*options)
        self.assertEqual(code, 0, output)
        self.assertEqual(json.loads(output), {"stuck": 0, "exported": 0, "cleared": 1})
        self.assertFalse(notice_path.exists())
        self.assertTrue(malformed.exists())

    def test_dag_check_normalizes_paths_and_does_not_write(self):
        deployment = self.root / "deployment"
        (deployment / "project").mkdir(parents=True)
        (deployment / "project" / "goal.md").touch()
        env = {**os.environ, "GOALIE_SETUP_HOME": str(self.root / "home"), "PYTHONIOENCODING": "utf-8"}
        setup = subprocess.run([sys.executable, "-B", str(HERE / "setup_wizard.py"), "--yes",
                                "--root-dir", str(deployment), "--hub", str(self.hub),
                                "--goalie-path", str(HERE / "goalie.py")],
                               env=env, capture_output=True, encoding="utf-8", timeout=60)
        self.assertEqual(setup.returncode, 0, setup.stdout + setup.stderr)
        dag = deployment / "dagu" / "agent-cycle.yaml"
        text = dag.read_text(encoding="utf-8")
        self.assertIn("- name: detect-stuck\n", text)
        hub = self.hub.as_posix()
        # 末尾の区切りと冗長な「.」を足しても同じパスとして扱う。
        dag.write_text(text.replace(f'"{hub}"', f'"{hub}/./"'), encoding="utf-8")
        ledger = self.box / "submitted.json"
        runner.write_export_json(ledger, {"req-1": {"job": "not a job id!"}})
        before = sorted(path for path in self.root.rglob("*") if "home" not in path.parts)
        which = shutil.which
        with patch.object(personal_ops.shutil, "which",
                          side_effect=lambda name: sys.executable if name == "dagu" else which(name)):
            with self.assertRaisesRegex(ValueError, "job が不正"):
                personal_ops.dag_check(dag, self.hub, self.box, deployment / "sync",
                                       deployment / "artifacts", (HERE / "goalie.py").resolve())
            runner.write_export_json(ledger, {})
            personal_ops.dag_check(dag, self.hub, self.box, deployment / "sync",
                                   deployment / "artifacts", (HERE / "goalie.py").resolve())
            import yaml

            document = yaml.safe_load(text)
            document["env"].append({"WATCH_SCRIPT": str(deployment / "missing-watch.pyz")})
            get = next(step for step in document["steps"] if step["name"] == "get")
            action = get["with"]
            action["command"] = sys.executable
            args = action["args"]
            action["args"] = ["${WATCH_SCRIPT}", *args[args.index("--config"):]]
            dag.write_text(yaml.safe_dump(document), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "missing-watch.pyz"):
                personal_ops.dag_check(dag, self.hub, self.box, deployment / "sync",
                                       deployment / "artifacts", (HERE / "goalie.py").resolve())
        self.assertEqual(sorted(path for path in self.root.rglob("*") if "home" not in path.parts), before)

    def test_render_dag_requires_detect_stuck_step(self):
        import setup_wizard

        template = (setup_wizard.GUIDE / "agent-cycle.example.yaml").read_text(encoding="utf-8")
        broken = template.replace("  - name: detect-stuck\n", "  - name: something-else\n")
        with patch.object(Path, "read_text", return_value=broken):
            with self.assertRaisesRegex(ValueError, "detect-stuck"):
                setup_wizard.render_dag(self.hub, self.root, self.root, self.root, self.root)


if __name__ == "__main__":
    unittest.main()
