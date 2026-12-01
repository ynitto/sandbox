"""既存の frontmatter から情報を保持して変換する。"""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import knowledge_store as store


class ConvertTest(unittest.TestCase):
    def convert(self, source, relative, text):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / relative
            path.parent.mkdir(parents=True)
            path.write_text(text, encoding="utf-8")
            result = subprocess.run([sys.executable, store.__file__, "convert", "--from", source,
                                     "--file", str(path)], capture_output=True, encoding="utf-8")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(path.read_text(encoding="utf-8"), text)
        meta, body = store.parse_note(result.stdout)
        for key in ("title", "kind", "summary", "created", "updated"):
            self.assertTrue(meta.get(key), key)
        return meta, body

    def test_ltm_memory(self):
        # ltm-use/references/memory-format.md の管理フィールド。
        meta, body = self.convert("ltm", "home/tools/雛形.md", """---
id: mem-20261201-001
title: "雛形"
created: "2026-12-01"
updated: "2026-12-02"
status: active  # active | archived | deprecated
scope: home
tags: [テンプレート, "値, 値"]
related: [home/tools/別の記憶.md]
access_count: 2
last_accessed: ""
user_rating: -1
correction_count: 1
share_score: 73
promoted_from: ""
summary: "雛形の作り方"
memory_type: procedural
importance: normal
consolidated_from:
- mem-20261111-001
consolidated_to: ""
retention_score: 0.8
custom: keep
---
# 雛形
既存の本文。
""")
        self.assertEqual(meta, {
            "kind": "memory", "id": "mem-20261201-001", "status": "active", "title": "雛形",
            "created": "2026-12-01", "updated": "2026-12-02", "scope": "home",
            "tags": ["テンプレート", "値, 値"], "summary": "雛形の作り方", "custom": "keep",
            "ltm": {"access_count": 2, "last_accessed": "", "user_rating": -1, "correction_count": 1,
                    "share_score": 73, "promoted_from": "", "memory_type": "procedural",
                    "importance": "normal", "consolidated_from": ["mem-20261111-001"],
                    "consolidated_to": "", "retention_score": 0.8},
        })
        self.assertIn("既存の本文。\n\n## 関連\n\n- [[別の記憶]]", body)

    def test_wiki_atom(self):
        # wiki-use/references/page-conventions.md の atom と出典リスト。
        meta, body = self.convert("wiki", "wiki/atoms/attention.md", """---
title: "注意機構"
type: concept
aliases: [Attention, 注意]
tags: [機械学習]
created: 2026-11-01
updated: 2026-12-01
sources:
  - "Paper #1"
  - 'https://example.org/paper'
summary: "情報の重み付け"
related:
  - wiki/topics/Transformer.md
  - 'wiki/atoms/自己注意.md'
extra: false
"plugin:note": keep
---
# 注意機構
""")
        self.assertEqual(meta, {
            "kind": "atom", "title": "注意機構", "type": "concept", "aliases": ["Attention", "注意"],
            "tags": ["機械学習"], "created": "2026-11-01", "updated": "2026-12-01",
            "sources": ["Paper #1", "https://example.org/paper"], "summary": "情報の重み付け",
            "extra": False, "plugin:note": "keep",
        })
        self.assertTrue(body.endswith("## 関連\n\n- [[Transformer]]\n- [[自己注意]]\n"))

    def test_folded_summary_survives_conversion(self):
        meta, body = self.convert("ltm", "home/tools/題.md", """---
title: 題
id: mem-20261201-001
status: active
summary: >
  一行目
  二行目
---
本文。
""")
        self.assertEqual(meta["summary"], "一行目 二行目\n")
        self.assertEqual(body, "本文。\n")

    def test_obsidian_note(self):
        # obsidian-use/references/wiki.md の scope とプロジェクト固有プロパティ。
        meta, body = self.convert("obsidian", "llm-wiki/projects/demo/対処.md", """---
title: 対処
type: memo
scope: project
project: demo
aliases: [回避]
tags: [手順]
sources: [https://example.org]
created: 2026-12-01
updated: 2026-12-01
summary: 再試行
kind: tip
other:
  value: 2
---
# 対処

[[再試行]]
""")
        self.assertEqual(meta, {
            "kind": "memo", "memo_kind": "tip", "title": "対処", "type": "memo", "scope": "project",
            "project": "demo", "aliases": ["回避"], "tags": ["手順"], "sources": ["https://example.org"],
            "created": "2026-12-01", "updated": "2026-12-01", "summary": "再試行", "other": {"value": 2},
        })
        self.assertEqual(body, "# 対処\n\n[[再試行]]\n")

    def test_placement_and_missing_fields(self):
        for source, relative, expected in (
            ("wiki", "wiki/topics/題.md", "topic"),
            ("obsidian", "llm-wiki/knowledge/題.md", "atom"),
            ("obsidian", "llm-wiki/envs/host/題.md", "memo"),
            ("obsidian", "未分類/題.md", "memo"),
        ):
            with self.subTest(relative=relative):
                meta, _ = self.convert(source, relative, "# 題\n\n本文です。\n")
                self.assertEqual((meta["title"], meta["summary"], meta["kind"]), ("題", "本文です。", expected))
