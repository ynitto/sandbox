# sandbox のレビュー基準

このファイルは、日次コードレビュー、Cursor レビュー、software-factory のレビュー、手元レビューで使う sandbox 共通の基準です。このリポジトリ固有の確認事項と、指摘の重要度をそろえます。

## Important とする条件

- **ナレッジストアの同期コピーが正本と一致しない。** 正本は [`.github/lib/knowledge/knowledge_store.py`](.github/lib/knowledge/knowledge_store.py)。配布先は `.github/skills/` 配下の `ltm-use`、`wiki-use`、`obsidian-use`、`moltbook-use` 各スキルの `scripts/knowledge_store.py`。正本を修正したらルートで `python .github/lib/knowledge/sync_copies.py` を実行して4件を更新する。`--check` を付けると書き込まずにバイト単位で照合する。CI の `docs` ジョブも専用チェッカーで照合し、不一致・欠落・読み取り失敗で失敗する。[同期スクリプト](.github/lib/knowledge/sync_copies.py) · [CI 設定](.github/workflows/ci.yml) · [照合コード](tools/ci/check_knowledge_store_copies.py) · [PR #1145](https://github.com/ynitto/sandbox/pull/1145)
- **software-factory の送信経路に許可宣言の漏れや判定の迂回がある。** 運用設定 `tools/software-factory/factory.json` の `safe_outputs.enabled` が `true` の場合、GitLab の Issue・MR コメントと push は、送信直前に `allow` の `operation`（`comment_issue`、`comment_mr`、`push`）、`repository`、`target` と照合される。`target` は Issue・MR 番号または `factory/issue-<番号>` で、`*` は同じ操作・リポジトリ内の有効な対象に一致する。push では `origin` の実効 push URL が1件で、宣言の `push_url` と完全一致することも必要。空の `allow`、許可宣言の欠落、対象や push 先を確定できない場合は送信前に保留され、`poll` は `safe_output_pending` を記録して終了コード 5 を返す。設定の省略時と `enabled: false` では既存のコメントと push に許可リストを適用しない。[設定例](tools/software-factory/factory.example.json) · [判定コード](tools/software-factory/safe_outputs.py) · [呼び出し側](tools/software-factory/factory.py) · [PR #1137](https://github.com/ynitto/sandbox/pull/1137)
- **CHANGELOG フラグメントが欠落しているか、`CHANGELOG.md` を直接編集している。** 変更1件につき `changelog/unreleased/<対象>-<短いスラッグ>.md` を1件追加する。本文は `### 見出し` と変更内容の箇条書きで構成する。[フラグメントの書き方](changelog/unreleased/README.md) · [software-factory の実装タスク](tools/software-factory/tasks/implement.md)
- **ナレッジストアの変更で既存データや CLI 契約が壊れる。** 既存ノートの更新で本文指定を省略した場合は本文を保持する。フォルダストアの操作ログは、既存ファイルの末尾に改行がない場合も新しい記録を別の行に追記する。索引の再利用・再構築でも検索順位と結果を維持する。[バックエンド契約](.github/lib/knowledge/knowledge-backend-contract.md) · [Cursor レビュー修正 `2fdf1b63`](https://github.com/ynitto/sandbox/commit/2fdf1b6327e1d6457c2f6eef9ae2d0b7f43074ed) · [Cursor レビュー修正 `7175d8fe`](https://github.com/ynitto/sandbox/commit/7175d8fec9c9ecf5917c747637eb451b3810058a) · [PR #1145](https://github.com/ynitto/sandbox/pull/1145)
- **dagu-workflow-builder が正常な入力を誤判定するか、不正なテンプレートを見逃す。** たとえばパラメータ値のリテラル `{{...}}` は保持し、テンプレートの未解決プレースホルダや `@if` の未知パラメータは検証エラーにする。ステップの出力参照は未定義環境変数の警告から除く。診断が失敗原因を誤分類する場合も、利用者の対処が変わるため Important とする。[PR #1138](https://github.com/ynitto/sandbox/pull/1138) · [Cursor レビュー修正 `f5941923`](https://github.com/ynitto/sandbox/commit/f5941923a3585880590c3203c861d589c11084ac) · [Cursor レビュー修正 `09e8412a`](https://github.com/ynitto/sandbox/commit/09e8412acbdf9875d6801b925fefe89cae7ff8c7)

## Nit までとする条件

- **フラグメントの意味が伝わる範囲での文言の改善。** ファイル名と見出し・箇条書きの形式を満たし、変更内容が正しく伝わる場合、見出しや箇条書きの言い回しの提案は Nit までとする。[フラグメントの書き方](changelog/unreleased/README.md)

## 対象外

- **現行の safe_outputs ゲートの適用範囲外。** 進捗ラベル更新、ドラフト MR 作成、goalie のハブ通知、Copilot アプリが直接実行するコマンドは、`safe_outputs` の宣言漏れの判定対象外。実行ログや報告本文のコマンド文字列も照合対象外。[software-factory の適用範囲](tools/software-factory/README.md#safe-outputs-ゲート)
- **リリース時などの正式な CHANGELOG 集約。** `tools/changelog-collect` による集約は、通常の変更に対するフラグメント追加・本体直接編集の判定対象外。[集約手順](changelog/unreleased/README.md)
