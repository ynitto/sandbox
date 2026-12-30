"""知識ストアの保存先と派生索引を解決する。"""

import hashlib
import json
import os
import shutil
import stat
from pathlib import Path
import subprocess
import sys


def store_mode(config: dict) -> bool:
    return "backend" in config or "store_root" in config


def _obsidian_config(config: dict, registry: dict) -> dict:
    """自分の設定に vault があればそれだけを使い、無ければ obsidian-use の設定を借りる。"""
    if config.get("vault"):
        return config
    settings = registry.get("skill_configs", {}).get("obsidian-use", {})
    if not isinstance(settings, dict):
        raise RuntimeError("obsidian-use の設定が不正です")
    return {**settings, "wiki_dir": config["wiki_dir"]} if config.get("wiki_dir") else settings


def resolve_backend(config: dict, registry: dict) -> str:
    if "backend" in config:
        backend = config["backend"]
        if backend not in ("folder", "obsidian"):
            raise RuntimeError(f"未対応の backend: {backend}")
        return backend
    if "store_root" in config:
        return "folder"
    obsidian = _obsidian_config(config, registry)
    return "obsidian" if obsidian.get("vault") else "folder"


def resolve_store_root(config: dict, registry: dict) -> Path:
    if resolve_backend(config, registry) == "folder":
        if not config.get("store_root"):
            raise RuntimeError("folder バックエンドには store_root が必要です")
        return Path(config["store_root"]).expanduser().resolve()
    obsidian = _obsidian_config(config, registry)
    if not obsidian.get("vault"):
        raise RuntimeError("vault を設定してください（このスキルの設定、または obsidian-use の設定）")
    if not isinstance(obsidian["vault"], str) or not isinstance(obsidian.get("wiki_dir") or "llm-wiki", str):
        raise RuntimeError("Vault の設定（vault・wiki_dir）が不正です")
    vault = Path(obsidian["vault"]).expanduser()
    folder = Path(obsidian.get("wiki_dir") or "llm-wiki")
    if not vault.is_absolute() or not folder.parts or folder.anchor or ".." in folder.parts:
        raise RuntimeError("Vault の設定（vault・wiki_dir）が不正です")
    root = vault / folder
    if root.resolve() != root:
        raise RuntimeError("Obsidian の記憶保存先にリンクは使えません")
    return root


def notes_dir(config: dict, registry: dict) -> Path:
    return resolve_store_root(config, registry) / "memory"


def index_dir(config: dict, registry: dict, notes: Path) -> Path:
    from memory_utils import REGISTRY_PATH

    root = resolve_store_root(config, registry)
    override = config.get("index_dir") or os.getenv("LTM_USE_INDEX_DIR")
    if override:
        directory = Path(override).expanduser().resolve()
    elif resolve_backend(config, registry) == "folder":
        directory = root.with_name(root.name + ".ltm-index").resolve()
    else:
        key = hashlib.sha1(str(Path(notes).resolve()).encode("utf-8")).hexdigest()[:12]
        directory = (Path(REGISTRY_PATH).parent / ".ltm-use" / "index" / key).resolve()
    if directory.is_relative_to(root):
        raise RuntimeError("ltm-use の索引はストアの外に置いてください")
    return directory



def ensure_private_memory(root: Path, title: str) -> None:
    """Home memories in a Vault are private, not the shared memory repository."""
    memory = root / "memory"
    for path in (root, memory, memory / (title + ".md"), root / ".gitignore", memory / ".gitignore"):
        if path.is_symlink() or (path.exists() and getattr(path.lstat(), "st_reparse_tag", None)
                                 == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0)):
            raise RuntimeError("個人記憶の保存先にリンクは使えません")
    if not title or Path(title).name != title or "/" in title or "\\" in title:
        raise RuntimeError("記憶の題が不正です")
    memory.mkdir(parents=True, exist_ok=True)
    for path, block in ((root / ".gitignore", b"# ltm-use: private home memory\n/memory/\n"),
                        (memory / ".gitignore", b"# ltm-use: private home memory\n/*\n!/.gitignore\n")):
        data = path.read_bytes() if path.is_file() else b""
        if block not in data.replace(b"\r\n", b"\n"):
            with path.open("ab") as stream:
                if data and not data.endswith(b"\n"):
                    stream.write(b"\n")
                stream.write(block)
    if any((p / ".git").exists() for p in (memory, *memory.parents)):
        git = shutil.which("git")
        if not git:
            raise RuntimeError("個人記憶の Git 除外を確認できません")
        for name in {title + ".md", *(p.name for p in memory.glob("*.md"))}:
            code = subprocess.run([git, "-C", str(memory), "check-ignore", "-q", "--", name],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode
            if code != 0:
                raise RuntimeError("個人記憶の Git 除外が確認できません（既存追跡も確認してください）")


def store_process(config: dict, registry: dict, *store_args: str, derived_index: Path | None = None) -> str:
    backend = resolve_backend(config, registry)
    root = resolve_store_root(config, registry)
    command = [sys.executable, str(Path(__file__).with_name("knowledge_store.py")),
               "--backend", backend, "--root", str(root)]
    if backend == "obsidian":
        if store_args and store_args[0] == "put" and ("--kind=memory" in store_args or
                any(arg == "--kind" and value == "memory" for arg, value in zip(store_args, store_args[1:]))):
            title = next((arg.partition("=")[2] for arg in store_args if arg.startswith("--title=")), "")
            if not title and "--title" in store_args:
                pos = store_args.index("--title")
                title = store_args[pos + 1] if pos + 1 < len(store_args) else ""
            ensure_private_memory(root, title)
        command.append("--obsidian-wiki-root")
    elif derived_index is not None:
        command += ["--index-dir", str(derived_index)]
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    result = subprocess.run([*command, *store_args], capture_output=True, encoding="utf-8", env=env)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f"knowledge_store.py: 終了コード {result.returncode}")
    if result.stderr:   # 「読めないノートを飛ばしました」などの知らせを捨てない
        print(result.stderr.strip(), file=sys.stderr)
    return result.stdout


def store_call(config: dict, registry: dict, *store_args: str, derived_index: Path | None = None):
    return json.loads(store_process(config, registry, *store_args, derived_index=derived_index))
