### tools/goalie: 似たサブコマンドを整理し、人の操作と機械の入口を分けた

- `goalie job` は Copilot・Luna・外のツールが受け箱とやり取りする入口（`next`・`step`・`report`・`start`・`run`）だけにした。以前の報告のコマンド（`done`・`dispatched`・`route`・`finish`）は以前の形で渡した依頼を終えられるよう動くまま残し、ヘルプからは外した。
- 人が受け箱を見る・片付ける操作を `goalie system jobs` にまとめた。`show`（以前の `job status` と `system status-page`。状態ページは `--format html`）、`close`（動いていない依頼を閉じる）、`withdraw`（以前の `job sweep`）、`goalie run` が呼ぶ `notify-stuck`（以前の `job detect-stuck`）と `export`（以前の `job export-results`）。
- 振り先の操作を `goalie system targets`（`add`・`remove`・`list`・`sync`・`correct`。以前の `job target`・`job route-sync`・`job route-feedback`）に、自動実行のプロンプトを `goalie system prompt`（以前の `job prompt`）にした。`goal show` と同じ表示だった `system status` は消した。
- 以前の名前は別名として残さず、打つと移り先を案内して終了コード 2 で止まる。`system doctor`・`system drift` の旧経路点検は、以前の名前を呼ぶ DAG を知らせる。
- Dagu の手動実行の例は `goalie-jobs-show.example.yaml` の 1 本にまとめた（Markdown の一覧と HTML の状態ページ）。README・パーソナルエージェントのガイド・構成図（全体図と Obsidian 配線図）・doctor の案内を新しい名前にそろえた。
- 実機（Windows・Copilot アプリ・Dagu）では、更新後に `python tools/goalie/install.py` を実行して DAG とプロンプトを作り直す必要がある。
