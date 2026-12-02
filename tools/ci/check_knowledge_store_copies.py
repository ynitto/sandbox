#!/usr/bin/env python3
"""knowledge_store.py の配布コピーをバイト単位で検証する。"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CANONICAL = Path(".github/lib/knowledge/knowledge_store.py")
SKILLS = ("ltm-use", "wiki-use", "obsidian-use", "moltbook-use")


def main(root=ROOT):
    try:
        canonical = (root / CANONICAL).read_bytes()
    except OSError as exc:
        print(f"{CANONICAL.as_posix()}: {exc.strerror}")
        return 1

    errors = []
    for skill in SKILLS:
        relative = Path(".github/skills") / skill / "scripts" / CANONICAL.name
        target = root / relative
        try:
            if target.is_symlink():
                errors.append(f"シンボリックリンクを削除してから同期してください: {relative.as_posix()}")
            elif target.read_bytes() != canonical:
                errors.append(f"正本と不一致: {relative.as_posix()}")
        except OSError as exc:
            errors.append(f"{relative.as_posix()}: {exc.strerror}")
    if errors:
        print("\n".join(errors))
        print("python .github/lib/knowledge/sync_copies.py で同期してください")
        return 1
    print("knowledge_store.py の同期コピー4件が一致しています")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
