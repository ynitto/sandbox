### goalie の旧 CLI の残りを整理

- 短縮形の `goalie e2e` を廃止し、`goalie system e2e` に一本化した。`posts.py`・`posts_mark.py`・`knowledge_curate.py`・`knowledge_digest.py`・`derivatives.py` の直接実行もやめ、`goalie posts`・`goalie knowledge`・`goalie system derivatives` から動かす。
- 初期設定ウィザードの旧経路の点検と控えの復元が、`goalie intake`・`goalie derivatives` に加えて `goalie cycle`・`goalie harvest`・`goalie status-page` など廃止したコマンドを呼ぶ DAG も見つけるようにした。
- `goalie system doctor`・`goalie system drift` などの診断が、配置先に `__pycache__` を書いていた不具合を直した。
- `--help` と案内の文に出るコマンド名を今の名前にそろえた。README・運用ガイド・設計書に残っていた旧コマンド名も直し、使われなくなった統合前の目標図を削除した。
