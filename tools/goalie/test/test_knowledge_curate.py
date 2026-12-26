"""ナレッジの整理（knowledge_curate）を確かめる。Wiki のページと記憶はテストが手書きの役で置く。"""
import datetime as dt
import errno
import io
import json
import os
import re
import shutil
from pathlib import Path
import tempfile
import unittest
import unittest.mock
from contextlib import redirect_stdout
import sys
import subprocess

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import knowledge_curate as kc
import stages

NOW = dt.datetime(2026, 12, 26, 3, 30, tzinfo=dt.timezone(dt.timedelta(hours=9)))
LONG = "この段落は十分な長さの本文です。" * 10


class CurateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.ws, self.vault = root / "hub", root / "vault"
        (self.ws / ".goalie/config").mkdir(parents=True)
        self.vault.mkdir()
        (self.ws / ".goalie/obsidian.json").write_text(json.dumps({"vault": str(self.vault)}), encoding="utf-8")
        self.wiki = self.vault / "llm-wiki"
        (self.wiki / "atom").mkdir(parents=True)
        (self.wiki / "topic").mkdir()
        self.index(["ok-page"])

    # ------------------------------------------------------------ 道具

    def configure(self, **block):
        path = self.ws / kc.CONFIG
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        data.setdefault("knowledge_curate", {}).update(block)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def index(self, names):
        lines = ["# Wiki インデックス", "", "## atoms", *[f"- [[{n}]]" for n in names], "", "## topics", ""]
        (self.wiki / "index.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def page(self, name, body=None, *, folder="atom", mtime=None, **meta):
        body = LONG + f"（{name}）" if body is None else body    # 既定はページごとに違う本文（重複にしない）
        meta.setdefault("title", name)
        meta.setdefault("kind", folder)
        if not any(k.casefold() == "visibility" for k in meta):
            meta["visibility"] = "public"                      # 共有は明示したときだけ（visibility=None で宣言なし）
        meta = {k: v for k, v in meta.items() if v is not None}
        lines = ["---"] + [f"{k}: {json.dumps(v, ensure_ascii=False)}" for k, v in meta.items()] + ["---", body]
        path = self.wiki / folder / f"{name}.md"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def pending_page(self, body=None):
        # 退避・復帰・期限のテストには自動反映されない提案を使う。
        self.index(["ok-page", "orphan"])
        return self.page("orphan", body, kind="topic")

    def memory(self, ident, title, body=None, **ltm):
        fields = {"memory_type": "semantic", "importance": "high", "access_count": 5, "user_rating": 1}
        fields.update(ltm)
        lines = ["---", "kind: memory", f"id: {ident}", f"title: {json.dumps(title, ensure_ascii=False)}",
                 "status: active", "category: general", "summary: 要点の要約です。", "created: 2026-10-01",
                 "updated: 2026-11-01", "tags: [infra]", "ltm:"] + [f"  {k}: {v}" for k, v in fields.items()]
        lines += ["---", f"# {title}", "", "## コンテキスト", "経緯です。", "", "## 学び・結論",
                  body or ("切り出せる一般的な知識の本文です。" * 6)]
        path = self.wiki / "memory" / f"{title}.md"     # ストア経由の記憶は題のファイル名
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    def run_curate(self, **options):
        return kc.run(self.ws, now=NOW, **options)

    def ledger(self):
        return kc.load_ledger(self.ws)

    def notes(self, place="public"):
        folder = self.wiki / ("private/curate" if place == "private" else "curate")
        return {p.name: p.read_text(encoding="utf-8") for p in sorted(folder.glob("*.md")) if p.name != "まとめ.md"} if folder.is_dir() else {}

    def kinds(self, place="public"):
        return sorted(name.split("-", 1)[0] for name in self.notes(place))

    def wiki_snapshot(self):
        return {p: p.read_bytes() for p in self.wiki.rglob("*")
                if p.is_file() and "curate" not in p.relative_to(self.wiki).parts and p.name != ".gitignore"}

    # ------------------------------------------------------------ 段と設定

    def test_explicit_false_disables_run_and_stage(self):
        self.configure(enabled=False)
        self.assertEqual(self.run_curate(), {"state": "disabled"})
        self.assertFalse((self.wiki / "curate").exists())
        self.assertEqual(stages.slow_stages(self.ws, {"knowledge_curate": {"enabled": False}}), [])

    def test_enabled_by_default(self):
        self.assertTrue(kc.settings(self.ws)["enabled"])
        for config in ({}, {"knowledge_curate": {}}, {"knowledge_curate": {"enabled": "false"}},
                       {"knowledge_curate": {"enabled": 0}}, {"knowledge_curate": {"enabled": True}}):
            with self.subTest(config=config):
                (self.ws / kc.CONFIG).write_text(json.dumps(config), encoding="utf-8")
                self.assertTrue(kc.settings(self.ws)["enabled"])
                self.assertEqual([s[0] for s in stages.slow_stages(self.ws, config)], ["knowledge_curate"])

    def test_daily_stage(self):
        (key, name, commands, rule), = stages.slow_stages(self.ws, {})
        self.assertEqual((key, name, rule), ("knowledge_curate", "knowledge_curate", {"at": "03:30", "grace_hours": 6}))
        self.assertEqual(commands, [["knowledge_curate", "--dir", str(self.ws), "run"]])
        self.assertIn("knowledge_curate", stages.ALLOWED)
        # 番は schedule.knowledge_curate で変えられる。振り分けの段には混ぜない。
        config = {"knowledge_curate": {"enabled": True}, "feed_triage": {},
                  "schedule": {"knowledge_curate": {"at": "05:00", "grace_hours": 2}}}
        specs = {key: (commands, rule) for key, _, commands, rule in stages.slow_stages(self.ws, config)}
        self.assertEqual(specs["knowledge_curate"][1], {"at": "05:00", "grace_hours": 2})
        self.assertNotIn("knowledge_curate", [argv[0] for argv in specs["feed_triage"][0]])

    def test_daily_rule_fits_decide(self):
        rule = {"at": "03:30", "grace_hours": 6}
        due, slot, _, _ = stages.decide(rule, {}, NOW, stages.DEFAULT_LIMITS)
        self.assertEqual((due, slot), (True, "2026-12-26"))
        self.assertFalse(stages.decide(rule, {"last_success_slot": "2026-12-26"}, NOW, stages.DEFAULT_LIMITS)[0])
        self.assertFalse(stages.decide(rule, {}, NOW.replace(hour=2), stages.DEFAULT_LIMITS)[0])

    def test_settings_ignore_bad_types_and_have_no_adoption_switch(self):
        self.configure(max_pages=True, max_memories=0, stale_days="9", auto_adopt=True, allow_private_model="yes")
        conf = kc.settings(self.ws)
        self.assertEqual((conf["max_pages"], conf["max_memories"], conf["stale_days"]), (20, 10, 180))
        self.assertFalse(conf["allow_private_model"])
        self.assertNotIn("auto_adopt", conf)
        # 非共有をモデルへ渡す許可は、集約の allow_private_copilot とは別（明示したときだけ）
        data = json.loads((self.ws / kc.CONFIG).read_text(encoding="utf-8"))
        data["intake"] = {"allow_private_copilot": True}
        (self.ws / kc.CONFIG).write_text(json.dumps(data), encoding="utf-8")
        self.assertFalse(kc.model_allowed(kc.settings(self.ws), "private"))
        self.assertTrue(kc.model_allowed(kc.settings(self.ws), "public"))
        self.configure(allow_private_model=True)
        self.assertTrue(kc.model_allowed(kc.settings(self.ws), "private"))

    # ------------------------------------------------------------ Wiki の整理

    def test_wiki_findings_change_only_index_and_schema(self):
        self.page("ok-page", LONG + " [[ok-page]]", last_verified="2026-12-01")
        self.page("orphan", LONG)
        self.page("linker", LONG + " [[nowhere]]")
        self.page("wrong-kind", LONG, kind="topic")
        self.page("cited", LONG, sources=["sources/missing.md", "https://example.invalid/a"])
        self.page("old", LONG, last_verified="2025-01-01")
        self.page("tagged", LONG, tags=["unknown-tag"])
        self.page("tiny", "短い")
        self.page("twin-a", LONG + "同じ本文。")
        self.page("twin-b", LONG + "同じ本文。", aliases=["twin-a"])
        (self.wiki / "SCHEMA.md").write_text("# スキーマ\n\n## タグ分類\n\n- `infra`\n\n## 運用\n", encoding="utf-8")
        self.index(["ok-page", "linker", "wrong-kind", "cited", "old", "tagged", "tiny", "twin-a", "twin-b"])
        before = self.wiki_snapshot()
        result = self.run_curate()
        self.assertEqual(result["state"], "done")
        self.assertEqual(result["pages"], 10)
        kinds = self.kinds()
        for kind in ("broken_link", "kind_mismatch", "stale",
                     "short", "duplicate_title", "duplicate_body"):
            self.assertIn(kind, kinds, kind)
        # 見つからない出典は区分を確かめられないので、そのページの提案は非共有
        self.assertIn("missing_source", self.kinds("private"))
        self.assertNotIn("missing_source", kinds)
        # 正常なページ・URL の出典・最近の last_verified は所見にしない
        text = "".join(self.notes().values())
        self.assertNotIn("example.invalid", text)
        self.assertFalse(any("ok-page" in name for name in self.notes()))
        self.assertEqual({p.name for p, raw in before.items() if p.read_bytes() != raw}, {"index.md", "SCHEMA.md"})
        for part in ("generated_by: goalie", "curate_approve: false", "curate_reject: false", '"goalie/curate"',
                     "aliases: ", "keywords: ", 'id: "wiki:atom/tiny.md"'):
            self.assertIn(part, text)

    def test_sources_and_digest_are_not_inputs(self):
        (self.wiki / "sources").mkdir()
        (self.wiki / "sources/raw.md").write_text("---\ntitle: raw\n---\n短い", encoding="utf-8")
        (self.wiki / "digest").mkdir()
        (self.wiki / "digest/まとめ.md").write_text("---\ngenerated_by: goalie\nkind: topic\n---\n短い", encoding="utf-8")
        self.page("digest-like", "短い", folder="atom", generated_by="goalie")
        self.page("ok-page")
        result = self.run_curate()
        self.assertEqual(result["pages"], 1)
        self.assertEqual(set(self.ledger()["targets"]), {"wiki:atom/ok-page.md"})
        self.assertEqual(self.notes(), {})

    def test_budget_splits_fresh_and_backlog_and_continues(self):
        base = NOW.timestamp() - 10 * 86400
        for n in range(6):
            self.page(f"p{n}", mtime=base + n * 3600)
        self.index([f"p{n}" for n in range(6)])
        result = self.run_curate(max_pages=4)
        self.assertEqual((result["pages"], result["remaining"]["pages"]), (4, 2))
        # 新しい順に 2 件（p5・p4）、最も古い未処理の順に 2 件（p0・p1）
        self.assertEqual(set(self.ledger()["targets"]), {f"wiki:atom/p{n}.md" for n in (5, 4, 0, 1)})
        result = self.run_curate(max_pages=4)
        self.assertEqual((result["pages"], result["remaining"]["pages"]), (2, 0))
        self.assertEqual(self.run_curate()["pages"], 0)      # 版が同じなら見直さない
        self.page("p2", LONG + "追記")                         # 版が変わったら見直す
        self.assertEqual(self.run_curate()["pages"], 1)

    def test_rejected_proposal_is_not_reproposed_until_version_changes(self):
        self.page("ok-page")
        self.pending_page()
        self.run_curate()
        (name, text), = self.notes().items()
        path = self.wiki / "curate" / name
        path.write_text(text.replace("curate_reject: false", "curate_reject: true"), encoding="utf-8")
        result = self.run_curate()
        self.assertEqual(result["rejected"], 1)
        rows = self.ledger()["proposals"]
        self.assertEqual([row["state"] for row in rows.values()], ["rejected"])
        # 見直しの日数を過ぎても、版が同じなら同じ案は出さない
        later = NOW + dt.timedelta(days=40)
        kc.run(self.ws, now=later)
        self.assertEqual([row["state"] for row in self.ledger()["proposals"].values()], ["rejected"])
        self.assertEqual(len(self.notes()), 1)
        # 版が変わると新しいキーで出し直す
        self.pending_page(LONG + "追記しました")
        kc.run(self.ws, now=later)
        states = sorted(row["state"] for row in self.ledger()["proposals"].values())
        self.assertEqual(states, ["open", "rejected"])

    def test_resolved_proposal_note_is_removed_only_if_untouched(self):
        self.page("ok-page")
        self.pending_page()
        self.page("short-one", "短い")
        self.index(["ok-page", "short-one", "orphan"])
        self.run_curate()
        self.assertEqual(self.kinds(), ["kind_mismatch", "short"])
        short_note = next(self.wiki / "curate" / n for n in self.notes() if n.startswith("short"))
        short_note.write_text(short_note.read_text(encoding="utf-8") + "\n人のメモ\n", encoding="utf-8")
        self.index(["ok-page", "short-one", "orphan"])
        self.page("short-one", LONG)
        self.page("orphan", LONG + "追記")
        result = self.run_curate()
        self.assertEqual(result["resolved"], 2)
        self.assertEqual(self.kinds(), ["short"])          # 人が手を入れたノートは残す
        self.assertEqual(sorted(r["state"] for r in self.ledger()["proposals"].values()), ["resolved", "resolved"])

    def test_missing_target_is_only_marked(self):
        self.page("ok-page")
        gone = self.pending_page()
        self.run_curate()
        gone.unlink()
        result = self.run_curate()
        self.assertEqual(result["missing"], 1)
        ledger = self.ledger()
        self.assertTrue(ledger["targets"]["wiki:atom/orphan.md"]["missing"])
        self.assertEqual([r["state"] for r in ledger["proposals"].values()], ["open"])   # 提案も消さない

    def test_unreadable_page_is_a_warning_not_a_deletion(self):
        self.page("ok-page")
        broken = self.pending_page()
        self.run_curate()
        (name, original), = self.notes().items()
        broken.write_bytes(b"---\ntitle: x\n---\n\xff\xfe broken")
        result = self.run_curate()
        # 区分を確かめられない対象の共有の提案は退避する（確認不能だけなので hold は残さない）
        self.assertEqual(result["warnings"], {"unreadable": 1, "withdraw": 1})
        self.assertEqual(result["hold"], "")
        self.assertEqual(self.notes(), {})
        self.assertTrue(kc.failed(result))
        self.assertFalse(self.ledger()["targets"]["wiki:atom/orphan.md"]["missing"])
        lines = kc.warning_lines(self.ws)
        self.assertEqual(len(lines), 2)
        self.assertTrue(any(re.fullmatch(r"- `kc-[0-9a-f]{20}` 読み取り不能（1 件）", line) for line in lines))
        self.assertNotIn("orphan", "".join(lines))
        # 直ると警告は解消扱いになり、Today から消える。版も区分も同じなので提案は共有へ戻る
        self.pending_page()
        result = self.run_curate()
        self.assertFalse(kc.failed(result))
        self.assertEqual(result["restored"], 1)
        self.assertEqual(self.notes(), {name: original})
        self.assertEqual(kc.warning_lines(self.ws), [])

    def test_broken_ledger_is_kept_and_reported(self):
        path = kc.layout.at(self.ws, kc.LEDGER)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{broken", encoding="utf-8")
        self.pending_page()
        result = self.run_curate()
        self.assertEqual(result["state"], "error")
        self.assertTrue(kc.failed(result))
        self.assertEqual(path.read_text(encoding="utf-8"), "{broken")       # 作り直さない（却下の記録を失わない）
        self.assertEqual(self.notes(), {})
        self.assertEqual(kc.warning_lines(self.ws), [f"- `{kc.LEDGER_WARNING}` 台帳破損（1 件）"])
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(kc.main(["--dir", str(self.ws), "run"]), kc.EXIT_ERROR)

    # ------------------------------------------------------------ 非共有

    def test_private_pages_go_only_to_private_notes(self):
        self.page("ok-page")
        self.page("secret-plan", LONG, visibility="private")
        self.page("odd-label", LONG, visibility="team-only")      # 不明な区分は非共有
        self.page("public-twin", LONG + "ふたご", aliases=["secret-plan"])
        result = self.run_curate()
        shared = "".join(self.notes().values())
        for word in ("secret-plan", "odd-label", "team-only"):
            self.assertNotIn(word, shared)
        private = "".join(self.notes("private").values())
        self.assertIn("secret-plan", private)
        self.assertIn("visibility: private", private)
        self.assertIn("model_input: blocked", private)
        # 共有と非共有にまたがる重複は、最も厳しい区分（非共有）の提案になる
        self.assertIn("duplicate_title", self.kinds("private"))
        self.assertNotIn("duplicate_title", self.kinds())
        self.assertGreater(result["proposals"]["private"], 0)
        self.assertIn("/private/", (self.wiki / ".gitignore").read_text(encoding="utf-8"))
        self.assertTrue((self.wiki / "private/.gitignore").is_file())
        # ログ（describe）には名前を出さない
        self.assertNotIn("secret", kc.describe(result))

    def test_leak_is_not_written_and_hold_is_recorded(self):
        # 共有ページの壊れたリンクの文字が、非共有の記憶の ID と同じ（共有側に非共有の ID が出る）
        self.page("ok-page")
        self.page("linker", LONG + " [[mem-20261201-001]]")
        self.index(["ok-page", "linker"])
        self.memory("mem-20261201-001", "非共有の題")
        result = self.run_curate()
        self.assertEqual(result["hold"], "leak")
        self.assertIn("leak", result["warnings"])
        self.assertTrue(kc.failed(result))
        self.assertNotIn("mem-20261201-001", "".join(self.notes().values()))
        ledger = self.ledger()
        self.assertEqual((ledger["mode"], ledger["hold"]["reason"]), ("tiered", "leak"))
        self.assertNotIn("wiki:atom/linker.md", ledger["targets"])     # 書けなかった対象は進めない
        self.assertRegex(kc.warning_lines(self.ws)[0], r"非共有の漏れを検出")

    def test_private_notes_are_skipped_when_git_exclusion_cannot_be_verified(self):
        self.page("ok-page")
        self.page("secret-plan", LONG, visibility="private")
        with unittest.mock.patch.object(kc, "prepare_private", return_value=False):
            result = self.run_curate()
        self.assertIn("private", result["warnings"])
        self.assertEqual(self.notes("private"), {})
        self.assertNotIn("wiki:atom/secret-plan.md", self.ledger()["targets"])

    # ------------------------------------------------------------ 記憶の昇華

    def test_sublimation_is_proposed_without_touching_memory(self):
        self.page("ok-page")
        keep = self.memory("mem-20261001-001", "Kubernetes の名前空間")
        raw = keep.read_bytes()
        self.memory("mem-20261001-002", "低い記憶", importance="low", memory_type="episodic", access_count=0,
                    user_rating=0)
        self.memory("mem-20261001-003", "ok-page")                   # Wiki に同じ主題がある
        result = self.run_curate()
        self.assertEqual(result["memories"], 2)
        self.assertEqual(keep.read_bytes(), raw)                     # 元の記憶は残す（書き換えない）
        notes = self.notes("private")
        self.assertEqual(self.kinds("private"), ["sublimate_merge"])
        new = (self.wiki / "private/atom/Kubernetes-の名前空間.md").read_text()
        self.assertIn('"ltm:mem-20261001-001@', new)
        self.assertIn("切り出せる一般的な知識", new)
        self.assertIn("mem-20261001-003", next(iter(notes.values())))
        self.assertFalse((self.wiki / "private/atom/ok-page.md").exists())
        self.assertNotIn("Kubernetes", "".join(self.notes().values()))   # 記憶は非共有
        self.assertNotIn("mem-2026", kc.describe(result))
        # 同じ版は出し直さない。既に出典になっている記憶は候補にしない。
        self.assertEqual(self.run_curate()["memories"], 0)
        version = kc.scan_memories(self.wiki, [])["ltm:mem-20261001-001"]["version"][:16]
        self.page("k8s", LONG, sources=[f"ltm:mem-20261001-001@{version}"])
        self.assertNotIn("ltm:mem-20261001-001", kc.memory_candidates(
            kc.scan_memories(self.wiki, []), kc.scan_pages(self.wiki, []), NOW.date()))

    def test_memory_budget_and_learning_is_only_an_order_aid(self):
        for n in range(4):
            self.memory(f"mem-2026100{n}-001", f"記憶{n}", access_count=n)
        result = self.run_curate(max_memories=2)
        self.assertEqual((result["memories"], result["remaining"]["memories"]), (2, 2))
        self.assertEqual(kc.learned_bonus({"proposals": {}}), {})
        order = kc.allocate(["a", "b", "c"], {"a": 3, "b": 2, "c": 1}, {"a": 3, "b": 2, "c": 1}, {"a": -1.0}, 1, False)
        self.assertEqual(order, ["b"])

    def test_invalid_memory_is_warned_and_not_marked_missing(self):
        self.memory("mem-20261001-001", "記憶")
        self.run_curate()
        path = self.wiki / "memory/記憶.md"
        path.write_text(path.read_text(encoding="utf-8").replace("id: mem-20261001-001", "id: 壊れた"), encoding="utf-8")
        result = self.run_curate()
        self.assertEqual(result["warnings"], {"invalid": 1})
        self.assertFalse(self.ledger()["targets"]["ltm:mem-20261001-001"]["missing"])

    def test_one_phase_failure_does_not_stop_the_other(self):
        self.page("ok-page")
        self.pending_page()
        self.memory("mem-20261001-001", "記憶")
        with unittest.mock.patch.object(kc, "curate_wiki", side_effect=OSError("boom")):
            result = self.run_curate()
        self.assertEqual(result["failed"], ["wiki"])
        self.assertEqual(result["memories"], 1)
        self.assertTrue(kc.failed(result))

    def test_disabled_does_not_project_old_warnings(self):
        self.page("broken").write_bytes(b"\xff")
        self.run_curate()
        self.assertTrue(kc.warning_lines(self.ws))
        self.configure(enabled=False)
        self.assertEqual(kc.warning_lines(self.ws), [])
        self.assertEqual(self.run_curate()["state"], "disabled")

    def test_uncertain_visibility_and_incomplete_scan(self):
        self.page("secret-name", visibility="")
        self.page("another-secret", visibility="private")
        self.pending_page()
        bad = self.memory("mem-001", "記憶")
        bad.write_bytes(b"\xff")
        result = self.run_curate()
        self.assertEqual(result["warnings"], {"unreadable": 1})
        self.assertFalse(self.notes())
        self.assertIn("secret-name", "".join(self.notes("private").values()))
        bad.unlink()
        self.run_curate()
        self.assertEqual(self.kinds(), ["kind_mismatch"])

    def test_rejected_note_is_audited_and_hold_persists(self):
        self.pending_page()
        self.run_curate()
        path = next((self.wiki / "curate").glob("kind_mismatch-*.md"))
        path.write_text(path.read_text().replace("curate_reject: false", "curate_reject: true") + "mem-001")
        self.memory("mem-001", "非共有の記憶")
        edited = path.read_bytes()
        self.assertEqual(self.run_curate()["hold"], "leak")
        self.assertFalse(path.exists())
        self.assertIn(edited, [p.read_bytes() for p in (self.wiki / "private/curate").glob("*.md")])
        self.configure(auto_adopt=True, mode="adopt")
        self.run_curate()
        self.assertEqual(self.ledger()["hold"]["mode"], "shadow")

    def test_leak_quarantine_when_private_curate_is_blocked(self):
        self.pending_page()
        self.run_curate()
        path = next((self.wiki / "curate").glob("kind_mismatch-*.md"))
        edited = path.read_bytes() + "手編集 mem-001".encode()
        path.write_bytes(edited)
        self.memory("mem-001", "非共有の記憶")
        private = self.wiki / "private"
        private.mkdir(exist_ok=True)
        shutil.rmtree(private / "curate", ignore_errors=True)
        (private / "curate").write_text("使用中")
        self.assertEqual(self.run_curate()["hold"], "leak")
        self.assertFalse(path.exists())
        self.assertEqual(next(private.glob("leak-*.md")).read_bytes(), edited)

    def test_corrupt_note_path_cannot_redirect_cleanup(self):
        self.pending_page()
        self.run_curate()
        ledger = self.ledger()
        next(iter(ledger["proposals"].values()))["note"] = "curate/foreign.md"
        kc.save_ledger(self.ws, ledger)
        (self.wiki / "curate/foreign.md").write_text("手書き")
        self.assertEqual(self.run_curate()["warnings"], {"ledger": 1, "withdraw": 1})
        self.assertEqual(self.notes(), {"foreign.md": "手書き"})

    def test_cleanup_does_not_follow_redirected_folder(self):
        self.pending_page()
        self.run_curate()
        folder = self.wiki / "curate"
        other = self.vault / "other"
        folder.rename(other)
        try:
            folder.symlink_to(other, target_is_directory=True)
        except OSError:
            self.skipTest("symlink unavailable")
        self.index(["orphan"])
        result = kc.run(self.ws, now=NOW + dt.timedelta(days=40))
        self.assertIn("note", result["warnings"])
        self.assertTrue(list(other.glob("*.md")))

    def test_new_partner_and_completed_memory(self):
        self.memory("mem-001", "記憶の題")
        self.run_curate()
        self.assertTrue((self.wiki / "private/atom/記憶の題.md").exists())
        (self.wiki / "private/atom/記憶の題.md").unlink()
        self.page("ok-page", visibility="private", title="記憶の題")
        self.run_curate()
        self.assertEqual(self.kinds("private"), ["sublimate_merge"])
        self.page("ok-page", visibility="private", title="記憶の題", sources=["ltm:mem-001"])
        self.run_curate()
        self.assertEqual(self.notes("private"), {})

    def test_bad_index_does_not_resolve_orphan(self):
        self.configure(recheck_days=1)
        self.page("orphan", visibility="private")
        self.run_curate()
        (self.wiki / "index.md").write_bytes(b"\xff")
        result = kc.run(self.ws, now=NOW + dt.timedelta(days=2))
        self.assertTrue(kc.failed(result))
        self.assertEqual(self.kinds("private"), ["orphan"])

    def test_visibility_key_case_and_duplicates(self):
        self.page("hidden", Visibility="private")
        self.run_curate()
        self.assertFalse(self.notes())
        self.assertIn("orphan", self.kinds("private"))
        self.assertIsNone(kc.parse_front("---\nvisibility: public\n'VISIBILITY': private\n---\n"))

    def test_short_and_shared_names_are_private_tokens(self):
        self.page("xy", title="共通の長い題", aliases=["甲"], visibility="private")
        self.page("common", title="共通の長い題")
        tokens = kc.private_tokens(kc.scan_pages(self.wiki, []), {})
        for name in ("XY", "甲", "共通の長い題"):
            self.assertTrue(kc.leaks(f"[[{name}]]", tokens))

    def test_incomplete_scans_defer_new_memory_and_preserve_warning(self):
        self.memory("mem-001", "記憶")
        bad = self.page("bad")
        bad.write_bytes(b"\xff")
        self.assertEqual(self.run_curate()["memories"], 0)
        warning = kc.warning_lines(self.ws)[0]
        bad.unlink()
        with unittest.mock.patch.object(kc, "scan_pages", side_effect=OSError):
            self.assertEqual(self.run_curate()["memories"], 0)
        self.assertIn(warning, kc.warning_lines(self.ws))
        bad = self.memory("mem-002", "破損")
        bad.write_bytes(b"\xff")
        self.assertEqual(self.run_curate()["memories"], 0)
        self.assertFalse(self.notes("private"))
        self.assertNotIn("ltm:mem-001", self.ledger()["targets"])
        bad.unlink()
        self.assertEqual(self.run_curate()["memories"], 1)

    def test_today_warns_on_broken_config(self):
        import today_view
        (self.ws / kc.CONFIG).write_text("{broken")
        service = unittest.mock.MagicMock(hub=self.ws, cfg={})
        service._review_rows.return_value = ([], [], [], [], {})
        service._offer_limit.return_value = 0
        text = today_view.render(service)
        self.assertIn("## ナレッジ整理の警告", text)
        self.assertIn("設定を読めません", text)

    def interrupted_proposal(self):
        source = self.pending_page()
        with unittest.mock.patch.object(kc, "save_ledger", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.run_curate()
        self.assertFalse(self.ledger()["proposals"])
        (name,) = self.notes()
        return source, self.wiki / "curate" / name

    def test_interrupted_proposal_moved_to_private(self):
        source, note = self.interrupted_proposal()
        edited = note.read_text() + "手編集"
        note.write_text(edited)
        (self.wiki / "private/atom").mkdir(parents=True)
        source.replace(self.wiki / "private/atom" / source.name)
        result = self.run_curate()
        self.assertFalse(self.notes())
        self.assertIn(edited, self.notes("private").values())
        self.assertEqual(result["warnings"]["withdraw"], 1)
        self.assertEqual(result["hold"], "leak")
        self.assertEqual(self.ledger()["hold"]["reason"], "leak")

    def test_interrupted_proposal_same_version(self):
        _, note = self.interrupted_proposal()
        original = note.read_bytes()
        result = kc.run(self.ws, now=NOW + dt.timedelta(hours=1))
        self.assertFalse(result["hold"])
        self.assertEqual(note.read_bytes(), original)
        self.assertIn(kc.note_owner(note.read_text()), self.ledger()["proposals"])

    def test_interrupted_proposal_changed_version(self):
        source, note = self.interrupted_proposal()
        original = note.read_text()
        source.write_text(source.read_text() + "変更")
        self.assertEqual(self.run_curate()["hold"], "withdraw")
        self.assertFalse(note.exists())
        self.assertIn(original, self.notes("private").values())

    def test_interrupted_proposal_invalid_pin_uses_hub_quarantine(self):
        _, note = self.interrupted_proposal()
        edited = note.read_text().replace('    version: "', '    version: "invalid')
        note.write_text(edited)
        private = self.wiki / "private"
        private.mkdir(exist_ok=True)
        shutil.rmtree(private / "curate", ignore_errors=True)
        (private / "curate").write_text("使用中")
        self.assertEqual(self.run_curate()["hold"], "withdraw")
        self.assertFalse(note.exists())
        (saved,) = (self.ws / ".goalie/curate-quarantine").glob("*.md")
        self.assertEqual(saved.read_text(), edited)

    def test_corrupt_ledger_quarantines_generated_notes(self):
        self.pending_page()
        self.run_curate()
        (original,) = self.notes().values()
        (self.wiki / "curate/manual.md").write_text("手書き")
        ledger = kc.layout.at(self.ws, kc.LEDGER)
        ledger.write_text("{broken")
        result = self.run_curate()
        self.assertEqual(ledger.read_text(), "{broken")
        self.assertEqual(self.notes(), {"manual.md": "手書き"})
        self.assertIn(original, self.notes("private").values())
        self.assertEqual(result["warnings"], {"ledger": 1, "withdraw": 1})
        self.assertEqual(result["hold"], "withdraw")

    def test_recover_note_after_ledger_loss(self):
        self.pending_page()
        self.run_curate()
        original = self.ledger()["proposals"]
        path = next((self.wiki / "curate").glob("kind_mismatch-*.md"))
        ledger = kc.layout.at(self.ws, kc.LEDGER)
        ledger.unlink()
        kc.run(self.ws, now=NOW + dt.timedelta(hours=1))
        self.assertEqual(self.ledger()["proposals"], original)
        ledger.unlink()
        path.write_text(path.read_text() + "編集")
        self.assertIn("note", self.run_curate()["warnings"])
        self.assertFalse(self.ledger()["proposals"])
        self.assertTrue(path.read_text().endswith("編集"))

    def test_rejection_expires_after_target_disappears(self):
        self.pending_page()
        self.run_curate()
        ledger = self.ledger()
        row = next(iter(ledger["proposals"].values()))
        row["state"] = "rejected"
        ledger["targets"].clear()
        kc.prune(ledger, NOW.isoformat())
        self.assertEqual(row["superseded_at"], NOW.isoformat())
        kc.prune(ledger, (NOW + dt.timedelta(days=kc.KEEP_DAYS + 1)).isoformat())
        self.assertFalse(ledger["proposals"])

    def test_public_proposal_cannot_target_private_version(self):
        self.pending_page()
        self.run_curate()
        ledger = self.ledger()
        ledger["targets"]["wiki:atom/orphan.md"]["visibility"] = "private"
        kc.save_ledger(self.ws, ledger)
        with self.assertRaises(ValueError):
            self.ledger()

    # ------------------------------------------------------------ 共有境界の回帰

    def test_undeclared_visibility_is_private(self):
        self.page("ok-page")
        self.page("undeclared", visibility=None)
        self.run_curate()
        self.assertEqual(self.notes(), {})
        self.assertIn("orphan", self.kinds("private"))
        self.assertEqual(self.ledger()["targets"]["wiki:atom/undeclared.md"]["visibility"], "private")
        self.assertEqual(kc._visibility({}), "private")
        self.assertEqual(kc._visibility({"visibility": "public"}), "public")

    def test_public_page_inherits_strictest_source_visibility(self):
        (self.wiki / "private/sources").mkdir(parents=True)
        (self.wiki / "private/sources/memo.md").write_text("秘密の原文", encoding="utf-8")
        (self.wiki / "sources").mkdir()
        (self.wiki / "sources/raw.md").write_text("---\ntitle: raw\n---\n原文", encoding="utf-8")
        (self.wiki / "sources/raw.pdf").write_bytes(b"%PDF")
        (self.wiki / "sources/closed.md").write_text("---\nvisibility: private\n---\n原文", encoding="utf-8")
        self.page("ok-page")
        self.page("cites-raw", kind="topic", sources=["sources/raw.md", "sources/raw.pdf"])
        self.page("cites-private", sources=["sources/raw.md", "private/sources/memo.md"])
        self.page("cites-closed", sources=["sources/closed.md"])
        self.page("cites-unknown", sources=["どこかの資料"])
        self.page("cites-memory", sources=["ltm:mem-001"])
        self.page("cites-other-scheme", sources=["file:///c/secret.md"])
        # 再帰: 共有の宣言のページを 2 段たどって非共有の出典に届く（循環しても収束する）
        self.page("chain-a", sources=["atom/chain-b.md"])
        self.page("chain-b", sources=["chain-c", "chain-a"])
        self.page("chain-c", sources=["private/sources/memo.md"])
        self.run_curate()
        shared = "".join(self.notes().values())
        private_names = ("cites-private", "cites-closed", "cites-unknown", "cites-memory", "cites-other-scheme",
                         "chain-a", "chain-b", "chain-c")
        for name in private_names:
            self.assertNotIn(name, shared)
        self.assertIn("cites-raw", shared)
        targets = self.ledger()["targets"]
        self.assertEqual(targets["wiki:atom/cites-raw.md"]["visibility"], "public")
        for name in private_names:
            self.assertEqual(targets[f"wiki:atom/{name}.md"]["visibility"], "private", name)
        # 版が同じでも、出典の区分が変われば見直して共有の提案を退避する
        (self.wiki / "sources/raw.md").write_text("---\nvisibility: private\n---\n原文", encoding="utf-8")
        result = self.run_curate()
        self.assertNotIn("cites-raw", "".join(self.notes().values()))
        self.assertEqual(result["withdrawn"], 1)
        self.assertEqual(self.ledger()["targets"]["wiki:atom/cites-raw.md"]["visibility"], "private")

    def test_unverified_source_graph_is_private(self):
        (self.wiki / "sources").mkdir()
        (self.wiki / "private/sources").mkdir(parents=True)
        (self.wiki / "private/sources/secret.md").write_text("秘密", encoding="utf-8")
        for name, source in (("alias", "private/sources/secret.md"), ("loop", "atom/mixed.md"),
                             ("remote", "https://example.invalid/a"), ("verified", "atom/ok-page.md")):
            (self.wiki / f"sources/{name}.md").write_text(
                f"---\nvisibility: public\nsources: [{source}]\n---\n", encoding="utf-8")
        self.page("ok-page")
        self.page("safe", kind="topic", sources=["sources/verified.md"])
        for name, source in (("cycle-a", "cycle-b"), ("cycle-b", "cycle-a"), ("parent", "cycle-a"),
                             ("mixed", "sources/loop.md"), ("indirect", "sources/alias.md"),
                             ("external", "sources/remote.md"), ("direct", "https://example.invalid/a")):
            self.page(name, sources=[source])
        self.run_curate()
        targets = self.ledger()["targets"]
        self.assertEqual({k for k, v in targets.items() if v["visibility"] == "public"},
                         {"wiki:atom/ok-page.md", "wiki:atom/safe.md"})
        self.assertEqual(len(self.notes()), 1)
        self.assertIn("safe", next(iter(self.notes().values())))

    def test_git_ignored_source_is_private(self):
        import shutil
        import subprocess
        if not shutil.which("git"):
            self.skipTest("git unavailable")
        subprocess.run(["git", "init", "-q", str(self.wiki)], check=True)
        (self.wiki / "sources/secret").mkdir(parents=True)
        (self.wiki / "sources/secret/a.pdf").write_bytes(b"%PDF")
        (self.wiki / "sources/open.pdf").write_bytes(b"%PDF")
        (self.wiki / ".gitignore").write_text("/sources/secret/\n", encoding="utf-8")
        self.page("ok-page")
        self.page("cites-ignored", sources=["sources/secret/a.pdf"])
        self.page("cites-open", kind="topic", sources=["sources/open.pdf"])
        self.run_curate()
        shared = "".join(self.notes().values())
        self.assertNotIn("cites-ignored", shared)
        self.assertIn("cites-open", shared)

    def test_public_proposal_is_withdrawn_when_target_moves_to_private(self):
        self.page("ok-page")
        path = self.pending_page()
        self.run_curate()
        (name, _), = self.notes().items()
        (self.wiki / "private/atom").mkdir(parents=True)
        path.replace(self.wiki / "private/atom/orphan.md")
        result = self.run_curate()
        self.assertEqual(self.notes(), {})
        moved = self.notes("private")[name]
        for part in ("visibility: private", "model_input: blocked", '"goalie/private"'):
            self.assertIn(part, moved)
        self.assertEqual((result["withdrawn"], result["hold"], result["missing"]), (1, "withdraw", 1))
        self.assertIn("withdraw", result["warnings"])
        ledger = self.ledger()                      # 読み直せる（区分の食い違いで台帳を壊さない）
        self.assertTrue(ledger["targets"]["wiki:atom/orphan.md"]["missing"])
        row = next(r for r in ledger["proposals"].values() if r.get("withdrawn"))
        self.assertEqual((row["visibility"], row["withdrawn"]["reason"]), ("private", "private"))
        self.assertEqual((ledger["hold"]["reason"], ledger["hold"]["mode"]), ("withdraw", "shadow"))
        # 古い共有版が復活しても非共有版が残っている。
        path.write_bytes((self.wiki / "private/atom/orphan.md").read_bytes())
        self.assertEqual(self.run_curate()["restored"], 0)
        self.assertEqual(self.ledger()["targets"]["wiki:atom/orphan.md"]["visibility"], "private")
        self.assertEqual(self.notes(), {})

    def test_public_proposal_is_withdrawn_when_target_becomes_private_in_place(self):
        self.page("ok-page")
        self.pending_page()
        self.run_curate()
        (name, text), = self.notes().items()
        (self.wiki / "curate" / name).write_text(text + "\n人のメモ\n", encoding="utf-8")   # 手書きも共有に残さない
        self.page("orphan", visibility="private")
        result = self.run_curate()
        self.assertEqual(self.notes(), {})
        self.assertTrue(self.notes("private")[name].endswith("人のメモ\n"))
        self.assertEqual((result["hold"], self.ledger()["hold"]["mode"]), ("withdraw", "shadow"))
        self.assertEqual(self.ledger()["targets"]["wiki:atom/orphan.md"]["visibility"], "private")

    def test_hub_quarantine_preserves_edits(self):
        subprocess.run(["git", "init", "-q", str(self.ws)], check=True)
        self.page("ok-page")
        self.pending_page()
        self.run_curate()
        (name, text), = self.notes().items()
        (self.wiki / "curate" / name).write_text(text + "人のメモ", encoding="utf-8")
        self.page("orphan", visibility="private")
        blocker = self.wiki / "private"
        shutil.rmtree(blocker)
        blocker.write_text("使用中", encoding="utf-8")
        replace = Path.replace

        def separate_filesystems(path, dest):
            if path == self.wiki / "curate" / name:
                raise OSError(errno.EXDEV, "cross-device")
            return replace(path, dest)

        with unittest.mock.patch.object(Path, "replace", separate_filesystems):
            result = self.run_curate()
        self.assertIn("private", result["warnings"])
        self.assertEqual(self.notes(), {})
        self.assertEqual(blocker.read_text(encoding="utf-8"), "使用中")
        self.assertEqual(self.ledger()["hold"]["mode"], "shadow")

        saved, = (self.ws / ".goalie/curate-quarantine").glob("*.md")
        self.assertEqual(saved.read_text(encoding="utf-8"), text + "人のメモ")
        kc.intake.verify_private_git_path(saved)

    def test_failed_withdrawal_preserves_edits_and_retries(self):
        self.page("ok-page")
        self.pending_page()
        self.run_curate()
        (name, text), = self.notes().items()
        original = (text + "手書き").encode()
        shared = self.wiki / "curate" / name
        shared.write_bytes(original)
        self.page("orphan", visibility="private")
        shutil.rmtree(self.wiki / "private")
        (self.wiki / "private").write_text("使用中", encoding="utf-8")
        with unittest.mock.patch.object(kc.intake, "verify_private_git_path", side_effect=ValueError):
            result = self.run_curate()
        self.assertEqual(shared.read_bytes(), original)
        self.assertIn("共有停止", kc.describe(result))
        self.assertIn("withdraw_failed", result["warnings"])
        self.assertEqual(self.ledger()["hold"]["reason"], "withdraw_failed")
        self.assertEqual(self.run_curate()["withdrawn"], 1)
        self.assertFalse(shared.exists())
        saved, = (self.ws / ".goalie/curate-quarantine").glob("*.md")
        self.assertEqual(saved.read_bytes(), original)

    def test_git_failure_is_unverified_and_reversible(self):
        self.page("ok-page")
        self.pending_page()
        self.run_curate()
        original = self.notes()
        with unittest.mock.patch.object(kc, "_git_ignored", side_effect=ValueError):
            self.run_curate()
        self.assertEqual(self.notes(), {})
        row, = self.ledger()["proposals"].values()
        self.assertEqual(row["withdrawn"]["reason"], "unverified")
        self.assertEqual(self.run_curate()["restored"], 1)
        self.assertEqual(self.notes(), original)
        self.ledger()

    def test_interrupted_restore_rechecks_public_copy(self):
        self.page("ok-page")
        path = self.pending_page()
        self.run_curate()
        (name, original), = self.notes().items()
        raw = path.read_bytes()
        path.unlink()
        self.run_curate()
        private = self.wiki / "private/curate" / name
        public = self.wiki / "curate" / name
        private.unlink()
        public.write_text(original, encoding="utf-8")
        self.run_curate()
        self.assertFalse(public.exists())
        self.assertTrue(private.exists())
        path.write_bytes(raw)
        private.unlink()
        public.write_text(original, encoding="utf-8")
        result = self.run_curate()
        self.assertEqual((result["restored"], result["withdrawn"]), (1, 0))
        self.assertEqual(self.notes(), {name: original})
        row, = self.ledger()["proposals"].values()
        self.assertEqual(row["visibility"], "public")

    def test_temporarily_missing_target_is_restored_only_with_same_version(self):
        self.page("ok-page")
        path = self.pending_page()
        self.run_curate()
        (name, original), = self.notes().items()
        raw = path.read_bytes()
        path.unlink()
        self.run_curate()
        self.assertEqual(self.notes(), {})
        path.write_bytes(raw)
        result = self.run_curate()
        self.assertEqual(result["restored"], 1)
        self.assertEqual(self.notes(), {name: original})
        row, = self.ledger()["proposals"].values()
        self.assertEqual(row["visibility"], "public")
        self.assertNotIn("withdrawn", row)
        # 版が変わって戻ったら旧提案は共有へ戻さない（新しい版の提案を出し直す）
        path.unlink()
        self.run_curate()
        self.pending_page(LONG + "追記")
        self.run_curate()
        self.assertNotIn(name, self.notes())
        self.assertNotIn(name, self.notes("private"))       # 手を入れていない旧提案は片付く
        self.assertEqual(self.kinds(), ["kind_mismatch"])

    def test_old_version_source_does_not_hide_new_memory_version(self):
        path = self.memory("mem-001", "記憶の題")
        old = kc.scan_memories(self.wiki, [])["ltm:mem-001"]["version"][:16]
        self.page("ok-page", visibility="private", title="別の題", sources=[f"ltm:mem-001@{old}"])
        self.run_curate()
        self.assertEqual(self.kinds("private"), [])
        path.write_text(path.read_text(encoding="utf-8") + "\n新しい学びを足しました。\n", encoding="utf-8")
        self.run_curate()
        self.assertTrue((self.wiki / "private/atom/記憶の題.md").exists())
        memory = kc.scan_memories(self.wiki, [])["ltm:mem-001"]
        self.assertFalse(kc.is_sublimated(memory, {"mem-001": {old}}))
        self.assertTrue(kc.is_sublimated(memory, {"mem-001": {memory["version"][:16]}}))
        self.assertTrue(kc.is_sublimated(memory, {"mem-001": {""}}))      # 版の無い出典はどの版も昇華済み

    def check_summary(self, action, private=False):
        path = self.wiki / kc.SUMMARY_PATHS["private" if private else "public"]
        text = path.read_text()
        self.assertIn("- [ ] " + action, text)
        path.write_text(text.replace("- [ ] " + action, "- [x] " + action))

    def test_auto_undo_and_ledger_rollback(self):
        self.page("new-topic", tags=["new-tag"])
        memory = self.memory("mem-auto", "新規記憶")
        before = self.wiki_snapshot()
        with unittest.mock.patch.object(kc, "save_ledger", side_effect=OSError):
            with self.assertRaises(OSError):
                self.run_curate()
        self.assertEqual(before, self.wiki_snapshot())
        self.run_curate()
        entries = self.ledger()["applied"]
        self.assertEqual({e["kind"] for e in entries.values()}, {"orphan", "unregistered_tag", "sublimate_new"})
        self.assertIn("- [[new-topic]]", (self.wiki / "index.md").read_text())
        self.assertIn("## タグ分類\n- `new-tag`", (self.wiki / "SCHEMA.md").read_text())
        self.assertEqual(memory.read_bytes(), before[memory])
        for key, entry in entries.items():
            self.assertEqual(entry["tier"], "auto")
            self.assertEqual(kc.main(["--dir", str(self.ws), "undo", key]), 0)
        self.assertEqual(before, self.wiki_snapshot())

    def test_bulk_learning_and_undo(self):
        self.configure(auto=True, auto_apply=True, adoption="auto")
        paths = [self.page(f"bulk-{i}", kind="topic") for i in range(5)]
        self.index([p.stem for p in paths])
        self.run_curate()
        self.assertFalse(self.ledger()["applied"])
        self.check_summary("全部承認する")
        self.run_curate()
        self.assertTrue(all("kind: atom" in p.read_text() for p in paths))
        self.assertEqual(len(self.ledger()["decisions"]["kind_mismatch"]), 5)
        sixth = self.page("sixth", kind="topic")
        self.run_curate()
        self.assertIn("kind: atom", sixth.read_text())
        key = next(k for k, e in self.ledger()["applied"].items()
                   if e["kind"] == "kind_mismatch" and e["tier"] == "auto")
        self.check_summary("取り消す: " + key)
        self.run_curate()
        self.assertIn('kind: "topic"', sixth.read_text())
        seventh = self.page("seventh", kind="topic")
        self.run_curate()
        self.assertIn('kind: "topic"', seventh.read_text())
        self.assertEqual(self.ledger()["counts"]["bulk"], 1)

    def test_reject_pause_and_resume(self):
        for i in range(3):
            self.page(f"reject-{i}", kind="topic")
        self.run_curate()
        self.check_summary("全部却下する")
        self.page("another", kind="topic")
        result = self.run_curate()
        self.assertEqual(result["rejected"], 3)
        self.assertIn("kind_mismatch", result["paused"])
        self.assertNotIn("bulk", result["counts"])
        self.page("reject-0", LONG + "新版", kind="topic")
        self.assertEqual(self.run_curate()["counts"]["bulk"], 1)
        self.assertEqual(kc.run(self.ws, now=NOW + dt.timedelta(days=91))["counts"]["bulk"], 1)

    def test_individual_approval_never_graduates(self):
        for i in range(5):
            self.page(f"tiny-{i}", "短文")
        self.run_curate()
        self.check_summary("全部承認する")
        self.assertEqual(self.run_curate()["counts"]["individual"], 5)
        for name, text in self.notes().items():
            (self.wiki / "curate" / name).write_text(text.replace("curate_approve: false", "curate_approve: true"))
        self.run_curate()
        self.assertEqual(sum(r["state"] == "manual" for r in self.ledger()["proposals"].values()), 5)
        self.assertIn("承認済み・手作業待ち", (self.wiki / "curate/まとめ.md").read_text())
        self.page("tiny-last", "短文")
        self.assertEqual(self.run_curate()["counts"]["individual"], 1)

    def test_cap_expiry_and_legacy_ledger(self):
        names = [f"tiny-{i}" for i in range(32)]
        self.index(names)
        for name in names:
            self.page(name, "短文")
        self.assertEqual(self.run_curate(max_pages=40)["deferred"], 2)
        ledger = self.ledger()
        self.assertEqual(len(ledger["proposals"]), 30)
        for row in ledger["proposals"].values():
            del row["tier"]
        for name in ("decisions", "applied", "counts"):
            del ledger[name]
        kc.save_ledger(self.ws, ledger)
        self.assertEqual(kc.run(self.ws, now=NOW + dt.timedelta(days=14))["expired"], 30)
        self.assertEqual(len(self.notes()), 2)
        kc.run(self.ws, now=NOW + dt.timedelta(days=45), max_pages=40)
        self.assertTrue(all(r["state"] == "expired" for r in self.ledger()["proposals"].values()))
        self.assertFalse(self.notes())

    def test_private_merge_and_shared_boundary(self):
        import today_view
        (self.wiki / "private/atom").mkdir(parents=True)
        private = self.page("secret-name", folder="private/atom", kind="atom", tags=["secret-tag"])
        public = self.page("ok-page")
        self.memory("mem-hidden", "secret-name")
        self.memory("mem-other", "ok-page")
        before = public.read_bytes()
        self.run_curate()
        merges = [r for r in self.ledger()["proposals"].values() if r["kind"] == "sublimate_merge"]
        self.assertEqual(sorted(r["tier"] for r in merges), ["bulk", "individual"])
        self.check_summary("全部承認する", private=True)
        self.run_curate()
        self.assertIn("ltm:mem-hidden@", private.read_text())
        self.assertIn(LONG, private.read_text())
        self.assertEqual(before, public.read_bytes())
        service = unittest.mock.MagicMock(hub=self.ws, cfg={})
        service._review_rows.return_value = ([], [], [], [], {})
        service._offer_limit.return_value = 0
        shared = today_view.render(service)
        self.assertIn("まとめて承認待ち", shared)
        for name in ("index.md", "SCHEMA.md", "curate/まとめ.md"):
            if (self.wiki / name).exists():
                shared += (self.wiki / name).read_text()
        for word in ("secret-name", "secret-tag", "mem-hidden", "mem-other"):
            self.assertNotIn(word, shared)

    def test_stale_approval_and_edited_undo(self):
        path = self.pending_page()
        self.run_curate()
        self.check_summary("全部承認する")
        path.write_text(path.read_text() + "変更")
        self.run_curate()
        self.assertNotIn("kind: atom", path.read_text())
        self.check_summary("全部承認する")
        self.run_curate()
        key, = self.ledger()["applied"]
        path.write_text(path.read_text() + "手編集")
        self.check_summary("取り消す: " + key)
        self.run_curate()
        self.assertTrue(path.read_text().endswith("手編集"))
        self.assertIn("取り消せません", (self.wiki / "curate/まとめ.md").read_text())

    def test_duplicate_exact_only_and_undo(self):
        self.index(["left", "right", "loose"])
        self.page("left", LONG)
        path = self.page("right", LONG)
        loose = self.page("loose", "**" + LONG + "**")
        before = self.wiki_snapshot()
        self.run_curate()
        self.check_summary("全部承認する")
        self.run_curate()
        self.assertIn("merged_into:", path.read_text())
        self.assertIn("統合済み", path.read_text())
        self.assertIn(LONG, path.read_text())
        self.assertEqual(loose.read_bytes(), before[loose])
        key, = self.ledger()["applied"]
        self.assertEqual(kc.undo(self.ws, key), 0)
        self.assertEqual(before, self.wiki_snapshot())

    def test_undo_earlier_addition_preserves_later_additions(self):
        initial = (self.wiki / "index.md").read_bytes()
        for name in ("older", "newer"):
            self.page(name, tags=[name + "-tag"])
            self.run_curate()
        entries = self.ledger()["applied"]
        for name in ("older", "newer"):
            for key, entry in entries.items():
                if entry["targets"][0][0] == f"wiki:atom/{name}.md":
                    self.assertEqual(kc.undo(self.ws, key), 0)
            if name == "older":
                for file in ("index.md", "SCHEMA.md"):
                    text = (self.wiki / file).read_text()
                    self.assertIn("newer", text)
                    self.assertNotIn("older", text)
        self.assertEqual(initial, (self.wiki / "index.md").read_bytes())
        self.assertFalse((self.wiki / "SCHEMA.md").exists())

    def test_new_atom_collision_and_edited_file_undo(self):
        directory = self.wiki / "private/atom"
        directory.mkdir(parents=True)
        collision = directory / "新しい-ページ.md"
        collision.write_text("---\nkind: atom\ntitle: 既存\n---\n手書き")
        self.memory("mem-collision", "新しい ページ")
        self.memory("mem-create", "作成ページ")
        self.run_curate()
        self.assertTrue(collision.read_text().endswith("手書き"))
        self.assertIn("sublimate_new", self.kinds("private"))
        created = directory / "作成ページ.md"
        created.write_text(created.read_text() + "追記")
        key, = self.ledger()["applied"]
        self.check_summary("取り消す: " + key, private=True)
        self.run_curate()
        self.assertTrue(created.read_text().endswith("追記"))
        self.assertIn("取り消せません", (self.wiki / "private/curate/まとめ.md").read_text())

    def test_bulk_over_five_and_scope_isolation(self):
        names = [f"wrong-{i}" for i in range(7)]
        self.index(names)
        pages = [self.page(n, kind="topic") for n in names[:6]]
        (self.wiki / "private/atom").mkdir(parents=True)
        private = self.page("hidden-one", folder="private/atom", kind="topic")
        self.run_curate()
        self.check_summary("全部承認する")
        fresh = self.page(names[-1], kind="topic")
        self.run_curate()
        self.assertTrue(all("kind: atom" in p.read_text() for p in pages))
        self.assertIn('kind: "topic"', private.read_text())
        self.assertIn('kind: "topic"', fresh.read_text())
        self.assertNotIn("[x]", (self.wiki / "curate/まとめ.md").read_text())

    def test_bulk_multi_file_write_failure_is_rolled_back(self):
        names = ["copy-1", "copy-2", "copy-3"]
        self.index(names)
        for name in names:
            self.page(name, LONG)
        self.run_curate()
        self.check_summary("全部承認する")
        before = self.wiki_snapshot()
        original = kc.intake._atomic_write

        def fail_last(path, data):
            if path.name == "copy-3.md":
                raise OSError("disk full")
            original(path, data)

        with unittest.mock.patch.object(kc.intake, "_atomic_write", side_effect=fail_last):
            result = self.run_curate()
        self.assertIn("failed", result["warnings"])
        self.assertEqual(before, self.wiki_snapshot())
        self.assertFalse(self.ledger()["applied"])
        self.assertFalse(self.ledger()["decisions"])

    def test_recheck_after_scan_and_history_corruption(self):
        path = self.pending_page()
        self.run_curate()
        self.check_summary("全部承認する")
        original = kc.scan_pages
        calls = []

        def changed(wiki, problems):
            if calls:
                path.write_text(path.read_text() + "別の版")
            calls.append(True)
            return original(wiki, problems)

        with unittest.mock.patch.object(kc, "scan_pages", side_effect=changed):
            self.run_curate()
        self.assertTrue(path.read_text().endswith("別の版"))
        self.assertFalse(self.ledger()["applied"])
        ledger = self.ledger()
        ledger["decisions"] = {"kind_mismatch": ["approve"] * 5}
        kc.save_ledger(self.ws, ledger)
        self.assertEqual(self.run_curate()["state"], "error")
        self.assertIn('kind: "topic"', path.read_text())

    def test_frontmatter_reader(self):
        meta, body = kc.parse_front("---\ntitle: \"題\"\ntags: [a, 'b']\naliases:\n  - x\nltm:\n  importance: high  # 注\n---\n本文")
        self.assertEqual(meta, {"title": "題", "tags": ["a", "b"], "aliases": ["x"], "ltm": {"importance": "high"}})
        self.assertEqual(body, "本文")
        self.assertIsNone(kc.parse_front("---\ntitle: x\n本文"))


if __name__ == "__main__":
    unittest.main()
