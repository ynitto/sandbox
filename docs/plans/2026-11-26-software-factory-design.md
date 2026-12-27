# 社内ソフトウェアファクトリーの設計

> 作成 2026-11-26 ／ 状態：設計案  
> 2026-11-27: ファクトリーの対象を GitHub から社内のセルフホスト GitLab へ訂正。  
> 2026-11-27: GitLab への問い合わせを change-watch にまとめる構成（§8.1）を追加。  
> 本書は sandbox リポジトリ（GitHub）で管理し、本書の変更も GitHub の PR で扱う。  
> 導入手順は [ソフトウェアファクトリーの導入手順](./2026-11-26-software-factory-introduction.md) を参照。

## TL;DR

- GitLab Issues の `factory` を入口に、ローカル PC の Dagu が factory-controller を定期実行する。Copilot アプリへの実装・レビュー依頼は goalie job で渡す。
- GitLab CI パイプラインが成功した MR の差分だけをローカル PC で AI レビューする。マージは人が判断する。
- 現在状態は GitLab のラベル、遷移履歴と二重投入防止の記録は `journal.jsonl` に残す。初期運用は 1 リポジトリ、低リスクな Issue、同時実行 1 件から始める。

## 1. 背景と定義

ソフトウェアファクトリーとは「チケット・MR・スケジュールを入力として、マージ済みのコードを生産するエージェントの仕組み」。Matt Pocock の用語集を社内環境向けに具体化し、繰り返し行う仕事をタスク、その一回の実行を run と呼ぶ。[software-factory 用語集](https://github.com/mattpocock/skills/blob/5863806dd4e15c63174bee4e7515a4256792ecfa/skills/in-progress/software-factory/SKILL.md)

各 run は人の介入を待たずに終わる。人の修正やマージは後続のポーリングで検出する。実行環境は使い捨てとし、業務状態はチケットトラッカー・Git ホスト・オーケストレーター（controller のジャーナルを含む）にのみ残す。アプリで開くクローンは再利用できる作業場所とし、run ごとの作業状態・入力ファイルは結果確定後に片付ける。既製のサービスを使い、ファクトリー固有の仕事はタスク定義に表す。

## 2. 前提と制約

- Git ホストとチケットトラッカーは社内のセルフホスト GitLab、CI は GitLab CI。既定ブランチを保護ブランチ（Protected branches）とし、MR のマージ条件に「Pipelines must succeed」を設定する。マージは人が行い、自動マージは使わない。
- Dagu と factory-controller はローカル PC で動き、社内プロキシ経由で GitLab REST API v4 をポーリングする。
- ランナーはローカル PC の Copilot デスクトップアプリ。goalie job の受け箱を使う。AI レビューの差分解析もこの PC で行い、GitLab CI のジョブには含めない。Kiro CLI は将来の代替候補。
- sandbox（GitHub）の PR #1123（goalie 統合）はマージ済みで、`tools/goalie/` は main に存在する。残る未検証範囲は実 GitLab・実 Copilot アプリ・実 Dagu での動作のみ。factory-controller とその資産は本書で定義する実装予定の構成。

## 3. 構成（パーツ割り当て）

| パーツ | 担当 |
| --- | --- |
| チケットトラッカー | GitLab Issues。人が `factory` を付けて対象を指定 |
| チケットソース | 初期は手動起票のみ |
| Git ホスト | GitLab。作業ブランチと MR を保存 |
| CI | GitLab CI。MR パイプラインでテストなどの検証を実行 |
| オーケストレーター | Dagu が周期を管理し、factory-controller が対象と遷移を判定 |
| ランナー | Copilot アプリ。goalie job で依頼と結果を受け渡す |
| オブザーバビリティ | DB を持たず、Issue・MR・CI の状態とジャーナルから `factory.py status` が算出 |

## 4. 全体図

```mermaid
flowchart TB
    subgraph HUMAN["人"]
        ISSUE["起票・対象指定 / GitLab Issues"]
        MERGE["レビュー確認・マージ / GitLab MR"]
    end
    subgraph GITLAB["GitLab"]
        TRACKER["Issue とラベル / GitLab Issues"]
        MR["ドラフト MR・作業ブランチ / GitLab MR"]
        CI["MR パイプライン / GitLab CI"]
    end
    subgraph LOCAL["ローカル PC — Dagu / factory-controller"]
        DAG["周期実行 / factory-poll.example.yaml"]
        POLL["照合・投入・反映 / factory.py poll"]
        JOURNAL["履歴・照会 / journal.jsonl・factory.py status"]
        GOALIE["依頼と結果 / goalie.py job run"]
    end
    subgraph APP["ローカル PC — Copilot アプリ"]
        BOX["受け箱 / .copilot-jobs/"]
        IMPL["実装 / tasks/implement.md"]
        REVIEW["差分ファイルのレビュー / tasks/review.md"]
    end
    ISSUE --> TRACKER
    DAG --> POLL
    TRACKER -->|プロキシ経由で取得| POLL
    POLL -->|ラベル・結果を反映| TRACKER
    POLL --> JOURNAL
    POLL --> GOALIE
    GOALIE <-->|受け渡し| BOX
    BOX --> IMPL
    BOX --> REVIEW
    IMPL --> MR
    MR --> CI
    CI -->|最新のパイプライン状態| POLL
    POLL -->|レビュー結果を投稿| MR
    MR --> MERGE
    MERGE -->|マージ・Issue クローズ| TRACKER
```

## 5. 状態遷移設計

Issue の `factory` は人が付ける対象ラベル。controller が付け替える進捗ラベルは原則 1 個とする。MR の `factory` はファクトリーが作ったことを示す印で、進捗ラベルは Issue にだけ付ける。CI 待ちと人のマージ待ちはそれぞれ `factory:mr-open` と `factory:reviewed` のまま、MR とパイプラインの状況で判別する。

| 遷移元 | きっかけ | 遷移先 | 誰が動かすか |
| --- | --- | --- | --- |
| 未指定 | 開いている Issue に `factory` を付ける | 実装待ち | 人 |
| 実装待ち | 投入枠を確保して依頼を出す | `factory:implementing` | controller |
| `factory:implementing` | 指定ブランチ・Issue リンク・`factory` が揃ったドラフト MR を確認 | `factory:mr-open`、CI 待ち | controller |
| `factory:mr-open` | MR の最新コミットに対する GitLab CI パイプラインが成功し、レビューが有効 | `factory:in-review` | controller |
| `factory:in-review` | 同じリビジョンのレビュー結果を MR に報告し、重大な指摘がない | `factory:reviewed`、人のマージ待ち | controller |
| `factory:reviewed`、またはレビューの重大指摘で `factory:failed` | 未解決の job がなく、修正コミットでレビュー対象のリビジョンが変わる | `factory:mr-open`、CI 待ち | controller |
| 人のマージ待ち | ドラフト解除、必要な確認と承認、マージ | マージ済み・Issue クローズ | 人。Issue は既定ブランチへのマージ時のクローズリンクでも閉じる |
| 実装中・レビュー中 | job 終了コード 3。依頼は取り下げ済み | 実装待ち・CI 確認待ちに戻り、次の poll で再判定 | controller |
| 実行中・CI 待ち | 依頼失敗、終了コード 4、CI 失敗、重大な指摘など | `factory:failed` | controller が理由をコメントとジャーナルに記録 |

コード 2 はコントローラーの設定エラーとして扱い、新規投入を保留して人に通知する。レビュー中にリビジョンが変わった場合は古い結果を採用せず、新しいリビジョンの CI 待ちへ戻す。現在状態の正は GitLab のラベル。遷移履歴と冪等性キーはジャーナルに残し、コメントは人への報告に使う。マージ済みとクローズ済みは GitLab の MR・Issue の状態で確認する。

## 6. タスク定義（Phase 1）

### 実装タスク

- 入力は Issue 本文・ラベルと対象リポジトリの作業フォルダ `<work_root>/<repo名>/`。controller は `tasks/implement.md` に Issue の内容をデータとして差し込み、UTF-8 の依頼ファイルを生成する。
- 成果物は `factory/issue-<Issue番号>` 上のコミットとドラフト MR。例は `factory/issue-123`。MR に `factory` と Issue を参照するクローズリンク（例 `Closes #123`）を付ける。job の成功報告を受けた後、controller が GitLab 上で成果物を確認して終了とする。
- アプリは変更・検証・ローカルコミットを行う。成功報告後、controller が検証済みの作業ブランチを push し、ドラフト MR を作る。作業ツリーが想定状態と違う場合や既存 MR と対応しない場合は上書きせず、確認が必要な理由を報告する。

```text
python goalie.py job run --dir <作業フォルダ> --prompt-file <実装依頼ファイル> --name factory-impl-<Issue番号> --timeout <job_timeout_sec>
```

### レビュータスク

controller は GitLab REST API v4 の `GET /projects/:id/merge_requests/:merge_request_iid/diffs` から差分を取得し、作業フォルダ内の一時ファイルに保存する。全ページを取得し、取得前後の MR リビジョンが同じことを確認する。差分が欠けている場合はレビューを保留する。`tasks/review.md` で、その差分ファイルだけを読み、リポジトリ全体の探索やコード変更を行わないよう明示する。Copilot アプリは結果を goalie に返し、controller が最新リビジョンとパイプラインの成功を再照合したうえで MR にレビューコメントを投稿する。[GitLab Merge Requests API](https://docs.gitlab.com/api/merge_requests/)

```text
python goalie.py job run --dir <作業フォルダ> --prompt-file <レビュー依頼ファイル> --name factory-review-<MR番号> --timeout <job_timeout_sec>
```

結果は対象リビジョン、結論、指摘の一覧とする。各指摘に「重要度｜差分のファイルと行｜根拠と推奨対応」を付ける。指摘がなければその旨を記載する。

| 重要度 | 扱い |
| --- | --- |
| 重大 | マージ前に直すべき。Phase 1 では人が対応し、修正後に CI とレビューをやり直す |
| 指摘 | 直すのが望ましい。対応するかは人が判断 |
| 提案 | 任意。今回の変更に含めるかは人が判断 |

### goalie job の結果

| 終了コード | controller の扱い |
| --- | --- |
| 0 | 成功報告。実装成果物またはレビュー結果を検証して反映 |
| 1 | アプリが失敗を報告。依頼内容の問題として `factory:failed` にし、理由を残す |
| 2 | 使い方の誤り。設定ミスとして controller が停止し、Dagu の失敗ログを通じて運用者に通知。修正までは新規投入を保留 |
| 3 | アプリが時間内に拾わず、依頼は取り下げ済み。次回 poll で条件を再判定して再投入可 |
| 4 | アプリが取りかかり、時間内に完了しなかった。依頼は残るため `factory:failed` にし、再投入せず人の確認を待つ |

同一作業フォルダでは 1 件ずつ処理される。並行させる場合は作業フォルダを分け、それぞれをアプリで開いて自動実行を用意する。詳細は [goalie README](../../tools/goalie/README.md) を参照。

## 7. ブレーキ（品質の担保）

1. **GitLab CI パイプライン。** MR の最新コミットに対するパイプラインが `success` になるまでレビューに進めない。「Pipelines must succeed」でパイプライン成功を MR のマージ条件にする。パイプラインが未作成・実行中、または結果が未取得なら待機。失敗は Phase 1 では `factory:failed`、Phase 2 以降は条件を満たす失敗だけ修正タスクへ回す。
2. **ローカル AI レビュー。** 差分だけを解析し、根拠と重要度を MR に残す。
3. **人のマージ判断。** 人がドラフトを解除し、差分と最新の CI・レビューを確認してマージする。

Start slow の初期対象は 1 リポジトリの文書修正など低リスクな Issue。強いブレーキを維持した状態で実運転を確かめる。

## 8. factory-controller の設計

`factory.py poll` は設定を検証し、プロキシ経由で GitLab REST API v4 を呼び出し、対象プロジェクトの Issue、MR、パイプラインの状態をポーリングする。API の `:id` には URL エンコードしたプロジェクトパスを使い、Issue と MR の番号にはプロジェクト内の `iid` を使う。現在状態とジャーナルを照合して遷移を判定し、goalie job を投入し、結果の回収・GitLab への反映・ラベル付け替え・ジャーナル記録を行って終了する。処理対象がなくてもサイクルの結果を記録する。`factory.py status` は読み取り専用で、現在のラベル、MR・CI の状態、直近の実行と保留理由を表示する。

作業ルート単位で OS の排他ロックを取り、Dagu と手動起動の重複を防ぐ。投入前に対象（リポジトリと Issue/MR 番号）×遷移×実行 ID を永続化する。さらに同じ対象・遷移・入力リビジョンに未解決または成功済みの実行があれば、新しい実行 ID でも投入を抑止する。コード 3 の記録がある場合は、次回 poll で条件を確認し、新しい実行 ID を割り当てられる。コード 4 や投入前後で中断して結果が不明な場合は、受け箱・既存ブランチ・MR を照合するまで再投入しない。コード 4 で残った依頼も同時実行枠と作業フォルダを占有する。

結果回収後に GitLab 書き込みが失敗した場合は、保存した成果物の参照と GitLab の現状を照合し、未反映の更新から再開する。MR は作業ブランチと Issue リンク、レビュー報告は対象リビジョンと実行 ID で重複を検出する。書き込み前には対象ラベルと MR の状態を再取得する。

ジャーナルは 1 行 1 JSON。時刻、リポジトリ、対象種別・番号、遷移、入力リビジョン、実行 ID、job 名、イベント、終了コード、理由、成果物の参照を記録する。トークン、依頼文、差分本文は記録しない。

```jsonl
{"at":"2026-11-26T09:00:00Z","repository":"internal-group/internal-repo","target_type":"issue","target":123,"transition":"implement","input_revision":"2026-11-26T08:55:00Z","run_id":"a1","job_name":"factory-impl-123","event":"job_finished","exit_code":3,"reason":"pickup_timeout","mr":null}
```

設定ファイル `tools/software-factory/factory.json` の例。

```json
{
  "gitlab_url": "https://gitlab.example.com",
  "repositories": ["internal-group/internal-repo"],
  "label": "factory",
  "poll_interval_sec": 300,
  "max_concurrent": 1,
  "work_root": "C:/work/factory",
  "goalie_py": "C:/tools/goalie/goalie.py",
  "job_timeout_sec": 7200,
  "review": {"enabled": true},
  "journal": "C:/work/factory/journal.jsonl"
}
```

| 項目 | 意味 |
| --- | --- |
| `gitlab_url` | 社内 GitLab のベース URL。REST API への接続時に `/api/v4` を付加する |
| `repositories` | GitLab プロジェクトパス（`group/project`）の配列 |
| `label` | 人が対象 Issue に付けるラベル。初期運用は `factory` |
| `poll_interval_sec` | Dagu の起動周期。既定 300 秒。変更時は DAG のスケジュールも合わせる |
| `max_concurrent` | 同時に流す実行の上限。初期値 1。同一作業フォルダは常に上限 1 |
| `work_root` | クローン置き場。作業フォルダは `<work_root>/<repo名>/`。同名リポジトリが衝突する構成は設定時に拒否 |
| `goalie_py` | 配置済みの `goalie.py` のパス |
| `job_timeout_sec` | goalie job の待ち時間。アプリ起動間隔と作業時間の和より長く取る |
| `review.enabled` | レビューの新規投入を有効にする |
| `journal` | `work_root` 配下の `journal.jsonl` のパス |

トークンは環境変数 `GITLAB_TOKEN`（`api` スコープ）からのみ読み取り、API には `PRIVATE-TOKEN` ヘッダーで渡す。トークンは `factory.json` には書かない。1 回の controller 実行で使うトークンは 1 つ。プロジェクトアクセストークンで対象を増やす場合は、プロジェクトごとに controller の配置先（`factory.json` を含む）、作業ルート、Dagu の実行環境を分ける。

### 8.1 GitLab への問い合わせを change-watch にまとめる

直接つなぐ構成では、poll（既定 5 分）ごとに Issue 一覧・MR 検索を取り直し、`factory:mr-open` の MR は 1 件につき MR 詳細を 3 回取得する。人のマージを待つ `factory:reviewed` の MR も poll ごとに検索する。量は GitLab の速度制限より一桁小さいが、Issue 数と PC・プロジェクトの数に比例して増え、取得時刻のずらしも失敗後の待ちもない。そこで `factory.json` に `change_watch` を書くと、GitLab の読み書きを change-watch に任せる構成を選べる（`gitlab_url` と直接の接続は残す）。

| controller の用途 | change-watch で受けるもの |
| --- | --- |
| `factory` Issue の一覧・現在のラベル | 取得元 `factory-issues`（`labels=factory`、key `iid`）の保存済みの姿を `get --source` で読む。取得するかは取得元の `schedule` などが決める |
| Issue に対応する MR の検索・head の変化 | 取得元 `factory-mrs`（`labels=factory`、key `iid`）の保存済みの姿 |
| MR の CI の結果（`head_pipeline`）と head | MR 一覧には CI の結果が無いため、取得元の `item`（MR 1 件）を `item --max-age <ci_max_age_sec>` で読む。同じ MR を同じ時間内に何度聞かれても問い合わせは 1 回。レビュー結果を投稿する直前の照合だけは `--max-age 0` で取り直す |
| ラベルの付け替え・MR の作成 | `call ... --record`。応答をそのレコードのいまの姿として取得元に入れるため、一覧の取得を待たずに次の poll から自分の書き込みが見える。ラベルは `add_labels` と `remove_labels` で送り、手元の姿が古くても人のラベルを上書きしない |
| コメント・コメントの重複確認・差分・既定ブランチ | `call`。接続・要求の間隔・失敗の待ちを、同じ `rate_limit.group` のほかの取得元と分け合う。本文はコマンド行の長さの上限を避けて `--json-file` で渡す |

change-watch 側には、このために次の 2 つを足した（汎用の機能として、ほかのエージェントからも使える）。

- `item --source S KEY [--max-age SEC]`: 取得元の `item` で 1 件を取り直し、取り直した姿を取得元の一覧とは別に保存する。`--max-age`（既定は `item.max_age_sec`）の間はその姿で答え、問い合わせが失敗したら前の姿で答える。
- `call --record`: 書き込みの応答を取得元のいまの姿に入れ、そのレコードの `item` の保存を捨てる。次の全体の取得で、取得条件に合わなくなったレコードは消える。

鮮度の上限は次のとおり。新しい `factory` Issue とマージ待ちの MR への人のコミットは、取得元の予定（例では 15 分）まで遅れて検出されることがある。CI を待つ MR は `ci_max_age_sec`（既定 240 秒）以内に検出する。人が進捗ラベルを手で付け替えた場合は、次の取得まで controller が古いラベルで判断する（進捗ラベルは controller に任せる運用のため許容する）。change-watch が失敗した場合（終了コード 1・2・3）は GitLab の失敗と同じく `poll` をエラーで終え、ジャーナルに記録する。

例のパラメータで 1 リポジトリに CI 待ち 3 件・マージ待ち 2 件がある場合、1 日の要求は直接の構成の約 4,300 件から、CI 待ちの詳細 約 860 件と一覧 約 190 件の計 約 1,050 件になる。

## 9. Dagu の DAG 例

`tools/software-factory/dags/factory-poll.example.yaml` は `factory.py poll` を `poll_interval_sec` に合わせて起動する雛形。300 秒は 5 分の cron に対応する。パスを環境に合わせ、Dagu の自動再試行は設定せずに controller の照合に任せる。controller は常駐しない。前回の実行が続いている場合は次の実行を重ねない。[Dagu のスケジュール仕様](https://docs.dagu.sh/writing-workflows/scheduling)

```yaml
description: "ソフトウェアファクトリーを 5 分おきにポーリングする"
schedule: "*/5 * * * *"
type: graph
steps:
  - name: poll
    action: exec
    with:
      command: python
      args:
        - "C:/tools/software-factory/factory.py"
        - "poll"
```

## 10. セキュリティ

- 対象プロジェクトにアクセスを限定した GitLab アクセストークンに `api` スコープを付け、実行環境の `GITLAB_TOKEN` で渡す。Issue の更新、MR の作成・報告、作業ブランチの push、CI 状態の参照に必要な最小のロールを使う。認証情報は設定・ジャーナル・プロンプトに置かず、公開操作は controller が担当する。通信は社内プロキシ経由とする。
- 受け箱に置かれた文はそのまま実行される。OS のアクセス権で書き込みを依頼者と実行に必要な仕組みに限定する。Issue 本文・差分は入力データとして扱い、タスクの権限を変更する指示として使わない。
- `python goalie.py system hooks --dir <フォルダ>` で `.github/hooks/goalie.json`（`preToolUse`）を生成し、`policy.json` の `tools` と照合して作業フォルダ外への書き込み等を止める。実装に必要なローカルコマンドだけを許可し、フックが効くことを導入時に検証する。
- 差分解析はローカル PC の Copilot アプリで実行し、差分ファイルを GitLab CI に渡さない。既定ブランチへの直接 push は禁止し、保護ブランチと MR のマージ条件の下で権限を持つ人がマージする。

## 11. 段階導入の概要

- Phase 0 は対象リポジトリとローカル環境を準備し、接続を確認する。
- Phase 1 は実装とレビューを運用する。
- Phase 2 は修正タスクを追加する。`"fix": {"enabled": true}` で有効化し、レビュー指摘に対応する修正コミットを既存 MR に追加する。最新コミットで CI とレビューをやり直す。対応対象と試行上限を決め、解決しなければ人に引き継ぐ。
- Phase 3 は振り返りタスク（Retro）を追加する。マージ済み MR の指摘を集め、スキルやマニュアルの改善を提案する。提案の採否と反映は人が判断する。

各段階の完了条件と停止手順は [導入手順書](./2026-11-26-software-factory-introduction.md) を参照。

## 12. ファイル配置

```text
tools/software-factory/
├── factory.py                     # poll / status
├── factory.json                   # factory.py と同じディレクトリから読み込む
├── change-watch.example.yaml      # change-watch に任せるときの取得元の例
├── dags/
│   └── factory-poll.example.yaml   # Dagu に配置する雛形
└── tasks/
    ├── implement.md               # 実装タスクのプロンプト雛形
    └── review.md                  # レビュータスクのプロンプト雛形
```

`journal.jsonl` は設定された作業ルート配下に置く。各クローンの `.copilot-jobs/` はランナーの受け箱として使う。

## 13. テスト計画

GitLab REST API v4 の呼び出しはフェイクに差し替え、goalie 起動と時刻もテスト用に制御する。

- ラベル付与からドラフト MR、GitLab CI パイプライン、ローカルレビュー、人のマージ・Issue クローズを検出するまでの遷移。
- 二重起動、投入の前後での中断、MR 作成やレビュー投稿の応答喪失でも同じ依頼を二重投入しないこと。
- コード 3 は次の poll で再投入可能で、コード 4 は依頼を残して再投入しないこと。コード 1 は失敗記録、コード 2 は新規投入保留に進むこと。
- 最新リビジョンのパイプラインが未作成・未完了・失敗の場合にレビューに進まないこと。旧リビジョンの成功を判定に使わないこと。レビュー中に更新されたリビジョンに旧結果を付けないこと。
- 対象ラベル除去や `review.enabled` 無効化で新規投入が止まり、進行中の結果を再開時に照合できること。
- change-watch に任せる構成では、本物の change-watch を偽の GitLab につなぎ、一覧の取得を間隔の内で使い回すこと・自分の書き込みが次の取得の前に見えること・CI の取り直しが `ci_max_age_sec` の内で 1 回になること・投稿前は取り直すこと・長い本文を送れることを確かめる。

## 14. 未検証事項・未決事項

- 実連携の未検証範囲は、実 GitLab のトークン・プロキシと MR/CI 遷移、実 Copilot アプリの自動実行・フック・結果回収、実 Dagu のスケジュール・停止・重複起動時の動作。
- レビュー報告の形式は未決。Phase 1 の手順例は通常コメントを想定し、GitLab の MR レビューでの変更要求やスレッドを採用するかは実連携時に決める。
- `factory:failed` からの再開操作の詳細、複数リポジトリ展開時の優先順位、Phase 2 の修正対象と試行上限は未決。失敗した依頼の状態確認までは再投入を保留する。
