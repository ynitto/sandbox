# hookpack の Kiro CLI V3 互換

正規イベントは [hooks customizer 設計 §4.2](../../../docs/plans/2026-12-01-hooks-customizer-design.md) の7種。以下の確認状態は2026年12月14日時点の公式資料（[CLI changelog 3.10.3](https://kiro.dev/changelog/cli/) を含む）に基づく。今回の検証は定義変換のテストで、Kiro CLI 実機検証は別途必要。

作法フックの実行系（discipline）は goalie に統合済みで、goalie の初期設定が生成するのは Copilot 用の `.github/hooks/goalie.json`。Kiro V3 向けの定義変換と互換表の正本はこのフォルダ（`adapters/kiro_v3.py` と本書）で、goalie 側に Kiro フック定義の生成はない。旧 hookpack の状態フォルダ引き継ぎ（`GOALIE_HOOK_HOME` / `HOOKPACK_HOME`）は goalie 側の扱いで、本書の変換とは別。

## 互換マトリクス

表の「v1」は下記の standalone ファイル形式を指す。moltbook-use と obsidian-use の旧生成ファイルに共通するスキーマ不一致は `"version": "1"` で、移行時に `"v1"` へ修正する。

| 正規イベント | Kiro V3 トリガー | ファイル形式 | 移行で崩れる定義・前提 | 必要な変換 | 確認状態・公式出典 |
| --- | --- | --- | --- | --- | --- |
| `session_start` | `SessionStart` | v1 | v2 の `agentSpawn` オブジェクト形式。stdin のイベント名を定義上の名前と同一視する前提 | `SessionStart` と command アクションへ。定義では `agentSpawn` / `AgentSpawn` も互換。終了コード0の stdout は文脈に追加され、それ以外は stderr が警告になる | トリガーは公式確認済み。stdin の公式例は `agentSpawn`、実機表記は未確認。[トリガー](https://kiro.dev/docs/hooks/types/#agent-spawn-cli-2x-and-v3-alias) |
| `prompt_submit` | `UserPromptSubmit` | v1 | v2 の `userPromptSubmit` オブジェクト形式。プロンプト取得や拒否応答が他クライアント形式に依存する定義 | `UserPromptSubmit` と command アクションへ。プロンプトは `USER_PROMPT` で取得 | 非ゼロ終了による送信ブロックは公式記述あり・CLI 実機未確認。stdout も CLI 実機未確認。[トリガー](https://kiro.dev/docs/hooks/types/#prompt-submit) [アクション](https://kiro.dev/docs/hooks/actions/#shell-command-action) |
| `prompt_transformed` | 対応なし | — | プロンプト本文の末尾へ動的にヒントを足す定義 | 変換対象から外して警告。代替候補は送信時の stdout による文脈追加、または agent アクションによる指示の追記 | 公式一覧に本文変換専用トリガーなし。代替は本文変換と同じ契約を持たない。[トリガー](https://kiro.dev/docs/hooks/types/) [アクション](https://kiro.dev/docs/hooks/actions/) |
| `tool_success` | `PostToolUse` | v1 | v2 の `postToolUse` オブジェクト形式。成功時だけ発火する前提。実行済みの呼び出しを取り消せる前提 | command アクションへ。変換された定義は成否を絞らないため、成功時限定の処理には成否を判別する実行時処理が必要。CLI 3.10.3+ の V3 session では成功後の所見をモデルへ返せ、次ステップで読まれる。実行済みの呼び出しは取り消せない | 実行後の発火と CLI 3.10.3+ の成功後所見返却は公式確認済み。stdin での成否判別、実発火、所見の届き方は未確認。[トリガー](https://kiro.dev/docs/hooks/types/#post-tool-use) [changelog](https://kiro.dev/changelog/cli/) |
| `tool_failure` | `PostToolUse` | v1 | 失敗専用トリガーや `tool_response.success` を前提にした定義 | command アクションへ変換し警告。失敗時限定の処理には成否を判別する実行時処理が必要。失敗時は従来扱いを維持し、所見が届くかは未確認のまま残す | 失敗専用トリガーなし。stdin での成否判別は未確認。失敗時に所見が届くかは公式未記載・未確認。[トリガー](https://kiro.dev/docs/hooks/types/#post-tool-use) [changelog](https://kiro.dev/changelog/cli/) |
| `turn_stop` | `Stop` | v1 | v2 の `stop` オブジェクト形式。他クライアント固有の継続応答 | `Stop` と command アクションへ。継続には stdout の `{"decision":"block"}` を使う | 継続は公式記述あり。上限と再発火条件は未確認。CLI 3.6+ は3,000字を超える出力をファイルに保存。[2.x リファレンス](https://kiro.dev/docs/cli/2x-reference/#what-changed-in-v3) [長い出力](https://kiro.dev/docs/hooks/types/#long-hook-output-cli-v3-only) |
| `session_end` | `SessionEnd` | v1 | CLI 2.x 相当定義なし。終了時の stdout が後で利用できるという前提 | `SessionEnd` と command アクションへ。記録が必要ならコマンド側で保存する | CLI V3 専用。出力はエージェントに渡らず保存もされない。[トリガー](https://kiro.dev/docs/hooks/types/#session-end-cli-v3-only) [出力](https://kiro.dev/docs/hooks/types/#long-hook-output-cli-v3-only) |

`PostToolUse` は実行済みの操作を取り消せない。公式 changelog の CLI 3.10.3（2026-12-14）は、V3 session で `postToolUse` フックがツール呼び出し成功後に見つけた所見をモデルへ伝えられ、モデルは次ステップで所見を読むと書く。失敗時（`tool_failure`）に所見が届くかは changelog に無く、未確認のまま従来扱いとする。[CLI changelog](https://kiro.dev/changelog/cli/)

IDE 1.7.25+ では終了コード0と `{"decision":"block","reason":"所見"}` でエージェントに所見を返せる。文脈追加には `hookSpecificOutput` 内の `hookEventName: "PostToolUse"` と `additionalContext` も公式例にある。[Post Tool Use](https://kiro.dev/docs/hooks/types/#post-tool-use)

アダプタの `post_tool_use_findings` は、公式例の `hookSpecificOutput`（`hookEventName: "PostToolUse"` と `additionalContext`）で所見返却の応答を生成する。`decision: "block"` は遮断に読めるため、既存の公式例に基づく実装上の選択として文脈追加の形を選んだ。CLI 3.10.3 実機での届き方は未確認。空文字はエラーにする。

## 配置とスキーマ

- ワークスペースは `.kiro/hooks/*.json`、CLI V3 のグローバル設定は `~/.kiro/hooks/*.json`。両方が読み込まれ、セッション開始時に自動的に有効になる。1ファイルに複数のフックを置ける。[フックの配置](https://kiro.dev/docs/hooks/#file-naming-and-location)
- standalone は `{"version":"v1","hooks":[...]}`。各フックの必須項目は `name`、PascalCase の `trigger`、`action`（`type: "command"` と `command`、または `type: "agent"` と `prompt`）。任意項目は `description`、`matcher`、`timeout`（秒、既定60、0で無効）、`enabled`（既定 true）。`confirm` は Stop の command 専用。[スキーマ](https://kiro.dev/docs/hooks/#hook-file-schema)
- エージェントプロファイルに内蔵する場合は `hooks` を平坦な配列にする。旧 camelCase キーのオブジェクトも互換入力として受理される。改訂時は配列形式を使う。公式の `/upgrade-agent` は旧定義を内蔵配列へ変換し、安全に変換できない定義を警告して落とす。[移行ガイド](https://kiro.dev/docs/cli/v3/hooks-migration/)

## 変換例

### v2 の hooks オブジェクトから standalone へ

`legacy-v2` にはプロファイルの `hooks` の値を渡す。

```json
{
  "agentSpawn": [{"command":"python start.py"}],
  "preToolUse": [{"command":"python guard.py","matcher":"fs_read"}]
}
```

```json
{
  "version": "v1",
  "hooks": [
    {"name":"agentSpawn-0","trigger":"SessionStart","action":{"type":"command","command":"python start.py"}},
    {"name":"preToolUse-0","trigger":"PreToolUse","matcher":"read","action":{"type":"command","command":"python guard.py"}}
  ]
}
```

アダプタはフック名を旧トリガー名と0始まりの添字で生成する。未指定の timeout には V3 の既定値が適用される。未知のトリガーは警告して省く。既知の matcher は `fs_read` → `read`、`execute_cmd` → `shell` に書き換え、範囲が広がり得ると警告する。たとえば `read` には `grep`、`glob`、`code`、`introspect`、`tool_search` も含まれる。`tool_tags` を stdin に送るのは V2 ハーネスのみで、V1・V3 ハーネスでは使えない。[matcher の移行](https://kiro.dev/docs/cli/v3/hooks-migration/#migrate-tool-matchers)

### 既存インストーラの standalone 形式を修正

変更前

```json
{"version":"1","hooks":[{"name":"moltbook-retro-Stop","trigger":"Stop","enabled":true,"timeout":10,"action":{"type":"command","command":"python stop.py"}}]}
```

変更後

```json
{"version":"v1","hooks":[{"name":"moltbook-retro-Stop","trigger":"Stop","enabled":true,"timeout":10,"action":{"type":"command","command":"python stop.py"}}]}
```

moltbook-use と obsidian-use のインストーラが `~/.kiro/hooks/<name>-<trigger>.json` を生成する際にこの修正を適用する。旧 `"1"` が実際に拒否されるかは未確認。[スキーマ](https://kiro.dev/docs/hooks/#hook-file-schema)

### 正規イベント定義から standalone へ

```json
[
  {"name":"開始時の案内","event":"session_start","command":"python start.py","timeout":10},
  {"name":"ヒント追記","event":"prompt_transformed","command":"python hint.py"}
]
```

```json
{
  "version": "v1",
  "hooks": [
    {"name":"開始時の案内","trigger":"SessionStart","action":{"type":"command","command":"python start.py"},"timeout":10}
  ]
}
```

`prompt_transformed` は stderr に警告が出る。正規イベントの `description`、`matcher`、`timeout`、`enabled`、`confirm` は指定値を引き継ぐ。`tool_success` と `tool_failure` の両方がある場合は、どちらも `PostToolUse` になり成否にかかわらず両方実行される旨と、失敗時に所見が届くかは未確認である旨を警告する。`name` や `event` が欠けた定義と、Kiro では区別できない `name` の重複はエラーにし、何番目の定義かを示す。変換コマンドはフックファイルの JSON を stdout に出力する。

```sh
python tools/hookpack/adapters/kiro_v3.py canonical canonical.json > kiro-hooks.json
python tools/hookpack/adapters/kiro_v3.py legacy-v2 legacy-hooks.json > kiro-hooks.json
```

## PermissionRequest

CLI 3.4.0+ と IDE 1.4.236+ で、権限ポリシー評価後、権限プロンプトを表示する直前に発火する。ポリシーが allow/deny 済みの場合や、`PreToolUse` が allow 済みの場合は発火しない。`permissionRequest` も互換エイリアス。command アクション専用で、matcher は `PreToolUse` と同じ。[Permission Request](https://kiro.dev/docs/hooks/types/#permission-request)

stdin は `hook_event_name`、`cwd`、`session_id`、`tool_name`、`tool_input`、`permission` を含む。`tool_input` は `PreToolUse` による書き換え後の値。`permission` には該当する `capability`、`resource`、`command`、`paths` が入る。MCP の `tool_name` は `mcp_<server>_<tool>` 形式。[Permission Request](https://kiro.dev/docs/hooks/types/#permission-request) [MCP ツール](https://kiro.dev/docs/hooks/types/#mcp-tool-hooks)

| 終了コード・stdout | Kiro の動作 |
| --- | --- |
| 0 と `{"hookSpecificOutput":{"decision":{"behavior":"allow"}}}` | 権限プロンプトを省略して実行 |
| 0 と `{"hookSpecificOutput":{"decision":{"behavior":"deny","message":"理由"}}}` | 実行をブロックし、理由をエージェントへ返す |
| 2 | 実行を拒否 |
| 0 で有効な判断なし、または0と2以外 | 通常どおりプロンプトを表示 |

複数フックでは deny または終了コード2が allow に優先する。応答の有効範囲はその1回のツール呼び出しで、ルールには保存されない。ポリシーの deny の上書き、入力変更、保護パス・組織・管理プロンプトへの回答はできない。`PreToolUse` の `permissionDecision` などを返してもプロンプトは残る。[Permission Request](https://kiro.dev/docs/hooks/types/#permission-request)

アダプタの `permission_decision` は allow と理由付き deny の応答を生成する。`parse_permission_decision` はデコード済み JSON からその形の判断を読み、有効な判断がなければ `None` を返す。終了コードの評価は Kiro が行う。正規イベント側では、実行前ガードと独立した `permission_request` 拡張が候補になる。

## 拡張提案

| Kiro V3 の能力 | 正規イベント側の拡張候補 |
| --- | --- |
| `PermissionRequest` | `permission_request`。ポリシー評価後の権限プロンプトに対する1回限りの回答として扱う。[公式仕様](https://kiro.dev/docs/hooks/types/#permission-request) |
| `PreToolUse` | 既存のガード型に `pre_tool_use` を追加する候補。ツール実行前のブロック、allow/ask/deny 判断、CLI 3.4.0+ の `hookSpecificOutput.updatedInput` による入力全体の置換を扱う。matcher はツール ID、カテゴリ（read・write・shell・web・spec）、`@mcp`、`@<server>`、個別 MCP ツール（現行公式表記は `@<server>/<tool>`）、正規表現、ワイルドカードを使える。[公式仕様](https://kiro.dev/docs/hooks/types/#pre-tool-use) |
| `SubagentStop` | 子エージェントのターン完了を表す拡張。親セッションの `turn_stop` とは発火条件が異なる。[公式仕様](https://kiro.dev/docs/hooks/types/#subagent-stop-cli-v3-only) |
| `PreCompact` / `PostCompact` | CLI 3.1.0+ の会話圧縮の前後を扱う拡張。[圧縮前](https://kiro.dev/docs/hooks/types/#pre-compaction) [圧縮後](https://kiro.dev/docs/hooks/types/#post-compaction) |
| `PostFileCreate` / `PostFileSave` / `PostFileDelete` | エージェントによるファイル変更を扱う拡張。手動編集は発火対象外。[公式仕様](https://kiro.dev/docs/hooks/types/#file-create) |
| `PreTaskExec` / `PostTaskExec` | spec タスク実行前後を扱う拡張。[実行前](https://kiro.dev/docs/hooks/types/#pre-task-execution) [実行後](https://kiro.dev/docs/hooks/types/#post-task-execution) |
| Stop command の `confirm` | コマンド実行前の対話確認を `turn_stop` のオプションとする候補。[公式仕様](https://kiro.dev/docs/hooks/#confirmation-prompts) |
| `Manual` | CLI V3 の `/hooks` で一覧表示される。CLI に起動手段がないためイベント割り当ては保留。[公式仕様](https://kiro.dev/docs/hooks/types/#manual-cli-v3) |

## 未確認事項

公式 changelog で確認できたのは、CLI 3.10.3 の V3 session で `postToolUse` がツール呼び出し成功後の所見をモデルへ伝え、モデルが次ステップで読み、実行済みの呼び出しは取り消せない、という記述まで。以下は実機では未確認。

- `PostToolUse` の実発火。CLI 3.10.3 の V3 session で実際にフックが動くか。
- 成功後の所見の届き方。`additionalContext` と `decision: "block"` のどちらが CLI 3.10.3 でモデルへ届くか。
- `tool_failure`（失敗時）に所見が届くか。公式 changelog は成功後のみを書く。
- `decision: "block"` 応答に対する CLI の挙動。実行済み呼び出しを取り消せないことは公式確認済みだが、実機で block 応答がどう扱われるかは未確認。
- `PostToolUse` の stdin でツール成功と失敗を判別できるか。特に `tool_response.success` 等のフィールドの有無と意味。
- `UserPromptSubmit` の非ゼロ終了で CLI の送信をブロックできるか、および stdout の扱い。アクションの一般説明には記述があるが、トリガー説明は CLI 固有の動作を明記していない。
- `Stop` の block でセッションを継続した場合の上限と再発火条件。
- `SessionStart` の stdin に入る `hook_event_name` の実機表記。公式例は `agentSpawn`。
- standalone の旧 `"version":"1"` が実際に拒否されるか。公式スキーマに記載されている値は `"v1"`。

## discipline パックの移行に必要な作業

現行の discipline は `clients: ["copilot"]`。Kiro V3 に移す場合のトリガー候補は `start` → `SessionStart`、`pre` → `PreToolUse`、`post` → `PostToolUse`。

`runtime/hook_dispatch.py` の入力解釈、コンテキストを渡す stdout、実行前ガードの判断応答は Copilot 前提。トリガー定義の変換に加え、セッション ID・ツール名・入力・結果の取り込み、文脈追加とガード判断の出力形式を Kiro V3 用に合わせ、発火とブロックを実機で検証する必要がある。
