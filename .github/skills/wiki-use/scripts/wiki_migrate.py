#!/usr/bin/env python3
"""Wiki をフォルダストアへコピーし、検証後に設定を切り替える。"""

import argparse
import re
import shutil
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from knowledge_store import convert, parse_note, render_note
from wiki_ingest import write_store_index
from wiki_utils import (WIKI_KINDS, load_config, page_dirs, resolve_wiki_root, save_config,
                        store_call, store_mode)



# A code example can spell an old wiki link literally. Rewrite only prose;
# fenced blocks and inline code spans retain their original text.
_LINK = re.compile(r"\[\[([^\]#|]+?)(#[^\]]*|\\?\|[^\]]*|)\]\]")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})([^\r\n]*)")
_TICKS = re.compile(r"`+")


def inline_code_spans(text: str):
    """Matched equal-length backtick runs; an escaped opener is literal."""
    runs = list(_TICKS.finditer(text))
    next_of_length, closing = {}, {}
    for index in range(len(runs) - 1, -1, -1):
        length = len(runs[index][0])
        if length in next_of_length:
            closing[index] = next_of_length[length]
        next_of_length[length] = index
    index = 0
    while index < len(runs):
        start = runs[index].start()
        preceding = start
        while preceding and text[preceding - 1] == "\\":
            preceding -= 1
        if (start - preceding) % 2 == 0 and index in closing:
            index = closing[index]
            yield start, runs[index].end()
        index += 1


def rewrite_links(body: str, replace) -> str:
    def prose(text):
        parts = []
        # Code spans may cross a soft line break, but not a paragraph break.
        for paragraph in re.split(r"(\r?\n[ \t]*\r?\n)", text):
            pos = 0
            for start, end in inline_code_spans(paragraph):
                parts.append(_LINK.sub(replace, paragraph[pos:start]))
                parts.append(paragraph[start:end])
                pos = end
            parts.append(_LINK.sub(replace, paragraph[pos:]))
        return "".join(parts)

    output, pending = [], []
    fence = None
    for line in body.splitlines(keepends=True):
        marker = _FENCE.match(line)
        if fence is not None:
            output.append(line)
            if (marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence)
                    and not marker[2].strip()):
                fence = None
        elif marker and (marker[1][0] == "~" or "`" not in marker[2]):
            output.append(prose("".join(pending)))
            pending.clear()
            output.append(line)
            fence = marker[1]
        else:
            pending.append(line)
    output.append(prose("".join(pending)))
    return "".join(output)


def copy_pages(source: Path, staging: Path) -> dict:
    """変換した本文とメタ情報を保持し、旧ファイル名のリンクを移し替える。"""
    expected = {kind: {} for kind in WIKI_KINDS.values()}
    targets = {}
    stems = {}
    for _, kind, directory in page_dirs(source):
        for path in sorted(directory.glob("*.md")):
            meta, body = parse_note(convert(path, "wiki"))
            title = meta.get("title")
            if (not isinstance(title, str) or not title or title.strip() != title
                    or title in {".", ".."} or re.search(r'[<>:"/\\|?*\x00-\x1f]', title)):
                raise RuntimeError(f"題をファイル名として使用できません: {path}")
            relative = Path(kind) / f"{title}.md"
            if relative in expected[kind]:
                raise RuntimeError(f"変換先のファイル名が重複しています: {relative}")
            expected[kind][relative] = (meta, body)
            target = path.relative_to(source).with_suffix("").as_posix()
            targets[target.removeprefix("wiki/")] = title
            stems.setdefault(path.stem, set()).add(title)

    def migrate_link(match):
        original, suffix = match.groups()
        target = original.strip().replace("\\", "/").removesuffix(".md")
        title = targets.get(target.removeprefix("wiki/"))
        if title is None and "/" not in target:
            choices = stems.get(target, set())
            if len(choices) == 1:
                title = next(iter(choices))
        return f"[[{title or original}{suffix}]]"

    for paths in expected.values():
        for relative, (meta, body) in paths.items():
            path = staging / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            # 表の中の区切り \| は題に含めず、そのまま残す。
            body = rewrite_links(body, migrate_link)
            path.write_text(render_note(meta, body), encoding="utf-8")
            paths[relative] = (meta, body)
    return expected


def verify(staging: Path, config: dict, expected: dict) -> None:
    notes = store_call(config, "list")
    for kind, paths in expected.items():
        count = sum(note["kind"] == kind for note in notes)
        if count != len(paths):
            raise RuntimeError(f"{kind} の件数が一致しません: {len(paths)} → {count}")
        for path, (meta, body) in paths.items():
            title = meta["title"]
            target = (staging / path).resolve()
            hits = store_call(config, "search", f"--query={title}",
                              "--kind", kind, "--limit", str(len(paths)))
            if not any(Path(hit["path"]).resolve() == target for hit in hits):
                raise RuntimeError(f"検索回帰: {path} が見つかりません")
            note = store_call(config, "get", f"--title={title}")
            if (Path(note["path"]).resolve() != target or note["body"] != body
                    or any(note["frontmatter"].get(key) != meta.get(key)
                           for key in ("title", "kind", "summary"))):
                raise RuntimeError(f"取得結果が変換結果と一致しません: {path}")


def publish(staging: Path, destination: Path) -> None:
    """検証済みファイルを既存ファイルに上書きせずに配置する。"""
    paths = [(path, destination / path.relative_to(staging))
             for path in sorted(staging.rglob("*")) if path.is_file()]
    for source, target in paths:
        if not target.resolve().is_relative_to(destination) or target.is_symlink():
            raise RuntimeError(f"移行先にシンボリックリンクがあります: {target}")
        if target.exists() and (not target.is_file() or target.read_bytes() != source.read_bytes()):
            raise RuntimeError(f"移行先に既存ファイルがあります: {target}")
    created = []
    try:
        for source, target in paths:
            if target.exists():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as output:
                created.append(target)
                with source.open("rb") as input_file:
                    shutil.copyfileobj(input_file, output)
    except OSError:
        for path in reversed(created):
            path.unlink(missing_ok=True)
        raise


def migrate(config: dict, destination: Path, dry_run: bool) -> None:
    if store_mode(config):
        raise RuntimeError("wiki-use は既にストア経由モードです")
    source = resolve_wiki_root(config).resolve()
    if not any((source / "wiki" / category).is_dir() or (source / kind).is_dir()
               for category, kind in WIKI_KINDS.items()):
        raise RuntimeError(f"移行元のページ配置がありません: {source}")
    if destination.is_relative_to(source) or source.is_relative_to(destination):
        raise RuntimeError("移行元と移行先は重ならないディレクトリを指定してください")
    if destination.exists() and not destination.is_dir():
        raise RuntimeError(f"移行先はディレクトリではありません: {destination}")
    if any(path.is_file() for path in destination.rglob("*.md")
           if path.relative_to(destination).parts[0] not in {"meta", "SCHEMA.md", "index.md"}):
        raise RuntimeError(f"移行先には既にノートがあります: {destination}")

    # v2 レイアウトでは sources/ も Wiki の一部なので移行対象に含める
    # （ページの sources 参照を移行先でも生かすため）。旧レイアウトでは従来どおり対象外。
    copies_sources = ((source / "atom").is_dir() or (source / "topic").is_dir()) \
        and (source / "sources").is_dir()
    excluded = [path.relative_to(source) for path in source.iterdir()
                if path.name not in {"wiki", "SCHEMA.md", "index.md", "log.md",
                                     "atom", "topic", "meta"}
                and not (copies_sources and path.name == "sources")]
    if (source / "wiki").is_dir():
        excluded.extend(path.relative_to(source) for path in (source / "wiki").iterdir()
                        if path.name not in {*WIKI_KINDS, "meta"})
    meta_names = ("hot.md", "queries.md")
    if (source / "meta").is_dir():
        excluded.extend(path.relative_to(source) for path in (source / "meta").iterdir()
                        if path.is_file() and path.name not in meta_names)

    with TemporaryDirectory() as temporary:
        staging = Path(temporary) / "store"
        staging.mkdir()
        store = {"backend": "folder", "store_root": str(staging),
                 "_index_dir": str(Path(temporary) / "index")}
        expected = copy_pages(source, staging)
        meta_files = [(f"wiki/meta/{name}" if (source / "wiki" / "meta" / name).is_file()
                       else f"meta/{name}", f"meta/{name}") for name in meta_names]
        for original, target in (("SCHEMA.md", "SCHEMA.md"), ("log.md", "meta/log.md"),
                                 *meta_files):
            if (source / original).is_file():
                (staging / target).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source / original, staging / target)
        if copies_sources:
            for path in sorted((source / "sources").rglob("*")):
                if path.is_file():
                    target = staging / path.relative_to(source)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(path, target)

        verify(staging, store, expected)
        write_store_index(staging, store)
        if not dry_run:
            if load_config() != config:
                raise RuntimeError("検証中に wiki-use の設定が変更されました")
            publish(staging, destination)
            save_config({**config, "backend": "folder", "store_root": str(destination)})
    counts = ", ".join(f"{kind}: {len(paths)} 件" for kind, paths in expected.items())
    print(f"[OK] 検証完了（{counts}）")
    if not dry_run:
        print(f"[OK] wiki-use の保存先を切り替えました: {destination}")

    if excluded:
        print("[WARN] 移行対象外として残したもの")
        for path in sorted(excluded):
            print(f"  - {path}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--to", type=Path, help="移行先（既定: <wiki_root>-store）")
    parser.add_argument("--dry-run", action="store_true", help="一時フォルダで変換と検証だけを行う")
    args = parser.parse_args()
    try:
        config = load_config()
        if store_mode(config):
            raise RuntimeError("wiki-use は既にストア経由モードです")
        source = resolve_wiki_root(config).resolve()
        destination = args.to or source.with_name(source.name + "-store")
        migrate(config, destination.expanduser().resolve(), args.dry_run)
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
