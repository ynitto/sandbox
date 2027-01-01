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
            "sources/original.txt": "出典",
            "wiki/unknown/file.md": "移行対象外",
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

    def test_invalid_meta_link(self):
        self.destination.mkdir()
        try:
            (self.destination / "meta").symlink_to(self.legacy, target_is_directory=True)
        except OSError as exc:
            self.skipTest(str(exc))
        (self.legacy / "log.md").write_text("- 2026-12-01 12:00 hello\n" * 2, encoding="utf-8")
        before = self.snapshot(self.legacy)
        for command in (("log", "--message", "test"), ("distill",)):
            with self.subTest(command=command):
                self.run_cli("knowledge_store", "--root", str(self.destination), *command, status=2)
                self.assertEqual(self.snapshot(self.legacy), before)

    def test_lint_fix_registers_titles_with_link_symbols_only_once(self):
        titles = ("C# 入門", "F# の型")
        for number, title in enumerate(titles):
            (self.legacy / f"wiki/atoms/symbol-{number}.md").write_text(
                f"---\ntitle: '{title}'\nsummary: 概要\n---\n本文\n", encoding="utf-8")
        self.run_cli("wiki_migrate")
        self.run_cli("wiki_lint", "--fix")
        index = self.destination / "index.md"
        first = index.read_text(encoding="utf-8")
        output = self.run_cli("wiki_lint", "--fix").stdout
        self.assertNotIn("孤立ページ", output)
        self.assertEqual(index.read_text(encoding="utf-8"), first)
        for title in titles:
            self.assertEqual(first.count(f"[[{title}]]"), 1)

    def test_migrate_then_search_log_index_hot_and_lint_without_obsidian(self):
        before = self.snapshot(self.legacy)
        output = self.run_cli("wiki_migrate").stdout
        self.assertIn("atom: 1 件, topic: 1 件", output)
        self.assertIn("移行対象外として残したもの", output)
        self.assertIn("  - sources", output)
        self.assertIn("  - wiki/unknown", output)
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
        listing = self.destination / "index.md"
        self.assertIn("[[青い記事]] — 記事の概要（concept, 1 source）", listing.read_text(encoding="utf-8"))
        listing.write_text("# Wiki インデックス\n\n## atoms\n<!-- 手動の注記 -->\n\n## topics\n",
                           encoding="utf-8")
        with listing.open("a", encoding="utf-8") as stream:
            stream.write("\n## 独自セクション\n- 手書きの行\n")
        self.run_cli("wiki_ingest", "update-index", "--pages", "atom/青い記事.md")
        updated = listing.read_text(encoding="utf-8")
        self.assertIn("<!-- 手動の注記 -->", updated)
        self.assertIn("## 独自セクション\n- 手書きの行", updated)
        self.assertIn("[[青い記事]] — 記事の概要（concept, 1 source）", updated)
        self.assertNotIn("[[青い話題]]", updated)
        output = self.run_cli("wiki_lint", "--fix").stdout
        self.assertIn("孤立ページ", output)
        self.assertIn("リンク切れ: atom/青い記事.md → [[未作成]]", output)
        self.assertIn("短小ページ", output)
        self.assertNotIn("→ [[青い話題]]", output)
        self.assertNotIn("孤立ページ", self.run_cli("wiki_lint").stdout)
        self.assertIn("<!-- 手動の注記 -->", listing.read_text(encoding="utf-8"))
        hot = self.destination / "meta/hot.md"
        hot.write_text("# Hot\n- [[以前の頁]] — 2025-01-01 作成\n", encoding="utf-8")
        atom = self.destination / "atom/青い記事.md"
        text = atom.read_text(encoding="utf-8")
        atom.write_text("\n".join(line for line in text.split("\n") if not line.startswith("updated:")),
                        encoding="utf-8")
        self.run_cli("wiki_ingest", "update-hot", "--pages", "atom/青い記事.md")
        entries = [line for line in self.run_cli("wiki_query", "hot").stdout.splitlines() if line.startswith("- [[")]
        self.assertEqual(len(entries), 2)
        self.assertRegex(entries[0], r"^- \[\[青い記事\]\] — \d{4}-\d{2}-\d{2} 作成$")
        self.assertIn("以前の頁", entries[1])
        self.run_cli("wiki_ingest", "init-batches", "--source", str(self.legacy / "wiki/atoms"))
        self.assertTrue((self.destination / ".wiki-batch-state.json").is_file())
        self.assertEqual(self.snapshot(self.legacy), before)
        self.assertIn("既にストア経由", self.run_cli("wiki_migrate", status=1).stderr)

    def test_verification_failures_keep_registry_and_destination_intact(self):
        store = self.scripts / "knowledge_store.py"
        store.rename(store.with_name("real_store.py"))
        before = self.snapshot(self.legacy)
        registry = self.registry.read_bytes()
        for command, error in (("search", "検索回帰"), ("get", "取得結果")):
            with self.subTest(command=command):
                store.write_text(
                    "import real_store\n"
                    "from real_store import KINDS, convert, parse_note, render_note\n"
                    "def run(args):\n"
                    "    result = original(args)\n"
                    f"    if args.command == {command!r}:\n"
                    "        return [] if args.command == 'search' else {**result, 'body': '破損'}\n"
                    "    return result\n"
                    "if __name__ == '__main__':\n"
                    "    original = real_store.run\n"
                    "    real_store.run = run\n"
                    "    raise SystemExit(real_store.main())\n",
                    encoding="utf-8",
                )
                failed = self.run_cli("wiki_migrate", "--to", str(self.destination), status=1)
                self.assertIn(error, failed.stderr)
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
        self.assertEqual(config, {"custom": True, "backend": "folder", "store_root": str(self.root / "new"),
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
        config = self.settings["skill_configs"]["wiki-use"]
        config["store_root"] = str(self.destination)
        self.destination.mkdir()
        self.registry.write_text(json.dumps(self.settings), encoding="utf-8")
        self.assertIn(str(self.destination), self.run_cli("wiki_utils", "config").stdout)
        self.assertEqual(json.loads(self.run_cli("wiki_query", "search", "Obsidian", "--json").stdout)["count"], 0)
        config["backend"] = "obsidian"
        self.registry.write_text(json.dumps(self.settings), encoding="utf-8")
        result = json.loads(self.run_cli("wiki_query", "search", "Obsidian", "--json").stdout)
        self.assertEqual(result["results"][0]["id"], "knowledge/題")
        self.run_cli("wiki_ingest", "update-index")
        self.run_cli("wiki_ingest", "update-index")
        self.assertIn("[[題]]", (wiki / "index.md").read_text(encoding="utf-8"))

    def test_obsidian_works_with_wiki_use_settings_only(self):
        vault = self.root / "vault"
        (vault / ".obsidian").mkdir(parents=True)
        (vault / "Wiki の外.md").write_text("本文", encoding="utf-8")
        log = self.root / "cli.log"
        cli = self.root / "obsidian"
        cli.write_text(f'#!/bin/sh\necho "$1" >> "{log}"\nexit 1\n', encoding="utf-8")
        cli.chmod(0o755)
        self.env.update(KNOWLEDGE_STORE_VAULT_PY=str(VAULT),
                        OBSIDIAN_USE_AGENT_HOME=str(self.agent), OBSIDIAN_CLI=str(cli))
        self.run_cli("wiki_init", "--backend", "obsidian", "--vault", str(vault), "--wiki-dir", "notes/wiki")
        configs = json.loads(self.registry.read_text(encoding="utf-8"))["skill_configs"]
        self.assertNotIn("obsidian-use", configs)
        self.assertEqual({key: configs["wiki-use"][key] for key in ("backend", "vault", "wiki_dir")},
                         {"backend": "obsidian", "vault": str(vault.resolve()), "wiki_dir": "notes/wiki"})
        wiki = vault.resolve() / "notes/wiki"
        store = ("--backend", "obsidian", "--root", str(wiki), "--obsidian-wiki-root")
        self.run_cli("knowledge_store", *store, "put", "--title", "題", "--kind", "atom",
                     "--summary", "要点", "--body", "Obsidian 本文 [[Wiki の外]]")
        result = json.loads(self.run_cli("wiki_query", "search", "Obsidian", "--json").stdout)
        self.assertEqual(result["results"][0]["id"], "knowledge/題")
        self.run_cli("wiki_ingest", "update-index")
        self.assertIn("[[題]]", (wiki / "index.md").read_text(encoding="utf-8"))
        self.run_cli("wiki_lint")
        # Vault 全体を見るので、Wiki の外のノートへのリンクは切れていない。
        links = json.loads(self.run_cli("knowledge_store", *store, "links", "--title", "題").stdout)
        self.assertEqual(links["broken"], [])
        if os.name != "nt":
            self.run_cli("knowledge_store", *store, "search", "--query", "Obsidian")
            self.assertEqual(set(log.read_text(encoding="utf-8").split()), {"vault=vault"})

    @unittest.skipIf(os.name == "nt", "シェルスクリプトの CLI を使う")
    def test_obsidian_search_asks_once_per_kind_and_ranks_locally(self):
        vault = self.root / "vault"
        (vault / ".obsidian").mkdir(parents=True)
        log, answer, cli = self.root / "cli.log", self.root / "answer", self.root / "obsidian"
        cli.write_text(f'#!/bin/sh\necho "$3" >> "{log}"\ncat "{answer}"\n', encoding="utf-8")
        cli.chmod(0o755)
        self.env.update(KNOWLEDGE_STORE_VAULT_PY=str(VAULT), OBSIDIAN_USE_AGENT_HOME=str(self.agent),
                        OBSIDIAN_CLI=str(cli))
        self.run_cli("wiki_init", "--backend", "obsidian", "--vault", str(vault), "--wiki-dir", "w")
        notes = {"本文": ("atom", "別の題", "リリース手順を書く"), "題": ("atom", "リリース手順", "x"),
                 "一部": ("topic", "話題", "リリースの話"), "無関係": ("atom", "無関係", "y")}
        for name, (kind, title, body) in notes.items():
            (vault / "w" / f"{name}.md").write_text(
                f"---\ntitle: {title}\nkind: {kind}\nsummary: s\n---\n{body}\n", encoding="utf-8")
        answer.write_text(json.dumps([f"w/{name}.md" for name in notes], ensure_ascii=False), encoding="utf-8")
        found = self.run_cli("wiki_query", "search", "--no-graph", "リリース手順")
        self.assertEqual(log.read_text(encoding="utf-8").splitlines(), ["query=ス手 OR リリ OR リー OR ース OR 手順"] * 2)
        self.assertLess(found.stdout.index("[atoms] リリース手順"), found.stdout.index("[atoms] 別の題"))
        self.assertNotIn("無関係", found.stdout)
        self.assertNotIn("文字列一致", found.stdout + found.stderr)
        answer.write_text("The CLI is unable to find Obsidian.", encoding="utf-8")
        found = self.run_cli("wiki_query", "search", "--no-graph", "リリース手順")
        self.assertIn("Obsidian の検索を使えないため", found.stdout)
        self.assertIn("[atoms] リリース手順", found.stdout)
        found = self.run_cli("wiki_query", "search", "--no-graph", "--json", "リリース手順")
        self.assertIn("Obsidian の検索を使えないため", found.stderr)
        self.assertEqual(json.loads(found.stdout)["count"], 2)

    def test_generated_digest_is_searched_but_not_indexed_and_private_one_never_returned(self):
        vault = self.root / "vault"
        (vault / ".obsidian").mkdir(parents=True)
        cli = self.root / "obsidian"
        cli.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        cli.chmod(0o755)
        self.env.update(KNOWLEDGE_STORE_VAULT_PY=str(VAULT), OBSIDIAN_USE_AGENT_HOME=str(self.agent),
                        OBSIDIAN_CLI=str(cli))
        self.run_cli("wiki_init", "--backend", "obsidian", "--vault", str(vault), "--wiki-dir", "w")
        for folder, title in (("topic", "移行"), ("digest", "移行（投稿のまとめ）"), ("private/digest", "秘密（投稿のまとめ）")):
            page = vault / "w" / folder / f"{title[:2]}.md"
            page.parent.mkdir(parents=True, exist_ok=True)
            page.write_text(f"---\ntitle: {title}\nkind: topic\nsummary: s\nsources: [\"a\"]\n---\n基幹の話 {folder}\n",
                            encoding="utf-8")
        found = json.loads(self.run_cli("wiki_query", "search", "--no-graph", "--json", "基幹").stdout)
        self.assertEqual({row["title"] for row in found["results"]}, {"移行", "移行（投稿のまとめ）"})
        self.assertNotIn("秘密", self.run_cli("wiki_query", "list-pages").stdout)
        self.assertIn("基幹の話 topic", self.run_cli("wiki_query", "show", "移行").stdout)
        self.run_cli("wiki_ingest", "update-index")
        index = (vault / "w/index.md").read_text(encoding="utf-8")
        self.assertIn("[[移行]]", index)
        self.assertNotIn("まとめ", index)
        self.assertNotIn("digest", self.run_cli("wiki_lint").stdout)

    def test_own_vault_takes_precedence_over_obsidian_use(self):
        own, shared = self.root / "own", self.root / "shared"
        configs = self.settings["skill_configs"]
        configs["obsidian-use"] = {"vault": str(shared), "wiki_dir": "custom"}
        for extra, expected in (({"vault": str(own)}, own / "llm-wiki"),
                                ({"vault": str(own), "wiki_dir": "w"}, own / "w"),
                                ({"wiki_dir": "w"}, shared / "w"), ({}, shared / "custom")):
            with self.subTest(extra=extra):
                configs["wiki-use"] = {"backend": "obsidian", **extra}
                self.registry.write_text(json.dumps(self.settings), encoding="utf-8")
                self.assertIn(f"store_root    : {expected.resolve()}\n", self.run_cli("wiki_utils", "config").stdout)

    def test_obsidian_init_rejects_bad_arguments(self):
        before = self.registry.read_bytes()
        self.run_cli("wiki_init", "--backend", "obsidian", status=2)
        self.run_cli("wiki_init", "--backend", "obsidian", "--vault", str(self.root / "missing"), status=1)
        self.run_cli("wiki_init", "--backend", "obsidian", "--vault", str(self.legacy),
                     "--wiki-dir", "../outside", status=1)
        self.assertEqual(self.registry.read_bytes(), before)

    def test_store_search_coverage_display_and_weak_neighbors(self):
        self.run_cli("wiki_init", "--backend", "folder", "--store-root", str(self.destination))
        for title, body in (("Alpha", "内容 beta gamma"), ("Beta", "内容 alpha")):
            note = self.destination / "atom" / f"{title}.md"
            note.write_text(f"---\ntitle: {title}\nkind: atom\nsummary: 要約\n"
                            f"custom:\n  nested: value\n---\n{body}\n", encoding="utf-8")
        def search(query):
            return json.loads(self.run_cli("wiki_query", "search", query, "--json").stdout)

        results = search("alpha beta gamma delta")["results"]
        self.assertEqual([(hit["title"], hit["score"]) for hit in results], [("Alpha", 0.75), ("Beta", 0.5)])
        weak = search("gamma delta epsilon")
        self.assertEqual(weak["results"], [])
        self.assertEqual([(hit["title"], hit["text"]) for hit in weak["neighbors"]],
                         [("Alpha", "内容 beta gamma\n")])
        shown = self.run_cli("wiki_query", "show", "Alpha").stdout
        self.assertIn('title: "Alpha"\n', shown)
        self.assertIn('custom:\n  nested: "value"\n', shown)
        listing = self.run_cli("wiki_query", "list-pages").stdout
        self.assertEqual(listing.count("Alpha"), 1)

    def test_index_and_lint_accept_unknown_kind(self):
        self.run_cli("wiki_init", "--backend", "folder", "--store-root", str(self.destination))
        note = self.destination / "atom/例.md"
        note.write_text("---\ntitle: 例\nkind: custom-kind\n---\n本文\n", encoding="utf-8")
        index = self.destination / "index.md"
        for script, args in (("wiki_ingest", ("update-index", "--pages", "atom/例.md")),
                             ("wiki_lint", ("--fix",))):
            with self.subTest(script=script):
                index.unlink(missing_ok=True)
                self.run_cli(script, *args)
                self.assertIn("## custom-kind\n\n- [[例]]", index.read_text(encoding="utf-8"))
