"""パーソナルエージェントのローカル初期設定。"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys


HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
GUIDE = REPO / "docs/guides/personal-agent"
CHANGE_WATCH = REPO / "tools/change-watch"
GOALIE = HERE / "goalie.py"
QUEUE_DIRS = ("pending", "running", "dispatched", "done", "results", "tmp")
SYNC_DIRS = ("inbox", "proposal-inbox", "outbox")
REPORT_HEADING = "# パーソナルエージェント初期設定レポート\n"


def path_for(value: str | Path) -> Path:
    return Path(value).expanduser().resolve()


def read_object(path: Path, default: dict | None = None) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        if default is not None and not path.is_symlink():
            return default
        raise
    if not isinstance(data, dict):
        raise ValueError(f"JSON オブジェクトが必要です ({path})")
    return data


def json_text(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def create_file(path: Path, content: str) -> bool:
    """既存ファイルを保持する。"""
    try:
        with path.open("x", encoding="utf-8", newline="\n") as output:
            output.write(content)
    except FileExistsError:
        if not path.is_file():
            raise
        return False
    return True


def write_dag(path: Path, content: str) -> Path:
    # .new も手編集されていることがあるので、同じ内容を再利用しつつ別名に退避する。
    candidate = path
    number = 0
    while True:
        if create_file(candidate, content) or dag_matches(candidate, content):
            return candidate
        number += 1
        suffix = ".new" if number == 1 else f".{number}.new"
        candidate = path.with_name(path.name + suffix)


def dag_matches(path: Path, content: str) -> bool:
    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    return path.is_file() and path.read_text(encoding="utf-8-sig") == normalized


def change_watch_path() -> Path:
    if os.name == "nt":
        # Python で開く zipapp なので、実行可能拡張子 (PATHEXT) に依存しない。
        for directory in os.get_exec_path():
            candidate = Path(directory.strip('"')) / "change-watch.pyz"
            if candidate.is_file():
                return candidate.absolute()
        program_dir = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
        return program_dir / "Programs/change-watch/change-watch.pyz"
    executable = shutil.which("change-watch")
    return Path(executable) if executable else Path.home() / ".local/bin/change-watch"


def is_workspace(folder: Path) -> bool:
    return (folder / ".goalie/workspace.json").is_file()


def supports_proposal_sync(hub: Path) -> bool:
    if is_workspace(hub):
        return True
    state = hub / "state.json"
    if not state.is_file():
        return False
    try:
        # goalie proposals と同じく、旧形式の目標は直下の JSON オブジェクトで判定する。
        return isinstance(json.loads(state.read_text(encoding="utf-8")), dict)
    except (OSError, ValueError, RecursionError):
        return False


def render_dag(hub: Path, sync: Path, artifacts: Path, config: Path, change_watch: Path) -> str:
    template = (GUIDE / "agent-cycle.example.yaml").read_text(encoding="utf-8")
    # 配置前に実パスへ置き換える説明は、生成済み YAML には不要。
    template = template[template.index("description:"):]
    proposal_marker = "  # 提案同期は独立ステップ"
    proposal_start = template.find(proposal_marker)
    if proposal_start == -1:
        raise ValueError(f"DAG テンプレートに提案同期マーカーがありません ({proposal_marker.strip()})")
    if not is_workspace(hub):
        template = template.split("  # ワークスペースを使う場合", 1)[0]
        if not supports_proposal_sync(hub):
            template = template[:proposal_start]
    replacements = {
        '"C:/work/sandbox/tools/goalie/goalie.py"': GOALIE,
        '"/home/you/.local/state/change-watch/teams-sharepoint-bridge-agent/submitted.json"':
            hub / ".copilot-jobs/submitted.json",
        '"/home/you/.local/state/change-watch/teams-sharepoint-bridge-agent/invalid.jsonl"':
            hub / ".copilot-jobs/invalid.jsonl",
        '"/home/you/.config/change-watch/teams-sharepoint-bridge-agent/change-watch.yaml"': config,
        '"C:/work/hub/.copilot-jobs/targets.json"': hub / ".copilot-jobs/targets.json",
        '"C:/work/hub"': hub,
        '"C:/work/artifacts"': artifacts,
        **{f'"C:/Users/you/Example Org/Muse/{name}"': sync / name for name in SYNC_DIRS},
        "command: python": Path(sys.executable).absolute(),
        'command: "/home/you/.local/bin/change-watch"': change_watch,
    }

    def replace(match: re.Match) -> str:
        key = match[0]
        if key.startswith("command:"):
            if key != "command: python" and change_watch.suffix.lower() == ".pyz":
                python = json.dumps(Path(sys.executable).absolute().as_posix(), ensure_ascii=False)
                pyz = json.dumps(change_watch.as_posix(), ensure_ascii=False)
                return f"command: {python}\n      args:\n        - {pyz}"
            return "command: " + json.dumps(replacements[key].as_posix(), ensure_ascii=False)
        return json.dumps(replacements[key].as_posix(), ensure_ascii=False)

    if change_watch.suffix.lower() == ".pyz":
        replacements['command: "/home/you/.local/bin/change-watch"\n      args:'] = change_watch
    pattern = "|".join(re.escape(key) for key in sorted(replacements, key=len, reverse=True))
    return re.sub(pattern, replace, template)


class Wizard:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.read_only = args.check or args.dry_run
        self.interactive = not (self.read_only or args.yes)
        self.lines: list[str] = []
        self.failed = False

    def select_hub(self) -> None:
        self.hub = self.ask_path("ハブフォルダ", self.args.hub, Path.home() / "work/hub")
        self.box = self.hub / ".copilot-jobs"
        self.state_path = self.box / "setup-state.json"
        try:
            self.state = read_object(self.state_path, {})
        except (ValueError, OSError):
            self.note(f"状態ファイルを読めないため診断からやり直します ({self.state_path})")
            self.state = {}
        self.settings = self.state.get("settings")
        if not isinstance(self.settings, dict):
            self.settings = {}
        self.completed = self.state.get("completed")
        if not isinstance(self.completed, dict):
            self.completed = {}

    def ask(self, label: str, default: str) -> str:
        if self.interactive:
            return input(f"{label} [{default or '未指定'}] ").strip() or default
        return default

    def ask_path(self, label: str, explicit, default: Path | None, key: str = "") -> Path | None:
        if explicit is not None:
            return path_for(explicit)
        saved = self.settings.get(key) if key else None
        value = self.ask(label, saved if isinstance(saved, str) and saved else str(default or ""))
        return path_for(value) if value else None

    def note(self, message: str) -> None:
        print(message)
        self.lines.append(f"  - {message}")

    def save_state(self) -> None:
        self.runner.write_export_json(self.state_path, {
            "settings": self.settings, "completed": self.completed,
        })

    def step(self, title, action) -> None:
        print(f"\n{title}")
        offset = len(self.lines)
        try:
            status = action()
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            self.failed = True
            status = "要確認"
            self.note(str(error))
        self.lines.insert(offset, f"- [{'x' if status == '済' else ' '}] {title}（{status}）")
        print(f"  {status}")

    def configured(self, key: str, value, ready: bool, action) -> str:
        if self.read_only:
            if ready:
                return "済"
            return "実行予定" if self.args.dry_run else "未設定"
        resumed = ready and self.completed.get(key) == value
        status = action() or "済"
        self.settings[key] = value
        if status == "済":
            self.completed[key] = value
            if resumed:
                self.note("前回の設定を確認しました。")
        else:
            self.completed.pop(key, None)
        self.save_state()
        return status

    def goalie(self, *arguments: str) -> str:
        result = subprocess.run(
            [sys.executable, "-B", str(GOALIE), *arguments],
            capture_output=True, encoding="utf-8", errors="replace",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        if result.returncode:
            detail = result.stderr.strip() or result.stdout.strip()
            raise ValueError(f"goalie {' '.join(arguments[:2])} が終了コード {result.returncode} で失敗しました ({detail})")
        return result.stdout

    def prerequisites(self) -> str:
        self.note(f"Python {sys.version.split()[0]} ({sys.executable})")
        modules = (GOALIE, *(HERE / name for name in (
            "runner.py", "job_token.py", "route_sync.py", "discovery.py", "routines.py",
        )))
        missing = [path for path in modules if not path.is_file()]
        for path in modules:
            self.note(f"{path} ({'なし' if path in missing else 'あり'})")
        yaml = importlib.util.find_spec("yaml") is not None
        dagu = shutil.which("dagu")
        self.note("PyYAML あり" if yaml else "PyYAML が必要な場合は python -m pip install pyyaml を実行します。")
        self.note(f"Dagu {dagu}" if dagu else "Dagu が見つかりません。公式の配布元 https://github.com/dagu-org/dagu/releases から OS 用のバイナリを入手し、PATH に追加して dagu version を確認します。")
        if missing or sys.version_info < (3, 9):
            self.failed = True
        return "済" if yaml and dagu and not self.failed else "要確認"

    def hub_setup(self) -> str:
        self.select_hub()
        self.root = self.hub.parent
        self.roots = [str(self.root)]
        self.artifacts = self.root / "artifacts"
        targets = self.box / "targets.json"
        self.note(f"{self.box} に {', '.join(QUEUE_DIRS)} と targets.json を用意します。")
        data = read_object(targets, {})
        if not isinstance(data.get("targets", {}), dict):
            raise ValueError(f"{targets} の targets はオブジェクトにしてください")

        def create():
            self.runner.ensure_box(self.box)
            with self.runner.result_export_lock(self.box / self.runner.TARGETS_LOCK, blocking=True):
                current = read_object(targets, {})
                if "targets" not in current:
                    if targets.is_symlink():
                        raise ValueError(f"targets.json のシンボリックリンクを確認してください ({targets})")
                    self.runner.save_targets(self.box, {**current, "targets": {}})

        ready = "targets" in data and all((self.box / name).is_dir() for name in QUEUE_DIRS)
        return self.configured("hub", str(self.hub), ready, create)

    def routes(self) -> str:
        file = self.box / "targets.json"
        config = read_object(file, {}).get("auto_routing", {})
        if not isinstance(config, dict):
            raise ValueError("auto_routing はオブジェクトにしてください")
        existing = config.get("roots")
        saved = self.settings.get("roots")
        roots = existing if isinstance(existing, list) else saved
        if not isinstance(roots, list) or not all(isinstance(value, str) for value in roots):
            roots = [str(self.hub.parent)]
        if self.args.root:
            requested = self.args.root
        elif self.interactive:
            value = self.ask("探索ルート（複数の場合は ; 区切り）", ";".join(roots))
            requested = [item.strip() for item in value.split(";") if item.strip()]
        else:
            requested = roots
        requested = list(dict.fromkeys(str(path_for(item)) for item in requested))
        self.roots = config.get("roots", requested)
        if not isinstance(self.roots, list) or any(
            not isinstance(item, str) or "\x00" in item or not Path(item).is_absolute() for item in self.roots
        ):
            self.roots = requested
            raise ValueError("auto_routing.roots は絶対パスの配列にしてください")
        if self.roots != requested:
            self.note("既存の auto_routing.roots を使います。変更する場合は targets.json を編集してください。")
        self.note(f"探索ルート {', '.join(self.roots) or 'なし'}。自動振り先のモード {config.get('mode', 'result')}。")
        if self.args.dry_run:
            self.note("targets.json の不足キーを補い、goalie job route-sync で振り先とマシン索引を更新します。")

        def sync():
            if file.is_symlink() or (self.box / "routing-index.json").is_symlink():
                raise ValueError("targets.json と routing-index.json は通常のファイルにしてください")
            with self.runner.result_export_lock(self.box / self.runner.TARGETS_LOCK, blocking=True):
                data = read_object(file)
                routing = data.setdefault("auto_routing", {})
                if not isinstance(routing, dict):
                    raise ValueError("auto_routing はオブジェクトにしてください")
                previous = routing.copy()
                routing.setdefault("roots", self.roots)
                routing.setdefault("mode", "result")
                self.runner.route_sync.settings(data)
                if routing != previous:
                    self.runner.save_targets(self.box, data)
            self.route_sync()
            if self.roots:
                index = read_object(self.box / "routing-index.json")
                self.note(f"索引に振り先 {len(index['targets'])} 件、ステートマシン {len(index['machines'])} 件を登録しました。")
            else:
                self.note("探索ルートが空です。targets.json の auto_routing.roots を設定してください。")
                return "未設定"

        index = self.box / "routing-index.json"
        ready = "roots" in config and "mode" in config and index.is_file()
        return self.configured("roots", self.roots, ready, sync)

    def route_sync(self) -> None:
        self.goalie("job", "route-sync", "--dir", str(self.hub))

    def sync_setup(self) -> str:
        self.sync = self.ask_path("SharePoint の同期フォルダ（任意）", self.args.sync_dir, None, "sync")
        status = "手動"
        if self.sync:
            folders = [self.sync / name for name in SYNC_DIRS]
            self.note(f"{self.sync} に {', '.join(SYNC_DIRS)} を用意します。")

            def create():
                for folder in folders:
                    folder.mkdir(parents=True, exist_ok=True)

            status = self.configured("sync", str(self.sync), all(p.is_dir() for p in folders), create)
        self.note("SharePoint サイトでドキュメント ライブラリを作り、ライブラリの「同期」から OneDrive に登録します。")
        self.note("エクスプローラーで同期フォルダを右クリックし、「このデバイス上で常に保持する」を選びます。同期先の実パスを --sync-dir に指定します。")
        return status

    def artifact_setup(self) -> str:
        self.artifacts = self.ask_path(
            "成果物フォルダ", self.args.artifact_dir, self.root / "artifacts", "artifacts",
        )
        self.note(f"成果物フォルダ {self.artifacts} を用意します。")
        return self.configured("artifacts", str(self.artifacts), self.artifacts.is_dir(),
                               lambda: self.artifacts.mkdir(parents=True, exist_ok=True))

    def dag_setup(self) -> str:
        directory = self.ask_path("Dagu YAML の配置先ディレクトリ", self.args.dagu_dir, self.hub, "dagu")
        dag = directory / "agent-cycle.yaml"
        config = Path.home() / ".config/change-watch/teams-sharepoint-bridge-agent/change-watch.yaml"
        change_watch = change_watch_path()
        sync = self.sync or self.hub / "sync"
        if not self.sync:
            self.note(f"仮の同期先 {sync} を使います。実際の同期先を --sync-dir で指定してから DAG を登録します。")
        self.note(f"Dagu YAML {dag}。")
        if not supports_proposal_sync(self.hub):
            self.note("提案同期を使うには、ハブをワークスペース化してウィザードを再実行します。")
        if not config.is_file():
            example = CHANGE_WATCH / "agents/teams-sharepoint-bridge-agent/change-watch.yaml.example"
            self.note(f"{example} を {config} へコピーします。")
        self.note(f"change-watch 設定の sources.teams-requests.folder.path を {sync / 'inbox'} に、settle_sec を 10 に設定します。")
        if not change_watch.is_file():
            installer = CHANGE_WATCH / "install.py"
            self.note(f'python "{installer}" install --agent teams-sharepoint-bridge-agent --no-dags を実行し、{change_watch} を用意します。Windows は change-watch.pyz を使います。')
        self.note("同期フォルダと設定を確認してから、生成した YAML を Dagu の DAG ディレクトリ（既定 ~/.config/dagu/dags）へ置きます。")
        self.note("サービスで動かす場合は実行アカウントから Python と同期先へのアクセスを確認します。OneDrive がログイン中だけ同期する場合はログインセッションで動かします。")
        content = render_dag(self.hub, sync, self.artifacts, config, change_watch)

        def create():
            directory.mkdir(parents=True, exist_ok=True)
            actual = write_dag(dag, content)
            if actual != dag:
                self.note(f"既存の DAG と差分があります。{actual} を生成しました。差分を確認してから登録します。")
            create_file(self.box / "submitted.json", "{}\n")
            return "差分確認" if actual != dag else "済"

        matches = dag_matches(dag, content)
        ready = matches and (self.box / "submitted.json").is_file()
        if self.read_only and dag.is_file() and not matches:
            self.note(f"差分がある場合は {dag.name}.new に生成します。")
        return self.configured("dagu", str(directory), ready, create)

    def copilot(self) -> str:
        prompt = self.hub / "copilot-automation-prompt.txt"
        self.note(f"job prompt --stay 50 の出力先 {prompt}。")
        self.note("Copilot アプリでハブをプロジェクトとして開き、自動実行の設定にプロンプトを貼り付けます。各宛先フォルダも一度プロジェクトとして開きます。")

        def create():
            if not prompt.is_file():
                create_file(prompt, self.goalie("job", "prompt", "--dir", str(self.hub), "--stay", "50"))

        return self.configured("copilot", str(prompt), prompt.is_file(), create)

    def power_automate(self) -> str:
        guide = GUIDE / "README.md"
        self.note("Power Automate は手動で設定します。")
        self.note(f"往路は Teams の親投稿を許可リストと照合し、並列度 1 で SharePoint inbox に依頼 JSON を作成します。{guide} の「Teams と Power Automate の往路」を参照。")
        if supports_proposal_sync(self.hub):
            self.note(f"提案採否は承認者を確認し、採否用 JSON を proposal-inbox に保存します。{guide} の「Power Automate で提案の採否を返す」を参照。")
        else:
            self.note("提案採否のフローを使うには、ハブをワークスペース化してウィザードを再実行します。")
        self.note(f"復路は outbox の result.json から元の Teams スレッドに返信し、成果物の SharePoint リンクを添えます。{guide} の「Power Automate の復路レシピ」を参照。")
        return "手動"

    def routine_policy(self, folder: Path) -> dict:
        index = read_object(self.box / "routing-index.json", {})
        skills = index.get("skills_dirs", [])
        machines = index.get("machines", [])
        if not isinstance(skills, list) or not isinstance(machines, list):
            raise ValueError("ルーティング索引の skills_dirs と machines は配列にしてください")
        skills_dirs = {}
        sources = {}
        for entry in skills:
            if (isinstance(entry, dict) and entry.get("has_statemachine_use") is True
                    and isinstance(entry.get("dir"), str)):
                directory = Path(entry["dir"])
                if directory.is_absolute() and directory.is_dir():
                    skills_dirs[directory] = None
        for entry in machines:
            if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
                continue
            machine = Path(entry["path"])
            if machine.is_absolute() and machine.parent.name == ".statemachine" and machine.is_dir():
                sources[machine.parent] = None
        return {
            "routines": {
                "skills_dirs": [str(path) for path in skills_dirs],
                "sources": [str(path) for path in sources],
                "publish_to": str(folder / ".statemachine"),
                "write_skills": [],
            },
            "discovery": {"enabled": False, "collectors": {}, "auto_execute": [], "routine_dir": str(folder)},
        }

    def hub_routine_policy(self) -> tuple[Path, dict] | None:
        policy = self.hub / "policy.json"
        if not is_workspace(self.hub) or not policy.is_file():
            return None
        data = read_object(policy)
        discovery = data.setdefault("discovery", {})
        if not isinstance(discovery, dict):
            raise ValueError(f"{policy} の discovery はオブジェクトにしてください")
        routine_dir = discovery.get("routine_dir")
        if isinstance(routine_dir, str) and routine_dir.strip():
            return None
        return policy, data

    def routines(self) -> str:
        saved = self.settings.get("routines")
        if self.interactive and self.ask("業務係・Discovery を使いますか (y/n)", "y" if saved else "n").lower() not in ("y", "yes"):
            if self.settings.pop("routines", None) is not None:
                self.completed.pop("routines", None)
                self.save_state()
            return "任意"
        if not self.interactive and not isinstance(saved, str):
            self.note("業務係を使う場合は対話モードでワークスペースを指定します。")
            return "任意"
        folder = self.ask_path("業務係ワークスペース", None, self.root / "routines", "routines")
        policy = folder / "policy.json"
        meta = folder / ".goalie"
        self.note(f"業務係 {folder} に policy.json とワークスペースの雛形を用意します。")
        self.note(f"{GUIDE / 'README.md'} の「定型業務とステートマシン」「自律的な発見・提案と成果物」を参照し、write_skills、承認範囲、Discovery の収集元を人が決めます。")

        workspace = meta / "workspace.json"
        hub_policy = self.hub / "policy.json"
        link_unavailable = is_workspace(self.hub) and not hub_policy.is_file()
        if link_unavailable:
            self.note(f"{hub_policy} が無いため、業務係へのリンク (discovery.routine_dir) は未設定です。")

        def create():
            initialized = workspace.is_file()
            if not initialized and any(p.exists() or p.is_symlink() for p in (
                workspace, meta / "works.json", folder / ".dot", folder / "state.json",
            )):
                raise ValueError(f"既存のワークスペース構成を確認してください ({folder})")
            folder.mkdir(parents=True, exist_ok=True)
            if not policy.is_file():
                create_file(policy, json_text(self.routine_policy(folder)))
            if not initialized:
                self.goalie("init", "--dir", str(folder), "--name", "routines", "--workspace")
            with self.runner.result_export_lock(self.box / self.runner.TARGETS_LOCK, blocking=True):
                update = self.hub_routine_policy()
                if update is not None:
                    path, data = update
                    if path.is_symlink():
                        raise ValueError(f"policy.json は通常のファイルにしてください ({path})")
                    data["discovery"]["routine_dir"] = str(folder)
                    self.runner.write_export_json(path, data)
                elif is_workspace(self.hub) and not hub_policy.is_file():
                    return "未設定"

        update = self.hub_routine_policy()
        if update is not None:
            self.note(f"{update[0]} の discovery.routine_dir に {folder} を設定します。")
        ready = policy.is_file() and workspace.is_file() and not link_unavailable and update is None
        return self.configured("routines", str(folder), ready, create)

    def connectivity(self) -> str:
        index_path = self.box / "routing-index.json"
        if self.args.dry_run and self.roots:
            self.note("route-sync を再実行し、索引の conflicts を確認します。")
        if not self.read_only and self.roots:
            if index_path.is_symlink() or (self.box / "targets.json").is_symlink():
                raise ValueError("targets.json と routing-index.json は通常のファイルにしてください")
            self.note("route-sync を再実行します。")
            self.route_sync()
        index = read_object(index_path, {}) if self.roots else {}
        targets = index.get("targets", [])
        machines = index.get("machines", [])
        conflicts = index.get("conflicts", [])
        if not all(isinstance(value, list) for value in (targets, machines, conflicts)):
            raise ValueError(f"ルーティング索引の形式を確認してください ({index_path})")
        if index:
            automatic = sum(isinstance(entry, dict) and entry.get("auto") is True for entry in targets)
            self.note(f"索引の振り先 {len(targets)} 件（自動登録 {automatic} 件）、ステートマシン {len(machines)} 件。")
            self.note(f"索引 conflicts {len(conflicts)} 件。")
            for conflict in conflicts:
                self.note(str(conflict))
        else:
            automatic = 0
            self.note("ルーティング索引は未生成です。")
        if not automatic:
            self.note("自動登録が 0 件の場合は、探索ルート内のハブ以外のフォルダに goalie init で .goalie/state.json を作るか、goal.md または .statemachine/<名前>/workflow.yaml を置きます。")
        if self.sync and self.interactive:
            self.note("ダミー依頼を投入する場合は、テスト用のチーム・チャンネルへの返信を無効にしてから進めます。")
        if self.sync and self.interactive and self.ask("同期 inbox にダミー依頼を置きますか (y/n)", "n").lower() in ("y", "yes"):
            request_id = "setup-wizard-test"
            request = self.sync / "inbox" / f"{request_id}.json"
            table = self.runner.load_targets(self.box)["targets"]
            target = next((name for name, entry in table.items()
                           if isinstance(entry, dict) and entry.get("mode") == "result"
                           and isinstance(entry.get("dir"), str) and Path(entry["dir"]).is_dir()), None)
            if not target:
                self.note("result モードの宛先を登録し、投入する JSON の target をその宛先名に変更してから Dagu を実行します。")
            created = create_file(request, json_text({
                "request_id": request_id, "team_id": "setup-test-team",
                "channel_id": "setup-test-channel", "message_id": "setup-test-message",
                "author": "setup-wizard", "posted_at": datetime.now(timezone.utc).isoformat(),
                "target": target,
                "text": "疎通確認です。外部操作を行わず、受信できたことだけを報告してください。",
            }))
            self.note(f"{request} {'を作成しました' if created else 'は既に存在します'}。")
            self.note(f"テスト用 ID への返信を無効にし、Dagu を 1 回起動して submitted.json と pending を確認します。Copilot の完了後に outbox/{request_id}.result.json を確認します。")
        else:
            self.note("ダミー依頼の投入は対話モードで選択できます。")
        return "要確認" if conflicts else ("済" if index else "未設定")

    def run(self) -> int:
        self.sync = None
        self.step("1. 前提チェック", self.prerequisites)
        if not self.read_only:
            if self.failed:
                return 1
            import runner
            self.runner = runner
        self.step("2. ハブフォルダ", self.hub_setup)
        if not hasattr(self, "hub"):
            return 1
        self.step("3. 探索ルートと振り先", self.routes)
        if self.roots:
            self.root = Path(self.roots[0])
        self.step("4. 同期フォルダ", self.sync_setup)
        self.step("5. 成果物フォルダ", self.artifact_setup)
        self.step("6. Dagu 設定", self.dag_setup)
        self.step("7. Copilot 自動実行", self.copilot)
        self.step("8. Power Automate", self.power_automate)
        self.step("9. 業務係・Discovery", self.routines)
        self.step("10. 疎通確認", self.connectivity)
        report = REPORT_HEADING + "\n" + "\n".join(self.lines) + "\n"
        print("\n" + report, end="")
        if not self.read_only:
            path = self.hub / "setup-report.md"
            if path.is_symlink():
                raise ValueError(f"既存のレポートを保持しました ({path})")
            if path.exists() and not path.read_text(encoding="utf-8").startswith(REPORT_HEADING):
                print(f"警告: 見出しが一致しないため、既存のレポートを保持しました ({path})", file=sys.stderr)
            else:
                path.write_text(report, encoding="utf-8")
        return int(self.failed)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="診断のみ")
    parser.add_argument("--dry-run", action="store_true", help="実行予定の表示のみ")
    parser.add_argument("--yes", action="store_true", help="既定値で自動設定")
    for option in ("hub", "sync-dir", "artifact-dir", "dagu-dir"):
        parser.add_argument(f"--{option}")
    parser.add_argument("--root", action="append", help="探索ルート（複数指定可）")
    try:
        return Wizard(parser.parse_args()).run()
    except (EOFError, KeyboardInterrupt):
        print("\n設定を中断しました。同じハブを指定して再開できます。", file=sys.stderr)
        return 130
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    if os.name == "nt" and not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    sys.exit(main())
