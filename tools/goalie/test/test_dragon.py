import datetime as dt
import json
import os
import subprocess
from unittest import mock

from test_goalie_d2 import Base, T0, goalie, run

import sys

import discovery
import runner
from registration import register


class OperationsTests(Base):
    def put(self, name, value, at=T0):
        path = self.d / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value, encoding="utf-8")
        os.utime(path, (at, at))

    def rows(self, name, values):
        self.put(name, "".join(json.dumps(value) + "\n" for value in values))

    def collect(self):
        return discovery.operations([self.d], dt.datetime.fromtimestamp(T0, dt.timezone.utc))

    def weekly_records(self, total):
        events = []
        hooks = []
        for i in range(total):
            at = T0 - (7 * 86400 if i == 0 else 0)
            self.put(f".copilot-jobs/results/j{i}.md", """status: failed

PRIVATE_REPORT

## 作業の記録
- 省いた理由（knowledge-skip）: PRIVATE_ACK
## 実行先
- investigation: 選択 kiro / 実行 copilot / 理由 kiro_timeout
""", at)
            self.put(f".copilot-jobs/done/j{i}.md",
                     runner.meta_line({"to": "PRIVATE_TARGET", "stage": "investigation"}) + "PRIVATE_PROMPT")
            events.append(dict(notification_id=str(i), target="PRIVATE_TARGET", detected_at=at))
            hooks.append(dict(at=at, tool="edit", decision="deny", why="denied: PRIVATE_PATH"))
        self.rows(".copilot-jobs/stuck-history.jsonl", events)
        self.rows(".goalie/hook.jsonl", hooks)
        return events, hooks

    def test_weekly_thresholds_and_harvest(self):
        thresholds = {"job_failure_repeated": 3, "queue_stuck_repeated": 3,
                      "engine_fallback_frequent": 5, "discipline_escalated": 5, "hook_deny_frequent": 10}
        for count in (2, 3, 4, 5, 9, 10):
            events, hooks = self.weekly_records(count)
            self.assertEqual({item["kind"] for item in self.collect()},
                             {kind for kind, threshold in thresholds.items() if count >= threshold})
        self.set_policy(discovery={"enabled": True, "collectors": {
            "operations": {"enabled": True, "paths": [str(self.d)]}, "goalie": {"enabled": False}, "skill_feedback": {"enabled": False},
        }})
        self.assertEqual(run("intake", "harvest", "--dir", str(self.d), "--now", str(T0))[0], 0)
        material = discovery.evaluation_material(self.d, discovery.parse_policy(goalie.load_policy(self.d), self.d),
                                                 set(), 5)
        self.assertIsNotNone(material)
        self.assertEqual({source["kind"] for sources in material[1].values() for source in sources}, set(thresholds))
        self.assertNotIn("PRIVATE_", repr((self.collect(), material)))
        events[0]["detected_at"] -= 1
        hooks[0]["at"] -= 1
        hooks.append(dict(at=T0, tool="edit", decision="would_deny", why="denied"))
        self.rows(".goalie/hook.jsonl", hooks)
        self.assertNotIn("hook_deny_frequent", {item["kind"] for item in self.collect()})
        for i in range(2, 10):
            (self.d / f".copilot-jobs/results/j{i}.md").unlink()
        self.rows(".copilot-jobs/stuck-history.jsonl", events[:3])
        self.assertEqual(self.collect(), [])

    def test_failed_jobs_are_counted_with_windows_newlines(self):
        self.weekly_records(3)
        for path in (self.d / ".copilot-jobs").glob("*/*.md"):
            at = path.stat().st_mtime
            path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
            os.utime(path, (at, at))
        self.assertIn("job_failure_repeated", {item["kind"] for item in self.collect()})

    def decision_rows(self, rejected, disagreements):
        for i in range(11):
            ident = f"p{i:x}"
            status = "rejected" if 11 - rejected <= i else "approved"
            check = ("passed" if status == "rejected" else "blocked") if i in disagreements else (
                "blocked" if status == "rejected" else "passed")
            row = dict(id=ident, title="PRIVATE_TITLE", why="PRIVATE_WHY", status=status, size="small",
                       risk="external", suggested_route="goal", signal_ids=[], received_at=goalie.iso(T0),
                       evidence=[{"kind": "test"}], decision={"at": goalie.iso(T0 + i - 11), "by": "person"})
            row["check"] = goalie.check_record(check, goalie.proposal_digest(row), T0)
            self.put(f".goalie/discovery/proposals/{ident}.json", json.dumps(row))

    def test_each_weekly_window_excludes_old_and_future_events(self):
        for kind, count in (("job_failure_repeated", 3), ("queue_stuck_repeated", 3),
                            ("engine_fallback_frequent", 5), ("discipline_escalated", 5),
                            ("hook_deny_frequent", 10)):
            with self.subTest(kind=kind):
                events, hooks = self.weekly_records(count)
                for at in (T0 - 7 * 86400, T0 - 7 * 86400 - 1, T0 + 1):
                    events[0]["detected_at"] = hooks[0]["at"] = at
                    self.rows(".copilot-jobs/stuck-history.jsonl", events)
                    self.rows(".goalie/hook.jsonl", hooks)
                    os.utime(self.d / ".copilot-jobs/results/j0.md", (at, at))
                    self.assertEqual(kind in {item["kind"] for item in self.collect()}, at <= T0
                                     and at >= T0 - 7 * 86400)
                for path in (self.d / ".copilot-jobs/results").glob("*.md"):
                    path.unlink()

    def test_decision_windows(self):
        self.decision_rows(3, {0, 9, 10})
        self.assertEqual(self.collect(), [])
        self.decision_rows(4, {8, 9, 10})
        self.assertEqual({item["kind"] for item in self.collect()}, {"proposal_reject_streak", "check_disagreement"})
        self.assertNotIn("PRIVATE_", repr(self.collect()))

    def test_failure_history_and_approval_rates(self):
        history = ".goalie/discovery/history.jsonl"
        def kinds():
            return {item["kind"] for item in self.collect()}

        for status in ("success", "failed", "withdrawn"):
            self.rows(history, [dict(event="result", status=status, execution_ref={"id": "j"}, reason="PRIVATE_REPORT")])
            self.assertEqual(kinds(), {"approved_then_failed"} if status != "success" else set())
        self.rows(history, [])
        for count, hits, auto, expected in ((9, 9, False, False), (10, 8, False, False),
                                              (10, 9, False, True), (10, 5, True, False), (10, 4, True, True)):
            self.set_policy(actions={"hub.comment": "auto" if auto else "ask"})
            entries = [dict(action="hub.comment", status="done", decided_by="person",
                            recommendation_hit=i < hits, summary="PRIVATE_SUMMARY") for i in range(count)]
            self.put("state.json", json.dumps({"approvals": entries}))
            self.assertEqual(kinds(), {"approval_policy_candidate"} if expected else set())
            self.assertNotIn("PRIVATE_", repr(self.collect()))

    def test_hook_audit_keeps_allow_and_deny(self):
        self.set_policy(tools={"shell_allow": ["^git status$"]})
        for command, denied in (("git status", False), ("git push", True)):
            payload = json.dumps({"cwd": str(self.d), "toolName": "bash", "toolArgs": {"command": command}})
            with mock.patch.object(goalie, "propose_audit", return_value=""):
                baseline = run("policy", "hook", "--dir", str(self.d), stdin=payload)
            self.assertEqual(run("policy", "hook", "--dir", str(self.d), stdin=payload), baseline)
            self.assertEqual(bool(baseline[1]), denied)
        rows = goalie.json_lines(self.d / ".goalie" / "hook.jsonl")
        self.assertEqual([row["decision"] for row in rows],
                         ["allow", "allow", "would_deny", "deny", "deny", "would_deny"])

    def test_approval_hash_mismatch_is_audited_and_blocks_execution(self):
        # 承認の後で内容が変わったものは、記録に残したうえで実行しない（以前は記録だけで実行していた）
        state = self.state()
        entry = {"id": "a1", "action": "run", "proposal": {"name": "test", "input": "original"},
                 "status": "approved", "summary": "test"}
        entry["approved_hash"] = goalie.act_approval_hash(entry, goalie.load_policy(self.d))
        entry["proposal"]["input"] = "changed"
        state["approvals"] = [entry]
        goalie.save_state(self.d, state)
        with mock.patch.object(goalie, "execute", return_value={"code": 0}) as execute:
            self.assertEqual(run("goal", "act", "--dir", str(self.d), "--now", str(T0))[0], 0)
            execute.assert_not_called()
        self.assertEqual(self.state()["approvals"][0]["status"], "failed")
        events = list(goalie.json_lines(self.d / "journal.jsonl"))
        self.assertIn("mismatch", [row["result"] for row in events if row["kind"] == "approval-hash"])
        self.assertIn("blocked", [row.get("result") for row in events if row["kind"] == "run"])



class CheckTests(Base):
    def setUp(self):
        super().setUp()
        self.queue = discovery.index_dir(self.d) / "proposals"
        self.queue.mkdir(parents=True)
        self.box = self.d / goalie.JOB_BOX
        # Kiro の実体はテストでは呼ばない（kiro_call を差し替える）が、起動の前に明示登録と照合するので、
        # 目標フォルダの外の専用のフォルダに置いた代わりの実行ファイルをウィザードと同じく登録しておく
        stub = self.d.parent / "kiro-stub" / "kiro.py"
        stub.parent.mkdir(exist_ok=True)
        stub.write_text("print('{}')\n", encoding="utf-8")
        runner.write_export_json(self.box / "targets.json", {
            "engine_switch": {"stage_engines": {"proposal_evaluation": "kiro"}, "kiro": {
                "daily_credit_limit": 100, "remaining_credit_threshold": 0, "max_credits_per_run": 10,
                "command": [sys.executable, str(stub)],
            }}, "targets": {},
        })
        register(self.d, "kiro:")
        self.settings = {"enabled": True}
        self.set_policy(discovery={"enabled": True, "check": self.settings})
        self.policy = goalie.load_policy(self.d)

    def proposal(self, ident="p1", **changes):
        row = dict(id=ident, status="pending", title="確認", why="理由", size="medium", risk="external",
                   suggested_route="goal", received_at=goalie.iso(T0),
                   evidence=[{"kind": "test", "source_path": "private", "locations": ["L1"]}],
                   signal_ids=["s"], evaluation_id=ident)
        row.update(changes)
        goalie.write_json(self.queue / f"{ident}.json", row)
        return row

    def check(self, ident="p1"):
        return goalie.read_json(self.queue / f"{ident}.json", {})["check"]

    def refresh(self, at=T0):
        goalie.refresh_proposal_checks(self.d, self.policy, at)

    def test_private_intake_proposals_are_not_sent_or_adopted(self):
        from intake_fixtures import configure, post_file, thread_file
        public, private = self.root / "aggregated", self.root / "aggregated-private"
        public.mkdir()
        private.mkdir()
        thread_file(private, "heartbeat.md", [], count=0)
        config = configure(self.d, [public], [private])
        for key in ("a", "b"):
            post_file(public, f"{key}.md", id=key)

        import intake
        items = intake.guard_snapshot(self.d)["items"]

        def evidence(key):
            return [{"kind": "info_due_soon", "source_path": str(public / f"{key}.md"),
                     "content_hash": items[f"teams:general:{key}"]["content_hash"],
                     "locations": [f"teams:general:{key}"],
                     "roots": [{"collector": "info_intake", "root": str(public)}]}]

        self.proposal("p1", title="非共有になった題", evidence=evidence("a"), visibility="public", evaluation_id="e")
        self.proposal("p2", title="あとで非共有", evidence=evidence("b"), visibility="public", evaluation_id="e")
        self.proposal("p3", evaluation_id="e")
        data = json.loads(config.read_text())
        data["intake"]["allow_private_copilot"] = True
        config.write_text(json.dumps(data))
        (public / "a.md").unlink()
        self.proposal("p4", evidence=evidence("a"), visibility="private", evaluation_id="e")
        self.proposal("p5", evidence=[dict(evidence("b")[0], content_hash="old")], evaluation_id="e")
        self.proposal("p6", evidence=[{"kind": "info_feed", "locations": ["teams:general:b"]}], evaluation_id="e")
        self.proposal("p7", evidence=[{"kind": "info_feed"}], evaluation_id="e")
        post_file(private, "a.md", id="a", visibility="private")
        sent = []

        def answer(box, job_id, stage, payload, *args, **kwargs):
            sent.append(payload)
            post_file(public, "b.md", id="b", visibility="private")
            return {"checks": [dict(proposal_id=row["id"], verdict="pass", findings=[])
                               for row in payload["proposals"]]}, "", None

        with mock.patch.object(runner, "run_kiro", side_effect=answer):
            self.refresh()
        payload, = sent
        self.assertEqual([row["id"] for row in payload["proposals"]], ["p2", "p3", "p4"])
        self.assertNotIn("非共有になった題", json.dumps(payload, ensure_ascii=False))
        self.assertNotIn("check", goalie.read_json(self.queue / "p1.json", {}))
        self.assertEqual(self.check("p2")["state"], "queued")
        self.assertEqual(self.check("p3")["state"], "passed")

    def test_zero_token_gate(self):
        row = self.proposal("p1")
        row["check"] = goalie.check_record("passed", goalie.proposal_digest(row), T0)
        goalie.write_json(self.queue / "p1.json", row)
        self.proposal("p2", risk="readonly", size="small")
        self.proposal("p3", status="approved")
        self.proposal("p4", suggested_route="routine")
        self.proposal("p5", size="large")
        self.proposal("p6", received_at=goalie.iso(T0 - 3600))
        with mock.patch.object(runner, "run_kiro") as start:
            self.refresh()
            self.policy["discovery"]["check"]["enabled"] = False
            self.proposal("p7")
            self.refresh()
            start.assert_not_called()
        self.assertEqual(self.check("p1")["state"], "passed")
        self.assertEqual(self.check("p2")["reason"], "low_risk")
        self.assertNotIn("check", goalie.read_json(self.queue / "p3.json", {}))
        self.assertEqual(self.check("p4")["reason"], "routine_dir_missing")
        self.assertEqual(self.check("p5")["reason"], "single_location_large")
        self.assertEqual(self.check("p6")["reason"], "timeout")
        self.assertEqual(self.check("p7")["reason"], "disabled")

    def test_outcomes_batching_and_no_fallback(self):
        for verdict, state, reason in (("pass", "passed", ""), ("concern", "concern", ""),
                                       ("block", "blocked", ""), ("broken", "failed", "result_invalid"),
                                       ("timeout", "skipped", "timeout"), ("budget", "skipped", "budget")):
            with self.subTest(verdict=verdict):
                ident = f"p{len(list(self.queue.iterdir())) + 1}"
                rows = [self.proposal(ident), self.proposal(ident + "a", evaluation_id=ident)]
                checks = [dict(proposal_id=row["id"], verdict=verdict,
                               findings=[dict(axis="evidence", note="確認")]) for row in rows]
                result = ({"checks": checks}, "", None)
                if verdict == "timeout":
                    result = (None, "kiro_timeout", None)
                if verdict == "budget":
                    result = (None, "kiro_daily_limit", None)
                with mock.patch.object(runner, "run_kiro", return_value=result) as start, \
                        mock.patch.object(runner, "submit") as submit:
                    self.refresh()
                    start.assert_called_once()
                    submit.assert_not_called()
                for row in rows:
                    check = self.check(row["id"])
                    self.assertEqual((check["state"], check["reason"]), (state, reason))
                    self.assertEqual(check["hash"], goalie.proposal_digest(row))

    def test_budget_limits_before_kiro_or_usage_call(self):
        self.policy["discovery"]["check"].update(max_share=0.2, per_day=10)
        for i in range(1, 4):
            self.proposal(f"p{i}")
        def answer(box, key, cwd, *, prompt):
            payload = json.loads(prompt.split("入力データ:\n", 1)[1])
            return json.dumps({"checks": [dict(proposal_id=p["id"], verdict="pass", findings=[])
                                          for p in payload["proposals"]]})

        with mock.patch.object(runner, "kiro_balance", return_value=100) as usage, \
                mock.patch.object(runner, "kiro_call", side_effect=answer) as start:
            self.refresh()
            self.assertEqual((start.call_count, usage.call_count), (2, 4))
            self.assertEqual(self.check("p3")["reason"], "budget")
            self.policy["discovery"]["check"].update(max_share=1, per_day=2)
            self.proposal("p4")
            self.refresh()
            self.assertEqual((start.call_count, usage.call_count), (2, 4))
            self.assertEqual(self.check("p4")["reason"], "budget")

    def test_invalid_result_can_retry_only_the_next_day(self):
        self.proposal()
        with mock.patch.object(runner, "run_kiro", return_value=(None, "kiro_result_invalid", None)) as start:
            self.refresh()
            self.refresh(T0 + 3600)
            self.assertEqual(start.call_count, 1)
            self.refresh(T0 + 86400)
            self.assertEqual(start.call_count, 2)
            self.refresh(T0 + 2 * 86400)
            self.assertEqual(start.call_count, 2)
        self.assertEqual(self.check()["state"], "failed")
        self.assertTrue(self.check()["retried"])

    def test_restart_reuses_check_after_related_title_changes(self):
        self.proposal()
        self.proposal("p2", title="関連提案", status="approved")
        answer = json.dumps({"checks": [dict(proposal_id="p1", verdict="pass", findings=[])]})
        with mock.patch.object(runner, "kiro_balance", return_value=100), \
                mock.patch.object(runner, "kiro_call", return_value=answer) as start:
            with mock.patch.object(goalie, "save_proposal_check_result", side_effect=OSError("interrupted")):
                self.refresh()
            self.assertEqual(self.check()["state"], "queued")
            self.proposal("p2", title="変更した関連提案", status="approved")
            self.refresh()
            start.assert_called_once()
        self.assertEqual(self.check()["state"], "passed")

    def test_blank_finding_is_an_invalid_result(self):
        self.proposal()
        answer = {"checks": [dict(proposal_id="p1", verdict="pass",
                                  findings=[dict(axis="evidence", note=" \t\n")])]}
        with mock.patch.object(runner, "run_kiro", return_value=(answer, "", None)):
            self.refresh()
        self.assertEqual((self.check()["state"], self.check()["reason"]), ("failed", "result_invalid"))

    def test_actual_runner_timeout(self):
        self.proposal()
        with mock.patch.object(runner, "kiro_balance", return_value=100), \
                mock.patch.object(runner, "kiro_call", side_effect=subprocess.TimeoutExpired("kiro", 1)), \
                mock.patch.object(runner, "submit") as submit:
            self.refresh()
            submit.assert_not_called()
        self.assertEqual((self.check()["state"], self.check()["reason"]), ("skipped", "timeout"))
