"""パーソナルエージェントのローカル初期設定。

オプションは取らない。何をするか（設定・確認・復元）と設定値は、すべてウィザードの中で聞く。端末で起動する。
"""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass, replace as replaced
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path

import layout
import re
import shutil
import stat
import subprocess
import sys
import time

import intake
import intake_archive


HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
# ウィザードが読み込む DAG の雛形は goalie フォルダ内に置く（docs には依存しない）。
DAG_TEMPLATES = HERE / "dags"
CHANGE_WATCH = REPO / "tools/change-watch"
GOALIE = HERE / "goalie.py"
GOALIE_MODULES = (
    "goalie.py", "runner.py", "discovery.py", "routines.py", "route_sync.py", "job_token.py", "state_store.py",
    "toolkit.py", "obsidian_frontend.py", "tool_directives.py", "discipline.py",
    "personal_ops.py", "intake.py", "intake_mark.py", "intake_archive.py", "teams_adapter.py", "feed_events.py",
    "raw_cleanup.py",
    "mail_adapter.py", "meeting_adapter.py", "intake_adapters.py", "stages.py", "feed_triage.py", "feed_levels.py", "feed_audit.py", "learning.py",
    "intake_cleanup.py", "intake_import.py", "knowledge_intake.py", "knowledge_notes.py",
    "today_pilot.py", "today_candidates.py", "today_state.py", "request_ops.py", "domain_cli.py", "today_view.py", "today_common.py", "layout.py", "report_ticket.py",
)
BRIDGE = CHANGE_WATCH / "agents/teams-sharepoint-bridge-agent/teams_bridge.py"
DISCIPLINE_PLUGIN = "goalie"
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


def onedrive_libraries() -> list[str]:
    """Windows の OneDrive に登録された SharePoint ライブラリの同期先。"""
    import winreg

    def value(key, name):
        try:
            return winreg.QueryValueEx(key, name)[0]
        except OSError:
            return None

    mounts = []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\SyncEngines\Providers\OneDrive") as root:
            for index in range(winreg.QueryInfoKey(root)[0]):
                with winreg.OpenKey(root, winreg.EnumKey(root, index)) as entry:
                    # 個人用の OneDrive は依頼の受け渡しに使わない。
                    if value(entry, "LibraryType") not in ("mysite", "personal"):
                        mounts.append(value(entry, "MountPoint"))
    except OSError:
        pass
    return [mount for mount in mounts if isinstance(mount, str) and mount]


def detect_sync_folders(home: Path) -> list[Path]:
    if sys.platform == "win32":
        found = map(Path, onedrive_libraries())
    elif sys.platform == "darwin":
        found = home.glob("Library/CloudStorage/OneDrive-SharedLibraries-*/*")
    else:
        return []
    try:
        return sorted({path.resolve() for path in found if not path.name.startswith(".") and path.is_dir()})
    except OSError:
        return []


def default_sync_folder(candidates: list[Path]) -> Path | None:
    """迷わず選べるときだけ返す。受け渡し用のフォルダがある候補を優先する。"""
    ready = [path for path in candidates if (path / "inbox").is_dir() and (path / "outbox").is_dir()]
    if ready:
        candidates = ready
    return candidates[0] if len(candidates) == 1 else None


def detect_dagu_dags() -> Path | None:
    """環境変数や設定ファイルも反映した DAG フォルダを Dagu 自身に答えさせる。"""
    dagu = shutil.which("dagu")
    if not dagu:
        return None
    try:
        result = subprocess.run([dagu, "config"], capture_output=True, encoding="utf-8", errors="replace", timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(r"^DAGs directory:[ \t]+(\S.*?)[ \t\r]*$", result.stdout, re.MULTILINE)
    if result.returncode or not match or not Path(match[1]).is_absolute():
        return None
    return path_for(match[1])


def copy_to_clipboard(text: str) -> bool:
    if sys.platform == "win32":
        command, data = "clip", text.encode("utf-16-le")
    elif sys.platform == "darwin":
        command, data = "pbcopy", text.encode("utf-8")
    else:
        return False
    try:
        subprocess.run([command], input=data, check=True, timeout=10, env={**os.environ, "LC_CTYPE": "UTF-8"})
    except (OSError, subprocess.SubprocessError):
        return False
    return True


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


def replace_file(path: Path, content: str) -> None:
    """稼働中の Dagu などが書きかけを読まないよう、別名で書き終えてから置き換える。"""
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as output:
            output.write(content)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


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


# The previous shipped persona reader batch-applies pending observations. The
# hub worker needs the new read-only option. Update only the known unchanged
# release; preserve customised or older installations and report the difference.
# 安全な検索に対応する前の、リポジトリで配った版（改行を LF にした SHA-256）。どれかと同じなら手を加えていないので更新する。
# 1 つだけ覚えていると、それより古い版を入れたままの PC では「要確認」で止まり、Copilot が新しい引数で失敗する。
PERSONA_LEGACY_READER = (
    "aa2c13e0c48b4848f482b51e9548ae3fbe8b4d2683e994735e06006a27b64357",
    "e5a510a7d58aaab7a7afc6b0e079415e0d185fa9287016ddb6a81c4c08403844",
)
WIKI_LEGACY_READER = (
    "a733329208b6f2552d243c0fa771f692ffef76277155644d381838dc9620217f",
    "b501db0a8e3a131b4c0b2d35a7574be8f68eb0b5d2574830b4bf51c20e0f6d2b",
    "351d44775627433e1829bfb596313ace2f13e93a0910e3b2a1e94dcc551c8078",
    "6c6c0be903053481ccf2aac9db50617cab4456ea0adb6f974d13769ddfc5d3e6",
    "846722799a70657ccfbd0d57dbdbfb76afaef1692c875517330b886c230b4d66",
    "2f4ec6cd8bbc2966dc8c980b7188050369cb25a18227828b06e5ec9df00ce01a",
    "25e8f8a12fe7294cf4acd3b8eb84683bce8cefc3b6e22107acc7b067c3c7127c",
    "2eb8942f7cfe023d6725bc65432d8bba51986cf5c1e10d0fbbddf3ce3876ffb6",
    "19ede825777b73f52436cebe6a5cd10c1413ef8071504206ebe1af8dc5225d0e",
    "bfbdc7c6921c7c73d7b065fd6b382452b163ce6019d3006299f19e75512184f6",
    "6caf868f7ca399a5b4a40676e75306fe062609f4b5349ecd50beda33337d516f",
    "a0c94bc38e77eae432fb49fc345b8fdc419cab074fd7dd80a6923e8c2abf4bd7",
)


def upgrade_safe_reader(source: Path, destination: Path, preview: bool, flag: bytes, legacy_digest) -> str:
    if not source.is_file() or flag not in source.read_bytes():
        return "済"
    if destination.is_symlink():
        return "要確認"
    if not destination.is_file():
        return "未設定"
    content = destination.read_bytes()
    if flag in content:
        return "済"
    digest = hashlib.sha256(content.replace(b"\r\n", b"\n")).hexdigest()
    if digest not in ((legacy_digest,) if isinstance(legacy_digest, str) else tuple(legacy_digest)):
        return "要確認"
    if preview:
        return "未設定"
    replace_copy(source, destination)
    return "更新済"


def upgrade_persona_reader(source: Path, destination: Path, preview: bool) -> str:
    return upgrade_safe_reader(source, destination, preview, b"--read-only", PERSONA_LEGACY_READER)


def same_bytes(source: Path, destination: Path) -> bool:
    try:
        return destination.read_bytes() == source.read_bytes()
    except OSError:
        return False


def replace_copy(source: Path, destination: Path) -> None:
    """稼働中の goalie が書きかけを読まないよう、別名へ書き終えてから置き換える。"""
    temporary = destination.with_name(f"{destination.name}.{os.getpid()}.tmp")
    try:
        with source.open("rb") as original, temporary.open("xb") as output:
            shutil.copyfileobj(original, output)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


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
        # goalie proposal と同じく、旧形式の目標は直下の JSON オブジェクトで判定する。
        return isinstance(json.loads(state.read_text(encoding="utf-8-sig")), dict)
    except (OSError, ValueError, RecursionError):
        return False


def render_dag(
    hub: Path, sync: Path, artifacts: Path, config: Path, change_watch: Path,
    goalie: Path = GOALIE, python: Path | None = None, bridge: Path | None = None,
) -> str:
    python = python or Path(sys.executable).absolute()
    template = (DAG_TEMPLATES / "agent-cycle.example.yaml").read_text(encoding="utf-8-sig")
    # 配置前に実パスへ置き換える説明は、生成済み YAML には不要。
    template = template[template.index("description:"):]
    # goalie system doctor の dag_check が必須とするステップ。テンプレートから欠けたら生成を止める。
    # どの段を動かすか（提案の同期・巡回）は goalie run がハブと設定を見て決める。
    if "  - name: run\n" not in template:
        raise ValueError("DAG テンプレートに run ステップがありません")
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


def render_batch_dag(hub: Path, goalie: Path = GOALIE, python: Path | None = None) -> str:
    """バッチの DAG（agent-batch）。毎分 goalie batch を呼ぶだけで、何をいつ動かすかは goalie.json が決める。"""
    python = python or Path(sys.executable).absolute()
    template = (DAG_TEMPLATES / "agent-batch.example.yaml").read_text(encoding="utf-8-sig")
    template = template[template.index("description:"):]
    if "  - name: batch\n" not in template:
        raise ValueError("DAG テンプレートに batch ステップがありません")
    replacements = {
        '"C:/work/sandbox/tools/goalie/goalie.py"': json.dumps(goalie.as_posix(), ensure_ascii=False),
        '"C:/work/hub"': json.dumps(hub.as_posix(), ensure_ascii=False),
        "command: python": "command: " + json.dumps(python.as_posix(), ensure_ascii=False),
    }
    for key, value in replacements.items():
        if key not in template:
            raise ValueError(f"バッチの DAG テンプレートに {key} がありません")
        template = template.replace(key, value)
    return template


def split_names(values) -> list[str]:
    """呼び名・チャンネルの一覧。カンマ（, と 、）で区切り、空と重複を除く。"""
    if isinstance(values, str):
        values = [values]
    names = (part.strip() for value in values for part in re.split(r"[,、]", value))
    names = list(dict.fromkeys(name for name in names if name))
    for name in names:
        # Dagu は引数の $ を環境変数として展開する。
        if "$" in name or any(ord(char) < 32 for char in name):
            raise ValueError(f"呼び名とチャンネルに $ と制御文字は使えません ({name!r})")
    return names


GOALIE_CONFIG = Path(".goalie/config/goalie.json")
# agent-batch（goalie batch）にまとめる前に別の DAG だったもの。手編集が無ければウィザードが消す。
OLD_DAGS = ("goalie-harvest.yaml", "intake-adapters.yaml", "intake-mark.yaml", "intake-archive.yaml")


# 取り込みのアダプタ（Teams・メール）が投稿に付ける取得元の名前。
INTAKE_SOURCES = ("teams", "mail")
# 「今日」（today_pilot）の既定。enabled だけを false にすれば全体が止まる。
TODAY_DEFAULTS = {
    "enabled": True, "private_hub": True, "sources": list(INTAKE_SOURCES), "link_hosts": [],
    "prepare_candidates": True, "write_vault": True, "ui_approve": True, "copilot_dispatch": False,
    "max_unacted_offers": 5,
}


def saved_today(hub: Path) -> dict | None:
    """goalie.json にいまある today_pilot（{"today_pilot": 値}）。項目が無ければ {}、読めなければ None。"""
    try:
        data = read_object(hub / GOALIE_CONFIG, {})
    except (OSError, ValueError, RecursionError):
        return None
    return {"today_pilot": data["today_pilot"]} if "today_pilot" in data else {}


def today_active(block) -> bool:
    return isinstance(block, dict) and block.get("enabled") is True and block.get("private_hub") is True


def render_goalie_config(hub: Path, sync: Path, artifacts: Path, *, teams_raw: Path | None = None,
                         mail_raw: Path | None = None, meetings_raw: Path | None = None, names=(), wiki: Path | None = None, channels=(),
                         feed: str = "off", today: dict | None = None,
                         archive_shared=intake_archive.DEFAULT_SHARED, archive_sources=INTAKE_SOURCES,
                         raw_cleanup: str = "off", shared_confirmed: bool = False,
                         previous_triage: dict | None = None) -> str:
    """ハブの .goalie/config/goalie.json。goalie run と batch の設定は DAG に書かず、ここにまとめる。

    today は {"today_pilot": 値}。手で変えた値を再実行で戻さないよう、呼び出し側が今の値を渡す。
    """
    proposals = supports_proposal_sync(hub)
    config = {
        "version": 1,
        "run": {
            "outbox": (sync / "outbox").as_posix(),
            "proposal_inbox": (sync / "proposal-inbox").as_posix(),
            "ledger": (hub / ".copilot-jobs/submitted.json").as_posix(),
            "artifact_root": artifacts.as_posix(),
            "stuck_threshold_sec": 3600,
        },
        "schedule": {"intake": {"every_min": 5}, "harvest": {"at": "08:00", "grace_hours": 6},
                     "feed_triage": {"every_min": 15}, "intake_cleanup": {"at": "03:00", "grace_hours": 12},
                     "raw_cleanup": {"at": "03:30", "grace_hours": 12}},
    }
    intake = {}
    if teams_raw is not None:
        intake["teams"] = [teams_raw.as_posix()]
    if mail_raw is not None:
        intake["mail"] = [mail_raw.as_posix()]
    if meetings_raw is not None:
        intake["meetings"] = [meetings_raw.as_posix()]
    if names and proposals:
        intake["me"] = list(names)
    if wiki is not None:
        # 写すチャンネルを選んでいなければすべて（*）。止めるときは「原文保管するソース」をなしにする。
        intake.update(wiki=wiki.as_posix(), allow=list(channels) or [intake_archive.ALL], source=list(archive_sources),
                      archive_shared=list(intake_archive.shared_patterns(archive_shared)))
        if tuple(intake["archive_shared"]) == intake_archive.OLD_DEFAULT_SHARED and shared_confirmed:
            # 以前の既定と同じ teams:* を、確認画面で明示して選んだ印（無いと原文アーカイブは共有しない）。
            intake["archive_shared_confirmed"] = True
    if intake:
        config["intake"] = intake
    if feed == "on":
        # 出来事の要約と振り分け（Copilot は事前フィルターで決まらない中間だけ）。キーワードは本人が足す。
        # ウィザードをやり直しても、本人が書いたキーワード・学習・監査の設定は残す。
        triage = {"max_per_day": 200, "watch_keywords": [], "mute_keywords": [],
                  "watch_senders": [], "mute_senders": [], "audit_percent": 2, "audit_max_per_day": 20}
        triage.update(dict(previous_triage or {}))
        config["feed_triage"] = triage
    config["intake_cleanup"] = {"days": 30}            # 完了・見送りから 30 日で写しを intake-old/ へ退避
    if raw_cleanup in RAW_CLEANUP_MODES and raw_cleanup != "off" and (teams_raw is not None or mail_raw is not None):
        # アーカイブ済みで 30 日たった生データを raw-old/ へ退避（dry-run は候補を記録するだけ）
        config["raw_cleanup"] = {"mode": raw_cleanup, "days": 30}
    if proposals:
        config["harvest"] = {}
    config.update(today or {})
    return json_text(config)


def discipline_files(python: Path, hook: Path, state: Path) -> dict[Path, str]:
    """Goalie の単一 Copilot プラグイン一式。system hooks と共通の生成器。"""
    import goalie
    return {path: json_text(data) for path, data in
            goalie.hook_plugin_files(python, hook, state, state / "plugin-marketplace").items()}


def discipline_profile(agent_home: Path) -> dict:
    return {"packs": {"discipline": {"enabled": True, "mode": "quiet"}}, "env": {"agent_home": str(agent_home)}}


def machine_store(routing: dict, default: Path) -> Path:
    if not isinstance(routing, dict):
        raise ValueError("auto_routing はオブジェクトにしてください")
    store = routing.get("statemachines", str(default))
    if not isinstance(store, str) or "\x00" in store or not Path(store).is_absolute():
        raise ValueError("auto_routing.statemachines は絶対パスにしてください")
    return Path(store)


# 出来事のフィード（obsidian.json の feed.intake）と、朝の候補収集（harvest）の情報インテークの扱い。
FEED_MODES = {
    "on": "使う（朝の候補収集は情報インテークを拾わない）",
    "off": "使わない",
}
FEED_ANSWERS = {"1": "on", "0": "off"}
# 情報インテークより前の生データ（Teams の書き出し・メールのフォルダ）の退避（goalie.json の raw_cleanup）。
RAW_CLEANUP_MODES = {
    "dry-run": "候補だけ記録する（移さない）",
    "move": "アーカイブ済みで 30 日たったら raw-old/ へ移す",
    "off": "しない",
}
RAW_CLEANUP_ANSWERS = {"1": "dry-run", "2": "move", "0": "off"}
# 「今日」（goalie.json の today_pilot）。
TODAY_MODES = {
    "on": "使う（Copilot への受け渡しは別設定、依頼の OK は人）",
    "off": "使わない",
}
# ワークスペースにできないハブ（読めない目標の state.json がある）では使えないもの。
WORKSPACE_ONLY = "出来事のフィード・提案・朝の候補収集（harvest）"
DEFAULT_WIKI_DIR = "llm-wiki"
# 前回のハブの場所。ハブの中の setup-state.json を見つけるために、ハブの外（ホーム）に置く。
LAST_HUB_FILE = ".goalie-setup.json"
MODES = (
    ("setup", "設定する"),
    ("check", "ファイルを変えずに確認する"),
    ("restore", "控えの zip から復元する"),
    ("import", "過去資料を Wiki にインポートする"),
    ("migrate", "ハブの .goalie の置き場所を移す・戻す"),
    ("wiki-migrate", "Wiki の移行・保存先変更"),
)
# 確認画面の項目の並び。番号はここから決まり、案内の文もこの番号を使う。
ITEMS = (
    "root_dir", "hub", "sync", "dagu", "obsidian", "routines", "intake", "intake_me", "intake_allow", "feed",
    "teams_raw", "mail_raw", "artifacts", "roots", "stay", "wiki_dir", "test_request",
    "today", "archive_shared", "archive_sources", "raw_cleanup", "meetings_raw",
)


def item(key: str) -> int:
    """確認画面での項目の番号。"""
    return ITEMS.index(key) + 1


@dataclass
class Options:
    """ウィザードの初期値。利用者向けのオプションではない。

    利用者はウィザードの中で選ぶ。ここはテストなどの呼び出し側が、対話なしで値を渡すためにだけ使う。
    """

    check: bool = False
    yes: bool = False
    restore: str | None = None
    stay: int | None = None
    test_request: bool = False
    obsidian_vault: str | None = None
    obsidian_wiki_dir: str | None = None
    root_dir: str | None = None
    hub: str | None = None
    sync_dir: str | None = None
    artifact_dir: str | None = None
    dagu_dir: str | None = None
    root: list[str] | None = None
    intake_dir: str | None = None
    intake_me: list[str] | None = None
    intake_allow: list[str] | None = None
    teams_raw: str | None = None
    mail_raw: str | None = None
    meetings_raw: str | None = None
    feed: str | None = None
    today: str | None = None
    archive_shared: list[str] | None = None
    archive_sources: list[str] | None = None
    raw_cleanup: str | None = None


def setup_home() -> Path:
    home = os.environ.get("GOALIE_SETUP_HOME")
    return Path(home).absolute() if home else Path.home()


def last_hub(home: Path) -> Path | None:
    """前回設定したハブ。見つからなければ None。"""
    try:
        value = read_object(home / LAST_HUB_FILE).get("hub")
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(value, str) or not value or not Path(value).is_absolute():
        return None
    hub = Path(value)
    return hub if hub.is_dir() else None


def remember_hub(home: Path, hub: Path) -> None:
    path = home / LAST_HUB_FILE
    if path.is_symlink():
        raise ValueError(f"前回のハブを覚えるファイルにシンボリックリンクは使えません ({path})")
    try:
        data = read_object(path, {})
    except (OSError, ValueError, RecursionError):
        data = {}
    if data.get("hub") == str(hub):
        return
    home.mkdir(parents=True, exist_ok=True)
    replace_file(path, json_text({**data, "hub": str(hub)}))


def wiki_dir_error(value: str) -> str | None:
    relative = Path(value)
    if not value or not relative.parts or relative.anchor or ".." in relative.parts:
        return "Wiki フォルダには vault 内の相対フォルダを入力してください。"
    return None


def interactive() -> bool:
    return sys.stdin is not None and sys.stdin.isatty()


def choose_mode() -> str | None:
    """起動直後に何をするかを聞く。q で中止すると None。"""
    while True:
        print("何をしますか")
        for number, (_, label) in enumerate(MODES, 1):
            print(f"  {number}. {label}")
        answer = input("番号（Enter: 1、q: 中止） > ").strip().lower()
        if not answer:
            return MODES[0][0]
        if answer == "q":
            return None
        if answer.isdecimal() and 1 <= int(answer) <= len(MODES):
            return MODES[int(answer) - 1][0]
        print(f"1 から {len(MODES)} の番号か q を入力してください。")


class Wizard:
    def __init__(self, args: Options | None = None):
        self.args = args = args if args is not None else Options()
        self.read_only = args.check
        # 端末で対話できるときだけ確認画面を出す。ほかは渡された値・前回の値・既定値で進める。
        self.confirming = not getattr(args, "yes", False) and interactive()
        self.lines: list[str] = []
        self.remaining: list[str] = []
        self.picked: dict[str, str | None] = {}
        self.picked_names: dict[str, list[str]] = {}
        self.picked_feed: str | None = None
        self.picked_today: str | None = None
        self.picked_raw_cleanup: str | None = None
        self.picked_roots: list[str] | None = None
        self.picked_stay: int | None = None
        self.picked_wiki: str | None = None
        self.test_request = bool(getattr(args, "test_request", False))
        self.knowledge_wiki: Path | None = None
        self.vault: Path | None = None
        self.sources: dict[str, str] = {}
        self.sync_candidates: list[Path] = []
        self.dagu_dags: Path | None = None
        self.prompt_text = ""
        self.failed = False
        self.windows = os.name == "nt"
        self.python = Path(sys.executable).absolute()
        self.home = setup_home()
        self.settings = {}

    def setting(self, key: str, explicit, default, detected=None, saved=None) -> Path | None:
        """画面での変更、渡された値、前回の値、検出値、既定値の順に決める。"""
        if key in self.picked and self.picked[key] is None:
            self.sources[key] = "変更"
            return None
        for source, value in (("変更", self.picked.get(key)), ("指定", explicit), ("前回", saved),
                              ("検出", detected), ("既定", default)):
            if isinstance(value, (str, Path)) and str(value):
                self.sources[key] = source
                return path_for(value)
        self.sources[key] = "未定"
        return None

    def resolve_settings(self) -> None:
        """ファイルを変えずに、これから使う設定を決める。画面で変更するたびに呼び直す。"""
        self.lines.clear()
        self.settings = {}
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
        hub = self.setting("hub", self.args.hub, None, saved=last_hub(self.home))
        if hub is not None:
            self.set_hub(hub)
        self.root = self.setting("root_dir", self.args.root_dir, default, saved=self.settings.get("root_dir"))
        if hub is None:
            self.set_hub(self.setting("hub", None, self.root / "hub"))
        self.note(f"ルートフォルダ {self.root.as_posix()}。")
        self.note_external("ハブ", self.hub)

        self.sync = self.setting(
            "sync", self.args.sync_dir, None, saved=self.settings.get("sync"),
            detected=default_sync_folder(self.sync_candidates) if self.confirming else None,
        )
        self.sync_path = self.sync or self.root / "sync"
        if self.confirming and self.sync is not None and not self.sync.is_dir():
            self.sync = None

        # 稼働中の Dagu は DAG フォルダに置いた YAML をすぐ動かすため、確認画面で確定した場合だけ置く。
        staging = self.root / "dagu"
        live = self.dagu_dags if self.confirming and self.sync is not None else None
        saved = self.settings.get("dagu")
        if live is not None and saved == str(staging):
            saved = None
        self.dagu = self.setting("dagu", self.args.dagu_dir, staging, detected=live, saved=saved)
        if self.sources["dagu"] == "変更" and self.sync is None and self.dagu == self.dagu_dags:
            self.dagu = staging
            self.sources["dagu"] = "同期先が決まるまでの仮置き"
        self.artifacts = self.setting("artifacts", self.args.artifact_dir, self.root / "artifacts",
                                      saved=self.settings.get("artifacts"))
        self.routine_folder = self.setting("routines", None, None, saved=self.settings.get("routines"))
        vault = self.known_vault()
        saved = self.settings.get("information_intake")
        if not saved:
            try:
                saved = intake.read_root(self.hub)
            except ValueError:
                saved = None
        self.intake_candidates = [*([vault / "inbox"] if vault else []), self.root / "info-intake"]
        self.intake_root = self.setting("intake", self.args.intake_dir, self.intake_candidates[0], saved=saved)
        self.intake_me = self.names("intake_me", self.args.intake_me)
        self.intake_allow = self.names("intake_allow", self.args.intake_allow)
        selected = self.picked_names.get("archive_shared", self.args.archive_shared)
        self.archive_shared = list(intake_archive.shared_patterns(selected)) if selected is not None else list(
            intake_archive.archive_shared(self.hub, as_written=True))
        self.sources["archive_shared"] = "指定" if selected is not None else "設定"
        self.shared_confirmed = selected is not None or (
            (lambda block: isinstance(block, dict) and block.get("archive_shared_confirmed") is True)(
                read_object(self.hub / GOALIE_CONFIG, {}).get("intake")))
        if not self.shared_confirmed and tuple(self.archive_shared) == intake_archive.OLD_DEFAULT_SHARED:
            # 以前の既定（Teams のチャンネルを共有）は、全部写すようになったので「共有なし」に置き換える。
            self.archive_shared = list(intake_archive.DEFAULT_SHARED)
            self.sources["archive_shared"] = "以前の既定 teams:* から変更"
        saved_intake = read_object(self.hub / GOALIE_CONFIG, {}).get("intake", {})
        self.archive_sources = self.picked_names.get("archive_sources", self.args.archive_sources)
        if self.archive_sources is None:
            self.archive_sources = saved_intake.get("source", list(INTAKE_SOURCES)) if isinstance(saved_intake, dict) else list(INTAKE_SOURCES)
        if not isinstance(self.archive_sources, list) or not all(isinstance(x, str) for x in self.archive_sources):
            raise ValueError("intake.source はソース名の配列にしてください")
        self.feed = self.feed_mode()
        self.raw_cleanup = self.raw_cleanup_mode()
        self.today, self.today_block = self.resolve_today()
        self.teams_raw = self.setting("teams_raw", getattr(self.args, "teams_raw", None), None,
                                      saved=self.settings.get("teams_raw"))
        self.mail_raw = self.setting("mail_raw", getattr(self.args, "mail_raw", None), None,
                                     saved=self.settings.get("mail_raw"))
        configured_meetings = saved_intake.get("meetings", []) if isinstance(saved_intake, dict) else []
        if not isinstance(configured_meetings, list) or len(configured_meetings) > 1:
            raise ValueError("intake.meetings はウィザードで扱えるフォルダ1件以下の配列にしてください（設定は変更しません）")
        existing_meetings = configured_meetings[0] if isinstance(configured_meetings, list) and len(configured_meetings) == 1 else None
        self.meetings_raw = self.setting("meetings_raw", self.args.meetings_raw, None,
                                         saved=self.settings.get("meetings_raw", existing_meetings))
        self.stay = self.copilot_stay()
        self.wiki_dir = self.resolve_wiki_dir()
        self.requested_roots = self.resolve_roots()
        self.select_tools()

    def copilot_stay(self) -> int:
        """Copilot プロンプトの待機時間（分）。画面での変更、渡された値、前回の値の順。既定は待たない。"""
        for source, value in (("変更", self.picked_stay), ("指定", self.args.stay),
                              ("前回", self.settings.get("copilot_stay"))):
            if type(value) is int and value >= 0:
                self.sources["stay"] = source
                return value
        self.sources["stay"] = "既定"
        return 0

    @property
    def make_workspace(self) -> bool:
        """ワークスペースでも目標でもないハブは、ワークスペースにする。

        読めない目標の state.json があるハブは、goalie goal init がワークスペースにできないので除く。
        """
        return not supports_proposal_sync(self.hub) and not (self.hub / "state.json").exists()

    def resolve_wiki_dir(self) -> str:
        """vault 内の Wiki フォルダ。画面での変更、渡された値、前回の値の順。既定は llm-wiki。"""
        for source, value in (("変更", self.picked_wiki), ("指定", self.args.obsidian_wiki_dir),
                              ("前回", self.settings.get("obsidian_wiki_dir"))):
            if isinstance(value, str) and value and not wiki_dir_error(value):
                self.sources["wiki_dir"] = source
                return value
        self.sources["wiki_dir"] = "既定"
        return DEFAULT_WIKI_DIR

    def existing_roots(self) -> list | None:
        try:
            config = read_object(self.box / "targets.json", {}).get("auto_routing", {})
        except (OSError, ValueError, RecursionError):
            return None
        roots = config.get("roots") if isinstance(config, dict) else None
        return roots if isinstance(roots, list) else None

    def resolve_roots(self) -> list[str]:
        """探索ルート。画面での変更、渡された値、targets.json と前回の値の順。既定はルートフォルダ。"""
        existing, saved = self.existing_roots(), self.settings.get("roots")
        for source, value in (("変更", self.picked_roots), ("指定", self.args.root),
                              ("targets.json", existing), ("前回", saved)):
            if isinstance(value, list) and value and all(isinstance(item, str) for item in value):
                self.sources["roots"] = source
                return value
        self.sources["roots"] = "既定"
        return [str(self.root)]

    def feed_mode(self) -> str:
        """出来事のフィードを、画面での変更、渡された値、前回の値の順に決める。どれもなければ使う（on）。"""
        for source, value in (("変更", self.picked_feed), ("指定", self.args.feed),
                              ("前回", self.settings.get("feed"))):
            if value == "compare":
                # 以前の「使う・朝の候補収集も残して比べる」は「使う」にそろえる。
                value = "on"
            if value in FEED_MODES:
                self.sources["feed"] = source
                return value
        self.sources["feed"] = "既定"
        return "on"

    def raw_cleanup_mode(self) -> str:
        """生データの退避を、画面での変更、渡された値、前回の値の順に決める。どれもなければ候補だけ記録する。"""
        for source, value in (("変更", self.picked_raw_cleanup), ("指定", getattr(self.args, "raw_cleanup", None)),
                              ("前回", self.settings.get("raw_cleanup"))):
            if value in RAW_CLEANUP_MODES:
                self.sources["raw_cleanup"] = source
                return value
        self.sources["raw_cleanup"] = "既定"
        return "dry-run"

    def resolve_today(self) -> tuple[str, dict]:
        """「今日」を使うかと、goalie.json に書く {"today_pilot": 値}。

        画面での変更、渡された値、goalie.json の今の値の順。まだ書いたことが無ければ使う（on）。
        手で OFF にした値や消した項目は、選び直さないかぎりそのまま残す。
        """
        saved = saved_today(self.hub)
        current = (saved or {}).get("today_pilot")
        kept = current if isinstance(current, dict) else {}
        for source, value in (("変更", self.picked_today), ("指定", self.args.today)):
            if value in TODAY_MODES:
                self.sources["today"] = source
                # 使わないときは enabled だけを変え、ほかの値は次に使うときのために残す。
                switch = {"enabled": True, "private_hub": True} if value == "on" else {"enabled": False}
                return value, {"today_pilot": {**TODAY_DEFAULTS, **kept, **switch}}
        if saved is None:
            self.sources["today"] = "設定を読めないため変えません"
            return "off", {}
        if saved:
            self.sources["today"] = "前回"
            return ("on" if today_active(current) else "off"), saved
        written = self.settings.get("today_pilot")
        if "today_pilot" in self.settings and not (isinstance(written, str) and written in TODAY_MODES):
            self.sources["today"] = "前回の設定が不正なため停止"
            return "off", {}
        if written in TODAY_MODES:
            self.sources["today"] = "前回"
            if (self.hub / GOALIE_CONFIG).exists():
                return "off", {}   # 前に書いた項目を人が消した
            return written, {"today_pilot": {**TODAY_DEFAULTS, "enabled": written == "on"}}
        self.sources["today"] = "既定"
        return "on", {"today_pilot": dict(TODAY_DEFAULTS)}

    def names(self, key: str, explicit) -> list[str]:
        """呼び名・チャンネルの一覧を、画面での変更、渡された値、前回の値の順に決める。既定は空。"""
        saved = self.settings.get(key)
        for source, value in (("変更", self.picked_names.get(key)), ("指定", explicit), ("前回", saved)):
            if source == "変更" and key in self.picked_names:
                self.sources[key] = source
                return value
            if isinstance(value, list) and value and all(isinstance(item, str) for item in value):
                names = split_names(value)
                if names:
                    self.sources[key] = source
                    return names
        self.sources[key] = ""
        return []

    def known_vault(self) -> Path | None:
        """自動検出は使わず、選択・渡された値・前回・ハブの Obsidian 設定から vault を知る。"""
        if self.picked.get("obsidian"):
            return path_for(self.picked["obsidian"])
        if self.args.obsidian_vault:
            return path_for(self.args.obsidian_vault)
        saved = self.settings.get("obsidian")
        if isinstance(saved, str) and saved:
            return path_for(saved)
        try:
            vault = read_object(layout.place(self.hub, "obsidian.json"), {}).get("vault")
        except (OSError, ValueError):
            return None
        return path_for(vault) if isinstance(vault, str) and vault else None

    def existing_goalie_hooks(self) -> list[tuple[Path, Path]]:
        """ウィザードが確認できる既存のフック。手編集済みでも読み書きしない。"""
        roots = dict.fromkeys(path for path in (self.hub, self.routine_folder) if path is not None)
        return [(root, hook) for root in roots
                if (hook := root / ".github/hooks/goalie.json").is_file()]

    def confirm_settings(self) -> bool:
        """設定を 1 画面で確認する。確定するまでファイルは変更しない。"""
        while True:
            self.resolve_settings()
            vault = self.select_obsidian_vault()
            if self.sync is not None:
                sync = self.sync.as_posix()
                missing = [name for name in SYNC_DIRS if not (self.sync / name).is_dir()]
                if missing:
                    self.sources["sync"] += f"。{', '.join(missing)} を作成"
            elif self.sync_path != self.root / "sync":
                sync, self.sources["sync"] = self.sync_path.as_posix(), "見つかりません。仮設定で進めます"
            else:
                sync = "未定"
                self.sources["sync"] = (f"候補 {len(self.sync_candidates)} 件から選択"
                                        if self.sync_candidates else "仮のフォルダで進めます")
            rows = {
                "root_dir": ("ルート", self.root.as_posix(), self.sources["root_dir"]),
                "hub": ("ハブ", self.hub.as_posix(), self.sources["hub"]),
                "sync": ("同期先", sync, self.sources["sync"]),
                "dagu": ("Dagu", self.dagu.as_posix(), self.sources["dagu"]),
                "obsidian": ("Obsidian", vault.as_posix() if vault else "未選択（選んでください）", ""),
                "routines": ("業務係", self.routine_folder.as_posix() if self.routine_folder else "使わない", ""),
                "intake": ("情報インテーク", self.intake_root.as_posix(), self.sources["intake"]),
                "intake_me": ("印付けの呼び名", ", ".join(self.intake_me) or "未設定（印付けをしない）",
                              self.sources["intake_me"]),
                "intake_allow": ("原文を写すチャンネル", ", ".join(self.intake_allow) or "すべて",
                                 self.sources["intake_allow"]),
                "feed": ("出来事のフィード", FEED_MODES[self.feed], self.sources["feed"]),
                "teams_raw": ("Teams の生データ", self.teams_raw.as_posix() if self.teams_raw else "未指定（変換しない）",
                              self.sources["teams_raw"] if self.teams_raw else ""),
                "mail_raw": ("メールのフォルダ", self.mail_raw.as_posix() if self.mail_raw else "未指定（変換しない）",
                             self.sources["mail_raw"] if self.mail_raw else ""),
                "meetings_raw": ("Teams 会議 JSON", self.meetings_raw.as_posix() if self.meetings_raw else "未指定（取り込まない）",
                                 self.sources["meetings_raw"] if self.meetings_raw else ""),
                "artifacts": ("成果物", self.artifacts.as_posix(), self.sources["artifacts"]),
                "roots": ("探索ルート", ", ".join(self.requested_roots), self.sources["roots"]),
                "stay": ("Copilot の待機", self.stay_label(), self.sources["stay"]),
                "wiki_dir": ("Wiki フォルダ", self.wiki_dir, self.sources["wiki_dir"]),
                "test_request": ("疎通確認のダミー依頼", ("置く" if self.test_request else "置かない")
                                 if self.sync is not None else "同期先が未定のため置けない", ""),
                "today": ("「今日」", TODAY_MODES[self.today], self.sources["today"]),
                "archive_shared": ("Git共有する原文", ", ".join(self.archive_shared) or "なし（すべて非共有）",
                                   self.sources["archive_shared"]),
                "archive_sources": ("原文保管するソース", ", ".join(self.archive_sources) or "なし（写さない）", ""),
                "raw_cleanup": ("生データの退避", RAW_CLEANUP_MODES[self.raw_cleanup]
                                if self.teams_raw or self.mail_raw else "生データの指定が無いため使わない",
                                self.sources["raw_cleanup"] if self.teams_raw or self.mail_raw else ""),
            }
            print("\n設定内容")
            for number, key in enumerate(ITEMS, 1):
                label, value, source = rows[key]
                print(f"  {number:>2}. {label}: {value}{f'（{source}）' if source else ''}")
            if self.today == "on":
                print(f"  「今日」を止めるときは、{item('today')} で 0 を選ぶか、"
                      f"{(self.hub / GOALIE_CONFIG).as_posix()} の today_pilot.enabled を false にします。")
            for root, hook in self.existing_goalie_hooks():
                print(f'  既存フック: {hook.as_posix()}（上書きしません）。実行を再開する前に内容を確認し、'
                      f'新しい統合プラグインを有効にする前にこのファイルの Goalie フックの登録を外します。')
            if self.dagu == self.dagu_dags and not self.read_only:
                print(f"  Dagu が動いている場合、{item('dagu')} に置いた DAG はすぐに定期実行されます。")
            if not supports_proposal_sync(self.hub) and not self.make_workspace:
                print(f"  ! ハブに読めない目標の state.json があるため、ワークスペースにできません。{WORKSPACE_ONLY}は使えません。")
            action = "確認" if self.args.check else "設定"
            answer = input(f"Enter: この内容で{action} / 番号: 変更 / q: 中止 > ").strip().lower()
            if not answer:
                if vault is None:
                    print(f"Obsidian の vault を {item('obsidian')} で選んでください。")
                    continue
                return True
            if answer == "q":
                return False
            key = ITEMS[int(answer) - 1] if answer.isdecimal() and 1 <= int(answer) <= len(ITEMS) else None
            if key is None:
                print(f"Enter、1 から {len(ITEMS)} の番号、q のいずれかを入力してください。")
            else:
                self.change(key)

    def change(self, key: str) -> None:
        """確認画面で選んだ項目を変える。"""
        if key == "root_dir":
            self.pick("root_dir", "ルートフォルダ")
        elif key == "hub":
            self.pick("hub", "ハブフォルダ")
        elif key == "sync":
            self.pick("sync", "SharePoint の同期先", self.sync_candidates, "未定にする")
        elif key == "dagu":
            self.pick("dagu", "Dagu の DAG フォルダ", [self.dagu_dags] if self.dagu_dags else [])
        elif key == "obsidian":
            self.pick("obsidian", "Obsidian の vault",
                      [path for path, _ in detect_obsidian_vaults(obsidian_settings_path(self.home))])
        elif key == "routines":
            self.pick("routines", "業務係ワークスペース", [self.root / "routines"], "使わない")
        elif key == "intake":
            self.pick("intake", "情報インテークのルート", self.intake_candidates)
        elif key == "intake_me":
            self.pick_names("intake_me", "本人の呼び名（Teams の表示名・メンション名など）")
        elif key == "intake_allow":
            self.pick_names("intake_allow", "原文を写すチャンネル（例 teams/general、mail/inbox。0 ですべて）")
        elif key == "feed":
            self.pick_feed()
        elif key == "today":
            self.pick_today()
        elif key == "raw_cleanup":
            self.pick_raw_cleanup()
        elif key == "archive_shared":
            self.pick_names("archive_shared", "Git共有する原文（source:channel のパターン。例 teams:teams/開発/*、未指定は全件非共有）")
            if key in self.picked_names:
                try:
                    intake_archive.shared_patterns(self.picked_names[key])
                except ValueError as error:
                    print(error)
                    del self.picked_names[key]
        elif key == "archive_sources":
            self.pick_names("archive_sources", "原文保管するソース（例 teams,mail,slack）")
        elif key == "teams_raw":
            self.pick("teams_raw", "Teams の生データの inbox（goalie の inbox の外）", (), "使わない")
        elif key == "mail_raw":
            self.pick("mail_raw", "Outlook のメールをテキストで置いたフォルダ（goalie の inbox の外）", (), "使わない")
        elif key == "meetings_raw":
            self.pick("meetings_raw", "PAD の Teams 会議 JSON フォルダ（非共有・情報インテークの外）", (), "使わない")
        elif key == "artifacts":
            self.pick("artifacts", "成果物フォルダ", [self.root / "artifacts"])
        elif key == "roots":
            self.pick_roots()
        elif key == "stay":
            self.pick_stay()
        elif key == "wiki_dir":
            self.pick_wiki()
        elif self.sync is None:
            print(f"ダミー依頼は同期先の inbox に置きます。先に {item('sync')} で同期先を選んでください。")
        else:
            self.test_request = not self.test_request

    def stay_label(self) -> str:
        if self.stay == 0:
            return "待たない（15 分間隔で起動する場合）"
        if self.stay == 50:
            return "50 分まで待つ（1 時間間隔で起動する場合）"
        return f"{self.stay} 分まで待つ"

    def pick_stay(self) -> None:
        answer = input("Copilot の待機（分。0: 待たない・15 分間隔で起動する場合、50: 1 時間間隔で起動する場合、"
                       "Enter: 変更しない） > ").strip()
        if answer.isdecimal():
            self.picked_stay = int(answer)
        elif answer:
            print("0 以上の分数を入力してください。")

    def pick_wiki(self) -> None:
        answer = input(f"vault 内の Wiki フォルダ（既定 {DEFAULT_WIKI_DIR}、Enter: 変更しない） > ").strip().strip('"')
        if answer:
            error = wiki_dir_error(answer)
            if error:
                print(error)
            else:
                self.picked_wiki = answer

    def pick_roots(self) -> None:
        if self.sources.get("roots") == "targets.json":
            print("探索ルートは targets.json の auto_routing.roots の値を使っています。変えるときは targets.json を編集します。")
            return
        answer = input("探索ルート（; 区切りで複数、Enter: 変更しない） > ").strip()
        roots = [part.strip().strip('"') for part in answer.split(";")]
        roots = [root for root in roots if root]
        if not roots:
            return
        relative = [root for root in roots if not Path(root).expanduser().is_absolute()]
        if relative:
            print(f"探索ルートは絶対パスで入力してください（{', '.join(relative)}）。")
        else:
            self.picked_roots = roots

    def pick(self, key: str, label: str, candidates=(), none_label: str = "") -> None:
        for number, path in enumerate(candidates, 1):
            print(f"  {number}. {path.as_posix()}")
        if none_label:
            print(f"  0. {none_label}")
        hint = "番号またはパス" if candidates or none_label else "パス"
        # エクスプローラーの「パスのコピー」は引用符を付ける。
        answer = input(f"{label}（{hint}、Enter: 変更しない） > ").strip().strip('"')
        if answer == "0" and none_label:
            self.picked[key] = None
        elif answer.isdecimal() and 1 <= int(answer) <= len(candidates):
            self.picked[key] = str(candidates[int(answer) - 1])
        elif answer.isdecimal():
            print("表示された番号かパスを入力してください。")
        elif answer:
            self.picked[key] = answer

    def pick_names(self, key: str, label: str) -> None:
        answer = input(f"{label}（カンマ区切り、0: 使わない、Enter: 変更しない） > ").strip()
        if answer == "0":
            self.picked_names[key] = []
        elif answer:
            try:
                self.picked_names[key] = split_names(answer)
            except ValueError as error:
                print(error)

    def pick_feed(self) -> None:
        answer = input("出来事のフィード（1: 使う、0: 使わない、Enter: 変更しない） > ").strip()
        if answer in FEED_ANSWERS:
            self.picked_feed = FEED_ANSWERS[answer]
        elif answer:
            print("1 か 0 を入力してください。")

    def pick_raw_cleanup(self) -> None:
        answer = input("生データの退避（1: 候補だけ記録、2: 移す、0: しない、Enter: 変更しない） > ").strip()
        if answer in RAW_CLEANUP_ANSWERS:
            self.picked_raw_cleanup = RAW_CLEANUP_ANSWERS[answer]
        elif answer:
            print("1、2、0 のいずれかを入力してください。")

    def pick_today(self) -> None:
        answer = input("「今日」（1: 使う、0: 使わない、Enter: 変更しない） > ").strip()
        if answer in FEED_ANSWERS:
            self.picked_today = FEED_ANSWERS[answer]
        elif answer:
            print("1 か 0 を入力してください。")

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
            self.note(f"状態ファイルを読めないため診断からやり直します ({self.state_path})", alert=True)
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

    def note(self, message: str, alert: bool = False) -> None:
        """詳細はレポートに残し、対処が要ることだけをその場で画面に出す。"""
        if alert:
            print(f"  ! {message}")
        self.lines.append(f"  - {message}")

    def show_steps(self, label: str, steps) -> None:
        """人の手作業の手順を番号付きでレポートに残す。"""
        for number, text in enumerate(steps, 1):
            self.note(f"{label} {number}. {text}")

    def todo(self, title: str, label: str = "", steps=()) -> None:
        """人の手作業を最後の「残りの作業」に並べる。途中では待たない。"""
        self.show_steps(label, steps)
        self.remaining.append(title)

    def save_state(self) -> None:
        self.runner.write_export_json(self.state_path, {
            "settings": self.settings, "completed": self.completed, "generated": self.generated,
        })

    def step(self, title, action) -> None:
        offset = len(self.lines)
        try:
            status = action()
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            self.failed = True
            status = "要確認"
            self.note(str(error), alert=True)
        self.lines.insert(offset, f"- [{'x' if status == '済' else ' '}] {title}（{status}）")
        print(f"[{status}] {title}")

    def configured(self, key: str, value, ready: bool, action) -> str:
        if self.read_only:
            if ready:
                return "済"
            return "未設定"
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

    def run_goalie(self, *arguments: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [str(self.python), "-B", str(self.goalie_path), *arguments],
            capture_output=True, encoding="utf-8", errors="replace",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )

    def goalie(self, *arguments: str) -> str:
        result = self.run_goalie(*arguments)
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
            self.todo("Dagu を入れてウィザードを再実行する", "Dagu の入手", (
                "公式の配布元 https://github.com/dagu-org/dagu/releases から OS 用のバイナリを入手します。",
                "PATH に追加し、新しい端末で dagu version を確認してから、ウィザードを再実行します。",
            ))
        if missing:
            self.note(f"goalie のファイルが足りません ({', '.join(path.name for path in missing)})。", alert=True)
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

        convert = self.make_workspace
        if convert:
            self.note(f"ハブをワークスペースにします（goalie goal init --workspace と同じ。既存の policy.json はそのまま）。{WORKSPACE_ONLY}が使えます。")
        elif not supports_proposal_sync(self.hub):
            self.note(f"ハブに読めない目標の state.json があるため、ワークスペースにできません。{WORKSPACE_ONLY}は使えません。"
                      "state.json を直すか別のハブを選んで再実行します。", alert=True)

        def create():
            self.runner.ensure_box(self.box)
            with self.runner.result_export_lock(self.box / self.runner.TARGETS_LOCK, blocking=True):
                current = read_object(targets, {})
                if "targets" not in current:
                    if targets.is_symlink():
                        raise ValueError(f"targets.json のシンボリックリンクを確認してください ({targets})")
                    self.runner.save_targets(self.box, {**current, "targets": {}})
            # 以前の「ワークスペースにしない」の記録は使わない。
            self.settings.pop("workspace", None)
            if convert:
                name = self.hub.name if re.fullmatch(r"[^\s【】]{1,40}", self.hub.name) else "hub"
                self.goalie("goal", "init", "--dir", str(self.hub), "--name", name, "--workspace")
                self.note(f"ハブをワークスペースにしました（名前 {name}）。")

        ready = ("targets" in data and all((self.box / name).is_dir() for name in QUEUE_DIRS)
                 and not convert)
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
        root = self.intake_root
        self.note(f"情報インテークのルート {root}（{self.sources['intake']}）を {layout.rel(self.hub, 'intake.json').as_posix()} に記録します。")
        self.note("ルート配下のフォルダ名と深さは自由で、取り込み DAG が自分のフォルダを作ります。依頼受付の inbox/ とは別経路です。")
        self.note("索引と処理済みの状態は goalie の内部に持ちます。既存の info-store フォルダは触りません。")
        # Git 管理する Vault と Wiki の両方で効くよう、各ルートの相対規則にする。
        privacy_rules = {root: intake.INBOX_IGNORE}
        for place, rules in ((self.knowledge_wiki, intake.WIKI_IGNORE),
                             (self.knowledge_wiki / "private" if self.knowledge_wiki else None, intake.INBOX_IGNORE),
                             (self.vault, intake.MIXED_VAULT_IGNORE),
                             (self.hub, intake.MIXED_HUB_IGNORE)):
            if place is not None:
                privacy_rules[place] = privacy_rules.get(place, ()) + rules
        privacy_ready = all(before == after for _, before, after in (
            intake.gitignore_content(place, rules) for place, rules in privacy_rules.items()))
        self.note("Git 除外: 情報インテークは全件を除外します。原文保管は設定した共有パターンだけ Wiki/sources/、"
                  "その他は Wiki/private/sources/ に保管します。Teams チャットは常に非共有です。"
                  "私的な内容が混ざる agent/・ハブの台帳・退避先も除外します。")
        self.note("既に Git で追跡・コミットしたデータは自動削除しません。同期前に索引・履歴を確認し、"
                  "チャットから作った Wiki の要約や知識、生データも共有可能か確認してください。")
        self.note("過去分を保管するには teams_adapter.py --dir <ハブ> --src <過去のフォルダ> --status done を一度実行します。"
                  "現在の生データとは別に指定し、許可済みチャンネルは次の原文保管で写します。")
        self.note(f"取り込み DAG の雛形は {DAG_TEMPLATES / 'intake-crawler.example.yaml'} です（未検証）。")
        try:
            current = intake.read_root(self.hub)
        except ValueError:
            current = None

        policy = self.hub / "policy.json"
        sync = supports_proposal_sync(self.hub)
        feed = self.feed_plan(sync)
        feeding = feed == "on"
        enable = (bool(self.intake_me) or feeding) and sync
        missing = enable and (policy.is_symlink() or not policy.is_file())
        pending = harvest = False
        if missing:
            self.note(f"{policy} が無いため、harvest の情報インテーク（info_intake）は未設定です。", alert=True)
        else:
            data = read_object(policy) if (enable or feed) and policy.is_file() and not policy.is_symlink() else {}
            if enable:
                pending = not self.intake_collector_enabled(data)
                if pending:
                    self.note(f"{policy} の discovery.enabled と discovery.collectors.info_intake.enabled を true にします。"
                              + ("出来事ノートから作った提案の出典を照合するのに使います。" if feeding
                                 else "印の付いた項目を harvest が提案の材料として拾います。"))
                    self.note("discovery.enabled を true にすると、無効にしていない既定の収集元（goalie・plans・skill_feedback）も動きます。")
            if feed:
                harvest = self.harvest_stopped(data) != (feed == "on")
                if harvest and feed == "on":
                    self.note(f"{policy} の discovery.collectors.info_intake.harvest を false にし、"
                              "朝の候補収集（harvest）が情報インテークを拾わないようにします。同じ出来事が朝にもう一度提案になるのを防ぎます。")
                elif harvest:
                    self.note(f"{policy} の discovery.collectors.info_intake.harvest を外し、朝の候補収集（harvest）が"
                              "情報インテークをまた拾うようにします。")
        obsidian = layout.place(self.hub, "obsidian.json")
        switch = bool(feed) and self.feed_enabled(obsidian) != feeding

        def create():
            if feed or self.sources.get("feed") != "既定":
                # 再実行と goalie system drift が同じ選択を使えるように残す（選んだものは使える条件が揃う前でも残す。
                # 既定の「使う」は、実際に反映したときだけ残す）。
                self.settings["feed"] = self.feed
            root.mkdir(parents=True, exist_ok=True)
            tracked = False
            for place, rules in privacy_rules.items():
                intake.ensure_gitignore(place, rules)
                if intake.tracked_ignored(place):
                    tracked = True
                    self.note(f"{place} に除外対象で既に Git 追跡中のファイルがあります。"
                              "Git 同期前に索引と履歴を確認してください（自動削除しません）。", alert=True)
            if current != root:
                intake.write_root(self.hub, root)
            if pending or harvest:
                with self.runner.result_export_lock(self.box / self.runner.TARGETS_LOCK, blocking=True):
                    data = read_object(policy)
                    if pending:
                        discovery = data.setdefault("discovery", {})
                        discovery["enabled"] = True
                        discovery.setdefault("collectors", {}).setdefault("info_intake", {})["enabled"] = True
                    self.intake_collector_enabled(data)
                    if harvest:
                        collector = data.setdefault("discovery", {}).setdefault("collectors", {}).setdefault(
                            "info_intake", {})
                        if feed == "on":
                            collector["harvest"] = False
                        else:
                            collector.pop("harvest", None)
                    self.runner.write_export_json(policy, data)
            if switch:
                if not obsidian.is_file() or obsidian.is_symlink():
                    self.note(f"{obsidian} が無いため、出来事のフィードは未設定です。Obsidian の vault を設定して再実行します。",
                              alert=True)
                    return "未設定"
                config = read_object(obsidian)
                section = config.setdefault("feed", {})
                if not isinstance(section, dict):
                    raise ValueError("obsidian.json の feed はオブジェクトにしてください")
                section["intake"] = feeding
                self.runner.write_export_json(obsidian, config)
            # policy.json が無くても、出来事のフィードの切り替え（obsidian.json）は済ませてから未設定と返す。
            return "要確認" if tracked else ("未設定" if missing else None)

        ready = root.is_dir() and current == root and not missing and not pending and not harvest and not switch and privacy_ready
        return self.configured("information_intake", str(root), ready, create)

    def feed_plan(self, sync: bool) -> str:
        """出来事のフィードの選択を、使える条件と今の設定に照らして説明し、反映する値を返す。"""
        if not sync:
            if self.feed != "off" and not self.make_workspace:
                self.note("ハブをワークスペースにできないため、出来事のフィードは使えません。", alert=True)
            return ""
        if self.feed == "off":
            self.note("出来事のフィードは使いません（obsidian.json の feed.intake を false にします）。")
            return "off"
        self.note("出来事のフィードを使います。毎分の Dagu（依頼の巡回）の obsidian ステップが、情報インテークの新着を"
                  " Obsidian の feed/ に出来事ノートとして出し、「提案を作る」を押した出来事だけを提案の下書きに回します。")
        self.note("下書きはハブの Copilot 自動実行（job next）が書き、ideas/ に提案ノートとして出ます。"
                  "1 日の下書きの上限などは obsidian.json の feed で変えられます。")
        if not self.intake_me:
            self.note(f"本人の呼び名（確認画面の {item('intake_me')}）が無いと印付けをしないため、出来事の方向性は"
                      "期限と再発だけから付きます。")
        return self.feed

    @staticmethod
    def feed_enabled(path: Path) -> bool:
        config = read_object(path, {}) if path.is_file() and not path.is_symlink() else {}
        section = config.get("feed", {})
        if not isinstance(section, dict):
            raise ValueError("obsidian.json の feed はオブジェクトにしてください")
        return section.get("intake") is True

    @staticmethod
    def harvest_stopped(data: dict) -> bool:
        """朝の候補収集（harvest）が情報インテークを拾わない設定か。"""
        Wizard.intake_collector_enabled(data)
        return data.get("discovery", {}).get("collectors", {}).get("info_intake", {}).get("harvest") is False

    @staticmethod
    def intake_collector_enabled(data: dict) -> bool:
        discovery = data.get("discovery", {})
        if not isinstance(discovery, dict):
            raise ValueError("policy.json の discovery はオブジェクトにしてください")
        collectors = discovery.get("collectors", {})
        if not isinstance(collectors, dict):
            raise ValueError("policy.json の discovery.collectors はオブジェクトにしてください")
        collector = collectors.get("info_intake", {})
        if not isinstance(collector, dict):
            raise ValueError("policy.json の discovery.collectors.info_intake はオブジェクトにしてください")
        return discovery.get("enabled") is True and collector.get("enabled") is True

    @property
    def statemachines(self) -> Path:
        return (self.routine_folder or self.root / "routines") / ".statemachine"

    def routes(self) -> str:
        file = self.box / "targets.json"
        config = read_object(file, {}).get("auto_routing", {})
        if not isinstance(config, dict):
            raise ValueError("auto_routing はオブジェクトにしてください")
        requested = list(dict.fromkeys(str(path_for(item)) for item in self.requested_roots))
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
        if self.read_only:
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

    def select_tools(self) -> None:
        """goalie と change-watch は、いつもルート配下に置く。"""
        launcher = "change-watch.pyz" if self.windows else "change-watch"
        self.change_watch = self.root / "tools/change-watch" / launcher
        self.goalie_path = self.root / "tools/goalie/goalie.py"
        self.note(f"change-watch {self.change_watch.as_posix()}。")
        self.note(f"goalie {self.goalie_path.as_posix()}。")

    def goalie_setup(self) -> str:
        directory = self.goalie_path.parent
        modules = [directory / name for name in GOALIE_MODULES if name != "goalie.py"]
        modules.insert(0, self.goalie_path)
        missing = [path for path in modules if not path.is_file()]
        assets = HERE / "setup_assets"
        if assets.is_symlink() or not assets.is_dir():
            raise ValueError(f"コピー元の setup_assets フォルダを確認してください ({assets})")
        # ウィザードが配置したコピーを、コピー元と違えば更新する。ルートがリポジトリで、
        # コピー元と同じフォルダを指すときは触らない。
        refresh = directory.resolve() != HERE

        def refreshed(source: Path, target: Path, label: str) -> bool:
            """配置済みのファイルがコピー元と違えば更新する（read_only では予定だけ記録する）。"""
            if not refresh or target.is_symlink() or same_bytes(source, target):
                return False
            if self.read_only:
                missing.append(target)
                self.note(f"{label}を新しい内容に更新します ({target})。")
            else:
                replace_copy(source, target)
                self.note(f"{label}を新しい内容に更新しました ({target})。")
            return True

        for module in modules:
            if module.is_file():
                if not refreshed(HERE / module.name, module, "モジュール"):
                    self.note(f"既存のモジュールを再利用します ({module})。")
            elif self.read_only:
                self.note(f"モジュールをコピーします ({module})。")
            else:
                directory.mkdir(parents=True, exist_ok=True)
                copied = copy_missing(HERE / module.name, module)
                self.note(f"{'モジュールをコピーしました' if copied else '既存のモジュールを再利用します'} ({module})。")

        def copy_assets(source: Path, target: Path) -> None:
            if target.is_symlink():
                raise ValueError(f"コピー先がシンボリックリンクです ({target})")
            if source.is_dir():
                for child in sorted(source.iterdir()):
                    if not child.is_symlink() and child.name != "__pycache__":
                        copy_assets(child, target / child.name)
            elif not source.is_file() or source.suffix == ".pyc":
                return
            elif target.is_file():
                refreshed(source, target, "初期設定用ファイル")
            else:
                if self.read_only:
                    missing.append(target)
                    self.note(f"初期設定用ファイルをコピーします ({target})。")
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    copy_missing(source, target)

        copy_assets(assets, directory / assets.name)
        if self.read_only:
            return "未設定" if missing else "済"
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
            if path.is_symlink() or path.exists():
                raise ValueError(f"change-watch のファイルを確認してください ({path})")
            if self.windows:
                wrapper = path.with_suffix(".cmd")
                if wrapper.exists() or wrapper.is_symlink():
                    raise ValueError(f"既存のランチャーを保持しました。change-watch.pyz の場所を指定してください ({wrapper})")
            require_sources(
                "change-watch のインストーラー", (CHANGE_WATCH / "install.py",),
                "tools/change-watch も含めて取得してから再実行してください。",
            )
            if self.read_only:
                self.note(f"change-watch をインストールします ({path})。")
                return "未設定"
            command = [str(self.python), "-B", str(CHANGE_WATCH / "install.py"),
                       "install", "--dir", str(path.parent), "--no-dags"]
            # PATH の python3 は別の版のことがある。#! に書けない空白入りや長いパスは PATH に任せる。
            if self.windows or (" " not in str(self.python) and len(str(self.python)) < 120):
                command += ["--python", str(self.python)]
            result = subprocess.run(
                command,
                capture_output=True, encoding="utf-8", errors="replace",
                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            )
            if result.returncode or not path.is_file():
                raise ValueError(f"change-watch のインストールに失敗しました ({result.stderr.strip() or result.stdout.strip()})")
            self.note(f"change-watch をインストールしました ({path})。")
            return "済"

        if self.read_only:
            return install_or_reuse()
        with self.runner.result_export_lock(path.parent / ".setup.lock", blocking=True):
            return install_or_reuse()

    def sync_setup(self) -> str:
        self.note_external("SharePoint の同期フォルダ", self.sync_path)
        folders = [self.sync_path / name for name in SYNC_DIRS]
        self.show_steps("同期フォルダ", (
            "SharePoint サイトでドキュメント ライブラリを作り、ライブラリの「同期」から OneDrive に登録します。",
            "同期する Windows ユーザーは、エクスプローラーで同期フォルダの「このデバイス上で常に保持する」を選びます。",
        ))
        if self.sync is None:
            self.todo("SharePoint のライブラリを OneDrive で同期し、ウィザードを再実行して同期先を選ぶ")
            if self.sync_path != self.root / "sync":
                # 同期の登録より先にフォルダを作ると OneDrive の同期先と食い違う。
                self.note(f"同期フォルダを確認できません ({self.sync_path})。OneDrive で同期してから再実行します。", alert=True)
                return "手動"
            self.note(f"仮の同期先 {self.sync_path} を使います。実際の同期先を確認画面の {item('sync')} で選んでから DAG を登録します。")
        self.note(f"{self.sync_path} に {', '.join(SYNC_DIRS)} を用意します。")

        def create():
            for folder in folders:
                folder.mkdir(parents=True, exist_ok=True)

        key = "sync" if self.sync is not None else "sync_placeholder"
        status = self.configured(key, str(self.sync_path), all(p.is_dir() for p in folders), create)
        return status if self.sync is not None else "手動"

    def artifact_setup(self) -> str:
        self.note_external("成果物フォルダ", self.artifacts)
        self.note(f"成果物フォルダ {self.artifacts} を用意します。")
        return self.configured("artifacts", str(self.artifacts), self.artifacts.is_dir(),
                               lambda: self.artifacts.mkdir(parents=True, exist_ok=True))

    def unedited(self, path: Path) -> bool:
        """ウィザードが書いたままのファイルか。記録がないものは手編集として扱う。"""
        recorded = self.generated.get(str(path))
        if not isinstance(recorded, str) or path.is_symlink() or not path.is_file():
            return False
        try:
            return content_digest(path.read_text(encoding="utf-8-sig")) == recorded
        except UnicodeDecodeError:
            return False

    def generated_file(self, path: Path, content: str) -> str:
        if self.read_only:
            if generated_matches(path, content):
                return "済"
            if self.unedited(path):
                self.note(f"手編集のない {path} を新しい内容に更新します。")
            elif path.exists() or path.is_symlink():
                self.note(f"既存の {path} と差分があります。{path.name}.new などに保存します。")
            return "未設定"
        if not generated_matches(path, content) and self.unedited(path):
            replace_file(path, content)
            self.note(f"手編集のない {path} を新しい内容に更新しました。")
        actual = write_generated(path, content)
        if actual == path:
            self.generated[str(path)] = content_digest(content)
        else:
            self.note(f"既存の {path} を保持し、差分のある生成物を {actual} に保存しました。", alert=True)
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
            return "未設定"
        return status

    def apply_today(self) -> None:
        """「今日」を選び直したときは、手編集のある goalie.json でも today_pilot だけを書き換える。

        手編集のあるファイルは残して .new を作る決まりだが、止める選択が別ファイルに出るだけでは止まらないため。
        """
        path = self.hub / GOALIE_CONFIG
        if path.parent.resolve() != self.hub.resolve() / GOALIE_CONFIG.parent:
            raise ValueError("goalie.json の保存先にリンクは使えません")
        if self.sources["today"] not in ("変更", "指定") or not (path.exists() or path.is_symlink()):
            return
        try:
            if path.is_symlink():
                raise ValueError("シンボリックリンクです")
            data = read_object(path)
        except (OSError, ValueError, RecursionError) as error:
            self.note(f"{path} を書き換えられないため、「今日」の選択を反映していません ({error})。", alert=True)
            return
        # JSON numbers 0 and 1 compare equal to booleans in Python.
        current = json.dumps(data.get("today_pilot"), sort_keys=True)
        if current == json.dumps(self.today_block["today_pilot"], sort_keys=True):
            return
        unedited = self.unedited(path)
        content = json_text({**data, **self.today_block})
        replace_file(path, content)
        if unedited:
            self.generated[str(path)] = content_digest(content)
            self.save_state()
        self.note(f"{path} の today_pilot を書き換えました（ほかの項目はそのまま）。")

    def note_today(self) -> None:
        path = self.hub / GOALIE_CONFIG
        if self.today == "off":
            self.note(f"「今日」は使いません。使うときは確認画面の {item('today')} で 1 を選びます。")
            return
        self.note("「今日」を使います。agent-cycle の goalie vault today-sync が毎分 Vault の agent/today.md と依頼を同期します。候補作成は既定15分間隔です。本人の候補確認・採否は proposal、受付後の依頼は request が扱います。実機確認はこれからです。")
        self.note("既存環境ではウィザードを再実行し、更新後の DAG・プロンプト・設定を使います。手編集がある場合は元を残し、生成した .new と比較して必要な変更だけを反映します。")
        self.note("Copilot への自動受け渡しは別設定です。送ってよい取得元と Copilot の実行先を確認してから、"
                  "today_pilot.sources を絞り、today_pilot.copilot_dispatch を true にしてください。")
        self.note("元の会話を確認したら、Meta Bind が有効なノートで確認を記録してから OK を押します。取り消しもノートでできます。送信・コミットは本人のみです。")
        self.note("private_hub はハブを他人と共有していないという宣言です。共有しているハブでは止めてください。")
        self.note(f"全体を止めるときは、確認画面の {item('today')} で 0 を選ぶか、{path} の today_pilot.enabled を false にします。"
                  "Copilot だけ止めるには copilot_dispatch を false にします。未取得の依頼は保留され、着手済みの処理は止まりません。")

    def apply_archive_settings(self) -> None:
        """明示的に選んだ振り分けだけ、手編集した設定にも反映する。"""
        selected = {}
        if "archive_shared" in self.picked_names or self.args.archive_shared is not None:
            selected["archive_shared"] = self.archive_shared
        if "archive_sources" in self.picked_names or self.args.archive_sources is not None:
            selected["source"] = self.archive_sources
        path = self.hub / GOALIE_CONFIG
        if not selected or not path.is_file():
            return
        if path.is_symlink():
            raise ValueError("原文保管の設定ファイルにリンクは使えません")
        data = read_object(path)
        section = data.setdefault("intake", {})
        if not isinstance(section, dict):
            raise ValueError("goalie.json の intake はオブジェクトにしてください")
        if all(section.get(key) == value for key, value in selected.items()):
            return
        unedited = self.unedited(path)
        section.update(selected)
        content = json_text(data)
        replace_file(path, content)
        if unedited:
            self.generated[str(path)] = content_digest(content)
        self.note("原文の共有設定を反映しました（ほかの項目はそのまま）。")

    def dag_setup(self) -> str:
        if not self.read_only:
            self.apply_today()
            self.apply_archive_settings()
        directory = self.dagu
        if directory == self.dagu_dags and not self.watch_ready:
            directory = self.root / "dagu"
            if directory.resolve() == self.dagu_dags:
                self.note("仮置き先も Dagu の DAG フォルダです。change-watch 設定の確認が済むまで配置を保留します。", alert=True)
                return "要確認"
            self.note(f"change-watch 設定の確認が済むまで、DAG は Dagu に置かず {directory} に保存します。", alert=True)
        self.note_external("Dagu YAML の配置先", directory)
        dag = directory / "agent-cycle.yaml"
        batch = directory / "agent-batch.yaml"
        self.note(f"Dagu YAML {dag} と {batch}。")
        self.note("Dagu はこの 2 本です。agent-cycle は毎分、依頼の受付のあとに goalie run が Vault の同期・提案の採否・"
                  "巡回・結果の回収・滞留の点検を決まった順で行います。agent-batch は毎分 goalie batch を呼び、"
                  "取り込みや harvest などのバッチの段を、番が来たものから 1 件ずつ動かします。")
        self.note("既存環境の更新時は goalie.py、runner.py、personal_ops.py を同じ版にそろえてから DAG の変更を反映します。")
        settings = self.hub / GOALIE_CONFIG
        contents = {
            dag: render_dag(
                self.hub, self.sync_path, self.artifacts, self.config, self.change_watch,
                self.goalie_path, self.python, self.bridge,
            ),
            batch: render_batch_dag(self.hub, self.goalie_path, self.python),
        }
        if supports_proposal_sync(self.hub):
            self.note("goalie run が承認待ちの提案を outbox に書き出し、proposal-inbox の採否を取り込みます。"
                      "harvest は毎朝 8 時（6 時間以内に PC が起きていれば当日 1 回）に動きます。")
        elif self.make_workspace:
            self.note("ハブをワークスペースにした後、提案の同期と harvest を設定に入れます。")
        else:
            self.note("ハブをワークスペースにできないため、提案の同期と harvest は動かしません。")
        self.note(f"goalie の設定 {settings}（同期フォルダ・成果物・取り込み・harvest・番の規則）。")
        contents[settings] = self.goalie_config()
        old = self.old_dags(directory)
        names = "、".join(path.name for path in contents if path.suffix == ".yaml")
        self.note("Dagu の実行アカウントから Python と同期先へアクセスできることを確認します。")
        if directory == self.dagu_dags:
            self.note(f"{names} を Dagu の DAG フォルダに置きます。")
        else:
            self.todo(f"{directory.as_posix()} の {names} を Dagu に登録する", "Dagu", (
                f"同期フォルダと設定を確認してから、生成した YAML（{names}）を Dagu の DAG ディレクトリへ登録します。",
            ))
        submitted = self.box / "submitted.json"

        def create():
            directory.mkdir(parents=True, exist_ok=True)
            settings.parent.mkdir(parents=True, exist_ok=True)
            statuses = [self.generated_file(path, content) for path, content in contents.items()]
            create_file(submitted, "{}\n")
            if saved_today(self.hub):
                # 一度書いたことを残す。次に項目が無ければ、人が消したとみなして足し直さない。
                self.settings["today_pilot"] = self.today
            for path in old:
                path.unlink(missing_ok=True)
                self.generated.pop(str(path), None)
                self.note(f"手編集のない {path} を消しました（agent-batch の goalie batch が引き継ぎます）。")
            return "差分確認" if "差分確認" in statuses else "済"

        matches = all(generated_matches(path, content) for path, content in contents.items()) and not old
        if self.read_only and not matches:
            for path, content in contents.items():
                self.generated_file(path, content)
            status = "未設定"
        else:
            if not self.read_only:
                # goalie system drift が同じ DAG を作り直せるように、印付けと原文の保管の設定を残す。
                self.settings["intake_me"] = self.intake_me
                self.settings["intake_allow"] = self.intake_allow
                self.settings["archive_shared"] = self.archive_shared
                self.settings["archive_sources"] = self.archive_sources
                self.settings["raw_cleanup"] = self.raw_cleanup
                for key in ("teams_raw", "mail_raw", "meetings_raw"):
                    if getattr(self, key) is not None:
                        self.settings[key] = str(getattr(self, key))
                    else:
                        self.settings.pop(key, None)
                if self.knowledge_wiki is not None:
                    self.settings["intake_wiki"] = str(self.knowledge_wiki)
                else:
                    self.settings.pop("intake_wiki", None)
            status = self.configured("dagu", str(directory), matches and submitted.is_file(), create)
        return status

    def old_dags(self, directory: Path) -> list[Path]:
        """前は別の DAG だった取り込み・印付け・原文の保管・harvest。手編集の無いものだけ消す。"""
        removable = []
        for name in OLD_DAGS:
            for folder in dict.fromkeys(f for f in (directory, self.dagu_dags, self.root / "dagu") if f):
                path = folder / name
                if not path.exists() and not path.is_symlink():
                    continue
                if self.unedited(path):
                    removable.append(path)
                    if self.read_only:
                        self.note(f"手編集のない {path} を消します（agent-batch の goalie batch が引き継ぎます）。")
                else:
                    self.note(f"{path} は手編集があるため残します。agent-batch と同じ仕事を二重に動かすので、"
                              "Dagu から外してください。", alert=True)
        return removable

    def goalie_config(self) -> str:
        """取り込み（アダプタ）・印付け・原文の保管の設定を含めた goalie.json。"""
        raws = {}
        for key, label in (("teams_raw", "Teams の生データ"), ("mail_raw", "メールのフォルダ"), ("meetings_raw", "Teams 会議 JSON")):
            raw = getattr(self, key)
            if raw is None:
                continue
            if raw.resolve().is_relative_to(self.intake_root.resolve()) or \
                    self.intake_root.resolve().is_relative_to(raw.resolve()):
                self.note(f"{label} {raw.as_posix()} が情報インテークのルートと重なるため、取り込みません。"
                          f"goalie の inbox の外に置き、確認画面の {item(key)} で指定し直してください。", alert=True)
            else:
                raws[key] = raw
        if not raws:
            self.note(f"取り込みは、確認画面の {item('teams_raw')} で Teams の生データの inbox か、"
                      f"{item('mail_raw')} でメールのフォルダ、{item('meetings_raw')} で Teams 会議 JSON を指定すると動きます。")
        else:
            names = "・".join(label for key, label in (("teams_raw", "Teams の生データ"), ("mail_raw", "メールのフォルダ"), ("meetings_raw", "Teams 会議 JSON"))
                             if key in raws)
            self.note(f"取り込み（5 分ごと）: {names}を読み、共通形式の項目にして情報インテークに書きます"
                      "（元のファイルは書き換えません）。")
        if "meetings_raw" in raws:
            self.note("会議 JSON は常に非共有原文です。原文保管するソースに teams-meeting を加えてください。"
                      "フィードの要約・提案で Copilot に渡す場合は社内の許可範囲を確認してください。")
        if not self.intake_me:
            self.note(f"印付けは、確認画面の {item('intake_me')} で本人の呼び名を指定すると動きます。")
        elif not supports_proposal_sync(self.hub):
            self.note("印付けは、ハブがワークスペースになってから動きます。")
        else:
            self.note(f"印付け（取り込みと同じ回）: 呼び名 {', '.join(self.intake_me)} への担当・期限・返信待ちを"
                      "Copilot が判定し、情報インテークの Markdown に印を付けます。")
        wiki = self.knowledge_wiki
        if wiki is not None:
            if not self.archive_sources:
                self.note(f"原文の保管: 保管するソースが無いため、何も写しません（確認画面の {item('archive_sources')}）。")
            else:
                where = f"チャンネル {', '.join(self.intake_allow)}" if self.intake_allow else "すべてのチャンネル"
                self.note(f"原文の保管（取り込みと同じ回）: {where} の原文（{', '.join(self.archive_sources)}）を"
                          f" {wiki.as_posix()} の sources/（共有）か private/sources/（非共有）に、スレッドごと、"
                          "チャットは 1 か月ごとに写します。共有するのは確認画面の"
                          f" {item('archive_shared')} に合うものだけです。")
        if self.teams_raw or self.mail_raw:
            if self.raw_cleanup == "dry-run":
                self.note(f"生データの退避: 候補だけ {(self.hub / '.goalie/raw-cleanup.json').as_posix()} に記録します。"
                          f"移すときは確認画面の {item('raw_cleanup')} で「移す」を選びます。")
            elif self.raw_cleanup == "move":
                self.note("生データの退避: アーカイブ済みで 30 日たった Teams の書き出し・メールを、ハブの raw-old/ へ移します"
                          "（消しません。raw_cleanup.py restore で戻せます）。元のフォルダを読むほかのツールからは見えなくなります。")
        self.note_today()
        try:
            previous = json.loads((self.hub / GOALIE_CONFIG).read_text(encoding="utf-8-sig")).get("feed_triage")
        except (OSError, ValueError, AttributeError):
            previous = None
        return render_goalie_config(self.hub, self.sync_path, self.artifacts, teams_raw=raws.get("teams_raw"),
                                    mail_raw=raws.get("mail_raw"), meetings_raw=raws.get("meetings_raw"), names=self.intake_me, wiki=wiki,
                                    channels=self.intake_allow, feed=self.feed, today=self.today_block,
                                    archive_shared=self.archive_shared, archive_sources=self.archive_sources,
                                    raw_cleanup=self.raw_cleanup, shared_confirmed=self.shared_confirmed,
                                    previous_triage=previous if isinstance(previous, dict) else None)

    def resolve_knowledge_wiki(self) -> None:
        """原文の保管先。スキルと同じ vault の Wiki（既定 llm-wiki/）を使う。"""
        offset = len(self.lines)
        try:
            vault = self.select_obsidian_vault()
            wiki = obsidian_wiki_path(vault, self.wiki_dir) if vault else None
        except ValueError:
            vault = wiki = None
        self.vault = vault
        # vault の検出結果はスキルのインストールで記録する。
        del self.lines[offset:]
        if wiki is not None:
            intake_root = self.intake_root.resolve()
            if wiki.resolve().is_relative_to(intake_root) or intake_root.is_relative_to(wiki.resolve()):
                self.note(f"Wiki {wiki} と情報インテークのルートが重なるため、原文の保管の DAG は生成しません。", alert=True)
                wiki = None
        self.knowledge_wiki = wiki

    def copilot(self) -> str:
        stay = self.stay
        prompt = self.hub / "copilot-automation-prompt.txt"
        self.note(f"1 回の起動で待ち行列を連続処理します。異なる宛先は並列、同じ宛先は順番に実行し、次の依頼や宛先が空くのを起動から最大 {stay} 分まで待ちます。")
        self.show_steps("Copilot", (
            f"アプリでハブフォルダ {self.hub.as_posix()} をプロジェクトとして開きます。",
            "ローカル Automation を 1 つ作り、カスタム CRON でまず 15 分間隔（*/15 * * * *）を試します。分単位の指定が通るかは実機未確認です。",
            f"15 分間隔では待たない（0 分）、分単位の指定が通らなければ最短の 1 時間間隔で居座り（50 分）にします。今回の設定は {stay} 分です。違う場合はウィザードを再実行し、確認画面の {item('stay')} で間隔に合う待機を選びます。生成された {prompt.as_posix()} の内容をプロンプトに貼り付けます。",
            f"探索ルート {', '.join(self.roots)} 配下の宛先フォルダは、Git 管理外も含めてそれぞれ一度プロジェクトとして開きます。",
            f"プロンプトを作り直す場合は {self.python.as_posix()} -B {self.goalie_path.as_posix()} job prompt --dir {self.hub.as_posix()} --stay 0 を実行し、出力で自動実行のプロンプトを置き換えます。1 時間間隔なら --stay 0 を --stay 50 に変更します。",
        ))

        content = (self.goalie("job", "prompt", "--dir", str(self.hub), "--stay", str(stay))
                   if self.goalie_path.is_file() else None)
        self.prompt_text = content or ""

        def create():
            status = self.generated_file(
                prompt, content or self.goalie("job", "prompt", "--dir", str(self.hub), "--stay", str(stay)))
            self.settings["copilot_stay"] = stay
            return status

        ready = content is not None and generated_matches(prompt, content)
        status = self.configured("copilot", str(prompt), ready, create)
        self.todo(f"Copilot アプリでハブを開き、{prompt.as_posix()} の内容で自動実行を作る")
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
        elif self.make_workspace:
            self.note("提案採否のフローの手順は、ハブをワークスペースにした後のレポートに出します。")
        self.show_steps("復路", (
            f"SharePoint `outbox/<request_id>.result.json`（ローカル `{outbox.as_posix()}`）のファイル作成をトリガーにし、並列度を 1 にします。",
            "JSON の request_id、job_id、status、report、exported_at、任意の artifacts（name、path）を解析し、ファイル名と request_id を照合します。",
            f"SharePoint `inbox/<request_id>.json`（ローカル `{inbox.as_posix()}`）の request_id を照合し、元のチーム・チャンネル・投稿者を許可リストで確認します。",
            "SharePoint リストで一意な request_id の処理枠を作成します。元の team_id、channel_id、message_id を使って Teams に返信し、状態・報告と outbox の成果物リンクを添えます。成功後に sent と返信 ID を保存します。",
        ))
        self.note("運用通知は outbox/*.stuck.json の新規作成をトリガーに、type が goalie-queue-stuck、version が 1 の通知を処理します。notification_id で重複を抑え、許可した運用チャンネルへ状態・滞留時間・原因候補を投稿します。")
        self.todo("Power Automate のフローを作る")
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
        """使う vault。画面での変更、渡された値、前回の値、自動検出の順。無ければ None（確認画面で選ぶ）。"""
        if self.picked.get("obsidian"):
            vault = path_for(self.picked["obsidian"])
            if vault.is_dir():
                return vault
            self.note(f"Obsidian vault が見つかりません ({vault})。", alert=True)
            del self.picked["obsidian"]
        if self.args.obsidian_vault is not None:
            vault = path_for(self.args.obsidian_vault)
            if not vault.is_dir():
                raise ValueError(f"指定された Obsidian vault が見つかりません ({vault})")
            return vault
        saved = self.settings.get("obsidian")
        if isinstance(saved, str) and saved and path_for(saved).is_dir():
            return path_for(saved)
        vaults = detect_obsidian_vaults(obsidian_settings_path(self.home))
        for index, (vault, opened) in enumerate(vaults, 1):
            self.note(f"検出した Obsidian vault {index}. {vault}{'（開いている）' if opened else ''}")
        if not vaults:
            self.note(f"Obsidian vault が見つかりませんでした。確認画面の {item('obsidian')} で vault のパスを入力します。")
            return None
        return next((vault for vault, opened in vaults if opened), vaults[0][0])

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
            if name == "persona-use" and config.get("persona_home") and "backend" not in config:
                # Do not redirect an existing persona without copying its records.
                continue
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
        persona = configs.get("persona-use", {})
        obsidian = configs.get("obsidian-use", {})
        if persona.get("backend") == "obsidian" and obsidian.get("vault"):
            path = obsidian_wiki_path(path_for(obsidian["vault"]), obsidian.get("wiki_dir") or DEFAULT_WIKI_DIR) / "private/persona"
            if persona.get("persona_home") != str(path):
                persona["persona_home"] = str(path)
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
                self.note(f"{path} を読み込めないため保持します ({error})。", alert=True)
                return "要確認"
            ready = True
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
            persona = configs["persona-use"]
            if persona.get("backend") == "obsidian":
                folders.append(wiki / "private/persona")
            elif persona.get("persona_home"):
                self.note("既存のローカル persona-use は保持しています。移行するには開始メニューの Wiki の移行・保存先変更を使います。")
            if not preview:
                intake.ensure_gitignore(wiki, intake.WIKI_IGNORE)
                intake.ensure_gitignore(wiki / "private", intake.INBOX_IGNORE)
                intake.ensure_gitignore(wiki / "memory", intake.INBOX_IGNORE)
                if persona.get("backend") == "obsidian":
                    intake.ensure_gitignore(wiki / "private/persona", intake.INBOX_IGNORE)
                    intake.verify_private_git_path(wiki / "private/persona/profile.md")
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
                return "未設定"
            if changed:
                self.runner.write_export_json(path, data)
        return "済"

    def install_skills(self) -> str:
        source = REPO / ".github/skills"
        knowledge = self.root / "knowledge"
        vault = self.select_obsidian_vault()
        if vault is None:
            raise ValueError("Obsidian の vault を選んでください")
        preview = self.read_only
        skills = (*PERSONAL_SKILLS, "obsidian-use")
        wiki_dir = self.wiki_dir
        wiki = obsidian_wiki_path(vault, wiki_dir)
        if not preview:
            # 原文の保管の DAG と再実行が同じ Wiki フォルダを使えるように残す。
            self.settings["obsidian_wiki_dir"] = wiki_dir
        self.note(f"選んだ Obsidian 接続先{'（予定）' if preview else ''} {vault}。"
                  f"新規設定の書き込み先フォルダ {wiki}。")
        self.note("agent/ にフィード、提案、依頼、スレッドを用意します。同期対象外のローカル Vault を選び、機密は書かないでください。")
        self.note(".obsidian/ 配下に QuickAdd・Templater・ホットキー・プロパティ型・ブックマークの設定を"
                  "既存設定を優先して補います。未導入のプラグイン分はスキップします。")
        if not preview:
            import obsidian_frontend
            result = obsidian_frontend.install(self.hub, vault)
            self.note("Obsidian 雛形の更新（古い内容は .bak に退避） " + ("、".join(result["updated"]) or "なし"))
            self.note("Obsidian 設定の追加 " + ("、".join(result["written"]) or "なし"))
            self.note("Obsidian 設定のスキップ " + ("、".join(result["skipped"]) or "なし"))
        # store_root は、既存の backend=folder の設定を保持するときに使う。
        defaults = {
            "persona-use": {"backend": "obsidian", "persona_home": str(wiki / "private/persona")},
            "ltm-use": {"backend": "obsidian", "store_root": str(knowledge)},
            "wiki-use": {"backend": "obsidian", "store_root": str(knowledge)},
            "obsidian-use": {"vault": str(vault), "vault_name": vault.name, "wiki_dir": wiki_dir},
        }
        agents = (self.home / ".copilot", self.home / ".kiro")
        require_sources(
            "個人用スキルのコピー元", [source / name for name in skills],
            f"リポジトリの .github/skills（{', '.join(skills)}）も含めて取得してから再実行してください。",
        )
        persona = wiki / "private/persona"
        self.note(f"persona の新規設定の書き込み先フォルダ {persona}（非共有）。")
        self.note("フォルダセッションは persona-use で本人の嗜好、ltm-use で再利用できる手順・判断、wiki-use で概念や外部知識を検索・記録します。")
        for agent in agents:
            self.note(f"{', '.join(skills)} → {(agent / 'skills').as_posix()}。")
            self.note(f"{agent / 'skill-registry.json'} にナレッジ設定の不足分を補います。")
        ready = self.skill_directory(knowledge)
        registry_statuses = []
        for agent in agents:
            self.skill_directory(agent)
            skills_dir = agent / "skills"
            self.skill_directory(skills_dir)
            for name in skills:
                ready = self.copy_skill(source / name, skills_dir / name) and ready
            from wiki_migration import PERSONA_UPGRADES, LTM_UPGRADE
            persona_compatible = True
            for name, (flag, old_digest) in PERSONA_UPGRADES.items():
                if not persona_compatible:
                    break
                reader = Path("persona-use/scripts") / name
                status = upgrade_safe_reader(source / reader, skills_dir / reader, preview, flag, old_digest)
                if status == "要確認":
                    self.note(f"{skills_dir / reader} の Obsidian backend 対応を確認してください。既存の変更は保持します。", alert=True)
                    registry_statuses.append("要確認")
                    if name == "persona_utils.py":
                        persona_compatible = False
                elif status == "未設定":
                    ready = False
            ltm_reader = Path("ltm-use/scripts/store_backend.py")
            status = upgrade_safe_reader(source / ltm_reader, skills_dir / ltm_reader, preview, *LTM_UPGRADE)
            if status == "要確認":
                self.note(f"{skills_dir / ltm_reader} の個人記憶のGit除外対応を確認してください。手編集は保持します。", alert=True)
                registry_statuses.append("要確認")
            elif status == "未設定":
                ready = False
            if agent.name == ".copilot":
                for reader, flag, old_digest in (
                    (Path("persona-use/scripts/load_persona.py"), b"--read-only", PERSONA_LEGACY_READER),
                    (Path("wiki-use/scripts/wiki_query.py"), b"--no-graph", WIKI_LEGACY_READER),
                ):
                    status = upgrade_safe_reader(source / reader, skills_dir / reader, preview, flag, old_digest)
                    if status == "更新済":
                        self.note(f"{reader} の変更されていない旧版を安全な検索対応版へ更新しました。")
                    elif status == "要確認":
                        self.note(f"{skills_dir / reader} の {flag.decode()} 対応を確認してください。既存の変更は保持します。", alert=True)
                        self.todo(f"{source / reader} と比較し、{flag.decode()} 対応版を導入する")
                        registry_statuses.append("要確認")
                    elif status == "未設定":
                        ready = False
            registry_statuses.append(self.configure_skill_registry(agent / "skill-registry.json", defaults, preview))
        if "要確認" in registry_statuses:
            return "要確認"
        if self.read_only and (not ready or any(status != "済" for status in registry_statuses)):
            return "未設定"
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

    def save_choices(self) -> None:
        """確認画面で選んだ「使わない」も含めて、次回の既定値に残す。"""
        if self.routine_folder is None:
            self.note(f"業務係を使う場合は、確認画面の {item('routines')} で選びます。")
        if "routines" in self.picked and self.picked["routines"] is None:
            self.settings.pop("routines", None)
            self.completed.pop("routines", None)
        if self.picked.get("obsidian"):
            self.settings["obsidian"] = str(path_for(self.picked["obsidian"]))
        if self.picked:
            self.save_state()

    def routines(self) -> str:
        folder = self.routine_folder
        if folder is None:
            return "任意"
        self.note_external("業務係ワークスペース", folder)
        policy = folder / "policy.json"
        meta = folder / ".goalie"
        self.note(f"業務係 {folder} に policy.json とワークスペースの雛形を用意します。")
        self.note(f"{HERE / 'README.md'} の「定型業務を頼む（業務係）」「蓄積から次の仕事を見つける（Discovery）」を参照し、write_skills、承認範囲、Discovery の収集元を人が決めます。")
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
                self.goalie("goal", "init", "--dir", str(folder), "--name", "routines", "--workspace")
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
        self.todo(f"{policy.as_posix()} で業務係の権限と承認範囲を決める")
        return status

    @property
    def discipline_state(self) -> Path:
        # 既存の明示設定を優先し、稼働中の台帳・job 印を移動しない。
        data = read_object(self.box / "targets.json", {})
        cfg = data.get("discipline", {})
        if not isinstance(cfg, dict):
            raise ValueError("targets.json の discipline はオブジェクトにしてください")
        current = cfg.get("state_dir")
        if current is not None:
            if not isinstance(current, str) or not Path(current).is_absolute():
                raise ValueError("discipline.state_dir は絶対パスを指定してください")
            return Path(current)
        base = self.home / ("AppData/Local" if self.windows else ".local/state")
        state, old = base / "goalie", base / "hookpack"
        return old if not (state / "profile.json").is_file() and (old / "profile.json").is_file() else state

    def discipline(self) -> str:
        hook = self.goalie_path
        state = self.discipline_state
        profile = state / "profile.json"
        marketplace = state / "plugin-marketplace"
        targets = self.box / "targets.json"
        self.note(f"goalie policy hook を権限・作法フックの共通入口にします ({hook.as_posix()})。")
        self.note(f"状態フォルダ {state.as_posix()}（台帳・job 印・プロファイル）。{targets.as_posix()} の discipline.state_dir に記録します。")
        self.note("既存の作法フックの状態フォルダ・プロファイルはそのまま再利用し、移動しません。")
        self.note("作法の完了報告確認は最初は quiet で記録します。権限制御は別に判定します。")
        self.note(f"1 週間ほど結果の「作業の記録」を見てから、{profile.as_posix()} の packs.discipline.mode を active にすると、足りない完了報告を止めます。")
        self.show_steps("Goalie フック", (
            f"Copilot アプリで Customize → Plugins → 歯車 → マーケットプレイスの追加から {marketplace.as_posix()} を足します。",
            f"同じ画面で {DISCIPLINE_PLUGIN} を入れます（既存なら更新）。",
            "旧 hookpack-discipline と別の Goalie フックを登録済みなら無効化し、統合した goalie を1つだけ有効にします。",
        ))
        self.note("Copilot アプリでの開始時の注入・セッションの識別は実機では未検証です。Kiro CLI には未対応です。")
        files = discipline_files(self.python, hook, state)

        def state_dir_of(data: dict):
            config = data.get("discipline", {})
            if not isinstance(config, dict):
                raise ValueError("targets.json の discipline はオブジェクトにしてください")
            return config.get("state_dir")

        def create():
            if targets.is_symlink() or state.is_symlink() or profile.is_symlink():
                raise ValueError("targets.json とフックの状態フォルダ・profile.json にリンクは使えません")
            state.mkdir(parents=True, exist_ok=True)
            if create_file(profile, json_text(discipline_profile(self.home / ".copilot"))):
                self.note(f"プロファイルを作りました ({profile})。")
            else:
                self.note(f"既存のプロファイルを使います ({profile})。")
            statuses = []
            for path, content in files.items():
                path.parent.mkdir(parents=True, exist_ok=True)
                statuses.append(self.generated_file(path, content))
            with self.runner.result_export_lock(self.box / self.runner.TARGETS_LOCK, blocking=True):
                data = read_object(targets)
                current = state_dir_of(data)
                if current is None:
                    data["discipline"] = {**data.get("discipline", {}), "state_dir": str(state)}
                    self.runner.save_targets(self.box, data)
                elif Path(current) != state:
                    raise ValueError("discipline.state_dir が設定中に変更されたため再実行してください")
            return "差分確認" if "差分確認" in statuses else "済"

        current = state_dir_of(read_object(targets, {}))
        ready = (hook.is_file() and profile.is_file() and current == str(state)
                 and all(generated_matches(path, content) for path, content in files.items()))
        status = self.configured("discipline", str(state), ready, create)
        self.todo(f"Copilot アプリに {marketplace.as_posix()} を足し、{DISCIPLINE_PLUGIN} を入れる（旧フックは無効化）")
        return status

    def connectivity(self) -> str:
        command = f'"{self.python}" -B "{self.goalie_path}"'
        drift_command = f'"{self.python}" -B "{GOALIE}"'
        if self.windows:
            command = "& " + command
            drift_command = "& " + drift_command
        self.note(f'一括診断は {command} system doctor --dir "{self.hub}" を Dagu の実行ユーザーで実行します。')
        self.note("doctor は同期先の inbox と proposal-inbox にある、画面に見えない指示（非表示の HTML など）も検出します。検出したファイルは出所を確かめ、処理前に隔離または修正します。")
        self.note(f'ローカル合成 E2E は {command} system e2e --dir "{self.hub}" を実行します。専用の一時フォルダで受付・模擬実行・結果回収・フィード・提案・原文保存を確認し、終了時に削除します。')
        for root, hook in self.existing_goalie_hooks():
            self.note(f'既存フック {hook.as_posix()} は上書きしません。統合プラグインを有効にする前に控えを取り、'
                      'Goalie のフック登録だけを外します（手編集した他のフックは残す）。')
        self.note(f'生成物との差分は {drift_command} system drift --dir "{self.hub}"、設定一式の控えは {command} system backup --dir "{self.hub}" で確認・作成します。')
        self.note(f'承認待ち・入力待ち・滞留中の依頼は {command} system status-page --dir "{self.hub}" で {(self.box / "status.html").as_posix()} に書き出して確認します。定期的に更新する場合は同じコマンドを Dagu で定期実行します。')
        index_path = self.box / "routing-index.json"
        if self.read_only:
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
            self.note("自動登録が 0 件の場合は、探索ルート内のハブ以外のフォルダに goalie goal init で .goalie/state.json を作るか、goal.md を置きます。")
        status = "要確認" if conflicts else ("済" if index else "未設定")
        if self.sync and self.test_request and not self.read_only:
            table = self.runner.load_targets(self.box)["targets"]
            target = next((name for name, entry in table.items()
                           if isinstance(entry, dict) and entry.get("mode") == "result"
                           and isinstance(entry.get("dir"), str)
                           and Path(entry["dir"]).is_absolute() and Path(entry["dir"]).is_dir()), None)
            if not target:
                self.note("利用できる result モードの宛先がないため、ダミー依頼は投入しませんでした。", alert=True)
                self.note(f'宛先を登録するには {command} job target add --dir "{self.hub}" --to "<既存の宛先フォルダの絶対パス>" --name test-target を実行します。')
                self.note(f'{self.box / "targets.json"} の targets.test-target に "mode": "result" を追加し、ウィザードを再実行して確認画面の {item("test_request")} で「置く」を選びます。')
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
            self.todo(f"ダミー依頼の結果 outbox/{request_id}.result.json を確認する", "疎通確認", (
                "テスト用 ID への返信を無効にし、Dagu を 1 回起動して submitted.json と pending を確認します。",
                f"ジョブの完了後に outbox/{request_id}.result.json を確認します。",
            ))
        else:
            self.note("同期 inbox にダミー依頼を置く場合は、テスト用のチーム・チャンネルへの返信を無効にしてから、"
                      f"ウィザードを再実行し、確認画面の {item('sync')} で同期先、{item('test_request')} で「置く」を選びます。")
        return status

    def diagnose(self) -> str:
        if self.read_only:
            self.note("設定後に goalie system doctor と goalie system e2e を実行します。")
            return "未設定"
        result = self.run_goalie("system", "doctor", "--dir", str(self.hub))
        lines = result.stdout.splitlines()
        problems = [line for line in lines if line.startswith("異常 ")]
        if result.returncode and not problems:
            problems = (result.stderr.strip().splitlines() or ["doctor を実行できませんでした。"])[-1:]
        self.note(f"doctor 正常 {sum(line.startswith('正常 ') for line in lines)} 件、異常 {len(problems)} 件。")
        result = self.run_goalie("system", "e2e", "--dir", str(self.hub))
        if result.returncode:
            output = (result.stdout.strip() or result.stderr.strip() or "e2e を実行できませんでした。").splitlines()
            detail = output[0] if len(output) == 1 else f"{output[0]} … {output[-1]}"
            problems.append(f"{detail}。change-watch を起動する Python が 3.10 以降かも確認してください。")
        else:
            self.note("e2e 合格。")
        for problem in problems:
            self.note(problem, alert=True)
        return "要確認" if problems else "済"

    def run(self) -> int:
        self.sync_candidates = detect_sync_folders(self.home)
        if not self.read_only:
            self.dagu_dags = detect_dagu_dags()
        if self.confirming:
            if not self.confirm_settings():
                print("中止しました。ファイルは変更していません。")
                return 130
            print()
        else:
            self.resolve_settings()
        self.resolve_knowledge_wiki()
        if (self.hub / ".goalie/wiki-migration.json").exists():
            print("Wiki の移行中です。開始メニューの「Wiki の移行・保存先変更」で復元してください。", file=sys.stderr)
            return 1
        current = read_object(self.hub / GOALIE_CONFIG, {}).get("intake", {})
        old_wiki = current.get("wiki") if isinstance(current, dict) else None
        if old_wiki and self.knowledge_wiki and path_for(old_wiki) != self.knowledge_wiki and not self.read_only:
            print("設定済み Wiki の保存先変更は開始メニューの「Wiki の移行・保存先変更」を使ってください。", file=sys.stderr)
            return 1
        if self.vault is None:
            print(f"Obsidian の vault が必要です。確認画面の {item('obsidian')} で選んでから設定します。"
                  "ファイルは変更していません。", file=sys.stderr)
            return 1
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
            for key, path in (("goalie_path", self.goalie_path), ("change_watch_path", self.change_watch)):
                self.settings[key] = str(path)
                # 以前の「既存を使う」の記録は使わない。
                self.settings.pop(f"{key}_mode", None)
        self.step("4. ハブフォルダ", self.hub_setup)
        if not self.read_only and self.completed.get("hub") == str(self.hub):
            try:
                remember_hub(self.home, self.hub)
            except (OSError, ValueError) as error:
                self.note(f"前回のハブを覚えられませんでした（次回は確認画面の {item('hub')} で選びます）: {error}", alert=True)
        self.save_choices()
        self.step("5. 探索ルートと振り先", self.routes)
        self.step("6. 同期フォルダ", self.sync_setup)
        self.step("7. 成果物フォルダ", self.artifact_setup)
        self.watch_ready = False

        def watch_config():
            status = self.watch_config_setup()
            self.watch_ready = status == "済"
            return status

        self.step("8. change-watch 設定", watch_config)
        self.step("9. Dagu 設定", self.dag_setup)
        self.step("10. Copilot 自動実行", self.copilot)
        self.step("11. Power Automate", self.power_automate)
        self.step("12. スキルのインストール", self.install_skills)
        self.step("13. 業務係・Discovery", self.routines)
        self.step("14. 実行先切替・Kiro 判断工程", self.engine_setup)
        self.step("15. 情報インテーク", self.information_intake)
        self.step("16. 作法フック", self.discipline)
        self.step("17. 疎通確認", self.connectivity)
        self.step("18. 診断", self.diagnose)
        if self.confirming and not self.read_only and self.prompt_text and copy_to_clipboard(self.prompt_text):
            self.remaining = [f"{item}（プロンプトはコピー済み）" if item.startswith("Copilot アプリでハブを") else item
                              for item in self.remaining]
        remaining = "".join(f"{number}. {item}\n" for number, item in enumerate(self.remaining, 1))
        report = REPORT_HEADING + "\n" + "\n".join(self.lines) + f"\n\n## 残りの作業\n\n{remaining}"
        if not self.confirming:
            print("\n" + report, end="")
        saved = None
        if not self.read_only:
            path = self.hub / "setup-report.md"
            keep = False
            if path.is_file():
                with path.open(encoding="utf-8-sig", errors="replace") as existing:
                    keep = existing.readline() != REPORT_HEADING
            if keep:
                print(f"警告: 見出しが一致しないため、既存のレポートを保持しました ({path})", file=sys.stderr)
            else:
                saved = write_generated(path, report)
        if self.confirming:
            print(f"\n残りの作業（{len(self.remaining)} 件）\n{remaining}", end="")
            print(f"詳しい手順: {saved.as_posix()}" if saved else "\n" + report)
        return int(self.failed)


def ask_path(label: str, default: Path | None = None) -> Path | None:
    hint = f"Enter: {default.as_posix()}" if default else "Enter: 中止"
    # エクスプローラーの「パスのコピー」は引用符を付ける。
    answer = input(f"{label}（{hint}） > ").strip().strip('"')
    if answer:
        return path_for(answer)
    return default


def restore(options: Options) -> int:
    """既存ファイルは 1 件ずつ確認してから退避付きで上書きする。端末以外では確認せず保持する。"""
    asking = not options.yes and interactive()
    archive = options.restore
    if archive is None and asking:
        archive = ask_path("goalie system backup で作った控えの zip")
    hub = options.hub
    if hub is None and asking and archive is not None:
        root = path_for(options.root_dir) if options.root_dir else recommended_root(os.name == "nt")
        hub = ask_path("復元先のハブ", last_hub(setup_home()) or root / "hub")
    if archive is None or hub is None:
        print("控えの zip と復元先のハブを選ばなかったため、復元を中止しました。", file=sys.stderr)
        return 2
    import personal_ops

    return personal_ops.restore_backup(
        path_for(archive), path_for(hub),
        confirm=input if asking and not options.check else None,
        dry_run=options.check,
    )


def import_wiki(options: Options) -> int:
    import intake_import
    hub = ask_path("ハブ", path_for(options.hub) if options.hub else last_hub(setup_home()))
    if hub is None:
        return 130
    wiki = intake_import.wiki_for(hub)
    src = ask_path("コピー元のファイルまたはフォルダ")
    if src is None:
        return 130
    dest = input("コピー先（sources/ からの相対フォルダ、Enter: 中止） > ").strip()
    if not dest:
        return 130
    visibility = {"1": "shared", "2": "private"}.get(input("1. 共有  2. 非共有（Enter: 中止） > ").strip())
    if not visibility:
        return 130
    target = intake_import.destination(wiki, dest, visibility)
    counts = intake_import.run(hub, src, dest, visibility, dry_run=True)
    print(f"コピー先: {target}（{visibility}）・新規 {counts['新規']} 件・同一 {counts['変更なし']} 件")
    if input("コピーを実行しますか？（y: 実行、その他: 中止） > ").strip().lower() != "y":
        return 130
    result = intake_import.run(hub, src, dest, visibility)
    print(f"コピー完了: {result['新規']} 件、変更なし {result['変更なし']} 件")
    return 0



def migrate_wiki(options: Options) -> int:
    import wiki_migration
    home = setup_home()
    hub = ask_path("ハブ", path_for(options.hub) if options.hub else last_hub(home))
    if hub is None:
        return 130
    if wiki_migration.active(hub):
        print("Wiki の設定切替が途中です。Dagu・Copilot を止め、元の設定を復元します。コピーしたファイルは残ります。")
        if input("復元しますか？（y: 復元、その他: 中止） > ").strip().lower() != "y":
            return 130
        wiki_migration.rollback(hub, home)
        print("元の設定を復元しました。もう一度 Wiki の移行を選べます。")
        return 0
    ctx = wiki_migration.discover(hub, home)
    print(f"Obsidian Vault: {ctx.vault}")
    for root in ctx.roots:
        print(f"移行元: {root}")
    folder = input("新しい Wiki フォルダ（Vault 内の相対パス、Enter: 中止） > ").strip().strip('"')
    if not folder:
        return 130
    target = wiki_migration.destination(ctx, folder)
    print("1. すべて Git 非共有（既定、原文の共有設定も解除）  2. 従来の共有領域を維持（Teams チャット等は非共有）")
    share = input("共有の扱い（Enter: 1） > ").strip()
    if share not in ("", "1", "2"):
        return 130
    # Stop all producers before previewing so the source remains stable.
    print("Dagu の agent-cycle・agent-batch、Copilot/Kiro の定期実行と作業セッション、Obsidian を止めてください。")
    if input("処理の停止を確認しましたか？（y: 確認、その他: 中止） > ").strip().lower() != "y":
        return 130
    summary = wiki_migration.migrate(ctx, target, dry_run=True, share=share == "2")
    print(f"移行先: {target} / ファイル {summary['files']} 件（非共有領域 {summary['private']} 件）")
    if summary["destination_existing"]:
        print(f"既存の移行先 {summary['destination_existing']} 件も統合します。")
    if summary["backup"]:
        print("既存の移行先は Vault 内の Git 除外された .goalie-wiki-backups/ に控えとして残します。")
    print(f"旧配置からの変換 {summary['legacy']} 件 / 更新する設定 {summary['settings']} 件")
    print("移行元は削除しません。異なる内容の同名ファイルは上書きせず、途中停止時は設定を復元できます。")
    if input("コピー・検証して設定を切り替えますか？（y: 実行、その他: 中止） > ").strip().lower() != "y":
        return 130
    wiki_migration.migrate(ctx, target, share=share == "2")
    print("Wiki の移行と参照先変更が完了しました。旧フォルダは控えとして残りました。")
    print("Dagu と Copilot を再開する前に新しい Wiki で検索・原文の保管を確認してください。")
    return 0


def migrate_layout(options: Options) -> int:
    """ハブの .goalie の平置きのファイルを config・ledger・queue に移す（移した後なら元に戻す）。

    人が選んだときだけ動く。前後の一覧を見せ、動いている処理があれば止め、控えの zip を作ってから 1 つずつ移す。
    途中で止まった移行は、台帳に沿って再開するか元に戻す。
    """
    import zipfile
    import layout
    hub = ask_path("ハブ", path_for(options.hub) if options.hub else last_hub(setup_home()))
    if hub is None:
        return 130
    if not (hub / layout.WORK).is_dir():
        print(f"{hub} に .goalie がありません。ハブのフォルダを選んでください。", file=sys.stderr)
        return 2
    state = layout.pending(hub)
    if state is not None:
        done = sum(1 for entry in state["entries"] if entry["done"])
        print(f"前の移行が途中で止まっています（{done}/{len(state['entries'])} 件を移したところ）。"
              "そのあいだ goalie の毎分の処理とバッチは止まっています。")
        answer = input("1. 最後まで移す  2. 元に戻す（Enter: 中止） > ").strip()
        if answer == "1":
            for line in layout.resume(hub):
                print(f"  移しました: {line}")
        elif answer == "2":
            layout.rollback(hub)
            print("元に戻しました。")
        else:
            print("中止しました。ファイルは変えていません。")
            return 130
        print("Dagu の agent-cycle と agent-batch、Copilot の定期実行を再開し、ダミー依頼を 1 件往復させて確かめてください。")
        return 0
    try:
        back = layout.migrated(hub)
    except layout.InvalidLayout as error:
        print(error, file=sys.stderr)
        return 1
    moves = layout.plan(hub, back=back)
    print("いまは新しい置き場所です。元の置き場所（.goalie 直下）に戻します。" if back else
          "いまは .goalie 直下の置き場所です。config・ledger・queue に分けます。")
    for name, source, target in moves:
        print(f"  {source.relative_to(hub).as_posix()} → {target.relative_to(hub).as_posix()}")
    if not moves:
        print("動かすファイルはありません。以後は" + ("元の置き場所" if back else "新しい置き場所") + "を使います。")
    found = layout.problems(hub, moves)
    if found:
        for line in found:
            print(f"止めました: {line}", file=sys.stderr)
        print("ファイルは変えていません。", file=sys.stderr)
        return 1
    print("移す前に Dagu の agent-cycle と agent-batch、Copilot の定期実行を止め、動いている処理が終わるのを待ってください。")
    if input("移しますか？（y: 移す、その他: 中止） > ").strip().lower() != "y":
        print("中止しました。ファイルは変えていません。")
        return 130
    if moves:
        archive = hub / layout.WORK / "backups" / f"layout-{time.strftime('%Y%m%d-%H%M%S')}.zip"
        archive.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
            for _name, source, _target in moves:
                files = [source] if source.is_file() else sorted(p for p in source.rglob("*") if p.is_file())
                for path in files:
                    bundle.write(path, path.relative_to(hub).as_posix())
        print(f"控え: {archive}")
    for line in layout.apply(hub, moves, back=back):
        print(f"  移しました: {line}")
    print("Dagu の agent-cycle と agent-batch、Copilot の定期実行を再開し、ダミー依頼を 1 件往復させて確かめてください。")
    return 0


def start(options: Options | None = None) -> int:
    """起動直後に何をするかを聞き、選んだ処理を進める。端末で起動する。

    options はテストなどの呼び出し側が、対話なしで値を渡すためにだけ使う。
    """
    options = options if options is not None else Options()
    if not (options.check or options.restore is not None or options.yes):
        if not interactive():
            print("setup_wizard.py は端末で起動してください（質問に答えて設定します）。", file=sys.stderr)
            return 2
        mode = choose_mode()
        if mode is None:
            print("中止しました。ファイルは変更していません。")
            return 130
        print()
        if mode == "restore":
            return restore(options)
        if mode == "import":
            return import_wiki(options)
        if mode == "migrate":
            return migrate_layout(options)
        if mode == "wiki-migrate":
            return migrate_wiki(options)
        options = replaced(options, check=mode == "check")
    if options.restore is not None:
        return restore(options)
    return Wizard(options).run()


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv:
        print("setup_wizard.py はオプションを取りません。引数なしで起動し、ウィザードの中で選びます。", file=sys.stderr)
        return 2
    try:
        return start()
    except (EOFError, KeyboardInterrupt):
        print("\n設定を中断しました。もう一度起動すると、前回のハブから再開できます。", file=sys.stderr)
        return 130
    except (OSError, ValueError, layout.InvalidLayout) as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    if os.name == "nt" and not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    sys.exit(main())
