#!/usr/bin/env python3
"""共通 CLI の正本を配布先へ同期する。"""
import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SOURCE = Path(".github/lib/knowledge/knowledge_store.py")
SKILLS = ("ltm-use", "wiki-use", "obsidian-use", "moltbook-use")


def sync(root, check):
    try:
        original = (root / SOURCE).read_bytes()
    except OSError as exc:
        print(f"正本を読めません: {exc}")
        return 1
    failed = False
    for skill in SKILLS:
        relative = Path(".github/skills") / skill / "scripts" / SOURCE.name
        target = root / relative
        try:
            if check:
                if target.read_bytes() != original:
                    print(f"正本と不一致: {relative.as_posix()}")
                    failed = True
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(original)
        except OSError as exc:
            print(f"{relative.as_posix()}: {exc.strerror}")
            failed = True
    if check and not failed:
        print("knowledge_store.py の同期コピー4件が一致しています")
    return int(failed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="書き込まずに一致を検証する")
    return sync(ROOT, parser.parse_args().check)


if __name__ == "__main__":
    raise SystemExit(main())
