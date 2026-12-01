"""フォルダバックエンドの CLI 契約を検証する。"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

STORE = Path(__file__).resolve().parents[1] / "knowledge_store.py"


class KnowledgeStoreTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def cli(self, *args, code=0):
        result = subprocess.run([sys.executable, str(STORE), "--root", str(self.root), *args],
                                capture_output=True, encoding="utf-8")
        self.assertEqual(result.returncode, code, result.stderr)
        if code:
            self.assertEqual(result.stdout, "")
            return json.loads(result.stderr)["error"]
        return json.loads(result.stdout)

    def test_folder_contract(self):
        first = self.cli("put", "--title", "検索", "--kind", "atom", "--summary", "検索の仕組み",
                         "--type", "concept", "--tags", "仕組み,情報", "--aliases", "search",
                         "--sources", "https://example.org", "--meta", '担当="A, B"',
                         "--body", "[[topics/索引.md#章|別名]] と [[未作成]]")
        second = self.cli("put", "--title", "索引", "--kind", "topic", "--summary", "索引の概要",
                          "--body", "[[検索]]")
        note = self.cli("get", "--title", "検索")
        self.assertEqual(first["path"], str(self.root / "atom/検索.md"))
        self.assertEqual(note["frontmatter"], first["frontmatter"])
        self.assertEqual(note["frontmatter"]["担当"], "A, B")
        self.assertIn("[[未作成]]", note["body"])
        self.assertEqual([hit["path"] for hit in self.cli("search", "--query", "検索")],
                         [first["path"], second["path"]])
        self.assertEqual(self.cli("search", "--query", "SEARCH", "--limit", "1")[0]["score"], 60)
        listed = self.cli("list", "--kind", "atom", "--tag", "情報")
        self.assertEqual(listed, [{key: first["frontmatter"].get(key) for key in (
            "title", "kind", "type", "tags", "summary", "created", "updated", "id", "status"
        )} | {"path": first["path"]}])
        self.assertEqual(self.cli("links", "--title", "検索"),
                         {"outgoing": ["索引", "未作成"], "backlinks": ["索引"], "broken": ["未作成"]})
        log = self.cli("log", "--message", "登録\n完了")
        self.assertEqual(Path(log["path"]), self.root / "meta/log.md")
        self.assertRegex(Path(log["path"]).read_text(encoding="utf-8"),
                         r"^- \d{4}-\d{2}-\d{2} \d{2}:\d{2} 登録 完了\n$")

    def test_update_preserves_created_and_unspecified_metadata(self):
        path = self.root / "memory/手順.md"
        path.parent.mkdir()
        path.write_text("---\ntitle: 手順\nkind: memory\ncreated: 2024-02-29\n"
                        "updated: 2024-02-29\nltm:\n  importance: high\n"
                        "labels:\n  - alpha\n  - 'a, b'\n---\n旧本文", encoding="utf-8")
        body = self.root / "body.txt"
        body.write_text("新本文", encoding="utf-8")
        updated = self.cli("put", "--title", "手順", "--kind", "memory", "--summary", "概要",
                           "--id", "mem-20240229-001", "--status", "active", "--body-file", str(body),
                           "--meta", "ltm:share_score=85")
        meta = updated["frontmatter"]
        self.assertEqual(meta["created"], "2024-02-29")
        self.assertNotEqual(meta["updated"], meta["created"])
        self.assertEqual(meta["ltm"], {"importance": "high", "share_score": 85})
        self.assertEqual(meta["labels"], ["alpha", "a, b"])
        self.assertEqual(self.cli("get", "--id", "mem-20240229-001"),
                         {**updated, "body": "新本文"})

    def test_validation_uses_json_stderr(self):
        self.assertIn("--summary", self.cli("put", "--title", "題", "--kind", "memo", code=2))
        base = ("put", "--title", "題", "--kind", "memory", "--summary", "概要")
        self.assertIn("--id", self.cli(*base, "--status", "active", code=2))
        self.assertIn("--status", self.cli(*base, "--id", "mem-20240229-001", code=2))
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertIn("題", self.cli("get", "--title", "題", code=1))

    def test_obsidian_reports_missing_script_and_unsupported_commands(self):
        self.assertIn("vault.py", self.cli("--backend", "obsidian", "--vault-py",
                                          str(self.root / "missing.py"), "get", "--title", "題", code=1))
        self.assertIn("Phase 1", self.cli("--backend", "obsidian", "list", code=2))
