"""情報インテークの置き場（ルート）を読み書きし、配下の Markdown を項目として扱う。

項目は共通形式（schema_version 1）の frontmatter を持つ。アダプタ（取り込み DAG・teams_adapter など）が
write_item・delete_item で書き、goalie の読み手（フィード・印付け・原文の保管・候補収集）はこの形式だけを読む。
必須: schema_version・source・external_id（変わらない ID）・operation（upsert か delete）・observed_at、
upsert は本文も必須。任意: thread_id（source の中で解釈）・posted_at（不明なら空。取り込み時刻で埋めない）・author・url・
channel、出どころの connection・adapter・origin・origin_hash・thread_rule（thread_id をどの決まりで作ったか）。
schema_version の無い古い項目も upsert として読む。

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
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import layout

CONFIG = Path(".goalie/intake.json")
SCHEMA_VERSION = "1"
OPERATIONS = ("upsert", "delete")
FIELDS = ("status", "assignee", "due_at", "url", "needs_reply", "thread_id", "channel", "author", "posted_at",
          "observed_at", "connection", "adapter", "origin", "origin_hash", "thread_rule")
MARKS = ("assignee", "due_at", "needs_reply")   # 印付け（intake_mark.py）が書く欄
TRUE = {"true", "yes"}
# 資格情報らしい名前のファイル・フォルダは走査しない（discovery と同じ考え方）。
PRIVATE_NAME = re.compile(
    r"(?:^|[._ -])(?:credentials?|secrets?|passwords?|tokens?|private[-_ ]key|api[-_ ]key|id_rsa|id_ed25519)(?:$|[._ -])",
    re.I,
)
PRIVATE_SUFFIXES = {".pem", ".key", ".pfx", ".p12", ".kdbx"}
# Teams の生データ（1 スレッド 1 日 1 ファイル）の type。生データは goalie の inbox の外に置き、teams_adapter が
# 共通形式に変換して書く。誤って inbox に置かれても項目としては読まない。
EXPORT_TYPES = ("teams-channel", "teams-chat")


def is_export(meta: dict) -> bool:
    """変換前の Teams の書き出しか。source のあるファイルは取り込み済みの項目として扱う。"""
    return meta.get("type", "").strip() in EXPORT_TYPES and not meta.get("source", "").strip()


def read_root(hub: Path) -> Path | None:
    path = layout.at(Path(hub), CONFIG)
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


# 情報インテークは共有する前の作業領域。チャネルを含めて全件を除外する。
# Wiki は private/ を非共有領域とし、旧 Teams チャットの位置も保護する。
INBOX_IGNORE = ("/*", "!/.gitignore")
WIKI_IGNORE = ("/private/", "/memory/", "/persona/", "/sources/teams/teams_chat_*/", "/sources/teams/teams_chat/")
MIXED_VAULT_IGNORE = ("/agent/",)
MIXED_HUB_IGNORE = ("/intake-old/", "/intake-restored/", "/raw-old/", "/.goalie/", "/.copilot-jobs/")


def private_chat(source: str, channel: str) -> bool:
    return source.casefold() == "teams" and channel.casefold().startswith(("teams/chat/", "chat/"))


def gitignore_content(root: Path, rules: tuple[str, ...]) -> tuple[Path, bytes, bytes]:
    """手書きを保持し、管理ブロックを一度だけ末尾に加える。"""
    path = Path(root) / ".gitignore"
    if path.is_symlink():
        raise ValueError("Git 除外の .gitignore がリンクです")
    original = path.read_bytes() if path.exists() else b""
    block = ("# Goalie: private intake (do not commit)\n" + "\n".join(rules) + "\n").encode("utf-8")
    # CRLF の既存ルールも認識する。
    normalized = original.replace(b"\r\n", b"\n")
    if block in normalized:
        return path, original, original
    return path, original, original + (b"\n" if original and not original.endswith(b"\n") else b"") + block


def ensure_gitignore(root: Path, rules: tuple[str, ...]) -> None:
    path, before, after = gitignore_content(root, rules)
    if before != after:
        _atomic_write(path, after)


def git_for(root: Path) -> str | None:
    parent = root.resolve()
    if not any((folder / ".git").is_file() or (folder / ".git/HEAD").is_file()
               for folder in (parent, *parent.parents)):
        return None  # 現在 Git 管理外
    git = shutil.which("git")
    if not git:
        raise ValueError("非共有データの Git 除外を確認できません。Git を利用可能にしてください")
    return git


def tracked_ignored(root: Path) -> bool:
    """Git から除外されていても索引上で追跡中のファイルがあるか（名前は出さない）。"""
    git = git_for(root)
    if not git or not root.is_dir():
        return False
    result = subprocess.run([git, "-C", str(root), "ls-files", "-z", "-ci", "--exclude-standard", "--", "."],
                            capture_output=True, check=False)
    if result.returncode != 0:
        raise ValueError("Git の既存追跡を確認できません")
    return bool(result.stdout)


def verify_private_git_path(path: Path) -> None:
    """既存追跡・再包含・別の Git リポジトリなどを検知。Git 履歴や索引は変更しない。"""
    parent = path.parent.resolve()
    git = git_for(parent)
    if not git:
        return  # 今は Git 管理外。今後のため ignore は既に用意している。
    result = subprocess.run([git, "-C", str(parent), "check-ignore", "-q", "--", path.name],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    if result.returncode != 0:
        raise ValueError("非共有データの保存先が Git で除外されていません（既存追跡・再包含も確認してください）")


def write_root(hub: Path, root: Path | str) -> Path:
    path = layout.at(Path(hub), CONFIG)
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
            fields[key] = value.encode("utf-8", "replace").decode("utf-8")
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
    try:
        return moment.astimezone().timestamp()
    except (OSError, OverflowError, ValueError):
        return float("-inf")


def _private(name: str) -> bool:
    return bool(PRIVATE_NAME.search(name)) or any(s.lower() in PRIVATE_SUFFIXES for s in Path(name).suffixes)


def _files(root: Path, suffixes: tuple[str, ...] = (".md",)):
    base = root.resolve()
    for folder, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs
                         if not d.startswith(".") and not _private(d) and not Path(folder, d).is_symlink())
        for name in sorted(names):
            if name.startswith(".") or not name.lower().endswith(suffixes) or _private(name):
                continue
            path = Path(folder) / name
            try:
                real = path.resolve()
            except (OSError, RuntimeError):
                continue
            if real.is_relative_to(base) and real.is_file():
                yield path


def problems(meta: dict, body: str) -> list[str]:
    """共通形式に合わない点。schema_version の無い古い項目は source と external_id だけ確かめる。"""
    found = []
    version = meta.get("schema_version", "").strip()
    if version and version != SCHEMA_VERSION:
        found.append(f"schema_version {version} は読めません（{SCHEMA_VERSION} のみ）")
    for key in ("source", "external_id"):
        if not meta.get(key, "").strip():
            found.append(f"{key} がありません")
    if version:
        operation = meta.get("operation", "").strip()
        if operation not in OPERATIONS:
            found.append("operation は upsert か delete です")
        if not meta.get("observed_at", "").strip():
            found.append("observed_at がありません")
        if operation == "upsert" and not body.strip():
            found.append("upsert には本文が要ります")
    return found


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
        meta, body = parse_frontmatter(text)
        if is_export(meta):
            continue
        content_hash = hashlib.sha256(raw).hexdigest()
        source, external_id = meta.get("source", ""), meta.get("external_id", "")
        identity = f"{source}:{external_id}" if source and external_id else f"hash:{content_hash}"
        if meta.get("schema_version") and problems(meta, body):
            continue   # 共通形式を名乗るのに欠けがある項目は読まない（intake.py check で一覧できる）
        deleted = meta.get("operation", "").strip() == "delete"
        item = {
            "identity": identity, "source": source, "external_id": external_id,
            "title": meta.get("title") or path.stem, "status": "removed" if deleted else meta.get("status", ""),
            "assignee": meta.get("assignee", ""), "due_at": meta.get("due_at", ""),
            "updated_at": meta.get("updated_at", ""), "url": meta.get("url", ""),
            "needs_reply": meta.get("needs_reply", "").strip().lower() in TRUE,
            "thread_id": meta.get("thread_id", ""), "thread_rule": meta.get("thread_rule", ""),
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


def check(root: Path) -> list[tuple[str, list[str]]]:
    """共通形式（schema_version のある項目）で欠けのあるファイル。"""
    bad = []
    for path in _files(Path(root)):
        loaded = _read(path)
        if loaded is None:
            continue
        meta, body = parse_frontmatter(loaded[0])
        if meta.get("schema_version") and (found := problems(meta, body)):
            bad.append((str(path), found))
    return bad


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
    if not body.strip():
        raise ValueError("本文が空です（消すときは delete_item を使います）")
    meta = {"schema_version": SCHEMA_VERSION, "source": source, "external_id": external_id, "operation": "upsert",
            "title": title, "status": "open"}
    for key, value in (fields or {}).items():
        if key not in FIELDS:
            raise ValueError(f"未対応の項目です: {key}")
        if key == "needs_reply":
            if value:
                meta[key] = "true"
        elif value:
            meta[key] = str(value)
    meta = {key: " ".join(str(value).splitlines()) for key, value in meta.items()}
    ensure_gitignore(Path(root), INBOX_IGNORE)
    verify_private_git_path(path)
    existing = _read(path) if path.is_file() else None
    old, old_body = parse_frontmatter(existing[0]) if existing is not None else ({}, None)
    # Windows のエディタが改行を CRLF にしても同じ本文とみなす（書き直すと LF に戻る）。
    if old_body is not None and old_body.replace("\r\n", "\n") == body.replace("\r\n", "\n"):
        meta.update(_kept_marks(old, meta))
    meta["body_hash"] = hashlib.sha256(body.encode("utf-8")).hexdigest()
    if moved_key(f"{source}:{external_id}", version_hash(meta, body)) in moved(Path(root)):
        return path   # 片付けで退避した同じ版は書き直さない（intake_cleanup）。本文・担当・期限などが変われば新しい写しとして書く
    return _store(path, meta, body, existing, old, old_body)


def version_hash(meta: dict, body: str) -> str:
    """写しの版。本文と、アダプタが書いた欄（題・担当・期限など）から作る。observed_at・印付けの印・状態は除く
    （状態は取り込んだ後に完了へ変わるので、同じ写しを取り込み直さないよう比べない）。
    退避した写しと同じ版かを比べるのに使う（片付けは写しの frontmatter から、write_item は今回の入力から）。"""
    marked = set(meta.get("marked_keys", "").split(",")) if "marked_keys" in meta else (
        set(MARKS) if meta.get("marked_by") == "copilot" else set())
    keys = ("title",) + tuple(key for key in FIELDS if key not in ("observed_at", "status"))
    data = {key: str(meta[key]) for key in keys if key not in marked and str(meta.get(key, "")).strip()}
    data["body"] = body.replace("\r\n", "\n")
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


MOVED = ".goalie-moved.json"      # 片付けで退避した写しの記録（ルート直下。名前が . で始まるので項目としては読まない）
_moved_cache: dict = {}


def moved_key(identity: str, version: str) -> str:
    """退避の記録のキー。同じ投稿の版ごとに 1 件（A 版と編集後の B 版を別々に退避しても上書きしない）。"""
    return f"{identity}#{version}"


def checked_path(root: Path, relative: str) -> Path:
    """退避・復元でリンクや親ディレクトリを経由しない。"""
    path = Path(relative)
    if not path.parts or path.anchor or ".." in path.parts or root.is_symlink() or "\0" in relative:
        raise ValueError("退避・復元のパスが不正です")
    for part in path.parts:
        root = root / part
        if root.is_symlink():
            raise ValueError("退避・復元にリンクは使えません")
    return root


def latest_moved(entries: dict, identity: str) -> dict | None:
    """その投稿の、いちばん新しく退避した版の記録。"""
    rows = [row for row in entries.values() if isinstance(row, dict) and row.get("identity") == identity]
    return max(rows, key=lambda row: (str(row.get("at", "")), row.get("order") if type(row.get("order")) is int else 0), default=None)


def moved(root: Path) -> dict:
    """退避した写し（同一性＋版 → 同一性・版・退避先・日時）。intake_cleanup が書き、write_item が読む。"""
    path = Path(root) / MOVED
    try:
        stamp = path.stat().st_mtime_ns
    except OSError:
        return {}
    cached = _moved_cache.get(str(path))
    if cached and cached[0] == stamp:
        return cached[1]
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    entries = data.get("items", {}) if isinstance(data, dict) else {}
    entries = entries if isinstance(entries, dict) else {}
    _moved_cache[str(path)] = (stamp, entries)
    return entries


def _store(path: Path, meta: dict, body: str, existing, old: dict, old_body) -> Path:
    """内容（updated_at・observed_at を除く）が同じなら書かない。observed_at は無ければ書いた時刻。"""
    now = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    observed = meta.pop("observed_at", "") or now
    if existing is not None:
        old.pop("updated_at", None)
        old.pop("observed_at", None)
        if old == meta and old_body == body:
            return path
    meta["observed_at"] = observed
    meta["updated_at"] = now
    _atomic_write(path, (_render(meta) + body).encode("utf-8"))
    return path


def delete_item(root: Path, subfolder: str, *, source: str, external_id: str, observed_at: str = "") -> Path:
    """元で消えたと分かった項目を operation: delete にする（明示の削除だけ。入力に無いだけでは呼ばない）。

    ファイルは消さず、本文を除いて残す。印付けの印も外す。無ければ削除の記録だけを書く。
    """
    if not source.strip() or not external_id.strip():
        raise ValueError("source と external_id を指定してください")
    folder = _subfolder(Path(root), subfolder)
    path = folder / _filename(source, external_id)
    ensure_gitignore(Path(root), INBOX_IGNORE)
    verify_private_git_path(path)
    existing = _read(path) if path.is_file() else None
    old, old_body = parse_frontmatter(existing[0]) if existing is not None else ({}, None)
    keep = ("thread_id", "channel", "author", "posted_at", "url")
    meta = {"schema_version": SCHEMA_VERSION, "source": source, "external_id": external_id, "operation": "delete",
            "title": old.get("title") or external_id, "status": "removed"}
    meta.update({key: old[key] for key in keep if old.get(key)})
    if observed_at:
        meta["observed_at"] = " ".join(str(observed_at).splitlines())
    return _store(path, meta, "", existing, dict(old), old_body)


def main(argv: list[str] | None = None, *, prog=None) -> int:
    parser = argparse.ArgumentParser(prog=prog, description="情報インテークの項目を一覧・書き込みする")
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
    write.add_argument("--posted-at", default="", help="投稿日時（ISO 8601、タイムゾーン付き）。不明なら付けない")
    write.add_argument("--observed-at", default="", help="アダプタが元で見た日時（既定は書いた時刻）")
    delete = commands.add_parser("delete", help="元で消えた項目を operation: delete にする（明示の削除だけ）")
    delete.add_argument("--subfolder", default="")
    delete.add_argument("--source", required=True)
    delete.add_argument("--external-id", required=True)
    delete.add_argument("--observed-at", default="")
    commands.add_parser("check", help="共通形式に合わない項目を一覧する（合わない項目は読み手が読まない）")
    write.add_argument("--body-file", required=True, help="本文のファイル。- で標準入力")
    args = parser.parse_args(argv)
    try:
        root = read_root(Path(args.dir))
        if args.command == "list":
            print(json.dumps(scan(root) if root else [], ensure_ascii=False, indent=2))
            return 0
        if args.command == "check":
            bad = check(root) if root else []
            for path, found in bad:
                print(f"{path}: {'・'.join(found)}")
            return 1 if bad else 0
        if root is None:
            raise ValueError(f"{layout.at(Path(args.dir), CONFIG)} がありません。初期設定で情報インテークのルートを決めてください")
        if args.command == "delete":
            print(delete_item(root, args.subfolder, source=args.source, external_id=args.external_id,
                              observed_at=args.observed_at))
            return 0
        if args.body_file == "-":
            body = sys.stdin.buffer.read().decode("utf-8-sig")
        else:
            body = Path(args.body_file).read_text(encoding="utf-8-sig")
        fields = {"status": args.status, "assignee": args.assignee, "due_at": args.due_at,
                  "url": args.url, "needs_reply": args.needs_reply, "thread_id": args.thread_id,
                  "channel": args.channel, "author": args.author, "posted_at": args.posted_at,
                  "observed_at": args.observed_at}
        print(write_item(root, args.subfolder, source=args.source, external_id=args.external_id,
                         title=args.title, body=body, fields=fields))
        return 0
    except (OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
