# goalie：ドメイン別 CLI と実行境界

## 目的

機能を足すたびにトップレベルのコマンドを増やさない。Obsidian の `agent/today.md` が利用者の入口であり、CLI は管理対象を操作するためのインターフェースとする。Dagu、Copilot の機械インターフェースは人向けの操作と区別する。

| 管理対象 | コマンド | 所有する責務 |
|---|---|---|
| 投稿・出来事 | `posts` | 集約マークダウン の検査・一覧・候補収集と印付け（`event`・`harvest`・`list`・`check`・`mark preview/run`）と出来事の計測（`stats`）。取得・集約は外部で行う |
| ナレッジ | `knowledge` | Wiki の整理と記憶からの切り出し（`curate`）、共有境界の監査と回答処理（`audit`）、話題ごとのまとめ（`digest`）、取り消し（`undo`）とセルフチェック（`selfcheck`）。自動反映・まとめて承認・個別確認 |
| 提案 | `proposal` | 候補を確認し、採否を決める。Today の元資料確認・候補生成もここ |
| 本人の依頼 | `request` | 承認済みの指示、実行待ち、取消、結果の確認。現在の CLI は調査・返信案の承認台帳を扱う |
| 目標 | `goal` | 目的と完了条件を持つ目標、ワークスペースの初期化・状態 |
| 継続業務 | `work` | きめ細かい受入条件、Issue、巡回、登録済みの返信パターン |
| 許可・作法 | `policy` | 実行許可・判断の検証・承認履歴・作法確認。業務パターン自体は保有しない |
| 実行試行 | `job` | Copilot・Luna・外のツールが受け箱とやり取りする機械用の入口（`next`・`step`・`report`・`start`・`run`）。本人の依頼とは別 |
| 設定・診断 | `system` | setup/doctor/e2e/drift/backup/restore/hooks 等と、派生物の出典 ID の棚卸し・撤回と進捗確認（`system derivatives run/status`）。受け箱の保守（`system jobs show/close/withdraw/notify-stuck/export`）、振り先（`system targets`）、自動実行のプロンプト（`system prompt`）もここ（[2026-12-31 の整理](2026-12-31-goalie-subcommand-tidy-design.md)） |
| 表示・同期 | `vault` | Obsidian の操作を受け付け、状態から画面を作る。独自の承認規則を持たない |
| 起動 | `run` / `batch` | 毎分の段と遅い段を呼び分ける機械入口。段の中の規則を持たない |

## ライフサイクル

```text
取り込んだ情報 → 提案 ──採択──→ 依頼 → 実行試行（0..複数）
                    │               │       ↓
                    │               └────── 結果の確認
                    └── 別種の採択効果 → 目標・継続業務・パターン登録
```

- 採択・登録・実行完了・本人による確認は別。提案の採択は外部送信を意味しない。
- 調査・返信案の採択は候補ID・版・種類で一意の承認済み依頼を登録する。再採択で同一の依頼を重複登録しない。CLI では `request_id`、既存 SQLite では従来の `job_id` 列を使用する。Copilot 受け箱の試行IDとは異なる。
- Discovery とパターンは従来の承認・登録処理を使う。種別に応じて採択効果が異なるので、単一の実行ステータスや無条件な自動承認に統合しない。
- `proposal --kind today|discovery|pattern` または型付き参照で保存先を選ぶ。Today の版などの確認条件と各保存先の許可範囲は変更しない。異なる保存先へのフォールバックは禁止する。
- 取消済み・失効した依頼の結果を表示しない。元資料の確認は `proposal check-source`、承認済み依頼の取消は `request cancel`、結果確認は `request done`。送信・コミットは本人のみ。

## 定期実行

`agent-cycle` は変更受付の後に `goalie run` を毎分呼ぶ。
`run` は `vault import` → `system derivatives run --if-due`（棚卸しの続き）→ `proposal import-decisions/export` → `work cycle` → 受け箱の保守（`system targets sync`・`system jobs export`・`system jobs notify-stuck`）→ `vault export` → `vault today-sync`（有効時）を順に呼ぶ。`vault today-sync` は一度の排他内でノート操作を読み、候補・依頼サービスと受け箱を処理してから表示を書き戻す。候補を新しく作らせる頻度は既定15分、受付と結果反映は毎分。確認期限は緩めない。

`agent-batch` は毎分 `goalie batch` を呼ぶ。印付け（`marking`）、振り分けとまとめ（`event_triage` 段。まとめは `knowledge digest`）、ナレッジ整理（`knowledge_curate` 段＝`knowledge curate`、未処理＋再訪待ちに応じて 15 分〜1 日）、共有境界の監査と回答処理（`knowledge_curate_audit` 段＝`knowledge audit`、15 分固定。整理を無効にしても撤回・監査は続く）、棚卸し開始（`derivatives` 段＝`system derivatives run`、既定 04:30）、候補収集（`harvest` 段＝`posts harvest`、既定は 6・13・20 時）のうち番が来た段を1件動かす。段名と `schedule` のキーは内部名のまま。

## Copilot の実行境界

定期実行は受け箱の取得、振り先の選択、別セッションへの引き渡しだけを行う。宛先未指定ならハブ自身を作業先とする。ハブに対する依頼を含め、作業は別のセッションで実行して `job finish` で報告する。ハブの作業セッションは `job start` で有効な実行試行に明示的に結び付ける。定期実行セッションと同じフォルダであることだけを理由に作法の証拠を紐付けない。必須ツールの依頼ではセッション ID と開始の証拠を確認できなければ処理を進めない。同一フォルダへの振り先は同時に一つとし、別の振り先は並行できる。定期実行は作業完了を待たず、ナレッジやステートマシンのスキルは作業先で使う。既存の承認・結果・期限・取消の制約は維持する。

Copilot のフック入口は `goalie policy hook` にまとめる。開始時、ツール実行前、実行後のイベントを受け、権限の判定と作法の観測を別の処理として扱う。権限を判定できないときは拒否し、作法確認の障害が権限を許可する理由にならないようにする。goalie の配布物に作法の規則と実装を含め、ウィザードで一つの設定を生成する。作法台帳の保存先は利用者別に管理し、既存の保存先は勝手に移動しない。

## インターフェース更新

旧トップレベル CLI を通常の公開入口として維持しない。ウィザードを再実行し、新しいモジュール、生成する DAG、実行用プロンプトを確認して切り替える。手編集した設定は既存の保持・差分提示の仕組みを使う。旧 DAG を個別に使う場合はリポジトリの新しい例を参照する。フックを設置している環境はウィザードが示す統合設定に切り替え、旧フックを重複登録しない。データや承認台帳の移行・再生成は不要。

2026-12-27 の再編（[CLI ドメイン再編](2026-12-27-goalie-cli-domain-reorg-design.md)）で `intake` は `posts`、`derivatives` は `system derivatives` に移し、`knowledge` を新設した。旧サブコマンドの互換層は無い。設定 `goalie.json` の `intake` ブロックは `posts` に、印の台帳 `intake-marks.json` は `posts-marks.json` に改名し、ウィザードの再実行で移す（混在時は共有を広げない側に寄せる）。

現在の CLI 整理は既存の各ドメインの状態サービスを再利用する。永続化形式を一挙に合体させるのではなく、今後共通化する機能は同じ承認・登録の境界へ追加する。提案の採択効果を追加する場合も事前に対象ID・版・効果を確定し、反映状態を照合して重複処理を防ぐ。

実際の操作例は [goalie README](../../tools/goalie/README.md)、設定と図は [パーソナルエージェント手順書](../guides/personal-agent/README.md) を参照。
