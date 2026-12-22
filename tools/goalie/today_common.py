"""Bounded local IO and freshness checks shared by the domain and Vault view."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

MAX_BYTES = 512_000
FRESH = timedelta(minutes=20)

def bounded_text(path, limit=MAX_BYTES):
    with Path(path).open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Today text exceeds size limit")
    return data.decode("utf-8")


def utcnow():
    return datetime.now(timezone.utc)


def fresh_timestamp(value, now, limit=FRESH):
    try:
        stamp = datetime.fromisoformat(value)
        return stamp.tzinfo is not None and timedelta(0) <= now - stamp <= limit
    except (ValueError, TypeError, OverflowError):
        return False


def reject_link(path):
    if path.is_symlink() or path.resolve() != path:
        raise ValueError(f"{path.name} must not be a symlink")


