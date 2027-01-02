"""runner の受け箱のやりとりを、アプリ役をテストが演じて確かめる。"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import io
import json
import re
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import runner as job  # noqa: E402

SCRIPT = Path(job.__file__).resolve()


class FakeClock:
    """sleep で進む時計。sleep のたびに on_sleep を呼び、アプリ役の動きを差し込む。"""

    def __init__(self, on_sleep=None):
        self.now = 0.0
        self.on_sleep = on_sleep

    def clock(self) -> float:
        return self.now

    def sleep(self, sec: float) -> None:
        self.now += sec
        if self.on_sleep:
            self.on_sleep(self.now)


class BoxTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)
        self.box = job.box_of(self.work)

    def claim(self, job_id: str) -> None:
        (self.box / "pending" / f"{job_id}.md").rename(self.box / "running" / f"{job_id}.md")

    def write_result(self, job_id: str, text: str) -> None:
        (self.box / "results" / f"{job_id}.md").write_text(text, encoding="utf-8")

    def test_retired_intake_stage_is_rejected_before_claim(self):
        with self.assertRaises(ValueError):
            job.submit(self.box, "new", stage="intake")
        old = job.submit(self.box, "old")
        path = self.box / "pending" / f"{old}.md"
        path.write_text(job.meta_line({"stage": "intake"}) + "old", encoding="utf-8")
        self.assertIsNone(job.claim_next(self.box))
        result = (self.box / "results" / path.name).read_text(encoding="utf-8")
        self.assertIn("failed", result)
        self.assertIn("工程 ID", result)

    def test_legacy_intake_never_claimed(self):
        for label in ("event-draft", "event-triage", "posts-mark", "intake-mark"):
            job.submit(self.box, "old", label)
        for ids in ([], ["x", "y"]):
            job.submit(self.box, "old", "event-draft", intake_guard=dict(
                identities=ids, hashes={"x": "old"}, visibility="public", shared=False))
        other = job.submit(self.box, "other")
        with patch("posts.guard", return_value="ok"):
            self.assertEqual(job.claim_next(self.box), other)
        self.assertEqual(len(list((self.box / "held").rglob("*.md"))), 6)

    def test_split_mark_ledgers_hold_mark_jobs_only(self):
        # 新旧の印台帳が併存する間は、印付けの依頼を取り出さない（消さずに残す）。通常の依頼は止めない。
        import posts
        self.assertEqual(self.box.parent, self.work)
        new, old = self.work / posts.MARKS_LEDGER, self.work / posts.OLD_MARKS_LEDGER
        new.parent.mkdir(parents=True, exist_ok=True)
        new.write_text("{}")
        old.write_text("{}")
        check = dict(identities=["x"], hashes={"x": "h"}, visibility="public", shared=False)
        marks = [job.submit(self.box, "mark", label, intake_guard=check) for label in ("posts-mark", "intake-mark")]
        other = job.submit(self.box, "other")
        with patch("posts.guard", return_value="ok"):
            self.assertEqual(job.claim_next(self.box), other)
            self.assertIsNone(job.claim_next(self.box))
            for mark in marks:
                self.assertTrue((self.box / "pending" / f"{mark}.md").exists())
            self.assertFalse(list((self.box / "held").rglob("*.md")))
            # 片方に整理したら取り出す。
            self.assertTrue(job.finish(self.box, other, "ok", "done"))
            old.unlink()
            self.assertIn(job.claim_next(self.box), marks)

    def test_intake_unknown_execution_keeps_target(self):
        old = job.submit(self.box, "old", "event-triage")
        self.claim(old)
        job.submit(self.box, "other")
        self.assertIsNone(job.claim_next(self.box, stale_sec=0))
        (self.box / "running" / f"{old}.md").rename(self.box / "dispatched" / f"{old}.md")
        self.assertIsNone(job.claim_next(self.box, dispatch_stale=0))
        self.write_result(old, "status: ok\n\n確認済み")
        self.assertIsNotNone(job.claim_next(self.box, dispatch_stale=0))
        self.assertFalse(list(job.posts_holds(self.box)))

    def test_intake_without_hash_waits_as_missing_but_empty_identities_is_invalid(self):
        check = dict(identities=["x"], hashes={}, visibility="public", shared=False)
        waiting = job.submit(self.box, "old", "event-draft", intake_guard=check)
        broken = job.submit(self.box, "old", "event-draft", intake_guard=dict(check, identities=[]))
        with patch("posts.guard", return_value="ok"):
            self.assertIsNone(job.claim_next(self.box))
            self.assertTrue(job.posts_held(self.box, waiting))
        # 版の欠けた依頼は本体を残して再照合を待ち、識別子のない依頼は送らずに保留する。
        self.assertTrue((self.box / "pending" / f"{waiting}.md").exists())
        self.assertTrue((self.box / "held" / "missing" / f"{waiting}.md").exists())
        self.assertFalse(job.posts_unsent(self.box, waiting))
        self.assertTrue((self.box / "held" / "invalid" / f"{broken}.md").exists())
        # 非共有になれば版の欠けた依頼も取り下げる。
        with patch("posts.guard", return_value="private"):
            self.assertIsNone(job.claim_next(self.box))
        self.assertTrue((self.box / "tmp" / f"{waiting}.withdrawn.md").exists())

    def test_intake_guard_uses_recorded_shared(self):
        check = dict(identities=["x"], hashes={"x": "h"}, visibility="public", shared=False)
        ident = job.submit(self.box, "old", intake_guard=check)
        with patch("posts.guard", return_value="ok") as guard:
            self.assertEqual(job.claim_next(self.box), ident)
        self.assertIs(guard.call_args.kwargs["shared"], False)

    def test_intake_held_ignores_ordinary_running_job(self):
        plain = job.submit(self.box, "plain", "nightly")
        events = job.submit(self.box, "events", "event-triage")
        for ident in (plain, events):
            self.claim(ident)
        self.assertFalse(job.posts_held(self.box, plain))
        self.assertTrue(job.posts_held(self.box, events))

    def test_uncertain_dispatched_keeps_existing_result(self):
        old = job.submit(self.box, "old", "event-triage")
        (self.box / "pending" / f"{old}.md").rename(self.box / "dispatched" / f"{old}.md")
        self.write_result(old, "status: ok\n\n確認済み")
        job.expire_dispatched(self.box, time.time() + 10 ** 6, 0)
        self.assertEqual((self.box / "results" / f"{old}.md").read_text(encoding="utf-8"), "status: ok\n\n確認済み")
        self.assertTrue((self.box / "done" / f"{old}.md").exists())

    def test_ordinary_request_does_not_scan_pending_mark_or_triage(self):
        guard = dict(identities=["x"], hashes={"x": "old"}, visibility="public", shared=False)
        pending = [job.submit(self.box, "batch", label, intake_guard=guard)
                   for label in ("posts-mark", "event-triage", "event-draft")]
        other = job.submit(self.box, "other")
        with patch("posts.guard", side_effect=AssertionError("集約を先に走査しない")):
            self.assertEqual(job.waiting_lines(self.box), [])
            self.assertEqual(job.claim_next(self.box), other)
        self.assertTrue(all((self.box / "pending" / f"{name}.md").is_file() for name in pending))
        self.assertTrue(job.finish(self.box, other, "ok", "done"))
        with patch("posts.guard", return_value="missing") as check, patch.object(job, "_event_triage_active", return_value=True):
            self.assertIsNone(job.claim_next(self.box))
            self.assertEqual(check.call_count, 3)

    def test_long_waiting_batch_gets_a_turn_unless_held(self):
        guard = dict(identities=["x"], hashes={"x": "old"}, visibility="public", shared=False)
        # 実行時刻の分解能が粗い Windows では連続 submit の ID が同じ時刻に
        # なり、乱数部分で到着順が逆転しうる。1 時間前の依頼を ID でも表す。
        batch = job.submit(self.box, "batch", "posts-mark", intake_guard=guard,
                           job_id="20270102-070000000000-000000-posts-mark")
        now = time.time()
        stamp = now - job.INTAKE_PRIORITY_WAIT - 1
        os.utime(self.box / "pending" / f"{batch}.md", (stamp, stamp))
        other = job.submit(self.box, "other", job_id="20270102-080000000000-000001")
        with patch("posts.guard", return_value="missing") as check:
            self.assertEqual(job.claim_next(self.box, wall=lambda: now), other)
            check.assert_called_once()
        # 保留マーカーの mtime は実ファイル時刻。claim_next の wall だけでは固定できない。
        held_at = (self.box / "held" / "missing" / f"{batch}.md").stat().st_mtime
        self.assertTrue(job.finish(self.box, other, "ok", "done"))
        other = job.submit(self.box, "other", job_id="20270102-080001000000-000002")
        with patch("posts.guard_snapshot", side_effect=AssertionError("出典待ちは毎回走査しない")):
            # held_at + 1 はマーカー更新の 1 秒後なので、60 秒窓の内側に入る。
            self.assertEqual(job.claim_next(self.box, wall=lambda: held_at + 1), other)
        self.assertTrue(job.finish(self.box, other, "ok", "done"))
        job.submit(self.box, "other", job_id="20270102-080105000000-000003")
        with patch("posts.guard", return_value="ok"):
            # held_at + 65 は 60 秒窓の外側なので、出典が戻ればバッチを取り出す。
            self.assertEqual(job.claim_next(self.box, wall=lambda: held_at + 65), batch)

    def test_scan_releases_claim_lock_and_rechecks_destination(self):
        guard = dict(identities=["x"], hashes={"x": "old"}, visibility="public", shared=False)
        batch = job.submit(self.box, "batch", "posts-mark", intake_guard=guard)

        def scan(hub):
            other = job.submit(self.box, "other")
            self.assertEqual(job.claim_next(self.box, lock_wait=0), other)
            return {"items": {"x": {"deleted": False, "content_hash": "old", "body_hash": "old"}},
                    "private_ids": set(), "allow_private": True}

        with patch("posts.guard_snapshot", side_effect=scan) as read:
            self.assertIsNone(job.claim_next(self.box))
            read.assert_called_once()
        self.assertTrue((self.box / "pending" / f"{batch}.md").is_file())

    def test_new_batch_never_uses_an_earlier_scan(self):
        guard = dict(identities=["x"], hashes={"x": "new"}, visibility="public", shared=False)
        job.submit(self.box, "before", "posts-mark", intake_guard=guard)
        arrived = []

        def scan(hub):
            arrived.append(job.submit(self.box, "after", "event-draft", intake_guard=guard))
            return {"items": {"x": {"deleted": False, "content_hash": "old", "body_hash": "old"}},
                    "private_ids": set(), "allow_private": True}

        with patch("posts.guard_snapshot", side_effect=scan):
            self.assertIsNone(job.claim_next(self.box))
        with patch("posts.guard", return_value="ok"):
            self.assertEqual(job.claim_next(self.box), arrived[0])

    def test_intake_missing_does_not_block_next_job(self):
        check = dict(identities=["x"], hashes={}, visibility="public", shared=False)
        held = job.submit(self.box, "hold", intake_guard=check)
        other = job.submit(self.box, "other")
        self.assertEqual(job.claim_next(self.box), other)
        self.assertTrue((self.box / "pending" / f"{held}.md").exists())
        self.assertFalse(list((self.box / "results").iterdir()))

    def test_intake_stale_and_running_reissue(self):
        check = dict(identities=["x"], hashes={"x": "old"}, visibility="public", shared=False)
        first = job.submit(self.box, "pending", intake_guard=check)
        second = job.submit(self.box, "running", intake_guard=check)
        self.claim(second)
        with patch("posts.guard", side_effect=["missing", "stale"]):
            self.assertIsNone(job.claim_next(self.box, stale_sec=0))
        self.assertTrue((self.box / "running" / f"{second}.md").exists())
        with patch("posts.guard", return_value="private"):
            self.assertIsNone(job.claim_next(self.box, stale_sec=0))
        for job_id in (first, second):
            self.assertTrue((self.box / "tmp" / f"{job_id}.withdrawn.md").exists())

    def test_submit_puts_prompt_in_pending_only_when_complete(self):
        job_id = job.submit(self.box, "README を直して", "nightly fix")
        self.assertTrue(job_id.endswith("-nightly-fix"))
        self.assertEqual((self.box / "pending" / f"{job_id}.md").read_text(encoding="utf-8"), "README を直して\n")
        self.assertEqual(list((self.box / "tmp").iterdir()), [])

    def test_job_ids_sort_in_submit_order(self):
        first = job.new_job_id()
        time.sleep(1.1)
        self.assertLess(first, job.new_job_id())

    def test_parse_result(self):
        self.assertEqual(job.parse_result("status: ok\n\n直しました\n"), ("ok", "直しました"))
        self.assertEqual(job.parse_result("﻿\n**Status: FAILED**\n\n理由"), ("failed", "理由"))
        self.assertIsNone(job.parse_result(""))
        self.assertIsNone(job.parse_result("作業中です\nstatus: ok"))

    def test_wait_returns_ok_after_result_settles(self):
        job_id = job.submit(self.box, "やって")

        def app(now):
            if now == 2:
                self.claim(job_id)
            if now == 4:
                self.write_result(job_id, "status: ok\n\nできた\n")

        fake = FakeClock(app)
        code, body = job.wait_result(self.box, job_id, 60, poll=1, settle=3, clock=fake.clock, sleep=fake.sleep)
        self.assertEqual((code, body), (job.EXIT_OK, "できた"))
        self.assertGreaterEqual(fake.now, 7)  # 書かれてから settle 秒は待つ

    def test_wait_does_not_read_a_result_still_being_written(self):
        job_id = job.submit(self.box, "やって")
        self.claim(job_id)

        def app(now):
            if now == 1:
                self.write_result(job_id, "status: ok\n\n途中")
            if now == 3:
                self.write_result(job_id, "status: failed\n\nやっぱり無理でした\n")

        fake = FakeClock(app)
        code, body = job.wait_result(self.box, job_id, 60, poll=1, settle=3, clock=fake.clock, sleep=fake.sleep)
        self.assertEqual((code, body), (job.EXIT_FAILED, "やっぱり無理でした"))

    def test_timeout_withdraws_a_job_nobody_picked_up(self):
        job_id = job.submit(self.box, "やって")
        fake = FakeClock()
        code, _ = job.wait_result(self.box, job_id, 5, poll=1, clock=fake.clock, sleep=fake.sleep)
        self.assertEqual(code, job.EXIT_NOT_PICKED)
        self.assertEqual(list((self.box / "pending").iterdir()), [])

    def test_timeout_leaves_a_job_already_started(self):
        job_id = job.submit(self.box, "やって")
        self.claim(job_id)
        fake = FakeClock()
        code, message = job.wait_result(self.box, job_id, 5, poll=1, clock=fake.clock, sleep=fake.sleep)
        self.assertEqual(code, job.EXIT_NOT_FINISHED)
        self.assertIn(job_id, message)
        self.assertTrue((self.box / "running" / f"{job_id}.md").exists())

    def test_wait_reads_a_result_written_just_before_the_deadline(self):
        job_id = job.submit(self.box, "やって")
        self.claim(job_id)

        def app(now):
            if now == 4:  # 締め切り（5 秒）の直前に書き終わる
                job.finish(self.box, job_id, "ok", "間に合いました")

        fake = FakeClock(app)
        code, body = job.wait_result(self.box, job_id, 5, poll=1, settle=3, clock=fake.clock, sleep=fake.sleep)
        self.assertEqual((code, body), (job.EXIT_OK, "間に合いました"))

    def test_claim_takes_oldest_first_and_only_once(self):
        first = job.submit(self.box, "1 つ目", "a")
        time.sleep(1.1)
        second = job.submit(self.box, "2 つ目", "b")
        self.assertEqual(job.claim_next(self.box), first)
        self.assertIsNone(job.claim_next(self.box))
        self.assertTrue((self.box / "running" / f"{first}.md").exists())
        self.assertTrue(job.finish(self.box, first, "ok", "done"))
        self.assertEqual(job.claim_next(self.box), second)
        self.assertIsNone(job.claim_next(self.box))

    def test_claim_reoffers_a_job_left_running_by_a_dead_session(self):
        job_id = job.submit(self.box, "やって")
        self.assertEqual(job.claim_next(self.box, wall=lambda: 1000.0), job_id)
        self.assertIsNone(job.claim_next(self.box, stale_sec=600, wall=lambda: 1500.0))
        self.assertEqual(job.claim_next(self.box, stale_sec=600, wall=lambda: 1700.0), job_id)
        # 出し直した直後は、また取りかかり中として扱う
        self.assertIsNone(job.claim_next(self.box, stale_sec=600, wall=lambda: 1800.0))

    def test_wait_skips_repeated_scan_but_checks_new_requests_and_retries(self):
        guard = dict(identities=["x"], hashes={"x": "old"}, visibility="public", shared=False)
        batch = job.submit(self.box, "batch", "posts-mark", intake_guard=guard)
        ids = []
        fake = FakeClock(lambda now: ids.append(job.submit(self.box, "other")) if now == 3 else None)
        with patch("posts.guard", return_value="missing") as check:
            got, _ = job.wait_claim(self.box, until=100, chunk=100, poll=1, wall=fake.clock, sleep=fake.sleep)
            self.assertEqual((got, fake.now), (ids[0], 3))
            check.assert_called_once()
        self.assertTrue(job.finish(self.box, got, "ok", "done"))
        with patch("posts.guard", side_effect=["missing", "ok"]):
            got, _ = job.wait_claim(self.box, until=100, chunk=100, poll=1, wall=fake.clock, sleep=fake.sleep)
        self.assertEqual((got, fake.now), (batch, 63))

    def test_wait_claim_waits_in_chunks_until_the_deadline(self):
        job.ensure_box(self.box)
        fake = FakeClock()
        got, more = job.wait_claim(self.box, until=100, chunk=10, poll=1, wall=fake.clock, sleep=fake.sleep)
        self.assertEqual((got, more, fake.now), (None, True, 10))
        fake.now = 95
        got, more = job.wait_claim(self.box, until=100, chunk=10, poll=1, wall=fake.clock, sleep=fake.sleep)
        self.assertEqual((got, more, fake.now), (None, False, 100))

    def test_dangling_claim_lock_does_not_create_target_or_claim(self):
        ident = job.submit(self.box, "待ち")
        lock = self.box / ".claim.lock"
        target = self.box / "tmp" / "missing"
        try:
            lock.symlink_to(target)
        except (OSError, NotImplementedError) as error:
            self.skipTest(str(error))
        with self.assertRaises(FileNotFoundError):
            job.claim_next(self.box, lock_wait=0)
        self.assertFalse(target.exists())
        self.assertTrue((self.box / "pending" / f"{ident}.md").exists())
        lock.unlink()
        self.assertEqual(job.claim_next(self.box), ident)
        self.assertIsNone(job.claim_next(self.box))

    def test_claim_lock_contention_is_not_an_empty_queue(self):
        ident = job.submit(self.box, "待ち")
        path = self.box / ".claim.lock"
        with job.result_export_lock(path):
            # Actual OS lock; no claim and no false 'なし' under contention.
            result = subprocess.run([sys.executable, str(SCRIPT), "next", "--dir", str(self.work), "--stay", "0"],
                                    capture_output=True, text=True, encoding="utf-8", timeout=15)
            self.assertEqual(result.returncode, job.EXIT_FAILED)
            self.assertNotIn("なし", result.stdout)
            self.assertIn("依頼の取得", result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            self.assertTrue((self.box / "pending" / f"{ident}.md").exists())
        self.assertEqual(job.claim_next(self.box), ident)
        self.assertIsNone(job.claim_next(self.box))

    def test_wait_claim_retries_contention_and_picks_once(self):
        ident = job.submit(self.box, "待ち")
        original = job.claim_next
        fake = FakeClock()
        def claim(*args, **kwargs):
            if fake.now < 12:
                raise job.ClaimLockBusy(".claim.lock")
            return original(*args, **kwargs)
        with patch.object(job, "claim_next", side_effect=claim):
            self.assertEqual(job.wait_claim(self.box, until=100, chunk=100, poll=2,
                                           wall=fake.clock, sleep=fake.sleep), (ident, True))
        self.assertEqual(fake.now, 12)
        self.assertIsNone(job.claim_next(self.box, wall=fake.clock))

    def test_windows_claim_retries_os_deadlock_error_before_entering(self):
        job.ensure_box(self.box)
        fake = FakeClock()
        win = Mock(LK_LOCK=1, LK_NBLCK=2)
        win.locking.side_effect = [OSError(errno.EDEADLK, "Resource deadlock avoided")] * 60 + [None]
        fake_os = Mock(name="os", wraps=os)
        fake_os.name = "nt"
        fake_os.SEEK_END = os.SEEK_END
        with patch.object(job, "os", fake_os), patch.dict(sys.modules, {"msvcrt": win}),                 patch.object(job.time, "monotonic", fake.clock), patch.object(job.time, "sleep", fake.sleep):
            with job.claim_lock(self.box):
                self.assertEqual(win.locking.call_count, 61)
                self.assertGreaterEqual(fake.now, 11.9)
            self.assertTrue(all(call.args[1] == win.LK_NBLCK for call in win.locking.call_args_list))

    @contextlib.contextmanager
    def windows_lock(self, clock, held_until):
        """別の処理が held_until 秒まで握っている Windows のロック。LK_LOCK は実物と同じく約 10 秒で errno 36 を返す。"""
        win = Mock(LK_LOCK=1, LK_NBLCK=2)

        def locking(_fd, mode, _size):
            if mode == win.LK_LOCK:
                clock.now += min(10, max(0, held_until - clock.now))
                if clock.now < held_until:
                    raise OSError(36, "Resource deadlock avoided")
            elif clock.now < held_until:
                raise PermissionError(errno.EACCES, "Permission denied")

        win.locking.side_effect = locking
        fake_os = Mock(name="os", wraps=os)
        fake_os.name = "nt"
        fake_os.SEEK_END = os.SEEK_END
        fake_os.environ = os.environ
        with patch.object(job, "os", fake_os), patch.dict(sys.modules, {"msvcrt": win}), \
                patch.object(job.time, "monotonic", clock.clock), patch.object(job.time, "sleep", clock.sleep):
            yield win

    def test_windows_blocking_lock_outlasts_the_ten_second_limit(self):
        fake = FakeClock()
        with self.windows_lock(fake, 30):
            with job.result_export_lock(self.box / ".pilot.lock", blocking=True):
                self.assertGreaterEqual(fake.now, 30)

    def test_windows_blocking_lock_timeout_names_the_lock(self):
        fake = FakeClock()
        with self.windows_lock(fake, 10_000):
            with self.assertRaises(job.QueueLockBusy) as caught:
                with job.result_export_lock(self.box / ".pilot.lock", blocking=True):
                    self.fail("must not enter")
        self.assertIn(".pilot.lock", str(caught.exception))
        self.assertNotIn("Errno", str(caught.exception))
        self.assertLessEqual(fake.now, job.BLOCKING_LOCK_WAIT + 1)

    def test_windows_blocking_lock_does_not_retry_other_errors(self):
        fake = FakeClock()
        with self.windows_lock(fake, 0) as win:
            win.locking.side_effect = OSError(errno.EIO, "I/O error")
            with self.assertRaises(OSError) as caught:
                with job.result_export_lock(self.box / ".pilot.lock", blocking=True):
                    self.fail("must not enter")
        self.assertEqual(caught.exception.errno, errno.EIO)
        self.assertEqual(win.locking.call_count, 1)

    def test_report_ticket_waits_like_other_locks_on_windows(self):
        import report_ticket
        fake = FakeClock()
        with self.windows_lock(fake, 30):
            with report_ticket._lock(self.box, "20260101-000000-abcd"):
                self.assertGreaterEqual(fake.now, 30)

    def test_nonclaim_windows_lock_keeps_permission_error_contract(self):
        job.ensure_box(self.box)
        win = Mock(LK_LOCK=1, LK_NBLCK=2)
        win.locking.side_effect = PermissionError(errno.EACCES, "Permission denied")
        fake_os = Mock(name="os", wraps=os)
        fake_os.name = "nt"
        fake_os.SEEK_END = os.SEEK_END
        with patch.object(job, "os", fake_os), patch.dict(sys.modules, {"msvcrt": win}):
            with self.assertRaises(PermissionError):
                with job.result_export_lock(self.box / "update.lock"):
                    self.fail("must not enter")

    def test_claim_lock_does_not_retry_body_or_file_open_failure(self):
        original_lock = job.result_export_lock
        with patch.object(job, "result_export_lock", wraps=original_lock) as acquire:
            with self.assertRaisesRegex(job.QueueLockBusy, "body"):
                with job.claim_lock(self.box):
                    raise job.QueueLockBusy("body")
            self.assertEqual(acquire.call_count, 1)
        with patch.object(job, "result_export_lock", side_effect=PermissionError(errno.EACCES, "file open")) as acquire:
            with self.assertRaises(PermissionError):
                with job.claim_lock(self.box):
                    self.fail("must not enter")
            self.assertEqual(acquire.call_count, 1)

    def test_wait_claim_persistent_contention_stops_without_false_empty(self):
        fake = FakeClock()
        with patch.object(job, "claim_next", side_effect=job.ClaimLockBusy(".claim.lock")):
            with self.assertRaises(job.ClaimLockBusy):
                job.wait_claim(self.box, until=10, chunk=10, poll=2, wall=fake.clock, sleep=fake.sleep)
        self.assertEqual(fake.now, 10)

    def test_next_text_contention_at_chunk_boundary_gives_continuation(self):
        with patch.object(job, "wait_claim", side_effect=job.ClaimLockBusy("busy")), patch.object(job.time, "time", return_value=20):
            text = job.next_text(self.box, "<CMD>", 100, 10, "python", 2, 7200)
            self.assertIn("取得ロックが使用中", text)
            self.assertIn("next --until 100 --chunk 10", text)
            self.assertNotIn("なし", text)
            with self.assertRaises(job.ClaimLockBusy):
                job.next_text(self.box, "<CMD>", 20, 10, "python", 2, 7200)

    def test_wait_claim_returns_as_soon_as_a_job_arrives(self):
        job.ensure_box(self.box)
        ids = []
        fake = FakeClock(lambda now: ids.append(job.submit(self.box, "やって")) if now == 3 else None)
        got, _ = job.wait_claim(self.box, until=100, chunk=100, poll=1, wall=fake.clock, sleep=fake.sleep)
        self.assertEqual((got, fake.now), (ids[0], 3))

    def test_finish_writes_a_result_run_can_read(self):
        job_id = job.submit(self.box, "やって")
        self.assertFalse(job.finish(self.box, job_id, "ok", "まだ取っていない"))
        job.claim_next(self.box)
        self.assertTrue(job.finish(self.box, job_id, "failed", "無理でした\n"))
        text = (self.box / "results" / f"{job_id}.md").read_text(encoding="utf-8")
        self.assertEqual(job.parse_result(text), ("failed", "無理でした"))
        self.assertTrue((self.box / "done" / f"{job_id}.md").exists())

    def test_continuation_commands_preserve_wait_settings(self):
        job_id = job.submit(self.box, "やって")
        self.claim(job_id)
        base = job.self_command("python", self.work, None)
        for claimed in (None, job_id):
            with self.subTest(claimed=claimed), patch.object(job, "wait_claim", return_value=(claimed, True)) as wait:
                text = job.next_text(self.box, base, 100.75, 0.25, "python", 2, 60)
            wait.assert_called_once_with(self.box, 100.75, 0.25, 2, 60)
            self.assertIn("--until 100.75 --chunk 0.25", text)
            self.assertIn("--stale 60", text)
            self.assertIn("report --dir" if claimed else "next --dir", text)
            self.assertEqual("まだ終わりではありません" in text, claimed is None)

    def test_automation_prompt_is_one_command_and_no_procedure(self):
        text = job.automation_prompt(self.work, None)
        self.assertIn(f'next --dir "{self.work}"', text)
        self.assertIn("「なし」が出るまで", text)
        self.assertIn("Git 管理外も含め", text)
        self.assertIn("同じ宛先の依頼は順番に処理", text)
        self.assertNotIn("--stay", text)
        self.assertLess(len(text), 400)  # 依頼が無い回に毎回読ませるので、短いままにする
        for word in ("pending", "results", "status:", "persona-use", "ltm-use", "wiki-use"):
            self.assertNotIn(word, text)
        stay = job.automation_prompt(self.work, None, stay_min=50, chunk=600)
        self.assertIn("--stay 3000 --chunk 600", stay)
        self.assertIn("「なし」の 2 文字だけ", text)
        self.assertNotIn("読み直します", text)
        self.assertIn("最大 50 分何も出力しません", stay)
        self.assertIn("終了するまで出力を読み直します", stay)


class CliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # macOS の一時フォルダは /var のリンク経由なので、実体のパスでそろえる。
        self.work = Path(self.tmp.name).resolve()
        self.box = job.box_of(self.work)

    def one_message(self) -> None:
        """ハブ自身の作業を従来の 1 通で渡す（1 手ずつの形は test_workspace_hooks で見る）。"""
        self.box.mkdir(parents=True, exist_ok=True)
        (self.box / job.TARGETS).write_text(json.dumps({"targets": {}, "hub_steps": False}), encoding="utf-8")

    def run_cli(self, *argv: str) -> "tuple[int, str, str]":
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = (job.main if argv[0] != "system" else __import__("goalie").main)(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_next_says_nashi_when_empty(self):
        code, out, _ = self.run_cli("next", "--dir", str(self.work))
        self.assertEqual((code, out), (job.EXIT_OK, "なし\n"))

    def test_next_with_stay_hands_back_the_command_to_continue(self):
        code, out, _ = self.run_cli("next", "--dir", str(self.work), "--stay", "60", "--chunk", "0.1", "--poll", "0.05")
        self.assertEqual(code, job.EXIT_OK)
        self.assertIn("next --dir", out)
        self.assertRegex(out, r"--until \d+(?:\.\d+)? --chunk 0\.1(?:\s|$)")

    def test_run_end_to_end_with_scheduler_and_separate_worker(self):
        self.one_message()
        seen = []

        def app_cli(*argv: str) -> str:
            # アプリ役は別プロセスで呼ぶ（本物と同じ。同じプロセスだと標準出力の差し替えが run と混ざる）
            done = subprocess.run([sys.executable, str(SCRIPT), *argv], capture_output=True, check=True)
            return done.stdout.decode("utf-8").replace("\r\n", "\n")

        def app():
            deadline = time.time() + 10
            while time.time() < deadline:
                out = app_cli("next", "--dir", str(self.work))
                if out != "なし\n":
                    seen.append(out)
                    job_id = out.split()[1]
                    dispatch, finish = re.findall(r"--ticket (t[0-9a-f]{16})", out)
                    (self.box / "tmp" / f"{job_id}.{dispatch}.md").write_text("OK\n", encoding="utf-8")
                    seen.append(app_cli("report", "--dir", str(self.work), "--ticket", dispatch))
                    self.assertIn("WORKER_STARTED", app_cli("start", "--dir", str(self.work), "--id", job_id))
                    (self.box / "tmp" / f"{job_id}.{finish}.md").write_text("OK\nテストを 2 件足しました\n", encoding="utf-8")
                    seen.append(app_cli("report", "--dir", str(self.work), "--ticket", finish))
                    return
                time.sleep(0.05)

        thread = threading.Thread(target=app)
        thread.start()
        code, out, _ = self.run_cli(
            "run", "--dir", str(self.work), "--prompt", "テストを足して", "--timeout", "10", "--poll", "0.05", "--settle", "0.2"
        )
        thread.join()
        self.assertEqual(code, job.EXIT_OK)
        self.assertEqual(out.strip(), "テストを 2 件足しました")
        self.assertTrue(seen[0].rstrip().endswith("--- 依頼 ---\nテストを足して\n--- ここまで ---"))
        self.assertEqual(seen[0].count("report --dir"), 2)
        self.assertNotIn("dispatched --dir", seen[0])
        self.assertNotIn("finish --dir", seen[0])
        self.assertEqual(seen[1], "なし\n")  # dispatcher は作業終了を待たない
        self.assertIn("このセッションはここで終わります", seen[2])
        self.assertEqual(list((self.box / "tmp").iterdir()), [])

    def test_done_rejects_an_unknown_id(self):
        code, _, err = self.run_cli("done", "--dir", str(self.work), "--id", "nope", "--status", "ok")
        self.assertEqual(code, job.EXIT_USAGE)
        self.assertIn("nope", err)

    def test_finish_and_done_declare_artifacts_and_preserve_first_result(self):
        artifact = self.work / "final report.docx"
        artifact.write_bytes(b"report")
        for command, state in (("done", "running"), ("finish", "dispatched")):
            with self.subTest(command=command):
                job_id = job.submit(self.box, "x")
                self.assertEqual(job.claim_next(self.box), job_id)
                if command == "finish":
                    (self.box / "running" / f"{job_id}.md").rename(self.box / state / f"{job_id}.md")
                argv = [sys.executable, str(SCRIPT.with_name("goalie.py")), "job", command,
                        "--dir", str(self.work), "--id", job_id, "--status", "ok"]
                run = subprocess.run([*argv, "--artifact", artifact.name, "--artifact", str(artifact)],
                                     cwd=self.work, capture_output=True, check=False)
                self.assertEqual(run.returncode, 0, run.stderr)
                manifest = job.artifact_manifest(self.box, job_id)
                self.assertEqual(json.loads(manifest.read_text(encoding="utf-8")),
                                 {"version": 1, "job_id": job_id, "artifacts": [artifact.resolve().as_posix()]})
                result = self.box / "results" / f"{job_id}.md"
                original = (manifest.read_bytes(), result.read_bytes())
                replay = subprocess.run([*argv, "--artifact", "missing.docx", "--status", "failed"],
                                        cwd=self.work, capture_output=True, check=False)
                self.assertEqual(replay.returncode, 0, replay.stderr)
                self.assertEqual((manifest.read_bytes(), result.read_bytes()), original)

    def test_invalid_artifact_declaration_leaves_job_running(self):
        job_id = job.submit(self.box, "x")
        self.assertEqual(job.claim_next(self.box), job_id)
        files = []
        for index in range(job.ARTIFACT_COUNT + 1):
            path = self.work / f"{index}.txt"
            path.touch()
            files.extend(("--artifact", str(path)))
        for command, options in (("done", ["--artifact", str(self.work)]),
                                 ("finish", ["--artifact", str(self.work / "missing")]),
                                 ("finish", files)):
            with self.subTest(command=command, options=options[:2]):
                code, _, _ = self.run_cli(command, "--dir", str(self.work), "--id", job_id,
                                          "--status", "ok", *options)
                self.assertEqual(code, job.EXIT_USAGE)
                self.assertTrue((self.box / "running" / f"{job_id}.md").exists())
                self.assertFalse((self.box / "done" / f"{job_id}.md").exists())
                self.assertEqual(list((self.box / "results").iterdir()), [])

    def test_finish_lock_failure_leaves_job_active(self):
        for command, state in (("done", "running"), ("finish", "dispatched")):
            with self.subTest(command=command):
                job_id = job.submit(self.box, "x")
                active = self.box / state / f"{job_id}.md"
                (self.box / "pending" / active.name).rename(active)
                with patch.object(job, "result_export_lock", side_effect=PermissionError("lock timeout")) as lock:
                    code, out, err = self.run_cli(command, "--dir", str(self.work), "--id", job_id,
                                                  "--status", "ok")
                lock.assert_called_once_with(self.box.resolve() / ".finish.lock", blocking=True)
                self.assertEqual(code, 1)
                self.assertEqual(out, "")
                self.assertIn(f"{command}: 完了処理のロックを取得できません", err)
                self.assertTrue(active.exists())
                self.assertFalse((self.box / "done" / active.name).exists())
                self.assertEqual(list((self.box / "results").iterdir()), [])

    def test_job_prompts_include_artifact_declaration(self):
        self.one_message()
        job_id = job.submit(self.box, "x")
        self.assertEqual(job.claim_next(self.box), job_id)
        direct = job.job_text(self.box, job_id, "<CMD>", 0, 0, "python")
        dispatched = job.dispatch_text(self.box, job_id, "<CMD>", "x", str(self.work), 0, 0, "python", 7200)
        for prompt in (direct, dispatched.split("--- 渡す依頼 ---", 1)[1]):
            self.assertIn("成果物ファイルを作ったら 1 件 1 行: 成果物: <絶対パス>", prompt)
            self.assertIn("1 行目: OK か FAILED", prompt)

    def test_statemachine_guidance_is_only_given_to_execution_sessions(self):
        self.one_message()
        for target in ("", str(self.work), job.AUTO):
            with self.subTest(target=target):
                job_id = job.submit(self.box, "定型業務の依頼", to=target)
                (self.box / "pending" / f"{job_id}.md").rename(self.box / "running" / f"{job_id}.md")
                prompt = job.job_text(self.box, job_id, "<CMD>", 0, 0, "python")
                if target == job.AUTO:
                    self.assertIn("依頼そのものは実行しません", prompt)
                    self.assertNotIn("statemachine-use", prompt)
                    continue
                if target:
                    routing, prompt = prompt.split("--- 渡す依頼 ---", 1)
                    self.assertNotIn("statemachine-use", routing)
                for instruction in (
                    "auto_routing.statemachines", "の machines に説明の一覧",
                    "--context に JSON", "--inputs", "作業対象のフォルダは絶対パスで inputs",
                    "名前で指定していれば、それを使います", "title と description を見て", "このフォルダの .statemachine",
                    "別のセッションを開かず、このセッションで",
                    "不足している引数を報告して利用者に確認",
                    "statemachine-use の実行モード", "routing-index.json",
                    "qualified_name（マシン名）、入力、結果を報告に",
                    "手順、入力、完了条件、例外", "Discovery / proposals の承認後",
                    "statemachine-use の作成モード", "下書き・検証・試運転・承認後登録",
                    "創造的な仕事や一回限りの仕事は通常どおり実行", "初期化や推測で補わず",
                ):
                    self.assertIn(instruction, prompt)
        self.assertNotIn("statemachine-use", job.automation_prompt(self.work, None))
        self.assertEqual(job.next_text(self.box, "<CMD>", 0, 0, "python", 0, 7200), "なし\n")

    def test_late_artifact_declaration_does_not_change_legacy_result(self):
        job_id = job.submit(self.box, "x")
        self.assertEqual(job.claim_next(self.box), job_id)
        self.assertTrue(job.finish(self.box, job_id, "ok", "original"))
        report = self.work / "report"
        report.touch()
        self.assertEqual(self.run_cli("finish", "--dir", str(self.work), "--id", job_id,
                                      "--status", "failed", "--artifact", str(report))[0], job.EXIT_OK)
        self.assertFalse(job.artifact_manifest(self.box, job_id).exists())
        self.assertEqual(job.parse_result((self.box / "results" / f"{job_id}.md").read_text(encoding="utf-8")),
                         ("ok", "original"))

    def test_symbolic_link_is_rejected_at_declaration(self):
        report = self.work / "report"
        report.touch()
        alias = self.work / "alias"
        try:
            alias.symlink_to(report)
        except (OSError, NotImplementedError) as error:
            self.skipTest(str(error))
        job_id = job.submit(self.box, "x")
        self.assertEqual(job.claim_next(self.box), job_id)
        self.assertEqual(self.run_cli("finish", "--dir", str(self.work), "--id", job_id,
                                      "--status", "ok", "--artifact", str(alias))[0], job.EXIT_USAGE)
        self.assertEqual(list((self.box / "results").iterdir()), [])
        self.assertTrue((self.box / "running" / f"{job_id}.md").exists())

    def test_done_twice_keeps_the_first_result_and_goes_on(self):
        self.run_cli("run", "--dir", str(self.work), "--prompt", "x", "--no-wait")
        job_id = job.claim_next(self.box)
        (self.box / "tmp" / f"{job_id}.report.md").write_text("\ufeff最初の報告\n", encoding="utf-8")
        self.assertEqual(self.run_cli("done", "--dir", str(self.work), "--id", job_id, "--status", "ok")[0], job.EXIT_OK)
        code, out, err = self.run_cli("done", "--dir", str(self.work), "--id", job_id, "--status", "failed")
        self.assertEqual((code, out), (job.EXIT_OK, "なし\n"))
        self.assertIn(job_id, err)
        self.assertEqual(job.parse_result((self.box / "results" / f"{job_id}.md").read_text(encoding="utf-8")), ("ok", "最初の報告"))

    def test_done_rejects_an_id_that_points_outside_the_box(self):
        code, _, err = self.run_cli("done", "--dir", str(self.work), "--id", "../x", "--status", "ok")
        self.assertEqual(code, job.EXIT_USAGE)
        self.assertIn("../x", err)

    def test_app_side_commands_reject_a_missing_dir_without_creating_it(self):
        missing = self.work / "nope"
        for argv in (["system", "prompt"], ["next"], ["system", "jobs", "show"], ["done", "--id", "x", "--status", "ok"]):
            code, out, err = self.run_cli(*argv, "--dir", str(missing))
            self.assertEqual((code, out), (job.EXIT_USAGE, ""), argv)
            self.assertIn("nope", err)
        self.assertFalse(missing.exists())

    def test_prompt_file_with_bom_and_stdin_are_read_as_utf8(self):
        source = self.work / "p.md"
        source.write_bytes("\ufeff誤字を直して\n".encode("utf-8"))
        _, out, _ = self.run_cli("run", "--dir", str(self.work), "--prompt-file", str(source), "--no-wait")
        self.assertEqual((self.box / "pending" / f"{out.strip()}.md").read_text(encoding="utf-8"), "誤字を直して\n")
        done = subprocess.run(
            [sys.executable, str(SCRIPT), "run", "--dir", str(self.work), "--no-wait"],
            input="標準入力から".encode("utf-8"), capture_output=True, check=True, env={**os.environ, "PYTHONIOENCODING": "cp932"},
        )
        job_id = done.stdout.decode("utf-8").strip()
        self.assertEqual((self.box / "pending" / f"{job_id}.md").read_text(encoding="utf-8"), "標準入力から\n")
        code, _, err = self.run_cli("run", "--dir", str(self.work), "--prompt-file", str(self.work / "none.md"))
        self.assertEqual(code, job.EXIT_USAGE)
        self.assertIn("none.md", err)

    def test_run_rejects_a_prompt_file_that_is_not_utf8(self):
        source = self.work / "invalid.md"
        source.write_bytes(b"\xff")
        code, out, err = self.run_cli("run", "--dir", str(self.work), "--prompt-file", str(source), "--no-wait")
        self.assertEqual((code, out), (job.EXIT_USAGE, ""))
        self.assertIn("依頼の本文を読めません", err)
        self.assertFalse(self.box.exists())

    def test_run_rejects_empty_prompt_and_missing_dir(self):
        code, _, err = self.run_cli("run", "--dir", str(self.work), "--prompt", "  ")
        self.assertEqual(code, job.EXIT_USAGE)
        self.assertIn("空", err)
        code, _, _ = self.run_cli("run", "--dir", str(self.work / "nope"), "--prompt", "x")
        self.assertEqual(code, job.EXIT_USAGE)

    def test_no_wait_prints_the_job_id(self):
        code, out, _ = self.run_cli("run", "--dir", str(self.work), "--prompt", "x", "--no-wait")
        self.assertEqual(code, job.EXIT_OK)
        self.assertTrue((self.box / "pending" / f"{out.strip()}.md").exists())

    def test_status_counts(self):
        self.run_cli("run", "--dir", str(self.work), "--prompt", "x", "--no-wait")
        code, out, _ = self.run_cli("system", "jobs", "show", "--dir", str(self.work))
        self.assertEqual(code, job.EXIT_OK)
        self.assertIn("pending: 1", out)
        self.assertIn("results: 0", out)


class ExportResultsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.hub = Path(tmp.name)
        self.box = job.box_of(self.hub)
        job.ensure_box(self.box)
        self.ledger = self.hub / "submitted.json"
        self.outbox = self.hub / "outbox"
        self.result = self.outbox / "request-1.result.json"
        self.export_ledger = self.box / "exported-results.json"
        self.write_ledger({"request-1": {"dir": str(self.hub), "job": "job-1"}})

    def write_ledger(self, data):
        self.ledger.write_text(json.dumps(data), encoding="utf-8")

    def write_result(self):
        (self.box / "results" / "job-1.md").write_text("status: ok\n\n報告\n", encoding="utf-8")

    def run_export(self, *options):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = __import__("goalie").main(["system", "jobs", "export", "--dir", str(self.hub), "--outbox", str(self.outbox),
                             "--ledger", str(self.ledger), *options])
        return code, json.loads(out.getvalue()), err.getvalue()

    def test_pending_then_export(self):
        self.assertEqual(self.run_export(), (0, {"exported": [], "skipped": [],
                                                 "pending": ["request-1"], "conflicts": []}, ""))
        self.assertFalse(self.result.exists())
        self.write_result()
        code, summary, _ = self.run_export()
        self.assertEqual((code, summary["exported"]), (0, ["request-1"]))
        content = json.loads(self.result.read_text(encoding="utf-8"))
        timestamp = content["exported_at"]
        self.assertTrue(timestamp.endswith("+00:00"))
        self.assertEqual(content, {"request_id": "request-1", "job_id": "job-1", "status": "ok",
                                   "report": "報告", "exported_at": timestamp})
        self.assertEqual(json.loads(self.export_ledger.read_text(encoding="utf-8")),
                         {"request-1": {"job_id": "job-1", "status": "ok",
                                        "path": str(self.result.resolve()), "exported_at": timestamp}})

    def test_original_request_is_copied_and_older_results_stay_valid(self):
        entry = {"dir": str(self.hub), "job": "job-1"}
        request = {"request_id": "request-1", "message_id": "1", "text": "直して", "flow": {"extra": ["値"]}}
        self.write_result()
        self.assertEqual(self.run_export()[0], 0)
        self.assertNotIn("request", json.loads(self.result.read_text(encoding="utf-8")))
        self.write_ledger({"request-1": {**entry, "request": request}})
        self.assertEqual(self.run_export()[1]["skipped"], ["request-1"])
        self.result.unlink()
        self.assertEqual(self.run_export()[1]["exported"], ["request-1"])
        self.assertEqual(json.loads(self.result.read_text(encoding="utf-8"))["request"], request)
        self.assertEqual(self.run_export()[1]["skipped"], ["request-1"])
        self.write_ledger({"request-1": {**entry, "request": "壊れた控え"}})
        self.assertEqual(self.run_export()[0], job.EXIT_USAGE)

    def test_non_utf8_result_does_not_block_the_next_request(self):
        self.write_ledger({"broken": {"job": "job-broken"}, "request-1": {"job": "job-1"}})
        source = self.box / "results" / "job-broken.md"
        corrupt = "status: ok\n\n作業完了\n".encode("cp932")
        source.write_bytes(corrupt)
        self.write_result()

        code, summary, _ = self.run_export()
        self.assertEqual(code, job.EXIT_FAILED)
        self.assertEqual(summary["conflicts"], ["broken"])
        self.assertEqual(summary["exported"], ["request-1"])
        self.assertFalse((self.outbox / "broken.result.json").exists())
        self.assertEqual(source.read_bytes(), corrupt)
        self.assertEqual(json.loads(self.result.read_text(encoding="utf-8"))["report"], "報告")
        self.assertEqual(set(json.loads(self.export_ledger.read_text(encoding="utf-8"))), {"request-1"})

        source.write_text("status: ok\n\n作業完了\n", encoding="utf-8")
        code, summary, _ = self.run_export()
        self.assertEqual((code, summary["exported"], summary["skipped"]), (0, ["broken"], ["request-1"]))

    def test_idempotence_and_ledger_repair(self):
        self.write_result()
        self.assertEqual(self.run_export()[0], 0)
        original = self.result.read_bytes(), self.result.stat().st_mtime_ns
        self.export_ledger.unlink()
        code, summary, _ = self.run_export()
        self.assertEqual((code, summary["skipped"]), (0, ["request-1"]))
        self.assertEqual((self.result.read_bytes(), self.result.stat().st_mtime_ns), original)
        self.assertTrue(self.export_ledger.exists())

    def test_request_id_with_trailing_dot_can_be_exported(self):
        request_id = "request-1."
        self.write_ledger({request_id: {"job": "job-1"}})
        self.write_result()
        code, summary, _ = self.run_export()
        self.assertEqual((code, summary["exported"]), (0, [request_id]))
        result = self.outbox / f"{request_id}.result.json"
        self.assertEqual(json.loads(result.read_text(encoding="utf-8"))["request_id"], request_id)

    def test_deleted_outbox_file_is_recreated(self):
        self.write_result()
        self.assertEqual(self.run_export()[0], 0)
        self.result.unlink()
        code, summary, _ = self.run_export()
        self.assertEqual((code, summary["exported"]), (0, ["request-1"]))
        self.assertTrue(self.result.exists())

    def test_conflict_preserves_existing_file(self):
        self.write_result()
        self.outbox.mkdir()
        for content in ("bad JSON", '{"request_id":"request-1","job_id":"job-1","status":"ok","report":"different"}'):
            with self.subTest(content=content):
                self.result.write_text(content, encoding="utf-8")
                code, summary, _ = self.run_export()
                self.assertEqual((code, summary["conflicts"]), (1, ["request-1"]))
                self.assertEqual(self.result.read_text(encoding="utf-8"), content)
                self.assertFalse(self.export_ledger.exists())

    def test_invalid_ledger_is_rejected_before_export(self):
        self.write_result()
        first = {"request-1": {"job": "job-1"}}
        for content in ("bad JSON", "[]", json.dumps({**first, "missing-job": {}}),
                        json.dumps({**first, "../unsafe": {"job": "job-1"}}),
                        json.dumps({**first, "CON.file": {"job": "job-1"}}),
                        json.dumps({**first, "unsafe-job": {"job": "../job"}})):
            with self.subTest(content=content):
                self.ledger.write_text(content, encoding="utf-8")
                code, summary, stderr = self.run_export()
                self.assertEqual((code, summary["exported"]), (2, []))
                self.assertTrue(stderr)
                self.assertFalse(self.outbox.exists())
                self.assertFalse(self.export_ledger.exists())

    def test_mismatched_teams_thread_is_not_exported(self):
        self.write_result()
        self.write_ledger({"request-1": {"job": "job-1", "message_id": "first",
                                        "teams": {"team_id": "team", "channel_id": "channel", "message_id": "second"}}})
        self.assertEqual(self.run_export()[0], job.EXIT_USAGE)
        self.assertFalse(self.result.exists())

    def test_ledger_read_errors_are_io_failures(self):
        self.write_result()
        for path in (self.ledger, self.export_ledger):
            with self.subTest(path=path):
                original = path.read_bytes() if path.exists() else None
                path.unlink(missing_ok=True)
                path.mkdir()
                try:
                    code, summary, stderr = self.run_export()
                    self.assertEqual((code, summary["exported"]), (1, []))
                    self.assertIn("入出力", stderr)
                    self.assertFalse(self.outbox.exists())
                finally:
                    path.rmdir()
                    if original is not None:
                        path.write_bytes(original)

    def test_invalid_export_ledger_is_rejected_before_export(self):
        self.write_result()
        for content in ("bad JSON", "[]", '{"request-1": []}'):
            with self.subTest(content=content):
                self.export_ledger.write_text(content, encoding="utf-8")
                code, summary, stderr = self.run_export()
                self.assertEqual((code, summary["exported"]), (2, []))
                self.assertIn("台帳", stderr)
                self.assertFalse(self.outbox.exists())
                self.assertEqual(self.export_ledger.read_text(encoding="utf-8"), content)

    def test_other_hub_is_skipped_and_missing_dir_is_eligible(self):
        self.write_ledger({"request-1": {"job": "job-1"},
                           "elsewhere": {"dir": str(self.hub / "other"), "job": "job-1"}})
        self.write_result()
        code, summary, _ = self.run_export()
        self.assertEqual((code, summary["exported"], summary["skipped"]), (0, ["request-1"], ["elsewhere"]))

    def test_custom_box_and_export_ledger(self):
        custom_box = self.hub / "custom-box"
        custom_ledger = self.hub / "state" / "exports.json"
        job.ensure_box(custom_box)
        (custom_box / "results" / "job-1.md").write_text("status: failed\n\n理由\n", encoding="utf-8")
        code, summary, _ = self.run_export("--box", str(custom_box), "--export-ledger", str(custom_ledger))
        self.assertEqual((code, summary["exported"]), (0, ["request-1"]))
        entry = json.loads(custom_ledger.read_text(encoding="utf-8"))["request-1"]
        self.assertEqual(entry["status"], "failed")
        self.assertFalse(self.export_ledger.exists())
        self.assertFalse((custom_box / "exported-results.json").exists())

    def test_goalie_entry_point_reports_lock_contention(self):
        self.write_result()
        with job.result_export_lock(self.box / "tmp" / "export-results.lock"):
            result = subprocess.run(
                [sys.executable, str(SCRIPT.with_name("goalie.py")), "system", "jobs", "export",
                 "--dir", str(self.hub), "--outbox", str(self.outbox), "--ledger", str(self.ledger)],
                capture_output=True, text=True, encoding="utf-8", check=False,
            )
        self.assertEqual(result.returncode, 1)
        self.assertIn("ロック", result.stderr)
        self.assertEqual(json.loads(result.stdout)["exported"], [])
        self.assertFalse(self.result.exists())


class ExportArtifactsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.hub = Path(tmp.name).resolve()
        self.box = job.box_of(self.hub)
        job.ensure_box(self.box)
        self.root = self.hub / "artifacts"
        self.root.mkdir()
        self.outbox = self.hub / "outbox"
        self.result = self.outbox / "request-1.result.json"
        self.destination = self.outbox / "request-1.artifacts"
        self.ledger = self.hub / "submitted.json"
        self.ledger.write_text('{"request-1": {"job": "job-1"}}', encoding="utf-8")
        self.export_ledger = self.box / "exported-results.json"
        self.manifest = job.artifact_manifest(self.box, "job-1")
        (self.box / "results" / "job-1.md").write_text("status: ok\n\n報告\n", encoding="utf-8")

    def artifact(self, name, content=b"report"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def declare(self, *paths):
        self.manifest.write_text(json.dumps({"version": 1, "job_id": "job-1",
                                             "artifacts": [str(path) for path in paths]}), encoding="utf-8")

    def export(self, expected, *root_args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = __import__("goalie").main(["system", "jobs", "export", "--dir", str(self.hub), "--outbox", str(self.outbox),
                             "--ledger", str(self.ledger), *root_args])
        summary = json.loads(out.getvalue())
        self.assertEqual(code, {"exported": 0, "skipped": 0, "conflicts": 1}.get(expected, 2), err.getvalue())
        if expected is not None:
            self.assertIn("request-1", summary[expected])
        return summary

    def export_with_root(self, expected):
        return self.export(expected, "--artifact-root", str(self.root))

    def test_export_metadata_skip_and_repair(self):
        report = self.artifact("reports/final.docx")
        self.declare(report)
        self.export_with_root("exported")
        copy = self.destination / "reports/final.docx"
        self.assertEqual(copy.read_bytes(), b"report")
        metadata = [{"name": "reports/final.docx", "path": "request-1.artifacts/reports/final.docx",
                     "size": 6, "sha256": hashlib.sha256(b"report").hexdigest()}]
        original = self.result.read_bytes()
        self.assertEqual(json.loads(original)["artifacts"], metadata)
        timestamp = copy.stat().st_mtime_ns
        self.export_ledger.unlink()
        self.export_with_root("skipped")
        self.assertEqual(copy.stat().st_mtime_ns, timestamp)
        self.assertEqual(json.loads(self.export_ledger.read_bytes())["request-1"]["artifacts"], metadata)
        copy.unlink()
        self.export_with_root("exported")
        self.assertEqual(copy.read_bytes(), b"report")
        self.assertEqual(self.result.read_bytes(), original)
        copy.write_bytes(b"edited")
        self.export_with_root("conflicts")
        self.assertEqual(copy.read_bytes(), b"edited")
        copy.unlink()
        report.write_bytes(b"edited")
        self.export_with_root("conflicts")
        self.assertFalse(copy.exists())
        self.assertEqual(self.result.read_bytes(), original)

    def test_partial_copy_retried_after_conflict(self):
        self.declare(self.artifact("first"), self.artifact("second"))
        self.destination.mkdir(parents=True)
        second = self.destination / "second"
        second.mkdir()
        self.export_with_root("conflicts")
        first = self.destination / "first"
        self.assertEqual(first.read_bytes(), b"report")
        timestamp = first.stat().st_mtime_ns
        self.assertFalse(self.result.exists())
        self.assertFalse(self.export_ledger.exists())
        second.rmdir()
        self.export_with_root("exported")
        self.assertEqual(first.stat().st_mtime_ns, timestamp)
        self.assertEqual(second.read_bytes(), b"report")

    def test_concurrent_destination_creation_preserves_the_other_file(self):
        self.declare(self.artifact("report"))
        publish = job.publish_new_file

        def create_before_publish(temporary, destination):
            destination.write_bytes(b"edited")
            publish(temporary, destination)

        with patch.object(job, "publish_new_file", side_effect=create_before_publish):
            self.export_with_root("conflicts")
        self.assertEqual(list(self.destination.iterdir()), [self.destination / "report"])
        self.assertEqual((self.destination / "report").read_bytes(), b"edited")
        self.assertFalse(self.result.exists())

    def test_root_required_and_validated(self):
        report = self.artifact("report")
        self.declare(report)
        self.export("conflicts")
        for root in ("", str(report), str(self.root / "missing")):
            self.export(None, "--artifact-root", root)
        self.assertFalse(self.result.exists())
        self.export_with_root("exported")
        original = self.result.read_bytes()
        self.export("conflicts")
        self.assertEqual(self.result.read_bytes(), original)

    def test_invalid_manifests_conflict_and_other_jobs_continue(self):
        report = self.artifact("report")
        self.ledger.write_text('{"request-1": {"job": "job-1"}, "other": {"job": "job-2"}}', encoding="utf-8")
        (self.box / "results" / "job-2.md").write_text("status: ok\n", encoding="utf-8")
        valid = {"version": 1, "job_id": "job-1", "artifacts": [str(report)]}
        for manifest in ("[]", "{", '{"version":1,"version":1}', json.dumps({**valid, "version": True}),
                         json.dumps({**valid, "version": 2}), json.dumps({**valid, "job_id": "job-2"}),
                         json.dumps({**valid, "artifacts": str(report)}),
                         json.dumps({**valid, "artifacts": [str(report)] * 2}),
                         json.dumps({**valid, "artifacts": [str(report)] * 21}),
                         json.dumps({**valid, "artifacts": ["/" + "a" * job.ARTIFACT_PATH_LENGTH]}),
                         json.dumps({**valid, "artifacts": ["relative"]}),
                         json.dumps({**valid, "artifacts": []}),
                         json.dumps({**valid, "version": float("nan")}),
                         json.dumps(valid).replace('"version": 1', '"version": 1e999')):
            with self.subTest(manifest=manifest[:100]):
                self.manifest.write_text(manifest, encoding="utf-8")
                summary = self.export_with_root("conflicts")
                self.assertTrue("other" in summary["exported"] or "other" in summary["skipped"])
                self.assertFalse(self.result.exists())

    def test_invalid_source_paths(self):
        outside = self.hub / "outside"
        outside.touch()
        report = self.artifact("report")
        for raw in (outside, self.root, self.root / "missing", f"{self.root}/./report",
                    f"{self.root}/sub/../report", f"{self.root}//report", f"{self.root}/NUL.txt",
                    f"{self.root}/report.", f"{self.root}/report "):
            with self.subTest(raw=raw):
                self.declare(raw)
                self.export_with_root("conflicts")
        self.declare(report, self.artifact("Report"))
        self.export_with_root("conflicts")
        self.assertFalse(self.result.exists())

    def test_source_and_destination_links_are_rejected(self):
        report = self.artifact("reports/final")
        alias = self.root / "alias"
        try:
            alias.symlink_to(report.parent, target_is_directory=True)
        except (OSError, NotImplementedError) as error:
            self.skipTest(str(error))
        leaf = self.root / "leaf"
        leaf.symlink_to(report)
        for path in (alias / report.name, leaf):
            self.declare(path)
            self.export_with_root("conflicts")
        self.export(None, "--artifact-root", str(alias))
        self.declare(report)
        self.outbox.symlink_to(report.parent, target_is_directory=True)
        self.export_with_root("conflicts")
        self.assertFalse((report.parent / self.destination.name).exists())
        self.outbox.unlink()
        self.destination.parent.mkdir()
        self.destination.symlink_to(report.parent, target_is_directory=True)
        self.export_with_root("conflicts")
        self.assertFalse((report.parent / "reports").exists())
        self.destination.unlink()
        self.destination.mkdir()
        (self.destination / "reports").touch()
        self.export_with_root("conflicts")
        (self.destination / "reports").unlink()
        (self.destination / "reports").mkdir()
        (self.destination / "reports/final").symlink_to(report)
        self.export_with_root("conflicts")
        self.assertFalse(self.result.exists())
        self.assertEqual(report.read_bytes(), b"report")

    def test_source_replacement_after_validation_is_rejected(self):
        report = self.artifact("report")
        self.declare(report)
        copy = job.copy_artifact

        def replace_source(*args):
            report.rename(self.hub / "original")
            report.write_bytes(b"replacement")
            return copy(*args)

        with patch.object(job, "copy_artifact", side_effect=replace_source):
            self.export_with_root("conflicts")
        self.assertFalse(self.result.exists())
        self.assertFalse((self.destination / "report").exists())

    @unittest.skipUnless(os.name == "posix", "POSIX のリンクを検証する")
    def test_source_symlink_swap_after_validation_is_rejected(self):
        copy = job.copy_artifact
        for directory in (False, True):
            with self.subTest(directory=directory):
                report = self.artifact("nested/report" if directory else "report")
                self.declare(report)
                source = report.parent if directory else report
                outside = self.hub / ("outside-dir" if directory else "outside-file")

                def replace_source(*args):
                    # 同じ inode へリンクしても、ルート外への経路は拒否する。
                    source.rename(outside)
                    source.symlink_to(outside, target_is_directory=directory)
                    return copy(*args)

                with patch.object(job, "copy_artifact", side_effect=replace_source):
                    with patch.object(job, "artifact_digest", wraps=job.artifact_digest) as digest:
                        self.export_with_root("conflicts")
                digest.assert_not_called()
                self.assertFalse(self.result.exists())
                self.assertFalse((self.destination / report.relative_to(self.root)).exists())

    def test_file_and_total_size_limits(self):
        self.declare(self.artifact("one", b"x" * 6), self.artifact("two", b"x" * 6))
        with patch.object(job, "ARTIFACT_FILE_BYTES", 5):
            self.export_with_root("conflicts")
        with patch.object(job, "ARTIFACT_FILE_BYTES", 6), patch.object(job, "ARTIFACT_TOTAL_BYTES", 11):
            self.export_with_root("conflicts")
        self.assertFalse(self.outbox.exists())


if __name__ == "__main__":
    unittest.main()
