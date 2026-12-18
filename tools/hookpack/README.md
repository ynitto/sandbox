# hookpack — 作法フック（ナレッジとステートマシン）

Copilot アプリのフォルダセッションが、決めてある作法（作業前にナレッジを検索する、作業後に記録するか「記録なし」と
報告する、指名されたステートマシンを終端まで回す）を実際に行ったかを、フックで確かめます。作法の中身（何を検索し、
どのマシンが合うか）は判断しません。確かめるのはコマンドを打った事実と、完了報告の形だけです。

設計: [フックでナレッジ系スキルとステートマシンを確実に使わせる設計](../../docs/plans/2026-12-10-hooks-knowledge-statemachine-design.md)。
いまは Phase 1（Copilot アプリ、開始時の注入・探索後のヒント・完了報告の確認、quiet が既定）です。

## 入れる

パーソナルエージェントの初期設定ウィザード（`tools/goalie/setup_wizard.py`）の「作法フック」で入ります。
ウィザードは次を行います。

- `<設定ルート>/tools/hookpack/` にフック本体と規則を置く
- 状態フォルダ（Linux は `~/.local/state/hookpack`、Windows は `%USERPROFILE%/AppData/Local/hookpack`）に
  `profile.json` を作る（quiet）
- ハブの受け箱の `targets.json` に `discipline.state_dir` を書く（goalie が job 印と結果の「作業の記録」に使う）
- 状態フォルダの `plugin-marketplace/` に Copilot アプリのプラグインを置く

プラグインは手で入れます。Copilot アプリの Customize → Plugins → 歯車 → マーケットプレイスの追加で
`<状態フォルダ>/plugin-marketplace` を足し、`hookpack-discipline` を入れます。

## 動き

| いつ | すること |
|---|---|
| セッションの開始 | 振られた依頼のフォルダなら、作法・使えるナレッジ系スキル・このフォルダのマシン・依頼の指名を 2KB 以内で渡す。依頼の外では、使えるナレッジ系スキルの 1 行だけ。何も無ければ何も出さない |
| ツールの後 | ナレッジの検索・記録、`next_state.py` の遷移と終端を台帳に残す。探索で見つからなかったときは active で N1 のヒントを返す |
| `goalie job finish` の前 | 台帳と報告を突き合わせる（下の表）。quiet では止めずに台帳へ残し、active では足りないものを返して止める（同じ規則は 3 回まで。4 回目は通して違反を残す） |
| いつでも | 台帳・job 印・規則のファイルへのツールでの書き込みを止める |

| 確認 | 内容 |
|---|---|
| E1 | ナレッジを検索した（または理由を残して省いた） |
| E2 | 報告に `ナレッジ:` の行があり、記録したと書いたなら記録のコマンドを打った（記録しなければ「記録なし」） |
| E3 | 依頼が指名したマシンを終端まで回した（途中でやめたなら `--status failed` と最後のステートを報告に書く） |
| E4 | 報告の `マシン:` の行が、回したマシンと合う |
| E5 | このフォルダにマシンが無く、マシンを使わなかったなら、報告に「作成候補」がある |

- N1 は、`which` などの単独の探索で見つからなかったときに、シェルごとの PATH、既知の配置場所、ナレッジ検索を確認するよう促します。同じ対象には 1 回、1 セッションに最大 3 回です。active のときだけヒントを返して台帳に残し、quiet では出しません。

goalie が 1 手ずつ渡す依頼（振り先の `targets.json` に `steps` がある）では、開始時の案内を「`job step` の出力に従う」の
1 行にし、完了時の確認（E1〜E5）をしません。手順は goalie が確かめます。

作法を省くときは、理由を 1 行で残します（理由は結果の「作業の記録」に載ります）。

```
python <設定ルート>/tools/hookpack/runtime/hook_dispatch.py ack knowledge-skip --reason "誤字の修正だけで、引くべき知見が無い"
```

種類は `knowledge-skip`（検索しない）・`sm-skip`（指名のマシンを使わない）・`sm-none`（作成候補を出さない）・
`record-none`（記録しない）です。理由は 10 字以上にします。

振った依頼の結果（`results/<id>.md`）の末尾には「作業の記録」が付きます。job 印があるのに台帳が無いときは
「作法の確認：フック未稼働」と書きます（プラグインが読まれていません）。完了は失敗させません。

## 止めるようにする

導入直後は quiet で、結果の「作業の記録」に確認の結果が残るだけです。1 週間ほど様子を見てから、
`<状態フォルダ>/profile.json` の `packs.discipline.mode` を `active` にします。

```json
{"packs": {"discipline": {"enabled": true, "mode": "active"}}, "env": {"agent_home": "C:/Users/you/.copilot"}}
```

`enabled` を `false` にするか `profile.json` を消すと、フックは何もしなくなります。

## 限界

- 検索した結果を作業に反映したか、ステートの作業がそのステートに収まったかは確かめません。
- 判定に失敗したら止めずに通します（goalie のフックとは逆）。ネットワークには出ず、LLM も呼びません。
- 実機では未検証です（Copilot アプリでの開始時の注入、goalie のフックと並べたときの止まり方、セッションの識別）。
  Kiro CLI には未対応です。
- ランタイムは未対応ですが、Kiro V3 の定義変換と対応状況は [Kiro V3 互換](docs/kiro-v3-compat.md) を参照してください。
- [Agent Plugins 1.1 向け定義変換アダプタ](docs/agent-plugins-compat.md) があります。ランタイム入出力は未対応で、実機未検証です。
  Claude Code は発表時点の対応クライアント一覧外です。

## テスト

```sh
python -m unittest discover -s tools/hookpack/test
```
