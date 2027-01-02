"""テスト用に、短い引数の並びからウィザードの初期値（system_setup.Options）を作る。

system_setup.py 自体はオプションを取らない（設定はウィザードの中で聞く）。テストは対話なしで値を渡すために、
この補助で Options を組み立てて system_setup.start に渡す。利用者向けの入口ではない。
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import system_setup  # noqa: E402

# 配置したコピーに置いて動かすときは install.py が無い。設定だけを動かす。
install = None if system_setup.deployed_copy() else __import__("install")


def parse(argv) -> system_setup.Options:
    parser = argparse.ArgumentParser()
    for flag in ("--check", "--yes", "--test-request"):
        parser.add_argument(flag, action="store_true")
    parser.add_argument("--stay", type=int)
    for flag in ("--root", "--posts-me", "--posts-public", "--posts-private"):
        parser.add_argument(flag, action="append")
    for flag in ("--restore", "--obsidian-vault", "--obsidian-wiki-dir", "--root-dir", "--hub", "--sync-dir",
                 "--artifact-dir", "--dagu-dir"):
        parser.add_argument(flag)
    parser.add_argument("--post-proposals", choices=tuple(system_setup.PROPOSAL_MODES))
    parser.add_argument("--today", choices=tuple(system_setup.TODAY_MODES))
    parser.add_argument("--session-tool", choices=tuple(system_setup.SESSION_TOOL_MODES))
    parser.add_argument("--hook-mode", choices=tuple(system_setup.HOOK_MODES))
    return system_setup.Options(**vars(parser.parse_args([str(value) for value in argv])))


def install_files(options: system_setup.Options) -> bool:
    """clone の install.py と同じ配置をする。外部の取得やグローバル CLI の導入は、テストでは実行しない。"""
    root = system_setup.path_for(options.root_dir) if options.root_dir else system_setup.recommended_root(os.name == "nt")
    if not install.Installer(root, external_skills=()).run():
        return False
    system_setup.remember(system_setup.setup_home(), install={
        "source": str(system_setup.REPO), "local_skills": list(install.LOCAL_SKILLS)})
    return True


def main(argv) -> int:
    """system_setup.main と同じ後始末で、渡した初期値のまま動かす。"""
    try:
        options = parse(argv)
        if install and not options.check and not install_files(options):
            return 1
        return system_setup.start(options)
    except (EOFError, KeyboardInterrupt):
        print("\n設定を中断しました。", file=sys.stderr)
        return 130
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    # テスト用ホームから開発者の Kiro の設定先に書き出さない。
    os.environ.pop("KIRO_HOME", None)
    # system_setup.py の起動と同じく、Windows のパイプでも日本語を出せるようにする。
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    sys.exit(main(sys.argv[1:]))
