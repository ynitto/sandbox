"""goalie run: 薄い起動係。段の表を見て、番の段を順に呼ぶだけ。

段の中身・Obsidian・受け箱のことは知らない。持つのは次の 3 つだけ。
  - 段の表（名前・呼ぶコマンド・動かす条件）
  - 実行の記録（ハブの .goalie/schedule.json。段ごとの状態・開始・終了・最後の成功・連続失敗）
  - 段ごとの結果の 1 行（成功・対象なし・再試行・失敗）

毎分の段は固定の順で呼ぶ: vault import → derivatives（派生物の出典 ID の棚卸し。番のときだけ進む）→ proposals →
cycle → jobs → vault export → vault today-sync（有効時）。
遅い段（marking（印付け）・harvest など、バッチの段）は run では動かさない。別の DAG（agent-batch）が毎分呼ぶ
goalie batch が、番を決めて 1 回に 1 件だけ動かす（記録はハブの .goalie/batch.json、書くのは batch だけ）。
番の決め方は decide() 1 つに閉じ込める。当面は設定の固定の規則で、将来はこの関数だけを差し替えて動的にする。
Vault の運用ノートは vault 段、今日の管理欄は vault today-sync が書く。ほかの段は台帳・受け箱・同期フォルダにだけ書く。
vault export と vault today-sync がその回の結果をノートへ反映する。

どれかの段が失敗しても、後ろの段は呼ぶ（いまの DAG のステップを独立に動かしていたのと同じ）。
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import datetime as dt
import hashlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path

import event_switch
import layout
import posts

SCHEDULE = Path(".goalie/schedule.json")
CONFIG = Path(".goalie/config/goalie.json")
BATCH = Path(".goalie/batch.json")
BATCH_LOCK = Path(".goalie/batch.lock")
UPDATE_LOCK = Path(".goalie/update.lock")
RUNS = Path(".goalie/batch-runs")   # バッチの実行履歴（日付ごとの YYYY-MM-DD.jsonl。追記のみ。layout.at で解決）
RUNS_KEEP_DAYS = 30

RUNNING, UNKNOWN = "実行中", "結果不明"
DEFAULT_LIMITS = {"min_interval_min": 1, "max_interval_min": 24 * 60}
DAILY_ATTEMPTS = 3          # 時刻の段を同じ予定枠で試す回数の上限

OK, NOTHING, RETRY, FAILED = "成功", "対象なし", "再試行", "失敗"
# 実行履歴の reason_code は固定の列挙だけ。理由の文（終了コード・設定の誤りの内容など）は履歴に入れない。
REASON_CODES = {OK: "ok", NOTHING: "nothing", RETRY: "retry", FAILED: "failed"}
CONFIG_ERROR_CODE = "config_error"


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
                idle_threshold_sec=run.get("idle_threshold_sec", 1800),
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
    ledger = ["--ledger", args.ledger] if args.outbox and args.ledger else []
    jobs = [["system", "targets", "sync", "--dir", d],
            ["system", "jobs", "sync-approvals", "--dir", d, *(["--outbox", args.outbox] if args.outbox else []), *ledger]]
    if args.outbox and args.ledger:
        export = ["system", "jobs", "export", "--dir", d, "--outbox", args.outbox, "--ledger", args.ledger]
        if args.artifact_root:
            export += ["--artifact-root", args.artifact_root]
        jobs.append(export)
    if args.outbox:
        jobs.append(["system", "jobs", "notify-stuck", "--dir", d, "--outbox", args.outbox,
                     "--threshold-sec", str(args.stuck_threshold_sec),
                     "--idle-sec", str(getattr(args, "idle_threshold_sec", 1800)), *ledger])
    table = [
        ("vault-import", [["vault", "import", "--dir", d, *settle]] if vault else None,
         "Obsidian を使っていない"),
        # 派生物の出典 ID の棚卸し。未完走・期限超過（最終完了から 24 時間超）・逆引きの差分・
        # 共有側の残存や反映待ち・停止失敗があるとき 1 区切り進める（安全機構なので設定では止めない。
        # 集約マークダウン未設定のハブでも旧形式は確かめる）。
        ("derivatives", [["system", "derivatives", "run", "--dir", d, "--if-due"]], ""),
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
        print("run: Wiki 移行中です。goalie system setup で復元してください", file=sys.stderr)
        return 3
    if layout.migrating(hub):
        print("run: .goalie の置き場所の移行の途中なので、どの段も動かしません（goalie system setup の「移行」で再開か元に戻す）",
              file=sys.stderr)
        return 3
    # 更新中に agent-cycle が配置途中のモジュールや設定を使わないようにする。
    import runner
    with ExitStack() as locks:
        try:
            locks.enter_context(runner.result_export_lock(hub / UPDATE_LOCK))
        except (BlockingIOError, PermissionError):
            print("run: 自動更新またはほかの run が動いています", file=sys.stderr)
            return 3
        return _run(hub, args, g)


def _run(hub: Path, args, g) -> int:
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


# ---- バッチの段（marking（印付け）・harvest など）: goalie batch が番を決めて 1 回に 1 件動かす ----

def curate_rule(hub: Path, config: dict, now: dt.datetime | None = None) -> dict:
    """ナレッジの整理の番の規則（schedule.knowledge_curate を書いていないとき）。

    未処理＋再訪待ちの件数（knowledge_curate の台帳）から決める。規則と既定値は knowledge_curate.interval_rule だけが持つ
    （循環を避けて、ここで遅延して読み込む）。台帳の異常は knowledge_curate 側で導入期の間隔に倒す。"""
    try:
        import knowledge_curate
        return knowledge_curate.schedule_rule(hub, config, now)
    except Exception as error:  # noqa: BLE001 - 読み込みに失敗しても batch のほかの段は止めない
        print(f"batch: ナレッジの整理の間隔を決められないので 15 分ごとにします（{type(error).__name__}）",
              file=sys.stderr)
        return {"every_min": 15, "reason": "間隔を決められない"}


def slow_stages(hub: Path, config: dict, now: dt.datetime | None = None) -> list[tuple[str, str, list[list[str]], dict]]:
    """(実行のキー, 段の名前, 呼ぶコマンド, 番の規則)。設定に書いた段だけ。"""
    rules = config.get("schedule") if isinstance(config.get("schedule"), dict) else {}
    d = str(hub)
    specs = []
    try:
        block = posts.config_block(config)
    except ValueError:
        # 投稿設定が壊れても、日次の棚卸しと共有境界の監査は止めない。
        block = {}
    # 取り込み（取得と集約マークダウンづくり）は外の仕組みが行う。goalie の段は、集約マークダウンを読んで
    # 担当・期限・返信待ちの印を台帳に付ける印付け（marking の段）だけ（本人の呼び名があるとき）。
    if (block.get("public") or block.get("private")) and block.get("me"):
        mark = ["posts_mark", "run", "--dir", d]
        for name in block["me"]:
            mark += ["--me", name]
        specs.append(("marking", "marking", [mark], rules.get("marking", {"every_min": 5})))
    # 振り分けとまとめを動かすかは event_switch が一覧（obsidian.json）と goalie.json から決める。
    # 各段の run と依頼の取り出しも同じ判定を使うので、ここで省いた段が別の経路で動くことはない。
    state = event_switch.effective(hub, config)
    triage = config.get("event_triage") if isinstance(config.get("event_triage"), dict) else {}
    triage_rule = rules.get("event_triage", {"every_min": 15})
    if state["triage"]:
        command = ["event_triage", "--dir", d, "run"]
        for name in block.get("me") or []:
            command += ["--me", name]
        if type(triage.get("max_per_day")) is int:
            command += ["--max-per-day", str(triage["max_per_day"])]
        specs.append(("event_triage", "event_triage", [command], triage_rule))
    if state["digest"]:
        specs.append(("knowledge_digest", "knowledge_digest", [["goalie", "knowledge", "digest", "--dir", d]],
                      rules.get("knowledge_digest", triage_rule)))
    if event_switch.pages(hub, config):
        specs.append(("knowledge_pages", "knowledge_pages", [["goalie", "knowledge", "pages", "--dir", d]],
                      rules.get("knowledge_pages", triage_rule)))
    # ナレッジの整理（Wiki の整理と記憶の昇華の提案）は少しずつ進める独立段。間隔は未処理＋再訪待ちの件数で決める
    # （多い・不明なら 15 分、少なければ 30 分、0 件が続けば 60 分→360 分→日次）。schedule.knowledge_curate を
    # 書けば探索だけ固定する。共有の撤回と回答は安定期も 15 分ごとに確かめる。無効でも共有の撤回・監査は続ける。
    curate = config.get("knowledge_curate")
    if not (isinstance(curate, dict) and curate.get("enabled") is False):
        specs.append(("knowledge_curate", "knowledge_curate", [["goalie", "knowledge", "curate", "--dir", d]],
                      rules["knowledge_curate"] if "knowledge_curate" in rules else curate_rule(hub, config, now)))
    specs.append(("knowledge_curate_audit", "knowledge_curate_audit",
                  [["goalie", "knowledge", "audit", "--dir", d]],
                  {"every_min": 15, "max_every_min": 15, "reason": "共有境界の監査の"}))
    harvest = config.get("harvest") if isinstance(config.get("harvest"), dict) else None
    if harvest is not None:
        for goal in harvest.get("goals") or [d]:
            key = "harvest" if goal == d else "harvest@" + hashlib.sha256(goal.encode()).hexdigest()[:8]
            specs.append((key, "harvest", [["goalie", "posts", "harvest", "--dir", goal]],
                          rules.get("harvest", {"at": ["06:00", "13:00", "20:00"], "grace_hours": 6})))
    update = config.get("auto_update")
    if isinstance(update, dict) and update.get("enabled") is True:
        specs.append(("auto_update", "auto_update", [["auto_update", d]],
                      rules.get("auto_update", {"at": "06:00", "grace_hours": 12})))
    return specs


def batch_stages(hub: Path, config: dict, now: dt.datetime | None = None) -> list[tuple[str, str, list[list[str]], dict]]:
    """batch が番を決める段の全体: 設定に書いた段（slow_stages）と、設定によらず常に置く安全機構の日次段。

    派生物の出典 ID の棚卸し（derivatives）は毎日 1 回、新しい全件照合を始める（続きは毎分の derivatives 段が
    進める）。時刻は harvest の朝の枠（06:00）より前の 04:30。schedule.derivatives で番だけ変えられる。"""
    rules = config.get("schedule") if isinstance(config.get("schedule"), dict) else {}
    daily = ("derivatives", "derivatives", [["goalie", "system", "derivatives", "run", "--dir", str(hub)]],
             rules.get("derivatives", {"at": "04:30", "grace_hours": 6}))
    return [*slow_stages(hub, config, now), daily, *retention_stage(hub, config, rules)]


def retention_stage(hub: Path, config: dict, rules: dict) -> list[tuple[str, str, list[list[str]], dict]]:
    """古い記録の時限削除（1 日 1 回）。夜に PC が止まっていても日中に回るよう、猶予を長くする。"""
    import retention
    try:
        enabled, days = retention.settings(config)
    except ValueError:
        enabled, days = True, None   # 段は呼び、コマンドが設定の誤りとして何も消さずに失敗を残す。未設定は settings が enabled=False を返す
    if not enabled:
        return []
    commands = [["goalie", "system", "prune", "--dir", str(hub), "--apply"]]
    harvest = config.get("harvest") if isinstance(config.get("harvest"), dict) else {}
    if days is not None:
        commands += [["goalie", "system", "prune", "--dir", goal, "--days", str(days), "--apply"]
                     for goal in harvest.get("goals") or [] if goal != str(hub)]
    return [("retention", "retention", commands, rules.get("retention", {"at": "03:30", "grace_hours": 20}))]


def parse_time(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    try:
        return dt.datetime.fromisoformat(value)
    except ValueError:
        return None


def _number(rule: dict, key: str, default):
    value = rule.get(key, default)
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or value != value or value < 0 or value == float("inf")):   # NaN・負・無限大も不正
        raise ValueError(f"番の規則 {key} は 0 以上の数で書いてください: {value!r}")
    return value


def _at_times(at) -> list[tuple[int, int]]:
    """番の規則の at（"04:30" か ["06:00", "13:00"]）を (時, 分) の並びにする。不正なら ValueError。"""
    listed = list(at) if isinstance(at, (list, tuple)) else [at]
    if not listed:
        raise ValueError("番の規則 at が不正です: 時刻が 1 つもありません")
    times = set()
    for value in listed:
        hour, sep, minute = value.partition(":") if isinstance(value, str) else ("", "", "")
        if (not sep or not (hour.isascii() and hour.isdigit() and 1 <= len(hour) <= 2)
                or not (minute.isascii() and minute.isdigit() and len(minute) == 2)
                or not (0 <= int(hour) <= 23 and 0 <= int(minute) <= 59)):
            raise ValueError(f"番の規則 at が不正です: {value!r}（\"HH:MM\"、時は 0〜23、分は 0〜59）")
        times.add((int(hour), int(minute)))
    return sorted(times)


def at_rule(rule: dict) -> bool:
    """時刻の規則か（every_min があればそちらを優先するので時刻の規則ではない）。"""
    return "at" in rule and "every_min" not in rule


SLOT = "%Y-%m-%dT%H:%M"


def _wall(value: dt.datetime, now: dt.datetime) -> dt.datetime:
    """now と同じ地方時の、時差を持たない時刻にする（予定枠は地方時の壁時計で比べる）。"""
    if value.tzinfo is not None and now.tzinfo is not None:
        value = value.astimezone(now.tzinfo)
    return value.replace(tzinfo=None)


def watermark(row: dict, now: dt.datetime) -> dt.datetime | None:
    """成功の記録から「ここまでの予定枠は済んだ」時刻を求める（時差を持たない地方時）。

    last_success_slot が "YYYY-MM-DDTHH:MM" ならその時刻。日付だけ（単一時刻の台帳）なら、その日以降の
    last_success_at があればその時刻、無ければその日の終わり。規則を変えた直後や時計を戻したときに、
    済んだ時刻より前の枠をやり直さないために使う。"""
    slot = row.get("last_success_slot")
    if not isinstance(slot, str) or not slot:
        return None
    try:
        return dt.datetime.strptime(slot, SLOT)
    except ValueError:
        pass
    try:
        day = dt.date.fromisoformat(slot)
    except ValueError:
        return None
    success = parse_time(row.get("last_success_at")) if isinstance(row.get("last_success_at"), str) else None
    if success is not None:
        success = _wall(success, now)
        if success.date() >= day:
            return success
    return dt.datetime.combine(day, dt.time(23, 59, 59))


KNOWLEDGE_ORDER = ("event_triage", "knowledge_digest", "knowledge_pages")


def _interval(rule: dict, row: dict, limits: dict) -> tuple[int, dt.datetime | None]:
    low = max(1, int(limits.get("min_interval_min", 1)))
    high = max(low, int(limits.get("max_interval_min", 24 * 60)))
    every = min(max(int(_number(rule, "every_min", 0)), low), high)
    every = min(every, max(1, int(_number(rule, "max_every_min", high))))
    last = parse_time(row.get("ended_at")) or parse_time(row.get("started_at"))
    return every, last


def _due_at(rule: dict, row: dict, slot: str, now: dt.datetime, limits: dict) -> dt.datetime:
    """番になった段が、選ばれるのを待ち始めた時刻。"""
    if "every_min" in rule:
        every, last = _interval(rule, row, limits)
        if last is None:
            # 初回は、前の batch で選ばれずに残った待ち始めを引き継ぐ。
            return min(parse_time(row.get("next_at")) or now, now)
        return min(last + dt.timedelta(minutes=every), now)
    due = dt.datetime.fromisoformat(slot).replace(tzinfo=now.tzinfo)
    if "T" not in slot:
        hour, minute = _at_times(rule["at"])[0]
        due = due.replace(hour=hour, minute=minute)
    return due


def decide(rule: dict, row: dict, now: dt.datetime, limits: dict) -> tuple[bool, str, str, str]:
    """番かどうかを決める。(番か, 予定枠, 次の予定, 理由)。将来はこの関数だけを差し替えて動的にする。

    どう決めても、最短・最長の間隔（limits）の中に収める。規則が不正なら ValueError（呼ぶ側がその段だけ失敗にする）。
    """
    if not isinstance(rule, dict):
        raise ValueError(f"番の規則はオブジェクトで書いてください: {rule!r}")
    if "every_min" in rule:
        every, last = _interval(rule, row, limits)
        slot = now.strftime("%Y-%m-%dT%H:%M")
        # 間隔を件数などから決めた規則は、その理由（「未処理＋再訪待ち N 件の」など）を添える。
        why = rule.get("reason") if isinstance(rule.get("reason"), str) and rule.get("reason") else ""
        label = f"{why}ため {every} 分ごと" if why else f"{every} 分ごと"
        if last is None or last > now or (now - last).total_seconds() >= every * 60:
            return True, slot, (now + dt.timedelta(minutes=every)).isoformat(timespec="seconds"), label
        return False, "", (last + dt.timedelta(minutes=every)).isoformat(timespec="seconds"), label
    # at は "04:30" か ["06:00", "13:00", "20:00"]。予定枠は単一時刻なら日付（従来の台帳と同じ）、
    # 複数時刻なら "YYYY-MM-DDTHH:MM"。
    times = _at_times(rule.get("at"))
    multi = len(times) > 1
    hours = _number(rule, "grace_hours", 6)
    if hours > 24 * 7:
        raise ValueError(f"番の規則 grace_hours は 168 時間以下で書いてください: {hours!r}")
    grace = dt.timedelta(hours=float(hours))
    label = "・".join(f"{hour:02d}:{minute:02d}" for hour, minute in times)
    # 昨日・今日・明日の枠を並べ、now 以前で最も新しい枠だけを対象にする（逃した枠を重ねて回さない）。
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    slots = [midnight.replace(hour=hour, minute=minute) + dt.timedelta(days=day)
             for day in (-1, 0, 1) for hour, minute in times]
    latest = max(t for t in slots if t <= now)
    upcoming = min(t for t in slots if t > now).isoformat(timespec="seconds")
    slot = latest.strftime(SLOT) if multi else latest.date().isoformat()
    if multi:
        which = f"{latest:%H:%M} の枠"
    else:
        which = "今日の分" if latest.date() == now.date() else "前の日の分"
    if row.get("last_success_slot") == slot:
        return False, "", upcoming, f"{which}は済んだ（毎日 {label}）"
    # 済んだ時刻（水位）以前の枠はやり直さない（規則を変えた直後・時計を戻したとき）。
    mark = watermark(row, now)
    if mark is not None and _wall(latest, now) <= mark:
        return False, "", upcoming, f"{which}は済んだ（{mark:%Y-%m-%d %H:%M} までの枠は成功済み。毎日 {label}）"
    if now > latest + grace:
        return False, "", upcoming, f"猶予を過ぎたので{which}は飛ばした（逃した枠はまとめて回さない。毎日 {label}）"
    if row.get("attempt_slot") == slot and int(row.get("attempts") or 0) >= DAILY_ATTEMPTS:
        return False, "", upcoming, f"{which}は {DAILY_ATTEMPTS} 回失敗した"
    return True, slot, upcoming, f"毎日 {label}（猶予 {grace}）"


ALLOWED = ("goalie", "posts_mark", "event_triage", "auto_update")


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
    """番の段から 1 件選ぶ。前の回と違う種類を先に（印付けと harvest を交互に）、同じなら長く待った方を先に。

    まだ一度も動いていない段どうしは、段の表の順（印付けが先）にする。
    """
    def order(numbered):
        index, (key, name, _commands, _rule, row) = numbered
        return (name == last_kind, row.get("ended_at") or "", index)
    chosen = min(enumerate(candidates), key=order)[1]
    # 3 段の直後は、後から番になった上流が下流を追い越し続けないようにする。
    if chosen[0] in KNOWLEDGE_ORDER:
        for priority in KNOWLEDGE_ORDER:
            if priority == chosen[0]:
                break
            for candidate in candidates:
                if candidate[0] != priority:
                    continue
                if last_kind not in KNOWLEDGE_ORDER or candidate[4]["_due"] == chosen[4]["_due"]:
                    return candidate
                upstream = parse_time(candidate[4]["_due"])
                due = parse_time(chosen[4]["_due"])
                if upstream and due and (upstream.tzinfo is None) == (due.tzinfo is None) and upstream <= due:
                    return candidate
    return chosen


def batch(hub: Path, g, now: dt.datetime | None = None) -> int:
    """agent-batch が毎分呼ぶ。番の段を 1 件だけ前景で動かし、記録（.goalie/batch.json）を書く。"""
    import runner
    if (hub / ".goalie/wiki-migration.json").exists():
        print("batch: Wiki 移行中です。goalie system setup で復元してください", file=sys.stderr)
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


def config_error(row: dict, reason: str, stamp: str) -> bool:
    """規則が不正な段を「失敗」として残す。同じ理由が続く間は連続失敗を毎分は数えない（理由が変わったら数える）。

    直る前の状態は before_config_error に控え、直ったら戻す（設定の誤りで段の実行の記録を上書きしたままにしない）。
    新しく数えたときだけ True（実行履歴にも同じときだけ 1 行残し、毎分の重複で埋めない）。"""
    if row.get("state") == FAILED and row.get("reason") == reason:
        return False
    if "before_config_error" not in row:
        row["before_config_error"] = {k: row[k] for k in ("state", "reason", "failures", "next_at", "next_reason")
                                      if k in row}
    row.update(state=FAILED, reason=reason, failures=int(row.get("failures") or 0) + 1,
               config_error_at=stamp, next_reason=reason)
    row.pop("next_at", None)
    return True


def config_recovered(row: dict) -> None:
    """規則が直ったら、設定不正の前の記録に戻す（あとは通常どおり番を決める）。"""
    before = row.pop("before_config_error", None)
    if before is None:
        return
    row.pop("config_error_at", None)
    for key in ("state", "reason", "failures", "next_at", "next_reason"):
        if key in before:
            row[key] = before[key]
        else:
            row.pop(key, None)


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
    for key, name, commands, rule in batch_stages(hub, config, now):
        # 初回に旧段の時刻を移す。済んだ枠は規則も引き継ぐ場合だけ移す。失敗や試行回数は仕事ごとに数える。
        if key in ("knowledge_digest", "knowledge_pages") and key not in data["stages"]:
            old = data["stages"].get("event_triage", {})
            fields = ("started_at", "ended_at", "last_success_at", "next_at")
            if key not in (config.get("schedule") or {}):
                fields += ("last_success_slot",)
            data["stages"][key] = {field: old[field] for field in fields if field in old}
        row = data["stages"].setdefault(key, {})
        try:
            due, slot, next_at, reason = decide(rule, row, now, limits)
        except ValueError as error:
            # 規則が不正な段だけ失敗として残し、ほかの段の判定と実行は続ける。
            if config_error(row, f"設定不正: {error}", stamp):
                history(hub, now.date(), {"run_id": run_id(key, now), "stage": name, "event": "end", "at": stamp,
                                          "state": FAILED, "reason_code": CONFIG_ERROR_CODE})
            print(f"batch: {key} {FAILED}（設定不正: {error}）", file=sys.stderr)
            continue
        config_recovered(row)
        if due:
            if key in KNOWLEDGE_ORDER:
                row["next_at"] = _due_at(rule, row, slot, now, limits).isoformat(timespec="seconds")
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
    if at_rule(rule):   # 時刻の規則だけ枠ごとの試行回数を数える（every_min があればそちらが優先）
        if row.get("attempt_slot") != slot:
            row.update(attempt_slot=slot, attempts=0)
        row["attempts"] = int(row.get("attempts") or 0) + 1
    waited = None
    due_at = parse_time(chosen["_due"])
    if due_at:
        waited = max(0, int((now - due_at).total_seconds()))
    row.update(state=RUNNING, stage=name, slot=slot, started_at=stamp, run_id=run_id(key, now),
               next_at=chosen["_next"], next_reason=chosen["_reason"], waited_sec=waited)
    row.pop("ended_at", None)
    data["last_kind"] = name
    save(hub, data, BATCH)   # 動かす前に「実行中」を残す。止められたら次の回が「結果不明」にする
    history(hub, now.date(), {"run_id": row["run_id"], "stage": name, "event": "start", "at": stamp,
                              "waited_sec": waited})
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
        if slot and at_rule(rule):   # 時刻の規則の枠だけ（every_min の枠は記録しない。併存時も every_min が優先）
            row["last_success_slot"] = slot
        row.pop("reason", None)
    else:
        row.update(failures=int(row.get("failures") or 0) + 1, reason="; ".join(reasons))
    data["last_batch_at"] = ended
    save(hub, data, BATCH)
    history(hub, now.date(), {"run_id": row["run_id"], "stage": name, "event": "end", "at": ended, "state": outcome,
                              "seconds": seconds, "reason_code": REASON_CODES.get(outcome, "failed")})
    print(f"batch: {key} {outcome}（{seconds} 秒）" + (f" {row['reason']}" if row.get("reason") else ""),
          file=sys.stderr)
    return 1 if outcome == FAILED else 0


# ---- バッチの実行履歴（.goalie/batch-runs/YYYY-MM-DD.jsonl。移行後は .goalie/log/batch-runs/） ----
#
# 責務の分け方: 次の実行を決める正本は最終状態の batch.json だけ。実行履歴は「batch が何をしたか」を後から
# 見るための記録で、番の判定・連続失敗・結果不明の判定には使わない（消えても batch の動きは変わらない）。
# だから履歴の書き込みに失敗しても batch は止めず、stderr に 1 行出すだけにする。
# 1 行は {run_id, stage, event: start|end, at} と、開始行の waited_sec、終了行の {state, seconds, reason_code}。stage は固定の段名
# （harvest の目標ごとのキー harvest@<hash> ではなく harvest。集計も段名でまとめる）。run_id は batch.json と
# 照合するのでキーから作る。reason_code は固定の
# 列挙（REASON_CODES・CONFIG_ERROR_CODE）だけで、理由の文・題・パス・例外の文は書かない。
# 開始行だけで終了行のない実行は、読み出すときに「結果不明」とする（batch.json がまだ「実行中」の同じ run_id は除く。
# 次の batch が batch.json を「結果不明」にするのと同じ判定。履歴へは補記しない）。

def run_id(key: str, now: dt.datetime) -> str:
    return f"{key}-{now.strftime('%Y%m%dT%H%M%S')}"


def history(hub: Path, day: dt.date, entry: dict) -> None:
    """実行履歴に 1 行足し、保持の日数より古い日付のファイルを消す。失敗しても batch は続ける。

    ファイルは実行を始めた日（day）で選ぶ。開始行と終了行が日付をまたいで別のファイルに分かれないように。"""
    try:
        folder = layout.at(hub, RUNS)
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / f"{day.isoformat()}.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
        oldest = day - dt.timedelta(days=RUNS_KEEP_DAYS)
        for path in folder.glob("*.jsonl"):
            try:
                dated = dt.date.fromisoformat(path.stem)
            except ValueError:
                continue   # 日付として読めないファイルには触らない
            if path.stem != dated.isoformat():
                continue   # 20261101 のような別の綴りも日付として読めるが、ここで書いた名前ではないので触らない
            if dated < oldest and path.is_file():
                path.unlink(missing_ok=True)
    except Exception as error:   # noqa: BLE001  履歴は過去を見るための記録。書けなくても段の実行は止めない
        print(f"batch: 実行履歴を書けませんでした（{type(error).__name__}）", file=sys.stderr)


def _aware(value) -> dt.datetime | None:
    moment = parse_time(value) if isinstance(value, str) else None
    return moment if moment and moment.tzinfo else None


def recent_runs(hub: Path, now: dt.datetime, hours: int = 24) -> list[dict]:
    """直近 hours 時間に始まった（設定不正は記録された）実行を、時刻と run_id の順で返す。

    結果は終了行の state。終了行がなければ、batch.json で同じ run_id が「実行中」なら実行中、ほかは結果不明。"""
    since = now - dt.timedelta(hours=hours)
    folder = layout.at(hub, RUNS)
    runs: dict[str, dict] = {}
    # ファイルは書いた側の地方時の日付で分かれる。読む側とタイムゾーンが違っても取りこぼさないよう前後 1 日ずつ
    # 広く読み、範囲は各行の時刻で絞る。
    day = since.date() - dt.timedelta(days=1)
    while day <= now.date() + dt.timedelta(days=1):
        try:
            lines = (folder / f"{day.isoformat()}.jsonl").read_text(encoding="utf-8").splitlines()
        except (OSError, ValueError):
            lines = []
        for line in lines:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if not isinstance(entry, dict) or not isinstance(entry.get("run_id"), str) \
                    or not isinstance(entry.get("stage"), str):
                continue
            run = runs.setdefault(entry["run_id"], {"run_id": entry["run_id"], "stage": entry["stage"]})
            if entry.get("event") == "start":
                run["at"] = entry.get("at")
                waited = entry.get("waited_sec")
                if type(waited) is int and waited >= 0:
                    run["waited_sec"] = waited
            elif entry.get("event") == "end":
                run["end"] = entry
        day += dt.timedelta(days=1)
    # 壊れた値（リストなど）で show 全体を落とさないよう、文字列であることを確かめてから使う。
    running = {row["run_id"] for row in load(hub, BATCH)["stages"].values()
               if isinstance(row, dict) and isinstance(row.get("state"), str) and row["state"] == RUNNING
               and isinstance(row.get("run_id"), str)}
    result = []
    for run in runs.values():
        end = run.pop("end", None)
        at = _aware(run.get("at")) or _aware(end.get("at") if end else None)
        if at is None or not since <= at <= now:
            continue
        if end is None:
            state, seconds = (RUNNING if run["run_id"] in running else UNKNOWN), None
        else:
            state = end.get("state")
            if not isinstance(state, str) or state not in REASON_CODES:
                state = UNKNOWN
            seconds = end.get("seconds")
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
            seconds = None   # 測っていない秒数は 0 にしない
        result.append(dict(run, at=at.isoformat(timespec="seconds"), state=state, seconds=seconds, _at=at))
    result.sort(key=lambda run: (run.pop("_at"), run["run_id"]))
    return result


def show_recent(hub: Path, now: dt.datetime, limit: int = 5) -> None:
    """直近 24 時間の段ごとの結果別の回数と、新しい順の直近数件（情報だけ。警告にはしない）。"""
    runs = recent_runs(hub, now)
    if not runs:
        print("直近24時間のバッチ: 実行の記録はありません")
        return
    print("直近24時間のバッチ:")
    for stage in sorted({run["stage"] for run in runs}):
        counts = {state: 0 for state in (OK, NOTHING, RETRY, FAILED, UNKNOWN)}
        for run in runs:
            if run["stage"] == stage and run["state"] in counts:
                counts[run["state"]] += 1
        waits = [run["waited_sec"] for run in runs if run["stage"] == stage and "waited_sec" in run]
        wait = f" / 最大待ち {max(waits)} 秒" if waits else ""
        print(f"  {stage}: " + " / ".join(f"{state} {count}" for state, count in counts.items()) + wait)
    print("  直近の実行:")
    for run in reversed(runs[-limit:]):
        seconds = "-" if run["seconds"] is None else f"{run['seconds']} 秒"
        print(f"    {run['at']} {run['stage']} {run['state']} {seconds}")


def show(hub: Path, now: dt.datetime | None = None) -> int:
    """毎分の段（run）とバッチの段（batch）の前回・次回・理由と、バッチの直近 24 時間の実行を見るだけ。"""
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
    now = now or dt.datetime.now().astimezone()
    try:
        cfg = read_config(hub).get("today_pilot")
    except ValueError:
        cfg = None
    # 毎分の today-sync で候補作成の番を使う設定だけを表示する。
    flags = ("enabled", "private_hub", "prepare_candidates", "copilot_dispatch")
    if isinstance(cfg, dict) and all(cfg.get(k) is True for k in flags):
        try:
            import today_pilot
            pilot = today_pilot.Pilot(hub, now)
            row, (due, _, next_at, reason) = pilot.candidate_schedule(pilot._ledger())
            last = row.get("ended_at") or row.get("started_at") or "-"
            print(f"毎分 today_pilot（「今日」候補作成）: {reason} / 前回 {last} / 次回 {'今が番' if due else next_at}")
            shown = True
        except (OSError, ValueError, TypeError, AttributeError):
            print("「今日」候補作成の番を確認できません")
    if not shown:
        print("まだ一度も動いていません")
    show_recent(hub, now)
    return 0
