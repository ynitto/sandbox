# wiki-use 設定リファレンス

## 設定の保存先

wiki-use の設定は `skill-registry.json` の `skill_configs.wiki-use` セクションに統合されています。

```
{agent_home}/skill-registry.json
```

`agent_home` は `wiki_utils.py` の `get_agent_home()` で決定される（`.claude`、`.copilot`、`.kiro`、`.codex` のいずれか）。

---

## 設定例

`skill-registry.json` 内の該当セクション:

```json
{
  "skill_configs": {
    "wiki-use": {
      "wiki_root": "~/Documents/wiki"
    }
  }
}
```

---

## フィールド説明

| フィールド | 必須 | デフォルト | 説明 |
|-----------|------|-----------|------|
| `wiki_root` | レガシーモードで必須 | なし | 既存 Wiki のルート。移行後も元の場所を残す。 |
| `backend` | 任意 | Vault 設定に従う | `folder` または `obsidian`。 |
| `store_root` | folder で必須 | なし | フォルダストアのルート。相対パスと `~/` は使用時に絶対パスへ解決する。 |

`backend` または `store_root` が明示されている場合にストア経由モードになる。両方ない場合は既存の `wiki_root` を使う。ストア経由モードでは `backend` を優先し、省略時は wiki-use の Vault 関連設定、または同じレジストリの obsidian-use に `vault` / `vault_name` があれば `obsidian` を選ぶ。それ以外は `folder` を選ぶ。

Obsidian の Wiki ルートは obsidian-use の `vault` と `wiki_dir`（既定は `llm-wiki`）から解決する。解決できない場合、ストア CLI は vault.py の既定設定を使う。index.md や hot.md などを維持する操作には、解決できる Wiki ルートが必要。

フォルダストアを新設するには `python scripts/wiki_init.py --backend folder --store-root PATH` を使う。ノートは `atom/`・`topic/` 等の kind ディレクトリに置き、目録は直下の `index.md`、付随ファイルは `meta/` に置く。

## 既存 Wiki の移行

1. `python scripts/wiki_migrate.py --dry-run` で変換と検証を試す。検証は一時ディレクトリで行う。
2. `python scripts/wiki_migrate.py` を実行する。既定の移行先は `<wiki_root>-store`。`--to DIR` で変更できる。
3. 移行ツールはページを共通形式でコピーし、atom/topic の件数と全ページの題で検索できることを確認してから、設定を `backend: folder` と絶対パスの `store_root` に切り替える。

元の Wiki と `wiki_root` の設定は保持する。検証に失敗した場合、設定は切り替わらない。既にストア経由の Wiki や、既存ノートがある移行先は拒否する。SCHEMA.md と hot.md、queries.md、log.md の内容もコピーする。

---

## Obsidian Vault と統合する場合

Obsidian Vault 内に wiki_root を設定すると、Obsidian でそのまま閲覧・編集できる。

```json
{
  "skill_configs": {
    "wiki-use": {
      "wiki_root": "~/Documents/ObsidianVault/llm-wiki"
    }
  }
}
```

`[[ページ名]]` 形式のリンクは Obsidian のウィキリンクとして機能する。

---

## デフォルト動作（設定未作成時）

`skill-registry.json` の `skill_configs.wiki-use` が存在しない場合、`wiki_utils.py config` はエラーを返す。
`wiki_init.py` を実行して設定を作成してから使用すること。

---

## `wiki_utils.py config` の出力例

```
registry_path : ~/.copilot/skill-registry.json
wiki_root     : ~/Documents/wiki

wiki_root exists : True
```

---

## ディレクトリ構造の詳細

`wiki_init.py` が以下の構造を作成する:

```
<wiki_root>/
├── wiki/
│   ├── atoms/                ← 個別トピックページ（概念・用語・人物・製品・組織）
│   │   └── .gitkeep
│   ├── topics/               ← テーマ別まとめページ
│   │   └── .gitkeep
│   └── meta/
│       ├── hot.md            ← 最近のコンテキストキャッシュ（直近20件）
│       └── queries.md        ← 価値あるクエリの記録（直近50件）
├── SCHEMA.md                 ← このWikiの構造・規約定義（LLMと共に育てる）
├── index.md                  ← 全ページの目録（1ページ1行の箇条書き）
├── log.md                    ← 操作ログ（追記専用）
└── .graphifyignore           ← グラフに入れないファイル（graphify を使うとき）
```

graphify を使うと、グラフが `graphify-out/` にできる（[ingest のグラフ更新](op-ingest.md#グラフを更新するgraphify-があるとき)）。
Obsidian Vault に置くなら、Obsidian の除外ファイルに `graphify-out/` を足す。

ソースデータは wiki_root 外で管理する（取り込み前に保全済みであることを前提とする）。
