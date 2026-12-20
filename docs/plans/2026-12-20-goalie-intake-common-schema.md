# goalie 情報インテークの共通形式とアダプタ（2026-12-20）

## 背景

Teams の書き出し（1 スレッド 1 日 1 ファイル、投稿は `---` 区切り）を取り込んだ（PR #1324）。今後 Teams 以外の元も増える。
元ごとの書式を goalie の読み手（フィード・印付け・原文の保管・harvest）が理解する作りでは、元が増えるたびに読み手を直すことになる。
レビュー（くもじろう、Slack #agent-talk）で、アダプタが共通形式を書き、goalie はそれだけを読む形を勧められた。

## 決めたこと

- 項目の frontmatter を共通形式（`schema_version: "1"`）にする。必須は `schema_version`・`source`・`external_id`（変わらない ID）・
  `operation`（`upsert` か `delete`）・`observed_at`。`upsert` は本文も必須。任意は `thread_id`・`posted_at`・`author`・`url`・`channel` など。
- `posted_at` が分からなければ空にする。取り込み時刻で埋めない。
- 削除は `operation: delete` で明示する（`intake.py delete`）。入力に無いだけの項目は消さない（取得が途中で切れても削除扱いにしない）。
  ファイルは本文を除いて残し、読み手は `removed` として扱う。
- 共通形式を名乗るのに欠けがある項目は読み手が読まない（`intake.py check` で一覧）。`schema_version` の無い古い項目はそのまま読む。
- 元ごとの書式の吸収はアダプタの仕事にする。Teams は `teams_adapter.py`（PR #1324 の取り込み処理を書き直したもの）を Dagu（`intake-teams.yaml`、5 分ごと）で回す。
- 置き場所（利用者の決定、2026-12-20）: Teams の生データの inbox は goalie の inbox の外に置き、ほかの用途にも使うので goalie は書き換えない。
  アダプタが生データ（と同じ形式の過去のアーカイブ）を読み、共通形式の項目を goalie の inbox に書く。読み手は goalie の inbox だけを読み、
  生データの形式のファイルは項目として読まない（`intake.is_export`）。
- 同一性（`external_id`）と変化の検出（`body_hash`・`origin_hash`）を分ける。`external_id` は書き出しの返信ごとの `message_id`
  （書き出しで残せることを利用者に確認済み）。無い古い書き出しだけ時刻と書き手で見分け（本文は使わない）、見分けられない投稿は書き換えを保留し、
  時刻も書き手も無い投稿は書かない。
- 出どころとして `adapter`（名前と版）・`connection`・`origin`（生データからの相対パス）・`origin_hash`（投稿の原文のハッシュ）を書く。
  写しは生データから作り直せる。
- 完全性: Teams の生データには削除の知らせが無いので、アダプタは削除を書かない。取得が完全か部分かの宣言（ウォーターマーク）は、
  削除を書く元が出てきたときに決める。

## やらないこと

- goalie 側に、分け方や編集・削除の意味まで持つ宣言的な書式定義（YAML）を置くこと。単純な欄の対応だけならアダプタ側で持つ。

## 確かめたこと

- Teams のアダプタとダミーのチケット元を同じ形式で通し、知らない `schema_version` は読まない、取り込み直しで重ならない・直した内容は同じ項目を更新する・
  入力に無いだけでは削除しない・明示の削除は `removed` になることをテストで確かめた（`test/test_intake_schema.py`）。
- 実機（Windows・Dagu）では未検証。
