"""goalie run: 薄い起動係。段の表を見て、番の段を順に呼ぶだけ。

段の中身・Obsidian・受け箱のことは知らない。持つのは次の 3 つだけ。
  - 段の表（名前・呼ぶコマンド・動かす条件）
  - 実行の記録（ハブの .goalie/schedule.json。段ごとの状態・開始・終了・最後の成功・連続失敗）
  - 段ごとの結果の 1 行（成功・対象なし・再試行・失敗）

毎分の段は固定の順で呼ぶ: vault import → proposals → cycle → jobs → vault export → vault today-sync（有効時）。
遅い段（intake・harvest など、バッチの段）は run では動かさない。別の DAG（agent-batch）が毎分呼ぶ
goalie batch が、番を決めて 1 回に 1 件だけ動かす（記録はハブの .goalie/batch.json、書くのは batch だけ）。
番の決め方は decide() 1 つに閉じ込める。当面は設定の固定の規則で、将来はこの関数だけを差し替えて動的にする。
Vault の運用ノートは vault 段、今日の管理欄は vault today-sync が書く。ほかの段は台帳・受け箱・同期フォルダにだけ書く。
vault export と vault today-sync がその回の結果をノートへ反映する。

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

import layout

SCHEDULE = Path(".goalie/schedule.json")
CONFIG = Path(".goalie/config/goalie.json")
BATCH = Path(".goalie/batch.json")
BATCH_LOCK = Path(".goalie/batch.lock")

RUNNING, UNKNOWN = "実行中", "結果不明"
DEFAULT_LIMITS = {"min_interval_min": 1, "max_interval_min": 24 * 60}
DAILY_ATTEMPTS = 3          # 毎日の段を同じ日に試す回数の上限

OK, NOTHING, RETRY, FAILED = "成功", "対象なし", "再試行", "失敗"


def now_iso() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def load(hub: Path, name: Path = SCHEDULE) -> dict:
    try:
        data = json.loads(layout.at(hub, name).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {"version": 1, "stages": {}}
    except (OSError, ValueError):
        # 記録が壊れていても段は動かす。次の保存で作り直す。
        print("run: 実行の記録を読めないので作り直します", file=sys.stderr)
        return {"version": 1, "stages": {}}
    if not isinstance(data, dict) or not isinstance(data.get("stages"), dict):
        return {"version": 1, "stages": {}}
    return data


def save(hub: Path, data: dict, name: Path = SCHEDULE) -> None:
    path = layout.at(hub, name)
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
        return isinstance(json.loads((hub / "state.json").read_text(encoding="utf-8-sig")), dict)
    except (OSError, ValueError, RecursionError):
        return False


def read_config(hub: Path) -> dict:
    """config/goalie.json。無ければ空（1 段目までの動き: 毎分の段だけを引数で動かす）。"""
    try:
        data = json.loads(layout.at(hub, CONFIG).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise ValueError(f"設定を読めません: {layout.at(hub, CONFIG)}: {error}") from error
    if not isinstance(data, dict):
        raise ValueError(f"設定はオブジェクトにしてください: {layout.at(hub, CONFIG)}")
    return data


def merged(args, config: dict) -> dict:
    """引数が設定より優先する。DAG に設定を書かない運用では、引数は --dir だけになる。"""
    run = config.get("run") if isinstance(config.get("run"), dict) else {}
    pick = lambda flag, key, default=None: flag if flag is not None else run.get(key, default)
    return dict(outbox=pick(args.outbox, "outbox"), proposal_inbox=pick(args.proposal_inbox, "proposal_inbox"),
                ledger=pick(args.ledger, "ledger"), artifact_root=pick(args.artifact_root, "artifact_root"),
                stuck_threshold_sec=pick(args.stuck_threshold_sec, "stuck_threshold_sec", 3600),
                settle_sec=pick(args.settle_sec, "settle_sec"))


def stage_table(hub: Path, args, g, config=None) -> list[tuple[str, list[list[str]] | None, str]]:
    """毎分の段。(名前, 呼ぶコマンドの並び（None なら対象なし）, 対象なしの理由)。"""
    d = str(hub)
    args = argparse.Namespace(**args) if isinstance(args, dict) else args
    vault = layout.place(hub, "obsidian.json").is_file()
    settle = ["--settle-sec", str(args.settle_sec)] if args.settle_sec is not None else []
    proposals = []
    if supports_proposal_sync(hub, g):
        if args.proposal_inbox:
            proposals.append(["proposal", "import-decisions", "--dir", d, "--inbox", args.proposal_inbox])
        if args.outbox:
            proposals.append(["proposal", "export", "--dir", d, "--outbox", args.outbox])
    jobs = [["job", "route-sync", "--dir", d]]
    if args.outbox and args.ledger:
        export = ["job", "export-results", "--dir", d, "--outbox", args.outbox, "--ledger", args.ledger]
        if args.artifact_root:
            export += ["--artifact-root", args.artifact_root]
        jobs.append(export)
    if args.outbox:
        jobs.append(["job", "detect-stuck", "--dir", d, "--outbox", args.outbox,
                     "--threshold-sec", str(args.stuck_threshold_sec)])
    table = [
        ("vault-import", [["vault", "import", "--dir", d, *settle]] if vault else None,
         "Obsidian を使っていない"),
        ("proposals", proposals or None, "提案の同期を使っていない"),
        ("cycle", [["work", "cycle", "--dir", d]] if g.is_workspace(hub) else None, "ワークスペースではない"),
        ("jobs", jobs, ""),
        ("vault-export", [["vault", "export", "--dir", d, *settle]] if vault else None,
         "Obsidian を使っていない"),
    ]
    today = (config or {}).get("today_pilot")
    if isinstance(today, dict) and today.get("enabled") is True and today.get("private_hub") is True:
        table.append(("today", [["vault", "today-sync", "--dir", d]], ""))
    return table


def run(hub: Path, args, g) -> int:
    if (hub / ".goalie/wiki-migration.json").exists():
        print("run: Wiki 移行中です。ウィザードで復元してください", file=sys.stderr)
        return 3
    if layout.migrating(hub):
        print("run: .goalie の置き場所の移行の途中なので、どの段も動かしません（ウィザードの「移行」で再開か元に戻す）",
              file=sys.stderr)
        return 3
    for path in layout.stale(hub):
        print(f"run: 移行した後なのに旧の場所に {path.name} があります。古い goalie が動いていないか確かめてください",
              file=sys.stderr)
    try:
        config = read_config(hub)
    except ValueError as error:
        print(f"run: {error}", file=sys.stderr)
        return 2
    data = load(hub)
    failed = False
    for name, commands, reason in stage_table(hub, merged(args, config), g, config):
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
    data["last_run_at"] = now_iso()
    try:
        save(hub, data)
    except OSError as error:
        print(f"run: 実行の記録を書けません: {error}", file=sys.stderr)
    return 1 if failed else 0


# ---- バッチの段（intake・harvest など）: goalie batch が番を決めて 1 回に 1 件動かす ----

def slow_stages(hub: Path, config: dict) -> list[tuple[str, str, list[list[str]], dict]]:
    """(実行のキー, 段の名前, 呼ぶコマンド, 番の規則)。設定に書いた段だけ。"""
    rules = config.get("schedule") if isinstance(config.get("schedule"), dict) else {}
    d = str(hub)
    specs = []
    intake = config.get("intake") if isinstance(config.get("intake"), dict) else None
    if intake:
        commands = []
        teams, mail = intake.get("teams") or [], intake.get("mail") or []
        meetings = intake.get("meetings") or []
        if teams or mail or meetings:
            commands.append(["intake_adapters", "--dir", d, *[f"--teams={x}" for x in teams],
                             *[f"--mail={x}" for x in mail], *[f"--meetings={x}" for x in meetings]])
        if intake.get("wiki") and intake.get("source", ["teams"]):
            archive = ["intake_archive", "--dir", d, "--wiki", intake["wiki"]]
            # 写すチャンネルが無い・空の古い設定も、すべてを写す（共有するかは archive_shared が決め、既定は共有なし）。
            for channel in intake.get("allow") or ["*"]:
                archive += ["--allow", channel]
            for source in intake.get("source") or []:
                archive += ["--source", source]
            commands.append(archive)
        if intake.get("wiki"):
            # 外部アダプタが knowledge-notes で書いたノートを読む（.knowledge-notes が無ければ何もしない）。
            commands.append(["knowledge_intake", "--dir", d, "--wiki", intake["wiki"], "run"])
        if intake.get("me"):
            mark = ["intake_mark", "--dir", d, "run"]
            for name in intake["me"]:
                mark += ["--me", name]
            commands.append(mark)
        if commands:
            specs.append(("intake", "intake", commands, rules.get("intake") or {"every_min": 5}))
    triage = config.get("feed_triage") if isinstance(config.get("feed_triage"), dict) else None
    if triage is not None:
        command = ["feed_triage", "--dir", d, "run"]
        for name in (intake or {}).get("me") or []:
            command += ["--me", name]
        if type(triage.get("max_per_day")) is int:
            command += ["--max-per-day", str(triage["max_per_day"])]
        specs.append(("feed_triage", "feed_triage", [command], rules.get("feed_triage") or {"every_min": 15}))
    cleanup = config.get("intake_cleanup") if isinstance(config.get("intake_cleanup"), dict) else None
    if cleanup is not None:
        days = cleanup.get("days") if type(cleanup.get("days")) is int and cleanup["days"] > 0 else 30
        specs.append(("intake_cleanup", "intake_cleanup", [["intake_cleanup", "--dir", d, "run", "--days", str(days)]],
                      rules.get("intake_cleanup") or {"at": "03:00", "grace_hours": 12}))
    raw = config.get("raw_cleanup") if isinstance(config.get("raw_cleanup"), dict) else None
    if raw is not None and raw.get("mode") in ("dry-run", "move"):
        days = raw.get("days") if type(raw.get("days")) is int and raw["days"] > 0 else 30
        command = ["raw_cleanup", "--dir", d, "run", "--days", str(days)] + (["--move"] if raw["mode"] == "move" else [])
        specs.append(("raw_cleanup", "raw_cleanup", [command], rules.get("raw_cleanup") or {"at": "03:30", "grace_hours": 12}))
    harvest = config.get("harvest") if isinstance(config.get("harvest"), dict) else None
    if harvest is not None:
        for goal in harvest.get("goals") or [d]:
            key = "harvest" if goal == d else "harvest@" + hashlib.sha256(goal.encode()).hexdigest()[:8]
            specs.append((key, "harvest", [["goalie", "intake", "harvest", "--dir", goal]],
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
        last = parse_time(row.get("ended_at")) or parse_time(row.get("started_at"))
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


ALLOWED = ("goalie", "intake_adapters", "intake_archive", "knowledge_intake", "intake_mark", "feed_triage",
           "intake_cleanup", "raw_cleanup")


def call(argv: list[str], g) -> int:
    name, rest = argv[0], argv[1:]
    if name not in ALLOWED:
        print(f"batch: 知らない段のコマンドです: {name}", file=sys.stderr)
        return 2
    try:
        if name == "goalie":
            return g.main(rest)
        module = __import__(name)
        return module.main(rest)
    except SystemExit as error:
        return error.code if isinstance(error.code, int) else 2
    except Exception as error:  # noqa: BLE001 - 段の失敗は記録して batch は正常に終える
        print(f"batch: {name}: {error}", file=sys.stderr)
        return 1


def pick(candidates: list, last_kind: str | None):
    """番の段から 1 件選ぶ。前の回と違う種類を先に（取り込みと harvest を交互に）、同じなら長く待った方を先に。

    まだ一度も動いていない段どうしは、段の表の順（取り込みが先）にする。
    """
    def order(numbered):
        index, (key, name, _commands, _rule, row) = numbered
        return (name == last_kind, row.get("ended_at") or "", index)
    return min(enumerate(candidates), key=order)[1]


def batch(hub: Path, g, now: dt.datetime | None = None) -> int:
    """agent-batch が毎分呼ぶ。番の段を 1 件だけ前景で動かし、記録（.goalie/batch.json）を書く。"""
    import runner
    if (hub / ".goalie/wiki-migration.json").exists():
        print("batch: Wiki 移行中です。ウィザードで復元してください", file=sys.stderr)
        return 3
    if layout.migrating(hub):
        print("batch: .goalie の置き場所の移行の途中なので動かしません", file=sys.stderr)
        return 3
    try:
        config = read_config(hub)
    except ValueError as error:
        print(f"batch: {error}", file=sys.stderr)
        return 2
    try:
        with runner.result_export_lock(hub / BATCH_LOCK):
            if (hub / ".goalie/wiki-migration.json").exists():
                return 3
            try:
                config = read_config(hub)
            except ValueError as error:
                print(f"batch: {error}", file=sys.stderr)
                return 2
            return _batch(hub, g, config, now or dt.datetime.now().astimezone())
    except OSError as error:
        if isinstance(error, BlockingIOError) or error.errno in (11, 13, 33, 35):  # ロック中
            print("batch: ほかの batch が動いています", file=sys.stderr)
            return 0
        raise


def _batch(hub: Path, g, config: dict, now: dt.datetime) -> int:
    data = load(hub, BATCH)
    stamp = now.isoformat(timespec="seconds")
    for key, row in data["stages"].items():
        if isinstance(row, dict) and row.get("state") == RUNNING:
            # 前の batch が途中で止まった（Dagu の時間切れなど）。成功とも失敗とも言えないので「結果不明」。
            # 外へ依頼を出す段は、送る前に「この ID で送る」を残しているので、次の回に照合してから続ける。
            row.update(state=UNKNOWN, ended_at=stamp, reason="前の batch が途中で止まった（時間切れなど）",
                       failures=int(row.get("failures") or 0) + 1)
            print(f"batch: {key} {UNKNOWN}（前の batch が途中で止まった）", file=sys.stderr)
    limits = {**DEFAULT_LIMITS, **{k: v for k, v in (config.get("schedule") or {}).items()
                                    if k in DEFAULT_LIMITS}}
    candidates = []
    for key, name, commands, rule in slow_stages(hub, config):
        row = data["stages"].setdefault(key, {})
        due, slot, next_at, reason = decide(rule, row, now, limits)
        if due:
            candidates.append((key, name, commands, rule, dict(row, _slot=slot, _reason=reason, _next=next_at,
                                                               _due=row.get("next_at"))))
        else:
            row.update(next_at=next_at, next_reason=reason)
    if not candidates:
        data["last_batch_at"] = stamp
        save(hub, data, BATCH)
        print("batch: 番の段はありません", file=sys.stderr)
        return 0
    key, name, commands, rule, chosen = pick(candidates, data.get("last_kind"))
    row = data["stages"][key]
    slot = chosen["_slot"]
    if "at" in rule:
        if row.get("attempt_slot") != slot:
            row.update(attempt_slot=slot, attempts=0)
        row["attempts"] = int(row.get("attempts") or 0) + 1
    waited = None
    due_at = parse_time(chosen["_due"])
    if due_at:
        waited = max(0, int((now - due_at).total_seconds()))
    row.update(state=RUNNING, stage=name, slot=slot, started_at=stamp, run_id=f"{key}-{now.strftime('%Y%m%dT%H%M%S')}",
               next_at=chosen["_next"], next_reason=chosen["_reason"], waited_sec=waited)
    row.pop("ended_at", None)
    data["last_kind"] = name
    save(hub, data, BATCH)   # 動かす前に「実行中」を残す。止められたら次の回が「結果不明」にする
    print(f"batch: {key} 開始（{chosen['_reason']}" + (f"、{waited} 秒待ち" if waited else "") + "）", file=sys.stderr)
    clock = time.monotonic()
    outcome, reasons = OK, []
    for argv in commands:
        code = call(argv, g)
        result = outcome_of(code)
        if result != OK:
            if outcome != FAILED:
                outcome = result
            reasons.append(f"{argv[0]} が終了コード {code}")
    seconds = round(time.monotonic() - clock, 1)
    ended = now_iso()
    row.update(state=outcome, ended_at=ended, seconds=seconds)
    if outcome == OK:
        row.update(last_success_at=ended, failures=0)
        if slot and "T" not in slot:
            row["last_success_slot"] = slot
        row.pop("reason", None)
    else:
        row.update(failures=int(row.get("failures") or 0) + 1, reason="; ".join(reasons))
    data["last_batch_at"] = ended
    save(hub, data, BATCH)
    print(f"batch: {key} {outcome}（{seconds} 秒）" + (f" {row['reason']}" if row.get("reason") else ""),
          file=sys.stderr)
    return 1 if outcome == FAILED else 0


def show(hub: Path) -> int:
    """毎分の段（run）とバッチの段（batch）の前回・次回・理由を見るだけ。"""
    shown = False
    for label, name in (("毎分", SCHEDULE), ("バッチ", BATCH)):
        for key, row in load(hub, name)["stages"].items():
            if not isinstance(row, dict):
                continue
            line = f"{label} {key}: {row.get('state', '-')}"
            if row.get("last_success_at"):
                line += f" / 最後の成功 {row['last_success_at']}"
            if row.get("failures"):
                line += f" / 連続失敗 {row['failures']}（{row.get('reason', '')}）"
            if row.get("next_at"):
                line += f" / 次回 {row['next_at']}（{row.get('next_reason', '')}）"
            print(line)
            shown = True
    if not shown:
        print("まだ一度も動いていません")
    return 0
