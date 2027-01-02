"""人が読む 1 日 1 枚の投稿照合。台帳が正本で、goalie は本文を読み返さない。"""
from __future__ import annotations

import datetime as dt
import hashlib
import re
import sys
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
MARKER = b"<!-- goalie:daily-report -->\n"
RETRACTED = "表示範囲または出典の変更により、この日のレポートを取り下げました。\n"
STOPPED = "振り分けを停止しています。\n"
FAILED = "同期に失敗しました。この日の件数は更新できていません。\n"


def path_of(base: Path, day: dt.date) -> Path:
    return base / FOLDER / f"{day.isoformat()}.md"


def _owned(path: Path) -> bool:
    if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
        return False
    with path.open("rb", buffering=0) as stream:
        return stream.read(len(MARKER)) == MARKER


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
        if day < limit and _owned(path):
            path.unlink(missing_ok=True)


def _put(base: Path, day: dt.date, text: str) -> bool:
    """所有印が一致せず書き込みを見送った場合だけ False を返す。"""
    folder = base / FOLDER
    if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
        raise ValueError("reports にリンクは使えません")
    path = path_of(base, day)
    if path.is_symlink():
        raise ValueError("レポートにリンクは使えません")
    data = text.encode("utf-8")
    header = MARKER + f"<!-- {hashlib.sha256(data).hexdigest()} -->\n".encode()
    if path.exists():
        if not _owned(path):
            return False
        if text != RETRACTED:
            with path.open("rb", buffering=0) as stream:
                if stream.read(len(header)) == header:
                    return True
    posts._atomic_write(path, header + data)
    return True


def reconcile(base: Path, state: dict, scanned: dict, today: dt.date, reveal: bool) -> None:
    """過去分の撤回は台帳と所有印だけで判断する。"""
    reports = state.setdefault("daily_reports", {})
    for key, row in list(reports.items()):
        day = dt.date.fromisoformat(key)
        if day == today:
            continue
        restricted = (row["reveal"] and not reveal) or any(
            identity not in scanned or scanned[identity].get("deleted")
            or (visibility == "public" and scanned[identity].get("visibility") != "public")
            for identity, visibility in row["samples"].items()
        )
        try:
            if restricted:
                path = path_of(base, day)
                if path.is_symlink() or path.parent.is_symlink() or (
                    path.exists() and not _put(base, day, RETRACTED)
                ):
                    print(f"vault: {key} のレポートの所有印を確認できず、取り下げを保留しました。"
                          "手元で確認してください。", file=sys.stderr)
                    continue
                del reports[key]
            elif day < today - dt.timedelta(days=KEEP_DAYS):
                del reports[key]
        except (OSError, ValueError):
            # 他の日の撤回と既存ノートの操作取り込みを続け、次回再試行する。
            print("vault: 過去のレポートを取り下げられません", file=sys.stderr)
    try:
        prune(base, today)
    except OSError:
        print("vault: 古いレポートを削除できません", file=sys.stderr)


def failed(base: Path, now: dt.datetime) -> None:
    try:
        _put(base, now.astimezone().date(), FAILED)
    except (OSError, ValueError):
        pass


def reveal_private(hub: Path) -> bool:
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


def render(base: Path, state: dict, scanned: dict, population, now: dt.datetime, reveal: bool) -> str:
    counts, reasons = Counter(), Counter()
    excluded = []
    for identity, _, outcome, reason in population:
        item = scanned.get(identity) or {}
        if not reveal and item.get("visibility") != "public":
            continue
        counts[outcome] += 1
        if reason:
            reasons[reason] += 1
        if outcome == "対象外" and not item.get("deleted"):
            excluded.append((identity, reason))
    total = sum(counts[name] for name in BUCKETS)
    lines = [f"この時点の累計　受信総数 {total}件 ＝ " + " ／ ".join(f"{name} {counts[name]}件" for name in BUCKETS)]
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
    state["daily_reports"][day] = {
        "reveal": reveal, "samples": {identity: item.get("visibility") for _, identity, _, item in samples}}
    return "\n".join(lines) + "\n"


def write(base: Path, now: dt.datetime, text: str) -> None:
    try:
        _put(base, now.astimezone().date(), text)
    except (OSError, ValueError):
        failed(base, now)
