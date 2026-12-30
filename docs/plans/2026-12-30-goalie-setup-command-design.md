# goalie: 初期設定ウィザードを install.py と `system setup` に分ける

状態: 承認済み（2026-12-30）。PR 1 → PR 2 の順に進める。

## 目的

- 設定保守のうち初期設定だけが goalie の外（`setup_wizard.py`）にあり、doctor・drift の対処欄が別スクリプトを案内している。
- 配置した goalie にはスキル・change-watch のコピー元がなく、ウィザードを起動しても最後まで進めない。
- 「ファイルを入れる・更新する」と「設定する」を分け、それぞれを必要なものがそろう場所で動かす。

## 役割

| 入口 | 動かす場所 | 役割 |
|---|---|---|
| `python tools/goalie/install.py` | clone | goalie・change-watch・プラグイン・スキルを入れる、更新する |
| `goalie system setup` | 配置済み | 設定、検査の承認・登録、移行。人が端末で使う |
| `goalie system doctor` / `drift` | 配置済み | 調べるだけ。直す操作は持たない |

対処の案内は「ファイルがない・古い」を install.py、「設定がおかしい」を `system setup` に向ける。

## 決めたこと

1. `system setup` は引数を取らず、端末を必須にする。非対話の再生成は内部処理とし、公開オプションにしない。
2. エージェントのツールからは `setup_wizard.py`・`goalie system setup`・goalie の `install.py` を実行させない。他のツールの `install.py` は止めない。
3. DAG の雛形（`dags/`）も配置する。無いと配置済みの goalie で `system drift` と設定の生成が失敗する（これまでは clone から実行するよう案内して避けていた）。
4. 自動更新の更新元は、`system setup` の確認画面で人が確定したときだけ記録する。
5. `setup_wizard.py` は、配置済みの旧 `auto_update.py` が clone に存在することを確かめるため、1 版だけ案内として残す。`system_setup.py` も PR 1 の版が同じ確認に使う。
6. スキルのファイルは install.py、Vault に依存する `skill-registry.json` は `system setup` が扱う。`skill-selector` は常に入れる。
7. 自動更新は「pull → clone の install.py → 配置済み goalie で設定を再生成」。install.py の手動実行も最後に同じ再生成を呼び、初回は端末なら `system setup` を開く。

## 検討した案

- **install.py と `system setup` に分ける（採用）**: コピー元が要る処理を clone に集められる。入口は 2 つになるが、初回は続けて開く。
- **ウィザード全体を `system setup` にする**: 入口は 1 つだが、配置した側から更新できない問題が残る。
- **ウィザードを残し goalie から呼ぶだけにする**: 変更は小さいが、責務が混ざったままになる。

## PR 1: `system setup`

処理を `system_setup.py` に移し、`setup_wizard.py` は同じ処理を呼ぶ薄い入口にする。clone から起動すれば、これまでどおりファイルの配置も行う。

配置した側（change-watch とスキルのインストーラーのどちらのコピー元も無い場所）では、ファイルの導入・更新だけを飛ばす。設定は最後まで進め、飛ばしたことをレポートに 1 行残す。導入済みのものが無ければ、clone から実行するよう案内する。

- [x] `test_domain_cli.py`: `system setup` が振り分けられ、引数・`--dir` 付きは終了コード 2、端末なしも 2。
- [x] `test_unified_hooks.py`: `goalie.py system setup` を `cd` 後・引用符・`-m`・`-c`・`bash -c` でも止める。`system doctor` と、引数に「system setup」という文が出るだけのものは止めない。
- [x] `test_setup_wizard.py`: `dags/` を配置・更新する。配置した側から設定が完了し、スキルを書き換えず、更新元の記録を保つ。未導入なら clone からの実行を案内する。
- [x] 配置した構成で `system drift` が雛形を読める。
- [x] 画面・エラー・doctor の案内、README、運用ガイドを新しいコマンドに揃える。
- [x] goalie の全テストと利用者文書の検査を通す。

## PR 2: install.py

- [x] goalie・`dags/`・`setup_assets/`・change-watch・プラグイン・スキルの配置を install.py に移す。既存の change-watch とプラグインも更新する。
- [x] 自動更新を 7 の順に切り替える。旧版の `auto_update.py` から最初の 1 回が通ることをテストする。
- [x] `setup_wizard.py` を案内だけにする（#1523 のマージ後に削除した。配置先に残ったものは旧モジュールとして点検・削除できる）。
- [x] 実行禁止と案内を install.py に広げる。

install.py もオプションなし・端末必須にし、画面は `system setup` の確認画面の形を借りる。clone か基準フォルダが前回と違うときは再生成せず、`system setup` を開いて人が確かめる。
change-watch は別名で組み立て、中身が違うときだけ置き換える（毎分の処理に作りかけを読ませず、更新のたびに日時だけ変えない）。
