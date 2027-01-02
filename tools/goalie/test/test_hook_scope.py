"""フックが goalie の依頼のセッションだけに効くこと、報告なしで終わった依頼の作業先を空けること。"""
import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import action_approvals
import discipline
import goalie
import job_unstick
import runner

PUSH = "git push https://github.com/example/app.git main"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.hub, self.app, self.state, self.outbox = (root / name for name in ("hub", "app", "state", "outbox"))
        goalie.init_workspace(self.hub, "作業場", goalie.now_ts())
        for folder in (self.app, self.state, self.outbox, root / "copilot/skills/ltm-use"):
            folder.mkdir(parents=True)
        (root / "copilot/skills/ltm-use/SKILL.md").write_text("x", encoding="utf-8")
        (root / "copilot/skill-registry.json").write_text(json.dumps(
            {"skill_configs": {"ltm-use": {"store_root": str(root)}}}), encoding="utf-8")
        (self.state / "profile.json").write_text(json.dumps(
            {"packs": {"discipline": {"enabled": True, "mode": "active"}}, "env": {"agent_home": str(root / "copilot")}}),
            encoding="utf-8")
        self.box = self.hub / goalie.JOB_BOX
        runner.ensure_box(self.box)
        (self.box / runner.TARGETS).write_text(json.dumps({
            "targets": {"app": {"dir": str(self.app), "steps": False}}, "hub_steps": False,
            "discipline": {"state_dir": str(self.state)}}), encoding="utf-8")
        policy = goalie.load_policy(self.hub)
        policy["tools"] = {"mode": "assist", "git_push_hosts": ["gitlab.example.local"]}
        goalie.write_json(self.hub / "policy.json", policy)

    def event(self, name, sid, raw=None, cwd=None, **fields):
        payload = json.dumps({"cwd": str(cwd or self.app), "sessionId": sid, **fields}) if raw is None else raw
        out = io.StringIO()
        with patch("sys.stdin", io.StringIO(payload)), contextlib.redirect_stdout(out):
            self.assertEqual(goalie.main(["policy", "hook", "--event", name, "--state", str(self.state)]), 0)
        return json.loads(out.getvalue()) if out.getvalue().strip() else {}

    def tool(self, sid, command, event="preToolUse", **fields):
        return self.event(event, sid, toolName="powershell", toolArgs={"command": command}, **fields)

    def dispatch(self, prompt="資料を直す"):
        ident = runner.submit(self.box, prompt, to=str(self.app))
        self.assertEqual(runner.claim_next(self.box), ident)
        text = runner.job_text(self.box, ident, runner.self_command("python", self.hub, None), 0, 0, "python", hub=self.hub)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(runner.main(["dispatched", "--dir", str(self.hub), "--id", ident]), 0)
        return ident, text.split("--- 渡す依頼 ---\n", 1)[1].split("--- ここまで ---")[0]

    def later(self, seconds=61):
        return time.time() + seconds

    def status(self, ident):
        return (self.box / "results" / f"{ident}.md").read_text(encoding="utf-8")


class ScopeTest(Base):
    def test_other_sessions_in_the_same_folder_are_untouched(self):
        ident, handed = self.dispatch()
        before = sorted(p for p in self.state.rglob("*"))
        self.assertEqual(self.event("sessionStart", "me", initialPrompt="この資料を見て"), {})
        self.assertEqual(self.event("userPromptSubmitted", "me", prompt="直して\n" * 300 + handed), {})
        for command in (PUSH, "rm -rf .", "python install.py", f'echo x > "{self.state / "profile.json"}"'):
            self.assertEqual(self.tool("me", command), {})
        self.assertEqual(self.tool("me", "ls", "postToolUse", toolResult={"resultType": "success", "textResultForLlm": ""}), {})
        self.assertEqual(self.event("agentStop", "me", stopReason="end_turn"), {})
        self.assertEqual(self.event("errorOccurred", "me", recoverable=False, errorContext="system", error={}), {})
        self.assertEqual(self.event("sessionEnd", "me", reason="error"), {})
        self.assertEqual(sorted(p for p in self.state.rglob("*")), before)
        runner.expire_dispatched(self.box, self.later(), runner.DISPATCH_STALE)
        self.assertTrue((self.box / "dispatched" / f"{ident}.md").exists())
        self.assertEqual(action_approvals.load(self.box)["rows"], {})

    def test_folder_without_a_job_is_untouched(self):
        self.assertEqual(self.event("sessionStart", "me"), {})
        self.assertEqual(self.tool("me", PUSH), {})
        self.assertEqual(self.event("preToolUse", "me", raw="{"), {})

    def test_failures_deny_only_goalie_sessions(self):
        _, handed = self.dispatch()
        self.event("userPromptSubmitted", "worker", prompt=handed)
        with patch.object(goalie, "decide_folder", side_effect=RuntimeError("x")):
            self.assertEqual(self.tool("me", "ls"), {})
            self.assertEqual(self.tool("worker", "ls")["permissionDecision"], "deny")

    def test_worker_is_recognized_even_before_the_mark_exists(self):
        ident = runner.submit(self.box, "資料を直す", to=str(self.app))
        runner.claim_next(self.box)
        base = runner.self_command("python", self.hub, None)
        text = runner.job_text(self.box, ident, base, 0, 0, "python", hub=self.hub)
        self.event("userPromptSubmitted", "worker", prompt="次を実行します。\n" + text.split("--- 渡す依頼 ---\n", 1)[1])
        with contextlib.redirect_stdout(io.StringIO()):
            runner.main(["dispatched", "--dir", str(self.hub), "--id", ident])
        first = self.tool("worker", "ls", "postToolUse", toolResult={"resultType": "success", "textResultForLlm": ""})
        self.assertIn(ident, first["additionalContext"])
        self.assertEqual(self.tool("worker", "ls", "postToolUse",
                                   toolResult={"resultType": "success", "textResultForLlm": ""}), {})
        self.assertIn("承認", self.tool("worker", PUSH)["permissionDecisionReason"])

    def test_step_command_identifies_a_worker_without_the_heading(self):
        ident, _ = self.dispatch()
        self.assertEqual(self.tool("worker", PUSH), {})
        self.tool("worker", f'python "C:/tools/goalie/goalie.py" job step --dir C:/hub --id {ident} --words "資料"')
        self.assertIn("承認", self.tool("worker", PUSH)["permissionDecisionReason"])

    def test_hub_stays_guarded_for_every_session(self):
        denied = self.event("preToolUse", "me", cwd=self.hub, toolName="edit", toolArgs={"path": "policy.json"})
        self.assertEqual(denied["permissionDecision"], "deny")


class EndTest(Base):
    def setUp(self):
        super().setUp()
        self.ident, handed = self.dispatch()
        self.event("sessionStart", "worker", initialPrompt=handed)

    def test_ended_session_fails_the_job_and_frees_the_folder(self):
        following = runner.submit(self.box, "次の依頼", to=str(self.app))
        self.assertIsNone(runner.claim_next(self.box))
        self.event("sessionEnd", "worker", reason="complete")
        self.assertIsNone(runner.claim_next(self.box))                 # 再開していないことを 1 分だけ確かめる
        now = self.later()
        self.assertEqual(runner.claim_next(self.box, wall=lambda: now), following)
        self.assertIn("status: failed", self.status(self.ident))
        self.assertIn("報告しないまま終わりました", self.status(self.ident))

    def test_resumed_session_is_not_failed(self):
        self.event("sessionEnd", "worker", reason="user_exit")
        self.event("sessionStart", "worker", source="resume")
        runner.settle_ended(self.box, self.later())
        self.assertFalse((self.box / "results" / f"{self.ident}.md").exists())

    def test_only_fatal_errors_of_the_main_agent_count(self):
        for fields in (dict(recoverable=True, errorContext="system"), dict(recoverable=False, errorContext="tool_execution"),
                       dict(recoverable=False, errorContext="system", agentId="sub")):
            self.event("errorOccurred", "worker", error={"message": "secret"}, **fields)
        runner.settle_ended(self.box, self.later())
        self.assertFalse((self.box / "results" / f"{self.ident}.md").exists())
        self.event("errorOccurred", "worker", error={"message": "secret"}, recoverable=False, errorContext="model_call")
        self.event("agentStop", "worker")                                # エラーの後に手番の終わりが続いても、再開とは数えない
        runner.settle_ended(self.box, self.later())
        self.assertIn("エラーで止まり", self.status(self.ident))
        self.assertNotIn("secret", self.status(self.ident))

    def test_job_waiting_for_approval_is_kept(self):
        self.tool("worker", PUSH)
        self.assertEqual(self.event("agentStop", "worker"), {})
        self.event("sessionEnd", "worker", reason="complete")
        runner.settle_ended(self.box, self.later())
        self.assertFalse((self.box / "results" / f"{self.ident}.md").exists())

    def test_old_attempt_does_not_end_the_new_one(self):
        self.event("sessionEnd", "worker", reason="complete")
        path = self.box / "dispatched" / f"{self.ident}.md"
        meta, body = runner.split_meta(path.read_text(encoding="utf-8"), strict=True)
        runner.store_engine_job(self.box, path, {**meta, "attempt": 2}, body)
        self.assertEqual(runner.session_ended(self.box, self.ident, self.later()), "")

    def test_uncertain_job_is_not_failed_but_frees_the_folder(self):
        self.event("sessionEnd", "worker", reason="complete")
        following = runner.submit(self.box, "次の依頼", to=str(self.app))
        now = self.later()
        with patch.object(runner, "_uncertain", side_effect=lambda box, path: path.stem == self.ident), \
                patch.object(runner.time, "time", return_value=now):
            self.assertEqual(runner.claim_next(self.box, wall=lambda: now), following)
        self.assertFalse((self.box / "results" / f"{self.ident}.md").exists())
        self.assertTrue((self.box / "held/unknown" / f"{self.ident}.md").exists())

    def test_turn_end_asks_for_the_report_once(self):
        answer = self.event("agentStop", "worker", stopReason="end_turn")
        self.assertEqual(answer["decision"], "block")
        self.assertIn("FAILED", answer["reason"])
        self.assertEqual(self.event("agentStop", "worker"), {})

    def test_no_reminder_after_the_report(self):
        with contextlib.redirect_stdout(io.StringIO()):
            runner.main(["finish", "--dir", str(self.hub), "--id", self.ident, "--status", "ok", "--note", "済み"])
        self.assertEqual(self.event("agentStop", "worker"), {})


class SilenceTest(Base):
    def stuck(self, *extra):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(goalie.main(["system", "jobs", "notify-stuck", "--dir", str(self.hub),
                                          "--outbox", str(self.outbox), *extra]), 0, out.getvalue())
        return [json.loads(p.read_text(encoding="utf-8")) for p in self.outbox.glob("*.stuck.json")]

    def age(self, path, seconds):
        os.utime(path, (time.time() - seconds,) * 2)

    def test_silent_session_is_reported_after_half_an_hour(self):
        ident, handed = self.dispatch()
        self.event("userPromptSubmitted", "worker", prompt=handed)
        job = self.box / "dispatched" / f"{ident}.md"
        self.age(job, 2400)
        self.assertEqual(self.stuck(), [])                              # 40 分前に振ったが、いま動いている
        self.age(discipline.claim_path(self.state, ident, "worker"), 1900)
        ledger = self.hub / "submitted.json"
        ledger.write_text("{壊れた台帳", encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()):
            notice, = self.stuck("--ledger", str(ledger))               # 台帳が読めなくても知らせる
        self.assertIn("動きがない", notice["possible_causes"][0])
        self.assertNotIn("request", notice)
        for path in self.outbox.glob("*.stuck.json"):
            path.unlink()
        request = {"request_id": "tm-1", "message_id": "1", "text": "直して"}
        ledger.write_text(json.dumps({"tm-1": {"dir": str(self.hub), "job": ident, "request": request}}), encoding="utf-8")
        notice, = self.stuck("--ledger", str(ledger))
        self.assertEqual(notice["request"], request)
        self.assertIn("system jobs close", notice["next_step"])
        self.assertNotIn(str(self.hub), json.dumps(notice, ensure_ascii=False))
        self.assertEqual(self.stuck()[0]["notification_id"], notice["notification_id"])
        self.assertIn("セッションの最後の動き 31 分前", job_unstick._describe(job_unstick._rows(self.box, self.hub, time.time())[0]))
        self.tool("worker", "ls")
        self.assertEqual(self.stuck(), [])                              # 動き出したら取り下げる
        self.assertFalse((self.box / "results" / f"{ident}.md").exists())

    def test_missing_start_is_reported(self):
        ident, _ = self.dispatch()
        self.age(self.box / "dispatched" / f"{ident}.md", 1900)
        self.assertIn("開始の記録がない", self.stuck()[0]["possible_causes"][0])

    def test_minutely_check_settles_ended_sessions(self):
        ident, handed = self.dispatch()
        self.event("userPromptSubmitted", "worker", prompt=handed)
        self.event("sessionEnd", "worker", reason="error")
        path = discipline.claim_path(self.state, ident, "worker")
        discipline.write_json(path, {**discipline.read_json(path), "ended_at": time.time() - 61})
        self.assertEqual(self.stuck(), [])
        self.assertIn("status: failed", self.status(ident))


class MigrationTest(unittest.TestCase):
    def test_untouched_old_hooks_are_recognized(self):
        old = goalie.hooks_json("python", Path("/state"), None, goalie.LEGACY_HOOK_EVENTS)
        self.assertTrue(goalie.legacy_folder_hook(old))
        old["hooks"]["preToolUse"][0]["timeoutSec"] = 30
        self.assertFalse(goalie.legacy_folder_hook(old))


if __name__ == "__main__":
    unittest.main()
