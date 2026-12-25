"""Teams の生データ（書き出し）を、情報インテークの共通形式の項目に変換して goalie の inbox に書くアダプタ。

生データの inbox（と過去のアーカイブ）は goalie の inbox の外に置き、読むだけで書き換えも移動もしない。
書き込みは intake.write_item に任せる（共通形式・同じ入力なら書かない・印付けの印を残す）。モデルは使わない。

入力: frontmatter の type が teams-channel か teams-chat の Markdown。1 スレッド 1 日 1 ファイルで、
team・channel・date・team_id・channel_id・message_id（スレッドの親投稿）を持つ。投稿は --- の行で区切り、
各投稿の先頭の行に時刻と書き手がある（「山田 太郎 10:03」「10:03 · 山田」「**山田** 2026/11/05 10:03」など）。
投稿の中の「message_id: 123」の行が返信ごとの ID。

- external_id（同一性）は返信ごとの message_id。無い古い書き出しだけ「arc-」とファイルの ID・時刻・書き手の短いハッシュにし、
  同じ時刻・書き手の投稿が複数あれば既存の写しは書き換えず保留する。時刻か書き手が読めない投稿は書かない。本文は ID に使わない。
- thread_id はチャンネルなら frontmatter の message_id（親投稿）。日をまたぐスレッドも同じ ID で 1 つにまとまる。
  チャット（teams-chat）には返信の構造が無いので「チャット ID＋投稿日（手元のタイムゾーン）」にし、1 チャット 1 日で 1 つにまとめる。
  投稿日は投稿の時刻で決めるので、遅れて取り込んだ発言も元の日に入る。
- channel は teams/<team>/<channel>（チャットは teams/chat/<channel>）。書き先は <goalie の inbox>/teams/<team>/<channel>/。
- 出どころとして adapter・connection（team_id）・origin（生データからの相対パス）・origin_hash（投稿の原文のハッシュ）を書く。
- posted_at は先頭の行の時刻（日付は frontmatter の date）。分からなければ空にし、取り込み時刻で埋めない。
- 書き出しには削除の知らせが無いので、このアダプタは削除（operation: delete）を書かない。入力に無いだけの投稿は消さない。
- 題は本文から作らない（チャンネル・日付・書き手だけ）。添付の埋め込みは「（添付: 名前）」に置き換え、添付ファイルは写さない。
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import sys
from pathlib import Path

import layout

sys.path.insert(0, str(Path(__file__).resolve().parent))
import intake  # noqa: E402

ADAPTER = "teams_adapter/1"
SOURCE = "teams"
TYPES = intake.EXPORT_TYPES
STATE = Path(".goalie/teams-adapter.json")   # 生データのファイルごとの更新時刻と大きさ（変わらないファイルは読み直さない）
ENCODINGS = ("utf-8-sig", "cp932")
DATE = r"\d{4}\s*[-/.年]\s*\d{1,2}\s*[-/.月]\s*\d{1,2}(?:\s*日)?(?:\s*[(（][^)）]{1,3}[)）])?"
CLOCK = r"(?:午前|午後|AM|PM|am|pm)?\s*\d{1,2}:\d{2}(?::\d{2})?(?:\s*(?:AM|PM|am|pm))?"
ISO_TIME = r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:[.,]\d+)?)?(?:Z|[+-]\d{2}:?\d{2})"
ANY_TIME = re.compile(rf"{ISO_TIME}|{DATE}(?:(?:\s+|T|\s*,\s*){CLOCK})?|{CLOCK}")
# 投稿の区切り。--- のほか、変換で —- や —— になったものも区切りとみなす。
RULE = re.compile(r"^\s*(?:-{3,}|-*[—–][—–-]*|\*{3,}|_{3,})\s*$")
ID_LINE = re.compile(r"^\s*(?:<!--\s*)?(?:message[_-]?id|msg[_-]?id|id)\s*[:=]\s*`?(?P<id>[\w.:@/+=-]+)`?\s*(?:-->)?\s*$")
EMBED = re.compile(r"!\[\[([^\]|]+)(?:\|[^\]]*)?\]\]|!\[[^\]]*\]\(([^)\s]+)[^)]*\)")
UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_text(path: Path) -> str | None:
    """UTF-8 を先に、だめなら Shift_JIS（cp932）で読む。バイナリは読まない。開けなければ OSError。"""
    raw = path.read_bytes()
    if b"\0" in raw:
        return None
    for encoding in ENCODINGS:
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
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
    def name(match: re.Match) -> str:
        target = (match[1] or match[2] or "").strip().replace("\\", "/")
        return f"（添付: {Path(target).name or '名前なし'}）"
    return EMBED.sub(name, text)


def parse_header(line: str) -> tuple[str, str] | None:
    """投稿の先頭の行から（日時か時刻, 書き手）を読む。時刻が無ければ None（その行は本文に残す）。"""
    found = ANY_TIME.search(line)
    if not found or len(line) > 120:
        return None
    author = line[:found.start()] + " " + line[found.end():]
    author = re.sub(r"[#*_`>\[\]()（）:：·・|｜,，]+", " ", author)
    author = re.sub(r"\s+", " ", author).strip(" -–—")
    return found.group(0).strip(), author[:60]


def split_posts(body: str) -> list[dict]:
    """--- の行で投稿に分け、各投稿の時刻・書き手・ID・本文・原文を返す。"""
    sections, current = [], []
    for line in body.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if RULE.match(line):
            sections.append(current)
            current = []
        else:
            current.append(line)
    sections.append(current)
    posts = []
    for section in sections:
        if not any(line.strip() for line in section):
            continue
        first = next(index for index, line in enumerate(section) if line.strip())
        header = parse_header(section[first].strip())
        post = {"at": header[0] if header else "", "author": header[1] if header else "", "id": "", "lines": [],
                "raw": "\n".join(section).strip("\n")}
        for line in section[first + 1:] if header else section[first:]:
            found = ID_LINE.match(line)
            if found and not post["id"]:
                post["id"] = found["id"].strip()
                continue
            post["lines"].append(line)
        post["body"] = strip_embeds("\n".join(post.pop("lines")).strip("\n"))
        posts.append(post)
    return posts


def file_key(fields: dict) -> str:
    """生データのファイルの同一性（type・team_id・channel_id・message_id・date）。置き場所や名前には依らない。"""
    return "\0".join(fields.get(key, "").strip() for key in ("type", "team_id", "channel_id", "message_id", "date"))


def channel_of(fields: dict) -> str:
    team, name = fields.get("team", "").strip(), fields.get("channel", "").strip()
    if fields.get("type", "").strip() == "teams-chat":
        return f"{SOURCE}/chat/{name or fields.get('channel_id', '').strip() or 'unknown'}"
    return "/".join(part for part in (SOURCE, team, name or fields.get("channel_id", "").strip() or "unknown") if part)


def subfolder_of(channel: str, options: dict) -> str:
    parts = [UNSAFE.sub("_", part).strip(" .") or "_" for part in channel.split("/") if part]
    if parts and parts[0] == SOURCE:
        parts = parts[1:]
    return "/".join([options.get("subfolder") or SOURCE, *parts])


def convert_file(src: Path, path: Path) -> tuple[list[dict], int]:
    """生データの 1 ファイルを共通形式の項目にする。Teams の書き出しでなければ空。2 つ目は書かなかった投稿の数。"""
    text = read_text(path)
    if text is None:
        return [], 0
    fields, body = intake.parse_frontmatter(text)
    if fields.get("type", "").strip() not in TYPES or fields.get("source", "").strip():
        return [], 0
    relative = path.relative_to(src).as_posix()
    channel = channel_of(fields)
    day_moment = parse_moment(fields.get("date", "").strip()[:10])
    day = day_moment.date().isoformat() if day_moment else ""
    thread = fields.get("message_id", "").strip()
    chat = fields.get("type", "").strip() == "teams-chat"
    chat_key = (fields.get("channel_id") or fields.get("channel") or "").strip() or channel
    connection = (fields.get("team_id") or fields.get("channel_id") or "").strip()
    items, counts, skipped = [], {}, 0
    for post in split_posts(body):
        if not post["body"].strip():
            continue   # 本文の無い投稿は書かない（共通形式の upsert は本文が必須）
        moment = parse_moment(post["at"]) or (parse_moment(f"{day} {post['at']}") if day and post["at"] else None)
        if post["id"]:
            external_id, signature = post["id"], ""
        elif moment and post["author"]:
            signature = f"{iso(moment)}\0{post['author']}"
            counts[signature] = counts.get(signature, 0) + 1
            external_id = "arc-" + sha(f"{file_key(fields)}\0{signature}\0{counts[signature]}")[:16]
        else:
            skipped += 1   # ID も時刻・書き手も無い投稿は見分けられないので書かない
            continue
        when = iso(moment)[:16].replace("T", " ")
        title = " · ".join(part for part in (channel.split("/", 1)[-1], when or day, post["author"]) if part)
        items.append({"external_id": external_id, "signature": signature, "title": title,
                      "body": post["body"].strip("\n") + "\n", "channel": channel, "file": relative,
                      "fields": {"thread_id": chat_thread(chat_key, moment, day) if chat else thread,
                                 "channel": channel, "author": post["author"],
                                 "posted_at": iso(moment), "connection": connection, "adapter": ADAPTER,
                                 "origin": relative, "origin_hash": sha(post["raw"])}})
    for item in items:
        item["ambiguous"] = bool(item["signature"]) and counts.get(item.pop("signature"), 0) > 1
    return items, skipped


def chat_thread(key: str, moment: dt.datetime | None, day: str) -> str:
    """チャットのまとまり: チャット ID と投稿日。日付は書かれた時刻のままの日（+09:00 なら日本の日付）で、
    実行する PC のタイムゾーンでは変えない。日付が分からなければチャット ID だけ。"""
    when = moment.date().isoformat() if moment else day
    return f"chat-{key}-{when}" if when else f"chat-{key}"


def check_places(src: Path, root: Path) -> None:
    real_src, real_root = src.resolve(), root.resolve()
    if real_src.is_relative_to(real_root) or real_root.is_relative_to(real_src):
        raise ValueError("Teams の生データのフォルダは goalie の inbox（情報インテークのルート）の外に置いてください")


def in_range(item: dict, since: dt.date | None, until: dt.date | None) -> bool:
    moment = parse_moment(item["fields"]["posted_at"])
    if moment is None:
        return since is None and until is None
    return (since is None or moment.date() >= since) and (until is None or moment.date() <= until)


def load_state(hub: Path) -> dict:
    try:
        data = json.loads(layout.at(hub, STATE).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    sources = data.get("sources") if isinstance(data, dict) else None
    if not isinstance(sources, dict):
        return {}
    return {key: value for key, value in sources.items() if isinstance(value, dict)}


def run(hub: Path, src: Path, options: dict | None = None, dry_run: bool = False) -> tuple[dict, list[dict]]:
    """生データのフォルダを読み、共通形式の項目を書く。何度呼んでもよい。"""
    options = options or {}
    hub, src = Path(hub), Path(src)
    root = intake.read_root(hub)
    if root is None:
        raise ValueError(f"{layout.at(hub, intake.CONFIG)} がありません。初期設定で情報インテークのルートを決めてください")
    if not src.is_dir():
        raise ValueError(f"Teams の生データのフォルダがありません: {src}")
    check_places(src, root)
    if not dry_run:
        intake.ensure_gitignore(root, intake.INBOX_IGNORE)
    filtered = bool(options.get("since") or options.get("until") or options.get("limit"))
    states = load_state(hub)
    known = {} if filtered or options.get("full") else states.get(str(src.resolve()), {})
    seen, threads = {}, []
    counts = {"新規": 0, "更新": 0, "変更なし": 0, "保留": 0, "ID なし": 0}
    for path in intake._files(src):
        relative = path.relative_to(src).as_posix()
        try:
            stat = path.stat()
        except OSError:
            continue
        signature = [stat.st_mtime_ns, stat.st_size]
        seen[relative] = signature
        if known.get(relative) == signature:
            continue
        try:
            items, skipped = convert_file(src, path)
        except OSError:   # ほかのアプリが開いている・同期の途中など。読み済みにせず次の回に読み直す
            seen.pop(relative)
            counts["読めない"] = counts.get("読めない", 0) + 1
            continue
        counts["ID なし"] += skipped
        items = [item for item in items if in_range(item, options.get("since"), options.get("until"))]
        if items:
            threads.append(items)
    threads.sort(key=lambda items: max(intake._timestamp(i["fields"]["posted_at"]) for i in items), reverse=True)
    if options.get("limit"):
        threads = threads[:options["limit"]]
    rows = []
    for items in threads:
        for item in items:
            subfolder = subfolder_of(item["channel"], options)
            target = root / subfolder / intake._filename(SOURCE, item["external_id"])
            before = target.read_bytes() if target.is_file() else None
            fields = {"status": options.get("status", "open"), **item["fields"]}
            if options.get("status") == "done" and before is not None:
                state = "変更なし"   # 過去分で既存の新着や編集を上書きしない
            elif item["ambiguous"] and before is not None:
                state = "保留"   # 同じ時刻・書き手の投稿は取り違えるおそれがあるので書き換えない
            elif dry_run:
                state = "新規" if before is None else "既存"
            else:
                target = intake.write_item(root, subfolder, source=SOURCE, external_id=item["external_id"],
                                           title=item["title"], body=item["body"], fields=fields)
                after = target.read_bytes()
                state = "新規" if before is None else ("変更なし" if before == after else "更新")
            if state in counts:
                counts[state] += 1
            rows.append({"state": state, "channel": item["channel"], "posted_at": fields["posted_at"],
                         "author": fields["author"], "title": item["title"], "external_id": item["external_id"],
                         "thread_id": fields["thread_id"], "file": item["file"], "path": str(target)})
    if not dry_run and not filtered:
        states[str(src.resolve())] = seen
        intake._atomic_write(layout.at(hub, STATE), (json.dumps({"sources": states}, ensure_ascii=False) + "\n").encode("utf-8"))
    return counts, rows


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Teams の生データを情報インテークの共通形式の項目にする")
    parser.add_argument("--dir", required=True, help="ハブのフォルダ（.goalie/intake.json のあるところ）")
    parser.add_argument("--src", required=True, action="append",
                        help="Teams の生データのフォルダ（inbox や過去のアーカイブ）。複数可。goalie の inbox の外に置く")
    parser.add_argument("--subfolder", default="", help="goalie の inbox の中の書き込み先（既定 teams）")
    parser.add_argument("--status", default="open", choices=["open", "done"],
                        help="open はフィードに出る。done は記録だけ（フィードと印付けには出さず、原文の保管には写る）")
    parser.add_argument("--since", default="", help="この日以降の投稿だけ（YYYY-MM-DD）")
    parser.add_argument("--until", default="", help="この日までの投稿だけ（YYYY-MM-DD）")
    parser.add_argument("--limit", type=int, default=0, help="新しいスレッドから N 件だけ（試すとき用）")
    parser.add_argument("--full", action="store_true", help="前回から変わっていないファイルも読み直す")
    parser.add_argument("--dry-run", action="store_true", help="書かずに、書く予定の項目を表示する")
    parser.add_argument("--json", action="store_true", help="一覧を JSON で表示する")
    args = parser.parse_args(argv)
    try:
        options = {"subfolder": args.subfolder.strip().strip("/"), "status": args.status, "full": args.full,
                   "since": dt.date.fromisoformat(args.since) if args.since else None,
                   "until": dt.date.fromisoformat(args.until) if args.until else None,
                   "limit": max(args.limit, 0)}
        total, rows = {}, []
        for src in args.src:
            counts, found = run(Path(args.dir), Path(src), options, args.dry_run)
            rows.extend(found)
            for key, value in counts.items():
                total[key] = total.get(key, 0) + value
    except (OSError, ValueError) as error:
        print(f"teams: {error}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    else:
        for row in rows:
            when = row["posted_at"][:16].replace("T", " ") or "日時不明"
            print(f"{row['state']}\t{row['channel']}\t{when}\t{row['author'] or '-'}\t{row['file']}")
    if args.dry_run:
        total["既存"] = sum(1 for row in rows if row["state"] == "既存")
    print(f"teams {'予定' if args.dry_run else '結果'}: " + "・".join(f"{k} {v}" for k, v in total.items()),
          file=sys.stderr if args.json else sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
