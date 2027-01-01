# CHANGELOG

## 目次

- [v5.9.6](#v5962027-01-01)
- [v5.9.5](#v5952026-12-31)
- [v5.9.4](#v5942026-12-31)
- [v5.9.3](#v5932026-12-31)
- [v5.9.2](#v5922026-12-30)
- [v5.9.1](#v5912026-12-30)
- [v5.9.0](#v5902026-12-27)
- [v5.7.1](#v5712026-12-26)
- [v5.7.0](#v5702026-12-26)
- [v5.6.0](#v5602026-12-04)
- [v5.5.0](#v550-2026-08-23)
- [v5.4.0](#v540-2026-06-28)
- [v5.3.3](#v533-2026-05-31)
- [v5.3.2](#v532-2026-05-30)
- [v5.3.1](#v531-2026-04-07)
- [v5.3.0](#v530-2026-03-31)
- [v5.2.0](#v520-2026-03-30)
- [v5.1.0](#v510-2026-03-30)
- [v5.0.0](#v500)
- [v4.0.0](#v400)
- [v3.0.0](#v300)
- [v2.0.0](#v200)

## v5.9.6（2027-01-01）

- 共通 knowledge_store のフォルダ保存で、goalie が集めた投稿から書く `digest/` も検索・一覧の対象にした。記憶の保存先と読み方は変わらない。

## v5.9.5（2026-12-31）

- 共通 knowledge_store で、Obsidian 保存の検索・一覧も、読めない記憶が 1 件あっても止めず、飛ばして標準エラーに知らせるようにした。
- フォルダ保存の `links` が、コードの中の `[[ ]]` をリンクと数えて切れたリンクとして報告していたのを直した。

## v5.9.4（2026-12-31）

- 共通 knowledge_store のフォルダ保存で、frontmatter や文字コードが読めない記憶が 1 件あっても検索・一覧・索引づくりを止めず、そのノートだけ飛ばして標準エラーに知らせるようにした。飛ばしたノートは索引に残さず、直るまで毎回知らせる。`store_backend.py` から呼んだときもこの知らせを捨てない。

## v5.9.3（2026-12-31）

- 共通 knowledge_store で `summary: |-` のようなブロック値の末尾指定（`|-`・`>-`・`|+`・`|2-` など）を YAML の決まりどおりに読むようにした。これまではこう書いた記憶が 1 件あるだけでフォルダ保存の検索・一覧・索引づくりが止まっていた。`>` で折り畳んだ値の空行も改行として残す。

## v5.9.2（2026-12-30）

- 共通 knowledge_store の frontmatter 読み取りで平文の引用符が配列項目を結合したりコメントを取り込んだりしないようにした。

## v5.9.1（2026-12-30）

- `access_count`・`user_rating`・`correction_count`・`share_score` が空欄・小数・文字の記憶が 1 件あっても、索引づくりで止まらないようにした。読めない値は 0、`retention_score` は未設定と同じ扱いで読む。これまでは検索（`recall_memory.py`）や `rate_memory.py`・`cleanup_memory.py` なども止まっていた。
- `rate_memory.py --note` の追記先を、本文の末尾ではなく「## 修正ログ」の見出しの中にした。後ろに別の見出しがあっても、修正ログの最後の行の次に入る。

## v5.9.0（2026-12-27）

- `recall_memory.py` の検索結果に記憶の ID を表示する。検索時は `--no-track` にし、実際に役に立った記憶だけを後から `--ids <ID>` で参照済みにできる（goalie の 1 手ずつ渡す依頼が使う）。

## v5.7.1（2026-12-26）

- `--read-only --ids` でも索引ファイルを書かない。読み取り専用のときは、索引・TF-IDF・埋め込み・記憶ファイルへの書き込みの入口すべてで止める。

## v5.7.0（2026-12-26）

- `recall_memory.py --read-only` を追加。索引が無ければメモリ上で作り、索引ファイル・access_count・shared の同期・共有検索のどれも書かない（goalie のハブの作業の読み取り専用の検索が使う）。

## v5.6.0（2026-12-04）

- home の保存にフォルダと Obsidian の知識バックエンドを追加。ストア経由の派生索引は正本の外に配置する。
- `ltm_migrate.py` で従来の home を共通形式にコピーし、検証後に保存先を切り替えられる。
- `consolidate_memory.py --to-wiki` で蒸留結果を Wiki へ昇格できる。
- `recall_memory.py --federate` で Moltbook の共有知見を検索結果に追加できる。

## v5.5.0（2026-08-23）

### Added

- **`embeddings.py`**（新規）: ollama の埋め込みモデル（既定 bge-m3）で記憶を索引化し、
  recall の**段構え**に使う。索引は `<memory_dir>/.memory-embeddings.json`（本文ハッシュ付き。
  記憶を書き換えると古い行は補修対象になる）。`build_index.py --embeddings` で作る / 補修する。
  save 時は 1 件だけ追加する（索引があるときだけ・ollama が落ちていれば黙ってスキップ）。
- **`recall_memory.py`**: TF-IDF の最上位コサインが `embedding_threshold`（既定 0.11）未満
  ＝用語が重ならない訊き方のときだけ、埋め込みのコサインで採点し直す。合成（RRF）はしない
  ——対等に混ぜると paraphrase が 60% → 40% に悪化する実測による。索引が無い・ollama 停止・
  しきい値以上なら従来と同じ経路。結果に `ranker`（`tfidf` / `embedding`）を持つ。
  実測（本番経路・実記憶 75 件）: lexical hit@5 80% → 95%、paraphrase hit@5 25% → 85%。
- **設定**: `embedding_model`（既定 `bge-m3`・空で無効）・`embedding_threshold`（既定 0.11）。
- **`tests/test_embedding_cascade.py`**: 段構えの契約テスト（ollama を呼ばない）。

## v5.4.0（2026-06-28）

### Added

- **`recall_memory.py`**: agentic search（反復探索）プリミティブを追加。recall を単発検索から
  「エージェント駆動の反復ループ」へ拡張する。ループの駆動役はエージェント（Claude）が担い、
  スクリプトは「1 ステップの検索 ＋ 次の一手の手がかり」を返すプリミティブに徹する。
  - `--json`: 機械可読な JSON 出力（スコア内訳・related/consolidated リンク・retention 等）。
    情報メッセージは stderr に逃がし stdout を JSON 専用にする。
  - `--suggest`: 次の一手ヒントを付与。`next_action`（synthesize/refine/expand/broaden）、
    `suggested_queries`（上位結果タグからのクエリ再構成候補）、`related_ids`（マルチホップ先）、
    `gap_keywords`（未ヒット語）、`sufficient`（充足判定）を返す。
  - `--ids mem-XXXX,mem-YYYY`: 記憶 ID 直接取得。`related_ids` を辿るマルチホップ展開の入口
    （query 不要）。
- **共有スキル agentic-search への委譲**: ヒント計算（`next_action` / `suggested_queries` /
  `related_ids` / `gap_keywords` / `sufficient`）を検索系スキル横断の共有スキル **agentic-search**
  の `hints.py` に委譲。recall は結果を正規化済み契約に変換して渡す。共有スキル未導入時は
  同等のローカル実装にフォールバックする（オプショナル依存）。
- **`SKILL.md`**: 「agentic recall（反復探索）🔍」セクションを追加。計画→検索→評価→
  再検索→統合の反復ループ手順とトリガーを明文化。version を 5.4.0 に更新。
- **`references/operations.md`**: recall に `--json` / `--suggest` / `--ids` の全オプションと
  `hints` 構造の一覧、agentic search の使い方を追記。
- **`references/algorithms.md`**: 「v5.4.0 Agentic Search（反復探索ループ）」を追加。
  ヒント計算・`next_action` 決定ロジック・反復ループ疑似コード・収束条件・
  探索中の `--no-track` 運用（忘却曲線の誤強化防止）を文書化。

## v5.3.3（2026-05-31）

### Changed

- **`SKILL.md`**: 肥大化していた SKILL.md（534行）を概要・代表例のみのフロントドアに整理（294行）。
  各操作の重複していた全コマンド例は `references/operations.md` を正典として集約し、
  SKILL.md からは「代表コマンド1つ＋詳細は operations.md を参照」へ圧縮。
  save 判断基準・プロアクティブ save/promote の自律実行ルールは凝縮して SKILL.md に残置。

### Bug Fixes

- **`references/operations.md`**: 末尾の sync セクションで見出し（`## sync`）とコードブロック開始が
  欠落していた不具合を修正。
- **`SKILL.md`**: 設計ドキュメントへの相対リンクの階層不足（`../../` → `../../../`）を修正。

## v5.3.2（2026-05-30）

### Added

- **`SKILL.md`**: wiki-use との役割分担セクションを追加（運用知=ltm-use / ドメイン知識=wiki-use）。
  境界・ルーティング・ブリッジの正典は `common.instructions.md` の「記憶レイヤの役割分担」とする。

## v5.3.1（2026-04-07）

### Bug Fixes

- **`save_memory.py`**: VS Code Copilot でタグ入力エディタが開く問題を修正。
  VS Code 統合ターミナルは TTY として認識されるため `sys.stdin.isatty()` が `True` を返し、
  `--non-interactive` を指定しない場合にタグ入力プロンプトが VS Code UI として起動していた。
  `TERM_PROGRAM=vscode` / `VSCODE_PID` / `VSCODE_IPC_HOOK_CLI` 環境変数を検出し、
  VS Code 環境では自動的に非インタラクティブモードへ切り替えるよう修正。
- **`SKILL.md`**: 基本 save テンプレートに `--non-interactive` を明示し、
  エージェントが正しいコマンドを生成するよう案内を追加。

---

## v5.3.0（2026-03-31）

### Breaking Changes

- **`workspace` スコープを廃止**。全記憶は `home` スコープに保存する。
  - `save_memory.py`, `recall_memory.py`, `list_memories.py`, `cleanup_memory.py`,
    `consolidate_memory.py`, `build_index.py`, `promote_memory.py` の `--scope` 引数から
    `workspace` オプションを削除。
  - `memory_utils.py` の `SCOPE_DIRS["workspace"]` を削除。
  - 既存の `workspace` 記憶（`${SKILL_DIR}/memories/`）を引き続き使用するには
    `<AGENT_HOME>/memory/home/` へ手動でコピーすること。
- **`promote_memory.py` の昇格フロー変更**。`workspace → home → shared` の2段階から
  `home → shared` の1段階に統一。`--scope` は `home` のみをサポート。

### Bug Fixes

- **`recall_memory.py`**: body キーワードスコア（0〜20）を base_score（0.0〜1.0）に
  直接加算していたスケール不整合を修正。`min(body_score/50, 0.2)` で正規化し
  最大 +0.2 の補正として加算するよう変更。

### Improvements

- **`cleanup_memory.py`**: `retention_score < 0.1` かつ `importance` が
  `critical`/`high` でない記憶を削除候補に追加（`memory-format.md` 仕様に準拠）。
- **`consolidate_memory.py`**: `memory_type` 未設定のレガシーファイルに対して
  `detect_memory_type()` による自動推定を適用し、episodic な記憶を固定化対象に含める。
- **`memory_utils.py`**: `DEFAULT_MEMORY_TYPE = "semantic"` 定数を追加し、
  各スクリプトのハードコードを統一。
- **`memory_utils.py`**: `compute_retention_score()` の config キー名を
  `retention_base_half_life` → `forgetting_base_half_life` に修正
  （`configuration.md` の定義と統一）。

---

## v5.2.0（2026-03-30）

### 修正

- **`--no-hybrid` 未実装を解消**: `recall_memory.py` の argparser に `--no-hybrid` を追加し、`search_all_scopes` / `fallback_search` を通じて `search_with_index` の `use_hybrid` フラグに伝播するよう修正
- **`update_memory` に `memory_type`/`importance` を追加**: `save_memory.py` の `--update` モードで `--memory-type` / `--importance` を指定できるよう対応
- **`format_result` に v5 フィールドを追加**: recall 結果の表示に `memory_type`, `importance`, `retention_score` を追加し、忘却リスクや記憶タイプを一目で確認できるよう改善
- **コーパス df ドリフトを修正**: `similarity.py` の `update_corpus_entry` で新規エントリ追加時に `df` と `total_docs` を更新するよう修正し、IDF値の陳腐化を防止
- **`promote_memory.py` のインデックス活用**: `load_candidate_memories` をインデックスで事前フィルタリングするよう変更し、候補ファイルのみ読み込むことでパフォーマンスを向上
- **`metadata.version` を 5.1.0 → 5.2.0 に更新**

---

## v5.1.0（2026-03-30）

### 修正

- **`generate_id` の競合リスク解消**: ディレクトリのファイル数カウントからインデックスベースの同日付ID最大値探索に変更し、削除済みファイルや他カテゴリとのID衝突を防止
- **`--scope shared` の誘導メッセージ**: `save_memory.py` で `--scope shared` を指定した際に `promote_memory.py` への誘導メッセージを表示
- **非TTY環境のデフォルト動作を明示化**: 類似記憶が見つかった際に非インタラクティブ環境では新規保存を継続することをログ出力
- **`memory_type` フィルタをインデックス段階に移動**: ランキング後の後処理からインデックス検索段階に移動し、`--limit` 件数の精度とパフォーマンスを向上（`recall_memory.py`、`search_with_index` / `search_all_scopes` / `fallback_search` に `memory_type_filter` 引数を追加）

---

## v5.0.0（🧠 脳構造インスパイア設計）

### 新機能

- **記憶タイプ分類**: episodic（海馬）/ semantic（新皮質）/ procedural（大脳基底核）の3分類
- **記憶の固定化（consolidate）**: エピソード記憶群を意味記憶に蒸留（海馬→新皮質モデル）
- **重要度レベル（importance）**: critical/high/normal/low の扁桃体モデルによる記憶保持力制御
- **忘却曲線**: エビングハウスモデルによる指数関数的減衰 + 間隔反復効果
- **文脈依存想起**: `--context` / `--auto-context` による前頭前皮質モデルの選択的活性化
- **記憶レビュー（review）**: 海馬リプレイモデルによる定期的な記憶の棚卸し
- recall 時に `retention_score` を自動更新（間隔反復効果による忘却曲線リセット）
- ハイブリッドランキング 4軸化（keyword + TF-IDF + meta_boost + context_boost）

---

## v4.0.0

### 新機能

- 記憶クラスタリング・類似記憶推薦（TF-IDF + コサイン類似度）
- save 時の重複検出・統合提案（`--dedup-threshold` で閾値調整可能）
- recall ハイブリッドランキング（キーワード + 意味的類似度 + メタデータ）
- 自動タグ抽出（TF-IDF ベース、`--no-auto-tags` で無効化可能）
- cleanup 智的化（重複検出モード・品質スコア閾値モード）
  - `--duplicates-only`: 類似度 >= 0.85 のペアを検出
  - `--quality-threshold`: 総合品質スコア < 閾値を削除候補に

---

## v3.0.0

### 変更

- share_score 算出ロジックを v3 に更新（重要度加味）
- ユーザー評価による share_score 変動ロジックを整備

---

## v2.0.0

### 変更

- インデックス（`.memory-index.json`）による高速検索を導入（2段階検索）
- スコープ設計（workspace / home / shared）を確立
- `promote_memory.py` による昇格フローを整備
