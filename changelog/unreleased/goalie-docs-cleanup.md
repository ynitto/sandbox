### goalie の文書を現行実装に合わせ、不要物を削除

- `intake.sources`（未登録は非共有）・Teams チャット/DM/会議の常時非共有・集約マークダウンの `count` 必須・エスケープ/フェンス・版判定フィールドの優先順を README・ガイド・ガイドライン・設計書に明記した。
- ナレッジのまとめ（`knowledge_digest`、既定で有効、止め方は `enabled: false`）を個人向けガイド・Obsidian フロントエンド説明・図 3 種（時系列・配線・全体）に反映し、生成物を再生成した。
- `goalie intake check` が `goalie.json` の `intake` の未知キーを警告して終了コード 1 を返すようにした。
- 参照ゼロの死コード（`today_view.control_values`、`personal_ops.TRACE_DEFAULT_ID`、`discipline.RULE_IDS`）と、印付け台帳の旧版（version 1）の互換受理を削除した。現行版以外の台帳はエラーになるため、旧台帳が残っている場合は消してから使う。
