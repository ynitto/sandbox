"""集約マークダウン（外の仕組みが取得して決定的に集約した .md）を読み、投稿を項目として返す。

goalie は読むだけで、集約マークダウンへ書き戻さない。判断・既読・印は goalie の台帳だけが持つ。
置き場所はハブの .goalie/config/goalie.json の posts に書く:

    "posts": {"public": ["<絶対パス>", ...], "private": ["<絶対パス>", ...],
               "sources": {"teams": "public", ...}, "kinds": {"meeting": "public"}, "me": ["呼び名", ...]}

sources はソースごとの共有の上限。未登録のソースは非共有として読む。キーが無い（未設定）ときも
非共有として読むが、空の {}（すべて非共有として記録済み）とは区別する。Teams のチャット・DM は
設定・宣言にかかわらず常に非共有。会議は既定で非共有で、取得元（teams-meeting など）は sources に、種類
（kind: meeting）と Teams の会議の位置は kinds の meeting に public を書いたときだけ共有になりうる。
非共有のものが共有の置き場にあれば読まずに警告する（forced_private）。

ファイルの frontmatter（必須）: schema_version・source・scope。
visibility（public か private）は任意。省略時は置き場所に従い、共有には取得元の public 登録も必要。
任意: title・thread_id（ファイル単位の所属）・channel・updated_at（版の日時の既定値）・count（属性行の複数投稿では必須、明示された JSON の投稿境界では任意）・
kind（投稿の種類。投稿の属性でも書け、無ければファイルから継ぐ）。kind が DM か、kinds で共有可にしていない会議・未知の
種類なら、取得元・visibility・posts.sources にかかわらず常に非共有（共有の置き場にあれば読まずに警告する）。
既知の共有 kind（channel・mail など）と kind: chat・group-chat は種類だけで非共有にせず、置き場所・
visibility・取得元の上限に従う。kind の無いファイルは従来どおり。kind は共有化の根拠にしない。
visibility・kind は重複キー・大文字小文字の違うキーで重ねても、ファイルと投稿の両方にあっても、最も厳しい値
を効かせる。投稿の緩い値でファイルの値を上書きしない。

check コマンドは警告の一覧の後に書式の棚卸し（inventory。件数・種別・キー名だけ）を出す。

投稿は 4 つの形を読む。
1. 1 ファイル複数投稿: コードフェンスの外の「## 見出し」の直後に属性行（key: value）が続く節が 1 投稿。
   属性行の後の空行から次の節の見出しまでが本文。属性行の続かない「## 見出し」、フェンスの中の見出し、
   エスケープした「\\## 見出し」は本文の一部。count と節の数が合わないファイルは丸ごと保留する。
2. 1 ファイル 1 投稿: frontmatter に投稿の ID がある。本文全体が投稿の本文。
3. HTML コメント形式: フェンス外の独立した <!-- post {JSON} --> の行で投稿を区切る。
   直前の #/## 等の見出し（空行可）は題とする。at・share・container・subject は既存属性へ読み替える。
   count があれば照合する。省略時は JSON コメントの投稿全件を検査する。属性行との混在や壊れたコメントは保留する。
4. frontmatter 配列形式（読み取り互換）: frontmatter の posts（JSON 配列）と ## [post:連番] 見出しを照合。

投稿の必須: ID（id・post_id・external_id・message_id）・日時（posted_at・日時）・本文
（deleted: true またはタイムゾーン付き削除日時のときは本文なしでよい）。thread_id・channel・title はファイルの frontmatter から継ぐ。
任意: author（省略・空文字・JSON null は書き手不明）・url・visibility・deleted・assignee・due_at・needs_reply・status・title・channel・thread_rule
（gitlab・jira・system のとき、同じ鍵で何度も来る通知として扱う）。

必須が欠けたファイル・投稿、ID 未確定の投稿、共有の置き場にある非共有のファイル・投稿は読まずに警告にする
（load の戻り値・check コマンド）。非共有の置き場にある投稿は、区分の記載にかかわらず非共有として扱う。
削除は deleted: true またはタイムゾーン付き削除日時の明示だけ。入力に無い投稿は消えたとみなさない（出来事の台帳側はそのまま残す）。
goalie は ID を採番しない。
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
import zlib
from collections import Counter
from itertools import chain, combinations
from pathlib import Path, PureWindowsPath

CONFIG = Path(".goalie/config/goalie.json")
SCHEMA_VERSIONS = ("1",)
VISIBILITIES = ("public", "private")
PLACES = ("public", "private")
MARKS_VERSION = 2
MARKS = ("assignee", "due_at", "needs_reply")              # 印付け（posts_mark.py）が台帳に持つ欄
OLD_MARKS_LEDGER = Path(".goalie/discovery/intake-marks.json")
MARKS_LEDGER = Path(".goalie/discovery/posts-marks.json")  # 印付けの台帳（集約マークダウンには書かない）
TRUE = {"true", "yes", "1"}
# 投稿の属性名。別名は左の名前に読み替える（大文字小文字と - / _ の違いは区別しない）。
ALIASES = {
    "post_id": "id", "external_id": "id", "message_id": "id",
    "日時": "posted_at", "date": "posted_at", "datetime": "posted_at",
}
POST_KEYS = ("id", "thread_id", "posted_at", "author", "url", "visibility", "deleted", "assignee", "due_at",
             "needs_reply", "status", "title", "channel", "thread_rule", "kind")
VERSION_KEYS = ("observed_at", "updated_at", "edited_at")
FILE_KEYS = ("schema_version", "source", "scope")
# frontmatter の任意項目（必須の FILE_KEYS・投稿の属性・版の日時と合わせて「既知のキー」とする。棚卸しで使う）。
FILE_OPTIONAL_KEYS = ("title", "thread_id", "channel", "updated_at", "count", "kind", "posts")
# goalie.json の posts で読むキー。これ以外（旧設定の archive_shared・teams・wiki など）は読まない。
CONFIG_KEYS = frozenset({"public", "private", "sources", "kinds", "me", "allow_private_copilot"})
# 投稿の種類（kind）。KINDS は共有の上限に従う既知の種類。DM・会議は既知の集合に
# 入れず private_class で見分ける（DM は常に非共有）。未知の値は安全側で非共有として扱う。会議と未知の値は
# posts.kinds で共有可にできる。kind は共有化しない。
KINDS = frozenset({"channel", "mail", "email", "thread", "post", "announcement", "task", "ticket", "document",
                   "chat", "group-chat", "groupchat", "チャット", "グループチャット"})
UNRESOLVED_IDS = {"未確定", "id未確定", "unresolved", "undetermined", "unknown", "tbd", "?"}
# 資格情報らしい名前のファイル・フォルダは走査しない（discovery と同じ考え方）。
PRIVATE_NAME = re.compile(
    r"(?:^|[._ -])(?:credentials?|secrets?|passwords?|tokens?|private[-_ ]key|api[-_ ]key|id_rsa|id_ed25519)(?:$|[._ -])",
    re.I,
)
PRIVATE_SUFFIXES = {".pem", ".key", ".pfx", ".p12", ".kdbx"}
ATTRIBUTE = re.compile(r"^\s*([A-Za-z][\w-]*|日時)\s*[:：]\s*(.*?)\s*$")
SECTION = re.compile(r"^##(?!#)\s+(.*?)\s*#*\s*$")
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")   # コードフェンスの開き・閉じ（CommonMark と同じ）


# ---------------------------------------------------------------- 書き込みの部品（ほかのモジュールも使う）

def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix="." + path.name + ".", delete=False) as stream:
        temp = Path(stream.name)
        stream.write(data)
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


# Git の除外は非共有の置き場所に限定する。投稿の取り込み・モデル利用の判定とは別。
INBOX_IGNORE = ("/*", "!/.gitignore")
WIKI_IGNORE = ("/private/",)


# 読み手の最低限の契約として非共有にするもの（宣言の誤りでも共有側に出さない）。
# チャット・DM は設定でも緩められない。会議は既定で非共有だが、本人が明示的に登録したときだけ共有になりうる
# （取得元は posts.sources、種類と Teams の会議の位置は posts.kinds の meeting）。
# 取得元・種類の名前に含まれていたら該当する語（表記ゆれ: CamelCase・区切り文字・大文字小文字・全角を同じに扱う）。
FIXED_PRIVATE_WORDS = frozenset({"chat", "chats", "dm", "dms"})
FIXED_PRIVATE_TEXT = ("チャット",)
MEETING_WORDS = frozenset({"meeting", "meetings"})
MEETING_TEXT = ("会議", "ミーティング")
# Teams の channel・scope・フォルダの区切りに現れたら該当する語。
FIXED_PRIVATE_PLACES = frozenset({"chat", "chats", "dm"})


class Ceilings(dict):
    """取得元ごとの共有の上限（read_sources の結果）。kinds は posts.kinds で共有可にした種類。"""

    kinds = frozenset()


def _source_name(source: str) -> str:
    return source.strip().casefold().replace("_", "-")


def source_words(source: str) -> set[str]:
    """取得元の名前を語に分ける（「MeetingNotes」→ meeting・notes、「Teams-DM」→ teams・dm）。

    区切り文字で分けた語、CamelCase の境目でも分けた語、隣り合う語をつないだ語（「DMs」→ d・ms・dms）を返す。"""
    text = unicodedata.normalize("NFKC", str(source or ""))
    words = {part for part in re.split(r"[^0-9a-z]+", text.casefold()) if part}
    camel = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text))
    parts = [part for part in re.split(r"[^0-9a-z]+", camel.casefold()) if part]
    words.update(parts)
    words.update(a + b for a, b in zip(parts, parts[1:]))
    return words


def private_class(name: str) -> str:
    """取得元・種類の名前の区分。fixed はチャット・DM（設定でも共有にできない）、meeting は会議（既定は非共有で、
    設定で共有にできる）、"" はどちらでもない。両方の語を含む名前は fixed。"""
    text = unicodedata.normalize("NFKC", str(name or ""))
    words = source_words(name)
    if FIXED_PRIVATE_WORDS & words or any(word in text for word in FIXED_PRIVATE_TEXT):
        return "fixed"
    if MEETING_WORDS & words or any(word in text for word in MEETING_TEXT):
        return "meeting"
    return ""


def forced_private(source: str, *places: str, sources: dict[str, str] | None = None) -> str:
    """取得元か位置で非共有と決まる理由（なければ ""）。places は channel・scope・フォルダ（「teams/chat/…」
    「chat/…」の形を見る）。sources は read_sources の結果で、省略時は会議も非共有として扱う。"""
    name, group = _source_name(source), private_class(source)
    if group == "fixed":
        return FIXED_REASON
    if group == "meeting" and (sources or {}).get(name) != "public":
        return "会議の取得元。共有するには goalie.json の posts.sources に public で登録します"
    if name != "teams" and group != "meeting":
        return ""
    parts = {part for place in places for part in str(place or "").casefold().replace("\\", "/").split("/")}
    if FIXED_PRIVATE_PLACES & parts:
        return FIXED_REASON
    if name == "teams" and MEETING_WORDS & parts and "meeting" not in getattr(sources, "kinds", ()):
        return f"Teams の会議。{MEETING_HINT}"
    return ""


def kind_name(kind: str) -> str:
    return unicodedata.normalize("NFKC", str(kind or "")).strip().casefold().replace("_", "-")


def kind_state(kind: str, sources: dict[str, str] | None = None) -> str:
    """投稿の種類（kind）の扱い。"" は記載なし、known は既知、private は DM（常に非共有）、meeting は共有可に
    していない会議（非共有）、unknown は未知の値（安全側で非共有として扱う）。posts.kinds で共有可にした会議・
    未知の種類は known。複数の種類（merged_kind）なら最も厳しい扱い。kind は共有化の根拠にしない。"""
    shared = getattr(sources, "kinds", frozenset())

    def state(text):
        # 種類の明示と公開範囲は別。既知の chat は取得元・配置・visibility の判定に委ねる。
        if kind_name(text) in KINDS:
            return "known"
        group = private_class(text)
        if group == "fixed":
            return "private"
        if group == "meeting":
            return "known" if "meeting" in shared else "meeting"
        return "known" if kind_name(text) in shared else "unknown"

    found = {state(text) for text in str(kind or "").splitlines() if text.strip()}
    return next((name for name in ("private", "meeting", "unknown", "known") if name in found), "")


FIXED_REASON = "Teams のチャット・DM"
MEETING_HINT = "共有するには goalie.json の posts.kinds で meeting を public にします"
KIND_REASONS = {"private": "種類がチャット・DM", "meeting": f"種類が会議。{MEETING_HINT}",
                "unknown": "未知の種類（kind）のため安全側で非共有。共有するには goalie.json の posts.kinds に"
                           "その種類を public で登録します"}


def _strictness(value) -> int:
    lowered = str(value or "").strip().lower()
    return 0 if not lowered else 3 if lowered == "private" else 1 if lowered == "public" else 2   # 不正な値は読まない側へ


def strictest(*values) -> str:
    """visibility の宣言のうち最も厳しい値（private ＞ 不正な値 ＞ public。同じ強さなら先の値、無ければ ""）。
    重複キー・綴りの違うキー・ファイルと投稿の両方にあっても、後の緩い値で上書きしない。"""
    best = ""
    for value in values:
        if _strictness(value) > _strictness(best):
            best = str(value).strip()
    return best


def merged_kind(*values) -> str:
    """重ねて書かれた kind の宣言を、違う種類をすべて残して改行でつなぐ（無ければ ""）。

    どの種類を共有にしてよいかは設定で変わるので、設定を見ない段階では 1 つに絞らない。kind_state が全部を見て、
    最も厳しい扱いにする。"""
    found = {}
    for value in values:
        for text in str(value or "").splitlines():
            if text.strip():
                found.setdefault(kind_name(text), text.strip())
    return "\n".join(found.values())


def _put(fields: dict, name: str, value: str, *, first: bool = False) -> None:
    """属性を 1 つ貯める。visibility・kind は同じ名前で重ねても厳しい扱いになるよう残し、それ以外は first なら先、
    でなければ後の値を使う。"""
    key = _key(name)
    if key == "visibility":
        fields[name] = strictest(fields.get(name, ""), value) or value
    elif key == "kind":
        fields[name] = merged_kind(fields.get(name, ""), value) or value
    elif first:
        fields.setdefault(name, value)
    else:
        fields[name] = value


def gitignore_content(root: Path, rules: tuple[str, ...]) -> tuple[Path, bytes, bytes]:
    """手書きを保持し、管理ブロックを一度だけ末尾に加える。"""
    path = Path(root) / ".gitignore"
    if path.is_symlink():
        raise ValueError("Git 除外の .gitignore がリンクです")
    original = path.read_bytes() if path.exists() else b""
    block = ("# Goalie: private intake (do not commit)\n" + "\n".join(rules) + "\n").encode("utf-8")
    # CRLF の既存ルールも認識する。
    normalized = original.replace(b"\r\n", b"\n")
    if block in normalized:
        return path, original, original
    return path, original, original + (b"\n" if original and not original.endswith(b"\n") else b"") + block


def ensure_gitignore(root: Path, rules: tuple[str, ...]) -> None:
    path, before, after = gitignore_content(root, rules)
    if before != after:
        _atomic_write(path, after)


def git_for(root: Path) -> str | None:
    parent = root.resolve()
    if not any((folder / ".git").is_file() or (folder / ".git/HEAD").is_file()
               for folder in (parent, *parent.parents)):
        return None  # 現在 Git 管理外
    git = shutil.which("git")
    if not git:
        raise ValueError("非共有データの Git 除外を確認できません。Git を利用可能にしてください")
    return git


def tracked_ignored(root: Path) -> bool:
    """Git から除外されていても索引上で追跡中のファイルがあるか（名前は出さない）。"""
    git = git_for(root)
    if not git or not root.is_dir():
        return False
    result = subprocess.run([git, "-C", str(root), "ls-files", "-z", "-ci", "--exclude-standard", "--", "."],
                            capture_output=True, check=False)
    if result.returncode != 0:
        raise ValueError("Git の既存追跡を確認できません")
    return bool(result.stdout)


def verify_private_git_path(path: Path) -> None:
    """既存追跡・再包含・別の Git リポジトリなどを検知。Git 履歴や索引は変更しない。"""
    parent = path.parent.resolve()
    git = git_for(parent)
    if not git:
        return  # 今は Git 管理外。今後のため ignore は既に用意している。
    result = subprocess.run([git, "-C", str(parent), "check-ignore", "-q", "--", path.name],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    if result.returncode != 0:
        raise ValueError("非共有データの保存先が Git で除外されていません（既存追跡・再包含も確認してください）")


# ---------------------------------------------------------------- 置き場所

def _read_settings(hub: Path) -> dict:
    path = Path(hub) / CONFIG
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path} を読めません ({type(exc).__name__})") from exc
    return data


def read_config(hub: Path) -> dict:
    return config_block(_read_settings(hub))


def _place_key(value: str):
    windows = PureWindowsPath(value)
    return windows if windows.drive else Path(value)


def config_block(data: dict, *, migrate=False) -> dict:
    """旧設定が残る間は両方で許可された共有だけを使う。旧単独の置き場所は移行時だけ復元する。"""
    current = data.get("posts", {}) if isinstance(data, dict) else None
    if not isinstance(current, dict):
        raise ValueError("goalie.json の posts はオブジェクトにしてください")
    if "intake" not in data:
        return current
    old = data["intake"]
    if not isinstance(old, dict):
        raise ValueError("goalie.json の intake はオブジェクトにしてください")
    if "posts" not in data:
        keys = CONFIG_KEYS if migrate else ("sources", "me")
        return {k: v for k, v in old.items() if k in keys}

    merged = dict(current)
    for key in ("public", "private", "me"):
        new, prior = current.get(key, []), old.get(key, [])
        if not all(isinstance(seq, list) and all(isinstance(x, str) for x in seq) for seq in (new, prior)):
            raise ValueError(f"goalie.json の posts・intake の {key} は文字列の配列にしてください")
        if key not in old and key not in current:
            continue
        if key == "me":
            # 明示の空配列は「印付けをしない」という停止指定。片方でも空なら和集合にせず空を残す。
            stopped = (key in current and not new) or (key in old and not prior)
            merged[key] = [] if stopped else list(dict.fromkeys(new + prior))
            continue
        # 非共有側のコピーを見落とさないように両方の置き場所を読む。
        paths = {}
        prior_keys = {_place_key(x) for x in prior}
        for value in (new + prior if key == "private" else new):
            normalized = _place_key(value)
            if key == "private" or normalized in prior_keys:
                paths.setdefault(normalized, value)
        merged[key] = list(paths.values())
    if "sources" in old or "sources" in current:
        a, b = read_sources(current), read_sources(old)
        merged["sources"] = {k: "public" if a.get(k) == b.get(k) == "public" else "private"
                             for k in dict.fromkeys([*a, *b])}
    if "kinds" in old or "kinds" in current:
        a, b = read_kinds(current), read_kinds(old)
        merged["kinds"] = {k: "public" if a.get(k) == b.get(k) == "public" else "private"
                           for k in dict.fromkeys([*a, *b])}
    flag = "allow_private_copilot"
    if flag in current or flag in old:   # 明示した側だけで止める。未設定は明示 false にしない
        merged[flag] = all(block[flag] is True for block in (current, old) if flag in block)
    return merged


def read_roots(hub: Path, *, migrate=False) -> dict[str, list[Path]] | None:
    """集約マークダウンの置き場所 {"public": [...], "private": [...]}。どちらも無ければ None。"""
    block = config_block(_read_settings(hub), migrate=migrate)
    places: dict[str, list[Path]] = {}
    for place in PLACES:
        values = block.get(place, [])
        if not isinstance(values, list) or any(not isinstance(value, str) or not value.strip() for value in values):
            raise ValueError(f"goalie.json の posts.{place} は絶対パスの配列にしてください")
        if any(not Path(value).is_absolute() for value in values):
            raise ValueError(f"goalie.json の posts.{place} は絶対パスで指定してください")
        places[place] = list(dict.fromkeys(Path(value) for value in values))
    if not places["public"] and not places["private"]:
        return None
    read_sources(block)
    for shared in places["public"]:
        for private in places["private"]:
            shared, private = shared.resolve(), private.resolve()
            if shared == private or shared.is_relative_to(private) or private.is_relative_to(shared):
                raise ValueError("集約マークダウンの共有と非共有の置き場所は重ねられません（別のフォルダにしてください）")
    return places


def read_kinds(block: dict) -> dict[str, str]:
    """種類ごとの共有の上限（posts.kinds: {"meeting": "public", "whiteboard": "public"}）。省略した種類は非共有。

    書けるのは会議（meeting）と、goalie が知らない種類。DM などは共有にできず、既知の種類は取得元の上限に従うので拒否する。"""
    kinds = block.get("kinds", {})
    if not isinstance(kinds, dict) or any(value not in VISIBILITIES for value in kinds.values()):
        raise ValueError("goalie.json の posts.kinds は {\"種類の名前\": \"public\" か \"private\"} にしてください")
    out = {}
    for name, ceiling in kinds.items():
        key = kind_name(name)
        if not key or len(key.splitlines()) != 1:
            raise ValueError("goalie.json の posts.kinds に空か複数行の名前があります")
        if key in KINDS:
            raise ValueError(f"goalie.json の posts.kinds: {name} は既知の種類です（posts.sources の登録に従うので不要です）")
        group = private_class(name)
        if group == "fixed":
            raise ValueError(f"goalie.json の posts.kinds: {name} は非共有に固定されています")
        if group == "meeting" and key != "meeting":
            raise ValueError(f"goalie.json の posts.kinds: {name} は meeting と書いてください（会議の種類をまとめて扱います）")
        out[key] = "private" if out.get(key) == "private" else ceiling
    return out


def read_sources(block: dict) -> Ceilings:
    """ソースごとの共有の上限（posts.sources: {"teams": "public", ...}）。未登録のソースは非共有として読む。

    上限は厳しくする方向にだけ働く。常に非共有のソース（チャット・DM）を public で登録した設定は拒否する。
    会議のソースは public で登録したときだけ共有になりうる。"""
    sources = block.get("sources", {})
    if not isinstance(sources, dict):
        raise ValueError("goalie.json の posts.sources は {\"ソース名\": \"public\" か \"private\"} にしてください")
    ceilings = Ceilings()
    ceilings.kinds = frozenset(name for name, value in read_kinds(block).items() if value == "public")
    for name, ceiling in sources.items():
        if not isinstance(name, str) or not name.strip() or ceiling not in VISIBILITIES:
            raise ValueError("goalie.json の posts.sources の値は public か private にしてください")
        if ceiling == "public" and private_class(name) == "fixed":
            raise ValueError(f"goalie.json の posts.sources: {name} は非共有に固定されています（public にできません）")
        key = _source_name(name)
        ceilings[key] = "private" if ceilings.get(key) == "private" else ceiling
    return ceilings


def sources_state(block) -> str:
    """posts.sources の状態。unset（キーなし）と empty（明示の {}）を区別する。"""
    if not isinstance(block, dict):
        return "invalid"
    if "sources" not in block:
        return "unset"
    sources = block["sources"]
    if not isinstance(sources, dict):
        return "invalid"
    if not sources:
        return "empty"
    try:
        read_sources(block)
    except (TypeError, ValueError):
        return "invalid"
    return "registered"


def sources_line(block, *, doctor: bool = False) -> str:
    """ウィザードと診断で使う、共有する取得元の 1 行。doctor には保存操作が無いので直し方を分ける。"""
    state = sources_state(block)
    if state == "unset":
        if doctor:
            return ("共有する取得元：未登録（すべて非共有として扱います）。"
                    "共有したい取得元は goalie system setup の「Teams・メールの読み込み」で登録してください。"
                    "すべて非共有のままでよければ、goalie system setup を対話で開いて保存を確定すると記録され、"
                    "この警告は出なくなります（Teams・メールの読み込みを使っていない場合は対応不要です）")
        return ("共有する取得元：未登録（すべて非共有として扱います）。"
                "共有したい取得元は goalie system setup の「Teams・メールの読み込み」で登録してください。"
                "このまま保存を確定すると「すべて非共有」として記録され、警告は出なくなります")
    if state == "empty":
        return "共有する取得元：登録なし（すべて非共有として記録済み。共有の置き場の投稿も非共有で処理します）"
    if state == "invalid":
        return ("共有する取得元：登録エラーです。共有としては扱いません。"
                "goalie system setup の「Teams・メールの読み込み」で共有区分を直してください")
    ceilings = read_sources(block)
    registered = "、".join(f"{key}={'共有可' if value == 'public' else '非共有'}" for key, value in ceilings.items())
    kinds = "・".join(sorted(ceilings.kinds)) or "なし"
    return registered + f"（未登録は非共有、チャット・DM は非共有固定、会議と未知の種類のうち共有可: {kinds}）"


def all_roots(places: dict[str, list[Path]] | None) -> list[Path]:
    return [root for place in PLACES for root in (places or {}).get(place, [])]


# ---------------------------------------------------------------- 読み取り

# 欠落は任意だが、明示された区分の空値や引用符付きキーを「欠落」に化けさせない。
_VISIBILITY_LINE = re.compile(r"""^\s*(?:visibility|'visibility'|"visibility")\s*[:：]\s*(.*?)\s*$""", re.I)


def _visibility_pair(line: str) -> tuple[str, str] | None:
    match = _VISIBILITY_LINE.match(line)
    if not match:
        return None
    return "visibility", _value(match[1]).strip() or "?"


_POSTS_LINE = re.compile(r"^(?:posts|\'posts\'|\"posts\")\s*:\s*(.*?)\s*$", re.I)


def parse_frontmatter(text: str, *, strict_visibility: bool = False) -> tuple[dict, str]:
    """--- で囲んだ冒頭の key: value（文字列のみ）と本文を返す。閉じていなければ ({}, text)。"""
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return {}, text
    fields = {}
    for number, line in enumerate(lines[1:], 1):
        if line.strip() in ("---", "..."):
            return fields, "".join(lines[number + 1:])
        if strict_visibility and (pair := _visibility_pair(line)):
            _put(fields, *pair)
            continue
        if match := _POSTS_LINE.match(line):
            fields.setdefault("posts", []).append(match[1])
            continue
        match = re.match(r"^([\w-]+)\s*:\s*(.*?)\s*$", line)
        if not match or not match[2]:
            continue
        key, value = match.groups()
        _put(fields, key, _value(value))   # visibility・kind は重ねても厳しい方を残す
    return {}, text


def _value(value: str) -> str:
    if value.startswith('"'):
        try:
            loaded = json.loads(value)
            value = loaded if isinstance(loaded, str) else str(loaded)
        except ValueError:
            value = value.strip('"')
    elif value.startswith("'") and value.endswith("'") and len(value) > 1:
        value = value[1:-1]
    return value.encode("utf-8", "replace").decode("utf-8")


def _private(name: str) -> bool:
    return bool(PRIVATE_NAME.search(name)) or any(s.lower() in PRIVATE_SUFFIXES for s in Path(name).suffixes)


def _entries(root: Path, suffixes: tuple[str, ...] | None = (".md",), *, onerror=None):
    """置き場所のファイルと stat の組。ドットファイル・資格情報らしい名前・リンクはたどらない。suffixes=None は拡張子を問わない。

    ファイルごとの resolve・is_file は Windows で遅いので、フォルダを列挙した結果（DirEntry）だけで判定する。
    実体が置き場所の中にあるか（ジャンクションなど）は、フォルダごとに 1 回確かめる。"""
    base = root.resolve()
    seen = set()
    stack = [str(root)]
    while stack:
        folder = stack.pop()
        try:
            with os.scandir(folder) as found:
                entries = sorted(found, key=lambda entry: entry.name)
        except OSError as exc:
            if onerror:
                onerror(exc)
            continue
        try:
            real = Path(folder).resolve()
        except (OSError, RuntimeError) as exc:
            if onerror:
                onerror(exc)
            continue
        if not real.is_relative_to(base) or real in seen:
            continue   # 置き場所の外を指すジャンクションと、同じ実体への二度目の到達（循環）
        seen.add(real)
        folders = []
        for entry in entries:
            name = entry.name
            try:
                if name.startswith(".") or entry.is_symlink() or _private(name):
                    continue
                if entry.is_dir():
                    folders.append(entry.path)
                elif (suffixes is None or name.lower().endswith(suffixes)) and entry.is_file():
                    yield Path(entry.path), entry.stat(follow_symlinks=False)
            except OSError as exc:
                if onerror:
                    onerror(exc)
                continue
        stack.extend(reversed(folders))


def _files(root: Path, suffixes: tuple[str, ...] | None = (".md",), *, onerror=None):
    """置き場所のファイル（規則は _entries と同じ）。"""
    for path, _ in _entries(root, suffixes, onerror=onerror):
        yield path


def _key(name: str) -> str:
    key = name.strip().replace("-", "_")
    key = key if key == "日時" else key.lower()
    return ALIASES.get(key, key)


def _normalize(fields: dict) -> dict:
    """属性名を読み替える。同じ欄が別名で 2 回あれば先のものを使う。visibility は綴り（大文字小文字・
    区切り）の違うキーで重ねても最も厳しい値を使う。"""
    out = {}
    for name, value in fields.items():
        key = _key(name)
        if key == "posts":
            out[key] = value
            continue
        if key == "visibility":
            if picked := strictest(out.get(key, ""), value):
                out[key] = "private" if picked.lower() == "private" else picked
        elif key == "kind":
            if picked := merged_kind(out.get(key, ""), value):
                out[key] = picked
        elif key not in out and str(value).strip():
            out[key] = str(value).strip()
    return out


def _moment(value: str) -> dt.datetime | None:
    try:
        moment = dt.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        return moment if moment.tzinfo else None
    except (AttributeError, ValueError):
        return None


class _MarkdownBoundaries:
    """投稿境界とフェンスの共通走査。通常の行頭 HTML コメント内は原文として保持する。"""

    def __init__(self):
        self.fence = None
        self.comment = None
        self.nested_post = None

    @property
    def comment_problem(self):
        return self.nested_post is not None or self.comment is not None

    def outside(self, number, line, *, audit_comments=False):
        if self.fence:
            closing = FENCE.match(line)
            marker = self.fence[1]
            if closing and closing[1][0] == marker[0] and len(closing[1]) >= len(marker) and not closing[2].strip():
                self.fence = None
            return False
        if self.comment is not None:
            # HTML コメントは入れ子にできない。投稿の宣言を隠さず、正常な区切りともみなさない。
            nested = bool(POST_COMMENT_START.match(line))
            if nested:
                self.nested_post = number
            if "-->" in line:
                self.comment = None
            return nested or audit_comments
        if POST_COMMENT_START.match(line):
            return True   # 専用の投稿コメント。JSON の正常性は別途検証する。
        if re.match(r"^ {0,3}<!--", line):
            if "-->" not in line[line.index("<!--") + 4:]:
                self.comment = number
            return audit_comments
        opening = FENCE.match(line)
        if opening and not (opening[1][0] == "`" and "`" in opening[2]):
            self.fence = number, opening[1]
            return False
        return True


def _outside_fences(lines, state=None, *, audit_comments=False):
    state = state if state is not None else _MarkdownBoundaries()
    for number, line in enumerate(lines):
        if state.outside(number, line, audit_comments=audit_comments):
            yield number, line


# HTML コメント形式: 連携側が出す JSON の投稿メタデータ。本文中のフェンスや
# エスケープされたコメントは区切りにしない。既存の key: value 形式とは別に判定する。
POST_COMMENT_START = re.compile(r"^<!--\s+post(?:\s|$)")
POST_COMMENT = re.compile(r"^<!--\s+post\s+(.*?)\s*-->\s*$")
COMMENT_HEADING = re.compile(r"^#{1,6}(?!#)\s+(.*?)\s*#*\s*$")
COMMENT_ALIASES = {"at": "posted_at", "share": "visibility", "container": "channel", "subject": "title"}


class _JsonPairs(list):
    """JSON のオブジェクトを配列と区別し、重複キーも検査する。"""


def _plain_json(value):
    if isinstance(value, _JsonPairs):
        return {key: _plain_json(item) for key, item in value}
    if isinstance(value, list):
        return [_plain_json(item) for item in value]
    return value


def _invalid_json_constant(value):
    raise ValueError(value)


def _comment_fields(line: str) -> tuple[dict, bool] | None:
    """投稿コメントなら属性と完全性。壊れたコメントも区切り候補として数え、黙って本文に混ぜない。"""
    if not POST_COMMENT_START.match(line):
        return None
    match = POST_COMMENT.fullmatch(line.rstrip("\r\n"))
    if not match:
        return {}, False
    try:
        raw = json.loads(match[1], object_pairs_hook=_JsonPairs,
                         parse_constant=_invalid_json_constant)
    except (ValueError, RecursionError):
        return {}, False
    return _record_fields(raw)


def _record_fields(raw) -> tuple[dict, bool]:
    if not isinstance(raw, _JsonPairs):
        return {}, False
    fields, valid = {}, True
    ids, channels = [], []
    for name, value in raw:
        key = _key(name)
        key = COMMENT_ALIASES.get(key, key)
        if key not in POST_KEYS + VERSION_KEYS + ("to",):
            continue
        if key == "author" and value is None:
            value = ""  # 書き手不明は正常。架空の名前は補わない。
        if key == "to" and isinstance(value, list):
            try:
                if not isinstance(value, _JsonPairs) and all(isinstance(v, str) for v in value):
                    value = ", ".join(value)
                else:
                    value = json.dumps(_plain_json(value), ensure_ascii=True)
            except (ValueError, RecursionError):
                valid = False
                continue
        elif key == "id" and type(value) is int:
            value = str(value)
        elif key in ("deleted", "needs_reply") and type(value) is bool:
            value = str(value).lower()
        if not isinstance(value, str) or re.search(r"[\x00\ud800-\udfff]", value):
            valid = False
            if key == "visibility":
                _put(fields, key, "?")
            elif key == "kind":
                _put(fields, key, "?")   # 読めない種類は未知として非共有側へ
            continue
        value = value.strip()
        if key == "id" and value:
            if "\n" in value or "\r" in value:
                valid = False
                continue
            if value not in ids:
                ids.append(value)
        if key == "channel" and value and value not in channels:
            channels.append(value)
        if key == "visibility":
            # share と visibility が重なれば、厳しい宣言を選ぶ。空値は省略ではない。
            value = value or "?"
        if key in ("visibility", "kind"):
            _put(fields, key, value)
        elif key in fields and fields[key] != value:
            valid = False
        else:
            fields[key] = value
    # 競合する識別子・場所を含む不正なコメントも、明示的な非共有宣言を見逃さないように保つ。
    fields["_comment_ids"] = ids
    fields["_comment_channels"] = channels
    return fields, valid


def _comment_starts(body: str):
    """コメントの直前の見出し（空行可）と次のコメントまでの原文。閉じていない JSON はファイルを保留する。"""
    lines = body.split("\n")
    starts, last, heading = [], -1, None
    valid = True
    state = _MarkdownBoundaries()
    for number, line in _outside_fences(lines, state):
        if number != last + 1:
            heading = None
        last = number
        if pair := _comment_fields(line):
            fields, good = pair
            start, title = heading if heading is not None else (number, "")
            starts.append((start, number + 1, title, fields))
            valid = valid and good
            heading = None
        elif match := COMMENT_HEADING.match(line):
            heading = (number, match[1])
        elif line.strip():
            heading = None
    return lines, starts, valid and not state.comment_problem


def _markdown_state(lines):
    state = _MarkdownBoundaries()
    for number, line in enumerate(lines):
        state.outside(number, line)
    return state


def _unclosed_fence(lines):
    """最後まで閉じなかったフェンスの開始位置と記号。補完と読み取りで同じ規則を使う。"""
    return _markdown_state(lines).fence


def _fences_closed(lines):
    return _unclosed_fence(lines) is None


def _comment_sections(body: str) -> tuple[list[tuple[str, dict, str]], bool]:
    lines, starts, valid = _comment_starts(body)
    sections = []
    for index, (_, cursor, title, fields) in enumerate(starts):
        end = starts[index + 1][0] if index + 1 < len(starts) else len(lines)
        sections.append((title, fields, "\n".join(lines[cursor:end]).strip("\n")))
    return sections, valid


# schema_version 1 で読める frontmatter 配列形式。先頭の posts は YAML の flow sequence（JSON 配列）とし、
# 本文は位置ではなく連番付きの明示的な見出しに対応させる。
FRONT_SECTION = re.compile(r"^## \[post:([1-9][0-9]*)\](?: (.*))?$")


def _front_records(meta: dict) -> tuple[list[dict], bool]:
    values = meta.get("posts", [])
    if not isinstance(values, list):
        return [], False
    records, valid = [], len(values) == 1
    for value in values:
        try:
            raw = json.loads(value, object_pairs_hook=_JsonPairs, parse_constant=_invalid_json_constant)
        except (ValueError, RecursionError):
            valid = False
            continue
        if not isinstance(raw, list) or isinstance(raw, _JsonPairs):
            valid = False
            continue
        for row in raw:
            fields, good = _record_fields(row)
            records.append(fields)
            valid = valid and good and bool(fields.get("id"))
    ids = [r.get("id") for r in records]
    return records, valid and len(ids) == len(set(ids))


def _front_sections(meta: dict, body: str):
    records, valid = _front_records(meta)
    lines = body.split("\n")
    state = _MarkdownBoundaries()
    starts = [(n, m) for n, line in _outside_fences(lines, state) if (m := FRONT_SECTION.fullmatch(line))]
    valid = valid and not state.comment_problem and len(starts) == len(records) and all(m[1] == str(i) for i, (_, m) in enumerate(starts, 1))
    # count は配列そのものの件数と区切りの両方で照合。0 件は範囲の存在だけを確認する。
    valid = valid and meta.get("count", str(len(records))) == str(len(records))
    if not valid:
        return [], False
    if not starts and any(line.strip() and not line.startswith("# ") for line in lines):
        return [], False
    sections = []
    for i, ((start, match), fields) in enumerate(zip(starts, records)):
        end = starts[i + 1][0] if i + 1 < len(starts) else len(lines)
        sections.append((match[2] or "", fields, "\n".join(lines[start + 1:end]).strip("\n")))
    return sections, True


def _front_ids(meta: dict):
    records, _ = _front_records(meta)
    for fields in records:
        yield from fields.get("_comment_ids", [])


def _section_ids(stream):
    """誤配置ファイルでは見出し直後の連続した属性だけを調べ、本文や見出しを保存しない。"""
    following = -1
    for number, line in _outside_fences(stream, audit_comments=True):
        if pair := _comment_fields(line):
            fields, _ = pair
            yield from fields.get("_comment_ids", [])
            following = -1
        elif SECTION.match(line):
            following = number + 1
        elif number == following and (pair := _attribute(line)):
            if _key(pair[0]) == "id" and pair[1].strip():
                yield pair[1].strip()
            else:
                following += 1


def _sections(body: str, *, audit_comments=False) -> list[tuple[str, dict, str]]:
    """本文の投稿節（見出し・属性・本文）。

    区切りはコードフェンス（``` や ~~~）の外にある「## 見出し」の直後に投稿の属性行が続く行だけ。フェンスの中の
    見出しや属性は本文に残す。属性行の続かない「## 見出し」、エスケープした「\\## 見出し」も本文。"""
    lines = body.split("\n")
    starts = []
    for number, line in _outside_fences(lines, audit_comments=audit_comments):
        match = SECTION.match(line)
        if match and number + 1 < len(lines) and _attribute(lines[number + 1]):
            starts.append(number)
    posts = []
    for index, start in enumerate(starts):
        end = starts[index + 1] if index + 1 < len(starts) else len(lines)
        heading = SECTION.match(lines[start])[1]
        fields, cursor = {}, start + 1
        while cursor < end and (pair := _attribute(lines[cursor])):
            _put(fields, pair[0], pair[1], first=True)   # visibility・kind は重ねても厳しい方を残す
            cursor += 1
        text = "\n".join(lines[cursor:end])
        posts.append((heading, fields, text.strip("\n")))
    return posts


def _attribute(line: str) -> tuple[str, str] | None:
    if pair := _visibility_pair(line):
        return pair
    match = ATTRIBUTE.match(line)
    if not match:
        return None
    key = _key(match[1])
    if key not in POST_KEYS + VERSION_KEYS:
        return None
    return match[1], _value(match[2])


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def body_hash(body: str) -> str:
    """本文のハッシュ（前後の空白を除く）。印付けの台帳と、計測の重複判定に使う。"""
    return _hash(body.strip())


# 版（content_hash）に含める項目。判定・表示に使う有効な値（見出しやファイルから継いだ題、フォルダから決まる
# channel を含む）。区分は含めない（厳しい方へだけ動き、版の台帳が別に持つ）。式を変えたら HASH_VERSION を上げる。
VERSIONED = ("source", "scope", "external_id", "title", "status", "assignee", "due_at", "needs_reply",
             "reply_declared", "thread_id", "thread_rule", "channel", "author", "posted_at", "url", "deleted")
HASH_VERSION = 2


def scope_key(identity: str) -> str:
    """初回の範囲を取得元とスコープで識別。各要素内のコロンは scoped_key でエスケープ済み。"""
    return _hash(identity[:identity.rindex(":") + 1])


def initial_backlog(item: dict, horizon: float) -> bool:
    """過去分か。取り込みの範囲（horizon）より前の投稿は、いつ・どの範囲に足されても新着として扱わない。

    例外は、いまも生きている期限と、期限の無い本人担当（集約マークダウンに明記されたものだけ。印付けの推測は含めない）。
    過ぎた期限や昔の約束まで出すと、過去の集約を足したときに一覧と AI の枠が埋まる。
    版の日時（observed_at）は見ない。書かれていないとファイルの更新日時になり、集約の書き直しで新着に化ける。"""
    posted = _moment(item.get("posted_at") or item.get("updated_at", ""))
    if not posted or posted.timestamp() >= horizon:
        return False
    try:
        due = dt.date.fromisoformat((item.get("due_at") or "")[:10])
    except ValueError:
        return item.get("assignee") != "self" or "assignee" in item.get("marked_keys", ())
    return due < dt.datetime.fromtimestamp(horizon).date()


def version_hash(post: dict, body: str) -> str:
    """投稿の版。本文と投稿の属性から作る（ファイル全体ではない。1 投稿の編集で他の投稿が更新扱いにならない）。"""
    data = {key: value for key, value in sorted(post.items())}
    data["body"] = body.replace("\r\n", "\n").strip()
    return _hash(json.dumps(data, ensure_ascii=False, sort_keys=True))


# 欄別指紋は競合時にどの欄が違うかを示す観測用。受理の判断には使わない（判断は content_hash だけ）。
# 台帳を膨らませないよう 64 bit に切り詰める。衝突しても相違項目の表示が 1 欄欠けるだけ。
FIELD_HASH_LENGTH = 16


def field_hashes(item: dict) -> dict[str, str]:
    """版に含める欄ごとの指紋（欄の集合と本文の正規化は content_hash と同じ）。

    投稿 ID と欄名も混ぜ、別の欄・別の投稿の同じ値が同じ指紋にならないようにする。"""
    values = {key: item[key] for key in VERSIONED}
    values["body"] = item["body"].replace("\r\n", "\n").strip()
    # 宛先は有無自体を台帳から読めないよう、無い場合も空の指紋を常に入れる。
    values["to"] = item.get("to") or []
    return {key: _hash(json.dumps([item["identity"], key, value], ensure_ascii=False,
                                  sort_keys=True))[:FIELD_HASH_LENGTH]
            for key, value in values.items()}


def _valid_fields(record: dict) -> dict[str, str] | None:
    """台帳の欄別指紋。旧台帳や壊れた値は「指紋なし」（None）とし、読み取りは止めない。"""
    fields = record.get("fields")
    if (isinstance(fields, dict) and fields.keys() == {*VERSIONED, "body", "to"}
            and all(isinstance(value, str) and re.fullmatch(rf"[0-9a-f]{{{FIELD_HASH_LENGTH}}}", value)
                    for value in fields.values())):
        return fields
    return None


def changed_fields(record: dict, item: dict) -> list[str]:
    """受理済みの指紋と違う欄の名前だけを返す。指紋が無ければ空。"""
    accepted = _valid_fields(record)
    if accepted is None:
        return []
    current = field_hashes(item)
    return [key for key in (*VERSIONED, "body", "to") if accepted.get(key) != current.get(key)]


def _matched_record(prior: dict, item: dict) -> dict:
    """受理済みの内容と一致した投稿の記録。指紋はこの内容のものに揃える。

    旧台帳の補完に加え、形式だけ正しい古い指紋（旧版 goalie の再受理や指紋の
    式変更で残ったもの）もここで置き換わる。受理済みハッシュと一致しない
    内容の指紋を基準にすると次の競合で誤った相違項目を出すので、その場合は
    触らない。"""
    record = dict(prior, visibility=item["visibility"])
    if prior.get("hash") in (None, item["content_hash"]):
        record["fields"] = field_hashes(item)
    return record


def scoped_key(source: str, scope: str, ident: str) -> str:
    return _joined_key(_source_name(source), scope, ident)


def _joined_key(*parts: str) -> str:
    return ":".join(part.replace("%", "%25").replace(":", "%3A") for part in parts)


def visibility(*rows: dict) -> str:
    return "private" if any(row.get("visibility") == "private" for row in rows) else "public"


VAULT_KINDS = frozenset({"vault_orphan", "vault_tag_cluster", "stale_linked_note", "repeated_daily_task"})


def allow_private(block: dict) -> bool:
    """非共有の投稿を Copilot に渡すか。未設定は渡さない。明示の true だけ渡す。"""
    return isinstance(block, dict) and block.get("allow_private_copilot") is True


def allowed(hub: Path, *rows: dict) -> bool:
    if any((row.get("kind") in VAULT_KINDS or row.get("collector") == "vault")
           and row.get("visibility") != "public" for row in rows):
        return False
    return visibility(*rows) == "public" or allow_private(read_config(hub))


def model_items(hub: Path) -> list[dict]:
    items = scan(hub)
    if allow_private(read_config(hub)):
        return items
    return [item for item in items if item["visibility"] == "public"]


class _FileReader:
    """1 ファイルの読み取り結果。ほかのファイルを見ずに決まることだけを記録する（そのまま控えに保存できる）。

    ops はファイル内の順序のまま: warn（警告）・scope（取得範囲の存在）・unregistered（未登録の注意）・item（投稿）。"""

    def __init__(self, sources: dict[str, str] | None = None):
        self.sources = sources or {}
        self.ops: list[list] = []
        self.restricted: list[str] = []
        self.partial: list[tuple[str, str]] = []
        self.partial_identity = None
        self.identity = ""
        self.failed = False   # ファイルを開けなかった（内容で決まる結果ではないので控えない）
        self.file_scope: tuple[str, str] | None = None  # 再受理時の保留範囲だけに使う
        self.track_scope = False

    def identify(self, meta: dict, ident: str) -> None:
        self.identity = ""
        self.partial_identity = None
        if ident and ident.casefold().replace(" ", "") not in UNRESOLVED_IDS:
            if meta.get("source") and meta.get("scope"):
                self.identity = scoped_key(meta["source"], meta["scope"], ident)
            else:
                self.partial_identity = (_source_name(meta.get("source", "")), ident)

    def restrict(self) -> None:
        if self.identity:
            self.restricted.append(self.identity)
        elif self.partial_identity:
            self.partial.append(self.partial_identity)

    def warning(self, kind: str, path: Path, reason: str, post: str = "", **flags) -> dict:
        return {"path": str(path), "post": post, "reason": reason, "kind": kind, "identity": self.identity, **flags}

    def warn(self, kind: str, path: Path, reason: str, post: str = "", **flags) -> None:
        if kind == "misplaced":
            self.restrict()
        self.ops.append(["warn", self.warning(kind, path, reason, post, **flags)])

    def ceiling(self, source: str) -> str:
        """ソースの共有の上限。未登録は非共有。"""
        return self.sources.get(_source_name(source), "private")

    def record(self) -> dict:
        return {"ops": self.ops, "restricted": self.restricted, "partial": self.partial}


class _Collector:
    """ファイルごとの結果を、走査の順に重ねる。版・競合・区分はここで毎回、全投稿について決める。"""

    def __init__(self, sources: dict[str, str] | None = None, *, all_private_declared: bool = False):
        # 明示の {}（すべて非共有と記録済み）では、未登録の注意を出さない（本人の意図どおりのため）。
        self.all_private_declared = all_private_declared
        self.sources = sources or {}
        self.items: dict[str, tuple[tuple, dict]] = {}
        self.warnings: list[dict] = []
        self.scopes = {}
        self.conflicts = set()
        self.unregistered = set()
        self.restricted = set()
        self.partial = set()

    def warn(self, kind: str, path: Path, reason: str, post: str = "", *, identity: str = "", **flags) -> None:
        self.warnings.append({"path": str(path), "post": post, "reason": reason, "kind": kind,
                              "identity": identity, **flags})

    def merge(self, path: Path, record: dict) -> None:
        self.restricted.update(record["restricted"])
        self.partial.update(tuple(pair) for pair in record["partial"])
        for op, *values in record["ops"]:
            if op == "warn":
                self.warnings.append(values[0])
            elif op == "scope":
                self.scopes[tuple(values[0])] = None
            elif op == "unregistered":
                key = tuple(values[0])
                if not self.all_private_declared and key not in self.unregistered:
                    self.unregistered.add(key)
                    self.warnings.append(values[1])
            else:
                self._item(path, tuple(values[0]), values[1])

    def _item(self, path: Path, rank: tuple, item: dict) -> None:
        identity = item["identity"]
        known = self.items.get(identity)
        if known:
            if known[1]["visibility"] == "private" or item["visibility"] == "private":
                item["visibility"] = "private"   # 隔離を優先する
            if rank == known[0] and item["content_hash"] != known[1]["content_hash"]:
                self.conflicts.add(identity)
                # 値は出さず、どの属性が違うかだけをローカル診断に使う。
                previous = known[1]
                fields = [key for key in VERSIONED + ("to",) if item.get(key) != previous.get(key)]
                if item["body"].replace("\r\n", "\n").strip() != previous["body"].replace("\r\n", "\n").strip():
                    fields.append("body")
                self.warn("conflict", path, "同じ版の内容が競合しています（今回の集約同士）", identity,
                          identity=identity, sensitive=item["visibility"] == "private",
                          conflict_rank=list(rank), other_path=previous["path"], different_fields=fields)
            if rank <= known[0]:
                if item["visibility"] == "private":
                    known[1]["visibility"] = "private"
                return
        self.conflicts.discard(identity)
        self.items[identity] = (rank, item)


MISROUTED = "共有の置き場に非共有（{}）があります。読みません。集約側の振り分けを直してください"


HEADER_LINES = 256
HEADER_BYTES = 64 * 1024
BAD_TEXT = re.compile(r"[\x00\udc80-\udcff]")


def _hold_private(out: _FileReader, meta: dict, lines) -> None:
    ids = chain([meta["id"]] if "id" in meta else _section_ids(lines), _front_ids(meta))
    for ident in ids:
        if not BAD_TEXT.search(ident):
            out.identify(meta, ident)
            out.restrict()


def _read_file(path: Path, root: Path, place: str, out: _FileReader) -> None:
    out.identity = ""
    try:
        # 改行を統一し、共有区分を確認するまで本文を解析しない。不正な本文でも宣言は有効。
        with path.open(encoding="utf-8-sig", errors="surrogateescape") as stream:
            header = []
            remaining = HEADER_BYTES
            closed = False
            for _ in range(HEADER_LINES):
                line = stream.readline(remaining + 1)
                remaining -= len(line.encode("utf-8", errors="surrogateescape"))
                if not line or remaining < 0:
                    break
                header.append(line)
                if len(header) == 1 and line.strip() != "---":
                    break
                if len(header) > 1 and line.strip() in ("---", "..."):
                    closed = True
                    break
            text = "".join(header)
            if header and header[0].strip() == "---" and not closed:
                # 上限内の完全な行だけで共有上限を判定し、投稿としては受理しない。
                # 投稿節の属性を frontmatter の値として読まないよう、最初の「## 見出し」の手前までで判定する。
                end = next((i for i, line in enumerate(header) if SECTION.match(line)), len(header))
                text = "".join(line for line in header[:end] if not BAD_TEXT.search(line))
                fields, _ = parse_frontmatter(text + "\n---\n", strict_visibility=True)
                meta = _normalize(fields)
                out.identify(meta, meta.get("id", ""))
                if place == "private":
                    _hold_private(out, meta, chain(header, stream))
                else:
                    # frontmatter が不正でも、ID が特定できる非共有の宣言（ファイル・投稿節）は共有側のコピーを止める。
                    rest = (line for line in chain(header[end:], stream) if not BAD_TEXT.search(line))
                    folder = _folder(path, root)
                    if reason := misplaced_reason(meta, folder, out.sources):
                        _warn_misplaced(path, out, meta, rest, reason)
                    elif "id" not in meta:
                        _hold_declared(path, out, meta, folder, rest)
                out.identify(meta, meta.get("id", ""))
                out.warn("frontmatter", path, "上限内に frontmatter の終端がありません")
                return
            if BAD_TEXT.search(text):
                clean = "".join(line for line in header if not BAD_TEXT.search(line))
                fields, _ = parse_frontmatter(clean, strict_visibility=True)
                meta = _normalize(fields)
                if place == "private":
                    _hold_private(out, meta, stream)
                else:
                    rest = (line for line in stream if not BAD_TEXT.search(line))
                    folder = _folder(path, root)
                    out.identify(meta, meta.get("id", ""))
                    if reason := misplaced_reason(meta, folder, out.sources):
                        _warn_misplaced(path, out, meta, rest, reason)
                    elif "id" not in meta:
                        _hold_declared(path, out, meta, folder, rest)
                raise UnicodeError
            _check_text(text)
            raw_meta, _ = parse_frontmatter(text, strict_visibility=True)
            # 範囲が一意に特定できるファイルだけ、別の scope の再受理を妨げない。
            # 重複・欠損・未対応のヘッダは、警告発生時に範囲不明として扱う。
            if out.track_scope:
                meta = _normalize(raw_meta)
                names = [_key(m[1]) for line in header[1:-1] if (m := re.match(r"^([\w-]+)\s*:", line))]
                if (all(names.count(k) == 1 and meta.get(k) for k in FILE_KEYS)
                        and meta["schema_version"] in SCHEMA_VERSIONS):
                    out.file_scope = (_source_name(meta["source"]), meta["scope"])
            _read_posts(path, root, place, out, raw_meta, stream)
    except (OSError, UnicodeError) as exc:
        out.failed = isinstance(exc, OSError)
        out.warn("encoding", path, "読めません（UTF-8 のテキストではない）")


def _check_text(text: str) -> None:
    if BAD_TEXT.search(text):
        raise UnicodeError


def _warn_misplaced(path: Path, out: _FileReader, meta: dict, stream, reason: str) -> None:
    """ファイルごと拒否するときも、識別できる投稿は共有側のコピーを保留する。"""
    found = False
    for ident in _front_ids(meta):
        out.identify(meta, ident)
        out.warn("misplaced", path, reason)
        found = True
    if "id" not in meta:
        for ident in _section_ids(stream):
            out.identify(meta, ident)
            out.warn("misplaced", path, reason)
            found = True
    if not found:
        out.warn("misplaced", path, reason)


def _folder(path: Path, root: Path) -> str:
    """置き場所からのフォルダ（直下は ""）。"""
    try:
        folder = path.parent.relative_to(root).as_posix()
    except ValueError:
        return ""
    return "" if folder == "." else folder


def misplaced_reason(meta: dict, folder: str, sources: dict[str, str]) -> str:
    """共有の置き場で、本文を解析せずにファイルごと拒否する理由（なければ ""）。読み取りと棚卸しが同じ判定を使う。

    判定は frontmatter だけで行う（visibility: private・非共有の取得元/channel/scope/フォルダ・
    種類が非共有か未知・共有の上限が非共有のソース）。"""
    if meta.get("visibility", "").lower() == "private":
        return "共有の置き場に非共有（visibility: private）のファイルがあります。本文は取り込みません"
    if reason := forced_private(meta.get("source", ""), meta.get("channel", ""), meta.get("scope", ""), folder,
                                sources=sources):
        return MISROUTED.format(reason)
    kind = kind_state(meta.get("kind", ""), sources)
    if kind in KIND_REASONS:
        # 種類の明示は取得元の登録・visibility より強く、非共有に狭める方向にだけ効く。
        return MISROUTED.format(KIND_REASONS[kind])
    source = _source_name(meta.get("source", ""))
    if source in sources and sources[source] == "private":
        return MISROUTED.format(f"共有の上限が非共有のソース {meta['source']}")
    return ""


def declared_private(meta: dict, post: dict, folder: str, sources: dict[str, str]) -> str:
    """投稿の宣言（ファイルから継ぐ visibility・kind・非共有の取得元/channel/scope/フォルダ）で非共有と
    決まる理由（なければ ""）。必須欄の検証より先に使い、不完全な投稿でも非共有の宣言を効かせる。
    読み取りと棚卸しが同じ判定を使う。"""
    if strictest(post.get("visibility", ""), meta.get("visibility", "")).lower() == "private":
        return "共有の置き場に非共有（visibility: private）の投稿があります。読みません"
    channel = post.get("channel") or meta.get("channel", "")
    if reason := forced_private(meta.get("source", ""), channel, meta.get("scope", ""), folder, sources=sources):
        return MISROUTED.format(reason)
    # 投稿の種類はファイルの kind を継ぎ、両方あれば厳しい方。共有化には使わない。
    kind = kind_state(merged_kind(post.get("kind", ""), meta.get("kind", "")), sources)
    if kind in KIND_REASONS:
        return MISROUTED.format(KIND_REASONS[kind])
    return ""


def _hold_declared(path: Path, out: _FileReader, meta: dict, folder: str, lines) -> None:
    """共有の置き場でファイルごと保留するとき（frontmatter の不正・count の不一致など）も、投稿節で非共有を
    宣言し ID が確定している投稿は、共有側の既存のコピーと派生物を止める対象にする。ID が確定しなければ何もしない。"""
    text = "\n".join(line.rstrip("\r\n") for line in lines if not BAD_TEXT.search(line))
    comments, _ = _comment_sections(text)
    front, _ = _front_records(meta)
    for heading, fields, _ in _sections(text, audit_comments=True) + comments + [("", record, "") for record in front]:
        post = _normalize(fields)
        reason = declared_private(meta, post, folder, out.sources)
        if not reason:
            # container と channel が競合しても、片方が非共有の場所なら共有版を止める。
            reason = next((r for channel in fields.get("_comment_channels", [])
                           if (r := declared_private(meta, {**post, "channel": channel}, folder, out.sources))), "")
        if not reason:
            continue
        for ident in fields.get("_comment_ids", [post.get("id", "")]):
            out.identify(meta, ident)
            if out.identity or out.partial_identity:
                out.warn("misplaced", path, reason, heading)


def _unambiguous_records(sections):
    """一意の投稿境界を特定できるかだけを検査する。個々の必須値検査は _add に一元化する。"""
    seen = set()
    for _, fields, _ in sections:
        ident = _normalize(fields).get("id", "")
        if not ident or ident in seen or ident.casefold().replace(" ", "") in UNRESOLVED_IDS:
            return False
        seen.add(ident)
    return True


def _read_posts(path: Path, root: Path, place: str, out: _FileReader, raw_meta: dict, stream) -> None:
    if not raw_meta:
        if place == "private":
            _hold_private(out, {}, stream)
        out.warn("frontmatter", path, "frontmatter がありません")
        if place == "public":
            _hold_declared(path, out, {}, _folder(path, root), stream)
        return
    meta = _normalize(raw_meta)
    out.identify(meta, meta.get("id", ""))
    folder = _folder(path, root)
    if place == "public" and (reason := misplaced_reason(meta, folder, out.sources)):
        _warn_misplaced(path, out, meta, stream, reason)
        return
    if "source" in meta:
        meta["source"] = _source_name(meta["source"])

    def reject(kind, reason, lines=stream):
        if place == "private":
            _hold_private(out, meta, lines)
        out.warn(kind, path, reason)
        if place == "public" and ("id" not in meta or "posts" in meta):
            # 1 ファイル 1 投稿の宣言は misplaced_reason で判定済み。複数投稿は投稿節の宣言を見る。
            _hold_declared(path, out, meta, folder, lines)

    missing = [key for key in FILE_KEYS if not meta.get(key)]
    if missing:
        reject("fields", f"{'・'.join(missing)} がありません")
        return
    if meta["schema_version"] not in SCHEMA_VERSIONS:
        reject("schema", f"schema_version {meta['schema_version']} は読めません（{'・'.join(SCHEMA_VERSIONS)} のみ）")
        return
    visibility = meta.get("visibility", "").lower()
    if visibility and visibility not in VISIBILITIES:
        reject("visibility", "visibility は public か private です")
        return
    body = stream.read()
    try:
        _check_text(body)
    except UnicodeError:
        if place == "private":
            _hold_private(out, meta, body.splitlines())
        else:
            _hold_declared(path, out, meta, folder, body.splitlines())
        raise
    # 取得範囲の存在を記録する。取得の稼働監視は集約側が担う。
    out.ops.append(["scope", [str(root), meta["source"], meta["scope"]]])
    base = {"source": meta["source"], "scope": meta["scope"], "thread_id": meta.get("thread_id", ""),
            "channel": meta.get("channel", ""), "folder": folder, "title": meta.get("title", ""),
            "visibility": visibility, "version": meta.get("observed_at") or meta.get("updated_at"),
            "root": str(root), "kind": meta.get("kind", "")}
    count = meta.get("count")
    if "posts" in meta:
        sections, valid = _front_sections(meta, body)
        if not valid or "id" in meta:
            reject("fields", "frontmatter の posts と本文の連番が一致しません。このファイルは保留します", body.splitlines())
            return
        if not _unambiguous_records(sections):
            reject("fields", "frontmatter の posts に未確定または重複した ID があります。このファイルは保留します", body.splitlines())
            return
        for heading, fields, text in sections:
            _add(out, path, place, base, _normalize(fields), text, heading, heading)
        return
    if "id" in meta:   # 1 ファイル 1 投稿
        if count is not None and count != "1":
            reject("count", f"count {count[:20]} が 1 投稿のファイルと合いません。このファイルは保留します")
            return
        post = {key: meta[key] for key in POST_KEYS + VERSION_KEYS if key in meta}
        _add(out, path, place, base, post, body.strip("\n"), meta.get("title") or path.stem, "")
        return
    if any(FRONT_SECTION.fullmatch(line) for _, line in _outside_fences(body.split("\n"))):
        reject("fields", "連番付き投稿見出しに対応する frontmatter の posts がありません", body.splitlines())
        return
    sections = _sections(body)
    comments, valid = _comment_sections(body)
    if not valid or (comments and sections):
        reject("fields", "HTML コメントの境界・post JSON が不正、または属性行形式と混在しています。このファイルは保留します",
               body.splitlines())
        return
    # JSON コメントは投稿境界が明示されるため、外の集約側の count は任意。
    # 指定がある件数は照合し、無いときは境界と ID が一意に特定できることを確認する。
    # 境界が確定したら個々の必須属性だけを _add で検証し、他の正常な投稿は読める。
    if comments:
        sections = comments
        if count is None:
            if not _unambiguous_records(sections):
                reject("fields", "post JSON コメントに未確定または重複した ID があります。このファイルは保留します", body.splitlines())
                return
            if not _fences_closed(body.splitlines()):
                reject("fields", "閉じていないコードフェンスがあります。投稿境界を確定できないため保留します", body.splitlines())
                return
    if sections and count is None and not comments:
        reject("count", "複数投稿のファイルに count（投稿の数）がありません。このファイルは保留します", body.splitlines())
        return
    if sections and count is not None and count != str(len(sections)):
        # 本文の引用（「## 見出し」＋属性行の例など）で区切りがずれた。投稿を作り足したり本文を切ったりしない。
        reject("count", f"count {count[:20]} と投稿の区切り {len(sections)} 件が合いません。このファイルは保留します"
                       "（本文の行頭の「## 」は「\\## 」にエスケープするか、コードフェンスに入れてください）", body.splitlines())
        return
    if not sections:
        if meta.get("count") == "0" and all(not line.strip() or line.startswith("# ") for line in body.splitlines()):
            return
        reject("empty", "投稿がありません（「## 見出し」の直後の属性行、または post JSON コメントを使います）")
        return
    for heading, fields, text in sections:
        _add(out, path, place, base, _normalize(fields), text, heading, heading)


def _add(out: _FileReader, path: Path, place: str, base: dict, post: dict, body: str, fallback_title: str,
         label: str) -> None:
    post = {key: value for key, value in post.items() if key in POST_KEYS + VERSION_KEYS + ("to",)}
    version = next((post[key] for key in VERSION_KEYS if key in post), base["version"])
    for key in VERSION_KEYS:
        post.pop(key, None)
    ident = post.get("id", "")
    out.identify(base, ident)
    where = "" if place == "private" else label or ident

    def invalid(kind, reason):
        if place == "private":
            out.restrict()
        out.warn(kind, path, reason, where, post_issue=True)

    if not ident:
        invalid("id", "投稿の ID がありません（ID 未確定）。goalie は採番しません")
        return
    if ident.casefold().replace(" ", "") in UNRESOLVED_IDS:
        invalid("id", "投稿の ID が未確定です。goalie は採番しません")
        return
    # ID が確定したら、必須欄の検証より先に共有区分を決める。非共有の宣言と不完全なデータが同時に来ても、
    # 共有側の既存のコピーと派生物を止める対象にする（欠落扱いで素通りさせない）。
    if place == "public" and (reason := declared_private(base, post, base["folder"], out.sources)):
        out.warn("misplaced", path, reason, where, post_issue=True)
        return
    # 投稿の宣言はファイルの宣言を緩めない（厳しい方を効かせる）。
    # どちらにも宣言がなければ置き場所を継ぐ。宣言済みの非共有・不正値の検査はそのまま。
    # 共有側でも、取得元の共有上限と過去の非共有台帳はこの後に適用する。
    visibility = (strictest(post.get("visibility", ""), base["visibility"]) or place).lower()
    if visibility not in VISIBILITIES:
        invalid("visibility", "visibility は public か private です")
        return
    deleted_value = post.get("deleted", "false")
    deleted_at = None
    if deleted_value.lower() not in ("true", "false"):
        deleted_at = _moment(deleted_value)
        if deleted_at is None:
            invalid("deleted", "deleted は true/false またはタイムゾーン付きの削除日時です")
            return
        # 書き出し時刻で過去の削除を新しい削除にしない。日時指定は削除の版そのもの。
        version = deleted_value
    deleted = deleted_at is not None or deleted_value.lower() == "true"
    if not deleted and post.get("status", "").lower() == "removed":
        invalid("deleted", "削除には deleted: true または削除日時の明示が必要です")
        return
    post.setdefault("author", "")
    if deleted:
        post.setdefault("posted_at", version or "")
    missing = ["posted_at"] if not post.get("posted_at") else []
    if not deleted and not body.strip():
        missing.append("本文")
    if missing:
        invalid("fields", f"{'・'.join(missing)} がありません")
        return
    moment = _moment(post["posted_at"])
    if moment is None:
        invalid("date", f"日時を読めません（タイムゾーン必須）: {post['posted_at'][:40]}")
        return
    if deleted_at is not None and deleted_at < moment:
        invalid("deleted", "削除日時が投稿日時より前です")
        return
    if deleted:
        body = ""
    channel = post.get("channel") or base["channel"]
    if place == "private":
        visibility = "private"
    elif out.ceiling(base["source"]) == "private":
        visibility = "private"   # 共有の上限が未登録のソースは非共有として読む
        # 注意は取得元ごとに 1 回だけ出す（重ねるときに間引く）。
        out.ops.append(["unregistered", [base["root"], _source_name(base["source"])], out.warning(
            "unregistered", path, f"ソース {base['source'][:40]} は共有の上限が未登録のため、非共有として扱います"
            "（goalie.json の posts.sources で登録できます）", heartbeat_only=True)
            | {"identity": scoped_key(base["source"], "", "")}])
    identity = scoped_key(base["source"], base["scope"], ident)
    observed = _moment(version) if version else moment
    if not observed:
        invalid("date", "版の日時が不正です")
        return
    item = {
        "identity": identity, "source": base["source"], "external_id": ident, "scope": base["scope"],
        "title": post.get("title") or fallback_title or base["title"] or path.stem,
        "status": "removed" if deleted else post.get("status", ""),
        "assignee": post.get("assignee", ""), "due_at": post.get("due_at", ""),
        "observed_at": observed.isoformat(), "updated_at": post["posted_at"], "url": post.get("url", ""),
        "reply_declared": "needs_reply" in post,
        "needs_reply": post.get("needs_reply", "").lower() in TRUE,
        "thread_id": post.get("thread_id") or base["thread_id"], "thread_rule": post.get("thread_rule", ""),
        "channel": channel or base["folder"], "author": post["author"], "posted_at": post["posted_at"],
        "visibility": visibility, "place": place, "deleted": deleted,
        "path": str(path), "body": body.strip("\n"), "body_hash": body_hash(body),
    }
    version_fields = {key: item[key] for key in VERSIONED}
    if post.get("to"):
        # 既存書式のハッシュは変えず、コメント形式で宛先がある場合は版に含める。
        item["to"] = post["to"]
        version_fields["to"] = item["to"]
    item["content_hash"] = version_hash(version_fields, body)
    try:
        stamp = observed.timestamp()
    except (OSError, OverflowError, ValueError):
        invalid("date", "日時が範囲外です")
        return
    out.ops.append(["item", [stamp, deleted], item])


# ---------------------------------------------------------------- 解析結果の控え（変わったファイルだけ読み直す）

CACHE_REREAD = 24 * 3600        # 変化が無くても、この秒数以内に必ず読み直す（更新日時に出ない変更の取りこぼし対策）
CACHE_SETTLE_NS = 3 * 10 ** 9   # 書かれた直後のファイルは控えない（更新日時の刻みより短い間隔の書き直しを見落とさない）
CACHE_KEEP = 30 * 86400         # 使われなくなったハブの控えを消すまでの秒数


def _cache_dir() -> Path:
    """控えの置き場。原文の写しを含むので、ハブ・Vault・同期・バックアップの外（この PC だけの場所）に置く。"""
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / "goalie" / "posts-cache"
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "goalie" / "posts-cache"


def _cache_path(hub: Path) -> Path:
    name = os.path.normcase(str(Path(hub).resolve())).encode("utf-8", "surrogatepass")
    return _cache_dir() / f"{hashlib.sha256(name).hexdigest()[:32]}.db"


def _remove(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def connect_cache(path: Path):
    connection = sqlite3.connect(str(path), timeout=2)
    connection.execute("PRAGMA secure_delete = ON")   # 消えた投稿の本文をファイルの空き領域に残さない
    return connection


def _cache_stamp(sources):
    return _hash(json.dumps([_hash(Path(__file__).read_text(encoding="utf-8")), sorted(sources.items()),
                             sorted(getattr(sources, "kinds", ()))]))


class _Cache:
    """ファイルごとの読み取り結果（_FileReader.record）の控え。

    控えは速くするためだけのもの。壊れている・使用中・書けないときは、控えなしで全件を読む。
    読み取りの規則（この posts.py）か共有の上限が変わったら、全部捨てて読み直す。"""

    def __init__(self, hub: Path, sources: dict[str, str], *, refresh=False):
        self.refresh = refresh
        self.path = _cache_path(hub)
        self.rows: dict[bytes, tuple] = {}
        self.fresh: dict[bytes, tuple] = {}
        self.used: set[bytes] = set()
        self.reset = True
        self.now = time.time()
        self.stamp = _cache_stamp(sources)
        if refresh or not self.path.is_file():
            return
        try:
            connection = connect_cache(self.path)
            try:
                if connection.execute("SELECT stamp FROM meta").fetchone() == (self.stamp,):
                    self.rows = {row[0]: row[1:] for row in connection.execute(
                        "SELECT key, mtime, ctime, size, read_at, data FROM files")}
                    self.reset = False
            finally:
                connection.close()
        except sqlite3.OperationalError:
            pass   # 使用中・読めない。この回は控えなしで読む
        except sqlite3.Error:
            _remove(self.path)

    @staticmethod
    def key(place: str, root: Path, path: Path) -> bytes:
        return os.fsencode(f"{place}\0{root}\0{path}")

    def get(self, key: bytes, stat) -> dict | None:
        self.used.add(key)
        return self.reusable(self.rows.get(key), key, stat, self.now)

    @staticmethod
    def reusable(row, key: bytes, stat, now: float) -> dict | None:
        if row is None or row[:3] != (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size):
            return None
        # 一度に全件の期限が来ないよう、ファイルごとに期限をずらす（半日〜1 日）。
        limit = CACHE_REREAD // 2 + zlib.crc32(key) % (CACHE_REREAD // 2)
        if not 0 <= now - row[3] < limit:
            return None
        try:
            return json.loads(row[4])
        except ValueError:
            return None

    def put(self, key: bytes, path: Path, stat, record: dict) -> None:
        """読む前の stat と読んだ後の stat が同じで、書かれてから間があるファイルだけを控える。"""
        try:
            after = os.stat(path)
        except OSError:
            return
        if ((after.st_mtime_ns, after.st_size) != (stat.st_mtime_ns, stat.st_size)
                or time.time_ns() - stat.st_mtime_ns < CACHE_SETTLE_NS):
            return
        data = json.dumps(record, ensure_ascii=False).encode("utf-8", "surrogatepass")
        self.fresh[key] = (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, self.now, data)

    def save(self) -> None:
        gone = [(key,) for key in self.rows.keys() - self.used]
        if not self.fresh and not gone and (not self.reset or not self.path.is_file()):
            return
        try:
            if not self.path.is_file():
                self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                if not self.refresh:
                    self._sweep()
                os.close(os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600))
            connection = connect_cache(self.path)
            try:
                with connection:
                    connection.execute("CREATE TABLE IF NOT EXISTS meta (stamp TEXT)")
                    connection.execute("CREATE TABLE IF NOT EXISTS files (key BLOB PRIMARY KEY, mtime INTEGER,"
                                       " ctime INTEGER, size INTEGER, read_at REAL, data BLOB)")
                    if self.refresh or connection.execute("SELECT stamp FROM meta").fetchone() != (self.stamp,):
                        connection.execute("DELETE FROM files")
                        connection.execute("DELETE FROM meta")
                        connection.execute("INSERT INTO meta VALUES (?)", (self.stamp,))
                    connection.executemany("DELETE FROM files WHERE key = ?", gone)
                    connection.executemany("INSERT OR REPLACE INTO files VALUES (?, ?, ?, ?, ?, ?)",
                                           [(key, *row) for key, row in self.fresh.items()])
            finally:
                connection.close()
        except (OSError, sqlite3.Error) as error:
            if self.refresh:
                raise  # 明示的な再作成では失敗を伝え、既存の控えを消さない。
            if isinstance(error, sqlite3.Error) and not isinstance(error, sqlite3.OperationalError):
                _remove(self.path)

    def _sweep(self) -> None:
        for old in self.path.parent.glob("*.db"):
            try:
                if self.now - old.stat().st_mtime > CACHE_KEEP:
                    old.unlink()
            except OSError:
                pass


def read_places(places: dict[str, list[Path]] | None, *, seen_scopes=None, held=None,
                sources: dict[str, str] | None = None,
                all_private_declared: bool = False, cache: _Cache | None = None,
                file_scopes: dict | None = None, compare_record=None) -> tuple[list[dict], list[dict]]:
    """置き場所の集約マークダウンを読み、(項目, 警告) を返す。印は重ねない。

    held には保留した投稿の同一性ごとに共有上限と、判明した場合は版の順位を入れる。
    sources はソースごとの共有の上限（read_sources）。
    all_private_declared は明示の {}（すべて非共有と記録済み）で、未登録の注意だけを抑える。
    cache があれば、変わっていないファイルは開かずに前回の読み取り結果を使う。
    file_scopes は再受理の直接走査で警告の影響範囲を決めるためにだけ使う。
    compare_record は doctor の直接走査で、重ねる前の各ファイルを読み取り専用の控えと照合する。"""
    out = _Collector(sources, all_private_declared=all_private_declared)
    for place in PLACES:
        for root in (places or {}).get(place, []):
            root = Path(root)
            if root.is_symlink() or not root.is_dir():
                out.warn("root", root, "置き場所のフォルダがありません、またはリンクです")
                continue
            found = False
            errors = []
            for path, stat in _entries(root, onerror=errors.append):
                found = True
                key = cache.key(place, root, path) if cache else b""
                record = cache.get(key, stat) if cache else None
                if file_scopes is not None:   # 確認付き再受理ではキャッシュを使わない
                    record = None
                if record is None:
                    reader = _FileReader(out.sources)
                    reader.track_scope = file_scopes is not None
                    _read_file(path, root, place, reader)
                    record = reader.record()
                    if file_scopes is not None:
                        prior_scope = file_scopes.get(str(path), reader.file_scope)
                        file_scopes[str(path)] = reader.file_scope if prior_scope == reader.file_scope else None
                    if compare_record is not None and not reader.failed:
                        compare_record(_Cache.key(place, root, path), stat, record)
                    if cache and not reader.failed:
                        cache.put(key, path, stat, record)   # 重ねると中身が変わるので、その前に控える
                out.merge(path, record)
            if errors:
                out.warn("root", root, "置き場所のフォルダを走査できません")
            elif not found:
                out.warn("inactive", root, "集約Markdownがありません（ファイルなし）")
        # 誤配置と読めない非共有投稿に関わる共有コピーだけを各置き場の走査後に保留する。
        if out.restricted or out.partial:
            for key, (_, item) in out.items.items():
                ident = item["external_id"]
                if (item["source"], ident) in out.partial or ("", ident) in out.partial:
                    out.restricted.add(key)
            for key in out.restricted:
                if key in out.items and out.items[key][1]["place"] == "private":
                    continue
                out.items.pop(key, None)
                out.conflicts.discard(key)
                if held is not None:
                    held[key] = {"visibility": "private"}
    if seen_scopes is not None:
        for root, source, scope in out.scopes:
            seen_scopes[_joined_key(root, source, scope)] = [root, source, scope]
    if held is not None:
        for key in out.conflicts:
            rank, item = out.items[key]
            held[key] = {"rank": [rank[0], rank[1]], "visibility": item["visibility"]}
    # 走査の途中で見つかった古い版同士の競合を、さらに新しい有効な版で上書き
    # できた場合は現在の競合ではない。走査順に依存して警告を残さない。
    warnings = []
    for warning in out.warnings:
        if warning["kind"] == "conflict":
            key = warning["identity"]
            if key not in out.conflicts or warning["conflict_rank"] != list(out.items[key][0]):
                continue
            warning["sensitive"] |= out.items[key][1]["visibility"] == "private"
        warnings.append(warning)
    return [out.items[key][1] for key in sorted(out.items.keys() - out.conflicts)], warnings


def load_marks(hub: Path) -> dict:
    """移動中も見落とさないよう旧台帳から読み、同一投稿の共有制限を引き継ぐ。"""
    merged = {}
    for ledger in (OLD_MARKS_LEDGER, MARKS_LEDGER):
        path = Path(hub) / ledger
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            continue
        if (not isinstance(data, dict) or data.get("version") != MARKS_VERSION
                or not isinstance(data.get("marks", {}), dict)):
            raise ValueError(f"{path} の印台帳が不正です")
        for identity, mark in data.get("marks", {}).items():
            if not isinstance(mark, dict) or not isinstance(mark.get("body_hash"), str):
                raise ValueError(f"{path} の印が不正です")
            previous = merged.get(identity)
            if previous and visibility(previous, mark) == "private":
                mark["visibility"] = "private"
                if previous["body_hash"] != mark["body_hash"]:
                    mark["_private_hashes"] = (previous["body_hash"], mark["body_hash"])
            merged[identity] = mark
    return merged


def mark_context(item, names):
    """同じ本文でも、発言者・投稿日時・本人の名前が変わると判定し直す。"""
    me = sorted({n.strip().casefold() for n in names if isinstance(n, str) and n.strip()})
    return _hash(json.dumps([item.get("author"), item.get("posted_at"), me]))


def overlay_marks(items: list[dict], marks: dict, me=()) -> list[dict]:
    """台帳の印を、本文が同じ投稿にだけ重ねる。集約マークダウンに値があればそちらを優先する。"""
    for item in items:
        mark = marks.get(item["identity"])
        if isinstance(mark, dict) and item["body_hash"] in mark.get("_private_hashes", ()):
            item["visibility"] = "private"
        if not isinstance(mark, dict) or mark.get("body_hash") != item["body_hash"]:
            continue
        item["visibility"] = visibility(item, mark)
        if mark.get("context") and mark["context"] != mark_context(item, me):
            continue
        if mark.get("follow_up") in ("promised", "waiting", "owed"):
            item["follow_up"] = mark["follow_up"]
        marked = []
        for key in MARKS:
            value = mark.get(key)
            if key == "needs_reply":
                if value is True and not item["needs_reply"] and not item.get("reply_declared"):
                    item["needs_reply"] = True
                    marked.append(key)
            elif isinstance(value, str) and value and not item[key]:
                item[key] = value
                marked.append(key)
        if marked:
            item["marked_keys"] = marked
    return items


WARNING_LABELS = {
    "encoding": "文字コード不正", "frontmatter": "frontmatter 欠落", "fields": "必須項目不足",
    "schema": "未対応の形式", "visibility": "共有区分不正", "misplaced": "非共有の誤配置",
    "count": "投稿数不正", "empty": "投稿なし", "id": "ID 未確定", "deleted": "削除指定不正",
    "date": "日時不正", "unregistered": "共有上限未登録", "conflict": "同一版の競合",
    "root": "置き場所不正", "inactive": "集約ファイルなし",
    "missing": "集約欠落", "stale": "古い版", "sources_unset": "共有する取得元が未登録",
}


def _warning_id(kind, target):
    return "iw-" + _hash(kind + "\0" + target)[:20]


def _record_warnings(records: dict, warnings: list[dict], places: dict) -> bool:
    """同一走査内の件数をまとめる。検出時刻・ファイルの版は再警告の条件にしない。"""
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    current = {}
    unavailable = set()
    file_versions = {}
    for warning in warnings:
        path = Path(warning["path"])
        place, root = next(((place, root) for place in PLACES for root in places.get(place, ())
                            if path.is_relative_to(root)), ("private", path.parent))
        kind = warning["kind"]
        target = warning["identity"]
        if not target:
            relative = os.path.normcase(os.path.normpath(path.relative_to(root)))
            target = json.dumps([os.path.normcase(os.path.normpath(root)), relative])
        key = _warning_id(kind, target)
        warning["warning_id"] = key
        # 同じ集約ファイルから何万件も警告が出ても、ファイルの状態は走査内で一度だけ確認する。
        if path not in file_versions:
            try:
                file_versions[path] = path.stat().st_mtime_ns if path != root else 0
            except OSError:
                file_versions[path] = 0
        version = file_versions[path]
        row = current.setdefault(key, dict(kind=kind, count=0, public=False, severity=0,
                                           version=0, last_seen=now))
        root_id = _hash(os.path.normcase(os.path.normpath(root)))
        row.setdefault("root_ids", set()).add(root_id)
        if kind == "root":
            unavailable.add(root_id)
        row["count"] += 1
        row["public"] |= place == "public"
        row["version"] = max(row["version"], version)
        row["severity"] = max(row["severity"], 2 if kind == "misplaced" or warning.get("sensitive")
                              else 0 if warning.get("heartbeat_only") else 1)

    changed = False
    for key, prior in records.items():
        if key not in current and not prior.get("resolved_at"):
            # 取得不能と解消を区別する。置き場所が分からない旧記録は全て読めるまで待つ。
            # 廃止した稼働時刻の警告（heartbeat）は取得不能でも解消する。
            if unavailable and prior["kind"] not in ("root", "missing", "heartbeat") and (
                    not prior.get("root_ids") or unavailable.intersection(prior["root_ids"])):
                continue
            prior["resolved_at"] = now
            changed = True
    for key, row in current.items():
        prior = records.get(key, {})
        # 同じ警告が別の置き場所にも残っているとき、未確認の分を忘れない。
        row["root_ids"] = sorted(row["root_ids"] | unavailable.intersection(prior.get("root_ids", ())))
        alert = (not prior or prior.get("resolved_at") or row["public"] > prior["public"]
                 or row["severity"] > prior["severity"])
        row["alerts"] = prior.get("alerts", 0) + int(bool(alert))
        row["alerted_at"] = now if alert else prior["alerted_at"]
        row["last_resolution"] = prior.get("resolved_at") or prior.get("last_resolution", "")
        row["resolved_at"] = ""
        if prior and all(prior.get(k) == v for k, v in row.items() if k != "last_seen"):
            continue
        records[key] = row
        changed = True
    return changed


# 「今日」から集約を再走査せず、警告の種類ごとに最初に確認することだけを添える。
WARNING_ADVICE = {
    "conflict": "元の投稿と版日時を照合し、集約同士の重複か台帳との差かを診断してください。",
    "stale": "集約が過去の状態に戻っていないか確認してください。",
    "fields": "投稿の本文・日時の欠落と投稿境界の不備を診断で切り分けてください。",
    "misplaced": "非共有の投稿を共有先から外し、集約先を確認してください。",
    "missing": "集約の同期と取得範囲を確認してください。",
    "root": "集約の置き場所と読み取り権限を確認してください。",
    "sources_unset": "初期設定で共有する取得元を確認してください。",
}


def warning_lines(hub: Path) -> list[str]:
    """Today には固定の分類と提案、警告 ID、件数だけを表示する。"""
    import runner
    unavailable = ["- 投稿の警告記録を読み取れません。版台帳の状態を確認してください。"]
    try:
        ledger = runner.read_export_json(_scope_ledger_path(hub))
    except FileNotFoundError:
        return []
    except (OSError, ValueError, RecursionError):
        return unavailable
    records = ledger.get("warnings", {})
    if not isinstance(records, dict):
        return unavailable
    groups = {}
    for key, row in sorted(records.items()):
        if not isinstance(row, dict) or not isinstance(row.get("kind"), str):
            return unavailable
        if row.get("resolved_at") or not re.fullmatch(r"iw-[0-9a-f]{20}", key):
            continue
        kind = row["kind"]
        count = row.get("count")
        if kind in WARNING_LABELS and type(count) is int and count > 0:
            groups.setdefault(kind, []).append((key, count))
    lines = []
    for kind, rows in groups.items():
        label = WARNING_LABELS[kind]
        first = len(lines)
        summarized = len(rows) > 10
        if summarized:
            lines.append(f"- {label}（{sum(count for _, count in rows)} 件、代表 3 件を表示）")
            rows = rows[:3]
        for key, count in rows:
            lines.append(f"- {'代表: ' if summarized else ''}`{key}` {label}（{count} 件）")
        if kind in WARNING_ADVICE:
            lines[first] += " " + WARNING_ADVICE[kind]
    return lines


def load(hub: Path) -> tuple[list[dict], list[dict]]:
    """ハブの置き場所から (項目, 警告) を返す。印付けの台帳の印を重ねる。置き場所が無ければ ([], [])。

    同じ投稿の区分は、両方の置き場所と過去に確認した版のうち最も厳しいものになる（出来事一覧もまとめもこれを正本にする）。"""
    items, warnings, _ = load_with_private_ids(hub)
    return items, warnings


def _valid_rank(rank) -> bool:
    return (isinstance(rank, list) and len(rank) == 2 and type(rank[0]) in (float, int)
            and (type(rank[0]) is int or math.isfinite(rank[0])) and type(rank[1]) is bool)


def _valid_reaccepted_rank(record) -> bool:
    if "reaccepted_rank" not in record:
        return "reaccepted_deletion" not in record
    rank, high = record["reaccepted_rank"], record.get("rank")
    if not (_valid_rank(rank) and _valid_rank(high) and rank < high
            and isinstance(record.get("hash"), str) and bool(re.fullmatch(r"[0-9a-f]{64}", record["hash"]))):
        return False
    # 通常の再受理は削除状態を維持する。異なる場合は人が明示した例外の印が必須。
    return (record.get("reaccepted_deletion") is True if rank[1] != high[1]
            else "reaccepted_deletion" not in record)


def _accepted_rank(record):
    return record.get("reaccepted_rank", record.get("rank"))


def load_with_private_ids(hub: Path) -> tuple[list[dict], list[dict], set[str]]:
    """項目・警告に加え、この回の版台帳で非共有と確かめた投稿 ID を返す。誤配置で取り込めなかった投稿も含む。"""
    places = read_roots(hub)
    if places is None:
        _remove(_cache_path(hub))   # 使うのをやめたら、原文の写しも残さない
        return [], [], set()
    seen_scopes, held = {}, {}
    block = read_config(hub)
    sources = read_sources(block)
    cache = _Cache(hub, sources)
    items, warnings = read_places(places, seen_scopes=seen_scopes, held=held, sources=sources,
                                  all_private_declared=sources_state(block) == "empty", cache=cache)
    cache.save()
    if sources_state(block) == "unset":
        # heartbeat_only は「走査自体は完了した」印（未登録の注意と同じ）。events の complete_scan を壊さず、
        # 台帳の alerts が解消→再発の世代管理になる。置き場所が無い回は台帳を更新しない（既存の警告と同じ）。
        warnings.append({
            "path": str(Path(hub).resolve() / CONFIG), "post": "", "kind": "sources_unset",
            "identity": "posts.sources", "heartbeat_only": True,
            "reason": "共有する取得元が未登録のため、すべて非共有として扱います。"
                      "共有したい取得元は goalie system setup の「Teams・メールの読み込み」で登録してください",
        })
    # 本文は複製せず、過去に確認した版より古い投稿を欠落と同様に扱う。
    import runner
    path = Path(hub) / ".goalie/discovery/intake-versions.json"
    accepted = []
    with runner.result_export_lock(path.with_suffix(".lock"), blocking=True):
        try:
            ledger = runner.read_export_json(path)
        except FileNotFoundError:
            ledger = {"versions": {}, "sources": {}}
        if not isinstance(ledger, dict) or not all(isinstance(ledger.get(k), dict) for k in ("sources", "versions")):
            raise ValueError(f"{path} の版管理台帳が不正です")
        versions = ledger["versions"]
        # 厳格化（共有→非共有）・削除・版違いの検知に使う、この回の更新前の区分・版・削除。
        before = {key: (record.get("visibility"), record.get("hash"),
                        _accepted_rank(record)[1] if _valid_rank(_accepted_rank(record)) else False)
                  for key, record in versions.items() if isinstance(record, dict)}
        roots = {str(root) for root in all_roots(places)}
        for key, parts in ledger["sources"].items():
            if not isinstance(parts, list) or len(parts) != 3 or not all(isinstance(s, str) for s in parts):
                raise ValueError(f"{path} の取得元が不正です")
            root, source, scope = parts
            if root in roots and key not in seen_scopes:
                warnings.append(dict(path=root, post="", kind="missing", identity=scoped_key(source, scope, ""),
                                     reason=f"{source} / {scope} の集約が見つかりません"))
                seen_scopes[key] = [root, source, scope]
        changed = ledger["sources"] != seen_scopes
        ledger["sources"] = seen_scopes
        if ledger.get("hash_version") != HASH_VERSION:
            # 版の式が変わった。古い式のハッシュと比べると全投稿が「同じ版の競合」になるので、版の日時と区分だけ残す。
            for record in versions.values():
                if isinstance(record, dict):
                    record.pop("fields", None)   # 古い式の指紋と比べると、違わない欄まで相違項目に出る
                if isinstance(record, dict) and "reaccepted_rank" not in record:
                    record.pop("hash", None)
                # ハッシュに固定した古い版の例外は旧ハッシュのまま保持する。
                # 式が変われば再確認を求め、高い旧版を勝手に復活させない。
            ledger["hash_version"] = HASH_VERSION
            changed = True
        for key, conflict in held.items():
            # 同じ版の競合は保留しても、関わった版のうち最も厳しい区分を残す（片方が欠けても緩い方へ戻さない）。
            prior = versions.get(key, {})
            prior = prior if isinstance(prior, dict) else {}
            record = dict(prior, visibility=visibility(prior, conflict))
            if "rank" in conflict:
                record.setdefault("rank", conflict["rank"])
            if prior != record:
                versions[key] = record
                changed = True
        for item in items:
            key = item["identity"]
            prior = versions.get(key, {})
            if key in versions and prior != {"visibility": "private"}:
                old = prior.get("rank") if isinstance(prior, dict) else None
                if (not _valid_rank(old) or prior.get("visibility") not in VISIBILITIES
                        or not _valid_reaccepted_rank(prior)):
                    raise ValueError(f"{path} の版情報が不正です")
            rank = [_moment(item["observed_at"]).timestamp(), item["deleted"]]
            item["visibility"] = visibility(prior, item)
            current = _accepted_rank(prior)
            if rank == current and prior.get("hash", item["content_hash"]) != item["content_hash"]:
                warning = dict(path=item["path"], post=key, kind="conflict", identity=key,
                               sensitive=item["visibility"] == "private",
                               reason="同じ版の内容が競合しています（前回受理した版台帳との比較）")
                if fields := changed_fields(prior, item):
                    warning["different_fields"] = fields
                warnings.append(warning)
                # 基準は受理済みの版のまま。保留した内容の指紋で上書きしない（古い版も同じ）。
                record = dict(prior, visibility=item["visibility"])
            elif rank == current and "reaccepted_rank" in prior:
                # 再生成後に人が明示的に確認した版だけを読む。到達済みの最高版は下げない。
                accepted.append(item)
                record = _matched_record(prior, item)
            elif (rank <= prior.get("rank", []) and item["deleted"] == prior["rank"][1]
                  and prior.get("hash") == item["content_hash"] and "reaccepted_deletion" not in prior):
                # 古い日時でも、削除状態・本文・有効属性が受理済みの版と完全一致するなら変更ではない。
                # 最高到達版と共有上限はそのまま。削除状態を変えた特例は固定版だけ受理する。
                accepted.append(item)
                record = _matched_record(prior, item)
            elif rank < prior.get("rank", []) or (rank == prior.get("rank") and current != rank):
                warnings.append(dict(path=item["path"], post=key, kind="stale", identity=key, reason="古い版を無視しました"))
                record = dict(prior, visibility=item["visibility"])
            else:
                accepted.append(item)
                record = dict(rank=rank, visibility=item["visibility"], hash=item["content_hash"],
                              fields=field_hashes(item))
            if prior != record:
                versions[key] = record
                changed = True
        private_ids = {key for key, record in versions.items()
                       if isinstance(record, dict) and record.get("visibility") == "private"}
        restricted = {key for key in private_ids if before.get(key, (None,))[0] == "public"}
        for item in accepted:   # 削除・版違いも、未送信の派生物を止める対象（直前照合の stale と同じ）
            prior = before.get(item["identity"])
            if prior and prior[0] == "public" and (
                    (item["deleted"] and not prior[2]) or (prior[1] and prior[1] != item["content_hash"])):
                restricted.add(item["identity"])
        if restricted:
            # 受け口への保存 → 版の確定 → 逆引き、の順。保存に失敗したら版の台帳を進めずに止める
            # （台帳だけ進むと次回は厳格化の差分が出ず、派生物が残る）。
            import derivatives
            derivatives.record_restricted(hub, restricted)
        if _record_warnings(ledger.setdefault("warnings", {}), warnings, places) or changed:
            _atomic_write(path, json.dumps(ledger, ensure_ascii=False).encode())
    rows = overlay_marks(accepted, load_marks(hub), block.get("me") or [])
    if restricted:
        _restricted(hub, restricted, rows, warnings, private_ids)
    return rows, warnings, private_ids


def _scope_ledger_path(hub: Path) -> Path:
    return Path(hub) / ".goalie/discovery/intake-versions.json"


def _check_scope_path(path: Path) -> None:
    # ウィザードでの台帳操作はリンクや Windows の再解析ポイントを通らない。
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            break
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("取得範囲の点検先にリンクがあります。変更しません")


def _scope_candidates(hub: Path, ledger: dict) -> tuple[dict, set]:
    places = read_roots(hub)
    if not places:
        return {}, set()
    if (not all(isinstance(ledger.get(name), dict) for name in ("sources", "versions"))
            or not isinstance(ledger.get("warnings", {}), dict)):
        raise ValueError("取得範囲の台帳が不正です")
    if not ledger["sources"]:
        return {}, set()
    roots = all_roots(places)
    root_names = {str(root) for root in roots}
    for root in roots:
        _check_scope_path(root)
    block = read_config(hub)
    seen, file_scopes = {}, {}
    _, warnings = read_places(places, seen_scopes=seen, sources=read_sources(block),
                              all_private_declared=sources_state(block) == "empty", file_scopes=file_scopes)
    # 本文の不備や非共有の誤配置で読めなくても、ヘッダで範囲が分かるファイルは存在とみなす。
    # 範囲不明のファイル・列挙できないフォルダがあるルートは欠落と断定しない。
    blocked_roots = set()
    present = set(seen)
    for file, pair in file_scopes.items():
        for root in roots:
            if Path(file).is_relative_to(root):
                if pair is None:
                    blocked_roots.add(str(root))
                else:
                    present.add(_joined_key(str(root), *pair))
    for warning in warnings:
        if warning["kind"] in ("root", "encoding"):
            blocked_roots.update(str(root) for root in roots if Path(warning["path"]).is_relative_to(root))
    candidates = {}
    active_missing = set()
    for key, parts in ledger["sources"].items():
        if (not isinstance(parts, list) or len(parts) != 3 or not all(isinstance(p, str) for p in parts)
                or key != _joined_key(*parts)):
            raise ValueError("取得範囲の台帳が不正です")
        root, _, _ = parts
        if root not in root_names or key in seen:
            continue
        active_missing.add(key)
        if key not in present and root not in blocked_roots:
            candidates[key] = parts
    return candidates, active_missing


def missing_scope_candidates(hub: Path) -> dict:
    """現在の設定範囲で欠落を確認できた監視登録だけ提示。原文・台帳・キャッシュは更新しない。"""
    import runner
    path = _scope_ledger_path(hub)
    _check_scope_path(path)
    try:
        ledger = runner.read_export_json(path)
    except FileNotFoundError:
        return {}
    return _scope_candidates(hub, ledger)[0]


def retire_missing_scopes(hub: Path, selected: dict) -> int:
    """人が選んだ監視登録だけ解除。選択後の再走査で変わっていれば何も変更しない。"""
    import runner
    if not selected:
        return 0
    path = _scope_ledger_path(hub)
    lock = path.with_suffix(".lock")
    _check_scope_path(path)
    _check_scope_path(lock)
    with runner.result_export_lock(lock):
        _check_scope_path(path)
        ledger = runner.read_export_json(path)
        candidates, active_missing = _scope_candidates(hub, ledger)
        if any(candidates.get(key) != parts for key, parts in selected.items()):
            raise ValueError("監視解除の候補が変わりました。goalie system setup で確認し直してください")
        for key in selected:
            ledger["sources"].pop(key)
        # 同じ source/scope の別ルートに欠落が残る場合は、その警告を消さない。
        remaining = {scoped_key(*ledger["sources"][key][1:], "") for key in active_missing - selected.keys()}
        records = ledger.get("warnings", {})
        for _, source, scope in selected.values():
            identity = scoped_key(source, scope, "")
            if identity not in remaining:
                key = "iw-" + _hash("missing\0" + identity)[:20]
                warning = records.get(key)
                if isinstance(warning, dict) and warning.get("kind") == "missing" and not warning.get("resolved_at"):
                    warning["resolved_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
        _atomic_write(path, json.dumps(ledger, ensure_ascii=False).encode())
        return len(selected)


def _reconcile_blockers(source, scope, ledger, seen_scopes, held, warnings, file_scopes):
    """同じ取得元・範囲、または同じ投稿に影響する保留だけを残す。
    取得元が確定できない読み取り異常は安全のため全体を止める。
    """
    def target_scope(pair):
        return pair[0] == source and (scope is None or pair[1] == scope)

    prefix = _joined_key(source, scope, "") if scope is not None else _joined_key(source, "")
    def target_id(identity):
        return isinstance(identity, str) and identity.startswith(prefix)

    block_ids = {key for key in held if target_id(key)}
    block_scopes = set()
    unknown = False
    problems = []
    for w in warnings:
        if w.get("heartbeat_only"):
            continue
        kind = w["kind"]
        if kind == "inactive":
            # 空のフォルダは未取得の scope を下の台帳との比較で検出する。
            continue
        if kind == "conflict" and w.get("identity"):
            if target_id(w["identity"]):
                block_ids.add(w["identity"])
                problems.append(w)
            continue
        pair = file_scopes.get(w["path"])
        if pair is None:
            unknown = True
            problems.append(w)
        elif target_scope(pair):
            if w.get("post_issue") and target_id(w.get("identity")):
                block_ids.add(w["identity"])
            else:
                block_scopes.add(pair)
            problems.append(w)
    for key, parts in ledger["sources"].items():
        if not isinstance(parts, list) or len(parts) != 3 or not all(isinstance(v, str) for v in parts):
            raise ValueError("版台帳の取得元が不正です")
        root, found_source, found_scope = parts
        pair = (_source_name(found_source), found_scope)
        if target_scope(pair) and key not in seen_scopes:
            block_scopes.add(pair)
            problems.append({"kind": "missing", "path": root,
                             "reason": "対象の取得範囲の集約が見つかりません"})
    return block_ids, block_scopes, unknown, problems


# 既存の読み取りキャッシュでも集計できるよう、警告文を固定の表示名に引く。
# --summary に任意の文字列（投稿内容・ID・パス等）は転記しない。
_FIELD_REASONS = {
    f"{'・'.join(keys)} がありません": f"{'・'.join(keys)} 不足"
    for group in (FILE_KEYS, ("posted_at", "本文"))
    for size in range(1, len(group) + 1) for keys in combinations(group, size)
}
_FIELD_REASONS.update({
    "frontmatter の posts と本文の連番が一致しません": "posts と本文の連番不一致",
    "frontmatter の posts に未確定または重複した ID があります": "posts の ID 未確定・重複",
    "連番付き投稿見出しに対応する frontmatter の posts がありません": "連番付き見出しの posts 不足",
    "HTML コメントの境界・post JSON が不正、または属性行形式と混在しています": "コメント境界・JSON 不正または形式混在",
    "post JSON コメントに未確定または重複した ID があります": "post JSON の ID 未確定・重複",
    "閉じていないコードフェンスがあります": "コードフェンス未閉鎖",
})


def _field_breakdown(warnings):
    counts = Counter(_FIELD_REASONS.get(w.get("reason", "").partition("。")[0], "その他")
                     for w in warnings if w["kind"] == "fields")
    return " / ".join(f"{name}: {count} 件" for name, count in counts.most_common())


def _print_reconcile_problems(problems, block_ids, block_scopes, unknown):
    """台帳競合で埋めず、現在の集約の保留理由と代表パスだけを表示する。"""
    counts = Counter(w["kind"] for w in problems)
    print(f"集約側の保留: {len(problems)} 件 / 保留投稿: {len(block_ids)} 件 / 保留範囲: {len(block_scopes)} 件")
    for kind, count in sorted(counts.items()):
        print(f"  {WARNING_LABELS.get(kind, kind)}: {count} 件")
        if kind == "fields":
            print(f"    内訳: {_field_breakdown(problems)}")
        shown = set()
        for warning in problems:
            if warning["kind"] != kind or warning["path"] in shown:
                continue
            shown.add(warning["path"])
            # 元本文・見出し・投稿IDは出さず、端末で確認する場所と原因だけを出す。
            reason = "".join(ch if not unicodedata.category(ch).startswith("C") else " "
                             for ch in warning["reason"])[:180]
            print(f"    {warning['path']}: {reason}")
            if warning.get("other_path"):
                fields = ", ".join(warning.get("different_fields", ())) or "版のハッシュ"
                print(f"      比較先: {warning['other_path']} / 相違項目: {fields}")
            if len(shown) >= 3:
                break
    if unknown:
        print("取得範囲を特定できない読み取り異常があります。このファイルを直してから再実行してください。")


def reconcile_versions(hub: Path, source: str, scope: str | None = None, confirm: str | None = None,
                       *, include_older: bool = False, include_deletion: bool = False) -> int:
    """外で再生成した集約を人が正本と確認した場合だけ、受理ハッシュを更新する。
    include_older は現在の古い版も候補にするが、到達済みの最高版を下げない。
    include_deletion は削除状態の変更を人が明示確認する例外操作。
    通常の読み取りは引き続き競合を保留する。確認番号は対象と旧・新の版に固定する。
    """
    import runner
    import derivatives
    hub = Path(hub)
    source = _source_name(source)
    if not source:
        raise ValueError("再受理する source を指定してください")
    if include_deletion and not include_older:
        raise ValueError("--reconcile-deletion は --reconcile-older と一緒に指定してください")
    path = hub / ".goalie/discovery/intake-versions.json"
    with runner.result_export_lock(path.with_suffix(".lock"), blocking=True):
        ledger = runner.read_export_json(path)
        if (not isinstance(ledger, dict) or ledger.get("hash_version") != HASH_VERSION
                or not all(isinstance(ledger.get(k), dict) for k in ("sources", "versions"))):
            raise ValueError("現行の版台帳を確認できません。通常の posts check を先に実行してください")
        places = read_roots(hub)
        if places is None:
            raise ValueError("集約の置き場所が未設定です")
        settings = _read_settings(hub)
        block = read_config(hub)
        if "intake" in settings or block.keys() - CONFIG_KEYS:
            raise ValueError("旧設定または未知の posts 設定があります。先に通常の posts check で確認してください")
        seen_scopes, held, file_scopes = {}, {}, {}
        # キャッシュではなく、今ある集約を毎回直接走査する。
        items, warnings = read_places(places, seen_scopes=seen_scopes, held=held, sources=read_sources(block),
                                      all_private_declared=sources_state(block) == "empty",
                                      file_scopes=file_scopes)
        block_ids, block_scopes, unknown, problems = _reconcile_blockers(
            source, scope, ledger, seen_scopes, held, warnings, file_scopes)
        _print_reconcile_problems(problems, block_ids, block_scopes, unknown)
        if unknown:
            return 1
        versions = ledger["versions"]
        candidates = {}
        older_count = deleted_count = 0
        scanned = by_scope = by_id = blocked_conflicts = no_history = unchanged = 0
        blocked_changes, accepted_changes = [0, 0], [0, 0]  # 復元、削除
        for item in items:
            if _source_name(item["source"]) != source or (scope is not None and item["scope"] != scope):
                continue
            key = item["identity"]
            scanned += 1
            prior = versions.get(key)
            scope_held = (source, item["scope"]) in block_scopes
            if scope_held or key in block_ids:
                if scope_held:
                    by_scope += 1
                else:
                    by_id += 1
                # 通常の check で台帳競合になっても、保留中は候補に入らない。
                if (isinstance(prior, dict) and prior.get("hash") and prior["hash"] != item["content_hash"]
                        and _accepted_rank(prior) == [_moment(item["observed_at"]).timestamp(), item["deleted"]]):
                    blocked_conflicts += 1
                continue
            if prior is None or prior == {"visibility": "private"}:
                no_history += 1
                continue
            if (not isinstance(prior, dict) or not _valid_rank(prior.get("rank"))
                    or not _valid_reaccepted_rank(prior) or prior.get("visibility") not in VISIBILITIES
                    or (prior.get("hash") is not None and (not isinstance(prior["hash"], str)
                        or not re.fullmatch(r"[0-9a-f]{64}", prior["hash"])))):
                raise ValueError("対象の版台帳が不正です")
            rank = [_moment(item["observed_at"]).timestamp(), item["deleted"]]
            current = _accepted_rank(prior)
            older = rank <= prior["rank"] and rank != current
            if not prior.get("hash"):
                no_history += 1
                continue
            if rank > prior["rank"] or (
                    prior["hash"] == item["content_hash"] and (rank == current or
                        (item["deleted"] == prior["rank"][1] and "reaccepted_deletion" not in prior))):
                unchanged += 1
                continue
            changed_deletion = item["deleted"] != current[1]
            if changed_deletion and not include_deletion:
                block_ids.add(key)
                blocked_changes[int(item["deleted"])] += 1
                continue
            if older:
                older_count += 1
                if not include_older:
                    continue
            if changed_deletion:
                accepted_changes[int(item["deleted"])] += 1
            elif item["deleted"]:
                deleted_count += 1
            candidates[key] = {"rank": rank, "previous_rank": prior["rank"], "previous_accepted_rank": current,
                               "old_hash": prior["hash"], "new_hash": item["content_hash"],
                               "old_visibility": prior["visibility"], "visibility": visibility(prior, item)}
        # 確認後に別の内容・範囲・共有区分が混ざらないよう、確認番号を固定する。
        token = _hash(json.dumps([str(hub.resolve()), source, scope, block, include_older, include_deletion, candidates],
                                 ensure_ascii=False, sort_keys=True))
        print(f"対象の読み取り済み投稿: {scanned} 件 / 範囲保留で除外: {by_scope} 件 / 投稿保留で除外: {by_id} 件"
              f" / 比較できる受理履歴なし: {no_history} 件 / 新しい版または内容一致: {unchanged} 件")
        if by_scope or by_id:
            print(f"保留で除外した投稿のうち、前回受理した版台帳との同一版の競合: {blocked_conflicts} 件")
        print(f"再受理候補: {len(candidates)} 件（同一版の競合"
              + ("・古い版" if include_older else "のみ") + "）")
        if deleted_count:
            print(f"うち削除済み同士: {deleted_count} 件（削除状態を維持）")
        if any(blocked_changes):
            print(f"削除状態が食い違うため保留: 復元 {blocked_changes[0]} 件 / 削除 {blocked_changes[1]} 件。")
            print("取得元で状態を確認できた場合だけ --reconcile-older --reconcile-deletion で再受理候補にできます。")
        if any(accepted_changes):
            print(f"注意: 削除状態の例外変更候補: 復元 {accepted_changes[0]} 件 / 削除 {accepted_changes[1]} 件。")
            print("取得元で実際に復元・削除されたことを確認した場合だけ適用してください。")
        if older_count:
            if include_older:
                print(f"うち古い版: {older_count} 件。確認した現在版だけを再受理し、最高到達版は保持します。")
            else:
                print(f"古い版 {older_count} 件は対象外です。再生成した集約が正本なら --reconcile-older を追加してください。")
        if not confirm:
            if candidates:
                print(f"確認番号: {token}")
                print("集約が正本であることを確認し、取得・集約・goalie の定期処理を停止してから"
                      " --confirm-reconcile に確認番号を指定してください。")
            return int(not candidates and bool(block_ids or block_scopes or problems))
        if confirm != token or not candidates:
            raise ValueError("確認番号が一致しないか対象が変わりました。再度確認してください")
        audit = ledger.setdefault("reconciliations", [])
        if not isinstance(audit, list):
            raise ValueError("再受理の記録が不正です")
        # 旧版の派生物の失効を先に永続化する。本文・印・既読・出来事の台帳は変更しない。
        derivatives.record_restricted(hub, candidates)
        _cache_path(hub).unlink(missing_ok=True)
        for key, row in candidates.items():
            record = dict(versions[key], hash=row["new_hash"], visibility=row["visibility"])
            record.pop("reaccepted_deletion", None)
            # 指紋は再受理前の内容のもの。残すと次の競合で誤った相違項目を出すので消し、次の一致した読み取りで補完する。
            record.pop("fields", None)
            if row["rank"] < record["rank"]:
                record["reaccepted_rank"] = row["rank"]
                if row["rank"][1] != record["rank"][1]:
                    record["reaccepted_deletion"] = True
            else:
                record.pop("reaccepted_rank", None)
            versions[key] = record
        audit.append({"at": dt.datetime.now(dt.timezone.utc).isoformat(), "source": source, "scope": scope,
                      "digest": token, "include_deletion": include_deletion, "versions": candidates})
        _atomic_write(path, json.dumps(ledger, ensure_ascii=False).encode())
    # 通常の読み取りで警告の解消と派生物の安全確認を行う。途中停止でも受け口は残る。
    derivatives.on_restricted(hub, candidates, recorded=True)
    print(f"再受理: {len(candidates)} 件。集約Markdown・処理済み履歴は変更していません。")
    if block_ids or block_scopes or problems:
        print("保留対象は変更していません。上記の集約側の問題を修正してください。")
    return 0


def _without_meetings(sources: Ceilings) -> Ceilings:
    """会議の共有設定だけを外した上限。今の設定で共有になる投稿のうち、会議の設定によるものを見分けるために使う。"""
    strict = Ceilings({name: value for name, value in sources.items() if private_class(name) != "meeting"})
    strict.kinds = sources.kinds - {"meeting"}
    return strict


def release_posts(hub: Path, confirm: str | None = None, *, source: str | None = None, scope: str | None = None) -> int:
    """以前に非共有と記録された投稿を、人が確認した場合だけ共有に戻す。

    候補は、今の集約と設定では共有になり、版か印の台帳にだけ非共有の記録が残る投稿。source（と scope）を指定すると
    その取得元の投稿、省略すると会議の投稿（会議の設定を外すと共有にならないもの）に絞る。
    今も非共有の写し・宣言がある投稿と、読み取りに異常がある取得範囲は戻さない。作成済みの出来事・提案は変えない。"""
    import posts_mark
    import runner
    hub = Path(hub)
    if source is not None:
        source = _source_name(source)
        if not source:
            raise ValueError("共有に戻す source を指定してください")
    label = "会議の" if source is None else ""
    path = _scope_ledger_path(hub)
    _check_scope_path(path)
    with posts_mark.LedgerLock(hub), runner.result_export_lock(path.with_suffix(".lock"), blocking=True):
        ledger = runner.read_export_json(path)
        if (not isinstance(ledger, dict) or ledger.get("hash_version") != HASH_VERSION
                or not all(isinstance(ledger.get(k), dict) for k in ("sources", "versions"))):
            raise ValueError("現行の版台帳を確認できません。通常の posts check を先に実行してください")
        places = read_roots(hub)
        if places is None:
            raise ValueError("集約の置き場所が未設定です")
        block = read_config(hub)
        if "intake" in _read_settings(hub) or block.keys() - CONFIG_KEYS:
            raise ValueError("旧設定または未知の posts 設定があります。先に通常の posts check で確認してください")
        sources = read_sources(block)
        marks = posts_mark.load_ledger(hub)   # 新旧の印台帳が併存していれば止まる
        seen, held, file_scopes = {}, {}, {}
        # 控えではなく、今ある集約を直接走査する。
        items, warnings = read_places(places, seen_scopes=seen, held=held, sources=sources, file_scopes=file_scopes)
        if source is None:
            strict, _ = read_places(places, sources=_without_meetings(sources))
            closed = {item["identity"] for item in strict if item["visibility"] == "public"}

        def wanted(item):
            if source is None:
                return item["identity"] not in closed
            return _source_name(item["source"]) == source and scope in (None, item["scope"])

        # ID まで分かった誤配置は held で除外済み。ほかの投稿は止めない。
        warnings = [w for w in warnings if not (w["kind"] == "misplaced" and w["identity"])]
        versions = ledger["versions"]
        targets, problems, blocked = [], {}, 0
        for item in items:
            if item["visibility"] == "public" and not item["deleted"] and wanted(item):
                targets.append(item)
        blockers = {}
        for name in sorted({_source_name(item["source"]) for item in targets}):
            ids, scopes, unknown, found = _reconcile_blockers(name, scope, ledger, seen, held, warnings, file_scopes)
            problems.update({(w["kind"], w["path"], w["reason"]): w for w in found})
            if unknown:
                _print_reconcile_problems(list(problems.values()), ids, scopes, True)
                return 1
            blockers[name] = ids, scopes
        candidates, files = {}, Counter()
        for item in targets:
            key = item["identity"]
            prior, mark = versions.get(key), marks["marks"].get(key)
            recorded = isinstance(prior, dict) and prior.get("visibility") == "private"
            marked = isinstance(mark, dict) and mark.get("visibility") == "private"
            if not recorded and not marked:
                continue
            name = _source_name(item["source"])
            ids, scopes = blockers[name]
            rank = [_moment(item["observed_at"]).timestamp(), item["deleted"]]
            # 競合・古い版は先に再受理で解消する。版の記録が無いもの（誤配置で読まなかった分）は新しく受理される。
            readable = not recorded or prior == {"visibility": "private"} or (
                _valid_rank(prior.get("rank")) and _valid_reaccepted_rank(prior)
                and (rank > prior["rank"] or (rank == _accepted_rank(prior)
                                              and prior.get("hash") == item["content_hash"])))
            if key in ids or (name, item["scope"]) in scopes or not readable:
                blocked += 1
                continue
            candidates[key] = {"rank": rank, "hash": item["content_hash"], "path": item["path"],
                               "version": prior if recorded else None, "mark": mark if marked else None}
            files[item["path"]] += 1
        if problems:
            _print_reconcile_problems(list(problems.values()), set().union(*(b[0] for b in blockers.values())),
                                      set().union(*(b[1] for b in blockers.values())), False)
        token = _hash(json.dumps([str(hub.resolve()), "release", source, scope, block, candidates],
                                 ensure_ascii=False, sort_keys=True))
        print(f"共有に戻せる{label}投稿: {len(candidates)} 件 / 競合・読み取りの異常で保留: {blocked} 件")
        if not confirm:
            for name, count in sorted(files.items()):
                print(f"  {name}: {count} 件")
            if candidates:
                print("以前に意図して非共有にした投稿が含まれることがあります。上のファイルを確かめてください。")
                print(f"確認番号: {token}")
                print("共有してよければ、取得・集約・goalie の定期処理を停止してから"
                      " --confirm-release に確認番号を指定してください。")
            elif not targets:
                print(f"今の設定で共有になる{label}投稿はありません。posts.sources と posts.kinds を確認してください。")
            return int(bool(blocked))
        if confirm != token or not candidates:
            raise ValueError("確認番号が一致しないか対象が変わりました。再度確認してください")
        audit = ledger.setdefault("releases", [])
        if not isinstance(audit, list):
            raise ValueError("共有に戻した記録が不正です")
        # 印 → 版の順。途中で止まっても版の台帳が非共有のまま残り、同じ操作でやり直せる。
        if any(row["mark"] for row in candidates.values()):
            for key, row in candidates.items():
                if row["mark"]:
                    marks["marks"][key] = dict(row["mark"], visibility="public")
            posts_mark.save_ledger(hub, marks)
        for key, row in candidates.items():
            if row["version"] == {"visibility": "private"}:
                del versions[key]
            elif row["version"]:
                versions[key] = dict(row["version"], visibility="public")
        audit.append({"at": dt.datetime.now(dt.timezone.utc).isoformat(), "digest": token,
                      "source": source, "scope": scope,
                      "identities": sorted(candidates)})
        _atomic_write(path, json.dumps(ledger, ensure_ascii=False).encode())
    print(f"共有に戻しました: {len(candidates)} 件。次の読み込みから共有として扱います。"
          "作成済みの出来事・提案・非共有側のまとめは変更していません。")
    return 0


def _restricted(hub: Path, identities: set[str], rows: list[dict], warnings: list[dict], private_ids: set[str]) -> None:
    """共有→非共有・削除・版違いになった投稿の派生物を逆引きして止める（derivatives.on_restricted）。

    検知は版の確定前に受け口へ保存済み。逆引きや失敗記録の保存に失敗したら例外を上げて fail-closed にする
    （受け口に残るので、棚卸しが必ず再処理する）。"""
    import derivatives
    derivatives.on_restricted(hub, identities, _snapshot(hub, rows, warnings, private_ids), recorded=True)


def _snapshot(hub: Path, rows: list[dict], warnings: list[dict], restricted: set[str]) -> dict:
    private = set(restricted)
    private.update(w["identity"] for w in warnings if w.get("kind") == "misplaced" and w.get("identity"))
    private.update(row["identity"] for row in rows if row["visibility"] == "private")
    return {"items": {row["identity"]: row for row in rows}, "private_ids": private,
            "allow_private": allow_private(read_config(hub))}


def guard_snapshot(hub: Path) -> dict:
    """同じ採用処理内だけで使う照合用の写し。設定・台帳が読めなければ判定を保留する。"""
    try:
        rows, warnings, restricted = load_with_private_ids(hub)
        if read_roots(hub) is None:
            return {}
        return _snapshot(hub, rows, warnings, restricted)
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError, OverflowError):
        return {}


def guard(hub, identities, *, recorded=None, hashes=None, shared=False, snapshot=None) -> str:
    """非共有の禁止を最優先し、版違い・削除、欠落の順に判定する。

    recorded は、照合する相手（依頼・出来事など）を作ったときの共有区分。共有として作ったものは、非共有を Copilot に
    渡す設定でも、出典が非共有に変わった時点で止める（結果を共有側へ出さない）。無指定なら今の投稿だけを見る。"""
    ids = set(identities)
    if not ids:
        return "ok"
    snap = guard_snapshot(hub) if snapshot is None else snapshot
    if not snap:
        return "missing"
    private = bool(ids & snap["private_ids"])
    if (private and recorded == "public") or (
            (shared or not snap["allow_private"]) and (private or recorded == "private")):
        return "private"
    result = "ok"
    for key in ids:
        item = snap["items"].get(key)
        if item is None:
            result = "missing"
        elif item["deleted"] or (hashes and key in hashes and
                                 hashes[key] not in (item["content_hash"], item["body_hash"])):
            return "stale"
    return result


def _posts_evidence(evidence) -> bool:
    # 旧台帳の根拠も版・共有区分の照合と撤回の対象にする。
    # 根拠の kind は post_due_soon などの信号名や出来事一覧の post_event（旧名 post_feed）。どれも出所の収集元は posts。
    if not isinstance(evidence, dict):
        return False
    kind = evidence.get("kind")
    roots = evidence.get("roots")
    return (isinstance(kind, str) and kind.startswith(("post_", "info_"))) or (isinstance(roots, list) and any(
        isinstance(root, dict) and root.get("collector") in ("posts", "info_intake") for root in roots))


def proposal_identities(row) -> list[str]:
    evidence = row.get("evidence") if isinstance(row, dict) else None
    return [key for item in evidence if _posts_evidence(item)
            for key in (item.get("locations") or []) if isinstance(key, str) and key] if isinstance(evidence, list) else []


def proposal_hashes(row) -> dict[str, str] | None:
    """投稿別の版。識別不能なら None、版が欠けるか矛盾する投稿は空文字で保留する。"""
    hashes = {}
    for item in row.get("evidence") or []:
        if not _posts_evidence(item):
            continue
        keys = item.get("locations")
        if not isinstance(keys, list) or not keys or not all(isinstance(k, str) and k.strip() for k in keys):
            return None
        digest = item.get("content_hash")
        for key in keys:
            hashes[key] = digest if isinstance(digest, str) and hashes.get(key, digest) == digest else ""
    return hashes


def reply_key(hashes: dict) -> str:
    """同じ投稿の集合・同じ版の返信だけを照合。件名・類似度では束ねない。"""
    if not hashes or not all(hashes.values()):
        return ""
    return _hash(json.dumps(sorted(hashes.items())))


def proposal_reply(row):
    evidence = row.get("evidence") or []
    if isinstance(row.get("reply_key"), str) and row["reply_key"]:
        return row["reply_key"]
    if isinstance(evidence, list) and evidence and all(isinstance(e, dict) and e.get("kind") == "post_unanswered" for e in evidence):
        return reply_key(proposal_hashes(row) or {})
    return ""


def reply_lock(hub):
    import runner
    return runner.result_export_lock(Path(hub) / ".goalie/discovery/reply.lock", blocking=True)


def scan(hub: Path) -> list[dict]:
    """ハブの置き場所の投稿（印を重ねたもの）。"""
    items, warnings = load(hub)
    report_warnings(warnings)
    return items


def warning_counts(warnings: list[dict]) -> str:
    """固定の種別名のみ。パス・ID・本文や任意の警告文はログへ出さない。"""
    def label(warning):
        kind = warning.get("kind")
        if kind == "conflict":
            return ("同一版の競合（今回の集約同士）" if warning.get("other_path")
                    else "同一版の競合（前回受理した版台帳との比較）")
        return WARNING_LABELS.get(kind, "その他")
    counts = Counter(label(warning) for warning in warnings)
    return " / ".join(f"{name}: {count} 件" for name, count in counts.most_common())


def report_warnings(warnings: list[dict], prefix: str = "posts") -> None:
    """警告を標準エラーに件数・内訳だけ 1 行でまとめる。失敗とは別扱い。"""
    if warnings:
        print(f"{prefix}: 集約マークダウンの警告が {len(warnings)} 件あります"
              f"（{warning_counts(warnings)}。対処は goalie system doctor --dir <ハブ> --posts）", file=sys.stderr)


def describe_warning(warning: dict) -> str:
    where = f"{warning['path']}" + (f" [{warning['post']}]" if warning.get("post") else "")
    detail = f"{where}: {warning['reason']}"
    if warning.get("other_path"):
        # この詳細は端末上の posts check だけ。Today・台帳へは従来どおり固定の種別と件数のみ。
        fields = ", ".join(warning.get("different_fields", ())) or "版のハッシュ"
        detail += f" / 比較先: {warning['other_path']} / 相違項目: {fields}"
    elif warning.get("different_fields"):
        detail += f" / 相違項目: {', '.join(warning['different_fields'])}"
    return detail


# ---------------------------------------------------------------- 書式の棚卸し（読むだけ・集計だけ）
# 実物の集約マークダウンが想定の書式とどれだけ違うかを、件数・種別・キー名だけで見せる。
# 題・投稿 ID・書き手・scope・パス・本文は出さない。source は登録済み（posts.sources）か既知の汎用名だけ、
# schema_version は読める版だけ出す。未知のキー名と
# .md 以外の拡張子は共有の置き場の分だけ名前を出し、非共有の置き場の分は区分の件数だけにする。投稿の属性の
# 未知のキーは、投稿節の属性の並びを終わらせた 1 行だけを数える（空行・本文の行は数えない）。visibility の
# 重複は読み取りと同じく最も厳しい値で判定する。走査の規則（ドットファイル・資格情報らしい名前・
# リンクをたどらない）は読み取りと同じ。揺れは警告にしない（posts check の終了コードを変えない）。

INVENTORY_LIMIT = 20   # 名前ごとの内訳を出す上限（超えた分は「ほか N 種」）
GENERIC_ATTRIBUTE = re.compile(r"^\s*([A-Za-z][\w-]*|日時)\s*[:：]\s*(.*?)\s*$")
FRONT_PAIR = re.compile(r"^([\w-]+)\s*:\s*(.*?)\s*$")
KNOWN_FRONT_KEYS = frozenset(FILE_KEYS + FILE_OPTIONAL_KEYS + POST_KEYS + VERSION_KEYS)
SHAPES = {"single": "1ファイル1投稿", "multi": "複数投稿", "no_posts": "投稿なし",
          "no_frontmatter": "frontmatterなし", "unclosed": "frontmatter未終端",
          "misplaced": "誤配置（本文は読まない）"}
INVENTORY_LINE_CHARS = 64 * 1024   # 1 回に読む行の長さの上限（超える行は先頭だけで判定し、残りは読み流す）
META_KEYS = frozenset({"id", "schema_version", "source", "scope", "channel", "visibility", "kind"})
# source の名前を出すのは posts.sources に public で登録済みか、この既知の取得元のときだけ。どちらも非共有で
# 登録したものは除く（「(非共有の取得元)」の件数）。ほかは「(未登録)」の件数。任意の未登録名は出さない。
# 旧名 "teams" は既存の集約データ互換のため残す（「今日」の照合は完全一致なので既定には使わない）。
KNOWN_SOURCES = frozenset({
    "teams", "teams-chat", "teams-channel", "teams-dm", "teams-meeting", "meeting", "mail",
})
OTHER_VALUE = "(その他)"
UNREGISTERED_VALUE = "(未登録)"
PRIVATE_SOURCE_VALUE = "(非共有の取得元)"
# 実効的に共有でないファイル（非共有の置き場・共有側の誤配置・共有と確認できないもの）と、投稿節で非共有を
# 宣言した投稿の未知のキー名、非共有の置き場の拡張子は名前を出さず、この区分の件数だけにする。
PRIVATE_NAMES = "(非共有・未確認の分・名前は出しません)"


def _label(value, limit: int = 40) -> str:
    """棚卸しに出す名前（キー名・source など）。制御文字を除き、空白をまとめ、長さを制限する。"""
    text = "".join(ch for ch in unicodedata.normalize("NFKC", str(value))
                   if not unicodedata.category(ch).startswith("C"))
    text = " ".join(text.split())
    if not text:
        return "(空)"
    return text[:limit] + "…" if len(text) > limit else text


def _extension(name: str) -> str:
    suffix = Path(name).suffix.lower()
    if not suffix:
        return "(拡張子なし)"
    return suffix if re.fullmatch(r"\.[0-9a-z]{1,10}", suffix) else "(その他)"


def _raw_key(name: str) -> str:
    key = name.strip().replace("-", "_")
    return key if key == "日時" else key.lower()


def _new_inventory() -> dict:
    from collections import Counter
    report = {"roots": [], "files": 0, "posts": 0, "bom": 0, "crlf": 0, "unreadable": 0}
    for name in ("shapes", "schema", "sources", "unknown_front", "unknown_attributes", "aliases",
                 "duplicates", "other"):
        report[name] = Counter()
    return report


def _schema_label(value) -> str:
    """棚卸しに出す schema_version。読める版（SCHEMA_VERSIONS）だけそのまま、それ以外は「(その他)」（無ければ「(なし)」）。"""
    text = str(value or "").strip()
    if not text:
        return "(なし)"
    return text if text in SCHEMA_VERSIONS else OTHER_VALUE


def _source_label(value, sources: dict[str, str]) -> str:
    """棚卸しに出す source。共有可（posts.sources に public で登録）か既知の汎用取得元で、かつ
    非共有で登録していないものだけ正規化した名前を出す。非共有で登録した取得元は「(非共有の取得元)」、
    それ以外は「(未登録)」（無ければ「(なし)」）。識別子の形でも未登録の名前は出さない（秘密でない保証がない）。"""
    if not str(value or "").strip():
        return "(なし)"
    name = _source_name(str(value))
    if sources.get(name) == "private":
        return PRIVATE_SOURCE_VALUE
    return _label(name) if sources.get(name) == "public" or name in KNOWN_SOURCES else UNREGISTERED_VALUE


def shared_file(meta: dict, sources: dict[str, str]) -> bool:
    """棚卸しに未知のキー名を出せるか（visibility: public の明示と取得元の public 登録が必要）。
    誤配置（misplaced_reason）の判定は呼び出し側で先に行う。省略時は投稿を取り込むが、未知のキー名は秘匿する。"""
    return (meta.get("visibility", "").lower() == "public"
            and sources.get(_source_name(meta.get("source", ""))) == "public")


def _name_label(name: str, shared: bool) -> str:
    """棚卸しに出す未知のキー名・拡張子。実効的に共有の分だけ名前を出し、非共有・誤配置・未確認の分は 1 つの区分に
    まとめる（拡張子は frontmatter が無いので置き場所で決める）。"""
    return _label(name) if shared else PRIVATE_NAMES


def _stream_lines(stream, seen: dict):
    """行を 1 つずつ返す（改行と行末の CR を除く）。1 行は先頭 INVENTORY_LINE_CHARS 文字だけを返し、残りは
    読み流す（巨大な行・ファイルでも全体をメモリに載せない）。CRLF を seen に記録し、NUL は読めない扱い。"""
    head, previous = None, ""
    while piece := stream.readline(INVENTORY_LINE_CHARS):
        if "\x00" in piece:
            raise UnicodeError("NUL")
        if piece.endswith("\r\n") or (piece == "\n" and previous.endswith("\r")):
            seen["crlf"] = True
        if head is None:
            head = piece
        previous = piece
        if piece.endswith("\n"):
            yield head.removesuffix("\n").removesuffix("\r")
            head = None
    if head is not None:
        yield head


def _new_run() -> dict:
    from collections import Counter
    # 見出しの直後から続く投稿の属性（既知のキー）の並び。section: 見出しの直後が既知の属性＝投稿節（読み取りと同じ）。
    return {"section": False, "fields": {}, "aliases": Counter(), "unknown": Counter()}


def _finish_run(run: dict, local: dict) -> int:
    if not run["section"]:   # 直後に既知の属性が来ない見出しは本文（読み取りと同じ）。何も数えない
        return 0
    local["aliases"].update(run["aliases"])
    local["unknown_attributes"].update(run["unknown"])
    return 1


def _inventory_stream(lines, folder: str, place: str, local: dict, sources: dict[str, str]) -> int:
    """行の並びから 1 ファイルを集計し、投稿の数を返す。集計は local に貯め、読み切れたときだけ呼び出し側が反映する。"""
    from collections import Counter
    first = next(lines, None)
    if first is None or first.strip() != "---":
        local["shapes"][SHAPES["no_frontmatter"]] += 1
        return 0
    keys, aliases, unknown, fields = Counter(), Counter(), Counter(), {}
    for line in lines:
        if line.strip() in ("---", "..."):
            break
        visibility_pair = _visibility_pair(line)
        if visibility_pair:
            name, value = visibility_pair
        elif match := _POSTS_LINE.match(line):
            name, value = "posts", match[1]
        elif match := FRONT_PAIR.match(line):
            name, value = match.groups()
        else:
            continue
        key = _key(name)
        keys[key] += 1
        if _raw_key(name) in ALIASES:
            aliases[_raw_key(name)] += 1
        if key not in KNOWN_FRONT_KEYS:
            unknown[name] += 1   # 名前を出すかは共有区分が決まってから（_name_label）
        # parse_frontmatter と同じ規則（空の値は読まない・visibility は重ねても厳しい方を残す）。
        # 綴りの違うキー（Visibility など）で重ねた分は _normalize が厳しい方にまとめる。集計に使う欄だけ持つ。
        if key == "posts":
            fields.setdefault("posts", []).append(value)
        elif value and key in META_KEYS:
            _put(fields, name, value if visibility_pair else _value(value))
    else:
        local["shapes"][SHAPES["unclosed"]] += 1
        return 0
    meta = _normalize(fields)
    misplaced = place == "public" and bool(misplaced_reason(meta, folder, sources))
    shared = place == "public" and not misplaced and shared_file(meta, sources)
    for key, count in keys.items():
        if count > 1:
            local["duplicates"][_label(key) if key in KNOWN_FRONT_KEYS else _name_label(key, shared)] += 1
    local["aliases"].update(aliases)
    for name, count in unknown.items():
        local["unknown_front"][_name_label(name, shared)] += count
    local["schema"][_schema_label(meta.get("schema_version"))] += 1
    local["sources"][_source_label(meta.get("source"), sources)] += 1
    if misplaced:
        # 読み取りと同じく、共有区分が非共有と分かったファイルの本文（節・属性・投稿）は解析しない。
        local["shapes"][SHAPES["misplaced"]] += 1
        return 0
    if "posts" in meta:
        records, valid = _front_records(meta)
        if not valid:
            local["shapes"][SHAPES["no_posts"]] += 1
            return 0
        # 本文や投稿の属性値は出さない。連番を行単位で照合する。
        indexes = [m[1] for _, line in _outside_fences(lines) if (m := FRONT_SECTION.fullmatch(line))]
        if indexes != [str(i) for i in range(1, len(records) + 1)]:
            local["shapes"][SHAPES["no_posts"]] += 1
            return 0
        local["shapes"][SHAPES["multi"] if records else SHAPES["no_posts"]] += 1
        return len(records)
    sections = 0
    run, state = None, _MarkdownBoundaries()
    for number, line in enumerate(lines):
        if run is not None:
            if (pair := _attribute(line)) is not None:
                run["section"] = True
                if _raw_key(pair[0]) in ALIASES:
                    run["aliases"][_raw_key(pair[0])] += 1
                _put(run["fields"], pair[0], pair[1], first=True)
                continue
            # 属性の並びはここで終わる（読み取りと同じ）。数える未知のキーは、投稿節の属性の並びを終わらせた
            # 「key: value の形の行」1 つだけ。空行・本文に入った後の行は数えない（本文の語をキー名として出さない）。
            # 投稿節で非共有を宣言した投稿（visibility: private）のキー名も出さない。
            if run["section"] and (generic := GENERIC_ATTRIBUTE.match(line)):
                post_shared = shared and not declared_private(meta, _normalize(run["fields"]), folder, sources)
                run["unknown"][_name_label(generic[1], post_shared)] += 1
            sections += _finish_run(run, local)
            run = None
        # フェンス・HTMLコメントの扱いを reader と共通にする。
        if not state.outside(number, line):
            continue
        if (pair := _comment_fields(line)) is not None:
            sections += pair[1]
        elif SECTION.match(line):
            run = _new_run()
    if run is not None:
        sections += _finish_run(run, local)
    if "id" in meta:
        local["shapes"][SHAPES["single"]] += 1
        return 1
    if not sections:
        local["shapes"][SHAPES["no_posts"]] += 1
        return 0
    local["shapes"][SHAPES["multi"]] += 1
    return sections


def _inventory_file(path: Path, root: Path, place: str, report: dict, sources: dict[str, str]) -> int:
    """1 ファイルを行単位で読みながら集計し、読み取れた投稿の数を返す（ファイル全体をメモリに載せない）。

    途中で読めない（UTF-8 でない・NUL を含む）と分かったファイルは、BOM・CRLF のほかは何も数えない。"""
    import io
    from collections import Counter
    local = {name: Counter() for name in ("shapes", "schema", "sources", "unknown_front",
                                          "unknown_attributes", "aliases", "duplicates")}
    seen = {"crlf": False}
    try:
        with path.open("rb") as handle:
            report["bom"] += handle.read(3) == b"\xef\xbb\xbf"
            handle.seek(0)
            stream = io.TextIOWrapper(handle, encoding="utf-8-sig", newline="\n")
            lines = _stream_lines(stream, seen)
            posts = _inventory_stream(lines, _folder(path, root), place, local, sources)
            for _ in lines:   # 解析しない残りも、改行と文字コードだけは確かめる
                pass
    except (OSError, UnicodeError):
        report["crlf"] += seen["crlf"]
        report["unreadable"] += 1
        return 0
    report["crlf"] += seen["crlf"]
    for name, counter in local.items():
        report[name].update(counter)
    return posts


def inventory_places(places: dict[str, list[Path]] | None, sources: dict[str, str] | None = None) -> dict:
    """置き場所の書式を集計する（読むだけ）。置き場所は「共有1」「非共有1」のような番号で示し、パスは持たない。

    sources は read_sources の共有の上限。共有の置き場の誤配置ファイル（misplaced_reason）は本文を解析しない。"""
    sources = sources or {}
    report = _new_inventory()
    for place in PLACES:
        for number, root in enumerate((places or {}).get(place, []), 1):
            root = Path(root)
            row = {"label": f"{'共有' if place == 'public' else '非共有'}{number}", "files": 0, "posts": 0, "state": ""}
            report["roots"].append(row)
            if root.is_symlink() or not root.is_dir():
                row["state"] = "フォルダがない、またはリンク"
                continue
            errors = []
            for path in _files(root, None, onerror=errors.append):
                if not path.name.lower().endswith(".md"):
                    report["other"][_name_label(_extension(path.name), place == "public")] += 1
                    continue
                row["files"] += 1
                row["posts"] += _inventory_file(path, root, place, report, sources)
            if errors:
                row["state"] = "一部を走査できない"
            report["files"] += row["files"]
            report["posts"] += row["posts"]
    return report


def inventory(hub: Path) -> dict | None:
    """ハブの置き場所の棚卸し。置き場所が設定されていなければ None（設定の誤りは ValueError）。"""
    places = read_roots(hub)
    return None if places is None else inventory_places(places, read_sources(read_config(hub)))


def unknown_config_keys(block) -> list[str]:
    """goalie.json の posts で読まないキーの名前（旧設定の archive_shared・teams・wiki などを含む）。"""
    if not isinstance(block, dict):
        return []
    return sorted(_label(key) for key in block.keys() - CONFIG_KEYS)


def _tally(counter) -> str:
    items = sorted(counter.items(), key=lambda pair: (-pair[1], pair[0]))
    shown = [f"{key}={count}" for key, count in items[:INVENTORY_LIMIT]]
    if len(items) > INVENTORY_LIMIT:
        shown.append(f"ほか {len(items) - INVENTORY_LIMIT} 種")
    return "、".join(shown) or "なし"


def inventory_lines(report: dict) -> list[str]:
    """posts check の末尾に出す棚卸し（件数・種別・キー名だけ）。"""
    roots = "、".join(f"{row['label']} ファイル {row['files']} 件・投稿 {row['posts']} 件"
                      + (f"（{row['state']}）" if row["state"] else "") for row in report["roots"])
    return [
        "棚卸し（集約マークダウンの書式。件数・種別・キー名だけを出します）",
        f"  置き場所: {roots or 'なし'}",
        f"  形: {_tally(report['shapes'])}",
        f"  schema_version 別: {_tally(report['schema'])}",
        f"  source 別: {_tally(report['sources'])}",
        f"  frontmatter の未知のキー（ファイル数。読みません）: {_tally(report['unknown_front'])}",
        f"  投稿の属性の未知のキー（そこで属性が終わり、以降は本文として読みます）: {_tally(report['unknown_attributes'])}",
        f"  別名の使用: {_tally(report['aliases'])}",
        f"  frontmatter の重複キー（ファイル数）: {_tally(report['duplicates'])}",
        f"  BOM 付き {report['bom']} 件・改行 CRLF {report['crlf']} 件",
        f"  .md 以外のファイル（読みません）: {_tally(report['other'])}",
        f"  読めないファイル: {report['unreadable']} 件",
    ]


def inventory_summary(report: dict) -> str:
    """doctor に出す 1 行の要約。"""
    parts = [f"ファイル {report['files']} 件", f"投稿 {report['posts']} 件"]
    unknown = len(report["unknown_front"]) + len(report["unknown_attributes"])
    if unknown:
        parts.append(f"未知のキー {unknown} 種")
    other = sum(report["other"].values())
    if other:
        parts.append(f".md 以外 {other} 件（読みません）")
    misplaced = report["shapes"].get(SHAPES["misplaced"], 0)
    if misplaced:
        parts.append(f"共有側の誤配置 {misplaced} 件（本文は読みません）")
    if report["unreadable"]:
        parts.append(f"読めないファイル {report['unreadable']} 件")
    broken = sum(1 for row in report["roots"] if row["state"])
    if broken:
        parts.append(f"走査できない置き場所 {broken} か所")
    return "集約マークダウンの棚卸し：" + "・".join(parts) + "（内訳は goalie posts check）"


def format_main(argv=None) -> int:
    """実行中の Goalie が理解できる投稿読取仕様を返す。"""
    parser = argparse.ArgumentParser(prog="goalie posts format",
                                     description="集約Markdownの読み取り仕様をMarkdownで標準出力へ表示（ハブ不要）")
    parser.parse_args(argv)
    try:
        spec = (Path(__file__).resolve().parent / "setup_assets/posts-format.md").read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        print("goalie posts format: 書式ファイルを読めません。リポジトリの clone で python tools/goalie/install.py を実行してください。", file=sys.stderr)
        return 1
    print(spec, end="")
    return 0


def refresh_cache(hub: Path) -> int:
    """このハブのローカルキャッシュだけを再作成。版を受理する load は通さない。"""
    places = read_roots(hub)
    if not places:
        raise ValueError("集約の置き場所が未設定です")
    _check_scope_path(_cache_path(hub))
    block = read_config(hub)
    sources = read_sources(block)
    cache = _Cache(hub, sources, refresh=True)
    _, warnings = read_places(places, sources=sources, all_private_declared=sources_state(block) == "empty",
                              cache=cache)
    if any(w["kind"] == "root" for w in warnings):
        print("集約を走査できない置き場所があります。キャッシュは更新していません。")
        return 1
    try:
        cache.save()
    except (OSError, sqlite3.Error) as error:
        print(f"キャッシュを更新できませんでした（{type(error).__name__}）。")
        return 1
    print(f"読取キャッシュを再作成しました（保存 {len(cache.fresh)} ファイル）。投稿・版台帳は変更していません。")
    return 0


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError):
        return False   # あるが読めない


_PASSED_STATUSES = frozenset({"できた"})   # 作成中・失敗・上限は送信の裏付けにならないので不明


def _passed_private(hub: Path) -> str:
    """非共有を Copilot に渡した実績。提案が実際に動いた記録だけを「あり」とし、それ以外は不明。"""
    import layout
    try:
        events = _read_json(layout.place(hub, "events.json"))
    except Exception:   # noqa: BLE001  置き場所の移行中などは判定できない
        return "不明"
    if not isinstance(events, dict):
        return "不明"
    events = events.get("events") if isinstance(events.get("events"), dict) else events
    rows = events.values() if isinstance(events, dict) else events if isinstance(events, list) else []
    for event in rows:
        if not isinstance(event, dict) or event.get("visibility") != "private":
            continue
        propose = event.get("propose")
        status = str(propose.get("status") or "") if isinstance(propose, dict) else ""
        status = status or str(event.get("propose_status") or "")
        if status in _PASSED_STATUSES:
            return "あり"
    return "不明"


def _kind_narrowed_ids(hub: Path) -> tuple[set[str] | None, bool]:
    """共有の置き場で kind により狭まる投稿 ID。読めなければ (None, False)。走査は読むだけ。"""
    try:
        places = read_roots(hub)
        block = read_config(hub)
        sources = read_sources(block)
    except (OSError, ValueError, TypeError):
        return None, False
    if not places:
        return set(), True
    try:
        items, warnings = read_places(places, sources=sources,
                                      all_private_declared=sources_state(block) == "empty")
    except (OSError, ValueError, TypeError, RecursionError):
        return None, False
    if any(warning.get("kind") in ("root", "encoding") for warning in warnings):
        complete = False
    else:
        complete = True
    narrowed = {warning["identity"] for warning in warnings
                if warning.get("kind") == "misplaced" and warning.get("identity")
                and any(reason in str(warning.get("reason") or "") for reason in KIND_REASONS.values())}
    for item in items:
        if kind_state(item.get("kind", ""), sources) in KIND_REASONS and item.get("identity"):
            narrowed.add(item["identity"])
    return narrowed, complete


def _shared_by_kind(hub: Path) -> str:
    """kind で狭める投稿が、版台帳で共有として残っているか。投稿単位の kind も見る。復元できなければ不明。"""
    ledger = _read_json(Path(hub) / ".goalie/discovery/intake-versions.json")
    if ledger is False:
        return "不明"
    versions = ledger.get("versions") if isinstance(ledger, dict) else None
    if ledger is not None and not isinstance(versions, dict):
        return "不明"
    narrowed, complete = _kind_narrowed_ids(hub)
    if narrowed is None or not complete:
        if isinstance(versions, dict) and narrowed:
            if any(isinstance(versions.get(key), dict) and versions[key].get("visibility") == "public"
                   for key in narrowed):
                return "あり"
        return "不明"
    if not isinstance(versions, dict):
        return "不明"
    if any(isinstance(versions.get(key), dict) and versions[key].get("visibility") == "public" for key in narrowed):
        return "あり"
    return "不明"


def _deleted_records(hub: Path) -> str:
    """削除の実績。段の成功は対象なしでも起きるため、削除件数の記録が無い現状では常に不明。"""
    import layout
    try:
        data = _read_json(layout.place(hub, "batch.json"))
    except Exception:   # noqa: BLE001
        return "不明"
    if not isinstance(data, dict):
        return "不明"
    stages = data.get("stages") if isinstance(data.get("stages"), dict) else None
    if not isinstance(stages, dict):
        return "不明"
    row = stages.get("retention")
    if not isinstance(row, dict):
        return "不明"
    return "不明"   # 成功した段が実際に消したかは記録に残らない


def defaults_doctor_line(hub: Path) -> str:
    """未設定・未移行と、#1543 後の渡し・共有化・削除の実績を 1 行で返す。設定は書かない。"""
    hub = Path(hub)
    try:
        data = _read_settings(hub)
        block = config_block(data)
    except (OSError, ValueError, TypeError):
        return "警告 既定の移行 — 設定を読めません。渡し=不明、共有化=不明、削除=不明"
    if "allow_private_copilot" not in block:
        copilot = "未設定（渡さない）"
    elif allow_private(block):
        copilot = "渡す"
    else:
        copilot = "渡さない"
    retention = data.get("retention") if isinstance(data.get("retention"), dict) else {}
    if "enabled" not in retention:
        prune = "未設定（消さない）"
    elif retention.get("enabled") is True:
        prune = "消す"
    elif retention.get("enabled") is False:
        prune = "消さない"
    else:
        prune = "設定エラー（消さない）"
    unset = "allow_private_copilot" not in block or "enabled" not in retention
    days = retention.get("days") if isinstance(retention.get("days"), int) else 90
    line = (f"既定の移行：非共有のCopilot渡しは{copilot}、{days}日削除は{prune}。"
            f"#1543後の実績：渡し={_passed_private(hub)}、共有化={_shared_by_kind(hub)}、削除={_deleted_records(hub)}")
    today = data.get("today_pilot")
    if not allow_private(block) and isinstance(today, dict) and today.get("enabled") is True:
        line += "。非共有を渡さないため、「今日」に非共有の問い・おすすめは作られません"
    return ("警告 " + line) if unset else line


# 「今日」の以前の既定にあった名前と、それに代わる実名。
OLD_TEAMS_SOURCE = "teams"
TEAMS_SOURCES = frozenset({"teams-chat", "teams-channel", "teams-meeting"})


def item_sources(items: list[dict]) -> set[str]:
    return {item["source"] for item in items if isinstance(item.get("source"), str) and item["source"]}


def today_sources_unmatched(hub: Path, today=None, *, known: set[str] | None = None) -> bool:
    """「今日」の取得元が、登録済み posts.sources とも実在の source とも一つも重ならない。

    旧名 "teams" が残り、登録・実在には Teams の実名しか無いときも、ほかの取得元の一致にかかわらず不一致とする。
    known は読み取り済みの実在の source。無ければ、登録だけで決まらないときに限り集約を全件読む。
    名前は返さない。today_pilot.sources への追加は共有の許可ではない。
    """
    data = _read_settings(hub)
    if today is None:
        today = data.get("today_pilot") if isinstance(data, dict) else None
    if not isinstance(today, dict) or today.get("enabled") is not True:
        return False
    allowed = today.get("sources")
    if not isinstance(allowed, list) or not allowed or not all(isinstance(name, str) for name in allowed):
        return False
    wanted = set(allowed)
    try:
        block = config_block(data)
        registered = read_sources(block)
        # 旧名が登録に無ければ、実在するかを見るまで決められない。
        old_name = OLD_TEAMS_SOURCE in wanted and OLD_TEAMS_SOURCE not in registered
        if not old_name and not wanted.isdisjoint(registered):
            return False
        if known is None:
            places = read_roots(hub)
            items = read_places(places, sources=registered,
                                all_private_declared=sources_state(block) == "empty")[0] if places else []
            known = item_sources(items)
    except (OSError, ValueError, TypeError, RecursionError):
        return False
    names = known | set(registered)
    if old_name and OLD_TEAMS_SOURCE not in names and not TEAMS_SOURCES.isdisjoint(names):
        return True
    return bool(names) and wanted.isdisjoint(names)


def today_sources_doctor_line(hub: Path, *, known: set[str] | None = None) -> str | None:
    """不一致なら 1 行。取得元の名前は出さない。合否には数えない。"""
    if today_sources_unmatched(hub, known=known):
        return ("警告 「今日」の取得元が、共有区分の登録および実在する取得元と一致しません。"
                "投稿が「今日」に載らないことがあります。today_pilot.sources を集約の source 名に合わせてください"
                "（追加しても共有の許可にはなりません）")
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="goalie posts", description="集約マークダウンの投稿を一覧・検査する（読むだけ）")
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("list", help="共有投稿を JSON で表示")
    listing.add_argument("--include-private", action="store_true", help="非共有投稿も本文を含めて表示")
    check = commands.add_parser("check", help="設定や集約マークダウンの警告を一覧する")
    display = check.add_mutually_exclusive_group()
    display.add_argument("--all-warnings", action="store_true", help="版台帳との同一版競合と古い版も省略せず表示する")
    display.add_argument("--summary", action="store_true", help="警告を種別と件数だけ表示する（投稿・ファイルの詳細は出さない）")
    display.add_argument("--refresh-cache", action="store_true", help="このハブの読取キャッシュだけを再作成する（版台帳は更新しない）")
    check.add_argument("--reconcile-source", help="外で再生成した取得元の同一版競合の再受理候補を確認する（既定は確認のみ）")
    check.add_argument("--reconcile-scope", help="再受理を指定 scope に限定する")
    check.add_argument("--reconcile-older", action="store_true", help="外で再生成した現在の古い版も確認候補に含める（最高到達版は維持）")
    check.add_argument("--reconcile-deletion", action="store_true", help="例外: 削除状態の変更も再受理候補に含める（--reconcile-older 必須）")
    check.add_argument("--confirm-reconcile", help="再受理候補の確認番号を指定して適用する")
    check.add_argument("--release-meetings", action="store_true",
                       help="会議を共有にする設定の前に非共有と記録した会議の投稿を、共有に戻す候補を確認する（既定は確認のみ）")
    check.add_argument("--release-source", help="指定した取得元の、以前に非共有と記録した投稿を共有に戻す候補を確認する（既定は確認のみ）")
    check.add_argument("--release-scope", help="共有に戻す候補を指定 scope に限定する（--release-source と併用）")
    check.add_argument("--confirm-release", help="共有に戻す候補の確認番号を指定して適用する")
    for command in (listing, check):
        command.add_argument("--dir", required=True, help="ハブのフォルダ")
    args = parser.parse_args(argv)
    try:
        if args.command == "check" and (args.release_meetings or args.release_source is not None
                                        or args.release_scope is not None or args.confirm_release is not None):
            if args.release_meetings == (args.release_source is not None):
                parser.error("--release-meetings か --release-source のどちらか一方を指定してください")
            if args.release_scope is not None and args.release_source is None:
                parser.error("--release-scope は --release-source と一緒に指定してください")
            if (args.refresh_cache or args.summary or args.reconcile_source is not None
                    or args.reconcile_scope is not None or args.confirm_reconcile is not None
                    or args.reconcile_older or args.reconcile_deletion):
                parser.error("共有に戻す操作は再受理・--summary・--refresh-cache と併用できません")
            return release_posts(Path(args.dir), args.confirm_release, source=args.release_source,
                                 scope=args.release_scope)
        if args.command == "check" and (args.reconcile_source is not None or args.reconcile_scope is not None
                                        or args.confirm_reconcile is not None or args.reconcile_older or args.reconcile_deletion):
            if args.refresh_cache:
                parser.error("--refresh-cache は再受理のオプションと併用できません")
            if not args.reconcile_source:
                parser.error("--reconcile-source が必要です")
            return reconcile_versions(Path(args.dir), args.reconcile_source, args.reconcile_scope,
                                      args.confirm_reconcile, include_older=args.reconcile_older,
                                      include_deletion=args.reconcile_deletion)
        if args.command == "check" and args.refresh_cache:
            return refresh_cache(Path(args.dir))
        settings = _read_settings(Path(args.dir))
        legacy = isinstance(settings, dict) and "intake" in settings
        if legacy:
            print("旧設定 intake が未移行です。goalie system setup を再実行してください。",
                  file=sys.stderr if args.command == "list" else sys.stdout)
        items, warnings = load(Path(args.dir))
        if args.command == "list":
            if not args.include_private:
                items = [item for item in items if item["visibility"] == "public"]
            print(json.dumps(items, ensure_ascii=False, indent=2))
            report_warnings(warnings)
            return 0
        # 台帳との同一版競合や古い版が多数あっても、現在の集約の異常を埋もれさせない。
        shown = warnings
        if warnings or args.summary:
            detail = ""
            if warnings and args.summary:
                detail = f"（{warning_counts(warnings)}）"
                if breakdown := _field_breakdown(warnings):
                    detail += f" 必須項目不足の内訳: {breakdown}"
            print(f"集約マークダウンの警告: {len(warnings)} 件{detail}")
        if args.summary:
            shown = []
        elif not args.all_warnings:
            omitted = set()
            for label, group in (
                ("同じ版の内容が競合しています（前回受理した版台帳との比較）",
                 [w for w in warnings if w["kind"] == "conflict" and not w.get("other_path")]),
                ("古い版を無視しました", [w for w in warnings if w["kind"] == "stale"]),
            ):
                if len(group) > 10:
                    print(f"{label}: {len(group)} 件（詳細は --all-warnings）")
                    omitted.update(id(w) for w in group[3:])
            shown = [w for w in warnings if id(w) not in omitted]
        for warning in shown:
            print(warning["warning_id"], describe_warning(warning))
        unknown = read_config(Path(args.dir)).keys() - CONFIG_KEYS
        for key in sorted(unknown):
            print(f"goalie.json の posts に未知のキーがあります: {key!r}")
        # 警告だけを確認したいときは二度目の全ファイル走査も行わない。
        if args.summary:
            return 1 if legacy or warnings or unknown else 0
        # 棚卸しは集計だけ。書式の揺れでは終了コードを変えない（警告・未知の設定キーは従来どおり 1）。
        try:
            report = inventory(Path(args.dir))
        except (OSError, ValueError, TypeError, RecursionError) as exc:
            print(f"棚卸し: 走査できません（{type(exc).__name__}）")
        else:
            for line in inventory_lines(report) if report is not None else ():
                print(line)
        return 1 if legacy or warnings or unknown else 0
    except (OSError, ValueError) as exc:
        print(f"posts {args.command}: {exc}", file=sys.stderr)
        return 1
