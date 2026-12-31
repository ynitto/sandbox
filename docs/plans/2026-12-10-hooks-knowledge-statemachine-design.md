# フックでナレッジ系スキルとステートマシンを確実に使わせる設計

> 2026-12-23 更新: Goalie 向けの作法フックは Goalie の配布物と `goalie policy hook` に統合する。権限と作法の判定は分けたまま、Copilot 側の入り口を共通化する。以降の hookpack の配置・コマンドは当初の設計の記録で、`tools/hookpack/` は 2026-12-31 に削除した（テストは `tools/goalie/test/test_discipline.py` へ移した）。現行の設定は[ドメイン別CLI設計](2026-12-22-goalie-domain-cli.md)を参照。

> 作成 2026-12-10 ／ 状態：Phase 1 実装済み（`tools/hookpack/`、goalie の job 印と「作業の記録」、初期設定ウィザード）。Phase 2 以降は設計案
> Phase 1 の実装上の決定：hookpack の基盤（CLI・doctor・印付きインストーラ）は未実装のため、`tools/hookpack/runtime/hook_dispatch.py` を discipline パック単体の実行系として置いた。状態フォルダは goalie からは `targets.json` の `discipline.state_dir`、フックからは `--state` で明示する。ack は `hookpack ack` の代わりに `hook_dispatch.py ack` で打つ。G0 と ack の記録は Phase 1 に含めた（quiet では止めない）。指名マシンは `job run --machine` で依頼に持たせる。
> 前提資料: [hookpack の設計](./2026-12-01-hooks-customizer-design.md)、[ナレッジ系スキル再編の設計](./2026-12-01-knowledge-skills-reorg-design.md)、[パーソナルエージェント](../guides/personal-agent/README.md)、[Copilot / Kiro 使い分け設計](./2026-12-09-engine-allocation-design.md)、[codd-agent の設計](../designs/codd-agent-design.md)、[goalie README「ツールを止める（フック）」](../../tools/goalie/README.md#ツールを止めるフック)

## TL;DR

- パーソナルエージェントのフォルダセッションは「作業前にナレッジを検索し、作業後に記録または『記録なし』を報告する」「定型業務は合うステートマシンを statemachine-use の実行モードで回す」と決めている。しかし、どちらも**指示文とモデルの判断任せ**で、実際に行われたかを確かめる仕組みが無い（README 自身が「選択・実行されるかは未検証」と書いている）。
- codd-agent の作り方を借りる。codd は (a) `agentSpawn` で `codd.py show` を読ませて、守る決まりと使うスキルを毎回注入し、(b) 進行をスクリプト（`verify-plan` / `verify-apply`、計画のハッシュ）で確かめ、条件を満たさない変更を**スクリプトが止める**。本書はこの 2 つを、Copilot / Kiro のフックでナレッジ系スキルとステートマシンに当てはめる。
- 仕組みは 3 層からなる。**① 開始時注入**（必要な作法と、このフォルダで使えるスキル・マシンを短く渡す）、**② preToolUse ゲート**（検索前の書き込み、順序を飛ばしたステート遷移、条件を満たさない完了報告を止める）、**③ 終了時検証**（`goalie job finish` の直前と、ターンの終わりに、記録台帳と報告を突き合わせる）。
- 実装は hookpack の **ガード型パック**（hookpack の未決事項 8 への回答）として置く。安全のための止め役は goalie の `preToolUse` が引き続き担い、本パックは作法を守らせるだけに絞る。判定に失敗したら止めずに通す（fail-open）。goalie は止める（fail-closed）ので、両者の失敗時の振る舞いは逆になる。
- 会社の制約（使えるのは Copilot app と Kiro CLI だけ、すべてローカルで実行、通信はプロキシ経由）を守るため、フックは標準ライブラリだけで動き、ネットワークに出ない。LLM も呼ばない。

## 1. 背景

### 1.1 要望

「Copilot / Kiro のフックを使って、ナレッジ系スキルとステートマシンを確実に使わせたい。codd-agent のやり方（`agentSpawn` で状態を注入し、過程をスクリプトで検証して止める）を参考にしたい」との要望を受けた。本書はその設計であり、加えてフックが使える他の箇所を §9 で提案する。

### 1.2 いま決まっている作法（パーソナルエージェント README）

| 作法 | 決めてある内容 | 現在の担保 |
|---|---|---|
| 作業前の検索 | persona-use / ltm-use / wiki-use で、嗜好・手順・ドメイン知識を検索して作業に反映する | 指示文のみ |
| 作業後の記録 | 重複を検索し、未記録の学びを 1 件につき 1 スキルへ記録する | 指示文のみ。common.instructions.md「ターン終了時の手順」も指示 |
| 報告 | 検索・記録に使ったスキルと要点を `finish` / `done` で報告する。記録しなかったら「記録なし」と書く | 指示文のみ |
| 未導入時 | 未導入・未設定のスキルは初期化せず、そのまま作業を続ける | 指示文のみ |
| 定型業務 | 登録済みの `.statemachine/*/workflow.yaml` と `routines.sources` から合うマシンを選び、statemachine-use の実行モードで回す。マシン名・入力・結果を報告する | 指示文のみ。ステートの順序は `next_state.py` が決めるが、呼んだかどうかは確かめない |
| 合うマシンが無いとき | 作業を終えてから、作成候補（手順・入力・完了条件・例外）を報告する | 指示文のみ |

### 1.3 codd-agent から借りるもの

| codd の仕組み | 何を解決しているか | 本書での対応 |
|---|---|---|
| `agentSpawn` で `codd.py show` を読ませる（Kiro）。エージェントの指示は約 6KB に収める | 毎回、参照先・守る決まり・使うスキルを確実に文脈へ入れる。指示を短く保つ | ① 開始時注入（§4） |
| `verify-plan` が通った計画のハッシュを `.codd/passed-plan` に控え、`batch` / `verify-apply` は控えが無ければ変える前に止める | 「変えてよいのは検査を通った計画だけ」をモデルの自制ではなくスクリプトで強制する | ② preToolUse ゲート（§5） |
| `record` を 1 つのコマンドにまとめる（前は `report` と `record` に分かれていて、モデルが `record` を飛ばすと計画が閉じなかった） | 飛ばされやすい手順を、観測できる 1 つのコマンドに寄せる | 報告の作法を `job finish` 1 回に寄せ、そこで検証する（§6） |
| 人の判断が要らない指摘は「訊かずに戻す」。ただし訊かずにやり直せるのは 2 回まで | 自動のやり直しで回り続けない | 止める回数の上限と、上限後の扱い（§5.4） |

codd はステートマシンと検査を自分の中に持つ専用エージェントである。本書はそうした専用エージェントを作らない。既存のフォルダセッション（Copilot app の自動実行、goalie が起動する Kiro）の**外側からフックで同じ効果を得る**点が違う。

### 1.4 既存のフックとの関係

| 既存 | 性質 | 本書との関係 |
|---|---|---|
| goalie の `preToolUse`（`goalie.py hook`） | 安全のためのガード。作業範囲・コマンド・Web・git push 先を止める。判定に失敗したら止める | **残す**。本パックとは別のフック項目として並べる。セキュリティ判定は goalie だけが持つ |
| hookpack（設計） | トリガー型フックの共通基盤（イベントの正規化、印付きインストーラ、プロファイル、quiet モード） | **土台にする**。本パックは hookpack の「ガード型パック」第 1 号とし、配置・アダプタ・doctor は hookpack のものを使う |
| obsidian-use / moltbook-use のフック | ターンの終わりに OBSIDIAN NOTE / MOLTBOOK RETRO を発動させるトリガー型 | 記録の発動はそちらと common.instructions.md に任せる。本パックは「記録したか、記録なしと報告したか」を**検証するだけ**で、発動指示を重ねて出さない（§6.3） |
| agent-loop のターン完了フック | セッションローカルに注入する完了検知 | 干渉しない |

## 2. 位置づけと範囲

### 2.1 位置づけ

本パックは、**決めてある作法が実際に行われたことを、観測できる事実で確かめ、行われていなければ止める**仕組みである。作法の中身（何を検索するか、何を記録する価値があるか、どのマシンが合うか）はモデルとスキルの判断に任せ、本パックは判断しない。

- 確かめるのは「検索のコマンドを打ったか」「ステートの遷移を順に `next_state.py` で確定させたか」「報告に必要な行があるか」のような、**コマンド列と報告の形**だけ。
- 確かめられない作法（検索結果を作業に反映したか、ステートの作業だけを行ったか）は、指示文と人のレビューに残す。確かめられるふりはしない（§10）。

### 2.2 範囲外

- セキュリティの判定（作業範囲・コマンド許可・送信先）。goalie の `preToolUse` が正であり、本パックは複製しない。
- 記録の発動指示（OBSIDIAN NOTE 等）。hookpack のトリガー型パックと common.instructions.md が担う。
- ステートマシンの作成・改善の手順そのもの。statemachine-use の作成モードと goalie の登録承認フローが担う。
- フックからの LLM 呼び出し、ネットワーク通信（§8）。
- Claude Code / Codex / Cursor への対応。会社で使えるのは Copilot app と Kiro CLI だけなので、本パックのアダプタはこの 2 つに絞る（hookpack 自体の Claude 対応は妨げない）。

## 3. 全体構成

```mermaid
sequenceDiagram
    participant G as goalie（job dispatched）
    participant S as 状態フォルダ（hookpack）
    participant A as エージェント（Copilot app / Kiro CLI）
    participant H as discipline パック（hook_dispatch.py）
    participant K as スキルのコマンド（knowledge_store.py・next_state.py）

    G->>S: 宛先フォルダの job 印（job ID・要るマシン・ハブ）
    A->>H: ① sessionStart / agentSpawn
    H->>S: job 印・スキル設定・マシン一覧を読む
    H-->>A: 作法と使えるスキル・マシン（2KB 以内）
    A->>H: ② preToolUse（書き込み・next_state.py・job finish）
    H->>S: 台帳を読む
    alt 条件を満たさない
        H-->>A: deny＋足りないもの 1〜3 行
    else 満たす
        H-->>A: 何も出さない（通す）
    end
    A->>K: スキルのコマンドを実行
    A->>H: postToolUse
    H->>S: 台帳に 1 行（検索・記録・遷移・ack）
    A->>H: ③ preToolUse（goalie job finish）／agentStop
    H->>S: 台帳と報告ファイルを突き合わせ
    H-->>A: 足りなければ deny（finish）／block（agentStop）
```

- **台帳**：セッションごとに 1 ファイル。フックだけが書き、作業フォルダの外（hookpack の状態フォルダ）に置く。モデルがツールで台帳を書き換えようとしたら、ゲートが止める（§5.2 の G0）。
- **job 印**：goalie が `job dispatched` を記録するときに、宛先フォルダのパスのハッシュをキーにして状態フォルダへ置く小さな JSON（job ID、ハブ、依頼が指名したマシン、ナレッジの作法を課すか）。置き場所は `marks/<キー>/<job_id>.json` で、別のハブから同じフォルダへ振っても前の印を上書きしない。フックはカレントフォルダから job 印を引き、どの仕事のセッションかを決定的に知る。同じフォルダに印が複数あれば、finish / ack の `--id`、そのセッションの台帳が結び付いている job、ほかのセッションがまだ結び付いていないいちばん古い job の順に選ぶ（sessionStart で結び付けておく）。作業フォルダには何も書かない。
- 3 層のどれも、判定に使うのは台帳・job 印・設定ファイル・報告ファイルの**ローカルの読み取りだけ**である。

## 4. ① 開始時注入

### 4.1 イベント

| クライアント | イベント | 出し方 | 確認状況 |
|---|---|---|---|
| Copilot app | `sessionStart` | `additionalContext` | Copilot CLI では moltbook / obsidian フックの実績あり。app で効くかは未確認（§11） |
| Copilot app（予備） | `userPromptTransformed` の初回 | 本文末尾に足す | hookpack の対応表どおり。sessionStart が効かない場合だけ使う |
| Kiro CLI | `agentSpawn` | 標準出力 | codd・moltbook で実績あり |

### 4.2 注入する内容

codd の `show` と同じく、**そのセッションに効く分だけ**を渡す。上限は 2KB とする（Kiro のクレジット節約と、Copilot の毎ターン入力の抑制のため。codd がエージェント指示を約 6KB に収めているのより小さくする）。

```text
[作業の作法] job tm-12345（宛先 docs）
- 書き込む前に、ナレッジを検索する: ltm-use（folder）、wiki-use（obsidian）。persona-use は未設定なので省く
- このフォルダのマシン: monthly-report（月次報告をまとめる）、invoice-check（請求書を突き合わせる）
  依頼の指名: monthly-report → statemachine-use の実行モードで回す
- 使わない・記録しないときは、理由を 1 行で残す: hookpack ack <種類> --reason "…"
- 完了は goalie job finish 1 回。報告に「ナレッジ:」「マシン:」の行を入れる
```

| 項目 | 出所 | 決め方 |
|---|---|---|
| job ID・宛先 | job 印 | 無ければ「job 外のセッション」とし、ナレッジの行だけを出す |
| 使えるナレッジ系スキル | `skill-registry.json` の `skill_configs` とスキル置き場 | 導入済みで backend が解決できるものだけを並べる。どれも無ければナレッジの行を出さない（README の「未導入・未設定なら初期化せず続ける」に揃える） |
| このフォルダのマシン | カレントフォルダの `.statemachine/*/workflow.yaml`（深さ 1）、ワークスペースの `policy.json` の `routines.sources`、ハブのルーティング索引（`routing-index.json`）のうちこのフォルダに当たる分 | 題と 1 行説明だけ。最大 5 件。定義の本文は渡さない（codd が `workflow.yaml` を読ませないのと同じ理由） |
| 依頼の指名 | job 印の `machine` | goalie の振り分けが `qualified_name` を決めた場合だけ入る |
| 前回の残り | 同じ job ID の前の台帳 | 前のセッションが finish せずに終わっていれば、どこまで進んだか（最後に確定したステート）を 1 行で出す |

- 説明文や手順の解説は注入しない。手順の正本は statemachine-use の SKILL.md と README にあり、注入するのは「このセッションで要ること」と「使えるもの」だけにする。
- ナレッジの**中身**（recall の結果）は注入しない。検索はモデルにスキルで行わせ、その事実をゲートが確かめる。中身を注入すると、検索したことにならないうえ、入力が増える。recall のヒントは hookpack の ltm パック（Phase 2）の役目として分ける。

## 5. ② preToolUse ゲート

### 5.1 イベントと止め方

| クライアント | イベント | 止め方 | 確認状況 |
|---|---|---|---|
| Copilot app | `preToolUse` | `{"permissionDecision": "deny", "permissionDecisionReason": "…"}` | goalie で実績あり。app でフックが読まれることを README の手順で確かめられる |
| Kiro CLI | `preToolUse` | 終了コード 2 と標準エラーの理由 | 公開仕様の記述による。実機では未確認（§11） |

goalie の `preToolUse` と本パックは別の項目として並べる。どちらかが止めればツールは止まる前提で設計するが、Copilot app で複数の `preToolUse` がどう合成されるかは確認項目とする（§11）。合成に問題があれば、goalie の `hook` から本パックの判定を同じプロセスで呼ぶ形に寄せる（その場合も、判定に失敗したときの扱いは goalie 側を fail-closed、本パック側を fail-open のまま分ける）。

### 5.2 ゲートの規則

| ID | 止めるもの | 通す条件（台帳にあれば通す） | 課す範囲 |
|---|---|---|---|
| G0 | 台帳・job 印・本パックの設定への、ツールによる書き込み（シェルは `~`・環境変数・相対パス・`cd` 先・`*`・`python -c` などのインラインも展開して見る。シェルからは読むだけでも止める） | なし（常に止める） | 常に |
| K1 | 最初の**書き込み系ツール**（ファイルの作成・編集、書き込みを伴うコマンド、外部へ書くスキル） | 使えるナレッジ系スキルのどれかで検索した（`search` / `recall` / `query` / persona の `load` に当たるコマンドを postToolUse で観測した）、または `ack knowledge-skip` がある | job 内のセッションで、使えるナレッジ系スキルが 1 つ以上ある |
| S1 | `next_state.py --state X` の遷移確定 | 同じマシンで `--initial-state` を確定済みで、X が台帳の「いまのステート」と一致する | マシンを回し始めたセッション |
| S2 | 依頼が指名したマシンがあるのに、そのマシンを回さずに書き込む | 指名マシンで `--initial-state` を確定済み、または `ack sm-skip` がある | job 印に `machine` がある |
| S3 | `--inputs` が `missing` を返した（終了コード 4）あとの `--initial-state` | 同じ `--inputs` を再実行して `missing` が空になった | マシンを回し始めたセッション |
| F1 | `goalie job finish` / `job done`（§6 で詳しく述べる） | §6.1 の検証を通る | job 内のセッション |

- **書き込み系ツールの判定**は、hookpack のアダプタが持つツール名の対応表（Copilot の編集・作成・シェル、Kiro の `fs_write` / `execute_bash` 等）と、`rules.json` に外出しした語のリストで決める。シェルは読み取りと分かるもの（`git status` / `ls` / `cat` 相当、スキルの検索コマンド自体）を通し、それ以外を書き込み系とみなす。判定は粗くてよい。迷ったら書き込み系とみなし、K1 は一度満たせば以後かからない。
- **検索の観測**は、postToolUse に届いたコマンド文字列を、スキルごとに `rules.json` に登録した正規表現と照合して行う（例：`knowledge_store.py .* search`、`recall_memory.py`、`wiki_query.py search`、`vault.py search`）。スキルのコマンド名が変わったら、規則を直せば追随できる。
- **ステートの追跡**は `next_state.py` の呼び出しと、その結果（postToolUse で受ける出力の `state_id` / `next_state` / `TERMINAL`）から台帳に組み立てる。`next_state.py` 自体は状態を持たない（呼ばれるたびに定義から答える）ので、「いまどこにいるか」を知っているのは台帳だけである。`agent-herd harness statemachine` で回した場合は、ハーネスが順序を守るので S1 の対象外とし、ハーネスの終了コードと出力の `TERMINAL` だけを台帳に残す。

### 5.3 ack（理由を残して通る）

作法には正当な例外がある（創造的な仕事や一回限りの仕事ではマシンを使わない、検索するまでもない小さな修正、など）。例外を許すために止める仕組みを弱めるのではなく、**理由を 1 行残せば通る**形にする。

```text
hookpack ack knowledge-skip --reason "誤字の修正だけで、引くべき知見が無い"
hookpack ack sm-skip --reason "指名の monthly-report は様式変更前の版で、今回の様式に合わない"
hookpack ack record-none --reason "既存の ltm に同じ手順がある（mem-20261201-004）"
```

- ack はモデルが打つシェルコマンドで、ゲートは preToolUse で中身（種類と理由）を台帳に写し、コマンド自体は何もしないで終わる。理由が空、または 10 字未満なら止める。
- ack の内容は finish のときに報告へ自動で添える（§6.2）。理由は Teams の返信で人の目に触れる。codd が「人の判断が要らない理由なら訊かずに戻る」としているのと同じく、ここでも人には訊かない。そのかわり理由を見える場所に残す。

### 5.4 回り続けないための上限

- 同じ規則での deny は、1 セッションで 3 回までとする（codd の「訊かずにやり直せるのは 2 回」より 1 回多い。初回は作法を知らないまま当たることが多いため）。
- 上限を超えたら、その規則は**止めずに通し**、台帳に `escalated` を残す。finish の報告には「作法違反：K1（検索せずに書き込み）」のような 1 行が入る。無人の自動実行が deny を繰り返してクレジットと時間を使い切るより、結果に違反を明記して人に返すほうが損が小さい。
- deny の理由は 1〜3 行とし、「何が足りないか」と「通る方法（打つコマンド、または ack）」だけを書く。説明文は書かない。

## 6. ③ 終了時検証

### 6.1 主な検証点：`job finish` の直前（preToolUse）

ターンの終わり（`agentStop`）での block は Copilot app で効くかが未確認で（hookpack の未決事項 4）、Kiro v2 の `stop` は止められない。一方、`preToolUse` は goalie によって Copilot app で効くことを確かめられる。そこで終了時検証の主な検証点は、**完了報告のコマンド `goalie job finish` / `job done` の preToolUse** に置く。これは codd が報告を `record` 1 つに寄せたのと同じ考え方で、「終わった」と言うには必ずこのコマンドを通るので、ここで検証すれば取りこぼさない。

| ID | 確かめること | 証拠 |
|---|---|---|
| E1 | ナレッジを検索した、または `ack knowledge-skip` がある | 台帳 |
| E2 | 報告に `ナレッジ:` の行があり、「記録なし」以外の記録を主張するなら、そのスキルの記録コマンド（`put` / `save` / `ingest` / persona の `update --log`）を台帳で観測した | `--report-file` の中身と台帳 |
| E3 | 指名マシンがある場合、台帳でそのマシンが `TERMINAL` に達した、または `ack sm-skip` がある。途中でやめたなら `--status failed` で、最後のステートが報告にある | 台帳と報告 |
| E4 | 報告に `マシン:` の行があれば、書かれたマシン名が台帳で回したマシンと一致する | 報告と台帳 |
| E5 | マシンを使わずに作業し、このフォルダにマシンが 1 つも無い場合は、報告に「作成候補」の節があるか、`ack sm-none` がある | 報告と台帳 |

- E2 と E4 は、「自己申告ではなく証拠で判定する」（使い分け設計の TAKT から取り込む型）を報告に当てはめたものである。記録を主張したのに記録のコマンドが台帳に無ければ止める。
- E5 は README の「合うマシンが無い繰り返し仕事は作成候補を報告する」を形だけ確かめる。繰り返しかどうかは判断しない（その判断は Discovery の `routine` 提案が担う。§9.6）。
- 報告ファイルの行は、決まった見出し（`ナレッジ:` / `マシン:`）だけを見る。書式は README の報告の作法に揃え、本パックは独自の書式を足さない。

### 6.2 finish を通すときの添え書き

finish を通すとき、ゲートは報告ファイルに何も書かない（報告はモデルの成果物であり、フックが書き換えない）。かわりに台帳の要約（検索・記録・回したマシンと最後のステート・ack の理由・escalated）を **goalie 側が読む**形にする。

- goalie の `job finish` は、job 印と同じキーで台帳の要約を探し、見つかれば結果（`results/<job_id>.md`）の末尾に「作業の記録」として写す。Teams の返信にも同じ節が載る。
- 台帳が見つからない場合（フックが読まれていない環境）は、結果に「作法の確認：フック未稼働」とだけ書き、finish は失敗させない。フックが動いていないことを人が気づけるようにするのが目的で、フックの有無で業務を止めない。
- この goalie 側の変更は小さい（台帳の読み取りと写しだけ）。判定は goalie に持たせず、本パックの finish ゲートだけが判定する。判定を二重に持たない。

### 6.3 予備の検証点：ターンの終わり

job 外のセッション（人が開いた対話）や、finish を打たずに終わりかけたセッションのために、ターンの終わりでも軽く確かめる。

| クライアント | イベント | 振る舞い |
|---|---|---|
| Copilot app | `agentStop` | job 内で、書き込みがあったのに finish も ack も無い場合だけ `decision: block` を返し、「finish で報告して終える」1 行を渡す。block は 1 セッションで 1 回まで。`stop_hook_active` 相当の再入防止を入れる（hookpack の安全原則 4） |
| Kiro CLI | `stop` | 止められないので台帳に記録するだけにする。Kiro は goalie から判断工程として起動され、結果の検証と Copilot への引き継ぎは goalie の既存経路（結果検証失敗時の再キュー）が担う |

- ナレッジの**記録を促す**指示は、ここでは出さない。記録の発動は common.instructions.md のターン終了手順と hookpack のトリガー型パック（OBSIDIAN NOTE 等）の役目で、同じターンに 2 つの block が重なるのを避ける。本パックが block するのは「finish していない」ときだけである。

## 7. 置き場所と導入

### 7.1 hookpack のガード型パックとして

```
tools/hookpack/
  packs/
    discipline.pack.json      # ガード型。イベント×規則（K1/S1-S3/F1/E1-E5）、上限、課す範囲
    discipline.rules.json     # 書き込み系の判定語、スキルごとの検索・記録コマンドの正規表現
  runtime/
    hook_dispatch.py          # 既存設計の実行系に、ガード型の判定（deny を返す）を足す
```

- パック名 `discipline` は仮の名前。hookpack のツール名と同じく、§11 で決める。
- hookpack の設計ではガード型を範囲外とし、未決事項 8 で「同じ定義形式で扱うか」を残していた。本書は「**扱う。ただし判定に失敗したら通す（fail-open）ものに限る**」と答える。fail-closed のガード（セキュリティ）は goalie に置いたままにし、hookpack には入れない。セキュリティのガードを汎用基盤のプロファイルで無効にできてしまう形を避けるためである。
- プロファイルの `packs.discipline.mode` は、hookpack の active / quiet に揃える。quiet では deny / block を出さず、台帳と finish の添え書きだけを行う。導入直後は quiet で 1 週間動かし、どれくらい deny が出るかを台帳で見てから active にする。

### 7.2 クライアント別の置き先

| クライアント | 置き先 | 備考 |
|---|---|---|
| Copilot app | hookpack の Copilot アダプタ（プラグイン：hooks.json＋plugin.json＋手元マーケットプレイス） | goalie のプラグインと同じ導入経路。プラグインはすべてのプロジェクトで動くが、job 印が無く、使えるスキルもマシンも無いフォルダでは何も出さない |
| Kiro CLI | goalie の実行先切替が起動する Kiro エージェントの設定（`.kiro/agents/<名前>.json` の `hooks`） | codd が自分のエージェントに `agentSpawn` を書くのと同じ形。利用者の既定エージェントには入れない（判断工程の専用エージェントにだけ効かせ、普段の対話に作法を課さない） |

- goalie の `.github/hooks/goalie.json` は本パックでは書き換えない。
- job 印の書き出しは、goalie の `job dispatched` に足す（§3）。宛先フォルダには書かず、hookpack の状態フォルダに置く。状態フォルダが無ければ書かない（本パック未導入の環境では何も変わらない）。

## 8. 会社の制約との対応

| 制約 | 本書での扱い |
|---|---|
| 使えるのは Copilot app と Kiro CLI だけ | アダプタはこの 2 つに絞る。フックの実行系は Python の標準ライブラリだけで、追加のエージェント・常駐サービス・MCP サーバーを使わない。TAKT や Hermes のような外部ハーネスは使わない（使い分け設計の結論を継承） |
| ローカル実行 | 台帳・job 印・設定はすべてローカルの状態フォルダに置く。判定はローカルファイルの読み取りだけで行う。ナレッジの検索・記録はスキルのコマンド（folder / obsidian バックエンド、いずれもローカル）が担い、フックは中身に触れない |
| プロキシ | フックはネットワークに一切出ない（hookpack の安全原則 1 より厳しく、裏プロセスでの送信も持たない）。プロキシ設定の影響を受けないので、プロキシ越しの失敗でフックが遅れる・止まることが起きない |
| 処理時間 | hookpack の予算（300 ミリ秒、プロセス起動を含む）に従う。マシン一覧の走査は深さ 1 と件数上限で抑え、ルーティング索引は読むだけにする（生成は goalie の `route-sync` が行う） |
| Kiro のクレジット | 注入は 2KB 以内、deny の理由は 3 行以内。マシン定義の本文やナレッジの中身は注入しない |

## 9. 他にフックが使える箇所（提案）

ここでは、同じ台帳・同じ導入経路に載せられ、会社の制約の中で使える候補を挙げる。いずれも採否は未決で、§12 の段階導入では Phase 3 以降に置く。

| # | 箇所 | イベント | やること | 効果 | 優先 |
|---|---|---|---|---|---|
| 9.1 | 外部へ書くスキルの試運転ガード | preToolUse | `routines.write_skills` に挙げたスキル（teams-use 等）の書き込みコマンドを、ステートマシンの試運転中（作成モードの試運転を台帳で検知）に止める | README の「これらのスキルは試運転では動かない」を、指示文ではなくゲートで担保する | 高 |
| 9.2 | セッションの生存信号 | postToolUse | job 内のツール使用ごとに、job 印の `last_activity` を更新する（間引いて 1 分に 1 回） | 使い分け設計の「セッション無応答」と「作業中で長い」を区別でき、待ち時間の表示が正確になる | 高 |
| 9.3 | 完了前のテスト実行の確認 | preToolUse（`git commit` / `git push`） | software-factory や開発の仕事で、`factory.json` の `test` に当たるコマンドを台帳で観測していなければ止める（ack で通れる） | 「テストを通してから出す」を、CI に出す前の段階で守らせる。CI の往復を減らす | 中 |
| 9.4 | リポジトリの出す前の決まり | preToolUse（`git commit`） | 変更したパスに応じて、決まりの充足を形だけ確かめる（例：`tools/agent-app/` を変えたら `package.json` の `version` が変わっている、`changelog/unreleased/` にフラグメントが 1 件ある、`CHANGELOG.md` を直接変えていない） | CLAUDE.md の約束のうち機械で分かる分を、コミットの時点で止める。CI で落ちてからの直しを減らす | 中 |
| 9.5 | エラーの署名から過去の対処を引く | postToolUseFailure（Copilot）／ postToolUse の失敗（Kiro） | 失敗の 1 行目の署名を台帳に残し、ltm の索引（ローカルの派生索引）に同じ署名があれば題を 1 行だけ足す | hookpack の hint（moltbook の方式）を ltm に当てる。K1 の「検索した」を待たずに、失敗の時点で過去の対処に気づける | 中（hookpack の ltm パックと一緒に） |
| 9.6 | 繰り返し作業を Discovery のシグナルにする | sessionEnd（Copilot）／ 次の agentSpawn（Kiro） | job 外・マシン外で行われた作業のコマンド列を、正規化した署名（コマンド名と引数の形だけ。中身は残さない）にして `.goalie/discovery/` の入力に足す | 同じ形の作業が何度も手作業で行われていることを、Discovery が `routine` 提案の根拠にできる。README の「合うマシンが無い繰り返し仕事」を人の報告待ちにしない | 中 |
| 9.7 | Kiro の使用量の概算 | agentSpawn / stop | Kiro の判断工程ごとにツール回数と経過時間を台帳に残し、goalie の予算台帳へ写す | 非対話の `/usage` が未検証の間、日次予算の判定に使える下限の目安になる（実際のトークン量の代わりにはならない） | 低 |
| 9.8 | プロキシ設定の欠けを開始時に知らせる | sessionStart / agentSpawn | `HTTPS_PROXY` 等が未設定で、かつネットワークを使うスキル（GitLab・moltbook 等）が導入済みなら、注入に 1 行足す | プロキシ越しの失敗を、作業の途中ではなく開始時に気づける。フックは環境変数を見るだけで通信しない | 低 |

- 9.1 と 9.3 は fail-open の作法ガードではあるが、止める対象は外部への書き込みや出荷に近い。そのため quiet モードでも deny する例外にするか、goalie の fail-closed 側に寄せるかを §11 で決める。
- 9.4 はこのリポジトリ固有の決まりで、パックとしては `discipline.rules.json` とは別の、リポジトリ同梱パック（hookpack §5.1 の「スキル同梱」と同じ置き方で `.github/hooks/` 配下）にする。

## 10. できないこと・限界

- **検索結果を作業に反映したかは確かめない。** 確かめるのは検索コマンドを打った事実だけで、空振りの検索でも K1 は通る。反映の質は、報告の `ナレッジ:` 行を人が読んで判断する。
- **ステートの作業がそのステートの範囲に収まったかは確かめない。** S1 は遷移を確定させた順序を確かめるだけで、ステート間の作業の混ざり（statemachine-use の禁止行動の一部）は見えない。順序を外から確かめる以上のことが要るなら、`agent-herd harness statemachine` に任せる。
- **フックが読まれていない環境では何も起きない。** その場合は finish の添え書き（§6.2）で「フック未稼働」と分かる。それ以上の補償はしない。
- **ack は迂回路でもある。** 理由は残るが、理由の妥当性は判定しない。ack の頻度を doctor で表示し、偏りは人が見る。

## 11. 未決事項

1. **パック名**：`discipline` は仮の名前。hookpack のツール名の決定（hookpack 未決事項 1）と合わせて決める。
2. **Copilot app で `sessionStart` の `additionalContext` が効くか**：効かなければ予備（`userPromptTransformed` の初回）に寄せる。実機確認が要る。
3. **Copilot app で複数の `preToolUse` がどう合成されるか**：goalie と本パックの両方が並んだとき、片方の deny で止まるか、順序はどうなるか。問題があれば goalie の `hook` から本パックの判定を呼ぶ形に寄せる（§5.1）。
4. **Kiro CLI の `preToolUse` で、終了コード 2 による停止と標準エラーの伝達が実機で効くか**。
5. **セッションの識別子**：Copilot app と Kiro CLI のフック入力に、セッションを一意に表す値が来るか。来なければ「カレントフォルダ＋job ID＋起動時刻」で代わりに作る。
6. **job 印の書き出しと消去の時期**：`job dispatched` で書き、`finish` / `done` で消す。セッション無応答で残った印の掃除（7 日）を doctor に入れるか。
7. **9.1 / 9.3 を fail-closed 側に寄せるか**（§9 の注記）。
8. **quiet から active へ移る基準**：1 週間の台帳で deny の件数と ack の内訳を見て人が決める、で足りるか。

## 12. 段階導入

| Phase | 内容 |
|---|---|
| Phase 1 | Copilot app のみ。① 開始時注入と ③ の finish ゲート（E1〜E5）を quiet で入れ、goalie の finish に台帳の写し（§6.2）を足す。job 印を goalie の `job dispatched` に足す。§11 の 2・3・5 を実機で確かめる |
| Phase 2 | ② ゲート（K1・S1〜S3）を active にする。ack と上限（§5.3・§5.4）を入れる。Kiro CLI の判断工程エージェントに `agentSpawn` と `preToolUse` を足す（§11 の 4 を確かめてから） |
| Phase 3 | §9 の提案のうち採ったもの（まず 9.1 と 9.2）。agentStop の予備検証（§6.3） |

## 13. テスト計画

hookpack のテスト計画（§15）と goalie の `test_goalie_d2.py` の流儀に合わせる。実機を要しない部分は、フックの入力 JSON を標準入力で与えて出力と台帳を確かめる。

| 対象 | テスト |
|---|---|
| 注入 | 使えるスキルが 0 件・一部・全部、マシンが 0 件・6 件以上、job 印の有無のそれぞれで、出す行が決まりどおりで 2KB を超えないこと。何も要らないフォルダでは 1 文字も出さないこと |
| K1 | 検索前の書き込みを止め、検索コマンドの観測後と `ack knowledge-skip` の後は通すこと。読み取りのシェルとスキルの検索コマンド自体は止めないこと。使えるスキルが無ければ課さないこと |
| S1〜S3 | `--initial-state` 前の遷移、台帳と違う `--state`、`missing` が残ったままの開始を止めること。`TERMINAL` 後は台帳を閉じること。`agent-herd harness` の経路は S1 の対象外になること |
| F1（E1〜E5） | 各条件の欠けで finish を止め、理由に足りない項目と通る方法が出ること。記録を主張したのに記録コマンドが台帳に無い場合を止めること |
| 上限 | 同じ規則の 4 回目は通し、台帳に `escalated` が残り、finish の添え書きに違反の 1 行が出ること |
| G0 | ツールによる台帳・job 印・設定への書き込みを、mode にかかわらず止めること |
| 失敗時 | 台帳の破損、job 印の破損、設定の欠落、予算の超過のどれでも、出力なし・終了コード 0 で通すこと（fail-open）。goalie のフックの判定には影響しないこと |
| goalie 側 | 台帳があれば結果に「作業の記録」を写し、無ければ「フック未稼働」とだけ書いて finish を成功させること |

## 参考資料

- [codd-agent の設計](../designs/codd-agent-design.md)：§2.3（`codd.py step`）、§5.7（`agentSpawn` で `codd.py show`）、§5.8（報告を `record` 1 つに寄せた理由）、§2.1（訊かずにやり直せる回数）
- `tools/codd-agent/init.py` の `write_agents`：Kiro エージェントへの `agentSpawn` の書き方の実物
- [hookpack の設計](./2026-12-01-hooks-customizer-design.md)：イベントの正規化表（§4.2）、安全原則（§8）、インストーラ（§9.2）、未決事項 4・8
- [goalie README「ツールを止める（フック）」](../../tools/goalie/README.md#ツールを止めるフック)と `tools/goalie/goalie.py` の `cmd_hook`：Copilot の `preToolUse` の実物（deny の形、fail-closed、`hook.jsonl`）
- [パーソナルエージェント](../guides/personal-agent/README.md)「ナレッジと開発自動化」「定型業務とステートマシン」：本書が確かめる作法の正本
- [ナレッジ系スキル再編の設計](./2026-12-01-knowledge-skills-reorg-design.md)：バックエンド契約（検索・記録コマンドの正規表現の元）
- [Copilot / Kiro 使い分け設計](./2026-12-09-engine-allocation-design.md)：会社の制約、Kiro の役割、「遷移条件は自己申告でなく証拠で」
- `.github/skills/statemachine-use/SKILL.md`「実行モード」：`next_state.py` の呼び順と終了コード
- [moltbook retro の設計](../designs/moltbook-retro-design.md)：Kiro v2 の `stop` が止められないこと、`agentSpawn` の標準出力が文脈に入ること
