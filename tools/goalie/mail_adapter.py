"""Outlook のメールをプレーンテキストで置いたフォルダを読み、情報インテークの共通形式の項目にして goalie の inbox に書くアダプタ。

メールのフォルダは goalie の inbox の外に置き、読むだけで書き換えも移動もしない。
書き込みは intake.write_item に任せる（共通形式・同じ入力なら書かない・印付けの印を残す）。モデルは使わない。

入力: 1 メール 1 ファイルの .txt（.md も可）。先頭に見出しの行が並び、空行の後が本文。

    差出人：    test <test@example.com>
    送信日時：    2026年12月18日金曜日　10:54
    宛先：    test.user
    件名：    テスト

    本文です。

- 見出しは 差出人・送信日時・宛先・CC・BCC・件名・添付ファイル・重要度（英語の From・Sent・To・Cc・Subject なども）。
  区切りは全角・半角のコロン、値の前の空白・タブ・全角空白は読み飛ばす。差出人と送信日時が無いファイルはメールとみなさない。
- external_id（同一性）は差出人のアドレス・送信日時・件名の短いハッシュ（「mail-」）。本文やファイルの置き場所は ID に使わない。
  同じ ID の写しが別のファイルから作られていて、そのファイルがまだあれば書き換えず「保留」と数える（同じメールを 2 か所に置いた場合など）。
- thread_id は次の順に決め、どの決まりで作ったかを thread_rule に書く。
  1. references: Message-ID・In-Reply-To・References の行があれば、References の先頭（無ければ In-Reply-To、自分の Message-ID）。
  2. gitlab: 通知らしい差出人のメールで、本文に GitLab の課題・MR・エピックのリンク（/-/issues/12・/-/merge_requests/34 など）があれば、
     ホスト＋プロジェクト＋種類＋番号（「git.example.com/group/app#12」、MR は「!34」、エピックは「&5」）でまとめる。
     リンクのホストが差出人のドメインと同じか、どちらかがもう一方のサブドメインのときだけ使う（関係のないホストのリンクではまとめない）。
     本文に別の対象のリンクが複数あれば、件名の末尾「(#12)」「(!34)」で 1 つに絞り、絞れなければまとめない。
  3. jira: 通知らしい差出人のメールで、本文に Jira の課題のリンク（/browse/PROJ-123）があれば、ホスト＋課題キー（「jira.example.com/PROJ-123」）で
     まとめる。ホストの条件と、別の課題のリンクが複数あるとき件名の課題キーで絞る（絞れなければまとめない）のは GitLab と同じ。
     別の Jira の環境の同じキーは別の課題として扱う。
  4. system: そのほかの通知らしい差出人（noreply・notifications・redmine など）は件名でまとめず、そのメールだけのスレッドにする。
     件名が同じでも別の課題のことがあるため。
  5. subject: 件名から RE:・FW:・返信:・転送: などを外した短いハッシュ。返信は元のメールと同じスレッドになる。
- channel は mail/<メールのフォルダからの相対フォルダ>（直下なら mail）。書き先は <goalie の inbox>/mail/<送信年月>/ で、
  置き場所はフォルダに依らない（Outlook でフォルダを移したメールも同じ写しを更新し、channel と origin が変わる）。
- 本文の先頭に 件名・宛先・CC・添付・重要度 を書く（印付けが宛先か CC かを見分けられるように）。
  本文の下に引用された以前のやりとり（「-----Original Message-----」や差出人・送信日時の行が続くところから後）は省く。
  上に何も書いていない転送は省かない。
- posted_at は送信日時（タイムゾーンが無ければ手元の時刻）。出どころとして adapter・origin（相対パス）・origin_hash（原文のハッシュ）を書く。
- メールの削除は分からないので、このアダプタは削除（operation: delete）を書かない。フォルダから消えただけの項目は消さない。
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import sys
import unicodedata
from email.utils import parsedate_to_datetime
from pathlib import Path

import layout

sys.path.insert(0, str(Path(__file__).resolve().parent))
import intake  # noqa: E402
from teams_adapter import UNSAFE, iso, parse_moment  # noqa: E402

ADAPTER = "mail_adapter/1"
SOURCE = "mail"
SUFFIXES = (".txt", ".md")
STATE = Path(".goalie/mail-adapter.json")   # ファイルごとの更新時刻と大きさ（変わらないファイルは読み直さない）
LABELS = {
    "from": ("差出人", "送信者", "from"),
    "sent": ("送信日時", "送信日", "日時", "sent", "date"),
    "to": ("宛先", "to"),
    "cc": ("cc",),
    "bcc": ("bcc",),
    "subject": ("件名", "subject"),
    "attachments": ("添付ファイル", "添付", "attachments"),
    "importance": ("重要度", "importance"),
    "message_id": ("message-id", "メッセージid"),
    "in_reply_to": ("in-reply-to",),
    "references": ("references",),
}
LABEL_OF = {name: key for key, names in LABELS.items() for name in names}
HEADER = re.compile(r"^\s*([^\s:：][^:：]{0,15}?)\s*[:：]\s*(.*)$")
REPLY_PREFIX = re.compile(r"^\s*(?:re|fw|fwd|返信|転送|答复|回复)\s*(?:\[\d+\])?\s*:\s*", re.I)
MONTHS = {name: number for number, names in enumerate(
    (("january", "jan"), ("february", "feb"), ("march", "mar"), ("april", "apr"), ("may",), ("june", "jun"),
     ("july", "jul"), ("august", "aug"), ("september", "sep", "sept"), ("october", "oct"),
     ("november", "nov"), ("december", "dec")), 1) for name in names}
CLOCK = r"(?:(午前|午後|am|pm)\s*)?(\d{1,2}):(\d{2})(?::(\d{2}))?(?:\s*(am|pm))?"
JA_DATE = re.compile(r"^(\d{4})\s*[年/.-]\s*(\d{1,2})\s*[月/.-]\s*(\d{1,2})\s*日?\s*"
                     r"(?:[(]?\s*[月火水木金土日](?:曜日?)?\s*[)]?)?\s*,?\s*" + CLOCK + r"\s*$", re.I)
EN_DATE = re.compile(r"^(?:[a-z]+,?\s+)?(?:([a-z]+)\.?\s+(\d{1,2}),?|(\d{1,2})\s+([a-z]+)\.?,?)\s+(\d{4}),?\s+(?:at\s+)?"
                     + CLOCK + r"\s*$", re.I)
# メールの原文の Date（「Fri, 18 Dec 2026 10:54:00 +0900 (JST)」）。時差まで書かれたものだけをここで読む。
RFC_DATE = re.compile(r"^(?:[a-z]{3},\s*)?\d{1,2}\s+[a-z]{3}\s+\d{4}\s+\d{1,2}:\d{2}(?::\d{2})?\s+"
                      r"(?:(?P<offset>[+-]\d{4})|GMT|UTC|UT|Z)(?:\s*\([^()]*\))?$", re.I)
QUOTE_RULE = re.compile(r"^\s*-{2,}\s*(?:original message|元のメッセージ|転送されたメッセージ|forwarded message)\s*-{2,}\s*$",
                        re.I)
LINE_RULE = re.compile(r"^\s*_{10,}\s*$")
# GitLab の課題・MR・エピックのリンク。/-/ を挟むのが GitLab の形（エピックはグループの下）。
GITLAB_LINK = re.compile(r"https?://(?P<host>[\w.-]+(?::\d+)?)/(?P<path>(?:groups/)?[\w.~-]+(?:/[\w.~-]+)*?)/-/"
                         r"(?P<kind>issues|work_items|merge_requests|epics)/(?P<number>\d+)\b")
GITLAB_KINDS = {"issues": "#", "work_items": "#", "merge_requests": "!", "epics": "&"}
GITLAB_SUBJECT = re.compile(r"\(([#!&])(\d+)\)\s*$")   # 「group/app | 題 (#12)」の末尾
# Jira の課題のリンク（/browse/PROJ-123、?focusedCommentId= などが続いてもよい）。
JIRA_LINK = re.compile(r"https?://(?P<host>[\w.-]+(?::\d+)?)/(?:[\w.~-]+/)*browse/(?P<key>[A-Z][A-Z0-9_]+-\d+)\b")
JIRA_KEY = re.compile(r"\b([A-Z][A-Z0-9_]+-\d+)\b")   # 件名の「[JIRA] (PROJ-123) 題」など
MESSAGE_ID = re.compile(r"<\s*([^<>\s]+)\s*>")
# 人ではなくシステムが送る通知の差出人（アドレスの @ より前）。件名が同じでも別の課題のことがあるので件名でまとめない。
SYSTEM_SENDER = re.compile(r"^(?:no-?reply|do-?not-?reply|donotreply|notifications?|notify|notifier|alerts?|"
                           r"gitlab|jira|redmine|github|jenkins|bot|mailer-daemon|postmaster)(?:[+._-].*)?$", re.I)


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_text(path: Path) -> str | None:
    """UTF-16（BOM 付き）・UTF-8・Shift_JIS（cp932）の順に読む。バイナリは読まない。開けなければ OSError。"""
    raw = path.read_bytes()
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        try:
            return raw.decode("utf-16")
        except UnicodeDecodeError:
            return None
    if b"\0" in raw:
        return None
    for encoding in ("utf-8-sig", "cp932"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return None


def plain(value: str) -> str:
    """全角の英数字・記号・空白を半角にし、空白を 1 つにまとめる。"""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", value or "")).strip()


def label_of(line: str) -> tuple[str, str] | None:
    match = HEADER.match(unicodedata.normalize("NFKC", line))
    if not match:
        return None
    key = LABEL_OF.get(plain(match[1]).lower())
    if key is None:
        return None
    original = re.match(r"^\s*[^:：]*[:：](.*)$", line)
    return key, re.sub(r"[\s\u3000]+", " ", original[1] if original else match[2]).strip()


def parse_sent(value: str) -> dt.datetime | None:
    """2026年12月18日金曜日　10:54 / 2026/12/18 (金) 午後1:05 / Friday, December 18, 2026 10:54 AM /
    Fri, 18 Dec 2026 10:54:00 +0900 / ISO 8601。"""
    text = plain(value)
    if rfc := RFC_DATE.match(text):
        # parsedate_to_datetime normalizes invalid offsets like +0960 to +1000.
        # An unreadable offset must not silently change the recorded send time.
        offset = rfc["offset"]
        if offset and (int(offset[1:3]) > 23 or int(offset[3:]) > 59):
            return None
        try:
            moment = parsedate_to_datetime(text)
        except (TypeError, ValueError):
            return None
        return moment if moment.tzinfo else moment.replace(tzinfo=dt.timezone.utc)   # -0000 は UTC の時刻
    found = JA_DATE.match(text)
    if found:
        year, month, day, pre, hour, minute, second, post = found.groups()
    else:
        found = EN_DATE.match(text)
        if not found:
            return parse_moment(text)
        name1, day1, day2, name2, year, pre, hour, minute, second, post = found.groups()
        month = MONTHS.get((name1 or name2 or "").lower())
        day = day1 or day2
        if month is None:
            return None
    hour_value = int(hour)
    half = (pre or post or "").lower()
    if half in ("午後", "pm") and hour_value < 12:
        hour_value += 12
    elif half in ("午前", "am") and hour_value == 12:
        hour_value = 0
    try:
        return dt.datetime(int(year), int(month), int(day), hour_value, int(minute), int(second or 0)).astimezone()
    except ValueError:
        return None


def split_sender(value: str) -> tuple[str, str]:
    """「名前 <addr>」から（表示名, アドレス）。アドレスが無ければ空。"""
    match = re.search(r"<\s*([^<>\s]+@[^<>\s]+)\s*>", value)
    if match:
        name = (value[:match.start()] + value[match.end():]).strip().strip('"').strip()
        return name or match[1], match[1]
    match = re.search(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+", value)
    return value.strip().strip('"').strip(), match[0] if match else ""


def thread_subject(subject: str) -> str:
    """RE:・FW: などの前置きを外した件名（比較用に半角・小文字）。"""
    text = plain(subject)
    while True:
        stripped = REPLY_PREFIX.sub("", text, count=1)
        if stripped == text:
            return text.lower()
        text = stripped


def related_host(host: str, domain: str) -> bool:
    """リンクのホストと差出人のドメインが同じか、どちらかがもう一方のサブドメインか。"""
    host, domain = host.partition(":")[0].lower().rstrip("."), domain.lower().rstrip(".")
    return bool(host and domain) and (host == domain or host.endswith("." + domain) or domain.endswith("." + host))


def gitlab_target(text: str, subject: str, domain: str) -> str:
    """GitLab の通知の対象（「host/group/project#12」など）。差出人のドメインに関係のないリンクや、絞れないときは空。"""
    found = {}
    for match in GITLAB_LINK.finditer(text):
        if not related_host(match["host"], domain):
            continue
        sign = GITLAB_KINDS[match["kind"]]
        key = f"{match['host'].lower()}/{match['path'].strip('/')}{sign}{match['number']}"
        found.setdefault((sign, match["number"]), set()).add(key)
    if not found:
        return ""
    if len(found) > 1:
        hint = GITLAB_SUBJECT.search(plain(subject))
        found = {key: value for key, value in found.items() if hint and key == (hint[1], hint[2])}
    keys = set().union(*found.values()) if found else set()
    return keys.pop() if len(keys) == 1 else ""


def jira_target(text: str, subject: str, domain: str) -> str:
    """Jira の通知の対象（「host/PROJ-123」）。差出人のドメインに関係のないリンクや、絞れないときは空。"""
    found = {}
    for match in JIRA_LINK.finditer(text):
        if related_host(match["host"], domain):
            found.setdefault(match["key"], set()).add(f"{match['host'].lower()}/{match['key']}")
    if len(found) > 1:
        hints = set(JIRA_KEY.findall(plain(subject)))
        found = {key: value for key, value in found.items() if key in hints}
    keys = set().union(*found.values()) if found else set()
    return keys.pop() if len(keys) == 1 else ""


def thread_of(headers: dict, address: str, subject: str, external_id: str, text: str = "") -> tuple[str, str]:
    """（thread_id, thread_rule）。返信の見出し → GitLab・Jira の通知 → そのほかの通知 → 件名 の順。"""
    ids = [*MESSAGE_ID.findall(headers.get("references", "")), *MESSAGE_ID.findall(headers.get("in_reply_to", "")),
           *MESSAGE_ID.findall(headers.get("message_id", ""))]
    if ids:
        return "msg-" + sha(ids[0].lower())[:16], "references"
    if address and SYSTEM_SENDER.match(address.split("@", 1)[0]):
        domain = address.split("@", 1)[1]
        for rule, find in (("gitlab", gitlab_target), ("jira", jira_target)):
            target = find(text, subject, domain)
            if target:
                return f"{rule}:{target}", rule
        return external_id, "system"
    topic = thread_subject(subject)
    if topic:
        return "subj-" + sha(topic)[:16], "subject"
    return external_id, "single"


def cut_history(lines: list[str]) -> tuple[list[str], bool]:
    """引用された以前のやりとりの始まりで切る。上に何も無ければ（本文の無い転送）切らない。"""
    def header_at(index: int, keys: tuple[str, ...]) -> bool:
        seen = 0
        for line in lines[index:]:
            if not line.strip():
                continue
            found = label_of(line)
            if found and found[0] in keys:
                return True
            seen += 1
            if seen >= 3:
                return False
        return False

    for index, line in enumerate(lines):
        start = None
        if QUOTE_RULE.match(line) or (LINE_RULE.match(line) and header_at(index + 1, ("from",))):
            start = index
        else:
            found = label_of(line)
            if found and found[0] == "from" and header_at(index + 1, ("sent",)):
                start = index
        if start is not None:
            if any(text.strip() for text in lines[:start]):
                return lines[:start], True
            return lines, False
    return lines, False


def parse_mail(text: str) -> dict | None:
    """1 メール分の見出しと本文。差出人と送信日時が読めなければ None。"""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    index = 0
    while index < len(lines) and not lines[index].strip():
        index += 1
    headers, last = {}, None
    while index < len(lines) and lines[index].strip():
        found = label_of(lines[index])
        if found and found[0] not in headers:
            headers[found[0]] = found[1]
            last = found[0]
        elif last is None:
            return None   # 見出しで始まらないファイルはメールではない
        else:
            headers[last] = (headers[last] + " " + plain(lines[index])).strip()   # 長い宛先の折り返し
        index += 1
    if not headers.get("from") or not headers.get("sent"):
        return None
    body, cut = cut_history(lines[index + 1:])
    return {"headers": headers, "body": "\n".join(body).strip("\n"), "cut": cut}


def compose_body(mail: dict) -> str:
    headers = mail["headers"]
    top = [f"件名: {headers.get('subject') or '（件名なし）'}"]
    for key, label in (("to", "宛先"), ("cc", "CC"), ("bcc", "BCC"), ("attachments", "添付"), ("importance", "重要度")):
        if headers.get(key):
            top.append(f"{label}: {headers[key]}")
    parts = ["\n".join(top)]
    if mail["body"].strip():
        parts.append(mail["body"])
    if mail["cut"]:
        parts.append("（以前のやりとりは省略）")
    return "\n\n".join(parts) + "\n"


def channel_of(relative: str) -> str:
    folders = [UNSAFE.sub("_", part).strip(" .") or "_" for part in Path(relative).parent.parts]
    return "/".join([SOURCE, *folders])


def convert_file(src: Path, path: Path) -> dict | None:
    """1 ファイルを共通形式の項目にする。メールでなければ None。"""
    text = read_text(path)
    if text is None:
        return None
    mail = parse_mail(text)
    if mail is None:
        return None
    headers = mail["headers"]
    moment = parse_sent(headers["sent"])
    if moment is None:
        return None   # 送信日時が読めないメールは見分けられないので書かない
    name, address = split_sender(headers["from"])
    sender = address.lower() if address else plain(headers["from"]).lower()
    subject = headers.get("subject", "")
    relative = path.relative_to(src).as_posix()
    sent = moment.strftime("%Y-%m-%dT%H:%M:%S")   # 書かれた時刻そのもの（手元のタイムゾーンが変わっても ID は変わらない）
    external_id = "mail-" + sha(f"{sender}\0{sent}\0{plain(subject)}")[:16]
    thread_id, rule = thread_of(headers, address, subject, external_id, mail["body"])
    channel = channel_of(relative)
    return {"external_id": external_id, "title": plain(subject) or "（件名なし）", "body": compose_body(mail),
            "channel": channel, "file": relative,
            "fields": {"thread_id": thread_id, "thread_rule": rule, "channel": channel,
                       "author": name, "posted_at": iso(moment), "adapter": ADAPTER,
                       "origin": relative, "origin_hash": sha(text)}}


def check_places(src: Path, root: Path) -> None:
    real_src, real_root = src.resolve(), root.resolve()
    if real_src.is_relative_to(real_root) or real_root.is_relative_to(real_src):
        raise ValueError("メールのフォルダは goalie の inbox（情報インテークのルート）の外に置いてください")


def in_range(item: dict, since: dt.date | None, until: dt.date | None) -> bool:
    day = parse_moment(item["fields"]["posted_at"]).date()
    return (since is None or day >= since) and (until is None or day <= until)


def load_state(hub: Path) -> dict:
    try:
        data = json.loads(layout.at(hub, STATE).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    sources = data.get("sources") if isinstance(data, dict) else None
    if not isinstance(sources, dict):
        return {}
    return {key: value for key, value in sources.items() if isinstance(value, dict)}


def held_by_other(target: Path, item: dict, src: Path) -> bool:
    """同じ ID の写しが別のファイルから作られていて、そのファイルがまだあるか（取り違え・二重の置き場所）。"""
    if not target.is_file():
        return False
    loaded = intake._read(target)
    old = intake.parse_frontmatter(loaded[0])[0] if loaded else {}
    origin = old.get("origin", "")
    return bool(origin) and origin != item["file"] and (src / origin).is_file()


def run(hub: Path, src: Path, options: dict | None = None, dry_run: bool = False) -> tuple[dict, list[dict]]:
    """メールのフォルダを読み、共通形式の項目を書く。何度呼んでもよい。"""
    options = options or {}
    hub, src = Path(hub), Path(src)
    root = intake.read_root(hub)
    if root is None:
        raise ValueError(f"{layout.at(hub, intake.CONFIG)} がありません。初期設定で情報インテークのルートを決めてください")
    if not src.is_dir():
        raise ValueError(f"メールのフォルダがありません: {src}")
    check_places(src, root)
    filtered = bool(options.get("since") or options.get("until") or options.get("limit"))
    states = load_state(hub)
    known = {} if filtered or options.get("full") else states.get(str(src.resolve()), {})
    seen, items = {}, []
    counts = {"新規": 0, "更新": 0, "変更なし": 0, "保留": 0, "メール以外": 0}
    for path in intake._files(src, SUFFIXES):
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
            item = convert_file(src, path)
        except OSError:   # ほかのアプリが開いている・同期の途中など。読み済みにせず次の回に読み直す
            seen.pop(relative)
            counts["読めない"] = counts.get("読めない", 0) + 1
            continue
        if item is None:
            counts["メール以外"] += 1
        elif in_range(item, options.get("since"), options.get("until")):
            items.append(item)
    items.sort(key=lambda item: intake._timestamp(item["fields"]["posted_at"]), reverse=True)
    if options.get("limit"):
        items = items[:options["limit"]]
    rows, written = [], set()
    for item in items:
        # 置き場所は送信月だけで決める。Outlook でフォルダを移したメールも同じ写しを更新する（channel は frontmatter に書く）。
        subfolder = f"{options.get('subfolder') or SOURCE}/{item['fields']['posted_at'][:7]}"
        target = root / subfolder / intake._filename(SOURCE, item["external_id"])
        before = target.read_bytes() if target.is_file() else None
        fields = {"status": options.get("status", "open"), **item["fields"]}
        if item["external_id"] in written or held_by_other(target, item, src):
            state = "保留"   # 同じメールの別の置き場所か、取り違えのおそれ。先の写しを書き換えない
        elif dry_run:
            state = "新規" if before is None else "既存"
        else:
            target = intake.write_item(root, subfolder, source=SOURCE, external_id=item["external_id"],
                                       title=item["title"], body=item["body"], fields=fields)
            after = target.read_bytes()
            state = "新規" if before is None else ("変更なし" if before == after else "更新")
        if state == "保留":
            seen.pop(item["file"], None)   # 元のファイルが消えたら次回取り込めるようにする
        else:
            written.add(item["external_id"])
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
    parser = argparse.ArgumentParser(description="プレーンテキストのメールを情報インテークの共通形式の項目にする")
    parser.add_argument("--dir", required=True, help="ハブのフォルダ（.goalie/intake.json のあるところ）")
    parser.add_argument("--src", required=True, action="append",
                        help="メールを置いたフォルダ。複数可。goalie の inbox の外に置く")
    parser.add_argument("--subfolder", default="", help="goalie の inbox の中の書き込み先（既定 mail）")
    parser.add_argument("--status", default="open", choices=["open", "done"],
                        help="open はフィードに出る。done は記録だけ（フィードと印付けには出さず、原文の保管には写る）")
    parser.add_argument("--since", default="", help="この日以降に送られたメールだけ（YYYY-MM-DD）")
    parser.add_argument("--until", default="", help="この日までに送られたメールだけ（YYYY-MM-DD）")
    parser.add_argument("--limit", type=int, default=0, help="新しいメールから N 件だけ（試すとき用）")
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
        print(f"mail: {error}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    else:
        for row in rows:
            print(f"{row['state']}\t{row['channel']}\t{row['posted_at'][:16].replace('T', ' ')}\t"
                  f"{row['author'] or '-'}\t{row['title']}\t{row['file']}")
    if args.dry_run:
        total["既存"] = sum(1 for row in rows if row["state"] == "既存")
    print(f"mail {'予定' if args.dry_run else '結果'}: " + "・".join(f"{k} {v}" for k, v in total.items()),
          file=sys.stderr if args.json else sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
