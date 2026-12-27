# goalie CLI ドメイン再編（2026-12-27 設計）

状態: 設計。実装は日塔さんの判断後。基盤は [ドメイン別CLI](2026-12-22-goalie-domain-cli.md)（実装済み）。

## 現状の評価

ドメイン別 CLI の骨格は既にある（`intake` / `proposal` / `request` / `goal` / `work` / `policy` / `system` / `vault` / `job` / `run` / `batch`）。残る食い違いは3つ。

1. **`intake` という名前**。取り込みは外の仕組みの仕事で、goalie は集約マークダウンを読むだけ。ドメイン名が旧設計のまま。
2. **ナレッジ整理にドメインが無い**。手で動かすときは `knowledge_curate.py` というモジュール名のスクリプトを直接呼ぶ。まとめ（knowledge_digest）も同じ。
3. **`derivatives` がトップレベル**。派生物の棚卸しは診断・保守の仕事で、`system` の下が自然。

## 提案

| 現在 | 提案 | 理由 |
|---|---|---|
| `goalie intake event/harvest/list/check` | `goalie posts event/harvest/list/check` | 扱う対象は集約マークダウンの投稿。コレクタ名 `posts` と揃う |
| `knowledge_curate.py run` 等 | `goalie knowledge curate` / `goalie knowledge digest` / `goalie knowledge audit` | ナレッジは独立したドメイン。段名（knowledge_curate 等）は内部のまま |
| `goalie derivatives run/status` | `goalie system derivatives run/status` | 診断・保守として system 配下 |
| その他 | 変更なし | proposal/request/goal/work/policy/vault/job/run/batch はドメイン概念で切れている |

- 旧サブコマンドの互換層は残さない。ウィザード・DAG例・ドキュメント・構成図・テストの全表面を追随させる。
- 設定キー `intake` ブロック（集約マークダウンの置き場所）と `intake.py` / `intake_mark.py` のファイル名は、今回の対象に含めるか判断が要る。含める場合は設定移行（ウィザード再実行＋旧設定点検）が要る。
- Luna 前提: サブコマンドの入力は小さな構造化入力・bounded choices のまま変えない。決定的な仕事は goalie 側、という境界も変えない。今回変えるのは名前と置き場所だけ。

## 影響範囲の見積もり

- `domain_cli.py` の振り分け表、help 文言
- ウィザードが生成する DAG・Copilot プロンプト・案内文
- README・運用ガイド・設計書・構成図3種
- テストの CLI 呼び出し
- 実環境ではウィザード再実行で DAG とプロンプトを更新する（手編集は .new 差分で確認）

小・中規模に収まる見込み。ただし設定キー `intake` の改名まで含めると移行の検証が増えるため、含めるかどうかを先に決めたい。
