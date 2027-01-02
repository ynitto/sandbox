"""作業中に止めた操作の承認待ち（通知・承認・再開）。フックの「補助」（policy.json の tools.mode: assist）が使う。

補助のフックは、名前の分からないツールや普通の作業は通し、次だけを扱う。
- 許可外への git push・広い範囲の削除・「毎回確認」に選んだツール: 依頼を承認待ちにして止める
- 設定・承認の記録・受け箱の直接変更、人が行うコマンド: 止めて知らせる（承認の対象にしない）

承認待ちの依頼は受け箱の running / dispatched に置いたまま、期限切れの対象から外す。途中の変更が作業フォルダに
残っていなければ（ハブ、または変更をすべてコミット済みの Git フォルダ）フォルダを空け、次の依頼を先に進める。
残っているときと削除の承認では、混ざらないようフォルダをふさいだまま待つ。人が選ぶと、同じ依頼を pending に戻して続きから渡す。
承認待ちが期限切れになったときは依頼を終えるが、変更がある・有無が分からない作業先は確認待ちのまま残し、
人が片付けを確かめて解放するまで次の依頼を渡さない。却下はこれまでどおり作業先を空ける。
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


def _git(cwd: Path, *args: str, strip: bool = True) -> "str | None":
    try:
        done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=10, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    return done.stdout.strip() if strip else done.stdout


def _job_since(box: Path, job_id: str) -> "float | None":
    for state in ("dispatched", "running", "done", "pending"):
        try:
            return (Path(box) / state / f"{job_id}.md").stat().st_mtime
        except OSError:
            continue
    return None


def _recent(path: Path, since: "float | None") -> bool:
    if since is None:
        return False
    try:
        return path.stat().st_mtime >= since
    except OSError:
        return True


def _z_entries(raw: str) -> "list[tuple[str, str]] | None":
    """porcelain -z の (状態, パス)。rename/copy は先に出る先パスを使う。壊れていれば None。"""
    if not raw:
        return []
    fields = raw.split("\0")
    if fields[-1] == "":
        fields.pop()
    entries, i = [], 0
    while i < len(fields):
        rec = fields[i]
        i += 1
        if len(rec) < 4 or rec[2] != " ":
            return None
        xy, path = rec[:2], rec[3:]
        if "R" in xy or "C" in xy:
            if i >= len(fields):
                return None
            i += 1
        entries.append((xy, path))
    return entries


def _digest_file(path: Path) -> "str | None":
    try:
        if path.is_symlink():
            return hashlib.sha256(os.readlink(path).encode("utf-8", "surrogateescape")).hexdigest()
        if path.is_file():
            digest = hashlib.sha256()
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(65536), b""):
                    digest.update(chunk)
            return digest.hexdigest()
        return "dir" if path.is_dir() else "missing"
    except OSError:
        return None


def _unknown_state(branch: str = "", head: str = "", *, git: bool = True) -> dict:
    return {"git": git, "unknown": True, "branch": branch, "head": head, "changes": None, "fingerprint": ""}


def _work_roots(folder: Path) -> "tuple[Path, Path] | None":
    """作業先と Git ルート。作業先がルートの外なら None。"""
    try:
        root = folder.resolve()
    except (OSError, RuntimeError):
        return None
    top_raw = _git(folder, "rev-parse", "--show-toplevel")
    if not top_raw:
        return None
    try:
        top = Path(top_raw).resolve()
    except (OSError, RuntimeError):
        return None
    if root != top and not root.is_relative_to(top):
        return None
    return root, top


def _git_rel_parts(rel: str) -> "list[str] | None":
    """Git の相対パス。絶対パス・`..`・空は None。"""
    text = str(rel)
    if os.name == "nt":
        text = text.replace("\\", "/")
    if (not text or text.startswith("/") or text.startswith("//")
            or (os.name == "nt" and len(text) >= 2 and text[1] == ":" and text[0].isalpha())):
        return None
    parts = [part for part in text.split("/") if part not in ("", ".")]
    if not parts or ".." in parts:
        return None
    return parts


def _work_path(folder: Path, top: Path, rel: str) -> "tuple[str, Path | None]":
    """Git ルート相対パスを作業先の中の実パスへ。('ok', path) / ('skip', None) / ('unknown', None)。"""
    parts = _git_rel_parts(rel)
    if parts is None:
        return "unknown", None
    try:
        inside = top.joinpath(*parts).relative_to(folder).parts
    except ValueError:
        return "skip", None
    current, last = folder, len(inside) - 1
    for i, part in enumerate(inside):
        nxt = current / part
        if runner._is_link(nxt):
            try:
                dest = nxt.resolve()
            except (OSError, RuntimeError):
                return "unknown", None
            if dest != folder and not dest.is_relative_to(folder):
                return "unknown", None
            current = dest if i != last else nxt
        else:
            current = nxt
    return "ok", current


def _scoped_paths(folder: Path, top: Path, entries: list[tuple[str, str]]) -> "list[tuple[str, str, Path]] | None":
    found = []
    for xy, rel in entries:
        kind, path = _work_path(folder, top, rel)
        if kind == "unknown":
            return None
        if kind == "ok":
            found.append((xy, rel, path))
    return found


def inspect_folder(folder: Path, since: "float | None" = None) -> dict:
    """作業先のブランチ・HEAD・変更件数と内部フィンガープリント。Git で見られないときは unknown。"""
    folder = Path(folder)
    if not folder.is_dir() or _git(folder, "rev-parse", "--is-inside-work-tree") != "true":
        return _unknown_state(git=False)
    roots = _work_roots(folder)
    if roots is None:
        return _unknown_state()
    root, top = roots
    branch = _git(folder, "rev-parse", "--abbrev-ref", "HEAD") or _git(folder, "symbolic-ref", "--short", "HEAD") or ""
    head = _git(folder, "rev-parse", "--verify", "--quiet", "HEAD") or ""
    scope = ("--", ".")
    porcelain = _git(folder, "status", "--porcelain", "-z", "--untracked-files=normal", *scope, strip=False)
    listed = _git(folder, "status", "--porcelain", "-z", "--untracked-files=all", *scope, strip=False)
    ignored = _git(folder, "status", "--porcelain", "-z", "--untracked-files=all", "--ignored", *scope, strip=False)
    if head:
        diff = _git(folder, "diff", "HEAD", *scope)
    else:
        unstaged, staged = _git(folder, "diff", *scope), _git(folder, "diff", "--cached", *scope)
        diff = None if None in (unstaged, staged) else unstaged + staged
    parsed = None if None in (porcelain, listed, ignored) else (
        _z_entries(porcelain), _z_entries(listed), _z_entries(ignored))
    if diff is None or parsed is None or None in parsed:
        return _unknown_state(branch, head)
    scoped = tuple(_scoped_paths(root, top, entries) for entries in parsed)
    if None in scoped:
        return _unknown_state(branch, head)
    normal, paths_xy, ignored_xy = scoped
    changes = len(normal)
    paths = [(rel, path) for _, rel, path in paths_xy]
    ignored_paths = []
    for xy, rel, path in ignored_xy:
        if xy != "!!":
            continue
        if since is None:
            return _unknown_state(branch, head)
        if _recent(path, since):
            changes += 1
            ignored_paths.append((rel, path))
    parts = [branch, head, porcelain, diff]
    seen = {}
    for rel, path in paths + ignored_paths:
        seen[rel] = path
    for rel in sorted(seen):
        digest = _digest_file(seen[rel])
        if digest is None:
            return _unknown_state(branch, head)
        parts.append(rel + "\0" + digest)
    fingerprint = hashlib.sha256("\n".join(parts).encode("utf-8", "surrogateescape")).hexdigest()
    return {"git": True, "unknown": False, "branch": branch, "head": head, "changes": changes,
            "fingerprint": fingerprint}


def _folder_clean(folder: Path, since: "float | None" = None) -> bool:
    state = inspect_folder(folder, since)
    return not state["unknown"] and state.get("changes") == 0


def _state_key(state: "dict | None") -> tuple:
    state = state or {}
    return (state.get("branch") or "", state.get("head") or "", state.get("changes"),
            bool(state.get("unknown")), state.get("fingerprint") or "")


def _row_folder(row: dict) -> Path:
    return Path(row.get("folder") or row.get("cwd") or "")


def _keeps_folder(row: dict) -> bool:
    """期限切れで残す印が付いた時点から、解放するまで作業先をふさぐ。"""
    if row.get("status") == "closed":
        return False
    return row.get("status") == "hold" or (row.get("decision") == "expired" and row.get("keep"))


def holding(box: Path) -> list[dict]:
    """期限切れのあと、片付けの確認を待っている作業先。"""
    if not (Path(box) / LEDGER).exists():
        return []
    return sorted((row for row in load(box)["rows"].values() if row.get("status") == "hold"),
                  key=lambda r: r.get("decided_at") or r["at"])


def held_folders(box: Path) -> "set[str] | None":
    """片付け待ちの作業先。台帳が読めないときは None（呼び出し側は取得を止める）。"""
    try:
        if not (Path(box) / LEDGER).exists():
            return set()
        return {runner.norm(_row_folder(row)) for row in load(box)["rows"].values()
                if _keeps_folder(row) and _row_folder(row).parts}
    except (OSError, ValueError):
        return None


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


def _without_own_runner(text: str, cwd: Path) -> str:
    """受け箱のコマンドとして起こす、この goalie の runner.py のパスだけを外す（動かすだけで、変えないため）。

    同じ区切りの中に書き込みの語があるとき、python がコマンドの位置に無いときは外さない。
    """
    own, out = Path(__file__).resolve().parent / "runner.py", []
    for segment in discipline.split_segments(text):
        toks = discipline.tokens(segment)
        for at in range(1, len(toks) - 1):
            value, start, end = toks[at]
            if (discipline.basename(value) == "runner.py" and toks[at + 1][0].lower() in RUNNER_VERBS
                    and discipline.INTERPRETER.fullmatch(discipline.basename(toks[at - 1][0]))
                    and (at == 1 or toks[at - 2][0].endswith("{")) and not WRITERS.search(segment)
                    and runner.norm(cwd / value) == runner.norm(own)):
                segment = segment[:start] + segment[end:]
                break
        out.append(segment)
    return "\n".join(out)


def shell_protected(hub: Path, cwd: Path, command: str, work: "Path | None" = None) -> bool:
    text = discipline.expand(HARMLESS_REDIRECT.sub(" ", command))
    return bool(WRITERS.search(text)) and any(
        protected(hub, target, work) for target in discipline.shell_targets(_without_own_runner(text, cwd), cwd))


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


def folder_job(state: "Path | None", cwd: Path, sid: str) -> "tuple[Path, Path, str, Path] | None":
    """振り先のフォルダのセッションの依頼（ハブ・受け箱・依頼 ID・作業フォルダ）。依頼のセッションでなければ None。

    フォルダを空けて待つ依頼は、次の依頼のセッションと取り違えないよう数えない（止めたセッションは stopped で見る）。
    """
    found = discipline.claimed_marks(Path(state), cwd, sid) if state else None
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
    since = _job_since(box, job_id)
    released = kind != "delete" and bool(sid) and (hub or _folder_clean(folder, since))
    with _locked(box):
        data = load(box)
        row = _row(kind, title, detail, cwd, sid, job_id, target, values, status="waiting", heading=_heading(box, job_id),
                   released=released, head=head, folder=str(folder), since=since)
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
        if row["status"] == "hold" and decision == "release":
            current = inspect_folder(_row_folder(row), row.get("since"))
            shown = row.get("shown") or row.get("expired_state")
            if _state_key(current) != _state_key(shown):
                row.update(shown=current, stale=True, ticket=secrets.token_hex(8))
                _save(box, data)
                return False
            if current.get("unknown"):
                return False
            row.update(status="closed", closed_at=_now(), released_at=_now())
            row.pop("stale", None)
            _history(box, row, "release")
            _save(box, data)
            return True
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
                if not row.get("released"):
                    state = inspect_folder(_row_folder(row), row.get("since"))
                    row.update(keep=True, expired_state=state, shown=state)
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
                current = data["rows"].get(row["id"])
                if current and current.get("status") != "hold":
                    current.update(status="closed", closed_at=_now())
                data["sessions"] = {sid: held for sid, held in data["sessions"].items() if _unfinished(box, held["job_id"])}
                _save(box, data)


def _keep_folder(box: Path, row: dict) -> None:
    with _locked(box):
        data = load(box)
        current = data["rows"].get(row["id"])
        if not current:
            return
        current["status"] = "hold"
        current.pop("closed_at", None)
        if not current.get("expired_state"):
            state = inspect_folder(_row_folder(current), current.get("since"))
            current.update(expired_state=state, shown=state)
        _save(box, data)


def refresh_holds(box: Path) -> None:
    """表示した時点の作業先の状態を控え、次の解放で変化を見つける。"""
    if not (Path(box) / LEDGER).exists():
        return
    with _locked(box):
        data = load(box)
        changed = False
        for row in data["rows"].values():
            if row.get("status") != "hold":
                continue
            current = inspect_folder(_row_folder(row), row.get("since"))
            if row.get("shown") != current:
                row.update(shown=current, stale=True, ticket=secrets.token_hex(8))
                changed = True
        if changed:
            _save(box, data)


def _apply(box: Path, row: dict) -> bool:
    job_id = row["job_id"]
    path = _live(box, job_id)
    if path is None:
        if row.get("status") == "hold":
            return False
        if row.get("decision") == "expired" and row.get("keep"):
            _keep_folder(box, row)
            return False
        return True                               # 終わった・閉じられた、または既に戻し終えている
    meta, body = runner.split_meta(path.read_text(encoding="utf-8-sig"), strict=True)
    if row["status"] in ("waiting", "hold") or meta.get("approval_id") == row["id"]:
        return row["status"] not in ("waiting", "hold")
    state = path.parent.name
    if row["decision"] in ("reject", "expired"):
        hold = row["decision"] == "expired" and row.get("keep")
        runner._write_result(box, job_id, "failed",
                             f"承認されなかったため、依頼を終えました（{row['title']}）。途中の変更は作業フォルダに残っています。"
                             if row["decision"] == "reject" else
                             f"14日間選択がなかったため、承認待ちを期限切れとして依頼を終えました（{row['title']}）。"
                             "途中の変更は作業フォルダに残っています。"
                             + ("作業先は片付けを確認するまで次の依頼に渡しません。" if hold else "")
                             + "必要な場合は改めて依頼してください。", state)
        runner._finish_cleanup(box, job_id, meta)
        if hold:
            _keep_folder(box, row)
            (box / "held" / "unknown" / f"{job_id}.md").unlink(missing_ok=True)
            return False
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
        asks, stops, grants, holds = len(waiting(box)), len(notices(box)), len(live_always(box)), len(holding(box))
    except (OSError, ValueError):
        return "- **要確認: 承認待ちを確認できません**（承認待ちの記録が壊れています）"
    from execution_exceptions import NOTE_NAME

    note = f"「{Path(NOTE_NAME).stem}」"
    lines = [f"- **要確認: 作業が承認待ちで止まっています（{asks} 件）** → {note}"] if asks else []
    extra = ([f"- **要確認: 期限切れの作業先が確認待ちです（{holds} 件）** → {note}"] if holds else []) + (
        [f"- 止めた操作 {stops} 件 → {note}"] if stops else []) + (
        [f"- 90日間の操作許可 {grants} 件 → {note}"] if grants else [])
    return "\n".join(lines + extra)


def _when(value: str) -> str:
    return datetime.fromisoformat(value).astimezone().strftime("%m/%d %H:%M")


def _block(text: str) -> list[str]:
    return ["~~~~text", *(line.replace("~~~~", "~~~ ") for line in shown(text).splitlines()), "~~~~"]


def _one(text: str) -> str:
    return re.sub(r"[\r\n<>]+", " ", str(text)).strip()


def _state_line(label: str, state: "dict | None") -> str:
    state = state or {}
    if state.get("unknown"):
        return f"- {label}: 変更の有無不明"
    branch = _one(state.get("branch") or "不明")
    head = _one((state.get("head") or "")[:12] or "不明")
    return f"- {label}: ブランチ {branch} ／ HEAD {head} ／ 変更 {state.get('changes') or 0} 件"


def _hold_unknown(row: dict) -> bool:
    return bool((row.get("shown") or row.get("expired_state") or {}).get("unknown"))


def _hold_groups(holds: list[dict]) -> list[tuple[str, list[dict]]]:
    ready = [row for row in holds if not _hold_unknown(row)]
    unclear = [row for row in holds if _hold_unknown(row)]
    return [(title, rows) for title, rows in (("解放可能", ready), ("変更の有無不明", unclear)) if rows]


def _waiting_here(box: Path, folder: Path) -> int:
    hub, want, count = runner.norm(Path(box).parent), runner.norm(folder), 0
    pending = Path(box) / "pending"
    if not pending.is_dir():
        return 0
    for path in pending.glob("*.md"):
        try:
            to = runner.job_meta(box, "pending", path.stem).get("to")
        except (OSError, ValueError, KeyError, TypeError):
            continue
        dest = runner.norm(to) if to else hub
        if dest == want:
            count += 1
    return count


def render(box: Path) -> list[str]:
    """「実行の確認待ち」ノートの先頭に置く節。無ければ空。"""
    asks, stops, grants, holds = waiting(box), notices(box), live_always(box), holding(box)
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
    for title, rows in _hold_groups(holds):
        lines += [f"## {title}（{len(rows)} 件）", ""]
        for row in rows:
            folder = _row_folder(row)
            result = Path(box) / "results" / f"{row['job_id']}.md"
            lines += [f"### {_one(row.get('heading') or row['title'])}",
                      f"- 作業場所: {_one(folder)} ／ {_when(row.get('decided_at') or row['at'])} に期限切れ",
                      _state_line("期限切れ時", row.get("expired_state")),
                      _state_line("現在", row.get("shown") or row.get("expired_state")),
                      f"- 同じ作業先で待つ依頼: {_waiting_here(box, folder)} 件",
                      f"- 結果: [{_one(row.get('heading') or '結果')}]({result.as_posix()})"]
            if row.get("stale"):
                lines.append("- 状態が変わったため、確認をやり直してください。")
            if not _hold_unknown(row):
                lines.append(f"- [ ] 片付けを確認して作業先を解放する <!-- goalie-action:{row['id']}:{row['ticket']}:release -->")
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


TICK = re.compile(r"^- \[[xX]\].*<!--\s*goalie-action:([0-9a-f]{12}):([0-9a-f]{16}):(once|always|reject|ack|revoke|release)\s*-->\s*$")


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


def _notify(hub: Path, box: Path, outbox: "Path | None", ledger: "str | None" = None) -> int:
    """新しい承認待ち・止めた操作を、出来事一覧と同期フォルダに 1 回だけ出す。操作の内容・送信先は外へ出さない。

    依頼 JSON で受けた依頼だけ、呼び元のフローが元の投稿と照合できるよう、受け取った依頼をそのまま添える。"""
    requests = runner.submitted_requests(ledger, hub) if outbox else {}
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
                note = obsidian_frontend.event_link(hub, ident, "通知", summary)
        if path is not None:
            payload = {"type": "goalie-approval", "version": 1, "notification_id": ident, "source": source,
                       "status": "waiting" if ask else "stopped", "summary": summary, "since": row["at"]}
            if note:
                payload["note"] = note
            if row.get("job_id") in requests:
                payload["request"] = requests[row["job_id"]]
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


def sync(hub: Path, box: Path, outbox: "Path | None" = None, ledger: "str | None" = None) -> dict:
    """毎分の段: ノートのチェックを取り込み、依頼を再開・終了し、新しいものを知らせる。"""
    if not (box / LEDGER).exists():
        return {"waiting": 0, "stopped": 0, "taken": 0, "notified": 0}
    import execution_exceptions

    migrate_always(box)
    expire_waiting(box)
    text = execution_exceptions.read_note(hub)
    taken = take(box, text)
    settle(box)
    refresh_holds(box)
    sent = _notify(hub, box, outbox, ledger)
    lines = render(box)
    previous = text or ""
    shown = "\n".join(lines)
    stale = (not lines) and any(marker in previous for marker in (
        "## 承認待ち", "## 解放可能", "## 変更の有無不明", "## 止めた操作", "## 90日間の操作許可"))
    current = [line for line in previous.splitlines() if "goalie-action:" in line]
    if current != [line for line in lines if "goalie-action:" in line] or (shown and shown not in previous) or stale:
        execution_exceptions.sync_note(hub, box)
        execution_exceptions.write_note(hub, box)
    return {"waiting": len(waiting(box)), "stopped": len(notices(box)), "taken": taken, "notified": sent}


def command(args) -> int:
    """`goalie system jobs approvals` / `sync-approvals`。"""
    hub = Path(args.dir).expanduser().resolve()
    box = runner.box_of(hub, args.box).resolve()
    try:
        if args.action == "sync-approvals":
            print(json.dumps(sync(hub, box, Path(args.outbox).expanduser().resolve() if args.outbox else None,
                                  args.ledger)))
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
                  else "作業先を解放しました。" if args.decision == "release"
                  else "依頼を受け箱に戻しました。次の取り出しで再開します。")
            return 0
        rows = [*waiting(box), *notices(box)]
        grants = live_always(box)
        holds = holding(box)
        if not rows and not grants and not holds:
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
        if holds:
            refresh_holds(box)
            holds = holding(box)
        for title, rows in _hold_groups(holds):
            print("解放可能な作業先:" if title == "解放可能" else "変更の有無が分からない作業先:")
            for row in rows:
                folder = _row_folder(row)
                print(f"{row['id']}  {title}  {row.get('heading') or row['title']}")
                print(f"  作業場所: {folder}")
                print("  " + _state_line("期限切れ時", row.get("expired_state"))[2:])
                print("  " + _state_line("現在", row.get("shown") or row.get("expired_state"))[2:])
                print(f"  同じ作業先で待つ依頼: {_waiting_here(box, folder)} 件")
                print(f"  結果: {Path(box) / 'results' / (row['job_id'] + '.md')}")
                if title == "解放可能":
                    print(f"  --id {row['id']} --decision release")
        return 0
    except (OSError, ValueError, TimeoutError, runner.ClaimLockBusy, runner.FinishLockError) as error:
        print(f"system jobs {args.action}: {error}", file=sys.stderr)
        return runner.EXIT_FAILED
