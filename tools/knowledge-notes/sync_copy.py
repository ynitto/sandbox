#!/usr/bin/env python3
"""正本 knowledge_notes.py を goalie 側へ写す（goalie はウィザードで自分のフォルダのモジュールだけを入れるため）。

    python3 tools/knowledge-notes/sync_copy.py          # 写す
    python3 tools/knowledge-notes/sync_copy.py --check  # 写しが正本と同じか確かめる（CI）
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE / "knowledge_notes.py"
COPIES = (HERE.parent / "goalie" / "knowledge_notes.py",)


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    data = SOURCE.read_bytes()
    stale = [copy for copy in COPIES if not copy.is_file() or copy.read_bytes() != data]
    if "--check" in argv:
        for copy in stale:
            print(f"写しが正本と違います: {copy}（python3 tools/knowledge-notes/sync_copy.py を実行してください）")
        return 1 if stale else 0
    for copy in stale:
        copy.write_bytes(data)
        print(f"写しました: {copy}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
