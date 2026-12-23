"""Local, durable approval and inbox for Today's explicitly approved drafts.

The caller refreshes authoritative source observations before starting and publishing a job.
Published means a local result is available for review, never an external send.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
import sqlite3
import uuid


class StateError(ValueError):
    """Rejected or out-of-order approval or job transition."""


class CancelledApprovalError(StateError):
    """A cancelled approval cannot be reused, even if the evidence matches again."""


@dataclass(frozen=True)
class Job:
    job_id: str
    candidate_id: str
    version: str
    kind: str
    prompt: str
    status: str
    result: str | None


class TodayState:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS sources (
                candidate_id TEXT PRIMARY KEY, version TEXT NOT NULL, fresh INTEGER NOT NULL,
                verified INTEGER NOT NULL, withdrawn INTEGER NOT NULL
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                job_id TEXT PRIMARY KEY, candidate_id TEXT NOT NULL, version TEXT NOT NULL,
                kind TEXT NOT NULL CHECK (kind IN ('reply', 'investigate')), prompt TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('queued','running','published','done','cancelled')),
                result TEXT, UNIQUE (candidate_id, version, kind)
            )""")

            db.execute("""CREATE TABLE IF NOT EXISTS job_stops (
                job_id TEXT PRIMARY KEY, reason TEXT NOT NULL
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS dismissed (
                candidate_id TEXT NOT NULL, version TEXT NOT NULL,
                PRIMARY KEY (candidate_id, version)
            )""")

    def dismissed(self) -> set[tuple[str, str]]:
        with self._transaction(write=False) as db:
            return {tuple(row) for row in db.execute("SELECT candidate_id, version FROM dismissed")}

    def dismiss(self, candidate_id: str, version: str) -> None:
        with self._transaction() as db:
            active = db.execute("SELECT 1 FROM jobs WHERE candidate_id=? AND version=?",
                                (candidate_id, version)).fetchone()
            if active is not None:
                raise StateError("a job already exists for this candidate")
            db.execute("INSERT OR IGNORE INTO dismissed VALUES (?, ?)", (candidate_id, version))

    @contextmanager
    def _transaction(self, *, write=True):
        db = sqlite3.connect(self.path, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _required(value: str, name: str) -> None:
        if not isinstance(value, str) or not value.strip():
            raise StateError(f"{name} must be nonempty text")

    @staticmethod
    def _guard(db, candidate_id, version, kind) -> None:
        row = db.execute("SELECT * FROM sources WHERE candidate_id=?", (candidate_id,)).fetchone()
        if row is None or row["version"] != version:
            raise StateError("candidate version is no longer current")
        if not (row["fresh"] and row["verified"]):
            raise StateError("source must be fresh and verified")
        if kind == "reply" and row["withdrawn"]:
            raise StateError("reply is no longer needed")

    def observe(self, candidate_id: str, version: str, fresh: bool, verified: bool,
                withdrawn: bool = False) -> None:
        self._required(candidate_id, "candidate_id")
        self._required(version, "version")
        if not all(type(value) is bool for value in (fresh, verified, withdrawn)):
            raise StateError("source flags must be boolean")
        with self._transaction() as db:
            db.execute("""INSERT INTO sources VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(candidate_id) DO UPDATE SET version=excluded.version, fresh=excluded.fresh,
                verified=excluded.verified, withdrawn=excluded.withdrawn""",
                (candidate_id, version, fresh, verified, withdrawn))
            db.execute("""UPDATE jobs SET status='cancelled', result=NULL WHERE candidate_id=?
                AND status IN ('queued','running','published')
                AND (version<>? OR (kind='reply' AND ?))""", (candidate_id, version, withdrawn))

    @staticmethod
    def _get(db, job_id: str) -> Job:
        row = db.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
        if row is None:
            raise StateError("unknown job")
        return Job(**dict(row))

    def get(self, job_id: str) -> Job:
        with self._transaction(write=False) as db:
            return self._get(db, job_id)

    def jobs(self, status: str | None = None) -> list[Job]:
        with self._transaction(write=False) as db:
            if status is None:
                rows = db.execute("SELECT * FROM jobs ORDER BY rowid")
            else:
                rows = db.execute("SELECT * FROM jobs WHERE status=? ORDER BY rowid", (status,))
            return [Job(**dict(row)) for row in rows]

    def approve(self, candidate_id: str, version: str, kind: str, prompt: str) -> Job:
        self._required(candidate_id, "candidate_id")
        self._required(version, "version")
        self._required(prompt, "prompt")
        if kind not in ("reply", "investigate"):
            raise StateError("unsupported kind; only local reply or investigation drafts are allowed")
        with self._transaction() as db:
            if db.execute("SELECT 1 FROM dismissed WHERE candidate_id=? AND version=?",
                          (candidate_id, version)).fetchone():
                raise StateError("candidate was dismissed")
            row = db.execute("SELECT * FROM jobs WHERE candidate_id=? AND version=? AND kind=?",
                             (candidate_id, version, kind)).fetchone()
            if row is not None:
                if row["status"] == "cancelled":
                    raise CancelledApprovalError("approval was cancelled; this version cannot be re-used")
                if row["prompt"] != prompt:
                    raise StateError("approved prompt differs from this prompt")
                return Job(**dict(row))
            self._guard(db, candidate_id, version, kind)
            job_id = uuid.uuid4().hex
            db.execute("INSERT INTO jobs VALUES (?, ?, ?, ?, ?, 'queued', NULL)",
                       (job_id, candidate_id, version, kind, prompt))
            return self._get(db, job_id)

    def start(self, job_id: str) -> Job:
        with self._transaction() as db:
            job = self._get(db, job_id)
            if job.status != "queued":
                raise StateError("only queued jobs can start")
            self._guard(db, job.candidate_id, job.version, job.kind)
            db.execute("UPDATE jobs SET status='running' WHERE job_id=?", (job_id,))
            return self._get(db, job_id)

    def requeue(self, job_id: str) -> Job:
        """Return a failed or lost run to the queue; the approval itself is unchanged."""
        with self._transaction() as db:
            if self._get(db, job_id).status != "running":
                raise StateError("only running jobs can be requeued")
            db.execute("UPDATE jobs SET status='queued' WHERE job_id=?", (job_id,))
            return self._get(db, job_id)

    def publish(self, job_id: str, result: str) -> Job:
        self._required(result, "result")
        with self._transaction() as db:
            job = self._get(db, job_id)
            if job.status not in ("running", "published"):
                raise StateError("only a running job can publish a local result")
            self._guard(db, job.candidate_id, job.version, job.kind)
            if job.status == "published":
                if job.result != result:
                    raise StateError("result differs from the published result")
                return job
            db.execute("UPDATE jobs SET status='published', result=? WHERE job_id=?", (result, job_id))
            return self._get(db, job_id)

    def stop(self, job_id: str, reason: str) -> Job:
        with self._transaction() as db:
            job = self._get(db, job_id)
            if job.status == "cancelled":
                return job
            if job.status not in ("queued", "running"):
                raise StateError("only a queued or running job can stop")
            db.execute("UPDATE jobs SET status='cancelled', result=NULL WHERE job_id=?", (job_id,))
            db.execute("INSERT INTO job_stops VALUES (?, ?)", (job_id, reason))
            return self._get(db, job_id)

    def stops(self):
        with self._transaction(write=False) as db:
            return dict(db.execute("SELECT job_id, reason FROM job_stops"))

    def done(self, job_id: str) -> Job:
        """Mark a reviewed local result done; does not mark the source replied."""
        with self._transaction() as db:
            job = self._get(db, job_id)
            if job.status == "done":
                return job
            if job.status != "published":
                raise StateError("only a published local result can be marked done")
            db.execute("UPDATE jobs SET status='done' WHERE job_id=?", (job_id,))
            return self._get(db, job_id)
