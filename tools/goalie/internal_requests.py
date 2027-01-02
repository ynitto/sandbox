"""内部依頼の目的の表。識別だけをここに集め、選び方・検証・失敗の数え方は目的ごとに残す。

対象は goalie が自分で出す問いだけ。人の依頼・Teams・定型実行と、人が選んだ出来事の
提案下書き（event-draft）は載せない。表に無い依頼は呼び出し側が従来どおり扱う。
"""
from __future__ import annotations

import json
from pathlib import Path

# 受け箱の label 末尾。旧名も読む。today_pilot は job_id の接頭辞で見分ける。
PURPOSES = {
    "posts_mark": {
        "labels": ("posts-mark",),
        "legacy_labels": ("intake-mark",),
        "match": "suffix",
        "stages": ("candidate_generation",),
        "ledger": ".goalie/discovery/posts-marks.json",
        "legacy_ledger": ".goalie/discovery/intake-marks.json",
        "lock": ".goalie/discovery/posts-marks.lock",
        "eligible": "新旧の印台帳が併存していないこと。intake_guard と posts.guard",
        "unknown": "受け箱が結果不明として保留し、収集側は依頼が残っている間待つ。再送しない",
    },
    "event_triage": {
        "labels": ("event-triage",),
        "legacy_labels": (),
        "match": "suffix",
        "stages": ("candidate_generation",),
        "ledger": ".goalie/event-triage.json",
        "lock": ".goalie/event-triage.lock",
        "eligible": "event_switch.effective の triage。intake_guard と posts.guard",
        "unknown": "受け箱が結果不明として保留し、収集側は依頼が残っている間待つ。再送しない",
    },
    "knowledge_pages": {
        "labels": ("knowledge-pages",),
        "legacy_labels": (),
        "match": "suffix",
        "stages": ("candidate_generation",),
        "ledger": ".goalie/knowledge-pages.json",
        "lock": ".goalie/knowledge-pages.lock",
        "eligible": "event_switch.pages。intake_guard と posts.guard",
        "unknown": "受け箱が結果不明として保留し、収集側は依頼が残っている間待つ。再送しない",
    },
    "today_pilot": {
        "labels": ("today-candidates", "today-job"),
        "legacy_labels": (),
        "match": "prefix",
        "prefixes": ("today-cand-", "today-job-"),
        "stages": ("candidate_generation", "investigation", "reply_draft"),
        "ledger": ".goalie/today-pilot/dispatch.json",
        "lock": ".goalie/today-pilot/.pilot.lock",
        "eligible": "today_pilot.may_claim（自動実行の許可と候補の出典）",
        "unknown": "execution_unknown で止め、同じ依頼を再試行しない。候補の送信中断は破棄する",
    },
    "discovery": {
        "labels": ("goalie",),
        "legacy_labels": (),
        "match": "suffix",
        "stages": (),
        "ledger": ".goalie/discovery/evaluation.json",
        "lock": ".goalie/lock",
        "eligible": "goalie.evaluation_ready（評価資料の出典と版）",
        "unknown": "evaluation-unknown として畳み、同じ inflight の依頼は再送しない",
    },
}

# 表に載せない旧の受け箱ラベル。runner の intake 扱いだけ従来どおり残す。
LEGACY_INTAKE_SUFFIXES = ("-event-draft",)
BATCH = ("posts_mark", "event_triage", "knowledge_pages")
SWEEP_KIND = {"posts-mark": "posts_mark", "event-triage": "event_triage", "knowledge-pages": "knowledge_pages"}


def suffixes(name: str) -> tuple[str, ...]:
    row = PURPOSES[name]
    return tuple("-" + label for label in (*row["labels"], *row["legacy_labels"]))


def matches(name: str, job_id: str) -> bool:
    """その目的の依頼 ID か。接頭辞と末尾は独立に見る（両方に当たる ID もある）。"""
    if name not in PURPOSES or not isinstance(job_id, str) or not job_id:
        return False
    row = PURPOSES[name]
    if row["match"] == "prefix":
        return job_id.startswith(row["prefixes"])
    return job_id.endswith(suffixes(name))


def of(job_id: str) -> str | None:
    """受け箱の依頼 ID から目的を返す。計測・識別用。挙動の判定には matches を使う。"""
    if not isinstance(job_id, str) or not job_id:
        return None
    for name in PURPOSES:
        if matches(name, job_id):
            return name
    return None


def is_today(job_id: str) -> bool:
    return matches("today_pilot", job_id)


def is_discovery(job_id: str) -> bool:
    return matches("discovery", job_id)


def is_batch(job_id: str) -> bool:
    return any(matches(name, job_id) for name in BATCH)


def is_intake(job_id: str) -> bool:
    return job_id.endswith(LEGACY_INTAKE_SUFFIXES) or is_batch(job_id)


def intake_suffixes() -> tuple[str, ...]:
    return (*LEGACY_INTAKE_SUFFIXES, *suffixes("event_triage"), *suffixes("knowledge_pages"), *suffixes("posts_mark"))


def _read(path: Path):
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, TypeError, UnicodeError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _ids(values) -> set[str]:
    if not isinstance(values, (list, tuple, set)):
        return set()
    return {value for value in values if isinstance(value, str) and value.strip()}


def _ledger_path(hub: Path, relative: str) -> Path:
    path = Path(relative)
    if path.parent == Path(".goalie") and path.name in ("event-triage.json", "knowledge-pages.json"):
        import layout
        return layout.at(hub, path)
    if relative.startswith(".goalie/today-pilot/"):
        import layout
        return layout.place(hub, "today-pilot") / path.name
    return hub / path


def sources_by_purpose(hub: Path) -> dict[str, set[str]]:
    """台帳と受け箱から、目的ごとの現行の出典 ID を読む。書けない・読めない目的は空。"""
    hub = Path(hub)
    found = {name: set() for name in PURPOSES}

    marks = _read(hub / PURPOSES["posts_mark"]["ledger"]) or _read(hub / PURPOSES["posts_mark"]["legacy_ledger"])
    pending = (marks or {}).get("pending") if isinstance((marks or {}).get("pending"), dict) else {}
    for item in pending.get("items") or []:
        if isinstance(item, dict) and isinstance(item.get("identity"), str):
            found["posts_mark"].add(item["identity"])

    triage = _read(_ledger_path(hub, PURPOSES["event_triage"]["ledger"]))
    pending = (triage or {}).get("pending") if isinstance((triage or {}).get("pending"), dict) else {}
    for event in pending.get("events") or []:
        if isinstance(event, dict):
            found["event_triage"].update(_ids(event.get("identities")))

    pages = _read(_ledger_path(hub, PURPOSES["knowledge_pages"]["ledger"]))
    pending = (pages or {}).get("pending") if isinstance((pages or {}).get("pending"), dict) else {}
    hashes = pending.get("hashes") if isinstance(pending.get("hashes"), dict) else {}
    found["knowledge_pages"].update(key for key in hashes if isinstance(key, str) and key.strip())

    today_ids = _today_sources(hub)
    found["today_pilot"].update(today_ids)

    evaluation = _read(hub / PURPOSES["discovery"]["ledger"])
    if evaluation:
        found["discovery"].update(_ids(evaluation.get("source_ids")))
        if not found["discovery"]:
            found["discovery"].update(_evaluation_locations(evaluation.get("sources")))

    box = hub / ".copilot-jobs"
    for state in ("pending", "running", "dispatched"):
        folder = box / state
        if not folder.is_dir():
            continue
        for path in folder.glob("*.md"):
            name = of(path.stem)
            if name is None:
                continue
            found[name].update(_job_sources(path))
    return found


def _today_sources(hub: Path) -> set[str]:
    folder = _ledger_path(hub, PURPOSES["today_pilot"]["ledger"]).parent
    keys = set()
    catalog = _read(folder / "catalog.json") or {}
    rows = catalog.get("rows") if isinstance(catalog.get("rows"), dict) else {}
    for row in rows.values():
        if isinstance(row, dict):
            keys.update(_ids(row.get("source_ids")))
    pending = _read(folder / "pending.json") or {}
    for row in pending.get("snapshot") or []:
        if isinstance(row, dict) and isinstance(row.get("source_id"), str):
            keys.add(row["source_id"])
    if not keys:
        return set()
    try:
        import posts
        import today_candidates
        mapping = {today_candidates.source_key(item): item["identity"] for item in posts.scan(hub)}
    except (OSError, ValueError, TypeError, KeyError):
        return keys
    return {mapping.get(key, key) for key in keys}


def _evaluation_locations(sources) -> set[str]:
    found = set()
    rows = sources.values() if isinstance(sources, dict) else sources if isinstance(sources, list) else ()
    for group in rows:
        items = group if isinstance(group, list) else [group]
        for item in items:
            if isinstance(item, dict):
                found.update(_ids(item.get("locations")))
    return found


def _job_sources(path: Path) -> set[str]:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return set()
    first = text.split("\n", 1)[0]
    prefix = "<!-- copilot-app-job: "
    if not first.startswith(prefix) or not first.endswith(" -->"):
        return set()
    try:
        meta = json.loads(first[len(prefix):-4])
    except (ValueError, RecursionError):
        return set()
    if not isinstance(meta, dict):
        return set()
    ids = _ids(meta.get("source_ids"))
    guard = meta.get("intake_guard")
    if isinstance(guard, dict):
        ids.update(_ids(guard.get("identities")))
    evaluation = meta.get("evaluation")
    if isinstance(evaluation, dict):
        ids.update(_ids(evaluation.get("source_ids")))
        ids.update(_evaluation_locations(evaluation.get("sources")))
    return ids


def overlap(hub: Path) -> dict:
    """同じ出典が複数目的に出ている件数。記録はしない。"""
    by_purpose = sources_by_purpose(hub)
    owners: dict[str, set[str]] = {}
    for name, ids in by_purpose.items():
        for ident in ids:
            owners.setdefault(ident, set()).add(name)
    shared = {ident: names for ident, names in owners.items() if len(names) > 1}
    pairs: dict[str, int] = {}
    for names in shared.values():
        key = "+".join(sorted(names))
        pairs[key] = pairs.get(key, 0) + 1
    return {"sources": len(shared), "pairs": pairs,
            "by_purpose": {name: len(ids) for name, ids in by_purpose.items()}}


def doctor_lines(hub: Path) -> list[str]:
    """doctor に出す 1 行。件数だけ。合否には数えない。"""
    try:
        report = overlap(hub)
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as error:
        return [f"警告 内部依頼の出典の重なり — 状態を読めません（{type(error).__name__}）"]
    extra = ""
    if report["pairs"]:
        extra = "（" + "、".join(f"{name} {count}" for name, count in sorted(report["pairs"].items())) + "）"
    return [f"正常 内部依頼の出典の重なり — 複数目的 {report['sources']} 件{extra}"]
