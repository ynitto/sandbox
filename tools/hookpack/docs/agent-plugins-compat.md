# hookpack の Agent Plugins 1.1 互換

## 互換マトリクス

| 正規イベント | Agent Plugins | 変換時の注意 |
| --- | --- | --- |
| `session_start` | `SessionStart` | セッション開始時 |
| `prompt_submit` | `UserPromptSubmit` | プロンプト送信時 |
| `prompt_transformed` | 対応なし | 本文変換トリガーがないため省略 |
| `pre_tool_use` | `PreToolUse` | 正規7種に加えた [Kiro V3 互換の拡張候補](kiro-v3-compat.md) |
| `tool_success` | `PostToolUse` | 成功時だけに絞れない |
| `tool_failure` | `PostToolUse` | 失敗専用トリガーがなく、成否判別はハンドラ側で行う |
| `turn_stop` | `Stop` | ターン終了時 |
| `session_end` | 対応なし | 1.1 に `SessionEnd` がないため省略 |

## 配置とスキーマ

プラグイン直下に `hooks.json` を置く。ルートは `$schema` と `hooks` のみ。
`$schema` は `https://agent-plugins.org/schemas/1.1.0/hooks.schema.json` で、`plugin.json` の `$schema` とバージョンを合わせる。アダプタが生成するのは `hooks.json` だけ。

`hooks` はイベント名ごとに空でないハンドラ配列を持つ。定義がなければ `{}` も有効。
ハンドラには必須の `command` と任意の `args`、`extensions`（オブジェクト）だけを指定できる。このアダプタは `extensions` を生成しない。

- `command` は単一の実行ファイル名（`node` など）か `./` で始まるプラグイン相対パス。シェル文字列、絶対パス、`..` セグメントは使えない。
- 引数は文字列配列 `args` に分ける。空配列なら出力しない。`${PLUGIN_ROOT}` と `${PLUGIN_DATA}` はクライアントが `args` 内だけで一度テキスト置換し、再帰展開しない。
- 各ハンドラはプラグインルートを作業ディレクトリとする新規プロセスで起動し、環境変数 `PLUGIN_ROOT` と `PLUGIN_DATA` を受け取る。

## 変換例

リポジトリ直下で実行する。入力ファイルを省略するか `-` を指定すると標準入力を読む。

```sh
echo '[{"name":"開始","event":"session_start","command":"node","args":["${PLUGIN_ROOT}/start.js"]}]' |
  python tools/hookpack/adapters/agent_plugins.py - > hooks.json
```

`name` は診断に使い、出力には含めない。`enabled: true` は出力に定義があることで表し、`false` の定義と未対応イベントは警告して省略する。
`description`、`timeout`、`confirm`、`matcher` と未知のキーは項目ごとに警告して落とす。**`matcher` を落とすと全ツールが対象になる。**
成否の区別が失われる場合も警告する。成功用と失敗用を両方登録すると成否にかかわらず両方が毎回実行される。
警告は定義名とイベントを添えて標準エラーに出し、変換結果は標準出力に書く。

## 対応クライアントと限界

2026年12月16日の[発表](https://vercel.com/changelog/agent-plugins-1-1-brings-portable-hooks-to-agents)時点の対応一覧は ChatGPT・Codex、GitHub Copilot、Google Antigravity、Grok Build、Kiro。Claude Code は一覧外。対応クライアントは上記5イベントすべてを実装する。

[フック仕様](https://agent-plugins.org/plugin-authors/hooks)では stdin に UTF-8 のイベント JSON を受け、stdout は無出力かイベントごとに許可された JSON オブジェクトに限る。
変換対象は定義のみで、イベント JSON の形や `additional_context`、`decision` などの応答は変換しない。discipline ランタイムは Copilot 前提のままで、そのままでは動作しない。実機未検証。
