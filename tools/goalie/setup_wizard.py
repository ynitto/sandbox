"""パーソナルエージェントのローカル初期設定。"""

from __future__ import annotations

import argparse
from contextlib import nullcontext
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys


HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
# ウィザードが読み込む DAG の雛形は goalie フォルダ内に置く（docs には依存しない）。
DAG_TEMPLATES = HERE / "dags"
# 利用者向けガイドの場所を案内文に表示するためだけに使う。ウィザードはここから何も読み込まない。
GUIDE = REPO / "docs/guides/personal-agent"
CHANGE_WATCH = REPO / "tools/change-watch"
GOALIE = HERE / "goalie.py"
GOALIE_MODULES = (
    "goalie.py", "runner.py", "discovery.py", "routines.py", "route_sync.py", "job_token.py", "state_store.py",
    "personal_ops.py",
)
BRIDGE = CHANGE_WATCH / "agents/teams-sharepoint-bridge-agent/teams_bridge.py"
HOOKPACK = REPO / "tools/hookpack"
HOOKPACK_FILES = ("runtime/hook_dispatch.py", "packs/discipline.pack.json", "packs/discipline.rules.json")
DISCIPLINE_PLUGIN = "hookpack-discipline"
DISCIPLINE_EVENTS = {"sessionStart": "start", "preToolUse": "pre", "postToolUse": "post"}
QUEUE_DIRS = ("pending", "running", "dispatched", "done", "results", "tmp")
SYNC_DIRS = ("inbox", "proposal-inbox", "outbox")
PERSONAL_SKILLS = ("persona-use", "ltm-use", "wiki-use", "statemachine-use", "gitlab-idd")
WIKI_DIRS = ("memory", "atom", "topic", "memo", "shared", "meta")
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


def obsidian_settings_path(home: Path) -> Path | None:
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        return Path(appdata) / "obsidian/obsidian.json" if appdata else None
    base = home / "Library/Application Support" if sys.platform == "darwin" else home / ".config"
    return base / "obsidian/obsidian.json"


def detect_obsidian_vaults(settings: Path | None) -> list[tuple[Path, bool]]:
    if settings is None:
        return []
    try:
        vaults = read_object(settings).get("vaults")
    except (OSError, ValueError, RecursionError):
        return []
    if not isinstance(vaults, dict):
        return []
    found = {}
    for entry in vaults.values():
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str) or not entry["path"].strip():
            continue
        try:
            path = Path(entry["path"]).expanduser()
            if not path.is_absolute() or not path.is_dir():
                continue
            path = path.resolve()
        except (OSError, ValueError, RuntimeError):
            continue
        found[path] = found.get(path, False) or entry.get("open") is True
    return list(found.items())


def obsidian_wiki_path(vault: Path, wiki_dir: str) -> Path:
    relative = Path(wiki_dir)
    if not relative.parts or relative.anchor or ".." in relative.parts:
        raise ValueError("wiki_dir には vault 内の相対フォルダを指定してください")
    wiki = vault / relative
    if wiki.resolve() != wiki:
        raise ValueError(f"Wiki の書き込み先にリンクは使えません ({wiki})")
    return wiki


def json_text(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def create_file(path: Path, content: str) -> bool:
    """既存ファイルを保持する。"""
    try:
        output = path.open("x", encoding="utf-8", newline="\n")
    except FileExistsError:
        if not path.is_file():
            raise
        return False
    try:
        with output:
            output.write(content)
    except (OSError, UnicodeError, KeyboardInterrupt):
        path.unlink(missing_ok=True)
        raise
    return True


def write_generated(path: Path, content: str) -> Path:
    # .new も手編集されていることがあるので、同じ内容を再利用しつつ別名に退避する。
    candidate = path
    number = 0
    while True:
        if create_file(candidate, content) or generated_matches(candidate, content):
            return candidate
        number += 1
        suffix = ".new" if number == 1 else f".{number}.new"
        candidate = path.with_name(path.name + suffix)


def content_digest(content: str) -> str:
    """改行の違いを無視した生成物の指紋。手編集の有無を drift で見分けるために記録する。"""
    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def generated_matches(path: Path, content: str) -> bool:
    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    try:
        return path.is_file() and path.read_text(encoding="utf-8-sig") == normalized
    except UnicodeDecodeError:
        return False


def copy_missing(source: Path, destination: Path) -> bool:
    with source.open("rb") as original:
        try:
            output = destination.open("xb")
        except FileExistsError:
            if not destination.is_file():
                raise
            return False
        try:
            with output:
                shutil.copyfileobj(original, output)
        except (OSError, KeyboardInterrupt):
            destination.unlink(missing_ok=True)
            raise
    return True


def require_sources(label: str, paths, remedy: str) -> None:
    """コピー元・実行元となる他ツールのファイルが揃っているかを事前に確かめる。"""
    missing = [path for path in paths if not path.exists()]
    if missing:
        raise ValueError(
            f"{label}が見つかりません（{', '.join(path.as_posix() for path in missing)}）。"
            f"setup_wizard.py はリポジトリ一式を取得した状態で tools/goalie から実行します。{remedy}"
        )


def path_stat(path: Path) -> os.stat_result | None:
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def check_skill_directory(path: Path) -> bool:
    info = path_stat(path)
    if info is None:
        return False
    # OneDrive 等のクラウド再解析点は通常のフォルダとして扱い、
    # シンボリックリンクとジャンクションだけを拒否する。
    if (not stat.S_ISDIR(info.st_mode)
            or getattr(info, "st_reparse_tag", 0) in (0xA0000003, 0xA000000C)):
        raise ValueError(f"スキル設定先のディレクトリを確認してください ({path})")
    return True


def recommended_root(windows: bool) -> Path:
    return Path("C:/work") if windows else Path.home() / "work"


def render_change_watch(sync: Path, state: Path) -> str:
    return f"""version: 1
state_dir: {json.dumps(state.as_posix(), ensure_ascii=False)}
sources:
  teams-requests:
    folder:
      path: {json.dumps((sync / "inbox").as_posix(), ensure_ascii=False)}
      include: ["*.json"]
      content: json
      settle_sec: 10
      hash: true
    schedule: "* * * * *"
"""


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


def render_dag(
    hub: Path, sync: Path, artifacts: Path, config: Path, change_watch: Path,
    goalie: Path = GOALIE, python: Path | None = None, bridge: Path | None = None,
) -> str:
    python = python or Path(sys.executable).absolute()
    template = (DAG_TEMPLATES / "agent-cycle.example.yaml").read_text(encoding="utf-8")
    # 配置前に実パスへ置き換える説明は、生成済み YAML には不要。
    template = template[template.index("description:"):]
    # goalie doctor の dag_check が必須とする独立ステップ。テンプレートから欠けたら生成を止める。
    for step in ("export-results", "detect-stuck"):
        if f"  - name: {step}\n" not in template:
            raise ValueError(f"DAG テンプレートに {step} ステップがありません")
    proposal_marker = "  # 提案同期は独立ステップ"
    proposal_start = template.find(proposal_marker)
    if proposal_start == -1:
        raise ValueError(f"DAG テンプレートに提案同期マーカーがありません ({proposal_marker.strip()})")
    if not is_workspace(hub):
        template = template.split("  # ワークスペースを使う場合", 1)[0]
        if not supports_proposal_sync(hub):
            template = template[:proposal_start]
    replacements = {
        '"C:/work/sandbox/tools/goalie/goalie.py"': goalie,
        '"/home/you/.local/state/change-watch/teams-sharepoint-bridge-agent/submitted.json"':
            hub / ".copilot-jobs/submitted.json",
        '"/home/you/.local/state/change-watch/teams-sharepoint-bridge-agent/invalid.jsonl"':
            hub / ".copilot-jobs/invalid.jsonl",
        '"/home/you/.config/change-watch/teams-sharepoint-bridge-agent/change-watch.yaml"': config,
        '"C:/work/hub/.copilot-jobs/targets.json"': hub / ".copilot-jobs/targets.json",
        '"C:/work/hub"': hub,
        '"C:/work/artifacts"': artifacts,
        **{f'"C:/Users/you/Example Org/Muse/{name}"': sync / name for name in SYNC_DIRS},
        "command: python": python,
        'command: "/home/you/.local/bin/change-watch"': change_watch,
    }

    if bridge is not None:
        replacements['"teams_bridge"'] = bridge

    def replace(match: re.Match) -> str:
        key = match[0]
        if key.startswith("command:"):
            if key != "command: python" and change_watch.suffix.lower() == ".pyz":
                python_arg = json.dumps(python.as_posix(), ensure_ascii=False)
                pyz = json.dumps(change_watch.as_posix(), ensure_ascii=False)
                return f"command: {python_arg}\n      args:\n        - {pyz}"
            return "command: " + json.dumps(replacements[key].as_posix(), ensure_ascii=False)
        return json.dumps(replacements[key].as_posix(), ensure_ascii=False)

    if change_watch.suffix.lower() == ".pyz":
        replacements['command: "/home/you/.local/bin/change-watch"\n      args:'] = change_watch
    pattern = "|".join(re.escape(key) for key in sorted(replacements, key=len, reverse=True))
    return re.sub(pattern, replace, template)


def render_harvest_dag(hub: Path, goalie: Path, python: Path) -> str:
    template = (HERE / "dags/goalie-harvest.example.yaml").read_text(encoding="utf-8")
    template = template[template.index("description:"):]
    replacements = {
        '"目標「見積り」の発見候補を拾う"': '"ハブの発見候補を拾う"',
        '"C:/work/goals/estimate"': json.dumps(hub.as_posix(), ensure_ascii=False),
        '"C:/tools/goalie/goalie.py"': json.dumps(goalie.as_posix(), ensure_ascii=False),
        "command: python": "command: " + json.dumps(python.as_posix(), ensure_ascii=False),
    }
    pattern = "|".join(map(re.escape, replacements))
    return re.sub(pattern, lambda match: replacements[match[0]], template)


def discipline_hooks(python: Path, hook: Path, state: Path) -> dict:
    """Copilot アプリのプラグインに置く hooks.json（作法フック）。"""
    hooks = {}
    for event, entry in DISCIPLINE_EVENTS.items():
        args = f'"{hook}" {entry} --client copilot --state "{state}"'
        hooks[event] = [{"type": "command", "bash": f'"{python}" {args}',
                         "powershell": f'& "{python}" {args}', "timeoutSec": 5}]
    return {"version": 1, "hooks": hooks}


def discipline_files(python: Path, hook: Path, state: Path) -> dict[Path, str]:
    """Copilot アプリのマーケットプレイスに置く作法フックのプラグイン一式。"""
    marketplace = state / "plugin-marketplace"
    plugin = marketplace / "plugins" / DISCIPLINE_PLUGIN
    return {
        plugin / "hooks.json": json_text(discipline_hooks(python, hook, state)),
        plugin / "plugin.json": json_text({
            "name": DISCIPLINE_PLUGIN, "version": "1.0.0", "hooks": "hooks.json",
            "description": "ナレッジとステートマシンの作法を確かめるフック"}),
        marketplace / ".github/plugin/marketplace.json": json_text({
            "name": "hookpack", "owner": {"name": "hookpack"},
            "plugins": [{"name": DISCIPLINE_PLUGIN, "source": f"./plugins/{DISCIPLINE_PLUGIN}", "strict": False}]}),
    }


def discipline_install_dir(root: Path, goalie_path: Path, install_goalie: bool) -> Path:
    # goalie を既存パスで使うときはルート配下を作らず、goalie の隣に置く。
    # リポジトリの tools/goalie を指すなら、隣の tools/hookpack をそのまま使う。
    if install_goalie:
        return root / "tools/hookpack"
    sibling = goalie_path.parent.parent / "hookpack"
    if all((sibling / relative).is_file() for relative in HOOKPACK_FILES):
        return sibling
    return goalie_path.parent / "hookpack"


def discipline_profile(agent_home: Path) -> dict:
    return {"packs": {"discipline": {"enabled": True, "mode": "quiet"}}, "env": {"agent_home": str(agent_home)}}


def machine_store(routing: dict, default: Path) -> Path:
    if not isinstance(routing, dict):
        raise ValueError("auto_routing はオブジェクトにしてください")
    store = routing.get("statemachines", str(default))
    if not isinstance(store, str) or "\x00" in store or not Path(store).is_absolute():
        raise ValueError("auto_routing.statemachines は絶対パスにしてください")
    return Path(store)


class Wizard:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.read_only = args.check or args.dry_run
        self.interactive = not (self.read_only or args.yes)
        self.lines: list[str] = []
        self.failed = False
        self.windows = os.name == "nt"
        self.python = Path(sys.executable).absolute()
        home = os.environ.get("GOALIE_SETUP_HOME")
        self.home = Path(home).absolute() if home else Path.home()
        self.settings = {}

    def select_folders(self) -> None:
        default = recommended_root(self.windows)
        platform = "Windows" if self.windows else "Linux" if sys.platform.startswith("linux") else sys.platform
        self.note(f"OS {platform}。推奨ルート {default.as_posix()}。")
        launcher = "change-watch.pyz" if self.windows else "change-watch"
        self.note(f"推奨インストール先 tools/change-watch/{launcher} と tools/goalie/goalie.py（ルート配下）。")
        if self.windows:
            self.note(f"change-watch.pyz は Python の絶対パス {self.python.as_posix()} で起動します。")
            self.note("OneDrive の同期フォルダを指定し、同期するユーザーのログインセッションで Dagu を実行します。")
        else:
            self.note("change-watch は実行ファイルを直接起動し、設定には POSIX 形式のパスを使います。")
        self.note("Windows 実機では未検証です。")
        if self.args.hub is not None:
            self.set_hub(path_for(self.args.hub))
        self.root = self.ask_path("ルートフォルダ", self.args.root_dir, default, "root_dir")
        if self.args.hub is None:
            self.set_hub(self.ask_path("ハブフォルダ", None, self.root / "hub"))
        self.note(f"ルートフォルダ {self.root.as_posix()}。")
        self.note_external("ハブ", self.hub)

    def note_external(self, label: str, path: Path) -> None:
        if not path.resolve().is_relative_to(self.root.resolve()):
            self.note(f"{label} はルート外です ({path.as_posix()})。")

    def set_hub(self, hub: Path) -> None:
        self.hub = hub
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
        # 書き出した生成物の指紋。drift が「手編集」と「生成元の更新」を見分けるのに使う。
        self.generated = self.state.get("generated")
        if not isinstance(self.generated, dict):
            self.generated = {}

    def ask(self, label: str, default: str) -> str:
        if not self.interactive or sys.stdin is None:
            return default
        if not sys.stdin.isatty():
            return sys.stdin.readline().strip() or default
        return input(f"{label} [{default or '未指定'}] ").strip() or default

    def ask_path(self, label: str, explicit, default: Path | None, key: str = "") -> Path | None:
        if explicit is not None:
            return path_for(explicit)
        saved = self.settings.get(key) if key else None
        value = self.ask(label, saved if isinstance(saved, str) and saved else str(default or ""))
        return path_for(value) if value else None

    def note(self, message: str) -> None:
        print(message)
        self.lines.append(f"  - {message}")

    def show_steps(self, label: str, steps) -> None:
        """人の手作業の手順を番号付きで画面とレポートに出す。"""
        for number, text in enumerate(steps, 1):
            self.note(f"{label} {number}. {text}")

    def waits_for_human(self) -> bool:
        return self.interactive and sys.stdin is not None and sys.stdin.isatty()

    def wait_for_human(self, title: str, steps=(), label: str | None = None) -> bool:
        """人の手作業の手順を番号付きで示し、対話モードの端末では終わるまで待つ。

        手順を先に show_steps で出しておき、生成物を書き出した後に steps なしで呼んで待つこともできる。
        戻り値は「終えた」と答えたかどうか。--yes・--check・--dry-run と、標準入力が端末でない
        場合は手順を示すだけで待たない。ステップの状態は呼び出し側がこれまでどおり決める。
        """
        self.show_steps(label or title, steps)
        if not self.waits_for_human():
            return False
        while True:
            try:
                answer = input(f"{title}: 終わったら Enter、後でやる場合は s と Enter でスキップ > ").strip().lower()
            except EOFError:
                print()
                answer = "s"
            if answer in ("s", "skip"):
                self.note(f"{title}はスキップしました。上の手順を後で行います。")
                return False
            if not answer:
                self.note(f"{title}を終えました。")
                return True
            print("Enter または s を入力してください（Enter: 完了、s: スキップ）。")

    def save_state(self) -> None:
        self.runner.write_export_json(self.state_path, {
            "settings": self.settings, "completed": self.completed, "generated": self.generated,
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
            [str(self.python), "-B", str(self.goalie_path), *arguments],
            capture_output=True, encoding="utf-8", errors="replace",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        if result.returncode:
            detail = result.stderr.strip() or result.stdout.strip()
            raise ValueError(f"goalie {' '.join(arguments[:2])} が終了コード {result.returncode} で失敗しました ({detail})")
        return result.stdout

    def prerequisites(self) -> str:
        self.note(f"Python {sys.version.split()[0]} ({sys.executable})")
        modules = tuple(HERE / name for name in GOALIE_MODULES)
        missing = [path for path in modules if not path.is_file()]
        for path in modules:
            self.note(f"{path} ({'なし' if path in missing else 'あり'})")
        yaml = importlib.util.find_spec("yaml") is not None
        dagu = shutil.which("dagu")
        self.note("PyYAML あり" if yaml else "PyYAML が必要な場合は python -m pip install pyyaml を実行します。")
        if dagu:
            self.note(f"Dagu {dagu}")
        else:
            self.note("Dagu が見つかりません。")
            if self.wait_for_human("Dagu の入手", (
                "公式の配布元 https://github.com/dagu-org/dagu/releases から OS 用のバイナリを入手します。",
                "PATH に追加し、新しい端末で dagu version を確認します。",
            )):
                dagu = shutil.which("dagu")
                self.note(f"Dagu {dagu}" if dagu else "この端末からはまだ Dagu が見つかりません。PATH を反映した端末でウィザードを再実行します。")
        if missing or sys.version_info < (3, 9):
            self.failed = True
        return "済" if yaml and dagu and not self.failed else "要確認"

    def hub_setup(self) -> str:
        if not self.read_only:
            self.settings["root_dir"] = str(self.root)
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

    def engine_setup(self) -> str:
        path = self.box / "targets.json"
        self.note(f"{path} の engine_switch を設定します。新規追加時は force_copilot: true にします。")
        self.note("優先順は宛先の stage_engines、engine_switch.stage_engines、宛先の engine、Copilot です。force_copilot: true で全工程を Copilot に固定します。")
        self.note("Kiro CLI の判断工程は route_ambiguous、statemachine_design、proposal_evaluation、investigation です。")
        self.note("Kiro を使う場合は実行ユーザーで CLI と /usage を確認し、force_copilot を false にして対象工程を kiro に設定します。engine_switch.kiro に daily_credit_limit、remaining_credit_threshold、max_credits_per_run を設定します。timeout_sec の既定値は 180 秒です。")
        self.note("必要な要約やログ抜粋を確認し、goalie job run に --stage と --stage-approved を指定します。route_ambiguous は --to auto と組み合わせます。goalie job next が承認・入力・予算を確認してから Kiro を起動します。")
        self.note("予算不足・残量取得失敗・実行失敗時は同じ依頼を待ち行列に戻し、Copilot に引き継ぎます。UTC 日次の使用量は kiro-credits.json に記録されます。")
        self.note(f"設定例は {HERE / 'README.md'} の「判断工程の実行先を切り替える」を参照してください。実機のクレジット計測と通し動作は未検証です。")

        def missing_settings(data):
            config = data.get("engine_switch", {})
            if (not isinstance(config, dict)
                    or type(config.get("force_copilot", False)) is not bool
                    or not isinstance(config.get("stage_engines", {}), dict)):
                raise ValueError("targets.json の engine_switch、force_copilot、stage_engines の型を確認してください")
            defaults = {"force_copilot": "engine_switch" not in data, "stage_engines": {}}
            return {key: value for key, value in defaults.items() if key not in config}

        def configure():
            if path.is_symlink():
                raise ValueError(f"targets.json は通常のファイルにしてください ({path})")
            with self.runner.result_export_lock(self.box / self.runner.TARGETS_LOCK, blocking=True):
                data = read_object(path)
                missing = missing_settings(data)
                if missing:
                    data.setdefault("engine_switch", {}).update(missing)
                    self.runner.save_targets(self.box, data)

        data = read_object(path, {})
        ready = not missing_settings(data)
        if "engine_switch" in data:
            config = data["engine_switch"]
            self.note(f"現在の force_copilot は {json.dumps(config.get('force_copilot', False))}、ハブの工程指定は {json.dumps(config.get('stage_engines', {}), ensure_ascii=False)} です。")
        return self.configured("engine_switch", str(path), ready, configure)

    def information_intake(self) -> str:
        intake = self.root / "info-intake"
        store = self.root / "info-store"
        sources = ("teams", "mail", "jira", "manual")
        self.note(f"情報インテーク（設計段階）の生データ置き場 {intake} と正規化データ置き場 {store} に {', '.join(sources)} を用意します。")
        self.note("Teams・メールは Power Automate → SharePoint 同期、Jira はローカル取得、手動投入は manual/ を使う設計です。依頼受付の inbox/ とは別経路です。")
        self.note("設計上は、取り込み・正規化 → harvest の事実検出 → Copilot の候補作成 → goalie の検証 → proposals の順です。インテーク用アダプタと候補作成は未実装で、生成する change-watch 設定や DAG には含まれません。")
        self.note(f"詳細は {REPO / 'docs/plans/2026-12-09-information-intake-discovery-design.md'} を参照してください。")
        folders = [base / source for base in (intake, store) for source in sources]

        def create():
            for folder in folders:
                folder.mkdir(parents=True, exist_ok=True)

        return self.configured("information_intake", str(intake), all(p.is_dir() for p in folders), create)

    @property
    def statemachines(self) -> Path:
        return (self.routine_folder or self.root / "routines") / ".statemachine"

    def routes(self) -> str:
        file = self.box / "targets.json"
        config = read_object(file, {}).get("auto_routing", {})
        if not isinstance(config, dict):
            raise ValueError("auto_routing はオブジェクトにしてください")
        existing = config.get("roots")
        saved = self.settings.get("roots")
        roots = existing if isinstance(existing, list) else saved
        if not isinstance(roots, list) or not all(isinstance(value, str) for value in roots):
            roots = [str(self.root)]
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
        for root in dict.fromkeys([*requested, *self.roots]):
            self.note_external("探索ルート", Path(root))
        if self.roots != requested:
            self.note("既存の auto_routing.roots を使います。変更する場合は targets.json を編集してください。")
        self.note(f"探索ルート {', '.join(self.roots) or 'なし'}。自動振り先のモード {config.get('mode', 'result')}。")
        store = machine_store(config, self.statemachines)
        self.note(f"共通のステートマシン定義フォルダ {store}。")
        self.note(f"Copilot は共通フォルダの親 {store.parent} でフォルダセッションを開き、作業対象を絶対パスで入力に渡します。")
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
                routing.setdefault("statemachines", str(self.statemachines))
                self.runner.route_sync.settings(data)
                machine_store(routing, self.statemachines).mkdir(parents=True, exist_ok=True)
                if routing != previous:
                    self.runner.save_targets(self.box, data)
            self.route_sync()
            index = read_object(self.box / "routing-index.json")
            self.note(f"索引に振り先 {len(index['targets'])} 件、ステートマシン {len(index['machines'])} 件を登録しました。")
            if not self.roots:
                self.note("探索ルートが空です。targets.json の auto_routing.roots を設定してください。")
                return "未設定"

        index = self.box / "routing-index.json"
        ready = ({"roots", "mode", "statemachines"} <= config.keys()
                 and store.is_dir() and index.is_file())
        return self.configured("roots", self.roots, ready, sync)

    def route_sync(self) -> None:
        self.goalie("job", "route-sync", "--dir", str(self.hub))

    def select_tool(self, label: str, explicit: str | None, default: Path, key: str) -> tuple[Path, bool]:
        if explicit is not None:
            return path_for(explicit), False
        saved = self.settings.get(key)
        saved_path = path_for(saved) if isinstance(saved, str) and saved else default
        mode = self.settings.get(f"{key}_mode")
        # ルートを変更した場合も、インストール先は選択したルートにそろえる。
        if mode == "install":
            saved_path = default
        install = saved_path == default and mode != "existing"
        choice = self.ask(f"{label} (1: インストール / 2: 既存パス)", "1" if install else "2")
        if choice == "1":
            return default, True
        if choice == "2":
            return self.ask_path(f"既存の {label} のパス", None, saved_path), False
        raise ValueError(f"{label} は 1 または 2 を指定してください。")

    def select_tools(self) -> None:
        launcher = "change-watch.pyz" if self.windows else "change-watch"
        self.change_watch, self.install_watch = self.select_tool(
            "change-watch", self.args.change_watch_path, self.root / "tools/change-watch" / launcher,
            "change_watch_path",
        )
        self.goalie_path, self.install_goalie = self.select_tool(
            "goalie", self.args.goalie_path, self.root / "tools/goalie/goalie.py", "goalie_path",
        )
        if self.goalie_path.is_dir():
            self.goalie_path /= "goalie.py"
        self.note(f"change-watch {self.change_watch.as_posix()}。")
        self.note(f"goalie {self.goalie_path.as_posix()}。")
        self.note_external("change-watch", self.change_watch)
        self.note_external("goalie", self.goalie_path)

    def goalie_setup(self) -> str:
        directory = self.goalie_path.parent
        modules = [directory / name for name in GOALIE_MODULES if name != "goalie.py"]
        modules.insert(0, self.goalie_path)
        missing = [path for path in modules if not path.is_file()]
        if missing and not self.install_goalie:
            raise ValueError(f"goalie のモジュールが見つかりません ({', '.join(map(str, missing))})")
        for module in modules:
            if module.is_file():
                self.note(f"既存のモジュールを再利用します ({module})。")
            elif self.read_only:
                self.note(f"モジュールをコピーします ({module})。")
            else:
                directory.mkdir(parents=True, exist_ok=True)
                copied = copy_missing(HERE / module.name, module)
                self.note(f"{'モジュールをコピーしました' if copied else '既存のモジュールを再利用します'} ({module})。")
        if self.read_only:
            return ("実行予定" if self.args.dry_run else "未設定") if missing else "済"
        sys.path.insert(0, str(directory))
        previous = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        try:
            import runner
        except ImportError as error:
            raise ValueError(f"goalie の runner を読み込めません ({directory}: {error})") from error
        finally:
            sys.dont_write_bytecode = previous
            sys.path.pop(0)
        self.runner = runner
        return "済"

    def change_watch_setup(self) -> str:
        path = self.change_watch

        def install_or_reuse():
            if path.is_file():
                self.note(f"既存の change-watch を再利用します ({path})。")
                return "済"
            if path.is_symlink() or path.exists() or not self.install_watch:
                raise ValueError(f"change-watch のファイルを確認してください ({path})")
            if self.windows:
                wrapper = path.with_suffix(".cmd")
                if wrapper.exists() or wrapper.is_symlink():
                    raise ValueError(f"既存のランチャーを保持しました。change-watch.pyz の場所を指定してください ({wrapper})")
            require_sources(
                "change-watch のインストーラー", (CHANGE_WATCH / "install.py",),
                "tools/change-watch も含めて取得するか、インストール済みの change-watch があれば"
                " --change-watch-path でその場所を指定してください。",
            )
            if self.read_only:
                self.note(f"change-watch をインストールします ({path})。")
                return "実行予定" if self.args.dry_run else "未設定"
            result = subprocess.run(
                [str(self.python), "-B", str(CHANGE_WATCH / "install.py"),
                 "install", "--dir", str(path.parent), "--no-dags"],
                capture_output=True, encoding="utf-8", errors="replace",
                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            )
            if result.returncode or not path.is_file():
                raise ValueError(f"change-watch のインストールに失敗しました ({result.stderr.strip() or result.stdout.strip()})")
            self.note(f"change-watch をインストールしました ({path})。")
            return "済"

        if self.read_only or not self.install_watch:
            return install_or_reuse()
        with self.runner.result_export_lock(path.parent / ".setup.lock", blocking=True):
            return install_or_reuse()

    def sync_setup(self) -> str:
        self.sync = self.ask_path("SharePoint の同期フォルダ（任意）", self.args.sync_dir, None, "sync")
        self.sync_path = self.sync or self.root / "sync"
        self.note_external("SharePoint の同期フォルダ", self.sync_path)
        if self.sync is None:
            self.note(f"仮の同期先 {self.sync_path} を使います。実際の同期先を --sync-dir で指定してから DAG を登録します。")
        folders = [self.sync_path / name for name in SYNC_DIRS]
        self.note(f"{self.sync_path} に {', '.join(SYNC_DIRS)} を用意します。")
        # 同期の登録より先にフォルダを作ると OneDrive の同期先と食い違うため、作る前に待つ。
        self.wait_for_human("同期フォルダの用意", (
            "SharePoint サイトでドキュメント ライブラリを作り、ライブラリの「同期」から OneDrive に登録します。",
            "同期する Windows ユーザーは、エクスプローラーで同期フォルダの「このデバイス上で常に保持する」を選びます。",
        ), label="同期フォルダ")
        if self.waits_for_human() and self.sync is not None and not self.sync.is_dir():
            self.note(f"同期フォルダを確認できません ({self.sync_path})。OneDrive で同期してから、"
                      "同じ同期先を --sync-dir で指定して再実行し、その後で DAG を登録します。")
            self.sync = None
            return "手動"

        def create():
            for folder in folders:
                folder.mkdir(parents=True, exist_ok=True)

        key = "sync" if self.sync is not None else "sync_placeholder"
        status = self.configured(key, str(self.sync_path), all(p.is_dir() for p in folders), create)
        return status if self.sync is not None else "手動"

    def artifact_setup(self) -> str:
        self.artifacts = self.ask_path(
            "成果物フォルダ", self.args.artifact_dir, self.root / "artifacts", "artifacts",
        )
        self.note_external("成果物フォルダ", self.artifacts)
        self.note(f"成果物フォルダ {self.artifacts} を用意します。")
        return self.configured("artifacts", str(self.artifacts), self.artifacts.is_dir(),
                               lambda: self.artifacts.mkdir(parents=True, exist_ok=True))

    def generated_file(self, path: Path, content: str, record: bool = True) -> str:
        if self.read_only:
            if generated_matches(path, content):
                return "済"
            if path.exists() or path.is_symlink():
                self.note(f"既存の {path} と差分があります。{path.name}.new などに保存します。")
            return "実行予定" if self.args.dry_run else "未設定"
        actual = write_generated(path, content)
        if record and actual == path:
            self.generated[str(path)] = content_digest(content)
        if actual != path:
            self.note(f"既存の {path} を保持し、差分のある生成物を {actual} に保存しました。")
            return "差分確認"
        return "済"

    def watch_config_setup(self) -> str:
        directory = self.root / "change-watch"
        self.config = directory / "change-watch.yaml"
        self.bridge = directory / BRIDGE.name
        state = directory / "state"
        self.note(f"change-watch 設定 {self.config}、状態 {state}、プラグイン {self.bridge}。")
        if not self.bridge.is_file():
            require_sources(
                "change-watch のプラグイン（Teams 依頼の受付）", (BRIDGE,),
                f"tools/change-watch も含めて取得するか、同じファイルを {self.bridge.as_posix()} に置いてから再実行してください。",
            )
        if not self.read_only:
            state.mkdir(parents=True, exist_ok=True)
            copied = not self.bridge.is_file() and copy_missing(BRIDGE, self.bridge)
            self.note(f"{'プラグインをコピーしました' if copied else '既存のプラグインを再利用します'} ({self.bridge})。")
        status = self.generated_file(self.config, render_change_watch(self.sync_path, state))
        if self.read_only and status == "済" and not (state.is_dir() and self.bridge.is_file()):
            return "実行予定" if self.args.dry_run else "未設定"
        return status

    def dag_setup(self) -> str:
        directory = self.ask_path("Dagu YAML の配置先ディレクトリ", self.args.dagu_dir, self.root / "dagu", "dagu")
        self.note_external("Dagu YAML の配置先", directory)
        dag = directory / "agent-cycle.yaml"
        self.note(f"Dagu YAML {dag}。")
        self.note("detect-stuck が毎分、同じ状態に1時間以上残った依頼の通知 JSON を同期 outbox に書き出します。")
        self.note("既存環境の更新時は goalie.py、runner.py、personal_ops.py を同じ版にそろえてから DAG の変更を反映します。")
        contents = {
            dag: render_dag(
                self.hub, self.sync_path, self.artifacts, self.config, self.change_watch,
                self.goalie_path, self.python, self.bridge,
            ),
        }
        if supports_proposal_sync(self.hub):
            self.note("依頼受付とは独立して goalie proposals export が承認待ち提案を outbox に書き出し、goalie proposals import-decisions が proposal-inbox の採否を取り込みます。取り込み済み JSON は再実行時にスキップされます。")
            if is_workspace(self.hub):
                self.note("承認済み提案は取り込み後の goalie cycle が仕事に登録します。定型業務の作成・改善提案は discovery.routine_dir の業務係に渡ります。")
            else:
                self.note("目標形式のハブで承認済み提案を処理するには目標側の巡回を設定します。goalie cycle はワークスペース用です。")
            harvest = directory / "goalie-harvest.yaml"
            self.note(f"Dagu YAML {harvest}（毎朝 8 時）。")
            contents[harvest] = render_harvest_dag(self.hub, self.goalie_path, self.python)
        else:
            self.note("ハブがワークスペースまたは目標の場合に goalie-harvest.yaml を生成します。")
            self.note("提案同期と harvest を使うには、ハブをワークスペース化してウィザードを再実行します。")
        self.show_steps("Dagu", (
            f"同期フォルダと設定を確認してから、生成した YAML（{'、'.join(path.name for path in contents)}）を Dagu の DAG ディレクトリへ登録します。",
            "Dagu の実行アカウントから Python と同期先へアクセスできることを確認します。",
        ))
        submitted = self.box / "submitted.json"

        def create():
            directory.mkdir(parents=True, exist_ok=True)
            statuses = [self.generated_file(path, content) for path, content in contents.items()]
            create_file(submitted, "{}\n")
            return "差分確認" if "差分確認" in statuses else "済"

        matches = all(generated_matches(path, content) for path, content in contents.items())
        if self.read_only and not matches:
            for path, content in contents.items():
                self.generated_file(path, content)
            status = "実行予定" if self.args.dry_run else "未設定"
        else:
            status = self.configured("dagu", str(directory), matches and submitted.is_file(), create)
        # 登録する YAML を書き出してから待つ。
        self.wait_for_human("Dagu への登録")
        return status

    def copilot(self) -> str:
        stay = self.args.stay if self.args.stay is not None else self.settings.get("copilot_stay", 50)
        if type(stay) is not int or stay < 0:
            raise ValueError("Copilot プロンプトの待機時間が不正です")
        prompt = self.hub / "copilot-automation-prompt.txt"
        self.note(f"1 回の起動で待ち行列を連続処理します。異なる宛先は並列、同じ宛先は順番に実行し、次の依頼や宛先が空くのを起動から最大 {stay} 分まで待ちます。")
        self.show_steps("Copilot", (
            f"アプリでハブフォルダ {self.hub.as_posix()} をプロジェクトとして開きます。",
            f"自動実行を 1 つ作って最短の 1 時間間隔に設定し、{prompt.as_posix()} の内容をプロンプトに貼り付けます。",
            f"探索ルート {', '.join(self.roots)} 配下の宛先フォルダは、Git 管理外も含めてそれぞれ一度プロジェクトとして開きます。",
            f"プロンプトを作り直す場合は {self.python.as_posix()} -B {self.goalie_path.as_posix()} job prompt --dir {self.hub.as_posix()} --stay {stay} を実行し、出力で自動実行のプロンプトを置き換えます。",
        ))

        content = (self.goalie("job", "prompt", "--dir", str(self.hub), "--stay", str(stay))
                   if self.goalie_path.is_file() else None)

        def create():
            status = self.generated_file(
                prompt, content or self.goalie("job", "prompt", "--dir", str(self.hub), "--stay", str(stay)))
            self.settings["copilot_stay"] = stay
            return status

        ready = content is not None and generated_matches(prompt, content)
        status = self.configured("copilot", str(prompt), ready, create)
        # 貼り付けるプロンプトを書き出してから待つ。
        self.wait_for_human("Copilot アプリの自動実行")
        return status

    def power_automate(self) -> str:
        inbox, proposals, outbox = (self.sync_path / name for name in SYNC_DIRS)
        self.note("SharePoint のドキュメント ライブラリで次のフォルダを同期します。")
        for name, folder in zip(SYNC_DIRS, (inbox, proposals, outbox)):
            self.note(f"SharePoint `{name}/` → ローカル `{folder.as_posix()}`。")
        self.show_steps("往路", (
            "Teams のチャンネル新規投稿をトリガーにし、並列度を 1 にします。",
            "親投稿を対象とし、チーム・チャンネル・投稿者 ID を許可リストと照合します。本文の HTML をプレーンテキストにし、承認を使う場合は承認済みの依頼だけを進めます。",
            f"投稿から一意で再現可能な request_id を作り、同名が無ければ SharePoint `inbox/<request_id>.json`（ローカル `{inbox.as_posix()}`）に UTF-8 で作成します。",
            "JSON に request_id、team_id、channel_id、message_id、author、posted_at（タイムゾーン付き）、text、任意の target を入れます。",
        ))
        if supports_proposal_sync(self.hub):
            self.show_steps("提案採否", (
                f"SharePoint `outbox/*.proposal.json`（ローカル `{outbox.as_posix()}`）のファイル作成をトリガーにし、並列度を 1 にします。type が goalie-proposal、version が数値の 1 であることを確認し、proposal_id と proposal_hash を取得します。",
                "許可リストのチーム・チャンネルに題名と理由を表示するカードを投稿し、採否と理由を受け取ります。応答者 ID を許可リストと照合します。",
                f"採否用 JSON を proposal-inbox に保存します。ファイル名は `<decision_id>.decision.json`、ローカル同期先は `{proposals.as_posix()}` です。書き込み権限はフローの実行主体に絞ります。",
                "JSON に type（goalie-proposal-decision）、version（数値の 1）、一意な decision_id、元の proposal_id と proposal_hash、decision（approve / reject）、空白以外の理由 reason、decided_by、decided_at（タイムゾーン付き）を入れます。",
            ))
        else:
            self.note("提案採否のフローを使うには、ハブをワークスペース化してウィザードを再実行します。")
        self.show_steps("復路", (
            f"SharePoint `outbox/<request_id>.result.json`（ローカル `{outbox.as_posix()}`）のファイル作成をトリガーにし、並列度を 1 にします。",
            "JSON の request_id、job_id、status、report、exported_at、任意の artifacts（name、path）を解析し、ファイル名と request_id を照合します。",
            f"SharePoint `inbox/<request_id>.json`（ローカル `{inbox.as_posix()}`）の request_id を照合し、元のチーム・チャンネル・投稿者を許可リストで確認します。",
            "SharePoint リストで一意な request_id の処理枠を作成します。元の team_id、channel_id、message_id を使って Teams に返信し、状態・報告と outbox の成果物リンクを添えます。成功後に sent と返信 ID を保存します。",
        ))
        self.note("運用通知は outbox/*.stuck.json の新規作成をトリガーに、type が goalie-queue-stuck、version が 1 の通知を処理します。notification_id で重複を抑え、許可した運用チャンネルへ状態・滞留時間・原因候補を投稿します。")
        # フローは人が作るので、完了を申告されてもステップの状態は「手動」のまま。
        self.wait_for_human("Power Automate のフロー作成")
        return "手動"

    def skill_directory(self, path: Path) -> bool:
        ready = check_skill_directory(path)
        if not ready and not self.read_only:
            path.mkdir(parents=True, exist_ok=True)
            check_skill_directory(path)
        return ready

    def copy_skill(self, source: Path, destination: Path) -> bool:
        ready = self.skill_directory(destination)
        for item in sorted(source.iterdir()):
            if item.name == "__pycache__" or item.is_symlink():
                continue
            target = destination / item.name
            if item.is_dir():
                present = self.copy_skill(item, target)
            else:
                present = path_stat(target) is not None
                if not present and not self.read_only:
                    copy_missing(item, target)
            ready = present and ready
        return ready

    def select_obsidian_vault(self) -> Path | None:
        if self.args.no_obsidian:
            self.note("Obsidian の自動検出は無効です。")
            return None
        if self.args.obsidian_vault is not None:
            vault = path_for(self.args.obsidian_vault)
            if not vault.is_dir():
                raise ValueError(f"指定された Obsidian vault が見つかりません ({vault})")
            return vault
        vaults = detect_obsidian_vaults(obsidian_settings_path(self.home))
        if not vaults:
            self.note("Obsidian vault が見つかりませんでした。未設定のスキルにはフォルダストアを使います。")
            self.note("後から --obsidian-vault PATH を指定して再実行すると vault の設定を追加できます。"
                      "既存の backend=folder は保持するため、切り替える場合は対象スキルの backend 設定を見直してください。")
            return None
        default = next((index for index, (_, opened) in enumerate(vaults, 1) if opened), 1)
        for index, (vault, opened) in enumerate(vaults, 1):
            self.note(f"検出した Obsidian vault {index}. {vault}{'（開いている）' if opened else ''}")
        if not self.interactive or sys.stdin is None or not sys.stdin.isatty():
            if not self.read_only and not self.args.yes:
                self.note("標準入力が端末ではないため、自動検出した Obsidian vault への接続を見送ります。")
                self.note("--yes または --obsidian-vault PATH を指定して再実行すると vault の接続設定を追加できます。"
                          "既存の backend=folder は保持するため、切り替える場合は対象スキルの backend 設定を見直してください。")
                return None
            return vaults[default - 1][0]
        self.note("0. 使わない（フォルダストア）")
        choices = {str(index): vault for index, (vault, _) in enumerate(vaults, 1)}
        choices["0"] = None
        while True:
            choice = self.ask("Obsidian の接続先を番号で選んでください", str(default))
            if choice in choices:
                return choices[choice]
            self.note("表示された選択肢の番号を入力してください。")

    def skill_registry_update(self, path: Path, defaults: dict) -> tuple[dict, bool]:
        info = path_stat(path)
        if info is not None and not stat.S_ISREG(info.st_mode):
            raise ValueError("通常のファイルが必要です")
        data = read_object(path, {})
        configs = data.setdefault("skill_configs", {})
        if not isinstance(configs, dict):
            raise ValueError("skill_configs はオブジェクトにしてください")
        changed = False
        for name, default in defaults.items():
            config = configs.setdefault(name, {})
            if not isinstance(config, dict):
                raise ValueError(f"skill_configs.{name} はオブジェクトにしてください")
            if (name == "wiki-use" and config.get("wiki_root")
                    and "backend" not in config and "store_root" not in config):
                continue  # 既存 Wiki の移行は wiki_migrate.py で行う。
            missing = {key: value for key, value in default.items() if key not in config}
            if name == "obsidian-use" and "vault_name" in missing:
                vault = config.get("vault", default["vault"])
                if isinstance(vault, str) and vault.strip():
                    missing["vault_name"] = path_for(vault).name
            if name in ("ltm-use", "wiki-use"):
                if "backend" not in config and "store_root" in config:
                    missing["backend"] = "folder"
                if config.get("backend", missing.get("backend")) == "obsidian":
                    missing.pop("store_root", None)
            if missing:
                config.update(missing)
                changed = True
        return data, changed

    def configure_skill_registry(self, path: Path, defaults: dict, preview: bool) -> str:
        lock = path.with_name(path.name + ".lock")
        if not preview and lock.is_symlink():
            raise ValueError(f"ロックファイルにシンボリックリンクは使えません ({lock})")
        guard = nullcontext() if preview else self.runner.result_export_lock(lock, blocking=True)
        with guard:
            try:
                data, changed = self.skill_registry_update(path, defaults)
            except (OSError, ValueError, RecursionError) as error:
                self.note(f"{path} を読み込めないため保持します ({error})。")
                return "要確認"
            ready = True
            if "obsidian-use" in defaults:
                configs = data["skill_configs"]
                obsidian = configs["obsidian-use"]
                if not all(isinstance(obsidian[key], str) and obsidian[key].strip()
                           for key in ("vault", "wiki_dir")):
                    raise ValueError(f"{path} の obsidian-use.vault と wiki_dir を確認してください")
                vault = path_for(obsidian["vault"])
                if not vault.is_dir():
                    raise ValueError(f"{path} の Obsidian vault が見つかりません ({vault})")
                wiki = obsidian_wiki_path(vault, obsidian["wiki_dir"])
                self.note(f"{path} の Obsidian 接続先 {vault}、書き込み先フォルダ {wiki}。")
                folders = [wiki, *(wiki / name for name in WIKI_DIRS)]
                use_local_store = False
                for name in ("ltm-use", "wiki-use"):
                    config = configs[name]
                    if config.get("backend") == "folder":
                        self.note(f"{path} の {name} は既存のフォルダストア設定を保持します"
                                  f"（backend=folder、書き込み先フォルダ {config['store_root']}）。")
                        use_local_store |= config["store_root"] == defaults[name]["store_root"]
                if use_local_store:
                    folders.extend(Path(defaults["ltm-use"]["store_root"]) / name for name in WIKI_DIRS)
                for folder in folders:
                    present = check_skill_directory(folder) if preview else self.skill_directory(folder)
                    ready = present and ready
            if preview and (changed or not ready):
                return "未設定" if self.args.check else "実行予定"
            if changed:
                self.runner.write_export_json(path, data)
        return "済"

    def install_skills(self) -> str:
        source = REPO / ".github/skills"
        knowledge = self.root / "knowledge"
        vault = self.select_obsidian_vault()
        preview = self.read_only
        skills = PERSONAL_SKILLS
        defaults = {
            "persona-use": {"persona_home": str(knowledge / "persona")},
            "ltm-use": {"backend": "folder", "store_root": str(knowledge)},
            "wiki-use": {"backend": "folder", "store_root": str(knowledge)},
        }
        if vault is not None:
            wiki_dir = self.args.obsidian_wiki_dir
            wiki = obsidian_wiki_path(vault, wiki_dir)
            self.note(f"選んだ Obsidian 接続先{'（予定）' if preview else ''} {vault}。"
                      f"新規設定の書き込み先フォルダ {wiki}。")
            defaults["obsidian-use"] = {"vault": str(vault), "vault_name": vault.name, "wiki_dir": wiki_dir}
            for name in ("ltm-use", "wiki-use"):
                defaults[name]["backend"] = "obsidian"
            skills += ("obsidian-use",)
        else:
            self.note(f"フォルダストアの書き込み先フォルダ {knowledge.as_posix()}。")
            self.note(f"フォルダストアの既定索引は正本の外です。ltm-use は {knowledge.with_name('knowledge.ltm-index')}、知識ストア CLI は {knowledge.with_name('knowledge.knowledge-index')} を使います。")
        agents = (self.home / ".copilot", self.home / ".kiro")
        require_sources(
            "個人用スキルのコピー元", [source / name for name in skills],
            f"リポジトリの .github/skills（{', '.join(skills)}）も含めて取得してから再実行してください。",
        )
        persona = knowledge / "persona"
        self.note(f"persona の書き込み先フォルダ {persona}。")
        self.note("フォルダセッションは persona-use で本人の嗜好、ltm-use で再利用できる手順・判断、wiki-use で概念や外部知識を検索・記録します。")
        for agent in agents:
            self.note(f"{', '.join(skills)} → {(agent / 'skills').as_posix()}。")
            self.note(f"{agent / 'skill-registry.json'} にナレッジ設定の不足分を補います。")
        ready = self.skill_directory(knowledge)
        ready = self.skill_directory(persona) and ready
        if vault is None:
            for name in WIKI_DIRS:
                ready = self.skill_directory(knowledge / name) and ready
        registry_statuses = []
        for agent in agents:
            self.skill_directory(agent)
            skills_dir = agent / "skills"
            self.skill_directory(skills_dir)
            for name in skills:
                ready = self.copy_skill(source / name, skills_dir / name) and ready
            registry_statuses.append(self.configure_skill_registry(agent / "skill-registry.json", defaults, preview))
        if "要確認" in registry_statuses:
            return "要確認"
        if self.read_only and (not ready or any(status != "済" for status in registry_statuses)):
            return "実行予定" if self.args.dry_run else "未設定"
        return "済"

    def routine_policy(self, folder: Path) -> dict:
        index = read_object(self.box / "routing-index.json", {})
        skills = index.get("skills_dirs", [])
        if not isinstance(skills, list):
            raise ValueError("ルーティング索引の skills_dirs は配列にしてください")
        skills_dirs = {}
        for entry in skills:
            if (isinstance(entry, dict) and entry.get("has_statemachine_use") is True
                    and isinstance(entry.get("dir"), str)):
                directory = Path(entry["dir"])
                if directory.is_absolute() and directory.is_dir():
                    skills_dirs[directory] = None
        skills_dirs[self.home / ".copilot/skills"] = None
        routing = read_object(self.box / "targets.json", {}).get("auto_routing", {})
        store = machine_store(routing, folder / ".statemachine")
        policy = {
            "routines": {
                "skills_dirs": [str(path) for path in skills_dirs],
                "sources": [str(store)],
                "publish_to": str(store),
                "write_skills": [],
            },
            "discovery": {"enabled": False, "collectors": {}, "auto_execute": [], "routine_dir": str(folder)},
        }
        try:
            from goalie import git_remote_urls, git_url_host
        except ImportError:
            return policy
        hosts = list(dict.fromkeys(
            host for url in git_remote_urls(folder, "origin", push=True)
            if (host := git_url_host(url))))
        if hosts:
            policy["tools"] = {"git_push_hosts": hosts}
        return policy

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

    def select_routine_folder(self) -> Path | None:
        saved = self.settings.get("routines")
        if self.interactive and self.ask("業務係・Discovery を使いますか (y/n)", "y" if saved else "n").lower() not in ("y", "yes"):
            if self.settings.pop("routines", None) is not None:
                self.completed.pop("routines", None)
                self.save_state()
            return None
        if not self.interactive and not isinstance(saved, str):
            self.note("業務係を使う場合は対話モードでワークスペースを指定します。")
            return None
        return self.ask_path("業務係ワークスペース", None, self.root / "routines", "routines")

    def routines(self) -> str:
        folder = self.routine_folder
        if folder is None:
            return "任意"
        self.note_external("業務係ワークスペース", folder)
        policy = folder / "policy.json"
        meta = folder / ".goalie"
        self.note(f"業務係 {folder} に policy.json とワークスペースの雛形を用意します。")
        self.note(f"{GUIDE / 'README.md'} の「定型業務とステートマシン」「自律的な発見・提案と成果物」を参照し、write_skills、承認範囲、Discovery の収集元を人が決めます。")
        self.show_steps("業務係", (
            f"{policy.as_posix()} の routines.write_skills に、外部システムに書き込むスキル（試運転では動かさないもの）を決めて書きます（既定は空）。",
            f"{policy.as_posix()} の discovery.auto_execute に、自動承認してよい提案の範囲（readonly、small/local-write）を決めて書きます（既定は空で、すべて人の承認待ち）。",
            f"{policy.as_posix()} の discovery.collectors に Discovery の収集元を決めて書き、使う場合は discovery.enabled を true にします。",
        ))
        self.note("Discovery は文書の「見直し期限: YYYY-MM-DD」と「- 期限: YYYY-MM-DD ｜ リード: N日 ｜ 内容」の行を読み、期限が近いものと過ぎたものを候補にします。「- [ ] 期限: YYYY-MM-DD」のように書いた項目は [x] または [X] にすると対象から外れます。済んだ期限は取り消し線でも除外できます。")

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
        status = self.configured("routines", str(folder), ready, create)
        # 権限と承認範囲は書き出した policy.json を見ながら人が決める。
        self.wait_for_human("業務係・Discovery の権限と承認範囲の決定")
        return status

    @property
    def discipline_state(self) -> Path:
        if self.windows:
            return self.home / "AppData/Local/hookpack"
        return self.home / ".local/state/hookpack"

    @property
    def discipline_install(self) -> Path:
        return discipline_install_dir(self.root, self.goalie_path, self.install_goalie)

    def discipline(self) -> str:
        install = self.discipline_install
        hook = install / "runtime/hook_dispatch.py"
        state = self.discipline_state
        profile = state / "profile.json"
        marketplace = state / "plugin-marketplace"
        targets = self.box / "targets.json"
        self.note(f"作法フック（ナレッジの検索・記録とステートマシンの回し方を確かめる）を {install.as_posix()} に置きます。")
        self.note(f"状態フォルダ {state.as_posix()}（台帳・job 印・プロファイル）。{targets.as_posix()} の discipline.state_dir に記録します。")
        self.note("最初は quiet で動かし、止めずに台帳だけを残します。振った依頼の結果の末尾に「作業の記録」が付きます。")
        self.note(f"1 週間ほど結果の「作業の記録」を見てから、{profile.as_posix()} の packs.discipline.mode を active にすると、足りない完了報告を止めます。")
        self.show_steps("作法フック", (
            f"Copilot アプリで Customize → Plugins → 歯車 → マーケットプレイスの追加から {marketplace.as_posix()} を足します。",
            f"同じ画面で {DISCIPLINE_PLUGIN} を入れます。",
        ))
        self.note("Copilot アプリでの開始時の注入、goalie のフックとの並び、セッションの識別は実機では未検証です。Kiro CLI には未対応です。")
        missing = [relative for relative in HOOKPACK_FILES if not (install / relative).is_file()]
        if missing:
            require_sources(
                "作法フック（hookpack）のコピー元", [HOOKPACK / relative for relative in missing],
                f"tools/hookpack も含めて取得するか、同じファイルを {install.as_posix()} の同じ相対位置に置いてから再実行してください。",
            )
        files = discipline_files(self.python, hook, state)

        def state_dir_of(data: dict):
            config = data.get("discipline", {})
            if not isinstance(config, dict):
                raise ValueError("targets.json の discipline はオブジェクトにしてください")
            return config.get("state_dir")

        def create():
            for relative in missing:
                target = install / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                copy_missing(HOOKPACK / relative, target)
            state.mkdir(parents=True, exist_ok=True)
            if create_file(profile, json_text(discipline_profile(self.home / ".copilot"))):
                self.note(f"プロファイルを作りました ({profile})。")
            else:
                self.note(f"既存のプロファイルを使います ({profile})。")
            statuses = []
            for path, content in files.items():
                path.parent.mkdir(parents=True, exist_ok=True)
                statuses.append(self.generated_file(path, content))
            if targets.is_symlink():
                raise ValueError(f"targets.json は通常のファイルにしてください ({targets})")
            with self.runner.result_export_lock(self.box / self.runner.TARGETS_LOCK, blocking=True):
                data = read_object(targets)
                current = state_dir_of(data)
                if current is None:
                    data["discipline"] = {**data.get("discipline", {}), "state_dir": str(state)}
                    self.runner.save_targets(self.box, data)
                elif current != str(state):
                    self.note(f"既存の discipline.state_dir ({current}) を保持しました。")
            return "差分確認" if "差分確認" in statuses else "済"

        current = state_dir_of(read_object(targets, {}))
        ready = (all((install / relative).is_file() for relative in HOOKPACK_FILES) and profile.is_file()
                 and current is not None and all(generated_matches(path, content) for path, content in files.items()))
        status = self.configured("discipline", str(state), ready, create)
        # マーケットプレイスを書き出してから、Copilot アプリへの導入を待つ。
        self.wait_for_human("作法フックのプラグイン導入")
        return status

    def connectivity(self) -> str:
        command = f'"{self.python}" -B "{self.goalie_path}"'
        drift_command = f'"{self.python}" -B "{GOALIE}"'
        if self.windows:
            command = "& " + command
            drift_command = "& " + drift_command
        self.note(f'一括診断は {command} doctor --dir "{self.hub}" を Dagu の実行ユーザーで実行します。')
        self.note("doctor は同期先の inbox と proposal-inbox にある、画面に見えない指示（非表示の HTML など）も検出します。検出したファイルは出所を確かめ、処理前に隔離または修正します。")
        self.note(f'ローカル合成 E2E は {command} e2e --dir "{self.hub}" を実行します。専用の一時フォルダで受付・模擬実行・結果回収を確認し、終了時に削除します。')
        self.note(f'生成物との差分は {drift_command} drift --dir "{self.hub}"、設定一式の控えは {command} backup --dir "{self.hub}" で確認・作成します。')
        self.note(f'承認待ち・入力待ち・滞留中の依頼は {command} status-page --dir "{self.hub}" で {(self.box / "status.html").as_posix()} に書き出して確認します。定期的に更新する場合は同じコマンドを Dagu で定期実行します。')
        index_path = self.box / "routing-index.json"
        if self.args.dry_run:
            self.note("route-sync を再実行し、索引の conflicts を確認します。")
        if not self.read_only:
            if index_path.is_symlink() or (self.box / "targets.json").is_symlink():
                raise ValueError("targets.json と routing-index.json は通常のファイルにしてください")
            self.note("route-sync を再実行します。")
            self.route_sync()
        index = read_object(index_path, {})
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
            self.note("自動登録が 0 件の場合は、探索ルート内のハブ以外のフォルダに goalie init で .goalie/state.json を作るか、goal.md を置きます。")
        status = "要確認" if conflicts else ("済" if index else "未設定")
        if self.sync and self.interactive:
            self.note("ダミー依頼を投入する場合は、テスト用のチーム・チャンネルへの返信を無効にしてから進めます。")
        if self.sync and self.interactive and self.ask("同期 inbox にダミー依頼を置きますか (y/n)", "n").lower() in ("y", "yes"):
            table = self.runner.load_targets(self.box)["targets"]
            target = next((name for name, entry in table.items()
                           if isinstance(entry, dict) and entry.get("mode") == "result"
                           and isinstance(entry.get("dir"), str) and Path(entry["dir"]).is_dir()), None)
            if not target:
                self.note("利用できる result モードの宛先がないため、ダミー依頼は投入しませんでした。")
                self.note(f'宛先を登録するには {command} job target add --dir "{self.hub}" --to "<既存の宛先フォルダの絶対パス>" --name test-target を実行します。')
                self.note(f'{self.box / "targets.json"} の targets.test-target に "mode": "result" を追加し、ウィザードを対話モードで再実行します。')
                return status
            request_id = "setup-wizard-test"
            request = self.sync / "inbox" / f"{request_id}.json"
            created = create_file(request, json_text({
                "request_id": request_id, "team_id": "setup-test-team",
                "channel_id": "setup-test-channel", "message_id": "setup-test-message",
                "author": "setup-wizard", "posted_at": datetime.now(timezone.utc).isoformat(),
                "target": target,
                "text": "疎通確認です。外部操作を行わず、受信できたことだけを報告してください。",
            }))
            self.note(f"{request} {'を作成しました' if created else 'は既に存在します'}。")
            self.wait_for_human("ダミー依頼の確認", (
                "テスト用 ID への返信を無効にし、Dagu を 1 回起動して submitted.json と pending を確認します。",
                f"ジョブの完了後に outbox/{request_id}.result.json を確認します。",
            ), label="疎通確認")
        else:
            self.note("ダミー依頼の投入は対話モードで選択できます。")
        return status

    def run(self) -> int:
        self.select_folders()
        self.select_tools()
        self.roots = [str(self.root)]
        self.step("1. 前提チェック", self.prerequisites)
        if self.failed and not self.read_only:
            return 1
        self.step("2. goalie", self.goalie_setup)
        if not self.read_only and not hasattr(self, "runner"):
            return 1
        self.step("3. change-watch", self.change_watch_setup)
        if not self.read_only and self.failed:
            return 1
        if not self.read_only:
            # DAG と作法フックに埋め込む Python。drift が同じ内容を再現するために記録する。
            self.settings["python"] = str(self.python)
            for key, path, install in (
                ("goalie_path", self.goalie_path, self.install_goalie),
                ("change_watch_path", self.change_watch, self.install_watch),
            ):
                self.settings[key] = str(path)
                self.settings[f"{key}_mode"] = "install" if install else "existing"
        self.step("4. ハブフォルダ", self.hub_setup)
        self.routine_folder = self.select_routine_folder()
        self.step("5. 探索ルートと振り先", self.routes)
        self.step("6. 同期フォルダ", self.sync_setup)
        self.step("7. 成果物フォルダ", self.artifact_setup)
        self.step("8. change-watch 設定", self.watch_config_setup)
        self.step("9. Dagu 設定", self.dag_setup)
        self.step("10. Copilot 自動実行", self.copilot)
        self.step("11. Power Automate", self.power_automate)
        self.step("12. スキルのインストール", self.install_skills)
        self.step("13. 業務係・Discovery", self.routines)
        self.step("14. 実行先切替・Kiro 判断工程", self.engine_setup)
        self.step("15. 情報インテーク", self.information_intake)
        self.step("16. 作法フック", self.discipline)
        self.step("17. 疎通確認", self.connectivity)
        report = REPORT_HEADING + "\n" + "\n".join(self.lines) + "\n"
        print("\n" + report, end="")
        if not self.read_only:
            path = self.hub / "setup-report.md"
            keep = False
            if path.is_file():
                with path.open(encoding="utf-8-sig", errors="replace") as existing:
                    keep = existing.readline() != REPORT_HEADING
            if keep:
                print(f"警告: 見出しが一致しないため、既存のレポートを保持しました ({path})", file=sys.stderr)
            else:
                self.generated_file(path, report, record=False)
        return int(self.failed)


def restore(args: argparse.Namespace) -> int:
    """既存ファイルは 1 件ずつ確認してから退避付きで上書きする。--yes や端末以外では確認せず保持する。"""
    if args.hub is None:
        print("--restore には復元先の --hub を指定してください。", file=sys.stderr)
        return 2
    import personal_ops

    return personal_ops.restore_backup(
        path_for(args.restore), path_for(args.hub),
        confirm=None if (args.yes or args.check or args.dry_run or not sys.stdin.isatty()) else input,
        dry_run=args.check or args.dry_run,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="診断のみ")
    parser.add_argument("--dry-run", action="store_true", help="実行予定の表示のみ")
    parser.add_argument("--stay", type=int, help="Copilot プロンプトの待機時間（分）")
    parser.add_argument("--yes", action="store_true", help="既定値で自動設定")
    obsidian = parser.add_mutually_exclusive_group()
    obsidian.add_argument("--obsidian-vault", help="接続する Obsidian vault のパス")
    obsidian.add_argument("--no-obsidian", action="store_true", help="Obsidian vault の自動検出を無効にする")
    parser.add_argument("--obsidian-wiki-dir", default="llm-wiki", help="vault 内の Wiki フォルダ（既定 llm-wiki）")
    parser.add_argument("--root-dir", help="ローカル設定のルートフォルダ")
    parser.add_argument("--change-watch-path", help="既存の change-watch 実行ファイルまたは .pyz")
    parser.add_argument("--goalie-path", help="既存の goalie.py またはそのディレクトリ")
    for option in ("hub", "sync-dir", "artifact-dir", "dagu-dir"):
        parser.add_argument(f"--{option}")
    parser.add_argument("--root", action="append", help="探索ルート（複数指定可）")
    parser.add_argument("--restore", help="goalie backup の zip から設定一式を復元する（--hub と併用）")
    try:
        args = parser.parse_args()
        if args.restore is not None:
            return restore(args)
        return Wizard(args).run()
    except (EOFError, KeyboardInterrupt):
        print("\n設定を中断しました。同じルートまたはハブを指定して再開できます。", file=sys.stderr)
        return 130
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    if os.name == "nt" and not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    sys.exit(main())
