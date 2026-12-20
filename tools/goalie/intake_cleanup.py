"""情報インテーク（goalie の inbox）の写しを片付ける（バッチの段、1 日 1 回）。

設計: docs/plans/2026-12-20-goalie-feed-triage-and-cleanup.md

- 片付けるのは goalie の inbox の写しだけ。Teams・メールの元（生データ）には触らない。
- 消さずに、ハブの intake-old/<退避した年月>/ へ inbox と同じ相対パスで移す（restore で戻せる）。
- 移すのは、出来事が完了・見送りになってから --days 日（既定 30）たった写しと、出来事にならずに --days 日たった写し。
  台帳から外れた（完了から 30 日の）出来事の写しも、最後の更新から --days 日たっていれば移す。
- 判定待ち（印付け・要約）や提案の下書き中の出来事、最近更新された写しは残す。
- 移した写しの同一性・本文のハッシュ・退避先を inbox 直下の .goalie-moved.json に記録する。アダプタ（intake.write_item）は
  同じ版を書き直さない。本文が変わった（編集・新しい返信の）写しは今までどおり書く。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import shutil
import sys
from pathlib import Path

import intake

OLD = Path("intake-old")
DAYS = 30
MAX_MOVES = 2000
EXIT_OK, EXIT_ERROR = 0, 1


def _now() -> dt.datetime:
    return dt.datetime.now().astimezone()


def _parse(value: str) -> dt.datetime | None:
    try:
        moment = dt.datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else moment.astimezone()


def _load_moved(root: Path) -> dict:
    path = root / intake.MOVED
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"version": 1, "items": {}}
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path} を読めません ({type(exc).__name__})") from exc
    if not isinstance(data, dict) or not isinstance(data.get("items"), dict):
        raise ValueError(f"{path} の形式が不正です")
    return data


def _save_moved(root: Path, data: dict) -> None:
    text = json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    intake._atomic_write(root / intake.MOVED, text.encode("utf-8"))


def _busy(hub: Path) -> tuple[set[str], set[str]]:
    """判定待ちの写しのパスと出来事。読めなければ空（その台帳の段が次に直す）。"""
    paths, events = set(), set()
    for name, key in ((".goalie/discovery/intake-marks.json", "items"), (".goalie/feed-triage.json", "events")):
        try:
            pending = json.loads((hub / name).read_text(encoding="utf-8")).get("pending") or {}
        except (OSError, ValueError, AttributeError):
            continue
        for row in pending.get(key) or []:
            if isinstance(row, dict):
                if row.get("path"):
                    paths.add(str(Path(row["path"])))
                if row.get("event"):
                    events.add(row["event"])
    return paths, events


def candidates(hub: Path, root: Path, days: int, now: dt.datetime) -> list[dict]:
    import feed_events as fe
    try:
        state = fe.load(hub)
    except (OSError, ValueError):
        state = {"items": {}, "events": {}}
    items, events = state.get("items", {}), state.get("events", {})
    busy_paths, busy_events = _busy(hub)
    limit = now - dt.timedelta(days=days)
    out = []
    for item in intake.scan(root):
        path = Path(item["path"])
        if str(path) in busy_paths or path.is_symlink():
            continue
        touched = dt.datetime.fromtimestamp(fe.item_time(item)).astimezone()
        if touched > limit:
            continue   # 最近更新された写しは残す
        known = items.get(item["identity"])
        event_id = (known or {}).get("event", "")
        if fe.is_open(item) and not (event_id and event_id in events):
            continue   # 出来事になっていない未完了の写し（初回より古い山・フィードを切っている）は残す
        if event_id and event_id in events:
            event = events[event_id]
            if event_id in busy_events or event.get("propose", {}).get("status") in (fe.WORKING, fe.CAPPED):
                continue
            ended = _parse(event.get("ended_at", "") or event.get("dismissed_at", ""))
            if event.get("status") not in (fe.DONE, fe.DISMISSED) or ended is None or ended > limit:
                continue
            why = "出来事が完了・見送りから日数がたった"
        elif event_id:
            why = "出来事が台帳から外れた"
        else:
            why = "出来事にならなかった"
        loaded = intake._read(path)
        if loaded is None:
            continue
        meta, _body = intake.parse_frontmatter(loaded[0])
        out.append({"identity": item["identity"], "path": path, "relative": path.relative_to(root).as_posix(),
                    "body_hash": meta.get("body_hash", ""), "why": why})
    return out


def run(hub: Path, days: int = DAYS, dry_run: bool = False, now: dt.datetime | None = None,
        limit: int = MAX_MOVES) -> dict:
    hub = Path(hub)
    root = intake.read_root(hub)
    if root is None or not root.is_dir():
        return {"moved": 0, "rows": [], "state": "no-root"}
    now = now or _now()
    rows = candidates(hub, root, days, now)[:limit]
    if dry_run or not rows:
        return {"moved": 0, "rows": rows, "state": "dry-run" if dry_run else "empty"}
    record = _load_moved(root)
    month = now.strftime("%Y-%m")
    moved = 0
    for row in rows:
        target = hub / OLD / month / row["relative"]
        if target.exists():
            target = target.with_name(f"{target.stem}-{now.strftime('%H%M%S')}{target.suffix}")
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.move(str(row["path"]), str(target))
        except OSError as exc:
            print(f"intake_cleanup: 移せません {row['relative']}: {exc}", file=sys.stderr)
            continue
        record["items"][row["identity"]] = {"body_hash": row["body_hash"], "relative": row["relative"],
                                            "moved_to": target.relative_to(hub).as_posix(),
                                            "at": now.isoformat(timespec="seconds"), "why": row["why"]}
        moved += 1
        # 移すたびに記録する（途中で止まっても、移した写しをアダプタが書き直さないように）。
        _save_moved(root, record)
    return {"moved": moved, "rows": rows, "state": "moved"}


def restore(hub: Path, month: str = "") -> int:
    """退避した写しを inbox の元の場所へ戻し、記録から外す。month（YYYY-MM）を指定すればその月の分だけ。"""
    hub = Path(hub)
    root = intake.read_root(hub)
    if root is None:
        raise ValueError(f"{hub / intake.CONFIG} がありません")
    record = _load_moved(root)
    back = 0
    for identity, row in list(record["items"].items()):
        source = hub / row.get("moved_to", "")
        if month and not row.get("moved_to", "").startswith(f"{OLD.as_posix()}/{month}/"):
            continue
        target = root / row.get("relative", "")
        if not source.is_file() or target.exists():
            print(f"intake_cleanup: 戻せません {row.get('relative')}（退避先が無いか、元の場所に写しがある）", file=sys.stderr)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(target))
        record["items"].pop(identity)
        back += 1
        _save_moved(root, record)
    return back


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="情報インテークの写しを、日数がたったらハブの intake-old/ へ退避する（消さない）")
    parser.add_argument("--dir", required=True, help="ハブのフォルダ")
    commands = parser.add_subparsers(dest="command", required=True)
    go = commands.add_parser("run", help="対象の写しを退避する")
    go.add_argument("--days", type=int, default=DAYS, help=f"完了・見送りから何日で退避するか（既定 {DAYS}）")
    go.add_argument("--dry-run", action="store_true", help="対象を表示するだけ")
    back = commands.add_parser("restore", help="退避した写しを戻す")
    back.add_argument("--month", default="", help="退避した年月（YYYY-MM）。省略するとすべて")
    args = parser.parse_args(argv)
    try:
        if args.command == "restore":
            print(f"{restore(Path(args.dir), args.month)} 件を inbox に戻しました")
            return EXIT_OK
        if args.days < 1:
            raise ValueError("--days は 1 以上で指定してください")
        result = run(Path(args.dir), args.days, args.dry_run)
        if result["state"] == "dry-run":
            for row in result["rows"]:
                print(f"{row['relative']}\t{row['why']}")
            print(f"{len(result['rows'])} 件が退避の対象です（何も動かしていません）")
        elif result["state"] == "no-root":
            print("情報インテークのルートがありません")
        else:
            print(f"{result['moved']} 件を {OLD.as_posix()}/ へ退避しました")
        return EXIT_OK
    except (OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
