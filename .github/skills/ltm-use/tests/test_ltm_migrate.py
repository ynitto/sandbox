"""legacy home のコピー移行と競合時の動作を検証する。"""

import json
from pathlib import Path
from unittest.mock import patch

from test_store_backend import IsolatedLtm, parse_note, memory_utils
import ltm_migrate


class LtmMigrationTests(IsolatedLtm):
    def test_dry_run_and_publish(self):
        first = self.legacy(1, "認証の記憶", related="[関連記憶.md]")
        second = self.legacy(2, "関連記憶", category="")
        originals = {path: path.read_bytes() for path in (first, second)}
        target = self.root / "store"
        self.run_main(ltm_migrate, "--dry-run", "--to", str(target))
        self.assertFalse(target.exists())
        self.assertEqual(memory_utils.load_registry(), {})
        self.run_main(ltm_migrate, "--to", str(target))
        notes = target / "memory"
        self.assertEqual(len(list(notes.glob("*.md"))), 2)
        meta, body = parse_note((notes / "認証の記憶.md").read_text(encoding="utf-8"))
        self.assertEqual(meta["category"], "auth")
        self.assertEqual(meta["ltm"]["access_count"], 3)
        self.assertIn("## 関連\n\n- [[関連記憶]]", body)
        self.assertNotIn("related", meta)
        direct, _ = parse_note((notes / "関連記憶.md").read_text(encoding="utf-8"))
        self.assertNotIn("category", direct)
        self.assertEqual(memory_utils.load_config()["backend"], "folder")
        self.assertEqual(Path(memory_utils.get_memory_dir("home")), notes)
        self.assertEqual({path: path.read_bytes() for path in originals}, originals)
        index = target.with_name("store.ltm-index") / ".memory-index.json"
        self.assertTrue(index.is_file())
        self.assertEqual(len(json.loads(index.read_text(encoding="utf-8"))["entries"]), len(originals))

    def test_defaults_to_configured_vault(self):
        self.legacy(1, "Vault へ移す記憶")
        vault = self.root / "vault"
        self.configure(**{"obsidian-use": {"vault": str(vault), "wiki_dir": "wiki"}})
        self.run_main(ltm_migrate)
        notes = vault / "wiki/memory"
        self.assertTrue((notes / "Vault へ移す記憶.md").is_file())
        self.assertEqual(Path(memory_utils.get_memory_dir("home")), notes)
        self.assertEqual(memory_utils.load_config()["backend"], "obsidian")
        self.assertNotIn("store_root", memory_utils.load_config())

    def test_vault_option_is_saved_in_ltm_settings(self):
        self.legacy(1, "Vault へ移す記憶")
        vault = self.root / "vault"
        _, errors = self.run_main(ltm_migrate, "--vault", str(vault), code=1)
        self.assertIn("Vault のフォルダがありません", errors)
        vault.mkdir()
        self.run_main(ltm_migrate, "--vault", str(vault), "--wiki-dir", "wiki")
        self.assertTrue((vault / "wiki/memory/Vault へ移す記憶.md").is_file())
        config = memory_utils.load_config()
        self.assertEqual((config["backend"], config["vault"], config["wiki_dir"]), ("obsidian", str(vault), "wiki"))
        self.assertNotIn("obsidian-use", memory_utils.load_registry()["skill_configs"])

    def test_publish_removes_copies_when_config_save_fails(self):
        self.legacy(1, "認証の記憶")
        self.legacy(2, "関連記憶")
        target = self.root / "store"
        notes = target / "memory"

        def fail_save(config):
            self.assertEqual({path.name for path in notes.glob("*.md")},
                             {"認証の記憶.md", "関連記憶.md"})
            raise OSError("設定の保存失敗")

        with patch.object(memory_utils, "save_config", side_effect=fail_save) as save_config:
            _, errors = self.run_main(ltm_migrate, "--to", str(target), code=1)
        save_config.assert_called_once()
        self.assertIn("設定の保存失敗", errors)
        self.assertEqual(list(target.rglob("*")), [])
        self.assertEqual(memory_utils.load_registry(), {})

    def test_duplicate_titles_stop_migration(self):
        self.legacy(1, "重複", "auth")
        self.legacy(2, "重複", "network")
        _, errors = self.run_main(ltm_migrate, code=1)
        self.assertIn("auth/entry-1.md", errors)
        self.assertIn("network/entry-2.md", errors)
        self.assertEqual(memory_utils.load_registry(), {})

    def test_duplicate_source_ids_identify_both_files(self):
        self.legacy(1, "最初の記憶")
        self.legacy(2, "別の記憶", "network", id="mem-20261201-001")
        destination = self.root / "store"
        for options in (("--dry-run",), ()):
            with self.subTest(options=options):
                _, errors = self.run_main(ltm_migrate, *options, "--to", str(destination), code=1)
                self.assertIn("移行元の記憶 ID", errors)
                self.assertIn("mem-20261201-001", errors)
                self.assertIn("auth/entry-1.md", errors)
                self.assertIn("network/entry-2.md", errors)
                self.assertFalse(destination.exists())
                self.assertEqual(memory_utils.load_registry(), {})

    def test_existing_destination_file_is_preserved(self):
        self.legacy(1, "競合")
        target = self.root / "store/memory/競合.md"
        target.parent.mkdir(parents=True)
        target.write_text("既存", encoding="utf-8")
        self.run_main(ltm_migrate, "--to", str(target.parent.parent), code=1)
        self.assertEqual(target.read_text(encoding="utf-8"), "既存")
        self.assertEqual(memory_utils.load_registry(), {})

    def test_existing_id_under_a_different_title_blocks_migration(self):
        source = self.legacy(1, "移行元")
        source_before = source.read_bytes()
        for backend in ("folder", "obsidian"):
            with self.subTest(backend=backend):
                if backend == "folder":
                    root = self.root / "store"
                    args = ("--to", str(root))
                else:
                    vault = self.root / "vault"
                    root = vault / "wiki"
                    self.configure(**{"obsidian-use": {"vault": str(vault), "wiki_dir": "wiki"}})
                    args = ()
                existing = root / "topic/別の題.md"
                existing.parent.mkdir(parents=True)
                registry_before = memory_utils.load_registry()
                for note_id in ("mem-20261201-001", "MEM-20261201-001", '" mem-20261201-001 "'):
                    contents = (f"---\nkind: topic\ntitle: 別の題\nid: {note_id}\n"
                                "summary: 保存済み\n---\n\n既存のノート\n")
                    existing.write_text(contents, encoding="utf-8")
                    for invocation in (("--dry-run", *args), args):
                        with self.subTest(invocation=invocation, note_id=note_id):
                            _, errors = self.run_main(ltm_migrate, *invocation, code=1)
                            self.assertIn("mem-20261201-001", errors)
                            self.assertIn("別の題.md", errors)
                            self.assertEqual(memory_utils.load_registry(), registry_before)
                            self.assertFalse((root / "memory").exists())
                            self.assertEqual(existing.read_text(encoding="utf-8"), contents)
                            self.assertEqual(source.read_bytes(), source_before)
