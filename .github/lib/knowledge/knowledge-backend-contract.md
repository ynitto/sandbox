# ナレッジ保存先の CLI 契約

スキルは `knowledge_store.py` を subprocess で呼ぶ。保存形式は [共通ノート規約](knowledge-conventions.md) に従う。通常の成功時は stdout に UTF-8 の JSON を1件出力する。convert は Markdown を出す。

## バックエンドとグローバルオプション

設計 §5.4 の設定解決では、呼び出し側が `skill-registry.json` の `skill_configs.<スキル名>.backend` を優先する。未指定時は Vault 設定があれば obsidian、なければ folder を選ぶ。CLI は解決結果を引数で受け取り、直接起動時の既定は folder とする。

| オプション | 意味 |
|---|---|
| `--backend folder\|obsidian` | コマンド名の前に指定する。既定は folder |
| `--root DIR` | folder の保存ルート。obsidian では Vault パスの上書きに使う。省略時は vault.py の Vault 設定を使う |
| `--index-dir DIR` | folder の索引ディレクトリ。コマンド名の前に指定する |
| `--obsidian-wiki-root` | obsidian の `--root` を Vault 内の Wiki ディレクトリとして渡す。obsidian-use に Vault の設定が無いときは、`.obsidian` を持つ一番近い上位フォルダを Vault とみなす |
| `--vault-py PATH` | 委譲先。省略時は `KNOWLEDGE_STORE_VAULT_PY`、リポジトリ内の `.github/skills/obsidian-use/scripts/vault.py`、インストール済みの兄弟スキルの順に解決する |

## フォルダバックエンド

ノートを `<root>/<kind>/<title>.md` に保存する。読むときは、goalie が集めた投稿から書く `<root>/digest/` も対象にする（非共有の `private/digest/` は読まない）。ログは `<root>/meta/log.md` に置く。

索引の `index.json` は正本フォルダの外に置く。置き場所は `--index-dir DIR`、環境変数 `KNOWLEDGE_STORE_INDEX_DIR`、`<root の親>/<root 名>.knowledge-index/` の順に解決する。索引にはノートのメタ情報（aliases・sources を含む）、本文、root 相対パス・更新時刻・サイズ等のマニフェストを格納する。`get`・`search`・`list`・`links` は、索引の欠落・破損や実ファイルとの差異を検出すると自動で再構築する。外部編集や `put` の変更は次の読み取りに反映される。索引の再利用・再構築にかかわらず、従来の走査と同じ検索順位と結果を返す。

索引はマニフェストで鮮度を検証する派生キャッシュであり、索引ディレクトリは正本フォルダと同じ信頼境界に置く。
配置を変更する場合は、各呼び出しで `--index-dir` または環境変数 `KNOWLEDGE_STORE_INDEX_DIR` を一貫して使う。

| コマンド | 引数と処理 | 成功出力 |
|---|---|---|
| `put` | 必須は `--title`・`--kind`（persona / memory / atom / topic / memo / shared）・`--summary`。memory では `--id`（`mem-YYYYMMDD-NNN` 形式）と `--status`（active / archived / deprecated）も必須。`--type` とカンマ区切りの `--tags`・`--aliases`・`--sources`、繰り返し可能な `--meta key=value` を指定できる。`--meta ltm:share_score=85` は入れ子の管理値となる。本文は `--body-file PATH` または `--body TEXT`、両方省略すると新規ノートの本文は空になり、既存ノートの本文は保持される。同じ kind と題の既存ノートは created と未指定のメタ情報を保持し、updated を更新する | `{"path": "...", "frontmatter": {...}}` |
| `get` | `--title` または `--id` で1件取得する。folder で同じ値が複数ある場合や該当がない場合はエラー | `{"path": "...", "frontmatter": {...}, "body": "..."}` |
| `search` | `--query` は必須。`--kind` で絞れる。`--limit` は正整数、既定10。大文字小文字を区別せず、最高一致点で降順に並べる。title 完全100、部分80、aliases 60、tags 40、summary 20、本文10 | `[{"title": "...", "kind": "...", "path": "...", "score": 100, "summary": "..."}]` |
| `list` | `--kind`・`--tag` で絞れる。タグは完全一致 | title / kind / type / tags / summary / created / updated / id / status / path を持つオブジェクトの配列。未設定値は null |
| `links` | `--title` は必須。本文の wikilink を調べ、出リンク、被リンク、存在しない宛先を返す。宛先のパス、拡張子 .md、表示名、見出しを除いて題を比較する。コードの中の `[[ ]]` は数えない | `{"outgoing": [...], "backlinks": [...], "broken": [...]}`。各配列は題の文字列 |
| `log` | `--message` は必須。空白を1文字ずつにまとめ、ローカル日時で `- YYYY-MM-DD HH:MM メッセージ` を追記する。meta は自動作成 | `{"path": "..."}` |
| `distill` | [蒸留候補の棚卸し](#蒸留候補の棚卸し)を参照 | `{"candidates": [...]}` |
| `index` | 索引を再構築し、`<root>/index.md` に生成コメントと kind ごとの一覧（`- [[題]] — summary`）を出す。summary が空の場合は題のみ | `{"index": ".../index.json", "notes": 1, "listing": ".../index.md"}` |
| `convert` | `--from ltm\|wiki\|obsidian` と `--file PATH` が必須。規約どおり変換し入力は読み取り専用。バックエンド選択と root は不要 | Markdown |

`--meta` は専用引数があるフィールドと日付の上書きを受け付けない。スカラー、インラインリスト、ブロックリスト、1階層のマッピングを扱う。専用引数のない値も保持する。JSON のファイルパスは絶対パス。

`put` で既存ノートを更新すると frontmatter を共通形式に正規化して書き直すため、frontmatter 内のコメントは保持されない。

`search` の `score` はバックエンドに依存する。フォルダバックエンドは一致したフィールドに応じた重み付け整数を返す。Obsidian バックエンドは委譲先の `vault.py` がスコアを返さないため null を返す。

## 蒸留候補の棚卸し

`knowledge_store.py --root DIR distill [--since YYYY-MM-DD] [--skill-threshold N] [--hook-threshold N] [--include-proposed]`

- `<root>/meta/log.md` の `- YYYY-MM-DD HH:MM メッセージ` 形式の行を読む。メッセージの前後空白を除去し、連続空白を1つにまとめて Unicode の casefold を適用する。正規化後の完全一致で集計する。LLM や意味的な類似判定は使わない。
- `--since` は指定日を含む。それ以降の行だけで件数と日付範囲を集計する。
- しきい値は正整数。既定値の `--skill-threshold 2` と `--hook-threshold 3` は元記事に由来し、実データに基づく値ではない。hook のしきい値以上なら `"hook"`、それ以外で skill のしきい値以上なら `"skill"` を提案する。
- stdout に JSON オブジェクトを1件出力する。候補は `count` の降順、同率なら `first_seen` の昇順、それも同じならログ内の登場順。出典の `line` は1始まりの物理行番号で、`sources` はログ順。
- 新規候補を `<root>/meta/distill.md` に Markdown の箇条書きとして記録する。各行の JSON に `observation`・`count`・提案日（`date`）・`suggestion` を保存する。同時実行時の記録更新は同じディレクトリの `distill.lock` で調停する。記録済みの観察は正規化文言の完全一致で除外し、`--include-proposed` で再掲できる。再掲分は履歴に追記しない。
- 成功は終了コード0。ログが無い場合や空の場合も `{"candidates": []}` を返す。ファイル操作エラーは1、不正な日付や引数は2。
- Obsidian では `--backend obsidian --root DIR --obsidian-wiki-root` をコマンド名の前に指定し、Wiki ルートのログを直接読む。Vault ルートや `--root` の省略は終了コード2。`vault.py` への委譲は行わない。

```json
{"candidates":[{"observation":"check the index","count":2,"suggestion":"skill","first_seen":"2026-12-01","last_seen":"2026-12-02","sources":[{"date":"2026-12-01","line":2},{"date":"2026-12-02","line":3}]}]}
```

## Obsidian バックエンド

- `search` は `vault.py search --json --paths` に委譲し、返されたファイルから契約のメタ情報を組み立てる。kind を指定した場合は Vault 側で絞ってから limit を適用する。Vault の順序を保持し、score は null。Obsidian CLI が使えない場合は vault.py の文字列一致を使い、stderr に通知する。
- `search` と `list` は、読めないノートを飛ばして stderr に知らせる。
- `get` は `vault.py note --read` に委譲し、返されたファイルを共通規約で読む。
- `links` は `vault.py links --contract`、`log` は `vault.py log --json` に委譲する。
- `put` は `vault.py note` に委譲する。memory は `note --json` の書き込み結果からパスと frontmatter を返す。他の kind は `note --read` で取得し、本文の追記やタグ等の統合は Vault の規則に従う。
- memory は scope にかかわらず `<wiki_dir>/memory/<題>.md` に置く。`--id` は `mem-YYYYMMDD-NNN` 形式、`--status` は `active` / `archived` / `deprecated` が必須。`--meta` は繰り返し指定でき、`ltm:key=value` は `ltm:` 配下に保存する。予約キーはフォルダ版と同じく検証エラーとなる。memory 以外への `--id`・`--status`・`--meta` も検証エラー（終了コード2）。
- memory の同題更新はフォルダ版と同様に `created` と未指定のメタ情報を保持し、`updated` を更新する。本文を指定したときは差し替え、省略したときは既存の本文を保持する。新規作成時は本文を省略できる。Vault の秘密情報チェックは memory の本文にも適用する。
- `list` は `vault.py list --paths` に委譲し、絶対パスと契約のフィールドを返す。 `--tag` は取得後に完全一致で絞る。
- `index` はフォルダバックエンド専用。Vault の一覧は Obsidian の Bases が担う。

### Vault の試行コマンド

`vault.py note --kind memory --title TITLE --summary SUMMARY --id ID --status STATUS [--meta KEY=VALUE ...] [--body TEXT | --body-file PATH] [--json]` で memory を作成・更新できる。`note --read --id ID` で取得したノートの絶対パスを確認できる。

`vault.py list [--kind KIND]` は wiki_dir 配下をファイルから読み、Vault 相対の path を含むメタ情報の JSON 配列を返す。kind は各ノートの frontmatter の生値を返し、未設定の場合は null。フックメモの `kind: tip` などの旧来の分類値は Phase 1 の一覧で正規化しない。共通形式への正規化には `knowledge_store.py convert --from obsidian --file PATH` を使える。

`vault.py migrate-kind [--dry-run]` は変更対象の Vault 相対パスを JSON 配列で返す。kind があるノート、meta 配下、SCHEMA.md は対象外。dry-run ではファイルへの書き込みを行わない。

新規のフックメモは知識種別を kind に、`memo --kind` の細分類を memo_kind に保存する。旧フックメモの kind は移行対象から外れ、これまでどおり読み取れる。

## 終了コード

| コード | 意味 |
|---|---|
| 0 | 成功。`--help` は通常のヘルプを stdout に出す |
| 1 | 実行時エラー。ファイル操作、対象ノートなし、vault.py の探索や呼び出しの失敗など |
| 2 | 引数や入力の検証エラー、バックエンドが対応していない操作 |

エラー時は stderr に `{"error": "..."}` を1件出す。
