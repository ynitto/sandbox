"""更新元もリモートも一時フォルダに置き、Dagu と同じ batch の入口から確かめる。"""
import datetime as dt
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import auto_update
import runner
import stages


class UpdateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.hub = self.root / "テスト hub"
        self.hub.mkdir()

    def test_opt_in_and_schedule(self):
        def updates(value, schedule=None):
            config = {"auto_update": value, "schedule": schedule or {}}
            return [spec for spec in stages.batch_stages(self.hub, config) if spec[0] == "auto_update"]

        for off in (None, {}, True, {"enabled": False}, {"enabled": "true"}):
            self.assertFalse(updates(off))
        on = {"enabled": True}
        self.assertEqual(updates(on)[0][-1], {"at": "06:00", "grace_hours": 12})
        self.assertEqual(updates(on, {"auto_update": {"every_min": 60}})[0][-1], {"every_min": 60})

    def test_failure_is_recorded_and_retried_even_without_new_commit(self):
        now = dt.datetime.now().astimezone().replace(hour=6, minute=0, second=0, microsecond=0)
        path = self.hub / stages.CONFIG
        path.parent.mkdir(parents=True)
        path.write_text('{"auto_update":{"enabled":true}}')
        specs = stages.batch_stages(self.hub, stages.read_config(self.hub))
        with patch.object(stages, "batch_stages", return_value=[s for s in specs if s[0] == "auto_update"]), \
                patch.object(auto_update, "main", side_effect=[1, 0]) as update:
            self.assertEqual(stages.batch(self.hub, None, now - dt.timedelta(minutes=1)), 0)
            update.assert_not_called()
            self.assertEqual(stages.batch(self.hub, None, now), 1)
            self.assertEqual(stages.load(self.hub, stages.BATCH)["stages"]["auto_update"]["state"], stages.FAILED)
            self.assertEqual(stages.batch(self.hub, None, now), 0)
            self.assertEqual(stages.batch(self.hub, None, now), 0)
            self.assertEqual(update.call_count, 2)
            update.assert_called_with([str(self.hub)])

    def test_run_waits_for_next_tick_during_update(self):
        with runner.result_export_lock(self.hub / stages.UPDATE_LOCK):
            self.assertEqual(stages.run(self.hub, None, None), 3)

    def git(self, cwd, *args):
        return subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.org",
                               "-c", "commit.gpgsign=false", *args], cwd=cwd, check=True, capture_output=True)

    def clone(self):
        self.repo = self.root / "更新元 clone"
        self.remote = self.root / "remote"
        self.remote.mkdir()
        self.git(self.remote, "init")
        self.git(self.remote, "commit", "--allow-empty", "-m", "initial")
        self.git(self.root, "clone", str(self.remote), str(self.repo))

    def test_git_refuses_dirty_ahead_and_diverged_checkout(self):
        self.clone()
        local = self.repo / "local.txt"
        local.write_text("keep")
        with self.assertRaisesRegex(ValueError, "未コミット"):
            auto_update.pull(self.repo)
        self.git(self.repo, "add", ".")
        self.git(self.repo, "commit", "-m", "local")
        with self.assertRaisesRegex(ValueError, "追跡先と異なる"):
            auto_update.pull(self.repo)
        self.git(self.remote, "commit", "--allow-empty", "-m", "remote")
        with self.assertRaisesRegex(ValueError, "git pull"):
            auto_update.pull(self.repo)
        self.assertEqual(local.read_text(), "keep")

    def test_pull_failure_stops_before_wizard_and_wizard_failure_reaches_batch(self):
        self.clone()
        with patch.object(auto_update, "settings_for", return_value={"update_source": str(self.repo)}), \
                patch.object(auto_update, "pull", side_effect=[ValueError("pull failed"), None]), \
                patch.object(subprocess, "run") as wizard:
            self.assertEqual(stages.call(["auto_update", str(self.hub)], None), 1)
            wizard.assert_not_called()
            wizard.return_value.returncode = 2
            self.assertEqual(stages.call(["auto_update", str(self.hub)], None), 1)
            wizard.assert_called_once()
            self.assertEqual(wizard.call_args.kwargs["stdin"], subprocess.DEVNULL)

    def test_installed_batch_runs_new_wizard_with_saved_settings(self):
        self.clone()
        source = self.remote / "tools/goalie"
        ignore = shutil.ignore_patterns("__pycache__", ".git")
        shutil.copytree(HERE, source, ignore=ignore)
        for folder in ("tools/change-watch", ".github/skills"):
            shutil.copytree(HERE.parents[1] / folder, self.remote / folder, ignore=ignore)
        # 診断に含まれる別の合成 E2E を 3 回繰り返す必要はない。
        with (source / "setup_wizard.py").open("a", encoding="utf-8") as stream:
            stream.write('\nWizard.diagnose = lambda self: "済"\n')
        self.git(self.remote, "add", ".")
        self.git(self.remote, "commit", "-m", "setup")
        self.git(self.repo, "pull", "--ff-only")
        root = self.root / "install"
        vault = self.root / "vault"
        vault.mkdir()
        env = dict(os.environ, GOALIE_SETUP_HOME=str(self.root / "home"), KIRO_HOME="", PYTHONIOENCODING="utf-8")

        def run(script, *args):
            result = subprocess.run([sys.executable, "-B", str(script), *map(str, args)], env=env,
                                    stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8")
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout[-1500:])

        run(self.repo / "tools/goalie/test/wizard_options.py", "--yes", "--hub", self.hub,
            "--root-dir", root, "--obsidian-vault", vault, "--dagu-dir", self.root / "dags")
        config = self.hub / stages.CONFIG
        data = json.loads(config.read_text(encoding="utf-8"))
        data["auto_update"] = {"enabled": True}
        data["schedule"]["auto_update"] = {"every_min": 60}
        config.write_text(json.dumps(data), encoding="utf-8")
        with (source / "setup_wizard.py").open("a", encoding="utf-8") as stream:
            stream.write('\nREPORT_HEADING = "# NEW WIZARD\\n"\n')
        self.git(self.remote, "commit", "-am", "upgrade")
        report = self.hub / "setup-report.md"
        report.unlink()
        installed = root / "tools/goalie"
        for _ in range(8):
            run(installed / "goalie.py", "batch", "--dir", self.hub)
            if report.exists():
                break
        self.assertTrue(report.read_text(encoding="utf-8").startswith("# NEW WIZARD"))
        self.assertEqual((installed / "setup_wizard.py").read_bytes(),
                         (self.repo / "tools/goalie/setup_wizard.py").read_bytes())
        self.assertTrue(stages.read_config(self.hub)["auto_update"]["enabled"])
        self.assertEqual(auto_update.settings_for(self.hub)["update_vault"], str(vault))
        report.unlink()
        with patch.dict(os.environ, env):
            self.assertEqual(auto_update.main([str(self.hub)]), 0)
        self.assertTrue(report.exists())
