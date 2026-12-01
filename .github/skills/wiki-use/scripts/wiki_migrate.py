#!/usr/bin/env python3
"""旧 Wiki をフォルダストアへコピーし、検証後に設定を切り替える。"""

import argparse
import json
import re
import shutil
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from wiki_ingest import write_store_index
from wiki_utils import (WIKI_KINDS, load_config, resolve_wiki_root, save_config,
                        store_call, store_mode, store_process)


def copy_pages(source: Path, staging: Path, config: dict) -> dict:
    """変換した本文とメタ情報を保持し、旧ファイル名のリンクを移し替える。"""
    expected = {kind: [] for kind in WIKI_KINDS.values()}
    converted = []
    targets = {}
    stems = {}
    for category, kind in WIKI_KINDS.items():
        for path in sorted((source / "wiki" / category).glob("*.md")):
            markdown = store_process(config, "convert", "--from", "wiki", "--file", str(path))
            header, body = markdown[4:].split("\n---\n", 1)
            match = re.search(r"^title: (.*)$", header, re.MULTILINE)
            title = json.loads(match[1]) if match else None
            if (not isinstance(title, str) or not title or title.strip() != title
                    or title in {".", ".."} or re.search(r'[<>:"/\\|?*\x00-\x1f]', title)):
                raise RuntimeError(f"題をファイル名として使用できません: {path}")
            relative = Path(kind) / f"{title}.md"
            if relative in expected[kind]:
                raise RuntimeError(f"変換先のファイル名が重複しています: {relative}")
            expected[kind].append(relative)
            targets[f"{category}/{path.stem}"] = title
            stems.setdefault(path.stem, set()).add(title)
            converted.append((staging / relative, header, body))

    def migrate_link(match):
        original, suffix = match.groups()
        target = original.strip().replace("\\", "/").removesuffix(".md")
        title = targets.get(target.removeprefix("wiki/"))
        if title is None:
            choices = stems.get(target.rsplit("/", 1)[-1], set())
            if len(choices) == 1:
                title = next(iter(choices))
        return f"[[{title or original}{suffix}]]"

    for path, header, body in converted:
        path.parent.mkdir(parents=True, exist_ok=True)
        body = re.sub(r"\[\[([^\]#|]+)([^\]]*)\]\]", migrate_link, body)
        path.write_text(f"---\n{header}\n---\n{body}", encoding="utf-8")
    return expected


def verify(staging: Path, config: dict, expected: dict) -> None:
    for kind, paths in expected.items():
        notes = store_call(config, "list", "--kind", kind)
        if len(notes) != len(paths):
            raise RuntimeError(f"{kind} の件数が一致しません: {len(paths)} → {len(notes)}")
        for path in paths:
            hits = store_call(config, "search", f"--query={path.stem}",
                              "--kind", kind, "--limit", str(len(paths)))
            if not any(hit["path"] == str(staging / path) for hit in hits):
                raise RuntimeError(f"検索回帰: {path} が見つかりません")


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
    if not (source / "wiki").is_dir():
        raise RuntimeError(f"移行元の wiki/ がありません: {source}")
    if destination.is_relative_to(source) or source.is_relative_to(destination):
        raise RuntimeError("移行元と移行先は重ならないディレクトリを指定してください")
    if destination.exists() and not destination.is_dir():
        raise RuntimeError(f"移行先はディレクトリではありません: {destination}")
    if any(path.is_file() for path in destination.rglob("*.md")
           if path.relative_to(destination).parts[0] not in {"meta", "SCHEMA.md", "index.md"}):
        raise RuntimeError(f"移行先には既にノートがあります: {destination}")

    with TemporaryDirectory() as temporary:
        staging = Path(temporary) / "store"
        staging.mkdir()
        store = {"backend": "folder", "store_root": str(staging),
                 "_index_dir": str(Path(temporary) / "index")}
        expected = copy_pages(source, staging, store)
        for original, target in (("SCHEMA.md", "SCHEMA.md"), ("log.md", "meta/log.md"),
                                 ("wiki/meta/hot.md", "meta/hot.md"),
                                 ("wiki/meta/queries.md", "meta/queries.md")):
            if (source / original).is_file():
                (staging / target).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source / original, staging / target)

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
