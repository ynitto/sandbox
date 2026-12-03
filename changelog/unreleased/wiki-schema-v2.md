### wiki-use: スキーマ v2（フロントマター＋フォルダ配置）

- ページのフロントマターに `kind`（atom / topic）を必須化し、`last_verified` / `confidence` / `contradicts` / `superseded_by` / `status` を任意フィールドとして追加。`sources` は解決可能な識別子（wiki相対パスまたは URL）に限定し、`summary` を query が最初に走査する TL;DR と位置付けた。
- 新規 Wiki のフォルダ配置を `atom/` / `topic/` / `sources/` / `meta/` に統一し、内側の `wiki/` フォルダを廃止。旧レイアウト（`wiki/atoms` 等）も検出して読み書きでき、lint が移行を促す。移行元として v2 レイアウトも `wiki_migrate.py` で扱えるようにした。
- `wiki_ingest.py` に `copy`（原文を `sources/` へ保全し `ingested` / `sha256` / `source_url` を付与）と `stamp`（`last_verified` / `confidence` 等の初期値・更新を書き込む）を追加。
- lint に出典パスの実在、`last_verified` の陳腐化（`--stale-days`、既定180日）、title / aliases の重複、未登録タグ、`sources/` の sha256 照合、kind の欠落・配置不一致の検査を追加。
- `knowledge_store.py` の wiki 変換が単数形フォルダ（`atom` / `topic`）からも kind を判定できるようにし、同期コピーを更新。共通スキーマ文書にも v2 フィールドを追記した。
