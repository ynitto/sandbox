# Teams の依頼をフォルダ別の GitHub Copilot セッションに渡し、元の投稿に返信する

例として、開発チャンネルの親投稿 `#app README で推奨される動作確認方法は？` を受け、`C:/work/app` の README を調べて同じスレッドに返します。手順と宛先は運用者が登録します。同じフォルダには順に、別のフォルダには並行して渡せます。毎回そのフォルダで新しいセッションを開始する方式です。

```text
Teams 親投稿
  → Power Automate 受付 → SharePoint/inbox/<request_id>.json
  → 同期 → Dagu teams-inbox → change-watch → goalie job run --to … --machine … --machine-only
  → ハブの Copilot ローカル自動実行 → 登録フォルダのセッション → goalie job step / report
  → Dagu teams-results → goalie system jobs export → outbox/<request_id>.result.json
  → 同期 → SharePoint/outbox → Power Automate 返信 → 元の親投稿
```

## 1. 端末と受け渡しの準備

- Windows の例では、この変更を含む sandbox 一式を `C:/sandbox` に置きます。Python 3.11 以降と PyYAML、Dagu、GitHub Copilot アプリを使います。Dagu と Copilot が同じ端末からハブの受け箱を読み書きできるようにします。別の古いインストール先を指す DAG や自動実行を混在させません。
- SharePoint の専用フォルダに `inbox` と `outbox` を作り、承認済みの同期機能で端末から両方を利用できるようにします。例の `C:/TeamsBridge` を実際のローカルパスに変更します。同期を使えない場合は [File System コネクタとゲートウェイ](https://learn.microsoft.com/en-us/connectors/filesystem/) で SharePoint → ローカル inbox とローカル outbox → SharePoint の転送フローを別途作ります。転送失敗に備え、同名ファイルの照合と再試行を両方向に用意します。SharePoint の URL を監視パスには指定できません。
- ハブ、作業フォルダ、DAG 設定、台帳は同期フォルダと分けます。Teams の投稿は信頼しない入力です。チャンネルの全員に見せられる資料だけを置いた専用の作業フォルダを推奨します。作業アカウントに不要な秘密情報・書き込み権限・外部送信手段を与えません。指示文だけでは権限を制限できません。
- Copilot が使う `~/.copilot/skills/statemachine-use`（作法フック側で変更済みなら `agent_home/skills/statemachine-use`）に、この版の [statemachine-use](../../.github/skills/statemachine-use) 一式を実体で配置します。2.4.0 以降の `next_state.py --states` と `--state-action` が必要です。既存のカスタマイズは退避してから更新してください。ハブと作業先の中にスキルを配置しません。

## 2. 振り先とステートマシン

[設定例](../../tools/change-watch/agents/teams-sharepoint-bridge-agent/examples/targets.json) を `C:/work/hub/.copilot-jobs/targets.json` に置きます。専用ハブでの初回構築例です。既存ハブでは設定をマージし、同じ台帳・同期先を二重に監視しないでください。

```powershell
Set-Location C:/sandbox
$bridge = "tools/change-watch/agents/teams-sharepoint-bridge-agent"
$hub = "C:/work/hub"
$sync = "C:/TeamsBridge"
$py = "C:/sandbox/.venv/Scripts/python.exe"
python -m venv .venv
& $py -m pip install PyYAML
New-Item -ItemType Directory -Force "$hub/.copilot-jobs" | Out-Null
if (!(Test-Path "$hub/.copilot-jobs/targets.json")) {
  Copy-Item "$bridge/examples/targets.json" "$hub/.copilot-jobs/targets.json"
}
```

```json
{
  "targets": {
    "app":  {"dir": "C:/work/app", "mode": "result"},
    "docs": {"dir": "C:/work/docs", "mode": "result"}
  },
  "teams_machines": {
    "app":  {"team_id": "TEAM_ID", "channel_id": "CHANNEL_ID", "target": "app",  "machine": "teams-readme"},
    "docs": {"team_id": "TEAM_ID", "channel_id": "CHANNEL_ID", "target": "docs", "machine": "teams-readme"}
  }
}
```

- `TEAM_ID` と `CHANNEL_ID` は Power Automate のトリガーが返す文字列に合わせます。キー `app` や `docs` は投稿タグです。タグとマシン名は半角英数字か下線で始め、英数字・下線・ピリオド・ハイフンで 64 文字まで。フォルダは存在する絶対パスで、ハブ自身・goalie の目標フォルダ・`steps: false` は使えません。
- 最初の空でない行の `#app 質問` または `【app】質問` で選びます。フローで `target` を明示するときもタグ名を指定します。該当チームとチャンネルの候補が 1 つなら指定を省略できます。候補が複数で指定なし、未登録タグ、タグとフローの不一致は `invalid.jsonl` に残し、投入しません。経路を追加すれば、同じフォルダへ別のマシンも指定できます。
- 例の動作確認は [teams-readme](../../tools/change-watch/agents/teams-sharepoint-bridge-agent/examples/.statemachine/teams-readme) を各作業先の `.statemachine/teams-readme/` にディレクトリごと配置します。各作業先の直下には共有可能な README.md が必要です。既存マシンを使う場合は `machine` に名前だけを書きます。ローカル定義が共通定義より優先されるので、作業先の定義の編集権限を制限します。
- `{{input}}` に投稿本文を含む依頼が入ります。終端の出力をチャンネルに掲載できる短い文章にします。アクションなしの終端は直前の出力を使います。先頭が `FAILED` なら失敗として処理します。確認待ちの間は完了ファイルができません。
- 構成例では固定マシンを強制します。投稿内の `--to`、`machine`、ツール名でジョブの実行先や手順を変更しません。`teams_machines` を使わない従来の GitLab 経路には従来の DAG を使います。

### 固定せずに振り先だけを決める

フォルダとマシンを固定しないなら、Power Automate で依頼 JSON の `target` に振り先を入れます。`teams_machines` は無くてもかまいません。

| `target` | 動き |
|---|---|
| 登録した振り先の名前 | そのフォルダのセッションに渡す |
| `auto` | ハブの Copilot が、登録済みの振り先の `description` を見て選ぶ。合うものが無ければ既定の振り先、それも無ければ失敗として記録する |
| 固定表（`teams_machines`）のタグ名 | 固定表を使う |
| 項目なし | 固定表があれば固定表、無ければ[従来の順](../../tools/change-watch/agents/teams-sharepoint-bridge-agent/README.md#投稿の中身で宛先を振る)で決める |

- ステートマシンは依頼 JSON に書きません。振られたフォルダのセッションが、そのフォルダの `.statemachine/` と共通フォルダの説明を見て選びます。投稿でマシンやスキルを名前で指定すれば、それを使います。
- 投稿の最初の行が `#登録名` か `【登録名】` なら、`target` よりそちらを優先します（`target` が固定表のタグ名のときを除く）。
- 結果は固定表と同じ仕組みで元の投稿に返します。`gitlab_project` のある振り先は、これまでどおり GitLab に上げます。
- 投稿文が振り先と作業の選択に影響します。投稿者を本人に限るトリガー条件を外さないでください。手順を変えさせたくない経路は固定表を使います。

## 3. Dagu と Copilot を設定する

```powershell
& $py "$bridge/examples/configure.py" --hub $hub --sync $sync --output C:/TeamsConfig
& $py tools/goalie/goalie.py system prompt --dir $hub --python $py
```

1. 生成プログラムはこの Python とソースツリーを直接使う絶対パスを埋め、`C:/TeamsConfig/change-watch.yaml` と `C:/TeamsConfig/dags/` を作ります。空の提出台帳は未作成の場合だけ初期化します。再生成は別の空フォルダで行い、差分を確認します。生成後にリポジトリや設定を移動したら再生成します。
2. GitHub Copilot アプリでハブと各対象フォルダをローカルプロジェクトとして開きます。ハブに [ローカル自動実行](https://docs.github.com/en/copilot/how-tos/github-copilot-app/using-automations) を 1 つ作り、2 番目のコマンドの出力を貼ります。まず手動で起動し、空のとき「なし」と出ること、テスト時に別のフォルダのセッションを起動できることを確認します。端末を起動しアプリを開いておきます。
3. 生成された 3 本の YAML を確認し、[Dagu の DAG ディレクトリ](https://docs.dagu.sh/writing-workflows/yaml-specification) に配置します。初回から既存の JSON も処理します。テスト専用の空フォルダで開始します。

| DAG | スケジュール | 動作 |
|---|---|---|
| teams-inbox | 毎分 | 完成待ち 10 秒。1 回 1 件を検証して非同期投入。提出失敗時は commit せず再試行 |
| teams-results | 毎分 | 完了したジョブを同じ台帳から引き、依頼単位で結果を書き出す |
| teams-gc | 毎日 03:17 | change-watch の取得履歴を整理 |

既に `agent-cycle` で受け付けている場合は、既存の `teams_bridge.py` と goalie 本体をこの版にそろえ、`run.ledger` と投入台帳、`run.outbox` と同期先を一致させます。この場合は上記の別 DAG は不要です。

## 4. Power Automate と疎通確認

[受付・返信フロー、貼り付け用の式、送信台帳](../../tools/change-watch/agents/teams-sharepoint-bridge-agent/power-automate/reply/result.md) に沿って設定します。同期先は同じライブラリにし、ワーカーから Teams へ直接送信しません。実 Teams と Power Automate での一連の動作は未確認です。

往路のトリガー条件は、[貼り付け用の式](../../tools/change-watch/agents/teams-sharepoint-bridge-agent/power-automate/request/expressions.md) の既定どおり、対象チーム・チャンネルに加え、投稿者のユーザー ID を運用者本人の `OPERATOR_USER_ID` と照合します。表示名や依頼 JSON の `author` では判定しません。`author` は表示用です。投稿者 ID が取れない、または空のときは条件を満たさず、依頼 JSON を作りません。許可する投稿者を本人以外へ広げるのは、運用者が明示的に判断したときだけとし、既定の式は本人 1 人の照合のままにします。

1. サンプルの TEAM_ID と CHANNEL_ID がダミーの間に [依頼例](../../tools/change-watch/agents/teams-sharepoint-bridge-agent/examples/tm-dev-123456.json) で以下を試します。実 ID に置換した場合はテスト用コピーの ID も合わせます。ダミー投稿を本番 inbox へ置きません。

```powershell
& $py "$bridge/teams_bridge.py" submit --dry-run --require-machines --path "$bridge/examples/tm-dev-123456.json" --targets "$hub/.copilot-jobs/targets.json" --ledger "$hub/.copilot-jobs/submitted.json"
& $py .github/skills/statemachine-use/scripts/run_machine.py C:/work/app/.statemachine/teams-readme/workflow.yaml --dry-run
```

2. `route.target=app`、`route.machine=teams-readme` と `--machine-only` を確認します。初回はテストチャンネルの親投稿から始め、返信を無効にしたまま `inbox → submitted.json → pending → dispatched → steps → results → outbox` の順に照合します。送信を有効にして別のテスト投稿で確認します。
3. 運用者本人の親投稿では依頼 JSON が 1 件できることを確認します。続けて、別の利用者の親投稿と、投稿者 ID が取れない投稿（アプリからの投稿など）では依頼 JSON が作られないことを確認します。依頼ができた場合はトリガー条件の `OPERATOR_USER_ID` と、ID 欠落時に条件を満たさない設定を直してから先へ進みます。
4. 未着の場合は `python tools/goalie/goalie.py system jobs show --dir C:/work/hub` とハブの `.copilot-jobs/invalid.jsonl` を確認します。マシン定義やスキルが無い場合は人の確認待ちになります。未投入の不正な JSON は修正して内容が変わると再検査されます。投入済み ID は再実行しません。再依頼は新しい親投稿で行います。
5. 同じ依頼と結果を再取り込みしても、ジョブと返信が増えないことを確認します。Teams 送信後に障害が起きた場合は、送信台帳の pending と元スレッドの受付番号を確認してから復旧します。
