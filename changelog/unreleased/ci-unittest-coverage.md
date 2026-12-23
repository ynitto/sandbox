### ci: テストはあるのに CI で回っていなかった unittest スイート 24 本を CI に入れる

- `.github/workflows/ci.yml` の python matrix に 4 ジョブを足した。skills-unittest（wiki-use・ltm-use・obsidian-use・moltbook-use・doc-drift-detector）、change-watch-agents（ci-triage・notify・merge-followup・decision-stagnation・ticket-verify）、small-tools（quota-alert・dagu-failure-digest・changelog-collect・codd-gate・gitguard・cloud-waste-inventory・efficiency-report・gitea-sync-bot・gitlab-mail-teams・nightly-check-digest・skill-feedback-digest・upkeep-health-check・weekly-report）、skill-installer。
- どれも Python 3.11 と PyYAML だけで通る。pytest 形式のスイートと、openpyxl などが要る Office 系 builder のテストはまだ入れていない。
