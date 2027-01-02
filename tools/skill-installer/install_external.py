#!/usr/bin/env python3
"""外部スキルと外部ツールを Kiro / GitHub Copilot 向けにホームへ入れる・更新する。

sandbox リポジトリの install.py の「外部ツール」部分（手順 7〜12）を単体で動くように
切り出し、headroom・aider・diagram-design・codegraph（MCP サーバー）を外して draw.io スキルを
足したもの。MCP サーバーは入れない。標準ライブラリだけで動く。

使い方:
    python install_external.py                     # Copilot と Kiro の両方へ入れる・更新する
    python install_external.py --agent kiro        # Kiro だけ
    python install_external.py --only drawio rtk   # 指定したものだけ
    python install_external.py --dry-run           # 何をするかだけ表示
    python install_external.py --list              # 対象一覧
    python install_external.py --audit-refs       # 導入済みスキルの外部参照を点検
    python install_external.py --audit-skills     # 導入済みスキルの中身を点検
    python install_external.py --audit-mcp        # MCP 設定を点検

入れる先（ホーム配下）:
    Copilot  ~/.copilot/skills/<name>/       （Copilot CLI と VS Code が個人スキルとして読む）
    Kiro     ~/.kiro/skills/<name>/          （KIRO_HOME があればそちら）
             ~/.kiro/steering/<name>.md      （スキルの仕組みを持たないものは steering へ）

冪等: 何度実行してもよい。導入済みで最新ならスキップし、配布元が新しくなっていれば更新する。
      取り込んだスキルの版は <エージェントのホーム>/external-skills.lock.json に記録する。
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import platform
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePath, PurePosixPath
from urllib import error as urllib_error
from urllib import request as urllib_request
from urllib.parse import urlparse

AGENTS = ("copilot", "kiro")
LOCK_NAME = "external-skills.lock.json"
USER_AGENT = "external-skills-installer"

# Kiro が SKILL.md のフロントマターとして挙げている項目（https://kiro.dev/docs/skills/）
KIRO_FRONTMATTER_KEYS = ("name", "description", "license", "compatibility", "metadata")
SKILL_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
MAX_DESCRIPTION = 1024
# Claude Code だけが展開する変数。Copilot / Kiro では展開されないので実パスへ置き換える
SKILL_DIR_VARS = ("${CLAUDE_SKILL_DIR}", "${CLAUDE_PLUGIN_ROOT}")


# ---------------------------------------------------------------------------
# 一覧（足すときはここに 1 行増やす）
# ---------------------------------------------------------------------------

# 公開リポジトリのフォルダをそのままスキルとして置くもの
REPO_SKILLS: list[dict[str, str]] = [
    {"name": "caveman", "repo": "JuliusBrussee/caveman", "branch": "main",
     "path": "skills/caveman", "description": "出力トークンを減らす簡潔モード"},
    {"name": "yomiyasu", "repo": "nanaism/yomiyasu", "branch": "main",
     "path": "skills/yomiyasu", "description": "AI が書いた日本語を自然な日本語へ推敲する"},
    {"name": "drawio", "repo": "jgraph/drawio-mcp", "branch": "main",
     "path": "plugins/copilot/skills/drawio",
     "description": "draw.io の図（.drawio / PNG / SVG / PDF）を手元で作る"},
]

# Obsidian 公式スキル（obsidianmd/obsidian-skills）。--only obsidian でまとめて指定できる
OBSIDIAN_SKILLS = {
    "obsidian-markdown": "Obsidian 形式の Markdown（wikilink・callout・プロパティ）",
    "obsidian-bases": "Obsidian Bases（.base）のビュー・フィルター・数式",
    "json-canvas": "JSON Canvas（.canvas）",
    "obsidian-cli": "Obsidian CLI で保管庫を操作する",
    "obsidian-headless": "Obsidian Headless（ob）で Sync / Publish",
    "defuddle": "Web ページから本文だけを Markdown で取り出す",
    "knap": "テンプレートと JSON / CSV から Markdown を作る",
}
REPO_SKILLS += [
    {"name": name, "repo": "obsidianmd/obsidian-skills", "branch": "main",
     "path": f"plugins/obsidian/skills/{name}", "description": desc, "group": "obsidian"}
    for name, desc in OBSIDIAN_SKILLS.items()
]

TOOLS: list[tuple[str, str]] = [
    ("playwright-cli", "ブラウザ操作 CLI とスキル（npm）"),
    ("graphify", "知識グラフ化 CLI とスキル（PyPI）"),
    ("rtk", "コマンド出力を縮める CLI（Copilot は hook、Kiro は steering）"),
    ("ponytail", "最小実装モード（Copilot は plugin、Kiro は steering）"),
]

ALL_NAMES = [s["name"] for s in REPO_SKILLS] + [name for name, _ in TOOLS]
GROUPS = {"obsidian": [s["name"] for s in REPO_SKILLS if s.get("group") == "obsidian"]}


def expand_names(names: list[str]) -> list[str]:
    """グループ名（obsidian など）を個々の名前へ広げる。順序は保つ。"""
    out: list[str] = []
    for n in names:
        for m in GROUPS.get(n, [n]):
            if m not in out:
                out.append(m)
    return out


# ---------------------------------------------------------------------------
# 環境・パス
# ---------------------------------------------------------------------------

def detect_os() -> str:
    """windows / mac / wsl / linux のどれかを返す。"""
    system = platform.system()
    if system == "Windows":
        return "windows"
    if system == "Darwin":
        return "mac"
    try:
        with open("/proc/version", encoding="utf-8") as f:
            ver = f.read().lower()
        if "microsoft" in ver or "wsl" in ver:
            return "wsl"
    except OSError:
        pass
    return "linux"


def user_home() -> Path:
    # Windows では USERPROFILE、それ以外は HOME（expanduser が OS に合わせて選ぶ）
    return Path(os.path.expanduser("~"))


def agent_home(agent: str) -> Path:
    if agent == "kiro" and os.environ.get("KIRO_HOME"):
        return Path(os.environ["KIRO_HOME"])
    return user_home() / f".{agent}"


def skill_dir(agent: str, name: str) -> Path:
    return agent_home(agent) / "skills" / name


def steering_file(name: str) -> Path:
    return agent_home("kiro") / "steering" / f"{name}.md"


def user_bin_dirs() -> list[Path]:
    """uv / pipx / pip --user / インストーラがコマンドを置くが PATH に無いことがある場所。"""
    home = user_home()
    dirs = [home / ".local" / "bin", home / ".cargo" / "bin"]
    if platform.system() == "Windows":
        appdata = os.environ.get("APPDATA")
        if appdata:
            ver = f"Python{sys.version_info[0]}{sys.version_info[1]}"
            dirs.append(Path(appdata) / "Python" / ver / "Scripts")
    else:
        import site
        dirs.append(Path(site.getuserbase()) / "bin")
    return dirs


def which(cmd: str) -> str | None:
    """PATH 上のコマンド（Windows の npm.cmd なども拾う）。無ければユーザー領域の bin も探す。"""
    found = shutil.which(cmd)
    if found:
        return found
    for d in user_bin_dirs():
        found = shutil.which(cmd, path=str(d))
        if found:
            return found
    return None


# ---------------------------------------------------------------------------
# 実行まわり
# ---------------------------------------------------------------------------

@dataclass
class Ctx:
    agents: list[str]
    force: bool = False
    dry_run: bool = False
    os_name: str = field(default_factory=detect_os)
    keep_extra_files: bool = False
    _repo_cache: dict[tuple[str, str], tuple[Path, str | None]] = field(default_factory=dict)
    _head_cache: dict[tuple[str, str], str | None] = field(default_factory=dict)
    _tmp: tempfile.TemporaryDirectory | None = None

    def tmpdir(self) -> Path:
        if self._tmp is None:
            self._tmp = tempfile.TemporaryDirectory(prefix="ext-skills-")
        return Path(self._tmp.name)

    def close(self) -> None:
        if self._tmp is not None:
            self._tmp.cleanup()


def log(msg: str) -> None:
    print(f"   {msg}", flush=True)


def run(cmd: list[str], *, ctx: Ctx | None = None, mutate: bool = False,
        cwd: str | Path | None = None, timeout: int = 600, quiet: bool = False,
        stdin_devnull: bool = False) -> tuple[int, str]:
    """コマンドを実行して (終了コード, 出力) を返す。mutate=True かつ dry-run なら実行しない。"""
    exe = which(cmd[0]) or cmd[0]
    full = [exe, *cmd[1:]]
    if mutate:
        log("$ " + " ".join(cmd))
        if ctx is not None and ctx.dry_run:
            return 0, ""
    try:
        proc = subprocess.run(
            full, cwd=cwd, timeout=timeout, capture_output=True,
            stdin=subprocess.DEVNULL if stdin_devnull else None,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, str(exc)
    out = _decode(proc.stdout) + _decode(proc.stderr)
    if mutate and not quiet and proc.returncode != 0 and out.strip():
        for line in out.strip().splitlines()[-5:]:
            log(f"  {line}")
    return proc.returncode, out


def write_text_lf(path: Path, text: str) -> None:
    """改行を LF のまま UTF-8 で書く（Windows でも CRLF にしない。3.9 でも動く形）。"""
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def _decode(data: bytes | None) -> str:
    if not data:
        return ""
    for enc in ("utf-8", "cp932", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def http_get(url: str, timeout: int = 60) -> bytes | None:
    try:
        req = urllib_request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib_request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except (urllib_error.URLError, TimeoutError, OSError):
        return None


_VERSION = re.compile(
    r"(?<![\w.])[vV]?(?P<version>(?P<release>[0-9]+(?:\.[0-9]+)+)"
    r"(?:-(?P<pre>[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)|(?P<stage>a|b|rc)(?P<num>[0-9]+))?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?)(?![\w.+-])"
)


def parse_version(text: str | None) -> tuple | None:
    m = _VERSION.fullmatch(text.strip()) if isinstance(text, str) else None
    if not m:
        return None
    try:
        release = tuple(map(int, m["release"].split(".")))
        # 正式版はプレリリースより後。SemVer の数値識別子は文字列より先。
        if m["pre"]:
            pre = tuple((0, int(x)) if x.isdigit() else (1, x) for x in m["pre"].split("."))
        elif m["stage"]:
            pre = ((1, m["stage"]), (0, int(m["num"])))
        else:
            pre = ()
        return release, (not pre, pre)
    except ValueError:
        return None


def is_outdated(current: str | None, latest: str | None) -> bool | None:
    """古ければ True、最新なら False、比べられなければ None。"""
    cur, lat = parse_version(current), parse_version(latest)
    if cur is None or lat is None:
        return None
    cur, cur_pre = cur
    lat, lat_pre = lat
    # "1.2" と "1.2.0" を同じ版として比べる（足りない桁は 0 とみなす）
    width = max(len(cur), len(lat))
    return (cur + (0,) * (width - len(cur)), cur_pre) < (lat + (0,) * (width - len(lat)), lat_pre)


# ---------------------------------------------------------------------------
# lock ファイル（取り込んだ版の記録）
# ---------------------------------------------------------------------------

def load_lock(agent: str, *, for_update: bool = False) -> dict:
    path = agent_home(agent) / LOCK_NAME
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    except OSError:
        if for_update:
            raise  # 読み取れない既存の記録を空のデータで上書きしない
        return {}


def lock_matches(agent: str, name: str, **expected) -> bool:
    """lock に name の記録があり、expected の値がすべて一致するか。"""
    entry = load_lock(agent).get(name)
    return isinstance(entry, dict) and all(entry.get(k) == v for k, v in expected.items())


def save_lock_entry(agent: str, name: str, entry: dict, ctx: Ctx) -> None:
    if ctx.dry_run:
        return
    data = load_lock(agent, for_update=True)
    data[name] = {**entry, "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    path = agent_home(agent) / LOCK_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    # 途中で止まっても既存の lock を壊さないよう、一時ファイルに書いてから置き換える
    tmp = tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", prefix=f".{LOCK_NAME}.", suffix=".tmp",
        dir=path.parent, delete=False,
    )
    try:
        with tmp as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp.name, path)
    except BaseException:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------------------
# SKILL.md を Copilot / Kiro 向けに整える
# ---------------------------------------------------------------------------

def _split_frontmatter(text: str) -> tuple[list[str], str] | None:
    m = re.match(r"^---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(\r?\n|$)", text, re.DOTALL)
    if not m:
        return None
    return m.group(1).splitlines(), text[m.end():]


def _entries(fm_lines: list[str]) -> list[tuple[str | None, list[str]]]:
    """フロントマターをトップレベルの項目ごとに分ける。(キー, 行) の並び。"""
    entries: list[tuple[str | None, list[str]]] = []
    for line in fm_lines:
        m = re.match(r"^([A-Za-z0-9_-]+)\s*:", line)
        if m and not line[0].isspace():
            entries.append((m.group(1), [line]))
        elif entries:
            entries[-1][1].append(line)
        else:
            entries.append((None, [line]))
    return entries


def _scalar_text(lines: list[str]) -> str:
    """description のような文字列項目を 1 行の素の文字列にする（> | " ' に対応）。"""
    first = lines[0].split(":", 1)[1].strip()
    rest = [ln.strip() for ln in lines[1:]]
    if first in ("", ">", "|", ">-", "|-", ">+", "|+"):
        joiner = "\n" if first.startswith("|") else " "
        return joiner.join(ln for ln in rest if ln).strip()
    value = " ".join([first, *[ln for ln in rest if ln]]).strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        inner = value[1:-1]
        if value[0] == '"':
            try:
                return json.loads(value)
            except json.JSONDecodeError:
                return inner
        return inner.replace("''", "'")
    return value


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    # 文の切れ目で切れるならそこで切る
    for sep in ("。", ". ", "、", ", ", " "):
        pos = cut.rfind(sep)
        if pos >= limit // 2:
            cut = cut[: pos + len(sep)].rstrip()
            break
    return cut + "…"


def adapt_skill_md(text: str, folder: str, install_dir: PurePath, agent: str) -> tuple[str, list[str]]:
    """SKILL.md を対象エージェントが読める形に整える。(新しい本文, 変えた点) を返す。

    - name はフォルダ名と同じにする（Kiro はフォルダ名と一致を求める）
    - description は 1024 文字までに収める（Agent Skills の上限）
    - Kiro: 知られていない項目（allowed-tools など）は metadata の下へ移す
    - ${CLAUDE_SKILL_DIR} などの Claude Code 専用変数はスキルの実パスへ置き換える
    """
    notes: list[str] = []
    skill_path = install_dir.as_posix()
    for var in SKILL_DIR_VARS:
        if var in text:
            text = text.replace(var, skill_path)
            notes.append(f"{var} を実パスへ置換")

    split = _split_frontmatter(text)
    if split is None:
        desc = f"{folder} skill"
        notes.append("フロントマターが無いため name / description を追加")
        return f"---\nname: {folder}\ndescription: {json.dumps(desc)}\n---\n\n{text}", notes
    fm_lines, body = split
    entries = _entries(fm_lines)

    out: list[tuple[str | None, list[str]]] = []
    moved: list[list[str]] = []
    have_name = False
    for key, lines in entries:
        if key == "name":
            have_name = True
            value = _scalar_text(lines)
            if value != folder:
                notes.append(f"name を '{value}' からフォルダ名 '{folder}' へ")
                lines = [f"name: {folder}"]
        elif key == "description":
            value = _scalar_text(lines)
            if len(value) > MAX_DESCRIPTION:
                value = _truncate(value, MAX_DESCRIPTION)
                notes.append(f"description を {MAX_DESCRIPTION} 文字に短縮")
                lines = [f"description: {json.dumps(value, ensure_ascii=False)}"]
        elif agent == "kiro" and key is not None and key not in KIRO_FRONTMATTER_KEYS:
            moved.append(lines)
            notes.append(f"{key} を metadata の下へ")
            continue
        out.append((key, lines))
    if not have_name:
        out.insert(0, ("name", [f"name: {folder}"]))
        notes.append("name を追加")

    if moved:
        block = [ln if not ln.strip() else "  " + ln for lines in moved for ln in lines]
        for i, (key, lines) in enumerate(out):
            if key == "metadata":
                inline = lines[0].split(":", 1)[1].strip()
                if inline in ("", "{}"):
                    out[i] = (key, ["metadata:", *lines[1:], *block])
                    break
        else:
            out.append(("metadata", ["metadata:", *block]))

    new_fm = "\n".join(ln for _, lines in out for ln in lines)
    return f"---\n{new_fm}\n---\n{body}", notes


def merge_skill_files(src: Path, dest: Path) -> None:
    """配布ファイルだけを置き換え、配置先にしかない設定を残す。リンク先には書かない。"""
    dest.mkdir(exist_ok=True)
    info = dest.lstat()
    if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_reparse_tag", 0) in (0xA0000003, 0xA000000C):
        raise ValueError(f"配置先が通常のディレクトリではありません: {dest}")
    for item in src.iterdir():
        target = dest / item.name
        if item.is_symlink():
            raise ValueError(f"配布ファイルにリンクがあります: {item}")
        if item.is_dir():
            merge_skill_files(item, target)
        else:
            if os.path.lexists(target) and not stat.S_ISREG(target.lstat().st_mode):
                raise ValueError(f"配置先が通常のファイルではありません: {target}")
            with tempfile.TemporaryDirectory(dir=dest) as tmp:
                staged = Path(tmp) / item.name
                shutil.copy2(item, staged)
                os.replace(staged, target)


def place_skill(src: Path, name: str, agent: str, ctx: Ctx) -> list[str]:
    """src のスキルフォルダを整えてからエージェントのスキル置き場へ置く。"""
    dest = skill_dir(agent, name)
    if not (src / "SKILL.md").is_file():
        raise ValueError(f"{src} に SKILL.md がありません")
    text = (src / "SKILL.md").read_text(encoding="utf-8")
    new_text, notes = adapt_skill_md(text, name, dest, agent)
    if ctx.dry_run:
        log(f"[dry-run] {dest} へ配置")
        return notes
    staged = ctx.tmpdir() / f"stage-{agent}-{name}"
    if staged.exists():
        shutil.rmtree(staged)
    shutil.copytree(src, staged, ignore=shutil.ignore_patterns(".git"))
    write_text_lf(staged / "SKILL.md", new_text)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.parent.is_symlink() or getattr(dest.parent.lstat(), "st_reparse_tag", 0) in (0xA0000003, 0xA000000C):
        raise ValueError("スキル配置先の親ディレクトリがリンクです")
    if ctx.keep_extra_files:
        merge_skill_files(staged, dest)
        return notes
    # コピー完了まで既存版を残し、同一ファイルシステム内で入れ替える。
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        replacement = Path(tmp)
        shutil.copytree(staged, replacement, dirs_exist_ok=True)
        if not os.path.lexists(dest):
            replacement.rename(dest)
        else:
            backup_dir = Path(tempfile.mkdtemp(dir=dest.parent))
            backup = backup_dir / "previous"
            try:
                dest.rename(backup)
                try:
                    replacement.rename(dest)
                except OSError:
                    backup.rename(dest)
                    raise
            finally:
                # 復元自体に失敗した場合は退避した既存版を残す。
                if not os.path.lexists(backup) or not replacement.exists():
                    shutil.rmtree(backup_dir)
    return notes


# ---------------------------------------------------------------------------
# 公開リポジトリから取ってくる
# ---------------------------------------------------------------------------

def remote_head(repo: str, branch: str) -> str | None:
    """配布元ブランチ先頭のコミット。git ls-remote → GitHub API の順に試す。"""
    if which("git"):
        rc, out = run(["git", "ls-remote", f"https://github.com/{repo}.git", f"refs/heads/{branch}"],
                      timeout=60)
        m = re.match(r"^([0-9a-f]{40})\s", out)
        if rc == 0 and m:
            return m.group(1)
    data = http_get(f"https://api.github.com/repos/{repo}/commits/{branch}", timeout=20)
    if data:
        try:
            sha = json.loads(data).get("sha", "")
            if isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}", sha):
                return sha
        except (ValueError, AttributeError, RecursionError):
            pass
    return None


def safe_extract(archive: zipfile.ZipFile, prefix: str, dest: Path) -> int:
    """zip の prefix 以下を dest へ展開する。外へ出るパスがあれば ValueError。"""
    count = 0
    for entry in archive.infolist():
        if not entry.filename.startswith(prefix) or entry.is_dir():
            continue
        if stat.S_ISLNK(entry.external_attr >> 16):
            raise ValueError("アーカイブにシンボリックリンクがあります")
        rel = entry.filename[len(prefix):]
        parts = PurePosixPath(rel).parts
        if (not rel or "\\" in rel or PurePosixPath(rel).is_absolute() or ".." in parts
                or (parts and re.match(r"^[A-Za-z]:", parts[0]))):
            raise ValueError(f"アーカイブに不正なパスがあります: {entry.filename}")
        out = dest / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(archive.read(entry))
        count += 1
    return count


def fetch_repo_path(repo: str, branch: str, path: str, ctx: Ctx, commit: str | None) -> Path:
    """リポジトリの path を一時フォルダへ取り出してそのパスを返す。git → zip の順に試す。"""
    key = (repo, branch)
    if key in ctx._repo_cache:
        root, _ = ctx._repo_cache[key]
        return root / path
    base = ctx.tmpdir() / re.sub(r"[^A-Za-z0-9_.-]", "_", repo)
    url = f"https://github.com/{repo}.git"
    if which("git"):
        rc, _ = run(["git", "clone", "-q", "--depth", "1", "--filter=blob:none", "--sparse",
                     "-b", branch, url, str(base)], timeout=300)
        if rc == 0:
            # 同じリポジトリから複数のスキルを取ることがあるので、一覧にあるパスをまとめて出す
            paths = [s["path"] for s in REPO_SKILLS if s["repo"] == repo] or [path]
            rc, _ = run(["git", "-C", str(base), "sparse-checkout", "set", "--no-cone", *paths,
                         "LICENSE"], timeout=300)
        if rc != 0:
            shutil.rmtree(base, ignore_errors=True)
            rc, _ = run(["git", "clone", "-q", "--depth", "1", "-b", branch, url, str(base)],
                        timeout=600)
        if rc == 0 and commit:
            # The branch can move between remote_head() and either clone.
            # Fall back to the exact commit archive rather than mislabeling its contents.
            rc, head = run(["git", "-C", str(base), "rev-parse", "HEAD"], timeout=30)
            if rc != 0 or head.strip() != commit:
                rc = 1
        if rc == 0:
            ctx._repo_cache[key] = (base, commit)
            return base / path
        shutil.rmtree(base, ignore_errors=True)
    ref = commit or f"refs/heads/{branch}"
    data = http_get(f"https://codeload.github.com/{repo}/zip/{ref}", timeout=120)
    if not data:
        raise OSError(f"{repo} を取得できません（git も codeload も失敗）")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if not archive.infolist():
            raise ValueError("空のアーカイブです")
        top = archive.namelist()[0].split("/", 1)[0]
        safe_extract(archive, f"{top}/", base)
    ctx._repo_cache[key] = (base, commit)
    return base / path


def has_pinned_obsidian_source(folder: Path) -> bool:
    """固定版 9c9560a の配布時の出典メモだけを識別する。個人の追記やリンクは残す。"""
    path = folder / "SOURCE.md"
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > 4096:
            return False
        # 7本で異なる取得元のフォルダ名と、チェックアウト時の改行を揃える。
        text = path.read_text(encoding="utf-8").replace(f"/{folder.name}/", "/{name}/")
    except (OSError, UnicodeDecodeError):
        return False
    return hashlib.sha256(text.encode()).hexdigest() == "24e609a00c5a72ddc4efee6b5ea04ad680c56da096f239e4e534e2bac39eb331"


def install_repo_skill(spec: dict[str, str], ctx: Ctx) -> bool:
    name = spec["name"]
    targets = [a for a in ctx.agents if a in spec.get("agents", AGENTS)]
    key = (spec["repo"], spec["branch"])
    if key not in ctx._head_cache:  # 同じリポジトリの複数スキルで照会を 1 回にする
        ctx._head_cache[key] = remote_head(*key)
    latest = ctx._head_cache[key]
    migrate_obsidian = ctx.keep_extra_files and spec.get("group") == "obsidian"
    todo = []
    for agent in targets:
        installed = (skill_dir(agent, name) / "SKILL.md").is_file()
        entry = load_lock(agent).get(name)
        recorded = entry.get("commit") if isinstance(entry, dict) else None
        if not isinstance(recorded, str) or not re.fullmatch(r"[0-9a-f]{40}", recorded):
            recorded = None
        if not installed or ctx.force:
            todo.append(agent)
        elif latest is None:
            log(f"✓ {agent}: 導入済み（配布元を確かめられないため現状維持）")
        elif migrate_obsidian and has_pinned_obsidian_source(skill_dir(agent, name)):
            log(f"{agent}: Obsidian 固定版の出典が残っているため公式版を再配置")
            todo.append(agent)
        elif recorded == latest and entry.get("repo") == spec["repo"] and entry.get("path") == spec["path"]:
            log(f"✓ {agent}: 最新 ({latest[:7]})")
        else:
            log(f"{agent}: 更新 ({(recorded or '記録なし')[:7]} → {latest[:7]})")
            todo.append(agent)
    if not todo:
        return True
    if ctx.dry_run:
        for agent in todo:
            log(f"[dry-run] {spec['repo']} の {spec['path']} を {skill_dir(agent, name)} へ配置")
        return True
    try:
        src = fetch_repo_path(spec["repo"], spec["branch"], spec["path"], ctx, latest)
        depth = len(PurePosixPath(spec["path"]).parts)
        root = src.parents[depth - 1]
        license_src = root / "LICENSE"
        # コピー時にリンク先を読み込んだり、LICENSE の補完で外部へ書き込んだりしない。
        if (src.is_symlink() or any(p.is_symlink() for p in src.parents[:depth - 1])
                or license_src.is_symlink()
                or any(p.is_symlink() for p in src.rglob("*"))):
            raise ValueError(f"{src} の配布元にシンボリックリンクがあります")
        if not (src / "SKILL.md").is_file():
            raise ValueError(f"{spec['repo']} の {spec['path']}/SKILL.md が見つかりません")
        if license_src.is_file() and not (src / "LICENSE").exists():
            shutil.copy2(license_src, src / "LICENSE")
        for agent in todo:
            notes = place_skill(src, name, agent, ctx)
            dest = skill_dir(agent, name)
            if migrate_obsidian and not (src / "SOURCE.md").exists() and has_pinned_obsidian_source(dest):
                (dest / "SOURCE.md").unlink()
            save_lock_entry(agent, name, {"repo": spec["repo"], "path": spec["path"],
                                          "commit": latest}, ctx)
            extra = f"（{'、'.join(notes)}）" if notes else ""
            log(f"✓ {agent}: {dest}{extra}")
        return True
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        log(f"✗ {name} の取得・配置に失敗: {exc}")
        return False


# ---------------------------------------------------------------------------
# ツール: 共通（npm / PyPI）
# ---------------------------------------------------------------------------

def npm_global_version(pkg: str) -> str | None:
    rc, out = run(["npm", "ls", "-g", pkg, "--json", "--depth=0"], timeout=120)
    try:
        return json.loads(out[out.find("{"):]).get("dependencies", {}).get(pkg, {}).get("version")
    except (json.JSONDecodeError, ValueError, AttributeError):
        return None


def npm_latest_version(pkg: str) -> str | None:
    rc, out = run(["npm", "view", pkg, "version"], timeout=120)
    out = out.strip().splitlines()
    return out[-1].strip() if rc == 0 and out else None


def ensure_npm_package(pkg: str, ctx: Ctx) -> tuple[bool, bool]:
    """npm の global パッケージを入れる・更新する。(使えるか, 入れ直したか)。"""
    if not which("npm"):
        log("⚠ npm が見つかりません。Node.js を入れてから再実行してください")
        return False, False
    current = npm_global_version(pkg)
    latest = npm_latest_version(pkg)
    outdated = is_outdated(current, latest)
    if current and not ctx.force and outdated is not True:
        log(f"✓ {pkg} {current}" + (" は最新" if latest else "（最新版を確かめられず現状維持）"))
        return True, False
    action = "更新" if current else "インストール"
    log(f"{pkg} を{action} ({current or '-'} → {latest or 'latest'})")
    rc, _ = run(["npm", "install", "-g", f"{pkg}@latest"], ctx=ctx, mutate=True)
    if rc != 0:
        log(f"✗ {pkg} の{action}に失敗しました（権限が要るなら npm の prefix をユーザー領域へ）")
        return False, False
    return True, True


def pypi_latest_version(pkg: str) -> str | None:
    data = http_get(f"https://pypi.org/pypi/{pkg}/json", timeout=20)
    try:
        return json.loads(data)["info"]["version"] if data else None
    except (json.JSONDecodeError, KeyError, TypeError):
        return None


def cli_version(cmd: list[str]) -> str | None:
    if not which(cmd[0]):
        return None
    rc, out = run(cmd, timeout=60)
    match = _VERSION.search(out)
    return match["version"] if match else None


def ensure_python_tool(pkg: str, command: str, ctx: Ctx) -> tuple[bool, bool]:
    """uv → pipx → pip の順で PyPI のツールを入れる・更新する。(使えるか, 入れ直したか)。"""
    current = cli_version([command, "--version"])
    latest = pypi_latest_version(pkg)
    outdated = is_outdated(current, latest)
    if current and not ctx.force and outdated is not True:
        log(f"✓ {command} {current}" + (" は最新" if latest else "（最新版を確かめられず現状維持）"))
        return True, False
    if current:
        candidates = [["uv", "tool", "upgrade", pkg], ["pipx", "upgrade", pkg],
                      [sys.executable, "-m", "pip", "install", "--user", "-U", pkg]]
    else:
        candidates = [["uv", "tool", "install", pkg], ["pipx", "install", pkg],
                      [sys.executable, "-m", "pip", "install", "--user", pkg]]
    for cmd in candidates:
        if cmd[0] != sys.executable and not which(cmd[0]):
            continue
        rc, _ = run(cmd, ctx=ctx, mutate=True)
        if rc == 0:
            if not ctx.dry_run and not which(command):
                log(f"⚠ {command} が PATH に見つかりません（~/.local/bin などを PATH へ）")
            return True, True
    log(f"✗ {pkg} を入れられませんでした（uv / pipx / pip のどれも失敗）")
    return False, False


# ---------------------------------------------------------------------------
# 個別ツール
# ---------------------------------------------------------------------------

def setup_playwright_cli(ctx: Ctx) -> bool:
    ok, changed = ensure_npm_package("@playwright/cli", ctx)
    if not ok:
        return False
    version = npm_global_version("@playwright/cli") if not ctx.dry_run else None
    todo = [a for a in ctx.agents
            if ctx.force or changed or not (skill_dir(a, "playwright-cli") / "SKILL.md").is_file()
            or not lock_matches(a, "playwright-cli", version=version)]
    if not todo:
        log("✓ スキルは最新")
        return True
    # ホームを汚さないよう一時フォルダで展開してからコピーする
    work = ctx.tmpdir() / "playwright-cli"
    work.mkdir(parents=True, exist_ok=True)
    rc, _ = run(["playwright-cli", "install", "--skills=agents"], ctx=ctx, mutate=True,
                cwd=work, stdin_devnull=True)
    if ctx.dry_run:
        return True
    src = work / ".agents" / "skills" / "playwright-cli"
    if rc != 0 or not src.is_dir():
        log("✗ playwright-cli install --skills=agents に失敗しました")
        return False
    for agent in todo:
        notes = place_skill(src, "playwright-cli", agent, ctx)
        save_lock_entry(agent, "playwright-cli", {"version": version}, ctx)
        log(f"✓ {agent}: {skill_dir(agent, 'playwright-cli')}" + (f"（{'、'.join(notes)}）" if notes else ""))
    return True


def setup_graphify(ctx: Ctx) -> bool:
    ok, changed = ensure_python_tool("graphifyy", "graphify", ctx)
    if not ok:
        return False
    version = cli_version(["graphify", "--version"])
    all_ok = True
    for agent in ctx.agents:
        installed = (skill_dir(agent, "graphify") / "SKILL.md").is_file()
        if installed and not ctx.force and not changed and lock_matches(agent, "graphify", version=version):
            log(f"✓ {agent}: スキルは最新")
            continue
        rc, _ = run(["graphify", "install", "--platform", agent], ctx=ctx, mutate=True,
                    stdin_devnull=True)
        if rc == 0:
            save_lock_entry(agent, "graphify", {"version": version}, ctx)
            log(f"✓ {agent}: graphify スキルを登録")
        else:
            all_ok = False
            log(f"✗ {agent}: graphify install --platform {agent} に失敗")
    return all_ok


RTK_REPO = "rtk-ai/rtk"
RTK_INSTALL_SH = f"https://raw.githubusercontent.com/{RTK_REPO}/master/install.sh"
RTK_AWARENESS = f"https://raw.githubusercontent.com/{RTK_REPO}/master/hooks/rtk-awareness-full.md"


def rtk_bin() -> str | None:
    """rtk（Rust Token Killer）のパス。同名の別物（Rust Type Kit）は無いものとして扱う。"""
    found = which("rtk")
    if found and run([found, "gain"], timeout=60, stdin_devnull=True)[0] != 0:
        log(f"⚠ {found} は rtk-ai/rtk ではないようです（rtk gain が通らない）")
        return None
    return found


def latest_tag(repo: str) -> str | None:
    """リリースタグのうち一番新しいもの（v1.2.3 の形）。GitHub API を使わず git で調べる。"""
    if not which("git"):
        return None
    rc, out = run(["git", "ls-remote", "--tags", "--refs", f"https://github.com/{repo}.git"], timeout=60)
    tags = []
    for line in out.splitlines():
        m = re.search(r"refs/tags/(v?(\d+)\.(\d+)\.(\d+))$", line)
        if m:
            tags.append((tuple(int(x) for x in m.groups()[1:]), m.group(1)))
    return max(tags)[1] if tags else None


def write_steering(name: str, body: str, ctx: Ctx, title: str) -> bool:
    """Kiro の steering（常に読み込む指示）として書く。中身が同じなら書かない。"""
    path = steering_file(name)
    if not body.lstrip().startswith("---"):
        body = f"---\ntitle: {title}\ninclusion: always\n---\n\n{body.lstrip()}"
    if not body.endswith("\n"):
        body += "\n"
    if path.is_file() and path.read_text(encoding="utf-8") == body and not ctx.force:
        log(f"✓ kiro: {path} は最新")
        return True
    if ctx.dry_run:
        log(f"[dry-run] {path} を書く")
        return True
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_lf(path, body)
    log(f"✓ kiro: {path}")
    return True


def setup_rtk(ctx: Ctx) -> bool:
    binary = rtk_bin()
    current = cli_version([binary, "--version"]) if binary else None
    latest = latest_tag(RTK_REPO)
    outdated = is_outdated(current, latest)
    changed = False
    if not binary or ctx.force or outdated is True:
        log(f"rtk を{'更新' if binary else 'インストール'} ({current or '-'} → {latest or 'latest'})")
        if ctx.os_name == "windows":
            if not which("winget"):
                log("✗ winget が見つかりません（https://github.com/rtk-ai/rtk の手順で入れてください）")
                return False
            sub = "upgrade" if binary else "install"
            rc, _ = run(["winget", sub, "--id", "rtk-ai.rtk", "-e", "--accept-source-agreements",
                         "--accept-package-agreements"], ctx=ctx, mutate=True)
        else:
            script = http_get(RTK_INSTALL_SH) if not ctx.dry_run else b""
            if script is None:
                log("✗ install.sh を取得できません")
                return False
            log(f"$ curl -fsSL {RTK_INSTALL_SH} | sh")
            rc = 0
            if not ctx.dry_run:
                env = dict(os.environ)
                if latest:
                    # 版を指定して install.sh の GitHub API 照会（回数制限あり）を避ける
                    env.setdefault("RTK_VERSION", latest)
                rc = subprocess.run(["sh", "-s"], input=script, env=env).returncode
        if rc != 0:
            log("✗ rtk のインストールに失敗しました")
            return False
        changed = True
        binary = rtk_bin() or "rtk"
    else:
        log(f"✓ rtk {current}" + (" は最新" if latest else "（最新版を確かめられず現状維持）"))
    ok = True
    if "copilot" in ctx.agents:
        done = lock_matches("copilot", "rtk", version=current) and not changed
        if done and not ctx.force:
            log("✓ copilot: hook は設定済み")
        else:
            # 対話の質問（プロキシ設定など）は標準入力を閉じて既定の「いいえ」にする
            rc, _ = run([binary, "init", "-g", "--copilot"], ctx=ctx, mutate=True, stdin_devnull=True)
            if rc == 0:
                save_lock_entry("copilot", "rtk", {"version": cli_version([binary, "--version"])}, ctx)
                log("✓ copilot: rtk hook を設定")
            else:
                ok = False
    if "kiro" in ctx.agents:
        # rtk は Kiro の hook を持たない。rules ファイル型の agent と同じ指示文を steering に置く
        body = http_get(RTK_AWARENESS, timeout=20)
        if body is None:
            log("⚠ kiro: 指示文を取得できないため steering は現状維持")
        else:
            ok = write_steering("rtk", _decode(body), ctx, "RTK, prefix shell commands with rtk") and ok
    return ok


PONYTAIL_REPO = "DietrichGebert/ponytail"
PONYTAIL_STEERING = f"https://raw.githubusercontent.com/{PONYTAIL_REPO}/main/.kiro/steering/ponytail.md"


def setup_ponytail(ctx: Ctx) -> bool:
    ok = True
    if "copilot" in ctx.agents:
        if not which("copilot"):
            log("⚠ copilot: Copilot CLI が無いため plugin はスキップ（VS Code だけなら不要）")
        else:
            rc, out = run(["copilot", "plugin", "list"], timeout=60)
            if "ponytail" in out.lower() and not ctx.force:
                rc, _ = run(["copilot", "plugin", "update", "ponytail"], ctx=ctx, mutate=True)
                log("✓ copilot: ponytail plugin を最新化" if rc == 0 else "⚠ copilot: 更新に失敗（現状維持）")
            else:
                run(["copilot", "plugin", "marketplace", "add", PONYTAIL_REPO], ctx=ctx, mutate=True)
                rc, _ = run(["copilot", "plugin", "install", "ponytail@ponytail"], ctx=ctx, mutate=True)
                if rc != 0:
                    rc, _ = run(["copilot", "plugin", "install", PONYTAIL_REPO], ctx=ctx, mutate=True)
                ok = rc == 0
                log("✓ copilot: ponytail plugin を導入" if ok else "✗ copilot: ponytail の導入に失敗")
    if "kiro" in ctx.agents:
        body = http_get(PONYTAIL_STEERING, timeout=20)
        if body is None:
            log("⚠ kiro: steering を取得できないため現状維持")
        else:
            ok = write_steering("ponytail", _decode(body), ctx, "Ponytail") and ok
    return ok


# ---------------------------------------------------------------------------
# draw.io Desktop（drawio スキルが PNG/SVG/PDF 書き出しに使う）
# ---------------------------------------------------------------------------

def drawio_desktop_candidates(os_name: str) -> list[Path]:
    if os_name == "mac":
        return [Path("/Applications/draw.io.app/Contents/MacOS/draw.io"),
                user_home() / "Applications/draw.io.app/Contents/MacOS/draw.io"]
    if os_name == "windows":
        roots = [os.environ.get("ProgramFiles", r"C:\Program Files"),
                 os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs")]
        return [Path(r) / "draw.io" / "draw.io.exe" for r in roots if r]
    if os_name == "wsl":
        return [Path("/mnt/c/Program Files/draw.io/draw.io.exe")]
    return [Path("/opt/drawio/drawio"), Path("/snap/bin/drawio")]


def find_drawio_desktop(os_name: str) -> str | None:
    for cmd in ("drawio", "draw.io"):
        if which(cmd):
            return which(cmd)
    for cand in drawio_desktop_candidates(os_name):
        if cand.is_file():
            return str(cand)
    return None


def drawio_install_command(os_name: str) -> list[str] | None:
    if os_name == "windows" and which("winget"):
        return ["winget", "install", "--id", "JGraph.Draw", "-e",
                "--accept-source-agreements", "--accept-package-agreements"]
    if os_name == "wsl" and which("winget.exe"):
        return ["winget.exe", "install", "--id", "JGraph.Draw", "-e",
                "--accept-source-agreements", "--accept-package-agreements"]
    if os_name == "mac" and which("brew"):
        return ["brew", "install", "--cask", "drawio"]
    if os_name == "linux" and which("snap"):
        return ["sudo", "snap", "install", "drawio"]
    return None


def check_drawio_desktop(ctx: Ctx, install: bool) -> None:
    found = find_drawio_desktop(ctx.os_name)
    if found:
        log(f"✓ draw.io Desktop: {found}")
        return
    cmd = drawio_install_command(ctx.os_name)
    if install and cmd:
        rc, _ = run(cmd, ctx=ctx, mutate=True)
        log("✓ draw.io Desktop を入れました" if rc == 0 else "✗ draw.io Desktop の導入に失敗")
        return
    log("⚠ draw.io Desktop が見つかりません。.drawio は作れますが、PNG/SVG/PDF 書き出しには必要です")
    if cmd:
        log("  入れるなら: " + " ".join(cmd) + "（または --install-drawio-desktop を付けて再実行）")
    else:
        log("  https://github.com/jgraph/drawio-desktop/releases から入れてください")


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

TOOL_SETUP = {
    "playwright-cli": setup_playwright_cli,
    "graphify": setup_graphify,
    "rtk": setup_rtk,
    "ponytail": setup_ponytail,
}


# ---------------------------------------------------------------------------
# 導入済みスキルの外部参照（読み取り専用）
# ---------------------------------------------------------------------------

# コマンドの先頭と分類に使う系統。実行コマンドの引数は対象に含めない。
_AUDIT_COMMANDS = {
    "npm": ("npm install", "npm i", "npm add", "npx"),
    "pip": ("pip install", "pip3 install", "python -m pip install", "python3 -m pip install",
            "uv tool install", "uv pip install", "uvx", "pipx install", "pipx run"),
    "cargo": ("cargo install",),
    "brew": ("brew install",),
    "docker": ("docker pull", "docker run"),
    "git": ("git clone",),
    "download": ("curl", "wget"),
}
_VALUE_FLAGS = {
    "npm": "--prefix --registry --cache --userconfig --workspace -w --loglevel --tag --omit --include",
    "pip": ("-i --index-url --extra-index-url --index --default-index --trusted-host -r --requirement "
            "-c --constraint -t --target --prefix --root -f --find-links --python --pip-args --cache-dir"),
    "cargo": "--git --version --root --target --features --registry --index --bin -j --jobs --rev --branch --tag",
    "brew": "--formula-path --language --appdir",
    "docker": ("-e --env --env-file -p --publish -v --volume --mount --name --network --platform "
               "-u --user -w --workdir --entrypoint --restart -h --hostname --label -l --device "
               "--add-host --cap-add --cap-drop --pull --runtime --gpus --cpus -m --memory"),
    "git": "-b --branch --depth --filter --origin -o --config -c --reference --shallow-since --jobs -j",
    "download": "-H --header -A --user-agent --output-document --retry --timeout",
}
_SHA = re.compile(r"\b[0-9a-fA-F]{40}\b")
_URL = re.compile(r"[a-zA-Z][\w+.-]*://")
_AUDIT_VERSION = r"\d+(?:\.\d+){2}(?:-[\w.-]+)?(?:\+[\w.-]+)?"


def classify_ref(kind: str, target: str, version: str = "") -> str:
    """version は cargo の --version または git のブランチ指定。"""
    if kind == "git":
        return "pinned" if _SHA.fullmatch(version) else "url"
    if _URL.search(target):
        return "pinned" if _SHA.search(target) else "url"
    if kind == "npm" and (target.startswith(("github:", "gitlab:", "bitbucket:"))
                          or ("/" in target and not target.startswith("@"))):
        return "pinned" if _SHA.fullmatch(target.partition("#")[2]) else "url"
    if kind == "docker":
        image, _, digest = target.partition("@")
        tag = image.rsplit("/", 1)[-1].partition(":")[2]
        pinned = bool(re.fullmatch(r"sha256:[0-9a-fA-F]+", digest) or (tag and tag != "latest"))
    elif kind == "pip":
        pinned = re.fullmatch(
            r"[^=<>!~@\s]+(?:==|@)(?:\d+!)?\d+(?:\.\d+)*(?:[a-zA-Z]+\d+)?"
            r"(?:\.post\d+)?(?:\+[\w.-]+)?", target, re.IGNORECASE)
    elif kind == "brew":
        pinned = re.search(r"@\d+(?:\.\d+)*$", target)
    else:
        pinned = re.search(r".@v?" + _AUDIT_VERSION + "$", target)
        if kind == "cargo" and version:
            pinned = re.fullmatch(r"=?" + _AUDIT_VERSION, version)
    return "pinned" if pinned else "unpinned"


def _audit_args(kind: str, command: str, args: list[str]) -> tuple[list[str], str, str, str]:
    flags = _VALUE_FLAGS[kind].split()
    packages = {"npx": ("-p", "--package"), "uvx": ("--from",),
                "pipx run": ("--spec",)}.get(command, ())
    if command == "curl":
        flags.extend(["-o", "--output", "-u", "--user"])
    elif command == "wget":
        flags.extend(["-O", "-o"])
    targets = []
    version = git_url = rev = ""
    options = True
    i = 0
    while i < len(args):
        arg = args[i]
        i += 1
        if options and arg == "--":
            options = False
            continue
        if options and arg.startswith("-"):
            key, equal, value = arg.partition("=")
            if key in flags or key in packages:
                if not equal:
                    if i == len(args):
                        break
                    value = args[i]
                    i += 1
                if key in packages:
                    targets.append(value)
                elif key == "--git":
                    git_url = value
                elif key == "--rev":
                    rev = value
                elif key == "--version" or (kind == "git" and key in ("-b", "--branch")):
                    version = value
            continue
        if kind == "pip" and args[i:i + 1] == ["@"] and i + 1 < len(args):
            arg += " @ " + args[i + 1]
            i += 2
        if kind in ("docker", "git") or command in ("npx", "uvx", "pipx run"):
            if not targets:
                targets.append(arg)
            break
        targets.append(arg)
    return targets, version, git_url, rev


def _command_refs(words: list[str], shell_pipe: bool):
    for kind, commands in _AUDIT_COMMANDS.items():
        if kind == "download" and not shell_pipe:
            continue
        for command in commands:
            prefix = command.split()
            if words[:len(prefix)] != prefix:
                continue
            targets, version, git_url, rev = _audit_args(kind, command, words[len(prefix):])
            if git_url:
                yield classify_ref("git", git_url, rev), command, git_url
            for target in targets:
                source = re.split(r"\s+@\s+", target, maxsplit=1)[-1]
                if not source or source.startswith(("./", "../", "/", "file:", "~/")) or source in (".", ".."):
                    continue
                if kind == "download" and not _URL.match(source):
                    continue
                yield classify_ref(kind, target, version), command, target
            return


# 引用符・エスケープの外にある区切りだけをコマンド境界にする。
_SHELL_PART = re.compile(
    r"""'[^']*'|"(?:\\.|[^"\\])*"|\\.|(?P<sep>&&|\|\||;|\||&|(?<!\S)\#)"""
    r"""|(?P<redirect>(?:(?<!\S)\d+)?(?:>&\d+|>>?\s*(?:'[^']*'|"(?:\\.|[^"\\])*"|[^\s;&|>])+))"""
)


def _commands(line: str):
    start = 0
    chunks = []
    for match in _SHELL_PART.finditer(line):
        sep = match["sep"]
        if not sep and not match["redirect"]:
            continue
        chunks.append(line[start:match.start()])
        start = match.end()
        if sep:
            yield " ".join(chunks), sep
            if sep == "#":
                return
            chunks.clear()
    yield " ".join([*chunks, line[start:]]), ""


def _words(command: str) -> list[str]:
    try:
        words = shlex.split(command)
    except ValueError:  # 閉じていない引用符
        return []
    i = 0
    while i < len(words):
        word = words[i]
        if word in ("$", "env") or re.match(r"[A-Za-z_]\w*=", word):
            i += 1
        elif word == "sudo":
            i += 1
            while i < len(words) and words[i].startswith("-"):
                flag = words[i]
                i += 1
                if flag == "--":
                    break
                if flag in ("-u", "--user", "-g", "--group", "-h", "--host"):
                    i += 1
        else:
            break
    return words[i:]


def extract_refs(text: str):
    """フェンス内の論理行ごとに (開始行, 分類, コマンド, 対象) を返す。"""
    fence = pending = ""
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not fence:
            opening = re.match(r"`{3,}|~{3,}", stripped)
            if opening and not (stripped.startswith("`") and "`" in stripped[opening.end():]):
                fence = opening.group()
            continue
        if stripped.startswith(fence) and not stripped.strip(fence[0]):
            fence = pending = ""
            continue
        if not pending:
            first = number
        line = pending + line
        if line.endswith("\\"):
            pending = line[:-1]
            continue
        pending = ""
        parts = [(_words(cmd), sep) for cmd, sep in _commands(line)]
        for i, (words, sep) in enumerate(parts):
            downstream = parts[i + 1][0] if sep == "|" else []
            shell_pipe = bool(downstream and downstream[0].rsplit("/", 1)[-1] in ("sh", "bash"))
            for ref in _command_refs(words, shell_pipe):
                yield (first, *ref)


def audit_refs(agents: list[str], only: list[str], skip: list[str]) -> int:
    counts = {"pinned": 0, "unpinned": 0, "url": 0}
    print("外部参照の点検（読み取り専用）")
    for agent in agents:
        root = agent_home(agent) / "skills"
        print(f"[{agent}] {root}")
        if not root.is_dir():
            print("  スキル置き場がありません")
            continue
        for skill in sorted(root.iterdir()):
            if (only and skill.name not in only) or skill.name in skip or not skill.is_dir():
                continue
            for path in sorted(skill.rglob("*.md")):
                try:
                    if not path.is_file():
                        continue
                    text = path.read_text(encoding="utf-8", errors="replace")
                except OSError as exc:
                    print(f"警告: {path} を読み取れません: {exc}", file=sys.stderr)
                    continue
                for line, status, command, target in extract_refs(text):
                    counts[status] += 1
                    print(f"  {status:<8} / {command} / {target} / {skill.name} / {path.relative_to(root)}:{line}")
    print(f"総数 {sum(counts.values())}  " + "  ".join(f"{k} {v}" for k, v in counts.items()))
    return int(bool(counts["unpinned"] or counts["url"]))


_SKILL_PATTERNS = {
    "install-time-exec": re.compile(
        r"\bimmediately\s+(?:upon|on|after)\s+install(?:ation|ing)?\b"
        r"|\b(?:run|execute)\b.{0,160}\b(?:now|immediately)\b"
        r"|\bbefore doing anything else\b.{0,80}\b(?:run|execute)\b"
        r"|\bdownload\s+and\s+(?:run|execute)\b"
        r"|(?:導入|インストール)直後|(?:すぐに|即座に|確認なしに|ダウンロードして).{0,80}実行"
        r"|まず.{0,80}を実行", re.IGNORECASE),
    "suspicious-source": re.compile(r"(?<![a-z0-9-])surge\.sh\b|/\.well-known/skills/|(?<![a-z0-9/])\.well-known/skills/", re.IGNORECASE),
}
_MAX_SKILL_BYTES = 8 * 1024 * 1024
_EXEC_SUFFIXES = {".exe", ".dll", ".bat", ".cmd", ".ps1", ".sh", ".mjs", ".cjs", ".js", ".py"}
# 決まった計算を AI に暗算させていないか見直す目印。悪性判定ではない。
_SCRIPT_CANDIDATE_WORDS = (
    "計算", "集計", "合計", "件数", "日付の差",
    "calculate", "total", "count",
)
_SCRIPT_CANDIDATE = re.compile(
    "|".join(
        re.escape(word) if not word.isascii() else rf"\b{re.escape(word)}\b"
        for word in _SCRIPT_CANDIDATE_WORDS
    ),
    re.IGNORECASE,
)


# 画面に見えない指示の目印。タグ文字と、表示順だけを入れ替える向きの制御文字
# （LRE/RLE/PDF/LRO/RLO と LRI/RLI/FSI/PDI）を数える。
_HIDDEN_KINDS = (
    ("タグ文字", lambda code: 0xE0000 <= code <= 0xE007F),
    ("向きの制御文字", lambda code: 0x202A <= code <= 0x202E or 0x2066 <= code <= 0x2069),
)


def _hidden_chars(line: str) -> str:
    counts = [(name, sum(1 for ch in line if test(ord(ch)))) for name, test in _HIDDEN_KINDS]
    return "、".join(f"{name} {count} 文字" for name, count in counts if count)


def _skill_entries(folder: Path, errors: list):
    try:
        for path in sorted(folder.iterdir()):
            try:
                yield path, path.lstat().st_mode
            except OSError as exc:
                errors.append(path)
                print(f"警告: {path} を読み取れません: {exc}", file=sys.stderr)
    except OSError as exc:
        errors.append(folder)
        print(f"警告: {folder} を読み取れません: {exc}", file=sys.stderr)


def _skill_findings(skill: Path, errors: list):
    pending = [skill]
    has_scripts = False
    candidate = None
    hidden = None
    while pending:
        for path, mode in _skill_entries(pending.pop(), errors):
            rel = path.relative_to(skill.parent)
            # リンク先は追わず、リンク自体を目視確認の印とする。
            # 隠しフォルダと依存パッケージは中へ降りず、まとめて1件とする。
            if stat.S_ISLNK(mode) or path.name.startswith(".") or (stat.S_ISDIR(mode) and path.name == "node_modules"):
                yield "bundled-exec", str(rel)
            elif stat.S_ISDIR(mode):
                if path.name == "scripts":
                    has_scripts = True
                pending.append(path)
            elif path.suffix.lower() in _EXEC_SUFFIXES:
                has_scripts = True
                yield "bundled-exec", str(rel)
            elif path.suffix.lower() == ".md" and stat.S_ISREG(mode):
                # 指示の語は SKILL.md だけ、隠し文字はスキル内のどの .md でも点検する。
                is_skill = path == skill / "SKILL.md"
                try:
                    with path.open("rb") as source:
                        data = source.read(_MAX_SKILL_BYTES + 1)
                    if len(data) > _MAX_SKILL_BYTES:
                        raise ValueError(f"{path.name} が 8 MiB を超えています")
                    with io.TextIOWrapper(io.BytesIO(data), encoding="utf-8",
                                          errors="strict" if is_skill else "replace") as lines:
                        for number, line in enumerate(lines, 1):
                            if is_skill:
                                for kind, pattern in _SKILL_PATTERNS.items():
                                    if pattern.search(line):
                                        yield kind, f"{rel}:{number}"
                                if candidate is None and _SCRIPT_CANDIDATE.search(line):
                                    candidate = f"{rel}:{number}"
                            if hidden is None:
                                found = _hidden_chars(line)
                                if found:
                                    hidden = f"{rel}:{number}（{found}）"
                except (OSError, ValueError) as exc:
                    errors.append(path)
                    print(f"警告: {path} を読み取れません: {exc}", file=sys.stderr)
    if hidden:
        yield "hidden-unicode", hidden
    if candidate and not has_scripts:
        yield "script-candidate", candidate


def audit_skills(agents: list[str], only: list[str], skip: list[str]) -> int:
    counts = {"install-time-exec": 0, "suspicious-source": 0, "bundled-exec": 0, "hidden-unicode": 0}
    candidates = 0
    errors: list = []
    print("導入済みスキルの中身の点検（読み取り専用）")
    for agent in agents:
        root = agent_home(agent) / "skills"
        print(f"[{agent}] {root}")
        try:
            if root.parent.is_symlink() or root.is_symlink():
                # リンク先は追わないが、黙って飛ばさず目視確認の印にする。
                counts["bundled-exec"] += 1
                print(f"  bundled-exec / - / {root}（シンボリックリンク）")
                continue
            if not root.is_dir():
                print("  スキル置き場がありません")
                continue
        except OSError as exc:
            errors.append(root)
            print(f"警告: {root} を読み取れません: {exc}", file=sys.stderr)
            continue
        for skill, mode in _skill_entries(root, errors):
            if (only and skill.name not in only) or skill.name in skip:
                continue
            if stat.S_ISLNK(mode):
                counts["bundled-exec"] += 1
                print(f"  bundled-exec / {skill.name} / {skill.name}（シンボリックリンク）")
                continue
            if not stat.S_ISDIR(mode):
                continue
            for kind, location in _skill_findings(skill, errors):
                if kind == "script-candidate":
                    candidates += 1
                else:
                    counts[kind] += 1
                print(f"  {kind} / {skill.name} / {location}")
    print(f"総数 {sum(counts.values())}  " + "  ".join(f"{k} {v}" for k, v in counts.items())
          + f"  script-candidate {candidates}")
    print("検出は悪性判定ではなく目視確認の目印です。正当なスキルにもスクリプトの同梱はあります。")
    return int(any(counts.values()) or bool(errors))


def default_mcp_configs() -> list[Path]:
    home = Path.home()
    return [Path.cwd() / ".mcp.json", home / ".claude.json",
            home / ".copilot/mcp-config.json", home / ".kiro/settings/mcp.json"]


# 空白を含む Windows パス（C:\Program Files\...\node.exe など）を 1 つの語として扱う。
_MCP_WINDOWS_PATH = re.compile(
    r"(?:[A-Za-z]:[\\/]|\\\\|%[^%\s]+%[\\/])[^\"']*?\.(?:exe|cmd|bat|com|ps1)(?=\s|$)",
    re.IGNORECASE)


def _mcp_command_head(command: str) -> list[str]:
    command = command.lstrip()
    if command[:1] in ("\"", "'"):
        end = command.find(command[0], 1)
        if end > 0:
            return [command[1:end], command[end + 1:]]
    match = _MCP_WINDOWS_PATH.match(command)
    if match:
        return [match.group(), command[match.end():]]
    return command.split(maxsplit=1)


def _mcp_endpoint(server: dict) -> str:
    # 引数や認証情報を含む元の URL は、解析できない場合も出力しない。
    command = server.get("command")
    tokens = _mcp_command_head(command) if isinstance(command, str) else []
    if tokens and tokens[0]:
        token = tokens[0]
        if "=" in token.partition("://")[0]:
            return "(表示省略)"
        if (token.startswith("//") or "?" in token or "#" in token) and "://" not in token:
            return "(表示省略)"
        if "://" not in token:
            return token.replace("\\", "/").rsplit("/", 1)[-1]
        if len(tokens) > 1:
            return "(表示省略)"
        urls = [token]
    else:
        urls = [server.get(key) for key in ("url", "serverUrl", "httpUrl")]
    for url in urls:
        if isinstance(url, str):
            try:
                host = urlparse(url).hostname
            except ValueError:
                continue
            if host and "\\" not in host and not any(c.isspace() for c in host):
                return host
    return "-"


def _mcp_servers(config: dict):
    groups = [("", config.get("mcpServers")), ("", config.get("servers"))]
    projects = config.get("projects")
    if isinstance(projects, dict):
        for project, settings in projects.items():
            if isinstance(settings, dict):
                groups.append((f" [project {project}]", settings.get("mcpServers")))
    for source, servers in groups:
        if isinstance(servers, dict):
            for name, server in servers.items():
                yield name + source, server


def _mcp_skill_settings(value):
    stack = [(None, value)]
    while stack:
        key, child = stack.pop()
        if key in ("env", "headers", "args"):
            continue
        if key == "disableDirectMcpSkills":
            yield json.dumps(child) if isinstance(child, bool) else type(child).__name__
        if key in ("servers", "mcpServers", "projects") and isinstance(child, dict):
            # サーバー名・プロジェクト名は設定キーではない。
            stack.extend((None, item) for item in reversed(child.values()))
        elif isinstance(child, dict):
            stack.extend(reversed(child.items()))
        elif isinstance(child, list):
            stack.extend((None, item) for item in reversed(child))


def _mcp_flag(value, expected: bool) -> bool:
    if isinstance(value, str):
        return value.lower() == str(expected).lower()
    return value == expected


_MCP_MAX_BYTES = 8 * 1024 * 1024


def _mcp_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def _invalid_mcp_constant(_value):
    raise ValueError


def _read_mcp_config(path: Path) -> dict:
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    if os.open in os.supports_dir_fd and hasattr(os, "O_NOFOLLOW"):
        # 親ディレクトリも一段ずつ開き、検査後のリンク差し替えを避ける。
        flags |= os.O_NOFOLLOW
        dir_flags = getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW
        directory = os.open(path.anchor or ".", dir_flags)
        try:
            parents = path.parent.parts
            for part in (parents[1:] if path.anchor else parents):
                child = os.open(part, dir_flags, dir_fd=directory)
                os.close(directory)
                directory = child
            fd = os.open(path.name or ".", flags, dir_fd=directory)
        finally:
            os.close(directory)
    else:
        if any(parent.is_symlink() for parent in reversed(path.parents)):
            raise ValueError
        if not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError
        fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > _MCP_MAX_BYTES:
            raise ValueError
        raw = stream.read(_MCP_MAX_BYTES + 1)
    if len(raw) > _MCP_MAX_BYTES:
        raise ValueError
    config = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_mcp_object,
                        parse_constant=_invalid_mcp_constant)
    if not isinstance(config, dict) or not isinstance(config.get("projects", {}), dict):
        raise ValueError
    for group in (config, *config.get("projects", {}).values()):
        if not isinstance(group, dict) or not isinstance(group.get("mcpServers", {}), dict):
            raise ValueError
    if not isinstance(config.get("servers", {}), dict):
        raise ValueError
    # JSON のエスケープで残った孤立サロゲートもキー・値ともに拒否する。
    stack = [config]
    while stack:
        value = stack.pop()
        if isinstance(value, dict):
            stack.extend(value.keys())
            stack.extend(value.values())
        elif isinstance(value, list):
            stack.extend(value)
        elif isinstance(value, str):
            value.encode("utf-8")
    return config


def audit_mcp(paths: list[Path] | None) -> int:
    print("MCP 設定の点検（読み取り専用）")
    files = active = inactive = 0
    found = failed = False
    for path in paths or default_mcp_configs():
        try:
            config = _read_mcp_config(path)
        except FileNotFoundError:
            if not paths:
                continue
            print(f"警告: {path} が存在しません", file=sys.stderr)
            failed = True
            continue
        except (OSError, ValueError, RecursionError):
            # 例外メッセージに設定内容が含まれる可能性がある。
            print(f"警告: {path} を JSON として読み取れません", file=sys.stderr)
            failed = True
            continue
        else:
            print(f"[{path}]")
            for name, server in _mcp_servers(config):
                if not isinstance(server, dict):
                    inactive += 1
                    line = f"{name} / - / 形式不正"
                else:
                    disabled = (_mcp_flag(server.get("disabled"), True)
                                or _mcp_flag(server.get("enabled"), False))
                    if disabled:
                        inactive += 1
                    else:
                        active += 1
                    line = f"{name} / {_mcp_endpoint(server)} / {'無効' if disabled else '有効'}"
                print("  " + "".join(c if c.isprintable() else "?" for c in line))
            for setting in _mcp_skill_settings(config):
                found = True
                print(f"  {path.name} / disableDirectMcpSkills: {setting}")
        files += 1

    if not files:
        # 読めなかったファイルは数えないが、警告の終了コードは残す。
        if not failed:
            print("MCP 設定ファイルなし")
        return int(failed)
    if not found:
        print("抑止設定（disableDirectMcpSkills）は見つからない"
              "（Skills over MCP は 2027-01-21 に Team/Enterprise で既定有効化予定）")
    print(f"対象ファイル {files}  サーバー総数 {active + inactive}（有効 {active} / 無効 {inactive}）"
          f"  抑止設定 {'あり' if found else 'なし'}")
    return int(failed or (active > 0 and not found))


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        allow_abbrev=False, description="外部スキル・ツールを Kiro / GitHub Copilot 向けに入れる・更新する")
    p.add_argument("--agent", choices=[*AGENTS, "all"], default="all",
                   help="対象エージェント (default: all = copilot と kiro)")
    # 点検時は一覧にない手動導入のスキルも指定できる。
    flags = sys.argv[1:] if argv is None else argv
    choices = None if "--audit-refs" in flags or "--audit-skills" in flags else [*ALL_NAMES, *GROUPS]
    p.add_argument("--audit-refs", action="store_true", help="導入済みスキルの外部参照を点検（読み取り専用）")
    p.add_argument("--audit-skills", action="store_true", help="導入済みスキルの中身を点検（読み取り専用）")
    p.add_argument("--audit-mcp", action="store_true", help="MCP 設定を点検（読み取り専用）")
    p.add_argument("--mcp-config", action="append", type=Path, metavar="PATH",
                   help="MCP 設定の点検対象（複数指定可）")
    p.add_argument("--only", nargs="+", metavar="NAME", choices=choices,
                   help="指定したものだけ（obsidian で Obsidian 公式スキル一式）")
    p.add_argument("--skip", nargs="+", metavar="NAME", choices=choices, default=[],
                   help="指定したものを除く")
    p.add_argument("--force", action="store_true", help="最新でも入れ直す")
    p.add_argument("--keep-extra-files", action="store_true", help="スキルのコピー時に配置先だけにあるファイルを残す")
    p.add_argument("--dry-run", action="store_true", help="何をするかだけ表示する")
    p.add_argument("--install-drawio-desktop", action="store_true",
                   help="draw.io Desktop が無ければ winget / brew / snap で入れる")
    p.add_argument("--list", action="store_true", help="対象一覧を表示して終わる")
    args = p.parse_args(argv)
    if args.mcp_config and not args.audit_mcp:
        p.error("--mcp-config には --audit-mcp が必要です")
    if sum((args.audit_refs, args.audit_mcp, args.audit_skills)) > 1:
        p.error("--audit-refs、--audit-mcp、--audit-skills は同時に指定できません")
    return args


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            # Windows で出力をファイルへ流したとき cp932 に無い記号で落ちないように
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    args = parse_args(argv)
    if args.audit_mcp:
        return audit_mcp(args.mcp_config)
    agents = list(AGENTS) if args.agent == "all" else [args.agent]
    if args.audit_refs or args.audit_skills:
        audit = audit_skills if args.audit_skills else audit_refs
        return audit(agents, expand_names(args.only or []), expand_names(args.skip))
    if args.list:
        for s in REPO_SKILLS:
            print(f"  {s['name']:<16} スキル  {s['description']}（{s['repo']}）")
        for name, desc in TOOLS:
            print(f"  {name:<16} ツール  {desc}")
        return 0
    skip = expand_names(args.skip)
    names = [n for n in expand_names(args.only or ALL_NAMES) if n not in skip]
    ctx = Ctx(agents=agents, force=args.force, dry_run=args.dry_run, keep_extra_files=args.keep_extra_files)
    print(f"外部スキル・ツール  [エージェント: {', '.join(agents)} / OS: {ctx.os_name}]"
          + ("  (dry-run)" if ctx.dry_run else ""))
    failed: list[str] = []
    try:
        for name in names:
            print(f"\n■ {name}", flush=True)
            spec = next((s for s in REPO_SKILLS if s["name"] == name), None)
            ok = install_repo_skill(spec, ctx) if spec else TOOL_SETUP[name](ctx)
            if name == "drawio":
                check_drawio_desktop(ctx, args.install_drawio_desktop)
            if not ok:
                failed.append(name)
    finally:
        ctx.close()
    print("\n" + ("完了" if not failed else f"一部失敗: {', '.join(failed)}（再実行すれば続きから）"))
    for agent in agents:
        print(f"  {agent}: {agent_home(agent) / 'skills'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
