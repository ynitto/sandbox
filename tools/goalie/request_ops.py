"""Operator actions for approval-backed requests, independent of their view."""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re
import sqlite3
import sys
from typing import Callable, Protocol


class RequestOperations(Protocol):
    def cancel(self, job_id: str) -> dict: ...
    def list_jobs(self) -> list[dict]: ...
    def start(self, job_id: str): ...
    def finish(self, job_id: str, result: str): ...
    def done(self, job_id: str): ...
    def request_detail(self, ref: str) -> dict: ...


@dataclass(frozen=True)
class Route:
    job_ref: re.Pattern[str]
    connect: Callable[[Path], RequestOperations]


def today_requests(hub: Path) -> RequestOperations:
    from today_pilot import Pilot

    return Pilot(hub)


# Register only stores that enforce both source-version and approval checks.
# Choose by the published ID shape; never scan unrelated queues or fall back
# after an owning store rejects a request.
ROUTES = (
    Route(re.compile(r"[0-9a-f]{32}"), today_requests),
)


def select_route(routes, ref) -> Route:
    routes = [r for r in routes if r.job_ref.fullmatch(ref)]
    if not routes:
        raise ValueError("この操作に対応する候補・依頼IDではありません")
    if len(routes) != 1:
        raise ValueError("候補・依頼IDの保存先を一意に決められません")
    return routes[0]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="goalie request", description="承認が必要な依頼を操作する")
    actions = parser.add_subparsers(dest="action", required=True)
    for name, text in (("list", "承認済みの依頼と状態を一覧する"),
                       ("show", "承認した指示と状態をローカルに表示する"),
                       ("cancel", "承認済みの依頼を取り消す（着手済みなら結果を採用しない）"),
                       ("done", "結果を確認済みにする（返信・送信はしない）"),
                       ("start", "承認済みの依頼を手動で開始する（診断用）"),
                       ("finish", "手動で実行した結果を記録する（診断用）")):
        action = actions.add_parser(name, help=text)
        action.add_argument("--dir", type=Path, required=True, help="ハブのフォルダ")
        if name != "list":
            action.add_argument("ref", metavar="ID", help="依頼 ID")
        if name == "finish":
            action.add_argument("result", type=Path, metavar="結果", help="結果のファイル")
    from domain_cli import _split_dir

    path, rest = _split_dir(list(sys.argv[1:] if argv is None else argv))
    args = parser.parse_args([*rest[:1], *path, *rest[1:]])
    try:
        if args.action == "list":
            outcome = today_requests(args.dir).list_jobs()
        else:
            ref = args.ref
            if ref.startswith("request:"):
                ref = ref.removeprefix("request:")
            store = select_route(ROUTES, ref).connect(args.dir)
            if args.action == "cancel":
                outcome = store.cancel(ref)
            elif args.action == "show":
                outcome = store.request_detail(ref)
            elif args.action == "start":
                outcome = asdict(store.start(ref))
            else:
                if args.action == "finish":
                    from today_pilot import bounded_text, MAX_RESULT

                    job = store.finish(ref, bounded_text(args.result, MAX_RESULT))
                else:
                    job = store.done(ref)
                outcome = {"job_id": job.job_id, "status": job.status}
        def public(row):
            data = dict(row)
            data["request_id"] = data.pop("job_id")
            return data

        print(json.dumps([public(row) for row in outcome] if isinstance(outcome, list) else public(outcome),
                         ensure_ascii=False))
        return 0
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, AttributeError, RecursionError) as error:
        print(f"request: {error}", file=sys.stderr)
        return 1
