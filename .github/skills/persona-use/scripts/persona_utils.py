#!/usr/bin/env python3
"""
persona_utils.py — persona-use スキル共通ユーティリティ

使い方:
  python scripts/persona_utils.py config       # 現在の設定を表示
  python scripts/persona_utils.py set-config   # 設定を対話的に作成・更新
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
import subprocess
import tempfile
import sys
from pathlib import Path

SKILL_NAME = "persona-use"
REGISTRY_FILENAME = "skill-registry.json"
DEFAULT_PERSONA_HOME = "~/.claude/persona"

_AGENT_DIR_NAMES = {".copilot", ".claude", ".codex", ".kiro"}


def _get_agent_home() -> Path:
    """scripts/ から3階層上がエージェントホームかを確認し、なければ標準パスへフォールバック。"""
    scripts_dir = Path(__file__).resolve().parent
    candidate = scripts_dir.parent.parent.parent
    kiro_home = os.environ.get("KIRO_HOME")
    if candidate.name in _AGENT_DIR_NAMES or (kiro_home and candidate == Path(kiro_home).expanduser().resolve()):
        return candidate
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


def _load_registry() -> dict:
    path = get_registry_path()
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def _save_registry(reg: dict) -> None:
    path = get_registry_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as f:
            temporary = Path(f.name)
            json.dump(reg, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def load_config() -> dict:
    """skill-registry.json の skill_configs["persona-use"] を返す。未設定なら RuntimeError。"""
    reg = _load_registry()
    config = reg.get("skill_configs", {}).get(SKILL_NAME)
    if config is None:
        raise RuntimeError(
            f"persona-use の設定が skill-registry.json に見つかりません: {get_registry_path()}\n"
            "  python scripts/init_persona.py を実行して初期化してください。"
        )
    return config


def save_config(config: dict) -> None:
    reg = _load_registry()
    reg.setdefault("skill_configs", {})[SKILL_NAME] = config
    _save_registry(reg)



def _regular_path(path: Path) -> None:
    # A private path must not point out of the Vault, including junctions.
    for part in (path, *path.parents):
        if part.is_symlink():
            raise RuntimeError("ペルソナの保存先にリンクは使えません")
        if part.exists():
            info = part.lstat()
            if getattr(info, "st_reparse_tag", None) == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0):
                raise RuntimeError("ペルソナの保存先にジャンクションは使えません")


def _obsidian_settings(config: dict) -> dict:
    """自分の設定に vault があればそれだけを使い、無ければ obsidian-use の設定を借りる。"""
    if config.get("vault"):
        return config
    shared = _load_registry().get("skill_configs", {}).get("obsidian-use", {})
    if not isinstance(shared, dict):
        raise RuntimeError("obsidian-use の設定が不正です")
    return {**shared, "wiki_dir": config["wiki_dir"]} if config.get("wiki_dir") else shared


def resolve_persona_home(config: dict) -> Path:
    """Obsidian backend uses the same Vault/Wiki selection as wiki-use."""
    backend = config.get("backend", "folder")
    if backend == "folder":
        return Path(os.path.expanduser(config["persona_home"]))
    if backend != "obsidian":
        raise RuntimeError(f"未対応の persona-use backend: {backend}")
    obsidian = _obsidian_settings(config)
    vault_value = obsidian.get("vault")
    folder_value = obsidian.get("wiki_dir") or "llm-wiki"
    if not isinstance(vault_value, str) or not isinstance(folder_value, str):
        raise RuntimeError("vault を設定してください（persona-use の設定、または obsidian-use の設定）")
    vault = Path(vault_value).expanduser()
    folder = Path(folder_value)
    if not vault.is_absolute() or not vault.is_dir() or not folder.parts or folder.anchor or ".." in folder.parts:
        raise RuntimeError("Vault の設定（vault・wiki_dir）が不正です")
    target = vault / folder / "private/persona"
    _regular_path(target)
    if target.exists():
        for path in target.iterdir():
            _regular_path(path)
            if not path.is_file() and not path.is_dir():
                raise RuntimeError("ペルソナの保存先に通常のファイル以外があります")
    return target


def _ignore(root: Path, rules: tuple[str, ...]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    path = root / ".gitignore"
    _regular_path(path)
    original = path.read_bytes() if path.is_file() else b""
    block = ("# persona-use: private notes\n" + "\n".join(rules) + "\n").encode()
    if block not in original.replace(b"\r\n", b"\n"):
        with path.open("ab") as f:
            if original and not original.endswith(b"\n"):
                f.write(b"\n")
            f.write(block)


def prepare_persona_home(config: dict, *, notice_file: str | None = None) -> Path:
    """Before writing any persona record, enforce the Vault's Git boundary."""
    home = resolve_persona_home(config)
    if config.get("backend") != "obsidian":
        return home
    wiki = home.parent.parent
    _ignore(wiki, ("/private/",))
    _ignore(home.parent, ("/*", "!/.gitignore"))
    home.mkdir(parents=True, exist_ok=True)
    if any((p / ".git").exists() for p in (home, *home.parents)):
        git = shutil.which("git")
        if not git:
            raise RuntimeError("非共有の Git 除外を確認できません")
        files = {"profile.md", "preferences.md", "expertise.md",
                 *(p.name for p in home.iterdir() if p.is_file())}
        if notice_file:
            files.add(notice_file)
        for name in files:
            if name == ".gitignore":
                continue
            status = subprocess.run([git, "-C", str(home), "check-ignore", "-q", "--", name],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode
            if status != 0:
                raise RuntimeError("ペルソナの Git 除外が確認できません（既存追跡も確認してください）")
    return home


def configured_backend(existing: dict, backend: str, persona_home: str | None = None, *,
                       vault: str | None = None, wiki_dir: str | None = None) -> dict:
    config = dict(existing)
    if backend == "obsidian":
        if vault:
            config["vault"] = str(Path(vault).expanduser().resolve())
        if wiki_dir:
            config["wiki_dir"] = wiki_dir
        target = resolve_persona_home({**config, "backend": "obsidian"})
        # A backend switch must not strand the old profile or pending observations.
        if existing:
            old = resolve_persona_home(existing)
            if old.resolve() != target.resolve() and old.is_dir() and any(old.iterdir()):
                raise RuntimeError("旧ペルソナがあります。Goalie の「Wiki の移行・保存先変更」で移してください")
        config.update(backend="obsidian", persona_home=str(target))
    elif backend == "folder":
        config.update(backend="folder", persona_home=persona_home or existing.get("persona_home", DEFAULT_PERSONA_HOME))
    else:
        raise RuntimeError("未対応の backend")
    return config


def cmd_config(_args) -> None:
    try:
        config = load_config()
    except RuntimeError as e:
        print(f"[ERROR] {e}", file=sys.stderr)
        sys.exit(1)
    persona_home = resolve_persona_home(config)
    print(f"registry_path : {get_registry_path()}")
    print(f"backend       : {config.get('backend', 'folder')}")
    print(f"persona_home  : {persona_home}")
    print(f"exists        : {persona_home.exists()}")


def cmd_set_config(_args) -> None:
    existing = {}
    try:
        existing = load_config()
    except RuntimeError:
        pass
    print("=== persona-use 設定 ===")
    print(f"保存先: {get_registry_path()} (skill_configs.persona-use)")
    backend = _args.backend or existing.get("backend", "folder")
    value = None
    if backend == "folder":
        current = existing.get("persona_home", DEFAULT_PERSONA_HOME)
        value = input(f"persona_home [{current}]: ").strip() or current
    config = configured_backend(existing, backend, value)
    if backend == "obsidian":
        prepare_persona_home(config)
    save_config(config)
    print(f"\n[OK] 設定を保存しました")
    print(json.dumps({"skill_configs": {SKILL_NAME: config}}, ensure_ascii=False, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(description="persona-use 共通ユーティリティ")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("config", help="現在の設定を表示")
    setting = sub.add_parser("set-config", help="設定を対話的に作成・更新")
    setting.add_argument("--backend", choices=("folder", "obsidian"))
    args = parser.parse_args()
    {"config": cmd_config, "set-config": cmd_set_config}[args.command](args)


if __name__ == "__main__":
    main()
