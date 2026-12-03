"""知識ストアの保存先と派生索引を解決する。"""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys


def store_mode(config: dict) -> bool:
    return "backend" in config or "store_root" in config


def resolve_backend(config: dict, registry: dict) -> str:
    if "backend" in config:
        backend = config["backend"]
        if backend not in ("folder", "obsidian"):
            raise RuntimeError(f"未対応の backend: {backend}")
        return backend
    if "store_root" in config:
        return "folder"
    obsidian = registry.get("skill_configs", {}).get("obsidian-use") or {}
    return "obsidian" if obsidian.get("vault") else "folder"


def resolve_store_root(config: dict, registry: dict) -> Path:
    if resolve_backend(config, registry) == "folder":
        if not config.get("store_root"):
            raise RuntimeError("folder バックエンドには store_root が必要です")
        return Path(config["store_root"]).expanduser().resolve()
    obsidian = registry.get("skill_configs", {}).get("obsidian-use") or {}
    if not obsidian.get("vault"):
        raise RuntimeError("obsidian-use の vault を設定してください")
    return (Path(obsidian["vault"]).expanduser() / (obsidian.get("wiki_dir") or "llm-wiki")).resolve()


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


def store_process(config: dict, registry: dict, *store_args: str, derived_index: Path | None = None) -> str:
    backend = resolve_backend(config, registry)
    root = resolve_store_root(config, registry)
    command = [sys.executable, str(Path(__file__).with_name("knowledge_store.py")),
               "--backend", backend, "--root", str(root)]
    if backend == "obsidian":
        command.append("--obsidian-wiki-root")
    elif derived_index is not None:
        command += ["--index-dir", str(derived_index)]
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    result = subprocess.run([*command, *store_args], capture_output=True, encoding="utf-8", env=env)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f"knowledge_store.py: 終了コード {result.returncode}")
    return result.stdout


def store_call(config: dict, registry: dict, *store_args: str, derived_index: Path | None = None):
    return json.loads(store_process(config, registry, *store_args, derived_index=derived_index))
