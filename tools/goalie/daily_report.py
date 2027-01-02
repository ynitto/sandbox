"""人が読む 1 日 1 枚の投稿照合。台帳が正本で、goalie は本文を読み返さない。"""
from __future__ import annotations

import datetime as dt
import hashlib
import re
from collections import Counter
from pathlib import Path

import event_list
import event_switch
import posts
import today_view

FOLDER = "reports"
KEEP_DAYS = 90
SAMPLE_LIMIT = 5
BUCKETS = ("提案化", "対象外", "未処理", "判定不能", "失敗・期限切れ")
NAME = re.compile(r"(\d{4}-\d{2}-\d{2})\.md\Z")
FAILED = "同期に失敗しました。この日の件数は更新できていません。\n"


def path_of(base: Path, day: dt.date) -> Path:
    return base / FOLDER / f"{day.isoformat()}.md"


def prune(base: Path, today: dt.date) -> None:
    folder = base / FOLDER
    if folder.is_symlink() or not folder.is_dir():
        return
    limit = today - dt.timedelta(days=KEEP_DAYS)
    for path in folder.iterdir():
        match = NAME.fullmatch(path.name)
        if not match or path.is_symlink() or not path.is_file():
            continue
        try:
            day = dt.date.fromisoformat(match[1])
        except ValueError:
            continue
        if day < limit:
            path.unlink(missing_ok=True)


def _put(base: Path, day: dt.date, text: str) -> None:
    folder = base / FOLDER
    if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
        raise ValueError("reports にリンクは使えません")
    path = path_of(base, day)
    if path.is_symlink():
        raise ValueError("レポートにリンクは使えません")
    # 一致の確認だけ。本文は処理の入力にしない。
    data = text.encode("utf-8")
    if not (path.is_file() and path.read_bytes() == data):
        posts._atomic_write(path, data)
    prune(base, day)


def failed(base: Path, now: dt.datetime) -> None:
    try:
        _put(base, now.astimezone().date(), FAILED)
    except (OSError, ValueError):
        pass


def _reveal_private(hub: Path) -> bool:
    try:
        today = event_switch.read_config(hub).get("today_pilot")
    except (OSError, ValueError):
        return False
    return isinstance(today, dict) and today.get("private_vault") is True


def _when(item: dict) -> str:
    moment = event_list.parse_time(item.get("posted_at", ""))
    if moment is None:
        stamp = event_list.item_time(item)
        moment = dt.datetime.fromtimestamp(stamp).astimezone() if stamp else None
    return moment.strftime("%Y-%m-%d %H:%M") if moment else "不明"


def _sample_line(base: Path, item: dict, reason: str) -> str:
    origin = str(item.get("source") or "不明").replace("\n", " ")
    return f"- 取得元 {origin} ・ 時刻 {_when(item)} ・ 理由 {reason} ・ 元リンク {event_list.source_link(base, item)}"


def render(hub: Path, base: Path, state: dict, scanned: dict, population, now: dt.datetime) -> str:
    reveal = _reveal_private(hub)
    counts, reasons = Counter(), Counter()
    excluded = []
    for identity, _, outcome, reason in population:
        item = scanned.get(identity) or {}
        if not reveal and item.get("visibility") != "public":
            continue
        counts[outcome] += 1
        if reason:
            reasons[reason] += 1
        if outcome == "対象外":
            excluded.append((identity, reason))
    total = sum(counts[name] for name in BUCKETS)
    lines = [f"受信総数 {total}件 ＝ " + " ／ ".join(f"{name} {counts[name]}件" for name in BUCKETS)]
    # 台帳の last_received は公開・非共有を分けない。制限時は出さない。
    if reveal:
        received = event_list.parse_time(state.get("last_received", ""))
        last = received.strftime("%Y-%m-%d %H:%M") if received else "不明"
        lines.append(f"最終受信（同期で検出） {last}")
    if reasons:
        lines.append("対象外の理由 " + "、".join(f"{reason} {count}件" for reason, count in sorted(reasons.items())))
    if not reveal:
        lines.append(today_view.NO_PRIVATE)
    day = now.astimezone().date().isoformat()
    pool = []
    for identity, reason in excluded:
        item = scanned.get(identity) or {}
        pool.append((hashlib.sha256(f"{day}:{identity}".encode()).hexdigest(), identity, reason, item))
    samples = sorted(pool)[:SAMPLE_LIMIT]
    if samples:
        lines += ["", "対象外の標本"]
        lines += [_sample_line(base, item, reason) for _, _, reason, item in samples]
    return "\n".join(lines) + "\n"


def write(hub: Path, base: Path, state: dict, scanned: dict, population, now: dt.datetime) -> None:
    try:
        if state.get("sync_ok") is True:
            _put(base, now.astimezone().date(), render(hub, base, state, scanned, population, now))
        else:
            failed(base, now)
    except (OSError, ValueError, TypeError, KeyError):
        failed(base, now)
