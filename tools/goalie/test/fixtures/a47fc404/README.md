# 旧台帳の再現記録

旧形式との互換性を確認する証拠なので、現行形式に合わせて更新しない。

`a47fc404732291e7678f4a10908e7818daf25542` の tools/goalie/test で次を実行した。
TodayPilot.setUp の一時ハブで、時刻は 2026-12-21 00:00 UTC、me 未設定、
private_hub・prepare_candidates 有効、対象は teams。公開 inbox のみ、teams と mail の
共有上限は public。投稿は teams/general、public、書き手「書き手」、本文「本文です」。

```python
from test_today_pilot import TodayPilot, NOW, fixtures, json, Path

t = TodayPilot()
t.setUp()
fixtures.post_file(t.inbox, "seen.md", id="seen", title="seen",
                   updated_at=NOW.isoformat(), posted_at=NOW.isoformat())
batch = t.p.prepare()["batch_id"]
t.p.collect(json.dumps({"work_id": batch, "proposals": []}))
Path("catalog.json").write_bytes(t.p.catalog.read_bytes())
t.doCleanups()
```

バッチ ID は毎回変わる。旧 SQLite に初回範囲の記録は不要で、移行入力はこの JSON のみ。
現行版の test_legacy_catalog_keeps_late_post_in_used_scope で seen と台帳を復元し、
general と新規の new に posted_at=2026-10-29T23:00:00-07:00 の late を追加して
prepare する。general の late だけが候補になる。
