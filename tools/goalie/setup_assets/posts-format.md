# Goalie 集約Markdownの読み取り仕様

これはこのバージョンの Goalie が読める入力と利用する情報の説明です。集約Markdownと投稿メタデータの仕様・生成・更新・保管は外の集約側が所有します。Goalie は読み取り専用で、投稿単位の属性を生成・移動・変換・追記・削除しません。未知の属性は読み取り対象外で、集約ファイルにはそのまま残ります。以下の例は架空データによる読み取り可能な形式の例であって、集約側の書式を統一する要求ではありません。

## ファイル全体で読む情報（UTF-8、schema_version 1）

| 欄 | 読み取り条件 |
|---|---|
| schema_version | 必須、1 |
| source, scope | 必須、空でない文字列。取得元と ID の名前空間 |
| updated_at | 任意。タイムゾーン付き ISO 8601、版の日時の既定値。省略・経過時間だけでは警告しない。0 件時も省略可 |
| visibility | public / private。省略可。置き場所・共有上限・強制非共有に従う |
| thread_id, channel, title, kind, observed_at | 任意。投稿の既定属性・版の日時として読む |
| count | 投稿数。あれば投稿境界と照合する。JSONコメント・配列形式では省略可（0 件時は count: 0 または posts: []）。旧属性行形式の複数投稿は必須 |

frontmatter の読み取り上限は 64 KiB・256 行以内。UTF-8 BOM・CRLF・LF を読める。

## 投稿ごとに Goalie が利用する情報

下記は既知の属性と読み替え。集約側でどの属性を保存するか、どの名前を用いるかは集約側の仕様。Goalie はこれらを内部項目として読み、元のメタデータには関与しない。

| 利用する情報 | 読める属性と条件 |
|---|---|
| ID | id / post_id / external_id / message_id、必須で安定した値 |
| 投稿日時 | at / posted_at / 日時 / date / datetime、タイムゾーン付き ISO 8601（JSON コメントでは at も可。明示削除なら版の日時で代用可） |
| 書き手 | author（任意。省略・空文字・空白・JSON null は書き手不明として警告しない） |
| 場所 | container / channel（JSON コメントでは container も可） |
| スレッド | thread_id（任意、source と scope の中で一意） |
| 共有区分 | share / visibility（JSON コメントでは share も可）、public / private、省略可 |
| 元リンク | url |
| 題・件名 | subject / title（JSON コメントでは subject も可）、無ければ見出し等 |
| 宛先 | to（JSON 文字列または文字列配列） |
| 削除 | deleted（任意）。JSON boolean の true/false、またはタイムゾーン付き ISO 8601 削除日時の文字列。省略は未削除 |
| 返信待ち | needs_reply、JSON boolean 等 |
| その他 | kind, status, assignee, due_at, thread_rule, observed_at, updated_at, edited_at |

**通常投稿の必須は ID・タイムゾーン付き日時・本文だけ**（ファイルの必須は schema_version・source・scope）。明示削除では本文が不要で、投稿日時は有効な版の日時で代用できる。削除日時指定なら削除日時で代用する。それ以外の投稿属性は任意。書き手不明を架空の名前や本人扱いで補わない。

JSON の構文・件数・区切りが矛盾し投稿境界を確定できない場合はファイルを保留する。境界と ID が確定した投稿で日時や本文に不備がある場合は、その投稿だけを警告・保留して正常な投稿は読む。欠落は削除扱いにしない。新しい未知のメタデータを Goalie が書くことはなく、非共有の宣言も緩めない。

## HTML コメント形式（投稿の近くに属性を置く例）

Markdown本文のフェンス外で独立した `<!-- post {JSON} -->` 行を投稿境界として読む。直前の見出し（空行可）を題にし、次の投稿までを本文とする。count があるときは照合し、無いときは一意の投稿 ID とコードフェンスの終端を検査する。コードフェンス内のコメントは原文であり投稿境界にしない。行頭（空白3個以内）の通常の HTML コメント `<!-- ... -->` 内のコードフェンス・見出しも原文として保持し、区切りとは扱わない。通常コメントが閉じていない、または投稿コメントが入れ子になっている場合は境界不明として保留する。同一ファイルで別の投稿境界形式を混在させない。

```markdown
---
schema_version: 1
source: teams
scope: 開発/general
visibility: public
thread_id: t1
updated_at: 2026-12-26T10:30:00+09:00
---

# 親投稿

<!-- post {"id":"p1","at":"2026-12-26T09:00:00+09:00","author":"","container":"開発/general","share":"public","url":"https://example.invalid/p1","extra":{"任意":"保存側の属性"}} -->

金曜までに確認をお願いします。

# 返信

<!-- post {"id":"p2","at":"2026-12-26T09:30:00+09:00","author":"佐藤","deleted":"2026-12-26T10:00:00+09:00"} -->
```

## メールの例（非共有）

```markdown
---
schema_version: 1
source: mail
scope: outlook
visibility: private
updated_at: 2026-12-26T10:30:00+09:00
---

# 件名

<!-- post {"id":"m1","at":"2026-12-26T10:00:00+09:00","author":"送信者","subject":"件名","to":["user@example.invalid"],"thread_id":"mail-t1","kind":"mail"} -->

原文です。
```

## 投稿なしの例

```markdown
---
schema_version: 1
source: teams
scope: 開発/empty
visibility: public
count: 0
---
```

これは該当範囲に保持する投稿が 0 件の場合の例。今回の取得で新着がないことは既存投稿の削除を意味しない。

## そのほかに読める形式

- frontmatter の `posts` に JSON 配列を **1 行**で書き、本文の `## [post:N] 題` と順序・件数を照合する形式（既に変換済みのファイルもそのまま読める）。
- frontmatter に id を置く単一投稿形式（本文全体が投稿）。
- `## 題` の直後に key: value の属性行を続ける複数投稿形式（count 必須）。

どの形式でも Goalie による形式変換は不要。明示的な `posts normalize` はBOM除去・改行LF統一に加え、投稿境界をまたぐ恐れがない未終端のコードフェンスのみ末尾に閉じ記号を追加する。既存の本文・投稿メタデータは変更しない。通常の HTML コメント内のコードフェンスは補完しない。投稿境界の候補がフェンス内にある場合やコメント境界不明の場合はファイル全体を保留し、`--details` で端末上の相対パス・理由を表示できる。

## ID・版・削除

- `source + scope + id` は不変の投稿ID。タイトル、本文、並び順、取得時刻で採番し直さない。分割しても同じ ID を保つ。
- 版の日時は投稿の `observed_at` → `updated_at` → `edited_at` → ファイルの `observed_at` → `updated_at` → 投稿の `posted_at` の順で最初の値を使う。編集・削除・表示や判定用属性の変更時は版の日時を進める。古い取得で新しい版を戻さない。同時刻の削除を優先し、同時刻の内容の競合は保留する。
- 過去分の再生成でも、同じ投稿版で Goalie が読む本文・属性を変えない。実際に変わった場合は集約側でその版の日時（例: `observed_at`）を進める。単なるファイル書き出し直しや改行の正規化だけで新しい版にしない。
- 削除は取得元で確認した `deleted: true` または `deleted: "2026-12-26T10:00:00+09:00"` の明示だけ。false・省略は未削除。true の場合は上記の通常の版日時を使う。日時文字列の場合は、その削除日時自体を版とし、ファイルの取得・更新日時や投稿の observed_at 等で上書きしない。投稿 ID を残し、本文は不要。日付だけ、タイムゾーンなし、不正な日時、元の投稿日時より前の削除日時は保留する。ファイルや投稿が一時的に欠けても削除とはしない。
- 取得・集約・書き込み・取得位置の管理は集約側の責務。Goalie は原文と投稿メタデータを更新しない。

## 共有の境界

- 外の集約側が共有・非共有を別フォルダに振り分ける。非共有原文は Git・共有同期・検索索引の外に置く。迷ったら非共有。visibility は明示を推奨するが省略可。
- Goalie の `posts.sources` の public 登録が共有の上限。未登録は非共有。ファイル・投稿の区分が異なる場合は厳しい方、非共有置き場は常に非共有。
- `teams-chat`・`teams-dm`・`teams-meeting`・`meeting` のソース、Teams のチャット・DM・会議の位置（source/scope/channel/フォルダ）、種類が `dm`・`meeting` のものや未知の kind は常に非共有。種類が `chat`・`group-chat`・`groupchat`・`チャット`・`グループチャット` の場合は種類だけで非共有にせず、置き場所・visibility・取得元の上限に従う。過去の非共有記録は自動的に共有へ戻さない。既知の他の kind は `channel`・`thread`・`post`・`announcement`・`mail`・`email`・`task`・`ticket`・`document`。
- 書き出す前に振り分けを検査する。共有側に非共有が混入した回は失敗にする。非共有をモデルへ渡すには別の明示設定が必要。
- 原文の保存形式と要約生成は集約側の責務。Goalie は読んだ原文と既存属性を使用する。

導入前はダミーの新規・再実行・編集・明示削除・非共有を検証し、ハブを設定した後で `goalie posts check --dir HUB` に警告がないことと実際に読んだ ID・版・区分を照合する。棚卸し件数だけを合格条件にしない。
