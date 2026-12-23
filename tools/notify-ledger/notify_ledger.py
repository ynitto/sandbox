"""SQLite notification ledger. All timestamps are Unix seconds."""

import argparse
import hashlib
import json
import math
import sqlite3
import time
from contextlib import closing
from pathlib import Path


DEFAULT_DAYS = 14
GROUP_COLUMNS = {"destination": "destination", "rule": "rule"}
WHERE_KEY = "destination=? AND target_id=? AND rule=? AND version=?"
KEY_FIELDS = ("destination", "target_id", "rule", "version")


def timestamp(now):
    value = time.time() if now is None else now
    if not math.isfinite(value):
        raise ValueError("timestamp must be finite")
    return value


def retention_seconds(days):
    if not math.isfinite(days) or days <= 0:
        raise ValueError("retention_days must be finite and positive")
    return days * 86400


def backlog_status(db, retention_days=DEFAULT_DAYS, *, now=None, group_by=None):
    """Inspect unresolved records without initializing or changing the database."""
    column = None
    if group_by is not None:
        if not isinstance(group_by, str) or group_by not in GROUP_COLUMNS:
            raise ValueError("group_by must be destination or rule")
        column = GROUP_COLUMNS[group_by]
    period = retention_seconds(retention_days)
    current = timestamp(now)
    path = Path(db).absolute()
    if not path.exists():
        raise ValueError("ledger database not found")
    if not path.is_file():
        raise ValueError("ledger path is not a file")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=30)) as conn:
        try:
            ledger = conn.execute("SELECT 1 FROM sqlite_master"
                                  " WHERE type = 'table' AND name = 'notifications'").fetchone()
        except sqlite3.DatabaseError:
            ledger = None
        if ledger is None:
            raise ValueError("not a notify-ledger database")
        if column:
            conn.execute("BEGIN")  # Keep totals and groups on the same snapshot.
        pending, unknown, expired, oldest, newest = conn.execute("""
            SELECT COUNT(CASE WHEN state = 'pending' THEN 1 END),
                   COUNT(CASE WHEN state = 'unknown' THEN 1 END),
                   COUNT(CASE WHEN state = 'pending' AND registered_at + ? <= ? THEN 1 END),
                   MIN(registered_at), MAX(registered_at)
            FROM notifications WHERE state IN ('pending', 'unknown')
        """, (period, current)).fetchone()
        result = _summary(current, pending, unknown, expired, oldest, newest)
        if column:
            rows = conn.execute(f"""
                SELECT {column},
                       COUNT(CASE WHEN state = 'pending' THEN 1 END),
                       COUNT(CASE WHEN state = 'unknown' THEN 1 END),
                       COUNT(CASE WHEN state = 'pending' AND registered_at + ? <= ? THEN 1 END),
                       MIN(registered_at), MAX(registered_at)
                FROM notifications WHERE state IN ('pending', 'unknown')
                GROUP BY {column} ORDER BY {column}
            """, (period, current))
            groups = []
            for name, *counts in rows:
                if not isinstance(name, str):
                    raise ValueError(f"invalid {column} in unresolved notifications")
                groups.append({column: name, **_summary(current, *counts)})
            result["groups"] = groups
        return result


def _summary(current, pending, unknown, expired, oldest, newest):
    # SQLite sorts nonnumeric text and blobs after numbers, even in a REAL column,
    # so the oldest value alone can look valid while another row is broken.
    if pending or unknown:
        for value in (oldest, newest):
            if not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError("invalid registered_at in unresolved notifications")
    return {
        "pending": pending,
        "unknown": unknown,
        "expired_pending": expired,
        "needs_reconciliation": unknown + expired,
        "oldest_unresolved_age_seconds": None if oldest is None else max(0, current - oldest),
    }


def fingerprint(fields):
    """Hash only the meaningful JSON fields selected by the caller."""
    data = json.dumps(fields, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


class NotifyLedger:
    def __init__(self, db, retention_days=DEFAULT_DAYS):
        self.period = retention_seconds(retention_days)
        self.db = sqlite3.connect(db, timeout=30)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS notifications (
                    destination TEXT NOT NULL, target_id TEXT NOT NULL,
                    rule TEXT NOT NULL, version TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN
                        ('pending', 'unknown', 'sent', 'discarded')),
                    registered_at REAL NOT NULL, confirmed_at REAL, post_id TEXT,
                    PRIMARY KEY (destination, target_id, rule, version)
                );
                CREATE TABLE IF NOT EXISTS observations (
                    destination TEXT NOT NULL, target_id TEXT NOT NULL,
                    rule TEXT NOT NULL, digest TEXT NOT NULL, sequence INTEGER NOT NULL,
                    PRIMARY KEY (destination, target_id, rule)
                );
            """)
        except sqlite3.Error:
            self.close()
            raise

    def close(self):
        self.db.close()

    def observe(self, destination, target_id, rule, fields):
        """Return a stable version until the selected fields change."""
        key = destination, target_id, rule
        with self.db:
            self.db.execute("""
                INSERT INTO observations VALUES (?, ?, ?, ?, 1)
                ON CONFLICT(destination, target_id, rule) DO UPDATE SET
                    digest=excluded.digest, sequence=sequence+1
                WHERE digest != excluded.digest
            """, (*key, fingerprint(fields)))
            row = self.db.execute("""
                SELECT sequence FROM observations
                WHERE destination=? AND target_id=? AND rule=?
            """, key).fetchone()
            return f"seq:{row[0]}"

    def _get(self, key):
        row = self.db.execute(
            f"SELECT * FROM notifications WHERE {WHERE_KEY}", key
        ).fetchone()
        if row is None:
            raise ValueError("unregistered key")
        return dict(row)

    def register(self, destination, target_id, rule, version, *, now=None):
        key = destination, target_id, rule, version
        with self.db:
            result = self.db.execute("""
                INSERT INTO notifications
                    (destination, target_id, rule, version, state, registered_at)
                VALUES (?, ?, ?, ?, 'pending', ?)
                ON CONFLICT(destination, target_id, rule, version) DO NOTHING
            """, (*key, timestamp(now)))
            return dict(self._get(key), created=result.rowcount == 1)

    def _mark(self, key, state, now, post_id=None):
        confirmed = None if state == "unknown" else timestamp(now)
        with self.db:
            self.db.execute(f"""
                UPDATE notifications SET state=?, confirmed_at=?, post_id=?
                WHERE {WHERE_KEY} AND state IN ('pending', 'unknown')
            """, (state, confirmed, post_id, *key))
            record = self._get(key)
            if record["state"] != state or record["post_id"] != post_id:
                raise ValueError("conflicting final result")
            return record

    def mark_sent(self, destination, target_id, rule, version, post_id, *, now=None):
        if not post_id:
            raise ValueError("post_id is required")
        return self._mark((destination, target_id, rule, version), "sent", now, str(post_id))

    def mark_unknown(self, destination, target_id, rule, version):
        return self._mark((destination, target_id, rule, version), "unknown", None)

    def mark_discarded(self, destination, target_id, rule, version, *, now=None):
        return self._mark((destination, target_id, rule, version), "discarded", now)

    def check(self, destination, target_id, rule, version, *, now=None):
        record = self._get((destination, target_id, rule, version))
        if record["state"] in ("sent", "discarded"):
            return record["state"]
        if record["state"] == "unknown" or timestamp(now) >= record["registered_at"] + self.period:
            return "needs_reconciliation"
        return "send"

    def cleanup(self, *, now=None):
        with self.db:
            return self.db.execute("""
                DELETE FROM notifications
                WHERE state IN ('sent', 'discarded') AND confirmed_at <= ?
            """, (timestamp(now) - self.period,)).rowcount


def parse_fields(text):
    """Parse the CLI --fields value; observe expects a JSON object."""
    try:
        fields = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"--fields is not valid JSON: {exc}") from None
    if not isinstance(fields, dict):
        raise ValueError("--fields must be a JSON object")
    return fields


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def main():
    parser = Parser(description=__doc__)
    parser.add_argument("--db", required=True)
    parser.add_argument("--retention-days", type=int, default=DEFAULT_DAYS)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("cleanup")
    status = commands.add_parser("status", help="summarize unresolved notifications (read-only)")
    status.add_argument("--group-by", choices=list(GROUP_COLUMNS))
    for name in ("register", "check", "mark-sent", "mark-unknown", "mark-discarded"):
        command = commands.add_parser(name)
        for field in KEY_FIELDS:
            command.add_argument("--" + field.replace("_", "-"), required=True)
        if name == "mark-sent":
            command.add_argument("--post-id", required=True)
    command = commands.add_parser("observe")
    for field in KEY_FIELDS[:3]:
        command.add_argument("--" + field.replace("_", "-"), required=True)
    command.add_argument("--fields", required=True,
                         help="JSON object of the meaningful fields to fingerprint")

    try:
        args = parser.parse_args()
        if args.command == "status":
            try:
                result = backlog_status(args.db, args.retention_days, group_by=args.group_by)
            except (OSError, sqlite3.Error) as exc:
                # OS and SQLite messages can include the path or undecodable row contents.
                raise ValueError("cannot read ledger database") from exc
            print(json.dumps(result))
            return 0
        with closing(NotifyLedger(args.db, args.retention_days)) as ledger:
            if args.command == "cleanup":
                result = {"deleted": ledger.cleanup()}
            elif args.command == "observe":
                key = tuple(getattr(args, field) for field in KEY_FIELDS[:3])
                result = {"version": ledger.observe(*key, parse_fields(args.fields))}
            else:
                key = tuple(getattr(args, field) for field in KEY_FIELDS)
                if args.command == "check":
                    decision = ledger.check(*key)
                    print(json.dumps({"decision": decision}))
                    return 0 if decision == "send" else 1
                if args.command == "mark-sent":
                    result = ledger.mark_sent(*key, args.post_id)
                else:
                    result = getattr(ledger, args.command.replace("-", "_"))(*key)
        print(json.dumps(result, ensure_ascii=True))
        return 0
    except (ValueError, sqlite3.Error, OSError, OverflowError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
