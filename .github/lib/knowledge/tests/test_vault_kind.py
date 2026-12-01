"""一時 Vault で旧形式との互換性と共通 CLI からの委譲を確認する。"""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_knowledge_store import STORE

VAULT = STORE.parents[2] / "skills/obsidian-use/scripts/vault.py"


class VaultKindTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.vault = self.root / "vault"
        self.wiki = self.vault / "wiki"
        self.env = {**os.environ, "OBSIDIAN_USE_AGENT_HOME": str(self.root / "agent"),
                    "OBSIDIAN_USE_HOME": str(self.root / "state"),
                    "OBSIDIAN_CLI": str(self.root / "no-obsidian"),
                    "KNOWLEDGE_STORE_VAULT_PY": str(VAULT)}
        self.run_cli(VAULT, "init", "--vault", str(self.vault), "--wiki-dir", "wiki")
        self.legacy = self.wiki / "knowledge/旧ノート.md"
        self.original = ("---\r\ntitle: 旧ノート\r\nscope: knowledge\r\ntype: concept\r\n"
                         "summary: 元の要約\r\ncustom:\r\n  - 残す # コメント\r\n"
                         "---\r\n\r\n本文 [[未作成]]\r\n").encode()
        self.legacy.write_bytes(self.original)
        self.memo = self.wiki / "projects/legacy.md"
        self.memo.write_text("---\ntitle: 旧メモ\nkind: tip\n---\n", encoding="utf-8")
        self.log = self.wiki / "meta/log.md"
        self.schema = self.wiki / "SCHEMA.md"

    def run_cli(self, script, *args):
        proc = subprocess.run([sys.executable, str(script), *args], env=self.env,
                              capture_output=True, encoding="utf-8")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout

    def vault_json(self, *args):
        return json.loads(self.run_cli(VAULT, *args))

    def store_json(self, *args):
        return json.loads(self.run_cli(STORE, "--backend", "obsidian", *args))

    def test_legacy_search_and_list_before_migration(self):
        self.assertEqual(self.vault_json("search", "元の要約", "--json")["paths"],
                         ["wiki/knowledge/旧ノート.md"])
        items = {entry["title"]: entry for entry in self.vault_json("list")}
        self.assertIsNone(items["旧ノート"]["kind"])
        self.assertEqual(items["旧メモ"]["kind"], "tip")
        self.assertEqual(self.vault_json("list", "--kind", "atom"), [])

    def test_dry_run_and_migration_change_only_kind_line(self):
        log_before, schema_before, memo_before = (p.read_bytes() for p in (self.log, self.schema, self.memo))
        self.assertEqual(self.vault_json("migrate-kind", "--dry-run"), ["wiki/knowledge/旧ノート.md"])
        self.assertEqual(self.legacy.read_bytes(), self.original)
        self.assertEqual(self.vault_json("migrate-kind"), ["wiki/knowledge/旧ノート.md"])
        self.assertEqual(self.legacy.read_bytes(), self.original.replace(b"---\r\n", b"---\r\nkind: atom\r\n", 1))
        self.assertEqual(self.vault_json("migrate-kind"), [])
        self.assertEqual([item["title"] for item in self.vault_json("list", "--kind", "atom")], ["旧ノート"])
        self.assertEqual([p.read_bytes() for p in (self.log, self.schema, self.memo)],
                         [log_before, schema_before, memo_before])

    def test_creation_writes_kind_and_preserves_memo_subtype(self):
        self.run_cli(VAULT, "note", "--title", "記事", "--body", "要点")
        self.run_cli(VAULT, "note", "--scope", "env", "--title", "環境", "--body", "要点", "--kind", "topic")
        self.run_cli(VAULT, "memo", "--scope", "project", "--kind", "tip", "--name", "new-tip",
                     "--title", "プロジェクト", "--detail", "要点", "--cwd", str(self.root))
        self.assertEqual([item["title"] for item in self.vault_json("list", "--kind", "atom")], ["記事"])
        self.assertEqual([item["title"] for item in self.vault_json("list", "--kind", "topic")], ["環境"])
        meta = self.store_json("get", "--title", "プロジェクト")["frontmatter"]
        self.assertEqual((meta["kind"], meta["memo_kind"]), ("memo", "tip"))

    def test_store_delegation(self):
        self.vault_json("migrate-kind")
        earlier = self.wiki / "envs/先に並ぶ.md"
        earlier.write_text("---\nkind: memo\nsummary: 元の要約\n---\n", encoding="utf-8")
        memory = self.wiki / "knowledge/ID.md"
        memory.write_text("---\nid: mem-20261201-001\nkind: memory # 種別\ntags:\n"
                          "  - 一覧 # タグ\n---\n", encoding="utf-8")
        self.assertEqual(self.vault_json("list", "--kind", "memory")[0]["tags"], ["一覧"])
        self.assertEqual(self.store_json("get", "--id", "mem-20261201-001")["path"], str(memory))
        note = self.store_json("get", "--title", "旧ノート")
        self.assertEqual(note["path"], str(self.legacy))
        self.assertEqual(note["frontmatter"]["custom"], ["残す"])
        self.assertEqual(self.store_json("search", "--query", "元の要約", "--kind", "atom", "--limit", "1"),
                         [{"title": "旧ノート", "kind": "atom", "summary": "元の要約",
                           "path": str(self.legacy), "score": None}])
        self.assertEqual(self.store_json("links", "--title", "旧ノート"),
                         {"outgoing": ["未作成"], "backlinks": [], "broken": ["未作成"]})
        self.assertEqual(self.store_json("log", "--message", "契約確認"), {"path": str(self.log)})
        self.assertIn("契約確認", self.log.read_text(encoding="utf-8"))

    def test_store_search_uses_vault_selection(self):
        # 委譲先の検索結果と読み取り時点の kind が異なっても、選択は委譲先に従う。
        stub = self.root / "search_stub.py"
        stub.write_text(
            "import json, sys\n"
            "assert sys.argv[1:] == "
            "['search', '--json', '--paths', '--limit', '1', '--kind', 'atom', '--', '要約']\n"
            f"print(json.dumps({{'paths': [{str(self.legacy)!r}]}}))\n",
            encoding="utf-8",
        )
        self.assertEqual(self.store_json("--vault-py", str(stub), "search", "--query", "要約",
                                         "--kind", "atom", "--limit", "1"),
                         [{"title": "旧ノート", "kind": None, "summary": "元の要約",
                           "path": str(self.legacy), "score": None}])

    def test_contract_links_fall_back_when_label_is_missing(self):
        spec = importlib.util.spec_from_file_location("knowledge_test_vault", VAULT)
        vault = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(vault)
        cfg = {"vault": self.vault, "wiki_dir": "wiki"}
        # グラフ作成後に本文からリンクが消えた状態を再現する。
        graph = {"names": {}, "out": {self.legacy: ["旧リンク"]}}
        self.legacy.write_text("---\ntitle: 旧ノート\n---\n本文\n", encoding="utf-8")
        with patch.object(vault, "link_graph", return_value=graph):
            self.assertEqual(vault.links(cfg, "旧ノート", contract=True),
                             {"outgoing": ["旧リンク"], "backlinks": [], "broken": ["旧リンク"]})
            self.assertEqual(vault.links(cfg, "旧ノート")["outgoing"], ["旧リンク（ノートが無い）"])
