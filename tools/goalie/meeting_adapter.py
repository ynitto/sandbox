"""PAD の Teams 会議 JSON をローカルの情報インテークへ取り込む。

1 資料 1 JSON (schema_version=1, source=teams-meeting)。会議の開催回ごとに
thread_id を共有し、文字起こしと AI 議事録を別項目として保持する。
元ファイルには触れず、ネットワーク・LLM・外部投稿は使わない。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from contextlib import nullcontext
from pathlib import Path
from urllib.parse import urlsplit

import intake
import layout
import runner

SOURCE = "teams-meeting"
ADAPTER = "meeting_adapter/1"
MAX_JSON = 16 * 1024 * 1024
STATE = "meeting-adapter.json"
LOCK = "meeting-adapter.lock"


def key(*values: str) -> str:
    return hashlib.sha256(json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def text_field(packet, name, *, required=True) -> str:
    value = packet.get(name, "")
    if not isinstance(value, str) or (required and not value.strip()) or "\0" in value or "\n" in value or "\r" in value:
        raise ValueError(f"{name} が不正です")
    return value.strip()


def moment(value: str) -> dt.datetime:
    parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("日時にはタイムゾーンが必要です")
    return parsed


def parse(packet: dict) -> dict:
    if not isinstance(packet, dict) or type(packet.get("schema_version")) is not int or packet["schema_version"] != 1 or packet.get("source") != SOURCE:
        raise ValueError("会議 JSON v1 ではありません")
    scope, event, meeting, artifact, kind = (text_field(packet, k) for k in ("scope", "event_id", "meeting_id", "artifact_id", "kind"))
    call = text_field(packet, "call_id", required=False)
    start, end, created = (text_field(packet, k) for k in ("start_at", "end_at", "artifact_created_at"))
    if moment(start) > moment(end):
        raise ValueError("会議の開始・終了日時が不正です")
    moment(created)
    title = text_field(packet, "title", required=False) or "Teams 会議"
    url = text_field(packet, "url", required=False)
    if url:
        parsed = urlsplit(url)
        if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
            raise ValueError("予定表 URL が不正です")
        # 会議参加 URL・パスコードをアーカイブの参照先にはしない。
        if parsed.hostname == "teams.microsoft.com" and (parsed.path.startswith("/l/meetup-join/") or parsed.path.startswith("/meet/")):
            url = ""
    content = packet.get("content")
    if kind == "transcript" and isinstance(content, str) and content.strip():
        # VTT の発言者タグは HTML と誤認されてフィードから発言全体が隠れないよう、
        # 表示用に話者名へ変換する。時刻・発言本文は保持し、PAD の原本は変えない。
        transcript = re.sub(r"<v[ \t]+([^<>\r\n]+)>", r"\1: ", content, flags=re.I)
        transcript = re.sub(r"</v>", "", transcript, flags=re.I)
        body = "## 文字起こし\n\n" + transcript + ("" if transcript.endswith("\n") else "\n")
    elif kind == "recap" and isinstance(content, dict) and any(content.get(k) for k in ("meetingNotes", "actionItems")):
        # 返された議事録・タスクをそのまま保持し、別の会議情報や参加用の秘密はコピーしない。
        body = "## AI 議事録・アクション項目\n\n```json\n" + json.dumps(
            {k: content[k] for k in ("meetingNotes", "actionItems") if k in content}, ensure_ascii=False, indent=2, sort_keys=True
        ) + "\n```\n"
    else:
        raise ValueError("資料種別または本文が不正です")
    external = "artifact-" + key(scope, meeting, kind, artifact)
    thread = "meeting-" + key(scope, meeting, event)
    return dict(external_id=external, title=title, body=f"会議: {title}\n開催: {start} ～ {end}\n\n{body}",
                fields=dict(thread_id=thread, channel=SOURCE, posted_at=created, url=url, adapter=ADAPTER,
                            thread_rule="meeting-occurrence", origin_hash=key(body)), call=(scope, meeting, call) if call else None,
                folder=f"{SOURCE}/{key(scope)[:16]}")


def read_bindings(path: Path) -> dict:
    # 台帳は inbox の掃除や元ファイルの移動とは独立した開催回の正本。
    # 破損した場合に空として扱うと別開催回を誤って取り込むので停止する。
    if path.is_symlink():
        raise ValueError("会議の開催回台帳にリンクがあります")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    if (not isinstance(data, dict) or type(data.get("version")) is not int
            or data["version"] != 1 or not isinstance(data.get("bindings"), dict)
            or not all(re.fullmatch(r"(?:call|artifact)-[0-9a-f]{64}", k)
                       and isinstance(v, str) and re.fullmatch(r"meeting-[0-9a-f]{64}", v)
                       for k, v in data["bindings"].items())):
        raise ValueError("会議の開催回台帳が不正です")
    return data["bindings"]


def run(hub: Path, src: Path, options: dict | None = None, dry_run=False) -> tuple[dict, list]:
    lock = layout.old_path(hub, LOCK)
    if lock.is_symlink() or not lock.resolve().is_relative_to(hub.resolve()):
        raise ValueError("会議アダプタのロックにリンクがあります")
    # dry-run はロックファイルも台帳も作らない。実際の実行で必ず再確認する。
    with nullcontext() if dry_run else runner.result_export_lock(lock):
        state = layout.place(hub, STATE)
        if not state.resolve().is_relative_to(hub.resolve()):
            raise ValueError("会議の開催回台帳の場所が不正です")
        return _run(hub, src, options, dry_run, state, read_bindings(state))


def _run(hub: Path, src: Path, options: dict | None, dry_run: bool, state: Path, bindings: dict) -> tuple[dict, list]:
    root = intake.read_root(hub)
    if root is None:
        raise ValueError("情報インテークのルートが未設定です")
    if not src.is_dir() or src.is_symlink() or root.is_symlink():
        raise ValueError("会議 JSON のフォルダまたは情報インテークのルートが不正です")
    if src.resolve().is_relative_to(root.resolve()) or root.resolve().is_relative_to(src.resolve()):
        raise ValueError("会議 JSON は情報インテークの外に置いてください")
    options = options or {}
    status = options.get("status", "open")
    if status not in ("open", "done"):
        raise ValueError("status が不正です")
    counts = {"新規": 0, "更新": 0, "変更なし": 0, "保留": 0}
    entries, conflicts, calls = {}, set(), {}
    for path in intake._files(src, (".json",)):
        if path.is_symlink():
            counts["保留"] += 1
            continue
        try:
            intake.verify_private_git_path(path)
            with path.open("rb") as stream:
                raw = stream.read(MAX_JSON + 1)
            if len(raw) > MAX_JSON:
                raise ValueError("会議 JSON が上限を超えています")
            packet = json.loads(raw.decode("utf-8-sig"))
            item = parse(packet)
        except (OSError, ValueError, RecursionError):
            counts["保留"] += 1
            continue
        ident, thread = item["external_id"], item["fields"]["thread_id"]
        if item["call"]:
            calls.setdefault(item["call"], set()).add(thread)
        if ident in entries:
            if entries[ident] != item:
                conflicts.add(ident)
        else:
            entries[ident] = item
    rows = []
    for ident, item in entries.items():
        path = root / item["folder"] / intake._filename(SOURCE, ident)
        fields = dict(item["fields"], status=status)
        binding_keys = [ident]
        if item["call"]:
            binding_keys.append("call-" + key(*item["call"]))
        thread = fields["thread_id"]
        if (ident in conflicts or (item["call"] and len(calls[item["call"]]) != 1)
                or any(bindings.get(k, thread) != thread for k in binding_keys)):
            counts["保留"] += 1
            continue
        # 同じ資料が別の開催回のものとして入力された場合は先の写しを上書きしない。
        if ((root / SOURCE).is_symlink() or path.parent.is_symlink() or path.is_symlink()
                or not path.resolve().is_relative_to(root.resolve())):
            counts["保留"] += 1
            continue
        before = path.read_bytes() if path.is_file() else None
        if before is not None:
            old, old_body = intake.parse_frontmatter(before.decode("utf-8-sig"))
            if old.get("thread_id") != fields["thread_id"] or old.get("source") != SOURCE or old.get("external_id") != ident:
                counts["保留"] += 1
                continue
            if status == "open" and old_body.replace("\r\n", "\n") == item["body"].replace("\r\n", "\n"):
                fields["status"] = old.get("status", "open")
        # 公開する前に開催回を固定する。停止で予約だけ残っても、同じ開催回なら再実行できる。
        # 別開催回への付け替えは、元ファイル・inbox の写しを消しても許可しない。
        additions = {k: thread for k in binding_keys if k not in bindings}
        if additions:
            bindings.update(additions)
            if not dry_run:
                runner.write_export_json(state, {"version": 1, "bindings": bindings})
        if not dry_run:
            path = intake.write_item(root, item["folder"], source=SOURCE, external_id=ident, title=item["title"], body=item["body"], fields=fields)
            after = path.read_bytes() if path.is_file() else None
            result = "変更なし" if before == after else "新規" if before is None else "更新"
        else:
            if before is None:
                result = "新規"
            else:
                unchanged = old_body.replace("\r\n", "\n") == item["body"].replace("\r\n", "\n") and all(
                    old.get(k, "") == value for k, value in {"title": item["title"], **fields}.items())
                result = "変更なし" if unchanged else "更新"
        counts[result] += 1
        rows.append(dict(state=result, external_id=ident, thread_id=fields["thread_id"], path=str(path)))
    return counts, rows
