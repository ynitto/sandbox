### goalie の旧 CLI の残りを整理

- 短縮形の `goalie e2e` を廃止し、`goalie system e2e` に一本化した。`posts.py`・`posts_mark.py`・`knowledge_curate.py`・`knowledge_digest.py`・`derivatives.py`・`feed_triage.py` の直接実行もやめ、`goalie posts`・`goalie knowledge`・`goalie system derivatives` から動かす。
- フィードの計測は `feed_events.py stats` の直接実行から `goalie posts stats` に移した。
- `work`・`policy` でも、`--dir` を操作の前後どちらにも書けるようにした。内部に残っていた旧コマンド名への読み替えをなくした。
- 初期設定ウィザードの旧経路の点検と控えの復元が、`goalie intake`・`goalie derivatives` に加えて `goalie cycle`・`goalie harvest`・`goalie status-page` など廃止したコマンドを呼ぶ DAG も見つけるようにした。
- `goalie system doctor`・`goalie system drift` などの診断が、配置先に `__pycache__` を書いていた不具合を直した。
- `--help` と案内の文に出るコマンド名を今の名前にそろえた。README・運用ガイド・設計書に残っていた旧コマンド名も直し、使われなくなった統合前の目標図を削除した。
- コマンドの書き方と結果をそろえた。
  - すべてのコマンドの `--help` に `--dir` と引数の説明が出る。英語のままだった「今日」や提案まわりの文を日本語にした。
  - エラーの頭に、打ったコマンド名（`policy criteria: …`・`job finish: …`）が付く。
  - 終了コードを 0 完了・1 失敗・2 引数か対象の誤り・3 競合にそろえた（`job` は従来どおり）。`request`・`proposal --kind today`・`policy criteria`・`vault today`・`vault today-sync` の失敗は 2 から 1 に、範囲外の数値は 1 から 2 に、パターンの採否中の競合は 1 から 3 に変わる。
  - `knowledge curate --audit-only` を廃止した。`goalie knowledge audit` を使う。
