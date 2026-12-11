"""パーソナルエージェントの診断・ローカル疎通確認・詰まり検知。"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

import runner

HERE = Path(__file__).resolve().parent
WATCH = HERE.parent / "change-watch"
STUCK_STATES = ("pending", "running", "dispatched")
HOOK_EVENTS = {"sessionStart": "start", "preToolUse": "pre", "postToolUse": "post"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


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


def targets_check(box, hub):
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
    require(teams, "Teams 用の宛先を登録してください")
    default = data.get("default")
    require(default is None or (isinstance(default, str) and default in teams),
            "default は Teams 用の宛先名にしてください")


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
    marketplace = state / "plugin-marketplace"
    plugin = marketplace / "plugins/hookpack-discipline"
    manifest = runner.read_export_json(marketplace / ".github/plugin/marketplace.json")
    entries = manifest.get("plugins")
    require(isinstance(entries, list) and any(isinstance(entry, dict)
                and entry.get("name") == "hookpack-discipline"
                and entry.get("source") in ("./plugins/hookpack-discipline", "plugins/hookpack-discipline")
                for entry in entries), "マーケットプレイスに作法フックを登録してください")
    manifest = runner.read_export_json(plugin / "plugin.json")
    require(manifest.get("hooks") == "hooks.json", "プラグインの hooks.json 参照を確認してください")
    hooks = runner.read_export_json(plugin / "hooks.json").get("hooks")
    require(isinstance(hooks, dict), "作法フックの hooks がありません")
    for event, entry in HOOK_EVENTS.items():
        handlers = hooks.get(event)
        require(isinstance(handlers, list) and handlers, f"作法フック {event} がありません")
        shell = "powershell" if os.name == "nt" else "bash"
        for handler in handlers:
            command = handler.get(shell) if isinstance(handler, dict) else None
            parts = command.split('"') if isinstance(command, str) else []
            require(len(parts) == 7 and parts[2].strip() == "" and
                    parts[4].split() == [entry, "--client", "copilot", "--state"] and
                    Path(parts[5]) == state, f"作法フック {event} のコマンドまたは状態フォルダが不正です")
            access(Path(parts[1]), os.R_OK | os.X_OK)
            hook = Path(parts[3])
            access(hook, os.R_OK)
            for name in ("discipline.pack.json", "discipline.rules.json"):
                access(hook.parent.parent / "packs" / name, os.R_OK)


def dag_steps(document):
    require(shutil.which("dagu"), "Dagu が PATH にありません")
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
    for name in ("export-results", "detect-stuck"):
        args = step_args(name)
        require(args[1:3] == ["job", name] and same_path(args[0], goalie),
                f"{name} の goalie.py とサブコマンドを確認してください")
        match(args, "--dir", hub)
        match(args, "--outbox", sync / "outbox")
        require(not steps[name].get("depends") and not steps[name].get("preconditions"),
                f"{name} を依頼受付から独立して実行してください")
        if name == "detect-stuck" and "--threshold-sec" in args:
            threshold = float(flag(args, "--threshold-sec"))
            require(math.isfinite(threshold) and threshold > 0, "detect-stuck のしきい値を確認してください")
    args = step_args("export-results")
    match(args, "--ledger", ledger)
    match(args, "--artifact-root", artifacts)
    folder_access(ledger.parent, write=True)
    access(ledger, os.R_OK | os.W_OK)
    ledger_check(ledger)


def doctor(args):
    hub = Path(args.dir).expanduser().resolve()
    box = hub / runner.BOX_NAME
    failed = False

    def check(label, fix, action):
        nonlocal failed
        try:
            action()
        except (OSError, ValueError, TypeError, RecursionError) as error:
            failed = True
            print(f"異常 {label} — {error}。対処 {fix}")
        else:
            print(f"正常 {label}")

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

    check("ウィザード設定", "setup_wizard.py を同じハブで再実行してください。", read_settings)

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
        require(prompt.read_text(encoding="utf-8-sig") == runner.automation_prompt(hub, None, args.stay),
                f"現在の job prompt 出力と差分があります ({prompt})")

    check("Dagu・change-watch 設定", "ウィザード生成物を確認し、実際の DAG と各パスをそろえてください。",
          lambda: dag_check(dag, hub, box, sync, artifacts, args.goalie))
    check("同期フォルダ", "--sync-dir と OneDrive のローカル保持・アクセス設定を確認してください。", sync_check)
    check("targets.json", "job route-sync または宛先表の編集で振り先と既定値を修正してください。",
          lambda: targets_check(box, hub))
    check("Copilot プロンプト鮮度",
          f"job prompt --dir <ハブ> --stay {args.stay} で再生成し、ファイルとアプリの自動実行を更新してください。",
          prompt_check)
    check("作法フック", "ウィザードの作法フック手順で生成物を更新し、Copilot プラグインを確認してください。",
          lambda: discipline_check(box))
    check("実行ユーザーの権限", "Dagu の実行ユーザーでフォルダを用意し、必要な読み書き権限を付けてください。",
          permissions)
    check("実行先切替設定", "targets.json の engine_switch と宛先ごとの設定を修正してください。",
          lambda: engine_check(box))
    check("Kiro クレジット台帳", "kiro-credits.json をバックアップし、形式や権限を修復してください。",
          lambda: credit_check(box))
    if not failed:
        print("ローカル診断合格。同期・アプリへの貼り付けとプラグイン有効化は実機で確認してください。")
    return int(failed)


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
            root = Path(directory).resolve()
            env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8",
                   "TMPDIR": str(root), "TMP": str(root), "TEMP": str(root)}
            for key in ("TEAMS_BRIDGE_GOALIE_JOB", "TEAMS_BRIDGE_LEDGER"):
                env.pop(key, None)

            def run(command, *options):
                result = subprocess.run([*command, *map(str, options)], cwd=root, env=env,
                                        capture_output=True, encoding="utf-8", timeout=20)
                require(result.returncode == 0,
                        f"終了コード {result.returncode} {result.stderr.strip() or result.stdout.strip()}")
                return result.stdout.strip()

            hub, target, inbox, outbox, artifacts = (root / name for name in
                                                      ("hub", "target", "inbox", "outbox", "artifacts"))
            for folder in (hub, target, inbox, outbox, artifacts):
                folder.mkdir()
            box = runner.box_of(hub)
            runner.ensure_box(box)
            targets = box / runner.TARGETS
            runner.save_targets(box, {"default": "test", "targets": {"test": {"dir": str(target), "mode": "result"}}})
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
            report = "合成テストの処理が完了しました。"
            artifact = artifacts / "report.txt"
            artifact.write_text(report, encoding="utf-8")
            run(job, "finish", "--dir", hub, "--id", job_id, "--status", "ok", "--note", report, "--artifact", artifact)

            phase = "結果と成果物の回収"
            export = ["export-results", "--dir", hub, "--ledger", ledger, "--outbox", outbox, "--artifact-root", artifacts]
            require(json.loads(run(job, *export))["exported"] == [request_id], "結果が出力されませんでした")
            result = runner.read_export_json(outbox / f"{request_id}.result.json")
            require((result["request_id"], result["job_id"], result["status"], result["report"])
                    == (request_id, job_id, "ok", report), "出力された結果が模擬実行と一致しません")
            require((outbox / result["artifacts"][0]["path"]).read_text(encoding="utf-8") == report,
                    "回収した成果物が模擬実行と一致しません")
            require(json.loads(run(job, *export))["skipped"] == [request_id], "結果の再出力抑止が機能していません")
    except (OSError, ValueError, TypeError, KeyError, IndexError, subprocess.SubprocessError) as error:
        print(f"合成 E2E 不合格 ({phase}) — {error}", file=sys.stderr)
        return 1
    print("合成 E2E 合格。依頼の受付・模擬実行・結果と成果物の回収を確認し、テストフォルダを削除しました。")
    return 0


def stuck_causes(box, hub, state, path, meta, busy):
    if state != "pending":
        return ["振り先セッションの中断・無応答", "完了記録 (job finish / done) の未実行または失敗"]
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
        if destination in busy:
            causes.insert(0, "同じ振り先の先行依頼が実行中")
    if runner.engine_choice(box, meta)[2] in ("engine_config_invalid", "ambiguous_target_config"):
        causes.append("エンジンまたは振り先の設定不備")
    if isinstance(meta.get("engine_run"), dict) and meta["engine_run"].get("reason"):
        causes.append("実行先切替が発生。job status または Dagu の履歴を確認")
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


def detect_stuck(args):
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
        busy = runner.busy_targets(box, runner.norm(hub))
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
                    if age < args.threshold_sec or (box / "results" / name).exists():
                        continue
                    meta = runner.job_meta(box, state, path.stem)
                    causes = stuck_causes(box, hub, state, path, meta, busy)
                    if path.stat().st_mtime != since or (box / "results" / name).exists():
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
                    "elapsed_sec": int(age), "threshold_sec": args.threshold_sec, "possible_causes": causes,
                }
                if destination.exists():
                    continue
                try:
                    runner.write_export_json(destination, payload, create=True)
                except FileExistsError:
                    continue
                summary["exported"] += 1
        summary["cleared"] = clear_resolved(outbox, source, active)
    except (OSError, ValueError, TypeError) as error:
        print(f"詰まり検知に失敗しました — {error}。受け箱・振り先表・同期 outbox を確認してください。", file=sys.stderr)
        return 1
    print(json.dumps(summary, ensure_ascii=False))
    return 0
