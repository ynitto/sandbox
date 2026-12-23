"""情報インテーク（goalie の inbox）の写しを片付ける（バッチの段、1 日 1 回）。

設計: docs/plans/2026-12-20-goalie-feed-triage-and-cleanup.md

- 片付けるのは goalie の inbox の写しだけ。Teams・メールの元（生データ）には触らない。
- 消さずに、ハブの intake-old/<退避した年月>/ へ inbox と同じ相対パスで移す（restore で戻せる）。
- 移すのは、出来事が完了・見送りになってから --days 日（既定 30）たった写しと、出来事にならずに --days 日たった写し。
  台帳から外れた（完了から 30 日の）出来事の写しも、最後の更新から --days 日たっていれば移す。
- 判定待ち（印付け・要約）や提案の下書き中の出来事、最近更新された写しは残す。
- 移した写しの同一性・版・退避先を、版ごとに inbox 直下の .goalie-moved.json に記録する。アダプタ（intake.write_item）は
  同じ版を書き直さない。本文が変わった（編集・新しい返信の）写しは今までどおり書く。
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import shutil
import sys
from pathlib import Path

import layout

import intake
import runner

OLD = Path("intake-old")
DAYS = 30
MAX_MOVES = 2000
EXIT_OK, EXIT_ERROR = 0, 1


def _now() -> dt.datetime:
    return dt.datetime.now().astimezone()


def _load_moved(root: Path) -> dict:
    path = intake.checked_path(root, intake.MOVED)
    try:
        data = runner.read_export_json(path)
        json.dumps(data, ensure_ascii=False).encode("utf-8")
    except FileNotFoundError:
        return {"version": 1, "items": {}}
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path} を読めません ({type(exc).__name__})") from exc
    if not isinstance(data, dict) or not isinstance(data.get("items"), dict):
        raise ValueError(f"{path} の形式が不正です")
    for key, row in data["items"].items():
        if (not isinstance(row, dict) or type(row.get("order", 0)) is not int
                or not all(isinstance(row.get(k), str) and row[k] for k in ("identity", "version", "relative", "moved_to", "at"))
                or key != intake.moved_key(row["identity"], row["version"])
                or not Path(row["moved_to"]).is_relative_to(OLD)):
            raise ValueError(f"{path} の退避記録が不正です")
    return data


def _save_moved(root: Path, data: dict) -> None:
    text = json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    intake._atomic_write(root / intake.MOVED, text.encode("utf-8"))


def _busy(hub: Path) -> tuple[set[str], set[str]]:
    """判定待ちの写しと出来事。台帳が壊れていれば移動前に中止する。"""
    import feed_triage
    import intake_mark
    marks = intake_mark.load_ledger(hub)["pending"] or {}
    triage = feed_triage.load_ledger(hub)["pending"] or {}
    return ({str(Path(row["path"])) for row in marks.get("items", [])},
            {row["event"] for row in triage.get("events", [])})


def candidates(hub: Path, root: Path, days: int, now: dt.datetime) -> list[dict]:
    import feed_events as fe
    state = fe.load(hub)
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
            if fe.is_open(item) and event.get("status") == fe.DONE:
                continue   # 完了後に再開し、フィードにはまだ反映されていない
            ended = fe.parse_time(event.get("ended_at", "") or event.get("dismissed_at", ""))
            if event.get("status") not in (fe.DONE, fe.DISMISSED) or ended is None or ended > limit:
                continue
            why = "出来事が完了・見送りから日数がたった"
        elif event_id:
            why = "出来事が台帳から外れた"
        else:
            why = "出来事にならなかった"
        loaded = intake._read(path)
        if loaded is None or hashlib.sha256(loaded[1]).hexdigest() != item["content_hash"]:
            continue
        meta, body = intake.parse_frontmatter(loaded[0])
        out.append({"identity": item["identity"], "content_hash": item["content_hash"], "path": path, "relative": path.relative_to(root).as_posix(),
                    "version": intake.version_hash(meta, body), "why": why})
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
    intake.ensure_gitignore(root, intake.INBOX_IGNORE)
    intake.ensure_gitignore(hub, intake.MIXED_HUB_IGNORE)
    record = _load_moved(root)
    month = now.strftime("%Y-%m")
    moved = 0
    order = max((row.get("order", 0) for row in record["items"].values()), default=0)
    for row in rows:
        source = intake.checked_path(root, row["relative"])
        loaded = intake._read(source)
        if not loaded or hashlib.sha256(loaded[1]).hexdigest() != row["content_hash"]:
            continue   # 候補を集めた後に更新された写しは次回に再判定する
        original = OLD / month / row["relative"]
        target = intake.checked_path(hub, original.as_posix())
        suffix = 0
        while target.exists():
            suffix += 1
            name = f"{original.stem}-{now.strftime('%H%M%S')}-{suffix}{original.suffix}"
            target = intake.checked_path(hub, original.with_name(name).as_posix())
        target.parent.mkdir(parents=True, exist_ok=True)
        intake.verify_private_git_path(target)
        try:
            shutil.move(str(source), str(target))
        except OSError as exc:
            print(f"intake_cleanup: 移せません {row['relative']}: {exc}", file=sys.stderr)
            continue
        order += 1
        record["items"][intake.moved_key(row["identity"], row["version"])] = {
                                            "identity": row["identity"], "version": row["version"],
                                            "relative": row["relative"], "order": order,
                                            "moved_to": target.relative_to(hub).as_posix(),
                                            "at": now.isoformat(timespec="seconds"), "why": row["why"]}
        moved += 1
        # 移すたびに記録する（途中で止まっても、移した写しをアダプタが書き直さないように）。
        _save_moved(root, record)
    return {"moved": moved, "rows": rows, "state": "moved"}


RESTORED = Path("intake-restored")   # 履歴として取り出した写し（ハブの下。取り込みは読まない）


def restore(hub: Path, month: str = "") -> int:
    """退避した写しを戻す。month（YYYY-MM）を指定すればその月に退避した分だけ。

    その投稿のいちばん新しい版で、inbox に今の写しが無ければ、inbox の元の場所へ戻して記録から外す。
    それ以外（今の写しがある、もっと新しい版を退避している）は、今の表示を変えないよう履歴として
    ハブの intake-restored/<退避した年月>/ に取り出すだけにし、同じ版を取り込み直さない記録は残す。
    """
    hub = Path(hub)
    root = intake.read_root(hub)
    if root is None:
        raise ValueError(f"{layout.at(hub, intake.CONFIG)} がありません")
    intake.ensure_gitignore(root, intake.INBOX_IGNORE)
    intake.ensure_gitignore(hub, intake.MIXED_HUB_IGNORE)
    record = _load_moved(root)
    back = 0
    snapshot = record["items"].copy()
    for key, row in snapshot.items():
        moved_to = str(row.get("moved_to", ""))
        if month and not moved_to.startswith(f"{OLD.as_posix()}/{month}/"):
            continue
        source = intake.checked_path(hub, moved_to)
        if not source.is_file():
            print(f"intake_cleanup: 戻せません {row.get('relative')}（退避先がありません）", file=sys.stderr)
            continue
        target = intake.checked_path(root, row["relative"])
        newest = intake.latest_moved(snapshot, row["identity"]) is row
        if newest and not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            intake.verify_private_git_path(target)
            shutil.move(str(source), str(target))
            record["items"].pop(key)
        else:
            history = hub / RESTORED / Path(moved_to).relative_to(OLD)
            history = history.with_name(f"{history.stem}-{str(row.get('version', ''))[:8]}{history.suffix}")
            history = intake.checked_path(hub, history.relative_to(hub).as_posix())
            history.parent.mkdir(parents=True, exist_ok=True)
            intake.verify_private_git_path(history)
            shutil.copy2(str(source), str(history))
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
            print(f"{restore(Path(args.dir), args.month)} 件を戻しました（今の写しがあるものは intake-restored/ に履歴として）")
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
