### goalie 過去の Teams アーカイブを情報インテークに取り込める

- 過去の Markdown（frontmatter の有無を問わない）を、取り込みと同じ形式の項目に変換して情報インテークのルートに書く `intake_import.py` を追加した。投稿の見出し行（日時・書き手）で投稿に分け、1 ファイルを 1 スレッドにする。見出し行の形は正規表現で指定できる。
- Teams の書き出し（`type: teams-channel` / `teams-chat`）は frontmatter の team・channel・date・ID を使い、1 スレッド 1 日 1 ファイルを `---` の区切りで投稿に分け、各投稿の先頭の行から時刻と書き手を読む。スレッドは frontmatter の message_id（親投稿）で、日をまたいでも 1 つにまとまる。
- 何度変換しても同じ ID になり、同じ内容なら書き換えない。題は本文から作らず、添付は名前だけにする。`--dry-run`・`--limit`・`--since`・`--status done` で試し方と量を選べる。
- `intake.py write` が `--thread-id`・`--channel`・`--author`・`--posted-at` を書けるようにした。
- 情報インテークのルートに届く Teams の書き出しを、フィード・印付け・原文の保管が読む前に投稿ごとの項目へ変換するようにした。元のファイルは書き換えず、項目としては読まない。
- フィードの初回に出す範囲（`feed.backfill_hours`）の既定を 24 時間から 1 週間（168 時間）にした。
