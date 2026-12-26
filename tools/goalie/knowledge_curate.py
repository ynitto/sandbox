"""Wiki（wiki-use）の整理と、長期記憶（ltm-use）からナレッジへの昇華の候補を、日次で少しずつ提案する（shadow）。

設計: docs/plans/2026-12-26-goalie-knowledge-curate-design.md

- バッチの独立段 knowledge_curate（stages.slow_stages、既定は毎日 03:30・猶予 6 時間）で動く。既定で有効。
  goalie.json の "knowledge_curate": {"enabled": false} で停止する。新しい DAG・定期ジョブは作らない。
- shadow だけ: 決定的な候補抽出と、人が確認できる差分案（Obsidian の提案ノート）の提示まで。Wiki のページ・index・
  記憶には書き込まない（自動の統合・削除・昇華・index 修復はしない）。設定だけで自動採用を有効にする経路も持たない。
- 段の中は (1) Wiki の整理、(2) 記憶の昇華 の順。片方が失敗しても、もう片方は動く。
- 1 回の上限は整理 max_pages（既定 20 ページ）と昇華 max_memories（既定 10 件）。台帳（.goalie/knowledge-curate.json）に
  対象の同一性（Wiki は Wiki 相対パス、記憶は記憶 ID）→ 版（content_hash）を残して続きから。枠の半分（切り上げ）は
  新しい順、残りは最も古い未処理を含む順に配るので、過去分が永遠に後回しにならない。
- 提案のキーは「同一性＋版＋種別」。却下（提案ノートの curate_reject: true）した提案は、対象の版が変わるまで出さない。
- 学習は処理順の補助だけ（却下の履歴がある対象を後ろへ）。台帳が空でも決定的な順だけで動く。
- 整理の判定（孤立・リンク切れ・題と別名の重複・kind と配置の不一致・出典パスの欠落・last_verified の陳腐化・
  未登録タグ・短小・本文の完全一致と正規化一致）は goalie が決定的に持つ。wiki_lint.py の出力は取り込まない
  （スキルのスクリプトはハブに配られず、出力が人向けの文で区分を分けられないため）。
- sources/（原文）と knowledge_digest のまとめ（digest/・private/digest/・generated_by: goalie のノート）は
  触らず、整理の判定の入力にもしない（区分の照合で frontmatter の visibility と sources を見るだけ）。
- 昇華は移動ではなく切り出しの提案だけ。元の記憶は残す（削除・アーカイブ・recall から消す操作は一切しない）。
  案には出典として記憶 ID と版を書く。候補は既存のメタ情報（重要度・参照回数・評価・修正回数・古さ・種別）と
  Wiki の同じ主題のページの照合で決定的に選ぶ。
- 非共有: 提案の区分は対象のうち最も厳しい区分。ページは visibility: public と明示したときだけ共有で、宣言が無い・
  不明なものは非共有。さらに全出典の実効区分（出典のページは再帰的に、記憶・private/ などの置き場所・Git の除外・
  循環・外部 URL・解決できない出典は非共有）のうち最も厳しい区分を継承する。Vault 内の記憶（memory/）は常に非共有。
  既にある共有の提案は、毎回の作成前に対象が実在して共有かを照合し、そうでなければ private/curate/ へ退避する
  （非共有化・欠落なら hold も残す）。版と区分が同じまま戻った一時的な欠落だけ、共有へ自動で戻す。
  出典の区分を見るために、出典ファイルの frontmatter の visibility と sources を読む（本文は判定に使わない）。
  非共有の提案は Wiki の private/curate/ にだけ書き、Git の除外を確かめられないときは書かない。共有側のノート・リンク・
  タグ・ログ（標準出力・標準エラー）には非共有の本文・題・ID・ファイル名を出さない。書く前に非共有の語が混ざって
  いないかを照合し、見つけたら書かずに shadow の維持（hold）を台帳に残す。
- モデルへ渡してよいかは共有設定と分けて持つ（非共有は knowledge_curate.allow_private_model: true のときだけ）。
  この段はまだモデルを呼ばず、提案に「モデル判断の入力にしてよいか」の印だけを残す。
- 失敗・台帳の破損・対象の読み取り不能・形式不正は警告（警告 ID・種別・件数）として台帳に残し、終了コードを 1 にする。
  Today には安全な警告 ID・種別・件数だけを出す。対象が消えた・読めないときは削除扱いにせず、印を残すだけ。
"""
from __future__ import annotations

import argparse
from collections import Counter
import datetime as dt
import errno
import hashlib
import os
import json
import re
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path

import intake
import knowledge_digest as kd
import layout
import runner

LEDGER = Path(".goalie/knowledge-curate.json")
LOCK = Path(".goalie/knowledge-curate.lock")
CONFIG = Path(".goalie/config/goalie.json")
FOLDER = "curate"               # 提案ノートの置き場所（Wiki の中。非共有は private/curate）
VERSION = 1
MAX_PAGES = 20
MAX_MEMORIES = 10
STALE_DAYS = 180
RECHECK_DAYS = 30               # 版が同じでも、この日数を過ぎたページは見直す（index やほかのページが変わるため）
SHORT_CHARS = 100               # 本文がこれ未満なら短小（wiki_lint と同じ）
MIN_SCORE = 4.0                 # 昇華候補にする記憶の点の下限
MIN_MEMORY_BODY = 80            # 切り出せる本文の最低文字数
MIN_DUPLICATE = 30              # 本文の一致を見る最低文字数（空に近いページどうしを重複にしない）
KEEP_DAYS = 30                  # 片付いた提案を台帳に残す日数
DRAFT_CHARS = 1200
LIMITS = {"max_pages": (MAX_PAGES, 1, 200), "max_memories": (MAX_MEMORIES, 1, 100),
          "stale_days": (STALE_DAYS, 1, 3650), "recheck_days": (RECHECK_DAYS, 1, 365)}
EXIT_OK, EXIT_ERROR, EXIT_LOCKED = 0, 1, 3
PAGE_DIRS = (("atom", Path("atom")), ("topic", Path("topic")),
             ("atom", Path("wiki/atoms")), ("topic", Path("wiki/topics")))
INDEX_SECTIONS = {"atom": "atoms", "topic": "topics"}
KINDS = {
    "orphan": "index 未登録", "broken_link": "リンク切れ", "duplicate_title": "題・別名の重複",
    "kind_mismatch": "kind と配置の不一致", "missing_source": "出典パスの欠落", "stale": "last_verified の陳腐化",
    "unregistered_tag": "未登録タグ", "short": "短小ページ", "duplicate_body": "本文の重複候補",
    "sublimate_new": "昇華候補（新しいページ）", "sublimate_merge": "昇華候補（既存ページへ追記）",
}
STATES = ("open", "rejected", "resolved")
WARNING_LABELS = {
    "ledger": "台帳破損", "unreadable": "読み取り不能", "invalid": "形式不正", "failed": "処理の失敗",
    "private": "非共有の置き場所を確認できない", "note": "提案ノートを書けない", "leak": "非共有の漏れを検出",
    "withdraw_failed": "要確認・共有停止に失敗。提案が共有側に残っています。次回再試行します",
    "withdraw": "共有の提案を非共有へ退避",
}
WITHDRAW_REASONS = ("unverified", "missing", "private")   # 対象を確かめられない・見つからない・非共有になった（後ほど重い）
SOURCE_URL = re.compile(r"^(?:[a-z][a-z0-9+.-]*://|mailto:)", re.IGNORECASE)
SOURCE_SUFFIXES = {".md", ".markdown", ".pdf", ".txt", ".rst", ".html", ".htm", ".docx"}
WIKILINK = re.compile(r"\[\[([^\]|#]+?)(?:#[^\]]*|\\?\|[^\]]*)?\]\]")
IMPORTANCE = {"critical": 3.0, "high": 2.0, "normal": 1.0, "low": 0.0}
SKIP_VAULT_DIRS = {".git", ".obsidian", ".trash"}


def _now() -> dt.datetime:
    return dt.datetime.now().astimezone()


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold().strip()


# ---------------------------------------------------------------- 設定

def settings(hub: Path) -> dict:
    """goalie.json の knowledge_curate。既定で有効（enabled が false のときだけ停止する）。

    型が不正な項目は既定値に倒す。
    自動採用を有効にする項目は持たない（shadow → 監査 → 採用は、設定だけでは進めない）。"""
    try:
        data = json.loads(layout.at(Path(hub), CONFIG).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError) as exc:
        raise ValueError(f"{CONFIG} を読めません ({type(exc).__name__})") from exc
    raw = data.get("knowledge_curate") if isinstance(data, dict) else None
    raw = raw if isinstance(raw, dict) else {}
    out = {"enabled": raw.get("enabled") is not False,
           # 非共有をモデルに渡してよいかは、集約の intake.allow_private_copilot とは別に、明示した場合だけ。
           "allow_private_model": raw.get("allow_private_model") is True}
    for key, (default, low, high) in LIMITS.items():
        value = raw.get(key)
        out[key] = value if type(value) is int and low <= value <= high else default
    return out


def model_allowed(conf: dict, visibility: str) -> bool:
    return visibility == "public" or conf.get("allow_private_model") is True


# ---------------------------------------------------------------- frontmatter（小さな YAML の読み手）

def _scalar(value: str):
    value = value.strip()
    if not value:
        return ""
    if value.startswith('"'):
        try:
            return json.loads(value)
        except ValueError:
            return value.strip('"')
    if value.startswith("'") and value.endswith("'") and len(value) > 1:
        return value[1:-1].replace("''", "'")
    if value.startswith("[") and value.endswith("]"):
        inner = value[1:-1].strip()
        if not inner:
            return []
        try:
            loaded = json.loads(value)
            if isinstance(loaded, list):
                return loaded
        except ValueError:
            pass
        return [_scalar(part) for part in inner.split(",") if part.strip()]
    value = re.sub(r"\s+#.*$", "", value)
    return value


def parse_front(text: str) -> tuple[dict, str] | None:
    """--- で囲んだ冒頭（文字列・リスト・1 段の入れ子）と本文。frontmatter が無ければ ({}, 本文)、閉じていなければ None。"""
    lines = text.replace("\r\n", "\n").split("\n")
    if not lines or lines[0].strip() != "---":
        return {}, text.replace("\r\n", "\n")
    end = next((n for n, line in enumerate(lines[1:], 1) if line.strip() == "---"), None)
    if end is None:
        return None
    meta: dict = {}
    key = None
    for line in lines[1:end]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if re.match(r"""^\s*['"]?visibility['"]?\s*:""", line, re.I):
            if line[0].isspace() or "visibility" in meta:
                return None
            line = "visibility:" + line.split(":", 1)[1]
        if not line[0].isspace():
            match = re.match(r"^([\w.-]+|\"[^\"]+\")\s*:\s*(.*)$", line)
            if not match:
                key = None
                continue
            key = match.group(1).strip('"')
            meta[key] = _scalar(match.group(2))
            continue
        if key is None:
            continue
        stripped = line.strip()
        if stripped.startswith("- "):
            current = meta.get(key)
            if not isinstance(current, list):
                current = [] if current in ("", None) else [current]
                meta[key] = current
            current.append(_scalar(stripped[2:]))
        else:
            match = re.match(r"^([\w.-]+)\s*:\s*(.*)$", stripped)
            if match:
                current = meta.get(key)
                if not isinstance(current, dict):
                    current = {}
                    meta[key] = current
                current[match.group(1)] = _scalar(match.group(2))
    return meta, "\n".join(lines[end + 1:])


def texts(value) -> list[str]:
    return [item for item in (value if isinstance(value, list) else [value]) if isinstance(item, str) and item]


def _number(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _date(value) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        return None


def _visibility(meta: dict) -> str:
    """ページ自身の宣言の区分。visibility: public と明示したときだけ共有。宣言が無い・private・不明な値は非共有。

    実効区分は、ここに出典の区分を重ねたもの（effective_visibility）。"""
    return "public" if meta.get("visibility") == "public" else "private"


MEMORY_REF = re.compile(r"(?:ltm:)?(mem-[\w-]+)(?:@(\w+))?")
PRIVATE_DIRS = {"private", "memory", "persona"}       # intake.WIKI_IGNORE と同じ、Wiki の非共有の置き場所


def _git_ignored(wiki: Path, rels: set[str]) -> set[str]:
    """Git で除外されている Wiki 相対パス。追跡中のファイルは除外扱いにしない（共有されている）。

    Git 管理外なら空。Git があるのに確かめられなければ ValueError。"""
    git = intake.git_for(wiki)
    if not git or not rels:
        return set()
    proc = subprocess.run([git, "-C", str(wiki), "check-ignore", "-z", "--stdin"],
                          input="".join(f"{rel}\0" for rel in sorted(rels)).encode("utf-8"),
                          capture_output=True, check=False)
    if proc.returncode not in (0, 1):
        raise ValueError("Git の除外を確かめられません")
    return {part for part in proc.stdout.decode("utf-8", "replace").split("\0") if part}


def _private_copy(wiki: Path, rel: str) -> bool:
    path = wiki / "private" / rel
    try:
        kd._no_links(wiki, path)
        path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    except (OSError, ValueError):
        return True
    return True


def _file_meta(wiki: Path, rel: str) -> dict:
    """ページ以外の出典ファイルの区分（Git の除外は呼び手が重ねる）。

    sources/ の下の実在する通常ファイルは共有の原文。Markdown で区分を宣言していればそれに従う（本文は読まない）。
    sources/ の外は visibility: public を明示した Markdown だけ共有。無い・リンク・非共有の置き場所は非共有。"""
    parts = Path(rel).parts
    if not parts or parts[0] in PRIVATE_DIRS or rel.startswith(("sources/teams/teams_chat_", "sources/teams/teams_chat/")):
        return {}
    path = wiki / rel
    try:
        kd._no_links(wiki, path)
    except (OSError, ValueError):
        return {}
    if path.is_symlink() or not path.is_file():
        return {}
    raw_source = parts[0] == "sources" and len(parts) > 1
    if path.suffix.lower() not in (".md", ".markdown"):
        return {"visibility": "public"} if raw_source else {}
    read = _read(path)
    parsed = parse_front(read[0]) if read else None
    if parsed is None:
        return {}
    meta = parsed[0]
    if raw_source:
        meta.setdefault("visibility", "public")
    return meta


def effective_visibility(wiki: Path, pages: dict[str, dict], found: list[tuple[str, str]]) -> None:
    """ページと出典の依存関係をたどり、全出典を検証できたものだけ共有する。"""
    by_name: dict[str, set[str]] = {}
    for ident, page in pages.items():
        for name in {page["stem"], page["title"], *page["aliases"]}:
            if name:
                by_name.setdefault(normalize(name), set()).add(ident)
    metadata = {ident: page["meta"] for ident, page in pages.items()}
    pending = list(metadata)
    edges = {}
    candidates = set()
    while pending:
        ident = pending.pop()
        meta = metadata[ident]
        edges[ident] = set()
        if _visibility(meta) != "public" or _private_copy(wiki, ident.removeprefix("wiki:")):
            continue
        candidates.add(ident)
        raw = meta.get("sources")
        if raw in (None, "", []):
            continue
        items = [raw] if isinstance(raw, str) else raw if isinstance(raw, list) else [None]
        for item in items:
            if not isinstance(item, str):
                candidates.discard(ident)         # 読めない形の出典は未検証
                continue
            source = item.strip()
            if not source:
                continue
            if source.startswith("ltm:") or MEMORY_REF.fullmatch(source) or SOURCE_URL.match(source):
                candidates.discard(ident)
                continue
            normalized = source.replace("\\", "/")
            relative = Path(normalized)
            if relative.is_absolute() or ".." in relative.parts or not relative.parts:
                candidates.discard(ident)
                continue
            rel = relative.as_posix()
            page_ident = next((c for c in ("wiki:" + rel, "wiki:" + rel + ".md") if c in pages), None)
            if page_ident:
                edges[ident].add(page_ident)
            elif "/" in normalized or relative.suffix:
                child = "wiki:" + rel
                edges[ident].add(child)
                if child not in metadata:
                    metadata[child] = _file_meta(wiki, rel)
                    pending.append(child)
            elif normalize(source) in by_name:
                edges[ident].update(by_name[normalize(source)])
            else:
                candidates.discard(ident)         # 解決できない名前は未知
    try:
        ignored = _git_ignored(wiki, {i.removeprefix("wiki:") for i in candidates})
    except (OSError, ValueError):
        found.append(("private", "git"))
        ignored = set()
        candidates.clear()

    # 葉から検証済みの辺を外す。循環とその参照元には未検証の辺が残る。
    parents = {}
    ready = []
    for ident in candidates:
        if ident.removeprefix("wiki:") in ignored:
            continue
        if not edges[ident]:
            ready.append(ident)
        for child in edges[ident]:
            parents.setdefault(child, []).append(ident)
    public = set()
    while ready:
        child = ready.pop()
        public.add(child)
        for parent in parents.get(child, []):
            edges[parent].remove(child)
            if not edges[parent]:
                ready.append(parent)
    for ident, page in pages.items():
        page["visibility"] = "public" if ident in public else "private"


def _ours(meta: dict) -> bool:
    return meta.get("generated_by") == "goalie"


# ---------------------------------------------------------------- 台帳

def load_ledger(hub: Path) -> dict:
    path = layout.at(Path(hub), LEDGER)
    if path.is_symlink():
        raise ValueError("台帳がリンクです")
    try:
        data = runner.read_export_json(path)
    except FileNotFoundError:
        data = {"version": VERSION, "targets": {}, "proposals": {}, "warnings": {}}
    except (OSError, ValueError, RecursionError) as exc:
        raise ValueError(f"{path} を読めません ({type(exc).__name__})") from exc
    if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != VERSION:
        raise ValueError(f"{path} の形式が不正です")
    targets, proposals, warnings = (data.get(key) for key in ("targets", "proposals", "warnings"))
    if not all(isinstance(table, dict) for table in (targets, proposals, warnings)):
        raise ValueError(f"{path} の形式が不正です")
    for ident, row in targets.items():
        if (not isinstance(row, dict) or not re.match(r"^(wiki|ltm):.", ident)
                or not isinstance(row.get("hash"), str) or row.get("visibility") not in intake.VISIBILITIES
                or not isinstance(row.get("checked_at", ""), str) or type(row.get("missing", False)) is not bool):
            raise ValueError(f"{path} の対象の記録が不正です")
    for key, row in proposals.items():
        if (not isinstance(row, dict) or not re.fullmatch(r"kp-[0-9a-f]{20}", key)
                or not isinstance(row.get("kind"), str) or row.get("kind") not in KINDS or row.get("state") not in STATES
                or row.get("visibility") not in intake.VISIBILITIES
                or not isinstance(row.get("targets"), list) or not row["targets"]
                or not all(isinstance(t, list) and len(t) == 2 and all(isinstance(v, str) for v in t)
                           for t in row["targets"])
                or not all(isinstance(row.get(k, ""), str) for k in ("note", "note_hash", "created_at", "closed_at"))):
            raise ValueError(f"{path} の提案の記録が不正です")
        withdrawn = row.get("withdrawn")
        if withdrawn is not None and not (
                isinstance(withdrawn, dict) and all(isinstance(v, str) for v in withdrawn.values())
                and withdrawn.get("reason") in WITHDRAW_REASONS and row["visibility"] == "private"):
            raise ValueError(f"{path} の退避の記録が不正です")
        targets_for_key = [{"identity": i, "version": v} for i, v in row["targets"]]
        if (key != proposal_key(row["kind"], targets_for_key)
                or row.get("note") != note_path(key, row["kind"], row["visibility"])
                or (row["visibility"] == "public" and any(
                    i.startswith("ltm:") or (i in targets and targets[i]["hash"] == v
                                              and targets[i]["visibility"] != "public")
                    for i, v in row["targets"]))):
            raise ValueError("提案ノートの置き場所と区分が一致しません")
    for key, row in warnings.items():
        if (not isinstance(row, dict) or not re.fullmatch(r"kc-[0-9a-f]{20}", key)
                or not isinstance(row.get("kind"), str) or row["kind"] not in WARNING_LABELS
                or not isinstance(row.get("layer", ""), str)
                or type(row.get("count")) is not int or row["count"] < 1
                or not isinstance(row.get("resolved_at", ""), str)):
            raise ValueError(f"{path} の警告の記録が不正です")
    hold = data.get("hold")
    if hold is not None and not (isinstance(hold, dict) and all(isinstance(v, str) for v in hold.values())):
        raise ValueError(f"{path} の shadow 維持の記録が不正です")
    out = {"version": VERSION, "mode": "shadow", "targets": targets, "proposals": proposals, "warnings": warnings,
           "backlog_next": data.get("backlog_next") is True,
           "memory_backlog_next": data.get("memory_backlog_next") is True}
    if hold:
        out["hold"] = hold
    return out


def save_ledger(hub: Path, ledger: dict) -> None:
    text = json.dumps(ledger, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    path = layout.at(Path(hub), LEDGER)
    if not path.exists() or path.read_text(encoding="utf-8") != text:
        intake._atomic_write(path, text.encode("utf-8"))


def warning_id(kind: str, target: str) -> str:
    return "kc-" + _sha(kind + "\0" + target)[:20]


def record_warnings(ledger: dict, found: list[tuple[str, str]], stamp: str) -> None:
    """この回の警告（種別, 対象の同一性）を件数にまとめる。この回に出なかった警告は解消の印を付ける。"""
    current: dict[str, dict] = {}
    failed_layers = {target for kind, target in found if kind == "failed"}
    for kind, target in found:
        key = warning_id(kind, target)
        row = current.setdefault(key, {"kind": kind, "count": 0})
        row["count"] += 1
        if kind in ("invalid", "unreadable"):
            row["layer"] = target.partition(":")[0].removesuffix("-path")
    table = ledger["warnings"]
    for key, row in table.items():
        if failed_layers and row["kind"] in ("invalid", "unreadable") and (
                "layer" not in row or row["layer"] in failed_layers):
            continue
        if key not in current and not row.get("resolved_at"):
            row["resolved_at"] = stamp
    for key, row in current.items():
        prior = table.get(key, {})
        first = prior.get("first_seen") if not prior.get("resolved_at") else None
        table[key] = {**row, "first_seen": first or stamp, "last_seen": stamp, "resolved_at": ""}
    # 解消から KEEP_DAYS を過ぎた警告は片付ける。
    for key in [k for k, row in table.items() if row.get("resolved_at") and _older(row["resolved_at"], stamp)]:
        del table[key]


def _older(value: str, stamp: str, days: int = KEEP_DAYS) -> bool:
    try:
        return dt.datetime.fromisoformat(stamp) - dt.datetime.fromisoformat(value) > dt.timedelta(days=days)
    except (TypeError, ValueError):
        return True


LEDGER_WARNING = warning_id("ledger", "ledger")


def warning_lines(hub: Path) -> list[str]:
    """Today へは固定の種別名、警告 ID と現在の件数だけを渡す（対象の名前・パスは出さない）。"""
    if not settings(hub)["enabled"]:
        return []
    try:
        ledger = load_ledger(hub)
    except ValueError:
        return [f"- `{LEDGER_WARNING}` {WARNING_LABELS['ledger']}（1 件）"]
    lines = []
    for key, row in sorted(ledger["warnings"].items()):
        if row.get("resolved_at") or row["count"] <= 0:
            continue
        lines.append(f"- `{key}` {WARNING_LABELS[row['kind']]}（{row['count']} 件）")
    return lines


# ---------------------------------------------------------------- 読み取り

def _read(path: Path) -> tuple[str, str] | None:
    """(本文, 版)。読めない・文字コードが不正なら None。"""
    try:
        raw = path.read_bytes()
        text = raw.decode("utf-8-sig").replace("\r\n", "\n")
    except (OSError, UnicodeDecodeError):
        return None
    return text, _sha(text)


def scan_pages(wiki: Path, problems: list[tuple[str, str]]) -> dict[str, dict]:
    """Wiki のページ（atom/・topic/、旧配置の wiki/atoms・wiki/topics）。原文（sources/）・まとめ（digest/）は読まない。"""
    pages = {}
    for kind, folder in PAGE_DIRS:
        directory = wiki / folder
        kd._no_links(wiki, directory)
        if not directory.exists():
            continue
        for path in sorted(p for p in directory.iterdir() if p.suffix.lower() == ".md"):
            if not path.is_file() or path.is_symlink():
                continue
            rel = path.relative_to(wiki).as_posix()
            ident = "wiki:" + rel
            read = _read(path)
            if read is None:
                problems.append(("unreadable", ident))
                continue
            text, version = read
            parsed = parse_front(text)
            if parsed is None:
                problems.append(("invalid", ident))
                continue
            meta, body = parsed
            if _ours(meta):
                continue          # knowledge_digest などが生成したノートは対象にしない
            title = meta.get("title") if isinstance(meta.get("title"), str) and meta.get("title") else path.stem
            try:
                mtime = path.stat().st_mtime
            except OSError:
                mtime = 0.0
            pages[ident] = {"identity": ident, "layer": "wiki", "rel": rel, "path": path, "stem": path.stem,
                            "kind_dir": kind, "meta": meta, "body": body, "version": version, "title": title,
                            "aliases": texts(meta.get("aliases")), "visibility": _visibility(meta), "mtime": mtime}
    return pages


def index_links(wiki: Path) -> set[str] | None:
    """index.md に載っている題（正規化）。index.md が無ければ None（孤立の判定をしない）。"""
    path = wiki / "index.md"
    if not path.exists() and not path.is_symlink():
        return None
    read = _read(path) if path.is_file() and not path.is_symlink() else None
    if read is None:
        raise OSError("index.md")
    return {normalize(title) for title in outgoing(read[0])}


def outgoing(body: str) -> list[str]:
    out = []
    for match in WIKILINK.findall(body):
        title = re.sub(r"\.md$", "", match.strip().replace("\\", "/").rsplit("/", 1)[-1], flags=re.I)
        if title and title not in out:
            out.append(title)
    return out


def registered_tags(wiki: Path) -> set[str]:
    """SCHEMA.md の「## タグ分類」に挙げたタグ。節が無い・空なら空（未登録タグの判定をしない）。"""
    path = wiki / "SCHEMA.md"
    read = _read(path) if path.is_file() and not path.is_symlink() else None
    tags: set[str] = set()
    if read is None:
        if path.exists() or path.is_symlink():
            raise OSError("SCHEMA.md")
        return tags
    inside = False
    for line in read[0].splitlines():
        if line.startswith("## "):
            if inside:
                break
            inside = line.rstrip() == "## タグ分類"
        elif inside and line.strip().startswith("- "):
            entry = line.strip()[2:].strip()
            if entry and not entry.startswith("<!--"):
                quoted = re.search(r"`([^`]+)`", entry)
                tags.add(quoted[1] if quoted else entry.split()[0])
    return tags


def vault_names(vault: Path) -> set[str]:
    """リンク先の有無を見るための、Vault のファイル名（正規化した名前と拡張子なしの名前）。中身は読まない。"""
    names: set[str] = set()
    stack = [vault]
    while stack:
        folder = stack.pop()
        for entry in folder.iterdir():
            if entry.is_symlink():
                continue
            if entry.is_dir():
                if entry.name not in SKIP_VAULT_DIRS:
                    stack.append(entry)
            elif entry.is_file():
                names.add(normalize(entry.name))
                if entry.suffix.lower() == ".md":
                    names.add(normalize(entry.stem))
    return names


def memory_paths(folder: Path):
    # rglob は読み取り不能なディレクトリを飛ばす。走査に失敗した層は欠落判定に使わない。
    for path in sorted(folder.iterdir()):
        if path.is_symlink():
            continue
        if path.is_dir():
            yield from memory_paths(path)
        elif path.suffix.lower() == ".md" and path.is_file():
            yield path


def scan_memories(wiki: Path, problems: list[tuple[str, str]]) -> dict[str, dict]:
    """Vault 内の記憶（<wiki>/memory/）。Vault の記憶は ltm-use が Git から外す本人用なので、常に非共有。"""
    folder = wiki / "memory"
    memories: dict[str, dict] = {}
    kd._no_links(wiki, folder)
    if not folder.exists():
        return memories
    duplicates = set()
    for path in memory_paths(folder):
        rel = path.relative_to(wiki).as_posix()
        read = _read(path)
        if read is None:
            problems.append(("unreadable", "ltm-path:" + rel))
            continue
        text, _ = read
        parsed = parse_front(text)
        if parsed is None:
            problems.append(("invalid", "ltm-path:" + rel))
            continue
        meta, body = parsed
        extra = meta.get("ltm") if isinstance(meta.get("ltm"), dict) else {}
        get = lambda name, default="": meta.get(name, extra.get(name, default))  # noqa: E731
        ident = meta.get("id")
        if not isinstance(ident, str) or not re.fullmatch(r"mem-[\w-]+", ident):
            problems.append(("invalid", "ltm-path:" + rel))
            continue
        title = meta.get("title") if isinstance(meta.get("title"), str) and meta.get("title") else path.stem
        summary = meta.get("summary") if isinstance(meta.get("summary"), str) else ""
        key = "ltm:" + ident
        if key in memories or key in duplicates:
            duplicates.add(key)
            memories.pop(key, None)
            problems.append(("invalid", key))
            continue
        try:
            mtime = path.stat().st_mtime
        except OSError:
            mtime = 0.0
        memories[key] = {
            "identity": key, "layer": "ltm", "id": ident, "rel": rel, "path": path, "title": title,
            "aliases": texts(meta.get("aliases")), "summary": summary, "body": body, "meta": meta, "tags": texts(meta.get("tags")),
            # 版は内容（題・要約・本文）だけ。参照回数など recall で変わる管理値では版を変えない。
            "version": _sha(f"{title}\0{summary}\0{body}"), "visibility": "private", "mtime": mtime,
            "status": str(meta.get("status") or "active"), "consolidated_to": str(get("consolidated_to") or ""),
            "memory_type": str(get("memory_type") or "semantic"), "importance": str(get("importance") or "normal"),
            "access_count": _number(get("access_count")), "user_rating": _number(get("user_rating")),
            "correction_count": _number(get("correction_count")),
            "created": _date(meta.get("created")), "updated": _date(meta.get("updated")),
        }
    return memories


# ---------------------------------------------------------------- 枠の配分

def allocate(keys: list[str], latest: dict, oldest: dict, bonus: dict, limit: int, backlog_first: bool) -> list[str]:
    """枠の半分（切り上げ）は新しい順（学習の補助点が先）、残りは最も古い未処理を含む順（knowledge_digest と同じ）。"""
    fresh = sorted(keys, key=lambda k: (-bonus.get(k, 0.0), -latest.get(k, 0.0), k))
    backlog = sorted(keys, key=lambda k: (oldest.get(k, 0.0), k))
    if limit == 1:
        return (backlog if backlog_first else fresh)[:1]
    chosen: list[str] = []
    for order, room in ((fresh, (limit + 1) // 2), (backlog, limit)):
        for key in order:
            if len(chosen) >= room:
                break
            if key not in chosen:
                chosen.append(key)
    return chosen


def learned_bonus(ledger: dict) -> dict[str, float]:
    """学習（却下の履歴）。却下された提案がある対象は後ろへ回す。台帳が空なら {}（決定的な順だけで動く）。"""
    out: dict[str, float] = {}
    for row in ledger["proposals"].values():
        if row["state"] == "rejected":
            for ident, _ in row["targets"]:
                out[ident] = -1.0
    return out


def _stamp_ts(value: str) -> float:
    try:
        return dt.datetime.fromisoformat(value).timestamp()
    except (TypeError, ValueError):
        return 0.0


def due(ledger: dict, target: dict, now: dt.datetime, recheck_days: int) -> bool:
    row = ledger["targets"].get(target["identity"])
    if (row is None or row["hash"] != target["version"] or row.get("missing")
            or row["visibility"] != target["visibility"]):     # 出典の区分が変われば版が同じでも見直す
        return True
    return _stamp_ts(row.get("checked_at", "")) < (now - dt.timedelta(days=recheck_days)).timestamp()


# ---------------------------------------------------------------- 整理の判定（決定的）

def _finding(kind: str, targets: list[dict], **detail) -> dict:
    return {"kind": kind, "targets": targets, "detail": detail}


def page_findings(page: dict, ctx: dict, conf: dict, today: dt.date) -> list[dict]:
    """1 ページで決まる所見。"""
    out = []
    meta, body = page["meta"], page["body"]
    index = ctx["index"]
    if index is not None and normalize(page["stem"]) not in index and normalize(page["title"]) not in index:
        out.append(_finding("orphan", [page]))
    broken = [link for link in outgoing(body)
              if normalize(link) not in ctx["names"] and normalize(link) not in ctx["titles"]]
    if broken:
        out.append(_finding("broken_link", [page], links=broken))
    declared = meta.get("kind")
    if declared != page["kind_dir"]:
        out.append(_finding("kind_mismatch", [page], declared=declared if isinstance(declared, str) else ""))
    missing = []
    for source in texts(meta.get("sources")):
        if SOURCE_URL.match(source) or source.startswith("ltm:"):
            continue
        normalized = source.replace("\\", "/")
        relative = Path(normalized)
        if relative.is_absolute() or ".." in relative.parts:
            continue
        if ("/" in normalized or relative.suffix.lower() in SOURCE_SUFFIXES) and not (ctx["wiki"] / relative).exists():
            missing.append(source)        # 有無だけを見る。原文の中身は読まない
    if missing:
        out.append(_finding("missing_source", [page], sources=missing))
    verified = _date(meta.get("last_verified")) if meta.get("last_verified") else None
    if verified and (today - verified).days > conf["stale_days"]:
        out.append(_finding("stale", [page], verified=verified.isoformat(), days=(today - verified).days))
    if ctx["tags"]:
        unknown = [tag for tag in texts(meta.get("tags")) if tag not in ctx["tags"]]
        if unknown:
            out.append(_finding("unregistered_tag", [page], tags=unknown))
    length = len(body.strip())
    if length < SHORT_CHARS:
        out.append(_finding("short", [page], length=length))
    return out


def _body_keys(body: str, title: str) -> tuple[str, str] | None:
    lines = body.strip().split("\n")
    if lines and re.fullmatch(r"#\s+.*", lines[0].strip()):
        lines = lines[1:]
    text = "\n".join(lines).strip()
    loose = re.sub(r"[\s#*_`>\-]+", "", normalize(text))
    if len(loose) < MIN_DUPLICATE:
        return None
    return _sha(text), _sha(loose)


def group_findings(pages: dict[str, dict]) -> list[dict]:
    """複数ページにまたがる所見（題・別名の重複、本文の完全一致・正規化一致）。"""
    out = []
    names: dict[str, list[str]] = {}
    for ident, page in pages.items():
        for name in dict.fromkeys(normalize(n) for n in [page["title"], *page["aliases"]] if n):
            names.setdefault(name, []).append(ident)
    seen = set()
    for name, idents in sorted(names.items()):
        members = tuple(sorted(set(idents)))
        if len(members) > 1 and members not in seen:
            seen.add(members)
            out.append(_finding("duplicate_title", [pages[i] for i in members], name=name))
    exact: dict[str, list[str]] = {}
    loose: dict[str, list[str]] = {}
    for ident, page in pages.items():
        keys = _body_keys(page["body"], page["title"])
        if keys:
            exact.setdefault(keys[0], []).append(ident)
            loose.setdefault(keys[1], []).append(ident)
    done = set()
    for how, table in (("完全一致", exact), ("正規化一致", loose)):
        for idents in table.values():
            members = tuple(sorted(idents))
            if len(members) > 1 and members not in done:
                done.add(members)
                out.append(_finding("duplicate_body", [pages[i] for i in members], how=how))
    return out


# ---------------------------------------------------------------- 昇華の候補（決定的）

def memory_score(memory: dict, today: dt.date) -> float:
    """既存のメタ情報からの点。高いほど、手続き・経緯から切り出せる一般的な知識になっている見込みが高い。"""
    score = IMPORTANCE.get(memory["importance"], 1.0)
    score += 2.0 if memory["memory_type"] == "semantic" else 0.0
    score += min(max(memory["access_count"], 0.0), 10.0) * 0.3
    score += min(max(memory["user_rating"], -3.0), 3.0)
    score -= min(max(memory["correction_count"], 0.0), 3.0)
    if memory["created"] and (today - memory["created"]).days > 14:
        score += 1.0          # しばらく直されずに残った記憶は落ち着いている
    return round(score, 2)


def sublimated(pages: dict[str, dict]) -> dict[str, set[str]]:
    """既に Wiki のページの出典になっている記憶 ID → 出典に書かれた版の集合。

    ltm:<ID>@<版> は版まで、版の無い ltm:<ID>・<ID> は "" （どの版も昇華済み）として残す。"""
    out: dict[str, set[str]] = {}
    for page in pages.values():
        for source in texts(page["meta"].get("sources")):
            match = MEMORY_REF.fullmatch(source.strip())
            if match:
                out.setdefault(match.group(1), set()).add((match.group(2) or "").lower())
    return out


def is_sublimated(memory: dict, done: dict[str, set[str]]) -> bool:
    """出典の版が今の版と一致する（版の先頭 8 文字以上の一致）か、版の無い出典があれば昇華済み。"""
    versions = done.get(memory["id"], set())
    return "" in versions or any(len(v) >= 8 and memory["version"].startswith(v) for v in versions)


def same_subject(memory: dict, pages: dict[str, dict]) -> dict | None:
    """Wiki に同じ主題のページがあるか（題・別名・ファイル名の正規化一致）。"""
    wanted = normalize(memory["title"])
    for ident in sorted(pages):
        page = pages[ident]
        if page["visibility"] == "public":
            continue
        if wanted in {normalize(n) for n in [page["title"], page["stem"], *page["aliases"]] if n}:
            return page
    return None


def memory_candidates(memories: dict, pages: dict, today: dt.date) -> dict[str, dict]:
    done = sublimated(pages)
    out = {}
    for key, memory in memories.items():
        if memory["status"] != "active" or memory["consolidated_to"] or is_sublimated(memory, done):
            continue
        if len(memory["body"].strip()) < MIN_MEMORY_BODY:
            continue
        score = memory_score(memory, today)
        if score >= MIN_SCORE:
            out[key] = dict(memory, score=score)
    return out


def _section(body: str, names: tuple[str, ...]) -> str:
    lines = body.split("\n")
    for name in names:
        for number, line in enumerate(lines):
            if re.fullmatch(rf"##\s+{re.escape(name)}\s*", line.strip()):
                chunk = []
                for rest in lines[number + 1:]:
                    if re.match(r"^#{1,2}\s", rest):
                        break
                    chunk.append(rest)
                text = "\n".join(chunk).strip()
                if text:
                    return text
    return ""


def memory_draft(memory: dict) -> str:
    """切り出しの下書き（決定的）。要約と「学び・結論」（無ければ「詳細」）を抜き出す。言い換えはモデル判断の段で行う。"""
    extract = _section(memory["body"], ("学び・結論", "詳細")) or memory["body"].strip()
    if len(extract) > DRAFT_CHARS:
        extract = extract[:DRAFT_CHARS].rstrip() + "…"
    return extract


# ---------------------------------------------------------------- 提案ノート

def proposal_key(kind: str, targets: list[dict]) -> str:
    pairs = sorted((t["identity"], t["version"]) for t in targets)
    return "kp-" + _sha(kind + "\0" + "\n".join(f"{i}@{v}" for i, v in pairs))[:20]


def strictest(targets: list[dict]) -> str:
    return "private" if any(t["visibility"] != "public" for t in targets) else "public"


def note_path(key: str, kind: str, visibility: str) -> str:
    folder = (Path("private") if visibility == "private" else Path()) / FOLDER
    return (folder / f"{kind}-{key[3:15]}.md").as_posix()


def _link(vault: Path, path: Path, label: str) -> str:
    target = path.resolve().relative_to(vault).with_suffix("").as_posix() if path.resolve().is_relative_to(vault) else ""
    if target and not re.search(r"[#^|\[\]\r\n]", target):
        return f"[[{target}|{_clean(label)}]]"
    return f"`{_clean(label)}`"


def _clean(text: str) -> str:
    return str(text).replace("%%", "%").replace("\n", " ").replace("|", "／").strip()


def _fence(text: str) -> str:
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    return "`" * max(3, longest + 1)


def _diff_block(lines: list[str]) -> list[str]:
    text = "\n".join(lines)
    fence = _fence(text)
    return [fence + "diff", text, fence]


def describe_finding(finding: dict, vault: Path) -> tuple[str, list[str]]:
    """(題, 本文の行)。本文には対象の題・パス・リンク・タグだけを書く（どれも提案と同じ区分の対象のもの）。"""
    kind, targets, detail = finding["kind"], finding["targets"], finding["detail"]
    first = targets[0]
    refs = [f"- 対象: {_link(vault, t['path'], t['title'])}（版 {t['version'][:8]}）" for t in targets]
    lines = list(refs)
    if kind == "orphan":
        section = INDEX_SECTIONS.get(first["kind_dir"], first["kind_dir"])
        lines += ["- index.md に載っていません。", "- 案:", *_diff_block(
            ["--- index.md", "+++ index.md", f"@@ ## {section} @@", f"+- [[{first['stem']}]]"])]
    elif kind == "broken_link":
        lines += ["- リンク先のノートが Vault にありません: " + "、".join(f"`{_clean(l)}`" for l in detail["links"]),
                  "- 案: 正しい題に直すか、リンクを外すか、ページを作る"]
    elif kind == "kind_mismatch":
        old = detail["declared"]
        lines += [f"- kind が `{_clean(old) or '（なし）'}` ですが、置き場所は `{first['kind_dir']}` です。", "- 案:",
                  *_diff_block([f"--- {first['rel']}", f"+++ {first['rel']}",
                                *([f"-kind: {old}"] if old else []), f"+kind: {first['kind_dir']}"])]
    elif kind == "missing_source":
        lines += ["- 出典のパスが見つかりません: " + "、".join(f"`{_clean(s)}`" for s in detail["sources"]),
                  "- 案: 出典を正しいパスに直すか、URL にするか、外す（原文の sources/ は goalie が触りません）"]
    elif kind == "stale":
        lines += [f"- last_verified が {detail['verified']}（{detail['days']} 日前）です。",
                  "- 案: 出典と照合してから last_verified を進める（内容の更新だけでは進めない）"]
    elif kind == "unregistered_tag":
        tags = detail["tags"]
        lines += ["- SCHEMA.md のタグ分類に無いタグ: " + "、".join(f"`{_clean(t)}`" for t in tags), "- 案:",
                  *_diff_block(["--- SCHEMA.md", "+++ SCHEMA.md", "@@ ## タグ分類 @@",
                                *[f"+- `{t}`" for t in tags]]),
                  "- または、ページのタグを登録済みのものに替える"]
    elif kind == "short":
        lines += [f"- 本文が {detail['length']} 文字です。",
                  "- 案: 追記するか、同じ主題のページに統合する"]
    elif kind == "duplicate_title":
        lines += [f"- 題・別名 `{_clean(detail['name'])}` が {len(targets)} ページで重なっています。",
                  "- 案: 1 つに統合して、残りの題は統合先の aliases へ寄せる（統合はモデル判断・人の確認の後）"]
    elif kind == "duplicate_body":
        lines += [f"- 本文が{detail['how']}しています。",
                  "- 案: 1 つに統合して、残りは統合先へのリンクにする（統合はモデル判断・人の確認の後）"]
    title = f"整理案: {KINDS[kind]} — {_clean(first['title'])}" + (f" ほか {len(targets) - 1} 件" if len(targets) > 1 else "")
    return title, lines


def describe_sublimation(memory: dict, page: dict | None, vault: Path) -> tuple[str, list[str]]:
    version = memory["version"][:16]
    source = f"ltm:{memory['id']}@{version}"
    draft = memory_draft(memory)
    lines = [f"- 元の記憶: {_link(vault, memory['path'], memory['title'])}（`{memory['id']}`・版 {version[:8]}）",
             f"- 点: {memory['score']}（重要度 {memory['importance']}・種別 {memory['memory_type']}・"
             f"参照 {int(memory['access_count'])}・評価 {int(memory['user_rating'])}）",
             "- 元の記憶は残します（移動・削除・アーカイブはしません）。区分は元の記憶を引き継いで非共有です。"]
    if page is not None:
        lines += [f"- 同じ主題の Wiki のページ: {_link(vault, page['path'], page['title'])}", "- 案（追記）:",
                  *_diff_block([f"--- {page['rel']}", f"+++ {page['rel']}", "@@ 出典 @@", f"+  - \"{source}\"",
                                "@@ ## 詳細 @@", *[f"+{line}" for line in draft.split("\n")]])]
    else:
        name = re.sub(r"[^\w\-]+", "-", memory["title"]).strip("-")[:60] or memory["id"]
        page_lines = ["---", f"title: {json.dumps(memory['title'], ensure_ascii=False)}", "kind: atom",
                      "visibility: private", f"sources: [{json.dumps(source)}]",
                      f"tags: {json.dumps(memory['tags'], ensure_ascii=False)}", "---", f"# {memory['title']}", "",
                      "## 概要", memory["summary"] or "（要約なし）", "", "## 詳細", draft, "", "## 出典",
                      f"- 記憶 {memory['id']}（版 {version[:8]}）"]
        lines += [f"- 案（新しいページ private/atom/{name}.md）:",
                  *_diff_block([f"+++ private/atom/{name}.md", *[f"+{line}" for line in page_lines]])]
    lines += ["- 元の記憶の側の参照の案（`## 関連` に昇華先を足す）:",
              *_diff_block([f"--- {memory['rel']}", f"+++ {memory['rel']}", "@@ ## 関連 @@",
                            f"+- [[{page['title'] if page else memory['title']}]]"])]
    kind = "sublimate_merge" if page is not None else "sublimate_new"
    return f"昇華案: {KINDS[kind]} — {_clean(memory['title'])}", lines


def render_note(key: str, kind: str, visibility: str, targets: list[dict], title: str, lines: list[str],
                stamp: str, model_input: bool) -> str:
    q = lambda value: json.dumps(value, ensure_ascii=False)  # noqa: E731
    words = []
    for target in targets:
        for word in [*texts(target["meta"].get("tags")), *kd.keywords(target["title"])]:
            if word not in words:
                words.append(word)
    front = ["kind: memo", "generated_by: goalie", f"proposal: {q(key)}", f"proposal_kind: {q(kind)}",
             f"visibility: {visibility}", "mode: shadow", f"model_input: {'allowed' if model_input else 'blocked'}",
             "targets:"]
    for target in targets:
        front += [f"  - id: {q(target['identity'])}", f"    version: {q(target['version'][:16])}"]
    front += [f"created_at: {q(stamp)}", f"keywords: {q(words[:6])}", "curate_reject: false",
              f"tags: {q(['goalie/curate', 'goalie/' + visibility, 'goalie/curate/' + kind])}",
              f"aliases: {q([title])}"]
    body = [f"# {title}", "", *lines, "",
            "shadow の提案です。goalie はこの案を書き込みません。要らなければ curate_reject を true にしてください"
            "（対象が変わるまで同じ案は出しません）。"]
    return "---\n" + "\n".join(front) + "\n---\n" + "\n".join(body) + "\n"


def note_owner(text: str) -> str | None:
    parsed = parse_front(text)
    if parsed is None or not _ours(parsed[0]):
        return None
    value = parsed[0].get("proposal")
    return value if isinstance(value, str) else None


def rejected(text: str) -> bool:
    parsed = parse_front(text)
    if parsed is None:
        return False
    value = parsed[0].get("curate_reject")
    return value is True or (isinstance(value, str) and value.strip().casefold() in ("true", "yes", "1"))


def prepare_private(wiki: Path) -> bool:
    """非共有の提案の置き場所（private/curate）を Git から外す。確かめられなければ False（書かない）。"""
    try:
        kd._no_links(wiki, wiki / "private" / FOLDER)
        intake.ensure_gitignore(wiki / "private", intake.INBOX_IGNORE)
        folder = wiki / "private" / FOLDER
        folder.mkdir(parents=True, exist_ok=True)
        intake.verify_private_git_path(folder / "probe.md")
    except (OSError, ValueError):
        return False
    return True


# ---------------------------------------------------------------- 非共有の照合

def private_tokens(pages: dict, memories: dict) -> set[str]:
    """共有側に出てはいけない語: 非共有の対象の ID・パス・ファイル名・題・別名。

    短い語や共有名との重複も、漏れの見逃しを避けるため照合する。"""
    tokens = set()
    for target in [*(p for p in pages.values() if p["visibility"] != "public"), *memories.values()]:
        names = [target["identity"], target["rel"], Path(target["rel"]).stem, target["title"],
                 *target.get("aliases", []), target.get("id", "")]
        for name in names:
            name = normalize(name or "")
            if name:
                tokens.add(name)
    return tokens


def leaks(text: str, tokens: set[str]) -> bool:
    haystack = normalize(text)
    return any(token in haystack for token in tokens)


# ---------------------------------------------------------------- 1 回の実行

def run(hub: Path, *, max_pages: int | None = None, max_memories: int | None = None,
        now: dt.datetime | None = None) -> dict:
    hub = Path(hub)
    conf = settings(hub)
    if not conf["enabled"]:
        return {"state": "disabled"}
    paths = kd.wiki_paths(hub)
    if paths is None:
        return {"state": "no-wiki"}
    now = now or _now()
    conf = dict(conf, max_pages=max_pages or conf["max_pages"], max_memories=max_memories or conf["max_memories"])
    lock = layout.at(hub, LOCK)
    try:
        with runner.result_export_lock(lock):
            return _run(hub, *paths, conf, now)
    except OSError as error:
        if isinstance(error, BlockingIOError) or error.errno in (11, 33, 35):
            return {"state": "locked"}
        raise


def _run(hub: Path, vault: Path, wiki: Path, conf: dict, now: dt.datetime) -> dict:
    try:
        ledger = load_ledger(hub)
    except ValueError:
        # 台帳を作り直すと却下の記録を失い、同じ提案を出し直す。壊れた台帳は残して止める。
        result = {"state": "error", "failed": ["ledger"], "withdrawn": 0, "hold": ""}
        found = [("ledger", LEDGER)]
        audit_shared(hub, wiki, {}, {}, set(), found, result)
        result["warnings"] = dict(Counter(kind for kind, _ in found))
        return result
    stamp = now.isoformat(timespec="seconds")
    today = now.date()
    found: list[tuple[str, str]] = []
    result = {"state": "done", "pages": 0, "memories": 0, "proposals": {"public": 0, "private": 0},
              "rejected": 0, "resolved": 0, "remaining": {"pages": 0, "memories": 0}, "failed": [],
              "missing": 0, "withdrawn": 0, "restored": 0, "hold": ""}
    if not wiki.is_dir():
        return {**result, "state": "no-wiki"}
    try:
        intake.ensure_gitignore(wiki, intake.WIKI_IGNORE)
    except (OSError, ValueError):
        found.append(("private", "wiki"))
        record_warnings(ledger, found, stamp)
        save_ledger(hub, ledger)
        return {**result, "warnings": {"private": 1}}
    collect_rejections(wiki, ledger, stamp, result, found)
    # 読み取りに失敗した層は処理しない（片方の失敗でもう片方は止めない）。失敗した層の対象は欠落の印も付けない。
    scanned: dict[str, dict] = {}
    for phase, scan in (("wiki", scan_pages), ("ltm", scan_memories)):
        try:
            scanned[phase] = scan(wiki, found)
        except (OSError, ValueError) as exc:
            print(f"knowledge_curate: {phase} を読めません ({type(exc).__name__})", file=sys.stderr)
            found.append(("failed", phase))
            result["failed"].append(phase)
    pages, memories = scanned.get("wiki", {}), scanned.get("ltm", {})
    effective_visibility(wiki, pages, found)
    tokens = private_tokens(pages, memories)
    private_ok: list[bool | None] = [None]

    def private_ready() -> bool:
        if private_ok[0] is None:
            private_ok[0] = prepare_private(wiki)
            if not private_ok[0]:
                found.append(("private", "private/" + FOLDER))
        return private_ok[0]

    # 共有の提案は、提案を作る・見直す前に、対象が今も共有と確かめられるかを照合して退避する。
    blocked = guard_shared(hub, wiki, ledger, pages, scanned, tokens, found, stamp, conf, result, private_ready)
    writer = NoteWriter(wiki, vault, ledger, stamp, conf, tokens, found, result, private_ready, blocked)
    bonus = learned_bonus(ledger)
    for phase, step in (("wiki", lambda: curate_wiki(wiki, vault, pages, ledger, conf, now, today, bonus, writer, result)),
                        ("ltm", lambda: curate_memories(memories, pages, ledger, conf, now, today, bonus, writer, result))):
        if phase not in scanned:
            continue
        try:
            step()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            print(f"knowledge_curate: {phase} の処理に失敗しました ({type(exc).__name__})", file=sys.stderr)
            found.append(("failed", phase))
            result["failed"].append(phase)
    mark_missing(ledger, scanned, found, result)
    audit_shared(hub, wiki, ledger["proposals"], pages, tokens, found, result)
    if any(kind == "withdraw_failed" for kind, _ in found):
        result["hold"] = "withdraw_failed"
        ledger["hold"] = {"reason": "withdraw_failed", "at": stamp, "mode": "shadow"}
    elif any(kind == "leak" for kind, _ in found):
        ledger["hold"] = {"reason": "leak", "at": stamp, "mode": "shadow"}
        result["hold"] = "leak"
    elif result["hold"] == "withdraw" and ledger.get("hold", {}).get("reason") != "leak":
        ledger["hold"] = {"reason": "withdraw", "at": stamp, "mode": "shadow"}
    prune(ledger, stamp)
    record_warnings(ledger, found, stamp)
    save_ledger(hub, ledger)
    result["warnings"] = dict(Counter(kind for kind, _ in found))
    return result


def collect_rejections(wiki: Path, ledger: dict, stamp: str, result: dict, found: list) -> None:
    """提案ノートの curate_reject: true を台帳の却下にする。ノートが無い・読めないときは何もしない（却下扱いにしない）。"""
    for key, row in ledger["proposals"].items():
        if not row.get("note"):
            continue
        path = wiki / row["note"]
        try:
            kd._no_links(wiki, path)
            if row["visibility"] == "private" and path.exists():
                intake.verify_private_git_path(path)
        except (OSError, ValueError):
            found.append(("private" if row["visibility"] == "private" else "note", key))
            continue
        if not path.exists():
            continue
        read = _read(path)
        if read is None:
            found.append(("unreadable", "note:" + key))
            continue
        if note_owner(read[0]) != key:
            found.append(("invalid", "note:" + key))
        elif row["state"] == "open" and rejected(read[0]):
            row.update(state="rejected", closed_at=stamp)
            result["rejected"] += 1


class NoteWriter:
    """提案を台帳に残し、提案ノートを書く。却下済みの同じキーは書かない。"""

    def __init__(self, wiki, vault, ledger, stamp, conf, tokens, found, result, private_ready, blocked=frozenset()):
        self.wiki, self.vault, self.ledger, self.stamp, self.conf = wiki, vault, ledger, stamp, conf
        self.tokens, self.found, self.result, self.private_ready = tokens, found, result, private_ready
        # 共有の提案を退避できなかった対象。台帳の対象の区分を進めない（共有の提案と食い違わせない）。
        self.blocked = set(blocked)
        # 非共有語を収集しきれない回は共有の発行を保留し、既存の提案先を変更しない。
        self.scan_complete = not any(kind in ("failed", "invalid", "unreadable") and not target.startswith("note:")
                                    for kind, target in found)
        self.wiki_ready = not any(target == "wiki" or target.startswith("wiki:") for _, target in found)

    def propose(self, kind: str, targets: list[dict], title: str, lines: list[str]) -> str:
        """書けた・既にある・却下済みなら提案キー、書けなければ ""（対象の処理済みを進めない）。"""
        key = proposal_key(kind, targets)
        visibility = strictest(targets)
        row = self.ledger["proposals"].get(key)
        if row and row["state"] == "rejected":
            return key
        if row and row["state"] == "open":
            # 共有のまま残った提案を、非共有になった対象の提案として使い回さない。
            return "" if row["visibility"] == "public" and visibility != "public" else key
        if visibility == "public" and not self.scan_complete:
            return ""
        if visibility == "private" and not self.private_ready():
            return ""
        rel = note_path(key, kind, visibility)
        path = self.wiki / rel
        created_at = self.stamp
        existing = None
        try:
            kd._no_links(self.wiki, path)
            if visibility == "private":
                intake.verify_private_git_path(path)
            if path.exists():
                read = _read(path)
                if read is None or note_owner(read[0]) != key:
                    self.found.append(("note", key))
                    return ""
                # 台帳保存前に中断した場合、元の作成日時で再現できる提案だけを取り込む。
                created_at = parse_front(read[0])[0].get("created_at")
                if not isinstance(created_at, str):
                    self.found.append(("note", key))
                    return ""
                dt.datetime.fromisoformat(created_at)
                existing = read[0]
            text = render_note(key, kind, visibility, targets, title, lines, created_at,
                               model_allowed(self.conf, visibility))
            if visibility == "public" and leaks(text, self.tokens):
                self.found.append(("leak", key))
                return ""
            if existing is not None and existing != text:
                self.found.append(("note", key))
                return ""
            if existing is None:
                intake._atomic_write(path, text.encode("utf-8"))
        except (OSError, ValueError):
            self.found.append(("note", key))
            return ""
        self.ledger["proposals"][key] = {
            "kind": kind, "state": "open", "visibility": visibility,
            "targets": sorted([t["identity"], t["version"]] for t in targets),
            "note": rel, "note_hash": _sha(text), "created_at": created_at, "closed_at": "",
            "model_input": "allowed" if model_allowed(self.conf, visibility) else "blocked"}
        self.result["proposals"][visibility] += 1
        return key


def retag(text: str, visibility: str, model: str) -> str:
    """提案ノートの frontmatter の区分・モデル入力の印・区分タグだけを付け替える（本文と手書きはそのまま）。"""
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return text
    other = "private" if visibility == "public" else "public"
    for number, line in enumerate(lines[1:], 1):
        if line.strip() == "---":
            break
        if re.fullmatch(r"visibility:\s*\w+\s*", line):
            lines[number] = f"visibility: {visibility}"
        elif re.fullmatch(r"model_input:\s*\w+\s*", line):
            lines[number] = f"model_input: {model}"
        elif line.startswith("tags:"):
            lines[number] = line.replace(f'"goalie/{other}"', f'"goalie/{visibility}"')
    return "\n".join(lines)


def guard_shared(hub: Path, wiki: Path, ledger: dict, pages: dict, scanned: dict, tokens: set[str], found: list,
                 stamp: str, conf: dict, result: dict, private_ready) -> set[str]:
    """共有の提案のうち、対象が今回の走査で「実在して共有」と確かめられないものを、提案を作る前に非共有へ退避する。

    退避は提案ノートを private/curate/ へ移し、台帳の区分を非共有にする（却下・手書きは保つ）。対象が非共有になった・
    private/ へ移動した・見つからないときは shadow の維持（hold）を残す。対象を確かめられない・見つからない
    だけの退避は、版と区分（共有）が同じまま戻り、ノートが退避したときのままなら、共有へ自動で戻す。
    退避できなかった提案の対象を返す（台帳の対象の区分を進めない）。"""
    unseen = {target for kind, target in found if kind in ("unreadable", "invalid")}
    git_failed = ("private", "git") in found
    complete = ("wiki" in scanned and not git_failed
                and not any(kind in ("failed", "invalid", "unreadable") and not target.startswith("note:")
                            for kind, target in found))
    blocked: set[str] = set()
    for key, row in sorted(ledger["proposals"].items()):
        moved = any(i.startswith("wiki:") and _private_copy(wiki, i[5:]) for i, _ in row["targets"])
        if row.get("withdrawn"):
            if moved:
                row["withdrawn"]["reason"] = "private"
            if complete and row["state"] in ("open", "rejected"):
                restore_note(wiki, key, row, pages, tokens, found, result)
                if row["visibility"] == "public":
                    continue
            # 復帰の書き込み後、台帳保存前に中断した場合は公開側も再照合する。
            public_rel = note_path(key, row["kind"], "public")
            public = wiki / public_rel
            try:
                kd._no_links(wiki, public)
                present = public.exists()
            except (OSError, ValueError):
                found.append(("note", key))
                continue
            if present:
                record = row["withdrawn"]
                pending = dict(row, note=public_rel)
                reason = record["reason"]
                if not git_failed and any(i in pages and pages[i]["visibility"] != "public"
                                          for i, _ in row["targets"]):
                    reason = "private"
                if not withdraw_note(hub, wiki, key, pending, reason, stamp, conf, private_ready, found, result):
                    blocked.update(i for i, _ in row["targets"])
                    continue
                # 退避時のハッシュを保ち、中断後の編集を自動で公開しない。
                record["reason"] = reason
        if row["visibility"] == "public":
            reasons = ["private"] if moved else []
            for ident, _ in row["targets"]:
                page = pages.get(ident)
                if git_failed or "wiki" not in scanned or ident in unseen or not ident.startswith("wiki:"):
                    reasons.append("unverified")
                elif page is None:
                    reasons.append("missing")
                elif page["visibility"] != "public":
                    reasons.append("private")
            if reasons:
                reason = max(reasons, key=WITHDRAW_REASONS.index)
                if not withdraw_note(hub, wiki, key, row, reason, stamp, conf, private_ready, found, result):
                    blocked.update(ident for ident, _ in row["targets"])
    return blocked


def withdraw_note(hub: Path, wiki: Path, key: str, row: dict, reason: str, stamp: str, conf: dict, private_ready,
                  found: list, result: dict) -> bool:
    model = "allowed" if conf.get("allow_private_model") is True else "blocked"
    src = wiki / row["note"]
    dest_rel = note_path(key, row["kind"], "private")
    dest = wiki / dest_rel
    record = {"reason": reason, "at": stamp, "hash": ""}
    try:
        kd._no_links(wiki, src)
        present = src.exists() or src.is_symlink()
    except (OSError, ValueError):
        found.append(("withdraw_failed", key))      # リンクを通った先は動かさない。共有のまま残る提案として止める
        return False
    if present:
        try:
            if not private_ready():
                raise ValueError("private")
            kd._no_links(wiki, dest)
            intake.verify_private_git_path(dest)
            if dest.exists() or dest.is_symlink() or src.is_symlink() or not src.is_file():
                raise ValueError("note")
            src.replace(dest)
        except (OSError, ValueError):
            if not quarantine_anywhere(wiki, src, hub):
                found.append(("withdraw_failed", key))
                return False
            row.update(state="resolved", closed_at=row.get("closed_at") or stamp)
        else:
            read = _read(dest)
            if read is not None:
                text = retag(read[0], "private", model)
                try:
                    if text != read[0]:
                        intake._atomic_write(dest, text.encode("utf-8"))
                except OSError:
                    text = read[0]
                record["hash"] = _sha(text)
                if _sha(read[0]) == row.get("note_hash"):
                    row["note_hash"] = _sha(text)
            else:
                record["hash"] = "unreadable"
        found.append(("withdraw", key))
        result["withdrawn"] += 1
        if reason != "unverified":
            result["hold"] = result["hold"] or "withdraw"
    row.update(visibility="private", note=dest_rel, model_input=model, withdrawn=record)
    return True


def restore_note(wiki: Path, key: str, row: dict, pages: dict, tokens: set[str], found: list, result: dict) -> None:
    """一時的な欠落・確認不能で退避した提案だけを、版と区分が退避前と同じなら共有へ戻す。"""
    record = row["withdrawn"]
    if record["reason"] not in ("missing", "unverified"):
        return
    for ident, version in row["targets"]:
        page = pages.get(ident)
        if page is None or page["version"] != version or page["visibility"] != "public":
            return
    src = wiki / row["note"]
    dest_rel = note_path(key, row["kind"], "public")
    dest = wiki / dest_rel
    written = False
    try:
        kd._no_links(wiki, src)
        kd._no_links(wiki, dest)
        if dest.exists() or dest.is_symlink():
            # 公開側だけ残った場合は退避時の区分に戻して内容を照合し、台帳の更新を完了する。
            if src.exists() or src.is_symlink() or dest.is_symlink() or not dest.is_file():
                return
            read = _read(dest)
            if (read is None or note_owner(read[0]) != key or leaks(read[0], tokens)
                    or _sha(retag(read[0], "private", row.get("model_input", "blocked"))) != record["hash"]):
                return
            if row.get("note_hash") == record["hash"]:
                row["note_hash"] = _sha(read[0])
        elif record["hash"]:
            read = _read(src) if src.is_file() and not src.is_symlink() else None
            if read is None or _sha(read[0]) != record["hash"] or note_owner(read[0]) != key:
                return                       # 退避の後に手が入ったノートは非共有のまま
            text = retag(read[0], "public", "allowed")
            if leaks(text, tokens):
                return
            intake._atomic_write(dest, text.encode("utf-8"))
            written = True
            src.unlink()
            if row.get("note_hash") == record["hash"]:
                row["note_hash"] = _sha(text)
        elif src.exists() or src.is_symlink():
            return
    except (OSError, ValueError):
        if written:
            dest.unlink(missing_ok=True)
        found.append(("note", key))
        return
    row.update(visibility="public", note=dest_rel, model_input="allowed")
    row.pop("withdrawn")
    result["restored"] += 1


WIKI_KINDS = tuple(kind for kind in KINDS if not kind.startswith("sublimate_"))
SUBLIMATE_KINDS = ("sublimate_new", "sublimate_merge")


def close_stale(ledger: dict, wiki: Path, ident: str, keep: set[str], stamp: str, result: dict,
                kinds: tuple[str, ...], found: list) -> bool:
    """対象を見直した結果、もう当てはまらない提案（版が変わった・所見が消えた）を片付ける。

    見直した側（整理か昇華か）の種別だけを片付ける。ノートは goalie が書いたまま（ハッシュが一致）なら消す。
    人が手を入れたノートは残す。却下の記録は残す。"""
    before = len(found)
    for key, row in ledger["proposals"].items():
        if (row["state"] != "open" or key in keep or row["kind"] not in kinds
                or ident not in {t[0] for t in row["targets"]}):
            continue
        path = wiki / row["note"]
        try:
            kd._no_links(wiki, path)
            if path.exists():
                if row["visibility"] == "private":
                    intake.verify_private_git_path(path)
                read = _read(path)
                if read is None:
                    found.append(("unreadable", "note:" + key))
                    continue
                if note_owner(read[0]) == key and _sha(read[0]) == row.get("note_hash"):
                    path.unlink()
        except (OSError, ValueError):
            found.append(("note", key))
            continue
        row.update(state="resolved", closed_at=stamp)
        result["resolved"] += 1
    return len(found) == before


def curate_wiki(wiki, vault, pages, ledger, conf, now, today, bonus, writer, result) -> None:
    pending = [ident for ident, page in pages.items() if due(ledger, page, now, conf["recheck_days"])]
    latest = {i: pages[i]["mtime"] for i in pending}
    oldest = {}
    for ident in pending:
        row = ledger["targets"].get(ident)
        oldest[ident] = (_stamp_ts(row.get("checked_at", "")) if row and row["hash"] == pages[ident]["version"]
                         else pages[ident]["mtime"])
    limit = conf["max_pages"]
    chosen = allocate(pending, latest, oldest, bonus, limit, ledger["backlog_next"])
    if limit == 1 and pending:
        ledger["backlog_next"] = not ledger["backlog_next"]
    ctx = {"wiki": wiki, "index": index_links(wiki), "tags": registered_tags(wiki), "names": vault_names(vault),
           "titles": {normalize(n) for p in pages.values() for n in [p["title"], *p["aliases"]] if n}}
    groups = group_findings(pages)
    for ident in chosen:
        page = pages[ident]
        findings = page_findings(page, ctx, conf, today)
        findings += [f for f in groups if ident in {t["identity"] for t in f["targets"]}]
        keys, ok = set(), ident not in writer.blocked
        for finding in findings:
            title, lines = describe_finding(finding, vault)
            key = writer.propose(finding["kind"], finding["targets"], title, lines)
            if key:
                keys.add(key)
            else:
                ok = False
        if ok and writer.wiki_ready and close_stale(
                ledger, wiki, ident, keys, writer.stamp, result, WIKI_KINDS, writer.found):
            ledger["targets"][ident] = {"hash": page["version"], "visibility": page["visibility"],
                                        "checked_at": writer.stamp, "missing": False}
            result["pages"] += 1
    result["remaining"]["pages"] = len(pending) - result["pages"]


def curate_memories(memories, pages, ledger, conf, now, today, bonus, writer, result) -> None:
    if not writer.scan_complete:
        return
    candidates = memory_candidates(memories, pages, today)
    # 既に昇華された記憶、無効になった記憶の案は片付ける。入力が欠落した回は判断を保留する。
    inactive = (memories.keys() - candidates.keys()) & ledger["targets"].keys()
    for ident in sorted(inactive):
        if "subject" in ledger["targets"][ident] and close_stale(
                ledger, writer.wiki, ident, set(), writer.stamp, result, SUBLIMATE_KINDS, writer.found):
            ledger["targets"][ident].pop("subject", None)
    pending = []
    partners = {}
    for key, memory in candidates.items():
        page = same_subject(memory, pages)
        partners[key] = page
        subject = [page["identity"], page["version"]] if page else []
        row = ledger["targets"].get(key, {})
        if row.get("subject") != subject or due(ledger, memory, now, 10 ** 5):
            pending.append(key)
    epoch = lambda day: dt.datetime.combine(day, dt.time()).timestamp() if day else 0.0  # noqa: E731
    latest = {k: max(epoch(candidates[k]["updated"]), candidates[k]["mtime"]) for k in pending}
    oldest = {k: epoch(candidates[k]["created"]) or candidates[k]["mtime"] for k in pending}
    # 同点なら点の高い記憶を先に。学習の補助点（却下の履歴）は処理順だけに使う。
    order_bonus = {k: bonus.get(k, 0.0) * 100 + candidates[k]["score"] for k in pending}
    limit = conf["max_memories"]
    chosen = allocate(pending, latest, oldest, order_bonus, limit, ledger["memory_backlog_next"])
    if limit == 1 and pending:
        ledger["memory_backlog_next"] = not ledger["memory_backlog_next"]
    for key in chosen:
        memory = candidates[key]
        page = partners[key]
        title, lines = describe_sublimation(memory, page, writer.vault)
        kind = "sublimate_merge" if page is not None else "sublimate_new"
        targets = [memory] + ([page] if page is not None else [])
        proposal = writer.propose(kind, targets, title, lines)
        if proposal and close_stale(
                ledger, writer.wiki, key, {proposal}, writer.stamp, result, SUBLIMATE_KINDS, writer.found):
            ledger["targets"][key] = {"hash": memory["version"], "visibility": "private",
                                      "subject": [page["identity"], page["version"]] if page else [],
                                      "checked_at": writer.stamp, "missing": False}
            result["memories"] += 1
    result["remaining"]["memories"] = len(pending) - result["memories"]


def mark_missing(ledger: dict, scanned: dict, found: list, result: dict) -> None:
    """台帳にあって今回見つからない対象には印を付けるだけ（削除扱いにしない。提案も消さない）。

    読めない・形式不正で見えなかった対象と、読み取りに失敗した層の対象は、消えたとは言えないので印も付けない。
    記憶は ID を読めなかったファイルがあると、どの記憶が見えなかったか分からないので、その回は印を付けない。"""
    unseen = {target for kind, target in found if kind in ("unreadable", "invalid")}
    blind_ltm = "ltm" not in scanned or any(t.startswith(("ltm-path:", "ltm:")) for t in unseen)
    for ident, row in ledger["targets"].items():
        layer = ident.split(":", 1)[0]
        if layer not in scanned or (layer == "ltm" and blind_ltm):
            continue
        present = ident in scanned[layer]
        if not present and ident not in unseen and not row.get("missing"):
            row["missing"] = True
            result["missing"] += 1
        elif present and row.get("missing"):
            row["missing"] = False


def verified_targets(text: str, meta: dict, pages: dict) -> bool:
    """render_note の固定出典を全件照合し、版の全桁から提案キーも再現する。"""
    kind = meta.get("proposal_kind")
    if not isinstance(kind, str) or meta.get("visibility") != "public":
        return False
    # parse_front はリスト内の辞書を扱わないので、生成した形式だけを読む。
    front = text.split("\n---", 1)[0].splitlines()
    if front.count("targets:") != 1:
        return False
    lines = iter(front[front.index("targets:") + 1:])
    targets = []
    for line in lines:
        if not line.startswith((" ", "\t")):
            break
        if not line.startswith("  - id: "):
            return False
        try:
            ident = json.loads(line.removeprefix("  - id: "))
        except ValueError:
            return False
        page = pages.get(ident) if isinstance(ident, str) else None
        if not page or page["visibility"] != "public":
            return False
        if next(lines, None) != f'    version: "{page["version"][:16]}"':
            return False
        targets.append(page)
    return bool(targets) and proposal_key(kind, targets) == meta.get("proposal")


def audit_shared(hub: Path, wiki: Path, proposals: dict, pages: dict, tokens: set[str], found: list,
                 result: dict) -> None:
    """台帳保存前に中断した提案も照合する。台帳破損時は照合済みの対象がない。"""
    folder = wiki / FOLDER
    if folder.is_symlink():
        found.append(("note", FOLDER))
        return
    if not folder.is_dir():
        return
    known = {r["note"]: key for key, r in proposals.items()}
    try:
        paths = list(folder.iterdir())
    except OSError:
        found.append(("unreadable", FOLDER))
        result["hold"] = "withdraw_failed"
        found.append(("withdraw_failed", FOLDER))
        return
    for path in paths:
        if path.suffix.lower() != ".md":
            continue
        read = _read(path) if path.is_file() and not path.is_symlink() else None
        if read is None:
            if path.relative_to(wiki).as_posix() not in known:
                found.append(("unreadable", "note:" + path.name))
            continue
        text = read[0]
        parsed = parse_front(text)
        meta = parsed[0] if parsed else {}
        key = meta.get("proposal")
        owner = key if _ours(meta) and isinstance(key, str) else None
        registered = owner and known.get(path.relative_to(wiki).as_posix()) == owner
        unverified = (_ours(meta) and not registered and not verified_targets(text, meta, pages))
        leak = bool(tokens) and leaks(text, tokens)
        if leak:
            found.append(("leak", owner or path.name))
        if unverified or leak:
            if not quarantine_anywhere(wiki, path, hub, allow_root=not unverified):
                found.append(("withdraw_failed", owner or path.name))
                result["hold"] = "withdraw_failed"
            elif unverified:
                found.append(("withdraw", owner or path.name))
                result["withdrawn"] += 1
                result["hold"] = result["hold"] or "withdraw"


def quarantine_anywhere(wiki: Path, path: Path, hub: Path, *, allow_root: bool = True) -> bool:
    """提案フォルダが使えない場合も、Git 除外を確認できる非共有側へ退避する。退避できなければ False。"""
    private = wiki / "private"
    for directory in ((private / FOLDER, private) if allow_root else (private / FOLDER,)):
        try:
            kd._no_links(wiki, directory)
            intake.ensure_gitignore(private, intake.INBOX_IGNORE)
            directory.mkdir(parents=True, exist_ok=True)
            quarantine_note(path, directory)
            return True
        except (OSError, ValueError):
            continue
    directory = hub / ".goalie" / "curate-quarantine"
    try:
        kd._no_links(hub, directory)
        directory.mkdir(parents=True, exist_ok=True)
        intake.ensure_gitignore(directory, intake.INBOX_IGNORE)
        quarantine_note(path, directory)
        return True
    except (OSError, ValueError):
        pass
    return False


def quarantine_note(path: Path, directory: Path) -> None:
    """既存の退避先を上書きせず、手編集・文字コードを含めファイルごと移す。"""
    with tempfile.NamedTemporaryFile(dir=directory, prefix="leak-", suffix=".md", delete=False) as tmp:
        dest = Path(tmp.name)
    try:
        intake.verify_private_git_path(dest)
        try:
            path.replace(dest)
            return
        except OSError as exc:
            if exc.errno != errno.EXDEV or path.is_symlink():
                raise
        # ハブと Wiki が別のファイルシステムなら、保存内容を照合してから元を外す。
        data = path.read_bytes()
        with dest.open("wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        if dest.read_bytes() != data:
            raise ValueError("退避内容の不一致")
    except (OSError, ValueError):
        dest.unlink()
        raise
    if path.read_bytes() != data:
        raise ValueError("退避中に提案が変更されました")
    path.unlink()


def prune(ledger: dict, stamp: str) -> None:
    """片付いた提案は KEEP_DAYS で外す。却下は、対象の版が変わって効かなくなったものだけを外す。"""
    current = {ident: row["hash"] for ident, row in ledger["targets"].items() if not row.get("missing")}
    for key in list(ledger["proposals"]):
        row = ledger["proposals"][key]
        if row["state"] == "resolved" and _older(row.get("closed_at", ""), stamp):
            del ledger["proposals"][key]
        elif row["state"] == "rejected":
            # 却下日ではなく、旧版になった日から保持期間を数える。
            if any(current.get(i) != v for i, v in row["targets"]):
                if _older(row.setdefault("superseded_at", stamp), stamp):
                    del ledger["proposals"][key]
            else:
                row.pop("superseded_at", None)


def describe(result: dict) -> str:
    """結果の要約。標準出力は Dagu のログに残るので、件数と種別だけにする（対象の名前・パスは出さない）。"""
    state = result["state"]
    if state == "disabled":
        return "ナレッジの整理は無効です（knowledge_curate.enabled が false）"
    if state == "no-wiki":
        return "Obsidian の vault・Wiki が無いので、ナレッジの整理はしません"
    if state == "locked":
        return "ほかの整理の実行が動いています"
    if state == "error":
        message = "ナレッジの整理の台帳を読めません。台帳はそのまま残しています（Today の警告を見てください）"
        if result.get("hold"):
            message += f"。共有の提案を {result['withdrawn']} 件退避し、shadow を維持します"
            if result["hold"] == "withdraw_failed":
                message += "（要確認・共有停止未完了）"
        return message
    made = result["proposals"]
    out = [f"整理: ページ {result['pages']} 件を確認、昇華: 記憶 {result['memories']} 件を確認、"
           f"提案 {made['public'] + made['private']} 件（共有 {made['public']}・非共有 {made['private']}）"
           "（shadow: Wiki と記憶には書き込みません）"]
    rest = result["remaining"]
    if rest["pages"] or rest["memories"]:
        out.append(f"残り ページ {rest['pages']} 件・記憶 {rest['memories']} 件は次の回に続けます")
    if result["rejected"] or result["resolved"]:
        out.append(f"却下 {result['rejected']} 件・片付いた提案 {result['resolved']} 件")
    if result["missing"]:
        out.append(f"見つからなくなった対象 {result['missing']} 件（削除扱いにせず印だけ残しました）")
    if result.get("withdrawn") or result.get("restored"):
        out.append(f"共有の提案の退避 {result.get('withdrawn', 0)} 件・共有へ戻した提案 {result.get('restored', 0)} 件")
    if result.get("hold") == "withdraw_failed":
        out.append("要確認・共有停止未完了のため shadow を維持します")
    elif result.get("hold") == "leak":
        out.append("非共有の漏れを見つけたので、shadow を維持する印を台帳に残しました")
    elif result.get("hold"):
        out.append("共有の提案の出典または版を確認できないため、提案を非共有へ退避し、shadow を維持する印を台帳に残しました")
    for kind, count in sorted(result.get("warnings", {}).items()):
        out.append(f"警告: {WARNING_LABELS[kind]} {count} 件")
    return "\n".join(out)


def failed(result: dict) -> bool:
    """成功扱いにしない結果か（台帳の破損・段の失敗・警告がある）。"""
    return result["state"] == "error" or bool(result.get("warnings"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Wiki の整理と記憶の昇華の候補を少しずつ提案する（shadow）")
    parser.add_argument("--dir", required=True, help="ハブのフォルダ")
    commands = parser.add_subparsers(dest="command", required=True)
    go = commands.add_parser("run", help="未処理のページと記憶を上限まで見て、提案ノートを書く")
    go.add_argument("--max-pages", type=int, help=f"1 回に見る Wiki のページ数（既定 {MAX_PAGES}）")
    go.add_argument("--max-memories", type=int, help=f"1 回に見る昇華候補の記憶の数（既定 {MAX_MEMORIES}）")
    go.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        for name, value in (("max_pages", args.max_pages), ("max_memories", args.max_memories)):
            _, low, high = LIMITS[name]
            if value is not None and not low <= value <= high:
                raise ValueError(f"--{name.replace('_', '-')} は {low}〜{high} で指定してください")
        result = run(Path(args.dir), max_pages=args.max_pages, max_memories=args.max_memories)
        print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else describe(result))
        if result["state"] == "locked":
            return EXIT_LOCKED
        return EXIT_ERROR if failed(result) else EXIT_OK
    except (OSError, ValueError) as exc:
        print(f"knowledge_curate: 実行できません ({type(exc).__name__})", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
