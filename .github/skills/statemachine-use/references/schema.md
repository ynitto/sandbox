# YAML ステートマシン スキーマ リファレンス

ワークフロー YAML ファイルの完全な仕様です。

## 目次

- [トップレベルフィールド](#トップレベルフィールド)
- [入力の宣言 (inputs)](#入力の宣言-inputs)
- [ステート定義](#ステート定義)
- [トランジション定義](#トランジション定義)
- [ワイルドカードトランジション](#ワイルドカードトランジション)
- [Config ブロック](#config-ブロック)
- [コンテキスト変数リファレンス](#コンテキスト変数リファレンス)
- [完全サンプル](#完全サンプル)

## トップレベルフィールド

| フィールド | 型 | 必須 | 説明 |
|-------|------|----------|-------------|
| `name` | 文字列 | はい | ワークフローの表示名 |
| `description` | 文字列 | いいえ | ワークフローの説明 |
| `initial_state` | 文字列 | はい | 開始ステートのID |
| `inputs` | オブジェクト | いいえ | 実行する人が入れる値の宣言（[入力の宣言](#入力の宣言-inputs)） |
| `context` | オブジェクト | いいえ | 初期コンテキストのキーと値のペア（人が入れない固定値） |
| `config` | オブジェクト | いいえ | エンジン設定の上書き |
| `states` | オブジェクト | はい | state_id → ステート定義のマップ |
| `transitions` | リスト | はい | トランジション定義のリスト |

## 入力の宣言 (inputs)

実行する人が入れる値を、トップレベルの `inputs:` に**名前・必須か任意か・既定値・入力の種類**で書く。
アクションや条件の `{{キー}}` を拾って推し量るより、定義を読んだだけで「何を入れれば動くか」が分かる。
agent-app はこの宣言の順・`label` で入力ダイアログを出し、エンジンは実行前に同じ宣言で必須の欠けを断る。

```yaml
inputs:
  month:                       # キー。アクションでは {{month}} で使う
    label: 対象月               # 画面に出す名前（省略時はキー）
    type: month                # 入力の種類（下表。省略時は text）
    description: 集計する月     # 入力欄に薄く出す 1 行（任意）
  format:
    label: 出力形式
    type: choice
    options: [md, html]        # type: choice のときだけ書く
    default: md                # 空のまま実行したときに使う値
  note:
    label: 補足
    required: false            # 任意。空なら {{note}} は空文字になる
```

| 項目 | 型 | 既定 | 説明 |
|---|---|---|---|
| `label` | 文字列 | キー | 画面に出す名前 |
| `required` | 真偽値 | `true` | `false` で任意。**書かなければ必須** |
| `default` | 文字列・数値・真偽値 | — | 空のとき使う値。入力欄には初めから入る |
| `type` | 文字列 | `text` | `text` / `multiline` / `number` / `date`（YYYY-MM-DD）/ `month`（YYYY-MM）/ `email` / `url` / `choice` |
| `options` | 配列 | — | `type: choice` の選択肢。`default` は選択肢のどれか |
| `description` | 文字列 | — | 入力欄に薄く出す 1 行 |

- **必須と任意の決まり**: `required: true`（既定）の値が空で、`default` も無ければ実行前に止まる
  （`入力してください: 対象月（month）`）。任意の値が空なら `{{キー}}` は空文字になる——素の `{{キー}}` を課題文に残さない。
- **キー `input`** を宣言すると、入力本文（`--input`、`{{input}}`）の名前と種類を決められる。
- 実行時にエンジンが入れる値（`today` / `now` / `last_output` / `history` / `step_count` /
  `current_state` / `context` / `check_*`）は宣言できない。
- 知らない項目（`requried` のような綴り違い）や、選択肢に無い `default` は検証エラーになる。
- `context:` は人が入れない固定値（ループの上限など）の置き場。人に訊く値は `inputs:` へ書く。
  `inputs:` を書いた定義では、agent-app は宣言した値だけを訊く（`{{キー}}` からの推測はしない）。
- 値の渡し方: `run_machine.py … --context month=2026-09`。会話で回すときは
  `next_state.py {名前} --inputs --context '{"month":"2026-09"}'` が宣言と欠けた必須（`missing`）を返す
  （欠けがあれば終了コード 4）。

## ステート定義

```yaml
states:
  my_state:
    description: "短い人が読めるラベル"
    action: |
      このステートに入ったときに LLM へ送るプロンプト。
      テンプレート変数をサポート: {{variable_name}}
      利用可能な組み込み変数:
        {{input}}           - マシンに渡された元の入力
        {{last_output}}     - 最後に実行されたステートの出力
        {{current_state}}   - このステートのID
        {{step_count}}      - 発生したトランジションの数
        {{history.STATE_ID}} - 特定の名前付きステートの出力
    action_file: actions/my_state.md   # 外部ファイル参照（action より優先）
    terminal: false
    on_enter: "オプション: action に前置される追加指示"
    on_exit: "オプション: action の後、トランジション前に実行される指示"
    output_key: "my_key"  # このステートの出力を context.my_key にも格納
```

### ステートフィールド

| フィールド | 型 | 必須 | デフォルト | 説明 |
|-------|------|----------|---------|-------------|
| `description` | 文字列 | いいえ | ステートID | 人が読めるラベル |
| `action` | 文字列 | はい* | — | このステートの LLM プロンプト。`file: path` 形式でファイル参照も可。*終端ステートでは不要 |
| `action_file` | 文字列 | いいえ | — | アクションを外部マークダウンファイルで指定（`action` より優先）。workflow.yaml からの相対パス |
| `terminal` | 真偽値 | いいえ | false | true の場合、ここで実行終了 |
| `on_enter` | 文字列 | いいえ | — | action プロンプトに前置されるプレフィックス |
| `on_exit` | 文字列 | いいえ | — | action 後のプロンプト（出力は格納されるがルーティングには使用しない） |
| `output_key` | 文字列 | いいえ | — | `context[output_key]` にも出力を格納 |
| `max_retries` | 整数 | いいえ | 0 | `output_validator` 検証に失敗した場合の action のリトライ回数 |
| `output_validator` | 文字列 | いいえ | — | 出力の第1行を検証するルール。書式: `startswith:VAL1,VAL2` — いずれかの値で始まること。検証失敗時は `max_retries` 回までリトライする |
| `check` | 文字列 / 配列 / オブジェクト | いいえ | — | **決定的検査**。action の後にハーネスが実行するコマンド。終了コードが遷移の材料になる（[検査](#決定的検査-check)） |
| `effect_retry` | 文字列 | いいえ | — | 操作の結果が分からないときの再実行方針。`never` または `once_after_verify` |
| `effect_verify` | 文字列 | `effect_retry` 指定時 | — | 結果を読み直す場所を短く書く（例：登録一覧の受付番号）。空白だけは不可 |
| `check_retries` | 整数 | いいえ | `max_retries` | 検査が落ちたときに同じステートをやり直す回数 |
| `check_on_exhausted` | 文字列 | いいえ | `escalate` | 再投入を使い切っても落ちるときの動作。`escalate` \| `continue` \| `error` |
| `check_feedback` | 真偽値 | いいえ | true | 再投入時に検査の出力を課題文へ足すか |
| `max_tool_rounds` | 整数 | いいえ | 0（＝宣言なし） | 外部ハーネスがこのステートのツールループに許すモデル呼び出し回数（[呼び出し回数の上限](#呼び出し回数の上限-max_tool_rounds)） |
| `judge` | オブジェクト | いいえ | — | **判定だけのステート**。問いと選択肢を書き、判定 AI が 1 語を選ぶ（[判定だけのステート](#判定だけのステート-judge)）。`action` を併記するとそれが判定 AI の無いときの生成用プロンプト（省略時は宣言から短い文を作る）。`check` / `terminal` とは併用できない |

### 操作の結果が分からないとき (effect_retry)

登録や送信などの操作をもう一度実行してよいかを、goalie が作業の指示に加える。
どちらの方針でも `effect_verify` を指定する。実行前に指定先を読んで現在の状態を控え、実行後に読み直して比べる。検査や検証のやり直しで副作用が繰り返されないよう、`check_retries` / `max_retries` とは併用できない（定義エラー）。judge / 終端ステートにも書けない。

- `never`：二重登録・二重決済のおそれがある場合や、再実行が安全か分からない場合に使う。実行は 1 回だけ。指定先を読み直して変化がなければ、押し直さずに実行回数・読み直した状態・入力値を報告して止める。
- `once_after_verify`：同じ内容で上書き保存するなど、再実行しても安全な場合に限る。指定先を読み直して変化がなければ、同じ入力でもう 1 回だけ実行する。それでも変化がなければ、実行回数・読み直した状態・入力値を報告して止める。

### 呼び出し回数の上限 (max_tool_rounds)

ステート 1 つを進めるあいだに、外部ハーネス（`agentcore.harness.statemachine`）がモデルへ何回
問い合わせてよいかの上限。**このエンジン自身は使わない**——宣言の置き場をステート単位に揃える
ための素通しである（`check_retries` と同じ階層に書ける、が対象は別物: `check_retries` は
「検査が落ちたらやり直す回数」、`max_tool_rounds` は「1 回の試行のなかで道具を呼べる回数」）。

決まり方は 宣言 ＞ 環境変数 ＞ ハーネスの既定（8）。

| 出どころ | 効く範囲 | 用途 |
|---|---|---|
| ステートの `max_tool_rounds` | そのステートだけ | 運用の意思。書いたら必ず勝つ |
| `AGENT_MAX_TOOL_ROUNDS_WRITE` | `write:` を宣言したステートだけ | 編集の周だけ締める腕 |
| `AGENT_MAX_TOOL_ROUNDS` | 全ステート | 実行全体を締める腕 |

環境変数を用意したのは腕を引くためで、腕ごとにワークフローを全部書き換えると「どの上限で
切られたのか」が後から読めなくなる。小型モデルで編集を回すときは 2〜3 が実測の推奨帯だが、
read 系・判定系まで一律に締めると調査の周が足りなくなる——だから編集用の環境変数を分けてある。

**宣言があるステートには環境変数は効かない。** 同じ規則は他の層にも及ぶ——たとえば
`agents/ollama.json` の `write_args` は `--max-rounds 12` を宣言しているので、
`agent-ollama` の本番実行は環境変数では締まらない。測定条件が運用の宣言を黙って
上書きしない側に倒してある（腕を引くなら宣言側で引く）。

```yaml
states:
  implement:
    write: src/humansize.py       # 編集対象を宣言したステート
    max_tool_rounds: 3            # ここでは 3 周まで（環境変数より優先）
```

### 決定的検査 (check)

`output_validator` が見るのは**モデルが書いた第1行の書式**であり、「PASS」と書くのはモデル自身である。
`check` は対照的に、**ハーネスが実行するコマンドの終了コード**を遷移の材料にする。モデルは検査の
中身にも結果にも触れない。

```yaml
states:
  implement:
    action_file: actions/implement.md
    output_validator: "startswith:OK"
    check: "python3 -m pytest tests/test_humansize.py -q"   # ← 事実はこれが決める
    check_retries: 2
```

宣言の形は 3 つ。**シェルは介さない**（argv を直接実行する）ので、パイプ・リダイレクト・変数展開は
使えない。必要ならスクリプトにまとめる — 文字列にシェル記号があれば投入前にエラーになる
（黙って別物を実行するより落とす）。

```yaml
check: "python3 -m pytest tests/ -q"                        # 文字列（shlex で分割）
check: ["python3", "-m", "pytest", "tests/"]                # 配列（分割済み）
check: {command: "python3", args: ["-m", "pytest"], timeout_sec: 300}   # 既定 120 秒
```

動きは 3 段。

1. action の後に検査を実行する。**通れば次へ**。
2. 落ちたら同じステートを `check_retries` 回までやり直す。`check_feedback: true`（既定）なら
   測った不一致を課題文へ足す（受入は真偽だけでも変わらないが、実測では再試行が 28% 速い）。
3. 使い切っても落ちるときは `check_on_exhausted` が決める。

| `check_on_exhausted` | 動作 | 使いどころ |
|---|---|---|
| `escalate`（既定） | 実行を止め、結果に `escalate: true` を立てる（agent-loop は終了コード 3） | **この段では解けない**の宣告。上位の段（クラウド）へ回すシグナル |
| `continue` | 検査結果をコンテキストへ入れたまま遷移評価へ進む | 失敗経路を自分でグラフに書く場合（修復ステートへ分岐する等） |
| `error` | 通常の実行エラーとして落とす | 落ちたら止まってほしいだけの場合 |

`escalate` を既定にしているのは実測による — 再投入で直るのは「仕様の読み違い」族だけで、
「作業の丸ごと欠落」族は同じ診断を突きつけても 9/9 が同形で失敗する。決定的に同じ壊れ方をする
以上、引き直しでは埋まらないので、上限は 1〜2 で足り、到達したら段を上げるのが正しい。

#### 検査結果のコンテキスト変数

検査を宣言したステートでは、次の 3 つが `condition_rule` から使える。**ハーネスが測った事実**
であって、モデルが書いたテキストではない。

| 変数 | 値 | 説明 |
|---|---|---|
| `check_status` | `"0"` / `"1"` / … / `"error"` | 終了コードの文字列。実行できなかった場合（タイムアウト・コマンド不在）は `"error"` |
| `check_ok` | `"true"` / `"false"` | 終了コード 0 かつ実行できた場合のみ `"true"` |
| `check_output` | 文字列 | 診断の先頭行（stderr 優先） |

```yaml
transitions:
  - from: implement
    to: review
    condition_rule: "equals:check_ok:true"      # 成果物が実際に通ったときだけ進む
    priority: 1
  - from: implement
    to: repair
    condition_rule: "equals:check_ok:false"     # check_on_exhausted: continue のとき
    priority: 2
```

検査を宣言していないステートからこれらのキーで分岐すると、キーが存在せず
`condition_rule` は LLM 評価へフォールバックする——「決定的に見ているつもりが自己申告で
決まっていた」に静かに戻る。**この組み合わせは検証エラーにする**（投入前に落ちる）。

#### 編集対象の割付 — `write`（agent-loop の headless 実行）

定型の事前分解では、そのステートが編集するファイルまで決まっている。`write` に宣言すると、
agent-loop の headless ハーネスは制御周（「次の一手」をモデルに訊く周）を挟まず、
最初から編集 CLI をそのファイルへ向けて呼ぶ。

```yaml
states:
  implement:
    action_file: actions/implement.md
    write: src/humansize.py            # 文字列またはリスト
    check: "python3 -m pytest tests/ -q"
```

**`write` は 1 ステート 1 ファイル。** 2 つ以上を宣言した定義は投入前に落ちる。
小さいモデルは成果物を 2 つ同時に渡されると片方を丸ごと落とし、再投入を何度積んでも
同じ落ち方をする（実測 2026-08-29: 一括 0/3・1 成果物ずつ 3/3・再投入 0）。定型業務が
通っているのは 1 ステート 1 成果物に割れているからで、成果物が 2 つあるなら**ステートを
割る**——それぞれに `check` を付け、後段のステートは前段が書いたファイルを前提にしてよい。

```yaml
states:
  implement:                              # 成果物 1: 実装
    write: src/humansize.py
    check: "python3 -m pytest tests/ -q"
  add_tests:                              # 成果物 2: テスト（別ステート）
    write: tests/test_humansize.py
    check: "python3 -m pytest tests/ -q"
```

割付は制御席のモデルに訊く仕事ではない——訊くと小型モデルは pytest 実行や pip install の
調査ループで周を使い切る（実機再測 2026-08-15 の失敗機序）。検査（check）だけを材料に
遷移するステートでは、編集 CLI が契約文を返さず黙って直しても、書込完了を機械契約で
受理して check に判定を委ねる。検査の再投入も同様に、前の試行が書いたファイルへの
編集から直接入る。

### 判定だけのステート (judge)

「N 語のどれかを 1 語で答える」だけのステート（分類・振り分け・段階の評価）は、アクションを
書かずに `judge:` で宣言する。

```yaml
states:
  classify:
    judge:
      question: "このイシューの種類はどれか"
      choices:
        BUG: "動作の不具合の報告"
        FEATURE: "新しい機能の要望"
        QUESTION: "使い方の質問"
      # input: "{{input}}"       # 判定 AI が読む状態。省略時は初期ステートなら input、他は last_output
      # unsure: "UNSURE"         # どれでもない・確度不足のときに出す語
      # min_confidence: 0.0      # これ未満なら unsure に倒す
    output_key: classification
transitions:
  - from: classify
    to: bug
    condition_rule: "startswith:classification:BUG"
```

出力は選ばれたキー（か `unsure` の語）の 1 語で、`output_key` と `condition_rule` は通常の
ステートと同じに使える。`output_validator` を書かなければ `startswith:BUG,FEATURE,QUESTION,UNSURE`
が自動で付く。`action` / `action_file` を併記した場合、判定 AI があるときは使われず、無いときの
生成用プロンプトになる（省略時は宣言から短い文を自動で作る。理由や本文を書かせないそちらの方が安い）。

| 実行の形 | ステートの中で起きること |
|---|---|
| 判定 AI がある（ハーネス、`run_machine.py --judge auto` で agent-herd が使える） | judge に choice 1 問。**生成は 0**。`other`（どれでもない）と確度不足は `unsure` の語になる |
| 判定 AI が無い | 宣言から作った短いプロンプト（選択肢を列挙し、キーを 1 語だけ答えさせる）で 1 回生成する。理由も本文も書かせないので、生成経路でもいちばん安い形 |

`unsure` の語は `condition_rule` で拾える（例: `startswith:classification:UNSURE` で人へ回す）。
どの候補にも当たらなければ優先度の低い無条件トランジションへ落ちる。

#### 判定 AI が必須のステート (judge_required)

`judge_required: true` を書いたステートは、判定 AI の独立した判定なしで進めない。判定 AI が無い、または
判定だけのステートで判定 AI が決めなかったときは、生成へ落とさず上位の段へ回す（`run_machine.py` は
escalate、goalie の 1 ステートずつの依頼は確認待ち）。値は `true` か `false` だけで、ほかの値は検証で落とす。

```yaml
states:
  classify:
    judge: { question: "種類はどれか", choices: { BUG: "不具合", FEATURE: "要望" } }
    judge_required: true     # 判定 AI 無しの 1 語の生成に任せない
```

未指定は従来どおり（判定 AI が無ければ生成で答える）。新しく書く判定だけのステートは `true` を推奨する。
goalie のように外部のハーネスが 1 ステートずつ回すときは、判定だけのステートに未指定のまま判定 AI が
無ければ止めて、どちらかを書いてもらう（判定 AI 無しで答えてよいときは `false` と明示する）。

### 出力契約の正規化と検査失敗の選別（実行系の動き）

定義に書く項目ではないが、実行系はステートの中で次の順に動く。どれも「決定的な手段 →
判定 AI → 生成」の順で、判定 AI が無くても生成（いちばん高い呼び出し）を増やさない。

| 場面 | 決定的 | 判定 AI があれば | 最後の手段 |
|---|---|---|---|
| `output_validator` に合わない出力 | 契約の語が第 1 行の途中にある・大文字小文字が違う・後ろの行にある、を直す | 「どの契約の語に当たるか」を 1 問（確度 0.6 以上で採用） | 再生成（`max_retries`） |
| `check` が落ちた | 環境の失敗（コマンド不在・モジュール不在・権限・接続・検査自体が動かない）なら再投入せず `check_on_exhausted` へ | 「同じ作業のやり直しで直るか」を 1 問（確度 0.85 以上の「直らない」だけ止める） | 従来どおり再投入（`check_retries`） |

### アクションの自動探索

`action` も `action_file` も指定されていない場合、`actions/{state_id}.md` が存在すれば自動で読み込む。

## トランジション定義

```yaml
transitions:
  - from: source_state_id    # 任意のステートからは "*" を使用
    to: target_state_id
    condition: |
      最後のステートの出力に対して評価する自然言語条件。
      LLM がこの条件に対して YES か NO で回答します。
      
      良い条件の例:
        "最後の出力に ERROR という単語が含まれている"
        "分類結果が BUG または FEATURE である"
        "{{retry_count}} が 2 より大きい"
        "前のステートが JSON オブジェクトを生成した"
    condition_file: conditions/source_to_target.md  # 外部ファイル参照（condition より優先）
    priority: 0
    description: "このトランジションの任意ラベル"
```

### トランジションフィールド

| フィールド | 型 | 必須 | デフォルト | 説明 |
|-------|------|----------|---------|-------------|
| `from` | 文字列 | はい | — | 元ステートのID。ワイルドカードは `"*"` |
| `to` | 文字列 | はい | — | 遷移先ステートのID |
| `condition` | 文字列 | はい* | — | 自然言語条件（LLM が YES/NO で評価）。`file: path` 形式も可。*`condition_file` または `condition_rule` がある場合は不要 |
| `condition_file` | 文字列 | いいえ | — | 条件を外部マークダウンファイルで指定（`condition` より優先）。workflow.yaml からの相対パス |
| `condition_rule` | 文字列 | いいえ | — | 決定論的評価ルール。**LLM評価より優先**して実行される。書式は下記「condition_rule 書式」参照 |
| `priority` | 整数 | いいえ | 0 | 評価順序（小さいほど先） |
| `description` | 文字列 | いいえ | — | 人が読めるラベル |
| `outcome` | 文字列 | いいえ | — | この遷移が成立する「結果」の短い名前。判定 AI の選択肢になる（下記「outcome と判定 AI」）。`condition` が無ければ条件文の代わりにもなる |

### outcome と判定 AI（agent-herd judge）

同じ元ステートから出る候補のうち **LLM 評価が要るものすべて**に `outcome` があると、
評価は「条件ごとの YES/NO」ではなく **「結果はどれか」を選ぶ 1 問**になる。選択肢は各候補の
`outcome`、それに「どれでもない」が自動で足される（選ばれると全候補が偽 = `NONE`）。

```yaml
transitions:
  - from: review
    to: approve
    outcome: "指摘なしで承認できる"
    priority: 1
  - from: review
    to: revise
    outcome: "直すべき指摘がある"
    priority: 2
```

| 実行の形 | 判定の行き先 |
|---|---|
| `agent-herd harness statemachine` | ハーネスが judge（1 トークン目の分布の読み出し）に 1 問で訊く。judge を使う条件は agent-herd の設定 `judge.model`（`agent-herd config`）による |
| `run_machine.py`（既定 `--judge auto`） | agent-herd が PATH にあり `agent-herd config --check judge` が 0 なら judge に訊く。無ければ `outcome` を条件文にして LLM に YES/NO を生成させる |
| 会話内の手動実行（`next_state.py`） | `--auto-eval` が `judge_questions` を返す。`agent-herd judge` に渡して `--judge-answers` で確定する（無ければ従来の `--eval`） |

制約: `outcome` は同じ元ステートの中で互いに違う文にする（同じ文が 2 つあると選択肢に
ならず、条件ごとの YES/NO に戻る）。`condition_rule` で決まる候補は選択肢に入らない。
`outcome` だけの遷移は**無条件ではない**（無条件は `condition` も `condition_rule` も
`outcome` も無い遷移）。

### 条件の自動探索

`condition` も `condition_file` も指定されていない場合、`conditions/{from}_to_{to}.md` が存在すれば自動で読み込む（`from` が `*` の場合は `wildcard_to_{to}.md`）。

### 無条件トランジション

自動探索でも条件が見つからず `condition_rule` も `outcome` も無いトランジションは**無条件**として扱い、評価せずそのまま成立させる（空の条件文を LLM に渡さない）。

`next_state.py --auto-eval` は、最優先の候補が無条件のとき `conditions` を組まずに次の応答を返す:

```json
{"state": "fetch", "auto_advance": true, "next_state": "parse"}
```

`priority` が後ろの無条件トランジションは、前段の条件が全て偽のときのフォールバックとして解決する。

`auto_advance` が省くのは条件評価だけで、アクションの実行と `output_validator` による成功確認は省略しない。

### condition_rule 書式

LLM を介さずにコンテキスト変数を決定論的に評価する。**`condition_rule` が評価可能な場合は `condition` の LLM 評価をスキップする**（LLM API 呼び出しが削減される）。

```yaml
# 単一ルール
condition_rule: "startswith:last_output:PASS"

# 複合条件（セミコロン区切り、AND評価）
condition_rule: "startswith:last_output:RETRY;lt:retry_count:3"
```

| 演算子 | 意味 | 例 |
|---|---|---|
| `startswith:KEY:VALUE` | `ctx[KEY]` が `VALUE` で始まる | `startswith:last_output:PASS` |
| `contains:KEY:VALUE` | `ctx[KEY]` に `VALUE` が含まれる | `contains:analysis_result:ERROR` |
| `equals:KEY:VALUE` | `ctx[KEY]` が `VALUE` と等しい | `equals:last_output:BUG` |
| `regex:KEY:PATTERN` | `ctx[KEY]` が正規表現 `PATTERN` にマッチ | `regex:last_output:^(PASS\|FAIL)` |
| `lt:KEY:NUMBER` | `ctx[KEY]` < NUMBER | `lt:retry_count:3` |
| `gte:KEY:NUMBER` | `ctx[KEY]` >= NUMBER | `gte:processed_count:10` |
| `not-startswith:KEY:V` | `ctx[KEY]` が `V` で始まらない | `not-startswith:last_output:PASS` |
| `not-contains:KEY:V` | `ctx[KEY]` に `V` が含まれない | `not-contains:last_output:ERROR` |
| `not-equals:KEY:V` | `ctx[KEY]` が `V` と等しくない | `not-equals:last_output:SKIP` |

- キーが `ctx` に存在しない場合は `None`（LLM評価にフォールバック）
- 解析不能なルールは `None` として扱い LLM評価にフォールバック
- インライン実行では `next_state.py --context '{"last_output":"VALUE","KEY":"VALUE"}'` でコンテキストを渡す
  （旧引数 `--last-output` / `--output KEY=VALUE` も互換として受け付けるが、`--context` に無いキーの補完としてのみ効く）

### ワイルドカードトランジション

任意のステートから適用されるトランジションを作成するには `from: "*"` を使用します:

```yaml
transitions:
  - from: "*"
    to: error
    condition: "最後の出力に 'FATAL ERROR' というフレーズが含まれている"
    priority: 100  # 通常のトランジションの後に評価
```

## Config ブロック

```yaml
config:
  max_steps: 50          # 強制停止までの最大ステート遷移数
  on_max_steps: "error"  # "error" | "stop" | ジャンプ先 state_id
  on_no_transition: "error"  # 条件が一致しない場合の動作
  verbose: false         # 各トランジションの推論をログ出力
  condition_model: "your-model-id"  # 条件評価に使用するモデルID（省略時はエージェントのデフォルトモデルを使用）
  action_model: "your-model-id"     # アクション実行に使用するモデルID（省略時はエージェントのデフォルトモデルを使用）
```

## Context Variable Reference

In `action` and `condition` strings, use `{{variable}}` syntax:

| Variable | Description |
|----------|-------------|
| `{{input}}` | Original input to the machine |
| `{{last_output}}` | Most recent state output |
| `{{today}}` | 実行日（`YYYY-MM-DD`）。組み込み。`context:` で上書き可 |
| `{{now}}` | 実行時刻（ISO 8601・秒精度・タイムゾーン付き）。組み込み。`context:` で上書き可 |
| `{{current_state}}` | Current state ID |
| `{{step_count}}` | Number of completed transitions |
| `{{history.STATE_ID}}` | Stored output from state STATE_ID |
| `{{context.KEY}}` | Any custom context variable |
| `{{KEY}}`（`inputs:` のキー） | [宣言した入力](#入力の宣言-inputs)の値。任意で空なら空文字 |
| `{{output_key}}` | Any state output stored with `output_key:` |
| `{{check_status}}` / `{{check_ok}}` / `{{check_output}}` | 直前の[決定的検査](#決定的検査-check)の結果（宣言したステートのみ） |

## Complete Example

```yaml
name: "Code Review Pipeline"
description: "Automated code review with iterative improvement"
initial_state: analyze
context:
  max_revisions: 3
  revision_count: 0

config:
  max_steps: 30
  verbose: true

states:
  analyze:
    description: "Analyze the submitted code"
    action: |
      Analyze this code for quality issues:
      {{input}}
      
      Identify: bugs, code smells, missing error handling, performance issues.
      Output a severity rating: PASS, MINOR, MAJOR, or CRITICAL.
      Then list specific issues found.
    output_key: analysis_result

  request_revision:
    description: "Request code revision"
    action: |
      Based on this analysis:
      {{analysis_result}}
      
      Write a clear, actionable revision request for the developer.
      Be specific about what needs to change and why.
    terminal: true

  approve:
    description: "Approve the code"
    action: |
      The code review is complete. Analysis:
      {{analysis_result}}
      
      Write an approval message confirming the code meets quality standards.
    terminal: true

  escalate:
    description: "Escalate critical issues"
    action: |
      CRITICAL issues were found that require immediate attention:
      {{analysis_result}}
      
      Write an escalation notice for the team lead.
    terminal: true

transitions:
  - from: analyze
    to: approve
    condition_rule: "startswith:analysis_result:PASS"  # 決定論的評価（LLM不要）
    priority: 1

  - from: analyze
    to: escalate
    condition_rule: "startswith:analysis_result:CRITICAL"
    priority: 2

  - from: analyze
    to: request_revision
    condition: "The analysis_result starts with MINOR or MAJOR"  # LLM評価
    priority: 3
```
