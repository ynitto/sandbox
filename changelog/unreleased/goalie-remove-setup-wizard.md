### goalie: `setup_wizard.py` を削除

- 案内だけになっていた `setup_wizard.py` を削除した。導入・更新は `python tools/goalie/install.py`、設定は `goalie system setup` を使う。
- 配置先に残った `setup_wizard.py` は、`goalie system setup` の「旧設定・旧経路の点検と削除」で選んで消せる。
- `goalie system setup` がまだ無い版を配置している環境では、自動更新が止まる。一度だけ、リポジトリを `git pull` してから `install.py` を実行する。
