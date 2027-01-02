"""パーソナルエージェントの診断・ローカル疎通確認・詰まり検知。"""

from __future__ import annotations

import contextlib
from datetime import datetime, timedelta, timezone
import difflib
import glob
import hashlib
import html
import json
import math
import os
from pathlib import Path

import event_switch
import layout
import re
import shutil
import shlex
import stat
import subprocess
import sys
import tempfile
import time
import zipfile

import runner
from discovery import WORK

HERE = Path(__file__).resolve().parent
WATCH = HERE.parent / "change-watch"
STUCK_STATES = ("pending", "running", "dispatched")
HOOK_EVENTS = ("sessionStart", "userPromptSubmitted", "preToolUse", "postToolUse", "agentStop", "errorOccurred", "sessionEnd")
HIDDEN_SCAN_MAX_ENTRIES = 500
HIDDEN_SCAN_MAX_BYTES = 256 * 1024
HIDDEN_SCAN_MAX_FINDINGS = 50
HIDDEN_SCAN_SUFFIXES = {".md", ".txt", ".html", ".json"}
HIDDEN_PATTERNS = {
    "display:none": re.compile(r"(?<![\w-])display\s*:\s*none(?![\w-])", re.IGNORECASE),
    "visibility:hidden": re.compile(r"(?<![\w-])visibility\s*:\s*hidden(?![\w-])", re.IGNORECASE),
    "gl-hidden": re.compile(r"(?<![\w-])gl-hidden(?![\w-])", re.IGNORECASE),
    "data-testid=ai-context": re.compile(
        r"""(?<![\w-])data-testid(?:\s*=\s*|\s*"\s*:\s*)\\?["']?ai-context(?![\w-])""",
        re.IGNORECASE,
    ),
}
CODE_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
OUTBOX_SECRET_SUFFIXES = HIDDEN_SCAN_SUFFIXES | {".log"}
OUTBOX_SECRET_PATTERNS = {
    "sk-": re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{16,}"),
    "GitHub トークン": re.compile(r"(?<![A-Za-z0-9])(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]{16,}"),
    "AWS アクセスキー": re.compile(r"(?<![A-Za-z0-9])AKIA[A-Z0-9]{16}\b"),
    "Google API キー": re.compile(r"(?<![A-Za-z0-9])AIza[A-Za-z0-9_-]{35}(?![A-Za-z0-9_-])"),
    "Slack トークン": re.compile(r"(?<![A-Za-z0-9])xox[baprs]-[A-Za-z0-9_-]{10,}"),
    "秘密鍵ヘッダー": re.compile(r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----"),
}
OUTBOX_SECRET_DUMMY = re.compile(
    r"<[^<>]+>|(?:sk-)?x{4,}|example|dummy|placeholder|your-[\w-]+|changeme|"
    r"AKIAIOSFODNN7EXAMPLE|ghp_dummy0123456789012345",
    re.IGNORECASE,
)


def require(condition, message):
    if not condition:
        raise ValueError(message)


# 合成 E2E は、Windows で壊れやすい条件（空白と日本語を含むフォルダ、BOM 付き・CRLF の入力、
# 大文字小文字だけ違う名前、開いたままのファイル）の上で動かす。Linux でも同じ条件で確認できる。
E2E_FOLDER = "テスト 環境"


def windows_text(path):
    """Windows のメモ帳が保存した形（UTF-8 BOM 付き・CRLF）に書き直す。"""
    text = path.read_bytes().decode("utf-8-sig").replace("\r\n", "\n")
    path.write_bytes(b"\xef\xbb\xbf" + text.replace("\n", "\r\n").encode("utf-8"))
    return path


@contextlib.contextmanager
def held_open(paths):
    """同期クライアントやエディタが開いたままのファイルを模す。Windows では開いている間、置き換えも削除もできない。"""
    with contextlib.ExitStack() as stack:
        for path in paths:
            stack.enter_context(open(path, "rb"))
        yield


def case_collisions(*roots):
    """大文字小文字を区別しない Windows で同じ名前になるファイルの組を返す。"""
    seen, clashes = {}, []
    for root in roots:
        for path in sorted(Path(root).rglob("*")):
            if path.is_file():
                key = str(path).casefold()
                if key in seen:
                    clashes.append((seen[key], path))
                else:
                    seen[key] = path
    return clashes


def access(path, mode, directory=False):
    exists = path.is_dir() if directory else path.is_file()
    require(exists and os.access(path, mode), f"必要なファイルまたはアクセス権がありません ({path})")


def folder_access(path, *, write=False):
    mode = os.R_OK | os.X_OK | (os.W_OK if write else 0)
    access(path, mode, directory=True)


def yaml_object(path):
    try:
        import yaml
    except ImportError as error:
        raise ValueError("PyYAML をインストールしてください") from error
    access(path, os.R_OK)
    try:
        value = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    except yaml.YAMLError as error:
        raise ValueError(f"YAML を解析できません ({path})") from error
    require(isinstance(value, dict), f"YAML の最上位はマッピングにしてください ({path})")
    return value


def targets_check(box, hub, teams_required=True):
    path = box / runner.TARGETS
    data = runner.read_export_json(path)
    runner.route_sync.settings(data)
    targets = data.get("targets")
    require(isinstance(targets, dict), "targets をオブジェクトにしてください")
    require(data.get("hub") is None or (
        isinstance(data["hub"], str) and Path(data["hub"]).is_absolute()
        and runner.norm(data["hub"]) == runner.norm(hub)), "hub を現在のハブの絶対パスにそろえてください")
    teams = set()
    for name, target in targets.items():
        require(isinstance(target, dict), f"宛先 {name} の形式が不正です")
        directory = target.get("dir")
        require(isinstance(directory, str) and Path(directory).is_absolute(),
                f"宛先 {name} の dir は絶対パスで指定してください")
        folder_access(Path(directory))
        if "mode" in target or "gitlab_project" in target:
            teams.add(name)
            mode = target.get("mode")
            project = target.get("gitlab_project")
            require(mode in ("result", "commit", "issue"), f"宛先 {name} の mode が不正です")
            require(mode == "result" or (isinstance(project, str) and project.strip()),
                    f"宛先 {name} の gitlab_project を指定してください")
            for key in ("channels", "keywords"):
                entries = target.get(key)
                require(entries is None or (isinstance(entries, list) and all(isinstance(x, str) for x in entries)),
                        f"宛先 {name} の {key} は文字列の配列にしてください")
    require(teams or not teams_required, "Teams 用の宛先を登録してください")
    default = data.get("default")
    valid_defaults = teams if teams_required else targets
    require(default is None or (isinstance(default, str) and default in valid_defaults),
            "default は Teams 用の宛先名にしてください" if teams_required else "default は登録済みの宛先名にしてください")


def teams_targets(box):
    try:
        targets = runner.load_targets(box)["targets"]
    except (OSError, ValueError):
        return False  # targets_check reports the broken file.
    return any(isinstance(t, dict) and ("mode" in t or "gitlab_project" in t) for t in targets.values())


def stages_check(config, label):
    require(isinstance(config, dict), f"{label} をオブジェクトにしてください")
    for stage, engine in config.items():
        require(stage in runner.STAGES and (engine == "copilot" or
                (engine == "kiro" and stage in runner.KIRO_STAGES)),
                f"{label} の工程またはエンジンが不正です ({stage})")


def engine_check(box):
    data = runner.read_export_json(box / runner.TARGETS)
    switch = data.get("engine_switch", {})
    require(isinstance(switch, dict) and type(switch.get("force_copilot", False)) is bool,
            "engine_switch と force_copilot の型を確認してください")
    stages = switch.get("stage_engines", {})
    stages_check(stages, "engine_switch.stage_engines")
    active = "kiro" in stages.values()
    targets = data.get("targets")
    require(isinstance(targets, dict), "targets をオブジェクトにしてください")
    for name, target in targets.items():
        require(isinstance(target, dict), f"宛先 {name} の形式が不正です")
        stages = target.get("stage_engines", {})
        stages_check(stages, f"{name}.stage_engines")
        engine = target.get("engine", "copilot")
        require(engine in ("copilot", "kiro"), f"{name}.engine が不正です")
        active |= engine == "kiro" or "kiro" in stages.values()
    if not (active and "engine_switch" in data and not switch.get("force_copilot")) and "kiro" not in switch:
        return
    config = switch.get("kiro")
    require(isinstance(config, dict), "engine_switch.kiro を設定してください")
    order = runner.kiro_commands(config)
    require(order is not None, "Kiro のコマンド・予算・タイムアウトを確認してください")
    if active and not switch.get("force_copilot"):
        for command in order:
            require(shutil.which(command[0]), "Kiro の command と usage_command の実行ファイルを確認してください")


def credit_check(box):
    path = box / runner.ENGINE_LEDGER
    if path.exists() or path.is_symlink():
        access(path, os.R_OK | os.W_OK)
    try:
        ledger = runner.read_credit_ledger(path)
    except (ValueError, RecursionError) as error:
        raise ValueError(f"クレジット台帳の形式が不正です ({path})") from error
    now = datetime.now(timezone.utc)
    expired = sum(record["state"] == "reserved" and (
        record["expires_at"] <= now.timestamp() if "expires_at" in record
        else record["day"] < now.date().isoformat()
    ) for record in ledger.values())
    if expired:
        print(f"情報 Kiro クレジット台帳 — 期限切れの予約 {expired} 件は次の Kiro 実行時に整理されます。")


_HOOK_JSON_MAX_BYTES = 1024 * 1024
# 引用内の区切り文字やコメントをコマンドの開始位置にしない。
_HOOK_PART = re.compile(
    r"""["](?:\\.|[^"\\])*"|'[^']*'|(?P<comment>(?<![^\s;&|()])#[^\n]*)|\\.|(?P<separator>[;&|\n(`])"""
)
_COMMAND_PREFIX = (
    r"""\s*(?:(?:[^\s"']*[/\\])?(?:env|sudo|nohup|exec|npx)\s+|\w+=\S+\s+)*"""
    r"""(?:timeout\s+(?:--preserve-status\s+)?\d+[smhd]?\s+)?"""
)
_AGENT_COMMAND = re.compile(
    _COMMAND_PREFIX
    + r"""(?:["'](?:[^"'\n]*[/\\])?|(?:[^\s"';&|]*[/\\])?)"""
    r"""(?:claude|copilot|kiro|codex)(?:\.(?:exe|cmd|bat|ps1))?["']?(?=$|[\s;&|<>])""",
    re.IGNORECASE | re.ASCII,
)
_SHELL_COMMAND = re.compile(
    _COMMAND_PREFIX
    + r"""(?:[^\s"']*[/\\])?(?:(?:ba|da|z|k)?sh\s+-[a-z]*c|"""
    r"""(?:powershell|pwsh)(?:\.exe)?\s+-(?:Command|c)|cmd(?:\.exe)?\s+/c)\s+""",
    re.IGNORECASE | re.ASCII,
)


def _starts_agent(command, *, check_shell=True):
    start = 0
    for match in _HOOK_PART.finditer(command + "\n"):
        if not match.lastgroup:  # 引用文字列とエスケープはそのまま残す。
            continue
        segment = command[start:match.start()]
        start = match.end()
        if _AGENT_COMMAND.match(segment):
            return True
        shell = check_shell and _SHELL_COMMAND.match(segment)
        if shell:
            payload = segment[shell.end():]
            if payload.startswith(('"', "'")):
                quoted = _HOOK_PART.match(payload)
                if not quoted:
                    continue
                payload = quoted.group()[1:-1]
            if _starts_agent(payload, check_shell=False):
                return True
    return False


def hook_retrigger_line(folders):
    events = set()
    count = 0
    for folder in dict.fromkeys(item for item in (folders or ()) if isinstance(item, Path)):
        try:
            paths = list((folder / ".github/hooks").glob("*.json"))
        except (OSError, ValueError):
            continue
        for path in paths:
            try:
                if path.stat().st_size > _HOOK_JSON_MAX_BYTES:
                    continue
                data = json.loads(path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError, RecursionError):
                continue
            hooks = data.get("hooks") if isinstance(data, dict) else None
            if not isinstance(hooks, dict):
                continue
            for event, handlers in hooks.items():
                if isinstance(handlers, dict):
                    handlers = [handlers]
                if not isinstance(handlers, list):
                    continue
                for handler in handlers:
                    if not isinstance(handler, dict):
                        continue
                    commands = (handler.get("bash"), handler.get("powershell"))
                    if any(isinstance(cmd, str) and _starts_agent(cmd) for cmd in commands):
                        count += 1
                        events.add(event if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", event) else "その他")
    if not count:
        return "正常 フックの再発火 — エージェントを起動するフックはありません"
    return (f"警告 フックの再発火 — エージェントを起動するフックが {count} 件あります（{'、'.join(sorted(events))}）。"
            "起動したセッションでも同じフックが動くと回り続けるため、回数の上限か再発火しない条件を付けてください")


def discipline_check(box):
    state = runner.discipline_state(box)
    require(state is not None, "discipline.state_dir と profile.json を確認してください")
    folder_access(state, write=True)
    profile = runner.read_export_json(state / "profile.json")
    packs = profile.get("packs")
    pack = packs.get("discipline") if isinstance(packs, dict) else None
    require(isinstance(pack, dict) and pack.get("enabled", True) is True
            and pack.get("mode", "quiet") in ("quiet", "active"),
            "profile.json の discipline を quiet または active で有効にしてください")
    hub = box.parent
    wizard = load_wizard()
    try:
        settings = wizard_state(hub)[0]
    except ValueError:
        settings = {}
    routines = setting_path(settings, "routines", None)
    targets = wizard.target_dirs(box)
    for target in targets:
        if not Path(target).is_absolute():
            print(f"警告 作法フック — 相対パスの振り先 {target} にはフックを置けません。この振り先では効きません。"
                  "targets.json で絶対パスにしてください。")
        elif not Path(target).is_dir():
            print(f"警告 作法フック — 振り先 {target} が無いため、フックがありません。この振り先では効きません。")
    folders = [folder for folder in wizard.hook_folders(hub, routines, targets) if folder.is_dir()]
    require(folders, "フックを置くフォルダが見つかりません")
    from goalie import hook_file_problem
    hub_hook = None
    for folder in folders:
        hook_file = folder / wizard.HOOK_FILE
        require(hook_file.is_file(), f"{hook_file} がありません。goalie system setup を再実行してフックを置いてください")
        problem = hook_file_problem(hook_file)
        require(problem is None, f"{hook_file}: {problem}")
        hooks = runner.read_export_json(hook_file).get("hooks")
        require(isinstance(hooks, dict), f"{hook_file} に hooks がありません")
        hook_script = discipline_hook_commands(hooks, state)
        if folder.resolve() == hub.resolve():
            hub_hook = hook_script
    require(hub_hook is not None, "ハブのフックを確認できません")
    hub_next_check(hub, settings, hub_hook)
    print(f"情報 作法フック — {len(folders)} フォルダに配置済み。稼働済みかは、各フォルダの Copilot セッションで"
          "禁止したダミー操作が断られ deny が記録されることで確かめてください。")
    installed = setup_home() / ".copilot/installed-plugins/goalie/goalie"
    if installed.exists():
        print(f"情報 作法フック — 旧 goalie プラグインが入っています ({installed})。各フォルダで deny を確かめた後に、"
              "copilot plugin uninstall goalie@goalie で外してください（二重に動くため）。")


def hub_next_check(hub, settings, hook_script):
    """未割当時に生成済み next が許可されるか。仕事の取得・ログ記録は行わない。"""
    from goalie import evaluation_job_command, find_workspace_from, load_policy
    hub = hub.resolve()
    require(find_workspace_from(hub) == hub, "ハブの workspace.json と policy.json を確認してください")
    tools = load_policy(hub).get("tools") or {}
    require(isinstance(tools, dict), "policy.json の tools が不正です")
    require(tools.get("shell") != "deny", "policy.json の tools.shell が deny のため next を実行できません")
    for name in ("shell", "powershell"):
        require(name not in (tools.get("deny") or []), f"policy.json の tools.deny が {name} を拒否しています")
    command = expected_prompt(hub, settings, None).splitlines()[1].strip()
    reason = []
    require(evaluation_job_command(hub, hub, command, {}, workspace=True, reason=reason, hook_script=hook_script),
            "ハブの next を許可できません: " + (reason[0] if reason else "コマンドの形式を確認してください"))
    print("情報 作法フック — 未割当時の next 許可判定は正常（ジョブの取得なし）。")


def discipline_hook_commands(hooks, state):
    from goalie import hook_command
    pre_hook = None
    for event in HOOK_EVENTS:
        handlers = hooks.get(event)
        require(isinstance(handlers, list) and len(handlers) == 1 and isinstance(handlers[0], dict),
                f"goalie フック {event} は1つだけ登録してください。無いときは goalie system setup を再実行すると足します")
        handler = handlers[0]
        command = handler.get("bash")
        try:
            parts = shlex.split(command) if isinstance(command, str) else []
        except ValueError:
            parts = []
        require(len(parts) == 8 and parts[2:7] == ["policy", "hook", "--event", event, "--state"]
                and Path(parts[7]) == state and Path(parts[1]).name == "goalie.py",
                f"goalie フック {event} のコマンドまたは状態フォルダが不正です")
        python, hook = map(Path, parts[:2])
        if event == "preToolUse":
            pre_hook = hook
        require(handler.get("powershell") == hook_command(hook, str(python), "powershell", event, state),
                f"goalie フック {event} の PowerShell 設定が不正です")
        access(python, os.R_OK | os.X_OK)
        access(hook, os.R_OK)
        access(hook.parent / "discipline.py", os.R_OK)
        for name in ("discipline.pack.json", "discipline.rules.json"):
            access(hook.parent / "setup_assets" / "discipline" / name, os.R_OK)
    return pre_hook


def dag_steps(document):
    require(document.get("schedule"), "DAG の schedule がありません")
    require(document.get("type") == "graph", "DAG の type を graph にしてください")
    steps = document.get("steps")
    require(isinstance(steps, list) and all(isinstance(step, dict) and isinstance(step.get("name"), str)
                                           for step in steps), "steps を確認してください")
    by_name = {step["name"]: step for step in steps}
    require(len(by_name) == len(steps), "ステップ名が重複しています")
    return by_name


def dag_args(step, name):
    action = step.get("with")
    require(isinstance(action, dict) and isinstance(action.get("command"), str)
            and shutil.which(action["command"]), f"{name} の実行コマンドを確認してください")
    args = action.get("args")
    require(isinstance(args, list) and all(isinstance(arg, str) for arg in args), f"{name} の args が不正です")
    return args


def flag(args, option):
    if option in args and args.index(option) + 1 < len(args):
        return args[args.index(option) + 1]
    raise ValueError(f"{option} の指定がありません")


def same_path(value, path):
    """区切り・末尾の区切り・相対指定・Windows の大文字小文字の違いを無視して比べる。"""
    return runner.norm(Path(value).expanduser()) == runner.norm(path)


def ledger_check(ledger):
    """提出台帳を読むだけで検証する。書き出しや台帳の更新はしない。"""
    seen = set()
    for request_id, entry in runner.read_export_json(ledger).items():
        require(runner.safe_export_id(request_id, runner.REQUEST_ID) and request_id.lower() not in seen,
                f"提出台帳に不正または重複した request_id があります ({request_id!r})")
        seen.add(request_id.lower())
        require(isinstance(entry, dict), f"提出台帳の項目が不正です ({request_id!r})")
        directory = entry.get("dir")
        require("dir" not in entry or (isinstance(directory, str) and directory.strip() and "\x00" not in directory),
                f"提出台帳の dir が不正です ({request_id!r})")
        require("job" not in entry or runner.safe_export_id(entry["job"], runner.JOB_ID),
                f"提出台帳の job が不正です ({request_id!r})")


def dag_check(dag, hub, box, sync, artifacts, goalie):
    document = yaml_object(dag)
    steps = dag_steps(document)
    raw_env = document.get("env", [])
    env = {}
    for item in raw_env if isinstance(raw_env, list) else [raw_env]:
        if isinstance(item, dict):
            env.update(item)

    def step_args(name):
        values = [env.get(arg[2:-1], arg) if arg.startswith("${") and arg.endswith("}") else arg
                  for arg in dag_args(steps.get(name, {}), name)]
        require(all(isinstance(arg, str) for arg in values), f"{name} の環境変数が不正です")
        if values and values[0].lower().endswith((".py", ".pyz")):
            access(Path(values[0]), os.R_OK)
        return values

    def match(args, option, path):
        require(same_path(flag(args, option), path),
                f"{option} を運用パスにそろえてください ({path})")

    get = step_args("get")
    config = Path(flag(get, "--config"))
    commit = step_args("commit")
    match(commit, "--config", config)
    for name, args in (("get", get), ("commit", commit)):
        require(name in args and flag(args, "--source") == "teams-requests" and
                flag(args, "--consumer") == "bridge", f"{name} の受付元と consumer を確認してください")
    watch = yaml_object(config)
    sources = watch.get("sources")
    source = sources.get("teams-requests") if isinstance(sources, dict) else None
    folder = source.get("folder") if isinstance(source, dict) else None
    require(isinstance(folder, dict) and isinstance(folder.get("path"), str) and folder["path"]
            and same_path(folder["path"], sync / "inbox"),
            "change-watch の teams-requests.folder.path を同期 inbox にそろえてください")
    state = watch.get("state_dir")
    require(isinstance(state, str) and Path(state).is_absolute(), "change-watch の state_dir を確認してください")
    folder_access(Path(state), write=True)
    ledger = Path(flag(step_args("check"), "--ledger"))
    require(ledger.is_absolute(), "提出台帳を絶対パスで指定してください")
    for name in ("check", "submit", "record-invalid"):
        args = step_args(name)
        require(("check-file" if name == "check" else name) in args, f"{name} のプラグイン操作が不正です")
        plugin = flag(args, "--plugin")
        if plugin != "teams_bridge":
            access(Path(plugin), os.R_OK)
        match(args, "--inbox", sync / "inbox")
        match(args, "--targets", box / runner.TARGETS)
        if name != "record-invalid":
            match(args, "--ledger", ledger)
    args = step_args("run")
    require(args[1:2] == ["run"] and same_path(args[0], goalie), "run の goalie.py とサブコマンドを確認してください")
    match(args, "--dir", hub)
    require(not steps["run"].get("depends") and not steps["run"].get("preconditions"),
            "run を依頼受付から独立して実行してください")
    batch_check(dag.with_name("agent-batch.yaml"), hub, goalie)
    # 同期フォルダ・提出台帳・成果物は DAG ではなく goalie の設定に書く。
    try:
        settings = json.loads((hub / ".goalie/config/goalie.json").read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise ValueError("goalie の設定（.goalie/config/goalie.json）がありません。goalie system setup を再実行してください")
    except (OSError, ValueError) as error:
        raise ValueError(f"goalie の設定を読めません: {error}")
    run = settings.get("run") if isinstance(settings, dict) else None
    require(isinstance(run, dict), "goalie の設定に run がありません")
    for key, path in (("outbox", sync / "outbox"), ("ledger", ledger), ("artifact_root", artifacts)):
        require(isinstance(run.get(key), str) and same_path(run[key], path),
                f"goalie の設定の run.{key} を運用パスにそろえてください ({path})")
    threshold = run.get("stuck_threshold_sec", 3600)
    require(isinstance(threshold, (int, float)) and math.isfinite(threshold) and threshold > 0,
            "goalie の設定の run.stuck_threshold_sec を確認してください")
    idle = run.get("idle_threshold_sec", 1800)
    require(isinstance(idle, (int, float)) and math.isfinite(idle) and idle > 0,
            "goalie の設定の run.idle_threshold_sec を確認してください")
    folder_access(ledger.parent, write=True)
    access(ledger, os.R_OK | os.W_OK)
    ledger_check(ledger)


def batch_check(dag, hub, goalie):
    """バッチの DAG（agent-batch）が同じハブ・同じ goalie.py で goalie batch を呼ぶこと。"""
    require(dag.is_file(), f"バッチの DAG がありません（{dag}）。goalie system setup を再実行してください")
    document = yaml_object(dag)
    steps = dag_steps(document)
    env = {}
    raw_env = document.get("env", [])
    for item in raw_env if isinstance(raw_env, list) else [raw_env]:
        if isinstance(item, dict):
            env.update(item)
    require("batch" in steps, f"バッチの DAG に batch ステップがありません（{dag}）")
    args = [env.get(arg[2:-1], arg) if isinstance(arg, str) and arg.startswith("${") and arg.endswith("}") else arg
            for arg in dag_args(steps["batch"], "batch")]
    require(all(isinstance(arg, str) for arg in args), "batch の環境変数が不正です")
    require(args[1:2] == ["batch"] and same_path(args[0], goalie), "batch の goalie.py とサブコマンドを確認してください")
    require(same_path(flag(args, "--dir"), hub), f"batch の --dir を運用パスにそろえてください ({hub})")


def hidden_content_check(sync):
    findings = []
    issues = []
    for name in ("inbox", "proposal-inbox"):
        try:
            with os.scandir(sync / name) as entries:
                for index, entry in enumerate(entries):
                    if index >= HIDDEN_SCAN_MAX_ENTRIES:
                        issues.append(f"{name} は走査上限の {HIDDEN_SCAN_MAX_ENTRIES} 項目を超えています")
                        break
                    if Path(entry.name).suffix.lower() not in HIDDEN_SCAN_SUFFIXES:
                        continue
                    label = f"{name}/{entry.name!r}"
                    try:
                        if not entry.is_file(follow_symlinks=False):
                            continue
                        with open(entry.path, "rb") as source:
                            data = source.read(HIDDEN_SCAN_MAX_BYTES + 1)
                    except OSError:
                        issues.append(f"{label} を読み取れません")
                        continue
                    if len(data) > HIDDEN_SCAN_MAX_BYTES:
                        issues.append(f"{label} は先頭 {HIDDEN_SCAN_MAX_BYTES} バイトのみ走査しました")
                        data = data[:HIDDEN_SCAN_MAX_BYTES]
                    fence = ""
                    for number, line in enumerate(data.decode("utf-8-sig", errors="replace").splitlines(), 1):
                        marker = CODE_FENCE.fullmatch(line)
                        if fence:
                            if marker and marker[1].startswith(fence) and not marker[2].strip():
                                fence = ""
                            continue
                        if marker and (marker[1][0] == "~" or marker[1][0] not in marker[2]):
                            fence = marker[1]
                            continue
                        for pattern, regex in HIDDEN_PATTERNS.items():
                            if regex.search(line):
                                findings.append(f"{label}:{number} ({pattern})")
                                if len(findings) >= HIDDEN_SCAN_MAX_FINDINGS:
                                    findings.append(f"検出 {HIDDEN_SCAN_MAX_FINDINGS} 件で走査を打ち切りました")
                                    raise ValueError("\n  " + "\n  ".join(findings + issues))
        except OSError:
            issues.append(f"{name} を走査できません")
    require(not (findings or issues), "\n  " + "\n  ".join(findings + issues))


def outbox_secret_types(line):
    found = False
    for kind, pattern in OUTBOX_SECRET_PATTERNS.items():
        for match in pattern.finditer(line):
            if (OUTBOX_SECRET_DUMMY.fullmatch(match[0])
                    or (line[match.start() - 1:match.start()] == "<"
                        and line[match.end():match.end() + 1] == ">")):
                continue
            found = True
            yield kind
            break
    if found:
        return
    assignment = SECRET_LINE.fullmatch(line)
    if assignment:
        value = re.split(r"[ \t]+#", assignment[1], maxsplit=1)[0].strip()
        if value.startswith("#"):
            return
        value = value.strip('"\'').strip()
        if value and not ENV_REFERENCE.fullmatch(value) and not OUTBOX_SECRET_DUMMY.fullmatch(value):
            yield "秘密情報の代入"


def outbox_secret_check(sync):
    findings = []
    issues = []

    def record(finding):
        findings.append(finding)
        if len(findings) >= HIDDEN_SCAN_MAX_FINDINGS:
            findings.append(f"検出 {HIDDEN_SCAN_MAX_FINDINGS} 件で走査を打ち切りました")
            require(False, "\n  " + "\n  ".join(findings + issues))

    try:
        with os.scandir(sync / "outbox") as entries:
            for index, entry in enumerate(entries):
                if index >= HIDDEN_SCAN_MAX_ENTRIES:
                    issues.append(f"outbox は走査上限の {HIDDEN_SCAN_MAX_ENTRIES} 項目を超えています")
                    break
                name_kinds = list(outbox_secret_types(entry.name))
                if name_kinds:
                    label = f"outbox/（走査順 {index + 1}、ファイル名非表示）"
                    record(f"{label} (ファイル名に {'、'.join(name_kinds)})")
                else:
                    label = f"outbox/{entry.name!r}"
                if Path(entry.name).suffix.lower() not in OUTBOX_SECRET_SUFFIXES:
                    continue
                try:
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    with open(entry.path, "rb") as source:
                        data = source.read(HIDDEN_SCAN_MAX_BYTES + 1)
                except OSError:
                    issues.append(f"{label} を読み取れません")
                    continue
                if len(data) > HIDDEN_SCAN_MAX_BYTES:
                    issues.append(f"{label} は先頭 {HIDDEN_SCAN_MAX_BYTES} バイトのみ走査しました")
                    data = data[:HIDDEN_SCAN_MAX_BYTES]
                try:
                    content = data.decode("utf-8-sig")
                except UnicodeDecodeError:
                    content = data.decode("utf-8-sig", errors="replace")
                    issues.append(f"{label} はテキストとして全体を走査できません")
                else:
                    if "\x00" in content:
                        issues.append(f"{label} はテキストとして全体を走査できません")
                for number, line in enumerate(content.splitlines(), 1):
                    for kind in outbox_secret_types(line):
                        record(f"{label}:{number} ({kind})")
    except OSError:
        issues.append("outbox を走査できません")
    require(not (findings or issues), "\n  " + "\n  ".join(findings + issues))


def print_legacy_summary(hub):
    try:
        wizard = load_wizard()
        items = wizard.inspect_legacy(hub)
        print(wizard.legacy_summary(items))
        for item in items:
            if item.impact.startswith("旧設定 "):
                print(f"警告 {item.path.name} の{item.impact}")
    except (OSError, ValueError, TypeError, RecursionError, AttributeError, ImportError):
        print("旧経路点検 判定不能 1 件")


def doctor(args):
    if getattr(args, "posts", False):
        import posts_doctor
        return posts_doctor.run(Path(args.dir).expanduser().resolve())
    if getattr(args, "trace_test_event", None):
        return trace_test_event(args)
    hub = Path(args.dir).expanduser().resolve()
    print_legacy_summary(hub)
    box = hub / runner.BOX_NAME
    failed = False

    from collections import Counter
    holds = list(runner.posts_holds(box))
    if holds:
        oldest = min(path.stat().st_mtime for _, path in holds)
        counts = Counter(reason for reason, _ in holds)
        print(f"警告 集約投稿の保留 {len(holds)} 件 最古 {datetime.fromtimestamp(oldest, timezone.utc).isoformat()} "
              + " ".join(f"{key}={value}" for key, value in sorted(counts.items())))
    # 派生物の出典 ID の棚卸しは常に 1 行出す（件数だけ。出典 ID・題・ファイル名は出さない）。
    # 保留があるだけでは異常にしない。期限超過・連続失敗は警告（doctor の合否には数えない）。
    import derivatives
    try:
        for line in derivatives.doctor_lines(hub):
            print(line)
    except (OSError, ValueError, layout.Migrating) as error:
        print(f"警告 派生物の出典照合 — 状態を読めません（{type(error).__name__}）")

    import posts as post_store
    try:
        block = post_store.read_config(hub)
        post_store.read_roots(hub)
    except (OSError, ValueError, TypeError) as error:
        failed = True
        print(f"警告 集約マークダウン — 設定を読めません（{error}）。goalie.json の読み込み設定を直してください")
    else:
        if any(key in block for key in post_store.RETIRED_KEYS):
            print("共有の登録（posts の sources・kinds）は廃止しました。読まないので、消してかまいません。"
                  "共有かどうかは置き場所と visibility で決まります")
        try:
            unmatched = post_store.today_sources_doctor_line(hub)
        except (OSError, ValueError, TypeError, RecursionError):
            unmatched = None
        if unmatched:
            print(unmatched)
        # 未設定の既定と #1543 後の実績。合否には数えず、設定も書き換えない。
        try:
            line = post_store.defaults_doctor_line(hub)
        except (OSError, ValueError, TypeError) as error:
            print(f"警告 既定の移行 — 状態を読めません（{type(error).__name__}）。渡し=不明、削除=不明")
        else:
            print(line)
        # 読まないキー（旧設定の archive_shared など）はキー名だけ。表示だけで設定は書き換えず、合否にも数えない。
        unknown = post_store.unknown_config_keys(block)
        if unknown:
            print(f"警告 集約マークダウンの読み込み設定に読まれないキーがあります（{'、'.join(unknown)}）。"
                  "これらは読みません。共有かどうかは置き場所と visibility で決まります")
        # 書式の棚卸しは置き場所があるときだけ 1 行（件数だけ）。走査できなくても合否は変えない。
        try:
            report = post_store.inventory(hub)
        except (OSError, ValueError, TypeError, RecursionError) as error:
            print(f"警告 集約マークダウンの棚卸し — 走査できません（{type(error).__name__}）")
        else:
            if report is not None:
                print(post_store.inventory_summary(report))
                print("投稿の競合や出典待ちの内訳は goalie system doctor --dir <ハブ> --posts で確認できます。")

    # ナレッジのまとめの残り件数と最後に動いた時刻（件数だけ）。台帳が読めなくても合否は変えない。
    try:
        import knowledge_digest
        for line in knowledge_digest.doctor_lines(hub):
            print(line)
    except (ImportError, OSError, ValueError, TypeError, layout.Migrating) as error:
        print(f"警告 ナレッジのまとめ — 状態を読めません（{type(error).__name__}）")
    try:
        import knowledge_pages
        line, warning = knowledge_pages.status(hub)
        if line or warning:
            print(("警告" if warning else "正常") + " ナレッジの再編 — " + "。".join(filter(None, (warning, line))))
    except (ImportError, OSError, ValueError, TypeError, KeyError, layout.Migrating) as error:
        print(f"警告 ナレッジの再編 — 状態を読めません（{type(error).__name__}）")
    try:
        import internal_requests
        for line in internal_requests.doctor_lines(hub):
            print(line)
    except (ImportError, OSError, ValueError, TypeError, RecursionError, layout.Migrating) as error:
        print(f"警告 内部依頼の出典の重なり — 状態を読めません（{type(error).__name__}）")

    # ナレッジの整理の反映保留・未解消の警告（理由の種別・件数・時刻だけ）。台帳が読めなくても合否は変えない。
    try:
        import knowledge_curate
        for line in knowledge_curate.doctor_lines(hub):
            print(line)
    except (ImportError, OSError, ValueError, TypeError, layout.Migrating) as error:
        print(f"警告 ナレッジの整理 — 状態を読めません（{type(error).__name__}）")

    def check(label, fix, action):
        nonlocal failed
        try:
            action()
        except (OSError, ValueError, TypeError, RecursionError) as error:
            failed = True
            print(f"異常 {label} — {error}。対処 {fix}")
        else:
            print(f"正常 {label}")

    import obsidian_frontend
    if layout.at(hub, obsidian_frontend.CONFIG).exists():
        def check_obsidian():
            for warning in obsidian_frontend.doctor(hub):
                print(f"警告 Obsidian — {warning}")

        check("Obsidian agent", "Vault の権限を確認し goalie system setup を再実行", check_obsidian)
    settings = {}

    def read_settings():
        state = box / "setup-state.json"
        if state.exists():
            saved = runner.read_export_json(state).get("settings")
            require(isinstance(saved, dict), "setup-state.json の settings が不正です")
            for key in ("root_dir", "sync", "sync_placeholder", "dagu", "artifacts", "copilot"):
                if key in saved:
                    value = saved[key]
                    require(isinstance(value, str) and "\x00" not in value and Path(value).is_absolute(),
                            f"setup-state.json の {key} は絶対パスにしてください")
            settings.update(saved)

    check("ウィザード設定", "goalie system setup を同じハブで再実行してください。", read_settings)

    def path(explicit, key, fallback):
        saved = settings.get(key)
        return Path(explicit or (saved if isinstance(saved, str) and saved else fallback)).expanduser().resolve()

    root = path(None, "root_dir", hub.parent)
    sync = path(args.sync_dir, "sync", path(None, "sync_placeholder", root / "sync"))
    dag = Path(args.dag).expanduser().resolve() if args.dag else path(None, "dagu", root / "dagu") / "agent-cycle.yaml"
    artifacts = path(args.artifact_dir, "artifacts", root / "artifacts")

    def sync_check():
        for name in ("inbox", "proposal-inbox", "outbox"):
            folder_access(sync / name, write=name == "outbox")

    def permissions():
        folder_access(hub)
        for folder in [box, *(box / state for state in (*runner.STATES, "tmp"))]:
            folder_access(folder, write=True)
        access(box / runner.TARGETS, os.R_OK)
        folder_access(artifacts)

    def prompt_check():
        prompt = path(args.prompt, "copilot", hub / "copilot-automation-prompt.txt")
        require(prompt.read_text(encoding="utf-8-sig") == expected_prompt(hub, settings, args.stay),
                f"現在の system prompt 出力と差分があります ({prompt})")

    dagu_source = "brew install dagu" if sys.platform == "darwin" else "https://github.com/dagu-org/dagu/releases"
    check("Dagu", f"Dagu を入れて PATH に通してください（{dagu_source}）。新しい端末で dagu version を確かめます。",
          lambda: require(shutil.which("dagu"), "Dagu が PATH にありません"))
    check("Dagu・change-watch 設定", "ウィザード生成物を確認し、実際の DAG と各パスをそろえてください。",
          lambda: dag_check(dag, hub, box, sync, artifacts, args.goalie))
    check("同期フォルダ", "--sync-dir と OneDrive のローカル保持・アクセス設定を確認してください。", sync_check)
    check("不可視指示", "同期フォルダと該当ファイルの出所を確認し、不審な指示は処理前に手動で隔離または修正してください。",
          lambda: hidden_content_check(sync))
    check("outbox秘密情報",
          "検出したキーは失効・再発行し、outbox から除去してください。走査できない項目は形式やアクセスを確認してください。",
          lambda: outbox_secret_check(sync))
    # Teams is in use once a real sync folder is set or a target carries Teams fields (mode / gitlab_project).
    teams_used = bool(args.sync_dir or settings.get("sync") or teams_targets(box))
    check("targets.json", "goalie system targets sync または宛先表の編集で振り先と既定値を修正してください。",
          lambda: targets_check(box, hub, teams_used))
    if not teams_used:
        print("未使用 Teams 宛先 — 同期先が仮の場所で、Teams 用の宛先もないため点検しません")
    check("Copilot プロンプト鮮度",
          "記録した待機時間（または --stay の指定）で goalie system prompt を再生成し、ファイルとアプリの自動実行を更新してください。",
          prompt_check)
    check("作法フック", "表示された設定・パスを確認し、配置の異常は goalie system setup で修復してください。",
          lambda: discipline_check(box))
    try:
        wizard = load_wizard()
        folders = wizard.hook_folders(hub, setting_path(settings, "routines", None), wizard.target_dirs(box))
    except (OSError, ValueError, TypeError, AttributeError, ImportError, RecursionError):
        folders = [hub]  # 対象フォルダが分からなければハブだけ見る（診断自体は落とさない）
    print(hook_retrigger_line(folders))
    check("実行ユーザーの権限", "Dagu の実行ユーザーでフォルダを用意し、必要な読み書き権限を付けてください。",
          permissions)
    check("実行先切替設定", "targets.json の engine_switch と宛先ごとの設定を修正してください。",
          lambda: engine_check(box))
    check("Kiro クレジット台帳", "kiro-credits.json をバックアップし、形式や権限を修復してください。",
          lambda: credit_check(box))

    def exceptions_check():
        # 診断と件数の表示だけ（申請の確定・取り消しはしない）。確定と取り消しはウィザードの検査承認で。
        import execution_exceptions

        blocks = execution_exceptions.visible_blocks(box)
        print(f"実行の確認待ち {len(blocks)} 件（詳細は専用ノート「{execution_exceptions.NOTE_NAME}」）")
        requests = execution_exceptions.pending_requests(box)
        usable = execution_exceptions.enabled(box)
        if requests and usable:
            print(f"例外登録の確定待ち {len(requests)} 件（goalie system setup の「検査・設定コマンドを承認・登録する」を端末で開いて確定します）")
        elif requests:
            print(f"例外登録の申請 {len(requests)} 件（残していますが、この環境では確定も実行もしません）")
        items = execution_exceptions.list_exceptions(box)
        if (requests or items) and not usable:
            print("例外登録はこの環境では使えません（承認台帳と policy を LLM が書けない環境でだけ有効にします）")
        for item in items:
            print(f"例外 {item['state']}: {item.get('machine')}（振り先 {item.get('target')}）"
                  f"期限 {str(item.get('expires_at'))[:10]} まで 理由: {item.get('reason')}")

    check("実行の例外登録", "台帳を確認し、goalie system setup の「検査・設定コマンドを承認・登録する」で取り消してください。",
          exceptions_check)

    def configured_check():
        # 診断と件数の表示だけ（登録はしない）。登録はウィザードの「検査・設定コマンドを承認・登録する」を端末で
        import check_gate
        import system_setup

        counts = {}
        try:
            items = system_setup.configured_candidates(Path(hub))
        except check_gate.GateError as error:
            raise ValueError(str(error)) from None
        for item in items:
            counts[item["status"]] = counts.get(item["status"], 0) + 1
        waiting = counts.get("unregistered", 0) + counts.get("changed", 0) + counts.get("blocked", 0)
        if waiting:
            print(f"設定コマンド: 登録済み {counts.get('registered', 0)} 件・未登録 {counts.get('unregistered', 0)} 件・"
                  f"登録と違う {counts.get('changed', 0)} 件・登録できない {counts.get('blocked', 0)} 件"
                  "（登録するまで動きません。goalie system setup の「検査・設定コマンドを承認・登録する」を端末で開いて登録します）")

    check("設定コマンドの登録", "goalie system setup の「検査・設定コマンドを承認・登録する」を端末で開いて登録し直してください。",
          configured_check)
    if not failed:
        print("ローカル診断合格。同期・アプリへの貼り付けとフックの効き目は実機で確認してください。")
    return int(failed)


def events_e2e(root, cli, run, stage):
    """合成ハブで毎分の run と、別の周期で動く batch を順に進める。"""
    import event_cards
    import event_list
    import event_triage
    import learning
    import obsidian_frontend as ob
    import posts as post_store
    import stages

    stage("投稿の振り分け環境の準備")
    hub, vault = root / "events-hub", root / "vault"
    shared, private = root / "aggregated", root / "aggregated-private"   # 集約マークダウンの共有・非共有の置き場所
    vault.mkdir()
    shared.mkdir()
    private.mkdir()

    def command(*args):
        return run(cli, *args, "--dir", hub)

    command("goal", "init", "--workspace")
    command("vault", "setup", "--vault", vault)
    policy = runner.read_export_json(hub / "policy.json")
    policy["discovery"] = {"enabled": True, "collectors": {
        "posts": {"enabled": True, "harvest": False},
    }}
    # 人がメモ帳で直した設定（BOM 付き・CRLF）でも読めること。
    runner.write_export_json(hub / "policy.json", policy)
    windows_text(hub / "policy.json")
    path_config = layout.at(hub, ob.CONFIG)
    config = ob.read(path_config)
    config["events"] = "以前の設定"   # 廃止した設定は、形が壊れていても読まずに残す
    ob.save(path_config, config)
    runner.write_export_json(hub / stages.CONFIG, {
        "posts": {"public": [str(shared)], "private": [str(private)],
                  "allow_private_copilot": False},
        "event_triage": {"learning": True},
        "today_pilot": {"enabled": True, "private_hub": True, "private_vault": False, "sources": ["teams"],
                        "prepare_candidates": False, "copilot_dispatch": False, "write_vault": True, "ui_approve": True},
        "knowledge_digest": {"min_units": 1, "max_topics": 10},   # 投稿が少ないので、1 スレッドの語からでもまとめを作る
    })
    windows_text(hub / stages.CONFIG)
    threads: dict[tuple, list] = {}
    clock = [datetime.now().astimezone() - timedelta(hours=1)]

    def post(title, body, thread, channel="teams/general", place=None, **fields):
        """外の仕組みの役: スレッドごとの集約マークダウン（1 ファイル複数投稿）に投稿を足して書き直す。"""
        folder = place or shared
        clock[0] += timedelta(minutes=1)
        key = (folder, thread)
        threads.setdefault(key, []).append(dict(id=title, posted_at=clock[0].isoformat(timespec="seconds"),
                                                author="合成", channel=channel, title=title, body=body, **fields))
        digest = hashlib.sha256(f"{channel}\0{thread}".encode("utf-8")).hexdigest()[:8]
        path = folder / "teams" / f"{thread}-{digest}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        visibility = "private" if folder == private else "public"
        lines = ["---", "schema_version: 1", "source: teams", f"scope: {channel}", f"visibility: {visibility}",
                 f"thread_id: {thread}", f"updated_at: {clock[0].isoformat(timespec='seconds')}",
                 f"count: {len(threads[key])}", "---", ""]
        for row in threads[key]:
            row = dict(row)
            text = row.pop("body")
            lines += [f"## {row['posted_at']} {row['author']}"]
            lines += [f"{name}: {'true' if value is True else value}" for name, value in row.items()]
            lines += ["", text, ""]
        path.write_text("\n".join(lines), encoding="utf-8")
        return path

    tomorrow = datetime.now().date() + timedelta(days=1)
    post("期限", "見積書を提出してください", "due", due_at=tomorrow.isoformat())
    post("連絡", "資料を置きました", "general", "teams/public")
    # Windows の同期クライアントが書き直した形（BOM 付き・CRLF）の集約マークダウン。
    crlf_item = windows_text(post("案内", "会場が決まりました", "venue"))
    post("返信", "参加可否を返信してください", "reply", needs_reply=True)
    post("相談", "定例の議題について", "meeting", "teams/chat/dm", place=private)   # 非共有の置き場所（DM）
    post("通知", "監視で障害を検出しました", "alarm", thread_rule="system")
    # 大文字小文字だけ違う題・スレッド・チャンネル。Windows で同じファイルに畳まれず、別の出来事のまま残ること。
    post("Deploy", "本番へ反映しました", "Deploy", "teams/General")
    post("deploy", "検証環境へ反映しました", "deploy")
    # 共有の置き場所に紛れた非共有のファイルは読まない（台帳にも画面にも出ない）。
    leaked = shared / "teams" / "leaked.md"
    leaked.write_text("---\nschema_version: 1\nsource: teams\nscope: dm\nvisibility: private\nid: 漏れ\n"
                      f"posted_at: {clock[0].isoformat(timespec='seconds')}\nauthor: 合成\n---\n非共有の本文\n",
                      encoding="utf-8")
    # 取得元やチャネルの名前では区分を決めない。共有の置き場所のチャットは共有として読む。
    post("共有チャット", "チャットの本文", "chat", "teams/chat/person")

    def snapshot():
        return {p: p.read_bytes() for folder in (shared, private) for p in folder.rglob("*.md")}

    old_notes: dict[Path, bytes] = {}   # 以前の版が残した出来事ノート（人が印を付けた後の中身）

    def ledger():
        return ob.read(layout.at(hub, event_list.STATE))

    def no_surface():
        """ノート・一覧を新しく作らず、以前のノートも書き換えない。"""
        found = {p for p in (vault / "agent/events").rglob("*") if p.is_file()}
        require(found == old_notes.keys(), f"出来事の面が増減しました {sorted(p.name for p in found ^ old_notes.keys())}")
        require(all(p.read_bytes() == data for p, data in old_notes.items()), "以前の出来事ノートを書き換えました")
        require(not list(vault.rglob("events.base")), "廃止した一覧を配りました")

    def sync(expected, hold=()):
        with held_open(hold):
            command("run", "--settle-sec", "0")
        no_surface()
        state = ledger()
        titles = {item["identity"]: item["title"] for item in post_store.scan(hub)}
        by_title = {titles[event["identities"][0]]: dict(event, id=key) for key, event in state["events"].items()}
        require(len(state["events"]) == len(expected) and by_title.keys() == expected.keys(),
                f"出来事 {len(state['events'])} 件 {list(by_title)}、期待値 {list(expected)}")
        for title, wanted in expected.items():
            event = by_title[title]
            require(event["triage_rule"]["level"] in range(5), f"{title}: 判定がありません")
            require(event["direction"] == wanted, f"{title}: 方向性 {event['direction']!r}、期待値 {wanted!r}")
        require(sum(state["source_counts"].values()) == len(titles),
                f"出典 {len(titles)} 件と状態の合計 {state['source_counts']} が一致しません")
        return by_title

    def old_note(event, title, **checks):
        """以前の版が作ったノートに、人がチェックを付けてメモ帳で保存した形。"""
        rule = event["triage_rule"]
        path = vault / "agent/events" / f"{event['id']}-出来事.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        ob.create(path, dict(note_type="goalie-event", category="出来事", event_id=event["id"], title=title,
                             triage_rule=rule["stratum"], triage_shadow_version=rule["version"],
                             triage_shadow_decision_id=rule["decision_id"], **checks), "## 投稿\n\n以前の本文")
        old_notes[path] = windows_text(path).read_bytes()

    def press(label):
        """「今日」に描かれたボタンの値を、Obsidian と同じ形で書き込む。"""
        path = vault / "agent/today.md"
        text = path.read_text(encoding="utf-8-sig")
        require(f"label: {label}" in text, f"「今日」に「{label}」がありません")
        block = text[text.index(f"label: {label}"):]
        key = block.split("bindTarget: ")[1].split("\n")[0].strip()
        value = block.split('value: "')[1].split('"')[0]
        path.write_text(text.replace("---\n", f'---\n{key}: "{value}"\n', 1), encoding="utf-8")

    def batch(hold=()):
        stage("バッチの段 (batch)")
        # 待ち時間だけを省き、判定・学習の台帳は残す。goalie は集約マークダウンを書き換えない。
        layout.at(hub, stages.BATCH).unlink(missing_ok=True)
        before = snapshot()
        with held_open(hold):
            command("batch")
        require(snapshot() == before, "goalie が集約マークダウンを書き換えました")

    stage("投稿の取り込み・提案の方向性 (run)")
    expected = {"案内": "", "期限": "予定に入れる", "連絡": "", "返信": "返信案", "相談": "", "通知": "",
                "Deploy": "", "deploy": "", "共有チャット": ""}
    # 同期クライアントが入力を開いたままでも、読むだけの run は止まらない。
    before = snapshot()
    events = sync(expected, hold=[crlf_item])
    require(snapshot() == before, "goalie が集約マークダウンを書き換えました")
    page = (vault / "agent/today.md").read_text(encoding="utf-8-sig")
    for text, name in (("非共有の本文", "共有の置き場所にある非共有のファイル"),
                       ("定例の議題", "非共有の投稿")):
        require(text not in page, f"{name}を「今日」に出しました")
    require("この画面には非共有の判断は出ません" in page and "決めることはありません" not in page,
            "表示を絞っていることが「今日」に出ていません")
    for title, level in (("期限", 4), ("返信", 4), ("連絡", 2)):
        require(events[title]["triage_rule"]["level"] == level, f"{title}: 初期判定が L{level} ではありません")
    batch(hold=[crlf_item])
    stage("振り分けの模擬実行 (batch event_triage)")
    command("batch")
    pending = ob.read(layout.at(hub, event_triage.LEDGER)).get("pending")
    require(pending, "振り分け依頼が台帳にありません")
    require(events["相談"]["visibility"] == "private" and
            all(e["event"] != events["相談"]["id"] for e in pending["events"]),
            "渡さない設定なのに、非共有の投稿が振り分け依頼に入りました")
    stage("ナレッジのまとめ (batch knowledge_digest)")
    # まとめの段で、集約マークダウンから話題ごとのまとめを Wiki（既定 llm-wiki）に書く。
    wiki = vault / "llm-wiki"
    shared_notes = sorted((wiki / "digest").glob("*.md"))
    private_notes = sorted((wiki / "private/digest").glob("*.md"))
    require(shared_notes and private_notes,
            f"まとめがありません（共有 {len(shared_notes)} 件・非共有 {len(private_notes)} 件）")
    shared_digest = "".join(p.read_text(encoding="utf-8-sig") for p in shared_notes)
    require("generated_by: goalie" in shared_digest and "見積書" in shared_digest, "共有のまとめの骨格が不正です")
    require("定例の議題" not in shared_digest and "非共有の本文" not in shared_digest,
            "共有のまとめに非共有の投稿が出ました")
    require(any("定例の議題" in p.read_text(encoding="utf-8-sig") for p in private_notes),
            "非共有の投稿のまとめが private/ にありません")

    def answer_job(job_id, payload):
        require(job_id in command("job", "next"), f"依頼 {job_id} を取得できません")
        command("job", "dispatched", "--id", job_id)
        if runner.job_meta(runner.box_of(hub), "dispatched", job_id).get("hub_worker"):
            command("job", "start", "--id", job_id)
        answer = json.dumps(payload, ensure_ascii=False)
        command("job", "finish", "--id", job_id, "--status", "ok", "--note", "処理しました。\n" + answer)

    card = dict(ask="会場の案内を関係者に共有しますか？", background="会場が決まったと連絡が届いた",
                recommend="共有用の下書きを作る", why="開催までに伝える必要がある", unknown="", draft="会場が決まりました。", sources=["s0"])
    rows = [dict(id=e["id"], summary="合成判定", level=3, reason="確認が必要", next="内容を確認",
                 card=card if e["event"] == events["案内"]["id"] else None) for e in pending["events"]]
    answer_job(pending["job_id"], dict(batch_id=pending["batch_id"], events=rows))
    old_note(events["連絡"], "連絡", pinned=True, triage_fixed="L1")
    old_note(events["相談"], "相談", dismiss=True)
    old_note(events["通知"], "通知", dismiss=True)
    batch()
    stage("振り分けの回収・以前のノートの見送り")
    command("batch")
    events = sync(expected)
    require((events["案内"]["triage_rule"]["by"], events["案内"]["triage_rule"]["level"]) == ("AI", 3),
            "案内に模擬判定 L3 が反映されません")
    for name in ("相談", "通知"):
        require(events[name]["status"] == event_list.DISMISSED, f"{name}: 見送りが未反映です")
    require(all(events[name]["status"] == event_list.OPEN for name in ("連絡", "期限", "返信")),
            "印の無い出来事を見送りました")

    stage("今日のカードから提案まで")
    press("提案を作る（承認は別に確認）")
    sync(expected)      # 「今日」の同期が答えを受け取る
    events = sync(expected)
    queue = hub / ".goalie/discovery/proposals"
    chosen = [ob.read(p) for p in queue.glob("pf*.json")]
    require([(row["title"], row["status"]) for row in chosen] == [(card["ask"], "pending")],
            "今日のカードの答えが、承認待ちの提案になりません")
    require(events["案内"]["propose"]["proposal_id"] == chosen[0]["id"], "台帳から提案をたどれません")
    require(ledger()["source_counts"].get("提案化") == 1, "提案にした投稿の件数が合いません")
    require(all(row["event"] != events["案内"]["id"] for row in event_cards.load(hub)["cards"]),
            "答えたカードが残りました")

    stage("見送り後の会話と通知の再発")
    post("続報", "議題を追加しました", "meeting", "teams/chat/dm", place=private)
    post("再通知", "同じ障害を再検出しました", "alarm", thread_rule="system")
    expected.update({"続報": "", "再通知": "再発防止を検討"})
    events = sync(expected)
    require(not events["続報"]["recurrence"] and "前回は見送り" in events["再通知"]["recurrence"],
            "会話の続きと通知の再発を区別できません")

    stage("以前のノートからの提案の下書きと回収")
    old_note(events["返信"], "返信", propose=True)
    events = sync(expected)
    draft = events["返信"]["propose"]
    require(draft["status"] == event_list.WORKING, f"下書きの状態 {draft['status']!r}")
    proposal = dict(title="参加可否の返信案を作る", why="出欠の確認が届いた", steps=["予定を確認", "返信案を作成"],
                    done_when="返信案ができた", size="small", risk="readonly", route="one-shot")
    answer_job(draft["job_id"], dict(draft_id=draft["draft_id"], proposal=proposal))
    events = sync(expected)

    def check_result(events):
        ideas = [p for p in (vault / "agent/ideas").glob("*.md")
                 if proposal["title"] in p.read_text(encoding="utf-8-sig")]
        require(len(ideas) == 1, f"返信の提案ノートが不正です（{len(ideas)} 件）")
        require(events["返信"]["propose"]["status"] == event_list.READY, "返信の提案が回収されません")
        require(len(list(queue.glob("pf*.json"))) == 2, "提案が重複しました")

    check_result(events)
    stage("学習台帳")
    lessons_path = layout.at(hub, learning.LEDGER)
    lessons = lessons_path.read_text(encoding="utf-8-sig").splitlines()
    titles = {event["id"]: title for title, event in events.items()}
    feedback = []
    for line in lessons:
        row = json.loads(line)
        target = row.get("corrected_to") or row["candidate"]
        feedback.append((titles[row["subject"]["id"]], row["op"], target))
    for entry in [("返信", "propose", "L4"), ("連絡", "pin", "L3"), ("連絡", "fix", "L1")]:
        require(feedback.count(entry) == 1, f"学習の記録 {entry} が不正です {feedback}")
    require(len(feedback) == len(set(feedback)), f"学習が重複しました {feedback}")
    require({title for title, *_ in feedback} <= {"連絡", "相談", "通知", "返信"},
            f"印の無い出来事を学習しました {feedback}")
    batch()
    stage("再実行")
    # 変わらないノートと集約マークダウンは置き換えない。Windows で開いたままのファイルを置き換えようとすると
    # 失敗するため、開いたまま再実行し、ファイルの実体（inode・ファイル番号）が変わらないことも確かめる。
    kept = [*old_notes, *(vault / "agent/ideas").glob("*.md"), *snapshot()]
    identity = {p: p.stat().st_ino for p in kept}
    check_result(sync(expected, hold=kept))
    require(lessons_path.read_text(encoding="utf-8-sig").splitlines() == lessons, "学習が重複しました")
    batch(hold=kept)
    changed = [p.name for p in kept if p.stat().st_ino != identity[p]]
    require(not changed, f"再実行で変わらないファイルを置き換えました {changed}")
    require(ob.read(path_config)["events"] == "以前の設定", "廃止した設定を書き換えました")
    stage("大文字小文字だけ違う名前")
    clashes = case_collisions(hub, vault, shared, private)
    require(not clashes, "Windows で同じ名前になるファイルがあります "
            + ", ".join(f"{a.relative_to(root)} / {b.relative_to(root)}" for a, b in clashes))


def derivatives_e2e(root, cli, run, stage):
    """公開の投稿から派生物を作る → 投稿を非共有にする → 棚卸しで止まる。旧形式は保留し、doctor は件数だけ。"""
    import derivatives
    import discovery
    import posts as post_store
    import stages

    stage("派生物の出典照合の準備")
    hub, shared, private = root / "derivative-hub", root / "derivative-shared", root / "derivative-private"
    shared.mkdir()
    private.mkdir()
    run(cli, "goal", "init", "--workspace", "--dir", hub)
    runner.write_export_json(hub / stages.CONFIG, {"posts": {"public": [str(shared)], "private": [str(private)],
                                                             "sources": {"teams": "public"}}})
    windows_text(hub / stages.CONFIG)
    title = "共有から外れる題"

    def post(folder):
        stamp = datetime.now().astimezone().isoformat(timespec="microseconds")
        path = folder / "teams" / "d1.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(["---", "schema_version: 1", "source: teams", "scope: general",
                                   f"visibility: {'private' if folder == private else 'public'}", "id: d1",
                                   "posted_at: 2026-12-26T09:00:00+09:00", "author: 合成", f"title: {title}",
                                   f"updated_at: {stamp}", "---", "見積りの相談です", ""]), encoding="utf-8")
        return path

    post(shared)
    identity = post_store.scoped_key("teams", "general", "d1")
    item = {row["identity"]: row for row in post_store.load(hub)[0]}[identity]
    box = runner.box_of(hub)
    job = runner.submit(box, f"{title} の下書き", "event-draft", intake_guard={
        "identities": [identity], "visibility": "public", "hashes": {identity: item["content_hash"]}, "shared": False})
    folder = discovery.index_dir(hub)
    (folder / "proposals").mkdir(parents=True, exist_ok=True)
    evidence = [{"kind": "post_event", "source_path": str(shared), "signal_id": "s-d1", "visibility": "public",
                 "locations": [identity], "content_hash": item["content_hash"],
                 "roots": [{"collector": "posts", "root": str(shared)}]}]
    proposal = dict(id="pf-e2e", status="pending", title=title, why="相談が来た", size="small", risk="readonly",
                    suggested_route="one-shot", received_at=datetime.now().astimezone().isoformat(),
                    evidence=evidence, signal_ids=["s-d1"], decision=None, append_target=None, origin="events",
                    source_ids=[identity])
    runner.write_export_json(folder / "proposals" / "pf-e2e.json", proposal)
    runner.write_export_json(folder / "evaluation.json", {"id": "e-e2e", "sources": {"出典1": evidence},
                                                          "remaining": 1, "work_ids": [], "source_ids": [identity]})
    prompt = folder / "prompt.md"
    prompt.write_text(f"{title} を評価する", encoding="utf-8")
    run(cli, "system", "derivatives", "run", "--dir", hub)
    require(derivatives.summary(hub)["holds"] == 0, "公開のままの派生物が保留になりました")

    stage("非共有化と棚卸しでの停止")
    (shared / "teams" / "d1.md").unlink()
    post(private)
    run(cli, "system", "derivatives", "run", "--dir", hub)
    run(cli, "system", "derivatives", "run", "--dir", hub)   # 2 回目で照合し直しても結果は同じ（冪等）
    require((box / "tmp" / f"{job}.withdrawn.md").is_file() and not (box / "pending" / f"{job}.md").exists(),
            "非共有になった投稿の依頼が取り下げられていません")
    require(not prompt.exists(), "非共有になった投稿の prompt.md が残っています")
    require(runner.read_export_json(folder / "proposals" / "pf-e2e.json").get("visibility") == "private",
            "非共有になった投稿の提案が非共有になっていません")

    stage("旧形式の保留")
    legacy = runner.submit(box, "出典のない旧い下書き", "event-draft")
    run(cli, "system", "derivatives", "run", "--dir", hub)
    first = derivatives.load_state(hub)["holds"].get(f"job:{legacy}", {}).get("since")
    run(cli, "system", "derivatives", "run", "--dir", hub)
    require((box / "held" / "unguarded" / f"{legacy}.md").is_file() and first
            and derivatives.load_state(hub)["holds"][f"job:{legacy}"]["since"] == first,
            "出典 ID のない旧形式の依頼が一度だけ保留になっていません")

    stage("派生物の出典照合の表示")
    shown = run(cli, "system", "doctor", "--dir", hub, ok=(0, 1))
    line = next((text for text in shown.splitlines() if "派生物の出典照合" in text), "")
    require("保留 1 件" in line, f"doctor の派生物の行が不正です: {line!r}")
    require(all(secret not in shown for secret in (identity, title, "d1.md", "pf-e2e")),
            "doctor に非共有の題・ID・ファイル名が出ました")


def e2e(args):
    hub = Path(args.dir).expanduser().resolve() if args.dir else None
    phase = "テスト環境の準備"
    try:
        settings = {}
        if hub is not None:
            saved = runner.read_export_json(hub / runner.BOX_NAME / "setup-state.json")
            settings = saved.get("settings")
            require(isinstance(settings, dict), "ウィザードの settings が不正です")
        watch = Path(args.change_watch or settings.get("change_watch_path") or WATCH / "change_watch.py")
        bridge = Path(args.bridge or (
            Path(settings["root_dir"]) / "change-watch/teams_bridge.py" if settings.get("root_dir")
            else WATCH / "agents/teams-sharepoint-bridge-agent/teams_bridge.py"
        ))
        watch = watch.expanduser().resolve()
        bridge = bridge.expanduser().resolve()
        access(watch, os.R_OK)
        access(bridge, os.R_OK)
        python = [sys.executable, "-B"]
        watch_cmd = [*python, str(watch)] if watch.suffix.lower() in (".py", ".pyz") else [str(watch)]
        with tempfile.TemporaryDirectory(prefix="goalie-e2e-") as directory:
            root = Path(directory).resolve() / E2E_FOLDER
            root.mkdir()
            env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8",
                   "TMPDIR": str(root), "TMP": str(root), "TEMP": str(root)}
            for key in ("TEAMS_BRIDGE_GOALIE_JOB", "TEAMS_BRIDGE_LEDGER"):
                env.pop(key, None)

            def run(command, *options, ok=(0,)):
                # 子は UTF-8 で出す約束だが、exe 版の change-watch や OS のエラーが cp932 で混ざっても
                # 読み取りで落とさず、不合格の理由として表示する。
                result = subprocess.run([*command, *map(str, options)], cwd=root, env=env,
                                        capture_output=True, encoding="utf-8", errors="replace", timeout=60)
                require(result.returncode in ok,
                        f"終了コード {result.returncode} {result.stderr.strip() or result.stdout.strip()}")
                return result.stdout.strip()

            hub, target, inbox, outbox, artifacts = (root / name for name in
                                                      ("hub", "target", "inbox", "outbox", "artifacts"))
            for folder in (hub, target, inbox, outbox, artifacts):
                folder.mkdir()
            box = runner.box_of(hub)
            runner.ensure_box(box)
            targets = box / runner.TARGETS
            runner.save_targets(box, {"default": "test", "targets": {"test": {"dir": str(target), "mode": "result", "steps": False}}})
            ledger = box / "submitted.json"
            runner.write_export_json(ledger, {})
            config = root / "watch.json"
            runner.write_export_json(config, {"version": 1, "state_dir": str(root / "watch-state"),
                "sources": {"teams-requests": {"folder": {"path": str(inbox), "include": ["*.json"],
                                                         "content": "json", "settle_sec": 0}}}})
            request_id = "synthetic-e2e"
            runner.write_export_json(inbox / f"{request_id}.json", {
                "request_id": request_id, "team_id": "local-test", "channel_id": "local-test",
                "message_id": request_id, "author": "synthetic", "target": "test",
                "posted_at": datetime.now(timezone.utc).isoformat(), "text": "合成テストの依頼です。",
            })
            windows_text(inbox / f"{request_id}.json")   # 同期フォルダの依頼が BOM 付き・CRLF でも受け付ける

            phase = "依頼の検出と受付"
            watch_args = [*watch_cmd, "--config", str(config)]
            change = json.loads(run(watch_args, "get", "--source", "teams-requests", "--consumer", "bridge",
                                    "--watch", "sha256", "--one", "--initial", "emit"))
            require(change.get("kind") == "appeared" and change["record"]["rel"] == f"{request_id}.json",
                    "同期 inbox の偽依頼が検出されませんでした")
            plugin = [*watch_args, "--plugin", str(bridge)]
            intake = ["--inbox", inbox, "--name", change["record"]["rel"], "--targets", targets, "--ledger", ledger]
            require(run(plugin, "check-file", *intake) == "submit", "偽依頼が受付を通りませんでした")
            submitted = json.loads(run(plugin, "submit", *intake, "--jobs-py", args.goalie, "--python", sys.executable))
            job_id = submitted.get("job")
            require(submitted.get("status") == "submitted" and runner.safe_export_id(job_id, runner.JOB_ID),
                    "偽依頼が提出されませんでした")
            run(watch_args, "commit", "--source", "teams-requests", "--consumer", "bridge", "--", change["key"])
            require(run(plugin, "check-file", *intake) == "done", "提出済み判定が機能していません")

            phase = "模擬セッションでの実行"
            job = [*python, str(args.goalie), "job"]
            output = run(job, "next", "--dir", hub)
            require(job_id in output and "合成テストの依頼です。" in output, "偽依頼が取得されませんでした")
            run(job, "dispatched", "--dir", hub, "--id", job_id)
            if runner.job_meta(runner.box_of(hub), "dispatched", job_id).get("hub_worker"):
                run(job, "start", "--dir", hub, "--id", job_id)
            report = "合成テストの処理が完了しました。"
            artifact = artifacts / "report.txt"
            artifact.write_text(report, encoding="utf-8")
            run(job, "finish", "--dir", hub, "--id", job_id, "--status", "ok", "--note", report, "--artifact", artifact)

            phase = "結果と成果物の回収"
            export = ["system", "jobs", "export", "--dir", hub, "--ledger", ledger, "--outbox", outbox,
                      "--artifact-root", artifacts]
            goalie_cli = [*python, str(args.goalie)]
            require(json.loads(run(goalie_cli, *export))["exported"] == [request_id], "結果が出力されませんでした")
            result = runner.read_export_json(outbox / f"{request_id}.result.json")
            require((result["request_id"], result["job_id"], result["status"], result["report"])
                    == (request_id, job_id, "ok", report), "出力された結果が模擬実行と一致しません")
            require((outbox / result["artifacts"][0]["path"]).read_text(encoding="utf-8-sig") == report,
                    "回収した成果物が模擬実行と一致しません")
            require(json.loads(run(goalie_cli, *export))["skipped"] == [request_id], "結果の再出力抑止が機能していません")

            def stage(name):
                nonlocal phase
                phase = name

            events_e2e(root, [*python, str(args.goalie)], run, stage)
            derivatives_e2e(root, [*python, str(args.goalie)], run, stage)

            phase = "旧設定の選択削除"
            wizard = load_wizard()
            sample = root / "legacy-goalie.json"
            kept = {"posts": {"sources": [], "allow_private_copilot": False}, "today_pilot": {"enabled": False}}
            sample.write_text(json.dumps({**kept, "posts": {**kept["posts"], "wiki": "old"}}), encoding="utf-8")
            wizard.replace_file(sample, wizard.without_legacy_keys(sample.read_bytes(), ["posts.wiki"]))
            require(json.loads(sample.read_text(encoding="utf-8")) == kept, "旧設定以外が変わりました")
    except (OSError, ValueError, TypeError, KeyError, IndexError, StopIteration, subprocess.SubprocessError) as error:
        print(f"合成 E2E 不合格 ({phase}) — {error}", file=sys.stderr)
        return 1
    print("合成 E2E 合格。依頼の受付・模擬実行・結果と成果物の回収・集約マークダウンからの振り分け・今日のカードからの提案・以前の出来事ノートの取り込み・ナレッジのまとめ・非共有の扱い・固定・学習・再実行・旧設定の選択削除・派生物の出典照合（非共有化での停止・旧形式の保留）を確認し、テストフォルダを削除しました。")
    print(f"Windows 条件: 空白と日本語を含むフォルダ（{E2E_FOLDER}）、BOM 付き・CRLF の入力、"
          "大文字小文字だけ違う名前、開いたままのファイル。")
    return 0


# ---------------------------------------------------------------- テストイベントの経路追跡

TRACE_STAGES = ("1. 同期 inbox", "2. 受付記録", "3. ハブ受け箱", "4. outbox")
TRACE_JOB_STATES = ("pending", "running", "dispatched", "done")
TRACE_PROMPT_COMMAND = re.compile(r'"(?P<script>[^"\n]+)" next --dir "(?P<dir>[^"\n]+)"')


def stamp(path):
    """ファイルの更新時刻（ローカル時刻）。無ければ None。"""
    try:
        return datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat(timespec="seconds")
    except OSError:
        return None


def safe_text(value, limit=200):
    """画面に出す文字列から秘密情報らしき値を伏せ、長さを抑える。"""
    text = SECRET_VALUE.sub("（伏せ字）", str(value))
    for pattern in OUTBOX_SECRET_PATTERNS.values():
        text = pattern.sub("（伏せ字）", text)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit] + "…"


def trace_paths(args, hub):
    """doctor と同じ規則で、ウィザードの記録から運用パスを決める。記録が読めなくても既定値で進める。"""
    settings = {}
    try:
        saved = runner.read_export_json(hub / runner.BOX_NAME / "setup-state.json").get("settings")
        if isinstance(saved, dict):
            settings = {key: value for key, value in saved.items()
                        if not isinstance(value, str) or "\x00" not in value}
    except (OSError, ValueError, RecursionError):
        pass

    def path(explicit, key, fallback):
        saved = settings.get(key)
        usable = isinstance(saved, str) and saved and Path(saved).is_absolute()
        return Path(explicit or (saved if usable else fallback)).expanduser().resolve()

    root = path(None, "root_dir", hub.parent)
    return settings, {
        "root": root,
        "sync": path(args.sync_dir, "sync", path(None, "sync_placeholder", root / "sync")),
        "dag": (Path(args.dag).expanduser().resolve() if args.dag
                else path(None, "dagu", root / "dagu") / "agent-cycle.yaml"),
        "artifacts": path(args.artifact_dir, "artifacts", root / "artifacts"),
        "prompt": path(args.prompt, "copilot", hub / "copilot-automation-prompt.txt"),
    }


def dag_trace_info(dag):
    """agent-cycle の YAML から、受付記録・違反ログ・change-watch 設定の場所を寛容に読む（検証は dag_check）。"""
    info = {}
    try:
        import yaml
        document = yaml.safe_load(dag.read_text(encoding="utf-8-sig"))
    except Exception:  # noqa: BLE001 - 読めなければ既定の場所で追跡を続ける
        return info
    if not isinstance(document, dict):
        return info
    env = {}
    raw_env = document.get("env", [])
    for item in raw_env if isinstance(raw_env, list) else [raw_env]:
        if isinstance(item, dict):
            env.update({key: value for key, value in item.items() if isinstance(value, str)})
    steps = document.get("steps")
    for step in steps if isinstance(steps, list) else []:
        action = step.get("with") if isinstance(step, dict) else None
        args = action.get("args") if isinstance(action, dict) else None
        if not isinstance(args, list):
            continue
        args = [env.get(arg[2:-1], arg) if isinstance(arg, str) and arg.startswith("${") and arg.endswith("}")
                else arg for arg in args]
        for option, key in (("--ledger", "ledger"), ("--log", "invalid"), ("--config", "config")):
            if option in args and args.index(option) + 1 < len(args):
                value = args[args.index(option) + 1]
                if isinstance(value, str) and Path(value).is_absolute():
                    info.setdefault(key, Path(value))
    return info


def watch_state_db(config):
    """change-watch の状態ファイル。Dagu の get が動くたびに更新される。"""
    try:
        state = yaml_object(config).get("state_dir")
    except (OSError, ValueError):
        return None
    return Path(state).expanduser() / "state.db" if isinstance(state, str) and Path(state).is_absolute() else None


def find_job(box, request_id, job):
    """受け箱の各状態から依頼を探す。台帳のジョブ ID が無ければ依頼文の相関マーカーで探す。"""
    marker = f"<!-- teams-bridge:request={request_id} "
    found = {}
    for state in (*TRACE_JOB_STATES, "results"):
        folder = box / state
        if isinstance(job, str) and runner.safe_export_id(job, runner.JOB_ID):
            path = folder / f"{job}.md"
            if path.is_file():
                found[state] = path
            continue
        if state == "results":
            continue
        try:
            candidates = sorted(folder.glob("*.md"))
        except OSError:
            continue
        for path in candidates:
            try:
                with path.open(encoding="utf-8", errors="replace") as stream:
                    if marker in stream.read(HIDDEN_SCAN_MAX_BYTES):
                        found[state] = path
                        job = path.stem
                        break
            except OSError:
                continue
    if job and "results" not in found and (box / "results" / f"{job}.md").is_file():
        found["results"] = box / "results" / f"{job}.md"
    return job, found


def trace_request_file(request, path, request_id, box):
    """受付（teams_bridge の様式検査）で違反になる典型を、依頼本文を表示せずに調べる。"""
    if not isinstance(request, dict):
        return "依頼の JSON がオブジェクトではありません"
    if request.get("request_id") != request_id or path.name != f"{request_id}.json":
        return "request_id とファイル名が一致しません"
    for field in ("team_id", "channel_id", "message_id", "author", "posted_at", "text"):
        value = request.get(field)
        if not (isinstance(value, str) and value.strip()):
            return f"{field} が空です"
    if "target" not in request:
        return None
    target = request["target"]
    if not isinstance(target, str):
        return "target が未設定（null）です。受付で様式違反になります"
    try:
        targets = runner.read_export_json(box / runner.TARGETS).get("targets")
    except (OSError, ValueError, RecursionError):
        return None  # targets.json の不備は doctor の targets.json 診断で扱う
    entry = targets.get(target) if isinstance(targets, dict) else None
    if not isinstance(entry, dict) or not ("mode" in entry or "gitlab_project" in entry):
        return f"target「{safe_text(target, 60)}」が targets.json に Teams 用の宛先として登録されていません"
    if not (isinstance(entry.get("dir"), str) and Path(entry["dir"]).is_dir()):
        return f"宛先「{safe_text(target, 60)}」の dir がこの PC にありません"
    return None


def invalid_entries(log, request_id):
    """違反ログのうち、この依頼の記録（新しい順）。"""
    entries = []
    try:
        with log.open(encoding="utf-8", errors="replace") as stream:
            for line in stream:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if isinstance(entry, dict) and entry.get("request_id") == request_id:
                    entries.append(entry)
    except OSError:
        return []
    return entries[::-1]


def trace_test_event(args):
    """テストイベントが受付からハブ・outbox までどこまで進んだかを、ファイルだけを読んで追う。"""
    request_id = args.trace_test_event
    if not runner.safe_export_id(request_id, runner.REQUEST_ID):
        print("request_id は英数字で始まる 1〜128 文字の英数字・ピリオド・下線・ハイフンにしてください。", file=sys.stderr)
        return 2
    hub = Path(args.dir).expanduser().resolve()
    box = hub / runner.BOX_NAME
    settings, paths = trace_paths(args, hub)
    sync, dag, prompt = paths["sync"], paths["dag"], paths["prompt"]
    info = dag_trace_info(dag)
    ledger_path = info.get("ledger", box / "submitted.json")
    invalid_path = info.get("invalid", box / "invalid.jsonl")
    config = info.get("config", paths["root"] / "change-watch/change-watch.yaml")
    rows = {}        # 段階 → (確認 / 未到達 / 異常, 根拠)
    reached = 0      # 確認できた最後の段階（0 は何も確認できない）
    blocker = None   # 止まった原因が分かった場合の「次に直すべき 1 点」

    # 1. 同期 inbox
    request_file = sync / "inbox" / f"{request_id}.json"
    file_issue = None
    if request_file.is_file():
        try:
            request = runner.read_export_json(request_file)
        except (OSError, ValueError, RecursionError):
            file_issue = "依頼ファイルを JSON として読めません（同期途中・オンライン専用の可能性）"
        else:
            file_issue = trace_request_file(request, request_file, request_id, box)
        evidence = f"{request_file} あり（更新 {stamp(request_file)}）"
        if file_issue:
            rows[1] = ("異常", f"{evidence}。{file_issue}")
        else:
            rows[1] = ("確認", evidence)
        reached = 1
    elif not (sync / "inbox").is_dir():
        rows[1] = ("未到達", f"同期 inbox {sync / 'inbox'} がありません")
    else:
        rows[1] = ("未到達", f"{request_file} がありません")

    # 2. 受付記録
    ledger_entry = None
    try:
        ledger = runner.read_export_json(ledger_path)
    except FileNotFoundError:
        ledger, ledger_note = None, f"{ledger_path} がありません"
    except (OSError, ValueError, RecursionError) as error:
        ledger, ledger_note = None, f"{ledger_path} を読めません（{safe_text(error, 80)}）"
    else:
        ledger_note = f"{ledger_path}（更新 {stamp(ledger_path)}）に記録なし"
        ledger_entry = next((entry for key, entry in ledger.items()
                             if key.lower() == request_id.lower() and isinstance(entry, dict)), None)
    invalids = invalid_entries(invalid_path, request_id)
    if ledger_entry is not None:
        job = ledger_entry.get("job")
        rows[2] = ("確認", f"{ledger_path} に記録あり（提出 {safe_text(ledger_entry.get('submitted_at', '不明'), 40)}、"
                         f"ジョブ {safe_text(job or '不明', 80)}、宛先 {safe_text(ledger_entry.get('target', '不明'), 60)}）")
        reached = 2
    elif invalids:
        errors = invalids[0].get("errors")
        detail = "、".join(safe_text(error, 120) for error in errors) if isinstance(errors, list) else "内容不明"
        rows[2] = ("異常", f"{invalid_path} に様式違反として記録（{safe_text(invalids[0].get('at', '時刻不明'), 40)}）: {detail}")
        blocker = blocker or (f"様式違反を直す: {detail}。直した依頼ファイルを同期 inbox に置き直すと、"
                              "内容が変わったものとして次の巡回で再検査されます。")
        reached = max(reached, 1)
    else:
        rows[2] = ("未到達", ledger_note)

    # 3. ハブ受け箱
    job_box = box
    if ledger_entry is not None and isinstance(ledger_entry.get("dir"), str):
        job_box = Path(ledger_entry["dir"]).expanduser() / runner.BOX_NAME
    job, found = find_job(job_box, request_id, ledger_entry.get("job") if ledger_entry else None)
    elsewhere = not same_path(job_box, box)
    if found:
        state = next(state for state in ("results", "done", "dispatched", "running", "pending") if state in found)
        evidence = "、".join(f"{name}/{found[name].name}（更新 {stamp(found[name])}）" for name in found)
        rows[3] = ("確認", f"{job_box} の {evidence}")
        reached = max(reached, 3)
        if elsewhere:
            rows[3] = ("異常", f"{rows[3][1]}。ハブ {hub} ではなく別の受け箱に置かれています")
    else:
        state = None
        rows[3] = ("未到達", f"{job_box} の pending・running・dispatched・done・results に該当する依頼がありません")

    # 4. outbox
    result_path = sync / "outbox" / f"{request_id}.result.json"
    result_issue = None
    if result_path.is_file():
        try:
            result = runner.read_export_json(result_path)
        except (OSError, ValueError, RecursionError):
            result_issue = "結果を JSON として読めません"
        else:
            if result.get("request_id") != request_id:
                result_issue = "結果の request_id が一致しません"
            elif result.get("status") not in ("ok", "failed"):
                result_issue = "結果の status が不正です"
        evidence = f"{result_path} あり（更新 {stamp(result_path)}）"
        if result_issue:
            rows[4] = ("異常", f"{evidence}。{result_issue}")
        else:
            rows[4] = ("確認", f"{evidence}。status {result['status']}")
            reached = 4
    else:
        rows[4] = ("未到達", f"{result_path} がありません")

    # 5. Dagu agent-cycle
    dag_fix = None
    try:
        dag_check(dag, hub, box, sync, paths["artifacts"], args.goalie)
    except (OSError, ValueError, TypeError, RecursionError) as error:
        dag_state = ("異常", f"{dag}（更新 {stamp(dag) or 'ファイルなし'}）: {safe_text(error)}")
        dag_fix = f"Dagu の agent-cycle を直す: {safe_text(error)}（{dag}）"
    else:
        dag_state = ("正常", f"{dag}（更新 {stamp(dag)}）の受付・回収のパスとコマンドが運用パスと一致")
    state_db = watch_state_db(config)
    watch_note = (f"change-watch の状態 {state_db} の最終更新 {stamp(state_db) or 'なし（get が一度も動いていない）'}"
                  if state_db else f"change-watch 設定 {config} から状態の場所を読めません")

    # 6. Copilot 自動実行プロンプト
    def prompt_state():
        try:
            text = prompt.read_text(encoding="utf-8-sig")
        except FileNotFoundError:
            return "異常", f"{prompt} がありません"
        except (OSError, UnicodeDecodeError) as error:
            return "異常", f"{prompt} を読めません（{safe_text(error, 80)}）"
        command = TRACE_PROMPT_COMMAND.search(text)
        if not command:
            return "異常", f"{prompt} に受け箱を読むコマンド（next --dir）がありません"
        script, directory = Path(command["script"]), command["dir"]
        aim = f"向き先 ハブ {directory}、runner {script}"
        if not same_path(directory, hub):
            return "異常", f"{prompt}: {aim}。--dir がハブ {hub} と異なります"
        if script.name != "runner.py" or not script.is_file():
            return "異常", f"{prompt}: {aim}。runner.py がこのパスにありません"
        try:
            fresh = text == expected_prompt(hub, settings, args.stay)
        except (OSError, ValueError, TypeError):
            fresh = True  # 待機時間の記録が不正なときは向き先の確認だけで判断する
        if not fresh:
            return "異常", f"{prompt}（更新 {stamp(prompt)}）: {aim}。現在の system prompt 出力と差分があります"
        return "正常", f"{prompt}（更新 {stamp(prompt)}）: {aim}"

    copilot_state = prompt_state()

    # 止まった場所と次に直すべき 1 点
    if reached == 4:
        stop = "なし（outbox まで届いています）"
        blocker = "対応不要です。Teams への返信が届かない場合は Power Automate の outbox 監視フローを確認します。"
    elif result_issue:
        stop = "4（outbox の結果を確認できない）"
        blocker = f"結果ファイルを確認: {result_path}。{result_issue}。"
    elif rows[2][0] == "異常" and reached < 3:
        # invalid.jsonl に記録がある = Dagu は受け付けて検査し、様式違反として拒否した
        stop = "1 → 2（受付で様式違反として拒否された）"
    elif rows[1][0] == "異常" and rows[2][0] != "確認":
        stop = "1 → 2（受付前）"
        blocker = blocker or (f"依頼ファイルを直す: {file_issue}。"
                              "ウィザードの疎通確認でダミー依頼を置く前に result モードの宛先を登録するか、"
                              "JSON の target をその宛先名にします。")
    elif reached == 0:
        stop = "1 の手前（同期 inbox に届いていない）"
        blocker = (f"{request_file} を置く: ウィザードの疎通確認でダミー依頼を置き直すか、"
                   f"OneDrive がこの PC の {sync / 'inbox'} に同期しているか確かめます。")
    elif reached == 1:
        stop = "1 → 2（Dagu が受け付けていない）"
        if blocker:
            pass
        elif dag_fix:
            blocker = dag_fix
        elif state_db and stamp(state_db) is None:
            blocker = "Dagu のスケジューラと agent-cycle を起動する: change-watch の get が一度も動いた形跡がありません。"
        elif state_db and request_file.is_file() and state_db.stat().st_mtime < request_file.stat().st_mtime:
            blocker = ("Dagu のスケジューラと agent-cycle を確かめる: 依頼ファイルより後に change-watch の get が"
                       "動いた形跡がありません（スケジューラ停止・DAG の一時停止・実行ユーザー違い）。")
        else:
            blocker = ("Dagu の画面で agent-cycle の最新の実行を開き、get・check・submit のログを確かめます"
                       "（check が done を返していれば台帳の場所違い、submit の失敗なら goalie.py のパス）。")
    elif reached == 2:
        stop = "2 → 3（受付済みだがハブの受け箱に依頼がない）"
        blocker = (f"台帳の受け箱 {job_box} にジョブ {safe_text(job or '不明', 80)} がありません。"
                   "targets.json をハブの受け箱に置き、submit の --targets がそれを指しているか確かめます。")
    elif elsewhere:
        stop = "3（ハブ以外の受け箱に置かれた）"
        blocker = (f"依頼が {job_box} に置かれ、ハブの自動実行からは見えません。"
                   f"Dagu の submit の --targets をハブの受け箱 {box / runner.TARGETS} にそろえます。")
    elif state == "pending":
        stop = "3 pending → running（Copilot の自動実行が依頼を取っていない）"
        meta = runner.job_meta(job_box, "pending", job) if job else {}
        try:
            causes = stuck_causes(box, hub, "pending", found["pending"], meta,
                                  runner.busy_targets(box, runner.norm(hub)))
        except (OSError, ValueError, TypeError):
            causes = []
        hold = next((cause for cause in causes if cause != "Copilot 自動実行の停止または取得待ち"), None)
        if hold:
            blocker = f"依頼が保留されています: {hold}。goalie system jobs show で状態を確かめます。"
        elif copilot_state[0] == "異常":
            blocker = f"Copilot 自動実行のプロンプトを直す: {copilot_state[1]}。直したらアプリの自動実行にも貼り直します。"
        else:
            blocker = (f"Copilot アプリの自動実行を確かめる: ハブ {hub} をプロジェクトとして開いた状態で自動実行が"
                       f"有効になっていて、プロンプトが {prompt} と同じかを見ます（下の未確認項目）。")
    elif state in ("running", "dispatched"):
        stop = f"3 {state} → results（セッションが完了を記録していない）"
        blocker = ("振り先のフォルダセッションが止まったか、終わりの報告（job report）を実行していません。"
                   "Copilot アプリで該当セッションの最後の出力を確かめます。")
    elif state == "done":
        stop = "3 done → results（完了済みだが結果ファイルがない）"
        blocker = (f"{job_box / 'results' / found['done'].name} がありません。結果を書く前に中断したか、results から"
                   "消された可能性があります。goalie system jobs show で状態を確かめ、ダミー依頼を置き直します。")
    else:
        stop = "3 results → 4（結果が outbox に書き出されていない）"
        blocker = (dag_fix or
                   "Dagu の画面で agent-cycle の export-results のログを確かめます（台帳・outbox のパス、ロック競合）。")

    print(f"テストイベントの経路追跡 request_id={request_id}（読み取りのみ。ファイルは変更しません）")
    print(f"ハブ {hub}")
    print("経路")
    for number, label in enumerate(TRACE_STAGES, 1):
        mark, evidence = rows[number]
        if mark == "未到達" and number <= reached:
            mark, evidence = "確認", f"後段の記録から通過済みと判断（{evidence}）"
        print(f"  {mark} {label} — {evidence}")
    print("設定")
    print(f"  {dag_state[0]} 5. Dagu agent-cycle — {dag_state[1]}")
    print(f"       {watch_note}")
    print(f"  {copilot_state[0]} 6. Copilot 自動実行プロンプト — {copilot_state[1]}")
    print("未確認（この PC のファイルからは読めません。実機で確かめます）")
    for item in (
        f"Copilot アプリでハブ {hub} をプロジェクトとして開いているか",
        "そのプロジェクトに自動実行が登録・有効化され、間隔が 1 時間で、最後の実行がテスト投入より後か",
        f"自動実行のプロンプトが {prompt} の内容と同じか（特に --dir のハブと runner.py のパス）",
        "自動実行の実行履歴に、エラーや「なし」以外の途中終了がないか",
        "Dagu のスケジューラが Dagu の実行ユーザーで動き、agent-cycle が一時停止されていないか",
        f"OneDrive の {sync / 'inbox'} と {sync / 'outbox'} が「常にこのデバイスに保持する」になっているか",
    ):
        print(f"  - {item}")
    print("結論")
    print(f"  確認できた最後の段階: {TRACE_STAGES[reached - 1] if reached else 'なし'}")
    print(f"  止まった場所: {stop}")
    print(f"  次に直すべき 1 点: {blocker}")
    return 0 if reached == 4 else 1


def stuck_causes(box, hub, state, path, meta, busy):
    if state != "pending":
        return ["振り先セッションの中断・無応答", "完了記録（job report）の未実行または失敗"]
    if not isinstance(meta, dict) or ("scope" in meta and not isinstance(meta["scope"], dict)):
        return ["依頼のメタデータ不正"]
    hold = runner.engine_hold(meta, box, path)
    if hold == "approval_pending":
        return ["Kiro 判断工程の承認待ち"]
    if hold == "input_pending":
        return ["依頼本文または振り先候補の入力待ち"]
    causes = ["Copilot 自動実行の停止または取得待ち"]
    to = meta.get("to")
    if runner.valid_destination(to) and to != runner.AUTO:
        destination = runner.norm(to or hub)
        if busy is None or destination in busy:
            causes.insert(0, "同じ振り先の先行依頼が実行中")
    if runner.engine_choice(box, meta)[2] in ("engine_config_invalid", "ambiguous_target_config"):
        causes.append("エンジンまたは振り先の設定不備")
    if isinstance(meta.get("engine_run"), dict) and meta["engine_run"].get("reason"):
        causes.append("実行先切替が発生。goalie system jobs show または Dagu の履歴を確認")
    return causes


def clear_resolved(outbox, source, active):
    """このハブが出した通知のうち、いま詰まっていないものを消す。"""
    cleared = 0
    with os.scandir(outbox) as entries:
        names = [entry.name for entry in entries
                 if entry.name.endswith(".stuck.json") and entry.is_file(follow_symlinks=False)]
    for name in names:
        path = outbox / name
        try:
            notice = runner.read_export_json(path)
        except FileNotFoundError:
            continue
        except (ValueError, RecursionError):
            continue  # 他の出し手や壊れたファイルには触れない
        ident = notice.get("notification_id")
        if (notice.get("type") != "goalie-queue-stuck" or notice.get("source") != source
                or not isinstance(ident, str) or ident in active or name != f"{ident}.stuck.json"):
            continue
        path.unlink(missing_ok=True)
        cleared += 1
    return cleared


STUCK_NEXT = ("作業セッションが動いていないことを確かめてから、goalie system jobs close --dir <ハブ> で一覧し、"
              "--id と確認番号を付けて閉じてください")


def session_silence(box, job_id, meta, since):
    """振った依頼のセッションの（最後の動き, 原因の候補）。フックを使っていなければ None。"""
    rows = runner.worker_sessions(box, job_id, meta)
    if rows is None:
        return None
    if not rows:
        return since, ["作業セッションの開始の記録がない（起動の失敗、またはフックの未稼働）"]
    last = max(rows, key=lambda row: row["last"])
    cause = ("作業セッションが報告しないまま終わった" if last.get("ended")
             else "作業の手番が報告しないまま終わった（利用者の返答待ちを含む）" if last.get("nudged")
             else "作業セッションの動きがない（時間のかかる処理の途中、または中断）")
    return max(since, last["last"]), [cause]


def detect_stuck(args):
    idle_sec = getattr(args, "idle_sec", None)
    idle_sec = 1800 if idle_sec is None else idle_sec
    if not math.isfinite(idle_sec) or idle_sec <= 0:
        print("詰まり検知の --idle-sec は正の有限値にしてください。", file=sys.stderr)
        return 2
    if not math.isfinite(args.threshold_sec) or args.threshold_sec <= 0:
        print("詰まり検知の --threshold-sec は正の有限値にしてください。", file=sys.stderr)
        return 2
    hub = Path(args.dir).expanduser().resolve()
    box = runner.box_of(hub, args.box).resolve()
    outbox = Path(args.outbox).expanduser().resolve()
    now = time.time()
    summary = {"stuck": 0, "exported": 0, "cleared": 0}
    # 同じ outbox を複数のハブで共有しても、他のハブの通知を消さないための識別子。
    source = hashlib.sha256(runner.norm(box).encode()).hexdigest()
    active = set()
    try:
        folder_access(outbox, write=True)
        try:
            runner.settle_ended(box, now)           # 終わったセッションの依頼は、知らせる前に失敗にして作業先を空ける
        except (OSError, TimeoutError, runner.ClaimLockBusy, runner.FinishLockError) as error:
            print(f"終わったセッションの依頼を閉じられません。次の回にやり直します: {error}", file=sys.stderr)
        busy = runner.busy_targets(box, runner.norm(hub))
        import action_approvals
        requests = runner.submitted_requests(getattr(args, "ledger", None), hub)
        approvals = action_approvals.held_jobs(box)     # 承認待ちは別の通知で知らせる
        for state in STUCK_STATES:
            folder = box / state
            folder_access(folder)
            with os.scandir(folder) as entries:
                names = sorted(entry.name for entry in entries
                               if entry.name.endswith(".md") and entry.is_file(follow_symlinks=False))
            for name in names:
                path = folder / name
                try:
                    since = path.stat().st_mtime
                    age = now - since
                    # 集約投稿の確認待ちは claim 側でまとめて知らせる。欠落だけなら通知しない。
                    if path.stem in approvals or path.stem.endswith(runner.INTAKE_LABELS) or (box / "held" / "unknown" / name).exists():
                        continue
                    if (box / "results" / name).exists():
                        continue
                    meta = runner.job_meta(box, state, path.stem)
                    modified, threshold, idle = since, args.threshold_sec, None
                    if state == "dispatched":
                        idle = session_silence(box, path.stem, meta, since)
                        if idle and now - idle[0] >= idle_sec:
                            since, age, threshold = idle[0], now - idle[0], idle_sec
                        else:
                            idle = None
                    if age < threshold:
                        continue
                    causes = (idle[1] if idle else []) + stuck_causes(box, hub, state, path, meta, busy)
                    if path.stat().st_mtime != modified or (box / "results" / name).exists():
                        continue
                except FileNotFoundError:
                    continue
                summary["stuck"] += 1
                # 依頼 ID に含まれるラベルを通知先に出さない。同じ詰まり（状態と滞留開始時刻が同じ）は
                # 一度だけ通知し、解消後に別の状態や時刻で詰まり直したら新しい通知として出す。
                ident = hashlib.sha256(f"{runner.norm(box)}\n{path.stem}\n{state}\n{since!r}".encode()).hexdigest()
                active.add(ident)
                destination = outbox / f"{ident}.stuck.json"
                job = runner.REPORT_ID.fullmatch(path.stem)
                payload = {
                    "type": "goalie-queue-stuck", "version": 1, "notification_id": ident, "source": source,
                    "job_ref": job.group(1) if job else None, "state": state,
                    "since": datetime.fromtimestamp(since, timezone.utc).isoformat(),
                    "detected_at": datetime.fromtimestamp(now, timezone.utc).isoformat(),
                    "elapsed_sec": int(age), "threshold_sec": threshold, "possible_causes": causes,
                }
                if path.stem in requests:
                    payload["request"] = requests[path.stem]
                if state != "pending":
                    payload["next_step"] = STUCK_NEXT
                if layout.place(hub, "obsidian.json").is_file():
                    import obsidian_frontend
                    note = obsidian_frontend.event_link(hub, ident, "通知", "受け箱で依頼が滞留しています")
                    if note:
                        payload["note"] = note
                if destination.exists():
                    continue
                try:
                    runner.write_export_json(destination, payload, create=True)
                except FileExistsError:
                    continue
                history = {key: payload[key] for key in ("notification_id", "state", "elapsed_sec", "detected_at")}
                target = meta.get("target_name") or meta.get("to") or ""
                history["target"] = hashlib.sha256(str(target).encode()).hexdigest()[:16]
                try:
                    with (box / "stuck-history.jsonl").open("a", encoding="utf-8") as stream:
                        stream.write(json.dumps(history) + "\n")
                except OSError:
                    destination.unlink(missing_ok=True)
                    raise
                summary["exported"] += 1
        summary["cleared"] = clear_resolved(outbox, source, active)
    except (OSError, ValueError, TypeError) as error:
        print(f"詰まり検知に失敗しました — {error}。受け箱・振り先表・同期 outbox を確認してください。", file=sys.stderr)
        return 1
    print(json.dumps(summary, ensure_ascii=False))
    return 0


# ---------------------------------------------------------------- 設定ドリフト

DRIFT_FIX = {
    "なし": "goalie system setup を再実行すると作成します。",
    "更新あり": "手編集はありません。生成元が更新されています。goalie system setup を再実行すると新しい内容に置き換わります。",
    "手編集": "ウィザードは手編集を保持します。生成側の変更（+ の行）のうち必要なものだけを手で取り込んでください。",
    "差分": "手編集か生成元の更新かの記録がありません。差分を確認して必要な行を取り込むか、控えを取ってからファイルを削除し goalie system setup を再実行してください。",
    "未反映": "ウィザードが既存ファイルを保持して別名で出力した生成物です。内容を確認して反映し、不要になったら削除してください。",
}


def normalized_text(text):
    return text.replace("\r\n", "\n").replace("\r", "\n")


def text_digest(text):
    return hashlib.sha256(normalized_text(text).encode("utf-8")).hexdigest()


def wizard_state(hub):
    path = hub / runner.BOX_NAME / "setup-state.json"
    try:
        state = runner.read_export_json(path)
    except FileNotFoundError as error:
        raise ValueError(f"ウィザードの記録がありません ({path})。goalie system setup を先に実行してください") from error
    settings = state.get("settings")
    require(isinstance(settings, dict), f"setup-state.json の settings が不正です ({path})")
    generated = state.get("generated")
    return settings, generated if isinstance(generated, dict) else {}


def setting_path(settings, key, fallback):
    value = settings.get(key)
    if isinstance(value, str) and value and "\x00" not in value and Path(value).is_absolute():
        return Path(value)
    return fallback


def load_wizard():
    try:
        import system_setup
    except ImportError as error:
        raise ValueError("system_setup.py が見つかりません。リポジトリの clone で python tools/goalie/install.py を実行してください") from error
    return system_setup


def copilot_stay(settings, override=None):
    stay = settings.get("copilot_stay", 50) if override is None else override
    require(type(stay) is int and stay >= 0, "Copilot プロンプトの待機時間が不正です")
    return stay


def expected_prompt(hub, settings, stay):
    goalie = setting_path(settings, "goalie_path", HERE / "goalie.py")
    script = goalie.resolve().with_name("runner.py")
    return runner.automation_prompt(hub, None, copilot_stay(settings, stay), runner_path=script)


def expected_files(hub, settings, dag=None, stay=None):
    """ウィザードが同じ設定で今つくる生成物の一覧（表示名, パス, 内容）。"""
    wizard = load_wizard()
    root = setting_path(settings, "root_dir", hub.parent)
    sync = setting_path(settings, "sync", setting_path(settings, "sync_placeholder", root / "sync"))
    artifacts = setting_path(settings, "artifacts", root / "artifacts")
    python = setting_path(settings, "python", Path(sys.executable).absolute())
    goalie = setting_path(settings, "goalie_path", HERE / "goalie.py")
    launcher = "change-watch.pyz" if os.name == "nt" else "change-watch"
    change_watch = setting_path(settings, "change_watch_path", root / "tools/change-watch" / launcher)
    watch_dir = root / "change-watch"
    config = watch_dir / "change-watch.yaml"
    items = [("change-watch 設定", config, wizard.render_change_watch(sync, watch_dir / "state"))]
    if "dagu" in settings or dag is not None:
        dagu = setting_path(settings, "dagu", root / "dagu")
        items.append(("Dagu YAML（依頼の巡回）", dag or dagu / "agent-cycle.yaml", wizard.render_dag(
            hub, sync, artifacts, config, change_watch, goalie, python, watch_dir / wizard.BRIDGE_NAME)))
        items.append(("Dagu YAML（バッチ）", (dag or dagu / "agent-cycle.yaml").with_name("agent-batch.yaml"),
                      wizard.render_batch_dag(hub, goalie, python)))
        names = settings.get("posts_me")
        names = wizard.split_names(names) if isinstance(names, list) else []
        places = {key: [Path(value) for value in values]
                  if isinstance(values := settings.get(key), list) and all(isinstance(value, str) and value for value in values)
                  else [] for key in wizard.POSTS_PLACES}
        items.append(("goalie の設定", hub / wizard.GOALIE_CONFIG, wizard.render_goalie_config(
            hub, sync, artifacts, posts_public=places["posts_public"], posts_private=places["posts_private"],
            names=names, post_proposals=settings.get("post_proposals") if isinstance(settings.get("post_proposals"), str) else "",
            today=wizard.saved_today(hub))))
    if "copilot" in settings:
        items.append(("Copilot プロンプト", setting_path(settings, "copilot", hub / "copilot-automation-prompt.txt"),
                      expected_prompt(hub, settings, stay)))
    state = setting_path(settings, "discipline", None)
    if state is not None:
        folders = wizard.hook_folders(hub, setting_path(settings, "routines", None),
                                      wizard.target_dirs(hub / runner.BOX_NAME))
        for path, content in wizard.discipline_files(python, goalie, state, folders).items():
            items.append((f"作法フック（{path.parents[2]}）", path, content))
    return items


def file_drift(path, expected, recorded):
    """(状態, 現在の内容)。状態は 一致 / なし / 更新あり / 手編集 / 差分。"""
    if not path.exists() and not path.is_symlink():
        return "なし", None
    if path.is_symlink() or not path.is_file():
        return "差分", None
    try:
        current = normalized_text(path.read_text(encoding="utf-8-sig"))
    except UnicodeDecodeError:
        return "差分", None
    if current == normalized_text(expected):
        return "一致", current
    if not isinstance(recorded, str):
        return "差分", current
    return ("更新あり" if recorded == text_digest(current) else "手編集"), current


def pending_outputs(path):
    """ウィザードが既存ファイルを保持したときの別名出力（<名前>.new、<名前>.2.new …）。"""
    pattern = glob.escape(str(path)) + ".*new"
    return sorted(Path(name) for name in glob.glob(pattern)
                  if re.fullmatch(re.escape(path.name) + r"\.(?:[0-9]+\.)?new", Path(name).name))


def targets_drift(box, settings):
    """targets.json はウィザードが不足キーを補うだけなので、不足と記録との食い違いを見る。"""
    path = box / runner.TARGETS
    try:
        data = runner.read_export_json(path)
    except FileNotFoundError:
        return [("なし", DRIFT_FIX["なし"])]
    findings = []
    missing = [] if "targets" in data else ["targets"]
    switch = data.get("engine_switch")
    missing += [f"engine_switch.{key}" for key in ("force_copilot", "stage_engines")
                if not isinstance(switch, dict) or key not in switch]
    routing = data.get("auto_routing")
    if "roots" in settings or isinstance(routing, dict):
        missing += [f"auto_routing.{key}" for key in ("roots", "mode", "statemachines")
                    if not isinstance(routing, dict) or key not in routing]
    discipline = data.get("discipline")
    state_dir = discipline.get("state_dir") if isinstance(discipline, dict) else None
    if "discipline" in settings and state_dir is None:
        missing.append("discipline.state_dir")
    if missing:
        findings.append(("不足", f"ウィザードが補う項目がありません（{', '.join(missing)}）。"
                         "goalie system setup を再実行すると不足分だけを補い、既存の値は変えません。"))
    if "discipline" in settings and state_dir is not None and state_dir != settings["discipline"]:
        findings.append(("手編集", f"discipline.state_dir が {state_dir} です（ウィザードの記録 {settings['discipline']}）。"
                         "意図した変更なら対応は不要です。作法フックの生成物もこのフォルダに合わせてください。"))
    roots = routing.get("roots") if isinstance(routing, dict) else None
    if isinstance(settings.get("roots"), list) and isinstance(roots, list) and roots != settings["roots"]:
        findings.append(("手編集", f"auto_routing.roots が {', '.join(map(str, roots)) or 'なし'} です"
                         f"（ウィザードの記録 {', '.join(settings['roots']) or 'なし'}）。意図した変更なら対応は不要です。"))
    return findings


def proposals_drift(hub, settings):
    """「投稿を自動で提案にする」の選択（ウィザードの記録）と、policy.json の今の値の食い違い。

    以前の「出来事一覧」の記録は見ない。未選択なら比べない。"""
    mode = settings.get("post_proposals")
    policy = hub / "policy.json"
    if mode not in ("on", "off") or not policy.is_file():
        return []
    value = runner.read_export_json(policy)
    for key in ("discovery", "collectors", "posts"):
        value = value.get(key) if isinstance(value, dict) else None
    harvest = value.get("harvest") if isinstance(value, dict) else None
    if harvest is (mode == "on"):
        return []
    state = "動いています" if harvest is True else "止まっています" if harvest is False else "未設定です"
    return [(policy, f"投稿からの候補収集（harvest、既定は 6・13・20 時）が{state}（ウィザードの記録は「{mode}」）。"
             "意図した変更なら、goalie system setup の「投稿の提案と今日」で選び直すと記録も合います。")]


def drift(args):
    hub = Path(args.dir).expanduser().resolve()
    print_legacy_summary(hub)
    box = hub / runner.BOX_NAME
    try:
        settings, generated = wizard_state(hub)
        items = expected_files(hub, settings, Path(args.dag).expanduser().resolve() if args.dag else None, args.stay)
    except (OSError, ValueError, TypeError, RecursionError) as error:
        print(f"設定ドリフトを確認できません — {error}", file=sys.stderr)
        return 2
    found = incomplete = 0
    for label, path, expected in items:
        try:
            state, current = file_drift(path, expected, generated.get(str(path)))
        except OSError as error:
            incomplete += 1
            print(f"比較不可 {label} ({path}) — {error}", file=sys.stderr)
        else:
            print(f"{state} {label} ({path})")
            if state != "一致":
                found += 1
                print(f"  対処 {DRIFT_FIX[state]}")
                if current is not None and args.max_lines:
                    lines = list(difflib.unified_diff(
                        current.splitlines(), normalized_text(expected).splitlines(),
                        "現在のファイル", "ウィザードの生成物", lineterm="", n=1))
                    for line in lines[:args.max_lines]:
                        print(f"  {line}")
                    if len(lines) > args.max_lines:
                        print(f"  …（残り {len(lines) - args.max_lines} 行。--max-lines で表示行数を変えられます）")
        for output in pending_outputs(path):
            found += 1
            print(f"未反映 {label} ({output})")
            print(f"  対処 {DRIFT_FIX['未反映']}")
    try:
        findings = targets_drift(box, settings)
    except (OSError, ValueError, TypeError, RecursionError) as error:
        findings = [("差分", f"targets.json を読めません ({error})。doctor で形式を確認してください。")]
    for state, message in findings:
        found += 1
        print(f"{state} targets.json ({box / runner.TARGETS})")
        print(f"  対処 {message}")
    try:
        findings = proposals_drift(hub, settings)
    except (OSError, ValueError, TypeError, RecursionError) as error:
        findings = [(hub / "policy.json", f"投稿の提案の設定を読めません ({error})。")]
    for path, message in findings:
        found += 1
        print(f"手編集 投稿の提案 ({path})")
        print(f"  対処 {message}")
    if incomplete:
        print(f"ウィザード生成物との差分 {found} 件、比較不可 {incomplete} 件。ファイルは変更していません。")
        return 2
    if found:
        print(f"ウィザード生成物との差分 {found} 件。ファイルは変更していません。")
        return 1
    print("ウィザード生成物との差分はありません。")
    return 0


# ---------------------------------------------------------------- バックアップと復元

BACKUP_TYPE = "goalie-settings-backup"
SECRET_WORDS = r"token|secret|passw(?:or)?d|api[_-]?key|credential|private[_-]?key|cookie|authorization|webhook"
SECRET_KEY = re.compile(SECRET_WORDS, re.IGNORECASE)
SECRET_LINE = re.compile(
    r"^[ \t-]*[\w.\"'-]*(?:" + SECRET_WORDS + r")[\w.\"'-]*[ \t]*[:=][ \t]*(\S.*)$",
    re.IGNORECASE | re.MULTILINE,
)
ENV_REFERENCE = re.compile(r"\$(?:[A-Za-z_]\w*|\{[A-Za-z_]\w*\})")
SECRET_VALUE = re.compile(
    r"https?://[^\s/@]+:[^\s/@]+@|https?://[^\s]+[?&](?:sig|[\w.-]*(?:"
    + SECRET_WORDS + r")[\w.-]*)=[^\s&#]+"
    r"|\b(?:Bearer\s+[A-Za-z0-9._~+/=-]+|gh[pousr]_[A-Za-z0-9_]{16,}"
    r"|github_pat_[A-Za-z0-9_]{16,}|glpat-[\w-]{16,}|sk-[\w-]{16,}|xox[baprs]-[\w-]{10,})"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----|https?://hooks\.slack\.com/services/",
    re.IGNORECASE,
)
# 復元先に書いてよいファイル名。控えの manifest を書き換えても、任意の場所には書かせない。
BACKUP_NAMES = {
    "targets.json", "setup-state.json", "policy.json", "copilot-automation-prompt.txt", "agent-cycle.yaml", "agent-batch.yaml",
    "change-watch.yaml", "profile.json",
    "obsidian.json", "goalie.json",
    "skill-registry.json",
}
# 廃止した経路のファイル。古い控えにあっても書き戻さず、表示だけする（旧経路を復活させない）。
OLD_BACKUP_NAMES = {"goalie-harvest.yaml", "intake-mark.yaml", "intake-archive.yaml", "intake-teams.yaml",
                    "intake-adapters.yaml", "intake-crawler.yaml", "hooks.json", "plugin.json", "marketplace.json"}
BACKUP_EXCLUDED = ("待ち行列と結果、提出台帳、Kiro クレジット台帳、ルーティング索引、成果物、ログ、"
                   "秘密情報らしき項目（トークン・パスワード・API キーなど）")


SKILL_REGISTRIES = {f"{agent}/skill-registry.json" for agent in (".copilot", ".kiro")}


def setup_home():
    return Path(os.environ.get("GOALIE_SETUP_HOME") or Path.home()).expanduser().resolve()


def backup_sources(hub, settings):
    box = hub / runner.BOX_NAME
    root = setting_path(settings, "root_dir", hub.parent)
    dagu = setting_path(settings, "dagu", root / "dagu")
    sources = [
        ("宛先表", box / runner.TARGETS),
        ("ウィザードの記録", box / "setup-state.json"),
        ("ハブの方針", hub / "policy.json"),
        ("Obsidian の接続設定", layout.place(hub, "obsidian.json")),
        ("goalie の設定", hub / ".goalie/config/goalie.json"),
        ("Copilot プロンプト", setting_path(settings, "copilot", hub / "copilot-automation-prompt.txt")),
        ("Dagu YAML（依頼の巡回）", dagu / "agent-cycle.yaml"),
        ("Dagu YAML（バッチ）", dagu / "agent-batch.yaml"),
        ("change-watch 設定", root / "change-watch/change-watch.yaml"),
    ]
    state = setting_path(settings, "discipline", None)
    if state is not None:
        sources.append(("作法フックのプロファイル", state / "profile.json"))
        wizard = load_wizard()
        for folder in wizard.hook_folders(hub, setting_path(settings, "routines", None), wizard.target_dirs(box)):
            sources.append((f"作法フック（{folder}）", folder / wizard.HOOK_FILE))
    routines = setting_path(settings, "routines", None)
    if routines is not None:
        sources.append(("業務係の方針", routines / "policy.json"))
    sources += [(f"スキル設定（{Path(path).parent}）", setup_home() / path) for path in sorted(SKILL_REGISTRIES)]
    return sources


def strip_secrets(value, prefix=()):
    """秘密情報らしきキーを取り除いた値と、取り除いたキーの経路。"""
    removed = []
    if isinstance(value, dict):
        kept = {}
        for key, item in value.items():
            require(not SECRET_VALUE.search(key), "秘密情報らしき JSON キーを含む")
            if SECRET_KEY.search(key):
                removed.append([*prefix, key])
                continue
            kept[key], inner = strip_secrets(item, (*prefix, key))
            removed += inner
        return kept, removed
    if isinstance(value, list):
        kept = []
        for index, item in enumerate(value):
            item, inner = strip_secrets(item, (*prefix, index))
            kept.append(item)
            removed += inner
        return kept, removed
    if isinstance(value, str) and SECRET_VALUE.search(value):
        return None, [list(prefix)]
    return value, removed


def suspicious_text(text):
    if SECRET_VALUE.search(text):
        return True
    for match in SECRET_LINE.finditer(text):
        value = match[1].split(" #", 1)[0].strip()
        if value and not value.startswith("#") and not ENV_REFERENCE.fullmatch(value.strip('"').strip("'")):
            return True
    return False


def backup(args):
    hub = Path(args.dir).expanduser().resolve()
    try:
        settings, _ = wizard_state(hub)
    except ValueError:
        settings = {}
    except (OSError, TypeError) as error:
        print(f"バックアップを作れません — {error}", file=sys.stderr)
        return 1
    root = setting_path(settings, "root_dir", hub.parent)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    output = (Path(args.output).expanduser() if args.output
              else root / "backups" / f"personal-agent-settings-{stamp}.zip").absolute()
    files, excluded = [], []
    created = False
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        print(f"バックアップを作れません — {error}", file=sys.stderr)
        return 1
    try:
        try:
            stream = output.open("xb")
        except FileExistsError:
            print(f"同じ名前のバックアップがあります ({output})。--output で別の名前を指定してください。", file=sys.stderr)
            return 1
        created = True
        with stream, zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
            for label, path in backup_sources(hub, settings):
                if path.is_symlink():
                    excluded.append({"path": str(path), "reason": "シンボリックリンク"})
                    continue
                if not path.is_file():
                    continue
                data = path.read_bytes()
                redacted = []
                if path.suffix == ".json":
                    try:
                        value = json.loads(data.decode("utf-8-sig"))
                    except (UnicodeDecodeError, ValueError, RecursionError):
                        excluded.append({"path": str(path), "reason": "JSON として読めない"})
                        continue
                    try:
                        value, redacted = strip_secrets(value)
                    except (ValueError, RecursionError):
                        excluded.append({"path": str(path), "reason": "安全に秘密情報を除去できない"})
                        continue
                    if redacted:
                        data = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
                elif suspicious_text(data.decode("utf-8", errors="replace")):
                    excluded.append({"path": str(path), "reason": "秘密情報らしき行を含む"})
                    continue
                name = f"files/{len(files) + 1:02d}-{path.name}"
                archive.writestr(name, data)
                relative = path.relative_to(hub).as_posix() if path.is_relative_to(hub) else None
                files.append({"archive": name, "label": label, "path": str(path), "hub_relative": relative,
                              "sha256": hashlib.sha256(data).hexdigest(), "redacted": redacted})
            manifest = {"type": BACKUP_TYPE, "version": 1, "created_at": datetime.now(timezone.utc).isoformat(),
                        "hub": str(hub), "home": str(setup_home()), "files": files, "excluded": excluded}
            archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    except (OSError, ValueError, RecursionError) as error:
        if created:
            try:
                output.unlink(missing_ok=True)
            except OSError as cleanup_error:
                print(f"未完成のバックアップを削除できません — {cleanup_error}", file=sys.stderr)
        print(f"バックアップを作れません — {error}", file=sys.stderr)
        return 1
    for entry in files:
        note = f"（除いた項目 {', '.join('.'.join(map(str, keys)) for keys in entry['redacted'])}）" if entry["redacted"] else ""
        print(f"控え {entry['label']} ({entry['path']}){note}")
    for entry in excluded:
        print(f"除外 {entry['path']} — {entry['reason']}。必要なら手で控えてください。")
    print(f"設定一式を {output} に保存しました（{len(files)} 件）。含めないもの: {BACKUP_EXCLUDED}。")
    return 0


def json_path_get(value, keys):
    for key in keys:
        if isinstance(value, dict) and key in value:
            value = value[key]
        elif isinstance(value, list) and isinstance(key, int) and 0 <= key < len(value):
            value = value[key]
        else:
            raise KeyError(key)
    return value


def json_path_set(value, keys, item):
    for key in keys[:-1]:
        value = value[key] if isinstance(value, list) else value.setdefault(key, {})
    value[keys[-1]] = item


def carry_secrets(data, current, redacted):
    """控えで除いた秘密情報を、上書きする既存ファイルの値から引き継ぐ。引き継げなかった経路を返す。"""
    try:
        restored = json.loads(data.decode("utf-8-sig"))
        existing = json.loads(current.decode("utf-8-sig")) if current is not None else None
    except (UnicodeDecodeError, ValueError, RecursionError):
        return data, redacted
    lost = []
    for keys in redacted:
        try:
            json_path_set(restored, keys, json_path_get(existing, keys))
        except (KeyError, TypeError, IndexError):
            lost.append(keys)
    if len(lost) == len(redacted):
        return data, lost
    return (json.dumps(restored, ensure_ascii=False, indent=2) + "\n").encode("utf-8"), lost


def backup_manifest(archive):
    try:
        manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
    except (KeyError, UnicodeDecodeError, ValueError, RecursionError) as error:
        raise ValueError("goalie system backup で作った zip ではありません") from error
    require(isinstance(manifest, dict) and manifest.get("type") == BACKUP_TYPE and manifest.get("version") == 1,
            "goalie system backup で作った zip ではないか、対応していない版です")
    files = manifest.get("files")
    require(isinstance(files, list), "バックアップの一覧が不正です")
    for entry in files:
        require(isinstance(entry, dict) and isinstance(entry.get("archive"), str)
                and isinstance(entry.get("path"), str) and Path(entry["path"]).is_absolute()
                and "\x00" not in entry["path"] and Path(entry["path"]).name in BACKUP_NAMES | OLD_BACKUP_NAMES
                and isinstance(entry.get("redacted", []), list),
                f"バックアップの項目が不正です ({entry!r:.80})")
        relative = entry.get("hub_relative")
        require(relative is None or (isinstance(relative, str) and not Path(relative).anchor and "\x00" not in relative
                                     and ".." not in Path(relative).parts and Path(relative).name in BACKUP_NAMES | OLD_BACKUP_NAMES),
                f"バックアップの項目が不正です ({entry!r:.80})")
    return files, manifest.get("home")


def restore_destination(entry, hub, old_home, home):
    relative = entry.get("hub_relative")
    if relative:
        return hub / relative, False
    original = Path(entry["path"])
    require(".." not in original.parts, f"復元先パスが不正です ({original})")
    registry = original.parent.name + "/" + original.name
    if registry in SKILL_REGISTRIES:
        return home / registry, False
    if isinstance(old_home, str) and Path(old_home).is_absolute() and original.is_relative_to(old_home):
        return home / original.relative_to(old_home), True
    return original, True


def restore_backup(source, hub, confirm=None, overwrite=False, dry_run=False):
    """控えを書き戻す。無いファイルは作り、内容の違う既存ファイルは確認できたときだけ退避してから上書きする。"""
    counts = {"作成": 0, "一致": 0, "上書き": 0, "保持": 0}
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    try:
        with zipfile.ZipFile(source) as archive:
            files, old_home = backup_manifest(archive)
            home = setup_home()
            hub = hub.resolve()
            verified = []
            for entry in files:
                data = archive.read(entry["archive"])
                require(hashlib.sha256(data).hexdigest() == entry.get("sha256"),
                        f"バックアップの内容が壊れています ({entry['archive']})")
                destination, external = restore_destination(entry, hub, old_home, home)
                verified.append((entry, data, destination, external))
            for entry, data, destination, external in verified:
                if destination.name in OLD_BACKUP_NAMES:
                    counts["保持"] += 1
                    print(f"保持 {entry.get('label') or destination.name} ({destination}) — 廃止した経路のファイルなので書き戻しません。")
                    continue
                redacted = [keys for keys in entry.get("redacted", []) if isinstance(keys, list) and keys]
                label = entry.get("label") or destination.name
                exists = destination.exists() or destination.is_symlink()
                if (destination.parent.resolve() != destination.parent or
                        (exists and (destination.is_symlink() or not destination.is_file()))):
                    counts["保持"] += 1
                    print(f"保持 {label} ({destination}) — 通常のファイルではないため書き戻しません。")
                    continue
                current = destination.read_bytes() if exists else None
                if redacted:
                    data, lost = carry_secrets(data, current, redacted)
                else:
                    lost = []
                legacy = (destination.name in ("agent-cycle.yaml", "agent-batch.yaml")
                          and load_wizard().legacy_dag_text(data.decode("utf-8-sig", errors="replace")))
                if legacy:
                    counts["保持"] += 1
                    print(f"保持 {label} ({destination}) — {legacy}。内容を確認してください。")
                    continue
                if current == data:
                    counts["一致"] += 1
                    print(f"一致 {label} ({destination})")
                    continue
                approved = False
                if external:
                    question = f"ハブ外の {destination} に書き戻しますか (y/n) [n] "
                    if dry_run:
                        print(f"確認 {label} ({destination}) — ハブ外への書き込みには確認が必要です。")
                        continue
                    approved = confirm is not None and confirm(question).strip().lower() in ("y", "yes")
                    if not approved:
                        counts["保持"] += 1
                        print(f"保持 {label} ({destination}) — ハブ外への書き込みには確認が必要です。")
                        continue
                if exists:
                    question = f"{destination} は現在の内容と異なります。既存を退避して上書きしますか (y/n) [n] "
                    if dry_run:
                        print(f"確認 {label} ({destination}) — 内容が異なるため、上書きするか確認します。")
                        continue
                    if not (approved or overwrite or (confirm is not None and confirm(question).strip().lower() in ("y", "yes"))):
                        counts["保持"] += 1
                        print(f"保持 {label} ({destination}) — 既存のファイルを残しました。")
                        continue
                    saved = destination.with_name(f"{destination.name}.{stamp}.bak")
                    require(destination.parent.resolve() == destination.parent and not destination.is_symlink(),
                            f"復元先が確認中に変わりました ({destination})")
                    with os.fdopen(os.open(saved, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as backup_file:
                        backup_file.write(current)
                    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as output:
                        temporary = Path(output.name)
                    try:
                        temporary.write_bytes(data)
                        shutil.copymode(destination, temporary)
                        os.replace(temporary, destination)
                    finally:
                        temporary.unlink(missing_ok=True)
                    counts["上書き"] += 1
                    print(f"上書き {label} ({destination}) — 既存は {saved.name} に退避しました。")
                elif dry_run:
                    print(f"作成 {label} ({destination}) — 実行すると作ります。")
                    continue
                else:
                    require(destination.parent.resolve() == destination.parent,
                            f"復元先が確認中に変わりました ({destination})")
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    with destination.open("xb") as output:
                        output.write(data)
                    counts["作成"] += 1
                    print(f"作成 {label} ({destination})")
                if lost:
                    print(f"  対処 控えに含めなかった {', '.join('.'.join(map(str, keys)) for keys in lost)} を手で設定してください。")
    except (OSError, ValueError, zipfile.BadZipFile, KeyError, EOFError) as error:
        print(f"復元できません — {error}", file=sys.stderr)
        return 1
    if dry_run:
        print("確認のみ。ファイルは変更していません。")
        return 0
    print("復元 " + "、".join(f"{key} {value} 件" for key, value in counts.items()) + "。")
    if counts["保持"]:
        print("保持したファイルを置き換える場合は、対話で復元先を確認してください。")
    print("復元後は goalie system doctor で診断し、Dagu と Copilot アプリの設定を確認してください。")
    return 0


def restore(args):
    hub = Path(args.dir).expanduser().resolve()
    confirm = input if sys.stdin.isatty() else None
    return restore_backup(Path(args.input).expanduser().resolve(), hub, confirm=confirm,
                          overwrite=args.overwrite, dry_run=args.dry_run)


# ---------------------------------------------------------------- 状態ページ

STATUS_MARKER = '<meta name="generator" content="goalie status-page">'
QUEUE_LABELS = {"pending": "取得待ち", "running": "実行中", "dispatched": "振り分け先で実行中"}
PHASE_LABELS = {
    "approval_pending": "承認待ち", "input_pending": "入力待ち", "awaiting_pickup": "取得待ち",
    "session_running": "実行中", "session_unresponsive": "応答なし",
}
OUTCOME_LABELS = {"ok": ("成功", "ok"), "failed": ("失敗", "danger"), "unknown": ("不明", "")}
STATUS_CSS = """
:root { --bg: #f5f6f8; --panel: #fff; --line: #e1e4e8; --text: #20242b; --muted: #626b77;
  --accent: #2563eb; --accent-bg: #eaf1ff; --danger: #c62835; --del: #ffebe9; --ok: #18794e; --add: #dafbe1;
  --warn: #946200; --warn-bg: #fff8c5; }
* { box-sizing: border-box; }
body { margin: 0; padding: 24px; background: var(--bg); color: var(--text);
  font: 13px/1.5 system-ui, -apple-system, "Segoe UI", "Hiragino Sans", "Yu Gothic UI", sans-serif; }
main { max-width: 960px; margin: 0 auto; display: grid; gap: 16px; }
h2 { margin: 0; font-size: 18px; }
.sub { color: var(--muted); font-size: 11px; }
.row { display: flex; align-items: baseline; gap: 8px; }
.spacer { flex: 1; }
.execution-card { min-width: 0; display: grid; gap: 12px; padding: 16px; border: 1px solid var(--line);
  border-radius: 12px; background: var(--panel); box-shadow: 0 1px 2px rgba(31, 35, 40, .04); }
.execution-card-head { display: flex; align-items: start; justify-content: space-between; gap: 10px; }
.execution-card-head h3 { margin: 0; font-size: 15px; }
.execution-card-head p { margin: 2px 0 0; color: var(--muted); font-size: 12px; }
.status { display: inline-flex; flex: none; padding: 2px 8px; border-radius: 999px; color: var(--muted);
  background: var(--bg); font-size: 11px; font-weight: 650; }
.status.active { color: var(--accent); background: var(--accent-bg); }
.status.ok { color: var(--ok); background: var(--add); }
.status.warn { color: var(--warn); background: var(--warn-bg); }
.status.danger { color: var(--danger); background: var(--del); }
table { width: 100%; border-collapse: collapse; }
th, td { padding: 6px 8px; border-top: 1px solid var(--line); text-align: left; vertical-align: top; }
th { color: var(--muted); font-size: 11px; font-weight: 600; border-top: 0; }
td.num, th.num { text-align: right; font-variant-numeric: tabular-nums; }
"""


def local_time(timestamp):
    return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M")


def credit_day_start(day):
    """台帳の日（UTC の日付）を、その日が始まるローカル時刻で表す。区切りは日次上限と同じ UTC のまま。"""
    return local_time(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp()) + "〜"


def duration(seconds):
    seconds = max(0, int(seconds))
    if seconds < 3600:
        return f"{seconds // 60} 分"
    if seconds < 86400:
        hours, minutes = seconds // 3600, seconds % 3600 // 60
        return f"{hours} 時間" + (f" {minutes} 分" if minutes else "")
    days, hours = seconds // 86400, seconds % 86400 // 3600
    return f"{days} 日" + (f" {hours} 時間" if hours else "")


def queue_files(folder):
    try:
        with os.scandir(folder) as entries:
            files = []
            for entry in entries:
                if not entry.name.endswith(".md") or not entry.is_file(follow_symlinks=False):
                    continue
                try:
                    files.append((entry.name, entry.stat(follow_symlinks=False).st_mtime))
                except FileNotFoundError:
                    continue
            return files
    except FileNotFoundError:
        return []


def job_ref(name):
    match = runner.REPORT_ID.fullmatch(name[:-3])
    return match.group(1) if match else "ID非表示"


ATTENTION_ACTIONS = {
    "approval_pending": "Kiro に渡す内容を確認し、実行するか判断する。",
    "input_pending": "依頼本文または振り先候補の不足を確認する。",
}


def status_data(box, now, last, days):
    """本文・ラベル・宛先を含めない、状態ページ用の集計。"""
    queue = []
    for state in QUEUE_LABELS:
        for name, since in queue_files(box / state):
            if (box / "results" / name).exists():
                continue
            phase = QUEUE_LABELS[state]
            engine = ""
            try:
                details = runner.engine_queue_status(box, state, box / state / name, runner.job_meta(box, state, name[:-3]))
            except (OSError, ValueError, TypeError, RecursionError):
                details = {}
            phase_code = details.get("phase", "")
            if details:
                phase = PHASE_LABELS.get(phase_code, phase)
                engine = "Kiro" if details["engine"] == "kiro" else "Copilot"
            queue.append({"ref": job_ref(name), "phase": phase, "engine": engine, "since": since,
                          "elapsed": now - since, "attention": ATTENTION_ACTIONS.get(phase_code)})
    queue.sort(key=lambda row: row["since"])
    results = sorted(queue_files(box / "results"), key=lambda item: item[1], reverse=True)[:last]
    recent = [{"ref": job_ref(name), "outcome": runner.report_outcome(box / "results" / name), "at": at}
              for name, at in results]
    credits = {"available": True, "days": [], "limit": None}
    try:
        ledger = runner.read_credit_ledger(box / runner.ENGINE_LEDGER)
    except (OSError, ValueError, RecursionError):
        credits["available"] = False
        ledger = {}
    try:
        config = runner.read_export_json(box / runner.TARGETS).get("engine_switch", {}).get("kiro", {})
        limit = config.get("daily_credit_limit") if isinstance(config, dict) else None
        credits["limit"] = float(limit) if runner.credit_number(limit) else None
    except (OSError, ValueError, AttributeError, OverflowError, RecursionError):
        pass
    today = datetime.fromtimestamp(now, timezone.utc).date()
    for offset in range(days):
        day = (today - timedelta(days=offset)).isoformat()
        records = [record for record in ledger.values() if record["day"] == day]
        try:
            charge = math.fsum(record["charge"] for record in records)
        except OverflowError:
            credits.update(available=False, days=[])
            break
        credits["days"].append({
            "day": day, "runs": len(records), "ok": sum(record["state"] == "ok" for record in records),
            "failed": sum(record["state"] == "failed" for record in records),
            "charge": round(charge, 3),
            "proposal_check_charge": round(sum(record["charge"] for record in records
                                               if record.get("proposal_check") is True), 3),
        })
    return {"queue": queue, "recent": recent, "credits": credits}


def card(title, summary, badge, body):
    return (f'<section class="execution-card"><div class="execution-card-head"><div><h3>{html.escape(title)}</h3>'
            f"<p>{html.escape(summary)}</p></div>{badge}</div>{body}</section>")


def badge(text, tone=""):
    return f'<span class="status {tone}">{html.escape(text)}</span>'


def table(headers, rows):
    head = "".join(f'<th class="{cls}">{html.escape(text)}</th>' for text, cls in headers)
    body = "".join("<tr>" + "".join(f'<td class="{cls}">{cell}</td>' for cell, (_, cls) in zip(row, headers)) + "</tr>"
                   for row in rows)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def plain_stat(info, check):
    return check(info.st_mode) and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT


def work_mailboxes(workspace):
    """稼働中の仕事フォルダ直下の JSON の件数・最古の更新時刻。本文や状態索引は読まない。"""
    meta = workspace / WORK
    if not (plain_stat(workspace.lstat(), stat.S_ISDIR) and plain_stat(meta.lstat(), stat.S_ISDIR)
            and plain_stat((meta / "workspace.json").lstat(), stat.S_ISREG)):
        raise ValueError("--workspace には goalie のワークスペースを指定してください")
    counts = {"inbox": (0, None), "outbox": (0, None)}
    works = meta / "works"
    try:
        if not plain_stat(works.lstat(), stat.S_ISDIR):
            return dict.fromkeys(counts)
        with os.scandir(works) as entries:
            folders = [Path(entry.path) for entry in entries
                       if re.fullmatch(r"w[1-9][0-9]*", entry.name) and entry.is_dir(follow_symlinks=False)]
    except OSError:
        return dict.fromkeys(counts)
    for folder in folders:
        for name, value in counts.items():
            if value is None:
                continue
            count, oldest = value
            mailbox = folder / name
            try:
                if not (plain_stat(folder.lstat(), stat.S_ISDIR) and plain_stat(mailbox.lstat(), stat.S_ISDIR)):
                    counts[name] = None
                    continue
                with os.scandir(mailbox) as entries:
                    for entry in entries:
                        if not entry.name.endswith(".json"):
                            continue
                        info = entry.stat(follow_symlinks=False)
                        if plain_stat(info, stat.S_ISREG):
                            count += 1
                            oldest = info.st_mtime if oldest is None else min(oldest, info.st_mtime)
                counts[name] = count, oldest
            except OSError:
                counts[name] = None
    return counts


def mailbox_card(mailboxes, now):
    rows = []
    for name, value in mailboxes.items():
        if value is None:
            rows.append((name, "未確認", "—"))
        else:
            count, oldest = value
            rows.append((name, str(count), duration(now - oldest) if oldest is not None else "—"))
    body = table((("フォルダ", ""), ("JSON件数", "num"), ("最古の更新から", "")), rows)
    return card("仕事の inbox / outbox", "未アーカイブの仕事を集計。ファイル名と本文は表示しません。", "", body)


def status_html(data, now, threshold):
    queue, recent, credits = data["queue"], data["recent"], data["credits"]
    stuck = sum(row["elapsed"] >= threshold for row in queue)
    if stuck:
        queue_badge = badge(f"{stuck} 件が {duration(threshold)}以上", "warn")
    else:
        queue_badge = badge(f"{len(queue)} 件", "active" if queue else "")
    queue_body = table(
        (("依頼", ""), ("状態", ""), ("実行先", ""), ("受け付け", ""), ("経過", "num")),
        [(html.escape(row["ref"]), badge(row["phase"], "warn" if row["elapsed"] >= threshold else ""),
          html.escape(row["engine"] or "—"), html.escape(local_time(row["since"])), html.escape(duration(row["elapsed"])))
         for row in queue],
    ) if queue else '<p class="sub">待っている依頼はありません。</p>'
    oldest = f"いちばん古い依頼は {duration(queue[0]['elapsed'])}前から待っています。" if queue else "すべて処理済みです。"
    sections = []
    action_rows = [(html.escape(row["ref"]), badge(row["phase"]), html.escape(row["attention"]))
                   for row in queue if row["attention"]]
    if action_rows:
        action_body = table((("依頼", ""), ("状態", ""), ("次に確認すること", "")), action_rows)
        sections.append(card("対応が必要", "承認や入力を待っている依頼だけを表示します。",
                             badge(f"{len(action_rows)} 件", "warn"), action_body))
    sections.append(card("待ち行列", oldest, queue_badge, queue_body))
    if "work_mailboxes" in data:
        sections.append(mailbox_card(data["work_mailboxes"], now))

    failed = sum(row["outcome"] == "failed" for row in recent)
    recent_body = table(
        (("依頼", ""), ("結果", ""), ("完了", "")),
        [(html.escape(row["ref"]), badge(*OUTCOME_LABELS.get(row["outcome"], OUTCOME_LABELS["unknown"])),
          html.escape(local_time(row["at"]))) for row in recent],
    ) if recent else '<p class="sub">完了した依頼はまだありません。</p>'
    sections.append(card("直近の実行", f"新しい順に {len(recent)} 件。",
                         badge(f"失敗 {failed} 件", "danger") if failed else badge("失敗なし", "ok" if recent else ""),
                         recent_body))

    if not credits["available"]:
        credit_body = '<p class="sub">Kiro クレジット台帳を読めません。goalie system doctor で確認してください。</p>'
        credit_badge, summary = badge("読めません", "danger"), "台帳の形式を確認してください。"
    else:
        today = credits["days"][0]
        limit = credits["limit"]
        if limit:
            ratio = today["charge"] / limit
            credit_badge = badge(f"本日 {today['charge']:g} / {limit:g}", "danger" if ratio >= 1 else "warn" if ratio >= .8 else "ok")
        else:
            credit_badge = badge(f"本日 {today['charge']:g}")
        summary = "Kiro を使った判断工程の消費量です。"
        credit_body = table(
            (("日付", ""), ("実行", "num"), ("成功", "num"), ("失敗", "num"), ("消費", "num"), ("提案チェック", "num")),
            [(html.escape(credit_day_start(row["day"])), str(row["runs"]), str(row["ok"]), str(row["failed"]), f"{row['charge']:g}", f"{row['proposal_check_charge']:g}")
             for row in credits["days"]],
        )
    sections.append(card("クレジット消費", summary, credit_badge, credit_body))
    generated = datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S")
    return f"""<!doctype html>
<html lang="ja">
<head>
<meta charset="utf-8">
{STATUS_MARKER}
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>パーソナルエージェントの状況</title>
<style>{STATUS_CSS}</style>
</head>
<body>
<main>
<div class="row"><h2>パーソナルエージェントの状況</h2><span class="spacer"></span><span class="sub">{html.escape(generated)} 時点</span></div>
{chr(10).join(sections)}
</main>
</body>
</html>
"""


def status_page(args):
    hub = Path(args.dir).expanduser().resolve()
    box = runner.box_of(hub, args.box)
    output = Path(args.output).expanduser().absolute() if args.output else box / "status.html"
    if args.last < 0 or not 1 <= args.days <= 366:
        print("--last は 0 以上、--days は 1〜366 にしてください。", file=sys.stderr)
        return 2
    if not math.isfinite(args.threshold_sec) or args.threshold_sec <= 0:
        print("状態ページの --threshold-sec は正の有限値にしてください。", file=sys.stderr)
        return 2
    try:
        folder_access(box)
        if output.is_symlink() or (output.exists() and STATUS_MARKER not in output.read_text(encoding="utf-8", errors="replace")):
            raise ValueError(f"このコマンドで作ったものではないファイルがあります ({output})。--output で別の場所を指定してください")
        now = time.time()
        data = status_data(box, now, args.last, args.days)
        if args.workspace:
            data["work_mailboxes"] = work_mailboxes(Path(args.workspace).expanduser().absolute())
        page = status_html(data, now, args.threshold_sec)
        output.parent.mkdir(parents=True, exist_ok=True)
        temporary = output.with_name(f".{output.name}.{os.getpid()}.tmp")
        try:
            temporary.write_text(page, encoding="utf-8", newline="\n")
            os.replace(temporary, output)
        finally:
            temporary.unlink(missing_ok=True)
    except (OSError, ValueError) as error:
        print(f"状態ページを作れません — {error}", file=sys.stderr)
        return 1
    print(f"状態ページを {output} に書き出しました（{output.as_uri()}）。")
    return 0
