### ci: エージェントの自動実行の仕掛けを検査する（AI Hulud 対策）

- `tools/ci/check_agent_autorun.py` を追加。開いただけでコマンドが走るエージェント／エディタ設定（hooks・常時適用ルール・folderOpen タスク・MCP・プラグインのフック）、AI Hulud の既知の痕跡、コミット SHA に固定していない Action を CI で落とす。レビュー済みの設定は `tools/ci/agent_autorun_allowlist.json` に中身の sha256 ごと載せる。
- CI のワークフローを `permissions: contents: read` にし、Action をコミット SHA に固定した。Dependabot で更新する。
- `.github/CODEOWNERS` でエージェント設定・CI・プラグイン定義を所有者レビューの対象にした。
