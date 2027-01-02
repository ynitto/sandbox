"""派生物の共通出典ID欄（source_ids）・旧形式の保留・厳格化の逆引き・全出典 ID 棚卸しを確かめる。"""
import contextlib
import datetime as dt
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import derivatives
import event_list
import goalie
import posts
import knowledge_digest
import runner
import system_setup
import stages
from posts_fixtures import configure, post_file

NOW = dt.datetime(2026, 12, 26, 9, 0, tzinfo=dt.timezone(dt.timedelta(hours=9)))
TITLE = "非共有になる題名"


def quiet(function, *args, **kwargs):
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return function(*args, **kwargs)


class Base(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.hub = self.base / "hub"
        self.public = self.base / "aggregated"
        self.private = self.base / "aggregated-private"
        for folder in (self.public, self.private):
            folder.mkdir()
        self.assertEqual(quiet(goalie.main, ["goal", "init", "--workspace", "--dir", str(self.hub)]), 0)
        configure(self.hub, [self.public], [self.private])
        self.box = runner.box_of(self.hub)
        self.queue = goalie.discovery.index_dir(self.hub) / "proposals"
        self.queue.mkdir(parents=True, exist_ok=True)

    # 外の仕組みの役: 投稿を共有の置き場に書く・非共有の置き場へ移す。
    def post(self, ident, root=None, body="本文です", title=TITLE):
        post_file(root or self.public, f"{ident}.md", id=ident, body=body, title=title)
        return posts.scoped_key("teams", "general", ident)

    def restrict(self, identity):
        ident = identity.rsplit(":", 1)[-1].replace("%3A", ":").replace("%25", "%")
        (self.public / f"{ident}.md").unlink()
        return self.post(ident, self.private)

    def item(self, identity):
        items, _ = quiet(posts.load, self.hub)
        return {row["identity"]: row for row in items}[identity]

    def guarded_job(self, identity, label="event-draft"):
        item = self.item(identity)
        check = {"identities": [identity], "visibility": "public", "hashes": {identity: item["content_hash"]},
                 "shared": False}
        return runner.submit(self.box, f"{TITLE} の下書き", label, intake_guard=check)

    def proposal(self, pid, identity=None, **changes):
        evidence = []
        if identity:
            evidence = [{"kind": "post_event", "source_path": "/x", "signal_id": "s" + pid, "visibility": "public",
                         "locations": [identity], "content_hash": self.item(identity)["content_hash"],
                         "roots": [{"collector": "posts", "root": "/x"}]}]
        row = dict(id=pid, status="pending", title=TITLE, why="理由", size="small", risk="readonly",
                   suggested_route="one-shot", received_at="2026-12-26T00:00:00+00:00", evidence=evidence,
                   signal_ids=[e["signal_id"] for e in evidence], decision=None, append_target=None,
                   source_ids=[identity] if identity else [])
        row.update(changes)
        (self.queue / f"{pid}.json").write_text(json.dumps(row, ensure_ascii=False), encoding="utf-8")
        return row

    def read(self, pid):
        return json.loads((self.queue / f"{pid}.json").read_text(encoding="utf-8"))

    def evaluation(self, identity=None, **changes):
        folder = goalie.discovery.index_dir(self.hub)
        source = {"kind": "post_event", "source_path": "/x", "signal_id": "s1", "visibility": "public"}
        if identity:
            source.update(locations=[identity], content_hash=self.item(identity)["content_hash"])
        data = {"id": "e1", "sources": {"出典1": [source]}, "remaining": 1, "work_ids": []}
        if identity:
            data["source_ids"] = [identity]
        data.update(changes)
        goalie.write_json(folder / "evaluation.json", data)
        (folder / "prompt.md").write_text(f"{TITLE} を評価する", encoding="utf-8")
        return folder / "prompt.md"

    def inventory(self, **kwargs):
        kwargs.setdefault("now", NOW)
        return quiet(derivatives.run, self.hub, **kwargs)

    def state(self):
        return derivatives.load_state(self.hub)

    def prepare_wiki(self):
        vault = self.base / "vault"
        (vault / "agent" / "events").mkdir(parents=True, exist_ok=True)
        layout_path = goalie.layout.place(self.hub, "obsidian.json")
        layout_path.parent.mkdir(parents=True, exist_ok=True)
        layout_path.write_text(json.dumps({"vault": str(vault), "events": {"events": False}}), encoding="utf-8")
        self.vault = vault
        self.wiki = vault / "llm-wiki"
        return vault

    def digest_config(self, enabled=True, **extra):
        path = self.hub / ".goalie/config/goalie.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["knowledge_digest"] = {"enabled": enabled, "min_units": 1, **extra}
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def shared_wiki_text(self):
        if not getattr(self, "wiki", None) or not self.wiki.exists():
            return ""
        return "".join(p.read_text(encoding="utf-8") for p in self.wiki.rglob("*.md")
                       if "private" not in p.relative_to(self.wiki).parts)

    def backups(self):
        found = []
        wiki = getattr(self, "wiki", None)
        folders = [self.hub / knowledge_digest.BACKUP]
        if wiki is not None:
            folders.append(wiki / "private" / "digest")
        for folder in folders:
            if folder.is_dir():
                found.extend(sorted(folder.glob("*.bak")))
        return found

    def shown(self):
        return "\n".join(derivatives.doctor_lines(self.hub, NOW) + derivatives.today_lines(self.hub, NOW))

    def assert_no_secrets(self, text, *secrets):
        for secret in secrets:
            self.assertNotIn(secret, text)


class RegistryTests(Base):
    """不変条件: 全 kind に取り出し方があり、作成経路を通したサンプルが source_ids を持つ。"""

    def samples(self):
        a = self.post("a")
        item = self.item(a)
        roots = posts.all_roots(posts.read_roots(self.hub))
        job_id = self.guarded_job(a)
        event = {"propose": {"draft_id": "fp-1"}, "visibility": "public", "note": ""}
        prop = dict(title="返信する", why="依頼が来た", steps=["確認"], done_when="返信案", size="small",
                    risk="readonly", route="one-shot")
        pid = event_list.enqueue_proposal(self.hub, goalie, roots, "fe-1", event, [item], prop, NOW)
        event_state = {"items": {}, "keys": {}, "events": {}, "drafts": {}, "pruned": {},
                      "started_at": "2026-12-01T00:00:00+09:00", "scoped": True}
        event_list.assign(event_state, {a: item}, [], NOW, 24 * 365)
        work = quiet(goalie.register_discovery_work, self.hub, self.read(pid), NOW.timestamp())
        state = goalie.load_work_state(goalie.work_dir(self.hub, work["work_id"]))
        sources = {"出典1": self.read(pid)["evidence"]}
        evaluation = {"id": "e1", "sources": sources, "source_ids": goalie.evaluation_source_ids(sources, [state])}
        topic = {"label": "話題", "file": "digest/話題.md", "visibility": "public", "posts": ["public|" + a]}
        front = knowledge_digest.render_front("public|x|kw:話題", topic, {"posts": {}}, "2026-12-26", {})
        return a, {
            "job": (runner.job_meta(self.box, "pending", job_id), lambda m: derivatives.job_ids(self.box, job_id, m)),
            "proposal": (self.read(pid), derivatives.proposal_ids),
            "event": (next(iter(event_state["events"].values())), derivatives.event_ids),
            "evaluation": (evaluation, derivatives.evaluation_ids),
            "work": (state["discovery_origin"], lambda origin: derivatives.work_ids(dict(state, discovery_origin=origin))),
            "digest": ({"source_ids": json.loads(next(l for l in front if l.startswith("source_ids:"))[11:])},
                       lambda _row, lines=front: derivatives.digest_ids(lines)),
            # Today の候補は today_candidates.validate_proposals が source_ids を必須の欄として検証して作る。
            "today_candidate": ({"source_ids": ["today-key"]}, derivatives.today_ids),
        }

    def test_every_kind_has_extractor_and_stamped_sample(self):
        identity, samples = self.samples()
        # kind を足して作成経路の刻印（とこのサンプル）を忘れると、ここで落ちる。
        self.assertEqual(set(samples), set(derivatives.KINDS))
        for name, kind in derivatives.KINDS.items():
            with self.subTest(kind=name):
                self.assertTrue(callable(kind.extract) and kind.where and kind.stop and kind.stamped_by)
                if kind.inventory:
                    self.assertTrue(callable(kind.collect) and callable(kind.check))
                else:
                    self.assertTrue(kind.reason)
                record, extract = samples[name]
                self.assertIn("source_ids", record)
                self.assertEqual(record["source_ids"], derivatives.normalize_ids(record["source_ids"]))
                if name != "today_candidate":
                    self.assertEqual(record["source_ids"], [identity])
                    self.assertEqual(extract(record), [identity])

    def test_module_is_shipped_to_the_hub(self):
        self.assertIn("derivatives.py", system_setup.GOALIE_MODULES)

    def test_normalize_and_stamp(self):
        self.assertEqual(derivatives.normalize_ids(["b", "a", "b"]), ["a", "b"])
        for bad in ("a", [""], [1], None):
            with self.assertRaises(ValueError):
                derivatives.normalize_ids(bad)
        self.assertEqual(derivatives.stamp_ids("job", []), [])
        with self.assertRaises(ValueError):
            derivatives.stamp_ids("event", [], aggregated=True)

    def test_ordinary_job_is_out_of_scope_and_keeps_its_format(self):
        job_id = runner.submit(self.box, "README を直して")
        self.assertEqual((self.box / "pending" / f"{job_id}.md").read_text(encoding="utf-8"), "README を直して\n")
        self.assertEqual(derivatives.job_ids(self.box, job_id, {}), [])
        staged = runner.submit(self.box, "整える", stage="proposal_draft")
        self.assertEqual(runner.job_meta(self.box, "pending", staged)["source_ids"], [])

    def test_stages_run_inventory_every_minute_and_daily(self):
        table = stages.stage_table(self.hub, {"settle_sec": None, "outbox": None, "proposal_inbox": None,
                                              "ledger": None, "artifact_root": None, "stuck_threshold_sec": 3600}, goalie)
        self.assertIn(("derivatives", [["system", "derivatives", "run", "--dir", str(self.hub), "--if-due"]], ""), table)
        for config in ({}, {"knowledge_curate": {"enabled": False}}):     # 設定では止められない
            specs = {key: (commands, rule) for key, _, commands, rule in stages.batch_stages(self.hub, config)}
            self.assertEqual(specs["derivatives"], ([["goalie", "system", "derivatives", "run", "--dir", str(self.hub)]],
                                                    {"at": "04:30", "grace_hours": 6}))
        self.assertNotIn("derivatives", [spec[0] for spec in stages.slow_stages(self.hub, {})])


class LegacyTests(Base):
    def test_legacy_records_are_held_once_and_do_not_proceed(self):
        job_id = runner.submit(self.box, "旧形式の下書き", "event-draft")       # 照合情報も出典 ID もない
        self.assertNotIn("source_ids", runner.job_meta(self.box, "pending", job_id))
        self.proposal("pold", origin="events", source_ids=None)
        row = self.read("pold")
        del row["source_ids"]
        (self.queue / "pold.json").write_text(json.dumps(row, ensure_ascii=False), encoding="utf-8")
        self.proposal("pappr", origin="events", status="approved", decision={"at": "x", "by": "u", "reason": "r"})
        row = self.read("pappr")
        del row["source_ids"]
        (self.queue / "pappr.json").write_text(json.dumps(row, ensure_ascii=False), encoding="utf-8")
        prompt = self.evaluation()                                          # 根拠の locations がない旧評価
        self.assertEqual(self.inventory()["state"], "complete")
        self.assertTrue((self.box / "held" / "unguarded" / f"{job_id}.md").is_file())
        self.assertFalse((self.box / "pending" / f"{job_id}.md").exists())
        self.assertTrue(prompt.exists(), "出典不明の保留は削除しない")
        first = self.state()
        held = {key: row["since"] for key, row in first["holds"].items()}
        self.assertEqual({row["reason"] for row in first["holds"].values()}, {"legacy_unknown"})
        self.assertEqual(len(first["holds"]), 4)                            # 依頼・提案 2 件・評価
        marks = {pid: self.read(pid)["source_held"] for pid in ("pold", "pappr")}
        evaluation = goalie.read_json(goalie.discovery.index_dir(self.hub) / "evaluation.json", {})
        self.assertEqual(evaluation["source_held"]["reason"], "legacy_unknown")
        # 2 回目（次の日の棚卸し）でも隔離・刻印は一度だけ。初回時刻は変わらない。
        later = NOW + dt.timedelta(days=1)
        self.assertEqual(self.inventory(now=later)["state"], "complete")
        second = self.state()
        self.assertEqual({key: row["since"] for key, row in second["holds"].items()}, held)
        self.assertEqual(second["quarantined"], first["quarantined"])
        self.assertEqual({pid: self.read(pid)["source_held"] for pid in ("pold", "pappr")}, marks)
        self.assertEqual(len(list((self.box / "held" / "unguarded").glob("*.md"))), 1)
        # 送信・承認・claim に進まない。
        self.assertIsNone(runner.claim_next(self.box))
        self.assertEqual(goalie.proposal_sources(self.hub, self.read("pold"))[1], "missing")
        path = self.queue / "pappr.json"
        self.assertEqual(goalie.registration_held(self.hub, path, self.read("pappr")), goalie.SOURCE_HELD["missing"])
        code = quiet(goalie.main, ["proposal", "approve", "--dir", str(self.hub), "pold", "--reason", "ok"])
        self.assertNotEqual(code, 0)
        self.assertEqual(self.read("pold")["status"], "pending")

    def test_legacy_work_is_held_and_not_started(self):
        work_id = quiet(goalie.register_work, self.hub, "旧い仕事", NOW.timestamp(), source="discovery")
        folder = goalie.work_dir(self.hub, work_id)
        self.assertEqual(self.inventory()["state"], "complete")
        state = goalie.load_work_state(folder)
        self.assertEqual(state["source_held"]["reason"], "legacy_unknown")
        self.assertEqual(goalie.work_source_status(state), "missing")
        since = state["source_held"]["since"]
        self.inventory(now=NOW + dt.timedelta(days=1))
        self.assertEqual(goalie.load_work_state(folder)["source_held"]["since"], since)


class RestrictionTests(Base):
    def test_restricting_post_stops_job_prompt_and_proposal(self):
        a = self.post("a")
        job_id = self.guarded_job(a)
        self.proposal("pa", a)
        prompt = self.evaluation(a)
        self.assertEqual(self.inventory()["state"], "complete")
        self.assertEqual(self.state()["holds"], {})
        self.restrict(a)
        # 逆引き: 版の台帳が非共有になった投稿を検知した時点で止める（棚卸しを待たない）。
        quiet(posts.load, self.hub)
        self.assertTrue((self.box / "tmp" / f"{job_id}.withdrawn.md").is_file())
        self.assertFalse((self.box / "pending" / f"{job_id}.md").exists())
        self.assertFalse(prompt.exists())
        self.assertEqual(self.read("pa")["visibility"], "private")
        self.assertIn("proposal:pa", self.state()["dirty"])
        # 棚卸しで検証して記録する。共有側の表示には題・出典 ID を出さない。
        self.assertEqual(self.inventory(now=NOW + dt.timedelta(minutes=1))["state"], "complete")
        shown = "\n".join(derivatives.doctor_lines(self.hub, NOW) + derivatives.today_lines(self.hub, NOW))
        for secret in (a, "a.md", TITLE, "pa", job_id):
            self.assertNotIn(secret, shown)

    def test_inventory_recovers_when_reverse_lookup_was_missed(self):
        a = self.post("a")
        job_id = self.guarded_job(a)
        self.proposal("pa", a)
        self.restrict(a)
        with patch.object(derivatives, "on_restricted", return_value=[]):   # 検知を取りこぼした
            quiet(posts.load, self.hub)
        self.assertTrue((self.box / "pending" / f"{job_id}.md").exists())
        self.assertEqual(self.inventory()["state"], "complete")
        self.assertTrue((self.box / "tmp" / f"{job_id}.withdrawn.md").is_file())
        self.assertEqual(self.read("pa")["visibility"], "private")

    def test_running_job_is_not_withdrawn_or_reissued(self):
        a = self.post("a")
        job_id = self.guarded_job(a)
        (self.box / "pending" / f"{job_id}.md").replace(self.box / "running" / f"{job_id}.md")
        self.restrict(a)
        with patch.object(derivatives, "on_restricted", return_value=[]):
            quiet(posts.load, self.hub)
        self.inventory()
        self.assertTrue((self.box / "running" / f"{job_id}.md").is_file())
        self.assertEqual(self.state()["holds"][f"job:{job_id}"]["reason"], "sent")

    def test_shared_digest_with_restricted_source_is_retracted(self):
        self.prepare_wiki()
        self.digest_config(enabled=True)
        keep = self.post("keep", body="デプロイの件", title="公開の題")
        hidden = self.post("hide", body="デプロイの秘密の本文XYZ", title="秘密の題ABC")
        quiet(knowledge_digest.run, self.hub, now=NOW)
        self.digest_config(enabled=False)
        note = next((self.wiki / "digest").glob("*.md"))
        edited = note.read_text(encoding="utf-8").replace(knowledge_digest.END, "区切りの中の手書き\n" + knowledge_digest.END)
        note.write_text(edited + "\n## 手書き\n残したいメモ\n", encoding="utf-8")
        self.restrict(hidden)
        with patch.object(derivatives, "on_restricted", return_value=[]):
            quiet(posts.load, self.hub)
        self.inventory()
        shared = self.shared_wiki_text()
        kept = shared + "".join(path.read_text(encoding="utf-8") for path in self.backups())
        self.assertIn("keep", shared)
        self.assertIn("残したいメモ", kept)
        self.assertIn("区切りの中の手書き", kept)
        self.assert_no_secrets(shared + self.shown(), hidden, "hide.md", "秘密の題ABC", "秘密の本文XYZ")
        self.assertFalse(any(row.get("reason") == "shared_residual" for row in self.state()["holds"].values()))
        self.assertEqual(knowledge_digest.run(self.hub, now=NOW)["state"], "disabled")
        self.post("fresh", body="新しい話題の本文", title="新しい題")
        quiet(knowledge_digest.retract, self.hub, now=NOW)
        self.assertNotIn("新しい題", self.shared_wiki_text())


class CursorReviewTests(Base):
    def test_restriction_during_chunked_inventory_is_not_completed(self):
        a = self.post("a")
        job_id = self.guarded_job(a)
        self.proposal("pa", a)
        self.proposal("pb")
        self.assertEqual(self.inventory(chunk=2)["state"], "partial")   # 依頼・提案が照合済みになる
        self.restrict(a)
        while self.inventory(chunk=2)["state"] != "complete":
            pass
        self.assertTrue((self.box / "tmp" / f"{job_id}.withdrawn.md").is_file())
        self.assertEqual(self.read("pa")["visibility"], "private")
        self.assertEqual(self.state()["holds"], {})

    def test_deletion_and_version_change_are_reverse_looked_up(self):
        a = self.post("a")
        job_id = self.guarded_job(a)
        quiet(posts.load, self.hub)
        post_file(self.public, "a.md", id="a", body="書き換えた本文", title=TITLE)   # 版違い
        quiet(posts.load, self.hub)
        self.assertTrue((self.box / "tmp" / f"{job_id}.withdrawn.md").is_file())

    def test_old_post_evidence_is_restricted_without_source_ids(self):
        a = self.post("a")
        for pid, source in (("pa", {"kind": "info_feed"}),
                            ("pc", {"kind": "post_feed"}),
                            ("pb", {"roots": [{"collector": "info_intake"}]})):
            evidence = dict(source, locations=[a], content_hash=self.item(a)["content_hash"])
            row = self.proposal(pid, a, source_ids=[], evidence=[evidence])
            self.assertEqual(posts.proposal_hashes(row), {a: evidence["content_hash"]})
            self.assertEqual(derivatives.proposal_ids(row), [a])
        self.restrict(a)
        self.inventory()
        for pid in ("pa", "pb", "pc"):
            self.assertEqual(self.read(pid)["visibility"], "private")

    def test_empty_source_ids_does_not_hide_evidence(self):
        a = self.post("a")
        row = self.proposal("pa", a, source_ids=[])
        self.assertEqual(derivatives.proposal_ids(row), [a])
        self.assertEqual(derivatives.evaluation_ids(
            {"source_ids": [], "sources": {"x": row["evidence"]}}), [a])
        work = {"discovery_origin": {"source_ids": [], "intake_versions": {"pa": {a: "h"}}}}
        self.assertEqual(derivatives.work_ids(work), [a])
        meta = {"source_ids": [], "intake_guard": {"identities": [a]}}
        self.assertEqual(derivatives.job_ids(self.box, "x-event-draft", meta), [a])
        self.restrict(a)
        with patch.object(derivatives, "on_restricted", return_value=[]):
            quiet(posts.load, self.hub)
        self.inventory()
        self.assertEqual(self.read("pa")["visibility"], "private")

    def test_unknown_or_old_feed_origin_without_ids_is_held(self):
        self.assertEqual(derivatives.proposal_ids({}), [])
        self.assertEqual(derivatives.proposal_ids({"origin": "knowledge"}), [])
        self.assertIsNone(derivatives.proposal_ids({"origin": "events"}))
        self.assertIsNone(derivatives.proposal_ids({"origin": "feed"}))
        self.assertIsNone(derivatives.proposal_ids({"origin": "other"}))

    def test_unreadable_proposal_warns_and_is_not_completed(self):
        path = self.queue / "broken.json"
        path.write_text("{壊れた", encoding="utf-8")
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            result = derivatives.run(self.hub, now=NOW)
        self.assertEqual(result["state"], "partial")
        self.assertIn("提案を読めません", err.getvalue())
        self.assertEqual(self.state()["failures"]["proposal:broken"]["reason"], "unreadable")


class JustInTimeUnionTests(Base):
    def test_shared_job_stops_when_its_post_turns_private_even_if_private_goes_to_copilot(self):
        path = self.hub / posts.CONFIG
        data = json.loads(path.read_text(encoding="utf-8"))
        data["posts"]["allow_private_copilot"] = True   # 非共有も渡す明示
        path.write_text(json.dumps(data), encoding="utf-8")
        a, b = self.post("a"), self.post("b")
        stopped, kept = self.guarded_job(a), self.guarded_job(b)
        self.restrict(a)
        self.inventory()
        self.assertTrue((self.box / "tmp" / f"{stopped}.withdrawn.md").is_file())
        self.assertTrue((self.box / "pending" / f"{kept}.md").is_file())

    def test_source_ids_only_job_and_proposal_are_stopped_before_inventory(self):
        a = self.post("a")
        job_id = runner.submit(self.box, "sensitive text", source_ids=[a])   # intake_guard なし
        self.proposal("pa", origin="events", source_ids=[a], evidence=[], signal_ids=[])
        # 版の記録が無いので、公開のままでも許可にせず保留する。
        self.assertIsNone(runner.claim_next(self.box))
        self.assertEqual(goalie.proposal_sources(self.hub, self.read("pa"))[1], "missing")
        self.restrict(a)
        quiet(posts.load, self.hub)                 # 逆引きで止まる（棚卸しを待たない）
        self.assertTrue((self.box / "tmp" / f"{job_id}.withdrawn.md").is_file())
        self.assertIsNone(runner.claim_next(self.box))
        self.assertEqual(goalie.proposal_sources(self.hub, self.read("pa")), ("private", "missing"))
        self.inventory()
        self.assertEqual(self.read("pa")["visibility"], "private")

    def test_reverse_lookup_failure_survives_lock_contention(self):
        a = self.post("a")
        job_id = self.guarded_job(a)
        self.inventory()
        self.restrict(a)
        real_check = derivatives._check

        def fail(ctx, rec):
            raise derivatives.Failure("stop_failed")

        # 状態ファイルのロックが競合していても、受け口に残って次回必ず処理される。
        with runner.result_export_lock(derivatives._lock_path(self.hub)):
            with patch.object(derivatives, "_check", side_effect=fail):
                quiet(posts.load, self.hub)
            self.assertTrue(derivatives.inbox_path(self.hub).exists())
            self.assertTrue(derivatives.due(self.state(), NOW, self.hub))
            line, = derivatives.today_lines(self.hub, NOW)
            self.assertIn("停止・隔離の失敗 1 件", line)
        self.assertEqual(self.inventory()["state"], "complete")   # 受け口を取り込んで止め直す
        self.assertTrue((self.box / "tmp" / f"{job_id}.withdrawn.md").is_file())
        self.assertEqual(derivatives._inbox_files(self.hub), [])
        self.assertEqual(derivatives.today_lines(self.hub, NOW), [])


class InboxTests(Base):
    def test_inbox_save_failure_does_not_commit_version_ledger(self):
        a = self.post("a")
        job_id = self.guarded_job(a)
        quiet(posts.load, self.hub)
        self.restrict(a)
        with patch.object(derivatives, "_append_inbox", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                posts.load(self.hub)
        ledger = json.loads((self.hub / ".goalie/discovery/intake-versions.json").read_text(encoding="utf-8"))
        self.assertEqual(ledger["versions"][a]["visibility"], "public")   # 版の台帳は進んでいない
        self.assertTrue((self.box / "pending" / f"{job_id}.md").exists())
        self.assertIsNone(runner.claim_next(self.box))                     # 出典依存の処理は止まる
        quiet(posts.load, self.hub)                                       # 保存できるようになれば逆引きする
        self.assertTrue((self.box / "tmp" / f"{job_id}.withdrawn.md").is_file())

    def test_event_files_survive_inventory_during_publish(self):
        derivatives.record_restricted(self.hub, ["teams:general:a"])
        real_replace = derivatives.os.replace
        done = []

        def interleaved(src, dst):
            if not done:
                done.append(True)
                self.inventory()                       # 公開の直前に棚卸しが割り込む
            return real_replace(src, dst)

        with patch.object(derivatives.os, "replace", side_effect=interleaved):
            derivatives.record_restricted(self.hub, ["teams:general:b"])
        records, broken, _read = derivatives._inbox_records(self.hub)
        self.assertEqual(broken, [])
        self.assertEqual([row["restricted"] for row in records], [["teams:general:b"]])   # 2 件目は消えない
        self.assertTrue(derivatives.due(self.state(), NOW, self.hub))
        self.inventory()
        self.assertEqual(derivatives._inbox_files(self.hub), [])

    def test_broken_inbox_is_held_not_completed(self):
        folder = derivatives.inbox_path(self.hub)
        folder.mkdir(parents=True, exist_ok=True)
        broken = folder / "broken.json"
        broken.write_text("{壊れた", encoding="utf-8")
        self.assertEqual(self.inventory()["state"], "partial")
        self.assertTrue(broken.exists())               # 未処理として残す
        self.assertEqual(self.state()["last_complete_at"], "")
        line, = derivatives.today_lines(self.hub, NOW)
        self.assertIn("停止・隔離の失敗 1 件", line)
        broken.unlink()
        self.assertEqual(self.inventory()["state"], "complete")


    def test_inbox_published_after_read_is_not_deleted_unread(self):
        derivatives.record_restricted(self.hub, ["teams:general:a"])
        real_records = derivatives._inbox_records
        done = []

        def interleaved(hub):
            result = real_records(hub)
            if not done:
                done.append(True)
                derivatives.record_restricted(self.hub, ["teams:general:b"])   # 読み込み直後に公開
            return result

        with patch.object(derivatives, "_inbox_records", side_effect=interleaved):
            result = self.inventory()
        self.assertEqual(result["state"], "partial")                            # 未処理が残るので完走しない
        records, broken, _read = real_records(self.hub)
        self.assertEqual([row["restricted"] for row in records], [["teams:general:b"]])
        self.assertEqual(self.inventory()["state"], "complete")
        self.assertEqual(derivatives._inbox_files(self.hub), [])

    def test_broken_or_malformed_inbox_blocks_source_dependent_claim(self):
        a = self.post("a")
        self.guarded_job(a)
        ordinary = runner.submit(self.box, "通常の依頼")
        folder = derivatives.inbox_path(self.hub)
        folder.mkdir(parents=True, exist_ok=True)
        for name, body in (("broken.json", "{broken"), ("empty.json", "{}")):
            file = folder / name
            file.write_text(body, encoding="utf-8")
            claimed = runner.claim_next(self.box)
            self.assertEqual(claimed, ordinary)          # 通常依頼は進む
            runner.finish(self.box, ordinary, "done", "ok")
            self.assertIsNone(runner.claim_next(self.box))  # 出典依存の依頼は返らない
            self.assertEqual(self.inventory()["state"], "partial")
            self.assertTrue(file.exists())                  # 不正な受け口は残して確認待ち
            file.unlink()
            ordinary = runner.submit(self.box, "通常の依頼2")
        self.assertIsNotNone(runner.claim_next(self.box))


    def test_broken_inbox_blocks_proposal_approve_and_export(self):
        a = self.post("a")
        self.proposal("p1", identity=a, origin="events")
        self.assertEqual(goalie.proposal_sources(self.hub, self.read("p1")), ("public", "ok"))
        folder = derivatives.inbox_path(self.hub)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "empty.json").write_text("{}", encoding="utf-8")
        self.assertEqual(goalie.proposal_sources(self.hub, self.read("p1")), ("public", "missing"))
        code = quiet(goalie.main, ["proposal", "approve", "--dir", str(self.hub), "p1", "--reason", "確認"])
        self.assertNotEqual(code, 0)
        self.assertEqual(self.read("p1")["status"], "pending")
        (folder / "empty.json").unlink()
        self.assertEqual(goalie.proposal_sources(self.hub, self.read("p1")), ("public", "ok"))


class InventoryTests(Base):
    def test_chunks_resume_without_double_processing_and_requeue_changes(self):
        for n in range(5):
            self.proposal(f"p{n}")
        seen = []
        real = derivatives._check

        def counting(ctx, rec):
            seen.append(rec.key)
            return real(ctx, rec)

        with patch.object(derivatives, "_check", side_effect=counting):
            self.assertEqual(self.inventory(chunk=2)["state"], "partial")
            self.assertEqual(self.state()["last_complete_at"], "")
            self.assertEqual(self.inventory(chunk=2)["state"], "partial")
            # 処理済みの 1 件が途中で変わった → 差分キューに戻る。
            self.proposal("p0", status="rejected")
            result = self.inventory(chunk=1)
            self.assertEqual(result["state"], "partial")
            self.assertEqual(seen[-1], "proposal:p0")
            self.assertEqual(self.state()["last_complete_at"], "")
            self.proposal("p9")                                  # 増えた対象も同じ実行で照合する
            while self.inventory(chunk=2)["state"] != "complete":
                pass
        self.assertEqual(sorted(seen), sorted([f"proposal:p{n}" for n in range(5)] + ["proposal:p0", "proposal:p9"]))
        data = self.state()
        self.assertEqual(data["last_complete_at"], NOW.isoformat(timespec="seconds"))
        self.assertIsNone(data["run"])
        self.assertEqual(data["last_result"]["total"], 6)

    def test_missing_source_is_held_not_deleted(self):
        a = self.post("a")
        job_id = self.guarded_job(a)
        self.proposal("pa", a)
        (self.public / "a.md").unlink()                          # 欠落（削除の明示ではない）
        self.inventory()
        self.assertTrue((self.box / "pending" / f"{job_id}.md").is_file())
        self.assertTrue((self.queue / "pa.json").is_file())
        self.assertEqual({row["reason"] for row in self.state()["holds"].values()}, {"missing"})

    def test_failures_are_recorded_and_counted_until_complete(self):
        a = self.post("a")
        self.proposal("pa", a)
        config = self.hub / ".goalie/config/goalie.json"
        good = config.read_text(encoding="utf-8")
        config.write_text(json.dumps({"posts": {"public": "壊れた値"}}), encoding="utf-8")
        for expected in (1, 2):
            self.assertEqual(self.inventory()["state"], "partial")
            data = self.state()
            self.assertEqual(data["failures"]["proposal:pa"]["reason"], "intake_config")
            self.assertEqual(data["consecutive_failures"], expected)
            self.assertEqual(data["last_complete_at"], "")
        config.write_text(good, encoding="utf-8")
        self.assertEqual(self.inventory()["state"], "complete")
        data = self.state()
        self.assertEqual((data["failures"], data["consecutive_failures"]), ({}, 0))

    def test_due_and_cli(self):
        self.assertTrue(derivatives.due(self.state(), NOW))
        self.inventory()
        self.assertFalse(derivatives.due(self.state(), NOW + dt.timedelta(hours=1)))
        self.assertTrue(derivatives.due(self.state(), NOW + dt.timedelta(hours=25)))
        self.assertEqual(quiet(derivatives.run, self.hub, if_due=True, now=NOW + dt.timedelta(hours=1)),
                         {"state": "not_due"})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(goalie.main(["system", "derivatives", "status", "--dir", str(self.hub)]), 0)
        self.assertIn("未照合 0 件", out.getvalue())


class StopFailureTests(Base):
    def test_quarantine_failure_is_not_success_and_shows_in_today_at_once(self):
        a = self.post("a")
        job_id = self.guarded_job(a)
        self.restrict(a)
        with patch.object(derivatives, "on_restricted", return_value=[]):
            quiet(posts.load, self.hub)
        real_replace = derivatives.os.replace

        def refuse(src, dst):
            if str(dst).endswith(".withdrawn.md"):
                raise OSError("locked")
            return real_replace(src, dst)

        with patch.object(derivatives.os, "replace", side_effect=refuse):
            result = self.inventory()
        self.assertEqual(result["state"], "partial")          # 止められなかった回を成功にしない
        self.assertTrue((self.box / "pending" / f"{job_id}.md").exists())
        self.assertEqual(self.state()["failures"][f"job:{job_id}"]["reason"], "stop_failed")
        line, = derivatives.today_lines(self.hub, NOW)        # 連続失敗を待たず即時、件数だけ
        self.assertIn("停止・隔離の失敗 1 件", line)
        self.assertNotIn(job_id, line)
        self.assertTrue(derivatives.doctor_lines(self.hub, NOW)[0].startswith("警告 "))
        self.assertEqual(self.inventory()["state"], "complete")   # 次の回に止め直せる
        self.assertEqual(derivatives.today_lines(self.hub, NOW), [])

    def test_held_record_recovers_when_source_ids_are_supplied(self):
        a = self.post("a")
        self.proposal("pold", origin="events", source_ids=None)
        row = self.read("pold")
        del row["source_ids"]
        (self.queue / "pold.json").write_text(json.dumps(row, ensure_ascii=False), encoding="utf-8")
        self.inventory()
        self.assertEqual(goalie.proposal_sources(self.hub, self.read("pold"))[1], "missing")
        row = self.read("pold")                               # 人が正しい出典 ID を入れた場合だけ復旧する
        row["source_ids"] = [a]
        row["evidence"] = [{"kind": "post_event", "locations": [a],
                            "content_hash": self.item(a)["content_hash"]}]
        (self.queue / "pold.json").write_text(json.dumps(row, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(goalie.proposal_sources(self.hub, self.read("pold"))[1], "ok")
        self.inventory(now=NOW + dt.timedelta(days=1))
        self.assertEqual(self.state()["holds"], {})


class DisplayTests(Base):
    def edit(self, **changes):
        data = self.state()
        data.update(changes)
        derivatives.save_state(self.hub, data)

    def test_doctor_always_and_today_only_when_needed(self):
        self.assertEqual(derivatives.today_lines(self.hub, NOW), [])
        line, = derivatives.doctor_lines(self.hub, NOW)
        self.assertTrue(line.startswith("正常 派生物の出典照合"))
        self.assertIn("未完走", line)
        self.proposal("p1")
        self.proposal("p2")
        self.inventory(chunk=1)
        self.assertEqual(derivatives.today_lines(self.hub, NOW), [], "正常な分割処理の途中は出さない")
        self.assertIn("未照合 1 件", derivatives.doctor_lines(self.hub, NOW)[0])
        self.inventory()
        self.edit(holds={"proposal:p1": {"kind": "proposal", "reason": "missing", "since": "x"}})
        line, = derivatives.today_lines(self.hub, NOW)
        self.assertIn("確認待ち 1 件", line)
        self.assertNotIn("p1", line)
        self.assertTrue(derivatives.doctor_lines(self.hub, NOW)[0].startswith("正常 "), "保留だけでは異常にしない")
        self.edit(holds={}, consecutive_failures=3)
        self.assertIn("連続失敗 3 回", derivatives.today_lines(self.hub, NOW)[0])
        self.assertTrue(derivatives.doctor_lines(self.hub, NOW)[0].startswith("警告 "))
        self.edit(consecutive_failures=2)
        self.assertEqual(derivatives.today_lines(self.hub, NOW), [])
        self.edit(consecutive_failures=0, last_complete_at=(NOW - dt.timedelta(hours=49)).isoformat())
        self.assertIn("期限超過", derivatives.today_lines(self.hub, NOW)[0])
        self.assertTrue(derivatives.doctor_lines(self.hub, NOW)[0].startswith("警告 "))
        self.edit(last_complete_at=(NOW - dt.timedelta(hours=30)).isoformat())
        self.assertEqual(derivatives.today_lines(self.hub, NOW), [])

    def test_today_does_not_double_count_same_failure(self):
        self.inventory()
        self.edit(holds={"digest:abc": {"kind": "digest", "reason": "shared_residual", "since": "x"}},
                  failures={"digest:abc": {"reason": "stop_failed", "at": "x", "count": 1}})
        line, = derivatives.today_lines(self.hub, NOW)
        self.assertIn("停止・隔離の失敗 1 件", line)
        self.assertNotIn("確認待ち", line)
        derivatives.record_restricted(self.hub, ["teams:general:a"])
        folder = derivatives.inbox_path(self.hub)
        (folder / "fail.json").write_text(json.dumps({"failed": ["digest:abc"]}), encoding="utf-8")
        line, = derivatives.today_lines(self.hub, NOW)
        self.assertIn("停止・隔離の失敗 1 件", line)
        self.assertNotIn("digest:abc", line)


class RetractionAuditTests(Base):
    def seed_digest(self, *posts, enabled=True):
        self.prepare_wiki()
        self.digest_config(enabled=True)
        ids = [self.post(ident, body=body, title=title) for ident, body, title in posts]
        quiet(knowledge_digest.run, self.hub, now=NOW)
        self.digest_config(enabled=enabled)
        notes = list((self.wiki / "digest").glob("*.md"))
        self.assertTrue(notes)
        return ids, notes[0]

    def test_last_public_source_is_backed_up_and_idempotent(self):
        hidden, = self.seed_digest(("only", "デプロイの件", "秘密の題ABC"), enabled=False)[0]
        note = next((self.wiki / "digest").glob("*.md"))
        handwritten = note.read_text(encoding="utf-8") + "\n## 手書き\n残したいメモ\n"
        note.write_text(handwritten, encoding="utf-8")
        self.restrict(hidden)
        self.inventory()
        self.assertFalse(note.exists())
        self.assertTrue(any("残したいメモ" in path.read_text(encoding="utf-8") for path in self.backups()))
        copies = [path.read_bytes() for path in self.backups()]
        self.inventory(now=NOW + dt.timedelta(minutes=1))
        self.assertEqual([path.read_bytes() for path in self.backups()], copies)
        self.assert_no_secrets(self.shared_wiki_text() + self.shown(), hidden, "秘密の題ABC", "only.md")

    def test_backup_failure_is_retried_and_today_clears(self):
        hidden, = self.seed_digest(("only", "デプロイの件", "秘密の題ABC"), enabled=False)[0]
        note = next((self.wiki / "digest").glob("*.md"))
        original = note.read_text(encoding="utf-8")
        self.restrict(hidden)
        (self.hub / knowledge_digest.BACKUP).parent.mkdir(parents=True, exist_ok=True)
        (self.hub / knowledge_digest.BACKUP).write_text("使えない", encoding="utf-8")
        with patch("knowledge_digest.prepare_private", return_value="除外を確認できません"):
            result = self.inventory()
        self.assertEqual(result["state"], "partial")
        self.assertEqual(note.read_text(encoding="utf-8"), original)
        line, = derivatives.today_lines(self.hub, NOW)
        self.assertIn("停止・隔離の失敗", line)
        self.assert_no_secrets(line + self.shown(), hidden, "秘密の題ABC", "only")
        (self.hub / knowledge_digest.BACKUP).unlink()
        self.assertEqual(self.inventory(now=NOW + dt.timedelta(minutes=1))["state"], "complete")
        self.assertFalse(note.exists())
        self.assertEqual(derivatives.today_lines(self.hub, NOW), [])

    def test_interrupt_resume_repairs_ledger_and_notes(self):
        keep, hidden = self.seed_digest(("keep", "デプロイの件", "公開の題"),
                                        ("hide", "デプロイの秘密の本文XYZ", "秘密の題ABC"), enabled=False)[0]
        note = next((self.wiki / "digest").glob("*.md"))
        original = note.read_text(encoding="utf-8") + "\n## 手書き\n残したいメモ\n"
        note.write_text(original, encoding="utf-8")
        ledger_path = self.hub / ".goalie/knowledge-digest.json"
        ledger = ledger_path.read_text(encoding="utf-8")
        self.restrict(hidden)
        # ノートだけ消えて台帳が残る
        note.unlink()
        self.inventory()
        self.assertTrue(list((self.wiki / "digest").glob("*.md")))
        self.assert_no_secrets(self.shared_wiki_text(), hidden, "秘密の題ABC", "秘密の本文XYZ")
        # 台帳が進んだあと旧ノートが復活する
        quiet(knowledge_digest.retract, self.hub, now=NOW)
        revived = self.wiki / "digest" / "復活.md"
        revived.write_text(original, encoding="utf-8")
        self.inventory(now=NOW + dt.timedelta(minutes=1))
        self.assertFalse(revived.exists())
        self.assertTrue(any("残したいメモ" in path.read_text(encoding="utf-8") for path in self.backups())
                        or "残したいメモ" in self.shared_wiki_text())
        # 台帳が欠落して共有ノートだけ残る
        current = next((self.wiki / "digest").glob("*.md"))
        current.write_text(original, encoding="utf-8")
        ledger_path.unlink()
        self.inventory(now=NOW + dt.timedelta(minutes=2))
        self.assertFalse(current.exists())
        self.assert_no_secrets(self.shared_wiki_text() + self.shown(), hidden, "秘密の題ABC", "秘密の本文XYZ")
        # 共有ノートが欠落しても再実行で残存扱いにしない
        for path in (self.wiki / "digest").glob("*.md"):
            path.unlink()
        self.assertEqual(self.inventory(now=NOW + dt.timedelta(minutes=3))["state"], "complete")
        self.assertFalse(any(row.get("reason") == "shared_residual" for row in self.state()["holds"].values()))
        self.assertTrue(any("keep" in path.read_text(encoding="utf-8") for path in self.backups()))

    def test_missing_source_is_held_until_it_returns(self):
        identity, = self.seed_digest(("keep", "デプロイの件", "公開の題"), enabled=False)[0]
        note = next((self.wiki / "digest").glob("*.md"))
        text = note.read_text(encoding="utf-8")
        (self.public / "keep.md").unlink()
        self.inventory()
        self.assertEqual(note.read_text(encoding="utf-8"), text)
        self.assertEqual([row["reason"] for row in self.state()["holds"].values()], ["shared_residual"])
        self.post("keep", body="デプロイの件", title="公開の題")
        self.inventory(now=NOW + dt.timedelta(minutes=1))
        self.assertEqual(self.state()["holds"], {})
        self.assertTrue(note.exists())
        self.assertIn("keep", identity)

    def test_events_off_privatizes_state_and_preserves_note(self):
        self.prepare_wiki()
        hidden = self.post("hide", body="秘密の本文XYZ", title="秘密の題ABC")
        event_id = "fe-hide1"
        note = self.vault / "agent" / "events" / "event.md"
        body = "人が書いた本文\n"
        raw = ("---\nvisibility: public\nnote_type: goalie-event\nevent_id: %s\ntitle: 秘密の題ABC\n"
               "custom: 残す\n---\n%s" % (event_id, body))
        note.write_bytes(b"\xef\xbb\xbf" + raw.replace("\n", "\r\n").encode("utf-8"))
        state = {"version": 1, "items": {}, "keys": {}, "drafts": {}, "pruned": {},
                 "events": {event_id: {"identities": [hidden], "source_ids": [hidden], "visibility": "public",
                                       "note": "agent/events/event.md", "propose": {}, "status": "未完了"}}}
        path = goalie.layout.at(self.hub, event_list.STATE)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        self.restrict(hidden)
        original = note.read_bytes()
        self.assertEqual(self.inventory()["state"], "partial")
        self.assertEqual(note.read_bytes(), original)
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(saved["events"][event_id]["visibility"], "private")
        updated = note.read_bytes()
        self.assertTrue(updated.startswith(b"\xef\xbb\xbf"))
        self.assertIn(b"\r\n", updated)
        text = updated.decode("utf-8-sig").replace("\r\n", "\n")
        self.assertIn("visibility: public", text)
        self.assertIn("custom: 残す", text)
        self.assertIn(body, text)
        again = note.read_bytes()
        self.inventory(now=NOW + dt.timedelta(minutes=1))
        self.assertEqual(note.read_bytes(), again)
        note.unlink()
        saved["events"][event_id]["visibility"] = "public"
        path.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
        self.inventory(now=NOW + dt.timedelta(minutes=2))
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["events"][event_id]["visibility"], "private")
        self.assert_no_secrets(self.shown(), hidden, "秘密の題ABC", "秘密の本文XYZ")

    def test_locks_do_not_deadlock_and_wait_for_sync(self):
        hidden, = self.seed_digest(("only", "デプロイの件", "秘密の題ABC"), enabled=False)[0]
        self.restrict(hidden)
        lock = goalie.layout.at(self.hub, knowledge_digest.LOCK)
        with runner.result_export_lock(lock):
            result = self.inventory()
        self.assertIn(result["state"], ("complete", "partial"))
        self.assertTrue(any(row.get("reason") == "awaiting_sync" for row in self.state()["holds"].values())
                        or result["failed"] or not list((self.wiki / "digest").glob("*.md")))
        self.inventory(now=NOW + dt.timedelta(minutes=1))
        self.assertFalse(list((self.wiki / "digest").glob("*.md")))

        self.prepare_wiki()
        event_id = "fe-lock"
        note = self.vault / "agent" / "events" / "lock.md"
        note.write_text("---\nvisibility: public\nnote_type: goalie-event\nevent_id: %s\n---\n本文\n" % event_id,
                        encoding="utf-8")
        state = {"version": 1, "items": {}, "keys": {}, "drafts": {}, "pruned": {},
                 "events": {event_id: {"identities": [hidden], "source_ids": [hidden], "visibility": "public",
                                       "note": "agent/events/lock.md", "propose": {}}}}
        path = goalie.layout.at(self.hub, event_list.STATE)
        path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        with goalie.locked(self.hub, wait=0):
            self.inventory(now=NOW + dt.timedelta(minutes=2))
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["events"][event_id]["visibility"], "public")
        self.assertTrue(any(row.get("reason") == "awaiting_sync" for row in self.state()["holds"].values()))
        self.inventory(now=NOW + dt.timedelta(minutes=3))
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["events"][event_id]["visibility"], "private")

    def test_residual_keeps_inventory_due_until_cleared(self):
        identity, = self.seed_digest(("keep", "デプロイの件", "公開の題"), enabled=False)[0]
        self.inventory()
        self.assertFalse(derivatives.due(self.state(), NOW + dt.timedelta(hours=1), self.hub))
        (self.public / "keep.md").unlink()
        self.inventory(now=NOW + dt.timedelta(minutes=1))
        self.assertTrue(derivatives.due(self.state(), NOW + dt.timedelta(minutes=2), self.hub))
        self.post("keep", body="デプロイの件", title="公開の題")
        self.inventory(now=NOW + dt.timedelta(minutes=3))
        self.assertFalse(derivatives.due(self.state(), NOW + dt.timedelta(hours=1), self.hub))
        self.inventory()
        data = self.state()
        data["holds"] = {"job:legacy": {"kind": "job", "reason": "legacy_unknown", "since": "x"}}
        data["last_complete_at"] = NOW.isoformat(timespec="seconds")
        data["run"] = None
        derivatives.save_state(self.hub, data)
        self.assertFalse(derivatives.due(self.state(), NOW + dt.timedelta(hours=1), self.hub))
        self.assertIn("keep", identity)

    def test_revived_shared_note_is_rechecked_without_waiting_a_day(self):
        hidden, = self.seed_digest(("only", "デプロイの件", "秘密の題ABC"), enabled=False)[0]
        note = next((self.wiki / "digest").glob("*.md"))
        original = note.read_text(encoding="utf-8")
        self.restrict(hidden)
        self.inventory()
        self.assertFalse(note.exists())
        self.assertFalse(derivatives.due(self.state(), NOW + dt.timedelta(hours=1), self.hub))
        note.write_text(original, encoding="utf-8")       # 同期・復元で共有側に戻った
        self.assertTrue(derivatives.due(self.state(), NOW + dt.timedelta(hours=1), self.hub))
        result = quiet(derivatives.run, self.hub, if_due=True, now=NOW + dt.timedelta(hours=1))
        self.assertEqual(result["state"], "complete")
        self.assertFalse(note.exists())
        self.assert_no_secrets(self.shared_wiki_text() + self.shown(), hidden, "秘密の題ABC")

    def test_unverifiable_shared_note_is_not_counted_as_retracted(self):
        hidden, = self.seed_digest(("only", "デプロイの件", "秘密の題ABC"), enabled=False)[0]
        note = next((self.wiki / "digest").glob("*.md"))
        self.restrict(hidden)
        # 撤回の後に goalie のまとめでない実体に置き換わったら、完了にせず確認待ちにする。
        real_retract = knowledge_digest.retract
        def replace_after(hub, now=None):
            result = real_retract(hub, now=now)
            note.write_text("---\nvisibility: public\nsource_ids: [%s]\n---\n秘密の題ABC\n"
                            % json.dumps(hidden), encoding="utf-8")
            return result
        with patch.object(knowledge_digest, "retract", side_effect=replace_after):
            result = self.inventory()
        self.assertEqual(result["state"], "partial")
        self.assertTrue(note.exists())
        line, = derivatives.today_lines(self.hub, NOW)
        self.assertIn("停止・隔離の失敗 1 件", line)
        self.assert_no_secrets(line, hidden, "秘密の題ABC")

    def seed_event(self, note_rel="agent/events/event.md", note_bytes=None):
        self.prepare_wiki()
        hidden = self.post("hide", body="秘密の本文XYZ", title="秘密の題ABC")
        event_id = "fe-hide1"
        note = self.vault / note_rel
        note.parent.mkdir(parents=True, exist_ok=True)
        if note_bytes is not None:
            note.write_bytes(note_bytes)
        state = {"version": 1, "items": {}, "keys": {}, "drafts": {}, "pruned": {},
                 "events": {event_id: {"identities": [hidden], "source_ids": [hidden], "visibility": "public",
                                       "note": note_rel, "propose": {}, "status": "未完了"}}}
        path = goalie.layout.at(self.hub, event_list.STATE)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        self.restrict(hidden)
        return hidden, event_id, note, path

    def event_note_bytes(self, event_id="fe-hide1"):
        return ("---\nvisibility: public\nnote_type: goalie-event\nevent_id: %s\n"
                "title: 秘密の題ABC\n---\n秘密の本文XYZ\n" % event_id).encode("utf-8")

    def test_git_tracked_event_note_is_not_counted_as_retracted(self):
        hidden, event_id, note, _path = self.seed_event(note_bytes=self.event_note_bytes())
        subprocess.run(["git", "init", "-q", str(self.vault)], check=True)
        subprocess.run(["git", "-C", str(self.vault), "add", "agent/events/event.md"], check=True)
        result = self.inventory()
        self.assertEqual(result["state"], "partial")
        line, = derivatives.today_lines(self.hub, NOW)
        self.assertIn("停止・隔離の失敗 1 件", line)
        self.assert_no_secrets(line, hidden, "秘密の題ABC", "秘密の本文XYZ")
        self.assertEqual(note.read_bytes(), self.event_note_bytes())
        # 本人が非共有に直しても Git 追跡中は解消しない。
        note.write_bytes(self.event_note_bytes().replace(b"visibility: public", b"visibility: private"))
        self.assertEqual(self.inventory()["state"], "partial")
        # 除外を実効にして追跡を外せば、次の回に解消する（履歴の回収とは扱わない）。
        (self.vault / ".gitignore").write_text("/agent/\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.vault), "rm", "-q", "-f", "--cached", "agent/events/event.md"], check=True)
        self.assertEqual(self.inventory(now=NOW + dt.timedelta(minutes=1))["state"], "complete")
        self.assertIn("visibility: private", note.read_text(encoding="utf-8"))
        self.assertEqual(derivatives.today_lines(self.hub, NOW), [])

    def test_event_note_id_mismatch_is_not_privatized(self):
        hidden, event_id, note, path = self.seed_event(
            note_bytes=self.event_note_bytes("fe-other"))
        result = self.inventory()
        self.assertEqual(result["state"], "partial")
        self.assertIn("visibility: public", note.read_text(encoding="utf-8"))
        self.assertEqual(self.state()["failures"][f"event:{event_id}"]["reason"], "stop_failed")
        self.assert_no_secrets(derivatives.today_lines(self.hub, NOW)[0], hidden, "秘密の題ABC")
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["events"][event_id]["visibility"], "private")

    def test_event_note_symlink_or_unreadable_is_not_retracted(self):
        for kind in ("symlink", "unreadable", "outside", "dirlink"):
            with self.subTest(kind=kind):
                if kind == "outside":
                    hidden, event_id, note, _p = self.seed_event(
                        note_rel="agent/other.md", note_bytes=self.event_note_bytes())
                elif kind == "dirlink":
                    hidden, event_id, note, _p = self.seed_event(note_bytes=self.event_note_bytes())
                    shared = self.base / "shared-events"
                    (self.vault / "agent" / "events").rename(shared)
                    (self.vault / "agent" / "events").symlink_to(shared, target_is_directory=True)
                else:
                    hidden, event_id, note, _p = self.seed_event()
                    if kind == "symlink":
                        target = self.base / "shared-event.md"
                        target.write_bytes(self.event_note_bytes())
                        note.symlink_to(target)
                    else:
                        note.write_bytes(b"\xff\xfe\x00bad")
                result = self.inventory()
                self.assertEqual(result["state"], "partial")
                line, = derivatives.today_lines(self.hub, NOW)
                self.assertIn("停止・隔離の失敗", line)
                self.assert_no_secrets(line, hidden, "秘密の題ABC")

    def test_on_restricted_retriggers_digest_retraction(self):
        hidden, = self.seed_digest(("only", "デプロイの件", "秘密の題ABC"), enabled=False)[0]
        note = next((self.wiki / "digest").glob("*.md"))
        self.restrict(hidden)
        quiet(posts.load, self.hub)
        self.assertFalse(note.exists())
        self.assert_no_secrets(self.shared_wiki_text() + self.shown(), hidden, "秘密の題ABC")


if __name__ == "__main__":
    unittest.main()
