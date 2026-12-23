"""過去の資料を、インテークやモデルに流さず Wiki の原文領域へコピーする。"""
from __future__ import annotations

import argparse
import filecmp
import json
import os
from pathlib import Path
import stat
import sys
import tempfile

import intake
import intake_archive
import runner


def wiki_for(hub: Path) -> Path:
    try:
        data = json.loads((hub / intake_archive.ARCHIVE_CONFIG).read_text(encoding="utf-8-sig"))
        wiki = Path(data["intake"]["wiki"])
    except (KeyError, TypeError, OSError, ValueError) as exc:
        raise ValueError("ウィザードで Wiki の保存先を設定してください") from exc
    if not wiki.is_absolute():
        raise ValueError("Wiki は絶対パスで設定してください")
    return wiki.resolve()


def destination(wiki: Path, dest: str, visibility: str) -> Path:
    relative = Path(dest)
    if (not dest.strip() or relative.anchor or not relative.parts or
            any(part == ".." or part.startswith(".") for part in relative.parts)):
        raise ValueError("コピー先は sources/ からの相対フォルダを指定してください")
    if visibility not in {"shared", "private"}:
        raise ValueError("共有または非共有を明示してください")
    return wiki / ("sources" if visibility == "shared" else "private/sources") / relative


def safe_path(root: Path, target: Path) -> None:
    """リンク・ジャンクションでコピー先が別の場所に変わることを拒否する。"""
    if not target.resolve().is_relative_to(root.resolve()):
        raise ValueError("Wiki の外にコピーできません")
    for part in (target, *target.parents):
        if part == root.parent:
            break
        try:
            runner.artifact_stat(part, stat.S_ISREG if part == target and part.is_file() else stat.S_ISDIR)
        except FileNotFoundError:
            continue


def shareable(file: Path, markdown: bool) -> None:
    if markdown:
        loaded = intake._read(file)
        if loaded is None:
            raise ValueError("共有する Markdown の形式を確認できません")
        meta, _ = intake.parse_frontmatter(loaded[0])
        if meta.get("type") == "teams-chat" or intake.private_chat(meta.get("source", ""), meta.get("channel", "")):
            raise ValueError("Teams チャットは非共有を指定してください")


def source_files(src: Path):
    if src.is_file():
        yield src, Path(src.name)
        return
    runner.artifact_stat(src, stat.S_ISDIR)
    for folder, dirs, files in os.walk(src, followlinks=False):
        parent = Path(folder)
        dirs[:] = sorted(name for name in dirs if not name.startswith("."))
        for name in dirs:
            runner.artifact_stat(parent / name, stat.S_ISDIR)
        for name in sorted(files):
            if not name.startswith("."):
                path = parent / name
                yield path, path.relative_to(src)


def copy_plan(wiki: Path, src: Path, dest: str, visibility: str) -> list[tuple[Path, Path]]:
    if src.is_symlink() or not src.exists():
        raise ValueError("コピー元が無いかリンクです")
    src = src.resolve()
    target = destination(wiki, dest, visibility)
    safe_path(wiki, target)
    if src.is_relative_to(target.resolve()) or target.resolve().is_relative_to(src):
        raise ValueError("コピー元とコピー先が重なっています")
    if visibility == "shared" and src.is_relative_to((wiki / "private").resolve()):
        raise ValueError("非共有 Wiki から共有 Wiki へは直接インポートできません")
    rows = []
    for file, relative in source_files(src):
        if any(part.startswith(".") for part in relative.parts):
            continue  # .git や同期設定を資料としてコピーしない
        runner.artifact_stat(file, stat.S_ISREG)
        if not file.resolve().is_relative_to(src.parent if src.is_file() else src):
            raise ValueError("コピー元にリンクが含まれています")
        if visibility == "shared":
            shareable(file, file.suffix.lower() == ".md")
        out = target / relative
        safe_path(wiki, out)
        if out.exists() and (not out.is_file() or not filecmp.cmp(file, out, shallow=False)):
            raise ValueError("コピー先に内容が異なるファイルがあります。上書きしません")
        rows.append((file, out))
    return rows


def run(hub: Path, src: Path, dest: str, visibility: str, dry_run=False) -> dict:
    if (hub / ".goalie/wiki-migration.json").exists():
        raise ValueError("Wiki の移行中です。ウィザードで復元してください")
    wiki = wiki_for(hub)
    rows = copy_plan(wiki, src, dest, visibility)
    counts = {"新規": 0, "変更なし": 0}
    if dry_run:
        for _, out in rows:
            counts["変更なし" if out.exists() else "新規"] += 1
        return counts
    safe_path(wiki, wiki / "private")
    intake.ensure_gitignore(wiki, intake.WIKI_IGNORE)
    intake.ensure_gitignore(wiki / "private", intake.INBOX_IGNORE)
    for file, out in rows:
        safe_path(wiki, out)
        intake._subfolder(wiki, out.parent.relative_to(wiki).as_posix())
        if visibility == "private":
            intake.verify_private_git_path(out)
        if out.is_file():
            if not filecmp.cmp(file, out, shallow=False):
                raise ValueError("コピー先が変更されました。上書きしません")
            counts["変更なし"] += 1
            continue
        with tempfile.NamedTemporaryFile(dir=out.parent, prefix=".goalie-import-", delete=False) as stream:
            tmp = Path(stream.name)
        try:
            validated = runner.artifact_stat(file, stat.S_ISREG)
            with tmp.open("wb") as output:
                runner.source_digest(file, validated, validated.st_size, output)
            if visibility == "shared":
                shareable(tmp, file.suffix.lower() == ".md")
            runner.publish_new_file(tmp, out)
        finally:
            tmp.unlink(missing_ok=True)
        counts["新規"] += 1
    return counts


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="goalie intake import", description=__doc__)
    parser.add_argument("--dir", required=True, help="ハブ")
    parser.add_argument("--src", required=True, help="コピー元のファイルまたはフォルダ")
    parser.add_argument("--dest", required=True, help="sources/ からの相対フォルダ")
    parser.add_argument("--visibility", required=True, choices=("shared", "private"))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        counts = run(Path(args.dir), Path(args.src), args.dest, args.visibility, args.dry_run)
    except (OSError, ValueError) as exc:
        print(f"import: {exc}", file=sys.stderr)
        return 1
    print("import: " + "・".join(f"{key} {value}" for key, value in counts.items()))
    return 0
