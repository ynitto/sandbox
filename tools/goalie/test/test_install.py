"""導入・更新（install.py）の動作を検証する。"""

import ast
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import install  # noqa: E402
import system_setup  # noqa: E402


class InstallTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root, self.home = self.base / "基準 root", self.base / "home"
        self.home.mkdir()
        environment = patch.dict(os.environ, {"KIRO_HOME": "", "GOALIE_SETUP_HOME": str(self.home)})
        environment.start()
        self.addCleanup(environment.stop)
        which = patch.object(shutil, "which", return_value=None)   # 実行環境の Kiro を見ない
        which.start()
        self.addCleanup(which.stop)
        self.goalie = self.root / "tools/goalie"
        self.binary = self.root / "tools/change-watch" / ("change-watch.pyz" if os.name == "nt" else "change-watch")
        self.skills = self.home / ".copilot/skills"

    def files(self):
        return {path.relative_to(self.base): path.read_bytes() if path.is_file() else None
                for path in self.base.rglob("*")}

    def installer(self, **options):
        return install.Installer(self.root, **{"external_skills": (), **options})

    def call(self, action):
        screen = io.StringIO()
        with redirect_stdout(screen), redirect_stderr(screen):
            result = action()
        return result, screen.getvalue()

    def start(self, *answers):
        """端末での対話を再現する。外部の取得と、続く設定は動かさない。"""
        with patch.object(system_setup, "interactive", return_value=True), \
                patch("builtins.input", side_effect=answers) as prompt, \
                patch.object(install.Installer, "install_external_skills", return_value="済"), \
                patch.object(install, "regenerate", return_value=0) as regenerate, \
                patch.object(install, "run_setup", return_value=0) as setup:
            code, screen = self.call(lambda: install.main([]))
        self.assertEqual(prompt.call_count, len(answers))
        return code, screen, regenerate, setup

    def link(self, path, target, **options):
        try:
            path.symlink_to(target, **options)
        except OSError as error:
            if os.name == "nt" and error.winerror in (5, 1314):
                self.skipTest("シンボリックリンクを作成する権限がありません")
            raise

    # ---- goalie と change-watch

    def test_install_places_everything_and_replay_changes_nothing(self):
        done, screen = self.call(self.installer().run)
        self.assertTrue(done, screen)
        for name in (*system_setup.GOALIE_MODULES, *(f"dags/{name}" for name in system_setup.DAG_TEMPLATE_FILES),
                     "setup_assets/obsidian-agent/templates/スレッド.md"):
            self.assertEqual((self.goalie / name).read_bytes(), (HERE / name).read_bytes(), name)
        self.assertFalse((self.goalie / "install.py").exists())
        self.assertEqual((self.root / "change-watch/teams_bridge.py").read_bytes(), install.BRIDGE.read_bytes())
        command = [str(self.binary)] if os.name != "nt" else [sys.executable, str(self.binary)]
        self.assertEqual(subprocess.run([*command, "--help"], capture_output=True).returncode, 0)
        self.assertEqual({path.name for path in self.skills.iterdir()},
                         {*system_setup.STANDARD_SKILLS, *install.LOCAL_SKILLS})
        before, stamp = self.files(), self.binary.stat().st_mtime_ns
        done, screen = self.call(self.installer().run)
        self.assertTrue(done)
        self.assertNotIn("  - ", screen)
        self.assertEqual(self.files(), before)
        self.assertEqual(self.binary.stat().st_mtime_ns, stamp)
        self.assertNotIn("変更あり", self.call(self.installer(read_only=True).run)[1])

    def test_every_module_imported_by_an_installed_module_is_installed(self):
        """関数の中の import も含めて、配置したコピーだけで動くこと。install.py は clone でだけ動く。"""
        local = {path.name for path in HERE.glob("*.py")} - {"install.py"}
        missing = set()
        for name in system_setup.GOALIE_MODULES:
            for node in ast.walk(ast.parse((HERE / name).read_text(encoding="utf-8"))):
                used = ([alias.name for alias in node.names] if isinstance(node, ast.Import)
                        else [node.module] if isinstance(node, ast.ImportFrom) and node.module else [])
                missing |= {f"{name}: {module}.py" for module in used
                            if f"{module}.py" in local - set(system_setup.GOALIE_MODULES)}
        self.assertEqual(missing, set())

    def test_update_replaces_stale_files_but_never_follows_links(self):
        self.call(self.installer().run)
        module, asset = self.goalie / "runner.py", self.goalie / "setup_assets/obsidian-agent/templates/スレッド.md"
        bridge = self.root / "change-watch/teams_bridge.py"
        linked, outside = self.goalie / "job_token.py", self.base / "outside.py"
        outside.write_bytes(b"# outside\n")
        linked.unlink()
        self.link(linked, outside)
        stale = (module, asset, bridge, self.binary)
        for path in stale:
            path.write_bytes(b"old\n")
        before = self.files()
        _, screen = self.call(self.installer(read_only=True).run)
        for path in stale:
            self.assertIn(f"{path} を更新します", screen)
        for title in ("goalie", "change-watch", "Teams 依頼の受付"):
            self.assertIn(f"[変更あり] {title}", screen)
        self.assertEqual(self.files(), before)
        done, screen = self.call(self.installer().run)
        self.assertTrue(done, screen)
        self.assertEqual(module.read_bytes(), (HERE / "runner.py").read_bytes())
        self.assertEqual(bridge.read_bytes(), install.BRIDGE.read_bytes())
        self.assertIsNotNone(install.archive_contents(self.binary))
        self.assertTrue(linked.is_symlink())
        self.assertEqual(outside.read_bytes(), b"# outside\n")
        self.assertEqual(list(self.binary.parent.glob("*.new")), [])

    def test_change_watch_with_yaml_is_not_replaced_by_one_without(self):
        self.call(self.installer().run)
        before = self.binary.read_bytes()
        real = install.archive_contents
        def without_yaml(path):
            head, names = real(path)
            return head, names if path == self.binary else {
                name: value for name, value in names.items() if not name.startswith("yaml/")}
        with patch.object(install, "archive_contents", side_effect=without_yaml):
            done, screen = self.call(self.installer().run)
        self.assertFalse(done)
        self.assertIn("PyYAML が無い", screen)
        self.assertEqual(self.binary.read_bytes(), before)

    def test_installing_over_the_clone_itself_leaves_goalie_alone(self):
        installer = install.Installer(HERE.parents[1], external_skills=())
        with patch.object(installer, "place", side_effect=AssertionError("書いてはいけない")):
            self.assertEqual(installer.install_goalie(), "済")

    def test_missing_sources_and_interrupted_copies_are_reported(self):
        missing = self.base / "missing.py"
        with patch.object(install, "BRIDGE", missing):
            done, screen = self.call(self.installer().run)
        self.assertFalse(done)
        self.assertIn("プラグインが見つかりません", screen)
        self.assertIn(missing.as_posix(), screen)
        source, target = self.base / "source", self.base / "target"
        source.write_bytes(b"complete")

        def interrupted(original, output):
            output.write(b"partial")
            raise OSError("write failed")

        with patch.object(install.shutil, "copyfileobj", side_effect=interrupted), self.assertRaises(OSError):
            install.copy_missing(source, target)
        self.assertTrue(install.copy_missing(source, target))
        self.assertEqual(target.read_bytes(), b"complete")

    # ---- 画面

    def test_first_run_confirms_then_opens_setup_and_remembers_choices(self):
        drift = str(install.LOCAL_SKILLS.index("doc-drift-detector") + 1)
        code, screen, regenerate, setup = self.start(
            "1", str(self.root), "2", "99", "0", "1", "", "3", drift, "", "")
        self.assertEqual(code, 0, screen)
        self.assertIn("2. 外部スキル: " + install.EXTERNAL_SKILLS[0] + "\n", screen)
        self.assertIn("表示された番号を入力してください", screen)
        self.assertIn("CLI も導入", screen)
        regenerate.assert_not_called()
        setup.assert_called_once_with(self.root)
        record = system_setup.install_record(self.home)
        self.assertEqual(record["source"], str(install.REPO))
        self.assertEqual(record["external_skills"], [install.EXTERNAL_SKILLS[0]])
        self.assertNotIn("doc-drift-detector", record["local_skills"])
        self.assertFalse((self.skills / "doc-drift-detector").exists())
        _, screen, _, _ = self.start("q")   # 次の回も同じ選択から始める
        self.assertIn("2. 外部スキル: " + install.EXTERNAL_SKILLS[0] + "\n", screen)

    def test_preview_and_cancel_change_nothing(self):
        before = self.files()
        code, screen, _, setup = self.start("1", str(self.root), "c", "x", "q")
        self.assertEqual(code, 130)
        self.assertIn("[変更あり] goalie", screen)
        self.assertIn("ファイルは変更していません", screen)
        self.assertIn("いずれかを入力してください", screen)
        setup.assert_not_called()
        self.assertEqual(self.files(), before)

    def saved(self, **changes):
        hub = self.base / "hub"
        settings = {"hub": hub, "root_dir": self.root, "update_source": install.REPO,
                    "update_vault": self.base / "vault", "dagu": self.base / "dags", **changes}
        for path in settings.values():
            path.mkdir(parents=True, exist_ok=True)
        (hub / ".copilot-jobs").mkdir(exist_ok=True)
        (hub / ".copilot-jobs/setup-state.json").write_text(json.dumps({"settings": {
            **{key: str(path) for key, path in settings.items()}, "local_skills": ["agentic-search"]}}), encoding="utf-8")
        system_setup.remember(self.home, hub=str(hub))
        return hub

    def test_update_regenerates_only_for_the_same_clone_and_root(self):
        hub = self.saved()
        code, screen, regenerate, setup = self.start("")
        self.assertEqual(code, 0, screen)
        self.assertIn(f"{self.root.as_posix()}（前回）", screen)
        self.assertIn("追加 agentic-search\n", screen)
        regenerate.assert_called_once_with(self.root, hub)
        setup.assert_not_called()
        _, _, regenerate, setup = self.start("1", str(self.base / "other"), "")
        regenerate.assert_not_called()
        setup.assert_called_once()
        self.saved(update_source=self.base / "別の clone")
        _, screen, regenerate, setup = self.start("")
        regenerate.assert_not_called()
        setup.assert_called_once()
        self.assertIn("更新元は前回の", screen)

    def test_failed_install_does_not_reach_settings(self):
        self.saved()
        with patch.object(install, "BRIDGE", self.base / "missing.py"):
            code, screen, regenerate, setup = self.start("")
        self.assertEqual(code, 1)
        self.assertIn("設定は変更していません", screen)
        regenerate.assert_not_called()
        setup.assert_not_called()
        self.assertEqual(system_setup.install_record(self.home), {})

    def test_backup_failure_stops_manual_and_automatic_setup(self):
        hub = self.saved()
        folder = self.skills / "git-skill-manager"
        folder.mkdir(parents=True)
        manifest, backups = folder / "SKILL.md", self.home / ".copilot/skill-backups"
        manifest.write_bytes(b"edited")
        backups.write_bytes(b"blocked")
        settings = system_setup.read_object(hub / ".copilot-jobs/setup-state.json")["settings"]
        with patch.object(install, "skill_history", return_value=set()):
            code, screen, regenerate, setup = self.start("")
            self.assertEqual(code, 1, screen)
            self.assertIn("[要確認] スキル", screen)
            regenerate.assert_not_called()
            setup.assert_not_called()
            self.assertEqual(system_setup.install_record(self.home), {})
            self.assertEqual(manifest.read_bytes(), b"edited")
            with patch.object(install.auto_update, "pinned_settings", return_value=(settings, {})), \
                    patch.object(install, "regenerate", return_value=0) as regenerate:
                code, screen = self.call(lambda: install.auto_update.apply_update(str(hub)))
                self.assertEqual(code, 1, screen)
                regenerate.assert_not_called()
                self.assertEqual(manifest.read_bytes(), b"edited")
                backups.unlink()
                code, screen = self.call(lambda: install.auto_update.apply_update(str(hub)))
                self.assertEqual(code, 0, screen)
                regenerate.assert_called_once_with(self.root, hub)
            self.assertEqual(next(backups.rglob("*.bak")).read_bytes(), b"edited")
            self.assertEqual(manifest.read_bytes(), (install.SKILLS / "git-skill-manager/SKILL.md").read_bytes())

    def test_terminal_is_required_and_options_are_refused(self):
        for args, message in (([], "端末で起動してください"), (["--yes"], "オプションを取りません")):
            result = subprocess.run([sys.executable, "-B", str(HERE / "install.py"), *args], input="",
                                    capture_output=True, encoding="utf-8")
            self.assertEqual(result.returncode, 2)
            self.assertIn(message, result.stderr)
        self.assertEqual(self.files(), {Path("home"): None})

    # ---- スキル

    def test_skills_reach_kiro_when_present_and_run_standalone(self):
        custom = self.base / "Kiro home"
        self.assertEqual(system_setup.skill_homes(self.home), {"copilot": self.home / ".copilot"})
        with patch.object(shutil, "which", side_effect=lambda name: name if name == "kiro-cli" else None):
            self.assertEqual(system_setup.skill_homes(self.home)["kiro"], self.home / ".kiro")
        with patch.dict(os.environ, {"KIRO_HOME": str(custom)}):
            installer = install.Installer(self.root)
        self.assertEqual(self.call(installer.install_skills)[0], "済")
        self.assertFalse((self.home / ".kiro").exists())
        self.assertEqual(len(installer.external_skills), 12)
        for name, module, function in (("git-skill-manager", "registry", "_agent_home"),
                                       ("persona-use", "persona_utils", "get_agent_home"),
                                       ("wiki-use", "wiki_utils", "get_agent_home"),
                                       ("obsidian-use", "vault", "agent_home")):
            result = subprocess.run(
                [sys.executable, "-B", "-c", f"import {module}; print({module}.{function}())"],
                cwd=custom / "skills" / name / "scripts", capture_output=True, encoding="utf-8",
                env={**os.environ, "KIRO_HOME": str(custom), "OBSIDIAN_USE_AGENT_HOME": "",
                     "PYTHONIOENCODING": "utf-8"}, check=True)
            self.assertEqual(Path(result.stdout.strip()), custom)
        for script, args in (("skill-selector/scripts/discover_skills.py", []),
                             ("ltm-use/scripts/recall_memory.py", ["--read-only", "--no-hybrid", "--json", "test"])):
            result = subprocess.run([sys.executable, "-B", str(self.skills / script), *args], cwd=self.base,
                                    env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONPATH": ""},
                                    capture_output=True, encoding="utf-8")
            self.assertEqual(result.returncode, 0, result.stderr)
        for home in installer.skill_homes.values():
            for name in installer.external_skills:
                path = home / "skills" / name / "SKILL.md"
                path.parent.mkdir()
                path.write_bytes(b"old")
        with patch.object(subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
            self.assertEqual(self.call(installer.install_external_skills)[0], "済")
            command = run.call_args.args[0]
            self.assertEqual(command[command.index("--agent") + 1], "all")
            self.assertEqual(command[command.index("--only") + 1:], installer.external_skills)
            self.assertEqual(run.call_args.kwargs["env"]["KIRO_HOME"], str(custom))
            installer.read_only = True
            self.assertEqual(self.call(installer.install_external_skills)[0], "済")
            run.assert_called_once()

    def test_external_skills_run_the_shared_installer(self):
        script = self.base / "install_external.py"
        script.write_text("""
import sys
from pathlib import Path
assert sys.argv[1:] == ["--agent", "copilot", "--keep-extra-files", "--only", "drawio", "yomiyasu"]
for name in sys.argv[5:]:
    folder = Path.home() / ".copilot/skills" / name
    folder.mkdir(exist_ok=True, parents=True)
    (folder / "SKILL.md").write_text(name)
""", encoding="utf-8")
        installer = self.installer(external_skills=("drawio", "yomiyasu"))
        with patch.object(install, "SKILL_INSTALLER", script):
            self.assertEqual(self.call(installer.install_external_skills)[0], "済")
        self.assertEqual((self.skills / "drawio/SKILL.md").read_bytes(), b"drawio")

    def test_external_skill_problems_are_reported(self):
        installer = self.installer(external_skills=("drawio",))
        for code in (1, 0):   # 0 でも SKILL.md が無ければ失敗
            with patch.object(subprocess, "run", return_value=SimpleNamespace(returncode=code)), \
                    self.assertRaisesRegex(ValueError, "drawio"):
                self.call(installer.install_external_skills)
        folder = self.skills / "drawio"
        folder.mkdir(parents=True)
        (folder / "notes").write_bytes(b"manual")
        with patch.object(subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "SKILL.md"):
                self.call(installer.install_external_skills)
            shutil.rmtree(self.skills)
            self.link(self.skills, self.base, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, "スキル設定先"):
                self.call(installer.install_external_skills)
            run.assert_not_called()

    def test_skills_are_not_written_through_links(self):
        outside, installed = self.base / "outside", self.skills / "persona-use"
        outside.mkdir()
        installed.mkdir(parents=True)
        self.link(installed / "SKILL.md", outside / "instructions")
        self.link(self.skills / "ltm-use", outside, target_is_directory=True)
        done, screen = self.call(self.installer().run)
        self.assertFalse(done)
        self.assertIn("[要確認] スキル", screen)
        self.assertEqual(list(outside.iterdir()), [])

    def skill_pair(self):
        source, target = self.base / "repo/.github/skills/sample", self.skills / "sample"
        source.mkdir(parents=True)
        target.mkdir(parents=True)
        (source / "SKILL.md").write_bytes(b"new\n")
        return source, target, self.home / ".copilot/skill-backups"

    def test_copy_skill_recognizes_history_with_different_newlines(self):
        source, target, backups = self.skill_pair()

        def git(*args):
            subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.com",
                            "-c", "commit.gpgsign=false", *args], cwd=self.base / "repo", check=True, capture_output=True)

        git("init")
        for version in (b"old\ntext\n", b"new\n"):
            (source / "SKILL.md").write_bytes(version)
            git("add", ".")
            git("commit", "-m", "version")
        installer = self.installer()
        with patch.object(install, "skill_history", wraps=install.skill_history) as history:
            for ending in (b"\n", b"\r\n", b"\r"):
                (target / "SKILL.md").write_bytes(b"old\ntext\n".replace(b"\n", ending))
                self.assertFalse(installer.copy_skill(source, target))
                self.assertEqual((target / "SKILL.md").read_bytes(), b"new\n")
                self.assertFalse(backups.exists())
            history.assert_called_once_with(source / "SKILL.md")
        (target / "SKILL.md").write_bytes(b"edited\r\n")
        installer.copy_skill(source, target)
        self.assertEqual(next(backups.rglob("*.bak")).read_bytes(), b"edited\r\n")

    def test_copy_skill_without_git_backs_up_once_before_replacing(self):
        source, target, backups = self.skill_pair()
        for folder in (source, target):
            (folder / "scripts").mkdir()
        (source / "scripts/run.py").write_bytes(b"new")
        edited = target / "scripts/run.py"
        edited.write_bytes(b"edited\r\n")
        installer = self.installer(read_only=True)
        with patch.object(subprocess, "run") as run:
            self.assertFalse(installer.copy_skill(source, target))
            run.assert_not_called()
        self.assertFalse(backups.exists())
        self.assertEqual(edited.read_bytes(), b"edited\r\n")
        installer.read_only = False
        replace = install.replace_copy

        def check_backup(item, path):
            saved, = (backups / "sample/scripts").glob("run.py.*.bak")
            self.assertEqual(saved.read_bytes(), path.read_bytes())
            replace(item, path)

        with patch.object(subprocess, "run", side_effect=FileNotFoundError), \
                patch.object(install, "replace_copy", side_effect=check_backup):
            for _ in range(2):
                edited.write_bytes(b"edited\r\n")
                installer.copy_skill(source, target)
                self.assertEqual(edited.read_bytes(), b"new")
                self.assertEqual(len(list(backups.rglob("*.bak"))), 1)

    def test_backup_failure_keeps_the_edited_file_and_continues(self):
        installer = self.installer()
        folder = self.skills / "git-skill-manager"
        folder.mkdir(parents=True)
        manifest, backups = folder / "SKILL.md", self.home / ".copilot/skill-backups"
        manifest.write_bytes(b"edited")
        backups.write_bytes(b"blocked")
        with patch.object(install, "skill_history", return_value=set()):
            status, screen = self.call(installer.install_skills)
            self.assertEqual(status, "要確認")
            self.assertEqual(manifest.read_bytes(), b"edited")
            self.assertTrue((folder / "scripts/registry.py").is_file())
            self.assertIn("上書きを見送りました", screen)
            backups.unlink()
            status, screen = self.call(installer.install_skills)
        self.assertEqual(status, "済")
        self.assertIn(f"未知の差分 1 件を {backups}", screen)
        self.assertEqual(next(backups.rglob("*.bak")).read_bytes(), b"edited")


if __name__ == "__main__":
    unittest.main()
