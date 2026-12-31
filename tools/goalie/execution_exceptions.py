"""実行ブロックの台帳と、例外登録（期限・理由付きの名指し承認）の申請・確定・取り消し。

不変条件（長期方針）: goalie は LLM が書き込める場所のファイルを実行しない。制限の対象は goalie が
実行時に LLM の書けるファイルを実行する経路だけであり、コーディング作業自体は制限しない。既定は厳格で、
例外は対象を名指しした明示登録だけ。全体を緩めるスイッチ（全部許可）は作らない。

- 例外は新しい許可経路ではない。既存の承認台帳（check_gate の check-approvals.json）へ、期限・理由・
  共有/非共有の区分・版を付けた承認として入り、実行は check_gate.effective（承認 ∩ 最新 policy ∩ deny）
  を通る。policy に当たらない・deny・作業先コードを動かす実行器・dedicated 宣言の無い不明な実行器は、
  例外登録でも実行できるようにならない。
- 承認の境界: 詳細ノート（Vault）のチェックは「申請」だけ。Vault は LLM が書けるので、チェックだけでは
  承認にしない。確定はウィザードの「検査・設定コマンドを承認・登録する」を端末で開いたときの対話だけで行い、
  人に対象・区分・コード一式の指紋・許可規則・期限・理由を同じ画面で一度だけ見せる。
  doctor・非対話・--yes・job 経由では確定しない。
- 人に見せた内容と確定する内容を一致させる: 表示の時点で申請全体（使い切りの申請 ID・対象・区分・期限・
  理由・指紋）のスナップショットを固定し、確定の直前に「決定の排他」の中で今の控えと比べる。少しでも
  違えば何も書かずに拒否し、今の内容で表示し直す（控えの日数や理由を後から書き換えても、見せていない
  内容では確定しない）。申請・確定・却下・取り下げ・取り消しは同じ排他の中で行い、どちらか一方だけが
  成立する（後から来た方は「もう済んでいる」で何もしない）。
- 同じ OS ユーザーで動く LLM と人を端末だけでは見分けられないため、承認台帳と policy を LLM が書けない
  運用・権限が前提。policy に "exceptions_enabled": true と人が書いた環境でだけ確定と例外での実行をする。
  無い環境でも申請だけは受けて残す（確定・実行はしないと明示する）。登録済みの例外も、無い環境では
  一覧で「無効」と出し、実行しない。
- 承認台帳が正本。登録中の例外は承認台帳から数える。取り消しは「取り消しの印（承認台帳の例外の中）→
  控えにも印 → 承認台帳から削除 → 取り消し済み」の順で、途中で止まっても承認台帳の印があれば実行しない。
  やり直せば続きから終わる（冪等）。控え（この台帳）は LLM も書けるので、実行の可否は控えの印だけに頼らない。
  逆に控えが読めない・欠けている・控えに印があるときも実行しない（fail-closed）。登録で控えを書けなければ
  承認台帳の登録を戻して失敗にする（控えの無い例外を作らない）。
- ノートの操作には使い切りの票（ticket）を付ける。申請・却下で票は使い終わり、ブロックが解消された後に
  止まり直したら新しい票になる。古いノートを戻しても、却下や取り消しの後に同じ操作は通らない。
- ブロックの版にはコード一式の指紋（承認の案の検査の実体・フォルダ一式・規則のハッシュ・policy の版）を
  入れる。申請・確定のときに今の指紋が表示したものと違えば通さず、新しい確認に戻す。
- ブロックは受け箱の execution-exceptions.json に集約して残す（同じ対象・同じ理由・同じ版は1件＋回数）。
  都度通知しない。Today には件数だけ1行、詳細は非共有の専用ノート（Wiki の private/ 配下）に平易な
  日本語で出す。解消は、実行直前の照合（実効権限）を通ったときか、明示の却下だけ。止まり直せば再表示する。
- 非共有の専用ノートは、読む前も書く前も同じ検査（経路のリンク・junction・実体・Git 除外）を通す。
  検査の後に差し替えられないよう、POSIX では Vault から1階層ずつリンクをたどらずに開いたフォルダの中で
  読み書きし、開いたファイルの実体（通常のファイル・ハードリンク無し）を確かめ直す。Windows では開いた
  ハンドルの実際の場所が字面どおりかを確かめる。確かめられない環境では読まない・書かない。
  非共有が絡むものは共有側（Today・共有ノート）に題名・ID・ファイル名を出さず件数だけ。区分が不明な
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
DECIDE_LOCK_NAME = "execution-exceptions-decide.lock"   # 申請・確定・却下・取り下げ・取り消しの排他
SCHEMA = 1
DEFAULT_DAYS = 30
DAY_CHOICES = (7, 30, 90)
SUGGEST_AT = 3
NOTE_NAME = "実行の確認待ち.md"
EXECUTIONS_KEEP = 200
ENABLE_KEY = "exceptions_enabled"

REASON_LABELS = {
    "unapproved": "この版の検査がまだ承認されていません",
    "exception-expired": "例外登録の期限が切れました（確認待ちに戻っています）",
    "exception-revoked": "例外登録は取り消されています",
    "exception-disabled": "この環境では例外登録を使えません",
    "exception-unconfirmed": "例外登録の控えを確かめられないので実行しません（登録し直します）",
    "deny": "policy の禁止（deny）に当たります",
    "policy-changed": "policy の規則が承認したときと変わりました",
    "exe-changed": "実行ファイルが承認したときと変わりました",
    "script-changed": "検査のスクリプトが承認したときと変わりました",
    "shape-changed": "検査の形が承認したときと変わりました",
    "executor-runner": "作業先のコードを動かす実行器なので受けません",
    "executor-unknown": "検査専用の実行ファイルかどうか決められません（dedicated 宣言が要ります）",
    "exe-script": "実行ファイルの実体がスクリプトです（汎用の実行器と検査のフォルダの形にします）",
    "exe-unknown": "実行ファイルの実体がバイナリかスクリプトか決められません",
    "unreadable": "読めないファイル・フォルダがあり、一式を確かめられません",
    "visibility-mismatch": "共有/非共有の区分が登録のときと違います",
    "version-mismatch": "版が登録のときと違います",
    "blocked": "検査を実行してよいと言えません",
}
# 例外登録では解消しない理由（policy・宣言の手当てが要る）。ノートでその旨を明示する。
NOT_FIXABLE = {"deny", "executor-runner", "executor-unknown", "exe-script", "exe-unknown"}

STATE_ACTIVE = "有効"
STATE_DISABLED = "無効（この環境では例外登録を使えないので実行しません）"
# 取り消しを出す状態（有効・取り消し中・確かめられない・この環境では無効）
REVOCABLE_PREFIXES = ("取り消し中", "確かめられません", "無効（この環境")


def revocable(state: str) -> bool:
    """一覧の状態が、取り消しの操作を出すものか。"""
    return state == STATE_ACTIVE or str(state).startswith(REVOCABLE_PREFIXES)


def _now(now: "datetime | None" = None) -> datetime:
    return now or datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


def _sha(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def _ticket() -> str:
    return uuid.uuid4().hex


def version_of(source: str, files_digest: str, target: str) -> str:
    """例外登録に固定する版（定義の出所・定義一式のハッシュ・振り先）。"""
    return _sha([source, files_digest, target])[:32]


def proposal_fingerprint(proposal: "dict | None") -> str:
    """承認の案の実効指紋（定義と振り先・検査の実体・フォルダ一式・規則のハッシュ・policy の版）。

    案が無い・問題ありなら空。マシン名は表示用の名前なので入れない。"""
    if not isinstance(proposal, dict) or proposal.get("problems") or not proposal.get("checks"):
        return ""
    return _sha({key: proposal.get(key) for key in
                 ("source", "files_digest", "target", "policy_version", "checks")})[:32]


def block_version(source: str, files_digest: str, target: str, state: str, argv: list,
                  fingerprint: str = "") -> str:
    """ブロック/却下の版（定義・検査の argv・コード一式の指紋のどれかが変われば変わる）。"""
    return _sha([source, files_digest, target, state, list(argv or []), fingerprint or ""])[:32]


def _visibility(value) -> str:
    return "public" if value == "public" else "private"   # 不明は非共有


def enabled(box: Path) -> bool:
    """例外登録を使ってよい環境か（人が policy に "exceptions_enabled": true と書いたときだけ）。"""
    try:
        return check_gate.load_policy(box).get(ENABLE_KEY) is True
    except check_gate.GateError:
        return False


# ---------------------------------------------------------------- 台帳
def _empty() -> dict:
    return {"schema": SCHEMA, "blocks": {}, "exceptions": {}, "rejections": {}, "requests": {}, "executions": []}


def load_ledger(box: Path) -> dict:
    try:
        path = box / LEDGER_NAME
        if not _plain_file(path.lstat()) or not check_gate._plain(path):
            raise check_gate.GateError(f"{LEDGER_NAME} が単独の通常ファイルではありません", "ledger-unreadable")
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return _empty()
    except (OSError, ValueError) as error:
        raise check_gate.GateError(f"実行ブロックの台帳（{LEDGER_NAME}）を読めません: {error}", "ledger-unreadable") from None
    if not isinstance(data, dict) or data.get("schema", SCHEMA) != SCHEMA:
        raise check_gate.GateError(f"実行ブロックの台帳（{LEDGER_NAME}）の形か schema の版が違います", "ledger-unreadable")
    ledger = _empty()
    for key in ("blocks", "exceptions", "rejections", "requests"):
        if isinstance(data.get(key), dict):
            ledger[key] = {k: v for k, v in data[key].items() if isinstance(v, dict)}
    if isinstance(data.get("executions"), list):
        ledger["executions"] = [item for item in data["executions"] if isinstance(item, dict)]
    return ledger


def _save(box: Path, ledger: dict) -> None:
    import runner

    runner.write_export_json(box / LEDGER_NAME, ledger)


def _locked(box: Path):
    """承認台帳と同じ共通の排他（待機の上限つき。取れなければ GateError で確認待ち）。"""
    return check_gate.gate_lock(box)


def _deciding(box: Path):
    """決定の排他（申請・確定・却下・取り下げ・取り消しを1つずつにする）。

    台帳・承認台帳の排他（_locked・check_gate）とは別のファイルで、必ずこちらを外側で取る
    （中で _locked・check_gate の排他を取ってよい。逆順では取らない）。"""
    import runner

    return runner.result_export_lock(box / DECIDE_LOCK_NAME, blocking=True)


def record_hold(box: Path, approval: dict) -> str:
    """控え（この台帳）から見て例外承認を実行に使えない理由のコード（使えるなら空）。

    取り消しの正本の印は承認台帳側にある（check_gate.exception_hold が先に見る）。ここでは、控えが読めない・
    控えが無い（台帳ごと消えた・空にされた・登録の控えを書けなかった）・承認と対応しない・控えに取り消しの
    印がある、のどれでも実行しない側に倒す。
    """
    exception = check_gate.exception_of(approval) or {}
    try:
        record = load_ledger(box)["exceptions"].get(str(exception.get("id")))
    except check_gate.GateError:
        return "exception-unconfirmed"
    if not record or str(record.get("approval_id") or "") != str(approval.get("id") or ""):
        return "exception-unconfirmed"
    if record.get("revoke_requested_at") or record.get("revoked_at"):
        return "exception-revoked"
    if any(record.get(key) != exception.get(key) for key in
           ("id", "fingerprint", "version", "visibility", "registered_at", "expires_at")):
        return "exception-unconfirmed"
    return ""


def record_block(box: Path, *, machine: str, target: str, state: str, source: str, files_digest: str,
                 argv: "list | None" = None, reason_code: str = "blocked", reason: str = "",
                 visibility: str = "private", job_id: str = "", stopped: bool = False,
                 workdir: str = "", fingerprint: str = "", now: "datetime | None" = None) -> dict:
    """ブロックを台帳に集約記録する（同じ対象・同じ理由・同じ版は1件＋回数）。

    fingerprint は止まったときの承認の案の実効指紋（申請・確定はこれと一致するときだけ通す）。
    解消済みのブロックが止まり直したら再表示し、ノートの票を新しくする（古いチェックを使わせない）。
    """
    version = block_version(source, files_digest, target, state, argv or [], fingerprint)
    key = _sha([machine, target, state, reason_code, version])[:32]
    stamp = _iso(_now(now))
    with _locked(box):
        ledger = load_ledger(box)
        entry = ledger["blocks"].get(key) or {
            "key": key, "machine": machine, "target": target, "state": state, "source": source,
            "files_digest": files_digest, "argv": list(argv or []), "reason_code": reason_code,
            "version": version, "fingerprint": fingerprint or "", "count": 0, "first_at": stamp,
            "visibility": _visibility(visibility),
        }
        if entry.get("resolved_at") or not entry.get("ticket"):
            entry.pop("resolved_at", None)
            entry["ticket"] = _ticket()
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


def visible_blocks(box: Path, now: "datetime | None" = None) -> list:
    """表示するブロック（解消済み・却下済みで版が同じものは除く）。

    解消は実行直前の照合を通ったとき（resolve_blocks）か明示の却下だけ。例外が登録中というだけでは
    隠さない（登録の後に deny など別の理由で止まったものまで隠さない）。
    """
    ledger = load_ledger(box)
    out = []
    for block in ledger["blocks"].values():
        if block.get("resolved_at"):
            continue
        rejection = ledger["rejections"].get(block.get("key"))
        if rejection and rejection.get("version") == block.get("version"):
            continue   # 却下済み。版が変われば別のブロックとして再表示される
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
    """実行直前の照合（実効権限）が通った対象のブロックを解消済みにする（「今日」の要確認を残さない）。"""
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
    with _deciding(box), _locked(box):
        ledger = load_ledger(box)
        for key in keys:
            if key in ledger["blocks"]:
                ledger["blocks"][key]["resolved_at"] = _iso(_now(now))
                ledger["blocks"][key]["stopped"] = False
                ledger["blocks"][key]["ticket"] = ""      # 解消前のノートのチェックは使えない
                ledger["requests"].pop(key, None)
        _save(box, ledger)
    return len(keys)


def _open_block(ledger: dict, key: str, ticket: str) -> "dict | None":
    """票が今のものと合う、解消されていないブロック。合わなければ None。"""
    block = ledger["blocks"].get(key)
    if not block or block.get("resolved_at") or not ticket or block.get("ticket") != ticket:
        return None
    return block


def _rejectable_request(ledger: dict, key: str, ticket: str) -> "dict | None":
    """申請中のブロックで、票が申請の却下票と合うもの。合わなければ None。

    申請で表示のブロックの票は使い終わるので、申請中の却下は申請ごとの使い切りの却下票で受ける
    （例外登録を使えない環境でも、有効化を待たずに申請を取り消せるようにする）。確定・取り下げ・却下・
    解消で申請ごと消えるので、古いノートの却下行を戻しても通らない。"""
    request = ledger["requests"].get(key)
    block = ledger["blocks"].get(key)
    if (not request or not block or block.get("resolved_at") or not ticket
            or request.get("reject_ticket") != ticket or block.get("version") != request.get("version")):
        return None
    return block


def reject_block(box: Path, key: str, ticket: str, now: "datetime | None" = None) -> bool:
    """明示の却下（票は使い終わり。同じチェックを戻しても二度は通らない）。

    申請中なら申請の却下票で受け、申請も一緒に消す（確定・実行はしない）。"""
    with _deciding(box), _locked(box):
        ledger = load_ledger(box)
        block = _open_block(ledger, key, ticket) or _rejectable_request(ledger, key, ticket)
        if block is None:
            return False
        ledger["rejections"][key] = {"version": block["version"], "at": _iso(_now(now))}
        block["ticket"] = ""
        ledger["requests"].pop(key, None)
        _save(box, ledger)
        return True


# ---------------------------------------------------------------- 申請（ノートのチェック）
def request_exception(box: Path, key: str, ticket: str, *, days: int = DEFAULT_DAYS, reason: str = "",
                      current_fingerprint: "str | None" = None, now: "datetime | None" = None) -> bool:
    """例外登録の申請（承認ではない）。確定はウィザードの対話で行う。

    票が今のもので、ブロックに指紋があり、渡された今の指紋（分かる場合）が表示したものと同じときだけ
    受ける。受けたら票は使い終わる。例外登録を使えない環境（enabled が False）でも申請は受けて残す
    （確定と実行はしない。confirm_request と check_gate.effective が止める）。
    申請ごとに使い切りの申請 ID を付ける（確定は表示した申請 ID と同じときだけ）。申請中にノートから
    却下できるよう、申請ごとに使い切りの却下票も付ける（申請の票とは別。申請を消すと一緒に消える）。
    """
    if days not in DAY_CHOICES:
        return False
    with _deciding(box), _locked(box):
        ledger = load_ledger(box)
        block = _open_block(ledger, key, ticket)
        if (block is None or block.get("reason_code") in NOT_FIXABLE or not block.get("fingerprint")
                or (current_fingerprint is not None and current_fingerprint != block["fingerprint"])):
            return False
        ledger["requests"][key] = {
            "key": key, "request_id": uuid.uuid4().hex, "version": block["version"],
            "fingerprint": block["fingerprint"], "days": days,
            "reason": (reason or "").strip(), "reject_ticket": _ticket(), "at": _iso(_now(now))}
        block["ticket"] = ""
        _save(box, ledger)
        return True


def request_snapshot(request: "dict | None", block: "dict | None") -> dict:
    """人に見せる申請全体のスナップショット（使い切りの申請 ID・対象・区分・期限・理由・指紋）。

    ウィザードは表示の時点でこれを固定して表示に使い、確定のときに渡す。confirm_request は今の控えから
    作り直したものと1項目でも違えば確定しない。"""
    request, block = request or {}, block or {}
    return {
        "request_id": request.get("request_id") or "", "key": request.get("key") or "",
        "machine": block.get("machine"), "target": block.get("target"), "state": block.get("state"),
        "source": block.get("source"), "files_digest": block.get("files_digest"),
        "argv": list(block.get("argv") or []), "reason_code": block.get("reason_code"),
        "version": block.get("version"), "request_version": request.get("version"),
        "visibility": block.get("visibility"), "days": request.get("days"), "reason": request.get("reason"),
        "fingerprint": request.get("fingerprint"), "block_fingerprint": block.get("fingerprint"),
    }


def pending_requests(box: Path) -> list:
    """確定を待つ申請（ブロックが解消されていない・版が同じ・申請 ID のあるものだけ）。

    各要素の "snapshot" が表示に使うスナップショット（request_snapshot）。"""
    ledger = load_ledger(box)
    out = []
    for key, request in ledger["requests"].items():
        block = ledger["blocks"].get(key)
        if (block and not block.get("resolved_at") and block.get("version") == request.get("version")
                and request.get("request_id")):
            out.append({**request, "block": dict(block), "snapshot": request_snapshot(request, block)})
    return sorted(out, key=lambda r: r.get("at") or "")


def _drop(box: Path, key: str) -> bool:
    """申請を取り下げる本体（決定の排他の中から呼ぶ）。"""
    with _locked(box):
        ledger = load_ledger(box)
        if ledger["requests"].pop(key, None) is None:
            return False
        block = ledger["blocks"].get(key)
        if block and not block.get("resolved_at"):
            block["ticket"] = _ticket()
        _save(box, ledger)
        return True


def drop_request(box: Path, key: str) -> bool:
    """申請を取り下げる（内容が変わったときなど）。ブロックには新しい票を付け、確認し直せるようにする。"""
    with _deciding(box):
        return _drop(box, key)


def reject_request(box: Path, key: str, request_id: str, now: "datetime | None" = None) -> bool:
    """表示した申請を却下する（ウィザードの対話から）。版が変わるまで再表示しない。

    表示した申請 ID が今の申請と同じときだけ。確定・取り下げ・却下が先に済んでいれば何もせず False。"""
    with _deciding(box), _locked(box):
        ledger = load_ledger(box)
        request = ledger["requests"].get(key)
        block = ledger["blocks"].get(key)
        if not request or not request_id or request.get("request_id") != request_id or not block:
            return False
        ledger["rejections"][key] = {"version": block.get("version"), "at": _iso(_now(now))}
        ledger["requests"].pop(key, None)
        block["ticket"] = ""
        _save(box, ledger)
        return True


def confirm_request(box: Path, key: str, *, snapshot: dict, proposal: "dict | None",
                    now: "datetime | None" = None) -> dict:
    """申請を確定する（ウィザードの対話で人が承認した直後だけ呼ぶ）。

    snapshot は人に見せた申請全体（request_snapshot）。決定の排他の中で今の控えから作り直したものと
    比べ、1項目でも違えば何も書かずに GateError（"request-changed"。今の内容で表示し直す）。申請が
    もう無い（確定・却下・取り下げが先に済んだ）ときも何もせず GateError（"request-missing"）。
    例外登録を使えない環境では何もせず GateError（"exception-disabled"。申請は残る）。
    proposal は確定の直前に作り直した承認の案。人に見せた指紋と違えば申請を取り下げて GateError
    （"fingerprint-changed"。詳細ノートで確認し直す）。登録する日数・理由・区分は snapshot のもの
    （= 人に見せたもの）だけを使う。
    """
    if not isinstance(snapshot, dict) or not snapshot.get("request_id") or snapshot.get("key") != key:
        raise check_gate.GateError("人に見せた申請の内容が分からないので確定しません。もう一度表示します",
                                   "request-changed")
    with _deciding(box):
        ledger = load_ledger(box)
        request = ledger["requests"].get(key)
        block = ledger["blocks"].get(key)
        if not request or not block or block.get("resolved_at") or block.get("version") != request.get("version"):
            raise check_gate.GateError("確定できる申請がありません（確定・却下・取り下げのどれかが先に済んでいます）",
                                       "request-missing")
        if request_snapshot(request, block) != snapshot:
            raise check_gate.GateError("表示した後に申請の内容（対象・区分・期限・理由・指紋）が変わったので"
                                       "確定しませんでした。今の内容でもう一度表示します", "request-changed")
        if not enabled(box):
            raise check_gate.GateError("この環境では例外登録を確定できません（申請は残っています）",
                                       "exception-disabled")
        if not isinstance(proposal, dict):   # 確定の直前に案を作り直せなかった（マシンが消えた等）
            _drop(box, key)
            raise check_gate.GateError("確定の直前に今の検査の内容を確かめられませんでした。"
                                       "詳細ノートで確認し直します", "fingerprint-changed")
        current = proposal_fingerprint(proposal)
        same_target = (proposal.get("source") == snapshot["source"]
                       and proposal.get("files_digest") == snapshot["files_digest"]
                       and proposal.get("target") == snapshot["target"])
        if not (same_target and current and current == snapshot["fingerprint"] == snapshot["block_fingerprint"]):
            _drop(box, key)
            raise check_gate.GateError("表示した後に検査の内容（コード一式・規則・policy）が変わりました。"
                                       "詳細ノートで確認し直します", "fingerprint-changed")
        return register_exception(box, proposal=proposal, reason=snapshot.get("reason") or "",
                                  days=snapshot.get("days"), visibility=snapshot.get("visibility") or "private",
                                  fingerprint=current, now=now, request=snapshot)


# ---------------------------------------------------------------- 例外登録
def register_exception(box: Path, *, proposal: dict, reason: str, days: int = DEFAULT_DAYS,
                       visibility: str = "private", fingerprint: str, now: "datetime | None" = None,
                       request: "dict | None" = None) -> dict:
    """例外を名指しで登録する（承認台帳へ期限・理由・区分・版・指紋付きで入れる）。

    proposal は check_gate.propose の結果。problems がある案（policy に当たらない・deny・runner・
    dedicated 宣言なし等）は登録できない（二重の許可経路を作らない）。fingerprint は人に見せた指紋で、
    案の指紋と違えば登録しない。人の対話承認（confirm_request）からだけ呼ぶ。
    request（申請のスナップショット）が渡されたら、控えを書くのと同じ書き込みで申請を使い終わる。
    そのときに申請が見せたものと違っていれば（排他を守らない書き換え）、承認台帳の登録を戻して失敗にする。
    """
    if not enabled(box):
        raise check_gate.GateError("この環境では例外登録を使えません（承認台帳と policy を LLM が書けない環境で、"
                                   f"policy に \"{ENABLE_KEY}\": true を書いたときだけ使えます）", "exception-disabled")
    if days not in DAY_CHOICES:
        raise check_gate.GateError(f"例外の期限は {DAY_CHOICES} 日から選びます", "exception-days")
    if proposal.get("problems") or not proposal.get("checks"):
        detail = "／".join(proposal.get("problems") or ["承認できる検査がありません"])
        raise check_gate.GateError(f"例外として登録できません: {detail}", "exception-not-fixable")
    if not fingerprint or proposal_fingerprint(proposal) != fingerprint:
        raise check_gate.GateError("見せた指紋と今の検査の内容が違うので登録しません", "fingerprint-changed")
    moment = _now(now)
    exception = {
        "id": uuid.uuid4().hex, "reason": (reason or "").strip() or "検査の実行を例外として認める",
        "days": days, "registered_at": _iso(moment), "expires_at": _iso(moment + timedelta(days=days)),
        "visibility": _visibility(visibility), "fingerprint": fingerprint,
        "version": version_of(proposal["source"], proposal["files_digest"], proposal["target"]),
    }
    entry = {**proposal, "approved_at": _iso(moment), "exception": exception}
    entry.pop("problems", None)
    check_gate.save_approval(box, entry)   # 正本は承認台帳。束の固定・排他は既存の承認と同じ
    record = {**exception, "approval_id": entry["id"], "machine": proposal.get("machine", ""),
              "target": proposal["target"], "source": proposal["source"],
              "files_digest": proposal["files_digest"], "revoked_at": None,
              "revoke_ticket": _ticket()}   # 詳細ノートの「取り消す」用の票（取り消しで使い終わる）
    changed = None
    try:   # 控えが無い例外は実行しない（record_hold）ので、書けなければ登録を戻して失敗にする
        with _locked(box):
            ledger = load_ledger(box)
            if request is not None:   # 申請を使い終わるのは控えを書くのと同じ書き込みで
                key = request.get("key")
                if request_snapshot(ledger["requests"].get(key), ledger["blocks"].get(key)) != request:
                    changed = check_gate.GateError("表示した後に申請の内容が変わったので確定しませんでした。"
                                                   "今の内容でもう一度表示します", "request-changed")
                    raise changed
                ledger["requests"].pop(key, None)
            ledger["exceptions"][exception["id"]] = record
            _save(box, ledger)
    except (OSError, check_gate.GateError) as error:
        try:
            check_gate.remove_approval(box, entry["id"])
        except (OSError, check_gate.GateError):
            pass   # 戻せなくても控えが無いので実行には使われない
        if error is changed:
            raise
        raise check_gate.GateError(f"例外登録の控え（{LEDGER_NAME}）を書けなかったので登録しませんでした: "
                                   f"{error}", "exception-record-failed") from None
    return record


def _live_exceptions(box: Path) -> dict:
    """承認台帳（正本）にある例外 {例外 ID: (承認, 例外)}。"""
    out = {}
    for approval in check_gate.load_approvals(box):
        exception = check_gate.exception_of(approval)
        if exception is not None:
            out[str(exception["id"])] = (approval, exception)
    return out


def list_exceptions(box: Path, now: "datetime | None" = None) -> list:
    """例外の一覧（状態は承認台帳と取り消しの印から決める）。"""
    moment = _now(now)
    live = _live_exceptions(box)
    usable = enabled(box)
    try:
        records = load_ledger(box)["exceptions"]
    except check_gate.GateError:
        records = {}
    out = []
    for exception_id in {*live, *records}:
        record = dict(records.get(exception_id) or {})
        if exception_id in live:
            approval, exception = live[exception_id]
            hold = check_gate.exception_hold(box, approval)
            record = {**record, **exception, "approval_id": approval.get("id"),
                      "machine": approval.get("machine", record.get("machine", "")),
                      "target": approval.get("target"), "source": approval.get("source"),
                      "files_digest": approval.get("files_digest")}
            expires = check_gate._parse_time(exception.get("expires_at"))
            if hold == "exception-revoked":
                state = "取り消し中（実行しません。もう一度取り消すと終わります）"
            elif hold:
                state = "確かめられません（控えが無いか読めないので実行しません。取り消すか登録し直します）"
            elif not usable:
                state = STATE_DISABLED   # 期限内でも、この環境では実行しない（有効と見せない）
            elif expires and expires > moment:
                state = STATE_ACTIVE
            else:
                state = "期限切れ（確認待ちに戻っています）"
        else:
            state = "取り消し済み" if (record.get("revoked_at") or record.get("revoke_requested_at")) else \
                "無効（承認が置き換わりました）"
        out.append({**record, "id": exception_id, "state": state})
    return sorted(out, key=lambda i: i.get("registered_at") or "", reverse=True)


def revoke_exception(box: Path, exception_id: str, now: "datetime | None" = None,
                     ticket: "str | None" = None) -> bool:
    """例外を取り消す（決定の排他の中で。確定と同時には走らない）。手順は _revoke。"""
    with _deciding(box):
        return _revoke(box, exception_id, now, ticket)


def _revoke(box: Path, exception_id: str, now: "datetime | None" = None,
            ticket: "str | None" = None) -> bool:
    """例外を取り消す。冪等で、途中で止まってもやり直せば続きから終わる。

    1. 承認台帳（正本）の例外に取り消しの印（以後、控えがどうなっていてもこの承認では実行しない）
    2. 控え（この台帳）にも取り消しの印
    3. 承認台帳から削除
    4. 控えを取り消し済みにする（票は使い終わり）
    ticket は詳細ノートの「取り消す」の票。渡されたら控えの票と合うときだけ進める（古いノートの再生を
    通さない）。端末の対話（ウィザード）からは None。
    何かを進めたら True、もう取り消し済みか見つからない・票が合わなければ False。書けなければ例外を上げる。
    """
    exception_id = str(exception_id)
    live = _live_exceptions(box).get(exception_id)
    stamp = _iso(_now(now))
    if ticket is not None:
        try:
            known = load_ledger(box)["exceptions"].get(exception_id) or {}
        except check_gate.GateError:
            return False
        if not ticket or known.get("revoke_ticket") != ticket:
            return False
    progressed = False
    if live is not None:   # 1. 正本に印（書けなければここで止まり、何も変わっていない）
        approval, exception = live
        if not exception.get("revoke_requested_at"):
            progressed = check_gate.mark_exception_revoking(box, str(approval.get("id") or ""), exception_id,
                                                            stamp) or progressed
    broken = None
    with _locked(box):   # 2. 控えにも印（承認台帳だけにある例外も控えを作り直して記録する）
        try:
            ledger = load_ledger(box)
        except check_gate.GateError as error:
            if live is None:
                raise
            broken, ledger = error, None   # 控えが壊れていても、正本の削除までは進める
        record = ledger["exceptions"].get(exception_id) if ledger is not None else None
        if record is None and live is None:
            return progressed
        if record is None:
            approval, exception = live
            record = {**exception, "approval_id": approval.get("id"), "machine": approval.get("machine", ""),
                      "target": approval.get("target"), "source": approval.get("source"),
                      "files_digest": approval.get("files_digest"), "revoked_at": None}
            if ledger is not None:
                ledger["exceptions"][exception_id] = record
        if record.get("revoked_at") and live is None:
            return progressed
        if ledger is not None and not record.get("revoke_requested_at"):
            record["revoke_requested_at"] = stamp
            _save(box, ledger)
            progressed = True
    # 3. 削除対象は正本からだけ決める。控えの承認 ID は書き換えられる。
    if live is not None and check_gate.remove_approval(box, live[0]["id"]):
        progressed = True
    if broken is not None:   # 承認は消えた。控えを直せないことは伝える
        raise broken
    with _locked(box):   # 4. 取り消し済み
        ledger = load_ledger(box)
        record = ledger["exceptions"].get(exception_id) or record
        if not record.get("revoked_at") or record.get("revoke_ticket"):
            record["revoked_at"] = record.get("revoked_at") or stamp
            record["revoke_ticket"] = ""
            ledger["exceptions"][exception_id] = record
            _save(box, ledger)
            progressed = True
    return progressed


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
    """詳細ノートの置き場所（Wiki の private/ 配下）。読み書きの可否は private_note で決める。"""
    try:
        import knowledge_digest

        paths = knowledge_digest.wiki_paths(Path(hub))
    except Exception:
        return None
    if not paths:
        return None
    _vault, wiki = paths
    return wiki / "private" / NOTE_NAME


def private_note(hub: Path, *, prepare: bool = False) -> "Path | None":
    """非共有の詳細ノートを読み書きしてよければその場所、だめなら None。読む前も書く前も同じ検査。

    Vault から先の経路（Wiki・private/・ノート）にリンク・junction が無く、実体が字面どおりの場所にあり、
    ノートが別の場所と実体を共有しておらず（ハードリンク）、private/ が Git で除外されていること。
    prepare=True（書く前）は private/ と除外の設定を用意してから同じ検査をする。
    """
    chain = _note_chain(hub)
    return chain[1] if chain is not None and _checked_note(*chain, prepare=prepare) else None


def _note_chain(hub: Path) -> "tuple[Path, Path] | None":
    """（Vault, ノート）。Wiki が無ければ None。"""
    try:
        import knowledge_digest

        paths = knowledge_digest.wiki_paths(Path(hub))
    except Exception:
        return None
    if not paths:
        return None
    vault, wiki = paths
    return Path(vault), Path(wiki) / "private" / NOTE_NAME


def _checked_note(vault: Path, path: Path, *, prepare: bool = False) -> bool:
    """private_note の検査（経路のリンク・junction・実体・ハードリンク・Git 除外）。"""
    try:
        import posts

        current = vault
        for part in path.relative_to(vault).parts:
            current = current / part
            if os.path.lexists(current) and not check_gate._plain(current):
                return False
        folder = path.parent
        if os.path.lexists(folder) and (not folder.is_dir() or folder.resolve() != folder):
            return False
        if os.path.lexists(path) and (not path.is_file() or path.resolve() != path or path.stat().st_nlink > 1):
            return False
        if prepare:
            folder.mkdir(parents=True, exist_ok=True)
            posts.ensure_gitignore(folder, posts.INBOX_IGNORE)
            if folder.resolve() != folder or not check_gate._plain(folder):
                return False
        if not folder.is_dir():
            return False
        if not (folder / ".gitignore").is_file():
            return False   # 除外の設定が無い private/ は読まない（書く前に用意する）
        posts.verify_private_git_path(path)
    except Exception:
        return False
    return True


# 検査の後の差し替え（TOCTOU）に備え、検査した場所を開き直すときも実体を確かめる。
NOTE_MAX_BYTES = 1024 * 1024


def _posix_safe() -> bool:
    """Vault から1階層ずつリンクをたどらずに開ける環境か（openat 相当と O_NOFOLLOW）。

    os.supports_dir_fd に os.replace は載らない（renameat の有無は os.rename で表される）。
    os.replace の src_dir_fd/dst_dir_fd も同じ renameat を使うので、os.rename で判定する。"""
    return (os.name == "posix" and hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY")
            and {os.open, os.rename, os.unlink} <= os.supports_dir_fd)


def _windows() -> bool:
    return os.name == "nt"


def _open_folder(vault: Path, path: Path) -> int:
    """ノートのフォルダを、Vault から下は1階層ずつリンクをたどらずに開く（POSIX）。fd は呼び手が閉じる。"""
    flags = os.O_RDONLY | os.O_DIRECTORY
    fd = os.open(str(vault), flags)
    try:
        for part in path.parent.relative_to(vault).parts:
            child = os.open(part, flags | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
    except BaseException:
        os.close(fd)
        raise
    return fd


def _windows_final_path(fd: int) -> "str | None":
    """開いたハンドルの実際の場所（Windows。junction・リンクをたどった後の場所）。分からなければ None。"""
    try:
        import ctypes
        import msvcrt
        from ctypes import wintypes

        handle = msvcrt.get_osfhandle(fd)
        query = ctypes.windll.kernel32.GetFinalPathNameByHandleW
        query.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
        query.restype = wintypes.DWORD
        buffer = ctypes.create_unicode_buffer(32768)
        size = query(handle, buffer, len(buffer), 0)
        if not size or size >= len(buffer):
            return None
        text = buffer.value
    except Exception:
        return None
    if text.startswith("\\\\?\\UNC\\"):
        return "\\\\" + text[8:]
    return text[4:] if text.startswith("\\\\?\\") else text


def _windows_same_place(fd: int, path: Path) -> bool:
    actual = _windows_final_path(fd)
    return actual is not None and os.path.normcase(actual) == os.path.normcase(str(path))


def _plain_file(info: os.stat_result) -> bool:
    import stat

    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def _read_fd(fd: int) -> "str | None":
    chunks, size = [], 0
    while chunk := os.read(fd, 65536):
        size += len(chunk)
        if size > NOTE_MAX_BYTES:
            return None
        chunks.append(chunk)
    try:
        return b"".join(chunks).decode("utf-8-sig")
    except UnicodeDecodeError:
        return None


def _read_checked(vault: Path, path: Path) -> "str | None":
    """検査した場所のノートを、開いた実体を確かめてから読む。確かめられなければ None（読まない）。"""
    if _posix_safe():
        folder = _open_folder(vault, path)
        try:
            try:
                fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
            except FileNotFoundError:
                return None
            try:
                if not _plain_file(os.fstat(fd)):
                    return None
                return _read_fd(fd)
            finally:
                os.close(fd)
        finally:
            os.close(folder)
    if _windows():
        try:
            fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_BINARY", 0))
        except FileNotFoundError:
            return None
        try:
            if not _plain_file(os.fstat(fd)) or not _windows_same_place(fd, path):
                return None
            return _read_fd(fd)
        finally:
            os.close(fd)
    return None   # 差し替えを確かめられない環境では読まない


def _write_checked(vault: Path, path: Path, data: bytes) -> bool:
    """検査した場所へ、開いたフォルダの中の一時ファイル → 置き換えで書く。確かめられなければ書かない。"""
    temp = f".{path.name}.{uuid.uuid4().hex}.tmp"
    create = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    if _posix_safe():
        folder = _open_folder(vault, path)
        try:
            fd = os.open(temp, create | os.O_NOFOLLOW, 0o600, dir_fd=folder)
            try:
                try:
                    _write_all(fd, data)
                    os.fsync(fd)
                finally:
                    os.close(fd)
                # 置き換えはフォルダの fd の中で行う（ノートの名前がリンクでも、リンク先には書かない）
                os.replace(temp, path.name, src_dir_fd=folder, dst_dir_fd=folder)
            finally:
                try:
                    os.unlink(temp, dir_fd=folder)
                except FileNotFoundError:
                    pass
        finally:
            os.close(folder)
        return True
    if _windows():
        target = path.parent / temp
        fd = os.open(str(target), create, 0o600)
        try:
            try:
                if not _windows_same_place(fd, target):
                    return False
                _write_all(fd, data)
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(target, path)
        finally:
            try:
                target.unlink()
            except FileNotFoundError:
                pass
        return _read_checked(vault, path) is not None   # 置いた後の場所も確かめ直す
    return False   # 差し替えを確かめられない環境では書かない


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view):]


def read_note(hub: Path) -> "str | None":
    """非共有の詳細ノートの本文（検査を通らなければ None。読まない）。

    検査の後に差し替えられても、開いた実体を確かめ直して、合わなければ読まない。"""
    chain = _note_chain(hub)
    if chain is None or not _checked_note(*chain):
        return None
    try:
        return _read_checked(*chain)
    except OSError:
        return None


def _clean(text) -> str:
    return re.sub(r"[\r\n]+", " ", str(text or "")).strip()


def _exception_matches(item: dict, block: dict) -> bool:
    return (item.get("state") == STATE_ACTIVE and item.get("source") == block.get("source")
            and item.get("files_digest") == block.get("files_digest") and item.get("target") == block.get("target")
            and item.get("visibility") == block.get("visibility")
            and item.get("fingerprint") == block.get("fingerprint"))


def render_note(box: Path, now: "datetime | None" = None) -> str:
    moment = _now(now)
    ledger = load_ledger(box)
    blocks = visible_blocks(box, moment)
    usable = enabled(box)
    exceptions_now = list_exceptions(box, moment)
    import action_approvals

    lines = ["---", "visibility: private", "---", "# 実行の確認待ち", "", *action_approvals.render(box),
             "goalie が止めた検査です。チェックは申請で、確定はウィザードの「検査・設定コマンドを承認・登録する」で行います。",
             ""]
    if not usable:
        lines += ["この環境では例外登録を使えません。申請は残せますが、確定も実行もしません"
                  "（設定の手順は README を見てください）。", ""]
    lines += [f"## 確認待ち（{len(blocks)} 件）", ""]
    if not blocks:
        lines += ["確認待ちはありません。", ""]
    for block in blocks:
        key, ticket = block["key"], block.get("ticket") or ""
        lines.append(f"### {_clean(block.get('machine'))}（振り先 {_clean(block.get('target'))}・"
                     f"ステート {_clean(block.get('state'))}）")
        lines.append(f"- 止まった理由: {REASON_LABELS.get(block.get('reason_code'), _clean(block.get('reason')))}")
        if block.get("reason"):
            lines.append(f"- 詳細: {_clean(block['reason'])}")
        if block.get("argv"):
            lines.append(f"- 検査: `{' '.join(str(a) for a in block['argv'])}`")
        if block.get("fingerprint"):
            lines.append(f"- コード一式の指紋: {block['fingerprint'][:12]}")
        lines.append(f"- 回数: {block.get('count', 1)} 回（最初 {str(block.get('first_at'))[:10]}・"
                     f"最後 {str(block.get('last_at'))[:10]}）／区分: "
                     f"{'共有' if block.get('visibility') == 'public' else '非共有'}")
        fixable = block.get("reason_code") not in NOT_FIXABLE
        if int(block.get("count") or 0) >= SUGGEST_AT and fixable and usable:
            lines.append(f"- おすすめ: {block['count']} 回止まっています。問題なければ例外登録を検討してください"
                         "（自動では登録しません）。")
        if key in ledger["requests"] and not usable:
            lines.append("- 申請済みです。この環境では確定も実行もしません。")
        elif key in ledger["requests"]:
            lines.append("- 申請済みです。ウィザードの「検査・設定コマンドを承認・登録する」で確定します。")
        elif any(_exception_matches(item, block) for item in exceptions_now):
            lines.append("- 例外として登録済みです。依頼を再開すると、実行の直前にもう一度照合します。")
        elif not fixable:
            lines.append("- この理由は例外登録では解消しません。policy の規則（dedicated 宣言を含む）や"
                         "検査の定義を直してください。")
        elif not block.get("fingerprint"):
            lines.append("- 今の検査の内容を確かめられないので申請できません。もう一度止まったときに選べます。")
        elif ticket:
            for days in DAY_CHOICES:
                mark = "（既定）" if days == DEFAULT_DAYS else ""
                lines.append(f"- [ ] 例外登録を申請する（{days} 日{mark}）"
                             f" <!-- goalie-exception:{key}:{ticket}:{days} -->")
            lines.append(f"- 登録の理由: {_clean(block.get('machine'))} の検査をこの版で実行してよい"
                         f" <!-- goalie-reason:{key} -->")
        # 申請中は申請の却下票（無効の環境でも有効化を待たずに却下できる）、そうでなければブロックの票
        request = ledger["requests"].get(key)
        reject_ticket = (request.get("reject_ticket") or "") if request else ticket
        if reject_ticket:
            lines.append(f"- [ ] 却下する（版が変わるまで表示しない） <!-- goalie-reject:{key}:{reject_ticket} -->")
        lines.append("")
    active = [item for item in exceptions_now if revocable(item["state"])]
    lines += [f"## 登録中の例外（{len(active)} 件）", ""]
    if not active:
        lines += ["登録中の例外はありません。", ""]
    for item in active:
        lines.append(f"### {_clean(item.get('machine'))}（振り先 {_clean(item.get('target'))}）")
        lines.append(f"- 理由: {_clean(item.get('reason'))}")
        lines.append(f"- 期限: {str(item.get('expires_at'))[:10]} まで／区分: "
                     f"{'共有' if item.get('visibility') == 'public' else '非共有'}／状態: {item['state']}")
        if item.get("revoke_ticket"):
            lines.append(f"- [ ] 取り消す <!-- goalie-revoke:{item['id']}:{item['revoke_ticket']} -->")
        else:
            lines.append("- 取り消しはウィザードの「検査・設定コマンドを承認・登録する」で行えます。")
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
    """詳細ノートを非共有の置き場所に書く。読むときと同じ検査を通らなければ書かない（None）。"""
    chain = _note_chain(hub)
    if chain is None or not _checked_note(*chain, prepare=True):
        return None
    try:
        import action_approvals

        try:
            before = _read_checked(*chain)
        except OSError:
            before = None                  # 差し替えられたノートは読まない（書くときはリンク先に触れず置き換える）
        action_approvals.take(box, before)   # 書き直す前に、作業の承認のチェックを失わないよう取り込む
        if not _write_checked(*chain, render_note(box, now).encode("utf-8")):
            return None
    except Exception:
        return None
    return chain[1]


_CHECKED = re.compile(r"^- \[[xX]\].*<!--\s*goalie-(exception|reject|revoke):([0-9a-f]+)(?::([0-9a-f]+))?(?::([0-9]{1,2}))?\s*-->")
_REASON = re.compile(r"^- 登録の理由:\s*(.*?)\s*<!--\s*goalie-reason:([0-9a-f]+)\s*-->")


def parse_note(text: str) -> dict:
    """チェック済みの操作（票付き）と登録の理由を取り出す。"""
    actions, reasons = [], {}
    for line in text.splitlines():
        match = _CHECKED.match(line.strip())
        if match:
            actions.append({"kind": match.group(1), "key": match.group(2),
                            "ticket": match.group(3) or "", "days": int(match.group(4) or DEFAULT_DAYS)})
            continue
        reason = _REASON.match(line.strip())
        if reason:
            reasons[reason.group(2)] = reason.group(1).strip()
    return {"actions": actions, "reasons": reasons}


def sync_note(hub: Path, box: Path, proposer=None, now: "datetime | None" = None) -> dict:
    """詳細ノートのチェックを取り込む。登録はしない（申請・却下・取り消しだけ）。

    proposer(block) は今の承認の案か None を返す（渡されれば申請の時点でも指紋を照合する）。
    票が今のものと合わないチェック（古いノート・却下や申請の後の再生）は通さない。
    結果は {"requested": n, "rejected": n, "revoked": n, "skipped": [...]}。
    """
    result = {"requested": 0, "rejected": 0, "revoked": 0, "skipped": []}
    text = read_note(hub)
    if text is None:
        write_note(hub, box, now)
        return result
    parsed = parse_note(text)
    if not parsed["actions"]:
        if visible_blocks(box, now) or list_exceptions(box, now):
            write_note(hub, box, now)
        return result
    ledger = load_ledger(box)
    seen_request = set()
    for action in parsed["actions"]:
        if action["kind"] == "exception":
            if action["key"] in seen_request:
                continue   # 期限のチェックが複数あっても最初の1つだけ
            seen_request.add(action["key"])
        try:
            if action["kind"] == "reject":
                if reject_block(box, action["key"], action["ticket"], now):
                    result["rejected"] += 1
                else:
                    result["skipped"].append(action["key"])
            elif action["kind"] == "revoke":
                if revoke_exception(box, action["key"], now, ticket=action["ticket"]):
                    result["revoked"] += 1
                else:
                    result["skipped"].append(action["key"])
            else:
                block = ledger["blocks"].get(action["key"])
                current = None   # 案を作れない（別のマシンの依頼から読んだ等）なら、確定のときに照合する
                proposal = proposer(block) if block is not None and proposer is not None else None
                if proposal is not None:
                    current = proposal_fingerprint(proposal)
                if request_exception(box, action["key"], action["ticket"], days=action["days"],
                                     reason=parsed["reasons"].get(action["key"], ""),
                                     current_fingerprint=current, now=now):
                    result["requested"] += 1
                else:
                    result["skipped"].append(action["key"])
        except Exception:
            result["skipped"].append(action["key"])
    write_note(hub, box, now)
    return result
