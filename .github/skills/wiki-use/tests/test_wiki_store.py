"""フォルダへの移行と wiki-use の保存 I/O を CLI 経由で検証する。"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
VAULT = SCRIPTS.parents[1] / "obsidian-use/scripts/vault.py"


class WikiStoreTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.agent = self.root / ".claude"
        self.scripts = self.agent / "skills/wiki-use/scripts"
        shutil.copytree(SCRIPTS, self.scripts, ignore=shutil.ignore_patterns("__pycache__"))
        self.registry = self.agent / "skill-registry.json"
        self.legacy = self.root / "legacy"
        self.destination = self.root / "legacy-store"
        self.settings = {"skill_configs": {"wiki-use": {"wiki_root": str(self.legacy), "custom": True},
                                           "other": {"keep": "値"}}, "version": 1}
        self.registry.write_text(json.dumps(self.settings), encoding="utf-8")
        self.env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1",
                    "KNOWLEDGE_STORE_VAULT_PY": str(self.root / "missing-vault.py"),
                    "KNOWLEDGE_STORE_INDEX_DIR": str(self.root / "external-index")}
        for path, content in {
            "wiki/atoms/old-atom.md": "---\ntitle: 青い記事\ntype: concept\nsummary: 記事の概要\n"
                                      "sources: [本]\n---\n本文 [[old-topic]] と [[未作成]]\n",
            "wiki/topics/old-topic.md": "---\ntitle: 青い話題\nsummary: 話題の概要\n"
                                        "updated: 2026-12-01\n---\n本文 [[old-atom]]\n",
            "SCHEMA.md": "# オリジナル規約\n",
            "log.md": "# Wiki 操作ログ\n\n- 元の記録\n",
            "wiki/meta/hot.md": "# Hot\n",
            "wiki/meta/queries.md": "# Queries\n",
        }.items():
            target = self.legacy / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")

    def run_cli(self, script, *args, status=0):
        proc = subprocess.run([sys.executable, str(self.scripts / f"{script}.py"), *args],
                              cwd=self.root, env=self.env, capture_output=True, encoding="utf-8")
        self.assertEqual(proc.returncode, status, proc.stdout + proc.stderr)
        return proc

    def snapshot(self, root):
        return {path.relative_to(root): path.read_bytes() for path in root.rglob("*") if path.is_file()}

    def test_migrate_then_search_log_index_hot_and_lint_without_obsidian(self):
        before = self.snapshot(self.legacy)
        output = self.run_cli("wiki_migrate").stdout
        self.assertIn("atom: 1 件, topic: 1 件", output)
        expected_config = self.settings
        expected_config["skill_configs"]["wiki-use"].update(backend="folder", store_root=str(self.destination))
        self.assertEqual(json.loads(self.registry.read_text(encoding="utf-8")), expected_config)
        self.assertEqual(self.snapshot(self.legacy), before)
        for old, new in (("SCHEMA.md", "SCHEMA.md"), ("log.md", "meta/log.md"),
                         ("wiki/meta/hot.md", "meta/hot.md"), ("wiki/meta/queries.md", "meta/queries.md")):
            self.assertEqual((self.destination / new).read_bytes(), before[Path(old)])
        for name in ("atom/青い記事.md", "topic/青い話題.md"):
            self.assertTrue((self.destination / name).is_file())
        result = json.loads(self.run_cli("wiki_query", "search", "青い", "--category", "atoms", "--json").stdout)
        note, = result["results"]
        self.assertEqual(note["id"], "atom/青い記事")
        self.assertEqual(note["title"], "青い記事")
        self.assertIn("青い話題", note["related"])
        self.assertIn("本文", self.run_cli("wiki_query", "search", "青い記事").stdout)

        self.run_cli("wiki_ingest", "log", "--source", "転記", "--pages-created", "1")
        self.assertIn("転記", (self.destination / "meta/log.md").read_text(encoding="utf-8"))
        self.run_cli("wiki_ingest", "update-index")
        listing = self.destination / "index.md"
        self.assertIn("[[青い記事]] — 記事の概要（concept, 1 source）", listing.read_text(encoding="utf-8"))
        listing.write_text("# Wiki インデックス\n\n## atoms\n<!-- 手動の注記 -->\n\n## topics\n",
                           encoding="utf-8")
        output = self.run_cli("wiki_lint", "--fix").stdout
        self.assertIn("孤立ページ", output)
        self.assertIn("リンク切れ: atom/青い記事.md → [[未作成]]", output)
        self.assertIn("短小ページ", output)
        self.assertNotIn("→ [[青い話題]]", output)
        self.assertNotIn("孤立ページ", self.run_cli("wiki_lint").stdout)
        self.assertIn("<!-- 手動の注記 -->", listing.read_text(encoding="utf-8"))
        self.run_cli("wiki_ingest", "update-hot")
        self.assertIn("[[青い話題]] — 2026-12-01", self.run_cli("wiki_query", "hot").stdout)
        self.run_cli("wiki_ingest", "init-batches", "--source", str(self.legacy / "wiki/atoms"))
        self.assertTrue((self.destination / ".wiki-batch-state.json").is_file())
        self.assertEqual(self.snapshot(self.legacy), before)
        self.assertIn("既にストア経由", self.run_cli("wiki_migrate", status=1).stderr)

    def test_search_regression_failure_keeps_registry_and_destination_intact(self):
        store = self.scripts / "knowledge_store.py"
        store.rename(store.with_name("real_store.py"))
        store.write_text(
            "import runpy, sys\nfrom pathlib import Path\n"
            "if 'search' in sys.argv[1:]:\n    print('[]')\n"
            "else:\n    runpy.run_path(str(Path(__file__).with_name('real_store.py')), run_name='__main__')\n",
            encoding="utf-8",
        )
        before = self.snapshot(self.legacy)
        registry = self.registry.read_bytes()
        failed = self.run_cli("wiki_migrate", "--to", str(self.destination), status=1)
        self.assertIn("検索回帰", failed.stderr)
        self.assertEqual(self.registry.read_bytes(), registry)
        self.assertFalse(self.destination.exists())
        self.assertEqual(self.snapshot(self.legacy), before)

    def test_dry_run_and_existing_notes(self):
        before = self.snapshot(self.root)
        self.assertIn("検証完了", self.run_cli("wiki_migrate", "--dry-run").stdout)
        self.assertEqual(self.snapshot(self.root), before)
        (self.destination / "atom").mkdir(parents=True)
        existing = self.destination / "atom/既存.md"
        existing.write_text("原文", encoding="utf-8")
        self.assertIn("既にノート", self.run_cli("wiki_migrate", status=1).stderr)
        self.assertEqual(existing.read_text(encoding="utf-8"), "原文")
        self.assertEqual(self.registry.read_bytes(), before[Path(".claude/skill-registry.json")])

    def test_folder_initialization_and_explicit_mode(self):
        self.assertIn("wiki_root", self.run_cli("wiki_utils", "config").stdout)
        self.run_cli("wiki_init", "--non-interactive", "--backend", "folder", "--store-root", "new")
        config = json.loads(self.registry.read_text(encoding="utf-8"))["skill_configs"]["wiki-use"]
        self.assertEqual(config, {"backend": "folder", "store_root": str(self.root / "new"),
                                  "wiki_root": str(self.root / "new")})
        self.assertTrue((self.root / "new/memory").is_dir())
        self.assertTrue((self.root / "new/meta").is_dir())
        self.assertIn("## topics", (self.root / "new/index.md").read_text(encoding="utf-8"))
        self.assertIn("store_root", self.run_cli("wiki_utils", "config").stdout)

    def test_obsidian_mode_uses_configured_wiki_dir(self):
        vault = self.root / "vault"
        wiki = vault / "custom"
        knowledge = wiki / "knowledge"
        knowledge.mkdir(parents=True)
        note = knowledge / "題.md"
        note.write_text("---\ntitle: 題\nkind: atom\nsummary: 要点\n---\nObsidian 本文", encoding="utf-8")
        self.env.update(KNOWLEDGE_STORE_VAULT_PY=str(VAULT),
                        OBSIDIAN_USE_AGENT_HOME=str(self.agent), OBSIDIAN_CLI=str(self.root / "missing-cli"))
        self.settings["skill_configs"]["obsidian-use"] = {"vault": str(vault), "wiki_dir": "custom"}
        self.registry.write_text(json.dumps(self.settings), encoding="utf-8")
        # Obsidian の共有設定だけではレガシー Wiki が切り替わらない。
        self.assertIn("青い記事", self.run_cli("wiki_query", "search", "青い").stdout)
        self.settings["skill_configs"]["wiki-use"]["store_root"] = str(self.destination)
        self.registry.write_text(json.dumps(self.settings), encoding="utf-8")
        result = json.loads(self.run_cli("wiki_query", "search", "Obsidian", "--json").stdout)
        self.assertEqual(result["results"][0]["id"], "knowledge/題")
        self.run_cli("wiki_ingest", "update-index")
        self.run_cli("wiki_ingest", "update-index")
        self.assertIn("[[題]]", (wiki / "index.md").read_text(encoding="utf-8"))
