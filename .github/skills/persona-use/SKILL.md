---
name: persona-use
description: ユーザーのペルソナ（コミュニケーションスタイル・技術嗜好・専門領域）を蓄積・活用して応答をパーソナライズします。ペルソナのロード・初期化・リセット・一括更新を頼まれた場合や、ユーザーの好みを読み込む場合に使用してください。
metadata:
  version: 2.3.0
  tier: core
  category: meta
  config_script: scripts/init_persona.py
  tags:
    - persona
    - personalization
    - user-model
    - emotion-valuation
---

# persona-use（User Persona Use）

ユーザーのプロンプトを分析してペルソナを蓄積・活用するスキル。
認知科学における Emotion / Valuation（感情・価値判断）層を担う。

---

## 記憶レイヤの役割分担（persona-use / ltm-use / wiki-use）

persona-use は **ユーザー自身のモデル**（コミュニケーションスタイル・技術嗜好・専門領域）を扱う。
自分／チームの運用知（手順・設計判断）は **ltm-use**、世界・ドメインの知識（概念・外部ソース）は **wiki-use** に保存する。
判定に迷ったとき・取り違えたときのルーティングとブリッジは
`../../instructions/common.instructions.md` の「記憶レイヤの役割分担」を正典とする。
**同一の情報を他レイヤと重複保存しないこと。**

## ペルソナの構造

```
<persona_home>/
├── profile.md              ← コミュニケーションスタイル・全体プロファイル
├── preferences.md          ← 技術嗜好・ツール・フォーマット好み
├── expertise.md            ← 専門領域・技術スタック・経験レベル
└── YYYY-MM-DD-update.md    ← 当日の観察ログ（batch-update で管理ファイルに反映後に削除）
```

`persona-use.backend` は `obsidian` または `folder` を選べる。
- `obsidian`: `persona-use.vault` と `wiki_dir`（既定 `llm-wiki`）から `<Vault>/<wiki_dir>/private/persona/` を解決する。`vault` を省略すると obsidian-use の設定を使う。プロファイルと日次ログは Markdown のまま保存し、Git 非共有を確認してから書く。旧 `persona_home` は互換用で、保存先の正本ではない。
- `folder`（旧設定で backend が無い場合も同じ）: `skill_configs.persona-use.persona_home` を使う。
既存のペルソナの保存先を切り替えるときは Goalie の初期設定ウィザードの「Wiki の移行・保存先変更」を使う。

---

## 設定の確認

```bash
python {skill_home}/persona-use/scripts/persona_utils.py config
```

---

## 操作一覧

| 操作 | トリガー例 | スクリプト |
|------|-----------|-----------|
| **init** | 「ペルソナを初期化して」「persona-useをセットアップして」 | `init_persona.py` |
| **load** | 「ペルソナをロードして」「ユーザーの好みを読み込んで」「プロファイルを適用して」 | `load_persona.py` |
| **update** | セッション中に新たな観察を検出したとき（自律） | `update_persona.py --log "..."` |
| **batch-update** | 「ペルソナを一括更新して」「更新ファイルを反映して」 | `batch_update_persona.py` |
| **reset** | 「ペルソナをリセットして」「プロファイルをクリアして」 | `init_persona.py --reset` |

通常のロードは更新ログも処理します。読み取り専用の作業では `load_persona.py --read-only` を使い、更新ログを処理・削除しません。

---

## セッション開始時の自律動作

persona_home が設定されていれば、セッション開始直後に以下を実行してペルソナをコンテキストにロードする:

```bash
python {skill_home}/persona-use/scripts/load_persona.py
```

ロードしたペルソナに基づいて以下を調整する:
- 応答の詳細さ（専門家→簡潔、初学者→丁寧に）
- 使用言語（日本語/英語の好み）
- コード量・コメントの量
- 好みのフレームワーク・ツールを優先提案

---

## セッション中の自律更新

以下を検出したら `update_persona.py --log` で当日の観察ファイルに記録する:

| 観察シグナル | 更新対象 | 例 |
|---|---|---|
| 特定言語・FWへの言及 | `expertise.md` | 「Rustを使っている」 |
| フォーマットへの指摘 | `preferences.md` | 「箇条書きより文章で」 |
| ユーザーが修正した内容 | `preferences.md` | コードスタイルの修正 |
| 繰り返し出てくる操作 | `profile.md` | 毎回「日本語で」と指示 |
| 専門的な用語を使う | `expertise.md` | 「メモリリーク」「DI」など |

---

## init（初期化）

```bash
# 対話モード
python {skill_home}/persona-use/scripts/init_persona.py

# 非対話モード
python {skill_home}/persona-use/scripts/init_persona.py \
  --non-interactive \
  --persona-home ~/Documents/persona

# Obsidian Vault に新規設定（obsidian-use に Vault の設定があれば --vault は省略できる）
python {skill_home}/persona-use/scripts/init_persona.py --backend obsidian --vault ~/Documents/Obsidian/Main --non-interactive

# リセット（既存ファイルを上書き）
python {skill_home}/persona-use/scripts/init_persona.py --reset
```

設定例（`skill-registry.json` の `skill_configs.persona-use`）:
```json
{
  "skill_configs": {
    "persona-use": {
      "persona_home": "~/.claude/persona"
    }
  }
}
```

---

## load（ペルソナロード）

ペルソナをコンテキストに取り込み、以降の振る舞いに反映させる。
通常のロードは `YYYY-MM-DD-update.md` の一括更新処理も行う。読み取り専用のロードでは、更新ログには触れず、既存の管理ファイルだけを表示する。

```bash
python {skill_home}/persona-use/scripts/load_persona.py
# 更新ログを処理・削除せず読み込む（読み取り専用の作業先）
python {skill_home}/persona-use/scripts/load_persona.py --read-only
# 特定セクションのみ
python {skill_home}/persona-use/scripts/load_persona.py --section profile
python {skill_home}/persona-use/scripts/load_persona.py --section preferences
python {skill_home}/persona-use/scripts/load_persona.py --section expertise
```

---

## update（観察ログ追記）

エージェントが自律的に呼び出す。ユーザーへの表示は不要。
観察は当日の `YYYY-MM-DD-update.md` に追記される。改行を含む観察は 1 行の箇条にまとめ、空の観察は記録しない。

```bash
python {skill_home}/persona-use/scripts/update_persona.py \
  --log "観察内容（1〜2文で簡潔に）"
```

---

## batch-update（一括更新）

`YYYY-MM-DD-update.md` の観察ログを読み込み、管理ファイルに反映する。
反映後、処理済みの更新ファイルは削除される。表示したあとに別のセッションが観察を追記したファイルは消さずに残し、次回の一括更新で反映する。

```bash
python {skill_home}/persona-use/scripts/batch_update_persona.py

# 削除せずに内容確認のみ
python {skill_home}/persona-use/scripts/batch_update_persona.py --dry-run
```

スクリプトが出力した観察ログをもとに、以下をエージェントが直接編集する:
- 観察に基づいて `profile.md` / `preferences.md` / `expertise.md` の該当セクションを更新
- 既存記述と矛盾する場合は上書き、補完できる場合は追記
