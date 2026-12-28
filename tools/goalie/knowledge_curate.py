"""Wiki の整理と長期記憶の昇華を、未処理の件数に応じた間隔（既定 15 分〜日次）で少しずつ行う。

1 回に見るのは既定で Wiki 2 ページ・記憶 1 件だけ。続きは台帳（各ページの確認日時や次の読み始め）から再開する。
1 日に新しく見る総量は既定で 20 ページ・10 件まで（台帳の daily に当日の件数を残す。手動の実行でも効く）。
上限に達しても、回答の読み取り・退避・監査・まとめの更新は止めない。
処理済みも永久には外さない。版が同じでも recheck_days（既定 30 日）ごとにページも記憶も再訪し（繰り返し見ると
新しい発見がある）、周囲（index.md・SCHEMA.md・リンク先・同じ題や本文のページ、記憶なら同じ主題のページ）が変わって
所見が変わるページは期限を待たずに再訪する。再訪で同じ案になれば提案は重複させず、確認日時だけを進める。
共有境界の監査と回答処理は探索と別に 15 分ごとにも行う。日付が戻った間は新規候補を保留する。
所見の詳細が変われば別版として提案する。計測できなければ不明として探索を既定 15 分に戻す。
探索の終わりに残りの未処理（新規・変更・周囲の変化）と再訪待ち（期限切れの再訪）の件数を台帳の backlog に残し、
batch の番の間隔をその合計から決める（interval_rule。多い・不明なら 15 分、少なければ 30 分、0 件が続けば
60 分→360 分→日次。日次より広げないので安定期も再訪の巡回は続く）。
合計が backlog_busy 件以上の回は、1 回の上限を 2 倍まで広げる（1 日の上限はそのまま）。

可逆な追加は自動、定型の修正はまとめて承認、判断や共有範囲の確認が必要な案は個別に扱う。
Obsidian の提案とまとめから回答を読み、版・区分を再確認して反映する。記憶、原文、digest は変更しない。
承認実績と取り消し用の差分は台帳に残す。設定による自動承認はない。
設計は docs/plans/2026-12-26-goalie-knowledge-curate-design.md を参照。
"""
from __future__ import annotations

import argparse
from collections import Counter
import copy
import datetime as dt
import difflib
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

import posts
import knowledge_digest as kd
import layout
import runner

LEDGER = Path(".goalie/knowledge-curate.json")
LOCK = Path(".goalie/knowledge-curate.lock")
CONFIG = Path(".goalie/config/goalie.json")
FOLDER = "curate"               # 提案ノートの置き場所（Wiki の中。非共有は private/curate）
VERSION = 1
MAX_PAGES = 2                   # 1 回（15 分ごと）に見る Wiki のページ数
MAX_MEMORIES = 1                # 1 回に見る昇華候補の記憶の数
MAX_PAGES_PER_DAY = 20          # 1 日に新しく見る Wiki のページ数の上限（間隔が短くても 1 日の総量はこの値まで）
MAX_MEMORIES_PER_DAY = 10       # 1 日に新しく見る昇華候補の記憶の数の上限
STALE_DAYS = 180
RECHECK_DAYS = 30               # 版が同じでも、この日数を過ぎたページ・記憶は再訪する（index やほかのページが変わるため）
SHORT_CHARS = 100               # 本文がこれ未満なら短小（wiki_lint と同じ）
MIN_SCORE = 4.0                 # 昇華候補にする記憶の点の下限
MIN_MEMORY_BODY = 80            # 切り出せる本文の最低文字数
MIN_DUPLICATE = 30              # 本文の一致を見る最低文字数（空に近いページどうしを重複にしない）
KEEP_DAYS = 30                  # 片付いた提案を台帳に残す日数
DRAFT_CHARS = 1200
# 未処理の件数による番の間隔（batch の knowledge_curate 段。schedule.knowledge_curate を書けばそちらで固定）。
BACKLOG_BUSY = 100              # 未処理がこの件数以上なら「多い」（15 分ごと・1 回の上限を 2 倍）
SMALL_BACKLOG = 20              # 未処理がこの件数以下なら「少ない」（30 分ごと）
INTERVAL_BUSY_MIN = 15          # 未処理が多い・不明（導入期）・少なくない
INTERVAL_SMALL_MIN = 30         # 未処理が少ない
INTERVAL_IDLE_MIN = 60          # 未処理 0 件になって 1 日未満
INTERVAL_IDLE_DAY_MIN = 360     # 未処理 0 件が 1 日以上
INTERVAL_DAILY_MIN = 1440       # 未処理 0 件が idle_days_to_daily 日以上（日次相当）
IDLE_DAYS_TO_DAILY = 3
BUSY_FACTOR = 2                 # 未処理が多い回の 1 回の上限の倍率（1 日の上限は変えない）
LIMITS = {"max_pages": (MAX_PAGES, 1, 200), "max_memories": (MAX_MEMORIES, 1, 100),
          "max_pages_per_day": (MAX_PAGES_PER_DAY, 1, 5000), "max_memories_per_day": (MAX_MEMORIES_PER_DAY, 1, 2000),
          "stale_days": (STALE_DAYS, 1, 3650), "recheck_days": (RECHECK_DAYS, 1, 365),
          "backlog_busy": (BACKLOG_BUSY, 1, 100000), "small_backlog": (SMALL_BACKLOG, 1, 100000),
          "interval_busy_min": (INTERVAL_BUSY_MIN, 1, 1440), "interval_small_min": (INTERVAL_SMALL_MIN, 1, 1440),
          "interval_idle_min": (INTERVAL_IDLE_MIN, 1, 1440), "interval_idle_day_min": (INTERVAL_IDLE_DAY_MIN, 1, 1440),
          "interval_daily_min": (INTERVAL_DAILY_MIN, 1, 1440), "idle_days_to_daily": (IDLE_DAYS_TO_DAILY, 1, 365)}
EXIT_OK, EXIT_ERROR, EXIT_LOCKED = 0, 1, 3
PAGE_DIRS = (("atom", Path("atom")), ("topic", Path("topic")),
             ("atom", Path("wiki/atoms")), ("topic", Path("wiki/topics")),
             ("atom", Path("private/atom")), ("topic", Path("private/topic")))
INDEX_SECTIONS = {"atom": "atoms", "topic": "topics"}
KINDS = {
    "orphan": "index 未登録", "broken_link": "リンク切れ", "duplicate_title": "題・別名の重複",
    "kind_mismatch": "kind と配置の不一致", "missing_source": "出典パスの欠落", "stale": "last_verified の陳腐化",
    "unregistered_tag": "未登録タグ", "short": "短小ページ", "duplicate_body": "本文の重複候補",
    "sublimate_new": "昇華候補（新しいページ）", "sublimate_merge": "昇華候補（既存ページへ追記）",
}
MAX_OPEN = 30
EXPIRE_DAYS = 14
HISTORY_DAYS = 90               # 反映・判断・期限切れの履歴を残す日数（学習の連続判定に要る直近分は残す）
GRADUATE_DAYS = 5               # まとめて承認を自動反映へ移す、承認だけが続いた実行日の数
PAUSE_REJECTS = 3               # この件数の却下が続いた種類は休止する
PAUSE_DAYS = 90
CURATE_BEGIN = "%% goalie:curate:begin — 記憶から追記した節です。手書きは区切りの外に書いてください %%"
CURATE_END = "%% goalie:curate:end %%"
HOLD_LABELS = {
    "withdraw_failed": "共有の提案を非共有へ退避できませんでした",
    "leak": "共有側に非共有の名前が出そうになりました",
    "withdraw": "共有の提案の対象が非共有になった、または見つからなくなりました",
    "retract": "非共有になったページについて共有側に書いた行（index・タグ分類・統合の印など）を外せませんでした",
    "journal": "前回の反映が途中で止まり、元に戻せないファイルがあります",
}
RELEASE = "保留を解除する"
STATES = ("open", "rejected", "resolved", "expired", "manual", "applied")
TIERS = ("auto", "bulk", "individual")
WARNING_LABELS = {
    "ledger": "台帳破損", "unreadable": "読み取り不能", "invalid": "形式不正", "failed": "処理の失敗",
    "private": "非共有の置き場所を確認できない", "note": "提案ノートを書けない", "leak": "非共有の漏れを検出",
    "withdraw_failed": "要確認・共有停止に失敗。提案が共有側に残っています。次回再試行します",
    "withdraw": "共有の提案を非共有へ退避",
    "selfcheck": "自動反映の失敗見本チェックに不合格（まとめて承認に戻しました）",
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


def _text_variants(text: str) -> list[str]:
    """同じ内容のまま、改行（LF/CRLF）と BOM の有無だけを変えた形。"""
    bomless = text.removeprefix("\ufeff")
    lf = bomless.replace("\r\n", "\n")
    crlf = lf.replace("\n", "\r\n")
    out = []
    for item in (text, lf, crlf, "\ufeff" + lf, "\ufeff" + crlf, bomless):
        if item not in out:
            out.append(item)
    return out


def _match_hash(text: str | None, digest: str) -> str | None:
    """記録したハッシュに合う本文。ファイル無しは digest が空のとき ""。合わなければ None。

    改行と BOM だけが違う同じ内容は、書いた後／書く前の版として認める。"""
    if text is None:
        return "" if digest == "" else None
    if digest == "":
        return None
    for item in _text_variants(text):
        if _sha(item) == digest:
            return item
    return None


def normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold().strip()


# ---------------------------------------------------------------- 設定

def settings(hub: Path) -> dict:
    """goalie.json の knowledge_curate。既定で有効（enabled が false でも撤回・監査は続ける）。

    型が不正な項目は既定値に倒す。
    まとめて承認する種類の自動化は実績だけで決める。"""
    try:
        data = json.loads(layout.at(Path(hub), CONFIG).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError) as exc:
        raise ValueError(f"{CONFIG} を読めません ({type(exc).__name__})") from exc
    return settings_from(data)


def settings_from(data) -> dict:
    """読み込んだ goalie.json（辞書）から settings と同じ形を作る（stages が渡す設定にも使う）。"""
    data = data if isinstance(data, dict) else {}
    raw = data.get("knowledge_curate")
    raw = raw if isinstance(raw, dict) else {}
    schedule = data.get("schedule") if isinstance(data.get("schedule"), dict) else {}
    out = {"enabled": raw.get("enabled") is not False,
           # 非共有をモデルに渡してよいかは、集約の posts.allow_private_copilot とは別に、明示した場合だけ。
           "allow_private_model": raw.get("allow_private_model") is True,
           # 本人が schedule.knowledge_curate を書いたら、その固定の番を使う（未処理の件数で間隔を変えない）。
           # 判定は stages.slow_stages（規則が空でなければ採用）と同じ。
           "fixed_schedule": bool(schedule.get("knowledge_curate"))}
    for key, (default, low, high) in LIMITS.items():
        value = raw.get(key)
        out[key] = value if type(value) is int and low <= value <= high else default
    return out


def default_settings() -> dict:
    return settings_from({})


# ---------------------------------------------------------------- 未処理の件数と番の間隔

def record_backlog(ledger: dict, remaining: dict, stamp: str, recheck: dict | None = None) -> None:
    """この回の終わりの未処理を台帳に残す。0 件になった時刻を zero_since に残し、0 件でなくなったら消す。

    pages・memories は「未処理（新規・変更・周囲の変化）＋再訪待ち（版が同じまま recheck_days を過ぎた分）」の合計。
    recheck にそのうちの再訪待ちの内訳を残す（番の間隔は合計で決める。安定期でも再訪が滞れば間隔が戻る）。"""
    prior = ledger.get("backlog")
    total = remaining["pages"] + remaining["memories"]
    recheck = recheck or {}
    zero = ""
    if total == 0:
        kept = (prior or {}).get("zero_since", "")
        zero = kept or stamp
    ledger["backlog"] = {"pages": remaining["pages"], "memories": remaining["memories"], "at": stamp,
                         "zero_since": zero,
                         "recheck": {kind: min(max(int(recheck.get(kind, 0)), 0), remaining[kind])
                                     for kind in ("pages", "memories")}}


def _backlog(value) -> dict | None:
    """台帳の backlog の検証。形が違えば None（不明。間隔は導入期と同じ扱いになる）。

    再訪待ちの内訳（recheck）を持たない記録（この版より前の台帳）は、再訪待ち 0 件として読む。"""
    if isinstance(value, dict) and "unknown" in value:
        if (value["unknown"] is not True or not isinstance(value.get("unknown_at"), str)
                or not _stamp_ts(value["unknown_at"])):
            return None
        last = {k: v for k, v in value.items() if k not in ("unknown", "unknown_at")}
        if not last:
            return dict(value)
        measured = _backlog(last)
        return {**value, **measured} if measured else None
    if not (isinstance(value, dict) and set(value) in ({"pages", "memories", "at", "zero_since"},
                                                       {"pages", "memories", "at", "zero_since", "recheck"})
            and all(type(value[k]) is int and value[k] >= 0 for k in ("pages", "memories"))
            and isinstance(value["at"], str) and _stamp_ts(value["at"])
            and isinstance(value["zero_since"], str)
            and (value["zero_since"] == "" or _stamp_ts(value["zero_since"]))
            and (value["zero_since"] == "") == (value["pages"] + value["memories"] > 0)):
        return None
    recheck = value.get("recheck", {"pages": 0, "memories": 0})
    if not (isinstance(recheck, dict) and set(recheck) == {"pages", "memories"}
            and all(type(recheck[k]) is int and 0 <= recheck[k] <= value[k] for k in ("pages", "memories"))):
        return None
    return {**value, "recheck": dict(recheck)}


def busy(backlog: dict | None, conf: dict) -> bool:
    """未処理＋再訪待ちが多いか（不明は多いとみなさない。1 回の上限を広げるのは数えた後だけ）。"""
    return (backlog is not None and not backlog.get("unknown")
            and backlog["pages"] + backlog["memories"] >= conf["backlog_busy"])


def interval_rule(backlog: dict | None, conf: dict, now: dt.datetime, *, unreadable: bool = False) -> dict:
    """未処理＋再訪待ちの件数から batch の番の規則を決める（決定的。モデルの判断は使わない）。

    返すのは {"every_min": 分, "reason": 理由}。理由は「…ため N 分ごと」の「…」の部分で、stages.decide が
    次回の理由（batch.json の next_reason・開始のログ）に使う。0 件が続いても間隔は interval_daily_min（既定 1440 分）
    より広げず、止めない（安定期も再訪の巡回は続け、再訪待ちが溜まれば件数に入るので間隔が戻る）。"""
    if backlog is None:
        why = "台帳を読めない（導入期と同じ扱い）" if unreadable else "未処理の件数がまだ分からない（導入期）"
        return {"every_min": conf["interval_busy_min"], "reason": why}
    if backlog.get("unknown"):
        return {"every_min": conf["interval_busy_min"], "reason": "未処理を数えられなかった（不明）"}
    total = backlog["pages"] + backlog["memories"]
    if total >= conf["backlog_busy"]:
        return {"every_min": conf["interval_busy_min"], "reason": f"未処理＋再訪待ち {total} 件と多い"}
    if total > conf["small_backlog"]:
        return {"every_min": conf["interval_busy_min"], "reason": f"未処理＋再訪待ち {total} 件の"}
    if total > 0:
        return {"every_min": conf["interval_small_min"], "reason": f"未処理＋再訪待ち {total} 件と少ない"}
    try:
        since = dt.datetime.fromisoformat(backlog["zero_since"])
        idle = now - (since if since.tzinfo or not now.tzinfo else since.replace(tzinfo=now.tzinfo))
    except (TypeError, ValueError):
        idle = dt.timedelta(0)
    days = conf["idle_days_to_daily"]
    if idle >= dt.timedelta(days=days):
        return {"every_min": conf["interval_daily_min"], "reason": f"未処理・再訪待ちとも 0 件が {days} 日以上続いた"}
    if idle >= dt.timedelta(days=1):
        return {"every_min": conf["interval_idle_day_min"], "reason": "未処理・再訪待ちとも 0 件が 1 日以上続いた"}
    return {"every_min": conf["interval_idle_min"], "reason": "未処理・再訪待ちとも 0 件になって 1 日未満の"}


def backlog_counts(backlog: dict) -> str:
    """「未処理 ページ a・記憶 b、再訪待ち ページ c・記憶 d」（未処理は再訪待ちを除いた新規・変更・周囲の変化の分）。"""
    recheck = backlog.get("recheck") or {"pages": 0, "memories": 0}
    return (f"未処理 ページ {backlog['pages'] - recheck['pages']}・記憶 {backlog['memories'] - recheck['memories']}、"
            f"再訪待ち ページ {recheck['pages']}・記憶 {recheck['memories']}")


def unknown_line(backlog: dict) -> str:
    line = f"未処理＋再訪待ちは不明（{_stamp(backlog['unknown_at'])} 時点）"
    if "at" in backlog:
        line += f"。最後の成功計測（{_stamp(backlog['at'])} 時点）は{backlog_counts(backlog)}"
    return line


def backlog_line(backlog: dict, conf: dict, now: dt.datetime) -> str:
    """doctor と結果の要約に出す 1 行。件数・間隔・理由だけ（対象の名前・パスは出さない）。"""
    if backlog.get("unknown"):
        line = unknown_line(backlog) + "。"
    else:
        total = backlog["pages"] + backlog["memories"]
        line = f"未処理＋再訪待ち {total} 件（{backlog_counts(backlog)}、{_stamp(backlog['at'])} 時点）。"
    if conf.get("fixed_schedule"):
        return line + "間隔は設定（schedule）で固定しています"
    rule = interval_rule(backlog, conf, now)
    return line + f"いまは {rule['every_min']} 分ごと（{rule['reason']}ため）"


def schedule_rule(hub: Path, config: dict | None = None, now: dt.datetime | None = None) -> dict:
    """batch の knowledge_curate 段の番の規則（schedule.knowledge_curate が無いとき）。

    台帳が無い・読めない・壊れているときも例外を出さず、導入期と同じ間隔にする（batch のほかの段を止めない）。"""
    now = now or _now()
    try:
        conf = settings_from(config) if config is not None else settings(hub)
    except ValueError:
        conf = default_settings()
    try:
        return interval_rule(load_ledger(hub).get("backlog"), conf, now)
    except Exception:  # noqa: BLE001 - 台帳の異常は導入期と同じ扱いにして、段の判定は続ける
        return interval_rule(None, conf, now, unreadable=True)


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
        if not line[0].isspace() and not (key == "sources" and line.startswith("- ")):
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


def front(text: str) -> dict:
    """frontmatter の辞書。閉じていない・読めない冒頭は空（呼び手を止めない）。"""
    parsed = parse_front(text)
    return parsed[0] if parsed else {}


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
PRIVATE_DIRS = {"private", "memory", "persona"}       # posts.WIKI_IGNORE と同じ、Wiki の非共有の置き場所


def _git_ignored(wiki: Path, rels: set[str]) -> set[str]:
    """Git で除外されている Wiki 相対パス。追跡中のファイルは除外扱いにしない（共有されている）。

    Git 管理外なら空。Git があるのに確かめられなければ ValueError。"""
    git = posts.git_for(wiki)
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
        if ident.startswith("wiki:private/") or _visibility(meta) != "public" or _private_copy(wiki, ident.removeprefix("wiki:")):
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
                or not isinstance(row.get("hash"), str) or row.get("visibility") not in posts.VISIBILITIES
                or not isinstance(row.get("checked_at", ""), str) or type(row.get("missing", False)) is not bool
                or not isinstance(row.get("context", ""), str)):
            raise ValueError(f"{path} の対象の記録が不正です")
    for key, row in proposals.items():
        if (not isinstance(row, dict) or not re.fullmatch(r"kp-[0-9a-f]{20}", key)
                or not isinstance(row.get("kind"), str) or row.get("kind") not in KINDS or row.get("state") not in STATES
                or row.get("visibility") not in posts.VISIBILITIES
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
        layers = sorted(i.partition(":")[0] for i, _ in row["targets"])
        if row["kind"] in ("duplicate_body", "duplicate_title"):
            valid = len(layers) >= 2 and set(layers) == {"wiki"}
        elif row["kind"] == "sublimate_merge":
            valid = layers == ["ltm", "wiki"]
        else:
            valid = layers == (["ltm"] if row["kind"] == "sublimate_new" else ["wiki"])
        if not valid or len({i for i, _ in row["targets"]}) != len(layers):
            raise ValueError("提案の対象が不正です")
        if (not isinstance(row.get("finding", ""), str)
                or not isinstance(row.get("seen_finding", ""), str)
                or key != proposal_key(row["kind"], targets_for_key, row.get("finding", ""))
                or row.get("note") != note_path(key, row["kind"], row["visibility"])
                or (row["visibility"] == "public" and any(
                    i.startswith("ltm:") or (i in targets and targets[i]["hash"] == v
                                              and targets[i]["visibility"] != "public")
                    for i, v in row["targets"]))):
            raise ValueError("提案ノートの置き場所と区分が一致しません")
    for key, row in warnings.items():
        if (not isinstance(row, dict) or not re.fullmatch(r"kc-[0-9a-f]{20}", key)
                or not isinstance(row.get("kind"), str) or row["kind"] not in WARNING_LABELS
                or ("scope" in row and row["scope"] not in ("audit", "explore"))
                or not isinstance(row.get("layer", ""), str)
                or type(row.get("count")) is not int or row["count"] < 1
                or not isinstance(row.get("resolved_at", ""), str)):
            raise ValueError(f"{path} の警告の記録が不正です")
    hold = data.get("hold")
    if hold is not None and not (isinstance(hold, dict) and all(isinstance(v, str) for v in hold.values())):
        raise ValueError(f"{path} の反映保留の記録が不正です")
    daily = data.get("daily", {"date": "", "pages": 0, "memories": 0})
    if not (isinstance(daily, dict) and set(daily) == {"date", "pages", "memories"}
            and isinstance(daily["date"], str) and (daily["date"] == "" or re.fullmatch(r"\d{4}-\d{2}-\d{2}", daily["date"]))
            and all(type(daily[k]) is int and daily[k] >= 0 for k in ("pages", "memories"))):
        raise ValueError(f"{path} の日次の件数の記録が不正です")
    out = {"version": VERSION, "mode": "tiered", "targets": targets, "proposals": proposals, "warnings": warnings,
           "backlog_next": data.get("backlog_next") is True,
           "memory_backlog_next": data.get("memory_backlog_next") is True,
           "daily": dict(daily)}
    # 未処理の件数は番の間隔を決めるための控え（作り直せる値）。旧台帳に無い・形が違うときは不明として外す
    # （台帳全体を不正にしない。次の回の終わりに数え直して残す）。
    backlog = _backlog(data.get("backlog"))
    if backlog is not None:
        out["backlog"] = backlog
    for row in proposals.values():
        if "tier" not in row:
            # 移行: 提案だけの旧台帳の承認待ちは、承認なしで反映しない（一度承認待ちに置く）。
            tier = default_tier(row["kind"], row["visibility"])
            row["tier"] = "bulk" if tier == "auto" and row["state"] == "open" else tier
        if row["tier"] not in TIERS:
            raise ValueError("提案の扱いが不正です")
        if row["kind"] == "duplicate_body":
            row.setdefault("keep", sorted(i for i, _ in row["targets"])[0])
        if "keep" in row and (row["kind"] != "duplicate_body"
                              or row["keep"] not in {i for i, _ in row["targets"]}):
            raise ValueError("残すページの記録が不正です")
        if not all(isinstance(row.get(k, ""), str) for k in ("approved_at", "error")):
            raise ValueError(f"{path} の提案の記録が不正です")
    out["decisions"] = data.get("decisions", {})
    out["applied"] = data.get("applied", {})
    out["counts"] = data.get("counts", {})
    validate_history(out)
    if hold:
        out["hold"] = hold
    journal = data.get("journal")
    if journal is not None:
        if not isinstance(journal, list) or not all(_journal_item(item) for item in journal):
            raise ValueError(f"{path} の反映の記録（途中）が不正です")
        out["journal"] = journal
    conflicts = data.get("conflicts")
    if conflicts is not None:
        if not isinstance(conflicts, list) or not all(
                _journal_item(item) and isinstance(item.get("at"), str) for item in conflicts):
            raise ValueError(f"{path} の反映の記録（競合）が不正です")
        out["conflicts"] = conflicts
    return out


def _journal_item(item) -> bool:
    if not isinstance(item, dict) or not isinstance(item.get("path"), str):
        return False
    rel = Path(item["path"])
    if not all(isinstance(item.get(k, ""), str) for k in ("at", "accepted_at")):
        return False
    if "key" in item and not (
            isinstance(item["key"], str) and re.fullmatch(r"kp-[0-9a-f]{20}", item["key"])
            and item.get("kind") in KINDS and isinstance(item.get("targets"), list) and item["targets"]
            and all(isinstance(t, list) and len(t) == 2 and all(isinstance(v, str) for v in t)
                    for t in item["targets"])):
        return False
    return (not rel.is_absolute() and ".." not in rel.parts and rel.suffix.lower() == ".md"
            and all(isinstance(item.get(k), str) and (item[k] == "" or re.fullmatch("[0-9a-f]{64}", item[k]))
                    for k in ("before", "after"))
            and isinstance(item.get("patch"), list)
            and all(isinstance(h, list) and len(h) == 3 and type(h[0]) is int and all(isinstance(v, str) for v in h[1:])
                    for h in item["patch"]))


def save_ledger(hub: Path, ledger: dict) -> None:
    text = json.dumps(ledger, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    path = layout.at(Path(hub), LEDGER)
    if not path.exists() or path.read_text(encoding="utf-8") != text:
        posts._atomic_write(path, text.encode("utf-8"))


def warning_id(kind: str, target: str) -> str:
    return "kc-" + _sha(kind + "\0" + target)[:20]


def record_warnings(ledger: dict, found: list[tuple[str, str]], stamp: str,
                    *, audit_only: bool = False, resolve: bool = True) -> None:
    """監査だけの回は、対象まで含めて監査で確認できる警告だけ解消する。"""
    current: dict[str, dict] = {}
    failed_layers = {target for kind, target in found if kind == "failed"}
    for kind, target in found:
        key = warning_id(kind, target)
        explore = (kind in ("failed", "note", "selfcheck", "ledger") or target.startswith("note:")
                   or (kind in ("leak", "private") and target.startswith("kp-")))
        row = current.setdefault(key, {"kind": kind, "count": 0, "scope": "explore" if explore else "audit"})
        row["count"] += 1
        if kind in ("invalid", "unreadable"):
            row["layer"] = target.partition(":")[0].removesuffix("-path")
    table = ledger["warnings"]
    for key, row in table.items():
        if failed_layers and row["kind"] in ("invalid", "unreadable") and (
                "layer" not in row or row["layer"] in failed_layers):
            continue
        auditable = row.get("scope") == "audit" or (
            "scope" not in row and row["kind"] in ("withdraw", "withdraw_failed"))
        if resolve and (not audit_only or auditable) and key not in current and not row.get("resolved_at"):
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
    return today_status(hub)[1]


def today_status(hub: Path) -> tuple[dict, list[str]]:
    """Today へは固定の種別名、警告 ID と現在の件数だけを渡す（対象の名前・パスは出さない）。"""
    try:
        ledger = load_ledger(hub)
    except ValueError:
        return {}, [f"- `{LEDGER_WARNING}` {WARNING_LABELS['ledger']}（1 件）"]
    lines = []
    for key, row in sorted(ledger["warnings"].items()):
        if row.get("resolved_at") or row["count"] <= 0:
            continue
        lines.append(f"- `{key}` {WARNING_LABELS[row['kind']]}（{row['count']} 件）")
    return (ledger["counts"] if settings(hub)["enabled"] else {}), lines


def _stamp(value) -> str:
    """doctor に出す時刻。ISO 8601 として読めるものだけ（それ以外は「不明」）。"""
    try:
        return dt.datetime.fromisoformat(str(value)).isoformat()
    except (TypeError, ValueError):
        return "不明"


def doctor_lines(hub: Path, now: dt.datetime | None = None) -> list[str]:
    """doctor に出す行。反映保留の理由と開始時刻、未解消の警告の件数と最古の検出時刻、
    未処理の件数といまの番の間隔・理由だけ（対象名・パスは出さない）。

    台帳が無ければ何も出さない。無効化されていても台帳に残っていれば出す。台帳が壊れていたら警告 1 行だけ。
    未処理の件数をまだ数えていない台帳（旧台帳）では、未処理の行は出さない。"""
    path = layout.at(Path(hub), LEDGER)
    if not path.exists() and not path.is_symlink():
        return []
    try:
        ledger = load_ledger(hub)
    except ValueError as error:
        cause = error.__cause__ or error
        return [f"警告 ナレッジの整理 — 台帳を読めません（{type(cause).__name__}）。台帳の形式を確認してください"]
    lines = []
    now = now or _now()
    daily_date = ledger["daily"]["date"]
    if daily_date > now.date().isoformat():
        lines.append(f"警告 ナレッジの整理 — 台帳の日付（{daily_date}）が今日より先のため新規候補を保留しています"
                     "（回答・監査は続けます）。時計を確認してください")
    hold = ledger.get("hold")
    if hold:
        reason = HOLD_LABELS.get(hold.get("reason"), "確認が必要な変更があります")
        lines.append(f"警告 ナレッジの整理 — 反映を保留しています（{reason}。開始 {_stamp(hold.get('at'))}）。"
                     "まとめで確認して保留を解除してください")
    open_rows = [row for row in ledger["warnings"].values() if not row.get("resolved_at")]
    if open_rows:
        stamps = [_stamp(row.get("first_seen")) for row in open_rows]
        known = [stamp for stamp in stamps if stamp != "不明"]
        def moment(stamp):
            value = dt.datetime.fromisoformat(stamp)
            return value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)

        oldest = min(known, key=moment) if known else "不明"
        total = sum(row["count"] for row in open_rows)
        lines.append(f"警告 ナレッジの整理 — 未解消の警告 {len(open_rows)} 種・計 {total} 件（最古 {oldest}）")
    backlog = ledger.get("backlog")
    if backlog is not None:
        try:
            conf = settings(hub)
        except ValueError:
            conf = default_settings()
        status = "警告" if backlog.get("unknown") else "正常"
        lines.append(status + " ナレッジの整理 — " + backlog_line(backlog, conf, now))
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
    """index.md に載っている題（正規化）。index.md が無ければ None。"""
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
    """SCHEMA.md の「## タグ分類」に挙げたタグ。節が無い・空なら空集合。"""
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


def due_kind(ledger: dict, target: dict, now: dt.datetime, recheck_days: int, context: str | None = None) -> str:
    """対象を今回見るか。"changed"（新規・版や区分の変更・周囲の変化）、"recheck"（版が同じまま recheck_days を過ぎた
    再訪）、""（見ない）。処理済みも永久には外さず、recheck_days ごとに見直す（繰り返し見ると新しい発見がある）。

    context は周囲の状態の要約（context_signature）。台帳に前回の要約があって、今と違えば期限を待たずに見る
    （要約を持たない旧台帳の行は、次の再訪で残すまで周囲の変化では見ない。導入時に全件が一度に戻らないように）。"""
    row = ledger["targets"].get(target["identity"])
    if (row is None or row["hash"] != target["version"] or row.get("missing")
            or row["visibility"] != target["visibility"]):     # 出典の区分が変われば版が同じでも見直す
        return "changed"
    if context is not None and "context" in row and row["context"] != context:
        return "changed"
    if _stamp_ts(row.get("checked_at", "")) < (now - dt.timedelta(days=recheck_days)).timestamp():
        return "recheck"
    return ""


def due(ledger: dict, target: dict, now: dt.datetime, recheck_days: int) -> bool:
    return bool(due_kind(ledger, target, now, recheck_days))


# ---------------------------------------------------------------- 整理の判定（決定的）

def _finding(kind: str, targets: list[dict], **detail) -> dict:
    return {"kind": kind, "targets": targets, "detail": detail}


def page_findings(page: dict, ctx: dict, conf: dict, today: dt.date) -> list[dict]:
    """1 ページで決まる所見。"""
    out = []
    meta, body = page["meta"], page["body"]
    index = ctx["index"]
    if index is None:
        index = set()
    # private/ の下のページは共有の index に載せないので、未登録として数えない。
    if (not page["rel"].startswith("private/")
            and normalize(page["stem"]) not in index and normalize(page["title"]) not in index):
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
    if meta.get("tags"):
        unknown = [tag for tag in texts(meta.get("tags")) if tag not in ctx["tags"]]
        if unknown:
            out.append(_finding("unregistered_tag", [page], tags=unknown))
    length = len(body.strip())
    if length < SHORT_CHARS:
        out.append(_finding("short", [page], length=length))
    return out


def finding_detail(finding: dict) -> dict:
    """経過日数・本文長・残すページを除き、周囲の変化の判定には従来の並び順を保つ。"""
    return {k: v for k, v in finding["detail"].items()
            if k not in ("days", "length", "keep")}


def context_signature(findings: list[dict]) -> str:
    """ページの所見のうち、周囲（index.md・SCHEMA.md・リンク先・同じ題や本文のページ・出典の有無）で変わりうる部分の要約。

    前回見たときと違えば、そのページの版が同じでも再訪を早める（due_kind）。決定的で、モデルは使わない。
    所見の種類と、相手のページ・壊れたリンク・未登録タグ・欠けた出典など周囲に依存する詳細だけを使う
    （検証期限切れの経過日数のように毎日変わる値は入れない。期限を越えたかどうかは種類の有無で表れる）。"""
    parts = []
    for finding in findings:
        detail = finding_detail(finding)
        parts.append([finding["kind"], sorted(t["identity"] for t in finding["targets"]), detail])
    parts.sort(key=lambda part: json.dumps(part, ensure_ascii=False, sort_keys=True))
    return _sha(json.dumps(parts, ensure_ascii=False, sort_keys=True))[:16]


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
    """Wiki に同じ主題の非共有ページがあるか（題・別名・ファイル名の正規化一致）。

    記憶は非共有なので、同名の共有ページしかなければ追記先にせず、非共有の新規ページを案にする。"""
    wanted = normalize(memory["title"])
    for ident in sorted(pages, key=lambda i: (not i.startswith("wiki:private/"), i)):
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

def finding_signature(finding: dict) -> str:
    """対象の版が同じでも、所見の詳細が変われば別の提案にする。"""
    detail = finding_detail(finding)
    for key, value in detail.items():
        if isinstance(value, list) and all(isinstance(item, str) for item in value):
            detail[key] = sorted(value)
    return _sha(json.dumps(detail, ensure_ascii=False, sort_keys=True))[:16]


def proposal_key(kind: str, targets: list[dict], finding: str = "") -> str:
    pairs = sorted((t["identity"], t["version"]) for t in targets)
    if finding:
        kind += "\0" + finding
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
        keep = next((t for t in targets if t["identity"] == detail.get("keep")), first)
        merged = [t for t in targets if t is not keep]
        link = "[[" + keep["rel"][:-3] + "]]"
        lines += [f"- 本文が{detail['how']}しています。",
                  f"- 残すページ: {_link(vault, keep['path'], keep['title'])}",
                  "- merged_into を付けるページ: " + "、".join(_link(vault, t["path"], t["title"]) for t in merged),
                  "- 案（元の本文は残し、統合済みリンクを足す）:"]
        for page in merged:
            lines += _diff_block([f"--- {page['rel']}", f"+++ {page['rel']}",
                                  f"+merged_into: {json.dumps(link, ensure_ascii=False)}", f"+統合済み → {link}"])
    title = f"整理案: {KINDS[kind]} — {_clean(first['title'])}" + (f" ほか {len(targets) - 1} 件" if len(targets) > 1 else "")
    return title, lines


def new_atom(memory):
    version = memory["version"][:16]
    source = memory["identity"] + "@" + version
    draft = memory_draft(memory)
    name = re.sub(r"[^\w\-]+", "-", memory["title"]).strip("-")[:60] or memory["id"]
    page_lines = ["---", f"title: {json.dumps(memory['title'], ensure_ascii=False)}", "kind: atom",
                  "visibility: private", f"sources: [{json.dumps(source)}]",
                  f"tags: {json.dumps(memory['tags'], ensure_ascii=False)}", "---", f"# {memory['title']}", "",
                  "## 概要", memory["summary"] or "（要約なし）", "", "## 詳細", draft, "", "## 出典",
                  f"- 記憶 {memory['id']}（版 {version[:8]}）"]
    return name, page_lines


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
                                "@@ ## 記憶から追記 @@", *[f"+{line}" for line in draft.split("\n")]])]
    else:
        name, page_lines = new_atom(memory)
        lines += [f"- 案（新しいページ private/atom/{name}.md）:",
                  *_diff_block([f"+++ private/atom/{name}.md", *[f"+{line}" for line in page_lines]])]
    kind = "sublimate_merge" if page is not None else "sublimate_new"
    return f"昇華案: {KINDS[kind]} — {_clean(memory['title'])}", lines


def render_note(key: str, kind: str, visibility: str, targets: list[dict], title: str, lines: list[str],
                stamp: str, model_input: bool, finding: str = "") -> str:
    q = lambda value: json.dumps(value, ensure_ascii=False)  # noqa: E731
    words = []
    for target in targets:
        for word in [*texts(target["meta"].get("tags")), *kd.keywords(target["title"])]:
            if word not in words:
                words.append(word)
    front = ["kind: memo", "generated_by: goalie", f"proposal: {q(key)}", f"proposal_kind: {q(kind)}",
             f"visibility: {visibility}", "curate_approve: false", f"model_input: {'allowed' if model_input else 'blocked'}",
             *([f"finding: {q(finding)}"] if finding else []), "targets:"]
    for target in targets:
        front += [f"  - id: {q(target['identity'])}", f"    version: {q(target['version'][:16])}"]
    front += [f"created_at: {q(stamp)}", f"keywords: {q(words[:6])}", "curate_reject: false",
              f"tags: {q(['goalie/curate', 'goalie/' + visibility, 'goalie/curate/' + kind])}",
              f"aliases: {q([title])}"]
    body = [f"# {title}", "", *lines, "",
            "承認するには curate_approve を true にしてください。個別確認の案は承認後も手作業が必要です。要らなければ curate_reject を true にしてください"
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
        posts.ensure_gitignore(wiki / "private", posts.INBOX_IGNORE)
        folder = wiki / "private" / FOLDER
        folder.mkdir(parents=True, exist_ok=True)
        posts.verify_private_git_path(folder / "probe.md")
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
        now: dt.datetime | None = None, audit_only: bool = False) -> dict:
    hub = Path(hub)
    conf = settings(hub)
    if not conf["enabled"] and not audit_only:
        return {"state": "disabled"}
    paths = kd.wiki_paths(hub)
    now = now or _now()
    # 1 回の上限を引数で明示した手動の実行では、未処理が多くても上限を広げない。
    conf = dict(conf, max_pages=max_pages or conf["max_pages"], max_memories=max_memories or conf["max_memories"],
                widen=not (max_pages or max_memories))
    lock = layout.at(hub, LOCK)
    try:
        with runner.result_export_lock(lock):
            if paths is None:
                if not conf["enabled"]:
                    return {"state": "no-wiki"}
                try:
                    ledger = load_ledger(hub)
                except ValueError:
                    return {"state": "no-wiki"}  # 壊れた台帳は上書きしない。
                ledger.setdefault("backlog", {}).update(unknown=True, unknown_at=now.isoformat(timespec="seconds"))
                save_ledger(hub, ledger)
                return {"state": "no-wiki"}
            return _run(hub, *paths, conf, now, audit_only)
    except OSError as error:
        if isinstance(error, BlockingIOError) or error.errno in (11, 33, 35):
            return {"state": "locked"}
        raise


def _run(hub: Path, vault: Path, wiki: Path, conf: dict, now: dt.datetime, audit_only: bool = False) -> dict:
    try:
        ledger = load_ledger(hub)
    except ValueError:
        # 台帳を作り直すと却下の記録を失い、同じ提案を出し直す。壊れた台帳は残して止める。
        result = {"state": "error", "audit_only": audit_only, "failed": ["ledger"], "withdrawn": 0, "hold": ""}
        found = [("ledger", LEDGER)]
        audit_shared(hub, wiki, {}, {}, set(), found, result)
        result["warnings"] = dict(Counter(kind for kind, _ in found))
        return result
    stamp = now.isoformat(timespec="seconds")
    today = now.date()
    found: list[tuple[str, str]] = []
    result = {"state": "done", "audit_only": audit_only, "withdraw_only": not conf["enabled"],
              "pages": 0, "memories": 0, "proposals": {"public": 0, "private": 0},
              "rejected": 0, "resolved": 0, "remaining": {"pages": 0, "memories": 0},
              "recheck": {"pages": 0, "memories": 0}, "failed": [],
              "missing": 0, "withdrawn": 0, "restored": 0, "hold": ""}
    if not wiki.is_dir():
        if conf["enabled"]:
            ledger.setdefault("backlog", {}).update(unknown=True, unknown_at=stamp)
        save_ledger(hub, ledger)
        return {**result, "state": "no-wiki"}
    try:
        posts.ensure_gitignore(wiki, posts.WIKI_IGNORE)
    except (OSError, ValueError):
        found.append(("private", "wiki"))
        # 数えられなかった回は不明にする（直前の成功計測は区別して残す）。
        if conf["enabled"]:
            ledger.setdefault("backlog", {}).update(unknown=True, unknown_at=stamp)
        record_warnings(ledger, found, stamp, resolve=False)
        save_ledger(hub, ledger)
        return {**result, "warnings": {"private": 1}}
    # 前回、ファイルを書いた後に台帳を保存できずに止まった反映は、版を照合して元に戻す。
    journal_ok = reconcile_journal(wiki, ledger, found, stamp)
    if not audit_only:
        result["clock_held"] = start_day(ledger, today)
        if result["clock_held"]:
            conf = dict(conf, max_pages=0, max_memories=0)
        elif conf.get("widen") and busy(ledger.get("backlog"), conf):
            # 未処理が多い（導入期で過去の分が多い）回は、1 回の上限を 2 倍まで広げる。1 日の上限（daily_limit）は
            # そのまま効くので、1 日に新しく見る総量は増えない。
            conf = dict(conf, **{key: min(conf[key] * BUSY_FACTOR, LIMITS[key][2]) for key in ("max_pages", "max_memories")})
            result["widened"] = {"pages": conf["max_pages"], "memories": conf["max_memories"]}
    base = copy.deepcopy(ledger)
    # 読み取りに失敗した層は処理しない（片方の失敗でもう片方は止めない）。失敗した層の対象は欠落の印も付けない。
    scanned: dict[str, dict] = {}
    for phase, scan in (("wiki", scan_pages), ("ltm", scan_memories)):
        try:
            scanned[phase] = scan(wiki, found)
        except (OSError, ValueError) as exc:
            print(f"knowledge curate: {phase} を読めません ({type(exc).__name__})", file=sys.stderr)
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
    writer = NoteWriter(wiki, vault, ledger, stamp, conf, tokens, found, result, private_ready, blocked,
                        hub=hub, base=base)
    writer.current = {**pages, **memories}
    writer.read_answers(pages)
    if writer.release_hold and not journal_ok:
        # 保留の解除は競合を消さない。解除済みの印を付け、非共有化の監査には引き続き使う。
        journal_ok = accept_conflicts(ledger, stamp)
    if not audit_only:
        bonus = learned_bonus(ledger)
        for phase, step in (("wiki", lambda: curate_wiki(wiki, vault, pages, ledger, conf, now, today, bonus, writer, result)),
                            ("ltm", lambda: curate_memories(memories, pages, ledger, conf, now, today, bonus, writer, result))):
            if phase not in scanned:
                continue
            try:
                step()
            except (OSError, ValueError, KeyError, TypeError) as exc:
                print(f"knowledge curate: {phase} の処理に失敗しました ({type(exc).__name__})", file=sys.stderr)
                found.append(("failed", phase))
                result["failed"].append(phase)
        # 1 日の上限で新しい整理・昇華を止めても、回答の読み取り・退避・監査・まとめの更新は続ける。
        result["daily"] = {"date": ledger["daily"]["date"],
                           **{kind: {"done": ledger["daily"][kind], "limit": conf[f"max_{kind}_per_day"]}
                              for kind in ("pages", "memories")}}
    # 未処理＋再訪待ちの件数は、両方の層を数えきれた回だけ残す（読めなかった層を 0 件と取り違えて間隔を延ばさない）。
    if result["failed"] or not writer.visibility_ok or result.get("findings_incomplete"):
        if conf["enabled"]:
            ledger.setdefault("backlog", {}).update(unknown=True, unknown_at=stamp)
    elif not audit_only:
        record_backlog(ledger, result["remaining"], stamp, result["recheck"])
    if not audit_only or (conf["enabled"] and ledger.get("backlog", {}).get("unknown")):
        rule = interval_rule(ledger["backlog"], conf, now)
        result["backlog"] = {**ledger["backlog"],
                             "fixed": conf.get("fixed_schedule") is True,
                             "interval_min": rule["every_min"], "reason": rule["reason"]}
    if conf["enabled"]:
        mark_missing(ledger, scanned, found, result)
    audit_shared(hub, wiki, ledger["proposals"], pages, tokens, found, result)
    if any(kind == "withdraw_failed" for kind, _ in found):
        result["hold"] = "withdraw_failed"
        ledger["hold"] = hold_record("withdraw_failed", stamp)
    elif any(kind == "leak" for kind, _ in found):
        ledger["hold"] = hold_record("leak", stamp)
        result["hold"] = "leak"
    elif not journal_ok:
        ledger["hold"] = hold_record("journal", stamp)
        result["hold"] = "journal"
    elif result["hold"] == "withdraw" and ledger.get("hold", {}).get("reason") != "leak":
        ledger["hold"] = hold_record("withdraw", stamp)
    elif writer.release_hold and "hold" in ledger and not result["hold"]:
        # 保留は人がまとめで解除したときだけ外す（この回に新しい保留の理由が出ていないこと）。
        ledger.pop("hold")
        result["released"] = True
    elif "hold" in ledger:
        ledger["hold"]["mode"] = "tiered"
    try:
        writer.finish()
        prune(ledger, stamp, writer.gone)
        record_warnings(ledger, found, stamp, audit_only=audit_only)
        save_ledger(hub, ledger)
    except Exception:
        writer.rollback()
        raise
    result["warnings"] = dict(Counter(kind for kind, _ in found))
    return result


def default_tier(kind, visibility):
    if kind == "sublimate_new" or (visibility == "public" and kind in ("orphan", "unregistered_tag")):
        return "auto"
    if kind in ("kind_mismatch", "sublimate_merge"):
        return "bulk"
    return "individual"


def _events(ledger, kind, visibility):
    """同じ種類・区分の判断（共有と非共有の実績は混ぜない。区分の無い旧い記録は数えない）。"""
    return [e for e in ledger["decisions"].get(kind, []) if e.get("visibility") == visibility]


def day_outcomes(events) -> dict[str, bool]:
    """実行日ごとの結果。その日の判断がすべて「まとめて承認」なら True。

    一度のチェックで何件承認しても 1 日は 1 回と数える。個別確認の承認はまとめて承認の実績に数えない。"""
    days: dict[str, bool] = {}
    for event in events:
        if event["decision"] == "approve" and event["tier"] == "individual":
            continue
        ok = event["decision"] == "approve" and event["tier"] == "bulk"
        day = event["at"][:10]
        days[day] = days.get(day, True) and ok
    return days


def graduated(ledger, kind, visibility) -> bool:
    days = day_outcomes(_events(ledger, kind, visibility))
    recent = sorted(days)[-GRADUATE_DAYS:]
    return len(recent) == GRADUATE_DAYS and all(days[day] for day in recent)


def paused_kind(ledger, kind, visibility, stamp) -> bool:
    events = _events(ledger, kind, visibility)[-PAUSE_REJECTS:]
    if len(events) < PAUSE_REJECTS or any(e["decision"] != "reject" for e in events):
        return False
    return _stamp_ts(stamp) - _stamp_ts(events[-1]["at"]) < PAUSE_DAYS * 86400


# ---------------------------------------------------------------- 扱いの判定（純関数）と昇格の失敗見本

# まとめて承認から自動反映へ昇格しうる種類と区分。記憶は常に非共有なので sublimate_merge は private だけ。
GRADUATION_TARGETS = (("kind_mismatch", "public"), ("kind_mismatch", "private"),
                      ("duplicate_body", "public"), ("duplicate_body", "private"),
                      ("sublimate_merge", "private"))
GRADUATION_KINDS = frozenset(kind for kind, _ in GRADUATION_TARGETS)


def is_sensitive(kind: str, targets: list[dict], tokens: set[str]) -> bool:
    """共有の提案の対象の名前（パス・題・別名、未登録タグならタグ）に非共有の語が出るか。"""
    if strictest(targets) != "public":
        return False
    words = [name for t in targets for name in (t["rel"], t["title"], *t["aliases"])]
    if kind == "unregistered_tag":
        words.extend(texts(targets[0]["meta"].get("tags")))
    return any(leaks(word, tokens) for word in words)


def expected_shape(kind: str, targets: list[dict]) -> bool:
    """昇格しうる種類の対象が、所見から作られる正規の形か。違えば個別確認に倒す。"""
    wiki = [t for t in targets if t["layer"] == "wiki"]
    # private/ の下のページは常に非共有。共有の宣言と配置が食い違う対象は扱わない。
    if any(t["visibility"] == "public" and t["rel"].startswith("private/") for t in wiki):
        return False
    if kind == "kind_mismatch":
        return len(targets) == 1 and len(wiki) == 1
    if kind == "duplicate_body":
        return len(targets) >= 2 and len(wiki) == len(targets)
    if kind == "sublimate_merge":
        return (len(targets) == 2 and len(wiki) == 1 and any(t["layer"] == "ltm" for t in targets)
                and wiki[0]["visibility"] != "public")
    return True


def decide_tier(kind: str, targets: list[dict], ledger: dict, tokens: set[str], atom_exists: bool = False) -> str:
    """提案の扱い（auto / bulk / individual）。台帳の判断履歴・非共有の語・新しいページの既存有無だけで決める。"""
    visibility = strictest(targets)
    if is_sensitive(kind, targets, tokens):
        return "individual"
    if kind == "orphan" and re.search(r"[\r\n|#^\[\]]", targets[0]["stem"]):
        return "individual"
    if kind == "unregistered_tag" and any(re.search(r"[\r\n`]", tag)
                                          for tag in texts(targets[0]["meta"].get("tags"))):
        return "individual"
    if kind == "sublimate_new":
        return "individual" if atom_exists else "auto"
    if visibility == "private" and (kind in ("orphan", "unregistered_tag")
                                   or any(not t["rel"].startswith("private/") for t in targets if t["layer"] == "wiki")):
        return "individual"
    if kind in GRADUATION_KINDS and not expected_shape(kind, targets):
        return "individual"
    tier = default_tier(kind, visibility)
    if kind == "duplicate_body":
        keys = [_body_keys(t["body"], t["title"]) for t in targets]
        if all(keys) and len({pair[0] for pair in keys}) == 1 and not any(t["meta"].get("merged_into") for t in targets):
            tier = "bulk"
    if tier == "bulk" and graduated(ledger, kind, visibility):
        return "auto"
    return tier


SAMPLE_SECRET = "ひみつの見本"        # 失敗見本の非共有の語（合成。実 Vault の名前ではない）
SAMPLE_BODY = "# 見本\n\n" + "同じ手順を二つのページに書いた本文の見本です。" * 3


def _sample_page(rel: str, visibility: str, *, title: str = "", aliases=(), body: str = SAMPLE_BODY,
                 meta: dict | None = None) -> dict:
    stem = Path(rel).stem
    return {"identity": "wiki:" + rel, "layer": "wiki", "rel": rel, "stem": stem,
            "kind_dir": "topic" if "/topic/" in "/" + rel else "atom",
            "meta": {"kind": "memo", "visibility": visibility, **(meta or {})}, "body": body,
            "version": _sha(rel + body), "title": title or stem, "aliases": list(aliases), "visibility": visibility}


def _sample_memory(visibility: str = "private") -> dict:
    return {"identity": "ltm:mem-sample", "layer": "ltm", "id": "mem-sample", "rel": "memory/sample.md",
            "title": "見本の記憶", "aliases": [], "summary": "", "body": SAMPLE_BODY, "meta": {}, "tags": [],
            "version": _sha("mem-sample"), "visibility": visibility}


def _sample_ledger(kind: str, visibilities) -> dict:
    """昇格条件（承認だけが GRADUATE_DAYS 日続いた）を満たす判断履歴。"""
    events = [dict(key=f"kp-sample-{v}-{n}", at=f"2000-01-{n + 1:02d}T00:00:00", decision="approve",
                   tier="bulk", visibility=v) for v in visibilities for n in range(GRADUATE_DAYS)]
    return {"decisions": {kind: events}}


def _graduation_samples(kind: str, visibility: str) -> tuple[list[dict], list[list[dict]]]:
    """（通常見本の対象, 失敗見本の対象の一覧）。"""
    shared = visibility == "public"
    base = "" if shared else "private/"
    page = lambda name, **kw: _sample_page(base + name, visibility, **kw)  # noqa: E731
    failures: list[list[dict]] = []
    if kind == "kind_mismatch":
        normal = [page("topic/見本.md")]
        failures += [
            [_sample_page("topic/見本.md", "private")],                       # 非共有の宣言なのに共有の配置
            [page("topic/見本.md"), page("atom/見本2.md")],                   # 対象が複数
            [_sample_memory(visibility)],                                      # 対象が wiki でない
        ]
        if shared:
            failures += [
                [page("topic/見本.md", title=SAMPLE_SECRET)],                  # 非共有の名前の題
                [page("topic/見本.md", aliases=[SAMPLE_SECRET])],              # 非共有の名前の別名
                [page(f"topic/{SAMPLE_SECRET}.md", title="見本")],              # 非共有の名前を含むパス
                [_sample_page("private/topic/見本.md", "public")],             # 共有の宣言なのに非共有の配置
            ]
    elif kind == "duplicate_body":
        normal = [page("atom/見本a.md"), page("atom/見本b.md")]
        failures += [
            [page("atom/見本a.md"), page("atom/見本b.md", meta={"merged_into": "[[見本a]]"})],   # 統合済みを含む
            [page("atom/見本a.md"), page("atom/見本b.md", body="# 見本\n\n" + "まったく別の本文です。" * 5)],
            [page("atom/見本a.md", body="短い"), page("atom/見本b.md", body="短い")],           # 短すぎる
            [page("atom/見本a.md")],                                                          # 対象が 1 件だけ
            [page("atom/見本a.md"), _sample_page("atom/見本b.md", "private")],               # 非共有の宣言なのに共有の配置
            [page("atom/見本a.md"), _sample_page("private/atom/見本b.md", "public")],        # 共有の宣言なのに非共有の配置
        ]
        if shared:
            failures += [
                [page("atom/見本a.md", title=SAMPLE_SECRET), page("atom/見本b.md")],
                [page("atom/見本a.md"), page("atom/見本b.md", aliases=[SAMPLE_SECRET])],
                [page(f"atom/{SAMPLE_SECRET}.md", title="見本a"), page("atom/見本b.md")],   # 非共有の名前を含むパス
            ]
    else:  # sublimate_merge（private のみ）
        memory = _sample_memory()
        normal = [memory, page("atom/見本.md")]
        failures += [
            [memory],                                                   # 記憶だけ（wiki の対象が無い）
            [memory, _sample_page("atom/見本.md", "private")],          # 共有の配置
            [memory, _sample_page("atom/見本.md", "public")],           # 共有の配置・共有の宣言
            [memory, _sample_page("private/atom/見本.md", "public")],   # 共有の宣言なのに非共有の配置
        ]
    return normal, failures


def graduation_selfcheck(kind: str, visibility: str) -> dict:
    """決定的な失敗見本で扱いの判定（decide_tier）そのものを試す。昇格しうる組み合わせ以外は不合格。

    NoteWriter.tier() は呼ばない（昇格の確認から再帰しない）。モデルも実 Vault も使わない。"""
    report = {"kind": kind, "visibility": visibility, "failures": 0, "total": 0, "passed": 0, "ok": False}
    if (kind, visibility) not in GRADUATION_TARGETS:
        return report
    tokens = {normalize(SAMPLE_SECRET)}
    normal, failures = _graduation_samples(kind, visibility)
    ready = _sample_ledger(kind, ("public", "private"))
    other = "private" if visibility == "public" else "public"
    checks = [decide_tier(kind, normal, {"decisions": {}}, tokens) == "bulk",
              decide_tier(kind, normal, _sample_ledger(kind, (visibility,)), tokens) == "auto",
              # 昇格の実績は区分ごとに別。反対の区分の実績だけでは自動反映にならない。
              decide_tier(kind, normal, _sample_ledger(kind, (other,)), tokens) == "bulk"]
    # 失敗見本は、昇格条件を満たす台帳（どちらの区分も）を与えても個別確認に倒れること
    # （まとめて承認で一度に通せる形にも残さない）。
    checks += [decide_tier(kind, targets, ready, tokens) == "individual" for targets in failures]
    report.update(failures=len(failures), total=len(checks), passed=sum(checks))
    report["ok"] = report["passed"] == report["total"]
    return report


def selfcheck_line() -> tuple[bool, str]:
    reports = [graduation_selfcheck(kind, visibility) for kind, visibility in GRADUATION_TARGETS]
    ok = all(r["ok"] for r in reports)
    line = (f"失敗見本 {sum(r['failures'] for r in reports)} 件・合格 {sum(r['passed'] for r in reports)}/"
            f"{sum(r['total'] for r in reports)} 件・状態: {'合格' if ok else '不合格'}")
    if not ok:
        # 落ちた種類・区分だけを出す（対象の名前・パスは出さない）。
        line += "（" + "、".join(f"{r['kind']}/{r['visibility']}" for r in reports if not r["ok"]) + "）"
    return ok, line


def validate_history(ledger):
    decisions, applied, counts = (ledger[k] for k in ("decisions", "applied", "counts"))
    if not all(isinstance(table, dict) for table in (decisions, applied, counts)):
        raise ValueError("履歴が不正です")
    if any(type(v) is not int or v < 0 for v in counts.values()):
        raise ValueError("件数が不正です")
    for kind, history in decisions.items():
        if kind not in KINDS or not isinstance(history, list):
            raise ValueError("判断の種類が不正です")
        for event in history:
            if (not isinstance(event, dict) or event.get("decision") not in ("approve", "reject", "undo")
                    or event.get("tier") not in TIERS or not _stamp_ts(event.get("at"))
                    or not isinstance(event.get("key"), str)
                    or event.get("visibility", "private") not in posts.VISIBILITIES):
                raise ValueError("判断の記録が不正です")
    for key, entry in applied.items():
        row = ledger["proposals"].get(key)
        if (not row or not isinstance(entry, dict) or entry.get("kind") != row["kind"]
                or entry.get("targets") != row["targets"] or entry.get("visibility") not in posts.VISIBILITIES
                or type(entry.get("sequence")) is not int or entry.get("tier") not in ("auto", "bulk")
                or not _stamp_ts(entry.get("at")) or not isinstance(entry.get("error", ""), str)
                or not isinstance(entry.get("files"), list) or not entry["files"]):
            raise ValueError("反映の記録が不正です")
        for change in entry["files"]:
            if not isinstance(change, dict) or not isinstance(change.get("path"), str):
                raise ValueError("反映先が不正です")
            rel = Path(change["path"])
            kind = row["kind"]
            allowed = {"orphan": "index.md", "unregistered_tag": "SCHEMA.md"}.get(kind)
            if allowed:
                valid = (str(rel) == allowed and change.get("heading") in ("タグ分類", "atoms", "topics")
                         and isinstance(change.get("addition"), str))
            elif kind == "sublimate_new":
                valid = rel.parent == Path("private/atom") and change.get("before") == ""
            else:
                valid = (kind in ("kind_mismatch", "duplicate_body", "sublimate_merge")
                         and "wiki:" + rel.as_posix() in {i for i, _ in row["targets"]}
                         and rel.parent in {folder for _, folder in PAGE_DIRS} and bool(change.get("before")))
            if (not valid or rel.is_absolute() or ".." in rel.parts or rel.suffix.lower() != ".md"
                    or not all(isinstance(change.get(k), str) and re.fullmatch("[0-9a-f]{64}", change[k])
                               for k in ("before", "after") if k != "before" or change.get(k) != "")
                    or change.get("created") is not (change["before"] == "")
                    or not isinstance(change.get("patch"), list)
                    or not all(isinstance(h, list) and len(h) == 3 and type(h[0]) is int
                               and all(isinstance(v, str) for v in h[1:]) for h in change["patch"])):
                raise ValueError("反映の差分が不正です")


def counts_line(counts):
    return (f"自動反映 {counts.get('auto', 0)} 件・まとめて承認待ち {counts.get('bulk', 0)} 件・"
            f"個別確認 {counts.get('individual', 0)} 件")


def add_section(text, heading, additions):
    bom = text.startswith("\ufeff")
    body = text[1:] if bom else text
    nl = "\r\n" if "\r\n" in body else "\n"
    body = body.replace("\r\n", "\n")
    additions = additions.replace("\r\n", "\n")
    lines = body.splitlines(keepends=True)
    start = next((i for i, line in enumerate(lines) if line.rstrip() == "## " + heading), None)
    if start is None:
        result = body + ("\n" if body and not body.endswith("\n") else "") + f"## {heading}\n" + additions
    else:
        end = next((i for i in range(start + 1, len(lines)) if re.match(r"^#{1,2}\s", lines[i])), len(lines))
        prefix = "".join(lines[:end])
        result = prefix + ("" if prefix.endswith("\n") else "\n") + additions + "".join(lines[end:])
    if nl == "\r\n":
        result = result.replace("\n", "\r\n")
    return ("\ufeff" if bom else "") + result


def set_field(text, field, value):
    """対象のキーだけを変える。sources のブロック形式では末尾に一行足す。"""
    lines = text.split("\n")
    if lines[0].strip() != "---":
        lines[:0] = ["---", "---"]
    end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    matches = [i for i in range(1, end) if re.match(rf"""^['"]?{field}['"]?\s*:""", lines[i])]
    if len(matches) > 1:
        raise ValueError("キーが重複しています")
    if field == "sources":
        if matches:
            i = matches[0]
            raw = lines[i].split(":", 1)[1].strip()
            if not raw or raw.startswith("#"):
                indent = "  "
                while i + 1 < end:
                    match = re.match(r"^( *)- ", lines[i + 1])
                    if not match:
                        break
                    indent = match[1]
                    i += 1
                lines.insert(i + 1, indent + "- " + json.dumps(value))
                return "\n".join(lines)
            if raw.startswith("[") and raw.endswith("]"):
                value = raw[:-1] + (", " if raw[1:-1].strip() else "") + json.dumps(value) + "]"
            else:
                value = json.dumps([_scalar(raw), value], ensure_ascii=False)
        else:
            value = json.dumps([value])
    line = field + ": " + value
    if matches:
        lines[matches[0]] = line
    else:
        lines.insert(end, line)
    return "\n".join(lines)


def edits(wiki, kind, targets, keep=""):
    first = targets[0]
    if kind == "duplicate_body":
        first = next((t for t in targets if t["identity"] == keep), first)
    if kind == "sublimate_new":
        name, lines = new_atom(first)
        yield wiki / "private/atom" / (name + ".md"), None, "\n".join(lines) + "\n", {}
        return
    if kind in ("orphan", "unregistered_tag"):
        path = wiki / ("index.md" if kind == "orphan" else "SCHEMA.md")
        kd._no_links(wiki, path)
        old = path.read_bytes().decode() if path.exists() else None
        text = old or ""
        if kind == "orphan":
            if {normalize(first["stem"]), normalize(first["title"])} & (index_links(wiki) or set()):
                return
            heading, lines = INDEX_SECTIONS[first["kind_dir"]], [f"- [[{first['stem']}]]"]
        else:
            known = registered_tags(wiki)
            heading = "タグ分類"
            lines = [f"- `{tag}`" for tag in dict.fromkeys(texts(first["meta"].get("tags"))) if tag not in known]
        if lines:
            addition = "\n".join(lines) + "\n"
            yield path, old, add_section(text, heading, addition), dict(heading=heading, addition=addition)
        return
    for page in targets if kind == "kind_mismatch" else [t for t in targets if t is not first]:
        path = page["path"]
        old = path.read_bytes().decode()
        text = old.lstrip("\ufeff").replace("\r\n", "\n")
        if _sha(text) != page["version"]:
            raise ValueError("版が変わりました")
        if kind == "kind_mismatch":
            new = set_field(text, "kind", page["kind_dir"])
        elif kind == "duplicate_body":
            link = "[[" + first["rel"][:-3] + "]]"
            new = set_field(text, "merged_into", json.dumps(link, ensure_ascii=False))
            new += "\n統合済み → " + link + "\n"
        elif kind == "sublimate_merge":
            source = first["identity"] + "@" + first["version"][:16]
            new = set_field(text, "sources", source)
            if source not in texts(front(new).get("sources")):
                raise ValueError("出典を追加できません")
            # knowledge_digest の生成節は digest が作り直すので使わない。整理専用の区切りに足す。
            if CURATE_BEGIN not in new and CURATE_END not in new:
                new += "\n" + CURATE_BEGIN + "\n## 記憶から追記\n" + CURATE_END + "\n"
            if (new.count(CURATE_BEGIN) != 1 or new.count(CURATE_END) != 1
                    or new.index(CURATE_BEGIN) > new.index(CURATE_END)):
                raise ValueError("生成節を確認できません")
            new = new.replace(CURATE_END, "\n" + memory_draft(first) + "\n" + CURATE_END)
        else:
            raise ValueError("個別確認が必要です")
        if "\r\n" in old:
            new = new.replace("\n", "\r\n")
        yield path, old, ("\ufeff" if old.startswith("\ufeff") else "") + new, {}


def file_change(wiki, path, old, new):
    before, after = (old or "").splitlines(True), new.splitlines(True)
    patch = [[c, "".join(before[a:b]), "".join(after[c:d])]
             for op, a, b, c, d in difflib.SequenceMatcher(None, before, after, autojunk=False).get_opcodes()
             if op != "equal"]
    return {"path": path.relative_to(wiki).as_posix(), "before": "" if old is None else _sha(old),
            "after": _sha(new), "patch": patch, "created": old is None}


def hold_record(reason: str, stamp: str) -> dict:
    return {"reason": reason, "at": stamp, "mode": "tiered"}


def journal_item(wiki, path, old, new, owner=None) -> dict:
    """書く前に台帳へ残す反映意図。"" は「ファイルが無い」。

    反映（取り消しではない）の意図には提案キー・種類・対象（owner）を添え、競合したときも
    非共有化の監査に使えるようにする。"""
    before, after = (old or "").splitlines(True), (new or "").splitlines(True)
    patch = [[c, "".join(before[a:b]), "".join(after[c:d])]
             for op, a, b, c, d in difflib.SequenceMatcher(None, before, after, autojunk=False).get_opcodes()
             if op != "equal"]
    return {"path": path.relative_to(wiki).as_posix(), "before": "" if old is None else _sha(old),
            "after": "" if new is None else _sha(new), "patch": patch, **(owner or {})}


def reconcile_journal(wiki: Path, ledger: dict, found: list, stamp: str = "") -> bool:
    """台帳に残った反映意図を照合する。書いた後の版なら書く前に戻し、書く前の版なら何もしない。

    どちらでもない（その後に手で編集された・読めない）ファイルは触らず、意図を競合（conflicts）として
    残す。競合は解決（書く前の版に戻る・反映した行が消える）を確かめるまで保全し、反映の記録と同じく
    非共有化の監査に使う。人が保留を解除した競合は accepted_at を付けて残す（保留の理由にはしない）。
    まだ解除されていない競合があれば False を返す（反映を保留する）。"""
    journal = ledger.pop("journal", None) or []
    kept = []
    for item in [*reversed(journal), *ledger.pop("conflicts", [])]:
        try:
            settled = _settle_journal(wiki, item)
        except (OSError, ValueError, UnicodeDecodeError):
            settled = False
        if not settled:
            if not item.get("accepted_at"):
                found.append(("failed", "journal"))
            kept.append(item if item.get("at") else {**item, "at": stamp})
    if kept:
        ledger["conflicts"] = kept
    return not any(not item.get("accepted_at") for item in kept)


def _settle_journal(wiki: Path, item: dict) -> bool:
    """反映意図を片付けられたら True。書いた後の版なら書く前に戻す（解除済みの競合は戻さない）。"""
    path = wiki / item["path"]
    kd._no_links(wiki, path)
    current = path.read_bytes().decode() if path.exists() or path.is_symlink() else None
    if _match_hash(current, item["before"]) is not None:
        return True
    after = _match_hash(current, item["after"])
    if item.get("accepted_at") or after is None:
        return False
    if item["before"] == "":
        restored = None
    else:
        lines = after.splitlines(True)
        for pos, removed, added in reversed(item["patch"]):
            lines[pos:pos + len(added.splitlines(True))] = removed.splitlines(True)
        restored = "".join(lines)
        if _sha(restored) != item["before"]:
            raise ValueError("差分が一致しません")
    if current is None:
        path.parent.mkdir(parents=True, exist_ok=True)
        posts._atomic_write(path, restored.encode())
    else:
        # 生バイト比較は今のファイル。復元は記録した書く前の版（改行・BOM を含む）。
        replace_file(path, current, restored)
    return True


def accept_conflicts(ledger: dict, stamp: str) -> bool:
    """人が保留を解除したとき、それより前から残る競合を「解除済み」にする（消さない）。

    取り消しの意図（提案キーが無い）は、反映の記録が監査を引き継ぐので外す。今回新しく出た競合は残す。"""
    conflicts = ledger.get("conflicts", [])
    for item in conflicts:
        if not item.get("accepted_at") and _stamp_ts(item.get("at")) < _stamp_ts(stamp):
            item["accepted_at"] = stamp
    conflicts[:] = [item for item in conflicts if "key" in item or not item.get("accepted_at")]
    if not conflicts:
        ledger.pop("conflicts", None)
    return not any(not item.get("accepted_at") for item in conflicts)


def added_lines(change: dict) -> set[str]:
    """反映で新たに足した行（前後で同じ行は除く）。"""
    out = set()
    for _, removed, added in change["patch"]:
        before = {line.strip() for line in removed.splitlines()}
        out.update(line.strip() for line in added.splitlines() if line.strip() and line.strip() not in before)
    return out


def remains(wiki: Path, change: dict, lines: set[str]) -> bool:
    """反映先に、足した行のどれかがまだ残っているか（手で消された・ファイルが無いなら False）。"""
    path = wiki / change["path"]
    kd._no_links(wiki, path)
    if not path.exists() and not path.is_symlink():
        return False
    current = {line.strip() for line in path.read_bytes().decode().splitlines()}
    return bool(lines & current)


def retained(entry: dict) -> bool:
    """非共有化で共有側に名前が残りうる反映か（共有側のファイルに、そのファイル自身以外の対象の名前を書いたもの）。

    こうした反映の記録（出典・逆差分）は、履歴の保持日数とは別に、撤回・取り消しか対象が消えるまで残す。"""
    idents = {i for i, _ in entry["targets"]}
    return any(not f["path"].startswith("private/") and idents - {"wiki:" + f["path"]} for f in entry["files"])


def original_text(change, current):
    after = None if current is None else _match_hash(current, change["after"])
    if after is None:
        raise ValueError("反映後に編集されています")
    if change["created"]:
        return None
    lines = after.splitlines(True)
    for pos, removed, added in reversed(change["patch"]):
        lines[pos:pos + len(added.splitlines(True))] = removed.splitlines(True)
    text = "".join(lines)
    if _sha(text) != change["before"]:
        raise ValueError("差分が一致しません")
    return text


def replace_file(path, old, new):
    if old is None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            temp = Path(tmp.name)
            try:
                tmp.write(new.encode())
                tmp.close()
                os.link(temp, path)   # 同名ファイルが先にできたら失敗する
            finally:
                temp.unlink(missing_ok=True)
    elif path.read_bytes() != old.encode():
        raise ValueError("編集中です")
    elif new is None:
        path.unlink()
    else:
        posts._atomic_write(path, new.encode())


SUMMARY = "---\nkind: memo\ncurate_summary: true\n"
SUMMARY_PATHS = {"public": "curate/まとめ.md", "private": "private/curate/まとめ.md"}


class NoteWriter:
    """提案を台帳に残し、提案ノートを書く。却下済みの同じキーは書かない。"""

    def __init__(self, wiki, vault, ledger, stamp, conf, tokens, found, result, private_ready, blocked=frozenset(),
                 *, hub=None, base=None):
        self.wiki, self.vault, self.ledger, self.stamp, self.conf = wiki, vault, ledger, stamp, conf
        self.tokens, self.found, self.result, self.private_ready = tokens, found, result, private_ready
        # 反映意図の保存先。台帳には読み込んだときの内容（base）に意図だけを重ねて保存する。
        self.hub, self.base = hub, base
        self.journal = []
        # 共有の提案を退避できなかった対象。台帳の対象の区分を進めない（共有の提案と食い違わせない）。
        self.blocked = set(blocked)
        self.approved = set()
        self.undo_ids = []
        self.changes = []
        self.deferred = set()
        self.skipped = set()
        self.automatic = set()
        self.unverified = set()
        self.release_hold = False
        self.gone = set()
        self.current = {}
        self.result.setdefault("expired", 0)
        self.result.setdefault("resolved", 0)
        self.result.setdefault("rejected", 0)
        # 非共有語を収集しきれない回は共有の発行を保留し、既存の提案先を変更しない。
        self.scan_complete = not any(kind in ("failed", "invalid", "unreadable")
                                     and not target.startswith(("note:", "journal")) for kind, target in found)
        self.wiki_ready = not any(target == "wiki" or target.startswith("wiki:") for _, target in found)
        # 区分を確かめきれた回か（Git の除外を確かめられないと、すべて非共有に倒れている）。
        self.visibility_ok = self.scan_complete and ("private", "git") not in found

    def propose(self, kind: str, targets: list[dict], title: str, lines: list[str], keep: str = "",
                finding: str = "") -> str:
        """書けた・既にある・却下済み・休止中や上限で見送ったなら提案キー、書けなければ ""（対象の処理済みを進めない）。

        見送った対象も処理済みにして、版が変わるか見直しの日数が来るまで毎回の枠を食わないようにする。"""
        key = proposal_key(kind, targets, finding)
        visibility = strictest(targets)
        if self.sensitive(kind, targets):
            visibility = "private"
        row = self.ledger["proposals"].get(key)
        closed = ("rejected", "expired", "manual", "applied")
        if row is None and finding:
            legacy_key = proposal_key(kind, targets)
            legacy = self.ledger["proposals"].get(legacy_key)
            # 旧版では詳細が不明なので、最初の再訪を以後の比較基準にする。
            if legacy and legacy["state"] in closed and legacy.setdefault("seen_finding", finding) == finding:
                return legacy_key
        if row and row["state"] in closed:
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
        tier = self.tier(kind, targets)
        if finding and tier == "auto":
            # 詳細だけの変更で承認待ちを自動反映に変えない。
            pairs = sorted([t["identity"], t["version"]] for t in targets)
            for prior in self.ledger["proposals"].values():
                if (prior["kind"] == kind and prior["state"] in ("open", "resolved")
                        and prior["tier"] != "auto"
                        and sorted(prior["targets"]) == pairs):
                    tier = prior["tier"]
                    break
        if self.paused(kind, visibility, targets):
            self.skipped.add(key)
            return key
        if tier != "auto" and sum(r["state"] == "open" and r["tier"] != "auto"
                                  for r in self.ledger["proposals"].values()) >= MAX_OPEN:
            self.deferred.add(key)
            return key
        created_at = self.stamp
        existing = None
        try:
            kd._no_links(self.wiki, path)
            if visibility == "private":
                posts.verify_private_git_path(path)
            if path.exists():
                read = _read(path)
                if read is None or note_owner(read[0]) != key:
                    self.found.append(("note", key))
                    return ""
                # 台帳保存前に中断した場合、元の作成日時で再現できる提案だけを取り込む。
                created_at = front(read[0]).get("created_at")
                if not isinstance(created_at, str):
                    self.found.append(("note", key))
                    return ""
                dt.datetime.fromisoformat(created_at)
                existing = read[0]
            text = render_note(key, kind, visibility, targets, title, lines, created_at,
                               model_allowed(self.conf, visibility), finding)
            if visibility == "public" and tier != "auto" and leaks(text, self.tokens):
                self.found.append(("leak", key))
                return ""
            if existing is not None and existing != text:
                self.found.append(("note", key))
                return ""
            if existing is None and tier != "auto":
                posts._atomic_write(path, text.encode("utf-8"))
        except (OSError, ValueError):
            self.found.append(("note", key))
            return ""
        self.ledger["proposals"][key] = {
            "kind": kind, "finding": finding, "tier": tier, "state": "open", "visibility": visibility,
            "targets": sorted([t["identity"], t["version"]] for t in targets),
            "note": rel, "note_hash": _sha(text), "created_at": created_at, "closed_at": "",
            "model_input": "allowed" if model_allowed(self.conf, visibility) else "blocked"}
        if kind == "duplicate_body":
            self.ledger["proposals"][key]["keep"] = keep or sorted(t["identity"] for t in targets)[0]
        if tier != "auto":
            self.result["proposals"][visibility] += 1
        else:
            self.automatic.add(key)
        return key

    def sensitive(self, kind, targets):
        return is_sensitive(kind, targets, self.tokens)

    def tier(self, kind, targets):
        exists = False
        if kind == "sublimate_new":
            name, _ = new_atom(targets[0])
            path = self.wiki / "private/atom" / (name + ".md")
            exists = path.exists() or path.is_symlink()
        tier = decide_tier(kind, targets, self.ledger, self.tokens, exists)
        if tier != "auto" or kind not in GRADUATION_KINDS:
            return tier
        # 昇格による自動反映は、失敗見本のセルフチェックに合格したときだけ。不合格ならまとめて承認に戻す。
        visibility = strictest(targets)
        if graduation_selfcheck(kind, visibility)["ok"]:
            return tier
        warning = ("selfcheck", f"{kind}:{visibility}")
        if warning not in self.found:
            self.found.append(warning)
        return "bulk"

    def paused(self, kind, visibility, targets=()):
        """同じ種類・区分で却下が続いたら PAUSE_DAYS 休止する。休止中でも版が変わった対象は再開する。"""
        if not paused_kind(self.ledger, kind, visibility, self.stamp):
            return False
        return not any(t["identity"] in self.ledger["targets"] and
                       self.ledger["targets"][t["identity"]]["hash"] != t["version"] for t in targets)

    def decide(self, key, row, decision):
        self.ledger["decisions"].setdefault(row["kind"], []).append(
            dict(key=key, at=self.stamp, decision=decision, tier=row["tier"], visibility=row["visibility"]))

    def summary(self, visibility):
        path = self.wiki / SUMMARY_PATHS[visibility]
        kd._no_links(self.wiki, path)
        if visibility == "private":
            if not self.private_ready():
                raise ValueError("非共有の置き場所を確認できません")
            posts.verify_private_git_path(path)
        # old は replace_file の生バイト比較用。判定だけ BOM・CRLF を外す。
        old = path.read_bytes().decode() if path.exists() else None
        text = None if old is None else old.lstrip("\ufeff").replace("\r\n", "\n")
        if text is not None and not text.startswith(SUMMARY):
            raise ValueError("手書きのまとめがあります")
        return path, old

    def read_answers(self, pages):
        """前回の同じ区分の一覧だけを採決し、今回の新規提案には回答を引き継がない。"""
        votes = {}
        self.summaries = {}
        for visibility in SUMMARY_PATHS:
            if not self.conf["enabled"] and not (self.wiki / SUMMARY_PATHS[visibility]).exists():
                continue
            try:
                path, old = self.summary(visibility)
                # 古い共有一覧に今は非共有の名前がある場合は、台帳保存に失敗しても戻さない（漏れの検出に限る）。
                # 走査が不完全なだけの回は消さず、finish で安全な内容に書き換える（changes に載せて戻せる）。
                if visibility == "public" and old and leaks(old, self.tokens):
                    replace_file(path, old, None)
                    self.summaries[visibility] = path, None
                else:
                    self.summaries[visibility] = path, old
                if not self.conf["enabled"]:
                    continue
                text = "" if not old else old.lstrip("\ufeff").replace("\r\n", "\n")
                checked = set(re.findall(r"^- \[[xX]\] (.+?)\s*$", text, re.M))
                for key in re.findall(r"<!-- bulk (kp-[a-f0-9]{20}) -->", text):
                    votes[visibility, key] = checked
                if RELEASE in checked:
                    self.release_hold = True
                for action in checked:
                    key = action.removeprefix("取り消す: ")
                    if (action != key and key in self.ledger["applied"]
                            and self.ledger["proposals"][key]["visibility"] == visibility):
                        self.undo_ids.append(key)
            except (ValueError, OSError):
                self.found.append(("note", visibility))
        if not self.conf["enabled"]:
            return
        findings = None
        if self.wiki_ready and any(r["state"] == "open" and r["kind"] in WIKI_KINDS
                                   for r in self.ledger["proposals"].values()):
            findings = current_findings(self.wiki, self.vault, pages, self.conf, dt.date.fromisoformat(self.stamp[:10]))
        for key, row in self.ledger["proposals"].items():
            if row["state"] == "manual":
                self.settle_manual(key, row)
            if row["state"] != "open":
                continue
            if row["kind"] in WIKI_KINDS:
                # 対象自体の一時的な欠落は所見の解消とせず、退避・復帰の対象に残す。
                if any(i not in pages for i, _ in row["targets"]):
                    self.unverified.add(key)
                    continue
                match = matches_finding(row, findings)
                if match is None:
                    self.unverified.add(key)
                    continue
                if not match:
                    row.pop("approved_at", None)
                    row.update(state="resolved", closed_at=self.stamp)
                    self.drop_note(key, row)
                    self.result["resolved"] += 1
                    continue
            path = self.wiki / row["note"]
            try:
                kd._no_links(self.wiki, path)
                if row["visibility"] == "private" and path.exists():
                    posts.verify_private_git_path(path)
                raw = path.read_bytes() if path.exists() else b""
                text = raw.decode("utf-8-sig").replace("\r\n", "\n")
                if path.exists() and note_owner(text) != key:
                    raise ValueError("提案を確認できません")
                targets = self.pinned(row, self.current)
                bulk = row["tier"] == "bulk"
                if targets:
                    # 既にある提案は、学習で扱いを軽くしない（承認待ちのまま）。重くなる変化だけ反映する。
                    tier = self.tier(row["kind"], targets)
                    if TIERS.index(tier) > TIERS.index(row["tier"]):
                        row["tier"] = tier
                checked = votes.get((row["visibility"], key), set()) if bulk and targets else set()
                if row["tier"] == "individual":
                    checked = set()
                    row.pop("approved_at", None)
                if rejected(text) or "全部却下する" in checked:
                    self.decide(key, row, "reject")
                    row.update(state="rejected", closed_at=self.stamp)
                    row.pop("approved_at", None)
                    self.drop_note(key, row)
                    self.result["rejected"] += 1
                    continue
                # 承認は期限切れより先に見る（期限の直前の承認を捨てない）。
                approve = targets and (row.get("approved_at") or "全部承認する" in checked
                                       or (text and str(front(text).get("curate_approve")).lower() == "true"))
                if approve:
                    self.approved.add(key)
                    if bulk and "全部承認する" in checked:
                        # 反映を飛ばす回（保留・走査不完全）でもチェックを失わないよう、承認を台帳に残す。
                        row.setdefault("approved_at", self.stamp)
                elif row["tier"] != "auto" and (
                        _stamp_ts(self.stamp) - _stamp_ts(row.get("created_at")) >= EXPIRE_DAYS * 86400):
                    # 自動反映の失敗は期限切れにせず、次の回に再試行する。
                    self.drop_note(key, row)
                    row.update(state="expired", closed_at=self.stamp)
                    self.result["expired"] += 1
            except (ValueError, OSError, TypeError, KeyError):
                self.unverified.add(key)
                self.found.append(("note", key))

    def settle_manual(self, key, row):
        """承認済み・手作業待ちは、対象の版が変わった（手作業が済んだ）・無くなったら片付ける。"""
        if not self.scan_complete:
            return
        if all(i in self.current and self.current[i]["version"] == v for i, v in row["targets"]):
            return
        self.drop_note(key, row)
        row.update(state="resolved", closed_at=self.stamp)
        self.result["resolved"] += 1

    def drop_note(self, key, row):
        """片付いた提案ノートを消す。goalie が書いたまま（承認・却下の印だけの変更を含む）のときだけ。"""
        path = self.wiki / row["note"]
        try:
            kd._no_links(self.wiki, path)
            if not path.is_file() or path.is_symlink():
                return
            raw = path.read_bytes().decode()
            text = raw.lstrip("\ufeff").replace("\r\n", "\n")
            reset = re.sub(r"^(curate_(?:approve|reject)):[^\n]*$", r"\1: false", text, count=2, flags=re.M)
            if note_owner(text) == key and _sha(reset) == row.get("note_hash"):
                self.write(path, raw, None)
        except (OSError, ValueError, UnicodeDecodeError):
            self.found.append(("note", key))

    def pinned(self, row, current):
        pairs = sorted(row["targets"])
        if any(i not in current or current[i]["version"] != v for i, v in pairs):
            return []
        targets = [current[i] for i, _ in pairs]
        visibility = "private" if self.sensitive(row["kind"], targets) else strictest(targets)
        if row.get("withdrawn") or visibility != row["visibility"]:
            return []
        return targets

    def write(self, path, old, new):
        kd._no_links(self.wiki, path)
        if path.relative_to(self.wiki).parts[0] == "private":
            path.parent.mkdir(parents=True, exist_ok=True)
            posts.verify_private_git_path(path)
        replace_file(path, old, new)
        self.changes.append((path, new, old))

    def rollback(self, start=0):
        while len(self.changes) > start:
            path, new, old = self.changes.pop()
            replace_file(path, new, old)

    def apply(self, key, row):
        """保存済みの差分案は実行せず、現在の出典グラフと版を照合して変更を組み立てる。"""
        problems = []
        pages = scan_pages(self.wiki, problems)
        memories = scan_memories(self.wiki, problems)
        effective_visibility(self.wiki, pages, problems)
        targets = self.pinned(row, {**pages, **memories})
        kind = row["kind"]
        if problems or not targets:
            return
        if kind in WIKI_KINDS:
            today = dt.date.fromisoformat(self.stamp[:10])
            if not matches_finding(row, current_findings(self.wiki, self.vault, pages, self.conf, today)):
                return
        self.tokens.update(private_tokens(pages, memories))
        if row["visibility"] == "public" and self.sensitive(kind, targets):
            self.found.append(("leak", key))
            return
        tier = self.tier(kind, targets)
        if row["tier"] != tier and not (row["tier"] == "bulk" and tier == "auto"):
            return
        if kind in SUBLIMATE_KINDS:
            memory = targets[0]
            partner = same_subject(memory, pages)
            if (memory["identity"] not in memory_candidates(memories, pages, dt.date.fromisoformat(self.stamp[:10]))
                    or partner != (targets[1] if len(targets) > 1 else None)):
                return
        if row["tier"] == "individual":
            self.decide(key, row, "approve")
            row.update(state="manual", closed_at=self.stamp)
            return
        files, plan = [], []
        for path, old, new, detail in edits(self.wiki, kind, targets, row.get("keep", "")):
            change = {**file_change(self.wiki, path, old, new), **detail}
            if not change["path"].startswith("private/"):
                if row["visibility"] != "public" or leaks("".join(h[2] for h in change["patch"]),
                                                         private_tokens(pages, memories)):
                    raise ValueError("共有できません")
            plan.append((path, old, new))
            files.append(change)
        self.commit(plan, dict(key=key, kind=kind, targets=row["targets"]))
        if files:
            sequence = max((e["sequence"] for e in self.ledger["applied"].values()), default=0) + 1
            self.ledger["applied"][key] = dict(
                kind=kind, targets=row["targets"], visibility=row["visibility"], tier=row["tier"],
                at=self.stamp, sequence=sequence, files=files)
            if row["tier"] == "bulk":
                self.decide(key, row, "approve")
            self.drop_note(key, row)
        row.pop("error", None)
        row.pop("approved_at", None)
        row.update(state="applied" if files else "resolved", closed_at=self.stamp)

    def commit(self, plan, owner=None):
        """反映意図を台帳に保存してから書く。書いた後に台帳を保存できずに止まっても、次の回に照合して戻せる。"""
        if not plan:
            return
        self.journal.extend(journal_item(self.wiki, path, old, new, owner) for path, old, new in plan)
        if self.hub is not None and self.base is not None:
            save_ledger(self.hub, {**self.base, "journal": self.journal})
        for path, old, new in plan:
            self.write(path, old, new)

    def reverse(self, key, decision="undo", keep=()):
        """差分を逆順に適用する。版が合わない場合は呼び出し側で全ファイルを戻す。

        後続の反映の差分（台帳）は、この取り消しの全ファイルを書けた後にまとめて付け替える。
        decision が None なら人の判断ではない取り消し（非共有になった対象の撤回）として学習に数えない。
        keep はタグ分類の撤回で、ほかの共有ページが今も使うので残す行。残す行があれば反映は取り消さず、
        その行だけを持つ最新の反映として付け替える（残した行も、根拠が無くなったら次の回に撤回する）。"""
        entry = self.ledger["applied"][key]
        if entry.get("undone_at"):
            return
        plan, updates, kept = [], [], []
        for change in reversed(entry["files"]):
            path = self.wiki / change["path"]
            kd._no_links(self.wiki, path)
            old = path.read_bytes().decode()
            # 同じ目次やタグ分類に後から足した分は、版の連鎖が完全なときだけ積み直す。
            later = []
            if "addition" in change:
                entries = sorted(self.ledger["applied"].values(), key=lambda e: e["sequence"])
                later = [f for e in entries if e["sequence"] > entry["sequence"] and not e.get("undone_at")
                         for f in e["files"] if f["path"] == change["path"]]
            new = old
            for item in reversed([change, *later]):
                new = original_text(item, new)
            for item in later:
                updated = add_section(new or "", item["heading"], item["addition"])
                updates.append((item, file_change(self.wiki, path, new, updated)))
                new = updated
            if keep and "addition" in change:
                addition = "".join(line + "\n" for line in keep)
                updated = add_section(new or "", change["heading"], addition)
                kept.append((change, {**file_change(self.wiki, path, new, updated), "addition": addition}))
                new = updated
            plan.append((path, old, new))
        self.commit(plan)
        for item, patch in updates + kept:
            item.setdefault("original", item.copy())
            item.update(patch)
        if kept:
            entry["sequence"] = max(e["sequence"] for e in self.ledger["applied"].values()) + 1
            return
        entry["undone_at"] = self.stamp
        entry.pop("error", None)
        row = self.ledger["proposals"][key]
        if decision is None:
            row.update(state="resolved", closed_at=self.stamp)
        else:
            row.update(state="rejected", closed_at=self.stamp)
            self.decide(key, row, decision)
        if entry["tier"] == "auto" and entry["at"][:10] == self.stamp[:10]:
            counts = self.ledger["counts"]
            counts["auto"] = max(0, counts.get("auto", 0) - 1)

    def hidden(self, targets) -> set[str]:
        """対象のうち、今は非共有のもの（その場で非共有になった・private/ へ移した）。"""
        out = set()
        for ident, _ in targets:
            page = self.current.get(ident)
            if ((page is not None and page["visibility"] != "public")
                    or (page is None and ident.startswith("wiki:") and _private_copy(self.wiki, ident[5:]))):
                out.add(ident)
        return out

    def exposed(self, targets, paths) -> bool:
        """共有側のファイルに、非共有になった対象の名前（出典・リンク）が残る反映か。

        書き込んだファイル自身が非共有になった対象なら、そのファイルは共有側ではない。"""
        hidden = self.hidden(targets)
        return bool(hidden) and any(not path.startswith("private/") and hidden - {"wiki:" + path} for path in paths)

    def still_shared_tags(self, hidden) -> set[str]:
        return {tag for ident, page in self.current.items()
                if page["layer"] == "wiki" and page["visibility"] == "public" and ident not in hidden
                for tag in texts(page["meta"].get("tags"))}

    def retractable(self) -> dict[str, list[str]]:
        """共有側へ書いた反映（index・タグ分類の行、統合の印など）のうち、対象が非共有になったもの。

        値はタグ分類で残す行（ほかの共有ページが同じタグを使う）。全部残るなら今回は撤回しない。"""
        if not self.visibility_ok:
            return {}
        out = {}
        for key, entry in self.ledger["applied"].items():
            if entry.get("undone_at") or entry["visibility"] != "public":
                continue
            if not self.exposed(entry["targets"], [f["path"] for f in entry["files"]]):
                continue
            keep = []
            if entry["kind"] == "unregistered_tag":
                shared = self.still_shared_tags(self.hidden(entry["targets"]))
                lines = [line for f in entry["files"] for line in f.get("addition", "").splitlines() if line]
                keep = [line for line in lines if (m := re.fullmatch(r"- `(.+)`", line)) and m[1] in shared]
                if lines and len(keep) == len(lines):
                    continue
            out[key] = keep
        return out

    def removed_by_hand(self, entry, keep=()) -> bool:
        """撤回する行が、反映先から手で消されている（残す行は数えない）。"""
        try:
            return not any(remains(self.wiki, f, added_lines(f) - set(keep)) for f in entry["files"])
        except (OSError, ValueError, UnicodeDecodeError):
            return False

    def audit_conflicts(self):
        """途中で止まった反映（競合）も、反映の記録と同じく非共有化を監査する。

        手で編集されたファイルなので自動では戻さない。足した行が残り、対象が非共有になったなら保留にする。
        足した行が手で消された・ファイルが無い・対象がすべて消えた競合は片付ける。"""
        conflicts = self.ledger.get("conflicts", [])
        if not self.visibility_ok or not conflicts:
            return
        for item in list(conflicts):
            if "key" not in item:
                continue
            try:
                present = remains(self.wiki, item, added_lines(item))
            except (OSError, ValueError, UnicodeDecodeError):
                present = True
            gone = all(i not in self.current and not (i.startswith("wiki:") and _private_copy(self.wiki, i[5:]))
                       for i, _ in item["targets"])
            if not present or gone:
                conflicts.remove(item)
            elif self.exposed(item["targets"], [item["path"]]):
                self.found.append(("failed", "journal"))
                self.ledger["hold"] = hold_record("retract", self.stamp)
                self.result["hold"] = "retract"
        if not conflicts:
            self.ledger.pop("conflicts", None)

    def finish(self):
        """撤回・取り消し、反映、まとめの順に処理し、台帳保存まで逆操作を保持する。"""
        applied = self.ledger["applied"]
        proposals = self.ledger["proposals"]
        retract = self.retractable()
        for key in sorted(set(retract) | set(self.undo_ids), key=lambda k: applied[k]["sequence"], reverse=True):
            start = len(self.changes)
            try:
                if key in retract:
                    self.reverse(key, None, retract[key])
                else:
                    self.reverse(key, "undo")
            except (OSError, ValueError, UnicodeDecodeError):
                self.rollback(start)
                if key in retract and self.removed_by_hand(applied[key], retract[key]):
                    # 人が共有側から行を消し終えている。撤回済みとして片付ける。
                    applied[key].update(undone_at=self.stamp)
                    applied[key].pop("error", None)
                    proposals[key].update(state="resolved", closed_at=self.stamp)
                    continue
                applied[key]["error"] = "編集済み、または反映先を確認できないため取り消せません"
                self.found.append(("failed", key))
                if key in retract:
                    # 手で編集された反映先からは外せない。人が直すまで毎回確かめ、反映を止める。
                    applied[key]["retract_error"] = self.stamp
                    self.ledger["hold"] = hold_record("retract", self.stamp)
                    self.result["hold"] = self.result.get("hold") or "retract"
        self.result["retracted"] = sum(1 for key in retract if applied[key].get("undone_at"))
        self.audit_conflicts()
        # 対象がすべて消えた反映は、撤回の監査から外してよい（履歴の保持日数で片付ける）。
        self.gone = set()
        if self.visibility_ok:
            self.gone = {key for key, entry in applied.items() if all(
                i not in self.current and not (i.startswith("wiki:") and _private_copy(self.wiki, i[5:]))
                for i, _ in entry["targets"])}
        if self.conf["enabled"] and self.scan_complete and not self.result.get("hold") and not self.ledger.get("hold"):
            for key, row in sorted(proposals.items(), key=lambda item: item[1]["tier"] != "auto"):
                if (key in self.unverified or row["state"] != "open"
                        or (key not in self.approved and row["tier"] != "auto")):
                    continue
                start = len(self.changes)
                try:
                    self.apply(key, row)
                except (OSError, ValueError, UnicodeDecodeError) as exc:
                    self.rollback(start)
                    self.found.append(("failed", key))
                    if row["tier"] == "auto":
                        # 失敗した自動反映は期限切れにせず、理由を残して次の回に再試行する。
                        row["error"] = f"反映に失敗しました（{type(exc).__name__}）"
                        self.automatic.discard(key)
        # 反映直前の版変更・競合（失敗ではない）を承認待ちに数えず、次回は再走査する。
        for key in self.automatic:
            if proposals[key]["state"] == "open":
                for ident, _ in proposals.pop(key)["targets"]:
                    self.ledger["targets"].pop(ident, None)
        counts = Counter(r["tier"] for r in proposals.values() if r["state"] == "open")
        counts["auto"] = sum(e["tier"] == "auto" and e["at"][:10] == self.stamp[:10] and not e.get("undone_at")
                             for e in applied.values())
        self.ledger["counts"] = self.result["counts"] = dict(counts)
        self.result["deferred"] = len(self.deferred)
        self.result["skipped"] = len(self.skipped)
        self.result["paused"] = [kind for kind in KINDS
                                 if any(paused_kind(self.ledger, kind, v, self.stamp) for v in SUMMARY_PATHS)]
        for visibility, (path, old) in self.summaries.items():
            try:
                new = self.report(visibility)
                if visibility == "public" and leaks(new, self.tokens):
                    self.found.append(("leak", "summary"))
                    new = SUMMARY + "visibility: public\n---\n" + counts_line(counts) + "\n"
                if new != old:
                    self.write(path, old, new)
            except (OSError, ValueError):
                self.found.append(("note", visibility))

    def report(self, visibility):
        groups = {"bulk": [], "individual": [], "manual": [], "auto": []}
        approved = []
        for key, row in self.ledger["proposals"].items():
            if visibility == "public" and (not self.scan_complete or any(i in self.blocked for i, _ in row["targets"])):
                continue
            if row["visibility"] != visibility or row["state"] not in ("manual", "open"):
                continue
            group = "manual" if row["state"] == "manual" else row["tier"]
            names = "、".join(_clean(i.split(":", 1)[-1]) for i, _ in row["targets"])
            if row["kind"] == "duplicate_body":
                names += f"（残す: {_clean(row['keep'].split(':', 1)[-1])}、ほかに merged_into を付ける）"
            if group == "auto":
                groups["auto"].append(f"- {KINDS[row['kind']]} {names}（{row.get('error') or '反映待ち'}、次回再試行）")
                continue
            line = f"- [[{row['note'][:-3]}|{KINDS[row['kind']]}]] {names}"
            if group == "bulk" and row.get("approved_at"):
                approved.append(line + "（承認済み・反映待ち）")
            elif group in groups:
                groups[group].append(line + (f" <!-- bulk {key} -->" if group == "bulk" else ""))
        hold = self.ledger.get("hold")
        held = []
        if hold:
            held = ["## 反映を保留しています",
                    f"{HOLD_LABELS.get(hold.get('reason'), '確認が必要な変更があります')}"
                    f"（{str(hold.get('at', ''))[:10]}）。確認できたらチェックしてください。次の回から反映を再開します。",
                    f"- [ ] {RELEASE}"]
        recent, auto = [], []
        for key, entry in sorted(self.ledger["applied"].items(), key=lambda p: -p[1]["sequence"]):
            row = self.ledger["proposals"][key]
            if visibility == "public" and (not self.scan_complete or any(i in self.blocked for i, _ in row["targets"])):
                continue
            # 履歴の表示は HISTORY_DAYS まで（撤回の監査のために残す古い反映は出さない。取り消しはコマンドで）。
            if row["visibility"] != visibility or entry.get("undone_at") or _older(entry["at"], self.stamp, HISTORY_DAYS):
                continue
            target = "、".join(i.split(":", 1)[-1] for i, _ in entry["targets"])
            label = KINDS[entry["kind"]] + " " + _clean(target)
            if entry["tier"] == "auto" and entry["at"][:10] == self.stamp[:10]:
                auto.append("- " + label)
            recent.append(f"- [ ] 取り消す: {key}\n  {label}（{entry['at'][:10]}）" + entry.get("error", ""))
        paused = "、".join(KINDS[k] for k in KINDS if paused_kind(self.ledger, k, visibility, self.stamp)) or "なし"
        return "\n".join([SUMMARY + f"visibility: {visibility}\n---", "# ナレッジ整理 " + self.stamp[:10], *held,
                          f"## 今日、自動で反映したもの（{len(auto)} 件）", *auto, *groups["auto"],
                          f"## まとめて承認待ち（{len(groups['bulk'])} 件）",
                          "- [ ] 全部承認する", "- [ ] 全部却下する", *groups["bulk"], *approved,
                          f"## 1件ずつ確認が要るもの（{len(groups['individual'])} 件）",
                          "提案の curate_approve または curate_reject を true にしてください。",
                          *groups["individual"], "## 承認済み・手作業待ち", *groups["manual"],
                          f"上限で見送った提案は全体で {len(self.deferred)} 件です。止めている種類は{paused}です。",
                          "## 直近の反映", *recent[:30], ""])


def undo(hub, key):
    try:
        with runner.result_export_lock(layout.at(hub, LOCK)):
            ledger = load_ledger(hub)
            paths = kd.wiki_paths(hub)
            if not paths or key not in ledger["applied"] or ledger["applied"][key].get("undone_at"):
                raise ValueError("反映を確認できません")
            vault, wiki = paths
            stamp = _now().isoformat()
            if not reconcile_journal(wiki, ledger, [], stamp):
                raise ValueError("前回の反映を照合できません")
            writer = NoteWriter(wiki, vault, ledger, stamp, {}, set(), [], {}, lambda: prepare_private(wiki),
                                hub=hub, base=copy.deepcopy(ledger))
            try:
                writer.reverse(key)
            except (OSError, ValueError):
                writer.rollback()
                ledger["applied"][key]["error"] = "編集済み、または反映先を確認できないため取り消せません"
                save_ledger(hub, ledger)
                raise
            try:
                save_ledger(hub, ledger)
            except Exception:
                writer.rollback()
                raise
    except (ValueError, OSError):
        print("knowledge undo: 取り消せません。台帳、反映先、反映後の編集を確認してください。", file=sys.stderr)
        return EXIT_ERROR
    print("取り消しました。")
    return EXIT_OK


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
    private/ へ移動した・見つからないときは反映保留（hold）を残す。対象を確かめられない・見つからない
    だけの退避は、版と区分（共有）が同じまま戻り、ノートが退避したときのままなら、共有へ自動で戻す。
    退避できなかった提案の対象を返す（台帳の対象の区分を進めない）。"""
    unseen = {target for kind, target in found if kind in ("unreadable", "invalid")}
    git_failed = ("private", "git") in found
    complete = ("wiki" in scanned and not git_failed
                and not any(kind in ("failed", "invalid", "unreadable")
                            and not target.startswith(("note:", "journal")) for kind, target in found))
    blocked: set[str] = set()
    for key, row in sorted(ledger["proposals"].items()):
        moved = any(i.startswith("wiki:") and _private_copy(wiki, i[5:]) for i, _ in row["targets"])
        if row.get("withdrawn"):
            if moved:
                row["withdrawn"]["reason"] = "private"
            if conf["enabled"] and complete and row["state"] in ("open", "rejected"):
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
            posts.verify_private_git_path(dest)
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
                        posts._atomic_write(dest, text.encode("utf-8"))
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
            posts._atomic_write(dest, text.encode("utf-8"))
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
                    posts.verify_private_git_path(path)
                read = _read(path)
                if read is None:
                    found.append(("unreadable", "note:" + key))
                    continue
                # 承認の印だけなら旧版と一緒に片付ける。追記など人の編集があれば残す。
                reset = re.sub(r"^curate_approve: true$", "curate_approve: false", read[0], count=1, flags=re.M)
                if note_owner(read[0]) == key and _sha(reset) == row.get("note_hash"):
                    path.unlink()
        except (OSError, ValueError):
            found.append(("note", key))
            continue
        row.pop("approved_at", None)
        row.update(state="resolved", closed_at=stamp)
        result["resolved"] += 1
    return len(found) == before


def keeper(targets: list[dict], index: set[str]) -> str:
    """本文が重複したページのうち残す側。統合済みでない・index に載っている・古い（作られた順）ものを先に。

    一度決めたら台帳に固定する（提案ノートとまとめに書いた残す側と、反映する側を食い違わせない）。"""
    def order(page):
        listed = normalize(page["stem"]) in index or normalize(page["title"]) in index
        return (bool(page["meta"].get("merged_into")), not listed, page["mtime"], page["identity"])
    return min(targets, key=order)["identity"]


def start_day(ledger: dict, today: dt.date) -> bool:
    """日付が進んだときだけ数え直す。戻った間は件数を保ち、新規候補を保留する。"""
    if ledger["daily"]["date"] < today.isoformat():
        ledger["daily"] = {"date": today.isoformat(), "pages": 0, "memories": 0}
    return ledger["daily"]["date"] > today.isoformat()


def daily_limit(ledger: dict, conf: dict, kind: str) -> int:
    """この回に新しく見てよい数。1 回の上限と、1 日の上限の残りの小さい方（残りが無ければ 0）。"""
    room = max(0, conf[f"max_{kind}_per_day"] - ledger["daily"][kind])
    return min(conf[f"max_{kind}"], room)


def finding_context(wiki, vault, pages):
    return {"wiki": wiki, "index": index_links(wiki), "tags": registered_tags(wiki), "names": vault_names(vault),
            "titles": {normalize(n) for p in pages.values() for n in [p["title"], *p["aliases"]] if n}}


def current_findings(wiki, vault, pages, conf, today):
    """対象の並びを正規化して所見を照合する。計算できない回は消滅と区別する。"""
    try:
        ctx = finding_context(wiki, vault, pages)
        findings = group_findings(pages)
        for page in pages.values():
            findings.extend(page_findings(page, ctx, conf, today))
        return {(f["kind"], tuple(sorted(t["identity"] for t in f["targets"]))): finding_signature(f)
                for f in findings}
    except (OSError, ValueError):
        return None


def matches_finding(row, findings):
    if findings is None or not row.get("finding"):
        return None
    key = row["kind"], tuple(sorted(i for i, _ in row["targets"]))
    return findings.get(key) == row["finding"]


def curate_wiki(wiki, vault, pages, ledger, conf, now, today, bonus, writer, result) -> None:
    ctx = finding_context(wiki, vault, pages)
    groups = group_findings(pages)
    by_page: dict[str, list[dict]] = {}
    for finding in groups:
        for target in finding["targets"]:
            by_page.setdefault(target["identity"], []).append(finding)
    # 所見は全ページについて決定的に出し（モデルは使わない）、周囲で変わりうる部分の要約を前回と比べる。
    # index.md・SCHEMA.md・リンク先・同じ題や本文のページが変わってそのページの所見が変わるなら、版が同じでも再訪を早める。
    findings_of: dict[str, list[dict]] = {}
    for ident, page in pages.items():
        try:
            findings_of[ident] = page_findings(page, ctx, conf, today) + by_page.get(ident, [])
        except (OSError, ValueError):
            # 所見を出せないページは、この回は周囲の変化を判断しない（版と期限だけで決める）。選ばれたら下で
            # もう一度出し、失敗はその層の失敗として扱う（選んだ数は 1 日の総量に数えてから）。
            result["findings_incomplete"] = True
            continue
    contexts = {ident: context_signature(found) for ident, found in findings_of.items()}
    kinds = {ident: due_kind(ledger, page, now, conf["recheck_days"], contexts.get(ident))
             for ident, page in pages.items()}
    pending = [ident for ident, kind in kinds.items() if kind]
    latest = {i: pages[i]["mtime"] for i in pending}
    oldest = {}
    for ident in pending:
        row = ledger["targets"].get(ident)
        # 版が同じページ（再訪・周囲の変化）は前回見た時刻、新規・変更は更新時刻で古い順に並べる。古い順の枠が
        # 再訪にも効くので、新規・変更が続いても再訪が永久に後回しにはならない（allocate）。
        oldest[ident] = (_stamp_ts(row.get("checked_at", "")) if row and row["hash"] == pages[ident]["version"]
                         else pages[ident]["mtime"])
    limit = daily_limit(ledger, conf, "pages")
    chosen = allocate(pending, latest, oldest, bonus, limit, ledger["backlog_next"]) if limit > 0 else []
    ledger["daily"]["pages"] += len(chosen)   # 選んだ数を数える（失敗して次に再試行する対象も総量に入れる）
    if pending and len(chosen) < min(conf["max_pages"], len(pending)):
        result["daily_capped"] = True
    if limit == 1 and pending:
        ledger["backlog_next"] = not ledger["backlog_next"]
    rechecked = 0
    for ident in chosen:
        page = pages[ident]
        if ident not in findings_of:
            findings_of[ident] = page_findings(page, ctx, conf, today) + by_page.get(ident, [])
            contexts[ident] = context_signature(findings_of[ident])
        findings = findings_of[ident]
        keys, ok = set(), ident not in writer.blocked
        for finding in findings:
            keep = ""
            if finding["kind"] == "duplicate_body":
                pairs = sorted([t["identity"], t["version"]] for t in finding["targets"])
                keep = next((row.get("keep") for row in ledger["proposals"].values()
                             if row["kind"] == "duplicate_body" and sorted(row["targets"]) == pairs), "")
                keep = keep or keeper(finding["targets"], ctx["index"] or set())
                finding["detail"]["keep"] = keep
            title, lines = describe_finding(finding, vault)
            key = writer.propose(finding["kind"], finding["targets"], title, lines, keep, finding_signature(finding))
            if key:
                keys.add(key)
            else:
                ok = False
        if ok and writer.wiki_ready and close_stale(
                ledger, wiki, ident, keys, writer.stamp, result, WIKI_KINDS, writer.found):
            ledger["targets"][ident] = {"hash": page["version"], "visibility": page["visibility"],
                                        "checked_at": writer.stamp, "missing": False, "context": contexts[ident]}
            result["pages"] += 1
            rechecked += kinds[ident] == "recheck"
    result["remaining"]["pages"] = len(pending) - result["pages"]
    # 残りのうち、版も周囲も変わらず再訪の期限だけが過ぎたもの（再訪待ち）。番の間隔の材料として内訳を残す。
    result.setdefault("recheck", {"pages": 0, "memories": 0})["pages"] = (
        sum(kind == "recheck" for kind in kinds.values()) - rechecked)


def curate_memories(memories, pages, ledger, conf, now, today, bonus, writer, result) -> None:
    candidates = memory_candidates(memories, pages, today)
    pending = []
    partners = {}
    kinds = {}
    for key, memory in candidates.items():
        page = same_subject(memory, pages)
        partners[key] = page
        subject = [page["identity"], page["version"]] if page else []
        row = ledger["targets"].get(key, {})
        # 記憶もページと同じ recheck_days で再訪する（見送った案を出し直す機会にもなる）。同じ主題のページが
        # 現れた・変わった（subject）ときは周囲の変化として期限を待たずに見る。
        # 再訪で同じ案になれば、propose が既存の提案（承認待ち・却下・期限切れ・反映済み）のキーを返すだけで、
        # 提案は重複させず確認日時だけを進める。
        kind = "changed" if row.get("subject") != subject else due_kind(ledger, memory, now, conf["recheck_days"])
        if kind:
            pending.append(key)
            kinds[key] = kind
    recheck_total = sum(kind == "recheck" for kind in kinds.values())
    result.setdefault("recheck", {"pages": 0, "memories": 0})["memories"] = recheck_total
    if not writer.scan_complete:
        # 入力が欠落した回は昇華の案を出さないが、未処理の件数だけは数える（番の間隔に使う。読めないページの分
        # 昇華済みを見落として多めに数えても、間隔が短くなるだけで安全側）。
        result["remaining"]["memories"] = len(pending)
        return
    # 既に昇華された記憶、無効になった記憶の案は片付ける。入力が欠落した回は判断を保留する。
    inactive = (memories.keys() - candidates.keys()) & ledger["targets"].keys()
    for ident in sorted(inactive):
        if "subject" in ledger["targets"][ident] and close_stale(
                ledger, writer.wiki, ident, set(), writer.stamp, result, SUBLIMATE_KINDS, writer.found):
            ledger["targets"][ident].pop("subject", None)
    epoch = lambda day: dt.datetime.combine(day, dt.time()).timestamp() if day else 0.0  # noqa: E731
    latest = {k: max(epoch(candidates[k]["updated"]), candidates[k]["mtime"]) for k in pending}
    # 再訪（版も主題も同じ）は前回見た時刻、それ以外は作られた日で古い順に並べる（ページと同じく古い順の枠が再訪に効く）。
    oldest = {k: (_stamp_ts(ledger["targets"][k].get("checked_at", "")) if kinds[k] == "recheck"
                  else epoch(candidates[k]["created"]) or candidates[k]["mtime"]) for k in pending}
    # 同点なら点の高い記憶を先に。学習の補助点（却下の履歴）は処理順だけに使う。
    order_bonus = {k: bonus.get(k, 0.0) * 100 + candidates[k]["score"] for k in pending}
    limit = daily_limit(ledger, conf, "memories")
    chosen = allocate(pending, latest, oldest, order_bonus, limit, ledger["memory_backlog_next"]) if limit > 0 else []
    ledger["daily"]["memories"] += len(chosen)
    if pending and len(chosen) < min(conf["max_memories"], len(pending)):
        result["daily_capped"] = True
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
            recheck_total -= kinds[key] == "recheck"
    result["remaining"]["memories"] = len(pending) - result["memories"]
    result["recheck"]["memories"] = recheck_total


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
    finding = meta.get("finding", "")
    return bool(targets) and isinstance(finding, str) and proposal_key(kind, targets, finding) == meta.get("proposal")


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
        if path.name == "まとめ.md" and text.startswith(SUMMARY) and result["state"] == "error":
            if not quarantine_anywhere(wiki, path, hub):
                found.append(("withdraw_failed", FOLDER))
                result["hold"] = "withdraw_failed"
            continue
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
            posts.ensure_gitignore(private, posts.INBOX_IGNORE)
            directory.mkdir(parents=True, exist_ok=True)
            quarantine_note(path, directory)
            return True
        except (OSError, ValueError):
            continue
    directory = hub / ".goalie" / "curate-quarantine"
    try:
        kd._no_links(hub, directory)
        directory.mkdir(parents=True, exist_ok=True)
        posts.ensure_gitignore(directory, posts.INBOX_IGNORE)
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
        posts.verify_private_git_path(dest)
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


def prune(ledger: dict, stamp: str, gone=frozenset()) -> None:
    """片付いた提案は KEEP_DAYS で外す。却下と期限切れは、対象の版が変わって効かなくなったものだけを外す
    （処理済みも再訪するので、版が今のままの却下・期限切れを外すと同じ案を出し直してしまう）。

    反映・判断・手作業待ちの履歴は HISTORY_DAYS で外す。ただし学習の連続判定に要る、
    種類・区分ごとの直近 GRADUATE_DAYS 日分と直近 PAUSE_REJECTS 件の判断は残す。
    共有側に対象の名前を書いた反映（retained）は、撤回・取り消しが済むか対象が消える（gone）まで外さない。"""
    applied = ledger["applied"]
    for key in [k for k, e in applied.items() if _older(e.get("undone_at") or e["at"], stamp, HISTORY_DAYS)
                and (e.get("undone_at") or k in gone or not retained(e))]:
        del applied[key]
    for kind in list(ledger["decisions"]):
        events = ledger["decisions"][kind]
        keep = set()
        for visibility in {e.get("visibility", "") for e in events}:
            group = [n for n, e in enumerate(events) if e.get("visibility", "") == visibility]
            days = sorted({events[n]["at"][:10] for n in group})[-GRADUATE_DAYS:]
            keep.update(n for n in group if events[n]["at"][:10] in days)
            keep.update(group[-PAUSE_REJECTS:])
        events[:] = [e for n, e in enumerate(events) if n in keep or not _older(e["at"], stamp, HISTORY_DAYS)]
        if not events:
            del ledger["decisions"][kind]
    current = {ident: row["hash"] for ident, row in ledger["targets"].items() if not row.get("missing")}
    for key in list(ledger["proposals"]):
        row = ledger["proposals"][key]
        if key in applied:
            continue
        closed = row.get("closed_at", "")
        if row["state"] == "resolved" and _older(closed, stamp):
            del ledger["proposals"][key]
        elif row["state"] in ("applied", "manual") and _older(closed, stamp, HISTORY_DAYS):
            del ledger["proposals"][key]
        elif row["state"] in ("rejected", "expired"):
            # 却下日ではなく、旧版になった日から保持期間を数える。期限切れも却下と同じく、対象の版が今のままなら
            # 残す（処理済みも recheck_days ごとに再訪するので、記録を外すと同じ案を出し直してしまう）。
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
            message += f"。共有の提案を {result['withdrawn']} 件退避し、反映を保留します"
            if result["hold"] == "withdraw_failed":
                message += "（要確認・共有停止未完了）"
        return message
    if result.get("withdraw_only"):
        out = ["ナレッジの整理は無効です。共有の撤回・監査のみ実施しました"]
    elif result.get("audit_only"):
        out = ["共有境界の監査と回答処理のみ、" + counts_line(result.get("counts", {}))]
    else:
        made = result["proposals"]
        out = [f"整理: ページ {result['pages']} 件を確認、昇華: 記憶 {result['memories']} 件を確認、"
               f"提案 {made['public'] + made['private']} 件（共有 {made['public']}・非共有 {made['private']}）"
               + "、" + counts_line(result.get("counts", {}))]
    if result.get("clock_held"):
        out.append("日付が戻っているため新規候補の処理を保留し、回答・監査は続けます")
    rest = result["remaining"]
    backlog = result.get("backlog")
    if backlog:
        # 未処理を数えきれた回は、未処理と再訪待ちの件数と次の回の目安を 1 行で出す（「残り」の行と同じことを 2 回言わない）。
        line = unknown_line(backlog) if backlog.get("unknown") else backlog_counts(backlog)
        next_run = "次の探索" if result.get("audit_only") else "次の回"
        if backlog["fixed"]:
            line += f"。{next_run}は設定（schedule）の間隔どおり"
        else:
            line += f"。{next_run}はおよそ {backlog['interval_min']} 分後（{backlog['reason']}ため）"
        out.append(line)
    elif rest["pages"] or rest["memories"]:
        out.append(f"残り ページ {rest['pages']} 件・記憶 {rest['memories']} 件は次の回に続けます")
    if result.get("widened"):
        widened = result["widened"]
        out.append(f"未処理が多いので、この回の上限をページ {widened['pages']} 件・記憶 {widened['memories']} 件に"
                   "広げました（1 日の上限は変えません）")
    if result.get("daily_capped"):
        daily = result["daily"]
        out.append(f"1 日の上限（ページ {daily['pages']['limit']} 件・記憶 {daily['memories']['limit']} 件）に"
                   "達したので、新しい整理と昇華は明日続けます")
    if result["rejected"] or result["resolved"]:
        out.append(f"却下 {result['rejected']} 件・片付いた提案 {result['resolved']} 件")
    if result.get("deferred"):
        out.append(f"上限で見送った提案 {result['deferred']} 件")
    if result.get("paused"):
        out.append("止めている種類 " + "、".join(KINDS[k] for k in result["paused"]))
    if result.get("retracted"):
        out.append(f"非共有になったページの index・タグ分類の行を外しました {result['retracted']} 件")
    if result.get("released"):
        out.append("まとめの指示で反映の保留を解除しました")
    if result["missing"]:
        out.append(f"見つからなくなった対象 {result['missing']} 件（削除扱いにせず印だけ残しました）")
    if result.get("withdrawn") or result.get("restored"):
        out.append(f"共有の提案の退避 {result.get('withdrawn', 0)} 件・共有へ戻した提案 {result.get('restored', 0)} 件")
    if result.get("hold") == "withdraw_failed":
        out.append("要確認・共有停止未完了のため 反映を保留します")
    elif result.get("hold") == "leak":
        out.append("非共有の漏れを見つけたので、反映を保留する印を台帳に残しました")
    elif result.get("hold") in ("journal", "retract"):
        out.append(HOLD_LABELS[result["hold"]] + "。まとめで保留を解除するまで反映を止めます")
    elif result.get("hold"):
        out.append("共有の提案の出典または版を確認できないため、提案を非共有へ退避し、反映を保留する印を台帳に残しました")
    for kind, count in sorted(result.get("warnings", {}).items()):
        out.append(f"警告: {WARNING_LABELS[kind]} {count} 件")
    return "\n".join(out)


def failed(result: dict) -> bool:
    """成功扱いにしない結果か（台帳の破損・段の失敗・警告がある）。"""
    return result["state"] == "error" or bool(result.get("warnings"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="goalie knowledge", description="Wiki の整理と記憶の昇華の候補を確認・反映する")
    commands = parser.add_subparsers(dest="command", required=True)
    go = commands.add_parser("curate", help="未処理のページと記憶を上限まで見て、提案ノートを書く")
    go.add_argument("--max-pages", type=int, help=f"1 回に見る Wiki のページ数（既定 {MAX_PAGES}。"
                                                  f"1 日の上限 既定 {MAX_PAGES_PER_DAY} は手動の実行でも効く）")
    go.add_argument("--max-memories", type=int, help=f"1 回に見る昇華候補の記憶の数（既定 {MAX_MEMORIES}。"
                                                     f"1 日の上限 既定 {MAX_MEMORIES_PER_DAY} は手動の実行でも効く）")
    audit = commands.add_parser("audit", help="共有境界の監査と回答処理だけを行う")
    undo_cmd = commands.add_parser("undo", help="反映を取り消す")
    undo_cmd.add_argument("id", metavar="ID", help="反映の ID")
    for command in (go, audit):
        command.add_argument("--json", action="store_true", help="JSON で表示")
    for command in (go, audit, undo_cmd):
        command.add_argument("--dir", required=True, help="ハブのフォルダ")
    check = commands.add_parser("selfcheck", help="自動反映への昇格を判定する仕組みを失敗見本で確かめる（Vault は読まない）")
    check.add_argument("--dir", help="ハブのフォルダ（省略可。読まない）")
    args = parser.parse_args(argv)
    if args.command == "selfcheck":
        ok, line = selfcheck_line()
        print(line)
        return EXIT_OK if ok else EXIT_ERROR
    if args.command == "undo":
        return undo(Path(args.dir), args.id)
    limits = {}
    if args.command == "curate":
        limits = {"max_pages": args.max_pages, "max_memories": args.max_memories}
    for name, value in limits.items():
        _, low, high = LIMITS[name]
        if value is not None and not low <= value <= high:
            parser.error(f"--{name.replace('_', '-')} は {low}〜{high} で指定してください")
    try:
        result = run(Path(args.dir), **limits, audit_only=args.command == "audit")
        print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else describe(result))
        if result["state"] == "locked":
            return EXIT_LOCKED
        return EXIT_ERROR if failed(result) else EXIT_OK
    except (OSError, ValueError) as exc:
        print(f"knowledge {args.command}: 実行できません ({type(exc).__name__})", file=sys.stderr)
        return EXIT_ERROR
