"""目標の状態をイベント列から再構築する。"""

from __future__ import annotations

import copy
import datetime as dt
import json
import os
from pathlib import Path

from discovery import meta_path


SNAPSHOT_EVERY = 200


def events_path(d: Path, *, metadata: Path | None = None) -> Path:
    return (metadata if metadata is not None else meta_path(d)) / "state-events.jsonl"


def _iso(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


def _operation(event) -> str | None:
    if not isinstance(event, dict) or type(event.get("v")) is not int or event["v"] != 1:
        return None
    at = event.get("at")
    if not isinstance(at, str):
        return None
    try:
        dt.datetime.fromisoformat(at[:-1] + "+00:00" if at.endswith("Z") else at)
    except ValueError:
        return None

    op = event.get("op")
    if op == "snapshot" and isinstance(event.get("state"), dict):
        return op
    if op == "update":
        removed = event.get("removed")
        if (isinstance(event.get("changes"), dict) and isinstance(removed, list)
                and all(isinstance(key, str) for key in removed)):
            return op
    return None


def reduce_events(events) -> dict | None:
    """イベントを順に適用し、入力と独立した状態を返す。"""
    state = None
    for event in events:
        op = _operation(event)
        if op == "snapshot":
            state = copy.deepcopy(event["state"])
        elif op == "update" and state is not None:
            state.update(event["changes"])
            for key in event["removed"]:
                state.pop(key, None)
    return copy.deepcopy(state)


def read_events(d: Path, *, metadata: Path | None = None) -> tuple[list, int]:
    """JSON オブジェクトの列と、読み飛ばした物理行の数を返す。"""
    events = []
    broken = 0
    try:
        with events_path(d, metadata=metadata).open("rb") as f:
            for line in f:
                try:
                    event = json.loads(line.decode("utf-8"))
                except (ValueError, RecursionError):
                    broken += 1
                    continue
                if isinstance(event, dict):
                    events.append(event)
                else:
                    broken += 1
    except FileNotFoundError:
        pass
    return events, broken


def rebuild(d: Path, *, metadata: Path | None = None) -> dict | None:
    events, _ = read_events(d, metadata=metadata)
    return reduce_events(events)


def _append(path: Path, event: dict) -> None:
    line = (json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8")
    with path.open("a+b") as f:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        if size > 0:
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":
                # 末尾の不完全な行と新しいイベントを分ける。
                line = b"\n" + line
        f.write(line)


def _same_json(left, right) -> bool:
    # Python の等値比較では True と 1 などが同じ値として扱われる。
    return left == right and json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True)


def record_save(d: Path, new_state: dict, ts: float, *, metadata: Path | None = None) -> None:
    """状態の保存を記録する。呼び出し元が既存の locked(d) を保持する前提。"""
    path = events_path(d, metadata=metadata)
    events, _ = read_events(d, metadata=metadata)
    replayed = reduce_events(events)
    try:
        previous = json.loads((d / "state.json").read_text(encoding="utf-8-sig"))
    except (FileNotFoundError, ValueError):
        previous = None

    header = {"v": 1, "at": _iso(ts)}
    if replayed is None:
        if not isinstance(previous, dict):
            previous = new_state
        path.parent.mkdir(parents=True, exist_ok=True)
        _append(path, {**header, "op": "snapshot", "state": previous})
    elif not isinstance(previous, dict):
        previous = replayed
    elif not _same_json(previous, replayed):
        # goalie.py は locked(d) の内側で load_state した直後の状態をもとに保存する。
        # ここに来るのは state.json の書き込みが中断された場合に限られる。
        # snapshot で修復し、今回の保存結果を再生できるようにする。
        _append(path, {**header, "op": "snapshot", "state": new_state})
        return

    changes = {key: value for key, value in new_state.items()
               if key not in previous or not _same_json(previous[key], value)}
    removed = [key for key in previous if key not in new_state]
    if not (changes or removed):
        return

    updates = 0
    for event in reversed(events):
        op = _operation(event)
        if op == "snapshot":
            break
        if op == "update":
            updates += 1
    if updates >= SNAPSHOT_EVERY:
        _append(path, {**header, "op": "snapshot", "state": new_state})
    else:
        _append(path, {**header, "op": "update", "changes": changes, "removed": removed})
