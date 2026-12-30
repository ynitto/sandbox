### change-watch: preview に経過時間別の未処理件数を追加

- `get --preview` の `backlog_age_days` で、consumer がそのレコードを前回記録してからの経過を1日未満・1日以上7日未満・7日以上に分けて集計する。新規出現と初回待ちの未処理分は経過不明として数える。
