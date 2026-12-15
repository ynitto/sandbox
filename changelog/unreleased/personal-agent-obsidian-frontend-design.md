### パーソナルエージェント: Obsidian をフロントエンドにする設計を追加

- goalie にフィードとアイデア（提案の一覧と採否）を足し、閲覧・判定・依頼の投入を Obsidian アプリで行う設計書 `docs/guides/personal-agent/obsidian-frontend.md` を追加した。Teams は通知とクイック承認の口とし、どちらの判定も既存の採否台帳に記録する。
- 提案・フィード・依頼のノートを vault の `agent/` に置き、ナレッジの `llm-wiki/` と分けた。人と goalie の書き込み欄を分ける規約、採用するプラグイン（Bases、Meta Bind、Tasks、Templater、QuickAdd）の選定根拠、実装の段階と未確認のことを記した。
- 設計書に 2 章を足した。§12 は Obsidian での非同期チャット（スレッド 1 件 = ノート 1 枚、`submit_seq` による送信、発言のハッシュによる二重処理の防止、進捗の表示、Kiro の高速レーンと通常レーンの使い分け）で、§13 は「〇〇を使って」というツール指示を job の項目にして存在の検証・証拠の要求・成否の学習を行う設計。詳細は `obsidian-frontend/chat.md` と `obsidian-frontend/tool-directives.md` に分け、スレッドの Bases・テンプレート・ノート例をサンプルに足した。
- Bases の定義、提案ノート、依頼テンプレートのサンプルを `docs/guides/personal-agent/obsidian-frontend/` に置き、パーソナルエージェントと goalie の README から設計書へリンクした。実装は含まない。
