"""自動生成された未送信バッチの取り下げ。

投稿・処理済み・判定済みの台帳は変えない。退避が確定した後、収集側が
未送信として pending を解放し、現在の投稿で次のバッチを作る。
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from contextlib import ExitStack
from pathlib import Path

import event_triage
import internal_requests
import knowledge_pages
import layout
import posts
import posts_mark
import runner

SUFFIX = runner.OPERATOR_WITHDRAWN_SUFFIX
KINDS = {
    "posts-mark": (posts_mark.load_ledger, posts_mark.LOCK, internal_requests.suffixes("posts_mark")),
    "event-triage": (event_triage.load_ledger, event_triage.LOCK, internal_requests.suffixes("event_triage")),
    "knowledge-pages": (knowledge_pages.load_ledger, knowledge_pages.LOCK, internal_requests.suffixes("knowledge_pages")),
}


def _ledger(hub: Path, kind: str) -> Path:
    return hub / posts_mark.LEDGER if kind == "posts-mark" else layout.at(
        hub, knowledge_pages.LEDGER if kind == "knowledge-pages" else event_triage.LEDGER)


def _path(path: Path) -> None:
    posts._check_scope_path(path)


def _candidate(hub: Path, box: Path, kind: str):
    load, _, suffixes = KINDS[kind]
    pending = load(hub).get("pending")
    if not pending:
        return None, "台帳に現在の依頼なし"
    job_id = pending["job_id"]
    purpose = internal_requests.SWEEP_KIND.get(kind)
    if (not runner.JOB_ID.fullmatch(job_id) or purpose is None
            or not internal_requests.matches(purpose, job_id) or not job_id.endswith(suffixes)):
        return None, "自動生成の依頼と確認できない"
    path = box / "pending" / f"{job_id}.md"
    target = box / "tmp" / f"{job_id}{SUFFIX}"
    # 実行済み・結果不明のものを「未送信」扱いしない。
    for folder in ("running", "dispatched", "done", "results"):
        other = box / folder / path.name
        _path(other)
        if other.exists():
            return None, "実行開始済みまたは結果あり"
    unknown = box / "held" / "unknown" / path.name
    _path(unknown)
    if unknown.exists():
        return None, "実行結果不明"
    _path(path)
    _path(target)
    if not path.is_file() or target.exists():
        return None, "pending に未送信の依頼なし"
    raw = path.read_bytes()
    meta, _ = runner.split_meta(raw.decode("utf-8-sig"), strict=True)
    hashes = ({item["identity"]: item["body_hash"] for item in pending["items"]}
              if kind == "posts-mark" else pending["hashes"] if kind == "knowledge-pages" else
              {key: digest for event in pending["events"] for key, digest in event["hashes"].items()})
    guard = meta.get("intake_guard")
    if (meta.get("stage") != "candidate_generation" or not isinstance(guard, dict)
            or not isinstance(guard.get("hashes"), dict)
            # 振り分けの依頼は、会話の投稿のほかに、添えた参考資料の版も照合に含めている。
            or not (hashes.items() <= guard["hashes"].items() if kind == "event-triage" else guard["hashes"] == hashes) or guard.get("shared") is not False
            or any(key in meta for key in ("scope", "to", "handoff_target", "handoff_issued", "engine_run",
                                             "machine", "approval_id", "attempt"))):
        return None, "未送信の自動生成依頼と確認できない"
    return {"id": job_id, "kind": kind, "sha": hashlib.sha256(raw).hexdigest(),
            "batch": hashlib.sha256(json.dumps(pending, sort_keys=True, ensure_ascii=False).encode()).hexdigest()}, ""


def replacement_inputs(hub: Path, pending: dict, kind: str):
    """出典待ちの印があり、今も不足がある場合だけ、新しい候補の選択に使う投稿を返す。"""
    import derivatives
    box = runner.box_of(hub)
    name = pending["job_id"] + ".md"
    if (not (box / "held/missing" / name).is_file() or not (box / "pending" / name).is_file()
            or derivatives.inbox_broken(hub)):
        return None
    keys = ({item["identity"] for item in pending["items"]} if kind == "posts-mark" else
            {key for event in pending["events"] for key in (
                *event["identities"], *(ref["identity"] for ref in event.get("refs", {}).values() if "identity" in ref))})
    items = posts.model_items(hub)
    if keys.issubset({item["identity"] for item in items}):
        return None  # 出典が復帰した。既存の依頼を取得するときに版・区分を照合する。
    return items


def withdraw_unsent(hub: Path, box: Path, job_id: str, kind: str) -> bool:
    """対象の台帳のロック中に呼ぶ。照合後に取得された依頼は動かさない。"""
    try:
        _path(box / ".claim.lock")
        _path(_ledger(hub, kind))
        with runner.claim_lock(box, wait=0):
            row, _ = _candidate(hub, box, kind)
            if not row or row["id"] != job_id:
                return False
            path = box / "pending" / f"{job_id}.md"
            marker = box / "held" / "missing" / path.name
            _path(marker)
            target = box / "tmp" / f"{job_id}{runner.UNSENT_WITHDRAWN_SUFFIX}"
            _path(target)
            if target.exists():
                return False
            target.parent.mkdir(exist_ok=True)
            os.rename(path, target)
            try:
                marker.unlink(missing_ok=True)
            except OSError:
                pass  # 本体の退避は確定済み。pending がなければ印は無効。
            return True
    except (OSError, ValueError):
        return False  # 退避が確定するまで台帳を解放しない


def run(hub: Path, kind: str = "auto", confirm: str | None = None) -> int:
    hub = hub.absolute()
    _path(hub)
    if not hub.is_dir():
        raise ValueError("ハブがありません")
    if layout.migrating(hub) or (hub / ".goalie/wiki-migration.json").exists():
        raise ValueError("移行中は取り下げません")
    box = runner.box_of(hub)
    _path(box)
    if not box.is_dir():
        print("受け箱がありません")
        return 0
    kinds = list(KINDS) if kind == "auto" else [kind]
    for folder in ("pending", "tmp", "running", "dispatched", "done", "results", "held", "held/unknown"):
        _path(box / folder)
    _path(box / ".claim.lock")
    # 同時にバッチを発行・回収したり、Copilot が拾ったりするのを防ぐ。
    # 期限切れのロックも勝手に消さず、実行中なら終了してから再試行してもらう。
    with ExitStack() as locks:
        for name in kinds:
            _, lock, _ = KINDS[name]
            _path(hub / lock)
            _path(_ledger(hub, name))
            locks.enter_context(posts_mark.LedgerLock(hub, lock=lock, recover_stale=False))
        locks.enter_context(runner.result_export_lock(box / ".claim.lock"))
        rows = []
        for name in kinds:
            row, why = _candidate(hub, box, name)
            if row:
                rows.append(row)
                print(f"{name}: 取り下げ候補 1 件（{row['id']}）")
            else:
                print(f"{name}: 対象なし（{why}）")
        token = hashlib.sha256(json.dumps([str(hub.resolve()), kind, rows], sort_keys=True).encode()).hexdigest()
        count = sum(1 for path in (box / "pending").glob("*.md") if path.is_file())
        print(f"取り下げ候補: {len(rows)} 件 / その他の pending: {count - len(rows)} 件")
        if confirm is None:
            if rows:
                print(f"確認番号: {token}")
                print("Dagu と Copilot の定期実行を停止してから --confirm に確認番号を指定してください。")
            return 0
        if not rows or token != confirm:
            raise ValueError("確認番号が一致しないか対象が変わりました。再確認してください")
        (box / "tmp").mkdir(exist_ok=True)
        done = 0
        for row in rows:
            current, _ = _candidate(hub, box, row["kind"])
            if current != row:
                raise ValueError(f"対象が変わりました（取り下げ済み {done} 件）。再確認してください")
            path = box / "pending" / f"{row['id']}.md"
            target = box / "tmp" / f"{row['id']}{SUFFIX}"
            os.rename(path, target)  # 受け箱の排他中に、未実行の印と原文を一度の rename で残す。
            done += 1
        print(f"取り下げ: {done} 件。処理済み履歴・通常依頼は変更していません。")
        print("次のバッチで現在の投稿に基づき再判定します（通常の上限は維持）。")
        return 0


def command(args) -> int:
    try:
        return run(Path(args.dir), args.kind, args.confirm)
    except (OSError, ValueError, posts_mark.Locked, layout.Migrating) as error:
        print(f"system jobs withdraw: {error}", file=sys.stderr)
        return runner.EXIT_FAILED
