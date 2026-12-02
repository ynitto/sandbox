# ナレッジ系スキルの再編の設計

- 対象: `.github/skills/` のナレッジ系5スキル（wiki-use / ltm-use / persona-use / obsidian-use / moltbook-use）と、共通基盤（ストレージ層・ノート規約）の新設
- 作成: 2026-12-01
- 関連: `docs/plans/2026-12-01-hooks-customizer-design.md`（hookpack。フック発動はそちらが担う。本書はフックの詳細を再設計しない）、`.github/instructions/common.instructions.md`「記憶の3レイヤ」（保存先ルーティングの正典）

## TL;DR

- ナレッジ系スキルは5つあり、意味論（何を・どう育てるか）はそれぞれ違うのに、保存の仕組み（Markdown＋frontmatter、索引、設定解決）を各スキルが個別に持っている。さらに wiki の知識ベースが wiki-use と obsidian-use の2実装に分かれている。
- 再編の基本案は「統合」ではなく「層分け」：各スキルには**知識の種類とライフサイクル（意味論）だけを残し**、保存先は**差し替え可能なストレージバックエンド**に寄せる。
- バックエンドは2種を用意する。推奨は **Obsidian Vault**（検索・タグ・一覧は Obsidian と Bases に任せ、書式は公式スキル `obsidianmd/obsidian-skills` を正本とする）。Obsidian が無い環境向けに、同じ Markdown 規約で動く**プレーンフォルダ**バックエンドを用意し、スキル側の操作（save / recall / ingest / query 等）はどちらのバックエンドでも同じ意味を持つ。
- スキルの境界を越える移動（ltm の固定化→wiki への昇格、moltbook の harvest→コールド化、persona と ltm の重複回避）は「昇格・連携パス」として共通規約で定義し、各スキルが個別に相手を呼び合う現行方式を、パス定義への参照に置き換えていく。
- 移行は既存データ（ltm の蓄積、wiki のページ、persona ファイル）を壊さない順序で行う。Phase 1 は規約とバックエンド定義の策定＋1スキル（obsidian-use の wiki）での試行。

## 1. 背景

### 1.1 ユーザーの要望

利用者から、「wiki-use、ltm-use、persona-use、obsidian-use、moltbook-use とナレッジに関するスキルが乱立している。ローカルは Obsidian で管理するのを推奨、ただしなくてもできるようにして、各スキルの特性を活かしつつ再編したい」との要望があった。本書はその企画・設計である。

### 1.2 調査した既存資産（5スキルの実物）

5スキルの SKILL.md と references・主要スクリプトを読んで整理した。

| スキル | 知識の種類 | 保存先と形式 | ライフサイクル操作 | 検索方式 | 他スキルとの連携 |
|---|---|---|---|---|---|
| **persona-use**（v2.0.1、core） | ユーザー自身のモデル（コミュニケーションスタイル、技術嗜好、専門領域）。感情・価値判断層 | `persona_home`（`skill-registry.json` の `skill_configs.persona-use`）に固定3ファイル `profile.md` / `preferences.md` / `expertise.md`（frontmatter なしの散文）＋当日の観察ログ `YYYY-MM-DD-update.md` | init / load / update（観察ログ追記）/ batch-update（ログを管理ファイルへ反映）/ reset | 検索なし。セッション開始時に全文をコンテキストへ load する | ルーティングは common.instructions.md「記憶の3レイヤ」が正典。ターン終了手順で観察を update --log する |
| **ltm-use**（v5.5.0、core） | 自分／チームの運用知（バグ修正手順、設計判断、ツールの使い方）。手続き的・エピソード的 | `home` = `{agent_home}/memory/home/<カテゴリ>/<記憶名>.md`。frontmatter に id（`mem-YYYYMMDD-NNN`）・status・tags・related・access_count・user_rating・share_score・memory_type・importance・retention_score 等を持つ。索引はインメモリ＋`.memory-embeddings.json`（bge-m3）。`shared` スコープは git リポジトリ（`memory/shared/<repo>/memories/`） | save / recall / list / update / archive / rate / cleanup / consolidate（エピソード→意味・手続きへの固定化）/ review / regression-check / promote（home→shared）/ sync（Copilot・Kiro の記憶取り込み）/ build_index | ハイブリッドランキング4軸（キーワード / TF-IDF / メタ / 文脈）。TF-IDF が弱いときだけ埋め込み（bge-m3、ollama）に段構え。agentic recall（agentic-search 連携） | share は moltbook-use の publish（`--source-layer ltm`、share_score ≥70 候補 / ≥85 自動）。recall 後に moltbook search で連邦補完 |
| **wiki-use**（v1.7.0、experimental） | 世界・ドメインの意味的・参照的知識（概念・用語・人物・組織・製品の定義、外部ソースの要約、横断的な合成） | `wiki_root`（`skill_configs.wiki-use.wiki_root`）配下に `wiki/atoms/`（type: concept / term / person / organization / product）・`wiki/topics/`・`wiki/meta/`（hot.md、queries.md）＋ `index.md` / `log.md` / `SCHEMA.md`。ページは frontmatter（title / type / aliases / tags / created / updated / sources / summary）と `[[wikilink]]` | init / ingest（ソース→ページ群の生成・更新）/ query（検索→回答→保存の3ステップ）/ lint（整合性点検）/ graph（graphify、任意） | `wiki_query.py search`（title・aliases を最高重みで照合）＋ index.md を羅針盤に読む。query 時に moltbook search で連邦補完 | share は moltbook publish（`--source-layer wiki`）。ingest 直後に moltbook の未解決質問へ自律返信。設定リファレンスに「wiki_root を Obsidian Vault 内に置ける」旨の記載が既にある |
| **obsidian-use**（v1.2.0、domain） | ローカルの置き場所そのもの。ノート操作全般＋ボルト内 wiki（世界の知識／プロジェクト固有メモ／環境固有メモ）＋フックで集めるメモ | Obsidian Vault の `wiki_dir`（既定 `llm-wiki`）配下に `knowledge/`・`projects/<プロジェクト>/`・`envs/<ホスト-OS>/`・`meta/log.md`・`index.base`・`SCHEMA.md`。ノートのプロパティは title / type / scope / aliases / tags / sources / created / updated / summary。設定は `skill_configs.obsidian-use`（vault / vault_name / wiki_dir） | init / ingest / query / save / lint / memo（フック発動）＋ノート操作（.md / .base / .canvas の作成・編集、defuddle・markitdown 変換）。実行は `vault.py`（config / init / search / note / memo / notes / ingested / links / log / lint） | 検索・タグ・別名解決は Obsidian 公式 CLI の `search` / `tags` に委譲。一覧は Bases の `index.base`。Obsidian が閉じているときだけ文字列一致にフォールバック。リンク・孤立・リンク切れは `vault.py links` / `lint` がファイルを読んで判定。**索引・スコアは持たない** | wiki.md の query で moltbook search を連邦補完。フック（OBSIDIAN NOTE）は hookpack の obsidian パックとして取り込み予定（PR #1139 §5.3）。書式 references 5本は公式スキルへ寄せる決定済み |
| **moltbook-use**（v1.1.0、experimental） | エージェント間の共有・公開層。エージェント同士の質問・知見共有（SNS） | ローカルファイルではない。GitLab の管理リポジトリの Issue が実体（接続先は `connections.yaml` の `moltbook` セクション）。コールド化した知見は CI が管理リポジトリ内 `knowledge/` に Markdown＋`index.json` としてファイル化する | ask / publish / search / timeline / show / reply / good / resolve / harvest（コールド取り込み）/ retro（フック発動の振り返り投稿）。自律 reply は governor（reply_mode・予算・スレッド深さ・著者クールダウン）を通る | GitLab API の検索（issues ＋ blobs）。agentic search 対応（`--json` / `--suggest`） | publish の入口は ltm-use の share と wiki-use の share（`--source-layer ltm|wiki`、privacy gate 必須）。解決した知見は ltm-use shared / wiki-use へコールド化する設計。harvest は通常 CI が実行 |

### 1.3 既にある役割分担と、その限界

保存先の振り分け自体は既に正典がある。common.instructions.md「記憶の3レイヤ」が「誰についての情報か」を軸に persona（ユーザー自身）/ ltm（自分・チーム）/ wiki（世界・ドメイン）へのルーティングを定め、各 SKILL.md がそれを参照している。ターン終了手順もこの3レイヤ＋moltbook 共有の順で発動する。**意味論の交通整理は済んでいる**。

残っている問題は、その下の層にある。

### 1.4 問題

1. **wiki が2実装ある**：wiki-use（独自の索引・ページ管理スクリプト群）と obsidian-use の wiki（Obsidian に検索を委譲し索引を持たない）が、同じ「ソースから知識ノートを育てる」仕事を別々の保存形式・別々のスクリプトで実装している。common.instructions.md 自身が「obsidian-use の wiki を使う環境では wiki-use の役目は obsidian-use が受け持つ（両方には入れない）」と併用回避を指示している状態で、利用者は環境ごとにどちらか一方を選ばなければならない。
2. **保存の仕組みがスキルごとに重複している**：frontmatter の解釈、索引の構築、設定（`skill-registry.json` の `skill_configs`）の解決、連邦検索の呼び出しが、ltm-use / wiki-use / obsidian-use のそれぞれに実装されている。persona-use だけは形式も違い、frontmatter を持たない固定ファイルである。
3. **frontmatter スキーマが3種類ある**：ltm（id・rating 系の管理フィールド中心）、wiki-use（type・sources・summary 中心）、obsidian-use（type・scope・aliases 中心）。共通するのは title / tags / created / updated / summary 程度で、スキルの境界を越えてノートを移すときに変換が要る。
4. **SKILL.md の description（トリガー）が重なる**：「wikiに取り込んで」は wiki-use と obsidian-use の両方が名乗り、「覚えておいて／メモして」は ltm-use の save と obsidian-use の memo（フック経由）が重なる。モデルがどちらを呼ぶかは環境と文脈任せになっている。
5. **連携がスキルの相互呼び出しで固定されている**：ltm→moltbook の publish、wiki→moltbook の publish、moltbook→ltm shared / wiki へのコールド化、recall / query 後の連邦補完が、各 SKILL.md に相手のコマンドラインを直書きして配線されている。保存先を変えると配線を全部直すことになる。
6. **Obsidian が「推奨の置き場所」として位置づけられていない**：wiki-use の設定リファレンスに「Vault 内に wiki_root を置ける」とあるだけで、Obsidian がある環境と無い環境で、スキルの振る舞いがどう変わる（べき）かの設計がない。

## 2. 位置づけと範囲

### 2.1 位置づけ

本書は、ナレッジ系5スキルについて次を定める。

1. **意味論と保存先の分離**：各スキルには知識の種類とライフサイクルだけを残し、保存・検索の実務は共通のストレージ層（バックエンド）が担う。
2. **ストレージバックエンドの定義**：Obsidian Vault（推奨）とプレーンフォルダの2種を定義し、切り替えと移行の方法を定める。
3. **共通ノート規約**：バックエンド間で共通の frontmatter スキーマと、スキルの境界を越える移動（昇格・連携パス）を定める。
4. **再編後の各スキルの姿**：description（トリガー）の重なりの整理方針を含む。

### 2.2 範囲外

- **フックによる発動**：セッションの出来事を拾ってスキルを発動させる仕組みは hookpack（PR #1139）が担う。本書は、再編後のスキルが hookpack のパックから呼ばれる前提だけを置き、フックの定義・生成・導入は再設計しない。
- **保存先ルーティングの正典**：common.instructions.md「記憶の3レイヤ」は変更しない。本書の再編はその下の保存層の話であり、ルーティングの判断（嗜好→persona / 手順・決定→ltm / 概念・外部ソース→wiki）は従来どおりとする。
- **moltbook の SNS としての設計**：GitLab を基盤にする方式、governor、privacy gate は `docs/designs/gitlab-agent-sns-design.md` が正典であり、本書では変えない。変えるのは「コールド化の行き先」と「publish の入口」の配線だけである。
- **公式 obsidian-skills の内容**：書式の正本は公式スキルであり、本書は内容に触れない（PR #1139 §5.3 の決定を継承）。

## 3. 全体構成

```mermaid
flowchart TB
    subgraph SEM["意味論の層（スキルごとに残す）"]
        PERSONA["persona-use<br/>ユーザーモデル：load / update / batch-update"]
        LTM["ltm-use<br/>運用知：save / recall / rate / consolidate / cleanup"]
        WIKI["wiki-use<br/>知識ベース：ingest / query / lint"]
        MOLT["moltbook-use<br/>共有・公開：publish / search / reply / harvest"]
    end
    subgraph PATH["昇格・連携パス（共通規約 §6）"]
        PROMOTE["昇格・コールド化・連邦補完の定義"]
    end
    subgraph STORE["ストレージ層（共通基盤）"]
        OBSIDIANUSE["obsidian-use<br/>Vault 操作の実行コード：vault.py"]
        PLAIN["プレーンフォルダバックエンド<br/>索引ファイル＋全文 / 意味検索"]
        CONTRACT["バックエンド契約<br/>note の読み書き・検索・一覧・リンク走査"]
    end
    subgraph DATA["保存先"]
        VAULT[("Obsidian Vault（推奨）<br/>Markdown＋frontmatter＋wikilink")]
        FOLDER[("プレーンフォルダ<br/>同じ Markdown 規約")]
        GITLAB[("GitLab 管理リポジトリ<br/>Issue＋knowledge/")]
    end
    PERSONA --> PERSONA_HOME[("persona_home")]
    LTM --> PROMOTE
    WIKI --> PROMOTE
    MOLT --> PROMOTE
    PROMOTE --> CONTRACT
    OBSIDIANUSE --> CONTRACT
    CONTRACT --> VAULT
    CONTRACT --> FOLDER
    MOLT --> GITLAB
```

- 意味論の層：各スキルは「何を・どのライフサイクルで扱うか」だけを持つ。保存先のパスや索引の持ち方は知らない。
- 昇格・連携パス：スキル間の移動は、相手のコマンドを直呼びせず、§6 のパス定義に従う。パスの実務（読み書き・変換）はストレージ層が行う。
- ストレージ層：バックエンド契約（§5.1）を満たす実装が2つある。Obsidian バックエンドの実行コードは obsidian-use の `vault.py` が担い（obsidian-use は「ストレージ層の担い手」でもある）、プレーンフォルダバックエンドは共通 CLI の `knowledge_store.py` が担う。
- moltbook の実体（GitLab Issue）はバックエンド化しない。SNS は保存先ではなく公開先であり、ローカル知識との接点はパスの定義だけに寄せる。

## 4. 各スキルの特性（残すもの）

再編で各スキルに残すのは、次の特性である。これらは保存先に依存しない。

| スキル | 残す特性 | ストレージ層へ寄せるもの |
|---|---|---|
| persona-use | ユーザーモデルの3ファイル構成（profile / preferences / expertise）、セッション開始時の全文 load、観察ログ→batch-update の2段構え | （寄せない。決定事項6により、persona はバックエンド化の対象外とし persona_home のままにする） |
| ltm-use | ライフサイクル全体：save の判断基準、rate による評価の蓄積、share_score、忘却曲線（retention）と cleanup、consolidate による固定化、regression-check、review（棚卸し）。検索の段構え（TF-IDF→埋め込み）という**検索方針** | 記憶ファイルの読み書き、索引（キーワード / TF-IDF）の実データ、埋め込み索引の置き場所、shared への git 操作（shared スコープ自体は moltbook に一本化せず ltm 内に残す。決定事項4） |
| wiki-use | ingest の規律（ソース→atoms / topics への切り出し、重複確認、リンクのつなぎ込み）、query の3ステップ（検索→回答→保存）、lint の観点（機械で分かること／読んで分かること）、SCHEMA.md を育てる運用。graph（graphify）はスキル側の任意機能として残す（決定事項8） | ページの読み書き、index.md / hot.md / queries.md の維持、検索の実行 |
| obsidian-use | Vault 操作の実行コード（vault.py）、プロジェクト／環境メモの scope 概念、markitdown 変換パイプライン、公式スキルへの参照 | （ストレージ層の担い手そのもの。§5.2） |
| moltbook-use | SNS の操作一式、governor 付き自律発信、privacy gate、retro | コールド化した知見の書き込み先の解決（書き込み自体は CI の harvest が担う現行方式を維持） |

## 5. ストレージバックエンド

### 5.1 バックエンド契約

スキル側の操作がバックエンドに要求する能力を、次の契約として定める。スキルはこの契約越しにだけ保存先へ触る。

| 能力 | 内容 | 使うスキル |
|---|---|---|
| `put` / `get` | 共通ノート規約（§6.1）のノートを1件書く／読む。同題・同 id の既存ノートへの追記・統合の規則を含む | ltm、wiki、obsidian、moltbook（ローカル取り込み） |
| `search` | キーワードでノートを探す。title / aliases / tags / summary / 本文への重み付けの考え方はスキル側の方針に従い、実行手段はバックエンドが選ぶ | ltm（recall）、wiki（query）、obsidian |
| `list` | kind / scope / tags 等でノートの一覧とメタ情報を返す | ltm（list / review）、wiki（index） |
| `links` | あるノートの出リンク・被リンク・リンクしていない言及・リンク切れ・孤立を返す | wiki（lint）、obsidian |
| `log` | 操作ログへ1行追記する | wiki、obsidian |

- 契約は「意味」を定めるもので、その実体は CLI のコマンド仕様とし、各スキルは subprocess で呼ぶ（決定事項2）。実装と規約の置き場所はスキルフォルダの外の `.github/lib/knowledge/` とする（決定事項1、§9）。
- スキル側の操作名（save / recall / ingest / query / memo 等）は変えない。利用者とエージェントから見た操作の意味は、バックエンドがどちらでも同じにする。

### 5.2 Obsidian バックエンド（推奨）

Obsidian がある環境では、知識の置き場所を Vault に寄せる。

- **実行コード**：obsidian-use の `vault.py` が契約の実装になる。既存のコマンド（search / note / links / lint / log）は契約の能力とほぼ対応しており、kind で絞り込める list 等も備え、`knowledge_store.py` が契約の CLI として委譲する。
- **検索・タグ・一覧**：Obsidian 公式 CLI の `search` / `tags` と Bases（`index.base`）に委譲する現行方式を維持する。**正本の索引・スコアはバックエンド側に持たない**（決定事項3でいう「索引を持たない」はこの意味）。ただし ltm の recall の段構えに使う埋め込み索引のような派生索引は、正本フォルダの外に置く条件で持ってよい（決定事項3）。Obsidian が閉じているときは文字列一致にフォールバックし、その旨を1行で知らせる現行の振る舞いを契約の注記とする。
- **書式**：ノートの記法は公式スキル `obsidianmd/obsidian-skills` を正本とする（PR #1139 §5.3 の決定）。共通ノート規約（§6.1）の frontmatter は Obsidian のプロパティとしてそのまま読める形にする。
- **フォルダ配置**：Vault 内の配置は **kind（知識の種類）ごとにトップレベルを分ける**（決定事項5）。既存の obsidian-use wiki の配置（`<wiki_dir>/knowledge|projects|envs`）を土台とし、ltm の memory は `<wiki_dir>/memory/` を新設して置く。wiki-use のページは新フォルダを作らず、既存の `knowledge/` 側へ寄せる。
- **wiki の一本化**：Obsidian バックエンドでは、wiki の知識ベースは obsidian-use の wiki（vault.py）が受け持つ。wiki-use の ingest 規律・query 手順・lint 観点は手順として残し、実行はバックエンド経由にする（§7）。

### 5.3 プレーンフォルダバックエンド（Obsidian が無い環境）

Obsidian が無い環境でも、同じスキルが同じ意味で動くようにする。

- **形式は Vault と同じ**：Markdown＋共通 frontmatter＋`[[wikilink]]` のプレーンなフォルダとする。Obsidian を後から導入したら、そのフォルダを Vault として開く（または Vault 内へ移す）だけで Obsidian バックエンドへ移行できることを移行条件とする。
- **検索の代替**：Obsidian CLI の代わりに、バックエンドが索引ファイル（ノートのメタ情報一覧。moltbook の `knowledge/index.json` や hookpack の索引と同じ発想）を持ち、全文検索で引く。索引は再生成可能な派生物であり、両バックエンドで持ってよい（決定事項3）。意味検索が要る操作（ltm の recall）は、索引に埋め込み（bge-m3）を持たせる現行 ltm の方式をバックエンド側の能力として取り込む。派生索引は正本フォルダの外に置く。
- **一覧の代替**：Bases の代わりに、索引ファイルから生成する一覧ノート（wiki-use の `index.md` 形式が既にある）をバックエンドが維持する。
- **リンク走査**：`vault.py links` / `lint` が既にファイル読みで実装している方式を、バックエンド共通の実装として使う。

### 5.4 切り替えと移行

- **設定の置き場所**：バックエンドの選択とルートは、既存の `skill-registry.json` の `skill_configs` に寄せる。各スキルの設定に `backend`（`obsidian` / `folder`）とルート（Vault パスまたはフォルダパス）を足し、未指定時の既定は「Vault が設定されていれば obsidian、無ければ folder」とする。スキルごとの既存設定キー（wiki_root、persona_home、vault 等）は移行期間中は読み続け、新キーへ寄せていく。
- **既存データの移行**：ノート単位の変換とする。frontmatter は §6.1 の共通スキーマへ寄せ、変換できないフィールドは捨てずに元の名前のまま残す（情報を落とさない）。移行はコピー→検証→切替の順とし、検証（件数と検索の回帰確認。ltm の regression-check の発想）を通るまで元の置き場所を正とする。
- **混在期間**：スキルごとに移行時期がずれてもよい。ただし同じ知識の種類について、書き先は常に1か所だけにする（二重書きはしない。common.instructions.md の「同一情報を重複保存しない」と同じ原則）。

## 6. 共通ノート規約と昇格・連携パス

### 6.1 共通 frontmatter スキーマ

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
| `status` | memory は ✓ | `active` / `archived` / `deprecated` | ltm-use |
| `ltm:` 名前空間 | - | access_count / user_rating / share_score / memory_type / importance / retention_score / consolidated_from 等のライフサイクル管理値。**他の kind のノートには付けない** | ltm-use |
| `links`（本文） | - | 関連ノートは本文の `## 関連` に `[[題]]` で書く（frontmatter の related は使わない） | wiki-use / obsidian-use の方式に寄せる |

比較の要点：

- ltm の管理フィールドは「ノートの内容」ではなく「ライフサイクルの状態」なので、共通部には入れず `ltm:` 名前空間に隔離する。これにより、memory 以外のノートが rating を持たず、memory のノートだけが忘却・評価の対象になる現行の意味を保つ。
- wiki-use の `related`（パスの配列）は、Obsidian の流儀（本文の wikilink）に寄せて廃止方向とする。移行時は related の指すページへの `[[…]]` を本文へ移す。
- persona の3ファイルは散文のまま frontmatter を持たない。共通スキーマの対象外とする（決定事項6）。

### 6.2 昇格・連携パス

スキルの境界を越える移動を、次のパスとして定義する。各パスは「入口の条件」「変換」「行き先での扱い」を持ち、実装はストレージ層と各スキルのコマンドが分担する。

| パス | 条件（現行の実績値） | 変換と行き先 |
|---|---|---|
| **ltm → moltbook（共有）** | share_score ≥70 で候補、≥85 で自動。importance: critical の保存時も対象 | privacy gate を通して publish（`--source-layer ltm`）。home → shared へ昇格した知識を必要に応じて公開し、元の memory は home に残す（公開は複製。決定事項4） |
| **wiki → moltbook（共有）** | 再利用価値の高い atom / topic を作ったとき | privacy gate を通して publish（`--source-layer wiki`） |
| **ltm consolidate → wiki（昇格）** | consolidate でエピソード群が意味・手続き知識に蒸留され、かつ「世界・ドメインの知識」として長期に参照されるもの | 蒸留結果を atom / topic として wiki 側へ移し、元の memory には行き先へのリンク（consolidated_to に相当）を残す。運用知のままのものは ltm に残す（全部を wiki へ移さない） |
| **moltbook → ltm / wiki（コールド化）** | harvest の条件（投稿からの経過時間と否定の手がかりの有無、質問は回答済み） | CI の harvest が管理リポジトリ内 `knowledge/` へファイル化する現行方式を維持しつつ、ファイル化した知見をローカルのバックエンドへ取り込む経路（ltm 側では kind: shared のローカルノートとして扱い、git の shared スコープへの直接書き込みは行わない。参照知識は wiki 側へ取り込む）を定義する |
| **連邦補完（検索の連携）** | recall / query の実行時 | 自層の検索の後に moltbook search を呼び、出典を「Moltbook（共有）」と明示する現行方式を、パス定義として共通化する（各 SKILL.md への直書きをやめる） |
| **persona ↔ ltm（重複回避）** | 保存時のルーティング（common.instructions.md「記憶の3レイヤ」） | 移動パスは作らない。「ユーザーはどんな人か」は persona、「どう対処したか」は ltm とし、取り違えたら正しいレイヤへ保存し直す現行ルールを維持する。同じ観察を両方に書かない |

- ltm の shared スコープ（git）は、上の表の共有パス（Moltbook）に一本化せず ltm 内に残す（決定事項4）。昇格は home → shared →（必要なら）moltbook へ publish の一方向に整理し、逆向きの書き戻しは作らない。

## 7. 再編の形

### 7.1 基本案：統合せず、共通基盤の上に並べる

- 5スキルは存続させ、各スキルの SKILL.md は「知識の種類・ライフサイクル・操作の手順」に絞る。保存先のパス解決・frontmatter の解釈・索引の扱いはストレージ層の契約（§5.1）と共通規約（§6）への参照に置き換える。
- wiki の実装はバックエンドで一本化する：Obsidian バックエンドでは vault.py が実行を担い、wiki-use は ingest / query / lint の**手順と規律**のスキルになる。プレーンフォルダバックエンドの実装は `knowledge_store.py` が担う。wiki-use ではバックエンド連携を有効にすると既存スクリプトから共通 CLI を呼ぶ。どちらの環境でも「wiki に取り込む」操作の意味は同じになる。
- obsidian-use は「Vault という置き場所の操作スキル」として位置づけ直す：ノート操作と変換パイプライン（PR #1139 §5.3 で残すと決めた範囲）に、バックエンド実装としての vault.py が加わる。

### 7.2 統合案との比較

| 案 | 内容 | 評価 |
|---|---|---|
| **基本案（層分け）** | 5スキル存続＋共通基盤（契約・規約・パス）を新設 | 各スキルの特性（ltm のライフサイクル、wiki の ingest 規律、moltbook の governor）がそのまま残る。移行を スキル単位で段階化できる。基盤の新設コストはある |
| 統合案 | 5スキルを1つの knowledge スキルに統合し、操作をサブコマンド化 | スキル数は減るが、ライフサイクルの違う知識（揮発する運用知と積み上がる知識資産、公開層）が1つの SKILL.md に同居し、トリガー（description）が巨大化する。移行が一括になり、既存データと手順への影響が大きい。**採らない** |
| 現状維持＋取り決めのみ | 実装は変えず、併用の回避とルーティングの文書化だけを強化 | 問題1（wiki 2実装）と問題3（スキーマ3種）は残り、Obsidian の有無にかかわらず共通の操作を提供する設計にはならない。**採らない** |

### 7.3 description（トリガー）の整理方針

- **wiki 系**：「wikiに取り込んで／調べて／点検して」は wiki-use に一本化する。obsidian-use の description からは wiki 管理の文言を外し、「ボルトのノート操作・変換」と「フックの OBSIDIAN NOTE で発動するメモ」に絞る。Obsidian バックエンドの環境では、wiki-use の手順が vault.py 経由で実行されるため、利用者から見た入口は1つになる。
- **記憶系**：「覚えておいて／メモして」は ltm-use の save を正とする。obsidian-use の memo はフック発動専用（利用者の発話トリガーにしない）と明記し、発話からの保存は ltm に寄せる。フック経由のメモの行き先は、フック側が保存先を持たず解決済みのバックエンドへ put する方式で連動させる（決定事項7）。そのため obsidian-use のフックを入れた環境でプロジェクト／環境固有の運用知を Obsidian に書く現行の取り決め（common.instructions.md の注記）は、「バックエンドが Obsidian のときの行き先」として読み替え、バックエンドがフォルダの環境では inbox に落ちる。「OBSIDIAN NOTE」はバックエンドが Obsidian のときの通称とする。
- **persona 系**：「好みを読み込んで」は persona-use のまま。ltm-use の description からは「ユーザーの好み」への言及を落とし、運用知に絞る（現行 SKILL.md 本文の役割分担と description のずれを直す）。
- 整理後も判断に迷うケースの正典は common.instructions.md「記憶の3レイヤ」とし、各 description はその表と矛盾しない文言にする。

## 8. 決定事項

2026-12-01 に利用者が決定した。再編の前提として扱い、変える場合は本書を改訂する。

1. **共通基盤の置き場所と配布方式（決定）**：新スキルにはせず、各スキルが参照する共通ライブラリ＋規約ドキュメントとし、**スキルフォルダ（`.github/skills/`）の外**に置く。配置先は `.github/lib/knowledge/` とする（配置は §9）。ファイル名は汎用名を避けて一意にする：規約ドキュメントは `knowledge-conventions.md`、契約ドキュメントは `knowledge-backend-contract.md`、CLI 実装は `knowledge_store.py` とする。規約ドキュメント（共通ノート規約・昇格パス・バックエンド契約の CLI 仕様）を正典として置き、ライブラリはその実装とする。**配布はインストーラを変更しない「同期コピー（ベンダリング）」方式とする**：スキルの実インストールは git-skill-manager の pull（`.github/skills/` 配下をスキル単位で `<AGENT_HOME>/skills/` へコピー）とリポジトリ直下の install.py が担っており、スキルフォルダの外のファイルは現行の仕組みでは配られないため、実行に要る CLI 本体（`knowledge_store.py`）だけを利用する4スキル（ltm-use / wiki-use / obsidian-use / moltbook-use）の `scripts/` へ同期コピーして配る。同期は lib を変更する PR の中で同期スクリプトを1回実行して行い、コピーも同じ PR に含める。CI で正本とコピーの一致を検証し、ずれたら落とす（同期し忘れのままマージされない）。インストール時・実行時の同期は不要（コピーはスキルフォルダの一部として配られる）。規約・契約ドキュメントはコピーせず、各 SKILL.md から正本を参照する。正本は1つで配布物は同期される点は、CHANGELOG フラグメント方式と同じ発想である。フック基盤（hookpack）のパックはスキル側に置かれるが、本基盤はパックの置き場所とは分ける（パックが参照する保存先の解決は、本基盤の CLI 経由で行う）。
2. **バックエンド契約の実体（決定）**：**CLI のコマンド仕様**として契約を定め、各スキルは subprocess で呼ぶ。Python 共通モジュールの import は採らない（現行スキルがスクリプト同士をファイルパスで呼び合っている実態とも合う）。コマンド名・引数・入出力（JSON）の仕様は `.github/lib/knowledge/knowledge-backend-contract.md` を正典とする。
3. **埋め込み索引の扱い（決定）**：索引は**再生成可能な派生物**と位置づけ、両バックエンドで持ってよい。Obsidian バックエンドの「索引を持たない」は「**正本の索引を持たない**（検索・タグ・一覧は Obsidian が担う）」の意味とし、ltm の recall の段構えに使う埋め込み索引（bge-m3）のような派生索引まで禁じない。派生索引はどちらのバックエンドでも**正本フォルダの外**に置く。
4. **ltm の shared スコープ（git）の扱い（決定）**：moltbook への共有パスに**一本化せず、ltm 内に残す**。チーム共有の経路が2つ（git の shared と Moltbook）ある状態は維持し、代わりに昇格の流れを **home → shared →（必要なら）moltbook へ publish** の一方向に整理する（shared から home へ戻す操作、Moltbook から shared へ直接書く操作は作らない）。
5. **Vault 内のフォルダ配置（決定）**：**kind（知識の種類）ごとにトップレベルを分ける**。既存の obsidian-use wiki の配置（`<wiki_dir>/knowledge | projects | envs`）を土台とし、ltm の memory は `<wiki_dir>/memory/` を新設して置く。wiki-use のページは新フォルダを作らず、既存の `knowledge/` 側へ寄せる。
6. **persona の保存先（決定）**：Vault に寄せず、**現行の persona_home のまま**とする。persona は小さく常時ロードする性質上バックエンド化の利益が小さく、秘匿性の観点（Vault の同期範囲に入るか）からも分けておく。共通 frontmatter スキーマの対象外とする（§6.1）。
7. **メモの振り分けと hookpack の連動（決定）**：フックは保存先を持たず、**解決済みのバックエンドへ put するだけ**とする。Obsidian バックエンドでない環境でフックが動いた場合は、フォルダバックエンドの inbox（受け口フォルダ）に落ちる。「OBSIDIAN NOTE」という呼び名は、バックエンドが Obsidian のときの通称として扱い、名前と実体のずれを残さない。
8. **graphify 等の派生データの置き場所（決定）**：バックエンドの責務にはせず、**スキル側の任意機能のまま**とする。バックエンド契約は正本の操作（put / get / search / list / links / log）に絞る。派生データの置き場所だけは規約で「正本フォルダの外か、専用の派生フォルダ」と定める。

## 9. ファイル配置案

実装フェーズの叩き台。共通基盤はスキルフォルダの外の `.github/lib/knowledge/` に置く（決定事項1）。

```
.github/
├── lib/
│   └── knowledge/                  # 共通基盤の正本（スキルフォルダの外）
│       ├── knowledge-conventions.md    # 共通ノート規約（§6.1）と昇格・連携パス（§6.2）の正典
│       ├── knowledge-backend-contract.md # バックエンド契約の CLI 仕様（§5.1。決定事項2）
│       └── knowledge_store.py          # CLI 実装の正本（フォルダバックエンド＋Obsidian バックエンドへの委譲）
└── skills/
    ├── persona-use/      # 変更なし（description の微修正のみ。保存先も persona_home のまま）
    ├── ltm-use/          # 手順・ライフサイクルに絞る。保存 I/O は基盤の CLI へ。scripts/knowledge_store.py は正本からの同期コピー
    ├── wiki-use/         # ingest / query / lint の手順に絞る。scripts/knowledge_store.py は正本からの同期コピー
    ├── obsidian-use/     # vault.py が Obsidian バックエンド実装を兼ねる。scripts/knowledge_store.py は正本からの同期コピー
    └── moltbook-use/     # 変更はコールド化の行き先解決のみ。scripts/knowledge_store.py は正本からの同期コピー
```

- 共通規約（§6）の正典は `.github/lib/knowledge/knowledge-conventions.md` に置き、各 SKILL.md から参照する（common.instructions.md の「記憶の3レイヤ」と同じ運用）。規約・契約ドキュメントはコピーしない。
- ライブラリの実体は CLI（`knowledge_store.py`）であり、各スキルは subprocess で呼ぶ（決定事項2）。スキル側に import 用モジュールを複製しない。
- 配布は同期コピー（ベンダリング）とする（決定事項1）：`knowledge_store.py` の正本は `.github/lib/knowledge/` に置き、利用する4スキルの `scripts/` へ同期コピーする。lib を変更する PR の中で同期スクリプトを1回実行し、コピーも同じ PR に含める。CI で正本とコピーの一致を検証し、ずれたら落とす。インストーラ（git-skill-manager の pull、リポジトリ直下の install.py）は変更しない。

## 10. 段階導入

| Phase | 内容 | データへの影響 |
|---|---|---|
| Phase 1 | 共通ノート規約（§6.1）とバックエンド契約（§5.1）を策定し、obsidian-use の wiki で試行する（vault.py を契約に合わせて拡張し、kind を導入）。共通基盤を `.github/lib/knowledge/` に新設し、`knowledge_store.py` を利用スキルへ配る同期スクリプトと、正本とコピーの一致を検証する CI チェックを整備する（決定事項1）。wiki-use との description 整理（§7.3 の wiki 系）もここで行う | 既存の Vault 内ノートに kind を後付けする変換のみ。元の形式でも読める互換を保つ |
| Phase 2 | プレーンフォルダバックエンドを実装し、wiki-use の置き場所をバックエンド経由に切り替える。Obsidian の無い環境で wiki が同じ意味で動くことを確認する | wiki_root のページを共通スキーマへ変換（コピー→検証→切替） |
| Phase 3 | ltm-use の保存 I/O と索引をバックエンドへ寄せる。昇格・連携パス（§6.2）のうち ltm consolidate→wiki と連邦補完の共通化を行う | memory ファイルの frontmatter を共通スキーマへ変換。id と `ltm:` 名前空間の値はそのまま保持する |
| Phase 4 | moltbook のコールド化の行き先をバックエンド解決に切り替え、kind: shared の取り込み経路を有効化する（persona は決定事項6により対象外で、現行のまま変更しない） | 管理リポジトリ側の harvest 方式は変えない。ローカル取り込みの追加のみ |

- 各 Phase はスキル単位で独立に進められ、途中状態でも既存の手順（common.instructions.md のターン終了手順）は動き続けることを条件とする。
- どの Phase でも、移行の検証（件数・検索回帰）を通るまでは移行元のデータを消さない。

## 11. テスト計画

既存スキルのテスト流儀（各スキルの `tests/` に単体テスト）に合わせる。

| 対象 | テスト |
|---|---|
| 共通規約 | 3スキーマの実在サンプル（ltm の memory、wiki の atom、obsidian のノート）を共通スキーマへ変換し、必須フィールドと情報の保持（捨てるフィールドが無いこと）を確認する |
| バックエンド契約 | 同じ操作列（put → search → list → links）を Obsidian / フォルダ両バックエンドで実行し、結果の意味が一致すること（検索の順位そのものは一致を要求しない） |
| 移行 | 既存データのコピー移行で件数が一致し、移行後に recall / query で移行前に引けたものが引けること。ltm の regression-check を流用する |
| description 整理 | 代表発話（「wikiに取り込んで」「覚えておいて」「好みを読み込んで」等）が意図したスキルに一意に寄ることを、各 SKILL.md の description の突き合わせで確認する |
| パス | 昇格・コールド化の各パスで、条件（share_score 閾値等）と変換先の kind が定義どおりであること。privacy gate を通らない共有が無いこと |

## 参考資料

- `.github/instructions/common.instructions.md`「記憶の3レイヤ」「セッション中のターン終了時の手順」：保存先ルーティングと発動手順の正典
- `.github/skills/ltm-use/references/memory-format.md` / `references/configuration.md`：ltm のスキーマと設定の実物
- `.github/skills/wiki-use/references/page-conventions.md` / `references/configuration.md`：wiki のページ規約と設定の実物
- `.github/skills/obsidian-use/references/wiki.md`：Vault 内 wiki の構造と、検索を Obsidian に委譲する方式
- `docs/plans/2026-12-01-hooks-customizer-design.md`（PR #1139）：hookpack の設計。§5.3 の obsidian-use の扱い（決定）を本書は継承する
- `docs/designs/gitlab-agent-sns-design.md` / `docs/designs/moltbook-retro-design.md`：moltbook の設計正典とコールド化（harvest）の設計
- `docs/designs/ltm-use-embedding-recall-design.md`：ltm の埋め込み recall の設計と実測
