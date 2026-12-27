# 判断基準の聞き出し 実装計画（段階 0〜2 と追加案 2・3）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 判断の記録に理由を通し、判断基準カードを作る・承認する・依頼文に載せるところまでと、割れた組の一覧を入れる。

**Architecture:** カードの読み書き・承認台帳・割れた組の検出は新しい `criteria.py` に置き、判断の収集と依頼文は `goalie.py` に残す。記憶の参照記録は `runner.py` の 1 手ずつ渡す依頼、見送り理由は `discovery.py` の評価資料に足す。

**Tech Stack:** Python 標準ライブラリ、unittest。

**Spec:** [2026-12-27-goalie-judgment-elicitation-design.md](2026-12-27-goalie-judgment-elicitation-design.md)

**範囲外:** 段階 3（質問の生成、「今日」の区画、過去の判断との照合）。実際の履歴で割れた組の上位 20 組を人が見て、5 組以上使えると分かってから別に計画する。

## Global Constraints

- 承認の要否（`auto` / `ask` / `deny`）は変えない。人が承認していないカードは載せない。
- 非共有のカードは非共有の仕事だけに載せる。非共有の見送り理由は評価資料に載せない。
- 掲載は最大 3 件、見送り理由は最大 5 件、覆されて止める件数は 2、類似度の下限は 0.25。
- 理由は 1 行・200 字までに切る。Python 3.11 と Windows で動くこと。

## Review Focus

- カードが手で壊された: そのカードだけ使わず、仕事は起きる。
- 台帳が壊れた: 掲載しないで警告し、台帳を上書きしない。
- 旧記録に理由・選択肢・作用名が無い: 例外にせず、理由は空にする。
- 古い ltm-use で ID が表示されない: 参照の記入を求めず、従来どおり終わる。
- 報告に検索結果に無い記憶 ID が書かれた: 無視する。

---

### Task 1: 却下の理由と作用名を判断記録に通す

**Files:** Modify `tools/goalie/goalie.py`（`take_reply`・`collect_judgments`・`add_precedent_prompt`） / Test `tools/goalie/test/test_criteria.py`

**Interfaces:** Produces `collect_judgments(folders) -> list[dict]` の行に `action`・`reason`・`options`・`detail`・`criteria`・`visibility`・`at` を足す。

- [ ] 失敗するテスト: `却下 a1 納期が未確定` の後、行の `reason == "納期が未確定"`、`action == "hub.comment"`。journal に理由が無い旧記録は `state` の `note` から補う。依頼文に「理由: 納期が未確定」が出る。改行を含む長い理由は 1 行 200 字に切る。
- [ ] 実装し、`test_criteria`・`test_delegation_phase2`・`test_pattern_discovery` を通してコミット。

### Task 2: 役に立った記憶だけを参照済みにする

**Files:** Modify `.github/skills/ltm-use/scripts/recall_memory.py`（`format_result` に `ID:` 行。版 5.9.0 と CHANGELOG）、`tools/goalie/runner.py`（`_do_search`・`_judge_work`・`_do_record`・手順文・`_step_report`） / Test `tools/goalie/test/test_job_step.py`、`.github/skills/ltm-use/tests/test_recall_read_only.py`

**Interfaces:** steps の記録に `memory_ids: list[str]`（検索結果にあった ID）と `used: list[str]`。報告の行は `役に立った参考: <ID>[, <ID>]`。参照の記録は `recall_memory.py --ids <ID,...>` で行う（この形は access_count を 1 増やす）。

- [ ] 失敗するテスト: 検索結果に無い ID は無視する / 報告の行は結果の本文に残らない / 記入が無ければ何も増えない / 送り直しても 1 回だけ / ハブの作業では記録しない / ID が無い出力では記入を求めない。
- [ ] 実装し、両方のテストを通してコミット。

### Task 3: 見送った理由を提案の評価に渡す

**Files:** Modify `tools/goalie/discovery.py`（`evaluation_material`）、`tools/goalie/goalie.py`（呼び出し 2 か所と `rejected_proposals`） / Test `test_discovery.py`、`test_criteria.py`

**Interfaces:** `evaluation_material(goal, config, excluded, remaining, rejected=())`、`rejected_proposals(d) -> list[dict]`（`title`・`why`・`reason`）。

- [ ] 失敗するテスト: 似た見送りの題と理由が載る / 無関係なものは載らない / 最大 5 件 / 非共有・出典を確認できない・自動の見送りは載らない / 既定の呼び出しでは資料が変わらない。
- [ ] 実装してコミット。

### Task 4: 判断基準カードの読み書き・承認・掲載・停止

**Files:** Create `tools/goalie/criteria.py` / Modify `goalie.py`・`domain_cli.py`・`setup_wizard.py`（配布する一覧） / Test `test_criteria.py`

**Interfaces:**
- `parse(text) -> dict`（`topic`・`visibility`・`decision`・`title`・`条件`・`例外`・`根拠`・`未確認`）。不正なら `ValueError`
- `add(ws, text, ts) -> str`、`decide(ws, ident, status, reason, by, ts)`
- `rows(ws, judgments) -> list[dict]`（`id`・`status`・`misses`・`card`・`error`）
- `select(ws, judgments, query, private, limit) -> list[dict]`
- CLI: `goalie policy criteria import|list|show|approve|reject|candidates --dir <ワークスペース>`

- [ ] 失敗するテスト: 同じ本文は同じ ID / 承認前は載らない / 承認後に本文を直すと載らない / 非共有の境界 / 覆し 2 件で止まり、再承認で戻る / 壊れたカード・台帳・シンボリックリンク / 承認しても承認段は変わらない。
- [ ] 実装してコミット。

### Task 5: 割れた組の一覧

**Files:** Modify `criteria.py`・`goalie.py` / Test `test_criteria.py`

**Interfaces:** `split_pairs(judgments, limit=20, minimum=0.25) -> list[dict]`（`score`・`left`・`right`）。

- [ ] 失敗するテスト: 似た状況で承認と却下に割れた組が出る / 同じ判断・違う作用・違う公開範囲・違う選択肢・本文が同一の組は出ない / 1 つの判断は 1 組だけ / `candidates --explain` が類似度と両方の理由を出す。
- [ ] 実装してコミット。

### Task 6: 聞き出しモードと文書

**Files:** Modify `.github/skills/grill-with-docs/SKILL.md`・`meta.yaml` / Create `.github/skills/grill-with-docs/references/elicitation.md` / Modify `tools/goalie/README.md`、設計書、`changelog/unreleased/`

- [ ] 参照文書のカードの見本を `criteria.parse` が受け付けるテストを `test_criteria.py` に足す。
- [ ] スキル目録の生成、利用者向け文書の検査、goalie と ltm-use の全テストを通してコミット。
