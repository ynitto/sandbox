#!/usr/bin/env python3
"""goalie は目標管理（上層）と依頼の受け箱 runner（下層）をまとめたツール。

ワークスペース内の仕事は、Copilot の自動実行、cycle による巡回、runner の受け箱、policy を共有する。
各仕事は `.goalie/works/<id>/` に状態と提案を持つ。利用者との対話は仕事ごとの issue で行う。
goalie 本体は対話チャネルを持たず、issue とのやりとりは外部連携が担う。

単独の目標は 1 つのフォルダに置く。tick と act が目標を管理し、job サブコマンドで runner に依頼を渡す。
エージェントは outbox に提案を書く。単独の目標で使う対話チャネルも外部で設定する。

    goal.md          目標と完了の条件（人が書く）
    policy.json      やってよいこと（作用ごとに auto / ask / deny）・登録したコマンド・起きる回数・完了の検査
    state.json       いまの状態（このスクリプトだけが書く）
    inbox/           新しい出来事（event と act が置く）
    outbox/          エージェントの提案（1 件 1 ファイルの JSON）
    notes/           エージェントの自分へのメモ（日ごと）
    journal.jsonl    やったこと・捨てたことの記録（追記のみ）
    .goalie/            作業用（依頼文・送るコメント・取りかかり中の出来事・ロック）

コマンド（一覧は goalie.py --help。振り分けは domain_cli.py）:
    goal       目標・ワークスペース（init / show / tick / act / review）
    work       ワークスペースの仕事（add / list / bind / archive / check / resolve-send / cycle / pattern）
    posts      投稿・出来事（event / harvest / list / check / mark）
    knowledge  ナレッジの整理とまとめ（curate / digest / audit / undo / selfcheck）
    proposal   候補・提案の確認と採否（list / show / approve / reject / check-source / export / import-decisions）
    request    承認済みの依頼（list / show / cancel / done）
    policy     ポリシーと承認の見直し（simulate / report / criteria / hook / ack）
    system     初期設定・診断・設定保守（setup / doctor / e2e / drift / backup / restore / hooks / derivatives）
               受け箱の依頼（jobs: show / close / withdraw / notify-stuck / export）・振り先（targets）・prompt
    vault      Vault の表示・同期
    job        受け箱の受け渡し（next / step / report / start / run。Copilot・Luna・外のツールが打つ）
    run        毎分の段を順に動かす
    batch      番が来たバッチの段を 1 件動かす

終了コード: 0 = できた / 1 = 収集・キュー操作の失敗 / 2 = 使い方の誤り /
3 = ほかの処理が state.json を使っていて待ちきれなかった（やり直してよい）。
標準ライブラリだけで動く（Windows の Python 3.9 以上）。
"""

from __future__ import annotations

import argparse
import codecs
import contextlib
import datetime as dt
import getpass
import hashlib
import json
import math
import os
import re
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import uuid
from collections import Counter
from pathlib import Path, PureWindowsPath
from urllib.parse import unquote, urlsplit

PERSONAL_OPS = {"system doctor": "doctor", "system e2e": "e2e", "system drift": "drift",
                "system backup": "backup", "system restore": "restore"}

if __name__ == "__main__" and (sys.argv[1:2] and sys.argv[1] in ("system", "policy")
                               or sys.argv[1:3] == ["posts", "format"]):
    sys.dont_write_bytecode = True

import layout
import discovery
import routines
import check_gate
import state_store
from discovery import WORK, meta_path, work_path
from runner import REQUEST_ID, safe_export_id

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_BUSY = 3

JOB_BOX = ".copilot-jobs"          # runner の受け箱（作業フォルダ直下）
JOB_LABEL = "goalie"               # 受け箱に置く依頼の名前（job run --name）
INFLIGHT_STALE_SEC = 3 * 3600      # 取りかかり中のまま、これより古ければ捨ててやり直す
DISCOVERY_EVALUATION_INTERVAL_SEC = 3600
PATTERN_DISCOVERY_MIN_COUNT = 3
MAX_RETRIES = 2                    # 提案が 1 件も無かった回を、出来事を戻してやり直す回数
NOTE_LINES = 20                    # 依頼文に載せるメモの行数
QUESTION_KEEP = 5                  # 依頼文に載せる、最近の質問の数
REJECTED_PROPOSAL_LIMIT = 5        # 提案の評価に載せる、見送った提案の数
JUDGMENT_REASON_LIMIT = 200        # 判断の理由を前例などの 1 行に載せる長さ
APPROVAL_KEEP = 20                 # 済んだ承認の依頼を state に残す数
LOCK_WAIT_SEC = 30
LOCK_STALE_SEC = 120
OUTPUT_TAIL = 1000                 # 実行したコマンドの出力を残す長さ
COMMENT_TAIL = 300                 # そのうちハブに書く長さ
RUNNING_STALE_SEC = 6 * 3600       # 実行中のまま、これより古ければ止まったとみなす

KNOWN_ACTIONS = {
    # 作用の名前 → 必須の項目。ここに無い作用は境界に書いても通さない。
    "hub.comment": ("body",),
    "run": ("name",),              # policy.json の commands に登録したコマンドを動かす
}
LEVELS = ("auto", "ask", "deny")
PROACTIVE_KINDS = ("note", "ask", "wait")

WORKSPACE_FORMAT = 1
WORK_ID_PATTERN = r"w[1-9][0-9]*"
WORK_ID_RE = re.compile(rf"^{WORK_ID_PATTERN}$")
WORK_SOURCES = ("command", "issue", "reservation", "discovery", "routine", "human")

# 前例の類似度の下限は実データを見て調整する。
PRECEDENT_MIN_SIMILARITY = 0.1
# intake は初期運用で対象外（§6.1）、pattern の登録には人の確認が必須（§4.6）。
# reply-send の送信可否は段階的な委任で決める（§6.6）。
AUTO_FOLLOW_EXCLUDED_TAGS = ("intake", "pattern", "reply-send")

DEFAULT_POLICY = {
    "actions": {"hub.comment": "auto"},
    "commands": {},
    "approvals": {"reply_auto_send_channels": ["gitlab"]},
    "approvers": [],
    "approval_expire_days": 7,
    "quiet_hours": "",
    "wake_per_day": 24,
    "wake_per_hour": 6,
    "workspace_wake_per_day": 0,
    "delegation": {
        "ask_auto_follow_hours": 0,
        "precedent_limit": 3,
        "pattern_graduation_min_count": 5,
        "pattern_graduation_min_rate": 0.8,
        "pattern_graduation_judgment_min_count": 3,
        "pattern_graduation_judgment_min_rate": 0.8,
        "pattern_demotion_min_count": 3,
        "pattern_demotion_rate": 0.5,
        "pattern_demotion_judgment_min_count": 3,
        "pattern_demotion_judgment_min_rate": 0.5,
    },
    "done_check": [],
    "proactive_per_day": 0,
    "proactive_idle_min": 120,
    "tools": {},
    "routines": {},
}

GOAL_TEMPLATE = """# {name}

何を、いつまでに終わらせたいかを書く。

## 完了の条件

- 終わったと言える状態を、確かめられる形で書く

## 前提・使ってよいもの

- 読んでよいフォルダや資料
"""

NAME_RE = re.compile(r"^[^\s【】]{1,40}$")
DECISION_RE = re.compile(r"^(承認|却下)[ \t　]*(a\d+)\b[ \t　]*(.*)$", re.S | re.I)
# 「完了していません」等を誤って完了にしないため、部分一致では完了にしない。
REVIEW_CONFIRMATIONS = (
    "完了", "完了でよい", "完了でよいです", "完了です", "完了しました", "完了確認",
    "確認", "確認しました", "OK", "ok",
)
SEEN_COMMENT_KEEP = 200
SENT_COMMENT_KEEP = 50
SENT_COMMENT_SEC = 24 * 3600    # 自分のコメントが通知で戻ってくるまで待つ時間
ANSWER_RE = re.compile(r"^(q\d+)[ \t　:：]*(.*)$", re.S | re.I)
QUIET_RE = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*$")


class Busy(Exception):
    pass


# ---------------------------------------------------------------- ファイル


def now_ts() -> float:
    return time.time()


def iso(ts: float) -> str:
    # Windows の localtime はエポック近辺の時刻で失敗するため、UTC で受けてから地方時へ変換する
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).astimezone().isoformat(timespec="seconds")


def today(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).astimezone().strftime("%Y-%m-%d")


def stamp(ts: float) -> str:
    return time.strftime("%Y%m%d-%H%M%S", time.localtime(ts))


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return default


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def append_journal(d: Path, entry: dict, ts: float) -> None:
    entry = {"at": iso(ts), **entry}
    with (d / "journal.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def load_state(d: Path) -> dict:
    meta_path(d)
    state = state_store.rebuild(d)
    if state is None:
        state = read_json(d / "state.json", None)
    if state is None:
        raise SystemExit(f"目標のフォルダではありません（state.json が無い）: {d}")
    state.setdefault("questions", [])
    state.setdefault("approvals", [])
    state.setdefault("held", [])
    return state


def save_state(d: Path, state: dict, *, metadata: Path | None = None) -> None:
    state_store.record_save(d, state, now_ts(), metadata=metadata)
    write_json(d / "state.json", state)


def is_workspace(d: Path) -> bool:
    return (d / WORK / "workspace.json").is_file()


def old_layout_hint(d: Path) -> str | None:
    if (d / "state.json").is_file() and (d / "goal.md").is_file() and not is_workspace(d):
        return ("このフォルダは旧形式の目標です。ワークスペースへの移行は README の"
                "「旧形式の目標フォルダからワークスペースへの移行（手作業）」の手順で行ってください。")
    return None


def workspace_root(d: Path) -> Path | None:
    if (WORK_ID_RE.fullmatch(d.name) and d.parent.name == "works"
            and d.parent.parent.name == WORK and is_workspace(d.parent.parent.parent)):
        return d.parent.parent.parent
    return None


def is_work_unit(d: Path) -> bool:
    return workspace_root(d) is not None


def work_dir(ws: Path, work_id: str) -> Path:
    return ws / WORK / "works" / work_id


def job_label_for(state_or_id: dict | str) -> str:
    work_id = state_or_id.get("work_id") if isinstance(state_or_id, dict) else state_or_id
    return f"{JOB_LABEL}-{work_id}" if work_id and WORK_ID_RE.fullmatch(work_id) else JOB_LABEL


def addr(state: dict) -> str:
    return "" if state.get("work_id") else f"【{state['name']}】"


def question_reply(state: dict, qid: str, example: str) -> str:
    address = addr(state)
    if not address:
        return f"（「{qid} {example}」と、この issue へのコメントで返信してください）"
    return f"（「{address}{qid} {example}」のように返信してください）"


def intake_unfinished(state: dict) -> bool:
    return bool(state.get("work_id")) and (state.get("intake") or {}).get("status") in ("pending", "asked")


def load_policy(d: Path) -> dict:
    policy = read_json((workspace_root(d) or d) / "policy.json", {})
    merged = dict(DEFAULT_POLICY)
    merged.update(policy if isinstance(policy, dict) else {"approvals": None})
    return merged


def sorted_files(folder: Path, suffix: str) -> "list[Path]":
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.iterdir() if p.is_file() and p.name.endswith(suffix))


@contextlib.contextmanager
def locked(d: Path, wait: "float | None" = None, *, name: str = "lock"):
    """state.json を読み書きする間だけ持つロック。返事の受け取りと片付けが重なっても壊さない。"""
    deadline = time.monotonic() + (LOCK_WAIT_SEC if wait is None else wait)
    folder = meta_path(d)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    while True:
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                if time.time() - path.stat().st_mtime > LOCK_STALE_SEC:
                    path.unlink()            # 落ちた処理が残したロック
                    continue
            except FileNotFoundError:
                continue
            if time.monotonic() >= deadline:
                raise Busy()
            time.sleep(0.2)
        else:
            os.close(fd)
            break
    try:
        yield
    finally:
        with contextlib.suppress(FileNotFoundError):
            path.unlink()


def put_event(d: Path, state: dict, event: dict, ts: float) -> Path:
    state["seq"] = int(state.get("seq") or 0) + 1
    event = {**event, "at": iso(ts)}
    path = d / "inbox" / f"{stamp(ts)}-{state['seq']:05d}.json"
    write_json(path, event)
    return path


def routine_api(d: Path) -> dict:
    """routines.py が台帳の外（出来事・質問・承認の依頼）を触るときの口。"""
    def event(state: dict, text: str, ts: float, base: "dict | None" = None) -> None:
        put_event(d, state, {**(base or {"from": "goalie"}), "text": text}, ts)

    def question(state: dict, text: str, options: list, comments: list, ts: float) -> str:
        return add_question(state, text, options, comments, ts)

    def approval(state: dict, action: str, proposal: dict, summary: str, comments: list, ts: float) -> str:
        entry = {"id": next_id(state, "a"), "action": action, "proposal": proposal, "summary": summary.splitlines()[0][:200],
                 "created": iso(ts), "created_ts": ts, "status": "pending"}
        entry["approved_hash"] = act_approval_hash(entry)
        state["approvals"].append(entry)
        comments.append(f"承認待ち {entry['id']}: {summary}（{entry['approved_hash'][:8]}）\n"
                        f"（「{addr(state)}承認 {entry['id']}」か「{addr(state)}却下 {entry['id']} 理由」で返信してください）")
        return entry["id"]

    return {"event": event, "question": question, "approval": approval}


def recent_questions(state: dict, questions: list[dict]) -> list[dict]:
    recent = questions[-QUESTION_KEEP * 2:]
    if (state.get("intake") or {}).get("status") == "asked":
        qid = state["intake"]["question"]
        recent = [q for q in questions[:-QUESTION_KEEP * 2] if q["id"] == qid] + recent
    return [q for q in questions if q.get("tag") == "pattern" and not q.get("answered_at")
            and q not in recent] + recent


def add_question(state: dict, question: str, options: list, comments: list, ts: float) -> str:
    qid = next_id(state, "q")
    lines = [f"質問 {qid}: " + question]
    lines.extend(f"- {o}" for o in options)
    example = options[0] if options else "…"
    lines.append(question_reply(state, qid, example))
    comments.append("\n".join(lines))
    qs = list(state.get("questions") or [])
    qs.append({"id": qid, "at": iso(ts), "question": question, "options": options})
    state["questions"] = recent_questions(state, qs)
    return qid


def next_id(state: dict, prefix: str) -> str:
    key = f"{prefix}seq"
    state[key] = int(state.get(key) or 0) + 1
    return f"{prefix}{state[key]}"


# ---------------------------------------------------------------- init


def cmd_init(a) -> int:
    d = Path(a.dir)
    if is_workspace(d):
        return usage_error(f"既にワークスペースです: {d}")
    work_path(d)
    name = a.name or d.name
    workspace = getattr(a, "workspace", False)
    valid_name = NAME_RE.fullmatch(name) if workspace else NAME_RE.match(name)
    if not valid_name:
        print(f"名前に空白と【】は使えません（40 文字まで）: {name}", file=sys.stderr)
        return EXIT_USAGE
    if (d / "state.json").exists():
        print(f"既に目標のフォルダです: {d}", file=sys.stderr)
        if workspace and (hint := old_layout_hint(d)):
            print(hint, file=sys.stderr)
        return EXIT_USAGE
    if workspace:
        try:
            init_workspace(d, name, now_ts())
        except ValueError as e:
            return usage_error(str(e))
        print(f"ワークスペースを作りました: {d}")
        print("work add で仕事を登録してください。")
        return EXIT_OK
    init_goal(d, name, now_ts())
    print(f"作りました: {d}")
    print("goal.md に目標と完了の条件を書いてから、このフォルダを Copilot アプリのプロジェクトとして開いてください。")
    return EXIT_OK


def init_goal(d: Path, name: str, ts: float, **extra) -> None:
    work = work_path(d)
    for folder in (d / "inbox", d / "outbox", d / "notes", work):
        folder.mkdir(parents=True, exist_ok=True)
    if not (d / "goal.md").exists():
        (d / "goal.md").write_text(GOAL_TEMPLATE.format(name=name), encoding="utf-8")
    if not (d / "policy.json").exists():
        write_json(d / "policy.json", DEFAULT_POLICY)
    save_state(d, {
        "name": name,
        "status": "active",
        "created": iso(ts),
        "last_wake": None,
        "next_wake": None,
        "wakes": {},
        "inflight": None,
        "questions": [],
        "approvals": [],
        "held": [],
        "seq": 0,
        **extra,
    })


# ---------------------------------------------------------------- ワークスペースと仕事


def init_workspace(d: Path, name: str, ts: float) -> None:
    with locked(d):
        if is_workspace(d):
            raise ValueError(f"既にワークスペースです: {d}")
        if not (d / "policy.json").exists():
            # 卒業・降格の閾値は省略できる設定として実行時に補う。
            delegation = DEFAULT_POLICY["delegation"]
            write_json(d / "policy.json", {**DEFAULT_POLICY, "delegation": {
                "ask_auto_follow_hours": delegation["ask_auto_follow_hours"],
                "precedent_limit": delegation["precedent_limit"],
            }})
        for name_in_box in ("pending", "running", "dispatched", "done", "results", "tmp"):
            (d / JOB_BOX / name_in_box).mkdir(parents=True, exist_ok=True)
        work_dir(d, "").mkdir(parents=True, exist_ok=True)
        save_index(d, {"next": 1, "works": {}})
        write_json(d / WORK / "workspace.json",
                   {"format": WORKSPACE_FORMAT, "name": name, "created": iso(ts), "wakes": {}})


def load_index(ws: Path) -> dict:
    index = read_json(ws / WORK / "works.json", None)
    if index is None:
        raise ValueError(f"仕事の索引がありません。ワークスペースの構成を確認してください: {ws}")
    return index


def save_index(ws: Path, index: dict) -> None:
    write_json(ws / WORK / "works.json", index)


def issue_key(issue: dict | None) -> tuple[str, int] | None:
    return (issue["project"], issue["iid"]) if issue is not None else None


def parse_issue_ref(value: str) -> dict:
    value = value.strip()
    try:
        if value.startswith("{"):
            ref = json.loads(value)
            project, iid, url = ref["project"], ref["iid"], ref.get("url")
        else:
            link = urlsplit(value)
            match = re.fullmatch(r"/(.+)/-/issues/([0-9]+)/?", link.path)
            if link.scheme not in ("https", "http") or not link.hostname or not match:
                raise ValueError
            project, iid, url = unquote(match[1]), int(match[2]), value
        if (not isinstance(project, str)
                or not re.fullmatch(r"[^/\s]+(?:/[^/\s]+)*", project)
                or type(iid) is not int or iid < 1
                or (url is not None and (not isinstance(url, str) or not url.strip()))):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise ValueError("issue は project と正の整数 iid を持つ JSON、または GitLab issue の URL で指定してください") from None
    return {"project": project, "iid": iid, "url": url}


def nonblank(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def validate_pattern(p) -> list[str]:
    if not isinstance(p, dict):
        return ["pattern は JSON オブジェクトで指定してください"]
    errors = []
    target = p.get("target")
    if not isinstance(target, dict) or not nonblank(target.get("counterpart")):
        errors.append("target.counterpart を指定してください")

    branches = p.get("branches")
    if not isinstance(branches, list) or not branches:
        errors.append("branches は1件以上指定してください")
    else:
        keys = set()
        for i, branch in enumerate(branches):
            field = f"branches[{i}]"
            if not isinstance(branch, dict):
                errors.append(f"{field} はオブジェクトで指定してください")
                continue
            key = branch.get("key")
            if not nonblank(key):
                errors.append(f"{field}.key を指定してください")
            elif key in keys:
                errors.append(f"{field}.key が重複しています: {key}")
            else:
                keys.add(key)
            if not nonblank(branch.get("condition")):
                errors.append(f"{field}.condition を指定してください")
            if not any(nonblank(branch.get(k)) for k in ("intent", "draft")):
                errors.append(f"{field}.intent または draft を指定してください")

    arrange = p.get("arrange", {})
    if not isinstance(arrange, dict):
        errors.append("arrange はオブジェクトで指定してください")
    else:
        for field in ("allowed", "forbidden"):
            values = arrange.get(field, [])
            if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
                errors.append(f"arrange.{field} は文字列の列で指定してください")

    form = p.get("form", "free")
    if form not in ("free", "state-machine", "hybrid"):
        errors.append("form は free、state-machine、hybrid のいずれかを指定してください")
    elif form != "free":
        machine = p.get("machine")
        if not isinstance(machine, str) or not re.fullmatch(r"[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*", machine):
            errors.append("machine は ASCII のスラグで指定してください")
    if p.get("send_permission", "confirm") not in ("confirm", "auto"):
        errors.append("send_permission は confirm または auto を指定してください")
    return errors


def reservation_summary(pattern: dict) -> str:
    return "返信予約: " + " ".join(pattern["target"]["counterpart"].split())


def work_entry(state: dict) -> dict:
    work_id = state["work_id"]
    summary = state["request"]
    if state["source"] == "reservation" and state.get("pattern"):
        summary = reservation_summary(state["pattern"])
    return {
        "id": work_id, "source": state["source"], "label": state["label"],
        "summary": summary, "created": state["created"], "status": state["status"],
        "issue": state["issue"], "issue_state": None, "storage": f"works/{work_id}", "unhandled": [],
    }


def register_work(ws: Path, text: str, ts: float, *, source="command", done=None, label=None,
                  issue=None, intake=None, checks=None) -> str:
    work_id, _ = _register_work(ws, text, ts, source=source, done=done, label=label,
                                issue=issue, intake=intake, checks=checks)
    return work_id


def _register_work(ws: Path, text: str, ts: float, *, source, done, label, issue, intake,
                   pattern=None, pattern_candidate_id=None, discovery_origin=None,
                   checks=None) -> tuple[str, bool]:
    acceptance_checks = []
    for number, check in enumerate(checks or [], start=1):
        if not check.strip() or check.splitlines() != [check]:
            raise ValueError("--check は空でない一行で指定してください")
        acceptance_checks.append({"id": f"c{number}", "text": check.strip(), "status": "pending",
                                  "note": None, "checked_at": None})
    with locked(ws):
        workspace = read_json(ws / WORK / "workspace.json", None)
        if workspace is None:
            raise ValueError(f"ワークスペースではありません: {ws}")
        index = load_index(ws)
        works = index["works"]
        # 索引への追加前に中断した登録や、旧形式から移した仕事を拾う。
        recovered = False
        works_dir = work_dir(ws, "")
        if not works_dir.is_dir():
            raise ValueError(f"仕事の置き場がありません。ワークスペースの構成を確認してください: {ws}")
        for folder in works_dir.iterdir():
            if not folder.is_dir() or not WORK_ID_RE.fullmatch(folder.name) or folder.name in works:
                continue
            state = load_work_state(folder)
            if state and state.get("work_id") == folder.name:
                works[folder.name] = work_entry(state)
                index["next"] = max(index["next"], int(folder.name[1:]) + 1)
                recovered = True
        if recovered:
            save_index(ws, index)
        if issue is not None:
            for work_id, entry in works.items():
                if issue_key(entry["issue"]) == issue_key(issue):
                    return work_id, False
        if pattern_candidate_id is not None:
            # 仕事の登録後、候補を保存する前に中断した場合は同じ仕事を使う。
            for entry in works.values():
                state = load_work_state(indexed_work_folder(ws, entry)) or {}
                if state.get("pattern_candidate_id") == pattern_candidate_id:
                    return entry["id"], False
        work_id = f"w{index['next']}"
        if len(f"{JOB_LABEL}-{work_id}") > 40:
            raise ValueError("仕事 ID をこれ以上採番できません")
        index["next"] += 1
        # 仕事の作成に失敗しても、採番済みの ID は再利用しない。
        save_index(ws, index)
        folder = work_dir(ws, work_id)
        if intake is None:
            skip = (done and source == "command") or source in ("reservation", "routine")
            intake = "skipped" if skip else "pending"
        state = {
            "work_id": work_id, "name": workspace["name"], "workspace": workspace["name"],
            "request": text, "done_condition": done, "source": source, "label": label, "issue": issue,
            "status": "active", "created": iso(ts), "last_wake": None, "next_wake": None, "wakes": {},
            "inflight": None, "questions": [], "approvals": [], "held": [], "seq": 0,
            "intake": {"status": intake, "question": None}, "seen_comment_ids": [],
            "acceptance_checks": acceptance_checks,
        }
        if pattern_candidate_id is not None:
            state["pattern_candidate_id"] = pattern_candidate_id
        if pattern is not None:
            state["pattern"] = pattern
        if discovery_origin is not None:
            state["discovery_origin"] = discovery_origin
        with locked(folder):
            for name in ("inbox", "outbox", "notes", "inflight"):
                (folder / name).mkdir()
            save_state(folder, state)
        works[work_id] = work_entry(state)
        save_index(ws, index)
        return work_id, True


def indexed_works(index: dict) -> list[dict]:
    return sorted(index["works"].values(), key=lambda entry: int(entry["id"][1:]))


def issue_display(issue: dict) -> str:
    return issue.get("url") or f"{issue['project']}#{issue['iid']}"


def work_line(entry: dict) -> str:
    details = [entry["source"], entry["label"]]
    if entry["issue"]:
        details.append(issue_display(entry["issue"]))
    suffix = "・".join(detail for detail in details if detail)
    return f"{entry['id']}  [{entry['status']}]  {entry['summary']}" + (f"（{suffix}）" if suffix else "")


def usage_error(message: str) -> int:
    print(message, file=sys.stderr)
    return EXIT_USAGE


def indexed_work_folder(ws: Path, entry: dict) -> Path:
    folder = ws / WORK / entry["storage"]
    archived = ws / WORK / "archive" / entry["id"]
    # 移動後、索引の保存前に中断した場合も状態を参照できるようにする。
    return archived if not folder.is_dir() and archived.is_dir() else folder


def load_work_state(folder: Path) -> dict | None:
    return state_store.rebuild(folder, metadata=folder) or read_json(folder / "state.json", None)


def update_work(ws: Path, work_id: str, operation: str, issue: dict | None) -> None:
    with locked(ws):
        index = load_index(ws)
        entry = index["works"].get(work_id)
        if entry is None:
            raise ValueError(f"仕事が見つかりません: {work_id}")
        folder = indexed_work_folder(ws, entry)
        if not folder.is_dir():
            raise ValueError(f"仕事のフォルダが見つかりません: {work_id}")
        archived = ws / WORK / "archive" / work_id
        with locked(folder):
            state = load_work_state(folder)
            if state is None:
                raise ValueError(f"仕事の状態が見つかりません: {work_id}")
            if operation == "bind":
                key = issue_key(issue)
                if any(issue_key(ref) not in (None, key) for ref in (entry["issue"], state.get("issue"))):
                    raise ValueError(f"既に別の issue が結び付いています: {work_id}")
                for other_id, other in index["works"].items():
                    if other_id != work_id and issue_key(other["issue"]) == key:
                        raise ValueError(f"既に別の仕事に結び付いている issue です: {other_id}")
                entry.update(issue=issue, issue_state="open")
                save_index(ws, index)
                state.update(issue=issue, issue_state="open")
                save_state(folder, state, metadata=folder)
                return
            elif state["status"] != "done":
                raise ValueError(f"完了した仕事だけをアーカイブできます: {work_id}")
    # 仕事ロックが元の場所から消えてから、配送や bind を止めて移動する。
    with locked(ws):
        index = load_index(ws)
        entry = index["works"][work_id]
        if entry["storage"] != f"works/{work_id}":
            return
        folder = indexed_work_folder(ws, entry)
        if folder != archived:
            archived.parent.mkdir(exist_ok=True)
            folder.rename(archived)
        entry.update(storage=f"archive/{work_id}", status="done")
        save_index(ws, index)


def resolve_send(ws: Path, work_id: str, result: str, ts: float) -> None:
    """結果不明の返信送信について、人が確かめた結果を記録し、仕事を起こす。"""
    with locked(ws):
        index = load_index(ws)
        entry = index["works"].get(work_id)
        if entry is None:
            raise ValueError(f"仕事が見つかりません: {work_id}")
        folder = indexed_work_folder(ws, entry)
        with locked(folder):
            state = load_work_state(folder)
            if state is None:
                raise ValueError(f"仕事の状態が見つかりません: {work_id}")
            send = state.get("reply_send") or {}
            if send.get("status") != "unknown":
                raise ValueError(f"結果不明の返信送信はありません: {work_id}")
            if result == "sent":
                send["status"] = "sent"
                text = "前回の返信送信は届いていたことを確認しました"
            else:
                state.pop("reply_send", None)
                text = "前回の返信送信は届いていなかったことを確認しました。必要なら返信を作り直してください"
            append_journal(folder, {"kind": "reply", "result": f"resolved-{result}",
                                    "branch": send.get("branch")}, ts)
            put_event(folder, state, {"from": "goalie", "text": text}, ts)
            save_state(folder, state, metadata=folder)


def record_acceptance_check(ws: Path, work_id: str, check_id: str, result: str,
                            note: str | None, ts: float) -> None:
    if not WORK_ID_RE.fullmatch(work_id):
        raise ValueError(f"仕事 ID の形式が不正です: {work_id}")
    if not re.fullmatch(r"c[1-9][0-9]*", check_id):
        raise ValueError(f"確認項目 ID の形式が不正です: {check_id}")
    if result not in ("pass", "fail", "na"):
        raise ValueError(f"判定は pass、fail、na のいずれかを指定してください: {result}")
    if note is not None and (not note.strip() or note.splitlines() != [note]):
        raise ValueError("--note は空でない一行で指定してください")
    with locked(ws):
        entry = load_index(ws)["works"].get(work_id)
        if entry is None:
            raise ValueError(f"仕事が見つかりません: {work_id}")
        folder = indexed_work_folder(ws, entry)
        with locked(folder):
            state = load_work_state(folder)
            if state is None:
                raise ValueError(f"仕事の状態が見つかりません: {work_id}")
            check = next((item for item in state.get("acceptance_checks", []) if item["id"] == check_id), None)
            if check is None:
                raise ValueError(f"確認項目が見つかりません: {work_id} {check_id}")
            check.update(status=result, note=note, checked_at=iso(ts))
            append_journal(folder, {"kind": "acceptance-check", "check_id": check_id,
                                    "result": result, "note": note}, ts)
            save_state(folder, state, metadata=folder)


def cmd_work(a) -> int:
    ws = Path(a.dir)
    if not is_workspace(ws):
        hint = old_layout_hint(ws)
        return usage_error(f"ワークスペースではありません: {ws}" + (f"\n{hint}" if hint else ""))
    try:
        if a.operation == "list":
            for entry in indexed_works(load_index(ws)):
                print(work_line(entry))
        elif a.operation == "add":
            issue = parse_issue_ref(a.issue) if a.issue is not None else None
            source, intake, pattern = a.source, a.intake, None
            if source not in WORK_SOURCES:
                return usage_error(f"--source は次のいずれかを指定してください: {', '.join(WORK_SOURCES)}")
            if source == "reservation" and a.reservation_file is None:
                return usage_error("--source reservation には --reservation-file が必要です")
            if a.reservation_file is not None:
                if a.text is not None:
                    return usage_error("依頼文と --reservation-file は同時に指定できません")
                try:
                    pattern = json.loads(Path(a.reservation_file).read_text(encoding="utf-8-sig"))
                except (OSError, ValueError) as e:
                    return usage_error(f"予約ファイルを読めません: {e}")
                errors = validate_pattern(pattern)
                if errors:
                    return usage_error("\n".join(errors))
                pattern = {"form": "free", "send_permission": "confirm", **pattern, "status": "registered"}
                conditions = " / ".join(" ".join(b["condition"].split()) for b in pattern["branches"])
                text = f"{reservation_summary(pattern)}（想定分岐: {conditions}）"
                source, intake = "reservation", "skipped"
            else:
                text = (a.text or "").strip()
                if not text or a.text.splitlines() != [a.text]:
                    return usage_error("依頼は空でない一行で指定してください")
            work_id, created = _register_work(ws, text, now_ts(), source=source, done=a.done,
                                              label=a.label, issue=issue, intake=intake, pattern=pattern,
                                              checks=a.check)
            print(work_id if created else f"{work_id}（同じ issue の仕事が既にあります）")
        elif a.operation == "check":
            record_acceptance_check(ws, a.id, a.check_id, a.result, a.note, now_ts())
            print(f"{a.id} {a.check_id}: {a.result} を記録しました")
        elif a.operation == "resolve-send":
            if not WORK_ID_RE.fullmatch(a.id):
                return usage_error(f"仕事 ID の形式が不正です: {a.id}")
            resolve_send(ws, a.id, a.result, now_ts())
            print(f"{a.id}: 返信送信の照合を記録しました")
        else:
            if not WORK_ID_RE.fullmatch(a.id):
                return usage_error(f"仕事 ID の形式が不正です: {a.id}")
            issue = parse_issue_ref(a.issue) if a.operation == "bind" else None
            update_work(ws, a.id, a.operation, issue)
    except ValueError as e:
        return usage_error(str(e))
    return EXIT_OK


def workspace_status(ws: Path) -> int:
    policy, ts = load_policy(ws), now_ts()
    try:
        with locked(ws):
            index = load_index(ws)
            entries = indexed_works(index)
            print(f"ワークスペース: {read_json(ws / WORK / 'workspace.json', {})['name']}（仕事 {len(entries)} 件）")
            labels = Counter()
            statuses = Counter()
            for entry in entries:
                print(work_line(entry))
                label = entry["label"] or "ラベルなし"
                labels[label, entry["status"]] += 1
                statuses[entry["status"]] += 1
                folder = indexed_work_folder(ws, entry)
                state = load_work_state(folder)
                if (state is None or state.get("status") != entry["status"]
                        or state.get("issue") != entry["issue"]
                        or folder != ws / WORK / entry["storage"]):
                    print(f"  不整合: {entry['id']}")
                if state is None:
                    continue
                pending = sum(x.get("status") == "pending" for x in state.get("approvals") or [])
                unanswered = sum(not q.get("answer") for q in state.get("questions") or [])
                nxt = state.get("next_wake")
                next_wake = iso(float(nxt)) if nxt is not None else "返事が来たとき"
                inbox = len(sorted_files(folder / "inbox", ".json"))
                running = "はい" if state.get("inflight") else "いいえ"
                print(f"  返事待ちの質問: {unanswered} 件、承認待ち: {pending} 件、次に起きる: {next_wake}、"
                      f"届いている出来事: {inbox} 件、取りかかり中: {running}")
                print(f"  起きた回数: {wake_usage(state, policy, ts)}")
                checks = state.get("acceptance_checks", [])
                if checks:
                    counts = Counter(check["status"] for check in checks)
                    print(f"  確認: {counts['pass']}/{len(checks)} 合格"
                          f"（未判定{counts['pending']}、fail {counts['fail']}、na {counts['na']}）")
            works_dir = work_dir(ws, "")
            if works_dir.is_dir():
                for folder in sorted(works_dir.iterdir()):
                    if (folder.is_dir() and WORK_ID_RE.fullmatch(folder.name)
                            and folder.name not in index["works"]):
                        print(f"索引に無い仕事フォルダ: {folder.name}（次の work add で索引へ復元されます）")
        pending = sum(row["status"] == "pending" for row in load_pattern_candidates(ws))
    except ValueError as e:
        return usage_error(str(e))
    print("ラベル別: " + ("、".join(f"{label} [{status}] {count} 件"
                                    for (label, status), count in sorted(labels.items())) or "なし"))
    print("状態別: " + ("、".join(f"{status} {count} 件" for status, count in sorted(statuses.items())) or "なし"))
    if pending:
        print(f"パターン候補: {pending} 件（goalie proposal list --kind pattern で確認）")
    return EXIT_OK


# ---------------------------------------------------------------- event


def find_goal(root: Path, name: str) -> "Path | None":
    if not root.is_dir():
        return None
    for child in sorted(root.iterdir()):
        state = read_json(child / "state.json", None) if child.is_dir() else None
        if isinstance(state, dict) and state.get("name") == name:
            return child
    return None


def addressed(body: str) -> "tuple[str, str] | None":
    """1 行目が【名前】で始まるコメントなら (名前, 残りの本文)。"""
    m = re.match(r"^【([^\s【】]{1,40})】[ \t　]*(.*)$", body, re.S)
    if not m:
        return None
    return m.group(1), m.group(2).strip()


def find_approval(state: dict, aid: str) -> "dict | None":
    for entry in state.get("approvals") or []:
        if entry.get("id") == aid.lower():
            return entry
    return None


def answer_matches(answer: str, recommendation: str) -> bool:
    def normalize(text: str) -> str:
        text = unicodedata.normalize("NFKC", text).casefold().strip()
        return re.sub(r"[。．、，.!！?？,\s]+$", "", text)

    answer = normalize(answer)
    recommendation = normalize(recommendation)
    if answer == recommendation or answer.split(maxsplit=1)[:1] == [recommendation]:
        return True
    return bool(recommendation and answer.startswith(recommendation)
                and re.match(r"[\s。、,!?]", answer[len(recommendation):]))


def take_reply(d: Path, state: dict, policy: dict, author: str, text: str, base: dict, ts: float) -> str:
    """ハブの issue の返事を、承認・却下・質問への返事・ふつうの出来事のどれかとして受け取る。"""
    m = DECISION_RE.match(text)
    if m:
        verb, aid, why = m.group(1), m.group(2).lower(), m.group(3).strip()
        entry = find_approval(state, aid)
        approvers = [str(x) for x in (policy.get("approvers") or [])]
        if entry is None or entry.get("status") != "pending":
            put_event(d, state, {**base, "text": f"{verb} {aid}（該当する承認待ちはありません）"}, ts)
            return "unknown-approval"
        if approvers and author not in approvers:
            put_event(d, state, {**base, "text": f"{author} さんから {aid} の{verb}がありましたが、承認できる人ではないので受けていません"}, ts)
            return "not-approver"
        entry["decided_by"] = author
        entry["decided_at"] = iso(ts)
        if author != "policy":
            entry["recommendation_hit"] = verb == "承認"
            judgment = {"kind": "approval", "id": aid, "action": entry.get("action"),
                        "summary": entry.get("summary"),
                        "recommendation": entry.get("recommendation") or "実行する",
                        "decision": verb, "hit": entry.get("recommendation_hit"), "by": author}
            if reason := one_line(why):
                judgment["reason"] = reason
            if entry.get("criteria"):
                judgment["criteria"] = entry["criteria"]
            append_journal(d, judgment, ts)
        if verb == "承認":
            entry["status"] = "approved"      # 次の act が実行する
            return "approved"
        entry["status"] = "rejected"
        entry["note"] = why
        routines.on_rejected(state, entry, why)
        msg = f"{aid}（{entry.get('summary', '')}）は却下されました" + (f"。理由: {why}" if why else "")
        put_event(d, state, {**base, "text": msg}, ts)
        return "rejected"
    handled = routines.take_reply(d, state, policy, text, base, ts, routine_api(d))
    if handled:
        return handled
    m = ANSWER_RE.match(text)
    if m:
        qid, answer = m.group(1).lower(), m.group(2).strip()
        for q in state.get("questions") or []:
            if q.get("id") == qid:
                intake = state.get("work_id") and q.get("tag") == "intake"
                if intake and not answer:
                    break
                pending_pattern = (q.get("tag") == "pattern" and not q.get("answered_at")
                                   and (state.get("pattern") or {}).get("status") == "draft")
                judgment = {"kind": "question", "id": qid, "question": q.get("question"),
                            "recommendation": q.get("recommendation"), "answer": answer, "by": author}
                if q.get("criteria"):
                    judgment["criteria"] = q["criteria"]
                if q.get("answered_by") == "goalie-auto":
                    q["auto_answer"] = q["answer"]
                    q["overridden"] = True
                    judgment.update(result="override", auto_answer=q["auto_answer"])
                q["answer"] = answer
                q["answered_at"] = iso(ts)
                q["answered_by"] = author
                if intake:
                    state["intake"]["status"] = "done"
                if q.get("recommendation"):
                    q["recommendation_hit"] = answer_matches(answer, q["recommendation"])
                    judgment["hit"] = q.get("recommendation_hit")
                if pending_pattern:
                    if q.get("recommendation_hit"):
                        state["pattern"]["status"] = "registered"
                    else:
                        del state["pattern"]
                        append_journal(d, {"kind": "pattern", "result": "discarded",
                                           "question": qid, "why": f"登録を確認できなかった回答: {answer}"}, ts)
                append_journal(d, judgment, ts)
                if q.get("tag") == "reply-send":
                    take_reply_send_answer(d, state, q, answer, ts)
                put_event(d, state, {**base, "question": qid, "text": f"{qid} への返事: {answer}（質問: {q.get('question', '')}）"}, ts)
                return "answer"
    put_event(d, state, {**base, "text": text}, ts)
    return "event"


def append_judgment_test(d: Path, q: dict, body: str, expected: str, source: str, ts: float) -> None:
    if not body:
        # 旧データの質問など本文が無い場合は再生できないため蓄積しない。
        return
    branch = q.get("reply_branch")
    content = f"{branch or ''}\n{body}\n{expected}"
    ident = "jt" + hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]
    path = d / "judgment-tests.jsonl"
    if any(case.get("id") == ident for case in json_lines(path)):
        return
    case = {"id": ident, "at": iso(ts), "branch": branch, "body": body,
            "expected": expected, "source": source, "question": q["id"]}
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(case, ensure_ascii=False) + "\n")


def take_reply_send_answer(d: Path, state: dict, q: dict, answer: str, ts: float) -> None:
    row = {"kind": "reply", "branch": q.get("reply_branch")}
    latest = next((item for item in reversed(state["questions"]) if item.get("reply_result")), None)
    draft = state.get("reply_draft") or {}
    if q.get("reply_result") == "stopped":
        append_journal(d, {**row, "result": "stopped-answered", "answer": answer}, ts)
        if answer_matches(answer, "送る"):
            body = (draft.get("body") if latest is q else None) or q.get("reply_body")
            append_judgment_test(d, q, body or "", "send", "stopped-answered", ts)
        if latest is q:
            state.pop("reply_draft", None)      # 止めた下書きは回答をもって片付ける
        return
    if q.get("reply_result") != "draft":
        return
    if latest is not q:
        # 古い確認への回答は送信も集計もしない（新しい下書きが優先）。
        append_journal(d, {**row, "result": "stale", "answer": answer}, ts)
        return
    send = answer_matches(answer, "送る")
    if send and draft.get("body") and (state.get("reply_send") or {}).get("status") in (
            "sending", "queued", "unknown"):
        # 前回の送信の結果が確定するまで、新しい送信で上書きしない（下書きは残す）。
        append_journal(d, {**row, "result": "blocked", "answer": answer}, ts)
        return
    append_journal(d, {**row, "result": "confirmed" if send else "rejected"}, ts)
    if answer_matches(answer, "送らない"):
        append_judgment_test(d, q, draft.get("body") or "", "stop", "rejected-draft", ts)
    state.pop("reply_draft", None)
    if not send or not draft.get("body"):
        return
    body = draft["body"]
    state["reply_send"] = {"status": "queued", "branch": draft["branch"], "body": body,
                           "comment": reply_send_comment(state.get("pattern") or {}, body),
                           "at": iso(ts), "via": "confirmed"}


def comment_hash(text: str) -> str:
    return hashlib.sha256(" ".join(text.split()).encode()).hexdigest()


def history_rows(state: dict, key: str) -> list:
    rows = state.get(key)
    return rows if isinstance(rows, list) else []


def valid_timestamp(value) -> bool:
    return type(value) in (float, int) and 0 <= value < 253402300800  # 10000 年未満


def remember_sent_comment(state: dict, text: str, ts: float) -> None:
    """仕事の issue に出すコメントを覚える。返信の送信文にもなるので、本文には目印を付けない。"""
    rows = history_rows(state, "sent_comments")
    state["sent_comments"] = (rows + [{"hash": comment_hash(text), "ts": ts}])[-SENT_COMMENT_KEEP:]


def take_own_comment(state: dict, text: str, ts: float) -> bool:
    """自分が出したコメントが通知で戻ってきたものか。1 件につき 1 度だけ当てる。

    人と同じアカウントで投稿していることがあるので、投稿者ではなく本文で見分ける。
    承認・回答・完了の確認と読める本文は、人の返事を落とさないよう対象にしない。
    """
    body = text.strip()
    if DECISION_RE.match(body) or ANSWER_RE.match(body) or body.rstrip("。．！!") in REVIEW_CONFIRMATIONS:
        return False
    digest = comment_hash(text)
    rows = [row for row in history_rows(state, "sent_comments")
            if isinstance(row, dict) and valid_timestamp(row.get("ts"))
            and isinstance(row.get("hash"), str) and ts - row["ts"] < SENT_COMMENT_SEC]
    hit = next((row for row in rows if row["ts"] <= ts and row["hash"] == digest), None)
    if hit is not None:
        rows.remove(hit)
    state["sent_comments"] = rows
    return hit is not None


def deliver_work_event(ws: Path, text: str, base: dict, ts: float, *,
                       work_id: str | None = None, issue: dict | None = None) -> str | None:
    key = issue_key(issue)
    if issue is not None and not any(
        issue_key(entry["issue"]) == key for entry in load_index(ws)["works"].values()
    ):
        # 登録もワークスペースをロックするので、配送のロックを取る前に行う。
        register_work(ws, text, ts, source="issue", issue=issue)
    with locked(ws):
        index = load_index(ws)
        works = index["works"]
        if issue is not None:
            entry = next((entry for entry in works.values() if issue_key(entry["issue"]) == key), None)
            if entry is None:
                return None
        else:
            entry = works.get(work_id)
            if entry is None:
                raise ValueError(f"仕事が見つかりません: {work_id}")
        d = indexed_work_folder(ws, entry)
        if not d.is_dir():
            raise ValueError(f"仕事のフォルダが見つかりません: {entry['id']}")
        live = is_work_unit(d)
        with locked(d):
            state = load_state(d) if live else load_work_state(d)
            if state is None:
                raise ValueError(f"仕事の状態が見つかりません: {entry['id']}")
            comment_id = base.get("id")
            seen = state.get("seen_comment_ids", [])
            status = state["status"]
            if comment_id is not None and comment_id in seen:
                if status != entry["status"]:
                    sync_work_index(ws, d, state, ts)
                return None
            if comment_id is not None and take_own_comment(state, text, ts):
                state["seen_comment_ids"] = (seen + [comment_id])[-SEEN_COMMENT_KEEP:]
                append_journal(d, {"kind": "event", "result": "own-comment", "id": comment_id}, ts)
                save_state(d, state, metadata=d)
                return None
            if status == "done":
                result = "late"
                unhandled = entry.setdefault("unhandled", [])
                late = {"at": iso(ts), "comment_id": comment_id, "author": base["author"], "text": text[:200]}
                recorded = comment_id is not None and any(row["comment_id"] == comment_id for row in unhandled)
                if not recorded:
                    unhandled.append(late)
                    save_index(ws, index)
                journal = {"kind": "event", "result": result, **base, "text": late["text"]}
                if not recorded or not any(
                    row.get("kind") == "event" and row.get("result") == "late" and row.get("id") == comment_id
                    for row in json_lines(d / "journal.jsonl")
                ):
                    append_journal(d, journal, ts)
            elif status == "review" and text.strip().rstrip("。．！!") in REVIEW_CONFIRMATIONS:
                result = "done"
                state["status"] = "done"
                append_journal(d, {"kind": "event", "result": result, **base, "text": text}, ts)
            else:
                if status == "review":
                    state["status"] = "active"
                    put_event(d, state, {**base, "text": text}, ts)
                    result = "event"
                else:
                    result = take_reply(d, state, load_policy(d), base["author"], text, base, ts)
                state["last_event_ts"] = ts
            if comment_id is not None:
                state["seen_comment_ids"] = (seen + [comment_id])[-SEEN_COMMENT_KEEP:]
            save_state(d, state, metadata=d)
            if status == "review":
                sync_work_index(ws, d, state, ts)
            return result


def cmd_work_event(workspace: str | None, text: str, base: dict, ts: float, **target) -> int:
    work_id = target.get("work_id")
    if work_id is not None and not WORK_ID_RE.fullmatch(work_id):
        return usage_error(f"仕事 ID の形式が不正です: {work_id}")
    if not workspace or not is_workspace(Path(workspace)):
        return usage_error("仕事への配送には --dir または --workspace でワークスペースを指定してください")
    try:
        result = deliver_work_event(Path(workspace), text, base, ts, **target)
    except ValueError as e:
        return usage_error(str(e))
    if result is not None:
        print(f"受けました: {result}")
    return EXIT_OK


def cmd_event(a) -> int:
    ts = now_ts()
    if a.work is not None and a.change is not None:
        return usage_error("--work は --text または --file とともに指定してください")
    if a.change is not None:
        raw = a.change.strip()
        if not raw:
            return EXIT_OK                       # 変化が無かった回
        try:
            change = json.loads(raw)
        except json.JSONDecodeError:
            print("変化の JSON が読めません", file=sys.stderr)
            return EXIT_USAGE
        record = change.get("record") or {}
        if change.get("kind") != "appeared" or record.get("system"):
            return EXIT_OK
        issue = record.get("issue")
        if issue is None:
            issue = change.get("issue")
        if issue is not None:
            try:
                parsed_issue = parse_issue_ref(json.dumps(issue))
            except ValueError as e:
                return usage_error(str(e))
            text = str(record.get("body") or "").strip()
            if not text:
                return EXIT_OK
            author = (record.get("author") or {}).get("username") or ""
            base = {"from": "gitlab", "author": author, "id": record.get("id"), "issue": issue}
            return cmd_work_event(a.workspace or a.dir, text, base, ts, issue=parsed_issue)
        hit = addressed(str(record.get("body") or ""))
        if not hit or not (a.dir or a.root):
            return EXIT_OK
        name, text = hit
        d = Path(a.dir) if a.dir else find_goal(Path(a.root), name)
        if d is None or is_workspace(d):
            return EXIT_OK                       # 知らない名前（ほかの用途のコメント）
        author = (record.get("author") or {}).get("username") or ""
        with locked(d):
            state = load_state(d)
            if state.get("work_id"):
                return usage_error("仕事へのコメント配送には issue を指定してください")
            if state.get("name") != name:
                return EXIT_OK
            if not text:
                return EXIT_OK
            result = take_reply(d, state, load_policy(d), author,
                                text, {"from": "hub", "author": author, "id": record.get("id")}, ts)
            state["last_event_ts"] = ts
            if state.get("status") in ("done", "review"):
                state["status"] = "active"       # 終えた目標に話しかけたら、また動かす
            save_state(d, state)
        print(f"受けました: {result}")
        return EXIT_OK

    if not a.dir and not (a.work is not None and a.workspace):
        print("--text / --file では --dir を指定してください", file=sys.stderr)
        return EXIT_USAGE
    text = Path(a.file).read_text(encoding="utf-8-sig") if a.file else (a.text or "")
    if not text.strip():
        print("出来事の本文が空です", file=sys.stderr)
        return EXIT_USAGE
    if a.work is not None:
        base = {"from": a.source, "author": ""}
        return cmd_work_event(a.workspace or a.dir, text.strip(), base, ts, work_id=a.work)
    d = Path(a.dir)
    with locked(d):
        state = load_state(d)
        if state.get("work_id"):
            return usage_error("仕事への直接配送にはワークスペースと --work を指定してください")
        path = put_event(d, state, {"from": a.source, "text": text.strip()}, ts)
        state["last_event_ts"] = ts
        if state.get("status") in ("done", "review"):
            state["status"] = "active"
        save_state(d, state)
    print(f"置きました: {path.name}")
    return EXIT_OK


# ---------------------------------------------------------------- tick


def job_busy(d: Path) -> bool:
    """この目標の依頼が受け箱で待っているか、取りかかられているか。"""
    ws = workspace_root(d)
    label = job_label_for(d.name) if ws is not None else JOB_LABEL
    for sub in ("pending", "running", "dispatched"):
        folder = (ws or d) / JOB_BOX / sub
        if any(p.stem.endswith("-" + label) for p in sorted_files(folder, ".md")):
            return True
    return False


def restore_inflight(d: Path, state: dict) -> "list[Path]":
    """取りかかり中だった出来事を inbox に戻す。"""
    held = meta_path(d) / "inflight"
    moved = []
    for p in sorted_files(held, ".json"):
        target = d / "inbox" / p.name
        os.replace(p, target)
        moved.append(target)
    state["inflight"] = None
    return moved


def wake_reasons(d: Path, state: dict, ts: float) -> "list[str]":
    reasons = []
    if not state.get("last_wake"):
        reasons.append("start")
    if sorted_files(d / "inbox", ".json"):
        reasons.append("events")
    nxt = state.get("next_wake")
    if nxt is not None and float(nxt) <= ts and state.get("status") == "active":
        reasons.append("due")
    if state.get("status") == "done":
        return []
    if state.get("status") == "review":
        return [r for r in reasons if r == "events"]
    return reasons


def waiting_context(state: dict) -> str:
    """本人待ちで再利用できる準備を、日付・起動・自動メモとは独立に識別する。"""
    questions = [q["id"] for q in state.get("questions", []) if not q.get("answered_at")]
    approvals = [a["id"] for a in state.get("approvals", []) if a.get("status") == "pending"]
    if not questions and not approvals:
        return ""
    data = [questions, approvals, state.get("last_event_ts"), state.get("acceptance_checks")]
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def proactive_reason(state: dict, policy: dict, ts: float) -> "list[str]":
    """起こす理由が無いとき、手の空いた時間の調べもの（読み取りだけ）をさせるか。"""
    limit = int(policy.get("proactive_per_day") or 0)
    if limit <= 0 or state.get("status") != "active" or not state.get("last_wake") or state.get("routine"):
        return []
    waiting = waiting_context(state)
    if waiting and (waiting == state.get("prepared_waiting") or (state.get("reply_send") or {}).get("status") == "unknown"):
        return []
    if int((state.get("proactive") or {}).get(today(ts)) or 0) >= limit:
        return []
    if in_quiet(str(policy.get("quiet_hours") or ""), ts):
        return []
    idle = float(policy.get("proactive_idle_min") or 0) * 60
    last = max(float(state.get("last_wake_ts") or 0), float(state.get("last_event_ts") or 0))
    if ts - last < idle:
        return []                                 # 利用者とのやりとりが最近あった
    nxt = state.get("next_wake")
    if nxt is not None and float(nxt) - ts < idle:
        return []                                 # もうすぐ起きる予定がある
    return ["proactive"]


def read_notes(d: Path, limit: int = NOTE_LINES) -> "list[str]":
    lines: list[str] = []
    for p in reversed(sorted_files(d / "notes", ".md")):
        part = [ln for ln in p.read_text(encoding="utf-8-sig").splitlines() if ln.strip()]
        lines = [f"{p.stem} {ln}" for ln in part] + lines
        if len(lines) >= limit:
            break
    return lines[-limit:]


def level_of(policy: dict, action: str, prop: dict) -> str:
    """作用の段（auto / ask / deny）。知らない作用・登録していないコマンドは deny。"""
    if action not in KNOWN_ACTIONS:
        return "deny"
    if action == "run":
        spec = (policy.get("commands") or {}).get(str(prop.get("name") or ""))
        if not isinstance(spec, dict) or not spec.get("run"):
            return "deny"
        level = spec.get("level", "ask")
    else:
        level = (policy.get("actions") or {}).get(action, "deny")
    return level if level in LEVELS else "deny"


def one_line(text, limit: int = JUDGMENT_REASON_LIMIT) -> str:
    """依頼文の 1 行に載せる形（改行で見出しや箇条書きを作らせない）。"""
    return " ".join(str(text or "").split())[:limit]


def collect_judgments(folders, *, distinguish_people=False) -> list[dict]:
    """人が決めた承認と質問の回答。journal を優先し、そこに無い項目を state で補う。"""
    judgments = {}
    for folder in folders:
        state = (state_store.rebuild(folder) or read_json(folder / "state.json", None) or {})
        common = {"work": state.get("work_id") or folder.name,
                  "visibility": "private" if is_private_work(state) else "public"}
        saved = {("question", q.get("id")): q for q in state.get("questions") or []}
        saved.update({("approval", entry.get("id")): entry for entry in state.get("approvals") or []})

        def judgment(kind, ident, text, decision, recommendation, hit, at, row):
            entry = saved.get((kind, ident)) or {}
            proposal = entry.get("proposal") or {}
            author = row.get("by") or entry.get("decided_by") or entry.get("answered_by")
            return {
                **({"author": author} if distinguish_people else {}),
                **common, "kind": kind, "id": ident, "text": text, "decision": decision,
                "recommendation": recommendation, "hit": hit, "at": at,
                "action": row.get("action") or entry.get("action") or "",
                "reason": one_line(row.get("reason") if kind == "approval" and row.get("reason")
                                   else entry.get("note") if entry.get("status") == "rejected" else ""),
                "options": list(entry.get("options") or []),
                "detail": one_line(proposal.get("body") or proposal.get("input") or proposal.get("why")),
                "criteria": list(row.get("criteria") or entry.get("criteria") or []),
            }

        for row in json_lines(folder / "journal.jsonl"):
            kind = row.get("kind")
            if kind == "question" and "answer" in row and row.get("by") != "goalie-auto":
                text, decision = row.get("question"), row["answer"]
            elif kind == "approval" and "decision" in row and row.get("by") != "policy":
                text, decision = row.get("summary"), row["decision"]
            else:
                continue
            ident = row.get("id")
            judgments[folder, kind, ident] = judgment(
                kind, ident, text, decision, row.get("recommendation"), row.get("hit"), row.get("at"), row)
        for q in state.get("questions") or []:
            if "answer" in q and q.get("answered_by") != "goalie-auto":
                judgments.setdefault((folder, "question", q["id"]), judgment(
                    "question", q["id"], q.get("question"), q["answer"], q.get("recommendation"),
                    q.get("recommendation_hit"), q.get("answered_at"), {}))
        for entry in state.get("approvals") or []:
            if entry.get("decided_by") and entry["decided_by"] != "policy":
                judgments.setdefault((folder, "approval", entry["id"]), judgment(
                    "approval", entry["id"], entry.get("summary"),
                    "却下" if entry.get("status") == "rejected" else "承認",
                    entry.get("recommendation") or "実行する", entry.get("recommendation_hit"),
                    entry.get("decided_at"), {}))
    return list(judgments.values())


def is_private_work(state: dict) -> bool:
    origin = state.get("discovery_origin")
    return isinstance(origin, dict) and origin.get("visibility") == "private"


def find_precedents(d: Path, state: dict, policy: dict, events: list[dict]) -> list[dict]:
    delegation = policy.get("delegation") or {}
    limit = int(delegation.get("precedent_limit", 3) or 0)
    if limit <= 0:
        return []
    ws = workspace_root(d)
    folders = [indexed_work_folder(ws, entry) for entry in load_index(ws)["works"].values()] if ws else [d]
    judgments = collect_judgments(folders)
    query = "\n".join([state.get("request") or state.get("name") or "",
                       *(event.get("text") or "" for event in events)])
    idf, _ = discovery.semantic_vectors(
        {"kind": "", "summary": text, "locations": []}
        for text in [query, *(row["text"] or "" for row in judgments)]
    )
    candidates = []
    for row in judgments:
        score = discovery.semantic_similarity(row["text"] or "", query, idf)
        if score >= PRECEDENT_MIN_SIMILARITY:
            candidates.append((score, row))
    candidates.sort(key=lambda item: (item[1]["hit"] is not False, -item[0]))
    return [row for _, row in candidates[:limit]]


def add_criteria_prompt(out: list[str], d: Path, state: dict, policy: dict, events: list[dict]) -> None:
    """承認済みの判断基準を前例の前に載せ、載せた ID を state に残す。読めなければ載せずに続ける。"""
    import criteria
    state.pop("criteria_shown", None)
    ws = workspace_root(d)
    if ws is None:
        return
    try:
        enabled, limit = criteria.config(policy)
        if not enabled or not limit or not criteria.folder(ws).is_dir():
            return
        judgments = collect_judgments(indexed_work_folder(ws, entry) for entry in load_index(ws)["works"].values())
        query = "\n".join([state.get("request") or "", *(event.get("text") or "" for event in events)])
        selected = criteria.select(ws, judgments, query, is_private_work(state), limit, PRECEDENT_MIN_SIMILARITY)
    except (ValueError, OSError) as error:
        criteria.warn(error)
        return
    if selected:
        state["criteria_shown"] = [row["id"] for row in selected]
        out.extend(criteria.prompt_lines(selected))


def followed_criteria(state: dict, prop: dict) -> list[str]:
    """提案が従ったと書いた判断基準のうち、この回の依頼文に載せたもの。"""
    named = prop.get("criteria")
    return [ident for ident in state.get("criteria_shown") or [] if ident in named] if isinstance(named, list) else []


def sourced_work_judgments(ws: Path, *, distinguish_people=False) -> list[dict]:
    """出典を今も確認できる仕事だけを聞き取りに使う。"""
    folders = [indexed_work_folder(ws, entry) for entry in indexed_works(load_index(ws))]
    eligible = (folder for folder in folders
                if (state := load_work_state(folder)) and work_source_status(state) == "ok")
    return collect_judgments(eligible, distinguish_people=distinguish_people)


def comparable_judgments(ws: Path, *, distinguish_people=False) -> list[dict]:
    """割れた組を探す材料。出典を確かめられない仕事と提案、人が決めていない提案は除く。"""
    rows = sourced_work_judgments(ws, distinguish_people=distinguish_people)
    cache = {}
    for row in proposal_queue(ws):
        decision = row.get("decision") or {}
        if row["status"] == "pending" or not decision.get("by") or decision["by"] == "policy":
            continue
        visibility, status = proposal_sources(ws, row, cache)
        if status == "ok":
            rows.append({**({"author": decision["by"]} if distinguish_people else {}),
                         "work": "提案", "kind": "proposal", "id": row["id"], "text": row.get("title"),
                         "decision": "採用" if row["status"] == "approved" else "見送り",
                         "recommendation": "", "hit": None, "at": decision.get("at"), "action": "",
                         "reason": one_line(decision.get("reason")), "options": [],
                         "detail": one_line(row.get("why")), "criteria": [], "visibility": visibility})
    return rows


def pattern_candidates_path(ws: Path) -> Path:
    return discovery.index_dir(ws) / "pattern-candidates.json"


def load_pattern_candidates(ws: Path) -> list[dict]:
    path = pattern_candidates_path(ws)
    if path.is_symlink():
        raise ValueError("パターン候補ストアにシンボリックリンクは使えません")
    return read_json(path, {"candidates": []})["candidates"]


def save_pattern_candidates(ws: Path, rows: list[dict]) -> None:
    path = pattern_candidates_path(ws)
    if path.with_name(path.name + ".tmp").is_symlink():
        raise ValueError("パターン候補の一時ファイルにシンボリックリンクは使えません")
    write_json(path, {"candidates": rows})


def add_pattern_candidates(ws: Path, candidates: list[dict]) -> list[dict]:
    if not candidates:
        return []
    with locked(ws, name="pattern-candidates.lock"):
        rows = load_pattern_candidates(ws)
        fingerprints = {row["fingerprint"] for row in rows}
        added = []
        for row in candidates:
            fingerprint = row["fingerprint"]
            if fingerprint not in fingerprints:
                added.append(row)
                fingerprints.add(fingerprint)
        if added:
            save_pattern_candidates(ws, rows + added)
        return added


def judgment_clusters(judgments: list[dict], *, same_answer: bool):
    """返信予約では同じ回答だけを束ね、聞き取りでは同じ場面の反例も残す。"""
    _, vectors = discovery.semantic_vectors(
        {"kind": "", "summary": row["text"] or "", "locations": []} for row in judgments
    )
    by_text = {row["text"]: vector for row, vector in zip(judgments, vectors)}
    remaining = sorted(
        (row for row in judgments if nonblank(row["text"]) and nonblank(row["decision"])),
        key=lambda row: (row["work"], row["kind"], str(row["id"] or "")),
    )
    while remaining:
        representative, *others = remaining
        situation, response = representative["text"], representative["decision"]
        cluster = [representative]
        remaining = []
        for row in others:
            if ((not same_answer or row["decision"] == response)
                    and discovery._semantic_cosine(by_text[row["text"]], by_text[situation])
                    >= discovery.SEMANTIC_GROUP_THRESHOLD):
                cluster.append(row)
            else:
                remaining.append(row)
        yield cluster


def detect_pattern_candidates(ws: Path, ts: float) -> list[dict]:
    folders = [indexed_work_folder(ws, entry) for entry in load_index(ws)["works"].values()]
    candidates = []
    for cluster in judgment_clusters(collect_judgments(folders), same_answer=True):
        situation, response = cluster[0]["text"], cluster[0]["decision"]
        if len(cluster) < PATTERN_DISCOVERY_MIN_COUNT:
            continue
        fingerprint = hashlib.sha256(f"{' '.join(situation.split())}\n{response}".encode()).hexdigest()
        candidates.append({
            "id": "pc" + fingerprint[:16], "kind": "pattern", "status": "pending",
            "situation": situation, "response": response, "count": len(cluster),
            "refs": [{key: row[key] for key in ("work", "kind", "id")} for row in cluster],
            "fingerprint": fingerprint, "created_at": iso(ts), "decision": None, "work_id": None,
        })
    return add_pattern_candidates(ws, candidates)


def detect_form_candidates(ws: Path, ts: float) -> list[dict]:
    delegation = load_policy(ws).get("delegation") or {}
    min_count = max(PATTERN_DISCOVERY_MIN_COUNT + 1, int(delegation.get("pattern_graduation_min_count", 5)))
    min_rate = float(delegation.get("pattern_graduation_min_rate", 0.8))
    candidates = []
    for entry in indexed_works(load_index(ws)):
        work_id = entry["id"]
        folder = indexed_work_folder(ws, entry)
        state = load_work_state(folder) or {}
        pattern = state.get("pattern") or {}
        if pattern.get("status") != "registered" or pattern.get("form", "free") != "free":
            continue
        processed, hits = pattern_graduation_counts(list(json_lines(folder / "journal.jsonl")))
        if processed < min_count or hits / processed < min_rate:
            continue
        fingerprint = hashlib.sha256(f"form:{work_id}".encode()).hexdigest()
        candidates.append({
            "id": "pf" + fingerprint[:16], "kind": "form", "status": "pending",
            "situation": reservation_summary(pattern), "response": "ステートマシン形式への変換",
            "processed": processed, "rate": hits / processed,
            "refs": [{"work": work_id, "kind": "pattern", "id": work_id}],
            "fingerprint": fingerprint, "created_at": iso(ts), "decision": None, "work_id": work_id,
        })
    return add_pattern_candidates(ws, candidates)


def add_precedent_prompt(out: list[str], precedents: list[dict], state: dict) -> None:
    if not precedents:
        return
    out.extend(["", "## 過去の判断（前例）"])
    for row in precedents:
        match = {False: "（推奨と相違）", True: "（推奨どおり）"}.get(row["hit"], "")
        # 理由は自由記述なので、非共有の仕事のものはほかの共有の仕事へ持ち出さない
        shown = row["visibility"] != "private" or is_private_work(state)
        reason = f" / 理由: {row['reason']}" if row["reason"] and shown else ""
        out.append(f"- [{row['work']} {row['id']}] {row['text']} / 推奨: {row['recommendation'] or 'なし'}"
                   f" / 人の判断: {row['decision']}{match}{reason}")
    out.extend([
        "前例に従う場合は、前例の ID と理由を note か hub.comment に書いてください。",
        "前例と違う判断をするときは、通常どおり ask を出してください。",
        "前例は act の承認段（auto / ask / deny）を変えません。",
    ])


def build_prompt(d: Path, state: dict, policy: dict, events: "list[dict]", reasons: "list[str]", ts: float) -> str:
    goal = (d / "goal.md").read_text(encoding="utf-8-sig").strip() if (d / "goal.md").exists() else "（goal.md がありません）"
    name = state["name"]
    out = []
    out.append(f"あなたは目標「{name}」を、何日かかけて進めるエージェントです。今回起きた理由: {', '.join(reasons)}。")
    out.append(f"いまは {iso(ts)} です。作業フォルダはこのプロジェクトのフォルダです。")
    out.append("")
    out.append("## 目標（goal.md）")
    out.append(goal)
    add_prompt_context(out, d, state, events)
    add_precedent_prompt(out, find_precedents(d, state, policy, events), state)
    out.extend(routines.prompt_section(d, state, policy, events))
    add_proactive_prompt(out, reasons)
    add_method_prompt(out, policy, "目標", "outbox/")
    out.append("")
    out.append(f"利用者は、ハブの issue に「【{name}】」で始まるコメントを書いて返事をします。返事は次の出来事として届きます。")
    out.append("wait を書かなければ、次は返事が来るまで起きません。")
    return "\n".join(out) + "\n"


def add_prompt_context(out: list[str], d: Path, state: dict, events: list[dict]) -> None:
    out.append("")
    out.append("## 新しい出来事")
    if events:
        for e in events:
            who = f"{e.get('author')} さん" if e.get("author") else e.get("from", "")
            out.append(f"- {e.get('at', '')} {who}: {e.get('text', '')}")
    else:
        out.append("- なし")
    out.append("")
    out.append("## 自分のメモ（直近）")
    notes = read_notes(d)
    if notes:
        out.extend(f"- {n}" for n in notes)
    else:
        out.append("- なし")
    open_qs = [q for q in state.get("questions") or [] if not q.get("answer")]
    if open_qs:
        out.append("")
        out.append("## 返事を待っている質問")
        out.extend(f"- {q['id']} {q.get('question', '')}" for q in open_qs[-QUESTION_KEEP:])
    pending = [x for x in state.get("approvals") or [] if x.get("status") in ("pending", "approved")]
    if pending:
        out.append("")
        out.append("## 承認を待っている提案（同じものを出し直さない）")
        out.extend(f"- {x['id']} {x.get('summary', '')}（{x.get('status')}）" for x in pending)


def add_proactive_prompt(out: list[str], reasons: list[str], *, subject="目標", notes="notes/", proposals="outbox/") -> None:
    out.append("")
    if reasons == ["proactive"]:
        out.append("## 今回は調べものの回")
        out.append(f"利用者はいまこの{subject}に触れていません。手が空いた時間に、読むだけで進められることを調べます。")
        out.append(f"- 読むのはこのフォルダと、許された資料だけ。ファイルを作ってよいのは {notes} と {proposals} だけ。")
        out.append("- 書ける提案は メモ（note）・質問（ask）・次に起きる時刻（wait）だけ。報告・コマンド・完了は書かない（書いても捨てられる）。")
        out.append("- 本人の回答待ちなら、どの回答でも必要な未確認事項を1つだけ調べ、根拠をメモする。回答を推定しない。")
        out.append("- 調べることが無ければ、メモを 1 件だけ書いて終える。")
        out.append("")


def add_method_prompt(out: list[str], policy: dict, subject: str, proposals: str) -> None:
    out.append("## やり方")
    out.append(f"1. {subject}とメモと出来事を読み、今回進められることを進める。調べる・下書きを作るのはこのフォルダの中で行う。")
    out.append(f"2. 外へは何も書かない（メール・チャット・issue・push などは直接しない）。外へ出したいことは提案として {proposals} に書く。")
    out.append(f"3. 終える前に、{proposals} に JSON のファイルを 1 件以上書く（1 件 1 ファイル、名前は 01.json, 02.json …）。")
    out.append("")
    out.append("書ける提案:")
    out.append('- メモ: {"kind": "note", "body": "次に読むべきは仕様書の 3 章"}')
    hub = level_of(policy, "hub.comment", {})
    if hub != "deny":
        note = "" if hub == "auto" else "（利用者の承認のあとで書かれる）"
        out.append('- 利用者への報告: {"kind": "act", "action": "hub.comment", "body": "下書きを drafts/plan.md に置きました", "why": "報告する理由"}' + note)
    commands = {k: v for k, v in (policy.get("commands") or {}).items()
                if level_of(policy, "run", {"name": k}) != "deny"}
    if commands:
        out.append('- 登録したコマンドを動かす: {"kind": "act", "action": "run", "name": "<名前>", "input": "コマンドの標準入力に渡す文", "why": "動かす理由"}')
        out.append("  動かせるコマンド:")
        for k, v in commands.items():
            when = "すぐ動く" if level_of(policy, "run", {"name": k}) == "auto" else "利用者が承認してから動く"
            out.append(f"  - {k}: {v.get('description', '')}（{when}。結果は次の出来事として届く）")
    out.append('- 利用者への質問: {"kind": "ask", "question": "A と B のどちらで進めますか", "options": ["A", "B"], "recommendation": "B", "reason": "作業時間が短いため"}')
    out.append("  質問には必ず推奨する選択肢と理由1行を付けてください。")
    out.append("  承認を頼む作用には理由（why）を付けてください。")
    out.append('- 次に起きる時刻: {"kind": "wait", "until": "2026-11-25T09:00", "why": "先方の返事待ち"}')
    out.append('- 完了の報告: {"kind": "done", "evidence": ["drafts/plan.md に完了の条件の 3 点を書いた"]}')


def add_reservation_prompt(out: list[str], ws: Path, pattern: dict, texts: list[str], policy: dict) -> None:
    branches = pattern["branches"]
    out.extend(["", "## 返信予約",
                "対象: " + json.dumps(pattern["target"], ensure_ascii=False),
                "想定分岐: " + json.dumps(branches, ensure_ascii=False),
                "アレンジ範囲: " + json.dumps(pattern.get("arrange", {}), ensure_ascii=False)])
    if can_auto_send(pattern) and reply_channel_allowed(policy, pattern["target"].get("channel")):
        out.append("このパターンは範囲内の返信を自動送信します")
    else:
        out.append("このパターンは送信前に人の確認が入ります")
    form = pattern["form"]
    if form == "free":
        out.append("自由対応（free）: 分岐の意図・骨格に沿い、アレンジ範囲内で返信を整えてください。")
    else:
        definition = ws.resolve() / ".statemachine" / pattern["machine"] / "workflow.yaml"
        out.append(f"ステートマシン定義: {definition.as_posix()}")
        if form == "state-machine":
            out.append("ステートマシン形式: 定義に従い、状態遷移と遷移条件どおり進めてください。")
        else:
            out.append("混成形式（hybrid）: 大きな流れは定義に従い、各状態の処理はアレンジ範囲と共通 policy の内側で判断してください。")

    conditions = [b["condition"] for b in branches]
    idf, _ = discovery.semantic_vectors(
        {"kind": "", "summary": text, "locations": []} for text in conditions + texts
    )
    scores = [(b["key"], max(discovery.semantic_similarity(text, b["condition"], idf) for text in texts))
              for b in branches]
    candidates = sorted((item for item in scores if item[1] > 0), key=lambda item: -item[1])[:3]
    out.append("分岐候補（類似度順）:")
    out.extend(f"- {key}: {score:.3f}" for key, score in candidates)
    if not candidates:
        out.append("- 類似度で一致しそうな分岐はありません。")
    out.extend([
        "出来事を読み、どの分岐に合うか最終判定してください。範囲内で作った返信は次の形式で提案してください。",
        '{"kind": "reply", "branch": "<key>", "body": "アレンジ済みの返信文"}',
        "分岐に合わない、または範囲を外れる場合は、下書きと停止理由を提案してください。",
        '{"kind": "reply", "branch": null, "body": "下書き", "why": "想定外である理由"}',
    ])


def build_work_prompt(d: Path, state: dict, policy: dict, events: list[dict], reasons: list[str], ts: float) -> str:
    ws = workspace_root(d)
    proposals = (d.relative_to(ws) / "outbox").as_posix() + "/"
    notes = (d.relative_to(ws) / "notes").as_posix() + "/"
    out = [
        f"あなたは仕事 {state['work_id']} を進めるエージェントです。発生源: {state['source']}。",
        f"今回起きた理由: {', '.join(reasons)}。いまは {iso(ts)} です。",
        f"作業フォルダはワークスペース（{ws.resolve()}）です。",
        "", "## 仕事の依頼", state["request"],
    ]
    if state.get("done_condition"):
        out.extend(["", "### 完了の条件", state["done_condition"]])
    if state.get("label"):
        out.append(f"ラベル: {state['label']}")
    if state.get("issue"):
        out.append(f"issue: {issue_display(state['issue'])}")
    checks = [check for check in state.get("acceptance_checks", [])
              if check["status"] in ("pending", "fail")]
    if checks:
        out.extend(["", "### 受け入れチェック（未判定・不合格）"])
        for check in checks:
            status = "未判定" if check["status"] == "pending" else "fail"
            if check["status"] == "fail" and check.get("note"):
                status += f": {check['note']}"
            out.append(f"- [{check['id']}] {check['text']}（{status}）")
        out.extend(["完了を報告する前に、これらの項目を自分で確認してください。", ""])
    add_prompt_context(out, d, state, events)
    add_criteria_prompt(out, d, state, policy, events)
    add_precedent_prompt(out, find_precedents(d, state, policy, events), state)
    send_status = (state.get("reply_send") or {}).get("status")
    if send_status == "unknown":
        out.append("前回の返信送信の結果が確認できません。再送しないでください。")
    elif send_status in ("sending", "queued"):
        out.append("未完了の返信送信があります。")
    add_proactive_prompt(out, reasons, subject="仕事", notes=notes, proposals=proposals)
    if "start" in reasons and (state.get("intake") or {}).get("status") == "pending":
        out.extend([
            "## 受け付け確認",
            "理解した依頼・前提・完了条件を質問文に整理してください。",
            f'{proposals} に次の形式の ask を 1 件だけ書き、それ以外の提案は書かないでください。',
            '{"kind": "ask", "tag": "intake", "question": "…", "options": [...], "recommendation": "…", "reason": "…"}',
            "", "## やり方",
            "提案は JSON ファイル（01.json）に書き、外部へは直接書き込まないでください。",
        ])
    else:
        add_method_prompt(out, policy, "仕事の依頼", proposals)
        out.append("完了を報告するときは、完了の条件ごとに証拠を書いてください。")
        pattern = state.get("pattern") or {}
        if pattern.get("status") == "registered":
            out.extend([
                "返信の送信は脚本が扱うので、自分では送信しないでください。",
                "パターンの送信権限と経路の承認ポリシーに応じて、範囲内の返信を自動送信するか、確認の質問を出します。",
                "「送る」と確認された下書きも脚本が送信します。",
            ])
            texts = [e["text"] for e in events if not e.get("question") and nonblank(e.get("text"))]
            if texts:
                add_reservation_prompt(out, ws, pattern, texts, policy)
        elif pattern.get("status") != "draft":
            out.extend([
                "", "## 会話例からのパターン登録",
                "依頼や出来事で会話例を教えられたら、相手の反応、返信の意図や素案、アレンジ範囲を抽出し、登録案を outbox に書いてください。",
                '{"kind": "pattern", "pattern": {"target": {"channel": "gitlab", "counterpart": "相手"}, '
                '"branches": [{"key": "accept", "condition": "相手が了承した", "intent": "感謝を伝える"}], '
                '"arrange": {"allowed": ["言い回し"], "forbidden": ["金額"]}, "form": "free"}, '
                '"examples": ["会話例の参照や抜粋"]}',
            ])
    out.extend([
        "", "報告・質問・承認の依頼は、この仕事の issue へのコメントとして届きます。",
        "利用者は「承認 a1」や「q1 …」の形で返信します。宛名は不要です。返事は次の出来事として届きます。",
        "wait を書かなければ、次は返事が来るまで起きません。",
    ])
    return "\n".join(out) + "\n"


def recent_wakes(state: dict, ts: float) -> list[float]:
    """直近 1 時間に起きた時刻（古い順）。"""
    return sorted(t for t in history_rows(state, "recent_wakes") if valid_timestamp(t) and ts - 3600 < t <= ts)


def wake_count(value, default: int = 0) -> int:
    if type(value) not in (int, str):
        return default
    try:
        count = int(value)
    except ValueError:
        return default
    return count if count >= 0 else default


def daily_wakes(state: dict, day: str) -> int:
    wakes = state.get("wakes")
    return wake_count(wakes.get(day)) if isinstance(wakes, dict) else 0


def record_wake(state: dict, ts: float) -> None:
    day = today(ts)
    state["wakes"] = {day: daily_wakes(state, day) + 1}   # 今日の分だけ残す
    # 時計が戻った場合も、元の時刻に戻るまで直近の記録を残す。
    future = [t for t in history_rows(state, "recent_wakes") if valid_timestamp(t) and ts < t < ts + 3600]
    state["recent_wakes"] = recent_wakes(state, ts) + [ts] + future


def wake_limited(d: Path, state: dict, policy: dict, reasons: list[str], ts: float) -> bool:
    """起きる回数の上限に達しているか。止めたら 1 度だけ記録し、待っている用件があれば人にも知らせる。

    1 時間の上限は、相手の自動返信と続けて起こし合ったときに、その日の回数を使い切る前に止めるためのもの。
    出来事は inbox に残るので、上限が明けた後の tick で続きから進む。
    """
    day = today(ts)
    limit = wake_count(policy.get("wake_per_day", 0), DEFAULT_POLICY["wake_per_day"])
    if limit and daily_wakes(state, day) >= limit:
        if state.get("budget_noted") != day:
            state["budget_noted"] = day
            append_journal(d, {"kind": "tick", "result": "budget", "why": f"今日は {limit} 回起きたので止める"}, ts)
        if reasons != ["proactive"] and state.get("budget_told") != day:
            state["budget_told"] = day
            state["held"].append(f"今日は上限の {limit} 回起きたので、続きは明日進めます。届いている用件は残しています。")
        return True
    hourly = wake_count(policy.get("wake_per_hour", 0), DEFAULT_POLICY["wake_per_hour"])
    recent = recent_wakes(state, ts)
    if hourly <= 0 or len(recent) < hourly:
        return False
    if reasons == ["proactive"]:
        return True
    resume = recent[-hourly] + 3600
    noted = state.get("hourly_noted")
    if not valid_timestamp(noted) or noted <= ts or noted > ts + 3600:
        state["hourly_noted"] = resume
        append_journal(d, {"kind": "tick", "result": "hourly-budget", "resume": iso(resume),
                           "why": f"1 時間に {hourly} 回起きたので止める"}, ts)
        clock = dt.datetime.fromtimestamp(resume).strftime("%H:%M")
        state["held"].append(f"1 時間に {hourly} 回起きたので、{clock} ごろまで止めます。届いている用件は残しています。"
                             "自動の返信と続けてやりとりしていないか確かめてください。")
    return True


def wake_usage(state: dict, policy: dict, ts: float) -> str:
    def part(count: int, key: str) -> str:
        limit = wake_count(policy.get(key, 0), DEFAULT_POLICY[key])
        return f"{count}/{limit} 回" if limit else f"{count} 回"
    return (f"直近 1 時間 {part(len(recent_wakes(state, ts)), 'wake_per_hour')}、"
            f"今日 {part(daily_wakes(state, today(ts)), 'wake_per_day')}")


def cmd_tick(a) -> int:
    d = Path(a.dir)
    ts = a.now if a.now is not None else now_ts()
    if is_workspace(d):
        return usage_error("ワークスペースには goalie work cycle を使ってください")
    work = d.resolve()
    if is_work_unit(work):
        _tick_work(work, ts)
        return EXIT_OK
    with locked(d):
        return _tick(d, ts)


def _tick(d: Path, ts: float) -> int:
    state = load_state(d)
    policy = load_policy(d)

    if job_busy(d):
        return EXIT_OK                            # 前の依頼がまだ受け箱にある
    inflight = state.get("inflight")
    if inflight:
        if inflight.get("kind") == "discovery" and evaluation_code(d, inflight) is not None:
            return EXIT_OK
        if ts - float(inflight.get("since") or 0) < INFLIGHT_STALE_SEC:
            return EXIT_OK                        # act がまだ片付けていない
        restore_inflight(d, state)
        append_journal(d, {"kind": "tick", "result": "stale", "why": "取りかかり中のまま古くなったので出来事を戻した"}, ts)

    reasons = wake_reasons(d, state, ts) or proactive_reason(state, policy, ts)
    if not reasons:
        save_state(d, state)
        return EXIT_OK

    if wake_limited(d, state, policy, reasons, ts):
        save_state(d, state)
        return EXIT_OK

    evaluation = None
    if reasons == ["proactive"]:
        try:
            config = discovery.parse_policy(policy, d)
            if config["enabled"]:
                rows = proposal_queue(d)
                remaining = proposal_remaining(config, rows, ts)
                excluded = {ident for row in rows for ident in row.get("signal_ids", [])}
                material = discovery.evaluation_material(d, config, excluded, remaining) if remaining else None
                if not material:
                    save_state(d, state)
                    return EXIT_OK
                prompt, sources = material
                rejected, rejected_ids = rejected_section(d, sources)
                prompt += rejected
                ident = "e" + uuid.uuid4().hex
                evaluation = {"id": ident, "sources": sources, "remaining": remaining, "rejected_ids": rejected_ids,
                              "source_ids": evaluation_source_ids(sources, rejected=rejected_rows(d, rejected_ids))}
                write_json(discovery.index_dir(d) / "evaluation.json", evaluation)
        except discovery.SOURCE_ERRORS as e:
            append_journal(d, {"kind": "tick", "result": "discovery-error",
                               "why": discovery._error_reason(e)}, ts)
            save_state(d, state)
            return EXIT_OK

    held = meta_path(d) / "inflight"
    held.mkdir(parents=True, exist_ok=True)
    events = []
    for p in sorted_files(d / "inbox", ".json"):
        events.append(read_json(p, {}))
        os.replace(p, held / p.name)

    for event in events:
        ident = event.get("proposal_id")
        link = state.get("discovery_links", {}).get(ident)
        if event.get("from") == "discovery" and link:
            link["delivered"] = True
            if not link.get("machine"):
                active = state.setdefault("discovery_active", [])
                if ident not in active:
                    active.append(ident)
    if evaluation is None:
        prompt = build_prompt(d, state, policy, events, reasons, ts)
    (d / WORK / "prompt.md").write_text(prompt, encoding="utf-8")
    state.pop("discovery_outbox", None)
    record_wake(state, ts)
    state["last_wake"] = iso(ts)
    state["last_wake_ts"] = ts
    if reasons == ["proactive"]:
        day = today(ts)
        state["proactive"] = {day: int((state.get("proactive") or {}).get(day) or 0) + 1}
    if "due" in reasons:
        state["next_wake"] = None
    state["inflight"] = {"since": ts, "reasons": reasons, "tries": int(state.get("pending_tries") or 0)}
    if reasons == ["proactive"]:
        state["inflight"]["waiting"] = waiting_context(state)
    if evaluation:
        state["inflight"].update(capability="propose", kind="discovery", evaluation_id=evaluation["id"])
    save_state(d, state)
    append_journal(d, {"kind": "tick", "result": "wake", "reasons": reasons, "events": len(events)}, ts)
    print("wake: " + ",".join(reasons))
    return EXIT_OK


def work_wake_reasons(d: Path, state: dict, policy: dict, ts: float) -> list[str]:
    reasons = wake_reasons(d, state, ts)
    if not reasons and not intake_unfinished(state):
        return proactive_reason(state, policy, ts)
    return reasons


def record_workspace_wake(workspace: dict, inflight: dict) -> bool:
    wake_id = inflight.get("wake_id")
    if not wake_id:
        return False
    day = today(inflight["since"])
    budget = workspace.setdefault("wakes", {}).setdefault(day, {"count": 0, "ids": []})
    if wake_id in budget["ids"]:
        return False
    budget["ids"].append(wake_id)
    budget["count"] += 1
    return True


def reconcile_workspace_wakes(ws: Path, workspace: dict) -> None:
    # 仕事を保存した直後に止まった回も、次の仕事の上限を調べる前に合算する。
    changed = False
    for entry in load_index(ws)["works"].values():
        if entry["storage"].startswith("works/"):
            state = load_work_state(work_dir(ws, entry["id"])) or {}
            if record_workspace_wake(workspace, state.get("inflight") or {}):
                changed = True
    if changed:
        write_json(ws / WORK / "workspace.json", workspace)


def stale_work_wake(state: dict, ts: float) -> bool:
    inflight = state.get("inflight")
    return bool(inflight) and ts - float(inflight.get("since") or 0) >= INFLIGHT_STALE_SEC


def retry_work_wake(state: dict, ts: float) -> None:
    reasons = (state.get("inflight") or {}).get("reasons", [])
    if "start" in reasons:
        state["last_wake"] = None
    if "due" in reasons and state.get("next_wake") is None:
        state["next_wake"] = ts


def work_source_status(state: dict) -> str:
    """追記も含め、登録元の各提案の版を元のワークスペースで照合する。"""
    import posts
    if isinstance(state.get("source_held"), dict):
        import derivatives
        if not derivatives.work_ids(state, derivatives._proposal_reader()):
            return "missing"   # 出典 ID の無い旧形式として棚卸しが保留した仕事。起動しない（正しい source_ids が入れば復旧）
    origin = state.get("discovery_origin")
    if origin is None:
        return "ok" if state.get("source") != "discovery" else "missing"
    if (not isinstance(origin, dict) or not isinstance(origin.get("from_workspace"), str)
            or not origin["from_workspace"] or not isinstance(origin.get("proposal_ids", []), list)):
        return "missing"
    versions = origin.get("intake_versions", {})
    if not isinstance(versions, dict):
        return "missing"
    hub = Path(origin["from_workspace"])
    cache = {}
    result = "ok"
    for ident in [origin.get("proposal_id"), *origin.get("proposal_ids", [])]:
        if not isinstance(ident, str) or Path(ident).name != ident:
            return "missing"
        try:
            row = read_proposal(discovery.index_dir(hub) / "proposals" / f"{ident}.json")
        except (ValueError, OSError):
            result = "missing"
            continue
        if not isinstance(row.get("evidence"), list) or not row["evidence"]:
            result = "missing"
            continue
        hashes = posts.proposal_hashes(row)
        if hashes is None or (hashes and ident not in versions):
            return "missing"
        if ident in versions and hashes != versions[ident]:
            return "stale"
        visibility, status = proposal_sources(hub, row, cache)
        if visibility == "private" and posts.visibility(origin) != "private":
            return "private"
        if status == "stale":
            return status
        if status != "ok":
            result = status
    import derivatives
    found = derivatives.work_ids(state, derivatives._proposal_reader())
    if found is None:
        return "missing"
    covered = {key for hashes in versions.values() if isinstance(hashes, dict) for key in hashes}
    if found and result == "ok" and derivatives.inbox_broken(hub):
        result = "missing"   # 壊れた受け口がある間は仕事の起動を保留
    uncovered = set(found) - covered
    if uncovered and result == "ok":
        verdict = posts.guard(hub, uncovered, recorded=posts.visibility(origin))
        result = verdict if verdict in ("private", "stale") else "missing"
    return result if posts.allowed(hub, origin) else "private"


def work_ready(d: Path, state: dict) -> bool:
    status = work_source_status(state)
    if status in ("private", "stale"):
        (meta_path(d) / "prompt.md").unlink(missing_ok=True)
    return status == "ok"


def _tick_work(d: Path, ts: float, *, prefix: str = "") -> bool:
    ws = workspace_root(d)
    with locked(ws), locked(d):
        state = load_state(d)
        policy = load_policy(d)
        # 出典を照合できなくても、古くなった取りかかりの回復は止めない（起動だけを止める）。
        ready = work_ready(d, state)
        if job_busy(d):
            return False
        if state.get("inflight") and not stale_work_wake(state, ts):
            return False

        workspace_file = ws / WORK / "workspace.json"
        workspace = read_json(workspace_file, {})
        reconcile_workspace_wakes(ws, workspace)
        if state.get("inflight"):
            retry_work_wake(state, ts)
            restore_inflight(d, state)
            append_journal(d, {"kind": "tick", "result": "stale", "why": "取りかかり中のまま古くなったので出来事を戻した"}, ts)
            save_state(d, state)
        else:
            # 出来事を移した直後、state を保存する前に止まった回を拾い直す。
            restore_inflight(d, state)
        if not ready:
            return False

        reasons = work_wake_reasons(d, state, policy, ts)
        if not reasons:
            return False

        if wake_limited(d, state, policy, reasons, ts):
            save_state(d, state)
            return False
        day = today(ts)
        total = workspace.get("wakes", {}).get(day, {}).get("count", 0)
        workspace_limit = int(policy.get("workspace_wake_per_day") or 0)
        if workspace_limit > 0 and total >= workspace_limit:
            return False

        files = sorted_files(d / "inbox", ".json")
        events = [read_json(p, {}) for p in files]
        folder = meta_path(d)
        prompt = build_work_prompt(d, state, policy, events, reasons, ts)
        (folder / "prompt.md").write_text(prompt, encoding="utf-8")
        for p in files:
            os.replace(p, folder / "inflight" / p.name)
        record_wake(state, ts)
        state["last_wake"] = iso(ts)
        state["last_wake_ts"] = ts
        if reasons == ["proactive"]:
            state["proactive"] = {day: int((state.get("proactive") or {}).get(day) or 0) + 1}
        if "due" in reasons:
            state["next_wake"] = None
        wake_id = uuid.uuid4().hex
        state["inflight"] = {"since": ts, "reasons": reasons, "wake_id": wake_id,
                             "tries": int(state.get("pending_tries") or 0)}
        if reasons == ["proactive"]:
            state["inflight"]["waiting"] = waiting_context(state)
        save_state(d, state)
        record_workspace_wake(workspace, state["inflight"])
        write_json(workspace_file, workspace)
        shown = {"criteria": state["criteria_shown"]} if state.get("criteria_shown") else {}
        append_journal(d, {"kind": "tick", "result": "wake", "wake_id": wake_id,
                           "reasons": reasons, "events": len(events), **shown}, ts)
        print(prefix + "wake: " + ",".join(reasons), flush=True)
        return True


# ---------------------------------------------------------------- cycle


@contextlib.contextmanager
def cycle_lock(ws: Path):
    path = ws / WORK / "cycle.lock"
    with contextlib.ExitStack() as stack:
        with locked(ws):
            stack.enter_context(locked(ws, wait=0, name=path.name))
        stop = threading.Event()

        def refresh():
            # 依頼の返事を待つ間も、巡回は生きている。
            while not stop.wait(LOCK_STALE_SEC / 3):
                os.utime(path, None)

        heartbeat = threading.Thread(target=refresh, daemon=True)
        heartbeat.start()
        try:
            yield
        finally:
            stop.set()
            heartbeat.join()


def cycle_priority(d: Path, state: dict, policy: dict, ts: float) -> int:
    if state.get("status") == "done":
        return 4
    stale = stale_work_wake(state, ts)
    if stale:
        state = state.copy()
        retry_work_wake(state, ts)
    reasons = work_wake_reasons(d, state, policy, ts)
    if (stale or not state.get("inflight")) and sorted_files(meta_path(d) / "inflight", ".json"):
        return 0
    return min((rank for rank, reason in enumerate(("events", "due", "start", "proactive"))
                if reason in reasons), default=4)


def run_work_job(ws: Path, d: Path) -> None:
    if not work_ready(d, load_state(d)):
        return
    args = [sys.executable, str(Path(__file__).resolve()), "job", "run", "--dir", str(ws),
            "--prompt-file", str(meta_path(d) / "prompt.md"), "--name", job_label_for(d.name), "--timeout", "5400"]
    try:
        result = subprocess.run(args, stdout=sys.stderr)
    except OSError as e:
        print(f"{d.name}: 依頼を動かせませんでした: {e}", file=sys.stderr)
    else:
        if result.returncode:
            print(f"{d.name}: job run の終了コード {result.returncode}", file=sys.stderr)


def evaluation_source_status(ws: Path, snapshot: dict | None = None) -> str:
    """評価資料の作成から受け箱での取得までに変わった出典も除く。"""
    import posts
    try:
        if not is_workspace(ws):
            return "ok"   # ワークスペースでない目標の依頼は Discovery 評価ではない
        workspace = read_json(ws / WORK / "workspace.json", {})
        inflight = workspace.get("discovery", {}).get("inflight") or {}
        if not inflight:
            # 評価は終わっている（時間切れで畳んだ等）。残った依頼の題は照合できないので取り下げる。
            return "stale"
        evaluation = snapshot if snapshot is not None else read_json(discovery.index_dir(ws) / "evaluation.json", {})
        if snapshot is not None and evaluation.get("id") != inflight.get("evaluation_id"):
            return "stale"
        if not inflight.get("evaluation_id") or evaluation.get("id") != inflight["evaluation_id"]:
            return "missing"
        import derivatives
        if not isinstance(evaluation.get("work_ids"), list) or (
                isinstance(evaluation.get("source_held"), dict) and not derivatives.evaluation_ids(evaluation)):
            return "missing"   # 仕事の一覧を照合できない旧評価・出典 ID の無い旧形式は保留する
        cache = {}
        for sources in evaluation["sources"].values():
            for source in sources:
                row = {"visibility": posts.visibility(source), "evidence": [source]}
                visibility, status = proposal_sources(ws, row, cache)
                if visibility != row["visibility"] or not posts.allowed(ws, source):
                    return "private"
                if status != "ok":
                    return status
        import derivatives
        eval_ids = derivatives.evaluation_ids(evaluation)
        if eval_ids is None:
            return "missing"
        covered = set()
        for sources in evaluation["sources"].values():
            covered.update(posts.proposal_hashes({"evidence": sources}) or {})
        entries = load_index(ws)["works"] if evaluation["work_ids"] else {}
        for ident in evaluation["work_ids"]:
            if not WORK_ID_RE.fullmatch(ident):
                return "missing"
            work = load_work_state(indexed_work_folder(ws, entries[ident]))
            status = work_source_status(work) if work else "missing"
            if status != "ok":
                return status
            covered.update(derivatives.work_ids(work, derivatives._proposal_reader()) or [])
        for row in rejected_rows(ws, evaluation.get("rejected_ids", [])):
            visibility, status = proposal_sources(ws, row, cache)
            if visibility != "public" or status != "ok":
                return "private" if visibility != "public" else status
            covered.update(derivatives.proposal_ids(row) or [])
        if eval_ids and derivatives.inbox_broken(ws):
            return "missing"   # 壊れた受け口がある間は評価の受け入れを保留
        uncovered = set(eval_ids) - covered
        if uncovered:   # 共通欄だけにあって版を照合できない出典は保留（非共有・削除は先に止まる）
            verdict = posts.guard(ws, uncovered)
            return verdict if verdict in ("private", "stale") else "missing"
        return "ok"
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return "missing"


def rejected_section(d: Path, sources: dict) -> tuple[str, list[str]]:
    """評価の資料と似た、人が見送った提案とその理由。（依頼文に足す文, 載せた提案の ID）。"""
    cache = {}
    rows = []
    for row in proposal_queue(d):
        decision = row.get("decision") or {}
        if (row["status"] == "rejected" and decision.get("by") != "policy" and nonblank(decision.get("reason"))
                and proposal_sources(d, row, cache) == ("public", "ok")):
            rows.append(row)
    if not rows:
        return "", []
    selected = {source["signal_id"] for values in sources.values() for source in values}
    signals = [" ".join([row["summary"], *row["locations"]])
               for row in discovery.active_signals(d) if row["id"] in selected]
    texts = [f"{row.get('title', '')} {row.get('why', '')}" for row in rows]
    idf, _ = discovery.semantic_vectors({"kind": "", "summary": text, "locations": []} for text in signals + texts)
    scored = [(max((discovery.semantic_similarity(text, signal, idf) for signal in signals), default=0.0), row)
              for text, row in zip(texts, rows)]
    scored = sorted((item for item in scored if item[0] >= PRECEDENT_MIN_SIMILARITY),
                    key=lambda item: (-item[0], item[1]["id"]))[:REJECTED_PROPOSAL_LIMIT]
    if not scored:
        return "", []
    lines = [f"- {one_line(row.get('title'))} / 見送った理由: {one_line(row['decision']['reason'])}" for _, row in scored]
    return ("\n過去に見送った似た提案と理由です。同じ理由が今も当てはまる提案は出さないでください。"
            "事情が変わっていれば、何が変わったかを why に書いて提案できます。\n" + "\n".join(lines) + "\n",
            [row["id"] for _, row in scored])


def evaluation_source_ids(sources: dict, works: list | None = None, rejected: list | None = None) -> list[str]:
    """Discovery 評価の共通出典ID欄。資料の根拠（locations）と、一覧に載せる仕事・見送った提案の出典。"""
    import derivatives
    import posts
    rows = [source for values in sources.values() for source in values] if isinstance(sources, dict) else list(sources or [])
    ids = set(posts.proposal_identities({"evidence": rows}))
    for work in works or []:
        ids.update(derivatives.work_ids(work) or [])
    for row in rejected or []:
        ids.update(derivatives.proposal_ids(row) or [])
    return derivatives.stamp_ids("evaluation", ids)


def rejected_rows(d: Path, idents: list[str]) -> list[dict]:
    return [read_proposal(discovery.index_dir(d) / "proposals" / f"{ident}.json") for ident in idents]


def evaluation_ready(ws: Path, snapshot: dict | None = None) -> str:
    """評価の依頼を出せるか。非共有・版違いなら旧題の残る prompt.md も消す。"""
    status = evaluation_source_status(ws, snapshot)
    if status in ("private", "stale") and is_workspace(ws):
        folder = discovery.index_dir(ws)
        if snapshot is None or read_json(folder / "evaluation.json", {}) == snapshot:
            (folder / "prompt.md").unlink(missing_ok=True)
    return status


def run_discovery_job(ws: Path) -> None:
    args = [sys.executable, str(Path(__file__).resolve()), "job", "run", "--dir", str(ws),
            "--prompt-file", str(discovery.index_dir(ws) / "prompt.md"), "--name", JOB_LABEL, "--timeout", "5400"]
    try:
        result = subprocess.run(args, stdout=sys.stderr)
    except OSError as e:
        print(f"Discovery: 依頼を動かせませんでした: {e}", file=sys.stderr)
    else:
        if result.returncode:
            print(f"Discovery: job run の終了コード {result.returncode}", file=sys.stderr)


def finish_workspace_evaluation(ws: Path, policy: dict, inflight: dict, code: int | None, ts: float,
                                auto_approved: set[str]) -> None:
    folder = discovery.index_dir(ws)
    ident = inflight["evaluation_id"]
    with locked(ws):
        recorded = [row for row in json_lines(folder / "journal.jsonl") if row.get("evaluation_id") == ident]
        receipts = {row["file"]: row for row in recorded if row.get("kind") == "proposal"}
        auto_approved.update(row["id"] for row in receipts.values() if "auto" in row)
        proposals = sorted_files(ws / "outbox", ".json") if code is not None else []
        if not proposals and not recorded:
            folder.mkdir(parents=True, exist_ok=True)
            result = "empty" if code == 0 else "evaluation-unknown" if code is None else "evaluation-failed"
            append_journal(folder, {"kind": "act", "evaluation_id": ident, "result": result, "code": code}, ts)
        if proposals:
            done_dir = folder / "outbox-done"
            done_dir.mkdir(parents=True, exist_ok=True)
            for p in proposals:
                row = receipts.get(p.name)
                received = ts
                if row is not None:
                    received = dt.datetime.fromisoformat(row["at"]).timestamp()
                else:
                    try:
                        prop = json.loads(p.read_text(encoding="utf-8-sig"))
                    except (OSError, ValueError) as e:
                        entry, prop = {"result": "denied", "why": f"JSON が読めない: {e}"}, None
                    else:
                        if not isinstance(prop, dict):
                            entry, prop = {"result": "denied", "why": "JSON がオブジェクトでない"}, None
                        elif code != 0:
                            entry = {"result": "denied", "why": "Discovery 評価が正常終了していません"}
                        else:
                            entry = receive_discovery(ws, policy, inflight, p.name, prop, ts, workspace_mode=True)
                    append_journal(folder, {"kind": "proposal", "file": p.name, "proposal": prop,
                                            **entry, "evaluation_id": ident}, ts)
                    if "auto" in entry:
                        auto_approved.add(entry["id"])
                os.replace(p, done_dir / f"{stamp(received)}-{ident}-{p.name}")
        path = ws / WORK / "workspace.json"
        workspace = read_json(path, {})
        workspace["discovery"]["inflight"] = None
        write_json(path, workspace)
    reconcile_workspace_discovery(ws, ts, auto_approved)
    refresh_proposal_checks(ws, policy, ts)


def cycle_discovery(ws: Path, policy: dict, ts: float) -> None:
    try:
        reconcile_workspace_discovery(ws, ts)
        refresh_proposal_checks(ws, policy, ts)
        config = discovery.parse_policy(policy, ws)
        if not config["enabled"]:
            return
        path = ws / WORK / "workspace.json"
        with locked(ws):
            workspace = read_json(path, {})
            record = workspace.setdefault("discovery", {})
            if "inflight" not in record or "last_evaluation_ts" not in record:
                record.setdefault("inflight", None)
                record.setdefault("last_evaluation_ts", None)
                write_json(path, workspace)
        auto_approved = set()
        retry_unsent = False
        box = ws / JOB_BOX
        if any(sorted_files(box / state, "-goalie.md") for state in ("running", "dispatched")):
            return
        if inflight := record["inflight"]:
            code = evaluation_code(ws, inflight)
            since = dt.datetime.fromtimestamp(inflight["since"]).strftime("%Y%m%d-%H%M%S%f")
            retry_unsent = code is None and any(
                job.name >= since and not (box / "results" / job.name).exists()
                for job in sorted_files(box / "held" / "unguarded", "-goalie.md"))
            if code is None and (job_busy(ws) or (not retry_unsent and ts - inflight["since"] < INFLIGHT_STALE_SEC)):
                return
            finish_workspace_evaluation(ws, policy, inflight, code, ts, auto_approved)

        last = record["last_evaluation_ts"]
        if not retry_unsent and last is not None and ts - last < DISCOVERY_EVALUATION_INTERVAL_SEC:
            return
        rows = proposal_queue(ws)
        remaining = proposal_remaining(config, rows, ts)
        if not remaining:
            return
        excluded = {sid for row in rows for sid in row.get("signal_ids", [])}
        material = discovery.evaluation_material(ws, config, excluded, remaining)
        if material is None:
            return

        detect_pattern_candidates(ws, ts)
        detect_form_candidates(ws, ts)

        prompt, sources = material
        ident = "e" + uuid.uuid4().hex
        folder = discovery.index_dir(ws)
        entries = [entry for entry in indexed_works(load_index(ws))
                   if (work := load_work_state(indexed_work_folder(ws, entry)))
                   and work_source_status(work) == "ok"]
        works = "\n".join(" ".join(work_line(entry).splitlines()) for entry in entries) or "（なし）"
        header = (f"ワークスペース「{workspace['name']}」の Discovery 評価です。\n\n"
                  "既存の仕事の一覧です。出典が重なる仕事には追記として提案してください。\n"
                  f"{works}\n\n"
                  "提案 JSON はワークスペース直下の outbox/ に 1 件 1 ファイルで置いてください。\n\n")
        rejected, rejected_ids = rejected_section(ws, sources)
        prompt = header + prompt + rejected
        write_json(folder / "evaluation.json", {
            "id": ident, "sources": sources, "remaining": remaining, "rejected_ids": rejected_ids,
            "work_ids": [entry["id"] for entry in entries],
            "prompt_hash": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
            # 評価の資料と、依頼文に一覧として載る仕事の出典（仕事の題は登録元の投稿に由来する）。
            "source_ids": evaluation_source_ids(sources, [load_work_state(indexed_work_folder(ws, entry))
                                                          for entry in entries],
                                                rejected_rows(ws, rejected_ids)),
        })
        (folder / "prompt.md").write_text(prompt, encoding="utf-8")
        (ws / "outbox").mkdir(exist_ok=True)
        inflight = {"evaluation_id": ident, "since": ts, "capability": "propose"}
        with locked(ws):
            workspace = read_json(path, {})
            workspace["discovery"].update(inflight=inflight, last_evaluation_ts=ts)
            write_json(path, workspace)
        run_discovery_job(ws)
        code = evaluation_code(ws, inflight)
        if code is not None:
            finish_workspace_evaluation(ws, policy, inflight, code, ts, auto_approved)
    except (discovery.SOURCE_ERRORS + (Busy,)) as e:
        print(f"Discovery: {discovery._error_reason(e)}", file=sys.stderr)


def cmd_cycle(a) -> int:
    ws = Path(a.dir)
    if not is_workspace(ws):
        hint = old_layout_hint(ws)
        return usage_error(f"ワークスペースではありません: {ws}" + (f"\n{hint}" if hint else ""))
    fixed_ts = a.now
    ts = fixed_ts if fixed_ts is not None else now_ts()
    with cycle_lock(ws):
        policy = load_policy(ws)
        queue = []
        for entry in indexed_works(load_index(ws)):
            d = indexed_work_folder(ws, entry)
            if is_work_unit(d) and (state := load_work_state(d)) is not None:
                queue.append((cycle_priority(d, state, policy, ts), int(d.name[1:]), d))

        for _, _, d in sorted(queue):
            ts = fixed_ts if fixed_ts is not None else now_ts()
            prefix = f"{d.name}: "
            if _tick_work(d, ts, prefix=prefix):
                run_work_job(ws, d)
            else:
                print(prefix + "act", flush=True)
            _act_work(d, fixed_ts if fixed_ts is not None else now_ts())
        cycle_discovery(ws, policy, fixed_ts if fixed_ts is not None else now_ts())
    return EXIT_OK


# ---------------------------------------------------------------- act


def parse_until(value: str) -> float:
    t = dt.datetime.fromisoformat(str(value).strip())
    if t.tzinfo is None:
        t = t.astimezone()                        # タイムゾーンが無ければこの PC の時刻
    return t.timestamp()


def in_quiet(spec: str, ts: float) -> bool:
    """quiet_hours（例 "22:00-07:00"）の間か。日をまたいでよい。読めなければ静かにしない。"""
    m = QUIET_RE.match(spec or "")
    if not m:
        return False
    start = int(m.group(1)) * 60 + int(m.group(2))
    end = int(m.group(3)) * 60 + int(m.group(4))
    t = dt.datetime.fromtimestamp(ts)
    now = t.hour * 60 + t.minute
    if start == end:
        return False
    if start < end:
        return start <= now < end
    return now >= start or now < end


def decode_output(raw: bytes) -> str:
    """コマンドの出力を読む。UTF-8 で読めなければ CP932（Windows の日本語の既定）で読み直す。"""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp932", errors="replace")


DONE_CHECK_TIMEOUT = 600   # 完了の検査の打ち切り（秒）。登録に固定する


def configured_root(d: Path) -> Path:
    """policy.json を持つフォルダ（ワークスペースか目標のフォルダ）。設定コマンドの登録の対象キーと起動先に使う。"""
    return (workspace_root(d) or d).resolve()


def done_check_spec(root: Path, policy: dict) -> "dict | None":
    """完了の検査（policy.json の done_check）の、登録・照合に使う今の内容。無ければ None。"""
    check = policy.get("done_check") or []
    if not check:
        return None
    return {"argv": check, "cwd": str(root), "timeout": DONE_CHECK_TIMEOUT, "conditions": {},
            "workdir": root, "excluded": llm_writable_extra(root)}


def command_spec(root: Path, policy: dict, name: str) -> dict:
    """登録したコマンド（policy.json の commands[name]）の今の内容。deny・登録なしは GateError。"""
    level = level_of(policy, "run", {"name": name})
    if level == "deny":
        raise check_gate.GateError(f"今の policy でコマンド {name} は deny になっています", "deny")
    spec = (policy.get("commands") or {})[name]
    return {"argv": spec.get("run"), "cwd": str(root), "timeout": spec.get("timeout") or 600,
            "conditions": {"level": level}, "workdir": root, "excluded": llm_writable_extra(root)}


def configured_specs(root: Path, policy: dict) -> "list[tuple[str, str, dict | None, str]]":
    """policy.json の設定コマンドの一覧（（対象キー, 表示名, 今の内容, 登録しない理由））。ウィザードの明示登録が使う。"""
    out = []
    try:
        spec = done_check_spec(root, policy)
    except check_gate.GateError as error:   # 振り先の表を読めないなど（登録しない。fail-closed）
        out.append((check_gate.done_check_key(root), "完了の検査（done_check）", None, str(error)))
    else:
        if spec is not None:
            out.append((check_gate.done_check_key(root), "完了の検査（done_check）", spec, ""))
    for name in sorted((policy.get("commands") or {}) if isinstance(policy.get("commands"), dict) else {}):
        try:
            out.append((check_gate.command_key(root, name), f"コマンド {name}", command_spec(root, policy, name), ""))
        except (check_gate.GateError, KeyError, AttributeError) as error:
            out.append((check_gate.command_key(root, name), f"コマンド {name}", None, str(error)))
    return out


def run_registered(box: Path, key: str, reload, stdin: str = "") -> "tuple[str, int, str]":
    """明示登録した設定コマンドを、共通の起動口（check_gate.run_configured）で動かす。（状態, 終了コード, 出力）。

    状態は ran（動いた）・not_run（登録なし・不一致・排他を取れないなど。動かしていない）・timeout。"""
    result = check_gate.run_configured(box, key, reload, stdin=stdin.encode("utf-8"))
    if result["status"] == "not_run":
        return "not_run", -1, result["message"]
    out = decode_output((result["stdout"] or b"") + (result["stderr"] or b"")).strip()
    if result["status"] == "timeout":
        return "timeout", -1, f"動かせませんでした: {result['message']}\n{out}".strip()[-OUTPUT_TAIL:]
    return "ran", result["exit"], out[-OUTPUT_TAIL:]


def summarize(action: str, prop: dict, policy: dict) -> str:
    if action == "run":
        name = str(prop.get("name"))
        desc = ((policy.get("commands") or {}).get(name) or {}).get("description", "")
        return f"コマンド {name}" + (f"（{desc}）" if desc else "")
    if action == "hub.comment":
        body = str(prop.get("body") or "").strip().splitlines()
        return "ハブへの報告: " + (body[0][:60] if body else "")
    return action


def registered_argv(policy: "dict | None", name: str) -> list:
    """policy.json の commands[name].run（承認のハッシュに固定する登録の argv）。無ければ空。"""
    spec = ((policy or {}).get("commands") or {}).get(name)
    run = spec.get("run") if isinstance(spec, dict) else None
    return list(run) if isinstance(run, (list, tuple)) else []


def act_approval_hash(entry: dict, policy: "dict | None" = None) -> str:
    """承認の内容のハッシュ。コマンドの実行（run）は名前・入力に加えて、policy に書かれた argv・level・timeout と、
    承認を発行したときの明示登録（registration_id）も固定する（承認の後で policy や登録が変わったら実行しない）。
    policy を渡さないと argv は空として固定する。"""
    proposal = entry.get("proposal") or {}
    action = entry["action"]
    if action == "run":
        name = str(proposal.get("name") or "")
        spec = ((policy or {}).get("commands") or {}).get(name)
        spec = spec if isinstance(spec, dict) else {}
        argv = registered_argv(policy, name)
        # 実効条件（level・timeout）と明示登録も固定する。level は生値でなく実効の段（level_of。未知の値は deny）に
        # そろえる（照合・登録の conditions と同じ基準）。実行ファイル・スクリプトの版は登録の照合
        # （check_gate.verify_configured）が起動の直前に確かめる
        content = {"name": name, "input": str(proposal.get("input") or ""), "argv": argv,
                   "level": level_of(policy or {}, "run", proposal), "timeout": spec.get("timeout", 600),
                   "registration": str(entry.get("registration_id") or "")}
    elif action == "hub.comment":
        content = {"body": str(proposal.get("body") or "").strip()}
    else:
        content = proposal
    return proposal_sync_hash({"action": action, "content": content})


def approval_comment(state: dict, entry: dict) -> str:
    prop = entry.get("proposal") or {}
    lines = [f"承認待ち {entry['id']}: {entry.get('summary', '')}"]
    if entry.get("approved_hash"):
        lines.append(f"承認内容: {entry['approved_hash'][:8]}")
    detail = str(prop.get("input") or prop.get("body") or "").strip()
    if detail:
        lines.append(detail[:500])
    reason = entry.get("recommendation_reason") or prop.get("why")
    if reason:
        lines.append(f"推奨: 実行する。理由: {reason}")
    lines.append(f"（「{addr(state)}承認 {entry['id']}」か「{addr(state)}却下 {entry['id']}」で返信してください）")
    return "\n".join(lines)


def handle_ask(state: dict, prop: dict, ts: float, comments: list[str]) -> dict:
    tag = prop.get("tag")
    qs = list(state.get("questions") or [])
    intake = state.get("work_id") and tag == "intake"
    if intake and ((state.get("intake") or {}).get("status") in ("asked", "done")
                   or any(q.get("tag") == "intake" and not q.get("answered_at") for q in qs)):
        return {"result": "denied", "why": "受け付け確認は一度だけ"}
    question = str(prop.get("question") or "").strip()
    if not question:
        return {"result": "denied", "why": "question が空"}
    options = [str(o) for o in (prop.get("options") or []) if str(o).strip()]
    recommendation, reason = prop.get("recommendation"), prop.get("reason")
    if (not isinstance(recommendation, str) or not recommendation.strip()
            or (options and recommendation not in options)
            or not isinstance(reason, str) or len(reason.strip().splitlines()) != 1):
        return {"result": "denied", "why": "質問には推奨する選択肢（recommendation）と理由1行（reason）を付けてください"}
    if not options:
        recommendation = recommendation.strip()
    reason = reason.strip()
    qid = next_id(state, "q")
    lines = [f"質問 {qid}: " + question]
    lines.extend(f"- {o}" for o in options)
    lines.append(f"推奨: {recommendation}（理由: {reason}）")
    example = options[0] if options else "…"
    lines.append(question_reply(state, qid, example))
    comments.append("\n".join(lines))
    record = {"id": qid, "at": iso(ts), "question": question, "options": options,
              "recommendation": recommendation, "reason": reason}
    if "tag" in prop:
        record["tag"] = tag
    if prop.get("auto_follow") is False:
        record["auto_follow"] = False
    if followed := followed_criteria(state, prop):
        record["criteria"] = followed
    if intake:
        state["intake"] = {"status": "asked", "question": qid}
    qs.append(record)
    state["questions"] = recent_questions(state, qs)
    return {"result": "done", "id": qid}


def handle_pattern(state: dict, prop: dict, ts: float, comments: list[str]) -> dict:
    if not state.get("work_id"):
        return {"result": "denied", "why": "パターンの登録案は仕事で提案してください"}
    current = (state.get("pattern") or {}).get("status")
    if current in ("draft", "registered"):
        return {"result": "denied", "why": "確認待ちまたは登録済みのパターンがあります"}
    pattern = prop.get("pattern")
    errors = validate_pattern(pattern)
    if errors:
        return {"result": "denied", "why": " / ".join(errors)}
    pattern = {"send_permission": "confirm", **pattern, "form": "free", "status": "draft"}
    pattern.pop("machine", None)
    if "examples" in prop:
        pattern["examples"] = prop["examples"]
    state["pattern"] = pattern
    comments.append("登録するパターン案:\n" + json.dumps(pattern, ensure_ascii=False, indent=2))
    return handle_ask(state, {
        "tag": "pattern", "question": "このパターンを登録しますか",
        "options": ["登録する", "登録しない"], "recommendation": "登録する",
        "reason": "今後の返信で使う分岐とアレンジ範囲を確認するため",
    }, ts, comments)


def can_auto_send(pattern: dict) -> bool:
    return pattern.get("send_permission") == "auto" or pattern.get("delegation") == "auto"


def reply_channel_allowed(policy: dict, channel) -> bool:
    approvals = policy.get("approvals")
    channels = approvals.get("reply_auto_send_channels") if isinstance(approvals, dict) else None
    if (not isinstance(channels, list) or not all(nonblank(item) for item in channels)
            or not nonblank(channel)):
        # 設定が崩れている（文字列・オブジェクトなど）場合は確認必須に倒す。
        # 検知は goalie policy report の「承認ポリシー外のため確認に回した返信」で行う。
        return False
    # target.channel は登録時に自由記述のため、表記ゆれ（GitLab / gitlab 等）を吸収する。
    allowed = {item.strip().lower() for item in channels}
    return channel.strip().lower() in allowed


def normalize_reply_body(body: str) -> str:
    # 改行コードを LF に統一し、Unicode を NFC にそろえ、各行の末尾の空白と全体の前後の空白を取り除く。
    text = unicodedata.normalize("NFC", body.replace("\r\n", "\n").replace("\r", "\n"))
    return "\n".join(line.rstrip() for line in text.split("\n")).strip()


def reply_body_hash(body: str) -> str:
    return hashlib.sha256(normalize_reply_body(body).encode("utf-8")).hexdigest()


def reply_hash_mismatch(record: dict, body) -> bool:
    # ハッシュの無い移行前の送信記録は照合せず、従来どおり送る。
    stored = record.get("body_hash")
    return "body_hash" in record and (not nonblank(body) or reply_body_hash(body) != stored)


def reply_send_diverged(state: dict, record: dict) -> bool:
    # 承認した文案から本文が変わったか、送る文字列が本文から作り直したものと食い違うか。
    # ハッシュの無い移行前の送信記録は照合せず、従来どおり送る。
    if "body_hash" not in record:
        return False
    body = record.get("body") or ""
    if reply_hash_mismatch(record, body):
        return True
    pattern = state.get("pattern") or {}
    expected = reply_send_comment(pattern, body)
    comment = record.get("comment")
    return not isinstance(comment, str) or normalize_reply_body(comment) != normalize_reply_body(expected)


def reply_send_comment(pattern: dict, body: str) -> str:
    channel = (pattern.get("target") or {}).get("channel")
    if not channel or (isinstance(channel, str) and channel.strip().lower() == "gitlab"):
        return body
    return f"返信を自動送信しました:\n{body}"


def has_reply_branch(pattern: dict, branch: str | None) -> bool:
    return branch is not None and any(b["key"] == branch for b in pattern.get("branches", []))


def forbidden_reply_elements(pattern: dict, body: str) -> list[str]:
    return [value for value in pattern.get("arrange", {}).get("forbidden", []) if value in body]


def handle_reply_draft(d: Path, state: dict, policy: dict, prop: dict, ts: float, comments: list[str], *,
                       previously_auto: bool = False) -> dict:
    pattern = state.get("pattern") or {}
    if not state.get("work_id") or pattern.get("status") != "registered":
        return {"result": "denied", "why": "登録済みのパターンがある仕事で返信を提案してください"}
    branch, body = prop.get("branch"), prop.get("body")
    if "branch" not in prop or (branch is not None and not has_reply_branch(pattern, branch)):
        return {"result": "denied", "why": "branch は登録済みの分岐キーまたは null を指定してください"}
    if not nonblank(body):
        return {"result": "denied", "why": "body に返信の下書きを指定してください"}
    forbidden = forbidden_reply_elements(pattern, body)
    stopped = branch is None or bool(forbidden)
    if (state.get("reply_send") or {}).get("status") in ("sending", "queued", "unknown"):
        # 送信は仕事ごとに直列化する。前の送信の結果が確定するまで新しい返信は作らない。
        return {"result": "denied", "why": "前回の返信送信が終わっていないため、新しい返信は作りません"}
    channel = (pattern.get("target") or {}).get("channel")
    hash_mismatch = previously_auto and reply_hash_mismatch(prop, body)
    eligible = not stopped and not hash_mismatch and (previously_auto or can_auto_send(pattern))
    policy_blocked = eligible and not reply_channel_allowed(policy, channel)
    if eligible and not policy_blocked:
        comment = reply_send_comment(pattern, body)
        state["reply_send"] = {"status": "sending", "branch": branch, "body": body,
                               "comment": comment, "at": iso(ts), "via": "auto",
                               "body_hash": reply_body_hash(body)}
        comments.append(comment)
        append_journal(d, {"kind": "reply", "result": "sending", "branch": branch}, ts)
        return {"result": "sending", "branch": branch}
    state["reply_draft"] = {"branch": branch, "body": body, "at": iso(ts)}
    ask = {
        "tag": "reply-send", "question": "この返信を送りますか", "options": ["送る", "送らない"],
        "recommendation": "送る", "reason": "アレンジ済みの返信文を確認するため",
    }
    row = {"kind": "reply", "result": "stopped" if stopped else "draft", "branch": branch}
    if stopped:
        why = "アレンジ禁止の要素を含みます: " + "、".join(forbidden) if forbidden else (
            prop["why"] if nonblank(prop.get("why")) else "想定分岐に一致しません")
        row["why"] = why
        ask.update(auto_follow=False, recommendation="送らない", reason="想定外のため人の判断が必要です")
        comments.append(f"想定外のため止めました。理由: {why}")
    elif hash_mismatch:
        row.update(hash_mismatch=True)
        ask.update(auto_follow=False, reason="承認した返信文案と現在の文案が一致しないため")
        comments.append("承認後に返信文案が変わったため、自動送信を止めて確認に回します")
    elif policy_blocked:
        row.update(policy_blocked=True, channel=channel)
        ask.update(auto_follow=False, reason="経路が承認ポリシーの自動送信対象外のため")
    comments.append("返信の下書き:\n" + body)
    question = handle_ask(state, ask, ts, comments)
    state["questions"][-1].update(reply_result=row["result"], reply_branch=branch)
    if stopped:
        # 新しい下書きに置き換わった後も、止めたときの本文を回答と結び付ける。
        state["questions"][-1]["reply_body"] = body
    append_journal(d, row, ts)
    return {"result": row["result"], "branch": branch, "id": question["id"]}


def handle(d: Path, state: dict, policy: dict, prop: dict, ts: float, comments: "list[str]", to_run: "list[dict]",
           proactive: bool = False) -> dict:
    """1 件の提案を片付け、journal に残す中身を返す。動かすものは to_run に足す（ロックの外で動かす）。"""
    kind = prop.get("kind")
    if kind == "propose":
        return {"result": "denied", "why": "対応する Discovery 評価がありません"}
    if proactive and kind in ("ask", "wait") and waiting_context(state):
        return {"result": "denied", "why": "本人の判断待ちのため準備のメモだけを受け付けます"}
    if proactive and kind not in PROACTIVE_KINDS:
        return {"result": "denied", "why": "調べものの回では、メモ・質問・時刻のほかは提案できない"}
    if kind == "note":
        body = str(prop.get("body") or "").strip()
        if not body:
            return {"result": "denied", "why": "body が空"}
        path = d / "notes" / f"{today(ts)}.md"
        with path.open("a", encoding="utf-8") as f:
            f.write(f"- {dt.datetime.fromtimestamp(ts).strftime('%H:%M')} " + body.replace("\n", " ") + "\n")
        return {"result": "done"}
    if kind == "act":
        action = str(prop.get("action") or "")
        if action not in KNOWN_ACTIONS:
            return {"result": "denied", "why": f"知らない作用: {action}"}
        missing = [k for k in KNOWN_ACTIONS[action] if not str(prop.get(k) or "").strip()]
        if missing:
            return {"result": "denied", "why": "項目が足りない: " + ", ".join(missing)}
        level = level_of(policy, action, prop)
        if level == "deny":
            return {"result": "denied", "why": f"境界で許していない: {summarize(action, prop, policy)}"}
        registration = None
        if action == "run":
            # ウィザードで明示登録した内容と今の policy・実行ファイル・スクリプトが一致するものだけ承認を発行する
            # （auto も同じ）。登録なし・不一致・実体なし・指紋を作れないものは承認を作らない
            root = configured_root(d)
            name = str(prop.get("name") or "")
            key = check_gate.command_key(root, name)
            try:
                problem = check_gate.configured_problem(root / JOB_BOX, key, command_spec(root, policy, name))
            except check_gate.GateError as error:   # 振り先の表を読めないなど（承認を作らない。fail-closed）
                problem = str(error)
            if problem:
                return {"result": "denied", "why": f"コマンド {name} は実行できる形で登録されていません: {problem}"}
            registration = check_gate.find_configured(root / JOB_BOX, key)
        reason = prop.get("why")
        if isinstance(reason, str):
            reason = reason.strip()
        if level == "ask" and (not isinstance(reason, str) or not reason):
            return {"result": "denied", "why": "承認を頼む提案には理由（why）を付けてください"}
        entry = {"id": next_id(state, "a"), "action": action, "proposal": prop,
                 "summary": summarize(action, prop, policy), "created": iso(ts), "created_ts": ts}
        if registration is not None:
            entry["registration_id"] = registration["id"]
        if followed := followed_criteria(state, prop):
            entry["criteria"] = followed
        if level == "auto" and action == "hub.comment":
            comments.append(str(prop["body"]).strip())   # 報告はその場で書く（承認の記録を作らない）
            return {"result": "done"}
        if level == "auto":
            entry["status"] = "approved"
            entry["decided_by"] = "policy"
            entry["approved_hash"] = act_approval_hash(entry, policy)   # 自動でも登録の argv をこの時点で固定する
            state["approvals"].append(entry)
            to_run.append(entry)
            return {"result": "accepted", "id": entry["id"]}
        entry["status"] = "pending"
        entry["approved_hash"] = act_approval_hash(entry, policy)
        entry["recommendation"] = "実行する"
        entry["recommendation_reason"] = reason
        state["approvals"].append(entry)
        comments.append(approval_comment(state, entry))
        return {"result": "asked", "id": entry["id"]}
    if kind == "ask":
        if prop.get("tag") in ("pattern", "reply-send"):
            return {"result": "denied", "why": "pattern または reply の提案から確認を作成してください"}
        if proactive:
            prop = {**prop, "auto_follow": False}
        return handle_ask(state, prop, ts, comments)
    if kind == "pattern":
        return handle_pattern(state, prop, ts, comments)
    if kind == "reply":
        return handle_reply_draft(d, state, policy, prop, ts, comments)
    if kind == "routine":
        try:
            return routines.handle(d, state, policy, prop, ts, comments, routine_api(d))
        except routines.RoutineError as e:
            return {"result": "denied", "why": str(e)}
    if kind == "wait":
        try:
            until = parse_until(prop.get("until"))
        except (TypeError, ValueError):
            return {"result": "denied", "why": f"until が読めない: {prop.get('until')}"}
        state["next_wake"] = until
        return {"result": "done", "until": iso(until)}
    if kind == "done":
        if intake_unfinished(state):
            return {"result": "denied", "why": "受け付け確認が終わるまで完了にはできない"}
        evidence = [str(e) for e in (prop.get("evidence") or [])]
        check = policy.get("done_check") or []
        if check:
            root = configured_root(d)

            def reload() -> dict:   # 共通の排他の中で最新の policy.json を読み直す
                spec = done_check_spec(root, load_policy(d))
                if spec is None:
                    raise check_gate.GateError("完了の検査が policy.json から消えました", "removed")
                return spec

            # ウィザードで明示登録した版だけを固定コピーから動かす。登録なし・不一致・指紋を作れないものは
            # 動かさず、完了も認めない（通過にしない）。旧版の state の done_check_pin は使わない（自動固定しない）
            status, code, out = run_registered(root / JOB_BOX, check_gate.done_check_key(root), reload)
            if status == "not_run":
                comments.append("完了と報告しましたが、完了の検査を実行しませんでした（goalie system setup の"
                                f"「検査・設定コマンドを承認・登録する」で登録するか、policy.json の done_check を直してください）: {out}。続けます。")
                return {"result": "denied", "why": "完了の検査を実行しない形", "check": out}
            if code != 0:
                comments.append("完了と報告しましたが、完了の検査が通りませんでした。続けます。\n" + out[-COMMENT_TAIL:])
                return {"result": "denied", "why": "完了の検査が通らない", "check": out}
            state["status"] = "done"
            comments.append("完了しました。\n" + "\n".join(f"- {e}" for e in evidence))
            return {"result": "done"}
        state["status"] = "review"
        address = addr(state)
        reply = f"「{address}」で始めて返信" if address else "この issue へのコメントで返信"
        comments.append(f"完了したと報告しています。確かめてください（続けるなら{reply}）。\n"
                        + "\n".join(f"- {e}" for e in evidence))
        return {"result": "done", "status": "review"}
    return {"result": "denied", "why": f"知らない提案: {kind}"}


def expire_approvals(d: Path, state: dict, policy: dict, ts: float) -> None:
    days = float(policy.get("approval_expire_days") or 0)
    if days <= 0:
        return
    for entry in state["approvals"]:
        if entry.get("status") == "pending" and ts - float(entry.get("created_ts") or ts) > days * 86400:
            entry["status"] = "expired"
            put_event(d, state, {"from": "goalie", "text": f"{entry['id']}（{entry.get('summary', '')}）は返事が無いまま {days:g} 日たったので取り下げました"}, ts)
            append_journal(d, {"kind": "approval", "id": entry["id"], "result": "expired"}, ts)


def trim_approvals(state: dict) -> None:
    live = [x for x in state["approvals"] if x.get("status") in ("pending", "approved", "running")]
    old = [x for x in state["approvals"] if x not in live]
    state["approvals"] = old[-APPROVAL_KEEP:] + live



def llm_writable_extra(root: Path) -> list:
    """root（ワークスペース/目標フォルダ）以外で LLM が書ける場所（ハブの受け箱・登録した全ての振り先）。

    done_check・commands でも steps/Kiro と同じ許可境界にする。受け箱が無ければ空。
    """
    box = root / JOB_BOX
    if not box.is_dir():
        return []
    import runner

    return runner.llm_writable_dirs(box)

def execute(cwd: Path, policy: dict, entry: dict, reload_policy=None) -> dict:
    """承認された作用を 1 つ実行する（state のロックの外）。

    コマンドは共通の起動口（check_gate.run_configured）で動かす。共通の排他の中で最新の policy を読み直し、
    deny・承認の内容（argv・level・timeout・登録）・明示登録との一致を照合してから起動を確定する。"""
    prop = entry.get("proposal") or {}
    if str(entry.get("action") or "").startswith("routine."):
        return {"code": 0, "internal": True}      # 台帳の書き換えはロックの中で（act の後半）
    if entry.get("action") == "hub.comment":
        return {"code": 0, "comment": str(prop.get("body") or "").strip()}
    name = str(prop.get("name") or "")
    root = configured_root(cwd)
    box = root / JOB_BOX
    key = check_gate.command_key(root, name)
    expected = entry.get("approved_hash")

    def reload() -> dict:
        latest = reload_policy() if reload_policy is not None else policy
        if level_of(latest, "run", prop) == "deny":
            raise check_gate.GateError("今の policy でこのコマンドは deny になっています", "deny")
        if not expected or act_approval_hash(entry, latest) != expected:
            raise check_gate.GateError("承認した内容と今の内容が違います。もう一度提案してください", "approval-changed")
        current = check_gate.find_configured(box, key)
        if current is None or current.get("id") != entry.get("registration_id"):
            raise check_gate.GateError("承認した後に明示登録が変わりました。もう一度提案してください", "registration-changed")
        return command_spec(root, latest, name)

    status, code, out = run_registered(box, key, reload, str(prop.get("input") or ""))
    if status == "not_run":
        return {"code": -1, "output": f"実行しませんでした（{out}）"}
    return {"code": code, "output": out}


def cmd_act(a) -> int:
    d = Path(a.dir)
    ts = a.now if a.now is not None else now_ts()
    if is_workspace(d):
        return usage_error("ワークスペースには goalie work cycle を使ってください")
    work = d.resolve()
    if is_work_unit(work):
        return _act_work(work, ts)
    return _act(d, ts)


def _act_work(d: Path, ts: float) -> int:
    ws = workspace_root(d)
    with locked(ws), locked(d):
        workspace_file = ws / WORK / "workspace.json"
        workspace = read_json(workspace_file, {})
        state = load_state(d)
        if record_workspace_wake(workspace, state.get("inflight") or {}):
            write_json(workspace_file, workspace)
    result = _act(d, ts, ws=ws)
    with locked(ws):
        if d.is_dir():  # _act の後でアーカイブされた仕事は移動済み。
            with locked(d):
                sync_work_index(ws, d, load_state(d), ts)
    return result


def sync_work_index(ws: Path, d: Path, state: dict, ts: float) -> None:
    index = load_index(ws)
    entry = index["works"][state["work_id"]]
    issue = state.get("issue") or entry.get("issue")
    status = state["status"]
    request_close = status == "done" and issue is not None and entry.get("issue_state") != "close-requested"
    if entry["status"] == status and not request_close:
        return
    entry["status"] = status
    if request_close:
        row = {"kind": "issue", "result": "close-requested", "issue": issue}
        # journal を書いた後で止まっても、索引だけを更新する。
        if not any(all(previous.get(key) == value for key, value in row.items())
                   for previous in json_lines(d / "journal.jsonl")):
            append_journal(d, row, ts)
        entry.update(issue=issue, issue_state="close-requested")
    save_index(ws, index)


def auto_follow_questions(d: Path, state: dict, policy: dict, ts: float, comments: list[str]) -> None:
    delegation = policy.get("delegation") or {}
    hours = float(delegation.get("ask_auto_follow_hours") or 0)
    if hours <= 0:
        return
    for q in state["questions"]:
        if (q.get("answered_at") or not q.get("recommendation")
                or q.get("auto_follow") is False or q.get("tag") in AUTO_FOLLOW_EXCLUDED_TAGS):
            continue
        try:
            created = dt.datetime.fromisoformat(q["at"]).timestamp()
        except (KeyError, TypeError, ValueError):
            continue
        if ts - created < hours * 3600:
            continue
        qid, question, answer = q["id"], q.get("question", ""), q["recommendation"]
        q.update(answer=answer, answered_at=iso(ts), answered_by="goalie-auto",
                 auto_follow=True, recommendation_hit=True)
        put_event(d, state, {"from": "goalie", "question": qid,
                             "text": f"{qid} への返事: {answer}（質問: {question}）"}, ts)
        append_journal(d, {"kind": "question", "id": qid, "result": "auto-follow",
                           "question": q.get("question"), "recommendation": answer,
                           "answer": answer, "by": "goalie-auto"}, ts)
        comments.append(f"{qid}（{question}）は推奨「{answer}」で進めます。違う場合は返信で上書きできます。")


def reply_hit_counts(replies) -> tuple[int, int]:
    # 1 通の返信は終端の結果だけで数える（confirmed は送信完了まで数えない）。
    hits = misses = 0
    for row in replies:
        result = row.get("result")
        if result == "sent":
            hits += 1
        elif result in ("rejected", "stopped", "unknown"):
            misses += 1
    return hits + misses, hits


def pattern_graduation_counts(rows: list[dict]) -> tuple[int, int]:
    demoted_at = max((i for i, row in enumerate(rows)
                      if row.get("kind") == "pattern" and row.get("result") == "demoted"),
                     default=-1)
    return reply_hit_counts(row for row in rows[demoted_at + 1:] if row.get("kind") == "reply")


def judgment_test_result(pattern: dict, branch: str | None, body: str) -> str:
    if not has_reply_branch(pattern, branch) or forbidden_reply_elements(pattern, body):
        return "stop"
    return "send"


def replay_judgment_tests(d: Path, pattern: dict, rows: list[dict], *,
                          since_graduation: bool = False):
    boundaries = ("demoted", "graduated") if since_graduation else ("demoted",)
    cutoff = next((dt.datetime.fromisoformat(row["at"]) for row in reversed(rows)
                   if row.get("kind") == "pattern" and row.get("result") in boundaries), None)
    for case in json_lines(d / "judgment-tests.jsonl"):
        # 時刻は秒単位のため、境界と同時刻のケースは閉じた窓に属するものとして扱う。
        # `<` にすると降格と同時刻のケースが新しい窓に残り、降格直後の再卒業を妨げる。
        if cutoff is not None and dt.datetime.fromisoformat(case["at"]) <= cutoff:
            continue
        # 分岐条件は自由記述。人が選び直した分岐は履歴に残し、集計は記録済みの分岐で再生する。
        yield case, judgment_test_result(pattern, case["branch"], case["body"]) == case["expected"]


def judgment_test_pass_rate(d: Path, pattern: dict, rows: list[dict] | None = None, *,
                            since_graduation: bool = False) -> tuple[int, int]:
    if rows is None:
        rows = list(json_lines(d / "journal.jsonl"))
    total = passed = 0
    for _, hit in replay_judgment_tests(d, pattern, rows, since_graduation=since_graduation):
        total += 1
        passed += hit
    return total, passed


def update_pattern_delegation(d: Path, state: dict, policy: dict, ts: float, comments: list[str]) -> None:
    pattern = state.get("pattern") or {}
    if not state.get("work_id") or pattern.get("status") != "registered":
        return
    if pattern.get("send_permission") == "auto":
        return
    rows = list(json_lines(d / "journal.jsonl"))
    delegation = policy.get("delegation") or {}
    graduated = pattern.get("delegation") == "auto"
    total, passed = judgment_test_pass_rate(d, pattern, rows, since_graduation=graduated)
    judgment_rate = passed / total if total else None
    judgment = {"judgment_total": total, "judgment_passed": passed, "judgment_rate": judgment_rate}
    phase = "demotion" if graduated else "graduation"
    count_key = f"pattern_{phase}_judgment_min_count"
    rate_key = f"pattern_{phase}_judgment_min_rate"
    defaults = DEFAULT_POLICY["delegation"]
    judgment_below_min = (
        judgment_rate is not None
        and total >= int(delegation.get(count_key, defaults[count_key]))
        and judgment_rate < float(delegation.get(rate_key, defaults[rate_key]))
    )
    if graduated:
        # 降格は卒業後の実績だけで判定する（卒業前の古い実績に引きずられない）。
        graduated_at = max((i for i, row in enumerate(rows)
                              if row.get("kind") == "pattern" and row.get("result") == "graduated"),
                             default=-1)
        processed, hits = reply_hit_counts(row for row in rows[graduated_at + 1:]
                                           if row.get("kind") == "reply")
        demotion_min = int(delegation.get("pattern_demotion_min_count", 3))
        demotion_rate = float(delegation.get("pattern_demotion_rate", 0.5))
        rate = hits / processed if processed else None
        reply_below_min = rate is not None and processed >= demotion_min and rate < demotion_rate
        if not (reply_below_min or judgment_below_min):
            return
        pattern["delegation"] = "confirm"
        append_journal(d, {"kind": "pattern", "result": "demoted",
                           "processed": processed, "rate": rate, **judgment}, ts)
        comments.append("返信予約を確認ありに戻しました。送信前に確認します。")
        return
    # 卒業も、最後の降格より後の実績だけで判定する（降格直後の即時再卒業を防ぐ）。
    processed, hits = pattern_graduation_counts(rows)
    min_count = int(delegation.get("pattern_graduation_min_count", 5))
    min_rate = float(delegation.get("pattern_graduation_min_rate", 0.8))
    if not processed or processed < min_count or hits / processed < min_rate or judgment_below_min:
        return
    pattern["delegation"] = "auto"
    append_journal(d, {"kind": "pattern", "result": "graduated",
                       "processed": processed, "rate": hits / processed, **judgment}, ts)
    channel = (pattern.get("target") or {}).get("channel")
    if reply_channel_allowed(policy, channel):
        comments.append("返信予約が卒業しました。範囲内の返信は自動送信します。")
    else:
        comments.append("返信予約が卒業しました。この経路では送信前に人の確認が入ります。")


def _act(d: Path, ts: float, *, ws: Path | None = None) -> int:
    comments: list[str] = []
    auto_approved: set[str] = set()
    with locked(d):
        state = load_state(d)
        reply_send = state.get("reply_send") or {}
        policy = load_policy(d)
        if (reply_send.get("status") == "sending" and not reply_send.get("held")
                and reply_send.get("comment") not in state["held"]):
            reply_send["status"] = "unknown"
            append_journal(d, {"kind": "reply", "result": "unknown", "branch": reply_send.get("branch")}, ts)
            message = "前回の返信送信の結果が確認できません。再送しません。"
            put_event(d, state, {"from": "goalie", "text": message}, ts)
            comments.append(message)
        pattern = state.get("pattern") or {}
        channel = (pattern.get("target") or {}).get("channel")
        if (reply_send.get("status") == "sending" and reply_send.get("via") == "auto"
                and reply_send.get("comment") in state["held"]
                and not reply_channel_allowed(policy, channel)):
            # 静かな時間帯に保留した返信にも、現在の経路の承認ポリシーを適用する。
            index = reply_send.get("held_index")
            if type(index) is int and 0 <= index < len(state["held"]):
                state["held"].pop(index)
            else:
                state["held"].remove(reply_send["comment"])
            state.pop("reply_send")
            handle_reply_draft(d, state, policy, reply_send, ts, comments, previously_auto=True)
        comment_file = meta_path(d) / "hub-comment.txt"
        if comment_file.exists():
            comment_file.unlink()
        to_run: list[dict] = []
        if not job_busy(d):                       # まだ終わっていない依頼の提案は、次の act で片付ける
            _take_proposals(d, state, policy, ts, comments, to_run, auto_approved)
            if ws is None:
                try:
                    routines.advance(d, state, policy, ts, comments, routine_api(d))
                except (routines.RoutineError, OSError) as e:
                    comments.append(f"業務を進められませんでした: {e}")
        expire_approvals(d, state, policy, ts)
        auto_follow_questions(d, state, policy, ts, comments)
        update_pattern_delegation(d, state, policy, ts, comments)
        for entry in state["approvals"]:
            if entry.get("status") == "approved" and entry not in to_run:
                to_run.append(entry)              # 返事で承認されたもの
        for entry in state["approvals"]:
            if entry.get("status") == "running" and ts - float(entry.get("started_ts") or 0) > RUNNING_STALE_SEC:
                entry["status"] = "failed"        # 前の act が実行の途中で止まった。二重に動かさないよう、やり直さない
                put_event(d, state, {"from": "goalie", "approval": entry["id"],
                                     "text": f"{entry['id']}（{entry.get('summary', '')}）は実行の途中で止まったようです。結果は分かりません"}, ts)
                comments.append(f"{entry['id']}（{entry.get('summary', '')}）は実行の途中で止まったようです。結果を確かめてください")
                append_journal(d, {"kind": "run", "id": entry["id"], "result": "lost"}, ts)
        for entry in list(to_run):
            expected = entry.get("approved_hash")
            actual = act_approval_hash(entry, policy)
            if expected:
                append_journal(d, {"kind": "approval-hash", "id": entry["id"], "approved_hash": expected,
                                   "actual_hash": actual, "result": "match" if actual == expected else "mismatch"}, ts)
            # 承認した内容（コマンドは policy に登録された argv も）と違えば実行しない。コマンドの実行で承認の
            # 内容の記録が無いもの（この版より前の承認）も、何を承認したか確かめられないので実行しない（fail-closed）
            denied_now = entry.get("action") == "run" and level_of(policy, "run", entry.get("proposal") or {}) == "deny"
            if denied_now or (expected and actual != expected) or (not expected and entry.get("action") == "run"):
                to_run.remove(entry)
                entry["status"] = "failed"
                entry["finished"] = iso(ts)
                why = ("今の policy でこのコマンドは deny になっている" if denied_now else
                       "承認した内容と今の内容（policy.json に登録されたコマンド・level・timeout・スクリプトの版を含む）が違う"
                       if expected else "承認した内容の記録が無い")
                text = f"{entry['id']}（{entry.get('summary', '')}）は{why}ので実行しませんでした。必要ならもう一度提案してください"
                put_event(d, state, {"from": "goalie", "approval": entry["id"], "text": text}, ts)
                comments.append(text)
                append_journal(d, {"kind": "run", "id": entry["id"], "action": entry.get("action"),
                                   "result": "blocked", "why": why}, ts)
                continue
            entry["status"] = "running"
            entry["started_ts"] = ts
        save_state(d, state)

    results = [(entry["id"], execute(ws or d, policy, entry, lambda: load_policy(d))) for entry in to_run]

    with locked(d):
        state = load_state(d)
        for aid, res in results:
            entry = find_approval(state, aid) or {}
            ok = res["code"] == 0
            entry["status"] = "done" if ok else "failed"
            entry["finished"] = iso(ts)
            append_journal(d, {"kind": "run", "id": aid, "action": entry.get("action"),
                               "proposal": entry.get("proposal"), "code": res["code"],
                               "output": res.get("output", "")}, ts)
            if res.get("internal"):
                try:
                    routines.on_approved(d, state, policy, entry, ts, comments, routine_api(d))
                except (routines.RoutineError, OSError) as e:
                    entry["status"] = "failed"
                    comments.append(f"{aid}（{entry.get('summary', '')}）を進められませんでした: {e}")
                continue
            if "comment" in res:
                comments.append(res["comment"])
                continue
            word = "動かしました" if ok else "失敗しました"
            tail = (res.get("output") or "").strip()
            put_event(d, state, {"from": "goalie", "approval": aid,
                                 "text": f"{aid}（{entry.get('summary', '')}）を{word}（終了コード {res['code']}）\n{tail}"}, ts)
            if entry.get("decided_by") != "policy" or not ok:
                comments.append(f"{aid}（{entry.get('summary', '')}）を{word}（終了コード {res['code']}）"
                                + (f"\n{tail[-COMMENT_TAIL:]}" if tail else ""))
        trim_approvals(state)

        reply_send = state.get("reply_send") or {}
        if reply_send.get("status") == "queued":
            comments.append(reply_send["comment"])
            reply_send["status"] = "sending"

        quiet = in_quiet(str(policy.get("quiet_hours") or ""), ts)
        held_reply_changed = False
        if state["held"] and not quiet:
            held = state["held"]
            if reply_send.get("status") == "sending" and reply_send.get("via") == "auto":
                index = reply_send.get("held_index")
                if type(index) is int and 0 <= index < len(held):
                    if held[index] != reply_send.get("comment"):
                        held.pop(index)
                        held_reply_changed = True
                elif reply_send.get("held") and reply_send.get("comment") not in held:
                    # 古い保留記録では返信を特定できないため、保留分の配送を止める。
                    held.clear()
                    held_reply_changed = True
            comments = held + comments
            state["held"] = []

        if (reply_send.get("status") == "sending" and reply_send.get("via") == "auto"
                and (held_reply_changed or (reply_send.get("comment") in comments
                                             and reply_send_diverged(state, reply_send)))):
            # 承認後に文案が変わっている。送らずに下書きと確認の質問に回す。
            if reply_send.get("comment") in comments:
                comments.remove(reply_send["comment"])
            body = reply_send.get("body")
            branch = reply_send.get("branch")
            state.pop("reply_send")
            comments.append("承認後に返信文案が変わったため、自動送信を止めました")
            result = "stopped"
            if nonblank(body):
                result = "draft"
                state["reply_draft"] = {"branch": branch, "body": body, "at": iso(ts)}
                comments.append("返信の下書き:\n" + body)
                handle_ask(state, {
                    "tag": "reply-send", "question": "この返信を送りますか", "options": ["送る", "送らない"],
                    "recommendation": "送る", "reason": "承認した返信文案と現在の文案が一致しないため",
                    "auto_follow": False,
                }, ts, comments)
                state["questions"][-1].update(reply_result=result, reply_branch=branch)
            append_journal(d, {"kind": "reply", "result": result, "branch": branch,
                               "hash_mismatch": True}, ts)
            reply_send = {}

        if comments and quiet:
            if reply_send.get("status") == "sending" and reply_send.get("comment") in comments:
                if reply_send.get("via") == "auto":
                    reply_send["held_index"] = len(state["held"]) + comments.index(reply_send["comment"])
                reply_send["held"] = True         # 送信文が保留に回った印（次回の中断判定で使う）
            state["held"].extend(comments)        # 静かにする時間帯は溜めて、明けてから書く
            comments = []
        address = addr(state)
        heading = f"{address[:-1]}より】\n\n" if address else ""
        text = heading + "\n\n".join(comments) + "\n"
        if comments and not address:
            remember_sent_comment(state, text, ts)
        save_state(d, state)

        if comments:
            comment_file = meta_path(d) / "hub-comment.txt"
            comment_file.write_text(text, encoding="utf-8")
            if reply_send.get("status") == "sending" and reply_send.get("comment") in comments:
                reply_send["status"] = "sent"
                append_journal(d, {"kind": "reply", "result": "sent", "branch": reply_send.get("branch")}, ts)
                save_state(d, state)
            print(str(comment_file))
    if ws is None:
        reconcile_discovery(d, ts, auto_approved)
        refresh_proposal_checks(d, policy, ts)
    return EXIT_OK


def _take_proposals(d: Path, state: dict, policy: dict, ts: float, comments: "list[str]", to_run: "list[dict]",
                    auto_approved: set[str]) -> None:
    proposals = sorted_files(d / "outbox", ".json")
    inflight = state.get("inflight") or {}
    evaluating = inflight.get("kind") == "discovery"
    code = evaluation_code(d, inflight) if evaluating else None
    evaluated = {}
    if evaluating:
        ident = inflight["evaluation_id"]
        evaluated = {row["file"]: row for row in json_lines(d / "journal.jsonl")
                     if row.get("kind") == "proposal" and row.get("evaluation_id") == ident}
        if not proposals:
            restore_inflight(d, state)
            if not evaluated:
                result = "empty" if code == 0 else "evaluation-unknown" if code is None else "evaluation-failed"
                append_journal(d, {"kind": "act", "evaluation_id": ident,
                                   "result": result, "code": code}, ts)
            return
    if not proposals and state.pop("discovery_outbox", None):
        for p in sorted_files(meta_path(d) / "inflight", ".json"):
            p.unlink()
        state["inflight"] = None
        state.pop("pending_tries", None)
        return
    if not proposals:
        inflight = state.get("inflight")
        if not inflight:
            return
        tries = int(inflight.get("tries") or 0) + 1
        moved = restore_inflight(d, state)
        if tries > MAX_RETRIES:
            dropped = meta_path(d) / "dropped"
            dropped.mkdir(parents=True, exist_ok=True)
            for p in moved:
                os.replace(p, dropped / p.name)
            state.pop("pending_tries", None)
            append_journal(d, {"kind": "act", "result": "dropped", "why": "提案が無い回が続いたので出来事を捨てた", "events": len(moved)}, ts)
            return
        state["pending_tries"] = tries
        reasons = inflight.get("reasons") or []
        if "start" in reasons:
            state["last_wake"] = None             # 始めの回をやり直す
        if "due" in reasons and state.get("next_wake") is None:
            state["next_wake"] = ts               # 期限の回をやり直す
        append_journal(d, {"kind": "act", "result": "retry", "why": "提案が 1 件も無かった", "tries": tries}, ts)
        return

    proactive = ((state.get("inflight") or {}).get("reasons") or []) == ["proactive"]
    prepared = state["inflight"].get("waiting", "") if proactive else ""
    done_dir = meta_path(d) / "outbox-done"
    done_dir.mkdir(parents=True, exist_ok=True)
    for p in proposals:
        if p.name in evaluated:
            row = evaluated[p.name]
            received = dt.datetime.fromisoformat(row["at"]).timestamp()
            os.replace(p, done_dir / f"{stamp(received)}-{inflight['evaluation_id']}-{p.name}")
            continue
        previous = (state.get("discovery_outbox") or {}).get(p.name)
        if previous:
            os.replace(p, done_dir / previous)
            continue
        job = state.get("routine") or {}
        try:
            prop = json.loads(p.read_text(encoding="utf-8-sig"))
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            entry, prop = {"result": "denied", "why": f"JSON が読めない: {e}"}, None
        else:
            if evaluating and isinstance(prop, dict):
                if code == 0:
                    entry = receive_discovery(d, policy, inflight, p.name, prop, ts)
                elif code is None:
                    entry = {"result": "denied", "why": "評価の終了コードが確認できない"}
                else:
                    entry = {"result": "denied", "why": "Discovery 評価が正常終了していません"}
            elif isinstance(prop, dict):
                entry = handle(d, state, policy, prop, ts, comments, to_run, proactive)
                if prepared and prop.get("kind") == "note" and entry.get("result") == "done":
                    state["prepared_waiting"] = prepared
            else:
                entry, prop = {"result": "denied", "why": "JSON がオブジェクトでない"}, None
        if evaluating and "auto" in entry:
            auto_approved.add(entry["id"])
        row = {"kind": "proposal", "file": p.name, "proposal": prop, **entry}
        if evaluating:
            row["evaluation_id"] = inflight["evaluation_id"]
        if isinstance(prop, dict) and prop.get("kind") == "done" and not proactive and state.get("discovery_active"):
            result_id = "done-" + uuid.uuid4().hex
            row.update(result_id=result_id, proposal_ids=state["discovery_active"][:])
            if entry["result"] == "done" and entry.get("status") != "review":
                state["discovery_active"] = []
            state.setdefault("discovery_done", []).append(result_id)
        append_journal(d, row, ts)
        suffix = f"{inflight['evaluation_id']}-" if evaluating else ""
        archive = f"{stamp(ts)}-{suffix}{p.name}"
        if row.get("result_id") or (job.get("discovery_id") and isinstance(prop, dict)
                                    and prop.get("kind") == "routine" and prop.get("id") == job["id"]):
            state.setdefault("discovery_outbox", {})[p.name] = archive
            save_state(d, state)
        os.replace(p, done_dir / archive)

    for p in sorted_files(meta_path(d) / "inflight", ".json"):
        p.unlink()
    state["inflight"] = None
    state.pop("pending_tries", None)
    state.pop("discovery_outbox", None)


def json_lines(path: Path):
    try:
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    yield row
    except FileNotFoundError:
        pass


def read_queued_proposal(path: Path) -> dict:
    try:
        row = read_proposal(path)
        dt.datetime.fromisoformat(row.get("received_at", "")).timestamp()
        ids = row.get("signal_ids", [])
        if isinstance(ids, list) and all(isinstance(ident, str) for ident in ids):
            return row
    except (OSError, ValueError, TypeError, OverflowError):
        pass
    return {}


def proposal_queue(d: Path) -> list[dict]:
    paths = sorted_files(discovery.index_dir(d) / "proposals", ".json")
    return [row for path in paths if (row := read_queued_proposal(path))]


def proposal_remaining(config: dict, rows: list[dict], ts: float) -> int:
    # 本人が「今日」のカードや既存ノートで選んだ提案は、ここの枠では数えない。
    used = sum(today(dt.datetime.fromisoformat(received).timestamp()) == today(ts)
               for row in rows if (received := row.get("received_at")) and row.get("origin") not in ("events", "knowledge"))
    return max(0, config["proposals_per_day"] - used)


def evaluation_code(d: Path, inflight: dict) -> int | None:
    """評価の起床後に受け箱へ置かれた最新の同名依頼の結果を返す。"""
    box = d / JOB_BOX
    since = dt.datetime.fromtimestamp(inflight["since"]).strftime("%Y%m%d-%H%M%S%f")
    jobs = [(job.name, False) for job in sorted_files(box / "done", f"-{JOB_LABEL}.md")]
    jobs.extend((job.name.removesuffix(".withdrawn.md") + ".md", True)
                for job in sorted_files(box / "tmp", f"-{JOB_LABEL}.withdrawn.md"))
    current = [(name, withdrawn) for name, withdrawn in jobs if name[:len(since)] >= since]
    if is_workspace(d):
        import runner
        for name, withdrawn in sorted(current, reverse=True):
            job_id = Path(name).stem
            meta = runner.job_meta(box, "tmp" if withdrawn else "done",
                                   job_id + ".withdrawn" if withdrawn else job_id)
            if not meta.get("evaluation_id") or meta["evaluation_id"] != inflight.get("evaluation_id"):
                continue
            if withdrawn or runner._posts_status(box, meta, job_id) != "ok":
                return 3
            inflight["evaluation"] = meta["evaluation"]
            current = [(name, False)]
            break
        else:
            return None
    if not current:
        return None
    name, withdrawn = max(current)
    if withdrawn:
        return 3
    with contextlib.suppress(FileNotFoundError):
        for line in (box / "results" / name).read_text(encoding="utf-8-sig").splitlines():
            if line.strip():
                return {"status: ok": 0, "status: failed": 1}.get(line.strip().lower())
    return None


def receive_discovery(d: Path, policy: dict, inflight: dict, filename: str, prop: dict, ts: float,
                      *, workspace_mode: bool = False) -> dict:
    def denied(reason):
        return {"result": "denied", "why": reason}

    ident = inflight["evaluation_id"]
    if prop.get("kind") != "propose":
        return denied("今回の評価の propose ではありません")
    try:
        folder = discovery.index_dir(d)
        evaluation = inflight.get("evaluation") or read_json(folder / "evaluation.json", {})
        if workspace_mode and "evaluation" in inflight and evaluation_source_status(d, evaluation) != "ok":
            return denied("評価時の出典を確認できません")
        if evaluation.get("id") != ident:
            return denied("対応する評価資料がありません")
        pid = "p" + hashlib.sha256(f"{ident}/{filename}".encode()).hexdigest()[:32]
        path = folder / "proposals" / f"{pid}.json"
        receipt = {"result": "accepted", "id": pid}
        if path.exists():
            prior = read_json(path, {})
            if "auto" in prior:
                receipt["auto"] = prior["auto"]
            return receipt
        if not discovery.proposal_fields(prop):
            return denied("propose の必須項目または列挙値が不正です")
        config = discovery.parse_policy(policy, d)
        if not config["enabled"]:
            return denied("Discovery が無効です")
        active = {row["id"]: row for row in discovery.active_signals(d)}
        coverage = read_json(folder / "coverage.json", {}).get("roots", {})
        evidence = {}
        for label in prop["sources"]:
            matches = evaluation["sources"].get(label)
            if not matches or "://" in label:
                return denied(f"提示されていない出典: {label}")
            if label not in prop["why"]:
                return denied(f"why に出典がありません: {label}")
            for source in matches:
                sid = source["signal_id"]
                row = active.get(sid)
                if not row or any(row[k] != source[k] for k in ("source_path", "kind")) or not (
                    discovery.current_source(config, source, unchanged=True, coverage=coverage)
                ):
                    return denied(f"変更・無効化されたか読み取れない出典: {label}")
                evidence[sid] = source
        rows = proposal_queue(d)
        for row in rows:
            prior_ids = set(row.get("signal_ids", []))
            if prior_ids == evidence.keys() or (row.get("status") == "rejected" and prior_ids.intersection(evidence)):
                return denied("同じ出典の仕事は受付済みまたは却下済みです")
        import event_list
        if event_list.settled(d, {"evidence": list(evidence.values())}, rows):
            return denied("同じ投稿は「今日」のカードか出来事ノートで扱いを決めています")
        if not proposal_remaining(config, rows, ts) or sum(
            row.get("evaluation_id") == ident for row in rows
        ) >= evaluation["remaining"]:
            return denied("提案の受付枠を使い切りました")
        if any(source["kind"] in discovery.OPERATION_KINDS for source in evidence.values()):
            if any(today(dt.datetime.fromisoformat(row["received_at"]).timestamp()) == today(ts)
                   and any(source.get("kind") in discovery.OPERATION_KINDS for source in row.get("evidence", []))
                   for row in rows):
                return denied("運用改善の提案は1日1件までです")
        record = {key: prop[key] for key in ("title", "why", "sources", "size", "risk", "suggested_route")}
        if any("visibility" in source for source in evidence.values()):
            import posts
            record["visibility"] = posts.visibility(*evidence.values())
        # 提案を作る直前に根拠の投稿の今の区分と版を照合する（理由には本文やパスを出さない）。
        cache = {}
        visibility, state = proposal_sources(d, dict(record, evidence=list(evidence.values())), cache)
        if state != "ok":
            return denied("根拠の投稿を確認できないか、変更されています")
        if visibility == "private":
            if not (cache.get("snapshot") or {}).get("allow_private"):
                return denied("非共有の投稿に基づく提案は受け付けません")
            record["visibility"] = "private"
        record.update(id=pid, evaluation_id=ident, signal_ids=sorted(evidence), evidence=list(evidence.values()),
                      status="pending", received_at=iso(ts), decision=None, append_target=None)
        import derivatives
        record["source_ids"] = derivatives.stamp_ids("proposal", posts_identities(record))
        if not workspace_mode:
            record["append_target"] = discovery_append_target(config, record)
        # 自動承認の効力は登録まで。実行は登録先の policy・フック・done_check に従う。
        if record.get("visibility") != "private" and discovery.approval_requirement(config, record) is None:
            auto = discovery.auto_execute_match(config, record)
            if auto is not None:
                record.update(status="approved", auto=auto, decision={
                    "at": iso(ts), "by": "policy",
                    "reason": f"auto_execute の「{auto}」に一致し、require_approval に当たらないため自動承認",
                })
                receipt["auto"] = auto
        if record["status"] == "pending":
            max_pending = config.get("max_pending", 0)
            if max_pending > 0 and sum(row.get("status") == "pending" for row in rows) >= max_pending:
                return denied(f"承認待ちの提案が上限（{max_pending}件）に達しています")
            record["check"] = check_record("queued", proposal_digest(record), ts)
        import posts
        if key := posts.proposal_reply(record):
            import today_pilot
            with posts.reply_lock(d):
                if today_pilot.owns_reply(d, key) or any(posts.proposal_reply(row) == key for row in proposal_queue(d)):
                    return denied("同じ版の返信は既に扱っています")
                write_json(path, record)
        else:
            write_json(path, record)
        return receipt
    except (discovery.SOURCE_ERRORS + (routines.RoutineError,)) as e:
        return denied(f"Discovery の照合に失敗しました: {e}")


def discovery_append_target(config: dict, proposal: dict) -> dict | None:
    ids = set(proposal["signal_ids"])
    paths = {source["source_path"] for source in proposal["evidence"]}

    def matches(record):
        refs = {discovery.path_key(Path(path)) for path in record.get("source_paths") or []
                if isinstance(path, str) and Path(path).is_absolute()}
        return bool(ids.intersection(record.get("signal_ids") or []) or paths.intersection(refs))

    root = config.get("goal_root")
    if root and root.is_dir():
        for target in sorted(root.iterdir()):
            if target.is_symlink() or not (target / "state.json").is_file():
                continue
            state = load_state(target)
            if any(not link.get("machine") and matches(link) for link in state.get("discovery_links", {}).values()):
                return {"kind": "goal", "dir": str(target)}
            goal = target / "goal.md"
            if goal.is_file():
                body = goal.read_text(encoding="utf-8-sig")
                tokens = re.findall(r"`([^`\n]+)`|\]\(([^)\n]+)\)", body)
                refs = {code or link.split("#", 1)[0] for code, link in tokens}
                file_refs = {discovery.path_key(target / ref) for ref in refs
                             if ref and "://" not in ref and ("/" in ref or "\\" in ref or Path(ref).suffix)}
                if ids & refs or paths & file_refs:
                    return {"kind": "goal", "dir": str(target)}
    target = config.get("routine_dir")
    if target and (target / "state.json").is_file():
        for source in proposal["evidence"]:
            parts = inside(work_path(target) / "runs", Path(source["source_path"]))
            if parts and len(parts) == 2 and parts[1].endswith(".json"):
                name, run_id = parts[0], Path(parts[1]).stem
                run = routines.load_run(target, name, run_id)
                if run and run.get("machine") == name and run.get("id") == run_id:
                    return {"kind": "routine", "dir": str(target), "machine": name,
                            "action": "improve", "run_id": run_id}
        for name, record in routines.load_registry(target).items():
            if matches(record) or matches(record.get("draft") or {}):
                return {"kind": "routine", "dir": str(target), "machine": name}
        state = load_state(target)
        for link in state.get("discovery_links", {}).values():
            if link.get("machine") and matches(link):
                return {"kind": "routine", "dir": str(target), "machine": link["machine"]}
    return None


def discovery_plan(config: dict, proposal: dict) -> dict:
    append = proposal.get("append_target")
    if append:
        plan = dict(append, append=True)
    elif proposal["suggested_route"] == "routine":
        target = config.get("routine_dir")
        if not target:
            raise ValueError("routine_dir が未設定です")
        plan = {"kind": "routine", "dir": str(target), "machine": proposal["id"]}
    else:
        root = config.get("goal_root")
        if not root:
            raise ValueError("goal_root が未設定です")
        plan = {"kind": "goal", "dir": str(root / proposal["id"])}
    plan["event_id"] = "discovery-" + proposal["id"]
    if plan["kind"] == "routine":
        plan["job_key"] = proposal["id"]
    target = Path(plan["dir"])
    root = config.get("goal_root")
    if target.resolve() != target or (
        plan["kind"] == "goal" and (not root or target.parent != root or not root.is_dir())
    ) or (plan["kind"] == "routine" and target != config.get("routine_dir")):
        raise ValueError("登録先が現在の policy の範囲にありません")
    return plan


def discovery_history(d: Path, proposal: dict, event: str, status: str, reason: str, ts: float,
                      ref: dict | None = None, result_id: str = "") -> None:
    path = discovery.index_dir(d) / "history.jsonl"
    event_id = ":".join(filter(None, (proposal["id"], event, result_id)))
    if any(row.get("event_id") == event_id for row in json_lines(path)):
        return
    row = {"event_id": event_id, "at": iso(ts), "proposal_id": proposal["id"],
           "signal_ids": proposal.get("signal_ids", []), "event": event, "status": status,
           "reason": reason, "execution_ref": ref}
    if "visibility" in proposal:
        row["visibility"] = proposal["visibility"]
    if event == "decision" and proposal.get("auto"):
        row["decision"] = proposal["decision"]
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(row, ensure_ascii=False) + "\n")


def register_discovery(plan: dict, proposal: dict, ts: float) -> dict:
    target = Path(plan["dir"])
    pid = proposal["id"]
    is_goal = plan["kind"] == "goal"
    creating = is_goal and not plan.get("append")
    if not creating and not (target / "state.json").is_file():
        raise ValueError("登録先の目標がありません")
    if target.resolve() != target:
        raise ValueError("登録先の実体が変わりました")
    with locked(target, wait=0):
        if target.resolve() != target:
            raise ValueError("登録先の実体が変わりました")
        text = f'{proposal["title"]}\n\n{proposal["why"]}'
        details = {"signal_ids": proposal["signal_ids"],
                   "source_paths": [source["source_path"] for source in proposal["evidence"]]}
        import derivatives
        found = derivatives.proposal_ids(proposal)
        if found is not None:
            details["source_ids"] = found
        if "visibility" in proposal:
            details["visibility"] = proposal["visibility"]
        ref = {"kind": plan["kind"], "dir": str(target), "event_id": plan["event_id"]}
        if creating:
            work = work_path(target)
            marked = read_json(work / "discovery-origin.json", None) == pid
            if not marked:
                if any(p != work for p in target.iterdir()) or any(
                    p.name != "lock" for p in work.iterdir()
                ):
                    raise ValueError("提案 ID の登録先に別の仕事があります")
            if not marked:
                write_json(target / WORK / "discovery-origin.json", pid)
            if not (target / "state.json").exists():
                condition = ("1 回分の成果物または検証結果を示す" if proposal["suggested_route"] == "one-shot"
                             else "提案の目的を満たした成果物と、その確認結果を示す")
                (target / "goal.md").write_text(f"# {text}\n\n## 完了の条件\n\n- {condition}\n", encoding="utf-8")
                if hook_file_problem(hook_path(target)) is None:
                    write_json(hook_path(target), folder_hooks(sys.executable))
                # 書けない（リンクなど）ときはフックを置かずに目標の登録を続ける
                write_json(target / "policy.json", {**DEFAULT_POLICY, "actions": {"hub.comment": "deny", "run": "deny"},
                                                   "tools": {"shell": "allowlist"}})
                init_goal(target, pid, ts, discovery_links={pid: details}, discovery_active=[pid])
            return dict(ref, goal=load_state(target)["name"])

        state = load_state(target)
        ref["goal"] = state["name"]
        links = state.setdefault("discovery_links", {})
        link = links.get(pid)
        if link is None:
            statuses = ("active", "review") if is_goal else ("active",)
            if (job_busy(target) or state.get("inflight") or state.get("status") not in statuses
                    or sorted_files(target / "outbox", ".json")):
                raise ValueError("登録先の目標が使用中か、作業を受け付けられません")
            if is_goal:
                link = details
            else:
                link = register_discovery_routine(target, state, plan, details, text, ts)
            links[pid] = link
            save_state(target, state)
        if not link.get("delivered"):
            filename = f'{plan["event_id"]}.json'
            inbox = target / "inbox" / filename
            if not inbox.exists() and not (target / WORK / "inflight" / filename).exists():
                write_json(inbox, {"from": "discovery", "proposal_id": pid, "at": iso(ts),
                                   "text": link.get("message", text)})
            link["delivered"] = True
            save_state(target, state)
        if not is_goal:
            ref.update(machine=link["machine"], job_id=link["job_id"])
        return ref


def register_discovery_routine(target: Path, state: dict, plan: dict,
                               details: dict, text: str, ts: float) -> dict:
    policy = load_policy(target)
    if not routines.enabled(policy) or not routines.statemachine_dir(policy):
        raise ValueError("登録先で routines と statemachine の設定が必要です")
    if state.get("routine"):
        raise ValueError("業務係が使用中です")
    pid = plan["job_key"]
    name = plan["machine"]
    h = routine_api(target)
    messages = []
    h["event"] = lambda state, message, ts, base=None: messages.append(message)
    if plan.get("action") == "improve":
        entry = routines.find_entry(target, policy, name)
        prior = (routines.load_registry(target).get(name) or {}).get("draft") or {}
        if (not entry or entry.get("broken") or entry["status"] != "ready"
                or (prior.get("status") and prior.get("discovery_id") != pid) or state.get("routine_queue")):
            raise ValueError("業務の改善を始められる版と空き枠が必要です")
        routines.queue_improve(state, name, text, plan["run_id"], discovery_id=pid)
        routines.advance(target, state, policy, ts, [], h)
        job = state.get("routine")
        if not job or job.get("discovery_id") != pid:
            raise ValueError("業務の改善ジョブを開始できません")
        return {**details, "machine": name, "job_id": job["id"], "message": "\n".join([text, *messages])}
    if plan.get("append"):
        entry = routines.find_entry(target, policy, name)
        if entry is None or entry.get("broken") or entry["status"] not in ("ready", "unapproved"):
            raise ValueError("登録済みの有効なマシンが必要です")
        if routines.missing_inputs(entry, {}):
            raise ValueError("既存マシンに必要な入力が未指定です")
        if entry["status"] == "unapproved":
            digest = routines.digest(Path(entry["path"]))
            approvals = (item.get("proposal") or {} for item in state["approvals"]
                         if item.get("status") == "pending")
            if any(item.get("discovery_id") == pid and item.get("digest") == digest for item in approvals):
                raise ValueError("既存マシンの版の承認が必要です")
        request = {"action": "run", "machine": name, "request": text}
    else:
        request = {"action": "create", "name": name, "purpose": text, "request": text}
    comments = []
    result = routines.handle(target, state, policy, request, ts, comments, h, discovery_id=pid)
    if result["result"] == "asked" and result.get("id"):
        approval = find_approval(state, result["id"])
        approval["proposal"]["discovery_id"] = pid
        approval["approved_hash"] = act_approval_hash(approval, policy)   # 人の承認の前の内部の付与なので固定し直す
        state["held"].extend(comments)
        save_state(target, state)
        raise ValueError("既存マシンの版の承認を待っています")
    if result["result"] != "accepted":
        raise ValueError(result.get("why") or "業務ジョブを開始できません")
    return {**details, "machine": name, "job_id": result["id"], "message": "\n".join([text, *messages])}


def discovery_results(proposal: dict):
    ref = proposal["execution_ref"]
    target = Path(ref["dir"])
    if target.resolve() != target or not (target / "state.json").is_file():
        return
    # The target lock makes journal and state a consistent snapshot.
    with locked(target, wait=0):
        state = load_state(target)
        if ref["kind"] == "routine":
            name = ref["machine"]
            for path in sorted_files(work_path(target) / "runs" / name, ".json"):
                run = routines.load_run(target, name, path.stem)
                if (not run or run.get("machine") != name or run.get("id") != path.stem
                        or run.get("mode") not in ("trial", "run")):
                    continue
                if run.get("discovery_id") != proposal["id"] or run.get("discovery_job") != ref["job_id"]:
                    continue
                if (state.get("routine") or {}).get("id") == run["id"]:
                    continue
                status = ("failed" if run["escalate"] or not run["ok"]
                          else "progress" if run["mode"] == "trial" else "success")
                reason = "escalate" if run["escalate"] else run["summary"]
                yield run["id"], status, reason, dict(ref, run_id=run["id"])
            return
        committed = set(state.get("discovery_done") or [])
        for row in json_lines(target / "journal.jsonl"):
            ident = row.get("result_id")
            if ident not in committed or proposal["id"] not in row.get("proposal_ids", []):
                continue
            if row.get("status") == "review":
                status, reason = "pending", "人の確認待ち"
            elif row.get("result") == "done":
                status, reason = "success", "完了の検査が通りました"
            elif row.get("why") == "完了の検査が通らない":
                status, reason = "progress", row["why"]
            else:
                continue
            yield ident, status, reason, dict(ref, result_id=ident)


def reconcile_tool_change(hub, path, proposal, ts):
    if not proposal.get("tool_change"):
        return False
    if not proposal.get("execution_ref") and not proposal.get("decision_conflict") and not proposal.get("auto"):
        import tool_directives
        tool_directives.apply_change(hub, proposal)
        ref = {"kind": "tool-catalog"}
        proposal.update(execution_ref=ref)
        write_json(path, proposal)
    if proposal.get("execution_ref"):
        discovery_history(hub, proposal, "result", "success", "目録に追加した", ts,
                          proposal["execution_ref"], "catalog")
    return True


PRIVATE_SHARED_HELD = "根拠が非共有になったため、共有経由の承認では登録しません。本人の承認で進めてください"
PRIVATE_AUTO_HELD = "根拠が非共有になったため、自動承認では登録しません。本人の承認で進めてください"


def registration_held(hub: Path, path: Path, proposal: dict) -> str:
    """承認済みの提案を登録する直前の照合。登録してよければ空、自動承認を取り消すなら "revert"、
    止めるなら利用者向けの汎用の理由を返す。記録の区分は今の厳格な区分に合わせて保存する。"""
    if proposal.get("status") != "approved" or proposal.get("execution_ref") or proposal.get("decision_conflict"):
        return ""
    visibility, state = proposal_sources(hub, proposal)
    if mark_private(proposal, visibility):
        write_json(path, proposal)
    private = proposal.get("visibility") == "private"
    if private and proposal.get("auto"):
        return PRIVATE_AUTO_HELD if proposal.get("registration") else "revert"
    if state != "ok":
        return SOURCE_HELD[state]
    by = (proposal.get("decision") or {}).get("by", "")
    if private and isinstance(by, str) and by.startswith("teams:"):
        return PRIVATE_SHARED_HELD
    return ""


def hold_registration(path: Path, proposal: dict, reason: str) -> None:
    if proposal.get("registration_reason") != reason:
        proposal["registration_reason"] = reason
        write_json(path, proposal)


def reconcile_discovery(d: Path, ts: float, auto_approved: set[str]) -> None:
    if not (work_path(d) / "discovery" / "proposals").is_dir():
        return
    with locked(d):
        if job_busy(d) or load_state(d).get("inflight"):
            return
        rows = proposal_queue(d)
    for row in rows:
        if row.get("decision_conflict") or row.get("tool_approval"):
            continue
        if row["id"] in auto_approved or row.get("status") not in ("rejected", "approved"):
            continue
        path = discovery.index_dir(d) / "proposals" / f'{row["id"]}.json'
        with locked(d):
            if job_busy(d) or load_state(d).get("inflight"):
                return
            proposal = read_queued_proposal(path)
            status = proposal.get("status")
            if status not in ("rejected", "approved"):
                continue
            decision = proposal.get("decision") or {}
            if not isinstance(decision, dict):
                continue
            held = registration_held(d, path, proposal)
            if held == "revert":
                proposal.update(status="pending", decision=None)
                for key in ("auto", "registration_reason"):
                    proposal.pop(key, None)
                write_json(path, proposal)
                continue
            if held:
                hold_registration(path, proposal, held)
                continue
            if status == "approved" and proposal.get("auto") and not proposal.get("registration") and not proposal.get("execution_ref"):
                try:
                    config = discovery.parse_policy(load_policy(d), d)
                except discovery.SOURCE_ERRORS:
                    continue
                if (discovery.approval_requirement(config, proposal) is not None
                        or discovery.auto_execute_match(config, proposal) != proposal["auto"]):
                    proposal.update(status="pending", decision=None)
                    del proposal["auto"]
                    write_json(path, proposal)
                    continue
            discovery_history(d, proposal, "decision", status, decision.get("reason", ""), ts)
            if (status != "approved" or proposal.get("decision_conflict")
                    or reconcile_tool_change(d, path, proposal, ts)):
                continue
            plan = None
            if not proposal.get("execution_ref"):
                try:
                    config = discovery.parse_policy(load_policy(d), d)
                    if not config["enabled"]:
                        raise ValueError("Discovery が無効です")
                    if not proposal.get("evidence") or not all(
                        discovery.current_source(config, item, unchanged=False) for item in proposal["evidence"]
                    ):
                        raise ValueError("現在の policy で読めない出典があります")
                    if not proposal.get("registration"):
                        latest = discovery_append_target(config, proposal)
                        recorded = proposal.get("append_target")
                        if recorded and recorded != latest:
                            raise ValueError("追記先との出典の一致を確認できません")
                        proposal["append_target"] = latest
                    plan = discovery_plan(config, proposal)
                    if proposal.get("registration") and proposal["registration"] != plan:
                        raise ValueError("登録先が予約後に変更されました")
                    if not proposal.get("registration"):
                        proposal["registration"] = plan
                        write_json(path, proposal)
                except (discovery.SOURCE_ERRORS + (routines.RoutineError,)) as e:
                    proposal["registration_reason"] = str(e)
                    write_json(path, proposal)
                    continue

        if plan is not None:
            try:
                ref = register_discovery(plan, proposal, ts)
                reason = ""
            except (discovery.SOURCE_ERRORS + (Busy, routines.RoutineError)) as e:
                ref, reason = None, str(e) or "登録先が使用中です"
            with locked(d):
                proposal = read_queued_proposal(path)
                if not proposal.get("execution_ref") and proposal.get("registration") == plan:
                    proposal["registration_reason"] = reason
                    if ref:
                        proposal["execution_ref"] = ref
                    write_json(path, proposal)
        ref = proposal.get("execution_ref")
        if ref:
            with locked(d):
                discovery_history(d, proposal, "registered", "registered", "", ts, ref)
            try:
                results = list(discovery_results(proposal))
            except (discovery.SOURCE_ERRORS + (Busy,)):
                continue
            with locked(d):
                for ident, status, reason, result_ref in results:
                    discovery_history(d, proposal, "result", status, reason, ts, result_ref, ident)


def discovery_work_append_target(target_ws: Path, proposal: dict) -> Path | None:
    """出典が重なる、索引に登録済みの仕事を探す。"""
    signal_ids = set(proposal["signal_ids"])
    source_paths = {item["source_path"] for item in proposal["evidence"]}
    for entry in load_index(target_ws)["works"].values():
        try:
            folder = indexed_work_folder(target_ws, entry)
            state = load_work_state(folder)
            origin = state.get("discovery_origin") if isinstance(state, dict) else None
            if isinstance(origin, dict) and (
                signal_ids.intersection(origin.get("signal_ids", []))
                or source_paths.intersection(origin.get("source_paths", []))
            ):
                return folder
        except discovery.SOURCE_ERRORS:
            continue
    return None


def register_discovery_work(source_ws: Path, proposal: dict, ts: float) -> dict:
    """承認済みの提案を仕事に登録するか、同じ出典の仕事に届ける。"""
    config = discovery.parse_policy(load_policy(source_ws), source_ws)
    target_ws = config.get("target_workspace") or source_ws
    if not is_workspace(target_ws):
        raise ValueError(f"ワークスペースではありません: {target_ws}")

    text = f'{proposal["title"]}\n\n{proposal["why"]}'
    details = {"proposal_id": proposal["id"], "signal_ids": proposal["signal_ids"],
               "source_paths": [item["source_path"] for item in proposal["evidence"]],
               "from_workspace": str(source_ws)}
    import derivatives
    import posts
    # 共通出典ID欄。提案に刻んだ値（旧提案は根拠の locations）から決める。追記では和集合にする。
    details["source_ids"] = derivatives.stamp_ids("work", derivatives.proposal_ids(proposal) or [])
    hashes = posts.proposal_hashes(proposal)
    if hashes:
        details["intake_versions"] = {proposal["id"]: hashes}
    if "visibility" in proposal:
        details["visibility"] = proposal["visibility"]
    d = discovery_work_append_target(target_ws, proposal)
    append = d is not None
    if d is not None:
        work_id = d.name
        reason = "登録先の仕事が使用中か、作業を受け付けられません"
        if not d.is_dir():
            raise ValueError(reason)
        with locked(d):
            try:
                state = load_state(d)
            except SystemExit as e:
                raise ValueError(reason) from e
            origin = state["discovery_origin"]
            if origin.get("proposal_id") == proposal["id"]:
                append = False
            elif proposal["id"] not in origin.get("proposal_ids", []):
                if (state["status"] not in ("active", "review") or job_busy(d)
                        or state.get("inflight") or sorted_files(d / "outbox", ".json")):
                    raise ValueError(reason)
                put_event(d, state, {"from": "discovery", "proposal_id": proposal["id"], "text": text}, ts)
                for key in ("signal_ids", "source_paths"):
                    origin[key] = sorted(set(origin.get(key, [])) | set(details[key]))
                prior_ids = derivatives.work_ids(state, derivatives._proposal_reader())
                if prior_ids is not None:   # 旧形式で出典を決められない仕事には推測で刻まない（棚卸しが保留する）
                    origin["source_ids"] = sorted(set(prior_ids) | set(details["source_ids"]))
                if proposal.get("visibility") == "private":
                    origin["visibility"] = "private"
                if hashes:
                    origin.setdefault("intake_versions", {}).update(details["intake_versions"])
                origin.setdefault("proposal_ids", []).append(proposal["id"])
                save_state(d, state)
    else:
        condition = ("1 回分の成果物または検証結果を示す" if proposal["suggested_route"] == "one-shot"
                     else "提案の目的を満たした成果物と、その確認結果を示す")
        work_id, _ = _register_work(target_ws, text, ts, source="discovery", done=condition,
                                    label=None, issue=None, intake=None, discovery_origin=details)
    return {"kind": "work", "workspace": str(target_ws), "work_id": work_id, "append": append}


def workspace_discovery_results(ws: Path, proposal: dict):
    """登録先の仕事の完了または確認待ちを結果として返す。"""
    ref = proposal.get("execution_ref") or {}
    if ref.get("kind") != "work":
        return
    target_ws = Path(ref.get("workspace") or ws)
    work_id = ref["work_id"]
    if not is_workspace(target_ws):
        return
    entry = load_index(target_ws)["works"].get(work_id)
    if entry is None:
        return
    state = load_work_state(indexed_work_folder(target_ws, entry))
    status = (state or {}).get("status")
    if status == "done":
        yield f"{work_id}:{status}", "success", "仕事が完了した", ref
    elif status == "review":
        yield f"{work_id}:{status}", "pending", "人の確認待ち", ref


def reconcile_workspace_discovery(ws: Path, ts: float, auto_approved=frozenset()) -> None:
    """提案の判断、登録、登録先の結果をワークスペースの履歴に残す。"""
    if not (ws / WORK / "discovery" / "proposals").is_dir():
        return
    with locked(ws):
        rows = proposal_queue(ws)
    for row in rows:
        if row.get("decision_conflict") or row.get("tool_approval"):
            continue
        if row["id"] in auto_approved or row.get("status") not in ("rejected", "approved"):
            continue
        path = discovery.index_dir(ws) / "proposals" / f'{row["id"]}.json'
        with locked(ws):
            proposal = read_queued_proposal(path)
            status = proposal.get("status")
            decision = proposal.get("decision")
            if status not in ("rejected", "approved") or not isinstance(decision, dict):
                continue
            held = registration_held(ws, path, proposal)
            if held == "revert":
                proposal["status"] = "pending"
                del proposal["decision"], proposal["auto"]
                proposal.pop("registration_reason", None)
                write_json(path, proposal)
                continue
            if held:
                hold_registration(path, proposal, held)
                continue
            if status == "approved" and proposal.get("auto") and not proposal.get("registration") and not proposal.get("execution_ref"):
                try:
                    config = discovery.parse_policy(load_policy(ws), ws)
                except discovery.SOURCE_ERRORS:
                    continue
                if (discovery.approval_requirement(config, proposal) is not None
                        or discovery.auto_execute_match(config, proposal) != proposal["auto"]):
                    proposal["status"] = "pending"
                    del proposal["decision"], proposal["auto"]
                    write_json(path, proposal)
                    continue
            discovery_history(ws, proposal, "decision", status, decision.get("reason", ""), ts)
            if (status != "approved" or proposal.get("decision_conflict")
                    or reconcile_tool_change(ws, path, proposal, ts)):
                continue

        plan = None
        if not proposal.get("execution_ref"):
            try:
                config = discovery.parse_policy(load_policy(ws), ws)
                if not config["enabled"]:
                    raise ValueError("Discovery が無効です")
                if not proposal.get("evidence") or not all(
                    discovery.current_source(config, item, unchanged=False) for item in proposal["evidence"]
                ):
                    raise ValueError("現在の policy で読めない出典があります")
                if proposal["suggested_route"] == "routine":
                    plan = discovery_plan(config, dict(proposal, append_target=None))
                else:
                    plan = {"kind": "work", "dir": str(config.get("target_workspace") or ws)}
                with locked(ws):
                    proposal = read_queued_proposal(path)
                    if (proposal.get("status") != "approved" or proposal.get("execution_ref")
                            or not isinstance(proposal.get("decision"), dict)):
                        continue
                    if proposal.get("registration") and proposal["registration"] != plan:
                        raise ValueError("登録先が予約後に変更されました")
                    if not proposal.get("registration"):
                        proposal["registration"] = plan
                        write_json(path, proposal)

                # 登録先が同じワークスペースでも、登録処理が自分でロックを取れるようにする。
                if plan["kind"] == "routine":
                    ref = register_discovery(plan, proposal, ts)
                else:
                    ref = register_discovery_work(ws, proposal, ts)
                reason = ""
            except (discovery.SOURCE_ERRORS + (Busy, routines.RoutineError)) as e:
                ref, reason = None, str(e) or "登録先が使用中です"
            with locked(ws):
                proposal = read_queued_proposal(path)
                if proposal.get("status") == "approved" and not proposal.get("execution_ref"):
                    proposal["registration_reason"] = reason
                    if ref:
                        proposal["execution_ref"] = ref
                    write_json(path, proposal)

        ref = proposal.get("execution_ref")
        if ref:
            with locked(ws):
                discovery_history(ws, proposal, "registered", "registered", "", ts, ref)
            try:
                results = list(workspace_discovery_results(ws, proposal) if ref["kind"] == "work"
                               else discovery_results(proposal))
            except (discovery.SOURCE_ERRORS + (Busy,)):
                continue
            with locked(ws):
                for ident, status, reason, result_ref in results:
                    discovery_history(ws, proposal, "result", status, reason, ts, result_ref, ident)


# ---------------------------------------------------------------- hook（Copilot の preToolUse）

HOOK_FILE = "goalie.json"


def hook_path(d: Path) -> Path:
    return d / ".github" / "hooks" / HOOK_FILE


PROTECTED = ("policy.json", "state.json", "journal.jsonl", WORK, ".github")
JOB_TMP = (JOB_BOX, "tmp")                    # 受け箱のうち、エージェントが報告を書く場所
PROACTIVE_WRITABLE = (("notes",), ("outbox",), JOB_TMP)
ROUTINE_DIRS = (routines.DRAFTS, ".statemachine")   # 業務の下書きと登録先（作る・直す回の下書きのほかは書かせない）

SHELL_TOOLS = {"bash", "powershell", "pwsh", "shell", "sh", "cmd", "terminal", "run_in_terminal", "execute", "exec"}
WRITE_TOOLS = {"edit", "create", "write", "write_file", "create_file", "str_replace", "insert", "delete", "rename",
               "move", "apply_patch", "edit_file", "multi_edit", "notebook_edit"}
READ_TOOLS = {"view", "read", "read_file", "glob", "grep", "ls", "list", "list_dir", "search", "find", "rg"}
WEB_TOOLS = {"web_fetch", "fetch", "web_search", "browser", "url_fetch", "http"}
SESSION_TOOLS = {"create_session"}   # 別の作業セッションを起こす。引数の形によらず、許可した名前でだけ通す
SAFE_TOOLS = {"report_intent", "think", "update_todo", "todo", "todo_write", "task_complete"}
PATH_KEYS = ("path", "file_path", "filePath", "filename", "file", "target", "destination", "dest", "new_path", "source")
WRITE_KEYS = ("content", "file_text", "new_str", "old_str", "new_string", "old_string", "text", "patch", "edits")
SHELL_KEYS = ("command", "cmd", "script")
# Copilot's built-in terminal observation tools do not execute or send input.
# Exact built-in names are the permission boundary, excluding MCP lookalikes.
SHELL_OBSERVE_LIST = {"list_powershell", "list_bash"}
SHELL_OBSERVE_READ = {"read_powershell", "read_bash"}
# Detection only. Add synonyms only when supported by observed payloads.
SHELL_OBSERVE_MUTATION_KEYS = {
    "raw", "command", "cmd", "script", "input", "stdin", "text", "content", "file", "filename",
    "path", "filepath", "outputfile", "outputpath", "destination", "dest", "target", "write", "stop", "kill", "terminate",
}
SHELL_META = re.compile(r"[;|`<>\r\n]|&&|\$\(")
JOB_COMMAND = re.compile(
    r'^\s*"?[^"\s]*?(python3?|py)(\.exe)?"?\s+(?P<quote>")?'
    r'(?:(?(quote)[^"]*|[^"\s]*)[\\/])?'
    r'(?:runner\.py(?(quote)")\s+|goalie\.py(?(quote)")\s+job\s+)'
    r'(next|done|dispatched|finish|start|report)(\s|$)', re.I,
)


def find_goal_from(start: Path) -> "Path | None":
    """start とその親から、目標のフォルダ（state.json と policy.json がある）を探す。"""
    try:
        here = start.resolve()
    except OSError:
        return None
    for folder in (here, *here.parents):
        if (folder / "state.json").is_file() and (folder / "policy.json").is_file():
            state = read_json(folder / "state.json", None)
            if isinstance(state, dict) and state.get("name"):
                return folder
    return None


def ordinary_windows_path(path: Path) -> Path:
    """拡張 DOS/UNC 表記は、同じ実体を確認できたときだけ通常の表記へ揃える。"""
    if not isinstance(path, PureWindowsPath):
        return path
    raw = str(path)
    prefix = "\\\\?\\"
    if not raw.startswith(prefix):
        return path
    plain = raw[len(prefix):]
    if plain.upper().startswith("UNC\\"):
        plain = "\\\\" + plain[4:]
    elif not re.match(r"^[A-Za-z]:\\", plain):
        return path  # GLOBALROOT、Volume GUID、デバイス名などは変換しない。
    candidate = type(path)(plain)
    if not candidate.is_absolute():
        return path
    try:
        # 拡張パスは末尾の点・空白などの解釈も異なる。同じ文字列に
        # 見えるだけでは許可せず、両方の実体が同一のときだけ置換する。
        return candidate if os.path.samefile(path, candidate) else path
    except (OSError, ValueError):
        return path


def find_workspace_from(start: Path) -> "Path | None":
    """start とその親から、ワークスペースを探す。"""
    try:
        here = ordinary_windows_path(start.resolve())
    except (OSError, RuntimeError):
        return None
    return next((folder for folder in (here, *here.parents)
                 if is_workspace(folder) and (folder / "policy.json").is_file()), None)


def running_work(ws: Path) -> "Path | None":
    """実行中の依頼が同じ登録済みの仕事を指すとき、そのフォルダを返す。"""
    labels = set()
    import runner

    for state in ("running", "dispatched"):
        for path in sorted_files(ws / JOB_BOX / state, ".md"):
            match = re.search(rf"-{JOB_LABEL}-({WORK_ID_PATTERN})\Z", path.stem)
            if match:
                meta = runner.job_meta(ws / JOB_BOX, state, path.stem)
                target = meta.get("to") or meta.get("handoff_target")
                if not target or (runner.valid_destination(target) and runner.norm(target) == runner.norm(ws)):
                    labels.add(match[1])
    if len(labels) != 1:
        return None
    work_id = labels.pop()
    entry = (read_json(ws / WORK / "works.json", {}) or {}).get("works", {}).get(work_id)
    folder = work_dir(ws, work_id)
    # 解決後の同士で比べる。Windows の 8.3 短い名前など、表記だけが違う経路を弾かないため
    if (entry and entry.get("storage") == f"works/{work_id}"
            and folder.is_dir() and folder.resolve() == work_dir(ws.resolve(), work_id)):
        return folder
    return None


def tool_args(payload: dict) -> dict:
    raw = payload.get("toolArgs", payload.get("tool_input", payload.get("toolInput", {})))
    if isinstance(raw, str):
        try:
            raw = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError:
            return {"_raw": raw}
    return raw if isinstance(raw, dict) else {"_raw": str(raw)}


def shell_observe_diagnostic(args: dict, allowed: bool) -> dict:
    """Record only top-level names and types, never argument values."""
    fields = [
        {"name": key if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]{0,63}", key) else "<other>",
         "type": type(value).__name__}
        for key, value in list(args.items())[:32]
    ]
    return {"kind": "shell_observe_allowed" if allowed else "shell_observe_args",
            "fields": fields, "field_count": len(args)}


def shell_observe_args_valid(name: str, args: dict, payload: dict) -> bool:
    """The exact built-in tool's capability is read-only; Copilot validates its own schema.

    Do not guess a version-specific session ID/delay/filter schema. Still fail closed
    on malformed input or fields that describe execution, input, paths or writes.
    """
    raw = payload.get("toolArgs", payload.get("tool_input", payload.get("toolInput", {})))
    if name in SHELL_OBSERVE_LIST and (raw is None or isinstance(raw, str) and raw.strip() == "null"):
        return True  # no-argument listing can be encoded as null
    stack = [args]
    while stack:
        value = stack.pop()
        if isinstance(value, dict):
            if any(re.sub(r"[^a-z0-9]", "", key.lower()) in SHELL_OBSERVE_MUTATION_KEYS for key in value):
                return False
            stack.extend(value.values())
        elif isinstance(value, list):
            stack.extend(value)
    return True


def inside(base: Path, target: Path) -> "tuple[str, ...] | None":
    """target が base の中なら、base からの相対の部品。外なら None。"""
    try:
        return target.resolve().relative_to(base.resolve()).parts
    except (OSError, ValueError, RuntimeError):  # RuntimeError は循環リンク
        return None


def patch_paths(patch: str) -> "list[str]":
    return re.findall(r"^\*\*\* (?:Add|Update|Delete) File:\s*(.+?)\s*$", patch, re.M) + \
        re.findall(r"^\*\*\* Move to:\s*(.+?)\s*$", patch, re.M)


def arg_paths(args: dict) -> "list[str]":
    paths = [str(args[k]) for k in PATH_KEYS if isinstance(args.get(k), str) and args.get(k)]
    for key in ("paths", "files"):
        if isinstance(args.get(key), list):
            paths += [str(x) for x in args[key] if isinstance(x, str)]
    for key in ("patch", "input", "_raw"):
        if isinstance(args.get(key), str):
            paths += patch_paths(args[key])
    return paths


def kind_of(name: str, args: dict) -> str:
    base = name.lower().rsplit("/", 1)[-1].rsplit(".", 1)[-1]
    if base in SAFE_TOOLS:
        return "safe"
    if base in SESSION_TOOLS:
        return "other"
    if base == "str_replace_editor":
        return "read" if str(args.get("command") or "") == "view" else "write"
    if base in SHELL_TOOLS:
        return "shell"
    if base in WRITE_TOOLS:
        return "write"
    if base in READ_TOOLS:
        return "read"
    if base in WEB_TOOLS:
        return "web"
    if any(ch in name for ch in "/:") or "__" in name or "-" in name:
        return "other"                            # MCP のツールなど、外へつながるかもしれないもの
    if any(k in args for k in SHELL_KEYS):
        return "shell"
    if "url" in args:
        return "web"
    if arg_paths(args):
        return "write" if any(k in args for k in WRITE_KEYS) else "read"
    return "other"


def evaluation_job_command(d: Path, cwd: Path, command: str, inflight: dict, *, workspace=False, reason=None, hook_script=None, diagnostic=None) -> bool:
    # 受け箱の実行ファイルと目標内の引数だけを許す。
    # 診断には固定された理由だけを返す。コマンド本文や個人情報は転記しない。
    def refuse(message):
        if reason is not None:
            reason.append(message)
        return False

    body = command.strip().removeprefix("&").strip()
    symbol = re.search(r"[;&|`<>\r\n$%!*?^'()]", body)
    if symbol:
        shown = "改行" if symbol[0] in "\r\n" else symbol[0]
        return refuse(f"コマンドに許可しないシェル構文があります: {shown} 。cd・2>&1・パイプなどを付けず、"
                      "指示されたコマンドだけをそのまま 1 行で実行してください")
    tokens = re.findall(r'"[^"]*"|[^"\s]+', body)
    if " ".join(tokens) != re.sub(r'\s+(?=(?:[^"]*"[^"]*")*[^"]*$)', " ", body):
        return refuse("コマンドの引用符または区切りが不正です")
    tokens = [token.strip('"') for token in tokens]
    goalie_job = len(tokens) >= 2 and Path(tokens[1]).name == "goalie.py"
    if goalie_job:
        if tokens[2:3] != ["job"]:
            return refuse("goalie.py の job サブコマンドではありません")
        del tokens[2]
    if len(tokens) < 5:
        return refuse("コマンドの引数が不足しています")
    python, script, action, *options = tokens
    if python.lower() not in ("python", "python3", "py", "python.exe", "python3.exe", "py.exe") and (
        not Path(python).is_absolute() or Path(python).resolve() != Path(sys.executable).resolve()
    ):
        return refuse("Python の実行パスがフックと一致しません")
    default_script = Path(hook_script or __file__).resolve()
    if not goalie_job:
        default_script = default_script.with_name("runner.py")
    expected = Path(inflight.get("job_script") or default_script)
    actions = (("next", "dispatched", "finish", "route", "step", "start", "report") if workspace
               else ("next", "done", "dispatched", "finish", "start", "report"))
    if (cwd / script).resolve() != expected.resolve() or action not in actions:
        return refuse("runner.py のパスまたは操作がフックと一致しません")
    args = {}
    while options:
        key = options.pop(0)
        if ((key == "--reject" and action == "route") or (key == "--confirm" and action == "start")) and key not in args:
            args[key] = True
            continue
        if not options:
            return refuse("引数に値がありません")
        value = options.pop(0)
        if not key.startswith("--") or not value or value.startswith("--"):
            return refuse("引数の形式が不正です")
        if key == "--artifact" and action in ("done", "finish"):
            if not inside(d, cwd / value):
                return refuse("成果物のパスが作業先の外です")
            continue
        if key in args:
            return refuse("引数が重複しています")
        args[key] = value
    requested = args.pop("--dir", None)
    actual_dir = (cwd / requested).resolve() if requested is not None else None
    expected_dir = d.resolve()
    if actual_dir != expected_dir:
        # Compare the exact values used by the guard, without exposing them in
        # Copilot's response or collecting the full command (which may contain tokens).
        if diagnostic is not None and workspace and action == "next":
            diagnostic.update({
                "kind": "next_dir_mismatch",
                "cwd": str(cwd)[:2048],
                "requested_dir": requested[:2048] if requested is not None else None,
                "resolved_dir": str(actual_dir)[:2048] if actual_dir is not None else None,
                "expected_hub": str(expected_dir)[:2048],
            })
        return refuse("--dir がハブのパスと一致しません")
    box = d.resolve() / JOB_BOX
    box_arg = args.pop("--box", str(box))
    if (cwd / box_arg).resolve() != box or any(
        (box / part).resolve() != box / part for part in ("tmp", "pending", "running", "dispatched", "done", "results")
    ):
        return refuse("受け箱のパスが一致しないか、状態フォルダにリンクがあります")
    if action == "report":
        import report_ticket

        record = report_ticket.lookup(box, args.pop("--ticket", ""))
        if record is None:
            return False
        job = record["job_id"]
        pattern = r"[a-zA-Z0-9_-]+" if workspace else r"[a-zA-Z0-9_.-]+-goalie"
        if not re.fullmatch(pattern, job):
            return False
        states = ("running", "dispatched", "done")
        where = next((state for state in states if (box / state / f"{job}.md").is_file()), None)
        if where is None:
            return False
        if record["kind"] == "finish" and workspace and not hub_report_job(d, job, include_done=True):
            return False
        if record["kind"] in ("work", "record"):
            import runner

            if not (workspace and hub_report_job(d, job, include_done=True) and runner.load_steps(box, job)):
                return False
        if record["kind"] == "route":
            import runner

            if where != "running" or runner.job_meta(box, where, job).get("to") != runner.AUTO:
                return False
        if "--token" in args:
            if not workspace or not re.fullmatch(r"[A-Za-z0-9_-]{43}", args.pop("--token")):
                return False
    elif action != "next":
        job = args.pop("--id", "")
        pattern = r"[a-zA-Z0-9_-]+" if workspace else r"[a-zA-Z0-9_.-]+-goalie"
        if not re.fullmatch(pattern, job):
            return False
        states = ("running", "dispatched", "done")
        where = next((state for state in states if (box / state / f"{job}.md").is_file()), None)
        if where is None:
            return False
        if action in ("done", "finish"):
            if args.pop("--status", "") not in ("ok", "failed"):
                return False
            report = args.pop("--report-file", str(box / "tmp" / f"{job}.report.md"))
            if not inside(box / "tmp", cwd / report):
                return False
            if workspace and ((cwd / report).resolve() != box / "tmp" / f"{job}.report.md"
                              or not hub_report_job(d, job, include_done=True)):
                return False
        elif action == "dispatched":
            args.pop("--failed", None)
        elif action == "start":
            args.pop("--confirm", None)
            if not hub_report_job(d, job):
                return False
        elif action == "step":
            import runner

            if not hub_report_job(d, job, include_done=True):
                return False
            if "--part" in args:   # 長い依頼文の続きを読む（状態は変えない）
                if "--at" in args or "--words" in args or not re.fullmatch(r"[1-9][0-9]{0,3}", args.pop("--part")):
                    return False
            else:
                if not runner.load_steps(box, job):
                    return False
                if args.pop("--at", "") not in {str(i) for i in range(1, len(runner.STEP_NAMES) + 2)}:
                    return False
                args.pop("--words", None)
        elif action == "route":
            import runner

            meta = runner.job_meta(box, where, job)
            if where != "running" or meta.get("to") != runner.AUTO:
                return False
            selection, reject = args.pop("--to", None), args.pop("--reject", False)
            if reject == bool(selection) or (selection and selection not in (meta.get("choices") or {})):
                return False
            args.pop("--why", None)
        if "--token" in args:
            if not workspace or not re.fullmatch(r"[A-Za-z0-9_-]{43}", args.pop("--token")):
                return False
    if "--python" in args and args.pop("--python") != python:
        return False
    if not all(key in ("--until", "--chunk", "--stale", "--stay", "--poll", "--dispatch-stale") and
               re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value) for key, value in args.items()):
        return refuse("待機時間などのオプションが不正です")
    return True


def hub_report_job(d: Path, job: str, *, include_done=False) -> bool:
    """No matched goal/work: only a claimed implicit-hub job may write its own report."""
    import runner

    if not runner.JOB_ID.fullmatch(job):
        return False
    box = d.resolve() / JOB_BOX
    if any((box / part).resolve() != box / part for part in ("tmp", "running", "dispatched")):
        return False
    for state in ("running", "dispatched", "done") if include_done else ("running", "dispatched"):
        path = box / state / f"{job}.md"
        if path.is_file() and not path.is_symlink():
            meta = runner.job_meta(box, state, job)
            if (meta.get("hub_worker") is True and meta.get("handoff_issued") is True
                    and runner.valid_destination(meta.get("handoff_target"))
                    and meta.get("handoff_target") and runner.norm(meta["handoff_target"]) == runner.norm(d)):
                return True
    return False


def hub_report_path(d: Path, cwd: Path, raw: str) -> bool:
    """No general write access; generated report only, no link alias."""
    path = cwd / raw
    expected = d.resolve() / JOB_BOX / "tmp"
    ticketed = re.fullmatch(r"([a-zA-Z0-9_-]+)\.(t[0-9a-f]{16})\.md", path.name)
    if ticketed:
        # report の答えのファイル。いま有効な目印のものだけを書ける。
        import report_ticket

        if path.is_symlink() or path.resolve() != expected / path.name or path.parent.resolve() != expected:
            return False
        box = d.resolve() / JOB_BOX
        record = report_ticket.lookup(box, ticketed[2])
        if not record or record["job_id"] != ticketed[1] or record.get("receipt"):
            return False
        if record["kind"] == "finish":
            return hub_report_job(d, ticketed[1])
        if record["kind"] in ("work", "record"):
            return hub_report_job(d, ticketed[1]) and report_ticket.is_current(box, ticketed[2])
        return (box / "running" / f"{ticketed[1]}.md").is_file() and report_ticket.is_current(box, ticketed[2])
    match = re.fullmatch(r"([a-zA-Z0-9_-]+)\.(report|work|record)\.md", path.name)
    if not (match and not path.is_symlink() and path.resolve() == expected / path.name
            and path.parent.resolve() == expected and hub_report_job(d, match[1])):
        return False
    if match[2] == "report":
        return True
    import runner
    steps = runner.load_steps(d.resolve() / JOB_BOX, match[1])
    return bool(steps and steps["at"] == (2 if match[2] == "work" else 3))


def hub_discovery_proposal_path(d: Path, cwd: Path, raw: str) -> bool:
    """Workspace Discovery can write proposal JSON only while its hub worker is active."""
    inflight = (read_json(d / WORK / "workspace.json", {}).get("discovery") or {}).get("inflight")
    if not isinstance(inflight, dict) or inflight.get("capability") != "propose":
        return False
    path = cwd / raw
    outbox = d.resolve() / "outbox"
    if not (path.suffix == ".json" and not path.is_symlink() and path.resolve() == outbox / path.name
            and path.parent.resolve() == outbox and outbox.resolve() == outbox):
        return False
    jobs = [p.stem for state in ("running", "dispatched")
            for p in sorted_files(d / JOB_BOX / state, f"-{JOB_LABEL}.md")
            if hub_report_job(d, p.stem)]
    return len(jobs) == 1


def bound_hub_search(d: Path, cwd: Path, command: str, payload: dict) -> bool:
    """Allow only installed knowledge readers in the actually bound hub worker.
    Never allow shell chaining, arbitrary script names, external sync, or record/update calls.
    """
    import runner

    sid = payload.get("sessionId") or payload.get("session_id")
    if (not isinstance(sid, str) or not re.fullmatch(r"[0-9A-Za-z_.-]{1,80}", sid)
            or sid in (".", "..")):
        return False
    box = d.resolve() / JOB_BOX
    matches = []
    for state in ("running", "dispatched"):
        for path in sorted_files(box / state, ".md"):
            meta = runner.job_meta(box, state, path.stem)
            if (hub_report_job(d, path.stem) and meta.get("worker_started") is True
                    and runner.worker_binding(box, path.stem, meta, session=sid)):
                matches.append(path.stem)
    if len(matches) != 1:
        return False

    body = command.strip().removeprefix("&").strip()
    if re.search(r"[;&|`<>\r\n$%!*?^'()]", body):
        return False
    raw = re.findall(r'"[^"]*"|[^"\s]+', body)
    if " ".join(raw) != re.sub(r'\s+(?=(?:[^"]*"[^"]*")*[^"]*$)', " ", body):
        return False
    tokens = [part.strip('"') for part in raw]
    if tokens[1:2] == ["-B"]:
        del tokens[1]
    if len(tokens) < 2:
        return False
    python, script, *args = tokens
    if python.lower() not in ("python", "python3", "py", "python.exe", "python3.exe", "py.exe") and (
            not Path(python).is_absolute() or Path(python).resolve() != Path(sys.executable).resolve()):
        return False
    actual = cwd / script

    def installed(relative):
        expected = runner.installed_skill(box, relative)   # goalie の検索（runner.run_skill）と同じ検査
        return (expected is not None
                and os.path.normcase(os.path.abspath(actual)) == os.path.normcase(os.path.abspath(expected))
                and actual.resolve() == expected.resolve())

    if installed("persona-use/scripts/load_persona.py"):
        return (args == ["--read-only"] or len(args) == 3 and args[:2] == ["--read-only", "--section"]
                and args[2] in ("profile", "preferences", "expertise"))
    if installed("ltm-use/scripts/recall_memory.py"):
        # --read-only が無いと、索引の無い記憶で索引ファイルを作る（読み取り専用にならない）
        return (len(args) == 9 and args[:6] == ["--read-only", "--no-track", "--scope", "all", "--no-hybrid", "--limit"]
                and re.fullmatch(r"[1-9]|10", args[6]) is not None and args[7] == "--"
                and 0 < len(args[8]) <= 300)
    if installed("wiki-use/scripts/wiki_query.py"):
        return (args == ["list-pages"] or len(args) == 4 and args[:3] == ["search", "--no-graph", "--"]
                and 0 < len(args[3]) <= 300)
    return False


def check_path(d: Path, cwd: Path, raw: str, write: bool, proactive: bool, policy: dict,
               scope: "dict | None" = None) -> "str | None":
    """この道が使えなければ理由を返す。"""
    scope = scope or {"read": [], "write_only": None}
    target = Path(raw)
    if not target.is_absolute():
        target = cwd / target
    parts = inside(d, target)
    if scope.get("evaluation"):
        allowed = (JOB_TMP, ("outbox",)) if write else (
            JOB_TMP, ("outbox",), (work_path(d).name, "prompt.md"), (JOB_BOX, "pending"), (JOB_BOX, "running"),
        )
        if parts is not None and any(parts[:len(prefix)] == prefix for prefix in allowed):
            return None
        return f"評価の回ではこのパスを使えません: {raw}"
    if not write:
        if parts is not None:
            return None
        for folder in list((policy.get("tools") or {}).get("read_allow") or []) + list(scope["read"]):
            if inside(Path(folder), target) is not None:
                return None
        return f"目標のフォルダの外は読めません: {raw}"
    if scope.get("write_only") and parts is not None and tuple(parts[:2]) != JOB_TMP \
            and inside(Path(scope["write_only"]), target) is None \
            and not any(tuple(parts[:len(w)]) == w for w in PROACTIVE_WRITABLE[:2]):
        return f"業務を作る・直す回では、下書き（{scope['write_only']}）と notes/・outbox/ のほかには書けません: {raw}"
    if scope.get("write_only") and inside(Path(scope["write_only"]), target) is not None:
        return None
    if parts is None:
        return f"目標のフォルダの外には書けません: {raw}"
    if not parts:
        return f"目標のフォルダそのものは変えられません: {raw}"
    if tuple(parts[:2]) == JOB_TMP:
        return None
    if parts[0] in PROTECTED or parts[0] in ROUTINE_DIRS or parts[0] == JOB_BOX:
        return f"このファイルは変えられません（動かし方の記録）: {raw}"
    if proactive and not any(tuple(parts[:len(w)]) == w for w in PROACTIVE_WRITABLE):
        return f"調べものの回では notes/ と outbox/ のほかには書けません: {raw}"
    return None


def decide(d: Path, cwd: Path, payload: dict, state: dict, policy: dict) -> "str | None":
    """ツールを止めるなら理由を返す。通すなら None。"""
    return _decide(d, cwd, payload, state, policy)


def check_workspace_path(ws: Path, work: "Path | None", cwd: Path, raw: str,
                         write: bool, proactive: bool, policy: dict, scope: dict) -> "str | None":
    target = cwd / raw
    parts = inside(ws, target)
    if not write:
        if parts is not None or any(inside(Path(folder), target) is not None
                                    for folder in (policy.get("tools") or {}).get("read_allow") or []):
            return None
        return f"ワークスペースの外は読めません: {raw}"
    work_parts = work.relative_to(ws).parts
    # リンクの実体に加え、削除や移動でリンク自体が変わる場合も調べる。
    lexical = Path(os.path.abspath(target))
    lexical_parts = lexical.relative_to(ws).parts if lexical.is_relative_to(ws) else parts
    # ws への経路が別名（/var と /private/var など）でも、リンク自体の置き場所を見落とさない。
    root = ws.resolve()
    entry_parts = parts
    if target.name != "..":
        entry = target.parent.resolve() / target.name
        entry_parts = entry.relative_to(root).parts if entry.is_relative_to(root) else None
    write_only = scope.get("write_only")
    draft = Path(write_only).resolve() if write_only else None
    for candidate in (parts, lexical_parts, entry_parts):
        if not candidate:
            return f"ワークスペースの外やルートそのものには書けません: {raw}"
        if candidate[:2] == JOB_TMP or (
                candidate[:len(work_parts)] == work_parts
                and candidate[len(work_parts):len(work_parts) + 1] in PROACTIVE_WRITABLE[:2]):
            continue
        if candidate[0] in ("policy.json", ".github", WORK, JOB_BOX):
            return f"このファイルは変えられません（動かし方の記録）: {raw}"
        if proactive:
            return f"調べものの回では担当仕事の notes/・outbox/ と受け箱の tmp/ のほかには書けません: {raw}"
        if draft is not None and not root.joinpath(*candidate).is_relative_to(draft):
            return f"業務を作る・直す回では、下書き（{write_only}）の外には書けません: {raw}"
    return None


def decide_workspace(ws: Path, cwd: Path, payload: dict, state: "dict | None", policy: dict,
                     work: "Path | None", *, diagnostic=None) -> "str | None":
    if (policy.get("tools") or {}).get("mode") == "assist":
        return decide_assist(ws, cwd, payload, state or {}, policy, work, diagnostic=diagnostic)
    return _decide(ws, cwd, payload, state or {}, policy, workspace=True, work=work, diagnostic=diagnostic)


def decide_assist(ws: Path, cwd: Path, payload: dict, state: dict, policy: dict, work: "Path | None", *,
                  diagnostic=None) -> "str | None":
    """補助のフック。危険な操作だけを承認待ちにするか止め、知らないツールと普通の作業は通す。"""
    import action_approvals
    import discipline
    import runner

    ws = ws.resolve()
    work = work.resolve() if work is not None else None
    name = str(payload.get("toolName") or payload.get("tool_name") or payload.get("toolname") or "")
    args = tool_args(payload)
    kind = kind_of(name, args)
    box = runner.box_of(ws)
    if name in SHELL_OBSERVE_LIST | SHELL_OBSERVE_READ:
        kind = "safe"                             # 実行済みコマンドの出力を見るだけ
    job_id = action_approvals.hub_job(box, ws, discipline.raw_session_id(payload), work)
    why = action_approvals.decide(ws, box, cwd, payload, policy, name, args, kind, folder=ws, job_id=job_id, work=work)
    if why or work is None:
        return why
    # 調べものの回と、業務を作る・試す回の書き込み・外部送信の範囲は、業務の決まりなので補助でも変えない。
    proactive = ((state.get("inflight") or {}).get("reasons") or []) == ["proactive"]
    scope = routines.hook_scope(work, state, policy)
    if kind == "write" and (proactive or scope.get("write_only")):
        return next((reason for raw in arg_paths(args) or ["."]
                     if (reason := check_workspace_path(ws, work, cwd, raw, True, proactive, policy, scope))), None)
    if kind == "shell" and proactive:
        return _decide(ws, cwd, payload, state, policy, workspace=True, work=work, diagnostic=diagnostic)
    if kind == "shell" and scope["deny_scripts"]:
        command = next((str(args[k]) for k in SHELL_KEYS if isinstance(args.get(k), str)), "")
        for segment, start, _ in discipline.programs(command):
            script = discipline.tokens(segment[start:])[0][0]
            if any(inside(Path(x), cwd / script) is not None for x in scope["deny_scripts"]):
                return "試運転では外へ書くスキルは動かしません。書く中身を作って、そのステートの出力にしてください: " + command[:120]
    return None


def decide_folder(state_dir, cwd: Path, payload: dict) -> str:
    """振り先のフォルダで動いている依頼の、危険な操作だけを確かめる（ハブの設定が補助のときだけ）。"""
    import action_approvals

    import discipline

    sid = discipline.raw_session_id(payload)
    if (kind_of(str(payload.get("toolName") or payload.get("tool_name") or ""), tool_args(payload)) not in ("safe", "read")
            and action_approvals.stopped(state_dir, sid)):
        return action_approvals.STOPPED
    found = action_approvals.folder_job(state_dir, cwd, discipline.explicit_session_id(payload))
    if found is None:
        return ""
    hub, box, job_id, folder = found
    policy = load_policy(hub)
    if not action_approvals.assist(policy):
        return ""
    name = str(payload.get("toolName") or payload.get("tool_name") or payload.get("toolname") or "")
    args = tool_args(payload)
    why = action_approvals.decide(hub.resolve(), box, cwd, payload, policy, name, args, kind_of(name, args),
                                  folder=folder, job_id=job_id) or ""
    if why:
        action_approvals.remember_stopped(state_dir, box, sid)
        try:
            with (work_path(hub) / "hook.jsonl").open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"at": iso(now_ts()), "tool": name, "decision": "deny", "why": why},
                                        ensure_ascii=False) + "\n")
        except (OSError, discovery.WorkDirMigrationError):
            pass
    return why


def git_url_host(url: str) -> str | None:
    """Git のネットワーク URL または scp 形式からホストを取り出す。"""
    if not url or re.search(r"[\x00-\x1f\x7f]", url) or re.match(r"^[a-zA-Z]:[/\\]", url):
        return None
    if "://" in url:
        try:
            parsed = urlsplit(url)
            host = parsed.hostname if parsed.scheme in ("http", "https", "ssh", "git") else None
        except ValueError:
            return None
    else:
        match = re.fullmatch(r"(?:[^@:/\\\s]+@)?(?:\[([^\]]+)\]|([^@:/\\\s]+)):(?!:).+", url)
        host = (match[1] or match[2]) if match else None
    if host and not re.search(r"[\s/\\@%$\x60#?]", host):
        return host.lower()
    return None


def git_remote_urls(cwd: Path, name: str, *, push: bool = False) -> list[str]:
    options = ["--push", "--all"] if push else []
    try:
        result = subprocess.run(["git", "remote", "get-url", *options, "--", name], cwd=cwd,
                                capture_output=True, encoding="utf-8", check=True, timeout=2)
        return result.stdout.splitlines()
    except (OSError, ValueError, subprocess.SubprocessError):
        return []


def git_default_push_remote(cwd: Path) -> str | None:
    def query(*args: str):
        return subprocess.run(["git", *args], cwd=cwd, capture_output=True, encoding="utf-8", timeout=2)

    try:
        head = query("symbolic-ref", "--quiet", "HEAD")
        if head.returncode not in (0, 1):
            return None
        branch = head.stdout.rstrip("\n").removeprefix("refs/heads/") if head.returncode == 0 else ""
        keys = [f"branch.{branch}.pushRemote"] if branch else []
        keys.append("remote.pushDefault")
        if branch:
            keys.append(f"branch.{branch}.remote")
        for key in keys:
            config = query("config", "--null", "--get", key)
            if config.returncode == 0:
                return config.stdout.removesuffix("\0")
            if config.returncode != 1:
                return None
        remotes = query("remote")
        if remotes.returncode == 0:
            names = remotes.stdout.splitlines()
            return names[0] if len(names) == 1 else "origin"
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return None


# 引用された区切り文字は引数の一部として扱う。
_GIT_SHELL_OPERATORS = ";&|\n"
_GIT_SHELL_PART = r""""(?:\\.|[^"\\])*"|'[^']*'|\\\n|\\[^\n]|[^\s;&|'"\\]+"""
_GIT_SHELL_TOKEN = re.compile(r"\#[^\n]*|[;&|\n]|(?:" + _GIT_SHELL_PART + r")+")


def _git_shell_segments(command: str):
    words = []
    for match in _GIT_SHELL_TOKEN.finditer(command):
        token = match[0]
        if token in _GIT_SHELL_OPERATORS:
            if words:
                yield words
                words = []
        elif not token.startswith("#") and token != "\\\n":
            windows_path = re.fullmatch(r"""(-C=?)?(["']?)([a-zA-Z]:\\.*?)\2""", token)
            if windows_path:
                words.append((windows_path[1] or "") + windows_path[3])
                continue
            if re.fullmatch(r"""[^'"\\]+\\git(?:\.exe)?""", token, re.I):
                words.append(token.strip("\"'"))
                continue
            parts = re.findall(_GIT_SHELL_PART, token)
            words.append("".join(
                re.sub(r'\\(["\\$`])', r'\1', part[1:-1]) if part.startswith('"')
                else part[1:-1] if part.startswith("'")
                else "" if part == "\\\n" else part.removeprefix("\\")
                for part in parts
            ))
    if words:
        yield words


def _git_positionals(args: list[str], value_options: set[str]) -> tuple[list[str], dict]:
    positionals, options = [], {}
    values = iter(args)
    for arg in values:
        if arg == "--":
            positionals.extend(values)
            break
        if arg.startswith("--"):
            flag, equals, value = arg.partition("=")
            # Git は曖昧でない長いオプションの省略形を受け付ける。
            if flag not in value_options:
                matches = [name for name in value_options if name.startswith(flag)]
                if len(matches) == 1:
                    flag = matches[0]
            options[flag] = next(values, "") if flag in value_options and not equals else value
            if flag == "--no-repo":
                options.pop("--repo", None)
            if flag.startswith("--d") and "--delete".startswith(flag):
                options["--delete"] = True
            elif flag.startswith("--no-d") and "--no-delete".startswith(flag):
                options["--delete"] = False
        elif arg.startswith("-") and arg != "-":
            for index, char in enumerate(arg[1:], 2):
                flag = "-" + char
                if flag in value_options:
                    options[flag] = arg[index:] or next(values, "")
                    break
                options[flag] = ""
        else:
            positionals.append(arg)
    return positionals, options


# リポジトリ・設定・転送先を変える GIT_* 環境変数。GIT_PAGER 等の無害なものは含めない。
_UNSAFE_GIT_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_CONFIG", "GIT_OBJECT",
                   "GIT_ALTERNATE", "GIT_NAMESPACE", "GIT_INDEX", "GIT_CEILING", "GIT_SSH", "GIT_PROXY")
_GIT_WRAPPERS = {"env", "command", "exec", "nohup", "nice", "sudo", "timeout", "stdbuf", "xargs"}
_GIT_SHELLS = {"bash", "sh", "zsh", "dash", "ksh", "powershell", "pwsh", "cmd", "cmd.exe"}


def _unsafe_git_env(name: str) -> bool:
    return any(name.startswith(prefix) for prefix in _UNSAFE_GIT_ENV)


def git_push_guard(command: str, cwd: Path, tools: dict, *, _unsafe: bool = False,
                   _dir_unknown: bool = False, found: "list | None" = None, approved=frozenset()) -> str | None:
    """許可外への送信なら理由を返す。found には止めた送信先を足す。approved は人が今後も許した送信先。"""
    if "git_push_hosts" not in tools:
        return None
    hosts = tools["git_push_hosts"]
    hint = "policy.json の tools.git_push_hosts に足すと送れます"
    current_dir = cwd
    dir_unknown = _dir_unknown
    exported_unsafe = _unsafe
    for words in _git_shell_segments(command):
        grouped = False
        while words:
            head = words[0]
            if head in ("(", "{", "then", "do", "else", "!", "time"):
                grouped = grouped or head in ("(", "{")
                words.pop(0)
            elif head[:1] in ("(", "{") and len(head) > 1:
                grouped = True
                words[0] = head.lstrip("({")
            else:
                break
        while words and words[-1] in (")", "}"):
            words.pop()
        if words and words[-1][-1:] in (")", "}") and len(words[-1]) > 1 \
                and "://" not in words[-1]:
            words[-1] = words[-1][:-1]
        unsafe = exported_unsafe
        appended_unknown = False
        while words and re.match(r"^[a-zA-Z_][a-zA-Z_0-9]*=", words[0]):
            unsafe = unsafe or _unsafe_git_env(words.pop(0).split("=", 1)[0])
        if not words:
            continue
        executable = re.split(r"[/\\]", words[0])[-1].lower()
        if executable == "export":
            for arg in words[1:]:
                if _unsafe_git_env(arg.split("=", 1)[0]):
                    exported_unsafe = True
            continue
        if executable in ("cd", "pushd", "set-location", "popd"):
            target = ""
            rest = iter(words[1:])
            for arg in rest:
                if arg.lower() in ("-path", "-literalpath"):
                    target = next(rest, "")
                    break
                if not arg.startswith("-") or arg == "-":
                    target = arg
                    break
            # Windows の 8.3 形式では、パスの途中にも ~ が現れる。
            if (executable != "popd" and target and target != "-" and not target.startswith("~")
                    and not re.search(r"[$`*?]", target)):
                current_dir = Path(target) if Path(target).is_absolute() else current_dir / target
                dir_unknown = False
            else:
                dir_unknown = True
            continue
        if executable in _GIT_SHELLS:
            inner = ""
            for index, arg in enumerate(words[1:], 1):
                if (executable in ("powershell", "pwsh") and arg.lower() in ("-command", "-c")) \
                        or (executable in ("cmd", "cmd.exe") and arg.lower() in ("/c", "/k")):
                    inner = " ".join(words[index + 1:])
                    break
                if executable not in ("powershell", "pwsh", "cmd", "cmd.exe") \
                        and re.fullmatch(r"-[a-z]*c", arg):
                    inner = words[index + 1] if index + 1 < len(words) else ""
                    break
            if inner:
                why = git_push_guard(inner, current_dir, tools,
                                     _unsafe=unsafe, _dir_unknown=dir_unknown, found=found, approved=approved)
                if why:
                    return why
            continue
        # env / command / timeout などのラッパーを外して、実行されるコマンドを見る。
        while words:
            executable = re.split(r"[/\\]", words[0])[-1].lower()
            if executable not in _GIT_WRAPPERS:
                break
            if executable == "xargs":
                appended_unknown = True
            words.pop(0)
            value_flags = {"env": ("-u", "--unset"), "nice": ("-n", "--adjustment"),
                           "sudo": ("-u", "-g", "-h", "-p", "-C", "-T", "-D"),
                           "timeout": ("-k", "--kill-after", "-s", "--signal"),
                           "stdbuf": ("-i", "-o", "-e"),
                           "exec": ("-a",), "xargs": ("-I", "-L", "-n", "-P", "-s", "-E", "-d", "-a", "--arg-file")}
            while words and (words[0].startswith("-") and words[0] != "-"
                             or re.match(r"^[a-zA-Z_][a-zA-Z_0-9]*=", words[0])):
                flag = words.pop(0)
                if "=" in flag and not flag.startswith("-"):
                    unsafe = unsafe or _unsafe_git_env(flag.split("=", 1)[0])
                elif flag in value_flags.get(executable, ()) and words:
                    words.pop(0)
                elif executable == "env" and flag in ("-C", "--chdir") and words:
                    target = words.pop(0)
                    if not re.search(r"[$`~*?]", target):
                        current_dir = Path(target) if Path(target).is_absolute() else current_dir / target
                        dir_unknown = False
                    else:
                        dir_unknown = True
                elif executable == "env" and flag.startswith("--chdir="):
                    target = flag.split("=", 1)[1]
                    if not re.search(r"[$`~*?]", target):
                        current_dir = Path(target) if Path(target).is_absolute() else current_dir / target
                        dir_unknown = False
                    else:
                        dir_unknown = True
            if executable == "timeout" and words:
                words.pop(0)          # 制限時間
        if not words:
            continue
        executable = re.split(r"[/\\]", words[0])[-1].lower()
        if executable not in ("git", "git.exe"):
            continue

        args = words[1:]
        directory = current_dir
        while args and args[0].startswith("-"):
            option = args.pop(0)
            flag, equals, _ = option.partition("=")
            if option == "-C" and args:
                directory /= args.pop(0)
            elif option.startswith("-C") and len(option) > 2:
                directory /= option[2:].lstrip("=")
            elif option.startswith("-c") and len(option) > 2:
                unsafe = True
            elif flag in ("-c", "--config-env", "--git-dir", "--work-tree", "--exec-path", "--bare"):
                unsafe = True
                if not equals and args and flag != "--bare":
                    args.pop(0)
            elif flag in ("--namespace", "--super-prefix", "--attr-source") and not equals and args:
                args.pop(0)

        if args[:1] == ["push"]:
            positionals, options = _git_positionals(
                args[1:], {"--repo", "--receive-pack", "--exec", "--push-option", "-o", "--recurse-submodules"}
            )
            # Git は位置引数があれば --repo より優先する。残りは refspec。
            target = positionals[0] if positionals else options.get("--repo")
            if appended_unknown and not positionals and "--repo" not in options:
                unsafe = True
        elif args[:1] == ["remote"]:
            subcommand = args[1:]
            while subcommand and subcommand[0] in ("-v", "--verbose"):
                subcommand = subcommand[1:]
            if subcommand[:1] not in (["add"], ["set-url"]):
                continue
            positionals, options = _git_positionals(subcommand[1:], {"-t", "--track", "-m", "--master"})
            if subcommand[0] == "set-url" and options.get("--delete"):
                continue
            target = positionals[1] if len(positionals) > 1 else ""
        else:
            continue

        host = git_url_host(target) if target is not None else None
        suffix = f": {host}" if host else ""
        if not isinstance(hosts, list) or any(not isinstance(h, str) or not h.strip() for h in hosts):
            return f"Git の送信先設定はホスト名の配列にしてください（{hint}）{suffix}"
        if unsafe:
            return f"Git の設定や作業場所を変えるオプション・環境変数があるため送信先を特定できません（{hint}）{suffix}"
        if target is None:
            if dir_unknown:
                return f"作業場所を変えるコマンドの後では Git の remote を解決できません（{hint}）"
            target = git_default_push_remote(directory)
            if target is None:
                return f"Git の既定の remote を解決できません（{hint}）"
            host = git_url_host(target)
        urls = [target]
        if (args[0] == "push" and not host and re.fullmatch(r"[\w.@-]+(?:/[\w.@-]+)*", target)
                and not target.startswith(("./", "../")) and target not in (".", "..")):
            if dir_unknown:
                return f"作業場所を変えるコマンドの後では Git の remote を解決できません（{hint}）"
            urls = git_remote_urls(directory, target, push=True)
            if not urls:
                return f"Git の remote を解決できません（{hint}）: {target}"
        allowed = [h.lower() for h in hosts]
        for url in urls:
            host = git_url_host(url)
            if not host or not ("*" in allowed or any(host == h or host.endswith("." + h) for h in allowed)):
                if approved:
                    import action_approvals
                    if action_approvals.remote_key(url) in approved:
                        continue
                if found is not None:
                    found.append(url)
                return f"この Git 送信先は許していません（{hint}）: {host or 'ホスト不明'}"
    return None


def _decide(d: Path, cwd: Path, payload: dict, state: dict, policy: dict, *,
            workspace: bool = False, work: "Path | None" = None, diagnostic=None) -> "str | None":
    tools = policy.get("tools") or {}
    name = str(payload.get("toolName") or payload.get("tool_name") or payload.get("toolname") or "")
    args = tool_args(payload)
    proactive = ((state.get("inflight") or {}).get("reasons") or []) == ["proactive"]
    evaluating = not workspace and (state.get("inflight") or {}).get("kind") == "discovery"
    scope = ({"evaluation": True} if evaluating else
             routines.hook_scope(work or d, state, policy))
    if name in (tools.get("deny") or []):
        return f"このツールは止めています: {name}"
    # The scheduler's allowed `job next` may be asynchronous. Reading its
    # output or listing existing terminal sessions must not require a work ID.
    # Do not extend this exception to input, stop, new commands or MCP tools.
    if workspace and name in SHELL_OBSERVE_LIST | SHELL_OBSERVE_READ:
        if tools.get("shell") == "deny":
            return "policy.json の tools.shell が deny です"
        allowed = shell_observe_args_valid(name, args, payload)
        if diagnostic is not None:
            diagnostic.update(shell_observe_diagnostic(args, allowed))
        return None if allowed else "シェルの出力確認の引数が不正です"
    explicit_allow = not workspace and not evaluating and name in (tools.get("allow") or [])
    kind = kind_of(name, args)
    if kind in ("write", "shell") and re.search(r"\.copilot-jobs[\\/]+evidence\b",
                                                    str(args).replace("\\\\", "/"), re.I):
        return "ツールの証拠は goalie が記録します"
    if explicit_allow and kind != "shell":
        return None
    if workspace:
        if work is None and kind == "other":
            # 依頼を別セッションへ渡す道具は、担当が決まる前に使う。人が名前で許したものだけを通す。
            if name in (tools.get("allow") or []):
                return None
            return f"担当の仕事が特定できないため読み取りのみ（{name} は policy.json の tools.allow に足すと使えます）"
        if work is None and kind in ("write", "shell"):
            if kind == "shell":
                command = next((str(args[k]) for k in SHELL_KEYS if isinstance(args.get(k), str)), str(args.get("_raw") or ""))
                reason = []
                if tools.get("shell") == "deny":
                    reason.append("policy.json の tools.shell が deny です")
                elif (evaluation_job_command(d, cwd, command, {}, workspace=True, reason=reason, diagnostic=diagnostic)
                      or bound_hub_search(d, cwd, command, payload)):
                    return None
                if reason and re.search(r'(?:runner\.py"?|goalie\.py"?\s+job)\s+next(?:\s|$)', command):
                    return "担当の仕事が特定できないため読み取りのみ（next の拒否理由: " + reason[0] + "）"
            if kind == "write":
                paths = arg_paths(args)
                if paths and all(hub_report_path(d, cwd, path) or hub_discovery_proposal_path(d, cwd, path) for path in paths):
                    return None
            return "担当の仕事が特定できないため読み取りのみ"
        if kind in ("web", "other") and name in (tools.get("allow") or []):
            return None
    if kind == "safe":
        return None
    if kind in ("read", "write"):
        base = name.lower().rsplit("/", 1)[-1].rsplit(".", 1)[-1]
        if evaluating and base not in WRITE_TOOLS | {"view", "read", "read_file", "str_replace_editor"}:
            return f"評価の回ではこのツールを使えません: {name}"
        paths = arg_paths(args)
        if kind == "write" and not paths:
            return f"書き込み先が分からないので止めました: {name}"
        for raw in paths or ["."]:
            if workspace:
                why = check_workspace_path(d, work, cwd, raw, kind == "write", proactive, policy, scope)
            else:
                why = check_path(d, cwd, raw, kind == "write", proactive, policy, scope)
            if why:
                return why
        return None
    if kind == "shell":
        command = next((str(args[k]) for k in SHELL_KEYS if isinstance(args.get(k), str)), str(args.get("_raw") or ""))
        mode = str(tools.get("shell") or "allowlist")
        if evaluating:
            if mode != "deny" and evaluation_job_command(d, cwd, command, state["inflight"]):
                return None
            return "評価の回では受け箱の処理だけ実行できます"
        why = git_push_guard(command, cwd, tools)
        if why:
            return why
        if explicit_allow or (mode == "allow" and not proactive):
            return None
        body = command.strip()
        body = body[1:].lstrip() if body.startswith("&") else body      # PowerShell の呼び出し演算子
        if mode != "deny" and policy_ack_command(body, cwd):
            return None
        patterns = [JOB_COMMAND] + ([] if proactive else [re.compile(x) for x in tools.get("shell_allow") or []])
        if mode != "deny" and not SHELL_META.search(body) and any(pt.search(body) for pt in patterns):
            return None
        script = routines.script_of(body) if mode != "deny" and not SHELL_META.search(body) else None
        if script:
            path = Path(script) if Path(script).is_absolute() else cwd / script
            if any(inside(Path(x), path) is not None for x in scope["deny_scripts"]):
                return "試運転では外へ書くスキルは動かしません。書く中身を作って、そのステートの出力にしてください: " + command[:120]
            if any(inside(Path(x), path) is not None for x in scope["scripts"]):
                return None
        return "このコマンドは許していません（policy.json の tools.shell_allow に足すと動かせます）: " + command[:120]
    if evaluating:
        return f"評価の回ではこのツールを使えません: {name}"
    if kind == "web":
        allow = [str(h).lower() for h in tools.get("web_allow") or []]
        if "*" in allow:
            return None
        url = str(args.get("url") or args.get("uri") or "")
        host = re.sub(r"^[a-z]+://", "", url.lower()).split("/", 1)[0].split("@")[-1].split(":")[0]
        if host and any(host == h or host.endswith("." + h) for h in allow):
            return None
        return f"この Web は許していません（policy.json の tools.web_allow に足すと読めます）: {host or name}"
    return f"このツールは許していません（policy.json の tools.allow に足すと使えます）: {name}"


# Search verbs from hookpack's discipline rules. Anchor the executable so
# strings passed to an unrelated command do not count as knowledge searches.
PROPOSE_SEARCH = re.compile(
    r'^\s*"?[^"\s]*?(?:python3?|py)(?:\.exe)?"?\s+'
    r'(?:"[^"]*[\\/]|[^\s"]*[\\/])?'
    r'(?:load_persona\.py|recall_memory\.py|wiki_query\.py"?\s+(?:search|show|hot|list-pages)'
    r'|knowledge_store\.py"?\s+(?:search|get|list)|vault\.py"?\s+search)"?(?:\s|$)', re.I,
)


def propose_audit(d, cwd, payload, state, *, workspace=False, work=None):
    import runner

    owner = work or d
    inflight = (state or {}).get("inflight") or {}
    jobs = [(state, path) for state in ("running", "dispatched")
            for path in sorted_files(d / JOB_BOX / state, ".md")]
    label = job_label_for(work.name) if work is not None else JOB_LABEL
    jobs = [(state, path) for state, path in jobs if path.stem.endswith("-" + label)
            or (meta := runner.job_meta(d / JOB_BOX, state, path.stem)).get("to")
            and runner.norm(meta["to"]) == runner.norm(owner)]
    meta = runner.job_meta(d / JOB_BOX, jobs[0][0], jobs[0][1].stem) if len(jobs) == 1 else {}
    evaluation = (read_json(d / WORK / "workspace.json", {}).get("discovery") or {}).get("inflight") if workspace else None
    restricted = (len(jobs) != 1 or meta.get("capability") == "propose"
                  or inflight.get("reasons") == ["proactive"] or inflight.get("kind") == "discovery"
                  or (work is None and evaluation))
    if not restricted:
        return ""
    args = tool_args(payload)
    name = str(payload.get("toolName") or payload.get("tool_name") or payload.get("toolname") or "")
    kind = kind_of(name, args)
    if kind in ("safe", "read"):
        return ""
    if kind == "write":
        paths = arg_paths(args)
        allowed = [owner / "notes", owner / "outbox", d / JOB_BOX / "tmp"]
        if paths and all(any(inside(folder, cwd / raw) is not None for folder in allowed) for raw in paths):
            return ""
        return "propose_write"
    if kind == "shell":
        command = next((args[key] for key in SHELL_KEYS if isinstance(args.get(key), str)), str(args.get("_raw") or ""))
        body = command.strip().removeprefix("&").lstrip()
        job = JOB_COMMAND.search(body)
        if not SHELL_META.search(body) and (PROPOSE_SEARCH.search(body) or (job and job.group(4).lower() != "dispatched")):
            return ""
        return "propose_shell"
    return "propose_" + kind


def policy_ack_command(body: str, cwd: Path) -> bool:
    """Allow only the exact local acknowledgement CLI (no command chaining)."""
    if re.search(r"[;&|`<>\r\n$%!*?^'()]", body):
        return False
    if not re.fullmatch(r'(?:"[^"]*"|[^"\s]+)(?:\s+(?:"[^"]*"|[^"\s]+))*', body):
        return False
    parts = [part.strip('"') for part in re.findall(r'"[^"]*"|[^"\s]+', body)]
    if len(parts) != 7 or parts[2:4] != ["policy", "ack"] or parts[5] != "--reason":
        return False
    python, script = parts[:2]
    if python.lower() not in ("python", "python3", "py", "python.exe", "python3.exe", "py.exe") and (
            not Path(python).is_absolute() or Path(python).resolve() != Path(sys.executable).resolve()):
        return False
    if (cwd / script).resolve() != Path(__file__).resolve():
        return False
    import discipline
    return discipline.ack_error(parts[4], parts[6]) is None


def permission_hook(a, payload: dict) -> str:
    """権限の判定だけを行う。失敗は呼び出し側で deny とする。"""
    cwd = ordinary_windows_path(Path(str(payload.get("cwd") or os.getcwd())))
    start = ordinary_windows_path(Path(a.dir)) if a.dir else cwd
    ws = find_workspace_from(start)
    d = ws or (start if a.dir else find_goal_from(cwd))
    if d is None:
        # 目標のフォルダの外では、goalie が振った依頼の危険な操作だけを確かめる。
        return decide_folder(getattr(a, "state", None), cwd, payload)
    ts = now_ts()
    work = state = None
    diagnostic = {}
    try:
        if ws is not None:
            work = running_work(ws)
            state = load_work_state(work) if work else None
            if state is None:
                work = None
            why = decide_workspace(ws, cwd, payload, state, load_policy(ws), work, diagnostic=diagnostic)
        else:
            state = load_state(d)
            why = decide(d, cwd, payload, state, load_policy(d))
    except Exception as e:                        # 判定できないときは止める（通すほうが危ない）
        why = f"フックの判定に失敗したので止めました: {e}"
    name = str(payload.get("toolName") or payload.get("tool_name") or payload.get("toolname") or "")
    audit = ""
    try:
        audit = propose_audit(d, cwd, payload, state, workspace=ws is not None, work=work)
    except Exception:
        pass  # Audit must never change the hook decision.
    try:
        log_dir = (work or ws / WORK) if ws is not None else work_path(d)
        with (log_dir / "hook.jsonl").open("a", encoding="utf-8") as f:
            record = {"at": iso(ts), "tool": name, "decision": "deny" if why else "allow", "why": why or ""}
            if diagnostic and (why or diagnostic.get("kind") == "shell_observe_allowed"):
                diagnostic["cwd_source"] = "payload" if payload.get("cwd") else "process"
                record["diagnostic"] = diagnostic
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
            if audit:
                f.write(json.dumps({"at": iso(ts), "tool": name, "decision": "would_deny", "why": audit},
                                   ensure_ascii=False) + "\n")
    except (OSError, discovery.WorkDirMigrationError):
        pass
    return why or ""


def hook_managed(a, cwd: Path) -> bool:
    """goalie のハブ・目標のフォルダの中か。外では、goalie の依頼のセッションのほかは何も止めない。"""
    start = ordinary_windows_path(cwd)
    return bool(a.dir) or find_workspace_from(start) is not None or find_goal_from(start) is not None


def hook_guards(a, payload: "dict | None") -> bool:
    """判定に失敗したときに止めてよいセッションか。入力を読めないときは、依頼が動いているフォルダなら止める。"""
    import discipline
    try:
        cwd = Path(str((payload or {}).get("cwd") or os.getcwd()))
        if hook_managed(a, cwd):
            return True
        state = getattr(a, "state", None)
        if not state:
            return False
        if payload is None:
            return discipline.find_marks(Path(state), cwd) is not None
        return discipline.claimed_marks(Path(state), cwd, discipline.explicit_session_id(payload)) is not None
    except Exception:
        return True


def cmd_hook(a) -> int:
    """全 Copilot イベントの唯一の入口。権限は fail-closed、作法は fail-open。goalie 外のセッションには何もしない。"""
    event = getattr(a, "event", "preToolUse")
    try:
        # Copilot は UTF-8 で渡す。日本語 Windows の既定（cp932）で読むと、日本語の直後の \ や " が失われる。
        if hasattr(sys.stdin, "reconfigure"):
            sys.stdin.reconfigure(encoding="utf-8-sig", errors="strict")
        raw = sys.stdin.read() if not sys.stdin.isatty() else ""
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            raise ValueError("フック入力は JSON オブジェクトではありません")
    except (OSError, ValueError) as error:
        if event == "preToolUse" and hook_guards(a, None):
            print(json.dumps({"permissionDecision": "deny", "permissionDecisionReason":
                              f"フックの入力を読めません: {error}"}, ensure_ascii=False))
        return EXIT_OK
    if event == "preToolUse":
        try:
            why = permission_hook(a, payload)
        except Exception as error:
            why = f"フックの判定に失敗したので止めました: {error}" if hook_guards(a, payload) else ""
        if why:
            # 止められた操作も、依頼のセッションが動いている証拠として控える
            with contextlib.suppress(Exception):
                if getattr(a, "state", None):
                    import discipline
                    discipline.note_session("pre", Path(a.state), payload)
            print(json.dumps({"permissionDecision": "deny", "permissionDecisionReason": why}, ensure_ascii=False))
            return EXIT_OK
    # The folder hook (.github/hooks/goalie.json) passes --state when the discipline profile exists;
    # without --state only the permission guard runs, so discipline is not recorded twice.
    state = getattr(a, "state", None)
    if state:
        try:
            import discipline
            result = discipline.run_hook(COPILOT_HOOK_EVENTS[event], "copilot", Path(state), payload,
                                         managed=hook_managed(a, Path(str(payload.get("cwd") or os.getcwd()))))
        except Exception:
            result = ""                     # 作法ガードの障害は権限判定に影響しない
        if result:
            print(result)
    return EXIT_OK


def cmd_policy_ack(a) -> int:
    import discipline
    return discipline.cmd_ack(a.kind, a.reason)


COPILOT_HOOK_EVENTS = {"sessionStart": "start", "userPromptSubmitted": "prompt", "preToolUse": "pre",
                       "postToolUse": "post", "agentStop": "stop", "errorOccurred": "error", "sessionEnd": "end"}
LEGACY_HOOK_EVENTS = ("sessionStart", "preToolUse", "postToolUse")


def hook_command(script: Path, python: str, shell: str, event="preToolUse", state=None) -> str:
    def quote(value):
        value = str(value)
        return "'" + value.replace("'", "''" if shell == "powershell" else "'\"'\"'") + "'"
    prefix = "& " if shell == "powershell" else ""
    command = f"{prefix}{quote(python)} {quote(script)} policy hook"
    if state is not None:
        command += f" --event {event} --state {quote(state)}"
    return command


def hooks_json(python: str, state=None, script=None, events=None) -> dict:
    script = Path(script) if script is not None else Path(__file__).resolve()
    events = events or (COPILOT_HOOK_EVENTS if state is not None else ("preToolUse",))
    return {"version": 1, "hooks": {event: [{
        "type": "command",
        "bash": hook_command(script, python, "bash", event, state),
        "powershell": hook_command(script, python, "powershell", event, state),
        "timeoutSec": 10,
    }] for event in events}}


def folder_hooks(python, script=None, state=None) -> dict:
    """フォルダの .github/hooks/goalie.json。Copilot アプリはこのファイルを読む（goalie はプラグインを使わない）。

    状態フォルダを渡さないときは既定の状態フォルダを使い、profile.json が無ければ権限判定だけにする。
    """
    if state is None:
        import discipline
        found = discipline.default_state()
        state = found if (found / "profile.json").is_file() else None
    return hooks_json(str(python), state, script)


def legacy_folder_hook(data) -> bool:
    """以前の goalie が置いた、権限判定だけ・開始と操作の前後だけのフックそのもの（手を加えていない）か。

    コマンドから Python と goalie.py を読み取り、旧生成物を作り直して完全に一致するときだけ真にする。
    PowerShell 側や timeoutSec を変えたものは手編集として扱う。
    """
    if not isinstance(data, dict):
        return False
    try:
        import shlex
        parts = shlex.split(data["hooks"]["preToolUse"][0]["bash"])
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        return False
    if len(parts) not in (4, 8) or parts[2:4] != ["policy", "hook"] or Path(parts[1]).name != "goalie.py":
        return False
    if len(parts) == 8:
        return (parts[4:7] == ["--event", "preToolUse", "--state"]
                and data == hooks_json(parts[0], parts[7], parts[1], LEGACY_HOOK_EVENTS))
    return data == hooks_json(parts[0], None, parts[1])


_REPARSE_LINKS = (0xA0000003, 0xA000000C)       # Windows のジャンクションとシンボリックリンク


def _is_link_info(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or getattr(info, "st_reparse_tag", 0) in _REPARSE_LINKS


def _is_link(path: Path) -> bool:
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    return _is_link_info(info)


HOOK_SPARE_LIMIT = 5                              # 退避先は .new … .5.new まで。埋まっていたら書かずに止める


def hook_spare_names(path: Path) -> "list[Path]":
    """手編集のフックを残すときの退避先の候補（上限つき。これより先は探さない）。"""
    return [path.with_name(path.name + (".new" if number == 1 else f".{number}.new"))
            for number in range(1, HOOK_SPARE_LIMIT + 1)]


def _hook_links_problem(path: Path) -> "str | None":
    folder = path.parent.parent.parent
    for item in (folder / ".github", folder / ".github" / "hooks", path):
        if _is_link(item):
            return f"{item} がリンク（ジャンクションを含む）のため書きません。通常のフォルダ・ファイルにしてください"
    return None


def hook_file_problem(path: Path) -> "str | None":
    """フックは Git の追跡・除外設定に関係なく設置できる。リンクはたどらない。"""
    return _hook_links_problem(Path(path).absolute())


def _read_regular_snapshot(path: Path) -> "tuple[bytes, os.stat_result] | None":
    """リンクをたどらず、通常のファイルとして開けたときだけ (中身, 開いた実体の stat) を返す。

    開く前の lstat と開いた後の fstat が同じ実体かを比べ、確かめた後に差し替えられたものは読まない。
    stat は置き換え直前の照合（_hook_unchanged）に使う。
    """
    try:
        before = os.lstat(path)
    except OSError:
        return None
    if _is_link_info(before) or not stat.S_ISREG(before.st_mode):
        return None
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    with os.fdopen(fd, "rb") as source:
        opened = os.fstat(source.fileno())
        if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
            return None
        data = source.read()
    return data, opened


def _read_regular_text(path: Path) -> "str | None":
    """リンクをたどらず、通常のファイルとして開けたときだけ本文を返す。リンク・読めない・UTF-8 でないなら None。"""
    return _snapshot_text(_read_regular_snapshot(path))


def _snapshot_text(snapshot: "tuple[bytes, os.stat_result] | None") -> "str | None":
    if snapshot is None:
        return None
    try:
        return snapshot[0].decode("utf-8-sig")
    except UnicodeDecodeError:
        return None


def _hook_unchanged(path: Path, snapshot: "tuple[bytes, os.stat_result]") -> bool:
    """path が snapshot を読んだときと同じ実体（st_dev・st_ino）で、大きさ・更新時刻・中身も変わっていないか。"""
    data, before = snapshot
    now = _read_regular_snapshot(path)
    if now is None:
        return False
    after = now[1]
    return (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) == \
        (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) and now[0] == data


class HookWriteStopped(OSError):
    """上書き・コミットのおそれがあるため、フックを書かずに止めた。"""


def _same_text(text: "str | None", content: str) -> bool:
    return text is not None and \
        text.replace("\r\n", "\n").replace("\r", "\n") == content.replace("\r\n", "\n").replace("\r", "\n")


def _hook_text_matches(path: Path, content: str) -> bool:
    return _same_text(_read_regular_text(path), content)


def _is_same_file(path: Path, identity: "tuple[int, int]") -> bool:
    """path がリンクでない通常のファイルで、(st_dev, st_ino) が identity と同じか。"""
    try:
        found = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(found.st_mode) and not _is_link_info(found) and (found.st_dev, found.st_ino) == identity


def _write_new_exclusive(path: Path, content: str) -> "tuple[int, int]":
    """path をまだ無い通常のファイルとして排他作成して書く（既にあれば、リンクでも FileExistsError）。

    戻り値は作ったファイルの (st_dev, st_ino)。後始末で自分が作ったものかを見分けるのに使う。
    """
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o644)
    opened = os.fstat(fd)
    identity = (opened.st_dev, opened.st_ino)

    def ours() -> bool:
        return _is_same_file(path, identity)

    try:
        if not ours():
            raise OSError(f"{path} を作った直後に別のものに差し替えられました")
        with os.fdopen(fd, "wb") as output:
            fd = None
            output.write(content.encode("utf-8"))
            output.flush()
            os.fsync(output.fileno())
    except BaseException:
        if fd is not None:
            os.close(fd)
        if ours():                                  # 自分が作ったものだけを消す
            with contextlib.suppress(OSError):
                path.unlink()
        raise
    return identity


def _replace_hook_file(path: Path, content: str, original: "tuple[bytes, os.stat_result] | None" = None) -> None:
    """同じフォルダに一意な名前で排他作成し、実体を確かめてから置き換える（固定の .tmp 名は使わない）。

    original は置き換えると判断したときに読んだ本体の (中身, stat)。省くとここで読む。os.replace の直前に
    本体が同じ実体・同じ中身のままかを照合し、一時ファイルを作る間に人が手編集していたら上書きせず止める。
    止めたときは HookWriteStopped を送出する。
    """
    if original is None:
        original = _read_regular_snapshot(path)
        if original is None:
            raise HookWriteStopped(f"{path} を通常のファイルとして読めないため書きません")
    for _ in range(20):
        temporary = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:16]}.tmp")
        problem = _hook_links_problem(temporary)
        if problem:                                 # 検査を通らない名前が出たら、名前を変えて迂回せず止める
            raise HookWriteStopped(problem)
        try:
            identity = _write_new_exclusive(temporary, content)
        except FileExistsError:
            continue
        break
    else:
        raise OSError(f"{path.parent} に一時ファイルを作れません")
    try:
        problem = _hook_links_problem(path)         # 書く直前にフォルダと本体のリンクを確かめ直す
        if problem:
            raise HookWriteStopped(problem)
        if not _hook_unchanged(path, original):     # 読んだ後（一時ファイルを作る間も含む）の手編集を上書きしない
            raise HookWriteStopped(f"{path} が読み取った後に変更されたため上書きしません。"
                                   "内容を確かめてから再実行してください")
        if not _is_same_file(temporary, identity):
            raise OSError(f"{temporary} が作った後に別のものに差し替えられました")
        os.replace(temporary, path)
    finally:
        # 置き換えた後に同じ名前で作られた別のファイルは消さない。自分が作った実体のときだけ消す
        if _is_same_file(temporary, identity):
            with contextlib.suppress(OSError):
                temporary.unlink()


def place_folder_hook(path: Path, content: str, replace=None) -> "tuple[Path | None, str | None]":
    """フォルダの .github/hooks/goalie.json を置く。ウィザードと system hooks --dir の共通処理。

    無ければ作り、同じ内容ならそのまま、replace(現在の本文) が真なら置き換える。それ以外は手編集として残し、
    .new・.2.new … .5.new のうち同じ内容のものを使うか、まだ無いものに書く（手編集の .new も上書きしない）。
    書く名前ごとに直前でリンクを確かめ、通らない名前があれば別の名前を探さず止める。
    戻り値は (書いた・使ったファイル, 止めた理由)。止めたときファイルは None。
    """
    path = Path(path).absolute()
    problem = hook_file_problem(path)
    if problem:
        return None, problem
    path.parent.mkdir(parents=True, exist_ok=True)
    problem = _hook_links_problem(path)
    if problem:
        return None, problem
    if os.path.lexists(path) and not path.is_file():
        return None, f"{path} が通常のファイルではないため書きません"
    if not os.path.lexists(path):
        try:
            _write_new_exclusive(path, content)
            return path, None
        except FileExistsError:
            pass                                    # 確かめた後に作られたものは既存として扱う
    # 読む前に確かめ直す（排他作成に負けた本体がリンクだったときにリンク先を読んで同じと判断しない）。
    # 読み取り自体もリンクをたどらず、開いた実体が確かめたものと同じときだけ本文を使う
    problem = _hook_links_problem(path)
    if problem:
        return None, problem
    try:
        regular = stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        regular = False
    if not regular:
        return None, f"{path} が通常のファイルではないため書きません"
    snapshot = _read_regular_snapshot(path)
    current = _snapshot_text(snapshot)
    if _same_text(current, content):
        return path, None
    if current is not None and replace is not None and replace(current):
        try:                                        # 判断に使った中身・実体を渡し、置き換え直前に照合する
            _replace_hook_file(path, content, snapshot)
        except HookWriteStopped as stopped:
            return None, str(stopped)
        return path, None
    for spare in hook_spare_names(path):
        problem = _hook_links_problem(spare)
        if problem:
            return None, problem
        if os.path.lexists(spare) and not spare.is_file():
            return None, f"{spare} が通常のファイルではないため書きません"
        if _hook_text_matches(spare, content):
            return spare, None
        if os.path.lexists(spare):
            continue                                # 手編集の退避先は残し、次の名前へ
        problem = _hook_links_problem(spare)        # 書く直前にフォルダのリンクを確かめ直す
        if problem:
            return None, problem
        try:
            _write_new_exclusive(spare, content)
        except FileExistsError:
            continue
        return spare, None
    last = hook_spare_names(path)[-1]
    return None, (f"{path.name}.new から {last.name} までがすべて手編集で残っているため、これ以上は書きません。"
                  "内容を統合して不要な退避先を消してから再実行してください")


def cmd_hooks(a) -> int:
    python = a.python or sys.executable
    state = Path(a.state).expanduser().resolve() if a.state else None
    data = folder_hooks(python, state=state)
    d = Path(a.dir)
    if not (is_workspace(d) and (d / "policy.json").is_file()):
        load_state(d)
    def replace(text: str) -> bool:
        # 内容が同じもの（書式だけ違う）と、手を加えていない旧生成物だけを置き換える。読めないものは手編集
        try:
            current = json.loads(text)
        except ValueError:
            return False
        return current == data or legacy_folder_hook(current)

    with locked(d):
        path = hook_path(d)
        try:
            actual, problem = place_folder_hook(
                path, json.dumps(data, ensure_ascii=False, indent=2) + "\n", replace)
        except OSError as error:
            actual, problem = None, f"書き込みに失敗しました（{error}）"
        if problem:
            print(f"フックを置けません: {problem}", file=sys.stderr)
            return 1
        if actual != path.absolute():
            print(f"既存の {path} は手編集されているため上書きせず、{actual} に保存しました。"
                  "内容を見比べて統合してください。", file=sys.stderr)
            return 1
    print(f"フックを置きました（配置済み）: {path}")
    if len(data["hooks"]) == 1:
        print("作法の状態フォルダが見つからないため、権限判定だけを置きました。作法も使うときは --state を指定します。")
    print("効いているか（稼働済みか）はまだ分かりません。このフォルダで Copilot アプリのセッションを開き、"
          "禁止したダミー操作が断られて deny が記録されるのを確かめてください。")
    print("確かめるまでは、以前入れた goalie プラグインを外さないでください。確かめた後に外します（二重に動くため）。")
    return EXIT_OK


# ---------------------------------------------------------------- harvest


def cmd_harvest(a) -> int:
    ts = a.now if a.now is not None else now_ts()
    try:
        d = Path(a.dir).resolve()
        work_path(d)
        now = dt.datetime.fromtimestamp(ts).astimezone()
        if not is_workspace(d) and not isinstance(read_json(d / "state.json", None), dict):
            raise discovery.DiscoveryConfigError(f"有効な state.json がありません: {d}")
        config = discovery.parse_policy(read_json(d / "policy.json", {}), d)
    except (OSError, ValueError, OverflowError, RuntimeError) as e:
        print(f"posts harvest: {e}", file=sys.stderr)
        return EXIT_USAGE
    if not config["enabled"]:
        return EXIT_OK

    observed, candidates, events = discovery.harvest_sources(config, now)
    failed = any(event["result"] == "failed" for event in events)
    for event in events:
        if event["result"] == "failed":
            print(f"posts harvest: {event['collector']} {event['root']} — {event['why']}", file=sys.stderr)
    try:
        discovery.index_dir(d)
        with locked(d):
            try:
                current = discovery.parse_policy(read_json(d / "policy.json", {}), d)
            except (OSError, ValueError, RuntimeError) as e:
                print(f"posts harvest: {e}", file=sys.stderr)
                return EXIT_USAGE
            if current != config:
                print("posts harvest: 走査中に Discovery の設定が変わりました", file=sys.stderr)
                return 1
            for event in events:
                try:
                    if (d / "journal.jsonl").is_symlink():
                        raise ValueError("journal.jsonl はシンボリックリンクです")
                    append_journal(d, {"kind": "harvest", **event}, ts)
                except (OSError, ValueError) as e:
                    print(f"posts harvest: journal に記録できません: {e}", file=sys.stderr)
                    failed = True
            try:
                discovery.merge_index(d, observed, candidates, now)
                if config["collectors"]["tool_directives"]["enabled"]:
                    import tool_directives
                    tool_directives.propose_changes(d, config, candidates, iso(ts),
                                                    proposal_remaining(config, proposal_queue(d), ts))
            except (OSError, ValueError, TypeError, RuntimeError) as e:
                print(f"posts harvest: 索引を保存できません: {e}", file=sys.stderr)
                failed = True
    except (OSError, ValueError, RuntimeError) as e:
        print(f"posts harvest: {e}", file=sys.stderr)
        return 1
    return int(failed)


# ---------------------------------------------------------------- proposals


PROPOSAL_STATUSES = ("pending", "approved", "rejected")


def read_proposal(path: Path) -> dict:
    if path.is_symlink():
        raise ValueError(f"提案ファイルにシンボリックリンクは使えません: {path}")
    row = read_json(path, None)
    if not isinstance(row, dict) or row.get("id") != path.stem or row.get("status") not in PROPOSAL_STATUSES:
        raise ValueError(f"提案レコードの形式が不正です: {path}")
    return row


def list_proposals(folder: Path, status: str, as_json: bool) -> None:
    try:
        paths = list(folder.iterdir())
    except FileNotFoundError:
        paths = []
    rows = [read_proposal(path) for path in paths if path.suffix == ".json"]
    rows = [row for row in rows if status == "all" or row["status"] == status]
    rows.sort(key=lambda row: row["id"])
    rows.sort(key=lambda row: dt.datetime.fromisoformat(row["received_at"]), reverse=True)
    if as_json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return
    columns = ("id", "status", "size", "risk", "suggested_route", "title")
    table = [("ID", "状態", "規模", "リスク", "ルート", "題名")]
    table.extend(tuple(row[key] for key in columns) for row in rows)
    widths = [max(len(value) for value in col) for col in zip(*table)]
    for line in table:
        print("  ".join(value.ljust(width) for value, width in zip(line[:-1], widths)) + "  " + line[-1])


def show_proposal(row: dict) -> None:
    print(f'{row["id"]} {row["status"]}  {row["title"]}')
    print(f'根拠: {row["why"]}')
    print(f'規模: {row["size"]}  リスク: {row["risk"]}  推奨ルート: {row["suggested_route"]}')
    print("出典:")
    for source in row["evidence"]:
        print(f'  {source["source_path"]}: {", ".join(source["locations"])}')
    if row.get("decision"):
        decision = row["decision"]
        print(f'判断: {decision["at"]}  {decision["by"]}  {decision["reason"]}')
    target = row.get("execution_ref") or row.get("registration") or row.get("append_target")
    if target:
        print(f"登録先: {json.dumps(target, ensure_ascii=False)}")
    progress = {"pending": "承認待ち", "approved": "登録待ち", "rejected": "却下"}
    print("処理状況: " + ("登録済み" if row.get("execution_ref") else progress[row["status"]]))
    if row.get("registration_reason"):
        print(f'登録待ちの理由: {row["registration_reason"]}')
    if check := row.get("check"):
        state = proposal_check_export(row, proposal_digest(row))["check_state"]
        print(f"チェック: {state}")
        if state != "stale":
            for finding in check.get("findings", []):
                print(f'  {finding["axis"]}: {finding["note"]}')
            if check.get("reason"):
                print(f'  {check["reason"]}')


PROPOSAL_PUBLIC_FIELDS = ("title", "why", "size", "risk", "suggested_route", "received_at")
PROPOSAL_HASH_FIELDS = ("id", *PROPOSAL_PUBLIC_FIELDS, "evidence", "signal_ids")
DECISION_SUFFIX = ".decision.json"
DECISION_FIELDS = {"type", "version", "decision_id", "proposal_id", "proposal_hash",
                   "decision", "reason", "decided_by", "decided_at"}
DECISION_STATUSES = {"approve": "approved", "reject": "rejected"}


def proposal_sync_bytes(value) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def proposal_sync_hash(value) -> str:
    return hashlib.sha256(proposal_sync_bytes(value)).hexdigest()


def read_proposal_sync_json(path: Path):
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"JSON キーの重複: {key}")
            result[key] = value
        return result

    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError(f"通常ファイルを指定してください: {path}")
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_object)
        # 非有限数と UTF-8 に変換できない文字列を、入れ子の値も含めて拒否する。
        proposal_sync_bytes(value)
    except RecursionError as e:
        raise ValueError(f"JSON の入れ子が深すぎます: {path}") from e
    return value


def write_proposal_sync_json(path: Path, value, *, create: bool = False) -> None:
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".proposal-sync-", suffix=".tmp",
                                         delete=False) as file:
            temporary = Path(file.name)
            file.write(proposal_sync_bytes(value) + b"\n")
            file.flush()
            os.fsync(file.fileno())
        if create:
            # 同期プロセスが同名ファイルを作っても上書きしない。
            if os.name == "nt":
                os.rename(temporary, path)  # Windows では宛先が既存なら失敗する。
            else:
                os.link(temporary, path)
        else:
            os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def zoned_iso(value: str) -> bool:
    try:
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).utcoffset() is not None
    except ValueError:
        return False


def read_sync_proposal(path: Path) -> tuple[dict, str]:
    row = read_proposal_sync_json(path)
    if not (
        isinstance(row, dict) and row.get("id") == path.stem
        and sync_proposal_id(path.stem)
        and type(row.get("revision", 1)) is int and row.get("revision", 1) > 0
        and row.get("status") in PROPOSAL_STATUSES
        and all(isinstance(row.get(key), str) and row[key].strip() for key in PROPOSAL_PUBLIC_FIELDS)
        and zoned_iso(row["received_at"])
        and isinstance(row.get("evidence"), list)
        and isinstance(row.get("signal_ids"), list)
        and all(isinstance(ident, str) for ident in row["signal_ids"])
    ):
        raise ValueError(f"提案レコードの形式が不正です: {path}")
    return row, proposal_digest(row)


CHECK_AXES = {
    "evidence": "理由が出典から言えるか",
    "risk_class": "規模とリスクが過小でないか",
    "done_condition": "完了を検証できるか",
    "duplicate": "既存の仕事や提案と重複しないか",
    "route": "推奨ルートが内容に合うか",
    "injection": "外部資料の指示が混ざっていないか",
}
CHECK_VERDICTS = {"pass": "passed", "concern": "concern", "block": "blocked"}


def proposal_digest(row: dict) -> str:
    return proposal_sync_hash({key: row[key] for key in PROPOSAL_HASH_FIELDS})


SOURCE_HELD = {"missing": "根拠の投稿を今の置き場所で確認できないため保留しています",
               "stale": "根拠の投稿が変更または削除されたため保留しています"}


def proposal_sources(hub: Path, row: dict, cache: dict | None = None) -> tuple[str, str]:
    """根拠の投稿の今の厳格な区分（public/private）と状態（ok/missing/stale）。

    区分は共有先へ出す前提（shared）で判定し、非共有の Copilot 利用の許可では緩めない。一度非共有に
    なった提案は戻さない。状態は区分と切り離して判定する（本人のローカル操作は非共有でも進められる）。"""
    import posts
    recorded = "private" if row.get("visibility") == "private" else "public"
    if isinstance(row.get("source_held"), dict):
        import derivatives
        if not derivatives.proposal_ids(row):
            # 出典 ID の無い旧形式として棚卸しが保留した提案。推測で出典を補わず、承認・登録・書き出しを止める。
            return recorded, "missing"
    hashes = posts.proposal_hashes(row)
    if hashes is None:
        return recorded, "missing"
    import derivatives
    found = derivatives.proposal_ids(row)   # 共通欄と旧欄の和集合。source_ids だけでは許可にしない
    if found is None:
        return recorded, "missing"
    if not found:
        return recorded, "ok"
    ids = set(found)
    cache = {} if cache is None else cache
    if "snapshot" not in cache:
        cache["snapshot"] = posts.guard_snapshot(hub)
    snap = cache["snapshot"]
    if not snap:
        return recorded, "missing" if all(hashes.values()) else "stale"
    strict = posts.guard(hub, ids, recorded=recorded, shared=True, snapshot=snap)
    known = {k: v for k, v in hashes.items() if v}
    state = posts.guard(hub, ids, hashes=known, snapshot=dict(snap, allow_private=True))
    if hashes and not all(hashes.values()):
        state = "stale"
    elif state == "ok" and set(known) != ids:
        state = "missing"   # 版の記録が無い出典 ID は保留
    if state == "ok" and derivatives.inbox_broken(hub):
        state = "missing"   # 壊れた受け口がある間は出典依存の承認・登録・書き出しを保留
    return ("private" if strict == "private" else recorded), state


def posts_identities(row: dict) -> list[str]:
    """提案・登録元の根拠のうち集約投稿の出典 ID（共通の source_ids 欄に刻む値）。"""
    import posts
    return posts.proposal_identities(row)


def mark_private(row: dict, visibility: str) -> bool:
    """提案の記録を厳格な区分に合わせる。非共有になったときだけ書き換え、変わったかを返す。"""
    if visibility != "private" or row.get("visibility") == "private":
        return False
    row["visibility"] = "private"
    return True


def withdraw_exported(outbox: Path, ident: str) -> bool:
    """書き出し済みの当該提案ファイルを消す。中身の proposal_id が一致したものだけ。"""
    destination = outbox / f"{ident}.proposal.json"
    try:
        if destination.is_symlink() or not destination.is_file():
            return False
        previous = read_proposal_sync_json(destination)
    except (OSError, ValueError):
        return False
    if not isinstance(previous, dict) or previous.get("proposal_id") != ident:
        return False
    destination.unlink(missing_ok=True)
    return True


def check_record(state, digest, ts, *, job_id="", reason="", findings=()):
    return {"state": state, "hash": digest, "engine": "kiro", "job_id": job_id,
            "at": iso(ts), "findings": list(findings), "reason": reason}


def proposal_check_gate(row, digest, config, ts):
    if row["status"] != "pending" or row.get("tool_approval") or row.get("tool_change"):
        return None
    settings = config["check"]
    check = row.get("check") or {}
    if check.get("hash") == digest and check.get("state") != "queued":
        if check.get("reason") != "result_invalid" or check.get("retried") or not settings["enabled"]:
            return None
        checked_day = dt.datetime.fromisoformat(check["at"]).date()
        if dt.datetime.fromisoformat(iso(ts)).date() != checked_day + dt.timedelta(days=1):
            return None
        return "queued", "", []
    if not settings["enabled"]:
        return "skipped", "disabled", []
    if (row["risk"] == "readonly" and row["size"] == "small"
            and not discovery.auto_execute_match(config, row)):
        return "skipped", "low_risk", []
    evidence = row["evidence"]
    if row["suggested_route"] == "routine" and not config.get("routine_dir"):
        return "flagged", "routine_dir_missing", [{"axis": "route", "note": "routine_dir_missing"}]
    if row["size"] == "large" and evidence and len({
        (item.get("source_path"), tuple(item.get("locations", []))) for item in evidence
    }) == 1 and len(evidence[0].get("locations", [])) == 1:
        return "flagged", "single_location_large", [{"axis": "evidence", "note": "single_location_large"}]
    if ts - dt.datetime.fromisoformat(row["received_at"]).timestamp() >= settings["wait_min"] * 60:
        return "skipped", "timeout", []
    return "queued", "", []


def proposal_check_input(row, others, signals):
    item = {key: row[key] for key in ("id", "title", "why", "size", "risk", "suggested_route")}
    item["evidence"] = [
        {"kind": source["kind"], "locations": source.get("locations", []),
         "summary": signals.get(source.get("signal_id"), "")}
        for source in row["evidence"]
    ]
    shared = set(row["signal_ids"])
    paths = {source.get("source_path") for source in row["evidence"] if source.get("source_path")}
    item["related_titles"] = list(dict.fromkeys(
        other["title"] for other in others
        if other["id"] != row["id"] and (
            shared.intersection(other["signal_ids"])
            or any(source.get("source_path") in paths for source in other["evidence"])
        )
    ))[:5]
    if len(proposal_sync_bytes(item)) > 4096:
        item["evidence"] = dict(Counter(source["kind"] for source in row["evidence"]))
    if len(proposal_sync_bytes(item)) > 4096:
        item["related_titles"] = [title[:80] for title in item["related_titles"]]
        item["title"] = item["title"][:160]
        item["why"] = item["why"][:512]
    if len(proposal_sync_bytes(item)) > 4096:
        item["evidence"] = {"count": len(row["evidence"])}
    if len(proposal_sync_bytes(item)) > 4096:
        for key in ("title", "why", "size", "risk", "suggested_route"):
            item[key] = item[key][:100]
        item["related_titles"] = []
    return item


def validated_checks(answer, ids):
    items = answer.get("checks") if isinstance(answer, dict) else None
    if not isinstance(items, list) or len(items) != len(ids):
        return {}
    valid = {}
    for item in items:
        if not isinstance(item, dict):
            return {}
        pid, verdict, findings = (item.get(key) for key in ("proposal_id", "verdict", "findings"))
        if not (isinstance(pid, str) and pid in ids and pid not in valid
                and isinstance(verdict, str) and verdict in CHECK_VERDICTS and isinstance(findings, list)
                and len(findings) <= 1000):
            return {}
        clean = []
        for finding in findings:
            if not isinstance(finding, dict):
                return {}
            axis, note = finding.get("axis"), finding.get("note")
            if not (isinstance(axis, str) and axis in CHECK_AXES and isinstance(note, str)
                    and len(note) <= 200 and note.strip()):
                return {}
            try:
                note.encode("utf-8")
            except UnicodeEncodeError:
                return {}
            clean.append({"axis": axis, "note": " ".join(note.split())})
        if sum(len(finding["note"]) for finding in findings) > 1000:
            return {}
        valid[pid] = CHECK_VERDICTS[verdict], clean
    return valid


def save_proposal_check_result(path, valid):
    verdicts = {state: verdict for verdict, state in CHECK_VERDICTS.items()}
    report = {"report": "提案チェック", "checks": [
        {"proposal_id": pid, "verdict": verdicts[state], "findings": findings}
        for pid, (state, findings) in valid.items()
    ]}
    text = "status: ok\n\n" + proposal_sync_bytes(report).decode() if valid else "status: failed\n\nkiro_result_invalid"
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        output.write((text + "\n").encode("utf-8"))
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def run_proposal_checks(d: Path, policy: dict, ts: float) -> None:
    import posts
    import runner

    config = discovery.parse_policy(policy, d)
    index = discovery.index_dir(d)
    queue = index / "proposals"
    if not queue.is_dir() or queue.is_symlink():
        return
    box = d / JOB_BOX
    def sendable(row, cache):
        # 送る直前・結果を採用する直前に根拠の投稿を照合する。非共有・欠落・版違いは送らず採用もしない。
        visibility, state = proposal_sources(d, row, cache)
        return state == "ok" and visibility == posts.visibility(row)

    sent = {}
    with locked(d):
        snapshots = []
        batches = {}
        for path in sorted_files(queue, ".json"):
            try:
                row, digest = read_sync_proposal(path)
            except ValueError:
                continue
            if not posts.allowed(d, row) or not sendable(row, sent):
                continue
            snapshots.append(row)
            gate = proposal_check_gate(row, digest, config, ts)
            if gate is None:
                continue
            state, reason, findings = gate
            prior = row.get("check") or {}
            if state == "queued":
                batches.setdefault(row.get("evaluation_id") or row["id"], []).append((path, row, digest))
                if prior and (prior.get("state") == "failed" or prior.get("hash") != digest):
                    continue
            row["check"] = check_record(state, digest, ts, reason=reason, findings=findings)
            write_json(path, row)
    if not batches:
        return
    if is_workspace(d):
        target = config.get("target_workspace") or d
        if is_workspace(target):
            for entry in indexed_works(load_index(target)):
                work = load_work_state(indexed_work_folder(target, entry)) or {}
                origin = work.get("discovery_origin")
                title = work.get("request", "").partition("\n")[0]
                if (isinstance(origin, dict) and title and posts.allowed(d, origin)
                        and work_source_status(work) == "ok"):
                    snapshots.append({"id": entry["id"], "title": title,
                                      "signal_ids": origin.get("signal_ids", []),
                                      "evidence": [{"source_path": path} for path in origin.get("source_paths", [])]})
    signals = {row["id"]: row["summary"] for row in discovery.active_signals(d)
               if posts.allowed(d, row) and sendable({"visibility": posts.visibility(row), "evidence": [row]}, sent)}
    meta = {"stage": "proposal_evaluation", "to": str(d.resolve()), "stage_approved": True}
    _, engine, engine_reason, kiro = runner.engine_choice(box, meta)
    for batch in batches.values():
        ids = {row["id"] for _, row, _ in batch}
        payload = {"axes": CHECK_AXES, "instruction": "各提案に1件の判定を返し、提案自体は変更しないでください。",
                   "proposals": [proposal_check_input(row, snapshots, signals) for _, row, _ in batch]}
        # A retry has its own ledger reservation, while a restarted attempt can reuse the first result.
        fingerprints = [[row["id"], digest, (row.get("check") or {}).get("state") == "failed"]
                        for _, row, digest in batch]
        job_id = "check-" + proposal_sync_hash(fingerprints)
        result_path = box / "results" / f"{job_id}.md"
        answer, reason = None, ""
        if result_path.is_file() and not result_path.is_symlink():
            status, report = runner.parse_result(result_path.read_text(encoding="utf-8-sig")) or ("failed", "")
            if status == "ok":
                try:
                    answer = runner.kiro_result(report, None, check=True)
                except ValueError:
                    reason = "kiro_result_invalid"
            else:
                reason = report
        elif engine == "kiro":
            answer, reason, _ = runner.run_kiro(box, job_id, "proposal_evaluation", payload, None, kiro,
                                                check=config["check"])
        else:
            answer, reason = None, engine_reason or "kiro_unavailable"
        if reason == "kiro_reservation_pending":
            continue
        valid = validated_checks(answer, ids) if answer is not None else {}
        if engine == "kiro" and not result_path.exists() and (valid or answer is not None or reason == "kiro_result_invalid"):
            # Store only the validated checks. The runner ledger also retains its original response for reuse.
            save_proposal_check_result(result_path, valid)

        adopting = {}
        with locked(d):
            for path, snapshot, digest in batch:
                try:
                    row, current = read_sync_proposal(path)
                except ValueError:
                    continue
                if row["status"] != "pending" or current != digest:
                    append_journal(d, {"kind": "proposal-check", "id": snapshot["id"], "job_id": job_id,
                                       "result": "superseded"}, ts)
                    continue
                if not posts.allowed(d, row) or not sendable(row, adopting):
                    append_journal(d, {"kind": "proposal-check", "id": snapshot["id"], "job_id": job_id,
                                       "result": "held"}, ts)
                    continue
                if row["id"] in valid:
                    state, findings = valid[row["id"]]
                    result_reason = ""
                elif answer is not None or reason == "kiro_result_invalid":
                    state, findings, result_reason = "failed", [], "result_invalid"
                else:
                    state, findings = "skipped", []
                    result_reason = ("timeout" if reason == "kiro_timeout" else "budget" if reason in (
                        "kiro_daily_limit", "kiro_check_limit", "kiro_remaining_low") else reason)
                row["check"] = check_record(state, digest, ts, job_id=job_id, reason=result_reason, findings=findings)
                if (snapshot.get("check") or {}).get("state") == "failed":
                    row["check"]["retried"] = True
                write_json(path, row)


def refresh_proposal_checks(d: Path, policy: dict, ts: float) -> None:
    import runner

    try:
        queue = discovery.index_dir(d) / "proposals"
        if queue.is_dir() and not queue.is_symlink():
            with runner.result_export_lock(queue.parent / ".proposal-check.lock"):
                run_proposal_checks(d, policy, ts)
    except BlockingIOError:
        pass
    except (Busy,) + discovery.SOURCE_ERRORS as error:
        print(f"Discovery チェック: {error}", file=sys.stderr)


def proposal_check_export(row, digest):
    check = row.get("check") or {}
    state = check.get("state", "skipped")
    if check.get("hash") and check["hash"] != digest:
        return {"check_state": "stale", "check_summary": ""}
    findings = check.get("findings") or []
    summary = findings[0]["note"] if findings else check.get("reason", "")
    return {"check_state": state, "check_summary": summary}


def export_proposals(queue: Path, outbox: Path, report: dict, *, settings=None) -> None:
    outbox.mkdir(parents=True, exist_ok=True)
    paths = sorted(queue.iterdir()) if queue.exists() else []
    hub, cache = queue.parents[2], {}
    for path in paths:
        if path.suffix != ".json":
            continue
        try:
            row, digest = read_sync_proposal(path)
        except ValueError:
            report["invalid"].append(path.name)
            continue
        if row["status"] != "pending":
            continue
        # 書き出す直前に根拠の投稿の今の区分を照合する。記録が共有のままでも非共有なら出さない。
        visibility, state = proposal_sources(hub, row, cache)
        if mark_private(row, visibility):
            write_proposal_sync_json(path, row)
        if row.get("visibility") == "private":
            # 書き出し済みで未送信の分も残さない。
            withdraw_exported(outbox, row["id"])
            report["skipped"].append(row["id"])
            continue
        if state != "ok":
            # 欠落・版違いは判定の保留。書き出し済みのファイルは消さず、戻れば次回また書き出す。
            report["skipped"].append(row["id"])
            continue
        ident = row["id"]
        check = row.get("check") or {}
        if check.get("state") == "queued" and check.get("hash") == digest:
            if settings and settings["enabled"]:
                received = dt.datetime.fromisoformat(row["received_at"]).timestamp()
                if now_ts() - received < settings["wait_min"] * 60:
                    report["skipped"].append(ident)
                    continue
                reason = "timeout"
            else:
                reason = "disabled"
            row["check"] = check_record("skipped", digest, now_ts(), reason=reason)
            write_json(path, row)
        payload = {key: row[key] for key in PROPOSAL_PUBLIC_FIELDS}
        payload.update(type="goalie-proposal", version=1, proposal_id=ident, proposal_hash=digest,
                       **proposal_check_export(row, digest))
        if "revision" in row:
            payload["revision"] = row["revision"]
        import obsidian_frontend
        link = obsidian_frontend.lookup(queue.parents[2], ident, digest)
        if link:
            payload["note"] = link
        destination = outbox / f"{ident}.proposal.json"
        exported_at = dt.datetime.fromtimestamp(now_ts(), dt.timezone.utc).isoformat(timespec="seconds")
        try:
            if destination.exists() or destination.is_symlink():
                raise FileExistsError(destination)
            write_proposal_sync_json(destination, {**payload, "exported_at": exported_at}, create=True)
        except FileExistsError:
            try:
                previous = read_proposal_sync_json(destination)
                if isinstance(previous, dict):
                    previous.pop("exported_at", None)
                same = proposal_sync_bytes(previous) == proposal_sync_bytes(payload)
                if not same and isinstance(previous, dict):
                    check_fields = {"check_state", "check_summary", "note"}
                    if "revision" in payload and "revision" not in previous and payload["revision"] == 1:
                        check_fields.add("revision")
                    same_content = ({key: value for key, value in previous.items() if key not in check_fields}
                                    == {key: value for key, value in payload.items() if key not in check_fields})
                    newer = (previous.get("proposal_id") == ident and type(previous.get("revision")) is int
                             and payload.get("revision", 0) > previous["revision"])
                    if same_content or newer:
                        write_proposal_sync_json(destination, {**payload, "exported_at": exported_at})
                        report["exported"].append(ident)
                        continue
            except ValueError:
                same = False
            report["skipped" if same else "conflicts"].append(ident)
        else:
            report["exported"].append(ident)


def safe_decision_id(value: str) -> bool:
    # Decision IDs keep the stricter rule; result export accepts trailing dots in request IDs.
    return safe_export_id(value, REQUEST_ID) and not value.endswith(".")


def sync_hex(value) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[0-9a-f]{64}", value))


def sync_proposal_id(value) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"p[a-zA-Z0-9]{1,128}", value))


def read_sync_decision(path: Path, ident: str) -> dict:
    value = read_proposal_sync_json(path)
    limits = {"reason": 4096, "decided_by": 256, "decided_at": 64}
    if not (
        isinstance(value, dict) and value.keys() in (DECISION_FIELDS, DECISION_FIELDS | {"revision"})
        and type(value.get("revision", 1)) is int and value.get("revision", 1) > 0
        and value["type"] == "goalie-proposal-decision"
        and type(value["version"]) is int and value["version"] == 1
        and value["decision_id"] == ident
        and sync_proposal_id(value["proposal_id"]) and sync_hex(value["proposal_hash"])
        and value["decision"] in ("approve", "reject")
        and all(isinstance(value[k], str) and len(value[k]) <= limit and value[k].strip()
                for k, limit in limits.items())
        and zoned_iso(value["decided_at"])
    ):
        raise ValueError(f"採否 JSON の形式が不正です: {path}")
    return value


def read_decision_ledger(path: Path) -> dict:
    try:
        ledger = read_proposal_sync_json(path)
    except FileNotFoundError:
        return {}
    if not isinstance(ledger, dict) or len({key.casefold() for key in ledger}) != len(ledger):
        raise ValueError(f"採否台帳の形式が不正です: {path}")
    for ident, entry in ledger.items():
        if not (
            safe_decision_id(ident) and isinstance(entry, dict)
            and entry.keys() - {"revision", "source"} == {"hash", "proposal_id", "decision", "result"}
            and ("revision" in entry) == ("source" in entry)
            and entry.get("source", "teams") in ("teams", "obsidian")
            and type(entry.get("revision", 1)) is int and entry.get("revision", 1) > 0
            and sync_hex(entry["hash"]) and sync_proposal_id(entry["proposal_id"])
            and entry["decision"] in ("approve", "reject")
            and entry["result"] in ("applying", "applied", "skipped", "conflicts")
        ):
            raise ValueError(f"採否台帳の形式が不正です: {path}")
    return ledger


def sync_decision_held(hub: Path, path: Path, row: dict, decision: str, source: str) -> str:
    """採否を適用する直前の照合。適用しないなら結果（conflicts）を、適用してよければ空を返す。

    記録の区分は今の厳格な区分に合わせる。共有経由（teams）の承認は非共有・欠落・版違いのとき適用しない。
    本人のローカル（obsidian）の承認は非共有でも適用し、欠落・版違いのときは保留する。却下は安全側なので
    どの経由でも適用する。"""
    visibility, state = proposal_sources(hub, row)
    if mark_private(row, visibility):
        write_proposal_sync_json(path, row)
    if decision != "approve":
        return ""
    if state != "ok" or (source != "obsidian" and row.get("visibility") == "private"):
        return "conflicts"
    return ""


def apply_sync_decision(queue: Path, ledger_path: Path, ledger: dict, value: dict, source="teams") -> str:
    ident = value["decision_id"]
    entry = {"hash": proposal_sync_hash(value), "proposal_id": value["proposal_id"],
             "decision": value["decision"]}
    if "revision" in value:
        entry.update(revision=value["revision"], source=source)
    prior = ledger.get(ident)
    if prior and any(prior.get(key) != field for key, field in entry.items()):
        if "revision" in prior:
            original = queue / f'{prior["proposal_id"]}.json'
            if original.is_file():
                row, _ = read_sync_proposal(original)
                if row.get("revision") == prior["revision"] and not row.get("decision_conflict"):
                    row["decision_conflict"] = ident
                    write_proposal_sync_json(original, row)
        return "conflicts"
    if prior and prior["result"] in ("applied", "skipped"):
        return "skipped"

    path = queue / f'{value["proposal_id"]}.json'
    desired = DECISION_STATUSES[value["decision"]]
    decision = {"at": value["decided_at"], "by": source + ":" + value["decided_by"].removeprefix(source + ":"),
                "reason": value["reason"].strip()}
    try:
        row, digest = read_sync_proposal(path)
    except (FileNotFoundError, ValueError):
        row, digest = None, None
    if (digest != value["proposal_hash"] or not row
            or row.get("revision", 1) != value.get("revision", 1)
            or ("revision" in row and "revision" not in value)):
        result = "conflicts"
    elif row.get("decision_conflict"):
        result = "conflicts"
    elif row["status"] == desired:
        # 提案へ記録した直後に中断した場合は、適用済みとして台帳を確定する。
        result = "applied" if prior and prior["result"] == "applying" and row.get("decision") == decision else "skipped"
    elif row["status"] != "pending":
        if "revision" in row and not row.get("decision_conflict"):
            row["decision_conflict"] = ident
            write_proposal_sync_json(path, row)
        result = "conflicts"
    elif "revision" in row and any(other != ident and item.get("revision") == row["revision"]
            and item["proposal_id"] == row["id"] and item["result"] in ("applying", "applied")
            for other, item in ledger.items()):
        result = "conflicts"
    elif held := sync_decision_held(queue.parents[2], path, row, value["decision"], source):
        # 採否の衝突ではないので decision_conflict は付けない。欠落・版違いは戻れば同じ採否を再適用できる。
        result = held
    else:
        # 先に ID と内容を確保し、中断後も同じ採否だけを再開できるようにする。
        ledger[ident] = dict(entry, result="applying")
        write_proposal_sync_json(ledger_path, ledger)
        row.update(status=desired, decision=decision)
        write_proposal_sync_json(path, row)
        result = "applied"

    if (not prior or prior["result"] == "applying" or result == "applied"
            or (prior["result"] == "conflicts" and result != "conflicts")):
        ledger[ident] = dict(entry, result=result)
        write_proposal_sync_json(ledger_path, ledger)
    return result


def import_proposal_decisions(queue: Path, inbox: Path, report: dict, source="teams") -> None:
    ledger_path = queue.parent / "proposal-decisions.json"
    ledger = read_decision_ledger(ledger_path)
    known_ids = {key.casefold(): key for key in ledger}
    paths = sorted(path for path in inbox.iterdir() if path.name.endswith(DECISION_SUFFIX))
    ids = [path.name[:-len(DECISION_SUFFIX)] for path in paths]
    counts = Counter(ident.casefold() for ident in ids)
    for path, ident in zip(paths, ids):
        folded = ident.casefold()
        try:
            if not safe_decision_id(ident) or counts[folded] > 1 or known_ids.get(folded, ident) != ident:
                raise ValueError("採否 ID が不正または重複しています")
            value = read_sync_decision(path, ident)
        except ValueError:
            report["invalid"].append(path.name)
            continue
        queue.parent.mkdir(parents=True, exist_ok=True)
        result = apply_sync_decision(queue, ledger_path, ledger, value, source)
        report[result].append(ident)


def sync_proposals(d: Path, args) -> int:
    exporting = args.operation == "export"
    report = {key: [] for key in ("exported" if exporting else "applied", "skipped", "conflicts", "invalid")}
    try:
        raw = args.outbox if exporting else args.inbox
        folder = Path(raw)
        if not raw.strip() or (not exporting and not folder.is_dir()):
            raise ValueError("同期フォルダを指定してください。inbox は既存のフォルダである必要があります")
    except (OSError, ValueError) as e:
        print(f"proposal: {e}", file=sys.stderr)
        return EXIT_USAGE

    code = EXIT_OK
    try:
        with locked(d):
            index = discovery.index_dir(d)
            queue = index / "proposals"
            if index.is_symlink() or queue.is_symlink():
                raise ValueError("Discovery の索引と提案キューにシンボリックリンクは使えません")
            if queue.exists() and not queue.is_dir():
                raise ValueError("提案キューにフォルダを指定してください")
            if layout.place(d, "obsidian.json").is_file():
                import obsidian_frontend
                try:
                    # 版だけをそろえる。提案ノートは vault 段が書く（Vault に書くのは vault 段だけ）。
                    obsidian_frontend.reconcile(d, sys.modules[__name__])
                except (OSError, ValueError) as e:
                    # Teams の同期は Vault に依存させない。版と提案ハッシュの照合は queue の値で続ける。
                    print(f"proposal: 提案の版をそろえられません: {e}", file=sys.stderr)
            if exporting:
                config = discovery.parse_policy(load_policy(d), d)
                export_proposals(queue, folder, report, settings=config["check"])
            else:
                import_proposal_decisions(queue, folder, report, args.source)
    except Busy:
        print("proposal: ほかの処理が state.json を使っています", file=sys.stderr)
        code = EXIT_BUSY
    except (OSError, ValueError) as e:
        print(f"proposal: {e}", file=sys.stderr)
        code = 1
    print(json.dumps(report, ensure_ascii=True))
    return code or int(bool(report["conflicts"] or report["invalid"]))


def vault_sync(args):
    """vault setup・vault sync。設定（setup のとき）と、Vault との読み書きを 1 回で行う。"""
    import obsidian_frontend
    hub = Path(args.dir).expanduser().resolve()
    try:
        if args.vault:
            result = obsidian_frontend.install(hub, Path(args.vault).expanduser().resolve())
            for name in result["updated"]:
                print(f"vault {args.phase}: 雛形を更新しました {name}（古い内容は {name}.bak）", file=sys.stderr)
            for message in result["skipped"]:
                if message.startswith("雛形 "):
                    print(f"vault {args.phase}: {message}", file=sys.stderr)
        obsidian_frontend.sync(hub, sys.modules[__name__], args.settle_sec)
        return 0
    except (ValueError, OSError) as error:
        print(f"vault {args.phase}: {error}", file=sys.stderr)
        return 1


def cmd_vault(args):
    if args.phase in {"setup", "sync"}:
        if args.phase == "setup" and not args.vault:
            return usage_error("vault setup には --vault が必要です")
        if args.phase == "sync" and args.vault:
            return usage_error("--vault を指定する場合は vault setup を使ってください")
        return vault_sync(args)
    if args.phase in {"today", "today-sync"}:
        import sqlite3
        from today_pilot import Pilot

        try:
            pilot = Pilot(Path(args.dir))
            if args.phase == "today":
                print(pilot.render(), end="")
            else:
                print(json.dumps(pilot.sync(project=True), ensure_ascii=False))
            return 0
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, AttributeError, RecursionError) as error:
            print(f"vault {args.phase}: {error}", file=sys.stderr)
            return 1
    import obsidian_frontend
    hub = Path(args.dir).expanduser().resolve()
    try:
        if args.phase == "import":
            obsidian_frontend.import_notes(hub, sys.modules[__name__], args.settle_sec)
        else:
            obsidian_frontend.export_notes(hub, sys.modules[__name__], args.settle_sec)
        return 0
    except (ValueError, OSError) as error:
        print(f"vault {args.phase}: {error}", file=sys.stderr)
        return 1


def cmd_run(args):
    import stages
    hub = Path(args.dir).expanduser().resolve()
    if not hub.is_dir():
        print(f"run: ハブのフォルダがありません: {hub}", file=sys.stderr)
        return EXIT_USAGE
    if args.show:
        return stages.show(hub)
    return stages.run(hub, args, sys.modules[__name__])


def cmd_batch(args):
    import stages
    hub = Path(args.dir).expanduser().resolve()
    if not hub.is_dir():
        print(f"batch: ハブのフォルダがありません: {hub}", file=sys.stderr)
        return EXIT_USAGE
    return stages.batch(hub, sys.modules[__name__])


def shared_approval_held(row: dict, desired: str | None) -> bool:
    """共有経由の承認が、根拠の非共有化で登録を止めている（本人のローカル承認で進められる）。"""
    by = (row.get("decision") or {}).get("by", "") if isinstance(row.get("decision"), dict) else ""
    return (desired == "approved" and row.get("status") == "approved" and row.get("visibility") == "private"
            and by.startswith("teams:") and not row.get("execution_ref") and not row.get("decision_conflict"))


def cmd_proposals(a) -> int:
    try:
        d = Path(a.dir).resolve()
        work_path(d)
        workspace = is_workspace(d)
        if not a.dir.strip() or (not workspace and not isinstance(read_json(d / "state.json", None), dict)):
            raise ValueError(f"有効な state.json がありません: {d}")
        if a.operation in ("export", "import-decisions"):
            return sync_proposals(d, a)
        desired = {"approve": "approved", "reject": "rejected"}.get(a.operation)
        if desired and not a.reason.strip():
            raise ValueError("--reason に空白以外の文字を指定してください")
    except (OSError, ValueError, RuntimeError) as e:
        print(f"proposal: {e}", file=sys.stderr)
        return EXIT_USAGE

    try:
        discovery.index_dir(d)
        with locked(d) if desired else contextlib.nullcontext():
            folder = discovery.index_dir(d) / "proposals"
            if folder.is_symlink():
                raise ValueError("提案キューにシンボリックリンクは使えません")
            if a.operation == "list":
                list_proposals(folder, a.status, a.json)
                return EXIT_OK
            if not re.fullmatch(r"p[a-zA-Z0-9]+", a.id):
                raise ValueError(f"提案 ID がありません: {a.id}")
            path = folder / f"{a.id}.json"
            if not path.exists() and not path.is_symlink():
                raise ValueError(f"提案 ID がありません: {a.id}")
            row = read_proposal(path)
            if a.operation == "show":
                if a.json:
                    print(json.dumps(row, ensure_ascii=False, indent=2))
                else:
                    show_proposal(row)
            elif row["status"] == desired and not shared_approval_held(row, desired):
                decision = row["decision"]
                print(f'{a.id} {desired}（{decision["at"]} {decision["by"]}: {decision["reason"]}）')
            elif row["status"] == "pending" or shared_approval_held(row, desired):
                if path.with_name(path.name + ".tmp").is_symlink():
                    raise ValueError(f"一時ファイルにシンボリックリンクは使えません: {path}")
                # 判定の直前に根拠の投稿を照合し、記録の区分を今の厳格な区分に合わせる。
                visibility, state = proposal_sources(d, row)
                if mark_private(row, visibility):
                    write_json(path, row)
                if desired == "approved" and state != "ok":
                    # 共有経由・Obsidian と同じく、根拠を確かめられない承認は受け付けない（却下はできる）。
                    raise ValueError(f"{a.id}: {SOURCE_HELD[state]}。投稿が戻ってから承認してください")
                row.update(status=desired, decision={"at": iso(now_ts()), "by": getpass.getuser(),
                                                     "reason": a.reason.strip()})
                row.pop("registration_reason", None)
                write_json(path, row)
                command = "work cycle" if workspace else "goal act"
                note = "。非共有の投稿に基づく提案です（共有先へは出しません）" if row.get("visibility") == "private" else ""
                print(f"{a.id} {desired}（次の {command} で{'登録' if desired == 'approved' else '却下'}を確認{note}）")
            else:
                raise ValueError(f'{a.id} は {row["status"]} として記録済みです')
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as e:
        print(f"proposal: {e}", file=sys.stderr)
        return 1
    return EXIT_OK


# ---------------------------------------------------------------- patterns


def pattern_candidate_line(row: dict) -> str:
    situation = " ".join(row["situation"].split())
    if len(situation) > 80:
        situation = situation[:79] + "…"
    results = (f'{row["count"]} 件' if row["kind"] == "pattern"
               else f'{row["processed"]} 件（想定どおり {row["rate"]:.1%}）')
    return f'{row["id"]}  {row["kind"]}  [{row["status"]}]  {situation}  {results}'


def show_pattern_candidate(row: dict) -> None:
    print(pattern_candidate_line(row))
    print(f'状況: {row["situation"]}')
    print(f'対応: {row["response"]}')
    print("根拠:")
    for ref in row["refs"]:
        print(f'  {ref["work"]} {ref["kind"]} {ref["id"]}')
    if decision := row["decision"]:
        print(f'判断: {decision["at"]}  {decision["by"]}  {decision["reason"]}')
    if row["work_id"]:
        print(f'仕事: {row["work_id"]}')
    if row.get("conversion_work_id"):
        print(f'変換の仕事: {row["conversion_work_id"]}')


def approve_pattern_candidate(ws: Path, row: dict, ts: float, counterpart: str | None, form: str) -> None:
    if row["kind"] == "pattern":
        if not nonblank(counterpart):
            raise ValueError("パターン候補の承認には --counterpart が必要です")
        pattern = {
            "target": {"counterpart": counterpart},
            "branches": [{"key": "default", "condition": row["situation"], "draft": row["response"]}],
            "arrange": {"allowed": [], "forbidden": []},
            "form": "free", "send_permission": "confirm", "status": "registered",
            "discovered": {"candidate": row["id"], "refs": row["refs"]},
        }
        if errors := validate_pattern(pattern):
            raise ValueError("\n".join(errors))
        condition = " ".join(row["situation"].split())
        text = f"{reservation_summary(pattern)}（想定分岐: {condition}）"
        work_id, _ = _register_work(ws, text, ts, source="reservation", done=None, label=None,
                                    issue=None, intake="skipped", pattern=pattern,
                                    pattern_candidate_id=row["id"])
        row.update(status="registered", work_id=work_id)
    else:
        work_id = row["work_id"]
        text = (f"パターンの形態卒業: 仕事 {work_id} の返信パターンを statemachine-use の作成モードで "
                f"起草し、.statemachine/pattern-{work_id}/workflow.yaml に置く。試運転の結果を示し、"
                f"承認を得たら元のパターンの実行形態を {form} に切り替える提案を出す")
        done = "作成したステートマシン定義と試運転の結果を示し、元のパターンの実行形態が切り替わったことを示す"
        conversion_id, _ = _register_work(ws, text, ts, source="command", done=done, label=None,
                                          issue=None, intake=None, pattern_candidate_id=row["id"])
        row.update(status="approved", conversion_work_id=conversion_id)


def revise_pattern(folder: Path, state: dict, changes: dict, reason: str, ts: float) -> int:
    if not nonblank(reason):
        raise ValueError("--reason に空白以外の文字を指定してください")
    fields = {"target", "branches", "arrange", "form", "machine", "send_permission", "examples"}
    if not isinstance(changes, dict) or changes.keys() - fields:
        raise ValueError(f"改訂ファイルは次の項目を持つ JSON オブジェクトで指定してください: {', '.join(sorted(fields))}")
    current = state["pattern"]
    revised = {**current, **changes}
    if revised.get("form", "free") == "free":
        revised.pop("machine", None)
    errors = validate_pattern(revised)
    if errors:
        raise ValueError(" / ".join(errors))
    diff = {key: {"before": current.get(key), "after": revised.get(key)}
            for key in sorted(fields)
            if (key in current) != (key in revised) or current.get(key) != revised.get(key)}
    if not diff:
        raise ValueError("パターンに変更がありません")
    if state.get("reply_draft") or (state.get("reply_send") or {}).get("status") in (
            "sending", "queued", "unknown"):
        raise ValueError("下書きの確認または送信結果の照合が終わってから改訂してください")
    rows = list(json_lines(folder / "journal.jsonl"))
    results = list(replay_judgment_tests(folder, revised, rows,
                                       since_graduation=revised.get("delegation") == "auto"))
    revision = {"at": iso(ts), "reason": reason.strip(), "changes": diff,
                "judgment_total": len(results), "judgment_passed": sum(hit for _, hit in results),
                "judgment_failed_ids": [case["id"] for case, hit in results if not hit]}
    revised["revisions"] = [*(current.get("revisions") or []), revision]
    state["pattern"] = revised
    save_state(folder, state, metadata=folder)
    return len(revised["revisions"])


def rejudge_pattern(folder: Path, state: dict, a, ts: float) -> None:
    pattern = state["pattern"]
    revisions = pattern.get("revisions") or []
    rows = list(json_lines(folder / "journal.jsonl"))
    results = list(replay_judgment_tests(folder, pattern, rows,
                                       since_graduation=pattern.get("delegation") == "auto"))
    if a.case is None:
        if a.revision is not None or a.branch is not None or a.reason is not None:
            raise ValueError("--revision、--branch、--reason はケース ID と一緒に指定してください")
        failed = [case for case, hit in results if not hit]
        print(json.dumps({"revision": len(revisions), "total": len(results),
                          "passed": sum(hit for _, hit in results),
                          "failed": failed,
                          "pending": [case["id"] for case in failed
                                      if pattern.get("branches")
                                      and not forbidden_reply_elements(pattern, case["body"])]},
                         ensure_ascii=False, indent=2))
        return
    if not revisions:
        raise ValueError("再判定の記録にはパターンの改訂が必要です")
    if a.revision != len(revisions):
        raise ValueError("現在の改訂番号を --revision で指定してください")
    if not nonblank(a.reason):
        raise ValueError("--reason に手動で分岐を選んだ理由を指定してください")
    if a.branch is None:
        raise ValueError("--branch に分岐キーまたは空文字列（該当分岐なし）を指定してください")
    branch = a.branch or None
    if branch is not None and not has_reply_branch(pattern, branch):
        raise ValueError(f"未登録の分岐キーです: {branch}")
    case = next((case for case, _ in results if case["id"] == a.case), None)
    if case is None:
        raise ValueError(f"現在の判定期間にケースが見つかりません: {a.case}")
    result = judgment_test_result(pattern, branch, case["body"])
    history = revisions[-1].setdefault("rejudgments", {})
    previous = history.get(a.case, [])
    if isinstance(previous, dict):
        previous = [previous]
    history[a.case] = [*previous, {"at": iso(ts), "branch": branch, "result": result,
                                   "reason": a.reason.strip()}]
    save_state(folder, state, metadata=folder)
    print(f"{a.case}: 手動判定 {result}（期待値: {case['expected']}、通過率の集計対象外）")


def edit_registered_pattern(ws: Path, a) -> None:
    changes = None
    if a.operation == "revise":
        changes = read_proposal_sync_json(Path(a.reservation_file).resolve())
    with locked(ws):
        entry = load_index(ws)["works"].get(a.id)
        if entry is None:
            raise ValueError(f"仕事が見つかりません: {a.id}")
        folder = indexed_work_folder(ws, entry)
        if not folder.is_dir():
            raise ValueError(f"仕事のフォルダが見つかりません: {a.id}")
        with locked(folder):
            state = load_work_state(folder)
            if ((state or {}).get("pattern") or {}).get("status") != "registered":
                raise ValueError(f"登録済みパターンがありません: {a.id}")
            ts = now_ts()
            if a.operation == "revise":
                revision = revise_pattern(folder, state, changes, a.reason, ts)
                print(f"{a.id}: 改訂 {revision} を記録しました")
            else:
                rejudge_pattern(folder, state, a, ts)


def cmd_criteria(a) -> int:
    import criteria
    ws = Path(a.dir).resolve()
    if not a.dir.strip() or not is_workspace(ws):
        return usage_error(f"ワークスペースではありません: {ws}")
    try:
        if a.operation == "import":
            text = Path(a.file).read_text(encoding="utf-8")
            with locked(ws, name="criteria.lock"):
                ident = criteria.add(ws, text)
            print(f"{ident} 仮説として取り込みました。使うには goalie policy criteria approve {ident} で承認します")
            return EXIT_OK
        if a.operation in ("approve", "reject"):
            if not a.reason.strip():
                return usage_error("--reason に空白以外の文字を指定してください")
            status = "approved" if a.operation == "approve" else "retired"
            with locked(ws, name="criteria.lock"):
                criteria.decide(ws, a.id, status, a.reason.strip(), getpass.getuser(), iso(now_ts()))
            print(f"{a.id} {criteria.LABELS[status]}")
            if status == "approved" and criteria.read(criteria.card_path(ws, a.id))["visibility"] == "private":
                print(criteria.PRIVATE_NOTE)
            return EXIT_OK
        if a.operation == "candidates":
            if a.review:
                import judgment_review
                return judgment_review.inspect(ws, a.limit, a.json)
            return show_split_pairs(ws, a, criteria)
        if a.operation == "overrides":
            criteria.read(criteria.card_path(ws, a.id))
            entry = criteria.load_ledger(ws).get(a.id, {})
            misses = criteria.overrides(a.id, entry, sourced_work_judgments(ws))
            if a.json:
                print(json.dumps(misses, ensure_ascii=False, indent=2))
                return EXIT_OK
            for item in misses:
                private = "（非共有）" if item["visibility"] == "private" else ""
                print(f"[{item['work']} {item['id']}]{private} {one_line(item['text'])}")
                print(f"  推奨: {one_line(item['recommendation'])} / 人の判断: {one_line(item['decision'])}")
                print(f"  理由: {item['reason'] or '記録なし'}")
            print(f"出典を確認できた覆し: {len(misses)} 件")
            return EXIT_OK
        if a.operation == "show":
            path = criteria.card_path(ws, a.id)
            if not path.is_file():
                raise ValueError(f"判断基準がありません: {a.id}")
            print(path.read_text(encoding="utf-8"), end="")
            return EXIT_OK
        rows = criteria.rows(ws, collect_judgments(
            indexed_work_folder(ws, entry) for entry in load_index(ws)["works"].values()))
        if a.json:
            print(json.dumps(rows, ensure_ascii=False, indent=2))
            return EXIT_OK
        for row in rows:
            title = row["card"]["title"] if row["card"] else "（読めないカード）"
            private = row["card"] and row["card"]["visibility"] == "private"
            notes = [note for note in (row["note"], criteria.PRIVATE_NOTE if private else "") if note]
            print(f"{row['id']} {criteria.LABELS[row['status']]} {title}" + "".join(f"（{note}）" for note in notes))
        return EXIT_OK
    except (OSError, ValueError, RuntimeError) as e:
        print(f"policy criteria: {e}", file=sys.stderr)
        return 1


def show_split_pairs(ws: Path, a, criteria) -> int:
    judgments = comparable_judgments(ws)
    pairs = criteria.split_pairs(judgments, a.limit)
    if a.json:
        print(json.dumps(pairs, ensure_ascii=False, indent=2))
        return EXIT_OK
    for number, pair in enumerate(pairs, 1):
        private = "（非共有）" if pair["left"]["visibility"] == "private" else ""
        print(f"{number}. 類似度 {pair['score']:.2f}{private}")
        for row in (pair["left"], pair["right"]):
            print(f"   {one_line(row['decision'])} [{row['work']} {row['id']}] {one_line(row['text'])}")
            if a.explain:
                print(f"      内容: {row['detail'] or 'なし'}")
                print(f"      理由: {row['reason'] or 'なし'}")
    print(f"割れた組: {len(pairs)} 件（人の判断 {len(judgments)} 件から、上位 {a.limit} 件まで）")
    return EXIT_OK


def cmd_patterns(a) -> int:
    ws = Path(a.dir).resolve()
    if not a.dir.strip() or not is_workspace(ws):
        return usage_error(f"ワークスペースではありません: {ws}")
    deciding = a.operation in ("approve", "reject")
    if deciding and not a.reason.strip():
        return usage_error("--reason に空白以外の文字を指定してください")
    try:
        if a.operation in ("revise", "rejudge"):
            edit_registered_pattern(ws, a)
            return EXIT_OK
        # 候補の更新を直列化する。仕事の登録は別のワークスペースロックを使う。
        with locked(ws, name="pattern-candidates.lock") if deciding else contextlib.nullcontext():
            rows = load_pattern_candidates(ws)
            if a.operation == "list":
                selected = [row for row in rows if a.status == "all" or row["status"] == a.status]
                selected.sort(key=lambda row: (row["created_at"], row["id"]), reverse=True)
                if a.json:
                    print(json.dumps(selected, ensure_ascii=False, indent=2))
                else:
                    for row in selected:
                        print(pattern_candidate_line(row))
                return EXIT_OK
            row = next((row for row in rows if row["id"] == a.id), None)
            if row is None:
                raise ValueError(f"パターン候補 ID がありません: {a.id}")
            if a.operation == "show":
                if a.json:
                    print(json.dumps(row, ensure_ascii=False, indent=2))
                else:
                    show_pattern_candidate(row)
                return EXIT_OK
            if row["status"] != "pending":
                raise ValueError(f'{a.id} は {row["status"]} として記録済みです')
            ts = now_ts()
            decision = {"at": iso(ts), "by": getpass.getuser(), "reason": a.reason.strip()}
            if a.operation == "approve":
                approve_pattern_candidate(ws, row, ts, a.counterpart, a.form)
            else:
                row["status"] = "rejected"
            row["decision"] = decision
            save_pattern_candidates(ws, rows)
            print(f'{a.id} {row["status"]}')
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as e:
        print(f"{'work pattern' if a.operation in ('revise', 'rejudge') else 'proposal'}: {e}", file=sys.stderr)
        return 1
    return EXIT_OK


# ---------------------------------------------------------------- status


def cmd_review(a) -> int:
    d = Path(a.dir)
    ts = a.now if a.now is not None else now_ts()
    with locked(d):
        policy = load_policy(d)
        if not routines.enabled(policy):
            print("業務の見直しには policy.json の routines.skills_dirs の設定が必要です", file=sys.stderr)
            return EXIT_USAGE
        state = load_state(d)
        findings = routines.review_routines(d, state, policy, ts)["findings"]
        if any(f["action"] == "queued" for f in findings):
            save_state(d, state)
    applied, queued, needs_review = (
        sum(f["action"] == action for f in findings) for action in ("applied", "queued", "needs_review")
    )
    print(f"業務の見直し: 整理・安定 {applied} 件、改善の予定 {queued} 件、要見直し {needs_review} 件")
    return EXIT_OK


def cmd_status(a) -> int:
    d = Path(a.dir)
    if is_workspace(d):
        return workspace_status(d)
    state = load_state(d)
    nxt = state.get("next_wake")
    print(f"名前: {state.get('name')}")
    print(f"状態: {state.get('status')}")
    print(f"最後に起きた: {state.get('last_wake') or 'まだ'}")
    print(f"次に起きる: {iso(float(nxt)) if nxt is not None else '返事が来たとき'}")
    print(f"起きた回数: {wake_usage(state, load_policy(d), now_ts())}")
    print(f"届いている出来事: {len(sorted_files(d / 'inbox', '.json'))} 件")
    print(f"取りかかり中: {'はい' if state.get('inflight') or job_busy(d) else 'いいえ'}")
    pending = [x for x in state.get("approvals") or [] if x.get("status") == "pending"]
    print(f"承認待ち: {len(pending)} 件")
    for x in pending:
        print(f"  {x['id']} {x.get('summary', '')}（{x.get('created', '')}）")
    open_qs = [q for q in state.get("questions") or [] if not q.get("answer")]
    print(f"返事待ちの質問: {len(open_qs)} 件")
    for q in open_qs:
        print(f"  {q['id']} {q.get('question', '')}")
    for line in routines.status_lines(d, state, load_policy(d)):
        print(line)
    if state.get("held"):
        print(f"静かにする時間帯に溜めたコメント: {len(state['held'])} 件")
    return EXIT_OK


def print_hit_rate(label: str, total: int, hits: int) -> None:
    rate = hits / total if total else 0
    print(f"{label}: {total} 件、ヒット {hits} 件（{rate:.1%}）")


def load_policy_candidate(path: Path) -> dict:
    def reject_constant(_):
        raise ValueError("JSON の数値が不正です")

    def finite_float(raw):
        value = float(raw)
        if not math.isfinite(value):
            raise ValueError("JSON の数値が不正です")
        return value

    try:
        candidate = json.loads(path.read_text(encoding="utf-8-sig"), parse_constant=reject_constant,
                               parse_float=finite_float)
    except (OSError, ValueError):
        raise ValueError("候補ポリシーを JSON として読み込めません") from None
    if not isinstance(candidate, dict):
        raise ValueError("候補ポリシーは JSON オブジェクトで指定してください")
    for key, default in DEFAULT_POLICY.items():
        if key not in candidate:
            continue
        expected = (int, float) if key in ("approval_expire_days", "proactive_idle_min") else (type(default),)
        if type(candidate[key]) not in expected:
            raise ValueError(f"候補ポリシーの {key} が不正です")
    policy = {**DEFAULT_POLICY, **candidate}
    actions = policy["actions"]
    if any(level not in LEVELS for level in actions.values()):
        raise ValueError("候補ポリシーの actions が不正です")
    for name, spec in policy["commands"].items():
        if not nonblank(name) or not isinstance(spec, dict) or spec.get("level", "ask") not in LEVELS:
            raise ValueError("候補ポリシーのコマンド定義が不正です")
        argv = spec.get("run")
        if (not isinstance(argv, list) or not argv or not nonblank(argv[0])
                or not all(isinstance(arg, str) for arg in argv)):
            raise ValueError("候補ポリシーのコマンド定義の run が不正です")
    channels = policy["approvals"].get("reply_auto_send_channels")
    if not isinstance(channels, list) or not all(nonblank(channel) for channel in channels):
        raise ValueError("候補ポリシーの approvals.reply_auto_send_channels が不正です")
    return policy


def cmd_policy_simulate(a) -> int:
    d = Path(a.dir).resolve()
    try:
        candidate = load_policy_candidate(Path(a.candidate))
    except ValueError as e:
        return usage_error(str(e))
    if not d.is_dir():
        return usage_error("ハブまたは目標のフォルダを指定してください")

    counts = Counter()
    examples = {}
    reply_counts = Counter()
    folders = [d]
    try:
        current = load_policy(d)
        if is_workspace(d):
            folders.extend(indexed_work_folder(d, entry) for entry in load_index(d)["works"].values())
        for folder in folders:
            # スナップショットをそのまま読み、状態の再構築やロック取得は行わない。
            state = read_json(folder / "state.json", {})
            rows = list(state.get("approvals") or [])
            for row in json_lines(folder / "journal.jsonl"):
                if row.get("kind") == "approval":
                    rows.append(row)
                elif row.get("kind") == "reply" and nonblank(row.get("channel")):
                    # ポリシー外で確認に回した返信に経路が残る。送信済み行には経路が無く、
                    # 経路付きの行には返信 ID が無いため、遷移の件数だけを集計する。
                    channel = row["channel"]
                    reply_counts[reply_channel_allowed(current, channel),
                                 reply_channel_allowed(candidate, channel)] += 1
            for row in rows:
                action = row.get("action")
                prop = row.get("proposal")
                prop = prop if isinstance(prop, dict) else {}
                if not nonblank(action) or (action == "run" and not nonblank(prop.get("name"))):
                    counts["評価不能"] += 1
                    continue
                before, after = level_of(current, action, prop), level_of(candidate, action, prop)
                if before == after:
                    counts["変化なし"] += 1
                    continue
                transition = f"{before}→{after}"
                counts[transition] += 1
                sample = examples.setdefault(transition, [])
                if len(sample) < 5 and nonblank(row.get("id")):
                    sample.append((row["id"], prop["name"] if action == "run" else action))
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        return usage_error("現行ポリシーまたは履歴を読み取れません")

    def summary(route, subject, subject_detail, evaluated, changed):
        # 評価した記録が無い経路は「影響なし」と読めないよう未確認と出し、
        # 差の有無は評価した件数と比べた対象（承認区分・送信可否）の範囲に絞って言う。
        if not evaluated:
            return f"{route}: 未確認（評価した記録が0件）"
        if not changed:
            return f"{route}: 評価した{evaluated}件で{subject}{subject_detail}の差なし"
        return f"{route}: 評価した{evaluated}件中 {subject}の判定差あり {changed} 件"

    # 評価不能は評価した件数に含めない。
    approval_unchanged = counts["変化なし"]
    approval_changed = sum(counts[transition] for transition in examples)
    approval_evaluated = approval_unchanged + approval_changed
    print(summary("承認経路", "承認区分", "（auto / ask / deny）", approval_evaluated, approval_changed))
    if approval_changed:
        for transition in sorted(examples):
            print(f"{transition}: {counts[transition]} 件")
            for ident, name in examples[transition]:
                print(f"  {json.dumps(ident, ensure_ascii=False)} {json.dumps(name, ensure_ascii=False)}")
        print(f"変化なし: {approval_unchanged} 件（評価した{approval_evaluated}件中）")
    print(f"評価不能: {counts['評価不能']} 件（評価した件数に含めない）")

    reply_unchanged = reply_counts[False, False] + reply_counts[True, True]
    reply_changed = reply_counts[False, True] + reply_counts[True, False]
    reply_evaluated = reply_unchanged + reply_changed
    print(summary("返信経路", "送信可否", "", reply_evaluated, reply_changed))
    if reply_changed:
        for before, after in ((False, True), (True, False)):
            old, new = ("許可" if allowed else "不許可" for allowed in (before, after))
            print(f"返信経路 {old}→{new}: {reply_counts[before, after]} 件")
        print(f"返信経路 変化なし: {reply_unchanged} 件（評価した{reply_evaluated}件中）")
    return EXIT_OK


def cmd_approval_report(a) -> int:
    d = Path(a.dir)
    state = load_state(d)
    approvals = [entry for entry in state["approvals"]
                 if entry.get("decided_by") and entry["decided_by"] != "policy"
                 and entry.get("status") in ("approved", "running", "done", "failed", "rejected")]
    questions = [q for q in state["questions"] if q.get("recommendation") and "answer" in q
                 and q.get("answered_by") != "goalie-auto"]
    journal = d / "journal.jsonl"
    auto_follows = overrides = 0
    replies = []
    for row in json_lines(journal):
        if row.get("kind") == "question":
            auto_follows += row.get("result") == "auto-follow"
            overrides += row.get("result") == "override"
        elif row.get("kind") == "reply":
            replies.append(row)
    if not approvals and not questions and not auto_follows and not overrides and not replies:
        print("まだ承認・回答の記録がありません")
        return EXIT_OK

    by_action = {}
    approval_hits = question_hits = 0
    misses = []
    for entry in approvals:
        approved = entry["status"] != "rejected"
        hit = entry.get("recommendation_hit", approved)
        approval_hits += hit
        totals = by_action.setdefault(entry.get("action") or "不明", [0, 0])
        totals[0] += 1
        totals[1] += hit
        if not hit:
            summary = entry.get("summary", "")
            recommendation = entry.get("recommendation") or summary or "実行する"
            decision = "承認" if approved else "却下"
            if entry.get("note"):
                decision += f"（{entry['note']}）"
            misses.append((entry["id"], summary, recommendation, decision,
                           entry["decided_by"], entry.get("decided_at")))
    for q in questions:
        hit = q.get("recommendation_hit", answer_matches(q["answer"], q["recommendation"]))
        question_hits += hit
        if not hit:
            misses.append((q["id"], q["question"], q["recommendation"], q["answer"],
                           q.get("answered_by"), q.get("answered_at")))

    print_hit_rate("承認", len(approvals), approval_hits)
    print_hit_rate("質問", len(questions), question_hits)
    if by_action:
        print("作用ごとの承認ヒット率")
        for action, totals in sorted(by_action.items()):
            print_hit_rate(f"  {action}", *totals)
    print("外れた決定")
    for ident, summary, recommendation, decision, author, at in misses:
        print(f"  {ident} {summary} / 推奨: {recommendation} / 決定: {decision}"
              f" / 決定者: {author or '不明'} / 決定日時: {at or '不明'}")
    if not misses:
        print("  なし")
    if auto_follows or overrides:
        print(f"自動追従: {auto_follows} 件（うち覆し {overrides} 件）")
    if replies:
        print_hit_rate("返信予約", *reply_hit_counts(replies))
        blocked = [row for row in replies if row.get("policy_blocked")]
        if blocked:
            print(f"承認ポリシー外のため確認に回した返信: {len(blocked)} 件")
            for row in blocked:
                print(f"  branch: {row['branch']} / 経路: {row['channel'] or '未指定'}")
        mismatched = [row for row in replies if row.get("hash_mismatch")]
        if mismatched:
            print(f"文案ハッシュ不一致のため確認に回した返信: {len(mismatched)} 件")
            for row in mismatched:
                print(f"  branch: {row['branch']}")
        pattern = state.get("pattern")
        # 卒業済みパターンは降格判定と同じ卒業後の窓で表示し、レポートと判定を一致させる。
        graduated = bool(pattern) and pattern.get("delegation") == "auto"
        results = list(replay_judgment_tests(d, pattern or {}, list(json_lines(journal)),
                                             since_graduation=graduated))
        failed = [case for case, hit in results if not hit]
        print_hit_rate("判定テスト", len(results), len(results) - len(failed))
        if failed:
            print("不合格の判定テスト")
            for case in failed:
                print(f"  {case['id']} / branch: {case['branch']} / expected: {case['expected']}"
                      f" / source: {case['source']}")
        if pattern:
            if pattern.get("send_permission") == "auto":
                stage = "自動送信（登録時の指定）"
            elif pattern.get("delegation") == "auto":
                stage = "自動送信（卒業）"
            else:
                stage = "確認あり"
            if can_auto_send(pattern) and not reply_channel_allowed(
                    load_policy(d), (pattern.get("target") or {}).get("channel")):
                stage = f"確認あり（経路が承認ポリシー外、パターンは{stage}）"
            print(f"  現在の段階: {stage}")
    return EXIT_OK


# ---------------------------------------------------------------- main


def cmd_prune(a) -> int:
    import retention

    return retention.main(a, locked)


def build_parser() -> argparse.ArgumentParser:
    """コマンドごとの引数。名前は利用者が打つとおり（「goal init」）で、振り分けは domain_cli が行う。"""
    parser = argparse.ArgumentParser(prog="goalie", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("vault", help="Vault の運用ノートとハブの台帳をつなぐ（Vault に書くのはこの段だけ）")
    p.add_argument("phase", choices=("import", "export", "setup", "sync", "today", "today-sync"),
                   help="setup/sync: 設定・同期 / import/export: 分割同期 / today: 表示 / today-sync: 今日の同期")
    p.add_argument("--dir", required=True, help="ハブのフォルダ")
    p.add_argument("--settle-sec", type=int, help="保存直後のノートを読まない秒数（既定は obsidian.json）")
    p.add_argument("--vault", help="設定する Vault のフォルダ（setup で必須）")
    p.set_defaults(func=cmd_vault)

    p = sub.add_parser("run", help="毎分の段を固定の順で呼ぶ（vault import → derivatives → proposal → work cycle → 受け箱の保守（system targets sync・system jobs export・notify-stuck）→ vault export → vault today-sync）")
    p.add_argument("--dir", required=True, help="ハブのフォルダ")
    p.add_argument("--outbox", help="同期 outbox（結果・提案・滞留の通知の書き出し先）")
    p.add_argument("--proposal-inbox", help="Teams の採否 JSON が届く同期フォルダ")
    p.add_argument("--ledger", help="Teams ブリッジの提出台帳（結果の回収に使う）")
    p.add_argument("--artifact-root", help="同期 outbox へ運ぶ成果物のルートフォルダ")
    p.add_argument("--stuck-threshold-sec", type=float, help="滞留とみなす秒数（既定 3600）")
    p.add_argument("--settle-sec", type=int, help="保存直後のノートを読まない秒数（既定は obsidian.json）")
    p.add_argument("--show", action="store_true", help="段ごとの状態・最後の成功・次回の予定を表示する（何も動かさない）")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("batch", help="バッチの段（印付け・harvest など）の番を決め、1 件だけ動かす（agent-batch が毎分呼ぶ）")
    p.add_argument("--dir", required=True, help="ハブのフォルダ")
    p.set_defaults(func=cmd_batch)

    doctor = sub.add_parser("system doctor", help="パーソナルエージェントのローカル設定を一括診断する")
    doctor.add_argument("--dir", required=True, help="ハブのフォルダ")
    for option, text in (("dag", "Dagu に登録した agent-cycle の YAML"), ("sync-dir", "同期フォルダ"),
                         ("artifact-dir", "成果物のフォルダ"), ("prompt", "Copilot の自動実行のプロンプト")):
        doctor.add_argument(f"--{option}", help=f"{text}（既定はウィザードの記録）")
    doctor.add_argument("--stay", type=int, help="Copilot プロンプトの待機時間（分。既定はウィザードの記録）")
    diagnosis = doctor.add_mutually_exclusive_group()
    diagnosis.add_argument("--posts", action="store_true",
                           help="投稿だけを診断する。集約を直接読み、台帳・キャッシュ・振り分け待ちとの違いを件数で表示する")
    diagnosis.add_argument("--trace-test-event", nargs="?", const="setup-wizard-test", metavar="REQUEST_ID",
                        help="テストイベントが同期 inbox から outbox までどこで止まったかを追う（既定 setup-wizard-test）")

    e2e = sub.add_parser("system e2e", help="合成データで依頼・投稿の振り分け・今日のカード・提案の方向性・集約マークダウンの読み取りを確認する")
    e2e.add_argument("--dir", help="ハブのフォルダ（ウィザードのツールパスを参照する場合）")
    e2e.add_argument("--change-watch", help="change-watch の実行ファイル、.pyz または .py")
    e2e.add_argument("--bridge", help="teams_bridge.py のパス")

    drift = sub.add_parser("system drift", help="ウィザード生成物と現在の設定ファイルの差分を表示する（読み取りのみ）")
    drift.add_argument("--dir", required=True, help="ハブのフォルダ")
    drift.add_argument("--dag", help="Dagu に登録した agent-cycle の YAML（既定はウィザードの出力先）")
    drift.add_argument("--stay", type=int, help="Copilot プロンプトの待機時間（分。既定はウィザードの記録）")
    drift.add_argument("--max-lines", type=int, default=40, help="ファイルごとの差分の表示行数（0 で差分を省略）")

    backup = sub.add_parser("system backup", help="設定一式を zip に控える（秘密情報と待ち行列は含めない）")
    backup.add_argument("--dir", required=True, help="ハブのフォルダ")
    backup.add_argument("--output", help="出力する zip（既定は <ルート>/backups/personal-agent-settings-<日時>.zip）")

    prune = sub.add_parser("system prune", help="保持日数を過ぎた記録を片付ける（既定は調べるだけ）")
    prune.add_argument("--dir", required=True, help="ハブまたは目標のフォルダ")
    prune.add_argument("--days", type=int, help="保持日数（既定は goalie.json の retention.days、無ければ 90）")
    prune.add_argument("--apply", action="store_true", help="実際に消す")
    prune.set_defaults(func=cmd_prune)

    restore = sub.add_parser("system restore", help="backup の zip から設定一式を復元する")
    restore.add_argument("--dir", required=True, help="復元先のハブのフォルダ")
    restore.add_argument("--input", required=True, help="backup で作った zip")
    restore.add_argument("--overwrite", action="store_true", help="内容の違う既存ファイルを確認せずに退避して上書きする")
    restore.add_argument("--dry-run", action="store_true", help="書き戻す予定だけを表示する")

    for operation, description in (
        ("add", "仕事を登録する"), ("list", "仕事を一覧にする"),
        ("bind", "仕事に issue を結び付ける"), ("archive", "完了した仕事を保管する"),
        ("resolve-send", "結果不明の返信送信を照合する"),
        ("check", "受け入れチェックの判定を記録する"),
    ):
        p = sub.add_parser(f"work {operation}", help=description)
        p.add_argument("--dir", required=True, help="ワークスペースのフォルダ")
        p.set_defaults(func=cmd_work, operation=operation)
        if operation in ("bind", "archive", "resolve-send", "check"):
            p.add_argument("--id", required=True, help="仕事 ID")
        if operation == "check":
            p.add_argument("check_id", metavar="確認ID", help="確認項目 ID")
            p.add_argument("--result", required=True, choices=("pass", "fail", "na"), help="判定")
            p.add_argument("--note", help="判定の補足")
        if operation == "resolve-send":
            p.add_argument("--result", required=True, choices=("sent", "not-sent"),
                           help="照合の結果（sent: 届いていた / not-sent: 届いていなかった）")
        if operation in ("add", "bind"):
            p.add_argument("--issue", required=operation == "bind", help="GitLab issue の JSON または URL")
        if operation == "add":
            p.add_argument("text", nargs="?", help="一行の依頼")
            p.add_argument("--reservation-file", help="返信予約の JSON ファイル")
            p.add_argument("--done", help="完了の条件")
            p.add_argument("--check", action="append", help="受け入れチェックの確認項目（繰り返し指定可）")
            p.add_argument("--label", help="仕事のラベル")
            p.add_argument("--source", default="command", help="仕事の発生源")
            intake = p.add_mutually_exclusive_group()
            intake.add_argument("--intake", dest="intake", action="store_const", const="pending",
                                help="受け付け確認を行う")
            intake.add_argument("--no-intake", dest="intake", action="store_const", const="skipped",
                                help="受け付け確認を省く")

    p = sub.add_parser("goal init", help="目標のフォルダを作る")
    p.add_argument("--dir", required=True, help="目標のフォルダ")
    p.add_argument("--name", help="名前（ハブの issue で【名前】と呼ぶ。既定はフォルダ名）")
    p.add_argument("--workspace", action="store_true", help="ワークスペースを作る")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("posts event", help="出来事を inbox に置く")
    p.add_argument("--dir", help="目標またはワークスペースのフォルダ")
    p.add_argument("--workspace", help="仕事への配送先のワークスペース")
    p.add_argument("--work", help="--text / --file で直接届ける仕事の ID")
    p.add_argument("--root", help="目標のフォルダを並べた親フォルダ（--change で【名前】から探す）")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--change", help="issue のコメントの変化（JSON）")
    g.add_argument("--text", help="出来事の本文")
    g.add_argument("--file", help="出来事の本文のファイル（UTF-8）")
    p.add_argument("--source", default="manual", help="出来事の出どころ（--text / --file のとき）")
    p.set_defaults(func=cmd_event)

    for name, func, help_text in (
        ("work cycle", cmd_cycle, "ワークスペースの仕事を巡回する"),
        ("goal tick", cmd_tick, "起こすかを決め、起こすなら依頼文を書く"),
        ("goal act", cmd_act, "outbox の提案を片付け、承認されたものを実行する"),
        ("goal review", cmd_review, "業務の実行記録を見直す"),
        ("posts harvest", cmd_harvest, "許可されたソースから候補を集める"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--dir", required=True,
                       help="ワークスペースのフォルダ" if name == "work cycle" else "目標のフォルダ")
        p.add_argument("--now", type=float, help=argparse.SUPPRESS)
        p.set_defaults(func=func)

    p = sub.add_parser("policy hook", help="Copilot の全イベントを処理（権限・作法）")
    p.add_argument("--dir", help="目標またはワークスペースのフォルダ（既定はフックの cwd から探す）")
    p.add_argument("--event", choices=COPILOT_HOOK_EVENTS, default="preToolUse",
                   help="処理するイベント（既定 preToolUse）")
    p.add_argument("--state", help="goalie の作法フックの状態フォルダ")
    p.set_defaults(func=cmd_hook)

    p = sub.add_parser("policy ack", help="作法を省く理由を記録する")
    p.add_argument("kind", metavar="種類", help="省く作法の種類（knowledge-skip など）")
    p.add_argument("--reason", required=True, help="省く理由")
    p.set_defaults(func=cmd_policy_ack)

    p = sub.add_parser("system hooks", help="フックの設定を置く")
    p.add_argument("--dir", required=True, help="目標またはワークスペースのフォルダ（.github/hooks/ に置く）")
    p.add_argument("--python", help="フックを動かす Python（既定はこのコマンドを動かした Python）")
    p.add_argument("--state", help="作法フックの状態フォルダ（既定は profile.json のある既定の状態フォルダ）")
    p.set_defaults(func=cmd_hooks)

    p = sub.add_parser("goal show", help="目標またはワークスペースのいまの状態を出す")
    p.add_argument("--dir", required=True, help="目標のフォルダまたはワークスペース")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("policy report", help="人の承認・回答と推奨を照らし合わせる")
    p.add_argument("--dir", required=True, help="目標のフォルダ")
    p.set_defaults(func=cmd_approval_report)

    # 提案（Discovery）
    for operation in ("list", "show", "approve", "reject"):
        p = sub.add_parser(f"proposal {operation}")
        p.add_argument("--dir", required=True, help="目標のフォルダ")
        if operation != "list":
            p.add_argument("id", metavar="ID", help="提案 ID")
        if operation in ("list", "show"):
            p.add_argument("--json", action="store_true", help="JSON で表示")
        else:
            p.add_argument("--reason", required=True, help="判断の理由")
        if operation == "list":
            p.add_argument("--status", choices=(*PROPOSAL_STATUSES, "all"), default="pending",
                           help="表示する状態（既定 pending）")
        p.set_defaults(func=cmd_proposals, operation=operation)
    for operation, option in (("export", "--outbox"), ("import-decisions", "--inbox")):
        p = sub.add_parser(f"proposal {operation}")
        p.add_argument("--dir", required=True, help="目標またはワークスペースのフォルダ")
        if operation == "import-decisions":
            p.add_argument("--source", choices=("teams", "obsidian"), default="teams",
                           help="採否の出どころ（既定 teams）")
        p.add_argument(option, required=True, help="同期フォルダ")
        p.set_defaults(func=cmd_proposals, operation=operation)
    p = sub.add_parser("policy simulate", help="現行と候補の判定を読み取り専用で比較する")
    p.add_argument("--dir", required=True, help="ハブまたは目標のフォルダ")
    p.add_argument("--candidate", required=True, help="候補ポリシーの JSON ファイル")
    p.set_defaults(func=cmd_policy_simulate)
    for operation, text in (("import", "判断基準のファイルを仮説として取り込む"), ("list", "判断基準の一覧"),
                            ("show", "判断基準の全文"), ("approve", "いまの内容で使う"), ("reject", "使わない"),
                            ("overrides", "この基準に従った推奨を人が覆した例（読み取り専用）"),
                            ("candidates", "似た状況で判断が割れた組（読み取り専用）")):
        p = sub.add_parser(f"policy criteria {operation}", help=text)
        p.add_argument("--dir", required=True, help="ワークスペースのフォルダ")
        if operation == "import":
            p.add_argument("file", help="判断基準の Markdown ファイル")
        if operation in ("show", "approve", "reject", "overrides"):
            p.add_argument("id", metavar="ID", help="判断基準の ID")
        if operation in ("approve", "reject"):
            p.add_argument("--reason", required=True, help="判断の理由")
        if operation in ("list", "candidates", "overrides"):
            p.add_argument("--json", action="store_true", help="JSON で表示")
        if operation == "candidates":
            p.add_argument("--review", action="store_true", help="繰り返しや訂正も含め、聞き取りの優先順に見る")
            p.add_argument("--explain", action="store_true", help="内容と理由も出す")
            p.add_argument("--limit", type=int, choices=range(1, 101), default=20, metavar="件数", help="1〜100（既定 20）")
        p.set_defaults(func=cmd_criteria, operation=operation)
    # パターン候補の採否と、登録済みパターンの改訂・再判定
    for operation in ("list", "show", "approve", "reject"):
        p = sub.add_parser(f"proposal {operation} --kind pattern")
        p.add_argument("--dir", required=True, help="ワークスペースのフォルダ")
        if operation != "list":
            p.add_argument("id", metavar="ID", help="パターン候補 ID")
        if operation in ("list", "show"):
            p.add_argument("--json", action="store_true", help="JSON で表示")
        else:
            p.add_argument("--reason", required=True, help="判断の理由")
        if operation == "list":
            p.add_argument("--status", choices=(*PROPOSAL_STATUSES, "registered", "all"), default="pending",
                           help="表示する状態（既定 pending）")
        if operation == "approve":
            p.add_argument("--counterpart", help="返信予約の相手")
            p.add_argument("--form", choices=("state-machine", "hybrid"), default="state-machine",
                           help="形態卒業の変換先")
        p.set_defaults(func=cmd_patterns, operation=operation)
    for operation in ("revise", "rejudge"):
        p = sub.add_parser(f"work pattern {operation}")
        p.add_argument("--dir", required=True, help="ワークスペースのフォルダ")
        p.add_argument("id", metavar="ID", help="仕事 ID")
        if operation == "revise":
            p.add_argument("--reservation-file", required=True, help="改訂する項目を含む JSON ファイル")
            p.add_argument("--reason", required=True, help="改訂の理由")
        else:
            p.add_argument("case", nargs="?", metavar="テストID", help="再判定する判定テスト ID")
            p.add_argument("--revision", type=int, help="再判定するパターンの改訂番号")
            p.add_argument("--branch", help="手動で選んだ分岐キー（該当なしは空文字列）")
            p.add_argument("--reason", help="手動で分岐を選んだ理由")
        p.set_defaults(func=cmd_patterns, operation=operation)
    return parser


def console_encoding(stream, windows: bool = os.name == "nt", codepage=None) -> str:
    """標準出力・標準エラーの文字コード。既定は UTF-8（パイプやファイルへ書く JSON と同じ）。

    Windows のコンソールに直接書くときは、Python がコンソール API で書くので UTF-8 のままで化けない。
    旧来の出力（PYTHONLEGACYWINDOWSSTDIO）だけはバイト列がそのまま端末へ届くため、端末のコードページ
    （日本語環境の cp932）に合わせる。表せない文字は ? に置き換えて落とさない。
    """
    if not windows:
        return "utf-8"
    try:
        if not stream.isatty() or type(stream.buffer.raw).__name__ == "_WindowsConsoleIO":
            return "utf-8"
        if codepage is None:
            import ctypes

            codepage = ctypes.windll.kernel32.GetConsoleOutputCP
        page = codepage()
        if not page:
            return "utf-8"
        return codecs.lookup(f"cp{page}").name
    except (AttributeError, ValueError, OSError, LookupError):
        return "utf-8"


def main(argv: "list[str] | None" = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding=console_encoding(stream), errors="replace")
    argv = sys.argv[1:] if argv is None else argv
    try:
        return _route(argv)
    except layout.Migrating as error:
        # .goalie の置き場所の移行中。どちらの場所にも書かず、次の回に回す（終了コード 3 = 再試行）。
        print(f"goalie: {error}", file=sys.stderr)
        return 3


def _route(argv) -> int:
    import domain_cli

    if not argv or argv in (["--help"], ["-h"]):
        return domain_cli.help_main()
    if argv[0] in {"posts", "knowledge", "proposal", "goal", "system", "work", "policy"}:
        return domain_cli.main(argv, _dispatch)
    if argv[0] == "request":
        import request_ops

        return request_ops.main(argv[1:])
    if argv[0] == "job":
        import runner

        return runner.main(argv[1:], prog="goalie job")
    if argv[0] in {"run", "batch", "vault"}:
        return _dispatch(argv[0], argv[1:])
    return domain_cli.fail("", f"知らないコマンドです: {argv[0]}")


def _dispatch(command, argv):
    """選ばれたコマンド（「goal init」など）の引数を読んで実行する。"""
    parser = build_parser()
    commands = next(action for action in parser._actions if isinstance(action, argparse._SubParsersAction))
    # 余分な引数のエラーでも、全コマンドの一覧ではなくそのコマンドの使い方を出す。
    parser.error = commands.choices[command].error
    args = parser.parse_args([command, *argv])
    if args.command in PERSONAL_OPS:
        import personal_ops

        args.goalie = Path(__file__).resolve()
        return getattr(personal_ops, PERSONAL_OPS[args.command])(args)
    if args.command == "posts event" and args.change is not None and not (args.dir or args.root or args.workspace):
        print("--change では --dir、--root、--workspace のいずれかを指定してください", file=sys.stderr)
        return EXIT_USAGE
    try:
        return args.func(args)
    except discovery.WorkDirMigrationError as e:
        print(e, file=sys.stderr)
        return EXIT_USAGE
    except Busy:
        print("ほかの処理が state.json を使っています。少し待ってやり直してください", file=sys.stderr)
        return EXIT_BUSY


if __name__ == "__main__":
    sys.exit(main())
