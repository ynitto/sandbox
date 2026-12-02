# goalie の仕事中心モデルへの再設計

> 作成 2026-12-02 ／ 状態：設計案（実装は本書の範囲外）

## TL;DR

- ワークスペースに定款 `charter.md` を1つ置く。役割、進め方、完了の標準、エスカレーションを定め、変更は人の承認を経て脚本が適用する。
- 依頼や定期実行は仕事として登録し、`w1` のような ID で起床・提案・承認・記録を追う。ゴールは仕事を束ねる任意のラベルとする。
- Copilot の自動実行、Dagu の巡回、runner の受け箱、policy はワークスペースで共有する。ハブでは `【名前】` でワークスペースに届け、本文の仕事 ID で返信先を指定する。
- 仕事の ask は policy に従って推奨への自動追従や前例の再利用ができる。定款の変更には人の承認を必須とする。

## 1. 背景

当初案は「goal.md の1行生成」と「複数ゴール運用」だった。利用者から、仕事ごとに書き換えるゴールは実質的に作業指示で、共通化したゴールは静的な準備と変わらず、ゴール設定という概念自体を見直すべきではないかとの指摘があった。現行の実装を確認し、人が書く `goal.md` を中心単位に置く設計は誤りと判断した。本書は常設の定款と動的な仕事を軸に組み替えた改訂版で、旧 §6 の委任は仕事の ask とワークスペース共通の前例に付け替えて引き継ぐ。

| 領域 | 現行の挙動と根拠 |
|---|---|
| 初期化 | `cmd_init` → `init_goal` が `inbox/`、`outbox/`、`notes/`、`.goalie/` を作り、既存ファイルがなければ案内文入りの `goal.md` と既定 policy を置き、初期状態を保存する。CLI に `--goal` はなく、最後に手で目標を書くよう案内する。名前は空白と `【】` を除く40文字以内で、既定はフォルダ名、正本は state の `name`。 [goalie.py](../../tools/goalie/goalie.py#L264) |
| 定義と状態 | `build_prompt` は定義本文を「## 目標（goal.md）」に載せ、欠落時はその旨を表示して続行する。正本は `.goalie/state-events.jsonl`、直下の `state.json` は実体化キャッシュ。再生できる状態がなければキャッシュを読む。保存時はイベントを先に記録し、キャッシュを書き出す。差分は前回キャッシュを基準にし、200 update を区切りに snapshot を追記する。 [goalie.py](../../tools/goalie/goalie.py#L154) [build_prompt](../../tools/goalie/goalie.py#L529) [state_store.py](../../tools/goalie/state_store.py#L105) |
| 起床 | `cmd_tick` はロック内で `_tick` を実行する。自ゴールの依頼が pending/running にあれば待ち、古い inflight は inbox に戻す。初回、出来事、期限の順で理由を列挙し、通常理由がないときに proactive を検討する。done は起こさず、review は出来事でのみ起こす。日別上限を確認し、出来事を inflight に移して prompt と状態を保存する。proactive は上限・静穏時間・最終起床／受信時刻に依存し、設定に応じて Discovery 評価を準備する。 [goalie.py](../../tools/goalie/goalie.py#L449) [tick](../../tools/goalie/goalie.py#L602) |
| 提案と返事 | `act` は outbox の note / act / ask / wait / done / discovery / routine を処理し、承認済みコマンドはゴールフォルダを cwd として実行する。ask は推奨と理由1行が必須で、質問レコードに種別はない。done は検査コマンドがあれば実行し、なければ review にして確認を頼む。静穏時間中はコメントを `held` に置く。listen は毎分 get → event → commit。event はコメント先頭の `【名前】` から親直下の `state.json` を走査し、最初の一致に承認・質問回答・通常の出来事を届ける。 [handle](../../tools/goalie/goalie.py#L767) [act](../../tools/goalie/goalie.py#L902) [event](../../tools/goalie/goalie.py#L307) [listen DAG](../../tools/goalie/dags/goalie-listen.example.yaml) |
| 実行の配置 | tick DAG はゴールごとに15分間隔で tick → ask → act → compose → comment。ask はゴールフォルダの `.copilot-jobs/` に `--name goalie` で依頼し、act は `.goalie/hub-comment.txt` のパスを出力する。runner はフォルダ単位の受け箱を巡回し、`targets.json` と `--to` は別フォルダへの振り分けに使う。 [tick DAG](../../tools/goalie/dags/goalie-tick.example.yaml) [runner.py](../../tools/goalie/runner.py#L89) |
| フックと Discovery | `preToolUse` は `--dir` または cwd の祖先にある state と policy からゴールを探す。現行の `PROTECTED` に `goal.md` は含まれない。Discovery はゴール基準で `goal_root` と `routine_dir` を解決し、ローカル索引を持つ。新規登録は原則空の別フォルダを使い、定型の完了条件つきの定義と deny 寄りの policy、フックを配置する。 [フック](../../tools/goalie/goalie.py#L1551) [Discovery 設定](../../tools/goalie/discovery.py#L89) [登録](../../tools/goalie/goalie.py#L1302) |

## 2. 位置づけと範囲

goalie は定款・仕事・提案を管理する。runner は Copilot への依頼と結果の受領を担い、ハブ issue は Dagu が接続する外部の対話チャネルであり、issue を goalie の構成要素に含めない原則を維持する。§5.1 の GitLab issue 経由の依頼も、受け渡しは外部連携側が担う。ツール名 `goalie` は維持する。名称変更、実装、対話チャネルや runner の振り先機構の変更は本書の範囲外とする。 [goalie README](../../tools/goalie/README.md#L3)

## 3. 全体構成

```text
GitLab ハブ ── listen ── 【ワークスペース名】
                              │
ワークスペース ──────────────┬─ 定款 / 共通 policy / 共有作業ファイル
                              ├─ 仕事索引 / 日別起床記録
                              ├─ Dagu cycle ×1 → 共有受け箱 ← Copilot 自動実行 ×1
                              ├─ w1 → 状態 / inbox / outbox / notes / journal
                              └─ w2 → 状態 / inbox / outbox / notes / journal
                                  各仕事の報告 → 集約 → compose/comment → ハブ
```

ワークスペースは作業と実行の単位、仕事は依頼と判断の単位とする。ゴールは四半期テーマなど、仕事を束ねたり優先付けしたりする任意のラベルとする。ラベルにフォルダ・状態・起床規則は持たせず、`status` でラベル別に集計する。

## 4. 設計1　定款

ワークスペース直下の `charter.md` を推奨する。既存の `goal.md`、`policy.json` と英語名で揃え、日本語名との混在を避ける。役割、進め方、完了の標準、エスカレーションの判断と連絡先を書く。旧 `goal.md` に含まれる常設の進め方と完了の標準をここに移し、`build_prompt` は従来の目標節を定款節に差し替える。その回に扱う仕事の依頼・条件・出来事は仕事 ID とともに載せる。定款が欠落した場合は構成不備として起床を止める。現行の欠落時は表示を出して続行する。 [init_goal](../../tools/goalie/goalie.py#L280) [build_prompt](../../tools/goalie/goalie.py#L529)

定款には人が承認した版だけを反映する。専用提案に変更差分、理由、変更元の版を添え、ハブに承認依頼を出す。承認者の確認後、脚本がワークスペースのロック内で版を照合し、定款を原子的に置換して承認者と適用結果を記録する。版が変わっていたら再提案を求める。適用予定の版と承認 ID を置換前に記録し、中断後は現在の版を照合して適用または記録を再開する。エージェントの直接書き込みはフックで拒否する。現行の `PROTECTED` に `goal.md` は含まれないため、`charter.md` は新たに保護対象に加える。定款変更を求める ask も委任による自動追従から常に除外する。 [PROTECTED](../../tools/goalie/goalie.py#L1555)

## 5. 設計2　仕事モデル

### 5.1 発生源と登録

| 発生源 | 仕事の登録 |
|---|---|
| ハブコメント | `【名前】` に続く新規依頼から登録し、仕事 ID を返す。 |
| GitLab issue | 外部連携が対象 issue の依頼本文と参照を指定ワークスペースへ渡す。issue の識別子で登録を重複排除し、更新は同じ仕事に届ける。ハブコメントの配送とは別の入口とする。 |
| Discovery | 承認された提案を対象ワークスペースの仕事にする。提案 ID、根拠、登録先仕事 ID を記録する。 |
| routines | 定期実行ごとに仕事を登録する。業務名と予定された実行回を記録し、同じ回の再試行は同じ仕事に結び付ける。現行の業務台帳、実行結果と業務改善の経路を引き継ぐ。 [start_run](../../tools/goalie/routines.py#L420) [result](../../tools/goalie/routines.py#L490) |
| コマンド | `goalie.py work add --dir <ワークスペース> "一行の依頼"` で登録し、仕事 ID を表示する。 |

1行登録はワークスペース内に仕事レコードを作る。依頼の空行・複数行は入力エラーとし、完了条件を渡せる任意の `--done` を設ける。Discovery も同じ登録処理に件名・内容・完了条件・発生源を渡す。旧・設計1の `init --goal`、定義ファイル生成、初回の定義下書き確認は、1行での仕事登録と §5.4 の受け付け確認に置き換える。

Discovery の新規登録は既存ワークスペース内に仕事を作る。登録先は `discovery.target_workspace` で指定でき、未指定なら登録元のワークスペースとする。既存の参照一致による追記は、仕事の依頼本文と由来を対象に引き継ぎ、対象の状態・busy・inflight・outbox を照合して受付可否を決める。業務向けの提案は業務台帳に結び付ける。現行の新規登録が空の別フォルダに置く完了条件は、one-shot なら「1回分の成果物または検証結果を示す」、それ以外は「提案の目的を満たした成果物と、その確認結果を示す」として仕事レコードに移す。 [追記先の判定](../../tools/goalie/goalie.py#L1215) [register_discovery](../../tools/goalie/goalie.py#L1302)

### 5.2 ID と状態

仕事 ID はワークスペース内で一意な ASCII の連番 `w1`、`w2`、…とする。現行の `next_id` の接頭辞方式を延長し、登録時にワークスペースのロック下で採番する。索引は ID、発生源、ラベル、保管先を持ち、状態と入出力は `.goalie/works/<id>/` に置く。採番済み ID は再利用しない。登録は発生源の識別子と対応付け、索引更新の途中で中断した場合は仕事ディレクトリと照合して再開する。

runner のラベルは `goalie-w3` の形式とする。短い ASCII 連番を使い、ラベルが40文字以下になる範囲を採番時に検証するため、名前の ASCII 化や切り詰めによる衝突は構造的に起きない。 [next_id](../../tools/goalie/goalie.py#L255) [new_job_id](../../tools/goalie/runner.py#L70)

### 5.3 ハブの宛先

listen の配送単位はワークスペースとし、コメント先頭の `【名前】` を維持する。現行 `find_goal` は親直下の `state.json` の最初の一致を返し、`take_reply` は選ばれた状態で承認・業務返信・質問回答・通常イベントを処理する。新モデルは `.goalie/workspace.json` の名前を一意に解決し、本文先頭の独立した `w[1-9][0-9]*` トークンで仕事を選んでから、残りをその仕事の `take_reply` に渡す。 [find_goal / addressed](../../tools/goalie/goalie.py#L307) [take_reply](../../tools/goalie/goalie.py#L345) [cmd_event](../../tools/goalie/goalie.py#L390)

- 質問への回答は `【名前】w3 q1 この内容で進める`、承認は `【名前】w3 承認 a3`、追加の出来事は `【名前】w3 対象は今期分です` とする。質問・承認・業務の ID は選択した仕事の状態だけで照合する。
- 仕事 ID のない本文は新規依頼として受け付ける。予約された返信構文で ID が欠ける場合や、未知の仕事・質問・承認 ID、宛先名の重複は配送エラーとする。定款変更の承認は `【名前】charter 承認 a3` の形式とし、ワークスペースの承認記録から照合する。
- エラーは元コメント ID とともに永続化し、ハブへ訂正案内を出す。未知のワークスペース名は他用途のコメントとして扱う。配送と受付はコメント ID で重複排除し、listen の commit 前に結果を保存する。 [listen DAG](../../tools/goalie/dags/goalie-listen.example.yaml)

### 5.4 受け付け確認

旧・設計1の下書き確認に代わり、自動生成された仕事と依頼が曖昧な仕事では、最初の起床で理解した依頼・前提・完了条件を整理する。エージェントは推奨と理由1行を添えた `"tag": "intake"` の ask を一度だけ提示し、回答を待つ。現行 ask の推奨と理由の検証を使い、タグと有効な質問 ID を仕事の状態に記録する。曖昧な仕事は明示回答を待ち、`intake` は初期運用では自動追従対象外とする。 [ask の処理](../../tools/goalie/goalie.py#L821)

明確な人の依頼と、入力・完了条件が定義済みの定期業務は確認を省ける。Discovery では提案承認だけで仕事の完了条件が確定しているとは限らないため、初期運用では確認する。最初の起床が中断された場合は「準備中」を再開し、質問を二重発行しない。回答で修正が指定された場合は同じ受け付け記録に反映し、完了条件を確定できないときだけ再確認する。期限や無関係な出来事は質問の確認として扱わず、完了判定も確認後に行う。

### 5.5 ライフサイクルと起床

| 段階 | 起床と遷移 |
|---|---|
| 受付 | 登録直後の初回 `start` で仕事の内容・条件を読み、必要なら受け付け確認を出す。 |
| 進行 | inbox の依頼・回答・結果は `events`。通常理由のない進行中の仕事は、静穏時間・アイドル時間・上限などの条件を満たすと `proactive` で起床する。 |
| 待ち | 質問・承認の返事や外部結果を待ち、出来事で再開する。時刻指定の `wait` は期限の `due` で再開する。承認済み処理は act が実行し、その結果を仕事へ戻す。受け付け確認や判断待ちの間は proactive で判断を先取りしない。 |
| 完了確認／完了 | `review` は出来事のみで起床する。確認済みなら `done` とし、自動起床の対象から外す。再開は対象仕事への明示操作とし、保管済みなら先に復元する。 |

現行 tick の初回・出来事・期限・proactive を仕事ごとに判定する。仕事固有の完了条件があればそれを使い、省略時は定款の標準を使う。done 提案には条件ごとの証拠を添える。現行 act は `done_check` の成功で `done`、失敗で継続、検査がなければ `review` とする。この経路を引き継ぎ、共通検査が適用できて条件を検証できた場合に `done`、適用外または人の確認が必要な条件は `review` に置く。review への明示確認で完了、差し戻しで進行に戻す。 [wake_reasons / proactive_reason](../../tools/goalie/goalie.py#L470) [done の処理](../../tools/goalie/goalie.py#L852)

## 6. 設計3　ワークスペースと実行基盤

### 6.1 レイアウト

```text
<ワークスペース>/
├─ charter.md
├─ policy.json
├─ .github/hooks/goalie.json
├─ .copilot-jobs/
├─ .goalie/
│  ├─ workspace.json                 名前・形式の版・日別起床記録
│  ├─ works.json                     仕事索引・採番記録
│  ├─ lock / cycle.lock
│  ├─ hub-comment.txt                配送待ちの集約文
│  ├─ discovery/ / routines/           共有の索引・業務台帳と実行履歴
│  └─ works/<id>/
│     ├─ state.json / state-events.jsonl
│     ├─ inbox/ / outbox/ / notes/ / journal.jsonl
│     └─ inflight/ / prompt.md / hub-comment.txt / lock
└─ 共有作業ファイル（公開する業務定義を含む）
```

`.goalie/workspace.json` と定款で新形式を識別し、旧 state との混在や構成の欠落は移行・修復へ案内する。状態イベントを正本、`state.json` を再生結果のキャッシュとし、仕事ロックの下で更新する。受け箱は従来のフォルダ単位の構造を使う。 [state_store.py](../../tools/goalie/state_store.py#L105) [runner.py](../../tools/goalie/runner.py#L61)

### 6.2 巡回とコメント配送

旧・設計2から、ワークスペースに Copilot 自動実行1つ、Dagu 巡回1つ、共有受け箱を置く構成を引き継ぐ。ゴール別フォルダと状態は仕事別領域に置き換える。

- `goalie.py cycle --dir <ワークスペース>` は二重起動を防ぎ、出来事 → 期限 → 初回 → proactive の優先順、同順位は仕事 ID の数値順で、1巡に各仕事を最大1回起こす。実行直前に理由と上限を再判定する。
- tick → job run → act を仕事ごとに処理する。job run にワークスペースの `--dir`、仕事別の `--prompt-file` と `--name goalie-w3` 相当を渡す。busy は共有受け箱の pending/running から完全なラベルを照合する。アプリ応答を待つ間は仕事ロックを解放する。現行 DAG の ask は5400秒、DAG 側は5700秒。cycle の時間枠は対象数と処理時間に応じて見積もる。 [job_busy](../../tools/goalie/goalie.py#L449) [tick DAG](../../tools/goalie/dags/goalie-tick.example.yaml)
- 起床がなくても act で遅着した提案、承認済み処理、静穏時間明けの通知を処理する。タイムアウト後に依頼が残れば新しい仕事を投入せず、次回に inflight と受け箱を照合する。依頼・提案・承認の ID を使い、再試行で実行を重複させない。
- 各報告に `【名前より】w3` の見出しと返信例を付け、ワークスペースの配送待ち文に集約して compose/comment に渡す。静穏時間の `held` は仕事ごとに持つ。配送の成功が確認できるまで集約文を保持し、配送結果が不明な場合は同じ投稿を照合してから再送する。 [cmd_act](../../tools/goalie/goalie.py#L958)

### 6.3 共通 policy と起床上限

`DEFAULT_POLICY ← ワークスペースの policy.json` の浅い重ね合わせを使う。承認者、静穏時間、tools、actions、commands、done_check、routines、discovery、delegation を共通化する。仕事別の policy 上書きは原則設けない。共有作業ファイルや実行基盤への権限を一箇所で確認でき、依頼の違いは仕事の本文と完了条件で表現できるためである。承認済みコマンドと done_check はワークスペースを cwd とし、必要な仕事領域は脚本が引数で渡す。 [load_policy](../../tools/goalie/goalie.py#L172) [run_command](../../tools/goalie/goalie.py#L731)

`wake_per_day` と `proactive_per_day` は共通設定の値を仕事ごとに適用し、別にワークスペース合算の `workspace_wake_per_day` を設ける。準備した wake は仕事別と合算の両方に同じ wake ID で記録し、再開時に照合して二重計上を防ぐ。 [現行の既定値](../../tools/goalie/goalie.py#L78) [tick](../../tools/goalie/goalie.py#L609)

### 6.4 フックと担当仕事

推奨はジョブラベルから担当仕事を引く方式とする。フックは cwd の祖先からワークスペースを特定し、実行中の `goalie-w<IDの数字>` に対応する仕事を索引で照合し、呼び出したセッションと結び付ける。担当が不明、複数候補、手動セッションの場合は読み取りに制限する。代替は依頼 ID 付きの担当マーカーで、採る場合は running の実在と一致を検証する。現行は祖先から state を探し、パスと保護対象を照合する。 [find_goal_from](../../tools/goalie/goalie.py#L1578) [check_path](../../tools/goalie/goalie.py#L1702)

- 担当仕事の outbox・notes と共有作業ファイルは書き込み可とする。proactive の読み取り制限と業務実行時のスコープは維持する。 [decide](../../tools/goalie/goalie.py#L1743) [routines.hook_scope](../../tools/goalie/routines.py#L850)
- 他仕事の領域と定款への書き込みを拒否する。自分の inbox、state、イベント、journal、仕事索引、policy、フック、共有受け箱も脚本が管理する。定款変更は §4 の提案経路を使う。
- 解決後の実体パスで判定し、リンクや相対パスの扱いを揃える。他仕事の内部記録は status の要約を通じて参照する。許可コマンドの内部動作はフックの検査範囲外なので、定款や管理領域を変更できるコマンドを許可しない。 [goalie README](../../tools/goalie/README.md#L444)

### 6.5 一覧と status

`goalie.py work list --dir <ワークスペース>` は ID、依頼の要約、状態、ラベルを表示する。`status --dir <ワークスペース>` は仕事ごとの待ちの理由、未回答の質問・承認、次回起床、受信件数、実行中かどうかを示し、ラベル別に状態を集計する。索引と状態が不整合なら対象 ID を示す。現行 status の単一ゴールの表示項目を引き継ぐ。 [cmd_status](../../tools/goalie/goalie.py#L2059)

## 7. 設計4　委任

利用者が都度返事をしなくても進められるよう、共通 policy で事前に決めた範囲内で仕事の ask を処理する。現行の ask には推奨と理由1行が必須で、回答は出来事として次の起床につながる。外に影響する act の承認段（auto / ask / deny）は維持し、人待ちの承認は従来どおり期限切れで取り下げる。既定の期限は7日で、act が `expired` として出来事と journal に残す。 [既定値](../../tools/goalie/goalie.py#L78) [ask](../../tools/goalie/goalie.py#L821) [take_reply](../../tools/goalie/goalie.py#L377) [expire_approvals](../../tools/goalie/goalie.py#L870)

### 7.1 推奨への自動追従（質問）

現行の質問には期限も自動進行もない。質問への返事は `take_reply` が inbox の出来事にし、次の起床理由にする。`wait` や他の出来事、proactive による起床は別経路で扱う。 [take_reply](../../tools/goalie/goalie.py#L377) [wake_reasons](../../tools/goalie/goalie.py#L470)

- `delegation.ask_auto_follow_hours`（§7.4）は既定の0で無効とする。正の値なら、仕事の未回答の質問のうち、作成から設定時間が経過したものを `expire_approvals` と同じ act 内の処理箇所・周期で確定する。
- 質問レコードに推奨を `answer` として保存し、`answered_at`、人と区別できる `answered_by`（例 `"goalie-auto"`。値は実装時に決める）、`auto_follow: true` を記録する。人の返信と同じ経路で回答を inbox に置き、次の wake の理由にする。journal に `{"kind": "question", "result": "auto-follow", ...}` を追記する。
- 定款の変更を求める ask は常に対象外とする（§4）。初期運用では `intake` も対象外とする（§5.4）。§7.4 の対象外指定も適用する。
- 確定後に人が同じ質問 ID に返信したら人の回答で上書きし、`overridden` の印と元の自動回答を残す。変更を inbox の出来事にし、次の wake でエージェントが差分を吸収する。既に進めた作業は巻き戻さない。
- 期限は静穏時間を含む実時刻で数える。確定は act の周期で行い、ハブ通知は既存の `held` に置いて静穏時間明けに届ける。 [cmd_act](../../tools/goalie/goalie.py#L958)

### 7.2 過去の判断の再利用（前例）

`build_prompt` に「過去の判断（前例）」の節を追加し、脚本側が決定的に検索して候補を載せる。材料は state の questions（質問・推奨・回答）、approvals（要約・決定・理由）、および journal の判断記録とする。検索範囲はワークスペース内の全仕事とし、前例は仕事 ID と質問・承認 ID の組で識別する。 [build_prompt](../../tools/goalie/goalie.py#L529)

state の保持は直近の質問10件（`QUESTION_KEEP * 2`）と終了した承認20件（`APPROVAL_KEEP`）までで、現行の journal に質問の回答は残らない。質問への回答と承認の決定を journal に1件1行で追記し、前例の材料の正本にする。覆しも同じ仕事・質問 ID の判断として追記し、検索では最新の判断を使う。自動回答と人の返信が競合した場合は仕事ロック下で人の回答を優先する。既存 state は journal に記録がない判断を補い、保持数は据え置く。`state-events.jsonl` は状態再生の正本として使う。 [質問の保持](../../tools/goalie/goalie.py#L838) [承認の保持](../../tools/goalie/goalie.py#L884) [take_reply](../../tools/goalie/goalie.py#L377)

- 検索には wake 時点で脚本が持つ出来事の本文や仕事の件名を使い、Discovery の評価資料で使う TF-IDF コサイン類似度（`semantic_similarity`）を再利用する。閾値を満たした候補から最大3件を選び、類似度が高い順に載せる。掲載枠では、推奨を吟味する材料として、推奨と人の判断が外れた記録（approval-report の「外れた決定」）を優先して選び、残りを類似度順に埋める。一致がなければ節を出さない。 [semantic_similarity](../../tools/goalie/discovery.py#L1442)
- 前例を適用できるかはエージェントが判断する。従った場合は前例 ID と理由を note または hub.comment に書くよう依頼文で指示する。前例と違う判断をする場合は従来どおり ask を出す。前例が効く範囲は ask の代替と提案時の根拠提示に限り、act の承認段（auto / ask / deny）は変えない。
- PR #1141 の approval-report は、人が決めた承認と回答済み質問の `recommendation_hit` から全体・作用別のヒット率と外れた決定を出す。委任導入後は自動確定の回答を既存の policy 承認と同様に人のヒット率から除外し、覆した場合は人の回答で一致を判定する。自動追従と人による覆しの件数は別々に集計する。ヒット率が高い作用・質問の型では `ask_auto_follow_hours` の短縮や対象拡大を検討し、外れや覆しが多い場合は委任を狭める。 [cmd_approval_report](../../tools/goalie/goalie.py#L2089)

### 7.3 発生源と委任の関係

Discovery の `require_approval` を優先し、低リスクの提案が `auto_execute` に一致する場合の policy 承認は登録までとする。登録後の実行は登録先の policy、フック、完了判定に従う。routines の定期実行でも、仕事の登録と実行中の判断はそれぞれ §5.1 と本章に従う。`wait` と `proactive` は既存仕事の起床理由として扱う。 [Discovery の判定](../../tools/goalie/discovery.py#L156) [policy 承認](../../tools/goalie/goalie.py#L1200) [wake_reasons](../../tools/goalie/goalie.py#L470)

発生後の質問を自動追従または前例で処理でき、実行に必要な act がすべて auto の仕事は、人の介入なしで進められる。人の確認が必要な受け付け・承認・完了確認では返事を待つ。

### 7.4 policy の delegation 節

```json
{"delegation": {"ask_auto_follow_hours": 0, "precedent_limit": 3}}
```

共通 `policy.json` に追加する。自動追従の既定は無効、前例は既定で最大3件とする。対象外指定は ask に `"auto_follow": false` を許す案を推奨する。定款変更の除外は提案側から解除できない。

## 8. 移行手順

明示的に移行する。旧レイアウトを暗黙に読む互換レイヤーは設けず、旧形式を検出したら手順を案内する。旧 `.dot` の検出時に改名を案内する既存の扱いに倣う。 [work_path](../../tools/goalie/discovery.py#L48)

1. 旧 tick、対象への listen 配送、Copilot 自動実行を一時停止する。実行中の依頼と inflight を片付け、設定・状態・未配送記録・作業ファイルを退避する。
2. 原則、旧ゴールフォルダ1つを同名のワークスペースに変換する。同じ作業場に統合する場合は対象を明示し、共有ファイル名、policy、参照先の衝突を事前に解消する。
3. 旧 `goal.md` の常設部分を定款案として取り出し、人の承認を得る。進行中の目標と固有の完了条件は仕事として採番する。レビュー待ちや完了済みの記録も対応する仕事に写し、状態を保つ。
4. inbox、outbox、notes、journal、state と状態イベントを対応する仕事に移し、仕事 ID と旧名の対応を記録する。イベント再生結果、質問・承認 ID、未配送通知を照合する。Discovery 索引と業務台帳・定義・実行記録を共有領域に移し、参照を仕事 ID に結び直す。共通 policy を確定し、コマンドの cwd と相対参照を点検する。
5. フック、Dagu cycle、Copilot 自動実行をワークスペース単位に切り替える。旧配置を listen の対象から外し、ハブに `【名前】w<IDの数字>` 形式と未回答の返信先を案内する。配送、再生、完了判定を確認して再開する。切り替えに失敗した場合は新配置を停止し、退避した旧配置を復元する。

## 9. フェーズ分け

| 新フェーズ | 対象 | 旧フェーズとの対応 |
|---|---|---|
| Phase 1 | 定款と承認による変更、仕事モデル、1行登録・受け付け確認、宛先、cycle、フック、共通 policy、status | 旧 Phase 1 の受付部分と旧 Phase 3 の共有実行基盤。定義生成とゴール別 policy は失効。 |
| Phase 2 | 委任、自動追従、横断の前例、判断記録と approval-report | 旧 Phase 2 を仕事中心モデルの上で実施。 |
| Phase 3 | 既存配置の移行、Discovery の仕事登録・追記、既存の業務・外部入口との接続確認 | 旧 Phase 4 と、旧 Phase 1 で予定した Discovery との生成処理の共通化。 |

## 10. 未決事項

ゴール名の解決方式、ゴール別ジョブラベルの割り当てと日本語名のサニタイズ、`goal.md` の直接編集をハッシュで判定する案、`goal-draft` 未確認時の扱いは失効した。対応する仕事側の判断は以下に置く。

| 項目 | 推奨と理由 |
|---|---|
| 移行ヘルパーの採否 | 事前検査と明示実行のできるヘルパーを用意する。状態・履歴・参照の移動箇所が多いため。 |
| 旧フォルダの変換 | まず旧フォルダ1つを同名のワークスペースへ変換し、統合は明示指定にする。宛先と共有ファイルの衝突を抑えられる。 |
| 定款の名前と場所 | 直下の `charter.md`。既存の英語名に揃い、開けば常設の取り決めを確認できる。 |
| 定款変更の適用 | 承認後に脚本が適用する。人の直接編集に比べ、承認した版と適用した版を照合できる。 |
| 仕事 ID | 日付を含まないワークスペース内連番。短く、配送と runner の両方で使える。 |
| ハブ宛先 | 本文先頭の独立した仕事 ID トークン。外側の `【名前】` と既存の q/a の形式を保てる。 |
| 受け付け確認の範囲 | Discovery と曖昧な依頼は必須とし、条件が定義済みの定期業務と明確な人の依頼は省く。確認の往復を必要な仕事に絞れる。 |
| 担当判定 | ジョブラベル方式。busy と対応を共有でき、マーカーの後処理が不要になる。採用条件は §11 で確認する。 |
| 巡回の実装形 | tick がキューを出して DAG が回す案に対し、cycle に選択と tick・job・act の順序を集約する。再試行の整合を一箇所で管理できる。 |
| wake 上限の単位 | 仕事別とワークスペース合算を併用する。個別の頻度と共有実行枠をそれぞれ制御できる。 |
| ハブコメント | ワークスペースでまとめて配送する。仕事 ID を見出しに残しながら配送回数を抑えられる。 |
| Discovery の登録先 | `target_workspace` を指定可能にし、既定は登録元とする。通常は同じ作業場で完結し、運用に応じて配置先を変えられる。 |
| 仕事別 policy | 原則として共通 policy のみ。権限と委任の判断を一箇所で確認できる。 |
| 完了した仕事の保持 | 完了後は当面保持し、明示操作でアーカイブする。索引に ID と保管先を残し、返信の誤配送を防ぎ、判断記録を検索可能にする。保管期間は実データを見て決める。 |
| 自動追従の期限の既定値 | 既定は無効。明示的に有効化する場合は48時間を目安にし、推奨の質と覆し率を確認する余地を取る。 |
| 自動追従の対象外指定 | ask の `auto_follow: false` を許す。個々の事情を反映でき、定款変更の強制除外とも両立する。 |
| 前例の材料 | 仕事の journal に追記する。既存の記録経路を使い、state の保持数を増やさずに済む。 |
| 覆しが続いた場合の自動停止 | 初期は自動停止を設けず、approval-report の件数を見て人が方針を調整する。少数の覆しによる運用の変化を避けられる。 |
| 前例の一致の閾値 | 閾値未満は除き、具体値は実データで調整する。似た表現で条件の異なる質問を拾いすぎないようにする。 |

## 11. 検証できていない前提

- Copilot の同じ自動実行が複数仕事を順に扱うとき、前の仕事の指示や結果が次の仕事の文脈に混ざらないか。
- running のラベルをフックを呼んだセッションと結び付けられるか。runner の claim は同じ依頼の二重取得を防ぐが、異なる依頼や手動操作との同時実行は実環境で確認する。依頼ファイル名に依存するため、runner の命名変更時も再確認する。 [claim_next](../../tools/goalie/runner.py#L271)
- Dagu の長時間 cycle で、親処理のタイムアウト後に残る依頼を正しく引き継げるか。
- 仕事 ID の誤記、別仕事の q/a ID の再利用、引用や改行、アーカイブ済み仕事への返信で誤配送が起きないか。有効な別仕事 ID に同じ質問 ID がある場合の識別策も実コメントで確認する。
- GitLab ハブ連携のコメント長制約と、応答が途切れた場合の投稿結果の照合可否。
- 既存の Discovery の相対パスと業務定義が移行後も同じ参照先を指すか。 [Discovery 設定](../../tools/goalie/discovery.py#L89) [routines.publish_root](../../tools/goalie/routines.py#L71)
- 推奨の質、実運用の覆し率、仕事をまたいだ TF-IDF 一致の精度。静穏時間中に確定した回答の通知が遅れる場合に、人が訂正できる時間を確保できるか。 [semantic_similarity](../../tools/goalie/discovery.py#L1442)

## 12. テスト計画

| 観点 | 確認する結果 |
|---|---|
| 定款 | prompt への掲載、欠落時の起床停止、直接変更の拒否、承認者の確認、版競合、適用の中断と再試行、委任による変更の拒否。 |
| 登録と受け付け | 5種類の入口、連番の同時採番、1行入力と任意条件、発生源による重複排除、intake の適用範囲、推奨と理由、承認・修正・再送と中断時の質問の一意性。 |
| 宛先と一覧 | 複数ワークスペースに同じ仕事 ID がある場合、異なる仕事に同じ q/a ID がある場合、未知・欠落・重複した宛先、定款専用宛先、再配送とアーカイブ、状態とラベル別集計。 |
| 起床と完了 | start/events/due/proactive、受け付け待ち、上限の二重計上防止、固有条件と定款の既定、done_check 成功・失敗・適用外、review の確認と差し戻し、done の停止と明示再開。 |
| 巡回・フック | no wake 時の act、遅着結果、同時 cycle とタイムアウト、担当仕事・共有領域・他仕事・定款の書き込み判定、リンク、実行中セッションが不明な場合、proactive と業務スコープ。 |
| 配送と実環境 | 仕事ごとの見出しを付けた集約、静穏時間、長文、通信中断からの再送、Copilot の連続・並行実行時の文脈と Dagu の再試行。 |
| 移行と Discovery | イベント再生、旧 ID と未配送通知、業務履歴の照合、衝突時の停止と復旧、登録先の既定・明示指定、one-shot 条件と通常条件、参照一致による追記と busy 時の拒否。 |
| 委任と前例 | 無効・期限前・期限到来、定款変更と intake・任意指定の除外、人の覆しと元の回答の保持、承認は期限切れ、静穏時の held、横断の前例検索と閾値、採用理由、approval-report の自動追従・覆し・人の一致率。 |

## 参考資料

- [goalie README](../../tools/goalie/README.md)
- [常駐エージェントの設計](2026-11-22-resident-agent-dots-design.md)
- [業務係の設計](2026-11-23-agent-dots-routines-design.md)
- [Discovery の設計](2026-11-24-agent-dots-discovery-design.md)
- [hooks カスタマイズツールの設計](2026-12-01-hooks-customizer-design.md)
