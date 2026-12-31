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

    def test_memory_contract_on_both_backends(self):
        for backend, root in (("obsidian", self.wiki), ("folder", self.root / "folder")):
            with self.subTest(backend=backend):
                def call(*args):
                    options = ("--obsidian-wiki-root",) if backend == "obsidian" else ()
                    return json.loads(self.run_cli(STORE, "--backend", backend, "--root", str(root),
                                                   *options, *args))

                base = ("put", "--kind", "memory", "--title", "認証手順",
                        "--id", "mem-20261202-001")
                first = call(*base, "--summary", "手順", "--status", "active", "--tags", "認証",
                             "--meta", "category=auth", "--meta", "ltm:access_count=3",
                             "--body", "本文 [[未作成]]")
                path = root / "memory/認証手順.md"
                self.assertEqual(Path(first["path"]), path)
                path.write_text(path.read_text(encoding="utf-8").replace(
                    f'created: "{first["frontmatter"]["created"]}"', 'created: "2024-01-01"'),
                    encoding="utf-8")
                call(*base, "--summary", "更新後", "--status", "archived",
                     "--meta", "ltm:importance=high")
                note = call("get", "--id", "mem-20261202-001")
                self.assertEqual(note["body"], "本文 [[未作成]]")
                meta = note["frontmatter"]
                self.assertEqual((meta["id"], meta["status"]), ("mem-20261202-001", "archived"))
                self.assertEqual((meta["category"], meta["tags"]), ("auth", ["認証"]))
                self.assertEqual(meta["ltm"], {"access_count": 3, "importance": "high"})
                self.assertEqual(meta["created"], "2024-01-01")
                self.assertNotEqual(meta["updated"], meta["created"])
                self.assertEqual(Path(call("search", "--kind", "memory",
                                           "--query", "認証手順")[0]["path"]), path)
                self.assertEqual(call("list", "--kind", "memory")[0]["id"], meta["id"])
                self.assertEqual(call("links", "--title", "認証手順")["broken"], ["未作成"])
                call(*base, "--summary", "更新後", "--status", "active", "--body=")
                self.assertEqual(call("get", "--id", meta["id"])["body"], "")

    def test_memory_scope_and_secret_check(self):
        args = ("note", "--scope", "project", "--kind", "memory", "--title", "検証",
                "--id", "mem-20261202-002", "--status", "active", "--summary", "概要")
        proc = subprocess.run([sys.executable, str(VAULT), *args, "--body", "password=example"],
                              env=self.env, capture_output=True, encoding="utf-8")
        self.assertEqual(proc.returncode, 2)
        self.assertFalse((self.wiki / "memory/検証.md").exists())
        self.run_cli(VAULT, *args)
        self.assertTrue((self.wiki / "memory/検証.md").is_file())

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

    def test_unreadable_note_is_skipped_with_warning(self):
        (self.wiki / "knowledge/壊れ.md").write_text("---\ntitle: 壊れ\n???\n---\n本文\n", encoding="utf-8")
        (self.wiki / "knowledge/文字化け.md").write_bytes("---\ntitle: 化け\n---\n".encode("cp932") + "本文".encode())
        for args, skipped in ((("list",), "文字化け.md"), (("search", "--query", "本文"), "壊れ.md")):
            with self.subTest(args=args):
                proc = subprocess.run([sys.executable, str(STORE), "--backend", "obsidian", *args], env=self.env,
                                      capture_output=True, encoding="utf-8")
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertIn("旧ノート", [note["title"] for note in json.loads(proc.stdout)])
                self.assertIn("読めないノートを飛ばしました", proc.stderr)
                self.assertIn(skipped, proc.stderr)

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

    def test_put_list_and_backend_contract_via_stub(self):
        stub = self.root / "vault_stub.py"
        trace = self.root / "calls.jsonl"
        stub.write_text(
            "import json, runpy, sys\n"
            "from pathlib import Path\n"
            f"with Path({str(trace)!r}).open('a', encoding='utf-8') as f:\n"
            "    f.write(json.dumps(sys.argv[1:]) + '\\n')\n"
            f"sys.path.insert(0, {str(VAULT.parent)!r})\n"
            f"runpy.run_path({str(VAULT)!r}, run_name='__main__')\n",
            encoding="utf-8",
        )
        body_file = self.root / "body.md"
        body_file.write_text("[[両契約B]] と [[未作成]]", encoding="utf-8")
        results = []
        for backend in ("folder", "obsidian"):
            options = ("--root", str(self.root / "folder")) if backend == "folder" else ("--vault-py", str(stub))
            def call(*args):
                return json.loads(self.run_cli(STORE, "--backend", backend, *options, *args))

            first = call("put", "--kind", "atom", "--title", "両契約A", "--summary", "検証",
                         "--type", "concept", "--tags", "比較,試験", "--aliases", "別名",
                         "--sources", "文献", "--body-file", str(body_file))
            self.assertEqual(set(first), {"path", "frontmatter"})
            self.assertEqual(first["frontmatter"]["sources"], ["文献"])
            self.assertEqual(first["frontmatter"]["aliases"], ["別名"])
            self.assertEqual(first["frontmatter"]["type"], "concept")
            call("put", "--kind", "topic", "--title", "両契約B", "--summary", "検証",
                 "--tags", "比較", "--body", "[[両契約A]]")
            hits = [hit for kind in ("atom", "topic")
                    for hit in call("search", "--query", "両契約", "--kind", kind)]
            notes = call("list", "--tag", "比較")
            self.assertTrue(all(Path(note["path"]).is_absolute() for note in notes))
            self.assertEqual(set(notes[0]), set("title kind type tags summary created updated id status path".split()))
            self.assertEqual(call("list", "--kind", "atom", "--tag", "試験")[0]["path"], first["path"])
            results.append(({hit["title"] for hit in hits}, {note["title"] for note in notes},
                            call("links", "--title", "両契約A")))
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[0], ({"両契約A", "両契約B"}, {"両契約A", "両契約B"},
                                      {"outgoing": ["両契約B", "未作成"], "backlinks": ["両契約B"],
                                       "broken": ["未作成"]}))
        calls = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(calls[0], ["note", "--title=両契約A", "--kind=atom", "--type=concept",
                                    "--tags=比較,試験", "--aliases=別名", "--sources=文献",
                                    "--summary=検証", f"--body-file={body_file}"])
        self.assertEqual(calls[1], ["note", "--read", "--title=両契約A"])
        self.assertIn(["list", "--paths", "--kind", "atom"], calls)
        for kind, extra in (("atom", ("--id", "mem-20261201-001")),
                            ("atom", ("--meta", "custom=value"))):
            proc = subprocess.run([sys.executable, str(STORE), "--backend", "obsidian",
                                   "--vault-py", str(stub), "put", "--kind", kind, "--title", "無効",
                                   "--summary", "検証", *extra], env=self.env, capture_output=True, encoding="utf-8")
            self.assertEqual(proc.returncode, 2, proc.stderr)
            self.assertIn("指定できません", json.loads(proc.stderr)["error"])
        self.assertEqual(len(trace.read_text(encoding="utf-8").splitlines()), len(calls))
