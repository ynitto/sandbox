"""A disposable hub + Vault exercises the actual wizard migration backend."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import posts
import layout
import stages
import wiki_migration as wm
import system_setup


class WikiMigrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.hub = self.base / "hub"
        self.home = self.base / "home"
        self.vault = self.base / "vault"
        self.vault.mkdir()
        self.old = self.base / "old-wiki"
        self.archive = self.vault / "llm-wiki"
        self.write(self.hub / wm.CONFIG, {"keep": 7})
        self.write(layout.place(self.hub, "obsidian.json"), {"vault": str(self.vault)})
        self.write(self.hub / wm.SETUP, {"settings": {"obsidian_wiki_dir": "llm-wiki"}, "generated": {}})
        self.registry = self.home / ".copilot/skill-registry.json"
        self.write(self.registry, {"repositories": {"unchanged": {}}, "skill_configs": {
            "wiki-use": {"wiki_root": str(self.old)},
            "obsidian-use": {"vault": str(self.vault), "wiki_dir": "llm-wiki"},
            "ltm-use": {"backend": "obsidian"}}})
        self.source = self.archive / "sources/teams/teams_chat_x/old.md"
        self.text(self.source, "---\nsource: teams\nchannel: teams/chat/x\nexternal_id: chat-x-2026-12-23\narchived_by: goalie\n---\n秘密の原文\n")
        self.shared = self.archive / "sources/teams/channel/2026-12/thread.md"
        self.text(self.shared, "---\nsource: teams\nchannel: teams/開発/general\nexternal_id: thread\n---\nチャンネル原文\n")
        # 過去の写しも明示の指定がなければ配置を変えない。
        self.archived = self.archive / "sources/teams/channel/2026-12/archived.md"
        self.text(self.archived, "---\nsource: teams\nchannel: teams/開発/general\nexternal_id: a\narchived_by: goalie\n---\n写し\n")
        self.private = self.archive / "private/sources/mail/a.txt"
        self.text(self.private, "メール本文")
        self.legacy = self.old / "wiki/atoms/old.md"
        self.text(self.legacy, "---\ntitle: 新しい題\nsummary: 概要\n---\n実リンク [[wiki/atoms/other]] と `[[wiki/atoms/other]]`\n")
        self.text(self.old / "wiki/atoms/other.md", "---\ntitle: 他の題\nsummary: 概要\n---\n本文\n")
        (self.old / "sources/assets").mkdir(parents=True)
        (self.old / "sources/assets/a.bin").write_bytes(b"\x00\xff")

    def text(self, path, contents):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents, encoding="utf-8")

    def write(self, path, data):
        self.text(path, json.dumps(data, ensure_ascii=False))

    def json(self, p):
        return json.loads(p.read_text(encoding="utf-8"))

    def context(self):
        ctx = wm.discover(self.hub, self.home)
        return ctx, wm.destination(ctx, "notes/wiki")

    def test_legacy_and_originals_migrate_and_settings_switch(self):
        ctx, target = self.context()
        before = self.legacy.read_bytes()
        preview = wm.migrate(ctx, target, dry_run=True, share=True)
        self.assertFalse(target.exists())
        self.assertFalse(wm.active(self.hub))
        result = wm.migrate(ctx, target, share=True)
        self.assertEqual(preview, result)
        self.assertEqual(self.legacy.read_bytes(), before)
        note = (target / "atom/新しい題.md").read_text(encoding="utf-8")
        self.assertIn("実リンク [[他の題]] と `[[wiki/atoms/other]]`", note)
        self.assertEqual((target / self.source.relative_to(self.archive)).read_bytes(), self.source.read_bytes())
        self.assertEqual((target / self.shared.relative_to(self.archive)).read_bytes(), self.shared.read_bytes())
        self.assertEqual((target / self.private.relative_to(self.archive)).read_bytes(), self.private.read_bytes())
        self.assertEqual((target / "sources/assets/a.bin").read_bytes(), b"\x00\xff")
        self.assertEqual((target / self.archived.relative_to(self.archive)).read_bytes(), self.archived.read_bytes())
        self.assertEqual(self.json(self.hub / wm.CONFIG), {"keep": 7})   # goalie.json は書き換えない
        for agent in wm.AGENTS:
            registry = self.json(self.home / agent / "skill-registry.json")
            self.assertEqual(registry["skill_configs"]["wiki-use"], {"backend": "obsidian"})
            self.assertEqual(registry["skill_configs"]["obsidian-use"]["wiki_dir"], "notes/wiki")
        self.assertEqual(self.json(self.registry)["repositories"], {"unchanged": {}})
        self.assertEqual(self.json(self.hub / wm.SETUP)["settings"], {"obsidian_wiki_dir": "notes/wiki"})
        self.assertFalse(wm.active(self.hub))
        self.assertTrue(list((self.hub / ".goalie/backups").glob("wiki-migration-*.json")))

    def test_skill_own_vault_is_source_and_cleared_after_switch(self):
        own = self.base / "own-vault"
        self.text(own / "w/atom/自前.md", "---\ntitle: 自前\nkind: atom\nsummary: 概要\n---\n本文\n")
        self.text(own / "p/private/persona/profile.md", "プロファイル")
        self.text(own / "m/memory/記憶.md", "---\ntitle: 記憶\nkind: memory\nid: mem-20261201-001\n"
                                          "status: active\nsummary: 概要\n---\n本文\n")
        registry = self.json(self.registry)
        registry["skill_configs"].update({
            "wiki-use": {"backend": "obsidian", "vault": str(own), "wiki_dir": "w"},
            "persona-use": {"backend": "obsidian", "vault": str(own), "wiki_dir": "p"},
            "ltm-use": {"backend": "obsidian", "vault": str(own), "wiki_dir": "m"}})
        self.write(self.registry, registry)
        ctx, target = self.context()
        wm.migrate(ctx, target, share=True)
        for name in ("atom/自前.md", "private/persona/profile.md", "memory/記憶.md"):
            self.assertTrue((target / name).is_file(), name)
        configs = self.json(self.registry)["skill_configs"]
        self.assertEqual(configs["wiki-use"], {"backend": "obsidian"})
        self.assertEqual(configs["ltm-use"], {"backend": "obsidian"})
        self.assertEqual(configs["persona-use"], {"backend": "obsidian",
                                                  "persona_home": str(target / "private/persona")})

    @unittest.skipUnless(shutil.which("git"), "Git が必要")
    def test_git_exclusion_and_shared_policy(self):
        subprocess.run(["git", "init", "-q", str(self.vault)], check=True)
        ctx, target = self.context()
        subprocess.run(["git", "init", "-q", str(self.hub)], check=True)
        self.text(self.archive / "sources/explicit.md", "---\nvisibility: private\n---\n本文")
        wm.migrate(ctx, target, share=True)
        self.assertFalse((self.hub / ".gitignore").exists())
        def ignored(relative):
            return subprocess.run(["git", "-C", str(self.vault), "check-ignore", "-q",
                                   str((target / relative).relative_to(self.vault))]).returncode
        self.assertTrue((target / "private/sources/explicit.md").is_file())
        self.assertEqual(ignored("private/sources/explicit.md"), 0)
        self.assertEqual(ignored(self.source.relative_to(self.archive)), 1)
        self.assertEqual(ignored(self.archived.relative_to(self.archive)), 1)
        self.assertEqual(ignored("persona/profile.md"), 1)
        self.assertEqual(ignored(self.shared.relative_to(self.archive)), 1)

    @unittest.skipUnless(shutil.which("git"), "Git が必要")
    def test_explicit_all_private(self):
        subprocess.run(["git", "init", "-q", str(self.vault)], check=True)
        ctx, target = self.context()
        wm.migrate(ctx, target, share=False)
        self.assertFalse((target / "sources").exists())
        self.assertTrue((target / "private" / self.shared.relative_to(self.archive)).is_file())
        self.assertEqual(subprocess.run(["git", "-C", str(self.vault), "check-ignore", "-q",
            str((target / "atom/新しい題.md").relative_to(self.vault))]).returncode, 0)

    def test_existing_different_destination_stops_before_switch(self):
        ctx, target = self.context()
        self.text(target / "atom/新しい題.md", "別内容")
        with self.assertRaisesRegex(ValueError, "上書きしません"):
            wm.migrate(ctx, target)
        self.assertEqual(self.json(self.registry)["skill_configs"]["wiki-use"], {"wiki_root": str(self.old)})
        self.assertEqual((target / "atom/新しい題.md").read_text(encoding="utf-8"), "別内容")

    def test_switch_failure_rolls_back_settings_and_retries(self):
        ctx, target = self.context()
        original = (self.hub / wm.SETUP).read_bytes()
        setter = posts._atomic_write
        failed = False
        def fail_once(path, data):
            nonlocal failed
            if path == self.registry and not failed:
                failed = True
                raise OSError("synthetic switch failure")
            return setter(path, data)
        with patch.object(posts, "_atomic_write", side_effect=fail_once):
            with self.assertRaisesRegex(OSError, "switch failure"):
                wm.migrate(ctx, target, share=True)
        self.assertEqual((self.hub / wm.SETUP).read_bytes(), original)
        self.assertFalse(wm.active(self.hub))
        self.assertTrue(target.is_dir())
        # Reproduce a Windows CRLF destination even when run on Linux.
        rewritten = target / "atom/新しい題.md"
        rewritten.write_bytes(rewritten.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
        wm.migrate(wm.discover(self.hub, self.home), target, share=True)
        self.assertEqual(self.json(self.registry)["skill_configs"]["obsidian-use"]["wiki_dir"], "notes/wiki")

    def test_stop_after_receipt_write_recovers_original_bytes(self):
        ctx, target = self.context()
        self.text(target / "wiki/topics/target.md",
                  "---\ntitle: 元の題\nsummary: 概要\n---\n旧内容\n")
        setup = self.hub / wm.SETUP
        before = {p: p.read_bytes() for p in (setup, self.registry, self.hub / wm.CONFIG)}
        old_target = wm.snapshot(target)
        write = wm.runner.write_export_json

        def stop_after_receipt(path, *args, **kwargs):
            result = write(path, *args, **kwargs)
            if path.parent == self.hub / ".goalie/backups":
                raise SystemExit("synthetic stop after receipt write")
            return result

        with patch.object(wm.runner, "write_export_json", side_effect=stop_after_receipt):
            with self.assertRaisesRegex(SystemExit, "after receipt"):
                wm.migrate(ctx, target, share=True)
        self.assertTrue(wm.active(self.hub))
        self.assertNotEqual(setup.read_bytes(), before[setup])
        wm.rollback(self.hub, self.home)
        self.assertFalse(wm.active(self.hub))
        self.assertEqual(wm.snapshot(target), old_target)
        self.assertEqual({p: p.read_bytes() for p in before}, before)
        wm.migrate(wm.discover(self.hub, self.home), target, share=True)
        self.assertEqual(self.json(setup)["settings"]["obsidian_wiki_dir"], "notes/wiki")

    def test_crash_marker_blocks_dagu_and_rollback_restores(self):
        path = self.hub / wm.CONFIG
        old = path.read_bytes()
        new = wm.json_bytes({"keep": 1})
        state = {"version": 1, "settings": [{"path": str(path), "before": wm.encode(old), "after": wm.encode(new)}]}
        self.write(wm.marker(self.hub), state)
        path.write_bytes(new)
        self.assertEqual(stages.run(self.hub, None, None), 3)
        self.assertEqual(stages.batch(self.hub, None), 3)
        wm.rollback(self.hub, self.home)
        self.assertEqual(path.read_bytes(), old)
        self.assertFalse(wm.active(self.hub))


    @unittest.skipUnless(shutil.which("git"), "Git が必要")
    def test_existing_legacy_destination_is_merged_and_backed_up(self):
        subprocess.run(["git", "init", "-q", str(self.vault)], check=True)
        ctx, target = self.context()
        old = target / "wiki/topics/target.md"
        self.text(old, "---\ntitle: 移行先の旧ノート\nsummary: 概要\n---\n移行先の内容\n")
        self.text(target / "private/sources/local.txt", "既存の非共有")
        self.text(target / "sources/a[1].md", "---\nvisibility: private\n---\n非共有")
        old_content = old.read_bytes()
        summary = wm.migrate(ctx, target, dry_run=True, share=True)
        self.assertEqual(summary["destination_existing"], 3)
        self.assertTrue(summary["backup"])
        self.assertEqual(old.read_bytes(), old_content)
        wm.migrate(ctx, target, share=True)
        self.assertFalse(old.exists())
        self.assertIn("移行先の内容", (target / "topic/移行先の旧ノート.md").read_text(encoding="utf-8"))
        self.assertTrue((target / "atom/新しい題.md").is_file())
        self.assertEqual((target / "private/sources/local.txt").read_text(encoding="utf-8"), "既存の非共有")
        backup = next((self.vault / ".goalie-wiki-backups").glob("migration-*/old"))
        self.assertEqual((backup / "wiki/topics/target.md").read_bytes(), old_content)
        self.assertEqual(wm.ignored_files(backup, [Path("sources/a[1].md"), Path("sources/a1.md")]),
                         {Path("sources/a[1].md")})
        self.assertEqual(subprocess.run(["git", "-C", str(self.vault), "check-ignore", "-q",
            str(backup.relative_to(self.vault) / "wiki/topics/target.md")]).returncode, 1)
        self.assertEqual(subprocess.run(["git", "-C", str(self.vault), "check-ignore", "-q",
            str(backup.relative_to(self.vault) / "private/sources/local.txt")]).returncode, 0)

    def test_failed_cutover_restores_existing_legacy_destination(self):
        ctx, target = self.context()
        old = target / "wiki/atoms/target.md"
        self.text(old, "---\ntitle: 移行先の元ノート\nsummary: 概要\n---\n旧版\n")
        original = old.read_bytes()
        setter = posts._atomic_write
        failed = False
        def fail_once(path, data):
            nonlocal failed
            if path == self.registry and not failed:
                failed = True
                raise OSError("synthetic switch failure")
            return setter(path, data)
        with patch.object(posts, "_atomic_write", side_effect=fail_once):
            with self.assertRaisesRegex(OSError, "switch failure"):
                wm.migrate(ctx, target, share=True)
        self.assertEqual(old.read_bytes(), original)
        self.assertFalse((target / "atom/移行先の元ノート.md").exists())
        self.assertFalse(wm.active(self.hub))
        self.assertEqual(self.json(self.registry)["skill_configs"]["obsidian-use"]["wiki_dir"], "llm-wiki")
        self.assertTrue(list((self.vault / ".goalie-wiki-backups").glob("migration-*/partial-*")))

    def test_in_place_migration_of_current_vault_folder(self):
        ctx, _ = self.context()
        self.text(self.archive / "wiki/atoms/current.md", "---\ntitle: 現行旧形式\nsummary: 概要\n---\n本文\n")
        target = wm.destination(ctx, "llm-wiki")
        wm.migrate(ctx, target, share=True)
        self.assertTrue((target / "atom/現行旧形式.md").is_file())
        self.assertTrue((target / "atom/新しい題.md").is_file())
        self.assertEqual(self.json(self.registry)["skill_configs"]["wiki-use"]["backend"], "obsidian")

    def test_migrated_notes_list_through_obsidian_backend(self):
        ctx, target = self.context()
        wm.migrate(ctx, target, share=False)
        script = Path(__file__).resolve().parents[3] / ".github/skills/wiki-use/scripts/knowledge_store.py"
        backend = Path(__file__).resolve().parents[3] / ".github/skills/obsidian-use/scripts/vault.py"
        result = subprocess.run([sys.executable, str(script), "--backend", "obsidian", "--root", str(target),
                                 "--obsidian-wiki-root", "--vault-py", str(backend), "list", "--kind", "atom"],
                                 capture_output=True, encoding="utf-8",
                                 env={**os.environ, "PYTHONIOENCODING": "cp1252"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("新しい題", result.stdout)



    @unittest.skipUnless(shutil.which("git"), "Git が必要")
    def test_persona_and_independent_ltm_to_private_obsidian_backend(self):
        subprocess.run(["git", "init", "-q", str(self.vault)], check=True)
        persona = self.base / "old-persona"
        profile = persona / "profile.md"
        log = persona / "2026-12-24-update.md"
        self.text(profile, "旧プロファイル")
        self.text(log, "まだ反映していない観察")
        memory_root = self.base / "old-memory-store"
        memory = memory_root / "memory/操作の記憶.md"
        self.text(memory, '---\nkind: memory\ntitle: 操作の記憶\nid: mem-20261223-001\nstatus: active\nsummary: 手順\n---\n旧記録\n')
        legacy = self.home / ".kiro/memory/home/work/old-entry.md"
        self.text(legacy, '---\ntitle: 別の記憶\nid: mem-20261223-002\nstatus: active\nsummary: 手順\ntags: [work]\naccess_count: 3\n---\n昔の記録\n')
        reg = self.json(self.registry)
        reg["skill_configs"]["persona-use"] = {"persona_home": str(persona)}
        reg["skill_configs"]["ltm-use"] = {"backend": "folder", "store_root": str(memory_root), "index_dir": str(memory_root / "index")}
        self.write(self.registry, reg)
        ctx, target = self.context()
        wm.migrate(ctx, target, share=True)
        self.assertEqual(profile.read_bytes(), (target / "private/persona/profile.md").read_bytes())
        self.assertEqual(log.read_bytes(), (target / "private/persona/2026-12-24-update.md").read_bytes())
        self.assertEqual((target / "memory/操作の記憶.md").read_bytes(), memory.read_bytes())
        migrated = (target / "memory/別の記憶.md").read_text(encoding="utf-8")
        self.assertIn("mem-20261223-002", migrated)
        self.assertIn("昔の記録", migrated)
        self.assertTrue(legacy.exists())
        for client in wm.AGENTS:
            configs = self.json(self.home / client / "skill-registry.json")["skill_configs"]
            self.assertEqual(configs["persona-use"]["backend"], "obsidian")
            self.assertEqual(configs["persona-use"]["persona_home"], str(target / "private/persona"))
            self.assertEqual(configs["ltm-use"]["backend"], "obsidian")
            self.assertNotIn("store_root", configs["ltm-use"])
            self.assertNotIn("index_dir", configs["ltm-use"])
        for relative in ("private/persona/profile.md", "memory/操作の記憶.md", "memory/別の記憶.md"):
            self.assertEqual(subprocess.run(["git", "-C", str(self.vault), "check-ignore", "-q",
                str((target / relative).relative_to(self.vault))]).returncode, 0 if relative.startswith("private/") else 1)


    def test_only_unmodified_compatible_persona_scripts_are_updated(self):
        scripts = self.home / ".copilot/skills/persona-use/scripts"
        utils = scripts / "persona_utils.py"
        init = scripts / "init_persona.py"
        self.text(utils, "legacy utils")
        self.text(init, "legacy init")
        upgrades = {
            "persona_utils.py": (b"def prepare_persona_home", wm.digest(utils.read_bytes())),
            "init_persona.py": (b"--backend", wm.digest(init.read_bytes())),
        }
        ctx, target = self.context()
        with patch.object(wm, "PERSONA_UPGRADES", upgrades):
            wm.migrate(ctx, target)
        self.assertIn("def prepare_persona_home", utils.read_text(encoding="utf-8"))
        self.assertIn("--backend", init.read_text(encoding="utf-8"))

    def test_distinct_persona_profiles_are_not_silently_overwritten(self):
        for agent, value in ((".copilot", "one"), (".kiro", "two")):
            root = self.base / agent.removeprefix(".")
            self.text(root / "profile.md", value)
            registry = self.home / agent / "skill-registry.json"
            reg = self.json(registry) if registry.exists() else {"skill_configs": {}}
            reg["skill_configs"]["persona-use"] = {"persona_home": str(root)}
            self.write(registry, reg)
        ctx, target = self.context()
        with self.assertRaisesRegex(ValueError, "上書きしません"):
            wm.migrate(ctx, target)
        self.assertFalse(target.exists())

    def test_wizard_start_menu_switches_backend(self):
        with patch.object(system_setup, "setup_home", return_value=self.home), \
             patch.object(system_setup, "interactive", return_value=True), \
             patch("builtins.input", side_effect=["5", str(self.hub), "new-wiki", "", "y", "y"]):
            self.assertEqual(system_setup.start(), 0)
        registry = self.json(self.registry)
        self.assertEqual(registry["skill_configs"]["wiki-use"]["backend"], "obsidian")
        self.assertEqual(registry["skill_configs"]["obsidian-use"]["wiki_dir"], "new-wiki")
        self.assertNotIn("/*", (self.vault / "new-wiki/.gitignore").read_text().splitlines())

    def test_crash_after_renaming_existing_destination_restores_it(self):
        _, target = self.context()
        self.text(target / "wiki/atoms/old.md", "旧内容")
        old = wm.snapshot(target)
        backup = self.vault / ".goalie-wiki-backups/migration-crash/old"
        backup.parent.mkdir(parents=True)
        target.rename(backup)
        state = {"version": 1, "vault": str(self.vault), "target": str(target), "backup": str(backup),
                 "old_destination": old, "new_destination": {}, "settings": []}
        self.write(wm.marker(self.hub), state)
        wm.rollback(self.hub, self.home)
        self.assertEqual(wm.snapshot(target), old)
        self.assertFalse(wm.active(self.hub))

    def test_wizard_cancel_does_not_copy(self):
        with patch.object(system_setup, "setup_home", return_value=self.home), \
             patch("builtins.input", side_effect=[str(self.hub), "notes/wiki", "2", "y", "n"]):
            self.assertEqual(system_setup.migrate_wiki(system_setup.Options()), 130)
        self.assertFalse((self.vault / "notes/wiki").exists())

    def test_installed_copy_migrates_with_recorded_clone(self):
        """install.py で配置したコピーには .github/skills が無い。記録した clone のスキルで移行できる。"""
        import install

        root = self.base / "基準 root"
        with patch.dict(os.environ, {"GOALIE_SETUP_HOME": str(self.home)}):
            installer = install.Installer(root, external_skills=(), local_skills=())
        with redirect_stdout(io.StringIO()):
            self.assertEqual(installer.install_goalie(), "済")
        code = ("import sys, wiki_migration as wm; from pathlib import Path; "
                "ctx = wm.discover(Path(sys.argv[1]), Path(sys.argv[2])); "
                "wm.migrate(ctx, wm.destination(ctx, 'notes/wiki'), share=True)")

        def migrate():
            return subprocess.run([sys.executable, "-B", "-c", code, str(self.hub), str(self.home)],
                                  cwd=root / "tools/goalie", capture_output=True, encoding="utf-8",
                                  env={**os.environ, "PYTHONIOENCODING": "utf-8"})

        result = migrate()                              # clone の記録が無ければ、何も変えずに直し方を示す
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("install.py", result.stderr)
        self.assertFalse((self.vault / "notes/wiki").exists())
        self.assertFalse(wm.active(self.hub))

        system_setup.remember(self.home, install={"source": str(system_setup.REPO)})
        result = migrate()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.vault / "notes/wiki/atom/新しい題.md").is_file())


if __name__ == "__main__":
    unittest.main()
