"""Local Vault projection. Only hub ledgers decide what has already run."""
import datetime as dt
import getpass
import hashlib
import json
import os
from pathlib import Path

import layout
import re
import stat
import sys
import tempfile
import time
from urllib.parse import urlencode

import runner
import tool_directives as tools

CONFIG = Path(".goalie/obsidian.json")
# Vault に配る雛形は goalie 内に同梱する。雛形の正本はここだけ（docs には例のノートだけを置く）。
SAMPLES = Path(__file__).resolve().parent / "setup_assets/obsidian-agent"
FOLDERS = ("ideas", "events", "requests", "threads", "templates")
HOME = "today.md"
LEGACY_HOME = "今日.md"
FILES = ("ideas.base", "events.base", "requests.base", "threads.base", HOME,
         "templates/依頼.md", "templates/スレッド.md", "templates/回答.md", "templates/判定.md",
         "templates/抜粋依頼.md")
save = runner.write_export_json


def read(path):
    return runner.read_export_json(path) if path.exists() else {}


def now():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


_WINDOWS_MOUNT_POINT = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)


def _canonical_vault(vault):
    """Accept the OS's spelling of a real directory, but not a linked path."""
    resolved = vault.resolve()
    if resolved != vault:
        # Win32 can expand a normal 8.3 alias (e.g. RUNNER~1). The spelling
        # alone is not evidence of a link; inspect every configured component.
        if ".." in vault.parts:
            raise ValueError("agent 配下にリンクは使えません")
        for component in (vault, *vault.parents):
            info = component.lstat()
            if (stat.S_ISLNK(info.st_mode)
                    or getattr(info, "st_reparse_tag", None) == _WINDOWS_MOUNT_POINT):
                raise ValueError("agent 配下にリンクは使えません")
    return resolved


def root(config):
    vault = Path(config["vault"])
    folder = config.get("folder", "agent")
    if not vault.is_absolute() or not vault.is_dir() or not re.fullmatch(r"[\w-]+", folder):
        raise ValueError("ローカル Vault と直下のフォルダを指定してください")
    base = _canonical_vault(vault) / folder
    for name in ("", *FOLDERS, *FILES, LEGACY_HOME):
        if (base / name).resolve() != base / name:
            raise ValueError("agent 配下にリンクは使えません")
    return base


# Missing settings are calculated in memory for both install and doctor.
FOLDER_ACTIONS = (
    ("goalie-request", "依頼を書く", "依頼", "requests", "R"),
    ("goalie-thread", "スレッドを始める", "スレッド", "threads", "T"),
)
# 抜粋は QuickAdd から明示的に実行するときだけ。フォルダの既定雛形にはしない。
ACTIONS = FOLDER_ACTIONS + (
    ("goalie-excerpt", "抜粋からCopilot Appに依頼", "抜粋依頼", "requests", "E"),
)


def records(items, *fields):
    if not isinstance(items, list):
        raise ValueError("配列が必要です")
    for item in items:
        if not isinstance(item, dict) or any(not isinstance(item.get(k), str) for k in fields):
            raise ValueError("項目の形式が不正です")
    return items


def nested_records(items, children, *fields):
    for item in records(items, *fields):
        yield item
        if children in item:
            yield from nested_records(item[children], children, *fields)


def quickadd_settings(data, folder, conflicts=()):
    choices = data.setdefault("choices", [])
    existing = list(nested_records(choices, "choices", "id", "name"))
    added = []
    for ident, name, template, target, _ in ACTIONS:
        same = [c for c in existing if c["id"] == ident or c["name"] == name]
        if same:
            # today.md のボタンは固定IDのコマンドを呼ぶため、名前だけ一致する
            # 手設定のchoiceやcommand無効ではボタンが効かない。警告に出す。
            if not any(c["id"] == ident and c.get("command", True) is True for c in same):
                detail = "コマンドを追加できない" if ident == "goalie-excerpt" else "today.mdのボタンが効かない"
                conflicts.append(f"{name}（同名の既存choiceを優先。{detail}）")
            continue
        filename = ("{{DATE:YYYYMMDD-HHmmss}} 抜粋 {{RANDOM:6}}" if ident == "goalie-excerpt"
                    else "{{DATE:YYYYMMDD-HHmm}} {{VALUE:件名}}")
        choices.append(dict(
            id=ident, name=name, type="Template", command=True,
            templatePath=f"{folder}/templates/{template}.md",
            folder=dict(enabled=True, folders=[f"{folder}/{target}"], chooseWhenCreatingNote=False,
                        createInSameFolderAsActiveFile=False, chooseFromSubfolders=False),
            fileNameFormat=dict(enabled=True, format=filename),
            appendLink=False, openFile=True,
            fileOpening=dict(location="tab", direction="vertical", mode="default", focus=True),
            fileExistsBehavior=dict(kind="prompt"),
        ))
        added.append(name)
    return added


def templater_settings(data, folder):
    # Keep trigger_on_file_creation_mode opt-in.
    assignments = records(data.setdefault("folder_templates", []), "folder", "template")
    if not isinstance(data.get("templates_folder", ""), str):
        raise ValueError("templates_folder")
    added = []
    if not data.get("templates_folder"):
        data["templates_folder"] = f"{folder}/templates"
        added.append("templates_folder")
    for _, _, template, target, _ in FOLDER_ACTIONS:
        path = f"{folder}/{target}"
        if not any(a["folder"] == path for a in assignments):
            assignments.append(dict(folder=path, template=f"{folder}/templates/{template}.md"))
            added.append(target)
    return added


def property_settings(data, folder):
    types = data.setdefault("types", {})
    if not isinstance(types, dict) or not all(isinstance(v, str) for v in types.values()):
        raise ValueError("types")
    added = []
    for kind, names in (
        ("datetime", "updated_at status_at received_at replied_at seen_at created"),
        ("checkbox", "seen pinned submit followup propose dismiss"),
        ("number", "revision submit_seq handled_seq turn"),
    ):
        for name in names.split():
            if name not in types:
                types[name] = kind
                added.append(name)
    return added


def bookmark_settings(data, folder):
    items = data.setdefault("items", [])
    existing = list(nested_records(items, "items"))
    if any(not isinstance(i.get("path", ""), str) or not isinstance(i.get("ctime", 0), (int, float))
           for i in existing):
        raise ValueError("items")
    used = {i.get("ctime") for i in existing}
    stamp = time.time_ns() // 1_000_000
    added = []
    old = f"{folder}/{LEGACY_HOME}"
    home = f"{folder}/{HOME}"
    migrated = False
    if not any(i.get("path") == home for i in existing):
        for i in existing:
            if i.get("path") == old and i.get("type") == "file" and i.get("title") == "今日（goalie）":
                i["path"] = home
                migrated = True
                break
    if migrated:
        added.append(HOME)
    for filename, title in ((HOME, "今日（goalie）"), ("ideas.base", "判定待ち（goalie）")):
        path = f"{folder}/{filename}"
        if not any(i.get("path") == path for i in existing):
            while stamp in used:
                stamp += 1
            items.append(dict(type="file", ctime=stamp, path=path, title=title))
            stamp += 1
            added.append(filename)
    return added


def hotkey_settings(data, commands, conflicts):
    occupied = set()
    for bindings in data.values():
        for binding in records(bindings, "key"):
            mods = binding.get("modifiers")
            if not isinstance(mods, list) or not all(isinstance(m, str) for m in mods):
                raise ValueError("modifiers")
            if set(mods) == {"Mod", "Alt"}:
                occupied.add(binding["key"].upper())
    added = []
    for ident, name, _, _, key in ACTIONS:
        command = f"quickadd:choice:{ident}"
        if command in data:
            continue
        if ident not in commands:
            conflicts.append(f"{name}（コマンドなし）")
        elif key in occupied:
            conflicts.append(f"Mod+Alt+{key}（使用中）")
        else:
            data[command] = [dict(modifiers=["Mod", "Alt"], key=key)]
            occupied.add(key)
            added.append(f"Mod+Alt+{key}")
    return added


def vault_settings(base, *, write):
    directory = base.parent / ".obsidian"
    result = {"written": [], "skipped": [], "warnings": []}
    if not directory.is_dir():
        result["skipped"].append(".obsidian/ なし")
        result["warnings"].append(".obsidian/ がないため設定未配置")
        return result

    def apply(label, relative, merge):
        path = directory / relative
        try:
            if path.resolve() != path:
                raise ValueError("リンク")
            try:
                entry = path.lstat()
            except FileNotFoundError:
                entry = None
                data = {}
            else:
                if not stat.S_ISREG(entry.st_mode):
                    raise ValueError("通常ファイルが必要です")
                data = runner.read_export_json(path)
            missing = merge(data, base.name)
            if not missing:
                result["skipped"].append(f"{label}（既存または追加対象なし）")
            elif write:
                save(path, data, create=entry is None)
                result["written"].append(f"{label}（{'、'.join(missing)}）")
            else:
                result["warnings"].append(f"{label} 未設定（{'、'.join(missing)}）")
            return data
        except (ValueError, OSError, RecursionError, RuntimeError, TypeError, AttributeError):
            message = f"{label}（{relative} の形式・権限・リンクを確認）"
            result["skipped"].append(message)
            result["warnings"].append(message)
            return {}

    if (directory / "plugins/quickadd").is_dir():
        choice_conflicts = []
        quickadd = apply("QuickAdd", "plugins/quickadd/data.json",
                         lambda data, folder: quickadd_settings(data, folder, choice_conflicts))
        for conflict in choice_conflicts:
            result["skipped"].append(conflict)
            result["warnings"].append(f"QuickAdd {conflict}")
        commands = {c["id"] for c in nested_records(quickadd.get("choices", []), "choices")
                    if c.get("command", True) is True}
        conflicts = []
        apply("ホットキー", "hotkeys.json", lambda data, _: hotkey_settings(data, commands, conflicts))
        for conflict in conflicts:
            result["skipped"].append(conflict)
            result["warnings"].append(f"ホットキー未設定 {conflict}")
    else:
        result["skipped"].append("QuickAdd・ホットキー（未導入）")
    if (directory / "plugins/templater-obsidian").is_dir():
        apply("Templater", "plugins/templater-obsidian/data.json", templater_settings)
    else:
        result["skipped"].append("Templater（未導入）")
    apply("プロパティ型", "types.json", property_settings)
    apply("ブックマーク", "bookmarks.json", bookmark_settings)
    return result


def home_template(base):
    return (SAMPLES / HOME).read_text(encoding="utf-8-sig").replace("agent/", base.name + "/")


def initial_home(base):
    """Seed the new home from the old one once. Never modify a hand-edited source."""
    legacy = base / LEGACY_HOME
    if legacy.is_file():
        # Only the canonical file may establish an approval surface.
        raw = legacy.read_bytes()
        raw = re.sub(rb"(?m)^<!-- goalie-today: (?:begin|end) -->\r?$",
                     b"<!-- imported home -->", raw)
        return raw
    return ("# 今日\n\n" + home_template(base)).encode("utf-8")


def redirect_stock_home(base):
    legacy = base / LEGACY_HOME
    if not legacy.is_file() or legacy.is_symlink():
        return
    try:
        expected = home_template(base)
        # Never replace a manually modified legacy home.
        if template_matches(legacy, expected):
            import posts
            posts._atomic_write(legacy, f"[[{base.name}/today|今日]] に移動しました。\n".encode("utf-8"))
    except OSError:
        # The new home is valid even if sync locks the old file.
        pass


def install(hub, vault, wiki_dir=None):
    """wiki_dir はスキルと同じ Wiki の vault 内フォルダ（ナレッジのまとめ knowledge_digest の書き先）。"""
    config = {**read(layout.at(hub, CONFIG)), "vault": str(vault.resolve())}
    if wiki_dir:
        config["wiki_dir"] = wiki_dir
    base = root(config)
    for name in FILES:
        path = base / name
        if path.exists() and not path.is_file():
            raise ValueError(f"雛形と同名の通常ファイル以外の項目があります {name}")
    for name in FOLDERS:
        (base / name).mkdir(parents=True, exist_ok=True)
    updated, kept = [], []
    for name in FILES:
        path = base / name
        if name == HOME:
            if not path.exists():
                with path.open("xb") as stream:
                    stream.write(initial_home(base))
            redirect_stock_home(base)
            continue
        content = (SAMPLES / name).read_text(encoding="utf-8-sig").replace("agent/", base.name + "/")
        if not path.exists():
            with path.open("x", encoding="utf-8", newline="\n") as stream:
                stream.write(content)
        elif not template_matches(path, content):
            (updated if refresh_template(path, content) else kept).append(name)
    save(layout.at(hub, CONFIG), config)
    result = vault_settings(base, write=True)
    result["updated"] = updated
    for name in kept:
        message = f"雛形 {name}（{name}.bak が既にあるため更新せず。退避先を片付けて再実行）"
        result["skipped"].append(message)
        result["warnings"].append(message)
    return result


def template_matches(path, content):
    try:
        return path.read_text(encoding="utf-8-sig") == content
    except UnicodeDecodeError:
        return False


def refresh_template(path, content):
    """古い雛形を同じフォルダの .bak へ退避してから差し替える。別の内容の退避先が既にあれば何もしない。"""
    backup = path.with_name(path.name + ".bak")
    old = path.read_bytes()
    try:
        output = backup.open("xb")
    except FileExistsError:
        # 前回、退避した後の差し替えに失敗していれば、同じ内容の退避先が残っている。
        if not backup.is_file() or backup.read_bytes() != old:
            return False
    else:
        try:
            with output:
                output.write(old)
        except (OSError, KeyboardInterrupt):
            backup.unlink(missing_ok=True)   # 書きかけの退避先を残すと、次回も更新できない
            raise
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return True


def doctor(hub):
    base = root(read(layout.at(hub, CONFIG)))
    for name in FILES:
        if not (base / name).is_file():
            raise ValueError(f"雛形がありません {name}")
    for name in FOLDERS:
        with tempfile.NamedTemporaryFile(dir=base / name):
            pass
    warnings = vault_settings(base, write=False)["warnings"]
    for name in FILES:
        if name == HOME:
            continue  # the home mixes user content and a generated section
        content = (SAMPLES / name).read_text(encoding="utf-8-sig").replace("agent/", base.name + "/")
        if not template_matches(base / name, content):
            warnings.append(f"雛形 {name} が同梱版と違います（初期設定の再実行で {name}.bak に退避して更新）")
    return warnings


def link(base, path):
    data = dict(vault=base.parent.name, path=path.relative_to(base.parent).as_posix())
    query = urlencode(dict(vault=data["vault"], file=data["path"])).replace("+", "%20")
    return {**data, "uri": "obsidian://open?" + query}


def lookup(hub, ident, digest):
    if layout.at(hub, CONFIG).exists():
        entry = read(hub / ".goalie/discovery/vault-export.json").get(ident, {})
        if entry.get("hash") == digest:
            return entry.get("note")


def safe(text):
    # Mask common credential formats and active markup. Prompts must also exclude confidential data.
    return "\n".join("（非表示）" if re.search(
        r"(?i)password|secret|token|authorization|bearer |api[_-]?key|gh[pousr]_|sk-[\w-]{12}|<|!\[|\x00"
        r"|private key|パスワード|機密|認証情報|https?://[^/\s]*@|\x60{3}(meta-bind|dataview|js)", line)
        else line for line in text.splitlines())


def field_text(value):
    return str(value).lower() if isinstance(value, bool) else str(value)


def scalar(value):
    if isinstance(value, str) and (not value or re.search(r'[:#\n"\[\]{}]|^[!&*|>%@\x60\' -]', value)):
        return json.dumps(value, ensure_ascii=False)
    return field_text(value)


def publish(path, raw, previous=None):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        stream.write(raw)
    try:
        if previous is None:
            runner.publish_new_file(tmp, path)
        elif path.read_bytes() == previous:
            os.replace(tmp, path)
        else:
            return False
        return True
    finally:
        tmp.unlink(missing_ok=True)


def create(path, fields, body):
    header = "".join(f"{k}: {scalar(v)}\n" for k, v in fields.items())
    publish(path, f"---\n{header}---\n{body}\n".encode())


def replace_section(body, heading, text):
    """本文の「## 見出し」の節を text に差し替える。無ければ「## 投稿」か「## 経過」の前（どちらも無ければ末尾）に足す。"""
    marker, block = f"## {heading}\n", f"## {heading}\n\n{text.strip()}\n\n"
    padded = "\n" + body
    start = padded.find("\n" + marker)
    if start >= 0:
        end = padded.find("\n## ", start + 1 + len(marker))
        end = len(padded) if end < 0 else end + 1
        return (padded[:start + 1] + block + padded[end:])[1:]
    at = padded.find("\n## 投稿\n")
    at = at if at >= 0 else padded.find("\n## 経過\n")
    if at >= 0:
        return (padded[:at + 1] + block + padded[at + 1:])[1:]
    return body.rstrip("\n") + "\n\n" + block


class Note:
    def __init__(self, path):
        self.path = path
        self.raw = path.read_bytes()
        self.nl = "\r\n" if b"\r\n" in self.raw else "\n"
        text = self.raw.decode("utf-8-sig").replace("\r\n", "\n")
        match = re.match(r"---\n(.*?)^---[ \t]*(?:\n|$)", text, re.S | re.M)
        if not match:
            raise ValueError("frontmatter")
        self.head, self.body = match[1], text[match.end():]
        self.fields = {}
        for key, value in re.findall(r"^([\w-]+):[ \t]*(.*)$", self.head, re.M):
            if key in self.fields:
                raise ValueError("duplicate property")
            value = value.strip()
            if value.startswith('"'):
                value = json.loads(value)
            elif value.startswith("'") and value.endswith("'"):
                value = value[1:-1].replace("''", "'")
            else:
                value = re.sub(r"\s+#.*", "", value)
            if value in ("|", ">", "|-", ">-", "|+", ">+"):
                block = re.search(rf"^{key}:.*\n((?:[ \t]+.*(?:\n|$))*)", self.head, re.M)
                value = block[1].strip() if block else ""
            self.fields[key] = value

    def update(self, fields, log="", append="", result="", sections=None):
        head, body = self.head, self.body
        stamp = now()
        for heading, text in (sections or {}).items():
            body = replace_section(body, heading, text)
        if fields.get("status") != self.fields.get("status") or not self.fields.get("status_at"):
            fields["status_at"] = stamp
        if log:
            line = f"[goalie] {log}"
            if line not in body.split("## 経過\n")[-1]:
                if "\n## 経過\n" not in "\n" + body:
                    body += "\n## 経過\n"
                body += f"\n- {stamp} {line}\n"
        if result and result not in body:
            if "## 結果\n" not in body:
                body += "\n## 結果\n"
            body = body.replace("## 結果\n", "## 結果\n\n" + result + "\n", 1)
        body += append
        if body == self.body and self.fields.get("updated_at") and all(
                self.fields.get(k) == field_text(v) for k, v in fields.items()):
            return True
        for key, value in {**fields, "updated_at": stamp}.items():
            if self.fields.get(key) == field_text(value):
                continue
            line = f"{key}: {scalar(value)}\n"
            head, count = re.subn(rf"^{key}:.*\n", lambda _: line, head, flags=re.M)
            if not count:
                head += line
        encoding = "utf-8-sig" if self.raw.startswith(b"\xef\xbb\xbf") else "utf-8"
        raw = f"---\n{head}---\n{body}".replace("\n", self.nl).encode(encoding)
        return publish(self.path, raw, self.raw)


def notes(base, folder, settle):
    for path in sorted((base / folder).rglob("*.md")):
        try:
            entry = path.lstat()
            if not stat.S_ISREG(entry.st_mode) or path.resolve() != path:
                continue
            # settle=0 は待たない。Windows のファイル時刻が直後の時計より僅かに
            # 先になる場合も、作成したノートを今回の処理で読み込む。
            if settle > 0 and time.time() - entry.st_mtime < settle:
                continue
            yield Note(path)
        except (ValueError, FileNotFoundError, IsADirectoryError):
            # A sync client may remove or replace the note while it is being scanned.
            continue


LABELS = dict(small="小", medium="中", large="大", readonly="読むだけ", local="ローカル",
              goal="目標", routine="業務", work="仕事", append="追記", external="外部操作")


def idea_fields(row):
    data = {key: safe(LABELS.get(row[key], row[key])).replace("\n", " ")
            for key in ("title", "why", "size", "risk", "suggested_route", "received_at")}
    if "visibility" in row:
        data["visibility"] = row["visibility"]
    data["route"] = data.pop("suggested_route")
    return data


def idea_create(base, row, digest, rev):
    fields = idea_fields(row)
    title = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", fields["title"])[:48]
    suffix = f" r{rev}" if rev > 1 else ""
    path = base / "ideas" / f"{row['id']} {title}{suffix}.md"
    panel = (base / "templates/判定.md").read_text(encoding="utf-8-sig")
    stamp = now()
    create(path, dict(note_type="goalie-proposal", proposal_id=row["id"], revision=rev,
                      proposal_hash=digest, **fields, status="判定待ち", status_at=stamp, updated_at=stamp,
                      decided_via="", work="", decision="", decision_reason="", seen=False),
           f"{panel}\n## 理由\n\n{fields['why']}\n\n## 出典\n\nハブの提案 {row['id']}\n"
           f"\n## メモ\n\n## 次にやること\n\n## 経過\n\n- {stamp} [goalie] 提案を受け付けた")
    return path


def decide(hub, g, queue, row, digest, note):
    f = note.fields
    choice = {"承認": "approve", "却下": "reject"}.get(f.get("decision"))
    reason = f.get("decision_reason", "").strip()
    if row.get("decision_conflict"):
        return True
    if row["status"] == "approved" and choice == "reject" and not reason:
        # An empty rejection must never become a valid inbox decision.
        row["decision_conflict"] = "obsidian"
        save(queue / f'{row["id"]}.json', row)
        return True
    if not choice or len(reason) > 4096 or (choice == "reject" and not reason):
        return False
    pid, rev = row["id"], row["revision"]
    ident = f"ob-{pid}-r{rev}-{choice}"
    if len(ident) > 128:
        ident = f"ob-{sha(pid)}-r{rev}-{choice}"
    inbox = layout.place(hub, "vault-decisions")
    inbox.mkdir(parents=True, exist_ok=True)
    path = inbox / (ident + g.DECISION_SUFFIX)
    if not path.exists():
        save(path, dict(type="goalie-proposal-decision", version=1, proposal_id=pid, revision=rev,
                        decision_id=ident, decision=choice, proposal_hash=digest,
                        decided_by="obsidian:" + getpass.getuser(), decided_at=now(),
                        reason=reason or "Obsidian で承認"), create=True)
    value = g.read_sync_decision(path, ident)
    ledger = queue.parent / "proposal-decisions.json"
    if value["proposal_hash"] != digest or value.get("revision") != rev or value["proposal_id"] != pid:
        return True
    entries = g.read_decision_ledger(ledger)
    if any(k != ident and k.casefold() == ident.casefold() for k in entries):
        return True
    return g.apply_sync_decision(queue, ledger, entries, value, "obsidian") == "conflicts"


def revise(path, row, digest, exports):
    """提案の版を書き出し済みの記録とそろえる。Vault は読み書きしない（提案キューの行だけを直す）。"""
    prev = exports.get(row["id"], {})
    rev = max(row.get("revision", 1), prev.get("revision", 1) + int(bool(prev) and prev["hash"] != digest))
    if (prev and (prev["hash"] != digest or prev["revision"] != rev)
            and row["status"] != "pending" and not row.get("execution_ref")
            and not row.get("registration")):
        # A started registration resumes by its marker; dropping it could register the work twice.
        row.update(status="pending", decision=None)
        for key in ("registration", "auto", "decision_conflict"):
            row.pop(key, None)
        save(path, row)
    if row.get("revision") != rev:
        row["revision"] = rev
        save(path, row)
    return prev, rev


def reconcile(hub, g):
    """判定待ちの提案の版だけをそろえる。Teams への書き出しの前に呼ぶ（ノートは vault 段が書く）。"""
    index = g.discovery.index_dir(hub)
    queue = index / "proposals"
    if queue.is_symlink():
        raise ValueError("提案キューのリンクは使えません")
    exports = read(index / "vault-export.json")
    for path in sorted(queue.glob("*.json")):
        try:
            row, digest = g.read_sync_proposal(path)
        except ValueError:
            continue
        if row["status"] == "pending":
            revise(path, row, digest, exports)


def ideas(hub, g, base, settle, *, export_only=False):
    index = g.discovery.index_dir(hub)
    queue = index / "proposals"
    if queue.is_symlink():
        raise ValueError("提案キューのリンクは使えません")
    registry = index / "vault-export.json"
    exports = read(registry)
    found = {}
    for note in notes(base, "ideas", settle):
        f = note.fields
        if f.get("note_type") == "goalie-proposal":
            key = (f.get("proposal_id"), f.get("revision"))
            found[key] = None if key in found else note
    outcomes = {r.get("proposal_id"): r for r in g.json_lines(index / "history.jsonl")
                if r.get("event") == "result"}
    cache = {}
    for path in sorted(queue.glob("*.json")):
        try:
            row, digest = g.read_sync_proposal(path)
        except ValueError:
            # Other queue formats are reported by goalie proposal export and must not block chat.
            continue
        pid = row["id"]
        if export_only and row["status"] != "pending":
            # Leave decided revisions intact for reconciliation during a full sync.
            continue
        prev, rev = revise(path, row, digest, exports)
        # ノートを作る・更新する・判定する直前に根拠の投稿を照合し、今の厳格な区分を提案とノートに写す。
        visibility, state = g.proposal_sources(hub, row, cache)
        if g.mark_private(row, visibility):
            save(path, row)
        held = state != "ok" and row["status"] == "pending"
        key = pid, str(rev)
        note = found.get(key)
        if key not in found and prev.get("revision") != rev and row["status"] == "pending":
            if held:
                # 根拠を確かめられない提案は、確かめられるまでノートを作らない。
                continue
            dest = idea_create(base, row, digest, rev)
            exports[pid] = dict(hash=digest, revision=rev, note=link(base, dest))
            save(registry, exports)
            continue
        if not note:
            continue
        if note.fields.get("proposal_hash") != digest:
            note.update(dict(status="衝突"), "提案ハッシュが一致しないため判定を保留")
            continue
        entry = dict(hash=digest, revision=rev, note=link(base, note.path))
        if prev != entry:
            exports[pid] = entry
            save(registry, exports)
        if row.get("visibility") == "private" and note.fields.get("visibility") != "private":
            note.update(dict(visibility="private"), "根拠が非共有になったため、非共有の提案として扱う")
        if export_only:
            continue
        if held:
            # 既存の衝突表示と同じく status で分かるようにし、判定は根拠が戻るまで台帳へ渡さない。
            note.update(dict(status="保留"), g.SOURCE_HELD[state])
            continue
        conflict = decide(hub, g, queue, row, digest, note)
        row = read(path)
        source = (row.get("decision") or {}).get("by", "").split(":")[0]
        via = {"teams": "Teams", "obsidian": "Obsidian"}.get(source, "自動" if row.get("auto") else "コマンド")
        status = {"approved": "承認", "rejected": "却下", "pending": "判定待ち"}[row["status"]]
        ref = row.get("execution_ref") or {}
        work = str(ref.get("work_id") or ref.get("job_id") or ref.get("kind") or "")
        log = ""
        if row.get("decision_conflict") or conflict:
            log, status = f"衝突（台帳 {status}・{via}）", "衝突"
        elif status == "判定待ち":
            via = ""
            if len(note.fields.get("decision_reason", "").strip()) > 4096:
                status, log = "理由待ち", "理由を4096文字以内で書いてください"
            elif note.fields.get("decision") == "却下" and not note.fields.get("decision_reason", "").strip():
                status, log = "理由待ち", "却下の理由を書いてください"
        elif ref:
            outcome = outcomes.get(pid, {})
            status = {"success": "完了", "failed": "失敗", "pending": "確認待ち"}.get(outcome.get("status"), "実行中")
            log = f"{status} {work} {safe(outcome.get('reason', ''))[:120]}".strip()
        else:
            log = f"{via} で{status}"
        note.update(dict(status=status, decided_via=via, work=work, **idea_fields(row)), log)


def blocks(body):
    parts = re.split(r"(?m)(?=^### )", body)
    messages = []
    for part in parts:
        if re.match(r"### 人(?:\s|$)", part):
            message = re.sub(r"%%.*?%%", "", part.partition("\n")[2], flags=re.S).strip()
            messages.append(message)
    return parts[1:], messages


def section(body, title):
    match = re.search(rf"^## {title}[ \t]*\n(.*?)(?=^## |\Z)", body, re.M | re.S)
    return match[1].strip() if match else ""


def question_parts(report):
    question, choices = [], []
    for line in report.splitlines():
        option = re.fullmatch(r"- 選択肢[:：][ \t]*(.*)", line)
        # Keep report text inert even when a line contains a heading or inline plugin code.
        plain = safe(option[1] if option else line).translate(str.maketrans("`[]#%~", "｀［］＃％～"))
        if option:
            if plain.strip() and len(choices) < 6:
                choices.append(plain.strip()[:160])
        else:
            question.append(plain)
    text = "\n".join(question).strip()[:2000]
    return text or "確認事項", choices


def hint_choices(hint, text):
    missing, marker, candidates = hint.partition(" は見つかりません。候補 ")
    if not marker:
        return []
    for name, required, dry, source, _ in tools.extract(text, []):
        if source == "explicit" and name == missing:
            prefix = "use: " if required else "prefer: "
            suffix = "（試運転）" if dry else ""
            names = [c.strip() for c in candidates.split("、")]
            return [prefix + candidate + suffix for candidate in names
                    if re.fullmatch(r"[\w./-]{1,145}", candidate) and safe(candidate) == candidate][:6]
    return []


def draft_answer(base, note, state, question, choices):
    parent = note.fields["request_id"]
    key = [parent, state.get("job"), state.get("answer_id"), question, choices]
    ident = "ob-answer-" + sha(json.dumps(key))[:32]
    dest = base / "requests" / f"{ident} 回答.md"
    state.update(draft_id=ident, draft_question=question, draft_choices=choices)
    source = note.path.relative_to(base.parent).with_suffix("").as_posix()
    template = Note(SAMPLES / "templates/回答.md").body
    controls = template.split("## 選択肢")[0]
    boxes = "\n".join("- [ ] " + choice for choice in choices)
    body = (f"[[{source}|元の依頼]]\n\n## 確認事項\n\n{question}\n\n{controls}"
            f"## 選択肢\n\n{boxes}\n\n## 回答\n")
    stamp = now()
    try:
        create(dest, dict(note_type="goalie-answer", request_id=ident, parent=parent, submit=False,
                          status="下書き", progress="", created=stamp, updated_at=stamp), body)
    except FileExistsError:
        pass  # A previous attempt may have published the draft before projecting the request.


def answer_text(answer):
    choices = [c.strip() for c in re.findall(
        r"^- \[[xX]\][ \t]+(.+)$", section(answer.body, "選択肢"), re.M) if c.strip()]
    text = "\n".join([*choices, section(answer.body, "回答")]).strip()
    if len(choices) > 1 or not text:
        reason = "選択肢は1つまでにしてください" if len(choices) > 1 else "選択肢を選ぶか回答を記入してください"
        if answer.fields.get("progress") != reason:
            answer.update(dict(status=answer.fields.get("status", "下書き"), progress=reason))
        return ""
    return text


def notify(config, base, note, event, status):
    if config.get("outbox"):
        path = Path(config["outbox"]) / f"{sha(event)}.notification.json"
        if not path.exists():
            save(path, dict(type="goalie-note", version=1, notification_id=sha(event),
                            status=status, note=link(base, note.path)), create=True)


def enqueue(box, state, path):
    job = state["job"]
    if state.get("submitted") == job:
        return
    # Recover an interrupted submission without publishing the same job a second time.
    if any((box / s / f"{job}.md").exists() for s in runner.STATES):
        state["submitted"] = job
        save(path, state)
        return
    if state.get("fast") and not state.get("attempted"):
        state["attempted"] = True
        save(path, state)
        stage, selected, _, config = runner.engine_choice(box, dict(
            stage="chat", to=state["folder"], target_name=state["target"]))
        if selected == "kiro" and state["fast"].strip() and runner.allowed_target(box, state["folder"]):
            answer, reason, cost = runner.run_kiro(box, job, stage, state["fast"], None, config)
            if answer:
                state.update(engine="Kiro", answer=answer["report"], credits=cost)
                save(path, state)
                return
        state["progress"] = "高速レーンが使えないため通常レーンで受けた"
        save(path, state)
    if "answer" not in state:
        if state["target"] == runner.AUTO:
            runner.submit(box, state["prompt"], to=runner.AUTO, choices=runner.load_hub_choices(box), job_id=job)
            state["submitted"] = job
            save(path, state)
            return
        if state["target"] and runner.targets(box).get(state["target"]) != state["folder"]:
            raise ValueError("受付後に振り先が変更されました")
        runner.submit(box, state["prompt"], to=state["folder"], target_name=state["target"],
                      job_id=job, directives=state["directives"])
        state["submitted"] = job
        save(path, state)


def project(note, state, chat, append="", result="", *, reset_submit=False):
    fields = dict(status=state["status"], job=state.get("job", ""), progress=state["progress"])
    if chat:
        if reset_submit:
            fields["submit"] = False
        if note.fields.get("seen") == "true":
            fields.update(seen_at=now(), seen=False)
        fields.update(handled_seq=state.get("seq", 0), turn=state.get("turn", 0),
                      replied_at=state.get("replied_at", ""))
    log = "" if chat else state["progress"]
    if not chat and state["status"] == "確認待ち" and state.get("draft_id"):
        log += f" [[{state['draft_id']} 回答|回答を開く]]"
    return note.update(fields, log, append, result)


def validated_tools(hub, note, state, seq, target, folder, text, ident):
    """Bind one-off authorization to the submitted text, destination and catalog revision."""
    state.pop("approval", None)
    context = [ident, seq, target, folder, text, note.body.split("## 経過")[0], note.fields.get("parent")]

    def approved(item):
        if item["kind"] == "statemachine":
            return False  # Approval of machine versions belongs to the routines registry.
        key = sha(json.dumps([context, item], sort_keys=True))
        pid = "p" + key[:32]
        record = hub / ".goalie/discovery/proposals" / (pid + ".json")
        if not record.exists():
            save(record, dict(id=pid, status="pending", revision=1, received_at=now(), tool_approval=key,
                              title=f"{target} で {item['name']} を今回だけ使用する",
                              why=f"{ident} 送信 {seq} のツール指示を確認してください（{key[:12]}）",
                              size="small", risk="external", suggested_route="one-shot",
                              evidence=[{"kind": "tool_approval", "digest": key}], signal_ids=[]), create=True)
        row = read(record)
        if (row.get("tool_approval") == key and row.get("status") == "approved"
                and not row.get("decision_conflict") and not row.get("auto")):
            return True
        state["approval"] = pid
        return False

    return tools.resolve(hub / runner.BOX_NAME, target, text, approved=approved, strict=True)


def receive(box, config, base, note, state, path, seq, chat, changed):
    job = state["job"]
    enqueue(box, state, path)
    result_path = box / "results" / f"{job}.md"
    if "answer" not in state and not result_path.is_file() and not any(
            (box / s / f"{job}.md").exists() for s in runner.STATES):
        state.pop("submitted", None)
        enqueue(box, state, path)  # Recover a crash between saving state and enqueueing.
    result = ("ok", state["answer"]) if "answer" in state else (
        runner.parse_result(result_path.read_text(encoding="utf-8-sig")) if result_path.is_file() else None)
    if not result:
        if any((box / s / f"{job}.md").exists() for s in ("running", "dispatched")):
            state.update(status="実行中", progress="作業を始めた")
        if state.get("directives") and state.get("milestones", 0) < 5:
            mark = runner.own_mark(box, job, {"to": state["folder"]})
            if mark:
                for entry in mark[1].glob("*.json"):
                    ledger = read(entry)
                    if ledger.get("job_id") != job:
                        continue
                    for name, machine in ledger.get("machines", {}).items():
                        current = machine.get("state")
                        if current and state.get("last_state") != current:
                            state.update(last_state=current, milestones=state.get("milestones", 0) + 1)
                if state.get("last_state"):
                    state.update(progress="作業中 " + safe(str(state["last_state"]))[:80])
        if runner.job_meta(box, "pending", job).get("attempt") == 2:
            state.update(status="送信待ち" if chat else "受付", progress="証拠なし。再試行待ち")
        if seq > state["seq"]:
            state["progress"] = "次の発言は返信の後に送ります"
        if read(path) != state:
            save(path, state)
        project(note, state, chat)
        return
    status, report = result
    if state.get("target") == runner.AUTO:
        for place in ("done", "running", "dispatched"):
            routed = runner.job_meta(box, place, job).get("routed")
            if isinstance(routed, str):
                state["routed"] = routed   # 続きの発言・回答も同じ振り先に渡す
                break
    stamp = state.setdefault("reply_stamp", now())
    save(path, state)
    report = report.split("\n## 作業の記録")[0].strip()
    if not chat and report.startswith(("確認事項:", "確認事項：")):
        question, choices = question_parts(report)
        state.update(status="確認待ち", progress=question.splitlines()[0][:180], question=question, active=False)
        draft_answer(base, note, state, question, choices)
        state.pop("reply_stamp", None)
        if project(note, state, False):
            notify(config, base, note, job + "-question", "確認待ち")
            save(path, state)
        return
    text = safe(report)
    status = "完了" if status == "ok" else "失敗"
    state.update(status=status, progress="返信した" if chat and status == "完了" else status,
                 active=False, replied_at=stamp)
    append = summary = ""
    shown_target = state.get("routed", runner.AUTO) if state["target"] == runner.AUTO else state["target"]
    if chat:
        state["turn"] = state.get("turn", 0) + 1
        state["followup"] = state["engine"] == "Copilot" and text.endswith(("?", "？"))
        warning = "".join(f"> - 送信済みの発言 #{k} が書き換えられています（再送は新しい発言で）\n" for k in changed)
        if f"· job {job} ·" not in note.body:
            text = re.sub(r"(?m)^### ", "#### ", text)
            append = (f"\n\n### エージェント {stamp[:16].replace('T',' ')} [goalie]\n{text}\n\n"
                      f"> [!info]- 経過\n> - {state['accepted']}\n{warning}"
                      f"> - {status} · job {job} · {state['engine']}（{shown_target}）\n")
    else:
        summary = f"{text[:180]}\n\n結果 `{result_path}`"
        for artifact in read(runner.artifact_manifest(box, job)).get("artifacts", []):
            summary += f"\n- 成果物 `{artifact}`"
    if project(note, state, chat, append, summary):
        if state["engine"] != "Kiro":
            notify(config, base, note, job, status)
        for key in ("answer", "prompt", "fast", "attempted", "reply_stamp"):
            state.pop(key, None)
        save(path, state)


def process(hub, config, base, note, answers, chat):
    box = hub / runner.BOX_NAME
    f = note.fields
    ident = f.get("thread_id" if chat else "request_id", "")
    if not re.fullmatch(r"th-[A-Za-z0-9_-]{1,96}" if chat else r"ob-[A-Za-z0-9_-]{1,96}", ident):
        return
    path = hub / ".goalie" / ("threads" if chat else "requests") / f"{ident}.json"
    state = read(path)
    seq = f.get("submit_seq", "0") if chat else str(int(f.get("submit") == "true"))
    if not re.fullmatch(r"[0-9]{1,12}", seq):
        return
    seq = int(seq)
    if chat:
        # Resume pending approvals with the same sequence after the checkbox resets.
        handled = state.get("seq", 0)
        legacy = seq
        seq = max(legacy, handled + int(f.get("submit") == "true"))
    parts, messages = blocks(note.body)
    hashes = state.get("hashes", {})
    changed = [k for k, h in hashes.items() if int(k) > len(messages) or sha(messages[int(k)-1]) != h]
    if state.get("active"):
        receive(box, config, base, note, state, path, seq, chat, changed)
        return
    answer = None
    response = ""
    if not chat and state.get("status") == "確認待ち":
        used = set(state.get("answer_ids", []))
        if state.get("answer_id"):
            used.add(state["answer_id"])
        candidates = sorted(answers.get(ident, []), key=lambda n: (
            n.fields["request_id"] != state.get("draft_id"), n.fields["request_id"]))
        for candidate in candidates:
            aid = candidate.fields["request_id"]
            if aid in used or (re.fullmatch(r"ob-answer-[0-9a-f]{32}", aid) and aid != state.get("draft_id")):
                continue
            response = answer_text(candidate)
            if response:
                answer = candidate
                break
    if state.get("approval") and seq == state.get("seq"):
        proposal = read(hub / ".goalie/discovery/proposals" / (state["approval"] + ".json"))
        if proposal.get("status") == "approved" and not proposal.get("decision_conflict"):
            state["seq"] -= 1
            if not answer:
                response = state.pop("approval_response", "")
        elif proposal.get("status") == "rejected":
            state.update(status="失敗", progress="ツールの使用が却下されました")
            state.pop("approval", None)
            state.pop("approval_response", None)
            save(path, state)
    if seq <= state.get("seq", 0) and not (answer and state.get("status") == "確認待ち"):
        if chat and not state and f.get("seen") == "true":
            note.update(dict(seen_at=now(), seen=False, status=f.get("status", "下書き")))
        if state:
            if not chat and state.get("status") == "確認待ち" and not answer:
                draft_answer(base, note, state, state.get("draft_question") or state.get("question")
                             or state.get("progress") or "確認事項", state.get("draft_choices", []))
                save(path, state)
            project(note, state, chat)
            if not chat and state["status"] == "完了" and f.get("followup") == "true" and not state.get("child"):
                child = "ob-" + sha(ident + "-followup")[:20]
                dest = base / "requests" / f"{child} 続き.md"
                if not dest.exists():
                    create(dest, dict(note_type="goalie-request", request_id=child, parent=ident,
                                      submit=False, target=f.get("target", ""), created=now(), updated_at=now(),
                                      status="下書き"), "## 依頼\n\n\n## 結果\n\n## 経過\n")
                state["child"] = child
                save(path, state)
        return
    new = {str(i): msg for i, msg in enumerate(messages, 1) if msg and str(i) not in hashes}
    if not state and chat:
        # Imported threads may already contain replies.
        previous = re.split(r"(?m)^### エージェント .*?\[goalie\]", note.body)
        if len(previous) > 1:
            old = len(messages) - len(blocks(previous[-1])[1])
            hashes.update({k: sha(new.pop(k)) for k in list(new) if int(k) <= old})
            state["turn"] = len(previous) - 1
    text = "\n".join(new.values()) if chat else section(note.body, "依頼")
    if answer:
        state["answer_ids"] = sorted(used | {answer.fields["request_id"]})
        state["answer_id"] = answer.fields["request_id"]
    if response:
        text = response
        if state.get("question"):
            text = section(note.body, "依頼") + "\n" + text
    if chat and not text:
        seq = max(handled, legacy)
    state.update(seq=seq, hashes=hashes)
    if not text:
        state.update(status=state.get("status", "下書き"), progress="新しい発言がありません")
    else:
        # No target and no default: a folder session in the hub (always registered in the app) runs it.
        target = f.get("target") or runner.load_targets(box).get("default") or ""
        if target == runner.AUTO and state.get("routed") in runner.targets(box):
            target = state["routed"]
        folder = runner.targets(box).get(target) if target else str(hub.resolve())
        if target == runner.AUTO:
            # ハブの Copilot が登録済みの振り先から選ぶ。ツールの確認は振り先ごとなので、ここではできない。
            items, hint, folder = [], "", ""
            state.pop("approval", None)
            if any(source == "explicit" for *_, source, _ in tools.extract(text, [])):
                hint = "use: や prefer: を使うときは、振り先を登録名で指定してください"
            else:
                try:
                    runner.load_hub_choices(box)
                except (OSError, ValueError) as error:
                    hint = f"振り先を自動で選べません。{error}"
        else:
            items, hint = validated_tools(hub, note, state, seq, target, folder, text, ident)
        if target and target != runner.AUTO and (not folder or not Path(folder).is_dir()):
            hint = "登録済みの振り先を指定してください"
        if not state.get("approval"):
            hashes.update({k: sha(v) for k, v in new.items()})
        if hint and not hint.startswith("候補 "):
            if "は見つかりません" in hint:
                state["correction"] = safe(hint).split()[0]
            if state.get("approval"):
                hint += " " + state["approval"]
            state.update(status="確認待ち", progress=safe(hint))
            if not chat:
                state["approval_response"] = safe(response) if state.get("approval") else ""
                question, _ = question_parts(hint)
                draft_answer(base, note, state, question, hint_choices(hint, text))
            notify(config, base, note, ident + str(seq) + hint, "確認待ち")
        else:
            job = f"{ident}-t{state.get('turn', 0)+1}" if chat else ident
            if not chat and state.get("question"):
                turn = state.get("resume_count", int(state.get("job") == ident + "-answer")) + 1
                state["resume_count"] = turn
                job += "-answer" if turn == 1 else f"-answer-{turn}"
            snapshot = note.body
            if len(snapshot.encode()) > 32768 and chat:
                snapshot = "".join("\n".join(p.splitlines()[:2]) + "\n" for p in parts[:-6]) + "".join(parts[-6:])
            if chat:
                snapshot = f"今回の発言 #{', #'.join(new)}\n{snapshot}"
            elif response:
                snapshot += "\n## 確認事項\n" + state.get("question", state.get("progress", ""))
                snapshot += "\n## 回答\n" + response
            if f.get("parent"):
                snapshot += "\n親の参照 " + f["parent"]
            progress = f"受け付けた（振り先 {'自動選択' if target == runner.AUTO else target or 'ハブ'}）"
            if items:
                for item in items:
                    item["text"] = safe(item["text"])
                    item["shape"] = sha(re.sub(r"\d+", "#", text))[:16]
                if len(items) == 1:
                    for key in ("correction", "trigger", "suggested"):
                        if key in state:
                            items[0][key] = state.pop(key)
                state.pop("suggested", None)   # 複数の指示とは結び付けない
                progress += " ツール指示 " + "、".join(i["name"] + ("（必須）" if i["required"] else "（推奨）") for i in items)
            elif hint:
                state["trigger"] = safe(text)[:40]
                shown = re.match(r"候補 use: ([\w.-]+)", hint)
                if shown:
                    state["suggested"] = shown[1]   # 次の送信の use: と比べて、提示の採用・修正を学習に残す
                progress += " " + hint
            else:
                # 提示を無視して送った依頼の後で、古い提示を人の判断に結び付けない。
                state.pop("trigger", None)
                state.pop("suggested", None)
            if f.get("target") and target == f["target"]:
                # 依頼ノートに人が書いた振り先。同じノートの続き（チャットの各回・回答後の再開）は数え直さない。
                runner.record_pick(box, ident, target, text)
            guidance = "Vault は編集せず、機密を含めない返信を、渡された手順どおりに報告。"
            if not chat:
                guidance += "確認が必要なら報告の先頭に「確認事項: 質問」を書く。続けて任意で「- 選択肢: ...」を1行1件、最大6件まで書ける。"
            state.update(milestones=0, last_state="", active=True, status="送信待ち" if chat else "受付", engine="Copilot",
                         target=target, folder=folder, job=job, directives=items, accepted=progress, progress=progress,
                         prompt=guidance + "\n" + safe(snapshot))
            if (chat and target != runner.AUTO and not items and f.get("lane") != "通常" and len(text) <= 400 and not state.get("followup")
                    and not re.search(r"\[\[|\]\(|添付|https?://|書き込|作成|編集|更新", text)
                    and not any(i["kind"] == "statemachine" and target in i["targets"]
                                and i.get("title") and i["title"] in text for i in tools.entries(box))):
                fast = "".join(parts[-3:])
                if len(fast.encode()) <= 8192:
                    state["fast"] = safe(fast)
    save(path, state)
    if answer:
        answer.update(dict(status="受付", progress="回答を受け付けました"))
    if state.get("active"):
        enqueue(box, state, path)
    project(note, state, chat, reset_submit=chat)


EVENT_INBOX = Path(".goalie/event-inbox")


def event_ledger(hub, ident):
    return layout.place(hub, "events") / (sha(ident) + ".json")


def event_reserve(hub, base, ident, category, summary, ref=""):
    """一覧ノートの場所を決めて台帳に予約する。Vault には書かない（ノートは vault 段の export が作る）。"""
    ledger = event_ledger(hub, ident)
    if ledger.exists():
        return read(ledger)
    stamp = now()
    name = dt.datetime.fromisoformat(stamp).strftime("%Y%m%d-%H%M")
    path = base / "events" / stamp[:7] / f"{name} {category} {sha(ident)[:12]}.md"
    entry = dict(note=link(base, path), pending=dict(
        category=category, summary=safe(summary).split("\n")[0][:140], ref=ref, created=stamp))
    save(ledger, entry)
    return entry


def events(hub, ident, category, summary, ref=""):
    """一覧ノートを作る（vault 段だけが呼ぶ）。予約済みなら予約した場所と時刻で作る。"""
    config = read(layout.at(hub, CONFIG))
    if not config:
        return None
    base = root(config)
    entry = event_reserve(hub, base, ident, category, summary, ref)
    pending = entry.get("pending")
    if not pending:
        return entry["note"]
    path = base.parent / entry["note"]["path"]
    folder = path.parent
    if folder.resolve() != folder or folder.parent != base / "events":
        raise ValueError("events にリンクは使えません")
    folder.mkdir(parents=True, exist_ok=True)   # 人が events/ ごと消していても作り直す
    if not path.exists():
        stamp = pending["created"]
        create(path, dict(note_type="goalie-event", event_id=ident, category=pending["category"],
                          title=pending["category"], summary=pending["summary"], created=stamp, updated_at=stamp,
                          ref=pending["ref"], seen=False, pinned=False),
               f"`INPUT[toggle:seen]` 読んだ ・ `INPUT[toggle:pinned]` 残す\n\n## 要約\n\n{pending['summary']}"
               f"\n\n## 参照\n\n{pending['ref']}")
    save(event_ledger(hub, ident), dict(note=entry["note"]))
    return entry["note"]


def event_link(hub, ident, category, summary, ref=""):
    """結果・滞留の通知用。ノートの場所を予約して受け口に置き、リンクだけを返す。

    Vault には書かない（Vault に書くのは vault 段だけ）。ノートは次の vault 段の export が作る。
    Vault が無い・書けなくても、Teams への書き出しは止めない。
    """
    try:
        config = read(layout.at(hub, CONFIG))
        if not config:
            return None
        entry = event_reserve(hub, root(config), ident, category, summary, ref)
        if entry.get("pending"):
            inbox = layout.at(hub, EVENT_INBOX)
            if inbox.is_symlink():
                raise ValueError("event-inbox にリンクは使えません")
            inbox.mkdir(parents=True, exist_ok=True)
            event = inbox / f"{sha(ident)}.json"
            if not event.exists():
                save(event, dict(notification_id=ident, category=category, summary=entry["pending"]["summary"],
                                 ref=ref))
        return entry["note"]
    except (OSError, ValueError, KeyError) as error:
        print(f"vault: 出来事一覧を予約できません: {error}", file=sys.stderr)
        return None


def grouped_notes(base, folder, key, settle):
    """id ごとにノートをまとめる。同じ id が 2 つ以上あるまとまりは受け付けない。"""
    grouped = {}
    for note in notes(base, folder, settle):
        grouped.setdefault(note.fields.get(key, "").casefold(), []).append(note)
    return list(grouped.values())


def blocked(note, chat, duplicate):
    """受け付けられない理由を 1 行で返す。受け付けられるなら空文字。"""
    f = note.fields
    kind, key, prefix = ("goalie-thread", "thread_id", "th-") if chat else ("goalie-request", "request_id", "ob-")
    ident = f.get(key, "")
    if f.get("note_type") != kind:
        return f"note_type が {kind} ではありません"
    if not ident:
        return f"{key} が空です"
    if "<%" in ident:
        if ident.startswith(prefix):
            return f"{key} に未展開の Templater 式が含まれています"
        return f"{key} が {prefix} で始まっていません（Templater未展開の可能性）"
    if not ident.startswith(prefix):
        return f"{key} が {prefix} で始まっていません"
    if not re.fullmatch(re.escape(prefix) + r"[A-Za-z0-9_-]{1,96}", ident):
        return f"{key} は {prefix} の後を英数字・-・_ の96文字以内にしてください"
    if duplicate:
        return f"同じ {key} のノートが複数あります"
    return ""


def accept(hub, config, base, group, answers, chat):
    for note in group:
        if not chat and note.fields.get("note_type") == "goalie-answer":
            continue  # 回答は元の依頼の受付で読む。
        reason = blocked(note, chat, len(group) > 1)
        if not reason:
            process(hub, config, base, note, answers, chat)
        elif note.fields.get("submit") == "true":
            # 受付後も依頼の submit は残るため、既存の進捗は保護する。
            if note.fields.get("status") not in (None, "", "下書き") and note.fields.get("progress"):
                continue
            # 送ったのに動かない理由を見えるようにする。下書きのまま、submit も残す。
            # 同じ理由なら Note.update が書き直さない（updated_at も進めない）。
            note.update(dict(status=note.fields.get("status") or "下書き", progress=reason))


def prepare(hub, settle):
    config = read(layout.at(hub, CONFIG))
    if not config:
        return None
    base = root(config)
    settle = config.get("settle_sec", 10) if settle is None else settle
    if not isinstance(settle, int) or settle < 0:
        raise ValueError("settle_sec は非負整数です")
    return config, base, settle


def import_notes(hub, g, settle=None):
    """vault 段の前半。人の欄（判定・依頼・相談）と inbox の新着を読み、台帳と受け箱へ渡す。"""
    prepared = prepare(hub, settle)
    if prepared is None:
        return
    config, base, settle = prepared
    import event_list
    with g.locked(hub):
        # 出来事一覧で選ばれた下書きを先に提案キューへ入れる。
        # 失敗しても判定・依頼・スレッドの同期は止めない。
        try:
            event_list.sync(hub, g, base, config, settle)
        except (OSError, ValueError) as error:
            print(f"vault: 出来事一覧を更新できません: {error}", file=sys.stderr)
        ideas(hub, g, base, settle)
    runner.ensure_box(hub / runner.BOX_NAME)
    with runner.result_export_lock(hub / ".goalie/.obsidian.lock"):
        requests = grouped_notes(base, "requests", "request_id", settle)
        answers = {}
        for n, *rest in requests:
            if (not rest and n.fields.get("note_type") == "goalie-answer"
                    and n.fields.get("submit") == "true" and n.fields.get("request_id")):
                answers.setdefault(n.fields.get("parent"), []).append(n)
        for group in requests:
            accept(hub, config, base, group, answers, False)
        for group in grouped_notes(base, "threads", "thread_id", settle):
            accept(hub, config, base, group, {}, True)


def export_notes(hub, g, settle=None):
    """vault 段の後半。ハブの段が台帳に置いた状態（新しい提案・結果・滞留の通知）をノートに反映する。"""
    prepared = prepare(hub, settle)
    if prepared is None:
        return
    config, base, settle = prepared
    import event_list
    with g.locked(hub):
        ideas(hub, g, base, settle, export_only=True)
        try:
            event_list.link(hub, g, base, config)
        except (OSError, ValueError) as error:
            print(f"vault: 出来事ノートに提案のリンクを書けません: {error}", file=sys.stderr)
    with runner.result_export_lock(hub / ".goalie/.obsidian.lock"):
        inbox = layout.at(hub, EVENT_INBOX)
        if inbox.is_symlink():
            return
        for event in sorted(inbox.glob("*.json")):
            if event.is_symlink():
                continue
            # Files come from outside integrations; one torn or malformed file must not stop every sync.
            try:
                row = read(event)
                # JSON escapes can represent lone surrogates that cannot be written to a note.
                for field in ("notification_id", "summary"):
                    if isinstance(row.get(field), str):
                        row[field].encode("utf-8")
            except (OSError, ValueError, RecursionError) as error:
                print(f"vault: event-inbox を読めません {event.name}: {error}", file=sys.stderr)
                continue
            if not (isinstance(row, dict) and row.get("category") in ("期限", "通知", "結果")
                    and isinstance(row.get("notification_id"), str) and row["notification_id"].strip()
                    and isinstance(row.get("summary"), str)):
                print(f"vault: event-inbox の形式が不正です {event.name}", file=sys.stderr)
                continue
            events(hub, row["notification_id"], row["category"], row["summary"])


def sync(hub, g, settle=None):
    """手で動かすとき・旧 DAG 用。import と export を続けて行う。"""
    import_notes(hub, g, settle)
    export_notes(hub, g, settle)
