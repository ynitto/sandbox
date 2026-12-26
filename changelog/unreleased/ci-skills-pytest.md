### ci: statemachine-use と skill-creator のテストを CI で回す

- `.github/workflows/ci.yml` に skills-pytest ジョブを足し、pytest 形式の statemachine-use のテストを回す（依存は PyYAML だけ）。
- unittest 形式の skill-creator のテストは、既存の skills-unittest に加えた。
