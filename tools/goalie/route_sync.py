"""Discover descriptive routing metadata beneath the hub's configured roots."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import stat
import unicodedata
from collections import defaultdict
from pathlib import Path

from routines import RoutineError, read_workflow

INDEX_NAME = "routing-index.json"
MAX_DEPTH = 10
MAX_ENTRIES = 10_000
MAX_METADATA_BYTES = 1024 * 1024
SKIP_DIRS = {"node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".tox"}
HEADING = re.compile(r"^ {0,3}#{1,6}[ \t]+(.+?)\s*$")


def settings(data: dict) -> tuple[list[Path], int, str | None]:
    config = data.get("auto_routing", {})
    if not isinstance(config, dict):
        raise ValueError("auto_routing はオブジェクトにしてください")
    roots = config.get("roots", [])
    if not isinstance(roots, list) or any(
        not isinstance(root, str) or "\x00" in root or not Path(root).is_absolute() for root in roots
    ):
        raise ValueError("auto_routing.roots は絶対パスの配列にしてください")
    if not roots:
        return [], 3, None
    depth = config.get("max_depth", 3)
    if type(depth) is not int or not 0 <= depth <= MAX_DEPTH:
        raise ValueError(f"auto_routing.max_depth は 0〜{MAX_DEPTH} の整数にしてください")
    mode = config.get("mode")
    if "mode" in config and mode not in ("result", "issue", "commit"):
        raise ValueError("auto_routing.mode は result、issue、commit のいずれかにしてください")
    return list(dict.fromkeys(Path(root) for root in roots)), depth, mode


def read_index(box: Path) -> dict:
    try:
        data = json.loads((box / INDEX_NAME).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    return data if isinstance(data, dict) and data.get("version") == 1 else {}


def plain_path(path: Path, expected_type) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return expected_type(info.st_mode) and not (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def short_hash(path: Path) -> str:
    return hashlib.sha256(os.fsencode(os.path.normcase(path))).hexdigest()[:10]


def target_slug(root: Path, folder: Path) -> str:
    relative = folder.relative_to(root)
    raw = relative.as_posix() if relative.parts else folder.name
    raw = unicodedata.normalize("NFKC", raw).lower()
    slug = re.sub(r"[^a-z0-9_-]+", "-", raw).strip("-_")[:64]
    return slug if slug and slug != "auto" else f"target-{short_hash(folder)}"


def description(folder: Path, machine_names: list[str], conflicts: list[str]) -> str:
    for filename in ("goal.md", "README.md"):
        path = folder / filename
        try:
            if not plain_path(path, stat.S_ISREG):
                continue
            with path.open("rb") as source:
                raw = source.read(MAX_METADATA_BYTES + 1)
            if len(raw) > MAX_METADATA_BYTES:
                conflicts.append(f"見出しファイルがサイズ上限 {MAX_METADATA_BYTES} バイトを超えています: {path}")
                continue
            with io.StringIO(raw.decode("utf-8-sig"), newline=None) as content:
                previous = ""
                fence = ""
                for line in content:
                    marker = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
                    if marker:
                        if not fence:
                            fence = marker[1]
                        elif marker[1].startswith(fence) and not line[marker.end():].strip():
                            fence = ""
                        previous = ""
                    elif not fence:
                        heading = HEADING.match(line)
                        if heading:
                            return re.sub(r"[ \t]+#+$", "", heading[1]).strip()[:300]
                        if previous and re.fullmatch(r" {0,3}(=+|-+)\s*", line):
                            return previous[:300]
                        previous = line.strip()
        except (OSError, UnicodeError):
            conflicts.append(f"見出しを読めません: {path}")
    return "、".join(machine_names)[:300]


class Scan:
    def __init__(self, hub: Path, max_depth: int):
        self.hub = hub
        self.max_depth = max_depth
        self.entries = 0
        self.truncated = False
        self.conflicts: list[str] = []
        self.targets: dict[Path, dict] = {}
        self.machines: list[dict] = []
        self.skills: dict[Path, bool] = {}
        self.artifacts: set[Path] = set()
        self.knowledge: set[Path] = set()
        self.visited: set[Path] = set()

    def count_entry(self) -> bool:
        if self.entries >= MAX_ENTRIES:
            self.truncated = True
            return False
        self.entries += 1
        return True

    def subdirs(self, folder: Path) -> list[Path]:
        children = []
        with os.scandir(folder) as entries:
            for entry in entries:
                if not self.count_entry():
                    break
                if entry.is_dir(follow_symlinks=False):
                    path = Path(entry.path)
                    if plain_path(path, stat.S_ISDIR):
                        children.append(path)
        return sorted(children)

    def visit(self, root: Path, folder: Path, depth: int = 0) -> None:
        if self.truncated or folder in self.visited:
            return
        self.visited.add(folder)
        if folder.name == ".github":
            # Only the standard skills location is traversed under .github.
            skills = folder / "skills"
            if depth < self.max_depth and self.count_entry() and plain_path(skills, stat.S_ISDIR):
                self.visit(root, skills, depth + 1)
            return
        if folder.name == "artifacts":
            self.artifacts.add(folder)
        if folder.name == "knowledge":
            self.knowledge.add(folder)
        if plain_path(folder / "SKILL.md", stat.S_ISREG):
            self.skills[folder.parent] = self.skills.get(folder.parent, False) or folder.name == "statemachine-use"
        machine_names = self.scan_machines(folder)
        has_state = (plain_path(folder / ".goalie", stat.S_ISDIR)
                     and plain_path(folder / ".goalie" / "state.json", stat.S_ISREG))
        if folder != self.hub and (machine_names or has_state or plain_path(folder / "goal.md", stat.S_ISREG)):
            self.targets[folder] = {
                "slug": target_slug(root, folder),
                "description": description(folder, machine_names, self.conflicts),
            }
        if depth == self.max_depth or self.truncated:
            return
        for child in self.subdirs(folder):
            if child.name == ".github" or (not child.name.startswith(".") and child.name.lower() not in SKIP_DIRS):
                self.visit(root, child, depth + 1)

    def scan_machines(self, folder: Path) -> list[str]:
        store = folder / ".statemachine"
        if not plain_path(store, stat.S_ISDIR):
            return []
        names = []
        for machine in self.subdirs(store):
            if machine.name.startswith(".") or machine.name.lower() in SKIP_DIRS:
                continue
            if not plain_path(machine / "workflow.yaml", stat.S_ISREG):
                continue
            names.append(machine.name)
            try:
                workflow = read_workflow(machine, max_bytes=MAX_METADATA_BYTES)
                inputs = workflow.get("inputs")
                if not workflow or (inputs is not None and not isinstance(inputs, dict)):
                    raise ValueError("workflow と inputs はマッピングにしてください")
                metadata = {
                    "qualified_name": f"{folder.name or 'root'}/{machine.name}",
                    "name": machine.name,
                    "folder": str(folder),
                    "path": str(machine),
                    "title": str(workflow.get("title") or workflow.get("name") or machine.name),
                    "description": str(workflow.get("description") or ""),
                    "inputs": inputs or {},
                }
                # Reject YAML-only values before adding metadata to the JSON index.
                json.dumps(metadata, ensure_ascii=False, allow_nan=False).encode("utf-8")
            except (RoutineError, ValueError, TypeError, RecursionError) as error:
                self.conflicts.append(f"workflow を索引化できません: {machine}: {error}")
                continue
            self.machines.append(metadata)
        return names

    def discover(self, roots: list[Path]) -> dict:
        normalized_roots: dict[str, Path] = {}
        for root in roots:
            try:
                resolved = root.resolve(strict=True)
            except (OSError, RuntimeError) as error:
                self.conflicts.append(f"探索ルートを読めません: {root}: {error}")
                continue
            normalized_roots.setdefault(os.path.normcase(resolved), resolved)
        # Visit nested roots first so their independent depth budgets are honored.
        for root in sorted(normalized_roots.values(), key=lambda path: (-len(path.parts), path)):
            if not self.count_entry():
                break
            if not all(plain_path(part, stat.S_ISDIR) for part in (*reversed(root.parents), root)):
                self.conflicts.append(f"探索ルートを読めません（通常のフォルダが必要です）: {root}")
                continue
            self.visit(root, root)
        if self.truncated:
            self.conflicts.append(f"探索件数の上限 {MAX_ENTRIES} に達したため打ち切りました")
        by_name = defaultdict(list)
        by_qualified_name = defaultdict(list)
        for machine in self.machines:
            by_name[machine["name"]].append(machine)
            by_qualified_name[machine["qualified_name"]].append(machine)
        for name, machines in by_name.items():
            if len(machines) > 1:
                folders = "、".join(sorted(machine["folder"] for machine in machines))
                self.conflicts.append(f"同名のステートマシン {name}: {folders}")
        for machines in by_qualified_name.values():
            if len(machines) > 1:
                for machine in machines:
                    folder = Path(machine["folder"])
                    machine["qualified_name"] = f"{folder.name}-{short_hash(folder)}/{machine['name']}"
        return {
            "version": 1,
            "roots": [str(root) for root in normalized_roots.values()],
            "machines": sorted(self.machines, key=lambda item: (item["qualified_name"], item["folder"])),
            "skills_dirs": [
                {"dir": str(folder), "has_statemachine_use": self.skills[folder]} for folder in sorted(self.skills)
            ],
            "artifact_dirs": [str(folder) for folder in sorted(self.artifacts)],
            "knowledge_dirs": [str(folder) for folder in sorted(self.knowledge)],
            "conflicts": self.conflicts,
        }
