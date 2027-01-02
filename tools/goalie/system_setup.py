"""パーソナルエージェントのローカル初期設定（`goalie system setup`）。

ツールとスキルの導入・更新は、リポジトリの clone の install.py が行う。ここでは配置済みのものを設定する。
オプションは取らない。何をするか（設定・確認・復元）と設定値は、すべてウィザードの中で聞く。端末で起動する。
"""

from __future__ import annotations

import argparse
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass, replace as replaced
from datetime import datetime, timedelta, timezone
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

import event_switch
import posts


HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
# ウィザードが読み込む DAG の雛形は goalie フォルダ内に置く（docs には依存しない）。
DAG_TEMPLATES = HERE / "dags"
DAG_TEMPLATE_FILES = ("agent-cycle.example.yaml", "agent-batch.example.yaml")
GOALIE = HERE / "goalie.py"
GOALIE_MODULES = (
    "goalie.py", "system_setup.py", "runner.py", "internal_requests.py", "internal_transport.py", "job_sweep.py", "job_unstick.py", "queue_cli.py", "discovery.py", "routines.py", "route_sync.py", "job_token.py", "state_store.py",
    "toolkit.py", "obsidian_frontend.py", "tool_directives.py", "discipline.py",
    "personal_ops.py", "posts.py", "posts_doctor.py", "posts_normalize.py", "posts_mark.py", "event_list.py",
    "stages.py", "auto_update.py", "event_triage.py", "event_cards.py", "event_levels.py", "event_audit.py", "learning.py", "knowledge_digest.py", "knowledge_pages.py",
    "knowledge_curate.py", "event_switch.py", "derivatives.py",
    "today_pilot.py", "today_candidates.py", "today_state.py", "request_ops.py", "domain_cli.py", "today_view.py", "today_common.py", "layout.py", "report_ticket.py",
    "machine_steps.py", "check_gate.py", "execution_exceptions.py", "action_approvals.py", "criteria.py", "judgment_review.py",
    "wiki_migration.py", "retention.py",
)
BRIDGE_NAME = "teams_bridge.py"
QUEUE_DIRS = ("pending", "running", "dispatched", "done", "results", "tmp")
SYNC_DIRS = ("inbox", "proposal-inbox", "outbox")
# install.py がいつも入れるスキル。ltm-use と skill-selector は git-skill-manager の registry.py を読む。
STANDARD_SKILLS = ("persona-use", "ltm-use", "wiki-use", "statemachine-use", "gitlab-idd", "obsidian-use",
                   "git-skill-manager", "skill-selector")
# 導入対象から外したスキル。前回の選択に残っていても、未導入とは扱わない。
RETIRED_SKILLS = frozenset({"codd-gate"})
WIKI_DIRS = ("memory", "atom", "topic", "memo", "shared", "meta")
INSTALL_HINT = "リポジトリの clone で python tools/goalie/install.py を実行してください"
REPORT_HEADING = "# パーソナルエージェント初期設定レポート\n"


def deployed_copy() -> bool:
    """配置したコピーから動いているか。install.py は配置しないので、clone にだけある。"""
    return not (HERE / "install.py").is_file()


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


def same_bytes(source: Path, destination: Path) -> bool:
    try:
        return destination.read_bytes() == source.read_bytes()
    except OSError:
        return False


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


def ensure_skill_directory(path: Path, read_only: bool) -> bool:
    ready = check_skill_directory(path)
    if not ready and not read_only:
        path.mkdir(parents=True, exist_ok=True)
        check_skill_directory(path)
    return ready


def recommended_root(windows: bool) -> Path:
    return Path("C:/work") if windows else Path.home() / "work"


def usable_update_source(path: Path) -> bool:
    """自動更新に使える clone か。Git のルートで、goalie の install.py があること。"""
    try:
        resolved = path.expanduser().resolve()
    except OSError:
        return False
    return (resolved.is_dir() and (resolved / ".git").is_dir()
            and (resolved / "tools/goalie/install.py").is_file()
            and (resolved / "tools/goalie/auto_update.py").is_file())


def update_source_error(path: Path) -> str:
    if not path.is_dir():
        return f"更新元のフォルダが見つかりません ({path.as_posix()})。"
    if not (path / ".git").is_dir():
        return "更新元は Git の clone のルートを指定してください。"
    if not ((path / "tools/goalie/install.py").is_file()
            and (path / "tools/goalie/auto_update.py").is_file()):
        return "更新元に goalie がありません。リポジトリ一式の clone を指定してください。"
    return ""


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
OLD_DAGS = ("goalie-harvest.yaml", "intake-adapters.yaml", "intake-mark.yaml", "intake-archive.yaml",
            "intake-teams.yaml", "intake-crawler.yaml")


# 集約マークダウンの取得元（source）のうち、「今日」が既定で読むもの。
# 実名は teams-chat / teams-channel / teams-meeting。旧既定の "teams" は完全一致しない。
# today_pilot.sources への追加は共有の許可ではない（posts.sources と強制非共有は別）。
POSTS_SOURCES = ("teams-chat", "teams-channel", "teams-meeting", "mail")
# 前の版のウィザードが書いた「今日」の取得元。これちょうどのときだけ新既定へ置き換える。
OLD_TODAY_SOURCES = ["teams", "mail"]
# 「今日」（today_pilot）の既定。enabled だけを false にすれば全体が止まる。
TODAY_DEFAULTS = {
    "enabled": True, "private_hub": True, "sources": list(POSTS_SOURCES), "link_hosts": [],
    "prepare_candidates": True, "write_vault": True, "ui_approve": True, "copilot_dispatch": False,
    "max_unacted_offers": 5,
}


def migrate_today_sources(block, *, confirmed: bool = False):
    """保存済み today_pilot.sources が旧既定 ["teams", "mail"] ちょうどのときだけ新既定へ置き換える。

    順序違い・単独の ["teams"] など、旧既定と異なる手書きの値は変えない。
    Copilot へ配信中なら、配信する対象が広がるため、画面で配信を選び直して確認したとき（confirmed）だけ置き換える。
    posts.sources は触らない。today_pilot.sources への追加は共有の許可ではない。
    """
    if (isinstance(block, dict) and block.get("sources") == OLD_TODAY_SOURCES
            and (confirmed or block.get("copilot_dispatch") is not True)):
        return {**block, "sources": list(POSTS_SOURCES)}
    return block


JSON_SPACE = re.compile(r"[ \t\r\n]*")


def json_member(text: str, start: int, name: str) -> tuple[int, int] | None:
    """正しい JSON の text[start] から始まるオブジェクトで、name の値がある範囲。1 つに決まらなければ None。"""
    if text[start:start + 1] != "{":
        return None
    decoder = json.JSONDecoder()
    spans = []
    at = JSON_SPACE.match(text, start + 1).end()
    while text[at:at + 1] == '"':
        key, at = decoder.raw_decode(text, at)
        at = JSON_SPACE.match(text, JSON_SPACE.match(text, at).end() + 1).end()   # コロンの次の値
        _, end = decoder.raw_decode(text, at)
        if key == name:
            spans.append((at, end))
        at = JSON_SPACE.match(text, end).end()
        if text[at:at + 1] != ",":
            break
        at = JSON_SPACE.match(text, at + 1).end()
    return spans[0] if len(spans) == 1 else None


def replace_old_today_sources(text: str) -> str | None:
    """goalie.json の本文のうち、旧既定の today_pilot.sources の配列だけを新既定にする。特定できなければ None。"""
    start = JSON_SPACE.match(text, 1 if text.startswith("\ufeff") else 0).end()
    today = json_member(text, start, "today_pilot")
    span = json_member(text, today[0], "sources") if today else None
    old = re.fullmatch(r'(\[\s*)"teams"(\s*,\s*)"mail"(\s*\])', text[slice(*span)]) if span else None
    if old is None:
        return None
    names = old[2].join(json.dumps(name) for name in POSTS_SOURCES)   # 区切りの改行・字下げも元のまま使う
    return text[:span[0]] + old[1] + names + old[3] + text[span[1]:]


def saved_today(hub: Path) -> dict | None:
    """goalie.json にいまある today_pilot（{"today_pilot": 値}）。項目が無ければ {}、読めなければ None。"""
    try:
        data = read_object(hub / GOALIE_CONFIG, {})
    except (OSError, ValueError, RecursionError):
        return None
    return {"today_pilot": data["today_pilot"]} if "today_pilot" in data else {}


def auto_update_on(hub: Path) -> bool:
    """goalie.json で Git からの自動更新を有効にしているか（stages と同じ判定。読めなければ無効とみなす）。"""
    try:
        update = read_object(hub / GOALIE_CONFIG, {}).get("auto_update")
    except (OSError, ValueError, RecursionError):
        return False
    return isinstance(update, dict) and update.get("enabled") is True


def today_active(block) -> bool:
    return isinstance(block, dict) and block.get("enabled") is True and block.get("private_hub") is True


def today_label(mode: str, block, *, unmatched: bool = False) -> str:
    """確認画面の「今日のページ」。配信の有無と、読む取得元・本人専用ハブの宣言を 1 行で示す。"""
    if mode != "on" or not isinstance(block, dict):
        return "停止"
    sources = block.get("sources")
    names = "・".join(str(name) for name in sources) if isinstance(sources, list) and sources else "なし"
    hub = "本人専用ハブ" if block.get("private_hub") is True else "本人専用ハブの宣言なし"
    line = ("Copilot配信あり" if block.get("copilot_dispatch") is True else "表示のみ") + f"（取得元 {names}、{hub}）"
    if unmatched:
        line += "。取得元が登録・実在と一致しません"
    return line


def today_vault_label(block) -> str:
    """確認画面の「今日のノートを見る範囲」。明示的な true のときだけ非共有の詳細を表示する。"""
    if not isinstance(block, dict):
        return "未設定（「今日」の設定がありません）"
    value = block.get("private_vault")
    return "本人だけ（非共有の問いも表示）" if value is True else "共有または不明（非共有の詳細は伏せる）"


HARVEST_SCHEDULE = {"at": ["06:00", "13:00", "20:00"], "grace_hours": 6}
OLD_HARVEST_SCHEDULE = {"at": "08:00", "grace_hours": 6}   # 前の版のウィザードが書いた既定値


def render_goalie_config(hub: Path, sync: Path, artifacts: Path, *, posts_public=None, posts_private=None, names=None,
                         events: str = "off", today: dict | None = None,
                         previous_triage: dict | None = None, events_explicit: bool = False) -> str:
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
        },
        "schedule": {"marking": {"every_min": 5}, "harvest": dict(HARVEST_SCHEDULE, at=list(HARVEST_SCHEDULE["at"])),
                     "event_triage": {"every_min": 15}},
    }
    try:
        saved = read_object(hub / GOALIE_CONFIG, {})
    except (OSError, ValueError, RecursionError):
        saved = {}
    run = saved.get("run")
    config["run"] = {"stuck_threshold_sec": 3600, **(run if isinstance(run, dict) else {}), **config["run"]}
    schedule = saved.get("schedule")
    if isinstance(schedule, dict):
        for name, value in schedule.items():
            if name == "harvest" and value == OLD_HARVEST_SCHEDULE:
                continue   # ウィザードが前に書いた既定値は新しい既定へ追随する（本人が変えた値は残す）
            if isinstance(value, dict) and name in config["schedule"]:
                # 分ごとと時刻の規則を併存させない。保存済みの書き方に合わない既定の項目は残さない。
                base = config["schedule"][name]
                if "every_min" in value:
                    base = {k: v for k, v in base.items() if k not in ("at", "grace_hours")}
                if "at" in value:
                    base = {k: v for k, v in base.items() if k != "every_min"}
                config["schedule"][name] = {**base, **value}
            else:
                config["schedule"][name] = value
    config = {**saved, **config}
    # 集約マークダウンの置き場所（共有・非共有）。goalie は読むだけで、取得と集約は外の仕組みが行う。
    if "intake" in saved:
        config.pop("intake")
        places = posts.config_block(saved, migrate=True)
        for key, paths in (("public", posts_public), ("private", posts_private)):
            if paths is not None:
                places[key] = [Path(path).as_posix() for path in paths]
        if names is not None:
            places["me"] = list(names)
    else:
        places = {}
        if posts_public or posts_private:
            places["public"] = [Path(path).as_posix() for path in (posts_public or ())]
            places["private"] = [Path(path).as_posix() for path in (posts_private or ())]
        if names and proposals:
            places["me"] = list(names)
        # ソースごとの共有の上限と非共有の Copilot 利用は本人が書く設定。やり直しても消さない。
        kept = saved.get("posts")
        if isinstance(kept, dict):
            for key in ("sources", "kinds", "allow_private_copilot"):
                if key in kept:
                    places[key] = kept[key]
    # 前回の位置のまま置き換える（再実行で並びが変わると差分として扱われる）。
    if places or "intake" in saved:
        config["posts"] = places
    else:
        config.pop("posts", None)
    if events == "on":
        # 出来事の要約と振り分け（Copilot は事前フィルターで決まらない中間だけ）。キーワードは本人が足す。
        # ウィザードをやり直しても、本人が書いたキーワード・学習・監査の設定は残す。
        triage = {"max_per_day": 200, "watch_keywords": [], "mute_keywords": [],
                  "watch_senders": [], "mute_senders": [], "audit_percent": 2, "audit_max_per_day": 20}
        if isinstance(saved.get("event_triage"), dict):
            triage.update(saved["event_triage"])
        triage.update(dict(previous_triage or {}))
        if events_explicit:
            triage.pop("enabled", None)
        config["event_triage"] = triage
    elif isinstance(config.get("event_triage"), dict):
        config["event_triage"]["enabled"] = False
    if proposals:
        config.setdefault("harvest", {})
    config.update(today or {})
    return json_text(config)


HOOK_FILE = Path(".github/hooks/goalie.json")


def hook_folders(hub: Path, routines, target_dirs) -> list[Path]:
    """Copilot アプリがセッションを開くフォルダ（ハブ・業務係・振り先）。同じフォルダは 1 つにまとめる。

    相対パスの振り先は基準が決まらないので数えない（ウィザードの作業フォルダに置いてしまわないため）。
    """
    folders: dict[str, Path] = {}
    for folder in (hub, routines, *target_dirs):
        if folder and Path(folder).is_absolute():
            folder = Path(folder)
            folders.setdefault(os.path.normcase(os.path.abspath(folder)), folder)
    return list(folders.values())


def target_dirs(box: Path) -> list[str]:
    """targets.json の振り先のフォルダ（runner.targets と同じ数え方。読めなければ空）。"""
    try:
        data = json.loads((box / "targets.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    table = data.get("targets") if isinstance(data, dict) else None
    return [spec["dir"] for spec in (table.values() if isinstance(table, dict) else ())
            if isinstance(spec, dict) and isinstance(spec.get("dir"), str) and spec["dir"].strip()]


def discipline_files(python: Path, hook: Path, state: Path, folders) -> dict[Path, str]:
    """各フォルダの .github/hooks/goalie.json。system hooks --dir と共通の生成器（プラグインは使わない）。"""
    import goalie
    content = json_text(goalie.folder_hooks(python, hook, state))
    return {Path(folder) / HOOK_FILE: content for folder in folders}


def discipline_profile(agent_home: Path) -> dict:
    return {"packs": {"discipline": {"enabled": True, "mode": "quiet"}}, "env": {"agent_home": str(agent_home)}}


def machine_store(routing: dict, default: Path) -> Path:
    if not isinstance(routing, dict):
        raise ValueError("auto_routing はオブジェクトにしてください")
    store = routing.get("statemachines", str(default))
    if not isinstance(store, str) or "\x00" in store or not Path(store).is_absolute():
        raise ValueError("auto_routing.statemachines は絶対パスにしてください")
    return Path(store)


# 出来事一覧（obsidian.json の events.events）と、候補収集（harvest、既定は 6・13・20 時）の投稿の扱い。
OLD_POSTS = "info_intake"
OLD_FEED = "intake"


# 出来事一覧の旧名。実行時は読まず、初期設定の再実行でだけ移す。
OLD_EVENT_FILES = (
    ("feed-events.json", "events.json"),
    ("feed-recurrence.json", "event-recurrence.json"),
    ("feed-triage.json", "event-triage.json"),
    ("feed-cards.json", "event-cards.json"),
    ("feed", "events"),
    ("feed-inbox", "event-inbox"),
)
OLD_EVENT_LOCKS = ("feed-triage.lock", "event-triage.lock")
OLD_EVENT_LABELS = (("feed-draft", "event-draft"), ("feed-triage", "event-triage"))
RUNNING_QUEUE_DIRS = ("running", "dispatched")
LEDGER_PATH_FIELDS = frozenset({"note", "event_note", "feed_note", "path", "uri", "link", "sources"})
NOTE_TYPE_RENAMES = (
    ("goalie-feed-stats", "goalie-event-stats"),
    ("goalie-feed-list", "goalie-event-list"),
    ("goalie-feed", "goalie-event"),
)


def _stopped_flag(section: object) -> bool:
    return isinstance(section, dict) and (
        section.get("events") is False or section.get("intake") is False or section.get("enabled") is False)


def _merge_stop(old: dict, new: dict) -> dict:
    merged = {**old, **new}
    if _stopped_flag(old) or _stopped_flag(new):
        if "events" in old or "events" in new:
            merged["events"] = False
        if old.get("enabled") is False or new.get("enabled") is False:
            merged["enabled"] = False
        if old.get("intake") is False or new.get("intake") is False:
            merged["intake"] = False
    return merged


def _rename_exclusive(old: Path, new: Path, label: str) -> bool:
    """旧だけあれば改名する。両方あれば上書きせず止める。"""
    old_here, new_here = old.exists() or old.is_symlink(), new.exists() or new.is_symlink()
    if old_here and new_here:
        raise ValueError(f"{label} の旧名と新名が両方あります（{old} と {new}）。上書きしません。"
                         "どちらを使うか決めてから初期設定を再実行してください")
    if not old_here:
        return False
    check_unlinked(old)
    if new.parent.exists():
        check_unlinked(new.parent)
    new.parent.mkdir(parents=True, exist_ok=True)
    old.rename(new)
    return True


def _read_utf8(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig")
    except UnicodeError as error:
        raise ValueError(f"{path} を UTF-8 として読めません") from error
    except OSError as error:
        raise ValueError(f"{path} を読めません ({type(error).__name__})") from error


def _read_marked(path: Path) -> tuple[str, bool, str]:
    """本文と、先頭 BOM・改行の種類を返す。書き換えでも同じ印を残す。"""
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise ValueError(f"{path} を読めません ({type(error).__name__})") from error
    bom = raw.startswith(b"\xef\xbb\xbf")
    body = raw[3:] if bom else raw
    try:
        text = body.decode("utf-8")
    except UnicodeError as error:
        raise ValueError(f"{path} を UTF-8 として読めません") from error
    newline = "\r\n" if b"\r\n" in body else "\n"
    return text, bom, newline


def _write_marked(path: Path, text: str, bom: bool, newline: str) -> None:
    body = text.replace("\r\n", "\n").replace("\n", newline) if newline == "\r\n" else text.replace("\r\n", "\n")
    payload = body.encode("utf-8")
    if bom:
        payload = b"\xef\xbb\xbf" + payload
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        with temporary.open("xb") as output:
            output.write(payload)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _rewrite_text(path: Path, replacements: tuple[tuple[str, str], ...] = (), *,
                  updated: str | None = None) -> bool:
    if not path.is_file() or path.is_symlink():
        return False
    text, bom, newline = _read_marked(path)
    original = text
    if updated is None:
        updated = text
        for old, new in replacements:
            updated = updated.replace(old, new)
    if updated == original:
        return False
    _write_marked(path, updated, bom, newline)
    return True


def _replace_folder_feed(text: str, folder: str) -> str:
    """実際の folder 配下の feed パスだけを events にする。feedback などは触らない。"""
    prefix = re.escape(folder)
    text = re.sub(rf"(?<![A-Za-z0-9_-]){prefix}/feed\.base(?![A-Za-z0-9_-])",
                  f"{folder}/events.base", text)
    return re.sub(rf"(?<![A-Za-z0-9_-]){prefix}/feed(?![A-Za-z0-9_-])",
                  f"{folder}/events", text)


def _obsidian_vault_folder(hub: Path) -> tuple[str, str] | None:
    try:
        config_path = layout.place(hub, "obsidian.json")
    except (KeyError, layout.Migrating, OSError):
        return None
    if not config_path.is_file() or config_path.is_symlink():
        return None
    try:
        config = read_object(config_path, {})
    except (OSError, ValueError):
        return None
    vault, folder = config.get("vault"), config.get("folder", "agent")
    if not isinstance(vault, str) or not vault or not isinstance(folder, str) or not folder:
        return None
    return vault, folder


def _event_paths_conflict(old: Path, new: Path, label: str) -> None:
    old_here, new_here = old.exists() or old.is_symlink(), new.exists() or new.is_symlink()
    if old_here and new_here:
        raise ValueError(f"{label} の旧名と新名が両方あります（{old} と {new}）。上書きしません。"
                         "どちらを使うか決めてから初期設定を再実行してください")


def _check_rename_path(path: Path) -> None:
    if path.exists() or path.is_symlink():
        check_unlinked(path)


def _pid_alive(pid: int) -> bool:
    """プロセスが生きているか。Windows では os.kill(pid, 0) を使わない。"""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ctypes.GetLastError() == 5  # ERROR_ACCESS_DENIED は見えないが生きている
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return True
    return True


def _lock_unused(path: Path, stale: float) -> bool:
    if path.is_symlink():
        raise ValueError("リンクは点検・削除しません")
    if not path.exists():
        return True
    if not path.is_file():
        raise ValueError(f"{path} は通常ファイルではありません")
    try:
        raw = path.read_bytes()
        pid_text = raw.decode("ascii", "ignore").strip()
        pid = int(pid_text) if pid_text.isdigit() else None
        age = time.time() - path.stat().st_mtime
    except OSError as error:
        raise ValueError(f"{path} を確認できません") from error
    if pid:
        return not _pid_alive(pid)
    return age > stale


def _frontmatter_migrate(text: str) -> str:
    """frontmatter の note_type / feed_id だけを移す。本文は変えない。"""
    match = re.match(r"\A---\r?\n(.*?\r?\n)---", text, re.S)
    if not match:
        return text
    head = match.group(1)
    updated = head
    for old, new in NOTE_TYPE_RENAMES:
        updated = re.sub(
            rf'(?m)^note_type:[ \t]*(["\']?){re.escape(old)}\1[ \t]*\r?$',
            lambda found, new=new: f"note_type: {found.group(1)}{new}{found.group(1)}"
            + ("\r" if found.group(0).endswith("\r") else ""),
            updated)
    updated = re.sub(r"(?m)^feed_id:", "event_id:", updated)
    if updated == head:
        return text
    return text[:match.start(1)] + updated + text[match.end(1):]


def _ignore_alias(line: str, folder: str, *, relative: bool) -> str | None:
    raw = line.rstrip("\r\n")
    stripped = raw.lstrip()
    if not stripped or stripped.startswith("#"):
        return None
    updated = raw
    if relative:
        pattern = re.compile(r"(?<![A-Za-z0-9_-])feed(?:\.base)?(?![A-Za-z0-9_-])")
        if pattern.search(updated):
            updated = pattern.sub(lambda found: "events.base" if found.group(0).endswith(".base") else "events",
                                  updated)
    else:
        folder_pat = re.compile(
            rf"(?<![A-Za-z0-9_-]){re.escape(folder)}/feed(?:\.base)?(?![A-Za-z0-9_-])")
        if folder_pat.search(updated):
            updated = folder_pat.sub(
                lambda found: f"{folder}/events.base" if found.group(0).endswith(".base") else f"{folder}/events",
                updated)
        # Vault 直下の feed/ と **/feed/。feedback / newsfeed や other/feed は触らない。
        root_pat = re.compile(r"(^|[\s!])(/)?(\*\*/)?feed(\.base)?(?![A-Za-z0-9_-])")
        updated = root_pat.sub(
            lambda found: f"{found.group(1)}{found.group(2) or ''}{found.group(3) or ''}events{found.group(4) or ''}",
            updated)
    return None if updated == raw else updated


def _add_event_ignore_aliases(path: Path, folder: str, *, relative: bool) -> bool:
    if not path.is_file() or path.is_symlink():
        return False
    text, bom, nl = _read_marked(path)
    lines = text.splitlines()
    existing = set(lines)
    added = []
    for line in lines:
        alias = _ignore_alias(line, folder, relative=relative)
        if alias and alias not in existing and alias not in added:
            added.append(alias)
    if not added:
        return False
    body = text if not text or text.endswith(("\n", "\r\n")) else text + nl
    _write_marked(path, body + nl.join(added) + nl, bom, nl)
    return True


def _old_job_rename(name: str) -> str | None:
    for old, new in OLD_EVENT_LABELS:
        marker = f"-{old}"
        index = name.find(marker)
        if index < 0:
            continue
        after = name[index + len(marker):]
        if after == "" or after.startswith("."):
            return name[:index] + f"-{new}" + after
    return None


def _rename_job_id(job_id: str) -> str:
    for old, new in OLD_EVENT_LABELS:
        suffix = f"-{old}"
        if job_id.endswith(suffix):
            return job_id[: -len(suffix)] + f"-{new}"
    return job_id


def _migrate_path_value(value, folder: str):
    if isinstance(value, str):
        return _replace_folder_feed(value, folder)
    if isinstance(value, list):
        return [_migrate_path_value(item, folder) for item in value]
    return _migrate_ledger_obj(value, folder)


def _migrate_ledger_obj(obj, folder: str):
    """台帳の note 等の欄と job_id、feed_id キーだけを移す。"""
    if isinstance(obj, dict):
        out = {}
        for key, value in obj.items():
            new_key = "event_id" if key == "feed_id" else key
            if new_key == "job_id" and isinstance(value, str):
                value = _rename_job_id(value)
            elif new_key in LEDGER_PATH_FIELDS:
                value = _migrate_path_value(value, folder)
            else:
                value = _migrate_ledger_obj(value, folder)
            if new_key in out and key == "feed_id":
                continue
            out[new_key] = value
        return out
    if isinstance(obj, list):
        return [_migrate_ledger_obj(item, folder) for item in obj]
    return obj


def _rewrite_ledger_json(path: Path, folder: str) -> bool:
    if not path.is_file() or path.is_symlink():
        return False
    text, bom, newline = _read_marked(path)
    try:
        data = json.loads(text)
    except ValueError as error:
        raise ValueError(f"{path} を読めません") from error
    updated = _migrate_ledger_obj(data, folder)
    if updated == data:
        return False
    dumped = json.dumps(updated, ensure_ascii=False, indent=2) + "\n"
    _write_marked(path, dumped, bom, newline)
    return True


def _running_old_jobs(hub: Path) -> list[Path]:
    found = []
    box = Path(hub) / ".copilot-jobs"
    if not box.is_dir():
        return found
    for state in RUNNING_QUEUE_DIRS:
        folder = box / state
        if not folder.is_dir():
            continue
        for path in folder.iterdir():
            if path.is_file() and _old_job_rename(path.name):
                found.append(path)
    return found


def _preflight_event_config(hub: Path) -> None:
    work = hub / layout.WORK
    for relative in (Path("obsidian.json"), Path("config/obsidian.json")):
        path = work / relative
        if not path.is_file() or path.is_symlink():
            if path.is_symlink():
                check_unlinked(path)
            continue
        check_unlinked(path)
        data = read_object(path)
        if "feed" in data:
            old, new = data.get("feed"), data.get("events")
            if not isinstance(old, dict) or (new is not None and not isinstance(new, dict)):
                raise ValueError(f"{path} の feed / events はオブジェクトにしてください")
    config_path = hub / GOALIE_CONFIG
    if config_path.is_symlink():
        check_unlinked(config_path)
    elif config_path.is_file():
        check_unlinked(config_path)
        data = read_object(config_path)
        if "feed_triage" in data:
            old, new = data.get("feed_triage"), data.get("event_triage")
            if not isinstance(old, dict) or (new is not None and not isinstance(new, dict)):
                raise ValueError(f"{config_path} の feed_triage / event_triage はオブジェクトにしてください")
        schedule = data.get("schedule")
        if isinstance(schedule, dict) and "feed_triage" in schedule:
            old, new = schedule.get("feed_triage"), schedule.get("event_triage")
            if new is not None and old != new and not (isinstance(old, dict) and isinstance(new, dict)):
                raise ValueError(f"{config_path} の schedule.feed_triage と schedule.event_triage が両方あります。"
                                 "上書きしません")
        _read_utf8(config_path)


def assert_event_renames_safe(hub: Path) -> None:
    """改名の前に、新旧併存・型・衝突・リンク・文字コードをすべて見つける。途中まで移して止めない。"""
    hub = Path(hub)
    work = hub / layout.WORK
    folders = [work, work / "ledger", work / "queue"]
    for old_name, new_name in OLD_EVENT_FILES:
        olds = [folder / old_name for folder in folders
                if (folder / old_name).exists() or (folder / old_name).is_symlink()]
        news = [folder / new_name for folder in folders
                if (folder / new_name).exists() or (folder / new_name).is_symlink()]
        if olds and news:
            raise ValueError(f"{old_name} と {new_name} が両方あります。上書きしません。"
                             "どちらを使うか決めてから初期設定を再実行してください")
        if len(olds) > 1:
            raise ValueError(f"{old_name} が複数の場所にあります。上書きしません")
        for path in (*olds, *news):
            _check_rename_path(path)
            if path.is_file():
                _read_utf8(path)
    for name in OLD_EVENT_LOCKS:
        for folder in folders:
            _check_rename_path(folder / name)
    _preflight_event_config(hub)
    running = _running_old_jobs(hub)
    if running:
        names = "、".join(path.name for path in running)
        raise ValueError(f"実行中の依頼があります（{names}）。終わってから初期設定を再実行してください")
    box = hub / ".copilot-jobs"
    if box.is_dir():
        for state in QUEUE_DIRS:
            folder = box / state
            if not folder.is_dir():
                continue
            for path in folder.iterdir():
                if not path.is_file() and not path.is_symlink():
                    continue
                renamed = _old_job_rename(path.name)
                if not renamed:
                    continue
                _check_rename_path(path)
                target = path.with_name(renamed)
                if target.exists() or target.is_symlink():
                    raise ValueError(f"{path.name} と {target.name} が両方あります。上書きしません。"
                                     "どちらを使うか決めてから初期設定を再実行してください")
    for folder in folders:
        for name in ("feed", "events", "feed-inbox", "event-inbox"):
            reserved = folder / name
            if not reserved.is_dir() or reserved.is_symlink():
                if reserved.is_symlink():
                    check_unlinked(reserved)
                continue
            check_unlinked(reserved)
            ignore = reserved / ".gitignore"
            _check_rename_path(ignore)
            if ignore.is_file():
                _read_utf8(ignore)
            for path in reserved.glob("*.json"):
                if path.is_symlink():
                    check_unlinked(path)
                elif path.is_file():
                    try:
                        read_object(path)
                    except (OSError, ValueError) as error:
                        raise ValueError(f"{path} を読めません") from error
        for ledger_name in ("events.json", "event-triage.json", "event-cards.json",
                            "feed-events.json", "feed-triage.json", "feed-cards.json"):
            ledger = folder / ledger_name
            if ledger.is_file() and not ledger.is_symlink():
                try:
                    read_object(ledger)
                except (OSError, ValueError) as error:
                    raise ValueError(f"{ledger} を読めません") from error
    proposals = work / "discovery" / "proposals"
    if proposals.is_dir() and not proposals.is_symlink():
        for path in proposals.glob("*.json"):
            if path.is_symlink():
                check_unlinked(path)
            elif path.is_file():
                try:
                    read_object(path)
                except (OSError, ValueError) as error:
                    raise ValueError(f"{path} を読めません") from error
    found = _obsidian_vault_folder(hub)
    if found is None:
        try:
            config_path = layout.place(hub, "obsidian.json")
        except (KeyError, layout.Migrating, OSError):
            return
        if config_path.is_file() and not config_path.is_symlink():
            config = read_object(config_path, {})
            vault, folder = config.get("vault"), config.get("folder", "agent")
            if vault not in (None, "") and (not isinstance(vault, str) or not isinstance(folder, str)):
                raise ValueError(f"{config_path} の vault / folder の型が不正です")
        return
    vault, folder = found
    if not re.fullmatch(r"[\w-]+", folder):
        raise ValueError("ローカル Vault と直下のフォルダを指定してください")
    base = Path(vault) / folder
    _event_paths_conflict(base / "feed", base / "events", f"{folder}/feed")
    _event_paths_conflict(base / "feed.base", base / "events.base", "feed.base")
    for path in (base / "feed", base / "events", base / "feed.base", base / "events.base",
                 Path(vault) / ".gitignore", base / ".gitignore",
                 Path(vault) / ".git" / "info" / "exclude"):
        _check_rename_path(path)
        if path.is_file():
            _read_utf8(path)
    events = base / "feed" if (base / "feed").is_dir() else base / "events"
    if events.is_dir() and not events.is_symlink():
        check_unlinked(events)
        for path in events.rglob("*"):
            if path.is_symlink():
                raise ValueError("リンクは点検・削除しません")
            if path.is_file() and path.suffix in {".md", ".gitignore"}:
                _read_utf8(path)
    if base.is_dir() and not base.is_symlink():
        for path in base.rglob("*"):
            if path.is_symlink():
                continue
            if path.is_file() and path.suffix in {".md", ".base"}:
                _read_utf8(path)
    for name in ("today.md", "今日.md"):
        path = base / name
        _check_rename_path(path)
        if path.is_file():
            _read_utf8(path)


def _write_json(path: Path, data: dict) -> None:
    replace_file(path, json_text(data))


def migrate_event_config(hub: Path) -> list[str]:
    """設定キーは Vault と台帳のあとで切り替える。途中で止まっても再実行できる。"""
    hub = Path(hub)
    moved = []
    work = hub / layout.WORK
    if not work.is_dir():
        return moved
    for relative in (Path("obsidian.json"), Path("config/obsidian.json")):
        path = work / relative
        if not path.is_file() or path.is_symlink():
            continue
        data = read_object(path)
        if "feed" not in data:
            continue
        old, new = data.get("feed"), data.get("events")
        if not isinstance(old, dict) or (new is not None and not isinstance(new, dict)):
            raise ValueError(f"{path} の feed / events はオブジェクトにしてください")
        data["events"] = _merge_stop(old, new) if isinstance(new, dict) else dict(old)
        if _stopped_flag(old) or _stopped_flag(new):
            data["events"]["events"] = False
        del data["feed"]
        _write_json(path, data)
        moved.append(f"{path}: feed → events")
    config_path = hub / GOALIE_CONFIG
    if config_path.is_file() and not config_path.is_symlink():
        data = read_object(config_path)
        changed = False
        if "feed_triage" in data:
            old, new = data.get("feed_triage"), data.get("event_triage")
            if not isinstance(old, dict) or (new is not None and not isinstance(new, dict)):
                raise ValueError(f"{config_path} の feed_triage / event_triage はオブジェクトにしてください")
            data["event_triage"] = _merge_stop(old, new) if isinstance(new, dict) else dict(old)
            del data["feed_triage"]
            changed = True
        schedule = data.get("schedule")
        if isinstance(schedule, dict) and "feed_triage" in schedule:
            old, new = schedule.get("feed_triage"), schedule.get("event_triage")
            if new is None:
                schedule["event_triage"] = old
            elif old != new:
                # 両方あるときは新しい側を残し、止めている指定があれば止めを優先する。
                if isinstance(old, dict) and isinstance(new, dict):
                    schedule["event_triage"] = _merge_stop(old, new)
                else:
                    raise ValueError(f"{config_path} の schedule.feed_triage と schedule.event_triage が両方あります。"
                                     "上書きしません")
            del schedule["feed_triage"]
            changed = True
        if changed:
            _write_json(config_path, data)
            moved.append(f"{config_path}: feed_triage → event_triage")
    return moved


def migrate_event_hub(hub: Path) -> list[str]:
    """旧 feed 名の台帳・予約・依頼を events 名へ移す。設定キーはここでは触らない。"""
    hub = Path(hub)
    moved = []
    work = hub / layout.WORK
    if not work.is_dir():
        return moved
    found = _obsidian_vault_folder(hub)
    vault_folder = found[1] if found else "agent"
    # 台帳・予約・受け口。ロックファイルは移さない。平置きと layout 後の両方を見る。
    folders = [work, work / "ledger", work / "queue"]
    for old_name, new_name in OLD_EVENT_FILES:
        found_paths = [(folder / old_name, folder / new_name) for folder in folders
                       if (folder / old_name).exists() or (folder / old_name).is_symlink()
                       or (folder / new_name).exists() or (folder / new_name).is_symlink()]
        olds = [pair for pair in found_paths if pair[0].exists() or pair[0].is_symlink()]
        news = [pair for pair in found_paths if pair[1].exists() or pair[1].is_symlink()]
        if olds and news:
            raise ValueError(f"{old_name} と {new_name} が両方あります。上書きしません。"
                             "どちらを使うか決めてから初期設定を再実行してください")
        if len(olds) > 1:
            raise ValueError(f"{old_name} が複数の場所にあります。上書きしません")
        if olds:
            old, new = olds[0]
            if _rename_exclusive(old, new, old_name):
                moved.append(f"{old} → {new}")
    # 受け箱の依頼ラベル。QUEUE_DIRS の実行中状態も含めて改名し、台帳の job_id と揃える。
    box = hub / ".copilot-jobs"
    if box.is_dir():
        running = _running_old_jobs(hub)
        if running:
            names = "、".join(path.name for path in running)
            raise ValueError(f"実行中の依頼があります（{names}）。終わってから初期設定を再実行してください")
        for state in QUEUE_DIRS:
            folder = box / state
            if not folder.is_dir():
                continue
            for path in list(folder.iterdir()):
                renamed = _old_job_rename(path.name)
                if renamed:
                    _rename_exclusive(path, path.with_name(renamed), path.name)
    # 予約台帳と出来事台帳のノートパス。note 等の欄に限る。
    for folder in folders:
        for ledger_name in ("events.json", "event-triage.json", "event-cards.json", "event-recurrence.json"):
            ledger = folder / ledger_name
            if _rewrite_ledger_json(ledger, vault_folder):
                moved.append(f"{ledger}: ノートパスと依頼名")
        reserved = folder / "events"
        if reserved.is_dir() and not reserved.is_symlink():
            for path in reserved.glob("*.json"):
                if _rewrite_ledger_json(path, vault_folder):
                    moved.append(f"{path}: ノートパス")
    # 提案キューの origin と欄
    proposals = work / "discovery" / "proposals"
    if proposals.is_dir():
        for path in proposals.glob("*.json"):
            if not path.is_file() or path.is_symlink():
                continue
            try:
                row = read_object(path)
            except (OSError, ValueError) as error:
                print(f"提案を読めません: {path}", file=sys.stderr)
                raise ValueError(f"{path} を読めません") from error
            changed = False
            if row.get("origin") == "feed":
                row["origin"] = "events"
                changed = True
            if "feed_event" in row and "event_id" not in row:
                row["event_id"] = row.pop("feed_event")
                changed = True
            elif "feed_event" in row:
                del row["feed_event"]
                changed = True
            if "feed_note" in row and "event_note" not in row:
                row["event_note"] = _replace_folder_feed(str(row.pop("feed_note")), vault_folder)
                changed = True
            elif "feed_note" in row:
                del row["feed_note"]
                changed = True
            if isinstance(row.get("event_note"), str):
                rewritten = _replace_folder_feed(row["event_note"], vault_folder)
                if rewritten != row["event_note"]:
                    row["event_note"] = rewritten
                    changed = True
            if changed:
                text, bom, newline = _read_marked(path)
                dumped = json.dumps(row, ensure_ascii=False, indent=2) + "\n"
                _write_marked(path, dumped, bom, newline)
    return moved


def migrate_event_vault(hub: Path) -> list[str]:
    """Vault の feed と雛形・ノート欄・Git 除外を events 名へ移す。"""
    moved = []
    found = _obsidian_vault_folder(hub)
    if found is None:
        return moved
    vault, folder = found
    base = Path(vault) / folder
    if not base.is_dir():
        return moved
    vault_root = Path(vault)
    # 改名前に新名の除外を足す。旧規則は残し、読めないノートで止まっても除外が外れない。
    ignore_targets = (
        (vault_root / ".gitignore", False),
        (base / ".gitignore", True),
        (base / "feed" / ".gitignore", True),
        (base / "events" / ".gitignore", True),
        (vault_root / ".git" / "info" / "exclude", False),
    )
    for ignore, relative in ignore_targets:
        if _add_event_ignore_aliases(ignore, folder, relative=relative):
            moved.append(f"{ignore}: {folder}/events の除外を追加")
    if _rename_exclusive(base / "feed", base / "events", f"{folder}/feed"):
        moved.append(f"{base / 'feed'} → {base / 'events'}")
    if _rename_exclusive(base / "feed.base", base / "events.base", "feed.base"):
        moved.append(f"{base / 'feed.base'} → {base / 'events.base'}")
    events = base / "events"
    if events.is_dir() and not events.is_symlink():
        for path in events.rglob("*.md"):
            if path.is_symlink() or not path.is_file():
                continue
            text, bom, newline = _read_marked(path)
            updated = _replace_folder_feed(_frontmatter_migrate(text), folder)
            if updated != text:
                _write_marked(path, updated, bom, newline)
    base_file = base / "events.base"
    if base_file.is_file() and not base_file.is_symlink():
        text, bom, newline = _read_marked(base_file)
        updated = _replace_folder_feed(text, folder)
        for old, new in NOTE_TYPE_RENAMES:
            updated = updated.replace(old, new)
        updated = re.sub(r"(?<![A-Za-z0-9_])feed_id(?![A-Za-z0-9_])", "event_id", updated)
        if updated != text:
            _write_marked(base_file, updated, bom, newline)
    if base.is_dir() and not base.is_symlink():
        for path in base.rglob("*"):
            if path.is_symlink() or not path.is_file():
                continue
            if path.suffix not in {".md", ".base"}:
                continue
            if events in path.parents or path == base_file:
                continue
            text, bom, newline = _read_marked(path)
            updated = _replace_folder_feed(text, folder)
            if updated != text:
                _write_marked(path, updated, bom, newline)
    return moved


@contextmanager
def _event_migration_locks(hub: Path):
    """ハブのロックと triage ロックを取ってから移す。ロックファイル自体は移行しない。"""
    import event_triage
    import goalie
    hub = Path(hub)
    work = hub / layout.WORK
    if not work.is_dir():
        yield
        return
    stack = ExitStack()
    held = []
    try:
        try:
            stack.enter_context(goalie.locked(hub, wait=0))
        except goalie.Busy as error:
            raise ValueError("ハブが使用中です。終わってから初期設定を再実行してください") from error
        for name in OLD_EVENT_LOCKS:
            path = work / name
            if path.exists() or path.is_symlink():
                if not _lock_unused(path, event_triage.LOCK_STALE):
                    raise ValueError(f"{path} が使用中です。終わってから初期設定を再実行してください")
                path.unlink()
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            held.append(path)
            try:
                os.write(fd, str(os.getpid()).encode())
            finally:
                os.close(fd)
        yield
    finally:
        for path in held:
            path.unlink(missing_ok=True)
        stack.close()


def migrate_posts(data: dict) -> bool:
    """旧設定を移す。新旧が混在した場合はどちらの停止指定も優先する。"""
    discovery = data.get("discovery")
    collectors = discovery.get("collectors") if isinstance(discovery, dict) else None
    if not isinstance(collectors, dict) or OLD_POSTS not in collectors:
        return False
    old, new = collectors[OLD_POSTS], collectors.get("posts", {})
    if not isinstance(old, dict) or not isinstance(new, dict):
        raise ValueError("投稿の収集元はオブジェクトにしてください")
    merged = {**old, **new}
    for key in ("enabled", "harvest"):
        if old.get(key) is False or new.get(key) is False:
            merged[key] = False
    collectors["posts"] = merged
    del collectors[OLD_POSTS]
    return True


EVENTS_MODES = {
    "on": "使う（既定 6・13・20 時の候補収集では同じ投稿を扱いません）",
    "off": "使わない",
}
EVENTS_ANSWERS = {"1": "on", "0": "off"}
# 「今日」（goalie.json の today_pilot）。
TODAY_MODES = {
    "on": "使う（Copilot への受け渡しは別設定、依頼の OK は人）",
    "off": "使わない",
}
# ワークスペースにできないハブ（読めない目標の state.json がある）では使えないもの。
WORKSPACE_ONLY = "出来事一覧・提案・候補収集（既定は 6・13・20 時）"
DEFAULT_WIKI_DIR = "llm-wiki"
# ハブの自動実行が、依頼を別の作業セッションへ渡すときに Copilot が使うツール（ハブの policy.json の tools.allow）。
SESSION_TOOL = "create_session"
SESSION_TOOL_MODES = {"on": "許可する", "off": "許可しない"}
# ハブのフックの扱い（ハブの policy.json の tools.mode）。
HOOK_MODES = {"assist": "補助", "strict": "厳格"}
HOOK_ANSWERS = {"1": "assist", "0": "strict"}
# 前回のハブの場所。ハブの中の setup-state.json を見つけるために、ハブの外（ホーム）に置く。
LAST_HUB_FILE = ".goalie-setup.json"
MODES = (
    ("setup", "設定する"),
    ("check", "設定で変わる内容を見る（変更なし）"),
    ("restore", "控えの zip から復元する"),
    ("migrate", "ハブの .goalie の置き場所を移す・戻す"),
    ("wiki-migrate", "Wiki の移行・保存先変更"),
    ("approve-checks", "検査・設定コマンドを承認・登録する"),
    ("legacy", "旧設定・旧経路の点検と削除"),
    ("posts-normalize", "集約Markdownの正規化（BOM・LF・コードフェンス）"),
)
# 確認画面の項目の並び。番号はここから決まり、案内の文もこの番号を使う。
GROUPS = (
    ("保存場所", ("root_dir", "hub", "artifacts", "roots", "update_source")),
    ("Teamsとの受け渡し", ("sync", "test_request")),
    ("自動実行", ("dagu", "stay", "session_tool", "hook_mode", "retention")),
    ("Obsidian", ("obsidian", "wiki_dir")),
    ("Teams・メールの読み込み", ("posts_public", "posts_private", "posts_me", "posts_sources", "posts_copilot")),
    ("Obsidianに出す機能", ("events", "digest", "today", "today_vault")),
    ("業務係", ("routines",)),
)
FIELDS = {
    "root_dir": ("基準フォルダ", "ツールを置き、ほかの保存先の基準にします。"),
    "hub": ("管理フォルダ", "依頼と設定を管理します。既定は基準フォルダの hub です。"),
    "artifacts": ("成果物フォルダ", "作業結果を保存します。既定は基準フォルダの artifacts です。"),
    "roots": ("依頼先を探す範囲", "この範囲で依頼先のプロジェクトを探します。"),
    "update_source": ("更新元のフォルダ", "自動更新で取り込む Git の clone です。"),
    "sync": ("同期フォルダ", "Teams と依頼や結果を交換します。未定なら仮置きします。"),
    "test_request": ("試しの依頼を1件置く", "受け渡しの確認用です。既定では置きません。"),
    "dagu": ("定期実行の置き場所", "Dagu に登録すると定期実行が始まります。"),
    "stay": ("Copilotの待ち時間", "次の依頼を待つ時間です。既定は待ちません。"),
    "session_tool": ("作業セッションの作成", "Copilot が依頼を別のセッションへ渡すために使います。既定は許可します。"),
    "hook_mode": ("フックの扱い", "補助は危険な操作だけ承認を求めます。厳格は許可したもの以外を止めます。"),
    "obsidian": ("使うvault", "依頼や出来事を表示する場所です。選択が必要です。"),
    "wiki_dir": ("Wikiの置き場所", "まとめの保存先です。既定は vault 内の llm-wiki です。"),
    "posts_public": ("共有の書き出しフォルダ", "共有用の集約文書を読みます。置くだけでは共有になりません。"),
    "posts_private": ("非共有の書き出しフォルダ", "非共有の原文は vault・同期・検索索引の外に置きます。"),
    "posts_me": ("自分の呼び名", "自分宛ての投稿に印を付けます。未設定なら印を付けません。"),
    "posts_sources": ("取得元ごとの共有区分", "未登録は非共有です。チャット・DM は共有できません。"),
    "posts_copilot": ("非共有をCopilotに渡す", "未設定は渡しません。渡すと非共有の投稿も要約・提案・ナレッジの対象です。"),
    "retention": ("古い記録の片付け", "未設定は消しません。有効にするときは対象の件数と最古日を確認します。"),
    "events": ("出来事一覧", "既定は使います。止めると一覧への追加と振り分けが止まります。"),
    "digest": ("ナレッジのまとめ", "既定は一覧に追随します。止めると Wiki にまとめを追加しません。"),
    "today": ("今日のページ", "既定は表示のみです。止めると表示の更新と候補の配信が止まります。"),
    "today_vault": ("今日のノートを見る範囲",
                    "「今日」のある Vault が本人だけのものなら、非共有の問いもノートに出せます。"
                    "共有している・分からない場合は伏せたままです。"),
    "routines": ("業務係を使う", "定型業務の管理場所を作ります。既定では作りません。"),
}
DIGEST_MODES = {"1": "一覧に追随", "2": "独立ON", "0": "OFF"}
# 集約マークダウンの置き場所の項目 → goalie.json の posts の区分。
POSTS_PLACES = {"posts_public": "public", "posts_private": "private"}


def item(key: str) -> str:
    for number, (name, keys) in enumerate(GROUPS, 1):
        if key in keys:
            return f"{number}「{name}」の{keys.index(key) + 1}"
    raise ValueError(key)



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
    posts_public: list[str] | None = None
    posts_private: list[str] | None = None
    posts_me: list[str] | None = None
    events: str | None = None
    today: str | None = None
    session_tool: str | None = None
    hook_mode: str | None = None
    pin_source: bool = True   # 無人の自動更新だけが False にする（更新元の記録と新しい許可は人の操作でしか変えない）


def setup_home() -> Path:
    home = os.environ.get("GOALIE_SETUP_HOME")
    return Path(home).absolute() if home else Path.home()


def skill_homes(home: Path) -> dict[str, Path]:
    """インストーラーと同じホームを使う。Kiro がない PC では .kiro を作らない。"""
    homes = {"copilot": home / ".copilot"}
    custom = os.environ.get("KIRO_HOME")
    kiro = Path(custom).expanduser().absolute() if custom else home / ".kiro"
    if custom or kiro.is_dir() or shutil.which("kiro-cli") or shutil.which("kiro"):
        homes["kiro"] = kiro
    return homes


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


def remember(home: Path, **values) -> None:
    """この PC での前回の値（ハブ、install.py の導入元と選択）をホームに覚える。"""
    path = home / LAST_HUB_FILE
    if path.is_symlink():
        raise ValueError(f"前回の値を覚えるファイルにシンボリックリンクは使えません ({path})")
    try:
        data = read_object(path, {})
    except (OSError, ValueError, RecursionError):
        data = {}
    if all(key in data and data[key] == value for key, value in values.items()):
        return
    home.mkdir(parents=True, exist_ok=True)
    replace_file(path, json_text({**data, **values}))


def install_record(home: Path) -> dict:
    """install.py が覚えた導入元の clone（source）と、選んだリポジトリ内スキル（local_skills）。"""
    try:
        record = read_object(home / LAST_HUB_FILE).get("install")
    except (OSError, ValueError, RecursionError):
        return {}
    return record if isinstance(record, dict) else {}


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


def tool_names(policy: dict, key: str) -> list:
    """policy.json の tools.allow / tools.deny。形が違えば直さずに止める。"""
    tools = policy.get("tools", {})
    names = tools.get(key, []) if isinstance(tools, dict) else None
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        raise ValueError(f"policy.json の tools.{key} はツール名の配列にしてください")
    return names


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
        self.posts_changes = {}
        self.retention_change = None
        self.digest_choice = None
        self.picked_events: str | None = None
        self.picked_today: str | None = None
        self.today_match: tuple | None = None   # 「今日」の取得元の照合結果（条件, 不一致か）
        self.picked_dispatch: bool | None = None   # 「今日」の Copilot 配信を画面で選び直したときだけ
        self.picked_private_vault: bool | None = None   # 「今日」の Vault が本人専用かを画面で選んだときだけ
        self.picked_places: dict[str, list[str]] = {}
        self.picked_roots: list[str] | None = None
        self.picked_stay: int | None = None
        self.picked_wiki: str | None = None
        self.picked_session_tool: str | None = None
        self.picked_hook_mode: str | None = None
        self.test_request = bool(getattr(args, "test_request", False))
        self.local_skills: list[str] = []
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
        self.skill_homes = skill_homes(self.home)
        self.installed = install_record(self.home)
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
        # 配置したコピーは、自分が置かれている場所を基準にする（install.py で置き場所を変えた後も合う）。
        saved, here = self.settings.get("root_dir"), None
        if deployed_copy():
            here = HERE.parents[1]
            if not isinstance(saved, str) or not saved or path_for(saved).resolve() != here.resolve():
                saved = None
        self.root = self.setting("root_dir", self.args.root_dir, default, detected=here, saved=saved)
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
        self.posts_places = {key: self.places(key) for key in POSTS_PLACES}
        self.posts_me = self.names("posts_me", self.args.posts_me)
        self.events = self.events_mode()
        self.today, self.today_block = self.resolve_today()
        self.stay = self.copilot_stay()
        self.session_tool = self.session_tool_mode()
        self.hook_mode = self.resolve_hook_mode()
        self.wiki_dir = self.resolve_wiki_dir()
        self.requested_roots = self.resolve_roots()
        self.update_source = self.resolve_update_source()
        # install.py で選んだスキル。記録が無ければ前回の設定を保つ。
        for names in (self.installed.get("local_skills"), self.settings.get("local_skills")):
            if isinstance(names, list) and all(isinstance(name, str) for name in names):
                self.local_skills = [name for name in names if name not in RETIRED_SKILLS]
                break
        self.select_tools()

    def resolve_update_source(self) -> Path | None:
        """画面での変更、前回の値、install.py を動かした clone の順。使える clone だけを採る。"""
        for source, value in (("変更", self.picked.get("update_source")),
                              ("前回", self.settings.get("update_source")),
                              ("導入元", self.installed.get("source")), ("既定", REPO)):
            if isinstance(value, (str, Path)) and str(value):
                path = path_for(value)
                if usable_update_source(path):
                    self.sources["update_source"] = source
                    return path
        self.sources["update_source"] = "未定"
        return None

    def copilot_stay(self) -> int:
        """Copilot プロンプトの待機時間（分）。画面での変更、渡された値、前回の値の順。既定は待たない。"""
        for source, value in (("変更", self.picked_stay), ("指定", self.args.stay),
                              ("前回", self.settings.get("copilot_stay"))):
            if type(value) is int and value >= 0:
                self.sources["stay"] = source
                return value
        self.sources["stay"] = "既定"
        return 0

    def resolve_hook_mode(self) -> str:
        """フックを補助にするか。画面での変更、渡された値、今の policy.json の順。初回の既定は補助。"""
        for source, value in (("変更", self.picked_hook_mode), ("指定", self.args.hook_mode)):
            if value in HOOK_MODES:
                self.sources["hook_mode"] = source
                return value
        try:
            tools = read_object(self.hub / "policy.json", {}).get("tools")
            current = tools.get("mode") if isinstance(tools, dict) else None
        except (OSError, ValueError, RecursionError):
            current = None
        if current in HOOK_MODES or self.settings.get("hook_mode") in HOOK_MODES:
            self.sources["hook_mode"] = "前回"
            return current if current in HOOK_MODES else "strict"
        if not self.args.pin_source:
            self.sources["hook_mode"] = "未選択"      # 無人の更新では緩めない
            return "strict"
        self.sources["hook_mode"] = "既定"
        return "assist"

    def session_tool_mode(self) -> str:
        """作業セッションの作成を許可するか。画面での変更、渡された値、今の policy.json の順。初回の既定は許可する。

        一度書いた後に人が policy.json を直したら、選び直さないかぎりその状態に従う。
        """
        for source, value in (("変更", self.picked_session_tool), ("指定", self.args.session_tool)):
            if value in SESSION_TOOL_MODES:
                self.sources["session_tool"] = source
                return value
        try:
            allowed = SESSION_TOOL in tool_names(read_object(self.hub / "policy.json", {}), "allow")
        except (OSError, ValueError, RecursionError):
            allowed = False
        if allowed or self.settings.get("session_tool") in SESSION_TOOL_MODES:
            self.sources["session_tool"] = "前回"
            return "on" if allowed else "off"
        if not self.args.pin_source:
            self.sources["session_tool"] = "未選択"   # 無人の更新では、新しい許可を足さない
            return "off"
        self.sources["session_tool"] = "既定"
        return "on"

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

    def events_mode(self) -> str:
        """出来事一覧を、画面での変更、渡された値、前回の値の順に決める。どれもなければ使う（on）。"""
        try:
            data = read_object(layout.place(self.hub, "obsidian.json"), {})
            current = data.get("events", {})
            # ウィザードの確認中だけ、未移行の旧 feed から前回の停止を読む。実行時は events だけを見る。
            old = data.get("feed")
            if isinstance(old, dict):
                if "events" not in data:
                    current = old
                elif isinstance(current, dict):
                    current = _merge_stop(old, current)
                    if _stopped_flag(old) or _stopped_flag(current):
                        current = {**current, "events": False}
        except (OSError, ValueError):
            current = {}
        flag = current.get("events") if isinstance(current, dict) else None
        if isinstance(current, dict) and OLD_FEED in current:
            flag = current[OLD_FEED] is True and current.get("events", True) is True
        previous = ("on" if flag else "off") if isinstance(flag, bool) else (
            self.settings.get("events") if self.settings.get("events") in EVENTS_MODES
            else self.settings.get("feed"))
        for source, value in (("変更", self.picked_events), ("指定", self.args.events),
                              ("前回", previous)):
            if value in EVENTS_MODES:
                self.sources["events"] = source
                return value
        self.sources["events"] = "既定"
        return "on"

    def places(self, key: str) -> list[Path]:
        """集約マークダウンの置き場所（共有・非共有）。画面での変更、渡された値、goalie.json の今の値の順。既定はなし。"""
        try:
            config = read_object(self.hub / GOALIE_CONFIG, {})
            saved = posts.config_block(config, migrate=True).get(POSTS_PLACES[key])
        except (ValueError, OSError):
            saved = None
        for source, value in (("変更", self.picked_places.get(key)), ("指定", getattr(self.args, key, None)),
                              ("前回", saved)):
            if source == "変更" and key in self.picked_places:
                self.sources[key] = source
                return [path_for(path) for path in value]
            if isinstance(value, list) and value and all(isinstance(path, str) and path for path in value):
                self.sources[key] = source
                return [path_for(path) for path in value]
        self.sources[key] = ""
        return []

    def resolve_today(self) -> tuple[str, dict]:
        """「今日」を使うかと、goalie.json に書く {"today_pilot": 値}。

        画面での変更、渡された値、goalie.json の今の値の順。まだ書いたことが無ければ使う（on）。
        手で OFF にした値や消した項目は、選び直さないかぎりそのまま残す。
        """
        saved = saved_today(self.hub)
        current = (saved or {}).get("today_pilot")
        confirmed = self.picked_today == "on" and self.picked_dispatch is True   # 取得元を見せて確認済み
        kept = migrate_today_sources(current, confirmed=confirmed) if isinstance(current, dict) else {}
        for source, value in (("変更", self.picked_today), ("指定", self.args.today)):
            if value in TODAY_MODES:
                self.sources["today"] = source
                # 使わないときは enabled だけを変え、ほかの値は次に使うときのために残す。
                switch = {"enabled": True, "private_hub": True} if value == "on" else {"enabled": False}
                # 配信は画面で明示的に選んだときだけ変える（取得元などの手書きの値はそのまま）。
                if value == "on" and source == "変更" and self.picked_dispatch is not None:
                    switch["copilot_dispatch"] = self.picked_dispatch
                return self.with_private_vault(value, {"today_pilot": {**TODAY_DEFAULTS, **kept, **switch}})
        if saved is None:
            self.sources["today"] = "設定を読めないため変えません"
            return "off", {}
        if saved:
            self.sources["today"] = "前回"
            kept_saved = {"today_pilot": kept} if isinstance(current, dict) else saved
            return self.with_private_vault("on" if today_active(current) else "off", kept_saved)
        written = self.settings.get("today_pilot")
        if "today_pilot" in self.settings and not (isinstance(written, str) and written in TODAY_MODES):
            self.sources["today"] = "前回の設定が不正なため停止"
            return "off", {}
        if written in TODAY_MODES:
            self.sources["today"] = "前回"
            if (self.hub / GOALIE_CONFIG).exists():
                return "off", {}   # 前に書いた項目を人が消した
            return self.with_private_vault(written, {"today_pilot": {**TODAY_DEFAULTS, "enabled": written == "on"}})
        self.sources["today"] = "既定"
        return self.with_private_vault("on", {"today_pilot": dict(TODAY_DEFAULTS)})

    def today_sources_unmatched(self) -> bool:
        """確認画面用。「今日」の取得元が登録・実在と一致しないか。名前は出さない。

        集約の全件読みを伴うことがあるので、ハブ・設定ファイル・取得元が同じ間は前の結果を使う。
        """
        block = self.today_block.get("today_pilot") if isinstance(self.today_block, dict) else None
        if not isinstance(block, dict):
            return False
        try:
            info = path_stat(self.hub / GOALIE_CONFIG)
            key = (self.hub, info and (info.st_mtime_ns, info.st_size),
                   json.dumps([block.get("enabled"), block.get("sources")]))
            if self.today_match is None or self.today_match[0] != key:
                self.today_match = (key, posts.today_sources_unmatched(self.hub, block))
            return self.today_match[1]
        except (OSError, ValueError, TypeError, RecursionError):
            return False

    def with_private_vault(self, mode: str, block: dict) -> tuple[str, dict]:
        """画面で明示したときだけ private_vault を載せる。未選択では書き足さない。"""
        if self.picked_private_vault is None:
            return mode, block
        current = block.get("today_pilot") if isinstance(block, dict) else None
        if not isinstance(current, dict):
            return mode, block
        self.sources["today_vault"] = "変更"
        return mode, {"today_pilot": {**current, "private_vault": self.picked_private_vault}}

    def names(self, key: str, explicit) -> list[str]:
        """呼び名・チャンネルの一覧を、画面での変更、渡された値、前回の値の順に決める。既定は空。"""
        saved = self.settings.get(key)
        if key == "posts_me":
            try:
                config = read_object(self.hub / GOALIE_CONFIG, {})
                saved = posts.config_block(config, migrate=True).get("me", saved)
            except (ValueError, OSError):
                pass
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

    def existing_goalie_hooks(self) -> list[tuple[Path, Path]]:
        """ウィザードが確認できる既存のフック。手編集済みでも読み書きしない。"""
        return [(root, hook) for root in self.hook_folders()
                if (hook := root / HOOK_FILE).is_file()]

    def hook_folders(self) -> list[Path]:
        return hook_folders(self.hub, self.routine_folder, target_dirs(self.box))

    def effective_features(self, config: dict) -> dict:
        """反映した後の goalie.json で、batch が振り分けとまとめを動かすか（event_switch と同じ判定）。"""
        preview = json.loads(json.dumps(config if isinstance(config, dict) else {}))
        if not isinstance(preview.get("event_triage"), dict) and isinstance(preview.get("feed_triage"), dict):
            preview["event_triage"] = dict(preview["feed_triage"])
        elif isinstance(preview.get("event_triage"), dict) and isinstance(preview.get("feed_triage"), dict):
            preview["event_triage"] = _merge_stop(preview["feed_triage"], preview["event_triage"])
        if self.events == "on" and not isinstance(preview.get("event_triage"), dict):
            preview["event_triage"] = {}     # 一覧を使うときはウィザードが振り分けの設定を書く
        try:
            self.update_features(preview)
        except ValueError:
            pass
        return event_switch.effective_from(self.events == "on", preview)

    def feature_rows(self) -> dict[str, str]:
        readable = True
        try:
            config = read_object(self.hub / GOALIE_CONFIG, {})
            if "intake" in config:
                config["posts"] = posts.config_block(config, migrate=True)
        except (ValueError, OSError):
            self.note("管理フォルダの設定を読めません。以下は仮の値です。", alert=True)
            config = {}
            readable = False
        section = config.get("posts", {})
        block = {**(section if isinstance(section, dict) else {}), **self.posts_changes}
        # 設定を読めないときは未設定とは言わない（保存を確定しても記録できないため）。
        sources_block = block if readable and ("posts" not in config or isinstance(section, dict)) else section \
            if readable else "unreadable"
        digest = config.get("knowledge_digest")
        flag = digest.get("enabled") if isinstance(digest, dict) else None
        mode = self.digest_choice or ("2" if flag is True else "0" if flag is False else "1")
        followed = self.effective_features(config)["digest"]
        has_posts = bool((section if isinstance(section, dict) else {})
                         or self.posts_places["posts_public"] or self.posts_places["posts_private"])
        pending_pass = (self.confirming and not self.read_only and has_posts
                        and "allow_private_copilot" not in block
                        and "allow_private_copilot" not in self.posts_changes)
        if "allow_private_copilot" in self.posts_changes:
            copilot = "渡す" if self.posts_changes["allow_private_copilot"] else "渡さない"
        elif pending_pass:
            copilot = "渡す（保存を確定すると記録）"
        else:
            copilot = "渡す" if posts.allow_private(block) else "渡さない"
        retention_block = config.get("retention") if isinstance(config.get("retention"), dict) else {}
        if self.retention_change is True:
            retention_label = "消す（変更）"
        elif self.retention_change is False:
            retention_label = "消さない（変更）"
        elif retention_block.get("enabled") is True:
            retention_label = "消す"
        elif retention_block.get("enabled") is False:
            retention_label = "消さない"
        else:
            retention_label = "未設定（消さない）"
        return {
            "posts_sources": posts.sources_line(sources_block),
            "posts_copilot": copilot,
            "retention": retention_label,
            "events": "使う" if self.events == "on" else "使わない",
            "digest": DIGEST_MODES[mode] + (("（ON）" if followed else "（OFF）") if mode == "1" else ""),
            "today": today_label(self.today, self.today_block.get("today_pilot"),
                                 unmatched=self.today_sources_unmatched()),
            "today_vault": (
                "未設定（選択を反映できません）"
                if self.picked_private_vault is not None
                and not isinstance(self.today_block.get("today_pilot"), dict)
                else today_vault_label(self.today_block.get("today_pilot"))
            ),
        }

    def confirm_settings(self) -> bool:
        group = None
        while True:
            self.resolve_settings()
            vault = self.select_obsidian_vault()
            # 更新元が要るのは自動更新を使うときだけ。使わない人や ZIP で入手した人は、未選択のまま進める。
            needs_source = self.update_source is None and auto_update_on(self.hub)
            sync = f"{self.sync.as_posix()}（{self.sources['sync']}）" if self.sync else "未定（仮置き）"
            if self.sync:
                missing = [name for name in SYNC_DIRS if not (self.sync / name).is_dir()]
                if missing:
                    sync += f"（{', '.join(missing)} を作成）"
            elif self.sync_candidates:
                sync += f"（候補 {len(self.sync_candidates)} 件から選択）"
            rows = {
                "root_dir": self.root.as_posix(), "hub": self.hub.as_posix(),
                "artifacts": self.artifacts.as_posix(), "roots": ", ".join(self.requested_roots),
                "update_source": (self.update_source.as_posix() if self.update_source
                                  else "未選択（選んでください）" if needs_source
                                  else "未選択（自動更新を使うときに選択）"),
                "sync": sync, "dagu": self.dagu.as_posix(), "stay": self.stay_label(),
                "session_tool": SESSION_TOOL_MODES[self.session_tool],
                "hook_mode": HOOK_MODES[self.hook_mode],
                "obsidian": vault.as_posix() if vault else "未選択（選んでください）",
                "wiki_dir": self.wiki_dir,
                "routines": self.routine_folder.as_posix() if self.routine_folder else "使わない",
                "posts_me": ", ".join(self.posts_me) or "未設定（印付けをしない）",
                **{key: "; ".join(path.as_posix() for path in self.posts_places[key]) or "未指定"
                   for key in POSTS_PLACES},
                "test_request": ("置く" if self.test_request else "置かない") if self.sync else "同期先が未定のため置けない",
                **self.feature_rows(),
            }
            if group is not None:
                name, keys = GROUPS[group]
                print(f"\n{name}")
                for number, key in enumerate(keys, 1):
                    label, help_text = FIELDS[key]
                    source = self.sources.get(key) if key != "sync" else None
                    print(f"  {number}. {label}: {rows[key]}" + (f"（{source}）" if source else ""))
                    print(f"     {help_text}")
                answer = input("番号: 変更 / Enter: 戻る / q: 中止 > ").strip().lower()
                if not answer:
                    group = None
                elif answer == "q":
                    return False
                elif answer.isdecimal() and 1 <= int(answer) <= len(keys):
                    self.change(keys[int(answer) - 1])
                else:
                    print("表示された番号を入力してください。")
                continue
            print("\n設定内容")
            summaries = [
                f"基準 {rows['root_dir']}、管理 {rows['hub']}、成果物 {rows['artifacts']}、"
                f"探索 {rows['roots']}、更新元 {rows['update_source']}",
                f"{sync}、試しの依頼 {rows['test_request']}",
                f"{rows['dagu']}、Copilot {rows['stay']}、作業セッションの作成を{rows['session_tool']}、"
                f"フック {rows['hook_mode']}",
                f"{rows['obsidian']}、Wiki {self.wiki_dir}",
                f"共有用 {len(self.posts_places['posts_public'])}件、非共有用 {len(self.posts_places['posts_private'])}件、"
                f"呼び名{'あり' if self.posts_me else 'なし'}、{rows['posts_sources']}、非共有をCopilotに{rows['posts_copilot']}",
                f"一覧 {rows['events']}、まとめ {rows['digest']}、今日 {rows['today']}、"
                f"今日のノート {rows['today_vault']}",
                rows["routines"],
            ]
            for number, ((name, _), summary) in enumerate(zip(GROUPS, summaries, strict=True), 1):
                print(f"  {number}. {name}: {summary}")
            if vault is None:
                print(f"Obsidian の vault を {item('obsidian')} で選んでください。")
            if needs_source:
                print(f"更新元のフォルダを {item('update_source')} で選んでください。")
            for root, hook in self.existing_goalie_hooks():
                print(f'  既存フック: {hook.as_posix()}。goalie が置いたものは新しい内容に更新し、'
                      f'手編集したものは上書きせず .new に保存します。実行を再開する前に内容を確認します。')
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
                if needs_source:
                    print(f"更新元のフォルダを {item('update_source')} で選んでください。")
                    continue
                if not self.read_only:
                    self.record_empty_sources_if_unset()
                    self.record_new_defaults_if_unset()
                return True
            if answer == "q":
                return False
            if answer.isdecimal() and 1 <= int(answer) <= len(GROUPS):
                group = int(answer) - 1
            else:
                print(f"Enter、1 から {len(GROUPS)} の番号、q のいずれかを入力してください。")

    def pick_sources(self) -> None:
        answer = input("全登録を置換（teams=public, mail=private、0: 空の登録を保存して全て非共有、Enter: 変更しない） > ").strip()
        if not answer:
            return
        sources = {}
        for pair in [] if answer == "0" else answer.split(","):
            name, _, value = pair.partition("=")
            name, value = name.strip(), value.strip()
            if not name or value not in ("public", "private") or name in sources:
                print("取得元名を重複なく指定し、値は public か private にしてください。")
                return
            sources[name] = value
        forced = any(value == "public" and posts.private_class(name) == "fixed" for name, value in sources.items())
        try:
            if forced:
                raise ValueError
            posts.read_sources({"sources": sources})
        except ValueError:
            print("チャット・DM には個人の会話が含まれるため非共有に固定されています。")
            return
        self.posts_changes["sources"] = sources

    def record_empty_sources_if_unset(self) -> None:
        """保存を確定したときだけ、未設定の取得元を「すべて非共有」として記録する。表示では書かない。"""
        if "sources" in self.posts_changes:
            return
        path = self.hub / GOALIE_CONFIG
        try:
            config = read_object(path, {})
            block = posts.config_block(config, migrate=True)
        except (ValueError, OSError):
            return
        if posts.sources_state(block) != "unset":
            return
        self.posts_changes["sources"] = {}

    def record_new_defaults_if_unset(self) -> None:
        """対話で保存を確定したときだけ、未設定の非共有 Copilot 渡しを新既定（渡す）として記録する。"""
        if "allow_private_copilot" in self.posts_changes:
            return
        path = self.hub / GOALIE_CONFIG
        try:
            config = read_object(path, {})
            block = posts.config_block(config, migrate=True)
        except (ValueError, OSError):
            return
        if "allow_private_copilot" in block:
            return
        if not (block or self.posts_places["posts_public"] or self.posts_places["posts_private"]):
            return
        self.posts_changes["allow_private_copilot"] = True

    def pick_retention(self) -> None:
        """保持日数の削除は、自動実行と同じ対象の件数と最古日を示して確認したときだけ有効にする。"""
        import retention
        try:
            config = read_object(self.hub / GOALIE_CONFIG, {})
            count, oldest, days, problems = retention.preview_all(
                self.hub, config if isinstance(config, dict) else {})
        except (OSError, ValueError, TypeError) as error:
            print(f"対象を調べられませんでした（{error}）。")
            return
        incomplete = "（不完全）" if problems else ""
        print(f"{days} 日より古い記録の候補: {count} 件{incomplete}、最古 {oldest}")
        if problems:
            print("走査できない対象があるため、件数は不完全です。有効化は保留します。")
        answer = input("自動の片付け（1: 有効にする、0: 止める、Enter: 変更しない） > ").strip()
        if answer == "1":
            if problems:
                print("件数を確定できないので有効にできません。")
                return
            confirm = input("この件数と最古日を確認して有効にしますか（y: 有効にする、それ以外: やめる） > ").strip().lower()
            if confirm == "y":
                self.retention_change = True
        elif answer == "0":
            self.retention_change = False
        elif answer:
            print("1 か 0 を入力してください。")

    def change(self, key: str) -> None:
        """確認画面で選んだ項目を変える。"""
        if key == "root_dir":
            self.pick("root_dir", "ルートフォルダ")
        elif key == "hub":
            self.pick("hub", "ハブのフォルダ")
        elif key == "sync":
            self.pick("sync", "SharePoint の同期先", self.sync_candidates, "未定にする")
        elif key == "dagu":
            self.pick("dagu", "Dagu の DAG フォルダ", [self.dagu_dags] if self.dagu_dags else [])
        elif key == "obsidian":
            self.pick("obsidian", "Obsidian の vault",
                      [path for path, _ in detect_obsidian_vaults(obsidian_settings_path(self.home))])
        elif key == "routines":
            self.pick("routines", "業務係ワークスペース", [self.root / "routines"], "使わない")
        elif key == "posts_public":
            self.pick_places(key, "集約マークダウンの共有の置き場所")
        elif key == "posts_private":
            self.pick_places(key, "集約マークダウンの非共有の置き場所（DM など。同期・Git の外）")
        elif key == "posts_me":
            self.pick_names("posts_me", "本人の呼び名（Teams の表示名・メンション名など）")
        elif key == "posts_sources":
            self.pick_sources()
        elif key == "posts_copilot":
            answer = input("非共有をCopilotに渡す（1: 渡す、0: 渡さない、Enter: 変更しない） > ").strip()
            if answer in ("1", "0"):
                self.posts_changes["allow_private_copilot"] = answer == "1"
            elif answer:
                print("1 か 0 を入力してください。")
        elif key == "retention":
            self.pick_retention()
        elif key == "digest":
            answer = input("まとめ（1: 一覧に追随、2: 独立に動かす、0: 止める、Enter: 変更しない） > ").strip()
            if answer in DIGEST_MODES:
                self.digest_choice = answer
            elif answer:
                print("1、2、0 のいずれかを入力してください。")
        elif key == "events":
            self.pick_events()
        elif key == "today":
            self.pick_today()
        elif key == "today_vault":
            self.pick_today_vault()
        elif key == "artifacts":
            self.pick("artifacts", "成果物フォルダ", [self.root / "artifacts"])
        elif key == "roots":
            self.pick_roots()
        elif key == "update_source":
            self.pick_update_source()
        elif key == "stay":
            self.pick_stay()
        elif key == "session_tool":
            answer = input("作業セッションの作成（1: 許可する、0: 許可しない、Enter: 変更しない） > ").strip()
            if answer in EVENTS_ANSWERS:
                self.picked_session_tool = EVENTS_ANSWERS[answer]
            elif answer:
                print("1 か 0 を入力してください。")
        elif key == "hook_mode":
            answer = input("フックの扱い（1: 補助、0: 厳格、Enter: 変更しない） > ").strip()
            if answer in HOOK_ANSWERS:
                self.picked_hook_mode = HOOK_ANSWERS[answer]
            elif answer:
                print("1 か 0 を入力してください。")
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

    def pick_update_source(self) -> None:
        candidates = []
        saved = self.settings.get("update_source")
        source = self.installed.get("source")
        for path in (path_for(source) if isinstance(source, str) and source else None, REPO,
                     path_for(saved) if isinstance(saved, str) and saved else None):
            if path is not None and usable_update_source(path) and path not in candidates:
                candidates.append(path)
        self.pick("update_source", "更新元のフォルダ", candidates)
        chosen = self.picked.get("update_source")
        if not chosen:
            return
        path = path_for(chosen)
        error = update_source_error(path)
        if error:
            print(error)
            self.picked.pop("update_source", None)
        else:
            self.picked["update_source"] = str(path)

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
            print("依頼先を探す範囲は targets.json で指定済みです。変更はそのファイルで行います。")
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

    def pick_events(self) -> None:
        answer = input("出来事一覧（1: 使う、0: 使わない、Enter: 変更しない） > ").strip()
        if answer in EVENTS_ANSWERS:
            self.picked_events = EVENTS_ANSWERS[answer]
        elif answer:
            print("1 か 0 を入力してください。")

    def pick_places(self, key: str, label: str) -> None:
        answer = input(f"{label}（絶対パス。; 区切りで複数、0: 使わない、Enter: 変更しない） > ").strip()
        if answer == "0":
            self.picked_places[key] = []
            return
        paths = [part.strip().strip('"') for part in answer.split(";")]
        paths = [path for path in paths if path]
        if not paths:
            return
        relative = [path for path in paths if not Path(path).expanduser().is_absolute()]
        if relative:
            print(f"置き場所は絶対パスで入力してください（{', '.join(relative)}）。")
        else:
            self.picked_places[key] = paths

    def pick_today(self) -> None:
        answer = input("「今日」（1: 使う・表示のみ、2: 使う・Copilot配信あり、0: 使わない、Enter: 変更しない） > ").strip()
        if answer in ("1", "0"):
            self.picked_today = EVENTS_ANSWERS[answer]
            self.picked_dispatch = False if answer == "1" else None
        elif answer == "2":
            current = (saved_today(self.hub) or {}).get("today_pilot")
            kept = migrate_today_sources(current, confirmed=True) if isinstance(current, dict) else {}
            block = {**TODAY_DEFAULTS, **kept}
            sources = block.get("sources")
            names = "・".join(str(name) for name in sources) if isinstance(sources, list) and sources else "なし"
            print(f"Copilot に渡す取得元: {names}。このハブを他人と共有していない（本人専用ハブ）として扱います。")
            if input("この内容で配信しますか（y: はい、Enter: やめる） > ").strip().lower() == "y":
                self.picked_today, self.picked_dispatch = "on", True
            else:
                print("配信の設定は変えませんでした。")
        elif answer:
            print("1、2、0 のいずれかを入力してください。")

    def pick_today_vault(self) -> None:
        print("「今日」ノートのある Vault は、あなた本人だけが見るものですか？")
        print("共有している、または分からない場合は 0 を選ぶと、非共有の問いなどを伏せます（未設定でも伏せます）。")
        answer = input("（1: 本人だけ、0: 共有している・分からない、Enter: 変更しない） > ").strip()
        if answer in ("1", "0"):
            self.picked_private_vault = answer == "1"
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
        if self.settings.get("feed") in EVENTS_MODES:
            previous = self.settings.get("events")
            saved = self.settings.pop("feed")
            self.settings["events"] = "off" if "off" in (previous, saved) else (
                previous if previous in EVENTS_MODES else saved)
        for suffix in ("public", "private", "me", "sources", "copilot"):
            old_key = f"intake_{suffix}"
            if old_key in self.settings:
                self.settings.setdefault(f"posts_{suffix}", self.settings.pop(old_key))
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
        if targets.is_symlink():
            raise ValueError(f"targets.json のシンボリックリンクを確認してください ({targets})")
        data = read_object(targets, {})

        def with_hub(current):
            table = current.get("targets", {})
            if not isinstance(table, dict):
                raise ValueError(f"{targets} の targets はオブジェクトにしてください")
            updated = {**current, "targets": dict(table)}
            # 同期先が未選択（仮の置き場所）なら Teams の受付を新たに有効にしない。
            if self.sync is None:
                return updated
            def is_hub(entry):
                return (isinstance(entry, dict) and isinstance(entry.get("dir"), str)
                        and Path(entry["dir"]).is_absolute()
                        and os.path.normcase(str(Path(entry["dir"]).resolve())) == os.path.normcase(str(self.hub.resolve())))
            if "hub" in table:
                # 手動の同名設定を上書きしない。同じハブの mode が未指定なら、不足分だけ補う。
                entry = table["hub"]
                if is_hub(entry) and "mode" not in entry and "gitlab_project" not in entry:
                    updated["targets"]["hub"] = {**entry, "mode": "result"}
            elif not any(name.lower() == "hub" or is_hub(entry) for name, entry in table.items()):
                updated["targets"]["hub"] = {
                    "dir": self.hub.as_posix(), "mode": "result", "description": "ハブでの調査・資料作成",
                }
            entry = updated["targets"].get("hub")
            if is_hub(entry) and entry.get("mode") == "result":
                updated.setdefault("default", "hub")
            return updated

        desired = with_hub(data)
        if self.sync is not None:
            if desired != data and desired["targets"].get("hub") != data.get("targets", {}).get("hub"):
                self.note("Teamsとの受け渡し用にハブの宛先 hub（result）を補います。")
            elif "hub" not in desired["targets"]:
                self.note("ハブと同じ場所・名前の宛先があるため、既存の宛先名を使ってください。")
            else:
                self.note("既存の hub 宛先の設定を保持します。")
            if "default" not in data and desired.get("default") == "hub":
                self.note("既定の宛先が未設定のため hub を指定します。")

        convert = self.make_workspace
        if convert:
            self.note(f"ハブをワークスペースにします（goalie goal init --workspace と同じ。既存の policy.json はそのまま）。{WORKSPACE_ONLY}が使えます。")
        elif not supports_proposal_sync(self.hub):
            self.note(f"ハブに読めない目標の state.json があるため、ワークスペースにできません。{WORKSPACE_ONLY}は使えません。"
                      "state.json を直すか別のハブを選んで再実行します。", alert=True)

        def create():
            self.runner.ensure_box(self.box)
            with self.runner.result_export_lock(self.box / self.runner.TARGETS_LOCK, blocking=True):
                if targets.is_symlink():
                    raise ValueError(f"targets.json のシンボリックリンクを確認してください ({targets})")
                current = read_object(targets, {})
                updated = with_hub(current)
                if updated != current:
                    self.runner.save_targets(self.box, updated)
            # 以前の「ワークスペースにしない」の記録は使わない。
            self.settings.pop("workspace", None)
            if convert:
                name = self.hub.name if re.fullmatch(r"[^\s【】]{1,40}", self.hub.name) else "hub"
                self.goalie("goal", "init", "--dir", str(self.hub), "--name", name, "--workspace")
                self.note(f"ハブをワークスペースにしました（名前 {name}）。")

        ready = (desired == data and all((self.box / name).is_dir() for name in QUEUE_DIRS)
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

    def review_missing_scopes(self) -> None:
        """通常設定の読み込み段でだけ、欠落した旧取得範囲の監視解除を確認する。"""
        candidates = posts.missing_scope_candidates(self.hub)
        if not candidates:
            return
        if self.read_only or not self.confirming:
            self.note(f"旧取得範囲の監視解除候補が {len(candidates)} 件あります。通常の対話設定で確認できます。")
            return
        entries = sorted(candidates.items(), key=lambda row: (row[1][1], row[1][2], row[1][0]))
        print("\n現在の集約に見つからない取得範囲（使わなくなったものだけ監視解除できます）")
        for number, (_, (root, source, scope)) in enumerate(entries, 1):
            # 端末上で示すだけ。投稿本文も ID も表示・記録しない。
            print(f"  {number}. {source!r} / {scope!r} （{root!r}）")
        print("取得・集約とDaguを停止し、廃止した範囲だけを選んでください。原文・投稿履歴・既読・印は保持します。")
        while True:
            answer = input("解除する番号（カンマ区切り / all: 全件 / Enter: 何もしない） > ").strip().lower()
            if not answer:
                return
            parts = [part.strip() for part in answer.split(",")]
            if answer == "all":
                selected = dict(entries)
            elif all(n.isdecimal() and 1 <= int(n) <= len(entries) for n in parts):
                selected = dict(entries[int(n) - 1] for n in parts)
            else:
                print("表示された番号か all を入力してください。")
                continue
            count = posts.retire_missing_scopes(self.hub, selected)
            self.note(f"旧取得範囲の監視を {count} 件解除しました（原文・版台帳・投稿履歴はそのまま）。", alert=True)
            return

    def aggregate_markdown(self) -> str:
        public, private = self.posts_places["posts_public"], self.posts_places["posts_private"]
        if public or private:
            self.note(f"集約マークダウンの置き場所（共有 {'; '.join(p.as_posix() for p in public) or 'なし'}、"
                      f"非共有 {'; '.join(p.as_posix() for p in private) or 'なし'}）を {GOALIE_CONFIG.as_posix()} の posts に記録します。")
            self.note("goalie は集約マークダウンを読むだけで、書き換えません。取得と集約は外の仕組みが行います。")
            self.note("投稿から作った依頼・提案・まとめは毎日の棚卸しで照合し、非共有になった投稿の分は止めます。"
                      "結果は一括診断（system doctor）の「派生物の出典照合」の行で確かめます。")
        else:
            self.note(f"集約マークダウンの置き場所が未指定です。確認画面の {item('posts_public')}・{item('posts_private')} で指定すると、"
                      "出来事一覧・「今日」・印付けが集約マークダウンを読みます。")
        for path in [*public, *private]:
            if not path.is_dir():
                self.note(f"{path.as_posix()} はまだありません（外の仕組みが作ります）。")
        overlap = self.places_overlap()
        if overlap:
            self.note("集約マークダウンの共有と非共有の置き場所が重なっています。別のフォルダにしてください"
                      "（重なった置き場所は goalie.json に書きません）。", alert=True)
        for path in private:
            for label, place in (("Obsidian の vault", self.vault), ("同期先", self.sync)):
                if place is not None and path.resolve().is_relative_to(place.resolve()):
                    self.note(f"非共有の置き場所 {path.as_posix()} が{label}の中にあります。同期・検索の索引の外に置いてください。",
                              alert=True)
        if not overlap:
            self.review_missing_scopes()
        # 設定に反映しない重複指定で、共有フォルダを除外しない。
        privacy_rules = {path: posts.INBOX_IGNORE for path in self.written_places()[1] if path.is_dir()}
        if self.knowledge_wiki:
            privacy_rules.setdefault(self.knowledge_wiki, posts.WIKI_IGNORE)
            privacy_rules[self.knowledge_wiki / "private"] = posts.INBOX_IGNORE
        privacy_ready = all(before == after for _, before, after in (
            posts.gitignore_content(place, rules) for place, rules in privacy_rules.items()))
        self.note("Git 除外: posts.private と Wiki の private/ だけを対象にします。")
        self.note("既に Git で追跡・コミットしたデータは自動削除しません。同期前に索引・履歴を確認してください。")

        policy = self.hub / "policy.json"
        sync = supports_proposal_sync(self.hub)
        events = self.events_plan(sync)
        listing = events == "on"
        enable = (bool(self.posts_me) or listing) and sync
        missing = enable and (policy.is_symlink() or not policy.is_file())
        pending = harvest = migrate = False
        if missing:
            self.note(f"{policy} が無いため、harvest の投稿（posts）は未設定です。", alert=True)
        else:
            data = read_object(policy) if (enable or events) and policy.is_file() and not policy.is_symlink() else {}
            migrate = migrate_posts(data)
            if enable:
                discovery = data.get("discovery") if isinstance(data.get("discovery"), dict) else {}
                collectors = discovery.get("collectors") if isinstance(discovery.get("collectors"), dict) else {}
                collector = collectors.get("posts", {})
                if isinstance(collector, dict) and collector.get("enabled") is False:
                    self.note("投稿の収集は停止したままにします（再開は設定ファイルで enabled を true にします）。")
                    pending = False
                else:
                    pending = not self.posts_collector_enabled(data)
                if pending and data.get("discovery", {}).get("enabled") is False:
                    self.note("候補収集（既定は 6・13・20 時）は停止したまま、収集元だけを設定します。")
                    pending = data["discovery"].get("collectors", {}).get("posts", {}).get("enabled") is not True
                elif pending:
                    self.note(f"{policy} の discovery.enabled と discovery.collectors.posts.enabled を true にします。"
                              + ("出来事ノートから作った提案の出典を照合するのに使います。" if listing
                                 else "印の付いた項目を harvest が提案の材料として拾います。"))
                    self.note("discovery.enabled を true にすると、無効にしていない既定の収集元（goalie・plans・skill_feedback）も動きます。")
            if events:
                harvest = self.harvest_stopped(data) != listing and (
                    listing or self.sources["events"] in ("変更", "指定"))
                if harvest and events == "on":
                    self.note(f"{policy} の discovery.collectors.posts.harvest を false にし、"
                              "候補収集（harvest、既定は 6・13・20 時）が投稿を拾わないようにします。同じ出来事が再び提案になるのを防ぎます。")
                elif harvest:
                    self.note(f"{policy} の discovery.collectors.posts.harvest を外し、候補収集（harvest、既定は 6・13・20 時）が"
                              "投稿をまた拾うようにします。")
        obsidian = layout.place(self.hub, "obsidian.json")
        switch = bool(events) and self.events_flag(obsidian) is not listing

        def create():
            if events or self.sources.get("events") != "既定":
                # 再実行と goalie system drift が同じ選択を使えるように残す（選んだものは使える条件が揃う前でも残す。
                # 既定の「使う」は、実際に反映したときだけ残す）。
                self.settings["events"] = self.events
            tracked = False
            for place, rules in privacy_rules.items():
                posts.ensure_gitignore(place, rules)
                # Wiki 全体には利用者の除外規則もある。追跡の確認は private/ 内だけで行う。
                if rules == posts.INBOX_IGNORE and posts.tracked_ignored(place):
                    tracked = True
                    self.note(f"{place} に除外対象で既に Git 追跡中のファイルがあります。"
                              "Git 同期前に索引と履歴を確認してください（自動削除しません）。", alert=True)
            if pending or harvest or migrate:
                with self.runner.result_export_lock(self.box / self.runner.TARGETS_LOCK, blocking=True):
                    data = read_object(policy)
                    migrate_posts(data)
                    if pending:
                        discovery = data.setdefault("discovery", {})
                        discovery.setdefault("enabled", True)
                        discovery.setdefault("collectors", {}).setdefault("posts", {})["enabled"] = True
                    self.posts_collector_enabled(data)
                    if harvest:
                        collector = data.setdefault("discovery", {}).setdefault("collectors", {}).setdefault(
                            "posts", {})
                        if events == "on":
                            collector["harvest"] = False
                        else:
                            collector.pop("harvest", None)
                    self.runner.write_export_json(policy, data)
            if switch:
                if not obsidian.is_file() or obsidian.is_symlink():
                    self.note(f"{obsidian} が無いため、出来事一覧は未設定です。Obsidian の vault を設定して再実行します。",
                              alert=True)
                    return "未設定"
                config = read_object(obsidian)
                section = config.setdefault("events", {})
                if not isinstance(section, dict):
                    raise ValueError("obsidian.json の events はオブジェクトにしてください")
                section.pop(OLD_FEED, None)
                section["events"] = listing
                self.runner.write_export_json(obsidian, config)
            # policy.json が無くても、出来事一覧の切り替え（obsidian.json）は済ませてから未設定と返す。
            return "要確認" if tracked or overlap else ("未設定" if missing else None)

        value = json.dumps({"public": [str(p) for p in public], "private": [str(p) for p in private]}, ensure_ascii=False)
        ready = not overlap and not missing and not pending and not migrate and not harvest and not switch and privacy_ready
        return self.configured("aggregate_markdown", value, ready, create)

    def events_plan(self, sync: bool) -> str:
        """出来事一覧の選択を、使える条件と今の設定に照らして説明し、反映する値を返す。"""
        if not sync:
            if self.events != "off" and not self.make_workspace:
                self.note("ハブをワークスペースにできないため、出来事一覧は使えません。", alert=True)
            return ""
        if self.events == "off":
            self.note("出来事一覧は使いません（obsidian.json の events.events を false にします）。")
            return "off"
        self.note("出来事一覧を使います。毎分の goalie run の vault の段が、書き出しの新着を"
                  " Obsidian の events/ に出来事ノートとして出し、「提案を作る」を押した出来事だけを提案の下書きに回します。")
        self.note("下書きは定期実行から依頼を受けたハブの Copilot 作業セッションが書き、ideas/ に提案ノートとして出ます。"
                  "1 日の下書きの上限などは obsidian.json の events で変えられます。")
        if not self.posts_me:
            self.note(f"本人の呼び名（確認画面の {item('posts_me')}）が無いと印付けをしないため、出来事の方向性は"
                      "期限と再発だけから付きます。")
        return self.events

    @staticmethod
    def events_flag(path: Path) -> bool | None:
        config = read_object(path, {}) if path.is_file() and not path.is_symlink() else {}
        section = config.get("events", {})
        if not isinstance(section, dict):
            raise ValueError("obsidian.json の events はオブジェクトにしてください")
        return None if OLD_FEED in section else section.get("events") is True

    @staticmethod
    def harvest_stopped(data: dict) -> bool:
        """候補収集（harvest、既定は 6・13・20 時）が投稿を拾わない設定か。"""
        Wizard.posts_collector_enabled(data)
        return data.get("discovery", {}).get("collectors", {}).get("posts", {}).get("harvest") is False

    @staticmethod
    def posts_collector_enabled(data: dict) -> bool:
        discovery = data.get("discovery", {})
        if not isinstance(discovery, dict):
            raise ValueError("policy.json の discovery はオブジェクトにしてください")
        collectors = discovery.get("collectors", {})
        if not isinstance(collectors, dict):
            raise ValueError("policy.json の discovery.collectors はオブジェクトにしてください")
        collector = collectors.get("posts", {})
        if not isinstance(collector, dict):
            raise ValueError("policy.json の discovery.collectors.posts はオブジェクトにしてください")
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
        self.note("振られたフォルダのセッションが、そのフォルダの .statemachine と共通フォルダから説明を見て選びます。")
        if self.read_only:
            self.note("targets.json の不足キーを補い、goalie system targets sync で振り先とマシン索引を更新します。")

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
        self.goalie("system", "targets", "sync", "--dir", str(self.hub))

    def select_tools(self) -> None:
        """goalie と change-watch は、いつもルート配下に置く。"""
        launcher = "change-watch.pyz" if self.windows else "change-watch"
        self.change_watch = self.root / "tools/change-watch" / launcher
        self.goalie_path = self.root / "tools/goalie/goalie.py"
        self.note(f"change-watch {self.change_watch.as_posix()}。")
        self.note(f"goalie {self.goalie_path.as_posix()}。")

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

    def goalie_setup(self) -> str:
        """配置済みの goalie を確かめ、その runner を使う。ファイルは変えない。"""
        directory = self.goalie_path.parent
        names = [*GOALIE_MODULES, *(f"dags/{name}" for name in DAG_TEMPLATE_FILES)]
        missing = [name for name in names if not (directory / name).is_file()]
        if missing:
            raise ValueError(f"{directory} に goalie が入っていないか、ファイルが足りません（{', '.join(missing[:3])}"
                             f"{' ほか' if len(missing) > 3 else ''}）。{INSTALL_HINT}")
        # 新しい雛形で作った設定を、古いコピーに読ませない。リンクは利用者の持ち物なので、そのまま使う。
        if any(not (directory / name).is_symlink() and not same_bytes(HERE / name, directory / name) for name in names):
            raise ValueError(f"{directory} の goalie は、起動した goalie と版が違います。{INSTALL_HINT}")
        if self.read_only:
            return "済"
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
        bridge = self.root / "change-watch" / BRIDGE_NAME
        missing = [str(path) for path in (self.change_watch, bridge) if not path.is_file()]
        if missing:
            raise ValueError(f"change-watch が入っていません（{'、'.join(missing)}）。{INSTALL_HINT}")
        return "済"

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
        self.bridge = directory / BRIDGE_NAME
        state = directory / "state"
        self.note(f"change-watch 設定 {self.config}、状態 {state}、プラグイン {self.bridge}。")
        if not self.read_only:
            state.mkdir(parents=True, exist_ok=True)
        status = self.generated_file(self.config, render_change_watch(self.sync_path, state))
        if self.read_only and status == "済" and not state.is_dir():
            return "未設定"
        return status

    def apply_today(self) -> None:
        """「今日」を選び直したときは、手編集のある goalie.json でも today_pilot だけを書き換える。

        手編集のあるファイルは残して .new を作る決まりだが、止める選択が別ファイルに出るだけでは止まらないため。
        """
        path = self.hub / GOALIE_CONFIG
        if path.parent.resolve() != self.hub.resolve() / GOALIE_CONFIG.parent:
            raise ValueError("goalie.json の保存先にリンクは使えません")
        if ((self.sources["today"] not in ("変更", "指定") and self.picked_private_vault is None)
                or not (path.exists() or path.is_symlink())):
            return
        if not isinstance(self.today_block.get("today_pilot"), dict):
            if self.picked_private_vault is not None:
                self.note("「今日」の設定が無いため、今日のノートを見る範囲の選択を反映していません。", alert=True)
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

    def apply_migrated_today_sources(self) -> None:
        """手編集の goalie.json でも、旧既定ちょうどの today_pilot.sources だけを新既定へ置き換える。

        配列の部分だけを書き換え、ほかの内容と書式は保つ。場所を特定できなければ書かず、.new に任せる。
        確認画面で移すと示していないとき（配信中で選び直していないときなど）も書かない。
        共有区分（posts.sources）は変えない。today_pilot.sources への追加は共有の許可ではない。
        """
        path = self.hub / GOALIE_CONFIG
        if self.read_only or not path.is_file() or path.is_symlink() or self.unedited(path):
            return   # 手編集の無いファイルは generated_file が更新する
        planned = self.today_block.get("today_pilot")
        if not isinstance(planned, dict) or planned.get("sources") != list(POSTS_SOURCES):
            return
        if path.parent.resolve() != self.hub.resolve() / GOALIE_CONFIG.parent:
            return
        try:
            text = path.read_bytes().decode("utf-8")   # BOM と改行も元のまま残す
            data = json.loads(text.removeprefix("\ufeff"))
            current = data.get("today_pilot") if isinstance(data, dict) else None
            migrated = migrate_today_sources(current)
            if migrated is current:
                return
            content = replace_old_today_sources(text)
            if content is None or json.loads(content.removeprefix("\ufeff")) != {**data, "today_pilot": migrated}:
                return
        except (OSError, ValueError, RecursionError):
            return
        replace_file(path, content)
        self.note(f"{path} の today_pilot.sources を実名の既定へ合わせました（共有区分は変えていません）。")

    def note_today(self) -> None:
        path = self.hub / GOALIE_CONFIG
        if self.today == "off":
            self.note(f"「今日」は使いません。使うときは確認画面の {item('today')} で 1 を選びます。")
            return
        self.note("「今日」を使います。agent-cycle の goalie vault today-sync が毎分 Vault の agent/today.md と依頼を同期します。候補作成は既定15分間隔です。本人の候補確認・採否は proposal、受付後の依頼は request が扱います。実機確認はこれからです。")
        self.note("既存環境ではウィザードを再実行し、更新後の DAG・プロンプト・設定を使います。手編集がある場合は元を残し、生成した .new と比較して必要な変更だけを反映します。")
        self.note("Copilot への自動受け渡しは別設定です。送ってよい取得元と Copilot の実行先を確認してから、"
                  "today_pilot.sources を絞り、today_pilot.copilot_dispatch を true にしてください。")
        self.note("today_pilot.sources は「今日」が読む取得元です。ここに足しても posts.sources の共有区分は変わりません。"
                  "Teams のチャット・DM は常に非共有、会議は既定で非共有のままです。")
        block = self.today_block.get("today_pilot")
        if isinstance(block, dict) and block.get("sources") == OLD_TODAY_SOURCES and block.get("copilot_dispatch") is True:
            self.note("Copilot へ配信中のため、「今日」の取得元を以前の既定のままにしました。今の既定に合わせると配信する対象が広がります。"
                      f"合わせるときは、確認画面の {item('today')} で 2 を選び、取得元を確認してください。")
        self.note("元の会話を確認したら、Meta Bind が有効なノートで確認を記録してから OK を押します。取り消しもノートでできます。送信・コミットは本人のみです。")
        self.note("private_hub はハブを他人と共有していないという宣言です。共有しているハブでは止めてください。")
        self.note(f"全体を止めるときは、確認画面の {item('today')} で 0 を選ぶか、{path} の today_pilot.enabled を false にします。"
                  "Copilot だけ止めるには copilot_dispatch を false にします。未取得の依頼は保留され、着手済みの処理は止まりません。")

    def note_curate(self) -> None:
        """ナレッジの整理の設定は変更せず、現在の状態を案内する。"""
        if self.knowledge_wiki is None:
            return
        try:
            saved = read_object(self.hub / GOALIE_CONFIG, {}).get("knowledge_curate")
        except (OSError, ValueError, RecursionError, AttributeError):
            self.note("ナレッジの整理の設定を確認できませんでした。")
            return
        if isinstance(saved, dict) and saved.get("enabled") is False:
            self.note("ナレッジの整理は設定で無効です（knowledge_curate.enabled: false。"
                      "探索と反映は停止し、既存の共有提案の撤回・監査だけ続けます）。")
            return
        self.note("ナレッジの整理は既定で有効です。探索・再訪は未処理＋再訪待ちに応じて 15 分〜1 日の間隔で動き、"
                  f"{self.knowledge_wiki.as_posix()}/curate/（非共有は private/curate/）に提案を置きます。自動反映・まとめて承認・個別確認に分けます。"
                  "共有境界の監査と回答処理は 15 分ごとです（無効にしても共有の撤回・監査は続きます）。"
                  f"無効にするには {(self.hub / GOALIE_CONFIG).as_posix()} で knowledge_curate.enabled を false にします。")

    def apply_places(self) -> None:
        """明示的に選んだ集約マークダウンの置き場所だけ、手編集した設定にも反映する。"""
        selected = {POSTS_PLACES[key]: [str(path) for path in self.posts_places[key]] for key in POSTS_PLACES
                    if key in self.picked_places or getattr(self.args, key, None) is not None}
        path = self.hub / GOALIE_CONFIG
        if not selected or not path.is_file() or self.places_overlap():
            return
        if path.is_symlink():
            raise ValueError("goalie の設定ファイルにリンクは使えません")
        data = read_object(path)
        section = data.setdefault("posts", {})
        if not isinstance(section, dict):
            raise ValueError("goalie.json の posts はオブジェクトにしてください")
        if all(section.get(key) == value for key, value in selected.items()):
            return
        unedited = self.unedited(path)
        section.update(selected)
        content = json_text(data)
        replace_file(path, content)
        if unedited:
            self.generated[str(path)] = content_digest(content)
        self.note("集約マークダウンの置き場所を反映しました（ほかの項目はそのまま）。")

    def update_features(self, data: dict) -> None:
        if self.posts_changes:
            section = data.setdefault("posts", {})
            if not isinstance(section, dict):
                raise ValueError("Teams・メールの読み込み設定を確認してください")
            section.update(self.posts_changes)
        if self.retention_change is not None:
            block = data.get("retention")
            block = dict(block) if isinstance(block, dict) else {}
            block["enabled"] = self.retention_change
            data["retention"] = block
        if self.digest_choice:
            digest = data.setdefault("knowledge_digest", {})
            if not isinstance(digest, dict):
                raise ValueError("ナレッジのまとめの設定を確認してください")
            if self.digest_choice == "1":
                digest.pop("enabled", None)
            else:
                digest["enabled"] = self.digest_choice == "2"
        triage = data.get("event_triage")
        if isinstance(triage, dict):
            if self.events == "off":
                triage["enabled"] = False
            elif self.picked_events == "on" or self.args.events == "on":
                triage.pop("enabled", None)

    def apply_features(self) -> None:
        path = self.hub / GOALIE_CONFIG
        if not path.is_file() or path.is_symlink() or path.parent.resolve() != self.hub.resolve() / GOALIE_CONFIG.parent:
            return
        data = read_object(path)
        before = json_text(data)
        self.update_features(data)
        content = json_text(data)
        if before != content:
            unedited = self.unedited(path)
            replace_file(path, content)
            if unedited:
                self.generated[str(path)] = content_digest(content)

    def migrate_event_names(self) -> None:
        """旧 feed 名を events 名へ移す。確認画面では呼ばない。"""
        config_path = self.hub / GOALIE_CONFIG
        unedited = config_path.is_file() and self.unedited(config_path)
        assert_event_renames_safe(self.hub)
        with _event_migration_locks(self.hub):
            assert_event_renames_safe(self.hub)
            moved = migrate_event_vault(self.hub)
            moved.extend(migrate_event_hub(self.hub))
            if self.settings.get("feed") in EVENTS_MODES:
                previous = self.settings.get("events")
                saved = self.settings.pop("feed")
                self.settings["events"] = "off" if "off" in (previous, saved) else (
                    previous if previous in EVENTS_MODES else saved)
            moved.extend(migrate_event_config(self.hub))
        if unedited and config_path.is_file() and not config_path.is_symlink():
            digest = content_digest(config_path.read_text(encoding="utf-8-sig"))
            self.generated[str(config_path)] = digest
            # 直後の resolve_settings が状態を読み直すので、手編集なしの指紋を先に残す。
            if self.state_path.is_file() and not self.state_path.is_symlink():
                state = read_object(self.state_path)
                generated = state.get("generated")
                generated = dict(generated) if isinstance(generated, dict) else dict(self.generated)
                generated[str(config_path)] = digest
                state["generated"] = generated
                replace_file(self.state_path, json_text(state))
        for item in moved:
            self.note(f"出来事一覧の名前を移しました: {item}")

    def migrate_post_settings(self) -> None:
        path = self.hub / GOALIE_CONFIG
        check_unlinked(path)
        data = read_object(path, {})
        migrate = "intake" in data
        if migrate:
            data["posts"] = posts.config_block(data, migrate=True)
            del data["intake"]
        old, new = self.hub / posts.OLD_MARKS_LEDGER, self.hub / posts.MARKS_LEDGER
        if old.exists() or old.is_symlink() or old.with_suffix(".lock").exists():
            import posts_mark
            check_unlinked(old)
            check_unlinked(new)
            legacy_lock = posts.OLD_MARKS_LEDGER.with_suffix(".lock")
            # 移行時は古いロックでも実行中の可能性があるので、自動解除しない。
            with posts_mark.LedgerLock(self.hub, lock=legacy_lock, recover_stale=False), \
                    posts_mark.LedgerLock(self.hub, recover_stale=False):
                if not old.is_file() or (new.exists() and not new.is_file()):
                    raise ValueError("印台帳が通常ファイルではありません")
                if not new.exists():
                    old.rename(new)
                else:
                    self.note("新旧の印台帳があります。旧設定・旧経路の点検で確認してください。", alert=True)

        if migrate:
            unedited = self.unedited(path)
            content = json_text(data)
            replace_file(path, content)
            if unedited:
                self.generated[str(path)] = content_digest(content)

    def dag_setup(self) -> str:
        if not self.read_only:
            self.migrate_post_settings()
            self.apply_today()
            self.apply_places()
            self.apply_features()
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
                  "印付けや harvest などのバッチの段を、番が来たものから 1 件ずつ動かします。")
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
                      "harvest は 6 時・13 時・20 時に動きます（猶予 6 時間以内に PC が起きていれば枠ごとに 1 回）。")
        elif self.make_workspace:
            self.note("ハブをワークスペースにした後、提案の同期と harvest を設定に入れます。")
        else:
            self.note("ハブをワークスペースにできないため、提案の同期と harvest は動かしません。")
        self.note(f"goalie の設定 {settings}（同期フォルダ・成果物・印付け・harvest・番の規則）。")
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
        # 新規作成・確認モードでも、画面で明示した値を生成内容に反映する。
        if self.posts_changes or self.digest_choice or self.retention_change is not None:
            rendered = json.loads(contents[settings])
            self.update_features(rendered)
            contents[settings] = json_text(rendered)
        submitted = self.box / "submitted.json"

        def create():
            directory.mkdir(parents=True, exist_ok=True)
            settings.parent.mkdir(parents=True, exist_ok=True)
            self.apply_migrated_today_sources()   # 先に合わせ、取得元だけの違いで .new を作らない
            statuses = [self.generated_file(path, content) for path, content in contents.items()]
            create_file(submitted, "{}\n")
            if saved_today(self.hub):
                # 一度書いたことを残す。次に項目が無ければ、人が消したとみなして足し直さない。
                self.settings["today_pilot"] = self.today
            if old:
                self.note("旧 DAG が残っています。通常設定では消しません。開始メニューの"
                          "「旧設定・旧経路の点検と削除」で、停止確認と控えのうえで削除してください。", alert=True)
            return "差分確認" if "差分確認" in statuses or old else "済"

        matches = all(generated_matches(path, content) for path, content in contents.items()) and not old
        if self.read_only and not matches:
            for path, content in contents.items():
                self.generated_file(path, content)
            status = "未設定"
        else:
            if not self.read_only:
                # goalie system drift が同じ設定を作り直せるように、印付けの呼び名と置き場所を残す。
                self.settings["posts_me"] = self.posts_me
                for key, paths in zip(POSTS_PLACES, self.written_places()):
                    self.settings[key] = [str(path) for path in paths]
            status = self.configured("dagu", str(directory), matches and submitted.is_file(), create)
        return status

    def pin_update_source(self) -> None:
        """自動更新の出所を記録する。できなくても、自動更新を使わない設定は続ける。"""
        import auto_update

        if self.failed:
            self.note("設定が途中で失敗したため、自動更新の更新元を記録していません。直してから再実行してください。", alert=True)
            return
        try:
            if not self.settings.get("update_source"):
                raise ValueError("更新元のフォルダが未選択です")
            auto_update.record_source(self.hub, self.settings)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            self.note("更新元を記録できないため、Git からの自動更新は使えません（ほかの設定は続けます）。"
                      f"使う場合は、追跡先のある clone を {item('update_source')} で選び直してください: {error}", alert=True)
        else:
            self.note(f"自動更新の更新元を {self.hub / auto_update.SOURCE} に記録しました。")

    def old_dags(self, directory: Path) -> list[Path]:
        """前は別の DAG だった取り込み・印付け・原文の保管・harvest。通常設定では消さず、専用メニューへ案内する。"""
        found = []
        for name in OLD_DAGS:
            for folder in dict.fromkeys(f for f in (directory, self.dagu_dags, self.root / "dagu") if f):
                path = folder / name
                if not path.exists() and not path.is_symlink():
                    continue
                found.append(path)
                edited = "" if self.unedited(path) else "（手編集あり）"
                self.note(f"旧 DAG {path}{edited} が残っています。agent-batch と同じ仕事を二重に動かすので、"
                          "開始メニューの「旧設定・旧経路の点検と削除」で確認してください。", alert=True)
        return found

    def places_overlap(self) -> bool:
        public, private = self.posts_places["posts_public"], self.posts_places["posts_private"]
        return any(a == b or a.is_relative_to(b) or b.is_relative_to(a) for a in public for b in private)

    def written_places(self) -> tuple[list[Path], list[Path]]:
        """goalie.json に書く置き場所。重なっていれば書かず、今の値のままにする（読み手が止まる設定を書かない）。"""
        if not self.places_overlap():
            return self.posts_places["posts_public"], self.posts_places["posts_private"]
        try:
            places = posts.read_roots(self.hub, migrate=True) or {}
        except ValueError:
            places = {}
        return list(places.get("public", [])), list(places.get("private", []))

    def goalie_config(self) -> str:
        """集約マークダウンの置き場所・印付けの設定を含めた goalie.json。"""
        public, private = self.written_places()
        if public or private:
            self.note(f'外の集約側には python "{self.goalie_path}" posts format で読み取り仕様を取得させてください。')
            self.note("集約マークダウン: 出来事一覧・「今日」・印付けが、共有と非共有の置き場所の集約マークダウンを読みます"
                      "（書き換えません）。非共有の投稿は posts.allow_private_copilot が true のときだけ Copilot に渡します。")
            self.note("共有として扱うのは posts.sources に public で登録したソースだけです（未登録は非共有。"
                      "チャット・DM は登録にかかわらず非共有。会議と未知の種類は posts.kinds に public で登録したときだけ共有）。")
        if private:
            self.note("非共有投稿の本文は出来事ノートに、題名・パスはハブの索引や収穫結果に残ります。"
                      "本人専用の Vault とハブを使い、Git の送信先や同期先のアクセス権を確認してください。")
        if not self.posts_me:
            self.note(f"印付けは、確認画面の {item('posts_me')} で本人の呼び名を指定すると動きます。")
        elif not supports_proposal_sync(self.hub):
            self.note("印付けは、ハブがワークスペースになってから動きます。")
        elif public or private:
            self.note(f"印付け（5 分ごと）: 呼び名 {', '.join(self.posts_me)} への担当・期限・返信待ちを"
                      "Copilot が判定し、goalie の台帳に記録します（集約マークダウンには書きません）。")
        self.note_today()
        self.note_curate()
        try:
            saved = json.loads((self.hub / GOALIE_CONFIG).read_text(encoding="utf-8-sig"))
            previous = saved.get("event_triage")
            if not isinstance(previous, dict):
                previous = saved.get("feed_triage")
        except (OSError, ValueError, AttributeError):
            previous = None
        return render_goalie_config(self.hub, self.sync_path, self.artifacts, posts_public=public,
                                    posts_private=private, names=self.posts_me, events=self.events,
                                    today=self.today_block,
                                    previous_triage=previous if isinstance(previous, dict) else None,
                                    events_explicit=self.picked_events == "on" or self.args.events == "on")

    def resolve_knowledge_wiki(self) -> None:
        """スキルと同じ vault の Wiki（既定 llm-wiki/）。Git 除外の規則に使う。"""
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
            for path in [*self.posts_places["posts_public"], *self.posts_places["posts_private"]]:
                if wiki.resolve().is_relative_to(path.resolve()) or path.resolve().is_relative_to(wiki.resolve()):
                    self.note(f"Wiki {wiki} と集約マークダウンの置き場所 {path.as_posix()} が重なっています。"
                              "集約マークダウンは Wiki の外（人が編集しない場所）に置いてください。", alert=True)
        self.knowledge_wiki = wiki

    def session_tool_setup(self) -> str:
        """ハブの policy.json の tools.allow に、作業セッションの作成を足す・外す。ほかの設定は変えない。"""
        path = self.hub / "policy.json"
        wanted = self.session_tool == "on"
        undecided = self.sources["session_tool"] == "未選択"
        if undecided:
            self.note(f"作業セッションの作成（{SESSION_TOOL}）の許可は未選択のため変えません。"
                      f"system setup の確認画面の {item('session_tool')} で選びます。")
            return "済"
        if path.is_symlink():
            raise ValueError(f"policy.json は通常のファイルにしてください ({path})")
        if not path.is_file():
            self.note(f"{path} が無いため、作業セッションの作成の許可は未設定です。", alert=not self.read_only)
            return "未設定"

        def current(data: dict) -> tuple[bool, bool]:
            return SESSION_TOOL in tool_names(data, "allow"), SESSION_TOOL in tool_names(data, "deny")

        allowed, denied = current(read_object(path))
        if allowed != wanted:
            self.note(f"{path} の tools.allow {'に' if wanted else 'から'} {SESSION_TOOL} を"
                      f"{'足します' if wanted else '外します'}。")
        if wanted and denied:
            self.note(f"{path} の tools.deny に {SESSION_TOOL} があるため、許可しても止まります。使う場合は deny から外します。",
                      alert=True)
        if self.read_only:
            return "未設定" if allowed != wanted else "要確認" if wanted and denied else "済"
        if allowed != wanted:
            import check_gate

            # 業務係のリンクと同じ排他の中で読み直して書く（設定コマンドの照合〜起動と重ならない）。
            with self.runner.result_export_lock(self.box / self.runner.TARGETS_LOCK, blocking=True), \
                    check_gate.gate_lock(self.box):
                if path.is_symlink():
                    raise ValueError(f"policy.json は通常のファイルにしてください ({path})")
                data = read_object(path)
                names = [name for name in tool_names(data, "allow") if name != SESSION_TOOL]
                data["tools"] = {**data.get("tools", {}), "allow": names + [SESSION_TOOL] * wanted}
                self.runner.write_export_json(path, data)
        self.settings["session_tool"] = self.session_tool
        self.save_state()
        return "要確認" if wanted and denied else "済"

    def hook_mode_setup(self) -> str:
        """ハブの policy.json の tools.mode だけを書く。ほかの設定は変えない。"""
        path = self.hub / "policy.json"
        if self.sources["hook_mode"] == "未選択":
            self.note(f"フックの扱いは未選択のため変えません。system setup の確認画面の {item('hook_mode')} で選びます。")
            return "済"
        if path.is_symlink():
            raise ValueError(f"policy.json は通常のファイルにしてください ({path})")
        if not path.is_file():
            self.note(f"{path} が無いため、フックの扱いは未設定です。", alert=not self.read_only)
            return "未設定"
        tool_names(read_object(path), "allow")       # tools の形が違えば、直さずに止める
        # 書かれていなければ厳格と同じ。
        if (read_object(path).get("tools") or {}).get("mode", "strict") != self.hook_mode:
            self.note(f"フックの扱いを「{HOOK_MODES[self.hook_mode]}」にします（{path}）。")
            if self.read_only:
                return "未設定"
            import check_gate

            with self.runner.result_export_lock(self.box / self.runner.TARGETS_LOCK, blocking=True), \
                    check_gate.gate_lock(self.box):
                if path.is_symlink():
                    raise ValueError(f"policy.json は通常のファイルにしてください ({path})")
                data = read_object(path)
                data["tools"] = {**data.get("tools", {}), "mode": self.hook_mode}
                self.runner.write_export_json(path, data)
        if not self.read_only:
            self.settings["hook_mode"] = self.hook_mode
            self.save_state()
        return "済"

    def copilot(self) -> str:
        permission = self.session_tool_setup()
        hook = self.hook_mode_setup()
        status = self.copilot_prompt()
        return next((value for value in (permission, hook, status) if value != "済"), "済")

    def copilot_prompt(self) -> str:
        stay = self.stay
        prompt = self.hub / "copilot-automation-prompt.txt"
        self.note(f"1 回の起動で待ち行列を連続処理します。異なる宛先は並列、同じ宛先は順番に実行し、次の依頼や宛先が空くのを起動から最大 {stay} 分まで待ちます。")
        self.show_steps("Copilot", (
            f"アプリでハブのフォルダ {self.hub.as_posix()} をプロジェクトとして開きます。",
            "ローカル Automation を 1 つ作り、カスタム CRON でまず 15 分間隔（*/15 * * * *）を試します。分単位の指定が通るかは実機未確認です。",
            f"15 分間隔では待たない（0 分）、分単位の指定が通らなければ最短の 1 時間間隔で居座り（50 分）にします。今回の設定は {stay} 分です。違う場合はウィザードを再実行し、確認画面の {item('stay')} で間隔に合う待機を選びます。生成された {prompt.as_posix()} の内容をプロンプトに貼り付けます。",
            f"探索ルート {', '.join(self.roots)} 配下の宛先フォルダは、Git 管理外も含めてそれぞれ一度プロジェクトとして開きます。",
            f"プロンプトを作り直す場合は {self.python.as_posix()} -B {self.goalie_path.as_posix()} system prompt --dir {self.hub.as_posix()} --stay {stay} を実行し、出力で自動実行のプロンプトを置き換えます。",
        ))

        # system prompt は受け箱のフォルダを作る。確認では、作ったことのあるハブだけで比べる。
        content = (self.goalie("system", "prompt", "--dir", str(self.hub), "--stay", str(stay))
                   if not self.read_only or prompt.is_file() else None)
        self.prompt_text = content or ""

        def create():
            status = self.generated_file(
                prompt, content or self.goalie("system", "prompt", "--dir", str(self.hub), "--stay", str(stay)))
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
        self.note("承認待ちの通知は outbox/*.approval.json の新規作成をトリガーに、type が goalie-approval、version が 1 のものを処理し、summary を自分宛てに投稿します。")
        self.todo("Power Automate のフローを作る")
        return "手動"

    def skill_directory(self, path: Path) -> bool:
        return ensure_skill_directory(path, self.read_only)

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
        existing_persona = configs.get("persona-use")
        has_persona_home = isinstance(existing_persona, dict) and "persona_home" in existing_persona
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
        if not has_persona_home and persona.get("backend") == "obsidian" and obsidian.get("vault"):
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
                posts.ensure_gitignore(wiki, posts.WIKI_IGNORE)
                posts.ensure_gitignore(wiki / "private", posts.INBOX_IGNORE)
                if persona.get("backend") == "obsidian":
                    posts.ensure_gitignore(wiki / "private/persona", posts.INBOX_IGNORE)
                    posts.verify_private_git_path(wiki / "private/persona/profile.md")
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

    def skill_settings(self) -> str:
        knowledge = self.root / "knowledge"
        vault = self.select_obsidian_vault()
        if vault is None:
            raise ValueError("Obsidian の vault を選んでください")
        preview = self.read_only
        skills = (*STANDARD_SKILLS, *self.local_skills)
        wiki_dir = self.wiki_dir
        wiki = obsidian_wiki_path(vault, wiki_dir)
        if not preview:
            # 再実行でも同じ Wiki フォルダを使う。
            self.settings["obsidian_wiki_dir"] = wiki_dir
        self.note(f"選んだ Obsidian 接続先{'（予定）' if preview else ''} {vault}。"
                  f"新規設定の書き込み先フォルダ {wiki}。")
        self.note("agent/ に出来事一覧、提案、依頼、スレッドを用意します。同期対象外のローカル Vault を選び、機密は書かないでください。")
        self.note(".obsidian/ 配下に QuickAdd・Templater・ホットキー・プロパティ型・ブックマークの設定を"
                  "既存設定を優先して補います。未導入のプラグイン分はスキップします。")
        if not preview:
            import obsidian_frontend
            result = obsidian_frontend.install(self.hub, vault, wiki_dir)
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
        persona = wiki / "private/persona"
        self.note(f"persona の新規設定の書き込み先フォルダ {persona}（非共有）。")
        self.note("フォルダセッションは persona-use で本人の嗜好、ltm-use で再利用できる手順・判断、wiki-use で概念や外部知識を検索・記録します。")
        for agent in self.skill_homes.values():
            self.note(f"{agent / 'skill-registry.json'} にナレッジ設定の不足分を補います。")
        ready = self.skill_directory(knowledge)
        registry_statuses = []
        absent = []
        for agent in self.skill_homes.values():
            self.skill_directory(agent)
            skills_dir = agent / "skills"
            check_skill_directory(skills_dir)
            for name in skills:
                if not check_skill_directory(skills_dir / name) or not (skills_dir / name / "SKILL.md").is_file():
                    absent.append(str(skills_dir / name))
            registry_statuses.append(self.configure_skill_registry(agent / "skill-registry.json", defaults, preview))
        if absent:
            self.note(f"スキルが入っていません（{', '.join(absent)}）。{INSTALL_HINT}。", alert=True)
        if absent or "要確認" in registry_statuses:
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
                    import check_gate

                    with check_gate.gate_lock(self.box):   # 設定コマンドの照合〜起動と同じ排他の中で書く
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
        import goalie
        hook = self.goalie_path
        state = self.discipline_state
        profile = state / "profile.json"
        targets = self.box / "targets.json"
        folders = [folder for folder in self.hook_folders() if folder.is_dir()]
        for folder in self.hook_folders():
            if not folder.is_dir():
                self.note(f"フォルダ {folder.as_posix()} が無いため、フックを置きません。作ってから再実行します。")
        for folder in target_dirs(self.box):
            if not Path(folder).is_absolute():
                self.note(f"相対パスの振り先 {folder} にはフックを置きません。targets.json で絶対パスにします。")
        self.note(f"goalie policy hook を権限・作法フックの共通入口にします ({hook.as_posix()})。")
        self.note(f"状態フォルダ {state.as_posix()}（台帳・job 印・プロファイル）。{targets.as_posix()} の discipline.state_dir に記録します。")
        self.note("既存の作法フックの状態フォルダ・プロファイルはそのまま再利用し、移動しません。")
        self.note("作法の完了報告確認は最初は quiet で記録します。権限制御は別に判定します。")
        self.note(f"1 週間ほど結果の「作業の記録」を見てから、{profile.as_posix()} の packs.discipline.mode を active にすると、足りない完了報告を止めます。")
        self.note("Copilot アプリのプラグインは使わず、ハブ・業務係・振り先の各フォルダに .github/hooks/goalie.json を置きます"
                  "（アプリはそのフォルダで開いたセッションだけでフックを使います）。")
        self.note("フックを置く前に、対象フォルダの Copilot セッションを閉じ、ほかの人や別のツールによる同時の編集と"
                  "Git の操作（pull・checkout・merge など）を止めてください。置き換える直前にも確かめますが、"
                  "その直後のごくわずかな間の変更までは防げず、OS のアクセス権の代わりにもなりません。", alert=True)
        self.show_steps("goalie フック", (
            "置いただけでは効いているか分かりません（配置済みと稼働済みは別です）。各フォルダで Copilot アプリのセッションを開き、"
            "禁止したダミー操作が断られて deny が記録されることを確かめます。",
            "すべてのフォルダで deny を確かめてから、以前入れた goalie プラグインを copilot plugin uninstall goalie@goalie で外し、"
            "copilot plugin marketplace remove goalie で登録も外します（二重に動くため）。確かめる前には外しません。",
            f"使わなくなった {(state / 'plugin-marketplace').as_posix()} は、プラグインを外した後に消してかまいません。",
            "振り先を足したら、このウィザードをもう一度実行してフックを置きます。",
        ))
        self.note("Copilot アプリでの開始時の注入・セッションの識別は実機では未検証です。Kiro CLI には未対応です。")
        files = discipline_files(self.python, hook, state, folders)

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
                legacy = []

                def replace(text, path=path, legacy=legacy):
                    # ウィザードが書いたまま・以前の system hooks --dir が置いたまま（手を加えていない）なら更新する
                    try:
                        old = goalie.legacy_folder_hook(json.loads(text))
                    except ValueError:
                        old = False
                    legacy.append(old)
                    return old or self.unedited(path)

                # system hooks --dir と同じ処理で書く（書く名前ごとにリンクを確かめ、手編集の .new も残す）
                try:
                    actual, problem = goalie.place_folder_hook(path, content, replace)
                except OSError as error:
                    actual, problem = None, f"書き込みに失敗しました（{error}）"
                if problem:
                    self.note(f"{path} にフックを置けません: {problem}", alert=True)
                    statuses.append("要確認")
                    continue
                if any(legacy):
                    self.note(f"以前の形の {path} を、いまの権限・作法フックに更新しました。")
                if actual == path.absolute():
                    self.generated[str(path)] = content_digest(content)
                    statuses.append("済")
                    self.note(f"{path} に置きました（配置済み。稼働はまだ確かめていません）。")
                else:
                    self.note(f"既存の {path} を保持し、差分のある生成物を {actual} に保存しました。", alert=True)
                    statuses.append("差分確認")
            with self.runner.result_export_lock(self.box / self.runner.TARGETS_LOCK, blocking=True):
                data = read_object(targets)
                current = state_dir_of(data)
                if current is None:
                    data["discipline"] = {**data.get("discipline", {}), "state_dir": str(state)}
                    self.runner.save_targets(self.box, data)
                elif Path(current) != state:
                    raise ValueError("discipline.state_dir が設定中に変更されたため再実行してください")
            for status in ("要確認", "差分確認"):
                if status in statuses:
                    return status
            return "済"

        current = state_dir_of(read_object(targets, {}))
        ready = (hook.is_file() and profile.is_file() and current == str(state)
                 and all(generated_matches(path, content) for path, content in files.items()))
        status = self.configured("discipline", str(state), ready, create)
        self.todo("各フォルダの Copilot セッションでフックの deny が記録されるのを確かめ、その後に旧 goalie プラグインを外す")
        return status

    def connectivity(self) -> str:
        command = f'"{self.python}" -B "{self.goalie_path}"'
        if self.windows:
            command = "& " + command
        self.note(f'一括診断は {command} system doctor --dir "{self.hub}" を Dagu の実行ユーザーで実行します。')
        self.note("doctor は同期先の inbox と proposal-inbox にある、画面に見えない指示（非表示の HTML など）も検出します。検出したファイルは出所を確かめ、処理前に隔離または修正します。")
        self.note(f'ローカル合成 E2E は {command} system e2e --dir "{self.hub}" を実行します。専用の一時フォルダで受付・模擬実行・結果回収・出来事一覧・提案・集約マークダウンの読み取り・派生物の出典照合を確認し、終了時に削除します。')
        self.note(f'生成物との差分は {command} system drift --dir "{self.hub}"、設定一式の控えは {command} system backup --dir "{self.hub}" で確認・作成します。')
        self.note(f'承認待ち・入力待ち・滞留中の依頼は {command} system jobs show --dir "{self.hub}" --format html で {(self.box / "status.html").as_posix()} に書き出して確認します。定期的に更新する場合は同じコマンドを Dagu で定期実行します。')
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
                self.note(f'宛先を登録するには {command} system targets add --dir "{self.hub}" --to "<既存の宛先フォルダの絶対パス>" --name test-target を実行します。')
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
        for line in lines:
            if line.startswith("旧経路点検 "):
                self.note(line + "。稼働し得る経路・判定不能があれば更新未完了です。開始メニューの旧経路点検を開いてください。")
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
        if not self.read_only:
            try:
                read_object(self.hub / GOALIE_CONFIG, {})
            except (ValueError, OSError):
                print(f"管理フォルダの設定 {(self.hub / GOALIE_CONFIG).as_posix()} を読めません。"
                      "設定を修復してから再実行してください。ファイルは変更していません。", file=sys.stderr)
                return 1
            try:
                self.migrate_event_names()
            except (OSError, ValueError) as error:
                print(str(error), file=sys.stderr)
                return 1
            self.resolve_settings()
        self.resolve_knowledge_wiki()
        if (self.hub / ".goalie/wiki-migration.json").exists():
            print("Wiki の移行中です。開始メニューの「Wiki の移行・保存先変更」で復元してください。", file=sys.stderr)
            return 1
        try:
            config = read_object(self.hub / GOALIE_CONFIG, {})
            current = posts.config_block(config, migrate=True) if "intake" in config else config.get("posts", {})
        except (ValueError, OSError):
            print(f"管理フォルダの設定 {(self.hub / GOALIE_CONFIG).as_posix()} を読めません。"
                  "設定を修復してから再実行してください。ファイルは変更していません。", file=sys.stderr)
            return 1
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
            # 自動更新が、取り込む clone と選んだスキルを特定できるようにする。使える clone が無ければ前回の記録を残す。
            source = self.update_source or self.settings.get("update_source") or self.installed.get("source")
            if source:
                self.settings["update_source"] = str(source)
            self.settings["update_vault"] = str(self.vault)
            self.settings["local_skills"] = self.local_skills
            for key, path in (("goalie_path", self.goalie_path), ("change_watch_path", self.change_watch)):
                self.settings[key] = str(path)
                # 以前の「既存を使う」の記録は使わない。
                self.settings.pop(f"{key}_mode", None)
        self.step("4. ハブのフォルダ", self.hub_setup)
        if not self.read_only and self.completed.get("hub") == str(self.hub):
            try:
                remember(self.home, hub=str(self.hub))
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
        # DAG の実際の置き場所はここで確定する。
        if not self.read_only and self.args.pin_source:
            self.pin_update_source()
        self.step("10. Copilot 自動実行", self.copilot)
        self.step("11. Power Automate", self.power_automate)
        self.step("12. スキルの設定", self.skill_settings)
        self.step("13. 業務係・Discovery", self.routines)
        self.step("14. 実行先切替・Kiro 判断工程", self.engine_setup)
        self.step("15. Teams・メールの読み込み", self.aggregate_markdown)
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


def normalize_aggregate_posts() -> int:
    """人が指定した集約フォルダだけを、既存の posts normalize と同じ処理で変換する。"""
    import posts_normalize

    # path_for() はリンクを解決してしまう。リンクは変換側で拒否するため、
    # 入力されたパスのまま渡す。
    answer = input("集約Markdownの親フォルダ（Enter: 中止） > ").strip().strip('"')
    if not answer:
        return 130
    root = Path(answer).expanduser().absolute()
    print(f"対象フォルダ: {root}")
    print("配下のMarkdownのBOM・改行・未終端コードフェンスを再帰的に確認します（保護対象のパス・リンクは除外）。")
    preview = posts_normalize.normalize_tree(root)
    if preview is None:
        return 1
    candidates, _, held = preview
    if not candidates:
        print("変換対象はありません。ファイルは変更していません。")
        return int(held > 0)
    if held:
        print("保留ファイルは変更しません。変換できるファイルだけを対象にします。")
    print("取得・集約の定期実行と、対象フォルダを更新する処理を停止してください。")
    print("元のフォルダを同じアクセス権の場所にバックアップし、非共有フォルダのアクセス権を確認してください。")
    if input("停止・控えの確認後、変換してよいですか？（y: 実行、その他: 中止） > ").strip().lower() != "y":
        print("中止しました。ファイルは変更していません。")
        return 130
    result = posts_normalize.normalize_tree(root, apply=True)
    if result is None or result[2]:
        print("保留があります。元のファイル・控えを確認してください。")
        return 1
    print("変換が完了しました。BOM・改行・安全な末尾のコードフェンス補完以外は変更していません。集約処理を再開できます。")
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
    print("1. Wiki 全体を Git 非共有にする  2. private/ だけを Git 非共有にする（既定）")
    share = input("共有の扱い（Enter: 2） > ").strip()
    if share not in ("", "1", "2"):
        return 130
    # Stop all producers before previewing so the source remains stable.
    print("Dagu の agent-cycle・agent-batch、Copilot/Kiro の定期実行と作業セッション、Obsidian を止めてください。")
    if input("処理の停止を確認しましたか？（y: 確認、その他: 中止） > ").strip().lower() != "y":
        return 130
    summary = wiki_migration.migrate(ctx, target, dry_run=True, share=share != "1")
    print(f"移行先: {target} / ファイル {summary['files']} 件（非共有領域 {summary['private']} 件）")
    if summary["destination_existing"]:
        print(f"既存の移行先 {summary['destination_existing']} 件も統合します。")
    if summary["backup"]:
        print("既存の移行先は Vault 内の .goalie-wiki-backups/ に控えとして残します。")
    print(f"旧配置からの変換 {summary['legacy']} 件 / 更新する設定 {summary['settings']} 件")
    print("移行元は削除しません。異なる内容の同名ファイルは上書きせず、途中停止時は設定を復元できます。")
    if input("コピー・検証して設定を切り替えますか？（y: 実行、その他: 中止） > ").strip().lower() != "y":
        return 130
    wiki_migration.migrate(ctx, target, share=share != "1")
    print("Wiki の移行と参照先変更が完了しました。旧フォルダは控えとして残りました。")
    print("Dagu と Copilot を再開する前に新しい Wiki で検索と非共有領域を確認してください。")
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


def check_candidates(box: Path) -> "list[dict]":
    """振り先の .statemachine と共通フォルダにある、検査（check）のあるマシンの承認の案。"""
    import check_gate
    import machine_steps
    import runner as job

    out = []
    if machine_steps._script(box) is None:
        return out
    try:
        store = (job.load_targets(box).get("auto_routing") or {}).get("statemachines")
    except (OSError, ValueError):
        store = None
    for target, folder in sorted(job.targets(box).items()):
        names = set()
        for root in [Path(folder) / ".statemachine", *([Path(store)] if isinstance(store, str) and store else [])]:
            if root.is_dir():
                names |= {child.name for child in root.iterdir() if (child / "workflow.yaml").is_file()}
        for name in sorted(names):
            workflow = machine_steps.find_workflow(box, folder, name)
            if workflow is None:
                continue
            try:
                shape = machine_steps.call_json(box, workflow, "--states")
                checked = [s["id"] for s in shape.get("states", []) if s.get("check")]
                if not checked:
                    continue
                files = machine_steps.definition_files(workflow, shape["references"])
                digest = machine_steps.definition_digest(workflow, files)
                checks = {state: machine_steps.call_json(box, workflow, "--state", state, "--state-check")["check"]
                          for state in checked}
                proposal = check_gate.propose(box, machine=name, source=str(workflow), files_digest=digest,
                                              target=target, workdir=Path(folder), checks=checks)
            except (OSError, KeyError, machine_steps.MachineError, check_gate.GateError) as error:
                out.append({"machine": name, "target": target, "checks": {}, "problems": [str(error)], "proposal": None})
                continue
            current = check_gate.find_approval(box, str(workflow), digest, target)
            same = current is not None and current.get("checks") == proposal["checks"] and not proposal["problems"]
            out.append({"machine": name, "target": target, "checks": proposal["checks"],
                        "problems": proposal["problems"], "proposal": proposal, "approved": same})
    return out


def review_exceptions(hub: Path, box: Path, options: Options) -> None:
    """詳細ノート（非共有）の申請を取り込み、端末で人が確定する。登録中の例外の確認と取り消しもここ。

    Vault のチェックは申請だけ。確定は端末の対話だけで行い、非対話・--yes では確定しない。
    人には対象・区分・コード一式の指紋・許可規則・期限・理由を同じ画面に一度だけ見せる。表示に使った
    申請全体のスナップショットをそのまま確定に渡し、控えが表示の後に変わっていれば確定せず今の内容で
    表示し直す。確定の直前には案も作り直して指紋を照合し直す（違えば申請を取り下げて確認し直してもらう）。
    例外登録を使えない環境では、申請は残したまま確定しない（却下だけは聞く）。
    通常の設定（ウィザード再実行）では例外登録を消したり増やしたりしない。
    """
    import check_gate
    import execution_exceptions as ee
    import machine_steps

    cache: dict = {}

    def proposals(fresh: bool = False) -> dict:
        if fresh or "all" not in cache:
            cache["all"] = {(c["machine"], c["target"]): c.get("proposal") for c in check_candidates(box)}
        return cache["all"]

    def proposer(block: dict, fresh: bool = False):
        return proposals(fresh).get((block.get("machine"), block.get("target")))

    synced = ee.sync_note(hub, box, proposer)
    if synced["requested"] or synced["rejected"] or synced["revoked"]:
        print(f"詳細ノートから取り込みました（申請 {synced['requested']} 件・"
              f"却下 {synced['rejected']} 件・取り消し {synced['revoked']} 件）。")
    blocks = ee.visible_blocks(box)
    if blocks:
        print(f"実行の確認待ち {len(blocks)} 件（詳細は専用ノート「{ee.NOTE_NAME}」）。")
    requests = ee.pending_requests(box)
    usable = ee.enabled(box)
    asked = interactive() and not options.yes
    if requests and not usable:
        print(f"例外登録の申請が {len(requests)} 件あります。申請は残していますが、この環境では確定も実行もしません"
              f"（承認台帳と policy を LLM が書けない環境で、policy に \"{ee.ENABLE_KEY}\": true を書くと確定できます）。")
    elif requests and not asked:
        print(f"例外登録の申請が {len(requests)} 件あります（端末で起動したときだけ確定できます）。")

    def current(key: str):
        return next((item for item in ee.pending_requests(box) if item["key"] == key), None)

    def review(request: dict):
        """申請を1件見せて聞く。今の内容で表示し直すときはその申請、終わりなら None を返す。"""
        key = request["key"]
        snapshot = request["snapshot"]   # 表示も確定もこの固定した内容だけを使う
        proposal = proposer(snapshot)
        shown = ee.proposal_fingerprint(proposal)
        print(f"\n■ 例外登録の申請: {snapshot['machine']}（振り先 {snapshot['target']}・"
              f"止まったステート {snapshot['state']}）")
        if not shown or shown != snapshot["fingerprint"]:
            ee.drop_request(box, key)
            print("  申請の後に検査の内容（コード一式・規則・policy）が変わりました。詳細ノートで確認し直してください。")
            return None
        days = snapshot["days"]
        until = (datetime.now(timezone.utc) + timedelta(days=int(days or 0))).date().isoformat()
        for state, check in proposal["checks"].items():
            print(f"  対象: {state}: {' '.join(check['argv'])}（作業先 {check['workdir']}）")
            print(f"    許可規則 {check['rule_id']}・実行ファイル {check['exe']}"
                  + (f"・固定するフォルダ {check['bundle']['dir']}" if check.get("bundle") else ""))
        print(f"  区分: {'共有' if snapshot['visibility'] == 'public' else '非共有'}")
        print(f"  コード一式の指紋: {shown[:12]}（詳細ノートの表示と同じか確かめてください）")
        print(f"  期限: {days} 日（{until} まで）")
        print(f"  理由: {snapshot['reason'] or '（書かれていません）'}")
        answer = input("  この申請をどうしますか（y: 確定して例外として登録、r: 却下、その他: 保留） > ").strip().lower()
        if answer == "r":
            if ee.reject_request(box, key, snapshot["request_id"]):
                print("  却下しました（版が変わるまで表示しません）。")
            else:
                print("  却下しませんでした（確定・却下・取り下げのどれかが先に済んでいます）。")
            return None
        if answer != "y":
            print("  確定しませんでした（申請は残ります）。")
            return None
        try:   # 見せた申請全体と、作り直した案の指紋を、確定の直前に照合し直す
            ee.confirm_request(box, key, snapshot=snapshot, proposal=proposer(snapshot, fresh=True))
        except (OSError, check_gate.GateError, machine_steps.MachineError) as error:
            print(f"  登録しませんでした: {error}")
            if getattr(error, "code", "") == "request-changed":
                return current(key)   # 何も書いていない。今の内容でもう一度見せる
            return None
        print("  例外として登録しました。依頼を再開すると、実行の直前にもう一度照合します。")
        return None

    def review_disabled(request: dict) -> None:
        """使えない環境の申請を1件見せて、却下だけを聞く（確定は聞かない。申請は保留なら残る）。"""
        snapshot = request["snapshot"]
        print(f"\n■ 例外登録の申請: {snapshot['machine']}（振り先 {snapshot['target']}・"
              f"止まったステート {snapshot['state']}）")
        print(f"  期限: {snapshot['days']} 日／理由: {snapshot['reason'] or '（書かれていません）'}")
        answer = input("  この申請を却下しますか（r: 却下、その他: 保留） > ").strip().lower()
        if answer != "r":
            print("  申請は残します（この環境では確定も実行もしません）。")
        elif ee.reject_request(box, request["key"], snapshot["request_id"]):
            print("  却下しました（版が変わるまで表示しません）。")
        else:
            print("  却下しませんでした（確定・却下・取り下げのどれかが先に済んでいます）。")

    for request in requests if asked else []:
        if not usable:
            review_disabled(request)
            continue
        while request is not None:
            request = review(request)
    for item in ee.list_exceptions(box):
        print(f"例外 {item['state']}: {item.get('machine')}（振り先 {item.get('target')}）"
              f"期限 {str(item.get('expires_at'))[:10]} まで 理由: {item.get('reason')}")
        if ee.revocable(item["state"]) and asked:
            if input("  この例外を取り消しますか [y/N] > ").strip().lower() == "y":
                try:
                    ee.revoke_exception(box, item["id"])
                except (OSError, check_gate.GateError) as error:
                    print(f"  取り消しを終えられませんでした。もう一度取り消すと続きから終わります: {error}")
                    continue
                print("  取り消しました（以後は確認待ちに戻ります）。")
    ee.write_note(hub, box)


def approve_checks(options: Options) -> int:
    """ステートマシンの検査を goalie が実行してよい版を、人が承認する（承認台帳に書くのはここだけ）。

    マシンごとに検査の argv・実行ファイル・当たる policy の規則をまとめて見せ、変更のある承認だけを聞く。
    policy（受け箱の check-policy.json）に当たらない検査は承認できない。
    """
    import check_gate
    import runner as job

    hub = path_for(options.hub) if options.hub else ask_path("ハブ", last_hub(setup_home()))
    if hub is None:
        return 130
    box = hub / job.BOX_NAME
    if not box.is_dir():
        if (hub / "policy.json").is_file():   # 受け箱の無い目標のフォルダは、設定コマンドの明示登録だけ
            register_configured(hub, interactive() and not options.yes)
            return 0
        print(f"{hub} に受け箱がありません。ハブのフォルダを選んでください。", file=sys.stderr)
        return 2
    try:
        review_exceptions(hub, box, options)
    except Exception as error:
        print(f"実行の例外登録を確認できませんでした: {error}")
    candidates = check_candidates(box)
    asked = interactive() and not options.yes
    if not candidates:
        print("検査（check）のあるステートマシンはありません（statemachine-use が入っていない場合も含みます）。")
        register_configured(hub, asked)
        return 0
    changed = 0
    for item in candidates:
        print(f"\n■ {item['machine']}（振り先 {item['target']}）")
        for state, check in item["checks"].items():
            print(f"  - {state}: {' '.join(check['argv'])}")
            print(f"    実行ファイル {check['exe']}・規則 {check['rule_id']}・timeout {check['timeout_sec']} 秒")
            if check.get("executor") == check_gate.DEDICATED:
                print("    policy で検査専用の実行ファイルと宣言されています（中身は確かめず、実行ファイルの版を固定します）")
            if check.get("bundle"):
                print(f"    検査のフォルダ {check['bundle']['dir']} の一式をハブに固定し、そこから動かします")
        for problem in item["problems"]:
            print(f"  × {problem}")
        if item["problems"]:
            print(f"  承認できません。{check_gate.POLICY_NAME} に規則を足すか、定義を直してから選び直します。")
            continue
        if item.get("approved"):
            print("  承認済み（変更なし）")
            continue
        if not asked:
            print("  未承認（端末で起動したときだけ承認できます）")
            continue
        if input("  この版の検査を goalie が実行してよいですか [y/N] > ").strip().lower() != "y":
            print("  承認しませんでした。")
            continue
        entry = {**item["proposal"], "approved_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        entry.pop("problems", None)
        try:
            check_gate.save_approval(box, entry)
        except (OSError, check_gate.GateError) as error:
            print(f"  承認を記録できませんでした: {error}")
            continue
        changed += 1
        print("  承認しました。")
    print(f"\n承認を {changed} 件記録しました（{box / check_gate.APPROVALS_NAME}）。")
    register_configured(hub, asked)
    return 0


def configured_candidates(hub: Path) -> "list[dict]":
    """ハブと各振り先の policy.json（done_check・commands）と、ハブの targets.json（steps.check・hub_steps.check・
    engine_switch.kiro の command / usage_command）の設定コマンドの明示登録の案。

    1 件ずつ {box, key, label, where, spec, plan, problem, status} を返す。plan は登録の案（check_gate.configured_plan）。
    status は registered（登録と同じ）・changed（登録と違う）・unregistered・blocked（登録できない）。
    """
    import check_gate
    import goalie
    import runner as job

    hub = hub.resolve()
    box = hub / job.BOX_NAME
    out = []

    def add(ledger: Path, key: str, label: str, where: Path, spec, problem: str, boxes) -> None:
        plan = None
        if spec is not None and not problem:
            try:
                plan = check_gate.configured_plan(key=key, argv=spec["argv"], cwd=spec["cwd"], timeout=spec["timeout"],
                                                  conditions=spec["conditions"], workdir=spec["workdir"],
                                                  excluded=spec["excluded"], boxes=boxes)
            except (OSError, check_gate.GateError) as error:
                problem = str(error)
        try:
            current = check_gate.find_configured(ledger, key)
        except check_gate.GateError as error:
            current, problem = None, problem or str(error)
        if plan is None:
            status = "blocked"
        elif current is None:
            status = "unregistered"
        elif (check_gate.configured_snapshot(current) == check_gate.configured_snapshot(plan)
              and not check_gate.configured_problem(ledger, key, {**spec, "boxes": boxes})):
            status = "registered"
        else:
            status = "changed"
        out.append({"box": ledger, "key": key, "label": label, "where": where, "spec": spec, "plan": plan,
                    "problem": problem, "status": status})

    roots = [(hub, [])]
    try:
        folders = job.targets(box)
    except (OSError, ValueError):
        folders = {}
    for _name, folder in sorted(folders.items()):
        root = Path(folder).resolve()
        if root != hub and (root / "policy.json").is_file():
            roots.append((root, [box]))   # 振り先の policy.json は、ハブの振り先・受け箱も LLM が書ける場所として見る
    for root, boxes in roots:
        if not (root / "policy.json").is_file() or (root / "policy.json").is_symlink():
            continue
        policy = goalie.load_policy(root)
        for key, label, spec, problem in goalie.configured_specs(root, policy):
            add(root / goalie.JOB_BOX, key, label, root / "policy.json", spec, problem, boxes)
    if (box / job.TARGETS).is_file():
        for key, label, spec, problem in job.configured_specs(box, hub):
            add(box, key, label, box / job.TARGETS, spec, problem, [])
    return out


def show_configured(item: dict) -> None:
    """登録の案を 1 件見せる（人が確かめる内容だけ。保存するのはこの表示と同じ案）。"""
    print(f"\n■ {item['label']}（{item['where']}）")
    plan, spec = item["plan"], item["spec"]
    if spec is not None:
        print(f"  コマンド: {' '.join(spec['argv']) if isinstance(spec.get('argv'), list) else spec.get('argv')}")
    if plan is None:
        print(f"  × 登録できません: {item['problem']}")
        return
    executor = plan["executor"]
    print(f"  起動するフォルダ: {plan['cwd']}・打ち切り {plan['timeout']:g} 秒"
          + (f"・条件 {', '.join(f'{k}={v}' for k, v in plan['conditions'].items())}" if plan["conditions"] else ""))
    print(f"  実行ファイル: {executor['path']}（実体 {executor['real']}・指紋 {executor['sha256'][:12]}・"
          f"{'汎用の実行器' if executor['kind'] == 'generic' else '専用の実行ファイル'}・"
          f"{'バイナリ' if executor.get('nature') == 'binary' else 'スクリプト'}）")
    if plan.get("exe_bundle"):
        print(f"  実行ファイルのフォルダ: {plan['exe_bundle']['source']} のフォルダ一式（指紋 "
              f"{plan['exe_bundle']['digest'][:12]}）を受け箱に固定し、写しの実行ファイルを起動します")
    if plan["bundle"]:
        print(f"  依存一式: {plan['bundle']['source']} のフォルダ一式（指紋 {plan['bundle']['digest'][:12]}）を"
              "受け箱に固定し、その写しから動かします")
    print(f"  PATH: {plan['env_path']}（今の PATH は引き継ぎません）")
    if plan["home"] == "keep":
        print("  HOME: 今の利用者の HOME をそのまま渡します（専用の実行ファイルが設定・認証を読むため。人の管理下として扱います）")
    else:
        print("  HOME・一時フォルダ: 起動ごとの空の一時フォルダに向けます")


def register_configured(hub: Path, asked: bool) -> int:
    """設定コマンドを 1 件ずつ見せ、人が承認したものだけ明示登録する（非対話・--yes では登録しない）。

    表示した案と、保存の直前に作り直した案を比べ、入力を待つ間に変わっていたら登録せず今の内容で表示し直す。
    登録した件数を返す。"""
    import check_gate

    try:
        items = configured_candidates(hub)
    except (OSError, ValueError, check_gate.GateError) as error:
        print(f"設定コマンドの登録を確かめられませんでした: {error}")
        return 0
    if not items:
        return 0
    print("\n設定コマンド（完了の検査・登録したコマンド・振り先の検査・Kiro）の明示登録:")

    def fresh(item: dict) -> "dict | None":
        return next((c for c in configured_candidates(hub) if c["box"] == item["box"] and c["key"] == item["key"]),
                    None)

    count = 0
    for item in items:
        for _ in range(5):   # 表示し直しは数回まで（変わり続けるなら中止）
            show_configured(item)
            if item["status"] == "blocked":
                break
            if item["status"] == "registered":
                print("  登録済み（変更なし）")
                break
            print("  登録と違います（登録し直すまで動きません）" if item["status"] == "changed" else
                  "  未登録（登録するまで動きません）")
            if not asked:
                print("  端末で起動したときだけ登録できます")
                break
            if input("  この内容を goalie が実行してよいものとして登録しますか [y/N] > ").strip().lower() != "y":
                print("  登録しませんでした。")
                break
            latest = fresh(item)
            if latest is None or latest["plan"] is None or (
                    check_gate.configured_snapshot(latest["plan"]) != check_gate.configured_snapshot(item["plan"])):
                print("  表示した後に内容が変わったので登録しませんでした。今の内容で表示し直します。")
                if latest is None:
                    break
                item = latest
                continue
            try:
                check_gate.save_configured(item["box"], item["plan"])
            except (OSError, check_gate.GateError) as error:
                print(f"  登録しませんでした: {error}")
                if getattr(error, "code", "") == "request-changed" and (latest := fresh(item)) is not None:
                    item = latest
                    continue
                break
            count += 1
            print("  登録しました。")
            break
        else:
            print("  内容が変わり続けるので中止しました。")
    print(f"\n設定コマンドの登録を {count} 件記録しました。")
    return count


OLD_MODULES = ("intake", "intake_mark", "intake_adapters", "intake_archive", "intake_cleanup", "intake_import", "mail_adapter",
               "meeting_adapter", "raw_cleanup", "teams_adapter", "knowledge_intake", "knowledge_notes", "posts_migrate",
               "setup_wizard", "feed_events", "feed_triage", "feed_cards", "feed_levels", "feed_switch", "feed_audit")
OLD_SCRIPTS = {m + ".py" for m in OLD_MODULES}
# 旧 DAG が呼ぶ現役のスクリプトと外部アダプターも参照だけ点検する。
DAG_SCRIPTS = OLD_SCRIPTS | {"goalie.py", "posts_mark.py", "posts.py", "teams_export.py"}
OLD_KEYS = {"posts": ("wiki", "allow", "source", "archive_shared", "teams", "mail", "meetings"),
            "": ("intake_cleanup", "raw_cleanup"), "schedule": ("intake_cleanup", "raw_cleanup", "intake")}
ACTIVE, INERT, UNKNOWN = "旧経路が稼働し得る", "残っているだけで稼働経路は無い", "判定不能"
# 旧版の既定値だが、今も実行時刻などを決めている現行の設定。本人の指定と区別できないので表示だけ（更新は止めない）。
IN_USE = "現行設定として使用中"
SETTLED = (INERT, IN_USE)   # 更新未完了に数えない区分
OLD_REF = re.compile(r"(?<![\w-])(?:" + "|".join((*OLD_MODULES, "teams_export", *(Path(n).stem for n in OLD_DAGS))) + r")(?![\w-])")
NEW_SUFFIX = re.compile(r"(?:\.\d+)?\.new$")


@dataclass(frozen=True)
class LegacyItem:
    path: Path
    impact: str
    status: str
    digest: str = ""
    key: str = ""
    edited: str = ""

    @property
    def selectable(self):
        return bool(self.digest)


def legacy_summary(items):
    return "旧経路点検 " + "、".join(f"{status} {sum(i.status == status for i in items)} 件"
                                   for status in (ACTIVE, INERT, IN_USE, UNKNOWN))


def check_unlinked(path):
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            break
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("リンクは点検・削除しません")


def legacy_bytes(path):
    check_unlinked(path)
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("通常ファイルではありません")
    return path.read_bytes()


def legacy_json(data):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("重複キー")
        return obj

    obj = json.loads(data.decode("utf-8-sig"), object_pairs_hook=unique)
    if not isinstance(obj, dict):
        raise ValueError("設定形式が不正です")
    json.dumps(obj, allow_nan=False)
    return obj


def without_legacy_keys(data, keys):
    config = legacy_json(data)
    for dotted in keys:
        section, _, key = dotted.rpartition(".")
        if dotted == "intake" and "posts" in config:
            config["posts"] = posts.config_block(config, migrate=True)
            del config["intake"]
            continue
        if key not in OLD_KEYS.get(section, ()):
            raise ValueError("廃止キーではありません")
        del (config[section] if section else config)[key]
    return json_text(config)


def legacy_commands(path):
    """Dagu の実行ステップだけを見る。説明・コメント・未使用の環境変数は参照に数えない。"""
    import personal_ops
    check_unlinked(path)
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("通常ファイルではありません")
    return dag_commands(personal_ops.yaml_object(path))


# 廃止した goalie のトップレベルのコマンド（goal・work・posts などのドメインの下へ移した）と、直接実行をやめたスクリプト。
# 拡張子なしの goalie は先頭にあるときだけ見る（change-watch の --agent goalie などの値を拾わない）。
OLD_COMMANDS = ("intake", "derivatives", "obsidian", "init", "event", "tick", "act", "cycle", "review", "harvest",
                "status", "proposals", "patterns", "criteria", "approval-report", "hook", "hooks", "policy-ack",
                "doctor", "e2e", "drift", "backup", "restore", "status-page")
# 人が使う操作として goalie system の下へ移した job の操作と、goal show と重なっていた system status など。
OLD_SUBCOMMANDS = (r"job\s+(?:status|sweep|unstick|detect-stuck|export-results|target|route-sync|route-feedback|prompt)",
                   r"system\s+(?:status|status-page)")
OLD_GOALIE_CLI = re.compile(
    r"(?:(?:(?:^|[/\\\s])goalie\.(?:py|cmd)|^(?:\S*[/\\])?goalie)\s+(?:" + "|".join(OLD_SUBCOMMANDS) + r")"
    r"|(?:^|[/\\\s])runner\.py\s+(?:status|sweep|unstick|detect-stuck|export-results|target|route-sync|route-feedback|prompt)"
    r"|(?:(?:^|[/\\\s])goalie\.(?:py|cmd)|^(?:\S*[/\\])?goalie)\s+(?:" + "|".join(OLD_COMMANDS) + r")"
    r"|(?:^|[/\\\s])goalie\s+(?:intake|derivatives)"
    r"|(?:^|[/\\\s])goalie(?:\.py|\.cmd)?\s+posts\s+migrate"
    r"|(?:^|[/\\\s])(?:posts|posts_mark|knowledge_curate|knowledge_digest|knowledge_pages|derivatives|event_list|event_triage)\.py)(?:\s|$)", re.I)


def old_cli_invocation(command, args) -> bool:
    """実行ステップ 1 つが廃止した goalie の CLI を呼ぶか。引用符の有無・goalie.cmd 形式も同じに扱う。"""
    invocation = " ".join([command, *args]).replace('"', "").replace("'", "")
    return bool(OLD_GOALIE_CLI.search(invocation))


def legacy_dag_text(text: str) -> str:
    """DAG の本文に廃止した経路があれば理由を返す（無ければ空）。読めないものは止める側に倒す。

    inspect_legacy と同じ構造解析（dag_commands・old_cli_invocation）を使う。restore の書き戻し判定用。
    """
    if OLD_REF.search(text):
        return "廃止した経路への参照があります"
    try:
        import yaml
        doc = yaml.safe_load(text)
        if not isinstance(doc, dict):
            raise ValueError("最上位")
        commands = dag_commands(doc)
    except Exception:   # YAML の例外・構造の不正は、どれも内容を確かめられないので止める
        return "DAG を解析できません"
    if any(old_cli_invocation(command, args) for command, args in commands):
        return "廃止した goalie コマンドを呼んでいます"
    return ""


def dag_commands(doc):
    """解析済みの DAG から (コマンド, 引数) の一覧を取り出す。"""
    env = {}
    entries = doc.get("env", [])
    for entry in entries if isinstance(entries, list) else [entries]:
        if isinstance(entry, dict):
            env.update(entry)
    commands = []
    for step in doc.get("steps", []):
        if not isinstance(step, dict):
            raise ValueError("steps")
        action = step.get("with", step)
        if not isinstance(action, dict):
            continue
        command = action.get("command")
        if not isinstance(command, str):
            continue
        args = action.get("args", [])
        if not isinstance(args, list):
            raise ValueError("args")
        values = [str(env.get(v[2:-1], v)) if v.startswith("${") and v.endswith("}") else v
                  for v in map(str, args)]
        if not values and " " in command:
            import shlex
            parts = [part.strip("\"'") for part in shlex.split(command, posix=False)]
            if not parts:
                continue
            command, *values = parts
        while values and values[0] in ("-B", "-u", "-I", "-O"):
            values.pop(0)
        commands.append((command, values))
    return commands


def inspect_legacy(hub):
    """読み取り専用。配置記録と実際の登録を区別し、削除可能な既知ファイルだけに指紋を付ける。"""
    import runner
    items = []
    box = hub / runner.BOX_NAME

    def issue(path, label, status=UNKNOWN):
        item = LegacyItem(path, label, status)
        if item not in items:
            items.append(item)

    snapshots = {}

    def read(path):
        if path in snapshots:
            return snapshots[path]
        try:
            snapshots[path] = legacy_bytes(path)
            return snapshots[path]
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            issue(path, "読取不可・リンク")
            return None

    def obj(path):
        data = read(path)
        try:
            return legacy_json(data) if data is not None else {}
        except (ValueError, RecursionError):
            issue(path, "JSON 不正")
            return {}

    def children(folder):
        try:
            check_unlinked(folder)
            return sorted(folder.iterdir())
        except FileNotFoundError:
            return []
        except (OSError, ValueError):
            issue(folder, "配置先を確認できません")
            return []

    record = box / "setup-state.json"
    state = obj(record)
    settings = state.get("settings")
    if not isinstance(settings, dict):
        issue(record, "配置記録なし")
        settings = {}
    generated = state.get("generated", {})

    def setting(name, default):
        value = settings.get(name)
        if value is None:
            return default
        if isinstance(value, str) and "\0" not in value and Path(value).is_absolute():
            return Path(value)
        issue(record, name + " 不正")
        return default

    def candidate(path, impact, status, key=""):
        data = read(path)
        if data is None:
            return
        edited = "手編集あり・記録なし"
        try:
            if isinstance(generated, dict) and generated.get(str(path)) == content_digest(data.decode("utf-8-sig")):
                edited = "手編集なし"
        except UnicodeError:
            pass
        items.append(LegacyItem(path, impact, status, hashlib.sha256(data).hexdigest(), key, edited))

    goalie = setting("goalie_path", GOALIE)
    if goalie.name != "goalie.py" or read(goalie) is None:
        issue(goalie, "記録された goalie.py を確認できません")
    python = setting("python", None)
    live = detect_dagu_dags()
    staging = setting("root_dir", hub.parent) / "dagu"
    saved = setting("dagu", staging)
    if live is None:
        issue(saved, "Dagu 登録先不明")
    elif os.path.normcase(str(live.resolve())) != os.path.normcase(str(saved.resolve())):
        issue(live, f"Dagu 登録先が記録 {saved} と異なります")
    references = {}

    def reference(path, status, managed=False):
        if not path.is_absolute() or ".." in path.parts or "\0" in str(path):
            issue(path, "実行先を特定できません")
            return
        if read(path) is None:
            issue(path, "実行先を読めません")
            status = UNKNOWN
        if path.name in ("goalie.py", "runner.py"):
            expected = goalie.with_name(path.name)
            if path != expected:
                issue(path, f"別の {path.name}（記録 {expected}）", status)
        elif path.stem in OLD_MODULES and path.suffix == ".py":
            if not managed:
                issue(path, "管理外の旧モジュール参照を手で確認")
            elif references.get(path) != ACTIVE and status != INERT:
                references[path] = status

    def folder_key(folder):
        try:
            return os.path.normcase(str(folder.resolve()))
        except (OSError, RuntimeError):
            return os.path.normcase(os.path.abspath(folder))

    folders = {}
    for folder in (live, saved, staging):   # 同じ実体の別表記は1回だけ。登録先の表記を優先する
        if folder is not None:
            folders.setdefault(folder_key(folder), folder)
    for folder in folders.values():
        paths = children(folder)
        if live and folder_key(folder) == folder_key(live):
            for name in ("agent-cycle.yaml", "agent-batch.yaml"):
                if folder / name not in paths:
                    issue(folder / name, "現行 DAG がありません")
        for path in paths:
            base = NEW_SUFFIX.sub("", path.name)
            old = base in OLD_DAGS
            current = base in ("agent-cycle.yaml", "agent-batch.yaml")
            if not (old or current or (live and folder_key(folder) == folder_key(live) and path.suffix in (".yaml", ".yml"))):
                continue
            status = INERT if base != path.name or (live and folder_key(folder) != folder_key(live)) else UNKNOWN
            if current and base != path.name:
                issue(path, "未反映の現行 DAG 案", INERT)
            if old and status == INERT:
                candidate(path, "旧 DAG を削除", status)
                continue
            try:
                commands = legacy_commands(path)
                if (old or current) and not commands:
                    raise ValueError("実行ステップ不明")
                verified = False
                for command, args in commands:
                    if old_cli_invocation(command, args):
                        issue(path, "旧 goalie コマンドを手で確認")
                    if not args or Path(args[0]).name not in DAG_SCRIPTS:
                        if OLD_REF.search(command + " " + " ".join(args)) or "goalie.py" in command:
                            issue(path, "DAG の実行形式を確認してください")
                        continue
                    script = Path(args[0])
                    executable = shutil.which(command)
                    ok = executable and re.fullmatch(r"(?:python[0-9.]*|py)(?:\.exe)?", Path(executable).name, re.I)
                    if python and executable and Path(executable) != python:
                        issue(path, f"Python {executable} が記録 {python} と異なります")
                    route = status
                    if (status != INERT and live and folder_key(folder) == folder_key(live) and ok and script.is_absolute()
                            and ".." not in script.parts and read(script) is not None):
                        route = ACTIVE
                        verified = True
                    elif status != INERT:
                        issue(path, "Python・実行先不明")
                    if script.name == "teams_export.py":
                        issue(path, "旧 teams_export.py 参照を手で確認", route)
                    if not ok:
                        continue
                    reference(script, route, managed=script.parent == goalie.parent)
                    if not old and script.name in OLD_SCRIPTS:
                        issue(path, "旧モジュール参照を修正", route)
                if current and not verified and status != INERT:
                    issue(path, "現行 DAG の実行先未確認")
                if old and verified:
                    status = ACTIVE
            except (OSError, ValueError, TypeError, RecursionError, ImportError):
                issue(path, "DAG を解析できません")
            if old:
                candidate(path, "旧 DAG を削除", status)

    # アプリに貼り付けた登録値は、生成ファイルからは取得できない。
    prompt = hub / "copilot-automation-prompt.txt"
    issue(prompt, "Copilot の有効な登録はアプリで照合してください")
    for path in dict.fromkeys([prompt, setting("copilot", prompt)] + [
            p for p in children(hub) if NEW_SUFFIX.sub("", p.name) == prompt.name]):
        data = read(path)
        if data is None:
            issue(path, "プロンプトを確認できません")
            continue
        try:
            text = data.decode("utf-8-sig")
        except UnicodeError:
            issue(path, "プロンプト読取不可")
            continue
        draft = path != prompt and NEW_SUFFIX.sub("", path.name) == prompt.name and path.parent == hub
        if OLD_REF.search(text):
            if draft:
                candidate(path, "旧プロンプト案を削除", INERT)
            else:
                issue(path, "旧参照を手で修正")
        for match in re.finditer(r"""["']([^"'\n]+\.py)["']|(?:^|\s)(\S+\.py)(?=\s|$)""", text):
            script = Path(match[1] or match[2])
            if script.name in ("goalie.py", "runner.py") or script.name in OLD_SCRIPTS:
                reference(script, INERT if draft else UNKNOWN, managed=script.parent == goalie.parent)

    for path in children(goalie.parent):
        if NEW_SUFFIX.sub("", path.name) in OLD_SCRIPTS:
            references.setdefault(path, INERT if NEW_SUFFIX.search(path.name) else UNKNOWN)
    for path, status in references.items():
        candidate(path, "旧 Python モジュールを削除", status)
    caches = {goalie.parent / "__pycache__": set(OLD_MODULES)}
    for folder, stems in caches.items():
        for path in children(folder):
            if path.name.split(".")[0] in stems and re.fullmatch(r"\w+(?:\.[\w-]+(?:\.opt-\d+)?)?\.pyc", path.name):
                candidate(path, "旧キャッシュを削除", INERT)

    config = hub / GOALIE_CONFIG
    if read(config) is None:
        issue(config, "現行設定を確認できません")
    settings_json = obj(config)
    if "intake" in settings_json:
        if isinstance(settings_json.get("posts"), dict) and isinstance(settings_json["intake"], dict):
            candidate(config, "旧設定のみ削除", UNKNOWN, "intake")
        else:
            issue(config, "旧設定 intake → posts（初期設定ウィザードを再実行）")
    if "feed_triage" in settings_json or (
            isinstance(settings_json.get("schedule"), dict) and "feed_triage" in settings_json["schedule"]):
        issue(config, "旧設定 feed_triage → event_triage（初期設定ウィザードを再実行）")
    try:
        obsidian_path = layout.place(hub, "obsidian.json")
    except (KeyError, layout.Migrating, OSError):
        obsidian_path = None
    if obsidian_path is not None and "feed" in obj(obsidian_path):
        issue(obsidian_path, "旧設定 feed → events（初期設定ウィザードを再実行）")
    if obsidian_path is not None:
        vault = obj(obsidian_path).get("vault")
        folder = obj(obsidian_path).get("folder", "agent")
        if isinstance(vault, str) and vault and isinstance(folder, str):
            old_dir = Path(vault) / folder / "feed"
            new_dir = Path(vault) / folder / "events"
            if old_dir.exists() or old_dir.is_symlink():
                issue(old_dir, "新旧の agent/feed と agent/events を手で確認" if new_dir.exists() or new_dir.is_symlink()
                      else "旧 agent/feed（初期設定ウィザードを再実行）")
    for old_name, new_name in OLD_EVENT_FILES:
        for folder in (hub / layout.WORK, hub / layout.WORK / "ledger", hub / layout.WORK / "queue"):
            old, new = folder / old_name, folder / new_name
            if old.exists() or old.is_symlink():
                issue(old, f"新旧の {old_name} と {new_name} を手で確認" if new.exists() or new.is_symlink()
                      else f"旧 {old_name}（初期設定ウィザードを再実行）")
    for folder in (hub / layout.WORK, hub / layout.WORK / "ledger", hub / layout.WORK / "queue"):
        old = folder / "feed-triage.lock"
        if old.exists() or old.is_symlink():
            issue(old, "旧 feed-triage.lock（初期設定ウィザードを再実行）")
    old_marks = hub / posts.OLD_MARKS_LEDGER
    if read(old_marks) is not None:
        issue(old_marks, "新旧の印台帳を手で確認" if read(hub / posts.MARKS_LEDGER) is not None
              else "旧印台帳（初期設定ウィザードを再実行）")
    # 時刻は現在も有効な指定。本人の設定と区別できないため、削除候補にはしない。
    schedule = settings_json.get("schedule")
    if isinstance(schedule, dict):
        for name, hour in (("knowledge_curate", "03:30"), ("harvest", OLD_HARVEST_SCHEDULE["at"])):
            if schedule.get(name) in ({"at": hour}, {"at": [hour]},
                                      {"at": hour, "grace_hours": 6}, {"at": [hour], "grace_hours": 6}):
                issue(config, f"schedule.{name} の旧既定（毎日 {hour} に固定して実行中）", IN_USE)
    pin = box / "kiro-command-pin.json"
    if read(pin) is not None:
        issue(pin, "旧 Kiro 固定記録", INERT)
    # 目標直下とワークスペースの仕事だけを調べ、無関係な state.json は開かない。
    states = [hub / "state.json"]
    for area in ("works", "archive"):
        states.extend(folder / "state.json" for folder in children(hub / layout.WORK / area)
                      if re.fullmatch(r"w[1-9][0-9]*", folder.name))
    for path in states:
        if "done_check_pin" in obj(path):
            issue(path, "旧 done_check_pin", INERT)
    # 移行前に削除すると停止指定が消えるため、削除候補にはしない。
    for path, parts, replacement in (
            (layout.place(hub, "obsidian.json"), ("events", OLD_FEED), "events.events"),
            (hub / "policy.json", ("discovery", "collectors", OLD_POSTS), "discovery.collectors.posts")):
        block = obj(path)
        for part in parts[:-1]:
            block = block.get(part) if isinstance(block, dict) else None
        if isinstance(block, dict) and parts[-1] in block:
            issue(path, f"旧設定 {'.'.join(parts)} → {replacement}（初期設定ウィザードを再実行）")
    for section, keys in OLD_KEYS.items():
        block = settings_json.get(section, {}) if section else settings_json
        if not isinstance(block, dict):
            issue(config, section + " の形式不正")
            continue
        for key in keys:
            if key in block:
                candidate(config, "旧設定のみ削除", UNKNOWN,
                          f"{section}.{key}" if section else key)

    home = setup_home()
    installed = home / ".copilot/installed-plugins/goalie"
    if installed in children(installed.parent):
        issue(installed, "Copilot で goalie を手動アンインストール")
    targets = box / "targets.json"
    discipline = obj(targets).get("discipline", {})
    location = discipline.get("state_dir") if isinstance(discipline, dict) else None
    base = home / ("AppData/Local" if os.name == "nt" else ".local/state")
    if location is None:
        locations = [base / "goalie", base / "hookpack"]
    elif isinstance(location, str) and "\0" not in location and Path(location).is_absolute():
        locations = [Path(location)]
    else:
        issue(targets, "作法の配置先不明")
        locations = []
    legacy_states = {base / "hookpack", *(path for path in locations if path.name == "hookpack")}
    state_base = os.environ.get("LOCALAPPDATA" if os.name == "nt" else "XDG_STATE_HOME")
    if state_base:
        legacy_states.add(Path(state_base).absolute() / "hookpack")
    if os.environ.get("HOOKPACK_HOME"):
        legacy_states.add(Path(os.environ["HOOKPACK_HOME"]).absolute())
    for path in sorted(legacy_states):
        if path in children(path.parent):
            issue(path, "旧 hookpack 状態フォルダ（作法の台帳を使用中の可能性あり・保持）")
    for location in locations:
        market = location / "plugin-marketplace"
        manifest_path = market / ".github/plugin/marketplace.json"
        shared = False
        if read(manifest_path) is not None:
            manifest = obj(manifest_path)
            plugins = manifest.get("plugins")
            shared = not (manifest.get("name") == "goalie" and isinstance(plugins, list) and len(plugins) == 1
                          and isinstance(plugins[0], dict) and plugins[0].get("name") == "goalie")
        for name in ("plugins/goalie/hooks.json", "plugins/goalie/plugin.json", ".github/plugin/marketplace.json"):
            path = market / name
            if shared:
                if read(path) is not None:
                    issue(path, "専用の配布定義と確認できません")
                continue
            candidate(path, "旧プラグイン配布ファイルを削除", UNKNOWN)
    return items


def remove_legacy(hub, selected):
    """選択と停止確認の後だけ呼ぶ。全件を保存し、閉じた控えを検証してから変更する。"""
    import zipfile
    current = set(inspect_legacy(hub))
    groups = {}
    for item in selected:
        if item.selectable and item in current:
            groups.setdefault(item.path, []).append(item)
        else:
            print(f"変更・対象外のため保持 {item.path} {item.key}")
    if not groups:
        return
    folder = hub / ".goalie/backups"
    check_unlinked(folder)
    # 控えには設定全文・実パスを含む。衝突したら上書きせず中止する。
    backup = folder / f"legacy-{time.time_ns()}.zip"
    if backup.exists() or backup.is_symlink():
        print("控えの名前が既存ファイルと衝突するため、控えも削除も行いません。再実行してください。")
        return
    folder.mkdir(parents=True, exist_ok=True)
    manifest = {}
    with os.fdopen(os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as output, \
            zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for index, (path, items) in enumerate(groups.items()):
            data = legacy_bytes(path)
            if any(hashlib.sha256(data).hexdigest() != item.digest for item in items):
                raise ValueError(f"控え作成中に変更されたため中止 {path}")
            name = f"{index}/{path.name}"
            manifest[name] = str(path)
            archive.writestr(name, data)
        archive.writestr("paths.json", json_text(manifest))
    with zipfile.ZipFile(backup) as archive:
        if archive.testzip() is not None:
            raise ValueError("控えの検証に失敗しました")
    print(f"控え {backup}")
    for path, items in groups.items():
        try:
            data = legacy_bytes(path)
        except (ValueError, OSError):
            print(f"読取不可・変更のため保持 {path}")
            continue
        if hashlib.sha256(data).hexdigest() != items[0].digest:
            print(f"変更されたため保持 {path}")
            continue
        if items[0].key:
            import tempfile
            content = without_legacy_keys(data, [item.key for item in items])
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
                temporary = Path(output.name)
                try:
                    output.write(content.encode("utf-8"))
                    output.close()
                    if legacy_bytes(path) != data:
                        print(f"変更されたため保持 {path}")
                        continue
                    os.replace(temporary, path)
                finally:
                    temporary.unlink(missing_ok=True)
        else:
            path.unlink()


def cleanup_legacy(options):
    if options.check or options.yes or not interactive() or not sys.stdout.isatty():
        return 2
    hub = path_for(options.hub) if options.hub else ask_path("ハブ", last_hub(setup_home()))
    if hub is None:
        return 130
    import runner
    try:
        check_unlinked(hub / runner.BOX_NAME)
    except (OSError, ValueError):
        print("ハブへのリンク経由では点検しません。実体のフォルダを指定してください。")
        return 2
    if not (hub / runner.BOX_NAME).is_dir():
        print("受け箱のあるハブを指定してください。")
        return 2
    items = inspect_legacy(hub)
    print("現行は agent-cycle.yaml / agent-batch.yaml と明示登録の posts.sources。")
    print(legacy_summary(items))
    choices = []
    for item in items:
        if item.selectable:
            choices.append(item)
        number = str(len(choices)) if item.selectable else "案内"
        print(f"[{number}] {item.impact} {str(item.path)!r} {item.key} {item.edited}（{item.status}）")
    if choices:
        print(f"控えは {hub / '.goalie/backups'} の legacy-*.zip（設定は全文・実パスを含むため共有禁止）")
        answer = input("削除番号（カンマ区切り、全部、既定はなし）> ").strip()
        if answer in ("全部", "all"):
            selected = choices
        elif re.fullmatch(r"[1-9]\d*(?:[,、 ]+[1-9]\d*)*", answer):
            numbers = sorted(set(map(int, re.split("[,、 ]+", answer))))
            if numbers[-1] > len(choices):
                print("範囲外のため中止")
                return 2
            selected = [choices[n - 1] for n in numbers]
        else:
            selected = []
        if selected and input("Dagu と Copilot の両方を停止しましたか [y/N] > ").strip().lower() == "y":
            try:
                remove_legacy(hub, selected)
            finally:
                items = inspect_legacy(hub)
                print("再診断", legacy_summary(items))
    if any(item.status not in SETTLED for item in items):
        print("更新未完了。登録と参照先を確認してください。")
        return 1
    return 0


def start(options: Options | None = None) -> int:
    """起動直後に何をするかを聞き、選んだ処理を進める。端末で起動する。

    options はテストなどの呼び出し側が、対話なしで値を渡すためにだけ使う。
    """
    options = options if options is not None else Options()
    if not (options.check or options.restore is not None or options.yes):
        if not interactive():
            print("goalie system setup は端末で起動してください（質問に答えて設定します）。", file=sys.stderr)
            return 2
        mode = choose_mode()
        if mode is None:
            print("中止しました。ファイルは変更していません。")
            return 130
        print()
        if mode == "restore":
            return restore(options)
        if mode == "migrate":
            return migrate_layout(options)
        if mode == "wiki-migrate":
            return migrate_wiki(options)
        if mode == "posts-normalize":
            return normalize_aggregate_posts()
        if mode == "legacy":
            return cleanup_legacy(options)
        if mode == "approve-checks":
            return approve_checks(options)
        options = replaced(options, check=mode == "check")
    if options.restore is not None:
        return restore(options)
    return Wizard(options).run()


def regenerate(directory: str) -> int:
    """前回の設定のまま、生成物を今の版に合わせる。install.py と自動更新だけが、配置したコピーで呼ぶ。

    更新元の記録は人の操作でしか変えないため、ここでは書かない。
    """
    import auto_update

    settings = auto_update.settings_for(Path(directory))
    return Wizard(Options(yes=True, hub=directory, obsidian_vault=settings["update_vault"],
                          dagu_dir=settings["dagu"], pin_source=False)).run()


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(
        prog="goalie system setup", description="端末で質問に答えて、初期設定・設定の変更・承認・移行をする（オプションなし）")
    if argv and argv[0] not in ("-h", "--help"):
        print("goalie system setup はオプションを取りません。引数なしで起動し、画面の中で選びます。", file=sys.stderr)
        return 2
    parser.parse_args(argv)
    try:
        return start()
    except (EOFError, KeyboardInterrupt):
        print("\n設定を中断しました。もう一度起動すると、前回のハブから再開できます。", file=sys.stderr)
        return 130
    except (OSError, ValueError, layout.InvalidLayout) as error:
        print(error, file=sys.stderr)
        return 1
