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
import system_setup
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

    def save_settings(self, **changes):
        settings = {"hub": self.hub, "root_dir": self.root, "update_source": self.repo,
                    "update_vault": self.root / "vault", "dagu": self.root / "dags", **changes}
        for path in settings.values():
            path.mkdir(exist_ok=True)
        settings = {**{key: str(path) for key, path in settings.items()}, "local_skills": []}
        runner.write_export_json(self.hub / ".copilot-jobs/setup-state.json", {"settings": settings})
        return settings

    def pinned_clone(self):
        """人がウィザードを実行し終えたのと同じ、出所の記録がある状態。"""
        self.clone()
        auto_update.record_source(self.hub, self.save_settings())
        return self.hub / auto_update.SOURCE

    def assert_stops_before_pull(self, message):
        with patch.object(auto_update, "pull") as pull, self.assertRaisesRegex(ValueError, message) as raised:
            auto_update.main([str(self.hub)])
        pull.assert_not_called()
        self.assertIn("goalie system setup を端末で開き", str(raised.exception))
        return str(raised.exception)

    def test_record_holds_the_effective_source(self):
        path = self.pinned_clone()
        branch = self.git(self.remote, "symbolic-ref", "HEAD").stdout.decode().strip()
        record = json.loads(path.read_text(encoding="utf-8"))
        # remote_url は Git の表記（Windows では C:/... 形式）のまま記録する。
        self.assertEqual(Path(record.pop("remote_url")), self.remote)
        self.assertEqual(record, {
            "version": 1, "update_source": str(self.repo), "update_vault": str(self.root / "vault"),
            "dagu": str(self.root / "dags"), "root_dir": str(self.root), "branch": branch})

    def test_stops_without_a_valid_record(self):
        path = self.pinned_clone()
        good = json.loads(path.read_text(encoding="utf-8"))
        path.unlink()
        self.assert_stops_before_pull("記録")
        self.assertFalse(path.exists())   # 無人実行が自分で記録しない
        broken = ["{", "[]", json.dumps({**good, "version": 2}), json.dumps({**good, "version": True}),
                  json.dumps({key: value for key, value in good.items() if key != "remote_url"})]
        for text in broken:
            with self.subTest(text=text):
                path.write_text(text, encoding="utf-8")
                self.assert_stops_before_pull("記録")
        self.assertEqual(stages.call(["auto_update", str(self.hub)], None), 1)

    def test_stops_when_settings_are_replaced(self):
        self.pinned_clone()
        for key in ("update_source", "update_vault", "dagu", "root_dir"):
            with self.subTest(key=key):
                self.save_settings(**{key: self.root / "other"})
                self.assert_stops_before_pull(key)
                # pull 中に差し替えられても、更新後のウィザードに渡さない。
                with self.assertRaisesRegex(ValueError, key):
                    auto_update.apply_update(str(self.hub))

    def test_stops_when_remote_or_branch_is_replaced_without_showing_url(self):
        self.pinned_clone()
        branch = self.git(self.repo, "symbolic-ref", "--short", "HEAD").stdout.decode().strip()
        changes = (("remote.origin.url", "https://user:secret@example.invalid/x.git"),
                   (f"url.{(self.root / 'secret').as_posix()}.insteadOf", str(self.remote)),
                   (f"branch.{branch}.merge", "refs/heads/other"))
        config = self.repo / ".git/config"
        before = config.read_bytes()
        for key, value in changes:
            with self.subTest(key=key):
                self.git(self.repo, "config", key, value)
                kept = subprocess.run(["git", "config", "--get", key], cwd=self.repo,
                                      capture_output=True, text=True)
                if kept.stdout.strip() != value:
                    self.skipTest("実行環境の Git がこの設定を保持しない")
                message = self.assert_stops_before_pull("追跡先")
                for hidden in ("secret", str(self.remote)):
                    self.assertNotIn(hidden, message)
                config.write_bytes(before)

    def test_matching_record_pulls_and_runs_wizard(self):
        self.pinned_clone()
        run = subprocess.run
        wizards = []

        def fake(command, *args, **kwargs):
            if command[0] == "git":
                return run(command, *args, **kwargs)
            wizards.append(command)
            return subprocess.CompletedProcess(command, 0)

        with patch.object(auto_update, "pull") as pull, patch.object(subprocess, "run", side_effect=fake):
            self.assertEqual(auto_update.main([str(self.hub)]), 0)
        pull.assert_called_once_with(self.repo)
        self.assertEqual(len(wizards), 1)

    def test_pull_does_not_run_hooks(self):
        self.clone()
        for name in ("auto_update.py", "install.py"):
            path = self.remote / "tools/goalie" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("")
        self.git(self.remote, "add", ".")
        self.git(self.remote, "commit", "-m", "next")
        ran = self.root / "hook-ran"
        configured = self.root / "configured-hooks"
        for folder in (self.repo / ".git/hooks", configured):
            folder.mkdir(exist_ok=True)
            hook = folder / "post-merge"
            hook.write_text(f'#!/bin/sh\ntouch "{ran.as_posix()}"\n', encoding="utf-8")
            hook.chmod(0o755)
        for custom in (False, True):
            with self.subTest(custom=custom):
                if custom:
                    self.git(self.repo, "config", "core.hooksPath", configured.as_posix())
                self.git(self.remote, "commit", "--allow-empty", "-m", "more")
                auto_update.pull(self.repo)
                self.assertFalse(ran.exists())
        # pull 自体は進んでいること（上の確認が空振りでないこと）。
        # ふつうの pull でフックが動くかは実行環境の Git 設定に左右されるため、ここでは確かめない。
        self.assertEqual(self.git(self.repo, "rev-parse", "HEAD").stdout,
                         self.git(self.remote, "rev-parse", "HEAD").stdout)

    def test_wizard_without_upstream_only_notes_it(self):
        self.clone()
        self.git(self.repo, "branch", "--unset-upstream")
        wizard = system_setup.Wizard(system_setup.Options(yes=True, hub=str(self.hub)))
        wizard.set_hub(self.hub)
        wizard.settings = self.save_settings()
        with patch("builtins.print") as shown:
            wizard.pin_update_source()
        self.assertIn("自動更新は使えません", shown.call_args_list[0].args[0])
        self.assertFalse(wizard.failed)
        self.assertFalse((self.hub / auto_update.SOURCE).exists())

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
        self.pinned_clone()
        with patch.object(auto_update, "check_remote"), \
                patch.object(auto_update, "pull", side_effect=[ValueError("pull failed"), None]), \
                patch.object(subprocess, "run") as wizard:
            self.assertEqual(stages.call(["auto_update", str(self.hub)], None), 1)
            wizard.assert_not_called()
            wizard.return_value.returncode = 2
            self.assertEqual(stages.call(["auto_update", str(self.hub)], None), 1)
            wizard.assert_called_once()
            self.assertEqual(wizard.call_args.kwargs["stdin"], subprocess.DEVNULL)

    def test_files_that_installed_older_versions_look_for_are_kept(self):
        # 配置済みの旧版は、pull した clone にこれらがあることを確かめ、apply_update(ハブ) を呼ぶ。
        # 消すと、各 PC の自動更新が止まる。
        for name in ("auto_update.py", "setup_wizard.py", "system_setup.py"):
            self.assertTrue((HERE / name).is_file(), name)
        self.assertEqual(auto_update.apply_update.__code__.co_varnames[:auto_update.apply_update.__code__.co_argcount],
                         ("directory",))

    def test_installed_batch_runs_new_wizard_with_saved_settings(self):
        self.clone()
        source = self.remote / "tools/goalie"
        ignore = shutil.ignore_patterns("__pycache__", ".git")
        shutil.copytree(HERE, source, ignore=ignore)
        for folder in ("tools/change-watch", ".github/skills"):
            shutil.copytree(HERE.parents[1] / folder, self.remote / folder, ignore=ignore)
        # 診断に含まれる別の合成 E2E を 3 回繰り返す必要はない。
        with (source / "system_setup.py").open("a", encoding="utf-8") as stream:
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
        pin = self.hub / auto_update.SOURCE
        pinned = json.loads(pin.read_text(encoding="utf-8"))
        self.assertEqual([pinned[key] for key in ("update_source", "update_vault", "dagu", "remote_url")],
                         [str(path) for path in (self.repo, vault, self.root / "dags", self.remote)])
        # 同じ内容で書き直されても気付けるよう、ウィザードが書かない形（1 行）にしておく。
        pin.write_text(json.dumps(pinned), encoding="utf-8")
        before = pin.read_bytes()
        config = self.hub / stages.CONFIG
        data = json.loads(config.read_text(encoding="utf-8"))
        data["auto_update"] = {"enabled": True}
        data["schedule"]["auto_update"] = {"every_min": 60}
        config.write_text(json.dumps(data), encoding="utf-8")
        with (source / "system_setup.py").open("a", encoding="utf-8") as stream:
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
        self.assertEqual((installed / "system_setup.py").read_bytes(),
                         (self.repo / "tools/goalie/system_setup.py").read_bytes())
        self.assertTrue(stages.read_config(self.hub)["auto_update"]["enabled"])
        self.assertEqual(auto_update.settings_for(self.hub)["update_vault"], str(vault))
        report.unlink()
        with patch.dict(os.environ, env):
            self.assertEqual(auto_update.main([str(self.hub)]), 0)
        self.assertTrue(report.exists())
        self.assertEqual(pin.read_bytes(), before)
