import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from notify_ledger import NotifyLedger, backlog_status, fingerprint

BASE = ("通知先", "42", "重要度")
KEY = (*BASE, "v1")
DAY = 86400


class LedgerTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "送信 台帳.sqlite"
        self.ledger = NotifyLedger(self.path)
        self.addCleanup(self.ledger.close)

    def count(self):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("SELECT count(*) FROM notifications").fetchone()[0]

    def test_register(self):
        self.assertTrue(self.ledger.register(*KEY, now=0)["created"])
        existing = self.ledger.register(*KEY, now=100)
        self.assertFalse(existing["created"])
        self.assertEqual(existing["state"], "pending")
        self.assertEqual(existing["registered_at"], 0)
        self.assertEqual(self.count(), 1)

    def test_new_version(self):
        self.ledger.register(*KEY)
        self.assertTrue(self.ledger.register(*BASE, "v2")["created"])
        self.assertEqual(self.count(), 2)

    def test_parallel_and_reopen(self):
        self.ledger.close()
        barrier = Barrier(8)

        def register(_):
            with closing(NotifyLedger(self.path)) as ledger:
                barrier.wait(timeout=10)
                return ledger.register(*KEY)["created"]

        with ThreadPoolExecutor(8) as pool:
            self.assertEqual(sum(pool.map(register, range(8))), 1)
        with closing(NotifyLedger(self.path)) as ledger:
            self.assertFalse(ledger.register(*KEY)["created"])
        self.assertEqual(self.count(), 1)

    def test_unknown_then_confirmed(self):
        ledger = self.ledger
        ledger.register(*KEY, now=0)
        ledger.mark_unknown(*KEY)
        self.assertEqual(ledger.check(*KEY, now=1), "needs_reconciliation")
        existing = ledger.register(*KEY)
        self.assertFalse(existing["created"])
        self.assertEqual(existing["state"], "unknown")
        ledger.mark_sent(*KEY, "投稿1", now=2)
        with closing(NotifyLedger(self.path)) as reopened:
            self.assertEqual(reopened.check(*KEY), "sent")
            self.assertEqual(reopened.register(*KEY)["post_id"], "投稿1")
            self.assertEqual(reopened.mark_sent(*KEY, "投稿1")["confirmed_at"], 2)
            with self.assertRaises(ValueError):
                reopened.mark_discarded(*KEY)

    def test_cleanup(self):
        ledger = self.ledger
        for version in ("p", "u", "s", "d", "recent"):
            ledger.register(*BASE, version, now=0)
        ledger.mark_unknown(*BASE, "u")
        ledger.mark_sent(*BASE, "s", "1", now=10)
        ledger.mark_discarded(*BASE, "d", now=10)
        ledger.mark_sent(*BASE, "recent", "2", now=11)
        self.assertEqual(ledger.cleanup(now=14 * DAY + 9), 0)
        self.assertEqual(ledger.check(*BASE, "d"), "discarded")
        self.assertEqual(ledger.cleanup(now=14 * DAY + 10), 2)
        for version in ("p", "u"):
            self.assertEqual(ledger.check(*BASE, version, now=15 * DAY), "needs_reconciliation")
        self.assertEqual(ledger.check(*BASE, "recent"), "sent")
        self.assertEqual(self.count(), 3)

    def test_nonfinite_times(self):
        self.ledger.register(*KEY, now=0)
        for value in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.ledger.check(*KEY, now=value)
                with self.assertRaises(ValueError):
                    NotifyLedger(self.path, retention_days=value)
                with self.assertRaises(ValueError):
                    self.ledger.cleanup(now=value)

    def test_expiry(self):
        with closing(NotifyLedger(self.path, retention_days=1)) as ledger:
            ledger.register(*KEY, now=0)
            self.assertEqual(ledger.check(*KEY, now=DAY - 1), "send")
            ledger.register(*KEY, now=DAY)
            self.assertEqual(ledger.check(*KEY, now=DAY), "needs_reconciliation")

    def test_observations(self):
        def select(data):
            return {k: v for k, v in data.items() if k != "fetched_at"}

        a = select(dict(level="A", id=42, fetched_at=1))
        again = select(dict(id=42, fetched_at=2, level="A"))
        self.assertEqual(fingerprint(a), fingerprint(again))
        for fields, expected, created in [(a, 1, True), (again, 1, False),
                                          (dict(a, level="B"), 2, True), (a, 3, True)]:
            with closing(NotifyLedger(self.path)) as ledger:
                version = ledger.observe(*BASE, fields)
                self.assertEqual(version, f"seq:{expected}")
                self.assertEqual(ledger.register(*BASE, version)["created"], created)
        self.assertEqual(self.count(), 3)
        self.assertEqual(self.ledger.observe("other", *BASE[1:], a), "seq:1")

    def test_status_rejects_invalid_times_even_among_valid_rows(self):
        self.ledger.register(*BASE, "ok", now=0)
        self.ledger.register(*BASE, "bad", now=1)
        for value in ("broken", float("inf"), -float("inf")):
            with self.subTest(value=value):
                with self.ledger.db as db:
                    db.execute("UPDATE notifications SET registered_at=? WHERE version='bad'", (value,))
                with self.assertRaisesRegex(ValueError, "invalid registered_at"):
                    backlog_status(self.path, now=DAY)
                with self.assertRaisesRegex(ValueError, "invalid registered_at"):
                    backlog_status(self.path, now=DAY, group_by="destination")

    def test_backlog_status_counts_and_expiry_boundary(self):
        ledger = self.ledger
        for version, at in (("old", 10), ("new", DAY), ("unknown", 0), ("sent", 0), ("discarded", 0)):
            ledger.register(*BASE, version, now=at)
        ledger.mark_unknown(*BASE, "unknown")
        ledger.mark_sent(*BASE, "sent", "private-id", now=15)
        ledger.mark_discarded(*BASE, "discarded", now=20)

        self.assertEqual(backlog_status(self.path, retention_days=1, now=DAY + 9)["expired_pending"], 0)
        self.assertEqual(backlog_status(self.path, retention_days=1, now=DAY + 10), {
            "pending": 2, "unknown": 1, "expired_pending": 1,
            "needs_reconciliation": 2, "oldest_unresolved_age_seconds": DAY + 10,
        })
        self.assertEqual(ledger.register(*BASE, "old")["state"], "pending")
        self.assertEqual(ledger.register(*BASE, "unknown")["state"], "unknown")
        self.assertEqual(self.count(), 5)

    def test_backlog_status_groups(self):
        ledger = self.ledger
        done = ("closed", "42", "resolved")
        ledger.register(*done, "sent", now=0)
        ledger.mark_sent(*done, "sent", "private-post", now=1)
        ledger.register(*done, "discarded", now=0)
        ledger.mark_discarded(*done, "discarded", now=1)
        self.assertEqual(backlog_status(self.path, group_by="rule")["groups"], [])

        ledger.register(*BASE, "old", now=10)
        ledger.register(BASE[0], "42", "other", "new", now=DAY)
        unknown = ("alpha", "42", BASE[2], "unknown")
        ledger.register(*unknown, now=20)
        ledger.mark_unknown(*unknown)
        totals = backlog_status(self.path, 1, now=DAY + 10, group_by=None)
        self.assertNotIn("groups", totals)
        for field, expected in (
            ("destination", [("alpha", 0, 1, 0, DAY - 10), (BASE[0], 2, 0, 1, DAY)]),
            ("rule", [("other", 1, 0, 0, 10), (BASE[2], 1, 1, 1, DAY)]),
        ):
            with self.subTest(group_by=field):
                result = backlog_status(self.path, 1, now=DAY + 10, group_by=field)
                groups = result.pop("groups")
                self.assertEqual(result, totals)
                self.assertEqual(groups, [
                    {field: name, "pending": pending, "unknown": unknown_count,
                     "expired_pending": expired, "needs_reconciliation": unknown_count + expired,
                     "oldest_unresolved_age_seconds": age}
                    for name, pending, unknown_count, expired, age in expected
                ])
                for key in ("pending", "unknown", "expired_pending", "needs_reconciliation"):
                    self.assertEqual(sum(group[key] for group in groups), totals[key])

    def test_grouped_status_rejects_blob_names(self):
        self.ledger.register(b"dest", "42", b"rule", "v1")
        for field in ("destination", "rule"):
            with self.subTest(group_by=field):
                result = subprocess.run(
                    [sys.executable, str(ROOT / "notify_ledger.py"), "--db", str(self.path),
                     "status", "--group-by", field],
                    capture_output=True, encoding="utf-8",
                )
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(f"invalid {field}", json.loads(result.stdout)["error"])

    def test_backlog_status_validates_group_before_opening_db(self):
        missing = self.path.with_name("missing.sqlite")
        with self.assertRaises(ValueError):
            backlog_status(missing, group_by="target_id")
        self.assertFalse(missing.exists())

    def test_status_hides_path_and_sqlite_error_details(self):
        self.ledger.register(*KEY)
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("UPDATE notifications SET destination=CAST(x'736563726574ff' AS TEXT)")
        for path in (self.path, self.path.with_name("secret" * 100)):
            with self.subTest(path=path):
                result = subprocess.run(
                    [sys.executable, str(ROOT / "notify_ledger.py"), "--db", str(path),
                     "status", "--group-by", "destination"], check=False, capture_output=True, encoding="utf-8",
                )
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("error", json.loads(result.stdout))
                self.assertNotIn("secret", result.stdout + result.stderr)

    def test_cli_status_explains_wrong_db_path(self):
        self.ledger.close()
        directory = self.path.with_name("folder")
        directory.mkdir()
        text = self.path.with_name("notes.txt")
        text.write_text("not sqlite\n" * 20, encoding="utf-8")
        other = self.path.with_name("other.sqlite")
        with closing(sqlite3.connect(other)) as conn:
            conn.execute("CREATE TABLE things (id INTEGER)")
        missing = self.path.with_name("missing.sqlite")
        cases = ((missing, "ledger database not found"), (directory, "ledger path is not a file"),
                 (text, "not a notify-ledger database"), (other, "not a notify-ledger database"))
        for path, message in cases:
            with self.subTest(path=path.name):
                result = subprocess.run(
                    [sys.executable, str(ROOT / "notify_ledger.py"), "--db", str(path), "status"],
                    capture_output=True, encoding="utf-8",
                )
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(json.loads(result.stdout), {"error": message})
        self.assertFalse(missing.exists())
        self.assertEqual(text.read_text(encoding="utf-8"), "not sqlite\n" * 20)

    def test_cli_status_does_not_create_db_or_return_identifiers(self):
        self.ledger.close()

        def status(path, *options):
            return subprocess.run(
                [sys.executable, str(ROOT / "notify_ledger.py"), "--db", str(path), "status", *options],
                capture_output=True, encoding="utf-8",
            )

        empty = status(self.path)
        self.assertEqual(empty.returncode, 0, empty.stderr)
        self.assertEqual(json.loads(empty.stdout), {
            "pending": 0, "unknown": 0, "expired_pending": 0,
            "needs_reconciliation": 0, "oldest_unresolved_age_seconds": None,
        })
        missing_path = self.path.with_name("missing.sqlite")
        missing = status(missing_path)
        self.assertEqual(missing.returncode, 2, missing.stderr)
        self.assertIn("error", json.loads(missing.stdout))
        self.assertFalse(missing_path.exists())

        with closing(NotifyLedger(self.path)) as ledger:
            key = (BASE[0], "private-target", BASE[2], "private-version")
            ledger.register(*key, now=0)
            ledger.mark_unknown(*key)
            ledger.register(*BASE, "sent", now=0)
            ledger.mark_sent(*BASE, "sent", "private-post", now=1)
        for field, value in (("destination", BASE[0]), ("rule", BASE[2])):
            grouped = status(self.path, "--group-by", field)
            self.assertEqual(grouped.returncode, 0, grouped.stderr)
            group = json.loads(grouped.stdout)["groups"][0]
            self.assertEqual(group[field], value)
            self.assertEqual(set(group), {field, "pending", "unknown", "expired_pending",
                                           "needs_reconciliation",
                                           "oldest_unresolved_age_seconds"})
            for secret in ("private-target", "private-version", "private-post"):
                self.assertNotIn(secret, grouped.stdout)
        result = status(self.path)
        self.assertEqual(result.returncode, 0, result.stderr)
        summary = json.loads(result.stdout)
        self.assertEqual(summary["needs_reconciliation"], 1)
        self.assertEqual(summary.keys(), json.loads(empty.stdout).keys())
        self.assertFalse(any(isinstance(value, str) for value in summary.values()))

    def test_cli(self):
        # Windows で同一 DB への subprocess アクセスと競合しないよう、先に閉じる。
        self.ledger.close()

        def run(command, code, *extra):
            args = [sys.executable, str(ROOT / "notify_ledger.py"), "--db", str(self.path), command]
            if command != "cleanup":
                args.extend(["--destination", BASE[0], "--target-id", "42",
                             "--rule", BASE[2], "--version", "v1"])
            result = subprocess.run([*args, *extra], capture_output=True, encoding="utf-8",
                                    env=dict(os.environ, PYTHONIOENCODING="ascii"))
            self.assertEqual(result.returncode, code, result.stderr)
            return json.loads(result.stdout)

        self.assertIn("error", run("check", 2))
        self.assertEqual(run("register", 0)["destination"], BASE[0])
        self.assertEqual(run("check", 0)["decision"], "send")
        run("mark-unknown", 0)
        self.assertEqual(run("check", 1)["decision"], "needs_reconciliation")
        run("mark-sent", 0, "--post-id", "投稿")
        self.assertEqual(run("check", 1)["decision"], "sent")
        self.assertEqual(run("cleanup", 0)["deleted"], 0)

    def test_cli_observe(self):
        self.ledger.close()

        def observe(fields, code=0):
            args = [sys.executable, str(ROOT / "notify_ledger.py"), "--db", str(self.path),
                    "observe", "--destination", BASE[0], "--target-id", "42",
                    "--rule", BASE[2], "--fields", fields]
            result = subprocess.run(args, capture_output=True, encoding="utf-8",
                                    env=dict(os.environ, PYTHONIOENCODING="ascii"))
            self.assertEqual(result.returncode, code, result.stderr)
            return json.loads(result.stdout)

        self.assertEqual(observe('{"level": "A"}')["version"], "seq:1")
        self.assertEqual(observe('{"level":"A"}')["version"], "seq:1")
        self.assertEqual(observe('{"level": "B"}')["version"], "seq:2")
        for bad in ("[1, 2]", "not json", '{"x": NaN}'):
            with self.subTest(fields=bad):
                self.assertIn("error", observe(bad, 2))
        with closing(NotifyLedger(self.path)) as ledger:
            self.assertEqual(ledger.observe(*BASE, {"level": "B"}), "seq:2")
