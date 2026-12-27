### goalie の投稿・ナレッジ・設定保守コマンドを再編

- 投稿の操作を `goalie posts` にまとめ、印付けを `goalie posts mark preview|run` から実行できるようにした。
- `goalie knowledge curate|digest|audit|undo|selfcheck` を追加し、派生物の棚卸しを `goalie system derivatives run|status` に移した。旧コマンドの `goalie intake` と `goalie derivatives` は廃止した。
- 初期設定ウィザードの再実行で `goalie.json` の `intake` を `posts` に移し、旧印台帳を移行する。新旧の設定が混在するときは両方で許可した範囲だけを共有する。旧台帳だけが残る間は印付けを停止する。呼び名を片方で空にした停止指定は混在・移行後も保つ。新旧の印台帳が併存する間は印付けの新しい依頼と受け箱の印付け依頼の取り出しを止める。
- 復元は控えの Dagu YAML が旧 `goalie intake`・旧 `goalie derivatives` を呼んでいれば書き戻さずに保持する（点検と同じ判定）。
- README・運用ガイド・構成図を新しいコマンド名に合わせ、外部向けガイドラインを `docs/guides/goalie-posts-guideline.md` に改名した。
