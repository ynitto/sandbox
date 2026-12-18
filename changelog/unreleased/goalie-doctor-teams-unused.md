### goalie: doctor が Teams を使わない構成を異常にしない

- 同期先がウィザードの仮の場所のままで、Teams 用の項目（`mode`・`gitlab_project`）を持つ宛先も無いとき、`doctor` は Teams 用の宛先が無いことを異常にせず「未使用」と表示する。Obsidian だけで使う構成で、点検が常に失敗していた。
- Dagu が PATH に無いことを独立した点検項目にし、対処に入れ方を示す（macOS は `brew install dagu`、ほかは配布ページ）。これまでは DAG の設定の異常として出て、対処が「DAG とパスをそろえる」になっていた。
