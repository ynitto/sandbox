"""人が受け箱と振り先を見る・直す入口（`goalie system jobs` / `system targets` / `system prompt`）。

Copilot・Luna が打つ機械用の入口（`goalie job next|step|report|start|run`）とは分ける。中身の処理は
runner・personal_ops・job_sweep・job_unstick のものをそのまま呼ぶ。
"""
from __future__ import annotations

import argparse
import sys

JOBS = ("show", "close", "withdraw", "approvals", "notify-stuck", "sync-approvals", "export")
TARGETS = ("add", "remove", "list", "sync", "correct")


def _box(p: argparse.ArgumentParser) -> None:
    p.add_argument("--dir", required=True, help="ハブのフォルダ")
    p.add_argument("--box", help="受け箱の場所（既定は ハブ/.copilot-jobs）")


def jobs_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="goalie system jobs", description="受け箱の依頼を見る・片付ける（人が使う）")
    sub = parser.add_subparsers(dest="action", required=True, metavar="<" + "|".join(JOBS) + ">")

    show = sub.add_parser("show", help="受け箱の中身と待ちの理由を出す（--format html で状態ページを書き出す）")
    _box(show)
    show.add_argument("--last", type=int, help="それぞれ新しいほうから何件出すか（既定: 表示 5・状態ページ 10）")
    show.add_argument("--format", choices=("text", "json", "markdown", "html"), default="text",
                      help="出力形式（既定 text。json / markdown では本文・ラベル・宛先を省く。html は状態ページのファイル）")
    page = show.add_argument_group("状態ページ（--format html のときだけ）")
    page.add_argument("--output", help="出力する HTML（既定は 受け箱/status.html）")
    page.add_argument("--workspace", help="仕事の inbox / outbox を併記する goalie のワークスペース")
    page.add_argument("--days", type=int, help="クレジット消費を表示する日数（既定 7）")
    page.add_argument("--threshold-sec", type=float, help="長く待っている依頼として目立たせる秒数（既定 3600）")

    close = sub.add_parser("close", help="動いていない取りかかり中・振った後の依頼を、確かめてから失敗として閉じる（既定は一覧のみ）")
    close.add_argument("--dir", required=True, help="ハブのフォルダ")
    close.add_argument("--id", help="閉じる依頼の ID（一覧に出た ID）")
    close.add_argument("--confirm", help="--id で出た確認番号を指定して閉じる")

    withdraw = sub.add_parser("withdraw", help="自動生成の未送信の印付け・振り分け・ナレッジの再編を取り下げる（既定は確認のみ）")
    withdraw.add_argument("--dir", required=True, help="ハブのフォルダ")
    withdraw.add_argument("--kind", choices=("auto", "posts-mark", "event-triage", "knowledge-pages"), default="auto",
                          help="取り下げる種類（既定 auto: 印付け・振り分け・ナレッジの再編のすべて）")
    withdraw.add_argument("--confirm", help="確認番号を指定して適用する")

    approvals = sub.add_parser("approvals", help="承認待ちで止まった作業と止めた操作を見る・選ぶ（既定は一覧のみ）")
    _box(approvals)
    approvals.add_argument("--id", help="一覧に出た番号")
    approvals.add_argument("--decision", choices=("once", "always", "reject", "ack", "revoke", "release"),
                           help="once: 1 回だけ許可 / always: 90日間許可 / reject: 却下して依頼を終える / "
                                "ack: 止めた操作を確認した / revoke: 90日間の操作許可を取り消す / "
                                "release: 期限切れのあと作業先を解放する")

    sync = sub.add_parser("sync-approvals", help="承認待ちの選択を取り込み、再開と通知を行う（goalie run が呼ぶ）")
    _box(sync)
    sync.add_argument("--outbox", help="同期 outbox")
    sync.add_argument("--ledger", help="Teams ブリッジの提出台帳（受け取った依頼 JSON を通知に添える）")

    stuck = sub.add_parser("notify-stuck", help="長時間残っている依頼の通知 JSON を同期 outbox に出す（goalie run が呼ぶ）")
    _box(stuck)
    stuck.add_argument("--outbox", required=True, help="同期 outbox")
    stuck.add_argument("--ledger", help="Teams ブリッジの提出台帳（受け取った依頼 JSON を通知に添える）")
    stuck.add_argument("--threshold-sec", type=float, default=3600, help="同じ状態に留まる秒数（既定 3600）")
    stuck.add_argument("--idle-sec", type=float, default=1800,
                       help="振った依頼のセッションに動きが無い秒数（既定 1800。フックを使うとき）")

    export = sub.add_parser("export", help="提出台帳に対応する結果を outbox に出力する（goalie run が呼ぶ）")
    _box(export)
    export.add_argument("--outbox", required=True, help="結果 JSON の出力先")
    export.add_argument("--ledger", required=True, help="Teams ブリッジの提出台帳")
    export.add_argument("--export-ledger", help="出力台帳（既定は受け箱の exported-results.json）")
    export.add_argument("--artifact-root", help="同期 outbox へ運ぶ成果物のルートフォルダ")
    return parser


def targets_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="goalie system targets", description="振り先（受け箱の targets.json）を見る・直す")
    sub = parser.add_subparsers(dest="action", required=True, metavar="<" + "|".join(TARGETS) + ">")
    for name, text in (("add", "振り先を足す"), ("remove", "振り先を外す"), ("list", "振り先を並べる")):
        p = sub.add_parser(name, help=text)
        _box(p)
        if name != "list":
            p.add_argument("--to", required=name == "add",
                           help="フォルダ（add で必須。remove では --name の代わりに使える）")
            p.add_argument("--name", help="振り先の名前（add で省くとフォルダ名）")
        if name == "add":
            p.add_argument("--description", help="振り先が受け持つこと（--to auto で選ぶときの材料）")
    sync = sub.add_parser("sync", help="振り先とステートマシンの索引を更新する（goalie run も毎回呼ぶ）")
    _box(sync)
    correct = sub.add_parser("correct", help="完了済み依頼の正しい振り先を学習台帳に記録する（再配送はしない）")
    _box(correct)
    correct.add_argument("--id", required=True, help="依頼 ID")
    correct.add_argument("--to", required=True, help="正しい振り先の名前")
    return parser


def prompt_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="goalie system prompt", description="Copilot アプリの自動実行に貼るプロンプトを出す")
    _box(parser)
    parser.add_argument("--stay", type=int, default=0, metavar="分", help="依頼が無くてもこの分数は居座って待つ")
    parser.add_argument("--chunk", type=int, default=0, metavar="秒", help="居座るとき、1 回のコマンドで待つ秒数の上限")
    parser.add_argument("--python", default="python", help="アプリが呼ぶ Python（既定 python）")
    return parser


def _jobs(args) -> int:
    import runner

    if args.action == "show":
        if args.format == "html":
            import personal_ops

            args.last = 10 if args.last is None else args.last
            args.days = 7 if args.days is None else args.days
            args.threshold_sec = 3600 if args.threshold_sec is None else args.threshold_sec
            return personal_ops.status_page(args)
        extra = [name for name in ("output", "workspace", "days", "threshold_sec") if getattr(args, name) is not None]
        if extra:
            options = "・".join("--" + name.replace("_", "-") for name in extra)
            print(f"system jobs show: {options} は --format html のときだけ使えます", file=sys.stderr)
            return 2
        args.last = 5 if args.last is None else args.last
        return runner.cmd_status(args)
    if args.action == "close":
        return runner.cmd_unstick(args)
    if args.action == "withdraw":
        return runner.cmd_sweep(args)
    if args.action in ("approvals", "sync-approvals"):
        import action_approvals

        return action_approvals.command(args)
    if args.action == "notify-stuck":
        return runner.cmd_detect_stuck(args)
    return runner.cmd_export_results(args)


def _targets(args) -> int:
    import runner

    if args.action == "sync":
        return runner.cmd_route_sync(args)
    if args.action == "correct":
        return runner.cmd_route_feedback(args)
    for name in ("to", "name", "description"):
        if not hasattr(args, name):
            setattr(args, name, None)
    return runner.cmd_target(args)


def main(group: str, argv: "list[str]") -> int:
    """group は jobs・targets・prompt のどれか。"""
    import runner

    parser = {"jobs": jobs_parser, "targets": targets_parser, "prompt": prompt_parser}[group]()
    args = parser.parse_args(argv)
    try:
        if group == "jobs":
            return _jobs(args)
        if group == "targets":
            return _targets(args)
        return runner.cmd_prompt(args)
    except runner.ClaimLockBusy as error:
        print(f"{error}。別のセッションの状態を確認してから再試行してください。依頼は消していません。", file=sys.stderr)
        return runner.EXIT_FAILED
