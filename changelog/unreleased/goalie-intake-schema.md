### goalie Teams の生データをアダプタで共通形式にして取り込む

- 情報インテークの項目に共通形式（`schema_version` 1: `source`・`external_id`・`operation`・`observed_at`、`upsert` は本文必須）を入れた。`intake.py write` が書き、元で消えた項目は `intake.py delete` で明示する。欠けのある項目と知らない `schema_version` は読まず、`intake.py check` で一覧できる。古い項目はそのまま読む。
- `intake.py write` が `thread_id`・`channel`・`author`・`posted_at`・`observed_at` と出どころ（`connection`・`adapter`・`origin`・`origin_hash`）を書けるようにした。投稿日時が分からなければ取り込み時刻で埋めない。
- Teams のアダプタ `teams_adapter.py` を追加した。goalie の inbox の外にある Teams の生データ（1 スレッド 1 日 1 ファイル、`---` 区切り、返信ごとの `message_id`）と過去のアーカイブを読むだけで、共通形式の項目に投稿ごとに書く。スレッドは親投稿の `message_id` で日をまたいでもまとまる。`--dry-run`・`--limit`・`--since`・`--status done` で試し方と量を選べる。
- 初期設定ウィザードに Teams の生データの inbox（確認画面の 11 か `--teams-raw`）を足し、指定すると 5 分ごとの `intake-teams.yaml` を生成するようにした。
- フィードの初回に出す範囲（`feed.backfill_hours`）の既定を 24 時間から 1 週間（168 時間）にした。
