# #1474 通過後の台帳の再現記録

旧形式との互換性を確認する証拠なので、現行形式に合わせて更新しない。
すべて合成入力。第1段階は ../a47fc404/README.md の手順で生成した catalog.json を使う。

第2段階はリポジトリのルートで次を実行し、7ea3c84 の実装を別ディレクトリに展開する。
一時ハブの時刻は 2026-12-21 00:00 UTC。seen を残し、同じ teams/general に late を追加する。

```sh
export F="$PWD/tools/goalie/test/fixtures"
work=$(mktemp -d)
git archive 7ea3c84cb5e3db5dedd8f1b5c63c7bc3a555bb46:tools/goalie | tar xf - -C "$work"
cd "$work/test"
python3 - <<'PY'
from test_today_pilot import TodayPilot, NOW, fixtures, Path
import os
f = Path(os.environ["F"])
t = TodayPilot()
t.setUp()
t.p.catalog.parent.mkdir(parents=True, exist_ok=True)
t.p.catalog.write_bytes((f/"a47fc404/catalog.json").read_bytes())
fixtures.post_file(t.inbox, "seen.md", id="seen", title="seen",
                   updated_at=NOW.isoformat(), posted_at=NOW.isoformat())
fixtures.post_file(t.inbox, "late.md", id="late", title="late", posted_at="2026-10-29T23:00:00-07:00")
assert t.p.prepare()["state"] == "no_new_items"
with t.p.state()._transaction() as db:
    lines = [s for s in db.iterdump() if s.startswith("INSERT INTO")]
    print(lines)
    (f/"7ea3c84/state.sql").write_text("\n".join(lines)+"\n")
t.doCleanups()
PY
```

prepare は no_new_items。SQLite の非空テーブルの INSERT だけを保存した。
initial_scopes は general、initial_items は late、reviewed_items は seen の各1件。
第3段階は test_a47fc404_then_7ea3c84_then_recheck_late が同じ投稿と台帳を復元し、
新規範囲の古い投稿も置く。更新後の prepare で初めて late だけが候補になる。
