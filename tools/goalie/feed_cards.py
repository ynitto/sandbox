"""出来事を、人が決めるための「判断カード」にする。

カードは、問い・背景・おすすめと理由・出典がそろったものだけ。振り分け（feed_triage）が前後の文脈と一緒に AI に
作らせ、ここで検証する。フィードの同期（feed_events）が「今日」に出す分を控え（CARDS）に書き、「今日」（today_view）は
それを描いて、押されたボタンを 1 回答 1 ファイルで CHOICES に置く。次の同期が取り込む。
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
import re

import layout
import obsidian_frontend as ob
import posts

CARDS = Path(".goalie/feed-cards.json")
CHOICES = ".goalie/card-choices"
LIST_NOTE = Path("feed") / "判断不要.md"
ACTIONS = {"go": "おすすめで進める", "self": "自分でやる", "skip": "判断不要"}
CONTROL = re.compile(
    r"""today_card_([0-9a-f]{24}):[ \t]*["']?([0-9a-f]{64}):(go|self|skip)["']?[ \t]*\Z""")
LIMITS = dict(ask=80, background=240, recommend=160, why=160, unknown=120)
REQUIRED = ("ask", "background", "recommend", "why")
MAX_DRAFT = 1200
MAX_CONTEXT = 2000      # 1 出来事に添える文脈（字）
MAX_SNIPPET = 240
CHANNEL_DAYS, AUTHOR_DAYS = 14, 30
WAIT_HOURS = 2          # 期限が近い出来事を「整理できなかった」として出すまでの時間
LIST_DAYS, LIST_MAX = 14, 100


# ---------------------------------------------------------------- 文脈（モデルなし）

def library(hub: Path) -> dict:
    """進行中の仕事と Wiki のページ。共有できると確かめられたものだけ。読めなければ無しで進める。"""
    works, pages = [], []
    try:
        import goalie
        if goalie.is_workspace(hub):
            for entry in goalie.indexed_works(goalie.load_index(hub)):
                state = goalie.load_work_state(goalie.indexed_work_folder(hub, entry))
                if state and entry.get("status") not in ("done", "stopped", "cancelled", "archived") \
                        and not goalie.is_private_work(state):
                    works.append({"id": entry["id"], "title": str(entry.get("summary", ""))})
    except (ImportError, OSError, ValueError, KeyError, TypeError):
        works = []
    try:
        import knowledge_curate as kc
        import knowledge_digest as kd
        places = kd.wiki_paths(hub)
        if places:
            found: list = []
            table = kc.scan_pages(places[1], found)
            kc.effective_visibility(places[1], table, found)
            pages = [page for page in table.values() if page["visibility"] == "public"]
    except (ImportError, OSError, ValueError, KeyError, TypeError):
        pages = []
    return {"works": works, "pages": pages}


def context(event: dict, members: list[dict], pool: list[dict], shelf: dict) -> tuple[list[dict], dict]:
    """(AI に添える資料, 文脈に使った投稿の版)。同じ会話の前 → 同じ相手 → 同じチャンネル → 仕事 → Wiki の順。

    共有の出来事には共有の投稿だけを添える。過去分はここで材料としてだけ使い、出来事にはしない。"""
    import feed_events as fe
    own = {item["identity"] for item in members}
    public = posts.visibility(event, *members) == "public"
    newest = max(fe.item_time(item) for item in members)
    threads = {fe.event_key(item) for item in members if item.get("thread_id")}
    channels = {(item["source"], fe.channel_of(item)) for item in members if fe.channel_of(item)}
    authors = {item["author"] for item in members if item.get("author")}
    groups: dict[str, list] = {"同じ会話の前": [], "同じ相手": [], "同じチャンネル": []}
    for item in pool:
        at = fe.item_time(item)
        if (item["identity"] in own or item.get("deleted") or at > newest
                or (public and item["visibility"] != "public")):
            continue
        if item.get("thread_id") and fe.event_key(item) in threads:
            groups["同じ会話の前"].append((at, item))
        elif item.get("author") in authors and newest - at <= AUTHOR_DAYS * 86400:
            groups["同じ相手"].append((at, item))
        elif (item["source"], fe.channel_of(item)) in channels and newest - at <= CHANNEL_DAYS * 86400:
            groups["同じチャンネル"].append((at, item))
    rows, hashes, used = [], {}, 0

    def add(kind, text, ref):
        nonlocal used
        text = text[:MAX_SNIPPET]
        if not text or used + len(text) > MAX_CONTEXT:
            return False
        used += len(text)
        rows.append({"id": f"s{len(rows) + 1}", "kind": kind, "text": text, "ref": ref})
        return True

    for (kind, found), limit in zip(groups.items(), (5, 3, 3)):
        for _, item in sorted(found, key=lambda pair: (-pair[0], pair[1]["identity"]))[:limit]:
            post = fe.post_of(item)
            if add(kind, f"{post['when']} {post['author']}：{post['text']}", {"identity": item["identity"]}):
                hashes[item["identity"]] = item["content_hash"]
    body = posts_text(members)
    for work in [work for work in shelf["works"] if work["title"]][:8]:
        add("進行中の仕事", f"{work['id']} {fe.excerpt(work['title'], 80)}", {"work": work["id"]})
    hits = [page for page in shelf["pages"]
            if any(len(name) >= 3 and name.casefold() in body for name in (page["title"], *page["aliases"]))]
    for page in hits[:3]:
        add("Wiki", f"{page['title']}: {fe.excerpt(page['body'], MAX_SNIPPET - 40)}",
            {"page": page["path"].as_posix(), "title": page["title"]})
    return rows, hashes


def posts_text(members: list[dict]) -> str:
    return "\n".join(item.get("title", "") + "\n" + item.get("body", "") for item in members).casefold()


# ---------------------------------------------------------------- AI の回答

PROMPT = (
    "- card: 本人が決めないと進まないことがあるときだけ作る。無ければ null。"
    "お知らせ・完了報告・ほかの人どうしで済む話・情報として知れば足りるものには作らない",
    "  - ask: 本人に「はい」か別の答えで答えてもらう問いを 1 文で（誰に何をするか。例: 田中さんに、移行を B 案で進めてよいと返しますか？）。"
    f"{LIMITS['ask']} 字以内",
    f"  - background: この会話を忘れている本人が読んで分かるように、経緯と登場人物を {LIMITS['background']} 字以内で",
    f"  - recommend: おすすめの答え（{LIMITS['recommend']} 字以内）。why: その理由（{LIMITS['why']} 字以内）",
    f"  - unknown: 資料から分からなかった点（{LIMITS['unknown']} 字以内。無ければ空文字）。推測で埋めず、ここに書く",
    f"  - draft: 返信が要るときだけ、そのまま送れる返信の下書き（{MAX_DRAFT} 字以内。不要なら空文字）",
    "  - sources: 背景と理由の根拠にした資料の id の配列。会話そのものは s0、参考資料は s1 以降。1 つ以上",
)
EXAMPLE = {"ask": "…", "background": "…", "recommend": "…", "why": "…", "unknown": "", "draft": "", "sources": ["s0"]}


def parse(raw, refs: dict[str, dict]) -> dict | None:
    """検証したカード。必要な欄か出典が欠けていれば None（その出来事の要約やほかの出来事は生かす）。"""
    import feed_events as fe
    if not isinstance(raw, dict):
        return None
    card = {}
    for key, limit in LIMITS.items():
        value = raw.get(key, "")
        card[key] = fe.excerpt(value, limit) if isinstance(value, str) else ""
    draft = raw.get("draft", "")
    card["draft"] = ob.safe(draft).strip()[:MAX_DRAFT] if isinstance(draft, str) else ""
    sources = raw.get("sources")
    if (not all(card[key] for key in REQUIRED) or not isinstance(sources, list) or not sources
            or any(not isinstance(key, str) or key not in refs for key in sources)):
        return None
    card["sources"] = [refs[key] for key in dict.fromkeys(sources)]
    return card


def valid(card) -> bool:
    """台帳から読んだカードの形。"""
    return card is None or (
        isinstance(card, dict) and all(isinstance(card.get(key), str) for key in (*LIMITS, "draft"))
        and all(card[key] for key in REQUIRED) and isinstance(card.get("sources"), list)
        and all(isinstance(ref, dict) and all(isinstance(v, str) for v in ref.values()) for ref in card["sources"]))


# ---------------------------------------------------------------- 「今日」に出す控え

def version(event_id: str, pinned: str, card: dict | None, visibility: str) -> str:
    import feed_events as fe
    return fe.sha(json.dumps([event_id, pinned, card, visibility], ensure_ascii=False, sort_keys=True))


def links(base: Path, card: dict, scanned: dict) -> list[str]:
    import feed_events as fe
    out = []
    for ref in card["sources"]:
        if "identity" in ref and ref["identity"] in scanned:
            item = scanned[ref["identity"]]
            target = fe.source_link(base, item)
            post = fe.post_of(item)
            label = re.sub(r"[\[\]|]", " ", f"{post['when']} {post['author']}".strip()) or "元の会話"
            out.append(f"{target[:-2]}|{label}]]" if target.startswith("[[") else target)
        elif "page" in ref:
            target = fe.source_link(base, {"path": ref["page"]})
            label = re.sub(r"[\[\]|]", " ", ref.get("title", "")) or "Wiki"
            out.append(f"{target[:-2]}|{label}]]" if target.startswith("[[") else target)
        elif "work" in ref:
            out.append(f"仕事 {ref['work']}")
    return list(dict.fromkeys(out))


def load(hub: Path) -> dict:
    """「今日」に出す控え。無い・読めないときは空（カード無しで描く）。"""
    try:
        data = ob.read(layout.at(Path(hub), CARDS))
    except (OSError, ValueError, layout.Migrating):
        return {}
    return data if isinstance(data, dict) and isinstance(data.get("cards"), list) else {}


def choose(hub: Path, event_id: str, shown: str, choice: str) -> None:
    """押された答えを置く。同じカードの二度押しは最初の答えを使う。"""
    folder = layout.place(Path(hub), "card-choices")
    folder.mkdir(parents=True, exist_ok=True)
    try:
        ob.save(folder / f"{event_id}-{shown[:16]}.json",
                dict(event=event_id, version=shown, choice=choice), create=True)
    except FileExistsError:
        pass


def choices(hub: Path) -> list[tuple[Path, dict]]:
    folder = layout.place(Path(hub), "card-choices")
    out = []
    for path in sorted(folder.glob("fe-*.json")) if folder.is_dir() else []:
        try:
            row = ob.read(path)
        except (OSError, ValueError):
            row = {}
        out.append((path, row if isinstance(row, dict) else {}))
    return out


def pending(hub: Path) -> set[tuple[str, str]]:
    return {(row.get("event"), row.get("version")) for _, row in choices(hub)}


def proposal_of(card: dict) -> dict:
    """「おすすめで進める」を既存の提案の形にする。中身はカードに表示した文だけ。"""
    steps = [card["recommend"]]
    if card["draft"]:
        steps.append("次の下書きで返信する（送信は承認のあと）: " + " ".join(card["draft"].split()))
    return {"title": card["ask"], "why": f"{card['background']} 理由: {card['why']}", "steps": steps,
            "done_when": "返信の送信を承認できる状態になる" if card["draft"] else "おすすめの内容が済んでいる",
            "size": "small", "risk": "external" if card["draft"] else "local-write", "route": "one-shot"}


def list_text(rows: list[dict]) -> str:
    if not rows:
        return "ありません。"
    lines = ["取り上げたいものにチェックを付けると、次の同期でノートを作ります。", ""]
    for row in rows[:LIST_MAX]:
        reason = f"（{row['reason']}）" if row["reason"] else ""
        lines.append(f"- [ ] **{row['title']}** {row['summary']}{reason} {row['link']} ^{row['event']}")
    if len(rows) > LIST_MAX:
        lines += ["", f"ほか {len(rows) - LIST_MAX} 件"]
    return "\n".join(lines)


def rescued(body: str) -> set[str]:
    """一覧で本人がチェックした出来事。"""
    return set(re.findall(r"(?m)^- \[[xX]\] .*\^(fe-[0-9a-f]{24})[ \t]*$", body))
