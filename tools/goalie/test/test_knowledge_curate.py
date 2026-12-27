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
        # 仕組みの検証は 1 回で多くを見る前提にする（既定の 2 ページ・1 件は test_default_limits_are_small で確かめる）。
        # 1 日の上限（既定 20 ページ・10 件）は test_daily_* で確かめるので、ここでは十分大きくする。
        self.configure(max_pages=20, max_memories=10, max_pages_per_day=5000, max_memories_per_day=2000)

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
        audit, = stages.slow_stages(self.ws, {"knowledge_curate": {"enabled": False}})
        self.assertEqual(audit[0], "knowledge_curate_audit")

    def test_enabled_by_default(self):
        self.assertTrue(kc.settings(self.ws)["enabled"])
        for config in ({}, {"knowledge_curate": {}}, {"knowledge_curate": {"enabled": "false"}},
                       {"knowledge_curate": {"enabled": 0}}, {"knowledge_curate": {"enabled": True}}):
            with self.subTest(config=config):
                (self.ws / kc.CONFIG).write_text(json.dumps(config), encoding="utf-8")
                self.assertTrue(kc.settings(self.ws)["enabled"])
                self.assertEqual([s[0] for s in stages.slow_stages(self.ws, config)], ["knowledge_curate", "knowledge_curate_audit"])

    def test_stage_runs_every_15_minutes(self):
        # 台帳が無い（未処理の件数が不明 = 導入期）うちは 15 分ごと。
        (key, name, commands, rule), audit = stages.slow_stages(self.ws, {})
        self.assertEqual((key, name, rule["every_min"]), ("knowledge_curate", "knowledge_curate", 15))
        self.assertIn("導入期", rule["reason"])
        self.assertEqual(commands, [["goalie", "knowledge", "curate", "--dir", str(self.ws)]])
        self.assertEqual(audit[2], [["goalie", "knowledge", "audit", "--dir", str(self.ws)]])
        self.assertNotIn("knowledge_curate", stages.ALLOWED)
        # 番は schedule.knowledge_curate で変えられる。振り分けの段には混ぜない。
        # 振り分けの段は一覧（obsidian.json の feed.events）を使うときだけ作られる。
        (self.ws / ".goalie/obsidian.json").write_text(
            json.dumps({"vault": str(self.vault), "feed": {"events": True}}), encoding="utf-8")
        config = {"knowledge_curate": {"enabled": True}, "feed_triage": {},
                  "schedule": {"knowledge_curate": {"at": "05:00", "grace_hours": 2}}}
        specs = {key: (commands, rule) for key, _, commands, rule in stages.slow_stages(self.ws, config)}
        self.assertEqual(specs["knowledge_curate"][1], {"at": "05:00", "grace_hours": 2})
        self.assertEqual(specs["knowledge_curate_audit"][1]["every_min"], 15)
        self.assertNotIn("knowledge_curate", [argv[0] for argv in specs["feed_triage"][0]])

    def test_default_rule_fits_decide(self):
        (_, _, _, rule), audit = stages.slow_stages(self.ws, {})
        self.assertTrue(stages.decide(rule, {}, NOW, stages.DEFAULT_LIMITS)[0])
        row = {"ended_at": NOW.isoformat()}
        self.assertFalse(stages.decide(rule, row, NOW + dt.timedelta(minutes=14), stages.DEFAULT_LIMITS)[0])
        self.assertTrue(stages.decide(rule, row, NOW + dt.timedelta(minutes=15), stages.DEFAULT_LIMITS)[0])

    # ------------------------------------------------------------ 未処理の件数による番の間隔

    @staticmethod
    def backlog(pages, memories=0, zero_since=""):
        return {"pages": pages, "memories": memories, "at": NOW.isoformat(), "zero_since": zero_since}

    def save_backlog(self, backlog):
        kc.save_ledger(self.ws, {"version": kc.VERSION, "targets": {}, "proposals": {}, "warnings": {},
                                 "backlog": backlog})

    def test_audit_withdraws_between_daily_visits(self):
        self.pending_page()
        self.run_curate()
        self.assertEqual(self.kinds(), ["kind_mismatch"])
        ledger = self.ledger()
        ledger["backlog"]["zero_since"] = (NOW - dt.timedelta(days=4)).isoformat()
        kc.save_ledger(self.ws, ledger)
        later = NOW + dt.timedelta(minutes=15)
        specs = stages.slow_stages(self.ws, {}, later)
        self.assertEqual([rule["every_min"] for *_, rule in specs], [1440, 15])
        row = {"ended_at": NOW.isoformat()}
        self.assertEqual([key for key, _, _, rule in specs if stages.decide(rule, row, later, {})[0]],
                         ["knowledge_curate_audit"])
        self.page("orphan", kind="topic", visibility="private")
        result = kc.run(self.ws, now=later, audit_only=True)
        self.assertTrue(result["audit_only"])
        self.assertIn("監査", kc.describe(result))
        self.assertEqual(self.notes(), {})
        self.assertEqual(self.kinds("private"), ["kind_mismatch"])
        after = self.ledger()
        for field in ("daily", "backlog"):
            self.assertEqual(after[field], ledger[field])
        ident = "wiki:atom/orphan.md"
        self.assertEqual(after["targets"][ident]["checked_at"], ledger["targets"][ident]["checked_at"])

    def test_audit_cli_reports_unknown_with_fixed_schedule(self):
        path = self.ws / kc.CONFIG
        path.write_text(json.dumps({"schedule": {"knowledge_curate": {"every_min": 90}}}), encoding="utf-8")
        self.page("ok-page").write_bytes(bytes([255]))
        output = io.StringIO()
        with redirect_stdout(output):
            kc.main(["--dir", str(self.ws), "run", "--audit-only"])
        self.assertIn("監査と回答処理のみ", output.getvalue())
        self.assertIn("不明", output.getvalue())
        self.assertIn("次の探索は設定（schedule）", output.getvalue())
        self.assertNotIn("ページ 0 件を確認", output.getvalue())
        self.assertIn("固定", kc.doctor_lines(self.ws, NOW)[-1])

    def test_unknown_backlog_recovers_after_complete_scan(self):
        last = self.backlog(0, zero_since=(NOW - dt.timedelta(days=4)).isoformat())
        self.save_backlog(last)
        self.assertEqual(kc.schedule_rule(self.ws, now=NOW)["every_min"], 1440)
        later = NOW + dt.timedelta(minutes=15)
        with unittest.mock.patch.object(kc, "scan_pages", side_effect=OSError):
            result = kc.run(self.ws, now=later)
        backlog = self.ledger()["backlog"]
        self.assertTrue(backlog["unknown"])
        self.assertEqual(backlog["unknown_at"], later.isoformat())
        for key, value in last.items():
            self.assertEqual(backlog[key], value)
        self.assertEqual(kc.schedule_rule(self.ws, now=later)["every_min"], 15)
        self.assertIn("不明", kc.describe(result))
        line = kc.doctor_lines(self.ws, later)[-1]
        self.assertIn("不明", line)
        self.assertIn("最後の成功計測", line)
        self.assertIn("ページ 0", line)
        kc.run(self.ws, now=later)
        self.assertNotIn("unknown", self.ledger()["backlog"])
        self.assertEqual(kc.schedule_rule(self.ws, now=later)["every_min"], 1440)

    def test_unreadable_page_or_memory_marks_even_audit_unknown(self):
        for path in (self.wiki / "atom/bad.md", self.wiki / "memory/bad.md"):
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(bytes([255]))
            self.save_backlog(self.backlog(0, zero_since=(NOW - dt.timedelta(days=4)).isoformat()))
            for audit in (True, False):
                self.assertTrue(self.run_curate(audit_only=audit)["backlog"]["unknown"])
                self.assertEqual(kc.schedule_rule(self.ws, now=NOW)["every_min"], 15)
            path.unlink()

    def test_unknown_before_first_measurement(self):
        with unittest.mock.patch.object(kc, "scan_pages", side_effect=OSError):
            self.run_curate()
        self.assertEqual(self.ledger()["backlog"], {"unknown": True, "unknown_at": NOW.isoformat()})
        self.assertFalse(kc.busy({**self.backlog(500), "unknown": True}, kc.default_settings()))
        self.assertEqual(self.run_curate()["backlog"]["pages"], 0)

    def test_finding_signature_ignores_order_and_volatile_values(self):
        signature = kc.finding_signature
        self.assertEqual(signature({"detail": {"links": ["a", "b"]}}),
                         signature({"detail": {"links": ["b", "a"]}}))
        for field in ("days", "length", "keep"):
            self.assertEqual(signature({"detail": {field: 1}}), signature({"detail": {field: 2}}))

    def test_unsigned_open_note_is_replaced_once(self):
        self.pending_page()
        self.configure(recheck_days=1)
        pages = kc.scan_pages(self.wiki, [])
        page, = pages.values()
        kind = "kind_mismatch"
        key = kc.proposal_key(kind, [page])
        text = kc.render_note(key, kind, "public", [page], "旧提案", [], NOW.isoformat(), False)
        self.assertTrue(kc.verified_targets(text, kc.front(text), pages))
        path = self.wiki / kc.note_path(key, kind, "public")
        path.parent.mkdir()
        path.write_text(text, encoding="utf-8")
        ledger = self.ledger()
        ledger["proposals"][key] = {"kind": kind, "state": "open", "visibility": "public",
                                    "targets": [[page["identity"], page["version"]]],
                                    "note": path.relative_to(self.wiki).as_posix(), "note_hash": kc._sha(text),
                                    "created_at": NOW.isoformat(), "closed_at": ""}
        kc.save_ledger(self.ws, ledger)
        self.run_curate()
        self.assertEqual(self.ledger()["proposals"][key]["state"], "resolved")
        self.assertFalse(path.exists())
        notes = self.notes()
        self.assertEqual(len(notes), 1)
        kc.run(self.ws, now=NOW + dt.timedelta(days=2))
        self.assertEqual(self.notes(), notes)

    def test_incomplete_findings_without_selection_mark_backlog_unknown(self):
        self.page("ok-page")
        self.run_curate()
        with unittest.mock.patch.object(kc, "page_findings", side_effect=OSError):
            result = self.run_curate()
        self.assertEqual(result["failed"], [])
        self.assertTrue(result["backlog"]["unknown"])

    def test_audit_does_not_resolve_exploration_warnings(self):
        # 探索でしか出ない警告（index.md を読めない等）は、監査だけの回では解消扱いにしない。
        self.page("ok-page")
        with unittest.mock.patch.object(kc, "index_links", side_effect=OSError), \
                unittest.mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(self.run_curate()["failed"], ["wiki"])
        open_kinds = lambda: [r["kind"] for r in self.ledger()["warnings"].values() if not r["resolved_at"]]  # noqa: E731
        self.assertIn("failed", open_kinds())
        self.run_curate(audit_only=True)
        self.assertIn("failed", open_kinds())
        self.run_curate()
        self.assertNotIn("failed", open_kinds())

    def test_legacy_rejection_waits_for_changed_broken_links(self):
        self.configure(recheck_days=1)
        self.index(["linker", "old-target", "new-target"])
        self.page("linker", LONG + " [[old-target]] [[new-target]]")
        old = self.page("old-target")
        self.run_curate()
        ledger = self.ledger()
        _, row = ledger["proposals"].popitem()
        (self.wiki / row["note"]).unlink()
        signature = row.pop("finding")
        targets = [{"identity": i, "version": v} for i, v in row["targets"]]
        key = kc.proposal_key("broken_link", targets)
        row.update(state="rejected", note=kc.note_path(key, "broken_link", row["visibility"]),
                   closed_at=NOW.isoformat())
        ledger["proposals"][key] = row
        kc.save_ledger(self.ws, ledger)
        for days in (2, 4):
            later = NOW + dt.timedelta(days=days)
            self.assertGreater(kc.run(self.ws, now=later)["pages"], 0)
            proposals = self.ledger()["proposals"]
            self.assertEqual(list(proposals), [key])
            self.assertEqual(proposals[key]["seen_finding"], signature)
            self.assertFalse(self.notes())
        old.unlink()
        self.page("new-target")
        kc.run(self.ws, now=later)
        proposals = self.ledger()["proposals"]
        new, = set(proposals) - {key}
        self.assertEqual(proposals[new]["state"], "open")
        self.assertNotEqual(proposals[new]["finding"], signature)
        self.assertIn("ありません: `old-target`", (self.wiki / proposals[new]["note"]).read_text())

    def test_warning_scope_survives_audit(self):
        ledger = self.ledger()
        found = [("leak", "kp-" + "a" * 20), ("unreadable", "note:abc"), ("private", "wiki")]
        kc.record_warnings(ledger, found, NOW.isoformat())
        keys = [kc.warning_id(*pair) for pair in found]
        self.assertEqual([ledger["warnings"][k]["scope"] for k in keys], ["explore", "explore", "audit"])
        kc.save_ledger(self.ws, ledger)
        self.run_curate(audit_only=True)
        self.assertEqual([bool(self.ledger()["warnings"][k]["resolved_at"]) for k in keys], [False, False, True])
        self.run_curate()
        self.assertTrue(all(self.ledger()["warnings"][k]["resolved_at"] for k in keys))

    def test_doctor_warns_about_future_daily_date(self):
        ledger = self.ledger()
        ledger["daily"]["date"] = "2026-12-27"
        kc.save_ledger(self.ws, ledger)
        self.assertEqual(kc.doctor_lines(self.ws, NOW), [
            "警告 ナレッジの整理 — 台帳の日付（2026-12-27）が今日より先のため新規候補を保留しています"
            "（回答・監査は続けます）。時計を確認してください"])
        self.assertEqual(kc.doctor_lines(self.ws, NOW + dt.timedelta(days=1)), [])

    def test_no_wiki_keeps_last_measurement_as_unknown(self):
        last = dict(self.backlog(3), recheck={"pages": 1, "memories": 0})
        self.wiki.rename(self.vault / "offline")
        later = NOW + dt.timedelta(hours=1)
        for configured in (True, False):
            if not configured:
                (self.ws / ".goalie/obsidian.json").unlink()
            self.save_backlog(last)
            self.assertEqual(kc.run(self.ws, now=later)["state"], "no-wiki")
            self.assertEqual(self.ledger()["backlog"], dict(last, unknown=True, unknown_at=later.isoformat()))

    def approved_link_note(self):
        self.index(["linker", "old-target", "new-target"])
        self.page("linker", LONG + " [[old-target]] [[new-target]]")
        old = self.page("old-target")
        self.run_curate()
        (key, row), = self.ledger()["proposals"].items()
        path = self.wiki / row["note"]
        text = path.read_text(encoding="utf-8")
        self.assertIn("ありません: `new-target`", text)
        path.write_text(text.replace("curate_approve: false", "curate_approve: true"), encoding="utf-8")
        return old, key, path

    def test_audit_discards_obsolete_approval_before_exploration(self):
        old, key, path = self.approved_link_note()
        old.unlink()
        self.page("new-target")
        later = NOW + dt.timedelta(minutes=15)
        kc.run(self.ws, now=later, audit_only=True)
        ledger = self.ledger()
        self.assertEqual(ledger["proposals"][key]["state"], "resolved")
        self.assertNotIn("approved_at", ledger["proposals"][key])
        self.assertFalse(ledger["decisions"])
        self.assertFalse(path.exists())
        kc.run(self.ws, now=later)
        new, = [r for r in self.ledger()["proposals"].values() if r["state"] == "open"]
        text = (self.wiki / new["note"]).read_text(encoding="utf-8")
        self.assertIn("ありません: `old-target`", text)
        self.assertIn("curate_approve: false", text)

    def test_audit_waits_for_known_findings(self):
        _, key, _ = self.approved_link_note()
        with unittest.mock.patch.object(kc, "index_links", side_effect=OSError):
            self.run_curate(audit_only=True)
        self.assertEqual(self.ledger()["proposals"][key]["state"], "open")
        self.assertFalse(self.ledger()["decisions"])
        self.run_curate(audit_only=True)
        self.assertEqual(self.ledger()["proposals"][key]["state"], "manual")

    def test_audit_waits_for_signed_proposal(self):
        with unittest.mock.patch.object(kc, "finding_signature", return_value=""):
            _, key, _ = self.approved_link_note()
        self.run_curate(audit_only=True)
        self.assertEqual(self.ledger()["proposals"][key]["state"], "open")
        self.assertFalse(self.ledger()["decisions"])

    def test_apply_rechecks_finding_after_answer(self):
        old, key, _ = self.approved_link_note()
        apply = kc.NoteWriter.apply

        def change(writer, key, row):
            old.unlink()
            self.page("new-target")
            apply(writer, key, row)

        with unittest.mock.patch.object(kc.NoteWriter, "apply", change):
            self.run_curate(audit_only=True)
        self.assertFalse(old.exists())
        self.assertEqual(self.ledger()["proposals"][key]["state"], "open")
        self.assertFalse(self.ledger()["decisions"])

    def test_unknown_finding_does_not_save_bulk_vote_or_expire(self):
        self.pending_page()
        self.run_curate()
        self.check_summary("全部承認する")
        with unittest.mock.patch.object(kc, "vault_names", side_effect=OSError):
            kc.run(self.ws, now=NOW + dt.timedelta(days=kc.EXPIRE_DAYS + 1), audit_only=True)
        row, = self.ledger()["proposals"].values()
        self.assertEqual(row["state"], "open")
        self.assertNotIn("approved_at", row)
        self.assertFalse(self.ledger()["decisions"])

    def test_disabled_audit_retracts_applied_lines_and_keeps_backlog(self):
        original = (self.wiki / "index.md").read_bytes()
        self.page("will-hide")
        self.run_curate()
        before = self.ledger()["backlog"]
        self.configure(enabled=False)
        self.page("will-hide", visibility="private")
        self.assertEqual(self.run_curate(audit_only=True)["retracted"], 1)
        self.assertEqual((self.wiki / "index.md").read_bytes(), original)
        with unittest.mock.patch.object(kc, "scan_pages", side_effect=OSError):
            self.assertEqual(self.run_curate(audit_only=True)["failed"], ["wiki"])
        self.assertEqual(self.ledger()["backlog"], before)

    def test_disabled_audit_does_not_restore(self):
        path = self.pending_page()
        self.run_curate()
        original = path.read_bytes()
        self.configure(enabled=False)
        path.unlink()
        self.assertEqual(self.run_curate(audit_only=True)["withdrawn"], 1)
        path.write_bytes(original)
        self.assertEqual(self.run_curate(audit_only=True)["restored"], 0)
        self.assertEqual(self.notes(), {})
        self.assertEqual(self.kinds("private"), ["kind_mismatch"])

    def test_disabled_audit_only_withdraws(self):
        self.pending_page()
        other = self.page("ok-page", kind="topic")
        self.run_curate()
        self.check_summary("全部承認する")
        before = self.ledger()
        self.configure(enabled=False)
        self.page("orphan", kind="topic", visibility="private")
        self.page("fresh", kind="topic")
        result = self.run_curate(audit_only=True)
        self.assertIn("撤回・監査のみ", kc.describe(result))
        self.assertEqual(result["withdrawn"], 1)
        self.assertEqual(self.kinds("private"), ["kind_mismatch"])
        self.assertEqual(self.kinds(), ["kind_mismatch"])
        self.assertNotIn("orphan.md", (self.wiki / kc.SUMMARY_PATHS["public"]).read_text(encoding="utf-8"))
        self.assertIn('kind: "topic"', other.read_text(encoding="utf-8"))
        after = self.ledger()
        self.assertEqual(after["backlog"], before["backlog"])
        self.assertEqual(set(after["proposals"]), set(before["proposals"]))
        self.assertFalse(any(r.get("approved_at") for r in after["proposals"].values()))
        self.assertFalse(after["decisions"])
        self.assertEqual(self.run_curate(), {"state": "disabled"})

    def test_changed_signed_finding_keeps_review_tier(self):
        self.index(["linker", "old-target", "new-target"])
        self.page("linker", LONG + " [[old-target]] [[new-target]]")
        old = self.page("old-target")
        self.run_curate()
        prior, = self.ledger()["proposals"].values()
        self.assertTrue(prior["finding"])
        self.assertNotEqual(prior["tier"], "auto")
        old.unlink()
        self.page("new-target")
        with unittest.mock.patch.object(kc.NoteWriter, "tier", return_value="auto"):
            self.run_curate()
        current, = [r for r in self.ledger()["proposals"].values() if r["state"] == "open"]
        self.assertNotEqual(current["finding"], prior["finding"])
        self.assertEqual(current["tier"], prior["tier"])

    def test_only_finding_signature_sorts_string_lists(self):
        first = {"kind": "broken_link", "targets": [], "detail": {"links": ["b", "a"]}}
        second = dict(first, detail={"links": ["a", "b"]})
        self.assertEqual(kc.finding_signature(first), kc.finding_signature(second))
        self.assertNotEqual(kc.context_signature([first]), kc.context_signature([second]))

    def test_legacy_warning_resolution_and_incomplete_audit(self):
        ledger = self.ledger()
        found = [("leak", "wiki"), ("withdraw", "wiki"), ("withdraw_failed", "wiki")]
        kc.record_warnings(ledger, found, NOW.isoformat())
        for row in ledger["warnings"].values():
            del row["scope"]
        kc.save_ledger(self.ws, ledger)
        with unittest.mock.patch.object(kc.posts, "ensure_gitignore", side_effect=OSError):
            self.run_curate(audit_only=True)
        self.assertFalse(any(r["resolved_at"] for r in self.ledger()["warnings"].values()))
        self.run_curate(audit_only=True)
        warnings = self.ledger()["warnings"]
        for kind, target in found:
            self.assertEqual(bool(warnings[kc.warning_id(kind, target)]["resolved_at"]), kind != "leak")

    def test_changed_broken_links_replace_even_approved_proposal(self):
        self.configure(recheck_days=1)
        self.index(["linker", "old-target", "new-target"])
        self.page("linker", LONG + " [[old-target]] [[new-target]]")
        old = self.page("old-target")
        self.run_curate()
        (key, row), = self.ledger()["proposals"].items()
        path = self.wiki / row["note"]
        text = path.read_text(encoding="utf-8")
        self.assertIn("ありません: `new-target`", text)
        path.write_text(text.replace("curate_approve: false", "curate_approve: true"), encoding="utf-8")
        old.unlink()
        self.page("new-target")
        result = self.run_curate()
        self.assertEqual(result["backlog"]["pages"], 0)
        proposals = self.ledger()["proposals"]
        self.assertEqual(proposals[key]["state"], "resolved")
        self.assertNotIn("approved_at", proposals[key])
        new, = set(proposals) - {key}
        self.assertEqual(proposals[new]["state"], "open")
        self.assertFalse(path.exists())
        self.assertEqual(self.kinds(), ["broken_link"])
        note = self.wiki / proposals[new]["note"]
        text = note.read_text(encoding="utf-8")
        self.assertIn("ありません: `old-target`", text)
        self.assertIn("curate_approve: false", text)
        self.assertEqual(kc.front(text)["finding"], proposals[new]["finding"])
        self.assertGreater(kc.run(self.ws, now=NOW + dt.timedelta(days=2))["pages"], 0)
        self.assertEqual(self.ledger()["proposals"], proposals)
        self.assertEqual(note.read_text(encoding="utf-8"), text)

    def test_clock_rollback_keeps_daily_count_and_processes_answers(self):
        self.configure(max_pages_per_day=20)
        names = [f"page-{n}" for n in range(45)]
        self.index(names)
        for name in names[:20]:
            self.page(name, kind="topic")
        self.assertEqual(self.run_curate()["pages"], 20)
        for name in names[20:]:
            self.page(name)
        tomorrow = NOW + dt.timedelta(days=1)
        self.assertEqual(kc.run(self.ws, now=tomorrow, max_pages=2)["pages"], 2)
        self.page(names[0], kind="topic", visibility="private")
        row = next(r for r in self.ledger()["proposals"].values() if r["targets"][0][0] == "wiki:atom/page-1.md")
        path = self.wiki / row["note"]
        path.write_text(path.read_text().replace("curate_reject: false", "curate_reject: true"))
        for count, room in ((2, 18), (20, 0)):
            held = self.run_curate()
            self.assertTrue(held["clock_held"])
            self.assertNotIn("daily_capped", held)
            self.assertEqual(held["pages"], 0)
            self.assertEqual(self.ledger()["daily"], {"date": "2026-12-27", "pages": count, "memories": 0})
            if count == 2:
                self.assertEqual(held["rejected"], 1)
                self.assertEqual(self.kinds("private"), ["kind_mismatch"])
            self.assertEqual(kc.run(self.ws, now=tomorrow)["pages"], room)
            self.assertEqual(self.ledger()["daily"]["pages"], 20)

    def test_interval_follows_backlog(self):
        conf = kc.default_settings()
        ago = lambda **kw: (NOW - dt.timedelta(**kw)).isoformat()   # noqa: E731
        cases = [
            ("不明", None, 15),
            ("100 件以上", self.backlog(80, 20), 15),
            ("21 件", self.backlog(21), 15),
            ("20 件", self.backlog(15, 5), 30),
            ("1 件", self.backlog(0, 1), 30),
            ("0 件になった直後", self.backlog(0, zero_since=ago(minutes=1)), 60),
            ("0 件で 1 日", self.backlog(0, zero_since=ago(days=1)), 360),
            ("0 件で 3 日の手前", self.backlog(0, zero_since=ago(days=3, seconds=-1)), 360),
            ("0 件で 3 日", self.backlog(0, zero_since=ago(days=3)), 1440),
        ]
        for name, backlog, minutes in cases:
            with self.subTest(name):
                rule = kc.interval_rule(backlog, conf, NOW)
                self.assertEqual(rule["every_min"], minutes)
                self.assertTrue(rule["reason"])
                # 理由は batch の次回の理由（next_reason・開始のログ）に入る。
                self.assertEqual(stages.decide(rule, {}, NOW, stages.DEFAULT_LIMITS)[3],
                                 f"{rule['reason']}ため {minutes} 分ごと")
        self.assertIn("未処理＋再訪待ち 100 件", kc.interval_rule(self.backlog(80, 20), conf, NOW)["reason"])
        # 0 件が続いても日次（1440 分）より広げない（安定期も再訪の巡回は止めない）。
        years = kc.interval_rule(self.backlog(0, zero_since=ago(days=400)), conf, NOW)
        self.assertEqual(years["every_min"], 1440)
        self.assertIn("未処理・再訪待ちとも 0 件", years["reason"])

    def test_interval_thresholds_come_from_settings_and_bad_values_fall_back(self):
        self.configure(backlog_busy=50, small_backlog=5, interval_small_min=45, interval_daily_min=720,
                       idle_days_to_daily=True, interval_idle_min="90", interval_busy_min=0)
        conf = kc.settings(self.ws)
        self.assertEqual((conf["backlog_busy"], conf["small_backlog"], conf["interval_small_min"]), (50, 5, 45))
        # 型・範囲の不正は既定に倒す。
        self.assertEqual((conf["idle_days_to_daily"], conf["interval_idle_min"], conf["interval_busy_min"]), (3, 60, 15))
        self.assertEqual(kc.interval_rule(self.backlog(6), conf, NOW)["every_min"], 15)
        self.assertEqual(kc.interval_rule(self.backlog(5), conf, NOW)["every_min"], 45)
        self.assertTrue(kc.busy(self.backlog(50), conf))
        old = self.backlog(0, zero_since=(NOW - dt.timedelta(days=4)).isoformat())
        self.assertEqual(kc.interval_rule(old, conf, NOW)["every_min"], 720)

    def test_run_records_backlog_and_zero_since(self):
        self.configure(max_pages=1)
        self.index(["ok-page", "p0", "p1", "p2", "p3"])
        self.page("p0")
        self.page("p1")
        self.assertNotIn("backlog", self.ledger())   # 数える前（旧台帳も同じ）は不明
        first = self.run_curate()
        self.assertEqual(self.ledger()["backlog"], {"pages": 1, "memories": 0, "at": NOW.isoformat(timespec="seconds"),
                                                    "zero_since": "", "recheck": {"pages": 0, "memories": 0}})
        self.assertEqual(first["backlog"]["interval_min"], 30)
        self.assertIn("未処理 ページ 1・記憶 0、再訪待ち ページ 0・記憶 0。次の回はおよそ 30 分後", kc.describe(first))
        later = NOW + dt.timedelta(minutes=30)
        kc.run(self.ws, now=later)
        drained = later.isoformat(timespec="seconds")
        self.assertEqual(self.ledger()["backlog"]["zero_since"], drained)
        # 0 件が続く間は、0 件になった時刻を動かさない。
        result = kc.run(self.ws, now=later + dt.timedelta(hours=1))
        self.assertEqual(self.ledger()["backlog"]["zero_since"], drained)
        self.assertEqual(result["backlog"]["interval_min"], 60)
        # 0 件でなくなったら消す。
        self.page("p2")
        self.page("p3")
        kc.run(self.ws, now=later + dt.timedelta(hours=2))
        backlog = self.ledger()["backlog"]
        self.assertEqual((backlog["pages"], backlog["zero_since"]), (1, ""))
        # 形の違う記録は台帳全体を不正にせず、不明として外す。
        path = kc.layout.at(self.ws, kc.LEDGER)
        data = json.loads(path.read_text(encoding="utf-8"))
        data["backlog"] = {"pages": 0, "memories": 0, "at": "x", "zero_since": ""}
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        self.assertNotIn("backlog", self.ledger())

    def test_busy_backlog_doubles_per_run_limit_but_keeps_daily_cap(self):
        self.configure(max_pages=2, max_pages_per_day=5, backlog_busy=3)
        names = [f"p{n}" for n in range(8)]
        self.index(["ok-page", *names])
        for name in names:
            self.page(name)
        first = self.run_curate()                      # 未処理が不明のうちは広げない
        self.assertEqual(first["pages"], 2)
        self.assertNotIn("widened", first)
        second = kc.run(self.ws, now=NOW + dt.timedelta(minutes=15))
        self.assertEqual(second["widened"]["pages"], 4)   # 1 回の上限 2 → 4
        self.assertEqual(second["pages"], 3)              # 1 日の上限 5 の残り 3 で止まる
        self.assertTrue(second.get("daily_capped"))
        self.assertIn("広げました（1 日の上限は変えません）", kc.describe(second))
        self.assertEqual(kc.run(self.ws, now=NOW + dt.timedelta(minutes=30))["pages"], 0)
        self.assertEqual(self.ledger()["daily"]["pages"], 5)
        # 引数で 1 回の上限を明示した手動の実行は広げない。
        manual = kc.run(self.ws, now=NOW + dt.timedelta(days=1), max_pages=1)
        self.assertNotIn("widened", manual)
        self.assertEqual(manual["pages"], 1)

    def test_explicit_schedule_fixes_the_interval(self):
        self.save_backlog(self.backlog(0, zero_since=(NOW - dt.timedelta(days=5)).isoformat()))
        (_, _, _, rule), audit = stages.slow_stages(self.ws, {}, NOW)
        self.assertEqual(rule["every_min"], 1440)
        fixed = {"schedule": {"knowledge_curate": {"every_min": 15}}}
        (_, _, _, rule), audit = stages.slow_stages(self.ws, fixed, NOW)
        self.assertEqual(rule, {"every_min": 15})
        path = self.ws / kc.CONFIG
        data = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({**data, **fixed}, ensure_ascii=False), encoding="utf-8")
        result = self.run_curate()
        self.assertTrue(result["backlog"]["fixed"])
        self.assertIn("次の回は設定（schedule）の間隔どおり", kc.describe(result))
        self.assertIn("固定", kc.doctor_lines(self.ws, NOW)[-1])

    def test_broken_ledger_uses_15_minutes_and_other_stages_continue(self):
        kc.layout.at(self.ws, kc.LEDGER).parent.mkdir(parents=True, exist_ok=True)
        kc.layout.at(self.ws, kc.LEDGER).write_text("{", encoding="utf-8")
        (_, _, _, rule), audit = stages.slow_stages(self.ws, {}, NOW)
        self.assertEqual(rule["every_min"], 15)
        self.assertIn("台帳を読めない", rule["reason"])
        path = self.ws / kc.CONFIG
        data = json.loads(path.read_text(encoding="utf-8"))
        data.update(harvest={}, schedule={"harvest": {"every_min": 60}})
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        seen = []
        with unittest.mock.patch.object(stages, "call", side_effect=lambda argv, g: seen.append(argv[1:3]) or 0), \
                unittest.mock.patch.object(stages, "batch_stages", stages.slow_stages), \
                redirect_stdout(io.StringIO()), unittest.mock.patch("sys.stderr", io.StringIO()):
            for minute in (0, 1, 2):
                self.assertEqual(stages.batch(self.ws, None, NOW + dt.timedelta(minutes=minute)), 0)
        self.assertEqual(seen, [["knowledge", "curate"], ["knowledge", "audit"], ["posts", "harvest"]])
        row = stages.load(self.ws, stages.BATCH)["stages"]["knowledge_curate"]
        self.assertIn("台帳を読めない", row["next_reason"])
        self.assertIn("15 分ごと", row["next_reason"])

    def test_doctor_line_shows_backlog_and_interval_without_names(self):
        self.save_backlog(self.backlog(3, 2))
        [line] = kc.doctor_lines(self.ws, NOW)
        self.assertTrue(line.startswith("正常 ナレッジの整理 — 未処理＋再訪待ち 5 件（未処理 ページ 3・記憶 2、"
                                        "再訪待ち ページ 0・記憶 0"), line)
        self.assertIn("いまは 30 分ごと（未処理＋再訪待ち 5 件と少ないため）", line)
        self.save_backlog({**self.backlog(3, 2), "recheck": {"pages": 2, "memories": 1}})
        [line] = kc.doctor_lines(self.ws, NOW)
        self.assertIn("未処理 ページ 1・記憶 1、再訪待ち ページ 2・記憶 1", line)
        for secret in (str(self.ws), str(self.vault)):
            self.assertNotIn(secret, line)
        # 未処理を数えていない台帳（旧台帳）では出さない。
        kc.save_ledger(self.ws, {"version": kc.VERSION, "targets": {}, "proposals": {}, "warnings": {}})
        self.assertEqual(kc.doctor_lines(self.ws, NOW), [])

    # ------------------------------------------------------------ 処理済みの再訪

    def test_memory_is_revisited_without_duplicating_its_proposal(self):
        # 処理済みの記憶も recheck_days ごとに再訪する。同じ案なら提案は重複させず、確認日時だけを進める。
        self.configure(recheck_days=1)
        self.page("ok-page", visibility="private", title="記憶の題")
        self.memory("mem-001", "記憶の題")
        self.run_curate()
        proposals = self.ledger()["proposals"]
        self.assertEqual([r["kind"] for r in proposals.values()], ["sublimate_merge"])
        notes = self.notes("private")
        self.assertEqual(kc.run(self.ws, now=NOW + dt.timedelta(hours=12))["memories"], 0)   # 期限前は見ない
        for days, state in ((2, "open"), (40, "expired"), (kc.HISTORY_DAYS + 10, "expired"),
                            (kc.HISTORY_DAYS + 12, "expired")):
            with self.subTest(days=days):
                later = NOW + dt.timedelta(days=days)
                result = kc.run(self.ws, now=later)
                self.assertEqual(result["memories"], 1)                          # 再訪した
                self.assertEqual(result["proposals"], {"public": 0, "private": 0})  # 新しい提案は出さない
                ledger = self.ledger()
                self.assertEqual(set(ledger["proposals"]), set(proposals))
                self.assertEqual([r["state"] for r in ledger["proposals"].values()], [state])
                self.assertEqual(ledger["targets"]["ltm:mem-001"]["checked_at"], later.isoformat(timespec="seconds"))
                if state == "open":
                    self.assertEqual(self.notes("private"), notes)
                else:
                    # 期限切れは版が変わるまで出し直さない（保持日数を過ぎても、版が今のままなら記録を残す）。
                    self.assertEqual(self.kinds("private"), [])

    def test_rejected_or_sublimated_memory_is_not_reproposed_on_revisit(self):
        # 切り出したページは記憶のタグ（infra）を持つので、タグ分類に載せておく（未登録タグの案を混ぜない）。
        (self.wiki / "SCHEMA.md").write_text("# スキーマ\n\n## タグ分類\n\n- `infra`\n\n## 運用\n", encoding="utf-8")
        self.page("ok-page", visibility="private", title="却下する題")
        self.memory("mem-001", "却下する題")
        self.memory("mem-002", "昇華される題")          # 同じ主題のページが無いので、新しいページとして自動で切り出す
        self.run_curate()
        self.assertIn('"ltm:mem-002@', (self.wiki / "private/atom/昇華される題.md").read_text(encoding="utf-8"))
        (name, text), = self.notes("private").items()
        (self.wiki / "private/curate" / name).write_text(text.replace("curate_reject: false", "curate_reject: true"),
                                                          encoding="utf-8")
        self.assertEqual(self.run_curate()["rejected"], 1)
        before = self.ledger()["proposals"]
        later = NOW + dt.timedelta(days=kc.RECHECK_DAYS + 1)
        result = kc.run(self.ws, now=later)
        # 却下した記憶は再訪しても同じ案を出さない。昇華済みの記憶は候補にならない（再訪の対象にもならない）。
        self.assertEqual(result["memories"], 1)
        self.assertEqual(result["proposals"], {"public": 0, "private": 0})
        self.assertEqual({k: r["state"] for k, r in self.ledger()["proposals"].items()},
                         {k: r["state"] for k, r in before.items()})
        self.assertEqual(self.notes("private"), {})
        self.assertEqual(self.ledger()["targets"]["ltm:mem-001"]["checked_at"], later.isoformat(timespec="seconds"))

    def test_page_is_revisited_early_when_its_surroundings_change(self):
        (self.wiki / "SCHEMA.md").write_text("# スキーマ\n\n## タグ分類\n\n- `infra`\n\n## 運用\n", encoding="utf-8")
        self.index(["linker", "plain", "tagged"])
        self.page("linker", LONG + " [[target]]")
        self.page("plain")
        self.page("tagged", visibility="private", tags=["ops"])
        self.run_curate()
        self.assertEqual(sorted(r["kind"] for r in self.ledger()["proposals"].values()),
                         ["broken_link", "unregistered_tag"])
        self.assertEqual(kc.run(self.ws, now=NOW + dt.timedelta(hours=1))["pages"], 0)
        # リンク先のページができた → リンクしているページを版が同じでも再訪し、リンク切れの案を片付ける。
        self.index(["linker", "plain", "tagged", "target"])
        self.page("target")
        result = kc.run(self.ws, now=NOW + dt.timedelta(hours=2))
        self.assertEqual(result["pages"], 2)                       # 新しい target と、周囲が変わった linker
        self.assertEqual(result["resolved"], 1)
        self.assertEqual(result["backlog"]["recheck"], {"pages": 0, "memories": 0})   # 期限切れの再訪ではない
        # 同じ題（別名）のページが増えた → 関係するページを再訪し、重複の案を出す。
        self.index(["linker", "plain", "tagged", "target", "twin"])
        self.page("twin", aliases=["plain"])
        result = kc.run(self.ws, now=NOW + dt.timedelta(hours=3))
        self.assertEqual(result["pages"], 2)                       # 新しい twin と、題が重なった plain
        self.assertIn("duplicate_title", [r["kind"] for r in self.ledger()["proposals"].values()])
        # SCHEMA.md のタグ分類が変わった → そのタグを使うページを再訪し、未登録タグの案を片付ける。
        (self.wiki / "SCHEMA.md").write_text("# スキーマ\n\n## タグ分類\n\n- `infra`\n- `ops`\n\n## 運用\n",
                                             encoding="utf-8")
        result = kc.run(self.ws, now=NOW + dt.timedelta(hours=4))
        self.assertEqual(result["pages"], 1)
        self.assertEqual(result["resolved"], 1)
        self.assertEqual(kc.run(self.ws, now=NOW + dt.timedelta(hours=5))["pages"], 0)   # 落ち着けば見ない
        # 周囲の要約を持たない旧台帳の行は、周囲の変化では戻さない（導入時に全ページが一度に戻らない）。
        ledger = self.ledger()
        for row in ledger["targets"].values():
            row.pop("context", None)
        kc.save_ledger(self.ws, ledger)
        (self.wiki / "atom/target.md").unlink()
        self.index(["linker", "plain", "tagged", "twin"])
        self.assertEqual(kc.run(self.ws, now=NOW + dt.timedelta(hours=6))["pages"], 0)

    def test_revisits_are_counted_and_bring_the_interval_back(self):
        names = ["p0", "p1", "p2"]
        self.index(names)
        for name in names:
            self.page(name)
        self.run_curate()
        idle = kc.run(self.ws, now=NOW + dt.timedelta(days=3))
        self.assertEqual(idle["backlog"]["interval_min"], 1440)    # 安定期でも日次より広げない（巡回は続く）
        later = NOW + dt.timedelta(days=kc.RECHECK_DAYS + 1)
        result = kc.run(self.ws, now=later, max_pages=1)
        self.assertEqual(result["pages"], 1)
        backlog = self.ledger()["backlog"]
        self.assertEqual((backlog["pages"], backlog["recheck"], backlog["zero_since"]),
                         (2, {"pages": 2, "memories": 0}, ""))
        self.assertEqual(result["backlog"]["interval_min"], 30)    # 再訪待ちが溜まったので間隔が戻る
        self.assertIn("未処理 ページ 0・記憶 0、再訪待ち ページ 2・記憶 0", kc.describe(result))
        (_, _, _, rule), audit = stages.slow_stages(self.ws, {}, later)
        self.assertEqual(rule["every_min"], 30)
        self.assertIn("未処理＋再訪待ち 2 件", rule["reason"])
        self.assertIn("再訪待ち ページ 2", kc.doctor_lines(self.ws, later)[-1])
        # 再訪待ちが「少ない」の閾値を超えれば最短の間隔に戻る。
        config = {"knowledge_curate": {"small_backlog": 1}}
        self.assertEqual(stages.slow_stages(self.ws, config, later)[0][3]["every_min"], 15)

    def test_new_pages_do_not_starve_revisits(self):
        # 新規・変更が続いても、古い順の枠（最も前に見た順）で再訪が進む。
        old = [f"old{n}" for n in range(4)]
        self.index(old)
        for name in old:
            self.page(name, mtime=NOW.timestamp() - 86400)
        self.run_curate()
        names = list(old)
        start = NOW + dt.timedelta(days=kc.RECHECK_DAYS + 1)
        for n in range(4):
            moment = start + dt.timedelta(minutes=15 * n)
            for suffix in ("a", "b"):                             # 毎回、再訪より新しいページが 2 件ずつ増える
                names.append(f"new{n}{suffix}")
                self.page(names[-1], mtime=moment.timestamp())
            self.index(names)
            result = kc.run(self.ws, now=moment, max_pages=2)
            self.assertEqual(result["pages"], 2)
            self.assertEqual(result["backlog"]["recheck"]["pages"], 3 - n)
        targets = self.ledger()["targets"]
        self.assertTrue(all(targets[f"wiki:atom/{name}.md"]["checked_at"] > NOW.isoformat() for name in old))
        # 1 回に 1 件のときは、新しい順と古い順を交互に選ぶ。
        self.assertEqual(kc.allocate(["new", "old"], {"new": 2, "old": 1}, {"new": 2, "old": 1}, {}, 1, True), ["old"])

    def test_default_limits_are_small(self):
        # 15 分ごとに少しずつ: 既定は 1 回 2 ページ・1 件。
        (self.ws / kc.CONFIG).write_text(json.dumps({"knowledge_curate": {}}), encoding="utf-8")
        conf = kc.settings(self.ws)
        self.assertEqual((conf["max_pages"], conf["max_memories"]), (2, 1))
        self.assertEqual((kc.MAX_PAGES, kc.MAX_MEMORIES), (2, 1))

    def test_settings_ignore_bad_types_and_have_no_adoption_switch(self):
        self.configure(max_pages=True, max_memories=0, stale_days="9", auto_adopt=True, allow_private_model="yes")
        conf = kc.settings(self.ws)
        self.assertEqual((conf["max_pages"], conf["max_memories"], conf["stale_days"]), (2, 1, 180))
        self.assertFalse(conf["allow_private_model"])
        self.assertNotIn("auto_adopt", conf)
        # 非共有をモデルへ渡す許可は、集約の allow_private_copilot とは別（明示したときだけ）
        data = json.loads((self.ws / kc.CONFIG).read_text(encoding="utf-8"))
        data["posts"] = {"allow_private_copilot": True}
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
        # 却下の印だけを付けた生成ノートは片付ける（却下の記録は台帳に残る）
        self.assertEqual(len(self.notes()), 0)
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
        self.memory("mem-20261001-003", "ok-page")                   # 同じ題は共有ページだけにある
        shared_page = (self.wiki / "atom/ok-page.md").read_bytes()
        result = self.run_curate()
        self.assertEqual(result["memories"], 2)
        self.assertEqual(keep.read_bytes(), raw)                     # 元の記憶は残す（書き換えない）
        self.assertEqual(self.kinds("private"), [])
        new = (self.wiki / "private/atom/Kubernetes-の名前空間.md").read_text()
        self.assertIn('"ltm:mem-20261001-001@', new)
        self.assertIn("切り出せる一般的な知識", new)
        # 同名の共有ページへは追記せず、非共有の新しいページを作る
        self.assertIn('"ltm:mem-20261001-003@', (self.wiki / "private/atom/ok-page.md").read_text())
        self.assertEqual((self.wiki / "atom/ok-page.md").read_bytes(), shared_page)
        self.assertNotIn("Kubernetes", "".join(self.notes().values()))   # 記憶は非共有
        self.assertNotIn("mem-2026", kc.describe(result))
        # 同じ版は出し直さない。既に出典になっている記憶は候補にしない。
        self.assertEqual(self.run_curate()["memories"], 0)
        version = kc.scan_memories(self.wiki, [])["ltm:mem-20261001-001"]["version"][:16]
        self.page("k8s", LONG, sources=[f"ltm:mem-20261001-001@{version}"])
        self.assertNotIn("ltm:mem-20261001-001", kc.memory_candidates(
            kc.scan_memories(self.wiki, []), kc.scan_pages(self.wiki, []), NOW.date()))

    def test_daily_limits_default_and_bad_types(self):
        (self.ws / kc.CONFIG).write_text(json.dumps({"knowledge_curate": {}}), encoding="utf-8")
        conf = kc.settings(self.ws)
        self.assertEqual((conf["max_pages_per_day"], conf["max_memories_per_day"]), (20, 10))
        self.configure(max_pages_per_day="30", max_memories_per_day=0)
        conf = kc.settings(self.ws)
        self.assertEqual((conf["max_pages_per_day"], conf["max_memories_per_day"]), (20, 10))
        self.configure(max_pages_per_day=7, max_memories_per_day=3)
        conf = kc.settings(self.ws)
        self.assertEqual((conf["max_pages_per_day"], conf["max_memories_per_day"]), (7, 3))

    def test_daily_page_limit_holds_across_15_minute_runs_and_resets_next_day(self):
        # 既定（1 回 2 ページ・1 日 20 ページ）で 15 分ごとに回しても、1 日に新しく見るのは 20 ページまで。
        (self.ws / kc.CONFIG).write_text(json.dumps({"knowledge_curate": {}}), encoding="utf-8")
        names = [f"p{n:02d}" for n in range(30)]
        for name in names:
            self.page(name)
        self.index(names)
        seen = 0
        for n in range(15):
            result = kc.run(self.ws, now=NOW + dt.timedelta(minutes=15 * n))
            self.assertLessEqual(result["pages"], 2)
            seen += result["pages"]
        self.assertEqual(seen, 20)
        daily = self.ledger()["daily"]
        self.assertEqual(daily, {"date": NOW.date().isoformat(), "pages": 20, "memories": 0})
        self.assertEqual(len(self.ledger()["targets"]), 20)
        self.assertEqual(result["daily"]["pages"], {"done": 20, "limit": 20})
        self.assertIn("1 日の上限", kc.describe(result))
        # 翌日は数え直して再開する。
        result = kc.run(self.ws, now=NOW + dt.timedelta(days=1))
        self.assertEqual(result["pages"], 2)
        self.assertEqual(self.ledger()["daily"], {"date": (NOW + dt.timedelta(days=1)).date().isoformat(),
                                                  "pages": 2, "memories": 0})

    def test_daily_limit_trims_the_last_run_and_counts_chosen_targets(self):
        self.configure(max_pages=4, max_pages_per_day=6, max_memories=2, max_memories_per_day=3)
        names = [f"p{n}" for n in range(10)]
        for name in names:
            self.page(name)
        self.index(names)
        for n in range(5):
            self.memory(f"mem-2026100{n}-001", f"記憶{n}", access_count=n)
        first = self.run_curate()
        self.assertEqual((first["pages"], first["memories"]), (4, 2))
        second = kc.run(self.ws, now=NOW + dt.timedelta(minutes=15))
        self.assertEqual((second["pages"], second["memories"]), (2, 1))     # 残り枠の分だけ
        third = kc.run(self.ws, now=NOW + dt.timedelta(minutes=30))
        self.assertEqual((third["pages"], third["memories"]), (0, 0))       # 残り 0 なら新しくは見ない
        self.assertEqual(third["state"], "done")
        # 選んだのに確認済みにならなかった対象（失敗して次に再試行する対象）も総量に数える。
        self.configure(max_pages_per_day=8)
        with unittest.mock.patch.object(kc, "page_findings", side_effect=ValueError("見本の失敗")), \
                unittest.mock.patch("sys.stderr", io.StringIO()):
            failed = kc.run(self.ws, now=NOW + dt.timedelta(minutes=45))
        self.assertEqual((failed["pages"], failed["failed"]), (0, ["wiki"]))
        self.assertEqual(self.ledger()["daily"]["pages"], 8)
        self.assertEqual(kc.run(self.ws, now=NOW + dt.timedelta(hours=1))["pages"], 0)

    def test_daily_limit_does_not_stop_reading_answers(self):
        self.page("ok-page")
        self.pending_page()
        self.run_curate()
        (name, text), = self.notes().items()
        # 上限に達した日でも、却下の回答は読み取って反映する。
        self.configure(max_pages_per_day=1)
        ledger = self.ledger()
        self.assertGreaterEqual(ledger["daily"]["pages"], 1)
        (self.wiki / "curate" / name).write_text(text.replace("curate_reject: false", "curate_reject: true"),
                                                 encoding="utf-8")
        result = kc.run(self.ws, now=NOW + dt.timedelta(minutes=15))
        self.assertEqual(result["rejected"], 1)

    def test_daily_limit_applies_to_manual_runs(self):
        self.configure(max_pages_per_day=3)
        names = [f"p{n}" for n in range(6)]
        for name in names:
            self.page(name)
        self.index(names)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(kc.main(["--dir", str(self.ws), "run", "--max-pages", "5"]), 0)
        self.assertEqual(self.ledger()["daily"]["pages"], 3)
        self.assertEqual(len(self.ledger()["targets"]), 3)

    def test_old_ledger_without_daily_is_filled_and_bad_daily_is_rejected(self):
        self.page("ok-page")
        self.run_curate()
        path = kc.layout.at(self.ws, kc.LEDGER)
        data = json.loads(path.read_text(encoding="utf-8"))
        data.pop("daily")
        path.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(self.ledger()["daily"], {"date": "", "pages": 0, "memories": 0})
        for bad in ({"date": "x", "pages": 0, "memories": 0}, {"date": "2026-12-26", "pages": -1, "memories": 0},
                    {"date": "2026-12-26", "pages": True, "memories": 0}, [], {"date": "2026-12-26"}):
            with self.subTest(daily=bad):
                path.write_text(json.dumps(dict(data, daily=bad)), encoding="utf-8")
                with self.assertRaises(ValueError):
                    self.ledger()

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

    def test_disabled_projects_only_unresolved_warnings(self):
        self.page("broken").write_bytes(b"\xff")
        self.run_curate()
        warnings = kc.warning_lines(self.ws)
        self.assertTrue(warnings)
        self.configure(enabled=False)
        self.assertEqual(kc.today_status(self.ws), ({}, warnings))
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
        # 保留は現行の扱い（tiered）で残る。設定では解除されない。
        self.assertEqual(self.ledger()["hold"]["mode"], "tiered")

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
        self.assertEqual((ledger["hold"]["reason"], ledger["hold"]["mode"]), ("withdraw", "tiered"))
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
        self.assertEqual((result["hold"], self.ledger()["hold"]["mode"]), ("withdraw", "tiered"))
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
        self.assertEqual(self.ledger()["hold"]["mode"], "tiered")

        saved, = (self.ws / ".goalie/curate-quarantine").glob("*.md")
        self.assertEqual(saved.read_text(encoding="utf-8"), text + "人のメモ")
        kc.posts.verify_private_git_path(saved)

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
        with unittest.mock.patch.object(kc.posts, "verify_private_git_path", side_effect=ValueError):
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

    def test_crlf_summary_bulk_approve_reject_and_undo(self):
        # Windows の write_text や Obsidian 保存で CRLF になっても、まとめのチェックを落とさない。
        def crlf_check(action, private=False):
            path = self.wiki / kc.SUMMARY_PATHS["private" if private else "public"]
            text = path.read_bytes().decode("utf-8").lstrip("\ufeff").replace("\r\n", "\n")
            self.assertIn("- [ ] " + action, text)
            path.write_bytes(b"\xef\xbb\xbf" + text.replace("- [ ] " + action, "- [x] " + action)
                             .replace("\n", "\r\n").encode("utf-8"))

        path = self.pending_page()
        self.run_curate()
        crlf_check("全部承認する")
        self.run_curate()
        self.assertIn("kind: atom", path.read_text())
        key, = self.ledger()["applied"]
        crlf_check("取り消す: " + key)
        self.run_curate()
        self.assertIn('kind: "topic"', path.read_text())
        self.assertNotIn(key, {k for k, e in self.ledger()["applied"].items() if not e.get("undone_at")})

        self.page("reject-crlf", kind="topic")
        self.index(["ok-page", "orphan", "reject-crlf"])
        self.run_curate()
        crlf_check("全部却下する")
        result = self.run_curate()
        self.assertGreaterEqual(result["rejected"], 1)
        self.assertIn("kind_mismatch", {r["kind"] for r in self.ledger()["proposals"].values()
                                        if r["state"] == "rejected"})

        self.hold()
        self.run_curate()
        crlf_check(kc.RELEASE)
        released = self.run_curate()
        self.assertTrue(released["released"])
        self.assertNotIn("hold", self.ledger())

        summary = self.wiki / "curate/まとめ.md"
        leaked = summary.read_bytes().decode("utf-8").replace("\r\n", "\n") + "mem-crlf-leak\n"
        summary.write_bytes(b"\xef\xbb\xbf" + leaked.replace("\n", "\r\n").encode("utf-8"))
        self.memory("mem-crlf-leak", "非共有の題")
        self.run_curate()
        self.assertTrue(summary.exists())
        self.assertNotIn("mem-crlf-leak", summary.read_text())

        handwritten = "---\r\nkind: memo\r\n手書きです\r\n".encode("utf-8")
        summary.write_bytes(handwritten)
        self.page("after-hand", kind="topic")
        self.index(["ok-page", "orphan", "reject-crlf", "after-hand"])
        warned = self.run_curate()
        self.assertEqual(summary.read_bytes(), handwritten)
        self.assertIn("note", warned["warnings"])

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
        names = ["bulk-0", "bulk-1", "bulk-2", "bulk-3", "bulk-4", "sixth", "seventh"]
        self.index(names)
        day = lambda n: NOW + dt.timedelta(days=n)  # noqa: E731
        # 承認だけが続いた異なる 5 実行日で、自動反映に移る
        for n in range(5):
            path = self.page(names[n], kind="topic")
            kc.run(self.ws, now=day(n))
            self.assertNotIn("kind: atom", path.read_text())
            self.check_summary("全部承認する")
            kc.run(self.ws, now=day(n) + dt.timedelta(hours=1))
            self.assertIn("kind: atom", path.read_text())
        self.assertEqual(len(self.ledger()["decisions"]["kind_mismatch"]), 5)
        sixth = self.page("sixth", kind="topic")
        kc.run(self.ws, now=day(5))
        self.assertIn("kind: atom", sixth.read_text())
        key = next(k for k, e in self.ledger()["applied"].items()
                   if e["kind"] == "kind_mismatch" and e["tier"] == "auto")
        self.check_summary("取り消す: " + key)
        kc.run(self.ws, now=day(5) + dt.timedelta(hours=1))
        self.assertIn('kind: "topic"', sixth.read_text())
        seventh = self.page("seventh", kind="topic")
        kc.run(self.ws, now=day(5) + dt.timedelta(hours=2))
        self.assertIn('kind: "topic"', seventh.read_text())
        self.assertEqual(self.ledger()["counts"]["bulk"], 1)

    def test_one_check_of_many_does_not_graduate(self):
        names = [f"many-{i}" for i in range(7)]
        self.index(names)
        for name in names[:6]:
            self.page(name, kind="topic")
        self.run_curate()
        self.check_summary("全部承認する")
        self.run_curate()
        self.assertEqual(len(self.ledger()["decisions"]["kind_mismatch"]), 6)
        fresh = self.page(names[6], kind="topic")
        kc.run(self.ws, now=NOW + dt.timedelta(days=1))
        self.assertIn('kind: "topic"', fresh.read_text())      # 1 回のチェックでは自動反映へ移らない
        event = lambda day, decision="approve", tier="bulk": {  # noqa: E731
            "key": "k", "at": (NOW + dt.timedelta(days=day)).isoformat(), "decision": decision, "tier": tier,
            "visibility": "public"}
        for events, expected in (([event(0)] * 5, False), ([event(d) for d in range(5)], True),
                                 ([event(d) for d in range(5)] + [event(4, "reject")], False),
                                 ([event(d) for d in range(5)] + [event(4, tier="individual")], True)):
            with self.subTest(events=len(events), expected=expected):
                self.assertEqual(kc.graduated({"decisions": {"kind_mismatch": events}}, "kind_mismatch", "public"),
                                 expected)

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
        # 上限で見送った対象は処理済みにしてあるので、見直しの日数が来るまで毎回の枠を食わない
        self.assertEqual(len(self.notes()), 0)
        kc.run(self.ws, now=NOW + dt.timedelta(days=45), max_pages=40)
        self.assertEqual(len(self.notes()), 2)
        kc.run(self.ws, now=NOW + dt.timedelta(days=60), max_pages=40)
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
        # 同名の共有ページしかない記憶（mem-other）は追記案にせず、非共有の新規作成になる
        self.assertEqual(sorted(r["tier"] for r in merges), ["bulk"])
        self.assertTrue((self.wiki / "private/atom/ok-page.md").exists())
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
        original = kc.posts._atomic_write

        def fail_last(path, data):
            if path.name == "copy-3.md":
                raise OSError("disk full")
            original(path, data)

        with unittest.mock.patch.object(kc.posts, "_atomic_write", side_effect=fail_last):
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

    # ------------------------------------------------------------ レビュー指摘の回帰

    def seed(self, kind, visibility, decision="approve", days=kc.GRADUATE_DAYS):
        """種類・区分ごとの判断の実績を、過去の異なる実行日に置く。"""
        ledger = self.ledger()
        events = ledger["decisions"].setdefault(kind, [])
        for n in range(days):
            events.append({"key": f"kp-{n:020x}", "at": (NOW - dt.timedelta(days=days - n)).isoformat(),
                           "decision": decision, "tier": "bulk", "visibility": visibility})
        kc.save_ledger(self.ws, ledger)

    def test_learning_is_per_visibility(self):
        (self.wiki / "private/atom").mkdir(parents=True)
        self.index(["pub-wrong"])
        self.seed("kind_mismatch", "public")
        public = self.page("pub-wrong", kind="topic")
        private = self.page("hidden-wrong", folder="private/atom", kind="topic")
        self.run_curate()
        self.assertIn("kind: atom", public.read_text())          # 共有側の実績で共有側だけ自動反映
        self.assertIn('kind: "topic"', private.read_text())      # 非共有側は承認待ちのまま
        rows = {r["visibility"]: r for r in self.ledger()["proposals"].values() if r["kind"] == "kind_mismatch"}
        self.assertEqual((rows["public"]["state"], rows["private"]["tier"]), ("applied", "bulk"))

    def test_private_learning_does_not_graduate_shared(self):
        self.index(["pub-wrong"])
        self.seed("kind_mismatch", "private")
        public = self.page("pub-wrong", kind="topic")
        self.run_curate()
        self.assertIn('kind: "topic"', public.read_text())
        self.assertEqual(self.ledger()["counts"]["bulk"], 1)

    def test_pause_is_per_visibility(self):
        (self.wiki / "private/atom").mkdir(parents=True)
        self.index(["pub-wrong"])
        self.seed("kind_mismatch", "public", "reject", days=3)
        self.page("pub-wrong", kind="topic")
        self.page("hidden-wrong", folder="private/atom", kind="topic")
        result = self.run_curate()
        self.assertEqual(result["paused"], ["kind_mismatch"])
        rows = [r for r in self.ledger()["proposals"].values() if r["kind"] == "kind_mismatch"]
        self.assertEqual([r["visibility"] for r in rows], ["private"])
        self.assertIn("止めている種類はなし", (self.wiki / "private/curate/まとめ.md").read_text())
        self.assertIn("止めている種類はkind と配置の不一致", (self.wiki / "curate/まとめ.md").read_text())

    def test_paused_target_does_not_consume_budget_until_version_changes(self):
        self.index(["pub-wrong"])
        self.seed("kind_mismatch", "public", "reject", days=3)
        path = self.page("pub-wrong", kind="topic")
        self.assertEqual(self.run_curate()["skipped"], 1)
        self.assertIn("wiki:atom/pub-wrong.md", self.ledger()["targets"])
        self.assertEqual(self.run_curate()["pages"], 0)            # 毎回は選ばない
        path.write_text(path.read_text() + "追記")
        self.assertEqual(self.run_curate()["counts"]["bulk"], 1)   # 版が変われば再開する

    def test_undo_keeps_later_ledger_diffs_when_a_file_fails(self):
        for name in ("older", "newer"):
            self.page(name)
            self.run_curate()
        ledger = self.ledger()
        older = next(k for k, e in ledger["applied"].items() if e["targets"][0][0] == "wiki:atom/older.md")
        newer = next(k for k, e in ledger["applied"].items() if e["targets"][0][0] == "wiki:atom/newer.md")
        bad = {"path": "atom/older.md", "before": "0" * 64, "after": "1" * 64, "created": False, "patch": []}
        ledger["applied"][older]["files"].insert(0, bad)    # 逆順の 2 番目で失敗する
        later = json.loads(json.dumps(ledger["applied"][newer]))
        index = (self.wiki / "index.md").read_bytes()
        writer = kc.NoteWriter(self.wiki, self.vault, ledger, NOW.isoformat(), {}, set(), [], {}, lambda: True)
        with self.assertRaises(ValueError):
            writer.reverse(older)
        writer.rollback()
        self.assertEqual(ledger["applied"][newer], later)
        self.assertEqual((self.wiki / "index.md").read_bytes(), index)
        self.assertNotIn("undone_at", ledger["applied"][older])

    def hold(self, reason="leak"):
        ledger = self.ledger()
        ledger["hold"] = {"reason": reason, "at": NOW.isoformat(), "mode": "shadow"}
        kc.save_ledger(self.ws, ledger)

    def test_ledger_hold_stops_applying_until_released(self):
        path = self.pending_page()
        self.run_curate()
        self.hold()
        self.page("new-page")                                     # 自動反映の候補
        self.check_summary("全部承認する")
        self.run_curate()
        self.assertIn('kind: "topic"', path.read_text())
        self.assertNotIn("new-page", (self.wiki / "index.md").read_text())
        summary = (self.wiki / "curate/まとめ.md").read_text()
        self.assertIn("## 反映を保留しています", summary)
        self.assertIn(kc.HOLD_LABELS["leak"], summary)
        self.assertIn("（承認済み・反映待ち）", summary)            # 飛ばした回でも承認は失わない
        self.assertEqual(self.ledger()["hold"]["mode"], "tiered")
        kc.run(self.ws, now=NOW + dt.timedelta(hours=1))           # 解除しない限り保留のまま
        self.assertIn('kind: "topic"', path.read_text())
        self.check_summary(kc.RELEASE)
        result = kc.run(self.ws, now=NOW + dt.timedelta(hours=2))
        self.assertTrue(result["released"])
        self.assertNotIn("hold", self.ledger())
        self.assertIn("kind: atom", path.read_text())
        self.assertIn("- [[new-page]]", (self.wiki / "index.md").read_text())
        self.assertNotIn("反映を保留しています", (self.wiki / "curate/まとめ.md").read_text())

    def test_approval_survives_incomplete_scan(self):
        path = self.pending_page()
        self.run_curate()
        self.check_summary("全部承認する")
        bad = self.memory("mem-bad", "壊れた記憶")
        bad.write_bytes(b"\xff")
        self.run_curate()
        self.assertIn('kind: "topic"', path.read_text())
        row, = self.ledger()["proposals"].values()
        self.assertTrue(row["approved_at"])
        bad.unlink()
        self.run_curate()
        self.assertIn("kind: atom", path.read_text())

    def test_existing_bulk_rows_are_not_graduated(self):
        path = self.pending_page()
        self.run_curate()
        self.seed("kind_mismatch", "public")
        self.index(["ok-page", "orphan", "fresh"])
        fresh = self.page("fresh", kind="topic")
        self.run_curate()
        self.assertIn("kind: atom", fresh.read_text())            # 新しい提案は自動反映
        self.assertIn('kind: "topic"', path.read_text())          # 既にある承認待ちは確認なしに反映しない
        row = next(r for r in self.ledger()["proposals"].values() if r["state"] == "open")
        self.assertEqual(row["tier"], "bulk")

    # ------------------------------------------------------------ 昇格の失敗見本セルフチェック

    def test_graduation_selfcheck_passes_for_all_targets(self):
        for kind, visibility in kc.GRADUATION_TARGETS:
            with self.subTest(kind=kind, visibility=visibility):
                report = kc.graduation_selfcheck(kind, visibility)
                self.assertTrue(report["ok"])
                self.assertEqual(report["passed"], report["total"])
                self.assertGreater(report["failures"], 0)
                self.assertEqual(report["total"], report["failures"] + 3)

    def test_graduation_selfcheck_rejects_other_targets(self):
        for kind, visibility in (("sublimate_merge", "public"), ("orphan", "public"), ("sublimate_new", "private")):
            with self.subTest(kind=kind, visibility=visibility):
                self.assertFalse(kc.graduation_selfcheck(kind, visibility)["ok"])

    def test_graduation_selfcheck_does_not_call_writer_tier(self):
        with unittest.mock.patch.object(kc.NoteWriter, "tier", side_effect=AssertionError("再帰")):
            self.assertTrue(kc.graduation_selfcheck("kind_mismatch", "public")["ok"])

    def test_failed_selfcheck_keeps_graduated_kind_bulk(self):
        self.seed("kind_mismatch", "public")
        self.index(["ok-page", "fresh", "other"])
        fresh = self.page("fresh", kind="topic")
        other = self.page("other", kind="topic")
        failing = {"kind": "kind_mismatch", "visibility": "public", "failures": 1, "total": 3, "passed": 2, "ok": False}
        with unittest.mock.patch.object(kc, "graduation_selfcheck", return_value=failing):
            result = self.run_curate()
        self.assertIn('kind: "topic"', fresh.read_text())          # 自動反映せず、まとめて承認止まり
        self.assertIn('kind: "topic"', other.read_text())
        rows = [r for r in self.ledger()["proposals"].values() if r["kind"] == "kind_mismatch"]
        self.assertEqual([(r["tier"], r["state"]) for r in rows], [("bulk", "open")] * 2)
        self.assertEqual(result["warnings"].get("selfcheck"), 1)   # 同じ種類・区分では 1 回だけ
        self.assertIn(kc.WARNING_LABELS["selfcheck"], kc.describe(result))
        warning, = [w for w in self.ledger()["warnings"].values() if w["kind"] == "selfcheck"]
        self.assertEqual(warning["count"], 1)
        self.assertTrue(any(kc.WARNING_LABELS["selfcheck"] in line for line in kc.warning_lines(self.ws)))
        self.assertNotIn("fresh", json.dumps(self.ledger()["warnings"], ensure_ascii=False))

    def test_default_auto_kinds_are_not_gated(self):
        self.page("new-page")
        with unittest.mock.patch.object(kc, "graduation_selfcheck", side_effect=AssertionError("呼ばない")):
            result = self.run_curate()
        self.assertNotIn("selfcheck", result["warnings"])
        self.assertIn("- [[new-page]]", (self.wiki / "index.md").read_text())

    def test_cli_selfcheck(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(kc.main(["selfcheck"]), kc.EXIT_OK)
        lines = out.getvalue().strip().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn("失敗見本", lines[0])
        self.assertIn("状態: 合格", lines[0])
        failing = {"kind": "kind_mismatch", "visibility": "public", "failures": 1, "total": 3, "passed": 2, "ok": False}
        out = io.StringIO()
        with unittest.mock.patch.object(kc, "graduation_selfcheck", return_value=failing), redirect_stdout(out):
            self.assertNotEqual(kc.main(["selfcheck"]), kc.EXIT_OK)
        self.assertIn("状態: 不合格", out.getvalue())
        self.assertIn("kind_mismatch/public", out.getvalue())

    def test_approval_on_expiry_day_is_applied(self):
        path = self.pending_page()
        self.page("tiny", "短文")
        self.index(["ok-page", "orphan", "tiny"])
        self.run_curate()
        self.check_summary("全部承認する")
        note = next(self.wiki / "curate" / n for n in self.notes() if n.startswith("short"))
        note.write_text(note.read_text().replace("curate_approve: false", "curate_approve: true"))
        result = kc.run(self.ws, now=NOW + dt.timedelta(days=kc.EXPIRE_DAYS))
        self.assertEqual(result["expired"], 0)
        self.assertIn("kind: atom", path.read_text())
        states = sorted(r["state"] for r in self.ledger()["proposals"].values())
        self.assertEqual(states, ["applied", "manual"])

    def test_manual_is_resolved_when_target_changes(self):
        path = self.page("tiny", "短文")
        self.index(["ok-page", "tiny"])
        self.run_curate()
        (name, text), = self.notes().items()
        (self.wiki / "curate" / name).write_text(text.replace("curate_approve: false", "curate_approve: true"))
        self.run_curate()
        self.assertEqual([r["state"] for r in self.ledger()["proposals"].values()], ["manual"])
        path.write_text(path.read_text().replace("短文", LONG))       # 手作業が済んだ
        result = self.run_curate()
        self.assertGreaterEqual(result["resolved"], 1)
        self.assertNotIn("manual", [r["state"] for r in self.ledger()["proposals"].values()])
        self.assertEqual(self.notes(), {})
        self.assertNotIn("tiny", (self.wiki / "curate/まとめ.md").read_text().split("## 承認済み・手作業待ち")[1])

    def test_auto_index_line_is_retracted_when_page_becomes_private(self):
        original = (self.wiki / "index.md").read_bytes()
        self.page("will-hide")
        self.run_curate()
        self.assertIn("- [[will-hide]]", (self.wiki / "index.md").read_text())
        self.page("will-hide", visibility="private")
        result = self.run_curate()
        self.assertEqual(result["retracted"], 1)
        self.assertEqual((self.wiki / "index.md").read_bytes(), original)
        self.assertNotIn("will-hide", (self.wiki / "curate/まとめ.md").read_text())
        self.assertNotIn("hold", self.ledger())
        entry, = self.ledger()["applied"].values()
        self.assertTrue(entry["undone_at"])
        self.assertNotIn("decisions", {k for k, v in self.ledger().items() if v})   # 人の取り消しに数えない

    def test_retract_failure_holds(self):
        self.page("will-hide")
        self.run_curate()
        index = self.wiki / "index.md"
        index.write_text(index.read_text() + "\n手で足した行\n")
        self.page("will-hide", visibility="private")
        result = self.run_curate()
        self.assertEqual(result["hold"], "retract")
        self.assertEqual(self.ledger()["hold"]["reason"], "retract")
        self.assertIn("手で足した行", index.read_text())
        self.assertIn(kc.HOLD_LABELS["retract"], (self.wiki / "private/curate/まとめ.md").read_text())

    def test_live_index_line_record_outlives_history_prune(self):
        # 公開ページに index 行を自動追加 → 91 日後に台帳整理 → 92 日後に非共有化。行は撤回される。
        original = (self.wiki / "index.md").read_bytes()
        self.page("will-hide")
        self.run_curate()
        self.assertIn("- [[will-hide]]", (self.wiki / "index.md").read_text())
        kc.run(self.ws, now=NOW + dt.timedelta(days=kc.HISTORY_DAYS + 1))
        entry, = self.ledger()["applied"].values()                 # 履歴の保持日数を過ぎても残す
        self.assertFalse(entry.get("undone_at"))
        self.page("will-hide", visibility="private")
        result = kc.run(self.ws, now=NOW + dt.timedelta(days=kc.HISTORY_DAYS + 2))
        self.assertEqual(result["retracted"], 1)
        self.assertEqual((self.wiki / "index.md").read_bytes(), original)
        self.assertNotIn("hold", self.ledger())

    def test_history_prune_still_drops_records_without_shared_names(self):
        ledger = {"applied": {"kp-" + "0" * 20: {
            "kind": "kind_mismatch", "targets": [["wiki:topic/x.md", "v"]], "visibility": "public", "tier": "bulk",
            "at": NOW.isoformat(), "sequence": 1, "files": [{"path": "topic/x.md"}]}},
            "decisions": {}, "proposals": {}, "targets": {}}
        kc.prune(ledger, (NOW + dt.timedelta(days=kc.HISTORY_DAYS + 1)).isoformat())
        self.assertFalse(ledger["applied"])                        # 自分のページだけを書いた反映は外す

    def test_duplicate_merge_is_retracted_when_kept_page_becomes_private(self):
        # 公開 2 ページを統合承認 → 残す側だけ非共有化。他方の merged_into と本文リンクを外す。
        self.index(["left", "right"])
        self.page("left", LONG)
        right = self.page("right", LONG)
        before = right.read_bytes()
        self.run_curate()
        self.check_summary("全部承認する")
        self.run_curate()
        self.assertIn('merged_into: "[[atom/left]]"', right.read_text())
        self.page("left", LONG, visibility="private")
        result = kc.run(self.ws, now=NOW + dt.timedelta(hours=1))
        self.assertEqual(result["retracted"], 1)
        self.assertEqual(right.read_bytes(), before)
        self.assertNotIn("hold", self.ledger())
        self.assertNotIn("atom/left", (self.wiki / "curate/まとめ.md").read_text())

    def test_duplicate_merge_edited_after_apply_holds_without_leaking(self):
        self.index(["left", "right"])
        self.page("left", LONG)
        right = self.page("right", LONG)
        self.run_curate()
        self.check_summary("全部承認する")
        self.run_curate()
        right.write_text(right.read_text() + "\n手書きの追記\n")
        self.page("left", LONG, visibility="private")
        result = kc.run(self.ws, now=NOW + dt.timedelta(hours=1))
        self.assertEqual(result["hold"], "retract")
        self.assertEqual(self.ledger()["hold"]["reason"], "retract")
        self.assertIn("手書きの追記", right.read_text())               # 手の入ったページは自動で書き換えない
        summary = (self.wiki / "curate/まとめ.md").read_text()
        self.assertIn(kc.HOLD_LABELS["retract"], summary)
        self.assertNotIn("atom/left", summary)                       # 非共有の名前を共有側に新たに出さない
        # 人が統合の印を消したら、撤回済みとして片付ける（保留は人が解除するまで残る）。
        right.write_text(right.read_text().replace('merged_into: "[[atom/left]]"\n', "")
                         .replace("統合済み → [[atom/left]]\n", ""))
        kc.run(self.ws, now=NOW + dt.timedelta(hours=2))
        entry, = self.ledger()["applied"].values()
        self.assertTrue(entry["undone_at"])

    def test_shared_tag_stays_while_another_public_page_uses_it(self):
        # 公開 A/B が同じタグを使い、A だけ非共有化。B が使うタグ行は残し、A だけのタグ行は外す。
        self.index(["ok-page", "tag-a", "tag-b"])
        self.page("tag-a", tags=["shared-tag", "only-a"])
        self.run_curate()
        self.page("tag-b", tags=["shared-tag"])
        self.run_curate()
        schema = self.wiki / "SCHEMA.md"
        self.assertIn("- `shared-tag`", schema.read_text())
        self.page("tag-a", tags=["shared-tag", "only-a"], visibility="private")
        kc.run(self.ws, now=NOW + dt.timedelta(hours=1))
        self.assertIn("- `shared-tag`", schema.read_text())
        self.assertNotIn("only-a", schema.read_text())
        self.assertNotIn("hold", self.ledger())
        # B も非共有になれば、根拠が無くなったタグ行も撤回する。
        self.page("tag-b", tags=["shared-tag"], visibility="private")
        kc.run(self.ws, now=NOW + dt.timedelta(hours=2))
        self.assertFalse(schema.exists() and "shared-tag" in schema.read_text())
        self.assertNotIn("hold", self.ledger())

    def test_duplicate_keep_is_pinned_and_described(self):
        self.index(["z-dup"])
        self.page("a-dup", LONG)
        kept = self.page("z-dup", LONG)
        self.run_curate()
        row = next(r for r in self.ledger()["proposals"].values() if r["kind"] == "duplicate_body")
        self.assertEqual(row["keep"], "wiki:atom/z-dup.md")         # index に載っている方を残す
        note = next(t for n, t in self.notes().items() if n.startswith("duplicate_body"))
        self.assertIn("- 残すページ: [[llm-wiki/atom/z-dup|z-dup]]", note)
        self.assertIn('+merged_into: "[[atom/z-dup]]"', note)
        summary = (self.wiki / "curate/まとめ.md").read_text()
        self.assertIn("残す: atom/z-dup.md", summary)
        self.check_summary("全部承認する")
        self.run_curate()
        self.assertIn('merged_into: "[[atom/z-dup]]"', (self.wiki / "atom/a-dup.md").read_text())
        self.assertNotIn("merged_into", kept.read_text())

    def test_private_pages_are_not_orphans(self):
        (self.wiki / "private/atom").mkdir(parents=True)
        for n in range(3):
            self.page(f"hidden-{n}", folder="private/atom")
        self.run_curate()
        self.assertNotIn("orphan", self.kinds("private"))
        self.assertNotIn("orphan", [r["kind"] for r in self.ledger()["proposals"].values()])

    def test_legacy_open_auto_rows_wait_for_approval(self):
        self.page("legacy")
        self.index(["ok-page", "legacy"])
        self.run_curate()
        self.index(["ok-page"])
        page = kc.scan_pages(self.wiki, [])["wiki:atom/legacy.md"]
        key = kc.proposal_key("orphan", [page])
        ledger = self.ledger()
        ledger["proposals"][key] = {"kind": "orphan", "state": "open", "visibility": "public",
                                    "targets": [["wiki:atom/legacy.md", page["version"]]],
                                    "note": kc.note_path(key, "orphan", "public"), "note_hash": "",
                                    "created_at": NOW.isoformat(), "closed_at": ""}
        kc.save_ledger(self.ws, ledger)
        self.assertEqual(self.ledger()["proposals"][key]["tier"], "bulk")
        self.run_curate()
        self.assertNotIn("legacy", (self.wiki / "index.md").read_text())   # 承認なしに反映しない
        self.check_summary("全部承認する")
        self.run_curate()
        self.assertIn("- [[legacy]]", (self.wiki / "index.md").read_text())

    def test_failed_auto_apply_is_retried_not_expired(self):
        self.page("retry-me")
        original = kc.posts._atomic_write

        def fail_index(path, data):
            if path.name == "index.md":
                raise OSError("busy")
            original(path, data)

        with unittest.mock.patch.object(kc.posts, "_atomic_write", side_effect=fail_index):
            result = self.run_curate()
        self.assertIn("failed", result["warnings"])
        row, = [r for r in self.ledger()["proposals"].values() if r["kind"] == "orphan"]
        self.assertEqual((row["state"], row["tier"]), ("open", "auto"))
        self.assertIn("OSError", row["error"])
        result = kc.run(self.ws, now=NOW + dt.timedelta(days=kc.EXPIRE_DAYS + 1))
        self.assertEqual(result["expired"], 0)
        self.assertIn("- [[retry-me]]", (self.wiki / "index.md").read_text())

    def test_incomplete_scan_keeps_shared_summary_reversible(self):
        self.pending_page()
        self.run_curate()
        summary = self.wiki / "curate/まとめ.md"
        original = summary.read_bytes()
        bad = self.memory("mem-bad", "壊れた記憶")
        bad.write_bytes(b"\xff")
        with unittest.mock.patch.object(kc, "save_ledger", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.run_curate()
        self.assertEqual(summary.read_bytes(), original)           # 台帳を保存できなければ戻る
        self.run_curate()
        self.assertTrue(summary.exists())                          # 消さずに安全な内容へ書き換える
        self.assertNotIn("orphan", summary.read_text())

    def crash_after_write(self):
        original = kc.save_ledger

        def save(hub, ledger):
            if "journal" not in ledger:
                raise KeyboardInterrupt        # 書いた後、台帳を保存する前に止まる（後始末なし）
            original(hub, ledger)

        with unittest.mock.patch.object(kc, "save_ledger", side_effect=save):
            with self.assertRaises(KeyboardInterrupt):
                self.run_curate()

    def test_journal_reverts_unrecorded_writes(self):
        self.page("crash-page")
        self.crash_after_write()
        self.assertIn("- [[crash-page]]", (self.wiki / "index.md").read_text())
        self.assertTrue(json.loads(kc.layout.at(self.ws, kc.LEDGER).read_text())["journal"])
        result = kc.run(self.ws, now=NOW + dt.timedelta(hours=1))
        self.assertFalse(result["hold"])
        self.assertEqual((self.wiki / "index.md").read_text().count("- [[crash-page]]"), 1)
        ledger = self.ledger()
        self.assertNotIn("journal", ledger)
        self.assertEqual([e["kind"] for e in ledger["applied"].values()], ["orphan"])

    def test_journal_conflict_holds_without_touching_file(self):
        self.page("crash-page")
        self.crash_after_write()
        index = self.wiki / "index.md"
        index.write_text(index.read_text() + "手編集\n")
        edited = index.read_bytes()
        result = kc.run(self.ws, now=NOW + dt.timedelta(hours=1))
        self.assertEqual(result["hold"], "journal")
        self.assertEqual(index.read_bytes(), edited)
        self.assertEqual(self.ledger()["hold"]["reason"], "journal")

    def test_journal_conflict_is_kept_until_resolved_and_audited_on_private(self):
        # 反映後に停止 → index に手書き追記 → 再開で保留。競合した意図は台帳に残す。
        self.page("crash-page")
        self.crash_after_write()
        index = self.wiki / "index.md"
        index.write_text(index.read_text() + "手編集\n")
        result = kc.run(self.ws, now=NOW + dt.timedelta(hours=1))
        self.assertEqual(result["hold"], "journal")
        conflict, = self.ledger()["conflicts"]
        self.assertEqual(conflict["targets"][0][0], "wiki:atom/crash-page.md")
        # 保留の解除チェックだけでは競合を消さない（解除済みの印を付けて監査に残す）。
        self.check_summary(kc.RELEASE)
        result = kc.run(self.ws, now=NOW + dt.timedelta(hours=2))
        self.assertTrue(result.get("released"))
        self.assertNotIn("hold", self.ledger())
        conflict, = self.ledger()["conflicts"]
        self.assertTrue(conflict["accepted_at"])
        # その後に非共有化すると、手の入った index は自動で書き換えず保留にする。
        self.page("crash-page", visibility="private")
        result = kc.run(self.ws, now=NOW + dt.timedelta(hours=3))
        self.assertEqual(result["hold"], "retract")
        self.assertEqual(self.ledger()["hold"]["reason"], "retract")
        self.assertIn("手編集", index.read_text())
        # 人が行を消したら競合を片付ける。
        index.write_text(index.read_text().replace("- [[crash-page]]\n", ""))
        kc.run(self.ws, now=NOW + dt.timedelta(hours=4))
        self.assertNotIn("conflicts", self.ledger())

    def test_journal_conflict_resolved_by_reverting_by_hand(self):
        self.page("crash-page")
        self.crash_after_write()
        index = self.wiki / "index.md"
        written = index.read_text()
        index.write_text(written + "手編集\n")
        kc.run(self.ws, now=NOW + dt.timedelta(hours=1))
        self.assertTrue(self.ledger()["conflicts"])
        index.write_text(written)                                    # 書いた後の版に戻した → 照合して戻す
        result = kc.run(self.ws, now=NOW + dt.timedelta(hours=2))
        self.assertNotEqual(result["hold"], "journal")
        self.assertNotIn("conflicts", self.ledger())

    def test_journal_conflict_resolved_by_reverting_crlf_index_by_hand(self):
        # Windows の write_text と同様に index を CRLF にし、書いた後の版も CRLF のまま戻す。
        index = self.wiki / "index.md"
        index.write_bytes(index.read_bytes().replace(b"\n", b"\r\n"))
        self.page("crash-page")
        self.crash_after_write()
        written = index.read_bytes()
        self.assertIn(b"- [[crash-page]]\r\n", written)
        self.assertNotIn(b"\n", written.replace(b"\r\n", b""))
        index.write_bytes(written + "手編集\r\n".encode())
        kc.run(self.ws, now=NOW + dt.timedelta(hours=1))
        self.assertTrue(self.ledger()["conflicts"])
        index.write_bytes(written)
        result = kc.run(self.ws, now=NOW + dt.timedelta(hours=2))
        self.assertNotEqual(result["hold"], "journal")
        self.assertNotIn("conflicts", self.ledger())
        restored = index.read_bytes()
        self.assertEqual(restored, written.replace(b"- [[crash-page]]\r\n", b""))

    def test_broken_note_frontmatter_is_a_warning(self):
        self.pending_page()
        self.run_curate()
        (name, _), = self.notes().items()
        (self.wiki / "curate" / name).write_text("---\nproposal: 壊れた\n本文だけ")
        self.page("next-page")
        result = self.run_curate()
        self.assertEqual(result["state"], "done")
        self.assertIn("note", result["warnings"])
        self.assertIn("- [[next-page]]", (self.wiki / "index.md").read_text())
        self.assertEqual(kc.front("---\nproposal: x\n"), {})

    def test_closed_notes_are_removed_and_history_is_pruned(self):
        path = self.pending_page()
        self.page("tiny", "短文")
        self.index(["ok-page", "orphan", "tiny"])
        self.run_curate()
        notes = {n.split("-", 1)[0]: self.wiki / "curate" / n for n in self.notes()}
        notes["short"].write_text(notes["short"].read_text().replace("curate_reject: false", "curate_reject: true")
                                  + "\n人のメモ\n")
        self.check_summary("全部承認する")
        self.run_curate()
        self.assertIn("kind: atom", path.read_text())
        self.assertFalse(notes["kind_mismatch"].exists())          # 反映した生成ノートは消す
        self.assertTrue(notes["short"].exists())                   # 人の編集があれば残す
        ledger = self.ledger()
        later = (NOW + dt.timedelta(days=kc.HISTORY_DAYS + 1)).isoformat()
        kc.prune(ledger, later)
        self.assertFalse(ledger["applied"])
        self.assertNotIn("applied", [r["state"] for r in ledger["proposals"].values()])
        # 学習の連続判定に要る直近分（直近の実行日と件数）は残す
        self.assertEqual(len(ledger["decisions"]["kind_mismatch"]), 1)
        events = [{"key": "k", "at": (NOW - dt.timedelta(days=200 - n)).isoformat(), "decision": "approve",
                   "tier": "bulk", "visibility": "public"} for n in range(10)]
        history = {"decisions": {"kind_mismatch": events}, "applied": {}, "proposals": {}, "targets": {}}
        kc.prune(history, NOW.isoformat())
        self.assertEqual(len(history["decisions"]["kind_mismatch"]), kc.GRADUATE_DAYS)

    def test_merge_goes_outside_digest_block(self):
        (self.wiki / "private/atom").mkdir(parents=True)
        body = "\n".join([LONG, kc.kd.BEGIN, "# digest", "digest が書いた節", kc.kd.END])
        private = self.page("secret-name", body, folder="private/atom", kind="atom")
        self.memory("mem-hidden", "secret-name")
        self.run_curate()
        self.check_summary("全部承認する", private=True)
        self.run_curate()
        text = private.read_text()
        block = text[text.index(kc.kd.BEGIN):text.index(kc.kd.END)]
        self.assertNotIn("切り出せる一般的な知識", block)
        merged = text[text.index(kc.CURATE_BEGIN):text.index(kc.CURATE_END)]
        self.assertIn("切り出せる一般的な知識", merged)

    def test_frontmatter_reader(self):
        meta, body = kc.parse_front("---\ntitle: \"題\"\ntags: [a, 'b']\naliases:\n  - x\nltm:\n  importance: high  # 注\n---\n本文")
        self.assertEqual(meta, {"title": "題", "tags": ["a", "b"], "aliases": ["x"], "ltm": {"importance": "high"}})
        self.assertEqual(body, "本文")
        self.assertIsNone(kc.parse_front("---\ntitle: x\n本文"))

    def test_doctor_lines_show_hold_and_open_warnings_without_names(self):
        self.assertEqual(kc.doctor_lines(self.ws), [])   # 台帳が無ければ何も出さない
        row = {"layer": "wiki", "last_seen": "2026-12-26T03:00:00+09:00", "resolved_at": ""}
        ledger = {"version": kc.VERSION, "targets": {}, "proposals": {}, "warnings": {
            kc.warning_id("invalid", "wiki:atom/秘密の題.md"):
                dict(row, kind="invalid", count=2, first_seen="2026-12-20T03:00:00+09:00"),
            kc.warning_id("unreadable", "wiki:atom/別の題.md"):
                dict(row, kind="unreadable", count=1, first_seen="2026-12-24T03:00:00+09:00"),
            kc.warning_id("invalid", "wiki:atom/解消済み.md"):
                dict(row, kind="invalid", count=1, first_seen="2026-12-01T03:00:00+09:00",
                     resolved_at="2026-12-02T03:00:00+09:00"),
        }, "hold": kc.hold_record("leak", "2026-12-25T03:30:00+09:00")}
        kc.save_ledger(self.ws, ledger)
        # 無効化されていても、台帳に保留が残っていれば出す。Today には未解消の警告だけを出す。
        (self.ws / ".goalie/config/goalie.json").write_text(json.dumps({"knowledge_curate": {"enabled": False}}),
                                                            encoding="utf-8")
        lines = kc.doctor_lines(self.ws)
        self.assertEqual(len(lines), 2)
        self.assertIn(kc.HOLD_LABELS["leak"], lines[0])
        self.assertIn("開始 2026-12-25T03:30:00+09:00", lines[0])
        self.assertIn("未解消の警告 2 種・計 3 件（最古 2026-12-20T03:00:00+09:00）", lines[1])
        text = "\n".join(lines)
        for secret in ("秘密の題", "別の題", "atom", str(self.ws), str(self.vault)):
            self.assertNotIn(secret, text)
        counts, warnings = kc.today_status(self.ws)
        self.assertEqual(counts, {})
        self.assertEqual(len(warnings), 2)
        self.assertNotIn(kc.warning_id("invalid", "wiki:atom/解消済み.md"), str(warnings))

        ledger.pop("hold")
        for value in ledger["warnings"].values():
            value["resolved_at"] = "2026-12-26T03:00:00+09:00"
        kc.save_ledger(self.ws, ledger)
        self.assertEqual(kc.doctor_lines(self.ws), [])

        kc.layout.at(self.ws, kc.LEDGER).write_text("{", encoding="utf-8")
        [line] = kc.doctor_lines(self.ws)
        self.assertTrue(line.startswith("警告 ナレッジの整理 — 台帳を読めません"))
        self.assertNotIn(str(self.ws), line)


if __name__ == "__main__":
    unittest.main()
