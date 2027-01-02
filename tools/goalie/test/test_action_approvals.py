"""フックの「補助」と、承認待ち（停止・通知・承認・再開）を確かめる。"""

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import action_approvals as aa
import execution_exceptions as ee
import goalie
import runner

PUSH = "git push https://github.com/example/app main"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.root = root
        self.ws, self.app, self.vault, self.state = root / "hub", root / "app", root / "vault", root / "state"
        self.outbox = root / "outbox"
        goalie.init_workspace(self.ws, "作業場", goalie.now_ts())
        for folder in (self.app, self.vault, self.state, self.outbox):
            folder.mkdir()
        (self.state / "profile.json").write_text(json.dumps({"packs": {"discipline": {"enabled": True}}}), encoding="utf-8")
        self.box = self.ws / goalie.JOB_BOX
        runner.ensure_box(self.box)
        (self.box / runner.TARGETS).write_text(json.dumps({
            "targets": {"app": {"dir": str(self.app), "steps": False}}, "hub_steps": False,
            "discipline": {"state_dir": str(self.state)}}), encoding="utf-8")
        config = self.ws / ".goalie" / "obsidian.json"
        config.write_text(json.dumps({"vault": str(self.vault), "wiki_dir": "llm-wiki"}), encoding="utf-8")
        self.tools()

    def tools(self, **extra):
        policy = goalie.load_policy(self.ws)
        policy["tools"] = {"mode": "assist", "git_push_hosts": ["gitlab.example.local"], **extra}
        goalie.write_json(self.ws / "policy.json", policy)

    def hook(self, tool, args, *, cwd=None, sid="s1"):
        payload = {"cwd": str(cwd or self.ws), "toolName": tool, "sessionId": sid, "toolArgs": args}
        found = aa.discipline.find_marks(self.state, Path(payload["cwd"]))
        for mark in reversed(found[1] if found else []):    # いま動いている依頼のセッションとして控える
            if aa._live(self.box, mark["job_id"]) and mark["job_id"] not in aa.released_jobs(self.box):
                aa.discipline.claim_session(self.state, mark["job_id"], mark.get("attempt", 1), sid)
                break
        output = io.StringIO()
        with patch("sys.stdin", io.StringIO(json.dumps(payload))), contextlib.redirect_stdout(output):
            self.assertEqual(goalie.main(["policy", "hook", "--state", str(self.state)]), 0)
        text = output.getvalue().strip()
        data = json.loads(text) if text else {}
        return data.get("permissionDecisionReason", "") if data.get("permissionDecision") == "deny" else ""

    def post(self, command, stdout, sid):
        payload = {"cwd": str(self.ws), "toolName": "powershell", "sessionId": sid, "toolArgs": {"command": command},
                   "toolResult": {"resultType": "success", "textResultForLlm": stdout}}
        with patch("sys.stdin", io.StringIO(json.dumps(payload))), contextlib.redirect_stdout(io.StringIO()):
            goalie.main(["policy", "hook", "--event", "postToolUse", "--state", str(self.state)])

    def shell(self, command, **kw):
        return self.hook("powershell", {"command": command}, **kw)

    def dispatch(self, prompt="見積りツールの修正", to=None):
        """依頼を置き、取り出して、振り先へ渡し終えた状態にする。"""
        ident = runner.submit(self.box, prompt, to=str(to or self.app))
        self.hand_over(ident)
        return ident

    def hand_over(self, ident):
        self.assertEqual(runner.claim_next(self.box), ident)
        base = runner.self_command("python", self.ws, None)
        text = runner.job_text(self.box, ident, base, 0, 0, "python", hub=self.ws)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(runner.main(["dispatched", "--dir", str(self.ws), "--id", ident]), 0)
        return text

    def sync(self, *extra):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(goalie.main(["system", "jobs", "sync-approvals", "--dir", str(self.ws),
                                          "--outbox", str(self.outbox), *extra]), 0)
        return out.getvalue()

    def note(self):
        return ee.read_note(self.ws) or ""

    def tick(self, label):
        path = ee.note_path(self.ws)
        text = path.read_text(encoding="utf-8")
        changed = re.sub(rf"- \[ \] ({re.escape(label)})", r"- [x] \1", text, count=1)
        self.assertNotEqual(text, changed, text)
        path.write_text(changed, encoding="utf-8")


class AssistModeTest(Base):
    def test_unknown_tools_and_ordinary_work_pass_in_the_hub(self):
        for tool, args in (("skill", {"skill": "x"}), ("brand_new_tool", {"foo": 1}), ("create_session", {"path": "x"}),
                           ("web_fetch", {"url": "https://example.com"}), ("mcp__x__y", {"a": 1}),
                           ("view", {"path": str(self.root)}), ("edit", {"path": str(self.ws / "outbox/a.md"), "content": "x"})):
            with self.subTest(tool=tool):
                self.assertEqual(self.hook(tool, args), "")
        nxt = runner.self_command("python", self.ws, None).replace("<CMD>", "next")
        for command in (nxt, nxt + " 2>&1 | Out-String", f'cd "{self.ws}"; {nxt}', "Get-ChildItem", "Get-Content policy.json",
                        "git status", "rm -rf node_modules", "Remove-Item -Recurse -Force ./dist",
                        f'python "{Path(goalie.__file__)}" system jobs show --dir "{self.ws}"'):
            with self.subTest(command=command):
                self.assertEqual(self.shell(command), "")

    def test_mode_absent_keeps_strict(self):
        policy = goalie.load_policy(self.ws)
        policy["tools"] = {}
        goalie.write_json(self.ws / "policy.json", policy)
        self.assertIn("担当の仕事が特定できない", self.shell("Get-ChildItem"))

    def test_report_joined_with_a_read_only_check_passes_when_installed(self):
        # 配置済みの goalie は本体が保護対象。報告の前に python -c で検査しても、動かすだけなら止めない。
        installed = self.root / "tools" / "goalie"
        installed.mkdir(parents=True)
        script = installed / "runner.py"
        script.write_text("", encoding="utf-8")
        answer = self.box / "tmp" / "x.t1.md"
        check = f"""python -c "import pathlib; assert pathlib.Path(r'{answer}').read_text(encoding='utf-8')" """
        report = f'python "{script}" report --dir "{self.ws}" --ticket t1'
        with patch.object(aa, "__file__", str(installed / "action_approvals.py")):
            for command in (report, f"{check}; if ($LASTEXITCODE -eq 0) {{ {report} }}", f"{check} && {report}",
                            f"{check}\n{report}"):
                with self.subTest(command=command):
                    self.assertEqual(self.shell(command), "")
            for command in (f'Set-Content "{script}" x; {report}', f"{report} > \"{script}\"",
                            f'{report} | Set-Content "{script}"', f'rm python "{script}" report',
                            f'rm {{ python "{script}" report', f'echo python "{script}" report | xargs rm',
                            f"""python -c "open(r'{script}', 'w')"; {report}""",
                            f"{check}; {report}; Set-Content policy.json x",
                            f'{check}; python "{installed / "other.py"}" report',
                            f'{check}; python "{script}" unknown'):
                with self.subTest(command=command):
                    self.assertIn("変えられません", self.shell(command))

    def test_settings_records_and_human_commands_are_stopped_and_reported(self):
        note = ee.note_path(self.ws)
        for path in ("policy.json", ".goalie/workspace.json", ".copilot-jobs/pending/x.md", ".github/hooks/goalie.json", note):
            with self.subTest(path=path):
                self.assertIn("変えられません", self.hook("edit", {"path": str(path), "content": "x"}))
        for command in ("Set-Content policy.json '{}'", "echo x > .copilot-jobs/action-approvals.json",
                        "rm -rf .goalie", """python -c "open('policy.json','w')" """, "cd .goalie; echo 1 > works.json"):
            with self.subTest(command=command):
                self.assertIn("変えられません", self.shell(command))
        for tail in ("system jobs approvals --id x --decision once", "system jobs close", "proposal approve x"):
            with self.subTest(tail=tail):
                self.assertIn("人が", self.shell(f'python "{Path(goalie.__file__)}" {tail} --dir "{self.ws}"'))
        self.sync()
        self.assertIn("## 止めた操作", self.note())
        self.assertNotIn("1 回だけ許可", self.note())

    def test_deny_list_still_wins(self):
        self.tools(deny=["skill"], shell="deny")
        self.assertIn("止めています", self.hook("skill", {}))
        self.assertIn("deny", self.shell("ls"))

    def test_broad_delete(self):
        self.dispatch()
        for command in ("rm -rf .", "rm -rf *", "rm -rf ..", "rm -rf /", "rm -rf ~", "Remove-Item -Recurse -Force $target",
                        "Remove-Item -Path .git -Recurse", "git clean -fdx", 'powershell -Command "Remove-Item -Recurse *"',
                        "rmdir /s /q ..", "cd ..; rm -rf app", "Get-ChildItem | Remove-Item -Recurse",
                        "rm -rf /opt/zz-other", "rm -rf build ../other/*/../.."):
            with self.subTest(command=command):
                self.assertTrue(aa.broad_delete(command, self.app, self.app), command)
        for command in ("rm -rf build", "rm -rf src/gen dist", "Remove-Item a.txt", "git clean -n", "echo rm -rf /",
                        "Remove-Item -Recurse -Force build -ErrorAction SilentlyContinue",
                        f'rm -rf "{Path(tempfile.gettempdir()) / "zz-other"}"'):
            with self.subTest(command=command):
                self.assertFalse(aa.broad_delete(command, self.app, self.app), command)


class QueueKeepsMovingTest(Base):
    """承認を待つ間も、同じフォルダの次の依頼を安全なときは先に進める。"""

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=self.app, check=True,
                       capture_output=True)

    def repository(self):
        self.git("init", "-b", "main")
        (self.app / "a.txt").write_text("1", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-m", "1")

    def test_clean_repository_is_released_and_the_old_session_stays_stopped(self):
        self.repository()
        first = self.dispatch("先の依頼")
        self.shell(PUSH, cwd=self.app)
        self.sync()
        self.assertNotIn("次の依頼も待っています", self.note())
        second = self.dispatch("次の依頼")
        self.assertTrue(self.shell("git status", cwd=self.app, sid="s1"))      # 止まったセッションは止まったまま
        self.assertEqual(self.shell("git status", cwd=self.app, sid="s2"), "")
        self.assertIn("承認待ち", self.shell("rm -rf .", cwd=self.app, sid="s2"))
        self.assertEqual({row["job_id"] for row in aa.waiting(self.box)}, {first, second})
        # 許可しても、いま動いている依頼が終わるまでは同じフォルダに重ねない
        aa.choose(self.box, aa.waiting(self.box)[0]["id"], "once")
        aa.settle(self.box)
        self.assertTrue((self.box / "pending" / f"{first}.md").exists())
        self.assertTrue(self.shell("git status", cwd=self.app, sid="s1"))
        self.assertIsNone(runner.claim_next(self.box))
        self.assertTrue(runner.finish(self.box, second, "ok", "x", state="dispatched"))
        self.hand_over(first)
        self.assertEqual(self.shell(PUSH, cwd=self.app, sid="s3"), "")

    def test_changed_content_needs_a_new_approval(self):
        self.repository()
        ident = self.dispatch()
        self.shell(PUSH, cwd=self.app)
        aa.choose(self.box, aa.waiting(self.box)[0]["id"], "once")
        aa.settle(self.box)
        (self.app / "a.txt").write_text("2", encoding="utf-8")
        self.git("commit", "-am", "2")
        self.hand_over(ident)
        self.assertIn("承認待ち", self.shell(PUSH, cwd=self.app, sid="s2"))

    def test_unsaved_changes_or_a_delete_keep_the_folder(self):
        self.repository()
        for prepare, command in ((lambda: (self.app / "b.txt").write_text("x", encoding="utf-8"), PUSH),
                                 (lambda: (self.app / "b.txt").unlink(), "rm -rf .")):
            prepare()
            ident = self.dispatch()
            self.shell(command, cwd=self.app, sid=ident)
            runner.submit(self.box, "次", to=str(self.app), job_id=None)
            self.assertIsNone(runner.claim_next(self.box))
            self.sync()
            self.assertIn("次の依頼も待っています", self.note())
            self.assertTrue(runner.finish(self.box, ident, "failed", "x", state="dispatched"))
            later = runner.claim_next(self.box)
            runner.finish(self.box, later, "failed", "x")

    def test_hub_job_does_not_block_the_hub(self):
        ident = runner.submit(self.box, "ハブの作業")
        self.hand_over(ident)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(runner.main(["start", "--dir", str(self.ws), "--id", ident]), 0)
        self.post(f'python "{Path(runner.__file__).resolve()}" start --dir "{self.ws}" --id {ident}', out.getvalue(), sid="w")
        self.assertIn("承認待ち", self.shell(PUSH, sid="w"))
        later = runner.submit(self.box, "次のハブの作業")
        self.assertEqual(runner.claim_next(self.box), later)


class ApprovalFlowTest(Base):
    def test_folder_without_a_job_is_untouched(self):
        self.assertEqual(self.shell(PUSH, cwd=self.app), "")

    def test_notice_carries_the_original_request(self):
        ident = self.dispatch()
        self.shell(PUSH, cwd=self.app)
        request = {"request_id": "tm-1", "message_id": "1", "text": "見積りを直して"}
        ledger = self.root / "submitted.json"
        ledger.write_text(json.dumps({"tm-1": {"dir": str(self.ws), "job": ident, "request": request}}), encoding="utf-8")
        self.sync("--ledger", str(ledger))
        sent, = self.outbox.glob("*.approval.json")
        text = sent.read_text(encoding="utf-8")
        self.assertEqual(json.loads(text)["request"], request)
        self.assertNotIn("example/app", text)

    def test_stop_notify_approve_resume_finish(self):
        ident = self.dispatch()
        self.assertEqual(self.shell("npm test", cwd=self.app), "")
        why = self.shell(PUSH, cwd=self.app)
        self.assertIn("承認待ち", why)
        # 止まったセッションは読むことしかできない（報告で「失敗」に倒さない）
        self.assertIn("承認待ち", self.shell("git status", cwd=self.app))
        self.assertEqual(self.hook("view", {"path": "a"}, cwd=self.app), "")
        # 期限切れでも、承認を待つ間は失敗にしない
        self.assertIsNone(runner.claim_next(self.box, wall=lambda: goalie.now_ts() + 7 * 3600))
        self.assertTrue((self.box / "dispatched" / f"{ident}.md").exists())

        self.sync()
        note = self.note()
        for text in ("## 承認待ち（1 件）", "見積りツールの修正", "github.com/example/app", PUSH, "1 回だけ許可して再開する",
                     "この作業場所では、この送信先を90日間確認せずに許可して再開する", "却下して依頼を終える",
                     "までに選ばないと期限切れになります"):
            self.assertIn(text, note)
        self.assertIn("要確認: 作業が承認待ちで止まっています（1 件）", aa.today_line(self.box))
        sent = list(self.outbox.glob("*.approval.json"))
        self.assertEqual(len(sent), 1)
        payload = sent[0].read_text(encoding="utf-8")
        self.assertEqual(json.loads(payload)["type"], "goalie-approval")
        for secret in ("見積り", "example/app", ident):
            self.assertNotIn(secret, payload)
        self.sync()
        self.assertEqual(len(list(self.outbox.glob("*.approval.json"))), 1)
        self.assertNotIn("request", json.loads(payload))

        self.tick("1 回だけ許可")
        self.sync()
        self.assertTrue((self.box / "pending" / f"{ident}.md").exists())
        self.assertEqual(aa.today_line(self.box), "")
        self.assertEqual(list(self.outbox.glob("*.approval.json")), [])
        text = self.hand_over(ident)
        self.assertIn(PUSH, text)
        self.assertIn("見積りツールの修正", text)
        # 前のセッションは動けない。新しいセッションは承認された操作だけを通せる
        self.assertTrue(self.shell(PUSH, cwd=self.app, sid="s1"))
        self.assertIn("承認待ち", self.shell(PUSH + " --force", cwd=self.app, sid="s2"))

    def test_once_is_consumed(self):
        ident = self.dispatch()
        self.shell(PUSH, cwd=self.app)
        self.sync()
        self.tick("1 回だけ許可")
        self.sync()
        self.hand_over(ident)
        self.assertEqual(self.shell(PUSH, cwd=self.app, sid="s2"), "")
        with patch.object(aa, "GRACE_SEC", -1):
            self.assertIn("承認待ち", self.shell(PUSH, cwd=self.app, sid="s2"))

    def test_always_allows_this_remote_only(self):
        ident = self.dispatch()
        self.shell(PUSH, cwd=self.app)
        self.sync()
        self.tick("この作業場所では、この送信先を90日間")
        self.sync()
        self.hand_over(ident)
        self.assertEqual(self.shell("git push git@github.com:example/app.git topic", cwd=self.app, sid="s2"), "")
        self.assertIn("承認待ち", self.shell("git push https://github.com/example/other main", cwd=self.app, sid="s2"))

    def test_reject_finishes_as_failed_and_frees_the_folder(self):
        ident = self.dispatch()
        self.shell(PUSH, cwd=self.app)
        self.sync()
        self.tick("却下して")
        self.sync()
        self.assertIn("status: failed", (self.box / "results" / f"{ident}.md").read_text(encoding="utf-8"))
        self.assertEqual(runner.busy_targets(self.box, str(self.ws)), set())
        self.assertEqual(self.shell("git status", cwd=self.app), "")

    def test_two_ticks_do_nothing_and_are_explained(self):
        ident = self.dispatch()
        self.shell(PUSH, cwd=self.app)
        self.sync()
        self.tick("1 回だけ許可")
        self.tick("却下して")
        self.sync()
        self.assertTrue((self.box / "dispatched" / f"{ident}.md").exists())
        self.assertIn("1 つだけ選んでください", self.note())

    def test_confirm_tool_and_command_line_decision(self):
        self.tools(confirm=["mail_send"])
        ident = self.dispatch()
        self.assertIn("承認待ち", self.hook("mail_send", {"to": "a"}, cwd=self.app))
        listing = io.StringIO()
        with contextlib.redirect_stdout(listing):
            self.assertEqual(goalie.main(["system", "jobs", "approvals", "--dir", str(self.ws)]), 0)
        key = next(iter(aa.waiting(self.box)))["id"]
        self.assertIn(key, listing.getvalue())
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(goalie.main(["system", "jobs", "approvals", "--dir", str(self.ws), "--id", key,
                                          "--decision", "once"]), 0)
        self.hand_over(ident)
        self.assertEqual(self.hook("mail_send", {"to": "a"}, cwd=self.app, sid="s2"), "")
        self.assertIn("承認待ち", self.hook("mail_send", {"to": "b"}, cwd=self.app, sid="s2"))

    def test_other_note_updates_do_not_lose_a_tick(self):
        ident = self.dispatch()
        self.shell(PUSH, cwd=self.app)
        self.sync()
        self.tick("1 回だけ許可")
        ee.write_note(self.ws, self.box)
        self.sync()
        self.assertTrue((self.box / "pending" / f"{ident}.md").exists())

    def test_steps_job_resumes_at_the_same_step(self):
        data = json.loads((self.box / runner.TARGETS).read_text(encoding="utf-8"))
        data["targets"]["app"].pop("steps")
        (self.box / runner.TARGETS).write_text(json.dumps(data), encoding="utf-8")
        ident = self.dispatch()
        before = runner.load_steps(self.box, ident)
        self.assertIsNotNone(before)
        self.shell(PUSH, cwd=self.app)
        self.sync()
        self.tick("1 回だけ許可")
        self.sync()
        self.assertEqual(runner.load_steps(self.box, ident)["at"], before["at"])
        self.assertIn(PUSH, self.hand_over(ident))

    def test_closed_job_drops_the_request(self):
        ident = self.dispatch()
        self.shell(PUSH, cwd=self.app)
        self.assertTrue(runner.finish(self.box, ident, "failed", "x", state="dispatched"))
        self.sync()
        self.assertEqual(aa.waiting(self.box), [])

    def test_waiting_is_shown_in_the_queue_and_not_reported_as_stuck(self):
        self.dispatch()
        self.shell(PUSH, cwd=self.app)
        later = runner.submit(self.box, "次", to=str(self.app))
        reasons = dict(runner.pending_reasons(self.box, str(self.ws)))
        self.assertIn("承認待ち", reasons[later])

    def test_long_command_is_refused_without_a_request(self):
        self.dispatch()
        self.assertIn("短い", self.shell(PUSH + " " + "x" * 3000, cwd=self.app))
        self.assertEqual(aa.waiting(self.box), [])

    def test_hub_job_from_claim_to_finish_through_the_hook(self):
        """取り出しから完了まで、goalie が渡すコマンドを一つずつフックに通す。"""
        ident = runner.submit(self.box, "ハブの作業")
        nxt = runner.self_command("python", self.ws, None).replace("<CMD>", "next")
        self.assertEqual(self.shell(nxt, sid="hub"), "")
        self.assertEqual(runner.claim_next(self.box), ident)
        text = runner.job_text(self.box, ident, runner.self_command("python", self.ws, None), 0, 0, "python", hub=self.ws)
        self.assertEqual(self.hook("create_session", {"prompt": text}, sid="hub"), "")
        commands = [line.strip() for line in text.splitlines() if "runner.py" in line]
        self.assertGreaterEqual(len(commands), 3)
        for command in commands:
            sid = "hub" if command == commands[0] else "worker"
            self.assertEqual(self.shell(command, sid=sid), "", command)
            if " start " in command:
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(runner.main(["start", "--dir", str(self.ws), "--id", ident]), 0)
                self.post(command, out.getvalue(), sid=sid)
        self.assertIn("承認待ち", self.shell(PUSH, sid="worker"))
        self.assertEqual(self.shell(nxt, sid="hub"), "")          # 取り出し役は止めない
        self.assertIn("承認待ち", self.shell("git status", sid="worker"))
        report = re.search(r"結果を (\S+?\.md) に書きます", text)[1]
        self.assertEqual(self.hook("create", {"path": report, "content": "OK"}, sid="other"), "")


class ApprovalLifetimeTest(Base):
    def ledger(self):
        return json.loads((self.box / aa.LEDGER).read_text(encoding="utf-8"))

    def write_ledger(self, data):
        (self.box / aa.LEDGER).write_text(json.dumps(data), encoding="utf-8")

    def grant_always(self):
        ident = self.dispatch()
        self.shell(PUSH, cwd=self.app)
        self.sync()
        self.tick("この作業場所では、この送信先を90日間")
        self.sync()
        self.hand_over(ident)
        return ident

    def ago(self, days):
        return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")

    def test_always_needs_same_cwd_and_unexpired(self):
        self.grant_always()
        grant = self.ledger()["always"][0]
        self.assertEqual(grant["cwd"], str(self.app))
        self.assertTrue(grant["id"] and grant["ticket"] and grant["expires_at"])
        self.assertEqual(self.shell(PUSH, cwd=self.app, sid="s2"), "")
        data = self.ledger()
        data["always"][0]["cwd"] = str(self.vault)
        self.write_ledger(data)
        self.assertIn("承認待ち", self.shell("git push git@github.com:example/app.git topic", cwd=self.app, sid="s3"))

    def test_always_expires_back_to_approval(self):
        self.grant_always()
        self.assertEqual(self.shell(PUSH, cwd=self.app, sid="s2"), "")
        data = self.ledger()
        data["always"][0]["expires_at"] = self.ago(1)
        self.write_ledger(data)
        self.assertIn("承認待ち", self.shell("git push git@github.com:example/app.git topic", cwd=self.app, sid="s3"))

    def test_legacy_always_is_migrated_then_expires(self):
        ident = self.dispatch()
        self.shell(PUSH, cwd=self.app)
        aa.choose(self.box, aa.waiting(self.box)[0]["id"], "always")
        aa.settle(self.box)
        self.hand_over(ident)
        self.assertEqual(self.shell(PUSH, cwd=self.app, sid="s2"), "")
        data = self.ledger()
        data["always"] = [{"kind": "push", "value": "github.com/example/app", "at": aa._now()}]
        self.write_ledger(data)
        self.assertEqual(self.shell(PUSH, cwd=self.app, sid="s2"), "")
        self.sync()
        grant = self.ledger()["always"][0]
        self.assertTrue(grant["expires_at"] and grant["id"] and grant["ticket"])
        self.assertNotIn("cwd", grant)
        self.assertEqual(self.shell(PUSH, cwd=self.app, sid="s3"), "")
        data = self.ledger()
        data["always"][0]["expires_at"] = self.ago(1)
        self.write_ledger(data)
        self.assertIn("承認待ち", self.shell("git push git@github.com:example/app.git topic", cwd=self.app, sid="s4"))

    def test_revoke_tick_drops_always(self):
        self.grant_always()
        self.assertEqual(self.shell(PUSH, cwd=self.app, sid="s2"), "")
        self.sync()
        self.assertIn("90日間の操作許可", self.note())
        self.assertIn("90日間の操作許可", aa.today_line(self.box))
        self.tick("取り消す")
        self.sync()
        self.assertEqual(self.ledger()["always"], [])
        history = (self.box / aa.HISTORY).read_text(encoding="utf-8")
        self.assertIn('"event": "revoke"', history)
        self.assertIn("承認待ち", self.shell("git push git@github.com:example/app.git topic", cwd=self.app, sid="s3"))

    def git(self, *args, cwd=None):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=cwd or self.app,
                       check=True, capture_output=True)

    def repository(self, folder=None):
        folder = folder or self.app
        self.git("init", "-b", "main", cwd=folder)
        (folder / "a.txt").write_text("1", encoding="utf-8")
        self.git("add", "-A", cwd=folder)
        self.git("commit", "-m", "1", cwd=folder)

    def expire_waiting(self):
        row = aa.waiting(self.box)[0]
        data = self.ledger()
        data["rows"][row["id"]]["at"] = self.ago(15)
        self.write_ledger(data)
        return row

    def add_target(self, name, folder):
        data = json.loads((self.box / runner.TARGETS).read_text(encoding="utf-8"))
        data["targets"][name] = {"dir": str(folder), "steps": False}
        (self.box / runner.TARGETS).write_text(json.dumps(data), encoding="utf-8")

    def test_waiting_expires_after_fourteen_days(self):
        ident = self.dispatch()
        self.shell(PUSH, cwd=self.app)
        row = self.expire_waiting()
        self.assertIn(ident, aa.held_jobs(self.box))
        self.sync()
        result = (self.box / "results" / f"{ident}.md").read_text(encoding="utf-8")
        self.assertIn("status: failed", result)
        self.assertIn("14日間選択がなかったため", result)
        self.assertNotIn("承認されなかったため", result)
        self.assertNotIn(ident, aa.held_jobs(self.box))
        self.assertEqual(aa.waiting(self.box), [])
        self.assertFalse(aa.choose(self.box, row["id"], "once"))
        history = (self.box / aa.HISTORY).read_text(encoding="utf-8")
        self.assertIn('"event": "expired"', history)
        self.assertNotIn('"event": "reject"', history)
        self.assertEqual(len(aa.holding(self.box)), 1)
        self.assertIn("## 変更の有無不明（1 件）", self.note())
        self.assertNotIn("## 解放可能", self.note())
        self.assertNotIn(PUSH, self.note())
        later = runner.submit(self.box, "次", to=str(self.app))
        self.assertIsNone(runner.claim_next(self.box))
        self.assertTrue((self.box / "pending" / f"{later}.md").exists())

    def test_waiting_is_overdue_at_exactly_fourteen_days(self):
        stamp = datetime(2026, 1, 1, tzinfo=timezone.utc)
        row = {"at": stamp.isoformat(timespec="seconds")}
        boundary = stamp + timedelta(days=aa.WAIT_DAYS)
        clock = type("Clock", (), {"now": staticmethod(lambda tz=None: boundary),
                                   "fromisoformat": staticmethod(datetime.fromisoformat)})
        with patch.object(aa, "datetime", clock):
            self.assertTrue(aa._overdue(row))
            clock.now = staticmethod(lambda tz=None: boundary - timedelta(seconds=1))
            self.assertFalse(aa._overdue(row))

    def test_listing_does_not_expire_waiting(self):
        ident = self.dispatch()
        self.shell(PUSH, cwd=self.app)
        row = aa.waiting(self.box)[0]
        data = self.ledger()
        data["rows"][row["id"]]["at"] = self.ago(15)
        self.write_ledger(data)
        listing = io.StringIO()
        with contextlib.redirect_stdout(listing):
            self.assertEqual(goalie.main(["system", "jobs", "approvals", "--dir", str(self.ws)]), 0)
        self.assertIn(row["id"], listing.getvalue())
        held = self.ledger()["rows"][row["id"]]
        self.assertEqual(held["status"], "waiting")
        self.assertNotIn("decision", held)
        self.assertTrue((self.box / "dispatched" / f"{ident}.md").exists())
        self.assertFalse((self.box / "results" / f"{ident}.md").exists())
        self.assertIn(ident, aa.held_jobs(self.box))

    def test_migrate_fills_missing_id_and_ticket_without_extending(self):
        until = (datetime.now(timezone.utc) + timedelta(days=10)).isoformat(timespec="seconds")
        self.write_ledger({"version": 1, "rows": {}, "sessions": {},
                           "always": [{"kind": "push", "value": "github.com/example/app",
                                       "at": aa._now(), "expires_at": until}]})
        aa.migrate_always(self.box)
        grant = self.ledger()["always"][0]
        self.assertEqual(grant["expires_at"], until)
        self.assertTrue(grant["id"] and grant["ticket"])
        self.assertNotIn("cwd", grant)
        self.assertTrue(aa.choose(self.box, grant["id"], "revoke", grant["ticket"]))
        self.assertEqual(self.ledger()["always"], [])

    def test_expired_dirty_folder_blocks_the_next_job_until_release(self):
        self.repository()
        (self.app / "b.txt").write_text("x", encoding="utf-8")
        ident = self.dispatch()
        self.shell(PUSH, cwd=self.app)
        self.expire_waiting()
        self.sync()
        self.assertIn("status: failed", (self.box / "results" / f"{ident}.md").read_text(encoding="utf-8"))
        note = self.note()
        for text in ("## 解放可能（1 件）", "期限切れ時:", "現在:", "同じ作業先で待つ依頼:", "結果:",
                     "片付けを確認して作業先を解放する"):
            self.assertIn(text, note)
        self.assertNotIn(PUSH, note)
        later = runner.submit(self.box, "次", to=str(self.app))
        self.assertIsNone(runner.claim_next(self.box))
        self.tick("片付けを確認して")
        self.sync()
        self.assertEqual(aa.holding(self.box), [])
        self.assertEqual(runner.claim_next(self.box), later)

    def test_expired_other_folder_is_not_blocked(self):
        self.repository()
        (self.app / "b.txt").write_text("x", encoding="utf-8")
        other = self.root / "other"
        other.mkdir()
        self.add_target("other", other)
        self.dispatch()
        self.shell(PUSH, cwd=self.app)
        self.expire_waiting()
        self.sync()
        runner.submit(self.box, "同じ場所", to=str(self.app))
        foreign = runner.submit(self.box, "別の場所", to=str(other))
        self.assertEqual(runner.claim_next(self.box), foreign)

    def test_expired_clean_repository_does_not_hold(self):
        self.repository()
        ident = self.dispatch()
        self.shell(PUSH, cwd=self.app)
        self.expire_waiting()
        self.sync()
        self.assertTrue((self.box / "results" / f"{ident}.md").exists())
        self.assertEqual(aa.holding(self.box), [])
        later = runner.submit(self.box, "次", to=str(self.app))
        self.assertEqual(runner.claim_next(self.box), later)

    def test_reject_still_frees_a_dirty_folder(self):
        self.repository()
        (self.app / "b.txt").write_text("x", encoding="utf-8")
        ident = self.dispatch()
        self.shell(PUSH, cwd=self.app)
        self.sync()
        self.tick("却下して")
        self.sync()
        self.assertIn("承認されなかったため", (self.box / "results" / f"{ident}.md").read_text(encoding="utf-8"))
        self.assertEqual(aa.holding(self.box), [])
        later = runner.submit(self.box, "次", to=str(self.app))
        self.assertEqual(runner.claim_next(self.box), later)

    def test_release_rechecks_when_the_folder_changed(self):
        self.repository()
        (self.app / "b.txt").write_text("x", encoding="utf-8")
        self.dispatch()
        self.shell(PUSH, cwd=self.app)
        self.expire_waiting()
        self.sync()
        hold = aa.holding(self.box)[0]
        (self.app / "c.txt").write_text("y", encoding="utf-8")
        self.assertFalse(aa.choose(self.box, hold["id"], "release", hold["ticket"]))
        self.sync()
        self.assertEqual(len(aa.holding(self.box)), 1)
        self.assertIn("確認をやり直してください", self.note())
        later = runner.submit(self.box, "次", to=str(self.app))
        self.assertIsNone(runner.claim_next(self.box))
        self.tick("片付けを確認して")
        self.sync()
        self.assertEqual(aa.holding(self.box), [])
        self.assertEqual(runner.claim_next(self.box), later)

    def test_gitignore_skips_old_ignored_files_but_counts_request_artifacts(self):
        self.repository()
        (self.app / ".gitignore").write_text("*.log\n", encoding="utf-8")
        self.git("add", ".gitignore")
        self.git("commit", "-m", "ignore")
        old = self.app / "old.log"
        old.write_text("old", encoding="utf-8")
        past = datetime.now().timestamp() - 60
        os.utime(old, (past, past))
        first = self.dispatch("先")
        self.shell(PUSH, cwd=self.app)
        self.assertTrue(next(row for row in aa.waiting(self.box) if row["job_id"] == first).get("released"))
        self.assertTrue(runner.finish(self.box, first, "failed", "x", state="dispatched"))
        ident = self.dispatch("成果物")
        (self.app / "work.log").write_text("from-job", encoding="utf-8")
        self.shell(PUSH, cwd=self.app, sid="s2")
        held = next(row for row in aa.waiting(self.box) if row["job_id"] == ident)
        self.assertFalse(held.get("released"))
        runner.submit(self.box, "次", to=str(self.app))
        self.assertIsNone(runner.claim_next(self.box))

    def test_expired_keep_holds_folder_before_cleanup_finishes(self):
        self.repository()
        (self.app / "b.txt").write_text("x", encoding="utf-8")
        ident = self.dispatch()
        self.shell(PUSH, cwd=self.app)
        self.expire_waiting()
        aa.expire_waiting(self.box)
        row = next(item for item in self.ledger()["rows"].values() if item.get("job_id") == ident)
        self.assertEqual(row["status"], "decided")
        self.assertTrue(row.get("keep"))
        self.assertIn(runner.norm(self.app), aa.held_folders(self.box))
        self.assertTrue(runner._write_result(self.box, ident, "failed", "x", state="dispatched"))
        runner._finish_cleanup(self.box, ident)
        later = runner.submit(self.box, "次", to=str(self.app))
        self.assertIsNone(runner.claim_next(self.box))
        self.assertTrue((self.box / "pending" / f"{later}.md").exists())
        self.assertEqual(aa.holding(self.box), [])

    def test_unreadable_ledger_stops_claiming(self):
        self.repository()
        (self.app / "b.txt").write_text("x", encoding="utf-8")
        other = self.root / "other"
        other.mkdir()
        self.add_target("other", other)
        self.dispatch()
        self.shell(PUSH, cwd=self.app)
        self.expire_waiting()
        self.sync()
        (self.box / aa.LEDGER).write_text("{", encoding="utf-8")
        self.assertIsNone(aa.held_folders(self.box))
        self.assertIsNone(runner.busy_targets(self.box, str(self.ws)))
        same = runner.submit(self.box, "同じ場所", to=str(self.app))
        foreign = runner.submit(self.box, "別の場所", to=str(other))
        self.assertIsNone(runner.claim_next(self.box))
        self.assertTrue((self.box / "pending" / f"{same}.md").exists())
        self.assertTrue((self.box / "pending" / f"{foreign}.md").exists())

    def test_release_rechecks_same_count_content_and_swaps(self):
        self.repository()
        (self.app / "b.txt").write_text("x", encoding="utf-8")
        self.dispatch()
        self.shell(PUSH, cwd=self.app)
        self.expire_waiting()
        self.sync()
        hold = aa.holding(self.box)[0]
        shown = hold.get("shown") or {}
        self.assertTrue(shown.get("fingerprint"))
        self.assertNotIn(shown["fingerprint"], self.note())
        (self.app / "b.txt").write_text("changed", encoding="utf-8")
        self.assertFalse(aa.choose(self.box, hold["id"], "release", hold["ticket"]))
        self.sync()
        hold = aa.holding(self.box)[0]
        (self.app / "b.txt").unlink()
        (self.app / "c.txt").write_text("swap", encoding="utf-8")
        self.assertFalse(aa.choose(self.box, hold["id"], "release", hold["ticket"]))
        later = runner.submit(self.box, "次", to=str(self.app))
        self.assertIsNone(runner.claim_next(self.box))

    def test_refresh_holds_rotates_ticket_when_shown_changes(self):
        self.repository()
        (self.app / "b.txt").write_text("x", encoding="utf-8")
        self.dispatch()
        self.shell(PUSH, cwd=self.app)
        self.expire_waiting()
        self.sync()
        hold = aa.holding(self.box)[0]
        old = hold["ticket"]
        (self.app / "b.txt").write_text("later", encoding="utf-8")
        aa.refresh_holds(self.box)
        fresh = aa.holding(self.box)[0]
        self.assertNotEqual(fresh["ticket"], old)
        self.assertTrue(fresh.get("stale"))
        self.assertFalse(aa.choose(self.box, hold["id"], "release", old))
        self.assertTrue(aa.choose(self.box, fresh["id"], "release", fresh["ticket"]))

    def test_ignored_directory_artifacts_are_counted_per_file(self):
        self.repository()
        (self.app / ".gitignore").write_text("out/\n", encoding="utf-8")
        self.git("add", ".gitignore")
        self.git("commit", "-m", "ignore")
        out = self.app / "out"
        out.mkdir()
        stale = out / "old.bin"
        stale.write_text("old", encoding="utf-8")
        past = datetime.now().timestamp() - 60
        os.utime(stale, (past, past))
        os.utime(out, (past, past))
        first = self.dispatch("先")
        self.shell(PUSH, cwd=self.app)
        self.assertTrue(next(row for row in aa.waiting(self.box) if row["job_id"] == first).get("released"))
        self.assertTrue(runner.finish(self.box, first, "failed", "x", state="dispatched"))
        ident = self.dispatch("成果物")
        stale.write_text("from-job", encoding="utf-8")
        os.utime(out, (past, past))
        self.shell(PUSH, cwd=self.app, sid="s2")
        held = next(row for row in aa.waiting(self.box) if row["job_id"] == ident)
        self.assertFalse(held.get("released"))
        runner.submit(self.box, "次", to=str(self.app))
        self.assertIsNone(runner.claim_next(self.box))

    def test_ignored_inspection_failure_is_unknown(self):
        self.repository()
        ident = self.dispatch()
        real = aa._git

        def fake(cwd, *args, **kwargs):
            if "--ignored" in args:
                return None
            return real(cwd, *args, **kwargs)

        with patch.object(aa, "_git", fake):
            self.shell(PUSH, cwd=self.app)
            state = aa.inspect_folder(self.app, aa._job_since(self.box, ident))
        self.assertTrue(state["unknown"])
        held = next(row for row in aa.waiting(self.box) if row["job_id"] == ident)
        self.assertFalse(held.get("released"))

    def quoting_git(self):
        return patch.dict(os.environ, {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.quotepath",
                                       "GIT_CONFIG_VALUE_0": "true"})

    def test_inspect_folder_reads_quoted_japanese_paths(self):
        self.repository()
        (self.app / "日本語.txt").write_text("one", encoding="utf-8")
        (self.app / "a b.txt").write_text("space", encoding="utf-8")
        with self.quoting_git():
            first = aa.inspect_folder(self.app)
            self.assertFalse(first["unknown"])
            self.assertEqual(first["changes"], 2)
            (self.app / "日本語.txt").write_text("two", encoding="utf-8")
            second = aa.inspect_folder(self.app)
        self.assertFalse(second["unknown"])
        self.assertNotEqual(first["fingerprint"], second["fingerprint"])

    def test_hold_display_uses_shown_saved_with_ticket(self):
        self.repository()
        (self.app / "b.txt").write_text("x", encoding="utf-8")
        self.dispatch()
        self.shell(PUSH, cwd=self.app)
        self.expire_waiting()
        self.sync()
        hold = aa.holding(self.box)[0]
        shown = hold["shown"]["changes"]
        ticket = hold["ticket"]
        (self.app / "c.txt").write_text("later", encoding="utf-8")
        text = "\n".join(aa.render(self.box))
        live = aa.inspect_folder(self.app, hold.get("since"))
        self.assertEqual(live["changes"], shown + 1)
        self.assertIn(f"変更 {shown} 件", text)
        self.assertNotIn(f"- 現在: ブランチ main ／ HEAD {hold['shown']['head'][:12]} ／ 変更 {shown + 1} 件", text)
        self.assertEqual(aa.holding(self.box)[0]["ticket"], ticket)
        real, seen = aa.inspect_folder, {"n": 0}

        def fake(folder, since=None):
            seen["n"] += 1
            state = dict(real(folder, since))
            if seen["n"] > 1:
                state["changes"] = (state.get("changes") or 0) + 9
            return state

        listing = io.StringIO()
        with patch.object(aa, "inspect_folder", fake), contextlib.redirect_stdout(listing):
            self.assertEqual(goalie.main(["system", "jobs", "approvals", "--dir", str(self.ws)]), 0)
        self.assertIn(f"変更 {shown + 1} 件", listing.getvalue())
        self.assertNotIn(f"変更 {shown + 10} 件", listing.getvalue())

    def test_unborn_repository_counts_changes_and_clean_does_not_hold(self):
        self.git("init", "-b", "main")
        empty = aa.inspect_folder(self.app)
        self.assertFalse(empty["unknown"])
        self.assertEqual(empty["changes"], 0)
        self.assertTrue(empty["fingerprint"])
        ident = self.dispatch("初回前")
        self.shell(PUSH, cwd=self.app)
        self.assertTrue(next(row for row in aa.waiting(self.box) if row["job_id"] == ident).get("released"))
        self.expire_waiting()
        self.sync()
        self.assertTrue((self.box / "results" / f"{ident}.md").exists())
        self.assertEqual(aa.holding(self.box), [])
        later = runner.submit(self.box, "次", to=str(self.app))
        self.assertEqual(runner.claim_next(self.box), later)
        self.assertTrue(runner.finish(self.box, later, "failed", "x"))
        (self.app / "b.txt").write_text("x", encoding="utf-8")
        dirty = aa.inspect_folder(self.app)
        self.assertFalse(dirty["unknown"])
        self.assertEqual(dirty["changes"], 1)
        (self.app / "b.txt").write_text("y", encoding="utf-8")
        changed = aa.inspect_folder(self.app)
        self.assertNotEqual(dirty["fingerprint"], changed["fingerprint"])
        ident = self.dispatch("未追跡")
        self.shell(PUSH, cwd=self.app, sid="s2")
        self.assertFalse(next(row for row in aa.waiting(self.box) if row["job_id"] == ident).get("released"))
        self.expire_waiting()
        self.sync()
        self.assertEqual(len(aa.holding(self.box)), 1)
        self.assertIsNone(runner.claim_next(self.box))

    def use_folder(self, folder):
        data = json.loads((self.box / runner.TARGETS).read_text(encoding="utf-8"))
        data["targets"]["app"]["dir"] = str(folder)
        (self.box / runner.TARGETS).write_text(json.dumps(data), encoding="utf-8")

    def nested_repository(self):
        self.repository()
        pkg = self.app / "pkg"
        pkg.mkdir()
        (pkg / "n.txt").write_text("1", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-m", "pkg")
        self.use_folder(pkg)
        return pkg

    def test_expired_dirty_subfolder_stays_held_and_old_release_fails(self):
        pkg = self.nested_repository()
        (pkg / "b.txt").write_text("x", encoding="utf-8")
        ident = self.dispatch(to=pkg)
        self.shell(PUSH, cwd=pkg)
        self.assertFalse(next(row for row in aa.waiting(self.box) if row["job_id"] == ident).get("released"))
        self.expire_waiting()
        self.sync()
        self.assertEqual(len(aa.holding(self.box)), 1)
        self.assertIn("## 解放可能（1 件）", self.note())
        hold = aa.holding(self.box)[0]
        first = aa.inspect_folder(pkg, hold.get("since"))
        self.assertFalse(first["unknown"])
        self.assertGreaterEqual(first["changes"], 1)
        (pkg / "b.txt").write_text("changed", encoding="utf-8")
        second = aa.inspect_folder(pkg, hold.get("since"))
        self.assertNotEqual(first["fingerprint"], second["fingerprint"])
        self.assertFalse(aa.choose(self.box, hold["id"], "release", hold["ticket"]))
        later = runner.submit(self.box, "次", to=str(pkg))
        self.assertIsNone(runner.claim_next(self.box))
        self.assertTrue((self.box / "pending" / f"{later}.md").exists())

    def test_subfolder_ignores_changes_outside_the_work_folder(self):
        pkg = self.nested_repository()
        (self.app / "a.txt").write_text("outside", encoding="utf-8")
        (self.app / "other.txt").write_text("sibling", encoding="utf-8")
        state = aa.inspect_folder(pkg)
        self.assertFalse(state["unknown"])
        self.assertEqual(state["changes"], 0)
        ident = self.dispatch(to=pkg)
        self.shell(PUSH, cwd=pkg)
        self.assertTrue(next(row for row in aa.waiting(self.box) if row["job_id"] == ident).get("released"))
        self.expire_waiting()
        self.sync()
        self.assertEqual(aa.holding(self.box), [])
        later = runner.submit(self.box, "次", to=str(pkg))
        self.assertEqual(runner.claim_next(self.box), later)

    def test_inspect_folder_reads_subdirectory_japanese_paths(self):
        pkg = self.nested_repository()
        (pkg / "日本語.txt").write_text("one", encoding="utf-8")
        with self.quoting_git():
            first = aa.inspect_folder(pkg)
            self.assertFalse(first["unknown"])
            self.assertEqual(first["changes"], 1)
            (pkg / "日本語.txt").write_text("two", encoding="utf-8")
            second = aa.inspect_folder(pkg)
        self.assertFalse(second["unknown"])
        self.assertNotEqual(first["fingerprint"], second["fingerprint"])

    def test_escaping_symlink_is_unknown_and_held(self):
        pkg = self.nested_repository()
        vendor = pkg / "vendor"
        vendor.mkdir()
        (vendor / "lib.py").write_text("in", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-m", "vendor")
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "lib.py").write_text("OUT", encoding="utf-8")
        try:
            (vendor / "lib.py").unlink()
            vendor.rmdir()
            vendor.symlink_to(outside)
        except OSError:
            self.skipTest("symlink")
        state = aa.inspect_folder(pkg)
        self.assertTrue(state["unknown"])
        ident = self.dispatch(to=pkg)
        self.shell(PUSH, cwd=pkg)
        self.assertFalse(next(row for row in aa.waiting(self.box) if row["job_id"] == ident).get("released"))
        self.expire_waiting()
        self.sync()
        self.assertEqual(len(aa.holding(self.box)), 1)
        note = self.note()
        self.assertIn("## 変更の有無不明（1 件）", note)
        self.assertNotIn("## 解放可能", note)
        self.assertIn("変更の有無不明", note)
        listing = io.StringIO()
        with contextlib.redirect_stdout(listing):
            self.assertEqual(goalie.main(["system", "jobs", "approvals", "--dir", str(self.ws)]), 0)
        self.assertIn("変更の有無が分からない作業先:", listing.getvalue())
        self.assertNotIn("解放可能な作業先:", listing.getvalue())
        later = runner.submit(self.box, "次", to=str(pkg))
        self.assertIsNone(runner.claim_next(self.box))

    def test_escaping_file_symlink_is_unknown(self):
        pkg = self.nested_repository()
        outside = self.root / "secret.txt"
        outside.write_text("OUT", encoding="utf-8")
        link = pkg / "leak.txt"
        try:
            link.symlink_to(outside)
        except OSError:
            self.skipTest("symlink")
        kind, path = aa._work_path(pkg.resolve(), self.app.resolve(), "pkg/leak.txt")
        self.assertEqual(kind, "unknown")
        self.assertIsNone(path)
        state = aa.inspect_folder(pkg)
        self.assertTrue(state["unknown"])
        ident = self.dispatch(to=pkg)
        self.shell(PUSH, cwd=pkg)
        self.assertFalse(next(row for row in aa.waiting(self.box) if row["job_id"] == ident).get("released"))
        self.expire_waiting()
        self.sync()
        self.assertEqual(len(aa.holding(self.box)), 1)
        later = runner.submit(self.box, "次", to=str(pkg))
        self.assertIsNone(runner.claim_next(self.box))

    def test_inside_file_symlink_stays_readable(self):
        pkg = self.nested_repository()
        target = pkg / "n.txt"
        link = pkg / "alias.txt"
        try:
            link.symlink_to(target)
        except OSError:
            self.skipTest("symlink")
        kind, path = aa._work_path(pkg.resolve(), self.app.resolve(), "pkg/alias.txt")
        self.assertEqual(kind, "ok")
        self.assertEqual(path, link)
        state = aa.inspect_folder(pkg)
        self.assertFalse(state["unknown"])
        self.assertGreaterEqual(state["changes"], 1)

    @unittest.skipIf(os.name == "nt", "POSIX")
    def test_posix_backslash_directory_name_detects_changes(self):
        self.repository()
        folder = self.app / "a\\b"
        folder.mkdir()
        (folder / "n.txt").write_text("1", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-m", "backslash")
        self.use_folder(folder)
        (folder / "b.txt").write_text("x", encoding="utf-8")
        self.assertEqual(aa._git_rel_parts("a\\b/b.txt"), ["a\\b", "b.txt"])
        state = aa.inspect_folder(folder)
        self.assertFalse(state["unknown"])
        self.assertGreaterEqual(state["changes"], 1)
        ident = self.dispatch(to=folder)
        self.shell(PUSH, cwd=folder)
        self.assertFalse(next(row for row in aa.waiting(self.box) if row["job_id"] == ident).get("released"))
        runner.submit(self.box, "次", to=str(folder))
        self.assertIsNone(runner.claim_next(self.box))

    @unittest.skipIf(os.name == "nt", "POSIX")
    def test_posix_colon_filename_detects_changes(self):
        self.repository()
        (self.app / "a:report.txt").write_text("1", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-m", "colon")
        (self.app / "a:report.txt").write_text("2", encoding="utf-8")
        self.assertEqual(aa._git_rel_parts("a:report.txt"), ["a:report.txt"])
        state = aa.inspect_folder(self.app)
        self.assertFalse(state["unknown"])
        self.assertGreaterEqual(state["changes"], 1)
        ident = self.dispatch()
        self.shell(PUSH, cwd=self.app)
        self.assertFalse(next(row for row in aa.waiting(self.box) if row["job_id"] == ident).get("released"))
        runner.submit(self.box, "次", to=str(self.app))
        self.assertIsNone(runner.claim_next(self.box))

    def test_unknown_hold_does_not_offer_or_accept_release(self):
        ident = self.dispatch()
        self.shell(PUSH, cwd=self.app)
        self.expire_waiting()
        self.sync()
        hold = aa.holding(self.box)[0]
        self.assertTrue((hold.get("shown") or {}).get("unknown"))
        note = self.note()
        self.assertIn("## 変更の有無不明（1 件）", note)
        self.assertNotIn("片付けを確認して作業先を解放する", note)
        self.assertNotIn(":release", note)
        listing = io.StringIO()
        with contextlib.redirect_stdout(listing):
            self.assertEqual(goalie.main(["system", "jobs", "approvals", "--dir", str(self.ws)]), 0)
        text = listing.getvalue()
        self.assertIn("変更の有無が分からない作業先:", text)
        self.assertNotIn("--decision release", text)
        self.assertFalse(aa.choose(self.box, hold["id"], "release", hold["ticket"]))
        failed = io.StringIO()
        with contextlib.redirect_stderr(failed):
            self.assertNotEqual(goalie.main(["system", "jobs", "approvals", "--dir", str(self.ws),
                                             "--id", hold["id"], "--decision", "release"]), 0)
        self.assertEqual(len(aa.holding(self.box)), 1)
        self.assertTrue((self.box / "results" / f"{ident}.md").exists())
        later = runner.submit(self.box, "次", to=str(self.app))
        self.assertIsNone(runner.claim_next(self.box))
        self.assertTrue((self.box / "pending" / f"{later}.md").exists())

    def test_absolute_and_parent_git_paths_are_unknown(self):
        self.repository()
        self.assertEqual(aa._work_path(self.app.resolve(), self.app.resolve(), "../secret")[0], "unknown")
        self.assertEqual(aa._work_path(self.app.resolve(), self.app.resolve(), "/etc/passwd")[0], "unknown")
        real = aa._git

        def fake(cwd, *args, **kwargs):
            if args[:2] == ("status", "--porcelain") and "--ignored" not in args:
                return "?? ../outside.txt\0"
            return real(cwd, *args, **kwargs)

        with patch.object(aa, "_git", fake):
            state = aa.inspect_folder(self.app)
        self.assertTrue(state["unknown"])


if __name__ == "__main__":
    unittest.main()
