# Goalie 集約Markdownの正規フォーマット

集約側は Goalie のインストール済みバージョンが返すこの書式に従う。書き出し用の契約であり、旧形式の読み取り互換は新規出力に使わない。例はすべて架空の投稿。

## 書式（schema_version 1、集約側の正規スキーマ）

**新規・再集約の出力はこの形式に統一する。** Teams、メール、会議などで別のスキーマを作らない。投稿の属性はすべてファイル先頭の YAML frontmatter に置き、原文は Markdown の本文に置く。分割された書式の読み取り互換は移行のためだけに残す。

```markdown
---
schema_version: 1
source: teams
scope: 開発/general
visibility: public
thread_id: t1
updated_at: 2026-12-26T10:30:00+09:00
count: 2
posts: [{"id":"p1","posted_at":"2026-12-26T09:00:00+09:00","author":"田中","channel":"開発/general","visibility":"public","url":"https://example.invalid/p1"},{"id":"p2","posted_at":"2026-12-26T09:30:00+09:00","author":"佐藤","deleted":true}]
---

## [post:1] 親投稿

金曜までに確認をお願いします。

## [post:2] 返信
```

| 欄 | 型・要件 |
|---|---|
| schema_version | 必須、1 |
| source, scope | 必須、空でない文字列。source は取得元の種類、scope は同一IDの名前空間（メールボックス、チャンネル等） |
| updated_at | 集約側は必ず書く。取得成功のタイムゾーン付き ISO 8601 時刻。新着なしでも更新 |
| visibility | public / private。省略可。置き場所・共有上限・強制非共有の制約を越えない |
| thread_id, channel, title, kind | 任意。投稿の同名欄へ継承（kind は厳しい方） |
| observed_at | 任意。版の日時の既定値 |
| count | 投稿数。集約側は必ず書く。省略時は posts の要素数で照合する |
| posts | 必須。JSON 配列（YAML の flow sequence として **1 行**）。順序と見出しの連番が対応。1 投稿でも配列。0 投稿は [] と count: 0 |

投稿オブジェクトは次の項目に揃える。行中の YAML の属性は固定した名前を使い、ファイル全体の `id` や本文中の旧属性行・HTML投稿コメントを投稿の境界として併用しない。文字列は JSON の二重引用符で囲み、制御文字は JSON としてエスケープする。重複キー・重複 ID は禁止。

| 項目 | 型・要件 |
|---|---|
| id | 必須、安定した文字列（投稿の同一性は source + scope + id） |
| posted_at | 必須、タイムゾーン付き ISO 8601（明示削除なら版の日時で代用可） |
| author | 必須文字列（明示削除なら省略可） |
| channel | 取得元内の場所（旧 container）。thread_id とは別 |
| thread_id | 任意。スレッド/会議開催回の安定ID |
| visibility | public / private（旧 share）。省略可 |
| url | Teams などの元リンク |
| title | メールの件名（旧 subject）等。無ければ見出し |
| to | メールの宛先。文字列または文字列の配列（未取得は省略） |
| deleted, needs_reply | 任意、JSON boolean |
| kind, status, assignee, due_at, thread_rule | 任意文字列（本人の担当は self、完了は done、通知の thread_rule は gitlab / jira / system） |
| observed_at, updated_at, edited_at | 任意、版のタイムゾーン付き ISO 8601 時刻 |

各投稿の本文の直前は必ず `## [post:N] 題`（題は省略可、N は 1 始まりの配列順）。次の投稿見出しまでが本文。通常の Markdown 見出し・HTML コメント・コードフェンスは本文のままでよいが、フェンス外の予約見出し `## [post:N]` に一致する原文を含む場合は、集約側で別形式にエスケープするか書き出しを停止し、投稿の境界として混入させない。コードフェンスは必ず閉じる。空行を除き、原文の内容を変えない。frontmatter は UTF-8 で 64 KiB・256 行以内（超える集約は安定した小さな単位に分割する）。BOM・CRLF 可。件数・連番・ID が合わないファイルは保留する。欠落や `status: removed` だけを削除とはみなさない。

## メールの例（非共有）

```markdown
---
schema_version: 1
source: mail
scope: outlook
visibility: private
updated_at: 2026-12-26T10:30:00+09:00
count: 1
posts: [{"id":"m1","posted_at":"2026-12-26T10:00:00+09:00","author":"送信者","title":"件名","to":["user@example.invalid"],"thread_id":"mail-t1","kind":"mail"}]
---

## [post:1] 件名

原文です。
```

## 取得成功・投稿なしの例

```markdown
---
schema_version: 1
source: teams
scope: 開発/empty
visibility: public
updated_at: 2026-12-26T10:30:00+09:00
count: 0
posts: []
---
```

これは該当範囲に保持する投稿が 0 件の場合の例。新着がない場合でも、既存の投稿を消さず時刻だけ更新する。

## ID・版・削除

- `source + scope + id` は不変の投稿ID。タイトル、本文、並び順、取得時刻で採番し直さない。分割しても同じ ID を保つ。
- 版の日時は投稿の `observed_at` → `updated_at` → `edited_at` → ファイルの `observed_at` → `updated_at` → 投稿の `posted_at` の順で最初の値を使う。編集・削除・表示や判定用属性の変更時は版の日時を進める。古い取得で新しい版を戻さない。同時刻の削除を優先し、同時刻の内容の競合は保留する。
- 削除は取得元で確認した `deleted: true` のみ。投稿 ID と有効な版の日時を残す。ファイルや投稿が一時的に欠けても削除とはしない。
- 同じ集約単位は同じパスに書き、一時ファイルから置換する。取得・集約失敗時は既存の結果と取得位置を維持する。

## 共有の境界

- 外の集約側が共有・非共有を別フォルダに振り分ける。非共有原文は Git・共有同期・検索索引の外に置く。迷ったら非共有。visibility は明示を推奨するが省略可。
- Goalie の `posts.sources` の public 登録が共有の上限。未登録は非共有。ファイル・投稿の区分が異なる場合は厳しい方、非共有置き場は常に非共有。
- `teams-chat`・`teams-dm`・`teams-meeting`・`meeting` のソース、Teams のチャット・DM・会議の位置（source/scope/channel/フォルダ）、種類が `chat`・`dm`・`meeting` のものや未知の kind は常に非共有。kind にはこれらを明示する。既知の他の kind は `channel`・`thread`・`post`・`announcement`・`mail`・`email`・`task`・`ticket`・`document`。
- 書き出す前に振り分けを検査する。共有側に非共有が混入した回は失敗にする。非共有をモデルへ渡すには別の明示設定が必要。
- 集約本文は原文のまま保存する。集約側で LLM 要約に置き換えない。

導入前はダミーの新規・再実行・編集・明示削除・非共有を検証し、ハブを設定した後で `goalie posts check --dir HUB` に警告がないことと実際に読んだ ID・版・区分を照合する。棚卸し件数だけを合格条件にしない。
