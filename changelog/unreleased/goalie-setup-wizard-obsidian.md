### goalie 設定ウィザードで Obsidian の vault を自動検出

- Obsidian のアプリ設定から vault を検出し、対話で選択できるようにしました。`--yes` は開いている vault を優先します。
- Copilot と Kiro のレジストリに Obsidian の設定を補い、vault 内に Wiki フォルダを用意します。既存の設定値を保持し、明示されたフォルダ backend は表示します。
- `--obsidian-vault`、`--no-obsidian`、`--obsidian-wiki-dir` を追加しました。
