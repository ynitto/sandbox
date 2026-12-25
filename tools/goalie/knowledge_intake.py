"""Wiki のスレッドノート（外部アダプタが knowledge-notes で書く）と稼働の記録を読み、変わった投稿だけを
情報インテークの項目にする（取り込み整理の段階 1 の橋渡し）。

設計: docs/plans/2026-12-25-goalie-knowledge-intake-design.md

- goalie はソースの形式を知らない。読むのはノートの契約（schema kn/1）と稼働の記録だけ。
- 出来事の正本は投稿の ID と版。処理した版は台帳（knowledge-intake.json）に長く残し、活動の台帳の片付けとは寿命を分ける。
  同じ版の投稿は二度項目にしない。別のスレッドへ移っただけの投稿は、所属だけを直す（新着にしない）。
- 初めて動くときは今あるノートを基準として記録するだけで、項目は書かない（過去分で新着があふれないように）。
  その時刻を移行の時点（watermark）として残し、あとから過去分をまとめて入れても、投稿日時が移行の時点より
  GRACE より前の投稿は新着にしない（遅れて届いた投稿は GRACE の間だけ新着にする）。
- compare は、旧アダプタの項目とノートから作った項目を投稿の ID ごとに並べ、版（本文）・スレッド・削除が揃うかを数える。
  本文は表示しない。揃ったら旧アダプタを止めてよい（設計の移行の順番 3 → 4）。
- 稼働の記録で、間隔を過ぎて届いていない・失敗が続いている・版が合わないアダプタは、1 件ずつ知らせる項目にする。
  直ったら知らせを消す（operation: delete）。
- 対応していない schema のノートは読まずに保留し、知らせる。
- Wiki に .knowledge-notes が無ければ何もしない（外部アダプタをまだ使っていない）。モデルは使わない。

段階 2 では、フィードがノートを直接読み、この橋渡しと goalie の inbox への写しをやめる。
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
import knowledge_notes as kn  # noqa: E402
import layout  # noqa: E402

STATE = Path(".goalie/knowledge-intake.json")
CONFIG = Path(".goalie/config/goalie.json")
SUBFOLDER = "notes"
ADAPTER = "knowledge_intake/1"
HEALTH_SOURCE = "knowledge-notes"
GRACE = dt.timedelta(days=2)
COMPARED = ("body_hash", "thread_id", "channel", "author", "posted_at", "title", "thread_rule")
CHAT_MONTH = re.compile(r"^(chat-.+)-(\d{4}-\d{2})$")
ALERT_STATES = {"overdue": "間隔を過ぎても届いていません", "failing": "取得か書き込みに失敗しています",
                "unsupported": "書き込み部品の版が goalie と合いません"}


def wiki_of(hub: Path, given: str | None) -> Path | None:
    if given:
        return Path(given)
    try:
        data = json.loads((hub / CONFIG).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise ValueError(f"{hub / CONFIG} を読めません ({type(error).__name__})") from error
    wiki = (data.get("intake") or {}).get("wiki") if isinstance(data, dict) else None
    return Path(wiki) if isinstance(wiki, str) and wiki.strip() else None


def load_state(hub: Path) -> dict:
    path = layout.at(hub, STATE)
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {"processed": {}, "baseline": False, "alerts": [], "watermark": ""}
    except (OSError, ValueError) as error:
        raise ValueError(f"{path} を読めません ({type(error).__name__})") from error
    if not isinstance(data, dict) or not isinstance(data.get("processed"), dict):
        raise ValueError(f"{path} の形式が不正です")
    data.setdefault("alerts", [])
    data.setdefault("watermark", "")
    return data


def moment(value: str) -> dt.datetime | None:
    try:
        parsed = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.astimezone()


def before_watermark(at: str, watermark: str) -> bool:
    """移行の時点より GRACE 以上前に書かれた投稿（過去分）か。時刻が分からなければ過去分にしない。"""
    when, mark = moment(at), moment(watermark)
    return bool(when and mark and when < mark - GRACE)


def title_of(channel: str, when: str, author: str, source: str) -> str:
    """旧アダプタと同じ題（チャンネルからソース名を外したもの · 時刻 · 書いた人）。"""
    place = channel[len(source) + 1:] if channel.startswith(source + "/") else channel
    return " · ".join(part for part in (place, when, author) if part) or source


def item_thread(thread: str, at: str) -> str:
    """ノートは 1 チャット 1 か月。フィードの出来事は今どおり 1 チャット 1 日にする。"""
    match = CHAT_MONTH.match(thread)
    if match and at[:7] == match.group(2) and len(at) >= 10:
        return f"{match.group(1)}-{at[:10]}"
    return thread


def subfolder(source: str) -> str:
    return f"{SUBFOLDER}/{kn.slug(source)}"


def health_items(rows: list[dict]) -> dict[str, tuple[str, str]]:
    """知らせる項目: external_id -> (題, 本文)。"""
    found = {}
    for row in rows:
        if row["state"] not in ALERT_STATES:
            continue
        ident = "health-" + hashlib.sha256(row["adapter"].encode("utf-8")).hexdigest()[:12]
        lines = [f"{row['adapter']} の取り込みが止まっています。{ALERT_STATES[row['state']]}。",
                 f"最後の成功: {row['last_success_at'] or 'まだ無し'}",
                 f"最後の試行: {row['last_attempt_at'] or 'まだ無し'}"]
        if row["interval_min"]:
            lines.append(f"宣言した間隔: {row['interval_min']} 分")
        if row["last_error"]:
            lines.append(f"失敗の理由: {row['last_error']}")
        if row["state"] == "unsupported":
            lines.append(f"書き込み部品の版: {row['writer'] or '不明'}、schema: {row['schema'] or '不明'}"
                         f"（goalie の対応: {', '.join(kn.SUPPORTED_SCHEMAS)}）")
        found[ident] = (f"取り込みが止まっています: {row['adapter']}", "\n".join(lines) + "\n")
    return found


def run(hub: Path, wiki: Path | None, dry_run: bool = False, notices: list | None = None,
        now: dt.datetime | None = None) -> dict:
    hub = Path(hub)
    counts = {"新規": 0, "更新": 0, "削除": 0, "基準": 0, "保留": 0, "知らせ": 0}
    if wiki is None or not (Path(wiki) / kn.STATE_DIR).is_dir():
        return counts
    wiki = kn.check_wiki(Path(wiki))
    root = intake.read_root(hub)
    if root is None:
        raise ValueError(f"{layout.at(hub, intake.CONFIG)} がありません。初期設定で情報インテークのルートを決めてください")
    state = load_state(hub)
    processed = state["processed"]
    baseline = not state.get("baseline")
    stamp = (now or dt.datetime.now().astimezone()).isoformat(timespec="seconds")
    watermark = state.get("watermark") or stamp
    counts["過去分"] = 0
    for path, fields, sections in kn.iter_notes(wiki):
        problems = kn.note_problems(fields, sections)
        if problems:
            counts["保留"] += 1
            if notices is not None:
                notices.append(f"契約に合わないノートは読みません: {path}（{'; '.join(problems)}）")
            continue
        source, thread, channel = fields["source"], fields["thread_id"], fields.get("channel", "")
        relative = path.relative_to(wiki).as_posix()
        for key, section in sections.items():
            deleted = section["body"] == kn.DELETED
            mark = f"{section['version'] or 'deleted'}|{thread}"
            if processed.get(key) == mark:
                continue
            first_time = key not in processed
            moved_only = not first_time and processed[key].split("|", 1)[0] == mark.split("|", 1)[0]
            if not dry_run:
                processed[key] = mark
            if baseline:
                counts["基準"] += 1
                continue
            if first_time and before_watermark(section["at"], watermark):
                counts["過去分"] += 1
                continue
            author = kn.author_of(section["heading"])
            when = section["at"][:16].replace("T", " ")
            if deleted:
                if not dry_run:
                    intake.delete_item(root, subfolder(source), source=source, external_id=section["message_id"],
                                       observed_at=stamp)
                counts["削除"] += 1
                continue
            title = kn.title_of(section["heading"]) or title_of(channel, when, author, source)
            item_fields = {"thread_id": item_thread(thread, section["at"]), "channel": channel, "author": author,
                           "posted_at": section["at"], "url": section["url"], "observed_at": stamp,
                           "adapter": ADAPTER, "origin": relative, "origin_hash": section["version"]}
            if fields.get("thread_rule"):
                item_fields["thread_rule"] = fields["thread_rule"]
            if not dry_run:
                intake.write_item(root, subfolder(source), source=source, external_id=section["message_id"],
                                  title=title, body=section["body"] + "\n", fields=item_fields)
            counts["更新" if (moved_only or not first_time) else "新規"] += 1
    # 稼働の記録から、止まっているアダプタを知らせる。直ったら消す。
    alerts = health_items(kn.status(wiki, now))
    for ident, (title, body) in alerts.items():
        if not dry_run:
            intake.write_item(root, subfolder(HEALTH_SOURCE), source=HEALTH_SOURCE, external_id=ident,
                              title=title, body=body, fields={"adapter": ADAPTER})
        counts["知らせ"] += 1
    for ident in state.get("alerts", []):
        if ident not in alerts and not dry_run:
            intake.delete_item(root, subfolder(HEALTH_SOURCE), source=HEALTH_SOURCE, external_id=ident, observed_at=stamp)
    if not dry_run:
        state.update(processed=processed, baseline=True, alerts=sorted(alerts), watermark=watermark)
        intake._atomic_write(layout.at(hub, STATE), (json.dumps(state, ensure_ascii=False, indent=1) + "\n").encode("utf-8"))
    return counts


def compare(hub: Path, limit: int = 10) -> dict:
    """旧アダプタの項目（inbox の notes/ 以外）とノートから作った項目（notes/）を投稿の ID ごとに比べる。

    比べるのは、両方の側にあるソースで、どちらかの投稿日時が移行の時点以降の投稿だけ（過去分は旧だけにある）。
    返す値: 数（一致・旧だけ・新だけ・違い）と、違いの例（ID と項目名だけ。本文は返さない）。
    """
    hub = Path(hub)
    root = intake.read_root(hub)
    state = load_state(hub)
    result = {"watermark": state.get("watermark", ""), "一致": 0, "旧だけ": 0, "新だけ": 0, "違い": 0, "例": []}
    if root is None or not root.is_dir() or not result["watermark"]:
        return result
    sides: dict[str, dict[str, dict]] = {"old": {}, "new": {}}
    for path in intake._files(root):
        loaded = intake._read(path)
        if loaded is None:
            continue
        meta, _ = intake.parse_frontmatter(loaded[0])
        source, ident = meta.get("source", ""), meta.get("external_id", "")
        if not source or not ident or source == HEALTH_SOURCE or intake.is_export(meta):
            continue
        side = "new" if path.relative_to(root).parts[:1] == (SUBFOLDER,) else "old"
        key = f"{source}:{ident}"
        current = sides[side].get(key)
        if current is None or meta.get("updated_at", "") >= current.get("updated_at", ""):
            sides[side][key] = meta
    # 両方の側にあるソースだけ比べる（旧アダプタで取り込んでいないソースは、新しい流れだけにあって当然）。
    sources = {key.split(":", 1)[0] for key in sides["new"]} & {key.split(":", 1)[0] for key in sides["old"]}
    mark = state["watermark"]
    for key in sorted(set(sides["old"]) | set(sides["new"])):
        if key.split(":", 1)[0] not in sources:
            continue
        old, new = sides["old"].get(key), sides["new"].get(key)
        if all(meta is None or before_watermark(meta.get("posted_at", ""), mark) for meta in (old, new)):
            continue
        if old is None or new is None:
            label, fields = ("新だけ", []) if old is None else ("旧だけ", [])
        else:
            removed = [m.get("operation", "").strip() == "delete" for m in (old, new)]
            fields = [name for name in COMPARED if not removed[0] and (old.get(name) or "") != (new.get(name) or "")]
            if removed[0] != removed[1]:
                fields.append("operation")
            label = "違い" if fields else "一致"
        result[label] += 1
        if label != "一致" and len(result["例"]) < limit:
            result["例"].append({"id": key, "kind": label, "fields": fields})
    return result


def compare_lines(result: dict) -> list[str]:
    head = (f"一致 {result['一致']}・旧だけ {result['旧だけ']}・新だけ {result['新だけ']}・違い {result['違い']}"
            f"（移行の時点 {result['watermark'] or 'まだ無し'}）")
    lines = [head]
    for row in result["例"]:
        detail = f"（{', '.join(row['fields'])}）" if row["fields"] else ""
        lines.append(f"  {row['kind']}: {row['id']}{detail}")
    return lines


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Wiki のスレッドノートと稼働の記録を読み、変わった投稿を情報インテークの項目にする")
    parser.add_argument("--dir", required=True, help="ハブのフォルダ")
    parser.add_argument("--wiki", help="Vault 内の Wiki フォルダの絶対パス（省略時は goalie.json の intake.wiki）")
    sub = parser.add_subparsers(dest="command", required=True)
    r = sub.add_parser("run", help="変わった投稿を項目にし、止まっているアダプタを知らせる")
    r.add_argument("--dry-run", action="store_true")
    sub.add_parser("status", help="外部アダプタの稼働の状態を表示する")
    sub.add_parser("compare", help="旧アダプタの項目とノートから作った項目を比べる（本文は表示しない）")
    args = parser.parse_args(argv)
    hub = Path(args.dir)
    try:
        wiki = wiki_of(hub, args.wiki)
        if args.command == "status":
            if wiki is None:
                print("knowledge: Wiki が未設定です")
                return 0
            for row in kn.status(wiki):
                print(f"{row['adapter']}: {row['state']}（最後の成功 {row['last_success_at'] or 'まだ無し'}）")
            return 0
        if args.command == "compare":
            for line in compare_lines(compare(hub)):
                print("knowledge: " + line)
            return 0
        notices = []
        counts = run(hub, wiki, args.dry_run, notices)
    except (OSError, ValueError, kn.ContractError) as error:
        print(f"knowledge: {error}", file=sys.stderr)
        return 1
    print("knowledge: " + "・".join(f"{k} {v}" for k, v in counts.items() if v) if any(counts.values()) else "knowledge: 変更なし")
    for line in notices:
        print("knowledge: " + line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
