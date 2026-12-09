# ソフトウェアファクトリー Phase 2

Dagu から定期実行するコントローラーが、社内セルフホスト GitLab の `factory` ラベル付き Issue を処理します。実装・レビュー・修正・改善提案は goalie の受け箱を通じてローカルの Copilot アプリに依頼します。コントローラーは Python 3.9 以上の標準ライブラリで動作します。GitLab REST API v4 への問い合わせは、change-watch に任せる（推奨）か、`urllib` で直接呼び出します。GitLab CI の結果を確認し、5役のレビュー結果を MR のノートに投稿します。マージは既定で手動です。条件を満たした MR の自動マージも選べます。

このツール自体の開発・単体テスト CI は sandbox（GitHub）で行います。

## 構成

| ファイル | 役割 |
| --- | --- |
| `factory.py` | CLI、クライアント、状態遷移、ジャーナル |
| `safe_outputs.py` | 送信直前の書き込み許可判定 |
| `factory.example.json` | `init` が書き出す設定の雛形 |
| `tasks/implement.md`、`tasks/review.md`、`tasks/fix.md` | Copilot アプリへの依頼文の雛形 |
| `dags/factory-controller.example.yaml` | 5 分ごとにポーリングする Dagu の設定例 |
| `dags/factory-proposals.example.yaml` | 1 時間ごとに改善提案を依頼する Dagu の設定例 |
| `change-watch.example.yaml` | GitLab の問い合わせを change-watch に任せるときの取得元の例 |
| `test/test_factory.py` | 外部コマンドやネットワークを使わない単体テスト |
| `test/test_change_watch.py` | 本物の change-watch を偽の GitLab につないで確かめる結合テスト |

## セットアップ

1. 対象リポジトリの作業フォルダを用意し、`origin` とローカルの既定ブランチを確認します。Copilot アプリでそのフォルダを開き、goalie の受け箱を処理するように設定します。
2. GitLab の接続先を `GITLAB_URL` または設定ファイルの `gitlab_url` で指定します。対象プロジェクトで Issue と MR を操作できる API トークンを `GITLAB_TOKEN` に設定します（`GL_TOKEN` も使用可）。作業フォルダの Git は `origin` にブランチを push できるように設定し、対象ラベルと、下表の `factory:*` 進捗ラベルを各プロジェクトに作ります。
3. `init` で設定を作成して環境に合わせて編集し、`status` で対象を確認します。DAG 例のパスとスケジュールを調整して Dagu に登録します。

詳細は `docs/plans/2026-11-26-software-factory-introduction.md`を参照してください。

## 設定

| 項目 | 設定内容 |
| --- | --- |
| `repositories` | GitLab プロジェクトパスの空でない配列（例 `group/project`、`group/sub/project`）。末尾のプロジェクト名は一意にする |
| `gitlab_url` | GitLab のベース URL。省略時は環境変数 `GITLAB_URL` を使う。`change_watch` を書くときは不要 |
| `change_watch` | GitLab への問い合わせを change-watch に任せるときに書く。下の「GitLab への問い合わせを change-watch にまとめる」 |
| `label` | 対象を示すラベル。雛形では `factory` |
| `poll_interval_sec` | Dagu の poll 間隔（秒）。`status` ではその 2 倍を過ぎたサイクルを表示 |
| `max_concurrent` | 全リポジトリにまたがる未解決の実行の上限。作業フォルダごとの上限は 1 件 |
| `work_root` | 作業フォルダの親。既定の作業フォルダは `<work_root>/<リポジトリ名>`。ロックもこの配下に置く |
| `work_dirs` | リポジトリごとの作業フォルダ上書き。省略可 |
| `goalie_py` | `goalie.py` のパス |
| `job_timeout_sec` | goalie のジョブごとの既定タイムアウト（秒） |
| `stage_timeout_sec` | `implement`、`review`、`fix`、`proposal` の秒数を個別に上書き。例は `{"review": 900, "proposal": 600}` |
| `proposals.max_per_day` | UTC の日付ごとの提案依頼上限。結果なし・失敗も依頼として数える。既定の `0` は新規依頼を停止 |
| `proposals.approval_dir` | `goalie init` で作った承認専用フォルダ |
| `merge.mode` | `"auto"` または `"manual"`（既定） |
| `merge.sensitive_paths` | 自動マージを手動に回すファイルのリポジトリ相対 glob 配列 |
| `review.enabled` | CI 成功後にレビューを依頼するか |
| `fix.enabled` | レビューの `[重要]` 指摘に対する修正を自動で依頼するか。雛形では `false` |
| `fix.max_rounds` | Issue ごとの修正ジョブ投入上限。1〜3 の整数で、既定値は 3 |
| `safe_outputs` | コメント・push・提案 Issue 作成・自動マージの許可宣言。省略可、既定は無効 |
| `journal` | 追記型の JSONL ジャーナルのパス |

## safe-outputs ゲート

対象プロジェクトの宣言を既存のリポジトリ設定と一緒に管理できるよう、許可リストは `factory.json` に置きます。`safe_outputs` の省略時、または `enabled: false` のときは、従来どおりコメントと push を実行します。`enabled: true` で有効になり、空の `allow` は対象操作をすべて保留します。

```json
"safe_outputs": {
  "enabled": true,
  "allow": [
    {"operation": "comment_issue", "repository": "group/project", "target": "7"},
    {"operation": "comment_mr", "repository": "group/project", "target": "*"},
    {
      "operation": "push",
      "repository": "group/project",
      "target": "factory/issue-7",
      "push_url": "ssh://git@gitlab.example.internal/group/project.git"
    }
  ]
}
```

`repository` は `repositories` にある完全なプロジェクトパスです。`target` は Issue・MR の番号を表す文字列、または `factory/issue-<番号>` 形式のブランチ名です。`*` は指定した操作とプロジェクト内で有効な全対象に一致します。push では `git remote get-url --push --all origin` が返す宛先が 1 件だけで、`push_url` と完全に一致することも必要です。URL に認証情報を埋め込まず、SSH 鍵や Git の認証ヘルパーを使います。

`url.*.insteadOf` や `url.*.pushInsteadOf` を設定している環境でも、照合は `git remote get-url --push --all origin` の返り値との完全一致です。宣言に記載した実効 URL がこの返り値と異なる場合、push は保留されます。該当する環境では `push_url` に返り値をそのまま指定するか、URL の書き換え設定を使わないでください。

未宣言の操作や宛先を確定できない push に達すると、`poll` はその操作を送信する前にサイクルを終了します。標準エラーに通知し、終了コード 5 を返します。ジャーナルの `safe_output_pending` には操作・プロジェクト・対象・理由に加え、処理中の Issue 番号や、復旧中のジョブの実行情報も記録します。コメント本文、コマンド出力、push URL は保留イベントに記録しません。同一設定・実行・宛先で繰り返し保留された場合、保留イベントは 1 件にまとめます。

ジャーナルから対象を確認し、レビューや修正ジョブの場合は対応する `.copilot-jobs/results/` の報告や作業ブランチを確認します。許可する場合は必要な宣言を追加するか、`origin` の誤設定を修正し、再度 `poll` を実行してください。未完了の実行は既存の復旧経路から再評価されます。保留イベントは履歴として残り、再試行の結果は新しいサイクルの終了コードで確認できます。

判定には送信直前にクライアントが持つ操作と宛先を使います。実行ログの `command` は通常のシェル操作や報告本文と区別して安全に再実行できる情報を持たず、Copilot アプリから goalie に返るジョブ結果も状態と報告本文です。ログの文字列や報告本文を推測で判定することによる誤検知を避け、照合する対象や push 先を確定できないときは保留します。change-watch/eval の実行ログ評価は、実行後の採点として引き続き使えます。

直接接続と change-watch 経由のどちらでも、GitLab コメント、push、提案 Issue 作成、自動マージに適用します。進捗ラベルの更新・ドラフト MR の作成、goalie のハブ通知、Copilot アプリが直接実行するコマンドは対象外です。ドラフト MR の作成は許可された push の後に行い、本文は定型の `Closes #N` とマーカーだけです。進捗ラベルが伝えるのは運用状態だけで、本文やブランチの流出経路にはなりません。goalie の受け箱はアプリへの投入と結果の受領を扱うため、アプリ側の送信前に介入できません。GitLab の接続設定とローカルの Git 設定・フックは信頼する前提です。

## GitLab への問い合わせを change-watch にまとめる

`gitlab_url` で直接つなぐと、5 分ごとの poll のたびに Issue と MR の一覧を取り直し、CI を待つ MR は 1 件につき 3 回問い合わせます。`change_watch` を書くと、GitLab の読み取りと書き込みはすべて change-watch を通ります。

| 問い合わせ | change-watch を通すと |
| --- | --- |
| `factory` の Issue と MR の一覧 | change-watch の取得元の予定（例では 15 分ごと）でだけ取得し、ほかの poll は保存済みの一覧で答える |
| CI の結果と MR の head | CI を待つ MR だけを 1 件ずつ取り直し、`ci_max_age_sec` のあいだ使い回す。レビュー結果を投稿する直前だけは、その場で取り直す |
| ラベルの付け替え・MR の作成 | 応答を一覧に入れるので、次の取得を待たずに次の poll から反映される。ラベルは付け外しだけを送り、人が付けたほかのラベルを上書きしない |
| コメント・差分・既定ブランチ | 同じ接続と同じ要求の間隔で 1 回ずつ送る。取得が失敗した後の待ちも、同じ GitLab を見るほかの取得元と分け合う |

1. change-watch を入れる（`python tools/change-watch/install.py install`）。
2. `change-watch.example.yaml` の `sources` を change-watch の設定に足し、プロジェクトのパスを直す。同じ GitLab を見るほかの取得元と同じ設定ファイルにまとめると、要求の間隔と失敗の待ちを分け合える。
3. connections.yaml に GitLab の URL とトークンを書く（`token: ${GITLAB_TOKEN}` なら、トークンは今までどおり環境変数で渡せる）。
4. `factory.json` に次を足す。

```json
"change_watch": {
  "command": ["python", "C:/Users/you/AppData/Local/Programs/change-watch/change-watch.pyz"],
  "config": "C:/Users/you/.config/change-watch/change-watch.yaml",
  "connections": "C:/Users/you/.github/connections.yaml",
  "ci_max_age_sec": 240
}
```

| 項目 | 設定内容 |
| --- | --- |
| `command` | change-watch を起動するコマンド（文字列か配列） |
| `config` / `connections` | change-watch の設定ファイルと接続設定のパス |
| `sources` | リポジトリごとの取得元の名前（`{"group/project": {"issues": "...", "merge_requests": "..."}}`）。リポジトリが 1 つなら省略でき、`factory-issues` と `factory-mrs` を使う |
| `ci_max_age_sec` | CI を待つ MR を取り直す間隔（秒）。既定 240。poll の間隔より短くすると、poll ごとに 1 回取り直す |

すべての `factory` の Issue を見る取得元を別の用途ですでに持っているなら、`sources.issues` にその名前を書いてもかまいません。`factory` ラベルの絞り込みはコントローラー側でも行います。

## 使い方

リポジトリのルートから実行する例です。`--config` を省略すると `factory.py` と同じフォルダの `factory.json` を使います。

```sh
python tools/software-factory/factory.py init
python tools/software-factory/factory.py poll --config path/to/factory.json
python tools/software-factory/factory.py run-once --config path/to/factory.json
python tools/software-factory/factory.py status --config path/to/factory.json
```

`init` で既存ファイルを上書きする場合は `--force` を指定します。`poll` は 1 サイクル実行し、別名の `run-once` も完全に同じ動作をします。DAG 例では `poll` を使用します。`status` は Issue のラベル、MR・CI、直近のイベント、未解決の実行、設定による保留を表示する読み取り専用のコマンドです。終了コードは正常時が 0、設定や使い方の誤りが 2、safe-outputs による保留が 5、その他のエラーが 1 です。

## 状態遷移

| Issue の進捗ラベル | コントローラーの処理 |
| --- | --- |
| 進捗ラベルなし | 枠が空いていれば実装を投入し、`factory:implementing` にする |
| `factory:implementing` | 実装ジョブの完了を待つ間はこの状態を維持する。完了を確認したサイクルで成果のブランチ、コミット、追跡対象ファイルの状態を確認し、MR を作成または再利用して `factory:mr-open` にする |
| `factory:mr-open` | CI が未完了なら待機する。失敗なら MR にノートを投稿して `factory:failed`、成功なら `factory:in-review` に進む。レビュー無効時は直接 `factory:reviewed` にする |
| `factory:in-review` | レビュージョブの完了を待つ間はこの状態を維持する。完了を確認したサイクルで、同じ head で CI が成功していればレビューを投稿し、5役の確認が完了し、`[重要]` が無ければ `factory:reviewed`、それ以外は `factory:failed` にする。head が変わった場合は `factory:mr-open` に戻す |
| `factory:failed`（レビューの `[重要]` 指摘） | 修正が無効なら人の対応を待つ。有効なら枠が空いた時点で修正を投入する。上限に達していれば MR にコメントして人に引き継ぐ。修正成果を検証して push できたら `factory:mr-open` に戻す |
| `factory:reviewed` / `factory:failed` | head が変わり、未解決の実行や受け箱に残る依頼がなければ `factory:mr-open` に戻す |

レビュー開始までの CI 待ちでは `skipped` を通過扱いとし、パイプラインが無い場合は `pending` のまま待機します。自動マージは対象 head の CI が `success` の場合に限ります。

進捗ラベルは Issue ごとに常に最大 1 個です。付け替える際は旧ラベルを外します。対象ラベル（`label`）は人が外すまで残ります。レビュー報告は、対象 SHA と判定を表示でき、承認や変更要求の権限を前提としない MR のノートを採用しています。

### Phase 2 の自動修正

`factory.json` に `"fix": {"enabled": true, "max_rounds": 3}` を設定します。レビューに `[重要]` があると、コントローラーは修正を依頼し、成果を検証して既存 MR のブランチに push します。Issue を `factory:mr-open` に戻し、新しいリビジョンで CI が成功したら再レビューします。CI 失敗は自動修正の対象外です。

往復回数は Issue ごとに、実際に実行されて結果が返った修正ジョブ（終了コード 0 または 1）を数えます。未着手で取り下げた依頼は数えません。上限に達して `[重要]` が残っている場合は、レビュー結果を添えたコメントを MR に投稿し、`factory:failed` のまま人に引き継ぎます。修正ジョブの実行中もラベルは `factory:failed` のままで、ジャーナルと `status` の未解決の実行で進捗を確認できます。

### goalie の結果

| 結果 | 処理 |
| --- | --- |
| 0 相当 | 実装・レビュー・修正の結果を適用する |
| 1 相当 | Issue に失敗の要旨をコメントし、`factory:failed` にする |
| 投入時の 2 | Issue にコメントし、設定ファイルが変わるまで新規投入を保留する。結果回収と CI 照合は続ける |
| 3 相当 | 未着手の依頼を取り下げ、次のサイクル以降に再投入できる状態に戻す。修正の再投入は残り回数がある場合に行う |
| 4 相当 | `factory:failed` にし、Issue に受け箱の確認を依頼する。依頼ファイルが残る作業フォルダへの新規投入は待つ |
| `missing` | 結果不明として `factory:failed` にし、Issue に受け箱の確認を依頼する |

## 5役のレビューと改善提案

`tasks/` のデザイン、機能改修、新機能、バグ・FIX、品質のプロンプトを使います。レビューは Copilot アプリへの1件の依頼に5役の観点を含め、役ごとに `[重要]` または `[軽微]` の指摘を返します。`[重要]` がある場合だけ、設定に従って修正ループに進みます。従来の `[重大]` と `FACTORY-VERDICT: major` も同じ判定に含みます。

改善提案ではリポジトリごとに担当を交代し、1回の依頼で最大1件を作ります。承認用フォルダを初期化し、例えば `"proposals": {"max_per_day": 3, "approval_dir": "C:/work/factory/approvals"}` を設定します。

```sh
python tools/goalie/goalie.py init --dir C:/work/factory/approvals
python tools/software-factory/factory.py propose --config path/to/factory.json
python tools/goalie/goalie.py proposals list --dir C:/work/factory/approvals
python tools/goalie/goalie.py proposals show --dir C:/work/factory/approvals <ID>
python tools/goalie/goalie.py proposals approve --dir C:/work/factory/approvals <ID> --reason "提案内容を確認"
```

却下には `proposals reject` を使います。承認用フォルダは `proposals` コマンド専用とし、goalie の `act` や `cycle` の巡回対象から外します。次の `poll` で承認時の内容を照合し、承認済み提案を `factory` ラベル（設定の `label`）付き Issue にします。以降は通常の Issue として処理します。生成を定期化するには提案用 DAG を通常の poll 用 DAG と同じ設定ファイルで登録します。実装・レビュー・修正・提案は `max_concurrent` を共有し、同じ作業フォルダでは一度に1件ずつ実行します。時間切れのジョブが受け箱に残っている間も実行枠を使います。

## マージの設定

- `manual` ではドラフト MR を作成し、人が確認してマージします。
- `auto` では通常の MR を作成します。対象 head の CI が成功し、対象ブランチの現在の先端が head に含まれ、同じ head を5役が確認して `[重要]` が無く、要確認ファイルが変更されていない場合に GitLab API でマージします。GitLab には確認済みのソース SHA を渡します。
- 対象ブランチが API の照合後に進んだ場合も GitLab 側でマージを拒否できるよう、プロジェクトでは fast-forward または semi-linear を選び、自動 rebase を無効にし、パイプライン成功を必須にして skipped のマージ許可を無効にします。[GitLab のマージ方式](https://docs.gitlab.com/user/project/merge_requests/methods/)
- 条件を満たさない場合は MR のノートに理由を残して手動に回します。ドラフトの解除は人が行います。`sensitive_paths` の `*` はパス区切りをまたがず、`**` は0段以上のディレクトリに一致します。リネームや削除では変更前のパスも照合します。
- safe-outputs を有効にする場合は、提案 Issue 作成に `create_proposal_issue`（対象は提案 ID または `*`）、自動マージに `merge_mr`（対象は MR 番号または `*`）を宣言します。自動マージが未許可の場合は手動に回り、理由の投稿には `comment_mr` を使います。

## 監視と検証

`status` は最終サイクルの経過時間と終了コード、タイムアウト超過、受け箱に残るジョブ、提案の承認待ち・Issue 作成待ち、Issue の更新からの経過秒数、MR・CI、直近のジャーナルを表示します。工程ごとのタイムアウトは `poll` または `propose` が受け箱を照合するときに判定します。

`python -m unittest discover -s tools/software-factory/test` で単体テストと change-watch との結合テストを実行できます。実 GitLab、実 Copilot アプリ、実 Dagu での連携は未検証です。
