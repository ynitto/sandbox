### goalie: ウィザードで印付けと原文の保管を設定する

- 確認画面に「印付けの呼び名」（8）と「原文を写すチャンネル」（9）を足した。`--intake-me` と `--intake-allow` でも指定できる。
- 呼び名を指定すると `intake-mark.yaml` を生成し、ハブの `policy.json` の `discovery.enabled` と `discovery.collectors.info_intake.enabled` を有効にする。指定しなければどちらも行わない。
- Obsidian の vault を設定すると、vault の Wiki（既定 `llm-wiki/`）に写す `intake-archive.yaml` を生成する。チャンネルを指定しなければ何も写さない。
- `goalie drift` と `goalie backup` が 2 つの DAG も扱う。
