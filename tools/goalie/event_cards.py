"""出来事を、人が決めるための「判断カード」にする。

カードは、問い・背景・おすすめと理由・出典がそろったものだけ。振り分け（event_triage）が前後の文脈と一緒に AI に
作らせ、ここで検証する。投稿の取り込み（event_list）が「今日」に出す分を控え（CARDS）に書き、「今日」（today_view）は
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

CARDS = Path(".goalie/event-cards.json")
CHOICES = ".goalie/card-choices"
SECTION = "判断の材料"          # 出来事ノートの節
LIST_NOTE = Path("events") / "判断不要.md"
ACTIONS = {"go": "おすすめで進める", "self": "自分でやる", "skip": "判断不要"}
ANSWERS = {**ACTIONS, "other": "別の答え"}   # 「別の答え」は以前の版の出来事ノートで選んだもの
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
USED_DAYS = 14          # 「過去の材料を使ったカード」を数える期間
MAX_ANSWERS = 500       # 似た答えを探す範囲（新しい順）。ponytail: 毎回全件と比べる。遅くなったら索引を作る
MAX_EVENT_ANSWERS = 5   # 1 出来事に残す答え
MAX_PAGES, MAX_PAGE = 3, 600   # 添える再編済みのページの枚数と、1 枚の字数
MAX_FOLLOWS = 10        # 1 出来事に残す、出し直したカードの記録
MAX_CRITERION = 800     # 判断基準は途中で切ると例外が落ちるので、これより長いものは渡さない


# ---------------------------------------------------------------- 文脈（モデルなし）

def library(hub: Path, events: dict | None = None, scanned: dict | None = None) -> dict:
    """進行中の仕事（共有だけ）・Wiki のページ・話題・過去の答え・判断基準。読めないものは無しで進める。

    ページと答えは共有区分つきで返し、出来事に渡してよいかは context が決める。"""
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
            pages = list(table.values())
    except (ImportError, OSError, ValueError, KeyError, TypeError):
        pages = []
    try:
        import knowledge_pages
        knowledge = knowledge_pages.shelf(hub)
    except (ImportError, OSError, ValueError, KeyError, TypeError):
        knowledge = []
    return {"works": works, "pages": pages, "knowledge": knowledge, "topics": topics(hub), **judgments(hub, events or {}, scanned or {})}


def topics(hub: Path) -> dict:
    """ナレッジのまとめの台帳から、投稿 → 話題 と 話題 → 投稿。場所だけの話題は「同じチャンネル」と重なるので除く。"""
    try:
        import knowledge_digest as kd
        ledger = kd.load_ledger(hub)
    except (ImportError, OSError, ValueError, layout.Migrating):
        return {}
    return {key: {"label": row["label"], "posts": {ident.split("|", 1)[1] for ident in row.get("posts", [])}}
            for key, row in ledger["topics"].items() if key.split("|", 2)[-1].startswith(("kw:", "cross:"))}


def record(event: dict, card: dict | None, choice: str, at: str, note: str = "", proposal: str = "") -> None:
    """本人の答えを、問いとおすすめと一緒に出来事へ残す。次のカードの材料にする。"""
    if not card:
        return   # 問いを作れなかったカードは、答えだけ残しても使えない
    row = {"ask": card["ask"], "background": card["background"], "recommend": card["recommend"], "choice": choice,
           "note": note, "at": at, "criteria": [ref["criterion"] for ref in card["sources"] if "criterion" in ref],
           **({"proposal": proposal} if proposal else {})}
    rows = event.setdefault("answers", [])
    if not rows or any(rows[-1].get(key) != row[key] for key in ("ask", "choice", "note")):
        rows.append(row)
    del rows[:-MAX_EVENT_ANSWERS]


def day(at: str) -> str:
    import event_list as fe
    moment = fe.parse_time(at)
    if not moment:
        return "日付不明"
    return ("" if moment.year == dt.date.today().year else f"{moment.year}/") + f"{moment.month}/{moment.day}"


def said(at: str, ask: str, answer: str) -> str:
    import event_list as fe
    return f"{day(at)}「{fe.excerpt(ask, LIMITS['ask'])}」に「{fe.excerpt(answer, 100)}」と答えました"


def judgments(hub: Path, events: dict, scanned: dict) -> dict:
    """本人の答え（「今日」のカードと仕事の中の承認・質問）と、承認済みの判断基準を選ぶ材料。

    出典を今の投稿で確かめられない答えは使わない。"""
    empty = {"answers": [], "answer_limit": 0, "criteria": None}
    try:
        import criteria
        import goalie
        policy = goalie.load_policy(hub)
        limit = int((policy.get("delegation") or {}).get("precedent_limit", 3) or 0)
        past = goalie.sourced_work_judgments(hub) if goalie.is_workspace(hub) else []
    except (ImportError, OSError, ValueError, KeyError, TypeError, AttributeError):
        return empty
    rows = []
    for row in past:
        answer = str(row["decision"]) + (f"（{row['reason']}）" if row["reason"] else "")
        rows.append({"id": f"{row['work']} {row['id']}", "kind": "", "locations": [], "at": str(row["at"] or ""),
                     "summary": f"{row['text'] or ''} {row['detail']}", "visibility": row["visibility"], "hashes": {},
                     "recommend": str(row["recommendation"] or ""), "said": said(row["at"] or "", str(row["text"] or ""), answer)})
    for event_id, event in events.items():
        found = event.get("answers")
        members = [scanned.get(ident) for ident in event.get("identities", [])]
        if not isinstance(found, list) or not found or any(not item or item.get("deleted") for item in members):
            continue
        visibility = posts.visibility(event, *members)
        for number, row in enumerate(found):
            if not isinstance(row, dict) or row.get("choice") not in ANSWERS or any(
                    not isinstance(row.get(key), str) for key in ("ask", "background", "recommend", "note", "at")):
                continue
            if row.get("proposal") and not row.get("outcome"):
                continue   # 提案を作っただけで、採否はまだ決まっていない
            rejected = row.get("outcome") == "rejected"
            answer = ("おすすめを却下" if rejected else ANSWERS[row["choice"]]) + (f": {row['note']}" if row["note"] else "")
            rows.append({"id": f"{event_id}-{number}", "kind": "", "locations": [], "at": row["at"],
                         "summary": f"{row['ask']} {row['background']}", "visibility": visibility,
                         "hashes": {item["identity"]: item["content_hash"] for item in members},
                         "recommend": row["recommend"], "said": said(row["at"], row["ask"], answer)})
            past.append({"criteria": row.get("criteria") or [], "hit": False if rejected or row["choice"] == "other" else None,
                         "at": row["at"]})
    rows.sort(key=lambda row: row["at"], reverse=True)
    try:
        enabled, count = criteria.config(policy)
        usable = enabled and count and goalie.is_workspace(hub) and criteria.folder(hub).is_dir()

        def select(query: str, private: bool) -> list[dict]:
            return criteria.select(hub, past, query, private, count, goalie.PRECEDENT_MIN_SIMILARITY)
    except (OSError, ValueError) as error:
        criteria.warn(error)
        usable = False
    return {"answers": rows[:MAX_ANSWERS], "answer_limit": max(0, limit), "criteria": select if usable else None}


def context(event: dict, members: list[dict], pool: list[dict], shelf: dict) -> tuple[list[dict], dict]:
    """(AI に添える資料, 文脈に使った投稿の版)。同じ会話の前 → 同じ話題 → 同じ相手 → 同じチャンネル
    → 仕事 → Wiki → 前回の判断 → 判断基準の順。

    共有の出来事には共有の投稿だけを添える。過去分はここで材料としてだけ使い、出来事にはしない。"""
    import event_list as fe
    own = {item["identity"] for item in members}
    public = posts.visibility(event, *members) == "public"

    def posted(item):
        # 更新日時で比べると、あとから足した過去の集約が会話より新しく見え、材料から外れる。
        moment = fe.parse_time(item.get("posted_at", ""))
        return moment.timestamp() if moment else fe.item_time(item)

    newest = max(posted(item) for item in members)
    threads = {fe.event_key(item) for item in members if item.get("thread_id")}
    channels = {(item["source"], fe.channel_of(item)) for item in members if fe.channel_of(item)}
    authors = {item["author"] for item in members if item.get("author")}
    body = posts_text(members)
    # まとめの話題は、同じ会話の投稿が入っているものを先に使う。新しい会話でまだ入っていなければ、話題名で探す。
    shelf_topics = shelf.get("topics") or {}
    talk = own | {item["identity"] for item in pool if item.get("thread_id") and fe.event_key(item) in threads}
    related = ([row for row in shelf_topics.values() if row["posts"] & talk]
               or [row for row in shelf_topics.values() if len(row["label"]) >= 3 and row["label"].casefold() in body])
    same_topic = set().union(*(row["posts"] for row in related))
    groups: dict[str, list] = {"同じ会話の前": [], "同じ話題": [], "同じ相手": [], "同じチャンネル": []}
    for item in pool:
        at = posted(item)
        if (item["identity"] in own or item.get("deleted") or at > newest
                or (public and item["visibility"] != "public")):
            continue
        if item.get("thread_id") and fe.event_key(item) in threads:
            groups["同じ会話の前"].append((at, item))
        elif item["identity"] in same_topic:
            groups["同じ話題"].append((at, item))
        elif item.get("author") in authors and newest - at <= AUTHOR_DAYS * 86400:
            groups["同じ相手"].append((at, item))
        elif (item["source"], fe.channel_of(item)) in channels and newest - at <= CHANNEL_DAYS * 86400:
            groups["同じチャンネル"].append((at, item))
    rows, hashes, used = [], {}, 0

    def add(kind, text, ref, whole=False):
        nonlocal used
        if whole:   # 件数と長さを別に抑えてある材料。会話の文脈に押し出されないよう、字数の枠には入れない
            rows.append({"id": f"s{len(rows) + 1}", "kind": kind, "text": text, "ref": ref})
            return True
        text = text[:MAX_SNIPPET]
        if not text or used + len(text) > MAX_CONTEXT:
            return False
        used += len(text)
        rows.append({"id": f"s{len(rows) + 1}", "kind": kind, "text": text, "ref": ref})
        return True

    for (kind, found), limit in zip(groups.items(), (5, 3, 3, 3)):
        for _, item in sorted(found, key=lambda pair: (-pair[0], pair[1]["identity"]))[:limit]:
            post = fe.post_of(item)
            if add(kind, f"{post['when']} {post['author']}：{post['text']}", {"identity": item["identity"], **({"via": "topic"} if kind == "同じ話題" else {})}):
                hashes[item["identity"]] = item["content_hash"]
    for work in [work for work in shelf["works"] if work["title"]][:8]:
        add("進行中の仕事", f"{work['id']} {fe.excerpt(work['title'], 80)}", {"work": work["id"]})
    hits = [page for page in shelf["pages"] if (not public or page["visibility"] == "public")
            and any(len(name) >= 3 and name.casefold() in body for name in (page["title"], *page["aliases"]))]
    for page in hits[:3]:
        add("Wiki", f"{page['title']}: {fe.excerpt(page['body'], MAX_SNIPPET - 40)}",
            {"page": page["path"].as_posix(), "title": page["title"]})
    for page, lines in knowledge(shelf.get("knowledge") or [], body, talk, pool, public):
        text = "\n".join([f"{page['title']} — {page['question']}", *(
            f"- {row['section']}（{day(row['at'])}）{row['text']}"
            for row in lines)])
        add("ナレッジ", text, {"page": page["path"], "title": page["title"]}, whole=True)
        hashes.update({key.split("|", 1)[1]: source["hash"] for row in lines for key, source in row["sources"].items()
                       if key.split("|", 1)[1] in {item["identity"] for item in pool}})
    answers = [row for row in shelf.get("answers") or [] if not public or row["visibility"] == "public"]
    if answers and shelf["answer_limit"]:
        import discovery
        import goalie
        for row, score in discovery.semantic_search(answers, body, shelf["answer_limit"]):
            if score >= goalie.PRECEDENT_MIN_SIMILARITY:
                add("前回の判断", f"{row['said']}（そのときのおすすめ: {fe.excerpt(row['recommend'], LIMITS['recommend']) or 'なし'}）",
                    {"answer": row["id"], "label": row["said"]}, whole=True)
                hashes.update(row["hashes"])
    if shelf.get("criteria"):
        import criteria
        try:
            selected = shelf["criteria"](body, not public)
        except (OSError, ValueError) as error:
            criteria.warn(error)
            selected = []
        for row in selected:
            text = "\n".join([row["card"]["title"], *criteria.guidance_lines(row["card"])])
            if len(text) <= MAX_CRITERION:
                add("判断基準", text, {"criterion": row["id"], "title": row["card"]["title"]}, whole=True)
    return rows, hashes


def knowledge(shelf: list[dict], body: str, talk: set[str], pool: list[dict], public: bool) -> list[tuple[dict, list[dict]]]:
    """この出来事に関係する再編済みのページ（最大 MAX_PAGES）と、いまの投稿と合っている新しい行。"""
    import discovery
    import goalie
    pages = [page for page in shelf if not public or page["visibility"] == "public"]
    if not pages:
        return []
    scores = {row["id"]: score for row, score in discovery.semantic_search(
        [{"id": page["id"], "kind": "", "locations": [], "summary": " ".join(
            [page["title"], page["question"], *(row["text"] for row in page["lines"])])} for page in pages], body, len(pages))}
    version = {item["identity"]: item["content_hash"] for item in pool}
    out = []
    for page in pages:
        cited = any(key.split("|", 1)[1] in talk for row in page["lines"] for key in row["sources"])
        named = len(page["title"]) >= 3 and page["title"].casefold() in body
        score = scores.get(page["id"], 0)
        # 投稿が編集されて読み直し待ちの行は渡さない。集約から消えただけの古い投稿の行は使う。
        lines = [row for row in page["lines"] if all(
            version.get(key.split("|", 1)[1], source["hash"]) == source["hash"] for key, source in row["sources"].items())]
        if lines and (cited or named or score >= goalie.PRECEDENT_MIN_SIMILARITY):
            kept, used = [], 0
            for row in sorted(lines, key=lambda row: row["at"], reverse=True):
                used += len(row["text"])
                if kept and used > MAX_PAGE:
                    break
                kept.append(row)
            out.append((cited, named, score, page["id"], page, kept))
    out.sort(key=lambda row: row[:4], reverse=True)
    return [(page, lines) for *_, page, lines in out[:MAX_PAGES]]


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
    "  - 参考資料の「前回の判断」は、似た件で本人が出した答え。状況が同じならその答えに沿っておすすめを作り、"
    "違うなら何が違うかを why に書く。どちらでも使ったら id を sources に入れる",
    "  - 参考資料の「ナレッジ」は、これまでの投稿を整理したもの。会話の内容がそこにある決定と食い違うときは、"
    "background に「12/5 の決定と違う」のように日付を入れて書き、どちらを有効にするかを本人に聞く。使ったら id を sources に入れる",
    "  - 参考資料の「判断基準」は、本人が承認したもの。条件に当てはまり、例外に当たらないときだけ従い、id を sources に入れる",
)
EXAMPLE = {"ask": "…", "background": "…", "recommend": "…", "why": "…", "unknown": "", "draft": "", "sources": ["s0"]}


def parse(raw, refs: dict[str, dict]) -> dict | None:
    """検証したカード。必要な欄か出典が欠けていれば None（その出来事の要約やほかの出来事は生かす）。"""
    import event_list as fe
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
    import event_list as fe
    return fe.sha(json.dumps([event_id, pinned, card, visibility], ensure_ascii=False, sort_keys=True))


def chase(item: dict, due: dt.date) -> dict:
    """期限を過ぎた相手の約束・返事待ちのカード。文は投稿の事実から決まった形で作る（モデルなし）。"""
    import event_list as fe
    post, said_on, limit = fe.post_of(item), day(item.get("posted_at", "")), f"{due.month}/{due.day}"
    title, text = fe.excerpt(item.get("title", ""), 40) or "この件", fe.excerpt(item.get("body", ""), 100)
    if item["follow_up"] == "owed":
        who = f"{post['author']}さん" if post["author"] else "相手"
        ask = f"{who}に、「{title}」の状況を確認しますか？"
        background = f"{said_on} に{who}が「{text}」と書いています。期限の {limit} を過ぎましたが、この会話に続報がありません。"
        draft = f"{said_on} にご連絡いただいた件、{limit} までと伺っていました。状況はいかがでしょうか。"
    else:
        ask = f"「{title}」の返事を確認しますか？"
        background = f"{said_on} に「{text}」と依頼しています。期限の {limit} を過ぎましたが、この会話に返事がありません。"
        draft = f"{said_on} にお願いした件、期限の {limit} を過ぎましたが、状況はいかがでしょうか。"
    return {"ask": ask, "background": background, "recommend": "状況を確認する返信を送る", "why": "期限を過ぎても続報が無い",
            "unknown": "別の場所で連絡が済んでいないか", "draft": draft, "sources": [{"identity": item["identity"]}]}


def links(base: Path, card: dict, scanned: dict) -> list[str]:
    import event_list as fe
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
        elif "criterion" in ref:
            out.append("判断基準「" + re.sub(r"[\[\]|`*_<>]", " ", ob.safe(ref.get("title", ""))) + "」")
        elif "work" in ref:
            out.append(f"仕事 {ref['work']}")
    return list(dict.fromkeys(out))


def precedent(card: dict) -> str:
    """AI が根拠に挙げた過去の答え。文は記録から作ったもので、AI には書かせない。"""
    return next((ref["label"] for ref in card["sources"] if "answer" in ref and ref.get("label")), "")


def uses_past(card: dict) -> bool:
    """まとめの話題・Wiki・過去の答え・判断基準のどれかを根拠にしたカードか。"""
    return any(ref.keys() & {"answer", "criterion", "page"} or ref.get("via") == "topic" for ref in card["sources"])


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
