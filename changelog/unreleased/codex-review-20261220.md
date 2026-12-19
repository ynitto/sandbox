### codex-review: clipit・goalie の不具合を修正（2026-12-20）

- ClipIt の電卓で `tan(11*pi/2)` など未定義の式が巨大な数値を返していた問題を修正した。
- goalie のフィード／情報インテークで、完了済みイベントの台帳削除後の ID 再利用、ノート作成失敗時の再試行、シンボリックリンク経由の誤書き込み、不正な JSON・NaN・重複 ID・壊れた台帳・未閉鎖 frontmatter への対処を修正した。
- goalie の Obsidian 受付で、接頭辞が正しい未展開 Templater ID の理由表示と、ID 重複時に受付済みノートの既存 `progress` を上書きする問題を修正した。
