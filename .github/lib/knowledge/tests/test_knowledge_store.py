"""フォルダバックエンドの CLI 契約を検証する。"""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

STORE = Path(__file__).resolve().parents[1] / "knowledge_store.py"


class KnowledgeStoreTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "notes"
        self.root.mkdir()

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
        hits = self.cli("search", "--query", "検索")
        self.assertEqual([hit["path"] for hit in hits], [first["path"], second["path"]])
        self.assertTrue(all(hit["score"] > 0 for hit in hits))
        alias_hit, = self.cli("search", "--query", "SEARCH", "--limit", "1")
        self.assertEqual(alias_hit["path"], first["path"])
        self.assertGreater(alias_hit["score"], 0)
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

    def test_log_appends_on_a_new_line_after_existing_entry(self):
        path = self.fixture("meta/log.md", "# 操作ログ\n\n- 既存の記録")
        self.cli("log", "--message", "新しい記録")
        self.assertRegex(path.read_text(encoding="utf-8"),
                         r"\A# 操作ログ\n\n- 既存の記録\n- \d{4}-\d{2}-\d{2} \d{2}:\d{2} 新しい記録\n\Z")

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

    def fixture(self, relative, text):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_inline_tags_keep_hashes(self):
        self.fixture("atom/題.md", "---\ntitle: 題\ntags: [#a, #b] # コメント\n---\n")
        self.assertEqual(self.cli("get", "--title", "題")["frontmatter"]["tags"], ["#a", "#b"])

    def test_inline_list_quotes_only_wrap_an_entire_item(self):
        self.fixture("atom/題.md", "---\ntitle: 題\nkind: atom\n"
                     "tags: [Alzheimer's, AD, it's, \"a, b\", 'it''s, quoted', C:\\, next] # comment\n"
                     'aliases: [plain"quote, second, other"quote]\n'
                     "---\n本文\n")
        expected = ["Alzheimer's", "AD", "it's", "a, b", "it's, quoted", "C:\\", "next"]
        note = self.cli("get", "--title", "題")
        self.assertEqual(note["frontmatter"]["tags"], expected)
        self.assertEqual(note["frontmatter"]["aliases"], ['plain"quote', "second", 'other"quote'])
        self.cli("put", "--title", "題", "--kind", "atom", "--summary", "概要")
        reread = self.cli("get", "--title", "題")
        self.assertEqual(reread["frontmatter"]["tags"], expected)
        self.assertEqual(reread["frontmatter"]["aliases"], ['plain"quote', "second", 'other"quote'])

    def test_plain_apostrophe_does_not_swallow_inline_comment(self):
        self.fixture("atom/題.md", "---\ntitle: 題\nsummary: Alzheimer's # don't include comment\n"
                     "tags:\n  - it's fine # don't include comment\n---\n")
        meta = self.cli("get", "--title", "題")["frontmatter"]
        self.assertEqual(meta["summary"], "Alzheimer's")
        self.assertEqual(meta["tags"], ["it's fine"])

    def test_quoted_summary_round_trip(self):
        for summary, quoted in (('# 見出し', '"# 見出し"'), ("要約 # 印", "'要約 # 印'")):
            with self.subTest(summary=summary):
                self.fixture("atom/題.md", f"---\ntitle: 題\nsummary: {quoted} # コメント\n---\n")
                self.assertEqual(self.cli("get", "--title", "題")["frontmatter"]["summary"], summary)
                self.cli("put", "--title", "題", "--kind", "atom", "--summary", summary)
                self.assertEqual(self.cli("get", "--title", "題")["frontmatter"]["summary"], summary)

    def test_links_read_escaped_pipe_in_table(self):
        self.cli("put", "--title", "題", "--kind", "atom", "--summary", "概要",
                 "--body", "| 参照 |\n| --- |\n| [[題\\|別名]] [[atom/無い\\|x]] [[見出し付き#節\\|y]] |")
        self.assertEqual(self.cli("links", "--title", "題"),
                         {"outgoing": ["題", "無い", "見出し付き"], "backlinks": [], "broken": ["無い", "見出し付き"]})

    def test_links_ignore_code(self):
        self.cli("put", "--title", "題", "--kind", "atom", "--summary", "概要",
                 "--body", "`[[例]]` と [[本物]]\n\n```bash\nif [[ -f a ]]; then :; fi\n```\n")
        self.assertEqual(self.cli("links", "--title", "題"),
                         {"outgoing": ["本物"], "backlinks": [], "broken": ["本物"]})

    def test_links_do_not_resolve_untitled_notes(self):
        self.fixture("atom/題.md", "---\ntitle: 題\n---\n[[none]]")
        path = self.fixture("atom/無題.md", "---\nkind: atom\n---\n")
        expected = {"outgoing": ["none"], "backlinks": [], "broken": ["none"]}
        self.assertEqual(self.cli("links", "--title", "題"), expected)
        path.write_text("[[題]]", encoding="utf-8")
        self.assertEqual(self.cli("links", "--title", "題"), expected)

    def test_memory_rejects_invalid_id_and_status(self):
        base = ("put", "--title", "題", "--kind", "memory", "--summary", "概要")
        for note_id, status, flag in (("mem-20240229-01", "active", "--id"),
                                      ("mem-20240229-001", "draft", "--status")):
            with self.subTest(flag=flag):
                self.assertIn(flag, self.cli(*base, "--id", note_id, "--status", status, code=2))
                self.assertEqual(list(self.root.iterdir()), [])

    def test_get_reads_literal_summary(self):
        self.fixture("atom/題.md", "---\ntitle: 題\nsummary: | # コメント\n"
                     "  一行目\n\n  # 二行目\nkind: atom\n---\n本文\n")
        note = self.cli("get", "--title", "題")
        self.assertEqual(note["frontmatter"]["summary"], "一行目\n\n# 二行目\n")
        self.assertEqual(note["frontmatter"]["kind"], "atom")
        self.assertEqual(note["body"], "本文\n")

    def test_block_scalar_indicators_follow_yaml(self):
        self.fixture("atom/題.md", "---\ntitle: 題\nstrip: |-\n  一行目\n  二行目\n\n"
                     "keep: |+\n  残す\n\n\nclip: >2-\n  畳む\n  行\n\n  段落\n    字下げ\n"
                     "  末尾\nfold: >\n  a\n  b\n---\n")
        meta = self.cli("get", "--title", "題")["frontmatter"]
        self.assertEqual(meta["strip"], "一行目\n二行目")
        self.assertEqual(meta["keep"], "残す\n\n\n")
        self.assertEqual(meta["clip"], "畳む 行\n段落\n  字下げ\n末尾")
        self.assertEqual(meta["fold"], "a b\n")

    def test_block_scalar_note_does_not_stop_search(self):
        self.fixture("atom/題.md", "---\ntitle: 題\nkind: atom\nsummary: |-\n  検索の要約\n---\n本文\n")
        self.cli("put", "--title", "別", "--kind", "atom", "--summary", "別の要約")
        self.assertEqual([note["title"] for note in self.cli("list")], ["別", "題"])
        self.assertEqual(self.cli("list", "--kind", "atom")[1]["summary"], "検索の要約")
        self.assertEqual([hit["title"] for hit in self.cli("search", "--query", "要約")], ["別", "題"])

    def test_unreadable_note_is_skipped_with_warning(self):
        self.cli("put", "--title", "良い", "--kind", "atom", "--summary", "読める要約")
        self.fixture("atom/壊れ.md", "---\ntitle: 壊れ\nsummary: [閉じない\n  続き\n---\n")
        (self.root / "atom/文字化け.md").write_bytes(b"---\ntitle: \xff\n---\n")
        for args in (("list",), ("search", "--query", "要約"), ("index",), ("get", "--title", "良い")):
            with self.subTest(args=args):
                result = subprocess.run([sys.executable, str(STORE), "--root", str(self.root), *args],
                                        capture_output=True, encoding="utf-8")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("壊れ.md", result.stderr)
                self.assertIn("文字化け.md", result.stderr)
                output = json.loads(result.stdout)
                if args[0] == "index":
                    self.assertEqual(output["notes"], 1)
                elif args[0] == "get":
                    self.assertEqual(output["frontmatter"]["summary"], "読める要約")
                else:
                    self.assertEqual([note["title"] for note in output], ["良い"])

    def test_folder_scan_only_reads_direct_notes(self):
        self.fixture("atom/対象.md", "---\ntitle: 対象\n---\n")
        for relative in ("atom/深い/対象外.md", "meta/対象外.md", "対象外.md"):
            self.fixture(relative, "---\ntitle: 対象外\n---\n")
        self.assertEqual([note["title"] for note in self.cli("list")], ["対象"])

    def test_update_preserves_body_unless_explicitly_replaced(self):
        path = self.fixture("atom/題.md", "---\ntitle: 題\n---\n")
        path.write_bytes(path.read_bytes() + b"\r\nbody\r\n")
        base = ("put", "--title", "題", "--kind", "atom", "--summary", "概要")
        self.cli(*base)
        self.assertTrue(path.read_bytes().endswith(b"---\n\r\nbody\r\n"))
        self.cli(*base, "--body", "")
        self.assertEqual(self.cli("get", "--title", "題")["body"], "")

    def test_put_and_get_cannot_escape_root(self):
        self.root = self.root / "notes"
        self.root.mkdir()
        outside = self.fixture("../evil.md", "---\ntitle: ../evil\nid: outside\n---\n")
        original = outside.read_bytes()
        for title in ("../evil", "a/b"):
            with self.subTest(title=title):
                self.cli("put", "--title", title, "--kind", "atom", "--summary", "概要", code=2)
                self.assertIn(title, self.cli("get", "--title", title, code=1))
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertEqual(outside.read_bytes(), original)
        (self.root / "atom").mkdir()
        (self.root / "atom/別名.md").symlink_to(outside.resolve())
        self.assertIn("outside", self.cli("get", "--id", "outside", code=1))

    def test_obsidian_reports_missing_script_and_unsupported_commands(self):
        self.assertIn("vault.py", self.cli("--backend", "obsidian", "--vault-py",
                                          str(self.root / "missing.py"), "get", "--title", "題", code=1))
        self.assertIn("フォルダ", self.cli("--backend", "obsidian", "index", code=2))

    def test_index_preserves_scan_results_and_recovers(self):
        self.cli("put", "--kind", "atom", "--title", "検索", "--summary", "概要",
                 "--aliases", "look", "--sources", "article", "--body", "[[参照]]")
        self.cli("put", "--kind", "topic", "--title", "参照", "--summary", "概要",
                 "--body", "look [[検索]]")
        spec = importlib.util.spec_from_file_location("scan_store", STORE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        notes = list(module.folder_notes(self.root))
        listed = [{**{key: note["frontmatter"].get(key) for key in module.LIST_FIELDS},
                   "path": note["path"]} for note in notes]
        cases = [(("get", "--title", "検索"), notes[0]),
                 (("search", "--query", "look"), module.search(notes, "look", None, 10)),
                 (("links", "--title", "検索"), module.folder_links(notes, "検索")),
                 (("list",), listed)]
        directory = self.root.with_name(self.root.name + ".knowledge-index")
        path = directory / "index.json"
        with patch.dict(os.environ, {"KNOWLEDGE_STORE_INDEX_DIR": ""}):
            for args, expected in cases:
                self.assertEqual(self.cli(*args), expected)
            blocked = self.root.parent / "not-a-directory"
            blocked.touch()
            for args, expected in cases:
                with self.subTest(command=args[0]):
                    self.assertEqual(self.cli("--index-dir", str(blocked), *args), expected)
            self.assertTrue(path.is_file())
            self.assertEqual(list(self.root.rglob("index.json")), [])
            payload = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(payload["notes"], notes)
            self.assertEqual(payload["manifest"][0][0], "atom/検索.md")
            for corrupted in ("{", json.dumps({**payload, "notes": [None, None]})):
                path.write_text(corrupted, encoding="utf-8")
                self.assertEqual(self.cli("list"), listed)
                self.assertEqual(json.loads(path.read_text(encoding="utf-8")), payload)
            self.cli("put", "--kind", "atom", "--title", "検索", "--summary", "新情報", "--body", "変更")
            self.assertEqual(self.cli("search", "--query", "変更")[0]["title"], "検索")
            (self.root / "topic/参照.md").unlink()
            self.assertEqual(len(self.cli("list")), 1)

    def test_index_command_and_directory_precedence(self):
        self.cli("put", "--kind", "atom", "--title", "記事", "--summary", "要約")
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            with patch.dict(os.environ, {"KNOWLEDGE_STORE_INDEX_DIR": str(directory / "env")}):
                result = self.cli("--index-dir", str(directory / "explicit"), "index")
                self.assertEqual(result, {"index": str(directory / "explicit/index.json"),
                                          "notes": 1, "listing": str(self.root / "index.md")})
                self.assertTrue(Path(result["index"]).is_file())
                self.assertFalse((directory / "env").exists())
                self.cli("list")
                self.assertTrue((directory / "env/index.json").is_file())
                self.assertIn("外", self.cli("--index-dir", str(self.root / "bad"), "list", code=2))
        listing = (self.root / "index.md").read_text(encoding="utf-8")
        self.assertTrue(listing.startswith("<!--"))
        self.assertIn("## atom\n- [[記事]] — 要約", listing)

    def test_index_protects_handwritten_listing(self):
        listing = self.root / "index.md"
        listing.write_text("# 手書きの一覧\n", encoding="utf-8")
        self.assertIn("生成マーカー", self.cli("index", code=2))
        self.assertEqual(listing.read_text(encoding="utf-8"), "# 手書きの一覧\n")
        listing.unlink()
        self.cli("index")
        self.cli("put", "--kind", "atom", "--title", "新規", "--summary", "要約")
        self.cli("index")
        self.assertIn("[[新規]]", listing.read_text(encoding="utf-8"))

    def test_index_path_resolves_root_before_boundary_check(self):
        spec = importlib.util.spec_from_file_location("path_store", STORE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        alias = self.root.parent / "alias"
        alias.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(module.ValidationError):
            module.index_path(alias, str(self.root / "inside"))

    def test_obsidian_validation_exit_applies_to_reads(self):
        fake = self.root / "fake_vault.py"
        for code in (2, 3):
            with self.subTest(code=code):
                fake.write_text(f"raise SystemExit({code})\n", encoding="utf-8")
                self.assertIn("vault.py list", self.cli("--backend", "obsidian", "--vault-py",
                                                       str(fake), "list", code=2 if code == 2 else 1))
