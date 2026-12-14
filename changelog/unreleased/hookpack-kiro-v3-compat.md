### hookpack: Kiro V3 の定義変換を追加

- 正規イベントと CLI 2.x のフック定義を Kiro V3 の standalone 形式へ変換し、移行時の制約と実機未確認事項を文書化した。
- moltbook-use と obsidian-use が生成する Kiro V3 フックのスキーマ版を `v1` に修正した。
- 変換 CLI はロケールによらず標準出力・標準エラーを UTF-8 で出す（Windows での日本語出力対応）。
