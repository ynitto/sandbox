### skill-installer: `--audit-skills` に script-candidate 区分を追加

- 導入済みスキルの `SKILL.md` に計算・集計・合計・件数・日付の差・calculate・total・count などの語があり、スキル内に `scripts/` も実行ファイルも無い場合、スキルごとに最初の該当行1件を `script-candidate` として表示する。本文は表示しない。
- `script-candidate` は決まった計算を AI に暗算させていないか見直す目印であり、スクリプト化すべきという判定ではない。総数の行に別枠で件数を添え、終了コードには影響させない。
