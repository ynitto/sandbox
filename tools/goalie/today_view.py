"""Obsidian's Today projection. Called under the domain's existing lock.

Note metadata is an operator input; candidate approval, cancellation, checking
and request state are delegated to the same service as the domain CLI.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import hashlib
import layout
import re
import sys
from urllib.parse import urlsplit

import event_cards
import event_switch
import posts
import today_candidates as candidates
from today_common import MAX_BYTES, bounded_text, fresh_timestamp, reject_link
from today_state import CancelledApprovalError

OFFER_LIMIT = 5
RESULT_LIMIT = 3
TERMINAL = {"done", "cancelled"}
NOTE = "today.md"
# 前の版の雛形のまま（手を入れていない）なら新しい雛形に差し替える。
# 旧名 feed.base は、ウィザード未実行の旧ホーム移行用。
STOCK_TAILS = {"2781994d1f444cd2648b599cb267ad0ad979be1c499f8973776681142d8e0863",
               "d15a6fccdce63ebaa96380a7ffb7a0217c1fd5d78bf9281aef740741a0a9aff3",
               "8798557fc357000aa62116a205b1fa1927a221e680e3a7908d14364658a078c3",
               "3eec6f76b68da9109e0cd9ef1e395c76274ecb57bc2dfbf5419f7db92e0974f1",
               "9e14a41e3d110cf862761292cde4868ebba368875d4fc4a433d87f6f3f0050f8",
               "11a3f3e39a8b2bed33e0ec918d4e161ed3eda3683a5f93bb5a614eb0f5da0d2b"}
SECTION = "<!-- goalie-today: begin -->"
END_SECTION = "<!-- goalie-today: end -->"
MARKER = "<!-- goalie-today-pilot: managed-v1 -->"
CONTROL = re.compile(r'today_ok_([0-9a-f]{32}):[ \t]*["\']?([0-9a-f]{64})["\']?[ \t]*\Z')
CHECK_CONTROL = re.compile(
    r"""today_check_([0-9a-f]{32}):[ \t]*["']?([0-9a-f]{64}):([0-9]{1,12}):(open|replied|done)["']?[ \t]*\Z""")
CANCEL_CONTROL = re.compile(
    r"""today_cancel_([0-9a-f]{32}):[ \t]*["']?([0-9a-f]{32})["']?[ \t]*\Z""")
DONE_CONTROL = re.compile(r"""today_done_([0-9a-f]{32}):[ \t]*["']?([0-9a-f]{64})["']?[ \t]*\Z""")
UI_PROPERTY = re.compile(r"^(?:today_(?:ok|check|cancel|done)_[0-9a-f]{32}|today_card_[0-9a-f]{24}|today_judgment|goalie_today_pilot)[ \t]*:")

def source_url(value, allowed):
    if (not isinstance(value, str) or len(value) > 1500
            or any(c.isspace() or ord(c) < 32 or c in "<>\"\\`" for c in value)):
        return ""
    try:
        url = urlsplit(value)
        if (url.scheme == "https" and url.hostname in allowed and not url.username
                and not url.password and url.port in (None, 443)):
            return value
    except ValueError:
        pass
    return ""


def fence(value):
    n = max([2] + [len(run) for run in re.findall(r"`+", value)]) + 1
    return "`" * n + "text\n" + value + ("\n" if not value.endswith("\n") else "") + "`" * n


@dataclass(frozen=True)
class NoteSnapshot:
    base: Path
    path: Path
    before: str | None
    bom: str
    header: str
    body: str
    linebreak: str
    region: tuple[int, int] | None


def result_version(job):
    return hashlib.sha256((job.job_id + job.version + job.result).encode()).hexdigest()


def show_limit(service):
    """「今日」に一度に出す件数（today_pilot.show_limit）。"""
    value = service.cfg.get("show_limit", OFFER_LIMIT)
    if type(value) is not int or not 1 <= value <= 20:
        raise ValueError("show_limit は 1〜20 で指定してください")
    return value


STATUS_LABELS = ("未処理", "判定不能", "失敗・期限切れ", "対象外")
NO_PRIVATE = "この画面には非共有の判断は出ません。非共有の投稿は元のアプリ（Teams・メール）で確認してください。"


def source_state(hub):
    """出典の件数・最終受信を持つ台帳。取り込みが止まっている・記録が無い・壊れているときは空。"""
    import event_list

    try:
        state = event_list.load(hub) if event_switch.internal_on(hub) else {}
    except (OSError, ValueError, TypeError, AttributeError, layout.Migrating):
        return {}
    counts = state.get("source_counts")
    if not isinstance(counts, dict) or not all(type(n) is int and n >= 0 for n in counts.values()):
        return {}
    return state


def source_status(hub, private_vault):
    import event_list

    # 全出典の合計・最終受信の変化も非共有の存在を示す。制限時は台帳自体を読まない。
    if private_vault is not True:
        return ["最終受信・" + "・".join(STATUS_LABELS) + " は非表示", NO_PRIVATE]
    state = source_state(hub)
    if not state:
        return ["最終受信・" + "・".join(STATUS_LABELS) + " は未確認（同期停止中または記録なし）"]
    received = event_list.parse_time(state.get("last_received", ""))
    last = received.strftime("%Y-%m-%d %H:%M") if received else "不明"
    line = "最終受信（同期で検出） " + last + " ・ " + " ・ ".join(
        f"{label} {state['source_counts'].get(label, 0)}件" for label in STATUS_LABELS)
    reasons = state.get("excluded_reasons")
    why = "、".join(f"{reason} {count}件" for reason, count in sorted(reasons.items())) if isinstance(reasons, dict) else ""
    return [line + (f"（対象外の理由 {why}）" if why else "")
            + ("（収集・判定に警告あり）" if state.get("scan_warning") else "")]


def nothing_to_decide(hub, private_vault):
    """「決めることはありません」と言い切れるか。調べられていない・見せていない分があれば言わない。"""
    if private_vault is not True:
        return False
    state = source_state(hub)
    counts = state.get("source_counts", {})
    routes = event_switch.routes_of(hub)
    return bool(state.get("sync_ok") is True and state.get("last_received") and not state.get("scan_warning")
                and routes and routes["routes"]
                and not any(counts.get(label) for label in STATUS_LABELS[:3]))


def render(service, requests=None, *, note=None):
    shown = show_limit(service)
    cat = service._catalog()
    state = service.state()
    now, evidence = service._current(), service._read_evidence()
    offers, rows, verified, snapshot, jobs = service._review_rows(cat, now)
    restricted = bool(note) and service.cfg.get("private_vault") is not True
    if restricted:
        # 候補の確認前・実行中・結果も含め、集計より前に同じ区分で絞る。
        public = {(r["candidate_id"], r["version"]) for r in rows
                  if r.get("visibility") == "public" and all(
                      (now.get(ref) or {}).get("visibility") == "public" for ref in r["source_ids"])}
        rows, verified, offers = ([r for r in group if (r["candidate_id"], r["version"]) in public]
                                  for group in (rows, verified, offers))
        snapshot = [j for j in snapshot if (j.candidate_id, j.version) in public]
        requests = {ref: version for ref, version in (requests or {}).items() if (ref, version) in public}
    visible_by_id = {r["candidate_id"]: r for r in verified}
    active = [j for j in snapshot if j.status in ("queued", "running")]
    live = {(r["candidate_id"], r["version"], r["kind"], r["prompt"]) for r in verified}
    results = [j for j in snapshot if j.status == "published" and j.result
               and (j.candidate_id, j.version, j.kind, j.prompt) in live]
    running = sum(j.status in {"queued", "running"}
                  and (j.candidate_id, j.version, j.kind, j.prompt) in live for j in snapshot)
    inactive = sum(jobs.get((r["candidate_id"], r["version"])) not in TERMINAL for r in rows)
    ready = sum(jobs.get((r["candidate_id"], r["version"])) not in TERMINAL for r in verified)
    text = [MARKER, "# 今日", ""]
    text += source_status(service.hub, service.cfg.get("private_vault") if note else False)
    text += [event_switch.route_message(service.hub),
             "この件を頼むには、依頼ノートか Teams に元投稿のリンクを貼ってください。", ""]
    if note and (results or offers or active):
        text += [f"結果 {len(results)}件 ・ 依頼できる案 {len(offers)}件 ・ 進行中 {len(active)}件", ""]
    try:   # 実行の確認待ちは件数だけ1行（題名・ID・ファイル名は共有側に出さない）
        import execution_exceptions
        import runner as _runner

        import action_approvals

        line = "\n".join(filter(None, (action_approvals.today_line(service.hub / _runner.BOX_NAME),
                                       execution_exceptions.today_line(service.hub / _runner.BOX_NAME))))
    except Exception:
        line = ""
    stuck = line
    if line:
        text += [line, ""]
    warnings = [] if restricted else posts.warning_lines(service.hub)
    if warnings:
        text += ["## 集約の警告", "", *warnings, "", "対処の提案は `goalie system doctor --dir <ハブ> --posts` で確認できます。", ""]
    # 派生物の出典確認は期限超過・連続失敗・保留のときだけ 1 行（件数だけ。正常な分割処理の途中は出さない）。
    import derivatives
    alert = derivatives.today_lines(service.hub, restricted=restricted)
    if alert:
        text += [*alert, ""]
    try:   # 集約マークダウンのまとめの進み具合（件数と時刻だけ）
        import knowledge_digest
        import knowledge_pages
        line, warning = knowledge_digest.status(service.hub, service.now)
        pages_line, pages_warning = knowledge_pages.status(service.hub, service.now)
        line = pages_line or line          # 再編が動いていれば、まとめの件数でなく再編の進み具合を出す
        warning = "。".join(filter(None, (warning, pages_warning)))
    except (OSError, ValueError, KeyError, TypeError, layout.Migrating):
        line, warning = "", "状態を読めません"
    # 投稿・カードの集計には非共有も含む。共有し得るノートには集計の有無も出さない。
    if (line or warning) and (not note or service.cfg.get("private_vault") is True):
        shelf = event_cards.load(service.hub)
        used = (f"直近 {event_cards.USED_DAYS} 日のカード {shelf['recent']} 枚のうち {shelf['used_past']} 枚で使用"
                if shelf.get("recent") else "")
        text += ["- ナレッジ: " + "。".join(filter(None, (line, used, warning and "警告 " + warning))), ""]
    try:
        import knowledge_curate
        counts, curate = (None, []) if restricted else knowledge_curate.today_status(service.hub)
        if counts:
            text += ["- ナレッジ整理 " + knowledge_curate.counts_line(counts), ""]
    except (OSError, ValueError, layout.Migrating):
        curate = ["- ナレッジ整理の設定を読めません。"]
    if curate:
        text += ["## ナレッジ整理の警告", "", *curate, ""]
    if service.cfg.get("copilot_dispatch") is not True:
        text += ["Copilot への自動受け渡し: 停止中", ""]
    failures = [(job, reason) for job, reason in state.stops().items() if reason != "operator_cancelled"
                and (not restricted or any(j.job_id == job for j in snapshot))]
    if failures:
        text += ["", f"## 要確認の実行（{len(failures)} 件）"]
        for job, reason in failures[-RESULT_LIMIT:]:
            label = "実行の有無を確認できないため自動再送なし" if reason == "execution_unknown" else "再試行の上限に到達"
            text += [f"- `{job}`: {label}"]
    if service.cfg.get("ui_approve") is True:
        # Only structured properties are accepted; a string in the visible prompt/note body
        # can never serve as a request. The button changes only tracked metadata.
        head = ["---", "goalie_today_pilot: true"]
        for ref, version in sorted((requests or {}).items()):
            head.append(f'today_ok_{ref[6:]}: "{version}"')
        text = head + ["---"] + text
    reveal_private = bool(note) and service.cfg.get("private_vault") is True
    cards = decision_cards(service, active + results) if note else []
    proposals = waiting_proposals(service) if note else []
    if not reveal_private:
        # 伏せた見出しや件数も非共有の有無を示す。上の固定文だけにする。
        cards, proposals = ([row for row in rows_ if row.get("visibility") == "public"] for rows_ in (cards, proposals))
    cards, offers = deduplicate_decisions(cards, offers, now)
    decisions = len(cards) + len(offers) + len(proposals)
    if note and decisions:
        text += ["", f"**決めること {decisions}件**" + (f"（{shown}件ずつ表示）" if decisions > shown else "")]
    elif note and not (results or active or failures or warnings or stuck or alert or inactive > ready) \
            and nothing_to_decide(service.hub, service.cfg.get("private_vault")):
        text += ["", "今日は決めることはありません"]
    elif not note and len(offers) > shown:
        text += ["", f"ほか {len(offers)-shown} 件（CLIの一覧を参照）"]
    limit = service._offer_limit()
    if limit and len(offers) >= limit:
        text += ["", "未対応が上限のため新規候補の生成は停止中"]
    if inactive > ready:
        text += ["", f"前提変更・対応済み・未確認で保留: {inactive-ready} 件"]
    if running:
        text += ["", f"受付済み・実行中: {running} 件"]
    link_hosts = service.cfg.get("link_hosts", [])
    allowed_hosts = {h.lower() for h in link_hosts if isinstance(h, str)} if isinstance(link_hosts, list) else set()
    if results:
        text += ["", "## 確認待ちの結果"]
    for job in results[:RESULT_LIMIT]:
        title = candidates._markdown(visible_by_id[job.candidate_id]["title"]) if note else job.job_id
        text += ["", f"### 調査・返信案の結果 {title}", "", fence(job.result)]
        if note and service.cfg.get("ui_approve") is True:
            text += metadata_button("結果を確認済みにする", f"today_done_{job.job_id}", result_version(job))
    if len(results) > RESULT_LIMIT:
        text += ["", f"ほか {len(results)-RESULT_LIMIT} 件（確認後に次の結果を表示します）"]
    def offer_due(row):
        return min((now[ref]["due_at"][:10] for ref in row["source_ids"]
                    if now.get(ref) and now[ref].get("due_at")), default="")

    queue = [(card["due"] or "9999", 0, card) for card in cards] + [
        (offer_due(row) or "9999", 1, row) for row in offers] + [("9999", 2, row) for row in proposals]
    queue.sort(key=lambda entry: entry[:2])
    for _, kind, row in queue[:shown]:
        if kind == 0:
            text += card_lines(row, service.now, buttons=service.cfg.get("ui_approve") is True,
                               reveal_private=reveal_private)
            continue
        if kind == 2:
            text += proposal_lines(row, reveal_private=reveal_private)
            continue
        text += ["", candidates.render_preview([row])]
        text += source_lines(row, now, allowed_hosts, "根拠")
        ref, version = row["candidate_id"], row["version"]
        if not note:
            text += ["", f"受付用ID: `{ref}` ／ 表示版: `{version}`"]
        if service.cfg.get("ui_approve") is True:
            text += metadata_button("OK（表示した案を依頼）", f"today_ok_{ref[6:]}", version, style="primary")
    if note:
        import knowledge_pages
        text += knowledge_pages.today_lines(service.hub, service.now, public_only=restricted)
    if service.cfg.get("ui_approve") is True:
        needs_check = [r for r in rows if r not in verified
                       and jobs.get((r["candidate_id"], r["version"])) not in TERMINAL
                       and not handled_for_kind(r, evidence)
                       and service._matches(r["source_revisions"], now) and service._criteria_current(r)]
        if needs_check:
            text += ["", "## 元の会話を確認", "", "元の会話を確認してから押してください。次の同期で反映され、未対応の候補に OK が出ます。"]
        # A click buffered while Obsidian is offline cannot manufacture fresh
        # evidence: the button's rendering time is the oldest possible check.
        issued = int(service.now.timestamp()) // 60 * 60
        for row in needs_check[:shown]:
            ref, version = row["candidate_id"], row["version"]
            text += ["", "### " + candidates._markdown(row["title"])]
            due = [now[key].get("due_at", "")[:10] for key in row["source_ids"]]
            dates = [d for d in due if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", d)]
            if dates:
                text += ["期限 " + min(dates)]
            text += source_lines(row, now, allowed_hosts, "元の会話", identify_unlinked=True)
            for outcome, label in (("open", "未対応を確認"), ("replied", "返信済み"), ("done", "対応済み")):
                text += metadata_button(label, f"today_check_{ref[6:]}", f"{version}:{issued}:{outcome}")
        if len(needs_check) > shown:
            text += ["", f"ほか {len(needs_check) - shown} 件（確認後に次の候補を表示します）"]
        if active:
            text += ["", "## 受付済みの依頼"]
        for job in active[:shown]:
            title = (visible_by_id.get(job.candidate_id) or {}).get("title", "元の会話の再確認が必要な依頼" if note else job.job_id)
            text += ["", "### " + candidates._markdown(title)]
            text += metadata_button("取り消す", f"today_cancel_{job.job_id}", job.job_id)
        if len(active) > shown:
            text += ["", f"ほか {len(active) - shown} 件（CLIの一覧を参照）"]
    if note and service.cfg.get("ui_approve") is True:
        busy = bool(active or failures or results or alert or line or decisions >= shown)
        text += review_section(service, note, busy or bool(needs_check or warnings), evidence)
    return "\n".join(text).rstrip() + "\n"

def deduplicate_decisions(cards, offers, now):
    """同じ根拠の実行可能な操作を残す。代替表示だけでは依頼できる案を隠さない。"""
    def refs(card):
        identities = set(card["identities"])
        return {ref for ref, item in now.items() if item and item["identity"] in identities}

    # 一つの実行可能なカードで案の根拠すべてをカバーできる場合だけ重複を省く。
    actionable = [refs(card) for card in cards if card.get("ask") and card.get("visibility") == "public"]
    offers = [row for row in offers if not any(set(row["source_ids"]) <= covered for covered in actionable)]
    # 代替表示の全根拠について実行可能な案が残っているときは、その案を優先。
    # 非表示の投稿や複数投稿の一部だけが一致するケースは残す。
    known = {item["identity"]: ref for ref, item in now.items() if item}
    def redundant(card):
        if card.get("ask"):
            return False
        identities = set(card["identities"])
        if not identities or not identities <= known.keys():
            return False
        covered = {known[ident] for ident in identities}
        return any(covered <= set(row["source_ids"]) for row in offers)
    return [card for card in cards if not redundant(card)], offers


def decision_cards(service, active):
    """判断カード（答え済みと、同じ投稿の依頼が進んでいるものを除く）。"""
    if not event_switch.effective(service.hub)["triage"]:
        return []
    data = event_cards.load(service.hub)
    if not data:
        return []
    answered = event_cards.pending(service.hub)
    # 同じ投稿から作った依頼が動いているか、結果の確認を待っている間は、そちらだけを見せる。
    moving = {(job.candidate_id, job.version) for job in active}
    busy = {ref for row in service._catalog()["rows"].values()
            if (row["candidate_id"], row["version"]) in moving for ref in row["source_ids"]}
    held = {item["identity"] for ref, item in service._current().items() if ref in busy and item}
    cards = [card for card in data["cards"] if (card["event"], card["version"]) not in answered
             and not held.intersection(card["identities"])]
    # 投稿の取り込みより先に「今日」を出す場合も最新の区分を照合する。
    # 不明なら公開の控えをそのまま描かない。
    snapshot = service._posts_snapshot() if any(card.get("visibility") == "public" for card in cards) else None
    cards = [{**card, "visibility": "private"}
             if card.get("visibility") == "public" and (
                 not card["identities"] or posts.guard(service.hub, card["identities"], recorded="public",
                                                        shared=True, snapshot=snapshot or {}) != "ok")
             else card for card in cards]
    return cards


def waiting_proposals(service):
    """判定待ちの提案。ノートがあり、根拠を確かめられるものだけ。"""
    import discovery
    import goalie
    import obsidian_frontend as ob
    folder = discovery.index_dir(service.hub)
    notes = ob.read(folder / "vault-export.json")
    rows, cache = [], {}
    for path in sorted((folder / "proposals").glob("*.json")) if (folder / "proposals").is_dir() else []:
        try:
            row, digest = goalie.read_sync_proposal(path)
        except ValueError:
            continue
        entry = notes.get(row["id"], {})
        if row["status"] != "pending" or entry.get("hash") != digest or not isinstance(entry.get("note"), dict):
            continue
        visibility, source_state = goalie.proposal_sources(service.hub, row, cache)
        if source_state == "ok":
            rows.append({"title": ob.safe(row["title"]), "why": ob.safe(row["why"]),
                         "visibility": "public" if row.get("visibility") == visibility == "public" else "private",
                         "note": entry["note"]["path"].removesuffix(".md"), "received": row["received_at"]})
    return sorted(rows, key=lambda row: row["received"])


def proposal_lines(row, *, reveal_private=False):
    import event_list
    private = row.get("visibility") != "public"
    if private and not reveal_private:
        return []   # 提案ノート名にも題が入る。伏せた見出しも出さない。
    why = candidates._markdown(event_list.excerpt(row["why"], 240))
    lines = ["", "### 提案「" + candidates._markdown(row["title"].replace("\n", " ")) + "」を進めますか？", ""]
    if private:
        lines += ["非共有", ""]
    return lines + [why, "", f"[[{row['note']}|提案を開いて判定する]]"]


def due_label(due, today):
    days = (datetime.fromisoformat(due).date() - today).days
    return {0: "今日中", 1: "明日まで"}.get(days, f"{due[5:].replace('-', '/')} まで" if days > 0 else
                                       f"期限切れ（{due[5:].replace('-', '/')}）")


def _plain(value):
    return candidates._markdown(" ".join(value.split()))


def card_details(card):
    """背景・おすすめ・前回の判断・不明な点・出典・下書き。"""
    lines = ["**背景**　" + _plain(card["background"]), "",
             "**おすすめ**　" + _plain(card["recommend"]) + "（" + _plain(card["why"]) + "）"]
    if card.get("precedent"):
        lines += ["", "**前回の判断**　" + _plain(card["precedent"])]
    if card["unknown"]:
        lines += ["", "**不明な点**　" + _plain(card["unknown"])]
    lines += ["", "出典 " + " ・ ".join(card["sources"][:5])]
    if card["draft"]:
        lines += ["", "> [!quote]- 返信の下書き", *("> " + line for line in fence(card["draft"]).split("\n"))]
    return lines


def card_body(card):
    """カードの中身（ボタンなし）。"""
    return ["### " + _plain(card["ask"]), "", *([_plain(card["again"]), ""] if card.get("again") else []), *card_details(card)]


def card_lines(card, now, *, buttons, reveal_private=False):
    """判断カード 1 枚。文は投稿と AI の回答なので、書式とボタンとして解釈されない形にする。"""
    plain = _plain
    private = card.get("visibility") != "public"
    if private and not reveal_private:
        return []   # 有無も伝えない。固定文は画面の上に常に出す。
    due = "　" + due_label(card["due"], now.astimezone().date()) if card["due"] else ""
    sources = " ・ ".join(card["sources"][:5])
    lines = ["", "### " + plain(card.get("ask") or card["title"]) + due, ""]
    if private:
        lines += ["非共有", ""]
    if card.get("again"):
        lines += [plain(card["again"]), ""]
    if card.get("floor"):
        lines += ["判断カードはありませんが、残す条件に当たるため表示しています。", "", "出典 " + sources]
    elif card.get("ask"):
        lines += card_details(card)
    else:
        lines += ["判断カードはありません。元の会話を見てください。", "", "出典 " + sources]
    if card.get("problem"):
        lines += ["", "進められませんでした: " + plain(card["problem"])]
    if not buttons:
        return lines
    key = f"today_card_{card['event'][3:]}"
    hold = card.get("visibility") != "public" or bool(card.get("draft"))
    for choice, label in event_cards.ACTIONS.items():
        if choice == "go" and not card.get("ask"):
            continue
        if choice == "go" and hold:
            label = "提案を作る（承認は別に確認）"
        lines += metadata_button(label, key, f"{card['version']}:{choice}",
                                 style="primary" if choice == "go" else "default")
    if card.get("ask"):
        lines += ["別の答えにするときは「自分でやる」を選び、依頼ノートか Teams に元投稿のリンクを貼って頼んでください。"]
    return lines


def take_card_choices(service, snapshot):
    """押された答えを置く。表示中のカードと版が同じものだけ。次の投稿の取り込みで反映する。"""
    if not event_switch.effective(service.hub)["triage"]:
        return
    shown = {card["event"]: card for card in event_cards.load(service.hub).get("cards", [])}
    seen = set()
    for line in snapshot.header.splitlines():
        match = event_cards.CONTROL.fullmatch(line)
        if not match:
            continue
        event, version, choice = "fe-" + match[1], match[2], match[3]
        if event in seen:
            raise ValueError("判断カードの操作欄が重複しています")
        seen.add(event)
        card = shown.get(event)
        if not card or card["version"] != version or (choice == "go" and not card.get("ask")):
            continue
        release_offers(service, card)
        event_cards.choose(service.hub, event, version, choice)


def release_offers(service, card):
    """同じ投稿から作った案を下げ、返信を二重に作らない。既に依頼した案は下げられないので、そのまま残す。"""
    state, current = service.state(), service._current()
    refs = {ref for ref, item in current.items() if item and item["identity"] in card["identities"]}
    for row in service._catalog()["rows"].values():
        if set(row["source_ids"]) and set(row["source_ids"]) <= refs:
            try:
                state.dismiss(row["candidate_id"], row["version"])
            except ValueError:
                continue


def open_note(service):
    import obsidian_frontend as ob
    base = ob.root(ob.read(layout.at(service.hub, ob.CONFIG)))
    path = base / NOTE
    reject_link(path.parent)
    reject_link(path)
    before = bounded_text(path) if path.exists() else None
    seed = before if before is not None else ob.initial_home(base).decode("utf-8")
    bom, header, body, linebreak = read_home(seed)
    return NoteSnapshot(base, path, before, bom, header, body, linebreak, managed_region(body))

def apply_note_actions(service, snapshot):
    requests = {}
    if snapshot.before is not None and snapshot.region is not None and service.cfg.get("ui_approve") is True:
        take_card_choices(service, snapshot)
        controls = parse_controls(snapshot.header)
        checks, cancels = parse_request_controls(snapshot.header)
        # Validate and apply independent actions under the same lock used by
        # the CLI. Process cancellations and safety attestations before OKs.
        state = service.state() if controls or checks or cancels else None
        dismissed = state.dismissed() if state is not None else set()
        catalog = service._catalog()["rows"] if controls or checks else {}
        acknowledgments = {}
        for line in snapshot.header.splitlines():
            if match := DONE_CONTROL.fullmatch(line):
                job_id, version = match.groups()
                if job_id in acknowledgments:
                    raise ValueError("結果の確認欄が重複しています")
                acknowledgments[job_id] = version
        if acknowledgments:
            state = service.state()
            region = snapshot.body[slice(*snapshot.region)].replace("\r\n", "\n")
            for job in state.jobs("published"):
                if (job.result and acknowledgments.get(job.job_id) == result_version(job)
                        and fence(job.result).replace("\r\n", "\n") in region
                        and service._refresh(state, service._row(job.candidate_id))):
                    state.done(job.job_id)
        for job_id in cancels:
            try:
                service._cancel(job_id)
            except ValueError:
                continue
        for ref, (version, issued, outcome) in checks.items():
            row = catalog.get(ref)
            if not row or row["version"] != version or (ref, version) in dismissed:
                continue
            try:
                stamp = datetime.fromtimestamp(issued, timezone.utc)
                if fresh_timestamp(stamp.isoformat(), service.now):
                    service._check_source(ref, version, outcome, stamp)
            except (ValueError, OverflowError, OSError):
                continue
        for ref, version in controls.items():
            row = catalog.get(ref)
            if ref in checks or not row or row["version"] != version or (ref, version) in dismissed:
                continue
            try:
                service._approve(ref, version)
            except CancelledApprovalError:
                continue
            except ValueError:
                # Keep a genuine checkbox while temporarily blocked; old versions
                # cannot authorize a replacement and are dropped on the next pass.
                if not service._known_change(row["source_revisions"], service._current()):
                    requests[ref] = version
    return requests


def home_views_ready(base):
    """setup が両方の Base を更新するまでは旧ホームの埋め込みを保つ。"""
    try:
        for name in ("requests.base", "threads.base"):
            path = base / name
            reject_link(path)
            lines = {line.strip() for line in bounded_text(path).splitlines()}
            if not {'name: "確認待ち"', 'name: "エージェントの番"'} <= lines:
                return False
    except (OSError, ValueError):
        return False
    return True


def render_note(service, snapshot, requests):
    import obsidian_frontend as ob
    path, before = snapshot.path, snapshot.before
    body = snapshot.body
    # Only replace the exact old stock tail. A custom home or a local edit always wins.
    start = snapshot.region[1] if snapshot.region else len("# 今日")
    tail = body[start:].lstrip("\r\n").replace("\r\n", "\n")
    old = tail.replace(snapshot.base.name + "/", "agent/")
    if hashlib.sha256(old.encode()).hexdigest() in STOCK_TAILS and home_views_ready(snapshot.base):
        body = body[:start] + snapshot.linebreak * 2 + ob.home_template(snapshot.base).replace("\n", snapshot.linebreak)
    text = merge_home(snapshot.bom, snapshot.header, body, snapshot.linebreak,
                      snapshot.region, render(service, requests, note=snapshot))
    if len(text.encode()) > MAX_BYTES:
        raise ValueError("書き出すノートが「今日」の上限を超えています")
    if (bounded_text(path) if path.exists() else None) != before:
        raise ValueError("読んでいる間にノートが変わりました。次の回にやり直します")
    if text != before:
        posts._atomic_write(path, text.encode("utf-8"))
    ob.redirect_stock_home(snapshot.base)
    redirect_old_notes(snapshot.base)
    return {"state": "unchanged" if text == before else "rendered", "note": NOTE}

def redirect_old_notes(base):
    # Only separately generated predecessor notes are handled here. Notes must have
    # the management marker and the previous naming pattern.
    link = (base.name + "/" + NOTE).removesuffix(".md")
    stub = f"{MARKER}\n[[{link}|今日]] に移動しました。\n"
    paths = [*base.glob("今日-*.md"), base / "today/今日.md"]
    for old_path in paths:
        try:
            if old_path.resolve() != old_path or old_path.is_symlink() or not old_path.is_file():
                continue
            old = bounded_text(old_path)
            if old != stub and managed_note(old):
                backup = old_path.with_suffix(".md.bak")
                reject_link(backup)
                try:
                    with backup.open("xb") as stream:
                        stream.write(old.encode("utf-8"))
                except FileExistsError:
                    if bounded_text(backup) != old:
                        continue
                if bounded_text(old_path) == old:
                    posts._atomic_write(old_path, stub.encode("utf-8"))
        except (OSError, ValueError):
            continue  # Unreadable old notes must not block the current one.

def read_home(text):
    """Read existing frontmatter without reserializing the user's YAML."""
    bom = "\ufeff" if text.startswith("\ufeff") else ""
    body = text.removeprefix(bom) if bom else text
    linebreak = "\r\n" if "\r\n" in body else "\n"
    first = re.match(r"---\r?\n", body)
    if not first:
        return bom, "", body, linebreak
    end = re.search(r"(?m)^---[ \t]*(?:\r?\n|\Z)", body[first.end():])
    if not end:
        raise ValueError("today.md の frontmatter が閉じていません")
    return bom, body[first.end():first.end() + end.start()], body[first.end() + end.end():], linebreak


def managed_region(body):
    opens = list(re.finditer(r"(?m)^" + re.escape(SECTION) + r"\r?$", body))
    closes = list(re.finditer(r"(?m)^" + re.escape(END_SECTION) + r"\r?$", body))
    if not opens and not closes:
        return None
    if len(opens) != 1 or len(closes) != 1 or opens[0].end() >= closes[0].start():
        raise ValueError("today.md の管理範囲が壊れています。何も上書きしていません")
    return opens[0].start(), closes[0].end() - (1 if closes[0][0].endswith("\r") else 0)


def merge_home(bom, header, body, newline, region, rendered):
    # Remove reserved controls even on first migration, but only consume them
    # on future renders of this canonical file, never from a legacy note.
    kept = "".join(line for line in header.splitlines(keepends=True)
                   if not UI_PROPERTY.match(line))
    generated_header, content = split_control(rendered)
    if generated_header:
        kept += generated_header.replace("\n", newline) + newline
    header_text = f"---{newline}{kept}---{newline}" if kept else ""
    content = content.removeprefix(MARKER + "\n# 今日\n")
    # Results may contain any Markdown. Do not let literal marker lines in a
    # result become delimiters for the next write.
    content = "\n".join((" " + line if line in (SECTION, END_SECTION) else line)
                        for line in content.strip("\n").split("\n"))
    section = (SECTION + "\n## 決めること\n\n" + content + "\n" + END_SECTION).replace("\n", newline)
    if region:
        left, right = region
        body = body[:left] + section + body[right:]
    else:
        title = re.match(r"^# [^\r\n]*(?:\r?\n|\Z)", body)
        if title:
            body = body[:title.end()].rstrip("\r\n") + newline * 2 + section + newline * 2 + body[title.end():].lstrip("\r\n")
        else:
            body = "# 今日" + newline * 2 + section + newline * 2 + body
    return bom + header_text + body



def handled_for_kind(row, evidence):
    proof = evidence.get("candidates", {}).get(row["candidate_id"], {})
    return (proof.get("version") == row["version"] and proof.get("auto") is not True
            and (proof.get("done") is True or (row["kind"] == "reply" and proof.get("replied") is True)))


def source_lines(row, sources, allowed_hosts, label, *, identify_unlinked=False):
    values = []
    for ref in row["source_ids"]:
        item = sources[ref]
        if not item:
            continue
        url = source_url(item.get("url"), allowed_hosts)
        if url:
            values.append(f"<{url}>")
        elif identify_unlinked:
            origin = f"{item.get('source', '')}: {item.get('external_id', '')}"
            values.append(candidates._markdown(re.sub(r"[\r\n]+", " ", origin))[:180])
    return [label + ": " + " ・ ".join(dict.fromkeys(values))] if values else []


def metadata_button(label, key, value, *, style="default"):
    return ["", "```meta-bind-button", f"label: {label}", f"style: {style}", "actions:",
            "  - type: updateMetadata", f"    bindTarget: {key}", "    evaluate: false",
            f'    value: "{value}"', "```", ""]


def parse_request_controls(header):
    checks, cancels = {}, set()
    for line in header.splitlines():
        if match := CHECK_CONTROL.fullmatch(line):
            slug, version, issued, outcome = match.groups()
            ref = "today-" + slug
            if ref in checks:
                raise ValueError("元の投稿の確認欄が重複しています")
            checks[ref] = (version, int(issued), outcome)
        if match := CANCEL_CONTROL.fullmatch(line):
            key, value = match.groups()
            if key != value:
                continue
            if key in cancels:
                raise ValueError("取り消しの欄が重複しています")
            cancels.add(key)
    return checks, cancels



def split_control(text):
    normalized = text.replace("\r\n", "\n")
    if normalized.startswith("---\n"):
        header, marker, body = normalized[4:].partition("\n---\n")
        if marker:
            return header, body
    return "", text


def managed_note(text):
    return split_control(text)[1].startswith(MARKER + "\n")


def parse_controls(header):
    values = {}
    for line in header.splitlines():
        if match := CONTROL.fullmatch(line):
            ref = "today-" + match[1]
            if ref in values:
                raise ValueError("候補の操作欄が重複しています")
            values[ref] = match[2]
    return values


def review_lines(item, version):
    lines = ["", "## 判断の確認（任意）", "", "**" + candidates._markdown(item.scene) + "**", "", item.reason]
    if item.checked:
        lines.append(f"その後の{item.checked}件中{item.matched}件で、最初の3件と同じ判断でした。")
    if item.mode == "confirm":
        lines += ["", f"同じ条件なら、次も「{candidates._markdown(item.choices[0])}」を勧めますか？",
                  "前提が違うか不明なら確認します。承認すると共有可能な基準として使います。"]
    elif item.mode == "compare":
        lines += ["", "同じ場面ならどちらを選びますか？ 選択は下書きにだけ残ります。",
                  "", *[f"- {letter}　{candidates._markdown(answer)}"
                        for letter, answer in zip("AB", item.choices)]]
    for key, label in item.actions().items():
        lines += metadata_button(label, "today_judgment", version + ":" + key)
    return lines


def review_section(service, note, busy, evidence):
    import goalie
    import judgment_review
    import discovery

    def answer(lines, version):
        if not note.region or note.before is None:
            return None
        controls = [line for line in note.header.splitlines() if line.startswith("today_judgment:")]
        if len(controls) != 1:
            return None
        match = re.fullmatch(r"""today_judgment:[ \t]*["']?""" + version + r""":([a-z]+)["']?[ \t]*""", controls[0])
        region = note.body[slice(*note.region)].replace("\r\n", "\n")
        unchanged = region.removesuffix(END_SECTION).rstrip().endswith("\n".join(lines).rstrip())
        if match and unchanged and bounded_text(note.path) == note.before:
            return match[1]

    try:
        # 元の会話を確認した操作の時刻。毎分の描画や取得結果は数えない。
        checked = [datetime.fromisoformat(row["checked_at"]) for row in evidence.get("candidates", {}).values()
                   if isinstance(row, dict) and row.get("coverage_complete") is True
                   and row.get("auto") is not True and fresh_timestamp(row.get("checked_at"), service.now)]
        return judgment_review.daily(service.hub, service.now, busy=busy, answer=answer, display=review_lines,
                                     checked_at=max(checked, default=None))
    except (goalie.Busy, OverflowError, *discovery.SOURCE_ERRORS) as error:
        print(f"vault: 判断の確認を見送ります（{type(error).__name__}）", file=sys.stderr)
        return []
