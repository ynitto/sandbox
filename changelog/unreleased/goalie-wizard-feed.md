### goalie: ウィザードで出来事のフィードを選べるようにした

- 確認画面の 10 と `--feed on|compare|off` で、`obsidian.json` の `feed.intake` と `policy.json` の `info_intake.harvest` を書く。選ばなければ手で書いた設定を変えない。
- 選択を `setup-state.json` に残し、`goalie drift` が食い違いを知らせ、`goalie backup` が `obsidian.json` を控える。
