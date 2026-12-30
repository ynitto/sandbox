"""一時レジストリで保存先解決とストア経由の save / recall を確認する。"""

from contextlib import redirect_stderr, redirect_stdout
import hashlib
from io import StringIO
import json
import os
from pathlib import Path
import sys
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import build_index
import embeddings
from knowledge_store import parse_note
import memory_utils
import recall_memory
import save_memory
import similarity
import store_backend


class IsolatedLtm(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.home = self.root / "memory/home"
        scopes = {"home": str(self.home), "shared": str(self.root / "memory/shared")}
        for name, value in {"REGISTRY_PATH": str(self.root / "skill-registry.json"),
                            "SCOPE_DIRS": scopes}.items():
            self.enterContext(patch.object(memory_utils, name, value))
        self.enterContext(patch.dict(os.environ, {"LTM_USE_INDEX_DIR": "",
                                                   "KNOWLEDGE_STORE_INDEX_DIR": ""}))

    def configure(self, **skills):
        Path(memory_utils.REGISTRY_PATH).write_text(json.dumps({"skill_configs": skills}), encoding="utf-8")

    def run_main(self, module, *args, code=0):
        output, errors = StringIO(), StringIO()
        with patch.object(sys, "argv", [module.__file__, *args]), redirect_stdout(output), redirect_stderr(errors):
            if code:
                with self.assertRaises(SystemExit) as error:
                    module.main()
                self.assertEqual(error.exception.code, code, errors.getvalue())
            else:
                module.main()
        return output.getvalue(), errors.getvalue()

    def legacy(self, number, title, category="auth", **fields):
        path = self.home / category / f"entry-{number}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        meta = {"id": f"mem-20261201-{number:03d}", "title": json.dumps(title, ensure_ascii=False),
                "created": '"2026-12-01"', "updated": '"2026-12-01"', "status": "active",
                "scope": "home", "summary": '"認証の要点"', "tags": "[auth]", "access_count": 3,
                "memory_type": "episodic", "consolidated_to": '""', **fields}
        header = "\n".join(f"{key}: {value}" for key, value in meta.items())
        path.write_text(f"---\n{header}\n---\n\n## 学び・結論\n認証の記録\n", encoding="utf-8")
        return path


class StoreBackendTests(IsolatedLtm):
    def test_bom_memory_keeps_category_and_access_metadata(self):
        root = self.root / "store"
        self.configure(**{"ltm-use": {"store_root": str(root)}})
        path = Path(save_memory.save_memory("auth", "認証手順", "認証の要点", "認証の記録", ["auth"]))
        path.write_text(path.read_text(encoding="utf-8"), encoding="utf-8-sig")
        self.run_main(build_index, "--force")
        output, _ = self.run_main(recall_memory, "認証", "--category", "auth", "--json")
        self.assertEqual(json.loads(output)["count"], 1)
        meta, _ = parse_note(path.read_text(encoding="utf-8-sig"))
        self.assertEqual(meta["ltm"]["access_count"], 1)


    @unittest.skipUnless(shutil.which("git"), "Git が必要")
    def test_obsidian_home_memory_git_exclusion(self):
        vault = self.root / "vault"
        vault.mkdir()
        subprocess.run(["git", "init", "-q", str(vault)], check=True)
        root = vault / "notes/wiki"
        root.mkdir(parents=True)
        config = {"backend": "obsidian"}
        registry = {"skill_configs": {"obsidian-use": {"vault": str(vault), "wiki_dir": "notes/wiki"}}}
        data = store_backend.store_call(config, registry, "put", "--kind", "memory",
                                        "--title", "Private note", "--id", "mem-20261224-001",
                                        "--status", "active", "--summary", "dummy", "--body", "home record")
        note = Path(data["path"])
        self.assertTrue(note.is_file())
        self.assertEqual(subprocess.run(["git", "-C", str(vault), "check-ignore", "-q",
                                         str(note.relative_to(vault))]).returncode, 0)
        original = note.read_bytes()
        subprocess.run(["git", "-C", str(vault), "add", "-f", str(note)], check=True)
        with self.assertRaisesRegex(RuntimeError, "Git 除外"):
            store_backend.store_call(config, registry, "put", "--kind", "memory",
                                     "--title", "Private note", "--id", "mem-20261224-001",
                                     "--status", "active", "--summary", "changed", "--body", "changed")
        self.assertEqual(note.read_bytes(), original)

    def test_invalid_obsidian_config(self):
        for value in ({"vault": 123}, {"vault": str(self.root), "wiki_dir": ["bad"]}, "bad"):
            with self.subTest(value=value), self.assertRaises(RuntimeError):
                store_backend.resolve_store_root({"backend": "obsidian"},
                                                 {"skill_configs": {"obsidian-use": value}})

    def test_own_vault_works_without_obsidian_use(self):
        own, shared = self.root / "own", self.root / "shared"
        registry = {"skill_configs": {"obsidian-use": {"vault": str(shared), "wiki_dir": "custom"}}}
        for config, settings, expected in (
                ({"vault": str(own)}, {}, own / "llm-wiki"),
                ({"vault": str(own)}, registry, own / "llm-wiki"),
                ({"vault": str(own), "wiki_dir": "w"}, registry, own / "w"),
                ({"wiki_dir": "w"}, registry, shared / "w"),
                ({}, registry, shared / "custom")):
            with self.subTest(config=config, settings=settings):
                self.assertEqual(store_backend.resolve_backend(config, settings), "obsidian")
                self.assertEqual(store_backend.resolve_store_root(config, settings), expected)

    def test_save_and_recall_with_ltm_settings_only(self):
        vault = self.root / "vault"
        vault.mkdir()
        self.configure(**{"ltm-use": {"backend": "obsidian", "vault": str(vault)}})
        path = Path(save_memory.save_memory("auth", "認証手順", "認証の要点", "認証の記録", ["auth"]))
        self.assertEqual(path, vault / "llm-wiki/memory/認証手順.md")
        output, _ = self.run_main(recall_memory, "認証", "--json")
        self.assertEqual(json.loads(output)["count"], 1)

    def test_resolution(self):
        vault = self.root / "vault"
        self.configure(**{"obsidian-use": {"vault": str(vault)}})
        registry = memory_utils.load_registry()
        self.assertFalse(store_backend.store_mode(memory_utils.load_config()))
        self.assertEqual(memory_utils.get_memory_dir("home"), str(self.home))
        self.assertEqual(store_backend.resolve_backend({}, registry), "obsidian")
        self.assertEqual(store_backend.resolve_backend({}, {}), "folder")
        explicit = {"backend": "folder", "store_root": str(self.root / "store")}
        self.assertEqual(store_backend.resolve_backend(explicit, registry), "folder")
        self.assertEqual(store_backend.notes_dir(explicit, registry), self.root / "store/memory")
        notes = vault / "llm-wiki/memory"
        self.assertEqual(store_backend.notes_dir({}, registry), notes)
        digest = hashlib.sha1(str(notes).encode()).hexdigest()[:12]
        self.assertEqual(store_backend.index_dir({}, registry, notes), self.root / ".ltm-use/index" / digest)
        with patch.dict(os.environ, {"LTM_USE_INDEX_DIR": str(self.root / "env-index")}):
            config = {"index_dir": str(self.root / "configured-index")}
            self.assertEqual(store_backend.index_dir(config, registry, notes), self.root / "configured-index")
            self.assertEqual(store_backend.index_dir({}, registry, notes), self.root / "env-index")

    def test_save_recall_and_indexes(self):
        root = self.root / "store"
        self.configure(**{"ltm-use": {"backend": "folder", "store_root": str(root)}})
        self.run_main(save_memory, "--title", "認証手順", "--summary", "認証の手順",
                      "--content", "最初の記録", "--category", "auth", "--non-interactive")
        notes = root / "memory"
        path = notes / "認証手順.md"
        memory_utils.update_frontmatter_fields(str(path), {"updated": "2020-01-01"})
        original, _ = parse_note(path.read_text(encoding="utf-8"))
        output, _ = self.run_main(recall_memory, "認証", "--category", "auth", "--json")
        self.assertEqual(json.loads(output)["results"][0]["id"], original["id"])
        tracked, _ = parse_note(path.read_text(encoding="utf-8"))
        self.assertEqual(tracked["updated"], original["updated"])
        self.assertEqual(tracked["ltm"]["access_count"], 1)
        self.run_main(save_memory, "--title", "認証手順", "--summary", "認証の更新",
                      "--content", "差し替え", "--category", "auth", "--non-interactive")
        updated, body = parse_note(path.read_text(encoding="utf-8"))
        self.assertEqual(updated["id"], original["id"])
        self.assertEqual(updated["ltm"]["access_count"], 1)
        self.assertIn("差し替え", body)
        self.run_main(save_memory, "--update", str(path), "--importance", "high", "--summary", "改訂")
        updated, _ = parse_note(path.read_text(encoding="utf-8"))
        self.assertEqual(updated["summary"], "改訂")
        self.assertEqual(updated["ltm"]["importance"], "high")
        index = self.root / "store.ltm-index"
        self.assertEqual(Path(memory_utils.get_index_path(str(notes))).parent, index)
        self.assertTrue((index / memory_utils.INDEX_FILENAME).is_file())
        output, _ = self.run_main(build_index, "--force")
        self.assertIn(str(index), output)
        corpus = Path(similarity.get_corpus_path(str(notes)))
        self.assertEqual(corpus.parent, index)
        self.assertTrue(corpus.is_file())
        self.assertFalse(embeddings.enabled(str(notes)))
        embeddings.save_embeddings(str(notes), {"vectors": {}})
        self.assertEqual(Path(embeddings.get_embeddings_path(str(notes))).parent, index)
        self.assertEqual(list(notes.iterdir()), [path])

    def test_skipped_note_warning_reaches_caller(self):
        root = self.root / "store"
        (root / "memory").mkdir(parents=True)
        (root / "memory/壊れ.md").write_text("---\nsummary: [閉じない\n  続き\n---\n", encoding="utf-8")
        self.configure(**{"ltm-use": {"store_root": str(root)}})
        errors = StringIO()
        with redirect_stderr(errors):
            notes = store_backend.store_call(memory_utils.load_config(), memory_utils.load_registry(), "list")
        self.assertEqual(notes, [])
        self.assertIn("壊れ.md", errors.getvalue())

    def test_store_root_takes_precedence_over_vault(self):
        root = self.root / "store"
        self.configure(**{"ltm-use": {"store_root": str(root)},
                          "obsidian-use": {"vault": str(self.root / "vault")}})
        config = memory_utils.load_config()
        registry = memory_utils.load_registry()
        self.assertEqual(store_backend.resolve_backend(config, registry), "folder")
        self.assertEqual(store_backend.resolve_store_root(config, registry), root)

    def test_same_title_save_aborts_when_get_fails(self):
        root = self.root / "store"
        self.configure(**{"ltm-use": {"backend": "folder", "store_root": str(root)}})
        title = "認証手順"
        mem_id = "mem-20261201-001"
        failure = OSError("読み込み失敗")
        with patch.object(store_backend, "store_call",
                          side_effect=[[{"title": title, "id": mem_id}], failure]) as store_call:
            with self.assertRaisesRegex(RuntimeError, f"既存の記憶「{title}」を取得できないため保存を中止しました") as error:
                save_memory.save_memory("auth", title, "認証の手順", "差し替え", ["auth"])
        self.assertIs(error.exception.__cause__, failure)
        self.assertEqual([call.args[2:] for call in store_call.call_args_list],
                         [("list", "--kind", "memory"), ("get", f"--id={mem_id}")])

    def test_access_count_update_preserves_unknown_frontmatter(self):
        path = self.root / "memory.md"
        path.write_text(
            "---\nkind: memory\ntitle: 認証手順\ncustom_key: 保持する値\n"
            "ltm:\n  access_count: 3\n  user_rating: 2\n  importance: high\n"
            "---\n\n認証の記録\n",
            encoding="utf-8",
        )
        expected, body = parse_note(path.read_text(encoding="utf-8"))
        expected["ltm"]["access_count"] = 4

        memory_utils.update_frontmatter_fields(str(path), {"access_count": 4})

        self.assertEqual(parse_note(path.read_text(encoding="utf-8")), (expected, body))

    def test_same_title_save_preserves_archived_status_and_ltm_fields(self):
        root = self.root / "store"
        self.configure(**{"ltm-use": {"backend": "folder", "store_root": str(root)}})
        args = ("--title", "認証手順", "--summary", "認証の手順",
                "--category", "auth", "--non-interactive", "--no-dedup")
        self.run_main(save_memory, *args, "--content", "最初の記録")
        path = root / "memory/認証手順.md"
        memory_utils.update_frontmatter_fields(str(path), {
            "status": "archived", "access_count": 3, "user_rating": 2,
        })

        self.run_main(save_memory, *args, "--content", "差し替え")

        updated, body = parse_note(path.read_text(encoding="utf-8"))
        self.assertEqual(updated["status"], "archived")
        self.assertEqual(updated["ltm"]["access_count"], 3)
        self.assertEqual(updated["ltm"]["user_rating"], 2)
        self.assertIn("差し替え", body)
