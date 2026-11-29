# 毎朝の集計を定期実行にする

依頼例「毎朝 7 時に集計スクリプトを定期実行にしたい」

このスキルのディレクトリで実行する。

## DAG を生成する

```bash
python3 scripts/build_dag.py build --template scheduled-script \
  --profile profiles/example.profile.json --param 'description=毎朝の集計' \
  -o ./daily-report.yaml
```

生成された DAG の全文。

```yaml
# 定期実行するスクリプトのコマンドとパスをプロファイルで指定する。
description: "毎朝の集計"
schedule: "0 7 * * *"
type: graph
hist_retention_days: 14
dotenv:
  - "/home/you/.config/daily-report.env"
steps:
  - name: run-script
    working_dir: "/home/you/work"
    action: exec
    with:
      command: "python3"
      args:
        - "/home/you/work/daily-report.py"
    timeout_sec: 300
    retry_policy:
      limit: 3
      interval_sec: 60
      exit_code: [3]
```

## 実行環境を確認する

実環境では生成前に doctor を実行する。ここではダミーのパスを使い、
`GITLAB_TOKEN` が未設定の環境で検査したため、NG の項目が出る。

```bash
python3 scripts/build_dag.py doctor --profile profiles/example.profile.json \
  --template scheduled-script
```

```text
NG パス work_dir
NG パス script_path
NG パス dotenv
OK コマンド python
NG 環境変数 GITLAB_TOKEN
```

## 失敗ログを診断する

```bash
python3 scripts/diagnose.py examples/sample-failure.log --dag ./daily-report.yaml
```

```text
env_missing（GITLAB_TOKEN）［ステップ: run-script］
  根拠: [run-script] KeyError: 'GITLAB_TOKEN'
  修正案: DAG の env に環境変数への参照を追加するか、dotenv ファイルに定義する。プロファイルの required_env にも変数名を追加する。
command_not_found（python3）［ステップ: run-script］
  根拠: [run-script] python3: command not found
  修正案: command のパスをプロファイルで実行環境に合わせ、インストール先を確認する。
```
