"""goalie run: 薄い起動係。段の表を見て、番の段を順に呼ぶだけ。

段の中身・Obsidian・受け箱のことは知らない。持つのは次の 3 つだけ。
  - 段の表（名前・呼ぶコマンド・動かす条件）
  - 実行の記録（ハブの .goalie/schedule.json。段ごとの状態・開始・終了・最後の成功・連続失敗）
  - 段ごとの結果の 1 行（成功・対象なし・再試行・失敗）

毎分の段は固定の順で呼ぶ: vault import → proposals → cycle → jobs → vault export。
Vault の運用ノートに書くのは vault 段だけ。ハブの段は台帳・受け箱・同期フォルダにだけ書き、
vault export がその回の最後にノートへ反映する。export の後に来た結果は次の回に出る。

どれかの段が失敗しても、後ろの段は呼ぶ（いまの DAG のステップを独立に動かしていたのと同じ）。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
import tempfile
import time
from pathlib import Path

SCHEDULE = Path(".goalie/schedule.json")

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


def stage_table(hub: Path, args, g) -> list[tuple[str, list[list[str]] | None, str]]:
    """毎分の段。(名前, 呼ぶコマンドの並び（None なら対象なし）, 対象なしの理由)。"""
    d = str(hub)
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
    data = load(hub)
    failed = False
    for name, commands, reason in stage_table(hub, args, g):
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
