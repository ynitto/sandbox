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
import datetime as dt
import hashlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path

import feed_switch
import layout
import posts

SCHEDULE = Path(".goalie/schedule.json")
CONFIG = Path(".goalie/config/goalie.json")
BATCH = Path(".goalie/batch.json")
BATCH_LOCK = Path(".goalie/batch.lock")

RUNNING, UNKNOWN = "実行中", "結果不明"
DEFAULT_LIMITS = {"min_interval_min": 1, "max_interval_min": 24 * 60}
DAILY_ATTEMPTS = 3          # 時刻の段を同じ予定枠で試す回数の上限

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
        mark = ["posts_mark", "--dir", d, "run"]
        for name in block["me"]:
            mark += ["--me", name]
        specs.append(("marking", "marking", [mark], rules.get("marking", {"every_min": 5})))
    # 振り分けとまとめを動かすかは feed_switch が一覧（obsidian.json）と goalie.json から決める。
    # 各段の run と依頼の取り出しも同じ判定を使うので、ここで省いた段が別の経路で動くことはない。
    state = feed_switch.effective(hub, config)
    triage = config.get("feed_triage") if isinstance(config.get("feed_triage"), dict) else {}
    commands = []
    if state["triage"]:
        command = ["feed_triage", "--dir", d, "run"]
        for name in block.get("me") or []:
            command += ["--me", name]
        if type(triage.get("max_per_day")) is int:
            command += ["--max-per-day", str(triage["max_per_day"])]
        commands.append(command)
    # 同じ枠で独立に実行する。未指定のまとめだけが振り分けに追随する。
    if state["digest"]:
        commands.append(["goalie", "knowledge", "digest", "--dir", d])
    if commands:
        specs.append(("feed_triage", "feed_triage", commands, rules.get("feed_triage", {"every_min": 15})))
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
    return specs


def batch_stages(hub: Path, config: dict, now: dt.datetime | None = None) -> list[tuple[str, str, list[list[str]], dict]]:
    """batch が番を決める段の全体: 設定に書いた段（slow_stages）と、設定によらず常に置く安全機構の日次段。

    派生物の出典 ID の棚卸し（derivatives）は毎日 1 回、新しい全件照合を始める（続きは毎分の derivatives 段が
    進める）。時刻は harvest の朝の枠（06:00）より前の 04:30。schedule.derivatives で番だけ変えられる。"""
    rules = config.get("schedule") if isinstance(config.get("schedule"), dict) else {}
    daily = ("derivatives", "derivatives", [["goalie", "system", "derivatives", "run", "--dir", str(hub)]],
             rules.get("derivatives", {"at": "04:30", "grace_hours": 6}))
    return [*slow_stages(hub, config, now), daily]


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


def decide(rule: dict, row: dict, now: dt.datetime, limits: dict) -> tuple[bool, str, str, str]:
    """番かどうかを決める。(番か, 予定枠, 次の予定, 理由)。将来はこの関数だけを差し替えて動的にする。

    どう決めても、最短・最長の間隔（limits）の中に収める。規則が不正なら ValueError（呼ぶ側がその段だけ失敗にする）。
    """
    if not isinstance(rule, dict):
        raise ValueError(f"番の規則はオブジェクトで書いてください: {rule!r}")
    low = max(1, int(limits.get("min_interval_min", 1)))
    high = max(low, int(limits.get("max_interval_min", 24 * 60)))
    if "every_min" in rule:
        every = min(max(int(_number(rule, "every_min", 0)), low), high)
        every = min(every, max(1, int(_number(rule, "max_every_min", high))))
        last = parse_time(row.get("ended_at")) or parse_time(row.get("started_at"))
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


ALLOWED = ("goalie", "posts_mark", "feed_triage")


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


def config_error(row: dict, reason: str, stamp: str) -> None:
    """規則が不正な段を「失敗」として残す。同じ理由が続く間は連続失敗を毎分は数えない（理由が変わったら数える）。

    直る前の状態は before_config_error に控え、直ったら戻す（設定の誤りで段の実行の記録を上書きしたままにしない）。"""
    if row.get("state") == FAILED and row.get("reason") == reason:
        return
    if "before_config_error" not in row:
        row["before_config_error"] = {k: row[k] for k in ("state", "reason", "failures", "next_at", "next_reason")
                                      if k in row}
    row.update(state=FAILED, reason=reason, failures=int(row.get("failures") or 0) + 1,
               config_error_at=stamp, next_reason=reason)
    row.pop("next_at", None)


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
        row = data["stages"].setdefault(key, {})
        try:
            due, slot, next_at, reason = decide(rule, row, now, limits)
        except ValueError as error:
            # 規則が不正な段だけ失敗として残し、ほかの段の判定と実行は続ける。
            config_error(row, f"設定不正: {error}", stamp)
            print(f"batch: {key} {FAILED}（設定不正: {error}）", file=sys.stderr)
            continue
        config_recovered(row)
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
    if at_rule(rule):   # 時刻の規則だけ枠ごとの試行回数を数える（every_min があればそちらが優先）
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
        if slot and at_rule(rule):   # 時刻の規則の枠だけ（every_min の枠は記録しない。併存時も every_min が優先）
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
