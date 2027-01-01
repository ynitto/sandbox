"""Synthetic restart, replay and source-guard checks for the Today's local inbox."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from today_state import StateError, TodayState


class TodayStateTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / ".goalie" / "today.sqlite3"
        self.state = TodayState(self.path)
        self.state.observe("event-1", "v1", True, True)

    def approve(self, kind="reply", prompt="下書きしてください。\n確認だけ"):
        return self.state.approve("event-1", "v1", kind, prompt)

    def test_recheck_counts_scopes_and_remembers_matches_across_syncs(self):
        with self.state._transaction() as db:
            db.execute("CREATE TABLE history_recheck (source_id TEXT PRIMARY KEY)")
            db.executemany("INSERT INTO initial_scopes VALUES (?)", [("a",), ("b",)])
            db.executemany("INSERT INTO initial_items VALUES (?, 'v')", [("x",), ("y",), ("z",)])
        seen = [("a", "seen-a", "v", False), ("b", "seen-b", "v", False)]
        self.state.initial_items(seen, {"seen-a": "v", "seen-b": "v"})
        history = [("a", "x", "v", True), ("a", "y", "v", True), ("b", "z", "v", True)]
        for _ in range(2):   # 過去分は何度同期しても候補に戻さない
            with patch("sys.stderr") as stderr:
                self.assertEqual(TodayState(self.path).initial_items(history, {}), {"x", "y", "z"})
            self.assertNotIn("初回履歴", str(stderr.write.call_args_list))
        items = [(scope, ref, rev, False) for scope, ref, rev, _ in history]
        with patch("sys.stderr") as stderr:
            self.assertEqual(TodayState(self.path).initial_items(items, {}), set())
        self.assertIn("2 範囲の未確認の初回履歴 3 件", str(stderr.write.call_args_list))

    def test_empty_collect_before_first_scope_keeps_new_history_ignored(self):
        self.assertFalse(self.state.scopes_ready())
        self.state.initial_items([], {"seen": "v"})
        items = [("new", "old", "v", True), ("new", "fresh", "v", False)]
        self.assertEqual(self.state.initial_items(items, {}), {"old"})
        self.state.initial_items([], {"fresh": "v"})
        with patch("sys.stderr") as stderr:
            self.assertEqual(TodayState(self.path).initial_items(items, {}), {"old", "fresh"})
        self.assertNotIn("初回履歴", str(stderr.write.call_args_list))

    def test_restart_replay_preserves_exact_prompt_and_job(self):
        prompt = " 前の返信を引用しない。\r\n\r\n"
        first = self.approve(prompt=prompt)
        self.state = TodayState(self.path)
        self.assertEqual(self.approve(prompt=prompt), first)
        self.assertEqual(self.state.jobs("queued"), [first])
        self.assertEqual(first.prompt, prompt)
        with self.assertRaisesRegex(StateError, "承認した指示と内容が違います"):
            self.approve(prompt=prompt.strip())

    def test_parallel_approval_creates_one_job_and_only_one_start(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            ids = list(pool.map(lambda _: self.approve().job_id, range(8)))
        self.assertEqual(len(set(ids)), 1)
        self.assertEqual(self.state.start(ids[0]).status, "running")
        with self.assertRaisesRegex(StateError, "開始できるのは待機中"):
            TodayState(self.path).start(ids[0])

    def test_requeue_returns_only_a_running_job_to_the_queue(self):
        job = self.approve()
        with self.assertRaisesRegex(StateError, "実行中の依頼だけです"):
            self.state.requeue(job.job_id)
        self.state.start(job.job_id)
        self.assertEqual(self.state.requeue(job.job_id), job)
        self.state.start(job.job_id)
        self.state.publish(job.job_id, "結果")
        with self.assertRaisesRegex(StateError, "実行中の依頼だけです"):
            self.state.requeue(job.job_id)

    def test_source_evidence_required_to_approve_and_start(self):
        with self.assertRaisesRegex(StateError, "今の版と違います"):
            self.state.approve("unknown", "v1", "reply", "draft")
        job = self.approve()
        for fresh, verified in ((False, True), (True, False)):
            self.state.observe("event-1", "v1", fresh, verified)
            with self.assertRaisesRegex(StateError, "確認し直してください"):
                self.state.start(job.job_id)
            with self.assertRaisesRegex(StateError, "確認し直してください"):
                self.approve(kind="investigate")
        self.state.observe("event-1", "v1", True, True)
        self.assertEqual(self.state.start(job.job_id).status, "running")

    def test_source_rechecked_when_result_returns(self):
        job = self.state.start(self.approve().job_id)
        self.state.observe("event-1", "v1", False, True)
        with self.assertRaisesRegex(StateError, "確認し直してください"):
            self.state.publish(job.job_id, "保留中")
        self.assertIsNone(self.state.get(job.job_id).result)
        self.state.observe("event-1", "v1", True, True)
        self.assertEqual(self.state.publish(job.job_id, "確認してから返信").result, "確認してから返信")

    def test_material_change_cancels_prior_approval_and_result(self):
        job = self.state.start(self.approve().job_id)
        self.state.observe("event-1", "v2", True, True)
        self.assertEqual(self.state.get(job.job_id).status, "cancelled")
        with self.assertRaises(StateError):
            self.state.publish(job.job_id, "古い版の結果")
        altered = self.state.approve("event-1", "v2", "reply", job.prompt)
        self.assertNotEqual(altered.job_id, job.job_id)
        self.state.publish(self.state.start(altered.job_id).job_id, "この版の結果")
        self.state.observe("event-1", "v3", True, True)
        self.assertIsNone(self.state.get(altered.job_id).result)

    def test_reply_withdrawal_does_not_cancel_investigation(self):
        reply = self.state.start(self.approve().job_id)
        investigation = self.state.start(self.approve("investigate").job_id)
        self.state.observe("event-1", "v1", True, True, withdrawn=True)
        self.assertEqual(self.state.get(reply.job_id).status, "cancelled")
        with self.assertRaises(StateError):
            self.state.publish(reply.job_id, "返信の下書き")
        self.assertEqual(self.state.publish(investigation.job_id, "調査結果").status, "published")

    def test_done_is_explicit_idempotent_and_not_a_reply(self):
        job = self.approve()
        with self.assertRaises(StateError):
            self.state.done(job.job_id)
        self.state.start(job.job_id)
        result = self.state.publish(job.job_id, "確認用")
        self.assertEqual(self.state.publish(job.job_id, "確認用"), result)
        with self.assertRaisesRegex(StateError, "記録済みの結果と内容が違います"):
            self.state.publish(job.job_id, "異なる結果")
        self.assertEqual(self.state.get(job.job_id).status, "published")
        done = self.state.done(job.job_id)
        self.assertEqual(TodayState(self.path).done(job.job_id), done)
        with self.assertRaises(StateError):
            self.state.publish(job.job_id, "送信予約")

    def test_sender_commit_and_blank_inputs_refused(self):
        for kind in ("send", "commit", "draft", "Reply"):
            with self.subTest(kind=kind), self.assertRaisesRegex(StateError, "未対応の種類"):
                self.approve(kind)
        with self.assertRaisesRegex(StateError, "空でない文字列"):
            self.approve(prompt=" \n")
        with self.assertRaisesRegex(StateError, "true か false"):
            self.state.observe("event-1", "v1", "yes", True)
        self.assertEqual(self.state.jobs(), [])


if __name__ == "__main__":
    unittest.main()
