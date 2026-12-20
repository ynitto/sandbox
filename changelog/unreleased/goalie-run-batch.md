### goalie: 毎分の呼び出しを goalie run に、バッチ処理を goalie batch にまとめ、Dagu の DAG を 2 本にした

- `goalie run` を追加。段の表を見て、毎分の段（vault import → proposals → cycle → jobs → vault export）を固定の順で呼ぶだけの起動係。1 つの段が失敗してもほかの段は動く。
- `goalie vault import|export` を追加。Vault の運用ノートに書くのは vault の段だけになり、提案の同期は Vault に書かなくなった。
- `goalie batch` を追加。取り込み（Teams・メールのアダプタ、原文の保管、印付け）と harvest の番を決め、1 回に 1 件だけ前景で動かす（取り込みと harvest を交互に、harvest は目標ごと）。番の規則と設定はハブの `.goalie/config/goalie.json`、記録は `.goalie/schedule.json`（run）と `.goalie/batch.json`（batch）。
- 印付けは Copilot に依頼を送る前に「この ID で送る」を記録し、途中で止められても次の回に受け箱を照合するので、同じ依頼を二重に置かない。
- DAG は agent-cycle（受付 → `run`）と新しい agent-batch（`batch`）の 2 本。`goalie-harvest`・`intake-adapters`・`intake-mark`・`intake-archive` の DAG 例を削除。初期設定ウィザードは 2 本の DAG と `goalie.json` を書き、手編集の無い古い DAG を消す。診断とバックアップも合わせた。
- Windows と実際の Dagu での動作は未検証。
