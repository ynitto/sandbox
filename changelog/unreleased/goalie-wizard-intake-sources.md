### goalie 初期設定ウィザードで共有の投稿が印付けや「今日」に出ない問題を修正

- 集約マークダウンの置き場所を指定すると、`intake.sources` が未設定の場合に Teams とメールを `public` で登録するようにした。空の `{}` を含む既存の設定と `allow_private_copilot` は保持する。
