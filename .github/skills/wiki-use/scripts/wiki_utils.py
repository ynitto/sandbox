#!/usr/bin/env python3
"""
wiki_utils.py — wiki-use スキル共通ユーティリティ

使い方:
  python scripts/wiki_utils.py config          # 現在の設定を表示
  python scripts/wiki_utils.py set-config      # 設定を対話的に作成・更新
"""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

from knowledge_store import KINDS


SKILL_NAME = "wiki-use"
REGISTRY_FILENAME = "skill-registry.json"

_AGENT_DIR_NAMES = {".copilot", ".claude", ".codex", ".kiro"}


LAYOUT_V2 = "v2"
LAYOUT_LEGACY = "legacy"


def detect_layout(root: Path) -> str:
    """ページの配置からレイアウトを判定する。新規または併存時は v2 を使う。"""
    if (root / "atom").is_dir() or (root / "topic").is_dir():
        return LAYOUT_V2
    if (root / "wiki" / "atoms").is_dir() or (root / "wiki" / "topics").is_dir():
        return LAYOUT_LEGACY
    return LAYOUT_V2


def page_dirs(root: Path) -> list:
    """セクション名・kind・ページディレクトリの組を返す。

    v2（atom/・topic/）と旧レイアウト（wiki/atoms・wiki/topics）は、存在する方をすべて返す。
    併存していても既存ページがツールから見えなくならないようにするため。
    どちらも無ければ v2 の組を返す（新規作成時の既定）。
    """
    v2 = [(section, kind, root / kind) for section, kind in WIKI_KINDS.items()]
    legacy = [(section, kind, root / "wiki" / section) for section, kind in WIKI_KINDS.items()]
    found = [entry for entry in v2 if entry[2].is_dir()]
    found += [entry for entry in legacy if entry[2].is_dir()]
    return found or v2


def meta_dir(root: Path) -> Path:
    """レイアウトに応じたメタ情報のディレクトリを返す。

    ページだけ v2 に移った部分移行状態では、残っている旧 meta/ を見る。
    """
    if detect_layout(root) == LAYOUT_LEGACY:
        return root / "wiki" / "meta"
    if not (root / "meta").exists() and (root / "wiki" / "meta").exists():
        return root / "wiki" / "meta"
    return root / "meta"


def sources_dir(root: Path) -> Path:
    """ソースの保存先ディレクトリを返す。"""
    return root / "sources"


def upsert_frontmatter(text: str, updates: dict) -> str:
    """フロントマターのスカラー項目を更新し、他の行と本文を保持する。"""
    if not updates:
        return text
    lines = text.splitlines(keepends=True)
    newline = "\r\n" if lines and lines[0].endswith("\r\n") else "\n"
    if lines and lines[0].rstrip() == "---":
        end = next((i for i, line in enumerate(lines[1:], 1) if line.rstrip() == "---"), None)
        if end is not None:
            pending = updates.copy()
            for i in range(1, end):
                key = lines[i].partition(":")[0]
                if key in pending and lines[i].startswith(f"{key}:"):
                    ending = lines[i][len(lines[i].rstrip("\r\n")):]
                    lines[i] = f"{key}: {pending.pop(key)}{ending}"
            lines[end:end] = [f"{key}: {value}{newline}" for key, value in pending.items()]
            return "".join(lines)
    fields = "".join(f"{key}: {value}{newline}" for key, value in updates.items())
    return f"---{newline}{fields}---{newline}{text}"


def _get_agent_home() -> Path:
    """エージェントホームを scripts/ から 3 階層上で探す。見つからなければ既存ファイルのある標準パスへフォールバック。"""
    scripts_dir = Path(__file__).resolve().parent
    # scripts/ -> wiki-use/ -> skills/ -> agent_home/
    candidate = scripts_dir.parent.parent.parent
    kiro_home = os.environ.get("KIRO_HOME")
    if candidate.name in _AGENT_DIR_NAMES or (kiro_home and candidate == Path(kiro_home).expanduser().resolve()):
        return candidate
    # 標準エージェントホームを順に確認（skill-registry.json が存在する最初のパス）
    home = Path(os.path.expanduser("~"))
    for d in (".claude", ".copilot", ".kiro", ".codex"):
        p = home / d
        if (p / REGISTRY_FILENAME).exists():
            return p
    return home / ".claude"


def get_agent_home() -> Path:
    return _get_agent_home()


def get_registry_path() -> Path:
    return _get_agent_home() / REGISTRY_FILENAME


def load_registry() -> dict:
    """skill-registry.json を読み込む。存在しなければ空辞書を返す。"""
    path = get_registry_path()
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def save_registry(reg: dict) -> None:
    """skill-registry.json に書き戻す。"""
    path = get_registry_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as f:
        temporary = Path(f.name)
        try:
            json.dump(reg, f, indent=2, ensure_ascii=False)
            f.write("\n")
            f.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def load_config() -> dict:
    """skill-registry.json の skill_configs["wiki-use"] を読み込む。存在しない場合は RuntimeError を送出する。"""
    reg = load_registry()
    config = reg.get("skill_configs", {}).get(SKILL_NAME)
    if config is None:
        raise RuntimeError(
            f"wiki-use の設定が skill-registry.json に見つかりません: {get_registry_path()}\n"
            "  python scripts/wiki_init.py を実行して初期化してください。"
        )
    return config


def load_config_or_exit() -> dict:
    """load_config() の CLI 向け版。未初期化ならトレースバックを出さず、[ERROR] の 1 文で終了コード 1 にする。"""
    try:
        return load_config()
    except RuntimeError as e:
        print(f"[ERROR] {e}", file=sys.stderr)
        sys.exit(1)


def save_config(config: dict) -> None:
    """skill-registry.json の skill_configs["wiki-use"] に設定を書き込む。"""
    reg = load_registry()
    reg.setdefault("skill_configs", {})[SKILL_NAME] = config
    save_registry(reg)


def resolve_wiki_root(config: dict) -> Path:
    """wiki_root を絶対パスに解決する。"""
    return Path(os.path.expanduser(config["wiki_root"]))


def store_mode(config: dict) -> bool:
    return "backend" in config or "store_root" in config


def obsidian_settings(config: dict, registry: dict) -> dict:
    """自分の設定に vault があればそれだけを使い、無ければ obsidian-use の設定を借りる。"""
    if config.get("vault"):
        return config
    shared = registry.get("skill_configs", {}).get("obsidian-use") or {}
    return {**shared, "wiki_dir": config["wiki_dir"]} if config.get("wiki_dir") else shared


def resolve_backend(config: dict, registry: dict) -> str:
    """明示設定と store_root を優先し、未指定なら Vault 設定から選ぶ。"""
    if "backend" in config:
        backend = config["backend"]
        if backend not in ("folder", "obsidian"):
            raise RuntimeError(f"未対応の backend: {backend}")
        return backend
    if "store_root" in config:
        return "folder"
    obsidian = registry.get("skill_configs", {}).get("obsidian-use") or {}
    return "obsidian" if any(cfg.get(key) for cfg in (config, obsidian)
                             for key in ("vault", "vault_name")) or config.get("wiki_dir") else "folder"


def resolve_store_root(config: dict, registry: dict) -> Path | None:
    if resolve_backend(config, registry) == "folder":
        if not config.get("store_root"):
            raise RuntimeError("folder バックエンドには store_root が必要です")
        return Path(config["store_root"]).expanduser().resolve()
    obsidian = obsidian_settings(config, registry)
    if obsidian.get("vault"):
        return (Path(obsidian["vault"]).expanduser() / (obsidian.get("wiki_dir") or "llm-wiki")).resolve()
    return None


def require_store_root(config: dict) -> Path:
    root = resolve_store_root(config, load_registry())
    if root is None:
        raise RuntimeError("保存先の Wiki ディレクトリを解決できません。wiki-use に vault を設定してください")
    return root


def store_process(config: dict, *store_args: str) -> str:
    """共通 CLI を実行する。convert だけは Markdown を返す。"""
    registry = load_registry()
    backend = resolve_backend(config, registry)
    command = [sys.executable, str(Path(__file__).with_name("knowledge_store.py")), "--backend", backend]
    if not store_args or store_args[0] != "convert":
        root = resolve_store_root(config, registry)
        if root is not None:
            command += ["--root", str(root)]
            if backend == "obsidian":
                command.append("--obsidian-wiki-root")
    if index_dir := config.get("_index_dir"):
        command += ["--index-dir", index_dir]
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    result = subprocess.run([*command, *store_args], capture_output=True, encoding="utf-8", env=env)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f"knowledge_store.py: 終了コード {result.returncode}")
    if result.stderr:   # 「Obsidian が使えないので文字列一致で探しました」などの知らせを捨てない
        print(result.stderr.strip(), file=sys.stderr)
    return result.stdout


def is_generated(path) -> bool:
    """goalie が集めた投稿から書くまとめ（digest/）。索引・点検は人が書いたページだけを見る。"""
    return Path(path).parent.name == "digest"


def is_private_digest(path) -> bool:
    return is_generated(path) and Path(path).parent.parent.name == "private"


def store_call(config: dict, *store_args: str):
    """共通 CLI の JSON。検索・一覧からは非共有のまとめを外す（結果は共有の成果物の材料にもなる）。

    Obsidian 保存は Vault 全体を探すので、フォルダ保存と違い private/digest/ も返ってくる。"""
    data = json.loads(store_process(config, *store_args))
    if store_args[0] in ("search", "list"):
        data = [note for note in data if not is_private_digest(note["path"])]
    return data


WIKI_KINDS = {"atoms": "atom", "topics": "topic"}


def store_pages(config: dict, category: str | None = None, *, include_unknown=False, generated=False) -> list:
    options = ["--kind", WIKI_KINDS[category]] if category else []
    return [note for note in store_call(config, "list", *options)
            if (generated or not is_generated(note["path"]))
            and (note["kind"] in WIKI_KINDS.values()
                 or (include_unknown and note["kind"] and note["kind"] not in KINDS))]


def note_selector(note: dict) -> str:
    return f"--title={note['title']}"


def insert_into_section(index_text: str, section_name: str, new_line: str) -> str | None:
    """セクション末尾に1行追加した新テキストを返す。セクションが見つからなければ None。"""
    header_pat = re.compile(rf"^## {re.escape(section_name)}\n", re.MULTILINE)
    m = header_pat.search(index_text)
    if not m:
        return None
    section_start = m.end()
    next_header = re.search(r"^## ", index_text[section_start:], re.MULTILINE)
    insert_pos = section_start + next_header.start() if next_header else len(index_text)
    prefix = index_text[:insert_pos].rstrip("\n") + "\n"
    suffix = index_text[insert_pos:]
    return prefix + new_line + suffix


def cmd_config(_args) -> None:
    """現在の設定を表示する。"""
    registry_path = get_registry_path()
    try:
        config = load_config()
    except RuntimeError as e:
        print(f"[ERROR] {e}", file=sys.stderr)
        sys.exit(1)

    if store_mode(config):
        registry = load_registry()
        root = resolve_store_root(config, registry)
        print(f"registry_path : {registry_path}")
        print(f"backend       : {resolve_backend(config, registry)}")
        print(f"store_root    : {root or '(vault.py の設定)'}")
        return

    wiki_root = resolve_wiki_root(config)

    print(f"registry_path : {registry_path}")
    print(f"wiki_root     : {wiki_root}")
    print()
    print(f"wiki_root exists : {wiki_root.exists()}")


def cmd_set_config(_args) -> None:
    """設定を対話的に作成・更新する。"""
    registry_path = get_registry_path()
    existing = {}
    try:
        existing = load_config()
    except RuntimeError:
        pass

    print("=== wiki-use 設定 ===")
    print(f"保存先: {registry_path} (skill_configs.wiki-use)")
    print()

    current_root = existing.get("wiki_root", "~/Documents/wiki")
    wiki_root = input(f"wiki_root [{current_root}]: ").strip() or current_root

    config = {
        "wiki_root": wiki_root,
    }
    save_config(config)
    print()
    print(f"[OK] 設定を保存しました: {registry_path}")
    print(json.dumps({"skill_configs": {SKILL_NAME: config}}, ensure_ascii=False, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(
        description="wiki-use 共通ユーティリティ",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("config", help="現在の設定を表示する")
    subparsers.add_parser("set-config", help="設定を対話的に作成・更新する")

    args = parser.parse_args()
    commands = {
        "config": cmd_config,
        "set-config": cmd_set_config,
    }
    commands[args.command](args)


if __name__ == "__main__":
    main()
