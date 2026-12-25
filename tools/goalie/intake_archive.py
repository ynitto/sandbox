"""情報インテークの Teams などの原文を、Vault の Wiki の sources/ にスレッドごとに写す（モデルは使わない）。

入力はハブの intake.json が指すルート配下の Markdown（intake.py write の形式）。
許可したチャンネル（"*" ならすべて）の項目だけを読み、1 スレッドを 1 ノートにまとめる。
Teams のチャットは 1 チャット 1 か月を 1 ノートにする（日ごとに細切れにしない）。ファイル名はチャット ID の
短いハッシュと年月で決め、表示名が変わっても、過去の投稿が遅れて届いても名前を変えない。
intake.archive_shared に一致した共有用は <wiki>/sources/、非共有用は <wiki>/private/sources/ に置く。


- 同一性: ノートの frontmatter の source と external_id（スレッドの ID）。置き場所は初回に親投稿の年月で決め、以後は動かさない。
- 投稿ごとに差し替える: 本文が変わった投稿は同じ節を書き直す。入力に無いだけの投稿は消さない（取得が途中で切れても削除扱いにしない）。
- status: removed の投稿は本文を除き「削除された投稿」とだけ残す。削除済みの ID はハブに記録し、古い写しが戻っても本文を戻さない。
- 題と要約は原文から作らない（チャンネル・日付・スレッドの短いハッシュと件数だけ）。添付は写さない。
- 許可していない項目は読み飛ばし、ログにも何も出さない。
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
from fnmatch import fnmatchcase
import json
import re
import sys
from pathlib import Path

import layout

sys.path.insert(0, str(Path(__file__).resolve().parent))
import intake  # noqa: E402

STATE = Path(".goalie/knowledge-archive.json")
MARKER = re.compile(r"^<!-- goalie-msg ([0-9a-f]{16}) (\S+) (\S+) -->$", re.M)
PREAMBLE = "<!-- goalie が情報インテークから機械的に写した原文。手で編集しない（次の実行で書き直す）。 -->\n"
DELETED = "（削除された投稿）"

# 許可リストとは別。許可済み原文のうち共有してよい source:channel の glob を指定。
# Teams DM は常に非共有。その他は明示的に許可しなければ非共有（既定は共有なし。全部写すときに、新しく加わった
# 機密のチャンネルまで共有してしまわないように）。
DEFAULT_SHARED: tuple[str, ...] = ()
OLD_DEFAULT_SHARED = ("teams:*",)   # 以前の既定。ウィザードが「共有なし」に置き換える
ALL = "*"   # --allow に渡すと、すべてのチャンネルを写す
CHAT_DAY = re.compile(r"^(chat-.+)-(\d{4}-\d{2})-\d{2}$")
ARCHIVE_CONFIG = Path(".goalie/config/goalie.json")


def shared_patterns(value) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)) or any(not isinstance(x, str) or
            not all(part.strip() for part in x.split(":", 1)) or ":" not in x for x in value):
        raise ValueError("intake.archive_shared は source:channel パターンの配列にしてください")
    return tuple(value)


def archive_shared(hub: Path, *, as_written: bool = False) -> tuple[str, ...]:
    """共有する原文のパターン。以前の既定 teams:* が残っていれば、明示の印（archive_shared_confirmed）が
    無い限り共有しない（ウィザードを再実行する前でも、全部写すようになった原文を共有側へ入れない）。"""
    path = hub / ARCHIVE_CONFIG
    try:
        config = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return DEFAULT_SHARED
    if not isinstance(config, dict) or not isinstance(config.get("intake", {}), dict):
        raise ValueError("goalie.json の intake はオブジェクトにしてください")
    block = config.get("intake", {})
    patterns = shared_patterns(block.get("archive_shared", DEFAULT_SHARED))
    if not as_written and patterns == OLD_DEFAULT_SHARED and block.get("archive_shared_confirmed") is not True:
        return DEFAULT_SHARED
    return patterns


def old_default_left(hub: Path) -> bool:
    """以前の既定 teams:* が、明示の印なしに残っているか（共有しないで知らせる）。"""
    return archive_shared(hub, as_written=True) == OLD_DEFAULT_SHARED and archive_shared(hub) == DEFAULT_SHARED


def private_item(item: dict) -> bool:
    """チャット・DM のしるしが一つでもあれば非共有（frontmatter の channel が誤っていても、フォルダや
    スレッドの鍵、書き出しの種類で非共有に倒す）。"""
    return (item["source"].casefold() == "teams-meeting"
            or intake.private_chat(item["source"], item["channel"]) or intake.private_chat(item["source"], item["folder"])
            or (item["source"].casefold() == "teams" and (item["thread"].startswith("chat-") or item["kind"] == "teams-chat")))


def is_shared(item: dict, patterns: tuple[str, ...]) -> bool:
    return not private_item(item) and any(
        fnmatchcase(item["source"], pattern.split(":", 1)[0]) and fnmatchcase(item["channel"], pattern.split(":", 1)[1])
        for pattern in patterns)



def note_thread(item: dict) -> str:
    """写す先のノートのまとまり。チャット（chat-<ID>-<日付>）は月にまとめ、ほかはスレッドのまま。"""
    match = CHAT_DAY.match(item["thread"]) if private_item(item) else None
    return f"{match.group(1)}-{match.group(2)}" if match else item["thread"]


def aliases_of(fields: dict) -> list[str]:
    """ノートの aliases（JSON の配列、または文字列）。"""
    value = fields.get("aliases", [])
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            value = [value] if value.strip() else []
    return [x for x in value if isinstance(x, str) and x] if isinstance(value, list) else []


def chat_month(thread: str) -> str:
    """月にまとめたチャットのまとまりなら、その年月（YYYY-MM）。"""
    match = re.fullmatch(r"chat-.+-(\d{4}-\d{2})", thread)
    return match.group(1) if match else ""


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def slug(text: str) -> str:
    value = re.sub(r"[^\w.-]+", "_", text).strip("._")[:60]
    return value or sha(text)[:12]


def moment(fields: dict) -> str:
    """投稿日時。アダプタが書く posted_at を優先し、無ければ created、updated_at の順。"""
    for key in ("posted_at", "created", "updated_at"):
        value = fields.get(key, "").strip()
        if value and intake._timestamp(value) != float("-inf"):
            return value
    return ""


def channel_of(root: Path, path: Path, fields: dict) -> str:
    """frontmatter の channel、無ければルートからのフォルダ（teams/general など）。"""
    value = fields.get("channel", "").strip()
    if value:
        return value
    parent = path.parent.relative_to(root)
    return parent.as_posix() if parent.parts else ""


def read_items(root: Path, sources: set, allow: set) -> list[dict]:
    """許可したチャンネルの投稿だけを返す。同じ ID が複数あれば updated_at が新しいもの。"""
    best = {}
    for path in intake._files(root):
        loaded = intake._read(path)
        if loaded is None:
            continue
        fields, body = intake.parse_frontmatter(loaded[0])
        source, external_id = fields.get("source", ""), fields.get("external_id", "")
        if not source or not external_id or source not in sources or fields.get("archived_by"):
            continue
        channel = channel_of(root, path, fields)
        if ALL not in allow and channel not in allow:
            continue
        folder = path.parent.relative_to(root).as_posix()
        item = {"source": source, "id": external_id, "thread": fields.get("thread_id", "").strip() or external_id,
                "folder": "" if folder == "." else folder, "kind": fields.get("type", "").strip(),
                "origin_hash": fields.get("origin_hash", "").strip(),
                "channel": channel, "at": moment(fields), "url": fields.get("url", "").strip(),
                "author": fields.get("author", "").strip(), "removed": fields.get("status", "") == "removed",
                "body": body.replace("\r\n", "\n").replace("\r", "\n").strip("\n")}
        key = (source, external_id)
        rank = intake._timestamp(fields.get("updated_at", ""))
        if key not in best or rank >= best[key][0]:
            best[key] = (rank, item)
    return [item for _, item in best.values()]


def parse_note(text: str) -> tuple[dict, dict]:
    """既存ノートの frontmatter と、投稿の鍵ごとの (日時, 出典 URL, 節) を返す。"""
    fields, body = intake.parse_frontmatter(text.replace("\r\n", "\n"))
    sections = {}
    parts = MARKER.split(body)
    for index in range(1, len(parts) - 3, 4):
        url = "" if parts[index + 2] == "-" else parts[index + 2]
        sections[parts[index]] = (parts[index + 1], url, parts[index + 3].strip("\n"))
    return fields, sections


def neutral(body: str) -> str:
    """本文に節の区切りと同じ行があれば、区切りと取り違えないよう先頭に \\ を足す。"""
    return re.sub(r"^(<!-- goalie-msg )", r"\\\1", body, flags=re.M)


def section(item: dict, removed: bool) -> str:
    when = item["at"][:16].replace("T", " ") or "日時不明"
    head = f"## {when}" + (f" · {item['author']}" if item["author"] and not removed else "")
    return head + "\n\n" + (DELETED if removed else neutral(item["body"]) or "（本文なし）")


def render(fields: dict, sections: dict) -> str:
    ordered = sorted(sections.items(), key=lambda pair: (intake._timestamp(pair[1][0]), pair[1][0], pair[0]))
    body = PREAMBLE + "".join(f"\n<!-- goalie-msg {key} {at} {url or '-'} -->\n{text}\n"
                              for key, (at, url, text) in ordered)
    meta = dict(fields, sha256=sha(body))
    lines = [f"{key}: {json.dumps(value, ensure_ascii=False)}" for key, value in meta.items()]
    return "---\n" + "\n".join(lines) + "\n---\n" + body


def existing_notes(base: Path) -> dict:
    """sources/<source>/ 配下の、goalie が写したノートを (source, external_id) で引く。"""
    found = {}
    if not base.is_dir():
        return found
    for path in intake._files(base):
        loaded = intake._read(path)
        if loaded is None:
            continue
        fields, _ = intake.parse_frontmatter(loaded[0])
        if fields.get("archived_by") == "goalie" and fields.get("source") and fields.get("external_id"):
            found[(fields["source"], fields["external_id"])] = path
    return found


def load_state(hub: Path) -> dict:
    path = layout.at(hub, STATE)
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {"deleted": {}}
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path} を読めません ({type(exc).__name__})") from exc
    if (not isinstance(data, dict) or not isinstance(data.get("deleted"), dict)
            or not isinstance(data.get("archived", {}), dict)):
        raise ValueError(f"{path} の形式が不正です")
    return data


def check_places(root: Path, wiki: Path) -> Path:
    if not wiki.is_absolute():
        raise ValueError("--wiki には Wiki フォルダの絶対パスを指定してください")
    sources = wiki / "sources"
    real_root, real_sources = root.resolve(), sources.resolve()
    if sources.is_symlink() or real_sources != wiki.resolve() / "sources":
        raise ValueError("Wiki の sources にリンクは使えません")
    if real_sources.is_relative_to(real_root) or real_root.is_relative_to(real_sources):
        raise ValueError("Wiki の sources と情報インテークのルートは、片方がもう片方の中に入らないようにしてください")
    if any(part.lower().startswith("onedrive") for part in real_sources.parts):
        raise ValueError("同期フォルダ（OneDrive）の中には写しません。Vault は同期対象外の場所に置いてください")
    return sources


def run(hub: Path, wiki: Path, allow: set, sources_filter: set, dry_run=False, notices: list | None = None) -> dict:
    if (hub / ".goalie/wiki-migration.json").exists():
        raise ValueError("Wiki の移行中です。ウィザードで復元してください")
    counts = {"新規": 0, "更新": 0, "変更なし": 0, "削除": 0}
    if not allow:
        return counts
    root = intake.read_root(hub)
    if root is None or not root.is_dir():
        raise ValueError("情報インテークのルートがありません（hub/.goalie/intake.json）")
    sources = check_places(root, wiki)
    private = wiki / "private"
    if private.is_symlink() or private.resolve() != wiki.resolve() / "private":
        raise ValueError("非共有 Wiki にリンクは使えません")
    private_sources = check_places(root, private)
    patterns = archive_shared(hub)
    if notices is not None and old_default_left(hub):
        notices.append("以前の既定 teams:* は共有しません（共有するならウィザードの確認画面で Git共有する原文を指定）")
    if not dry_run:
        intake.ensure_gitignore(root, intake.INBOX_IGNORE)
        intake.ensure_gitignore(wiki, intake.WIKI_IGNORE)
        intake.ensure_gitignore(wiki / "private", intake.INBOX_IGNORE)
    state = load_state(hub)
    deleted = state["deleted"]
    threads = {}
    archived = state.setdefault("archived", {})
    archived_before = json.dumps(archived, sort_keys=True)
    known_channels = set(state.get("channels", []))
    fresh_channels = []
    for item in read_items(root, sources_filter, allow):
        threads.setdefault((item["source"], note_thread(item)), []).append(item)
        name = f"{item['source']}:{item['channel']}"
        if name not in known_channels:
            known_channels.add(name)
            fresh_channels.append((name, is_shared(item, patterns)))
    if notices is not None and fresh_channels:
        notices.append("新しく写し始めたチャンネル: " + "、".join(
            f"{name}（{'共有' if shared else '非共有'}）" for name, shared in fresh_channels))
    if fresh_channels:
        state["channels"] = sorted(known_channels)
    for (source, thread), items in sorted(threads.items()):
        # 同じスレッドに混在した項目は最も厳しい扱いにする。
        shared = all(is_shared(item, patterns) for item in items)
        destination = sources if shared else private_sources
        other = private_sources if shared else sources
        notes = existing_notes(destination / slug(source))
        path = notes.get((source, thread))
        previous = existing_notes(other / slug(source)).get((source, thread))
        if previous is not None:
            # 共有側へ既存の非共有内容を混ぜたり、Git 上に旧版を残したりしない。このスレッドだけ保留し、ほかは続ける。
            counts["保留"] = counts.get("保留", 0) + 1
            if notices is not None:
                notices.append(f"振り分け先が変わったため保留（既存ノートを確認・移動してください）: {previous}")
            continue
        old_fields, old_sections = {}, {}
        if path is not None:
            loaded = intake._read(path)
            if loaded is None:
                raise ValueError(f"写しのノートを読めません: {path}")
            old_fields, old_sections = parse_note(loaded[0])
        sections = dict(old_sections)
        month = chat_month(thread)
        merged = []
        if month:
            # 以前の日ごとのチャットのノートは、月のノートに節を移してから片付ける（同じ投稿を二重に残さない）。
            for (_, external_id), old_path in sorted(notes.items()):
                found = CHAT_DAY.match(external_id)
                if old_path == path or not found or f"{found.group(1)}-{found.group(2)}" != thread:
                    continue
                loaded = intake._read(old_path)
                if loaded is None:
                    raise ValueError(f"写しのノートを読めません: {old_path}")
                day_fields, day_sections = parse_note(loaded[0])
                if not day_sections:
                    continue   # 節を読み取れないノートは片付けない（中身を失わない）
                for key, value in day_sections.items():
                    sections.setdefault(key, value)
                if not old_fields:
                    old_fields = {k: v for k, v in day_fields.items() if k in ("channel", "created", "aliases")}
                merged.append(old_path)
        written = {}
        for item in items:
            key = sha(source + "\0" + item["id"])[:16]
            gone = item["removed"] or key in deleted
            if gone and key not in deleted:
                deleted[key] = dt.date.today().isoformat()
                counts["削除"] += 1
            at = re.sub(r"\s+", "T", item["at"]) or sections.get(key, ("-",))[0]
            url = "" if gone or re.search(r"\s", item["url"]) else item["url"]
            sections[key] = (at, url, section(item, gone))
            if item["origin_hash"] and not gone:
                written[key] = item["origin_hash"]
        parent = next((i for i in items if i["id"] == thread), None) or min(
            items, key=lambda i: (intake._timestamp(i["at"]), i["id"]))
        times = sorted(at for at, _, _ in sections.values() if intake._timestamp(at) != float("-inf"))
        first = (times[0] if times else parent["at"])[:10] or dt.date.today().isoformat()
        ordered = sorted(sections.values(), key=lambda value: (intake._timestamp(value[0]), value[0]))
        alive = sum(1 for _, _, text in ordered if not text.endswith(DELETED))
        urls = list(dict.fromkeys(url for _, url, _ in ordered if url))
        channel = old_fields.get("channel") or parent["channel"]
        name = channel.rsplit('/', 1)[-1]
        fields = {
            "title": f"{source} {name} {month}" if month else f"{source} {name} {first} {sha(thread)[:8]}",
            "summary": (f"{source} の {channel} のチャット {month}（投稿 {alive} 件）" if month
                        else f"{source} の {channel} のスレッド（投稿 {alive} 件）"),
            "source": source, "external_id": thread, "channel": channel,
            "created": old_fields.get("created") or first,
            "updated": (times[-1] if times else first)[:10],
            "sources": urls,
            "archived_by": "goalie",
        }
        if month:
            # 表示名が変わっても Obsidian で引けるよう、見た名前を aliases に足していく（ファイル名は変えない）。
            names = aliases_of(old_fields)
            for item in items:
                label = item["channel"].rsplit("/", 1)[-1]
                if label and label not in names:
                    names.append(label)
            fields["aliases"] = names
        text = render(fields, sections)
        if path is None:
            if month:   # チャットは変わらないチャット ID のハッシュと年月で決める（改名・遅着で名前を変えない）
                path = destination / slug(source) / "chat" / month / f"{sha(thread[:-8])[:12]}-{month}.md"
            else:
                path = destination / slug(source) / slug(channel) / first[:7] / (slug(thread) + "-" + sha(thread)[:8] + ".md")
            if path.exists() or path.is_symlink():
                raise ValueError(f"同名の別のノートがあります。上書きしません: {path}")
        if not dry_run and not shared:
            intake._subfolder(destination, path.parent.relative_to(destination).as_posix())
            intake.verify_private_git_path(path)
        note = path.relative_to(wiki).as_posix()
        for key, origin in written.items():
            # 生データの退避（raw_cleanup）が「この投稿のこの版を、このノートにこの中身で写した」と確かめる記録。
            archived[key] = {"origin": origin, "note": note, "section": sha(sections[key][2])}
        current = intake._read(path) if path.is_file() else None
        if current is not None and current[0] == text and not merged:
            counts["変更なし"] += 1
            continue
        counts["更新" if current is not None else "新規"] += 1
        if not dry_run:
            relative = path.parent.relative_to(destination)
            intake._subfolder(destination, relative.as_posix())
            intake._atomic_write(path, text.encode("utf-8"))
            for old_path in merged:
                old_path.unlink()
    if not dry_run and (counts["削除"] or fresh_channels or json.dumps(archived, sort_keys=True) != archived_before):
        intake._atomic_write(layout.at(hub, STATE), (json.dumps(state, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    return counts


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="情報インテークの原文を Wiki の sources/ にスレッドごとに写す")
    parser.add_argument("--dir", required=True, help="ハブのフォルダ")
    parser.add_argument("--wiki", required=True, help="Vault 内の Wiki フォルダの絶対パス（例 <Vault>/llm-wiki）")
    parser.add_argument("--allow", action="append", default=[],
                        help="写してよいチャンネル（frontmatter の channel、無ければルートからのフォルダ）。"
                             "複数指定可。* ならすべて")
    parser.add_argument("--source", action="append", default=[], help="対象の source（既定 teams）。複数指定可")
    parser.add_argument("--dry-run", action="store_true", help="書かずに件数だけ表示する")
    args = parser.parse_args(argv)
    if not args.allow:
        print("archive: 写すチャンネルが未指定のため何もしません（--allow）")
        return 0
    try:
        fresh = []
        counts = run(Path(args.dir), Path(args.wiki), set(args.allow), set(args.source or ["teams"]), args.dry_run, fresh)
    except (OSError, ValueError) as error:
        print(f"archive: {error}", file=sys.stderr)
        return 1
    print("archive: " + "・".join(f"{key} {value}" for key, value in counts.items()))
    for line in fresh:
        # 新しく加わったチャンネル（共有は確認画面の設定どおり）、保留したスレッド、以前の既定の扱いを知らせる。
        print("archive: " + line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
