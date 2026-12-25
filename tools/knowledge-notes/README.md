# knowledge-notes

ソースごとの外部アダプタ（取得スクリプト）が渡す投稿を、Vault の Wiki のスレッドノートに書く共通の書き込み・検査の部品。
goalie などの読み手はノートと稼働の記録だけを読む。

- 使い方: [取得スクリプトの作り方](../../docs/guides/knowledge-notes.md)
- 設計: [取り込み整理の設計](../../docs/plans/2026-12-25-goalie-knowledge-intake-design.md)
- `knowledge_notes.py`: 書き込み・検査・稼働の記録（正本。goalie 側の写しは `sync_copy.py` で同期）
- `adapters/`: Teams・メール・会議の参照アダプタ
- テスト: `python -m pytest tools/knowledge-notes/test`
