"""初期設定ウィザードの動作を検証する。"""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


WIZARD = Path(__file__).resolve().parents[1] / "setup_wizard.py"
sys.path.insert(0, str(WIZARD.parent))

import setup_wizard  # noqa: E402


class SetupWizardTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.hub = self.root / "ハブ with space"
        self.box = self.hub / ".copilot-jobs"
        self.targets = self.box / "targets.json"
        self.sync = self.root / "同期"
        self.dag = self.hub / "agent-cycle.yaml"
        self.prompt = self.hub / "copilot-automation-prompt.txt"
        self.report = self.hub / "setup-report.md"
        self.state = self.box / "setup-state.json"

    def invoke(self, *options, answers=""):
        return self.run_wizard(*options, answers=answers).stdout

    def run_wizard(self, *options, answers=""):
        return subprocess.run(
            [sys.executable, str(WIZARD), "--hub", str(self.hub), *options],
            input=answers, capture_output=True, encoding="utf-8", check=True,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )

    def snapshot(self):
        return {
            path.relative_to(self.root): path.read_bytes() if path.is_file() else None
            for path in self.root.rglob("*")
        }

    def test_windows_change_watch_prefers_first_pyz_on_path(self):
        first = self.root / "first with space"
        second = self.root / "second"
        local = self.root / "local"
        fallback = local / "Programs/change-watch/change-watch.pyz"
        fallback.parent.mkdir(parents=True)
        fallback.touch()
        for directory in (first, second):
            directory.mkdir()
            (directory / "change-watch.pyz").touch()
        windows = SimpleNamespace(
            name="nt", environ={"LOCALAPPDATA": str(local)},
            get_exec_path=lambda: [f'"{first}"', str(second)],
        )
        with patch.object(setup_wizard, "os", windows):
            self.assertEqual(setup_wizard.change_watch_path(), first / "change-watch.pyz")
            (first / "change-watch.pyz").unlink()
            self.assertEqual(setup_wizard.change_watch_path(), second / "change-watch.pyz")
            (second / "change-watch.pyz").unlink()
            self.assertEqual(setup_wizard.change_watch_path(), fallback)

    def test_crlf_dag_is_recognized_and_reused(self):
        self.invoke("--yes")
        crlf = self.dag.read_text(encoding="utf-8").replace("\n", "\r\n")
        self.dag.write_bytes(crlf.encode("utf-8"))
        self.assertIn("Dagu 設定（済）", self.invoke("--check"))
        self.assertEqual(setup_wizard.write_dag(self.dag, crlf), self.dag)
        self.assertIn("Dagu 設定（済）", self.invoke("--yes"))
        self.assertEqual(self.dag.read_bytes(), crlf.encode("utf-8"))
        self.assertFalse(self.dag.with_name("agent-cycle.yaml.new").exists())

    def test_report_with_different_heading_is_preserved_with_warning(self):
        self.hub.mkdir()
        original = "# 手動レポート\r\n記録\r\n".encode("utf-8")
        self.report.write_bytes(original)
        result = self.run_wizard("--yes")
        self.assertIn("初期設定レポート", result.stdout)
        self.assertIn("警告: 見出しが一致しないため", result.stderr)
        self.assertIn(str(self.report), result.stderr)
        self.assertEqual(self.report.read_bytes(), original)

    def test_read_only_modes_leave_new_and_existing_installations_untouched(self):
        for mode in ("--check", "--dry-run"):
            output = self.invoke(mode, "--yes", "--sync-dir", str(self.sync))
            self.assertIn("初期設定レポート", output)
            self.assertEqual(self.snapshot(), {})
        self.invoke("--yes")
        self.state.write_bytes(b"bad state")
        before = self.snapshot()
        for mode in ("--check", "--dry-run"):
            self.assertIn("状態ファイルを読めない", self.invoke(mode, "--sync-dir", str(self.sync)))
            self.assertEqual(self.snapshot(), before)

    def test_yes_creates_local_files_and_keeps_manual_targets_on_replay(self):
        self.box.mkdir(parents=True)
        manual = {"dir": str(self.root), "mode": "issue", "description": "手動"}
        self.targets.write_text(json.dumps({"targets": {"manual": manual}, "custom": 42}), encoding="utf-8")
        target_root = self.root / "projects"
        project = target_root / "project"
        project.mkdir(parents=True)
        (project / "goal.md").write_text("# 作業", encoding="utf-8")
        extra_root = self.root / "extra"
        extra_root.mkdir()
        options = ("--yes", "--root", str(target_root), "--root", str(extra_root), "--sync-dir", str(self.sync))
        output = self.invoke(*options)
        self.assertIn(self.report.read_text(encoding="utf-8"), output)
        for name in ("pending", "running", "dispatched", "done", "results", "tmp"):
            self.assertTrue((self.box / name).is_dir())
        for name in ("inbox", "proposal-inbox", "outbox"):
            self.assertTrue((self.sync / name).is_dir())
        self.assertTrue((target_root / "artifacts").is_dir())
        self.assertFalse(any((self.sync / "inbox").iterdir()))
        targets = json.loads(self.targets.read_text(encoding="utf-8"))
        self.assertEqual(targets["targets"]["manual"], manual)
        self.assertEqual(targets["targets"]["project"]["mode"], "result")
        self.assertEqual(targets["custom"], 42)
        self.assertEqual(targets["auto_routing"]["roots"], [str(target_root), str(extra_root)])
        self.assertIn("--stay 3000", self.prompt.read_text(encoding="utf-8"))
        self.assertIn((self.sync / "inbox").as_posix(), self.dag.read_text(encoding="utf-8"))
        before = {path: path.read_bytes() for path in (
            self.targets, self.dag, self.prompt, self.state, self.box / "routing-index.json",
        )}
        self.assertIn("前回の設定を確認しました", self.invoke("--yes"))
        for path, content in before.items():
            self.assertEqual(path.read_bytes(), content)

    def test_corrupt_state_and_custom_generated_files_are_preserved_or_repaired(self):
        self.box.mkdir(parents=True)
        self.state.write_bytes(b"\xffbroken")
        self.dag.write_text("custom DAG\n", encoding="utf-8")
        new = self.dag.with_name("agent-cycle.yaml.new")
        new.write_text("previous draft\n", encoding="utf-8")
        self.prompt.write_text("custom prompt\n", encoding="utf-8")
        output = self.invoke("--yes")
        self.assertIn("状態ファイルを読めない", output)
        self.assertIn("agent-cycle.yaml.2.new", output)
        self.assertEqual(self.dag.read_text(encoding="utf-8"), "custom DAG\n")
        self.assertEqual(new.read_text(encoding="utf-8"), "previous draft\n")
        self.assertEqual(self.prompt.read_text(encoding="utf-8"), "custom prompt\n")
        self.assertTrue(json.loads(self.state.read_text(encoding="utf-8"))["completed"])
        self.invoke("--yes")
        self.assertFalse(self.dag.with_name("agent-cycle.yaml.3.new").exists())

    def test_interactive_optional_workspace_and_dummy_request(self):
        project = self.root / "project"
        project.mkdir()
        (project / "goal.md").touch()
        options = ("--root", str(self.root), "--sync-dir", str(self.sync))
        # 成果物、DAG、業務係を使うか、業務係の場所、ダミー依頼を置くか。
        self.invoke(*options, answers="\n\ny\n\ny\n")
        routines = self.root / "routines"
        policy = routines / "policy.json"
        self.assertTrue((routines / ".goalie/workspace.json").is_file())
        data = json.loads(policy.read_text(encoding="utf-8"))
        self.assertEqual(data["routines"]["write_skills"], [])
        self.assertEqual(data["discovery"]["auto_execute"], [])
        self.assertFalse(data["discovery"]["enabled"])
        request = self.sync / "inbox/setup-wizard-test.json"
        payload = json.loads(request.read_text(encoding="utf-8"))
        self.assertEqual(payload["request_id"], "setup-wizard-test")
        self.assertEqual(payload["target"], "project")
        data["custom"] = "手動設定"
        policy.write_text(json.dumps(data), encoding="utf-8")
        previous = request.read_bytes()
        self.invoke("--yes")
        self.assertEqual(json.loads(policy.read_text(encoding="utf-8")), data)
        self.assertEqual(request.read_bytes(), previous)


if __name__ == "__main__":
    unittest.main()
