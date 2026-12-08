### feat: パーソナルエージェントの結果を同期 outbox に出力

- goalie に `job export-results` を追加し、Teams の提出台帳に対応する作業結果を依頼ごとの JSON に出力する。
- Teams ブリッジに GitLab への公開を要求せず作業結果を返す `mode: result` を追加した。
- draw.io 構成図、毎分の Dagu 設定例、Power Automate の返信レシピを追加した。
- `job finish` / `job done` で宣言した成果物を `job export-results` が同期 outbox へコピーし、結果 JSON に相対パス・サイズ・SHA-256 を記録する。
- パーソナルエージェントの定型業務に `statemachine-use` の実行指示を加え、Discovery から既存の業務係へ再利用・作成・改善を提案できるようにした。
- `job route-sync` を追加し、探索ルートから振り先と分散ステートマシンの索引を毎分更新する。
- パーソナルエージェントのローカル設定を生成し、手動設定を案内する再実行可能な初期設定ウィザードを追加した。
