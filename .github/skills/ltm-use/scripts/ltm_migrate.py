#!/usr/bin/env python3
"""legacy home の記憶をコピーし、検証後に保存先を切り替える。"""

import argparse
from collections import defaultdict
from pathlib import Path
import re
import shutil
import sys
from tempfile import TemporaryDirectory

import build_index
from knowledge_store import convert, note_path, parse_note, render_note
import memory_utils
import store_backend


def stage(source: Path, staging: Path) -> dict:
    titles = defaultdict(list)
    ids = defaultdict(list)
    expected = {}
    for filename, _ in memory_utils.iter_memory_files(str(source), resolve_categories=False):
        path = Path(filename)
        meta, body = parse_note(convert(path, "ltm"))
        meta.setdefault("ltm", {})
        relative = path.relative_to(source)
        if len(relative.parts) > 1:
            meta["category"] = relative.parts[0]
        if (not re.fullmatch(r"mem-\d{8}-\d{3}", str(meta["id"]))
                or meta["status"] not in {"active", "archived", "deprecated"}):
            raise RuntimeError(f"id または status が不正です: {path}")
        title = meta["title"]
        titles[title].append(str(relative))
        ids[meta["id"]].append(str(relative))
        target = note_path(staging, "memory", title)
        expected[target] = (meta, body)
    duplicates = [f"{title}: {', '.join(paths)}" for title, paths in titles.items() if len(paths) > 1]
    if duplicates:
        raise RuntimeError("題が重複しています\n" + "\n".join(duplicates))
    duplicates = [f"{note_id}: {', '.join(paths)}" for note_id, paths in ids.items() if len(paths) > 1]
    if duplicates:
        raise RuntimeError("移行元の記憶 ID が重複しています\n" + "\n".join(duplicates))
    for target, (meta, body) in expected.items():
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(render_note(meta, body), encoding="utf-8")
    return expected


def verify(staging: Path, expected: dict) -> None:
    config = {"backend": "folder", "store_root": str(staging)}
    derived_index = staging.with_name("index")

    def call(*args):
        return store_backend.store_call(config, {}, *args, derived_index=derived_index)

    if len(call("list", "--kind", "memory")) != len(expected):
        raise RuntimeError("変換後の memory 件数が一致しません")
    for path, (meta, body) in expected.items():
        hits = call("search", f"--query={meta['title']}", "--kind", "memory",
                    "--limit", str(len(expected)))
        if not any(Path(hit["path"]) == path for hit in hits):
            raise RuntimeError(f"検索回帰: {path.name} が見つかりません")
        note = call("get", f"--id={meta['id']}")
        if Path(note["path"]) != path or note["frontmatter"] != meta or note["body"] != body:
            raise RuntimeError(f"取得結果が変換結果と一致しません: {path.name}")


def check_destination(expected: dict, destination: Path, registry: dict,
                      config: dict, derived_index: Path) -> None:
    if destination.is_symlink():
        raise RuntimeError(f"移行先がシンボリックリンクです: {destination}")
    for source in expected:
        target = destination / source.name
        if target.exists() or target.is_symlink():
            raise RuntimeError(f"移行先に既存ファイルがあります: {target}")
    if not expected or not destination.parent.is_dir():
        return

    # get --id が引ける範囲は memory/ に限らない。実際のバックエンドの一覧で照合する。
    incoming = {meta["id"]: path.name for path, (meta, _) in expected.items()}
    for note in store_backend.store_call(config, registry, "list", derived_index=derived_index):
        note_id = note.get("id")
        if not isinstance(note_id, str):
            continue
        normalized_id = note_id.strip().casefold()
        if normalized_id in incoming:
            raise RuntimeError(f"移行先に同じ記憶 ID があります: {normalized_id} "
                               f"({incoming[normalized_id]} / {note['path']})")


def publish(expected: dict, destination: Path, registry: dict, config: dict) -> None:
    targets = [(source, destination / source.name) for source in expected]
    created = []
    try:
        for source, target in targets:
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as output:
                created.append(target)
                with source.open("rb") as stream:
                    shutil.copyfileobj(stream, output)
        if memory_utils.load_registry() != registry:
            raise RuntimeError("移行中にレジストリの設定が変更されました")
        memory_utils.save_config(config)
    except (OSError, RuntimeError):
        for target in reversed(created):
            target.unlink(missing_ok=True)
        try:
            destination.rmdir()
        except OSError:
            pass
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", choices=["folder", "obsidian"])
    parser.add_argument("--to", type=Path, help="folder の移行先（既定: memory/home-store）")
    parser.add_argument("--vault", type=Path, help="obsidian の移行先の Vault（既定: 設定済みの Vault）")
    parser.add_argument("--wiki-dir", help="Vault 内の Wiki のフォルダ（既定: llm-wiki）")
    parser.add_argument("--dry-run", action="store_true", help="変換と検証のみ")
    args = parser.parse_args()
    try:
        registry = memory_utils.load_registry()
        config = {**memory_utils.DEFAULT_CONFIG,
                  **(registry.get("skill_configs", {}).get("ltm-use") or {})}
        if store_backend.store_mode(config):
            raise RuntimeError("ltm-use は既にストア経由モードです")
        source = Path(memory_utils.SCOPE_DIRS["home"]).resolve()
        if not source.is_dir():
            raise RuntimeError(f"移行元がありません: {source}")
        if args.backend:
            config["backend"] = args.backend
        if args.vault:
            vault = args.vault.expanduser().resolve()
            if not vault.is_dir():
                raise RuntimeError(f"Vault のフォルダがありません: {vault}")
            config["vault"] = str(vault)
        if args.wiki_dir:
            config["wiki_dir"] = args.wiki_dir
        backend = store_backend.resolve_backend(config, registry)
        config["backend"] = backend
        if backend == "folder":
            if args.vault or args.wiki_dir:
                raise RuntimeError("--vault と --wiki-dir は obsidian バックエンド専用です")
            config["store_root"] = str((args.to or source.with_name("home-store")).expanduser().resolve())
        elif args.to:
            raise RuntimeError("--to は folder バックエンド専用です")
        root = store_backend.resolve_store_root(config, registry)
        destination = root / "memory"
        if destination.resolve().is_relative_to(source) or source.is_relative_to(destination.resolve()):
            raise RuntimeError("移行元と移行先は重ならないディレクトリを指定してください")

        with TemporaryDirectory() as temporary:
            staging = Path(temporary).resolve() / "store"
            expected = stage(source, staging)
            verify(staging, expected)
            check_destination(expected, destination, registry, config, staging.with_name("destination-index"))
            if not args.dry_run:
                if memory_utils.load_registry() != registry:
                    raise RuntimeError("検証中にレジストリの設定が変更されました")
                publish(expected, destination, registry, config)
        print(f"[OK] 検証完了（memory: {len(expected)} 件）")
        if not args.dry_run:
            print(f"[OK] ltm-use の保存先を切り替えました: {destination}")
            try:
                build_index.full_rebuild(str(destination))
            except Exception as exc:
                print(f"[WARN] 索引を構築できませんでした: {exc}", file=sys.stderr)
                print("手動で再構築するには python scripts/build_index.py を実行してください。",
                      file=sys.stderr)
            else:
                print("[OK] 記憶索引を構築しました")
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        parser.exit(1, f"[ERROR] {exc}\n")


if __name__ == "__main__":
    main()
