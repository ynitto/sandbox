"""情報インテークの置き場（ルート）を読み書きし、配下の Markdown を項目として扱う。

ルートは hub/.goalie/intake.json の {"root": "<絶対パス>"} だけで決まる。
取り込み DAG（クローラ）と goalie は同じファイルを読む。ルート配下のフォルダ名と深さは自由で、
項目の同一性はパスではなく frontmatter の source と external_id で決める。
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path

CONFIG = Path(".goalie/intake.json")
FIELDS = ("status", "assignee", "due_at", "url", "needs_reply", "thread_id", "channel", "author", "posted_at")
MARKS = ("assignee", "due_at", "needs_reply")   # 印付け（intake_mark.py）が書く欄
TRUE = {"true", "yes"}
# 資格情報らしい名前のファイル・フォルダは走査しない（discovery と同じ考え方）。
PRIVATE_NAME = re.compile(
    r"(?:^|[._ -])(?:credentials?|secrets?|passwords?|tokens?|private[-_ ]key|api[-_ ]key|id_rsa|id_ed25519)(?:$|[._ -])",
    re.I,
)
PRIVATE_SUFFIXES = {".pem", ".key", ".pfx", ".p12", ".kdbx"}
# Teams の書き出し（1 スレッド 1 日 1 ファイル）の type。この形のファイルは項目として読まず、
# intake_import.sync_inbox が投稿ごとの項目に変換したものを読む（元のファイルは書き換えない）。
EXPORT_TYPES = ("teams-channel", "teams-chat")


def is_export(meta: dict) -> bool:
    """変換前の Teams の書き出しか。source のあるファイルは取り込み済みの項目として扱う。"""
    return meta.get("type", "").strip() in EXPORT_TYPES and not meta.get("source", "").strip()


def read_root(hub: Path) -> Path | None:
    path = Path(hub) / CONFIG
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path} を読めません ({type(exc).__name__})") from exc
    root = data.get("root") if isinstance(data, dict) else None
    if not isinstance(root, str) or not root.strip():
        raise ValueError(f"{path} には {{\"root\": \"<絶対パス>\"}} を指定してください")
    if not Path(root).is_absolute():
        raise ValueError(f"{path} の root は絶対パスで指定してください")
    return Path(root)


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix="." + path.name + ".", delete=False) as stream:
        temp = Path(stream.name)
        stream.write(data)
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def write_root(hub: Path, root: Path | str) -> Path:
    path = Path(hub) / CONFIG
    text = json.dumps({"root": str(Path(root).absolute())}, ensure_ascii=False, indent=2) + "\n"
    _atomic_write(path, text.encode("utf-8"))
    return path


def parse_frontmatter(text: str) -> tuple[dict, str]:
    """--- で囲んだ冒頭の key: value（文字列のみ）と本文を返す。"""
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return {}, text
    fields = {}
    for number, line in enumerate(lines[1:], 1):
        if line.strip() in ("---", "..."):
            return fields, "".join(lines[number + 1:])
        match = re.match(r"^([\w-]+)\s*:\s*(.*?)\s*$", line)
        if not match or not match[2]:
            continue
        key, value = match.groups()
        if value.startswith('"'):
            try:
                value = json.loads(value)
            except ValueError:
                value = value.strip('"')
        elif value.startswith("'") and value.endswith("'") and len(value) > 1:
            value = value[1:-1]
        if isinstance(value, str):
            fields[key] = value
    return {}, text


def _read(path: Path) -> tuple[str, bytes] | None:
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    if b"\0" in raw:
        return None
    try:
        return raw.decode("utf-8-sig"), raw
    except UnicodeDecodeError:
        return None


def _timestamp(value: str) -> float:
    try:
        moment = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return float("-inf")
    if moment.tzinfo is None:
        moment = moment.astimezone()
    return moment.timestamp()


def _private(name: str) -> bool:
    return bool(PRIVATE_NAME.search(name)) or any(s.lower() in PRIVATE_SUFFIXES for s in Path(name).suffixes)


def _files(root: Path):
    base = root.resolve()
    for folder, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs
                         if not d.startswith(".") and not _private(d) and not Path(folder, d).is_symlink())
        for name in sorted(names):
            if name.startswith(".") or not name.lower().endswith(".md") or _private(name):
                continue
            path = Path(folder) / name
            try:
                real = path.resolve()
            except (OSError, RuntimeError):
                continue
            if real.is_relative_to(base) and real.is_file():
                yield path


def scan(root: Path) -> list[dict]:
    root = Path(root)
    if not root.is_dir():
        return []
    best: dict[str, tuple[tuple[float, float], dict]] = {}
    for path in _files(root):
        loaded = _read(path)
        if loaded is None:
            continue
        text, raw = loaded
        meta, _ = parse_frontmatter(text)
        if is_export(meta):
            continue
        content_hash = hashlib.sha256(raw).hexdigest()
        source, external_id = meta.get("source", ""), meta.get("external_id", "")
        identity = f"{source}:{external_id}" if source and external_id else f"hash:{content_hash}"
        item = {
            "identity": identity, "source": source, "external_id": external_id,
            "title": meta.get("title") or path.stem, "status": meta.get("status", ""),
            "assignee": meta.get("assignee", ""), "due_at": meta.get("due_at", ""),
            "updated_at": meta.get("updated_at", ""), "url": meta.get("url", ""),
            "needs_reply": meta.get("needs_reply", "").strip().lower() in TRUE,
            "thread_id": meta.get("thread_id", ""),
            "path": str(path), "content_hash": content_hash,
        }
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        rank = (_timestamp(item["updated_at"]), mtime)
        if identity not in best or rank > best[identity][0]:
            best[identity] = (rank, item)
    return [best[key][1] for key in sorted(best)]


def _subfolder(root: Path, subfolder: str) -> Path:
    """ルート配下のフォルダを 1 段ずつ作り、シンボリックリンクやルート外への逃げを拒む。"""
    relative = Path(subfolder or ".")
    if relative.is_absolute() or relative.anchor or ".." in relative.parts:
        raise ValueError("subfolder にはルートからの相対フォルダを指定してください")
    root.mkdir(parents=True, exist_ok=True)
    folder = root
    for part in relative.parts:
        folder = folder / part
        if folder.is_symlink():
            raise ValueError(f"subfolder にシンボリックリンクは使えません: {folder}")
        folder.mkdir(exist_ok=True)
    if not folder.resolve().is_relative_to(root.resolve()):
        raise ValueError("subfolder がルートの外を指しています")
    return folder


def _filename(source: str, external_id: str) -> str:
    """読める ID に source と external_id の短いハッシュを足す。AAM/1 と AAM_1 が同じ名前にならない。"""
    digest = hashlib.sha256((source + "\0" + external_id).encode("utf-8")).hexdigest()
    name = re.sub(r"[^\w.-]+", "_", external_id).strip("._")[:100]
    return (f"{name}-{digest[:8]}" if name else digest[:16]) + ".md"


def _render(fields: dict) -> str:
    lines = [f"{key}: {json.dumps(value, ensure_ascii=False)}" for key, value in fields.items()]
    return "---\n" + "\n".join(lines) + "\n---\n"


def _kept_marks(old: dict, meta: dict) -> dict:
    """印付け（intake_mark.py）が足した印のうち、今回の入力に無い欄を書き直し後も残す。

    本文が同じときだけ呼ぶ。本文が変わったら印は捨て、新しい本文として判定し直させる。
    残すのは marked_keys に記録された欄だけ（元の値が消えたのを印と取り違えない）。
    marked_keys の無い古いファイルは、marked_by: copilot なら 3 つの欄を印とみなす。
    """
    if "marked_keys" in old:
        keys = [key for key in old["marked_keys"].split(",") if key in MARKS]
    elif old.get("marked_by") == "copilot":
        keys = [key for key in MARKS if key in old]
    else:
        return {}
    kept = {key: old[key] for key in keys if old.get(key) and key not in meta}
    if not kept:
        return {}
    if "marked_by" in old:
        kept["marked_by"] = old["marked_by"]
    if "marked_keys" in old:
        kept["marked_keys"] = ",".join(kept_key for kept_key in MARKS if kept_key in kept)
    return kept


def write_item(root: Path, subfolder: str, *, source: str, external_id: str, title: str, body: str,
               fields: dict | None = None) -> Path:
    """1 項目を書き出す。同じ入力なら同じパスに置き、内容が同じなら書き換えない。

    本文が同じなら、印付けが足した印は今回の入力に無い欄だけ残す（_kept_marks）。
    """
    if not source.strip():
        raise ValueError("source を指定してください")
    folder = _subfolder(Path(root), subfolder)
    path = folder / _filename(source, external_id)
    meta = {"source": source, "external_id": external_id, "title": title, "status": "open"}
    for key, value in (fields or {}).items():
        if key not in FIELDS:
            raise ValueError(f"未対応の項目です: {key}")
        if key == "needs_reply":
            if value:
                meta[key] = "true"
        elif value:
            meta[key] = str(value)
    meta = {key: " ".join(str(value).splitlines()) for key, value in meta.items()}
    existing = _read(path) if path.is_file() else None
    old, old_body = parse_frontmatter(existing[0]) if existing is not None else ({}, None)
    # Windows のエディタが改行を CRLF にしても同じ本文とみなす（書き直すと LF に戻る）。
    if old_body is not None and old_body.replace("\r\n", "\n") == body.replace("\r\n", "\n"):
        meta.update(_kept_marks(old, meta))
    meta["body_hash"] = hashlib.sha256(body.encode("utf-8")).hexdigest()
    if existing is not None:
        old.pop("updated_at", None)
        if old == meta and old_body == body:
            return path
    meta["updated_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    _atomic_write(path, (_render(meta) + body).encode("utf-8"))
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="情報インテークの項目を一覧・書き込みする")
    parser.add_argument("--dir", required=True, help="ハブのフォルダ")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="ルート配下の項目を JSON で表示")
    write = commands.add_parser("write", help="1 項目を書き込み、パスを表示")
    write.add_argument("--subfolder", default="")
    write.add_argument("--source", required=True)
    write.add_argument("--external-id", required=True)
    write.add_argument("--title", required=True)
    write.add_argument("--status", default="open")
    write.add_argument("--assignee", default="")
    write.add_argument("--due-at", default="")
    write.add_argument("--url", default="")
    write.add_argument("--needs-reply", action="store_true")
    write.add_argument("--thread-id", default="", help="同じスレッドの投稿をまとめる ID（親投稿の external_id など）")
    write.add_argument("--channel", default="", help="チャンネル名（無ければルートからのフォルダ）")
    write.add_argument("--author", default="")
    write.add_argument("--posted-at", default="", help="投稿日時（ISO 8601、タイムゾーン付き）")
    write.add_argument("--body-file", required=True, help="本文のファイル。- で標準入力")
    args = parser.parse_args(argv)
    try:
        root = read_root(Path(args.dir))
        if args.command == "list":
            print(json.dumps(scan(root) if root else [], ensure_ascii=False, indent=2))
            return 0
        if root is None:
            raise ValueError(f"{Path(args.dir) / CONFIG} がありません。初期設定で情報インテークのルートを決めてください")
        if args.body_file == "-":
            body = sys.stdin.buffer.read().decode("utf-8-sig")
        else:
            body = Path(args.body_file).read_text(encoding="utf-8-sig")
        fields = {"status": args.status, "assignee": args.assignee, "due_at": args.due_at,
                  "url": args.url, "needs_reply": args.needs_reply, "thread_id": args.thread_id,
                  "channel": args.channel, "author": args.author, "posted_at": args.posted_at}
        print(write_item(root, args.subfolder, source=args.source, external_id=args.external_id,
                         title=args.title, body=body, fields=fields))
        return 0
    except (OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
