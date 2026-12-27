"""Discovery の提案をワークスペースの仕事へ登録する。"""
import contextlib
import datetime as dt
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import discovery
import goalie


NOW = dt.datetime(2026, 11, 24, 12, tzinfo=dt.timezone.utc)


class WorkspaceBase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.ws = self.root / "workspace"
        self.ts = NOW.timestamp()
        goalie.init_workspace(self.ws, "workspace", self.ts)
        self.sources = self.root / "sources"
        self.sources.mkdir()
        (self.sources / "plan.md").write_text("# 設計\n\n状態: 設計済み・未実装\n", encoding="utf-8")
        self.folder = discovery.index_dir(self.ws)
        self.policy = goalie.load_policy(self.ws)
        self.policy["discovery"] = {
            "enabled": True,
            "collectors": {"plans": {"paths": [str(self.sources)]}, "skill_feedback": {"enabled": False}},
        }
        self.save_policy()
        config = discovery.parse_policy(self.policy, self.ws)
        observed, candidates, _ = discovery.harvest_sources(config, NOW)
        discovery.merge_index(self.ws, observed, candidates, NOW)
        _, self.evidence = discovery.evaluation_material(self.ws, config, set(), 5)
        self.label = next(iter(self.evidence))

    def save_policy(self):
        goalie.write_json(self.ws / "policy.json", self.policy)

    def queue(self, ident="p1", *, route="goal", status="approved"):
        evidence = self.evidence[self.label]
        proposal = {
            "id": ident, "title": "集計を実装する", "why": f"{self.label} の設計が未実装",
            "sources": [self.label], "signal_ids": [item["signal_id"] for item in evidence],
            "evidence": evidence, "suggested_route": route, "size": "small", "risk": "readonly",
            "status": status, "received_at": goalie.iso(self.ts),
            "decision": {"at": goalie.iso(self.ts), "by": "tester", "reason": "確認済み"},
        }
        path = self.folder / "proposals" / f"{ident}.json"
        goalie.write_json(path, proposal)
        return path

    def reconcile(self):
        goalie.reconcile_workspace_discovery(self.ws, self.ts)

    def history(self):
        return list(goalie.json_lines(self.folder / "history.jsonl"))


class WorkspaceDiscoveryTests(WorkspaceBase):
    def test_register_new_work(self):
        path = self.queue()
        self.reconcile()
        ref = goalie.read_proposal(path)["execution_ref"]
        self.assertEqual(ref, {"kind": "work", "workspace": str(self.ws), "work_id": "w1", "append": False})
        self.assertEqual(list(goalie.load_index(self.ws)["works"]), ["w1"])
        state = goalie.load_work_state(goalie.work_dir(self.ws, "w1"))
        self.assertEqual(state["source"], "discovery")
        self.assertEqual(state["intake"]["status"], "pending")
        self.assertEqual(state["done_condition"], "提案の目的を満たした成果物と、その確認結果を示す")
        self.assertEqual(state["discovery_origin"], {
            "proposal_id": "p1", "from_workspace": str(self.ws),
            "signal_ids": [item["signal_id"] for item in self.evidence[self.label]],
            "source_ids": [], "source_paths": [discovery.path_key(self.sources / "plan.md")],
        })

    def test_one_shot_done_condition(self):
        self.queue(route="one-shot")
        self.reconcile()
        state = goalie.load_work_state(goalie.work_dir(self.ws, "w1"))
        self.assertEqual(state["done_condition"], "1 回分の成果物または検証結果を示す")

    def test_append_to_existing_work(self):
        self.queue()
        self.reconcile()
        path = self.queue("p2")
        self.reconcile()
        self.assertEqual(list(goalie.load_index(self.ws)["works"]), ["w1"])
        proposal = goalie.read_proposal(path)
        self.assertEqual(proposal["execution_ref"], {
            "kind": "work", "workspace": str(self.ws), "work_id": "w1", "append": True,
        })
        folder = goalie.work_dir(self.ws, "w1")
        event_path, = (folder / "inbox").glob("*.json")
        event = goalie.read_json(event_path, {})
        self.assertEqual(event["from"], "discovery")
        self.assertEqual(event["proposal_id"], "p2")
        self.assertEqual(event["text"], f'{proposal["title"]}\n\n{proposal["why"]}')
        self.assertEqual(goalie.load_work_state(folder)["discovery_origin"]["proposal_ids"], ["p2"])

    def test_inflight_work_cannot_accept_append(self):
        self.queue()
        self.reconcile()
        folder = goalie.work_dir(self.ws, "w1")
        state = goalie.load_state(folder)
        state["inflight"] = {"since": self.ts}
        goalie.save_state(folder, state)
        path = self.queue("p2")
        self.reconcile()
        proposal = goalie.read_proposal(path)
        self.assertNotIn("execution_ref", proposal)
        self.assertEqual(proposal["registration_reason"], "登録先の仕事が使用中か、作業を受け付けられません")
        self.assertEqual(list(goalie.load_index(self.ws)["works"]), ["w1"])
        self.assertEqual(list((folder / "inbox").glob("*.json")), [])

    def test_registration_retry_preserves_reference_without_redelivery(self):
        for ident, append in (("p1", False), ("p2", True)):
            with self.subTest(ident=ident):
                path = self.queue(ident)
                self.reconcile()
                proposal = goalie.read_proposal(path)
                ref = proposal.pop("execution_ref")
                self.assertEqual(ref["append"], append)
                goalie.write_json(path, proposal)
                self.reconcile()
                self.assertEqual(goalie.read_proposal(path)["execution_ref"], ref)
        folder = goalie.work_dir(self.ws, "w1")
        self.assertEqual(len(list((folder / "inbox").glob("*.json"))), 1)

    def test_target_workspace(self):
        target = self.root / "target"
        goalie.init_workspace(target, "target", self.ts)
        self.policy["discovery"]["target_workspace"] = str(target)
        self.save_policy()
        path = self.queue()
        self.reconcile()
        self.assertEqual(goalie.load_index(self.ws)["works"], {})
        self.assertEqual(list(goalie.load_index(target)["works"]), ["w1"])
        self.assertEqual(goalie.read_proposal(path)["execution_ref"]["workspace"], str(target))

    def test_rejected_proposal_is_logged_once(self):
        path = self.queue(status="rejected")
        self.reconcile()
        self.reconcile()
        self.assertEqual(goalie.load_index(self.ws)["works"], {})
        self.assertNotIn("execution_ref", goalie.read_proposal(path))
        self.assertEqual([(row["event"], row["status"]) for row in self.history()], [("decision", "rejected")])

    def test_done_result_is_logged_once(self):
        self.queue()
        self.reconcile()
        folder = goalie.work_dir(self.ws, "w1")
        state = goalie.load_state(folder)
        state["status"] = "done"
        goalie.save_state(folder, state)
        self.reconcile()
        self.reconcile()
        result, = [row for row in self.history() if row["event"] == "result"]
        self.assertEqual(result["event_id"], "p1:result:w1:done")
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["reason"], "仕事が完了した")

    def test_relative_target_workspace(self):
        config = discovery.parse_policy({"discovery": {"target_workspace": "../target"}}, self.ws)
        self.assertEqual(config["target_workspace"], self.root / "target")

    def test_receive_workspace_proposal_defers_append_target(self):
        goalie.write_json(self.folder / "evaluation.json", {
            "id": "evaluation-1", "sources": self.evidence, "remaining": 5,
        })
        prop = {"kind": "propose", "title": "集計を実装する", "why": f"{self.label} の設計が未実装",
                "sources": [self.label], "size": "small", "risk": "readonly", "suggested_route": "goal"}
        with patch.object(goalie, "discovery_append_target") as legacy_append:
            receipt = goalie.receive_discovery(self.ws, self.policy, {"evaluation_id": "evaluation-1"},
                                               "01.json", prop, self.ts, workspace_mode=True)
        legacy_append.assert_not_called()
        self.assertEqual(receipt["result"], "accepted")
        proposal = goalie.read_proposal(self.folder / "proposals" / f'{receipt["id"]}.json')
        self.assertIsNone(proposal["append_target"])

    def cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(goalie.main([*args, "--dir", str(self.ws)]), 0)
        return out.getvalue()

    def cycle(self, offset=0):
        self.cli("work", "cycle", "--now", str(self.ts + offset))

    def evaluation_output(self, ws):
        prop = {"kind": "propose", "title": "集計を実装する", "why": f"{self.label} の設計が未実装",
                "sources": [self.label], "size": "small", "risk": "readonly", "suggested_route": "goal"}
        goalie.write_json(ws / "outbox" / "01.json", prop)

    def evaluation_result(self, ws, status="ok"):
        name = f'{dt.datetime.fromtimestamp(self.ts):%Y%m%d-%H%M%S%f}-{goalie.JOB_LABEL}.md'
        box = ws / goalie.JOB_BOX
        import runner
        evaluation = goalie.read_json(self.folder / "evaluation.json", {})
        (box / "done" / name).write_text(runner.meta_line(
            {"evaluation_id": evaluation["id"], "evaluation": evaluation}), encoding="utf-8")
        (box / "results" / name).write_text(f"status: {status}\n", encoding="utf-8")

    def complete_evaluation(self, ws):
        self.evaluation_output(ws)
        self.evaluation_result(ws)

    def test_cycle_evaluates_and_registers_after_cli_approval(self):
        with patch.object(goalie, "run_discovery_job", side_effect=self.complete_evaluation) as job:
            self.cycle()
        job.assert_called_once_with(self.ws)
        row, = goalie.proposal_queue(self.ws)
        self.assertEqual(row["status"], "pending")
        self.assertEqual(goalie.load_index(self.ws)["works"], {})
        receipt, = goalie.json_lines(self.folder / "journal.jsonl")
        self.assertEqual((receipt["result"], receipt["id"]), ("accepted", row["id"]))
        archived, = (self.folder / "outbox-done").iterdir()
        self.assertEqual(archived.name, f'{goalie.stamp(self.ts)}-{row["evaluation_id"]}-01.json')
        self.cli("proposal", "approve", row["id"], "--reason", "確認済み")
        self.cycle(1)
        work, = goalie.load_index(self.ws)["works"].values()
        self.assertEqual(work["source"], "discovery")

    def test_cycle_recovers_result_and_defers_auto_approved_work(self):
        self.policy["discovery"]["auto_execute"] = ["readonly"]
        self.save_policy()
        with patch.object(goalie, "run_discovery_job", side_effect=self.evaluation_output) as job:
            self.cycle()
            self.assertEqual(goalie.proposal_queue(self.ws), [])
            self.evaluation_result(self.ws)
            self.cycle(1)
            row, = goalie.proposal_queue(self.ws)
            self.assertEqual(row["status"], "approved")
            self.assertEqual(goalie.load_index(self.ws)["works"], {})
            self.cycle(2)
        job.assert_called_once_with(self.ws)
        self.assertEqual(list(goalie.load_index(self.ws)["works"]), ["w1"])

    def test_cycle_respects_evaluation_interval(self):
        path = self.ws / goalie.WORK / "workspace.json"
        workspace = goalie.read_json(path, {})
        workspace["discovery"] = {"last_evaluation_ts": self.ts}
        goalie.write_json(path, workspace)
        with patch.object(goalie, "run_discovery_job") as job:
            self.cycle(goalie.DISCOVERY_EVALUATION_INTERVAL_SEC - 1)
            job.assert_not_called()
            self.cycle(goalie.DISCOVERY_EVALUATION_INTERVAL_SEC)
            job.assert_called_once_with(self.ws)

    def test_cycle_waits_for_busy_evaluation_then_records_unknown(self):
        with patch.object(goalie, "run_discovery_job") as job:
            self.cycle()
        job.assert_called_once_with(self.ws)
        path = self.ws / goalie.WORK / "workspace.json"
        inflight = goalie.read_json(path, {})["discovery"]["inflight"]
        pending = self.ws / goalie.JOB_BOX / "pending" / f"test-{goalie.JOB_LABEL}.md"
        pending.touch()
        with patch.object(discovery, "evaluation_material", return_value=None) as material:
            self.cycle(goalie.INFLIGHT_STALE_SEC)
            material.assert_not_called()
            self.assertEqual(goalie.read_json(path, {})["discovery"]["inflight"], inflight)
            pending.unlink()
            self.cycle(goalie.INFLIGHT_STALE_SEC)
            material.assert_called_once()
        self.assertIsNone(goalie.read_json(path, {})["discovery"]["inflight"])
        row, = goalie.json_lines(self.folder / "journal.jsonl")
        self.assertEqual(row["result"], "evaluation-unknown")
        self.assertNotIn("file", row)

    def test_cycle_records_failed_evaluation_without_accepting_proposal(self):
        def fail(ws):
            self.evaluation_output(ws)
            self.evaluation_result(ws, "failed")

        with patch.object(goalie, "run_discovery_job", side_effect=fail):
            self.cycle()
        self.assertEqual(goalie.proposal_queue(self.ws), [])
        row, = goalie.json_lines(self.folder / "journal.jsonl")
        self.assertEqual((row["result"], row["why"]),
                         ("denied", "Discovery 評価が正常終了していません"))
        self.assertEqual(list((self.ws / "outbox").iterdir()), [])

    def test_workspace_proposals_commands(self):
        for ident, operation, status in (("p1", "approve", "approved"), ("p2", "reject", "rejected")):
            path = self.queue(ident, status="pending")
            row = goalie.read_json(path, {})
            row["decision"] = None
            goalie.write_json(path, row)
            listed = json.loads(self.cli("proposal", "list", "--json"))
            self.assertIn(ident, {item["id"] for item in listed})
            shown = json.loads(self.cli("proposal", "show", ident, "--json"))
            self.assertEqual(shown["status"], "pending")
            self.cli("proposal", operation, ident, "--reason", "確認済み")
            self.assertEqual(goalie.read_proposal(path)["status"], status)

    def test_issue_events_register_and_reuse_work(self):
        issue = {"project": "g/p", "iid": 3}
        for offset, text in enumerate(("最初の依頼", "追加の依頼")):
            base = {"from": "gitlab", "author": "alice", "id": offset, "issue": issue}
            result = goalie.deliver_work_event(self.ws, text, base, self.ts + offset, issue=issue)
            self.assertEqual(result, "event")
        work, = goalie.load_index(self.ws)["works"].values()
        self.assertEqual((work["source"], work["issue"]), ("issue", issue))
        inbox = goalie.work_dir(self.ws, work["id"]) / "inbox"
        events = [goalie.read_json(path, {}) for path in goalie.sorted_files(inbox, ".json")]
        self.assertEqual([event["text"] for event in events], ["最初の依頼", "追加の依頼"])


class IntakeBase(WorkspaceBase):
    """情報インテークの投稿を根拠にした提案（区分の照合を見るテストの土台）。"""

    def setUp(self):
        super().setUp()
        from intake_fixtures import configure, post_file, thread_file
        self.post_file = post_file
        self.public = self.root / "aggregated"
        self.private = self.root / "aggregated-private"
        self.public.mkdir()
        self.private.mkdir()
        thread_file(self.private, "heartbeat.md", [], count=0)
        configure(self.ws, [self.public], [self.private])
        post_file(self.public, "a.md", id="a")
        import intake
        self.post_hash = intake.guard_snapshot(self.ws)["items"]["teams:general:a"]["content_hash"]
        # 情報インテークの出典は現在の policy の照合を通る前提にする（ここでは区分の照合だけを見る）。
        current = patch.object(discovery, "current_source", return_value=True)
        current.start()
        self.addCleanup(current.stop)

    def intake_queue(self, ident="p1", *, by="tester", **changes):
        path = self.queue(ident)
        row = goalie.read_json(path, {})
        row["evidence"] = row["evidence"] + [{
            "signal_id": "sa", "source_path": str(self.public / "a.md"), "kind": "info_due_soon",
            "content_hash": self.post_hash, "locations": ["teams:general:a"], "roots": [{"collector": "info_intake", "root": str(self.public)}]}]
        row["visibility"] = "public"
        row["decision"]["by"] = by
        row.update(changes)
        goalie.write_json(path, row)
        return path

    def move_private(self):
        (self.public / "a.md").unlink()
        self.post_file(self.private, "a.md", id="a", visibility="private")


class IntakeRegistrationTests(IntakeBase):
    """登録の直前に根拠の投稿の今の区分と版を照合する。"""

    def test_evaluation_rechecks_index(self):
        config = discovery.parse_policy(self.policy, self.ws)
        row = dict(discovery.active_signals(self.ws)[0], kind="info_assigned",
                   locations=["teams:general:a"], visibility="public", content_hash=self.post_hash)
        with patch.object(discovery, "active_signals", return_value=[row]):
            self.assertIsNotNone(discovery.evaluation_material(self.ws, config, set(), 5))
            row["content_hash"] = "old"
            self.assertIsNone(discovery.evaluation_material(self.ws, config, set(), 5))
            row["content_hash"] = self.post_hash
            source = self.public / "a.md"
            hidden = source.rename(source.with_suffix(".offline"))
            self.assertIsNone(discovery.evaluation_material(self.ws, config, set(), 5))
            hidden.rename(source)
            self.move_private()
            self.assertIsNone(discovery.evaluation_material(self.ws, config, set(), 5))

    def evaluation_job(self, **evaluation):
        import runner
        proposal = goalie.read_proposal(self.intake_queue())
        goalie.write_json(self.folder / "evaluation.json",
                          {"id": "e1", "sources": {"post": proposal["evidence"]},
                           "prompt_hash": hashlib.sha256("旧題".encode()).hexdigest(), **evaluation})
        (self.folder / "prompt.md").write_text("旧題", encoding="utf-8")
        self.set_evaluation_inflight({"evaluation_id": "e1"})
        box = runner.box_of(self.ws)
        return box, runner.submit(box, "旧題", "goalie")

    def set_evaluation_inflight(self, inflight):
        path = self.ws / goalie.WORK / "workspace.json"
        workspace = goalie.read_json(path, {})
        workspace["discovery"] = {"inflight": inflight}
        goalie.write_json(path, workspace)

    def test_legacy_evaluation_without_prompt_hash_is_unguarded(self):
        import runner
        box = runner.box_of(self.ws)
        goalie.write_json(self.folder / "evaluation.json", {"id": "e2", "sources": {}, "work_ids": []})
        self.set_evaluation_inflight({"evaluation_id": "e2"})
        (self.folder / "prompt.md").write_text("新題", encoding="utf-8")
        for prompt in ("旧題", "新題"):
            with self.subTest(prompt=prompt):
                ident = runner.submit(box, prompt, "goalie")
                meta = runner.job_meta(box, "pending", ident)
                self.assertNotIn("evaluation_id", meta)
                self.assertNotIn("evaluation", meta)
                self.assertIsNone(runner.claim_next(box))
                self.assertTrue((box / "held" / "unguarded" / f"{ident}.md").exists())

    def test_matching_prompt_hash_binds_and_claims_evaluation(self):
        import runner
        box, ident = self.evaluation_job(work_ids=[])
        meta = runner.job_meta(box, "pending", ident)
        self.assertEqual(meta["evaluation_id"], "e1")
        self.assertEqual(meta["evaluation"], goalie.read_json(self.folder / "evaluation.json", {}))
        self.assertEqual(runner.claim_next(box), ident)

    def test_pending_evaluation_cannot_follow_new_evaluation(self):
        import runner
        box, ident = self.evaluation_job(work_ids=[])
        goalie.write_json(self.folder / "evaluation.json", {"id": "e2", "sources": {}, "work_ids": []})
        self.set_evaluation_inflight({"evaluation_id": "e2"})
        (self.folder / "prompt.md").write_text("新題", encoding="utf-8")
        self.move_private()
        self.assertIsNone(runner.claim_next(box))
        self.assertTrue((box / "tmp" / f"{ident}.withdrawn.md").exists())
        self.assertEqual((self.folder / "prompt.md").read_text(), "新題")

    def test_result_rechecks_pinned_sources(self):
        import runner
        box, ident = self.evaluation_job(work_ids=[])
        name = ident + ".md"
        (box / "pending" / name).rename(box / "done" / name)
        (box / "results" / name).write_text("status: ok")
        goalie.write_json(self.folder / "evaluation.json", {"id": "e1", "sources": {}, "work_ids": []})
        self.move_private()
        self.assertEqual(goalie.evaluation_code(self.ws, {"since": 0, "evaluation_id": "e1"}), 3)
        self.assertIsNone(goalie.evaluation_code(self.ws, {"since": 0, "evaluation_id": "e2"}))

    def test_legacy_evaluation_states(self):
        import runner
        box = runner.box_of(self.ws)
        runner.ensure_box(box)
        for state in ("pending", "running", "dispatched"):
            with self.subTest(state=state):
                name = runner.new_job_id("goalie") + ".md"
                path = box / state / name
                path.write_text("旧題", encoding="utf-8")
                os.utime(path, (self.ts - 3600, self.ts - 3600))   # Windows の mtime の粒度で stale 判定が揺れないように
                self.set_evaluation_inflight({"evaluation_id": "old", "since": self.ts})
                self.assertIsNone(runner.claim_next(box, stale_sec=0, dispatch_stale=0))
                reason = "unguarded" if state == "pending" else "unknown"
                held = box / "held" / reason / name
                self.assertTrue(held.exists())
                with patch.object(goalie, "run_discovery_job") as job:
                    goalie.cycle_discovery(self.ws, self.policy, self.ts + 1)
                if state == "pending":
                    job.assert_called_once()
                    self.assertFalse(path.exists())
                    self.assertNotEqual(goalie.read_json(self.folder / "evaluation.json", {})["id"], "old")
                else:
                    job.assert_not_called()
                    self.assertTrue(path.exists())
                    path.unlink()
                held.unlink()

    def test_registered_intake_work_without_versions_is_held(self):
        self.intake_queue()
        self.reconcile()
        state = goalie.load_state(goalie.work_dir(self.ws, "w1"))
        del state["discovery_origin"]["intake_versions"]
        self.assertEqual(goalie.work_source_status(state), "missing")

    def test_pending_evaluation_rechecks_source(self):
        import runner
        box, _ = self.evaluation_job(work_ids=[])
        self.assertEqual(goalie.evaluation_source_status(self.ws), "ok")
        self.move_private()
        self.assertIsNone(runner.claim_next(box))
        # 取り下げたら、旧題の残る評価資料も消す。
        self.assertFalse((self.folder / "prompt.md").exists())

    def test_legacy_evaluation_without_work_ids_is_held(self):
        import runner
        box, ident = self.evaluation_job()
        self.assertEqual(goalie.evaluation_source_status(self.ws), "missing")
        self.assertIsNone(runner.claim_next(box))
        self.assertTrue((box / "pending" / f"{ident}.md").exists())
        self.assertTrue((self.folder / "prompt.md").exists())

    def test_evaluation_job_without_inflight_is_withdrawn(self):
        import runner
        box, ident = self.evaluation_job(work_ids=[])
        self.set_evaluation_inflight(None)
        self.assertIsNone(runner.claim_next(box))
        self.assertTrue((box / "tmp" / f"{ident}.withdrawn.md").exists())
        self.assertFalse((self.folder / "prompt.md").exists())

    def test_evaluation_rechecks_source_version(self):
        from intake_fixtures import revise
        self.evaluation_job(work_ids=[])
        source = self.public / "a.md"
        revise(source, source.read_text().replace("本文です", "新版"))
        self.assertEqual(goalie.evaluation_source_status(self.ws), "stale")

    def test_evaluation_material_guard_gets_identities_and_survives_errors(self):
        import intake
        config = discovery.parse_policy(self.policy, self.ws)
        row = dict(discovery.active_signals(self.ws)[0], kind="info_assigned",
                   locations=["teams:general:a"], visibility="public", content_hash=self.post_hash)
        with patch.object(discovery, "active_signals", return_value=[row]):
            with patch.object(intake, "guard", wraps=intake.guard) as guard:
                self.assertIsNotNone(discovery.evaluation_material(self.ws, config, set(), 5))
            self.assertEqual(guard.call_args.args[1], ["teams:general:a"])
            with patch.object(intake, "guard", side_effect=RuntimeError("broken")):
                self.assertIsNone(discovery.evaluation_material(self.ws, config, set(), 5))

    def test_work_with_missing_source_still_recovers_stale_inflight(self):
        self.intake_queue()
        self.reconcile()
        d = goalie.work_dir(self.ws, "w1")
        held = goalie.meta_path(d) / "inflight"
        held.mkdir(parents=True, exist_ok=True)
        goalie.write_json(held / "e1.json", {"text": "出来事"})
        state = goalie.load_state(d)
        state["inflight"] = {"since": self.ts, "reasons": ["events"]}
        goalie.save_state(d, state)
        source = self.public / "a.md"
        source.rename(source.with_suffix(".offline"))
        self.assertFalse(goalie._tick_work(d, self.ts + goalie.INFLIGHT_STALE_SEC + 1))
        self.assertIsNone(goalie.load_state(d)["inflight"])
        self.assertTrue((d / "inbox" / "e1.json").exists())

    def test_registered_work_rechecks_source(self):
        self.intake_queue()
        self.reconcile()
        self.move_private()
        d = goalie.work_dir(self.ws, "w1")
        self.assertFalse(goalie._tick_work(d, self.ts + 60))
        self.assertFalse((goalie.meta_path(d) / "prompt.md").exists())

    def test_work_missing_retains_prompt_but_new_version_stops_claim(self):
        from intake_fixtures import revise
        import runner
        self.intake_queue()
        self.reconcile()
        d = goalie.work_dir(self.ws, "w1")
        self.assertTrue(goalie._tick_work(d, self.ts + 60))
        prompt = goalie.meta_path(d) / "prompt.md"
        box = runner.box_of(self.ws)
        ident = runner.submit(box, prompt.read_text(), "goalie-w1")
        source = self.public / "a.md"
        hidden = source.rename(source.with_suffix(".offline"))
        self.assertFalse(goalie._tick_work(d, self.ts + 120))
        self.assertTrue(prompt.exists())
        self.assertIsNone(runner.claim_next(box))
        hidden.rename(source)
        revise(source, source.read_text().replace("本文です", "新版"))
        self.assertIsNone(runner.claim_next(box))
        self.assertTrue((box / "tmp" / f"{ident}.withdrawn.md").exists())
        self.assertFalse(goalie._tick_work(d, self.ts + 180))
        self.assertFalse(prompt.exists())

    def test_related_titles_recheck_registered_work(self):
        import runner
        self.intake_queue(title="旧題")
        self.reconcile()
        self.move_private()
        path = self.queue("p2", status="pending")
        goalie.write_json(path, dict(goalie.read_json(path, {}), size="medium", title="別件"))
        self.policy["discovery"]["check"] = {"enabled": True}
        with patch.object(runner, "engine_choice", return_value=("", "kiro", "", {})), \
                patch.object(runner, "run_kiro", return_value=(None, "failed", None)) as send:
            goalie.run_proposal_checks(self.ws, self.policy, self.ts)
        send.assert_called_once()
        self.assertEqual(send.call_args.args[3]["proposals"][0]["related_titles"], [])

    def test_old_approval_without_hash_waits(self):
        path = self.intake_queue()
        row = goalie.read_json(path, {})
        del row["evidence"][-1]["content_hash"]
        goalie.write_json(path, row)
        self.reconcile()
        self.assertEqual(goalie.read_proposal(path)["registration_reason"], goalie.SOURCE_HELD["stale"])
        self.assertEqual(goalie.load_index(self.ws)["works"], {})

    def test_local_approval_registers_as_private(self):
        path = self.intake_queue()
        self.move_private()
        self.reconcile()
        proposal = goalie.read_proposal(path)
        self.assertEqual(proposal["visibility"], "private")
        self.assertEqual(proposal["execution_ref"]["work_id"], "w1")
        state = goalie.load_work_state(goalie.work_dir(self.ws, "w1"))
        self.assertEqual(state["discovery_origin"]["visibility"], "private")

    def test_shared_approval_waits_for_local_approval(self):
        path = self.intake_queue(by="teams:user")
        self.move_private()
        self.reconcile()
        proposal = goalie.read_proposal(path)
        self.assertEqual((proposal["status"], proposal["visibility"]), ("approved", "private"))
        self.assertNotIn("execution_ref", proposal)
        self.assertEqual(proposal["registration_reason"], goalie.PRIVATE_SHARED_HELD)
        self.assertEqual(goalie.load_index(self.ws)["works"], {})
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(goalie.main(["proposal", "approve", "p1", "--dir", str(self.ws),
                                          "--reason", "本人が確認"]), 0)
        self.assertIn("非共有", out.getvalue())
        self.reconcile()
        proposal = goalie.read_proposal(path)
        self.assertEqual(proposal["execution_ref"]["work_id"], "w1")
        self.assertEqual(proposal["registration_reason"], "")

    def test_auto_approval_is_withdrawn_when_private(self):
        path = self.intake_queue(by="policy", auto="readonly")
        self.move_private()
        self.reconcile()
        proposal = goalie.read_proposal(path)
        self.assertEqual((proposal["status"], proposal["visibility"]), ("pending", "private"))
        self.assertNotIn("auto", proposal)
        self.assertEqual(goalie.load_index(self.ws)["works"], {})

    def test_missing_post_waits_then_registers(self):
        path = self.intake_queue()
        body = (self.public / "a.md").read_bytes()
        (self.public / "a.md").unlink()
        self.reconcile()
        proposal = goalie.read_proposal(path)
        self.assertEqual(proposal["registration_reason"], goalie.SOURCE_HELD["missing"])
        self.assertEqual(goalie.load_index(self.ws)["works"], {})
        (self.public / "a.md").write_bytes(body)
        self.reconcile()
        self.assertEqual(goalie.read_proposal(path)["execution_ref"]["work_id"], "w1")

    def receive_intake(self, filename, **policy):
        item = {"signal_id": "sa", "source_path": str(self.public / "a.md"), "kind": "info_due_soon",
                "content_hash": self.post_hash, "locations": ["teams:general:a"], "visibility": "public", "identity": [1],
                "roots": [{"collector": "info_intake", "root": str(self.public)}]}
        goalie.write_json(self.folder / "evaluation.json", {
            "id": "evaluation-1", "sources": {"post-a": [item]}, "remaining": 5})
        self.policy["discovery"].update(policy)
        prop = {"kind": "propose", "title": "返信する", "why": "post-a の返信待ち", "sources": ["post-a"],
                "size": "small", "risk": "readonly", "suggested_route": "goal"}
        active = [{"id": "sa", "source_path": item["source_path"], "kind": item["kind"]}]
        with patch.object(discovery, "active_signals", return_value=active):
            return goalie.receive_discovery(self.ws, self.policy, {"evaluation_id": "evaluation-1"},
                                            filename, prop, self.ts, workspace_mode=True)

    def test_receive_checks_post_before_creating_proposal(self):
        body = (self.public / "a.md").read_bytes()
        (self.public / "a.md").unlink()
        self.assertEqual(self.receive_intake("01.json")["result"], "denied")
        (self.public / "a.md").write_bytes(body)
        self.move_private()
        receipt = self.receive_intake("02.json", auto_execute=["readonly"])
        self.assertEqual(receipt, {"result": "denied", "why": "非共有の投稿に基づく提案は受け付けません"})
        self.assertEqual(goalie.proposal_queue(self.ws), [])
        config = self.ws / ".goalie/config/goalie.json"
        data = json.loads(config.read_text(encoding="utf-8"))
        data["intake"]["allow_private_copilot"] = True
        config.write_text(json.dumps(data), encoding="utf-8")
        receipt = self.receive_intake("03.json", auto_execute=["readonly"])
        self.assertEqual(receipt["result"], "accepted")
        self.assertNotIn("auto", receipt)
        proposal, = goalie.proposal_queue(self.ws)
        self.assertEqual((proposal["status"], proposal["visibility"]), ("pending", "private"))
