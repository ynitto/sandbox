from pathlib import Path
import json
import os
from unittest.mock import patch
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

GOALIE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(GOALIE))
import goalie
import posts
import posts_fixtures as fixtures
import runner
import request_ops
import stages
import today_pilot as tp

NOW = datetime(2026, 12, 21, 0, 0, tzinfo=timezone.utc)


class TodayPilot(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.hub = self.root / "hub"
        self.inbox = self.root / "inbox"
        self.inbox.mkdir()
        self.vault = self.root / "vault"
        self.vault.mkdir()
        self.conf = self.hub / stages.CONFIG
        self.config = {"today_pilot": {"enabled": True, "private_hub": True,
                   "sources": ["teams"], "prepare_candidates": True, "write_vault": True, "copilot_dispatch": True},
                       "posts": {"public": [str(self.inbox.resolve())], "private": [],
                                  "sources": dict(fixtures.SHARED_SOURCES)}}
        tp.write_json(self.conf, self.config)
        tp.write_json(self.hub / ".goalie/obsidian.json", {"vault": str(self.vault)})
        self.p = tp.Pilot(self.hub, NOW)
        self.note = self.vault / "agent" / tp.NOTE

    def post(self, body="CSVの空欄が欠ける。調べてください。", source="teams", *, ref="test", url="", **fields):
        return fixtures.post_file(self.inbox, f"{source}/{quote(ref, safe='')}.md", id=ref, body=body, source=source,
                                  title="CSV", status="open", url=url, **fields)

    def test_initial_history_then_three_weeks_offline_late_and_repeat(self):
        def add(ref, **fields):
            return fixtures.post_file(self.inbox, f"{ref}.md", id=ref, posted_at="2026-10-29T23:00:00-07:00",
                                      title=ref, **fields)
        old = add("old")
        self.assertEqual(self.p.prepare()["state"], "no_new_items")
        self.p = tp.Pilot(self.hub, NOW + timedelta(days=21))
        add("late")   # 後から足された過去分は、点検済みの範囲でも候補にしない
        self.assertEqual(self.p.prepare()["state"], "no_new_items")
        fixtures.revise(old, old.read_text(encoding="utf-8").replace("本文です", "追記しました"))
        self.p.prepare()
        self.assertEqual([s["title"] for s in tp.read_json(self.p.pending)["snapshot"]], ["old"])

    def install_legacy_catalog(self):
        self.p.catalog.parent.mkdir(parents=True, exist_ok=True)
        self.p.catalog.write_bytes((Path(__file__).parent / "fixtures/a47fc404/catalog.json").read_bytes())

    def install_1474_history(self):
        self.install_legacy_catalog()
        fixtures.post_file(self.inbox, "seen.md", id="seen", title="seen",
                           updated_at=NOW.isoformat(), posted_at=NOW.isoformat())
        fixtures.post_file(self.inbox, "late.md", id="late", title="late",
                           posted_at="2026-10-29T23:00:00-07:00")
        with self.p.state()._transaction() as db:
            for sql in (Path(__file__).parent / "fixtures/7ea3c84/state.sql").read_text().splitlines():
                db.execute(sql)
            self.assertEqual(dict(db.execute("SELECT * FROM reviewed_items")), self.p._catalog()["revisions"])
            [late] = db.execute("SELECT source_id FROM initial_items")
            self.assertNotIn(late[0], self.p._catalog()["revisions"])
            return late[0]

    def test_a47fc404_then_7ea3c84_then_recheck_late(self):
        late = self.install_1474_history()
        fixtures.post_file(self.inbox, "old.md", id="old", scope="new", posted_at="2026-10-29T23:00:00-07:00")
        with patch("sys.stderr") as stderr:
            result = self.p.prepare()
        self.assertEqual(result["state"], "prepared")
        [item] = tp.read_json(self.p.pending)["snapshot"]
        self.assertEqual((item["title"], item["source_id"]), ("late", late))
        self.assertIn("初回履歴", str(stderr.write.call_args_list))
        self.p.collect(json.dumps({"work_id": result["batch_id"], "proposals": []}))
        with patch("sys.stderr") as stderr:
            self.assertEqual(tp.Pilot(self.hub, NOW).prepare()["state"], "no_new_items")
        self.assertNotIn("初回履歴", str(stderr.write.call_args_list))

    def install_partial_legacy(self, *, already_migrated=False):
        source = Path(__file__).parent / "fixtures/a47fc404-partial"
        self.p.catalog.parent.mkdir(parents=True, exist_ok=True)
        self.p.catalog.write_bytes((source / "catalog.json").read_bytes())
        for ref in ("a", "b"):
            fixtures.post_file(self.inbox, f"{ref}.md", id=ref, title=ref, scope=ref.upper(),
                               posted_at=NOW.isoformat(), updated_at=NOW.isoformat())
        fixtures.post_file(self.inbox, "lateB.md", id="lateB", title="lateB", scope="B",
                           posted_at="2026-10-29T23:00:00-07:00", updated_at=NOW.isoformat())
        if already_migrated:
            with self.p.state()._transaction() as db:
                for statement in (source / "state-after-1481.sql").read_text().splitlines():
                    if statement.strip():
                        db.execute(statement)

    def test_partial_legacy_scope_recovers_after_missing_original_returns(self):
        self.install_partial_legacy()
        b = self.inbox / "b.md"
        missing = self.root / "missing-b.md"
        b.rename(missing)
        with patch("sys.stderr") as stderr:
            self.assertEqual(self.p.prepare()["state"], "no_new_items")
        self.assertIn("未照合の投稿 1 件", str(stderr.write.call_args_list))
        with self.p.state()._transaction(write=False) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM legacy_scope_unmatched").fetchone()[0], 1)
        with patch("sys.stderr") as stderr:
            self.assertEqual(tp.Pilot(self.hub, NOW).prepare()["state"], "no_new_items")
        self.assertNotIn("未照合", str(stderr.write.call_args_list))
        missing.rename(b)
        pilot = tp.Pilot(self.hub, NOW)
        result = pilot.prepare()
        self.assertEqual(result["state"], "prepared")
        self.assertEqual([s["title"] for s in tp.read_json(pilot.pending)["snapshot"]], ["lateB"])
        pilot.collect(json.dumps({"work_id": result["batch_id"], "proposals": []}))
        self.assertEqual(tp.Pilot(self.hub, NOW).prepare()["state"], "no_new_items")
        with pilot.state()._transaction(write=False) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM legacy_scope_unmatched").fetchone()[0], 0)

    def test_partial_legacy_scope_recovers_after_sync_and_other_collect(self):
        self.install_partial_legacy()
        b = self.inbox / "b.md"
        missing = self.root / "missing-b.md"
        b.rename(missing)
        # C is really new. A fresh message in C rotates the catalog before B returns.
        fixtures.post_file(self.inbox, "oldC.md", id="oldC", title="oldC", scope="C",
                           posted_at="2026-10-01T00:00:00Z")
        fixtures.post_file(self.inbox, "freshC.md", id="freshC", title="freshC", scope="C",
                           posted_at=NOW.isoformat())
        with patch("sys.stderr") as stderr:
            result = self.p.prepare()
        self.assertEqual([s["title"] for s in tp.read_json(self.p.pending)["snapshot"]], ["freshC"])
        self.assertIn("未照合", str(stderr.write.call_args_list))
        self.p.collect(json.dumps({"work_id": result["batch_id"], "proposals": []}))
        self.assertEqual(tp.Pilot(self.hub, NOW).prepare()["state"], "no_new_items")
        missing.rename(b)
        # Source disabled while the original comes back: no release until enabled.
        self.config["today_pilot"]["sources"] = ["mail"]
        tp.write_json(self.conf, self.config)
        self.assertEqual(tp.Pilot(self.hub, NOW).prepare()["state"], "no_new_items")
        self.config["today_pilot"]["sources"] = ["teams"]
        tp.write_json(self.conf, self.config)
        pilot = tp.Pilot(self.hub, NOW)
        result = pilot.prepare()
        self.assertEqual(result["state"], "prepared")
        self.assertEqual([s["title"] for s in tp.read_json(pilot.pending)["snapshot"]], ["lateB"])
        pilot.collect(json.dumps({"work_id": result["batch_id"], "proposals": []}))
        self.assertEqual(tp.Pilot(self.hub, NOW).prepare()["state"], "no_new_items")

    def test_partial_legacy_recovers_already_misclassified_scope(self):
        self.install_partial_legacy(already_migrated=True)
        result = self.p.prepare()
        self.assertEqual(result["state"], "prepared")
        self.assertEqual([s["title"] for s in tp.read_json(self.p.pending)["snapshot"]], ["lateB"])
        self.p.collect(json.dumps({"work_id": result["batch_id"], "proposals": []}))
        self.assertEqual(tp.Pilot(self.hub, NOW).prepare()["state"], "no_new_items")

    def test_recheck_includes_regular_old_history_once_with_counts(self):
        fixtures.post_file(self.inbox, "old.md", id="old", title="old",
                           posted_at="2026-09-01T00:00:00Z")
        self.install_1474_history()
        # 遅着の前から同じ範囲にあった通常の初回履歴も旧台帳に残っている。
        [old] = [item for item in self.p._items(excerpts=True) if item["title"] == "old"]
        with self.p.state()._transaction() as db:
            db.execute("INSERT INTO initial_items VALUES (?, ?)",
                       (tp.candidates.source_key(old), old["scan_revision"]))
        with patch("sys.stderr") as stderr:
            result = self.p.prepare()
        self.assertIn("1 範囲の未確認の初回履歴 2 件", str(stderr.write.call_args_list))
        self.assertCountEqual([s["title"] for s in tp.read_json(self.p.pending)["snapshot"]], ["old", "late"])
        self.p.collect(json.dumps({"work_id": result["batch_id"], "proposals": []}))
        with patch("sys.stderr") as stderr:
            self.assertEqual(self.p.prepare()["state"], "no_new_items")
        self.assertNotIn("初回履歴", str(stderr.write.call_args_list))

    def test_recheck_keeps_late_once_on_prepare_before_collect(self):
        late = self.install_1474_history()
        with patch("sys.stderr") as stderr:
            self.assertEqual(self.p.prepare()["state"], "prepared")
        self.assertIn("1 範囲の未確認の初回履歴 1 件", str(stderr.write.call_args_list))
        for _ in range(2):
            pilot = tp.Pilot(self.hub, NOW)
            with patch("sys.stderr") as stderr:
                result = pilot.prepare()
            self.assertNotIn("初回履歴", str(stderr.write.call_args_list))
            [item] = tp.read_json(pilot.pending)["snapshot"]
            self.assertEqual(item["source_id"], late)
        pilot.collect(json.dumps({"work_id": result["batch_id"], "proposals": []}))
        self.assertEqual(pilot.prepare()["state"], "no_new_items")

    def check_recheck_after_sync(self, missing):
        late = self.install_1474_history()
        path = self.inbox / missing
        path.rename(self.root / missing)
        with patch("sys.stderr") as stderr:
            self.assertEqual(self.p.prepare()["state"], "no_new_items")
        self.assertNotIn("初回履歴", str(stderr.write.call_args_list))
        (self.root / missing).rename(path)
        with patch("sys.stderr") as stderr:
            self.assertEqual(tp.Pilot(self.hub, NOW).prepare()["state"], "prepared")
        self.assertIn("1 範囲の未確認の初回履歴 1 件", str(stderr.write.call_args_list))
        self.assertEqual(list(tp.candidates.revisions(tp.read_json(self.p.pending)["snapshot"])), [late])

    def test_recheck_after_seen_returns(self):
        self.check_recheck_after_sync("seen.md")

    def test_recheck_after_late_returns(self):
        # 更新後に初めて届いた古い投稿は過去分として扱い、再点検の対象にしない。
        self.install_1474_history()
        path = self.inbox / "late.md"
        path.rename(self.root / "late.md")
        self.assertEqual(self.p.prepare()["state"], "no_new_items")
        (self.root / "late.md").rename(path)
        self.assertEqual(tp.Pilot(self.hub, NOW).prepare()["state"], "no_new_items")

    def test_1474_recheck_waits_for_enabled_source_after_sqlite_migration(self):
        late = self.install_1474_history()
        self.config["today_pilot"]["sources"] = ["mail"]
        tp.write_json(self.conf, self.config)
        with patch("sys.stderr") as stderr:
            self.assertEqual(tp.Pilot(self.hub, NOW).prepare()["state"], "no_new_items")
        self.assertNotIn("初回履歴", str(stderr.write.call_args_list))
        self.config["today_pilot"]["sources"] = ["teams"]
        tp.write_json(self.conf, self.config)
        with patch("sys.stderr") as stderr:
            self.assertEqual(tp.Pilot(self.hub, NOW).prepare()["state"], "prepared")
        self.assertIn("1 範囲の未確認の初回履歴 1 件", str(stderr.write.call_args_list))
        self.assertEqual(list(tp.candidates.revisions(tp.read_json(self.p.pending)["snapshot"])), [late])

    def test_recheck_keeps_new_scope_history_after_review(self):
        self.install_1474_history()
        fixtures.post_file(self.inbox, "old.md", id="old", scope="new", posted_at="2026-10-29T23:00:00-07:00")
        fixtures.post_file(self.inbox, "fresh.md", id="fresh", scope="new", posted_at=NOW.isoformat())
        with patch("sys.stderr"):
            result = self.p.prepare()
        self.assertEqual(len(tp.read_json(self.p.pending)["snapshot"]), 2)
        self.p.collect(json.dumps({"work_id": result["batch_id"], "proposals": []}))
        self.assertEqual(self.p.prepare()["state"], "no_new_items")

    def check_handled_history(self, status):
        late = self.install_1474_history()
        state = self.p.state()
        cat = self.p._catalog()
        row = {"candidate_id": "prior", "schema_version": 1, "kind": "investigate",
               "prompt": "調べてください", "source_ids": [late],
               "source_revisions": {late: self.p._current()[late]["content_hash"]}}
        version = row["version"] = tp.prompt_version(row)
        cat["rows"]["prior"] = row
        state.observe("prior", version, True, True)
        if status == "dismissed":
            state.dismiss("prior", version)
        else:
            job = state.approve("prior", version, "investigate", row["prompt"])
            if status == "published":
                state.start(job.job_id)
                state.publish(job.job_id, "結果")
        tp.write_json(self.p.catalog, cat)
        with patch("sys.stderr") as stderr:
            self.assertEqual(self.p.prepare()["state"], "no_new_items")
            self.assertEqual(self.p.prepare()["state"], "no_new_items")
        self.assertNotIn("初回履歴", str(stderr.write.call_args_list))

    def test_recheck_skips_dismissed(self):
        self.check_handled_history("dismissed")

    def test_recheck_skips_approved(self):
        self.check_handled_history("queued")

    def test_recheck_skips_published(self):
        self.check_handled_history("published")

    def test_1474_recheck_skips_reviewed_history(self):
        self.install_1474_history()
        with self.p.state()._transaction() as db:
            db.execute("INSERT INTO reviewed_items SELECT * FROM initial_items")
        with patch("sys.stderr") as stderr:
            self.assertEqual(self.p.prepare()["state"], "no_new_items")
        self.assertNotIn("初回履歴", str(stderr.write.call_args_list))

    def test_overflow_waits_for_next_batch_and_unknown_contract_is_held(self):
        for ref in range(6):
            self.post(ref=str(ref))
        batch = self.p.prepare()["batch_id"]
        data = tp.read_json(self.p.pending)
        self.assertEqual(len(data["snapshot"]), 5)
        reply = json.dumps({"work_id": batch, "proposals": []})
        tp.write_json(self.p.pending, dict(data, contract=3))
        with self.assertRaises(ValueError):
            self.p.collect(reply)
        tp.write_json(self.p.pending, data)
        self.p.collect(reply)
        self.p.prepare()
        [last] = tp.read_json(self.p.pending)["snapshot"]
        self.assertNotIn(last, data["snapshot"])

    def test_missing_then_returned_revision_is_not_reprocessed(self):
        path = self.post()
        first = self.p.prepare()["batch_id"]
        self.p.collect(json.dumps({"work_id": first, "proposals": []}))
        parked = self.root / "offline"
        path.rename(parked)
        self.post(ref="second")
        second = self.p.prepare()["batch_id"]
        self.p.collect(json.dumps({"work_id": second, "proposals": []}))
        parked.rename(path)
        self.assertEqual(self.p.prepare()["state"], "no_new_items")

    def test_discovery_reply_suppresses_only_matching_reply(self):
        self.post()
        [item] = posts.scan(self.hub)
        evidence = [dict(kind="post_unanswered", locations=[item["identity"]], content_hash=item["content_hash"])]
        with patch.object(goalie, "proposal_queue", return_value=[dict(evidence=evidence)]):
            bid = self.p.prepare()["batch_id"]
            sid = tp.read_json(self.p.pending)["snapshot"][0]["source_id"]
            proposals = [dict(kind=k, summary="確認", source_ids=[sid]) for k in ("reply", "investigate")]
            self.p.collect(json.dumps({"work_id": bid, "proposals": proposals}))
        [row] = self.p._catalog()["rows"].values()
        self.assertEqual(row["kind"], "investigate")

    def test_unreadable_criteria_hold_only_dependent_work_and_resume(self):
        import criteria
        from test_criteria import CARD
        goalie.init_workspace(self.hub, "テスト", NOW.timestamp())
        ident = criteria.add(self.hub, CARD.replace("社外への返信", "CSV 空欄の扱い"))
        criteria.decide(self.hub, ident, "approved", "本人", "本人", NOW.isoformat())
        row = self.candidate()
        self.assertIn(ident, row["criteria"])
        self.proof(row)
        job = self.p.approve(row["candidate_id"], row["version"])
        ledger = criteria.ledger_path(self.hub)
        original = ledger.read_bytes()
        ledger.write_text("{interrupted", encoding="utf-8")
        self.post(ref="unrelated")
        self.p.prepare()
        self.p.collect(self.proposals())
        rows = self.p._catalog()["rows"]
        self.assertIn(row["candidate_id"], rows)
        [other] = [r for r in rows.values() if r["candidate_id"] != row["candidate_id"]]
        self.assertNotIn("criteria", other)
        self.p.check_source(other["candidate_id"], other["version"], "open")
        second = self.p.approve(other["candidate_id"], other["version"])
        self.p.sync(project=True)
        self.assertEqual(self.p.state().get(job.job_id).status, "queued")
        self.assertEqual(self.p.state().get(second.job_id).status, "running")
        self.assertNotIn("自分で確かめてから送る", self.note.read_text(encoding="utf-8"))
        ledger.write_bytes(original)
        self.p.sync(project=True)
        self.assertEqual(self.p.state().get(job.job_id).status, "running")

    def test_approved_public_criterion_is_pinned_and_rechecked(self):
        import criteria
        from test_criteria import CARD
        goalie.init_workspace(self.hub, "テスト", NOW.timestamp())
        card = CARD.replace("社外への返信", "CSV 空欄の扱い")
        ident = criteria.add(self.hub, card)
        criteria.decide(self.hub, ident, "approved", "本人", "本人", NOW.isoformat())
        row = self.candidate()
        self.assertIn("判断: 自分で確かめてから送る", row["prompt"])
        self.assertIn("例外:", row["prompt"])
        self.proof(row)
        self.assertTrue(self.p._source_status(row).eligible("investigate"))
        job = self.p.approve(row["candidate_id"], row["version"])
        criteria.decide(self.hub, ident, "retired", "取消", "本人", NOW.isoformat())
        self.assertFalse(self.p._source_status(row).eligible("investigate"))
        self.assertNotIn("自分で確かめてから送る", self.p.render())
        self.assertEqual(self.p.state().get(job.job_id).status, "cancelled")
        with self.assertRaises(ValueError):
            self.p.approve(row["candidate_id"], row["version"])

    def test_retired_guidance_on_unapproved_offer_requires_fresh_review(self):
        import criteria
        from test_criteria import CARD
        goalie.init_workspace(self.hub, "テスト", NOW.timestamp())
        ident = criteria.add(self.hub, CARD.replace("社外への返信", "CSV 空欄の扱い"))
        criteria.decide(self.hub, ident, "approved", "本人", "本人", NOW.isoformat())
        row = self.candidate()
        self.proof(row)
        criteria.decide(self.hub, ident, "retired", "取消", "本人", NOW.isoformat())
        self.assertEqual(self.p.prepare()["state"], "prepared")
        self.p.collect(self.proposals())
        [new] = self.p._catalog()["rows"].values()
        self.assertNotEqual(row["version"], new["version"])
        self.assertNotIn("自分で確かめてから送る", new["prompt"])
        self.assertFalse(self.p._source_status(new).eligible(new["kind"]))

    def test_retired_guidance_survives_candidate_cap(self):
        import criteria
        from test_criteria import CARD
        goalie.init_workspace(self.hub, "テスト", NOW.timestamp())
        ident = criteria.add(self.hub, CARD.replace("社外への返信", "CSV 空欄の扱い"))
        criteria.decide(self.hub, ident, "approved", "本人", "本人", NOW.isoformat())
        row = self.candidate()
        self.proof(row)
        criteria.decide(self.hub, ident, "retired", "取消", "本人", NOW.isoformat())
        with self.assertRaises(ValueError):
            self.p.approve(row["candidate_id"], row["version"])
        for i in range(5):
            fixtures.post_file(self.inbox, f"due{i}.md", id=f"due{i}", title=f"due{i}",
                               posted_at="2026-12-18T09:00:00+09:00", due_at="2026-12-20",
                               assignee="self")
        batch = self.p.prepare()["batch_id"]
        self.assertEqual([s["title"] for s in tp.read_json(self.p.pending)["snapshot"]],
                         [f"due{i}" for i in range(5)])
        self.p.collect(json.dumps({"work_id": batch, "proposals": []}))
        self.assertIn(row["candidate_id"], self.p._catalog()["rows"])
        nxt = self.p.prepare()
        self.assertEqual(nxt["state"], "prepared")
        self.assertEqual([s["title"] for s in tp.read_json(self.p.pending)["snapshot"]], ["CSV"])
        self.p.collect(json.dumps({"work_id": nxt["batch_id"], "proposals": []}))
        self.assertEqual(self.p._catalog()["rows"], {})
        self.assertEqual(self.p.prepare()["state"], "no_new_items")

    def test_upgrade_from_legacy_catalog_accepts_late_posts(self):
        import sqlite3
        fixtures.post_file(self.inbox, "old.md", id="old", title="old",
                           posted_at="2026-12-19T09:00:00+09:00")
        batch = self.p.prepare()["batch_id"]
        self.p.collect(json.dumps({"work_id": batch, "proposals": []}))
        db = sqlite3.connect(self.p.db)
        for table in ("initial_scopes", "initial_items", "reviewed_items"):
            db.execute(f"DROP TABLE IF EXISTS {table}")
        db.commit()
        db.close()
        fixtures.post_file(self.inbox, "late.md", id="late", title="late",
                           posted_at="2026-10-29T23:00:00-07:00")
        upgraded = tp.Pilot(self.hub, NOW)
        prepared = upgraded.prepare()
        self.assertEqual(prepared["state"], "prepared")
        self.assertEqual([s["title"] for s in tp.read_json(upgraded.pending)["snapshot"]], ["late"])

    def test_first_scan_keeps_old_commitments_and_prioritises_due(self):
        for ref, fields in [("ordinary", {}), ("mine", {"assignee": "self"}), ("due", {"due_at": "2026-12-20"}), ("expired", {"due_at": "2026-11-01"})]:
            fixtures.post_file(self.inbox, f"{ref}.md", id=ref, title=ref,
                               posted_at="2026-10-01T09:00:00+09:00", **fields)
        self.p.prepare()
        self.assertEqual([s["title"] for s in tp.read_json(self.p.pending)["snapshot"]], ["due", "mine"])

    def test_free_instructions_only_accepted_for_inflight_legacy_batch(self):
        self.post()
        batch = self.p.prepare()["batch_id"]
        data = tp.read_json(self.p.pending)
        ref = data["snapshot"][0]["source_id"]
        legacy = json.dumps({"work_id": batch, "proposals": [
            dict(kind="reply", title="CSV", summary="回答", prompt="legacy", source_ids=[ref])]})
        with self.assertRaises(ValueError):
            self.p.collect(legacy)
        data.pop("contract")
        tp.write_json(self.p.pending, data)
        self.assertEqual(self.p.collect(legacy)["count"], 1)
        self.assertEqual(next(iter(self.p._catalog()["rows"].values()))["prompt"], "legacy")

    def test_missing_sibling_holds_batch_and_preserves_published_result(self):
        fixtures.post_file(self.inbox, "a.md", id="a", title="A", thread_id="T")
        sibling = fixtures.post_file(self.inbox, "b.md", id="b", title="B", thread_id="T")
        batch = self.p.prepare()["batch_id"]
        ref = next(r["source_id"] for r in tp.read_json(self.p.pending)["snapshot"] if r["title"] == "A")
        parked = sibling.rename(self.root / "offline")
        self.assertEqual(self.p.prepare()["state"], "held")
        parked.rename(sibling)
        self.p.collect(json.dumps({"work_id": batch, "proposals": [
            dict(kind="investigate", summary="調査", source_ids=[ref])]}))
        row, = self.p._catalog()["rows"].values()
        self.proof(row)
        job = self.p.approve(row["candidate_id"], row["version"])
        self.p.start(job.job_id)
        self.p.finish(job.job_id, "調査の結論")
        sibling.rename(parked)
        restart = tp.Pilot(self.hub, NOW)
        self.assertNotIn("調査の結論", restart.render())
        self.assertEqual(restart.state().get(job.job_id).status, "published")
        self.post(ref="unrelated")
        another = restart.prepare()["batch_id"]
        restart.collect(json.dumps({"work_id": another, "proposals": []}))
        self.assertEqual(restart.state().get(job.job_id).status, "published")
        parked.rename(sibling)
        self.assertIn("調査の結論", restart.render())
        self.assertEqual(restart.prepare()["state"], "no_new_items")
        sibling.rename(parked)
        fixtures.post_file(self.inbox, "c.md", id="c", thread_id="T")
        restart.render()
        self.assertEqual(restart.state().get(job.job_id).status, "cancelled")

    def test_explicit_sibling_deletion_without_thread_id_retires_approval(self):
        fixtures.post_file(self.inbox, "a.md", id="a", title="A", thread_id="T")
        fixtures.post_file(self.inbox, "b.md", id="b", title="B", thread_id="T")
        batch = self.p.prepare()["batch_id"]
        ref = next(r["source_id"] for r in tp.read_json(self.p.pending)["snapshot"] if r["title"] == "A")
        self.p.collect(json.dumps({"work_id": batch, "proposals": [
            dict(kind="reply", summary="確認", source_ids=[ref])]}))
        row, = self.p._catalog()["rows"].values()
        self.proof(row)
        job = self.p.approve(row["candidate_id"], row["version"])
        fixtures.post_file(self.inbox, "b.md", id="b", deleted=True)
        self.p.render()
        self.assertEqual(self.p.state().get(job.job_id).status, "cancelled")

    def test_unknown_execution_keeps_reply_reserved(self):
        row = self.candidate("reply")
        self.proof(row)
        job = self.p.approve(row["candidate_id"], row["version"])
        self.p.state().stop(job.job_id, "execution_unknown")
        with posts.reply_lock(self.hub):
            self.assertTrue(tp.owns_reply(self.hub, row["reply_key"]))

    def test_thread_activity_rechecks_approval_without_replaying_history(self):
        for i in range(6):
            fixtures.post_file(self.inbox, f"{i}.md", id=str(i), title=str(i), thread_id="T")
        for _ in range(2):
            batch = self.p.prepare()["batch_id"]
            self.p.collect(json.dumps({"work_id": batch, "proposals": []}))
        fixtures.post_file(self.inbox, "late.md", id="late", title="続報", thread_id="T")
        batch = self.p.prepare()["batch_id"]
        self.assertEqual([s["title"] for s in tp.read_json(self.p.pending)["snapshot"]], ["続報"])
        self.p.collect(json.dumps({"work_id": batch, "proposals": []}))
        self.assertEqual(self.p.prepare()["state"], "no_new_items")

    def test_late_thread_reply_invalidates_approval_but_not_other_scope(self):
        fixtures.post_file(self.inbox, "first.md", id="first", thread_id="T")
        batch = self.p.prepare()["batch_id"]
        ref = tp.read_json(self.p.pending)["snapshot"][0]["source_id"]
        self.p.collect(json.dumps({"work_id": batch, "proposals": [
            dict(kind="reply", summary="見積りの依頼", source_ids=[ref])]}))
        [row] = self.p._catalog()["rows"].values()
        self.proof(row)
        job = self.p.approve(row["candidate_id"], row["version"])
        fixtures.post_file(self.inbox, "other.md", id="reply", thread_id="T", scope="other")
        self.assertTrue(self.p._source_status(row).eligible("reply"))
        fixtures.post_file(self.inbox, "reply.md", id="reply", thread_id="T", body="対応済み")
        self.assertFalse(self.p._refresh(self.p.state(), row))
        self.assertEqual(self.p.state().get(job.job_id).status, "cancelled")

    def test_result_acknowledgement_requires_exact_visible_result(self):
        self.p.cfg["ui_approve"] = True
        row = self.candidate()
        self.proof(row)
        job = self.p.approve(row["candidate_id"], row["version"])
        self.p.start(job.job_id)
        self.p.finish(job.job_id, "調査の結果")
        self.p.write_note()
        key = "today_done_" + job.job_id
        value = tp.today_view.result_version(self.p.state().get(job.job_id))
        self.add_note_control(f'{key}: "{"0"*64}"')
        self.p.write_note()
        self.assertEqual(self.p.state().get(job.job_id).status, "published")
        self.add_note_control(f'{key}: "{value}"')
        self.p.write_note()
        self.assertEqual(self.p.state().get(job.job_id).status, "done")
        self.assertNotIn("調査の結果", self.note.read_text(encoding="utf-8"))

    def test_safe_intake_warning(self):
        self.post()
        bad = fixtures.post_file(self.inbox, "hidden-path.md", id="hidden-id", title="hidden-title",
                                 body="hidden-body", visibility="private")
        first = self.p.render()
        self.assertIn("集約の警告", first)
        bad.rename(self.inbox / "renamed.md")
        self.assertEqual(first, self.p.render())
        ledger = self.hub / ".goalie/discovery/intake-versions.json"

        def records():
            return json.loads(ledger.read_text(encoding="utf-8"))["warnings"]

        [key] = records()
        self.assertEqual(first.count(key), 1)
        self.assertNotIn("hidden-", first + str(records()))
        (self.inbox / "renamed.md").unlink()
        self.assertNotIn(key, self.p.render())
        self.assertTrue(records()[key]["resolved_at"])
        fixtures.post_file(self.inbox, "again.md", id="hidden-id", visibility="private")
        self.assertIn(key, self.p.render())
        self.assertEqual(records()[key]["alerts"], 2)

    def candidate(self, kind="investigate"):
        self.post()
        batch = self.p.prepare()["batch_id"]
        data = tp.read_json(self.p.pending)
        sid = data["snapshot"][0]["source_id"]
        answer = {"work_id": batch, "proposals": [
            {"kind": kind, "summary": "空欄の扱い", "source_ids": [sid]}]}
        self.p.collect(json.dumps(answer, ensure_ascii=False))
        return next(iter(self.p._catalog()["rows"].values()))

    def proof(self, row, checked=NOW, **extra):
        tp.write_json(self.p.evidence, {"candidates": {
            row["candidate_id"]: {"kind": row["kind"], "version": row["version"],
                                  "checked_at": checked.isoformat(), "coverage_complete": True, **extra}}})

    def test_cycle6_opt_in_and_no_delta(self):
        tp.write_json(self.conf, {})
        self.assertEqual([s[0] for s in stages.slow_stages(self.hub, {})], ["knowledge_curate", "knowledge_curate_audit"])
        with self.assertRaisesRegex(ValueError, "停止中"):
            tp.Pilot(self.hub, NOW)
        self.assertFalse(self.p.path.exists())
        tp.write_json(self.conf, self.config)
        self.post(source="mail")
        self.assertEqual(self.p.prepare()["state"], "no_new_items")
        self.assertFalse(self.p.pending.exists())

    def test_partial_roots_and_linked_input(self):
        path = self.post()
        self.config["posts"]["private"] = [str(self.hub / "absent")]
        tp.write_json(self.conf, self.config)
        self.assertTrue(self.p._posts_ready())
        outside = self.inbox.with_name(self.inbox.name + "-other.md")
        path.rename(outside)
        path.symlink_to(outside)
        self.assertEqual(self.p._items(excerpts=True), [])

    def test_change_to_private_invalidates_old_approval_even_with_private_consent(self):
        row = self.candidate()
        self.proof(row)
        job = self.p.approve(row["candidate_id"], row["version"])
        self.config["posts"] = {"private": [str(self.inbox)], "allow_private_copilot": True}
        tp.write_json(self.conf, self.config)
        self.assertFalse(self.p._refresh(self.p.state(), row))
        self.assertEqual(self.p.state().get(job.job_id).status, "cancelled")

    def test_private_items_follow_the_copilot_setting(self):
        self.config["posts"] = {"private": [str(self.inbox)], "allow_private_copilot": False}
        tp.write_json(self.conf, self.config)
        self.post()
        self.assertEqual(self.p.prepare()["state"], "no_new_items")
        del self.config["posts"]["allow_private_copilot"]   # 未設定は渡さない
        tp.write_json(self.conf, self.config)
        self.assertEqual(self.p.prepare()["state"], "no_new_items")
        self.config["posts"]["allow_private_copilot"] = True
        tp.write_json(self.conf, self.config)
        row = self.candidate()
        self.assertEqual(row["visibility"], "private")
        self.proof(row)
        self.p.cfg.update(ui_approve=True, private_vault=True)
        self.p.write_note()
        self.assertIn("依頼できる案 1件", self.note.read_text(encoding="utf-8"))
        self.p.cfg["private_vault"] = False
        self.p.write_note()
        page = self.note.read_text(encoding="utf-8")
        for hidden in ("依頼できる案", "決めること 1件", row["title"], row["version"]):
            self.assertNotIn(hidden, page)

    def test_cycle6_source_links_require_exact_approved_https_host(self):
        hosts = {"teams.example"}
        self.assertEqual(tp.source_url("https://teams.example/msg/17", hosts), "https://teams.example/msg/17")
        self.assertFalse(tp.source_url("https://teams.example.invalid/msg/17", hosts))
        self.assertFalse(tp.source_url("file:///private/file", hosts))
        self.assertFalse(tp.source_url("https://name@teams.example/msg", hosts))

    def test_cycle6_batch_replay_only_published_once(self):
        self.post()
        self.post("PRIVATE OTHER", source="mail")
        batch = self.p.prepare()
        self.assertEqual(self.p.prepare()["batch_id"], batch["batch_id"])
        self.assertNotIn("PRIVATE OTHER", self.p.model_prompt())
        with self.assertRaises(ValueError):
            self.p.collect('{"work_id":"bad","proposals":[]}')
        self.assertTrue(self.p.pending.exists())
        self.p.collect(json.dumps({"work_id": batch["batch_id"], "proposals": []}))
        self.assertEqual(self.p.prepare()["state"], "no_new_items")

    def test_discarded_report_rejected_for_identical_snapshot(self):
        self.post()
        old = self.p.prepare()["batch_id"]
        self.p.discard(old)
        new = self.p.prepare()["batch_id"]
        self.assertNotEqual(old, new)
        with self.assertRaisesRegex(ValueError, "work_id"):
            self.p.collect(json.dumps({"work_id": old, "proposals": []}))
        self.assertEqual(self.p.prepare()["batch_id"], new)

    def test_collect_recovers_interruption_after_catalog_commit(self):
        self.post()
        batch = self.p.prepare()["batch_id"]
        report = json.dumps({"work_id": batch, "proposals": []})
        with patch.object(Path, "unlink", side_effect=OSError("simulated interruption")):
            with self.assertRaisesRegex(OSError, "interruption"):
                self.p.collect(report)
        with self.assertRaisesRegex(ValueError, "取り込み済み"):
            self.p.collect(report)
        self.assertEqual(self.p.prepare()["state"], "no_new_items")
        self.assertFalse(self.p.pending.exists())

    def test_candidate_freshness_does_not_borrow_other_timestamps(self):
        row = self.candidate()
        self.proof(row, checked=NOW - timedelta(minutes=21))
        proof = tp.read_json(self.p.evidence)
        proof["checked_at"] = NOW.isoformat()
        proof["candidates"]["other"] = {"checked_at": NOW.isoformat(), "coverage_complete": True}
        tp.write_json(self.p.evidence, proof)
        with self.assertRaisesRegex(ValueError, "確認が古い"):
            self.p.approve(row["candidate_id"], row["version"])

    def test_bad_evidence_replaces_previously_rendered_result_with_pending_status(self):
        row = self.candidate()
        self.proof(row)
        job = self.p.approve(row["candidate_id"], row["version"])
        self.p.start(job.job_id)
        self.p.finish(job.job_id, "今は表示可能な結果")
        self.p.write_note()
        self.assertIn("今は表示可能な結果", self.note.read_text(encoding="utf-8"))
        self.p.evidence.write_text("{interrupted", encoding="utf-8")
        self.p.write_note()
        rendered = self.note.read_text(encoding="utf-8")
        self.assertNotIn("今は表示可能な結果", rendered)
        self.assertIn("未確認で保留: 1 件", rendered)
        self.assertEqual(self.p.state().get(job.job_id).status, "published")

    def test_terminal_jobs_do_not_occupy_offer_slots_and_results_have_separate_section(self):
        for group in (range(5), range(5, 7)):
            for i in group:
                self.post(body=f"資料 {i}", ref=str(i))
            bid = self.p.prepare()["batch_id"]
            snap = tp.read_json(self.p.pending)["snapshot"]
            self.assertEqual(len(snap), len(group))
            self.p.collect(json.dumps({"work_id": bid, "proposals": [
                {"kind": "investigate", "summary": "原因の調査",
                 "source_ids": [r["source_id"]]} for r in snap]}))
        rows = list(self.p._catalog()["rows"].values())
        self.assertEqual(len(rows), 7)
        proof = {"candidates": {}}
        for row in rows:
            ref = row["candidate_id"]
            proof["candidates"][ref] = {"checked_at": NOW.isoformat(), "coverage_complete": True,
                                        "version": row["version"], "kind": row["kind"]}
        tp.write_json(self.p.evidence, proof)
        for i, row in enumerate(rows[:6]):
            job = self.p.approve(row["candidate_id"], row["version"])
            self.p.start(job.job_id)
            self.p.finish(job.job_id, f"RESULT {i}")
            if i < 5:
                self.p.done(job.job_id)
        rendered = self.p.render()
        self.assertIn(rows[6]["candidate_id"], rendered)
        self.assertNotIn(rows[0]["candidate_id"], rendered)
        self.assertNotIn("RESULT 0", rendered)
        self.assertIn("## 確認待ちの結果", rendered)
        self.assertIn("RESULT 5", rendered)

    def test_dismiss_hides_offer_without_authorizing_a_job_and_survives_replay(self):
        row = self.candidate()
        self.proof(row)
        self.assertIn(row["candidate_id"], self.p.render())
        with self.assertRaisesRegex(ValueError, "版"):
            self.p.dismiss(row["candidate_id"], "wrong")
        self.p.dismiss(row["candidate_id"], row["version"])
        restart = tp.Pilot(self.hub, NOW)
        self.assertNotIn(row["candidate_id"], restart.render())
        with self.assertRaisesRegex(ValueError, "見送った候補"):
            restart.approve(row["candidate_id"], row["version"])
        self.assertFalse(restart.state().jobs())
        self.assertEqual(restart.prepare()["state"], "no_new_items")

    def test_run_cli_projects_without_model_and_does_not_rewrite_unchanged_note(self):
        fixtures.post_file(self.inbox, "today.md", id="test", posted_at=tp.utcnow().isoformat())
        argv = [sys.executable, str(GOALIE / "goalie.py"), "run", "--dir", str(self.hub)]
        proc = subprocess.run(argv, capture_output=True, encoding="utf-8",
                              env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(self.p.pending.is_file())
        self.assertTrue(self.note.is_file())
        self.assertFalse(self.p.state().jobs())
        self.assertEqual(self.p.write_note()["state"], "unchanged")

    def test_cycle7_exact_prompt_and_restart(self):
        row = self.candidate()
        prompt = row["prompt"]
        with self.assertRaisesRegex(ValueError, "確認が古い"):
            self.p.approve(row["candidate_id"], row["version"])
        self.proof(row)
        self.assertIn("空欄の扱い", self.p.render())
        with self.assertRaisesRegex(ValueError, "版"):
            self.p.approve(row["candidate_id"], "wrong")
        job = self.p.approve(row["candidate_id"], row["version"])
        next_p = tp.Pilot(self.hub, NOW)
        self.assertEqual(job, next_p.approve(row["candidate_id"], row["version"]))
        self.assertEqual(next_p.start(job.job_id).prompt, prompt)

    def test_cycle8_external_reply_after_start_and_investigation_separate(self):
        row = self.candidate(kind="reply")
        self.proof(row)
        job = self.p.approve(row["candidate_id"], row["version"])
        self.p.start(job.job_id)
        self.proof(row, replied=True)
        with self.assertRaises(ValueError):
            self.p.finish(job.job_id, "古い返信")
        self.assertNotIn("古い返信", self.p.render())
        self.assertEqual(self.p.state().get(job.job_id).status, "cancelled")

    def test_cancelled_reply_cannot_be_reapproved_when_original_context_returns(self):
        row = self.candidate(kind="reply")
        self.proof(row)
        job = self.p.approve(row["candidate_id"], row["version"])
        self.proof(row, replied=True)
        self.p.render()
        self.assertEqual(self.p.state().get(job.job_id).status, "cancelled")

        self.proof(row)
        with self.assertRaisesRegex(ValueError, "取り消した版"):
            self.p.approve(row["candidate_id"], row["version"])
        self.assertEqual([entry.job_id for entry in self.p.state().jobs()], [job.job_id])

        self.p.cfg["ui_approve"] = True
        self.p.write_note()
        existing = self.note.read_text(encoding="utf-8")
        stale_click = f'today_ok_{row["candidate_id"][6:]}: "{row["version"]}"\n'
        self.note.write_text(existing.replace("---\n", "---\n" + stale_click, 1), encoding="utf-8")
        self.p.write_note()
        note = self.note.read_text(encoding="utf-8")
        self.assertNotIn(stale_click, note)
        self.assertNotIn("bindTarget:", note)

    def test_cycle8_changed_evidence_invalidates_old_prompt(self):
        row = self.candidate()
        self.proof(row)
        job = self.p.approve(row["candidate_id"], row["version"])
        self.post("質問が別の問題に変わった")
        with self.assertRaises(ValueError):
            self.p.start(job.job_id)
        self.assertEqual(self.p.state().get(job.job_id).status, "cancelled")

    def test_cycle8_stale_wait_and_results_safe(self):
        row = self.candidate()
        self.proof(row)
        job = self.p.approve(row["candidate_id"], row["version"])
        self.p.start(job.job_id)
        stale = tp.Pilot(self.hub, NOW + timedelta(minutes=30))
        with self.assertRaises(ValueError):
            stale.finish(job.job_id, "old result")
        self.assertEqual(stale.state().get(job.job_id).status, "running")
        result = "draft\n```\n<button>untrusted</button>"
        self.p.finish(job.job_id, result)
        self.assertIn("````text\n" + result, self.p.render())
        self.assertNotIn("untrusted", stale.render())

    def test_offer_backlog_preserves_budget_until_dismissed(self):
        self.p.cfg["max_unacted_offers"] = 1
        row = self.candidate()
        self.proof(row)
        self.post(ref="next")
        count = self.p._catalog()["count"]
        self.assertEqual(self.p.prepare(), {"state": "offer_backlog", "offers": 1, "limit": 1})
        self.assertFalse(self.p.pending.exists())
        self.assertEqual(self.p._catalog()["count"], count)
        self.assertIn("未対応が上限のため新規候補の生成は停止中", self.p.render())
        self.p.dismiss(row["candidate_id"], row["version"])
        self.assertNotIn("生成は停止中", self.p.render())
        self.assertEqual(self.p.prepare()["state"], "prepared")

    def test_offer_limit_default_and_unverified_candidates_do_not_count(self):
        self.assertNotIn("max_unacted_offers", self.p.cfg)
        self.assertEqual(self.p._offer_limit(), tp.OFFER_LIMIT)
        self.p.cfg["max_unacted_offers"] = tp.MAX_LIVE
        self.assertEqual(self.p._offer_limit(), tp.MAX_LIVE)
        self.p.cfg["max_unacted_offers"] = 1
        self.candidate()  # 根拠未確認なので未対応に数えない
        self.post(ref="next")
        self.assertEqual(self.p.prepare()["state"], "prepared")

    def test_zero_disables_offer_limit(self):
        self.p.cfg["max_unacted_offers"] = 0
        self.proof(self.candidate())
        self.post(ref="next")
        self.assertNotIn("生成は停止中", self.p.render())
        self.assertEqual(self.p.prepare()["state"], "prepared")

    def test_invalid_offer_limit(self):
        for limit in (-1, tp.MAX_LIVE + 1, True, False, 1.0, "5"):
            with self.subTest(limit=limit), self.assertRaisesRegex(ValueError, "max_unacted_offers"):
                self.p.cfg["max_unacted_offers"] = limit
                self.p.prepare()

    def test_cycle10_review_retires_changed_batch_without_refunding_cap(self):
        self.post()
        self.p.cfg["max_batches_per_day"] = 2
        first = self.p.prepare()["batch_id"]
        self.post("質問が更新された")
        with self.assertRaises(ValueError):
            self.p.collect(json.dumps({"work_id": first, "proposals": []}))
        self.assertEqual(self.p.prepare()["state"], "stale_batch_retired")
        second = self.p.prepare()["batch_id"]
        self.assertNotEqual(first, second)
        self.p.discard(second)
        self.assertEqual(self.p.prepare()["state"], "budget_limit")

    def test_cycle7_obsidian_metadata_accepts_exact_version_only_once(self):
        row = self.candidate()
        self.proof(row)
        self.p.cfg["ui_approve"] = True
        self.p.write_note()
        slug, version = row["candidate_id"][6:], row["version"]
        original = self.note.read_text(encoding="utf-8")
        self.assertIn(f"bindTarget: today_ok_{slug}", original)
        # The same syntax in the body (e.g. a model-produced prompt) is not an OK.
        self.note.write_text(original + f"\ntoday_ok_{slug}: {version}\n", encoding="utf-8")
        self.p.write_note()
        self.assertFalse(self.p.state().jobs())

        # Simulate Meta Bind writing a real note property, with Windows CRLF.
        current = self.note.read_text(encoding="utf-8")
        def click(note, value):
            line = f'today_ok_{slug}: "{value}"\n'
            body = note.replace("---\n", "---\n" + line, 1)
            self.note.write_bytes(body.replace("\n", "\r\n").encode("utf-8"))
        click(current, "0" * 64)
        self.p.write_note()
        self.assertFalse(self.p.state().jobs())
        click(current, version)
        self.p.write_note()
        click(current, version)
        self.p.write_note()
        [job] = self.p.state().jobs()
        self.assertEqual(job.prompt, row["prompt"])
        self.assertNotIn(f"bindTarget: today_ok_{slug}", self.note.read_text(encoding="utf-8"))

    def test_cycle10_cli_end_to_end_with_dummy_classifier_and_worker(self):
        self.config["today_pilot"]["link_hosts"] = ["teams.example"]
        tp.write_json(self.conf, self.config)
        tp.write_json(self.hub / ".goalie/obsidian.json", {"vault": str(self.vault)})
        recent = (tp.utcnow() - timedelta(hours=1)).isoformat()   # CLI は実時刻で動く。初回の範囲に入る投稿にする
        self.post(url="https://teams.example/msg/17", posted_at=recent)
        self.post("外のリンク", ref="external", url="https://unapproved.example/msg/18", posted_at=recent)
        cmd = [sys.executable, str(GOALIE / "goalie.py")]
        def run(*action):
            op, *rest = action
            if op == "render":
                argv = ["vault", "today", "--dir", str(self.hub)]
            elif op in ("start", "finish", "done"):
                argv = ["request", op, *rest, "--dir", str(self.hub)]
            else:
                argv = ["proposal", op, *rest, "--kind", "today", "--dir", str(self.hub)]
            result = subprocess.run(cmd + argv, capture_output=True, encoding="utf-8",
                                    env={**os.environ, "PYTHONIOENCODING": "utf-8"})
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout
        batch = json.loads(run("prepare"))["batch_id"]
        pending = tp.read_json(self.p.pending)
        refs = [item["source_id"] for item in pending["snapshot"]]
        self.assertEqual(len(refs), 2)
        for ref in refs:
            self.assertIn(ref, run("model-prompt"))
        report = self.root / "mock.json"
        prompt = tp.candidates.compose("investigate", pending["snapshot"], "原因の調査")["prompt"]
        report.write_text(json.dumps({"work_id": batch, "proposals": [{
            "kind": "investigate", "summary": "原因の調査",
            "source_ids": refs}]}), encoding="utf-8")
        self.assertEqual(json.loads(run("collect", str(report)))["count"], 1)
        [row] = json.loads(run("list"))
        self.proof(row, checked=tp.utcnow())
        rendered = run("render")
        self.assertIn("<https://teams.example/msg/17>", rendered)
        self.assertNotIn("unapproved.example", rendered)
        job = json.loads(run("approve", row["candidate_id"], row["version"]))
        self.assertEqual(json.loads(run("start", job["request_id"]))["prompt"], prompt)
        result = self.root / "result.txt"
        result.write_text("ダミー原因：入力値が空欄", encoding="utf-8")
        run("finish", job["request_id"], str(result))
        self.assertIn("ダミー原因", run("render"))
        self.assertEqual(json.loads(run("done", job["request_id"]))["status"], "done")
        self.assertNotIn("ダミー原因", run("render"))

    def test_one_switch_stops_everything_and_keeps_records(self):
        row = self.candidate()
        self.proof(row)
        job = self.p.approve(row["candidate_id"], row["version"])
        self.post("新しい依頼", ref="next")
        batch = self.p.prepare()["batch_id"]
        self.p.write_note()
        # enabled だけを false にする。ほかのスイッチは true のまま。
        self.config["today_pilot"]["enabled"] = False
        tp.write_json(self.conf, self.config)
        def saved():
            return {path: path.read_bytes() for path in (self.p.catalog, self.p.pending, self.p.evidence,
                                                         self.p.db, self.note)}
        before = saved()
        self.assertEqual([s[0] for s in stages.slow_stages(self.hub, self.config)], ["knowledge_curate", "knowledge_curate_audit"])
        for action in (["vault", "today-sync"], ["proposal", "prepare", "--kind", "today"],
                       ["proposal", "model-prompt", "--kind", "today"], ["vault", "today"],
                       ["request", "start", job.job_id],
                       ["proposal", "approve", row["candidate_id"], row["version"]]):
            with self.subTest(action=action):
                self.assertEqual(goalie.main([*action, "--dir", str(self.hub)]), 1)
        self.assertEqual(saved(), before)
        # ON に戻すと、止める前の記録から続けられる。
        self.config["today_pilot"]["enabled"] = True
        tp.write_json(self.conf, self.config)
        again = tp.Pilot(self.hub)
        self.assertEqual(again.state().get(job.job_id), job)
        self.assertEqual(tp.read_json(again.pending)["batch_id"], batch)

    def test_cycle9_real_goalie_cli_and_existing_note(self):
        row = self.candidate()
        self.proof(row, checked=tp.utcnow())
        cmd = [sys.executable, str(GOALIE / "goalie.py"), "vault", "today-sync", "--dir", str(self.hub)]
        out = subprocess.run(cmd, capture_output=True, encoding="utf-8",
                             env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn(tp.SECTION, self.note.read_text(encoding="utf-8"))
        self.note.write_text("# 利用者のノート\n", encoding="utf-8")
        again = subprocess.run(cmd, capture_output=True, encoding="utf-8",
                             env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        self.assertEqual(again.returncode, 0, again.stderr)
        edited = self.note.read_text(encoding="utf-8")
        self.assertTrue(edited.startswith("# 利用者のノート\n"))
        self.assertIn(tp.SECTION, edited)
        self.assertEqual([s[0] for s in stages.slow_stages(self.hub, self.config)], ["knowledge_curate", "knowledge_curate_audit"])
        self.assertEqual(goalie.main(["run", "--dir", str(self.hub)]), 0)

    # ---- sync: 受け箱（.copilot-jobs）との自動受け渡し

    def waiting(self):
        """受け箱で拾われるのを待つ依頼の ID。"""
        return sorted(path.stem for path in (runner.box_of(self.hub) / "pending").glob("*.md"))

    def every_job(self):
        box = runner.box_of(self.hub)
        return sorted({path.stem for state in runner.STATES for path in (box / state).glob("*.md")})

    def respond(self, job_id, report, status="ok"):
        """Copilot の定期実行と同じ経路（取得 → 実行先の記録 → 結果）で応答する。"""
        box = runner.box_of(self.hub)
        self.assertEqual(runner.claim_next(box, wall=NOW.timestamp), job_id)
        self.assertTrue(runner.prepare_engine(box, job_id))
        self.assertTrue(runner.finish(box, job_id, status, report))

    def proposals(self, kind="investigate"):
        data = tp.read_json(self.p.pending)
        return "候補を作りました。\n" + json.dumps({"work_id": data["batch_id"], "proposals": [
            {"kind": kind, "summary": "空欄の扱い",
             "source_ids": [data["snapshot"][0]["source_id"]]}]}, ensure_ascii=False)

    def synced_candidate(self, **extra):
        self.post()
        self.p.sync()
        [box_id] = self.waiting()
        self.respond(box_id, self.proposals(**extra))
        self.assertEqual(self.p.sync()["candidates"], {"state": "collected", "count": 1})
        [row] = self.p._catalog()["rows"].values()
        self.assertFalse(self.p.evidence.exists())
        self.assertNotIn(row["candidate_id"], self.p.render())
        self.p.check_source(row["candidate_id"], row["version"], "open")
        return row

    def running_job(self, **extra):
        row = self.synced_candidate(**extra)
        job = self.p.approve(row["candidate_id"], row["version"])
        self.p.sync()
        [box_id] = self.waiting()
        return row, job, box_id

    def test_replied_click_cannot_authorize_later(self):
        row = self.candidate(kind="reply")
        self.proof(row)
        self.p.cfg["ui_approve"] = True
        self.p.write_note()
        click = f'today_ok_{row["candidate_id"][6:]}: "{row["version"]}"\n'
        text = self.note.read_text(encoding="utf-8")
        self.note.write_text(text.replace("---\n", "---\n" + click, 1), encoding="utf-8")
        self.proof(row, replied=True)
        self.p.write_note()
        self.proof(row)
        self.p.write_note()
        self.assertFalse(self.p.state().jobs())

    def test_malformed_proof_does_not_enable_dispatch(self):
        row = self.synced_candidate(kind="reply")
        job = self.p.approve(row["candidate_id"], row["version"])
        for raw in ("{", json.dumps({"candidates": {row["candidate_id"]: {"replied": "yes"}}})):
            with self.subTest(raw=raw):
                self.p.evidence.write_text(raw, encoding="utf-8")
                self.p.sync()
                self.assertFalse(self.waiting())
                self.assertEqual(self.p.state().get(job.job_id).status, "queued")

    def test_sync_reads_posts_once_before_taking_the_lock(self):
        self.post()
        real, held = tp.posts.guard_snapshot, []

        def snapshot(hub):
            try:
                with tp.runner.result_export_lock(self.p.path / ".pilot.lock"):
                    held.append(False)
            except OSError:
                held.append(True)
            return real(hub)

        with patch.object(tp.posts, "guard_snapshot", side_effect=snapshot):
            self.assertEqual(self.p.sync(project=True)["candidates"]["state"], "submitted")
        self.assertEqual(held, [False])

    def test_sync_rereads_posts_when_candidates_changed_before_the_lock(self):
        self.post()
        real, calls = tp.posts.guard_snapshot, []

        def snapshot(hub):
            calls.append(1)
            result = real(hub)
            if len(calls) == 1:   # 読んだ後、ロックを取る前に別のコマンドが新しい投稿で候補を作る
                self.post("新しい本文です。調べてください。")
                tp.Pilot(self.hub, NOW).prepare()
            return result

        with patch.object(tp.posts, "guard_snapshot", side_effect=snapshot):
            result = self.p.sync()
        self.assertEqual(result["candidates"]["state"], "submitted")

    def test_duplicate_snapshot_not_sent(self):
        self.post()
        self.p.prepare()
        batch = tp.read_json(self.p.pending)
        batch["snapshot"] *= 2
        tp.write_json(self.p.pending, batch)
        with self.assertRaises(ValueError):
            self.p.sync()
        self.assertFalse(self.waiting())

    def test_candidate_missing_holds_then_resumes(self):
        post = self.post(ref="a:%3A")
        self.assertNotIn(":", post.name)
        fields, _ = posts.parse_frontmatter(post.read_text(encoding="utf-8"))
        self.assertEqual(fields["id"], "a:%3A")
        job = self.p.sync()["candidates"]["job_id"]
        hidden = post.rename(post.with_suffix(".offline"))
        self.p.sync()
        self.assertIn(job, self.waiting())
        self.assertFalse(tp.may_claim(self.p.box, job, NOW.timestamp()))
        hidden.rename(post)
        self.assertTrue(tp.may_claim(self.p.box, job, NOW.timestamp()))
        fixtures.configure(self.hub, private=[self.inbox])
        self.p.sync()
        self.assertNotIn(job, self.waiting())

    def test_private_before_execution(self):
        _, job, box_id = self.running_job()
        fixtures.configure(self.hub, private=[self.inbox])
        self.p.sync()
        self.assertNotIn(box_id, self.waiting())
        self.assertEqual(self.p.state().get(job.job_id).status, "cancelled")

    def test_private_before_candidate_claim(self):
        self.post()
        box_id = self.p.sync()["candidates"]["job_id"]
        fixtures.configure(self.hub, private=[self.inbox])
        self.p.sync()
        self.assertNotIn(box_id, self.waiting())
        self.assertFalse(self.p.pending.exists())

    def test_regression_sync_cancels_before_result_and_withdraws_pending(self):
        row, job, box_id = self.running_job(kind="reply")
        self.proof(row, replied=True)
        self.p.sync()
        self.assertEqual(self.p.state().get(job.job_id).status, "cancelled")
        self.assertNotIn(box_id, self.waiting())

    def test_regression_sync_observes_published_changes_without_note(self):
        _, job, box_id = self.running_job()
        self.respond(box_id, "結果")
        self.p.sync()
        self.post("変更")
        self.p.sync()
        self.post()
        self.assertNotIn("確認待ちの結果", self.p.render())
        self.assertEqual(self.p.state().get(job.job_id).status, "cancelled")

    def test_regression_no_manual_start_after_submit_interruption(self):
        row = self.synced_candidate()
        job = self.p.approve(row["candidate_id"], row["version"])
        with patch.object(tp.TodayState, "start", side_effect=OSError):
            with self.assertRaises(OSError):
                self.p.sync()
        with self.assertRaises(ValueError):
            self.p.start(job.job_id)

    def test_regression_existing_pilot_respects_off(self):
        self.post()
        self.config["today_pilot"]["enabled"] = False
        tp.write_json(self.conf, self.config)
        with self.assertRaises(ValueError):
            self.p.sync()
        self.assertFalse(self.waiting())

    def test_dispatch_link_rejected_for_read_and_write(self):
        self.p.path.mkdir(parents=True)
        target = self.vault / "dispatch.json"
        self.p.dispatch.symlink_to(target)
        with self.assertRaises(ValueError):
            tp.read_json(self.p.dispatch)
        with self.assertRaises(ValueError):
            tp.write_json(self.p.dispatch, {})
        self.assertFalse(target.exists())

    def test_regression_no_write_through_links(self):
        self.post()
        self.p.box.mkdir()
        self.p.path.mkdir(parents=True)
        for path, target in ((self.p.box / "pending", self.vault), (self.p.db, self.vault / "db")):
            with self.subTest(path=path):
                try:
                    path.symlink_to(target, target_is_directory=target.is_dir())
                except OSError as error:
                    self.skipTest(str(error))
                with self.assertRaises(ValueError):
                    self.p.sync()
                self.assertEqual(list(self.vault.iterdir()), [])
                path.unlink()

    def test_regression_reject_invalid_dispatch_before_submit(self):
        row = self.synced_candidate()
        job = self.p.approve(row["candidate_id"], row["version"])
        for attempts in (True, -1, [], float("nan"), float("inf")):
            with self.subTest(attempts=attempts):
                entry = {"attempts": attempts, "job_id": tp.box_job_id(job.job_id, 0)}
                self.p.dispatch.write_text(json.dumps({"batch": None, "jobs": {job.job_id: entry}}), encoding="utf-8")
                with self.assertRaises(ValueError):
                    self.p.sync()
                self.assertFalse(self.waiting())

    def test_regression_changed_prompt_cannot_use_displayed_version(self):
        row = self.synced_candidate()
        cat = self.p._catalog()
        cat["rows"][row["candidate_id"]]["prompt"] = "別の依頼"
        tp.write_json(self.p.catalog, cat)
        with self.assertRaises(ValueError):
            self.p.approve(row["candidate_id"], row["version"])

    def test_regression_bad_json_is_a_cli_error(self):
        self.p.path.mkdir(parents=True)
        for raw in ('{', '[]', '{"rows":{},"rows":{},"window":"","revisions":{}}',
                    '{"rows":{},"window":"","revisions":{},"bad":"\\ud800"}', '[' * 2000):
            with self.subTest(raw=raw[:20]):
                self.p.catalog.write_text(raw, encoding="utf-8")
                self.assertEqual(goalie.main(["vault", "today-sync", "--dir", str(self.hub)]), 1)

    def test_sync_submits_one_candidate_job_and_replay_adds_none(self):
        self.post()
        first = self.p.sync()["candidates"]
        batch = tp.read_json(self.p.pending)["batch_id"]
        box_id = "today-cand-" + batch.removeprefix("today-batch-")
        self.assertEqual((first["state"], first["job_id"]), ("submitted", box_id))
        meta, body = runner.split_meta(
            (runner.box_of(self.hub) / "pending" / f"{box_id}.md").read_text(encoding="utf-8"))
        self.assertEqual(meta["stage"], "candidate_generation")
        self.assertEqual(body.rstrip(), self.p.model_prompt().rstrip())
        for _ in range(2):
            self.assertEqual(tp.Pilot(self.hub, NOW).sync()["candidates"]["state"], "waiting")
        self.assertEqual(self.every_job(), [box_id])
        self.assertEqual(self.p._catalog()["count"], 1)

    def test_explicit_source_check_makes_the_offer_appear(self):
        row = self.synced_candidate()
        proof = tp.read_json(self.p.evidence)["candidates"][row["candidate_id"]]
        self.assertEqual((proof["checked_at"], proof["coverage_complete"], proof["kind"], proof["version"]),
                         (NOW.isoformat(), True, "investigate", row["version"]))
        self.assertIn(row["candidate_id"], self.p.render())
        self.assertFalse(self.p.state().jobs())

    def test_sync_retires_ambiguous_candidate_submission(self):
        self.post()
        with patch.object(runner, "submit", side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(OSError, "interrupted"):
                self.p.sync()
        self.assertTrue(tp.read_json(self.p.dispatch)["batch"]["sending"])
        self.assertEqual(self.p.sync()["candidates"]["state"], "discarded")
        self.assertEqual(self.every_job(), [])
        self.assertIsNone(tp.read_json(self.p.dispatch)["batch"])

    def test_sync_discards_failed_or_malformed_candidates_and_starts_a_new_batch(self):
        for status, report in (("failed", "できませんでした"), ("ok", "JSON なし")):
            with self.subTest(status=status):
                self.post(f"資料 {status}")
                self.p.sync()
                [box_id] = self.waiting()
                old = tp.read_json(self.p.pending)["batch_id"]
                self.respond(box_id, report, status)
                self.assertEqual(self.p.sync()["candidates"]["state"], "discarded")
                self.assertFalse(self.p.pending.exists())
                self.assertIsNone(tp.read_json(self.p.dispatch)["batch"])
                self.p.sync()
                self.assertNotEqual(tp.read_json(self.p.pending)["batch_id"], old)
                self.assertNotEqual(self.waiting(), [box_id])
                self.respond(self.waiting()[0], self.proposals())
                self.p.sync()
        self.assertEqual(self.p._catalog()["count"], 4)

    def test_sync_drops_candidates_built_from_changed_sources(self):
        self.post()
        self.p.sync()
        [box_id] = self.waiting()
        report = self.proposals()
        box = runner.box_of(self.hub)
        self.assertEqual(runner.claim_next(box, wall=NOW.timestamp), box_id)
        self.assertTrue(runner.prepare_engine(box, box_id))
        self.post("質問が別の問題に変わった")
        self.assertTrue(runner.finish(box, box_id, "ok", report))
        self.assertEqual(self.p.sync()["candidates"]["state"], "stale_batch_retired")
        self.assertFalse(self.p._catalog()["rows"])
        self.assertEqual(self.p.sync()["candidates"]["state"], "submitted")

    def test_dispatched_today_job_preserves_approval_and_unknown_does_not_retry(self):
        row, job, box_id = self.running_job()
        box = runner.box_of(self.hub)
        self.assertEqual(runner.claim_next(box, wall=NOW.timestamp), box_id)
        self.assertTrue(runner.prepare_engine(box, box_id))
        with patch.object(runner.time, "time", return_value=NOW.timestamp()):
            handoff = runner.job_text(box, box_id, runner.self_command("python", self.hub, None), 0, 0, "python")
        self.assertEqual(handoff.count("report --dir"), 2)
        self.assertIn(row["prompt"], handoff)
        ticket = handoff.split("--ticket ", 1)[1].split()[0]
        (box / "tmp" / f"{box_id}.{ticket}.md").write_text("OK\n", encoding="utf-8")
        with patch.object(runner.time, "time", return_value=NOW.timestamp()):
            self.assertEqual(runner.main(["report", "--dir", str(self.hub), "--ticket", ticket]), 0)
        with patch.object(runner.time, "time", return_value=NOW.timestamp()):
            self.assertEqual(runner.main(["start", "--dir", str(self.hub), "--id", box_id]), 0)
        stale = NOW.timestamp() - runner.JOB_STALE - 10
        os.utime(box / "dispatched" / f"{box_id}.md", (stale, stale))
        runner.expire_dispatched(box, NOW.timestamp(), 1)
        self.assertFalse((box / "results" / f"{box_id}.md").exists())
        self.assertTrue(self.p._stale_running(box_id))
        self.p.sync()
        self.assertEqual(self.p.state().get(job.job_id).status, "cancelled")
        self.assertEqual(self.p.state().stops()[job.job_id], "execution_unknown")
        self.assertNotIn(box_id + "-2", self.waiting())

    def test_changed_today_source_before_handoff_never_emits_launch(self):
        row, job, box_id = self.running_job()
        box = runner.box_of(self.hub)
        self.assertEqual(runner.claim_next(box, wall=NOW.timestamp), box_id)
        self.post("質問が更新されました")
        with patch.object(runner.time, "time", return_value=NOW.timestamp()):
            self.assertEqual(runner.job_text(box, box_id, "<CMD>", 0, 0, "python"), "なし\n")
        self.assertTrue((box / "pending" / f"{box_id}.md").exists())
        self.assertFalse(runner.job_meta(box, "pending", box_id).get("handoff_issued"))

    def test_sync_hands_over_only_the_approved_prompt_and_publishes_the_result(self):
        for kind, stage in (("investigate", "investigation"), ("reply", "reply_draft")):
            with self.subTest(kind=kind):
                self.setUp()
                row, job, box_id = self.running_job(kind=kind)
                self.assertEqual(box_id, f"today-job-{job.job_id}")
                self.assertEqual(self.p.state().get(job.job_id).status, "running")
                meta, body = runner.split_meta(
                    (runner.box_of(self.hub) / "pending" / f"{box_id}.md").read_text(encoding="utf-8"))
                self.assertEqual(meta["stage"], stage)
                self.assertTrue(body.startswith(row["prompt"]))
                self.assertIn("送信・コミット・push・公開", body)
                self.assertNotIn("CSVの空欄が欠ける", body)
                self.respond(box_id, "原因は入力の空欄。")
                self.p.sync()
                self.assertEqual(self.p.state().get(job.job_id).result, "原因は入力の空欄。")
                self.assertIn("原因は入力の空欄。", self.p.render())

    def test_sync_rejects_a_result_when_the_source_changed(self):
        _, job, box_id = self.running_job()
        self.respond(box_id, "古い資料の結果")
        self.post("質問が別の問題に変わった")
        self.p.sync()
        self.assertEqual(self.p.state().get(job.job_id).status, "cancelled")
        self.assertIsNone(self.p.state().get(job.job_id).result)
        self.assertNotIn("古い資料の結果", self.p.render())

    def test_sync_and_approval_replay_never_submit_a_job_twice(self):
        row, job, box_id = self.running_job()
        before = self.every_job()
        self.assertEqual(self.p.approve(row["candidate_id"], row["version"]).job_id, job.job_id)
        self.p.sync()
        self.assertEqual(self.every_job(), before)
        self.respond(box_id, "結果")
        self.p.sync()
        self.p.approve(row["candidate_id"], row["version"])
        self.p.sync()
        self.assertEqual(self.every_job(), before)

    def test_sync_resumes_after_an_interruption_between_submit_and_start(self):
        row = self.synced_candidate()
        job = self.p.approve(row["candidate_id"], row["version"])
        with patch.object(tp.TodayState, "start", side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(OSError, "interrupted"):
                self.p.sync()
        self.assertEqual(self.p.state().get(job.job_id).status, "queued")
        before = self.waiting()
        self.p.sync()
        self.assertEqual(self.waiting(), before)
        self.assertEqual(self.p.state().get(job.job_id).status, "running")

    def test_sync_withdraws_a_submitted_job_whose_source_changed_before_start(self):
        row = self.synced_candidate()
        job = self.p.approve(row["candidate_id"], row["version"])
        with patch.object(tp.TodayState, "start", side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(OSError, "interrupted"):
                self.p.sync()
        [box_id] = self.waiting()
        self.post("質問が別の問題に変わった")
        self.p.sync()
        self.assertEqual(self.p.state().get(job.job_id).status, "cancelled")
        self.assertNotIn(box_id, self.waiting())

    def test_sync_does_not_resend_a_running_job_missing_from_the_box(self):
        _, job, box_id = self.running_job()
        (runner.box_of(self.hub) / "pending" / f"{box_id}.md").unlink()
        self.p.sync()
        self.assertEqual(self.p.state().get(job.job_id).status, "cancelled")
        self.p.sync()
        self.assertEqual(self.waiting(), [])
        self.assertEqual(self.p.list_jobs()[0]["reason"], "execution_unknown")
        self.assertIn("自動再送なし", self.p.render())

    def test_sync_retries_a_failed_job_three_times_then_reports_it(self):
        _, job, box_id = self.running_job()
        used = {box_id}
        for attempt in range(1, 4):
            self.respond(box_id, "できませんでした", "failed")
            result = self.p.sync()
            if attempt < 3:
                self.assertEqual(self.p.state().get(job.job_id).status, "queued")
                self.p.sync()
                [box_id] = self.waiting()
                self.assertNotIn(box_id, used)
                used.add(box_id)
        self.assertEqual(result["failed"], [job.job_id])
        self.assertEqual(self.p.state().get(job.job_id).status, "cancelled")
        self.assertEqual(self.p.list_jobs()[0]["reason"], "attempts_exhausted")
        self.assertFalse(self.waiting())
        self.assertEqual(self.p.sync()["failed"], [])
        self.assertIn("再試行の上限", self.p.render())

    def test_sync_leaves_manually_started_jobs_to_the_person(self):
        row = self.synced_candidate()
        job = self.p.approve(row["candidate_id"], row["version"])
        self.p.start(job.job_id)
        self.assertEqual(self.p.sync()["jobs"], [{"job_id": job.job_id, "state": "manual"}])
        self.assertFalse(self.waiting())
        self.p.finish(job.job_id, "手で返した結果")
        self.assertIn("手で返した結果", self.p.render())

    def test_source_check_keeps_other_records_and_does_not_extend_old_ones(self):
        row = self.synced_candidate(kind="reply")
        old = (NOW - timedelta(hours=1)).isoformat()
        record = {"checked_at": old, "kind": "reply", "version": row["version"], "coverage_complete": True}
        tp.write_json(self.p.evidence, {"candidates": {row["candidate_id"]: {**record, "replied": True},
                                                        "handwritten": record}})
        self.p.sync()
        proofs = tp.read_json(self.p.evidence)["candidates"]
        self.assertEqual(proofs["handwritten"], record)
        self.assertEqual(proofs[row["candidate_id"]]["checked_at"], old)
        # 人が残した「返信済み」は、自動の確認で消さない。
        self.assertNotIn(row["candidate_id"], self.p.render())
        self.post("質問が変わった")
        tp.write_json(self.p.evidence, {"candidates": {row["candidate_id"]: record}})
        self.p.sync()
        self.assertEqual(tp.read_json(self.p.evidence)["candidates"][row["candidate_id"]], record)

    def test_sync_waits_without_changes_when_the_intake_is_unavailable(self):
        _, job, box_id = self.running_job()
        self.respond(box_id, "結果")
        evidence = self.p.evidence.read_bytes()
        self.inbox.rename(self.root / "offline")
        self.assertEqual(self.p.sync()["source_check"]["state"], "intake_unavailable")
        self.assertEqual(self.p.evidence.read_bytes(), evidence)
        self.assertEqual(self.p.state().get(job.job_id).status, "running")
        (self.root / "offline").rename(self.inbox)
        self.p.sync()
        self.assertEqual(self.p.state().get(job.job_id).status, "published")

    def test_disabled_sync_submits_and_collects_nothing(self):
        row, job, box_id = self.running_job()
        self.respond(box_id, "OFF の間に出た結果")
        before = self.every_job()
        self.config["today_pilot"]["enabled"] = False
        tp.write_json(self.conf, self.config)
        self.post("新しい依頼", ref="next")
        self.assertEqual(goalie.main(["vault", "today-sync", "--dir", str(self.hub)]), 1)
        self.assertEqual(self.every_job(), before)
        self.assertEqual(self.p.state().get(job.job_id).status, "running")
        self.config["today_pilot"]["enabled"] = True
        tp.write_json(self.conf, self.config)
        tp.Pilot(self.hub, NOW).sync()
        self.assertEqual(self.p.state().get(job.job_id).status, "published")

    def test_disabled_sync_never_creates_the_box(self):
        self.config["today_pilot"]["enabled"] = False
        tp.write_json(self.conf, self.config)
        self.post()
        self.assertEqual(goalie.main(["vault", "today-sync", "--dir", str(self.hub)]), 1)
        self.assertFalse(runner.box_of(self.hub).exists())

    def test_copilot_dispatch_is_explicit_and_runner_gates_existing_work(self):
        self.post()
        self.config["today_pilot"].pop("copilot_dispatch")
        tp.write_json(self.conf, self.config)
        self.assertEqual(self.p.sync()["candidates"]["state"], "copilot_off")
        self.assertFalse(self.waiting())
        self.config["today_pilot"]["copilot_dispatch"] = True
        tp.write_json(self.conf, self.config)
        self.p.sync()
        [box_id] = self.waiting()
        box = runner.box_of(self.hub)
        self.config["today_pilot"]["enabled"] = False
        tp.write_json(self.conf, self.config)
        unrelated = runner.submit(box, "unrelated")
        self.assertEqual(runner.claim_next(box, wall=NOW.timestamp), unrelated)
        self.assertTrue(runner.finish(box, unrelated, "ok", "answer"))
        self.assertIsNone(runner.claim_next(box, wall=NOW.timestamp))
        self.config["today_pilot"]["enabled"] = True
        tp.write_json(self.conf, self.config)
        self.assertEqual(runner.claim_next(box, wall=NOW.timestamp), box_id)

    def test_today_investigation_does_not_use_global_kiro_setting(self):
        _, _, box_id = self.running_job()
        box = runner.box_of(self.hub)
        tp.write_json(box / runner.TARGETS, {"targets": {}, "engine_switch": {
            "stage_engines": {"investigation": "kiro"}}})
        self.assertEqual(runner.engine_choice(box, {"stage": "investigation"})[1], "kiro")
        self.assertEqual(runner.claim_next(box, wall=NOW.timestamp), box_id)
        self.assertTrue(runner.prepare_engine(box, box_id))
        self.assertEqual(runner.job_meta(box, "running", box_id)["engine_run"]["selected"], "copilot")

    def test_legacy_automatic_proof_and_unavailable_intake_hold_claim(self):
        row, job, box_id = self.running_job()
        box = runner.box_of(self.hub)
        self.proof(row, auto=True)
        self.assertIsNone(runner.claim_next(box, wall=NOW.timestamp))
        self.p.sync()
        self.assertNotIn(row["candidate_id"], self.p.render())
        self.proof(row)
        self.inbox.rename(self.root / "offline")
        self.assertIsNone(runner.claim_next(box, wall=NOW.timestamp))
        (self.root / "offline").rename(self.inbox)
        self.assertIsNone(runner.claim_next(box, wall=lambda: (NOW + timedelta(minutes=21)).timestamp()))
        self.assertEqual(runner.claim_next(box, wall=NOW.timestamp), box_id)

    def test_cancel_withholds_pending_and_never_adopts_claimed_result(self):
        for already_claimed in (False, True):
            with self.subTest(already_claimed=already_claimed):
                self.setUp()
                row, job, box_id = self.running_job()
                box = runner.box_of(self.hub)
                if already_claimed:
                    self.assertEqual(runner.claim_next(box, wall=NOW.timestamp), box_id)
                    self.assertTrue(runner.prepare_engine(box, box_id))
                self.assertEqual(self.p.cancel(job.job_id)["status"], "cancelled")
                self.assertFalse(self.waiting())
                if already_claimed:
                    self.assertTrue(runner.finish(box, box_id, "ok", "must not publish"))
                self.p.sync()
                self.assertIsNone(self.p.state().get(job.job_id).result)
                with self.assertRaises(tp.CancelledApprovalError):
                    self.p.approve(row["candidate_id"], row["version"])

    def test_renamed_note_keeps_links_but_never_imports_old_ok(self):
        row = self.candidate()
        self.proof(row)
        self.p.cfg["ui_approve"] = True
        legacy = self.note.parent / "today" / "今日.md"
        legacy.parent.mkdir(parents=True, exist_ok=True)
        home = self.note.parent / "今日.md"
        home.write_text("私のホーム", encoding="utf-8")
        legacy.write_text(f'---\ntoday_ok_{row["candidate_id"][6:]}: "{row["version"]}"\n---\n{tp.MARKER}\n',
                          encoding="utf-8")
        self.p.write_note()
        self.assertIn("# 今日\n", self.note.read_text(encoding="utf-8"))
        self.assertIn("[[agent/today|今日]]", legacy.read_text(encoding="utf-8"))
        self.assertEqual(home.read_text(encoding="utf-8"), "私のホーム")
        self.assertFalse(self.p.state().jobs())
        self.assertIn("私のホーム", self.note.read_text(encoding="utf-8"))
        legacy.write_text("my note", encoding="utf-8")
        self.p.write_note()
        self.assertEqual(legacy.read_text(encoding="utf-8"), "my note")

    def test_shared_home_keeps_properties_and_manual_text_without_replaying_old_ok(self):
        row = self.candidate()
        self.proof(row)
        self.p.cfg["ui_approve"] = True
        self.note.parent.mkdir(exist_ok=True)
        control = f'today_ok_{row["candidate_id"][6:]}: "{row["version"]}"'
        self.note.write_bytes(f'---\r\ncustom: keep\r\n{control}\r\n---\r\n# 私の今日\r\n\r\n手書き\r\n'.encode())
        self.p.write_note()
        before = self.note.read_bytes()
        self.assertIn(b"custom: keep\r\n", before)
        self.assertIn("手書き\r\n".encode(), before)
        self.assertNotIn(control.encode(), before)
        self.assertFalse(self.p.state().jobs())
        self.assertEqual(self.p.write_note()["state"], "unchanged")
        with self.note.open("ab") as stream:
            stream.write("あとから追記\r\n".encode())
        self.p.write_note()
        self.assertTrue(self.note.read_bytes().endswith("あとから追記\r\n".encode()))

    def test_damaged_generated_section_does_not_write_or_consume_ok(self):
        row = self.candidate()
        self.proof(row)
        self.p.cfg["ui_approve"] = True
        self.note.parent.mkdir(exist_ok=True)
        content = f'---\ntoday_ok_{row["candidate_id"][6:]}: "{row["version"]}"\n---\n{tp.SECTION}\n'
        self.note.write_text(content, encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "壊れています"):
            self.p.write_note()
        self.assertEqual(self.note.read_text(encoding="utf-8"), content)
        self.assertFalse(self.p.state().jobs())

    def test_abandoned_running_today_job_is_not_claimed_twice(self):
        _, job, box_id = self.running_job()
        box = runner.box_of(self.hub)
        self.assertEqual(runner.claim_next(box, wall=NOW.timestamp), box_id)
        old = NOW.timestamp() - runner.JOB_STALE - 1
        os.utime(box / "running" / f"{box_id}.md", (old, old))
        self.assertIsNone(runner.claim_next(box, wall=NOW.timestamp))
        self.assertEqual(self.p.sync()["failed"], [job.job_id])
        self.assertEqual(self.p.list_jobs()[0]["reason"], "execution_unknown")

    def test_expired_candidate_report_cannot_be_collected_manually(self):
        self.post()
        self.p.prepare()
        answer = self.proposals()
        late = tp.Pilot(self.hub, NOW + timedelta(hours=2))
        for fn in (late.model_prompt, lambda: late.collect(answer)):
            with self.assertRaisesRegex(ValueError, "期限切れ"):
                fn()
        self.assertFalse(late._catalog()["rows"])

    def test_shared_request_cli_validates_source_and_cancels_approved_job(self):
        row = self.candidate()
        base = [sys.executable, str(GOALIE / "goalie.py")]
        def call(group, *args):
            return subprocess.run([*base, group, *args, "--dir", str(self.hub)],
                                  capture_output=True, encoding="utf-8",
                                  env={**os.environ, "PYTHONIOENCODING": "utf-8"})

        bad = call("proposal", "check-source", row["candidate_id"], "0" * 64, "--outcome", "open")
        self.assertEqual(bad.returncode, 1)
        self.assertFalse(self.p.evidence.exists())
        result = call("proposal", "check-source", row["candidate_id"], row["version"], "--outcome", "open")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["state"], "open")
        job = call("proposal", "approve", row["candidate_id"], row["version"])
        self.assertEqual(job.returncode, 0, job.stderr)
        job_id = json.loads(job.stdout)["request_id"]
        self.assertEqual(tp.Pilot(self.hub).sync()["jobs"][0]["state"], "submitted")
        [box_id] = self.waiting()
        other_id = runner.submit(runner.box_of(self.hub), "unrelated")
        result = call("request", "cancel", other_id)
        self.assertEqual(result.returncode, 1)
        result = call("request", "cancel", job_id)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["status"], "cancelled")
        self.assertEqual(self.waiting(), [other_id])
        self.assertNotIn(box_id, self.waiting())

    def test_request_route_fails_closed_when_id_formats_overlap(self):
        route = request_ops.ROUTES[0]
        ref = "0" * 32
        self.assertIs(request_ops.select_route((route,), ref), route)
        with self.assertRaisesRegex(ValueError, "一意"):
            request_ops.select_route((route, route), ref)

    def add_note_control(self, *lines):
        note = self.note.read_text(encoding="utf-8")
        updated = note.replace("---\n", "---\n" + "\n".join(lines) + "\n", 1)
        self.note.write_text(updated, encoding="utf-8")

    def test_note_source_button_then_distinct_ok_and_cancel(self):
        row = self.candidate()
        self.config["today_pilot"]["ui_approve"] = True
        tp.write_json(self.conf, self.config)
        self.p.cfg["ui_approve"] = True
        self.p.write_note()
        ref, version = row["candidate_id"], row["version"]
        slug = ref[6:]
        issued = int(NOW.timestamp())
        text = self.note.read_text(encoding="utf-8")
        self.assertIn("未対応を確認", text)
        self.assertNotIn("OK（表示した案を依頼）", text)
        self.add_note_control(f'today_check_{slug}: "{version}:{issued}:open"',
                              f'today_ok_{slug}: "{version}"')
        later = tp.Pilot(self.hub, NOW + timedelta(minutes=5))
        later.write_note()
        proof = tp.read_json(self.p.evidence)["candidates"][ref]
        self.assertEqual(proof["checked_at"], NOW.isoformat())
        self.assertFalse(self.p.state().jobs())  # Check never doubles as approval.
        text = self.note.read_text(encoding="utf-8")
        self.assertIn("OK（表示した案を依頼）", text)
        self.assertNotIn(f'today_check_{slug}:', text)
        self.add_note_control(f'today_ok_{slug}: "{version}"')
        later.write_note()
        [job] = later.state().jobs()
        self.assertEqual(job.prompt, row["prompt"])
        later.sync()
        self.assertTrue(self.waiting())
        later.write_note()
        self.assertIn("取り消す", self.note.read_text(encoding="utf-8"))
        self.add_note_control(f'today_cancel_{job.job_id}: "{job.job_id}"')
        later.write_note()
        self.assertFalse(self.waiting())
        self.assertEqual(later.state().get(job.job_id).status, "cancelled")
        self.assertNotIn(f'today_cancel_{job.job_id}:', self.note.read_text(encoding="utf-8"))

    def test_offline_source_control_expires_and_legacy_or_body_text_is_not_adopted(self):
        row = self.candidate()
        self.config["today_pilot"]["ui_approve"] = True
        tp.write_json(self.conf, self.config)
        self.p.cfg["ui_approve"] = True
        self.p.write_note()
        slug, version = row["candidate_id"][6:], row["version"]
        control = f'today_check_{slug}: "{version}:{int(NOW.timestamp())}:open"'
        with self.note.open("a", encoding="utf-8") as stream:
            stream.write("\n" + control + "\n")
        self.p.write_note()
        self.assertFalse(self.p.evidence.exists())
        self.add_note_control(control)
        late = tp.Pilot(self.hub, NOW + timedelta(minutes=21))
        late.write_note()
        self.assertFalse(self.p.evidence.exists())
        self.assertNotIn("OK（表示した案を依頼）", self.note.read_text(encoding="utf-8"))

    def test_reply_already_sent_button_does_not_show_approval(self):
        row = self.candidate(kind="reply")
        self.p.cfg["ui_approve"] = True
        self.p.write_note()
        slug, version = row["candidate_id"][6:], row["version"]
        self.add_note_control(f'today_check_{slug}: "{version}:{int(NOW.timestamp())}:replied"')
        self.p.write_note()
        self.assertTrue(tp.read_json(self.p.evidence)["candidates"][row["candidate_id"]]["replied"])
        text = self.note.read_text(encoding="utf-8")
        self.assertNotIn("OK（表示した案を依頼）", text)
        self.assertNotIn("未対応を確認", text)

    def test_single_scheduled_sync_applies_ok_dispatches_and_refreshes(self):
        row = self.candidate()
        self.config["today_pilot"]["ui_approve"] = True
        tp.write_json(self.conf, self.config)
        self.proof(row)
        first = self.p.sync(project=True)
        self.assertEqual(first["vault"]["state"], "rendered")
        self.assertFalse(self.waiting())
        self.add_note_control(f'today_ok_{row["candidate_id"][6:]}: "{row["version"]}"')
        with patch.object(self.p, "_sync_candidates", wraps=self.p._sync_candidates) as classifier:
            report = self.p.sync(project=True)
        classifier.assert_called_once()
        [job] = self.p.state().jobs()
        self.assertEqual(report["jobs"], [{"job_id": job.job_id, "state": "submitted"}])
        self.assertEqual(report["vault"]["state"], "rendered")
        self.assertIn("取り消す", self.note.read_text(encoding="utf-8"))
        [box_id] = self.waiting()
        self.respond(box_id, "ダミーの結果")
        report = self.p.sync(project=True)
        self.assertEqual(report["jobs"], [{"job_id": job.job_id, "state": "published"}])
        self.assertIn("ダミーの結果", self.note.read_text(encoding="utf-8"))

    def test_single_scheduled_sync_reads_cancel_before_forwarding(self):
        row = self.candidate()
        self.config["today_pilot"]["ui_approve"] = True
        tp.write_json(self.conf, self.config)
        self.proof(row)
        job = self.p.approve(row["candidate_id"], row["version"])
        self.p.cfg["ui_approve"] = True
        self.p.write_note()
        self.add_note_control(f'today_cancel_{job.job_id}: "{job.job_id}"')
        self.assertEqual(self.p.sync(project=True)["jobs"], [])
        self.assertEqual(self.p.state().get(job.job_id).status, "cancelled")
        self.assertFalse(self.waiting())

    def test_default_minute_loop_accepts_two_clicks_and_next_copilot_poll(self):
        row = self.candidate()
        self.config["today_pilot"]["ui_approve"] = True
        tp.write_json(self.conf, self.config)
        def tick(minute):
            with patch.object(tp, "utcnow", return_value=NOW + timedelta(minutes=minute)):
                self.assertEqual(goalie.main(["run", "--dir", str(self.hub)]), 0)
        tick(0)
        ref, version = row["candidate_id"], row["version"]
        self.add_note_control(f'today_check_{ref[6:]}: "{version}:{int(NOW.timestamp())}:open"')
        tick(1)
        self.assertIn("OK（表示した案を依頼）", self.note.read_text(encoding="utf-8"))
        self.assertFalse(self.p.state().jobs())
        self.add_note_control(f'today_ok_{ref[6:]}: "{version}"')
        tick(2)
        [job] = self.p.state().jobs()
        self.assertEqual(job.prompt, row["prompt"])
        [box_id] = self.waiting()
        poll = NOW + timedelta(minutes=17)
        self.assertEqual(runner.claim_next(runner.box_of(self.hub), wall=poll.timestamp), box_id)

    def test_fast_sync_does_not_increase_candidate_request_frequency(self):
        self.post()
        first = self.p.sync(project=True)
        [box_id] = self.waiting()
        self.respond(box_id, self.proposals())
        self.assertEqual(tp.Pilot(self.hub, NOW + timedelta(minutes=1)).sync(project=True)["candidates"]["state"], "collected")
        self.post("new item", ref="new")
        for minute in (2, 3, 14):
            self.assertEqual(tp.Pilot(self.hub, NOW + timedelta(minutes=minute)).sync(project=True)["candidates"]["state"], "not_due")
            self.assertFalse(self.waiting())
        report = tp.Pilot(self.hub, NOW + timedelta(minutes=15)).sync(project=True)
        self.assertEqual(report["candidates"]["state"], "submitted")
        self.assertEqual(len(self.waiting()), 1)

    def test_fast_sync_respects_previous_candidate_schedule(self):
        self.config["schedule"] = {"today_pilot": {"every_min": 30}}
        tp.write_json(self.conf, self.config)
        stages.save(self.hub, {"stages": {"today_pilot": {"ended_at": NOW.isoformat()}}}, stages.BATCH)
        self.post()
        self.assertEqual(tp.Pilot(self.hub, NOW + timedelta(minutes=15)).sync(project=True)["candidates"]["state"], "not_due")
        self.assertFalse(self.waiting())
        self.assertEqual(tp.Pilot(self.hub, NOW + timedelta(minutes=30)).sync(project=True)["candidates"]["state"], "submitted")

    def test_stage_uses_single_sync_command(self):
        def commands():
            flags = stages.merged(stages.argparse.Namespace(outbox=None, proposal_inbox=None, ledger=None,
                                    artifact_root=None, stuck_threshold_sec=None, settle_sec=None), self.config)
            table = stages.stage_table(self.hub, flags, goalie, self.config)
            self.assertFalse(any(spec[0] == "today_pilot" for spec in stages.slow_stages(self.hub, self.config)))
            return [argv[:2] for name, commands, _ in table if name == "today" for argv in commands]
        self.assertEqual(commands(), [["vault", "today-sync"]])
        self.config["today_pilot"]["write_vault"] = False
        self.assertEqual(commands(), [["vault", "today-sync"]])
        self.config["today_pilot"]["private_hub"] = False
        self.assertEqual(commands(), [])


if __name__ == "__main__":
    unittest.main()
