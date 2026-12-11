### table-spec-extractor: 依存を入れる前でも `init` と `save --dry-run` を動かせるようにする

- `run.py` が起動時に neo4j と openpyxl を読み込んでいたため、依存を入れるための `init` が ImportError で止まっていた。Neo4j を使う処理とファイルの解析は、使うサブコマンドの中で読み込むようにした。
- `save --dry-run` も Neo4j のライブラリ無しで動く。
- ローカルスナップショットとプロファイル設定を UTF-8 で読み書きする。Windows で日本語を含む表を保存したときの文字化けや書き込み失敗を防ぐ。
