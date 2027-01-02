"""人が明示的に行う、動いていない依頼の片付け（goalie system jobs close）。

取りかかり中（running）や振った後（dispatched）の依頼が、作業セッションが落ちたまま残ると、
同じ振り先の pending は順番を待ち続ける。印付けなど集約投稿に由来する依頼は、二重に送らないよう
時間が経っても自動ではやり直さず「結果不明」の保留にするので、人が確かめて閉じる道が要る。

閉じるときは「失敗」の結果を書き、running / dispatched から done へ移すだけにする。
次の依頼は取り出さない。印付けなどの回収側は失敗として受け取り、同じ投稿を次の回に出し直す。
Copilot の作法フックはこのコマンドを許可しない（人だけが使う）。
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from pathlib import Path

import layout
import runner

MIN_AGE = 600   # 取りかかってから 10 分たっていない依頼は、動いている途中かもしれないので閉じない
REPORT = "人が goalie system jobs close で閉じました（作業セッションが動いていないことを確かめたうえでの手動の失敗）。"


def _rows(box: Path, hub: Path, now: float) -> list[dict]:
    rows = runner.queue_blockers(box, str(hub), now)
    for row in rows:
        sessions = runner.worker_sessions(box, row["id"], runner.job_meta(box, row["state"], row["id"])) \
            if row["state"] == "dispatched" else None
        if sessions:
            idle = runner.age_text(max(now - max(item["last"] for item in sessions), 0))
            row["session"] = ("セッションは終了" if all(item.get("ended") for item in sessions)
                              else f"セッションの最後の動き {idle}前")
        elif sessions is not None:
            row["session"] = "セッションの開始の記録なし"
    return rows


def _token(hub: Path, box: Path, row: dict) -> str:
    path = box / row["state"] / f"{row['id']}.md"
    st = path.stat()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashlib.sha256(json.dumps([str(hub.resolve()), row["id"], row["state"], digest, st.st_mtime_ns],
                                     ensure_ascii=False).encode()).hexdigest()[:16]


def _describe(row: dict) -> str:
    parts = [f"{row['state']}", f"経過 {runner.age_text(row['age'])}"]
    if row.get("session"):
        parts.append(row["session"])
    if row.get("approval"):
        parts.append("承認待ち")
    if row["held_unknown"]:
        parts.append("結果不明で保留中")
    if row["waiting"]:
        parts.append(f"後ろで待つ pending {row['waiting']} 件")
    return f"{row['id']}  （{'、'.join(parts)}）"


def _close(box: Path, row: dict) -> bool:
    """失敗の結果を書いて done へ移す。次の依頼は取らない。"""
    job_id, state = row["id"], row["state"]
    meta = runner.job_meta(box, state, job_id)
    result = box / "results" / f"{job_id}.md"
    tmp = box / "tmp" / f"{job_id}.unstick.md"
    (box / "tmp").mkdir(exist_ok=True)
    (box / "results").mkdir(exist_ok=True)

    def write() -> bool:
        if result.exists() or not (box / state / f"{job_id}.md").exists():
            return False
        try:
            tmp.write_text(f"status: failed\n\n{REPORT}\n", encoding="utf-8")
            os.replace(tmp, result)
        finally:
            tmp.unlink(missing_ok=True)
        # 結果を確定済みとして完了処理だけを行う（中断からの回復と同じ経路。再投入はしない）。
        runner._write_result(box, job_id, None, "", state)
        return True

    if runner.steps_path(box, job_id).exists():
        with runner.step_job_lock(box, job_id):
            closed = write()
    else:
        closed = write()
    if closed:
        runner.clear_job_mark(box, job_id, meta)
        (box / "held" / "unknown" / f"{job_id}.md").unlink(missing_ok=True)
    return closed


def run(hub: Path, job_id: str | None = None, confirm: str | None = None, now: float | None = None) -> int:
    hub = hub.absolute()
    if not hub.is_dir():
        raise ValueError("ハブがありません")
    if layout.migrating(hub):
        raise ValueError("移行中は片付けません")
    box = runner.box_of(hub)
    if not box.is_dir():
        print("受け箱がありません")
        return 0
    if confirm is not None and job_id is None:
        raise ValueError("--confirm には --id も指定してください")
    if job_id is not None and not runner.JOB_ID.match(job_id):
        raise ValueError(f"依頼の ID ではありません: {job_id}")
    now = time.time() if now is None else now
    # 依頼の取り出し・引き渡しと重ならないよう、受け箱の取得ロックの中で照合して閉じる。
    with runner.claim_lock(box):
        rows = _rows(box, hub, now)
        if job_id is None:
            if not rows:
                print("取りかかり中・振った後で結果の無い依頼はありません。")
                return 0
            print("取りかかり中・振った後で結果の無い依頼:")
            for row in rows:
                print(f"  {_describe(row)}")
            print("作業セッションが動いていないことを確かめてから、閉じる依頼を --id で指定すると確認番号を出します。")
            return 0
        row = next((r for r in rows if r["id"] == job_id), None)
        if row is None:
            raise ValueError(f"取りかかり中・振った後で結果の無い依頼に {job_id} はありません")
        if row["age"] < MIN_AGE and not row["held_unknown"]:
            raise ValueError(f"{job_id} は取りかかってから {runner.age_text(row['age'])} です。"
                             f"動いている途中かもしれないので、{MIN_AGE // 60} 分たってから確かめ直してください")
        token = _token(hub, box, row)
        if confirm is None:
            print(f"閉じる候補: {_describe(row)}")
            print("閉じると「失敗」の結果を書いて済みに移します。次の依頼は取り出しません。"
                  "印付けなどは次の回に同じ投稿を出し直します。")
            print(f"確認番号: {token}")
            print("作業セッションが動いていないことを確かめ、--confirm に確認番号を指定してください。")
            return 0
        if confirm != token:
            raise ValueError("確認番号が一致しないか、依頼が変わりました。確かめ直してください")
        if not _close(box, row):
            raise ValueError(f"{job_id} は先に結果が書かれたか、移動しました。確かめ直してください")
        print(f"閉じました: {job_id}（失敗として済みに移しました）")
        if row["waiting"]:
            print(f"後ろで待っていた pending {row['waiting']} 件は、動いている next が次に見に来たときに取り出されます。")
        return 0


def command(args) -> int:
    try:
        return run(Path(args.dir), args.id, args.confirm)
    except (OSError, ValueError, runner.ClaimLockBusy, runner.FinishLockError, TimeoutError, layout.Migrating) as error:
        print(f"system jobs close: {error}", file=sys.stderr)
        return runner.EXIT_FAILED
