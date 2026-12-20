"""テスト用に、短い引数の並びからウィザードの初期値（setup_wizard.Options）を作る。

setup_wizard.py 自体はオプションを取らない（設定はウィザードの中で聞く）。テストは対話なしで値を渡すために、
この補助で Options を組み立てて setup_wizard.start に渡す。利用者向けの入口ではない。
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import setup_wizard  # noqa: E402


def parse(argv) -> setup_wizard.Options:
    parser = argparse.ArgumentParser()
    for flag in ("--check", "--dry-run", "--yes", "--test-request", "--no-obsidian"):
        parser.add_argument(flag, action="store_true")
    parser.add_argument("--stay", type=int)
    for flag in ("--root", "--intake-me", "--intake-allow"):
        parser.add_argument(flag, action="append")
    for flag in ("--restore", "--obsidian-vault", "--obsidian-wiki-dir", "--root-dir", "--hub", "--sync-dir",
                 "--artifact-dir", "--dagu-dir", "--intake-dir", "--teams-raw", "--mail-raw", "--change-watch-path",
                 "--goalie-path"):
        parser.add_argument(flag)
    parser.add_argument("--feed", choices=tuple(setup_wizard.FEED_MODES))
    # ハブをワークスペースにするか（既定は画面と同じく、する）。
    parser.add_argument("--workspace", dest="workspace", action="store_const", const=True, default=None)
    parser.add_argument("--no-workspace", dest="workspace", action="store_const", const=False)
    return setup_wizard.Options(**vars(parser.parse_args([str(value) for value in argv])))


def main(argv) -> int:
    """setup_wizard.main と同じ後始末で、渡した初期値のまま動かす。"""
    try:
        return setup_wizard.start(parse(argv))
    except (EOFError, KeyboardInterrupt):
        print("\n設定を中断しました。", file=sys.stderr)
        return 130
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    # setup_wizard.py の起動と同じく、Windows のパイプでも日本語を出せるようにする。
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    sys.exit(main(sys.argv[1:]))
