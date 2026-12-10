### hookpack・software-factory・goalie の終端判定と送信先解決を修正

- hookpack で `--auto-eval` が `TERMINAL` を返したときに終端到達を記録し、空の報告項目に次の行の内容が混入しないようにする。
- software-factory で5役すべてのレビュー結果がある場合だけレビュー完了と判定し、Draft に変わった MR をマージしない。
- goalie で `engine_history` が `null` の依頼でも実行先を振り分け、git push の送信先省略時は既定の remote を解決して検査する。
