# Obsidian をフロントエンドにする（設計）

[パーソナルエージェント](README.md) · [Obsidian 配線図（PNG）](obsidian-wiring.png) · [Obsidian 配線図（draw.io）](obsidian-wiring.drawio) · [Obsidian 時系列図（PNG）](obsidian-swimlane.png) · [Obsidian 時系列図（draw.io）](obsidian-swimlane.drawio) · [goalie README](../../../tools/goalie/README.md) · [Obsidian の雛形](../../../tools/goalie/setup_assets/obsidian-agent/) · [例のノート](obsidian-frontend/agent/)

実装の設定と手動操作は [goalie の手順](../../../tools/goalie/README.md#ローカル-vault-で判定依頼相談する) を参照。Vault 未設定時の互換性のため、版のない従来の Teams 採否は版管理開始前の提案だけで受け付ける。

## 1. 決めたこと

**Obsidian は非同期の受け付け・確認画面とし、実行状態と承認はローカルのキュー（goalie 台帳）で確定する。**

設計意見の出典は、くもじろう（#agent-talk、2026-12-15）。

- goalie に**アイデア**（Discovery の提案の一覧と採否）と、本人が決めることを並べる**今日**を足す。閲覧・取捨選択・承認・蓄積の画面は **Obsidian アプリ**にする。Dagu の Web 画面はフロントエンドにしない（Dagu は実行基盤と運用者の履歴確認に留める）。当初あった、投稿を 1 件ずつノートにして時系列に並べる一覧は 2027-01 に廃止した（[§4.3](#43-通知ノート)）。
- **Teams は通知とクイック承認の口**に寄せる（チャットツール連携のプラグインのような位置付け）。Teams から承認しても Obsidian から承認しても、**同じ採否台帳**に記録する。
- 提案の 1 版 = ノート 1 枚。状態は frontmatter に持つ。人の判定は決まった欄に書き、goalie が読み取る。goalie は**追記と、自分の持ち分の frontmatter の書き換えだけ**を行う。
- 会話は**非同期**が中心。依頼ノートを書き、Copilot アプリのローカル自動実行（CRON）が拾い上げる。拾い上げまでの時間は CRON の設定で決まる。**その場で返事が要る判断は Kiro CLI で対話する**と割り切り、Obsidian で即時応答を実現しようとしない。
- やりとりしながら詰める相談は、**スレッド 1 件 = ノート 1 枚**のスレッドノートで行う（[§12](#12-obsidian-でチャットする非同期)）。返事が数分〜数十分後に返る前提のチャットであり、即時応答は狙わない。
- 人が「〇〇を使って」と指示したツールは、goalie が job の項目にして存在を確かめ、使った証拠を完了の条件にする。成否は記録して次の提案に生かす（[§13](#13-ツール指示に確実に従わせ学習する)）。
- コミュニティプラグインは使ってよい。ただし**実績があり、保守が続いているもの**に限る（[§6](#6-プラグインの選定)）。プラグインが無くても、frontmatter と本文だけで意味が通る素の Markdown として読めることを条件にする。

### 会社環境の前提

| 前提 | この設計での扱い |
|---|---|
| エージェントはローカルの GitHub Copilot アプリと Kiro CLI だけ | goalie とエージェントは Vault を**ローカルのファイルとして**読み書きする。Obsidian のプラグイン API やリモート API は呼ばない |
| Dagu で定期実行、プロキシ必須 | 一覧化・判定の取り込みは毎分の Dagu から呼ぶ goalie のコマンドで行う。外部通信は増やさない |
| MS365 と社内 GitLab はローカル PC 経由でしか触れない | Teams への通知は既存の同期 outbox → Power Automate の経路をそのまま使う |
| Obsidian Sync などの外部同期は前提にしない | Vault は goalie と同じ PC に置く。同期が使える環境では任意で使える（スマホで見るなど）が、無くても全機能が成り立つ |

## 2. 全体の流れ

Obsidian 周りの配線は [Obsidian 配線図（PNG）](obsidian-wiring.png)・[draw.io](obsidian-wiring.drawio) が正。場所とコマンドごとに箱を 1 つにまとめ、Dagu・goalie・Copilot・Vault・ハブのつながりを示す。矢印は色で呼び出し（青）・読み書き（橙）・人の操作（灰）を分ける。集約マークダウンとハブは goalie の複数のコマンドが使うので、goalie の枠につなぐ。同じ流れを時間の順に並べたものが [Obsidian 時系列図（PNG）](obsidian-swimlane.png)・[draw.io](obsidian-swimlane.drawio) で、提案の判定・依頼と相談・高速レーン・Teams のクイック承認・投稿から提案（今日のカード）・集約マークダウンを置く・集約マークダウンと記録の一生・今日・振り分けの監査の記録・ナレッジのまとめ・ナレッジの整理・候補収集・フックと検査の例外登録の 13 の場面で、Dagu・goalie・Copilot がいつ誰を呼び、どのファイルで受け渡すかを示す。全体の構成は[構成図](personal-agent.png)を参照。

次の mermaid 図は配線図の要約。Obsidian と goalie が互いを呼び出す矢印は存在せず、受け渡しはファイルで行う（高速レーンの Kiro 起動だけは goalie が直接呼ぶ）。

```mermaid
flowchart LR
    人((人))
    subgraph PC["ローカル PC"]
        OB["Obsidian アプリ<br/>（人の画面）"]
        V[("Vault<br/>agent/ のノート")]
        G["goalie<br/>（Dagu から毎分）"]
        Q[("ハブの受け箱<br/>提案キュー・採否台帳")]
        CP["Copilot アプリ<br/>自動実行（CRON）"]
        KI["Kiro CLI"]
        OUT[("同期 outbox")]
        PIN[("同期 proposal-inbox")]
    end
    PA["Power Automate"]
    T["Teams"]

    人 -->|閲覧・判定・依頼を書く| OB
    OB -->|ファイル保存| V
    G -->|ノートの作成・追記・状態の書き換え| V
    G -->|読む| V
    G <-->|読み書き| Q
    CP -->|job next で取得・job report で報告| Q
    G -->|高速レーン（スレッドの短い相談）| KI
    G -->|提案・結果・通知 JSON| OUT
    OUT --> PA --> T
    T -->|クイック承認| PA --> PIN
    PIN -->|採否 JSON| G
    人 -->|即時の判断| KI
```

- ノートには台帳の写しと人の入力欄を置く。削除済みの提案ノートは再作成しない（§5.1）。
- 人が Obsidian で押したボタンは、ノートの frontmatter の値を書き換えるだけ。goalie はその値を次の回に読む。

## 3. Vault の置き場所

ナレッジ系スキルの設計（[ナレッジ系スキル再編の設計](../../plans/2026-12-01-knowledge-skills-reorg-design.md) §5.2、[共通ノート規約](../../../.github/lib/knowledge/knowledge-conventions.md)）では、Vault 内の `<wiki_dir>`（既定 `llm-wiki/`）の下を知識の種類（kind）ごとのフォルダに分ける。今日・提案・依頼・通知は**知識ではなく運用の状態**なので、`<wiki_dir>` の外の兄弟フォルダ `agent/` に置く。

```text
<Vault>/
  llm-wiki/                 既存。ナレッジの正本（knowledge/ memory/ projects/ envs/ meta/ index.base）
  agent/                    新設。フォルダ名は設定で変更可（既定 agent）
    ideas.base              アイデア（提案の一覧と採否）
    requests.base           依頼の一覧
    threads.base            スレッドの一覧（§12）
    today.md                 ホーム画面（決めること・確認待ち・期限など）
    events/2026-12/           通知のノート（月ごと）
    ideas/                  提案ノート（1 件 1 枚）
    requests/               依頼ノート（1 件 1 枚）
    threads/                スレッドノート（1 話題 1 枚。§12）
    templates/              Templater のテンプレート
```

- `<wiki_dir>` の外に置くので、`knowledge_store.py` の `list`・`index`、`vault.py migrate-kind`・`lint` の対象に入らない。ナレッジの `kind` の値（persona / memory / atom / topic / memo / shared）は増やさない。
- 運用ノートは `kind` を持たず、種別は `note_type`（`goalie-event` / `goalie-proposal` / `goalie-request` / `goalie-thread`）で表す。Vault 全体を検索するツールが知識ノートと取り違えないようにするため。
- 完了した仕事から得た再利用できる学びは、これまでどおりフォルダセッションが `ltm-use` / `wiki-use` で `<wiki_dir>` に記録する。提案ノートそのものを知識へ移したり複製したりはしない。必要なら提案ノートの `## メモ` から知識ノートへ `[[リンク]]` を張る。

ナレッジのまとめは `agent/` とは別に、`<wiki_dir>/digest/`（非共有は `<wiki_dir>/private/digest/`）に置く。goalie が集約マークダウンから話題を見つけ、投稿の振り分けと同じ回（既定 15 分ごと）に少しずつ書く。wiki-use の `atom/`・`topic/` とも分ける。`knowledge_digest.enabled` は未指定なら振り分けに追随し、`true` なら振り分けが停止中でも独立して動き、`false` なら停止する。[パーソナルエージェントの「ナレッジのまとめ」](README.md#ナレッジのまとめ)

ナレッジの整理の提案ノートは `<wiki_dir>/curate/`（非共有は `<wiki_dir>/private/curate/`）に置く。可逆な追加は自動反映、定型修正はまとめて承認、判断が必要な案は個別確認後に手作業で反映する。元の記憶は変更しない。タグ `goalie/curate` で一覧でき、要らない提案は `curate_reject: true` で却下する。既定で有効。未処理と再訪待ちの合計に応じて 15 分〜1 日の間隔で動く。ハブの `.goalie/config/goalie.json` に `"knowledge_curate": {"enabled": false}` を書くと停止する。[パーソナルエージェントの「ナレッジの整理」](README.md#ナレッジの整理)
- Discovery の `vault` コレクタは `agent/` を読まない（自分の出力を候補として拾い直さないため）。実装時に除外する。
- Vault は goalie と同じ PC のローカルフォルダに置く。OneDrive などの同期対象フォルダに Vault を置くと、goalie と Obsidian の書き込みが別々の複製を作ることがあるため推奨しない。
- 同期の競合解決はテキストのマージであり、承認の整合性を保証しない。機密情報の共有や外部操作は、同期ノートの編集だけでは承認せず、本人と対象の版を検証できる経路で別途承認を得る。

## 4. ノートの形式

### 4.1 持ち主の規約（競合しないための決まり）

1 枚のノートを人と goalie が両方書き換えるので、**欄ごとに持ち主を決める**。

| 欄 | 持ち主 | goalie がすること |
|---|---|---|
| frontmatter の goalie 欄（下表） | goalie | 値が変わった行だけを書き換える |
| frontmatter の人の欄（下表） | 人 | 読むだけ。書き換えない、消さない、並べ替えない |
| 本文の判定パネルと提案内容 | goalie（作成時だけ） | ノートを作るときに 1 回書く。以後は触らない |
| 本文 `## メモ`、`## 次にやること` | 人 | 触らない |
| 本文末尾の `## 経過` | goalie | 日時と署名 `[goalie]` を付けて 1 行ずつ追記する。既存の行は書き換えない |

書き込みの手順も決める。

1. **落ち着き待ち**: ファイルの更新時刻が直近 `settle_sec`（既定 10 秒。change-watch の `settle_sec` と同じ考え方）より新しいノートは、読まずに次の回へ回す。理由を入力している途中の値を拾わない。
2. **楽観的な書き込み**: 読んだ時点の内容のハッシュを覚えておく。書く直前にもう一度読み、ハッシュが変わっていたら書かずに次の回へ回す。書くときは同じフォルダの一時ファイルから置き換える。
3. **行単位で書き換える**: frontmatter を丸ごと書き直さず、goalie 欄のキーの行だけを書き換える（キーが無ければ goalie 欄の末尾に足す）。人の欄の書式（引用符・並び順）は保つ。
4. **台帳が正本**: Obsidian のプロパティ編集や Meta Bind のボタンが、goalie の書き換えと同時に frontmatter を保存し直して goalie の値が消えることがある。goalie は毎回、台帳の状態とノートの goalie 欄を比べ、違っていれば書き直す（何度実行しても結果が同じになる）。

スレッドノート（§12）では、本文の `### 人` ブロックを人、`### エージェント` ブロックを goalie の持ち分とし、goalie は返信ブロックをノートの末尾に追記するだけにする（[詳細](obsidian-frontend/chat.md#22-本文)）。

### 4.2 提案ノート（アイデア）

置き場所は `agent/ideas/<proposal_id> <題>.md`。題に使えない文字は置き換える。人がノートの名前を変えたりフォルダ内で移したりしてもよい。goalie はファイル名ではなく frontmatter の `proposal_id`  と `revision` でノートを探す。

| キー | 持ち主 | 値 |
|---|---|---|
| `note_type` | goalie | `goalie-proposal` |
| `proposal_id` / `proposal_hash` | goalie | 提案キューの ID と、[既存の提案ハッシュ](../../../tools/goalie/README.md#提案と採否を同期する) |
| `revision` | goalie | 提案の版（初版は `1`。内容の改訂ごとに増やす） |
| `title` / `why` / `size` / `risk` / `route` | goalie | 提案の題・理由・規模・リスク・推奨ルート（画面向けの日本語に変換） |
| `received_at` | goalie | 受付日時 |
| `status` | goalie | `判定待ち` / `承認` / `却下` / `実行中` / `完了` / `失敗` / `理由待ち` / `衝突` |
| `status_at` | goalie | `status` が変わった日時 |
| `updated_at` | goalie | 最終更新時刻（作成時と goalie が書き戻したときに設定） |
| `decided_via` | goalie | `Obsidian` / `Teams` / `コマンド` / `自動`（採否を記録した経路） |
| `work` | goalie | 登録した仕事の参照（承認後） |
| `decision` | 人 | 空 / `承認` / `却下` |
| `decision_reason` | 人 | 採否の理由。却下では必須 |
| `seen` | 人 | 読んだら `true`（未読の絞り込み用） |
| `pinned` | 人 | 優先。判定パネルのトグル「優先」か、プロパティで `true` にする（[§4.3](#43-通知ノート)）。goalie が作る提案ノートには最初は無く、トグルを押すと足される |

画面のイメージ（Obsidian の閲覧表示。Meta Bind あり）:

```text
┌ p123 計画を確認する ───────────────────────────────┐
│ ┃ ? 判定                                          │  ← コールアウト（作成時の固定文と VIEW）
│ ┃ 状態 判定待ち ・ あなたの判定 （空欄は未判定）   │
│ ┃ 規模 小 ・ リスク 読むだけ ・ 推奨 目標 ・ 最終更新 … │
│ [x] 読んだ ・ [ ] 優先                            │  ← seen・pinned（通知ノートと同じ）
│                                                   │
│ [   承認する   ]                                  │  ← 主ボタン（1 つだけ）
│                                                   │
│ 却下の理由 ┌───────────────────────────────┐      │
│            └───────────────────────────────┘      │
│ [ 却下する ]                [ 判定を取り消す ]    │
│ ─────────────────────────────────────────────     │
│ ## 理由   完了条件を明確にする                     │
│ ## 出典   ・docs/plans/…（12 行目）                │
│ ## メモ                                            │  ← 人の欄
│ ## 次にやること                                    │  ← 人の欄（Tasks）
│ ## 経過                                            │
│ - 2026-12-15 09:00 [goalie] 提案を受け付けた       │  ← goalie が追記
└───────────────────────────────────────────────────┘
```

判定パネルは作成時に 1 回挿入するだけなので、状態の文字や色を goalie が書き換えることはない。コールアウトの中身は見出しと `VIEW`（frontmatter の値をその場で表示する）だけにし、状態が変わっても固定文と食い違わないようにする。`VIEW[{decision}]` は人の判定がまだ取り込まれていない間の確認用で、空欄なら未判定。

プラグインが無い環境では、ボタンの部分はコードブロックとして見えるだけで、`decision: 承認` と frontmatter に書けば同じ意味になる。サンプルは [obsidian-frontend/agent/ideas/](obsidian-frontend/agent/ideas/)。

### 4.3 通知ノート

置き場所は `agent/events/<YYYY-MM>/<YYYYMMDD-HHmm> <題>.md`。**独自のノートを持たない知らせだけ**をノートにする（Teams から来た依頼の結果、詰まりの通知、期限の予告など）。提案と依頼はそれぞれのノートがあるので作らない。同じことを 2 枚のノートで繰り返さないため。

| キー | 持ち主 | 値 |
|---|---|---|
| `note_type` | goalie | `goalie-event` |
| `event_id` | goalie | 出来事の ID（結果なら `request_id`、通知なら `notification_id`） |
| `category` | goalie | `結果` / `通知` / `期限` |
| `title` / `summary` | goalie | 題と 1 行の要約 |
| `created` | goalie | 出来事の日時 |
| `updated_at` | goalie | 最終更新時刻（作成時と goalie が書き戻したときに設定） |
| `ref` | goalie | 関係するノートへのリンク（あれば） |
| `seen` / `pinned` | 人 | 既読、手元に残す |

`pinned` は、通知ノート・提案・依頼・スレッドで同じ意味の人の欄として使う。「人が目に付く所に留めておきたい」という印で、goalie は読みも書きもしない（片付けや既読の処理にも使わない）。

本文には報告の全文ではなく、要約と結果ファイル・成果物への参照を書く（報告の正本はハブの `.copilot-jobs/results/` にある）。

投稿に基づく出来事（`category: 出来事`）のノートと、その一覧（`events.base`・判断不要の一覧）は作らない。投稿は台帳に取り込んで振り分け、決めることだけを「今日」のカードにする。以前の版が作ったノートは消さず書き換えず、付いているチェック（`propose`・`dismiss`）だけを取り込む。設定と流れは [goalie の README](../../../tools/goalie/README.md#投稿の振り分けと今日のカード)。

### 4.4 依頼ノート

置き場所は `agent/requests/<YYYYMMDD-HHmm> <件名>.md`。QuickAdd から 1 操作で作る（[§5.5](#55-依頼を出す)）。

| キー | 持ち主 | 値 |
|---|---|---|
| `note_type` | テンプレート | `goalie-request` |
| `request_id` | テンプレート | `ob-<YYYYMMDDHHmmss>-<英数字4文字>`。作成後は変えない |
| `target` | 人 | 振り先の名前。空なら振り先表の既定、既定も無ければハブのフォルダ |
| `parent` | テンプレート | 続きの依頼なら元の依頼ノートへのリンク |
| `submit` | 人 | 送るときに `true`（ボタン「送る」が書き換える） |
| `followup` | 人 | 続きを頼むときに `true`（ボタン「続きを頼む」が書き換える）。`status: 完了` になった後に限って続きの下書きを作る |
| `pinned` | 人 | 優先（[§4.3](#43-通知ノート)）。テンプレートでは `false` |
| `status` | goalie | `下書き` / `受付` / `確認待ち` / `実行中` / `完了` / `失敗` |
| `status_at` | goalie | `status` が変わった日時（提出後に goalie が足す） |
| `progress` | goalie | 進み具合の 1 行（提出後に goalie が足す。下書きの間は無い） |
| `created` | テンプレート | 依頼ノートの作成日時 |
| `updated_at` | goalie | 最終更新時刻（テンプレートで作成日時を設定し、以後は goalie が更新） |
| `job` | goalie | 受け箱の job の参照 |

本文は `## 依頼`（人）、`## 結果`（goalie）、末尾の `## 経過`（goalie）に分ける。続きを頼むときは同じノートに書き足さず、ボタン「続きを頼む」で `parent` 付きの新しい依頼ノートを作る。作業中の確認への回答は §5.5 に従う。

## 5. 流れごとの決まり

### 5.1 提案を書き出す

- goalie（`proposal export` と同じ回）が、承認待ちの提案ごとに提案ノートを作る。書き出し済みの `proposal_id` と `revision` の組はハブ側の書き出し台帳（例 `.goalie/discovery/vault-export.json`）に記録し、**人が消したノートは作り直さない**（「見ない」という意思表示として扱う）。
- 同じ ID・版のノートだけを更新する。改訂時はファイル名に版を添えて判定欄が空の新しいノートを作る。旧版の本文や判定を残したまま版やハッシュだけを更新しない。

### 5.2 Obsidian で判定する（取り込み）

1. 変更の検知は change-watch で行う。`agent/ideas/` を folder ソースとし、`hash: true` と `settle_sec` で同じ内容の再保存を無視する。change-watch を置かない構成では、goalie が毎回更新時刻で絞って走査してもよい。どちらでも結果は同じになる。
2. goalie は 判定待ち・理由待ちの入力と確定後の逆の判断を確認する。`decision` が `承認`、または `decision` が `却下` で `decision_reason` が空でないとき、採否 JSON を 1 件作る。
   - 置き場所は goalie だけが書くローカルの採否 inbox（例 `<ハブ>/.goalie/vault-decisions/`）。
   - `proposal_id` と `revision` を転記し、`decision_id` は `ob-<proposal_id>-r<revision>-approve`（却下は末尾を `reject`。128 文字を超える場合は提案 ID 部分をその SHA-256 の 16 進表記に置き換える）とする。同じ判断の再読込では初回の JSON を再利用し、日時も ID も振り直さない。
   - `proposal_hash` はノートの goalie 欄の値、`reason` は `decision_reason`（承認で空なら「Obsidian で承認」）、`decided_by` は `obsidian:<OS のユーザー名>`、`decided_at` は初めて読んだ時刻。
3. 既存の `proposal import-decisions` に取り込み元（`obsidian:` / `teams:`）と版の照合を追加する。ローカルのキューで両経路の入力を同じ採否台帳（`.goalie/discovery/proposal-decisions.json`）と照合し、二重判定を防ぐ。
   - 現行の `proposal_id`・`revision`・`proposal_hash` が一致する場合だけ新規の判断を適用する。旧版や版が不明な入力は保留し、自動実行しない。
   - 同じ `decision_id`・同じ内容の再処理や、別経路からの同じ版への同じ判断は読み飛ばし、仕事を再登録しない。同じ ID で内容が異なる場合や同じ版への逆の判断は衝突とし、確定済みの採否を変えず、自動実行せずに人の確認を待つ。
4. 新たに確定した場合だけ、ノートの `status` を `承認` / `却下` に、`decided_via` を `Obsidian` にし、`## 経過` に 1 行足す。
5. 却下なのに理由が空のときは採否 JSON を作らず、`status: 理由待ち` にして `## 経過` に「却下の理由を書いてください」と 1 回だけ書く。理由が書かれた次の回に取り込む。

取り込まれる前なら、`decision` を空に戻す（ボタン「判定を取り消す」）だけで判定を取り消せる。取り込んだ後に `decision` や理由を書き換えても、採否は変わらない（逆の判断は衝突として `status: 衝突` になり、`## 経過` に確定済みの判定を書く）。確定後に覆す手段は既存の `proposals` コマンドと同じで、この設計では足さない。

### 5.3 Teams で判定した場合

Teams のクイック承認は、承認者本人と対象の版を検証できる場合に限る。同期 proposal-inbox から §5.2 と同じ照合を経て、次の巡回で確定した `status` と `decided_via: Teams` をノートに反映する。

### 5.4 状態の追従

提案・依頼とも、実行中の表示は状態と最終更新時刻（`updated_at`）だけにする。想定した更新間隔を過ぎても更新がなければ、台帳の状態は変えず、ノートと一覧では「状況未確認」と表示する。詳細ログはローカルに残し、Obsidian には節目と結果だけを記す。

承認後は、提案キューと仕事の状態から `実行中` → `完了` / `失敗` を写す。結果の要約と仕事への参照を `## 経過` に追記する。

### 5.5 依頼を出す

1. QuickAdd の「依頼を書く」（ホットキー、またはスマホのツールバー）で、件名を 1 つ聞いて `agent/requests/` に依頼ノートを作り、開く。中身は Templater のテンプレートが埋める（[雛形](../../../tools/goalie/setup_assets/obsidian-agent/templates/依頼.md)）。
2. `## 依頼` に本文を書き、ボタン「送る」（`submit: true`）を押す。使うツールを決めたいときは、本文の行頭に `use: <名前>` と書く（[§13](#13-ツール指示に確実に従わせ学習する)）。
3. goalie が `submit: true` かつ `status: 下書き` のノートを読み、`request_id` で受け箱に提出する（`goalie job run` 相当）。提出の記録は既存の提出台帳と同じ考え方で `request_id` ごとに 1 回だけにし、同じノートを何度読んでも二重に提出しない。`status: 受付` にする。
4. Copilot アプリの自動実行（CRON）が待ち行列から拾い、フォルダセッションで作業する。拾われるまでの時間は CRON の設定で決まる。
5. 確認が必要になると、goalie は依頼を **確認待ち** にし、`requests/` に回答の下書きを作る。元の依頼の「経過」から「回答を開く」を押す。ツール指示や振り先の確認もここから開ける。ツールの承認が必要な場合は、従来どおり提案で承認する。
   - 人は「選択肢」を1つチェックするか、「回答」に自由記述を入力し、「送る」を押す。両方を使うと選択内容に自由記述が続く。複数選択や空回答のときは進捗に理由が出る。`submit` はオンのままなので、直して保存すれば次の巡回で再判定される。
   - goalie は回答を元の仕事に渡して再開する。次の確認には別の下書きができる。従来の `## 回答` だけの回答ノートも使える。
   - エージェントは報告の先頭に `確認事項: 質問` と書き、任意で `- 選択肢: 今月` のように1行1件で候補を続ける。下書きには質問を最大2,000文字、候補を先頭から最大6件、各160文字まで表示する。
6. 終わりの `job report` の後、goalie が `## 結果` に要約と結果ファイル・成果物への参照を追記し、`status: 完了` にする。Teams への完了通知は任意（同期 outbox に通知 JSON を出すかを設定で選ぶ）。

**その場で返事が要る判断**（設計の相談、障害の切り分けなど）は依頼ノートを使わず、Kiro CLI で対話する。依頼ノートは「書いておけば後で返ってくる」用途に限る。

## 6. プラグインの選定

2026-12-15 に GitHub で確認した値（Homepage・Commander は 2026-12-16）。「実績があり、保守が続いている」の目安は、利用者が多い（stars が多い）ことと、最終リリースがおおむね 1 年以内であること。

| プラグイン | 判定 | 確認した値 | 役割と理由 |
|---|---|---|---|
| Bases（Obsidian コア機能） | 採用 | コア機能 | アイデア・依頼・スレッドの一覧の主軸。プラグインの導入が要らず、保守のリスクがない |
| Meta Bind（mProjectsCode/obsidian-meta-bind-plugin） | 任意 | 最新 1.5.1（2026-06-16）、stars 約 1,036 | スレッドの送信・既読は固定値を設定するボタンのみ。承認・却下ボタン、理由の入力欄、状態の表示。frontmatter に結び付いた入力欄とボタンが作れる |
| JS Engine（mProjectsCode/obsidian-js-engine-plugin） | 不要 | 式評価は使用しない | 受付番号と既読日時は goalie が記録する。Meta Bind の JavaScript 設定も不要 |
| Tasks（obsidian-tasks-group/obsidian-tasks） | 採用 | 最新 8.7.0（2026-11-25）、stars 約 4,153、直近の push 2026-12-08 | 期限と次の行動の表示（`today.md`） |
| Templater（SilentVoid13/Templater） | 採用 | 最新 2.27.0（2026-11-09）、stars 約 5,451 | 依頼ノート・続き依頼のテンプレート |
| QuickAdd（chhoumann/quickadd） | 採用 | [2.38.0](https://github.com/chhoumann/quickadd)（2026-12-30 確認） | 通常の依頼・スレッド・抜粋依頼を作る入口 |
| Dataview（blacksmithgu/obsidian-dataview） | 任意 | stars 約 9,488、最終リリース 0.5.70（2025-04-07） | 実績は最大だが保守段階。Bases で足りる範囲は Bases を使い、Dataview のクエリは任意の代替として例示するだけにする |
| Kanban（mgmeyers/obsidian-kanban） | 不採用 | 最終リリース 2.0.51（2024-05-31） | 更新が止まっている。状態の遷移は Bases の状態別グループで見せる |
| Buttons（shabegom/buttons） | 不採用 | 最終リリース 0.9.13（2025-08-26） | Meta Bind で代わりができる |
| Homepage（mirnovov/obsidian-homepage） | 候補（未採用） | 最新 4.6.0（2026-10-25）、stars 約 749（2026-12-16 確認） | 起動時に `agent/today.md` を開く |
| Commander（jsmorabito/obsidian-commander） | 候補（未採用） | 最新 0.7.3（2026-12-07）、stars 約 1,271（2026-12-16 確認） | リボンやモバイルのツールバーにコマンドを置く |

Homepage と Commander は、`today.md` のホーム画面化（[§7.7](#77-todaymd-をホーム画面にする)）と下記の配布設定（ブックマーク・ホットキー）でまず届くため、追加の依存を増やさない。実機で、起動のたびに `today.md` を開く手数や、スマホでのコマンドの呼び出しが実際に困ったときに採用を検討する。

**wizard が配布する設定**: 初期配置（wizard の Obsidian 選択、または `goalie.py vault setup --vault`）は、Vault の `.obsidian/` があるときだけ次を補う。どの項目も**既存の設定を優先**し、同じ ID・名前・キー・パスがあれば書き換えない。プラグインのフォルダが無い（未導入の）分は飛ばし、結果を「追加」「スキップ」として表示する。`system doctor` は同じ計算で不足を警告に出すだけで書き込まない。

| 対象 | 補う内容 |
|---|---|
| QuickAdd（`plugins/quickadd/data.json`） | 「依頼を書く」（ID `goalie-request`、`templates/依頼.md` から `requests/` へ）と「スレッドを始める」（ID `goalie-thread`、`templates/スレッド.md` から `threads/` へ）。種類 Template、コマンドとして登録、ファイル名 `{{DATE:YYYYMMDD-HHmm}} {{VALUE:件名}}`、作成後に開く。ID は固定で配るので、コマンド ID は `quickadd:choice:goalie-request` と `quickadd:choice:goalie-thread` になる |
| QuickAdd の抜粋依頼 | 「抜粋からCopilot Appに依頼」（ID `goalie-excerpt`、`templates/抜粋依頼.md` から `requests/` へ）。Template、コマンド登録、作成後に開く。ファイル名は `{{DATE:YYYYMMDD-HHmmss}} 抜粋 {{RANDOM:6}}`。フォルダの既定雛形にはしない |
| ホットキー（`hotkeys.json`） | 上の 3 つのコマンドに順に Mod+Alt+R、Mod+Alt+T、Mod+Alt+E。そのキーが既に使われていれば割り当てず、警告に出す。QuickAdd が無ければ飛ばす |
| Templater（`plugins/templater-obsidian/data.json`） | テンプレートフォルダ（未設定のときだけ `agent/templates`）と、`requests/`・`threads/` へのフォルダ別テンプレートの割当。**ファイル作成時の自動実行は有効にしない**（他のフォルダの動きを変えないため。QuickAdd 経由なら自動実行なしで式が埋まる） |
| プロパティ型（`types.json`） | 日時（`updated_at` など）、チェックボックス（`seen`・`pinned`・`submit`・`followup`）、数値（`revision`・`handled_seq`・旧ノート用の `submit_seq` など）。未定義の名前だけ |
| ブックマーク（`bookmarks.json`） | 「今日（goalie）」（`today.md`）と「判定待ち（goalie）」（`ideas.base`） |

**プラグインが無い場合の動き**: Bases はコア機能なので一覧は常に使える。Meta Bind が無ければボタンの代わりに Obsidian のプロパティ欄で `decision` を選ぶ。スレッドは `submit` にチェックを入れて送信し、`seen` で既読にできる。Templater・QuickAdd が無ければ、`templates/` のノートを複製して `request_id` を手で埋める。どの場合も、goalie が読むのは frontmatter の値だけなので、判定と依頼の意味は変わらない。

プラグインの値は採用時点のもの。年に 1 回、または不具合が出たときに同じ観点で見直し、保守が止まったものは代わりの手段（プロパティ欄での直接編集）に戻す。

## 7. 使い勝手を担保する決まり

### 7.1 一覧の見た目（Bases）

- `requests.base` と `threads.base` に、表ビュー「確認待ち」（確認待ち、完了・失敗の未確認、未読の返信）と「エージェントの番」（受付・送信待ち・実行中）を置く。ホームはこの 2 つを埋め込む。判定待ちの提案は「今日」の「決めること」に並ぶので、ここには重ねない。
- `ideas.base`: 表ビュー「判定待ち」は `status` が `判定待ち` / `理由待ち` / `衝突` のものだけを受付の古い順（待たせている順）に出す。列は 名前・表示・受付から（`date(received_at).relative()`、例「3 日前」）・リスク・最終更新。受付の日時そのものは相対時間に置き換え、理由（`why`）はノートを開いて見る。並べ替えは引き続き `received_at` で行う。表ビュー「状態別」は `status` でグループにし、承認から完了までの流れを 1 画面で見せる（かんばんの代わり）。
- `requests.base`: 自分の依頼を `status` 別に出す。列は 名前・表示・進捗（`progress`）・状態変更から（`date(status_at).relative()`）・振り先。`progress` と `status_at` は提出後に goalie が足す欄なので、下書きの間は空になる。
- 3 つの一覧の「表示」列は同じ式で、更新が止まっているものを `⚠ 状況未確認` と出す（§5.4。記号を前に置いて、列を流し読みしても目に入るようにする）。
- 列は題・状態・要約・日時の 4 つ前後に絞る。理由や出典はノートを開いて見る。上の変更でも 1 ビューの列は名前を含めて 5 つまでにし、列を足したときは同じ意味の列（日時と最終更新、受付日時と相対時間）を外して数を保った。
- 定義は wizard が配る雛形（[tools/goalie/setup_assets/obsidian-agent/](../../../tools/goalie/setup_assets/obsidian-agent/)）の `.base` ファイル。Dataview で同じ一覧を出す例も任意の代替として [§9](#9-dataview-を使う場合任意) に載せる。

### 7.2 ボタンの押しやすさと誤操作の防止

- 主ボタンは「承認する」の 1 つだけにする（Meta Bind の `style: primary`）。「却下する」は既定の見た目にする。
- 「却下する」は理由の入力欄の**直後**に置く。理由が空のまま押しても goalie は取り込まず `理由待ち` にする（[§5.2](#52-obsidian-で判定する取り込み) の 5）ので、うっかり押しても却下は確定しない。
- 承認と却下を同じ行に並べない（隣り合った誤タップを防ぐ）。押した後に取り込まれるまでは「判定を取り消す」で戻せる。
- スマホでもタップしやすいように、ボタンはインラインではなくコードブロックのボタン（1 行に 1 つ、行の高さがある）にする。タップ領域をさらに広げる CSS スニペットは、Meta Bind が描くボタンの要素を実機で確かめてから決める（[§11](#11-未確認のこと)）。
- 状態は `VIEW[{status}]` で表示し、編集できる入力欄にしない（状態は goalie の持ち分）。判定パネルでは状態・自分の判定（`VIEW[{decision}]`）・規模・リスク・推奨・最終更新をコールアウト 1 つにまとめ、ボタンより上で一目で分かるようにする。
- 判定パネルに「読んだ」（`INPUT[toggle:seen]`）と「優先」（`INPUT[toggle:pinned]`）を置く。Meta Bind が無くても、プロパティを `true` にすれば同じ。

### 7.3 スマホで見る

- Obsidian Sync などの同期が使える環境では、スマホの Obsidian でも一覧・判定・依頼が同じように使える（任意）。
- 同期が使えない環境では、**Teams の通知とクイック承認がスマホの口**になる。スマホから Obsidian のノートを開けることは前提にしない。

### 7.4 Teams の通知からノートへ

- 提案と結果の通知 JSON に、任意の項目 `note` を足す: `{"vault": "<Vault 名>", "path": "agent/ideas/p123 計画を確認する.md", "uri": "obsidian://open?vault=<URL エンコード>&file=<URL エンコードした Vault 相対パス>"}`。
  - 既存の `proposal_hash` の計算対象には入れない。追加の項目なので `version` は 1 のまま。Power Automate の JSON 解析のスキーマには任意項目として足す。
- [Power Automate のカード例](obsidian-frontend/note-card.json)は、JSON 解析ステップ名が `Parse_JSON` で、`note.uri` が `obsidian://open?` から始まる場合だけ使う。カードには「Obsidian で開く」（`uri`）と、開けない環境向けに**ノートのパスを文字で**併記する。
- ノートの名前を人が変えた場合、通知の `path` は書き出し時点のものになる。開けなければ Obsidian の検索で `proposal_id` を探す、と案内に書く。

### 7.5 依頼を出す

- QuickAdd の「依頼を書く」をコマンドパレットとホットキーに登録する。スマホではモバイルのツールバーに置く。
- 聞くのは件名だけにする。振り先（`target`）は既定で空にして、必要なときだけノートのプロパティで選ぶ。
- 依頼ノートの上部に「送る」ボタンと「続きを頼む」ボタンを置く。「続きを頼む」は完了した依頼でだけ見せたいが、Meta Bind のボタンには条件で表示を切り替える機能が無く、JavaScript（Meta Bind の JS 実行や Dataview JS）に頼ることになるので採らない。代わりにボタンの直前の 1 行で「状態が完了になってから押す」ことを明示する。完了前に押しても goalie は完了するまで続きの下書きを作らず、失敗した依頼では作らない（[§4.4](#44-依頼ノート)）。

### 7.6 弱いところと対策

**会話の往復に時間がかかる。** 必要に応じて Teams の完了通知を併用する。急ぎの相談には [§5.5](#55-依頼を出す) の Kiro CLI を使う。

**実行状況の表示が遅れる。** 表示は §5.4 に従う。最終更新時刻は、人の編集や変更のない巡回では更新しない。

- **受付** のままで、受付後最初の CRON 実行予定時刻より前なら、拾い上げ待ち。予定時刻を過ぎても変わらなければ、CRON の実行履歴と待ち行列を確認する。
- **状況未確認** なら、`updated_at` と `## 経過` を仕事の記録と照合する。記録だけが進んでいればノートへの反映遅れを疑い、記録も途切れていれば仕事が停止していないか確認する。

**プラグインに依存する。** [§6](#6-プラグインの選定) の選定基準と確認日（2026-12-15）を参照する。プラグインが使えなくなったら、人の欄は frontmatter で直接編集する。依頼はテンプレートを手動で複製し、テンプレート式を固有の `request_id` と作成日時（`created`・`updated_at`）に置き換え、カーソル用の式を消して本文を書く。一覧はコア機能の Bases で引き続き見られる。

**書き込みが競合する。** 判定・依頼本文・メモは人が、状態・結果は goalie が書く。`## 経過` には goalie だけが日時と署名 `[goalie]` を付けて追記する。採否は判定台帳（§1 の採否台帳）を正本とし、ノートと食い違ったら [§4.1](#41-持ち主の規約競合しないための決まり) の手順で goalie が自分の欄を復元する。

### 7.7 today.md をホーム画面にする

`today.md` を、開けば「いま見るもの」と「始める操作」がそろう 1 枚にする。ブックマーク「今日（goalie）」（§6 の配布設定）から開く。判断カード・候補・承認・結果は先頭の「決めること」に表示し、その下に次の既存ホームの内容を残す。ウィザードは既存の `today.md` を上書きしない。

1. ボタン「依頼を書く」「スレッドを始める」（Meta Bind の `type: command` で `quickadd:choice:goalie-request` / `quickadd:choice:goalie-thread` を呼ぶ）。主ボタンは「依頼を書く」の 1 つ。QuickAdd が無いとボタンは効かないだけなので、その旨を 1 行だけ添える。
2. `## 確認待ち` — 依頼とスレッドの「確認待ち」の表
3. 「進行中」（畳んだコールアウト） — 依頼とスレッドの「エージェントの番」の表
4. 「今週の期限」（畳んだコールアウト） — Tasks のクエリ（7 日以内の期限）
5. 依頼・スレッド・提案の一覧へのリンク

埋め込みとリンクは `agent/` 付きのパスで書く。初期配置で `agent/` が実際のフォルダ名に置き換わり、Vault のほかの場所に同じ名前の `.base` があっても取り違えない。

**埋め込みの取捨**　判断は先頭の「決めること」、返信と依頼の結果の確認は「確認待ち」で進められる。「判定待ち」と「スレッドの未読」の個別の埋め込みは省く。同じ行が 2 回並ばないよう、重なる埋め込みは外す。

- 提案の一覧は「決めること」と、依頼の全件は「確認待ち」と重なるのでリンクだけにする。

## 8. 雛形と例のノート

一覧と雛形の正本は [tools/goalie/setup_assets/obsidian-agent/](../../../tools/goalie/setup_assets/obsidian-agent/) に置き、wizard（初期配置）はここから Vault の `agent/` へ配る。ノートの例は [obsidian-frontend/agent/](obsidian-frontend/agent/) に置く。雛形と例を Vault の `agent/` にコピーすれば見た目を試せる。例のスレッドは送信済みなので動作中の Vault にコピーしないこと。wizard は例のノートを配らない。

**雛形**（`tools/goalie/setup_assets/obsidian-agent/`）

| ファイル | 内容 |
|---|---|
| [`ideas.base`](../../../tools/goalie/setup_assets/obsidian-agent/ideas.base) | アイデア（判定待ち・状態別） |
| [`requests.base`](../../../tools/goalie/setup_assets/obsidian-agent/requests.base) | 依頼の一覧 |
| [`threads.base`](../../../tools/goalie/setup_assets/obsidian-agent/threads.base) | スレッドの一覧（確認待ち・エージェントの番・未読・動いているもの・すべて）（§12） |
| `agent/today.md` | ホーム画面。依頼・スレッドを始めるボタン、決めること（判断カード）、確認待ち・エージェントの番の埋め込み、一覧へのリンク、期限（Tasks）（§7.7） |
| [`templates/依頼.md`](../../../tools/goalie/setup_assets/obsidian-agent/templates/依頼.md) | 依頼ノートの Templater テンプレート（優先の `pinned: false` を含む） |
| [`templates/回答.md`](../../../tools/goalie/setup_assets/obsidian-agent/templates/回答.md) | 確認事項への回答（通常は goalie が回答下書きを自動作成する。手動で作る場合の雛形）。親の request_id を指定し、requests/ に置く |
| [`templates/判定.md`](../../../tools/goalie/setup_assets/obsidian-agent/templates/判定.md) | 提案作成時だけ挿入するパネル（状態のコールアウト、読んだ・優先、承認・却下・取り消し） |
| [`templates/スレッド.md`](../../../tools/goalie/setup_assets/obsidian-agent/templates/スレッド.md) | スレッドノートの Templater テンプレート（§12） |

**例のノート**（`obsidian-frontend/agent/`）

| ファイル | 内容 |
|---|---|
| [`ideas/p123 計画を確認する.md`](obsidian-frontend/agent/ideas/p123%20計画を確認する.md) | goalie が作る提案ノートの例（`templates/判定.md` と同じ判定パネル付き） |
| [`events/2026-12/20261215-0905 手順書の確認.md`](obsidian-frontend/agent/events/2026-12/20261215-0905%20手順書の確認.md) | 結果の通知ノートの例 |
| [`events/2026-12/20261219-1005 出来事 3f2a9c1d0b7e.md`](obsidian-frontend/agent/events/2026-12/20261219-1005%20出来事%203f2a9c1d0b7e.md) | 以前の出来事ノートの例（新しくは作らない。チェックは引き続き取り込む） |
| [`threads/20261215-1000 売上報告の数字を確かめる.md`](obsidian-frontend/agent/threads/20261215-1000%20売上報告の数字を確かめる.md) | 1 往復目の返信と 2 往復目の実行中を含むスレッドノートの例。`use:` の指示を含む（§12・§13） |

wizard は一覧と雛形のほかに、QuickAdd の抜粋依頼（§6）と次の 2 件を（導入済みで、同じ ID・名前が無いときだけ）配る（§6 の配布設定）。手で設定するときも同じ値にすれば、`today.md` のボタンとホットキーがそのまま効く。

| 項目 | 依頼を書く | スレッドを始める |
|---|---|---|
| ID（コマンド ID） | `goalie-request`（`quickadd:choice:goalie-request`） | `goalie-thread`（`quickadd:choice:goalie-thread`） |
| 種類 | Template | Template |
| テンプレート | `agent/templates/依頼.md` | `agent/templates/スレッド.md` |
| フォルダ | `agent/requests` | `agent/threads` |
| ファイル名 | `{{DATE:YYYYMMDD-HHmm}} {{VALUE:件名}}` | 同左 |
| コマンドとして登録 | 有効 | 有効 |
| 作成後に開く | 有効（新しいタブ） | 有効（新しいタブ） |
| ホットキー | Mod+Alt+R（空いているときだけ） | Mod+Alt+T（空いているときだけ） |

### 選択範囲からの依頼

[QuickAdd のインラインスクリプト](https://quickadd.obsidian.guide/docs/InlineScripts/) は新しいノートを開く前に動くため、編集中のノートの選択範囲をそのまま取り出せる。未選択なら現在の見出しの範囲に限る。リンク先・他のタブは読まない。引用は通常の依頼ノートの「参考資料」に置き、「依頼」だけをツール指示の判定に使う。送信は本人が行い、既存の採否・実行キューを通す。結果も同じノートに戻る。[操作手順](../../../tools/goalie/README.md#ローカル-vault-で判定依頼相談する)

実行の主役は Copilot App。Kiro は設定済みの任意の経路に限る。Kiro Bridge・Terminal Launcher・専用の常駐 API・新しい AI プラグインへの依存は増やさない。

## 9. Dataview を使う場合（任意）

Bases で足りるので必須にしない。Dataview を入れている人向けの同等のクエリ:

````markdown
```dataview
TABLE status AS "状態", why AS "理由", received_at AS "受付", updated_at AS "最終更新"
FROM "agent/ideas"
WHERE status = "判定待ち" OR status = "理由待ち" OR status = "衝突"
SORT received_at ASC
```
````

## 10. 実装の段階

| 段階 | すること | 既存への影響 |
|---|---|---|
| Phase 1 | 提案ノートの書き出し（[§5.1](#51-提案を書き出す)）、`ideas.base` の雛形、frontmatter の判定の読み取りと既存 `import-decisions` による取り込み（[§5.2](#52-obsidian-で判定する取り込み)）、Teams の判定のノートへの反映（[§5.3](#53-teams-で判定した場合)）。プラグインなしで成り立つことをテストで確かめる | `import-decisions` に取り込み元の引数と版の照合を足す。毎分の Dagu 例に書き出しと取り込みのステップを足す |
| Phase 2 | 通知ノート（結果・詰まり・期限）、Meta Bind の判定パネル、状態の追従（[§5.4](#54-状態の追従)）、通知 JSON への `note`（[§7.4](#74-teams-の通知からノートへ)） | Power Automate のカードに「Obsidian で開く」とパスを足す |
| Phase 3 | 依頼ノート（QuickAdd・Templater）からの提出、確認事項と回答の照合、結果の書き戻し、続き依頼（[§5.5](#55-依頼を出す)） | 提出の記録を既存の提出台帳と同じ規則で持つ |
| Phase 4 | 設定ウィザードで `agent/` の雛形（`.base`、テンプレート、`today.md`）を置き、`doctor` で Vault の書き込み権限と雛形の有無を点検する。`today.md` の Tasks 連携 | ウィザードの確認画面は「Obsidian／使うvault」に含め、項目を増やさない |

Phase 1 の受け入れ条件には、§11 の事前検証を実装後にも再現し、全項目を満たすことを含める。

各段階で、Vault を使わない構成（Teams だけ）の動きが変わらないことを確かめる。

スレッド（§12）は Phase 3 の提出の仕組みに載せ、段階 C1〜C3 で進める。ツール指示（§13）は段階 T1〜T3 で進め、T1 は Phase 3 と並べて入れられる（Teams の依頼にも効くので Vault に依存しない）。段階の中身はそれぞれの詳細に書く。

## 11. 未確認のこと

**合成 Vault での自動検証**

[プラグインを使わないテスト](../../../tools/goalie/test/test_obsidian_frontend.py) で、別プロセスによる再読込とダミーの完了検査を含めて以下を再現する。実機の編集競合は別途確認する。

同期を無効にした専用テスト Vault とテスト用のローカル台帳を使い、プラグインなしで次の手順を手動で試す。

1. ダミー依頼 1 件を「提案 → 承認 → 実行 → 結果」まで通す。承認の記録直後、実行前に goalie を再起動し、承認が残り、仕事が 1 回だけ実行されて結果を確認できることを確かめる。
2. 同じ判断を再読込し、採否の記録も仕事も増えないことを確かめる。
3. 同じ提案を改訂して旧版への承認を入力し、新版が未承認のまま実行されないことを確かめる。

**その他の未確認事項**

- 実機の Obsidian での表示: Bases のカード・表・グループ表示、Meta Bind のボタンと入力欄の見た目、スマホでのタップ領域。雛形の `.base` は構文を確かめただけで、実機では開いていない。
- 提案の改訂で新しい版のノート（`r2`）ができたとき、旧版に付けた優先の印は引き継がれない。
- `today.md` の実機表示: `.base` のビュー埋め込み（`![[agent/requests.base#確認待ち]]`）が並んだときの見た目と高さ、Meta Bind の `type: command` ボタンから QuickAdd の choice が呼べるか、相対時間の式（`date(...).relative()`）の表示（日本語になるか、表示の粒度）。判定パネルのコールアウト内で `VIEW` が描かれるか。
- 会社環境でのプラグインの入手: プロキシ越しにコミュニティプラグインの一覧から入れられるか。入れられない場合に、リリースの `main.js`・`manifest.json`・`styles.css` を `.obsidian/plugins/<id>/` に手で置く手順が社内の規則で許されるか。
- Teams 内での `obsidian://` URI: デスクトップ版・Web 版・スマホ版の Teams で、カードのリンクから Obsidian が開くか。開かない場合はパスの併記だけになる。
- 同時書き込み: Obsidian がノートを開いている間に goalie が書き換えたとき、エディタが再読み込みして人の未保存の入力を失わないか。Meta Bind・プロパティ欄の保存と goalie の書き換えが重なったときの実際の動き（[§4.1](#41-持ち主の規約競合しないための決まり) の 4 で回復できるか）。
- Dagu を Windows サービスで動かす構成で、サービスの実行ユーザーが Vault に書き込めるか（Obsidian の CLI は使わず、ファイルを直接読み書きする前提）。
- スレッドとツール指示に固有の未確認事項は、それぞれ [チャットの詳細 §8](obsidian-frontend/chat.md#8-未確認のこと) と [ツール指示の詳細 §8](obsidian-frontend/tool-directives.md#8-未確認のこと) に書く。

## 12. Obsidian でチャットする（非同期）

詳細: [obsidian-frontend/chat.md](obsidian-frontend/chat.md)

**推奨: スレッド 1 件 = ノート 1 枚。** `agent/threads/` に 1 話題 1 枚のスレッドノートを置き、人の発言ブロック（`### 人`）とエージェントの返信ブロック（`### エージェント … [goalie]`）が交互に下へ伸びる。返事は数分〜数十分後に返る前提で、即時応答は狙わない（§1）。

| 案 | 判定 | 理由 |
|---|---|---|
| スレッドノート（1 話題 1 枚） | **推奨** | 文脈が 1 枚にまとまる。「何番目の発言か + 中身のハッシュ」で新しい発言を特定でき、二重処理を防げる。§4.1 の持ち主の規約と楽観的な書き込みがそのまま使える。Bases で一覧でき、通知のリンク先が 1 枚に決まる |
| デイリーノートへの追記 | 不採用 | 話題が日をまたぐと文脈が割れ、1 枚に複数の話題が混ざる。人が日々書き換えるノートに goalie が書くので競合が増える |
| Canvas | 不採用 | JSON の別々の位置を人と goalie が書き換える。Bases で一覧にできず、スマホで入力しにくい |
| プラグインのチャットビュー（LLM 直結） | 本線にしない | goalie のキュー・承認・台帳・フックを迂回する（下記） |
| 依頼ノート + 続き依頼（§5.5） | 併用 | 結果を 1 回受け取れば終わる仕事は依頼ノート、往復しながら詰める相談はスレッド |

**ノート**: `note_type: goalie-thread`。人の欄は `target`・`lane`（`自動` / `高速` / `通常`）、人と goalie が共有する欄は `submit`・`seen`、goalie の欄は `status`（`下書き` / `送信待ち` / `実行中` / `確認待ち` / `完了` / `失敗`）・`status_at`・`updated_at`・`handled_seq`・`turn`・`progress`・`replied_at`・`seen_at`・`job`。

- **送信**はプロパティの `submit` にチェックを入れる。既読にするには `seen` にチェックを入れる。任意の Meta Bind ボタンでも同じ操作ができる。goalie は受付番号を台帳に保存してから `submit` を外す。実行中の送信はチェックを残して返信後の次の巡回で受け付ける。既読操作は実行中でも `seen_at` に現在時刻を記録して `seen` を外す。
- **新規スレッド**は QuickAdd の「相談する」（ホットキー・スマホのツールバー）で、Templater のテンプレートから作る。
- **一覧**は `threads.base`（未読 = `replied_at` が `seen_at` より新しい、動いているもの、すべて）。
- **Teams 通知**は返信の追記と `確認待ち` のときに出し、§7.4 と同じ `note`（`obsidian://` の URI とパス）を付ける。

**流れ**: Dagu が毎分起動する `goalie vault import` が `agent/threads/` のノートを直接読む → goalie が `submit: true` のノートを読み、未処理の `### 人` ブロックを今回の発言とする（番号とハッシュをハブの `.goalie/threads/<thread_id>.json` に記録し、提出の ID を `<thread_id>-t<往復番号>` に決めうちして二重処理を防ぐ）→ ツール指示を検証して（§13）受け箱に job を出す（スレッドの**写し**を添える）→ フォルダセッションが写しを読み、返信を終わりの `job report` として返す → goalie が返信ブロックを末尾に追記し、`status: 完了` に戻す → Teams 通知（任意）。

- フォルダセッションは Vault に直接書かない。書くのは goalie だけにする（goalie のフックの書き込み範囲を Vault に広げないため。追記の位置と楽観的な書き込みを 1 か所で守るため）。
- goalie は人の発言を書き換えない。送った後に書き換えられた発言は再送せず、次の返信の経過で知らせる。
- **進捗**は、節目（受け付け・拾い上げ・マシンの遷移・返信）ごとに frontmatter の `progress` 1 行と `updated_at` を書き換える範囲で採用する。`送信待ち` / `実行中` のまま最終更新が古ければ「状況未確認」と表示する（§5.4）。本文への逐次追記（疑似ストリーミング）は、§11 の同時書き込みの検証が済むまで採らない。

**レーン**:

| | 高速レーン | 通常レーン |
|---|---|---|
| 実行先 | Kiro CLI（goalie が非対話で起動。既存の実行先切替の Kiro 工程として出す） | Copilot アプリの自動実行（CRON） |
| 向くもの | 読むだけで済む短い質問・判断の相談 | 調べて書く、ファイルを作る・直す、マシン・スキルを使う |
| 条件 | `lane: 自動` で、ツール指示が無い・400 字以下・添付が無い・Kiro の予算（`engine_switch.kiro` と zero-token ゲート）が足りる | それ以外。高速レーンが使えないときの戻り先 |

その場で返事が要る判断は、これまでどおり人が Kiro CLI を直接開いて対話する。高速レーンは「数分待てる短い質問」を CRON 待ちから外すためのもので、1 往復 1 回だけ Kiro を使う（再試行しない）。

**LLM 直結のチャットプラグイン（Copilot for Obsidian など）を本線にしない。** goalie のキュー・承認ポリシー・採否台帳・フック・作法フックをすべて迂回し、送った内容と返信が台帳に残らない。会社環境で使えるのは Copilot アプリと Kiro CLI だけで、外部の LLM API に Vault の中身を送る経路を増やさない。振り先のフォルダ・スキル・ステートマシンも使えない。使う場合も**下書きと調べ物の補助**に限り、出力は人が自分の発言ブロックに書き写してから送る。プラグインに `agent/` のノートを書かせない。

## 13. ツール指示に確実に従わせ、学習する

詳細: [obsidian-frontend/tool-directives.md](obsidian-frontend/tool-directives.md)

依頼文を渡すだけでは、スキル・ステートマシン・CLI を使うべき場面で使わなかったり、似た別のものを使ったりする。作法フック（hookpack）はナレッジの検索と依頼が指名したマシン（`job run --machine`）を確かめられるが、人が本文で「〇〇を使って」と書いた指示はモデルの判断に任されている。これを次の 5 つで閉じる。

| | 決めたこと |
|---|---|
| (a) 受け取り方 | スレッドの発言・依頼の本文・Teams の依頼で、行頭の `use: <名前>`（必須）/ `prefer: <名前>`（合えば使う）を読む。引用とコードブロックの中は読まない。自然文の「〇〇を使って」「〇〇を回して」も、目録の名前・別名と一致すればトークンを使わずに拾う。goalie が job の項目 `tool_directives` に構造化し、受け付けた解釈を `progress` や `## 経過` に書いて人に見せる。目録に無い・複数に当たるときは**実行前に `確認待ち`** にし、代わりのものを勝手に使わない |
| (b) 実行の強制 | 作法フックの開始時注入（2KB 以内）と依頼文の先頭に、指示されたツールと使い方の参照を入れる。マシンの指示は既存の `--machine` に写して S2・E3・E4 を効かせる。スキル・CLI には規則 T1（使う前の書き込みを止める）・T2（証拠の無い `finish --status ok` を止める）を足す（quiet で開始）。証拠（コマンドと終了コード・出力の先頭と末尾、マシンの通ったステート、生成物の SHA-256、差分）を `.copilot-jobs/evidence/<job_id>/` に残す。証拠が無ければ完了にせず、1 回だけ再試行し、だめなら人に返す |
| (c) ツール目録 | ハブの `.copilot-jobs/tool-catalog.json` を `system targets sync` が既存の登録簿から生成する（マシン = ルーティング索引と業務係の `.statemachine/`、スキル = `skill-registry.json` と `routines.skills_dirs`、CLI = `policy.json` の `commands`）。別名・トリガー語句は人の持ち分の `tool-catalog.local.json` に置く。新しい登録簿や許可は作らない |
| (d) 学習ループ | 指示ごとの成否をハブの `.goalie/tool-directives.jsonl`（正本）に記録し、使い方の知見はナレッジ（`put` / `search`）に、繰り返しの観察は `meta/log.md` に残して `distill` の入力にする。Discovery が別名・トリガー・ルーチン化・改善を提案として `agent/ideas/` に出し、人が承認したものだけを反映する（昇格は人の確認つき）。次の依頼では「前回は〇〇で成功（3/3）」を 1 行だけ示し、指示に自動で格上げしない |
| (e) 安全側 | 指示は権限を増やさない。許可レベルは既存の `commands.level`・`routines.write_skills`・業務係の承認から来て、目録の上書きは厳しくする向きだけ。`ask` のツールは既存の承認の経路に乗せ、「`use:` と書いた」ことを承認とみなさない。goalie のフックの許可リストと fail-closed はそのまま。`（試運転）` 指定はマシンの試運転モードか登録済みのドライラン引数でだけ動かし、手段が無ければ `確認待ち` にする |

**段階**: T1（明示記法・目録・存在検証・`確認待ち`・依頼文への注入・報告の `ツール:` 行の確認）→ T2（作法フックの T1・T2 規則と注入、証拠の保存、成否の台帳、次回の提案表示）→ T3（自然文からの抽出、Discovery の提案、試運転）。T1 は作法フックが無くても成り立つ。hookpack のランタイムが Kiro に未対応のため、ツール指示のある発言は高速レーン（Kiro）に回さない。

**未確認**: スクリプトを持たないスキルの使用を観測できるか、Copilot アプリのフック入力に MCP ツールの名前と引数が来るか、自然文抽出の取り違えの量、注入の 2KB に収まらない場合の削り方、証拠に含まれる秘密情報の伏せ方。
