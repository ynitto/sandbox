"""スキーマ v2（フロントマター・フォルダ配置）の CLI 経由の検証。

- init が v2 レイアウトを生成すること
- lint の v2 検査（出典の実在・陳腐化・重複・未登録タグ・ソース改変・kind）
- 旧レイアウトの検出（読み書き可能＋移行推奨の警告）
- ingest copy のソース用フロントマター付与と、stamp の初期フィールド設定
- v2 レイアウトからの wiki_migrate

実行: python3 -m unittest discover -s .github/skills/wiki-use/tests
"""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
TODAY = date.today().isoformat()
LONG_BODY = "本文です。" * 30


def page(title, kind, body=LONG_BODY, **fields):
    lines = ["---", f"title: {title}", f"kind: {kind}"]
    for key, value in fields.items():
        if isinstance(value, list):
            lines.append(f"{key}:")
            lines.extend(f"  - {item}" for item in value)
        else:
            lines.append(f"{key}: {value}")
    lines.append("---")
    return "\n".join(lines) + f"\n\n{body}\n"


class WikiSchemaV2Test(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.agent = self.root / ".claude"
        self.scripts = self.agent / "skills/wiki-use/scripts"
        shutil.copytree(SCRIPTS, self.scripts, ignore=shutil.ignore_patterns("__pycache__"))
        self.registry = self.agent / "skill-registry.json"
        self.wiki = self.root / "wiki-root"
        self.env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1",
                    "KNOWLEDGE_STORE_VAULT_PY": str(self.root / "missing-vault.py")}

    def run_cli(self, script, *args, status=0):
        proc = subprocess.run([sys.executable, str(self.scripts / f"{script}.py"), *args],
                              cwd=self.root, env=self.env, capture_output=True, encoding="utf-8")
        self.assertEqual(proc.returncode, status, proc.stdout + proc.stderr)
        return proc

    def configure(self, wiki_root=None):
        config = {"skill_configs": {"wiki-use": {"wiki_root": str(wiki_root or self.wiki)}}}
        self.registry.write_text(json.dumps(config), encoding="utf-8")

    def write(self, relative, content):
        target = self.wiki / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return target

    def test_init_creates_v2_layout(self):
        self.run_cli("wiki_init", "--non-interactive", "--wiki-root", str(self.wiki))
        for name in ("atom", "topic", "sources", "sources/assets", "meta"):
            self.assertTrue((self.wiki / name).is_dir(), name)
        for name in ("SCHEMA.md", "index.md", "log.md", "meta/hot.md", "meta/queries.md"):
            self.assertTrue((self.wiki / name).is_file(), name)
        self.assertFalse((self.wiki / "wiki").exists())
        schema = (self.wiki / "SCHEMA.md").read_text(encoding="utf-8")
        self.assertIn("## タグ分類", schema)
        self.assertIn("## 運用ルール", schema)
        self.assertIn("`atom/`", schema)
        self.assertIn("last_verified", schema)

    def build_lint_wiki(self):
        self.write("SCHEMA.md",
                   "# Wiki スキーマ\n\n## タグ分類\n\n- `known` — 既知のタグ\n\n## ドメイン\n\nテスト用\n")
        self.write("sources/doc.md", "出典の本文\n")
        digest = hashlib.sha256("別の本文\n".encode("utf-8")).hexdigest()
        self.write("sources/tampered.md", f"---\nsha256: {digest}\n---\n改変された本文\n")
        stems = ["good", "bad-source", "stale", "dup-a", "dup-b", "bad-tag", "no-kind", "wrong-kind"]
        self.write("index.md", "# Wiki インデックス\n\n" + "\n".join(f"- [[{s}]]" for s in stems) + "\n")
        common = dict(type="concept", tags=["known"], created="2026-01-01", updated="2026-01-01",
                      summary="概要です")
        self.write("atom/good.md", page("良いページ", "atom", sources=["sources/doc.md"],
                                        last_verified=TODAY, **common))
        self.write("atom/bad-source.md", page("出典なしページ", "atom",
                                              sources=["sources/missing.pdf"], **common))
        self.write("atom/stale.md", page("古いページ", "atom", last_verified="2020-01-01", **common))
        self.write("atom/dup-a.md", page("重複タイトル", "atom", aliases=["共有別名"], **common))
        self.write("atom/dup-b.md", page("重複タイトル", "atom", aliases=["共有別名"], **common))
        self.write("atom/bad-tag.md", page("タグ違反ページ", "atom", tags=["unknown-tag"],
                                           created="2026-01-01", updated="2026-01-01",
                                           type="concept", summary="概要です"))
        no_kind = page("kindなしページ", "atom", **common).replace("kind: atom\n", "")
        self.write("atom/no-kind.md", no_kind)
        self.write("topic/wrong-kind.md", page("配置違いページ", "atom", summary="概要です",
                                               created="2026-01-01", updated="2026-01-01"))

    def test_lint_v2_checks(self):
        self.build_lint_wiki()
        self.configure()
        output = self.run_cli("wiki_lint").stdout
        self.assertIn("出典が見つかりません: atom/bad-source.md → sources/missing.pdf", output)
        self.assertIn("陳腐化の疑い: atom/stale.md (last_verified: 2020-01-01", output)
        self.assertIn("タイトルの重複: 重複タイトル (atom/dup-a.md, atom/dup-b.md)", output)
        self.assertIn("別名の衝突: 共有別名 (atom/dup-a.md, atom/dup-b.md)", output)
        self.assertIn("未登録タグ: atom/bad-tag.md → unknown-tag", output)
        self.assertIn("kind がありません: atom/no-kind.md", output)
        self.assertIn("kind が配置と一致しません: topic/wrong-kind.md (kind: atom, 配置: topic)", output)
        self.assertIn("ソース改変の疑い: sources/tampered.md", output)
        self.assertNotIn("atom/good.md", output)
        relaxed = self.run_cli("wiki_lint", "--stale-days", "100000").stdout
        self.assertNotIn("陳腐化の疑い", relaxed)

    def test_lint_and_query_on_legacy_layout(self):
        self.write("wiki/atoms/old.md", page("旧ページ", "atom", type="concept", summary="概要です",
                                              created="2026-01-01", updated="2026-01-01"))
        self.write("index.md", "# Wiki インデックス\n\n- [[old]]\n")
        self.write("SCHEMA.md", "# Wiki スキーマ\n")
        self.configure()
        output = self.run_cli("wiki_lint").stdout
        self.assertIn("旧レイアウト", output)
        self.assertIn("wiki_migrate.py", output)
        self.assertNotIn("kind がありません", output)
        listing = self.run_cli("wiki_query", "list-pages").stdout
        self.assertIn("旧ページ", listing)

    def test_ingest_copy_stamps_source_frontmatter(self):
        self.wiki.mkdir(parents=True)
        self.configure()
        external = self.root / "article.md"
        external.write_text("# 記事\n\n取り込みたい本文です。\n", encoding="utf-8")
        self.run_cli("wiki_ingest", "copy", "--source", str(external),
                     "--url", "https://example.com/a")
        stored = self.wiki / "sources/article.md"
        self.assertTrue(stored.is_file())
        text = stored.read_text(encoding="utf-8")
        self.assertIn(f"ingested: {TODAY}", text)
        self.assertIn("source_url: https://example.com/a", text)
        self.assertIn("sha256: ", text)
        self.assertIn("取り込みたい本文です。", text)
        self.assertNotIn("ソース改変の疑い", self.run_cli("wiki_lint").stdout)
        with stored.open("a", encoding="utf-8") as stream:
            stream.write("追記で改変\n")
        self.assertIn("ソース改変の疑い: sources/article.md", self.run_cli("wiki_lint").stdout)
        other = self.root / "other.md"
        other.write_text("全く違う本文\n", encoding="utf-8")
        failed = self.run_cli("wiki_ingest", "copy", "--source", str(other),
                              "--name", "article.md", status=1)
        self.assertIn("内容が異なるファイルが既にあります", failed.stderr)

    def test_ingest_stamp_initializes_and_updates_fields(self):
        self.configure()
        new_page = self.write("atom/new-page.md",
                              "---\ntitle: 新規ページ\ntype: concept\n"
                              "sources:\n  - sources/a.md\n  - sources/b.md\n---\n\n本文\n")
        self.run_cli("wiki_ingest", "stamp", "--pages", "atom/new-page.md")
        text = new_page.read_text(encoding="utf-8")
        self.assertIn(f"created: {TODAY}", text)
        self.assertIn(f"updated: {TODAY}", text)
        self.assertIn(f"last_verified: {TODAY}", text)
        self.assertIn("confidence: medium", text)
        self.assertIn("kind: atom", text)

        old_page = self.write("atom/old-page.md",
                              "---\ntitle: 既存ページ\nkind: atom\ntype: concept\n"
                              "created: 2026-01-01\nupdated: 2026-01-01\n"
                              "sources:\n  - sources/a.md\n---\n\n本文\n")
        self.run_cli("wiki_ingest", "stamp", "--pages", "atom/old-page.md")
        text = old_page.read_text(encoding="utf-8")
        self.assertIn(f"updated: {TODAY}", text)
        self.assertIn("last_verified: 2026-01-01", text)
        self.assertIn("confidence: low", text)
        self.run_cli("wiki_ingest", "stamp", "--pages", "atom/old-page.md", "--verified")
        self.assertIn(f"last_verified: {TODAY}", old_page.read_text(encoding="utf-8"))

    def test_migrate_from_v2_layout(self):
        self.write("atom/first.md", page("第一ページ", "atom", type="concept", summary="概要です",
                                         created="2026-01-01", updated="2026-01-01")
                   + "\n[[second]]\n")
        self.write("topic/second.md", page("第二ページ", "topic", summary="概要です",
                                           created="2026-01-01", updated="2026-01-01"))
        self.write("meta/hot.md", "# Hot\n")
        self.write("meta/queries.md", "# Queries\n")
        self.write("SCHEMA.md", "# 規約\n")
        self.write("log.md", "# Wiki 操作ログ\n")
        self.write("sources/origin.md", "# 原文\n\n移行されるソース\n")
        self.write("sources/assets/note.txt", "添付\n")
        before = {p.relative_to(self.wiki): p.read_bytes()
                  for p in self.wiki.rglob("*") if p.is_file()}
        self.configure()
        destination = self.root / "v2-store"
        output = self.run_cli("wiki_migrate", "--to", str(destination)).stdout
        self.assertIn("atom: 1 件, topic: 1 件", output)
        self.assertTrue((destination / "atom/第一ページ.md").is_file())
        self.assertTrue((destination / "topic/第二ページ.md").is_file())
        self.assertEqual((destination / "meta/hot.md").read_text(encoding="utf-8"), "# Hot\n")
        self.assertEqual((destination / "sources/origin.md").read_text(encoding="utf-8"),
                         "# 原文\n\n移行されるソース\n")
        self.assertTrue((destination / "sources/assets/note.txt").is_file())
        config = json.loads(self.registry.read_text(encoding="utf-8"))["skill_configs"]["wiki-use"]
        self.assertEqual(config["store_root"], str(destination))
        after = {p.relative_to(self.wiki): p.read_bytes()
                 for p in self.wiki.rglob("*") if p.is_file()}
        self.assertEqual(before, after)


    def test_migrate_copies_both_layouts_and_preserves_qualified_links(self):
        fields = dict(type="concept", summary="概要です", created="2026-01-01", updated="2026-01-01")
        self.write("atom/shared.md", page("新ページ", "atom", **fields))
        self.write("wiki/atoms/shared.md", page("旧ページ", "atom", **fields))
        self.write("topic/links.md", page("リンク集", "topic", **fields)
                   + "\n[[atom/shared]] と [[wiki/atoms/shared]]\n"
                     "\n| 参照 |\n| --- |\n| [[atom/shared\\|別名]] [[wiki/atoms/shared#節\\|別名]] |\n")
        self.configure()
        destination = self.root / "mixed-store"
        output = self.run_cli("wiki_migrate", "--to", str(destination)).stdout
        self.assertIn("atom: 2 件, topic: 1 件", output)
        migrated = (destination / "topic/リンク集.md").read_text(encoding="utf-8")
        self.assertIn("[[新ページ]] と [[旧ページ]]", migrated)
        self.assertIn("| [[新ページ\\|別名]] [[旧ページ#節\\|別名]] |", migrated)

    def test_invalid_source_link_rewrite(self):
        fields = dict(type="concept", summary="概要", created="2026-01-01", updated="2026-01-01")
        self.write("atom/doc.md", page("記事", "atom", body="[[sources/doc.md]]", **fields))
        self.write("sources/doc.md", "出典")
        self.configure()
        dest = self.root / "store"
        self.run_cli("wiki_migrate", "--to", str(dest))
        self.assertIn("[[sources/doc.md]]", (dest / "atom/記事.md").read_text(encoding="utf-8"))

    def test_migrate_keeps_literal_links_in_code(self):
        fields = dict(type="concept", summary="概要です", created="2026-01-01", updated="2026-01-01")
        self.write("wiki/atoms/old.md", page("新ページ", "atom", **fields))
        literals = (
            "例: `[[wiki/atoms/old]]` と `` [[wiki/atoms/old|alias]] ` ``\n"
            "\n````markdown\n[[wiki/atoms/old]]\n```\n[[wiki/atoms/old|example]]\n````\n"
            "\n~~~md\n[[wiki/atoms/old]]\n~~~~\n"
        )
        self.write("wiki/topics/links.md", page("リンク集", "topic", body=literals + "\n実リンク [[wiki/atoms/old]] と \\`[[wiki/atoms/old]]\\`", **fields))
        self.configure()
        destination = self.root / "literal-store"
        self.run_cli("wiki_migrate", "--to", str(destination))
        text = (destination / "topic/リンク集.md").read_text(encoding="utf-8")
        self.assertIn(literals, text)
        self.assertIn("実リンク [[新ページ]] と \\`[[新ページ]]\\`", text)

    def test_init_rerun_keeps_legacy_layout(self):
        self.write("wiki/atoms/old.md", page("旧ページ", "atom", type="concept", summary="概要です",
                                              created="2026-01-01", updated="2026-01-01"))
        self.write("index.md", "# Wiki インデックス\n\n- [[old]]\n")
        self.write("SCHEMA.md", "# Wiki スキーマ\n")
        self.configure()
        self.run_cli("wiki_init", "--non-interactive", "--wiki-root", str(self.wiki))
        self.assertFalse((self.wiki / "atom").exists())
        self.assertFalse((self.wiki / "topic").exists())
        self.assertTrue((self.wiki / "wiki/meta/hot.md").is_file())
        listing = self.run_cli("wiki_query", "list-pages").stdout
        self.assertIn("旧ページ", listing)

    def test_mixed_layout_pages_are_visible_and_links_resolve(self):
        body = ("[[new#詳細]] と [[atom/new]] と [[new|表示名]] へのリンク。" + LONG_BODY)
        self.write("atom/new.md", page("新規ページ", "atom", type="concept", summary="概要です",
                                       created="2026-01-01", updated="2026-01-01"))
        self.write("wiki/atoms/linker.md", page("旧側ページ", "atom", body=body, type="concept",
                                                summary="概要です", created="2026-01-01",
                                                updated="2026-01-01"))
        self.write("index.md", "# Wiki インデックス\n\n- [[new]]\n- [[linker]]\n")
        self.write("SCHEMA.md", "# Wiki スキーマ\n")
        self.configure()
        listing = self.run_cli("wiki_query", "list-pages").stdout
        self.assertIn("新規ページ", listing)
        self.assertIn("旧側ページ", listing)
        output = self.run_cli("wiki_lint").stdout
        self.assertIn("旧レイアウト", output)
        self.assertNotIn("リンク切れ", output)

    def test_index_links_with_alias_heading_or_folder_count_as_registered(self):
        common = dict(type="concept", summary="概要です", created="2026-01-01", updated="2026-01-01")
        for stem in ("aliased", "headed", "foldered", "orphan"):
            self.write(f"atom/{stem}.md", page(stem, "atom", **common))
        index = self.write("index.md", "# Wiki インデックス\n\n## atoms\n\n"
                                       "- [[aliased|表示名]]\n- [[headed#見出し]]\n- [[atom/foldered]]\n")
        self.write("SCHEMA.md", "# Wiki スキーマ\n")
        self.configure()
        output = self.run_cli("wiki_lint", "--fix").stdout
        self.assertIn("孤立ページ: atom/orphan.md", output)
        for stem in ("aliased", "headed", "foldered"):
            self.assertNotIn(f"孤立ページ: atom/{stem}.md", output)
        text = index.read_text(encoding="utf-8")
        self.assertIn("- [[orphan]]", text)
        for stem in ("aliased", "headed", "foldered"):
            self.assertNotIn(f"[[{stem}]]", text)
        self.assertNotIn("孤立ページ", self.run_cli("wiki_lint").stdout)

    def test_links_in_a_table_with_escaped_pipe(self):
        common = dict(type="concept", summary="概要です", created="2026-01-01", updated="2026-01-01")
        self.write("atom/listed.md", page("listed", "atom", **common))
        self.write("atom/linker.md", page("linker", "atom", body=LONG_BODY + "\n\n| a |\n| - |\n| [[missing\\|x]] |\n", **common))
        self.write("index.md", "# Wiki インデックス\n\n| 題 |\n| --- |\n| [[listed\\|表示名]] |\n| [[atom/linker\\|表示名]] |\n")
        self.write("SCHEMA.md", "# Wiki スキーマ\n")
        self.configure()
        output = self.run_cli("wiki_lint").stdout
        self.assertNotIn("孤立ページ", output)
        self.assertIn("リンク切れ: atom/linker.md → [[missing]]", output)

    def test_copy_and_stamp_in_store_mode(self):
        store = self.root / "store"
        self.run_cli("wiki_init", "--backend", "folder", "--store-root", str(store))
        external = self.root / "ext.md"
        external.write_text("# 外部記事\n\nストアへ取り込む本文です。\n", encoding="utf-8")
        self.run_cli("wiki_ingest", "copy", "--source", str(external))
        self.assertTrue((store / "sources/ext.md").is_file())
        note = store / "atom/ストアページ.md"
        note.write_text("---\ntitle: ストアページ\nkind: atom\nsummary: 概要です\n---\n\n本文\n",
                        encoding="utf-8")
        self.run_cli("wiki_ingest", "stamp", "--pages", "atom/ストアページ.md")
        text = note.read_text(encoding="utf-8")
        self.assertIn(f"last_verified: {TODAY}", text)
        self.assertIn("confidence: low", text)


if __name__ == "__main__":
    unittest.main()
