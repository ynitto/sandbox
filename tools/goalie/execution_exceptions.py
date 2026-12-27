"""実行ブロックの台帳と、例外登録（期限・理由付きの名指し承認）の通知・登録の仕組み。

不変条件（長期方針）: goalie は LLM が書き込める場所のファイルを実行しない。制限の対象は goalie が
実行時に LLM の書けるファイルを実行する経路だけであり、コーディング作業自体は制限しない。既定は厳格で、
例外は対象を名指しした明示登録だけ。全体を緩めるスイッチ（全部許可）は作らない。

- 例外は新しい許可経路ではない。既存の承認台帳（check_gate の check-approvals.json）へ、期限・理由・
  共有/非共有の区分・版を付けた承認として入り、実行は check_gate.effective（承認 ∩ 最新 policy ∩ deny）
  を通る。policy に当たらない・deny・作業先コードを動かす実行器・dedicated 宣言の無い不明な実行器は、
  例外登録でも実行できるようにならない。
- ブロックは受け箱の execution-exceptions.json に集約して残す（同じ対象・同じ理由・同じ版は1件＋回数）。
  都度通知しない。Today には件数だけ1行、詳細は非共有の専用ノート（Wiki の private/ 配下）に平易な
  日本語で出し、チェックだけで例外登録・却下・取り消しができる。
- 非共有が絡むものは共有側（Today・共有ノート）に題名・ID・ファイル名を出さず件数だけ。区分が不明な
  ものは非共有として扱い、例外登録で共有範囲を自動で広げない。
- 却下したものは版が変わるまで再表示しない。繰り返し止まるもの（3回以上）は登録を提案表示するが
  自動登録しない。

標準ライブラリだけで動く。台帳の排他・原子的書き込みは承認台帳と同じ流儀（runner のヘルパー）。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import check_gate

LEDGER_NAME = "execution-exceptions.json"
SCHEMA = 1
DEFAULT_DAYS = 30
DAY_CHOICES = (7, 30, 90)
SUGGEST_AT = 3
NOTE_NAME = "実行の確認待ち.md"
EXECUTIONS_KEEP = 200

REASON_LABELS = {
    "unapproved": "この版の検査がまだ承認されていません",
    "exception-expired": "例外登録の期限が切れました（確認待ちに戻っています）",
    "deny": "policy の禁止（deny）に当たります",
    "policy-changed": "policy の規則が承認したときと変わりました",
    "exe-changed": "実行ファイルが承認したときと変わりました",
    "script-changed": "検査のスクリプトが承認したときと変わりました",
    "shape-changed": "検査の形が承認したときと変わりました",
    "executor-runner": "作業先のコードを動かす実行器なので受けません",
    "executor-unknown": "検査専用の実行ファイルかどうか決められません（dedicated 宣言が要ります）",
    "visibility-mismatch": "共有/非共有の区分が登録のときと違います",
    "version-mismatch": "版が登録のときと違います",
    "blocked": "検査を実行してよいと言えません",
}
# 例外登録では解消しない理由（policy・宣言の手当てが要る）。ノートでその旨を明示する。
NOT_FIXABLE = {"deny", "executor-runner", "executor-unknown"}


def _now(now: "datetime | None" = None) -> datetime:
    return now or datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


def _sha(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def version_of(source: str, files_digest: str, target: str) -> str:
    """例外登録に固定する版（定義の出所・定義一式のハッシュ・振り先）。"""
    return _sha([source, files_digest, target])[:32]


def block_version(source: str, files_digest: str, target: str, state: str, argv: list) -> str:
    """ブロック/却下の版（定義が変わるか検査の argv が変われば変わる）。"""
    return _sha([source, files_digest, target, state, list(argv or [])])[:32]


def _visibility(value) -> str:
    return "public" if value == "public" else "private"   # 不明は非共有


# ---------------------------------------------------------------- 台帳
def _empty() -> dict:
    return {"schema": SCHEMA, "blocks": {}, "exceptions": {}, "rejections": {}, "executions": []}


def load_ledger(box: Path) -> dict:
    try:
        data = json.loads((box / LEDGER_NAME).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return _empty()
    except (OSError, ValueError) as error:
        raise check_gate.GateError(f"実行ブロックの台帳（{LEDGER_NAME}）を読めません: {error}", "ledger-unreadable") from None
    if not isinstance(data, dict) or data.get("schema", SCHEMA) != SCHEMA:
        raise check_gate.GateError(f"実行ブロックの台帳（{LEDGER_NAME}）の形か schema の版が違います", "ledger-unreadable")
    ledger = _empty()
    for key in ("blocks", "exceptions", "rejections"):
        if isinstance(data.get(key), dict):
            ledger[key] = {k: v for k, v in data[key].items() if isinstance(v, dict)}
    if isinstance(data.get("executions"), list):
        ledger["executions"] = [item for item in data["executions"] if isinstance(item, dict)]
    return ledger


def _save(box: Path, ledger: dict) -> None:
    import runner

    runner.write_export_json(box / LEDGER_NAME, ledger)


def _locked(box: Path):
    import runner

    return runner.result_export_lock(box / check_gate.LOCK_NAME, blocking=True)


def record_block(box: Path, *, machine: str, target: str, state: str, source: str, files_digest: str,
                 argv: "list | None" = None, reason_code: str = "blocked", reason: str = "",
                 visibility: str = "private", job_id: str = "", stopped: bool = False,
                 workdir: str = "", now: "datetime | None" = None) -> dict:
    """ブロックを台帳に集約記録する（同じ対象・同じ理由・同じ版は1件＋回数）。"""
    version = block_version(source, files_digest, target, state, argv or [])
    key = _sha([machine, target, state, reason_code, version])[:32]
    stamp = _iso(_now(now))
    with _locked(box):
        ledger = load_ledger(box)
        entry = ledger["blocks"].get(key) or {
            "key": key, "machine": machine, "target": target, "state": state, "source": source,
            "files_digest": files_digest, "argv": list(argv or []), "reason_code": reason_code,
            "version": version, "count": 0, "first_at": stamp, "visibility": _visibility(visibility),
        }
        entry.update(reason=reason or REASON_LABELS.get(reason_code, reason_code), last_at=stamp,
                     job_id=job_id or entry.get("job_id", ""), workdir=workdir or entry.get("workdir", ""))
        entry["count"] = int(entry.get("count") or 0) + 1
        # 区分は厳しい方に倒す（後から共有と分っても自動で広げない）。
        if _visibility(visibility) == "private":
            entry["visibility"] = "private"
        entry["stopped"] = bool(stopped or entry.get("stopped"))
        ledger["blocks"][key] = entry
        _save(box, ledger)
        return dict(entry)


def _active_exception_for(ledger: dict, block: dict, now: datetime) -> "dict | None":
    for item in ledger["exceptions"].values():
        if item.get("revoked_at"):
            continue
        expires = check_gate._parse_time(item.get("expires_at"))
        if expires is None or expires <= now:
            continue
        if (item.get("source") == block.get("source") and item.get("files_digest") == block.get("files_digest")
                and item.get("target") == block.get("target")):
            return item
    return None


def visible_blocks(box: Path, now: "datetime | None" = None) -> list:
    """表示するブロック（却下済みで版が同じもの、例外登録で解消済みのものは除く）。"""
    moment = _now(now)
    ledger = load_ledger(box)
    out = []
    for block in ledger["blocks"].values():
        if block.get("resolved_at"):
            continue
        rejection = ledger["rejections"].get(block.get("key"))
        if rejection and rejection.get("version") == block.get("version"):
            continue   # 却下済み。版が変われば別のブロックとして再表示される
        if _active_exception_for(ledger, block, moment):
            continue
        out.append(block)
    return sorted(out, key=lambda b: (b.get("last_at") or "", b.get("key") or ""), reverse=True)


def today_line(box: Path, now: "datetime | None" = None) -> str:
    """Today 用の1行（件数だけ。題名・ID・ファイル名は出さない）。無ければ空。"""
    try:
        blocks = visible_blocks(box, now)
    except check_gate.GateError:
        return "- 実行の確認待ちを確認できません（doctor で確かめてください）"
    if not blocks:
        return ""
    if any(block.get("stopped") for block in blocks):
        return (f"- **要確認: 頼んだ作業が実行の確認待ちで止まっています（{len(blocks)} 件）**"
                f"。詳細は専用ノート「{NOTE_NAME}」を見てください")
    return f"- 実行の確認待ち {len(blocks)} 件（詳細は専用ノート「{NOTE_NAME}」）"


def resolve_blocks(box: Path, *, source: str, files_digest: str, target: str, state: str,
                   now: "datetime | None" = None) -> int:
    """照合が通った対象のブロックを解消済みにする（「今日」の要確認を残さない）。"""
    try:
        ledger = load_ledger(box)
    except check_gate.GateError:
        return 0
    keys = [key for key, block in ledger["blocks"].items()
            if not block.get("resolved_at") and block.get("source") == source
            and block.get("files_digest") == files_digest and block.get("target") == target
            and block.get("state") == state]
    if not keys:
        return 0
    with _locked(box):
        ledger = load_ledger(box)
        for key in keys:
            if key in ledger["blocks"]:
                ledger["blocks"][key]["resolved_at"] = _iso(_now(now))
                ledger["blocks"][key]["stopped"] = False
        _save(box, ledger)
    return len(keys)


def reject_block(box: Path, key: str, version: str, now: "datetime | None" = None) -> bool:
    with _locked(box):
        ledger = load_ledger(box)
        block = ledger["blocks"].get(key)
        if not block or block.get("version") != version:
            return False
        ledger["rejections"][key] = {"version": version, "at": _iso(_now(now))}
        _save(box, ledger)
        return True


# ---------------------------------------------------------------- 例外登録
def register_exception(box: Path, *, proposal: dict, reason: str, days: int = DEFAULT_DAYS,
                       visibility: str = "private", now: "datetime | None" = None) -> dict:
    """例外を名指しで登録する（承認台帳へ期限・理由・区分・版付きで入れる）。

    proposal は check_gate.propose の結果。problems がある案（policy に当たらない・deny・runner・
    dedicated 宣言なし等）は登録できない（二重の許可経路を作らない）。
    """
    if days not in DAY_CHOICES:
        raise check_gate.GateError(f"例外の期限は {DAY_CHOICES} 日から選びます", "exception-days")
    if proposal.get("problems") or not proposal.get("checks"):
        detail = "／".join(proposal.get("problems") or ["承認できる検査がありません"])
        raise check_gate.GateError(f"例外として登録できません: {detail}", "exception-not-fixable")
    moment = _now(now)
    exception = {
        "id": uuid.uuid4().hex, "reason": (reason or "").strip() or "検査の実行を例外として認める",
        "days": days, "registered_at": _iso(moment), "expires_at": _iso(moment + timedelta(days=days)),
        "visibility": _visibility(visibility),
        "version": version_of(proposal["source"], proposal["files_digest"], proposal["target"]),
    }
    entry = {**proposal, "approved_at": _iso(moment), "exception": exception}
    entry.pop("problems", None)
    check_gate.save_approval(box, entry)   # 束の固定・排他は既存の承認と同じ
    record = {**exception, "approval_id": entry["id"], "machine": proposal.get("machine", ""),
              "target": proposal["target"], "source": proposal["source"],
              "files_digest": proposal["files_digest"], "revoked_at": None}
    with _locked(box):
        ledger = load_ledger(box)
        ledger["exceptions"][exception["id"]] = record
        _save(box, ledger)
    return record


def list_exceptions(box: Path, now: "datetime | None" = None) -> list:
    moment = _now(now)
    out = []
    for item in load_ledger(box)["exceptions"].values():
        expires = check_gate._parse_time(item.get("expires_at"))
        state = "取り消し済み" if item.get("revoked_at") else (
            "有効" if expires and expires > moment else "期限切れ（確認待ちに戻っています）")
        out.append({**item, "state": state})
    return sorted(out, key=lambda i: i.get("registered_at") or "", reverse=True)


def revoke_exception(box: Path, exception_id: str, now: "datetime | None" = None) -> bool:
    """例外を取り消す（承認台帳からも消し、以後は実行できない）。"""
    with _locked(box):
        ledger = load_ledger(box)
        record = ledger["exceptions"].get(exception_id)
        if not record or record.get("revoked_at"):
            return False
        record["revoked_at"] = _iso(_now(now))
        _save(box, ledger)
        approval_id = record.get("approval_id")
    if approval_id:
        check_gate.remove_approval(box, str(approval_id))
    return True


def record_execution(box: Path, *, exception_id: str, approval_id: str = "", machine: str = "",
                     target: str = "", state: str = "", status: str = "",
                     now: "datetime | None" = None) -> None:
    """例外で実行した記録を台帳に残す。"""
    if not exception_id:
        return
    with _locked(box):
        ledger = load_ledger(box)
        ledger["executions"].append({
            "at": _iso(_now(now)), "exception_id": exception_id, "approval_id": approval_id,
            "machine": machine, "target": target, "state": state, "status": status})
        ledger["executions"] = ledger["executions"][-EXECUTIONS_KEEP:]
        _save(box, ledger)


def executions(box: Path) -> list:
    return list(load_ledger(box)["executions"])


# ---------------------------------------------------------------- 詳細ノート（非共有）
def note_path(hub: Path) -> "Path | None":
    """詳細ノートの置き場所（Wiki の private/ 配下）。非共有の置き場所が無ければ None（共有側に書かない）。"""
    try:
        import knowledge_digest

        paths = knowledge_digest.wiki_paths(Path(hub))
    except Exception:
        return None
    if not paths:
        return None
    _vault, wiki = paths
    return wiki / "private" / NOTE_NAME


def _clean(text) -> str:
    return re.sub(r"[\r\n]+", " ", str(text or "")).strip()


def render_note(box: Path, now: "datetime | None" = None) -> str:
    moment = _now(now)
    ledger = load_ledger(box)
    blocks = visible_blocks(box, moment)
    lines = ["---", "visibility: private", "---", "# 実行の確認待ち", "",
             "goalie は LLM が書き込める場所のファイルを実行しません。止まった検査はここに集まります。",
             "例外として認めるものはチェックしてください（設定ファイルの手書きは要りません）。",
             "チェックは、依頼を再開・再送したときか、ウィザードの「ステートマシンの検査を承認する」を",
             "開いたときに反映されます。このノートは goalie が書き直す管理ノートです。", "",
             f"## 確認待ち（{len(blocks)} 件）", ""]
    if not blocks:
        lines += ["確認待ちはありません。", ""]
    for block in blocks:
        key, version = block["key"], block["version"]
        lines.append(f"### {_clean(block.get('machine'))}（振り先 {_clean(block.get('target'))}・"
                     f"ステート {_clean(block.get('state'))}）")
        lines.append(f"- 止まった理由: {REASON_LABELS.get(block.get('reason_code'), _clean(block.get('reason')))}")
        if block.get("reason"):
            lines.append(f"- 詳細: {_clean(block['reason'])}")
        if block.get("argv"):
            lines.append(f"- 検査: `{' '.join(str(a) for a in block['argv'])}`")
        lines.append(f"- 回数: {block.get('count', 1)} 回（最初 {str(block.get('first_at'))[:10]}・"
                     f"最後 {str(block.get('last_at'))[:10]}）／区分: "
                     f"{'共有' if block.get('visibility') == 'public' else '非共有'}")
        if int(block.get("count") or 0) >= SUGGEST_AT and block.get("reason_code") not in NOT_FIXABLE:
            lines.append(f"- おすすめ: {block['count']} 回止まっています。問題なければ例外登録を検討してください"
                         "（自動では登録しません）。")
        if block.get("reason_code") in NOT_FIXABLE:
            lines.append("- この理由は例外登録では解消しません。policy の規則（dedicated 宣言を含む）や"
                         "検査の定義を直してください。")
        else:
            for days in DAY_CHOICES:
                mark = "（既定）" if days == DEFAULT_DAYS else ""
                lines.append(f"- [ ] 例外として登録する（{days} 日{mark}）"
                             f" <!-- goalie-exception:{key}:{version}:{days} -->")
            lines.append(f"- 登録の理由: {_clean(block.get('machine'))} の検査をこの版で実行してよい"
                         f" <!-- goalie-reason:{key} -->")
        lines.append(f"- [ ] 却下する（版が変わるまで表示しない） <!-- goalie-reject:{key}:{version} -->")
        lines.append("")
    active = [item for item in list_exceptions(box, moment) if item["state"] == "有効"]
    lines += [f"## 登録中の例外（{len(active)} 件）", ""]
    if not active:
        lines += ["登録中の例外はありません。", ""]
    for item in active:
        lines.append(f"### {_clean(item.get('machine'))}（振り先 {_clean(item.get('target'))}）")
        lines.append(f"- 理由: {_clean(item.get('reason'))}")
        lines.append(f"- 期限: {str(item.get('expires_at'))[:10]} まで／区分: "
                     f"{'共有' if item.get('visibility') == 'public' else '非共有'}")
        lines.append(f"- [ ] 取り消す <!-- goalie-revoke:{item['id']} -->")
        lines.append("")
    recent = ledger["executions"][-10:]
    lines += ["## 最近、例外で実行した記録", ""]
    if not recent:
        lines += ["まだありません。", ""]
    for item in reversed(recent):
        lines.append(f"- {str(item.get('at'))[:16]} {_clean(item.get('machine'))}"
                     f"（振り先 {_clean(item.get('target'))}・ステート {_clean(item.get('state'))}）: "
                     f"{_clean(item.get('status'))}")
    lines.append("")
    return "\n".join(lines)


def write_note(hub: Path, box: Path, now: "datetime | None" = None) -> "Path | None":
    """詳細ノートを非共有の置き場所に書く。置き場所が無ければ書かない（None）。"""
    path = note_path(hub)
    if path is None:
        return None
    if path.is_symlink() or path.parent.is_symlink():
        return None
    try:
        import intake

        # private/ を Git から外せることを確かめてから書く（非共有の題名を共有へ出さない）。
        intake.ensure_gitignore(path.parent, intake.INBOX_IGNORE)
        intake.verify_private_git_path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        intake._atomic_write(path, render_note(box, now).encode("utf-8"))
    except Exception:
        return None
    return path


_CHECKED = re.compile(r"^- \[[xX]\].*<!--\s*goalie-(exception|reject|revoke):([0-9a-f]+)(?::([0-9a-f]+))?(?::(\d+))?\s*-->")
_REASON = re.compile(r"^- 登録の理由:\s*(.*?)\s*<!--\s*goalie-reason:([0-9a-f]+)\s*-->")


def parse_note(text: str) -> dict:
    """チェック済みの操作と登録の理由を取り出す。"""
    actions, reasons = [], {}
    for line in text.splitlines():
        match = _CHECKED.match(line.strip())
        if match:
            actions.append({"kind": match.group(1), "key": match.group(2),
                            "version": match.group(3) or "", "days": int(match.group(4) or DEFAULT_DAYS)})
            continue
        reason = _REASON.match(line.strip())
        if reason:
            reasons[reason.group(2)] = reason.group(1).strip()
    return {"actions": actions, "reasons": reasons}


def sync_note(hub: Path, box: Path, proposer, now: "datetime | None" = None) -> dict:
    """詳細ノートのチェックを取り込む。proposer(block) は check_gate.propose の結果か None を返す。

    版が現在の台帳と合わないチェック、proposal が作れない/問題のある対象は登録しない。
    取り込んだらノートを書き直す。結果は {"registered": n, "rejected": n, "revoked": n, "skipped": [...]}。
    """
    result = {"registered": 0, "rejected": 0, "revoked": 0, "skipped": []}
    path = note_path(hub)
    if path is None or not path.is_file() or path.is_symlink():
        write_note(hub, box, now)
        return result
    try:
        parsed = parse_note(path.read_text(encoding="utf-8-sig"))
    except OSError:
        return result
    if not parsed["actions"]:
        if visible_blocks(box, now) or list_exceptions(box, now):
            write_note(hub, box, now)
        return result
    ledger = load_ledger(box)
    seen_register = set()
    for action in parsed["actions"]:
        if action["kind"] == "exception":
            if action["key"] in seen_register:
                continue   # 期限のチェックが複数あっても最初の1つだけ
            seen_register.add(action["key"])
        try:
            if action["kind"] == "reject":
                if reject_block(box, action["key"], action["version"], now):
                    result["rejected"] += 1
                else:
                    result["skipped"].append(action["key"])
            elif action["kind"] == "revoke":
                if revoke_exception(box, action["key"], now):
                    result["revoked"] += 1
                else:
                    result["skipped"].append(action["key"])
            else:
                block = ledger["blocks"].get(action["key"])
                if not block or block.get("version") != action["version"]:
                    result["skipped"].append(action["key"])   # 古いノートで別版を許可しない
                    continue
                proposal = proposer(block) if proposer else None
                if not proposal:
                    result["skipped"].append(action["key"])
                    continue
                if (proposal.get("source") != block.get("source")
                        or proposal.get("files_digest") != block.get("files_digest")
                        or proposal.get("target") != block.get("target")):
                    result["skipped"].append(action["key"])   # 版・対象の不一致は登録しない
                    continue
                register_exception(box, proposal=proposal,
                                   reason=parsed["reasons"].get(action["key"], ""),
                                   days=action["days"], visibility=block.get("visibility", "private"),
                                   now=now)
                result["registered"] += 1
        except Exception:
            result["skipped"].append(action["key"])
    write_note(hub, box, now)
    return result
