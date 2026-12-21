"""Operator actions for approval-backed requests, independent of their view."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import re
import sqlite3
import sys
from typing import Callable, Protocol


class RequestOperations(Protocol):
    def check_source(self, candidate_id: str, version: str, outcome: str) -> dict: ...
    def cancel(self, job_id: str) -> dict: ...


@dataclass(frozen=True)
class Route:
    source_ref: re.Pattern[str]
    job_ref: re.Pattern[str]
    connect: Callable[[Path], RequestOperations]


def today_requests(hub: Path) -> RequestOperations:
    from today_pilot import Pilot

    return Pilot(hub)


# Register only stores that enforce both source-version and approval checks.
# Choose by the published ID shape; never scan unrelated queues or fall back
# after an owning store rejects a request.
ROUTES = (
    Route(re.compile(r"today-[0-9a-f]{32}"), re.compile(r"[0-9a-f]{32}"), today_requests),
)


def select_route(routes, action, ref) -> Route:
    routes = [r for r in routes if (r.source_ref if action == "check-source" else r.job_ref).fullmatch(ref)]
    if not routes:
        raise ValueError("この操作に対応する候補・依頼IDではありません")
    if len(routes) != 1:
        raise ValueError("候補・依頼IDの保存先を一意に決められません")
    return routes[0]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="goalie request", description="承認が必要な依頼を操作する")
    parser.add_argument("--dir", type=Path, required=True, help="ハブフォルダ")
    actions = parser.add_subparsers(dest="action", required=True)
    check = actions.add_parser("check-source", help="本人が元資料を確認した結果を候補の版に記録する")
    check.add_argument("ref", metavar="候補ID")
    check.add_argument("version", metavar="版")
    check.add_argument("--outcome", required=True, choices=("open", "replied", "done"))
    cancel = actions.add_parser("cancel", help="承認済みの依頼を取り消す（着手済みなら結果を採用しない）")
    cancel.add_argument("ref", metavar="依頼ID")
    args = parser.parse_args(argv)
    try:
        store = select_route(ROUTES, args.action, args.ref).connect(args.dir)
        if args.action == "check-source":
            outcome = store.check_source(args.ref, args.version, args.outcome)
        else:
            outcome = store.cancel(args.ref)
        print(json.dumps(outcome, ensure_ascii=False))
        return 0
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, AttributeError, RecursionError) as error:
        print(f"request: {error}", file=sys.stderr)
        return 2
