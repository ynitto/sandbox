# goalie CLI ドメイン再編（2026-12-27 設計）

状態: 実装済み（2026-12-28 の判断で、設定キーとファイル名も改名に含めた。旧サブコマンドの互換層は残さない）。基盤は [ドメイン別CLI](2026-12-22-goalie-domain-cli.md)（実装済み）。

## 設計時の評価

ドメイン別 CLI の骨格は既にあった（`intake` / `proposal` / `request` / `goal` / `work` / `policy` / `system` / `vault` / `job` / `run` / `batch`）。残る食い違いは3つだった。

1. **`intake` という名前**。取り込みは外の仕組みの仕事で、goalie は集約マークダウンを読むだけ。ドメイン名が旧設計のままだった。
2. **ナレッジ整理にドメインが無い**。手で動かすときは `knowledge_curate.py` というモジュール名のスクリプトを直接呼んでいた。まとめ（knowledge_digest）も同じ。
3. **`derivatives` がトップレベル**。派生物の棚卸しは診断・保守の仕事で、`system` の下が自然。

## 決定と実装

| 以前 | 現在 | 理由 |
|---|---|---|
| `goalie intake event/harvest/list/check` | `goalie posts event/harvest/list/check` | 扱う対象は集約マークダウンの投稿。コレクタ名 `posts` と揃う |
| `intake_mark.py preview/run`（直接実行） | `goalie posts mark preview/run` | 印付けも投稿のドメインの仕事 |
| `knowledge_curate.py run` 等 | `goalie knowledge curate` / `goalie knowledge digest` / `goalie knowledge audit`、`goalie knowledge undo <id>` / `goalie knowledge selfcheck` | ナレッジは独立したドメイン。`audit` は共有境界の監査と回答処理だけを行う（`curate --audit-only` という 2 つ目の書き方は廃止）。段名（knowledge_curate 等）は内部のまま |
| `event_list.py stats`（直接実行） | `goalie posts stats` | 出来事の計測も投稿のドメインの仕事 |
| `goalie derivatives run/status` | `goalie system derivatives run/status` | 診断・保守として system 配下 |
| その他 | 変更なし | proposal/request/goal/work/policy/vault/job/run/batch はドメイン概念で切れている |

- 旧サブコマンドの互換層は残さない。`goalie intake`・`goalie derivatives` は unknown になる。ウィザード・DAG例・ドキュメント・構成図・テストの全表面を追随させた。
- ドメイン別 CLI より前のトップレベルの名前も残さない。短縮形として残っていた `goalie e2e` は `goalie system e2e` に一本化し、呼べなくなっていた内部の `obsidian` パーサーは消した。
- 内部の引数定義も、`goal init`・`policy report`・`proposal list` のように打つとおりの名前で持つ。旧名（`proposals`・`patterns`・`approval-report`・`policy-ack` など）への読み替えはしない。
- ヘルプ・エラーは日本語にそろえ、エラーの頭には打ったコマンド名（`policy criteria: …`・`job finish: …`）を付ける。終了コードは 0 完了・1 失敗・2 引数か対象の誤り・3 競合とし、受け渡しの結果を返す `job` だけは別に持つ。
- `posts.py`・`posts_mark.py`・`knowledge_curate.py`・`knowledge_digest.py`・`derivatives.py`・`event_list.py`・`event_triage.py` はモジュールとして使い、直接実行の入口は持たない。手で動かすときは上の表のコマンドを使う。
- `--dir` はほかのドメインと同じく、アクションの前後どちらに書いてもよい。
- 段（stages）のコマンドは `["goalie","posts","harvest",…]`・`["goalie","system","derivatives","run",…]`・`["goalie","knowledge","curate"|"digest"|"audit",…]` に寄せた。印付けの段は内部モジュール呼び出し（`posts_mark`）のまま。
- 設定・ファイルの改名:
  - `goalie.json` の `intake` ブロック → `posts` ブロック（中の `public`・`private`・`sources`・`me`・`allow_private_copilot` は同名）
  - `tools/goalie/intake.py` → `posts.py`、`intake_mark.py` → `posts_mark.py`（テストも追随）
  - 印の台帳 `.goalie/discovery/intake-marks.json` → `posts-marks.json`（lock も `posts-marks.lock`）
  - 外部向けガイドライン `docs/guides/goalie-intake-guideline.md` → [goalie-posts-guideline.md](../guides/goalie-posts-guideline.md)
  - ウィザードの項目キー `intake_*` → `posts_*`（表示文言は平易なまま）、印付けジョブの LABEL `intake-mark` → `posts-mark`
- Luna 前提: サブコマンドの入力は小さな構造化入力・bounded choices のまま変えない。決定的な仕事は goalie 側、という境界も変えない。変えたのは名前と置き場所だけ。

## 移行（共有を広げない・停止優先）

- **ウィザード再実行**で旧 `intake` ブロックを `posts` に移し、旧キーを消す。新旧が混在していれば次のように寄せる。
  - 置き場所は `public` が積集合、`private` が和集合
  - `sources` は取得元ごとに厳しい方（両方で `public` のものだけ `public`）
  - `me` は和集合
  - `allow_private_copilot` は両方 `true` のときだけ `true`
  - 旧ブロックの未知のキーは引き継がない。`sources` の未設定（キーなし）と空 `{}` の区別は保つ
- **実行時（ウィザード未再実行）**: `posts.read_config` は旧 `intake` が残っていれば同じ寄せ方で読む。旧だけのときは置き場所を読まない（`sources` の上限と `me` だけは厳しい側として効かせる）。#1454 の events.events / info_intake と同じ考え方。
- **旧設定点検**: 旧 `intake` が残っていれば対象に入れる。`posts` がある（移行済み）ときだけ「旧設定のみ削除」の候補（選択削除・控え付き）。`posts` が無ければ削除候補にせず「旧設定 intake → posts（初期設定ウィザードを再実行）」と案内する。配置先の `intake.py`・`intake_mark.py` は旧モジュールとして点検・選択削除の対象。DAG が旧モジュール、廃止したトップレベルのコマンド（`goalie intake`・`goalie derivatives`・`goalie cycle` など。一覧は `setup_wizard.OLD_COMMANDS`）、直接実行をやめたスクリプトを呼んでいれば手で確認の対象にする。控えの復元も同じ判定を使う。
- **印の台帳**: ウィザード再実行で `intake-marks.json` があり `posts-marks.json` が無ければ移す。両方あれば消さずに旧設定点検で案内する。実行時に旧台帳だけがある場合は印付けを止めてウィザード再実行を案内する（旧台帳の印を「印なし」として読み直すことはしない）。
- 実環境ではウィザード再実行で DAG とプロンプトを更新する（手編集は `.new` 差分で確認）。

## 変えなかったもの

- 仕事の聞き出し（state の `intake`、tag `intake`、`--intake` / `--no-intake` など）は別概念なので変えない。
- 派生物の出典記録の保存形式キー `intake_guard` / `intake_versions` は変えない（新旧の照合を壊さないため）。関数名など保存形式でないものは posts 系に改名した。
- 投稿の版の台帳 `.goalie/discovery/intake-versions.json` は名前を変えない（非共有の履歴を引き継ぐため）。
- 設定ブロック `knowledge_curate` / `knowledge_digest`、段名、`schedule` のキーは内部名として維持した。
- 旧経路点検の旧 DAG 名（`intake-mark.yaml` など）の列挙は残す。

## 未確認

- 実 Windows・Copilot アプリ・Dagu での動作（ウィザード再実行による移行、生成 DAG の実行）は未確認。
