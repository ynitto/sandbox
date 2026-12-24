"""Copy an existing Wiki to a new Vault folder, then switch its consumers together.

The originals are deliberately retained. A cutover journal blocks scheduled
processing until either every setting is switched or the settings are restored.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass, replace
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import uuid

import intake
import intake_archive
import layout
import runner

MARKER = Path(".goalie/wiki-migration.json")
LOCK = Path(".goalie/wiki-migration.lock")
CONFIG = Path(".goalie/config/goalie.json")
SETUP = Path(".copilot-jobs/setup-state.json")
AGENTS = (".copilot", ".kiro")
LEGACY = {
    ("wiki", "atoms"): "atom", ("wiki", "topics"): "topic",
    ("knowledge",): "atom", ("projects",): "memo", ("envs",): "memo",
}
SKIP = {".git", ".obsidian", "__pycache__", "graphify-out", ".knowledge-index", ".memory-index.json", ".memory-corpus.json", ".memory-embeddings.json"}
KINDS = {"atom", "topic", "memory", "memo", "shared", "persona"}
# Only replace the known unchanged legacy scripts; custom skills are retained.
LTM_UPGRADE = (b"def ensure_private_memory", "26494bffada02fc7c94edb5ac8c132f1277b981617c8fab626c0f4067d6e5803")
PERSONA_UPGRADES = {
    "persona_utils.py": (b"def prepare_persona_home", "5f4ac97aec73b36a1f64793272b1c67f05ac8962e1b7446e635c3fe99fce0dc3"),
    "init_persona.py": (b"--backend", "c53e8f8f97f6077a45889d28c2212fb4691a61137b3f9583313d49bd3db1f631"),
    "update_persona.py": (b"prepare_persona_home", "7627b90b3aea8e9c11a13c71ba8585a3574799079cc528eebffe7908444d9e77"),
}



def marker(hub):
    return hub / MARKER


def active(hub):
    return marker(hub).exists() or marker(hub).is_symlink()


def require_idle(hub):
    if active(hub):
        raise ValueError("Wiki の移行中です。ウィザードの「Wiki の移行・保存先変更」で設定を復元してください")


def safe(path: Path, kind=None):
    """Reject links/junctions even on an ancestor; no silent resolve through them."""
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError(f"絶対パスが必要です: {path}")
    for p in reversed((path, *path.parents)):
        if p.exists() or p.is_symlink():
            runner.artifact_stat(p, kind if p == path and kind else
                                 (stat.S_ISDIR if p != path else lambda m: stat.S_ISREG(m) or stat.S_ISDIR(m)))
    return path


def read_bytes(path):
    safe(path, stat.S_ISREG)
    return path.read_bytes() if path.exists() else None


def object_at(path, default=None):
    raw = read_bytes(path)
    if raw is None:
        if default is None:
            raise ValueError(f"設定がありません: {path}")
        return default
    data = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError(f"JSON オブジェクトが必要です: {path}")
    return data


def json_bytes(data):
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def current_root(config, obsidian, *, wiki=True):
    if not isinstance(config, dict):
        raise ValueError("スキル設定が不正です")
    path = config.get("store_root") if config.get("backend") != "obsidian" else None
    if not path and wiki and config.get("backend") != "obsidian":
        path = config.get("wiki_root")
    if path:
        path = Path(path).expanduser()
        return safe(path, stat.S_ISDIR)
    if config.get("backend") == "obsidian" or (wiki and not config):
        if obsidian.get("vault"):
            vault = Path(obsidian["vault"]).expanduser()
            folder = Path(obsidian.get("wiki_dir") or "llm-wiki")
            if folder.anchor or ".." in folder.parts:
                raise ValueError("Wiki の相対フォルダ設定が不正です")
            return safe(vault / folder, stat.S_ISDIR)
    return None


@dataclass
class Context:
    hub: Path
    home: Path
    vault: Path
    roots: list[Path]
    archive_root: Path | None
    config: dict
    registries: dict
    personal: dict[Path, str]


def discover(hub: Path, home: Path) -> Context:
    safe(hub, stat.S_ISDIR)
    if not (hub / ".goalie").is_dir():
        raise ValueError("ハブの .goalie がありません")
    if layout.migrating(hub):
        raise ValueError(".goalie の配置移行を先に完了してください")
    config = object_at(hub / CONFIG)
    section = config.get("intake", {})
    if not isinstance(section, dict):
        raise ValueError("goalie.json の intake が不正です")
    vault_config = object_at(layout.place(hub, "obsidian.json"), {})
    vault = Path(vault_config["vault"]).expanduser() if vault_config.get("vault") else None
    registries, roots, personal = {}, [], {}
    archive_root = safe(Path(section["wiki"]).expanduser(), stat.S_ISDIR) if section.get("wiki") else None
    if archive_root:
        roots.append(archive_root)
    for agent in AGENTS:
        path = home / agent / "skill-registry.json"
        registry = object_at(path, {})
        skills = registry.get("skill_configs", {})
        if not isinstance(skills, dict):
            raise ValueError("skill_configs が不正です")
        obsidian = skills.get("obsidian-use", {})
        if not isinstance(obsidian, dict):
            raise ValueError("skill_configs が不正です")
        if vault is None and obsidian.get("vault"):
            vault = Path(obsidian["vault"]).expanduser()
        if obsidian.get("vault") and vault != Path(obsidian["vault"]).expanduser():
            raise ValueError("エージェントと Goalie の Vault が異なります。誤移行を防ぐため先に確認してください")
        if wiki_root := current_root(skills.get("wiki-use", {}), obsidian):
            roots.append(wiki_root)
        if obsidian.get("vault"):
            roots.append(current_root({"backend": "obsidian"}, obsidian))
        persona = skills.get("persona-use", {})
        if not isinstance(persona, dict):
            raise ValueError("persona-use の設定が不正です")
        if persona.get("backend") == "obsidian" and obsidian.get("vault"):
            persona_root = current_root({"backend": "obsidian"}, obsidian) / "private/persona"
        else:
            value = persona.get("persona_home")
            persona_root = Path(value).expanduser() if isinstance(value, str) and value else home / agent / "persona"
        if not persona_root.is_absolute():
            raise ValueError("旧 persona_home の絶対パスを確認してください")
        if persona_root.is_dir():
            personal[safe(persona_root, stat.S_ISDIR)] = "persona"
        ltm = skills.get("ltm-use", {})
        if not isinstance(ltm, dict):
            raise ValueError("ltm-use の設定が不正です")
        if ltm.get("backend") not in (None, "obsidian", "folder"):
            raise ValueError("未対応の LTM backend。既存の記憶を誤移行しないよう停止します")
        ltm_root = current_root(ltm, obsidian, wiki=False)
        if ltm_root and (ltm_root / "memory").is_dir():
            personal[safe(ltm_root / "memory", stat.S_ISDIR)] = "memory"
        if ltm_root is None:
            legacy_home = home / agent / "memory/home"
            if legacy_home.is_dir():
                personal[safe(legacy_home, stat.S_ISDIR)] = "legacy-memory"
        registries[path] = registry
    if vault is None:
        raise ValueError("Obsidian Vault を先に設定してください")
    safe(vault, stat.S_ISDIR)
    if not vault.is_dir():
        raise ValueError("設定された Vault がありません")
    # A configured but not-yet-created archive directory contains no data.
    roots = list(dict.fromkeys(p for p in roots if p and p.is_dir()))
    if not roots:
        raise ValueError("移行元の Wiki がありません")
    for i, root in enumerate(roots):
        if root == vault or root.is_relative_to(hub / ".goalie") or any(
                other.is_relative_to(root) or root.is_relative_to(other) for other in roots[i+1:]):
            raise ValueError("移行元が重なっています。Vault 全体やハブの管理領域は移しません")
    for path in personal:
        if any(place.is_relative_to(path) for place in (vault, hub, home)) or any(
                root == path or root.is_relative_to(path) for root in roots):
            raise ValueError("ペルソナまたは記憶の保存先が Wiki 全体を含みます")
        if not any(path.is_relative_to(root) for root in roots):
            roots.append(path)
    return Context(hub, home, vault, roots, archive_root, config, registries, personal)


def destination(ctx, value):
    folder = Path(value)
    if (not folder.parts or folder.anchor or any(p.startswith(".") or re.search(r'[<>:"|?*\x00-\x1f]', p)
                                                 or p.endswith((" ", ".")) for p in folder.parts)
            or "agent" in folder.parts[:1]):
        raise ValueError("Vault 内の Wiki の相対フォルダを指定してください（agent/ は不可）")
    target = safe(ctx.vault / folder, stat.S_ISDIR)
    for source in ctx.roots:
        if source != target and (source.is_relative_to(target) or target.is_relative_to(source)):
            raise ValueError("Wiki が入れ子になる保存先は指定できません")
    root = intake.read_root(ctx.hub)
    if target.is_relative_to(ctx.hub / ".goalie") or target.is_relative_to(ctx.hub / ".copilot-jobs"):
        raise ValueError("ハブの管理領域は Wiki にできません")
    if (target / ".git").exists() or (target / ".obsidian").exists():
        raise ValueError("移行先は別のリポジトリや Vault にできません")
    if root and (target.is_relative_to(root) or root.is_relative_to(target)):
        raise ValueError("情報インテークと Wiki の保存先は重ねられません")
    if any(part.lower().startswith("onedrive") for part in target.parts):
        raise ValueError("OneDrive 内への移行はできません")
    return target


def walk(root):
    for folder, dirs, files in os.walk(root, followlinks=False):
        parent = Path(folder)
        dirs[:] = sorted(name for name in dirs if name not in SKIP)
        for name in dirs:
            safe(parent / name, stat.S_ISDIR)
        for name in sorted(files):
            if name in SKIP:
                continue
            path = safe(parent / name, stat.S_ISREG)
            yield path, path.relative_to(root)



def ignored_files(root, files):
    git = intake.git_for(root)
    if not git or not files:
        return set()
    raw = b"".join(os.fsencode(str(relative)) + b"\0" for _, relative in files)
    result = subprocess.run([git, "-C", str(root), "check-ignore", "-z", "--stdin"],
                            input=raw, capture_output=True, check=False)
    if result.returncode not in (0, 1):
        raise ValueError("元の Git 除外を確認できません")
    return {Path(os.fsdecode(value)) for value in result.stdout.split(b"\0") if value}


def file_hash(path):
    info = runner.artifact_stat(path, stat.S_ISREG)
    return runner.source_digest(path, info, info.st_size)[1]


def helpers():
    # Same conversion and link-rewriting routines as the shipped Wiki skill.
    scripts = Path(__file__).resolve().parents[2] / ".github/skills/wiki-use/scripts"
    if not scripts.is_dir():
        raise ValueError("リポジトリの .github/skills/wiki-use も取得して実行してください")
    sys.path.insert(0, str(scripts))
    try:
        import wiki_migrate
        import knowledge_store
        return wiki_migrate, knowledge_store
    finally:
        sys.path.remove(str(scripts))


def source_location(relative, text, patterns, *, share):
    """Known legacy chat locations must never be re-published in a shared tree."""
    parts = relative.parts
    if parts[0] != "sources":
        return relative
    low = [p.casefold() for p in parts]
    fields = intake.parse_frontmatter(text)[0] if text is not None else {}
    source = str(fields.get("source", ""))
    channel = str(fields.get("channel", ""))
    thread = str(fields.get("external_id", fields.get("thread_id", "")))
    private = (not share or fields.get("type") == "teams-chat" or intake.private_chat(source, channel)
               or (source.casefold() == "teams" and thread.startswith("chat-"))
               or ("teams" in low and any(p == "chat" or p.startswith("teams_chat") for p in low)))
    if fields.get("archived_by") == "goalie" and source:
        private = private or not intake_archive.is_shared(
            {"source": source, "channel": channel, "thread": thread, "kind": fields.get("type", ""),
             "folder": relative.parent.as_posix()}, patterns)
    return Path("private") / relative if private else relative


def normalized(relative, data, path, knowledge):
    """Keep modern and raw files unchanged; normalize only known legacy note folders."""
    parts = relative.parts
    if parts[:2] == ("wiki", "meta"):
        return Path("meta", *parts[2:]), data
    if relative == Path("log.md"):
        return Path("meta/log.md"), data
    for prefix, kind in LEGACY.items():
        if parts[:len(prefix)] != prefix:
            continue
        if relative.suffix.lower() != ".md":
            return relative, data  # attachments and arbitrary binary files stay at their old paths
        source = "wiki" if prefix[0] == "wiki" else "obsidian"
        converted = knowledge.convert(path, source)
        meta, body = knowledge.parse_note(converted)
        # Preserve valid explicit kinds and distinguish older project/env memo notes.
        meta["kind"] = kind if meta.get("kind") not in KINDS or source == "wiki" else meta["kind"]
        title = meta.get("title")
        if not isinstance(title, str) or not title or title.strip() != title or title in {".", ".."} or re.search(r'[<>:"/\\|?*\x00-\x1f]', title):
            raise ValueError("移行先のノート名が不正です")
        dest = Path(meta["kind"], title + ".md")
        return dest, knowledge.render_note(meta, body).encode("utf-8")
    if len(parts) >= 2 and parts[0] in KINDS and relative.suffix.lower() == ".md":
        # An older v2 note may predate the common kind field.
        meta, body = knowledge.parse_note(data.decode("utf-8-sig"))
        if not meta.get("kind"):
            meta["kind"] = parts[0]
            return relative, knowledge.render_note(meta, body).encode("utf-8")
    return relative, data


def legacy_memory(text, knowledge):
    meta, _ = knowledge.parse_note(text)
    return meta.get("kind") != "memory" and bool(meta.get("id") and meta.get("status"))


def build(ctx, target, stage, *, share):
    migrate, knowledge = helpers()
    patterns = intake_archive.archive_shared(ctx.hub)
    original = {}
    mapping = {}
    entries = {}
    legacy_notes = set()
    folded = {}
    variants = {}
    must_ignore = set()
    for source in ctx.roots:
        files = list(walk(source))
        ignored = ignored_files(source, files)
        for file, relative in files:
            role = next(((kind, file.relative_to(path)) for path, kind in ctx.personal.items()
                         if file.is_relative_to(path)), None)
            if role is None and relative.parts[0] in {"persona", "memory"}:
                role = (relative.parts[0], Path(*relative.parts[1:]))
            # Copy attachments and other opaque files by streaming; only Markdown,
            # Base/ignore metadata needs to be materialized for transformations.
            info = runner.artifact_stat(file, stat.S_ISREG)
            if relative.suffix.lower() != ".md" and relative.name not in {".gitignore", "index.base"}:
                dest = (Path("private/persona" if role[0] == "persona" else "memory") / role[1]
                        if role else source_location(relative, None, patterns, share=share))
                if dest.parts[:2] == ("wiki", "meta"):
                    dest = Path("meta", *dest.parts[2:])
                key = dest.as_posix().casefold()
                if key in folded and folded[key] != dest:
                    raise ValueError("大文字小文字だけが違う移行先が衝突しています")
                folded[key] = dest
                output = stage / dest
                if relative in ignored:
                    must_ignore.add(dest)
                if dest in entries:
                    sha = file_hash(file)
                    if entries[dest] != sha:
                        raise ValueError(f"移行先で内容が衝突しています（上書きしません）: {dest}")
                else:
                    output.parent.mkdir(parents=True, exist_ok=True)
                    with output.open("xb") as stream:
                        _, sha = runner.source_digest(file, info, info.st_size, stream)
                    entries[dest] = sha
                original[file] = sha
                mapping[(source, relative)] = dest
                continue
            # Copy through a checked descriptor. Source hashes are rechecked before cutover.
            with tempfile.TemporaryFile() as tmp:
                _, sha = runner.source_digest(file, info, info.st_size, tmp)
                tmp.seek(0)
                data = tmp.read()
            original[file] = sha
            md = data.decode("utf-8-sig") if relative.suffix.lower() == ".md" else None
            dest = source_location(relative, md, patterns, share=share)
            if role:
                kind, relpath = role
                if kind == "persona":
                    dest = Path("private/persona") / relpath
                elif kind == "legacy-memory" and md is not None or (
                        kind == "memory" and md is not None and legacy_memory(md, knowledge)):
                    data = knowledge.convert(file, "ltm").encode("utf-8")
                    meta, _ = knowledge.parse_note(data.decode("utf-8"))
                    title = meta.get("title")
                    if not isinstance(title, str) or not title or title.strip() != title or title in {".", ".."} or re.search(r'[<>:"/\|?*\x00-\x1f]', title):
                        raise ValueError("旧 LTM の題を移行先のファイル名にできません")
                    dest = Path("memory", title + ".md")
                else:
                    dest = Path("memory") / relpath
            if not role and dest == relative and dest.parts[0] not in {"private", "sources"}:
                dest, data = normalized(relative, data, file, knowledge)
                if dest != relative and dest.suffix.lower() == ".md" and dest.parts[0] in KINDS:
                    legacy_notes.add(dest)
            if relative in ignored:
                must_ignore.add(dest)
            if dest.parts[0] in {".git", ".obsidian"} or dest.anchor or ".." in dest.parts:
                raise ValueError("移行先に不正なパスがあります")
            key = dest.as_posix().casefold()
            if key in folded and folded[key] != dest:
                raise ValueError("大文字小文字だけが違う移行先が衝突しています")
            folded[key] = dest
            output = stage / dest
            changed = entries.get(dest)
            if changed is not None and changed != digest(data):
                if dest.name == ".gitignore":
                    previous = output.read_bytes()
                    if previous.rstrip(b"\r\n") in data and previous:
                        pass
                    elif data.rstrip(b"\r\n") in previous:
                        data = previous
                    else:
                        data = previous.rstrip(b"\r\n") + b"\n" + data
                    output.write_bytes(data)
                elif dest.suffix.lower() == ".md" and dest.parts[0] in KINDS | {"meta"}:
                    # An earlier interrupted copy may already have rewritten the
                    # same old link. Compare both after the common migration.
                    variants.setdefault(dest, []).append(data)
                    mapping[(source, relative)] = dest
                    continue
                else:
                    raise ValueError(f"移行先で内容が衝突しています（上書きしません）: {dest}")
            output.parent.mkdir(parents=True, exist_ok=True)
            if changed is None:
                output.write_bytes(data)
            entries[dest] = digest(data)
            mapping[(source, relative)] = dest
    # Qualified old wikilinks and uniquely identifiable old filenames are
    # redirected in the copied Wiki only, never in raw/archive notes.
    renamed, stems = {}, {}
    for (source, old), new in mapping.items():
        if new.parts[0] in KINDS and old.suffix.lower() == ".md":
            stems.setdefault(old.stem, set()).add(new.stem)
        if old == new or new not in legacy_notes:
            continue
        original_key = old.with_suffix("").as_posix()
        title = new.stem
        renamed.setdefault(original_key, set()).add(title)
        if source.is_relative_to(ctx.vault):
            renamed.setdefault((source.relative_to(ctx.vault) / old).with_suffix("").as_posix(), set()).add(title)
    if any(len(choices) > 1 for choices in renamed.values()):
        raise ValueError("旧Wikiの同じパスが複数の題を指しています。統合先を決めてください")
    def replace(match):
        name, suffix = match.groups()
        name = name.strip().replace("\\", "/").removesuffix(".md")
        choices = renamed.get(name) or (stems.get(name) if "/" not in name else None)
        return f"[[{next(iter(choices))}{suffix}]]" if choices and len(choices) == 1 else match.group()
    raw_paths = {}
    for (source, old), new in mapping.items():
        if old != new and old.parts[0] == "sources":
            raw_paths.setdefault(old.as_posix(), set()).add(new.as_posix())
            raw_paths.setdefault((source / old).as_posix(), set()).add(new.as_posix())
    def rewrite(relative, text):
        updated = migrate.rewrite_links(text, replace) if renamed else text
        if raw_paths and relative.parts[0] in KINDS:
            meta, body = knowledge.parse_note(updated)
            refs = meta.get("sources")
            if isinstance(refs, list):
                moved = [next(iter(raw_paths[ref])) if isinstance(ref, str) and len(raw_paths.get(ref, ())) == 1
                         else ref for ref in refs]
                if moved != refs:
                    meta["sources"] = moved
                    updated = knowledge.render_note(meta, body)
        return updated
    for relative in list(entries):
        if relative.suffix.lower() != ".md" or relative.parts[0] not in KINDS | {"meta"} and relative != Path("index.md"):
            continue
        path = stage / relative
        text = path.read_text(encoding="utf-8-sig")
        updated = rewrite(relative, text)
        # read_text uses universal newlines; normalize the comparison copies
        # too, without changing the original files or the chosen note bytes.
        if any(rewrite(relative, data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")) != updated
               for data in variants.get(relative, [])):
            raise ValueError(f"移行先で内容が衝突しています（上書きしません）: {relative}")
        if updated != text:
            path.write_bytes(updated.encode("utf-8"))
            entries[relative] = file_hash(path)
    # Preserve handwritten ignore rules, then add Goalie's private boundary.
    intake.ensure_gitignore(stage, intake.WIKI_IGNORE)
    intake.ensure_gitignore(stage / "private", intake.INBOX_IGNORE)
    intake.ensure_gitignore(stage / "memory", intake.INBOX_IGNORE)
    intake.ensure_gitignore(stage / "private/persona", intake.INBOX_IGNORE)
    for p in (Path(".gitignore"), Path("private/.gitignore"), Path("memory/.gitignore"), Path("private/persona/.gitignore")):
        entries[p] = file_hash(stage / p)
    base = Path("index.base")
    new = target.relative_to(ctx.vault).as_posix()
    if (stage / base).is_file():
        text = (stage / base).read_text(encoding="utf-8-sig")
        for root in ctx.roots:
            if root.is_relative_to(ctx.vault):
                old = root.relative_to(ctx.vault).as_posix()
                for previous, current in (("wiki/atoms", "atom"), ("wiki/topics", "topic"),
                                          ("knowledge", "atom"), ("projects", "memo"), ("envs", "memo")):
                    if (root / previous).is_dir():
                        text = text.replace(f'file.inFolder("{old}/{previous}")',
                                            f'file.inFolder("{new}/{current}")')
                text = text.replace(f'file.inFolder("{old}/', f'file.inFolder("{new}/').replace(
                    f'file.inFolder("{old}")', f'file.inFolder("{new}")')
    else:
        expression = ("file.inFolder(" + json.dumps(new, ensure_ascii=False) + ")").replace("'", "''")
        text = ("filters:\n  and:\n    - '" + expression + "'\n    - 'file.ext == \"md\"'\n"
                "views:\n  - type: table\n    name: Wiki\n    order:\n"
                "      - file.name\n      - kind\n      - summary\n      - updated\n"
                "    sort:\n      - property: file.mtime\n        direction: DESC\n")
    (stage / base).write_bytes(text.encode("utf-8"))
    entries[base] = file_hash(stage / base)
    return entries, original, mapping, must_ignore


def changes_for(ctx, target, mapping, *, share=True):
    changes = {}
    old_config = read_bytes(ctx.hub / CONFIG)
    config = object_at(ctx.hub / CONFIG)
    if config != ctx.config:
        raise ValueError("Goalie の設定が変わりました。最初から確認してください")
    config.setdefault("intake", {})["wiki"] = target.as_posix()
    if not share:
        config["intake"]["archive_shared"] = []
        config["intake"].pop("archive_shared_confirmed", None)
    changes[ctx.hub / CONFIG] = (old_config, json_bytes(config))
    wiki_dir = target.relative_to(ctx.vault).as_posix()
    # Only clients configured by Goalie. Preserve independent LTM stores.
    for path, registry in ctx.registries.items():
        before = read_bytes(path)
        fresh = object_at(path, {})
        if fresh != registry:
            raise ValueError("スキルの設定が変わりました。最初から確認してください")
        registry = fresh
        skills = registry.setdefault("skill_configs", {})
        obsidian = skills.setdefault("obsidian-use", {})
        obsidian.update(vault=str(ctx.vault), vault_name=ctx.vault.name, wiki_dir=wiki_dir)
        wiki = skills.setdefault("wiki-use", {})
        wiki.pop("wiki_root", None)
        wiki.pop("store_root", None)
        wiki["backend"] = "obsidian"
        persona = skills.setdefault("persona-use", {})
        persona.update(backend="obsidian", persona_home=str(target / "private/persona"))
        ltm = skills.setdefault("ltm-use", {})
        ltm.pop("store_root", None)
        # Derived index is rebuilt against the new Vault, never carried over.
        ltm.pop("index_dir", None)
        ltm["backend"] = "obsidian"
        changes[path] = (before, json_bytes(registry))
        scripts = path.parent / "skills/persona-use/scripts"
        source_scripts = Path(__file__).resolve().parents[2] / ".github/skills/persona-use/scripts"
        if scripts.is_dir():
            utility = read_bytes(scripts / "persona_utils.py")
            flag, baseline = PERSONA_UPGRADES["persona_utils.py"]
            compatible = utility is not None and (flag in utility or
                         digest(utility.replace(b"\r\n", b"\n")) == baseline)
            if compatible:
                for name, (_, old_digest) in PERSONA_UPGRADES.items():
                    installed = scripts / name
                    before_script = read_bytes(installed)
                    if before_script is not None and digest(before_script.replace(b"\r\n", b"\n")) == old_digest:
                        changes[installed] = (before_script, (source_scripts / name).read_bytes())
        ltm_script = path.parent / "skills/ltm-use/scripts/store_backend.py"
        before_ltm = read_bytes(ltm_script)
        if before_ltm is not None and digest(before_ltm.replace(b"\r\n", b"\n")) == LTM_UPGRADE[1]:
            changes[ltm_script] = (before_ltm, (source_scripts.parents[1] / "ltm-use/scripts/store_backend.py").read_bytes())
    setup = ctx.hub / SETUP
    before_setup = read_bytes(setup)
    data = object_at(setup, {})
    data.setdefault("settings", {}).update(obsidian_wiki_dir=wiki_dir, intake_wiki=str(target))
    if not share:
        data["settings"]["archive_shared"] = []
    generated = data.get("generated", {})
    if isinstance(generated, dict) and old_config is not None:
        before = old_config.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
        key = str(ctx.hub / CONFIG)
        if generated.get(key) == digest(before.encode("utf-8")):
            generated[key] = digest(changes[ctx.hub / CONFIG][1])
    changes[setup] = (before_setup, json_bytes(data))
    receipt = layout.at(ctx.hub, intake_archive.STATE)
    if receipt.exists():
        before_receipt = read_bytes(receipt)
        ledger = intake_archive.load_state(ctx.hub)
        for row in ledger.get("archived", {}).values():
            if not isinstance(row, dict) or not isinstance(row.get("note"), str):
                continue
            old = Path(row["note"])
            if old.anchor or ".." in old.parts:
                raise ValueError("原文アーカイブ台帳のパスが不正です")
            dest = mapping.get((ctx.archive_root, old))
            if dest is not None:
                row["note"] = dest.as_posix()
        changes[receipt] = (before_receipt, json_bytes(ledger))
    return changes


def allowed_settings(hub, home):
    return {hub / CONFIG, hub / SETUP, layout.at(hub, intake_archive.STATE),
            *(home / agent / "skill-registry.json" for agent in AGENTS),
            *(home / agent / "skills/persona-use/scripts" / name for agent in AGENTS for name in PERSONA_UPGRADES),
            *(home / agent / "skills/ltm-use/scripts/store_backend.py" for agent in AGENTS)}


def encode(raw):
    return None if raw is None else base64.b64encode(raw).decode("ascii")


def decode(raw):
    return None if raw is None else base64.b64decode(raw, validate=True)


def restore_settings(hub, home, state):
    allowed = allowed_settings(hub, home)
    rows = state.get("settings")
    if not isinstance(rows, list):
        raise ValueError("移行台帳が不正です")
    if len({row.get("path") for row in rows}) != len(rows):
        raise ValueError("移行台帳の設定が重複しています")
    for row in rows:
        path = Path(row["path"])
        if path not in allowed or read_bytes(path) not in (decode(row["before"]), decode(row["after"])):
            raise ValueError("移行後に設定が変更されました。上書きせず台帳を残します")
    for row in reversed(rows):
        path = Path(row["path"])
        before = decode(row["before"])
        if before is None:
            path.unlink(missing_ok=True)
        elif read_bytes(path) != before:
            intake._atomic_write(path, before)


def snapshot(root):
    return {p.as_posix(): file_hash(f) for f, p in walk(root)}


def restore_destination(state):
    """Recover an existing destination without deleting a partial new Wiki."""
    if not state.get("backup"):
        return
    target, backup, vault = (Path(state[name]) for name in ("target", "backup", "vault"))
    root = vault / ".goalie-wiki-backups"
    if (not target.is_relative_to(vault) or target == vault or not backup.is_relative_to(root)
            or backup.name != "old" or len(backup.relative_to(root).parts) != 2):
        raise ValueError("移行台帳の保存先が不正です")
    safe(target, stat.S_ISDIR)
    safe(backup, stat.S_ISDIR)
    if not backup.exists():
        if target.is_dir() and snapshot(target) == state["old_destination"]:
            return  # journal was written, but rename had not occurred (or it was restored)
        raise ValueError("旧移行先の控えがありません。移行台帳を残します")
    intake.verify_private_git_path(backup)
    if snapshot(backup) != state["old_destination"]:
        raise ValueError("旧移行先の控えが変化しています")
    if target.exists():
        seen = snapshot(target)
        if any(state["new_destination"].get(p) != value and not Path(p).name.startswith(".goalie-wiki-")
               for p, value in seen.items()):
            raise ValueError("移行先に新たな変更があります。両方を残して停止します")
        failed = backup.parent / ("partial-" + uuid.uuid4().hex)
        intake.verify_private_git_path(failed)
        target.rename(failed)
    if target.exists():
        raise ValueError("復元先が既に存在します")
    backup.rename(target)


def rollback(hub, home):
    safe(hub / LOCK, stat.S_ISREG)
    with runner.result_export_lock(hub / LOCK):
        if any(layout.lock_held(hub / ".goalie" / name) for name in layout.LOCKS
               if (hub / ".goalie" / name).exists()):
            raise ValueError("実行中の処理を止めてください")
        state = object_at(marker(hub))
        if state.get("version") != 1:
            raise ValueError("移行台帳の版が不正です")
        if state.get("backup"):
            vault = object_at(layout.place(hub, "obsidian.json"), {}).get("vault")
            if not vault or Path(vault) != Path(state.get("vault", "")):
                raise ValueError("移行台帳の Vault が設定と一致しません")
        restore_settings(hub, home, state)
        restore_destination(state)
        marker(hub).unlink()
    # Destination and originals remain for inspection; no automatic deletion.


def publish(target, stage, entries, *, share=True, must_ignore=()):
    safe(target, stat.S_ISDIR)
    if target.exists():
        for p, relative in walk(target):
            if relative not in entries or file_hash(p) != entries[relative]:
                raise ValueError(f"移行先に別内容があります。上書きしません: {relative}")
    target.mkdir(parents=True, exist_ok=True)
    # Privacy rules must be installed before any note can become visible to Git.
    ordered = sorted(entries, key=lambda p: (p.name != ".gitignore", len(p.parts), p.as_posix()))
    for relative in ordered:
        out = safe(target / relative, stat.S_ISREG)
        out.parent.mkdir(parents=True, exist_ok=True)
        private = not share or relative.parts[0] in {"private", "memory", "persona"} or relative in must_ignore
        if private and relative.name != ".gitignore":
            intake.verify_private_git_path(out)
        if out.exists():
            if file_hash(out) != entries[relative]:
                raise ValueError("コピー先が変化しました")
            continue
        # For ignored paths, put temporary data only in the already ignored private area.
        temp_dir = target / "private" if private and relative.name != ".gitignore" else out.parent
        if temp_dir != out.parent:
            intake.verify_private_git_path(temp_dir / ".goalie-wiki-check")
        with tempfile.NamedTemporaryFile(dir=temp_dir, prefix=".goalie-wiki-", delete=False) as stream:
            temp = Path(stream.name)
        try:
            shutil.copyfile(stage / relative, temp)
            if file_hash(temp) != entries[relative]:
                raise ValueError("コピー中の内容が変化しました")
            runner.publish_new_file(temp, out)
        finally:
            temp.unlink(missing_ok=True)
    if {p: file_hash(f) for f, p in walk(target)} != entries:
        raise ValueError("移行先のファイル照合が一致しません")


def migrate(ctx, target, *, dry_run=False, share=True):
    if not target.is_relative_to(ctx.vault):
        raise ValueError("移行先は Vault 内にしてください")
    target = destination(ctx, target.relative_to(ctx.vault).as_posix())
    require_idle(ctx.hub)
    problems = layout.problems(ctx.hub, [])
    if problems:
        raise ValueError("\n".join(problems))
    # The selected destination can itself be an old Wiki. Treat it as one of
    # the input roots and normalize/merge it with the previous Wiki(s).
    if target.is_dir() and target not in ctx.roots:
        ctx = replace(ctx, roots=[*ctx.roots, target])
    with tempfile.TemporaryDirectory(prefix="goalie-wiki-") as directory:
        stage = Path(directory) / "wiki"
        stage.mkdir()
        entries, original, mapping, must_ignore = build(ctx, target, stage, share=share)
        if not share:
            intake.ensure_gitignore(stage, intake.INBOX_IGNORE)
            entries[Path(".gitignore")] = file_hash(stage / ".gitignore")
        old_destination = snapshot(target) if target.exists() else {}
        new_destination = {relative.as_posix(): sha for relative, sha in entries.items()}
        replacing = target.exists() and any(new_destination.get(p) != value for p, value in old_destination.items())
        changes = changes_for(ctx, target, mapping, share=share)
        count = {"files": len(entries), "private": sum(p.parts[0] == "private" for p in entries),
                 "settings": len(changes), "legacy": sum(old != new for (_, old), new in mapping.items()),
                 "destination_existing": len(old_destination), "backup": replacing}
        if dry_run:
            return count
        safe(ctx.hub / LOCK, stat.S_ISREG)
        with ExitStack() as locks:
            locks.enter_context(runner.result_export_lock(ctx.hub / LOCK))
            require_idle(ctx.hub)
            if layout.problems(ctx.hub, []):
                raise ValueError("実行中の処理があります。停止後に再実行してください")
            for name in ("batch.lock", "raw-cleanup.lock"):
                lock = safe(ctx.hub / ".goalie" / name, stat.S_ISREG)
                locks.enter_context(runner.result_export_lock(lock))
            intake.ensure_gitignore(ctx.hub, intake.MIXED_HUB_IGNORE)
            intake.verify_private_git_path(marker(ctx.hub))
            backup = None
            if replacing:
                backup_root = safe(ctx.vault / ".goalie-wiki-backups", stat.S_ISDIR)
                intake.ensure_gitignore(backup_root, intake.INBOX_IGNORE)
                parent = Path(tempfile.mkdtemp(prefix="migration-", dir=backup_root))
                backup = parent / "old"
                intake.verify_private_git_path(backup)
            state = {"version": 1, "vault": str(ctx.vault), "target": str(target),
                     "backup": str(backup) if backup else None, "old_destination": old_destination,
                     "new_destination": new_destination, "settings": [
                {"path": str(path), "before": encode(before), "after": encode(after)}
                for path, (before, after) in changes.items()]}
            runner.write_export_json(marker(ctx.hub), state, create=True)
            try:
                actual = {file: file_hash(file) for root in ctx.roots for file, _ in walk(root)}
                if actual != original:
                    raise ValueError("コピー中に移行元が変化しました。設定は切り替えません")
                if backup is not None:
                    if snapshot(target) != old_destination or backup.exists():
                        raise ValueError("既存の移行先が変化しました")
                    target.rename(backup)
                publish(target, stage, entries, share=share, must_ignore=must_ignore)
                # Recheck unchanged old roots and, if moved, the exact old
                # destination backup. The destination itself is now new data.
                checked = {file: file_hash(file) for root in ctx.roots if root != target
                           for file, _ in walk(root)}
                if backup:
                    checked.update({target / relative: file_hash(file) for file, relative in walk(backup)})
                expected = {file: sha for file, sha in original.items() if backup or not file.is_relative_to(target)}
                if checked != expected:
                    raise ValueError("コピー中に移行元が変化しました。設定は切り替えません")
                for row in state["settings"]:
                    path = Path(row["path"])
                    if read_bytes(path) != decode(row["before"]):
                        raise ValueError("コピー中に設定が変化しました")
                    intake._atomic_write(path, decode(row["after"]))
            except BaseException:
                restore_settings(ctx.hub, ctx.home, state)
                restore_destination(state)
                marker(ctx.hub).unlink()
                raise
            receipt = ctx.hub / ".goalie/backups" / ("wiki-migration-" + uuid.uuid4().hex + ".json")
            safe(receipt, stat.S_ISREG)
            receipt.parent.mkdir(parents=True, exist_ok=True)
            intake.verify_private_git_path(receipt)
            runner.write_export_json(receipt, state, create=True)
            marker(ctx.hub).unlink()
    return count
