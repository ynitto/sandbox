### Obsidian 公式スキル7本の導入と obsidian-use の痩身

- Obsidian 公式スキル集 `obsidianmd/obsidian-skills` の7本（obsidian-markdown / obsidian-bases / json-canvas / obsidian-cli / obsidian-headless / defuddle / knap）を、コミット `9c9560a`（2026-11-26）に版を固定して `.github/skills/` へ無改変で取り込んだ。各スキルに MIT ライセンス（`LICENSE`）と出典メモ（`SOURCE.md`）を同梱する。
- obsidian-use（1.3.0 → 1.4.0）: 公式と重複する references 5本（obsidian-markdown / obsidian-bases / json-canvas / obsidian-cli / defuddle）を削除し、SKILL.md の案内を公式スキルへの参照に切り替えた（hookpack 設計 PR #1139 §5.3 の決定どおり）。実行コード（vault.py）、wiki 手順（references/wiki.md）、markitdown 変換パイプライン、フック一式は残す。
- README のスキル一覧を 94 → 101 スキルに更新し、生成スキルカタログを再生成した。
