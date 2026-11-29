### tools/goalie

- 目標の状態を `.goalie/state-events.jsonl` のスナップショットと更新イベントから再構築するようにした。既存の `state.json` は初回保存で取り込み、外部読み取り用の実体化キャッシュとして引き続き更新する。
