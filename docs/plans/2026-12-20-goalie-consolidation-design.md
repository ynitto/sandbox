# goalie の呼び出しとファイルの置き場所をまとめる設計

- 状態: 設計（未実装）。2026-12-20 nitto の指摘で harvest も統合し、Dagu を agent-cycle 1 本にした
- 図: [統合後の構成図](2026-12-20-goalie-consolidation/personal-agent-target.png)・[統合後の Obsidian 配線図](2026-12-20-goalie-consolidation/obsidian-wiring-target.png)（生成は同じフォルダの `*-target-diagram.py`）
- 現状の図: [構成図](../guides/personal-agent/personal-agent.png)・[Obsidian 配線図](../guides/personal-agent/obsidian-wiring.png)・[時系列図](../guides/personal-agent/obsidian-swimlane.png)。実装の PR でこの設計の図に置き換える。

## 1. 問題

構成図が読みにくいのは、同じ「毎分の同期」が 7 つの呼び出しに分かれ、置き場所が 3 系統に散らばっているため。

| 種類 | いま |
| --- | --- |
| 毎分の DAG（agent-cycle） | change-watch の受付 5 段 ＋ goalie を 7 回: `job route-sync`・`job export-results`・`job detect-stuck`・`obsidian`・`proposals export`・`proposals import-decisions`・`cycle` |
| 取り込みの DAG | `intake-adapters`（5 分）・`intake-mark`（15 分）・`intake-archive`（30 分）の 3 本。それぞれ別のスクリプト（`intake_adapters.py`・`intake_mark.py`・`intake_archive.py`）を直接呼び、設定を引数で持つ |
| harvest の DAG | `goalie-harvest`（毎朝 8 時）。目標ごとに 1 本置く |
| Vault | `<Vault>/inbox/`（取り込みのルート）と `<Vault>/agent/`（feed・ideas・requests・threads）が別 |
| ハブ | `.goalie/` 直下に設定・台帳・受け口・ログが 20 以上平置き（`obsidian.json`・`intake.json`・`feed-events.json`・`teams-adapter.json`・`mail-adapter.json`・`knowledge-archive.json`・`vault-decisions/`・`feed-inbox/`・`hook.jsonl` など） |
| 設定 | `obsidian.json`・`intake.json`・各 DAG の引数（呼び名・許可チャンネル・生データの場所） |

## 2. 方針

1. **Dagu は agent-cycle 1 本だけ。** 毎分の心拍として受付（change-watch）と `goalie tick` を呼ぶ。取り込みも harvest もここから起動する。
2. **毎分の処理は `goalie tick` 1 つにする。** 中の順序と、段ごとに失敗を分ける作りはいまと同じ。
3. **いつ何を動かすかは goalie が決める。** 取り込み・harvest のような遅い段は、tick が「番が来た」と判断したら待ち行列に入れ、`goalie worker` が順に動かす。間隔や時刻は cron に固定せず、将来は判断の仕方だけ差し替えて動的にする。
4. **DAG には設定を書かない。** 引数は `--dir <ハブ>` だけ。設定はハブの `config/goalie.json` 1 か所。
5. **置き場所は書き手で分ける。** Vault で人が見るものは `agent/` だけ。ハブは `config/`・`ledger/`・`queue/`・`log/` の 4 つ。
6. **外との約束は変えない。** `.copilot-jobs/`、同期フォルダ（inbox・outbox・proposal-inbox）、Teams・メールの生データ、`llm-wiki/` はそのまま。

## 3. 統合後のコマンドと DAG

| 統合後 | 中でやること | 置き換えるもの |
| --- | --- | --- |
| Dagu `agent-cycle`（唯一の DAG。毎分） | 受付（change-watch。時間上限つき、失敗しても tick は動かす）→ `goalie tick --dir <ハブ>` | いまの agent-cycle・intake-adapters・intake-mark・intake-archive・goalie-harvest の 5 本 |
| `goalie tick` | ① 採否の取り込み → ② Vault 同期・出来事をフィードへ → ③ 承認済みの登録・巡回 → ④ 提案の書き出し → ⑤ 振り先の更新・結果の回収・滞留の点検 → ⑥ 番が来た遅い段を待ち行列へ入れ、worker がいなければ起動 | `obsidian`・`proposals export`・`proposals import-decisions`・`cycle`・`job route-sync`・`job export-results`・`job detect-stuck` の 7 つの DAG ステップ |
| `goalie worker` | 待ち行列（`queue/runs/`）の段を 1 つずつ動かし、終わったら止まる | — |
| 段 `intake` | アダプタ（Teams・メール）→ 原文の保管 → 印付け（フィードを切ったときだけ。受け箱に置くだけで待たない） | intake-adapters・intake-archive・intake-mark |
| 段 `harvest` | workspace に登録された目標を順に。目標ごとに終わったことを記録する | 目標ごとの goalie-harvest |

### 3.1 遅い段を切り離す理由

Dagu は 1 回分の DAG が全部終わるまでその回を終えない。遅い段を agent-cycle の並列ステップにすると、長引いたときに毎分の受付と結果の返却が遅れる。そこで tick は実行予定を待ち行列に書いてすぐ戻り、別プロセスの worker が拾う（くもじろうの意見）。

- worker は段ごとのロックで同じ段を重ねて走らせない。起動しただけでは成功扱いにしない。
- PC の再起動などで worker が消えても、次の tick が待ち行列と記録を照合して、必要なら worker を起動し直す。
- Dagu のログには tick が「投入」「完了」「滞留」だけを 1 行ずつ出す。待ち行列と次回の予定は `goalie status` で見る。

### 3.2 番の決め方（いまは固定、将来は動的）

- 規則は `config/goalie.json` の `schedule` に書く。当面は固定の規則（取り込みは 5 分ごと、harvest は毎朝 8 時）。ウィザードが質問で書く。
- 判断は 1 つの関数に閉じ込め、将来はこれだけを差し替える（例: 新着が多いときは取り込みを詰める）。
- 動的にしても、最短・最長の間隔と同時に動かす段の上限は固定の規則で守る。取り込みを詰め続けて harvest やほかの目標が後回しになるのを防ぐ。

### 3.3 記録（`ledger/schedule.json`）

段ごと（harvest は目標ごと）に次を持つ。

| 項目 | 中身 |
| --- | --- |
| 予定枠・実行 ID | どの回の実行か |
| 状態 | 待ち・実行中・成功・失敗・結果不明 |
| 時刻 | 開始・終了・最後に成功した時刻 |
| 次回 | 次の予定と、そう決めた理由 |
| 失敗 | 連続失敗の回数と最後の理由 |

### 3.4 重なったとき・逃したとき

- 番が来たのに前の回がまだ走っていれば、積み上げない。取り込みは終わったあとに必要なら 1 回だけ回し、前回の処理位置から差分を拾う。
- PC が寝ていて朝の harvest を逃したら、当日のうち設定した猶予の間なら復帰後に 1 回だけ回す。前の日の分は回さず、飛ばした理由を残す。
- 長く終わらない回は「結果不明」として照合する。時間切れだけで入れ直さない。
- harvest は目標ごとに終わったことを残し、途中で止まっても終わった目標はやり直さない。

### 3.5 そのほか

- 旧サブコマンド（`goalie obsidian`・`proposals export`・`harvest` など）は手で動かす用に残す。中身は tick や worker の段と同じ関数。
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
              予定と実行の記録（schedule.json）
    queue/    外から入る受け口。処理したら消す
              vault-decisions/・feed-inbox/・runs/（遅い段の待ち行列）
    log/      診断用。消しても動く
              実行の履歴・フック・ツール指示・状態の変更履歴
  .copilot-jobs/   変えない（Copilot との約束）
```

- 台帳は 1 枚にまとめない。いまのファイルの分け方（書き手ごと）はそのまま、フォルダだけ分ける。
- 同じ台帳を 2 つの処理が書く場合は、いまのロックを使う（新しい書き手は増やさない）。

### 4.3 設定

`obsidian.json` と `intake.json`、DAG の引数（呼び名・許可チャンネル・生データの場所・Wiki・harvest の時刻）を `config/goalie.json` 1 つにまとめる。起動の規則（`schedule`）もここに書く。ウィザードはこのファイルと agent-cycle だけを書く。DAG の中身はハブの場所しか持たないので、設定を変えても DAG を作り直さなくてよい。

## 5. 移行

自動では動かさない。段階を分ける。

| 段階 | PR | 変えること | 合格条件 |
| --- | --- | --- | --- |
| 1 | `goalie tick` を足す | パスは変えない。agent-cycle の 7 ステップを tick 1 つに | tick と旧 7 ステップで、同じ入力から同じノート・台帳になる |
| 2 | worker・番の判断・`config/goalie.json` | 取り込み 3 本と harvest を agent-cycle から起動する形に。設定を 1 ファイルに | 旧 DAG と同じ項目・写し・候補ができる。同じ入力を再取り込みしても増えない。worker を止めても次の tick で再開する。朝を逃したら当日 1 回だけ回る |
| 3 | 置き場所の移行 | `.goalie/` の 4 分割、`agent/inbox/` | 旧 Obsidian リンクが開く・保留中の依頼と既読が引き継がれる・ダミー依頼が往復する |

段階 3 の手順:

1. ウィザードの開始メニューに「移行」を足す（CLI のオプションは作らない）。まず移す前と後の一覧を見せる。
2. 人が「移す」を選んだら、旧 DAG を止め、設定一式を zip に控え、ファイルを移す。旧パスへの二重書きはしない。
3. ダミー依頼を 1 件往復させてから、新しい DAG だけを有効にする。
4. inbox を移すときは、出来事ノートの埋め込み（`![[...]]`）を新しいパスに書き換える。

段階 3 の inbox の移動は、段階 1・2 の後で実機の様子を見て決める（くもじろうの意見: 取り込みパスは当面維持が安全）。

## 6. ウィザードへの影響

- 質問は増やさない（harvest の時刻は既存の設定から移す）。DAG の生成が 5 本 → agent-cycle 1 本になり、引数の代わりに `config/goalie.json` を書く。
- 手を加えていない旧 DAG（intake-adapters・intake-mark・intake-archive・goalie-harvest）は、intake-teams.yaml と同じやり方で消す。
- 情報インテークのルートの既定は、段階 3 から `<Vault>/agent/inbox`。
- 開始メニューに「移行」を足す（段階 3）。
- ウィザードの簡素化を進めている別の作業とぶつからないよう、ウィザードの変更は段階 2 から入れる。

## 7. 構成図への影響

- 構成図: `goalie obsidian`・`goalie cycle`・`goalie proposals` の 3 箱と Dagu からの 4 本の線が `goalie tick` 1 本になる。候補作成バッチ・原文の保管の 2 箱が `goalie intake` 1 つになる。Dagu harvest の箱がなくなり、`goalie worker` が取り込みと harvest を起動する。
- Obsidian 配線図: Dagu からの線が 5 本 → 2 本。ハブの台帳を `.goalie/` の 4 箱で示し、worker が `queue/runs/` を読んで取り込み・harvest を動かす。
- 時系列図: 列「goalie obsidian・proposals・job・cycle」が「goalie tick」になる。実装の PR で直す。

## 8. 相談した内容

- くもじろう（#agent-talk）: tick を先にし、Copilot 待ちとパス移行は分ける。遅い作業が受付・結果返却を止めないこと。台帳は巨大 JSON 1 枚にしない。初回起動での自動移動は避け、dry-run → 停止 → 控え → 移行 → ダミー往復 → 再開。合格条件は旧リンク・保留中の依頼と既読の引き継ぎ・再取り込みで増えないこと。
- くもじろう（2 回目、DAG を 1 本にする方針について）: 遅い段はキュー経由で別に実行する。記録は段ごと・目標ごとに状態・次回と理由・連続失敗。動的にしても最短・最長間隔と同時実行上限は固定。重なったら積み上げない、逃した朝は当日の猶予内に 1 回だけ、過去日は回さない、長い回は結果不明として照合。
- もふお: 2 回とも返事なし。
