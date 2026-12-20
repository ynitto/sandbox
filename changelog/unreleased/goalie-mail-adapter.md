### goalie Outlook のメールを取り込み、Teams と 1 本の DAG にまとめる

- メールのアダプタ `mail_adapter.py` を追加した。Outlook のメールを 1 通 1 ファイルのプレーンテキストで置いたフォルダ（goalie の inbox の外）を読むだけで、共通形式の項目（`source: mail`）を書く。差出人・送信日時・宛先・CC・件名などの見出し（全角コロン・全角空白・英語の見出しも可）、UTF-8・Shift_JIS・UTF-16 を読む。ID は差出人・送信日時・件名から作る。スレッドは返信の見出しがあればそれで、無ければ件名でまとめ、GitLab・Jira・Redmine などの通知は件名でまとめない（決まりは `thread_rule` に残す）。引用された以前のやりとりは省く。
- Teams とメールのアダプタをまとめて動かす `intake_adapters.py` と、その DAG の例 `intake-adapters.example.yaml` を追加した。Teams だけの `intake-teams.example.yaml` は削除した。
- 初期設定ウィザードの確認画面に「12. メールのフォルダ」を足した（以降の番号は 1 つずつ後ろにずれる）。Teams の生データかメールのフォルダを指定すると `intake-adapters.yaml`（5 分ごと）を生成し、以前の `intake-teams.yaml` は手編集が無ければ消す。`goalie.py drift` と控えも新しい DAG を扱う。
- GitLab の通知メールは、本文の課題・マージリクエスト・エピックのリンクから「ホスト＋プロジェクト＋種類＋番号」でまとめる（課題 #12 とマージリクエスト !12 は別）。リンクのホストが差出人のドメインに関係するときだけ使い、対象が絞れなければまとめない。
- Jira の通知メールも、本文の課題のリンク（`/browse/PROJ-123`）から「ホスト＋課題キー」でまとめる。別の Jira の環境の同じキーは別の課題として扱う。
