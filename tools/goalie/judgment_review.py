"""聞き取り候補は前例・学習記録から再構成する。「今日」に出した印だけを判断基準の台帳に残す。"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass
import datetime as dt
import hashlib
import json
import re
from pathlib import Path

import criteria
import discovery
import goalie
import learning
import routines
import today_candidates

MIN_CASES = goalie.PATTERN_DISCOVERY_MIN_COUNT
WINDOW = 90
RECENT = 14
MAX_ROWS = 150  # 比較は直近に限る。全履歴の組合せを毎分作らない
WEEK_LIMIT = 3


def fingerprint(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


@dataclass(frozen=True)
class Review:
    topic: str
    evidence: str
    mode: str
    scene: str
    choices: tuple[str, ...]
    count: int
    reason: str
    refs: list[str]
    priority: int
    last: str
    checked: int = 0
    matched: int = 0

    def version(self, day):
        return fingerprint([day, asdict(self)])

    def actions(self):
        if self.mode == "confirm":
            return {"use": "基準にする", "more": "条件がある", "mute": "今後は聞かない"}
        if self.mode == "compare":
            return {"a": "A", "b": "B", "more": "条件がある", "mute": "今後は聞かない"}
        return {"more": "あとで整理する", "mute": "今後は聞かない"}

    def card(self, action):
        decision = self.choices[1 if action == "b" else 0]
        evidence = f"人の判断 {self.count} 件。聞き取りで「{decision}」を選択。"
        if self.checked:
            evidence += f" 最初の {MIN_CASES} 件からの予測は後続 {self.checked} 件中 {self.matched} 件一致。"
        return {"title": self.scene, "topic": self.scene, "visibility": "public",
                "decision": decision, "条件": f"「{self.scene}」と同じ内容・前提の場合だけ。",
                "例外": "前提が違うか不明なら本人に確認する。", "根拠": evidence,
                "未確認": "別の対象や条件にも適用できるか。"}


def _clean(value, limit):
    return (today_candidates._valid_text(value, limit)
            and not re.search(r'["\x60{}<>\[\]\\]', value))


def _case(rows, *, conflict=False):
    """観察時点で最初の3件に仮説を固定し、後続の選択を学習用に混ぜない。"""
    rows = sorted(rows, key=lambda r: criteria._time(r["at"]))
    last = rows[-1]
    times = [criteria._time(r["at"]) for r in rows]
    if len(rows) < MIN_CASES and not conflict:
        return
    answers = [r["decision"] for r in rows]
    variants = tuple(dict.fromkeys(answers))
    repeated = len(variants) == 1
    scene = last["text"]
    reasons = [r["reason"] for r in rows if r["reason"]]
    corrections = sum(r["hit"] is False for r in rows)
    checked = matched = 0
    if len(rows) > MIN_CASES and len(set(answers[:MIN_CASES])) == 1:
        later = [a for a, t in zip(answers, times) if t > times[MIN_CASES-1]]
        checked, matched = len(later), later.count(answers[0])
    exact = len({(r["text"], r["detail"]) for r in rows}) == 1
    # 説明や但し書きを落として選択肢だけを承認させない。
    simple = all(_clean(a, 48) and (not r["options"] or criteria.choice(r) == a)
                 for r, a in zip(rows, answers))
    if conflict:
        mode, reason = "reflect", "以前の基準に従った提案を見直しました。条件を整理しますか？"
    elif not repeated:
        mode = "compare" if simple and len(variants) == 2 else "reflect"
        reason = "似た場面で判断が分かれました。"
    elif len(set(reasons)) == 1 and len(reasons) >= MIN_CASES:
        mode, reason = "reflect", "同じ理由で修正が続いています。確認する条件を整理しますか？"
    elif exact and simple and not last["detail"] and not reasons and last["kind"] == "question":
        mode, reason = "confirm", f"直近{len(rows)}件で同じ判断でした。"
    else:
        mode, reason = "reflect", f"似た場面で{len(rows)}回、同じ選択をしました。共通の条件を整理しますか？"
    if not _clean(scene, 100):
        return
    priority = (8 * conflict + 5 * (matched < checked) + 3 * (not repeated)
                + min(corrections, 3) + min(len(rows), 6) + (mode != "reflect"))
    key = [criteria.comparison_key(last), rows[0]["text"]]
    if conflict:
        key = ["override", sorted(last["criteria"])]
    refs = [f"{r['work']} {r['id']}" for r in rows]
    return Review(fingerprint(key), fingerprint(rows), mode, scene,
                  variants if mode != "reflect" else (), len(rows), reason, refs, priority,
                  times[-1].isoformat(), checked, matched)


def _learned(ws, now, activity=None):
    """共通の学習台帳は操作の傾向だけを使う。投稿・振り先・ツール名を Vault に転記しない。"""
    labels = {"routing": "依頼の振り先", "tool_selection": "使う道具", "triage": "出来事の優先度"}
    groups = defaultdict(dict)
    for row in learning.load(ws, now):
        if row["evidence"] != "human" or row["outcome"] not in ("corrected", "adopted"):
            continue
        if not now - dt.timedelta(days=WINDOW) <= criteria._time(row["at"]) <= now:
            continue
        if activity is not None:
            activity.append(criteria._time(row["at"]))
        domain = row["domain"]
        key = domain, row["scope"], row["outcome"], row["candidate"], row["corrected_to"]
        groups[key][row["subject"]["id"]] = row
    for key, items in groups.items():
        domain, _, outcome, *_ = key
        if len(items) < MIN_CASES or not learning.enabled(ws, domain):
            continue
        cases = sorted(items.values(), key=lambda r: criteria._time(r["at"]))
        corrected = outcome == "corrected"
        verb = "同じ修正" if corrected else "同じ指定"
        yield Review(fingerprint(key), fingerprint(cases), "reflect", labels[domain], (), len(items),
                     f"{verb}が{len(items)}回ありました。選び方を整理しますか？",
                     list(items), (4 if corrected else 0) + min(len(items), 6), cases[-1]["at"])


def _routines(ws, now):
    """業務係が既に見つけた食い違いを使う。実行結果から人の選好を推測しない。"""
    policy = goalie.load_policy(ws)
    linked = discovery.parse_policy(policy, ws).get("routine_dir") if policy.get("discovery") else None
    for root in dict.fromkeys((ws, linked or ws)):
        path = discovery.work_path(root) / routines.REVIEW
        if not path.is_file() or not discovery.safe_file(root, path, special=True):
            continue
        report = goalie.read_json(path, {})
        for finding in report.get("findings", []):
            if finding.get("kind") != "contradiction":
                continue
            at = dt.datetime.fromtimestamp(finding["first_seen"], now.tzinfo)
            if not now - dt.timedelta(days=WINDOW) <= at <= now:
                continue
            ids = finding["runs"]
            yield Review(fingerprint(["routine", str(root), finding["machine"]]), fingerprint(ids),
                         "reflect", "定型業務の手戻り", (), len(ids),
                         "同じ入力で成功と失敗がありました。作業前の確認事項を整理しますか？",
                         ids, 7, at.isoformat())


def observe(ws, now, activity=None):
    """公開可能で、今も出典の確認できる人の判断だけを候補にする。"""
    history = goalie.comparable_judgments(ws, distinguish_people=True)
    cards = criteria.rows(ws, history)
    if any(r["status"] == "error" for r in cards):
        raise ValueError("読めない判断基準があります")
    ledger = criteria.load_ledger(ws)
    recent = [r for r in history if r["visibility"] == "public" and r["author"]
              and r["author"] not in ("goalie-auto", "policy") and r["text"] and r["decision"]
              and (at := criteria._time(r["at"])) and now - dt.timedelta(days=WINDOW) <= at <= now]
    recent = sorted(recent, key=lambda r: criteria._time(r["at"]))[-MAX_ROWS:]
    if activity is not None:
        activity.extend(criteria._time(r["at"]) for r in recent)
    for card in cards:
        if card["misses"] and card["card"]["visibility"] == "public":
            misses = criteria.overrides(card["id"], ledger[card["id"]], recent)
            if misses and (item := _case(misses, conflict=True)):
                yield item
    # 既に判断基準がある場面では、再度の登録を促さない。
    known = [r["card"]["topic"] for r in cards]
    idf, _ = discovery.semantic_vectors(
        {"kind": "", "summary": text, "locations": []} for text in known + [r["text"] for r in recent])
    groups = defaultdict(list)
    revisions = defaultdict(list)
    for row in recent:
        if row["criteria"] or any(row["text"] == topic or discovery.semantic_similarity(
                row["text"], topic, idf) >= discovery.SEMANTIC_GROUP_THRESHOLD for topic in known):
            continue
        key = row["author"], criteria.comparison_key(row)
        groups[key].append(row)
        if row["hit"] is False and row["reason"]:
            revisions[key, row["reason"]].append(row)
    for key, cases in revisions.items():
        # 場面が違っても同じ指摘が続く。指摘の本文はノートに転記しない。
        if len(cases) >= MIN_CASES and len({row["text"] for row in cases}) > 1:
            yield Review(fingerprint(key), fingerprint(cases), "reflect", "繰り返している修正", (),
                         len(cases), f"別の案件で同じ理由の差し戻しが{len(cases)}回ありました。確認点を整理しますか？",
                         [f"{r['work']} {r['id']}" for r in cases], 7,
                         cases[-1]["at"])
    for group in groups.values():
        for cluster in goalie.judgment_clusters(group, same_answer=False):
            if item := _case(cluster):
                yield item
    yield from _learned(ws, now, activity)
    yield from _routines(ws, now)


def _history(document):
    history = document.get("questions", {})
    if not isinstance(history, dict):
        raise ValueError("聞き取り履歴を読めません")
    for day, entry in history.items():
        dt.date.fromisoformat(day)
        if (not isinstance(entry, dict) or entry.get("answer") not in ("", "more", "mute", "use", "a", "b")
                or not all(re.fullmatch("[a-f0-9]{64}", entry.get(k, "")) for k in ("topic", "evidence", "version"))):
            raise ValueError("聞き取り履歴を読めません")
    return history


def ranked(ws, now, history, activity=None):
    latest = {r["topic"]: r for _, r in sorted(history.items())}

    def rank(item):
        old = latest.get(item.topic, {})
        return old.get("answer") == "more", item.priority, criteria._time(item.last)
    return sorted(observe(ws, now, activity), key=rank, reverse=True)


def inspect(ws, limit, as_json):
    """明示的な聞き取り。表示の枠を消費しない。"""
    history = _history(criteria.ledger_document(ws))
    answers = {r["topic"]: r["answer"] for _, r in sorted(history.items())}
    rows = []
    if learning.enabled(ws, "criteria") and criteria.config(goalie.load_policy(ws))[0]:
        now = dt.datetime.fromtimestamp(goalie.now_ts(), dt.timezone.utc)
        for item in ranked(ws, now, history):
            if answers.get(item.topic) != "mute":
                rows.append(dict(asdict(item), answer=answers.get(item.topic, "")))
    if as_json:
        print(json.dumps(rows[:limit], ensure_ascii=False, indent=2))
    else:
        for row in rows[:limit]:
            prefix = "条件を確認する予定 " if row["answer"] == "more" else ""
            print(f"{prefix}{row['scene']}（{row['count']} 件） {row['reason']}")
            if row["checked"]:
                print(f"  後続の判断との一致: {row['matched']}/{row['checked']} 件")
    return 0


def choose(items, history, day):
    """表示中の一問はその日だけ固定。根拠が変われば取り下げ、別の一問に差し替えない。"""
    today = day.isoformat()
    if entry := history.get(today):
        if not entry["answer"]:
            return next((item for item in items if item.version(today) == entry["version"]), None)
        return None
    for item in items:
        if (day - criteria._time(item.last).date()).days > RECENT:
            continue
        if any(old["topic"] == item.topic and (
                old["answer"] in ("mute", "more") or old["evidence"] == item.evidence
                or (day - dt.date.fromisoformat(d)).days < RECENT) for d, old in history.items()):
            continue
        return item


def _answer(ws, document, item, action, now):
    """ノート由来の本文・ID ではなく、履歴から再計算した内容だけを登録。"""
    if action in ("use", "a", "b"):
        card = item.card(action)
        ident = "jc-" + criteria.digest(card)[:12]
        if criteria.card_path(ws, ident).exists() or ident in document["cards"]:
            return
        criteria.add(ws, criteria.render(card, ident, "hypothesis"))
        if action == "use":
            criteria.decide(ws, ident, "approved", "今日で基準にするを選択", "Obsidian", now.isoformat())
            document = criteria.ledger_document(ws)
    document["questions"][now.date().isoformat()]["answer"] = action
    document["questions"][now.date().isoformat()]["answered_at"] = now.isoformat()
    criteria.save_ledger(ws, document)


def daily(ws: Path, now, *, busy, answer, display, checked_at=None):
    """「今日」の同期から呼ぶ。カードと質問への回答は criteria のロックで直列化する。"""
    if not goalie.is_workspace(ws) or not learning.enabled(ws, "criteria"):
        return []
    policy = goalie.load_policy(ws)
    enabled, limit = criteria.config(policy)
    per_day = (policy.get("delegation") or {}).get("criteria", {}).get("questions_per_day", 1)
    if not enabled or not limit or type(per_day) is not int or per_day != 1:
        return []
    now = now.astimezone()
    day = now.date().isoformat()
    quiet = goalie.in_quiet(policy.get("quiet_hours"), now.timestamp())
    with goalie.locked(ws, wait=0, name="criteria.lock"):
        document = criteria.ledger_document(ws)
        history = _history(document)
        entry = history.get(day)
        if entry and entry["answer"]:
            return []
        if not entry and (busy or quiet or goalie.job_busy(ws)
                          or sum((now.date() - dt.date.fromisoformat(d)).days < 7 for d in history) >= WEEK_LIMIT):
            return []
        # 空振りの直後に毎分全履歴を読み直さない。表示中の出典とボタンは毎回照合する。
        previous = criteria._time(document.get("reviewed_at"))
        if not entry and previous and dt.timedelta() <= now - previous < dt.timedelta(minutes=15):
            return []
        # 日付が進んでも、最後の出題以降に人が操作していなければ新しい枠を使わない。
        # 出題済みの問いは引き続き同日の回答を受け付ける。
        activity = []
        items = ranked(ws, now, history, activity)
        item = choose(items, history, now.date())
        if not entry and item:
            last_day = max(history, default=None)
            last = history.get(last_day, {})
            issued = criteria._time(last.get("issued_at"))
            if last_day and issued is None:
                issued = dt.datetime.combine(dt.date.fromisoformat(last_day), dt.time.max).astimezone()
            activity.extend([criteria._time(last.get("answered_at")), checked_at])
            if not any(at and at <= now and (not issued or at > issued) for at in activity):
                item = None
        if not item:
            if not entry:
                document["reviewed_at"] = now.isoformat()
                criteria.save_ledger(ws, document)
            return []
        version = item.version(day)
        lines = display(item, version)
        if not entry:
            document.pop("reviewed_at", None)
            document.setdefault("questions", {})[day] = {
                "topic": item.topic, "evidence": item.evidence, "version": version, "issued_at": now.isoformat(), "answer": ""}
            criteria.save_ledger(ws, document)
        elif action := answer(lines, version):
            if action not in item.actions():
                return lines
            _answer(ws, document, item, action, now)
            return []
        return lines
