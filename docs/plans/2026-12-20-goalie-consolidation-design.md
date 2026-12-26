# goalie の呼び出しとファイルの置き場所をまとめる設計

> **旧設計（現行仕様ではありません）。** 当時の手順は廃止・置換済みです。現行は[ドメイン別 CLI](2026-12-22-goalie-domain-cli.md)、[集約md とナレッジ](2026-12-25-goalie-knowledge-intake-design.md)、[設定と運用](../guides/personal-agent/README.md)を参照してください。本文のコマンド名・画面の番号・仕様は当時のまま残しています（例: 当時の `goalie obsidian` は現行の `goalie vault sync`、`proposals` は `proposal`、確認画面の番号は現行の7グループの項目名に置き換わっています）。

- 状態: 設計（未実装）。2026-12-20 nitto の指摘で harvest も統合して Dagu を agent-cycle 1 本にし、tick を薄い起動係 run と書き手で分けた段に分け直した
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

1. **Dagu は 2 本。** agent-cycle は毎分の速い流れで、① 受付（change-watch）→ ② `goalie run`。agent-batch はバッチ処理をまとめる DAG で、毎分 `goalie batch` を呼び、取り込み・harvest など番が来た段を 1 件ずつ動かす。今後のバッチ（Redmine の取り込みなど）も段の表に足すだけで、DAG は変えない。
2. **「いつ動かすか」と「何をするか」を分ける。** `goalie run` は起動係で、段の表を見て番の段を呼ぶだけ。段の中身も Obsidian も知らない。
3. **段は書き手で分ける。** Vault の運用ノートに書くのは `goalie vault` 段だけ。ハブの段（proposals・cycle・jobs）は台帳・受け箱・同期フォルダにだけ書く。
4. **新しい取り込み元は段ではなくアダプタ。** Redmine などは intake のアダプタとして共通形式を出すだけで、run・フィード・Vault は変えない。
5. **DAG には設定を書かない。** 引数は `--dir <ハブ>` だけ。設定と段の表はハブの `config/goalie.json` 1 か所。
6. **置き場所は書き手で分ける。** Vault で goalie が使うのは `agent/` だけ。ハブは `config/`・`ledger/`・`queue/`・`log/` の 4 つ。
7. **外との約束は変えない。** `.copilot-jobs/`、同期フォルダ（inbox・outbox・proposal-inbox）、Teams・メールの生データ、`llm-wiki/` はそのまま。

## 3. 役割の分け方

### 3.1 検討した案

1 回目の案（`goalie tick`）は、毎分の 5 つの仕事に加えて遅い段の番決めと起動まで抱え、tick が大きくなりすぎた。分け方を 3 つ比べた（もふお・くもじろうと相談）。

| 案 | 形 | よいところ | 弱いところ |
| --- | --- | --- | --- |
| A. 薄い起動係＋書き手で分けた段（採用） | run は段の表だけを持ち、段を呼ぶ。段は vault・proposals・cycle・jobs・intake・harvest | 起動の決め方を差し替えるだけで動的にできる。Vault に書く入口が 1 つ | 段が 6 つあり、名前は覚える必要がある |
| B. 境界で 2 つ | Dagu が `goalie vault` と `goalie hub` を直接呼び、遅い段だけ goalie が番を決める | コマンドが少ない | 番決めが Dagu と goalie の 2 か所に分かれ、動的にしにくい |
| C. 変化駆動 | 入力が変わった段だけを呼ぶ（ノートの保存・inbox の新着・結果ファイル） | 空回りが減る | 変化の取りこぼし（スリープ・同期遅れ）に弱い。期限・滞留の点検は変化がなくても要る |

C は主方式にせず、A の上に「早めに起こす合図」として後から足す（定期の見直しは残す）。

### 3.2 統合後のコマンド

| コマンド | 役割 | 書く場所 | 置き換えるもの |
| --- | --- | --- | --- |
| `goalie run`（agent-cycle の ②） | 起動係。段の表で毎分の段を `vault import → proposals → cycle → jobs → vault export` の順に呼ぶ。バッチの段は待たない | `ledger/schedule.json` | 毎分の 7 ステップ |
| `goalie batch`（agent-batch） | バッチの段の番を決め、1 回に 1 件だけ前景で動かす。取り込みと harvest を交互に、harvest は目標ごと。ほかの batch が動いていれば何もしない | `ledger/batch.json` | intake 3 本・harvest の DAG |
| 段 `vault` | import: 人の欄・判定・依頼・相談・inbox を読み、台帳と受け口へ。export: 台帳の状態をノートへ（提案・フィード・結果・返信） | Vault の運用ノート（ここだけ）・`queue/` | `goalie obsidian`、proposals export の提案ノート、export-results のフィードノート |
| 段 `proposals` | 採否の正本。Vault の判定と Teams の採否を取り込み、書き出す | 採否台帳・同期フォルダ | `proposals export`・`import-decisions` |
| 段 `cycle` | 承認済みの提案を仕事にし、巡回・評価する | 仕事の台帳・受け箱 | `cycle` |
| 段 `jobs` | 受け箱の振り先・結果の回収・滞留の点検、成果物のコピー | 受け箱・同期フォルダ | `job route-sync`・`export-results`・`detect-stuck` |
| 段 `intake`（バッチ） | アダプタ（Teams・メール・今後の Redmine）→ inbox、原文の保管、印付け（フィードを切ったときだけ） | `agent/inbox/`（intake の持ち物）・`llm-wiki/sources/` | intake の 3 本 |
| 段 `harvest`（バッチ） | 目標ごとに放置・失敗・期限を検出 | 候補の台帳 | 目標ごとの goalie-harvest |

### 3.3 起動係を薄く保つ決まり

- run と batch が持つのは段の表（名前・間隔・毎分/バッチ・逃した回の扱い）、ロック、実行の記録だけ。段の中身と Obsidian は持たない。
- 段の約束は 3 つだけ: 同じ入力で再実行しても増えない／結果を 1 つ返す（成功・対象なし・再試行・失敗）／次回の希望を出してよいが、最短・最長の間隔の中で batch が決める。段の入出力は一律にしない。
- 毎分の段の順序は `vault import → ハブの段 → vault export` で固定する。export が始まった後に来た結果は次の回に出す。Vault への直接書き込みの例外は作らない。待ち時間が問題になったら、結果の到着を合図に同じ export を早めに起こす。

### 3.4 バッチの段を別の DAG にする理由

Dagu は 1 回分の DAG が終わるまで次の回を始めない（実行中に来た定期の回は飛ばす）。長い段を毎分の流れに入れると、受付と結果の返却が遅れる。そこでバッチの段は別の DAG（agent-batch）が動かす。

- agent-batch は毎分 `goalie batch` を前景で 1 回呼ぶ。番の段が無ければすぐ終わる。番を決めるのは batch の 1 か所だけ（run は関わらない）。
- 1 回に 1 件。前の回と違う種類を先に選ぶので、取り込みと harvest は交互に進む。harvest は目標ごとに 1 件に分ける。短い取り込みを 1 回に複数まとめる時間の予算は、実測で詰まりが分かってから足す。
- 切り離したプロセスを使わないので、Windows でプロセスが生き残るかに頼らない。Dagu の履歴・時間切れ・重なりのスキップをそのまま使う。
- 取り逃しを Dagu と goalie で二重に補わない。Dagu は毎分起こすだけで、朝の分の猶予や差分の取り込みは goalie の記録で決める。
- 時間切れで止められた段は、次の回が「結果不明」として記録し、番の規則でやり直す。外へ依頼を出す段は、送る前に「この ID で送る」を記録し、次の回はその ID を受け箱で照合してから続ける（二重に送らない）。

### 3.5 番の決め方（いまは固定、将来は動的）

- 規則は `config/goalie.json` の `schedule` に書く。当面は固定（取り込み 5 分ごと、harvest 毎朝 8 時）。
- 判断は batch の 1 つの関数に閉じ込め、将来はこれだけ差し替える（例: 新着が多いときは取り込みを詰める）。最短・最長の間隔と同時実行の上限は固定の規則で守り、詰め続けて harvest や他の目標が後回しにならないようにする。

### 3.6 記録（`ledger/schedule.json`・`ledger/batch.json`）

毎分の段は `schedule.json`（run だけが書く）、バッチの段は `batch.json`（batch だけが書く）。段ごと（harvest は目標ごと）に、予定枠・実行 ID、状態（実行中・成功・失敗・結果不明）、開始・終了・最後の成功、次回とその理由、連続失敗の回数と理由、待った秒数・動いた秒数を持つ。Dagu のログには「開始」「結果」を 1 行ずつ出し、次回は `goalie run --show` で見る。

### 3.7 重なったとき・逃したとき

- 前の回がまだ走っていれば Dagu が飛ばし、手で重ねて起動しても 2 つ目の batch は何もしない。取り込みは終わったあとに必要なら 1 回だけ回し、前回の位置から差分を拾う。
- 朝の harvest を逃したら、当日のうち猶予の間なら復帰後に 1 回だけ。前の日の分は回さず理由を残す。
- 長く終わらない回は「結果不明」として照合し、時間切れだけで入れ直さない。harvest は目標ごとに終わったことを残す。

### 3.8 そのほか

- 旧サブコマンド（`goalie obsidian`・`proposals export`・`harvest` など）は手で動かす用に残し、中身は段と同じ関数にする。
- 高速レーン（Kiro CLI）は vault 段の import から呼ぶ。いまと同じ。

## 4. 統合後の置き場所

### 4.1 Vault

```text
<Vault>/
  agent/               goalie が使う場所はここだけ
    今日.md  *.base
    feed/ ideas/ requests/ threads/ templates/
    inbox/             取り込んだ項目（旧 <Vault>/inbox。intake 段が書き、vault 段が読む。運用ノートではないので vault 段以外が書いてよい唯一の場所）
  llm-wiki/            知識。原文の写しは llm-wiki/sources/（変えない）
```

Discovery の `vault` コレクタはもともと `agent/` を読まないので、inbox を二重に拾うことはない（inbox は `info_intake` コレクタが読む）。

### 4.2 ハブ

2026-12-23 に段階 3 の範囲を絞った（もふお・くもじろうと相談）。`.goalie/` はハブだけでなく全ワークスペースの中核（`state.json`、状態ストアの `state-events.jsonl`、`works/`・`archive/`・`discovery/`、routines・`runs/`、`prompt.md`、`hook.jsonl`）も持ち、ほかの道具も同じ形で読む。中核とロックは動かさず、Obsidian・取り込み・フィード・起動まわりのハブのファイルだけを分ける。

```text
<ハブ>/
  .goalie/
    layout.json   新しい置き場所に移ったしるし（ウィザードの「移行」が最後に書く）
    config/   人とウィザードが書く。goalie は読むだけ
              goalie.json・obsidian.json・intake.json
    ledger/   goalie だけが書く。再開に要る状態
              feed-events・feed-recurrence・feed-triage・feed/（ノートの予約）
              teams-adapter・mail-adapter・knowledge-archive・tool-directives.jsonl（実績の正本）
              schedule.json・batch.json・today-pilot/
    queue/    外から入る受け口。処理したら消す
              vault-decisions/・feed-inbox/
    log/      消えても動きを取り戻せる診断ログだけ（いまは対象なし）
    state.json・state-events.jsonl・works/・discovery/ など   ワークスペースの中核（動かさない）
  .copilot-jobs/   変えない（Copilot との約束）
```

- 場所は `tools/goalie/layout.py` の 1 つの表（論理名 → 新しいフォルダ）で引く。`layout.json` が無いハブは旧の場所のまま動く。両方へ書くことはしない。
- 台帳は 1 枚にまとめない。いまのファイルの分け方（書き手ごと）はそのまま、フォルダだけ分ける。新しい台帳は `layout.place()` で引くようにしてから表に足す。
- 同じ台帳を 2 つの処理が書く場合は、いまのロックを使う（新しい書き手は増やさない）。

### 4.3 設定

`obsidian.json` と `intake.json`、DAG の引数（呼び名・許可チャンネル・生データの場所・Wiki・harvest の時刻）を `config/goalie.json` 1 つにまとめる。起動の規則（`schedule`）もここに書く。ウィザードはこのファイルと agent-cycle・agent-batch の 2 本だけを書く。DAG の中身はハブの場所しか持たないので、設定を変えても DAG を作り直さなくてよい。

## 5. 移行

自動では動かさない。段階を分ける。

| 段階 | PR | 変えること | 合格条件 |
| --- | --- | --- | --- |
| 1 | `goalie run` と vault 段 | パスは変えない。毎分の 7 ステップを run 1 つに。まず提案 1 件で「Vault から採否を読む → 台帳を更新 → 同じノートに反映」を通し、その後 Vault への書き込みを vault 段に寄せる | 旧 7 ステップと同じノート・台帳になる。再実行で二重に反映しない。export 直前の結果は同じ回、直後の結果は次の回に 1 回だけ出る |
| 2 | `goalie batch`・agent-batch・番の判断・`config/goalie.json` | 取り込み 3 本と harvest を agent-batch 1 本に。設定を 1 ファイルに | 旧 DAG と同じ項目・写し・候補ができる。同じ入力を再取り込みしても増えない。batch を時間切れで止めても次の回で再開し、依頼を二重に送らない。朝を逃したら当日 1 回だけ回る |
| 3 | 置き場所の移行 | ハブの運用ファイルを `config/`・`ledger/`・`queue/` に分ける（4.2）。inbox はそのまま | 移した後も同じノート・台帳で動き、旧の場所にファイルを作り直さない。2 件目を移した直後に止めても、通常の処理は止まり、再開か元に戻すと全台帳・未処理の受け口が移す前と一致する |

段階 3 の手順（ウィザードの開始メニュー「ハブの .goalie の置き場所を移す・戻す」。CLI のオプションは作らない）:

1. 移す前と後の一覧を見せる。前の移行が途中なら、台帳に沿って「最後まで移す」か「元に戻す」を選ばせる。
2. 移し先にも同じものがある、リンクがある、ロックを握っている処理がある、のどれかなら止める。人に Dagu の agent-cycle・agent-batch と Copilot の定期実行を止めてもらう。
3. 人が「移す」を選んだら、動かすものを `.goalie/backups/layout-<日時>.zip` に控える。
4. 先に移行台帳（`layout-migrating.json`。動かすもの・元・先・中身の digest・進み具合）を書く。台帳があるあいだ、goalie の通常の処理は終了コード 3（再試行）で止まり、どちらの場所にも書かない。
5. 1 つずつ rename し、台帳の進み具合を書く。終わったら中身の digest と、元の場所に何もできていないことを確かめ、`layout.json` を書いて台帳を消す。例外のときは移したものを戻す。
6. 戻すときは `layout.json` を先に消し、同じ手順で逆に動かす。
7. 再開後、ダミー依頼を 1 件往復させて確かめる。移した後に旧の場所にファイルがあれば、`goalie run` が「古い goalie が動いていないか」をログに出す。

inbox の移動（`agent/inbox/`）は今回はしない（くもじろうの意見: 取り込みパスは当面維持が安全）。

## 6. ウィザードへの影響

- 質問は増やさない（harvest の時刻は既存の設定から移す）。DAG の生成が 5 本 → agent-cycle と agent-batch の 2 本になり、引数の代わりに `config/goalie.json` を書く。
- 手を加えていない旧 DAG（intake-adapters・intake-mark・intake-archive・goalie-harvest）は、intake-teams.yaml と同じやり方で消す。
- 開始メニューに「ハブの .goalie の置き場所を移す・戻す」を足す（段階 3）。
- ウィザードの簡素化を進めている別の作業とぶつからないよう、ウィザードの変更は段階 2 から入れる。

## 7. 構成図への影響

- 構成図: Dagu から goalie への線は run（agent-cycle）と batch（agent-batch）の 2 本。run から vault 段とハブの段（proposals・cycle・jobs）へ、batch から intake・harvest へ。Vault の運用ノートに矢印が入るのは vault 段だけ。
- Obsidian 配線図: run の下に vault 段とハブの段を並べ、ハブの台帳を `.goalie/` の 4 箱で示す。batch は `ledger/batch.json` で番を決めて取り込み・harvest を動かす。
- 時系列図: 列「goalie obsidian・proposals・job・cycle」が「goalie run／vault・ハブの段」になる。実装の PR で直す。

## 8. 相談した内容

- くもじろう（#agent-talk）: tick を先にし、Copilot 待ちとパス移行は分ける。遅い作業が受付・結果返却を止めないこと。台帳は巨大 JSON 1 枚にしない。初回起動での自動移動は避け、dry-run → 停止 → 控え → 移行 → ダミー往復 → 再開。合格条件は旧リンク・保留中の依頼と既読の引き継ぎ・再取り込みで増えないこと。
- くもじろう（2 回目、DAG を 1 本にする方針について）: 遅い段はキュー経由で別に実行する。記録は段ごと・目標ごとに状態・次回と理由・連続失敗。動的にしても最短・最長間隔と同時実行上限は固定。重なったら積み上げない、逃した朝は当日の猶予内に 1 回だけ、過去日は回さない、長い回は結果不明として照合。
- 3 回目（tick が大きすぎる件）: もふお・くもじろうとも案 A を推した。run は段の表だけを持ち、worker の監視や Obsidian の知識を入れない。Vault に書くのは vault 段だけで、順序は `vault import → ハブ → vault export` に固定し例外を作らない。Redmine は段ではなく intake のアダプタ。変化駆動は早めに起こす合図としてだけ使い、定期の見直しは残す。
- もふお（1・2 回目）は返事なし。
- 4 回目（nitto さん: harvest を無理に agent-cycle に入れず、将来のバッチをまとめる DAG にしては）: もふお・くもじろうとも 2 本に分ける案に賛成。番決めはバッチ側の 1 か所に（2 か所にすると同じ仕事が 2 件になる入口が増える）。毎分・1 回 1 件から始め、harvest は目標ごとに区切って取り込みと交互に。複数件をまとめる時間の予算は実測後。Dagu と goalie で取り逃しを二重に補わない。外への依頼は送る前に「この ID で送る」を残し、止まったら照合してから再試行。nitto さんは実装の PR（#1341）に入れることを選んだ。
