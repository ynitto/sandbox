"""Local, durable approval and inbox for Today's explicitly approved drafts.

The caller refreshes authoritative source observations before starting and publishing a job.
Published means a local result is available for review, never an external send.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
import json
import sqlite3
import sys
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

            db.execute("CREATE TABLE IF NOT EXISTS initial_scopes (scope TEXT PRIMARY KEY)")
            db.execute("""CREATE TABLE IF NOT EXISTS initial_items (
                source_id TEXT PRIMARY KEY, revision TEXT NOT NULL
            )""")

            db.execute("""CREATE TABLE IF NOT EXISTS reviewed_items (
                source_id TEXT PRIMARY KEY, revision TEXT NOT NULL
            )""")

            db.execute("""CREATE TABLE IF NOT EXISTS thread_snapshots (
                revision TEXT PRIMARY KEY, members TEXT NOT NULL
            )""")

    def remember_threads(self, previous, selected):
        """候補と作成中のバッチで参照する会話だけ保持。本文や投稿者は保存しない。"""
        with self._transaction() as db:
            obsolete = {row[0] for row in db.execute("SELECT revision FROM thread_snapshots")} - previous
            db.executemany("DELETE FROM thread_snapshots WHERE revision=?", [(r,) for r in obsolete])
            db.executemany("INSERT OR IGNORE INTO thread_snapshots VALUES (?, ?)",
                           [(r, json.dumps(members)) for r, members in selected.items()])

    def thread_members(self, revision):
        with self._transaction(write=False) as db:
            row = db.execute("SELECT members FROM thread_snapshots WHERE revision=?", (revision,)).fetchone()
            return json.loads(row[0]) if row else None

    def scopes_ready(self) -> bool:
        with self._transaction(write=False) as db:
            return db.execute("SELECT 1 FROM initial_scopes LIMIT 1").fetchone() is not None

    def mark_handled_history(self, scans):
        """処理済みの初回履歴だけを補い、既存の確認済み版は上書きしない。"""
        with self._transaction() as db:
            db.executemany("""INSERT OR IGNORE INTO reviewed_items
                              SELECT source_id, revision FROM initial_items
                              WHERE source_id=? AND revision=?""", scans)

    @staticmethod
    def _recheck_history(db, reviewed, locations, items, legacy_scopes=()):
        # 利用した旧版を問わず、更新前の登録範囲だけを固定する。旧試作の
        # history_recheck は投稿 ID しか持たないため、新しい表で照合を開始する。
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='history_recheck_scopes'").fetchone():
            db.execute("""CREATE TABLE history_recheck_scopes (
                scope TEXT PRIMARY KEY, matched INTEGER NOT NULL DEFAULT 0
            )""")
            db.execute("INSERT INTO history_recheck_scopes(scope) SELECT scope FROM initial_scopes")
        # 更新時に一時欠落した既確認IDが戻ったら、その範囲も再点検に加える。
        # 更新後に初めて確認したIDからは範囲を増やさない。
        db.executemany("""INSERT INTO history_recheck_scopes(scope,matched) VALUES (?,1)
                          ON CONFLICT(scope) DO UPDATE SET matched=1""",
                       [(scope,) for scope in legacy_scopes])
        # 確認済み投稿と初回履歴が別々の同期で戻っても照合できるようにする。
        scopes = dict(db.execute("SELECT scope, matched FROM history_recheck_scopes"))
        if not scopes:
            return
        matched = {scope for scope, found in scopes.items() if found}
        found = (scopes.keys() - matched).intersection(locations[ref] for ref in reviewed if ref in locations)
        db.executemany("UPDATE history_recheck_scopes SET matched=1 WHERE scope=?", [(s,) for s in found])
        matched.update(found)
        # 通常の抽出対象に入った未確認の行だけを一度解除する。
        # 過去分は旧台帳から復元した回だけ拾い直す。毎回外すと、後から足した過去の集約が候補に流れる。
        eligible = {ref: scope for scope, ref, _, old in items
                    if scope in matched and ref not in reviewed and (not old or scope in legacy_scopes)}
        if eligible:
            retry = {ref: eligible[ref] for ref, in db.execute("SELECT source_id FROM initial_items")
                     if ref in eligible}
            if retry:
                db.executemany("DELETE FROM initial_items WHERE source_id=?", [(ref,) for ref in retry])
                print(f"旧台帳で確認済み投稿と同じ {len(set(retry.values()))} 範囲の未確認の初回履歴 "
                      f"{len(retry)} 件を再点検します。遅着以外も含みます。", file=sys.stderr)

    @staticmethod
    def _match_legacy_scopes(db, reviewed, locations, legacy_refs, *, restore=False):
        """更新時点の未照合IDだけを固定し、元投稿が戻るまで保持する。

        消えたか同期待ちかは判断しない。後続バッチの catalog が更新されても
        ID を失わず、実際に照合できた時だけ消す。
        """
        created = not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='legacy_scope_unmatched'").fetchone()
        if created:
            db.execute("CREATE TABLE legacy_scope_unmatched (source_id TEXT PRIMARY KEY)")
        seeded = created or restore
        if seeded:
            db.executemany("INSERT OR IGNORE INTO legacy_scope_unmatched VALUES (?)",
                           [(ref,) for ref in reviewed.keys() | set(legacy_refs)])
        missing = {row[0] for row in db.execute("SELECT source_id FROM legacy_scope_unmatched")}
        matched = missing.intersection(locations)
        db.executemany("DELETE FROM legacy_scope_unmatched WHERE source_id=?", [(ref,) for ref in matched])
        return {locations[ref] for ref in matched}, len(missing - matched), seeded

    def initial_items(self, items, committed, *, legacy_refs=None, legacy_catalog=False):
        """初めて見た時点で古かった版だけを除く（初回の範囲でも、後から足された過去分でも同じ）。全件を小さな候補 JSON に書かない。"""
        with self._transaction() as db:
            # 最後の候補確定と一緒に保存された版だけを取り込む。途中終了しても同じ値を再適用できる。
            db.executemany("""INSERT INTO reviewed_items VALUES (?, ?)
                               ON CONFLICT(source_id) DO UPDATE SET revision=excluded.revision
                               WHERE revision<>excluded.revision""", committed.items())
            reviewed = dict(db.execute("SELECT source_id,revision FROM reviewed_items"))
            locations = {ref: scope for scope, ref, *_ in items}
            known = {row[0] for row in db.execute("SELECT scope FROM initial_scopes")}
            legacy_scopes, unmatched, seeded = set(), 0, False
            if legacy_refs is not None and items:
                legacy_scopes, unmatched, seeded = self._match_legacy_scopes(
                    db, reviewed, locations, legacy_refs, restore=not known and legacy_catalog)
            self._recheck_history(db, reviewed, locations, items, legacy_scopes)
            # 旧 catalog があるのに範囲を一つも復元できない場合は、従来と同じく
            # 全件を保守的に点検する。一部だけ復元できた場合は未照合 ID が戻るまで保持。
            restored = legacy_scopes
            if seeded and not known and legacy_catalog and not restored:
                restored = set(locations.values())
            scopes = set(locations.values()) - known - restored
            db.executemany("INSERT OR IGNORE INTO initial_scopes VALUES (?)",
                           [(key,) for key in scopes | restored])
            if unmatched and (seeded or scopes):
                print(f"旧台帳に未照合の投稿 {unmatched} 件があります。"
                      "確認範囲は未確定です。元投稿と照合できた範囲を再点検します。",
                      file=sys.stderr)
            db.executemany("INSERT INTO initial_items VALUES (?, ?)",
                           [(ref, rev) for scope, ref, rev, old in items if scope in scopes and old])
            # 点検を始めた範囲に後から足された過去分。旧台帳から復元した範囲は、この回だけ取りこぼしを拾い直す。
            db.executemany("INSERT OR IGNORE INTO initial_items VALUES (?, ?)",
                           [(ref, rev) for scope, ref, rev, old in items
                            if old and scope in known - restored and ref not in reviewed])
            ignored = dict(db.execute("SELECT source_id,revision FROM initial_items"))
            # 一度変更されたら、最初の内容に戻っても新しい版として扱う。
            changed = [ref for _, ref, rev, old in items
                       if ref in ignored and (not old or rev != ignored[ref])]
            db.executemany("DELETE FROM initial_items WHERE source_id=?", [(key,) for key in changed])
            return set(ignored).difference(changed) | {
                ref for _, ref, rev, _ in items if reviewed.get(ref) == rev}

    def dismissed(self) -> set[tuple[str, str]]:
        with self._transaction(write=False) as db:
            return {tuple(row) for row in db.execute("SELECT candidate_id, version FROM dismissed")}

    def released(self, candidate_id: str, version: str) -> bool:
        """見送りと取り消しは別経路からの再依頼を許す。実行の有無が不明なら重複を防ぐ。"""
        with self._transaction(write=False) as db:
            return db.execute("""
                SELECT 1 FROM dismissed WHERE candidate_id=? AND version=?
                UNION ALL
                SELECT 1 FROM jobs LEFT JOIN job_stops USING(job_id)
                WHERE candidate_id=? AND version=? AND status='cancelled'
                AND COALESCE(reason, '') <> 'execution_unknown'
            """, (candidate_id, version, candidate_id, version)).fetchone() is not None

    def dismiss(self, candidate_id: str, version: str) -> None:
        with self._transaction() as db:
            active = db.execute("SELECT 1 FROM jobs WHERE candidate_id=? AND version=?",
                                (candidate_id, version)).fetchone()
            if active is not None:
                raise StateError("この候補の依頼は既にあります")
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
            raise StateError(f"{name} には空でない文字列を指定してください")

    @staticmethod
    def _guard(db, candidate_id, version, kind) -> None:
        row = db.execute("SELECT * FROM sources WHERE candidate_id=?", (candidate_id,)).fetchone()
        if row is None or row["version"] != version:
            raise StateError("候補の版が今の版と違います")
        if not (row["fresh"] and row["verified"]):
            raise StateError("元の投稿を確認し直してください")
        if kind == "reply" and row["withdrawn"]:
            raise StateError("返信は不要になりました")

    def observe(self, candidate_id: str, version: str, fresh: bool, verified: bool,
                withdrawn: bool = False) -> None:
        self._required(candidate_id, "candidate_id")
        self._required(version, "version")
        if not all(type(value) is bool for value in (fresh, verified, withdrawn)):
            raise StateError("元の投稿の状態は true か false で指定してください")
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
            raise StateError("依頼 ID がありません")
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
            raise StateError("未対応の種類です。作れるのは返信案と調査だけです")
        with self._transaction() as db:
            if db.execute("SELECT 1 FROM dismissed WHERE candidate_id=? AND version=?",
                          (candidate_id, version)).fetchone():
                raise StateError("見送った候補です")
            row = db.execute("SELECT * FROM jobs WHERE candidate_id=? AND version=? AND kind=?",
                             (candidate_id, version, kind)).fetchone()
            if row is not None:
                if row["status"] == "cancelled":
                    raise CancelledApprovalError("承認を取り消した版は使えません")
                if row["prompt"] != prompt:
                    raise StateError("承認した指示と内容が違います")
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
                raise StateError("開始できるのは待機中の依頼だけです")
            self._guard(db, job.candidate_id, job.version, job.kind)
            db.execute("UPDATE jobs SET status='running' WHERE job_id=?", (job_id,))
            return self._get(db, job_id)

    def requeue(self, job_id: str) -> Job:
        """Return a failed or lost run to the queue; the approval itself is unchanged."""
        with self._transaction() as db:
            if self._get(db, job_id).status != "running":
                raise StateError("待機に戻せるのは実行中の依頼だけです")
            db.execute("UPDATE jobs SET status='queued' WHERE job_id=?", (job_id,))
            return self._get(db, job_id)

    def publish(self, job_id: str, result: str) -> Job:
        self._required(result, "result")
        with self._transaction() as db:
            job = self._get(db, job_id)
            if job.status not in ("running", "published"):
                raise StateError("結果を記録できるのは実行中の依頼だけです")
            self._guard(db, job.candidate_id, job.version, job.kind)
            if job.status == "published":
                if job.result != result:
                    raise StateError("記録済みの結果と内容が違います")
                return job
            db.execute("UPDATE jobs SET status='published', result=? WHERE job_id=?", (result, job_id))
            return self._get(db, job_id)

    def stop(self, job_id: str, reason: str) -> Job:
        with self._transaction() as db:
            job = self._get(db, job_id)
            if job.status == "cancelled":
                return job
            if job.status not in ("queued", "running"):
                raise StateError("止められるのは待機中か実行中の依頼だけです")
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
                raise StateError("確認済みにできるのは結果を記録した依頼だけです")
            db.execute("UPDATE jobs SET status='done' WHERE job_id=?", (job_id,))
            return self._get(db, job_id)
