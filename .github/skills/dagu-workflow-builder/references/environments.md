# 環境に合わせて DAG を作る

プロファイルは実行環境ごとに利用者が用意する JSON ファイル。
[サンプルプロファイル](../profiles/example.profile.json) のパスはダミーなので、手元でコピーを作って差し替える。

| 項目 | 内容 |
| --- | --- |
| `values` | テンプレートのパラメータ名と値。値は文字列または整数。 |
| `paths` | `values` のうち、実行環境に実在する必要があるパスのキー。 |
| `commands` | `values` のうち、PATH で解決できるか、実在するファイルを指す必要があるコマンドのキー。 |
| `required_env` | OS 環境に設定しておく変数名。変数の値は記載しない。 |

`--param 名前=値`、プロファイルの `values`、テンプレートの既定値の順に値を選ぶ。
空文字列は未設定として扱い、次の優先順位の値を使う。
必須パラメータが空なら生成は止まる。任意の `work_dir`、`dotenv`、`script_args` は空なら該当行が落ちる。
`script_args` は空白を含めて 1 個の引数として渡す。

1. `$BUILD list` でテンプレートと必須パラメータを確認する。
2. 実行環境で `$BUILD doctor --profile ./環境.profile.json --template scheduled-script` を実行する。
   `paths`、`commands`、`required_env` とテンプレートの `env` に指定された変数の有無が OK / NG で出る。
   テンプレートだけを指定すると、その `env` だけを検査する。プロファイルとテンプレートを両方省略すると、指定を促すメッセージを出して終了コード 2 を返す。
   doctor は実行時の OS 環境を検査するので、dotenv 経由の変数は実行環境に読み込んでから確認する。変数の値は表示されない。
3. `$BUILD build --template scheduled-script --profile ./環境.profile.json -o ./daily-report.yaml` で生成する。
   必須の値がプロファイルに無ければ `--param` で渡す。生成時に DAG を検査し、エラーがあれば書き出さない。
4. 生成済みの DAG は `$BUILD validate ./daily-report.yaml` で再検査できる。未定義の環境変数参照は警告として出る。
   PyYAML が無い環境では、構文検査の代わりにブロック形式を簡易検査する。

別の環境へ移すときは、その環境のプロファイルを用意して同じテンプレートから作り直す。
認証情報は環境変数または dotenv 経由で渡す。DAG 本体やプロファイルに値を直書きせず、dotenv のパスと変数名だけを指定する。
