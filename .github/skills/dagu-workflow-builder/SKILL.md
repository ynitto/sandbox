---
name: dagu-workflow-builder
description: この環境に入っているスキルのスクリプトをつなぎ、つなぎ方を LLM に頼らず Dagu のワークフロー（DAG）を組み立てる。スクリプトで埋まらないところだけエージェント CLI（既定 kiro-cli）を呼ぶステップを入れられる。「Dagu のワークフローを作って」「スキルのスクリプトをつないで定期実行にして」「この入力からこの成果物まで自動で流す DAG を作って」などで発動する。テンプレートとプロファイルで環境に合わせた DAG を生成し、失敗ログを診断できる。
metadata:
  version: 0.2.0
  tier: experimental
  category: orchestration
  tags:
    - dagu
    - workflow
    - dag
    - script-chain
    - deterministic
---

# dagu-workflow-builder

インストール済みのスキルが持つスクリプトを「型」でつなぎ、Dagu v2 の DAG を書き出す。
つなぎ方は `scripts/chain.py` が決定的に探す（LLM を呼ばない）。同じスキル・同じ入力なら、
どの環境でも同じ DAG ができる。

## パス解決

この SKILL.md が置かれているディレクトリを `SKILL_DIR` とする。

```bash
CHAIN="python3 ${SKILL_DIR}/scripts/chain.py"
BUILD="python3 ${SKILL_DIR}/scripts/build_dag.py"
DIAGNOSE="python3 ${SKILL_DIR}/scripts/diagnose.py"
```

## 仕組み

- 各スキルは、スクリプトが受け取るもの・作るものを `chain.json`（スキル直下）で宣言する。
  書き方は [references/contract.md](references/contract.md)。
- `chain.py` は各エージェントのスキル置き場（`~/.copilot/skills`・`~/.claude/skills`・`~/.codex/skills`・
  `~/.kiro/skills`・`~/.agents/skills`・`~/.config/opencode/skills` の順）を見て宣言を集める。
  同じ名前のスキルは先に見つかった方を使う。`--skills-dir` か環境変数 `DAGU_CHAIN_SKILLS` で置き場を差し替えられる。
- 手元の入力の型（`--from`）から目的の型（`--to`）まで、ステップの延べ数が最小になる経路を選ぶ。
  同じ数なら「スキル名/アクション名」の順で前のものを使う。
- **原則、エージェントを使わずに組む。** エージェント CLI にプロンプトを渡すアクション（`"agent"`）は、
  `--allow-agent` を付けたときだけ使う。付けても重く数えるので、スクリプトだけでつながるところはスクリプトが選ばれる。
  CLI の起動方法は `agents/<名前>.json`（既定 `kiro`）から組む。

## 手順

1. **何が作れるかを見る**

   ```bash
   $CHAIN scan
   ```

   作りたい成果物の型が「作れる型」に無ければ、そこで止めて利用者に伝える（推測で DAG を書かない）。
   スクリプトはあるのに `chain.json` が無いスキルは、利用者の了承を得て宣言を足す（手順 5）。

2. **チェーンを確かめる**

   ```bash
   $CHAIN plan --from openapi=./openapi.yaml --to openapi-report
   ```

   - 入力のパスを省く（`--from openapi`）と、実行時に渡す引数になる。
   - 複数の目的は `--to` を重ねる。独立したステップは Dagu が並列に流す。
   - 選ばれた経路が意図と違うときは `--avoid <スキル>` か `--avoid <スキル>/<アクション>` で外す。
   - 組めないときは、足りない型と、それを作れるアクションの有無が出る。その内容を利用者に伝える。
   - 「エージェント CLI を呼ぶアクション（…）を使えば組める」と出たら、そこで止めて利用者に伝える。
     先にそのところをスクリプトで埋められないか（変換するスクリプトを持つスキルがないか）を確かめ、それでも無く、
     利用者が了承したときだけ `--allow-agent` を付けて作り直す。その DAG は実行のたびに LLM を使う。

3. **DAG を書き出す**

   ```bash
   $CHAIN build --from openapi=./openapi.yaml --to openapi-report \
     -o ~/.config/dagu/dags/openapi-check.yaml
   ```

   - エージェント CLI は `--agent-cli <名前>`、モデルは `--agent-model <モデル>` で選ぶ（アクションが `cli` を指定していればそちらが勝つ）。
     定義は `$KIRO_AGENTS_DIR` → `./agents` → `~/.agents/agents` → `~/.kiro/agents` の順に探す。
   - アクションのパラメータは `--param 名前=値`（1 つのアクションに絞るなら `--param スキル/アクション.名前=値`）。
     既定値の無いパラメータは、実行時に渡す引数になる。
   - 定期実行にするなら、書き出した YAML の先頭に `schedule:` を足す（生成物を直すのはそれだけにし、
     つなぎ方を変えたいときは作り直す）。

4. **実行して確かめる**

   ```bash
   dagu validate ~/.config/dagu/dags/openapi-check.yaml
   dagu start ~/.config/dagu/dags/openapi-check.yaml -- IN_OPENAPI=/abs/path/openapi.yaml
   ```

   成果物は実行ごとの作業フォルダ（`DAG_RUN_WORK_DIR`）にできる。どのファイルがどの型かは
   YAML の先頭のコメントに書いてある。

5. **宣言を足す（必要なときだけ）**

   スキルのスクリプトを読み、[references/contract.md](references/contract.md) の形で `chain.json` を書いて検査する。
   スクリプトが無く、エージェントに任せるしかない変換は `"agent"` のアクションで書く。スキルにしない
   手元だけの宣言は別のファイルに書き、`--actions <ファイル>` で足す（`scan` / `check` / `plan` / `build` のどれにも効く）。

   ```bash
   $CHAIN check <スキルのディレクトリ>
   $CHAIN --actions ./my-actions.json check
   ```

   型の名前は既存の宣言（`scan` の「作れる型」）にあるものを優先して使う。同じものに別の名前を付けると
   チェーンがつながらない。

## 環境に合わせて作る（テンプレートとプロファイル）

1. `$BUILD list` で定期実行、変化の取得と処理、失敗通知のテンプレートから選ぶ。
2. 利用者が用意したプロファイルを使い、実行環境で
   `$BUILD doctor --profile ./環境.profile.json --template scheduled-script` を実行する。NG の項目を確認する。
3. `$BUILD build --template scheduled-script --profile ./環境.profile.json --param 'description=毎朝の集計' -o ./daily-report.yaml`
   で生成する。生成した DAG は書き出す前に検査される。
4. `$BUILD validate ./daily-report.yaml` で生成済みの DAG を再検査できる。

実在の環境値は利用者のプロファイルで管理する。認証情報は環境変数か dotenv で渡す。
形式は [references/environments.md](references/environments.md)、通しの使用例は [examples/README.md](examples/README.md)。

## 失敗を診断する

`$DIAGNOSE ./failure.log --dag ./daily-report.yaml` でログの分類、根拠、修正案を確認する。
ログを標準入力から読むときはファイル引数を省く。機械で読むときは `--json` を付ける。
修正案を人が確認・承認してから直す。診断では **DAG の自動書き換え・自動再実行はしない**。
分類と修正案の方針は [references/diagnosis.md](references/diagnosis.md)。

## しないこと

- DAG のステップを手で書き足して、宣言に無いスクリプトをつながない（他の環境で同じ DAG が作れなくなる）。
- 宣言に無いエージェントのステップを DAG に手で足さない。エージェントに任せる変換も `"agent"` のアクションとして宣言し、入出力の型を決める。
- 実在の環境値・認証情報を DAG やプロファイルのサンプルに書かない。
- 診断結果だけで本番 DAG を自動で書き換えない。
