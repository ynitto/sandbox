#!/usr/bin/env python3
# 正本は .github/lib/knowledge/knowledge_store.py。スキル側のコピーは
# sync_copies.py で同期するため、直接編集しないこと。
"""共通ノートの保存・検索・変換 CLI。"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

KINDS = ("persona", "memory", "atom", "topic", "memo", "shared")
GENERATED_DIRS = ("digest",)   # goalie が集めた投稿から書くページ。区分は frontmatter の kind で見分ける
LIST_FIELDS = "title kind type tags summary created updated id status".split()
LTM_FIELDS = """
access_count last_accessed user_rating correction_count share_score promoted_from
memory_type importance consolidated_from consolidated_to retention_score
""".split()
QUOTED = re.compile(r"""(?:"(?:\\.|[^"\\])*"|'(?:''|[^'])*')""")
BLOCK = re.compile(r"([|>])(?:[1-9][+-]?|[+-][1-9]?)?")
KEY = re.compile(r"""^([\w.-]+|"(?:\\.|[^"\\])*"|'(?:''|[^'])*'):(?:[ \t]+(.*)|$)""")
# 表の中では区切りを \| と書く（[[題\|表示名]]）。この \ は題に含めない。
LINK = re.compile(r"\[\[([^\]|#]+?)(?:#[^\]]*|\\?\|[^\]]*)?\]\]")
CODE = re.compile(r"```.*?```|`[^`\n]*`", re.S)   # コードの中の [[ ]] はリンクではない（vault.py と同じ）


class ValidationError(ValueError):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValidationError(message)


def tokens(value, *, flow_items=False):
    """引用符は値・配列項目の先頭でのみ囲み。平文の apostrophe や " は値の一部。"""
    depth = int(flow_items)
    beginning = True
    pos = 0
    while pos < len(value):
        char = value[pos]
        if beginning and char in ('"', "'"):
            match = QUOTED.match(value, pos)
            if match:
                yield pos, match.end(), match[0]
                pos = match.end()
                beginning = False
                continue
        yield pos, pos + 1, char
        pos += 1
        if char == "[":
            depth += 1
            beginning = True
        elif char == "]":
            depth = max(0, depth - 1)
            beginning = False
        elif char == "," and depth:
            beginning = True
        elif not char.isspace():
            beginning = False


def without_comment(value):
    depth = 0
    for start, _, token in tokens(value):
        if token == "[":
            depth += 1
        elif token == "]":
            depth = max(0, depth - 1)
        elif token == "#" and depth == 0 and (start == 0 or value[start - 1].isspace()):
            return value[:start].rstrip()
    return value


def scalar(value):
    value = value.strip()
    if value.startswith("'") and value.endswith("'"):
        return value[1:-1].replace("''", "'")
    if value.startswith('"'):
        return json.loads(value)
    if value.lower() in ("null", "~", ""):
        return None
    if value.lower() in ("true", "false"):
        return value.lower() == "true"
    if re.fullmatch(r"[+-]?\d+", value):
        return int(value)
    if re.fullmatch(r"[+-]?(?:\d+\.\d*|\.\d+)(?:[eE][+-]?\d+)?|[+-]?\d+[eE][+-]?\d+", value):
        number = float(value)
        if number not in (float("inf"), float("-inf")):
            return number
    if value == "{}":
        return {}
    return value


def yaml_value(value):
    if not (value.startswith("[") and value.endswith("]")):
        return scalar(value)
    inner = value[1:-1]
    start = 0
    items = []
    for begin, end, token in tokens(inner, flow_items=True):
        if token == ",":
            items.append(scalar(inner[start:begin]))
            start = end
    if inner[start:].strip():
        items.append(scalar(inner[start:]))
    return items


def block_scalar(style, chomp, children):
    # YAML のブロック値。末尾指定は - で改行なし、+ で末尾の空行も保持、無指定で改行1つ。
    # 字下げ指定の数字は読み飛ばし、空でない行の最小字下げを使う。
    end = len(children)
    while end and not children[end - 1].strip():
        end -= 1
    trailing = len(children) - end
    rows = children[:end]
    if not rows:
        return "\n" * trailing if chomp == "+" else ""
    indent = min(len(row) - len(row.lstrip()) for row in rows if row.strip())
    rows = [row[indent:] if row.strip() else "" for row in rows]
    if style == "|":
        text = "\n".join(rows)
    else:
        # 折り畳みでは改行1つを空白にし、空行は改行として残す。字下げの深い行の前後は畳まない。
        parts, blanks, previous = [], 0, False
        for row in rows:
            if not row:
                blanks += 1
                continue
            folding = not row[0].isspace()
            if parts:
                parts.append(" " if previous and folding and not blanks
                             else "\n" * (blanks if previous and folding else blanks + 1))
            else:
                parts.append("\n" * blanks)
            parts.append(row)
            blanks, previous = 0, folding
        text = "".join(parts)
    if chomp == "-":
        return text
    return text + "\n" * (1 + trailing if chomp == "+" else 1)


def parse_fields(lines, nested=False):
    fields = {}
    pos = 0
    while pos < len(lines):
        line = lines[pos]
        pos += 1
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = KEY.fullmatch(line)
        if not match:
            raise ValidationError(f"未対応の frontmatter 行: {line}")
        key = match[1]
        if key.startswith(('"', "'")):
            key = scalar(key)
        if key in fields:
            raise ValidationError(f"frontmatter のキーが重複しています: {key}")
        value = without_comment(match[2] or "").rstrip()
        children = []
        if block := BLOCK.fullmatch(value):
            while pos < len(lines) and (not lines[pos].strip() or lines[pos][0].isspace()):
                children.append(lines[pos])
                pos += 1
            fields[key] = block_scalar(block[1], "".join(c for c in value if c in "+-"), children)
            continue
        while pos < len(lines):
            child = lines[pos]
            if child.strip() and not child.lstrip().startswith("#"):
                if not (child[0].isspace() or child.startswith("- ")):
                    break
                children.append(child.rstrip())
            pos += 1
        if not children:
            fields[key] = yaml_value(value)
        elif value:
            raise ValidationError(f"未対応の frontmatter 値: {key}")
        elif all(child.lstrip().startswith("- ") for child in children):
            fields[key] = [scalar(without_comment(child.lstrip()[2:])) for child in children]
        elif not nested:
            indent = min(len(child) - len(child.lstrip()) for child in children)
            fields[key] = parse_fields([child[indent:] for child in children], nested=True)
        else:
            raise ValidationError(f"未対応の frontmatter の入れ子: {key}")
    return fields


def parse_note(text):
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].rstrip() != "---":
        return {}, text
    for end, line in enumerate(lines[1:], 1):
        if line.rstrip() == "---":
            header = [row.rstrip("\r\n") for row in lines[1:end]]
            return parse_fields(header), "".join(lines[end + 1:])
    raise ValidationError("frontmatter の終端がありません")


def yaml_key(key):
    return key if re.fullmatch(r"[\w.-]+", key) else json.dumps(key, ensure_ascii=False)


def render_note(meta, body):
    # 文字列は JSON の引用符で囲み、先頭や空白直後の # も値として保持する。
    lines = ["---"]
    for key, value in meta.items():
        if isinstance(value, dict) and value:
            lines.append(f"{yaml_key(key)}:")
            lines.extend(f"  {yaml_key(k)}: {json.dumps(v, ensure_ascii=False)}" for k, v in value.items())
        else:
            lines.append(f"{yaml_key(key)}: {json.dumps(value, ensure_ascii=False)}")
    return "\n".join([*lines, "---", ""]) + body


def read_note(path):
    meta, body = parse_note(path.read_text(encoding="utf-8-sig"))
    return {"path": str(path), "frontmatter": meta, "body": body}


def require_text(value, label):
    if not value or not value.strip():
        raise ValidationError(f"{label} は必須です")
    return value


def csv_values(value):
    return [part.strip() for part in value.split(",") if part.strip()]


def apply_meta(meta, entries):
    reserved = set(LIST_FIELDS) | {"aliases", "sources"}
    for entry in entries:
        key, separator, value = entry.partition("=")
        names = key.split(":")
        if (not separator or len(names) > 2 or names[0] in reserved
                or any(not re.fullmatch(r"[\w.-]+", name) for name in names)):
            raise ValidationError(f"--meta のキーが不正です: {key}")
        if names[0] == "ltm" and (meta["kind"] != "memory" or len(names) != 2):
            raise ValidationError("ltm: の管理フィールドは memory にだけ指定できます")
        if len(names) == 1:
            meta[key] = yaml_value(value)
        else:
            namespace = meta.setdefault(names[0], {})
            if not isinstance(namespace, dict):
                raise ValidationError(f"名前空間が既存の値と衝突しました: {names[0]}")
            namespace[names[1]] = yaml_value(value)


def write_atomic(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                     dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(content)
            stream.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def note_path(root, kind, title):
    require_text(title, "--title")
    if (title.strip() != title or title in {".", ".."}
            or re.search(r'[<>:"/\\|?*\x00-\x1f]', title)):
        raise ValidationError("--title をファイル名として使用できません")
    path = root / kind / f"{title}.md"
    if not path.resolve().is_relative_to(root):
        raise ValidationError("保存先が --root の外を指しています")
    return path


def validate_put(args):
    require_text(args.title, "--title")
    require_text(args.summary, "--summary")
    if args.kind == "memory":
        if not re.fullmatch(r"mem-\d{8}-\d{3}", args.id or ""):
            raise ValidationError("--id は mem-YYYYMMDD-NNN 形式で指定してください")
        if args.status not in {"active", "archived", "deprecated"}:
            raise ValidationError("--status は active / archived / deprecated のいずれかを指定してください")


def put(root, args):
    validate_put(args)
    title = args.title
    path = note_path(root, args.kind, title)
    meta, body = parse_note(path.read_bytes().decode("utf-8-sig")) if path.exists() else ({}, "")
    today = datetime.now().date().isoformat()
    meta.setdefault("created", today)
    meta.update(title=title, kind=args.kind, summary=args.summary, updated=today)
    for key in ("type", "id", "status", "tags", "aliases", "sources"):
        value = getattr(args, key)
        if value is not None:
            meta[key] = csv_values(value) if key in {"tags", "aliases", "sources"} else value
    apply_meta(meta, args.meta)
    if args.body_file:
        body = args.body_file.read_text(encoding="utf-8")
    elif args.body is not None:
        body = args.body
    write_atomic(path, render_note(meta, body))
    return {"path": str(path), "frontmatter": meta}


def folder_paths(root):
    for folder in (*KINDS, *GENERATED_DIRS):
        for path in sorted((root / folder).glob("*.md")):
            if path.is_file() and path.resolve().is_relative_to(root):
                yield path


def folder_notes(root):
    for path in folder_paths(root):
        yield read_note(path)


def readable_notes(paths):
    """読めないノートは止めずに飛ばし、どれを飛ばしたかを標準エラーに出す。"""
    notes, skipped = [], 0
    for source in paths:
        try:
            notes.append(read_note(source))
        except (OSError, ValueError) as exc:
            skipped += 1
            print(f"読めないノートを飛ばしました: {source}（{exc}）", file=sys.stderr)
    return notes, skipped


def index_path(root, explicit):
    root = root.resolve()
    configured = explicit or os.getenv("KNOWLEDGE_STORE_INDEX_DIR")
    if not root.name:
        raise ValidationError("ファイルシステムのルートの外に索引を配置できません")
    directory = Path(configured).expanduser() if configured else root.with_name(root.name + ".knowledge-index")
    directory = directory.resolve()
    path = directory / "index.json"
    if directory.is_relative_to(root) or path.resolve().is_relative_to(root):
        raise ValidationError("索引は --root の外に配置してください")
    return path


def indexed_notes(root, path, *, rebuild=False):
    """ファイルの配置・更新時刻・サイズが同じ間だけ索引を使う。"""
    paths = list(folder_paths(root))
    manifest = []
    for note_path in paths:
        stat = note_path.stat()
        # 置換前後で mtime とサイズが一致する場合も検出する。
        manifest.append([note_path.relative_to(root).as_posix(), stat.st_mtime_ns, stat.st_size,
                         stat.st_ctime_ns, stat.st_ino])
    if not rebuild and not path.is_symlink():
        try:
            cache = json.loads(path.read_text(encoding="utf-8"))
            if (cache["version"] == 1 and cache["root"] == str(root)
                    and cache["manifest"] == manifest and isinstance(cache["notes"], list)
                    and len(cache["notes"]) == len(paths)
                    and all(isinstance(note, dict) and set(note) == {"path", "frontmatter", "body"}
                            and note["path"] == str(source) and isinstance(note["frontmatter"], dict)
                            and isinstance(note["body"], str)
                            for note, source in zip(cache["notes"], paths))):
                return cache["notes"]
        except (OSError, ValueError, KeyError, TypeError):
            pass
    notes, skipped = readable_notes(paths)
    if skipped:
        return notes  # 飛ばしたノートは索引に残さず、直るまで毎回知らせる。
    payload = {"version": 1, "root": str(root), "manifest": manifest, "notes": notes}
    try:
        write_atomic(path, json.dumps(payload, ensure_ascii=False) + "\n")
    except OSError:
        pass  # 索引は読み取りを高速化するためのキャッシュ。
    return notes


def write_listing(root, notes):
    path = root / "index.md"
    marker = "<!-- knowledge_store.py index による生成物 -->"
    if path.exists() and marker.encode("utf-8") not in path.read_bytes():
        raise ValidationError(f"生成マーカーがない一覧は上書きできません: {path}")
    lines = [marker, "# Wiki インデックス"]
    for kind in KINDS:
        lines.extend(["", f"## {kind}"])
        for note in notes:
            meta = note["frontmatter"]
            if meta.get("kind") != kind:
                continue
            title = meta.get("title") or Path(note["path"]).stem
            summary = f" — {meta['summary']}" if meta.get("summary") else ""
            lines.append(f"- [[{title}]]{summary}")
    write_atomic(path, "\n".join(lines) + "\n")
    return path


def select_note(notes, *, title=None, note_id=None):
    key, value = ("id", note_id) if note_id is not None else ("title", title)
    matches = [note for note in notes if note["frontmatter"].get(key) == value]
    if len(matches) != 1:
        reason = "複数あります" if matches else "見つかりません"
        raise RuntimeError(f"ノートが{reason}: {value}")
    return matches[0]


def strings(value):
    return value if isinstance(value, list) else [value]


def summary_result(note, score):
    meta = note["frontmatter"]
    return {**{key: meta.get(key) for key in ("title", "kind", "summary")},
            "path": note["path"], "score": score}


def search(notes, query, kind, limit):
    needle = query.casefold()
    hits = []
    for note in notes:
        meta = note["frontmatter"]
        if kind and meta.get("kind") != kind:
            continue
        fields = [(100, [meta.get("title")]), (80, [meta.get("title")]),
                  (60, strings(meta.get("aliases"))), (40, strings(meta.get("tags"))),
                  (20, [meta.get("summary")]), (10, [note["body"]])]
        for weight, values in fields:
            if any(isinstance(value, str) and
                   (needle == value.casefold() if weight == 100 else needle in value.casefold())
                   for value in values):
                hits.append(summary_result(note, weight))
                break
    return sorted(hits, key=lambda hit: -hit["score"])[:limit]


def link_title(value):
    return re.sub(r"\.md$", "", value.strip().replace("\\", "/").rsplit("/", 1)[-1], flags=re.I)


def outgoing(note):
    return list(dict.fromkeys(filter(None, (link_title(match) for match in LINK.findall(CODE.sub("", note["body"]))))))


def folder_links(notes, title):
    note = select_note(notes, title=title)
    targets = outgoing(note)
    titled = [(item, name) for item in notes
              if (name := item["frontmatter"].get("title")) is not None and str(name).strip()]
    names = {str(name).casefold() for _, name in titled}
    return {"outgoing": targets,
            "backlinks": [name for item, name in titled if item != note
                          and title.casefold() in {target.casefold() for target in outgoing(item)}],
            "broken": [target for target in targets if target.casefold() not in names]}


def convert(path, source):
    note = read_note(path)
    meta, body = note["frontmatter"], note["body"]
    folders = path.parent.parts
    if source == "ltm":
        meta["kind"] = "memory"
        managed = {key: meta.pop(key) for key in LTM_FIELDS if key in meta}
        if managed:
            namespace = meta.setdefault("ltm", {})
            if not isinstance(namespace, dict) or any(k in namespace and namespace[k] != v
                                                     for k, v in managed.items()):
                raise ValidationError("既存の ltm 名前空間と変換元の管理値が衝突しました")
            namespace.update(managed)
    elif source == "wiki":
        collection = next((part for part in reversed(folders)
                           if part in {"atoms", "topics", "atom", "topic"}), None)
        meta["kind"] = "topic" if collection in {"topics", "topic"} or (
            collection is None and meta.get("type") == "topic") else "atom"
    else:
        placement = next((part for part in reversed(folders)
                          if part in {"knowledge", "projects", "envs"}), None)
        scope = meta.get("scope")
        kind = "atom" if placement == "knowledge" or (placement is None and scope == "knowledge") else "memo"
        if meta.get("kind") in {"bug", "tip", "fact", "decision"}:
            if "memo_kind" in meta and meta["memo_kind"] != meta["kind"]:
                raise ValidationError("既存の memo_kind と旧 kind が衝突しました")
            meta["memo_kind"] = meta["kind"]
        elif meta.get("kind") in KINDS:
            kind = meta["kind"]
        meta["kind"] = kind

    if source in {"ltm", "wiki"} and isinstance(meta.get("related"), list):
        related = meta["related"]
        if all(isinstance(value, str) and link_title(value) for value in related):
            del meta["related"]
            if related:
                links = [f"- [[{link_title(value)}]]" for value in related]
                body = body.rstrip() + "\n\n## 関連\n\n" + "\n".join(links) + "\n"

    if not meta.get("title"):
        meta["title"] = path.stem
    if not meta.get("summary"):
        meta["summary"] = next((line.strip() for line in body.splitlines()
                                if line.strip() and not line.lstrip().startswith("#")), meta["title"])
    if not meta.get("created"):
        meta["created"] = meta.get("updated") or datetime.fromtimestamp(path.stat().st_mtime).date().isoformat()
    if not meta.get("updated"):
        meta["updated"] = meta["created"]
    if source == "ltm" and (not meta.get("id") or not meta.get("status")):
        raise ValidationError("ltm の変換には id と status が必要です")
    return render_note(meta, body)


def find_vault_py(explicit):
    configured = explicit or os.getenv("KNOWLEDGE_STORE_VAULT_PY")
    if configured:
        candidates = [Path(configured).expanduser()]
    else:
        candidates = [parent / ".github/skills/obsidian-use/scripts/vault.py"
                      for parent in Path(__file__).resolve().parents]
        candidates.extend(parent / "obsidian-use/scripts/vault.py"
                          for parent in Path(__file__).resolve().parents)
    for path in candidates:
        if path.is_file():
            return path
    raise RuntimeError("vault.py が見つかりません。--vault-py で指定してください")


def vault_call(command, operation, *, parse_json=True):
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    result = subprocess.run(command, capture_output=True, encoding="utf-8", env=env)
    if result.returncode:
        error = ValidationError if result.returncode == 2 else RuntimeError
        raise error(f"vault.py {operation} が失敗しました: {(result.stderr or result.stdout).strip()}")
    if result.stderr:   # 「読めないノートを飛ばしました」などの知らせを捨てない
        print(result.stderr.strip(), file=sys.stderr)
    if parse_json:
        try:
            return json.loads(result.stdout)
        except ValueError as exc:
            raise RuntimeError(f"vault.py {operation} の応答が JSON ではありません") from exc


def delegate(args):
    if args.command == "index":
        raise ValidationError("index はフォルダバックエンド専用です")
    if args.command == "put":
        validate_put(args)
        if args.kind != "memory" and (args.id is not None or args.status is not None or args.meta):
            raise ValidationError("Obsidian では memory 以外に --id、--status、--meta を指定できません")
    command = [sys.executable, str(find_vault_py(args.vault_py))]
    if args.root:
        command += ["--wiki-root" if args.obsidian_wiki_root else "--vault-root", str(args.root)]
    if args.command == "put":
        keys = ("title", "kind", "type", "tags", "aliases", "sources", "summary", "body", "body_file", "id", "status")
        options = [f"--{key.replace('_', '-')}={value}" for key in keys
                   if (value := getattr(args, key)) is not None]
        options.extend(f"--meta={entry}" for entry in args.meta)
        if args.kind == "memory":
            return vault_call(command + ["note", "--json", *options], "put")
        vault_call(command + ["note", *options], "put", parse_json=False)
    if args.command in {"get", "put"}:
        selector = "--id=" + args.id if args.command == "get" and args.id is not None else "--title=" + args.title
        command += ["note", "--read", selector]
    elif args.command == "list":
        command += ["list", "--paths"]
        if args.kind:
            command += ["--kind", args.kind]
    elif args.command == "search":
        command += ["search", "--json", "--paths", "--limit", str(args.limit)]
        if args.kind:
            command += ["--kind", args.kind]
        command += ["--", args.query]
    elif args.command == "links":
        command += ["links", "--contract", "--", args.title]
    else:
        command += ["log", "--json", "--", args.message]
    data = vault_call(command, args.command)
    if args.command in {"get", "put"}:
        note = read_note(Path(data["path"]))
        if args.command == "put":
            del note["body"]
        return note
    if args.command == "list":
        return [{**{key: item.get(key) for key in LIST_FIELDS}, "path": item["path"]}
                for item in data if not args.tag or args.tag in strings(item.get("tags"))]
    if args.command == "search":
        if data.get("via") == "fallback":
            print("Obsidian が使えないので文字列一致で探しました", file=sys.stderr)
        hits = []
        for name in data["paths"]:
            path = Path(name)
            if not path.is_file():
                continue
            for note in readable_notes([path])[0]:
                hit = summary_result(note, None)
                hit["title"] = hit["title"] or path.stem
                hits.append(hit)
        return hits
    if args.command == "links":
        return {key: data[key] for key in ("outgoing", "backlinks", "broken")}
    return data


def build_parser():
    parser = Parser(description=__doc__)
    parser.add_argument("--root", type=Path)
    parser.add_argument("--backend", choices=("folder", "obsidian"), default="folder")
    parser.add_argument("--vault-py")
    parser.add_argument("--index-dir", type=Path)
    parser.add_argument("--obsidian-wiki-root", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)
    put_parser = sub.add_parser("put")
    put_parser.add_argument("--title", required=True)
    put_parser.add_argument("--kind", choices=KINDS, required=True)
    put_parser.add_argument("--summary", required=True)
    for key in ("type", "tags", "aliases", "sources", "id", "status"):
        put_parser.add_argument("--" + key)
    put_parser.add_argument("--meta", action="append", default=[])
    bodies = put_parser.add_mutually_exclusive_group()
    bodies.add_argument("--body-file", type=Path)
    bodies.add_argument("--body")
    selector = sub.add_parser("get").add_mutually_exclusive_group(required=True)
    selector.add_argument("--title")
    selector.add_argument("--id")
    search_parser = sub.add_parser("search")
    search_parser.add_argument("--query", required=True)
    search_parser.add_argument("--kind", choices=KINDS)
    search_parser.add_argument("--limit", type=int, default=10)
    list_parser = sub.add_parser("list")
    list_parser.add_argument("--kind", choices=KINDS)
    list_parser.add_argument("--tag")
    sub.add_parser("links").add_argument("--title", required=True)
    sub.add_parser("log").add_argument("--message", required=True)
    distill_parser = sub.add_parser("distill")
    distill_parser.add_argument("--since", metavar="YYYY-MM-DD")
    distill_parser.add_argument("--skill-threshold", type=int, default=2)
    distill_parser.add_argument("--hook-threshold", type=int, default=3)
    distill_parser.add_argument("--include-proposed", action="store_true")
    sub.add_parser("index")
    conversion = sub.add_parser("convert")
    conversion.add_argument("--from", dest="source", choices=("ltm", "wiki", "obsidian"), required=True)
    conversion.add_argument("--file", type=Path, required=True)
    return parser


def checked_meta(root, *names):
    meta = root / "meta"
    for name in names:
        path = meta / name
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise ValidationError(f"ストア外のパスまたはリンクは使用できません: {path}")
    return meta


def distill(args):
    if args.backend == "obsidian" and (args.root is None or not args.obsidian_wiki_root):
        raise ValidationError(
            "obsidian バックエンドの distill には Wiki ルート（--obsidian-wiki-root 付きの --root）が必要です"
        )
    if args.root is None:
        raise ValidationError("フォルダバックエンドでは --root が必須です")
    for option in ("skill_threshold", "hook_threshold"):
        if getattr(args, option) < 1:
            raise ValidationError(f"--{option.replace('_', '-')} は 1 以上にしてください")
    if args.since is not None:
        try:
            if datetime.strptime(args.since, "%Y-%m-%d").date().isoformat() != args.since:
                raise ValueError
        except ValueError:
            raise ValidationError("--since は有効な YYYY-MM-DD で指定してください") from None

    meta = checked_meta(args.root.expanduser().resolve(), "log.md", "distill.md", "distill.lock")
    try:
        log = (meta / "log.md").read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"candidates": []}

    groups = {}
    for line_number, line in enumerate(log.split("\n"), 1):
        match = re.fullmatch(r"- ([0-9]{4}-[0-9]{2}-[0-9]{2}) ([0-9]{2}:[0-9]{2}) (.+)", line.strip())
        if not match:
            continue
        date, time, message = match.groups()
        try:
            datetime.fromisoformat(f"{date}T{time}")
        except ValueError:
            continue
        if args.since is None or date >= args.since:
            observation = " ".join(message.split()).casefold()
            if not observation:
                continue
            groups.setdefault(observation, []).append({"date": date, "line": line_number})

    candidates = []
    for observation, sources in groups.items():
        count = len(sources)
        if count >= args.hook_threshold:
            suggestion = "hook"
        elif count >= args.skill_threshold:
            suggestion = "skill"
        else:
            continue
        dates = [source["date"] for source in sources]
        candidates.append({"observation": observation, "count": count, "suggestion": suggestion,
                           "first_seen": min(dates), "last_seen": max(dates), "sources": sources})
    candidates.sort(key=lambda item: (-item["count"], item["first_seen"]))
    if not candidates:
        return {"candidates": []}
    return {"candidates": record_distill_proposals(meta / "distill.md", candidates, args.include_proposed)}


def record_distill_proposals(path, candidates, include_proposed):
    def read_history():
        try:
            history = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            history = ""
        proposed = set()
        for line in history.split("\n"):
            if line.startswith("- "):
                try:
                    proposed.add(json.loads(line[2:])["observation"])
                except (ValueError, KeyError, TypeError):
                    continue
        return history, [item for item in candidates if item["observation"] not in proposed]

    _, new = read_history()
    if not new:
        return candidates if include_proposed else new

    # Keep the lock on a separate file so replacing the ledger preserves it.
    with path.with_suffix(".lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            if lock.seek(0, os.SEEK_END) == 0:
                lock.write(b"\0")
                lock.flush()
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        history, new = read_history()
        if new:
            date = datetime.now().date().isoformat()
            entries = [{"date": date, "observation": item["observation"], "count": item["count"],
                        "suggestion": item["suggestion"]} for item in new]
            if history and not history.endswith("\n"):
                history += "\n"
            write_atomic(path, history + "".join(f"- {json.dumps(entry, ensure_ascii=False)}\n"
                                                 for entry in entries))
        return candidates if include_proposed else new


def run(args):
    command = args.command
    if command == "distill":
        try:
            return distill(args)
        except UnicodeDecodeError as exc:
            raise OSError(str(exc)) from exc
    if command == "search":
        require_text(args.query, "--query")
        if args.limit < 1:
            raise ValidationError("--limit は 1 以上にしてください")
    if command == "log":
        require_text(args.message, "--message")
    if command in {"get", "links"}:
        if args.title is not None:
            require_text(args.title, "--title")
        else:
            require_text(args.id, "--id")
    if args.backend == "obsidian":
        return delegate(args)
    if args.root is None:
        raise ValidationError("フォルダバックエンドでは --root が必須です")
    root = args.root.expanduser().resolve()
    if command == "put":
        return put(root, args)
    if command == "log":
        path = checked_meta(root, "log.md") / "log.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        entry = f"- {datetime.now():%Y-%m-%d %H:%M} {' '.join(args.message.split())}\n"
        with path.open("a+b") as stream:
            if stream.tell():
                stream.seek(-1, os.SEEK_END)
                if stream.read(1) not in (b"\n", b"\r"):
                    entry = "\n" + entry
            stream.write(entry.encode("utf-8"))
        return {"path": str(path)}
    path = index_path(root, args.index_dir)
    notes = indexed_notes(root, path, rebuild=command == "index")
    if command == "index":
        return {"index": str(path), "notes": len(notes), "listing": str(write_listing(root, notes))}
    if command == "get":
        return select_note(notes, title=args.title, note_id=args.id)
    if command == "search":
        return search(notes, args.query, args.kind, args.limit)
    if command == "links":
        return folder_links(notes, args.title)
    return [{**{key: note["frontmatter"].get(key) for key in LIST_FIELDS}, "path": note["path"]}
            for note in notes if (not args.kind or note["frontmatter"].get("kind") == args.kind)
            and (not args.tag or args.tag in strings(note["frontmatter"].get("tags")))]


def main(argv=None):
    try:
        args = build_parser().parse_args(argv)
        if args.command == "convert":
            sys.stdout.write(convert(args.file, args.source))
        else:
            print(json.dumps(run(args), ensure_ascii=False))
        return 0
    except ValueError as exc:
        code = 2
        message = str(exc)
    except (OSError, RuntimeError, KeyError, TypeError) as exc:
        code = 1
        message = str(exc)
    print(json.dumps({"error": message}, ensure_ascii=False), file=sys.stderr)
    return code


if __name__ == "__main__":
    # Machine-readable JSON and Markdown use UTF-8 even on Windows pipes.
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    sys.exit(main())
