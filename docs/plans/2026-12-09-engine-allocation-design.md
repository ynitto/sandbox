# Copilot / Kiro 使い分け設計

対象: パーソナルエージェント全体（ソフトウェアファクトリー含む）。
前提（2026-12-09 ユーザー情報）: Copilot app で使えるモデルは
GPT-6 Luna。Kiro CLI では Claude Opus 5.5 が使えるがクレジットに上限がある。

## 原則

量は Copilot/Luna、判断は Kiro/Opus。既定は Copilot とし、
Kiro は「判断の質が結果を左右し、入力を小さく絞れる工程」だけに使う。

## 工程ごとの配分

| 工程 | 実行先 | 理由 |
| --- | --- | --- |
| 定期実行・依頼取得 | Copilot | 毎分の定型処理 |
| 振り分け（明確な場合） | Copilot | ルールと索引で決まる |
| 振り分け（曖昧な場合） | Kiro | 誤配分の損失が大きい。候補一覧だけ渡す |
| 定型業務（ステートマシン実行） | Copilot | 手順が固定されている |
| ステートマシン作成・改善の設計 | Kiro | 手順の抽象化は判断そのもの |
| 返信案・資料の下書き | Copilot | 量が出る。最終判断は人 |
| 情報インテーク候補作成 | Copilot | バッチ処理。採否は proposals で人が判断 |
| Discovery 提案の評価 | Kiro | 候補の要約だけ渡す |
| 実装・修正（ファクトリー） | Copilot | 量が出る。CI が検証する |
| レビュー（ファクトリー） | Kiro | 差分だけ渡す。[重要] の見落としを減らす |
| 難しい調査・原因分析 | Kiro | 失敗時の損失が大きい |

## クレジット節約の規則（Kiro 向け）

- 入力は最小化する: レビューは差分のみ、評価は要約のみ、
  振り分けは候補一覧のみ。フォルダ全体を読ませない。
- 専門エージェント5役のレビューは1セッションでまとめて見る。
- パーソナルエージェントでは日次クレジット予算で制御し、不足時はその場で Copilot に切り替える。
  ファクトリーの工程別実行回数制限は別に扱う。
- 入力のハッシュで二重起動を防ぎ、完了済みの結果を再利用する。

## 設定の形

- ファクトリー: `factory.json` の工程ごとに実行先
  （`engines: {implement: "copilot", review: "kiro", fix: "copilot"}`）。

### パーソナルエージェントの実行先（実装済み）

ハブの `.copilot-jobs/targets.json` に設定する。既存の `default` は依頼の振り先名のまま使う。
次のキーを Goalie が読み込む。数値はクレジット単位の例であり、契約上の枠に合わせて設定する。

```json
{
  "default": "docs",
  "engine_switch": {
    "force_copilot": false,
    "kiro": {
      "daily_credit_limit": 100,
      "remaining_credit_threshold": 20,
      "max_credits_per_run": 10
    },
    "stage_engines": {
      "route_ambiguous": "kiro",
      "statemachine_design": "kiro",
      "proposal_evaluation": "kiro",
      "investigation": "kiro"
    }
  },
  "targets": {
    "docs": {
      "dir": "C:/work/docs",
      "mode": "result",
      "engine": "copilot",
      "stage_engines": {
        "investigation": "copilot"
      }
    }
  }
}
```

| 工程 ID | 対応する工程 | 推奨実行先 |
| --- | --- | --- |
| `intake` | 定期実行・依頼取得 | Copilot |
| `route_clear` | ルール・索引で確定する振り分け | Copilot |
| `route_ambiguous` | 曖昧な振り分け | Kiro。確認済みの候補一覧を渡す |
| `routine_execution` | 登録済みステートマシンの実行 | Copilot |
| `statemachine_design` | ステートマシンの作成・改善設計 | Kiro。手順・入力・完了条件・例外の要約を渡す |
| `reply_draft` | 返信案・資料の下書き | Copilot |
| `candidate_generation` | 情報インテーク候補作成 | Copilot |
| `proposal_evaluation` | Discovery 提案評価 | Kiro。候補要約を渡し、評価結果を既存の proposals の採否・承認に戻す |
| `investigation` | 難しい調査・原因分析 | Kiro。失敗ログの抜粋と判明事項を渡す |

工程ごとの実行先判定は既存の `goalie job` の振り分け処理に組み込む。独立したサブコマンドは設けない。
実行先は設定に従って Goalie が決める。工程は信頼された提出経路で `goalie job run --stage <工程 ID>` と指定する。
省略時は `--to auto` の振り分けを Copilot が行う。それ以外の依頼の既定工程は `routine_execution`。
Kiro に渡す判断工程は、入力を確認した提出者が `--stage-approved` を指定する。
振り分けが終わると、同じ job ID で `routine_execution` に進む。
最初に `force_copilot: true` を評価し、全工程を Copilot に固定する。
通常時は宛先の `stage_engines` → ハブの `engine_switch.stage_engines` →
宛先の `engine` → `copilot` の順で最初に指定された値を採用する。
宛先確定前の曖昧な振り分けではハブ設定と既定値を使う。
Kiro 対象は表の判断 4 工程に限定する。他の工程で Kiro が選択された場合は設定不正として Copilot で実行する。
設定がなければ全工程を Copilot で実行する。振り先の自動同期では工程別設定を保持する。

### zero-token ゲートと Kiro 予算

1. goalie はモデルを起動する前に、依頼形式、対象の許可、必要な承認、工程 ID、絞り込んだ入力の有無を決定的なルールで確認する。不正な依頼は拒否し、承認・入力待ちは保留する。Kiro への引き渡しは、ゲートを通過した判断工程に限る。
2. `job_id`、工程 ID、正規化した入力のハッシュを実行記録と照合する。処理中の同一入力の二重起動を防ぎ、完了済みなら保存した結果を再利用する。Copilot への切替が依頼に記録済みの場合はその判断を使う。切替の記録前に中断した場合、期限切れの予約や失敗済みの試行は、前回の計上額を保持したまま予算内で再試行できる。
3. ハブ全体で UTC 日付ごとに Kiro のクレジット使用量を台帳に合算する。判定は2つとも満たす場合だけ Kiro に回す: (a) `daily_credit_limit` から当日確定分と実行中の予約分を引いた値が `max_credits_per_run` の予約後も残る、(b) `/usage` の残量が `remaining_credit_threshold` を上回る。どちらか満たさない、または `/usage` を読めない場合は Copilot に自動切替する。
4. 予算確認と `max_credits_per_run` の予約を排他的に行う。終了時は `/usage` の差分など実測クレジットで予約を精算する。実測値を取れない実行は予約額を消費として計上する。予算設定や台帳を検証できない場合は Copilot に切り替える。使用量台帳はハブの `.copilot-jobs/` に永続化し、実行開始日の予約と精算を対応付ける。

### フォールバックと滞留

- Kiro は候補・評価・設計案などの判断結果を返す。外部書き込みや最終採否には既存の実行・承認経路を使う。
- Kiro の予算不足・起動失敗・タイムアウト・結果検証失敗では、Kiro から Copilot へ直接渡さず、同じ job ID と工程 ID の依頼を goalie の待ち行列に戻し、Copilot の定期実行が拾って引き継ぐ。試行結果を記録してから引き継ぎ、遅れて届いた Kiro の結果では確定済みの結果を上書きしない。
- 結果報告に工程 ID、選択した実行先、実際の実行先、切替理由、Kiro の使用量（判明分）を記す。手動固定も理由を記録する。既存の `results/<job_id>.md` と outbox の `report` に残し、Teams の復路でも読めるようにする。
- 承認・入力待ち、Copilot の未取得、セッションの無応答を区別する。既存キューと実行記録から、job ID、工程、状態、待ち開始時刻・経過時間、予定実行先、直近の切替・失敗理由を表示する。Copilot が拾わない依頼は待ち行列に残す。確定失敗は結果報告にも出す。
- ファクトリーのレビューで Kiro が失敗・上限到達した場合も Copilot で代替し、結果報告に残す。自動マージの条件に Kiro レビューを含めるかはファクトリー側で設定する。

## 未検証

Goalie の実行先切替、予算台帳、再キューはモックで検証済み。
実 Copilot app / Kiro CLI / Dagu での通し動作、実機の非対話 `/usage` 出力とクレジット計測は未検証。
起動コマンドの上書きや確認方法は [Goalie ガイド](../../tools/goalie/README.md#判断工程の実行先を切り替える) を参照。

## TAKT / Hermes の取り込み方

TAKT 本体は provider に Kiro と GitHub Copilot CLI を持つが、
Copilot app は対象外。Hermes は Kiro CLI を provider にできるプラグインがあるが、Hermes 自体が制約外のエージェントであり、トークン制限も Kiro 側のままなので社内では使えない。
どちらも導入せず、型だけを取り込む。

TAKT から:
- YAML ワークフロー（工程・遷移・人の介入点・出力契約の宣言）は
  既存の statemachine-use とファクトリーコントローラーで代替する。
- 工程ごとに persona / policy / knowledge / instruction を分けて
  プロンプトを合成する faceted prompting は、専門エージェント5役と
  工程別プロンプトに適用する。工程ごとに渡す文脈を絞ることが
  Kiro のトークン節約にも直結する。
- 遷移条件は自己申告でなく証拠（CI 結果、差分、テスト）で判定する。

Hermes から:
- memory と skill の自動生成は、ナレッジ系スキルへの記録と
  distill の昇格候補で代替する。自動で書き換えず、人の確認を通す。
- cron 定期実行は Dagu、依頼受付は Teams 経由の既存経路で代替する。
- LLM 起動前の zero-token ゲート（決定的な事前判定）と
  1実行あたりの予算上限・コスト記録を取り込む。
  特に Kiro は、ゲートを通った依頼だけに使う。

## 見送ったもの（2026-12-09 決定）

- ソフトウェアファクトリーの全面置き換えは見送り。既存を土台に、
  レビュー判定・自動/手動マージ設定・工程別上限・滞留表示だけを取り込む
  （PR #1197）。
- 専門エージェント5役の定期提案は見送り。Luna 主戦力では提案の質が
  下がったまま量だけ増えるため。やるなら日次で1役交代、Kiro レビュー付き。

## Kiro 残量の取得と Copilot への引き継ぎ（2026-12-10 確認）

- 残量はトークンではなくクレジット。Kiro CLI の `/usage` が残量と
  セッション使用量を表示し、非対話実行では内訳全体を印字する。
  Goalie は判断工程の実行前後に残量を読み、予算判定と精算に使う。
  公式の機械可読 API は確認できていないため、出力形式の変化に備え、
  読めない場合は Copilot に切り替える。
- Kiro から Copilot app への直接連携はない。Copilot app に起動 API が
  ないため、引き継ぎは goalie の受け箱経由: Kiro の失敗・上限到達を
  goalie が記録し、同じ依頼を待ち行列に戻して Copilot の定期実行が拾う。
  [パーソナルエージェントの構成図](../guides/personal-agent/personal-agent.png)の破線は、この受け箱経由の引き継ぎを表す。
- Kiro 自体の起動は headless mode（`kiro-cli chat --no-interactive`、
  保存済みログインまたは API キー）で可能。
