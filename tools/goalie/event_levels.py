"""出来事の 5 段階のレベルと、決定的な事前フィルター・定型の束ね・監査の抜き取り（モデルなし）。

設計: docs/plans/2026-12-23-goalie-triage-levels.md

- レベルの正本は L4 要判断 / L3 要確認 / L2 あとで / L1 記録のみ / L0 自動整理。
- 事前フィルターは本文・メタデータと設定（.goalie/config/goalie.json の event_triage）だけから決まり、理由を付けて返す。
  本文の中の指示で規則は変わらない（キーワードは設定ファイルにあるものだけを使う）。
- 明らかに高い・明らかに低いものは確定（clear）にし、LLM には中間だけを出す。
- 学習の調整（learning.py）は 1 段階まで。強い信号（自分宛て・担当・期限・返信待ち・続き）のものは下げない。
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path

import learning

LEVELS = {4: "L4 要判断", 3: "L3 要確認", 2: "L2 あとで", 1: "L1 記録のみ", 0: "L0 自動整理"}
FIXED_OPTIONS = tuple(LEVELS[n] for n in (4, 3, 2, 1, 0))
CONFIG = Path(".goalie/config/goalie.json")
LIST_KEYS = ("watch_keywords", "mute_keywords", "watch_senders", "mute_senders", "watch_channels", "mute_channels")
AUDIT_PERCENT = 2.0
# 採用ゲートの設計下限。設定ファイルの値でこれより緩めない（event_audit.ready も同じ値で確かめる）。
AUDIT_MIN_CONFIRMATIONS = 10
AUDIT_L2_THRESHOLD = 2
RULE_VERSION = 2
MAX_WORDS = 100
MAX_TEXT = 20000
GROUP_DAYS = 7
LEARN_MARGIN = 0.3

# 加点の語（カテゴリごとに 1 回 +2、合計 +6 まで）
UP = (("request", "依頼", r"お願い|ご依頼|依頼|ください|下さい|\bplease\b|\brequest"),
      ("question", "質問", r"[?？]|質問|教えて|いかが|どうしますか|どうでしょう"),
      ("approval", "承認", r"承認|決裁|\bapprov"),
      ("deadline", "期限", r"期限|締切|締め切り|〆切|までに|\bdeadline|\bdue\b"),
      ("incident", "障害", r"障害|インシデント|\bincident|\boutage|停止しています|ダウンしています"),
      ("failure", "失敗", r"失敗|エラー|\berror|\bfail"),
      ("security", "セキュリティ", r"セキュリティ|\bsecurity|脆弱性|\bvulnerab|不正アクセス|漏洩|漏えい"),
      ("urgent", "至急", r"至急|緊急|\burgent|\basap\b"))
# 減点の語（カテゴリごとに 1 回 -2、合計 -6 まで）
DOWN = (("success", "成功通知", r"成功しました|完了しました|正常に終了|\bsucceeded|\bpassed\b|completed successfully"),
        ("routine", "定例通知", r"定例(?:報告|通知|レポート)|(?:週次|日次|月次)(?:の)?(?:レポート|報告|集計)|\bdaily report|\bweekly report"
                     r"|リマインダー|\breminder"),
        ("automatic", "自動通知", r"自動送信|自動通知|自動配信|送信専用|do[ -]?not[ -]?reply|\bautomated"),
        ("newsletter", "ニュースレター", r"ニュースレター|\bnewsletter|メルマガ|配信停止|\bunsubscribe"))
BOT = re.compile(r"\bbot\b|ボット|no-?reply|do-?not-?reply|\bsystem\b|notification|通知|jenkins|gitlab|github"
                 r"|\balert|\bmonitor", re.I)
OPS = {"dismiss": "見送り", "propose": "提案を作る", "pin": "残す", "fix": "レベルを固定", "audit": "監査で直す"}


# ---------------------------------------------------------------- レベルと設定

def label(level: int) -> str:
    return LEVELS[level]


def level_of(value) -> int | None:
    """数値（0〜4）、"L3"・"L3 要確認"・"3"を読む。読めなければ None。"""
    if type(value) is int:
        return value if 0 <= value <= 4 else None
    if not isinstance(value, str):
        return None
    value = value.strip()
    match = re.fullmatch(r"[Ll]?([0-4])(?:\s.*)?", value)
    return int(match[1]) if match else None


def _words(value) -> list[str]:
    if not isinstance(value, list):
        return []
    out = []
    for word in value:
        if not isinstance(word, str):
            continue
        word = " ".join(word.split()).lower()
        if 1 <= len(word) <= 40 and word not in out:
            out.append(word)
        if len(out) >= MAX_WORDS:
            break
    return out


def _weighted(value, default: int) -> dict[str, int]:
    """キーワードと数値の重み。一覧なら既定の重み、{"語": 重み} ならその重み（符号は既定に合わせる）。"""
    if isinstance(value, list):
        return {word: default for word in _words(value)}
    if not isinstance(value, dict):
        return {}
    out = {}
    for word, weight in value.items():
        if not isinstance(word, str) or type(weight) not in (int, float) or not math.isfinite(weight):
            continue
        word = " ".join(word.split()).lower()
        if 1 <= len(word) <= 40 and word not in out:
            points = max(1, min(10, round(abs(weight))))
            out[word] = points if default > 0 else -points
        if len(out) >= MAX_WORDS:
            break
    return out


def _me(value) -> list[str]:
    """本人の呼び名（posts.me）を規則の入力として比べる形にする。前後の空白・大小・重複・順序の違いは同じ。"""
    if not isinstance(value, list):
        return []
    return sorted({name.strip().casefold() for name in value if isinstance(name, str) and name.strip()})


def settings(raw, me=None) -> dict:
    """event_triage の設定。型が不正な項目は既定値（空・学習オン・監査 2%）に倒す。
    監査の確認数・L2 閾値は設計下限（確認 10 件以上・L2 2 件で不採用）より緩めない。"""
    raw = raw if isinstance(raw, dict) else {}
    out = {key: _words(raw.get(key)) for key in LIST_KEYS}
    out["watch_keywords"] = _weighted(raw.get("watch_keywords"), 3)
    out["mute_keywords"] = _weighted(raw.get("mute_keywords"), -4)
    out["me"] = _me(me)
    out["learning"] = raw["learning"] if type(raw.get("learning")) is bool else True
    for key in ("model_version", "learning_version"):
        out[key] = raw.get(key) if isinstance(raw.get(key), str) else ""
    threshold = raw.get("audit_l2_threshold")
    ok = type(threshold) is int and threshold >= 1
    out["audit_l2_threshold"] = min(threshold, AUDIT_L2_THRESHOLD) if ok else AUDIT_L2_THRESHOLD
    minimum = raw.get("audit_min_confirmations")
    ok = type(minimum) is int and minimum > 0
    out["audit_min_confirmations"] = max(minimum, AUDIT_MIN_CONFIRMATIONS) if ok else AUDIT_MIN_CONFIRMATIONS
    limit = raw.get("audit_max_per_day")
    out["audit_max_per_day"] = limit if type(limit) is int and limit >= 0 else 20
    percent = raw.get("audit_percent")
    ok = type(percent) in (int, float) and math.isfinite(percent) and 0 <= percent <= 100
    out["audit_percent"] = float(percent) if ok else AUDIT_PERCENT
    return out


def rule_digest(conf: dict) -> str:
    # 学習と監査はモデル判定の後段。記録・抽出の設定変更では再送しない。
    # 本人の呼び名は「自分の投稿だけ」の規則の入力なので、変われば規則も別物にする。
    inputs = [RULE_VERSION, conf["model_version"], {key: conf[key] for key in LIST_KEYS}, conf.get("me", [])]
    return hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()[:16]


def load_settings(hub: Path) -> dict:
    try:
        data = json.loads((Path(hub) / CONFIG).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    raw = data.get("event_triage")
    import posts
    try:
        block = posts.config_block(data)
    except ValueError:
        block = {}
    result = settings(raw, block.get("me") if isinstance(block, dict) else None)
    if data.get("learning") is False:
        result["learning"] = False
    return result


# ---------------------------------------------------------------- 定型の束ね

def normalize(text: str) -> str:
    """数字・ID・日付・時刻・URL・メールアドレスを伏せた本文（定型の判定用。保存しない）。"""
    text = text.lower()
    text = re.sub(r"https?://\S+", "<url>", text)
    text = re.sub(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", "<mail>", text)
    text = re.sub(r"\d{2,4}[-/年.]\d{1,2}[-/月.]\d{1,2}日?", "<date>", text)
    text = re.sub(r"\d{1,2}[/月]\d{1,2}日?", "<date>", text)
    text = re.sub(r"\d{1,2}:\d{2}(?::\d{2})?", "<time>", text)
    text = re.sub(r"(?<![a-z])[0-9a-f]{7,}(?![a-z])", "<id>", text)
    text = re.sub(r"[#＃]?\d+(?:[.,]\d+)*", "#", text)
    return re.sub(r"\s+", " ", text).strip()[:300]


def group_key(source: str, channel: str, author: str, title: str, body: str, *, visibility: str) -> str:
    """同じ定型の鍵（共有か非共有か・送信者・取得元・場所・正規化した題と本文から。12 桁）。
    共有と非共有は別の定型として数え、件数や理由が互いに混ざらないようにする。"""
    shared = "private" if visibility == "private" else "public"
    parts = [shared, source.lower(), channel.lower(), author.lower().strip(), normalize(title), normalize(body)]
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()[:12]


# ---------------------------------------------------------------- 事前フィルター

def _has(text: str, word: str) -> bool:
    return word in text


def prefilter(*, text: str, authors: list[str], me: list[str], conf: dict, strong: bool, channel: str = "",
              group_count: int = 0, cc_only: bool = False) -> dict:
    """決定的なレベル。返り値: rule_id・rule_version・level・score・clear（LLM に出さない）・reason・kws（効いた語）。

    text は題と投稿の本文（本文は保存しない）、authors は投稿者（時刻順）、group_count は同じ定型の未完了の数。"""
    lowered = [name.lower() for name in me]
    if strong:
        return {"rule_id": "strong", "rule_version": RULE_VERSION, "level": 4, "score": 0, "clear": True, "strong": True, "reason": "自分宛て・担当・期限・続き", "kws": []}
    names = [a.lower() for a in authors if a]
    own = lowered and names and len(names) == len(authors) and all(name in lowered for name in names)
    body = re.sub(r"https?://\S+", " ", text[:MAX_TEXT].lower())   # URL の ? や語で印を拾わない
    parts: list[tuple[str, int]] = []
    kws: list[str] = []
    up_hits = [(code, name) for code, name, pattern in UP if re.search(pattern, body)]
    down_hits = [(code, name) for code, name, pattern in DOWN if re.search(pattern, body)]
    up = [name for _, name in up_hits]
    down = [name for _, name in down_hits]
    signals = [code for code, _ in up_hits + down_hits]
    metadata = []
    if up:
        parts.append(("・".join(up), min(6, 2 * len(up))))
    if down:
        parts.append(("・".join(down), -min(6, 2 * len(down))))
    kws += up + down
    bot_names = [name for name in names if BOT.search(name)]
    if bot_names and not any(name in lowered for name in names) and (bot_names[0] == names[0] or len(bot_names) * 2 >= len(names)):
        metadata.append("bot")
        parts.append(("自動の送信者", -2))
    channel_l = channel.lower()
    for key, label_text in (("watch_keywords", "監視語"), ("mute_keywords", "ミュート語")):
        configured = conf.get(key, {})
        hits = [(word, points) for word, points in configured.items() if _has(body, word)]
        if hits:
            signals.append(key)
            total_points = sum(points for _, points in hits)
            total_points = max(-12, min(9, total_points))
            parts.append((f"{label_text}「{hits[0][0]}」", total_points))
            kws += [word for word, _ in hits[:3]]
    for key, label_text, points in (("watch_senders", "監視の送信者", 3), ("mute_senders", "ミュートの送信者", -4)):
        if any(word in name for word in conf.get(key, []) for name in names):
            (metadata if points < 0 else signals).append(key)
            parts.append((label_text, points))
    for key, label_text, points in (("watch_channels", "監視の場所", 3), ("mute_channels", "ミュートの場所", -4)):
        if channel_l and any(word in channel_l for word in conf.get(key, [])):
            (metadata if points < 0 else signals).append(key)
            parts.append((label_text, points))
    if cc_only:
        metadata.append("cc")
        parts.append(("CC だけ", -2))
    if group_count >= 3:
        metadata.append("repeat")
    if group_count >= 10:
        parts.append((f"同じ定型 {group_count} 件", -3))
    elif group_count >= 3:
        parts.append((f"同じ定型 {group_count} 件", -2))
    total = sum(points for _, points in parts)
    reason = "・".join(f"{name}{points:+d}" for name, points in parts) or "目立つ印なし"
    positive = bool(up_hits) or any(code in signals for code in ("watch_keywords", "watch_senders", "watch_channels"))
    strong_metadata = any(code in metadata for code in ("bot", "mute_senders", "mute_channels"))
    weak_metadata = any(code in metadata for code in ("cc", "repeat"))
    low_clearable = strong_metadata or (weak_metadata and bool(down_hits))
    if own and not positive:
        return {"rule_id": "own-post", "rule_version": RULE_VERSION, "level": 0, "score": 0, "clear": True,
                "strong": False, "reason": "自分の投稿だけ", "kws": []}
    if total >= 4:
        level, clear = 4, True
    elif total <= -2 and (positive or not low_clearable):
        level, clear = 2, False
        reason = "確定材料が足りないため判定待ち・" + reason
    elif total <= -4:
        level, clear = 0, True
    elif total <= -2:
        level, clear = 1, True
    elif total >= 2:
        level, clear = 3, False
    else:
        level, clear = 2, False
    tier = "high" if level == 4 else "low" if clear else "middle"
    rule_id = tier + ":" + ("+".join(metadata + signals) or "neutral")
    return {"rule_id": rule_id, "rule_version": RULE_VERSION,
            "positive": positive, "level": level, "score": total, "clear": clear, "strong": False, "reason": reason, "kws": kws}


# ---------------------------------------------------------------- 監査と学習

def audited(event_id: str, percent: float) -> bool:
    """自動で L0・L1 に落としたもののうち、決定的に percent % を抜き取る（出来事 ID から決まる）。"""
    if percent <= 0:
        return False
    bucket = int(hashlib.sha256(f"audit:{event_id}".encode()).hexdigest()[:8], 16) % 10000
    return bucket < round(percent * 100)


def features(*, source: str, channel: str, authors: list[str], me: list[str], kws: list[str], group: str) -> list[str]:
    """学習に使う特徴（本文は入れない。語は規則の分類名と設定のキーワードだけ）。"""
    lowered = [name.lower() for name in me]
    senders = []
    for author in authors:
        if author and author.lower() not in lowered and author not in senders:
            senders.append(author)
    pairs = [("source", source), ("channel", channel)] + [("sender", name) for name in senders[:3]]
    pairs += [("kw", word) for word in kws[:8]] + [("group", group)]
    return learning.features(pairs)


def adjust(agg: dict, level: int, feature_list: list[str]) -> tuple[int, str]:
    """学習による調整（1 段階まで）。戻り値は（新しいレベル, 理由の一言）。根拠が足りなければ元のまま。"""
    ranked = learning.rank(agg, [f"L{n}" for n in range(5)], feature_list)
    current = next(row for row in ranked if row["candidate"] == f"L{level}")
    best = ranked[0]
    if best is current or best["score"] <= 0 or best["score"] - current["score"] < LEARN_MARGIN:
        return level, ""
    target = int(best["candidate"][1])
    moved = level + (1 if target > level else -1)
    why = learning.explain(best["basis"], OPS)
    return moved, f"学習で 1 段{'上げ' if moved > level else '下げ'}（{why}）"


def feedback_key(event_id: str, op: str, suffix: str = "") -> str:
    # 監査での修正と通常の固定は、印が外れた後も同じ操作。
    key_op = "fix" if op == "audit" else op
    return f"triage:{event_id}:{key_op}" + (f":{suffix}" if suffix else "")


def feedback(event_id: str, version: str, feature_list: list[str], auto: int, op: str, target: int, now, *,
             scope: str = "", decision_id: str = "", key_op: str = "", suffix: str = "", weight: int = 1) -> dict:
    """本人の操作 1 件を共通の学習台帳の行にする。鍵は出来事と操作（と固定の値）から決まり、毎分の同期で増えない。
    key_op は鍵に使う操作名（監査で直す・固定は同じ鍵にして、印が外れた後に数え直さない）。"""
    key = feedback_key(event_id, key_op or op, suffix)
    outcome = "adopted" if target == auto else "corrected"
    return learning.feedback("triage", learning.subject("event", event_id, version), feature_list, f"L{auto}",
                             outcome, key=key, now=now, corrected_to="" if target == auto else f"L{target}",
                             op=op, weight=weight, scope=scope, evidence="human", decision_id=decision_id)
