"""集約マークダウンの解析結果の控え。全件を読んだときと同じ結果になり、変わったファイルだけを開くことを確かめる。"""
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import posts
from posts_fixtures import configure, post_file, thread_file


class PostsCacheTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.cache = self.base / "local-cache"
        patcher = patch.object(posts, "_cache_dir", lambda: self.cache)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.hub, self.public, self.private = (self.base / name for name in ("hub", "shared", "closed"))
        self.public.mkdir()
        self.private.mkdir()
        configure(self.hub, [self.public], [self.private])
        thread_file(self.public, "a/thread.md", [dict(id="1", posted_at="2026-12-19T09:00:00+09:00", author="田中", body="議題"),
                                                 dict(id="2", posted_at="2026-12-19T09:05:00+09:00", author="佐藤", body="返信")])
        self.single = post_file(self.public, "b.md", id="3", title="件名", body="共有の本文", updated_at="2026-12-19T09:00:00+09:00")
        post_file(self.private, "c.md", id="4", body="非共有の本文", visibility="private")
        self.age()

    def age(self, seconds=60):
        """書かれてから間があるファイルにする（直後のファイルは控えないため）。"""
        self.clock = getattr(self, "clock", time.time() - 3600) + seconds
        for root in (self.public, self.private):
            for path in root.rglob("*.md"):
                if time.time() - path.stat().st_mtime < 5:
                    os.utime(path, (self.clock, self.clock))

    def load(self):
        """(投稿, 警告, 開いたファイル名)。"""
        opened = []
        read = posts._read_file

        def spy(path, *args):
            opened.append(path.name)
            return read(path, *args)

        with patch.object(posts, "_read_file", spy):
            items, warnings = posts.load(self.hub)
        return items, warnings, sorted(opened)

    def full(self):
        """控えを使わずに読んだ結果。"""
        with patch.object(posts, "_cache_dir", lambda: self.base / "empty-cache"):
            items, warnings = posts.load(self.hub)
        for path in (self.base / "empty-cache").glob("*.db"):
            path.unlink()
        return items, warnings

    def assert_same_as_full(self, opened):
        items, warnings, seen = self.load()
        self.assertEqual((items, warnings), self.full())
        self.assertEqual(seen, opened)
        return items

    def test_only_changed_files_are_opened(self):
        self.assertEqual(self.load()[2], ["b.md", "c.md", "thread.md"])
        self.assertEqual(len(self.assert_same_as_full([])), 4)
        post_file(self.public, "b.md", id="3", body="直した本文")
        self.age()
        items = self.assert_same_as_full(["b.md"])
        self.assertIn("直した本文", {item["body"] for item in items})
        self.assert_same_as_full([])
        post_file(self.public, "new.md", id="5", body="追加")
        self.age()
        self.assert_same_as_full(["new.md"])
        self.single.unlink()
        self.assertNotIn("teams:general:3", {item["identity"] for item in self.assert_same_as_full([])})

    def test_no_body_is_left_after_the_source_disappears(self):
        self.load()
        [database] = self.cache.glob("*.db")
        secret = "非共有の本文".encode()
        self.assertIn(secret, database.read_bytes())
        (self.private / "c.md").unlink()
        self.load()
        self.assertNotIn(secret, database.read_bytes())
        self.assertFalse(database.is_relative_to(self.hub))
        configure(self.hub)
        self.load()
        self.assertFalse(database.exists())

    @unittest.skipIf(os.name == "nt", "POSIX の権限")
    def test_cache_is_readable_only_by_the_owner(self):
        self.load()
        [database] = self.cache.glob("*.db")
        self.assertEqual(database.stat().st_mode & 0o077, 0)

    def test_visibility_and_marks_are_decided_every_time(self):
        self.load()
        # 同じ投稿の非共有のコピーが別のファイルに現れたら、控えにある共有側も非共有になる。
        post_file(self.private, "copy.md", id="3", title="件名", body="共有の本文", visibility="private", updated_at="2026-12-19T09:00:00+09:00")
        self.age()
        items = self.assert_same_as_full(["copy.md"])
        self.assertEqual({i["identity"]: i["visibility"] for i in items}["teams:general:3"], "private")
        (self.private / "copy.md").unlink()
        items = self.assert_same_as_full([])   # 一度非共有になった投稿は、控えの「共有」に戻らない
        self.assertEqual({i["identity"]: i["visibility"] for i in items}["teams:general:3"], "private")

    def test_shared_ceiling_change_discards_everything(self):
        self.load()
        configure(self.hub, [self.public], [self.private], sources={"teams": "private"})
        items = self.assert_same_as_full(["b.md", "c.md", "thread.md"])
        self.assertEqual([item["identity"] for item in items], ["teams:general:4"])
        configure(self.hub, [self.public], [self.private], sources={})
        self.assert_same_as_full(["b.md", "c.md", "thread.md"])
        self.assert_same_as_full([])

    def test_parser_change_discards_everything(self):
        self.load()
        with patch.object(posts, "__file__", __file__):   # posts.py の中身が変わったのと同じ
            self.assertEqual(len(self.load()[2]), 3)

    def test_warnings_survive(self):
        post_file(self.public, "wrong.md", id="9", visibility="private")
        (self.public / "broken.md").write_bytes(b"---\nid: \xff\n---\n")
        thread_file(self.public, "count.md", [dict(id="7", posted_at="x", author="a", body="b")], count=5)
        post_file(self.public, "conflict.md", id="3", body="食い違う本文", updated_at="2026-12-19T09:00:00+09:00")
        post_file(self.public, "conflict2.md", id="3", body="別の本文", updated_at="2026-12-19T09:00:00+09:00")
        self.age()
        self.load()
        self.assert_same_as_full([])
        self.assertTrue({"misplaced", "encoding", "count"} <= {w["kind"] for w in self.load()[1]})

    def test_recent_or_unreadable_files_are_not_remembered(self):
        post_file(self.public, "b.md", id="3", body="書いた直後")
        self.load()
        self.assertEqual(self.load()[2], ["b.md"])
        self.age()
        self.load()
        os.utime(self.single, (self.clock + 9, self.clock + 9))
        real = Path.open

        def locked(path, *args, **kwargs):
            if path.name == "b.md":
                raise PermissionError("使用中")
            return real(path, *args, **kwargs)

        with patch.object(Path, "open", locked):
            self.assertIn("encoding", {w["kind"] for w in self.load()[1]})
        self.assertEqual(self.load()[2], ["b.md"])
        self.assert_same_as_full([])

    def test_unchanged_files_are_reread_within_a_day(self):
        self.load()
        now = time.time()
        with patch.object(posts.time, "time", lambda: now + posts.CACHE_REREAD):
            self.assertEqual(len(self.load()[2]), 3)
        with patch.object(posts.time, "time", lambda: now - 10):   # 時計が戻った
            self.assertEqual(len(self.load()[2]), 3)

    def test_broken_or_busy_cache_falls_back_to_full_read(self):
        self.load()
        [database] = self.cache.glob("*.db")
        blocker = sqlite3.connect(str(database))
        blocker.execute("BEGIN EXCLUSIVE")
        connect = sqlite3.connect
        with patch.object(posts.sqlite3, "connect", lambda path, timeout: connect(path, timeout=0)):
            self.assert_same_as_full(["b.md", "c.md", "thread.md"])
        blocker.rollback()
        blocker.close()
        self.assert_same_as_full([])
        database.write_bytes(b"broken" * 200)
        self.assert_same_as_full(["b.md", "c.md", "thread.md"])
        self.assert_same_as_full([])

    def test_abandoned_caches_are_removed(self):
        self.cache.mkdir()
        old = self.cache / "old.db"
        old.write_bytes(b"")
        os.utime(old, (1, 1))
        self.load()
        self.assertFalse(old.exists())

    def test_links_are_not_followed(self):
        outside = self.base / "outside"
        outside.mkdir()
        post_file(outside, "x.md", id="8")
        try:
            (self.public / "folder").symlink_to(outside, target_is_directory=True)
            (self.public / "x.md").symlink_to(outside / "x.md")
        except OSError:
            self.skipTest("リンクを作れない")
        self.assertEqual([path.name for path in posts._files(self.public)], ["b.md", "thread.md"])

    @unittest.skipUnless(os.name == "nt", "ジャンクションは Windows だけ")
    def test_junctions_do_not_leave_the_root_or_loop(self):
        import _winapi
        outside = self.base / "outside"
        outside.mkdir()
        post_file(outside, "x.md", id="8")
        _winapi.CreateJunction(str(outside), str(self.public / "out"))
        _winapi.CreateJunction(str(self.public), str(self.public / "loop"))
        self.assertEqual([path.name for path in posts._files(self.public)], ["b.md", "thread.md"])


if __name__ == "__main__":
    unittest.main()
