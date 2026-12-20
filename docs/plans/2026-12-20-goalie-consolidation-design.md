# goalie の呼び出しとファイルの置き場所をまとめる設計

- 状態: 設計（未実装）
- 図: [統合後の構成図](2026-12-20-goalie-consolidation/personal-agent-target.png)・[統合後の Obsidian 配線図](2026-12-20-goalie-consolidation/obsidian-wiring-target.png)（生成は同じフォルダの `*-target-diagram.py`）
- 現状の図: [構成図](../guides/personal-agent/personal-agent.png)・[Obsidian 配線図](../guides/personal-agent/obsidian-wiring.png)・[時系列図](../guides/personal-agent/obsidian-swimlane.png)。実装の PR でこの設計の図に置き換える。

## 1. 問題

構成図が読みにくいのは、同じ「毎分の同期」が 7 つの呼び出しに分かれ、置き場所が 3 系統に散らばっているため。

| 種類 | いま |
| --- | --- |
| 毎分の DAG（agent-cycle） | change-watch の受付 5 段 ＋ goalie を 7 回: `job route-sync`・`job export-results`・`job detect-stuck`・`obsidian`・`proposals export`・`proposals import-decisions`・`cycle` |
| 取り込みの DAG | `intake-adapters`（5 分）・`intake-mark`（15 分）・`intake-archive`（30 分）の 3 本。それぞれ別のスクリプト（`intake_adapters.py`・`intake_mark.py`・`intake_archive.py`）を直接呼び、設定を引数で持つ |
| Vault | `<Vault>/inbox/`（取り込みのルート）と `<Vault>/agent/`（feed・ideas・requests・threads）が別 |
| ハブ | `.goalie/` 直下に設定・台帳・受け口・ログが 20 以上平置き（`obsidian.json`・`intake.json`・`feed-events.json`・`teams-adapter.json`・`mail-adapter.json`・`knowledge-archive.json`・`vault-decisions/`・`feed-inbox/`・`hook.jsonl` など） |
| 設定 | `obsidian.json`・`intake.json`・各 DAG の引数（呼び名・許可チャンネル・生データの場所） |

## 2. 方針

1. **毎分の処理は `goalie tick` 1 つにする。** 中の順序と、段ごとに失敗を分ける作りはいまと同じ。
2. **取り込みは `goalie intake` 1 つにする。** アダプタで変換 → 原文の保管。印付けはフィードを切ったときだけ動く（フィード方式では harvest が印を見ないため）。
3. **DAG には設定を書かない。** 引数は `--dir <ハブ>` だけ。設定はハブの `config/goalie.json` 1 か所。
4. **置き場所は書き手で分ける。** Vault で人が見るものは `agent/` だけ。ハブは `config/`・`ledger/`・`queue/`・`log/` の 4 つ。
5. **外との約束は変えない。** `.copilot-jobs/`、同期フォルダ（inbox・outbox・proposal-inbox）、Teams・メールの生データ、`llm-wiki/` はそのまま。

## 3. 統合後のコマンドと DAG

| 統合後 | 中でやること | 置き換えるもの |
| --- | --- | --- |
| `goalie tick --dir <ハブ>`（agent-cycle から毎分） | ① 採否の取り込み → ② Vault 同期・出来事をフィードへ → ③ 承認済みの登録・巡回 → ④ 提案の書き出し → ⑤ 振り先の更新・結果の回収・滞留の点検 | `obsidian`・`proposals export`・`proposals import-decisions`・`cycle`・`job route-sync`・`job export-results`・`job detect-stuck` の 7 つの DAG ステップ |
| `goalie intake --dir <ハブ>`（goalie-intake DAG、5 分） | アダプタ（Teams・メール）→ 原文の保管 → 印付け（フィードを切ったときだけ。受け箱に置くだけで待たない） | `intake-adapters`・`intake-archive`・`intake-mark` の 3 本の DAG |
| `goalie harvest`（毎朝） | いまと同じ | — |

- DAG は agent-cycle・goalie-intake・harvest の 3 本（いまは 5 本）。間隔は Dagu に任せ、goalie に予定管理は作らない。
- tick の各段は 1 行ずつ結果を出し、どれかが失敗しても後ろの段は動かす（いまの DAG ステップの `continue_on` と同じ）。終了コードは失敗した段があれば 1。Dagu の画面では段ごとの成否をログで見る。
- 旧サブコマンド（`goalie obsidian`・`proposals export` など）は手で動かす用に残す。中身は tick の段と同じ関数。
- 高速レーン（Kiro CLI）は tick の ② から呼ぶ。いまと同じ。

## 4. 統合後の置き場所

### 4.1 Vault

```text
<Vault>/
  agent/               goalie が使う場所はここだけ
    今日.md  *.base
    feed/ ideas/ requests/ threads/ templates/
    inbox/             取り込んだ項目（旧 <Vault>/inbox。goalie intake が書き、tick が読む）
  llm-wiki/            知識。原文の写しは llm-wiki/sources/（変えない）
```

Discovery の `vault` コレクタはもともと `agent/` を読まないので、inbox を二重に拾うことはない（inbox は `info_intake` コレクタが読む）。

### 4.2 ハブ

```text
<ハブ>/
  .goalie/
    config/   人とウィザードが書く。goalie は読むだけ
              goalie.json（Obsidian・取り込み・フィード・アダプタ・原文保管の設定をまとめる）
              policy.json・workspace.json・setup-state.json
    ledger/   goalie だけが書く。再開に要る状態
              state・仕事・採否台帳・提案キュー・フィード・既読・再発の事実
              取り込み・印付け・写しの位置（teams-adapter と mail-adapter は adapters.json に）
    queue/    外から入る受け口。処理したら消す
              vault-decisions/・feed-inbox/
    log/      診断用。消しても動く
              実行の履歴・フック・ツール指示・状態の変更履歴
  .copilot-jobs/   変えない（Copilot との約束）
```

- 台帳は 1 枚にまとめない。いまのファイルの分け方（書き手ごと）はそのまま、フォルダだけ分ける。
- 同じ台帳を 2 つの処理が書く場合は、いまのロックを使う（新しい書き手は増やさない）。

### 4.3 設定

`obsidian.json` と `intake.json`、DAG の引数（呼び名・許可チャンネル・生データの場所・Wiki）を `config/goalie.json` 1 つにまとめる。ウィザードはこのファイルと 3 本の DAG だけを書く。DAG の中身はハブの場所しか持たないので、設定を変えても DAG を作り直さなくてよい。

## 5. 移行

自動では動かさない。段階を分ける。

| 段階 | PR | 変えること | 合格条件 |
| --- | --- | --- | --- |
| 1 | `goalie tick` を足す | パスは変えない。agent-cycle の 7 ステップを tick 1 つに | tick と旧 7 ステップで、同じ入力から同じノート・台帳になる |
| 2 | `goalie intake` と `config/goalie.json` | 取り込み DAG を 1 本に。設定を 1 ファイルに | 旧 DAG と同じ項目・写しができる。同じ入力を再取り込みしても増えない |
| 3 | 置き場所の移行 | `.goalie/` の 4 分割、`agent/inbox/` | 旧 Obsidian リンクが開く・保留中の依頼と既読が引き継がれる・ダミー依頼が往復する |

段階 3 の手順:

1. ウィザードの開始メニューに「移行」を足す（CLI のオプションは作らない）。まず移す前と後の一覧を見せる。
2. 人が「移す」を選んだら、旧 DAG を止め、設定一式を zip に控え、ファイルを移す。旧パスへの二重書きはしない。
3. ダミー依頼を 1 件往復させてから、新しい DAG だけを有効にする。
4. inbox を移すときは、出来事ノートの埋め込み（`![[...]]`）を新しいパスに書き換える。

段階 3 の inbox の移動は、段階 1・2 の後で実機の様子を見て決める（くもじろうの意見: 取り込みパスは当面維持が安全）。

## 6. ウィザードへの影響

- 質問は増やさない。DAG の生成が 5 本 → 3 本になり、引数の代わりに `config/goalie.json` を書く。
- 手を加えていない旧 DAG（intake-adapters・intake-mark・intake-archive）は、intake-teams.yaml と同じやり方で消す。
- 情報インテークのルートの既定は、段階 3 から `<Vault>/agent/inbox`。
- 開始メニューに「移行」を足す（段階 3）。
- ウィザードの簡素化を進めている別の作業とぶつからないよう、ウィザードの変更は段階 2 から入れる。

## 7. 構成図への影響

- 構成図: `goalie obsidian`・`goalie cycle`・`goalie proposals` の 3 箱と Dagu からの 4 本の線が `goalie tick` 1 本になる。候補作成バッチ・原文の保管の 2 箱が `goalie intake` 1 つになる。
- Obsidian 配線図: Dagu からの線が 5 本 → 2 本。ハブの台帳を `.goalie/` の 4 箱で示す。
- 時系列図: 列「goalie obsidian・proposals・job・cycle」が「goalie tick」になる。実装の PR で直す。

## 8. 相談した内容

- くもじろう（#agent-talk）: tick を先にし、Copilot 待ちとパス移行は分ける。遅い作業が受付・結果返却を止めないこと。台帳は巨大 JSON 1 枚にしない。初回起動での自動移動は避け、dry-run → 停止 → 控え → 移行 → ダミー往復 → 再開。合格条件は旧リンク・保留中の依頼と既読の引き継ぎ・再取り込みで増えないこと。
- もふお: 返事待ち。
