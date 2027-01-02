"""goalie の共通の学習台帳。本人の操作と実行の結果から、影判定用のスコアを計算する。

設計: docs/plans/2026-12-23-goalie-triage-levels.md

ドメインモデル（どのドメインでも同じ形）:
  - domain     何を学ぶか（triage = 出来事のレベル、tool_selection = ツールの選択、routing = 振り先）
  - scope      学習が効く範囲（取得元または振り先。旧行は空）
  - evidence   本人操作 human / 実行結果 execution。実行成功だけでは選択の適否は分からない
  - subject    何についての記録か（event / job / request の参照。ID・版・試行）
  - features   名前空間付きの短い特徴（sender:田中、source:teams、group:3fa2…、target:dev など）。本文そのものは入れない
  - candidate  候補（L0〜L4、または種類・完全名・版）
  - decision   予測（候補・スコア・根拠・判定者・時刻）。呼び出し側がノートや表示に使う。台帳には書かない
  - feedback   結果（採用・却下・修正・成功・失敗・証拠なし・不明・試運転）。台帳に 1 行ずつ追記する
  - key        冪等性の鍵（同じ同期・同じ job の試行・同じ操作を二重に数えない）
  - aggregate  domain × scope × candidate × feature の正負・件数・環境側の失敗件数（減衰つき）。台帳から毎回作り直す

学習は権限を広げない。候補の絞り込み（目録・permission・規則・強い信号）は呼び出し側が先に行い、
Phase 1 では表示や順位に学習を適用しない。調整量には上限がある（cap）。
"""
from __future__ import annotations

import datetime as dt
import json
import math
import re
import sys
from pathlib import Path

import layout

# ツールの順位変更は引き続き無効。出来事一覧の採用は規則版ごとに event_audit で管理する。
APPLY_AUTOMATION = False

LEDGER = Path(".goalie/learning.jsonl")
CONFIG = Path(".goalie/config/goalie.json")
DOMAINS = ("triage", "tool_selection", "routing")
# 結果 → 候補への符号。corrected は元の候補に負、修正先（corrected_to）に正。
# unknown と trial は正負に数えない。起動失敗（op=dispatch_failure）だけ env 件数として残す。
OUTCOMES = {"adopted": 1, "success": 1, "rejected": -1, "failure": -1, "no_evidence": -1, "corrected": -1,
            "unknown": 0, "trial": 0}
MAX_FEATURES = 24
MAX_VALUE = 40
MAX_LINES = 50000          # 読む行数の上限（新しい方から）
MAX_AGE_DAYS = 365
HALF_LIFE_DAYS = 60        # 減衰の半減期
MIN_SAMPLES = 3            # これより少ない特徴は効かせない
CAP = 1.0                  # 1 回の調整量の上限（スコアの単位）
MAX_WEIGHT = 3
NAMESPACE = re.compile(r"[a-z][a-z_]{0,19}")
CANDIDATE = re.compile(r"[\w./:-]{1,120}")
KEY = re.compile(r"[\w.:/#@-]{1,200}")
OP = re.compile(r"[a-z_]{1,20}")
LABELS = {"sender": "送信者", "source": "取得元", "channel": "場所", "kw": "語", "group": "定型",
          "target": "振り先", "trigger": "トリガー語句", "shape": "依頼の形", "correction": "言い直し",
          "origin": "指示の出所"}


def _stamp(now: dt.datetime) -> str:
    return now.isoformat(timespec="seconds")


def _parse(value) -> dt.datetime | None:
    try:
        moment = dt.datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else None


# ---------------------------------------------------------------- 特徴・対象・予測

def feature(namespace: str, value) -> str | None:
    """1 つの特徴（"名前空間:値"）。値は 1 行・小文字・40 字まで。不正なら None。"""
    if not isinstance(namespace, str) or not NAMESPACE.fullmatch(namespace) or not isinstance(value, str):
        return None
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return None
    value = re.sub(r"[\x00-\x1f\x7f]", " ", value)
    value = re.sub(r"\s+", " ", value).strip().lower()[:MAX_VALUE].strip()
    return f"{namespace}:{value}" if value else None


def features(pairs) -> list[str]:
    """(名前空間, 値) の並びから、重複と不正値を捨てた特徴の一覧（最大 MAX_FEATURES 件、出てきた順）。"""
    out = []
    for pair in pairs:
        if not isinstance(pair, (tuple, list)) or len(pair) != 2:
            continue
        name = feature(*pair)
        if name and name not in out:
            out.append(name)
        if len(out) >= MAX_FEATURES:
            break
    return out


def _clean_features(values) -> list[str]:
    if not isinstance(values, list):
        return []
    out = []
    for value in values:
        if not isinstance(value, str) or ":" not in value:
            continue
        name = feature(*value.split(":", 1))
        if name and name not in out:
            out.append(name)
    return out[:MAX_FEATURES]


def subject(kind: str, ident: str, version: str = "", attempt: int | None = None) -> dict:
    out = {"type": str(kind)[:20], "id": str(ident)[:120]}
    if version:
        out["version"] = str(version)[:64]
    if type(attempt) is int:
        out["attempt"] = attempt
    return out


def decision(domain: str, subject_ref: dict, candidate: str, score: float, basis: list, by: str,
             now: dt.datetime) -> dict:
    """予測の形（ノートや表示に使う）。台帳には書かない。"""
    return {"domain": domain, "subject": subject_ref, "candidate": candidate, "score": round(float(score), 3),
            "basis": list(basis), "by": by, "at": _stamp(now)}


# ---------------------------------------------------------------- 台帳

def feedback(domain: str, subject_ref: dict, feature_list: list[str], candidate: str, outcome: str, *,
             key: str, now: dt.datetime, scope: str = "", evidence: str = "", decision_id: str = "",
             corrected_to: str = "", op: str = "", weight: int = 1) -> dict:
    """台帳に書く 1 行。不正なら ValueError。"""
    if domain not in DOMAINS:
        raise ValueError(f"domain が不正です: {domain}")
    if outcome not in OUTCOMES:
        raise ValueError(f"outcome が不正です: {outcome}")
    if not isinstance(candidate, str) or not CANDIDATE.fullmatch(candidate):
        raise ValueError("candidate が不正です")
    if corrected_to and (not CANDIDATE.fullmatch(corrected_to) or outcome != "corrected"):
        raise ValueError("corrected_to が不正です")
    if not isinstance(key, str) or not KEY.fullmatch(key):
        raise ValueError("key が不正です")
    if op and not OP.fullmatch(op):
        raise ValueError("op が不正です")
    ref = subject_ref if isinstance(subject_ref, dict) else {}
    ref = {k: (ref[k] if k == "attempt" else str(ref[k])[:120]) for k in ("type", "id", "version", "attempt")
           if k in ref and (type(ref[k]) is int if k == "attempt" else isinstance(ref[k], str))}
    row = {"v": 1, "key": key, "domain": domain, "subject": ref, "features": _clean_features(feature_list),
           "candidate": candidate, "outcome": outcome, "at": _stamp(now),
           "weight": max(1, min(MAX_WEIGHT, int(weight)))}
    if not isinstance(scope, str) or evidence not in ("", "human", "execution"):
        raise ValueError("scope または evidence が不正です")
    row.update(scope=scope, evidence=evidence)
    if decision_id:
        if not isinstance(decision_id, str) or not KEY.fullmatch(decision_id):
            raise ValueError("decision_id が不正です")
        row["decision_id"] = decision_id
    if corrected_to:
        row["corrected_to"] = corrected_to
    if op:
        row["op"] = op
    return row


def _valid(row) -> dict | None:
    if not isinstance(row, dict) or type(row.get("v")) is not int or row["v"] != 1:
        return None
    ref = row.get("subject")
    now = _parse(row.get("at"))
    weight = row.get("weight", 1)
    if (not isinstance(ref, dict) or not all(isinstance(ref.get(k), str) and ref[k] for k in ("type", "id"))
            or not now or type(weight) is not int or not 1 <= weight <= MAX_WEIGHT
            or not isinstance(row.get("features"), list)):
        return None
    try:
        clean = feedback(row.get("domain"), ref, row["features"], row.get("candidate"), row.get("outcome"),
                         key=row.get("key"), scope=row.get("scope", ""), evidence=row.get("evidence", ""),
                         decision_id=row.get("decision_id", ""), now=now, corrected_to=row.get("corrected_to", ""),
                         op=row.get("op", ""), weight=weight)
    except (ValueError, TypeError):
        return None
    if clean["domain"] == "tool_selection" and isinstance(row.get("qualified_name"), str):
        clean["qualified_name"] = row["qualified_name"]
    return clean if clean["subject"] == ref and clean["features"] == row["features"] else None


def load(hub: Path, now: dt.datetime | None = None) -> list[dict]:
    """台帳を読む。壊れた行・不正な行・重複した鍵（先に書いた方を残す）・古すぎる行は捨てる。読めなければ空。"""
    path = layout.at(hub, LEDGER)
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-MAX_LINES:]
    except OSError:
        return []
    horizon = (now or dt.datetime.now().astimezone()) - dt.timedelta(days=MAX_AGE_DAYS)
    return [row for row in _first_rows(lines).values() if _parse(row["at"]) >= horizon]


def _first_rows(lines, wanted=None):
    rows = {}
    for line in lines:
        try:
            row = _valid(json.loads(line))
        except (ValueError, RecursionError):
            continue
        if row is not None and (wanted is None or row["key"] in wanted):
            rows.setdefault(row["key"], row)
    return rows


def record(hub: Path, rows: list[dict], *, confirmed: set[str] | None = None) -> int:
    """排他中に追記し、load で内容まで確認できた新規行数を返す。再試行の時刻差は許す。"""
    import runner
    wanted = {}
    for raw in rows:
        if row := _valid(raw):
            wanted.setdefault(row["key"], row)
    if not wanted:
        return 0
    path = layout.at(hub, LEDGER)
    try:
        with runner.result_export_lock(path.with_suffix(".jsonl.lock"), blocking=True):
            data = path.read_bytes() if path.exists() else b""
            # 集計期間外の操作も二重に追記しない。破損行の鍵は予約しない。
            known = _first_rows(data.decode("utf-8", errors="replace").splitlines(), wanted)
            fresh = [row for key, row in wanted.items() if key not in known]
            if fresh:
                with path.open("ab") as stream:
                    if data and not data.endswith(b"\n"):
                        stream.write(b"\n")
                    for row in fresh:
                        stream.write((json.dumps(row, sort_keys=True) + "\n").encode("ascii"))
            verified = set()
            for row in load(hub):
                key = row["key"]
                if key in wanted and row == dict(wanted[key], at=row["at"]):
                    verified.add(key)
            if confirmed is not None:
                confirmed.update(verified)
            return len(verified - known.keys())
    except OSError as exc:
        print(f"learning: 学習台帳に書けません: {exc}", file=sys.stderr)
        return 0


def enabled(hub: Path, domain: str) -> bool:
    """.goalie/config/goalie.json の learning: false で全ドメインを止める。triage は event_triage.learning でも止まる。"""
    try:
        data = json.loads((Path(hub) / CONFIG).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return True
    if not isinstance(data, dict):
        return True
    if data.get("learning") is False:
        return False
    if domain == "triage":
        triage = data.get("event_triage")
        return not (isinstance(triage, dict) and triage.get("learning") is False)
    return True


# ---------------------------------------------------------------- 集計と順位

def aggregate(rows: list[dict], domain: str, now: dt.datetime, half_life: float = HALF_LIFE_DAYS, *,
              scope: str = "") -> dict:
    """candidate → feature → {pos, neg, n, ops, env}。pos・neg は重みと減衰を掛けた量、n は件数、ops は操作ごとの件数、env は起動失敗の件数。"""
    out: dict = {}
    latest = {}
    env_rows = []
    env_keys = set()
    for row in rows:
        if row["domain"] != domain or row.get("scope", "") != scope:
            continue
        sign = OUTCOMES[row["outcome"]]
        ref = row["subject"]
        if sign == 0:
            if row.get("outcome") == "unknown" and row.get("op") == "dispatch_failure" and ref.get("id"):
                key = row.get("key")
                if not key or key not in env_keys:
                    if key:
                        env_keys.add(key)
                    env_rows.append(row)
            continue
        if not ref.get("id"):
            continue
        # 追記順で最新の一票。出来事は明示固定を優先し、job は別のツールの結果も残す。
        key = (ref.get("type"), ref["id"], row["candidate"] if domain == "tool_selection" else "")
        prior = latest.get(key, {})
        if row.get("op") not in ("fix", "audit") and prior.get("op") in ("fix", "audit"):
            continue
        # 人の採用（明示の use: や --to）は、同じ job の後から来た実行結果で上書きしない。
        if row.get("evidence") == "execution" and prior.get("evidence") == "human":
            continue
        latest[key] = row
    for row in latest.values():
        sign = OUTCOMES[row["outcome"]]
        age = max(0.0, (now - _parse(row["at"])).total_seconds() / 86400)
        weight = row["weight"] * (0.5 if row.get("evidence") == "execution" else 1.0) * math.pow(0.5, age / half_life)   # 実行成功は選択の適否より弱い証拠
        targets = [(row["candidate"], "pos" if sign > 0 else "neg")]
        if row.get("corrected_to"):
            targets.append((row["corrected_to"], "pos"))
        for candidate, side in targets:
            table = out.setdefault(candidate, {})
            for name in row["features"]:
                stats = table.setdefault(name, {"pos": 0.0, "neg": 0.0, "n": 0, "ops": {}, "env": 0})
                stats[side] += weight
                stats["n"] += 1
                op = row.get("op") or row["outcome"]
                stats["ops"][op] = stats["ops"].get(op, 0) + 1
    for row in env_rows:
        table = out.setdefault(row["candidate"], {})
        for name in row["features"]:
            stats = table.setdefault(name, {"pos": 0.0, "neg": 0.0, "n": 0, "ops": {}, "env": 0})
            stats["env"] += 1
    return out


def score(agg: dict, candidate: str | None, feature_list: list[str], *, min_samples: int = MIN_SAMPLES,
          cap: float = CAP) -> tuple[float | None, list[dict]]:
    """候補の学習スコア（-cap〜cap）と根拠（効いた特徴、強い順に 3 件）。件数が min_samples 未満の特徴は効かせない。"""
    if candidate is None:  # 版不明は未評価。実績の相殺による 0 点と区別する。
        return None, []
    table = agg.get(candidate, {})
    total, basis = 0.0, []
    for name in feature_list:
        stats = table.get(name)
        if not stats or stats["n"] < min_samples:
            continue
        net = (stats["pos"] - stats["neg"]) / (stats["pos"] + stats["neg"] + 1.0)
        confidence = stats["n"] / (stats["n"] + min_samples)
        part = net * confidence
        if abs(part) < 1e-9:
            continue
        total += part
        basis.append({"feature": name, "candidate": candidate, "value": round(part, 3), "n": stats["n"],
                      "ops": dict(stats["ops"]), "env": stats.get("env", 0)})
    basis.sort(key=lambda row: -abs(row["value"]))
    return max(-cap, min(cap, total)), basis[:3]


def rank(agg: dict, candidates: list[str], feature_list: list[str], **options) -> list[dict]:
    """候補を学習スコアの高い順に並べる（同点は渡した順）。呼び出し側が権限などで絞った後の候補だけを渡す。"""
    rows = []
    for index, candidate in enumerate(candidates):
        value, basis = score(agg, candidate, feature_list, **options)
        if value is None:
            continue
        rows.append({"candidate": candidate, "score": value, "basis": basis, "_order": index})
    rows.sort(key=lambda row: (-row["score"], row["_order"]))
    for row in rows:
        row.pop("_order")
    return rows


def explain(basis: list[dict], ops: dict[str, str], limit: int = 2) -> str:
    """根拠を 1 行に（例:「送信者 ボット: 見送り 4回」）。ops は操作 → 表示の言葉。"""
    parts = []
    for row in basis[:limit]:
        namespace, _, value = row["feature"].partition(":")
        label = LABELS.get(namespace, namespace)
        if namespace == "group":
            value = value[:6]
        counts = "・".join(f"{ops.get(op, op)} {n}回" for op, n in sorted(row["ops"].items(), key=lambda p: -p[1])
                          if ops.get(op, op))
        parts.append(f"{label} {value}: {counts}" if counts else f"{label} {value}")
    return "、".join(parts)
