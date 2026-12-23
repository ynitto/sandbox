"""返信文案のハッシュ照合を一時ワークスペースで確かめる。"""

import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from test_patterns import goalie, pattern


class ApprovalHashTest(unittest.TestCase):
    body = "ありがとうございます。\n承知しました。"
    changed_body = "確認してからご連絡します。"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Path(tmp.name)
        self.ts = 1760000000
        goalie.init_workspace(self.ws, "作業場", self.ts)
        self.policy_path = self.ws / "policy.json"
        ident = goalie.register_work(self.ws, "返信予約", self.ts, intake="skipped")
        self.folder = goalie.work_dir(self.ws, ident)

    def act(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(goalie._act_work(self.folder, self.ts), 0)
        return goalie.load_state(self.folder)

    def propose(self, send_permission="auto"):
        state = goalie.load_state(self.folder)
        state["pattern"] = pattern(
            status="registered", form="free", target={"channel": "gitlab", "counterpart": "先方"},
            send_permission=send_permission,
        )
        goalie.save_state(self.folder, state)
        goalie.write_json(self.folder / "outbox" / "01.json",
                          {"kind": "reply", "branch": "accept", "body": self.body})
        return self.act()

    def hold_reply(self):
        hour = goalie.dt.datetime.fromtimestamp(self.ts).hour
        goalie.write_json(self.policy_path, {"quiet_hours": f"{hour:02d}:00-{(hour + 1) % 24:02d}:00"})
        state = self.propose()
        self.assertEqual(state["reply_send"]["status"], "sending")
        self.assertEqual(state["held"], [self.body])
        self.ts += 3600
        return state

    def comment_text(self):
        return (goalie.meta_path(self.folder) / "hub-comment.txt").read_text(encoding="utf-8")

    def assert_mismatch_draft(self, state):
        self.assertNotIn("reply_send", state)
        self.assertEqual(state["reply_draft"]["body"], self.changed_body)
        question = state["questions"][-1]
        self.assertEqual((question["tag"], question["reply_result"], question["reply_branch"]),
                         ("reply-send", "draft", "accept"))
        self.assertIn("返信の下書き:\n" + self.changed_body, self.comment_text())
        self.assertNotIn(self.body, self.comment_text())
        rows = [row for row in goalie.json_lines(self.folder / "journal.jsonl") if row["kind"] == "reply"]
        self.assertEqual([row["result"] for row in rows], ["sending", "draft"])
        self.assertTrue(rows[-1]["hash_mismatch"])
        self.assertNotIn("policy_blocked", rows[-1])

    def test_auto_reply_records_hash_and_sends(self):
        reply = self.propose()["reply_send"]
        self.assertEqual((reply["via"], reply["status"]), ("auto", "sent"))
        self.assertEqual(reply["body_hash"], goalie.reply_body_hash(self.body))
        self.assertIn(self.body, self.comment_text())

    def test_changed_held_reply_requires_confirmation_and_is_reported(self):
        state = self.hold_reply()
        state["reply_send"]["body"] = self.changed_body
        goalie.save_state(self.folder, state)
        self.assert_mismatch_draft(self.act())

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(goalie.main(["policy", "report", "--dir", str(self.folder)]), 0)
        self.assertIn("文案ハッシュ不一致のため確認に回した返信: 1 件\n  branch: accept", out.getvalue())

    def test_changed_held_reply_with_removed_channel_records_hash_mismatch(self):
        state = self.hold_reply()
        state["reply_send"]["body"] = self.changed_body
        goalie.save_state(self.folder, state)
        policy = goalie.read_json(self.policy_path, {})
        policy["approvals"] = {"reply_auto_send_channels": []}
        goalie.write_json(self.policy_path, policy)
        self.assert_mismatch_draft(self.act())

    def test_comment_only_tampering_requires_confirmation(self):
        # 本文はそのままで、送る文字列だけが差し替わっていても送らない。
        state = self.hold_reply()
        state["reply_send"]["comment"] = self.changed_body
        state["held"] = [self.changed_body]
        goalie.save_state(self.folder, state)
        state = self.act()
        self.assertNotIn("reply_send", state)
        self.assertEqual(state["reply_draft"]["body"], self.body)
        question = state["questions"][-1]
        self.assertEqual((question["tag"], question["reply_result"]), ("reply-send", "draft"))
        self.assertNotIn(self.changed_body, self.comment_text())
        rows = [row for row in goalie.json_lines(self.folder / "journal.jsonl") if row["kind"] == "reply"]
        self.assertTrue(rows[-1]["hash_mismatch"])

    def test_held_reply_checks_both_copies_before_delivery(self):
        for field in ("comment", "queue"):
            with self.subTest(field=field):
                state = self.hold_reply()
                if field == "comment":
                    state["reply_send"]["comment"] = self.changed_body
                else:
                    state["held"][0] = self.changed_body
                state["held"].append("別のお知らせ")
                goalie.save_state(self.folder, state)
                state = self.act()
                self.assertNotIn("reply_send", state)
                self.assertEqual(state["reply_draft"]["body"], self.body)
                self.assertNotIn(self.changed_body, self.comment_text())
                self.assertIn("別のお知らせ", self.comment_text())
                goalie.write_json(self.policy_path, {})
                self.ts += 3600

    def test_invalid_hash_is_not_treated_as_legacy(self):
        state = self.hold_reply()
        state["reply_send"].update(body=self.changed_body, body_hash=None)
        goalie.save_state(self.folder, state)
        self.assert_mismatch_draft(self.act())

    def test_non_string_held_body_stops_without_creating_a_draft(self):
        state = self.hold_reply()
        state["reply_send"]["body"] = 123
        goalie.save_state(self.folder, state)
        state = self.act()
        self.assertNotIn("reply_send", state)
        self.assertFalse(state.get("reply_draft"))
        self.assertNotIn(self.body, self.comment_text())

    def test_held_reply_with_only_formatting_changes_sends(self):
        state = self.hold_reply()
        state["reply_send"]["body"] = "ありがとうございます。  \r\n承知しました。\t"
        goalie.save_state(self.folder, state)
        self.assertEqual(self.act()["reply_send"]["status"], "sent")
        self.assertIn(self.body, self.comment_text())

    def test_legacy_held_reply_without_hash_sends(self):
        state = self.hold_reply()
        del state["reply_send"]["body_hash"]
        del state["reply_send"]["held_index"]
        state["reply_send"]["body"] = self.changed_body
        goalie.save_state(self.folder, state)
        reply = self.act()["reply_send"]
        self.assertEqual(reply["status"], "sent")
        self.assertNotIn("body_hash", reply)
        self.assertIn(self.body, self.comment_text())

    def test_confirmed_reply_sends_without_hash(self):
        state = self.propose(send_permission="confirm")
        question = state["questions"][-1]
        self.assertEqual(question["tag"], "reply-send")
        self.assertEqual(goalie.take_reply(self.folder, state, goalie.load_policy(self.folder), "利用者",
                                          f"{question['id']} 送る", {}, self.ts), "answer")
        self.assertNotIn("body_hash", state["reply_send"])
        goalie.save_state(self.folder, state)
        reply = self.act()["reply_send"]
        self.assertEqual((reply["via"], reply["status"]), ("confirmed", "sent"))
        self.assertNotIn("body_hash", reply)
        self.assertIn(self.body, self.comment_text())

    def test_normalized_body_and_hash(self):
        for body in (self.body, "\r\nありがとうございます。 \t\r\n承知しました。  \r\n\r\n",
                     "\nありがとうございます。\t\n承知しました。 \n", self.body.replace("\n", "\r")):
            with self.subTest(body=body):
                self.assertEqual(goalie.normalize_reply_body(body), self.body)
                self.assertEqual(goalie.reply_body_hash(body), goalie.reply_body_hash(self.body))
        self.assertNotEqual(goalie.reply_body_hash(self.body), goalie.reply_body_hash(self.changed_body))
        # Unicode の合成済み文字と分解形は同じ文案として扱う。
        self.assertEqual(goalie.reply_body_hash("ありがとうございます"),
                         goalie.reply_body_hash("ありか\u3099とうこ\u3099さ\u3099います"))
