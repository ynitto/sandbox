"""仕事への issue コメントと直接返信を CLI 経由で確かめる。"""

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import goalie


class IssueRoutingTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Path(tmp.name) / "workspace"
        goalie.init_workspace(self.ws, "作業場", 1)
        self.issue = {"project": "g/p", "iid": 3}
        self.work = goalie.register_work(self.ws, "依頼", 2, issue=self.issue)
        self.folder = goalie.work_dir(self.ws, self.work)
        self.other = goalie.register_work(self.ws, "別の依頼", 2, issue={"project": "g/p", "iid": 4})

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = goalie.main(list(args))
        self.assertEqual(code, 0, err.getvalue())
        return out.getvalue().strip()

    def change(self, body, *, comment_id=23, issue=None, top_level=False):
        record = {"id": comment_id, "body": body, "author": {"username": "alice"}}
        change = {"kind": "appeared", "record": record}
        target = change if top_level else record
        target["issue"] = self.issue if issue is None else issue
        location = "--dir" if top_level else "--workspace"
        return self.cli("posts", "event", location, str(self.ws), "--change", json.dumps(change))

    def direct(self, body):
        return self.cli("posts", "event", "--dir", str(self.ws), "--work", self.work,
                        "--source", "chat", "--text", body)

    def state(self):
        return goalie.load_state(self.folder)

    def change_state(self, **changes):
        state = self.state()
        state.update(changes)
        goalie.save_state(self.folder, state)

    def entry(self):
        return goalie.load_index(self.ws)["works"][self.work]

    def inbox(self, folder=None):
        return [goalie.read_json(path, None) for path in
                goalie.sorted_files((folder or self.folder) / "inbox", ".json")]

    def journal(self, folder=None):
        return list(goalie.json_lines((folder or self.folder) / "journal.jsonl"))

    def test_record_issue_routes_only_to_linked_work_and_deduplicates(self):
        self.assertEqual(self.change("出来事"), "受けました: event")
        self.assertEqual(self.change("重複"), "")
        self.assertEqual(self.state()["seen_comment_ids"], [23])
        event, = self.inbox()
        self.assertEqual({k: v for k, v in event.items() if k != "at"},
                         {"from": "gitlab", "author": "alice", "text": "出来事", "id": 23, "issue": self.issue})
        self.assertEqual(self.inbox(goalie.work_dir(self.ws, self.other)), [])

    def test_top_level_issue_routes_without_hub_address(self):
        self.assertEqual(self.change("出来事", top_level=True), "受けました: event")
        self.assertEqual(self.inbox()[0]["text"], "出来事")

    def test_unknown_issue_registers_work(self):
        self.assertEqual(self.change("新しい依頼", issue={"project": "g/p", "iid": 99}), "受けました: event")
        self.assertEqual(self.state()["seen_comment_ids"], [])
        self.assertEqual(self.inbox(), [])
        self.assertEqual(self.inbox(goalie.work_dir(self.ws, self.other)), [])
        new_work = goalie.work_dir(self.ws, "w3")
        self.assertEqual(goalie.load_state(new_work)["source"], "issue")
        self.assertEqual(self.inbox(new_work)[0]["text"], "新しい依頼")

    def test_hub_comment_without_issue_is_ignored_in_workspace(self):
        change = {"kind": "appeared", "record": {"body": "【作業場】共有ハブのコメント"}}
        for location in ("--dir", "--workspace"):
            with self.subTest(location=location):
                self.assertEqual(self.cli("posts", "event", location, str(self.ws), "--change", json.dumps(change)), "")
        self.assertEqual(self.inbox(), [])

    def test_seen_comment_ids_are_bounded(self):
        self.change_state(seen_comment_ids=list(range(200)))
        self.change("出来事", comment_id=200)
        self.assertEqual(self.state()["seen_comment_ids"], list(range(1, 201)))

    def sent(self, body, ts=None):
        """仕事が issue に出したコメントの本文。"""
        state = self.state()
        state["held"].append(body)
        goalie.save_state(self.folder, state)
        goalie._act_work(self.folder, goalie.now_ts() if ts is None else ts)
        return (self.folder / "hub-comment.txt").read_text(encoding="utf-8")

    def test_own_comment_does_not_wake_the_work(self):
        text = self.sent("下書きを置きました。\n\n確認をお願いします")
        # 取得元が改行や末尾の空白を変えても見分ける
        self.assertEqual(self.change(text.replace("\n", "\r\n").strip(), comment_id=30), "")
        self.assertEqual(self.change(text, comment_id=30), "")       # 同じ通知の再送
        self.assertEqual(self.inbox(), [])
        self.assertEqual([r["result"] for r in self.journal() if r["kind"] == "event"], ["own-comment"])
        # 人が同じ文を後から書いたら、ふつうの出来事として受ける
        self.assertEqual(self.change(text, comment_id=31), "受けました: event")

    def test_invalid_and_future_sent_comments(self):
        ts = goalie.now_ts()
        state = {"sent_comments": [None, {}, {"ts": "bad"}]}
        goalie.remember_sent_comment(state, "報告", ts + 1)
        self.assertFalse(goalie.take_own_comment(state, "報告", ts))
        self.assertTrue(goalie.take_own_comment(state, "報告", ts + 1))
        state["sent_comments"] = 42
        goalie.remember_sent_comment(state, "報告", ts)
        self.assertTrue(goalie.take_own_comment(state, "報告", ts))

    def test_own_comment_after_done_is_not_unhandled(self):
        text = self.sent("完了しました。結果は共有フォルダにあります")
        self.change_state(status="done")
        self.assertEqual(self.change(text), "")
        self.assertFalse(self.entry().get("unhandled"))

    def test_old_or_reply_like_text_is_taken_as_a_reply(self):
        old = self.sent("前日の報告", ts=goalie.now_ts() - goalie.SENT_COMMENT_SEC - 1)
        self.assertEqual(self.change(old, comment_id=40), "受けました: event")
        confirmed = self.sent("確認しました。")
        self.change_state(status="review")
        self.assertEqual(self.change(confirmed, comment_id=41), "受けました: done")

    def test_late_comment_is_recorded_once_after_archive(self):
        self.change_state(status="done")
        self.cli("work", "archive", "--dir", str(self.ws), "--id", self.work)
        archived = goalie.indexed_work_folder(self.ws, self.entry())
        load_work_state = goalie.load_work_state

        def check_delivery_lock(folder):
            self.assertEqual(folder, archived)
            self.assertTrue((folder / "lock").is_file())
            self.assertTrue((self.ws / ".goalie/lock").is_file())
            return load_work_state(folder)

        with patch.object(goalie, "load_work_state", side_effect=check_delivery_lock) as load:
            self.assertEqual(self.change("あ" * 210), "受けました: late")
            self.assertEqual(self.change("重複"), "")
        self.assertEqual(load.call_count, 2)
        self.assertFalse((archived / "lock").exists())
        state = goalie.load_state(archived)
        self.assertEqual(state["status"], "done")
        self.assertEqual(state["seen_comment_ids"], [23])
        self.assertEqual(self.inbox(archived), [])
        late, = self.entry()["unhandled"]
        self.assertTrue(late["at"])
        self.assertEqual((late["comment_id"], late["author"], late["text"]), (23, "alice", "あ" * 200))
        row, = self.journal(archived)
        self.assertEqual((row["kind"], row["result"], row["id"]), ("event", "late", 23))

    def test_late_direct_reply_keeps_done(self):
        self.change_state(status="done", approvals=[{"id": "a1", "status": "pending"}])
        self.assertEqual(self.direct("承認 a1"), "受けました: late")
        self.assertEqual(self.state()["status"], "done")
        self.assertEqual(self.state()["approvals"][0]["status"], "pending")
        self.assertEqual(self.entry()["unhandled"][0]["text"], "承認 a1")
        self.assertEqual(self.journal()[0]["from"], "chat")
        self.assertEqual(self.inbox(), [])

    def test_review_confirmation_closes_issue(self):
        self.change_state(status="review")
        self.assertEqual(self.change("完了でよい"), "受けました: done")
        self.assertEqual(self.change("完了でよい"), "")
        self.assertEqual(self.state()["status"], "done")
        self.assertEqual(self.entry()["status"], "done")
        self.assertEqual(self.entry()["issue_state"], "close-requested")
        self.assertEqual(self.inbox(), [])
        self.assertEqual([(r["kind"], r["result"]) for r in self.journal()],
                         [("event", "done"), ("issue", "close-requested")])

    def test_review_feedback_reopens_and_delivers_an_event(self):
        self.change_state(status="review", approvals=[{"id": "a1", "status": "pending"}])
        self.assertEqual(self.change("承認 a1"), "受けました: event")
        self.assertEqual(self.state()["status"], "active")
        self.assertEqual(self.state()["approvals"][0]["status"], "pending")
        self.assertEqual(self.inbox()[0]["text"], "承認 a1")

    def test_review_rejects_confirmation_prefixes(self):
        replies = ("完了していません", "OK、まだ直しが必要")
        for comment_id, reply in enumerate(replies, start=1):
            with self.subTest(reply=reply):
                self.change_state(status="review")
                index = goalie.load_index(self.ws)
                index["works"][self.work]["status"] = "review"
                goalie.save_index(self.ws, index)
                self.assertEqual(self.change(reply, comment_id=comment_id), "受けました: event")
                self.assertEqual(self.state()["status"], "active")
                self.assertEqual(self.entry()["status"], "active")
        self.assertEqual([event["text"] for event in self.inbox()], list(replies))
        self.assertIsNone(self.entry()["issue_state"])

    def test_review_confirmation_accepts_short_reply_with_optional_punctuation(self):
        for reply in ("完了", " \t完了。．！!\n"):
            with self.subTest(reply=reply):
                self.change_state(status="review")
                self.assertEqual(self.direct(reply), "受けました: done")
                self.assertEqual(self.state()["status"], "done")
                self.assertEqual(self.entry()["status"], "done")
        self.assertEqual(self.inbox(), [])

    def test_direct_event_rejects_malformed_work_id(self):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            code = goalie.main(["posts", "event", "--dir", str(self.ws), "--work", "w0", "--text", "依頼"])
        self.assertEqual(code, goalie.EXIT_USAGE)
        self.assertIn("仕事 ID の形式が不正", err.getvalue())

    def test_direct_replies_answer_and_approve(self):
        self.change_state(questions=[{"id": "q1", "question": "どちらですか"}],
                          approvals=[{"id": "a1", "status": "pending"}])
        self.assertEqual(self.direct("q1 A"), "受けました: answer")
        self.assertEqual(self.direct("承認 a1"), "受けました: approved")
        self.assertEqual(self.state()["questions"][0]["answer"], "A")
        self.assertEqual(self.state()["approvals"][0]["status"], "approved")
        event, = self.inbox()
        self.assertEqual((event["from"], event["question"]), ("chat", "q1"))
