#!/usr/bin/env python3
"""PAD が保存した Teams 会議の JSON（1 資料 1 JSON）を読み、knowledge-notes に渡す参照アダプタ。

解析は goalie の meeting_adapter と同じ（段階 2 でこちらへ移す）。1 開催回 1 ノート（thread_id = 開催回）。
文字起こしと AI 議事録は同じ開催回の別の投稿。会議は常に非共有。
同じ資料が別の開催回として来たときや、同じ callId が複数の開催回に分かれるときは、取り違えないよう保留する（#1393 の契約）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

common.goalie_modules()
import intake  # noqa: E402
import meeting_adapter  # noqa: E402


def collect(args, state: dict) -> tuple[list[dict], dict, int]:
    src = Path(args.src)
    if not src.is_dir() or src.is_symlink():
        raise ValueError(f"会議 JSON のフォルダがありません: {src}")
    bindings = dict(state.get("bindings", {}))
    entries, conflicts, calls, held = {}, set(), {}, 0
    for path in intake._files(src, (".json",)):
        if path.is_symlink():
            held += 1
            continue
        try:
            raw = path.read_bytes()
            if len(raw) > meeting_adapter.MAX_JSON:
                raise ValueError("会議 JSON が上限を超えています")
            item = meeting_adapter.parse(json.loads(raw.decode("utf-8-sig")))
        except (OSError, ValueError, RecursionError):
            held += 1
            continue
        ident, thread = item["external_id"], item["fields"]["thread_id"]
        if item["call"]:
            calls.setdefault(item["call"], set()).add(thread)
        if ident in entries and entries[ident] != item:
            conflicts.add(ident)
        entries.setdefault(ident, item)
    posts = []
    for ident, item in sorted(entries.items()):
        thread = item["fields"]["thread_id"]
        keys = [ident] + (["call-" + meeting_adapter.key(*item["call"])] if item["call"] else [])
        if ident in conflicts or (item["call"] and len(calls[item["call"]]) != 1) or any(
                bindings.get(k, thread) != thread for k in keys):
            held += 1
            continue
        for k in keys:
            bindings.setdefault(k, thread)
        posts.append({"message_id": ident, "thread_id": thread, "posted_at": item["fields"]["posted_at"],
                      "author": "", "body": item["body"], "url": item["fields"]["url"], "channel": "teams-meeting",
                      "title": item["title"], "thread_rule": item["fields"].get("thread_rule", ""),
                      "visibility": "private", "operation": "upsert"})
    return posts, {"bindings": bindings}, held


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Teams 会議の JSON を knowledge-notes に渡す参照アダプタ")
    parser.add_argument("--src", required=True, help="PAD が会議 JSON を保存するフォルダ")
    common.common_arguments(parser)
    return common.run_main("teams-meeting", collect, parser.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
