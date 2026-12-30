"""Run the normal goalie job entry points with a headless CLI stub."""

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


GOALIE = Path(__file__).resolve().parents[1] / "goalie.py"
sys.path.insert(0, str(GOALIE.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import runner
from registration import register
MOCK_KIRO = """
import json
from pathlib import Path
import sys
import time

calls, mode, *args = sys.argv[1:]
calls = Path(calls)
with calls.open("a", encoding="utf-8") as stream:
    stream.write("usage\\n" if args == ["/usage"] else "chat\\n")
if args == ["/usage"]:
    if mode == "unreadable":
        print("not a balance")
    elif mode == "low":
        print("Remaining credits: 20")
    else:
        used = "502.50" if "chat" in calls.read_text(encoding="utf-8") else "500"
        print(f"Credits ({used} of 1000 covered in plan)")
else:
    prompt = sys.stdin.read()
    if mode == "fail":
        sys.exit(1)
    if mode == "timeout":
        time.sleep(5)
    if mode == "route":
        assert "private prompt" not in prompt and "private handoff" not in prompt
        print(json.dumps({"target": "docs", "report": "Kiro route"}))
    elif mode == "bad_result":
        print("unexpected result")
    else:
        assert "private prompt" in prompt
        print(json.dumps({"report": "Kiro report"}))
"""


class EngineSwitchTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.hub = Path(temp.name)
        self.box = self.hub / ".copilot-jobs"
        self.box.mkdir()
        # ハブ自身の作業は 1 通で渡す形（工程の切り替えを見るテスト）
        (self.box / "targets.json").write_text(json.dumps({"targets": {}, "hub_steps": False}), encoding="utf-8")
        # Kiro の代わりの実行ファイルはハブ（LLM が書ける場所）の外の専用のフォルダに置き、ウィザードと同じく
        # 明示登録してから使う（configure）。呼ばれた記録はさらに別のフォルダに書く（固定する一式に入れない）
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        self.outside = Path(outside.name)
        self.stub = self.outside / "kiro" / "kiro.py"
        self.stub.parent.mkdir()
        self.stub.write_text(MOCK_KIRO, encoding="utf-8")
        (self.outside / "records").mkdir()
        self.calls = self.outside / "records" / "calls"
        self.target = self.hub / "docs"
        self.target.mkdir()

    def cli(self, cmd, *args):
        result = subprocess.run(
            [sys.executable, str(GOALIE), *(cmd.split() if cmd.startswith("system ") else ["job", cmd]),
             "--dir", str(self.hub), *args],
            encoding="utf-8", capture_output=True, timeout=10,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def configure(self, mode="ok", *, force=False, limit=100, target_stages=None):
        target = {"dir": str(self.target), "description": "Docs work", "handoff_prompt": "private handoff",
                  "steps": False}
        if target_stages is not None:
            target["stage_engines"] = target_stages
        (self.box / "targets.json").write_text(json.dumps({
            "engine_switch": {
                "force_copilot": force,
                "stage_engines": {"investigation": "kiro", "route_ambiguous": "kiro", "reply_draft": "kiro"},
                "kiro": {"daily_credit_limit": limit, "remaining_credit_threshold": 20,
                         "max_credits_per_run": 10, "timeout_sec": 0.5 if mode == "timeout" else 5,
                         "command": [sys.executable, str(self.stub), str(self.calls), mode]},
            },
            "targets": {"docs": target},
            "routing": {"targets": ["docs"], "default": "docs"},
            "hub_steps": False,
        }), encoding="utf-8")
        register(self.hub, "kiro:")

    def submit(self, *args, stage="investigation", approved=True):
        flags = ["--stage", stage] if stage else []
        if stage and approved:
            flags += ["--stage-approved"]
        return self.cli("run", "--no-wait", "--prompt", "private prompt", *flags, *args)

    def result(self, job):
        return (self.box / "results" / f"{job}.md").read_text(encoding="utf-8")

    def copilot_complete(self, job):
        meta = runner.job_meta(self.box, "running", job)
        self.cli("dispatched", "--id", job)
        if meta.get("hub_worker"):
            self.cli("start", "--id", job)
        self.cli("finish", "--id", job, "--status", "ok")

    def fallback(self, job, reason):
        self.assertIn(job, self.cli("next"))
        self.copilot_complete(job)
        self.assertIn("選択 kiro / 実行 copilot", self.result(job))
        self.assertIn(reason, self.result(job))

    def test_engine_report_keeps_feed_answer_on_last_line(self):
        for stage, key in (("candidate_generation", "batch_id"), ("proposal_draft", "draft_id")):
            with self.subTest(stage=stage):
                meta = {"stage": stage, "engine_run": {"stage": stage, "selected": "auto", "actual": "copilot"}}
                answer = {key: "test"}
                report = runner.engine_report(meta, "処理しました。\n" + json.dumps(answer))
                self.assertIn("実行 copilot", report)
                self.assertEqual(runner.parse_json_object(report.splitlines()[-1]), answer)

    def test_legacy_without_config(self):
        job = self.submit(stage=None)
        self.assertIn(job, self.cli("next"))
        self.copilot_complete(job)
        self.assertNotIn("実行先", self.result(job))
        self.assertFalse(self.calls.exists())

    def test_force_copilot(self):
        self.configure(force=True)
        job = self.submit(approved=False)
        self.assertIn(job, self.cli("next"))
        self.copilot_complete(job)
        self.assertIn("force_copilot", self.result(job))
        self.assertFalse(self.calls.exists())

    def test_budget_and_usage_fallbacks(self):
        for mode, limit, reason, usage_calls in (
            ("ok", 9, "kiro_daily_limit", ""),
            ("unreadable", 100, "kiro_usage_unreadable", "usage\n"),
            ("low", 100, "kiro_remaining_low", "usage\n"),
        ):
            with self.subTest(mode=mode, limit=limit):
                self.calls.unlink(missing_ok=True)
                self.configure(mode, limit=limit)
                self.fallback(self.submit(), reason)
                self.assertEqual(self.calls.read_text() if self.calls.exists() else "", usage_calls)

    def test_kiro_success_settles_and_reuses_result(self):
        self.configure(limit=10)
        job = self.submit()
        self.assertEqual(self.cli("next"), "なし")
        self.assertIn("Kiro report", self.result(job))
        self.assertIn("選択 kiro / 実行 kiro / Kiro 2.5", self.result(job))
        ledger = json.loads((self.box / "kiro-credits.json").read_text())
        self.assertEqual(next(iter(ledger.values()))["charge"], 2.5)
        # Simulate interruption after ledger commit and before publishing the result.
        (self.box / "results" / f"{job}.md").unlink()
        (self.box / "done" / f"{job}.md").replace(self.box / "pending" / f"{job}.md")
        self.assertEqual(self.cli("next"), "なし")
        self.assertIn("Kiro report", self.result(job))
        self.assertEqual(self.calls.read_text(), "usage\nchat\nusage\n")
        self.fallback(self.submit(), "kiro_daily_limit")

    def test_kiro_failure_timeout_and_invalid_result_requeue_once(self):
        for mode, reason in (("fail", "kiro_failed"), ("timeout", "kiro_timeout"),
                             ("bad_result", "kiro_result_invalid")):
            with self.subTest(mode=mode):
                self.calls.unlink(missing_ok=True)
                self.configure(mode)
                self.fallback(self.submit(), reason)
                self.assertEqual(self.calls.read_text(), "usage\nchat\nusage\n")

    def test_approval_gate_does_not_block_fixed_copilot_stage(self):
        self.configure()
        held = self.submit(approved=False)
        ready = self.submit(stage="reply_draft", approved=False)
        self.assertIn(ready, self.cli("next"))
        self.assertIn("approval_pending", self.cli("system jobs show", "--format", "json"))
        self.assertTrue((self.box / "pending" / f"{held}.md").exists())
        self.copilot_complete(ready)
        self.assertIn("engine_config_invalid", self.result(ready))
        self.assertFalse(self.calls.exists())

    def test_target_stage_overrides_hub(self):
        self.configure(target_stages={"investigation": "copilot"})
        job = self.submit("--to", "docs")
        self.assertIn(job, self.cli("next"))
        self.assertFalse(self.calls.exists())

    def test_ambiguous_route_runs_only_the_candidate_decision(self):
        self.configure("route")
        job = self.submit("--to", "auto", stage="route_ambiguous")
        self.assertIn("private handoff", self.cli("next"))
        self.copilot_complete(job)
        self.assertIn("route_ambiguous: 選択 kiro / 実行 kiro", self.result(job))
        self.assertIn("routine_execution: 選択 copilot / 実行 copilot", self.result(job))

    def test_kiro_completion_continues_to_next_queued_job(self):
        self.configure()
        first = self.submit()
        second = self.submit(stage=None)
        self.assertIn(second, self.cli("next"))
        self.assertIn("Kiro report", self.result(first))

    def test_legacy_auto_routes_without_stage_approval(self):
        self.configure("route")
        job = self.submit("--to", "auto", stage=None)
        self.assertNotIn("approval_pending", self.cli("system jobs show", "--format", "json"))
        self.assertIn(job, self.cli("next"))
        self.assertIn("private handoff", self.cli("route", "--id", job, "--to", "docs"))
        self.copilot_complete(job)
        self.assertNotIn("実行先", self.result(job))
        self.assertFalse(self.calls.exists())

    def test_kiro_route_handles_null_engine_history(self):
        self.configure("route")
        job = self.submit("--to", "auto", stage="route_ambiguous")
        pending = self.box / "pending" / f"{job}.md"
        header, body = pending.read_text(encoding="utf-8").split("\n", 1)
        meta = json.loads(header.removeprefix("<!-- copilot-app-job: ").removesuffix(" -->"))
        meta["engine_history"] = None
        pending.write_text(f"<!-- copilot-app-job: {json.dumps(meta)} -->\n{body}", encoding="utf-8")
        # One activation drains the queue after Kiro writes the route.
        next_job = self.cli("next")
        self.assertIn(job, next_job)
        self.assertIn("private handoff", next_job)
        self.assertEqual(self.calls.read_text(), "usage\nchat\nusage\n")
        self.copilot_complete(job)
        self.assertIn("route_ambiguous: 選択 kiro / 実行 kiro", self.result(job))

    def test_recovered_kiro_attempt_retries_and_keeps_previous_charge(self):
        for state in ("expired", "legacy", "failed"):
            with self.subTest(state=state):
                self.configure(limit=20)
                self.calls.unlink(missing_ok=True)
                job = self.submit()
                payload = json.dumps([job, "investigation", "private prompt"], sort_keys=True)
                key = hashlib.sha256(payload.encode("utf-8")).hexdigest()
                now = datetime.now(timezone.utc)
                day = now.date().isoformat()
                attempt = {"day": day, "charge": 10, "state": "reserved"}
                path = self.box / "kiro-credits.json"
                if state == "expired":
                    attempt["expires_at"] = now.timestamp() + 300
                    path.write_text(json.dumps({key: attempt}), encoding="utf-8")
                    self.assertEqual(self.cli("next"), "なし")
                    self.assertFalse(self.calls.exists())
                    self.assertEqual(json.loads(path.read_text())[key], attempt)
                    self.assertTrue((self.box / "running" / f"{job}.md").exists())
                    attempt["expires_at"] = now.timestamp() - 1
                elif state == "legacy":
                    attempt["day"] = (now.date() - timedelta(days=1)).isoformat()
                else:
                    attempt.update(state="failed", reason="kiro_timeout")
                path.write_text(json.dumps({key: attempt}), encoding="utf-8")
                self.assertEqual(self.cli("next", "--stale", "0"), "なし")
                self.assertIn("Kiro report", self.result(job))
                self.assertEqual(self.calls.read_text(), "usage\nchat\nusage\n")
                ledger = json.loads(path.read_text())
                self.assertEqual(ledger[key]["state"], "ok")
                self.assertEqual(ledger[key]["charge"], 2.5)
                prior, = (record for attempt_key, record in ledger.items() if attempt_key != key)
                self.assertEqual(prior["state"], "failed")
                self.assertEqual(prior["charge"], 10)
                self.assertEqual(prior["day"], attempt["day"])
                if state != "legacy":
                    self.fallback(self.submit(), "kiro_daily_limit")

    def test_recovery_preserves_published_result_and_manifest(self):
        self.configure()
        for state in ("pending", "running"):
            with self.subTest(state=state):
                job = self.submit(approved=False)
                pending = self.box / "pending" / f"{job}.md"
                job_file = self.box / state / pending.name
                if state == "running":
                    pending.rename(job_file)
                result = self.box / "results" / pending.name
                report = "status: failed\n\nExisting report\n"
                result.write_text(report, encoding="utf-8")
                manifest = result.with_suffix(".artifacts.json")
                manifest.write_text('{"artifacts": []}', encoding="utf-8")
                self.assertEqual(self.cli("next"), "なし")
                self.assertFalse(job_file.exists())
                self.assertTrue((self.box / "done" / pending.name).exists())
                self.assertEqual(self.result(job), report)
                self.assertEqual(manifest.read_text(), '{"artifacts": []}')
                self.assertFalse(self.calls.exists())

    def test_done_handles_incomplete_engine_metadata(self):
        job = self.submit(stage=None)
        self.assertIn(job, self.cli("next"))
        running = self.box / "running" / f"{job}.md"
        meta = {"engine_history": [None, {}, {
            "stage": "investigation", "selected": "kiro", "actual": "kiro",
        }], "engine_run": {"stage": "routine_execution"}}
        running.write_text(f"<!-- copilot-app-job: {json.dumps(meta)} -->\nprivate prompt\n",
                           encoding="utf-8")
        report = self.hub / "report.md"
        report.write_text("Saved report", encoding="utf-8")
        self.cli("done", "--id", job, "--status", "ok", "--report-file", str(report))
        self.assertIn("Saved report", self.result(job))
        self.assertIn("investigation: 選択 kiro / 実行 kiro", self.result(job))
        self.assertNotIn("routine_execution", self.result(job))
