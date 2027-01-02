#!/usr/bin/env python3
"""goalie の作法フック実行系（権限制御とは別の判定）。

設計: docs/plans/2026-12-10-hooks-knowledge-statemachine-design.md

    python discipline.py <start|prompt|pre|post|stop|error|end> --client copilot --state <状態フォルダ>
        標準入力にフックの JSON を受け、要るときだけ出力する（Copilot の形）。
    python goalie.py policy ack <種類> --reason "理由"
        作法を省く理由を残す。記録は preToolUse のフックが行い、このコマンド自体は何もしない。

- ① 開始時注入（sessionStart）: このセッションに効く作法と、使えるナレッジ系スキル・マシンを 2KB 以内で渡す
- 台帳（postToolUse）: ナレッジの検索・記録、next_state.py の遷移、ack を、セッションごとの台帳に残す
- N1（postToolUse）: active では、探索で見つからなかったときに確認のヒントを返す
- ③ 終了時検証（preToolUse の goalie job finish / done / report の終わりの報告）: 台帳と報告を突き合わせる（E1〜E5）。
  quiet では止めずに台帳へ残すだけ、active では足りないものを deny で返す（同じ規則は 3 回まで）
- G0: 台帳・job 印・本パックの設定へのツールによる書き込みは、モードにかかわらず止める

対象は、goalie のハブ・目標のフォルダの中と、goalie が渡した依頼のセッションだけ（note_session が見分ける）。
同じフォルダで人が開いたセッションには、止めることも案内も記録もしない。

どんな失敗でも、何も出さずに終了コード 0 で終える（fail-open）。ネットワークには出ない。LLM も呼ばない。
"""
from __future__ import annotations

import argparse
import functools
import glob
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

RUNTIME = Path(__file__).resolve().parent
PACKS = RUNTIME / "setup_assets" / "discipline"
PACK = "discipline"
CLIENTS = ("copilot",)
MODES = ("quiet", "active")
REPORT_MAX = 64 * 1024
OUTPUT_MAX = 32 * 1024
YAML_MAX = 256 * 1024
SCAN_MAX = 60
DETAIL_MAX = 160
PATH_KEYS = ("path", "file_path", "filePath", "filename", "file", "target", "destination", "dest", "new_path",
             "source")
SHELL_KEYS = ("command", "cmd", "script")


# ---------------------------------------------------------------- 設定

@functools.lru_cache(maxsize=1)
def pack() -> dict:
    return json.loads((PACKS / f"{PACK}.pack.json").read_text(encoding="utf-8-sig"))


@functools.lru_cache(maxsize=1)
def rules() -> dict:
    return json.loads((PACKS / f"{PACK}.rules.json").read_text(encoding="utf-8-sig"))


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return default


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def default_state() -> Path:
    if os.environ.get("GOALIE_HOOK_HOME"):
        return Path(os.environ["GOALIE_HOOK_HOME"])
    # system_setup.discipline_state と同じく、稼働中の作法プロファイル・台帳・job 印を
    # 分断しない。旧配置や明示した状態フォルダを無視すると作法ガードが外れ得る。
    if os.environ.get("HOOKPACK_HOME"):
        return Path(os.environ["HOOKPACK_HOME"])
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        base = Path(os.environ["LOCALAPPDATA"])
    else:
        base = Path(os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state"))
    current, legacy = base / "goalie", base / "hookpack"
    return legacy if not (current / "profile.json").is_file() and (legacy / "profile.json").is_file() else current


def load_profile(state: Path) -> dict | None:
    """プロファイルで discipline が有効なら、その設定を返す。無い・壊れている・無効なら None。"""
    data = read_json(state / "profile.json")
    if not isinstance(data, dict):
        return None
    packs = data.get("packs")
    cfg = packs.get(PACK) if isinstance(packs, dict) else None
    if not isinstance(cfg, dict) or cfg.get("enabled") is False:
        return None
    mode = cfg.get("mode", pack().get("default_mode", "quiet"))
    env = data.get("env") if isinstance(data.get("env"), dict) else {}
    return {"mode": mode if mode in MODES else "quiet", "env": env}


# ---------------------------------------------------------------- パスとキー（goalie の runner.py と同じ決め方）

def norm(folder) -> str:
    text = str(Path(folder).resolve()).replace("\\", "/")
    text = text.rstrip("/") or "/"
    return text.lower() if os.name == "nt" else text


def folder_key(folder) -> str:
    return hashlib.sha256(norm(folder).encode("utf-8")).hexdigest()[:24]


def area(state: Path) -> Path:
    return state / PACK


def find_marks(state: Path, cwd: Path) -> tuple[str, list[dict]] | None:
    """カレントフォルダ（とその親）に当たる job 印。印は宛先フォルダのキーの下に job ごとに 1 つ（古い順）。"""
    try:
        here = cwd.resolve()
    except (OSError, RuntimeError):
        return None
    for folder in (here, *here.parents):
        key = folder_key(folder)
        marks = []
        for path in sorted((area(state) / "marks" / key).glob("*.json")):
            mark = read_json(path)
            if isinstance(mark, dict) and mark.get("job_id") == path.stem:
                marks.append(mark)
        if marks:
            marks.sort(key=lambda m: (str(m.get("at") or ""), m["job_id"]))
            return key, marks
    return None


# ---------------------------------------------------------------- このセッションが goalie の依頼のものか
# フォルダのフックは、そこで開いたすべての Copilot セッションで動く。goalie が渡した依頼文の見出しで始まった
# セッションだけを控え、控えの無いセッションには何もしない（同じフォルダで人が開いたセッションを巻き込まない）。

MARKER = re.compile(r"^\[goalie 依頼 ([A-Za-z0-9_-]{1,160})/([1-9][0-9]{0,5})\][ \t]*\r?$", re.M)
MARKER_HEAD = 1000       # 見出しを探す範囲。依頼の本文や、貼り付けた長い文の途中にあるものは数えない
STEP_COMMAND = re.compile(r"(?:goalie|runner)\.py[\"']?\s+(?:job\s+)?step\b")
FATAL_CONTEXTS = ("model_call", "system")


def marker(job_id: str, attempt: int = 1) -> str:
    return f"[goalie 依頼 {job_id}/{attempt}]"


def claim_path(state: Path, job_id: str, sid: str) -> Path:
    return area(state) / "sessions" / job_id / f"{sid}.json"


def claim_session(state: Path, job_id: str, attempt: int, sid: str) -> None:
    path = claim_path(state, job_id, sid)
    data = read_json(path)
    if not isinstance(data, dict) or data.get("attempt") != attempt or data.get("ended"):
        write_json(path, {"job_id": job_id, "attempt": attempt, "session": sid, "at": time.time()})


def claimed(state: Path, mark: dict, sid: str) -> dict | None:
    """このセッションが、この印の依頼（いまの試行）として始まっていれば、その控え。"""
    data = read_json(claim_path(state, mark["job_id"], sid)) if sid else None
    return data if isinstance(data, dict) and data.get("attempt") == mark.get("attempt", 1) else None


def claimed_marks(state: Path, cwd: Path, sid: str) -> tuple[str, list[dict]] | None:
    found = find_marks(state, cwd) if sid else None
    marks = [mark for mark in found[1] if claimed(state, mark, sid)] if found else []
    return (found[0], marks) if marks else None


def note_session(event: str, state: Path, payload: dict) -> None:
    """依頼のセッションの開始・動き・終わりを控える。依頼文の中身は残さない。"""
    sid = explicit_session_id(payload)
    if not sid or load_profile(state) is None:
        return
    text = payload.get("initialPrompt") if event == "start" else payload.get("prompt") if event == "prompt" else None
    hit = MARKER.search(text[:MARKER_HEAD]) if isinstance(text, str) else None
    if hit:
        claim_session(state, hit[1], int(hit[2]), sid)
    ended = ""
    if event in ("end", "error") and payload.get("agentId"):
        return                                   # 子エージェントの終わりは、依頼のセッションの終わりではない
    if event == "end":
        ended = str(payload.get("reason") or "unknown")[:40]
    elif event == "error":
        if payload.get("recoverable") is not False or payload.get("errorContext") not in FATAL_CONTEXTS:
            return
        ended = "error"
    for path in (area(state) / "sessions").glob(f"*/{sid}.json"):
        data = read_json(path)
        if not isinstance(data, dict):
            continue
        if ended:
            write_json(path, {**data, "ended": ended, "ended_at": time.time()})
        elif event != "stop" and data.pop("ended", None):   # 終わった後に続きが動いた（再開した）
            data.pop("ended_at", None)
            write_json(path, data)
        else:
            os.utime(path)


def stop_text(state: Path, payload: dict) -> str:
    """報告しないまま手番が終わるとき、1 回だけ報告を促す。返答待ちと承認待ちは妨げない。"""
    sid = explicit_session_id(payload)
    found = claimed_marks(state, Path(str(payload.get("cwd") or os.getcwd())), sid)
    if not found or payload.get("agentId") or payload.get("stop_hook_active") is True:
        return ""
    import action_approvals
    mark = found[1][-1]
    data = claimed(state, mark, sid)
    if (data is None or data.get("nudged") or action_approvals.stopped(state, sid)
            or action_approvals._live(Path(mark["box"]), mark["job_id"]) is None):
        return ""
    write_json(claim_path(state, mark["job_id"], sid), {**data, "nudged": True})
    return json.dumps({"decision": "block", "reason":
                       f"goalie の依頼 {mark['job_id']} の報告がまだです。残りの作業があれば続け、終わったら渡された手順で報告します。"
                       "操作を止められたなどで続けられないときも、FAILED と理由を書いて報告します。"
                       "利用者の返答や確認を待つときだけ、何もせずに終えます。"}, ensure_ascii=False)


def raw_session_id(payload: dict) -> str:
    return re.sub(r"[^0-9A-Za-z_.-]", "_", str(payload.get("sessionId") or payload.get("session_id") or ""))[:80]


def explicit_session_id(payload: dict) -> str:
    """Do not use an inferred or normalized identity for shared-directory jobs."""
    raw = payload.get("sessionId") or payload.get("session_id")
    return raw if isinstance(raw, str) and re.fullmatch(r"[0-9A-Za-z_.-]{1,80}", raw) and raw not in (".", "..") else ""


def binding_path(state: Path, key: str, mark: dict) -> Path:
    job, attempt = mark["job_id"], mark.get("attempt", 1)
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", job) or job in (".", "..") or type(attempt) is not int or attempt < 1:
        raise ValueError("invalid binding identity")
    return area(state) / "bindings" / key / f"{job}.{attempt}.json"


def binding_matches(state: Path, key: str, mark: dict, sid: str) -> bool:
    if not sid:
        return False
    try:
        data = read_json(binding_path(state, key, mark))
    except (OSError, ValueError):
        return False
    return data == {"job_id": mark["job_id"], "attempt": mark.get("attempt", 1), "session": sid}


def start_options(command: str, cwd: Path, *, confirm=False) -> dict | None:
    """Recognize one actual local worker-start CLI invocation, not text mentioning it."""
    command = command.strip().removeprefix("&").strip()
    if len(command) > SHELL_MAX or re.search(r"[;&|`<>\r\n$%!*?^()]", command):
        return None
    atom = r"""(?:"[^"]*"|'[^']*'|[^"'\s]+)"""
    if not re.fullmatch(atom + r"(?:\s+" + atom + r")*", command):
        return None
    parts = [t[0] for t in tokens(command)]
    if len(parts) < 7:
        return None
    python = parts.pop(0)
    if not INTERPRETER.fullmatch(basename(python)) or (
            Path(python).is_absolute() and Path(python).resolve() != Path(sys.executable).resolve()):
        return None
    if parts and parts[0] == "-B":
        parts.pop(0)
    script = (cwd / parts.pop(0)).resolve()
    if script == Path(__file__).with_name("goalie.py").resolve() and parts[:2] == ["job", "start"]:
        parts = parts[2:]
    elif script == Path(__file__).with_name("runner.py").resolve() and parts[:1] == ["start"]:
        parts = parts[1:]
    else:
        return None
    if confirm:
        if parts.count("--confirm") != 1:
            return None
        parts.remove("--confirm")
    if len(parts) % 2:
        return None
    result = {}
    for k, v in zip(parts[::2], parts[1::2]):
        if k not in ("--dir", "--id", "--box", "--token") or k in result or not v:
            return None
        result[k] = v
    return result if "--id" in result and "--dir" in result else None


def bind_worker(state: Path, key: str, marks: list[dict], payload: dict, cwd: Path, sid: str) -> dict | None:
    """Bind a shared-directory mark after the exact start command succeeds."""
    if not sid or not is_shell(tool_name(payload), tool_args(payload)):
        return None
    args = start_options(command_of(tool_args(payload)), cwd)
    if not args:
        return None
    mark = next((m for m in marks if m.get("explicit_bind") and m.get("hub_worker")
                 and m["job_id"] == args["--id"]), None)
    if not mark:
        return None
    output, failed = tool_output(payload)
    if failed or output.strip() != f"WORKER_STARTED {mark['job_id']}":
        return None
    hub = Path(mark["hub"]).resolve()
    box = Path(mark["box"]).resolve()
    if (cwd / args["--dir"]).resolve() != hub or cwd.resolve() != hub or (
            cwd / args.get("--box", str(hub / ".copilot-jobs"))).resolve() != box:
        return None
    import runner
    meta = runner.job_meta(box, "dispatched", mark["job_id"]) or runner.job_meta(box, "running", mark["job_id"])
    if (meta.get("worker_started") is not True or meta.get("attempt", 1) != mark.get("attempt", 1)
            or runner.scope_error(meta, mark["job_id"], "finish", args.get("--token", ""))):
        return None
    path = binding_path(state, key, mark)
    path.parent.mkdir(parents=True, exist_ok=True)
    identity = {"job_id": mark["job_id"], "attempt": mark.get("attempt", 1), "session": sid}
    # Exclusive create: concurrent/replayed starts cannot take another session’s binding.
    # A partial file after a crash never matches the expected object (fail-closed evidence).
    try:
        with path.open("x", encoding="utf-8") as stream:
            json.dump(identity, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError:
        pass
    return mark if binding_matches(state, key, mark, sid) else None


def pick_mark(state: Path, key: str, marks: list[dict], sid: str, named: str | None = None) -> dict:
    """同じ宛先に振られた job のうち、このセッションのものを決める。

    1. finish / ack が --id で名指しした job
    2. このセッションの台帳が結び付いている job
    3. ほかのセッションの台帳がまだ結び付いていない、いちばん古い job（振った順にセッションが起きる）
    4. いちばん新しい job
    """
    by_id = {m["job_id"]: m for m in marks}
    if named in by_id:
        return by_id[named]
    if len(marks) == 1:
        return marks[0]
    taken = set()
    for path in (area(state) / "ledgers" / key).glob("*.json"):
        data = read_json(path)
        if isinstance(data, dict) and isinstance(data.get("job_id"), str):
            if sid and data.get("session") == sid and data["job_id"] in by_id:
                return by_id[data["job_id"]]
            if data.get("session") != sid:
                taken.add(data["job_id"])
    free = [m for m in marks if m["job_id"] not in taken]
    return free[0] if free else marks[-1]


# ---------------------------------------------------------------- 使えるナレッジ系スキルとマシン

def agent_home(profile: dict) -> Path:
    home = profile["env"].get("agent_home")
    return Path(home) if isinstance(home, str) and home else Path.home() / ".copilot"


def knowledge_skills(profile: dict) -> tuple[list[tuple[str, str]], list[str]]:
    """（使えるスキルと backend、導入済みだが未設定のスキル）。"""
    home = agent_home(profile)
    registry = read_json(home / "skill-registry.json", {})
    configs = registry.get("skill_configs") if isinstance(registry, dict) else None
    configs = configs if isinstance(configs, dict) else {}
    obsidian = configs.get("obsidian-use")
    vault = isinstance(obsidian, dict) and isinstance(obsidian.get("vault"), str) and bool(obsidian["vault"])
    usable, unset = [], []
    for name in rules()["knowledge"]:
        if not (home / "skills" / name / "SKILL.md").is_file():
            continue
        cfg = configs.get(name)
        cfg = cfg if isinstance(cfg, dict) else {}
        # backend=obsidian は書き込み先を 自身または obsidian-use の vault から読むので、store_root を持たない。
        if (any(isinstance(cfg.get(k), str) and cfg[k] for k in ("persona_home", "store_root", "vault", "wiki_root"))
                or (cfg.get("backend") == "obsidian" and vault)):
            backend = cfg.get("backend") if isinstance(cfg.get("backend"), str) else ""
            if not backend and cfg.get("store_root"):
                backend = "folder"
            usable.append((name, backend))
        else:
            unset.append(name)
    return usable, unset


def yaml_top(text: str) -> dict:
    out = {}
    for line in text.splitlines():
        m = re.match(r"^(name|title|description):\s*(.+?)\s*$", line)
        if m and m[1] not in out:
            out[m[1]] = m[2].strip("\"'")
    return out


def terminal_states(workflow: Path) -> set[str]:
    try:
        if workflow.stat().st_size > YAML_MAX:
            return set()
        text = workflow.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return set()
    found, current, in_states = set(), None, False
    for line in text.splitlines():
        if re.match(r"^states:\s*$", line):
            in_states = True
            continue
        if in_states and re.match(r"^\S", line):
            in_states = False
        if not in_states:
            continue
        m = re.match(r"^  ([A-Za-z0-9_.-]+):\s*$", line)
        if m:
            current = m[1]
        elif current and re.match(r"^\s{4,}terminal:\s*true\s*(#.*)?$", line):
            found.add(current)
    return found


def machine_entry(workflow: Path, title: str = "", description: str = "") -> dict:
    if not (title or description):
        try:
            if workflow.stat().st_size <= YAML_MAX:
                top = yaml_top(workflow.read_text(encoding="utf-8-sig", errors="replace"))
                title, description = top.get("title", ""), top.get("description", "")
        except OSError:
            pass
    return {"name": workflow.parent.name, "path": str(workflow), "title": title, "description": description}


def store_machines(store: Path) -> list[dict]:
    out = []
    try:
        children = sorted(p for p in store.iterdir() if p.is_dir() and not p.name.startswith("."))[:SCAN_MAX]
    except OSError:
        return out
    for child in children:
        if (child / "workflow.yaml").is_file():
            out.append(machine_entry(child / "workflow.yaml"))
    return out


def workspace_sources(cwd: Path) -> list[Path]:
    for folder in (cwd, *cwd.parents):
        policy = read_json(folder / "policy.json")
        if isinstance(policy, dict):
            routines = policy.get("routines")
            sources = routines.get("sources") if isinstance(routines, dict) else None
            if isinstance(sources, list):
                return [Path(s) if Path(s).is_absolute() else folder / s for s in sources if isinstance(s, str)]
            return []
    return []


def folder_machines(cwd: Path, mark: dict | None) -> list[dict]:
    """このフォルダで使えるマシン（題と 1 行説明だけ）。重なりは名前で除く。"""
    found: dict[str, dict] = {}
    for entry in store_machines(cwd / ".statemachine"):
        found.setdefault(entry["name"], entry)
    for store in workspace_sources(cwd):
        for entry in store_machines(store):
            found.setdefault(entry["name"], entry)
    if mark and isinstance(mark.get("box"), str):
        index = read_json(Path(mark["box"]) / "routing-index.json", {})
        for item in (index.get("machines") if isinstance(index, dict) else None) or []:
            if isinstance(item, dict) and isinstance(item.get("name"), str) and isinstance(item.get("path"), str):
                found.setdefault(item["name"], machine_entry(Path(item["path"]) / "workflow.yaml",
                                                             str(item.get("title") or ""),
                                                             str(item.get("description") or "")))
    return list(found.values())


# ---------------------------------------------------------------- 台帳

def ledger_path(state: Path, key: str, sid: str) -> Path:
    return area(state) / "ledgers" / key / f"{sid}.json"


def new_ledger(mark: dict, sid: str, cwd: Path, client: str) -> dict:
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    return {**({"explicit_bind": True} if mark.get("explicit_bind") else {}),
            "version": 1, "attempt": mark.get("attempt", 1), "job_id": mark["job_id"], "session": sid, "client": client, "cwd": str(cwd),
            "started": now, "updated": now, "searches": [], "records": [], "writes": 0, "machines": {},
            "acks": [], "denies": {}, "escalated": [], "finish": None, "not_found_hints": [], "summary": []}


def load_ledger(state: Path, key: str, sid: str, mark: dict, cwd: Path, client: str, adopt: bool = False) -> dict:
    """adopt なら、別の job に結び付いていた台帳をこの job に付け替える（finish の --id が正しい）。"""
    data = read_json(ledger_path(state, key, sid))
    if isinstance(data, dict) and data.get("version") == 1 and isinstance(data.get("job_id"), str):
        data.setdefault("not_found_hints", [])
        if mark.get("explicit_bind") and data.get("explicit_bind") is not True:
            return new_ledger(mark, sid, cwd, client)
        if (mark.get("tool_directives") or mark.get("explicit_bind")) and (data["job_id"] != mark["job_id"] or
                                            data.get("attempt", 1) != mark.get("attempt", 1)):
            return new_ledger(mark, sid, cwd, client)
        if data["job_id"] == mark["job_id"]:
            return data
        if adopt:
            data["job_id"] = mark["job_id"]
            return data
    return new_ledger(mark, sid, cwd, client)


def save_ledger(state: Path, key: str, ledger: dict) -> None:
    ledger["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    ledger["summary"] = summary_lines(ledger)
    write_json(ledger_path(state, key, ledger["session"]), ledger)


def cleanup(state: Path) -> None:
    ttl = float(pack().get("ledger_ttl_days", 7)) * 86400
    for path in [*(area(state) / "ledgers").glob("*/*.json"), *(area(state) / "bindings").glob("*/*.json"),
                 *(area(state) / "sessions").glob("*/*.json")]:
        try:
            if time.time() - path.stat().st_mtime > ttl:
                path.unlink()
                if path.parent.parent.name == "sessions":
                    path.parent.rmdir()          # ほかの控えが残っていれば消えない
        except OSError:
            pass


def previous_progress(state: Path, key: str, mark: dict, sid: str) -> str:
    """同じ job の前のセッションが finish せずに終わっていれば、最後に確定したステート。"""
    for path in sorted((area(state) / "ledgers" / key).glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        data = read_json(path)
        if (not isinstance(data, dict) or data.get("session") == sid or data.get("job_id") != mark["job_id"]
                or data.get("finish")):
            continue
        for name, m in (data.get("machines") or {}).items():
            if isinstance(m, dict) and m.get("state") and not m.get("terminal"):
                return f"{name} は {m['state']} まで確定（前のセッションは finish せずに終了）"
    return ""


def summary_lines(ledger: dict) -> list[str]:
    """goalie が結果に写す「作業の記録」の行。判定はここだけが持つ。"""
    def skills(items):
        return "、".join(dict.fromkeys(i["skill"] for i in items)) or "なし"

    lines = [f"- ナレッジの検索: {skills(ledger['searches'])}", f"- ナレッジの記録: {skills(ledger['records'])}"]
    machines = []
    for name, m in ledger["machines"].items():
        where = "終端まで" if m.get("terminal") else f"最後のステート {m.get('state') or '未開始'}"
        machines.append(f"{name}（{where}）")
    lines.append(f"- マシン: {'、'.join(machines) or 'なし'}")
    for ack in ledger["acks"]:
        lines.append(f"- 省いた理由（{ack['kind']}）: {ack['reason']}")
    finish = ledger.get("finish")
    if finish is None:
        lines.append("- 作法の確認: finish の前の確認を通っていません")
    elif finish.get("violations"):
        for v in finish["violations"]:
            lines.append(f"- 作法の確認: {v}")
    else:
        lines.append("- 作法の確認: 問題なし")
    for rule in ledger["escalated"]:
        lines.append(f"- 作法違反（上限を超えたので止めずに通した）: {rule}")
    if hints := ledger.get("not_found_hints"):
        targets = "、".join(hint["target"] for hint in hints)
        lines.append(f"- 「無い」早合点の注意（N1）: {targets}")
    return lines


# ---------------------------------------------------------------- ツール入力

def tool_name(payload: dict) -> str:
    name = str(payload.get("toolName") or payload.get("tool_name") or "")
    return name.lower().rsplit("/", 1)[-1].rsplit(".", 1)[-1]


def tool_args(payload: dict) -> dict:
    raw = payload.get("toolArgs", payload.get("tool_input", payload.get("toolInput", {})))
    if isinstance(raw, str):
        try:
            raw = json.loads(raw) if raw.strip() else {}
        except ValueError:
            return {"_raw": raw}
    return raw if isinstance(raw, dict) else {"_raw": str(raw)}


def command_of(args: dict) -> str:
    for key in SHELL_KEYS:
        if isinstance(args.get(key), str):
            return args[key]
    return ""


def tool_output(payload: dict) -> tuple[str, bool]:
    """（出力の文字列、失敗したか）。"""
    resp = payload.get("toolResult", payload.get("tool_response", payload.get("toolResponse", "")))
    failed = False
    if isinstance(resp, dict):
        failed = (resp.get("resultType") in ("failure", "denied") or resp.get("success") is False
                  or resp.get("exitCode", resp.get("exit_code", 0)) not in (None, 0, "0"))
        text = resp.get("textResultForLlm") or resp.get("output") or resp.get("stdout") or resp.get("result") or ""
        if not isinstance(text, str):
            text = json.dumps(text, ensure_ascii=False)
    else:
        text = str(resp or "")
    return text[:OUTPUT_MAX], failed


def path_args(args: dict) -> list[str]:
    paths = [str(args[k]) for k in PATH_KEYS if isinstance(args.get(k), str) and args.get(k)]
    for key in ("paths", "files"):
        if isinstance(args.get(key), list):
            paths += [str(x) for x in args[key] if isinstance(x, str)]
    for key in ("patch", "input", "_raw"):
        if isinstance(args.get(key), str):
            paths += re.findall(r"^\*\*\* (?:Add|Update|Delete) File:\s*(.+?)\s*$", args[key], re.M)
    return paths


def is_write(name: str, args: dict) -> bool:
    if name == "str_replace_editor":
        return str(args.get("command") or "") != "view"
    return name in rules()["write_tools"]


def is_shell(name: str, args: dict) -> bool:
    return name in rules()["shell_tools"] or (bool(command_of(args)) and name not in rules()["write_tools"])


def flat(text: str) -> str:
    text = text.replace("\\", "/")
    return text.lower() if os.name == "nt" else text


# ---------------------------------------------------------------- シェルのコマンドを読む
# 判定は「どのプログラムが、どの引数で起きるか」で行う。echo の引数やコメントに名前が出ただけのものは数えない。

SHELL_MAX = 64 * 1024
TOKEN_MAX = 400
INTERPRETER = re.compile(r"(?:python[0-9.]*w?|py)(?:\.exe)?", re.I)
SUBSHELLS = {"bash", "sh", "zsh", "dash", "cmd", "powershell", "pwsh"}
WRAPPERS = {"env", "command", "exec", "time", "nohup", "sudo", "call", "&", "."}
RUNNERS = {"uv", "poetry", "pipx", "pdm", "hatch", "rye"}
INLINE = {"-c", "-command", "/c", "/k", "-encodedcommand"}


def split_segments(text: str) -> list[str]:
    """引用の外の ; | & && || 改行で、1 つずつのコマンドに分ける。"""
    out, buf, quote, i = [], [], None, 0
    while i < len(text):
        c = text[i]
        if quote:
            buf.append(c)
            if c == quote:
                quote = None
        elif c in "\"'":
            quote = c
            buf.append(c)
        elif c in ";|&\n":
            out.append("".join(buf))
            buf = []
            if text[i:i + 2] in ("&&", "||"):
                i += 1
        else:
            buf.append(c)
        i += 1
    out.append("".join(buf))
    return [s for s in out if s.strip()]


def tokens(segment: str) -> list[tuple[str, int, int]]:
    """（引用を外した値、始まり、終わり）。バックスラッシュは Windows のパスのためそのまま残す。"""
    out, i, n = [], 0, len(segment)
    while i < n and len(out) < TOKEN_MAX:
        if segment[i].isspace():
            i += 1
            continue
        start, value = i, []
        while i < n and not segment[i].isspace():
            c = segment[i]
            if c in "\"'":
                j = segment.find(c, i + 1)
                j = n if j < 0 else j
                value.append(segment[i + 1:j])
                i = j + 1
            else:
                value.append(c)
                i += 1
        out.append(("".join(value), start, min(i, n)))
    return out


def basename(token: str) -> str:
    return re.split(r"[\\/]", token)[-1].lower()


def programs(command: str, depth: int = 0):
    """コマンドの中で実際に起きるもの: （そのコマンドの文字列、起きるスクリプトかプログラムの始まりと終わり）。

    python などのインタープリタなら、その後ろのスクリプトを指す（-c と -m は数えない）。
    bash -c / powershell -Command / cmd /c は、中の文字列を同じように読む。
    """
    for segment in split_segments(command[:SHELL_MAX]):
        toks = tokens(segment)
        i = 0
        while i < len(toks):
            value = toks[i][0]
            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", value) or value.lower() in WRAPPERS:
                i += 1
            elif value.lower() in RUNNERS and i + 1 < len(toks) and toks[i + 1][0] == "run":
                i += 2
            else:
                break
        if i >= len(toks):
            continue
        name = basename(toks[i][0])
        if re.sub(r"\.exe$", "", name) in SUBSHELLS:
            if depth < 2:
                for j in range(i + 1, len(toks) - 1):
                    if toks[j][0].lower() in INLINE:
                        inner = toks[j + 1][0] if j + 2 == len(toks) else segment[toks[j + 1][1]:]
                        yield from programs(inner, depth + 1)
                        break
            continue
        if INTERPRETER.fullmatch(name):
            j = i + 1
            while j < len(toks) and toks[j][0].startswith("-"):
                if toks[j][0] in ("-c", "-m"):
                    j = len(toks)
                    break
                j += 2 if toks[j][0] in ("-X", "-W") else 1
            if j >= len(toks):
                continue
            i = j
        yield segment, toks[i][1], toks[i][2]


def invoked(command: str, pattern: str) -> tuple[re.Match, str] | None:
    """pattern が、実際に起きるスクリプト（プログラム）の位置から当たるなら（当たり、そのコマンドの文字列）。"""
    for segment, start, end in programs(command):
        for m in re.finditer(pattern, segment):
            if start <= m.start() < end:
                return m, segment
    return None


SETUP_MODULE = re.compile(
    r"""\b(?:python[\d.]*w?|py)(?:\.exe)?["']?\s+(?:-\S+\s+)*?"""
    r"""(?:-m\s*["']?(?:(?:setup_wizard|system_setup)\b|goalie["']?\s+["']?system["']?\s+["']?setup\b)"""
    r"""|-c\s.*?\b(?:setup_wizard|system_setup)\b)""", re.I | re.S)
INSTALL_MODULE = re.compile(
    r"""\b(?:python[\d.]*w?|py)(?:\.exe)?["']?\s+(?:-\S+\s+)*?"""
    r"""(?:-m\s*["']?(?:goalie\.)?install\b|-c\s.*?\b(?:import|from)\s+(?:[\w.]+\s*,\s*)*install\b)""", re.I | re.S)


def runs_goalie_install(command: str, cwd: Path) -> bool:
    """goalie の install.py を起こすコマンドか。install.py はほかのツールにもあるので、場所で見分ける。"""
    def goalie(folder: Path) -> bool:
        return basename(os.path.normpath(str(folder))) == "goalie"

    def moved(base: Path, raw: str) -> Path:
        return Path(raw) if Path(raw).is_absolute() else base / raw

    bases = [cwd]
    for segment in split_segments(command):
        toks = [value for value, _, _ in tokens(segment)]
        if len(toks) > 1 and toks[0].lower() in CD:
            target = toks[2] if toks[1].lower() == "/d" and len(toks) > 2 else toks[1]
            bases.append(moved(bases[-1], target))
            continue
        if any(goalie(base) for base in bases) and INSTALL_MODULE.search(segment):
            return True
        for inner, start, _ in programs(segment):
            script = tokens(inner[start:])[0][0].replace("\\", "/")
            if basename(script) == "install.py" and any(goalie(moved(base, script).parent) for base in bases):
                return True
        # bash -c "cd tools/goalie && python install.py" のように、中で移動するもの。
        if toks and re.sub(r"\.exe$", "", basename(toks[0])) in SUBSHELLS:
            for index, value in enumerate(toks[:-1]):
                if value.lower() in INLINE and runs_goalie_install(" ".join(toks[index + 1:]), bases[-1]):
                    return True
    return False


def runs_setup(command: str) -> bool:
    """初期設定（goalie system setup）を起こすコマンドか。引数や文に名前が出ただけのものは数えない。"""
    for segment, start, _ in programs(command):
        words = [value.lower() for value, _, _ in tokens(segment[start:])]
        name = basename(words[0]) if words else ""
        # setup_wizard.py は廃止したが、更新前に配置したコピーには残っていて動く。
        if name in ("setup_wizard.py", "system_setup.py"):
            return True
        if name in ("goalie", "goalie.py", "goalie.cmd") and words[1:3] == ["system", "setup"]:
            return True
    return any(SETUP_MODULE.search(segment) for segment in split_segments(command))


def runs_confirm_release(command: str) -> bool:
    """goalie posts check の --confirm-release 適用を起こすコマンドか。引数や文に名前が出ただけのものは数えない。"""
    for segment, start, _ in programs(command):
        words = [value.lower() for value, _, _ in tokens(segment[start:])]
        name = basename(words[0]) if words else ""
        if name not in ("goalie", "goalie.py", "goalie.cmd"):
            continue
        rest, i = [], 0
        raw = words[1:]
        while i < len(raw):
            if raw[i] == "--dir" and i + 1 < len(raw):
                i += 2
            elif raw[i].startswith("--dir="):
                i += 1
            else:
                rest.append(raw[i])
                i += 1
        # argparse は一意に決まる省略形（--confirm-rel 以降）も受け付ける。--confirm-rec…（再受理）は対象外。
        if rest[:2] == ["posts", "check"] and any(word.startswith("--confirm-rel") for word in rest):
            return True
    return False


# ---------------------------------------------------------------- G0
# 台帳・job 印・設定を、ツールで書き換えさせない。ここは作法の「うっかり」を止める柵で、
# 任意のコードを実行できる相手への防壁ではない。それでも、よくある迂回（~・環境変数・相対パス・cd・
# python -c などのインライン）はふさぐ。シェルのコマンドがこれらに触れるなら、読むだけでも止める。

DENY_G0 = "作法の台帳・job 印・設定は、ツールで変えられません（読むだけならファイルを開くツールを使う）。"
G0_MARKERS = re.compile(r"GOALIE_HOOK_HOME|HOOKPACK_HOME|\.copilot-jobs[\\/]+evidence\b|discipline[\\/]+(?:marks|ledgers|bindings)\b|discipline\.(?:rules|pack)\.json"
                        # 人とウィザードが書くハブの設定（自動更新の有効化と出所の記録）
                        r"|\.goalie[\\/]+config[\\/]+(?:goalie|auto-update-source)\.json", re.I)
VARIABLE = re.compile(r"\$\{(?:env:)?(\w+)\}|\$(?:env:)?(\w+)|%(\w+)%", re.I)
PIECE_SPLIT = re.compile(r"[\s'\"=,()<>;|&`+\[\]{}]+")
CD = {"cd", "pushd", "chdir", "set-location", "sl"}


def protected_roots(state: Path) -> list[str]:
    return [norm(state), norm(PACKS), norm(Path(__file__))]


def expand(text: str) -> str:
    """$VAR・${VAR}・$env:VAR・%VAR% と、語頭の ~ を、このプロセスの環境で展開する。"""
    nt = os.name == "nt"
    env = {k.upper(): v for k, v in os.environ.items()} if nt else dict(os.environ)
    home = str(Path.home())

    def variable(m: re.Match) -> str:
        name = next(g for g in m.groups() if g)
        value = env.get(name.upper() if nt else name)
        if value is None and name.upper() in ("HOME", "USERPROFILE"):
            value = home
        return value if value is not None else m.group(0)

    text = VARIABLE.sub(variable, text)
    return re.sub(r"(?:^|(?<=[\s\"'=(,;|&:]))~(?=[\\/\s\"']|$)", lambda _: home, text, flags=re.M)


def inside(target: Path, roots: list[str]) -> bool:
    try:
        path = norm(target)
    except (OSError, RuntimeError, ValueError):
        return False
    return any(path == root or path.startswith(root.rstrip("/") + "/") for root in roots)


def shell_targets(text: str, cwd: Path):
    """コマンドの語を、カレントと cd 先を起点にパスとして解いたもの（* ? はファイルに当てて展開する）。"""
    bases, count = [cwd], 0
    for segment in split_segments(text):
        toks = tokens(segment)
        if len(toks) > 1 and toks[0][0].lower() in CD:
            raw = toks[1][0]
            bases.append(Path(raw) if Path(raw).is_absolute() else bases[-1] / raw)
        for value, _, _ in toks:
            for piece in PIECE_SPLIT.split(value):
                if not piece or "://" in piece or len(piece) > 1024:
                    continue
                count += 1
                if count > TOKEN_MAX:
                    return
                for base in bases:
                    target = Path(piece) if Path(piece).is_absolute() else base / piece
                    yield target
                    if any(c in piece for c in "*?"):
                        for hit in glob.glob(str(target))[:50]:
                            yield Path(hit)


def g0(state: Path, cwd: Path, name: str, args: dict) -> str | None:
    roots = protected_roots(state)
    if is_shell(name, args):
        command = expand(command_of(args)[:SHELL_MAX])
        # ウィザードは人が実行する。ツールから再実行できると、自動更新の出所の記録を書き換えられる。
        if runs_setup(command):
            return "初期設定ウィザードは人が実行します（自動更新の出所の記録をツールで書き換えないため）。"
        if runs_goalie_install(command, cwd):
            return "goalie の導入・更新（install.py）は人が実行します（動いている goalie とスキルをツールで入れ替えないため）。"
        # 確認番号は候補集合の同一性を束縛するだけで、人の承認ではない。共有に戻す適用は人が実行する。
        if runs_confirm_release(command):
            return "共有に戻す適用は人が実行します。確認番号は候補の同一性を確かめるもので、人の承認の代わりにはなりません。"
        text = flat(command)
        if (any(root in text for root in roots) or G0_MARKERS.search(command) or inside(cwd, roots)
                or any(inside(target, roots) or G0_MARKERS.search(str(target))
                       for target in shell_targets(command, cwd))):
            return DENY_G0
        return None
    if not is_write(name, args):
        return None
    for raw in path_args(args):
        raw = expand(raw)
        target = Path(raw) if Path(raw).is_absolute() else cwd / raw
        if G0_MARKERS.search(str(target)) or inside(target, roots):
            return DENY_G0
    return None


# ---------------------------------------------------------------- ack

ACK = re.compile(r"\back\s+(?P<kind>[A-Za-z-]+)\s+--reason(?:\s+|=)(?:\"(?P<dq>[^\"]*)\"|'(?P<sq>[^']*)'|(?P<bare>.+))")


def parse_ack(command: str) -> tuple[str, str] | None:
    m = ACK.search(command)
    if not m:
        return None
    reason = m["dq"] if m["dq"] is not None else m["sq"] if m["sq"] is not None else (m["bare"] or "")
    return m["kind"], reason.strip()


def ack_error(kind: str, reason: str) -> str | None:
    if kind not in rules()["ack_kinds"]:
        return f"ack の種類は {' / '.join(rules()['ack_kinds'])} のどれかです。"
    if len(reason) < int(rules()["ack_min_reason"]):
        return f"ack の理由を {rules()['ack_min_reason']} 字以上で書いてください。"
    return None


# ---------------------------------------------------------------- 台帳への記録（postToolUse）

def match_skill(command: str, kind: str) -> str | None:
    """スキルのスクリプトが実際に起きたときだけ。echo の引数や python -c の中、--help は数えない。"""
    for skill, patterns in rules()["knowledge"].items():
        for p in patterns[kind]:
            hit = invoked(command, p)
            if hit and not re.search(r"(?:^|\s)(?:--help|-h)(?=\s|$)", hit[1][hit[0].start():]):
                return skill
    return None


def machine_name(raw: str) -> tuple[str, Path | None]:
    raw = raw.strip("\"'")
    if "/" in raw or "\\" in raw or raw.endswith((".yaml", ".yml")):
        p = Path(raw)
        if p.name in ("workflow.yaml", "workflow.yml"):
            return p.parent.name, p
        if p.suffix in (".yaml", ".yml"):
            return p.stem, p
        return p.name, p / "workflow.yaml"
    return raw, None


def first_json(text: str):
    start = text.find("{")
    if start < 0:
        return None
    try:
        return json.JSONDecoder().raw_decode(text[start:])[0]
    except ValueError:
        return None


def first_token(text: str) -> str:
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("<"):
            return line if re.fullmatch(r"[A-Za-z0-9_.-]+", line) else ""
    return ""


def workflow_for(name: str, path: Path | None, cwd: Path, machines: list[dict]) -> Path | None:
    if path is not None:
        return path if path.is_absolute() else cwd / path
    for entry in machines:
        if entry["name"] == name:
            return Path(entry["path"])
    candidate = cwd / ".statemachine" / name / "workflow.yaml"
    return candidate if candidate.is_file() else None


def record_next_state(ledger: dict, command: str, output: str, failed: bool, cwd: Path, mark: dict) -> None:
    hit = invoked(command, rules()["next_state"])
    if not hit or hit[0]["machine"].startswith("-"):
        return
    m, command = hit   # 以降の判定は、next_state.py を起こしたコマンドの中だけで見る
    name, path = machine_name(m["machine"])
    entry = ledger["machines"].setdefault(name, {"state": "", "terminal": False, "via": "next_state",
                                                 "inputs_missing": None, "history": []})
    if "--inputs" in command:
        data = first_json(output)
        if isinstance(data, dict) and isinstance(data.get("missing"), list):
            entry["inputs_missing"] = bool(data["missing"])
        return
    if failed or "--state-check" in command or "--state-judge" in command:
        return
    nxt = ""
    if "--initial-state" in command:
        nxt = first_token(output)
    elif re.search(r"--state(?:\s|=)", command):
        if "--auto-eval" in command and output.strip() != "TERMINAL":
            data = first_json(output)
            if isinstance(data, dict):
                if data.get("auto_advance") and isinstance(data.get("next_state"), str):
                    nxt = data["next_state"]
                elif isinstance(data.get("resolved"), str):
                    nxt = data["resolved"]
        else:
            nxt = first_token(output)
    if not nxt or nxt == "NONE":
        return
    if nxt == "TERMINAL":
        entry["terminal"] = True
        return
    entry["state"] = nxt
    entry["history"] = (entry["history"] + [nxt])[-20:]
    workflow = workflow_for(name, path, cwd, folder_machines(cwd, mark))
    if workflow is not None and nxt in terminal_states(workflow):
        entry["terminal"] = True


def record_harness(ledger: dict, command: str, output: str, failed: bool) -> None:
    hit = invoked(command, rules()["harness"])
    if not hit:
        return
    name, _ = machine_name(hit[0]["machine"])
    entry = ledger["machines"].setdefault(name, {"state": "", "terminal": False, "via": "harness",
                                                 "inputs_missing": None, "history": []})
    entry["via"] = "harness"
    if not failed and re.search(r"(?m)^\s*TERMINAL\s*$|\bTERMINAL\b", output):
        entry["terminal"] = True


def probe_target(command: str) -> str | None:
    """単独の探索だけを拾う。ラッパーの中身も同じ規則で確かめる。"""
    if len(command) > SHELL_MAX:
        return None
    wrapper = re.fullmatch(rules()["not_found_wrapper"], command)
    if wrapper:
        command = wrapper["script"] or wrapper["exec"]
    probe = re.fullmatch(rules()["not_found_probe"], command)
    if not probe:
        return None
    # cmd の type はファイル表示。拡張子のある対象は探索とみなさない（python3.12 や node.exe は除く）
    if command.split(None, 1)[0].lower() == "type" and re.search(
            rules()["not_found_type_file"], probe["target"], re.I):
        return None
    return probe["target"]


def not_found_hint(ledger: dict, target: str, output: str, failed: bool) -> str | None:
    rule = pack()["rules"].get("N1") or {}
    if rule.get("event") != "post":
        return None
    if not failed and output.strip() and not re.search(rules()["not_found_output"], output, re.I):
        return None
    hints = ledger["not_found_hints"]
    limit = int(rule.get("max_hints", 3))
    if len(hints) >= limit or any(hint["target"].casefold() == target.casefold() for hint in hints):
        return None
    hints.append({"target": target, "at": time.strftime("%Y-%m-%dT%H:%M:%S")})
    return (f"[作法 N1] 「{target}」が見つからない結果だけで「無い／使えない」と決めず、"
            "このシェルと普段のシェルの PATH の違い、既知の配置場所（例: ~/.local/bin）、"
            "ナレッジ検索を確認してから判断してください。")


def on_post(ledger: dict, payload: dict, cwd: Path, mark: dict, mode: str) -> str | None:
    name, args = tool_name(payload), tool_args(payload)
    output, failed = tool_output(payload)
    if is_shell(name, args):
        command = command_of(args)
        for item in mark.get("tool_directives", []):
            hit = next((hit for pattern in item.get("detect", []) if (hit := invoked(command, pattern))), None)
            if hit:
                if item.get("dry_run") and not all(arg in hit[1].split() for arg in item.get("dry_run_args") or []):
                    continue
                ledger.setdefault("tool_evidence", []).append(dict(
                    name=item["name"], ok=not failed, at=time.strftime("%Y-%m-%dT%H:%M:%S"),
                    command_sha256=hashlib.sha256(hit[1].encode()).hexdigest(),
                    output_lines=len(output.splitlines())))
        target = probe_target(command)
        if not failed:
            for kind, bucket in (("search", "searches"), ("record", "records")):
                skill = match_skill(command, kind)
                if skill:
                    ledger[bucket].append({"skill": skill, "at": time.strftime("%Y-%m-%dT%H:%M:%S")})
        record_next_state(ledger, command, output, failed, cwd, mark)
        record_harness(ledger, command, output, failed)
        if not (target or re.search(rules()["read_shell"], command) or match_skill(command, "search")
                or re.search(rules()["next_state"], command) or re.search(rules()["finish"], command)
                or re.search(rules()["ack"], command)):
            ledger["writes"] += 1
        if target and mode == "active":
            return not_found_hint(ledger, target, output, failed)
    elif is_write(name, args):
        ledger["writes"] += 1
    return None


# ---------------------------------------------------------------- ③ 終了時検証（E1〜E5）

def option(command: str, name: str) -> str | None:
    m = re.search(rf"{name}(?:\s+|=)(?:\"([^\"]*)\"|'([^']*)'|(\S+))", command)
    if not m:
        return None
    return next(g for g in m.groups() if g is not None)


def report_text(command: str, cwd: Path) -> str:
    parts = []
    note = option(command, "--note")
    if note:
        parts.append(note)
    path = option(command, "--report-file")
    if path:
        target = Path(path) if Path(path).is_absolute() else cwd / path
        try:
            with target.open(encoding="utf-8-sig", errors="replace") as f:
                parts.append(f.read(REPORT_MAX))
        except OSError:
            pass
    return "\n".join(parts)


def report_line(report: str, key: str) -> str | None:
    pattern = re.compile(rules()[key])
    for line in report.splitlines():
        if m := pattern.match(line):
            return m["text"].strip()
    return None


def mentioned(line: str, names) -> set[str]:
    out = set()
    for name in names:
        if re.search(rf"(?<![A-Za-z0-9_.-]){re.escape(name)}(?![A-Za-z0-9_.-])", line):
            out.add(name)
    return out


def observed(ledger, item, terminal=False):
    if item["kind"] == "statemachine":
        machine = ledger["machines"].get(item["name"], {})
        return machine.get("terminal") if terminal else bool(machine.get("history"))
    return any(row["name"] == item["name"] and row["ok"] for row in ledger.get("tool_evidence", []))


def ticket_finish(command: str, candidates) -> dict | None:
    """report の目印が終わりの報告なら（依頼 ID、ok/failed、報告の本文）。それ以外は None。"""
    ticket = option(command, "--ticket")
    if not ticket or not candidates:
        return None
    import report_ticket
    for mark in candidates[1]:
        if not mark.get("box"):
            continue
        box = Path(mark["box"])
        record = report_ticket.lookup(box, ticket)
        if not record or record.get("kind") != "finish" or record.get("job_id") != mark["job_id"]:
            continue
        try:
            with report_ticket.answer_file(box, record["job_id"], ticket).open(encoding="utf-8-sig", errors="replace") as f:
                lines = f.read(REPORT_MAX).strip().splitlines()
        except OSError:
            lines = []
        head = lines[0].strip().upper() if lines else ""
        return {"job_id": record["job_id"], "status": "failed" if head == "FAILED" else "ok",
                "report": "\n".join(lines[1:])}
    return None


def check_finish(ledger: dict, command: str, cwd: Path, mark: dict, profile: dict,
                 ticketed: dict | None = None) -> list[str]:
    """足りないもの（規則 ID と、通る方法を 1 行で）。"""
    if mark.get("steps"):
        return []   # 1 手ずつ渡す依頼は goalie の job step が手順を確かめる。判定を二重に持たない
    usable, _ = knowledge_skills(profile)
    usable_names = [n for n, _ in usable]
    report = ticketed["report"] if ticketed else report_text(command, cwd)
    acks = {a["kind"] for a in ledger["acks"]}
    status = (ticketed["status"] if ticketed else option(command, "--status")) or "ok"
    missing = []
    if status == "ok":
        for item in mark.get("tool_directives", []):
            name = item["name"]
            if item["required"] and (not observed(ledger, item, True) or "tool-unusable" in acks or
                                     not re.search(r"^ツール[:：][ \t]*" + re.escape(name) + r"(?=[\s（(]|$)", report, re.M)):
                missing.append(f"T2 {name} の証拠と報告のツール行が必要です")
    if mark.get("knowledge", True) and usable_names:
        if not ledger["searches"] and "knowledge-skip" not in acks:
            missing.append("E1 ナレッジを検索していません（" + "・".join(usable_names)
                           + " で検索するか、ack knowledge-skip で理由を残す）")
        line = report_line(report, "report_knowledge")
        if line is None:
            missing.append("E2 報告に「ナレッジ:」の行がありません（使ったスキルと要点、記録しなければ「記録なし」）")
        elif not re.search(rules()["record_none"], line) and "record-none" not in acks:
            if re.search(rules()["record_claim"], line):
                named = mentioned(line, rules()["knowledge"]) or set(rules()["knowledge"])
                if not any(r["skill"] in named for r in ledger["records"]):
                    missing.append("E2 記録したと書いていますが、記録のコマンドが見当たりません"
                                   "（記録するか、「記録なし」に直す）")
            else:
                missing.append("E2 「ナレッジ:」の行に、記録したか「記録なし」かがありません")
    machines = folder_machines(cwd, mark)
    ran = set(ledger["machines"])
    named = mark.get("machine") if isinstance(mark.get("machine"), str) and mark.get("machine") else None
    machine_line = report_line(report, "report_machine")
    if named:
        done = ledger["machines"].get(named, {}).get("terminal")
        if not done and "sm-skip" not in acks:
            last = ledger["machines"].get(named, {}).get("state")
            if not (status == "failed" and last and machine_line and last in machine_line):
                missing.append(f"E3 指名の {named} が終端まで回っていません（回し切るか、途中でやめたなら --status failed と"
                               "最後のステートを報告に書く、使わないなら ack sm-skip）")
    if machine_line is not None:
        known = {m["name"] for m in machines} | ran | ({named} if named else set())
        said = mentioned(machine_line, known)
        unrun = said - ran - ({named} if named and "sm-skip" in acks else set())
        if unrun or (ran and not said & ran):
            missing.append("E4 報告の「マシン:」が、回したマシンと合いません（回した: "
                           + ("、".join(sorted(ran)) or "なし") + "）")
    if not ran and not machines and not named:
        if not re.search(rules()["report_candidate"], report) and "sm-none" not in acks:
            missing.append("E5 このフォルダにマシンがありません。繰り返す仕事なら報告に「作成候補」を書く"
                           "（繰り返さないなら ack sm-none）")
    return missing


def deny_reason(missing: list[str]) -> str:
    lines = missing[:3]
    if len(missing) > 3:
        lines[-1] += f" ほか {len(missing) - 3} 件"
    return "\n".join(lines)


# ---------------------------------------------------------------- 入口

def ack_command() -> str:
    return f'"{sys.executable}" "{Path(__file__).resolve().with_name("goalie.py")}" policy ack <種類> --reason "…"'


def start_text(state: Path, profile: dict, cwd: Path, found, sid: str) -> str:
    usable, unset = knowledge_skills(profile)
    key, mark = found if found else (None, None)
    lines = []
    if mark and mark.get("steps"):
        return (f"[作業の作法] job {mark['job_id']}（宛先 {cwd.name}）\n"
                "- この依頼は goalie が 1 手ずつ渡す。job step の出力に従い、「この依頼は終わりました」と出るまで続ける")
    if mark:
        lines.append(f"[作業の作法] job {mark['job_id']}（宛先 {cwd.name}）")
    elif usable:
        lines.append("[作業の作法]")
    if mark and mark.get("injection"):
        lines.append(mark["injection"])
    if usable and (not mark or mark.get("knowledge", True)):
        names = "、".join(f"{n}（{b}）" if b else n for n, b in usable)
        tail = f"。{'・'.join(unset)} は未設定なので省く" if unset else ""
        lines.append(f"- 書き込む前に、ナレッジを検索する: {names}{tail}")
    if not mark:
        return "\n".join(lines) if len(lines) > 1 else ""
    machines = folder_machines(cwd, mark)
    limit = int(rules().get("machines_max", 5))
    if machines:
        shown = "、".join(f"{m['name']}（{(m['description'] or m['title'])[:40]}）" if (m["description"] or m["title"])
                         else m["name"] for m in machines[:limit])
        more = f" ほか {len(machines) - limit} 件" if len(machines) > limit else ""
        lines.append(f"- このフォルダのマシン: {shown}{more}")
    if mark.get("machine"):
        lines.append(f"  依頼の指名: {mark['machine']} → statemachine-use の実行モードで回す")
    lines.append(f"- 使わない・記録しないときは、理由を 1 行で残す: {ack_command()}"
                 f"（種類は {' / '.join(rules()['ack_kinds'])}）")
    lines.append("- 完了は、依頼文の手順どおりの報告 1 回。報告に「ナレッジ:」「マシン:」の行を入れる")
    progress = previous_progress(state, key, mark, sid)
    if progress:
        lines.append(f"- 前回の残り: {progress}")
    return fit("\n".join(lines), int(pack().get("inject_max_bytes", 2048)))


def fit(text: str, limit: int) -> str:
    data = text.encode("utf-8")
    if len(data) <= limit:
        return text
    return data[:limit - 3].decode("utf-8", "ignore").rsplit("\n", 1)[0] + "\n…"


def deny(reason: str) -> str:
    return json.dumps({"permissionDecision": "deny", "permissionDecisionReason": reason}, ensure_ascii=False)


def guided(state: Path, mark: dict, sid: str) -> bool:
    """このセッションへの作法の案内を済みにする。まだだったなら真。"""
    data = claimed(state, mark, sid)
    if data is None or data.get("guided"):
        return False
    write_json(claim_path(state, mark["job_id"], sid), {**data, "guided": True})
    return True


def managed_hub(state: Path, cwd: Path) -> bool:
    """Scheduler starts in the same hub; the worker prompt supplies skill guidance."""
    import runner
    configured = runner.discipline_state(cwd / runner.BOX_NAME)
    return configured is not None and configured.resolve() == state.resolve()


def run_hook(event: str, client: str, state: Path, payload: dict, managed: bool = False) -> str:
    """managed は goalie のハブ・目標のフォルダの中か。その外では、goalie の依頼のセッションだけを扱う。"""
    profile = load_profile(state)
    if profile is None:
        return ""
    note_session(event, state, payload)
    if event == "stop":
        return stop_text(state, payload)
    if event in ("prompt", "end", "error"):
        return ""
    cwd = Path(str(payload.get("cwd") or os.getcwd()))
    name, args = tool_name(payload), tool_args(payload)
    candidates = find_marks(state, cwd)
    session = explicit_session_id(payload)
    if event == "pre" and (managed or (candidates and any(claimed(state, m, session) for m in candidates[1]))):
        why = g0(state, cwd, name, args)
        if why:
            return deny(why)
    if event == "start":
        cleanup(state)
    command = command_of(args) if event == "pre" and is_shell(name, args) else ""
    ack_hit = invoked(command, rules()["ack"]) if command else None
    finish_hit = invoked(command, rules()["finish"]) if command and not ack_hit else None
    ticketed = None
    if finish_hit and finish_hit[0].groupdict().get("action") == "report":
        # report は目印が種類を決める。終わりの報告だけを完了として確かめる（振る・選ぶは対象外）。
        ticketed = ticket_finish(finish_hit[1], candidates)
        if ticketed is None:
            finish_hit = None
    named = ticketed["job_id"] if ticketed else (option(finish_hit[1], "--id") if finish_hit else None)
    worked = named or (option(command, "--id") if STEP_COMMAND.search(command) else None)
    if event == "pre" and candidates and session and worked:
        # 見出しを読めなかったセッションでも、依頼を名指しした goalie のコマンドで見分ける。
        for m in candidates[1]:
            if m["job_id"] == worked and not m.get("explicit_bind"):
                claim_session(state, worked, m.get("attempt", 1), session)
    sid = raw_session_id(payload)
    found = mark = None
    if candidates:
        key, marks = candidates
        explicit = [m for m in marks if m.get("explicit_bind")]
        legacy = [m for m in marks if not m.get("explicit_bind") and claimed(state, m, session)]
        bound_sid = explicit_session_id(payload)
        if event == "pre" and explicit:
            confirm = start_options(command, cwd, confirm=True)
            final_ok = finish_hit and (ticketed["status"] if ticketed else option(finish_hit[1], "--status")) == "ok"
            protected_job = confirm.get("--id") if confirm else (named if final_ok else None)
            protected_mark = next((m for m in explicit if m["job_id"] == protected_job), None)
            if protected_mark and not binding_matches(state, key, protected_mark, bound_sid):
                return deny("このセッションで作業開始を確認できません。worker の job start が成功したセッションだけが確認・成功報告できます。")

        if explicit and event == "post":
            mark = bind_worker(state, key, explicit, payload, cwd, bound_sid)
            if mark:
                # A successful start is a binding handshake, not work or tool evidence.
                save_ledger(state, key, load_ledger(state, key, bound_sid, mark, cwd, client))
                return ""
        if bound_sid:
            mark = next((m for m in explicit if binding_matches(state, key, m, bound_sid)
                         and (not named or named == m["job_id"])), None)
        if mark:
            sid = bound_sid
            found = key, mark
        elif legacy and not any(named == m["job_id"] for m in explicit):
            mark = pick_mark(state, key, legacy, sid, named)
            found = key, mark
    if event == "start":
        if not found and (not managed or managed_hub(state, cwd)):
            return ""                       # goalie 外のセッションと、振るだけのハブのセッションには案内しない
        text = start_text(state, profile, cwd, found, sid or "unknown")
        if found:   # このセッションを、ここで選んだ job に結び付けておく
            save_ledger(state, found[0], load_ledger(state, found[0], sid, mark, cwd, client))
            guided(state, mark, sid)
        return json.dumps({"additionalContext": text}, ensure_ascii=False) if text else ""
    if not found:
        return ""
    key = found[0]
    ledger = load_ledger(state, key, sid, mark, cwd, client, adopt=named == mark["job_id"])
    out = ""
    if event == "post":
        hint = on_post(ledger, payload, cwd, mark, profile["mode"])
        if not mark.get("explicit_bind") and guided(state, mark, sid):
            # 開始時には印がまだ無いことが多い（ハブは起動の後に記録する）。最初の操作の後に 1 回だけ案内する。
            hint = "\n".join(filter(None, (start_text(state, profile, cwd, found, sid), hint)))
        if hint:
            out = json.dumps({"additionalContext": hint}, ensure_ascii=False)
    elif (event == "pre" and not ack_hit and not finish_hit and is_write(name, args)
          and any(i["required"] and not observed(ledger, i) for i in mark.get("tool_directives", []))
          and not any(a["kind"] == "tool-unusable" for a in ledger["acks"])):
        ledger["T1"] = "必須ツールを先に使ってください"
        if profile["mode"] == "active" and ledger["denies"].get("T1", 0) < int(pack().get("max_denies_per_rule", 3)):
            ledger["denies"]["T1"] = ledger["denies"].get("T1", 0) + 1
            out = deny(ledger["T1"])
    elif event == "pre" and command:
        if ack_hit:
            command = ack_hit[1]
            parsed = parse_ack(command)
            error = ack_error(*parsed) if parsed else "ack の書き方: " + ack_command()
            if error:
                out = deny(error) if profile["mode"] == "active" else ""
            else:
                ledger["acks"].append({"kind": parsed[0], "reason": parsed[1][:DETAIL_MAX],
                                       "at": time.strftime("%Y-%m-%dT%H:%M:%S")})
        elif finish_hit:
            missing = check_finish(ledger, finish_hit[1], cwd, mark, profile, ticketed=ticketed)
            ledger["finish"] = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "violations": missing,
                                "mode": profile["mode"]}
            if missing and profile["mode"] == "active":
                count = ledger["denies"].get("F1", 0)
                if count < int(pack().get("max_denies_per_rule", 3)):
                    ledger["denies"]["F1"] = count + 1
                    out = deny(deny_reason(missing))
                elif "F1" not in ledger["escalated"]:
                    ledger["escalated"].append("F1")
    save_ledger(state, key, ledger)
    return out


def cmd_ack(kind: str, reason: str) -> int:
    error = ack_error(kind, reason.strip())
    if error:
        print(error, file=sys.stderr)
        return 2
    print(f"理由を残しました（{kind}）: {reason.strip()}")
    return 0


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["ack"]:
        ap = argparse.ArgumentParser(prog="discipline.py ack", description="作法を省く理由を残す")
        ap.add_argument("kind")
        ap.add_argument("--reason", required=True)
        a = ap.parse_args(argv[1:])
        return cmd_ack(a.kind, a.reason)
    ap = argparse.ArgumentParser(description="goalie のフック（作法ガード）")
    ap.add_argument("event", choices=["start", "prompt", "pre", "post", "stop", "error", "end"])
    ap.add_argument("--client", choices=CLIENTS, default="copilot")
    ap.add_argument("--state", help="状態フォルダ（既定は GOALIE_HOOK_HOME、HOOKPACK_HOME の順、または OS ごとの場所）")
    try:
        a = ap.parse_args(argv)
    except SystemExit:
        return 0
    try:
        # Copilot は UTF-8 で渡す。日本語 Windows の既定（cp932）で読むと、日本語の直後の \ や " が失われる。
        if hasattr(sys.stdin, "reconfigure"):
            sys.stdin.reconfigure(encoding="utf-8-sig", errors="strict")
        raw = sys.stdin.read() if not sys.stdin.isatty() else ""
        payload = json.loads(raw) if raw.strip() else {}
        out = run_hook(a.event, a.client, Path(a.state) if a.state else default_state(),
                       payload if isinstance(payload, dict) else {})
    except Exception:   # 判定に失敗したら止めずに通す（fail-open）
        return 0
    if out:
        sys.stdout.write(out + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
