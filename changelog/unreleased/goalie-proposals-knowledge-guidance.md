### feat: goalie proposals の自動同期とナレッジ系スキル指示

- goalie に `proposals export` と `proposals import-decisions` を追加し、毎分の Dagu 例から承認待ちの提案を同期 outbox に出力し、Teams の採否を同期 inbox から取り込めるようにした。
- goalie の依頼実行時に `persona-use`、`ltm-use`、`wiki-use` を使い分ける指示を追加し、構成図のフォルダ作業とナレッジ系スキルの表記を更新した。
