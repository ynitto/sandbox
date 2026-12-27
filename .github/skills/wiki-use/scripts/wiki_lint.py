#!/usr/bin/env python3
"""
wiki_lint.py — Wiki の整合性チェック

使い方:
  python scripts/wiki_lint.py              # 全チェックを実行する
  python scripts/wiki_lint.py --fix        # 修正可能な問題を自動修正する（孤立ページをindex.mdに追加）
"""

import argparse
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import date
from hashlib import sha256
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from knowledge_store import parse_note
from wiki_init import INDEX_TEMPLATE
from wiki_utils import (WIKI_KINDS, insert_into_section,
                        load_config_or_exit, note_selector, page_dirs, require_store_root,
                        resolve_wiki_root, sources_dir, store_call, store_mode, store_pages)

EMPTY_PAGE_THRESHOLD = 100  # 本文がこれ未満の文字数は「短小ページ」とみなす
DEFAULT_STALE_DAYS = 180
SOURCE_SUFFIXES = {".md", ".markdown", ".pdf", ".txt", ".rst", ".html", ".htm", ".docx"}
SOURCE_URL = re.compile(r"^(?:[a-z][a-z0-9+.-]*://|mailto:)", re.IGNORECASE)


def collect_wiki_pages(wiki_root: Path) -> list:
    """配置に応じてページを収集する。"""
    return [
        (section, kind, path)
        for section, kind, directory in page_dirs(wiki_root)
        for path in sorted(directory.glob("*.md"))
        if path.is_file()
    ]


def get_index_links(wiki_root: Path) -> set:
    """index.md に登録されているウィキリンクの題のセットを返す。

    本文のリンクと同じ読み方をし、[[題|表示名]]・[[題#見出し]]・[[atom/題]] も題として数える。
    """
    index_path = wiki_root / "index.md"
    if not index_path.exists():
        return set()
    return set(outgoing_titles(index_path.read_text(encoding="utf-8")))


def index_text_of(wiki_root: Path) -> str:
    index_path = wiki_root / "index.md"
    return index_path.read_text(encoding="utf-8") if index_path.exists() else ""


def in_index(title: str, index_links: set, index_text: str) -> bool:
    """題が index.md に登録済みか。

    `C# 入門` のように # を含む題は、リンクとして読むと見出し指定と区別できず題が途中で切れる。
    --fix や update-index が書いた [[題]] そのものがあれば登録済みとする。
    """
    return title in index_links or f"[[{title}]]" in index_text


def registered_tags(schema: Path) -> set:
    """SCHEMA.md のタグ分類から登録済みのタグを集める。"""
    tags = set()
    if not schema.is_file():
        return tags
    in_section = False
    for line in schema.read_text(encoding="utf-8-sig").splitlines():
        if line.startswith("## "):
            if in_section:
                break
            in_section = line.rstrip() == "## タグ分類"
        elif in_section:
            stripped = line.strip()
            if not stripped.startswith("- "):
                continue
            entry = stripped[2:].strip()
            if not entry or entry.startswith("<!--"):
                continue
            quoted = re.search(r"`([^`]+)`", entry)
            tags.add(quoted[1] if quoted else entry.split()[0])
    return tags


def text_values(value) -> list:
    """文字列またはリストから、空でない文字列を取り出す。"""
    return [item for item in (value if isinstance(value, list) else [value])
            if isinstance(item, str) and item]


def lint_records(records: list, root: Path, schema: Path, stale_days: int) -> list:
    """ファイルとストアに共通するページの警告を返す。"""
    warnings = []
    tags = registered_tags(schema)
    today = date.today()
    titles_by_name = defaultdict(list)
    aliases_by_name = defaultdict(list)

    for path, meta in records:
        for source in text_values(meta.get("sources")):
            if SOURCE_URL.match(source):
                continue
            normalized = source.replace("\\", "/")
            if ("/" in normalized or Path(normalized).suffix.lower() in SOURCE_SUFFIXES) \
                    and not (root / normalized).exists():
                warnings.append(f"[WARN] 出典が見つかりません: {path} → {source}")

        verified = meta.get("last_verified")
        if verified:
            try:
                age = (today - date.fromisoformat(str(verified))).days
            except ValueError:
                pass
            else:
                if age > stale_days:
                    warnings.append(f"[WARN] 陳腐化の疑い: {path} (last_verified: {verified}、{age}日前)")

        for tag in text_values(meta.get("tags")):
            if tags and tag not in tags:
                warnings.append(f"[WARN] 未登録タグ: {path} → {tag}（SCHEMA.md のタグ分類にありません）")

        title = meta.get("title")
        aliases = dict.fromkeys(text_values(meta.get("aliases")))
        if isinstance(title, str) and title:
            for other in titles_by_name[title]:
                warnings.append(f"[WARN] タイトルの重複: {title} ({other}, {path})")
            if title not in aliases:
                for other in aliases_by_name[title]:
                    warnings.append(f"[WARN] 別名の衝突: {title} ({other}, {path})")
        for alias in aliases:
            others = dict.fromkeys([*titles_by_name[alias], *aliases_by_name[alias]])
            for other in others:
                warnings.append(f"[WARN] 別名の衝突: {alias} ({other}, {path})")
        if isinstance(title, str) and title:
            titles_by_name[title].append(path)
        for alias in aliases:
            aliases_by_name[alias].append(path)
    return warnings


# 表の中では区切りを \| と書く（[[題\|表示名]]）。この \ は題に含めない。
_WIKILINK = re.compile(r"\[\[([^\]|#]+?)(?:#[^\]]*|\\?\|[^\]]*)?\]\]")


def outgoing_titles(body: str) -> list:
    """本文中の [[リンク]] からリンク先の題（末尾のファイル名部分）を重複なく返す。"""
    titles = []
    for match in _WIKILINK.findall(body):
        title = re.sub(r"\.md$", "", match.strip().replace("\\", "/").rsplit("/", 1)[-1], flags=re.I)
        if title and title not in titles:
            titles.append(title)
    return titles


def lint_sources(root: Path) -> list:
    """保存済み Markdown ソースの本文をハッシュと照合する。"""
    warnings = []
    for path in sorted(sources_dir(root).glob("*")):
        if not path.is_file() or path.suffix.lower() not in (".md", ".markdown"):
            continue
        relative = path.relative_to(root)
        try:
            meta, body = parse_note(path.read_bytes().decode("utf-8-sig"))
        except (ValueError, UnicodeError, OSError):
            warnings.append(f"[WARN] フロントマターを解析できません: {relative}")
            continue
        if "sha256" in meta and str(meta["sha256"]) != sha256(body.encode("utf-8")).hexdigest():
            warnings.append(f"[WARN] ソース改変の疑い: {relative} (sha256 が本文と一致しません)")
    return warnings


_HISTORY = re.compile(
    r"移した|移動済み|移動した|削除済み|削除した|旧パス|旧配置|移動して|廃止|"
    r"\b(?:obsolete|moved|deleted|formerly|renamed|removed|deprecated)\b", re.IGNORECASE)
_FENCE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")
_URL = re.compile(r"[a-zA-Z][\w+.-]*://[^\s`「」、。，）)\]]+")
# プレースホルダの前後だけをパスと誤認しないよう、候補全体を取り出して判定する。
_INLINE_TAG = re.compile(r"</?(?:code|em|strong|del|s|span|b|i)(?:\s+[^>]*)?>", re.I)
_DOMAIN = re.compile(r"^(?:www\.|(?:[a-z0-9-]+\.)+(?:com|org|net|io|jp|dev|edu|gov|co)(?=/))", re.I)
_TOKEN = re.compile(r"""("[^"]+"|'[^']+'|(?:[A-Za-z]:(?=[\\/]))?[^\s`"'“”‘’「」『』【】〈〉《》()（）\[\]|,，、。;；:：=！!]+)""")
_WINDOWS_ABSOLUTE = re.compile(r"(?:[A-Za-z]:/|//[^/]+/).+")
_RELATIVE = re.compile(
    r"(?:\.{1,2}/.+|(?:tools|\.github|\.goalie|atom|topic|sources|meta|wiki|docs|scripts|changelog)/.+"
    r"|[^/]+/(?:[^/]+/)*[^/]+\.(?:md|markdown|py|json|ya?ml|toml|txt|sh|ps1|bat|csv|html?|pdf|"
    r"rst|js|ts|css|xml|ini|cfg|png|jpe?g|svg|docx|xlsx|rs|go|tsx|jsx|vue|ipynb|gif|jsonl|gz|zip|tar|lock))", re.IGNORECASE)


_INLINE_CODE = re.compile(r"`([^`\n]+)`")


def path_candidates(text: str, *, frontmatter=False, exists=None):
    """フェンス内と移行履歴を除き、インラインコードも含めて調べる。

    exists を渡すと、インラインコードやフロントマターの値に書いた空白入りのパスが
    丸ごと実在するとき、空白で分けた断片を候補にしない。
    """
    fence = ""
    for line in text.splitlines():
        match = _FENCE.match(line)
        if fence:
            if match and match[1].startswith(fence) and not match[2].strip():
                fence = ""
            continue
        if match:
            fence = match[1]
            continue
        line = _URL.sub(" ", _WIKILINK.sub(" ", line))
        if _HISTORY.search(line):
            continue
        line = _INLINE_TAG.sub(" ", line).strip()
        if exists is not None:
            if frontmatter and _whole_path_exists(line.strip("`\"'"), exists):
                continue
            line = _INLINE_CODE.sub(
                lambda m: " " if _whole_path_exists(m[1], exists) else m[0], line)
        # 値全体がパスなら、ファイル名中の空白を保持する。
        if frontmatter and re.fullmatch(r"""[^\s"'<>]+[\\/][^"'<>]*\s[^"'<>\\/]+""", line):
            tokens = [line]
        else:
            tokens = _TOKEN.findall(line)
        for token in tokens:
            path = token.rstrip(".,:?").strip("\"'")
            for marker in ("**", "*", "~~"):
                if path.startswith(marker) and path.endswith(marker):
                    path = path[len(marker):-len(marker)]
                    break
            path = path.partition("#")[0].rstrip(".,:?")
            # ASCII パスに直結する日本語の説明だけを切り離す。
            path = re.sub(r"^[ぁ-ヿ一-龯]+(?=[a-zA-Z.~-])", "", path)
            path = re.sub(r"(?<=[a-zA-Z0-9_-])(?:です|[をにはがでへと])[ぁ-ヿ一-龯]*$", "", path)
            if re.search(r"[<>{}$*?…]|%\w+%|\.{3}", path):
                continue
            normalized = path.replace("\\", "/")
            if _DOMAIN.match(normalized):
                continue
            if (_WINDOWS_ABSOLUTE.fullmatch(normalized)
                    or re.fullmatch(r"~/.+", normalized)
                    or (re.fullmatch(r"/[^/]+/[^/].*", normalized) and _top_folder_exists(normalized))
                    or _RELATIVE.fullmatch(normalized)):
                yield path


def _top_folder_exists(path):
    """`/api/v1/users` のような URL パスを除くため、先頭のフォルダが実在するものだけを残す。"""
    try:
        return Path("/" + path.split("/")[1]).is_dir()
    except OSError:
        return False


def _whole_path_exists(text, exists):
    """空白を含むパスらしい文字列が丸ごと実在するか。"""
    text = text.strip()
    return bool(re.search(r"\s", text) and re.search(r"[\\/]", text) and exists(text))


def string_values(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from string_values(item)
    elif isinstance(value, dict):
        for item in value.values():
            yield from string_values(item)


def lint_paths(root, relative, meta, body, path_roots):
    """同じページの同じパスは一度だけ警告する。"""
    bases = (root, Path.cwd(), root / relative.parent, *path_roots)

    def whole_exists(path):
        normalized = path.replace("\\", "/")
        target = Path(normalized)
        if normalized.startswith("~/"):
            target = target.expanduser()
        try:
            if target.is_absolute() or path.startswith("/"):
                return target.exists()
            return any((base / target).exists() for base in bases)
        except OSError:
            return False

    candidates = list(path_candidates(body, exists=whole_exists))
    if isinstance(meta, dict):
        for key, value in meta.items():
            if key != "sources":
                for text in string_values(value):
                    candidates.extend(path_candidates(text, frontmatter=True, exists=whole_exists))
    warnings = []
    for path in dict.fromkeys(candidates):
        normalized = path.replace("\\", "/")
        if _WINDOWS_ABSOLUTE.fullmatch(normalized) and os.name != "nt":
            continue
        target = Path(normalized)
        if normalized.startswith("~/"):
            target = target.expanduser()
        targets = [target] if target.is_absolute() or path.startswith("/") else [base / target for base in bases]
        for candidate in targets:
            try:
                if candidate.exists():
                    break
            except OSError:
                # 長すぎる名前などで確認できなくても、他の候補の検査を続ける。
                continue
        else:
            warnings.append(f"[WARN] 古いパス候補: {relative} → {path}"
                            "（使う前に作業フォルダを一覧して現在の場所を確かめること。分からなければ作らずに聞くこと）")
    return warnings


def lint_store(config: dict, fix: bool, stale_days: int = DEFAULT_STALE_DAYS,
               path_roots=()) -> None:
    root = require_store_root(config)
    pages = store_pages(config, include_unknown=True)
    index_links = get_index_links(root)
    index_text = index_text_of(root)
    warnings = []
    unlisted = []
    records = []
    titles = Counter(page["title"] for page in pages)
    known_titles = None
    for page in pages:
        title = page["title"]
        path = Path(page["path"]).relative_to(root)
        selector = note_selector(page)
        if not in_index(title, index_links, index_text):
            warnings.append(f"[WARN] 孤立ページ: {path} (index.mdに未登録)")
            unlisted.append(page)

        if titles[title] > 1:
            # タイトル指定で一意に取得できない場合は、一覧の実ファイルで識別する。
            if page.get("id"):
                note = store_call(config, "get", f"--id={page['id']}")
            else:
                try:
                    meta, body = parse_note((root / path).read_text(encoding="utf-8-sig"))
                except (ValueError, UnicodeError, OSError):
                    warnings.append(f"[WARN] フロントマターを解析できません: {path}")
                    continue
                note = {"frontmatter": meta, "body": body}
            if known_titles is None:
                known_titles = {str(item["title"]).casefold() for item in store_call(config, "list") if item["title"]}
            broken = [link for link in outgoing_titles(note["body"]) if link.casefold() not in known_titles]
        else:
            broken = store_call(config, "links", selector)["broken"]
            note = store_call(config, "get", selector)
        for link in broken:
            warnings.append(f"[WARN] リンク切れ: {path} → [[{link}]] ({link}.md が存在しない)")
        length = len(note["body"].strip())
        if length < EMPTY_PAGE_THRESHOLD:
            warnings.append(f"[WARN] 短小ページ: {path} (本文 {length} 文字)")
        warnings.extend(lint_paths(root, path, note["frontmatter"], note["body"], path_roots))
        records.append((path, note["frontmatter"]))
    warnings.extend(lint_records(records, root, root / "SCHEMA.md", stale_days))
    warnings.extend(lint_sources(root))
    if warnings:
        print("\n".join(warnings))
        print(f"\nエラー: 0, 警告: {len(warnings)}, 情報: 0")
    else:
        print("[OK] すべてのチェックをパスしました")
    if fix and unlisted:
        today = date.today().isoformat()
        index = root / "index.md"
        text = index.read_text(encoding="utf-8") if index.exists() else INDEX_TEMPLATE.format(today=today)
        categories = {kind: category for category, kind in WIKI_KINDS.items()}
        for page in unlisted:
            category = categories.get(page["kind"], page["kind"])
            link = f"[[{page['title']}]]"
            line = f"- {link}\n"
            updated = insert_into_section(text, category, line)
            text = updated if updated is not None else f"{text.rstrip()}\n\n## {category}\n\n{line}"
            print(f"  追加: {link} → {category}")
        text = re.sub(r"最終更新: \d{4}-\d{2}-\d{2}", f"最終更新: {today}", text)
        index.write_text(text, encoding="utf-8")
        print(f"[OK] index.md を更新しました: {index}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Wiki の整合性チェック")
    parser.add_argument("--fix", action="store_true", help="修正可能な問題を自動修正する")
    parser.add_argument("--stale-days", type=int, default=DEFAULT_STALE_DAYS,
                        help="陳腐化を警告するまでの日数（既定: 180）")
    parser.add_argument("--path-root", type=Path, action="append", default=[], metavar="DIR",
                        help="相対パスの確認先を追加する（複数指定可）")
    args = parser.parse_args()
    for directory in args.path_root:
        if not directory.is_dir():
            parser.error(f"--path-root に実在するディレクトリを指定してください: {directory}")

    # 設定は引数を解釈したあとに読む（未初期化でも --help は出せるように）
    config = load_config_or_exit()
    if store_mode(config):
        try:
            lint_store(config, args.fix, args.stale_days, args.path_root)
        except RuntimeError as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
            sys.exit(1)
        return
    wiki_root = resolve_wiki_root(config)

    pages = collect_wiki_pages(wiki_root)
    index_links = get_index_links(wiki_root)
    registered_text = index_text_of(wiki_root)

    # 解析に失敗したページもリンク先として扱う。
    all_stems = {path.stem for _, _, path in pages}

    warnings = []
    infos = []
    errors = []
    if any(path.relative_to(wiki_root).parts[0] == "wiki" for _, _, path in pages):
        warnings.append(
            "[WARN] 旧レイアウト: wiki/atoms・wiki/topics は v2 レイアウト（atom/・topic/）への移行が推奨されます"
            "（python scripts/wiki_migrate.py で移行できます）"
        )

    orphan_pages = []
    records = []
    for cat, kind, page_path in pages:
        relative = page_path.relative_to(wiki_root)
        try:
            text = page_path.read_text(encoding="utf-8-sig")
            meta, body = parse_note(text)
        except (ValueError, UnicodeError, OSError):
            warnings.append(f"[WARN] フロントマターを解析できません: {relative}")
            continue
        if not in_index(page_path.stem, index_links, registered_text):
            warnings.append(f"[WARN] 孤立ページ: {relative} (index.mdに未登録)")
            orphan_pages.append((cat, page_path))
        for link in sorted(set(outgoing_titles(body)) - all_stems):
            warnings.append(f"[WARN] リンク切れ: {relative} → [[{link}]] ({link}.md が存在しない)")
        warnings.extend(lint_paths(wiki_root, relative, meta, body, args.path_root))
        length = len(body.strip())
        if length < EMPTY_PAGE_THRESHOLD:
            warnings.append(f"[WARN] 短小ページ: {relative} (本文 {length} 文字)")
        if "kind" not in meta:
            warnings.append(f"[WARN] kind がありません: {relative}")
        elif meta["kind"] != kind:
            warnings.append(f"[WARN] kind が配置と一致しません: {relative} (kind: {meta['kind']}, 配置: {kind})")
        records.append((relative, meta))

    warnings.extend(lint_records(records, wiki_root, wiki_root / "SCHEMA.md", args.stale_days))
    warnings.extend(lint_sources(wiki_root))

    # ---- 結果表示 ----
    all_messages = errors + warnings + infos
    if not all_messages:
        print("[OK] すべてのチェックをパスしました")
    else:
        for msg in all_messages:
            print(msg)
        print()
        print(f"エラー: {len(errors)}, 警告: {len(warnings)}, 情報: {len(infos)}")

    # ---- --fix: 孤立ページを index.md に追加 ----
    if args.fix and orphan_pages:
        print("\n--fix: 孤立ページを index.md に追加します...")
        index_path = wiki_root / "index.md"
        today = date.today().isoformat()
        index_text = (index_path.read_text(encoding="utf-8") if index_path.exists()
                      else INDEX_TEMPLATE.format(today=today))

        for cat, page_path in orphan_pages:
            link = f"[[{page_path.stem}]]"
            updated = insert_into_section(index_text, cat, f"- {link}\n")
            if updated is not None:
                index_text = updated
                print(f"  追加: {link} → {cat}")
            else:
                print(f"  [SKIP] セクション '{cat}' が見つかりません")

        index_text = re.sub(
            r"最終更新: \d{4}-\d{2}-\d{2}",
            f"最終更新: {today}",
            index_text,
        )
        index_path.write_text(index_text, encoding="utf-8")
        print(f"[OK] index.md を更新しました")

    if errors:
        sys.exit(1)


if __name__ == "__main__":
    main()
