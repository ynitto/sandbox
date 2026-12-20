### goalie: 毎分の呼び出しを goalie run にまとめ、Dagu の DAG を agent-cycle 1 本にした

- `goalie run` を追加。段の表を見て、毎分の段（vault import → proposals → cycle → jobs → vault export）を固定の順で呼ぶだけの起動係。1 つの段が失敗してもほかの段は動く。
- `goalie vault import|export` を追加。Vault の運用ノートに書くのは vault の段だけになり、提案の同期は Vault に書かなくなった。
- 取り込み（Teams・メールのアダプタ、原文の保管、印付け）と harvest は、`run` が番を決めて `.goalie/runs/` の待ち行列に入れ、`goalie worker` が動かす。番の規則と設定はハブの `.goalie/config/goalie.json`、記録は `.goalie/schedule.json`。
- agent-cycle は受付 → `run` → `worker --detach` の 3 段になり、`goalie-harvest`・`intake-adapters`・`intake-mark`・`intake-archive` の DAG 例を削除。初期設定ウィザードは `goalie.json` を書き、手編集の無い古い DAG を消す。診断とバックアップも `goalie.json` を扱う。
- Windows と実際の Dagu での動作は未検証。
