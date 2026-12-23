"""返信経路の承認ポリシーを一時ワークスペースで確かめる。"""

import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from test_patterns import goalie, pattern


class ApprovalsPolicyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Path(tmp.name)
        self.ts = 1760000000
        goalie.init_workspace(self.ws, "作業場", self.ts)
        self.policy_path = self.ws / "policy.json"

    def work(self, channel, send_permission="confirm", **options):
        ident = goalie.register_work(self.ws, "返信予約", self.ts, intake="skipped")
        folder = goalie.work_dir(self.ws, ident)
        state = goalie.load_state(folder)
        state["pattern"] = pattern(
            status="registered", form="free", target={"channel": channel, "counterpart": "先方"},
            send_permission=send_permission, **options,
        )
        goalie.save_state(folder, state)
        return folder

    def act(self, folder):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(goalie._act_work(folder, self.ts), 0)
        return goalie.load_state(folder)

    def propose(self, folder, branch="accept", body="ありがとうございます。"):
        goalie.write_json(folder / "outbox" / "01.json",
                          {"kind": "reply", "branch": branch, "body": body})
        return self.act(folder)

    def question(self, state):
        self.assertNotIn("reply_send", state)
        question = state["questions"][-1]
        self.assertEqual(question["tag"], "reply-send")
        return question

    def answer(self, folder, question, answer):
        state = goalie.load_state(folder)
        self.assertEqual(goalie.take_reply(folder, state, goalie.load_policy(folder), "利用者",
                                          f"{question['id']} {answer}", {}, self.ts), "answer")
        goalie.save_state(folder, state)

    def allow(self, *channels):
        goalie.write_json(self.policy_path, {"approvals": {"reply_auto_send_channels": list(channels)}})

    def record_sent(self, folder, count):
        for _ in range(count):
            goalie.append_journal(folder, {"kind": "reply", "result": "sent"}, self.ts)

    def test_generated_and_legacy_policy_defaults(self):
        default = {"reply_auto_send_channels": ["gitlab"]}
        self.assertEqual(goalie.read_json(self.policy_path, {})["approvals"], default)
        goalie.write_json(self.policy_path, {"actions": {"hub.comment": "deny"}})
        gitlab = self.work("gitlab", delegation="auto")
        teams = self.work("teams", delegation="auto")
        policy = goalie.load_policy(gitlab)
        self.assertEqual(policy["approvals"], default)
        self.assertEqual(policy["actions"], {"hub.comment": "deny"})
        self.assertEqual(self.propose(gitlab)["reply_send"]["via"], "auto")
        self.question(self.propose(teams))

    def test_allowlist_is_read_from_workspace_and_replaces_default(self):
        self.allow("teams")
        teams = self.work("teams", delegation="auto")
        gitlab = self.work("gitlab", delegation="auto")
        self.assertEqual(self.propose(teams)["reply_send"]["status"], "sent")
        self.question(self.propose(gitlab))
        self.question(self.propose(self.work("teams")))

    def test_explicit_auto_requires_human_confirmation_outside_policy(self):
        self.allow()
        folder = self.work("gitlab", send_permission="auto")
        policy = goalie.load_policy(folder)
        policy["delegation"] = {"ask_auto_follow_hours": 1}
        goalie.write_json(self.policy_path, policy)
        question = self.question(self.propose(folder))
        self.ts += 7200
        self.assertNotIn("answer", self.question(self.act(folder)))
        self.answer(folder, question, "送る")
        self.assertEqual(self.act(folder)["reply_send"]["via"], "confirmed")

    def test_adding_a_channel_allows_the_next_reply_and_updates_prompt(self):
        folder = self.work("teams", delegation="auto")
        self.question(self.propose(folder))
        state = goalie.load_state(folder)
        events = [{"text": "了解しました"}]
        before = goalie.build_work_prompt(folder, state, goalie.load_policy(folder), events, [], self.ts)
        self.assertIn("このパターンは送信前に人の確認が入ります", before)
        self.assertNotIn("このパターンは範囲内の返信を自動送信します", before)
        self.allow("gitlab", "teams")
        after = goalie.build_work_prompt(folder, state, goalie.load_policy(folder), events, [], self.ts)
        self.assertIn("このパターンは範囲内の返信を自動送信します", after)
        self.assertEqual(self.propose(folder)["reply_send"]["via"], "auto")

    def test_report_keeps_policy_blocks_after_policy_changes(self):
        folder = self.work("teams", delegation="auto")
        self.propose(folder, branch=None)
        self.propose(folder, branch="accept")
        self.propose(folder, branch="reject")
        self.allow("teams")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(goalie.main(["policy", "report", "--dir", str(folder)]), 0)
        self.assertIn("承認ポリシー外のため確認に回した返信: 2 件", out.getvalue())
        self.assertIn("branch: accept / 経路: teams", out.getvalue())
        self.assertIn("branch: reject / 経路: teams", out.getvalue())

    def test_removing_channel_requires_confirmation_for_held_auto_reply(self):
        folder = self.work("gitlab", delegation="auto")
        hour = goalie.dt.datetime.fromtimestamp(self.ts).hour
        goalie.write_json(self.policy_path, {"quiet_hours": f"{hour:02d}:00-{(hour + 1) % 24:02d}:00"})
        state = self.propose(folder)
        self.assertEqual(state["reply_send"]["status"], "sending")
        self.assertEqual(state["held"], ["ありがとうございます。"])

        self.allow()
        self.ts += 3600
        self.question(self.act(folder))
        rows = [row for row in goalie.json_lines(folder / "journal.jsonl") if row["kind"] == "reply"]
        self.assertEqual([row["result"] for row in rows], ["sending", "draft"])
        self.assertTrue(rows[-1]["policy_blocked"])

    def test_malformed_approvals_and_missing_channel_fail_closed(self):
        for policy in ([], None, "gitlab", {"approvals": "gitlab"}, {"approvals": {}},
                       {"approvals": {"reply_auto_send_channels": "gitlab"}},
                       {"approvals": {"reply_auto_send_channels": {"gitlab": True}}},
                       {"approvals": {"reply_auto_send_channels": ["gitlab", False]}},
                       {"approvals": {"reply_auto_send_channels": ["gitlab", " "]}}):
            with self.subTest(policy=policy):
                goalie.write_json(self.policy_path, policy)
                self.question(self.propose(self.work("gitlab", delegation="auto")))
        folder = self.work("gitlab", delegation="auto")
        state = goalie.load_state(folder)
        state["pattern"]["target"] = {"counterpart": "先方"}
        goalie.save_state(folder, state)
        self.question(self.propose(folder))
        state = goalie.load_state(folder)
        state["pattern"]["target"] = {"channel": "  ", "counterpart": "先方"}
        goalie.save_state(folder, state)
        self.question(self.propose(folder))

    def test_channel_name_is_normalized(self):
        # 表記ゆれ（GitLab / 前後の空白）は吸収し、許可した経路として扱う。
        self.allow(" GitLab ")
        folder = self.work("gitlab", delegation="auto")
        self.assertEqual(self.propose(folder)["reply_send"]["via"], "auto")
        self.allow("gitlab")
        folder = self.work(" GitLab ", delegation="auto")
        reply = self.propose(folder)["reply_send"]
        self.assertEqual(reply["via"], "auto")
        self.assertEqual(reply["comment"], "ありがとうございます。")

    def test_report_shows_policy_blocked_stage(self):
        folder = self.work("teams", delegation="auto")
        self.question(self.propose(folder))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(goalie.main(["policy", "report", "--dir", str(folder)]), 0)
        self.assertIn("確認あり（経路が承認ポリシー外、パターンは自動送信（卒業））", out.getvalue())

    def test_unlisted_channel_does_not_change_judgment_gates(self):
        folder = self.work("teams")
        for i in range(3):
            q = self.question(self.propose(folder, body=f"下書き {i}"))
            self.answer(folder, q, "送らない")
        self.record_sent(folder, 12)
        self.assertEqual(self.act(folder)["pattern"].get("delegation", "confirm"), "confirm")

        state = goalie.load_state(folder)
        state["pattern"]["arrange"]["forbidden"].append("下書き")
        goalie.save_state(folder, state)
        self.assertEqual(self.act(folder)["pattern"]["delegation"], "auto")
        self.question(self.propose(folder))

        self.ts += 1
        for i in range(3):
            self.record_sent(folder, 2)
            q = self.question(self.propose(folder, branch=None, body=f"想定外 {i}"))
            self.answer(folder, q, "送る")
            if i < 2:
                self.assertEqual(self.act(folder)["pattern"]["delegation"], "auto")
        self.assertEqual(self.act(folder)["pattern"]["delegation"], "confirm")
        graduated, demoted = [row for row in goalie.json_lines(folder / "journal.jsonl")
                              if row["kind"] == "pattern"]
        self.assertEqual((graduated["result"], graduated["judgment_rate"]), ("graduated", 1.0))
        self.assertEqual((demoted["result"], demoted["judgment_rate"]), ("demoted", 0.0))
