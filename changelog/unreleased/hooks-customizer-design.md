### hooks カスタマイズツール（hookpack）の設計を追加

- 宣言的なフック定義から Copilot / Kiro / Claude Code 向けのフック設定を生成する共通基盤の設計書を追加（`docs/plans/2026-12-01-hooks-customizer-design.md`）。moltbook-use と obsidian-use で重複しているフックの配管（イベント対応付け、印付きインストーラ、ルール外出し、索引照合）を一般化する。
- 対象はリポジトリ内スキルに限らず、Obsidian 公式 `obsidianmd/obsidian-skills` のような外部スキルもフックのトリガー対象とする。書式スキルは自作せず、公式スキルの導入・更新とフックによる発動のきっかけ付けをツールの役割とする。
- 実装は含まない（設計のみ）。ツール名は hookpack を推奨候補として未決事項に残す。
