#!/usr/bin/env python3
"""Teams の書き出し（1 スレッド 1 日 1 ファイルの Markdown）を読み、knowledge-notes に渡す参照アダプタ。

解析は goalie の teams_adapter と同じ（段階 2 でこちらへ移す）。チャットは 1 チャット 1 か月を 1 ノートにする。
チャットは常に非共有。チャンネルは --share の glob に合うものだけ共有。
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

common.goalie_modules()
import intake  # noqa: E402
import teams_adapter  # noqa: E402

CHAT_DAY = re.compile(r"^(chat-.+)-(\d{4}-\d{2})-\d{2}$")


def collect(args, state: dict) -> tuple[list[dict], dict, int]:
    src = Path(args.src)
    if not src.is_dir():
        raise ValueError(f"Teams の書き出しのフォルダがありません: {src}")
    known = state.get("files", {})
    seen, posts, held = {}, [], 0
    for path in intake._files(src):
        relative = path.relative_to(src).as_posix()
        try:
            stat = path.stat()
        except OSError:
            continue
        signature = [stat.st_mtime_ns, stat.st_size]
        seen[relative] = signature
        if known.get(relative) == signature:
            continue
        items, _skipped = teams_adapter.convert_file(src, path)
        for item in items:
            if item.get("ambiguous"):
                held += 1
                continue
            fields = item["fields"]
            thread = fields["thread_id"]
            chat = thread.startswith("chat-")
            match = CHAT_DAY.match(thread)
            if match:
                thread = f"{match.group(1)}-{match.group(2)}"
            posts.append({"message_id": item["external_id"], "thread_id": thread, "posted_at": fields["posted_at"],
                          "author": fields["author"], "body": item["body"], "url": "", "channel": fields["channel"],
                          "visibility": "shared" if not chat and common.shared(fields["channel"], args.share) else "private",
                          "operation": "upsert"})
    return posts, {"files": seen}, held


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Teams の書き出しを knowledge-notes に渡す参照アダプタ")
    parser.add_argument("--src", required=True, help="Teams の書き出しのフォルダ")
    common.common_arguments(parser)
    return common.run_main("teams", collect, parser.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
