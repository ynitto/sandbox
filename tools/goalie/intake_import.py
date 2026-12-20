"""過去にアーカイブした Teams などの Markdown を、情報インテークの項目に変換して書き込む。

書き込みは intake.write_item に任せる（新しい投稿と同じ形式・同じ置き換え・同じ印の扱い）。モデルは使わない。

- Teams の書き出しは 1 スレッド 1 日 1 ファイル。--- の区切り行があれば区切りごとに 1 投稿とし、先頭の行から時刻と書き手を読む。
  区切り行が無ければ投稿の見出し行（日時か時刻と書き手）で分ける。どちらも無ければ 1 ファイル 1 投稿。
  見出し行の形は自動で試し、--message-pattern で正規表現（名前付きグループ at・author・rest・id・reply_to）を指定できる。
- Teams の書き出し（frontmatter の type が teams-channel / teams-chat）は team・channel・date・team_id・channel_id・message_id を使う。
- 投稿の ID は、見出し行の id → 投稿の中の ID の行（--id-pattern）→「arc-」とファイルの ID・時刻と書き手の短いハッシュ（並び順は使わない）。
  同じファイルに時刻と書き手が同じ投稿が複数あれば、既存の写しは書き換えず保留する。入力から消えた投稿は削除とみなさない。
  ファイルの ID は Teams の書き出しなら type・team_id・channel_id・message_id・date、それ以外はアーカイブからの相対パス。
- スレッドは 見出し行の reply_to → Teams の書き出しの frontmatter の message_id（親投稿）→ ファイルの先頭の投稿。
- 日時（posted_at）は見出し行（時刻だけならファイルの日付で補う）→ frontmatter → ファイル名の日付。無ければ空（--use-mtime で更新日時）。
- チャンネルは --channel → Teams の書き出しの team・channel → frontmatter の channel → "<source>/<アーカイブからのフォルダ>"。
- 題は本文から作らない（ファイルの見出しか名前・日付・書き手だけ）。添付の埋め込みは「（添付: 名前）」に置き換え、添付ファイルは写さない。
- 書き込みは intake.write_item が updated_at を書き込んだ時刻にするため、フィードには新着として出る。
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import intake  # noqa: E402

DATE = r"\d{4}\s*[-/.年]\s*\d{1,2}\s*[-/.月]\s*\d{1,2}\s*日?(?:\s*[(（][^)）]{1,3}[)）])?"
TIME = r"(?:(?:\s+|T|\s*,\s*)(?:午前|午後|AM|PM|am|pm)?\s*\d{1,2}:\d{2}(?::\d{2})?(?:\s*(?:AM|PM|am|pm))?)?"
AT = rf"(?P<at>{DATE}{TIME})"
CLOCK = r"(?P<at>(?:午前|午後|AM|PM|am|pm)?\s*\d{1,2}:\d{2}(?::\d{2})?(?:\s*(?:AM|PM|am|pm))?)"
SEP = r"\s*(?:[·・|｜,，]|\s-\s|\s–\s|\s—\s)\s*"
# 見出し行の形（自動判定の候補）。一番多く当たった形でファイルを投稿に分ける。
PATTERNS = {
    "heading-at-author": rf"^#{{1,6}}\s+{AT}(?:{SEP}(?P<author>.+?))?\s*$",
    "heading-author-at": rf"^#{{1,6}}\s+(?P<author>[^#\n]+?){SEP}{AT}\s*$",
    "bold-author-at": rf"^\*\*(?P<author>[^*\n]+?)\*\*(?:{SEP}|\s+)[(（\[]?{AT}[)）\]]?\s*$",
    "bracket-at-author": rf"^\[{AT}\]\s*(?P<author>[^:：\n]{{1,60}}?)\s*[:：]\s*(?P<rest>.*)$",
    "author-paren-at": rf"^(?P<author>[^:：\[\]()（）#*\n]{{1,60}}?)\s*[(（\[]{AT}[)）\]]\s*[:：]?\s*(?P<rest>.*)$",
    # 1 日 1 ファイルの書き出し向け: 時刻だけの見出し行。日付はファイルの date（無ければファイル名）で補う。
    "heading-time-author": rf"^#{{1,6}}\s+{CLOCK}(?:{SEP}(?P<author>.+?))?\s*$",
    "heading-author-time": rf"^#{{1,6}}\s+(?P<author>[^#\n]+?){SEP}{CLOCK}\s*$",
    "bold-author-time": rf"^\*\*(?P<author>[^*\n]+?)\*\*(?:{SEP}|\s+)[(（\[]?{CLOCK}[)）\]]?\s*$",
}
# 投稿の中の ID の行（既定）。名前付きグループ id。合った行は本文から外す。
ID_LINE = r"^\s*(?:<!--\s*)?(?:message[_-]?id|msg[_-]?id|id)\s*[:=]\s*`?(?P<id>[\w.:@/+=-]+)`?\s*(?:-->)?\s*$"
EMBED = re.compile(r"!\[\[([^\]|]+)(?:\|[^\]]*)?\]\]|!\[[^\]]*\]\(([^)\s]+)[^)]*\)")
HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*#*\s*$")
FILE_DATE = re.compile(r"(?<!\d)(\d{4})[-_.]?(\d{2})[-_.]?(\d{2})(?!\d)")
ENCODINGS = ("utf-8-sig", "cp932")
TEAMS_TYPES = intake.EXPORT_TYPES   # Teams の書き出しの frontmatter の type
LIVE_STATE = Path(".goalie/intake-import.json")   # inbox の書き出しの変換済みの印（パスごとの更新時刻と大きさ）
UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_text(path: Path, encodings=ENCODINGS) -> str | None:
    """UTF-8 を先に、だめなら Shift_JIS（cp932）で読む。バイナリは読まない。"""
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    if b"\0" in raw:
        return None
    for encoding in encodings:
        try:
            return raw.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return None


def parse_moment(value: str) -> dt.datetime | None:
    """2026-01-02 10:03 / 2026/1/2 午後3:04 / 2026年1月2日(金) 10:03 / ISO 8601。タイムゾーンが無ければ手元の時刻。"""
    text = (value or "").strip()
    if not text:
        return None
    try:
        moment = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
        return moment if moment.tzinfo else moment.astimezone()
    except ValueError:
        pass
    match = re.match(r"^(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})\s*日?(?:\s*[(（][^)）]{1,3}[)）])?"
                     r"(?:(?:\s+|T|\s*,\s*)(午前|午後|AM|PM|am|pm)?\s*(\d{1,2}):(\d{2})(?::(\d{2}))?"
                     r"(?:\s*(AM|PM|am|pm))?)?\s*$", text)
    if not match:
        return None
    year, month, day, pre, hour, minute, second, post = match.groups()
    hour_value = int(hour or 0)
    half = (pre or post or "").lower()
    if half in ("午後", "pm") and hour_value < 12:
        hour_value += 12
    elif half in ("午前", "am") and hour_value == 12:
        hour_value = 0
    try:
        moment = dt.datetime(int(year), int(month), int(day), hour_value, int(minute or 0), int(second or 0))
    except ValueError:
        return None
    return moment.astimezone()


def iso(moment: dt.datetime | None) -> str:
    return moment.isoformat(timespec="seconds") if moment else ""


def strip_embeds(text: str) -> str:
    """添付の埋め込みを名前だけにする（添付ファイルは写さない）。"""
    def name(match: re.Match) -> str:
        target = (match[1] or match[2] or "").strip()
        return f"（添付: {Path(target.replace(chr(92), '/')).name or '名前なし'}）"
    return EMBED.sub(name, text)


def choose_pattern(lines: list[str], custom: str | None, split: str) -> re.Pattern | None:
    if split == "file":
        return None
    if custom:
        return re.compile(custom)
    best, best_count = None, 0
    for source in PATTERNS.values():
        pattern = re.compile(source)
        count = sum(1 for line in lines if pattern.match(line))
        if count > best_count:
            best, best_count = pattern, count
    return best


# 投稿の区切り。--- のほか、変換で —- や —— になったものも区切りとみなす。
RULE = re.compile(r"^\s*(?:-{3,}|-*[—–][—–-]*|\*{3,}|_{3,})\s*$")
ANY_TIME = re.compile(rf"{DATE}{TIME}|(?:午前|午後|AM|PM|am|pm)?\s*\d{{1,2}}:\d{{2}}(?::\d{{2}})?(?:\s*(?:AM|PM|am|pm))?")


def has_rules(body: str) -> bool:
    return any(RULE.match(line) for line in body.replace("\r\n", "\n").split("\n"))


def parse_header(line: str, pattern: re.Pattern | None) -> dict | None:
    """区切りの直後の 1 行から時刻と書き手を読む。読めなければ None（その行は本文に残す）。

    見出し行の形（--message-pattern か既定の形）に合えばそれを使い、合わなければ行の中の日時か時刻を探して、
    残りを書き手とみなす（「山田 太郎 10:03」「10:03 山田」「**山田** 2026/11/05 10:03」など）。
    """
    candidates = [pattern] if pattern else [re.compile(source) for source in PATTERNS.values()]
    for candidate in candidates:
        match = candidate.match(line)
        if match:
            groups = match.groupdict()
            return {"at": (groups.get("at") or "").strip(),
                    "author": (groups.get("author") or "").strip().strip("*").strip(),
                    "id": (groups.get("id") or "").strip(), "reply_to": (groups.get("reply_to") or "").strip(),
                    "rest": groups.get("rest") or ""}
    if pattern:
        return None
    found = ANY_TIME.search(line)
    if not found or len(line) > 120:
        return None
    author = (line[:found.start()] + " " + line[found.end():])
    author = re.sub(r"[#*_`>\[\]()（）:：·・|｜,，]+", " ", author)
    author = re.sub(r"\s+", " ", author).strip(" -–—")
    return {"at": found.group(0).strip(), "author": author[:60], "id": "", "reply_to": "", "rest": ""}


def split_rules(body: str, pattern: re.Pattern | None,
                id_pattern: re.Pattern | None = None) -> tuple[str, list[dict]]:
    """--- などの区切り行で投稿に分ける（1 日 1 ファイルの Teams の書き出し）。各投稿の先頭の行から時刻と書き手を読む。"""
    lines = body.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    sections, current = [], []
    for line in lines:
        if RULE.match(line):
            sections.append(current)
            current = []
        else:
            current.append(line)
    sections.append(current)
    title, messages = "", []
    for section in sections:
        content = [line for line in section if line.strip()]
        if not content:
            continue
        first = next(index for index, line in enumerate(section) if line.strip())
        header = parse_header(section[first].strip(), pattern)
        if header is None and not messages and all(HEADING.match(line) for line in content):
            title = title or HEADING.match(content[0])[1].strip()   # 区切りの前の題だけの節
            continue
        rest = section[first + 1:] if header else section[first:]
        message = {"header": section[first].strip() if header else "", "at": "", "author": "", "id": "",
                   "reply_to": "", "lines": []}
        if header:
            message.update({key: header[key] for key in ("at", "author", "id", "reply_to")})
            if header["rest"]:
                message["lines"].append(header["rest"])
        for line in rest:
            found = id_pattern.match(line) if id_pattern else None
            if found and not message["id"]:
                message["id"] = found["id"].strip()
                continue
            message["lines"].append(line)
        messages.append(message)
    for message in messages:
        message["body"] = strip_embeds("\n".join(message.pop("lines")).strip("\n"))
    return title, messages


def split_messages(body: str, pattern: re.Pattern | None,
                   id_pattern: re.Pattern | None = None) -> tuple[str, list[dict]]:
    """ファイルの見出し（題の候補）と投稿の並びを返す。投稿は header・at・author・id・reply_to・body を持つ。

    見出し行の名前付きグループ id・reply_to か、投稿の中の ID の行（id_pattern）で投稿の ID を取る。
    """
    lines = body.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    title = ""
    messages, current, preamble = [], None, []
    for line in lines:
        match = pattern.match(line) if pattern else None
        if match:
            groups = match.groupdict()
            current = {"header": line.strip(), "at": (groups.get("at") or "").strip(),
                       "author": (groups.get("author") or "").strip().strip("*").strip(),
                       "id": (groups.get("id") or "").strip(), "reply_to": (groups.get("reply_to") or "").strip(),
                       "lines": []}
            if groups.get("rest"):
                current["lines"].append(groups["rest"])
            messages.append(current)
            continue
        found = id_pattern.match(line) if id_pattern and current else None
        if found and not current["id"]:
            current["id"] = found["id"].strip()
            continue
        (current["lines"] if current else preamble).append(line)
    for line in preamble:
        heading = HEADING.match(line)
        if heading and not title:
            title = heading[1].strip()
    leftover = [line for line in preamble if line.strip() and not HEADING.match(line)]
    if leftover or not messages:
        text = "\n".join(preamble if not messages else leftover)
        messages.insert(0, {"header": "", "at": "", "author": "", "id": "", "reply_to": "",
                            "lines": text.split("\n")})
    for message in messages:
        message["body"] = strip_embeds("\n".join(message.pop("lines")).strip("\n"))
    return title, messages


def file_day(path: Path, fields: dict) -> str:
    """時刻だけの見出しを補う日付。frontmatter の date、無ければファイル名の日付。"""
    moment = parse_moment(fields.get("date", "")[:10])
    if moment is None:
        match = FILE_DATE.search(path.stem)
        moment = parse_moment("-".join(match.groups())) if match else None
    return moment.date().isoformat() if moment else ""


def file_moment(path: Path, fields: dict, use_mtime: bool) -> dt.datetime | None:
    for key in ("posted_at", "date", "created", "updated_at", "updated"):
        moment = parse_moment(fields.get(key, ""))
        if moment:
            return moment
    match = FILE_DATE.search(path.stem)
    if match:
        moment = parse_moment("-".join(match.groups()))
        if moment:
            return moment
    if use_mtime:
        try:
            return dt.datetime.fromtimestamp(path.stat().st_mtime).astimezone()
        except OSError:
            return None
    return None


def file_key(fields: dict, relative: str) -> str:
    """ファイルの同一性。Teams の書き出し（type・channel_id・date）なら ID と日付、無ければ相対パス。

    書き出しは 1 スレッド 1 日 1 ファイルなので、親投稿の message_id も含める。
    ID と日付で決めると、アーカイブのフォルダを移したり名前を変えたりしても同じ項目になる。
    """
    kind = fields.get("type", "").strip()
    place = (fields.get("channel_id") or fields.get("chat_id") or "").strip()
    day = fields.get("date", "").strip()[:10]
    if kind in TEAMS_TYPES and place and day:
        return "\0".join((kind, fields.get("team_id", "").strip(), place,
                           fields.get("message_id", "").strip(), day))
    return relative


def channel_of(fields: dict, options: dict, source: str, folder: str, src: Path) -> str:
    """チャンネル名。--channel → Teams の書き出しの team・channel → frontmatter の channel → フォルダ。"""
    if options.get("channel"):
        return options["channel"]
    kind, team, name = (fields.get(key, "").strip() for key in ("type", "team", "channel"))
    if kind == "teams-channel" and name:
        return f"{source}/{team}/{name}" if team else f"{source}/{name}"
    if kind == "teams-chat":
        return f"{source}/chat/{name or fields.get('chat_id', '').strip() or 'unknown'}"
    if name:
        return name
    return f"{source}/{folder}" if folder else f"{source}/{src.name}"


def convert_file(src: Path, path: Path, options: dict) -> list[dict]:
    """1 ファイルを投稿の並び（書き込む項目）にする。読めないファイルは空。"""
    text = read_text(path, options.get("encodings", ENCODINGS))
    if text is None:
        return []
    fields, body = intake.parse_frontmatter(text)
    if fields.get("source", "").strip() and fields.get("external_id", "").strip():
        return []   # すでに情報インテークの項目（変換済みの写しなど）
    relative = path.relative_to(src).as_posix()
    folder = path.parent.relative_to(src).as_posix()
    folder = "" if folder == "." else folder
    source = options["source"]
    channel = channel_of(fields, options, source, folder, src)
    identity = file_key(fields, relative)
    split = options.get("split", "auto")
    id_source = options.get("id_pattern", ID_LINE)
    id_pattern = re.compile(id_source) if id_source else None
    if split == "rule" or (split == "auto" and has_rules(body)):
        custom = options.get("message_pattern")
        heading, messages = split_rules(body, re.compile(custom) if custom else None, id_pattern)
    else:
        pattern = choose_pattern(body.split("\n"), options.get("message_pattern"), split)
        heading, messages = split_messages(body, pattern, id_pattern)
    base_title = (fields.get("title") or heading or path.stem).replace("\n", " ").strip()[:80]
    fallback = file_moment(path, fields, options.get("use_mtime", False))
    day = file_day(path, fields)
    items, seen = [], {}
    for message in messages:
        if not message["body"].strip() and not message["header"]:
            continue
        moment = parse_moment(message["at"]) or (parse_moment(f"{day} {message['at']}")
                                                 if day and message["at"] else None) or fallback
        author = message["author"] or fields.get("author", "")
        # 投稿の同一性は位置ではなく「時刻と書き手」で決める（前の投稿が消えても後ろの ID がずれない）。
        # 時刻か書き手が読めない投稿は先頭の行で代える。同じファイルに同じ鍵が複数あれば曖昧として書き換えを保留する。
        signature = f"{iso(moment)}\0{author}" if message["at"] and moment and author else message["header"]
        seen[signature] = seen.get(signature, 0) + 1
        key = f"{identity}\0{signature}\0{seen[signature]}"
        # 投稿に元の ID があればそれを使う（後で取り込みのアダプタが同じ投稿を書いても重ならない）。
        external_id = message["id"] or "arc-" + sha(key)[:16]
        items.append({"external_id": external_id, "posted_at": iso(moment), "author": author,
                      "reply_to": message["reply_to"], "channel": channel, "signature": signature,
                      "has_id": bool(message["id"]),
                      "export": fields.get("type", "").strip() in TEAMS_TYPES,
                      "body": message["body"].strip("\n") + "\n", "file": relative, "title": base_title})
    for item in items:
        item["ambiguous"] = not item.pop("has_id") and seen[item.pop("signature")] > 1
    if not items:
        return []
    # スレッド: 見出しの reply_to → Teams の書き出しの frontmatter の message_id（親投稿）→ ファイルの先頭の投稿。
    # 書き出しは 1 スレッド 1 日 1 ファイルなので、日をまたぐスレッドも同じ message_id で 1 つにまとまる。
    root = fields.get("message_id", "").strip() if fields.get("type", "").strip() in TEAMS_TYPES else ""
    parent = root or items[0]["external_id"]
    for index, item in enumerate(items):
        if options.get("thread", "file") == "file":
            item["thread_id"] = item.pop("reply_to") or parent
        else:
            item["thread_id"] = item.pop("reply_to")
        if len(items) > 1:
            when = item["posted_at"][:16].replace("T", " ")
            suffix = " · ".join(part for part in (when, item["author"]) if part)
            item["title"] = f"{base_title}（{suffix}）" if suffix else f"{base_title}（{index + 1}）"
    return items


def check_places(src: Path, root: Path) -> None:
    real_src, real_root = src.resolve(), root.resolve()
    if real_src.is_relative_to(real_root) or real_root.is_relative_to(real_src):
        raise ValueError("アーカイブのフォルダと情報インテークのルートは、片方がもう片方の中に入らないようにしてください")


def in_range(item: dict, since: dt.date | None, until: dt.date | None) -> bool:
    moment = parse_moment(item["posted_at"])
    if moment is None:
        return since is None and until is None
    day = moment.date()
    return (since is None or day >= since) and (until is None or day <= until)


def collect(src: Path, options: dict) -> list[list[dict]]:
    """アーカイブを読み、スレッド（ファイル）ごとの項目の並びを、新しいスレッドから返す。"""
    threads = []
    for path in intake._files(src):
        items = [item for item in convert_file(src, path, options)
                 if in_range(item, options.get("since"), options.get("until"))]
        if items:
            threads.append(items)
    threads.sort(key=lambda items: max(intake._timestamp(i["posted_at"]) for i in items), reverse=True)
    if options.get("limit"):
        threads = threads[:options["limit"]]
    return threads


def subfolder_of(item: dict, options: dict) -> str:
    """書き込み先。Teams の書き出しは <source>/posts/<team>/<channel>（置き場所によらず同じ。過去分と inbox の
    同じ投稿が 1 つのファイルになる）。それ以外は <source>/imported/<アーカイブからのフォルダ>。"""
    source = options["source"]
    if item.get("export"):
        parts = [UNSAFE.sub("_", part).strip(" .") or "_" for part in item["channel"].split("/") if part]
        if parts and parts[0] == source:
            parts = parts[1:]
        base = options.get("subfolder") or f"{source}/posts"
        return "/".join([base, *parts])
    base = options.get("subfolder") or f"{source}/imported"
    folder = str(Path(item["file"]).parent.as_posix())
    return base if folder in ("", ".") else f"{base}/{folder}"


def live_options(source: str = "teams") -> dict:
    return {"source": source, "subfolder": "", "channel": "", "status": "open", "split": "auto",
            "message_pattern": None, "thread": "file", "since": None, "until": None, "limit": 0,
            "use_mtime": False, "id_pattern": ID_LINE, "encodings": ENCODINGS}


def sync_inbox(hub: Path, root: Path | None = None) -> dict:
    """情報インテークのルートに直接届いた Teams の書き出しを、投稿ごとの項目に変換する（何度呼んでもよい）。

    元のファイルは読むだけで書き換えない。項目として読まれるのは変換した写しだけ（intake.is_export）。
    更新時刻と大きさが前回と同じファイルは読み直さない。元から消えた投稿の写しは消さない。
    """
    hub = Path(hub)
    root = Path(root) if root else intake.read_root(hub)
    counts = {"新規": 0, "更新": 0, "変更なし": 0, "保留": 0}
    if root is None or not root.is_dir():
        return counts
    path_state = hub / LIVE_STATE
    try:
        known = json.loads(path_state.read_text(encoding="utf-8")).get("files", {})
        known = known if isinstance(known, dict) else {}
    except (OSError, ValueError, AttributeError):
        known = {}
    options = live_options()
    seen = {}
    for path in intake._files(root):
        relative = path.relative_to(root).as_posix()
        try:
            stat = path.stat()
        except OSError:
            continue
        signature = [stat.st_mtime_ns, stat.st_size]
        seen[relative] = signature
        if known.get(relative) == signature:
            continue
        text = read_text(path)
        if text is None or not intake.is_export(intake.parse_frontmatter(text)[0]):
            continue
        for item in convert_file(root, path, options):
            fields = {"status": "open", "thread_id": item["thread_id"], "channel": item["channel"],
                      "author": item["author"], "posted_at": item["posted_at"]}
            subfolder = subfolder_of(item, options)
            target = root / subfolder / intake._filename(options["source"], item["external_id"])
            before = target.read_bytes() if target.is_file() else None
            if item["ambiguous"] and before is not None:
                counts["保留"] += 1   # 同じ時刻・書き手の投稿は取り違えるおそれがあるので書き換えない
                continue
            target = intake.write_item(root, subfolder, source=options["source"], external_id=item["external_id"],
                                       title=item["title"], body=item["body"], fields=fields)
            after = target.read_bytes()
            counts["新規" if before is None else ("変更なし" if before == after else "更新")] += 1
            if before != after:
                # 書いた写しの印も今の値にしておき、次の回に読み直さない。
                written = target.stat()
                seen[target.relative_to(root).as_posix()] = [written.st_mtime_ns, written.st_size]
    if seen != known:
        intake._atomic_write(path_state, (json.dumps({"files": seen}, ensure_ascii=False) + "\n").encode("utf-8"))
    return counts


def sync_inbox_quietly(hub: Path, root: Path, label: str) -> None:
    """呼び出し側（フィード・印付け・原文の保管）を止めないよう、失敗はログだけにする。"""
    try:
        counts = sync_inbox(hub, root)
    except (OSError, ValueError) as error:
        print(f"{label}: Teams の書き出しを変換できません（{error}）", file=sys.stderr)
        return
    if counts["新規"] or counts["更新"] or counts["保留"]:
        print(f"{label}: Teams の書き出しを変換しました（新規 {counts['新規']}・更新 {counts['更新']}・"
              f"保留 {counts['保留']}）", file=sys.stderr)


def run(hub: Path, src: Path, options: dict, dry_run: bool = False) -> tuple[dict, list[dict]]:
    root = intake.read_root(hub)
    if root is None:
        raise ValueError(f"{hub / intake.CONFIG} がありません。初期設定で情報インテークのルートを決めてください")
    if not src.is_dir():
        raise ValueError(f"アーカイブのフォルダがありません: {src}")
    check_places(src, root)
    counts = {"新規": 0, "更新": 0, "変更なし": 0, "保留": 0}
    rows = []
    for items in collect(src, options):
        for item in items:
            subfolder = subfolder_of(item, options)
            target = root / subfolder / intake._filename(options["source"], item["external_id"])
            before = target.read_bytes() if target.is_file() else None
            fields = {"status": options.get("status", "open"), "thread_id": item["thread_id"],
                      "channel": item["channel"], "author": item["author"], "posted_at": item["posted_at"]}
            if item["ambiguous"] and before is not None:
                state = "保留"   # 同じ時刻・書き手の投稿は取り違えるおそれがあるので書き換えない
            elif not dry_run:
                target = intake.write_item(root, subfolder, source=options["source"],
                                           external_id=item["external_id"], title=item["title"],
                                           body=item["body"], fields=fields)
                after = target.read_bytes()
                state = "新規" if before is None else ("変更なし" if before == after else "更新")
            else:
                state = "新規" if before is None else "既存"
            if state in counts:
                counts[state] += 1
            rows.append({"state": state, "channel": item["channel"], "posted_at": item["posted_at"],
                         "author": item["author"], "title": item["title"], "external_id": item["external_id"],
                         "thread_id": item["thread_id"], "file": item["file"], "path": str(target)})
    return counts, rows


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="過去にアーカイブした Markdown を情報インテークの項目に変換する")
    parser.add_argument("--dir", required=True, help="ハブのフォルダ（.goalie/intake.json のあるところ）")
    parser.add_argument("--src", default="", help="過去のアーカイブのフォルダ（この下の .md を読む）")
    parser.add_argument("--inbox", action="store_true",
                        help="--src の代わりに、情報インテークのルートに届いた Teams の書き出しを変換する（フィードなどが自動で行う）")
    parser.add_argument("--source", default="teams", help="source（既定 teams）")
    parser.add_argument("--subfolder", default="", help="ルート配下の書き込み先（既定 <source>/imported）")
    parser.add_argument("--channel", default="", help="チャンネル名を固定する（既定 <source>/<アーカイブからのフォルダ>）")
    parser.add_argument("--status", default="open", choices=["open", "done"],
                        help="open はフィードに出る。done は記録だけ（フィードに出さず、原文の保管には写る）")
    parser.add_argument("--split", default="auto", choices=["auto", "rule", "heading", "file"],
                        help="rule は --- の区切り行、heading は投稿の見出し行で分ける。auto は区切り行があれば rule。"
                             "file は 1 ファイル 1 投稿")
    parser.add_argument("--message-pattern", default="",
                        help="投稿の見出し行の正規表現。名前付きグループ at（日時）・author・rest（同じ行の本文）を使える")
    parser.add_argument("--id-pattern", default=ID_LINE,
                        help="投稿の中の ID の行の正規表現（名前付きグループ id）。空にすると読まない")
    parser.add_argument("--thread", default="file", choices=["file", "message"],
                        help="file は 1 ファイル 1 スレッド、message は投稿ごとに別の出来事")
    parser.add_argument("--since", default="", help="この日以降の投稿だけ（YYYY-MM-DD）")
    parser.add_argument("--until", default="", help="この日までの投稿だけ（YYYY-MM-DD）")
    parser.add_argument("--limit", type=int, default=0, help="新しいスレッドから N 件だけ（試すとき用）")
    parser.add_argument("--use-mtime", action="store_true",
                        help="日時が見つからないときにファイルの更新日時を使う（既定は空のまま。取り込んだ時刻で埋めない）")
    parser.add_argument("--encoding", action="append", default=[], help="読む文字コード（既定 utf-8-sig, cp932）")
    parser.add_argument("--dry-run", action="store_true", help="書かずに、書く予定の項目を表示する")
    parser.add_argument("--json", action="store_true", help="一覧を JSON で表示する")
    args = parser.parse_args(argv)
    if args.inbox:
        try:
            counts = sync_inbox(Path(args.dir))
        except (OSError, ValueError) as error:
            print(f"import: {error}", file=sys.stderr)
            return 1
        print("import inbox: " + "・".join(f"{key} {value}" for key, value in counts.items()))
        return 0
    if not args.src:
        parser.error("--src か --inbox を指定してください")
    try:
        for given in (args.message_pattern, args.id_pattern):
            if given:
                re.compile(given)
        options = {
            "source": args.source.strip() or "teams", "subfolder": args.subfolder.strip().strip("/"),
            "channel": args.channel.strip(), "status": args.status, "split": args.split,
            "message_pattern": args.message_pattern or None, "thread": args.thread,
            "id_pattern": args.id_pattern,
            "since": dt.date.fromisoformat(args.since) if args.since else None,
            "until": dt.date.fromisoformat(args.until) if args.until else None,
            "limit": max(args.limit, 0), "use_mtime": args.use_mtime,
            "encodings": tuple(args.encoding) or ENCODINGS,
        }
        counts, rows = run(Path(args.dir), Path(args.src), options, args.dry_run)
    except (OSError, ValueError, re.error) as error:
        print(f"import: {error}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    else:
        for row in rows:
            when = row["posted_at"][:16].replace("T", " ") or "日時不明"
            print(f"{row['state']}\t{row['channel']}\t{when}\t{row['author'] or '-'}\t{row['title']}\t{row['file']}")
    label = "予定" if args.dry_run else "結果"
    print(f"import {label}: " + "・".join(f"{key} {value}" for key, value in counts.items())
          + (f"・既存 {sum(1 for r in rows if r['state'] == '既存')}" if args.dry_run else ""),
          file=sys.stderr if args.json else sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
