# ナレッジ保存先の CLI 契約

スキルは `knowledge_store.py` を subprocess で呼ぶ。保存形式は [共通ノート規約](knowledge-conventions.md) に従う。通常の成功時は stdout に UTF-8 の JSON を1件出力する。convert は Markdown を出す。

## バックエンドとグローバルオプション

設計 §5.4 の設定解決では、呼び出し側が `skill-registry.json` の `skill_configs.<スキル名>.backend` を優先する。未指定時は Vault 設定があれば obsidian、なければ folder を選ぶ。Phase 1 の CLI は解決結果を引数で受け取り、直接起動時の既定は folder とする。

| オプション | 意味 |
|---|---|
| `--backend folder\|obsidian` | コマンド名の前に指定する。既定は folder |
| `--root DIR` | folder の保存ルート。obsidian では Vault パスの上書きに使う。省略時は vault.py の Vault 設定を使う |
| `--vault-py PATH` | 委譲先。省略時は `KNOWLEDGE_STORE_VAULT_PY`、リポジトリ内の `.github/skills/obsidian-use/scripts/vault.py`、インストール済みの兄弟スキルの順に解決する |

## フォルダバックエンド

ノートを `<root>/<kind>/<title>.md` に保存する。検索・一覧・リンク走査は kind ディレクトリ直下の Markdown を毎回読む。Phase 1 では索引ファイルを作らない。将来の派生索引は正本フォルダの外に配置できる。ログは `<root>/meta/log.md` に置く。

| コマンド | 引数と処理 | 成功出力 |
|---|---|---|
| `put` | 必須は `--title`・`--kind`（persona / memory / atom / topic / memo / shared）・`--summary`。memory では `--id`（`mem-YYYYMMDD-NNN` 形式）と `--status`（active / archived / deprecated）も必須。`--type` とカンマ区切りの `--tags`・`--aliases`・`--sources`、繰り返し可能な `--meta key=value` を指定できる。`--meta ltm:share_score=85` は入れ子の管理値となる。本文は `--body-file PATH` または `--body TEXT`、両方省略すると新規ノートの本文は空になり、既存ノートの本文は保持される。同じ kind と題の既存ノートは created と未指定のメタ情報を保持し、updated を更新する | `{"path": "...", "frontmatter": {...}}` |
| `get` | `--title` または `--id` で1件取得する。folder で同じ値が複数ある場合や該当がない場合はエラー | `{"path": "...", "frontmatter": {...}, "body": "..."}` |
| `search` | `--query` は必須。`--kind` で絞れる。`--limit` は正整数、既定10。大文字小文字を区別せず、最高一致点で降順に並べる。title 完全100、部分80、aliases 60、tags 40、summary 20、本文10 | `[{"title": "...", "kind": "...", "path": "...", "score": 100, "summary": "..."}]` |
| `list` | `--kind`・`--tag` で絞れる。タグは完全一致 | title / kind / type / tags / summary / created / updated / id / status / path を持つオブジェクトの配列。未設定値は null |
| `links` | `--title` は必須。本文の wikilink を調べ、出リンク、被リンク、存在しない宛先を返す。宛先のパス、拡張子 .md、表示名、見出しを除いて題を比較する | `{"outgoing": [...], "backlinks": [...], "broken": [...]}`。各配列は題の文字列 |
| `log` | `--message` は必須。空白を1文字ずつにまとめ、ローカル日時で `- YYYY-MM-DD HH:MM メッセージ` を追記する。meta は自動作成 | `{"path": "..."}` |
| `convert` | `--from ltm\|wiki\|obsidian` と `--file PATH` が必須。規約どおり変換し入力は読み取り専用。バックエンド選択と root は不要 | Markdown |

`--meta` は専用引数があるフィールドと日付の上書きを受け付けない。スカラー、インラインリスト、ブロックリスト、1階層のマッピングを扱う。専用引数のない値も保持する。JSON のファイルパスは絶対パス。

`put` で既存ノートを更新すると frontmatter を共通形式に正規化して書き直すため、frontmatter 内のコメントは保持されない。

`search` の `score` はバックエンドに依存する。フォルダバックエンドは一致したフィールドに応じた重み付け整数を返す。Obsidian バックエンドは委譲先の `vault.py` がスコアを返さないため null を返す。

## Obsidian バックエンド

- `search` は `vault.py search --json --paths` に委譲し、返されたファイルから契約のメタ情報を組み立てる。kind を指定した場合は Vault 側で絞ってから limit を適用する。Vault の順序を保持し、score は null。Obsidian CLI が使えない場合は vault.py の文字列一致を使い、stderr に通知する。
- `get` は `vault.py note --read` に委譲し、返されたファイルを共通規約で読む。
- `links` は `vault.py links --contract`、`log` は `vault.py log --json` に委譲する。
- `put` と `list` の委譲は Phase 2 以降。Phase 1 では終了コード2を返す。Vault に対する直接の `vault.py list` は Phase 1 の試行として利用できる。
- wiki-use の保存先切り替え、ltm-use の保存 I/O 移行、moltbook-use のコールド化先切り替えは Phase 2 以降で行う。

### Vault の試行コマンド

`vault.py list [--kind KIND]` は wiki_dir 配下をファイルから読み、Vault 相対の path を含むメタ情報の JSON 配列を返す。kind は各ノートの frontmatter の生値を返し、未設定の場合は null。フックメモの `kind: tip` などの旧来の分類値は Phase 1 の一覧で正規化しない。共通形式への正規化には `knowledge_store.py convert --from obsidian --file PATH` を使える。

`vault.py migrate-kind [--dry-run]` は変更対象の Vault 相対パスを JSON 配列で返す。kind があるノート、meta 配下、SCHEMA.md は対象外。dry-run ではファイルへの書き込みを行わない。

新規のフックメモは知識種別を kind に、`memo --kind` の細分類を memo_kind に保存する。旧フックメモの kind は移行対象から外れ、これまでどおり読み取れる。

## 終了コード

| コード | 意味 |
|---|---|
| 0 | 成功。`--help` は通常のヘルプを stdout に出す |
| 1 | 実行時エラー。ファイル操作、対象ノートなし、vault.py の探索や呼び出しの失敗など |
| 2 | 引数や入力の検証エラー、Phase 1 未対応の操作 |

エラー時は stderr に `{"error": "..."}` を1件出す。
