### goalie 過去の Teams アーカイブを情報インテークに取り込める

- frontmatter の無い過去の Markdown を、取り込みと同じ形式の項目に変換して情報インテークのルートに書く `intake_import.py` を追加した。投稿の見出し行（日時・書き手）で投稿に分け、1 ファイルを 1 スレッドにする。見出し行の形は正規表現で指定できる。
- 何度変換しても同じ ID になり、同じ内容なら書き換えない。題は本文から作らず、添付は名前だけにする。`--dry-run`・`--limit`・`--since`・`--status done` で試し方と量を選べる。
- `intake.py write` が `--thread-id`・`--channel`・`--author`・`--posted-at` を書けるようにした。
