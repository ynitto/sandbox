#!/usr/bin/env python3
# 正本は tools/knowledge-notes/knowledge_notes.py。goalie 側の写し（tools/goalie/knowledge_notes.py）は
# sync_copy.py で同期するので、直接編集しない。
"""ソースごとの外部アダプタが渡す投稿を、Vault の Wiki のスレッドノートに書く共通の書き込み・検査の部品。

設計: docs/plans/2026-12-25-goalie-knowledge-intake-design.md

アダプタ（Teams・メール・会議など、ソースごと）は取得と解析だけをして、決まった形の JSON（バッチ）をこの部品に渡す。
この部品が契約の決まり（ID・版・共有区分・所属の変更・原子的な保存・受領と稼働の記録）を守ってノートを書く。
goalie などの読み手は、ノートと稼働の記録だけを読み、ソースごとの形式は知らない。モデル・ネットワークは使わない。

バッチ（schema "kn/1"）:

    {"schema": "kn/1", "adapter": {"name": "teams-ref", "version": "1"}, "source": "teams", "scope": "contoso",
     "observed_at": "2026-12-25T10:00:00+09:00", "range": {"from": "...", "to": "..."},
     "posts": [{"message_id": "1712", "thread_id": "1700", "posted_at": "2026-12-25T09:58:00+09:00",
                "author": "山田", "body": "本文", "url": "", "channel": "teams/開発/general",
                "visibility": "private", "operation": "upsert"}]}

- 投稿の正本の ID は source＋scope＋message_id、版は本文のハッシュ。thread_id は「どのノートに入るか」だけ。
- はっきり削除（operation: delete）と書かれた投稿だけ削除の跡を残す。入力に無いだけの投稿は消さない。
- 古い取得（observed_at が前回より古い）で、新しい編集や削除を巻き戻さない。
- 所属（thread_id）が変わった投稿は節を移し、変更を membership.jsonl に残す（アダプタを作り直しても Wiki から戻せる）。
- ノートの共有区分は投稿のうち最も厳しいもの。共有のノートに非共有の投稿が来たら、そのスレッドは保留して知らせる。
- 書き手は 1 つ（Wiki ごとのロック）。ノートは一時ファイルに書いてから置き換える。
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import hashlib
import json
import os
import re
import sys
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import quote, unquote

VERSION = "1.1.0"
SCHEMA = "kn/1"
SUPPORTED_SCHEMAS = (SCHEMA,)
STATE_DIR = ".knowledge-notes"   # Wiki 直下。Git から外す
OPERATIONS = ("upsert", "delete")
VISIBILITIES = ("shared", "private")
DELETED = "（削除された投稿）"
PREAMBLE = "<!-- knowledge-notes が外部アダプタの入力から機械的に書いた原文。手で編集しない（次の実行で書き直す）。 -->\n"
MARKER = re.compile(r"^<!-- kn-post ([0-9a-f]{16}) ([0-9a-f]{12}|-) (\S+) (\S+) (\S+) -->$", re.M)
WIKI_IGNORE = ("/private/", f"/{STATE_DIR}/")
LOCK_STALE_SECONDS = 600
OVERDUE_FACTOR = 2   # 宣言した間隔の何倍成功が無ければ「止まっている」とするか


class ContractError(ValueError):
    """バッチやノートが契約に合わない。"""


class Unsupported(ContractError):
    """対応していない schema。読み飛ばさず保留する。"""


# ---- 小さな道具 ----

def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def slug(text: str) -> str:
    value = re.sub(r"[^\w.-]+", "_", text).strip("._")[:60]
    return value or sha(text)[:12]


def now_iso() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def parse_time(value: str) -> dt.datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        moment = dt.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.astimezone()


def post_key(source: str, scope: str, message_id: str) -> str:
    return sha(f"{source}\0{scope}\0{message_id}")[:16]


def body_version(body: str) -> str:
    return sha(body.replace("\r\n", "\n"))[:12]


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix="." + path.name + ".", delete=False) as stream:
        temp = Path(stream.name)
        stream.write(data)
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as error:
        raise ContractError(f"{path} を読めません ({type(error).__name__})") from error


def write_json(path: Path, data) -> None:
    atomic_write(path, (json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8"))


def ensure_gitignore(wiki: Path) -> None:
    path = wiki / ".gitignore"
    if path.is_symlink():
        raise ContractError("Wiki の .gitignore がリンクです")
    original = path.read_text(encoding="utf-8") if path.exists() else ""
    lines = set(original.replace("\r\n", "\n").split("\n"))
    missing = [rule for rule in WIKI_IGNORE if rule not in lines]
    if missing:
        text = original + ("" if not original or original.endswith("\n") else "\n")
        atomic_write(path, (text + "# knowledge-notes: private sources and state\n" + "\n".join(missing) + "\n").encode("utf-8"))


def state_dir(wiki: Path) -> Path:
    path = wiki / STATE_DIR
    if path.is_symlink():
        raise ContractError(f"{path} にリンクは使えません")
    return path


def check_wiki(wiki: Path) -> Path:
    wiki = Path(wiki)
    if not wiki.is_absolute():
        raise ContractError("Wiki は絶対パスで指定してください")
    if not wiki.is_dir():
        raise ContractError(f"Wiki のフォルダがありません: {wiki}")
    for part in ("sources", "private", STATE_DIR):
        if (wiki / part).is_symlink():
            raise ContractError(f"Wiki の {part} にリンクは使えません")
    if any(part.lower().startswith("onedrive") for part in wiki.resolve().parts):
        raise ContractError("同期フォルダ（OneDrive）の中には書きません。Vault は同期対象外の場所に置いてください")
    return wiki


@contextlib.contextmanager
def writer_lock(wiki: Path):
    """Wiki ごとに書き手を 1 つにする。古いロック（10 分以上）は取り直す。"""
    folder = state_dir(wiki)
    folder.mkdir(parents=True, exist_ok=True)
    lock = folder / "lock"
    for _ in range(50):
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                if time.time() - lock.stat().st_mtime > LOCK_STALE_SECONDS:
                    lock.unlink(missing_ok=True)
                    continue
            except FileNotFoundError:
                continue
            time.sleep(0.1)
            continue
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        try:
            yield
        finally:
            lock.unlink(missing_ok=True)
        return
    raise ContractError("ほかの書き込みが終わりません（.knowledge-notes/lock）")


# ---- 契約の検査 ----

def _text(value, name: str, problems: list, *, required=True, single_line=True) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        problems.append(f"{name} は文字列にしてください")
        return ""
    if "\0" in value or (single_line and ("\n" in value or "\r" in value)):
        problems.append(f"{name} に使えない文字があります")
    if required and not value.strip():
        problems.append(f"{name} がありません")
    return value


def batch_problems(batch) -> list[str]:
    """バッチが契約に合わない点。対応していない schema は Unsupported を上げる。"""
    if not isinstance(batch, dict):
        return ["バッチは JSON のオブジェクトにしてください"]
    if batch.get("schema") not in SUPPORTED_SCHEMAS:
        raise Unsupported(f"schema {batch.get('schema')!r} には対応していません（対応: {', '.join(SUPPORTED_SCHEMAS)}）")
    problems: list[str] = []
    adapter = batch.get("adapter")
    if not isinstance(adapter, dict):
        problems.append("adapter（name と version）がありません")
    else:
        _text(adapter.get("name"), "adapter.name", problems)
        _text(adapter.get("version"), "adapter.version", problems)
    for name in ("source", "scope"):
        value = _text(batch.get(name), name, problems)
        if value and not re.fullmatch(r"[\w.@-]+", value):
            problems.append(f"{name} は英数字と . _ - @ だけにしてください")
    if parse_time(_text(batch.get("observed_at"), "observed_at", problems)) is None:
        problems.append("observed_at はタイムゾーン付きの日時にしてください")
    if not isinstance(batch.get("range", {}), dict):
        problems.append("range はオブジェクトにしてください")
    posts = batch.get("posts")
    if not isinstance(posts, list):
        return problems + ["posts は配列にしてください"]
    seen = set()
    for index, post in enumerate(posts):
        where = f"posts[{index}]"
        if not isinstance(post, dict):
            problems.append(f"{where} はオブジェクトにしてください")
            continue
        message_id = _text(post.get("message_id"), f"{where}.message_id", problems)
        _text(post.get("thread_id"), f"{where}.thread_id", problems)
        operation = post.get("operation", "upsert")
        if operation not in OPERATIONS:
            problems.append(f"{where}.operation は upsert か delete です")
        if post.get("visibility", "private") not in VISIBILITIES:
            problems.append(f"{where}.visibility は shared か private です")
        for name in ("author", "url", "channel", "title", "thread_rule"):
            _text(post.get(name), f"{where}.{name}", problems, required=False)
        if post.get("thread_rule") and not re.fullmatch(r"[\w.-]+", post["thread_rule"]):
            problems.append(f"{where}.thread_rule は英数字と . _ - だけにしてください")
        posted = _text(post.get("posted_at"), f"{where}.posted_at", problems, required=False)
        if posted and parse_time(posted) is None:
            problems.append(f"{where}.posted_at が日時として読めません")
        body = _text(post.get("body"), f"{where}.body", problems, required=operation == "upsert", single_line=False)
        if body and MARKER.search(body):
            pass   # 区切りと同じ行は書くときに無害化する
        if message_id in seen:
            problems.append(f"{where}.message_id が同じバッチの中で重なっています: {message_id}")
        seen.add(message_id)
    return problems


def check_batch(batch) -> None:
    problems = batch_problems(batch)
    if problems:
        raise ContractError("; ".join(problems[:10]) + (f" ほか {len(problems) - 10} 件" if len(problems) > 10 else ""))


# ---- ノートの読み書き ----

def parse_frontmatter(text: str) -> tuple[dict, str]:
    text = text.replace("\r\n", "\n")
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---\n", 4)
    if end < 0:
        return {}, text
    fields = {}
    for line in text[4:end].split("\n"):
        key, sep, value = line.partition(":")
        if not sep:
            continue
        value = value.strip()
        try:
            fields[key.strip()] = json.loads(value)
        except ValueError:
            fields[key.strip()] = value
    return fields, text[end + 5:]


def parse_note(text: str) -> tuple[dict, dict]:
    """ノートの frontmatter と、投稿の鍵ごとの節 {key: {version, at, url, message_id, heading, body}}。"""
    fields, body = parse_frontmatter(text)
    sections = {}
    parts = MARKER.split(body)
    for index in range(1, len(parts) - 5, 6):
        key, version, at, url, message_id, chunk = parts[index:index + 6]
        chunk = chunk.strip("\n")
        heading, _, rest = chunk.partition("\n\n")
        sections[key] = {"version": "" if version == "-" else version, "at": "" if at == "-" else at,
                         "url": "" if url == "-" else url, "message_id": unquote(message_id),
                         "heading": heading, "body": rest}
    return fields, sections


def note_problems(fields: dict, sections: dict) -> list[str]:
    problems = []
    if fields.get("schema") not in SUPPORTED_SCHEMAS:
        problems.append(f"schema {fields.get('schema')!r} には対応していません")
    for name in ("source", "scope", "thread_id"):
        if not isinstance(fields.get(name), str) or not fields[name].strip():
            problems.append(f"{name} がありません")
    if fields.get("visibility") not in VISIBILITIES:
        problems.append("visibility は shared か private です")
    if not sections:
        problems.append("投稿の節がありません")
    return problems


def neutral(body: str) -> str:
    """本文に節の区切りと同じ行があれば、取り違えないよう先頭に \\ を足す。"""
    return re.sub(r"^(<!-- kn-post )", r"\\\1", body, flags=re.M)


TITLE_LINE = "題: "


def author_of(heading: str) -> str:
    first = heading.split("\n", 1)[0]
    return first.split(" · ", 1)[1].strip() if " · " in first else ""


def title_of(heading: str) -> str:
    """投稿の題（任意。メールの件名や会議名）。見出しの 2 行目に「題: 」で書く。"""
    for line in heading.split("\n")[1:]:
        if line.startswith(TITLE_LINE):
            return line[len(TITLE_LINE):].strip()
    return ""


def render(fields: dict, sections: dict) -> str:
    def order(pair):
        moment = parse_time(pair[1]["at"])
        return (moment.timestamp() if moment else float("-inf"), pair[1]["at"], pair[0])
    chunks = []
    for key, value in sorted(sections.items(), key=order):
        chunks.append(f"\n<!-- kn-post {key} {value['version'] or '-'} {value['at'] or '-'} "
                      f"{value['url'] or '-'} {quote(value['message_id'], safe='')} -->\n"
                      f"{value['heading']}\n\n{value['body']}\n")
    body = PREAMBLE + "".join(chunks)
    lines = [f"{key}: {json.dumps(value, ensure_ascii=False)}" for key, value in fields.items()]
    return "---\n" + "\n".join(lines) + "\n---\n" + body


def section_of(post: dict, deleted: bool) -> dict:
    moment = parse_time(post.get("posted_at", ""))
    at = moment.isoformat(timespec="seconds") if moment else ""
    when = at[:16].replace("T", " ") or "日時不明"
    author = (post.get("author") or "").strip()
    heading = f"## {when}" + (f" · {author}" if author and not deleted else "")
    title = " ".join((post.get("title") or "").split())
    if title and not deleted:
        heading += f"\n{TITLE_LINE}{neutral(title)}"
    text = DELETED if deleted else (neutral(post["body"].replace("\r\n", "\n").strip("\n")) or "（本文なし）")
    return {"version": "" if deleted else body_version(post["body"]), "at": at,
            "url": "" if deleted or re.search(r"\s|-->", post.get("url") or "") else (post.get("url") or ""),
            "message_id": post["message_id"], "heading": heading, "body": text}


def iter_notes(wiki: Path):
    """Wiki の sources/ と private/sources/ にある、この部品が書いたノート。(パス, frontmatter, 節)。"""
    wiki = Path(wiki)
    for base in (wiki / "sources", wiki / "private" / "sources"):
        if not base.is_dir() or base.is_symlink():
            continue
        for path in sorted(base.rglob("*.md")):
            if path.is_symlink() or not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeDecodeError):
                continue
            fields, sections = parse_note(text)
            if fields.get("written_by", "").startswith("knowledge-notes/"):
                yield path, fields, sections


def check_notes(wiki: Path) -> list[tuple[str, list[str]]]:
    bad = []
    for path, fields, sections in iter_notes(wiki):
        problems = note_problems(fields, sections)
        if problems:
            bad.append((str(path), problems))
    return bad


# ---- 書き込み ----

def _load_index(folder: Path) -> dict:
    index = read_json(folder / "index.json", {"posts": {}, "threads": {}})
    if not isinstance(index, dict) or not isinstance(index.get("posts"), dict) or not isinstance(index.get("threads"), dict):
        raise ContractError(f"{folder / 'index.json'} の形式が不正です")
    return index


def _note_path(wiki: Path, batch: dict, post: dict, private: bool) -> Path:
    base = wiki / ("private/sources" if private else "sources")
    month = (post.get("posted_at") or batch["observed_at"])[:7]
    channel = slug(post.get("channel") or batch["source"])
    thread = post["thread_id"]
    return base / slug(batch["source"]) / slug(batch["scope"]) / channel / month / f"{slug(thread)}-{sha(thread)[:8]}.md"


def _read_note(path: Path) -> tuple[dict, dict]:
    try:
        return parse_note(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}, {}


def _fields_for(batch: dict, thread: str, visibility: str, sections: dict, old: dict, channel: str,
                rule: str = "") -> dict:
    times = sorted(v["at"] for v in sections.values() if parse_time(v["at"]))
    first = (times[0] if times else batch["observed_at"])[:10]
    alive = sum(1 for v in sections.values() if v["body"] != DELETED)
    urls = list(dict.fromkeys(v["url"] for v in sections.values() if v["url"]))
    name = channel.rsplit("/", 1)[-1] or batch["source"]
    return {
        "schema": SCHEMA, "title": f"{batch['source']} {name} {first} {sha(thread)[:8]}",
        "summary": f"{batch['source']} の {channel or batch['source']} のスレッド（投稿 {alive} 件）",
        "source": batch["source"], "scope": batch["scope"], "thread_id": thread, "visibility": visibility,
        "channel": channel, "created": old.get("created") or first,
        "updated": (times[-1] if times else first)[:10], "sources": urls,
        "written_by": f"knowledge-notes/{VERSION}",
        **({"thread_rule": rule} if rule else {}),
    }


def write_batch(wiki: Path, batch: dict) -> dict:
    """バッチを検査してノートに書き、受領を返す。検査に通らなければ何も書かない。"""
    wiki = check_wiki(wiki)
    check_batch(batch)
    folder = state_dir(wiki)
    counts = {"新規": 0, "更新": 0, "変更なし": 0, "削除": 0, "移動": 0, "古い": 0, "保留": 0}
    notices: list[str] = []
    with writer_lock(wiki):
        ensure_gitignore(wiki)
        index = _load_index(folder)
        posts_index, threads_index = index["posts"], index["threads"]
        observed = parse_time(batch["observed_at"])
        membership = []
        # スレッドごとに束ねる。
        groups: dict[str, list[dict]] = {}
        for post in batch["posts"]:
            groups.setdefault(post["thread_id"], []).append(post)
        pending: dict[Path, tuple[dict, dict]] = {}   # 書くノート: path -> (fields, sections)

        def load(path: Path) -> tuple[dict, dict]:
            if path not in pending:
                pending[path] = _read_note(path)
            return pending[path]

        for thread, posts in sorted(groups.items()):
            thread_key = sha(f"{batch['source']}\0{batch['scope']}\0{thread}")[:16]
            wants_private = any(post.get("visibility", "private") == "private" for post in posts)
            known = threads_index.get(thread_key)
            if known:
                path = wiki / known["note"]
                if known["visibility"] == "shared" and wants_private:
                    counts["保留"] += len(posts)
                    notices.append(f"共有のノートに非共有の投稿が来たので保留しました（ノートを確認・移動してください）: {known['note']}")
                    continue
                visibility = known["visibility"]
            else:
                visibility = "private" if wants_private else "shared"
                path = _note_path(wiki, batch, posts[0], visibility == "private")
                if path.exists() and not load(path)[0]:
                    raise ContractError(f"同名の別のファイルがあります。上書きしません: {path}")
            fields, sections = load(path)
            sections = dict(sections)
            for post in posts:
                key = post_key(batch["source"], batch["scope"], post["message_id"])
                entry = posts_index.get(key)
                if entry and parse_time(entry.get("observed_at", "")) and observed < parse_time(entry["observed_at"]):
                    counts["古い"] += 1   # 古い取得で新しい編集・削除を巻き戻さない
                    continue
                deleted = post.get("operation", "upsert") == "delete" or bool(entry and entry.get("deleted"))
                section = section_of(post, deleted)
                if entry and entry["note"] != path.relative_to(wiki).as_posix():
                    # 所属が変わった。前のノートから節を外し、記録を残す。
                    old_path = wiki / entry["note"]
                    old_fields, old_sections = load(old_path)
                    old_sections = dict(old_sections)
                    old_sections.pop(key, None)
                    pending[old_path] = (old_fields, old_sections)
                    membership.append({"key": key, "from": entry["thread"], "to": thread,
                                       "version": section["version"], "at": batch["observed_at"]})
                    counts["移動"] += 1
                before = sections.get(key)
                sections[key] = section
                if deleted and not (entry and entry.get("deleted")):
                    counts["削除"] += 1
                elif before is None:
                    counts["新規"] += 1
                elif before != section:
                    counts["更新"] += 1
                else:
                    counts["変更なし"] += 1
                posts_index[key] = {"note": path.relative_to(wiki).as_posix(), "thread": thread,
                                    "version": section["version"], "observed_at": batch["observed_at"],
                                    "deleted": deleted}
            channel = fields.get("channel") or next((p.get("channel") for p in posts if p.get("channel")), "")
            rule = next((p["thread_rule"] for p in reversed(posts) if p.get("thread_rule")), fields.get("thread_rule", ""))
            pending[path] = (_fields_for(batch, thread, visibility, sections, fields, channel, rule), sections)
            threads_index[thread_key] = {"note": path.relative_to(wiki).as_posix(), "visibility": visibility}
        for path, (fields, sections) in pending.items():
            if not fields.get("schema"):
                continue   # 読んだだけで変えていないノート
            if not sections:
                # 投稿がすべて別のスレッドへ移ったノート。節は移し先にあり、移動は membership.jsonl に残っている。
                if path.is_file():
                    path.unlink()
                rel = path.relative_to(wiki).as_posix()
                for key in [k for k, v in threads_index.items() if v.get("note") == rel]:
                    del threads_index[key]
                continue
            text = render(fields, sections)
            current = path.read_text(encoding="utf-8-sig") if path.is_file() else None
            if current == text:
                continue
            atomic_write(path, text.encode("utf-8"))
        write_json(folder / "index.json", index)
        if membership:
            with (folder / "membership.jsonl").open("a", encoding="utf-8") as stream:
                for row in membership:
                    stream.write(json.dumps(row, ensure_ascii=False) + "\n")
        receipt = {"receipt": uuid.uuid4().hex, "status": "received", "counts": counts, "notices": notices,
                   "writer": VERSION, "schema": SCHEMA, "source": batch["source"], "scope": batch["scope"]}
        _record_run(folder, batch["source"], batch["scope"], success=True, batch=batch, receipt=receipt)
    return receipt


# ---- 稼働の記録 ----

def _runs(folder: Path) -> dict:
    data = read_json(folder / "runs.json", {"adapters": {}})
    if not isinstance(data, dict) or not isinstance(data.get("adapters"), dict):
        raise ContractError(f"{folder / 'runs.json'} の形式が不正です")
    return data


def _record_run(folder: Path, source: str, scope: str, *, success: bool, batch: dict | None = None,
                receipt: dict | None = None, reason: str = "", interval: int | None = None) -> None:
    data = _runs(folder)
    row = data["adapters"].setdefault(f"{source}/{scope}", {"source": source, "scope": scope})
    stamp = now_iso()
    if interval is not None:
        row["interval_min"] = interval
        row.setdefault("registered_at", stamp)
    else:
        row["last_attempt_at"] = stamp
        if success:
            row.update(last_success_at=stamp, last_error="", last_count=len(batch["posts"]),
                       last_range=batch.get("range") or {}, last_receipt=receipt["receipt"],
                       writer=VERSION, schema=SCHEMA, adapter=batch["adapter"])
        else:
            row["last_error"] = " ".join(reason.split())[:300] or "理由不明"
    write_json(folder / "runs.json", data)


def register(wiki: Path, source: str, scope: str, interval_min: int) -> None:
    wiki = check_wiki(wiki)
    if interval_min <= 0:
        raise ContractError("間隔は 1 分以上にしてください")
    with writer_lock(wiki):
        ensure_gitignore(wiki)
        _record_run(state_dir(wiki), source, scope, success=False, interval=interval_min)


def record_failure(wiki: Path, source: str, scope: str, reason: str) -> None:
    wiki = check_wiki(wiki)
    with writer_lock(wiki):
        ensure_gitignore(wiki)
        _record_run(state_dir(wiki), source, scope, success=False, reason=reason)


def status(wiki: Path, now: dt.datetime | None = None) -> list[dict]:
    """アダプタごとの状態。ok・overdue（間隔を過ぎて成功が無い）・failing（直近が失敗）・never（まだ一度も成功していない）。
    0 件で成功した回も成功として数える。ノートの更新時刻からは推測しない。"""
    now = now or dt.datetime.now().astimezone()
    data = read_json(Path(wiki) / STATE_DIR / "runs.json", {"adapters": {}})
    rows = []
    for name, row in sorted((data.get("adapters") or {}).items()):
        if not isinstance(row, dict):
            continue
        interval = row.get("interval_min") if type(row.get("interval_min")) is int else None
        success = parse_time(row.get("last_success_at", ""))
        since = success or parse_time(row.get("registered_at", ""))
        late = bool(interval and since and (now - since).total_seconds() > interval * 60 * OVERDUE_FACTOR)
        if row.get("last_error"):   # 成功すると消えるので、残っていれば直近の試行は失敗
            state = "failing"
        elif late:
            state = "overdue"
        elif success is None:
            state = "never"
        else:
            state = "ok"
        schema_ok = row.get("schema", SCHEMA) in SUPPORTED_SCHEMAS
        rows.append({"adapter": name, "source": row.get("source", ""), "scope": row.get("scope", ""),
                     "state": state if schema_ok else "unsupported", "interval_min": interval,
                     "last_attempt_at": row.get("last_attempt_at", ""), "last_success_at": row.get("last_success_at", ""),
                     "last_count": row.get("last_count"), "last_error": row.get("last_error", ""),
                     "writer": row.get("writer", ""), "schema": row.get("schema", "")})
    return rows


# ---- CLI ----

def _load_input(value: str):
    text = sys.stdin.read() if value == "-" else Path(value).read_text(encoding="utf-8-sig")
    try:
        return json.loads(text)
    except ValueError as error:
        raise ContractError(f"バッチの JSON が読めません: {error}") from error


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="外部アダプタの投稿を Wiki のスレッドノートに書く共通の部品")
    sub = parser.add_subparsers(dest="command", required=True)
    w = sub.add_parser("write", help="バッチを検査してノートに書き、受領を JSON で出す")
    w.add_argument("--wiki", required=True)
    w.add_argument("--input", required=True, help="バッチの JSON ファイル（- なら標準入力）")
    f = sub.add_parser("fail", help="取得や書き込みに失敗したことを記録する")
    f.add_argument("--wiki", required=True)
    f.add_argument("--source", required=True)
    f.add_argument("--scope", required=True)
    f.add_argument("--reason", required=True)
    r = sub.add_parser("register", help="アダプタと、動くはずの間隔（分）を登録する")
    r.add_argument("--wiki", required=True)
    r.add_argument("--source", required=True)
    r.add_argument("--scope", required=True)
    r.add_argument("--interval-min", type=int, required=True)
    s = sub.add_parser("status", help="アダプタごとの稼働の状態を JSON で出す")
    s.add_argument("--wiki", required=True)
    c = sub.add_parser("check", help="ノート（--wiki）またはバッチ（--input）を検査する")
    c.add_argument("--wiki")
    c.add_argument("--input")
    sub.add_parser("version", help="書き込み部品の版と対応する schema")
    args = parser.parse_args(argv)
    try:
        if args.command == "write":
            batch = _load_input(args.input)
            try:
                receipt = write_batch(Path(args.wiki), batch)
            except Unsupported as error:
                print(f"knowledge-notes: 保留: {error}", file=sys.stderr)
                return 3
            except ContractError as error:
                if isinstance(batch, dict) and isinstance(batch.get("source"), str) and isinstance(batch.get("scope"), str) \
                        and batch["source"] and batch["scope"] and Path(args.wiki).is_dir():
                    with contextlib.suppress(ContractError, OSError):
                        record_failure(Path(args.wiki), batch["source"], batch["scope"], str(error))
                raise
            print(json.dumps(receipt, ensure_ascii=False))
        elif args.command == "fail":
            record_failure(Path(args.wiki), args.source, args.scope, args.reason)
        elif args.command == "register":
            register(Path(args.wiki), args.source, args.scope, args.interval_min)
        elif args.command == "status":
            print(json.dumps(status(Path(args.wiki)), ensure_ascii=False, indent=2))
        elif args.command == "check":
            if args.input:
                check_batch(_load_input(args.input))
                print("knowledge-notes: バッチは契約に合っています")
            elif args.wiki:
                bad = check_notes(Path(args.wiki))
                for path, problems in bad:
                    print(f"{path}: " + "; ".join(problems))
                if bad:
                    return 1
                print("knowledge-notes: ノートは契約に合っています")
            else:
                parser.error("--wiki か --input を指定してください")
        elif args.command == "version":
            print(json.dumps({"writer": VERSION, "schemas": list(SUPPORTED_SCHEMAS)}))
    except Unsupported as error:
        print(f"knowledge-notes: 保留: {error}", file=sys.stderr)
        return 3
    except (ContractError, OSError) as error:
        print(f"knowledge-notes: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
