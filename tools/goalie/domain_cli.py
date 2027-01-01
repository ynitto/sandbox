"""ドメイン別 CLI の振り分け。状態は持たず、選んだコマンドを各ドメインの処理に渡す。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sqlite3
import sys

ACTIONS = {
    "posts": ("event", "harvest", "list", "check", "mark", "stats", "format", "normalize"),
    "knowledge": ("curate", "digest", "pages", "audit", "undo", "selfcheck"),
    "goal": ("init", "show", "tick", "act", "review"),
    "work": ("add", "list", "bind", "archive", "check", "resolve-send", "cycle", "pattern"),
    "policy": ("simulate", "report", "criteria", "hook", "ack"),
    "system": ("backup", "derivatives", "doctor", "drift", "e2e", "hooks", "jobs", "prompt", "prune", "restore", "setup",
               "targets"),
}
# 整理で移した操作。別名にはせず、打たれたら移り先を案内して止める。
RETIRED = {
    "system status": "goalie goal show",
    "system status-page": "goalie system jobs show --format html",
}
# さらに操作を選ぶもの
GROUPS = {
    "work pattern": ("revise", "rejudge"),
    "policy criteria": ("candidates", "list", "show", "overrides", "approve", "reject", "import"),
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
  posts      投稿・出来事（event・harvest・list・check・mark preview/run・stats・format・normalize）
  knowledge  ナレッジ（curate・digest・pages・audit・undo・selfcheck）
  proposal   候補・提案の確認と採否
  request    承認済みの依頼
  goal       目標（init・show・tick・act・review）
  work       継続する仕事・パターン
  policy     ポリシーと承認の見直し

設定・表示:
  system     初期設定（setup）・診断（doctor・drift・e2e）・設定の控え（backup・restore）・フック（hooks）
  system jobs     受け箱の依頼を見る・片付ける（show・close・withdraw・approvals・notify-stuck・sync-approvals・export）
  system targets  振り先を見る・直す（add・remove・list・sync・correct）
  system prompt   Copilot アプリの自動実行に貼るプロンプト
  system prune    古い記録の片付け（既定は調べるだけ。--apply で消す）
  system derivatives  派生物の出典IDの棚卸し（run・status）
  vault      Vault の表示・同期

機械用入口:
  job        受け箱の受け渡し（next・step・report・start・run。Copilot・Luna・外のツールが打つ）
  run        定期の軽い処理（Dagu の agent-cycle が毎分呼ぶ）
  batch      バッチ実行（Dagu の agent-batch が毎分呼ぶ）""")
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
            return fail(command, "操作を指定してください")
        action, *rest = rest
        if f"{command} {action}" in RETIRED:
            return fail(command, f"{action} は {RETIRED[f'{command} {action}']} に移りました（以前の名前は使えません）")
        if action not in actions:
            return fail(command, f"知らない操作です: {action}")
        command = f"{command} {action}"
        actions = GROUPS.get(command)
    if domain == "knowledge":
        if action == "digest":
            import knowledge_digest
            return knowledge_digest.main([*path, *rest])
        if action == "pages":
            import knowledge_pages
            return knowledge_pages.main([*path, *rest])
        import knowledge_curate
        return knowledge_curate.main([action, *path, *rest])
    if command == "system setup":
        import system_setup
        return system_setup.main([*path, *rest])
    if command in ("system jobs", "system targets", "system prompt"):
        import queue_cli
        group = command.split()[1]
        if group != "prompt" and usage(command, queue_cli.JOBS if group == "jobs" else queue_cli.TARGETS, rest):
            return 0
        if group != "prompt" and rest and not rest[0].startswith("-"):
            return queue_cli.main(group, [rest[0], *path, *rest[1:]])
        return queue_cli.main(group, [*path, *rest])
    if command == "system derivatives":
        import derivatives
        if usage(command, ("run", "status"), rest):
            return 0
        return derivatives.main([rest[0], *path, *rest[1:]])
    if command == "posts mark":
        import posts_mark
        if usage(command, ("preview", "run"), rest):
            return 0
        return posts_mark.main([rest[0], *path, *rest[1:]])
    if command == "posts stats":
        import feed_events
        return feed_events.main([*path, *rest])
    if command == "posts normalize":
        import posts_normalize
        return posts_normalize.main([*path, *rest])
    if command == "posts format":
        import posts
        return posts.format_main([*path, *rest])
    if command in ("posts list", "posts check"):
        import posts
        return posts.main([action, *path, *rest])
    return dispatch(command, [*path, *rest])


def fail(domain, error):
    label = f"goalie {domain}" if domain else "goalie"
    print(f"{label}: {error}", file=sys.stderr)
    return 2


def proposal(argv, dispatch):
    if usage("proposal", ("list", "show", "check-source", "approve", "reject", "export", "import-decisions"), argv):
        print("  --kind discovery|today|pattern。ID は 種類:ID とも書けます")
        print("  「今日」の診断（--kind today）: prepare | model-prompt | collect 報告 | discard バッチID")
        return 0
    path, argv = _split_dir(argv)
    p = argparse.ArgumentParser(prog="goalie proposal", add_help=False)
    p.add_argument("--kind", choices=KINDS)
    cfg, rest = p.parse_known_args(argv)
    debug = {"prepare", "model-prompt", "collect", "discard"}
    if rest and rest[0] in debug:
        if cfg.kind != "today":
            return fail("proposal", "診断の操作には --kind today が必要です")
        return today_proposal(rest[0], [*path, *rest[1:]])
    if not rest or rest[0] not in ("list", "show", "check-source", "approve", "reject", "export", "import-decisions"):
        return fail("proposal", f"知らない操作です: {rest[0]}" if rest else "操作を指定してください")
    action, *args = rest
    kind = cfg.kind
    # ID は操作の直後に書く。照合や権限の確認に失敗しても、別の保存先を探しにいかない。
    if action in {"export", "import-decisions"}:
        if kind and kind != "discovery":
            return fail("proposal", "書き出しと取り込みは --kind discovery だけで使えます")
        return dispatch(f"proposal {action}", [*path, *args])
    if action != "list" and args and args[0].startswith("-") and args[0] not in {"-h", "--help"}:
        return fail("proposal", "ID は操作の直後に書いてください")
    if action != "list" and args and not args[0].startswith("-"):
        ref = args[0]
        if ":" in ref:
            prefix, ref = ref.split(":", 1)
            if prefix not in KINDS or not ref or (kind and kind != prefix):
                return fail("proposal", "ID の種類と --kind が一致しません")
            kind = prefix
            args[0] = ref
        if ref.startswith("today-"):
            if kind and kind != "today":
                return fail("proposal", "「今日」の候補は --kind today で扱います")
            kind = "today"
    kind = kind or "discovery"
    if kind != "today":
        if action == "check-source":
            return fail("proposal", "元の投稿を確認できるのは「今日」の候補（--kind today）だけです")
        return dispatch(f"proposal {action}" + (" --kind pattern" if kind == "pattern" else ""), [*path, *args])
    return today_proposal(action, [*path, *args])


def today_proposal(action, argv):
    from today_pilot import Pilot, bounded_text

    parser = argparse.ArgumentParser(prog=f"goalie proposal {action} --kind today")
    parser.add_argument("--dir", required=True, type=Path, help="ハブのフォルダ")
    if action in {"show", "approve", "reject", "check-source"}:
        parser.add_argument("ref", metavar="ID", help="候補 ID")
    if action == "collect":
        parser.add_argument("report", type=Path, metavar="報告", help="報告のファイル")
    elif action == "discard":
        parser.add_argument("batch_id", metavar="バッチID", help="捨てるバッチの ID")
    if action in {"approve", "reject", "check-source"}:
        parser.add_argument("version", metavar="版", help="表示で確かめた版")
    if action == "check-source":
        parser.add_argument("--outcome", required=True, choices=("open", "replied", "done"),
                            help="確認の結果（open: 未対応 / replied: 返信済み / done: 完了）")
    if action in {"list", "show"}:
        parser.add_argument("--json", action="store_true", help="JSON で表示（既定）")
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
        print(f"proposal: {error}", file=sys.stderr)
        return 1
