"""goalie run: 薄い起動係。段の表を見て、番の段を順に呼ぶだけ。

段の中身・Obsidian・受け箱のことは知らない。持つのは次の 3 つだけ。
  - 段の表（名前・呼ぶコマンド・動かす条件）
  - 実行の記録（ハブの .goalie/schedule.json。段ごとの状態・開始・終了・最後の成功・連続失敗）
  - 段ごとの結果の 1 行（成功・対象なし・再試行・失敗）

毎分の段は固定の順で呼ぶ: vault import → proposals → cycle → jobs → vault export。
遅い段（intake・harvest）は、番が来たら待ち行列（.goalie/runs/）に入れるだけで、goalie worker が動かす。
番の決め方は decide() 1 つに閉じ込める。当面は設定の固定の規則で、将来はこの関数だけを差し替えて動的にする。
Vault の運用ノートに書くのは vault 段だけ。ハブの段は台帳・受け箱・同期フォルダにだけ書き、
vault export がその回の最後にノートへ反映する。export の後に来た結果は次の回に出る。

どれかの段が失敗しても、後ろの段は呼ぶ（いまの DAG のステップを独立に動かしていたのと同じ）。
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path

SCHEDULE = Path(".goalie/schedule.json")
CONFIG = Path(".goalie/config/goalie.json")
RUNS = Path(".goalie/runs")
WORKER_LOCK = Path(".goalie/worker.lock")

WAITING, RUNNING, UNKNOWN = "待ち", "実行中", "結果不明"
DEFAULT_LIMITS = {"min_interval_min": 1, "max_interval_min": 24 * 60}
DAILY_ATTEMPTS = 3          # 毎日の段を同じ日に試す回数の上限
LONG_RUN_SEC = 2 * 3600     # 実行中のまま、この秒数を超えたら「滞留」をログに出す

OK, NOTHING, RETRY, FAILED = "成功", "対象なし", "再試行", "失敗"


def now_iso() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def load(hub: Path) -> dict:
    try:
        data = json.loads((hub / SCHEDULE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"version": 1, "stages": {}}
    except (OSError, ValueError):
        # 記録が壊れていても段は動かす。次の保存で作り直す。
        print("run: 実行の記録を読めないので作り直します", file=sys.stderr)
        return {"version": 1, "stages": {}}
    if not isinstance(data, dict) or not isinstance(data.get("stages"), dict):
        return {"version": 1, "stages": {}}
    return data


def save(hub: Path, data: dict) -> None:
    path = hub / SCHEDULE
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".schedule.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def record(data: dict, name: str, outcome: str, started: str, ended: str, reason: str = "") -> None:
    row = data["stages"].setdefault(name, {})
    row.update(state=outcome, started_at=started, ended_at=ended)
    if outcome in (OK, NOTHING):
        row["last_success_at"] = ended
        row["failures"] = 0
        row.pop("reason", None)
    else:
        row["failures"] = int(row.get("failures") or 0) + 1
        row["reason"] = reason


def outcome_of(code: int) -> str:
    return {0: OK, 3: RETRY}.get(code, FAILED)


def supports_proposal_sync(hub: Path, g) -> bool:
    """ワークスペースか、旧形式の目標（直下の state.json がオブジェクト）なら提案を同期できる。"""
    if g.is_workspace(hub):
        return True
    try:
        return isinstance(json.loads((hub / "state.json").read_text(encoding="utf-8")), dict)
    except (OSError, ValueError, RecursionError):
        return False


def read_config(hub: Path) -> dict:
    """config/goalie.json。無ければ空（1 段目までの動き: 毎分の段だけを引数で動かす）。"""
    try:
        data = json.loads((hub / CONFIG).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise ValueError(f"設定を読めません: {hub / CONFIG}: {error}") from error
    if not isinstance(data, dict):
        raise ValueError(f"設定はオブジェクトにしてください: {hub / CONFIG}")
    return data


def merged(args, config: dict) -> dict:
    """引数が設定より優先する。DAG に設定を書かない運用では、引数は --dir だけになる。"""
    run = config.get("run") if isinstance(config.get("run"), dict) else {}
    pick = lambda flag, key, default=None: flag if flag is not None else run.get(key, default)
    return dict(outbox=pick(args.outbox, "outbox"), proposal_inbox=pick(args.proposal_inbox, "proposal_inbox"),
                ledger=pick(args.ledger, "ledger"), artifact_root=pick(args.artifact_root, "artifact_root"),
                stuck_threshold_sec=pick(args.stuck_threshold_sec, "stuck_threshold_sec", 3600),
                settle_sec=pick(args.settle_sec, "settle_sec"))


def stage_table(hub: Path, args, g) -> list[tuple[str, list[list[str]] | None, str]]:
    """毎分の段。(名前, 呼ぶコマンドの並び（None なら対象なし）, 対象なしの理由)。"""
    d = str(hub)
    args = argparse.Namespace(**args) if isinstance(args, dict) else args
    vault = (hub / ".goalie/obsidian.json").is_file()
    settle = ["--settle-sec", str(args.settle_sec)] if args.settle_sec is not None else []
    proposals = []
    if supports_proposal_sync(hub, g):
        if args.proposal_inbox:
            proposals.append(["proposals", "import-decisions", "--dir", d, "--inbox", args.proposal_inbox])
        if args.outbox:
            proposals.append(["proposals", "export", "--dir", d, "--outbox", args.outbox])
    jobs = [["job", "route-sync", "--dir", d]]
    if args.outbox and args.ledger:
        export = ["job", "export-results", "--dir", d, "--outbox", args.outbox, "--ledger", args.ledger]
        if args.artifact_root:
            export += ["--artifact-root", args.artifact_root]
        jobs.append(export)
    if args.outbox:
        jobs.append(["job", "detect-stuck", "--dir", d, "--outbox", args.outbox,
                     "--threshold-sec", str(args.stuck_threshold_sec)])
    return [
        ("vault-import", [["vault", "import", "--dir", d, *settle]] if vault else None,
         "Obsidian を使っていない"),
        ("proposals", proposals or None, "提案の同期を使っていない"),
        ("cycle", [["cycle", "--dir", d]] if g.is_workspace(hub) else None, "ワークスペースではない"),
        ("jobs", jobs, ""),
        ("vault-export", [["vault", "export", "--dir", d, *settle]] if vault else None,
         "Obsidian を使っていない"),
    ]


def run(hub: Path, args, g) -> int:
    try:
        config = read_config(hub)
    except ValueError as error:
        print(f"run: {error}", file=sys.stderr)
        return 2
    data = load(hub)
    failed = False
    for name, commands, reason in stage_table(hub, merged(args, config), g):
        started = now_iso()
        clock = time.monotonic()
        if commands is None:
            outcome, why = NOTHING, reason
        else:
            outcome, why = OK, ""
            for argv in commands:
                try:
                    code = g.main(argv)
                except SystemExit as error:  # argparse の誤り
                    code = error.code if isinstance(error.code, int) else 2
                except Exception as error:  # noqa: BLE001 - 1 つの段の失敗で後ろの段を止めない
                    print(f"run: {name}: {' '.join(argv[:2])}: {error}", file=sys.stderr)
                    code = 1
                result = outcome_of(code)
                if result != OK:
                    # 同じ段の残りのコマンドは呼ぶ（いまの DAG でも独立のステップだったため）。
                    if outcome != FAILED:
                        outcome = result
                    why = (why + "; " if why else "") + f"{' '.join(argv[:2])} が終了コード {code}"
        ended = now_iso()
        record(data, name, outcome, started, ended, why)
        seconds = time.monotonic() - clock
        print(f"run: {name} {outcome}（{seconds:.1f} 秒）" + (f" {why}" if why else ""), file=sys.stderr)
        failed = failed or outcome == FAILED
    # ⑥ 遅い段: 終わった実行を記録に写し、番が来た段を待ち行列に入れる（動かすのは worker）。
    try:
        plan(hub, config, data, dt.datetime.now().astimezone())
    except (OSError, ValueError) as error:
        print(f"run: 遅い段の番を決められません: {error}", file=sys.stderr)
        failed = True
    data["last_run_at"] = now_iso()
    try:
        save(hub, data)
    except OSError as error:
        print(f"run: 実行の記録を書けません: {error}", file=sys.stderr)
    return 1 if failed else 0


# ---- 遅い段（intake・harvest）: 番を決めて待ち行列に入れる。動かすのは worker ----

def slow_stages(hub: Path, config: dict) -> list[tuple[str, str, list[list[str]], dict]]:
    """(実行のキー, 段の名前, 呼ぶコマンド, 番の規則)。設定に書いた段だけ。"""
    rules = config.get("schedule") if isinstance(config.get("schedule"), dict) else {}
    d = str(hub)
    specs = []
    intake = config.get("intake") if isinstance(config.get("intake"), dict) else None
    if intake:
        commands = []
        teams, mail = intake.get("teams") or [], intake.get("mail") or []
        if teams or mail:
            commands.append(["intake_adapters", "--dir", d, *[f"--teams={x}" for x in teams],
                             *[f"--mail={x}" for x in mail]])
        if intake.get("wiki"):
            archive = ["intake_archive", "--dir", d, "--wiki", intake["wiki"]]
            for channel in intake.get("allow") or []:
                archive += ["--allow", channel]
            for source in intake.get("source") or []:
                archive += ["--source", source]
            commands.append(archive)
        if intake.get("me"):
            mark = ["intake_mark", "--dir", d, "run"]
            for name in intake["me"]:
                mark += ["--me", name]
            commands.append(mark)
        if commands:
            specs.append(("intake", "intake", commands, rules.get("intake") or {"every_min": 5}))
    harvest = config.get("harvest") if isinstance(config.get("harvest"), dict) else None
    if harvest is not None:
        for goal in harvest.get("goals") or [d]:
            key = "harvest" if goal == d else "harvest@" + hashlib.sha256(goal.encode()).hexdigest()[:8]
            specs.append((key, "harvest", [["goalie", "harvest", "--dir", goal]],
                          rules.get("harvest") or {"at": "08:00", "grace_hours": 6}))
    return specs


def parse_time(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    try:
        return dt.datetime.fromisoformat(value)
    except ValueError:
        return None


def decide(rule: dict, row: dict, now: dt.datetime, limits: dict) -> tuple[bool, str, str, str]:
    """番かどうかを決める。(番か, 予定枠, 次の予定, 理由)。将来はこの関数だけを差し替えて動的にする。

    どう決めても、最短・最長の間隔（limits）の中に収める。
    """
    low = max(1, int(limits.get("min_interval_min", 1)))
    high = max(low, int(limits.get("max_interval_min", 24 * 60)))
    if "every_min" in rule:
        every = min(max(int(rule["every_min"]), low), high)
        last = parse_time(row.get("ended_at")) or parse_time(row.get("queued_at"))
        slot = now.strftime("%Y-%m-%dT%H:%M")
        if last is None or (now - last).total_seconds() >= every * 60:
            return True, slot, (now + dt.timedelta(minutes=every)).isoformat(timespec="seconds"), f"{every} 分ごと"
        return False, "", (last + dt.timedelta(minutes=every)).isoformat(timespec="seconds"), f"{every} 分ごと"
    hour, minute = (int(x) for x in str(rule.get("at", "08:00")).split(":"))
    grace = dt.timedelta(hours=float(rule.get("grace_hours", 6)))
    today = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    tomorrow = (today + dt.timedelta(days=1)).isoformat(timespec="seconds")
    slot = today.date().isoformat()
    if now < today:
        return False, "", today.isoformat(timespec="seconds"), f"毎日 {hour:02d}:{minute:02d}"
    if row.get("last_success_slot") == slot:
        return False, "", tomorrow, "今日の分は済んだ"
    if now > today + grace:
        return False, "", tomorrow, "猶予を過ぎたので今日の分は飛ばした（前の日の分は回さない）"
    if row.get("attempt_slot") == slot and int(row.get("attempts") or 0) >= DAILY_ATTEMPTS:
        return False, "", tomorrow, f"今日は {DAILY_ATTEMPTS} 回失敗した"
    return True, slot, tomorrow, f"毎日 {hour:02d}:{minute:02d}（猶予 {grace}）"


def worker_alive(hub: Path) -> bool:
    import runner
    try:
        with runner.result_export_lock(hub / WORKER_LOCK):
            return False
    except OSError:
        return True


def read_run(path: Path) -> dict | None:
    try:
        row = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return row if isinstance(row, dict) else None


def write_run(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".run.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(row, stream, ensure_ascii=False, indent=2)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def plan(hub: Path, config: dict, data: dict, now: dt.datetime) -> None:
    limits = {**DEFAULT_LIMITS, **{k: v for k, v in (config.get("schedule") or {}).items()
                                    if k in DEFAULT_LIMITS}}
    folder = hub / RUNS
    if folder.is_symlink():
        raise ValueError("待ち行列にリンクは使えません")
    alive = None
    for key, name, commands, rule in slow_stages(hub, config):
        row = data["stages"].setdefault(key, {})
        path = folder / f"{key}.json"
        current = read_run(path) if path.exists() else None
        if current and current.get("state") == RUNNING:
            if alive is None:
                alive = worker_alive(hub)
            if not alive:
                # worker が落ちた。成功とも失敗とも言えないので「結果不明」として写す（入れ直しは番で決める）。
                current.update(state=UNKNOWN, ended_at=now.isoformat(timespec="seconds"),
                               reason="worker が途中で止まった")
            else:
                started = parse_time(current.get("started_at"))
                if started and (now - started).total_seconds() > LONG_RUN_SEC:
                    print(f"run: {key} 滞留（{current.get('started_at')} から実行中）", file=sys.stderr)
                continue
        if current and current.get("state") == WAITING:
            continue  # 積み上げない
        if current:
            fold(row, current)
            path.unlink(missing_ok=True)
            print(f"run: {key} 完了 {current['state']}" + (f" {current.get('reason')}" if current.get("reason") else ""),
                  file=sys.stderr)
        due, slot, next_at, reason = decide(rule, row, now, limits)
        row.update(next_at=next_at, next_reason=reason)
        if not due:
            continue
        if "at" in rule:
            if row.get("attempt_slot") != slot:
                row.update(attempt_slot=slot, attempts=0)
            row["attempts"] = int(row.get("attempts") or 0) + 1
        run_id = f"{key}-{now.strftime('%Y%m%dT%H%M%S')}"
        write_run(path, dict(run_id=run_id, key=key, stage=name, slot=slot, commands=commands, state=WAITING,
                             queued_at=now.isoformat(timespec="seconds")))
        row.update(state=WAITING, queued_at=now.isoformat(timespec="seconds"), run_id=run_id)
        print(f"run: {key} 投入（{reason}）", file=sys.stderr)


def fold(row: dict, run: dict) -> None:
    """worker の実行結果を記録に写す。記録を書くのは run だけ（worker は待ち行列のファイルだけを書く）。"""
    state = run.get("state")
    row.update(state=state, run_id=run.get("run_id"), started_at=run.get("started_at"),
               ended_at=run.get("ended_at"))
    if state == OK:
        row["last_success_at"] = run.get("ended_at")
        if run.get("slot") and "T" not in run["slot"]:
            row["last_success_slot"] = run["slot"]
        row["failures"] = 0
        row.pop("reason", None)
    else:
        row["failures"] = int(row.get("failures") or 0) + 1
        row["reason"] = run.get("reason", "")


# ---- goalie worker: 待ち行列の遅い段を順に動かす ----

ALLOWED = ("goalie", "intake_adapters", "intake_archive", "intake_mark")


def call(argv: list[str], g) -> int:
    name, rest = argv[0], argv[1:]
    if name not in ALLOWED:
        # 待ち行列のファイルは run が書く。それ以外の名前は動かさない。
        print(f"worker: 知らない段のコマンドです: {name}", file=sys.stderr)
        return 2
    try:
        if name == "goalie":
            return g.main(rest)
        module = __import__(name)
        return module.main(rest)
    except SystemExit as error:
        return error.code if isinstance(error.code, int) else 2
    except Exception as error:  # noqa: BLE001 - 1 つの段の失敗で worker を止めない
        print(f"worker: {name}: {error}", file=sys.stderr)
        return 1


def work(hub: Path, g) -> int:
    import runner
    folder = hub / RUNS
    try:
        with runner.result_export_lock(hub / WORKER_LOCK):
            failed = False
            while True:
                waiting = []
                for path in sorted(folder.glob("*.json")) if folder.is_dir() and not folder.is_symlink() else []:
                    row = read_run(path)
                    if row and row.get("state") == WAITING:
                        waiting.append((row.get("queued_at", ""), path, row))
                if not waiting:
                    return 1 if failed else 0
                _, path, row = min(waiting, key=lambda item: item[0])
                row.update(state=RUNNING, started_at=now_iso(), pid=os.getpid())
                write_run(path, row)
                print(f"worker: {row['key']} 開始", file=sys.stderr)
                outcome, reasons = OK, []
                for argv in row.get("commands") or []:
                    code = call(argv, g)
                    result = outcome_of(code)
                    if result != OK:
                        if outcome != FAILED:
                            outcome = result
                        reasons.append(f"{argv[0]} が終了コード {code}")
                row.update(state=outcome, ended_at=now_iso(), reason="; ".join(reasons))
                row.pop("pid", None)
                write_run(path, row)
                print(f"worker: {row['key']} {outcome}" + (f" {row['reason']}" if row["reason"] else ""),
                      file=sys.stderr)
                failed = failed or outcome == FAILED
    except BlockingIOError:
        print("worker: ほかの worker が動いています", file=sys.stderr)
        return 0
    except OSError as error:
        if error.errno in (11, 13, 33, 35):  # ロック中（EAGAIN・EACCES・EDEADLK 相当）
            print("worker: ほかの worker が動いています", file=sys.stderr)
            return 0
        raise


WORKER_LOG = Path(".goalie/worker.log")


def has_waiting(hub: Path) -> bool:
    folder = hub / RUNS
    if not folder.is_dir() or folder.is_symlink():
        return False
    return any((read_run(path) or {}).get("state") == WAITING for path in folder.glob("*.json"))


def detach(hub: Path, script: Path) -> int:
    """worker を切り離して起動し、すぐ戻る（Dagu の 1 回分を長い段で止めないため）。

    起動しただけでは成功扱いにしない。結果は worker が待ち行列のファイルに書き、次の run が記録に写す。
    worker が途中で消えたら、run が「結果不明」として写す。
    """
    import subprocess
    if not has_waiting(hub):
        print("worker: 待ちの段はありません", file=sys.stderr)
        return 0
    if worker_alive(hub):
        print("worker: ほかの worker が動いています", file=sys.stderr)
        return 0
    log = hub / WORKER_LOG
    log.parent.mkdir(parents=True, exist_ok=True)
    options = {}
    if os.name == "nt":
        options["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    else:
        options["start_new_session"] = True
    with log.open("a", encoding="utf-8") as stream:
        child = subprocess.Popen([sys.executable, str(script), "worker", "--dir", str(hub)],
                                 stdin=subprocess.DEVNULL, stdout=stream, stderr=stream, close_fds=True, **options)
    print(f"worker: 起動しました（pid {child.pid}。記録は {WORKER_LOG.as_posix()}）", file=sys.stderr)
    return 0


def show(hub: Path) -> int:
    data = load(hub)
    if not data["stages"]:
        print("まだ一度も動いていません")
        return 0
    for name, row in data["stages"].items():
        line = f"{name}: {row.get('state', '-')}"
        if row.get("last_success_at"):
            line += f" / 最後の成功 {row['last_success_at']}"
        if row.get("failures"):
            line += f" / 連続失敗 {row['failures']}（{row.get('reason', '')}）"
        if row.get("next_at"):
            line += f" / 次回 {row['next_at']}（{row.get('next_reason', '')}）"
        print(line)
    return 0
