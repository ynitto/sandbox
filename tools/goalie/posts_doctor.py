"""system doctor --posts。集約を直接読み、台帳やキャッシュには書き込まず、固定の分類と件数だけを出す。"""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import ExitStack
import json
from pathlib import Path
import sqlite3
import time

import feed_triage
import layout
import posts
import runner


# 設定や非共有ファイルから任意の取得元名を出さない。
SOURCES = ("teams-chat", "teams", "teams-dm", "teams-meeting", "meeting", "mail")


def _group(name):
    return name if name in SOURCES else "その他"


class CacheCheck:
    """通常の読み取りなら再利用されるファイルだけ比較。通常の _Cache は破損時に削除するため開かない。"""

    def __init__(self, stack, hub, sources):
        self.db = None
        self.now = time.time()
        self.checked = self.different = 0
        path = posts._cache_path(hub)
        self.reason = "なし"
        if not path.is_file():
            return
        try:
            # 書き込み中のファイルや WAL を開いて補助ファイルを作らない。
            if any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-journal")):
                self.reason = "更新記録があるため比較を省略"
                return
            db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
            stack.callback(db.close)
            if db.execute("SELECT stamp FROM meta").fetchone() != (posts._cache_stamp(sources),):
                self.reason = "読み取りコードか取得元設定が違うため再利用なし"
                return
            self.db = db
        except sqlite3.Error:
            self.reason = "読み取り不可"

    def compare(self, key, stat, record):
        if self.db is None:
            return
        try:
            row = self.db.execute("SELECT mtime, ctime, size, read_at, data FROM files WHERE key=?", (key,)).fetchone()
            cached = posts._Cache.reusable(row, key, stat, self.now)
            if cached is not None:
                self.checked += 1
                # 控えと同じくタプルを JSON 配列に揃える。
                self.different += cached != json.loads(json.dumps(record, ensure_ascii=False))
        except (sqlite3.Error, TypeError, ValueError, RecursionError):
            self.db = None
            self.reason = "読み取り異常のため比較中断"

    def summary(self):
        if self.db is None:
            return f"読取キャッシュ　{self.reason}"
        return f"読取キャッシュ　再利用可能 {self.checked} ファイル / 直接読取と異なる分 {self.different} ファイル"


def _report(hub, ledger, items, warnings, seen, held, scopes):
    versions = ledger["versions"]
    active = {k: v.get("count", 1) for k, v in ledger.get("warnings", {}).items()
              if v["kind"] == "conflict" and not v.get("resolved_at")}
    print(f"台帳に記録された未解消の競合 {sum(active.values())} 件")
    counts = defaultdict(Counter)
    for key in versions:
        row = counts[_group(key.partition(":")[0])]
        row["history"] += 1
        if active:
            row["recorded"] += active.pop(posts._warning_id("conflict", key), 0)
    if active:
        print(f"うち取得元を照合できない競合 {sum(active.values())} 件")

    pending = feed_triage.load_ledger(hub).get("pending") or {}
    wanted = {key for event in pending.get("events", []) for key in event["identities"]}
    missing = wanted.copy()
    conflicts = set()
    fields = defaultdict(list)
    for warning in warnings:
        if warning["kind"] == "conflict":
            key = warning["identity"]
            counts[_group(key.partition(":")[0])]["duplicates"] += 1
            if key in wanted:
                conflicts.add(key)
        elif warning["kind"] == "fields":
            pair = scopes.get(warning["path"])
            fields[_group(pair[0]) if pair else "取得元不明"].append(warning)

    # 再受理と同じ条件で取得元ごとの保留を判定する。未知の取得元名はまとめて件数のみ表示する。
    blockers = {}
    stopped = False
    for name in SOURCES:
        ids, areas, unknown, _ = posts._reconcile_blockers(name, None, ledger, seen, held, warnings, scopes)
        blockers[name] = ids, areas
        stopped |= unknown
    if stopped:
        print("警告 取得範囲を特定できない異常があるため、再受理の候補計算は全体停止")
    for item in items:
        key = item["identity"]
        missing.discard(key)
        name = _group(item["source"])
        row = counts[name]
        row["read"] += 1
        prior = versions.get(key, {})
        if not prior.get("hash"):
            row["nohash"] += 1
        elif prior["hash"] == item["content_hash"]:
            row["same"] += 1
        elif posts._accepted_rank(prior) != [posts._moment(item["observed_at"]).timestamp(), item["deleted"]]:
            row["different_rank"] += 1
        else:
            row["conflict"] += 1
            if key in wanted:
                conflicts.add(key)
            if name in blockers:
                ids, areas = blockers[name]
                if key in ids or (name, item["scope"]) in areas:
                    row["blocked"] += 1

    for name in (*SOURCES, "その他"):
        row = counts[name]
        ids, areas = blockers.get(name, ((), ()))
        if row or ids or areas or name in fields or name == "teams-chat":
            print(f'{name}　台帳 {row["history"]} / 記録済み競合 {row["recorded"]} / 直接読取 {row["read"]} / '
                  f'台帳と同一版競合 {row["conflict"]} / 集約同士の競合 {row["duplicates"]} / '
                  f'内容一致 {row["same"]} / 別版で内容差 {row["different_rank"]} / 比較元なし {row["nohash"]}')
            if name in blockers:
                print(f'  保留範囲 {len(areas)} / 保留投稿 {len(ids)} / 保留された台帳競合 {row["blocked"]}')
    print(f"必須項目不足 {sum(map(len, fields.values()))} 件")
    for name, group in sorted(fields.items()):
        print(f"  {name}　{posts._field_breakdown(group)}")
    print(f"振り分け待ちの出典 {len(wanted)} 件 / 今回競合 {len(conflicts)} 件 / "
          f"競合以外で直接読取なし {len(missing - conflicts)} 件")


def run(hub: Path) -> int:
    try:
        path = posts._scope_ledger_path(hub)
        if not path.is_file():
            print("版台帳がありません。対象のハブを確認してください。")
            return 1
        before = path.stat()
        ledger = runner.read_export_json(path)
        if ledger.get("hash_version") != posts.HASH_VERSION:
            print("版台帳と現在の比較方式が違うため診断できません。")
            return 1
        places = posts.read_roots(hub)
        if not places:
            print("集約の置き場所が未設定です。")
            return 1
        block = posts.read_config(hub)
        sources = posts.read_sources(block)
        seen, held, scopes = {}, {}, {}
        print("集約を直接読み取っています。台帳・キャッシュは更新しません。", flush=True)
        with ExitStack() as stack:
            cache = CacheCheck(stack, hub, sources)
            items, warnings = posts.read_places(
                places, seen_scopes=seen, held=held, sources=sources,
                all_private_declared=posts.sources_state(block) == "empty",
                file_scopes=scopes, compare_record=cache.compare)
            print(cache.summary())
        _report(hub, ledger, items, warnings, seen, held, scopes)
        after = path.stat()
        if (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, after.st_size):
            print("警告 診断中に版台帳が更新されました。再度診断してください。")
            return 1
        return 0
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError, layout.Migrating) as error:
        print(f"診断を完了できませんでした（{type(error).__name__}）。")
        return 1
