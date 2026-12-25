"""報告の目印（チケット）と受領。

goalie が手を渡すたびにチケットを作り、モデルはそのチケットを付けて `job report` を呼ぶ。
報告の種類（振った・選んだ・終えた、1 手ずつの依頼の作業・記録）はチケットが決めるので、モデルは選び分けない。

- 同じチケットで同じ内容の報告が 2 回来たら、前の受領をそのまま返す。違う内容なら conflict で断る。
- 同じ依頼・同じ種類で新しいチケットを出したら、古いチケットの報告は断る（前の試行・前の手）。
- 状態を変える前に「処理中（pending）」と内容の digest を書く。状態を変えた直後に止まっても、
  同じチケットと同じ内容で送り直せば、状態を変え直さずに受領だけを書く。
- 書式が違う報告は、直す点を返して受け付けない。直しは 2 回までで、3 回目は諦めの処理（失敗）にする。

チケットは受け箱の tickets/ に置く。書くのは goalie だけ。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

DIR = "tickets"
TICKET = re.compile(r"^t[0-9a-f]{16}$")
KINDS = ("dispatch", "route", "finish", "work", "record")   # work・record は 1 手ずつの依頼の 2・3 手目
FORMAT_FIXES = 2     # 書式の直しを求める回数。これを超えたら諦める


class Refused(Exception):
    """報告を受け付けない。reason は unknown / stale / conflict / format / invalid。"""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason
        self.message = message


class FormatError(Exception):
    """報告の書式が違う（直す点を 1 行で持つ）。"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _path(box: Path, ticket: str) -> Path:
    return Path(box) / DIR / f"{ticket}.json"


def _current_path(box: Path, job_id: str) -> Path:
    return Path(box) / DIR / "current" / f"{job_id}.json"


def _read(path: Path) -> "dict | None":
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as output:
            temporary = Path(output.name)
            json.dump(data, output, ensure_ascii=False, indent=2)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


@contextmanager
def _lock(box: Path, job_id: str):
    path = Path(box) / DIR / f"{job_id}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.parent.is_symlink() or path.is_symlink() or (path.parent / "current").is_symlink():
        raise OSError(f"報告の目印の保存先にリンクがあります: {path}")
    with path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt

            if handle.seek(0, os.SEEK_END) == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield


def answer_file(box: Path, job_id: str, ticket: str) -> Path:
    """モデルが報告を書くファイル。チケットごと（＝試行ごと）に分ける。"""
    return Path(box) / "tmp" / f"{job_id}.{ticket}.md"


def issue(box: Path, job_id: str, kind: str, *, body: str = "", attempt: int = 1, step: int = 0) -> str:
    """チケットを作り、この依頼・この種類の現在のチケットにする（前のチケットは古くなる）。"""
    if kind not in KINDS:
        raise ValueError(f"報告の種類が不正です: {kind}")
    ticket = "t" + secrets.token_hex(8)
    with _lock(box, job_id):
        _write(_path(box, ticket), {
            "version": 1, "ticket": ticket, "job_id": job_id, "kind": kind, "attempt": attempt, "step": step,
            "input": digest(body), "issued_at": _now(), "format_errors": 0, "pending": None, "receipt": None})
        current = _read(_current_path(box, job_id)) or {}
        current[kind] = ticket
        _write(_current_path(box, job_id), current)
    return ticket


def lookup(box: Path, ticket: str) -> "dict | None":
    if not isinstance(ticket, str) or not TICKET.match(ticket):
        return None
    return _read(_path(box, ticket))


def is_current(box: Path, ticket: str) -> bool:
    """この目印が、その依頼・その種類のいまの目印か。"""
    record = lookup(box, ticket)
    if record is None:
        return False
    return (_read(_current_path(box, record["job_id"])) or {}).get(record["kind"]) == ticket


def _save_receipt(box: Path, record: dict) -> None:
    """受領を書く（テストはここで止めて、途中で落ちたときの再開を確かめる）。"""
    _write(_path(box, record["ticket"]), record)


def accept(box: Path, ticket: str, content: "str | None", *, parse, apply, applied, give_up=None, still_valid=None) -> dict:
    """報告を受け付けて受領を返す。

    parse(content) -> 解釈した報告。書式が違えば FormatError。
    apply(parsed) -> {"status": ..., "message": ...}。状態を変える（Refused を投げてもよい）。
    applied(parsed) -> 前の処理で状態が既に変わっているか（pending があるときだけ呼ぶ）。
    give_up(error) -> 書式の直しの上限を超えたときに apply に渡すもの。None なら Refused のまま。
    still_valid(record) -> 断る理由。空なら有効（依頼の中身が変わった、など）。
    content が None なら報告のファイルが無い（受領済みなら前の受領を返し、未受領なら空として扱う）。
    返り値の receipt には "replay"（前の受領を返したか）を付ける。
    """
    record = lookup(box, ticket)
    missing = content is None   # 受領の後で報告のファイルを消すので、送り直しではファイルが無いことがある
    content = content or ""
    if record is None:
        raise Refused("unknown", f"報告の目印 {ticket} は知りません。出力に書かれたコマンドをそのまま使います。")
    job_id = record["job_id"]
    key = digest(content)
    with _lock(box, job_id):
        record = lookup(box, ticket)
        if record is None or record.get("job_id") != job_id:
            raise Refused("unknown", f"報告の目印 {ticket} を再確認できません。")
        receipt = record.get("receipt")
        if receipt:
            if missing or receipt.get("digest") == key:
                return {**receipt, "replay": True}
            raise Refused("conflict", f"この報告（{ticket}）は別の内容で受け付け済みです。前の報告を変えるときは、人に知らせます。")
        pending = record.get("pending")
        if pending and pending.get("digest") != key:
            raise Refused("conflict", f"この報告（{ticket}）は別の内容で処理中です。前と同じ内容で送り直します。")
        current = (_read(_current_path(box, job_id)) or {}).get(record["kind"])
        if current != ticket:
            raise Refused("stale", f"報告の目印 {ticket} は古くなっています（新しい手か試行が出ています）。この報告は使いません。")
        resumed = bool(pending)
        if not resumed:
            reason = still_valid(record) if still_valid else ""
            if reason:
                raise Refused("stale", reason)
            try:
                parsed = parse(content)
            except FormatError as error:
                record["format_errors"] = int(record.get("format_errors") or 0) + 1
                if record["format_errors"] <= FORMAT_FIXES or give_up is None:
                    _write(_path(box, ticket), record)
                    raise Refused("format", f"{error}（直し {record['format_errors']}/{FORMAT_FIXES} 回目）") from None
                parsed = give_up(error)
            record["pending"] = {"digest": key, "at": _now(), "parsed": parsed}
            _write(_path(box, ticket), record)
        else:
            parsed = pending.get("parsed")
        if resumed and applied(parsed):
            outcome = {"status": "resumed", "message": "前の報告の処理は済んでいました。受領だけを記録しました。"}
        else:
            # 処理の証拠が無い再開は、新しい報告と同じく、いまの依頼（中身・試行）と照らし直す。
            reason = still_valid(record) if (resumed and still_valid) else ""
            if reason:
                record["pending"] = None
                _write(_path(box, ticket), record)
                raise Refused("stale", reason)
            try:
                outcome = apply(parsed)
            except Refused:
                record["pending"] = None
                _write(_path(box, ticket), record)
                raise
        record["receipt"] = {"digest": key, "at": _now(), **outcome}
        record["pending"] = None
        _save_receipt(box, record)
        return {**record["receipt"], "replay": False}
