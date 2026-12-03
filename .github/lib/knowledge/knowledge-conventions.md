# 共通ノート規約と昇格・連携パス

## 共通 frontmatter スキーマ

3つの既存スキーマの共通部分を土台に、種別ごとの追加フィールドを名前空間で分ける。

| フィールド | 必須 | 内容 | 出典 |
|---|---|---|---|
| `title` | ✓ | ノートの題（ファイル名と一致させる） | 3スキーマ共通 |
| `kind` | ✓ | 知識の種類：`persona` / `memory` / `atom` / `topic` / `memo` / `shared`。どのスキルの管轄かを示す | 新設（wiki の `type` と obsidian の `scope` を寄せる） |
| `type` | kind による | atom の細分類（concept / term / person / organization / product）など | wiki-use / obsidian-use |
| `tags` | - | 検索用タグ | 共通 |
| `aliases` | - | 別名・訳語・略称。検索のヒット率を上げる | wiki-use / obsidian-use |
| `sources` | - | 出典（URL・タイトル・パス） | wiki-use / obsidian-use |
| `summary` | ✓ | 1〜2文の要約。索引と関連性判断に使う | 共通 |
| `created` / `updated` | ✓ | 作成日 / 更新日 | 共通 |
| `id` | memory は ✓ | `mem-YYYYMMDD-NNN`。ライフサイクル管理（rate / consolidate の追跡）に使うため memory だけ必須とする | ltm-use |
| `status` | memory は ✓、atom / topic は任意 | memory は `active` / `archived` / `deprecated`。atom / topic は `draft` / `stable` / `deprecated`（省略時は `stable`） | ltm-use / wiki-use |
| `last_verified` | 任意（atom / topic） | 主張を出典と照合した日（YYYY-MM-DD）。内容だけの更新では進めない | wiki-use |
| `confidence` | 任意（atom / topic） | high / medium / low。単一ソースで作ったページは low から始める | wiki-use |
| `contradicts` | 任意（atom / topic） | 矛盾するページの slug。上書きせず両方残す | wiki-use |
| `superseded_by` | 任意（atom / topic） | 後継ページの slug。`status: deprecated` とセットで使う | wiki-use |
| `ltm:` 名前空間 | - | access_count / user_rating / share_score / memory_type / importance / retention_score / consolidated_from 等のライフサイクル管理値。**他の kind のノートには付けない** | ltm-use |
| `links`（本文） | - | 関連ノートは本文の `## 関連` に `[[題]]` で書く（frontmatter の related は使わない） | wiki-use / obsidian-use の方式に寄せる |

persona-use の profile / preferences / expertise は散文のまま persona_home に置き、共通スキーマの対象外とする（決定事項6）。

## 昇格・連携パス

スキルの境界を越える移動を、次のパスとして定義する。各パスは「入口の条件」「変換」「行き先での扱い」を持ち、実装はストレージ層と各スキルのコマンドが分担する。

| パス | 条件（現行の実績値） | 変換と行き先 |
|---|---|---|
| **ltm → moltbook（共有）** | share_score ≥70 で候補、≥85 で自動。importance: critical の保存時も対象 | privacy gate を通して publish（`--source-layer ltm`）。元の memory は home に残る（公開は複製） |
| **wiki → moltbook（共有）** | 再利用価値の高い atom / topic を作ったとき | privacy gate を通して publish（`--source-layer wiki`） |
| **ltm consolidate → wiki（昇格）** | consolidate でエピソード群が意味・手続き知識に蒸留され、かつ「世界・ドメインの知識」として長期に参照されるもの | 蒸留結果を atom / topic として wiki 側へ移し、元の memory には行き先へのリンク（consolidated_to に相当）を残す。運用知のままのものは ltm に残す（全部を wiki へ移さない） |
| **moltbook → ltm / wiki（コールド化）** | harvest の条件（投稿からの経過時間と否定の手がかりの有無、質問は回答済み） | CI の harvest が管理リポジトリ内 `knowledge/` へファイル化する現行方式を維持しつつ、ファイル化した知見をローカルのバックエンドへ取り込む経路（kind: shared として ltm 側、参照知識は wiki 側）を定義する |
| **連邦補完（検索の連携）** | recall / query の実行時 | 自層の検索の後に moltbook search を呼び、出典を「Moltbook（共有）」と明示する現行方式を、パス定義として共通化する（各 SKILL.md への直書きをやめる） |
| **persona ↔ ltm（重複回避）** | 保存時のルーティング（common.instructions.md「記憶の3レイヤ」） | 移動パスは作らない。「ユーザーはどんな人か」は persona、「どう対処したか」は ltm とし、取り違えたら正しいレイヤへ保存し直す現行ルールを維持する。同じ観察を両方に書かない |

- ltm の shared スコープ（git）は、上の表の共有パス（Moltbook）に一本化せず ltm 内に残す（決定事項4）。昇格は home → shared →（必要なら）moltbook へ publish の一方向に整理し、逆向きの書き戻しは作らない。

## 蒸留・昇格

1. **生の記録**に、作業で起きたことや観察を追記する。
2. **整理された理解**に、記録から得た事実・概念・判断をまとめ、根拠を参照できるようにする。
3. **規範の候補**に、繰り返し観測された学びから導いた行動ルール案を置く。
4. **ナレッジベースの外**に、人が承認したルールを指示書・Skill・Hook / Lint として定着させる。

同じ学びが2回なら指示書・Skill、3回以上なら Hook / Lint への昇格を提案する。既定値は[元記事](https://zenn.dev/luup_developers/articles/ai-agent-personal-knowledge-design)に由来する経験則で、実データに基づく値ではない。`distill` の引数で調整できる。

[goalie の設計 §5.6](../../../docs/plans/2026-12-02-goalie-multigoal-design.md) に沿って、コマンドは候補を提案する。Discovery への引き渡しでは、人が候補 JSON と根拠を確認し、必要に応じて修正してから登録する。自動登録・自動昇格は行わない。

昇格先をルールの正本とする。二重管理を防ぐため、ナレッジ側の規範候補からルール本文を除き、決定理由と昇格先へのリンクだけを残す。

## 既存ノートの変換

| 変換元 | kind とフィールド | 関連ノート |
|---|---|---|
| ltm memory | `kind: memory`。id / status / title / tags / summary / created / updated は共通部に保持。access_count / last_accessed / user_rating / correction_count / share_score / promoted_from / memory_type / importance / consolidated_from / consolidated_to / retention_score は `ltm:` に移す | `related` を本文末尾の `## 関連` に移す |
| wiki | atoms 配下は `atom`、topics 配下は `topic`。配置で判定できない場合は `type: topic` を topic、それ以外を atom とする。type は保持する。v2 フィールド（`last_verified` / `confidence` / `contradicts` / `superseded_by` / `status`）はそのまま保持する | パス配列 `related` を本文末尾の `## 関連` に移す |
| Obsidian | `knowledge/` は atom、`projects/`・`envs/` は memo。配置で判定できない場合は `scope: knowledge` を atom、それ以外を memo とする。共通 kind が既にあれば保持し、旧フックメモの kind（bug / tip / fact / decision）は `memo_kind` へ移す。scope と type は保持する | 既存の本文リンクを保持する |

- 移せる `related` 配列の各要素は、ファイル名の末尾の `.md` を除いた題で `- [[題]]` とする。空配列のリンク追加は省略する。変換できない値や未知フィールドは元の名前で保持する。移動先に異なる値がある場合は変換をエラーにする。
- 共通の必須項目が欠けている場合、title はファイル名の拡張子を除いた部分、summary は本文の最初の非空・非見出し行（なければ title）を使う。created は updated（なければ元ファイルの更新日）、updated は created で補う。ltm の id と status は元データに必要。
- ファイル移行はコピー、件数と検索回帰の検証、保存先の切り替えの順に行う。

## 派生データ

graphify 等はスキル側の任意機能とし、生成物は正本フォルダの外か専用の派生フォルダに置く（決定事項8）。再生成可能な検索索引や埋め込み索引は正本フォルダの外に置く（決定事項3）。
