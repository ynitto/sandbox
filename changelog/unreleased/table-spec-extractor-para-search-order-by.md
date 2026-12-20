### table-spec-extractor: 段落検索が毎回構文エラーで止まる不具合を修正

- 段落検索のクエリで `ORDER BY` が `MATCH` の直後にあり、`run.py search` が毎回失敗していた。セル検索と同じく `WITH` を挟む形に直した。
- Neo4j なしで動く検索のテストを追加した。
- 表を Markdown に変えるとき、Windows の改行（CRLF）の `\r` がセルに残っていたのを直した。改行は 1 つの空白にまとめる。
- スキル同梱のテスト（pytest 形式）を CI で回すようにした。
