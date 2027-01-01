"""vault.py（設定・検索・ノート・メモ・lint）のテスト。Obsidian CLI は偽物で置き換える。"""
import io
import json
import os
import stat
import sys
import tempfile
import unittest
from unittest import mock
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import vault  # noqa: E402

FAKE_CLI = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
log = os.environ["FAKE_LOG"]
with open(log, "a", encoding="utf-8") as f:
    f.write(json.dumps(args, ensure_ascii=False) + "\\n")
mode = os.environ.get("FAKE_MODE", "ok")
if mode == "down":
    print("Error: unable to connect to Obsidian"); sys.exit(0)
if mode == "missing":
    print("The CLI is unable to find Obsidian. Please make sure Obsidian is running and try again."); sys.exit(0)
if mode == "empty":
    sys.exit(0)
if mode == "none":
    print("No matches found."); sys.exit(0)
if args[1] == "search":
    if mode == "old" and any(a.startswith("path=") for a in args):
        print("Error: unknown parameter path"); sys.exit(1)
    paths = ["llm-wiki/knowledge/Attention.md", "other/Attention.md"]
    print(json.dumps(paths) if any(a == "format=json" for a in args) else "\\n".join(paths))
elif args[1] == "version":
    print("1.12.0")
elif args[1] == "orphans":
    print("llm-wiki/knowledge/Lonely.md\\nother/x.md")
elif args[1] == "unresolved":
    print("Missing note")
"""


class VaultTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.home, self.vault_dir = t / "home", t / "vault"
        self.vault_dir.mkdir()
        cli = t / "obsidian"
        cli.write_text(FAKE_CLI, encoding="utf-8")
        cli.chmod(cli.stat().st_mode | stat.S_IEXEC)
        self.log = t / "cli.log"
        self.env = {"OBSIDIAN_USE_AGENT_HOME": str(self.home), "OBSIDIAN_CLI": str(cli), "FAKE_LOG": str(self.log),
                    "OBSIDIAN_USE_HOME": str(t / "state")}
        self._old = {k: os.environ.get(k) for k in [*self.env, "FAKE_MODE"]}
        os.environ.update(self.env)
        os.environ.pop("FAKE_MODE", None)
        vault.init(str(self.vault_dir), "llm-wiki", "Main")
        self.cfg = vault.load_config()
        self.project = Path(t / "proj")
        (self.project / ".git").mkdir(parents=True)
        (self.project / ".git" / "config").write_text(
            '[core]\n\tbare = false\n[remote "origin"]\n\turl = git@example.com:team/my-app.git\n', encoding="utf-8")

    def tearDown(self):
        for k, v in self._old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def run_main(self, *argv):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = vault.main(list(argv))
        return code, buf.getvalue()


class InitTest(VaultTestBase):
    def test_list_excludes_index_with_both_path_formats(self):
        root = self.vault_dir / "llm-wiki"
        (root / "index.md").write_text("# 一覧", encoding="utf-8")
        (root / "knowledge/index.md").write_text("# 本文", encoding="utf-8")
        (root / "alias.md").symlink_to(root / "index.md")
        for args, expected in (((), "llm-wiki/knowledge/index.md"),
                               (("--paths",), str(root / "knowledge/index.md"))):
            code, output = self.run_main("list", *args)
            self.assertEqual(code, 0)
            self.assertEqual([note["path"] for note in json.loads(output)], [expected])

    def test_wiki_root_override_keeps_other_vault_settings(self):
        registry = self.home / vault.REGISTRY
        root = self.vault_dir.parent / "standalone"
        root.mkdir()
        for configured in ({}, {"vault": str(self.vault_dir)}):
            with self.subTest(configured=configured):
                registry.write_text(json.dumps({"skill_configs": {
                    "obsidian-use": {**configured, "custom": "preserved"}}}), encoding="utf-8")
                with patch.object(vault, "list_wiki_notes", wraps=vault.list_wiki_notes) as listing:
                    self.assertEqual(self.run_main("--wiki-root", str(root), "list"), (0, "[]\n"))
                cfg = listing.call_args.args[0]
                self.assertEqual(cfg, {"custom": "preserved", "vault": root,
                                       "vault_name": root.name, "wiki_dir": "", "wiki_root": root})

    def test_wiki_root_finds_enclosing_vault_without_config(self):
        (self.home / vault.REGISTRY).write_text("{}", encoding="utf-8")
        other = self.vault_dir.parent / "Other"
        root = other / "notes/wiki"
        root.mkdir(parents=True)
        (other / ".obsidian").mkdir()
        with patch.object(vault, "list_wiki_notes", wraps=vault.list_wiki_notes) as listing:
            self.run_main("--wiki-root", str(root), "list")
        self.assertEqual(listing.call_args.args[0], {"vault": other.resolve(), "vault_name": "Other",
                                                     "wiki_dir": "notes/wiki", "wiki_root": root.resolve()})

    def test_init_without_config_leaves_settings(self):
        registry = self.home / vault.REGISTRY
        before = registry.read_bytes()
        code, _ = self.run_main("init", "--vault", str(self.vault_dir), "--wiki-dir", "second", "--no-config")
        self.assertEqual(code, 0)
        self.assertTrue((self.vault_dir / "second/knowledge").is_dir())
        self.assertEqual(registry.read_bytes(), before)

    def test_init_creates_layout_and_config(self):
        root = self.vault_dir / "llm-wiki"
        for d in ("knowledge", "projects", "envs", "meta"):
            self.assertTrue((root / d).is_dir(), d)
        self.assertIn('file.inFolder("llm-wiki/projects")', (root / "index.base").read_text(encoding="utf-8"))
        self.assertEqual(self.cfg["vault_name"], "Main")
        reg = json.loads((self.home / "skill-registry.json").read_text(encoding="utf-8"))
        self.assertEqual(reg["skill_configs"]["obsidian-use"]["wiki_dir"], "llm-wiki")

    def test_init_keeps_existing_files(self):
        schema = self.vault_dir / "llm-wiki" / "SCHEMA.md"
        schema.write_text("育てた決まり", encoding="utf-8")
        vault.init(str(self.vault_dir), "llm-wiki", "Main")
        self.assertEqual(schema.read_text(encoding="utf-8"), "育てた決まり")

    def test_project_name_from_origin(self):
        self.assertEqual(vault.project_name(str(self.project / "src")), "my-app")


class SearchTest(VaultTestBase):
    def test_search_goes_through_obsidian_and_stays_in_wiki(self):
        res = vault.search(self.cfg, "attention")
        self.assertEqual(res["via"], "obsidian")
        self.assertEqual(res["paths"], ["llm-wiki/knowledge/Attention.md"])
        args = json.loads(self.log.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(args[0], "vault=Main")
        self.assertIn("path=llm-wiki", args)

    def test_search_retries_without_path_on_old_cli(self):
        os.environ["FAKE_MODE"] = "old"
        res = vault.search(self.cfg, "attention", scope="knowledge")
        self.assertEqual(res["via"], "obsidian")
        self.assertEqual(res["paths"], ["llm-wiki/knowledge/Attention.md"])

    def test_search_keeps_hits_when_wiki_is_the_vault_itself(self):
        # --wiki-root にボルトそのものを渡すと検索フォルダが "." になる。当たったノートを捨てない
        cfg = dict(self.cfg, wiki_dir="")
        for mode in ("ok", "old"):
            with self.subTest(mode=mode):
                os.environ["FAKE_MODE"] = mode
                res = vault.search(cfg, "attention")
                self.assertEqual(res["via"], "obsidian")
                self.assertEqual(res["paths"], ["llm-wiki/knowledge/Attention.md", "other/Attention.md"])
                args = json.loads(self.log.read_text(encoding="utf-8").splitlines()[-1])
                self.assertFalse(any(a.startswith("path=") for a in args))

    def test_search_falls_back_when_obsidian_is_down(self):
        os.environ["FAKE_MODE"] = "down"
        vault.write_note(self.cfg, "knowledge", "注意機構", "Transformer の中心にある仕組み。", aliases=["attention"])
        res = vault.search(self.cfg, "transformer 仕組み")
        self.assertEqual(res["via"], "fallback")
        self.assertEqual(res["paths"], ["llm-wiki/knowledge/注意機構.md"])

    def test_unusable_answers_are_not_read_as_no_hits(self):
        vault.write_note(self.cfg, "knowledge", "注意機構", "Transformer の仕組み。")
        for mode in ("missing", "empty"):
            with self.subTest(mode=mode):
                os.environ["FAKE_MODE"] = mode
                res = vault.search(self.cfg, "zzz OR transformer")
                self.assertEqual((res["via"], res["paths"]), ("fallback", ["llm-wiki/knowledge/注意機構.md"]))
        os.environ["FAKE_MODE"] = "none"
        res = vault.search(self.cfg, "transformer")
        self.assertEqual((res["via"], res["paths"]), ("obsidian", []))

    def test_unusable_cli_is_not_asked_twice(self):
        with mock.patch.object(vault, "obsidian", return_value=(127, "timed out after 8 seconds")) as call:
            self.assertEqual(vault.search(self.cfg, "x")["via"], "fallback")
        self.assertEqual(call.call_count, 1)

    def test_cli_is_found_without_path(self):
        home = Path(self.tmp.name) / "user"
        cli = home / ".local/bin/obsidian"
        cli.parent.mkdir(parents=True)
        cli.write_text("", encoding="utf-8")
        exe = home / "Obsidian.exe"
        console = home / "Obsidian.com"
        console.write_text("", encoding="utf-8")
        with mock.patch.dict(os.environ, {"OBSIDIAN_CLI": str(exe)}):
            self.assertEqual(vault.find_cli(), str(console))
        if sys.platform.startswith("linux"):
            with mock.patch.dict(os.environ, {"OBSIDIAN_CLI": "", "HOME": str(home), "PATH": ""}):
                self.assertEqual(vault.find_cli(), str(cli))


class NoteTest(VaultTestBase):
    def test_note_creates_with_title_and_body_only(self):
        code, output = self.run_main("note", "--title", "T", "--body", "B")
        self.assertEqual(code, 0, output)
        path = self.vault_dir / "llm-wiki/knowledge/T.md"
        self.assertTrue(path.is_file())
        _, body = vault.parse_frontmatter(path.read_text(encoding="utf-8"))
        self.assertIn("B", body)

    def test_note_create_then_append_merges_aliases(self):
        p, new = vault.write_note(self.cfg, "knowledge", "注意機構", "本文", note_type="concept", aliases=["attention"])
        self.assertTrue(new)
        p2, new2 = vault.write_note(self.cfg, "knowledge", "注意機構", "追加の話", aliases=["self-attention", "attention"])
        self.assertEqual(p, p2)
        self.assertFalse(new2)
        meta, body = vault.parse_frontmatter(p.read_text(encoding="utf-8"))
        self.assertEqual(meta["type"], "concept")
        self.assertEqual(meta["aliases"], ["attention", "self-attention"])
        self.assertIn("## 追記", body)

    def test_note_rejects_secret(self):
        code, _ = self.run_main("note", "--title", "x", "--body", "token: " + "glpat-" + "x" * 24)
        self.assertEqual(code, 2)

    def test_frontmatter_roundtrip_quotes(self):
        meta = {"title": "a: b", "aliases": ["x, y", "z"], "summary": "#tag で始まる"}
        parsed, _ = vault.parse_frontmatter(vault.frontmatter(meta) + "\nbody")
        self.assertEqual(parsed, meta)


    def test_note_rejects_secret_in_properties(self):
        for extra in (["--summary", "token=abcdef123"], ["--sources", "https://example.com/?token=abcdef123"],
                      ["--kind", "memory", "--id", "mem-20261229-001", "--status", "active",
                       "--summary", "password: hunter2"]):
            with self.subTest(extra=extra), mock.patch("sys.stderr", io.StringIO()):
                self.assertEqual(vault.main(["note", "--title", "Leak", "--body", "ok", *extra]), 2)
        self.assertEqual(list(self.vault_dir.rglob("Leak.md")), [])

    def test_append_to_bom_note_keeps_one_frontmatter(self):
        path = self.vault_dir / "llm-wiki/knowledge/Bom.md"
        path.write_text("\ufeff---\ntitle: Bom\ntype: concept\nkind: atom\nupdated: 2026-01-01\n"
                        "summary: 要約\n---\n\n# Bom\n\n本文\n", encoding="utf-8")
        self.assertFalse([x for x in vault.lint(self.cfg) if x.startswith("プロパティが欠けている")])
        vault.write_note(self.cfg, "knowledge", "Bom", "追記")
        text = path.read_text(encoding="utf-8")
        self.assertEqual(text.count("---\n"), 2)
        self.assertEqual(vault.parse_frontmatter(text)[0]["summary"], "要約")

    def test_inline_comments_and_hash_tags_use_same_quote_boundaries(self):
        meta, _ = vault.parse_frontmatter("---\ntitle: 題\nsummary: Alzheimer's # don't include comment\n"
                                           "tags: [#a, #b] # trailing\n---\n")
        self.assertEqual(meta["summary"], "Alzheimer's")
        self.assertEqual(meta["tags"], ["#a", "#b"])

    def test_inline_list_quotes(self):
        for source, expected in (
                ("[Alzheimer's, AD, x]", ["Alzheimer's", "AD", "x"]),
                (r'["C:\\docs\\", b]', ["C:\\docs\\", "b"]),
                (r'["a, b" , "say \"hi\"", c]', ["a, b", 'say "hi"', "c"]),
                ("['It''s, fine', b]", ["It's, fine", "b"]),
                ("[a, , b, ]", ["a", "", "b"]), ("[]", [])):
            with self.subTest(source=source):
                self.assertEqual(vault.parse_frontmatter(f"---\naliases: {source}\n---\n")[0]["aliases"], expected)
        self.assertEqual(vault.parse_frontmatter("---\ntitle: 'It''s'\n---\n")[0]["title"], "It's")


class MemoTest(VaultTestBase):
    def memo(self, *extra, name="build-cmd", scope="project"):
        return self.run_main("memo", "--scope", scope, "--kind", "fact", "--name", name, "--title", "ビルドは make dist",
                             "--detail", "make dist で dist/ に出る", "--keywords", "make, build tool", "--cwd",
                             str(self.project), *extra)

    def test_memo_goes_to_project_folder_and_dedups_by_name(self):
        code, out = self.memo()
        self.assertEqual(code, 0, out)
        self.assertIn("llm-wiki/projects/my-app/", out)
        code, out = self.memo()
        self.assertIn("追記", out)
        files = list((self.vault_dir / "llm-wiki" / "projects" / "my-app").glob("*.md"))
        self.assertEqual(len(files), 1)
        text = files[0].read_text(encoding="utf-8")
        self.assertEqual(text.count("- 起きた回:"), 2)
        self.assertIn("tags: [make, build-tool]", text)
        items = vault.list_notes(files[0].parent)
        self.assertEqual(items[0]["name"], "build-cmd")
        self.assertEqual(items[0]["line"], "make dist で dist/ に出る")

    def test_memo_env_scope(self):
        code, out = self.memo(scope="env")
        self.assertEqual(code, 0)
        self.assertIn(f"llm-wiki/envs/{vault.env_name()}/", out)

    def test_memo_validates_arguments(self):
        code, out = self.run_main("memo", "--scope", "project", "--kind", "bug", "--name", "Bad Name", "--title", "t",
                                  "--detail", "a\nb")
        self.assertEqual(code, 1)
        self.assertIn("--name", out)
        self.assertIn("--detail", out)

    def test_memo_counts_into_session(self):
        sess = vault.session_file("s-1")
        vault._write_json(sess, {"notes": 0, "env": "Claude Code / test"})
        self.memo("--session", "s-1")
        data = json.loads(sess.read_text(encoding="utf-8"))
        self.assertEqual(data["notes"], 1)
        files = list((self.vault_dir / "llm-wiki" / "projects" / "my-app").glob("*.md"))
        self.assertIn("（Claude Code / test）", files[0].read_text(encoding="utf-8"))


class LintTest(VaultTestBase):
    def k(self, name, text):
        path = self.vault_dir / "llm-wiki" / "knowledge" / f"{name}.md"
        path.write_text(text, encoding="utf-8")
        return path

    def test_lint_reports_properties_links_orphans_and_duplicates(self):
        os.environ["FAKE_MODE"] = "down"   # Obsidian が閉じていても数えられる
        self.k("bare", "中身")
        vault.write_note(self.cfg, "knowledge", "注意機構", "[[Transformer]] と [[無いノート]] の話。`[[コードの中]]`",
                         note_type="concept", aliases=["attention"], summary="1 文")
        vault.write_note(self.cfg, "knowledge", "Transformer", "[[注意機構]] を重ねたモデル。十分に長い本文。",
                         note_type="product", summary="1 文")
        vault.write_note(self.cfg, "knowledge", "Attention", "別に作ってしまった同じ概念のノートです。",
                         note_type="concept", summary="1 文")
        problems = "\n".join(vault.lint(self.cfg))
        self.assertIn("プロパティが欠けている: llm-wiki/knowledge/bare.md（title, type, updated, summary）", problems)
        self.assertIn("リンク切れ: llm-wiki/knowledge/注意機構.md → [[無いノート]]", problems)
        self.assertNotIn("コードの中", problems)
        self.assertIn("孤立ノート（どこからもリンクされていない）: llm-wiki/knowledge/Attention.md", problems)
        self.assertNotIn("孤立ノート（どこからもリンクされていない）: llm-wiki/knowledge/注意機構.md", problems)
        self.assertIn("同じ名前を持つノート（統合の候補）", problems)
        self.assertEqual(self.log.read_text(encoding="utf-8") if self.log.exists() else "", "")

    def test_links_resolve_across_vault_and_memos_are_not_orphans(self):
        (self.vault_dir / "img.png").write_bytes(b"x")
        (self.vault_dir / "Daily.md").write_text("[[Transformer]] を読んだ", encoding="utf-8")
        vault.write_note(self.cfg, "knowledge", "Transformer", "![[img.png]] と [[Daily|日記]] を参照する本文。",
                         note_type="product", summary="1 文")
        self.memo_like = vault.write_note(self.cfg, "project", "手順", "どこからもリンクされないメモ本文です。",
                                          cwd=str(self.project))
        problems = "\n".join(vault.lint(self.cfg))
        self.assertNotIn("リンク切れ", problems)
        self.assertNotIn("孤立", problems)

    def test_title_must_match_file_name(self):
        self.k("x", "---\ntitle: 別の題\ntype: concept\nupdated: 2026-11-01\nsummary: s\n---\n十分に長い本文がここにあります。")
        self.assertTrue(any(p.startswith("題とファイル名が違う") for p in vault.lint(self.cfg)))


class LinksTest(VaultTestBase):
    def setUp(self):
        super().setUp()
        vault.write_note(self.cfg, "knowledge", "RAG", "検索して生成する。[[注意機構]] を使う。", note_type="concept",
                         aliases=["検索拡張生成"])
        vault.write_note(self.cfg, "knowledge", "注意機構", "[[RAG]] でも使う。", note_type="concept")
        vault.write_note(self.cfg, "knowledge", "LLM", "検索拡張生成で知識を補う。storage は関係ない。", note_type="concept")
        vault.write_note(self.cfg, "knowledge", "Storage", "storage の話だけ。storagerag や rag-like は別の語。",
                         note_type="concept")

    def test_links_lists_outgoing_backlinks_and_unlinked_mentions(self):
        res = vault.links(self.cfg, "rag")
        self.assertEqual(res["note"], "llm-wiki/knowledge/RAG.md")
        self.assertEqual(res["outgoing"], ["llm-wiki/knowledge/注意機構.md"])
        self.assertEqual(res["backlinks"], ["llm-wiki/knowledge/注意機構.md"])
        self.assertEqual(res["unlinked"], [{"path": "llm-wiki/knowledge/LLM.md", "term": "検索拡張生成"}])

    def test_links_read_escaped_pipe_in_table(self):
        vault.write_note(self.cfg, "knowledge", "一覧", "| 参照 |\n| --- |\n| [[Storage\\|保存先]] [[LLM#節\\|言語モデル]] |",
                         note_type="concept")
        self.assertEqual(vault.links(self.cfg, "一覧")["outgoing"],
                         ["llm-wiki/knowledge/Storage.md", "llm-wiki/knowledge/LLM.md"])
        self.assertEqual(vault.links(self.cfg, "Storage")["backlinks"], ["llm-wiki/knowledge/一覧.md"])

    def test_links_cli(self):
        code, out = self.run_main("links", "RAG")
        self.assertEqual(code, 0)
        self.assertIn("リンクしていない言及:\n- llm-wiki/knowledge/LLM.md（検索拡張生成）", out)
        code, _ = self.run_main("links", "無い題")
        self.assertEqual(code, 1)


class BlockScalarTest(VaultTestBase):
    def test_append_keeps_block_values(self):
        path = self.vault_dir / "llm-wiki/knowledge/題.md"
        # rows は共通パーサーが読めない形。それでもブロック値は失わない
        for extra in ("", "rows:\n  - name: x\n    url: y\n"):
            with self.subTest(extra=extra):
                path.write_text("---\ntitle: 題\ntype: concept\nsummary: |-\n  一行目\n\n  tags: 二行目\n"
                                f"note: >\n  畳む\n  行\ntags: [既存]\n{extra}---\n\n元の本文\n", encoding="utf-8")
                for _ in range(2):   # 書き直したものを読み直しても変わらない
                    vault.write_note(self.cfg, "knowledge", "題", "足す本文", tags=["追加"])
                    meta, body = vault.parse_frontmatter(path.read_text(encoding="utf-8"))
                    self.assertEqual(meta["summary"], "一行目\n\ntags: 二行目")
                    self.assertEqual(meta["note"], "畳む 行\n")
                    self.assertEqual(meta["tags"], ["既存", "追加"])
                    self.assertIn("元の本文", body)

    def test_multiline_value_stays_quoted(self):
        path, _ = vault.write_note(self.cfg, "knowledge", "題", "本文", summary="一行目\n二行目")
        self.assertEqual(vault.parse_frontmatter(path.read_text(encoding="utf-8"))[0]["summary"], "一行目\n二行目")

    def test_note_list_shows_block_summary_on_one_line(self):
        folder = self.vault_dir / "llm-wiki/knowledge"
        (folder / "題.md").write_text("---\ntitle: 題\nsummary: |\n  一行目\n  二行目\n---\n", encoding="utf-8")
        self.assertEqual(vault.list_notes(folder)[0]["line"], "一行目 二行目")


class KeepFrontmatterTest(VaultTestBase):
    """追記は、変えるプロパティの行だけを書き換える。"""
    HEAD = ("---\n# 先頭のコメント\ntitle: '題'\ntype: concept   # 種類\n担当: 山田\nrows:\n  - name: x\n    url: y\n"
            "deep:\n  a:\n    b: 1\nnote: 折り返した\n  平文\nempty:\nkind: atom\n")

    def setUp(self):
        super().setUp()
        self.path = self.vault_dir / "llm-wiki/knowledge/題.md"

    def append(self, header, **kw):
        self.path.write_text(header + "---\n\n元の本文\n", encoding="utf-8")
        vault.write_note(self.cfg, "knowledge", "題", "足す本文", **kw)
        return self.path.read_text(encoding="utf-8")

    def tail(self):
        return f"---\n\n元の本文\n\n## 追記 {vault.today()}\n\n足す本文\n"

    def test_only_updated_line_changes(self):
        text = self.append(self.HEAD + "updated: 2020-01-01\ntags: [a]  # 残す\n")
        self.assertEqual(text, self.HEAD + f"updated: {vault.today()}\ntags: [a]  # 残す\n" + self.tail())

    def test_missing_keys_are_added_at_the_end(self):
        text = self.append(self.HEAD, tags=["新"], summary="要約: 1")
        self.assertEqual(text, self.HEAD + f'updated: {vault.today()}\nsummary: "要約: 1"\ntags: [新]\n' + self.tail())

    def test_list_items_are_added_in_the_written_style(self):
        day = f"updated: {vault.today()}\n"
        for before, after in (
                ("tags: [a, 'b, c']\n", 'tags: [a, "b, c", 新]\n'),
                ("tags: [a,\n  b]\n", "tags: [a, b, 新]\n"),
                ("tags: [\n  a, # 印\n  b,\n]\n", "tags: [a, b, 新]\n"),
                ("tags: a, b\n", "tags: [a, b, 新]\n"),
                ("tags:\n", "tags: [新]\n"),
                ("tags:\n  - a # 印\n  - b\n\n# 次\n", "tags:\n  - a # 印\n  - b\n  - 新\n\n# 次\n"),
                ("tags:\n- a\n", "tags:\n- a\n- 新\n")):
            with self.subTest(before=before):
                self.assertEqual(self.append(self.HEAD + before + day, tags=["新"]),
                                 self.HEAD + after + day + self.tail())

    def test_structured_sources_are_kept_when_adding(self):
        block = "sources:\n  - url: https://a.example\n    title: A\n"
        self.assertIn(block + "  - \"https://b.example\"\n",
                      self.append(self.HEAD + block, sources=["https://b.example"]))

    def test_multiline_quoted_summary_is_replaced_whole(self):
        for quote in ('"', "'"):
            with self.subTest(quote=quote):
                header = f"summary: {quote}旧い要約\n  # 見出し{quote}\nlast: 1\n"
                text = self.append(self.HEAD + header, summary="新しい要約")
                self.assertIn("summary: 新しい要約\nlast: 1\n", text)

    def test_block_summary_is_replaced_whole(self):
        text = self.append(self.HEAD + "summary: |\n  旧い\n\n  要約\nlast: 1\n", summary="新しい要約")
        self.assertIn("summary: 新しい要約\nlast: 1\n", text)
        self.assertNotIn("旧い", text)

    def test_bom_and_crlf_are_kept_without_final_newline(self):
        self.path.write_bytes("---\r\ntitle: 題\r\n---\r\n本文".encode("utf-8-sig"))
        vault.write_note(self.cfg, "knowledge", "題", "足す本文")
        raw = self.path.read_bytes()
        self.assertTrue(raw.startswith("---\r\ntitle: 題\r\n".encode("utf-8-sig")))
        self.assertIn("本文\r\n\r\n## 追記".encode(), raw)

    def test_flow_list_with_blank_and_comment_lines(self):
        block = "tags: [a,\n\n# 印\n  'b, c']\n"
        text = self.append(self.HEAD + block, tags=["新"])
        self.assertIn('tags: [a, "b, c", 新]\n', text)

    def test_updated_keeps_comments(self):
        text = self.append(self.HEAD + "updated: 2020-01-01  # 日付\n  # 次の項目\nlast: 1\n")
        self.assertIn(f"updated: {vault.today()}  # 日付\n  # 次の項目\nlast: 1\n", text)

    def test_crlf_is_kept(self):
        self.path.write_bytes("---\r\ntitle: 題\r\nrows:\r\n  - n: x\r\n    u: y\r\n---\r\n本文\r\n".encode())
        vault.write_note(self.cfg, "knowledge", "題", "足す本文")
        raw = self.path.read_bytes()
        self.assertTrue(raw.startswith(b"---\r\n"))
        self.assertIn(b"rows:\r\n  - n: x\r\n    u: y\r\n", raw)
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))

    def test_note_without_frontmatter_gets_one(self):
        self.path.write_text("元の本文\n", encoding="utf-8")
        vault.write_note(self.cfg, "knowledge", "題", "足す本文")
        self.assertEqual(self.path.read_text(encoding="utf-8"),
                         f"---\nkind: atom\nupdated: {vault.today()}\n" + self.tail())

    def test_memo_append_keeps_other_properties(self):
        argv = ["memo", "--scope", "knowledge", "--kind", "tip", "--name", "a-memo", "--title", "題", "--detail", "やる",
                "--keywords", "新"]
        self.path.write_text(self.HEAD + "memo: a-memo\n---\n\n本文\n", encoding="utf-8")
        self.assertEqual(self.run_main(*argv)[0], 0)
        text = self.path.read_text(encoding="utf-8")
        self.assertTrue(text.startswith(self.HEAD + f"memo: a-memo\nupdated: {vault.today()}\ntags: [新]\n---\n\n本文\n"), text)


class IngestedTest(VaultTestBase):
    def test_ingested_matches_sources_loosely(self):
        code, _ = self.run_main("note", "--title", "注意機構", "--body", "本文", "--sources", "https://arxiv.org/abs/1706.03762/")
        self.assertEqual(code, 0)
        self.assertEqual(vault.ingested(self.cfg, "http://arxiv.org/abs/1706.03762"), ["llm-wiki/knowledge/注意機構.md"])
        self.assertEqual(vault.ingested(self.cfg, "https://example.com"), [])
        log = (self.vault_dir / "llm-wiki" / "meta" / "log.md").read_text(encoding="utf-8")
        self.assertIn("← https://arxiv.org/abs/1706.03762/", log)

    def test_append_does_not_repeat_title_heading(self):
        p, _ = vault.write_note(self.cfg, "knowledge", "注意機構", "本文")
        vault.write_note(self.cfg, "knowledge", "注意機構", "# 注意機構\n\n足す話")
        self.assertEqual(p.read_text(encoding="utf-8").count("# 注意機構"), 1)


if __name__ == "__main__":
    unittest.main()
