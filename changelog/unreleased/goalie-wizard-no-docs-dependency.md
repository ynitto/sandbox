### パーソナルエージェントの初期設定ウィザードと Obsidian の初期配置が docs を読まないようにした

- Obsidian の `agent/` に配る雛形を `tools/goalie/setup_assets/obsidian-agent/` に同梱し、ここからコピーするようにした。配られる内容は変わらない。ガイドのサンプルとの一致はテストで確かめる。
- ウィザードの案内で、docs 配下のガイドや設計書の場所を表示しないようにした。業務係の設定は `tools/goalie/README.md` の該当する節を案内する。
- ウィザードで Goalie の配置先に不足している Obsidian の雛形を補い、配置先からも初期設定できるようにした。
