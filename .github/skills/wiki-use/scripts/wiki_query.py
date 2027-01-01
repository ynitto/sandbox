#!/usr/bin/env python3
"""
wiki_query.py — Wiki を検索・閲覧するスクリプト

使い方:
  python scripts/wiki_query.py search "<キーワード>"
      キーワードで Wiki ページを検索する（トークン化＋フィールド重み付け）
      - 日本語/英語/表記ゆれをまたいでヒットする（title・aliases を最重視）
      - 完全一致を優先し、部分一致は被覆率順に提示する
      - graphify とそのグラフ（<wiki_root>/graphify-out/graph.json）があれば、グラフでつながるページも足す

  python scripts/wiki_query.py list-pages [--category atoms|topics]
      ページ一覧を表示する

  python scripts/wiki_query.py show <ページパス>
      ページ内容を表示する

  python scripts/wiki_query.py hot
      hot.md（最近のコンテキスト）を表示する

  python scripts/wiki_query.py queries
      queries.md（価値あるクエリの記録）を表示する

  python scripts/wiki_query.py save-query --query "<クエリ文>" [--answer <ページパス>] [--keywords kw1 kw2]
      価値あるクエリを queries.md に保存する
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
import unicodedata
from contextlib import redirect_stderr
from datetime import date, datetime
from io import StringIO
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import wiki_utils
from knowledge_store import parse_note, render_note
try:
    from knowledge_store import tokens, without_comment
except ImportError:
    # 既存のストアを保持したまま検索スクリプトだけ更新する場合にも動作する。
    tokens = None

    def without_comment(value):
        return value
from wiki_utils import resolve_wiki_root

# goalie は検索スクリプトだけを更新し、既存の wiki_utils.py は保持する。
if hasattr(wiki_utils, "store_mode"):
    from wiki_utils import (
        WIKI_KINDS,
        load_registry,
        note_selector,
        require_store_root,
        resolve_store_root,
        store_call,
        store_pages,
    )
else:
    WIKI_KINDS = {"atoms": "atom", "topics": "topic"}

if hasattr(wiki_utils, "page_dirs"):
    from wiki_utils import meta_dir, page_dirs
else:
    def page_dirs(root):
        return [(section, kind, root / "wiki" / section) for section, kind in WIKI_KINDS.items()]

    def meta_dir(root):
        return root / "wiki" / "meta"


def _load_shared_hints():
    """共有スキル agentic-search の hints モジュールを読み込む（無ければ None）。

    検索系スキル横断の反復探索（agentic search）ヒントエンジン。オプショナル依存で、
    未導入時は hints を出さずに通常の検索結果のみを返す（graceful degradation）。
    """
    as_dir = Path(__file__).resolve().parent.parent.parent / "agentic-search" / "scripts"
    if not as_dir.is_dir():
        return None
    if str(as_dir) not in sys.path:
        sys.path.insert(0, str(as_dir))
    try:
        import hints as shared_hints  # type: ignore
        return shared_hints
    except ImportError:
        return None


_SHARED_HINTS = _load_shared_hints()

# 本文中の [[wikilink]] 参照（マルチホップの種）
# 表の中では区切りを \| と書く（[[題\|表示名]]）。この \ は題に含めない。
_WIKILINK_RE = re.compile(r"\[\[([^\]|#]+?)(?=\\?\||#|\]\])")


# --- トークン化・frontmatter 解析（builtin 検索エンジン） ---

# CJK（ひらがな・カタカナ・漢字・半角カナ）の連続を 1 ランとして扱う
_CJK_RUN_RE = re.compile(r"[぀-ヿ㐀-䶿一-鿿ｦ-ﾟ]+")
# ASCII 英数字の連続を 1 トークンとして扱う
_ASCII_TOKEN_RE = re.compile(r"[a-z0-9]+")

# 検索フィールドの重み（title/aliases を最重視し、本文を最小にする）
_FIELD_WEIGHTS = {"title": 5, "aliases": 5, "tags": 3, "summary": 2, "body": 1}

# 部分一致として採用する最小被覆率（これ未満は bigram の偶発一致とみなして捨てる）
PARTIAL_COVERAGE_MIN = 0.5

# graphify のグラフ（graphify スキルが wiki_root で作る。無ければキーワード検索だけで動く）
GRAPH_PATH = Path("graphify-out") / "graph.json"
GRAPH_BUDGET = 1500
GRAPH_TIMEOUT = 60
# graphify query の出力からページを拾う（`NODE 自己注意 [src=wiki/atoms/transformer.md loc=L8 ...]`）
_GRAPH_SRC_RE = re.compile(r"\[src=((?:wiki/(?:atoms|topics)|atom|topic)/[^\s\]]+\.md)")

# 0 件ヒット時に近傍として提示する最大件数（採用ラインに届かなかった弱一致・
# トークンが全く重ならなかった場合のアルファベット順フォールバックの両方に使う）
NEIGHBOR_LIMIT = 5


def tokenize(text: str) -> list:
    """テキストをトークン列に分解する。

    - ASCII 英数字: 連続を 1 トークン（小文字化）
    - CJK: 文字 2-gram（1 文字のランは 1-gram）。日本語の分かち書き無し環境向け。
    依存ライブラリを増やさず、表記ゆれにある程度耐えるための軽量実装。
    """
    text = unicodedata.normalize("NFKC", text).lower()
    tokens = []
    tokens.extend(_ASCII_TOKEN_RE.findall(text))
    for run in _CJK_RUN_RE.findall(text):
        if len(run) == 1:
            tokens.append(run)
        else:
            tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
    return tokens


def _strip_scalar(val: str) -> str:
    """前後のクォートを除去する。"""
    val = val.strip()
    if len(val) >= 2 and val[0] in "\"'" and val[-1] == val[0]:
        return val[1:-1]
    return val


def parse_frontmatter(text: str) -> tuple:
    """YAML frontmatter を解析して (dict, body) を返す。

    読み方は共通ノート（knowledge_store）に合わせる。手書きの崩れた行などで読めないときだけ、
    読める行を拾う簡易解析にする（1 行の崩れで題や別名まで失わない）。
    """
    try:
        meta, body = parse_note(text)
    except ValueError:
        return _parse_lenient(text)
    numeric = [key for key, val in meta.items()
               if any(isinstance(item, (int, float)) for item in (val if isinstance(val, list) else [val]))]
    if numeric:   # 3.10 や 007 は数値にすると綴りが変わるので、書かれたとおりの文字列を使う
        written = _parse_lenient(text)[0]
        for key in numeric:
            original, raw = meta[key], written.get(key)
            # 簡易解析で取得できた数値の綴りだけを採用する。既に正しく
            # 読めている文字列やリストの形・件数を置き換えない。
            if isinstance(original, list):
                if isinstance(raw, list) and len(original) == len(raw):
                    meta[key] = [spelling if isinstance(value, (int, float)) else value
                                 for value, spelling in zip(original, raw)]
            elif isinstance(raw, str):
                meta[key] = raw
    return meta, body


def _parse_lenient(text: str) -> tuple:
    """読めない行を飛ばし、scalar / インラインリスト / ブロックリストだけを拾う。"""
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end == -1:
        return {}, text
    block = text[3:end]
    body = text[end + 4:]

    data = {}
    lines = block.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip() or line.lstrip().startswith("#"):
            i += 1
            continue
        m = re.match(r"^([A-Za-z0-9_]+):\s*(.*)$", line)
        if not m:
            i += 1
            continue
        key, val = m.group(1), without_comment(m.group(2)).strip()
        if val == "":
            # ブロックリスト（  - item）を収集する
            items = []
            j = i + 1
            while j < len(lines):
                line = lines[j]
                if not line.strip() or line.lstrip().startswith("#"):
                    j += 1
                    continue
                if not re.match(r"^\s*-\s+", line):
                    break
                items.append(_strip_scalar(without_comment(re.sub(r"^\s*-\s+", "", line))))
                j += 1
            data[key] = items if items else ""
            i = j if items else i + 1
            continue
        if val.startswith("[") and val.endswith("]"):
            inner = val[1:-1].strip()
            start, items = 0, []
            # 旧ストアでは厳密な引用符解析を利用できないため、
            # 上の形・件数の照合で厳密解析の値を壊さない。
            parts = (tokens(inner, flow_items=True) if tokens is not None
                     else ((i, i + 1, char) for i, char in enumerate(inner)))
            for begin, end, token in parts:
                if token == ",":
                    if inner[start:begin].strip():
                        items.append(_strip_scalar(inner[start:begin]))
                    start = end
            if inner[start:].strip():
                items.append(_strip_scalar(inner[start:]))
            data[key] = items
        else:
            data[key] = _strip_scalar(val)
        i += 1
    return data, body


def _as_text(val) -> str:
    """数値や真偽値として読まれた値も、検索と表示では文字列で扱う。"""
    return "" if val is None else str(val)


def _as_list(val) -> list:
    return [_as_text(item) for item in (val if isinstance(val, list) else [val]) if item not in (None, "")]


def get_page_fields(page_path: Path) -> dict:
    """ページから検索用フィールド（title/aliases/tags/summary/body）を抽出する。"""
    text = page_path.read_text(encoding="utf-8-sig")
    fm, body = parse_frontmatter(text)

    title = _as_text(fm.get("title"))
    if not title:
        m = re.search(r"^#\s+(.+)", body, re.MULTILINE)
        title = m.group(1).strip() if m else page_path.stem

    return {
        "title": title,
        "aliases": _as_list(fm.get("aliases")),
        "tags": _as_list(fm.get("tags")),
        "summary": _as_text(fm.get("summary")),
        "body": body,
        "raw": text,
    }


def get_page_title(page_path: Path) -> str:
    """ページの frontmatter から title を返す。なければ stem を返す。"""
    if not page_path.exists():
        return page_path.stem
    return get_page_fields(page_path)["title"]


def get_page_snippet(page_path: Path, max_chars: int = 100) -> str:
    """ページ本文の先頭スニペットを返す（frontmatter を除く）。"""
    return _snippet(parse_frontmatter(page_path.read_text(encoding="utf-8-sig"))[1], max_chars)


def _snippet(text: str, max_chars: int = 100) -> str:
    # 見出し行を除去して最初のテキスト
    lines = [l.strip() for l in text.splitlines() if l.strip() and not l.startswith("#")]
    snippet = " ".join(lines)
    if len(snippet) > max_chars:
        snippet = snippet[:max_chars] + "…"
    return snippet


def search_dirs(wiki_root: Path) -> list:
    """人が書いたページの置き場所に、goalie が集めた投稿から書く digest/ を足す（lint や移行の対象にはしない）。"""
    return [*page_dirs(wiki_root), ("topics", "topic", wiki_root / "digest")]


def collect_wiki_pages(wiki_root: Path, category: str = None) -> list:
    """配置に応じて .md ページを収集する。"""
    return [
        (cat, path)
        for cat, _, directory in search_dirs(wiki_root)
        if not category or cat == category
        for path in sorted(directory.glob("*.md"))
        if path.is_file()
    ]


def _matched_lines(page_path: Path, query_tokens: set, max_lines: int = 3) -> list:
    """クエリトークンを最も多く含む本文行を抽出する。"""
    return _matching_lines(page_path.read_text(encoding="utf-8"), query_tokens, max_lines)


def _matching_lines(body: str, query_tokens: set, max_lines: int = 3) -> list:
    scored = []
    for line in body.splitlines():
        s = line.strip()
        if not s or s.startswith("---"):
            continue
        line_tokens = set(tokenize(s))
        overlap = len(query_tokens & line_tokens)
        if overlap:
            scored.append((overlap, s))
    scored.sort(key=lambda x: -x[0])
    return [s for _, s in scored[:max_lines]]


def score_page(fields: dict, query_tokens: set) -> tuple:
    """ページのフィールド別重み付きスコアと、ヒットしたクエリトークン集合を返す。"""
    score = 0
    hit_tokens = set()
    for field, weight in _FIELD_WEIGHTS.items():
        value = fields[field]
        if isinstance(value, list):
            value = " ".join(value)
        field_tokens = set(tokenize(value))
        matched = query_tokens & field_tokens
        if matched:
            score += weight * len(matched)
            hit_tokens |= matched
    return score, hit_tokens


def _normalize_search_results(primary: list, wiki_root: Path, stored_fields=None) -> list[dict]:
    """検索結果を agentic-search の正規化済み結果契約へ変換する。

    score は被覆率（0..1）を用いる。related は本文の [[wikilink]] 参照（マルチホップの種）。
    id はページの相対パス stem（show / 再検索の手がかり）。
    """
    norm = []
    for score, coverage, cat, page_path, hit_tokens in primary:
        fields = stored_fields[page_path] if stored_fields is not None else get_page_fields(page_path)
        rel = display_path(page_path, wiki_root)
        links = sorted({m.strip() for m in _WIKILINK_RE.findall(fields.get("raw", fields["body"])) if m.strip()})
        norm.append({
            "id": rel.with_suffix("").as_posix(),
            "title": fields["title"],
            "summary": fields["summary"],
            "tags": fields["tags"] + fields["aliases"],
            "score": round(coverage, 3),
            "related": links,
            "text": fields["body"],
        })
    return norm


def _alphabetical_neighbors(pages: list, limit: int = NEIGHBOR_LIMIT) -> list:
    """トークンが 1 つも重ならなかったときの近傍フォールバック（採用戦略 Phase1: RC5）。

    重み付け一致が 1 件も無い＝手がかりが無いので、決定的に並べられる唯一の軸（タイトル）で
    アルファベット順に示す。0 件を「list-pages を自分で叩け」で終わらせず、その場で
    次の一手を提示する。
    """
    titled = [(get_page_title(p), cat, p) for cat, p in pages]
    titled.sort(key=lambda x: x[0])
    return titled[:limit]


def graph_pages(wiki_root: Path, keyword: str) -> list:
    """graphify のグラフで、キーワードからたどれるページを近い順に返す。

    graphify が無い・グラフがまだ無い・引けなかったときは空（キーワード検索だけで動く）。
    """
    exe = shutil.which("graphify")
    graph = wiki_root / GRAPH_PATH
    if not exe or not graph.is_file():
        return []
    try:
        proc = subprocess.run(
            [exe, "query", keyword, "--graph", str(graph), "--budget", str(GRAPH_BUDGET)],
            cwd=str(wiki_root), capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=GRAPH_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    pages = []
    for rel in _GRAPH_SRC_RE.findall(proc.stdout or ""):
        path = wiki_root / rel
        if path not in pages and path.is_file() and Path(rel).parts[:2] != ("private", "digest"):   # 消したページはグラフに残っていても出さない
            pages.append(path)
    return pages


def display_path(path: Path, root: Path | None) -> Path:
    return path.relative_to(root) if root is not None and path.is_relative_to(root) else path


# Obsidian バックエンドなのに、Obsidian の検索を使えなかったときの知らせ（goalie もこの文で見分ける）
FALLBACK_NOTICE = "Obsidian の検索を使えないため、ファイルを直接読んで文字列一致で探しました"
SEARCH_LIMIT = 10000


def store_fields(note: dict, text: str | None = None) -> dict:
    """検索で当たったノートの中身。場所は分かっているので、ノートごとに保存先の CLI を起動せず直接読む。

    読み終えた中身があれば text に渡す（同じノートを 2 回読まない）。
    """
    if text is None:
        text = Path(note["path"]).read_text(encoding="utf-8-sig")
    meta, body = parse_frontmatter(text)
    return {"title": _as_text(meta.get("title")) or _as_text(note["title"]), "summary": _as_text(meta.get("summary")),
            "tags": _as_list(meta.get("tags")), "aliases": _as_list(meta.get("aliases")),
            "body": body}


def search_obsidian(config, category, query_tokens):
    """どれかのトークンを含むノートを Obsidian に 1 回で探させ、一致率と順位は当たったノートを読んで決める。"""
    scored, fields_by_path = [], {}
    messages = StringIO()
    with redirect_stderr(messages):
        for cat in [category] if category else WIKI_KINDS:
            for note in store_call(config, "search", "--query=" + " OR ".join(sorted(query_tokens)),
                                   "--kind", WIKI_KINDS[cat], "--limit", str(SEARCH_LIMIT)):
                path = Path(note["path"])
                try:
                    raw = path.read_text(encoding="utf-8-sig")
                except (OSError, UnicodeDecodeError):
                    continue   # 検索の後で消えた・読めなくなったノートは飛ばす
                fields = store_fields(note, raw)
                score, _ = score_page(fields, query_tokens)
                # Obsidian と同じく、題・本文だけでなくファイル名と frontmatter 全体の部分一致も当たりとする。
                text = unicodedata.normalize("NFKC", path.stem + "\n" + raw).lower()
                matched = {token for token in query_tokens if token in text}
                if matched:
                    fields_by_path[path] = fields
                    scored.append((score, len(matched) / len(query_tokens), cat, path, matched))
    scored.sort(key=lambda row: (row[1], row[0]), reverse=True)
    notices = messages.getvalue()
    for line in dict.fromkeys(line for line in notices.splitlines() if line.startswith("読めないノート")):
        print(line, file=sys.stderr)   # 飛ばしたノートを「該当なし」と読ませない
    return scored, fields_by_path, "文字列一致" in notices


def store_neighbors(pages: list) -> list:
    categories = {kind: category for category, kind in WIKI_KINDS.items()}
    return sorted((note["title"], categories[note["kind"]], Path(note["path"])) for note in pages)[:NEIGHBOR_LIMIT]


def search_store(config, category, query_tokens):
    """トークン別のストア検索をページごとに集計する。"""
    categories = [category] if category else WIKI_KINDS
    pages = store_pages(config, category, generated=True)
    fields_by_path = {}
    scored = []
    for cat in categories:
        kind = WIKI_KINDS[cat]
        limit = max(1, sum(note["kind"] == kind for note in pages))
        matches = {}
        for token in sorted(query_tokens):
            hits = store_call(config, "search", "--query=" + token,
                              "--kind", kind, "--limit", str(limit))
            for note in hits:
                score = note["score"]
                if score is not None and score <= 0:
                    continue
                path = Path(note["path"])
                scores = matches.setdefault(path, {})
                scores[token] = max(scores.get(token, 0), score or 0)
                if path not in fields_by_path:
                    fields_by_path[path] = store_fields(note)
        for path, scores in matches.items():
            coverage = len(scores) / len(query_tokens)
            scored.append((sum(scores.values()), coverage, cat, path, set(scores)))
    scored.sort(key=lambda row: (row[1], row[0]), reverse=True)
    return scored, fields_by_path, store_neighbors(pages)


def _page_ref(page_path: Path, wiki_root: Path) -> dict:
    fields = get_page_fields(page_path)
    return {"id": page_path.relative_to(wiki_root).with_suffix("").as_posix(),
            "title": fields["title"], "summary": fields["summary"]}


def _print_linked(linked: list, wiki_root: Path, *, store=False) -> None:
    print(f"グラフでつながるページ（graphify）: {len(linked)} 件")
    for page_path in linked:
        rel = page_path.relative_to(wiki_root)
        category = rel.parts[0] if store and rel.parts[0] != "wiki" else rel.parts[1]
        print(f"  [{category}] {get_page_title(page_path)}  {rel}")


def cmd_search(args, wiki_root: Path, config=None) -> None:
    """キーワードで Wiki ページを検索する（トークン化＋フィールド重み付け）。

    --json / --suggest 指定時は agentic-search（反復探索）のヒントを併せて返す。
    """
    as_json = getattr(args, "json", False)
    suggest = getattr(args, "suggest", False)
    keywords = args.keyword.split()
    query_tokens = set(tokenize(args.keyword))

    if not query_tokens:
        if as_json:
            print(json.dumps({"query": args.keyword, "count": 0, "results": []},
                             ensure_ascii=False, indent=2))
        else:
            print(f"[INFO] 検索可能なトークンがありません: '{args.keyword}'")
        return

    stored_fields = None
    fell_back = False
    if config is not None:
        category = getattr(args, "category", None)
        if wiki_utils.resolve_backend(config, load_registry()) == "obsidian":
            scored, stored_fields, fell_back = search_obsidian(config, category, query_tokens)
            neighbors = [] if scored else store_neighbors(store_pages(config, category, generated=True))
        else:
            scored, stored_fields, neighbors = search_store(config, category, query_tokens)
        if fell_back:
            print(f"[INFO] {FALLBACK_NOTICE}", file=sys.stderr if as_json else sys.stdout)
        full = [r for r in scored if r[1] >= 1.0]
        partial = [r for r in scored if PARTIAL_COVERAGE_MIN <= r[1] < 1.0]
        primary = full if full else partial
    else:
        pages = collect_wiki_pages(wiki_root, getattr(args, "category", None))
        scored = []
        for cat, page_path in pages:
            fields = get_page_fields(page_path)
            score, hit_tokens = score_page(fields, query_tokens)
            if score > 0:
                coverage = len(hit_tokens) / len(query_tokens)
                scored.append((score, coverage, cat, page_path, hit_tokens))

        # 全クエリトークンを含むものを優先し、次にスコア順
        scored.sort(key=lambda x: (x[1] >= 1.0, x[0], x[1]), reverse=True)

        # 完全一致（全トークンを被覆）と部分一致を分ける。
        # 部分一致は被覆率がしきい値以上のものだけ採用し、bigram の偶発一致ノイズを落とす。
        full = [r for r in scored if r[1] >= 1.0]
        partial = [r for r in scored if PARTIAL_COVERAGE_MIN <= r[1] < 1.0]
        primary = full if full else partial

        neighbors = None

    # グラフでつながるページ（キーワードでは拾えなかったもの）
    found = {r[3] for r in primary}
    linked = ([p for p in graph_pages(wiki_root, args.keyword) if p not in found]
              if wiki_root and not getattr(args, "no_graph", False) else [])

    # 採用ラインに届かなかった弱一致（近傍候補。0 件時のみ使う。scored は既にスコア順）
    weak = scored[:NEIGHBOR_LIMIT] if not primary and not linked else []
    if neighbors is None and not primary and not linked and not weak:
        neighbors = _alphabetical_neighbors(pages)

    # ── JSON 出力（agentic search のループ駆動用） ──
    if as_json:
        norm = _normalize_search_results(primary, wiki_root, stored_fields)
        out = {"query": args.keyword, "count": len(norm), "results": norm}
        if linked:
            out["graph"] = [_page_ref(p, wiki_root) for p in linked]
        if not primary and not linked:
            if weak:
                out["neighbors"] = _normalize_search_results(weak, wiki_root, stored_fields)
            else:
                out["neighbors"] = [
                    {"id": display_path(p, wiki_root).with_suffix("").as_posix(), "title": t}
                    for t, _cat, p in neighbors
                ]
        if _SHARED_HINTS is not None:
            out["hints"] = _SHARED_HINTS.compute_hints(norm, keywords)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return

    if not primary and linked:
        print(f"[INFO] '{args.keyword}' を含むページはありません")
        _print_linked(linked, wiki_root, store=config is not None)
        return

    if not primary:
        # 近傍提示（採用戦略 Phase1: RC5）: 「list-pages を自分で叩け」で終わらせず、
        # 弱一致（採用ラインに届かなかった一致）があればそれを近傍順に、
        # 手がかりが全く無ければタイトルのアルファベット順で、その場に候補を出す。
        print(f"[INFO] '{args.keyword}' にマッチするページはありません")
        if weak:
            print(f"       近傍候補（弱一致 {len(weak)} 件。採用ラインには届いていません）:")
            for score, coverage, cat, page_path, _hit in weak:
                fields = stored_fields[page_path] if stored_fields is not None else get_page_fields(page_path)
                title = fields["title"]
                rel = display_path(page_path, wiki_root)
                print(f"         [{cat}] {title}  (一致={int(coverage * 100)}%)  {rel}")
        else:
            if neighbors:
                print(f"       近傍候補（手がかり無し・タイトル順 {len(neighbors)} 件）:")
                for title, cat, page_path in neighbors:
                    rel = display_path(page_path, wiki_root)
                    print(f"         [{cat}] {title}  {rel}")
        print("       全体を確認するには: python scripts/wiki_query.py list-pages")
        if suggest and _SHARED_HINTS is not None:
            print()
            print(_SHARED_HINTS.format_hints(_SHARED_HINTS.compute_hints([], keywords)))
        return

    label = "完全一致" if full else "部分一致（全キーワードは揃っていません）"
    print(f"検索結果: '{args.keyword}' — {len(primary)} 件（{label}）")
    print()
    for score, coverage, cat, page_path, hit_tokens in primary:
        title = stored_fields[page_path]["title"] if stored_fields is not None else get_page_title(page_path)
        rel = display_path(page_path, wiki_root)
        print(f"  [{cat}] {title}  (score={score}, 一致={int(coverage * 100)}%)")
        print(f"    パス: {rel}")
        lines = (_matching_lines(stored_fields[page_path]["body"], query_tokens)
                 if stored_fields is not None else _matched_lines(page_path, query_tokens))
        if stored_fields is not None and not lines:
            lines = [_snippet(stored_fields[page_path]["body"])]
        for line in filter(None, lines):
            print(f"    …{line}…")
        print()

    # 完全一致を出したが部分一致も残っている場合、近傍候補として件数を示す
    if full and partial:
        print(f"  （ほか部分一致 {len(partial)} 件。list-pages で全体を確認できます）")
    if linked:
        _print_linked(linked, wiki_root, store=config is not None)

    # ── agentic search ヒント（--suggest） ──
    if suggest:
        if _SHARED_HINTS is None:
            print("\n[INFO] agentic-search 未導入のためヒントは省略（検索結果のみ）")
        else:
            norm = _normalize_search_results(primary, wiki_root, stored_fields)
            print()
            print(_SHARED_HINTS.format_hints(_SHARED_HINTS.compute_hints(norm, keywords)))


def cmd_list_pages(args, wiki_root: Path) -> None:
    """ページ一覧を表示する。"""
    category = getattr(args, "category", None)
    pages = collect_wiki_pages(wiki_root, category)

    if not pages:
        print("[INFO] ページが見つかりません")
        return

    current_cat = None
    for cat, page_path in pages:
        if cat != current_cat:
            print(f"\n## {cat}")
            current_cat = cat
        title = get_page_title(page_path)
        stem = page_path.stem
        snippet = get_page_snippet(page_path, max_chars=60)
        print(f"  [[{stem}]] {title}")
        if snippet:
            print(f"    {snippet}")

    print(f"\n合計: {len(pages)} ページ")


def cmd_show(args, wiki_root: Path) -> None:
    """ページ内容を表示する。"""
    page_path = wiki_root / args.path
    if not page_path.exists():
        stem = Path(args.path).stem
        for _, _, directory in search_dirs(wiki_root):
            candidate = directory / f"{stem}.md"
            if candidate.exists():
                page_path = candidate
                break
        else:
            print(f"[ERROR] ページが見つかりません: {args.path}", file=sys.stderr)
            sys.exit(1)

    print(page_path.read_text(encoding="utf-8"))


def cmd_hot(args, wiki_root: Path) -> None:
    """hot.md を表示する。"""
    hot_path = meta_path(args, wiki_root, "hot.md")
    if not hot_path.exists():
        print("[INFO] hot.md が見つかりません")
        return
    print(hot_path.read_text(encoding="utf-8"))


QUERIES_MAX = 50


def cmd_queries(args, wiki_root: Path) -> None:
    """queries.md（価値あるクエリの記録）を表示する。"""
    queries_path = meta_path(args, wiki_root, "queries.md")
    if not queries_path.exists():
        print("[INFO] queries.md が見つかりません")
        return
    print(queries_path.read_text(encoding="utf-8"))


def cmd_save_query(args, wiki_root: Path) -> None:
    """価値あるクエリを queries.md に保存する。"""
    queries_path = meta_path(args, wiki_root, "queries.md")
    if not queries_path.exists():
        print(f"[ERROR] queries.md が見つかりません: {queries_path}", file=sys.stderr)
        sys.exit(1)

    today = date.today().isoformat()
    query_text = args.query
    answer = getattr(args, "answer", None) or ""
    keywords = getattr(args, "keywords", None) or []

    if answer:
        stem = Path(answer).stem
        entry = f"- **{query_text}** → [[{stem}]] ({today})"
    else:
        entry = f"- **{query_text}** ({today})"

    if keywords:
        tags = " ".join(f"#{kw}" for kw in keywords)
        entry += f" {tags}"

    entry += "\n"

    existing = queries_path.read_text(encoding="utf-8")

    # 重複チェック
    if f"**{query_text}**" in existing:
        print(f"[INFO] 同じクエリが既に存在します（スキップ）: {query_text[:60]}")
        return

    # コメント行の直後に挿入
    comment_end = existing.find("-->")
    if comment_end != -1:
        insert_pos = existing.find("\n", comment_end) + 1
    else:
        insert_pos = len(existing)

    new_text = existing[:insert_pos] + "\n" + entry + existing[insert_pos:]

    # 最大 QUERIES_MAX 件に制限
    entry_pattern = re.compile(r"^- \*\*.+$", re.MULTILINE)
    all_entries = entry_pattern.findall(new_text)
    if len(all_entries) > QUERIES_MAX:
        # 古いエントリを末尾から削除
        excess = len(all_entries) - QUERIES_MAX
        for old_entry in all_entries[-excess:]:
            new_text = new_text.replace(old_entry + "\n", "", 1)

    # 最終更新日を更新
    new_text = re.sub(
        r"最終更新: \d{4}-\d{2}-\d{2}",
        f"最終更新: {today}",
        new_text,
    )

    queries_path.write_text(new_text, encoding="utf-8")
    print(f"[OK] クエリを保存しました: {query_text[:60]}")

    if getattr(args, "store_config", None) is not None:
        message = f"query クエリ: {query_text}"
        if answer:
            message += f" / 保存先: {answer}"
        if keywords:
            message += f" / キーワード: {', '.join(keywords)}"
        store_call(args.store_config, "log", "--message", message)
        print("[OK] log.md に記録しました")
        return

    # log.md にも記録する（Karpathy: log.md は ingests・queries・lint passes の記録）
    log_path = wiki_root / "log.md"
    if log_path.exists():
        now = datetime.now().strftime("%Y-%m-%d %H:%M")
        log_entry = f"\n## {now} — query\n\n- クエリ: \"{query_text}\"\n"
        if answer:
            log_entry += f"- 保存先: {answer}\n"
        if keywords:
            log_entry += f"- キーワード: {', '.join(keywords)}\n"
        log_entry += "\n---\n"

        log_text = log_path.read_text(encoding="utf-8")
        header_end = log_text.find("\n", log_text.find("# Wiki 操作ログ")) + 1
        log_path.write_text(log_text[:header_end] + log_entry + log_text[header_end:], encoding="utf-8")
        print(f"[OK] log.md に記録しました: {now}")


def meta_path(args, root: Path, filename: str) -> Path:
    directory = root / "meta" if getattr(args, "store_config", None) is not None else meta_dir(root)
    return directory / filename


def cmd_store_list(args, root: Path | None, config: dict) -> None:
    pages = store_pages(config, args.category, generated=True)
    if not pages:
        print("[INFO] ページが見つかりません")
        return
    for category, kind in WIKI_KINDS.items():
        group = [note for note in pages if note["kind"] == kind]
        if group:
            print(f"\n## {category}")
        for note in group:
            print(f"  [[{note['title']}]]")
            snippet = _snippet(store_fields(note)["body"], 60)
            if snippet:
                print(f"    {snippet}")
    print(f"\n合計: {len(pages)} ページ")


def cmd_store_show(args, root: Path | None, config: dict) -> None:
    requested = Path(args.path)
    # 同じ名前なら人が書いたページを先に出す
    for note in sorted(store_pages(config, generated=True), key=lambda note: wiki_utils.is_generated(note["path"])):
        path = display_path(Path(note["path"]), root)
        if requested in (path, path.with_suffix(""), Path(path.stem)) or args.path == note["title"]:
            data = store_call(config, "get", note_selector(note))
            markdown = render_note(data["frontmatter"], data["body"])
            print(markdown, end="" if markdown.endswith("\n") else "\n")
            return
    raise RuntimeError(f"ページが見つかりません: {args.path}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Wiki を検索・閲覧するスクリプト",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # search
    p_search = subparsers.add_parser("search", help="キーワードで全文検索する")
    p_search.add_argument("keyword", help="検索キーワード")
    p_search.add_argument("--no-graph", action="store_true", help="外部 graphify コマンドを実行せず、ローカルのページ検索だけを行う")
    p_search.add_argument("--category", choices=WIKI_KINDS, help="カテゴリを絞り込む")
    # agentic-search（反復探索）連携
    p_search.add_argument("--json", action="store_true",
                          help="機械可読な JSON で出力（agentic search のループ駆動用）")
    p_search.add_argument("--suggest", action="store_true",
                          help="検索後に次の一手のヒント（agentic-search 導入時）を提示する")

    # list-pages
    p_list = subparsers.add_parser("list-pages", help="ページ一覧を表示する")
    p_list.add_argument(
        "--category",
        choices=["atoms", "topics"],
        help="カテゴリを絞り込む",
    )

    # show
    p_show = subparsers.add_parser("show", help="ページ内容を表示する")
    p_show.add_argument("path", help="ページパス（wiki_root からの相対パスまたはstem）")

    # hot
    subparsers.add_parser("hot", help="hot.md を表示する")

    # queries
    subparsers.add_parser("queries", help="queries.md（価値あるクエリの記録）を表示する")

    # save-query
    p_save_query = subparsers.add_parser("save-query", help="価値あるクエリを queries.md に保存する")
    p_save_query.add_argument("--query", required=True, help="クエリ文（質問・検索テキスト）")
    p_save_query.add_argument(
        "--answer",
        default="",
        help="回答ページのパス（wiki_root からの相対パスまたは stem）",
    )
    p_save_query.add_argument(
        "--keywords",
        nargs="+",
        default=[],
        help="タグ用キーワード（スペース区切り）",
    )

    args = parser.parse_args()

    # 設定は引数を解釈したあとに読む（未初期化でも --help は出せるように）
    dispatch = {
        "search": cmd_search,
        "list-pages": cmd_list_pages,
        "show": cmd_show,
        "hot": cmd_hot,
        "queries": cmd_queries,
        "save-query": cmd_save_query,
    }
    try:
        config = wiki_utils.load_config()
        if hasattr(wiki_utils, "store_mode") and wiki_utils.store_mode(config):
            args.store_config = config
            root = resolve_store_root(config, load_registry())
            store_commands = {"search": cmd_search, "list-pages": cmd_store_list, "show": cmd_store_show}
            if args.command in store_commands:
                store_commands[args.command](args, root, config)
                return
            wiki_root = root if root is not None else require_store_root(config)
        else:
            wiki_root = resolve_wiki_root(config)
        dispatch[args.command](args, wiki_root)
    except RuntimeError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
