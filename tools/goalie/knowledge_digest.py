"""集約マークダウンから話題（トピック）を見つけ、Obsidian の Wiki（既定 llm-wiki）のまとめを少しずつ更新する。

設計: docs/plans/2026-12-25-goalie-knowledge-intake-design.md の「ナレッジのまとめ（llm-wiki）」

- 独立した段・DAG・定期ジョブは持たない。バッチの event_triage 段（既定 15 分ごと）の 2 つ目のコマンドとして、
  振り分けと同じ回に動く（stages.slow_stages）。振り分けの成否には依存せず、振り分けの台帳も必須ではない。
- 入力は post_store.load_with_private_ids（集約マークダウンの読み手）。過去分も含め全投稿が対象。goalie は集約マークダウンに書き戻さない。
  区分は出来事一覧と同じ正本（両方の置き場所と過去の版のうち最も厳しい区分）だけを使い、まとめ用に別の判定は持たない。
- 処理済みは台帳（.goalie/knowledge-digest.json）に投稿の同一性（visibility|source:scope:id）→ 版（content_hash）で残し、
  次の回は続きから。版が変わった投稿は再処理、deleted: true の投稿はまとめの出典から外して削除印を残す。
- 1 回に扱うトピック数と投稿数に上限がある。トピックの枠の半分は新しい順（学習の補助点が同じなら新しさ順）、
  残りは最も古い未処理を含む順に配るので、過去分が永遠に後回しにならない。投稿数の枠も選んだトピックに均等に配る。
  ただし削除と非共有への切り替えによる「まとめから外す」処理は、共有側に残さないため上限を待たずに行う。
- トピックの同一性は決定的なキー（区分＋source＋scope＋正規化した語または場所）。スレッド（無ければ投稿）単位で一度
  決めたトピックは台帳に残し、続報も同じトピックに束ねる。同じ区分・取得元・範囲で最低 min_units のスレッドに出る語だけを
  新しいトピックにする（足切り）。
- 学習（learning.py）はトピックの処理順の補助にだけ使う。台帳が無い・無効・空なら決定的な順だけで動く。
  表示順・レベル・降格には一切使わない（shadow → 監査 → 採用の不変条件は出来事一覧側のまま）。
- 共有と非共有は別トピックにする（キーに区分を含める）。非共有のまとめは Wiki の private/ の下だけに書き、
  Git の除外を確かめられないときは書かない。共有側のファイルには非共有の本文・題・投稿 ID を出さない。
- まとめの本文は決定的な骨格（見出し・要点・時系列と出典）。モデルは新しく呼ばない。出来事一覧の振り分け
  （event_triage）が既に Copilot で作った要約があれば、同じ区分の範囲で「要約（出来事一覧より）」として載せる。
- 生成節は区切り（%% goalie:begin %% 〜 %% goalie:end %%）の間だけを差し替え、外側の手書きと、goalie が持たない
  frontmatter の項目は残す。前回生成した節とノート全文のハッシュを台帳に持ち、生成節が変わっていたら（手書き）更新を
  保留する。書き込み直前にもファイルを読み直し、確認の後に変わっていたら保留する。goalie が作っていない同名ファイルや
  区切りの消えたファイルは通常更新しない。
- 共有範囲が縮むとき（削除・非共有への切り替え）は保留より優先する。題・ファイル名を残った公開出典から導き直し、
  原本は手書きの有無によらず非共有の退避先（Wiki の private/digest/、使えなければハブの
  .goalie/digest-backup/）に確保する。新しい共有ノートは残った公開出典だけから作り、区切りの外の手書きや
  独自の frontmatter は出典不明なので公開側に継承しない（退避先に残る）。どこにも確保できない間は共有側を
  消さずに保留する（手書きを失わない）。
- 生成を止めていても撤回（retract）は止めない。新規トピックや新規投稿は取り込まず、共有範囲の縮小と、台帳と
  実体がずれた共有ノートの照合だけを行う。
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import hashlib
import json
import re
import sqlite3
import sys
import unicodedata
from pathlib import Path

import event_switch
import posts as post_store
import layout
import runner

LEDGER = Path(".goalie/knowledge-digest.json")
LOCK = Path(".goalie/knowledge-digest.lock")
BACKUP = Path(".goalie/digest-backup")   # Wiki の private/ を使えないときの原本の退避先（ハブ側・非共有）
CONFIG = Path(".goalie/config/goalie.json")
DEFAULT_WIKI_DIR = "llm-wiki"
FOLDER = "digest"               # Wiki の中のまとめの置き場所（非共有は private/digest）
VERSION = 2
NOTE_FORMAT = 2                 # ノートの frontmatter の書式。上げると既存のまとめを 1 度だけ書き直す
MAX_REFORMAT = 50               # 1 回に書式だけ書き直すまとめの数
MAX_SUMMARY = 80                # wiki-use のページの決まり（summary は 1 文・80 字以内）
TITLE_SUFFIX = "（投稿のまとめ）"  # 人が書いた同じ題のページと、検索・題の指定で混ざらないようにする
STALE_HOURS = 24                # まとめがこの時間動いていなければ警告する
MAX_TOPICS = 5                  # 1 回に更新するトピック数
MAX_POSTS = 100                 # 1 回に取り込む投稿数（削除・非共有への切り替えで外す分は数えない）
MIN_UNITS = 3                   # 新しいトピックにする語が出てくるスレッド（無ければ投稿）の最低数
MAX_TIMELINE = 200              # 時系列に書く投稿の数（新しい方から）
MAX_POINTS = 3                  # 要点に抜き出す文の数
MAX_SUMMARIES = 5               # 出来事一覧の要約を載せる数
EXCERPT = 80
LIMITS = {"max_topics": (MAX_TOPICS, 1, 50), "max_posts": (MAX_POSTS, 1, 1000), "min_units": (MIN_UNITS, 1, 50)}
EXIT_OK, EXIT_ERROR, EXIT_LOCKED = 0, 1, 3
BEGIN = "%% goalie:begin — この区切りの間は goalie が書き換えます。手書きは区切りの外に書いてください %%"
END = "%% goalie:end %%"
OWN_KEYS = ("kind", "generated_by", "topic", "visibility", "updated_at", "source_ids", "sources", "deleted_sources",
            "keywords", "summary")
# 話題の語にしない、会話によく出る語（tool_directives の STOP_WORDS に足す）
STOP = set("""
本日 今日 明日 昨日 今週 来週 先週 以下 上記 下記 資料 連絡 共有 報告 質問 相談 件名 宛先 添付 返信 予定 参加
お願い 承知 了解 ありがとう よろしく re fw fwd https http www com
""".split())
URL = re.compile(r"https?://\S+|[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


class NotOurs(ValueError):
    """goalie が書いたまとめではない、または区切りが消えている。書き換えない。"""


class Held(Exception):
    """手書きを失うおそれがあるので書き換えを保留する。台帳はそのトピック分を進めない。"""


def _now() -> dt.datetime:
    return dt.datetime.now().astimezone()


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- 設定と書き先

def settings(hub: Path) -> dict:
    """goalie.json の knowledge_digest。enabled は event_switch の実効状態（段の選択と同じ判定）。

    enabled が未指定なら振り分け（一覧が ON で event_triage が有効）に追随し、true なら一覧が止まっていても
    独立して動き、false なら止める。書き先は Wiki の digest/ と private/digest/ だけで、ほかのページや
    集約マークダウンには触れない。型が不正な項目は既定値に倒す（event_levels と同じ）。"""
    try:
        data = json.loads(layout.at(Path(hub), CONFIG).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError) as exc:
        raise ValueError(f"{CONFIG} を読めません ({type(exc).__name__})") from exc
    raw = data.get("knowledge_digest") if isinstance(data, dict) else None
    raw = raw if isinstance(raw, dict) else {}
    out = {"enabled": event_switch.effective(Path(hub), data if isinstance(data, dict) else {})["digest"]}
    for key, (default, low, high) in LIMITS.items():
        value = raw.get(key)
        out[key] = value if type(value) is int and low <= value <= high else default
    # 横断は利用者が明示した区分と投稿 ID の完全一致に限定。重複指定は曖昧なので使わない。
    cross = {}
    rules = raw.get("cross_topics", [])
    if isinstance(rules, list):
        for rule in rules:
            if not isinstance(rule, dict) or rule.get("visibility") not in ("public", "private"):
                continue
            alias, ids = rule.get("alias"), rule.get("ids")
            if not isinstance(alias, str) or not alias.strip() or not isinstance(ids, list):
                continue
            for ident in ids:
                if isinstance(ident, str):
                    pair = (rule["visibility"], ident)
                    cross[pair] = alias.strip() if pair not in cross else None
    out["cross"] = cross
    return out


def wiki_paths(hub: Path) -> tuple[Path, Path] | None:
    """obsidian.json の vault ＋ wiki_dir（既定 llm-wiki）。Obsidian を使っていなければ None。"""
    path = layout.place(Path(hub), "obsidian.json")
    if not path.is_file() or path.is_symlink():
        return None
    config = runner.read_export_json(path)
    vault = config.get("vault")
    if not isinstance(vault, str) or not Path(vault).is_absolute() or not Path(vault).is_dir():
        return None
    folder = config.get("wiki_dir") or DEFAULT_WIKI_DIR
    relative = Path(folder) if isinstance(folder, str) else Path("..")
    if not relative.parts or relative.anchor or ".." in relative.parts:
        raise ValueError("obsidian.json の wiki_dir には vault 内の相対フォルダを指定してください")
    base = Path(vault).resolve()
    wiki = base / relative
    _no_links(base, wiki)
    return base, wiki


def _no_links(base: Path, path: Path) -> None:
    current = base
    for part in path.relative_to(base).parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"Wiki の書き込み先にリンクは使えません ({current})")


# ---------------------------------------------------------------- 台帳

def load_ledger(hub: Path) -> dict:
    path = layout.at(Path(hub), LEDGER)
    try:
        data = runner.read_export_json(path)
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path} を読めません ({type(exc).__name__})") from exc
    if not isinstance(data, dict) or data.get("version", VERSION) != VERSION:
        raise ValueError(f"{path} の形式が不正です")
    posts, topics, units = (data.get(key, {}) for key in ("posts", "topics", "units"))
    if not all(isinstance(table, dict) for table in (posts, topics, units)):
        raise ValueError(f"{path} の形式が不正です")
    for ident, row in posts.items():
        if (not isinstance(row, dict) or not all(isinstance(row.get(k, ""), str) for k in ("hash", "topic", "posted_at"))
                or row.get("visibility") not in post_store.VISIBILITIES or type(row.get("deleted", False)) is not bool):
            raise ValueError(f"{path} の投稿の記録が不正です")
        prefix = row["visibility"] + "|"
        if not ident.startswith(prefix) or (row.get("topic") and not row["topic"].startswith(prefix)):
            raise ValueError("投稿とまとめの区分が一致しません")
    for key, row in topics.items():
        if (not isinstance(row, dict) or row.get("visibility") not in post_store.VISIBILITIES
                or not all(isinstance(row.get(k), str) for k in ("label", "file"))
                or not all(isinstance(row.get(k, ""), str) for k in ("block_hash", "note_hash"))
                or type(row.get("format", 0)) is not int
                or not all(isinstance(row.get(k, []), list) and all(isinstance(i, str) for i in row.get(k, []))
                           for k in ("posts", "deleted"))):
            raise ValueError(f"{path} のトピックの記録が不正です")
        folder = Path("private/digest" if row["visibility"] == "private" else "digest")
        if Path(row["file"]).parent != folder or key.split("|", 1)[0] != row["visibility"]:
            raise ValueError("まとめの保存先と区分が一致しません")
        if any(not ident.startswith(row["visibility"] + "|") for ident in row.get("posts", [])):
            raise ValueError("まとめと出典の区分が一致しません")
    if not all(isinstance(value, str) and value.startswith(unit.split("|", 1)[0] + "|")
               for unit, value in units.items()):
        raise ValueError(f"{path} の束ねの記録が不正です")
    out = {"version": VERSION, "posts": posts, "topics": topics, "units": units,
           "backlog_next": data.get("backlog_next") is True}
    # 未処理の投稿数（新規・変更でまとめに入れる分）と話題待ちの投稿数の控え（見えるようにするための作り直せる値）。
    # 形が違えば不明として外す（台帳全体は不正にしない）。話題待ちを持たない旧形式は 0 件として読む。
    backlog = data.get("backlog")
    if (isinstance(backlog, dict) and set(backlog) in ({"posts", "at"}, {"posts", "waiting", "at"})
            and all(type(backlog.get(k, 0)) is int and backlog.get(k, 0) >= 0 for k in ("posts", "waiting"))
            and isinstance(backlog["at"], str)):
        out["backlog"] = {"waiting": 0, **backlog}
    return out


def save_ledger(hub: Path, ledger: dict) -> None:
    text = json.dumps(ledger, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    path = layout.at(Path(hub), LEDGER)
    if not path.exists() or path.read_text(encoding="utf-8") != text:
        post_store._atomic_write(path, text.encode("utf-8"))


# ---------------------------------------------------------------- 束ね（モデルなし）

def unit_of(item: dict) -> str:
    """トピックを決める単位。区分＋スレッド（無ければ投稿）。区分が変われば別の単位になる。"""
    if item.get("thread_id"):
        unit = "thread:" + post_store.scoped_key(item["source"], item["scope"], item["thread_id"])
    else:
        unit = "post:" + item["identity"]
    return f"{item['visibility']}|{unit}"


def normalize(word: str) -> str:
    return unicodedata.normalize("NFKC", word).casefold().strip()


def keywords(text: str) -> list[str]:
    """本文と題から話題の語（多い順）。語の取り出しは tool_directives.derived_keywords を使う。"""
    import tool_directives
    out = []
    for word in tool_directives.derived_keywords(URL.sub(" ", text)):
        word = normalize(word)
        if word and word not in STOP and word not in out and not word.isdigit():
            out.append(word)
    return out


def unit_words(hub: Path | None, texts: dict[str, str]) -> dict[str, list[str]]:
    """単位ごとの話題の語。本文が前の回と同じ単位は、控えた語を使う（全投稿から抜き出し直すのが最も重いため）。

    控えは posts の読み取り結果と同じファイル（この PC だけの場所）に置き、本文のハッシュで引く。今回使わなかった
    語（消えた・変わった投稿の分）は消す。語の抜き出し方が変わったら全部作り直す。控えを使えなければ毎回抜き出す。"""
    import tool_directives
    keys = {unit: hashlib.sha256(text.encode("utf-8", "surrogatepass")).digest() for unit, text in texts.items()}
    path = post_store._cache_path(hub) if hub else None
    saved: dict[bytes, list[str]] = {}
    current = False
    stamp = ""
    try:
        stamp = _sha("".join(Path(module).read_text(encoding="utf-8") for module in (__file__, tool_directives.__file__)))
        if path and path.is_file():
            connection = post_store.connect_cache(path)
            try:
                if connection.execute("SELECT stamp FROM words_meta").fetchone() == (stamp,):
                    # JSON として読めても、壊れた控えの型は語の集計に渡さない。
                    # 特に撤回処理まで失敗すると、非共有化した投稿が共有側に残る。
                    for key, data in connection.execute("SELECT key, data FROM words"):
                        words = json.loads(data)
                        if (not isinstance(key, bytes) or len(key) != 32
                                or not isinstance(words, list)
                                or not all(isinstance(word, str) for word in words)):
                            raise ValueError("話題の語の控えが不正です")
                        saved[key] = words
                    current = True
            finally:
                connection.close()
    except (OSError, ValueError, TypeError, RecursionError, sqlite3.Error):
        saved, current = {}, False
    found = {key: saved[key] for key in keys.values() if key in saved}
    fresh = {}
    for unit, key in keys.items():
        if key not in found:
            found[key] = fresh[key] = keywords(texts[unit])
    gone = saved.keys() - found.keys()
    if stamp and path and path.is_file() and (fresh or gone or not current):
        try:
            connection = post_store.connect_cache(path)
            try:
                with connection:
                    connection.execute("CREATE TABLE IF NOT EXISTS words_meta (stamp TEXT)")
                    connection.execute("CREATE TABLE IF NOT EXISTS words (key BLOB PRIMARY KEY, data TEXT)")
                    if not current:
                        connection.execute("DELETE FROM words")
                        connection.execute("DELETE FROM words_meta")
                        connection.execute("INSERT INTO words_meta VALUES (?)", (stamp,))
                    connection.executemany("DELETE FROM words WHERE key = ?", [(key,) for key in gone])
                    connection.executemany("INSERT OR REPLACE INTO words VALUES (?, ?)",
                                           [(key, json.dumps(words)) for key, words in fresh.items()])
            finally:
                connection.close()
        except (OSError, sqlite3.Error):
            pass   # 次の回に控える
    return {unit: found[key] for unit, key in keys.items()}


def namespace(item: dict) -> str:
    scope = post_store.scoped_key(item["source"], item["scope"], "")[:-1].replace("|", "%7C")
    return f"{item['visibility']}|{scope}"


def topic_label(key: str) -> str:
    kind, _, value = key.split("|", 2)[2].partition(":")
    return value if kind in ("kw", "cross") else f"場所 {value}"


def topic_file(key: str, ledger: dict, label: str | None = None, salt: str | None = None) -> str:
    """Wiki からの相対パス。共有は digest/、非共有は private/digest/。名前が重なれば短いハッシュを足す。

    題を導き直したときは label と salt（残った公開出典の ID）を渡す。キーには外した出典の語が入っていることが
    あるので、そのときはキーのハッシュをファイル名に使わない。"""
    visibility = key.split("|", 1)[0]
    label = topic_label(key) if label is None else label
    salt = key if salt is None else salt
    name = re.sub(r"[^\w\-]+", "-", label).strip("-")[:60] or "topic"
    if name != label:
        name += "-" + _sha(salt)[:6]
    folder = (Path("private") if visibility == "private" else Path()) / FOLDER
    taken = {row["file"].casefold() for other, row in ledger["topics"].items() if other != key}
    path = (folder / f"{name}.md").as_posix()
    if path.casefold() in taken:
        path = (folder / f"{name}-{_sha(salt)[:6]}.md").as_posix()
    return path


GENERIC_LABEL = "話題"


def relabel(ledger: dict, key: str, by_id: dict, taken) -> bool:
    """共有範囲が縮んだあと、題とファイル名を残った公開出典から導き直す。変えたら True。

    題が残った公開出典に裏付けられない（外した出典にしか無い語・場所）なら、残った出典で多い語、無ければ汎用名にする。
    明示の横断（cross_topics の別名）は利用者が決めた名前なので変えない。台帳のキーは非共有の台帳の中だけなので変えない。
    taken(path, label) は、その名前が使えない（自分の前回の書き込みでないファイルがある）かどうか。"""
    topic = ledger["topics"][key]
    kind, _, value = key.split("|", 2)[2].partition(":")
    if topic["visibility"] != "public" or not topic["posts"] or kind == "cross":
        return False
    present = [by_id[i] for i in topic["posts"]
               if i in by_id and by_id[i]["visibility"] == "public" and not by_id[i]["deleted"]]
    label = topic["label"]
    if kind == "kw":
        supported = any(normalize(label) in normalize(item["title"] + "\n" + item["body"]) for item in present)
    else:
        supported = any(normalize(item.get("channel", "")) == value for item in present)
    if supported:
        return False
    words = collections.Counter(word for item in present for word in keywords(item["title"] + "\n" + item["body"]))
    words.pop(normalize(label), None)
    choice = min(words, key=lambda word: (-words[word], word)) if words else GENERIC_LABEL
    salt = ",".join(sorted(topic["posts"]))
    path = topic_file(key, ledger, label=choice, salt=salt)
    if taken(path, choice):
        stem = path[:-len(".md")]
        path = f"{stem}-{_sha(salt + path)[:6]}.md"
    topic["label"], topic["file"] = choice, path
    return True


def choose_topic(words: list[str], space: str, channel: str, known: set[str], df: dict, cf: dict,
                 min_units: int) -> str | None:
    """新しい単位のトピック。1) 既にあるトピックの語 2) 同じ区分・取得元・範囲で min_units 以上の単位に出る語（多い方）
    3) 同じ区分・取得元・範囲で min_units 以上の単位がある場所。どれも無ければ None（次の回にまた見る）。"""
    for word in words:
        key = f"{space}|kw:{word}"
        if key in known:
            return key
    counts = df.get(space, {})
    strong = [word for word in words if counts.get(word, 0) >= min_units]
    if strong:
        best = max(strong, key=lambda word: (counts[word], -words.index(word)))
        return f"{space}|kw:{best}"
    channel = normalize(channel)
    if channel and cf.get(space, {}).get(channel, 0) >= min_units:
        return f"{space}|ch:{channel}"
    return None


def _moment(item: dict) -> float:
    try:
        return dt.datetime.fromisoformat(item["posted_at"].replace("Z", "+00:00")).timestamp()
    except (KeyError, ValueError, OverflowError, OSError):
        return 0.0


# ---------------------------------------------------------------- 学習（処理順の補助だけ）

def priorities(hub: Path, groups: dict[str, list[dict]], now: dt.datetime) -> dict[str, float]:
    """トピックごとの学習の補助点（-1〜1）。高いほど本人が L3・L4 にしてきた取得元・場所・送信者。
    学習が無効・台帳なし・空なら {}（全トピック 0 点。決定的な順だけで動く）。表示やレベルには使わない。"""
    try:
        return _learning_priorities(hub, groups, now)
    except Exception as exc:
        print(f"knowledge digest: 学習の補助点を使えません ({type(exc).__name__})", file=sys.stderr)
        return {}


def _learning_priorities(hub: Path, groups: dict, now: dt.datetime) -> dict[str, float]:
    import event_list as fe
    import event_levels as fl
    import learning
    if not learning.enabled(hub, "triage"):
        return {}
    rows = learning.load(hub, now)
    if not rows:
        return {}
    me = fe.config_me(hub)
    tables: dict[str, dict] = {}
    out = {}
    for key, entries in groups.items():
        items = [entry for entry in entries if not entry.get("deleted")]
        if not items:
            continue
        first = items[0]
        scope = fe.learning_scope(first["source"], first.get("channel", ""), first["visibility"])
        if scope not in tables:
            tables[scope] = learning.aggregate(rows, "triage", now, scope=scope)
        feats = fl.features(source=first["source"], channel=first.get("channel", ""),
                            authors=[item["author"] for item in items], me=me, kws=[], group="")
        high = max(learning.score(tables[scope], f"L{n}", feats)[0] for n in (3, 4))
        low = max(learning.score(tables[scope], f"L{n}", feats)[0] for n in (0, 1))
        out[key] = round(high - low, 1)
    return out


def pick_topics(groups: dict[str, list[dict]], bonus: dict[str, float], limit: int, backlog_first: bool) -> list[str]:
    """枠の半分（切り上げ）は新しい順（学習の補助点が先、同点は最新の投稿が新しい方）、残りは最も古い未処理を含む順。"""
    latest = {key: max(_moment(entry) for entry in entries) for key, entries in groups.items()}
    oldest = {key: min(_moment(entry) for entry in entries) for key, entries in groups.items()}
    fresh = sorted(groups, key=lambda key: (-bonus.get(key, 0.0), -latest[key], key))
    backlog = sorted(groups, key=lambda key: (oldest[key], key))
    if limit == 1:
        # 保存に失敗したら同じ順で次の候補を試す。
        return backlog if backlog_first else fresh
    chosen: list[str] = []
    for order, room in ((fresh, (limit + 1) // 2), (backlog, limit), (fresh, limit)):
        for key in order:
            if len(chosen) >= room:
                break
            if key not in chosen:
                chosen.append(key)
    return chosen


def share_posts(chosen: list[str], groups: dict[str, list[dict]], budget: int) -> dict[str, list[dict]]:
    """投稿の枠を選んだトピックに均等に配り、余りを順に配る。各トピックの中は古い投稿から。"""
    queues = {key: sorted(groups[key], key=lambda e: (_moment(e), e["identity"])) for key in chosen}
    taken = {key: [] for key in chosen}
    quota = max(1, budget // max(1, len(chosen)))
    left = budget
    for rounds in (quota, budget):
        for key in chosen:
            while left > 0 and queues[key] and len(taken[key]) < rounds:
                taken[key].append(queues[key].pop(0))
                left -= 1
    return {key: rows for key, rows in taken.items() if rows}


# ---------------------------------------------------------------- まとめのノート

def event_summaries(hub: Path, by_id: dict) -> dict[str, tuple[str, str, str, frozenset[str]]]:
    """出来事一覧の振り分けが既に作った要約（同一性 → (出来事, 要約, 区分, 出典集合)）。出来事一覧を使っていなければ {}。"""
    try:
        import event_list as fe
        import event_triage
        events = fe.load(hub)["events"]
        judged = event_triage.judged(hub)
    except (OSError, ValueError, layout.Migrating):
        return {}
    out = {}
    for event_id, event in events.items():
        verdict = judged.get(event_id)
        if not verdict or not verdict.get("summary") or verdict.get("pin") != fe.pin(event, by_id):
            continue
        ids = event["identities"]
        if any(i not in by_id or by_id[i]["deleted"] or by_id[i]["visibility"] != verdict.get("visibility")
               for i in ids):
            continue
        summary = (event_id, verdict["summary"], verdict["visibility"], frozenset(ids))
        for identity in ids:
            out[identity] = summary
    return out


def _clean(text: str) -> str:
    return re.sub(r"%{2,}", "%", text).replace("\n", " ").strip()


def _date(value: str) -> str:
    try:
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d %H:%M")
    except (ValueError, OverflowError, OSError):
        return value[:16]


def points(word: str, items: list[dict]) -> list[str]:
    """話題の語を含む文を新しい投稿から抜き出す（モデルなし）。"""
    import event_list as fe
    out = []
    for item in sorted(items, key=lambda i: (-_moment(i), i["identity"])):
        for sentence in re.split(r"(?<=[。！？!?])|\n", item.get("body", "")):
            text = _clean(fe.excerpt(sentence, 100))
            if text and word in normalize(text) and text not in out:
                out.append(text)
            if len(out) >= MAX_POINTS:
                return out
    return out


def summary_of(label: str, items: list[dict]) -> str:
    """検索結果に出す 1 文。話題の語を含む新しい文、無ければ話題名（モデルなし）。"""
    import event_list as fe
    found = points(label, items)
    return fe.excerpt(found[0] if found else f"{_clean(label)} のまとめ", MAX_SUMMARY)


def source_ref(vault: Path, item: dict) -> str:
    path = Path(item["path"]).resolve()
    if path.is_relative_to(vault):
        target = path.relative_to(vault).with_suffix("").as_posix()
        if not re.search(r"[#^|\[\]\r\n]", target):
            return f"[[{target}|{path.stem}]]"
    return "`" + path.as_posix().replace("`", "&#96;") + "`"


def render_block(key: str, topic: dict, by_id: dict[str, dict], ledger: dict, summaries: dict) -> str:
    """生成節（区切りを含む）。決定的な骨格: 見出し・要点・要約（あれば）・時系列と出典。"""
    import event_list as fe
    visibility = topic["visibility"]
    present = [by_id[i] for i in topic["posts"] if i in by_id]
    absent = [i for i in topic["posts"] if i not in by_id]
    label = topic["label"]
    lines = [BEGIN, f"# {_clean(label)}", "", "## 要点"]
    if present:
        times = sorted(_moment(item) for item in present)
        span = [dt.datetime.fromtimestamp(t).astimezone().strftime("%Y-%m-%d") for t in (times[0], times[-1])]
        authors = list(dict.fromkeys(fe.post_of(item)["author"] for item in sorted(present, key=_moment)))
        lines.append(f"- 投稿 {len(present)} 件（{span[0]}〜{span[1]}）、書き手 {len(authors)} 人: "
                     + "・".join(_clean(name) for name in authors[:5]) + ("ほか" if len(authors) > 5 else ""))
        words = collections.Counter(word for item in present for word in keywords(item["title"] + "\n" + item["body"]))
        common = [word for word, _ in sorted(words.items(), key=lambda p: (-p[1], p[0]))[:6]]
        if common:
            lines.append("- よく出る語: " + "・".join(_clean(word) for word in common))
        if key.split("|", 2)[2].startswith("kw:"):
            lines += [f"- {text}" for text in points(label, present)]
    else:
        lines.append("- 集約に残っている投稿はありません")
    if absent:
        lines.append(f"- 集約に見当たらないか更新待ちの投稿 {len(absent)} 件（出典には残しています）")
    seen, notes = set(), []
    for item in sorted(present, key=lambda i: (-_moment(i), i["identity"])):
        found = summaries.get(item["identity"])
        if not found or found[0] in seen or found[2] != visibility or not found[3].issubset(by_id):
            continue
        seen.add(found[0])
        notes.append(f"- {_clean(found[1])}")
        if len(notes) >= MAX_SUMMARIES:
            break
    if notes:
        lines += ["", "## 要約（出来事一覧より）", *notes]
    lines += ["", "## 時系列と出典"]
    ordered = sorted(present, key=lambda i: (_moment(i), i["identity"]))
    if len(ordered) > MAX_TIMELINE:
        lines.append(f"- （古い {len(ordered) - MAX_TIMELINE} 件は省略。出典の ID は frontmatter の source_ids にあります）")
        ordered = ordered[-MAX_TIMELINE:]
    for item in ordered:
        post = fe.post_of(item)
        title = _clean(fe.excerpt(item.get("title", ""), 40))
        text = _clean(fe.excerpt(item.get("body", ""), EXCERPT))
        link = f" [元の投稿](<{item['url']}>)" if re.match(r"https?://[^\s<>]+$", item.get("url", "")) else ""
        lines.append(f"- {_date(item['posted_at'])} {_clean(post['author']) or '（書き手不明）'}「{title}」— {text}{link}"
                     f" `{item['external_id']}` {item['ref']}")
    for ident in absent:
        lines.append(f"- {_date(ledger['posts'].get(ident, {}).get('posted_at', ''))} （集約に見当たらないか更新待ちです）"
                     f" `{ident.rsplit(':', 1)[-1]}`")
    if topic.get("deleted"):
        lines.append(f"- 削除された投稿 {len(topic['deleted'])} 件は出典から外しました")
    lines.append(END)
    return "\n".join(lines)


def render_front(key: str, topic: dict, ledger: dict, stamp: str, by_id: dict) -> list[str]:
    q = lambda value: json.dumps(value, ensure_ascii=False)
    label = topic["label"]
    words = collections.Counter(word for i in topic["posts"] if i in by_id
                                for word in keywords(by_id[i]["title"] + "\n" + by_id[i]["body"]))
    common = sorted(words, key=lambda w: (-words[w], w))[:6]
    # 派生物の共通出典ID欄（区分の接頭辞を外した投稿の同一性）。トピックのキーに区分を含めるので、共有の
    # まとめには共有の投稿だけが載り、非共有の投稿 ID は private/digest の側にしか書かれない。
    import derivatives
    source_ids = derivatives.stamp_ids("digest", [ident.split("|", 1)[1] for ident in topic["posts"]])
    present = [by_id[i] for i in topic["posts"] if i in by_id]
    # sources は wiki-use が読める文字列の一覧にする（入れ子で書くと、検索がノートごと読み飛ばす）。
    # 投稿の ID は source_ids、版は台帳にある。
    refs = list(dict.fromkeys(item["ref"] for item in present))
    # 投稿がすべてページに再編された話題は kind を外し、wiki-use の検索から下げる（ノートは残す）。
    lines = [*([] if topic.get("covered") else ["kind: topic"]), f"title: {q(Path(topic['file']).stem + TITLE_SUFFIX)}", f"summary: {q(summary_of(label, present))}",
             f"keywords: {q(common)}", "generated_by: goalie", f"topic: {q(label)}",
             f"visibility: {topic['visibility']}", f"updated_at: {q(stamp)}", f"source_ids: {q(source_ids)}",
             f"sources: {q(refs)}"]
    if topic.get("deleted"):
        lines.append(f"deleted_sources: {len(topic['deleted'])}")
    lines += [f"tags: {q(['goalie/digest', 'goalie/' + topic['visibility']])}", f"aliases: {q([label])}"]
    return lines


def split_front(text: str) -> tuple[list[str], str] | None:
    lines = text.replace("\r\n", "\n").split("\n")
    if not lines or lines[0].strip() != "---":
        return None
    for number, line in enumerate(lines[1:], 1):
        if line.strip() == "---":
            return lines[1:number], "\n".join(lines[number + 1:])
    return None


def kept_front(lines: list[str], own: tuple[str, ...] = OWN_KEYS) -> list[str]:
    """goalie が持たない frontmatter の項目（人が足したタグなど）を、続きの行ごと残す。"""
    out, keep = [], False
    for line in lines:
        if line and not line[0].isspace() and not line.startswith("-"):
            name = line.split(":", 1)[0].strip()
            keep = name not in own
        if keep:
            out.append(line)
    return out


def _ours(meta: list[str]) -> bool:
    return any(re.fullmatch(r"""generated_by:\s*(?:goalie|"goalie"|'goalie')\s*""", line) for line in meta)


def current_block(text: str) -> str | None:
    """ノートの生成節（区切りを含む）。goalie のノートでない・区切りが壊れていれば None。"""
    parts = split_front(text)
    if parts is None or not _ours(parts[0]):
        return None
    body = parts[1]
    start, end = body.find(BEGIN), body.find(END)
    if start < 0 or end < start or body.count(BEGIN) != 1 or body.count(END) != 1:
        return None
    return body[start:end + len(END)]


def compose(existing: str | None, front: list[str], block: str, *, reset: tuple[str, ...] = ()) -> str:
    """新しいノート、または既存ノートの生成節と goalie の frontmatter だけを差し替えた全文。

    reset に挙げた項目（題を導き直したときの title と aliases）は、手書きのリストを残さず goalie の値で書き直す。"""
    if existing is None:
        return "---\n" + "\n".join(front) + "\n---\n" + block + "\n"
    parts = split_front(existing)
    if parts is None or not _ours(parts[0]):
        raise NotOurs("goalie が作ったまとめではないので書き換えません")
    meta, body = parts
    # title・tags・aliases は初回だけ補い、以降は手書きのリストを優先する。
    names = {line.partition(":")[0] for line in meta}
    defaults = names.intersection({"title", "tags", "aliases"}) - set(reset)
    front = [line for line in front if line.partition(":")[0] not in defaults]
    start, end = body.find(BEGIN), body.find(END)
    if start < 0 or end < start or body.count(BEGIN) != 1 or body.count(END) != 1:
        raise NotOurs("生成節の区切りが無いので書き換えません（区切りを戻すか、ファイルを消すと作り直します）")
    body = body[:start] + block + body[end + len(END):]
    return "---\n" + "\n".join(front + kept_front(meta, OWN_KEYS + tuple(reset))) + "\n---\n" + body


def adoptable(text: str | None, label: str, visibility: str, known: set[str]) -> bool:
    """改名先にあるノートが、この話題について前の回に自分が書いたもの（台帳を残す前に止まった）かどうか。

    goalie の生成で区切りが生きており、題と区分が一致し、出典がすべてこの話題の出典であること。"""
    if not text or current_block(text) is None:
        return False
    meta = split_front(text)[0]

    def value(name: str):
        raw = next((line.split(":", 1)[1].strip() for line in meta if line.startswith(name + ":")), None)
        try:
            return json.loads(raw) if raw is not None else None
        except ValueError:
            return raw
    import derivatives
    ids = derivatives.digest_ids(meta)
    return (value("visibility") == visibility and value("topic") == label
            and bool(ids) and {f"{visibility}|{ident}" for ident in ids} <= known)


def note_state(text: str | None, row: dict) -> str:
    """いまのノートと、台帳に残した前回生成時のハッシュとの照合。

    none（ファイルなし）/ clean（前回生成のまま）/ outside（区切りの外だけ手書き）/ edited（生成節が変わった）/
    unknown（ハッシュの記録が無く照合できない）/ damaged（goalie のノートでない・区切りが壊れた・読めない）。"""
    if text is None:
        return "none"
    block = current_block(text)
    if block is None:
        return "damaged"
    if row.get("note_hash") == _sha(text.replace("\r\n", "\n")):
        return "clean"
    if not row.get("block_hash"):
        return "unknown"
    return "outside" if _sha(block) == row["block_hash"] else "edited"


def _rendered_sources(topic: dict, by_id: dict, ledger: dict) -> dict:
    # 同じ話題で上限待ちの編集分を、処理済みの旧版 ID と組み合わせて出力しない。
    return {i: by_id[i] for i in topic["posts"] if i in by_id and not by_id[i]["deleted"]
            and by_id[i]["visibility"] == topic["visibility"]
            and by_id[i]["content_hash"] == ledger["posts"][i]["hash"]}


def fresh_block(key: str, topic: dict, by_id: dict, ledger: dict, summaries: dict) -> str:
    """この回の生成節（区切りを含む）。"""
    return render_block(key, topic, _rendered_sources(topic, by_id, ledger), ledger, summaries)


def render_note(key: str, topic: dict, by_id: dict, ledger: dict, summaries: dict, stamp: str,
                existing: str | None, *, reset: tuple[str, ...] = ()) -> tuple[str, bool]:
    """書く全文と、中身（更新日時を除く）が existing と同じかどうか。"""
    by_id = _rendered_sources(topic, by_id, ledger)
    block = render_block(key, topic, by_id, ledger, summaries)
    if existing is not None and not reset:
        old = split_front(existing)
        previous = next((line.split(":", 1)[1].strip() for line in (old[0] if old else [])
                         if line.startswith("updated_at:")), "")
        try:
            previous = json.loads(previous)
        except ValueError:
            previous = None
        if isinstance(previous, str):
            same = compose(existing, render_front(key, topic, ledger, previous, by_id), block)
            if same.replace("\r\n", "\n") == existing.replace("\r\n", "\n"):
                return existing, True
    return compose(existing, render_front(key, topic, ledger, stamp, by_id), block, reset=reset), False


def _unchanged(path: Path, raw: bytes | None) -> None:
    """確認したときから、ファイルが変わっていないこと（変わっていたら保留）。"""
    now = path.read_bytes() if path.is_file() else None
    if now != raw:
        raise Held("changed")


def write_note(path: Path, text: str, source: Path, raw: bytes | None) -> None:
    """書き込みの直前に元のファイルを読み直し、確認したときと同じなら書く。"""
    _unchanged(source, raw)
    if path != source and path.exists():
        raise ValueError("同じ名前のファイルがあるので書きません")
    post_store._atomic_write(path, text.encode("utf-8"))


def prepare_private(wiki: Path) -> str:
    """非共有のまとめの置き場所を Git から外す。確かめられなければ理由（空なら書いてよい）。"""
    try:
        _no_links(wiki, wiki / "private" / FOLDER)
        post_store.ensure_gitignore(wiki / "private", post_store.INBOX_IGNORE)
        folder = wiki / "private" / FOLDER
        folder.mkdir(parents=True, exist_ok=True)
        post_store.verify_private_git_path(folder / "probe.md")
    except (OSError, ValueError):
        return "非共有のまとめの Git 除外を確認できません"
    return ""


def secure_copy(hub: Path, wiki: Path, data: bytes) -> str:
    """原本を非共有の退避先に確保する。確保できた退避先の名前、どこにも確保できなければ ""。

    確保とは、退避先が非共有であることを確かめ、書いた内容を読み戻してハッシュが一致したこと。
    1) Wiki の private/digest/（Git の除外を確かめる）
    2) ハブの .goalie/digest-backup/（Wiki の private/ が使えないとき。リンクを通らず共有 Wiki の外にあり、
       ハブが Git 管理下なら除外されていることを確かめる。フォルダには自分を除外する .gitignore を置く）"""
    digest = hashlib.sha256(data).digest()
    name = digest.hex() + ".bak"

    def in_wiki() -> Path:
        if prepare_private(wiki):
            raise ValueError("private")
        target = wiki / "private" / FOLDER / name
        _no_links(wiki, target)
        return target

    def in_hub() -> Path:
        folder = Path(hub) / BACKUP
        _no_links(Path(hub), folder)
        if folder.exists() and not folder.is_dir():
            raise ValueError("backup")
        resolved = folder.resolve()
        if resolved.is_relative_to(wiki.resolve()) or wiki.resolve().is_relative_to(resolved):
            raise ValueError("backup")
        post_store.ensure_gitignore(folder, post_store.INBOX_IGNORE)
        return folder / name

    for label, place in (("Wiki の private/digest/", in_wiki), ("ハブの .goalie/digest-backup/", in_hub)):
        try:
            target = place()
            post_store.verify_private_git_path(target)
            if not (target.is_file() and not target.is_symlink() and target.read_bytes() == data):
                post_store._atomic_write(target, data)
            if target.is_symlink() or hashlib.sha256(target.read_bytes()).digest() != digest:
                raise ValueError("backup")
            return label
        except (OSError, ValueError):
            continue
    return ""


# ---------------------------------------------------------------- 1 回の実行

def plan(ledger: dict, items: list[dict], conf: dict, private_ids: set[str], hub: Path | None = None) -> dict:
    """この回にやること。forced（上限を待たずにまとめから外す）、groups（未処理をトピックごと）、waiting（足切りで保留）。"""
    posts = ledger["posts"]
    forced: list[tuple[str, dict]] = []      # (外す先のトピック, 投稿)
    pending: list[dict] = []
    items = [item for item in items if item["visibility"] == "private" or item["source_id"] not in private_ids]
    current = {item["identity"] for item in items}
    # 誤配置で取り込めない間も共有から外す。単なる欠落では外さず、今回読めた投稿は下で扱う。
    for source_id in sorted(private_ids.difference(item["source_id"] for item in items)):
        ident = "public|" + source_id
        if ident in posts:
            forced.append((posts[ident]["topic"], {"identity": ident, "moved": True}))
    for item in items:
        ident = item["identity"]
        other = ("public" if item["visibility"] == "private" else "private") + "|" + item["source_id"]
        if other in posts and other not in current:
            forced.append((posts[other]["topic"], {"identity": other, "moved": True}))
        record = posts.get(ident)
        if item["deleted"]:
            if record is None:
                forced.append(("", item))
            elif not record.get("deleted") or record.get("hash") != item["content_hash"]:
                forced.append((record.get("topic", ""), item))
            continue
        if (record is None or record.get("hash") != item["content_hash"]
                or record.get("deleted") or record.get("ref") != item["ref"]
                or record.get("summary") != item["summary"]):
            pending.append(item)
    units: dict[str, list[dict]] = collections.defaultdict(list)
    for item in items:
        if not item["deleted"]:
            units[unit_of(item)].append(item)
    words = unit_words(hub, {unit: "\n".join(f"{i['title']}\n{i['body']}" for i in members)
                             for unit, members in units.items()})
    df: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    cf: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for unit, members in units.items():
        space = namespace(members[0])
        df[space].update(words[unit])
        cf[space].update({normalize(channel) for channel in (m.get("channel", "") for m in members) if channel})
    known = set(ledger["topics"])
    decided: dict[str, str | None] = {}
    groups: dict[str, list[dict]] = collections.defaultdict(list)
    waiting = 0
    for item in sorted(pending, key=lambda i: (unit_of(i), _moment(i), i["identity"])):
        unit = unit_of(item)
        previous = posts.get(item["identity"], {}).get("topic")
        if previous:
            groups[previous].append(item)
            continue
        alias = conf["cross"].get((item["visibility"], item["source_id"]))
        if alias:
            groups[f"{item['visibility']}|explicit|cross:{alias}"].append(item)
            continue
        if unit not in decided:
            decided[unit] = ledger["units"].get(unit) or choose_topic(
                words.get(unit, []), namespace(item), item.get("channel", ""), known, df, cf, conf["min_units"])
            if decided[unit]:
                known.add(decided[unit])
        if decided[unit]:
            groups[decided[unit]].append(item)
        else:
            waiting += 1
    return {"forced": forced, "groups": dict(groups), "waiting": waiting}


def apply(ledger: dict, key: str, rows: list[dict]) -> None:
    topics = ledger["topics"]
    if key not in topics:
        topics[key] = {"visibility": key.split("|", 1)[0], "label": topic_label(key), "file": topic_file(key, ledger),
                       "posts": [], "deleted": []}
    topic = topics[key]
    for item in rows:
        ident = item["identity"]
        if ident not in topic["posts"]:
            topic["posts"].append(ident)
        if ident in topic["deleted"]:
            topic["deleted"].remove(ident)
        ledger["posts"][ident] = {"hash": item["content_hash"], "topic": key, "visibility": item["visibility"],
                                  "posted_at": item["posted_at"], "deleted": False, "ref": item["ref"],
                                  "summary": item["summary"]}
        if key.split("|", 2)[1] != "explicit":
            ledger["units"][unit_of(item)] = key


def detach(ledger: dict, key: str, item: dict) -> None:
    """投稿をトピックから外す。削除なら削除印を残し、区分変更なら元の記録を消す。"""
    ident = item["identity"]
    topic = ledger["topics"].get(key)
    if topic and ident in topic["posts"]:
        topic["posts"].remove(ident)
    if item.get("moved"):
        if topic and ident in topic["deleted"]:
            topic["deleted"].remove(ident)
        del ledger["posts"][ident]
        return
    if topic and ident not in topic["deleted"]:
        topic["deleted"].append(ident)
    ledger["posts"][ident] = {"hash": item["content_hash"], "topic": key, "visibility": item["visibility"],
                              "posted_at": item["posted_at"], "deleted": True}


def _locked_run(hub: Path, now: dt.datetime, call) -> dict:
    lock = layout.at(hub, LOCK)
    try:
        with runner.result_export_lock(lock):
            return call()
    except OSError as error:
        if isinstance(error, BlockingIOError) or error.errno in (11, 13, 33, 35):
            return {"state": "locked"}
        raise


def _retract_pages(hub: Path, now: dt.datetime) -> bool:
    """再編したページから、外す投稿の行だけを先に外す。失敗したページは、あとの照合がノートごと共有から外す。

    使用中なら False（書き換えの途中のノートを消さないよう、索引の照合も次に回す）。"""
    import knowledge_pages
    try:
        return knowledge_pages.retract(hub, now)["state"] != "locked"
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"knowledge_digest: ページの撤回に失敗しました（{type(error).__name__}）", file=sys.stderr)
        return True


def run(hub: Path, *, max_topics: int | None = None, max_posts: int | None = None,
        now: dt.datetime | None = None) -> dict:
    hub = Path(hub)
    conf = settings(hub)
    if not conf["enabled"]:
        return {"state": "disabled"}
    if post_store.read_roots(hub) is None:
        return {"state": "no-root"}
    paths = wiki_paths(hub)
    if paths is None:
        return {"state": "no-wiki"}
    now = now or _now()
    max_topics = max_topics or conf["max_topics"]
    max_posts = max_posts or conf["max_posts"]
    if not _retract_pages(hub, now):
        return {"state": "locked"}
    return _locked_run(hub, now, lambda: _run(hub, *paths, conf, max_topics, max_posts, now))


def retract(hub: Path, now: dt.datetime | None = None) -> dict:
    """生成の enabled に関係なく、共有まとめから非共有・削除の出典だけを外す。新規取り込みはしない。"""
    hub = Path(hub)
    if post_store.read_roots(hub) is None:
        return {"state": "no-root"}
    paths = wiki_paths(hub)
    if paths is None:
        return {"state": "no-wiki"}
    # 台帳も共有のまとめも無いハブでは何も作らない（棚卸しが毎回呼んでも Wiki や台帳を生やさない）。
    now = now or _now()
    if not _retract_pages(hub, now):
        return {"state": "locked"}
    folder = paths[1] / FOLDER
    if not layout.at(hub, LEDGER).is_file() and not (folder.is_dir() and any(folder.glob("*.md"))):
        return {"state": "done", "topics": [], "posts": 0, "removed": 0, "waiting": 0,
                "remaining": 0, "skipped": [], "held": []}
    conf = settings(hub)
    return _locked_run(hub, now, lambda: _run(hub, *paths, conf, 0, 0, now, retract_only=True))


def _restricted_plain(items: list[dict], private_ids: set[str]) -> set[str]:
    """非共有化・削除された出典の同一性（区分の接頭辞なし）。単なる欠落は含めない。"""
    ids = set(private_ids)
    for item in items:
        if item.get("deleted"):
            ids.add(item.get("source_id") or item["identity"].split("|", 1)[-1])
    return ids


def _note_source_ids(text: str) -> list[str] | None:
    # generated_by が消えた復活ノートでも、出典ID欄が残っていれば撤回の対象にする。
    parts = split_front(text)
    if parts is None:
        return None
    import derivatives
    return derivatives.digest_ids(parts[0])


def _drop_shared_note(hub: Path, wiki: Path, path: Path, result: dict) -> bool:
    """台帳に無い共有ノートを、原本を確保してから共有側から外す。題・ID は出さない。"""
    try:
        _no_links(wiki, path)
        raw = path.read_bytes()
        if not secure_copy(hub, wiki, raw):
            result["held"].append("共有のまとめ")
            result["skipped"].append("共有のまとめ: 手書きを非共有の退避先に確保できないので共有から外す処理を保留しました")
            return False
        _unchanged(path, raw)
        path.unlink()
        result["removed"] += 1
        return True
    except Held:
        result["held"].append("共有のまとめ")
        result["skipped"].append("共有のまとめ: 確認の後にファイルが変わったので共有から外す処理を保留しました")
        return False
    except (OSError, ValueError):
        result["skipped"].append("共有のまとめ: 保存できませんでした（次の回にやり直します）")
        return False


def _run(hub: Path, vault: Path, wiki: Path, conf: dict, max_topics: int, max_posts: int, now: dt.datetime,
         *, retract_only: bool = False) -> dict:
    # 区分は出来事一覧と同じ正本（最も厳しい区分）。まとめ用に別の区分判定や版の台帳は持たない。
    items, warnings, private_ids = post_store.load_with_private_ids(hub)
    post_store.report_warnings(warnings, "knowledge_digest")
    ledger = load_ledger(hub)
    stamp = now.isoformat(timespec="seconds")
    # 出来事一覧の pin と横断設定には元の出典 ID、まとめには区分付き ID を使う。
    sources = {item["identity"]: item for item in items}
    summaries = {}
    for ident, (event, text, vis, ids) in event_summaries(hub, sources).items():
        summaries[vis + "|" + ident] = (event, text, vis, frozenset(vis + "|" + i for i in ids))
    by_id, refs = {}, {}
    for ident, source in sources.items():
        item = source.copy()
        if item["path"] not in refs:   # 実体の確認は Windows で遅いので、投稿ごとではなくファイルごとに 1 回
            refs[item["path"]] = source_ref(vault, item)
        item["ref"] = refs[item["path"]]
        item["source_id"] = ident
        item["identity"] = item["visibility"] + "|" + ident
        summary = summaries.get(item["identity"])
        item["summary"] = _sha(summary[1]) if summary else ""
        by_id[item["identity"]] = item
    items = list(by_id.values())
    work = plan(ledger, items, conf, private_ids, hub)
    result = {"state": "done", "topics": [], "posts": 0, "removed": 0, "waiting": work["waiting"],
              "remaining": 0, "reformatted": 0, "skipped": [], "held": []}
    wiki.mkdir(parents=True, exist_ok=True)
    post_store.ensure_gitignore(wiki, post_store.WIKI_IGNORE)
    private_block = None
    import knowledge_pages
    done = knowledge_pages.read_hashes(hub)

    def covered(topic: dict, posts: dict) -> bool:
        return bool(topic["posts"]) and all(i in done and done[i] == posts[i]["hash"] for i in topic["posts"])

    def commit(draft: dict, key: str, *, removing: bool = False) -> bool:
        """draft の状態でトピックのノートを書けたら台帳に反映する。書けなければ何も反映しない（次の回にやり直す）。

        removing（共有範囲の縮小）の共有まとめは、生成節の手書きによる保留より優先する。ただし手書きのあるノートを
        消す・作り直す前に原本を secure_copy で確保し、確保できなければ保留する（手書きと引き換えにしない）。"""
        nonlocal ledger, private_block
        topic = draft["topics"][key]
        topic["covered"] = covered(topic, draft["posts"])
        before = ledger["topics"].get(key) or {}
        private = topic["visibility"] == "private"
        shrink = removing and not private
        if private:
            if private_block is None:
                private_block = prepare_private(wiki)
            if private_block:
                result["skipped"].append(private_block)
                return False
        # 結果は Dagu のログに出るので、非共有のまとめの名前（非共有の語を含む）は出さない。
        # 共有範囲の縮小では、題を導き直すまで元の名前（外した出典の語を含むことがある）を出さない。
        name = shown = "非共有のまとめ" if private else "共有のまとめ" if shrink else topic["file"]
        try:
            source = wiki / (before.get("file") or topic["file"])
            _no_links(wiki, source)
            if private:
                post_store.verify_private_git_path(source)
            raw = source.read_bytes() if source.is_file() else None
            try:
                existing = None if raw is None else raw.decode("utf-8-sig").replace("\r\n", "\n")
            except UnicodeDecodeError:
                existing = ""
            state = note_state(existing, before)
            if state == "damaged" and not shrink:
                raise NotOurs("goalie が作ったまとめではない、または生成節の区切りが無いので書き換えません"
                              "（区切りを戻すか、ファイルを消すと作り直します）")
            known = set(before.get("posts", [])) | set(topic["posts"])

            def taken(path: str, label: str) -> bool:
                candidate = wiki / path
                if not candidate.exists():
                    return False
                try:
                    text = candidate.read_bytes().decode("utf-8-sig").replace("\r\n", "\n")
                except (OSError, UnicodeDecodeError):
                    return True
                return not adoptable(text, label, topic["visibility"], known)
            moving = shrink and relabel(draft, key, by_id, taken)
            target = wiki / topic["file"]
            dropping = shrink and not topic["posts"]
            # 最後の公開出典を外すときは題を導き直さないので、元の名前（外した出典の語を含むことがある）を出さない。
            name = shown = "非共有のまとめ" if private else "出典が無くなった共有のまとめ" if dropping else topic["file"]
            _no_links(wiki, target)
            # 書き換えの元にするノート。ふつうは元のノート。改名先に前の回の自分の書き込みが残っていればそれを引き継ぐ
            # （新しい名前で書いた後、台帳を残す前に止まった・元のノートを消せなかった）。
            note, note_raw, note_text, adopted = source, raw, existing, False
            if target != source and target.exists():
                note_raw = target.read_bytes()
                try:
                    note_text = note_raw.decode("utf-8-sig").replace("\r\n", "\n")
                except UnicodeDecodeError:
                    note_text = ""
                if not adoptable(note_text, topic["label"], topic["visibility"], known):
                    raise ValueError("同じ名前のファイルがあるので書きません")
                note, adopted = target, True
                state = note_state(note_text, before)
            text, same = None, False
            if not dropping:
                # 生成節が記録と違っても、この回の生成と同じなら前の回に書けていた（台帳を残す前に止まった）。
                # 手書きではないので記録を進めて続ける。区切りの外の手書きは compose が残す。
                if state == "edited" and current_block(note_text) == fresh_block(key, topic, by_id, draft, summaries):
                    state = "outside"
                if state == "edited" and not shrink:
                    raise Held("edited")
                # 共有範囲が縮むときは、区切りの外の手書き・独自欄を公開側に継承しない（原本は退避する）。
                base = None if state == "damaged" or shrink else note_text
                text, same = render_note(key, topic, by_id, draft, summaries, stamp, base,
                                         reset=("title", "aliases") if moving and not adopted else ())
            removing_old = raw is not None and (dropping or target != source)
            # 元のノートを消すとき（最後の出典を外す・改名）は、手書きの有無によらず原本を確保してから消す。区切りの
            # 外の手書きは更新のたびに記録へ取り込まれ、ハッシュでは見分けられないため。生成節が記録と違う・記録が
            # 無いノートを書き換えるときも確保する（記録はこの回で残るので、確保が要るのは最初の 1 回だけ）。
            risky = ("edited", "damaged", "unknown")
            copies = []
            if shrink and raw is not None:
                copies.append(raw)          # 縮小時は手書きの有無によらず原本を確保する
            elif removing_old or (text is not None and not same and not adopted and state in risky):
                copies.append(raw)
            if adopted and note_raw is not None and note_raw != raw and (shrink or (text is not None and not same and state in risky)):
                copies.append(note_raw)
            for data in copies:
                where = secure_copy(hub, wiki, data)
                if not where:
                    raise Held("backup")
                what = "共有から外しました" if shrink else "更新しました"
                result["skipped"].append(f"警告: {name} の元のノート（手書きを含むことがあります）を{where}に退避してから"
                                         f"{what}。手書きは退避先に残っています")
            if text is not None:
                if same:
                    # 書かずに記録だけ進める場合も、確認したときから変わっていないことを確かめる。
                    _unchanged(note, note_raw)
                else:
                    write_note(target, text, note, note_raw)
                topic["block_hash"] = _sha(current_block(text))
                topic["note_hash"] = _sha(text)
                topic["format"] = NOTE_FORMAT
            if removing_old:
                try:
                    _unchanged(source, raw)
                except Held:
                    # 題を変えて書いた新しいノートを残すと、台帳に無い共有ファイルが増える。元のノートを優先して戻す。
                    # 引き継いだノートは前の回からあるもので、次の回にまた引き継ぐので残す。
                    if text is not None and not same and target != source and not adopted:
                        target.unlink(missing_ok=True)
                    raise
                source.unlink()
        except Held as reason:
            # 共有範囲の縮小では題を導き直した後の名前を出す（元の名前は外した出典の語を含むことがある）。
            what = "共有から外す処理" if shrink else "更新"
            message = {"edited": "生成節に手書きの変更があるので更新を保留しました（手書きを区切りの外へ移すか元に戻すと再開します）",
                       "backup": f"手書きを非共有の退避先に確保できないので{what}を保留しました",
                       "changed": f"確認の後にファイルが変わったので{what}を保留しました"}[str(reason)]
            result["held"].append("（非共有）" if private else shown)
            result["skipped"].append(f"{name}: {message}")
            return False
        except (OSError, ValueError) as exc:
            # 共有範囲の縮小では、例外の文言に元のパス（外した出典の語を含むことがある）が入りうるので出さない。
            reason = "保存できませんでした（次の回にやり直します）" if shrink else exc
            result["skipped"].append("非共有のまとめを保存できません" if private else f"{shown}: {reason}")
            return False
        ledger = draft
        return True

    def reformat(key: str) -> bool:
        """前の書式のノートの frontmatter だけを書き直す。生成節は触らない（集約から消えた投稿の抜粋と手書きを残す）。"""
        nonlocal private_block
        topic = ledger["topics"][key]
        private = topic["visibility"] == "private"
        if private:
            if private_block is None:
                private_block = prepare_private(wiki)
            if private_block:
                return False
        topic["covered"] = covered(topic, ledger["posts"])
        path = wiki / topic["file"]
        try:
            _no_links(wiki, path)
            if private:
                post_store.verify_private_git_path(path)
            raw = path.read_bytes()
            existing = raw.decode("utf-8-sig").replace("\r\n", "\n")
            state = note_state(existing, topic)
            if state == "damaged":
                return False
            front = render_front(key, topic, ledger, stamp, _rendered_sources(topic, by_id, ledger))
            text = compose(existing, front, current_block(existing))
            write_note(path, text, path, raw)
        except (OSError, ValueError):   # Held・NotOurs も含む。次の回にやり直す
            result["skipped"].append(f"{'非共有のまとめ' if private else topic['file']}: 書式を書き直せません（次の回にやり直します）")
            return False
        if state in ("clean", "outside"):   # 手書きの疑いがあるノートは記録を進めない（次の更新で保留・退避が要る）
            topic["note_hash"] = _sha(text)
        topic["format"] = NOTE_FORMAT
        return True

    # まとめから外す処理（削除・非共有への切り替え）は上限を待たない。
    removals: dict[str, list[dict]] = collections.defaultdict(list)
    for key, item in work["forced"]:
        removals[key].append(item)
    failed = set()
    for key, rows in sorted(removals.items()):
        draft = json.loads(json.dumps(ledger))
        for item in rows:
            detach(draft, key, item)
        if not key:            # まだまとめに入っていなかった削除は、台帳に印を残すだけ
            ledger = draft
        elif commit(draft, key, removing=True):
            result["removed"] += len(rows)
        else:
            failed.add(key)
    restricted = _restricted_plain(items, private_ids)

    def detach_restricted(draft: dict, key: str) -> None:
        topic = draft["topics"].get(key)
        if not topic:
            return
        for ident in list(topic["posts"]):
            source_id = ident.split("|", 1)[1]
            if source_id not in restricted:
                continue
            current = by_id.get(ident)
            if current and current.get("deleted"):
                detach(draft, key, current)
            else:
                detach(draft, key, {"identity": ident, "moved": True})

    # 台帳の posts とファイルがずれた共有ノート（復活・途中停止）を、残った公開出典だけに直す。
    for key, topic in sorted(ledger["topics"].items()):
        if topic.get("visibility") != "public" or key in failed:
            continue
        path = wiki / topic["file"]
        if not path.is_file() or path.is_symlink():
            continue
        try:
            text = path.read_bytes().decode("utf-8-sig").replace("\r\n", "\n")
        except (OSError, UnicodeDecodeError):
            continue
        ids = _note_source_ids(text)
        if not ids:
            continue
        ledger_plain = {ident.split("|", 1)[1] for ident in topic.get("posts", [])}
        if not (set(ids) & restricted) and not ((set(ids) - ledger_plain) & restricted):
            continue
        draft = json.loads(json.dumps(ledger))
        detach_restricted(draft, key)
        if commit(draft, key, removing=True):
            result["removed"] += 1
        else:
            failed.add(key)

    # 台帳に無い共有ノート。非共有・削除の出典を含むものだけ外す。欠落だけでは外さない。
    known_files = {row["file"] for row in ledger["topics"].values() if row.get("visibility") == "public"}
    folder = wiki / FOLDER
    if folder.is_dir() and not folder.is_symlink():
        for path in sorted(folder.glob("*.md")):
            relative = path.relative_to(wiki).as_posix()
            if relative in known_files or path.is_symlink():
                continue
            try:
                text = path.read_bytes().decode("utf-8-sig").replace("\r\n", "\n")
            except (OSError, UnicodeDecodeError):
                continue
            ids = _note_source_ids(text)
            if ids and set(ids) & restricted:
                _drop_shared_note(hub, wiki, path, result)

    if retract_only:
        result["waiting"] = 0
        result["remaining"] = 0
        save_ledger(hub, ledger)
        return result

    groups = work["groups"]
    limit = min(max_topics, max_posts)
    chosen = pick_topics(groups, priorities(hub, groups, now), limit, ledger["backlog_next"])
    if limit == 1 and groups:
        ledger["backlog_next"] = not ledger["backlog_next"]
    allocation = share_posts(chosen, groups, max_posts) if limit > 1 else {}
    for key in chosen:
        if key in failed:
            continue
        draft = json.loads(json.dumps(ledger))
        rows = allocation[key] if limit > 1 else share_posts([key], groups, max_posts)[key]
        apply(draft, key, rows)
        if commit(draft, key):
            topic = ledger["topics"][key]
            # 結果は Dagu のログに出るので、非共有のまとめの名前（非共有の語を含む）は出さない。
            result["topics"].append(topic["file"] if topic["visibility"] == "public" else "（非共有）")
            result["posts"] += len(rows)
            if limit == 1:
                break
    # 前の書式のまとめは、新しい投稿が無くても書き直す（前の書式は wiki-use の検索に出ない）。未処理の投稿が
    # ある話題は自分の番で書き直る。消されたノートは作り直さない。
    for key in sorted(ledger["topics"]):
        if result["reformatted"] >= MAX_REFORMAT:
            break
        row = ledger["topics"][key]
        current = row.get("format", 0) >= NOTE_FORMAT and row.get("covered", False) == covered(row, ledger["posts"])
        if current or key in groups or key in failed or not (wiki / row["file"]).is_file():
            continue
        result["reformatted"] += reformat(key)
    result["remaining"] = sum(len(rows) for rows in groups.values()) - result["posts"]
    # 未処理の投稿数と話題待ちの投稿数を台帳にも残す（まとめは振り分けと同じ段なので間隔は変えず、件数を見えるように
    # するだけ）。まとめは処理済みにも時間での再訪を持たない: 本文は投稿から決定的に作るので、投稿が同じなら作り直しても
    # 同じになる。処理済みの投稿は版・出典・出来事一覧の要約が変われば、話題は投稿が加わる・変わると再び対象になる。
    # 話題待ちは毎回数え直し、同じ話題の投稿が増えれば対象になる（永久に外す経路は無い）。
    ledger["backlog"] = {"posts": result["remaining"], "waiting": result["waiting"], "at": stamp}
    save_ledger(hub, ledger)
    return result


def describe(result: dict) -> str:
    state = result["state"]
    if state == "disabled":
        return "ナレッジのまとめは止めています（knowledge_digest.enabled が false）"
    if state == "no-root":
        return "集約マークダウンの置き場所がありません"
    if state == "no-wiki":
        return "Obsidian の vault が無いので、ナレッジのまとめは作りません"
    if state == "locked":
        return "ほかのまとめの実行が動いています"
    out = [f"まとめ {len(result['topics'])} 件を更新（投稿 {result['posts']} 件、外した投稿 {result['removed']} 件）"]
    if result["reformatted"]:
        out.append(f"前の書式のまとめ {result['reformatted']} 件を書き直しました")
    if result["remaining"]:
        out.append(f"残り {result['remaining']} 件は次の回に続けます")
    if result["waiting"]:
        out.append(f"話題が決まらない投稿 {result['waiting']} 件は、同じ話題が増えるまで待ちます")
    out += result["skipped"]
    return "\n".join(out)


# ---------------------------------------------------------------- 進み具合

def status(hub: Path, now: dt.datetime | None = None) -> tuple[str, str]:
    """（進み具合の 1 行, 警告の 1 行）。題・パスは出さない。止めている・まだ動いていないときは空。"""
    hub = Path(hub)
    if not settings(hub)["enabled"]:
        return "", ""
    try:
        ledger = load_ledger(hub)
    except ValueError:
        return "", "台帳を読めません。まとめは止まっています"
    backlog = ledger.get("backlog")
    if not backlog:
        return "", ""
    done = sum(not row.get("deleted") for row in ledger["posts"].values())
    now = now or _now()
    try:
        last = dt.datetime.fromisoformat(backlog["at"]).astimezone(now.tzinfo)
    except ValueError:
        return "", "最後に動いた時刻を読めません"
    when = last.strftime("%H:%M" if last.date() == now.date() else "%m/%d %H:%M")
    line = f"投稿 {done:,} 件を整理済み（残り {backlog['posts']:,}・話題待ち {backlog['waiting']:,}）・最終 {when}"
    stale = now - last > dt.timedelta(hours=STALE_HOURS)
    return line, f"{STALE_HOURS} 時間以上動いていません（最終 {when}）" if stale else ""


def doctor_lines(hub: Path, now: dt.datetime | None = None) -> list[str]:
    line, warning = status(hub, now)
    return ([f"正常 ナレッジのまとめ — {line}"] if line and not warning else []) + (
        [f"警告 ナレッジのまとめ — {warning}" + (f"。{line}" if line else "")
         + "。バッチの event_triage 段の結果を確認してください"] if warning else [])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="goalie knowledge digest", description="集約マークダウンから話題のまとめを Wiki に少しずつ書く")
    parser.add_argument("--dir", required=True, help="ハブのフォルダ")
    parser.add_argument("--max-topics", type=int, help=f"1 回に更新するまとめの数（既定 {MAX_TOPICS}）")
    parser.add_argument("--max-posts", type=int, help=f"1 回に取り込む投稿の数（既定 {MAX_POSTS}）")
    parser.add_argument("--json", action="store_true", help="JSON で表示")
    args = parser.parse_args(argv)
    for name, value in (("max_topics", args.max_topics), ("max_posts", args.max_posts)):
        _, low, high = LIMITS[name]
        if value is not None and not low <= value <= high:
            parser.error(f"--{name.replace('_', '-')} は {low}〜{high} で指定してください")
    try:
        result = run(Path(args.dir), max_topics=args.max_topics, max_posts=args.max_posts)
        print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else describe(result))
        return EXIT_LOCKED if result["state"] == "locked" else EXIT_OK
    except (OSError, ValueError) as exc:
        print(f"knowledge digest: {exc}", file=sys.stderr)
        return EXIT_ERROR
