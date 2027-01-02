### tools/goalie: 導入するスキルから codd-gate を除外

- `install.py` の「リポジトリ内スキル」から `codd-gate` を外し、既定で導入するスキルを25個にした。`persona-use`・`ltm-use`・`wiki-use` は、これまでどおり標準スキルとして必ず導入する。
- 導入済みの `codd-gate` は削除しない。前回 `codd-gate` を選んでいた環境では、その選択を無視して更新する。手動で削除しても「スキルが入っていません」と警告しない。
