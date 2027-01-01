#!/usr/bin/env python3
"""Obsidian ボルトを知識 wiki として使うためのコマンド（obsidian-use）。

設計: docs/designs/obsidian-wiki-design.md

  python vault.py config                         設定（ボルトの場所）を表示する
  python vault.py init --vault PATH [--wiki-dir llm-wiki] [--vault-name NAME]
                                                 wiki の骨組みを作り、設定を書く
  python vault.py search "語" [--scope knowledge|project|env] [--limit 10] [--json]
                                                 Obsidian の検索で探す（Obsidian が動いていなければ素の文字列一致）
  python vault.py note --scope knowledge --title "題" --body-file F [--type concept] [--aliases a,b] ...
                                                 ノートを作る・追記する（ingest / save）
  python vault.py memo --scope project|env|knowledge --kind bug|tip|fact|decision --name slug \
                       --title "題" --detail "1 行" [--reason "1 行"] [--keywords a,b] [--session SID]
                                                 フックの指示（OBSIDIAN NOTE）で 1 件のメモを残す。同じ名前なら「起きた回」を足す
  python vault.py notes --scope project|env [--limit 5]
                                                 このプロジェクト・この環境のメモの一覧（新しい順）
  python vault.py list [--kind KIND]             wiki のノートをファイルから一覧する
  python vault.py migrate-kind [--dry-run]       配置から kind を追加する
  python vault.py ingested "URL か ファイル"     そのソースを sources に持つノート（取り込み済みか）
  python vault.py links "題"                     出ていくリンク・入ってくるリンク・リンクしていない言及
  python vault.py log "やったこと"               操作ログ（meta/log.md）に 1 行足す
  python vault.py lint                           プロパティ・リンク切れ・孤立・名前の重なりを出す

検索・タグ・一覧は Obsidian（公式 CLI と Bases）に任せ、このスクリプトは索引もスコアも持たない。
リンク（[[…]]）だけは、Obsidian が閉じていても点検とつなぎ込みができるよう、その場でファイルを読んで数える。
書き込みはファイルに直接行う（Obsidian が閉じていても書ける）。
標準ライブラリだけで動く。
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import knowledge_store

SKILL_NAME = "obsidian-use"
REGISTRY = "skill-registry.json"
AGENT_DIRS = (".claude", ".copilot", ".kiro", ".codex")
DEFAULT_WIKI_DIR = "llm-wiki"
SCOPES = {"knowledge": "knowledge", "project": "projects", "env": "envs"}
NOTE_KINDS = ("persona", "memory", "atom", "topic", "memo", "shared")
KNOWLEDGE_TYPES = ("concept", "term", "person", "organization", "product", "topic")
MEMO_KINDS = {  # 種別 → (reason の見出し, detail の見出し)
    "bug": ("原因", "回避"),
    "tip": ("理由", "やること"),
    "fact": ("根拠", "内容"),
    "decision": ("理由", "決めたこと"),
}
TITLE_MAX, LINE_MAX = 60, 200
CLI_TIMEOUT = 8

# 書いてはいけないもの（見つけたら書かない）。プロジェクト名・パス・ホスト名は書いてよい
SECRET_PATTERNS = [
    re.compile(r"glpat-[0-9A-Za-z_\-]{20,}"),
    re.compile(r"gh[pousr]_[0-9A-Za-z]{30,}"),
    re.compile(r"github_pat_[0-9A-Za-z_]{30,}"),
    re.compile(r"sk-[A-Za-z0-9_\-]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"xox[baprs]-[0-9A-Za-z-]{10,}"),
    re.compile(r"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----"),
    re.compile(r"eyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+"),
    re.compile(r"(?i)\b(?:password|passwd|secret|api[_-]?key|token)\b\s*[:=]\s*\S+"),
]


# --- 設定 ----------------------------------------------------------------------

def agent_home() -> Path:
    """scripts/ → obsidian-use/ → skills/ → エージェントの置き場所。無ければ標準の場所を探す。"""
    env = os.environ.get("OBSIDIAN_USE_AGENT_HOME")
    if env:
        return Path(os.path.expanduser(env))
    candidate = Path(__file__).resolve().parent.parent.parent.parent
    kiro_home = os.environ.get("KIRO_HOME")
    if candidate.name in AGENT_DIRS or (kiro_home and candidate == Path(kiro_home).expanduser().resolve()):
        return candidate
    home = Path.home()
    for d in AGENT_DIRS:
        if (home / d / REGISTRY).is_file():
            return home / d
    return home / ".claude"


def state_home() -> Path:
    """フックの控えを置く場所。"""
    env = os.environ.get("OBSIDIAN_USE_HOME")
    return Path(os.path.expanduser(env)) if env else agent_home() / ".obsidian-use"


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def load_config() -> dict:
    """保存済みの設定を読み、Vault があればパスと既定値を解決する。"""
    cfg = _read_json(agent_home() / REGISTRY, {}).get("skill_configs", {}).get(SKILL_NAME) or {}
    if not cfg.get("vault"):
        return cfg
    vault = Path(os.path.expanduser(cfg["vault"]))
    return {**cfg, "vault": vault, "vault_name": cfg.get("vault_name") or vault.name,
            "wiki_dir": cfg.get("wiki_dir") or DEFAULT_WIKI_DIR}


def save_config(vault: str, vault_name: str, wiki_dir: str) -> Path:
    path = agent_home() / REGISTRY
    reg = _read_json(path, {})
    reg.setdefault("skill_configs", {})[SKILL_NAME] = {"vault": vault, "vault_name": vault_name, "wiki_dir": wiki_dir}
    _write_json(path, reg)
    return path


def config_or_exit() -> dict:
    cfg = load_config()
    if not cfg.get("vault"):
        print("[ERROR] ボルトが未設定です。python vault.py init --vault <ボルトのフォルダ> を実行してください",
              file=sys.stderr)
        sys.exit(1)
    return cfg


def wiki_root(cfg: dict) -> Path:
    return cfg.get("wiki_root") or cfg["vault"] / cfg["wiki_dir"]


# --- このプロジェクト・この環境 --------------------------------------------------------

def _safe(name: str, limit: int = 60) -> str:
    name = re.sub(r'[\\/:*?"<>|#^\[\]\x00-\x1f]', "-", str(name)).strip(" .-")
    return re.sub(r"-{2,}", "-", name)[:limit] or "unknown"


def project_name(cwd: str = "") -> str:
    """git の origin のリポジトリ名。無ければ作業フォルダの名前。"""
    cwd = cwd or os.getcwd()
    p = Path(cwd)
    for d in (p, *p.parents):
        cfg = d / ".git" / "config"
        if cfg.is_file():
            try:
                text = cfg.read_text(encoding="utf-8", errors="replace")
            except OSError:
                break
            m = re.search(r'\[remote "origin"\][^\[]*?url\s*=\s*\S*?([^/:\s]+?)(?:\.git)?\s*$', text, re.M | re.S)
            return _safe(m.group(1) if m else d.name)
        if (d / ".git").is_file():   # worktree・サブモジュール
            return _safe(d.name)
    return _safe(p.name)


def env_name() -> str:
    """ホスト名と OS（WSL は WSL と書く）。"""
    os_name = platform.system() or "unknown"
    if os_name == "Linux" and "microsoft" in platform.release().lower():
        os_name = "WSL"
    elif os_name == "Darwin":
        os_name = "macOS"
    host = socket.gethostname().split(".")[0] or "host"
    return _safe(f"{host}-{os_name}".lower())


def scope_dir(cfg: dict, scope: str, cwd: str = "") -> Path:
    base = wiki_root(cfg) / SCOPES[scope]
    if scope == "project":
        return base / project_name(cwd)
    if scope == "env":
        return base / env_name()
    return base


def rel(cfg: dict, path: Path) -> str:
    try:
        return path.relative_to(cfg["vault"]).as_posix()
    except ValueError:
        return path.as_posix()


# --- Obsidian CLI -------------------------------------------------------------

def _cli_env() -> dict:
    return {**os.environ, "NO_COLOR": "1"}


def find_cli() -> str | None:
    """公式 CLI の場所。PATH に無くても（登録後に起動し直していない・PATH を絞って呼ばれた）、既定の置き場から探す。"""
    exe = os.environ.get("OBSIDIAN_CLI") or shutil.which("obsidian")
    if not exe:
        if os.name == "nt":
            places = [Path(os.environ[key], *parts, "Obsidian", "Obsidian.com")
                      for key, parts in (("LOCALAPPDATA", ("Programs",)), ("LOCALAPPDATA", ()), ("PROGRAMFILES", ()))
                      if os.environ.get(key)]
        elif sys.platform == "darwin":
            places = [Path("/usr/local/bin/obsidian"), Path("/Applications/Obsidian.app/Contents/MacOS/obsidian-cli")]
        else:
            places = [Path.home() / ".local/bin/obsidian"]
        exe = next((str(path) for path in places if path.is_file()), None)
    if exe and exe.lower().endswith(".exe"):   # Obsidian.exe は結果を出力しない。隣の Obsidian.com が端末用
        console = Path(exe).with_suffix(".com")
        exe = str(console) if console.is_file() else exe
    return exe


def obsidian(cfg: dict, *args: str, timeout: int = CLI_TIMEOUT) -> tuple[int, str]:
    """公式の obsidian CLI を、設定のボルトに向けて呼ぶ。使えなければ (127, 理由)。"""
    exe = find_cli()
    if not exe:
        return 127, "obsidian コマンドが見つかりません"
    cmd = [exe, f"vault={cfg['vault_name']}", *args]
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout, cwd=str(cfg["vault"]), env=_cli_env())
    except (OSError, subprocess.SubprocessError) as e:
        return 127, str(e)
    out = p.stdout.decode("utf-8", "replace").strip()
    err = p.stderr.decode("utf-8", "replace").strip()
    # CLI は Obsidian が閉じていても 0 で終わり、本文にエラーを書くことがある
    if p.returncode != 0 or re.match(r"(?i)^(error|unable to connect|obsidian is not running|the cli is unable to)", out):
        return p.returncode or 1, (err or out)[:300]
    return 0, out


def _paths_from_cli(out: str) -> list[str]:
    """search の出力（JSON か 1 行 1 パス）からパスを取り出す。"""
    try:
        data = json.loads(out)
    except ValueError:
        data = None
    paths: list[str] = []
    if isinstance(data, list):
        for it in data:
            p = it if isinstance(it, str) else (it.get("path") or it.get("file")) if isinstance(it, dict) else None
            if p:
                paths.append(str(p))
    else:
        for line in out.splitlines():
            line = line.strip().lstrip("-* ").strip()
            m = re.match(r"(.+?\.md)\b", line)
            if m:
                paths.append(m.group(1))
    seen, uniq = set(), []
    for p in paths:
        if p not in seen:
            seen.add(p)
            uniq.append(p)
    return uniq


def _fallback_search(cfg: dict, root: Path, query: str, limit: int) -> list[str]:
    """Obsidian が使えないときだけの、素の文字列一致（語がすべて含まれるノート。順位は付けない）。
    Obsidian の検索と同じく、大文字の OR で区切った組はどれかが当たればよい。"""
    groups = [[w.lower() for w in part.split()] for part in re.split(r"\sOR\s", query)]
    hits = []
    for p in sorted(root.rglob("*.md")):
        if any(part.startswith(".") for part in p.relative_to(cfg["vault"]).parts):
            continue
        try:
            text = (p.stem + "\n" + p.read_text(encoding="utf-8", errors="replace")).lower()
        except OSError:
            continue
        if any(words and all(w in text for w in words) for words in groups):
            hits.append(rel(cfg, p))
        if len(hits) >= limit:
            break
    return hits


def search(cfg: dict, query: str, scope: str = "", limit: int = 10) -> dict:
    root = scope_dir(cfg, scope) if scope else wiki_root(cfg)
    folder = rel(cfg, root)
    # Wiki がボルト直下なら folder は "."。フォルダで絞らず、ボルト全体を検索する
    whole_vault = folder == "."
    in_folder = [] if whole_vault else [f"path={folder}"]
    code, out = obsidian(cfg, "search", f"query={query}", *in_folder, f"limit={limit}", "format=json")
    if code not in (0, 127):
        # 古い CLI は path= / format= を受けないことがある。素の search にして、フォルダで絞る
        code, out = obsidian(cfg, "search", f"query={query}", f"limit={max(limit * 5, 50)}")
    if code == 0 and not _paths_from_cli(out) and not re.match(r"\[\s*\]|no (matches|results)", out, re.I):
        # 起動直後や大きなボルトでは、検索できていないのに空の応答が正常終了で返ることがある。0 件とは扱わない
        code, out = 1, out[:300] or "検索の応答が空です"
    if code == 0:
        paths = [p for p in _paths_from_cli(out) if whole_vault or p == folder or p.startswith(folder + "/")]
        return {"via": "obsidian", "query": query, "folder": folder, "paths": paths[:limit]}
    return {"via": "fallback", "reason": out, "query": query, "folder": folder,
            "paths": _fallback_search(cfg, root, query, limit) if root.is_dir() else []}


# --- ノートの読み書き ------------------------------------------------------------

def today() -> str:
    return time.strftime("%Y-%m-%d")


def _yaml_scalar(v) -> str:
    s = str(v)
    if s == "" or re.search(r'[\n:#\[\]{},&*!|>\'"%@`]|^\s|\s$|^[-?]', s):
        return json.dumps(s, ensure_ascii=False)
    return s


def _yaml_list(items) -> str:
    return "[" + ", ".join(_yaml_scalar(i) for i in items) + "]"


_KEY = re.compile(r"""^([A-Za-z_][\w-]*|"[A-Za-z_][\w-]*"|'[A-Za-z_][\w-]*'):[ \t]*(.*)$""")
_FLOW_OPEN = re.compile(r"\[(?!.*\][ \t]*(?:#.*)?$)")   # 同じ行で閉じていない [


def _read_raw(path: Path) -> tuple[str, str, str]:
    """(改行を \\n にそろえ BOM を除いた全文, 元の改行, 文字コード)。書き戻すときに元の改行を保つ。"""
    raw = path.read_bytes()
    encoding = "utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else "utf-8"
    text = raw.decode(encoding)
    return text.replace("\r\n", "\n"), "\r\n" if "\r\n" in text else "\n", encoding


def _write_raw(path: Path, text: str, newline: str, encoding: str) -> None:
    path.write_bytes(text.replace("\n", newline).encode(encoding))


def _property_span(fields: list[str], key: str) -> tuple[int, int] | None:
    """プロパティ key の行の範囲（続きの行を含み、後ろの空行と行頭のコメントは含まない）。"""
    start = next((i for i in reversed(range(len(fields)))
                  if (m := _KEY.match(fields[i])) and _unquote(m[1]) == key), None)
    if start is None:
        return None
    value = _without_yaml_comment(_KEY.match(fields[start])[2]).strip()
    block = knowledge_store.BLOCK.fullmatch(value)
    open_quote = value.startswith(('"', "'")) and not knowledge_store.QUOTED.match(value)
    end = pos = start + 1
    while pos < len(fields):
        line = fields[pos]
        pos += 1
        if not (block or open_quote) and line.lstrip().startswith("#"):
            continue
        if line[:1].isspace() and line.strip() or re.match(r"-(\s|$)|\]", line):
            end = pos
        elif line.strip() and not line.startswith("#"):
            break
    return start, end


def update_frontmatter(text: str, values: dict, additions: dict) -> str:
    """変えるプロパティの行だけを書き換える。ほかの行は、読めない書き方でも元のまま残す。

    values は置き換える値、additions はリストに足す項目。
    """
    end = text.find("\n---", 3) if text.startswith("---") else -1
    if end < 0:
        added = {key: items for key, items in additions.items() if items}
        return frontmatter({**values, **added}) + "\n" + text.lstrip("\n")
    meta, _ = parse_frontmatter(text)
    opening, _, header = text[:end].partition("\n")
    fields = header.split("\n") if header else []

    def replace(key: str, value) -> None:
        line = f"{key}: {_yaml_list(value) if isinstance(value, list) else _yaml_scalar(value)}"
        span = _property_span(fields, key)
        if span:
            original = _KEY.match(fields[span[0]])[2]
            content = _without_yaml_comment(original)
            if content != original:
                line += ("" if content else " ") + original[len(content):]
        fields[slice(*(span or (len(fields), len(fields))))] = [line]

    for key, value in values.items():
        if value and meta.get(key) != value:
            replace(key, value)
    for key, items in additions.items():
        old = meta.get(key)
        current = old if isinstance(old, list) else _csv(old)
        new = [item for item in dict.fromkeys(items) if item not in current]
        if not new:
            continue
        span = _property_span(fields, key)
        bullet = next((m for line in fields[span[0] + 1:span[1]] if (m := re.match(r"\s*-(?=\s|$)", line))),
                      None) if span else None
        if bullet:   # 「- 項目」で書かれたリストには行を足す
            fields[span[1]:span[1]] = [f"{bullet[0]} {_yaml_scalar(item)}" for item in new]
        else:
            replace(key, current + new)
    return "\n".join([opening, *fields]) + text[end:]


def frontmatter(meta: dict) -> str:
    lines = ["---"]
    for k, v in meta.items():
        if isinstance(v, dict):
            lines.extend(knowledge_store.render_note({k: v}, "").splitlines()[1:-1])
            continue
        if v is None or v == "" or v == []:
            continue
        lines.append(f"{k}: {_yaml_list(v) if isinstance(v, (list, tuple)) else _yaml_scalar(v)}")
    lines.append("---")
    return "\n".join(lines) + "\n"


def parse_frontmatter(text: str) -> tuple[dict, str]:
    """YAML のスカラー、リスト、1階層の入れ子を読む。"""
    text = text.removeprefix("\ufeff")
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end < 0:
        return {}, text
    meta: dict = {}
    key = None
    fields = text[3:end].splitlines()
    try:
        nested = knowledge_store.parse_fields(fields)
    except ValueError:
        nested = {}
    if nested.get("kind") == "memory":
        return nested, text[end + 4:].lstrip("\n")
    pos = 0
    while pos < len(fields):
        line = fields[pos]
        pos += 1
        m = _KEY.match(line)
        if not m:
            item = re.match(r"^\s*-\s+(.*)$", line)
            if item and key and (meta[key] == "" or isinstance(meta[key], list)):
                if meta[key] == "":
                    meta[key] = []
                meta[key].append(_unquote(_without_yaml_comment(item[1])))
            elif line.strip() and not line.lstrip().startswith("#"):
                key = None
            continue
        key, val = _unquote(m[1]), _without_yaml_comment(m[2]).strip()
        if _FLOW_OPEN.match(val):   # 複数行に分けて書いたリスト
            rows, stop = [val], pos
            while stop < len(fields) and re.match(r"\s|\]|#|$", fields[stop]) and not rows[-1].endswith("]"):
                rows.append(_without_yaml_comment(fields[stop]).strip())
                stop += 1
            if rows[-1].endswith("]"):
                val, pos = " ".join(rows), stop
        if knowledge_store.BLOCK.fullmatch(val):   # summary: | など。字下げした行までが値
            start = pos
            while pos < len(fields) and (not fields[pos].strip() or fields[pos][0].isspace()):
                pos += 1
            meta.update(knowledge_store.parse_fields([f"{key}: {val}", *fields[start:pos]]))
            key = None
        elif val.startswith("[") and val.endswith("]"):
            meta[key] = [_unquote(x) for x in _split_list(val[1:-1])]
            key = None
        else:
            meta[key] = _unquote(val)
    meta.update({key: value for key, value in nested.items() if isinstance(value, dict)})
    return meta, text[end + 4:].lstrip("\n")


def _without_yaml_comment(value: str) -> str:
    return knowledge_store.without_comment(value)


# 引用符は項目の先頭にあるときだけ囲みとして読む（Alzheimer's の ' は値の一部）。
_LIST_ITEM = re.compile(r"""\s*("(?:\\.|[^"\\])*"(?=\s*(?:,|$))|'(?:''|[^'])*'(?=\s*(?:,|$))|[^,]*)\s*(?:,|$)""")


def _split_list(s: str) -> list[str]:
    items, pos = [], 0
    while pos < len(s):
        match = _LIST_ITEM.match(s, pos)
        items.append(match[1].strip())
        pos = match.end()
    if items and not items[-1]:
        items.pop()
    return items


def _unquote(s: str) -> str:
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] == '"':
        try:
            return json.loads(s)
        except ValueError:
            return s[1:-1]
    if len(s) >= 2 and s[0] == s[-1] == "'":
        return s[1:-1].replace("''", "'")
    return s


def _csv(s: str | None) -> list[str]:
    return [x.strip() for x in (s or "").split(",") if x.strip()]


def _tags(s: str | None) -> list[str]:
    """Obsidian のタグに使えない文字（空白・記号）をハイフンにする。"""
    out = []
    for t in _csv(s):
        t = re.sub(r"[^\w/\-]+", "-", t.lstrip("#")).strip("-")
        if t and not t.isdigit() and t not in out:
            out.append(t)
    return out


def secret_in(text: str) -> bool:
    return any(p.search(text) for p in SECRET_PATTERNS)


def append_log(cfg: dict, what: str) -> None:
    path = wiki_root(cfg) / "meta" / "log.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text("# 操作ログ\n\n", encoding="utf-8")
    with path.open("a", encoding="utf-8") as f:
        f.write(f"- {time.strftime('%Y-%m-%d %H:%M')} {' '.join(what.split())}\n")


def write_note(cfg: dict, scope: str, title: str, body: str, *, note_type: str = "", aliases=(), tags=(),
               sources=(), summary: str = "", cwd: str = "", note_kind: str = "") -> tuple[Path, bool]:
    """ノートを作る。同じ題のノートがあれば、本文を日付つきの節として末尾に足す。(パス, 新規か)"""
    folder = scope_dir(cfg, scope, cwd)
    path = folder / f"{_safe(title, 100)}.md"
    if path.exists():
        old, newline, encoding = _read_raw(path)
        kind = note_kind or ("" if "kind" in parse_frontmatter(old)[0] else placement_kind(cfg, path))
        old = update_frontmatter(old, {"kind": kind, "type": note_type, "updated": today(), "summary": summary},
                                 {"aliases": aliases, "tags": tags, "sources": sources})
        add = re.sub(r"\A#\s+.*\n+", "", body.strip() + "\n").strip()   # 題の見出しは二度書かない
        _write_raw(path, old.rstrip() + f"\n\n## 追記 {today()}\n\n{add}\n", newline, encoding)
        return path, False
    meta = {"title": title, "type": note_type or ("topic" if scope == "knowledge" else "memo"), "scope": scope,
            "kind": note_kind or placement_kind(cfg, path)}
    if scope == "project":
        meta["project"] = project_name(cwd)
    elif scope == "env":
        meta["env"] = env_name()
    meta.update({"aliases": list(aliases), "tags": list(tags), "sources": list(sources),
                 "created": today(), "updated": today(), "summary": summary})
    folder.mkdir(parents=True, exist_ok=True)
    text = body.strip()
    if not text.startswith("# "):
        text = f"# {title}\n\n{text}"
    path.write_text(frontmatter(meta) + "\n" + text + "\n", encoding="utf-8")
    return path, True


def find_memo(folder: Path, name: str) -> Path | None:
    """同じ名前のメモ（プロパティ memo が name）を探す。重複の判定だけに使う。"""
    if not folder.is_dir():
        return None
    for p in folder.glob("*.md"):
        try:
            head = p.read_text(encoding="utf-8", errors="replace")[:2000]
        except OSError:
            continue
        if re.search(rf"^memo:\s*\"?{re.escape(name)}\"?\s*$", head, re.M):
            return p
    return None


def list_notes(folder: Path, limit: int = 5) -> list[dict]:
    """フォルダのノートを新しい順に（題と要約・回避の 1 行）。"""
    if not folder.is_dir():
        return []
    items = []
    for p in folder.glob("*.md"):
        try:
            meta, body = parse_frontmatter(p.read_text(encoding="utf-8-sig", errors="replace"))
            items.append((p.stat().st_mtime, p, meta, body))
        except OSError:
            continue
    items.sort(key=lambda x: -x[0])
    out = []
    for _, p, meta, body in items[:limit]:
        line = meta.get("summary") or ""
        if not line:
            m = re.search(r"^- (?:回避|やること|内容|決めたこと): (.+)$", body, re.M)
            line = m.group(1) if m else ""
        out.append({"title": meta.get("title") or p.stem, "path": p, "kind": meta.get("memo_kind", meta.get("kind", "")),
                    "name": meta.get("memo", ""), "line": " ".join(str(line).split())})
    return out


def session_file(session: str) -> Path:
    return state_home() / "sessions" / f"{re.sub(r'[^0-9A-Za-z_.-]', '_', session)[:80]}.json"


def _session_note(session: str, wrote: str) -> None:
    """フックの控えに、このセッションで書いた件数を数える（上限の判定に使う）。"""
    if not session:
        return
    path = session_file(session)
    sess = _read_json(path, None)
    if isinstance(sess, dict):
        sess["notes"] = sess.get("notes", 0) + 1
        sess.setdefault("written", []).append(wrote)
        _write_json(path, sess)


def memo(cfg: dict, args) -> tuple[int, str]:
    kind = args.kind
    errs = []
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,59}", args.name or ""):
        errs.append("--name は英小文字・数字・ハイフンで 60 字以内")
    if not args.title or len(args.title) > TITLE_MAX or "\n" in args.title:
        errs.append(f"--title は 1 行 {TITLE_MAX} 字以内")
    for flag, val, need in (("--detail", args.detail, True), ("--reason", args.reason, False)):
        if need and not val:
            errs.append(f"{flag} は必須")
        if val and (len(val) > LINE_MAX or "\n" in val):
            errs.append(f"{flag} は 1 行 {LINE_MAX} 字以内")
    if errs:
        return 1, "NG " + " / ".join(errs)
    keywords = _tags(args.keywords)
    if secret_in(" ".join([args.title, args.detail, args.reason or "", args.keywords or ""])):
        return 2, "NG 秘密情報（トークン・鍵・パスワード）を含むので書きません。伏せてから書き直してください"
    session = getattr(args, "session", "") or ""
    sess = _read_json(session_file(session), {}) if session else {}
    when = today() + (f"（{sess['env']}）" if sess.get("env") else "")
    folder = scope_dir(cfg, args.scope, getattr(args, "cwd", "") or sess.get("cwd", ""))
    reason_label, detail_label = MEMO_KINDS[kind]
    existing = find_memo(folder, args.name)
    if existing:
        text, newline, encoding = _read_raw(existing)
        meta, body = parse_frontmatter(text)
        text = update_frontmatter(text, {"kind": "" if "kind" in meta else placement_kind(cfg, existing),
                                         "updated": today()}, {"tags": keywords})
        add = []
        if args.detail not in body:
            add.append(f"- {detail_label}（{today()}）: {args.detail}")
        add.append(f"- 起きた回: {when}")
        _write_raw(existing, text.rstrip() + "\n" + "\n".join(add) + "\n", newline, encoding)
        append_log(cfg, f"memo {rel(cfg, existing)}（追記）")
        _session_note(session, rel(cfg, existing))
        return 0, f"OK {rel(cfg, existing)} に追記しました"
    lines = [f"# {args.title}", ""]
    if args.reason:
        lines.append(f"- {reason_label}: {args.reason}")
    lines.append(f"- {detail_label}: {args.detail}")
    if args.tools:
        lines.append(f"- 関連ツール: {', '.join(_csv(args.tools))}")
    lines.append(f"- 起きた回: {when}")
    meta = {"title": args.title, "type": "memo", "kind": "atom" if args.scope == "knowledge" else "memo",
            "memo_kind": kind, "scope": args.scope, "memo": args.name}
    if args.scope == "project":
        meta["project"] = folder.name
    elif args.scope == "env":
        meta["env"] = folder.name
    meta.update({"tags": keywords, "created": today(), "updated": today()})
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{_safe(args.title, 100)}.md"
    if path.exists():
        path = folder / f"{_safe(args.title, 90)}-{args.name}.md"
    path.write_text(frontmatter(meta) + "\n" + "\n".join(lines) + "\n", encoding="utf-8")
    append_log(cfg, f"memo {rel(cfg, path)}（新規）")
    _session_note(session, rel(cfg, path))
    return 0, f"OK {rel(cfg, path)} に書きました"


# --- 骨組み ----------------------------------------------------------------------

def index_base(wiki_dir: str) -> str:
    """Bases の一覧。並べ替え・絞り込みは Obsidian がする（index.md を手で更新しない）。"""
    def view(name: str, folder: str, group: str, order: list[str], limit: int = 0) -> str:
        lines = [f"  - type: table", f"    name: {name}"]
        if folder:
            lines += ["    filters:", "      and:", f"        - 'file.inFolder(\"{wiki_dir}/{folder}\")'"]
        if group:
            lines += ["    groupBy:", f"      property: {group}", "      direction: ASC"]
        lines += ["    order:"] + [f"      - {o}" for o in order]
        lines += ["    sort:", "      - property: file.mtime", "        direction: DESC"]
        if limit:
            lines.append(f"    limit: {limit}")
        return "\n".join(lines)

    return "\n".join([
        "filters:", "  and:", f"    - 'file.inFolder(\"{wiki_dir}\")'", "    - 'file.ext == \"md\"'",
        "    - 'file.folder != \"" + wiki_dir + "/meta\"'",
        "views:",
        view("最近", "", "", ["file.name", "scope", "type", "updated"], 30),
        view("知識", "knowledge", "type", ["file.name", "summary", "updated"]),
        view("プロジェクト", "projects", "project", ["file.name", "kind", "updated"]),
        view("環境", "envs", "env", ["file.name", "kind", "updated"]),
    ]) + "\n"


SCHEMA = """# このボルトの wiki の決まり

- `knowledge/`: 世界・ドメインの知識（概念・用語・人物・組織・製品と、それらを横断するまとめ）。`type` で分ける
- `memory/` — 長期記憶（kind: memory）
- `projects/<プロジェクト>/`: そのプロジェクトだけで通じるメモ（ビルドの手順、置き場所、決めたこと、詰まりと回避）
- `envs/<ホスト-OS>/`: その PC・OS・ツールの版だけで起きること
- `meta/log.md`: 操作ログ（追記だけ）
- `index.base`: 一覧（Obsidian の Bases。並べ替え・絞り込みは Obsidian がする）

ノートの題はファイル名と同じにし、関係するノートは `[[題]]` でつなぐ。別名・訳語・略称は `aliases` に入れる
（Obsidian の検索とリンクの補完がそれで当たる）。検索の索引は持たない。探すときは Obsidian の検索を使う。
"""


def create_wiki(vault: str, wiki_dir: str) -> tuple[Path, Path]:
    """設定には触らず、wiki の骨組みだけを作る。(ボルト, wiki)"""
    vpath = Path(os.path.expanduser(vault)).resolve()
    root = vpath / wiki_dir
    for d in ("knowledge", "projects", "envs", "memory", "meta"):
        (root / d).mkdir(parents=True, exist_ok=True)
    for name, text in (("SCHEMA.md", SCHEMA), ("index.base", index_base(wiki_dir)),
                       ("meta/log.md", "# 操作ログ\n\n")):
        p = root / name
        if not p.exists():
            p.write_text(text, encoding="utf-8")
    return vpath, root


def init(vault: str, wiki_dir: str, vault_name: str) -> tuple[Path, Path]:
    vpath, root = create_wiki(vault, wiki_dir)
    reg = save_config(str(vpath), vault_name or vpath.name, wiki_dir)
    return root, reg


# --- リンク ----------------------------------------------------------------------
# Obsidian と同じく、[[名前]] は名前（パスの最後・拡張子なし。大文字小文字を区別しない）でボルト全体から引く。

# 表の中では区切りを \| と書く（[[題\|表示名]]）。この \ は題に含めない。
_LINK = re.compile(r"!?\[\[([^\]|#^]*?)(?:[#^][^\]|]*)?(?:\\?\|[^\]]*)?\]\]")
_CODE = re.compile(r"```.*?```|`[^`\n]*`", re.S)


def _link_name(target: str) -> str:
    name = target.strip().rsplit("/", 1)[-1]
    return (name[:-3] if name.lower().endswith(".md") else name).lower()


def _vault_files(cfg: dict) -> list[Path]:
    return [p for p in sorted(cfg["vault"].rglob("*")) if p.is_file()
            and not any(part.startswith(".") for part in p.relative_to(cfg["vault"]).parts)]


def _wiki_notes(cfg: dict) -> list[Path]:
    """wiki のノート（meta/ と SCHEMA.md は除く）。"""
    root = wiki_root(cfg)
    return [p for p in sorted(root.rglob("*.md")) if p.is_file() and p.relative_to(root).parts[0] != "meta"
            and p.name != "SCHEMA.md" and not any(part.startswith(".") for part in p.relative_to(root).parts)]


def placement_kind(cfg: dict, path: Path) -> str:
    folder = path.relative_to(wiki_root(cfg)).parts[0]
    return {"knowledge": "atom", "memory": "memory"}.get(folder, "memo")


def list_wiki_notes(cfg: dict, kind: str | None, *, absolute_paths: bool = False) -> list[dict]:
    items = []
    index = (wiki_root(cfg) / "index.md").resolve()
    for path in _wiki_notes(cfg):
        if path.resolve() == index:
            continue
        try:
            meta, _ = parse_frontmatter(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            print(f"読めないノートを飛ばしました: {path}（{exc}）", file=sys.stderr)
            continue
        if kind and meta.get("kind") != kind:
            continue
        fields = "title kind type tags summary created updated id status".split()
        item = {key: meta.get(key) for key in fields}
        item.update(title=meta.get("title") or path.stem,
                    path=str(path.absolute()) if absolute_paths else rel(cfg, path))
        items.append(item)
    return items


def migrate_kind(cfg: dict, dry_run: bool) -> list[str]:
    """frontmatter を再生成せず、kind の行だけを追加する。"""
    changed = []
    root = wiki_root(cfg).resolve()
    for path in _wiki_notes(cfg):
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            continue
        raw = path.read_bytes()
        bom = b"\xef\xbb\xbf" if raw.startswith(b"\xef\xbb\xbf") else b""
        data = raw[len(bom):]
        opening = re.match(rb"---[ \t]*(\r?\n)", data)
        newline = opening[1] if opening else (b"\r\n" if b"\r\n" in data else b"\n")
        field = f"kind: {placement_kind(cfg, path)}".encode() + newline
        if opening:
            offset = opening.end()
            header_end = re.search(rb"^---[ \t]*\r?$", data[offset:], re.M)
            if not header_end:
                continue
            header = data[offset:offset + header_end.start()]
            if re.search(rb"""^(?:kind|"kind"|'kind')[ \t]*:""", header, re.M):
                continue
            result = data[:offset] + field + data[offset:]
        else:
            result = b"---" + newline + field + b"---" + newline + data
        changed.append(rel(cfg, path))
        if not dry_run:
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
                temporary = Path(stream.name)
                try:
                    stream.write(bom + result)
                    stream.close()
                    temporary.chmod(path.stat().st_mode)
                    temporary.replace(path)
                finally:
                    temporary.unlink(missing_ok=True)
    return changed


def _read(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return ""


def link_graph(cfg: dict) -> dict:
    """{"names": ボルトのファイル名 → パス, "out": wiki のノート → 出ていくリンク名の一覧}。"""
    names: dict[str, Path] = {}
    for p in _vault_files(cfg):
        names.setdefault(p.stem.lower() if p.suffix == ".md" else p.name.lower(), p)
    out = {}
    for p in [q for q in _vault_files(cfg) if q.suffix == ".md"]:
        _, body = parse_frontmatter(_read(p))
        out[p] = [n for n in (_link_name(m.group(1)) for m in _LINK.finditer(_CODE.sub("", body))) if n]
    return {"names": names, "out": out}


def _find_note(cfg: dict, title: str) -> Path | None:
    """題が一致するノート。無ければファイル名が一致するノート（同じ名前の自動生成のまとめを先に返さない）。"""
    key = _link_name(title)
    by_name = None
    for p in _wiki_notes(cfg):
        meta, _ = parse_frontmatter(_read(p))
        if str(meta.get("title", "")).lower() == key:
            return p
        if by_name is None and p.stem.lower() == key:
            by_name = p
    return by_name


def _terms(meta: dict, path: Path) -> list[str]:
    al = meta.get("aliases")
    terms = [path.stem, str(meta.get("title") or ""), *(al if isinstance(al, list) else _csv(al))]
    uniq = []
    for t in terms:
        t = t.strip()
        if len(t) >= 2 and t.lower() not in (u.lower() for u in uniq):
            uniq.append(t)
    return uniq


def _mentions(text: str, term: str) -> bool:
    if re.fullmatch(r"[\x00-\x7f]+", term):   # 英字の語は語の切れ目で当てる（"RAG" が "storage" に当たらないように）
        return re.search(rf"(?<![\w-]){re.escape(term)}(?![\w-])", text, re.I) is not None
    return term.lower() in text.lower()


def links(cfg: dict, title: str, *, contract: bool = False) -> dict:
    """そのノートの 出ていくリンク / 入ってくるリンク / リンクしていない言及（wiki の中）。"""
    path = _find_note(cfg, title)
    if not path:
        return {}
    g = link_graph(cfg)
    key = path.stem.lower()
    meta, _ = parse_frontmatter(_read(path))
    terms = _terms(meta, path)
    targets = list(dict.fromkeys(g["out"].get(path, [])))
    if contract:
        _, body = parse_frontmatter(_read(path))
        labels = {}
        for match in _LINK.finditer(_CODE.sub("", body)):
            raw = match[1].strip().rsplit("/", 1)[-1]
            label = raw[:-3] if raw.lower().endswith(".md") else raw
            labels.setdefault(_link_name(match[1]), label)
        return {
            "outgoing": [g["names"][n].stem if n in g["names"] else labels.get(n, n) for n in targets],
            "backlinks": [p.stem for p, outs in g["out"].items() if p != path and key in outs],
            "broken": [labels.get(n, n) for n in targets if n not in g["names"]],
        }
    outgoing = []
    for n in targets:
        outgoing.append(rel(cfg, g["names"][n]) if n in g["names"] else f"{n}（ノートが無い）")
    backlinks = [rel(cfg, p) for p, outs in g["out"].items() if p != path and key in outs]
    unlinked = []
    for p in _wiki_notes(cfg):
        if p == path or key in g["out"].get(p, []):
            continue
        _, body = parse_frontmatter(_read(p))
        plain = _LINK.sub(" ", _CODE.sub(" ", body))
        hit = next((t for t in terms if _mentions(plain, t)), None)
        if hit:
            unlinked.append({"path": rel(cfg, p), "term": hit})
    return {"note": rel(cfg, path), "outgoing": outgoing, "backlinks": backlinks, "unlinked": unlinked}


def ingested(cfg: dict, source: str) -> list[str]:
    """sources にそのソースを持つノート。URL は末尾の / と http/https の違いを無視する。"""
    def norm(s: str) -> str:
        s = str(s).strip().rstrip("/")
        return re.sub(r"^https?://", "", s, flags=re.I).lower() if "://" in s else os.path.normcase(s)
    want = norm(source)
    hits = []
    for p in _wiki_notes(cfg):
        meta, _ = parse_frontmatter(_read(p))
        srcs = meta.get("sources")
        if any(norm(x) == want for x in (srcs if isinstance(srcs, list) else _csv(srcs))):
            hits.append(rel(cfg, p))
    return hits


# --- lint --------------------------------------------------------------------

def lint(cfg: dict) -> list[str]:
    """機械で分かることだけを出す。矛盾・古さ・統合の判断はエージェントがする（references/wiki.md）。"""
    root = wiki_root(cfg)
    g = link_graph(cfg)
    inbound: dict[str, int] = {}
    for p, outs in g["out"].items():
        for n in set(outs):
            if n != p.stem.lower():
                inbound[n] = inbound.get(n, 0) + 1
    problems, owners = [], {}
    for p in _wiki_notes(cfg):
        relp = p.relative_to(root)
        knowledge = relp.parts[0] == "knowledge"
        meta, body = parse_frontmatter(_read(p))
        missing = [k for k in ("title", "type", "updated") if not meta.get(k)]
        if knowledge and not meta.get("summary"):
            missing.append("summary")
        if missing:
            problems.append(f"プロパティが欠けている: {rel(cfg, p)}（{', '.join(missing)}）")
        if meta.get("title") and _safe(str(meta["title"]), 100) != p.stem:
            problems.append(f"題とファイル名が違う: {rel(cfg, p)}（title: {meta['title']}）")
        if knowledge and meta.get("type") not in (*KNOWLEDGE_TYPES, "memo", None, ""):
            problems.append(f"type が決まりにない: {rel(cfg, p)}（{meta.get('type')}）")
        if len(body.strip()) < 20:
            problems.append(f"中身がほとんど無い: {rel(cfg, p)}")
        for n in dict.fromkeys(g["out"].get(p, [])):
            if n not in g["names"]:
                problems.append(f"リンク切れ: {rel(cfg, p)} → [[{n}]]")
        if knowledge:
            # メモはフックが書くので孤立していてよい。知識はどこかからつながっているはず
            if not inbound.get(p.stem.lower()):
                problems.append(f"孤立ノート（どこからもリンクされていない）: {rel(cfg, p)}")
            for t in _terms(meta, p):
                owners.setdefault(t.lower(), []).append(p)
    for term, paths in owners.items():
        paths = list(dict.fromkeys(paths))
        if len(paths) > 1:
            problems.append(f"同じ名前を持つノート（統合の候補）: {', '.join(rel(cfg, x) for x in paths)}（{term}）")
    return problems


# --- main --------------------------------------------------------------------

def _read_body(args) -> str:
    if getattr(args, "body_file", None):
        return Path(args.body_file).read_text(encoding="utf-8")
    if getattr(args, "body", None):
        return args.body
    return sys.stdin.read() if not sys.stdin.isatty() else ""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Obsidian ボルトを知識 wiki として使う")
    roots = ap.add_mutually_exclusive_group()
    roots.add_argument("--vault-root", type=Path)
    roots.add_argument("--wiki-root", type=Path)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("config", help="設定を表示する")
    p = sub.add_parser("init", help="wiki の骨組みを作り、設定を書く")
    p.add_argument("--vault", required=True)
    p.add_argument("--wiki-dir", default=DEFAULT_WIKI_DIR)
    p.add_argument("--vault-name", default="")
    p.add_argument("--no-config", action="store_true", help="設定を書かない（他のスキルが保存先を持つとき）")
    p = sub.add_parser("search", help="Obsidian の検索で探す")
    p.add_argument("query")
    p.add_argument("--scope", choices=sorted(SCOPES), default="")
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--json", action="store_true")
    p.add_argument("--paths", action="store_true", help="絶対パスを JSON に含める")
    p.add_argument("--kind", choices=NOTE_KINDS)
    p = sub.add_parser("note", help="ノートを作る・追記する")
    p.add_argument("--scope", choices=sorted(SCOPES), default="knowledge")
    p.add_argument("--title")
    p.add_argument("--id")
    p.add_argument("--status")
    p.add_argument("--meta", action="append", default=[])
    p.add_argument("--json", action="store_true", help="memory の書き込み結果を JSON で返す")
    p.add_argument("--read", action="store_true", help="ノートの絶対パスを JSON で返す")
    p.add_argument("--kind", choices=NOTE_KINDS)
    p.add_argument("--type")
    p.add_argument("--body")
    p.add_argument("--body-file")
    p.add_argument("--aliases")
    p.add_argument("--tags")
    p.add_argument("--sources")
    p.add_argument("--summary")
    p.add_argument("--cwd", default="")
    p = sub.add_parser("memo", help="フックの指示で 1 件のメモを残す")
    p.add_argument("--scope", choices=sorted(SCOPES), required=True)
    p.add_argument("--kind", choices=sorted(MEMO_KINDS), required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--title", required=True)
    p.add_argument("--detail", required=True)
    p.add_argument("--reason", default="")
    p.add_argument("--keywords", default="")
    p.add_argument("--tools", default="")
    p.add_argument("--session", default="")
    p.add_argument("--cwd", default="")
    p = sub.add_parser("notes", help="このプロジェクト・この環境のメモの一覧")
    p.add_argument("--scope", choices=sorted(SCOPES), default="project")
    p.add_argument("--limit", type=int, default=5)
    p.add_argument("--cwd", default="")
    p = sub.add_parser("list", help="wiki のノート一覧を JSON で返す")
    p.add_argument("--kind", choices=NOTE_KINDS)
    p.add_argument("--paths", action="store_true", help="絶対パスを JSON に含める")
    p = sub.add_parser("migrate-kind", help="配置から kind を追加する")
    p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("ingested", help="そのソースを取り込んだノート")
    p.add_argument("source")
    p = sub.add_parser("links", help="ノートのリンク・バックリンク・リンクしていない言及")
    p.add_argument("title")
    p.add_argument("--json", action="store_true")
    p.add_argument("--contract", action="store_true")
    p = sub.add_parser("log", help="操作ログに 1 行足す")
    p.add_argument("text")
    p.add_argument("--json", action="store_true")
    sub.add_parser("lint", help="wiki を点検する")
    a = ap.parse_args(argv)

    if a.cmd == "note":
        if a.read and (a.title is None) == (a.id is None):
            ap.error("--read には --title または --id の一方を指定してください")
        if not a.read and a.title is None:
            ap.error("--title が必要です")
        if a.kind != "memory" and (a.status is not None or a.meta or (a.id is not None and not a.read)):
            ap.error("--id、--status、--meta は memory の書き込み専用です")
        if a.kind != "memory" and a.type not in (None, "", *KNOWLEDGE_TYPES, "memo"):
            ap.error("--type が不正です")

    if a.cmd == "init" and a.no_config:
        print(f"OK wiki: {create_wiki(a.vault, a.wiki_dir)[1]}")
        return 0
    if a.cmd == "init":
        root, reg = init(a.vault, a.wiki_dir, a.vault_name)
        print(f"OK wiki: {root}\n   設定: {reg}")
        return 0
    if a.cmd == "config":
        cfg = config_or_exit()
        code, out = obsidian(cfg, "version", timeout=5)
        print(f"vault      : {cfg['vault']}\nvault_name : {cfg['vault_name']}\nwiki       : {wiki_root(cfg)}"
              f"\nproject    : {project_name()}\nenv        : {env_name()}"
              f"\nobsidian   : {out.splitlines()[0] if code == 0 and out else '使えない（' + out[:80] + '）'}")
        return 0
    if a.vault_root:
        vault = a.vault_root.expanduser().resolve()
        cfg = load_config()
        cfg.update(vault=vault, vault_name=cfg.get("vault_name") if cfg.get("vault") == vault else vault.name,
                   wiki_dir=cfg.get("wiki_dir", DEFAULT_WIKI_DIR))
    elif a.wiki_root:
        root = a.wiki_root.expanduser().resolve()
        cfg = load_config()
        configured_vault = cfg.get("vault")
        if not configured_vault or not root.is_relative_to(configured_vault.resolve()):
            # 呼び出し側のスキルだけに設定があるとき。.obsidian のあるフォルダをボルトとみなす
            vault = next((d for d in (root, *root.parents) if (d / ".obsidian").is_dir()), root)
            cfg.update(vault=vault, vault_name=vault.name,
                       wiki_dir="" if vault == root else root.relative_to(vault).as_posix())
        else:
            cfg["vault"] = cfg["vault"].resolve()
        cfg["wiki_root"] = root
    else:
        cfg = config_or_exit()
    if a.cmd == "list":
        print(json.dumps(list_wiki_notes(cfg, a.kind, absolute_paths=a.paths), ensure_ascii=False))
        return 0
    if a.cmd == "migrate-kind":
        print(json.dumps(migrate_kind(cfg, a.dry_run), ensure_ascii=False))
        return 0
    if a.cmd == "search":
        # kind は検索の後で絞る。SCHEMA.md や目録も検索に当たるので、wiki の全ファイル数を上限にする
        limit = max(a.limit, sum(1 for _ in wiki_root(cfg).rglob("*.md"))) if a.kind else a.limit
        res = search(cfg, a.query, a.scope, limit)
        if a.kind:
            res["paths"] = [path for path in res["paths"]
                            if parse_frontmatter(_read(cfg["vault"] / path))[0].get("kind") == a.kind][:a.limit]
        if a.paths:
            res["paths"] = [str((cfg["vault"] / path).absolute()) for path in res["paths"]
                            if (cfg["vault"] / path).resolve().is_relative_to(cfg["vault"].resolve())]
        if a.json:
            print(json.dumps(res, ensure_ascii=False, indent=1))
        else:
            if res["via"] == "fallback":
                print(f"（Obsidian が使えないので文字列一致で探しました: {res['reason'][:80]}）")
            print("\n".join(f"- {p}" for p in res["paths"]) or "- 見つかりませんでした")
        return 0
    if a.cmd == "note":
        if a.read:
            if a.id is None:
                path = _find_note(cfg, a.title)
            else:
                matches = [path for path in _wiki_notes(cfg)
                           if parse_frontmatter(_read(path))[0].get("id") == a.id]
                path = matches[0] if len(matches) == 1 else None
            if path is None:
                print("NG ノートを一意に取得できません", file=sys.stderr)
                return 1
            print(json.dumps({"path": str(path.absolute())}, ensure_ascii=False))
            return 0
        # 本文だけでなく、プロパティと操作ログに残る値も調べる
        if any(secret_in(value) for value in (a.title, a.summary, a.aliases, a.tags, a.sources, *a.meta) if value):
            print("NG 題・要約・出典などに秘密情報（トークン・鍵・パスワード）を含むので書きません", file=sys.stderr)
            return 2
        if a.kind == "memory":
            if a.body_file:
                a.body = Path(a.body_file).read_text(encoding="utf-8")
            a.body_file = None
            if secret_in(a.body or ""):
                print("NG 秘密情報（トークン・鍵・パスワード）を含むので書きません", file=sys.stderr)
                return 2
            try:
                result = knowledge_store.put(wiki_root(cfg).resolve(), a)
            except knowledge_store.ValidationError as exc:
                ap.error(str(exc))
            path = Path(result["path"])
            append_log(cfg, f"note {rel(cfg, path)}")
            print(json.dumps(result, ensure_ascii=False) if a.json else f"OK {rel(cfg, path)} を保存しました")
            return 0
        body = _read_body(a)
        if not body.strip():
            print("NG 本文が空です（--body か --body-file か標準入力）", file=sys.stderr)
            return 1
        if secret_in(body):
            print("NG 秘密情報（トークン・鍵・パスワード）を含むので書きません", file=sys.stderr)
            return 2
        path, new = write_note(cfg, a.scope, a.title, body, note_type=a.type or "", aliases=_csv(a.aliases),
                               tags=_tags(a.tags), sources=_csv(a.sources), summary=a.summary or "", cwd=a.cwd, note_kind=a.kind)
        src = _csv(a.sources)
        append_log(cfg, f"note {rel(cfg, path)}（{'新規' if new else '追記'}）" + (f" ← {', '.join(src)}" if src else ""))
        print(f"OK {rel(cfg, path)} を{'作りました' if new else '追記しました'}")
        return 0
    if a.cmd == "memo":
        code, msg = memo(cfg, a)
        print(msg)
        return code
    if a.cmd == "notes":
        items = list_notes(scope_dir(cfg, a.scope, a.cwd), a.limit)
        print("\n".join(f"- [[{it['title']}]]" + (f" — {it['line']}" if it["line"] else "") for it in items)
              or "- まだありません")
        return 0
    if a.cmd == "ingested":
        hits = ingested(cfg, a.source)
        print("\n".join(f"- {h}" for h in hits) or "- まだ取り込んでいません")
        return 0
    if a.cmd == "links":
        res = links(cfg, a.title, contract=a.contract)
        if not res:
            print(f"NG 「{a.title}」というノートが wiki にありません", file=sys.stderr)
            return 1
        if a.json or a.contract:
            print(json.dumps(res, ensure_ascii=False, indent=1))
            return 0
        print(f"{res['note']}")
        for label, items in (("出ていくリンク", res["outgoing"]), ("入ってくるリンク", res["backlinks"])):
            print(f"{label}:\n" + ("\n".join(f"- {x}" for x in items) or "- なし"))
        print("リンクしていない言及:\n" + ("\n".join(f"- {u['path']}（{u['term']}）" for u in res["unlinked"]) or "- なし"))
        return 0
    if a.cmd == "log":
        append_log(cfg, a.text)
        print(json.dumps({"path": str((wiki_root(cfg) / "meta/log.md").absolute())},
                         ensure_ascii=False) if a.json else "OK")
        return 0
    if a.cmd == "lint":
        problems = lint(cfg)
        append_log(cfg, f"lint {len(problems)} 件")
        print("\n".join(f"- {x}" for x in problems) or "- 問題はありません")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
