### goalie で Teams の原文をナレッジに写す

- 情報インテークの原文を、許可したチャンネルだけ Vault の Wiki の `sources/` にスレッドごとに写す `intake_archive.py` を追加した。モデルは使わない。
- 本文が変わった投稿は差し替え、削除された投稿は本文を除く。入力に無いだけの投稿は消さない。題と要約は原文から作らず、添付は写さない。
- DAG の例 `dags/intake-archive.example.yaml` を追加した（未検証）。構成図と Obsidian 時系列図（6）に流れを足した。
