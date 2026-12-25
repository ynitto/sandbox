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

移すのは同じドライブの中の名前の変更だけ（コピーして元を消さない）。移す前に予定を台帳に残し、移した後の中身が
記録と違えば元へ戻す。退避先のリンクと Git 除外は元に触る前に確かめる。移し先に同じ名前があれば上書きせず別名にする。
他のツールが開いていて移せないファイルは、その回は飛ばす。アダプタは元のファイルが無くなっても削除扱いにしない。
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import datetime as dt
import hashlib
import json
import os
import re
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import intake  # noqa: E402
import intake_archive  # noqa: E402
import layout  # noqa: E402
import mail_adapter  # noqa: E402
import runner  # noqa: E402
import teams_adapter  # noqa: E402

LEDGER = Path(".goalie/raw-cleanup.json")
LOCK = Path(".goalie/raw-cleanup.lock")
WINDOWS = os.name == "nt"   # Windows の rename は移し先が既にあれば失敗する（上書きしない）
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
    path = layout.at(hub, LEDGER)
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {"version": 1, "confirmed": {}, "moved": []}
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path} を読めません ({type(exc).__name__})") from exc
    if (not isinstance(data, dict) or not isinstance(data.get("confirmed"), dict)
            or not isinstance(data.get("moved"), list) or not all(isinstance(row, dict) for row in data["moved"])):
        raise ValueError(f"{path} の形式が不正です")
    return data


def save_ledger(hub: Path, data: dict) -> None:
    text = json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    intake._atomic_write(layout.at(hub, LEDGER), text.encode("utf-8"))


def wiki_of(hub: Path) -> Path | None:
    try:
        config = json.loads((Path(hub) / CONFIG).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    block = config.get("intake") if isinstance(config, dict) else None
    wiki = block.get("wiki") if isinstance(block, dict) else None
    return Path(wiki) if isinstance(wiki, str) and wiki else None


class Notes:
    """アーカイブのノートを読み、投稿の節が記録どおりの中身で今も残っているかを確かめる。"""

    def __init__(self, wiki: Path | None):
        self.wiki, self.cache = wiki, {}

    def sections(self, note: str) -> dict:
        if note not in self.cache:
            self.cache[note] = {}
            if self.wiki is not None and note and not Path(note).is_absolute() and ".." not in Path(note).parts:
                path = self.wiki / note
                real = path.resolve()
                if real.is_relative_to(self.wiki.resolve()) and not path.is_symlink() and path.is_file():
                    loaded = intake._read(path)
                    if loaded is not None:
                        self.cache[note] = intake_archive.parse_note(loaded[0])[1]
        return self.cache[note]

    def kept(self, record, key: str, origin: str) -> bool:
        """同じ版（origin）を写した記録があり、記録したノートにその節が同じ中身（digest）で残っている。"""
        if not isinstance(record, dict) or record.get("origin") != origin:
            return False
        found = self.sections(str(record.get("note", ""))).get(key)
        if found is None or found[2].endswith(intake_archive.DELETED):
            return False
        return intake_archive.sha(found[2]) == record.get("section")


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


def posts_of(kind: str, src: Path, path: Path) -> tuple[list[tuple[str, str]], str] | None:
    """ファイルから取れる投稿の (external_id, origin_hash) と、そのときの中身の SHA-256。
    解析できない・ID の無い・本文が空で書かれなかった投稿が一つでもあれば None（一部しか写せない原文は移さない）。
    読む前後で中身が変わったら None（解析と照合を同じ中身で行う）。"""
    try:
        before = digest(path)
    except OSError:
        return None
    try:
        if kind == "teams":
            items, skipped = teams_adapter.convert_file(src, path)
            text = teams_adapter.read_text(path)
            total = len(teams_adapter.split_posts(intake.parse_frontmatter(text)[1])) if text is not None else -1
            if skipped or not items or total != len(items) or any(item.get("ambiguous") for item in items):
                return None
            rows = [(item["external_id"], item["fields"].get("origin_hash", "")) for item in items]
        else:
            item = mail_adapter.convert_file(src, path)
            if not item:
                return None
            rows = [(item["external_id"], item["fields"].get("origin_hash", ""))]
        if digest(path) != before:
            return None
    except OSError:
        return None
    return (rows, before) if all(external_id and origin for external_id, origin in rows) else None


def file_id(kind: str, src: Path, relative: str) -> str:
    return f"{kind}:{src.resolve().as_posix()}:{relative}"


def candidates(hub: Path, days: int, now: dt.datetime, ledger: dict) -> list[dict]:
    """移してよいファイル。確認がそろったファイルは ledger["confirmed"] に記録する（日数を数え始める）。"""
    hub = Path(hub)
    archived = intake_archive.load_state(hub).get("archived", {})
    notes = Notes(wiki_of(hub))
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
            parsed = posts_of(kind, src, path)
            posts, content = parsed or ([], "")
            source = adapter.SOURCE
            keys = [(intake_archive.sha(source + "\0" + external_id)[:16], origin) for external_id, origin in posts]
            if parsed is None or not all(notes.kept(archived.get(post), post, origin) for post, origin in keys):
                ledger["confirmed"].pop(key, None)
                continue   # 写していない投稿・違う版の投稿・ノートで中身が変わった節がある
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
    for key in [key for key in ledger.get("held", {}) if key not in seen]:
        ledger["held"].pop(key)
    return out


def old_root(hub: Path) -> Path:
    """退避先（ハブの raw-old/）。リンクやハブの外を指すものは使わない。"""
    base = Path(hub) / OLD
    if base.is_symlink() or (base.exists() and base.resolve() != Path(hub).resolve() / OLD):
        raise ValueError("退避先 raw-old にリンクは使えません")
    return base


def inside(base: Path, relative: str) -> Path:
    """base の中の相対パス。.. や絶対パス、途中のフォルダやファイル自体がリンクのものは拒む。"""
    path = Path(relative)
    if not relative or path.is_absolute() or ".." in path.parts:
        raise ValueError(f"不正な相対パスです: {relative}")
    current = base
    for part in path.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"途中にリンクがあります: {relative}")
    if not current.parent.resolve().is_relative_to(base.resolve()):
        raise ValueError(f"{base} の外を指しています: {relative}")
    return current


def staging_of(target: Path, run_id: str = "") -> Path:
    """移す途中の置き場（退避先と同じフォルダ。実行ごとに一意な名前。. で始まるので台帳に無いファイルとしては数えない）。"""
    return target.with_name(f".goalie-staging-{run_id}-{target.name}" if run_id else f".goalie-staging-{target.name}")


def same_volume(source: Path, folder: Path) -> bool:
    try:
        return os.stat(source).st_dev == os.stat(folder).st_dev
    except OSError:
        return False


class Held(OSError):
    """上書きの恐れがあるため、置き場に残して確認を待つ。"""


def place(source: Path, target: Path, *, owned: bool = False) -> None:
    """source を target へ移す（同じドライブの中だけ。コピーはしない）。target が既にあれば上書きせず FileExistsError。
    ハードリンクで target を作ってから source を消す。ハードリンクを使えない場所では、rename が既存の相手を上書きしない
    Windows か、goalie だけが書く退避先（owned、ロック中）に限って rename する。ほかは Held（置き場に残して止める）。"""
    try:
        os.link(source, target)
    except FileExistsError:
        raise
    except OSError as exc:
        if target.exists() or target.is_symlink():
            raise FileExistsError(str(target)) from exc
        if not WINDOWS and not owned:
            raise Held("ハードリンクを使えないため、上書きの恐れがある元の場所へは移しません") from exc
        os.rename(source, target)
        return
    source.unlink()


def take(source: Path, target: Path, expected: str, record: dict, problems: list[str]) -> str:
    """source を、同じドライブの退避先 target へ移す。まず移す途中の置き場へ rename して元を確保し、
    置き場の中身が expected なら退避先へ、違えば元へ戻す（元が作り直されていれば両方を残して止める）。
    "done" / "back"（元のまま） / "conflict" を返す。"""
    staging = Path(record["staging_path"])
    if not staging.exists():
        os.rename(source, staging)   # ここから先、書き込み中のツールの追記も staging 側に残る（失わない）
    if digest(staging) == expected:
        place(staging, target, owned=True)
        return "done"
    try:
        place(staging, source)   # 移している間に書き足された。元へ戻す（新しい元があれば上書きしない）
        return "back"
    except FileExistsError:
        problems.append(f"移している間に元が作り直されました。両方を残します: {record.get('kind')}/{record.get('relative')}")
        return "conflict"
    except Held as exc:
        problems.append(f"移している間に中身が変わりました。{exc}（置き場 {staging.name} に残します）: "
                        f"{record.get('kind')}/{record.get('relative')}")
        return "conflict"


def _paths(hub: Path, row: dict) -> tuple[Path, Path]:
    src, relative, moved = row.get("src"), row.get("relative"), row.get("moved_to")
    if not all(isinstance(value, str) and value for value in (src, relative, moved)):
        raise ValueError("退避台帳のパスが不正です")
    base = Path(src)
    if not base.is_absolute() or base.resolve() != base or not moved.startswith("raw-old/"):
        raise ValueError("退避台帳の経路が変わっています")
    if not any(kind == row.get("kind") and folder.resolve() == base for kind, folder in folders(hub)):
        raise ValueError("復元先が現在の生データの設定にありません")
    return inside(base, relative), inside(old_root(hub), moved.removeprefix("raw-old/"))


def settle(hub: Path, ledger: dict, problems: list[str]) -> bool:
    """途中で止まった移動（state が pending の記録）を、元・移す途中・退避先の実物に合わせて確定する。変えたら True。"""
    changed, keep = False, []
    for row in ledger["moved"]:
        if row.get("state") != "pending":
            keep.append(row)
            continue
        changed = True
        name = f"{row.get('kind')}/{row.get('relative')}"
        try:
            source, target = _paths(hub, row)
            recorded = row.get("staging", str(staging_of(target)))
            if not isinstance(recorded, str) or not recorded:
                raise ValueError("置き場のパスが不正です")
            staging = Path(recorded)
            if (staging.parent != target.parent or staging.is_symlink()
                    or not re.fullmatch(r"\.goalie-staging-(?:[0-9a-f]{12}-)?" + re.escape(target.name), staging.name)):
                raise ValueError("置き場のパスが不正です")
            if staging.exists() and target.exists() and os.path.samefile(staging, target):
                # 退避先の名前を付けた直後に止まった（同じ実体が 2 つの名前で残る）。置き場の名前だけ片付ける。
                intake.verify_private_git_path(target)
                if digest(target) != row.get("hash"):
                    raise ValueError("退避先の中身が記録と違います")
                staging.unlink()
                keep.append(dict(row, state="done"))
            elif staging.exists() and target.exists():
                problems.append(f"移す途中の置き場と退避先が別のファイルです。両方を残します: {name}")
                keep.append(dict(row, state="conflict"))
            elif staging.exists():
                intake.verify_private_git_path(target)
                state = take(source, target, str(row.get("hash")), dict(row, staging_path=str(staging)), problems)
                if state == "back":
                    continue   # 元のまま。記録を捨てる
                keep.append(dict(row, state=state))
            elif target.is_file() and digest(target) == row.get("hash") and not source.exists():
                keep.append(dict(row, state="done"))
            elif not target.exists() and source.exists():
                continue   # 移す前に止まった。記録を捨てて元のまま
            else:
                problems.append(f"元と退避先が食い違うため、両方を残します: {name}")
                keep.append(dict(row, state="conflict"))
        except (OSError, ValueError) as error:
            problems.append(f"記録を確定できません {name}: {error}")
            keep.append(row)
    ledger["moved"] = keep
    return changed


def orphans(hub: Path, ledger: dict) -> list[str]:
    """raw-old にあるのに台帳に無いファイル（restore では戻せないので知らせる）。"""
    base = old_root(hub)
    known = {str(row.get("moved_to", "")) for row in ledger["moved"]}
    found = []
    if base.is_dir():
        for path in sorted(base.rglob("*")):
            relative = path.relative_to(hub).as_posix()
            if path.is_file() and not path.name.startswith(".") and relative not in known:
                found.append(relative)
    return found


@contextmanager
def locked(hub: Path):
    """手動の実行と定期の実行が同じ台帳を同時に書かないようにする。"""
    lock = runner.result_export_lock(Path(hub) / LOCK)
    try:
        lock.__enter__()
    except (BlockingIOError, PermissionError) as exc:   # Windows はロック中だと PermissionError
        raise ValueError("ほかの退避・復元が動いています。終わってから実行してください") from exc
    try:
        yield
    finally:
        lock.__exit__(None, None, None)


def run(hub: Path, days: int = DAYS, dry_run: bool = True, now: dt.datetime | None = None) -> dict:
    if (hub / ".goalie/wiki-migration.json").exists():
        raise ValueError("Wiki の移行中です。ウィザードで復元してください")
    with locked(hub):
        return _run(hub, days, dry_run, now)


def _run(hub: Path, days: int, dry_run: bool, now: dt.datetime | None) -> dict:
    hub = Path(hub)
    now = now or _now()
    ledger = load_ledger(hub)
    problems = []
    base = old_root(hub)
    if not dry_run and settle(hub, ledger, problems):
        save_ledger(hub, ledger)
    rows = candidates(hub, days, now, ledger)
    moved = 0
    if not dry_run and rows:
        intake.ensure_gitignore(base, intake.INBOX_IGNORE)
    for row in rows if not dry_run else []:
        name = f"{row['kind']}/{row['relative']}"
        try:
            month = inside(base, now.strftime("%Y-%m"))
            target = inside(month, f"{row['kind']}/{row['relative']}")
            if target.exists():
                target = target.with_name(f"{target.stem}-{now.strftime('%H%M%S')}{target.suffix}")
            if target.exists():
                continue   # 上書きしない
            target.parent.mkdir(parents=True, exist_ok=True)
            inside(base, target.relative_to(base).as_posix())   # 作ったフォルダも含め、リンクが無いことを確かめる
            intake.verify_private_git_path(target)   # 元に触る前に、退避先が Git から外れていることを確かめる
            if not same_volume(row["path"], target.parent):
                if ledger.setdefault("held", {}).get(row["key"]) != "other-volume":
                    ledger["held"][row["key"]] = "other-volume"   # 知らせるのは一度だけ（候補として台帳に残す）
                    problems.append(f"別のドライブにあるため移しません（候補のまま）: {name}")
                continue
        except (OSError, ValueError) as exc:
            problems.append(f"移せません {name}: {exc}")
            continue
        record = {"kind": row["kind"], "src": row["src"].resolve().as_posix(), "relative": row["relative"],
                  "moved_to": target.relative_to(hub).as_posix(), "hash": row["hash"],
                  "staging": staging_of(target, uuid.uuid4().hex[:12]).as_posix(),
                  "at": now.isoformat(timespec="seconds"), "state": "pending"}
        ledger["moved"].append(record)
        save_ledger(hub, ledger)   # 元に触る前に予定を残す（途中で止まっても、次の回に確定できる）
        try:
            if digest(row["path"]) != row["hash"]:
                raise OSError("移す直前に中身が変わりました")
            state = take(row["path"], target, row["hash"], dict(record, staging_path=record["staging"]), problems)
        except (OSError, ValueError) as exc:
            problems.append(f"移せません {name}: {exc}")   # 他のツールが開いているなど
            settle(hub, ledger, problems)   # 実物に合わせる（元のままなら記録を捨てる）
            save_ledger(hub, ledger)
            continue
        if state == "back":
            ledger["moved"].remove(record)
            problems.append(f"移している間に中身が変わったため、元へ戻しました: {name}")
        else:
            record["state"] = state
            if state == "done":
                ledger["confirmed"].pop(row["key"], None)
                moved += 1
        save_ledger(hub, ledger)   # 1 件ごとに確定する
    if dry_run:
        problems.extend(f"途中で止まった退避があります（次の --move で確定）: {r.get('kind')}/{r.get('relative')}"
                        for r in ledger["moved"] if r.get("state") == "pending")
    else:
        save_ledger(hub, ledger)
    problems.extend(f"raw-old にあるのに台帳にありません（restore では戻せません）: {name}" for name in orphans(hub, ledger))
    if dry_run:
        save_ledger(hub, ledger)
    return {"moved": moved, "rows": rows, "state": "dry-run" if dry_run else "moved", "problems": problems}


def restore(hub: Path, month: str = "") -> tuple[int, list[str]]:
    if (hub / ".goalie/wiki-migration.json").exists():
        raise ValueError("Wiki の移行中です。ウィザードで復元してください")
    with locked(hub):
        return _restore(hub, month)


def _restore(hub: Path, month: str = "") -> tuple[int, list[str]]:
    """退避した生データを元の場所へ戻す。中身を確かめ、元の場所に同じ名前があれば上書きせず、戻せなかったものとして返す。
    1 件ごとに台帳を確定する。"""
    hub = Path(hub)
    ledger = load_ledger(hub)
    blocked = []
    if settle(hub, ledger, blocked):
        save_ledger(hub, ledger)
    back = 0
    for row in list(ledger["moved"]):
        moved_to = str(row.get("moved_to", ""))
        if row.get("state", "done") != "done" or (month and not moved_to.startswith(f"{OLD.as_posix()}/{month}/")):
            continue
        name = f"{row.get('kind')}/{row.get('relative')}"
        try:
            target, source = _paths(hub, row)
            if not source.is_file() or digest(source) != row.get("hash"):
                raise OSError("退避先が無いか、中身が記録と違います")
            target.parent.mkdir(parents=True, exist_ok=True)
            place(source, target)   # 元の場所に同じ名前があれば上書きしない
        except FileExistsError:
            blocked.append(f"{name}（元の場所に同じ名前があります）")
            continue
        except (OSError, ValueError) as error:
            blocked.append(f"{name}（{error}）")
            continue
        ledger["moved"].remove(row)
        back += 1
        save_ledger(hub, ledger)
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
                print(f"raw_cleanup: 戻せません: {name}", file=sys.stderr)
            return 1 if blocked else 0
        result = run(Path(args.dir), args.days, dry_run=not args.move)
    except (OSError, ValueError) as error:
        print(f"raw_cleanup: {error}", file=sys.stderr)
        return 1
    for row in result["rows"]:
        print(f"raw_cleanup: 候補 {row['kind']}/{row['relative']}（投稿 {row['posts']} 件）")
    for line in result["problems"]:
        print(f"raw_cleanup: {line}", file=sys.stderr)
    print(f"raw_cleanup: 候補 {len(result['rows'])} 件・移した {result['moved']} 件")
    return 0


if __name__ == "__main__":
    sys.exit(main())
