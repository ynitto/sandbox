"""情報インテークより前の生データ（Teams の書き出し・メールのフォルダ）を、原文アーカイブ済みで日数がたったら退避する。

消さずに、ハブの raw-old/<退避した年月>/<teams|mail>/<元の相対パス> へ移す（restore で戻せる）。
アーカイブは検索用、raw-old は復旧用と役割を分ける。

移すのは、次のすべてを満たす生データのファイルだけ（どれかが欠けたら残す）:

- 最後の更新から --days 日（既定 30 日）たっている。
- アダプタ（teams_adapter・mail_adapter）が、同じ更新時刻と大きさのファイルを読み済み。
- ファイルを読み直して取れた投稿がすべて、同じ版（origin_hash）のままアーカイブのノートに写っている
  （intake_archive がハブの .goalie/knowledge-archive.json の archived に記録し、ノートにその節が今も残っている）。解析できない投稿や
  ID の無い投稿、写していないチャンネルの投稿があるファイルは移さない。
- 上の確認がそろってから、ファイルの中身（SHA-256）が変わらずに --days 日たっている。
  確認の記録はハブの .goalie/raw-cleanup.json に残し、中身が変わったら数え直す。

移す直前にもう一度中身を確かめ、変わっていたら移さない。移し先に同じ名前があれば上書きせず別名にする。
他のツールが開いていて移せないファイルは、その回は飛ばす。アダプタは元のファイルが無くなっても削除扱いにしない。
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import intake  # noqa: E402
import intake_archive  # noqa: E402
import mail_adapter  # noqa: E402
import teams_adapter  # noqa: E402

LEDGER = Path(".goalie/raw-cleanup.json")
OLD = Path("raw-old")
CONFIG = Path(".goalie/config/goalie.json")
DAYS = 30
MODES = ("dry-run", "move")
ADAPTERS = {"teams": teams_adapter, "mail": mail_adapter}


def _now() -> dt.datetime:
    return dt.datetime.now().astimezone()


def _parse(value: str) -> dt.datetime | None:
    try:
        moment = dt.datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else moment.astimezone()


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_ledger(hub: Path) -> dict:
    path = Path(hub) / LEDGER
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"version": 1, "confirmed": {}, "moved": []}
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path} を読めません ({type(exc).__name__})") from exc
    if (not isinstance(data, dict) or not isinstance(data.get("confirmed"), dict)
            or not isinstance(data.get("moved"), list)):
        raise ValueError(f"{path} の形式が不正です")
    return data


def save_ledger(hub: Path, data: dict) -> None:
    text = json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    intake._atomic_write(Path(hub) / LEDGER, text.encode("utf-8"))


def written_keys(hub: Path) -> set[str]:
    """アーカイブのノートに実際に残っている投稿の鍵（手で消した節は含まない）。"""
    try:
        config = json.loads((Path(hub) / CONFIG).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return set()
    block = config.get("intake") if isinstance(config, dict) else None
    wiki = block.get("wiki") if isinstance(block, dict) else None
    if not isinstance(wiki, str) or not wiki:
        return set()
    keys = set()
    for base in (Path(wiki) / "sources", Path(wiki) / "private" / "sources"):
        for path in intake_archive.existing_notes(base).values():
            loaded = intake._read(path)
            if loaded is not None:
                keys.update(intake_archive.parse_note(loaded[0])[1])
    return keys


def folders(hub: Path) -> list[tuple[str, Path]]:
    """ウィザードが goalie.json の intake.teams・intake.mail に書いた生データのフォルダ。"""
    try:
        config = json.loads((Path(hub) / CONFIG).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return []
    block = config.get("intake") if isinstance(config, dict) else None
    if not isinstance(block, dict):
        return []
    out = []
    for kind in ADAPTERS:
        for value in block.get(kind) or []:
            if isinstance(value, str) and value:
                out.append((kind, Path(value)))
    return out


def posts_of(kind: str, src: Path, path: Path) -> list[tuple[str, str]] | None:
    """ファイルから取れる投稿の (external_id, origin_hash)。解析できない・ID の無い投稿があれば None。"""
    if kind == "teams":
        items, skipped = teams_adapter.convert_file(src, path)
        if skipped or not items:
            return None
        rows = [(item["external_id"], item["fields"].get("origin_hash", "")) for item in items]
    else:
        item = mail_adapter.convert_file(src, path)
        if not item:
            return None
        rows = [(item["external_id"], item["fields"].get("origin_hash", ""))]
    return rows if all(external_id and origin for external_id, origin in rows) else None


def file_id(kind: str, src: Path, relative: str) -> str:
    return f"{kind}:{src.resolve().as_posix()}:{relative}"


def candidates(hub: Path, days: int, now: dt.datetime, ledger: dict) -> list[dict]:
    """移してよいファイル。確認がそろったファイルは ledger["confirmed"] に記録する（日数を数え始める）。"""
    hub = Path(hub)
    archived = intake_archive.load_state(hub).get("archived", {})
    present = written_keys(hub)
    limit = now - dt.timedelta(days=days)
    seen, out = set(), []
    for kind, src in folders(hub):
        adapter = ADAPTERS[kind]
        if not src.is_dir():
            continue
        processed = adapter.load_state(hub).get(str(src.resolve()), {})
        suffixes = getattr(adapter, "SUFFIXES", (".md",))
        for path in intake._files(src, suffixes):
            relative = path.relative_to(src).as_posix()
            key = file_id(kind, src, relative)
            seen.add(key)
            try:
                stat = path.stat()
            except OSError:
                continue
            if dt.datetime.fromtimestamp(stat.st_mtime).astimezone() > limit:
                continue   # まだ更新されるかもしれない
            if processed.get(relative) != [stat.st_mtime_ns, stat.st_size]:
                ledger["confirmed"].pop(key, None)
                continue   # アダプタが今の版を読んでいない
            posts = posts_of(kind, src, path)
            source = adapter.SOURCE
            keys = [(intake_archive.sha(source + "\0" + external_id)[:16], origin) for external_id, origin in posts or []]
            if posts is None or any(archived.get(key) != origin or key not in present for key, origin in keys):
                ledger["confirmed"].pop(key, None)
                continue   # 写していない投稿・違う版の投稿がある
            try:
                content = digest(path)
            except OSError:
                continue
            confirmed = ledger["confirmed"].get(key)
            if not isinstance(confirmed, dict) or confirmed.get("hash") != content:
                ledger["confirmed"][key] = {"hash": content, "at": now.isoformat(timespec="seconds")}
                continue   # 確認できた日から数える
            since = _parse(confirmed.get("at", ""))
            if since is None or since > limit:
                continue
            out.append({"kind": kind, "src": src, "path": path, "relative": relative, "key": key,
                        "hash": content, "posts": len(posts)})
    for key in [key for key in ledger["confirmed"] if key not in seen]:
        ledger["confirmed"].pop(key)   # 無くなったファイルの確認は捨てる
    return out


def run(hub: Path, days: int = DAYS, dry_run: bool = True, now: dt.datetime | None = None) -> dict:
    hub = Path(hub)
    now = now or _now()
    ledger = load_ledger(hub)
    rows = candidates(hub, days, now, ledger)
    moved = 0
    if not dry_run and rows:
        intake.ensure_gitignore(hub / OLD, intake.INBOX_IGNORE)
    for row in rows if not dry_run else []:
        try:
            if digest(row["path"]) != row["hash"]:
                continue   # 移す直前に書き足された
        except OSError:
            continue
        target = hub / OLD / now.strftime("%Y-%m") / row["kind"] / row["relative"]
        if target.exists():
            target = target.with_name(f"{target.stem}-{now.strftime('%H%M%S')}{target.suffix}")
        if target.exists():
            continue   # 上書きしない
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.move(str(row["path"]), str(target))
        except OSError as exc:
            print(f"raw_cleanup: 移せません {row['kind']}/{row['relative']}: {exc}", file=sys.stderr)
            continue   # 他のツールが開いているなど
        ledger["moved"].append({"kind": row["kind"], "src": row["src"].resolve().as_posix(),
                                "relative": row["relative"], "moved_to": target.relative_to(hub).as_posix(),
                                "hash": row["hash"], "at": now.isoformat(timespec="seconds")})
        ledger["confirmed"].pop(row["key"], None)
        moved += 1
        save_ledger(hub, ledger)   # 1 件ごとに残す（途中で止まっても、どこへ移したか分かるように）
    save_ledger(hub, ledger)
    return {"moved": moved, "rows": rows, "state": "dry-run" if dry_run else "moved"}


def restore(hub: Path, month: str = "") -> tuple[int, list[str]]:
    """退避した生データを元の場所へ戻す。元の場所に同じ名前があれば上書きせず、戻せなかったものとして返す。"""
    hub = Path(hub)
    ledger = load_ledger(hub)
    back, blocked, keep = 0, [], []
    for row in ledger["moved"]:
        moved_to = str(row.get("moved_to", ""))
        if month and not moved_to.startswith(f"{OLD.as_posix()}/{month}/"):
            keep.append(row)
            continue
        source = hub / moved_to
        target = Path(row.get("src", "")) / row.get("relative", "")
        if not source.is_file() or target.exists():
            blocked.append(f"{row.get('kind')}/{row.get('relative')}")
            keep.append(row)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(target))
        back += 1
    ledger["moved"] = keep
    save_ledger(hub, ledger)
    return back, blocked


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="アーカイブ済みで日数がたった生データ（Teams・メール）をハブの raw-old/ へ退避する")
    parser.add_argument("--dir", required=True, help="ハブのフォルダ")
    commands = parser.add_subparsers(dest="command", required=True)
    go = commands.add_parser("run", help="退避の候補を出す（--move で移す）")
    go.add_argument("--days", type=int, default=DAYS, help=f"何日で退避するか（既定 {DAYS}）")
    go.add_argument("--move", action="store_true", help="候補を実際に移す（無ければ候補を表示するだけ）")
    back = commands.add_parser("restore", help="退避した生データを元の場所へ戻す")
    back.add_argument("--month", default="", help="退避した年月（YYYY-MM）。省略するとすべて")
    args = parser.parse_args(argv)
    try:
        if args.command == "restore":
            count, blocked = restore(Path(args.dir), args.month)
            print(f"raw_cleanup: {count} 件を元の場所へ戻しました")
            for name in blocked:
                print(f"raw_cleanup: 戻せません（元の場所に同じ名前があるか、退避先がありません）: {name}", file=sys.stderr)
            return 1 if blocked else 0
        result = run(Path(args.dir), args.days, dry_run=not args.move)
    except (OSError, ValueError) as error:
        print(f"raw_cleanup: {error}", file=sys.stderr)
        return 1
    for row in result["rows"]:
        print(f"raw_cleanup: 候補 {row['kind']}/{row['relative']}（投稿 {row['posts']} 件）")
    print(f"raw_cleanup: 候補 {len(result['rows'])} 件・移した {result['moved']} 件")
    return 0


if __name__ == "__main__":
    sys.exit(main())
