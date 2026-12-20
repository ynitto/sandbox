### パーソナルエージェント: 構成図を最新の goalie に合わせる

- 構成図に Obsidian アプリ・Vault の `agent/` ノート・`goalie obsidian` と、その読み書き（判定の取り込み、依頼・相談の登録、返信の追記、任意の通知）を加えた。Teams は通知・クイック承認の口とし、どちらで判定しても同じ採否台帳に記録することを示した。
- `goalie job` の役割にツール指示の検証・証拠を、Copilot 定期実行に 15 分間隔の CRON を書き足した。情報インテークのルートは、変更でき既定は Vault の inbox であることと、goalie harvest が有効時に再帰走査することを示した。
- 未実装・設計段階の要素（取り込み DAG、routine 作成 Canvas、判定依頼の置き場とそれらの矢印）は全体配線図から外し、破線の表現もなくした。Kiro CLI が失敗・上限時に待ち行列へ戻す流れは実装済みなので実線で示した。
- 図の生成スクリプトに、長い役割の文字を箱に収める処理を加えた。
- Obsidian 周りに絞った配線図（`obsidian-wiring.png`・`obsidian-wiring.drawio`、生成スクリプト `obsidian-wiring-diagram.py`）を追加した。Dagu が毎分呼ぶ goalie のサブコマンド、Copilot の 15 分間隔の定期実行と高速レーン（Kiro CLI）、Vault のノートごとの人の欄と goalie の欄、Teams のクイック承認が同じ採否台帳に入ることを、「呼ぶ」「ファイル」「人」の矢印で示した。Obsidian フロントエンドの設計 §2 は新図を正とし、mermaid 図から Vault を監視していない change-watch のノードと矢印を除いた。
- 同じ流れを時間の順に並べた時系列図（`obsidian-swimlane.png`・`obsidian-swimlane.drawio`、生成スクリプト `obsidian-swimlane-diagram.py`）を追加した。役割ごとの列と、提案の判定・依頼と相談（通常レーン）・高速レーン・Teams のクイック承認の 4 つの場面で、Dagu の毎分の起動、Copilot の 15 分間隔の取得、返信が数分〜数十分後に返ることを示した。
