### teams-sharepoint-bridge-agent: 依頼 JSON の `target` で振り先の自動選択を使える

- `target` に登録した宛先の名前か `auto` を入れると、固定表（`teams_machines`）があってもその宛先に振る。固定表のタグ名を入れたときと、`target` が無いときは固定表を使う。
- `target` で振った依頼の結果を元の投稿に返せるよう、台帳に返信先を残す（GitLab に上げる宛先は従来どおり）。
- 設定の生成（`configure.py`）は `teams_machines` が無い宛先表でも使える。
