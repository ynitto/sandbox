"""投稿を使う内部依頼の送信と受け箱の照合。回答の検証と失敗の扱いは呼び出し側で決める。"""
from pathlib import Path

import runner


def submit(hub: Path, ledger: dict, pending: dict, prompt: str, label: str, stage: str, *,
           save_ledger, intake_guard) -> None:
    """送信前に ID を保存する。中断したら次回の照合まで sending を残す。"""
    ledger["pending"] = {**pending, "sending": True}
    save_ledger(hub, ledger)
    guard = intake_guard()
    runner.submit(runner.box_of(hub), prompt, label, stage=stage, job_id=pending["job_id"], intake_guard=guard)
    ledger["pending"].pop("sending")


def replacement(hub: Path, pending: dict, label: str, select):
    """代わりの候補があり、元の依頼を撤回できた場合だけ候補を返す。"""
    import job_sweep
    rows = job_sweep.replacement_inputs(hub, pending, label)
    if not rows:
        return None
    chosen = select(rows)
    if chosen and job_sweep.withdraw_unsent(hub, runner.box_of(hub), pending["job_id"], label):
        return chosen
    return None


def job_alive(box: Path, job_id: str) -> bool:
    return any((box / state / f"{job_id}.md").exists() for state in ("pending", "running", "dispatched", "done"))


def unsent(box: Path, pending: dict, *, alive=None) -> bool:
    job_id = pending["job_id"]
    if runner.posts_unsent(box, job_id):
        return True
    if not pending.get("sending"):
        return False
    if alive is None:
        alive = job_alive(box, job_id)
    return not alive and not (box / "results" / f"{job_id}.md").exists()


def withdraw_stale(hub: Path, box: Path, job_id: str, label: str, *, held=None) -> bool:
    import job_sweep
    if held and held(box, job_id):
        return False
    return job_sweep.withdraw_unsent(hub, box, job_id, label)


def collect(hub: Path, pending: dict, label: str, *, overdue, held=None) -> tuple[str, str]:
    """送信を確認したら sending を外す。成功時だけ検証前の回答を返す。"""
    box = runner.box_of(hub)
    job_id = pending["job_id"]
    if unsent(box, pending):
        return "unsent", ""
    if pending.get("sending"):
        pending.pop("sending")
    path = box / "results" / f"{job_id}.md"
    if path.is_file() and not path.is_symlink():
        parsed = runner.parse_result(path.read_text(encoding="utf-8", errors="replace"))
        if parsed is not None:
            status, report = parsed
            return ("ok", report) if status == "ok" else ("failed", "")
    if overdue() and (box / "pending" / f"{job_id}.md").is_file():
        # 再開中や退避失敗など、撤回を確認できない場合は待つ。
        if withdraw_stale(hub, box, job_id, label, held=held):
            return "unsent", ""
    elif not job_alive(box, job_id):
        return "expired", ""
    return "waiting", ""
