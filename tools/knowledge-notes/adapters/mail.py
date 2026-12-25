#!/usr/bin/env python3
"""Outlook のメールを 1 通 1 テキストで置いたフォルダを読み、knowledge-notes に渡す参照アダプタ。

解析とスレッドのまとめ方（References → GitLab・Jira の通知 → システム通知 → 件名）は goalie の mail_adapter と同じ
（段階 2 でこちらへ移す）。既定は非共有。--share の glob に合うフォルダ（channel = mail/<フォルダ>）だけ共有。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

common.goalie_modules()
import intake  # noqa: E402
import mail_adapter  # noqa: E402


def collect(args, state: dict) -> tuple[list[dict], dict, int]:
    src = Path(args.src)
    if not src.is_dir():
        raise ValueError(f"メールのフォルダがありません: {src}")
    known = state.get("files", {})
    seen, posts, ids = {}, [], {}
    held = 0
    for path in intake._files(src, (".txt", ".md")):
        relative = path.relative_to(src).as_posix()
        try:
            stat = path.stat()
        except OSError:
            continue
        signature = [stat.st_mtime_ns, stat.st_size]
        seen[relative] = signature
        if known.get(relative) == signature:
            continue
        item = mail_adapter.convert_file(src, path)
        if item is None:
            continue
        if item["external_id"] in ids:
            held += 1   # 同じメールを 2 か所に置いたとき、取り違えないよう後の方は書かない
            continue
        ids[item["external_id"]] = relative
        fields = item["fields"]
        posts.append({"message_id": item["external_id"], "thread_id": fields["thread_id"], "posted_at": fields["posted_at"],
                      "author": fields["author"], "body": item["body"], "url": "", "channel": fields["channel"],
                      "title": item["title"], "thread_rule": fields.get("thread_rule", ""),
                      "visibility": "shared" if common.shared(fields["channel"], args.share) else "private",
                      "operation": "upsert"})
    return posts, {"files": seen}, held


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="メールのテキストを knowledge-notes に渡す参照アダプタ")
    parser.add_argument("--src", required=True, help="メールを 1 通 1 ファイルで置いたフォルダ")
    common.common_arguments(parser)
    return common.run_main("mail", collect, parser.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
