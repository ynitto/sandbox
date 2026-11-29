# 失敗ログの診断

`$DIAGNOSE ./failure.log --dag ./daily-report.yaml` で、根拠のログ行と修正案を表示する。
ログファイルを省くと標準入力から読む。`--json` を付けると `findings` 配列を出力する。
`--dag` を指定すると、根拠の行に DAG のステップ名が現れたときに紐づける。
PyYAML が無い場合、DAG の解析は簡易パースになり、壊れた YAML を検出できないことがある。

| 分類 | 手がかり | 修正案 |
| --- | --- | --- |
| `env_missing` | `KeyError: 'X'`（`X` が `^[A-Z][A-Z0-9_]*$` に一致する場合のみ）、`environment variable X is not set`、`X: parameter not set` | `env` で参照するか dotenv に定義する。DAG に定義済みなら dotenv の定義と読み込みを確認する。プロファイルの `required_env` にも変数名を追加する。 |
| `command_not_found` | `command not found`、コマンドが見つかりません、終了コード 127 | コマンドのパスを実行環境に合わせ、インストール先を確認する。 |
| `path_not_found` | パスを伴う `No such file or directory`、`FileNotFoundError`、そのようなファイルやディレクトリはありません | 該当するパスの値をプロファイルで実行環境に合わせる。 |
| `permission_denied` | `Permission denied`、`Operation not permitted`、終了コード 126 | 実行権限、所有者、実行アカウントを確認する。 |
| `timeout` | `timed out`、`timeout`、`deadline exceeded` | ステップの `timeout_sec` を延長するか、処理を分割する。 |
| `retryable_transient` | 終了コード 3 | `retry_policy` の `exit_code: [3]` を確認する。DAG の変更は原則不要。 |
| `unknown` | どの条件にも該当しない | ログ全文と DAG を確認する。 |

複数の分類に該当する場合は表の順に出す。同じ分類と詳細の組み合わせは 1 件にまとめる。
終了コード 0 はログを分析できたことを示す。`unknown` だけの場合も 0 で、ファイルを読めない場合などは 2 を返す。

根拠と修正案を照合し、変更は人が承認してから行う。このスキルは DAG の自動修復・自動書き換え・自動再実行を行わない。
セルフヒーリングの自動修復は将来段階で扱う。
