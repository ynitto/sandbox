### goalie の投稿・ナレッジ・設定保守コマンドを再編

- 投稿の操作を `goalie posts` にまとめ、印付けを `goalie posts mark preview|run` から実行できるようにした。
- `goalie knowledge curate|digest|audit|undo|selfcheck` を追加し、派生物の棚卸しを `goalie system derivatives run|status` に移した。旧コマンドの `goalie intake` と `goalie derivatives` は廃止した。
- 初期設定ウィザードの再実行で `goalie.json` の `intake` を `posts` に移し、旧印台帳を移行する。新旧の設定が混在するときは両方で許可した範囲だけを共有する。旧台帳だけが残る間は印付けを停止する。
- README・運用ガイド・構成図を新しいコマンド名に合わせ、外部向けガイドラインを `docs/guides/goalie-posts-guideline.md` に改名した。
