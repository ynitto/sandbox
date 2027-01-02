### tools/goalie: 夜間メニューの設定例から codd-gate を除外

- 夜間メニューの設定例で、`docs-followup` と `drift-scan` に渡していた codd-gate の検査結果を外した。
- `drift-scan` の `codd_gate_results` を任意にし、`doc_drift_results` だけで動くようにした。`codd_gate_results` を渡している既存の設定もそのまま動く。
