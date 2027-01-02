"""永続派生物の共通出典ID欄（source_ids）と、出典IDの棚卸し・厳格化時の逆引き停止。

集約マークダウンの投稿（出典）から goalie が作って残すもの（依頼・提案・出来事・Discovery 評価・登録済みの仕事・
ナレッジまとめ・Today 候補）を「派生物」と呼ぶ。新しい汎用台帳は作らず、派生物それぞれに共通の欄 source_ids
（出典 ID の昇順・重複なし）を持たせ、作成経路で必ず刻む。空のリストは「集約投稿に由来しない」の明示。

直前照合（posts.guard・runner._posts_status・goalie.proposal_sources・work_source_status・evaluation_ready）は
そのまま使い、ここでは足りない 2 つだけを足す。

1. 厳格化（共有→非共有）を検知した時点の逆引き停止（on_restricted。posts.load_with_private_ids から呼ぶ）
2. 起動時＋毎日 1 回の全出典 ID 棚卸し（run。分割・再開可能。状態はハブの .goalie/derivative-inventory.json）

出典 ID の無い旧形式は推測せず（本文の類似から出典を探さない）、削除もせず、一度だけ保留にする（fail-closed）。
単なる欠落は保留して待つ。明示の非共有化・削除・版違いは未送信分を止める（依頼の取り下げ・prompt.md の削除・
提案の非共有化）。出来事は一覧が止まっていても state とノートの区分を非共有にし、ナレッジまとめは生成が
止まっていても knowledge_digest.retract で共有側から外す。取りかかり中・振った後の依頼は結果不明なので触らず、
送信済みとして保留に数える。

既に外へ出た内容（送信済みの依頼・同期済みのノート・Git で追跡済みのファイル）は回収できない。ローカルの退避や
取り下げで回収できたとは扱わない。状態ファイルには題・本文・ファイル名を入れない（出典 ID と派生物のキーだけ）。
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

import posts
import layout
import runner

INVENTORY = Path(".goalie/derivative-inventory.json")
INBOX = Path(".goalie/derivative-restricted")   # イベントごとのファイル置き場（共有 jsonl への追記は競合に弱い）
VERSION = 1
CHUNK = 200                      # 1 回の run で照合する派生物の数
DUE_HOURS = 24                   # 最終完了からこれを超えたら毎分の段でも新しい棚卸しを始める
ALERT_HOURS = 48                 # Today に出す期限超過（最終完了から、または未完走のまま）
ALERT_FAILURES = 3               # Today に出す連続失敗の回数

OK, STOPPED, HELD = "ok", "stopped", "held"
# 保留の理由（表示用の固定の言葉。出典 ID・題・ファイル名は出さない）
REASONS = {
    "legacy_unknown": "出典IDのない旧形式",
    "missing": "出典を確認できない",
    "stale": "出典の変更・削除",
    "unguarded": "照合情報のない依頼",
    "invalid": "照合情報の壊れた依頼",
    "sent": "送信済みで回収できない",
    "awaiting_sync": "非共有化の反映待ち",
    "shared_residual": "共有側に残存",
    "stop_failed": "停止・隔離の失敗",
}

_ACTIVE = False                  # 逆引き・棚卸しの最中に intake の再読込から再び呼ばれないようにする
_PENDING_RESTRICTED: set[str] = set()   # 棚卸しの最中に検知した厳格化（完走扱いにせず差分へ戻す）


class Failure(Exception):
    """この派生物を今回は照合できない（理由のコードを持つ）。次の回に再試行する。"""


# ---------------------------------------------------------------- 出典 ID の欄

def normalize_ids(value) -> list[str]:
    """出典 ID の列を昇順・重複なしにする。非空の文字列だけを受け付ける（不正なら ValueError）。"""
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple, set, frozenset)):
        raise ValueError("source_ids は文字列の配列にしてください")
    out = set()
    for ident in value:
        if not isinstance(ident, str) or not ident.strip():
            raise ValueError("source_ids には空でない文字列だけを入れてください")
        out.add(ident.strip())
    return sorted(out)


def stamp_ids(kind: str, value, *, aggregated: bool = False) -> list[str]:
    """作成経路で刻む source_ids。集約投稿に由来する種類（aggregated）では空を許さない。"""
    ids = normalize_ids(value)
    if aggregated and not ids:
        raise ValueError(f"{kind}: 集約投稿に由来する派生物には出典IDが必要です")
    return ids


def _stored(record: dict):
    """記録に共通欄があればその値（不正なら None = 出典不明）。無ければ Ellipsis（旧欄から抽出する）。"""
    if not isinstance(record, dict) or "source_ids" not in record:
        return ...
    try:
        return normalize_ids(record["source_ids"])
    except ValueError:
        return None


# ---------------------------------------------------------------- 種類ごとの出典 ID の取り出し

def proposal_ids(row: dict) -> list[str] | None:
    """提案。共通欄と evidence[].locations（集約投稿の根拠）の和集合。空の共通欄で根拠を隠せない。
    根拠が識別できなければ None。"""
    stored = _stored(row)
    if stored is None:
        return None
    if posts.proposal_hashes(row) is None:
        return None
    ids = set(posts.proposal_identities(row))
    if stored is not ...:
        ids.update(stored)
    if ids:
        return normalize_ids(ids)
    # 出来事一覧から作った提案は必ず集約投稿に由来する。根拠を失った旧形式は出典不明。
    # 旧 origin "feed" と未知の origin も、移行前・想定外として保留する。
    origin = row.get("origin")
    if origin in (None, "", "knowledge"):
        return []
    return None


def evaluation_ids(evaluation: dict) -> list[str] | None:
    """Discovery 評価。共通欄、無ければ sources の各根拠の locations（evaluation_source_status と同じ根拠）。"""
    stored = _stored(evaluation)
    if stored is None:
        return None
    sources = evaluation.get("sources") if isinstance(evaluation, dict) else None
    if not isinstance(sources, dict):
        return None
    rows = [source for values in sources.values() if isinstance(values, list) for source in values]
    hashes = posts.proposal_hashes({"evidence": rows})
    if hashes is None:
        return None
    # locations には集約投稿でない根拠（L3 など）も混ざる。出典IDは集約投稿の identity だけ。
    return normalize_ids(set(posts.proposal_identities({"evidence": rows}))
                         | set(stored if stored is not ... else []))


def event_ids(event: dict) -> list[str] | None:
    """出来事。共通欄、無ければ identities。"""
    stored = _stored(event)
    if stored is None:
        return None
    try:
        return normalize_ids(set(event.get("identities") or []) | set(stored if stored is not ... else []))
    except (ValueError, AttributeError, TypeError):
        return None


def work_ids(state: dict, read_proposal: Callable[[str, str], dict | None] | None = None) -> list[str] | None:
    """登録済みの仕事。discovery_origin の共通欄・intake_versions の投稿・登録元の提案の根拠の和集合。
    空の共通欄で根拠を隠せない。どれからも決められなければ None（旧形式・出典不明）。"""
    if not isinstance(state, dict):
        return None
    origin = state.get("discovery_origin")
    if origin is None:
        return [] if state.get("source") != "discovery" else None
    if not isinstance(origin, dict):
        return None
    stored = _stored(origin)
    if stored is None:
        return None
    ids = set(stored if stored is not ... else [])
    versions = origin.get("intake_versions")
    if isinstance(versions, dict):
        ids.update(key for hashes in versions.values() if isinstance(hashes, dict) for key in hashes)
    if read_proposal is not None and not ids:
        for ident in [origin.get("proposal_id"), *origin.get("proposal_ids", [])]:
            if not isinstance(ident, str):
                return None
            row = read_proposal(origin.get("from_workspace", ""), ident)
            found = proposal_ids(row) if isinstance(row, dict) else None
            if found is None:
                return None
            ids.update(found)
    if ids:
        return normalize_ids(ids)
    # source_held の刻印がある、または登録元の提案をたどれなければ出典不明。
    if isinstance(state.get("source_held"), dict) or read_proposal is None and stored is ...:
        return None
    return [] if stored is not ... else None


def digest_ids(meta: list[str]) -> list[str] | None:
    """ナレッジまとめのノートの frontmatter。source_ids の行、無ければ sources[].id（「区分|」を外す）。"""
    stored = []
    for line in meta:
        if line.startswith("source_ids:"):
            try:
                stored = normalize_ids(json.loads(line.split(":", 1)[1].strip()))
            except ValueError:
                return None
    ids = list(stored)
    for line in meta:
        stripped = line.strip()
        if stripped.startswith("- id:"):
            try:
                value = json.loads(stripped.split(":", 1)[1].strip())
            except ValueError:
                return None
            if not isinstance(value, str) or "|" not in value:
                return None
            ids.append(value.split("|", 1)[1])
    if ids:
        return normalize_ids(ids)
    return [] if any(line.strip() in ("sources: []", "source_ids: []") for line in meta) else None


def today_ids(row: dict) -> list[str] | None:
    stored = _stored(row)
    return None if stored is ... else stored


def job_ids(box: Path, job_id: str, meta: dict) -> list[str] | None:
    """依頼。共通欄、無ければ intake_guard.identities・Discovery 評価・仕事の出典。集約投稿のラベルだけで
    照合情報が無い依頼は出典不明。通常の依頼（ラベルなし・guard なし・仕事や評価でない）は []。"""
    stored = _stored(meta)
    if stored is None:
        return None
    found = job_source_ids(box, job_id, meta)
    if stored is ...:
        return found
    if found is None:
        return stored or None
    return normalize_ids(set(stored) | set(found))


def job_source_ids(box: Path, job_id: str, meta: dict) -> list[str] | None:
    """runner.submit が刻む値（旧形式の依頼の抽出にも使う）。"""
    guard = meta.get("intake_guard") if isinstance(meta, dict) else None
    if guard is not None:
        try:
            return normalize_ids(guard["identities"])
        except (KeyError, TypeError, ValueError):
            return None
    if runner.is_today_job(job_id):
        return []                 # 旧形式の Today 依頼。候補の出典は Today 側が照合する（today_candidate を参照）
    ids: set[str] = set()
    if isinstance(meta.get("evaluation"), dict):
        found = evaluation_ids(meta["evaluation"])
        if found is None:
            return None
        ids.update(found)
    elif job_id.endswith("-goalie") and _is_workspace(box.parent):
        return None               # 評価の写しを持たない Discovery 評価の依頼（旧形式）
    work = runner._work_state(box, job_id)
    if work is not None:
        found = work_ids(work, _proposal_reader()) if work else None
        if found is None:
            return None
        ids.update(found)
    if not ids and job_id.endswith(runner.INTAKE_LABELS):
        return None
    return sorted(ids)


def _is_workspace(folder: Path) -> bool:
    import goalie
    return goalie.is_workspace(folder)


def _proposal_reader():
    import goalie

    def read(workspace: str, ident: str) -> dict | None:
        if not workspace or Path(ident).name != ident:
            return None
        try:
            return goalie.read_proposal(goalie.discovery.index_dir(Path(workspace)) / "proposals" / f"{ident}.json")
        except (OSError, ValueError, SystemExit):
            return None
    return read


# ---------------------------------------------------------------- 種類のレジストリ

@dataclass
class Record:
    kind: str
    key: str                      # 派生物のキー（題・ファイル名を含めない）
    path: Path
    data: dict
    ids: list[str] | None         # None = 旧形式・出典不明
    sig: object = None            # 変化の検知に使う小さな値（毎分書き換わる欄は含めない）
    extra: dict = field(default_factory=dict)

    def fingerprint(self) -> str:
        return _sha(json.dumps([self.kind, self.ids, self.sig], ensure_ascii=False, sort_keys=True, default=str))


@dataclass(frozen=True)
class Kind:
    name: str
    where: str                    # 保存場所
    extract: Callable             # 出典 ID の取り出し方
    stop: str                     # 厳格化時の停止方法
    stamped_by: tuple[str, ...]   # 作成経路（刻印する関数）
    collect: Callable | None = None
    check: Callable | None = None
    inventory: bool = True
    reason: str = ""              # 棚卸しの対象外にする理由


class Context:
    """1 回の照合で共有する写し（intake の照合用の写しと提案の照合のキャッシュ）。"""

    def __init__(self, hub: Path, now: dt.datetime, snapshot: dict | None = None):
        self.hub = Path(hub)
        self.now = now
        self.box = runner.box_of(self.hub)
        self._snapshot = snapshot
        self.cache: dict = {} if snapshot is None else {"snapshot": snapshot}
        self.quarantined: dict = {}
        self.retract_error: Exception | None = None
        self.retract_consumed = False

    def snapshot(self) -> dict:
        """intake の照合用の写し。置き場所が未設定なら {}（出典のある派生物は欠落として保留）。設定が壊れて
        照合できないときは Failure（削除も共有可の推定もしない）。"""
        if self._snapshot is None:
            try:
                configured = posts.read_roots(self.hub) is not None
            except (OSError, ValueError) as error:
                raise Failure("intake_config") from error
            snap = posts.guard_snapshot(self.hub) if configured else {}
            if configured and not snap:
                raise Failure("intake_unreadable")
            self._snapshot = snap
            self.cache["snapshot"] = snap
        return self._snapshot

    def guard(self, ids, **kwargs) -> str:
        return posts.guard(self.hub, ids, snapshot=self.snapshot(), **kwargs)

    def iso(self) -> str:
        return self.now.isoformat(timespec="seconds")

    def retract_digest(self) -> dict:
        """同じ照合の中では knowledge_digest.retract を一度だけ呼ぶ。失敗も覚えて握りつぶさない。"""
        if self.retract_error is not None:
            raise self.retract_error
        if "digest_retract" not in self.cache:
            import knowledge_digest as kd
            try:
                self.cache["digest_retract"] = kd.retract(self.hub, now=self.now)
            except Exception as error:      # 呼び出し側が stop_failed として記録する
                self.retract_error = error
                raise
        return self.cache["digest_retract"]


def _goalie():
    import goalie
    return goalie


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _hold_once(path: Path, record: dict, now: str, write) -> bool:
    """JSON の記録に source_held を一度だけ刻む（再実行で書き換えない）。刻んだら真。"""
    if isinstance(record.get("source_held"), dict):
        return False
    record["source_held"] = {"reason": "legacy_unknown", "since": now}
    write(path, record)
    return True


# -- 依頼（.copilot-jobs の pending / running / dispatched と、既に隔離した held/unguarded・held/invalid）

JOB_STATES = ("pending", "running", "dispatched")
JOB_HELD = ("unguarded", "invalid")


def collect_jobs(hub: Path, ctx: Context) -> Iterable[Record]:
    box = runner.box_of(hub)
    for state in (*JOB_STATES, *(f"held/{reason}" for reason in JOB_HELD)):
        folder = box / state
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.md")):
            meta = runner.job_meta(box, state, path.stem)
            ids = job_ids(box, path.stem, meta) if isinstance(meta, dict) else None
            yield Record("job", f"job:{path.stem}", path, meta, ids, sig=state,
                         extra={"state": state, "job_id": path.stem})


def check_job(ctx: Context, rec: Record) -> tuple[str, str]:
    box, state, job_id = ctx.box, rec.extra["state"], rec.extra["job_id"]
    if state.startswith("held/"):
        # 既に隔離済み。再移動しない（隔離した回と同じ理由で数え続ける）。
        return HELD, "legacy_unknown" if rec.ids is None else state.split("/", 1)[1]
    if runner.is_today_job(job_id):
        # 取り下げると Today 側が「実行不明」になるので触らない。claim は Today の may_claim が止める。
        # 非共有化・削除で止まっている分は、反映待ちとして保留に数える。
        if rec.ids and state == "pending" and ctx.guard(rec.ids) in ("private", "stale"):
            return HELD, "awaiting_sync"
        return OK, ""
    if rec.ids == [] and not runner._posts_related(box, rec.path):
        return OK, ""
    if rec.ids:
        ctx.snapshot()                                # 照合できないときは失敗として記録し、再試行する
    verdict = runner._posts_status(box, rec.data, job_id, snapshot=ctx.snapshot() if rec.ids else None)
    if rec.ids is None and verdict == "ok":
        verdict = "unguarded"
    if verdict == "ok":
        return OK, ""
    if state != "pending":
        # 取りかかり中・振った後は結果不明。再発行も取り下げもせず（既存の挙動）、送信済みとして保留に数える。
        return HELD, "sent" if verdict in ("private", "stale") else verdict if verdict in REASONS else "missing"
    if verdict in ("private", "stale"):
        try:
            os.replace(rec.path, box / "tmp" / f"{job_id}.withdrawn.md")   # 既存の withdrawn 方式
        except FileNotFoundError:
            return OK, ""                             # 先に取られた・取り下げられた
        except OSError as error:
            raise Failure("stop_failed") from error   # 止められなかった。成功扱いにせず Today にも出す
        return STOPPED, ""
    if verdict in JOB_HELD:
        # 旧形式（照合情報なし）は削除せず held/ に一度だけ隔離する（claim 時の _review_intake と同じ置き場）。
        if not (box / "held" / verdict / rec.path.name).exists():
            try:
                runner._hold_intake(box, rec.path, verdict)
            except OSError as error:
                raise Failure("stop_failed") from error
            ctx.quarantined[rec.key] = verdict
        return HELD, "legacy_unknown" if rec.ids is None else verdict
    return HELD, "missing"


# -- 提案（.goalie/discovery/proposals/*.json）

def _proposal_folder(hub: Path) -> Path | None:
    try:
        return _goalie().discovery.index_dir(hub) / "proposals"
    except (ValueError, OSError):
        return None


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise Failure("unreadable") from error


def collect_proposals(hub: Path, ctx: Context) -> Iterable[Record]:
    folder = _proposal_folder(hub)
    if folder is None or not folder.is_dir() or folder.is_symlink():
        return
    for path in sorted(folder.glob("*.json")):
        try:
            row = _read_json(path)
        except Failure:
            row = None
        if not isinstance(row, dict):
            print(f"system derivatives: 提案を読めません: {path.name}", file=sys.stderr)
            yield Record("proposal", f"proposal:{path.stem}", path, {}, None, sig="unreadable",
                         extra={"unreadable": True})
            continue
        held = isinstance(row.get("source_held"), dict)
        ids = proposal_ids(row)
        yield Record("proposal", f"proposal:{path.stem}", path, row, None if held and not ids else ids,
                     sig=[row.get("visibility"), row.get("status"), held, bool(row.get("execution_ref"))])


def _locked_update(folder: Path, path: Path, change) -> bool:
    """goalie のロック（待たない）の中で読み直して書き換える。ほかの処理が使っていれば Failure（再試行）。"""
    g = _goalie()
    try:
        with g.locked(folder, wait=0):
            row = _read_json(path)
            if not isinstance(row, dict):
                return False
            return change(row)
    except g.Busy as error:
        raise Failure("busy") from error


def check_proposal(ctx: Context, rec: Record) -> tuple[str, str]:
    g = _goalie()
    if rec.extra.get("unreadable"):
        raise Failure("unreadable")
    if rec.ids is None:
        _locked_update(ctx.hub, rec.path, lambda row: _hold_once(rec.path, row, ctx.iso(), g.write_json))
        return HELD, "legacy_unknown"
    if not rec.ids:
        return OK, ""
    ctx.snapshot()
    # 区分は共有先へ出す前提（proposal_sources の strict）で判定する。書き出し済みの共有側ファイルの取り下げと
    # 承認・登録の保留は既存の同期（proposal export・registration_held・sync_decision_held）がこの区分を見て行う。
    visibility, state = g.proposal_sources(ctx.hub, rec.data, ctx.cache)
    outcome = OK
    if visibility == "private" and rec.data.get("visibility") != "private":
        _locked_update(ctx.hub, rec.path,
                       lambda row: g.mark_private(row, "private") and (g.write_json(rec.path, row) or True))
        outcome = STOPPED
    live = rec.data.get("status") in ("pending", "approved") and not rec.data.get("execution_ref")
    if state != "ok" and live:
        return HELD, state
    return outcome, ""


# -- 出来事（.goalie/events.json の events）

def _event_state(hub: Path) -> tuple[Path, dict | None]:
    import event_list
    path = layout.at(hub, event_list.STATE)
    data = _read_json(path) if path.exists() else None
    return path, data if isinstance(data, dict) else None


def _vault_base(hub: Path) -> Path | None:
    try:
        import obsidian_frontend as ob
        config = layout.at(hub, ob.CONFIG)
        return ob.root(ob.read(config)) if config.is_file() else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def collect_events(hub: Path, ctx: Context) -> Iterable[Record]:
    path, data = _event_state(hub)
    events = (data or {}).get("events")
    if not isinstance(events, dict):
        return
    base = _vault_base(hub)
    for event_id, event in sorted(events.items()):
        if not isinstance(event, dict):
            continue
        note = base.parent / event["note"] if base is not None and isinstance(event.get("note"), str) and event["note"] else None
        yield Record("event", f"event:{event_id}", path, event, event_ids(event),
                     sig=[event.get("visibility"), (event.get("propose") or {}).get("status")],
                     extra={"note": note, "base": base})


def _note_visibility(path: Path | None) -> str:
    if path is None or not path.is_file() or path.is_symlink():
        return ""
    try:
        head = path.read_text(encoding="utf-8-sig")[:4096]
    except (OSError, UnicodeError):
        return ""
    fields, _ = posts.parse_frontmatter(head)
    return str(fields.get("visibility", "")).strip().strip('"').lower()


def _event_id(rec: Record) -> str:
    return rec.key.split(":", 1)[1]


def _privatize_event_state(ctx: Context, rec: Record) -> str:
    """出来事の visibility を非共有にする。ロックが取れなければ awaiting_sync。"""
    import event_list
    g = _goalie()
    event_id = _event_id(rec)
    try:
        with g.locked(ctx.hub, wait=0):
            data = event_list.load(ctx.hub)
            event = data.get("events", {}).get(event_id)
            if not isinstance(event, dict):
                raise Failure("stop_failed")
            event["visibility"] = "private"
            event_list.sync_source_ids(event)
            import obsidian_frontend as ob
            ob.save(layout.at(ctx.hub, event_list.STATE), data)
            rec.data = event
            return ""
    except g.Busy:
        return "awaiting_sync"
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise Failure("stop_failed") from error


def _privatize_event_note(path: Path, event_id: str) -> None:
    """出来事ノートの frontmatter の visibility だけを private にする。本文・人の欄は変えない。"""
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise Failure("stop_failed") from error
    bom = raw.startswith(b"\xef\xbb\xbf")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeError as error:
        raise Failure("stop_failed") from error
    nl = "\r\n" if "\r\n" in text else "\n"
    norm = text.replace("\r\n", "\n")
    if not norm.startswith("---\n"):
        raise Failure("stop_failed")
    end = norm.find("\n---", 4)
    if end < 0:
        raise Failure("stop_failed")
    fields, _ = posts.parse_frontmatter(norm)
    note_type = str(fields.get("note_type", "")).strip().strip('"')
    note_event_id = str(fields.get("event_id", "")).strip().strip('"')
    if note_type != "goalie-event" or note_event_id != event_id:
        raise Failure("stop_failed")
    vis = str(fields.get("visibility", "")).strip().strip('"').lower()
    if vis not in ("public", "private"):
        raise Failure("stop_failed")
    if vis == "private":
        return
    head, count = re.subn(r"(?m)^visibility:\s*.*$", "visibility: private", norm[4:end], count=1)
    if count != 1:
        raise Failure("stop_failed")
    new_norm = "---\n" + head + norm[end:]
    import obsidian_frontend as ob
    out = new_norm.replace("\n", nl).encode("utf-8")
    try:
        # 確認したときから変わっていたら書かない（人の編集を上書きしない）。次の回にやり直す。
        if not ob.publish(path, (b"\xef\xbb\xbf" + out) if bom else out, raw):
            raise Failure("stop_failed")
    except OSError as error:
        raise Failure("stop_failed") from error


def _event_note_path(rec: Record) -> Path | None:
    """出来事ノートの実体。台帳の note が events の範囲外を指す・リンクを通る場合は Failure。

    実体が無い場合だけ None（除去済み）。リンク・読めない・範囲外は完了にしない。"""
    note, base = rec.extra.get("note"), rec.extra.get("base")
    if note is None:
        return None
    if base is None or not note.is_relative_to(base / "events"):
        raise Failure("stop_failed")
    current = base / "events"
    for part in note.relative_to(current).parts:
        current = current / part
        if current.is_symlink():
            raise Failure("stop_failed")
    if not os.path.lexists(note):
        return None
    if not note.is_file() or note.resolve().parent != note.parent:
        raise Failure("stop_failed")
    return note


def _event_note_git_excluded(ctx: Context, note: Path) -> bool:
    """Git 管理下なら、出来事ノートが実際に除外され追跡もされていないか。

    追跡中・再包含・除外なしでは visibility を変えても非共有にならない。Git 管理外なら True。"""
    cache = ctx.cache.setdefault("event_git", {})
    if str(note) in cache:
        return cache[str(note)]
    root = next((folder for folder in (note.parent, *note.parents)
                 if (folder / ".git").is_file() or (folder / ".git/HEAD").is_file()), None)
    if root is None:
        cache[str(note)] = True
        return True
    git = shutil.which("git")
    if not git:
        raise Failure("stop_failed")
    relative = note.relative_to(root).as_posix()
    try:
        tracked = subprocess.run([git, "-C", str(root), "ls-files", "--error-unmatch", "-z", "--", relative],
                                 capture_output=True, check=False)
        ignored = subprocess.run([git, "-C", str(root), "check-ignore", "-q", "--", relative],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    except OSError as error:
        raise Failure("stop_failed") from error
    if tracked.returncode not in (0, 1) or ignored.returncode not in (0, 1):
        raise Failure("stop_failed")
    cache[str(note)] = ignored.returncode == 0 and tracked.returncode != 0
    return cache[str(note)]


def check_event(ctx: Context, rec: Record) -> tuple[str, str]:
    if rec.ids is None:
        return HELD, "legacy_unknown"                 # 台帳は同期が持つので書き換えない
    if not rec.ids:
        return OK, ""
    # 一覧が止まっていても、非共有になった出典の出来事は state とノートの区分を自分で直す。
    # 下書きの依頼は依頼の種類（job）が取り下げる。欠落は出来事一覧の通常の状態なので保留にしない。
    verdict = ctx.guard(rec.ids, recorded=posts.visibility(rec.data), shared=True)
    if verdict != "private" and rec.data.get("visibility") != "private":
        return OK, ""
    if rec.data.get("note") and rec.extra.get("base") is None:
        # 台帳にノートの指定があるのに Vault/agent/events を特定できない（未設定・読み取り失敗・
        # ディレクトリ自体のリンク等）。「実体なし」と誤認せず確認待ちにする。
        raise Failure("stop_failed")
    note = _event_note_path(rec)      # リンク・範囲外・実体でないものは完了にしない
    changed = False
    if rec.data.get("visibility") != "private":
        held = _privatize_event_state(ctx, rec)
        if held:
            return HELD, held
        changed = True
    if note is not None:
        before = _note_visibility(note)
        _privatize_event_note(note, _event_id(rec))   # 読めない・不正・別ノートは Failure
        changed = changed or before != "private"
        if not _event_note_git_excluded(ctx, note):
            # Git 追跡中・再包含・除外なしでは区分だけでは非共有にならない。消さずに確認待ちにする
            # （履歴・同期済みの過去分は回収できない。除外を直せば次の回に解消する）。
            raise Failure("stop_failed")
    if rec.data.get("visibility") != "private":
        raise Failure("stop_failed")
    return (STOPPED, "") if changed else (OK, "")


# -- Discovery 評価（.goalie/discovery/evaluation.json）

def _evaluation_prompt(hub: Path) -> Path | None:
    g = _goalie()
    try:
        if g.is_workspace(hub):
            return g.discovery.index_dir(hub) / "prompt.md"
        state = g.read_json(hub / "state.json", {})
        if isinstance(state, dict) and (state.get("inflight") or {}).get("kind") == "discovery":
            return g.meta_path(hub) / "prompt.md"
    except (OSError, ValueError):
        return None
    return None


def _evaluation_current(hub: Path, ident) -> bool:
    """prompt.md がこの評価のものか（新しい評価の prompt を消さない）。確かめられなければ消さない。"""
    g = _goalie()
    try:
        if g.is_workspace(hub):
            inflight = (g.read_json(hub / ".goalie/workspace.json", {}).get("discovery") or {}).get("inflight") or {}
        else:
            inflight = g.read_json(hub / "state.json", {}).get("inflight") or {}
    except (OSError, ValueError, AttributeError) as error:
        raise Failure("stop_failed") from error   # 確かめられないまま旧題を残して成功扱いにしない
    return not inflight.get("evaluation_id") or inflight.get("evaluation_id") == ident


def collect_evaluation(hub: Path, ctx: Context) -> Iterable[Record]:
    try:
        path = _goalie().discovery.index_dir(hub) / "evaluation.json"
    except (ValueError, OSError):
        return
    data = _read_json(path) if path.is_file() else None
    if not isinstance(data, dict):
        return
    held = isinstance(data.get("source_held"), dict)
    ids = evaluation_ids(data)
    yield Record("evaluation", "evaluation", path, data, None if held and not ids else ids,
                 sig=[data.get("id"), held])


def check_evaluation(ctx: Context, rec: Record) -> tuple[str, str]:
    g = _goalie()
    prompt = _evaluation_prompt(ctx.hub)
    if rec.ids is None:
        _locked_update(ctx.hub, rec.path, lambda row: row.get("id") == rec.data.get("id")
                       and _hold_once(rec.path, row, ctx.iso(), g.write_json))
        return HELD, "legacy_unknown"
    if not rec.ids:
        return OK, ""
    sources = [s for values in (rec.data.get("sources") or {}).values() for s in values if isinstance(s, dict)]
    hashes = posts.proposal_hashes({"evidence": sources}) or {}
    verdict = ctx.guard(rec.ids, recorded=posts.visibility(*sources) if sources else "public",
                        hashes={k: v for k, v in hashes.items() if v})
    if verdict in ("private", "stale"):
        if prompt is not None and prompt.is_file() and _evaluation_current(ctx.hub, rec.data.get("id")):
            try:
                prompt.unlink(missing_ok=True)        # 旧題・出典の残る prompt.md を消す（依頼は job が取り下げる）
            except OSError as error:
                raise Failure("stop_failed") from error
            return STOPPED, ""
        return OK, ""
    if verdict == "missing" and prompt is not None and prompt.is_file():
        return HELD, "missing"
    return OK, ""


# -- 登録済みの仕事（.goalie/works/*/state.json の discovery_origin）

def collect_works(hub: Path, ctx: Context) -> Iterable[Record]:
    g = _goalie()
    if not g.is_workspace(hub):
        return
    try:
        entries = g.indexed_works(g.load_index(hub))
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise Failure("works_index") from error
    reader = _proposal_reader()
    for entry in entries:
        folder = g.indexed_work_folder(hub, entry)
        state = g.load_work_state(folder)
        if not isinstance(state, dict):
            yield Record("work", f"work:{entry['id']}", folder / "state.json", {}, None,
                         sig="unreadable", extra={"folder": folder})
            continue
        origin = state.get("discovery_origin") if isinstance(state.get("discovery_origin"), dict) else {}
        yield Record("work", f"work:{entry['id']}", folder / "state.json", state, work_ids(state, reader),
                     sig=[origin.get("visibility"), state.get("status"), sorted(origin.get("proposal_ids", [])),
                          isinstance(state.get("source_held"), dict)],
                     extra={"folder": folder})


def check_work(ctx: Context, rec: Record) -> tuple[str, str]:
    g = _goalie()
    folder = rec.extra["folder"]
    if rec.sig == "unreadable":
        raise Failure("unreadable")
    if rec.ids is None:
        try:
            with g.locked(folder, wait=0):
                state = g.load_state(folder)
                if not isinstance(state.get("source_held"), dict):
                    state["source_held"] = {"reason": "legacy_unknown", "since": ctx.iso()}
                    g.save_state(folder, state)
        except g.Busy as error:
            raise Failure("busy") from error
        except SystemExit as error:
            raise Failure("unreadable") from error
        return HELD, "legacy_unknown"
    if not rec.ids:
        return OK, ""
    ctx.snapshot()
    status = g.work_source_status(rec.data)
    if status in ("private", "stale"):
        prompt = g.meta_path(folder) / "prompt.md"
        if prompt.is_file():
            try:
                prompt.unlink(missing_ok=True)        # work_ready と同じ。依頼は job が取り下げる
            except OSError as error:
                raise Failure("stop_failed") from error
            return STOPPED, ""
        return OK, ""
    if status == "missing" and rec.data.get("status") in ("active", "review"):
        return HELD, "missing"
    return OK, ""


# -- ナレッジまとめ（Wiki の digest/ と private/digest/ のノートの frontmatter）

def collect_digest(hub: Path, ctx: Context) -> Iterable[Record]:
    import knowledge_digest as kd
    try:
        paths = kd.wiki_paths(hub)
    except (OSError, ValueError) as error:
        raise Failure("wiki_config") from error
    if paths is None:
        return
    _, wiki = paths
    for shared, folder in ((True, wiki / kd.FOLDER), (False, wiki / "private" / kd.FOLDER)):
        if not folder.is_dir() or folder.is_symlink():
            continue
        for path in sorted(folder.glob("*.md")):
            try:
                text = path.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeError):
                relative = path.relative_to(wiki).as_posix()
                yield Record("digest", "digest:" + _sha(relative)[:20], path, {}, None,
                             sig="unreadable", extra={"shared": shared})
                continue
            parts = kd.split_front(text)
            if parts is None:
                continue
            ids = digest_ids(parts[0])
            if not kd._ours(parts[0]) and not (shared and ids):
                continue          # 人のノートは対象外。ただし共有側で出典ID欄を持つものは撤回対象
            relative = path.relative_to(wiki).as_posix()
            stat = path.stat()
            yield Record("digest", "digest:" + _sha(relative)[:20], path, {}, ids,
                         sig=[stat.st_size, stat.st_mtime_ns], extra={"shared": shared})


def _digest_residual(ctx: Context, rec: Record) -> tuple[set[str], set[str]]:
    snap = ctx.snapshot()
    deleted = {ident for ident, item in snap.get("items", {}).items() if item.get("deleted")}
    missing = set(rec.ids) - set(snap.get("items", {})) if snap else set()
    restricted = set(rec.ids) & (set(snap.get("private_ids", ())) | deleted)
    return restricted, missing


def _reread_digest(rec: Record) -> list[str] | None | object:
    """撤回後のノート。実体が無いときだけ False。残っているのに確かめられないものは完了にしない。"""
    if not os.path.lexists(rec.path):
        return False
    if rec.path.is_symlink() or not rec.path.is_file():
        raise Failure("stop_failed")
    try:
        text = rec.path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as error:
        raise Failure("stop_failed") from error
    import knowledge_digest as kd
    parts = kd.split_front(text)
    if parts is None:
        raise Failure("stop_failed")
    return digest_ids(parts[0])


def check_digest(ctx: Context, rec: Record) -> tuple[str, str]:
    # 非共有・削除の出典は生成設定によらず knowledge_digest.retract で外す。欠落と旧形式は従来どおり保留。
    if rec.sig == "unreadable":
        raise Failure("unreadable")
    if rec.ids is None:
        return HELD, "legacy_unknown"
    if not rec.ids or not rec.extra["shared"]:
        return OK, ""
    restricted, missing = _digest_residual(ctx, rec)
    if not restricted and not missing:
        return OK, ""
    if not restricted:
        return HELD, "shared_residual"
    ctx.retract_consumed = True
    try:
        retracted = ctx.retract_digest()
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise Failure("stop_failed") from error
    if retracted.get("state") == "locked":
        return HELD, "awaiting_sync"
    ids = _reread_digest(rec)
    if ids is False:
        return STOPPED, ""
    if ids is None:
        raise Failure("stop_failed")       # 残存を確かめられないまま完了にしない
    rec.ids = ids
    restricted, missing = _digest_residual(ctx, rec)
    if restricted:
        raise Failure("stop_failed")
    if missing:
        return HELD, "shared_residual"
    return STOPPED, ""


KINDS: dict[str, Kind] = {kind.name: kind for kind in (
    Kind("job", ".copilot-jobs/{pending,running,dispatched}/*.md の先頭の印（meta）", job_ids,
         "未送信（pending）は tmp/*.withdrawn.md へ取り下げ、旧形式は held/unguarded・held/invalid に一度だけ隔離。"
         "取りかかり中・振った後は結果不明として触らない", ("runner.submit",), collect_jobs, check_job),
    Kind("proposal", ".goalie/discovery/proposals/*.json", proposal_ids,
         "visibility を非共有にする（書き出し済みの取り下げ・承認の保留は既存の同期）。旧形式は source_held",
         ("goalie.receive_discovery", "event_list.enqueue_proposal"), collect_proposals, check_proposal),
    Kind("event", ".goalie/events.json の events", event_ids,
         "一覧が止まっていても state とノートの visibility を非共有にする。ロック中は反映待ち。欠落では保留しない",
         ("event_list.assign", "event_list.sync"), collect_events, check_event),
    Kind("evaluation", ".goalie/discovery/evaluation.json", evaluation_ids,
         "prompt.md を消す（依頼は job が取り下げる）。旧形式は source_held",
         ("goalie.cmd_tick", "goalie.cycle_discovery"), collect_evaluation, check_evaluation),
    Kind("work", ".goalie/works/*/state.json の discovery_origin", work_ids,
         "仕事の prompt.md を消す（依頼は job が取り下げる）。旧形式は source_held",
         ("goalie.register_discovery_work",), collect_works, check_work),
    Kind("digest", "Wiki の digest/・private/digest/ のノートの frontmatter（source_ids）", digest_ids,
         "生成が止まっていても knowledge_digest.retract で共有側から外す。欠落と旧形式は保留",
         ("knowledge_digest.render_front",), collect_digest, check_digest),
    Kind("today_candidate", ".goalie/today-pilot/catalog.json の rows（source_ids は Today の出典キー）", today_ids,
         "Today 側が表示・承認・受け渡しの直前に毎回、今の投稿と照合して止める（Pilot._current・_matches）",
         ("today_candidates.validate_proposals",), inventory=False,
         reason="Today は非共有のハブ（private_hub: true）だけで動き、候補の表示・承認・受け渡しの直前に毎回、"
                "出典の版と区分を照合する（非共有は None として除外）。source_ids は intake の出典 ID ではなく "
                "Today の出典キーなので、ここでは照合を重ねない"),
)}


# ---------------------------------------------------------------- 棚卸しの状態

def state_path(hub: Path) -> Path:
    return layout.at(Path(hub), INVENTORY)


def load_state(hub: Path) -> dict:
    path = state_path(hub)
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError):
        print("system derivatives: 棚卸しの状態を読めないので作り直します", file=sys.stderr)
        data = {}
    if not isinstance(data, dict) or data.get("version") != VERSION:
        data = {}
    data["version"] = VERSION
    defaults = {"run": None, "failures": {}, "holds": {}, "quarantined": {}, "dirty": [], "last_complete_at": "",
                "consecutive_failures": 0, "last_result": {}, "target_version": "", "last_attempt_at": "",
                "residual_fingerprint": ""}
    for key, default in defaults.items():
        value = data.get(key)
        if key == "run":
            ok = value is None or (isinstance(value, dict) and isinstance(value.get("order"), list)
                                   and isinstance(value.get("done"), dict) and isinstance(value.get("queue"), list)
                                   and isinstance(value.get("counts"), dict))
        else:
            ok = isinstance(value, type(default))
        if not ok:
            data[key] = json.loads(json.dumps(default))
    return data


def save_state(hub: Path, data: dict) -> None:
    posts._atomic_write(state_path(hub), (json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n").encode("utf-8"))


def _lock_path(hub: Path) -> Path:
    return state_path(hub).with_suffix(".lock")


def inbox_path(hub: Path) -> Path:
    return layout.at(Path(hub), INBOX)


def _append_inbox(hub: Path, record: dict) -> None:
    """厳格化の検知と逆引き失敗を、ロックを取らずに受け口へ残す。失敗したら例外を上げる（握りつぶさない）。

    版の台帳は既に更新されるので、状態ファイルのロック競合で記録を失うと次回は差分が出ない。
    共有ファイルへの追記は、棚卸しの rename・削除と競合して消える。イベントごとに一意の一時ファイルへ
    全量を書いて fsync し、原子的に公開する。棚卸しは取得できたファイルだけを、状態の保存後に消す。"""
    folder = inbox_path(hub)
    folder.mkdir(parents=True, exist_ok=True)
    name = uuid.uuid4().hex
    temporary = folder / f".{name}.tmp"
    fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        os.write(fd, (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(temporary, folder / f"{name}.json")


def record_restricted(hub: Path, identities) -> None:
    """厳格化の検知を受け口へ保存する。intake は版の台帳を確定する前にこれを呼ぶ（保存できなければ進めない）。"""
    _append_inbox(Path(hub), {"restricted": sorted(identities),
                              "at": _now().isoformat(timespec="seconds")})


def _inbox_files(hub: Path) -> list[Path]:
    folder = inbox_path(hub)
    files = sorted(folder.glob("*.json")) if folder.is_dir() else []
    legacy = folder.parent / "derivative-restricted.jsonl"   # 旧形式（共有 jsonl）が残っていれば取り込む
    if legacy.is_file():
        files.append(legacy)
    files += sorted(folder.parent.glob("derivative-restricted.processing-*.jsonl"))
    return files


def _valid_inbox_record(row) -> bool:
    if not isinstance(row, dict):
        return False
    keys = [key for key in ("restricted", "failed") if key in row]
    return (len(keys) == 1 and isinstance(row[keys[0]], list)
            and all(isinstance(value, str) and value for value in row[keys[0]]))


def _inbox_records(hub: Path) -> tuple[list[dict], list[Path], list[Path]]:
    """受け口の中身・読めない/形式不正のファイル・実際に読み込んだファイル。

    削除対象は読み込んだ集合そのものに固定する（再列挙すると、読み込み後に公開された
    イベントを読まずに消してしまう）。形式不正（{} など）も未処理として残す。"""
    records, broken, read = [], [], []
    for file in _inbox_files(hub):
        try:
            lines = file.read_text(encoding="utf-8-sig").splitlines()
            rows = [json.loads(line) for line in lines if line.strip()]
            if not rows or not all(_valid_inbox_record(row) for row in rows):
                raise ValueError("inbox record is malformed")
        except (OSError, UnicodeError, ValueError):
            broken.append(file)
            continue
        records.extend(rows)
        read.append(file)
    return records, broken, read


def inbox_broken(hub: Path) -> bool:
    """受け口に読めない・形式不正のイベントがあるか。出典依存の直前照合は共通でこれを見る。

    壊れた受け口がある間、厳格化の検知が取りこぼされているかもしれないので、出典依存の
    承認・送信・書き出し・claim は保留する。撤回（逆引き・棚卸し）と通常依頼は止めない。"""
    try:
        return bool(_inbox_records(Path(hub))[1])
    except Exception:              # noqa: BLE001 - 確認できないときも保留側に倒す
        return True


def _parse(value) -> dt.datetime | None:
    try:
        moment = dt.datetime.fromisoformat(value)
        return moment if moment.tzinfo else moment.astimezone()
    except (TypeError, ValueError):
        return None


_RETRY_HOLDS = {"shared_residual", "awaiting_sync"}


def _residual_fingerprint(hub: Path) -> str:
    """共有のまとめと出来事ノートの実体の指紋（題・ファイル名は入れずハッシュだけ）。

    棚卸しの完走後に同期・復元で共有側が戻ったら、24 時間を待たずに次の毎分段で照合し直すため。"""
    rows: list = []
    try:
        import knowledge_digest as kd
        paths = kd.wiki_paths(Path(hub))
    except (OSError, ValueError):
        rows.append(["digest", "unreadable"])
        paths = None
    if paths is not None:
        folder = paths[1] / kd.FOLDER
        if folder.is_dir() and not folder.is_symlink():
            for path in sorted(folder.glob("*.md")):
                try:
                    stat = path.lstat()
                    rows.append(["digest", _sha(path.name)[:20], stat.st_size, stat.st_mtime_ns,
                                 path.is_symlink()])
                except OSError:
                    rows.append(["digest", _sha(path.name)[:20], "unreadable"])
    try:
        path, data = _event_state(Path(hub))
    except Failure:
        import event_list
        path, data = layout.at(Path(hub), event_list.STATE), None
        rows.append(["events", "unreadable"])
    try:
        stat = path.lstat()
        rows.append(["events", stat.st_size, stat.st_mtime_ns])
    except OSError:
        rows.append(["events", "missing"])
    events = (data or {}).get("events") if isinstance(data, dict) else None
    if isinstance(events, dict):
        base = _vault_base(Path(hub))
        for event_id, event in sorted(events.items()):
            if not isinstance(event, dict):
                continue
            note = (base.parent / event["note"] if base is not None
                    and isinstance(event.get("note"), str) and event["note"] else None)
            try:
                stat = note.lstat() if note is not None else None
                rows.append(["event", _sha(str(event_id))[:20], event.get("visibility", ""),
                             stat.st_size if stat else -1, stat.st_mtime_ns if stat else -1,
                             bool(note and note.is_symlink())])
            except OSError:
                rows.append(["event", _sha(str(event_id))[:20], event.get("visibility", ""), "unreadable"])
    return _sha(json.dumps(rows, ensure_ascii=False, sort_keys=True, default=str))


def due(data: dict, now: dt.datetime, hub: Path | None = None) -> bool:
    """毎分の段が進めるべきか: 未完走の実行・逆引きの差分・受け口の未処理がある、または最終完了から 24 時間超。
    共有側の残存・反映待ち・停止失敗が残っている間も、起動直後を含めて再照合する。"""
    if data.get("run") or data.get("dirty"):
        return True
    if hub is not None and _inbox_files(hub):
        return True
    if any(isinstance(row, dict) and row.get("reason") in _RETRY_HOLDS
           for row in (data.get("holds") or {}).values()):
        return True
    if any(isinstance(row, dict) and row.get("reason") == "stop_failed"
           for row in (data.get("failures") or {}).values()):
        return True
    last = _parse(data.get("last_complete_at"))
    if last is None or now - last >= dt.timedelta(hours=DUE_HOURS):
        return True
    # 完走後に共有側の実体が戻った・変わった場合も、起動直後を含めて次の毎分段で照合する。
    return hub is not None and data.get("residual_fingerprint", "") != _residual_fingerprint(Path(hub))


def collect(hub: Path, ctx: Context, kinds: Iterable[str] | None = None) -> tuple[dict[str, Record], dict[str, str]]:
    records, errors = {}, {}
    for kind in KINDS.values():
        if not kind.inventory or kind.collect is None or (kinds is not None and kind.name not in kinds):
            continue
        try:
            for rec in kind.collect(hub, ctx):
                records[rec.key] = rec
        except Failure as error:
            errors[f"collect:{kind.name}"] = str(error)
        except (OSError, ValueError, KeyError, TypeError) as error:
            errors[f"collect:{kind.name}"] = type(error).__name__
    return records, errors


def _check(ctx: Context, rec: Record) -> tuple[str, str]:
    return KINDS[rec.kind].check(ctx, rec)


def _now() -> dt.datetime:
    return dt.datetime.now().astimezone()


def run(hub: Path, *, chunk: int = CHUNK, now: dt.datetime | None = None, if_due: bool = False) -> dict:
    """棚卸しを chunk 件まで進めて状態を保存する。続きは次の回。完走したときだけ最終完了時刻を進める。"""
    global _ACTIVE
    hub = Path(hub)
    now = now or _now()
    try:
        with runner.result_export_lock(_lock_path(hub)):
            data = load_state(hub)
            if if_due and not due(data, now, hub):
                return {"state": "not_due"}
            _ACTIVE = True
            try:
                result = _advance(hub, data, max(1, int(chunk)), now)
            finally:
                _ACTIVE = False
            inbox_done = data.pop("_inbox_done", [])
            save_state(hub, data)
            for name in inbox_done:   # 状態を保存してから受け口を消す（途中で止まっても再取り込みできる）
                Path(name).unlink(missing_ok=True)
            return result
    except OSError as error:
        if isinstance(error, BlockingIOError) or getattr(error, "errno", None) in (11, 13, 33, 35):
            return {"state": "busy"}
        raise


def _advance(hub: Path, data: dict, chunk: int, now: dt.datetime) -> dict:
    stamp = now.isoformat(timespec="seconds")
    ctx = Context(hub, now)
    try:
        ctx.retract_digest()                           # ノートが無く台帳だけ残る中断も、収集の前に直す
    except (OSError, ValueError, KeyError, TypeError):
        pass
    fingerprint = _residual_fingerprint(hub)
    records, errors = collect(hub, ctx)
    # 指紋には出典の現在の区分・削除・版も含める。棚卸しの途中で非共有化・削除・版違いが起きたら、
    # 照合済みの派生物も差分キューに戻して照合し直す（完走扱いにしない）。
    try:
        snap = ctx.snapshot() if any(rec.ids for rec in records.values()) else {}
    except Failure:
        snap = {}
    def source_sig(rec):
        if not rec.ids or not snap:
            return []
        items = snap.get("items", {})
        return sorted([ident, ident in snap.get("private_ids", ()),
                        bool(items.get(ident, {}).get("deleted")), items.get(ident, {}).get("content_hash", "")]
                      for ident in rec.ids)
    prints = {key: _sha(rec.fingerprint() + json.dumps(source_sig(rec), ensure_ascii=False))
              for key, rec in records.items()}
    version = _sha(json.dumps(sorted(prints.items())))
    run = data.get("run")
    if not run:
        run = {"id": uuid.uuid4().hex, "started_at": stamp, "order": sorted(prints), "done": {}, "queue": [],
               "counts": {}}
    else:
        done, queue = run["done"], run["queue"]
        for key in list(done):
            if key not in prints:
                del done[key]
            elif done[key] != prints[key]:
                del done[key]                          # 途中で変わった対象は差分キューに戻す
                if key not in queue:
                    queue.append(key)
        known = set(run["order"]) | set(queue)
        queue.extend(key for key in sorted(prints) if key not in known)
        run["order"] = [key for key in run["order"] if key in prints]
        run["queue"] = [key for key in queue if key in prints]
    # 逆引きの受け口を取り込む。取得できたファイルだけを、状態の保存後に消す（run が消す）。
    # 読めない・壊れた受け口は未処理として残し、完走扱いにしない。
    inbox_records, inbox_broken, inbox_read = _inbox_records(hub)
    if inbox_broken:
        errors["inbox"] = "inbox_unreadable"
    if inbox_records:
        data["_inbox_done"] = [str(file) for file in inbox_read]
        for record in inbox_records:
            restricted = set(record.get("restricted") or [])
            for key, rec in records.items():
                if rec.ids and restricted.intersection(rec.ids):
                    run["done"].pop(key, None)
                    if key not in run["queue"]:
                        run["queue"].insert(0, key)
            for key in record.get("failed") or []:
                if isinstance(key, str) and key in records:
                    _fail(data, key, "stop_failed", stamp)
                    run["done"].pop(key, None)
                    if key not in run["queue"]:
                        run["queue"].insert(0, key)
    for key in data.get("dirty", []):                  # 逆引きで見つけた派生物は優先して照合し直す
        if key in prints:
            run["done"].pop(key, None)
            if key not in run["queue"]:
                run["queue"].insert(0, key)
    data["dirty"] = []
    run["target_version"] = version
    data["target_version"] = version
    data["run"] = run
    todo = [key for key in run["queue"] if key not in run["done"]]
    todo += [key for key in run["order"] if key not in run["done"] and key not in run["queue"]]
    counts = Counter()
    for key in todo[:chunk]:
        rec = records[key]
        try:
            outcome, reason = _check(ctx, rec)
        except Failure as error:
            _fail(data, key, str(error), stamp)
            counts["failed"] += 1
            continue
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            _fail(data, key, type(error).__name__, stamp)
            counts["failed"] += 1
            continue
        run["done"][key] = prints[key]
        if key in run["queue"]:
            run["queue"].remove(key)
        data["failures"].pop(key, None)
        counts["checked"] += 1
        if outcome == STOPPED:
            counts["stopped"] += 1
        if outcome == HELD:
            counts["held"] += 1
            prior = data["holds"].get(key)
            if not prior:
                data["holds"][key] = {"kind": rec.kind, "reason": reason, "since": stamp}
            elif prior.get("reason") != reason:
                prior["reason"] = reason               # 初回時刻は変えない
        else:
            data["holds"].pop(key, None)
    for key, reason in ctx.quarantined.items():
        data["quarantined"].setdefault(key, {"reason": reason, "at": stamp})
    for key in list(data["holds"]):
        if key not in prints:
            data["holds"].pop(key)                     # 取り下げ・削除で派生物が無くなった
    for key in list(data["failures"]):
        if key not in prints and not key.startswith("collect:"):
            data["failures"].pop(key)
    for key in [k for k in data["failures"] if k.startswith("collect:")]:
        if key not in errors:
            data["failures"].pop(key)
    if ctx.retract_error is not None and not ctx.retract_consumed:
        errors["digest_retract"] = "stop_failed"   # 対象ノートが無くても撤回の失敗を残す
    for key, reason in errors.items():
        _fail(data, key, reason, stamp)
        counts["failed"] += 1
    for name, value in counts.items():
        run["counts"][name] = run["counts"].get(name, 0) + value
    if _PENDING_RESTRICTED:
        # 棚卸しの最中に検知した厳格化。関係する派生物を差分に戻し、この回は完走にしない。
        for key, rec in records.items():
            if rec.ids and _PENDING_RESTRICTED.intersection(rec.ids) and key in run["done"]:
                del run["done"][key]
                if key not in run["queue"]:
                    run["queue"].append(key)
        _PENDING_RESTRICTED.clear()
    done_files = set(data.get("_inbox_done", []))
    if any(str(file) not in done_files for file in _inbox_files(hub)):
        errors["inbox"] = "inbox_pending"      # 実行中に公開された受け口は次回。完走扱いにしない
    remaining = [key for key in run["order"] + run["queue"] if key not in run["done"]]
    data["last_attempt_at"] = stamp
    if not remaining and not run["queue"] and not errors:
        data["last_complete_at"] = stamp
        data["residual_fingerprint"] = fingerprint
        data["consecutive_failures"] = 0
        data["last_result"] = dict(run["counts"], total=len(run["done"]), run_id=run["id"])
        data["run"] = None
        state = "complete"
    else:
        if counts["failed"] and not counts["checked"]:
            data["consecutive_failures"] = int(data.get("consecutive_failures") or 0) + 1
        state = "partial"
    return {"state": state, "checked": counts["checked"], "stopped": counts["stopped"], "held": counts["held"],
            "failed": counts["failed"], "remaining": len(remaining)}


def _fail(data: dict, key: str, reason: str, stamp: str) -> None:
    prior = data["failures"].get(key) or {}
    data["failures"][key] = {"reason": reason, "at": stamp, "count": int(prior.get("count") or 0) + 1}


# ---------------------------------------------------------------- 厳格化の逆引き

def on_restricted(hub: Path, identities: Iterable[str], snapshot: dict | None = None,
                  recorded: bool = False) -> list[str]:
    """投稿が共有→非共有に厳しくなった時点で、その出典 ID を持つ派生物を探して止める。

    posts.load_with_private_ids が版の台帳を更新した直後に呼ぶ。ロックを待たない（使用中なら棚卸しの差分に
    回す）。逆引きの索引は持たず、その都度派生物の共通欄を読む（索引が消えても棚卸しで復元できる）。"""
    global _ACTIVE
    restricted = {ident for ident in identities if isinstance(ident, str) and ident}
    if not restricted:
        return []
    hub = Path(hub)
    if not recorded:
        record_restricted(hub, restricted)      # 保存できなければ例外（握りつぶさない）
    if _ACTIVE:
        _PENDING_RESTRICTED.update(restricted)   # 棚卸しの完走判定で差分に戻す
        return []
    _ACTIVE = True
    try:
        ctx = Context(hub, _now(), snapshot=snapshot)
        try:
            ctx.retract_digest()
        except (OSError, ValueError, KeyError, TypeError):
            pass
        records, _ = collect(hub, ctx)
        hits = [rec for rec in records.values() if rec.ids and restricted.intersection(rec.ids)]
        failed = []
        for rec in hits:
            try:
                _check(ctx, rec)
            except (Failure, OSError, ValueError, KeyError, TypeError, AttributeError):
                failed.append(rec.key)                  # 止められなかった。成功扱いにせず記録して棚卸しへ回す
        if ctx.retract_error is not None and not ctx.retract_consumed:
            failed.append("digest_retract")
        keys = [rec.key for rec in hits]
        if failed:
            _append_inbox(hub, {"failed": failed, "at": ctx.iso()})   # 保存できなければ例外
        if keys:
            try:
                with runner.result_export_lock(_lock_path(hub)):
                    data = load_state(hub)
                    data["dirty"] = sorted(set(data.get("dirty", [])) | set(keys))
                    stamp = ctx.iso()
                    for key in failed:
                        _fail(data, key, "stop_failed", stamp)
                    save_state(hub, data)
            except OSError:
                pass                                    # 棚卸しが動いている。次の全件照合で回収する
        return keys
    finally:
        _ACTIVE = False


# ---------------------------------------------------------------- 表示（件数だけ）

def summary(hub: Path, now: dt.datetime | None = None) -> dict:
    """doctor・Today・status が使う件数。出典 ID・題・ファイル名は含めない。"""
    now = now or _now()
    data = load_state(hub)
    run = data.get("run") or {}
    unverified = len({key for key in run.get("order", []) + run.get("queue", []) + data.get("dirty", [])
                      if key not in run.get("done", {})})
    inbox, inbox_broken, _read = _inbox_records(hub)
    stop_keys = {key for key, row in data["failures"].items()
                 if isinstance(row, dict) and row.get("reason") == "stop_failed"}
    for record in inbox:
        stop_keys.update(key for key in (record.get("failed") or []) if isinstance(key, str) and key)
    unverified += len(inbox) + len(inbox_broken)
    hold_rows = {key: row for key, row in data["holds"].items()
                 if isinstance(row, dict) and key not in stop_keys}
    reasons = Counter(row.get("reason", "missing") for row in hold_rows.values())
    last = _parse(data.get("last_complete_at"))
    started = _parse(run.get("started_at")) if run else None
    overdue = bool((last and now - last > dt.timedelta(hours=ALERT_HOURS))
                   or (not last and started and now - started > dt.timedelta(hours=ALERT_HOURS)))
    return {"unverified": unverified, "last_complete_at": data.get("last_complete_at") or "",
            "running": bool(run), "holds": sum(reasons.values()), "reasons": dict(sorted(reasons.items())),
            "failures": len(data["failures"]),
            "stop_failures": len(stop_keys) + len(inbox_broken),
            "max_failure_count": max((int(row.get("count") or 0) for row in data["failures"].values()
                                      if isinstance(row, dict)), default=0),
            "consecutive_failures": int(data.get("consecutive_failures") or 0),
            "overdue": overdue, "started": bool(data.get("last_attempt_at"))}


def _reason_text(reasons: dict) -> str:
    return "・".join(f"{REASONS.get(key, '確認待ち')} {count}" for key, count in reasons.items())


def doctor_lines(hub: Path, now: dt.datetime | None = None) -> list[str]:
    """doctor に常に出す 1 行。保留があるだけでは異常にしない。期限超過・連続失敗は警告。"""
    s = summary(hub, now)
    last = s["last_complete_at"] or "未完走"
    if s["running"] and s["last_complete_at"]:
        last += "（次の棚卸しの途中）"
    holds = f"保留 {s['holds']} 件" + (f"（{_reason_text(s['reasons'])}）" if s["holds"] else "")
    level = "警告" if s["overdue"] or s["consecutive_failures"] or s["stop_failures"] else "正常"
    failed = f" / 照合失敗 {s['failures']} 件" if s["failures"] else ""
    return [f"{level} 派生物の出典照合 — 未照合 {s['unverified']} 件 / 最終完了 {last} / {holds}"
            f"{failed} / 連続失敗 {s['consecutive_failures']} 回"]


def today_lines(hub: Path, now: dt.datetime | None = None) -> list[str]:
    """Today に出す行。期限超過・連続失敗 3 回以上・保留 1 件以上のときだけ、1 行にまとめて件数だけ。"""
    try:
        s = summary(hub, now)
    except (OSError, ValueError, layout.Migrating):
        return []
    parts = []
    if s["stop_failures"]:
        parts.append(f"停止・隔離の失敗 {s['stop_failures']} 件")
    if s["holds"]:
        parts.append(f"確認待ち {s['holds']} 件")
    if s["consecutive_failures"] >= ALERT_FAILURES or s["max_failure_count"] >= ALERT_FAILURES:
        parts.append(f"照合の連続失敗 {max(s['consecutive_failures'], s['max_failure_count'])} 回")
    if s["overdue"]:
        parts.append("全件照合の期限超過")
    if not parts:
        return []
    return ["- 派生物の出典確認: " + "・".join(parts) + "（system doctor で内訳を確認）"]


# ---------------------------------------------------------------- CLI

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="goalie system derivatives", description="派生物の出典IDの棚卸し（分割・再開可能）")
    commands = parser.add_subparsers(dest="command", required=True)
    go = commands.add_parser("run", help="棚卸しを --chunk 件まで進める（続きは次の回）")
    go.add_argument("--dir", required=True, help="ハブのフォルダ")
    go.add_argument("--chunk", type=int, default=CHUNK, help=f"1 回に照合する件数（既定 {CHUNK}）")
    go.add_argument("--if-due", action="store_true", help="未完走か期限超過のときだけ進める（毎分の段）")
    show = commands.add_parser("status", help="未照合・最終完了・保留（理由別）・連続失敗を表示する（読むだけ）")
    show.add_argument("--dir", required=True, help="ハブのフォルダ")
    args = parser.parse_args(argv)
    if args.command == "run" and args.chunk < 1:
        parser.error("--chunk は 1 以上にしてください")
    hub = Path(args.dir).expanduser().resolve()
    try:
        if args.command == "status":
            s = summary(hub)
            print(f"未照合 {s['unverified']} 件")
            print(f"最終完了 {s['last_complete_at'] or '未完走'}" + ("（棚卸しの途中）" if s["running"] else ""))
            print(f"保留 {s['holds']} 件" + (f"（{_reason_text(s['reasons'])}）" if s["holds"] else ""))
            print(f"照合の失敗 {s['failures']} 件 / 連続失敗 {s['consecutive_failures']} 回")
            return 0
        result = run(hub, chunk=args.chunk, if_due=args.if_due)
        if result["state"] == "not_due" or (result["state"] == "busy" and args.if_due):
            return 0
        if result["state"] == "busy":
            print("system derivatives: ほかの棚卸しが動いています。次の回に再試行してください", file=sys.stderr)
            return 3
        print(f"system derivatives: {'完走' if result['state'] == 'complete' else '途中'}"
              f"（照合 {result['checked']}・停止 {result['stopped']}・保留 {result['held']}・失敗 {result['failed']}"
              f"・残り {result['remaining']}）", file=sys.stderr)
        return 0 if not result["failed"] else 3
    except (OSError, ValueError) as error:
        print(f"system derivatives: {error}", file=sys.stderr)
        return 1
