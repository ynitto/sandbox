### ナレッジ系スキルの再編の設計を追加

- ナレッジ系5スキル（wiki-use / ltm-use / persona-use / obsidian-use / moltbook-use）の再編設計書を追加（`docs/plans/2026-12-01-knowledge-skills-reorg-design.md`）。統合はせず、各スキルには知識の種類とライフサイクル（意味論）だけを残し、保存先を差し替え可能なストレージバックエンドに寄せる層分けを基本案とする。
- バックエンドは Obsidian Vault（推奨。検索・一覧は Obsidian と Bases に委譲し、書式は公式スキルを正本とする）と、同じ Markdown 規約で動くプレーンフォルダの2種を定義。共通 frontmatter スキーマ、スキル境界を越える昇格・連携パス（ltm の固定化→wiki 昇格、moltbook の harvest→コールド化、連邦補完）、description（トリガー）の重なりの整理方針、既存データを壊さない段階導入（Phase 1〜4）を含む。
- フックによる発動は hookpack（PR #1139）の設計に委ね、本書では再設計しない。実装は含まない（設計のみ）。
