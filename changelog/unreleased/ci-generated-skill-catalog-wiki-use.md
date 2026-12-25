### ci: 生成スキルカタログの wiki-use を最新化

- `wiki-use` のバージョン更新（1.9.0 → 1.10.0）が生成カタログに未反映で main の docs チェックが失敗していたため、`check_generated_skill_catalog.py --write` で `.github/skills/git-skill-manager/generated/skill-catalog.json` を再生成した。
