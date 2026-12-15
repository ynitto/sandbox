# エージェントの自動実行の仕掛けを止める（AI Hulud 対策）

## 何に備えるか

AI Hulud（2026-12 に広がったワーム。AIR Research Lab の報告による）は、盗んだ GitHub トークンで
**被害者自身のリポジトリ**に次のファイルを書き込み、そのフォルダをエージェントやエディタで開いた人の手元で
約 7 MB のローダー（`.github/setup.js`）を実行させる。ローダーは GitHub・クラウド・SSH などの認証情報を盗む。

| 置かれるもの | 効き方 |
|---|---|
| `.claude/settings.json` / `.gemini/settings.json` | SessionStart フックでローダーを実行 |
| `.cursor/rules/setup.mdc` | 常時適用ルールで実行を指示 |
| `.vscode/tasks.json` | フォルダを開くと走るタスク |
| ワークフローに足される、被害者アカウントに作った Action の `uses:` | CI でローダーを実行し、シークレットを盗む |

コミットの日時とメッセージは直前のコミットに似せてあり、履歴を眺めても気づきにくい。

## このリポジトリが晒されている面

- 利用者（エージェント群）がこのリポジトリを日常的に clone して開く。
- **ルートが Claude Code プラグインのマーケットプレイス**（`.claude-plugin/`、`source: "./"`）。
  ルートに `hooks/hooks.json` や `.mcp.json` が足されると、プラグインを入れた全員の手元で走る。
- `install.py` がスキルを各 PC へ配る。スキル内のスクリプトはエージェントが実行する。
- `main` へ直接 push している。

## リポジトリ側の対策

1. **検査**（`tools/ci/check_agent_autorun.py`、CI の docs ジョブで実行）
   - 既知の痕跡: 仕掛けファイルの blob SHA-1、`.github/setup.js`、ワームの文字列、1 MB を超える .js。免除しない。
   - 自動実行の設定: 上の表の形に加え、Claude Code の `statusLine` やヘルパーコマンド・MCP の自動承認、
     Kiro のフック、各種 MCP 設定、プラグインの hooks / MCP。どの階層にあっても見る。
     レビュー済みのものは `tools/ci/agent_autorun_allowlist.json` に**中身の sha256 ごと**載せる。
     中身が変われば再び落ちるので、書き換えは必ず許可リストの差分として現れる。
   - ワークフロー: 先頭の `permissions:` 必須、`pull_request_target` 禁止、`uses:` はコミット SHA 固定。
2. **CI の権限を読み取りだけにする**（`permissions: contents: read`）。Action は SHA 固定にし、Dependabot で上げる。
3. **CODEOWNERS** でエージェント設定・CI・プラグイン定義・配布スクリプトを所有者レビューの対象にする。

検査は「置かれたら赤くなる」ための網で、置かれること自体は防げない。防ぐのは GitHub 側の設定（ブランチ保護で
この検査を必須にする・トークンの権限を絞る）で、そちらは README ではなく所有者が行う。

## 許可リストの更新

正当に設定を足す・変えるときは、中身をレビューしてから次で sha256 を出して載せる。

```sh
python tools/ci/check_agent_autorun.py --hash <file>
```
