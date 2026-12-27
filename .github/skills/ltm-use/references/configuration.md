# ltm-use 設定リファレンス

## 目次

- [git リポジトリ設定](#git-リポジトリ設定copilotskill-registryjson)
- [メモリー設定](#メモリー設定agent_homeskill-registryjson-の-skill_configsltm-use)
- [home のバックエンドと索引](#home-のバックエンドと索引)
- [デフォルト動作](#デフォルト動作設定ファイル未作成時)
- [Windows 環境の注意事項](#windows-環境の注意事項)

---

## git リポジトリ設定（`<AGENT_HOME>/skill-registry.json`）

git-skill-manager と共通のリポジトリ設定を使用する。

### 設定例

```json
{
  "repositories": [
    {
      "name": "origin",
      "url": "git@github.com:org/agent-skills.git",
      "branch": "main",
      "readonly": false,
      "priority": 1,
      "memory_root": "memories"
    },
    {
      "name": "team-b",
      "url": "git@github.com:team-b/skills.git",
      "branch": "main",
      "readonly": true,
      "priority": 2
    }
  ]
}
```

### フィールド説明

| フィールド | 必須 | 説明 |
|-----------|------|------|
| `name` | ✓ | リポジトリ識別名（英数字・ハイフン） |
| `url` | ✓ | Git リポジトリ URL（SSH / HTTPS） |
| `branch` | ✓ | ブランチ名（デフォルト: `main`） |
| `readonly` | ✓ | 読み取り専用フラグ（`true`: pull のみ、`false`: push 可能） |
| `priority` | ✓ | 優先度（数値が小さいほど優先、書き込みは最優先リポジトリへ） |
| `memory_root` | - | shared 記憶の保存先（省略時: `"memories"`、リポジトリルート配下のディレクトリ名） |

### 動作

- **複数リポジトリ**: `priority` 順に処理、書き込みは最優先（最小値）リポジトリへ
- **readonly**: `true` のリポジトリは pull のみ、commit/push 不可
- **フォールバック**: `skill-registry.json` の `repositories` が未設定の場合、`skill_configs.ltm-use.shared_remote` を使用

### ローカルディレクトリ

各リポジトリは `<AGENT_HOME>/memory/shared/<name>/` にクローンされる。

```
<AGENT_HOME>/memory/shared/
├── origin/
│   └── memories/           ← memory_root
│       ├── auth/
│       └── architecture/
└── team-b/
    └── memories/
```

---

## メモリー設定（`<AGENT_HOME>/skill-registry.json` の `skill_configs.ltm-use`）

### 設定例

```json
{
  "skill_configs": {
    "ltm-use": {
      "shared_remote": "git@github.com:org/shared-memories.git",
      "shared_branch": "main",
      "auto_promote_threshold": 85,
      "semi_auto_promote_threshold": 70,
      "cleanup_inactive_days": 30,
      "cleanup_archived_days": 60,
      "consolidation_threshold": 5,
      "consolidation_similarity": 0.5,
      "forgetting_base_half_life": 30,
      "auto_importance_enabled": true,
      "auto_memory_type_enabled": true,
      "context_aware_recall": true,
      "review_interval_days": 14,
      "recall_hybrid_weights_v5": {
        "keyword": 0.4,
        "tfidf": 0.3,
        "meta": 0.15,
        "context": 0.15
      }
    }
  }
}
```

### フィールド説明

| フィールド | デフォルト | 説明 |
|-----------|-----------|------|
| `shared_remote` | - | フォールバック用 Git リポジトリ URL（skill-registry.json 未設定時） |
| `shared_branch` | `"main"` | フォールバック用ブランチ名 |
| `auto_promote_threshold` | `85` | 自動昇格の閾値（share_score >= この値で自動昇格） |
| `semi_auto_promote_threshold` | `70` | 半自動昇格の閾値（この値以上で昇格候補として表示） |
| `cleanup_inactive_days` | `30` | 未アクセス記憶の削除閾値（日数） |
| `cleanup_archived_days` | `60` | アーカイブ記憶の削除閾値（日数） |
| `consolidation_threshold` | `5` | v5: 同カテゴリ内の episodic 記憶がこの数以上で固定化を提案 |
| `consolidation_similarity` | `0.5` | v5: エピソードクラスタ判定の TF-IDF 類似度閾値 |
| `forgetting_base_half_life` | `30` | v5: 忘却曲線の基本半減期（日数） |
| `auto_importance_enabled` | `true` | v5: save 時にキーワードから importance を自動検出 |
| `auto_memory_type_enabled` | `true` | v5: save 時にコンテンツから memory_type を自動分類 |
| `context_aware_recall` | `true` | v5: recall で `--context` / `--auto-context` を有効化 |
| `review_interval_days` | `14` | v5: review の推奨間隔（日数、通知用） |
| `recall_hybrid_weights_v5` | `{...}` | v5: 4軸ランキングの重み（keyword/tfidf/meta/context） |
| `embedding_model` | `"bge-m3"` | v5.5: 段構えに使う ollama 埋め込みモデル。空文字で無効。索引は `build_index --embeddings` |
| `embedding_threshold` | `0.11` | v5.5: TF-IDF 最上位コサインがこれ未満なら埋め込みで採点し直す。コーパス規模で動くので数百件へ増えたら再測 |

### 昇格閾値のカスタマイズ

```json
{
  "auto_promote_threshold": 90,        // より厳格な自動昇格
  "semi_auto_promote_threshold": 80    // 昇格候補の表示閾値を上げる
}
```

### クリーンアップ閾値のカスタマイズ

```json
{
  "cleanup_inactive_days": 60,    // 未アクセス記憶を60日後に削除候補に
  "cleanup_archived_days": 90     // アーカイブ記憶を90日後に削除候補に
}
```

---

## home のバックエンドと索引

`skill_configs.ltm-use` に `backend` または `store_root` を設定すると、home の保存先を知識ストアから解決する。両方を省略した環境では従来どおり `{agent_home}/memory/home/` を使う。

| キー | 設定 |
|---|---|
| `backend` | `folder` または `obsidian`。明示値を優先し、省略時は ltm-use か obsidian-use に `vault` があれば `obsidian`、無ければ `folder`。 |
| `store_root` | フォルダストアのルート。ノートは `<store_root>/memory/` に置く。Obsidian のノートは `<vault>/<wiki_dir>/memory/` に置く。既定の `wiki_dir` は `llm-wiki`。 |
| `vault` | obsidian で使う Vault のフォルダ（絶対パスか `~/`）。省略時は obsidian-use の `vault` と `wiki_dir` を使う。 |
| `wiki_dir` | Vault 内の Wiki のフォルダ。既定は `llm-wiki`。 |
| `index_dir` | ストア外の派生索引ディレクトリ。省略時は `LTM_USE_INDEX_DIR` を参照する。 |

ストア経由の既定の索引ディレクトリは、フォルダ版では `<store_root の親>/<store_root 名>.ltm-index`、Obsidian 版では `{agent_home}/.ltm-use/index/<memory ディレクトリの絶対パスの SHA-1 先頭12桁>`。キーワード索引、TF-IDF コーパス、埋め込み索引をここへ置く。従来の保存モードでは記憶ディレクトリ内に置く。

## デフォルト動作（設定未作成時）

`skill-registry.json` の `skill_configs.ltm-use` が存在しない場合、以下のデフォルト値で動作する:

```json
{
  "auto_promote_threshold": 85,
  "semi_auto_promote_threshold": 70,
  "cleanup_inactive_days": 30,
  "cleanup_archived_days": 60,
  "consolidation_threshold": 5,
  "consolidation_similarity": 0.5,
  "forgetting_base_half_life": 30,
  "auto_importance_enabled": true,
  "auto_memory_type_enabled": true,
  "context_aware_recall": true,
  "review_interval_days": 14,
  "recall_hybrid_weights_v5": {
    "keyword": 0.4,
    "tfidf": 0.3,
    "meta": 0.15,
    "context": 0.15
  }
}
```

`skill-registry.json` が未設定の場合、shared 記憶の管理はスキップされる（home のみ動作）。

> **v5.0.0 後方互換**: v5 新設定が未定義の場合、上記デフォルト値が自動適用される。
> v4 の `recall_hybrid_weights`（3軸）と v5 の `recall_hybrid_weights_v5`（4軸）は共存可能。
> `--context` 未指定時は自動的に v4 互換の3軸ランキングにフォールバックする。

---

## Windows 環境の注意事項

### パス解決

パスは Python スクリプト内で `USERPROFILE` 環境変数（または `os.path.expanduser("~")`）を使って自動解決されるため、ユーザーが手動で読み替える必要はない。

### 設定ファイル配置場所

| 設定 | パス |
|------|------|
| ltm-use 設定 | `{agent_home}/skill-registry.json` の `skill_configs.ltm-use` |
| git リポジトリ設定 | `{agent_home}/skill-registry.json` の `repositories` |

`agent_home` の実際のパスは `skill-registry.json` の `skill_home` フィールドから確認できる。

### Git 設定

SSH キーのパスは Windows 形式（`C:\Users\...`）でも Unix 形式（`/c/Users/...`）でも動作する。
