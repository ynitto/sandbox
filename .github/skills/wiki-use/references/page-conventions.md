# wiki-use ページ規約

## 目次

- [ページフォーマット](#ページフォーマット)
- [カテゴリ別フォーマット](#カテゴリ別フォーマット)
  - [atom](#atom個別トピックページ)
  - [topic](#topicテーマ別まとめページ)
- [ファイル命名規則](#ファイル命名規則)
- [ウィキリンク形式](#ウィキリンク形式)
- [index.md フォーマット](#indexmd-フォーマット)
- [log.md フォーマット](#logmd-フォーマット)
- [hot.md フォーマット](#hotmd-フォーマット)
- [queries.md フォーマット](#queriesmd-フォーマット)
- [sources/ のフロントマター](#sources-のフロントマター)
- [SCHEMA.md フォーマット](#schemamd-フォーマット)

---

## パス記述の共通ルール

- wiki-use 内で扱うローカルパスは `wiki_root` 起点の相対パスで記述する
- 絶対パス（`/Users/...` や `/home/...`）は使わない
- 例: `atom/attention-mechanism.md`、`topic/transformer-introduction.md`、`meta/hot.md`、`index.md`
- 旧レイアウトではページとメタファイルの配置が `wiki/atoms/`、`wiki/topics/`、`wiki/meta/` になる。

---

## ページフォーマット

Wiki ページの YAML フロントマターの例（atom）:

```yaml
---
title: "<ページタイトル>"
kind: atom
type: concept
aliases: [別名1, 別名2]
tags: [タグ1, タグ2]
created: YYYY-MM-DD
updated: YYYY-MM-DD
last_verified: YYYY-MM-DD
sources:
  - "sources/2026-01-01-example.pdf"
summary: "1文の簡潔な説明（80文字以内）"
confidence: low
status: stable
---
```

- `title`、`kind`、`created`、`updated`、`summary` は必須。
- `kind` は `atom` または `topic` とし、配置（`atom/` または `topic/`）と一致させる。
- `type` は atom のみ必須（concept / term / person / organization / product）。topic では省略する。
- `aliases` はそのページの別名・表記ゆれ・訳語・略称を列挙する（省略可）。`wiki_query.py search` は title と同じ最高重みで参照するため、**異なる表記からのヒット率を大きく上げる**。Obsidian の別名としても機能する。移行・変換で欠落させない。
  - 例: `attention-mechanism.md` に `aliases: [注意機構, アテンション, self-attention]` を付けると「注意機構」「アテンション」「attention」のいずれでも到達できる。
  - 日本語タイトルのページには英語表記を、英語タイトルのページには日本語の訳語・カナを入れておくと効果が高い。
- `tags` は任意。SCHEMA.md の「タグ分類」に登録済みのものだけを使う。
- `created` / `updated` は作成日 / 更新日（YYYY-MM-DD）。
- `sources` は Wiki ルートからの相対パスまたは URL に限る。
- `summary` は query が最初に走査する TL;DR。1文・80文字以内で書き、index.md の1行説明にも使う。
- `last_verified` は主張を出典と照合した日（YYYY-MM-DD、任意・推奨）。内容だけの更新では進めない。
- `confidence` は任意。high / medium / low のいずれかを指定する。新規ページの初期値はソース1件以下なら low、2件以上なら medium。
- `contradicts` は任意。矛盾するページの slug を記録し、上書きせず両方残す。
- `superseded_by` は任意。後継ページの slug を `status: deprecated` とセットで記録する。
- `status` は任意。draft / stable / deprecated のいずれかを指定する。省略時は stable。

---

## 発行日の記載ルール

発行日はページのフロントマターには付けず、**情報ブロックごとに本文内で注記**する。
発行日が不明な場合は付けなくてよい。

**内容が単一ソースの場合**: セクション末尾に一行追記する。
```markdown
## 詳細

[説明テキスト]

*発行: 2024-03-01 / [[source-slug]]*
```

**内容が複数ソースから追記された場合**: 各追記ブロックの末尾に個別に付ける。
```markdown
## 詳細

[ソースAの情報]

*発行: 2024-03-01 / [[source-a]]*

[ソースBの情報]

*発行: 2023-11-10 / [[source-b]]*
```

---

## カテゴリ別フォーマット

### atom（個別トピックページ）

概念・用語・人物・製品・組織など、1つのトピックを扱うページ。
`type` で細分類する（concept / term / person / organization / product）。

```markdown
---
title: "トピック名"
kind: atom
type: concept
created: YYYY-MM-DD
updated: YYYY-MM-DD
sources:
  - "sources/2026-01-01-example.pdf"
summary: "1文の簡潔な説明（80文字以内）"
---

# トピック名

## 概要

[1〜3文で明確に説明する。定義・役割・概要など]

*発行: 2024-03-01 / [[source-slug]]*

## 詳細

[詳しい情報。背景・仕組み・意義など。通算400語以内を目安にする]

## 関連

- [[関連トピック1]]
- [[関連トピック2]]

## 出典

- [ソースタイトル](sources/2026-01-01-example.pdf)
```

`type` 別の書き方の違いは最小限に留める:
- `concept` / `term`: 概要は「定義」として書く
- `person`: 概要は「人物紹介」として書く（所属・業績など）
- `organization` / `product`: 概要は「設立・目的・概要」として書く

---

### topic（テーマ別まとめページ）

複数の atom を横断するまとめ・比較・分析ページ。

```markdown
---
title: "テーマ名"
kind: topic
created: YYYY-MM-DD
updated: YYYY-MM-DD
sources:
  - "sources/2026-01-01-example.pdf"
summary: "1文の簡潔な説明（80文字以内）"
---

# テーマ名

## 概要

[テーマの全体像を1〜3文で説明する]

## 主要なトピック

- [[atom-slug-1]]: 簡潔な説明
- [[atom-slug-2]]: 簡潔な説明

## 詳細

[テーマの詳しい内容・分析・比較]

*発行: 2024-03-01 / [[source-slug]]*

## 関連テーマ

- [[関連トピック1]]

## 出典

- [ソースタイトル](sources/2026-01-01-example.pdf)
```

---

## ファイル命名規則

- **スペース → ハイフン**: `attention-mechanism.md`
- **英数字・ハイフンのみ**: 日本語タイトルはローマ字またはキーワード英語化
- **小文字**: `transformer-architecture.md`（大文字不使用）

例:
| タイトル | ファイル名 |
|---------|-----------|
| Attention Mechanism | `atom/attention-mechanism.md` |
| GPT-4 | `atom/gpt-4.md` |
| Andrej Karpathy | `atom/andrej-karpathy.md` |
| トランスフォーマー入門 | `topic/transformer-introduction.md` |

---

## ウィキリンク形式

内部リンクは Obsidian ウィキリンク形式 `[[ファイル名（拡張子なし）]]` を使用:

```markdown
[[attention-mechanism]]
[[gpt-4]]
```

ページタイトルとファイル名が異なる場合は表示名付き:
```markdown
[[attention-mechanism|Attention Mechanism]]
```

---

## index.md フォーマット

1ページ1行の箇条書き。LLMがqueryで最初に読む羅針盤として使う。
詳細はページ本体が持つので、ここでは最小限の情報に留める。

```markdown
# Wiki インデックス

最終更新: YYYY-MM-DD

## atoms

- [[attention-mechanism]] — スケールドドット積アテンション機構（concept, 2 sources）
- [[gpt-4]] — OpenAIのGPT-4言語モデル（product, 1 source）
- [[andrej-karpathy]] — AI研究者（person, 3 sources）

## topics

- [[transformer-introduction]] — トランスフォーマーアーキテクチャの全体まとめ（1 source）
```

- `summary` はフロントマターの `summary:` フィールドから自動取得される
- `type` と `N sources` はフロントマターから自動取得される
- `update-index` スクリプトが自動でこの形式で追記する

---

## log.md フォーマット

追記専用。新しいエントリを先頭に追加する:

```markdown
# Wiki 操作ログ

## 2026-01-15 15:00 — query

- クエリ: "トランスフォーマーと RNN の本質的な違いは？"
- 保存先: topic/transformer-vs-rnn.md
- キーワード: transformer, rnn

---

## 2026-01-15 14:30 — ingest

- ソース: `sources/2026-01-15-attention-paper.pdf`
- 作成: 8ページ（concepts: 5, entities: 2, topics: 1）
- 更新: 3ページ
- 主な追加概念: attention-mechanism, self-attention, multi-head-attention

---

## 2026-01-10 10:00 — init

- Wiki を初期化しました
- wiki_root: ~/Documents/wiki
```

`— query` エントリは `save-query` コマンドが自動で追記する（Karpathy パターン）。

---

## hot.md フォーマット

`meta/hot.md` は直近 20 件の取り込みページを維持するコンテキストキャッシュ:

```markdown
# Hot Pages（最近のコンテキスト）

最終更新: YYYY-MM-DD

<!-- 新しい取り込みで上書きされる。最大20件 -->

- [[attention-mechanism]] — 2026-01-15 更新
- [[self-attention]] — 2026-01-15 作成
- [[multi-head-attention]] — 2026-01-15 作成
```

---

## queries.md フォーマット

`meta/queries.md` は query 操作で価値があると判断されたクエリを蓄積するナビゲーション用メタファイル。
最大50件を維持し、古いエントリは自動で削除される。

**queries.md は topic/ ページへのナビゲーション補助**が目的。
知識の本体は topic ページが持つ。クエリテキストはその入口にすぎない。

```markdown
# Queries（価値あるクエリの記録）

最終更新: YYYY-MM-DD

<!-- query で価値ある回答が生まれたクエリを記録する。最大50件 -->

- **[クエリ文]** → [[answer-slug]] (YYYY-MM-DD) #keyword1 #keyword2
- **[クエリ文]** (YYYY-MM-DD) #keyword
```

- `→ [[slug]]` は回答を保存したトピックページへのウィキリンク（省略可）
- `#keyword` はタグ（省略可）
- `save-query` スクリプトが自動で追記する（queries.md と log.md の両方に記録）

クエリ操作の完全な記録は log.md が持つ（Karpathy パターン: log.md は ingests・queries・lint passes を管理）。

---

## sources/ のフロントマター

`wiki_ingest.py copy --source <パス> [--url <URL>] [--name <ファイル名>]` は原文を `sources/` に保存し、Markdown のフロントマターに次の項目を付与・更新する。

```yaml
---
source_url: "https://example.com/article"
ingested: YYYY-MM-DD
sha256: "<SHA-256 の16進表記（64桁）>"
---
```

- `source_url` は取得元の URL（任意）。
- `ingested` は取り込み日（YYYY-MM-DD）。
- `sha256` はフロントマターを除いた本文の SHA-256 ハッシュ（任意。Markdown のコピー時に記録する）。lint が本文と照合して改変を検出する。

`sources/` に保存した原文は変更しない。PDF など Markdown 以外のファイルは元の内容のまま保存する。

---

## SCHEMA.md フォーマット

`wiki_init.py` が初期生成するWiki構造の定義書。
**LLMとユーザーが協力して育てる**ライブドキュメント。
lintの結果、運用で気づいたルール、ドメイン固有の規約などを随時追記する。

```markdown
# Wiki スキーマ

このファイルは Wiki の構造・規約を定義します。LLM はこのファイルを参照して
一貫したページを作成・更新してください。このファイル自体を LLM とユーザーが
協力して育てることで、ドメインに最適化された Wiki 運用ルールを確立していく。

## ディレクトリ構造

- `atom/`    — 個別トピックのページ（概念・用語・人物・製品・組織など）
- `topic/`   — 複数 atom を横断するまとめ・比較・分析ページ
- `sources/` — 取り込み元の原文（変更しない）。`sources/assets/` はページが参照する画像など
- `meta/`    — hot.md（最近のコンテキスト）、queries.md（価値あるクエリ）

## ページ規約

- フロントマター必須: title, kind, created, updated, summary
  - `kind`: atom | topic（配置と一致させる）
  - `type`: atom のみ必須（concept | term | person | organization | product）。topic では省略する
  - `aliases` は任意。別名・表記ゆれ・訳語・略称を列挙すると検索ヒット率が上がる（search は title と同じ重みで参照）。移行・変換で欠落させない
  - `sources` には wiki 相対パスまたは URL など、解決可能な識別子だけを書く
  - `summary` は query が最初に走査する TL;DR。1文・80文字以内
  - `last_verified`（任意・推奨）: 主張を出典と照合した日。内容だけの更新では進めない
  - `confidence`（任意）: high | medium | low。新規ページは単一ソースなら low、複数ソースなら medium から始める
  - `contradicts`（任意）: 矛盾するページの slug。上書きせず両方残す
  - `status`（任意）: draft | stable | deprecated（省略時は stable）。deprecated では `superseded_by` に後継ページの slug を書く
- `tags` は「タグ分類」に登録済みのものだけを使う
- ウィキリンク形式: [[ファイル名]]（拡張子なし）
- ファイル名: 英小文字 + ハイフン（例: attention-mechanism.md）
- 各ページに `## 関連` セクションを設け、関連ページをリンクする

## タグ分類

（使うタグはここに先に登録する。未登録のタグは lint が警告する）
<!-- 例: - `architecture` — 設計・構造に関するページ -->

## 運用ルール

- sources/ の原文は変更しない。取り込み時に `ingested` と `sha256` のフロントマターを付け、改変は lint が検出する
- ページを更新したら `updated` を進める。出典と照合したら `last_verified` も進める
- 複数のエージェントが並行して作業する場合は、hot.md を `meta/hot-<担当名>.md` に分けてよい（全員が全ファイルを読み、書くのは自分の分だけ）
- この SCHEMA.md は短く保つ。エージェントが毎回読む前提の長さにする

## このWikiのドメイン

（このWikiが扱うテーマ・領域をここに記入してください）

## カスタムルール

（このWikiに特有の運用ルール・強調したい観点があれば追記してください）
```
