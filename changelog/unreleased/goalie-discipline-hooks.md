### hookpack / goalie: ナレッジとステートマシンの作法を確かめるフック（Phase 1）

- `tools/hookpack/` に作法フック（discipline パック）を追加。Copilot アプリの sessionStart で作法と使えるナレッジ系スキル・マシンを 2KB 以内で注入し、postToolUse で検索・記録・`next_state.py` の遷移を台帳に残し（スクリプトが実際に起きたコマンドだけを数え、`echo` の引数などに名前が出ただけのものは数えない）、`goalie job finish` / `done` の前に台帳と報告を突き合わせる（E1〜E5）。既定は quiet（止めずに記録）、active では足りないものを deny で返す（同じ規則は 3 回まで）。台帳・job 印・規則へのツールでの書き込みは常に止める。判定に失敗したら通す（fail-open）。
- goalie: `targets.json` に `discipline.state_dir` があるとき、`job dispatched` で振り先の job 印を状態フォルダに job ごとに置き（同じフォルダへの別の依頼の印を上書きしない）、`job finish`（と振ったまま期限切れの失敗）で台帳の要約を結果の末尾に「作業の記録」として写して印を消す。台帳が無ければ「作法の確認：フック未稼働」とだけ書く。`job run --machine` で依頼が使うマシンを指名できる（`--to auto` の振り分け後も引き継ぐ）。
- 初期設定ウィザードに「16. 作法フック」を追加。フック本体の配置、状態フォルダの `profile.json`（quiet）、`targets.json` の `discipline.state_dir`、Copilot アプリ用プラグインの生成と導入手順の案内を行う。疎通確認は 17 番になる。
