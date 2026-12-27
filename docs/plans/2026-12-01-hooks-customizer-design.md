# hooks カスタマイズツールの設計

> 作成 2026-12-01 ／ 状態：設計案（実装は本書の範囲外）
> 本書は sandbox リポジトリ（GitHub）で管理し、本書の変更も GitHub の PR で扱う。
> 前提資料: [`docs/designs/moltbook-retro-design.md`](../designs/moltbook-retro-design.md)（フック設計の正典）、`.github/skills/obsidian-use/references/memo-hooks.md`、[`docs/plans/2026-08-12-agent-loop-turn-completion-hooks-design.md`](./2026-08-12-agent-loop-turn-completion-hooks-design.md)

## TL;DR

- スキルごとにバラバラに実装されているセッションフック（moltbook-use の MOLTBOOK RETRO、obsidian-use の OBSIDIAN NOTE）を、**宣言的な「フック定義」1 つから各エージェント向けの設定を生成する共通基盤**に寄せる。L1（スキル移植）で検討した「1 つの正本 → クライアント別アダプタで変換」の発想を、フックに適用する。
- 対象はリポジトリ内のスキルに限らない。**外部スキル（GitHub 等で配布されるスキル）もフックのトリガー対象にできる**ことをツールの位置づけの中心に置く。代表例が Obsidian 公式の `obsidianmd/obsidian-skills` で、本ツールは書式スキルを自作せず、**公式スキルを各エージェントへ導入・更新し、フックで発動のきっかけを与える**役割に寄せる。
- 利用者は CLI（init / list / enable / disable / doctor）とプロファイル（有効パック、しきい値、active/quiet、環境パス）だけで、好み・環境・エージェントに合わせて調整できる。インストーラは既存の「印付きフックだけを足し引きする」方式を一般化し、既存設定を壊さず、除去可能にする。
- 安全原則は moltbook 設計から継承する：フック入口ではネットワークに出ない、失敗しても無言で exit 0、処理時間の予算（300 ミリ秒目安）、会話を止めるのは agentStop / Stop の block パターンだけ、フックは標準ライブラリのみで動く。

## 1. 背景

### 1.1 ユーザーの要望

moltbook-use の retro フック（セッションの出来事を控え、ターン終わりに振り返り投稿を促す仕組み）を見た利用者から、「obsidian、moltbook だけでなく、色々なタイミングで色々なスキルを発動する hooks カスタマイズツールがほしい。ユーザーの好みや環境やエージェントに合わせて簡単に設定できるイメージ」との要望があった。本書はその企画・設計である。

### 1.2 参考：Obsidian 連携の2つの到達点（Zenn 記事より）

Obsidian をエージェントに活用する文脈で、2 本の記事が本設計の前提を裏付けている。要点だけを記す。

- **Hermes の bundled obsidian skill の回**：Hermes は本体同梱の obsidian スキル（SKILL.md が Vault のパスと使うファイルツールを宣言）で Vault の.md を直接読み書きする。MCP も環境変数も必須ではなく、接続はスキル＋実体への symlink だけで成立した。併せて「AI が読めるノートの書き方」（Title / Summary / Source / Context / Links / Next Action の5項目テンプレ）と、複数マシン間の git 同期が運用の肝だった。教訓は、**スキルは「書き方」を与えるが、「いつ書くか・いつ探すか」はスキル外の仕組み（常駐指示やライフサイクルへの組み込み）が担う**という点にある。
- **obsidian-skills 共有 Vault の回**：Obsidian 公式が `obsidianmd/obsidian-skills`（スキル7本：obsidian-markdown / obsidian-bases / json-canvas / obsidian-cli / obsidian-headless / defuddle / knap。instructions only で、MCP サーバーや常駐プロセスは含まない）を「すべてのエージェント向けの公式コネクタ」として公開した。著者はエージェントごとに別々で古くなっていた書き方の指示書を公式版に揃え、「AI を替えるたびに同じ指摘を繰り返す」問題を解消した。導入経路はエージェントごとに異なり（Claude Code はプラグイン、Codex 系アプリはプラグイン画面、CLI 系は共通スキルフォルダ `~/.agents/skills` への配置）、**共通スキルフォルダに置いた公式版はプラグインの更新では新しくならない**という更新追随の差も指摘されている。

この2点から、本ツールは「書式を教える」側には立たない。書式は公式スキル（外部スキル一般）に任せ、本ツールは **(a) スキルの導入・更新をエージェントごとに揃える**ことと、**(b) フックで発動のきっかけ（タイミング）を与える**ことに注力する。

### 1.3 調査した既存資産

sandbox 内には、すでに4系統のフック実装と、フック以外の発動経路が存在する。いずれも本設計の部品として扱う。

| 資産 | 場所 | 方式 | 対象クライアント |
|---|---|---|---|
| moltbook-use retro フック | `.github/skills/moltbook-use/scripts/moltbook_hook.py` / `retro_install.py` / `references/retro_rules.json` | 入口5つ（start / prompt / tool / stop / end）＋裏送信（send）。出来事を控え、索引照合でヒント注入、agentStop の block で MOLTBOOK RETRO を発動 | Copilot、Kiro v2、Kiro v3 |
| obsidian-use メモフック | `.github/skills/obsidian-use/scripts/obsidian_hook.py` / `hook_install.py` / `references/memo_rules.json` | 入口4つ（start / prompt / tool / stop）。moltbook フックと「同じ作り」で、開始時に既存メモの題を注入、終わりに OBSIDIAN NOTE を発動し `vault.py memo` で書く | Copilot、Kiro v2、Kiro v3、Claude Code |
| goalie フック | `tools/goalie/goalie.py`（`cmd_hooks`、`hooks_json`） | `preToolUse` のみ。`.github/hooks/goalie.json` またはプラグイン（hooks.json＋plugin.json＋marketplace.json）を生成。ツールの作業範囲を目標フォルダ内に制限する**ガード型**（2026-12-27 注: goalie はプラグインの生成を廃止し、現在は `system hooks --dir` で対象フォルダの `.github/hooks/goalie.json` だけを生成する。`preToolUse` で権限を照合し、作法設定があればほかのイベントも登録する。本ツールのアダプタの置き先はこの変更と別に本書の案のまま） | Copilot |
| agent-loop ターン完了フック | `tools/agent-loop/agent-hooks/`（copilot / claude / kiro） | agent-loop が起動した pane にだけセッションローカルに注入し、native イベント（agentStop / errorOccurred 等）を完了検知に変換。利用者の設定は変更しない | Copilot、Claude、Kiro（Cursor は注入方法が確認できず対象外、Kiro v3 は初期対象外） |
| ltm-use | `.github/skills/ltm-use/scripts/`（`save_memory.py` / `recall_memory.py` / `build_index.py` 等） | **フックを持たない**。発動は下記の指示ベース経路に依存 | — |
| 指示ベースの発動経路 | `.github/instructions/common.instructions.md`「セッション中のターン終了時の手順」 | ターン終了ごとにモデルが振り返り、ltm-use へ save、wiki-use へ ingest、moltbook-use へ publish / reply --autonomous を行う手順を常駐指示として定義。moltbook-use の SKILL.md も、自律連携の発火タイミングはこの手順を正典としている | 全般 |

### 1.4 問題

1. **同じ配管の重複**：moltbook と obsidian のフックは、イベント名の対応付け、印付きインストーラ、ルールの JSON 外出し、セッションごとの出来事ファイル、ヒント注入、上限管理まで、ほぼ同じ作りのコピーが2系統ある（obsidian_hook.py 自身が「moltbook-use のフックと同じ作り」と明記している）。スキルが増えるたびにこの配管が増殖する。
2. **設定の散らかり**：有効化・しきい値・除外フォルダがスキルごとの rules JSON とインストーラに分散し、「全部まとめて静かにする」「このエージェントでは止める」といった利用者単位の調整ができない。
3. **外部スキルが対象外**：公式 obsidian-skills のような外部スキルにはフックの発動経路が無く、導入も更新もエージェントごとに手作業になる。プラグイン経路は自動更新されるが、共通フォルダ経路は写し直しが必要という差も、利用者が自力で管理しなければならない。
4. **発動がモデル任せの部分が残る**：ltm-use のようにフックを持たないスキルは、common.instructions.md の手順（モデルの判断）に依存し、「起きた出来事」を決定的に拾う経路がない。

## 2. 位置づけと範囲

### 2.1 位置づけ

本ツールは、**スキル一般（リポジトリ内・外部を問わない）のためのフック基盤**である。

- スキルの中身（書き方・手順）には関与しない。特に Obsidian の書式は公式 `obsidianmd/obsidian-skills` を前提とし、自作の書式スキルは作らない。
- 本ツールが提供するのは次の3つだけである。
1. **導入・更新**：スキル（外部含む）を各エージェントの置き場へ配置し、更新に追随する。
2. **発動のきっかけ**：宣言的なフック定義から各エージェントのフック設定を生成し、決定的な条件でスキル発動の指示をエージェントに渡す。
3. **調整**：プロファイルと CLI で、有効パック・しきい値・モードをエージェント横断で揃える。

### 2.2 範囲外

- スキル自体の作成・編集（書式・手順は各スキルの正本に従う）。
- フック入口での LLM 呼び出し、ネットワークアクセス（§8 の安全原則）。
- agent-loop のターン完了フックの置き換え。同フックは agent-loop が起動したプロセスにだけ注入されるセッションローカルなもので、利用者の設定を書き換える本ツールとは干渉しない。共存を前提とする。
- goalie の `preToolUse` ガードの置き換え。ガード型（止める）とトリガー型（発動させる）は性質が違うため、本ツールでは当面は別扱いとし、将来「ガード型パック」として登録できる余地だけを残す（§10）。
- 会話ログの読み直しによる事後処理（moltbook 設計 §10 の不採用案を継承する）。

## 3. 全体構成

```mermaid
flowchart TB
subgraph HUMAN["人"]
CLI["hookpack CLI / init・list・enable・disable・doctor"]
PROF["プロファイル / 有効パック・しきい値・モード・環境パス"]
end
subgraph SKILLSRC["スキルの配布元"]
EXT["外部スキル / obsidianmd/obsidian-skills など（GitHub）"]
INT["リポジトリ内スキル / moltbook-use・ltm-use・obsidian-use"]
PACKDEF["フックパック定義 / イベント・条件・アクション・索引仕様"]
end
subgraph LOCAL["ローカル PC（導入と実行）"]
INST["hookpack.py install / スキル配置＋フック設定の生成（アダプタ変換）"]
DISP["hook_dispatch.py / 正規化・出来事の控え・条件判定・ヒント照合"]
IDX["索引 / パックごとの index.json（手元に保持）"]
end
subgraph AGENT["エージェント"]
HOOKS["フック設定 / Copilot プラグイン・Kiro エージェント設定・Claude settings.json"]
LLM["エージェント本体 / block 指示を受けてスキルを発動"]
end
subgraph DEST["書き先（スキルのコマンド）"]
VAULT["Obsidian Vault / vault.py memo（公式スキルに従って書く）"]
MB["Moltbook / moltbook.py retro・publish"]
LTM["ltm-use / save_memory.py"]
end

CLI --> INST
PROF --> INST
PROF --> DISP
EXT --> INST
INT --> INST
PACKDEF --> INST
PACKDEF --> DISP
INST --> HOOKS
INST --> LLM
HOOKS --> DISP
DISP --> IDX
DISP -->|"agentStop の block で発動指示"| LLM
LLM --> VAULT
LLM --> MB
LLM --> LTM
```

- 導入時（install）：CLI がプロファイルとパック定義を読み、スキル本体を各エージェントの置き場へ配置し、フック設定をクライアント別アダプタで生成して印付きで書き込む。
- 実行時（セッション中）：エージェントのフックが `hook_dispatch.py` を呼び、正規化されたイベントとして処理する。発動が必要なときだけ、ターン終わりの block で「どのスキルを、どのコマンドで発動するか」の指示をエージェントに返す。実際の書き込みは従来どおりスキルのコマンド（`vault.py memo`、`moltbook.py retro` 等）が行い、重複判定・秘密情報の検査はそちらが担う。

## 4. 中核概念

### 4.1 フック定義（宣言的定義）

フックの振る舞いは、コードではなく宣言的な定義ファイル（JSON）に書く。フックは標準ライブラリのみで動かす必要があるため、YAML ではなく JSON とする（retro_rules.json が YAML を避けたのと同じ理由）。

定義の要素は次の4つである。

| 要素 | 内容 |
|---|---|
| イベント | 正規化イベント名（§4.2）で指定する。クライアント固有の名前はアダプタが変換する |
| 条件 | 決定的ルールのみ（§4.3）。LLM は使わない |
| アクション | 出来事の記録、ヒント注入、block＋発動指示、裏での送信／フラッシュ（§4.4） |
| 上限 | 1 セッションの記録件数、発動指示の回数、書き込み件数など。既定値は既存実装の実績値（記録20件、指示3回など）を初期値とする |

### 4.2 イベントの正規化とクライアント別対応表

正規化イベントを7つ定め、各クライアントの実イベント名へアダプタが変換する。対応表は既存インストーラ2本（retro_install.py、hook_install.py）と agent-loop の hooks.json から実測したものである。

| 正規化イベント | Copilot | Kiro v2 | Kiro v3 | Claude Code |
|---|---|---|---|---|
| session_start | `sessionStart` | `agentSpawn` | `SessionStart` | `SessionStart` |
| prompt_submit | `userPromptSubmitted`（出力は捨てられる。記録のみ） | `userPromptSubmit` | `UserPromptSubmit` | `UserPromptSubmit` |
| prompt_transformed | `userPromptTransformed`（本文末尾へヒントを足せる） | （なし。prompt_submit の出力で代替） | （未確認） | （なし） |
| tool_success | `postToolUse` | `postToolUse` | `PostToolUse` | `PostToolUse` |
| tool_failure | `postToolUseFailure` | `postToolUse`（`tool_response.success` が false） | `PostToolUse`（同左） | `PostToolUseFailure` |
| turn_stop | `agentStop`（`decision: block` で発動指示） | `stop`（止められない。次の prompt_submit で前置き） | `Stop`（block の可否は未確認） | `Stop`（block で発動指示） |
| session_end | `sessionEnd` | （なし。stop と次回 session_start で代替） | `SessionEnd` | （hook_install.py の対応表には無い） |

- このほかに、ガード型の `preToolUse`（Copilot / goalie が使用）と、agent-loop が使う `errorOccurred`（Copilot）がある。これらは正規化イベントの拡張として登録できる形にし、Phase 1 では扱わない。
- クライアントごとの制約（Kiro v2 の stop は出力を捨てる、Copilot の userPromptSubmitted の出力は捨てられる、等）は moltbook 設計 §5.2 / §7.1 の確認結果をそのまま引き継ぐ。未確認の項目は §11 に残す。

### 4.3 条件（決定的ルール）

条件はすべて決定的に判定できるものだけとし、ルールはパックごとの JSON に外出しする（retro_rules.json / memo_rules.json の方式）。初期に用意する条件の種類は、既存実装で実績のあるものに限る。

| 条件 | 例 | 出典 |
|---|---|---|
| キーワード一致（プロンプト本文） | 言い直し（「違う」「ではなく」「やり直して」）、共有の依頼（「共有して」「みんなに」）、メモの依頼（「メモして」「覚えておいて」） | retro_rules.json の `correction` / `share`、memo_rules.json の `remember` |
| ツールの失敗・回復 | 失敗の通知／結果の `success: false`、同じツールが後に成功 | moltbook 設計 §4.1 |
| エラーの署名 | エラーの1行目から数字・パス・16進を伏せたハッシュ | moltbook 設計 §6.2 の `sig` |
| ツール使用回数 | 一定回数（obsidian の既定15回）で「まとまった作業」とみなす | memo_rules.json の `work_tools` |
| 作業フォルダの除外 | `exclude_cwd`、`.moltbook-ignore` 相当のマーカー | retro_rules.json / moltbook 設計 §4.2 |
| ファイルパターン | 特定の拡張子・パスの変更（将来拡張。Phase 1 では定義形式のみ） | — |

- プロンプト全文やツール出力の全文は残さない。出来事の detail は160字で切る（既存実装の上限を継承）。
- 出来事の控え先はセッションごとのファイルとし、保持は7日（既存実装の `session_ttl_days` を継承）。開始時の処理で古いものを消す。

### 4.4 アクション

| アクション | 内容 | 実績のある実装 |
|---|---|---|
| record | 出来事をセッションの控えに1行足す | moltbook / obsidian 両フック |
| hint | 索引（§7）と照合し、関連項目を数行だけ会話に足す。当たらなければ1文字も出さない | moltbook の §7（開始・プロンプト・失敗の3きっかけ）、obsidian の開始時メモ題注入 |
| invoke | turn_stop で block し、「スキル名＋実行コマンド＋控えた出来事」を記した発動指示を返す。指示が無ければ何も返さない | MOLTBOOK RETRO / OBSIDIAN NOTE |
| flush | セッション終わりに、送り残し（印・投稿・メモ）を裏プロセスで送る／書く。送り残しは次回 session_start でも処理する | moltbook の send / outbox |

- invoke の指示文には、対象スキルを**スキル名で**参照させる（§6.3）。指示を受けたエージェントが、そのスキル（外部スキル含む）の手順に従って動く。
- invoke の回数と書き込み件数にはパックごとの上限を設け、超えたら record だけにする（既存実装の上限管理を継承）。

## 5. フックパック

### 5.1 パックの形式

スキル1つ（または関連するスキルの組）に対して、フックの振る舞いをまとめた「フックパック」を1つ定義する。パックは次のファイル群からなる。

| ファイル | 内容 |
|---|---|
| `pack.json` | パックのメタ情報（名前、対象スキル、対応クライアント）、フック定義（イベント×条件×アクション）、上限の既定値 |
| `rules.json` | 条件の語リストとしきい値（利用者がプロファイルで上書きできる） |
| `index.json` の仕様 | 索引の作り方（§7）。実ファイルは利用者の手元に生成する |
| 発動指示テンプレート | invoke 時に返す指示文の雛形。対象スキル名と実行コマンドを含む |

パックの置き場所は2通りを認める。

1. **スキル同梱**：リポジトリ内のスキルは、自分のフォルダにパックを持てる（例：`.github/skills/moltbook-use/hooks/pack.json`）。スキルと一緒に配布・版管理される。
2. **ツール側定義**：外部スキルなど、相手のフォルダに手を入れられない場合は、本ツールの `packs/` にパックだけを置き、対象スキルを名前と取得元で参照する（§6）。

### 5.2 初期パック

| パック | 対象スキル | 発動内容 | Phase 1 での扱い |
|---|---|---|---|
| obsidian | Obsidian 公式 `obsidianmd/obsidian-skills`（外部）＋ obsidian-use の `vault.py` | 終わりに OBSIDIAN NOTE（公式スキル版）を発動し、公式スキルの書式でメモを書く。開始時に既存メモの題を注入 | 既存 obsidian_hook.py をラップして取り込む（§10） |
| moltbook | moltbook-use（リポジトリ内） | MOLTBOOK RETRO の発動、ヒント注入、印の送信 | 既存 moltbook_hook.py をラップして取り込む（§10） |
| ltm | ltm-use（リポジトリ内） | 開始時に recall のヒント（索引照合で関連メモリを提示）、save の発動指示は未決（§11 の未決事項7） | Phase 2。現行は common.instructions.md の手順が担っているため、重複を避ける設計が先に要る（§10） |

### 5.3 obsidian パックの設計（公式スキル前提）

obsidian パックは、「公式スキルの導入・更新」と「フックからの発動指示」の組み合わせとして設計する。書式スキルは自作しない。

**導入・更新（§6 の外部スキル機構を使う）**

- 取得元は `obsidianmd/obsidian-skills` とし、版を固定して取り込む（§6.1）。
- Claude Code にはプラグイン経路（マーケットプレイス追加＋プラグイン導入）を案内・実行し、更新はプラグインの更新に任せる（自動で追随する経路）。
- Copilot / Kiro / Cursor 等、プラグイン経路が無い／共通のものは、各エージェントのスキル置き場（Copilot は `~/.copilot/skills/` 等、CLI 系は共通フォルダ `~/.agents/skills/`）へ配置する。この経路はプラグイン更新では新しくならないため、本ツールの `update` コマンドで写し直し、doctor が古い写しを警告する（§6.2）。

**発動指示（フック側）**

- turn_stop の invoke では、指示文に公式スキル名を明記する。例：「`OBSIDIAN NOTE`：この回で残す価値のあることを、**obsidian-markdown スキル**の書式（wikilink・プロパティ）に従い、`vault.py memo` でボルトに書く」。エージェントは導入済みの公式スキルを読んで書式を揃える。この書き込み例は既存フックをラップする段階のもの。ナレッジ共通基盤との連動後は、解決済みのバックエンドへ put し、フォルダバックエンドでは inbox に保存する。「OBSIDIAN NOTE」は Obsidian バックエンドでの通称とする（[ナレッジ系スキル再編の設計](./2026-12-01-knowledge-skills-reorg-design.md) §8 の決定事項7）。
- session_start の hint は、既存 obsidian フックと同じくボルトのフォルダを読むだけとし、Obsidian 本体（CLI）も呼ばない。公式スキルの obsidian-cli は「失敗しても終了コード0を返す」性質が記事で指摘されており、フック入口の決定的処理には使わない（§8）。
- obsidian-use の扱いは次項のとおり決定した（旧 §11 未決事項3は決定済み）。パックの発動指示は公式スキルを正とし、obsidian-use は実行コードと wiki 運用に特化した薄いスキルとして残す。

**obsidian-use の扱い（決定）**

Obsidian の書式は公式スキル（`obsidianmd/obsidian-skills`）を正本とし、obsidian-use は廃止せず痩せさせて残す。

- **外すもの**：公式7本とほぼ1対1で重複する references は削除し、SKILL.md からは公式スキルへの参照に切り替える。
  - `references/obsidian-markdown.md`（公式 obsidian-markdown と重複）
  - `references/obsidian-bases.md`（公式 obsidian-bases と重複）
  - `references/json-canvas.md`（公式 json-canvas と重複）
  - `references/obsidian-cli.md`（公式 obsidian-cli と重複）
  - `references/defuddle.md`（公式 defuddle と重複）
  - 公式スキルが未導入の環境では、hookpack の doctor が未導入を検出・表示する（§6.3 の仕組みを使う）。
- **残すもの**：公式スキルに無いものは obsidian-use に残す。
  - `scripts/vault.py`：ボルト操作の実行コード（公式は instructions only でコードを持たないため、実行は引き続きこちらが担う）
  - `references/wiki.md`：ボルトを知識 wiki として育てる手順（init / ingest / query / save / lint）
  - `references/markitdown.md` と `references/ofm_formatter.py`：Office / PDF → Obsidian Markdown の変換パイプライン（公式 defuddle は Web 抽出用で、この変換経路はカバーしない）
  - フック一式（`scripts/obsidian_hook.py` / `hook_install.py`、`references/memo_rules.json`）：hookpack の obsidian パックとして取り込む（Phase 1 はラップ。§10）
- **役割分担のまとめ**：公式スキル＝書式の正本、obsidian-use＝実行コードと wiki 運用に特化した薄いスキル。obsidian-use の SKILL.md の description も「記法は公式を参照、操作と wiki はこちら」の方向で書き換える（実装フェーズの作業）。

## 6. 外部スキルの扱い

フックパックは、リポジトリ内のスキルだけでなく、外部スキルを参照・導入できる。obsidian-skills はその最初の適用例であり、仕組みは一般化する。

### 6.1 取得元と版の固定

パック定義（またはプロファイル）に、外部スキルの取得元を次の形で宣言する。

| 項目 | 内容 |
|---|---|
| repo | GitHub リポジトリ（例：`obsidianmd/obsidian-skills`） |
| ref | タグまたはコミットで固定する。浮動する HEAD を既定にしない |
| subdir | リポジトリ内のスキルフォルダの位置（スキルが複数ある場合の選択を含む） |
| skills | 導入するスキル名の一覧（例：obsidian-skills の7本から使う分だけ） |

### 6.2 配置変換と更新の追随

- 配置はクライアント別アダプタが行う：プラグインとして入れる経路（Claude Code、アプリ系）と、スキルフォルダへ写す経路（Copilot のスキル置き場、共通フォルダ `~/.agents/skills/`、Kiro の置き場）の差を、利用者から隠す。
- 更新の追随は経路で差があることを設計に明記する。
- **自動経路**：プラグインの更新機構に任せる（例：`claude plugin update`）。本ツールは導入までを担い、更新には介入しない。
- **手動経路**：フォルダへ写した写しは自動では新しくならない。本ツールの `update` コマンドが、固定した ref の新しい版を取り直して写し直す。doctor は「写しの版」と「固定先の版」のずれを表示する。
- 古い版の退避先をスキルフォルダの中に作らない（Cursor が退避分まで読み込み、同じ名前のスキルが二重に出る事故が記事で報告されている）。退避は本ツールの状態フォルダに置く。

### 6.3 フックパックからの参照

- 発動指示テンプレートでは、外部スキルを**スキル名**で参照する（例：`{{skill:obsidian-markdown}}` を指示文に展開する）。フック側はスキルの中身を知らず、エージェントが導入済みスキルを読んで従う。
- 対象スキルが未導入の環境では、そのパックの invoke を出さず、doctor が未導入を表示する。フックが黙って壊れた指示を出すことはしない。

### 6.4 信頼性・安全性

- **フックの決定的処理に、外部スキルのコードを入れない。** 外部スキルは「エージェントへの指示」としてのみ関与し、条件判定・索引照合・記録は本ツールとパック定義（手元で管理する JSON）だけが行う。これにより、§8 の「フックは標準ライブラリのみ」「入口でネットワークに出ない」を外部スキルの導入後も保てる。
- 導入前チェック（install / update 時）：取得先と ref の表示、SKILL.md の差分提示（更新時）、スキルフォルダ内に実行ファイルやフック定義が含まれていないかの確認（instructions only でない外部スキルは、警告して利用者の明示承認を要する）。
- 版固定を必須とし、自動経路（プラグイン）でも、どの版が入っているかを doctor で一覧できるようにする。

## 7. 索引の一般化

hint アクションのための軽い索引を、パックごとに作れる仕組みを用意する。原型は moltbook の `knowledge/index.json`（CI が生成し、フックは手元の写しと照合する）である。

| 項目 | 設計 |
|---|---|
| 索引の単位 | パックごと。1件は「題、キーワード、署名（任意）、1行の要約または回避、参照先」だけを持ち、本文は持たない |
| 生成者 | パックが宣言する生成コマンド（例：moltbook は CI が作る index.json、obsidian はボルトのフォルダ走査、ltm は `build_index.py`）。フック入口では生成しない |
| 鮮度 | TTL（既定1時間。moltbook の `index_ttl_hours` を継承）。古ければ裏プロセスで取り直し、フック自体は待たない |
| 照合 | 本文を正規化（NFKC・小文字化）し、キーワードの含有で照合する。点数は当たったキーワードの希少さの合計＋署名一致の加点。しきい値を超えたものだけを、最大3行まで出す |
| 上限 | 索引は5,000件または2MBまで（moltbook 設計の上限を継承） |

## 8. 安全原則（moltbook 設計から継承）

1. フック入口ではネットワークに出ない。外部との送受信は裏プロセス（flush / 索引の取り直し）に限る。
2. フックはどんな失敗でも何も出さずに終了コード0で終える（Copilot の postToolUseFailure にヒントを足すときだけ、仕様どおり終了コード2を返す。moltbook フックの例外を継承）。
3. 処理時間の予算は300ミリ秒（プロセス起動を含む）。超えたら何も出さずに終える。
4. 会話を止めるのは turn_stop の block パターンだけとし、block の指示を受けた振り返りのターンでは再度 block しない（`stop_hook_active` 相当の再入防止）。
5. 書き込みの前には、書き先スキルの秘密情報ゲートを通す（moltbook は privacy_gate、obsidian は vault.py の秘密情報検査）。フック基盤側でも、出来事の控えに秘密情報らしい文字列を残さない。
6. フックの実行系は標準ライブラリのみで動く。外部スキルのコードを実行系に取り込まない（§6.4）。
7. フックは利用者の設定を「印付きの項目だけ」足し引きし、他の項目には触らない（§9.2）。

## 9. 簡単な設定

### 9.1 CLI

ツール名は未決（§11）だが、CLI の形は次のとおりとする。既存インストーラ（retro_install.py / hook_install.py）の install / uninstall / doctor を一般化する。

| コマンド | 役割 |
|---|---|
| `init` | プロファイルの雛形を作り、使うエージェントを選ばせる |
| `list` | 利用可能なパックと、有効／無効、対象スキルの導入状態を一覧する |
| `enable <pack>` / `disable <pack>` | パック単位で有効・無効を切り替える（プロファイルに記録し、フック設定を再生成する） |
| `install` | プロファイルに従い、スキル配置とフック設定の書き込みを行う |
| `update` | 外部スキルの手動経路の写しを取り直す（§6.2） |
| `doctor` | フックの有無、スキルの導入と版、索引の鮮度、送り残し、設定のずれを1行ずつ表示する |
| `uninstall` | 印付きフックと配置した写しだけを戻す。控え・索引・送り残しは残す |

### 9.2 インストーラ（印付き追記方式の一般化）

- 既存2インストーラの方式をそのまま一般化する：フックのコマンドに本ツールのディスパッチャ（`hook_dispatch.py`）を含むものを「印」とし、追記・点検・除去はこの印だけを見る。何度実行しても重複しない。
- 置き先はクライアント別アダプタが吸収する：Copilot はプラグイン（hooks.json＋plugin.json＋手元マーケットプレイス）、Kiro v2 は既定エージェントへの追記（組み込み既定なら専用エージェントを作成し `chat.defaultAgent` を切り替え、元の値を記録）、Kiro v3 はグローバルフック（`~/.kiro/hooks/`）、Claude Code は `~/.claude/settings.json` の hooks への追記。
- ユーザー単位の `~/.copilot/hooks/` には置かない（二重に動いて出来事を二度数える事故を避ける。moltbook 設計 §9.4 の注意を継承）。
- 置いたもの・書き換えたものは状態フォルダの `install.json` に記録し、uninstall はそれだけを戻す。利用者が後から足した設定を消さないため、控え（バックアップ）を丸ごと書き戻すことはしない。

### 9.3 プロファイル（利用者の設定ファイル）

好み・環境・エージェントへの適合は、利用者ごとのプロファイル1ファイルに集約する。

| 項目 | 内容 |
|---|---|
| clients | 対象エージェント（copilot / kiro-v2 / kiro-v3 / claude）と、各エージェントの置き場所の上書き |
| packs | パックごとの有効／無効と、モード（active / quiet）。quiet では record と hint のみ行い、invoke を出さない |
| thresholds | パックの rules の上書き（キーワード追加、上限、しきい値） |
| env | 環境依存のパス（Vault の場所、スキル置き場、状態フォルダ） |
| external | 外部スキルの取得元と固定 ref（§6.1） |

- 形式は JSON を基本とする（実行系が標準ライブラリだけで読めるため）。置き場所は状態フォルダ配下とし、リポジトリには含めない。
- プロファイルが無い／壊れている場合は、フックは何もせず exit 0 とし、doctor だけが異常を表示する。

## 10. 既存資産との関係・移行と共存

| 対象 | 方針 |
|---|---|
| moltbook_hook.py / obsidian_hook.py | **Phase 1 はラップ**：ディスパッチャがイベントを受け、既存フックスクリプトを従来どおりの入口（両方に start / prompt / tool / stop、moltbook のみ end）で呼ぶ。既存の印（`moltbook_hook.py` / `obsidian_hook.py` を含むフック）は本ツールの印と別なので、移行期間中はどちらか一方だけを有効にするよう doctor が二重登録を警告する |
| 既存インストーラ2本 | 本ツールの install に取り込み、長期的には本ツールへ寄せる。既存の install.json の記録形式は引き継ぐ |
| goalie の preToolUse フック | ガード型として共存。本ツールのフック設定生成では触らない。将来、ガード型パックとして同じ定義形式で表せるかは未決事項 |
| agent-loop のフック | セッションローカル注入で利用者設定を変えないため、干渉しない。対象外として共存 |
| common.instructions.md のターン終了手順 | **置き換えない**。指示ベースの手順は「何を残す価値があるか」という意味的な判断を担い、フックは「いつ・何が起きたか」の決定的な拾い方を担う。ltm パックを設計する際は、この手順との二重発動を避けることが前提になる |
| 公式 obsidian-skills | 導入・更新の対象（§6）。本ツールは内容を改変しない。旧版の退避はスキルフォルダの外に置く（§6.2） |
| obsidian-use（スキル本体） | **決定**（§5.3）：公式スキルを書式の正本とし、重複する references 5本は削除して公式スキルへの参照に切り替える。obsidian-use は実行コード（vault.py）と wiki 運用に特化した薄いスキルとして残す |

## 11. 未決事項

1. **ツール名**：候補は §12。`tools/` 配下の名前と CLI 名を決める。
2. **ディスパッチャへの吸収時期**：Phase 1 は既存フックのラップで始めるが、共通化したディスパッチャへいつ・どこまで吸収するか（出来事ファイルの形式統一を含む）。
3. ~~**obsidian-use の書式リファレンスと公式スキルの役割分担**~~：**決定済み**（§5.3）。公式スキルを書式の正本とし、重複する references 5本（obsidian-markdown / obsidian-bases / json-canvas / obsidian-cli / defuddle）は削除して SKILL.md から公式スキルへの参照に切り替える。obsidian-use には実行コード（vault.py）、wiki 手順、markitdown 変換パイプライン、フック一式を残す。
4. **Kiro v3 の Stop の block 可否**、**Copilot アプリで agentStop の block が CLI と同じに動くか**：moltbook 設計でも確認項目として残っている未検証事項。本ツールでも実機確認が要る。
5. **Codex / Cursor への対応**：フックの有無と注入方法が未確認（agent-loop 設計では Cursor は「セッションローカルな注入方法が確認できない」として対象外）。共通スキルフォルダ経由のスキル配置だけ先に対応し、フックは確認が取れてからとするか。
6. **プロファイルの形式と置き場所の最終形**：JSON 前提だが、connections.yaml 等の既存の設定解決との統合は未検討。
7. **ltm パックの発動設計**：common.instructions.md の手順との役割分担（フックは recall ヒントの提示だけにし、save は手順に任せる案を含む）。
8. **ガード型パック**：goalie の preToolUse のような「止める」フックを同じ定義形式で扱うか。

## 12. ツール名の候補

| 候補 | 意味合い | 備考 |
|---|---|---|
| **hookpack**（推奨） | フックを「パック」単位で配る・切り替える、という中心概念そのまま | CLI 名・フォルダ名（`tools/hookpack/`）として短く、既存の tools 名とも衝突しない |
| hookctl | 制御（control）の道具という印象 | パックの概念が見えにくい |
| hookwright | フック職人。作り込む道具の印象 | やや長い |
| skillhooks | スキルとフックの関係は明快 | 「カスタマイズ／設定」の含みが弱い |

推奨は **hookpack**。本書では仮にこの名で CLI・フォルダを表記する（確定は未決事項1）。

## 13. ファイル配置案

```
tools/hookpack/
hookpack.py # CLI（init / list / enable / disable / install / update / doctor / uninstall）
runtime/
hook_dispatch.py # フック実行系（標準ライブラリのみの1ファイル。各エージェントの置き場へ写して使う）
packs/
obsidian.pack.json # 公式 obsidian-skills を対象とするパック定義
moltbook.pack.json # 既存 moltbook_hook.py をラップするパック定義
ltm.pack.json # Phase 2
adapters/ # クライアント別の生成規則（イベント対応表・置き先）をデータとして持つ
tests/
.github/skills/moltbook-use/hooks/pack.json # スキル同梱パックの例（移行時に追加）
.github/skills/obsidian-use/hooks/pack.json # 同上
```

- 状態（プロファイル、install.json、出来事の控え、索引の写し、送り残し）は利用者の状態フォルダに置き、リポジトリには含めない。既存フックの状態（`.moltbook/` 等）は移行期間中そのまま使う。

## 14. 段階導入

| Phase | 内容 |
|---|---|
| Phase 1 | クライアントは Copilot と Kiro（v2 / v3）。パックは obsidian と moltbook の2つで、いずれも既存フックスクリプトのラップ＋プロファイルでの有効／無効と quiet モード。外部スキル機構は obsidian-skills の導入・更新（配置変換と update / doctor）に絞って実装する。Claude Code は obsidian の hook_install.py に実績があるため、アダプタだけ先行して含めるかは実装時に判断する |
| Phase 2 | Claude Code の一般化、ltm パック（recall ヒントのみから）、外部スキルの更新チェックの定期化（doctor の警告を起点）、ディスパッチャへの吸収（出来事ファイルの形式統一） |
| Phase 3 | Codex / Cursor のフック確認と対応、ガード型パックの検討、設定 UI（Space 等）の検討 |

## 15. テスト計画

既存の `test_retro_install.py` / `test_hook_install.py` の流儀に合わせる。

| 対象 | テスト |
|---|---|
| アダプタ生成 | 正規化定義から各クライアントの設定（Copilot の hooks.json、Kiro のエージェント JSON / グローバルフック、Claude の settings.json）を生成し、期待ファイルと一致すること。イベント対応表の欠けを検出すること |
| インストーラ | install を2回実行しても印付きフックが重複しないこと。uninstall で印付きだけが消え、利用者の既存フックが残ること。既存フック（moltbook / obsidian の印）との二重登録を doctor が警告すること |
| ディスパッチャ | 出来事の記録（上限・160字切り・TTL 掃除）、条件の一致／不一致、hint の上限（3行）と無出力の保証、invoke の再入防止と回数上限、quiet モードで invoke が出ないこと |
| 失敗時の無言 | プロファイル欠落・JSON 破損・索引欠落・書き先フォルダ不在のいずれでも、出力なし・終了コード0で終えること |
| 外部スキル | 固定 ref での取得と配置変換、update での差分提示、instructions only でない場合の警告、未導入スキルのパックで invoke が出ないこと |
| プロファイル | 上書き（thresholds）が rules の既定値に正しく重なること。壊れたプロファイルで doctor だけが異常を表示すること |

## 参考資料

- [`docs/designs/moltbook-retro-design.md`](../designs/moltbook-retro-design.md)：フックの出来事・指示・索引・点数の設計正典。本書の安全原則と数値（300ミリ秒、160字、20件、7日、5,000件／2MB）の出典
- `.github/skills/obsidian-use/references/memo-hooks.md`：OBSIDIAN NOTE の仕様と、moltbook フックとの違い・共存の取り決め
- [`docs/plans/2026-08-12-agent-loop-turn-completion-hooks-design.md`](./2026-08-12-agent-loop-turn-completion-hooks-design.md)：セッションローカル注入という別方式の設計（共存の前提）
- `.github/instructions/common.instructions.md`「セッション中のターン終了時の手順」：指示ベース発動経路の正典
- Zenn：メモを自分で探すな。Hermes AgentはObsidianを記憶として読む（bundled obsidian skill とノートの書き方）
- Zenn：Obsidian公式プラグイン（obsidian-skills）を入れたら、全AIエージェントに同じ指摘をくり返さなくなった（公式スキルの導入経路と更新追随の差）
- GitHub：`obsidianmd/obsidian-skills`（公式スキル7本、instructions only）
