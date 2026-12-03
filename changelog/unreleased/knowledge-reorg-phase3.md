### ltm-use の保存先を知識バックエンドへ寄せ、Wiki 昇格と連邦補完を追加

- ltm-use の home スコープの保存・取得を共通保存 CLI（フォルダ / Obsidian バックエンド）経由にし、記憶ノートを共通 frontmatter 形式（`ltm:` 名前空間）で読み書きする。バックエンド未設定の環境では従来の保存先を使う。
- TF-IDF / 埋め込みの索引を再生成可能な派生物として正本フォルダの外へ移した。
- 既存の記憶を変換し、件数・検索・取得結果を検証してから設定を切り替える移行ツール `ltm_migrate.py` を追加した（移行元データは残す）。Obsidian バックエンドでも memory を `<wiki>/memory/` へ保存できるようになった。
- `consolidate_memory.py --to-wiki` で蒸留結果を Wiki へ昇格し、`recall_memory.py --federate` で Moltbook の共有記憶を出典付きで補完できるようにした。
