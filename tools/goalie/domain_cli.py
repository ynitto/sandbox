"""ドメイン別 CLI の振り分け。状態は持たず、選んだコマンドを各ドメインの処理に渡す。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sqlite3
import sys

ACTIONS = {
    "posts": ("event", "harvest", "list", "check", "mark", "stats"),
    "knowledge": ("curate", "digest", "audit", "undo", "selfcheck"),
    "goal": ("init", "show", "tick", "act", "review"),
    "work": ("add", "list", "bind", "archive", "check", "resolve-send", "cycle", "pattern"),
    "policy": ("simulate", "report", "criteria", "hook", "ack"),
    "system": ("backup", "derivatives", "doctor", "drift", "e2e", "hooks", "restore", "status", "status-page"),
}
# さらに操作を選ぶもの
GROUPS = {
    "work pattern": ("revise", "rejudge"),
    "policy criteria": ("candidates", "list", "show", "approve", "reject", "import"),
}
KINDS = ("discovery", "today", "pattern")


def usage(prog, actions, argv):
    if argv in ([], ["--help"], ["-h"]):
        print(f"usage: goalie {prog} <{'|'.join(actions)}> [options]")
        return True
    return False


def _split_dir(argv):
    """Permit --dir on either side of an operator action."""
    argv = list(argv)
    for index, arg in enumerate(argv):
        if arg == "--":
            break
        if arg == "--dir" and index + 1 < len(argv):
            return argv[index:index + 2], argv[:index] + argv[index + 2:]
        if arg.startswith("--dir="):
            return [arg], argv[:index] + argv[index + 1:]
    return [], argv


def help_main():
    print("""usage: goalie <command> [options]

管理対象:
  posts      投稿・出来事（event・harvest・list・check・mark preview/run・stats）
  knowledge  ナレッジ（curate・digest・audit・undo・selfcheck）
  proposal   候補・提案の確認と採否
  request    承認済みの依頼
  goal       目標（init・show・tick・act・review）
  work       継続する仕事・パターン
  policy     ポリシーと承認の見直し

設定・表示:
  system     診断・設定保守
  system derivatives  派生物の出典IDの棚卸し（run・status）
  vault      Vault の表示・同期

機械用入口:
  job        実行キュー（Copilot の機械用入口）
  run        定期の軽い処理
  batch      バッチ実行""")
    return 0


def main(argv, dispatch):
    domain, *arguments = argv
    if domain == "proposal":
        return proposal(arguments, dispatch)
    command, actions = domain, ACTIONS[domain]
    path, rest = [], arguments
    while actions:
        if usage(command, actions, rest):
            return 0
        if not path:
            path, rest = _split_dir(rest)
        if not rest:
            return fail(command, "an action is required")
        action, *rest = rest
        if action not in actions:
            return fail(command, f"unknown action: {action}")
        command = f"{command} {action}"
        actions = GROUPS.get(command)
    if domain == "knowledge":
        if action == "digest":
            import knowledge_digest
            return knowledge_digest.main([*path, "run", *rest])
        import knowledge_curate
        operation = {"curate": ["run"], "audit": ["run", "--audit-only"]}.get(action, [action])
        return knowledge_curate.main([*path, *operation, *rest])
    if command == "system derivatives":
        import derivatives
        if usage(command, ("run", "status"), rest):
            return 0
        return derivatives.main([rest[0], *path, *rest[1:]])
    if command == "posts mark":
        import posts_mark
        if usage(command, ("preview", "run"), rest):
            return 0
        return posts_mark.main([*path, *rest])
    if command == "posts stats":
        import feed_events
        return feed_events.main([*path, *rest])
    if command in ("posts list", "posts check"):
        import posts
        return posts.main([*path, action, *rest])
    return dispatch(command, [*path, *rest])


def fail(domain, error):
    label = f"goalie {domain}" if domain else "goalie"
    print(f"{label}: {error}", file=sys.stderr)
    return 2


def proposal(argv, dispatch):
    if usage("proposal", ("list", "show", "check-source", "approve", "reject", "export", "import-decisions"), argv):
        print("  --kind discovery|today|pattern; references may use KIND:ID")
        print("  Today diagnosis (--kind today): prepare | model-prompt | collect REPORT | discard BATCH")
        return 0
    path, argv = _split_dir(argv)
    p = argparse.ArgumentParser(prog="goalie proposal", add_help=False)
    p.add_argument("--kind", choices=KINDS)
    cfg, rest = p.parse_known_args(argv)
    debug = {"prepare", "model-prompt", "collect", "discard"}
    if rest and rest[0] in debug:
        if cfg.kind != "today":
            return fail("proposal", "diagnostic operations require --kind today")
        return today_proposal(rest[0], [*path, *rest[1:]])
    if not rest or rest[0] not in ("list", "show", "check-source", "approve", "reject", "export", "import-decisions"):
        return fail("proposal", "unknown action")
    action, *args = rest
    kind = cfg.kind
    # Canonical syntax requires the reference immediately after its action.
    # Do not guess a store after any lookup or authorization check fails.
    if action in {"export", "import-decisions"}:
        if kind and kind != "discovery":
            return fail("proposal", "proposal transport only supports Discovery")
        return dispatch(f"proposal {action}", [*path, *args])
    if action != "list" and args and args[0].startswith("-") and args[0] not in {"-h", "--help"}:
        return fail("proposal", "place the reference immediately after the action")
    if action != "list" and args and not args[0].startswith("-"):
        ref = args[0]
        if ":" in ref:
            prefix, ref = ref.split(":", 1)
            if prefix not in KINDS or not ref or (kind and kind != prefix):
                return fail("proposal", "reference and --kind disagree")
            kind = prefix
            args[0] = ref
        if ref.startswith("today-"):
            if kind and kind != "today":
                return fail("proposal", "Today candidate cannot be routed to this store")
            kind = "today"
    kind = kind or "discovery"
    if kind != "today":
        if action == "check-source":
            return fail("proposal", "only Today candidates expose source verification")
        return dispatch(f"proposal {action}" + (" --kind pattern" if kind == "pattern" else ""), [*path, *args])
    return today_proposal(action, [*path, *args])


def today_proposal(action, argv):
    from today_pilot import Pilot, bounded_text

    parser = argparse.ArgumentParser(prog=f"goalie proposal {action} --kind today")
    parser.add_argument("--dir", required=True, type=Path)
    if action in {"show", "approve", "reject", "check-source"}:
        parser.add_argument("ref")
    if action == "collect":
        parser.add_argument("report", type=Path)
    elif action == "discard":
        parser.add_argument("batch_id")
    if action in {"approve", "reject", "check-source"}:
        parser.add_argument("version")
    if action == "check-source":
        parser.add_argument("--outcome", required=True, choices=("open", "replied", "done"))
    if action in {"list", "show"}:
        parser.add_argument("--json", action="store_true", help="JSON output (default)")
    args = parser.parse_args(argv)
    try:
        pilot = Pilot(args.dir)
        if action == "model-prompt":
            print(pilot.model_prompt(), end="")
            return 0
        if action == "prepare":
            result = pilot.prepare()
        elif action == "collect":
            result = pilot.collect(bounded_text(args.report))
        elif action == "discard":
            result = pilot.discard(args.batch_id)
        elif action == "list":
            result = [{key: row[key] for key in ("candidate_id", "version", "kind", "title")}
                      for row in pilot._catalog()["rows"].values()]
        elif action == "show":
            result = pilot._row(args.ref)
        elif action == "approve":
            job = pilot.approve(args.ref, args.version)
            result = {"request_id": job.job_id, "status": job.status}
        elif action == "reject":
            result = pilot.dismiss(args.ref, args.version)
        else:
            result = pilot.check_source(args.ref, args.version, args.outcome)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, AttributeError, RecursionError) as error:
        return fail("proposal", error)
