"""作業中に止めた操作の承認待ち（通知・承認・再開）。フックの「補助」（policy.json の tools.mode: assist）が使う。

補助のフックは、名前の分からないツールや普通の作業は通し、次だけを扱う。
- 許可外への git push・広い範囲の削除・「毎回確認」に選んだツール: 依頼を承認待ちにして止める
- 設定・承認の記録・受け箱の直接変更、人が行うコマンド: 止めて知らせる（承認の対象にしない）

承認待ちの依頼は受け箱の running / dispatched に置いたまま、期限切れの対象から外す。途中の変更が作業フォルダに
残っていなければ（ハブ、または変更をすべてコミット済みの Git フォルダ）フォルダを空け、次の依頼を先に進める。
残っているときと削除の承認では、混ざらないようフォルダをふさいだまま待つ。人が選ぶと、同じ依頼を pending に戻して続きから渡す。
許可は、止めたときと同じ依頼・同じ作業場所・同じ内容の操作 1 回だけに効く。

同じ OS ユーザーで動く LLM と人は完全には見分けられない。これは事故を止める仕組みで、悪意への防壁ではない。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import discipline
import runner

LEDGER = "action-approvals.json"
HISTORY = "action-approvals-history.jsonl"
LOCK = ".action-approvals.lock"
DETAIL_LIMIT = 2000      # 全文を見せられない操作は、承認の対象にしない
NOTICE_KEEP = 20         # 止めた操作の知らせを残す件数
CLOSED_KEEP = 50         # 済んだ承認を台帳に残す件数（経緯は HISTORY に残る）
GRACE_SEC = 10           # 同じ呼び出しにフックが 2 回動いても、1 回分の許可で通す秒数
ALWAYS_DAYS = 90         # always 許可の寿命（設定項目は持たない）
WAIT_DAYS = 14           # 承認待ちのまま選べる日数
DECISIONS = ("once", "always", "reject")
CHOICES = {"once": "1 回だけ許可して再開する", "reject": "却下して依頼を終える"}
ALWAYS = {"push": "この作業場所では、この送信先を90日間確認せずに許可して再開する",
          "tool": "この作業場所では、このツールを90日間確認せずに許可して再開する"}
STOPPED = ("この依頼は承認待ちです。別の方法で同じ操作をせず、報告も書かずに、このセッションを終えてください。"
           "承認されると、goalie が続きから再開します。")
BEGIN, END = "<!-- goalie-resume -->", "<!-- /goalie-resume -->"
RESUME = re.compile(re.escape(BEGIN) + r".*?" + re.escape(END) + r"\n*", re.S)


def assist(policy: dict) -> bool:
    return (policy.get("tools") or {}).get("mode") == "assist"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _stamp(value: str) -> datetime:
    stamp = datetime.fromisoformat(value)
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def _until(days: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat(timespec="seconds")


def _always_ok(entry: dict, cwd=None) -> bool:
    """期限内で、作業場所が合う always だけを有効とする。cwd の無い旧形式はどの場所でも有効。"""
    expires = entry.get("expires_at")
    if expires and _stamp(expires) <= datetime.now(timezone.utc):
        return False
    recorded = entry.get("cwd")
    return cwd is None or not recorded or runner.norm(recorded) == runner.norm(cwd)


def _same_grant(entry: dict, kind: str, value: str, cwd: str) -> bool:
    if entry.get("kind") != kind or entry.get("value") != value:
        return False
    left, right = entry.get("cwd") or "", cwd or ""
    if not left or not right:
        return left == right
    return runner.norm(left) == runner.norm(right)


def live_always(box: Path) -> list[dict]:
    if not (Path(box) / LEDGER).exists():
        return []
    return [entry for entry in load(box)["always"] if _always_ok(entry)]


def _overdue(row: dict) -> bool:
    return datetime.now(timezone.utc) - _stamp(row["at"]) >= timedelta(days=WAIT_DAYS)


# ---------------------------------------------------------------- 台帳

def load(box: Path) -> dict:
    """読めないときは例外にする（許可の記録を空とみなして上書きしない）。"""
    path = Path(box) / LEDGER
    if path.is_symlink():
        raise ValueError(f"承認待ちの台帳にリンクは使えません: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        data = {}
    if not isinstance(data, dict) or any(not isinstance(data.get(key, kind()), kind)
                                         for key, kind in (("rows", dict), ("always", list), ("sessions", dict))):
        raise ValueError(f"承認待ちの台帳の形が違います: {path}")
    return {"version": 1, "rows": data.get("rows", {}), "always": data.get("always", []),
            "sessions": data.get("sessions", {})}


def _save(box: Path, data: dict) -> None:
    closed = [row for row in data["rows"].values() if row.get("closed_at")]
    for row in sorted(closed, key=lambda r: r["closed_at"])[:-CLOSED_KEEP]:
        del data["rows"][row["id"]]
    notices = [row for row in data["rows"].values() if row["status"] == "notice"]
    for row in sorted(notices, key=lambda r: r["at"])[:-NOTICE_KEEP]:
        del data["rows"][row["id"]]
    runner.write_export_json(Path(box) / LEDGER, data)


def _locked(box: Path):
    return runner.result_export_lock(Path(box) / LOCK, blocking=True)


def _history(box: Path, row: dict, event: str) -> None:
    with (Path(box) / HISTORY).open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"at": _now(), "event": event, "id": row["id"], "job_id": row.get("job_id"),
                                 "title": row["title"], "detail": row["detail"], "cwd": row["cwd"]},
                                ensure_ascii=False) + "\n")


def waiting(box: Path) -> list[dict]:
    """人の選択を待っている承認（古い順）。"""
    if not (Path(box) / LEDGER).exists():
        return []
    return sorted((row for row in load(box)["rows"].values() if row["status"] == "waiting"), key=lambda r: r["at"])


def notices(box: Path) -> list[dict]:
    if not (Path(box) / LEDGER).exists():
        return []
    return sorted((row for row in load(box)["rows"].values() if row["status"] == "notice"), key=lambda r: r["at"])


def held_jobs(box: Path) -> set[str]:
    """承認か再開を待っていて、期限切れや再取得の対象にしない依頼。"""
    try:
        if not (Path(box) / LEDGER).exists():
            return set()
        return {row["job_id"] for row in load(box)["rows"].values()
                if row.get("job_id") and row["status"] in ("waiting", "decided")}
    except (OSError, ValueError):
        return set()


def released_jobs(box: Path) -> set[str]:
    """承認を待つ間、作業フォルダを空けている依頼。"""
    try:
        if not (Path(box) / LEDGER).exists():
            return set()
        return {row["job_id"] for row in load(box)["rows"].values()
                if row.get("job_id") and row["status"] in ("waiting", "decided") and row.get("released")}
    except (OSError, ValueError):
        return set()


def _git(cwd: Path, *args: str) -> "str | None":
    try:
        done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=10, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


# ---------------------------------------------------------------- 操作の見分け

WRITERS = re.compile(
    r">|<<|(?:^|[\s;|&({\"'])(?:set-content|sc|add-content|ac|clear-content|clc|out-file|tee|tee-object|copy|cp|copy-item|cpi"
    r"|move|mv|move-item|mi|ren|rename-item|rni|del|erase|rm|rd|rmdir|remove-item|ri|new-item|ni|touch|truncate|ln|mklink"
    r"|chmod|icacls|robocopy|xcopy|rsync|sed\s+-i\S*|perl\s+-\w*i\S*|git\s+(?:checkout|restore|reset|clean|rm|mv|apply))(?=[\s\"']|$)"
    r"|(?:python[0-9.]*|py|node|perl|ruby)(?:\.exe)?[\"']?\s+-(?:c|e)\b|\[(?:system\.)?io\.file\]", re.I)
HARMLESS_REDIRECT = re.compile(r"[0-9*&]?>>?\s*(?:&[0-9]|\$null\b|/dev/null\b|nul\b)", re.I)
REMOVERS = {"rm", "remove-item", "ri", "rmdir", "rd", "del", "erase"}
RUNNER_VERBS = {"next", "done", "dispatched", "finish", "start", "report", "step"}
# エージェントが使ってよい goalie のコマンド（受け箱とのやりとりと、見るだけのもの）。
AGENT_COMMANDS = (("job",), ("policy", "ack"), ("policy", "criteria", "list"), ("policy", "criteria", "show"),
                  ("system", "jobs", "show"), ("system", "targets", "list"), ("system", "doctor"), ("system", "drift"),
                  ("goal", "show"), ("proposal", "list"), ("proposal", "show"), ("request", "list"),
                  ("posts", "list"), ("posts", "check"), ("posts", "stats"))


def protected(hub: Path, target: Path, work: "Path | None" = None) -> bool:
    """設定・承認の記録・受け箱・フックか（読むのはよいが、直接は変えさせない）。"""
    import goalie
    from execution_exceptions import NOTE_NAME

    if target.name.casefold() == NOTE_NAME.casefold():
        return True
    if [part.casefold() for part in target.parts[-3:]] == [".github", "hooks", goalie.HOOK_FILE]:
        return True
    here = Path(__file__).resolve().parent
    if not (here / "install.py").is_file() and goalie.inside(here, target) is not None:
        return True                              # 配置済みの goalie（clone で開発しているときは除く）
    parts = goalie.inside(hub, target)
    lexical = Path(os.path.abspath(target))
    candidates = [parts, lexical.relative_to(hub).parts if lexical.is_relative_to(hub) else None]
    for candidate in candidates:
        if not candidate:
            continue
        head = candidate[0].casefold()
        if head in ("policy.json", ".github"):
            return True
        if head == goalie.JOB_BOX and tuple(candidate[1:2]) != ("tmp",):
            return True
        if head == goalie.WORK:
            if goalie.hub_discovery_proposal_path(hub, hub, str(target)):
                continue
            own = work.relative_to(hub).parts if work is not None else None
            if own is None or candidate[:len(own)] != own or tuple(candidate[len(own):len(own) + 1]) not in (("notes",), ("outbox",)):
                return True
    return False


def shell_protected(hub: Path, cwd: Path, command: str, work: "Path | None" = None) -> bool:
    text = discipline.expand(HARMLESS_REDIRECT.sub(" ", command))
    return bool(WRITERS.search(text)) and any(protected(hub, target, work) for target in discipline.shell_targets(text, cwd))


def human_command(command: str) -> bool:
    """承認・設定など、人が行う goalie のコマンドか。"""
    if discipline.runs_setup(command):
        return True
    for segment, start, _ in discipline.programs(command):
        words = [value for value, _, _ in discipline.tokens(segment[start:])]
        name = re.sub(r"\.(?:exe|cmd|py)$", "", discipline.basename(words[0])) if words else ""
        rest = [word.lower() for word in words[1:]]
        if "--dir" in rest[:3]:
            del rest[rest.index("--dir"):rest.index("--dir") + 2]
        if name == "goalie" and rest and not any(tuple(rest[:len(known)]) == known for known in AGENT_COMMANDS):
            return True
        if name == "runner" and "runner.py" in words[0].lower() and rest and rest[0] not in RUNNER_VERBS:
            return True
    return False


def _words(segment: str) -> list[str]:
    words = [value for value, _, _ in discipline.tokens(segment)]
    while words and (words[0].lower() in {"&", "sudo", "env", "command", "exec", "time", "nohup", "call", "(", "{"}
                     or re.match(r"^[A-Za-z_]\w*=", words[0])):
        words.pop(0)
    if words:
        words[0] = words[0].lstrip("({")
        words[-1] = words[-1].rstrip(")}") or words[-1]
    return words


def broad_delete(command: str, cwd: Path, folder: Path) -> list[str]:
    """作業フォルダ全体やその外を消しうる指定。普通の後片付け（中のフォルダを名指しで消す）は空。"""
    found, base = [], cwd
    known = True                                  # 今の場所が分かっているか
    for segment in discipline.split_segments(command):
        words = _words(segment)
        if not words:
            continue
        name = re.sub(r"\.exe$", "", discipline.basename(words[0]))
        rest = words[1:]
        if name in discipline.CD:
            targets = [w for w in rest if not w.startswith("-") and w.lower() != "/d"]
            known = known and bool(targets) and not re.search(r"[$`%~]", targets[0]) and targets[0] != "-"
            if known:
                base = Path(targets[0]) if Path(targets[0]).is_absolute() else base / targets[0]
            continue
        if name in discipline.SUBSHELLS:
            at = next((i for i, w in enumerate(rest) if w.lower() in ("-command", "/c", "/k") or re.fullmatch(r"-\w*c", w)), None)
            if at is not None:
                found += broad_delete(" ".join(rest[at + 1:]), base, folder)
            continue
        if name == "xargs":
            inner = next((i for i, w in enumerate(rest) if discipline.basename(w) in REMOVERS), None)
            if inner is not None and _recursive(rest[inner + 1:]):
                found.append("（一覧から渡されたもの）")
            continue
        if name == "git":
            if "clean" in rest:
                flags = [w for w in rest[rest.index("clean") + 1:] if w.startswith("-")]
                short = "".join(w[1:] for w in flags if not w.startswith("--"))
                if ("f" in short or "--force" in flags) and re.search(r"[dxX]", short) and "n" not in short and "--dry-run" not in flags:
                    found.append("Git に入っていないファイルすべて")
            continue
        if name == "find":
            if "-delete" in rest and not any(w in rest for w in ("-name", "-iname", "-path", "-regex")):
                found += rest[:1] or ["."]
            continue
        if name not in REMOVERS or not _recursive(rest):
            continue
        targets = [w for w in rest if not w.startswith("-") and not re.fullmatch(r"/[a-zA-Z]", w)
                   and w.lower() not in ("silentlycontinue", "ignore", "stop", "continue")]
        if not targets:
            found.append("（一覧から渡されたもの）")
        for raw in (piece for target in targets for piece in target.split(",") if piece):
            if not known or _broad_target(raw, base, folder):
                found.append(raw)
    return found


def _recursive(args: list[str]) -> bool:
    return any(re.fullmatch(r"--recursive|-r(?:e(?:c\w*)?)?(?::\S+)?|-[a-z]*r[a-z]*|/s", arg, re.I) for arg in args)


def _broad_target(raw: str, base: Path, folder: Path) -> bool:
    text = discipline.expand(raw)
    if re.search(r"[$`%]", text) or text.startswith("~"):
        return True                               # 何を消すか決められない
    normal = text.replace("\\", "/")
    if re.fullmatch(r"(?:\./)?(?:\*|\*\.\*|\.\*|)", normal):
        return True
    path = Path(text) if Path(text).is_absolute() else base / text
    if path.name in ("*", "*.*"):
        path = path.parent
    try:
        real, root = Path(os.path.normpath(path)).resolve(), folder.resolve()
        temp = Path(tempfile.gettempdir()).resolve()
    except (OSError, RuntimeError, ValueError):
        return True
    if real.name.casefold() == ".git" or root == real or root.is_relative_to(real):
        return True
    return not real.is_relative_to(root) and (real == temp or not real.is_relative_to(temp))


def remote_key(url: str) -> str:
    """送信先（ホスト/リポジトリ）。書き方の違い（https・ssh・.git）をそろえ、認証情報は落とす。"""
    import goalie

    host = goalie.git_url_host(url)
    if not host:
        return ""
    tail = url.split("://", 1)[1].partition("/")[2] if "://" in url else url.split(":", 1)[1]
    tail = re.split(r"[?#]", tail)[0].strip("/")
    return f"{host}/{tail[:-4] if tail.endswith('.git') else tail}"


def shown(text: str) -> str:
    return re.sub(r"(://)[^/\s@\"']+@", r"\1***@", text)


# ---------------------------------------------------------------- 依頼の特定

def _live(box: Path, job_id: str) -> "Path | None":
    if (box / "results" / f"{job_id}.md").exists():
        return None
    return next((path for state in ("running", "dispatched") if (path := box / state / f"{job_id}.md").is_file()), None)


def hub_job(box: Path, hub: Path, sid: str, work: "Path | None") -> str:
    """ハブを作業場所にしたセッションの依頼。言い切れないときは空。"""
    rows, held = [], held_jobs(box)
    for state in ("running", "dispatched"):
        for path in sorted((box / state).glob("*.md")):
            meta = runner.job_meta(box, state, path.stem)
            if meta.get("hub_worker") is True and path.stem not in held and _live(box, path.stem):
                rows.append((path.stem, meta))
    if sid:
        for ident, meta in rows:
            if runner.worker_binding(box, ident, meta, session=sid):
                return ident
    if work is not None:
        own = [ident for ident, _ in rows if ident.endswith("-goalie-" + work.name)]
        return own[0] if len(own) == 1 else ""
    if len(rows) == 1 and rows[0][1].get("worker_started") is True and not runner.worker_binding(box, *rows[0]):
        return rows[0][0]
    return ""


def folder_job(state: "Path | None", cwd: Path) -> "tuple[Path, Path, str, Path] | None":
    """振り先のフォルダのセッションの依頼（ハブ・受け箱・依頼 ID・作業フォルダ）。印が無ければ None。

    フォルダを空けて待つ依頼は、次の依頼のセッションと取り違えないよう数えない（止めたセッションは stopped で見る）。
    """
    found = discipline.find_marks(Path(state), cwd) if state else None
    for mark in reversed(found[1] if found else []):
        try:
            hub, box, folder = Path(mark["hub"]), Path(mark["box"]), Path(mark["dir"])
        except (KeyError, TypeError):
            continue
        if not mark.get("hub_worker") and _live(box, mark["job_id"]) and mark["job_id"] not in released_jobs(box):
            return hub, box, mark["job_id"], folder
    return None


def _stopped_path(state: Path, sid: str) -> Path:
    return discipline.area(Path(state)) / "held" / f"{hashlib.sha256(sid.encode()).hexdigest()[:24]}.json"


def remember_stopped(state: "Path | None", box: Path, sid: str) -> None:
    """止めたセッションを控える。依頼の印が消えたり次の依頼に替わったりしても、止めたままにするため。"""
    held = load(box)["sessions"].get(sid) if state and sid else None
    if held:
        discipline.write_json(_stopped_path(state, sid), {"box": str(box), "job_id": held["job_id"]})


def stopped(state: "Path | None", sid: str) -> bool:
    if not state or not sid:
        return False
    path = _stopped_path(state, sid)
    held = discipline.read_json(path)
    if not isinstance(held, dict):
        return False
    if _unfinished(Path(held["box"]), held["job_id"]):
        return True
    path.unlink(missing_ok=True)
    return False


def _resumable(box: Path, job_id: str, sid: str) -> bool:
    path = _live(box, job_id)
    if path is None or runner.is_today_job(job_id):
        return False
    meta = runner.job_meta(box, path.parent.name, job_id)
    # 結果不明の二重送信を避ける依頼は、止めたセッションを見分けられるときだけ続きから渡す。
    return "scope" not in meta and (bool(sid) or not runner._uncertain(box, path))


def _heading(box: Path, job_id: str) -> str:
    body = RESUME.sub("", runner._job_body(box, job_id) or "")
    for line in body.splitlines():
        line = line.strip().lstrip("#").strip()
        if line and not line.startswith(("この依頼の振り先:", "作業先の指示", "元の依頼", "前回は使用の証拠")):
            return line[:60]
    return job_id


# ---------------------------------------------------------------- フックの判定

def decide(hub: Path, box: Path, cwd: Path, payload: dict, policy: dict, name: str, args: dict, kind: str, *,
           folder: Path, job_id: str = "", work: "Path | None" = None) -> "str | None":
    """補助のフック。止めるなら理由を返す。通すなら None。"""
    import goalie

    tools = policy.get("tools") or {}
    sid = discipline.raw_session_id(payload)
    if name in (tools.get("deny") or []):
        return f"このツールは止めています: {name}"
    if kind in ("safe", "read"):
        return None
    ledger = load(box)
    held = ledger["sessions"].get(sid) if sid else None
    if held and _unfinished(box, held["job_id"]):
        return STOPPED
    if job_id and folder != hub and any(r["job_id"] == job_id and r["status"] == "waiting" for r in ledger["rows"].values()):
        return STOPPED
    ask = dict(box=box, cwd=cwd, sid=sid, job_id=job_id)
    place = dict(hub=folder == hub, folder=folder)
    command = ""
    if kind == "shell":
        command = next((str(args[key]) for key in goalie.SHELL_KEYS if isinstance(args.get(key), str)), str(args.get("_raw") or ""))
        if tools.get("shell") == "deny":
            return "policy.json の tools.shell が deny です"
        if shell_protected(hub, cwd, command, work):
            return _notice(kind="protected", title="設定や記録の変更", detail=command,
                           why="設定・承認の記録・受け箱はツールで変えられません（読むだけなら、書き込みやリダイレクトを付けずに実行します）", **ask)
        permitted = [re.compile(p) for p in tools.get("shell_allow") or []]
        if human_command(command) and (goalie.SHELL_META.search(command) or not any(p.search(command.strip()) for p in permitted)):
            return _notice(kind="human", title="人が行う goalie のコマンド", detail=command,
                           why="設定や承認のコマンドは人が実行します", **ask)
        remotes: list[str] = []
        why = goalie.git_push_guard(command, cwd, tools, found=remotes,
                                    approved={row["value"] for row in ledger["always"]
                                              if row["kind"] == "push" and _always_ok(row, cwd)})
        if why:
            keys = sorted({key for key in map(remote_key, remotes) if key})
            where = "・".join(keys)
            return _request(kind="push", title=f"変更を {where.split('/')[0] if where else '特定できない送信先'} に送信",
                            target="送信先: " + (where or "特定できません"), detail=command, values=keys, **place, **ask)
        broad = broad_delete(command, cwd, folder)
        if broad:
            return _request(kind="delete", title="広い範囲の削除", target="対象: " + "、".join(broad)[:300],
                            detail=command, values=[], **place, **ask)
    elif kind == "write":
        for raw in goalie.arg_paths(args):
            if protected(hub, cwd / raw, work):
                return _notice(kind="protected", title="設定や記録の変更", detail=str(raw),
                               why=f"このファイルは変えられません（設定・承認の記録・受け箱）: {raw}", **ask)
    if name in (tools.get("confirm") or []) and not (kind == "shell" and goalie.JOB_COMMAND.search(command)):
        if not any(row["kind"] == "tool" and row["value"] == name and _always_ok(row, cwd) for row in ledger["always"]):
            return _request(kind="tool", title=f"{name} の使用", target=f"ツール: {name}",
                            detail=command or json.dumps(args, ensure_ascii=False, sort_keys=True), values=[name], **place,
                            **ask)
    return None


def _unfinished(box: Path, job_id: str) -> bool:
    return not (box / "results" / f"{job_id}.md").exists() and any(
        (box / state / f"{job_id}.md").exists() for state in ("pending", "running", "dispatched"))


def _fingerprint(kind: str, cwd: Path, detail: str) -> str:
    return hashlib.sha256(json.dumps([kind, runner.norm(cwd), detail.strip()], ensure_ascii=False).encode()).hexdigest()


def _row(kind, title, detail, cwd, sid, job_id, target="", values=(), **extra) -> dict:
    return {"id": secrets.token_hex(6), "ticket": secrets.token_hex(8), "kind": kind, "title": title, "target": target,
            "detail": detail, "values": list(values), "cwd": str(cwd), "sid": sid, "job_id": job_id,
            "fingerprint": _fingerprint(kind, cwd, detail), "at": _now(), **extra}


def _notice(*, box, kind, title, detail, why, cwd, sid, job_id) -> str:
    detail = detail[:DETAIL_LIMIT]
    with _locked(box):
        data = load(box)
        mark = _fingerprint(kind, cwd, detail)
        same = next((r for r in data["rows"].values() if r["status"] == "notice" and r["fingerprint"] == mark), None)
        if same:
            same["count"] = same.get("count", 1) + 1
        else:
            row = _row(kind, title, detail, cwd, sid, job_id, status="notice", count=1)
            data["rows"][row["id"]] = row
            _history(box, row, "stopped")
        _save(box, data)
    return why


def _request(*, box, kind, title, target, detail, values, cwd, sid, job_id, hub, folder) -> "str | None":
    # 送信の許可は、止めたときと同じ版にだけ効く（待つ間に別の依頼がコミットしたものを一緒に送らない）。
    head = (f"{_git(cwd, 'rev-parse', 'HEAD')} {_git(cwd, 'rev-parse', '--abbrev-ref', 'HEAD')}" if kind == "push" else None)
    with _locked(box):
        data = load(box)
        mark = _fingerprint(kind, cwd, detail)
        for row in data["rows"].values():
            if (row.get("job_id") == job_id and row["fingerprint"] == mark and row.get("head") == head and row.get("decision") in ("once", "always")
                    and job_id and (not row.get("used_at") or row.get("used_by") == sid
                                    and time.time() - row["used_at"] <= GRACE_SEC)):
                if not row.get("used_at"):
                    row.update(used_at=time.time(), used_by=sid)
                    _history(box, row, "used")
                    _save(box, data)
                return None
    if len(detail) > DETAIL_LIMIT:
        return f"{title}には承認が要りますが、内容が長くて全文を見せられません。短いコマンドに分けてやり直してください。"
    if not job_id or not _resumable(box, job_id, sid):
        return _notice(box=box, kind=kind, title=title, detail=detail, cwd=cwd, sid=sid, job_id=job_id,
                       why=f"{title}は止めました。この作業は途中から再開できないため承認を求めず、人に知らせました。この操作を除いて続けてください。")
    # 止めたセッションを見分けられ、途中の変更が残っていなければ、待つ間フォルダを空けて次の依頼を進める。
    released = kind != "delete" and bool(sid) and (hub or _git(folder, "status", "--porcelain") == "")
    with _locked(box):
        data = load(box)
        row = _row(kind, title, detail, cwd, sid, job_id, target, values, status="waiting", heading=_heading(box, job_id),
                   released=released, head=head)
        data["rows"][row["id"]] = row
        if sid:
            data["sessions"][sid] = {"job_id": job_id, "at": _now()}
        _history(box, row, "requested")
        _save(box, data)
    return f"{title}には承認が要ります。" + STOPPED


# ---------------------------------------------------------------- 選択と再開

def choose(box: Path, ident: str, decision: str, ticket: "str | None" = None) -> bool:
    """人の選択を記録する。依頼を動かすのは settle。"""
    with _locked(box):
        data = load(box)
        if decision == "revoke":
            entry = next((item for item in data["always"] if item.get("id") == ident), None)
            if entry is None or (ticket is not None and ticket != entry.get("ticket")):
                return False
            data["always"] = [item for item in data["always"] if item is not entry]
            _history(box, {"id": ident, "title": entry.get("value", ""), "detail": entry.get("value", ""),
                           "cwd": entry.get("cwd") or ""}, "revoke")
            _save(box, data)
            return True
        row = data["rows"].get(ident)
        if row is None or (ticket is not None and ticket != row["ticket"]):
            return False
        if row["status"] == "waiting" and _overdue(row):
            return False
        if row["status"] == "notice" and decision == "ack":
            row.update(status="closed", closed_at=_now())
        elif row["status"] == "waiting" and decision in DECISIONS and (decision != "always" or can_always(row)):
            row.update(status="decided", decision=decision, decided_at=_now())
            row.pop("conflict", None)
            if decision == "always":
                now, until = _now(), _until(ALWAYS_DAYS)
                for value in row["values"]:
                    if any(_same_grant(item, row["kind"], value, row["cwd"]) and _always_ok(item, row["cwd"])
                           for item in data["always"]):
                        continue
                    data["always"] = [item for item in data["always"]
                                      if not _same_grant(item, row["kind"], value, row["cwd"])]
                    data["always"].append({"kind": row["kind"], "value": value, "at": now, "id": secrets.token_hex(6),
                                           "ticket": secrets.token_hex(8), "cwd": row["cwd"], "expires_at": until})
        else:
            return False
        _history(box, row, decision)
        _save(box, data)
    return True


def can_always(row: dict) -> bool:
    return row["kind"] in ALWAYS and bool(row["values"])


def expire_waiting(box: Path) -> None:
    """waiting のまま期限を過ぎた承認を、却下と同じ経路で終える印にする。"""
    if not (Path(box) / LEDGER).exists():
        return
    with _locked(box):
        data = load(box)
        changed = False
        for row in data["rows"].values():
            if row.get("status") == "waiting" and _overdue(row):
                row.update(status="decided", decision="expired", decided_at=_now())
                row.pop("conflict", None)
                _history(box, row, "expired")
                changed = True
        if changed:
            _save(box, data)


def migrate_always(box: Path) -> None:
    """欠けている expires_at・id・ticket を個別に補う。既存の期限は延ばさず、cwd は補わない。"""
    if not (Path(box) / LEDGER).exists():
        return
    with _locked(box):
        data = load(box)
        changed = False
        until = _until(ALWAYS_DAYS)
        for entry in data["always"]:
            if not entry.get("expires_at"):
                entry["expires_at"] = until
                changed = True
            if not entry.get("id"):
                entry["id"] = secrets.token_hex(6)
                changed = True
            if not entry.get("ticket"):
                entry["ticket"] = secrets.token_hex(8)
                changed = True
        if changed:
            _save(box, data)


def settle(box: Path) -> None:
    """選択の済んだ依頼を再開・終了し、もう無い依頼の承認待ちを片付ける。途中で止まっても、次の回に続きを行う。"""
    if not (box / LEDGER).exists():
        return
    expire_waiting(box)
    for row in list(load(box)["rows"].values()):
        if row["status"] not in ("waiting", "decided"):
            continue
        job_id = row["job_id"]
        try:
            with runner.claim_lock(box):
                if runner.steps_path(box, job_id).exists():
                    with runner.step_job_lock(box, job_id):
                        done = _apply(box, row)
                else:
                    done = _apply(box, row)
        except (OSError, TimeoutError, runner.ClaimLockBusy, runner.FinishLockError) as error:
            print(f"承認待ちの依頼を動かせません。次の回にやり直します: {error}", file=sys.stderr)
            continue
        if done:
            with _locked(box):
                data = load(box)
                if row["id"] in data["rows"]:
                    data["rows"][row["id"]].update(status="closed", closed_at=_now())
                data["sessions"] = {sid: held for sid, held in data["sessions"].items() if _unfinished(box, held["job_id"])}
                _save(box, data)


def _apply(box: Path, row: dict) -> bool:
    job_id = row["job_id"]
    path = _live(box, job_id)
    if path is None:
        return True                               # 終わった・閉じられた、または既に戻し終えている
    meta, body = runner.split_meta(path.read_text(encoding="utf-8-sig"), strict=True)
    if row["status"] == "waiting" or meta.get("approval_id") == row["id"]:
        return row["status"] != "waiting"
    state = path.parent.name
    if row["decision"] in ("reject", "expired"):
        runner._write_result(box, job_id, "failed",
                             f"承認されなかったため、依頼を終えました（{row['title']}）。途中の変更は作業フォルダに残っています。"
                             if row["decision"] == "reject" else
                             f"14日間選択がなかったため、承認待ちを期限切れとして依頼を終えました（{row['title']}）。"
                             "途中の変更は作業フォルダに残っています。必要な場合は改めて依頼してください。", state)
        runner._finish_cleanup(box, job_id, meta)
    else:
        with runner.result_export_lock(box / ".finish.lock", blocking=True):
            runner.clear_job_mark(box, job_id, meta)
            meta.update(attempt=int(meta.get("attempt") or 1) + 1, approval_id=row["id"])
            runner.store_engine_job(box, path, meta, _resume_text(row) + RESUME.sub("", body), requeue=True)
    (box / "held" / "unknown" / f"{job_id}.md").unlink(missing_ok=True)
    return True


def _resume_text(row: dict) -> str:
    return (f"{BEGIN}\n前回の作業は、次の操作の承認を待って止まりました。承認されたので、続きから進めます。\n"
            "前回の変更は作業フォルダに残っています。先に状態を確かめ、済んだ作業はやり直しません。\n"
            f"承認された操作（作業場所 {row['cwd']} で、書かれているとおりに 1 回だけ実行できます）:\n"
            f"{shown(row['detail'])}\n{END}\n\n")


# ---------------------------------------------------------------- 知らせる

def today_line(box: Path) -> str:
    """「今日」に出す件数だけの行。無ければ空。"""
    try:
        asks, stops, grants = len(waiting(box)), len(notices(box)), len(live_always(box))
    except (OSError, ValueError):
        return "- **要確認: 承認待ちを確認できません**（承認待ちの記録が壊れています）"
    from execution_exceptions import NOTE_NAME

    note = f"「{Path(NOTE_NAME).stem}」"
    lines = [f"- **要確認: 作業が承認待ちで止まっています（{asks} 件）** → {note}"] if asks else []
    extra = ([f"- 止めた操作 {stops} 件 → {note}"] if stops else []) + (
        [f"- 90日間の操作許可 {grants} 件 → {note}"] if grants else [])
    return "\n".join(lines + extra)


def _when(value: str) -> str:
    return datetime.fromisoformat(value).astimezone().strftime("%m/%d %H:%M")


def _block(text: str) -> list[str]:
    return ["~~~~text", *(line.replace("~~~~", "~~~ ") for line in shown(text).splitlines()), "~~~~"]


def _one(text: str) -> str:
    return re.sub(r"[\r\n<>]+", " ", str(text)).strip()


def render(box: Path) -> list[str]:
    """「実行の確認待ち」ノートの先頭に置く節。無ければ空。"""
    asks, stops, grants = waiting(box), notices(box), live_always(box)
    lines: list[str] = []
    if asks:
        lines += [f"## 承認待ち（{len(asks)} 件）", ""]
    for row in asks:
        until = (_stamp(row["at"]) + timedelta(days=WAIT_DAYS)).isoformat(timespec="seconds")
        lines += [f"### {_one(row['title'])}", f"- 依頼: {_one(row['heading'])} ／ {_when(row['at'])} から停止",
                  f"- {_when(until)} までに選ばないと期限切れになります。",
                  f"- {_one(row['target'])}", "- 操作:", *_block(row["detail"])]
        if not row.get("released"):
            lines.append("- 途中の変更が混ざらないよう、同じフォルダの次の依頼も待っています。")
        if row.get("conflict"):
            lines.append("- 選択が重なっていたため、反映していません。1 つだけ選んでください。")
        for decision in DECISIONS:
            if decision != "always" or can_always(row):
                label = ALWAYS[row["kind"]] if decision == "always" else CHOICES[decision]
                lines.append(f"- [ ] {label} <!-- goalie-action:{row['id']}:{row['ticket']}:{decision} -->")
        lines.append("")
    if stops:
        lines += [f"## 止めた操作（{len(stops)} 件）", ""]
    for row in stops:
        times = f"（{row['count']} 回）" if row.get("count", 1) > 1 else ""
        lines += [f"### {_one(row['title'])}", f"- {_when(row['at'])}{times}", *_block(row["detail"]),
                  f"- [ ] 確認した <!-- goalie-action:{row['id']}:{row['ticket']}:ack -->", ""]
    shown_grants = [entry for entry in grants if entry.get("id") and entry.get("ticket")]
    if shown_grants:
        lines += [f"## 90日間の操作許可（{len(shown_grants)} 件）", ""]
    for entry in shown_grants:
        place = _one(entry["cwd"]) if entry.get("cwd") else "作業場所の記録なし"
        until = _when(entry["expires_at"]) if entry.get("expires_at") else "移行待ち"
        kind = "送信先" if entry.get("kind") == "push" else "ツール"
        lines += [f"### {_one(entry.get('value', ''))}", f"- {kind} ／ 作業場所: {place} ／ 期限: {until}",
                  f"- [ ] 取り消す <!-- goalie-action:{entry['id']}:{entry['ticket']}:revoke -->", ""]
    return lines


TICK = re.compile(r"^- \[[xX]\].*<!--\s*goalie-action:([0-9a-f]{12}):([0-9a-f]{16}):(once|always|reject|ack|revoke)\s*-->\s*$")


def take(box: Path, text: "str | None") -> int:
    """ノートのチェックを取り込む。同じ承認に 2 つ以上あれば反映せず、選び直してもらう。"""
    picked: dict = {}
    for line in (text or "").splitlines():
        match = TICK.match(line.strip())
        if match:
            picked.setdefault((match[1], match[2]), []).append(match[3])
    taken = 0
    for (ident, ticket), decisions in picked.items():
        if len(decisions) == 1:
            taken += choose(box, ident, decisions[0], ticket)
            continue
        with _locked(box):
            data = load(box)
            row = data["rows"].get(ident)
            if row and row["ticket"] == ticket and row["status"] == "waiting":
                row["conflict"] = True
                _save(box, data)
    return taken


def _notify(hub: Path, box: Path, outbox: "Path | None") -> int:
    """新しい承認待ち・止めた操作を、出来事の一覧と同期フォルダに 1 回だけ出す。題名・送信先・依頼 ID は外へ出さない。"""
    source = hashlib.sha256(runner.norm(box).encode()).hexdigest()
    sent = 0
    for row in [*waiting(box), *notices(box)]:
        ident = hashlib.sha256(f"{source}\n{row['id']}".encode()).hexdigest()
        path = outbox / f"{ident}.approval.json" if outbox else None
        if row.get("notified") and (path is None or row.get("exported")):
            continue
        ask = row["status"] == "waiting"
        summary = "作業が承認待ちで止まっています" if ask else "設定や記録などの操作を止めました"
        note = row.get("note")
        if not row.get("notified"):
            import layout
            if layout.place(hub, "obsidian.json").is_file():
                import obsidian_frontend
                note = obsidian_frontend.feed_link(hub, ident, "通知", summary)
        if path is not None:
            payload = {"type": "goalie-approval", "version": 1, "notification_id": ident, "source": source,
                       "status": "waiting" if ask else "stopped", "summary": summary, "since": row["at"]}
            if note:
                payload["note"] = note
            try:
                runner.write_export_json(path, payload, create=True)
            except FileExistsError:
                pass
        with _locked(box):
            data = load(box)
            if row["id"] in data["rows"]:
                data["rows"][row["id"]].update(notified=True, exported=path is not None, note=note)
                _save(box, data)
        sent += 1
    if outbox:
        live = {hashlib.sha256(f"{source}\n{row['id']}".encode()).hexdigest() for row in [*waiting(box), *notices(box)]}
        for path in outbox.glob("*.approval.json"):
            ident = path.name.removesuffix(".approval.json")
            if ident not in live:
                try:
                    if json.loads(path.read_text(encoding="utf-8-sig")).get("source") == source:
                        path.unlink()
                except (OSError, ValueError, AttributeError):
                    continue
    return sent


def sync(hub: Path, box: Path, outbox: "Path | None" = None) -> dict:
    """毎分の段: ノートのチェックを取り込み、依頼を再開・終了し、新しいものを知らせる。"""
    if not (box / LEDGER).exists():
        return {"waiting": 0, "stopped": 0, "taken": 0, "notified": 0}
    import execution_exceptions

    migrate_always(box)
    expire_waiting(box)
    text = execution_exceptions.read_note(hub)
    taken = take(box, text)
    settle(box)
    sent = _notify(hub, box, outbox)
    lines = render(box)
    current = [line for line in (text or "").splitlines() if "goalie-action:" in line]
    if current != [line for line in lines if "goalie-action:" in line]:
        execution_exceptions.sync_note(hub, box)
        execution_exceptions.write_note(hub, box)
    return {"waiting": len(waiting(box)), "stopped": len(notices(box)), "taken": taken, "notified": sent}


def command(args) -> int:
    """`goalie system jobs approvals` / `sync-approvals`。"""
    hub = Path(args.dir).expanduser().resolve()
    box = runner.box_of(hub, args.box).resolve()
    try:
        if args.action == "sync-approvals":
            print(json.dumps(sync(hub, box, Path(args.outbox).expanduser().resolve() if args.outbox else None)))
            return 0
        if bool(args.id) != bool(args.decision):
            raise ValueError("--id と --decision は一緒に指定してください")
        if args.id:
            migrate_always(box)
            if not choose(box, args.id, args.decision):
                raise ValueError("その承認待ちはありません。一覧で番号と選べる操作を確かめてください")
            settle(box)
            sync(hub, box)
            print("取り消しました。" if args.decision == "revoke" else
                  "反映しました。" if args.decision == "ack" else "依頼を終えました。" if args.decision == "reject"
                  else "依頼を受け箱に戻しました。次の取り出しで再開します。")
            return 0
        rows = [*waiting(box), *notices(box)]
        grants = live_always(box)
        if not rows and not grants:
            print("承認待ち・止めた操作はありません。")
        for row in rows:
            ask = row["status"] == "waiting"
            print(f"{row['id']}  {'承認待ち' if ask else '止めた操作'}  {row['title']}（{_when(row['at'])}）")
            if ask:
                until = (_stamp(row["at"]) + timedelta(days=WAIT_DAYS)).isoformat(timespec="seconds")
                print(f"  依頼: {row['heading']}\n  {row['target']}\n  期限: {_when(until)}")
            print("\n".join("    " + line for line in shown(row["detail"]).splitlines()))
            choices = [d for d in DECISIONS if d != "always" or can_always(row)] if ask else ["ack"]
            print(f"  --id {row['id']} --decision <{'|'.join(choices)}>")
        if grants:
            print("90日間の操作許可:")
        for entry in grants:
            place = entry.get("cwd") or "作業場所の記録なし"
            until = _when(entry["expires_at"]) if entry.get("expires_at") else "移行待ち"
            ident = entry.get("id") or "-"
            print(f"{ident}  {entry.get('value', '')}  作業場所: {place}  期限: {until}")
            if entry.get("id"):
                print(f"  --id {entry['id']} --decision revoke")
        return 0
    except (OSError, ValueError, TimeoutError, runner.ClaimLockBusy, runner.FinishLockError) as error:
        print(f"system jobs {args.action}: {error}", file=sys.stderr)
        return runner.EXIT_FAILED
