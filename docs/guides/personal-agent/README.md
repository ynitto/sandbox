# パーソナルエージェント

[構成図（draw.io）](personal-agent.drawio) · [構成図（PNG）](personal-agent.png) · [Obsidian 配線図（draw.io）](obsidian-wiring.drawio) · [Obsidian 配線図（PNG）](obsidian-wiring.png) · [Obsidian 時系列図（draw.io）](obsidian-swimlane.drawio) · [Obsidian 時系列図（PNG）](obsidian-swimlane.png) · [Dagu 設定例](../../../tools/goalie/dags/agent-cycle.example.yaml) · [Obsidian フロントエンド](obsidian-frontend.md)

ローカル PC の goalie は、Teams から SharePoint の同期フォルダへ届く依頼と、Obsidian の Vault に書かれた依頼・相談を受け付け、Discovery で次の仕事も自律的に提案する。Copilot が起動するフォルダセッションで作業し、資料・レポートは成果物フォルダに置く。Dagu と Power Automate で依頼の結果を Teams へ返し、開発が必要な仕事では GitLab を使う。

## 導入と更新

リポジトリのルートで、端末から `python tools/goalie/install.py` を実行します。オプションはありません。端末でない（標準入力が端末でない）場合は、何もせずに終わります。

```text
導入・更新する内容
  1. 基準フォルダ: C:/work（前回）
  2. 外部スキル: drawio、playwright-cli、defuddle、graphify、obsidian-markdown、obsidian-bases、json-canvas、obsidian-cli、obsidian-headless、knap、yomiyasu、caveman
  3. リポジトリ内スキル: 自動 8個、追加 agentic-search、grill-with-docs、commit-pr-writer、doc-drift-detector、tacit-knowledge
  スキルの導入・更新先　C:\Users\you\.copilot\skills（配布ファイルは置き換え、設定値は保持）
  playwright-cli、graphify は CLI も導入・更新します（npm / PyPI）。
Enter: この内容で導入 / 番号: 変更 / c: 変わる内容を見る（変更なし） / q: 中止 >
```

goalie と change-watch は、基準フォルダの配下（`tools/goalie/`、`tools/change-watch/`）に置きます。基準フォルダの既定は、前回の場所、なければ Linux では `~/work`、Windows では `C:/work` です。`c` は書き込みや配布元への照会を行いません。

- **初回と、リポジトリや基準フォルダを変えたとき**は、続けて[初期設定ウィザード](#初期設定ウィザード)を開きます。
- **更新のとき**は、前回の設定のまま、定期実行の設定やプロンプトを新しい版に合わせて作り直します。結果は `setup-report.md` に残ります。手編集したファイルは残し、新しい内容を `.new` などの別ファイルに出します。

**既定で25個のスキルを導入し、再実行時に更新します。** Copilot は `~/.copilot/skills/` に入れます。`KIRO_HOME` が設定されている場合はその配下の `skills/`、それ以外で `~/.kiro/` または PATH 上の `kiro-cli`・`kiro` を検出した場合は `~/.kiro/skills/` にも同じものを入れます。

| 取得元 | 対象 |
|---|---|
| リポジトリ内の標準8個 | `persona-use`、`ltm-use`、`wiki-use`、`statemachine-use`、`gitlab-idd`、`obsidian-use`、`git-skill-manager`、`skill-selector` |
| リポジトリ内の補助5個 | `agentic-search`、`grill-with-docs`、`commit-pr-writer`、`doc-drift-detector`、`tacit-knowledge` |
| 外部の5個 | `drawio`、`yomiyasu`、`caveman`、`playwright-cli`、`graphify` |
| Obsidian 公式7個 | `obsidian-markdown`、`obsidian-bases`、`json-canvas`、`obsidian-cli`、`obsidian-headless`、`defuddle`、`knap` |

「外部スキル」と「リポジトリ内スキル」では番号をカンマで区切って複数選べます。選択は次回も使います。外しても導入済みのスキルは削除しません。

- `obsidian-use` などリポジトリ内のスキルは手元の `.github/skills/` に合わせます。最新のリポジトリを取得してから実行してください。
- [外部スキルのインストーラー](../../../tools/skill-installer/README.md)は配布元の版と照合します。`playwright-cli` は npm、`graphify` は PyPI から CLI も導入・更新します。draw.io Desktop は別途導入してください。
- Obsidian 公式7個は「外部スキル」でのみ扱い、公式の [obsidianmd/obsidian-skills](https://github.com/obsidianmd/obsidian-skills) から取得します。オフラインでは「外部スキル」で `0` を入力すると、公式7個を含む外部スキルの導入・更新をスキップします。
- 配布ファイル（`SKILL.md` やスクリプトなど）は手編集したものも更新対象です。旧版と確認できない内容は `skill-backups/` に控えてから置き換えます。手元だけにある設定ファイルは削除しません。

## 初期設定ウィザード

設定は、配置した goalie で `python <基準フォルダ>/tools/goalie/goalie.py system setup` を端末から実行して変えます。オプションはありません。何をするかも設定値も、すべてウィザードの中で選びます。端末でない場合は、何もせずに終わります。ツールやスキルのファイルは変えません。足りないときや版が合わないときは、`install.py` の実行を案内して止まります。

状態を調べるだけなら、ファイルを変えない [`system doctor`](#ローカル診断と合成-e2e) と [`system drift`](#設定のずれを確かめる) を使います。

起動するとまず、何をするかを聞きます。

```text
何をしますか
  1. 設定する
  2. 設定で変わる内容を見る（変更なし）
  3. 控えの zip から復元する
  4. ハブの .goalie の置き場所を移す・戻す
  5. Wiki の移行・保存先変更
  6. 検査・設定コマンドを承認・登録する
  7. 旧設定・旧経路の点検と削除
  8. 集約Markdownの正規化（BOM・LF・コードフェンス）
番号（Enter: 1、q: 中止） >
```

**8** は集約Markdownの正規化（UTF-8 BOM の除去、改行の LF 統一、コードフェンスの修正）です。指定フォルダ配下を再帰確認し、変換候補・対象外・保留の件数を表示します。取得・集約を停止し、同じアクセス権の場所に控えを取ってから `y` で適用します。投稿メタデータの形式変換は廃止しました。通常設定や定期実行では変換しません。詳細は [集約Markdownの読み取り・運用ガイド](../goalie-posts-guideline.md) を参照してください。

旧版から更新する場合は、`install.py` の前に、リポジトリの `python tools/goalie/goalie.py system setup` を開いて **7** で点検します。最初は読み取りだけです。`doctor` と `drift` の「旧経路点検」行は区分別の件数だけを表示します。詳細画面と控えには実パスや個人設定が含まれるので共有しないでください。

1. 現行の DAG は `agent-cycle.yaml` と `agent-batch.yaml` です。`dagu config` の登録先と記録した配置先、Python・スクリプトの参照先を照合します。稼働し得る旧経路と、未反映の案など残っているだけのものを区別します。旧版の既定のまま今も実行時刻を決めている設定（整理 03:30、候補収集 08:00）は「現行設定として使用中」として表示だけします。前の版のウィザードが書いたままの候補収集（08:00・猶予 6 時間）は、通常設定を再実行すると新しい既定（6・13・20 時）に戻ります。登録先不明、読取不可、リンク、解析できない実行形式は判定不能です。DAG の解析には PyYAML が必要です。
2. アプリに貼った Copilot 自動実行の登録はファイルだけでは確認できません。アプリで実際のコマンドを最新の `system prompt` と照合し、旧プラグインはアプリからアンインストールします。現行 DAG・プロンプト本体の別パス参照は手で直してください。自動診断では登録を取得できない限り判定不能が残ります。稼働し得る経路か判定不能が残る間は更新未完了です。
3. 種別、場所、手編集の有無、影響を見て番号を選びます。Enter は削除なしです。Dagu と Copilot を止め、両方の停止を確認してから `y` を入力します。手編集も選択できます。提示後に変わった対象は保持します。
4. `.goalie/backups/legacy-*.zip` の保存と検証後、選択したものを削除して再診断します。戻す場合は停止中に zip 内の `paths.json` を見て該当ファイルを元の場所へ手動で戻します。設定の控えは全文なので、その後の変更があれば必要なキーだけを戻します。通常の復元メニュー用の zip とは形式が異なります。

**集約マークダウンの設定と CLI の改名（この版から）**: 集約マークダウンの置き場所の設定は `goalie.json` の `intake` から `posts` に、印の台帳は `.goalie/discovery/intake-marks.json` から `posts-marks.json` に名前が変わりました。CLI も `goalie intake …` は `goalie posts …`、`goalie derivatives …` は `goalie system derivatives …` になり、旧コマンドのほか、短縮形の `goalie e2e`（今は `goalie system e2e`）と、`intake_mark.py`・`knowledge_curate.py` などの直接実行も使えません。手で書いた DAG やスクリプトがあれば書き換えてください。

- 通常設定（1）を再実行すると、`intake` を `posts` に移して旧キーを消し、DAG・Copilot プロンプトも新しいコマンドで作り直します。新旧の両方がある場合は、共有を広げない側に寄せます（共有の置き場所は両方にあるものだけ、非共有の置き場所はどちらかにあるものすべて、`sources` は両方で `public` の取得元だけ `public`、呼び名は両方の和、非共有を Copilot に渡す許可は両方で許可しているときだけ）。再実行するまでは同じ寄せ方で読み、旧 `intake` だけのときは置き場所を読みません。
- 7 の点検では、`posts` があるのに旧 `intake` が残っていれば「旧設定のみ削除」として選択削除できます（控え付き）。`posts` が無ければ削除候補にせず、通常設定の再実行を案内します。配置先に残った `intake.py`・`intake_mark.py` は旧モジュールとして選択削除でき、DAG が旧モジュールや旧コマンドを呼んでいれば手で確認する対象に出ます。
- 印の台帳は、通常設定の再実行で新しい台帳が無ければ移します。新旧の両方があれば消さずに 7 で案内します。旧台帳だけが残っている間は印付けを止めます。

6 の「検査・設定コマンドを承認・登録する」では、例外登録（期限・理由付きの名指し承認）の申請の確定と、登録中の例外の確認・取り消しもできます。goalie は LLM が書き込める場所のファイルを実行しません（制限は goalie が実行時に実行する経路だけで、コーディング作業自体は制限しません）。止まった検査は「今日」に件数だけ出て、詳細は Wiki の `private/実行の確認待ち.md` に出ます。ノートのチェックは申請・却下・取り消しで、申請は 6 を端末で開いたときに、対象・区分・コード一式の指紋・許可規則・期限・理由を見て確定します（確定されるのは画面に出した内容そのもので、表示の後に書き換えられていたら登録せずに表示し直します）。確定と例外での実行は、承認台帳と policy を LLM が書けないようにした環境で、人が policy に有効化を書いたときだけできます。書いていない環境でも申請は残せますが、確定も実行もしません（残した申請の却下はできます）。全体を緩めるスイッチはありません。詳しくは [不変条件と、止まった実行の通知・例外登録](../../../tools/goalie/README.md#不変条件と止まった実行の通知例外登録) を参照してください。

6 では、`policy.json` の完了の検査（`done_check`）・登録コマンド（`commands`）と、受け箱の `targets.json` の 1 手ずつの検査（`steps.check`・`hub_steps.check`）・Kiro の `command`・`usage_command`（設定コマンド）の明示登録もします。1 件ずつ、コマンド・起動するフォルダ・打ち切り時間・実行ファイルの実体と指紋・固定する依存一式を見せ、端末で `y` と答えたものだけを承認台帳に登録します（非対話・`--yes` では登録しません。見せた後に内容が変わっていたら登録せずに表示し直します）。**移行の注意**: この版から設定コマンドは登録するまで動きません（完了を認めない・承認を出さない・検査は不合格・Kiro は Copilot へ）。スクリプトは依存一式を作業フォルダの外の専用のフォルダに置き、絶対パスで書いてから登録します。設定コマンドを書き換えるときは、Dagu の定期実行を止めてから書き換え、6 で登録し直してから再開します。詳しくは [設定コマンドの明示登録](../../../tools/goalie/README.md#設定コマンドの明示登録) を参照してください。

本文の `.goalie/obsidian.json` と `.goalie/events.json` は未移行時の例です。移行後はそれぞれ `.goalie/config/obsidian.json` と `.goalie/ledger/events.json` を参照します。`.goalie/today-pilot/` は `.goalie/ledger/today-pilot/`、`.goalie/event-inbox/` は `.goalie/queue/event-inbox/` に移ります。

4 はハブの `.goalie/` に平置きしていた Obsidian・取り込み・出来事一覧・起動まわりのファイルを `config/`・`ledger/`・`queue/` に分けます（移した後に選ぶと元に戻します）。移す前に Dagu の agent-cycle・agent-batch と Copilot の定期実行を止めてください。詳しくは [置き場所を移す](../../../tools/goalie/README.md#ハブの-goalie-の置き場所を移す) を参照してください。

1 と 2 では、設定内容の要約を表示します。Enter で確定、番号で変更、`q` で中止します。確定するまでファイルは変更しません。2 も同じ画面でハブなどを選び、各ステップで何をするか（済・未設定）を表示します。

```text
設定内容
  1. 保存場所: 基準 C:/work、管理 C:/work/hub、成果物 C:/work/artifacts、探索 C:/work、更新元 C:/work/sandbox
  2. Teamsとの受け渡し: C:/Users/you/Example Org/Muse（検出）、試しの依頼 置かない
  3. 自動実行: C:/work/dagu、Copilot 待たない（15 分間隔で起動する場合）
  4. Obsidian: C:/Users/you/MyVault、Wiki llm-wiki
  5. Teams・メールの読み込み: 共有用 1件、非共有用 1件、呼び名なし、共有する取得元：未登録（すべて非共有として扱います）。共有したい取得元は goalie system setup の「Teams・メールの読み込み」で登録してください。このまま保存を確定すると「すべて非共有」として記録され、警告は出なくなります。非共有をCopilotに渡さない
  6. Obsidianに出す機能: 一覧 使う、まとめ 一覧に追随（ON）、今日 表示のみ（取得元 teams-chat・teams-channel・teams-meeting・mail、本人専用ハブ）
  7. 業務係: 使わない
Enter: この内容で設定 / 番号: 変更 / q: 中止 >
```

同期先は OneDrive に登録済みの SharePoint ライブラリから、Dagu の DAG フォルダは `dagu config` から検出します。同期先の候補が複数あって 1 つに決められない場合は、「Teamsとの受け渡し／同期フォルダ」で選びます。
新規設定では基準フォルダの配下の `hub` と `artifacts` を使います。設定したハブの場所はホームの `.goalie-setup.json` に覚え、次回は「保存場所／管理フォルダ」の既定（前回）にします。
「保存場所」で「成果物フォルダ」と「依頼先を探す範囲」（`;` 区切りで複数）を選びます。ハブの `targets.json` に `auto_routing.roots` があるときは、その値を使います（変えるときは `targets.json` を編集します）。「更新元のフォルダ」は、自動更新で取り込む Git の clone です。`install.py` を動かした clone が既定です。自動更新を使わない場合は、未選択のまま進めます。
基準フォルダを変えるときは、`install.py` で変えます。
「自動実行／Copilotの待ち時間」は Copilot 自動実行のプロンプトの待機時間（分）です。15 分間隔で起動するなら `0`（既定）、分単位の指定が通らず 1 時間間隔にするなら `50` を入力します。
「Obsidian／Wikiの置き場所」は vault 内の Wiki フォルダ（既定 `llm-wiki`）です。「Teamsとの受け渡し／試しの依頼を1件置く」は同期先の inbox に疎通確認のダミー依頼を置くかで、選ぶたびに切り替わります（その回だけ有効）。
「自動実行／作業セッションの作成」は、Copilot が依頼を別のセッションへ渡すことを許可します。既定は「許可する」で、ハブの `policy.json` の `tools.allow` に `create_session` を足します。

### 確認画面の使い方

グループ番号を入力し、その中の項目番号を選んで変更します。Enter で一覧に戻り、一覧で Enter を押すと確定します。vault が未選択なら先に選んでください。

| グループ | 項目 |
|---|---|
| 保存場所 | 基準フォルダ、管理フォルダ、成果物フォルダ、依頼先を探す範囲、更新元のフォルダ |
| Teamsとの受け渡し | 同期フォルダ、試しの依頼を1件置く |
| 自動実行 | 定期実行の置き場所、Copilotの待ち時間、作業セッションの作成 |
| Obsidian | 使うvault、Wikiの置き場所 |
| Teams・メールの読み込み | 共有の書き出しフォルダ、非共有の書き出しフォルダ、自分の呼び名、取得元ごとの共有区分、非共有をCopilotに渡す |
| Obsidianに出す機能 | 出来事一覧、ナレッジのまとめ、今日のページ |
| 業務係 | 業務係を使う |

`skill-registry.json` の既存値は保持し、必要な設定の不足分を補います。

共有区分は `teams=public, mail=private` のように全件入力します。`0` は空の登録（`{}`）を保存します。`posts.sources` が未設定、または取得元が未登録なら非共有です。未設定のときは確認画面に警告が出ます。対話で Enter を押して保存を確定すると「すべて非共有」として記録され、警告は出なくなります。明示の空の登録は警告しません（共有の置き場の投稿も非共有で処理し、未登録の注意も出しません）。確認だけ・中止・非対話の実行では設定を書き換えません。形式不正や強制非共有の取得元への `public` 指定は設定エラーです。取得元の名前にチャット・DM・会議を含むものは、表記の違い（`MeetingNotes`、`Teams-DM`、`my_DM` など）にかかわらず非共有に固定します。非共有を Copilot に渡す許可は既定で無効です。まとめは `1` で一覧に追随、`2` で独立して実行、`0` で停止します。

ハブは、ワークスペースでも目標でもなければワークスペースにします（`goalie goal init --workspace` と同じ構成を足し、既存の `policy.json` はそのまま）。ハブが既にワークスペースか目標なら、そのまま使います。読めない目標の `state.json` があるハブはワークスペースにできないため、出来事一覧・提案・候補収集（harvest、既定は 6・13・20 時）は使えず、確認画面にその旨を表示します。

ウィザードは受け箱と振り先の索引を作り、指定した同期先のサブフォルダと成果物フォルダを用意します。
Teams との受け渡し用の同期先を指定すると、ハブの `.copilot-jobs/targets.json` にハブ自身を `hub`（`mode: result`）として登録し、`default` が未設定なら `hub` を設定します。新規設定でも既存環境の再設定でも対象です。同名や同じ作業先の既存設定と明示した既定値は保持します（同じハブの `hub` で mode が未指定の場合は不足分だけ補います）。同期先が仮置きの場合は Teams 用の宛先を追加しません。
Dagu YAML と Copilot 自動実行用のプロンプトを生成します。業務係の雛形は、「業務係／業務係を使う」でワークスペースを選ぶと作成します。ダミー依頼は、「Teamsとの受け渡し／試しの依頼を1件置く」で「置く」を選ぶと同期 inbox に置きます。
Dagu YAML は `tools/goalie/dags/` の `agent-cycle.example.yaml`（毎分の受付と [`goalie run`](../../../tools/goalie/README.md#毎分まとめて動かすgoalie-run)）と `agent-batch.example.yaml`（毎分の `goalie batch`）から生成する 2 本です。印付け・候補収集（harvest、既定は 6・13・20 時）は、ウィザードがハブの `.goalie/config/goalie.json` に書き、`goalie batch` が番を決めて 1 件ずつ動かします。以前のウィザードが作った `goalie-harvest.yaml`・`intake-adapters.yaml`・`intake-mark.yaml`・`intake-archive.yaml`・`intake-teams.yaml`・`intake-crawler.yaml` が残っている場合、通常設定では消さず、開始メニューの「旧設定・旧経路の点検と削除」へ案内します。
権限と作法のフックは goalie の配布物に含まれます。

検出した DAG フォルダに YAML を置くのは、確認画面で確定し、同期先が決まり、change-watch 設定に未確認の差分がない場合だけです。それ以外は `<基準フォルダ>/dagu` に保存します。
確認画面で指定した同期先がまだ存在しない場合、フォルダは作りません。OneDrive で同期してから再実行します。

画面にはステップごとの結果と、対処が必要なことだけを表示します。最後に `doctor` と `e2e` を実行し、人が行う作業を「残りの作業」に並べます。手順の全文は `setup-report.md` にあります。Windows と macOS の端末では、Copilot 自動実行のプロンプトをクリップボードにコピーします。
確認（2）では `doctor` と `e2e` を実行しません。

ナレッジ設定では、Obsidian アプリの `obsidian.json` から存在する vault を自動検出します。設定ファイルの場所は Windows では `%APPDATA%/obsidian/obsidian.json`、macOS では `~/Library/Application Support/obsidian/obsidian.json`、Linux では `~/.config/obsidian/obsidian.json` です。
Obsidian の vault は必ず使います。「Obsidian／使うvault」で vault を番号かパスで選びます。選んだ内容は次回も使います。既定は開いている vault、開いているものがなければ一覧の先頭です。vault が見つからなければ「未選択」と表示し、選ぶまで Enter では進みません。

導入先の `skill-registry.json` に接続設定を補い、未設定の `persona-use`・`ltm-use`・`wiki-use` に Obsidian backend を設定します。
書き込み先は既定で vault 内の `llm-wiki/` です。「Obsidian／Wikiの置き場所」で新規設定の相対パスを指定でき、種類別フォルダは不足分だけ作成します。persona の既定の保存先は `llm-wiki/private/persona/`、個人用の長期記憶は `llm-wiki/memory/` です。どちらも Git 非共有です。
既存の設定値は保持するため、旧フォルダ方式から切り替える場合はウィザード開始メニューの「Wiki の移行・保存先変更」を使います。データをコピー・照合した後で設定を切り替えます。

Git 非共有は `Obsidian Sync` や他のクラウド同期からの除外を意味しません。社内資料を移行する前に、業務用 Vault と許可された同期先であることを確認してください。

提案の同期と harvest は、ハブがワークスペースか、有効な `state.json` を持つ目標の場合に動きます（`goalie run` がハブを見て決めます）。
業務係の新しいポリシーには、索引で見つかった関連スキルの参照先と、`auto_routing.statemachines` と共通の定型業務の参照先・公開先が入ります。既定は業務係直下の `.statemachine/`（業務係未指定なら `routines/.statemachine/`）です。
ウィザードが `engine_switch` を新規追加するときは `force_copilot: true` を設定します。Kiro を使う場合は下記の手順で有効にします。
[集約マークダウン](../../../tools/goalie/README.md#集約マークダウンの読み込み)の置き場所は、「Teams・メールの読み込み」の「共有の書き出しフォルダ」「非共有の書き出しフォルダ」で指定します。どちらも `;` 区切りで複数指定でき、`0` で空にします。共有と非共有の置き場所は重ねられません。goalie は置き場所を読むだけで、原文を作成・変更しません。非共有の置き場所には、全件を Git から外す `.gitignore` を置きます。
「Teams・メールの読み込み／自分の呼び名」に表示名やメンション名をカンマ区切りで入力します。書き出しフォルダと呼び名の両方があると、`goalie batch` の印付けの段（`marking`）が既定5分ごとに印付けを行います（間隔は `schedule.marking` で変えられます）。ワークスペースまたは目標のハブに policy.json があり、呼び名があるか一覧が有効なら、収集元 `posts` を有効にします。手動で停止した `discovery.enabled` と `posts.enabled` は保持します。
以前の設定（取り込み先、Teams の生データ・メールのフォルダ、原文の保管、生データの退避）は引き継ぎません。置き場所を選び直してください。Teams やメールを集約マークダウンに書き出すのは、goalie の外の収集の仕組みの役目です。
以前の設定を使っている場合は、同じハブで初期設定ウィザードを再実行してください。出来事一覧と投稿収集の旧キーを移行します。新旧の設定が両方ある場合は停止指定を優先します。共有範囲は変わりません。旧名 `feed`（設定キー・台帳・`agent/feed/`）も、同じ再実行で `events` に移します。両方ある台帳やフォルダは上書きせず止めます。手順は [goalie の README](../../../tools/goalie/README.md#出来事一覧で出来事を選んで提案を作る) を見てください。

「Obsidianに出す機能／出来事一覧」で[出来事一覧](../../../tools/goalie/README.md#出来事一覧で出来事を選んで提案を作る)を選びます。`1` は使い、候補収集（既定は 6・13・20 時）から投稿を外します。`0` は使いません。前回の選択がなければ `1`（使う）です。以前の「比べる」（`compare`）は「使う」として扱います。ウィザードはハブの `.goalie/obsidian.json` の `events.events` と `policy.json` の `discovery.collectors.posts.harvest` を書き、`on` では `posts.enabled` と `discovery.enabled` をそれぞれ未設定のときだけ `true` にします（`policy.json` が無いときも `events.events` は書きます）。ハブがワークスペースまたは目標の場合に限ります。出来事ノートは毎分の `goalie run` の vault の段が作り、選んだ出来事の下書きはハブを作業先とする Copilot セッションが書くため、ほかに足す DAG はありません。
一覧を止めると振り分けも停止し、キーワードと判定台帳は残ります。`knowledge_digest.enabled` は未指定なら一覧の振り分けに追随し、`true` なら一覧が停止中でも独立して動き、`false` なら停止します。止めている間は、受け箱に残っている振り分けの依頼も取り出さず、消さずに残します（再開すると続きから扱います）。ウィザードを再実行していない古い設定でも同じです。確認画面の「まとめ」の ON・OFF は、この実際に動くかどうかを表示します。
「Obsidianに出す機能／今日のページ」は[今日](#今日)の設定です。`1` で表示のみ、`2` で Copilot への配信あり、`0` で停止します。`2` は配信する取得元と本人専用ハブであることを示し、確認してから設定します。選び直さない再実行では今の値（手で書いた取得元などを含む）を変えません。ただし、保存済みの取得元が以前の既定 `teams` と `mail` ちょうどのときだけ、実名の `teams-chat`・`teams-channel`・`teams-meeting`・`mail` に合わせます。Copilot への配信ありで保存している場合は、配信する対象が広がるため自動では合わせません。`2` を選び直し、表示された取得元を確認したときに合わせます。ここに取得元を足しても、共有の許可にはなりません。
ハブがワークスペースの場合は、既存のハブのポリシーに業務係の参照先が未設定なら補います。
既存の振り先の手動設定を保持し、生成したファイルは、手編集がなければ再実行時に新しい内容へ更新します。手編集があるファイルと、ウィザードの記録がないファイルは残し、差分を `agent-cycle.yaml.new` などの別ファイルへ保存します。
同じハブを指定して再実行すると `.copilot-jobs/setup-state.json` から再開でき、チェックリストは `setup-report.md` に残ります。
生成物と手元のファイルの違いは `goalie.py system drift`、設定一式の控えと復元は `goalie.py system backup` と `goalie.py system restore`、待ち行列と対応が必要な依頼は `goalie.py system jobs show --format html` で扱います（[設定のずれを確かめる](#設定のずれを確かめる)、[設定の控えと復元](#設定の控えと復元)、[状態ページ](#状態ページ)）。

SharePoint ライブラリの作成と OneDrive 同期、Dagu への登録、Copilot 自動実行への貼り付け、
Power Automate のフロー作成と許可リスト、Discovery の権限と収集元は、表示される手順に沿って設定します。
同期先を指定しなかった場合は、実際の同期先を指定して YAML を作り直してから Dagu に登録します。

### 手動設定・手動操作の一覧

[構成図](personal-agent.png)の「手動」バッジと対応します。印のないものは `install.py` かウィザードが用意するか、自動で動きます。パスはウィザードの既定値です。

| どこ | 何を | ウィザード / 手動 |
|---|---|---|
| SharePoint | ライブラリ作成、OneDrive 同期（同期フォルダ配下に `inbox/`・`proposal-inbox/`・`outbox/`） | 手動（フォルダ自体はウィザードが用意） |
| Power Automate | フロー作成、許可リスト | 手動 |
| Obsidian アプリ | プラグイン（QuickAdd・Templater・Tasks、Meta Bind は任意）の導入・有効化 | 手動（設定のマージはウィザード） |
| Dagu | `agent-cycle.yaml` / `agent-batch.yaml` の登録、常駐起動 | 手動（YAML 生成はウィザード） |
| Teams・メールの書き出し | goalie の外の収集の仕組みが、「Teams・メールの読み込み」の「共有の書き出しフォルダ」「非共有の書き出しフォルダ」で指定した置き場所へ集約マークダウンを置く | 手動 |
| github copilot 定期実行 | 15 分 CRON の設定、プロンプトの貼り付け | 手動（プロンプト生成はウィザード） |
| Kiro CLI | 有効化（既定は Copilot 固定） | 手動 |
| `policy.json`・`targets.json` の設定コマンド | 完了の検査・登録コマンド・1 手ずつの検査・Kiro のコマンドを書き、ウィザードの 6 で 1 件ずつ明示登録（書き換えたら登録し直す） | 手動（登録の画面と承認台帳への記録はウィザード） |
| 今日 | `agent/today.md` での人の OK | 手動（候補作り、Copilot への受け渡し、結果の取り込み、投稿の版の照合、ノート更新は自動。記録はハブの `.goalie/today-pilot/`） |

ウィザードが既定で置くもの: ハブ `C:/work/hub` 配下の `.goalie/config/goalie.json`（設定）・`.goalie/`（台帳・記録）・`.copilot-jobs/`（受け箱）、Vault 配下の `agent/`・`agent/today.md`・`llm-wiki/`、成果物 `C:/work/artifacts`。

## 集約マークダウンの読み込み

goalie の外の収集の仕組みが書いた集約マークダウンを、goalie が読むだけの入口です。依頼 JSON の同期先とは別です。置き場所はハブの `.goalie/config/goalie.json` の `posts.public`（共有）と `posts.private`（非共有）に絶対パスで書きます（ウィザードの「Teams・メールの読み込み」の「共有の書き出しフォルダ」「非共有の書き出しフォルダ」）。goalie は原文を作成・変更・移動しません。形式は [集約マークダウンの形式](../../../tools/goalie/README.md#集約マークダウンの形式) を参照してください。

1 ファイルに 1 スレッドの複数の投稿を書いても、1 投稿ずつ書いてもかまいません。配下のフォルダ名と深さは自由です。goalie は `source:scope:id`（ファイルの `source`・`scope` と投稿の `id`。各欄の `%`・`:` は `%25`・`%3A` に置き換えます）で同じ投稿を見分けるため、移動・改名しても重複しません。ID の無い投稿は読まずに警告します（goalie が ID を振ることはありません）。

共有になりうるのは、`posts.sources` に `public` で登録したソース（例 `{"teams": "public"}`）だけです。登録していないソースは、共有の置き場所にあっても非共有として読みます。`private` で登録したソースが共有の置き場所にあれば、読まずに警告します。Teams のチャット・DM・会議は、設定にかかわらず常に非共有です（共有の置き場所にあれば読まずに警告します）。`sources` が未設定なら非共有として扱い、確認画面と診断に警告を出します。対話で保存を確定すると「すべて非共有」として記録します。明示の空の登録は警告しません（共有の置き場の投稿も非共有で処理し、未登録の注意も出しません）。形式不正や強制非共有の取得元への `public` 指定は設定エラーです。共有にするのは本人が明示的に `public` で登録したときだけです（ウィザードの再実行で自動登録しません）。
[Discovery の投稿収集](../../../tools/goalie/README.md#集約マークダウンの読み込み)を有効にすると、未完了の投稿から期限が 3 日以内のもの（超過を含む）、自分の担当、返信待ちを拾います。既定では無効です。

非共有の内容を表示する Vault とハブは共有せず、同期対象から外してください。非共有の投稿は `posts.allow_private_copilot` が `true` のときだけ Copilot に渡します。未設定は渡しません（対話の初期設定で保存を確定すると `true` を記録します）。

担当・期限・返信待ちの印がない投稿のうち、共有分と非共有分（渡さない設定にしたときを除く）は、[候補作成バッチ](../../../tools/goalie/README.md#候補作成バッチcopilot-で印を付ける)が Copilot に本文を読ませて印を付けます。印は集約マークダウンには書かず、ハブの台帳（`.goalie/discovery/posts-marks.json`）に本文のハッシュと一緒に残します。印の付いた投稿を harvest が拾い、cycle を経て Obsidian の `agent/ideas` に判定待ちの提案ノートとして並びます（[構成図](personal-agent.png)の `batch → 印付け` と `run → vault`）。集約マークダウンに書かれた値が優先で、同じ本文は二度判定しません。印の台帳（`.goalie/discovery/posts-marks.json`）は現行版（version 2）だけを受け付けます（改名前の `intake-marks.json` は[初期設定ウィザード](#初期設定ウィザード)の再実行で移します）。中身が旧版の台帳が残っていると印付けがエラーで止まるので、受け箱に未完了の印付け依頼が無いことを確かめてから台帳ファイルを消してください。消した後は印が付き直します。

[出来事一覧](../../../tools/goalie/README.md#出来事一覧で出来事を選んで提案を作る)は、出来事をすぐ出来事一覧に出して方向性だけ添え、人が選んだ出来事にだけハブの Copilot で提案を作ります。ウィザードの「Obsidianに出す機能／出来事一覧」の既定は「使う」です。手で切り替えるときは、ハブの `.goalie/obsidian.json` の `events.events`、`policy.json` の `discovery.collectors.posts.harvest`、`goalie.json` の `event_triage.enabled` を合わせて変更します。[Obsidian 時系列図](obsidian-swimlane.png)の（5）を参照。[出来事一覧起点の提案の設計](../../plans/2026-12-19-goalie-feed-first-proposal-design.md)

共有の集約マークダウンはリンク用に Vault 内の Wiki と重ならない場所に置けます。非共有の原文は Vault・同期・検索索引の外に置くことを推奨します。goalie は原文を写しません。

### ナレッジのまとめ

集約マークダウン（過去分を含む）から話題を見つけ、Wiki フォルダ（既定 `llm-wiki`）の `digest/` に話題ごとのまとめノートを少しずつ作り・更新します。非共有の投稿は別の話題として `private/digest/` にだけ書き、共有のまとめには本文・題・ID を出しません。Git の除外を確かめられないときは非共有のまとめを書きません。`agent/` のノートとも、wiki-use の `atom/`・`topic/` とも別です。

- 共有のまとめは Wiki の検索（`wiki-use`）に出ます。非共有のまとめは出ません。整理済みの件数、残り、最後に動いた時刻を「今日」と `goalie system doctor` に出し、24 時間動いていなければ警告します。
- 出来事一覧の振り分けと同じ回（既定 15 分ごと）に動きます。1 回に扱うのは既定で 5 話題・100 投稿までで、残りは次の回に続けます。モデルは新しく呼びません（振り分けの要約があれば載せます）。まとめ済みの投稿も、内容が変われば再びまとめ直し、話題に投稿が加われば話題ごと作り直します。話題が決まらない投稿は、同じ話題の投稿が増えるまで待って毎回見直します。
- `knowledge_digest.enabled` は未指定なら一覧の振り分けに追随し、`true` なら一覧が停止中でも独立して動き、`false` なら新しいまとめの生成を停止します。振り分けが失敗・ロック中でも、同じ回にまとめは動きます。生成を止めても、投稿が削除・非共有に変わったときの共有まとめの撤回は、出典の棚卸しが続けます。退避できない間は共有側を消さずに確認待ちにし、同期済みの過去分は回収できません。
- goalie が書き換えるのは区切り（`%% goalie:begin %%`〜`%% goalie:end %%`）の間だけで、外側の手書きは残します。ただし共有範囲が縮むときは原本を非共有の退避先に確保し、新しい共有のまとめは残った公開出典だけから作るため、外側の手書きや独自の欄は公開側に継承しません（退避先に残ります）。区切りの中を手で変えた話題は更新を保留します。
- 投稿が `deleted: true` になったときや非共有に変わったときは、上限も区切りの中の手書きによる保留も待たずに共有のまとめから外します。手書きを含みうるノートを外す前には、原本を非共有の退避先に確保します。退避できない間は共有のまとめを外さずに保留するので、その間は共有側に旧い内容が残ります（結果に表示されます）。

[設計](../../plans/2026-12-25-goalie-knowledge-intake-design.md#ナレッジのまとめllm-wiki2026-12-26-追加)

### ナレッジの再編

話題ごとのまとめに続けて、Copilot が投稿を読み、あとで引けるページに組み直します。1 ページは 1 つの問いに答えます。

| 種類 | 答える問い |
|---|---|
| 案件 | いまどうなっていて、なぜそう決めたか |
| 対処 | この問題が起きたらどうするか |
| 決まりごと | 何を守ればよいか |
| 人と役割 | 誰に聞けばよいか |

1. 最初の 3 日は 1 日 10 束だけ読みます。「今日」の「覚えたこと」か `digest/ナレッジの一覧.md` から、できたページを見てください。
2. 間違った行は、消すか `~~取り消し線~~` を引きます。同じ投稿からは作り直しません。
3. よければ `goalie knowledge pages --dir <ハブ> --start` で過去分の続きを始めます。1 日 6 回ずつ進み、残りの件数とおよその日数を「今日」に出します。始めるまでも新着は読みます。

「どちらが正しいですか」と出たときは、リンク先で正しくない方の行を消してください。消すまで残ります。非共有の投稿から作ったページは `private/digest/` に分け、「今日」には件数だけを出します。止めるときは `goalie.json` の `knowledge_pages.enabled` を `false` にします。[詳しい動き](../../../tools/goalie/README.md)

### ナレッジの整理

Wiki（wiki-use の `atom/`・`topic/`）の整理と、長期記憶（ltm-use の `memory/`）からナレッジへ切り出せそうな記憶を、少しずつ見て提案ノートにします。取り消せる追加は自動で反映し、定型修正はまとめて承認します。内容や共有範囲の判断が必要な案は個別に確認し、承認後も手作業で反映します。元の記憶・原文・まとめは変更しません。

- 既定で有効です。`.goalie/config/goalie.json` に `"knowledge_curate": {"enabled": false}` を書くと、探索・新規提案・回答処理・自動反映と承認済みの反映を止めます。既存の共有提案や反映済みの共有行の撤回・監査は、全体の最小間隔が長くても 15 分ごとに続けます。ウィザードは案内だけを出し、再実行してもこの設定を変更しません。
- 一度見たページと記憶も、永久には対象から外しません（繰り返し見ると新しい発見があるため）。
  - 前回見てから既定で 30 日（`recheck_days`）たつと「再訪待ち」になり、もう一度見ます。
  - 版が同じでも、`index.md` への載り方・リンク先のページ・`SCHEMA.md` のタグ分類・同じ題や本文のページが変わってそのページの見立てが変わるときは、期限を待たずに見ます。記憶は、同じ題のページが現れた・変わったときに見ます。
  - 再訪して同じ案になれば、提案は増やしません。却下した案と期限切れの案は、対象や所見の詳細が変わるまで出し直しません。例えばリンク切れの相手が変われば別版として提案し、前の承認は引き継ぎません。監査だけの回も回答を読む時点と反映直前に Wiki の所見を照合します。古い所見への承認・却下は受理せず、学習にも使いません。所見を確認できない場合は期限切れにせず保留します。旧版で却下または期限切れになった案は、更新後最初の再訪では出し直さず、その後に所見の詳細が変われば出し直します。切り出し済みの記憶は対象になりません。
  - 1 回の枠の半分は新しい順、残りは最も古い順に配るので、新しいページが続いても再訪は後回しになり続けません。
  - 一巡にかかる日数の目安は「対象の総数 ÷ 1 日の上限」です。例えば 500 ページで 1 日 20 ページなら 25 日です。これが 30 日（`recheck_days`）より長いときは、再訪待ちが溜まったまま古い順に回ります。早く一巡させたいときは 1 日の上限を上げ、再訪を減らしたいときは `recheck_days` を延ばします。
- 探索・再訪（`knowledge_curate`）とは別に、`knowledge_curate_audit` が共有境界の監査と回答処理を行います。間隔は 15 分固定で、`schedule` では変更できません。日付が戻った間は新規候補の処理を保留し、回答と監査を続けます。元の日付に戻ると、その日の残り枠から再開します。
- 探索・再訪は、未処理（まだ見ていない・変わった・周りが変わったページと記憶）と再訪待ちの合計件数に応じた間隔で動きます。導入したばかりで過去の分が多いうちは短く、片付いたら長くします。0 件が続いても 1 日 1 回より間を空けないので、再訪の巡回は止まりません。再訪待ちが溜まれば件数に入り、間隔が戻ります。

  | 未処理＋再訪待ち（ページ＋記憶） | 間隔 |
  |---|---|
  | まだ数えていない（導入直後）・記録を読めない | 15 分 |
  | 100 件以上（`backlog_busy`） | 15 分。1 回に見る数を 2 倍にする（1 日の上限は変えない） |
  | 21〜99 件 | 15 分（`interval_busy_min`） |
  | 1〜20 件（`small_backlog`） | 30 分（`interval_small_min`） |
  | 0 件になって 1 日未満 | 60 分（`interval_idle_min`） |
  | 0 件が 1 日以上 3 日（`idle_days_to_daily`）未満 | 360 分（`interval_idle_day_min`） |
  | 0 件が 3 日以上 | 1 日 1 回相当の 1440 分（`interval_daily_min`） |

  括弧の中は `knowledge_curate` に書ける設定です。不正な値は既定値として扱います。決まった間隔で動かしたいときは `schedule.knowledge_curate`（例 `{"every_min": 30}`）を書くと、探索・再訪だけをその間隔で固定します。計測に失敗すると件数は不明になり、間隔を固定していなければ既定で 15 分に戻ります。最後に数えられた件数と時点は区別して残します。いまの未処理と再訪待ちの件数、間隔と理由は、整理の結果の表示と `doctor` で確かめられます。
- 1 回に見るのは既定で Wiki 2 ページ（`max_pages`）と記憶 1 件（`max_memories`）までで、残りは次の回に続けます。1 日に新しく見る総量は既定で Wiki 20 ページ（`max_pages_per_day`）と記憶 10 件（`max_memories_per_day`）までです。上限に達した日は新しい整理を翌日に回しますが、提案への回答の読み取りとまとめの更新は続けます。手で実行したときも同じ上限が効きます。
- 整理で見るもの: `index.md` に載っていない、リンク切れ、題・別名の重複、`kind` と置き場所の不一致、出典パスが見つからない、`last_verified` が古い（既定 180 日、`stale_days`）、`SCHEMA.md` に無いタグ、本文が短い、本文が同じ（完全一致・空白などを除いた一致）。`sources/`（原文）とナレッジのまとめ（`digest/`）は読みません。
- 昇華は「切り出し」の提案です。元の記憶は残します（移動・削除・アーカイブはしません）。重要度・参照回数・評価・修正回数・古さ・記憶の種別から候補を選び、Wiki に同じ題のページがあれば追記の案、無ければ新しいページの案を出します。案には出典として記憶の ID と版を書きます。
- 提案ノートは Wiki の `curate/` に置き、Obsidian のタグ `goalie/curate` で一覧できます。要らない提案は、ノートの `curate_reject` を `true` にすると、対象の版や所見の詳細が変わるまで同じ案を出しません。定型修正は、同じフォルダの日次の `まとめ.md` で「全部承認する」「全部却下する」にチェックしてまとめて決めます。個別に確認する案は、提案ノートの `curate_approve` を `true` にすると次の回に「承認済み・手作業待ち」へ移り、対象のページを手で直すと片付きます。反映前に対象の版と共有区分を再確認します。
- 共有として扱うのは `visibility: public` と明示したページだけです。宣言が無いページは非共有です。ページの出典（`sources`）に非共有のもの（記憶・`private/` の下・Git で除外されたファイル・見つからないパス・解決できない名前）があれば、そのページも非共有になります。出典が Wiki のページなら、その出典までたどって確かめます。
- 共有の提案を出した後で対象が非共有になったり見つからなくなったり（`private/` への移動を含む）したら、その提案ノートを `private/curate/` へ移し、自動採用へ進めない印を台帳に残します。読めないなどで一時的に確かめられなかっただけで、同じ版・共有のまま戻った場合は、提案を共有へ戻します。
- 非共有のページと記憶（Vault の記憶は常に非共有）から出た提案は `private/curate/` にだけ書きます。共有側のノートとログには、非共有の本文・題・ID・ファイル名を出しません。混ざりそうなときは書かずに警告を出し、自動採用へ進めない印を台帳に残します。非共有をモデルに渡す許可は `knowledge_curate.allow_private_model` で別に持ちます（今の版はモデルを呼びません）。
- 台帳（`.goalie/knowledge-curate.json`）が壊れた・ページや記憶を読めない・処理に失敗したときは、「今日」の「ナレッジ整理の警告」に警告 ID・種別・件数だけを出します。見つからなくなったページや記憶は削除扱いにせず、台帳に印を残すだけです。

[Obsidian 時系列図](obsidian-swimlane.png)の（11）、[Obsidian 配線図](obsidian-wiring.png)の「knowledge」を参照。[設計](../../plans/2026-12-26-goalie-knowledge-curate-design.md)


**goalieを外から呼ぶ入口**（構成図の大きい箱）

- Dagu: `agent-cycle` は `goalie run`、`agent-batch` は `goalie batch` を起動します。
- `run → work cycle`: 継続する仕事を巡回し、起床条件を満たす仕事や Discovery 評価を `job run` に依頼します。Discovery の候補と採否は提案台帳を介して `proposal` と共有し、採択済みの提案を仕事に登録します（「今日」の単発依頼は `proposal → request → job`）。
- Teamsの受付: change-watch のブリッジが `goalie job run` で依頼を登録します。
- Copilot の定期実行は `job next` で受付・振り分けを行い、引き渡しを `job report` で報告します。ハブ宛ても別の作業セッションで `job start` → `job step` → `job report` と進めます。`job finish` は旧経路です。
- 構成図の goalie の箱は、見出しがドメインの責任（印付け・候補収集・出典照合など）、2 行目が実際のコマンド名（`posts mark`・`posts harvest`・`system derivatives` など）です。
- ウィザード・本人: `goal` と `system` は設定・保守用の入口なので運用時の構成図には箱を設けません（`run`・`batch` から毎分・毎日呼ばれる `system derivatives` の出典照合だけは箱にしています）。`goal init --workspace` が作る `.goalie/workspace.json`・仕事の台帳と `policy.json` は、`run → work cycle` の巡回、提案同期、`batch → 候補収集`（CLI は `goalie posts harvest`） に使われます。ウィザードが生成する `.goalie/config/goalie.json` は `run`・`batch` の設定です。`system hooks` は Copilot の `policy hook` 用の設定を生成し、`system doctor/e2e/drift/backup/restore` は診断・保守に使います。CLI とウィザードは設定・保守のために残し、運用図では省略します。設定と台帳はハブに集約しています。`policy.json` はハブ（または対象の目標）の直下、実行時の設定・状態台帳は `.goalie/` に分けて描いています。
- Copilot の権限制御・作法: フックを設定した Copilot セッションは開始時・ツール実行前後に同じ `goalie policy hook` を呼びます。権限判定はツール実行前に行います。対応するワークスペースまたは目標の `policy.json` と実行状態（ワークスペースでは `.copilot-jobs/running/` の依頼も）を読み、拒否時は理由付きの JSON を返します。判定は `hook.jsonl` へ記録します。フック未設定のセッションや目標外ではこの経路で制御しません。
- スキル: ハブまたは他フォルダで起動した作業先の Copilot セッションが、導入・設定済みのナレッジ系（persona-use / ltm-use / wiki-use）、定型業務（statemachine-use）、業務・補助スキル（gitlab-idd、drawio 等）を依頼に応じて使います。persona-use / ltm-use / wiki-use は Obsidian backend が設定されていれば同じ llm-wiki を読み書きします。ペルソナと個人記憶は非共有です。振り先の `steps` 有効時は検索・記録の一部を goalie job がスクリプトで実行します。定期実行セッションはこれらの作業を行いません。担当の継続業務が特定されていないハブ作業先では、開始とセッションの紐付けを確認できた場合に限り、導入済みナレッジの読み取り専用検索を許可します。ナレッジの更新や外部送信、任意のシェル操作はこの許可に含みません。
- 作法確認: 同じ `policy hook` でナレッジ検索・記録やステート遷移の観測、完了報告の確認をします。作法の job 印・台帳は goalie の利用者別状態領域（既存の設定先があれば保持）に置きます。既定の quiet は記録のみ、active は不足を一定回数止めます。権限判定は判定不能なら拒否し、作法判定の障害は権限を追加せず通します。スキルを代わりに実行する機構ではありません。
- 本人: 「今日」のノートから元の会話を確認し、依頼を取り消せます。Obsidian のボタンが使えないときは `goalie proposal check-source` / `goalie request cancel` が代わりになります。

### 今日

新しい投稿から調査・返信の候補を作り、本人が OK した版だけを受け付ける別経路です。この経路から Copilot へ送るには、許可済みの取得元だけを `today_pilot.sources` に指定し、`today_pilot.copilot_dispatch: true` を設定します（実機未確認）。出来事一覧・既存ホームの内容と、返信・調査の候補、本人の OK、結果を `agent/today.md` にまとめます。ブックマーク「今日（goalie）」もここを開きます。未変更の旧ホームは案内に置き換え、旧提案ノートは退避してから案内に置き換え、旧ホームを手編集していた場合は、新ノートがないときだけ内容を引き継いで元のノートも残します。旧ノートの OK は引き継ぎません。[手順と受け入れ条件](../../plans/2026-12-21-goalie-today-pilot.md)

「決めること」には、出来事一覧から作った[判断カード](../../../tools/goalie/README.md#出来事一覧で出来事を選んで提案を作る)も期限順に並びます。問いを読み、「おすすめで進める」「別の答えにする」「自分でやる」「判断不要」から選びます。返信の下書きがあるときと非共有の会話では、最初のボタンが「提案を作る（承認は別に確認）」になります。非共有の会話は案内だけが出るので、問いとおすすめはリンク先のノートの「判断の材料」で読みます。答えは次のカードの材料になります。

ウィザードが `.goalie/config/goalie.json` の `today_pilot` に書く既定値です（既にある値は残します）。

| 項目 | 既定 | 意味 |
|---|---|---|
| `enabled` | `true` | 「今日」を使う |
| `private_hub` | `true` | ハブを他人と共有していないことの宣言。`true` でなければ動かない |
| `sources` | `["teams-chat", "teams-channel", "teams-meeting", "mail"]` | 候補を作る取得元。集約の `source` と完全一致で絞る。ここへの追加は共有の許可ではない（共有は `posts.sources` の登録どおり。チャット・DM は常に非共有、会議は既定で非共有） |
| `link_hosts` | `[]` | ノートに元資料のリンクを出してよいホスト（空ならリンクを出さない） |
| `prepare_candidates` | `true` | 新しい投稿から候補を作る |
| `write_vault` | `true` | `agent/today.md` を書く |
| `ui_approve` | `true` | ノートのボタンで確認・OK する |
| `copilot_dispatch` | `false` | OK した依頼を Copilot へ送る。**送るには `true` にする** |
| `max_unacted_offers` | `5` | 未対応の候補がこの数に達したら新しい候補を作らない（`0` で上限なし） |
| `show_limit` | `5` | 「決めること」などで一度に出す件数（1〜20） |
| `max_batches_per_day` | `8`（ウィザードは書かない） | 1 日に依頼する候補作りの回数（1〜48） |
| `schedule.today_pilot` | 15 分ごと（ウィザードは書かない） | 新しい候補作りをモデルに依頼する間隔 |

- 配信を許可した構成では、15 分ごとに新しい投稿から候補作りをハブの受け箱（`.copilot-jobs/`）に依頼し、できた候補を `agent/today.md` に出します。依頼に入れる本文は 1 件あたり冒頭最大 2,000 字です。
- Meta Bind を有効にした Obsidian で `agent/today.md` を開き、元スレッドを読んで「未対応を確認」「返信済み」「対応済み」から選びます。次の更新で未対応の確認が反映されたら、表示された依頼文を読んで「OK」を押します。確認と OK は別の操作です。受付・実行中の依頼に「取り消す」が出ていれば、そこから止められます。
- ボタンの操作は次の毎分の `vault today-sync` が読み、候補・許可済みの配信・結果を処理して同じ回にノートを更新します。新規候補のモデル依頼は既定15分間隔のままです。元資料の確認と本人の OK が揃わなければ、その依頼は実行へ送りません。Copilot に送るには別の配信設定も必要です。ボタンが使えない環境では `goalie proposal list --dir HUB --kind today` で ID と版を確認し、`goalie proposal check-source --dir HUB --kind today ID VERSION --outcome open` を使います。実 Obsidian での押下は未確認です。
- 候補や結果は、元資料の版と取得の鮮度を確認してから表示・受け付けします。確認は20分間有効。資料が古い、または取得範囲の証拠が不足する場合は保留します。ローカルで同期済みという情報だけでは最新性を証明できません。返信する前に本人が元のスレッドを確認してください。
- Copilot が失敗した依頼は合計 3 回まで試します。再試行の上限や実行の有無を確認できない場合は「要確認の実行」に表示し、自動再送しません。
- 止めるときは、ウィザードの「Obsidianに出す機能／今日のページ」で `0` を選ぶか、ハブの `.goalie/config/goalie.json` の `today_pilot.enabled` を `false` にします。新しい受け渡しと結果の取り込みが止まり、書いた記録とノートは残ります。配信だけを止めるときは `today_pilot.copilot_dispatch` を `false` にします。登録済みの個別依頼は、Obsidian の「取り消す」または `goalie request --dir HUB cancel REQUEST_ID` で止めます。配信 OFF または確認期限切れなら未着手の依頼は取得時点で保留します。すでに実行中の場合は強制終了しません。
- ハブを他人と共有している場合は使わないでください。ウィザードは共有の有無を検査しません。

### 休暇や PC 停止のあとに使う

休暇の登録や復帰操作は不要です。いつもどおり「今日」を開きます。確認待ちの結果は読んだものだけ「結果を確認済みにする」を押します。進行中と相手待ち、今週の期限は必要なときに開けます。

- **PC を止めていた場合**、すでに読み込んだ取得元・範囲には、後から届いた古い投稿も取り込みます。初めての範囲では既定で直近 7 日間を対象にし、本人担当・期限付きの投稿は古くても確認します。収集と集約マークダウンの作成は引き続き外部で行います。
- **PC だけ動いていた場合**、巡回や自動報告で本人の確認期限を延ばしたり、任意の質問を毎日増やしたりしません。自主調査が有効な仕事では、回答を待つ間にどの選択肢でも必要な準備を進めます。
- **続報があった場合**、同じスレッドの古い確認は使えません。元の会話で対応の要否を確かめます。「今日」の新しい依頼文には関連する承認済みの共有可能な判断基準が最大 2 件入ります。基準の変更や取り消しでも古い依頼の実行を止めます。

同じ会話の一部や適用した判断基準が一時的に読めないときは、該当する依頼だけが保留になります。確認待ちの結果は残ります。元に戻った後、確認期限が切れていれば元の会話を確認し直してください。「今日」で見送った返信案をもう一度依頼したいときは、出来事一覧の「提案を作る」を使えます。

### 集約マークダウンと記録の一生（いつ消える）

goalie は集約マークダウンを消しも移しもしません。片付けは収集の仕組みの運用で行います。出来事ノートも消しません。期限で消えるのはハブの台帳の行と、出来事ノートの方向性だけです。まとめノートは、共有の範囲が縮んだとき（投稿の削除・非共有への切り替え）だけ共有側から外します。消したいときは人が手で消します（[Obsidian 時系列図](obsidian-swimlane.png)の（7））。

| もの | 置き場所 | できる・変わるとき | 消えるとき |
|---|---|---|---|
| 集約マークダウン | 「Teams・メールの読み込み」の「共有の書き出しフォルダ」「非共有の書き出しフォルダ」 の置き場所 | 収集の仕組みが書く。goalie は読むだけ。投稿を消すときは `deleted: true` を書く | goalie は消さない。ファイルから消えた投稿は、出来事では元が無くなったものとして扱う |
| 出来事ノート | `<Vault>/agent/events/<年月>/` | 毎分、未完了の新着から作る（初回は直近 7 日間（既定））。同じスレッドの続報は同じノートに足し、会話の全文を書く。毎分、規則でレベル（L4 要判断・L3 要確認・L2 あとで・L1 記録のみ・L0 自動整理。影判定の規則は表示をL2以上に留め、規則版・取得元別（Teams はチャネルと DM 別）に本人が採用した場合だけ L1・L0 を一覧から隠す）を付け、規則で決まらないものだけ 15 分ごとに Copilot が要約・次にやること・レベルを付ける。元が全部閉じたら「完了」。通常の方向性は 7 日選ばれなければ外す。未完了の約束・相手待ち・本人担当の期限は追跡を続ける。出来事一覧の「出来事」の一覧には 14 日だけ出る | 消さない |
| 提案ノート | `<Vault>/agent/ideas/` | 出来事で「提案を作る」を押すとハブの Copilot に依頼し、検証できたら同じ分のうちに作る。24 時間結果が無ければ「失敗」 | 消さない（採否で状態だけ変わる） |
| 通知の一覧ノート | `<Vault>/agent/events/<年月>/` | ハブの `.goalie/event-inbox/` の JSON（期限・通知・結果）から 1 回だけ作る | ノートも JSON も消さない |
| 再編したページ | `<Vault>/llm-wiki/digest/<題>（種類）.md`（非共有は `llm-wiki/private/digest/`） | 会話が 1 日止まった投稿を Copilot が読み、作る・足す・直す | 削除か非共有になった投稿に基づく行を外す。行が無くなればノートも外す（原本は非共有の退避先に残す） |
| まとめノート | `<Vault>/llm-wiki/digest/`（非共有は `llm-wiki/private/digest/`） | 出来事一覧の振り分けと同じ回に、話題ごとに少しずつ作り・更新する。書き換えるのは区切りの間だけで、区切りの中を手で変えた話題は保留する | 投稿の削除（`deleted: true`）や非共有への切り替えで、その投稿を共有のまとめから外す。公開の出典が無くなった共有のまとめは、原本を非共有の退避先に確保してから取り除く。ファイルから消えただけの投稿は外さない |
| 整理の提案ノート | `<Vault>/llm-wiki/curate/`（非共有は `llm-wiki/private/curate/`） | [ナレッジの整理](#ナレッジの整理)（既定で有効）がバッチの段で少しずつ作る | 対象を見直して当てはまらなくなった提案は、goalie が書いたまま（手を入れていない）なら消す。却下したノートと手を入れたノートは消さない |
| ハブの台帳 | `hub/.goalie/` | 出来事（`events.json`）、再発の事実（`event-recurrence.json`）、判定済みの本文と印（`discovery/posts-marks.json`）、まとめの処理済み（`knowledge-digest.json`）、再編したページと読み終えた投稿（`knowledge-pages.json`）、整理の処理済み・提案・警告（`knowledge-curate.json`） | 完了した出来事は完了から 30 日で外す（見送りは残す）。再発の事実は 30 日。判定済みの本文は新しい 5000 件まで |

- 出来事が台帳から外れた後に同じ投稿がまた開くと、古いノートは戻さず新しい出来事ノートを作ります。
- 印は本文のハッシュが同じ間だけ使います。集約マークダウンに担当や期限が書かれたら、その欄はファイルの値を使います。本文が変わった投稿は、新しい本文として次の印付けで判定し直します。

Teams・メール・Jira から集約マークダウンを書く収集の仕組みは goalie に含みません。[実装範囲と今後の設計](../../plans/2026-12-25-goalie-knowledge-intake-design.md)

## Obsidian で見る・決める

出来事一覧（起きたことの時系列）とアイデア（提案の一覧と採否）、依頼・相談の投入を Obsidian アプリで行う。提案 1 件をノート 1 枚にし、状態は frontmatter、人の判定は決まった欄に書く。毎分の Dagu から goalie が Vault を読み書きし、判定を取り込む。Teams は通知とクイック承認の口になり、どちらで判定しても同じ採否台帳に記録する。ノートは vault 内の `agent/` に置き、ナレッジの `llm-wiki/` とは分ける。実機の Obsidian での表示と操作は未検証。 [手順](../../../tools/goalie/README.md#ローカル-vault-で判定依頼相談する) · [Obsidian フロントエンドの設計](obsidian-frontend.md)

## Canvas で定型業務を設計する（設計段階）

Copilot App のセッションで、人・AI・システムのスイムレーンと工程ごとの AI の設計を Canvas で人と Copilot が一緒に詰め、人がレビューした設計を同じセッションの Chat に渡して、業務係の `routines/<名前>/` に statemachine の下書きを作らせる設計。公開されている Canvas 拡張を fork し、外部との通信を行う機能は削除する。レビューは設計の合意の記録で、登録には従来どおり goalie の検証・試運転と別の承認が要る。Canvas が Obsidian と重ねて持つのは PC で腰を据えたときの設計・承認・状態確認だけで、待ちの一覧と状態は Obsidian の提案ノートに集め、見る場所を増やさない。PC 作業中は Canvas でも登録を承認でき、結果は Obsidian にも写る。Obsidian と Chat だけで設計する場合より明確に良いと試行で確かめられなければ採用しない。未実装。 [routine 作成 Canvas の設計](routine-canvas-design.md)

## ローカル PC と同期

```text
C:/work/
  hub/.copilot-jobs/
    targets.json
    pending/  running/  dispatched/  done/  results/  tmp/
    exported-results.json
  docs/                         宛先の作業フォルダ
  knowledge/                    ナレッジの正本
  knowledge.knowledge-index/    知識ストア CLI の再構築可能な索引
  knowledge.ltm-index/          ltm-use の再構築可能な索引
  hub/.goalie/config/goalie.json  集約マークダウンの置き場所（posts）
  hub/.goalie/discovery/        索引・処理済みの状態・印の台帳
C:/Users/you/Example Org/Muse/
  inbox/                        <request_id>.json
  proposal-inbox/               <decision_id>.decision.json
  outbox/                       <request_id>.result.json、<request_id>.artifacts/、<proposal_id>.proposal.json
```

1. SharePoint のドキュメントライブラリに `inbox`、`proposal-inbox`、`outbox` を作る。OneDrive 同期クライアントに登録して、ログインユーザーから各ローカルパスを確認する。3 つのフォルダを「このデバイス上で常に保持する」にし、ダウンロードとアップロードを各 1 件で確認する。
2. 直結方式では、同じログインセッションで同期クライアント、Dagu、Copilot を動かす。change-watch は同期済み inbox を監視し、goalie は同期済み outbox に書く。
3. Dagu を Windows サービスで動かす場合は、ログインユーザーのタスクスケジューラで `python session_fetcher.py fetch-once --source "<同期 inbox>" --dest "C:/TeamsBridge/inbox"` を 1 分ごとに実行する。Dagu はサービスアカウントから読める `C:/TeamsBridge/inbox` を監視する。結果側はサービスが書け、ログインユーザーの同期クライアントがアップロードできる outbox を使う。同期先にサービスから書けない場合は、共有できるローカル出力先と、ログインセッション側で同期 outbox へ原子的に転送する別処理が必要。既存の `session_fetcher.py` は依頼の取り込み用。

## Teams と Power Automate の往路

対象チーム・チャンネル・投稿者のユーザー ID をトリガー条件で許可リストと照合する。親投稿だけを対象にし、HTML 本文はプレーンテキストにする。フローの並列度を 1 にして、同名ファイルが無い場合だけ SharePoint の `inbox/<request_id>.json` を UTF-8 で作成する。チャンネル専用 inbox なら数値のメッセージ ID に `tm-` を付けてよい。複数チャンネルを収容する場合はチーム・チャンネル・投稿 ID の組から一意で再現可能な ID を作る。

```json
{
  "request_id": "tm-12345",
  "team_id": "team-id",
  "channel_id": "channel-id",
  "message_id": "12345",
  "author": "表示名",
  "posted_at": "2026-12-08T09:00:00Z",
  "text": "手順書の手順を確認してください",
  "target": "docs"
}
```

`target` は任意。その他の値は必須の文字列で、本文は 2 万文字まで。承認を挟む場合は承認済みの依頼だけを inbox に進める。フィールドの取り方と式は既存の [往路レシピ](../../../tools/change-watch/agents/teams-sharepoint-bridge-agent/power-automate/request/flow.md) を参照。

## change-watch、Teams ブリッジ、Dagu

- ブリッジの [change-watch 設定例](../../../tools/change-watch/agents/teams-sharepoint-bridge-agent/change-watch.yaml.example) をコピーする。直結方式では `sources.teams-requests.folder.path` と DAG の依頼受付用 `--inbox` を同期 inbox にそろえ、`settle_sec: 10` を初期値にする。フェッチャ方式はローカル受信フォルダと `settle_sec: 0` を使う。両方式とも `hash: true` と DAG の `--watch sha256` で再コピー時の同一内容を識別する。source は `teams-requests`、consumer は `bridge` にそろえる。
- ハブの `.copilot-jobs/targets.json` をブリッジと goalie で共有する。Dagu の `TEAMS_BRIDGE_GOALIE_JOB` に `goalie.py` の絶対パス、`TEAMS_BRIDGE_LEDGER` に `submitted.json` の絶対パスを入れる。初回だけ台帳が存在しなければ `{}` を書く。提出後はブリッジが依頼 ID と job ID、受け箱のハブなどを記録する。無効な依頼は DAG の `--log` が指す `invalid.jsonl` で調べる。
- [DAG 例](../../../tools/goalie/dags/agent-cycle.example.yaml) を Dagu の DAG ディレクトリへ `agent-cycle.yaml` として配置する。`/home/you` と `C:/...` の混在は置換前提の例なので、実行前に必ず Dagu が動く同一 OS の実パスに統一する。`check`、`submit` の `--ledger` と `.goalie/config/goalie.json` の `run.ledger` は同じ提出台帳を参照させる。`get` と `commit` の `--config` は同じ `change-watch.yaml` を参照させ、その `sources.teams-requests.folder.path` と DAG の依頼受付用 `--inbox` を同じ受信フォルダにそろえる。
- Windows では change-watch を起動する各ステップの `command` に Python の絶対パスを、`args` の先頭に `change-watch.pyz` の絶対パスを設定する。`agent-cycle.yaml` の `run` と `agent-batch.yaml` の `batch` の `command: python` も必ず Python の絶対パスに置換する。他の OS でも Dagu から `python` を解決できなければ絶対パスに置換する。Windows では `.goalie/config/goalie.json` の `run.artifact_root` も、事前に作成した成果物フォルダの絶対パスにする。
- 毎分の受付は `get → check → submit または record-invalid → commit` の順。提出が失敗した変更は commit せず再試行する。受付から独立した `run` は、受付の結果にかかわらず [`goalie run`](../../../tools/goalie/README.md#毎分まとめて動かすgoalie-run) の毎分の段（vault import → 派生物の出典の棚卸し（期限が来たときだけ） → proposals → cycle → jobs → vault export）を動かし、確定済みの結果を回収する。同じ回に書かれた結果や提出台帳がまだ見えていなければ次の回で回収する。cycle の段は初期化済みのワークスペースでだけ動く。印付け（`marking`）や harvest などのバッチの段は、別の DAG の `agent-batch.yaml` が毎分 `goalie batch` を呼び、番が来たものを 1 件ずつ動かす。

## goalie と Copilot

ハブで受け箱を共有する。ウィザードで同期先を選択済みなら `target: "hub"` の依頼はハブ自身に振れる。別の作業先を追加する場合は宛先を登録する。

```powershell
python goalie.py system targets add --dir C:/work/hub --to C:/work/docs --name docs --description "手順書"
python goalie.py system prompt --dir C:/work/hub
```

`targets.json` の `targets.docs` に `"mode": "result"` を足す。結果 JSON を返すこのモードは `gitlab_project` を省略できる。タグや設定で宛先が選ばれない場合の振り先はトップレベルの `"default": "docs"` で指定する。

Copilot で宛先フォルダを一度プロジェクトとして開く。Git 管理外のフォルダも登録して使える。ハブを開き、上の `system prompt` の出力を自動実行 1 つに貼る。ローカル Automation のカスタム CRON で、まず 15 分間隔（`*/15 * * * *`）を試す。分単位の指定が通るかは実機未確認。短い間隔では `--stay` を付けない。ウィザードの既定（「自動実行／Copilotの待ち時間」）も待たない設定。

起動直後に `job next` を 1 回実行し、`なし` なら即終了する。依頼があれば出力に従って振り先の別セッションを起動する。ハブ自体への依頼も同様であり、定期実行側は依頼を実行せず、ナレッジ系スキル等も使わない。

宛先を自動選択する依頼は、選んだ宛先をファイルに書いて `job report` を呼び、待ち行列に戻す。ハブは空いている宛先のフォルダセッションを起動し、`job report` で引き渡しを記録して、完了を待たずに次の宛先へ進む。異なる宛先は並列で動き、同じ宛先の依頼は前の依頼の終わりが報告されてから順番に進む。`job report` のコマンドは `job next` の出力に、報告の目印と書くファイルを埋めた形で出る。モデルは報告の種類を選ばない。ハブの作業セッションは `job start` で開始を確認するため、同じフォルダの定期実行セッションと作法の台帳を取り違えない。Copilot が安定したセッション ID を提供しない場合、必須ツールの作法確認を必要とする依頼は開始できない。

分単位の指定が通らない場合は、1 時間間隔に戻し、`system prompt` に `--stay 50` を付けてプロンプトを作り直す。起動から 50 分まで、次の依頼の到着や宛先が空くのを待つ設定。期限後も取得できる依頼は続けて処理する。実行できる依頼がなくなり `なし` が出たら終了し、宛先の完了や承認などを待っている依頼は次回に持ち越す。作業を終えた宛先セッションは、渡された依頼に書かれたファイルに結果を書き（1 行目 `OK` か `FAILED`、2 行目から報告）、書かれたコマンドをそのまま実行する。

```powershell
python goalie.py job report --dir C:/work/hub --ticket <目印>
```

同じ目印の送り直しは前の受領を返し、古い目印や違う内容の報告は受け付けない。結果はハブの `.copilot-jobs/results/<job_id>.md` に残る。フォルダセッションは作業前にナレッジを検索し、再利用できる知見を記録してから報告する。GitLab Issue が必要なら既存の [gitlab-idd Skill](../../../.github/skills/gitlab-idd/SKILL.md) などを使う。本文に `request_id` または `work_id` を記録し、同じ識別子の Issue を検索してあれば更新する。トークンは環境変数や資格情報から取得する。

ワークスペースを使う場合は `python goalie.py goal init --dir C:/work/hub --name Muse --workspace` で初期化する。`policy.json` の `actions` と `commands` で許可する操作、承認の要否、タイムアウトを決める。`quiet_hours` と `wake_per_day` は起動頻度、`done_check` は完了検査に使う。`done_check` と `commands` の `run` は、作業フォルダの外の専用のフォルダに置いたスクリプトか専用の実行ファイルを指し、ウィザードの 6 で明示登録したものだけが動く（作業フォルダの中を指す形は登録できない。[設定コマンドの明示登録](../../../tools/goalie/README.md#設定コマンドの明示登録)・[実行経路の棚卸し](../../../tools/goalie/README.md#実行経路の棚卸し)）。`work add` は継続管理する仕事を登録し、`cycle` が評価・巡回する。Teams の提出台帳と結び付いた受け箱の結果は `system jobs export` が扱う。

DAG 例は毎分の受付・回収を意図し、`run` のタイムアウトは 600 秒。cycle の段が長引くと次の分の受付は遅れないが、結果の回収は次の `run` まで待つ。

## 工程ごとの実行先切替（設計）

工程ごとの実行先判定は既存の `goalie job` の振り分け処理に組み込む。独立したサブコマンドは設けない。

既定は Copilot app（GPT-6 Luna）。定期実行・依頼取得、確定できる振り分け、定型業務、返信案・資料の下書きを担当する。Kiro CLI（Claude Opus 5.5）は、曖昧な振り分け、ステートマシンの作成・改善設計、Discovery 提案評価、難しい調査・原因分析に使う。入力は候補一覧、要約、ログの抜粋などに絞る。

[実行先切替の設計と設定例](../../plans/2026-12-09-engine-allocation-design.md#パーソナルエージェントの実行先実装済み)では、ハブの `.copilot-jobs/targets.json` に `targets.<宛先>.engine` と、宛先の `stage_engines` またはハブの `engine_switch.stage_engines` を定義する。工程別設定は宛先、ハブの順に優先し、該当する指定がなければ宛先の `engine`、それもなければ Copilot を使う。`engine_switch.force_copilot: true` で全工程を手動で Copilot に固定できる。

Kiro を選んだ場合、goalie がモデル起動前の zero-token ゲートで依頼形式・権限・承認・必要入力・重複を確認する。通過した依頼だけを予算判定に進める。`engine_switch.kiro` に日次クレジット上限、残量しきい値、1 実行あたりのクレジット上限を設定する。日次上限到達、残量不足、Kiro の失敗時は、同じ依頼を `goalie job` の待ち行列に戻し、Copilot の定期実行が取得する。

切替時は工程、予定・実際の実行先、理由を結果報告に残し、同期 outbox の `report` から Teams でも確認できるようにする。承認・入力待ち、Copilot 未取得、セッション無応答は、キューと実行記録で区別し、待ち時間と直近の理由を表示する。

実行先は `goalie job next` が判定する。Kiro を使うには `force_copilot` を `false` にし、対象工程を `kiro` に設定する。提出者は要約やログ抜粋を確認して `job run` に `--stage` と `--stage-approved` を指定する。Dagu の既存設定で運用できる。切替と UTC 日次のクレジット台帳はモックで検証済み。実 Copilot app・Kiro CLI・Dagu を通した切替と実機のクレジット計測は未検証。

## ルーティングの自動メンテ

ハブの `.copilot-jobs/targets.json` に、探索を許可する絶対パスを `auto_routing.roots` として一度設定する。既存の設定があれば次の `auto_routing` を追加する。ルートの指定を省くか空にすると、同期コマンドはファイルを作らずに終了する。

```json
{
  "auto_routing": {
    "roots": ["C:/work"],
    "max_depth": 3,
    "mode": "result"
  }
}
```

`goalie.py system targets sync --dir C:/work/hub` は、`.goalie/state.json`、`.statemachine/*/workflow.yaml`、`goal.md` のいずれかがあるフォルダを振り先に登録する。ハブ自身は振り先から除く。深さの既定は 3、上限は 10。設定したルートは実パスに正規化し、重複を除く。ルート配下ではシンボリックリンク、隠しフォルダ、`node_modules`、`venv`、`dist`、`build` などを探索しない。`.statemachine` の定義と標準の `.github/skills` は参照する。`workflow.yaml` と見出し用 Markdown は各 1 MiB まで読み取り、上限超過は索引の `conflicts` に記録する。探索が 10,000 件の上限で打ち切られた回は、見つからなかった自動登録先を維持する。

手動エントリが同じフォルダを指す場合は手動を優先する。自動登録した振り先の説明は `goal.md` または `README.md` の最初の見出しから更新し、見出しがない場合はマシン名を使う。フォルダや目印が消えた自動登録先は削除する。追加設定のあるエントリの削除は索引の `conflicts` に確認事項として出す。手動の `routing` と `default` は維持する。`routing.auto: true` にすると振り先候補一覧の同期を有効にできる。

索引はハブの `.copilot-jobs/routing-index.json` に置く。マシンの所属フォルダ・タイトル・説明・入力、スキル置き場と `statemachine-use` の有無、`artifacts` / `knowledge` フォルダ候補、同名マシンなどの `conflicts` を記録する。マシン定義を読むには PyYAML が必要。Copilot は選択の依頼文で振り先ごとのマシン名を確認できる。作業時に他フォルダのマシンを選んだ場合は、そのフォルダか索引のパスを使って実行し、報告に `qualified_name` を残す。

`routines.sources` / `routines.skills_dirs` は、必要に応じて人が索引から `policy.json` に写す。ルーティングの同期が更新する設定と索引は、ハブの振り先表とルーティング索引に限る。権限、スキルの書き込み先、承認・自動実行・公開設定、許可リスト、トークン、hooks、Discovery collectors、Dagu 引数や backend 設定は人が管理する。

[毎分の Dagu 例](../../../tools/goalie/dags/agent-cycle.example.yaml) では `goalie run` の jobs の段が `system targets sync` を実行する。同期が失敗した回も、受付の `commit` と結果回収は進む。同期の失敗は Dagu のログの `run: jobs 失敗` で確認できる。

## 自律的な発見・提案と成果物

既存の goalie Discovery を使い、`agent-batch.yaml` の `goalie batch` が番を決めて（既定は毎日 6 時・13 時・20 時、猶予 6 時間以内なら枠ごとに 1 回、目標ごと）`posts harvest` を起動し、許可したソースの候補を `.goalie/discovery/` の候補索引に保存する。入力は仕事の状態、放置、失敗、期限、繰り返しなどの正規化シグナルとし、Teams やメールの収集方法に依存させない。既存の評価サイクルで候補を評価し、提案には理由、出典を含む根拠、期待する効果、完了条件、リスクを記す。番の規則は `.goalie/config/goalie.json` の `schedule.harvest` で変える（[`goalie run`](../../../tools/goalie/README.md#毎分まとめて動かすgoalie-run)）。

運用記録も集める場合は、`policy.json` の `discovery.collectors.operations` を有効にし、`paths` にハブや対象ワークスペースを指定する。提案の事前チェックを使う場合は `discovery.check.enabled` を有効にし、受け箱のエンジン設定で提案評価に Kiro を割り当てる。回数・予算割合・待ち時間は goalie の設定表を参照。 [goalie の Discovery 設定](../../../tools/goalie/README.md)

目標の `policy.json` の `discovery` で収集元と評価を有効にし、`proposals_per_day` で目標ごとの 1 日の提案受付数を制限する。`auto_execute` は `readonly` や `small/local-write` に自動承認を限定し、`require_approval` を優先する。人が確認する提案は `goalie proposal list` / `show` で確認し、`goalie proposal approve` / `reject` で理由とともに採否を記録する。承認済みの提案は goalie の仕事に登録し、実行先のポリシーと完了検査を適用する。採否と登録した仕事の実行結果は提案元の `.goalie/discovery/history.jsonl` に戻す。

毎分の `goalie run` の proposals の段が、承認待ちの提案を同期 outbox に出力し、実在する同期 inbox から採否を取り込む。採否用の同期 inbox は依頼用 inbox と分けて事前に作る。承認済み提案は、取り込み後に実行される `goalie work cycle` で仕事に登録される。同じ分の DAG で巡回が先に終わっていた場合は翌分に登録される。取り込み済みの採否 JSON は削除されず、再実行時はスキップされるため、必要に応じて定期的に退避する。ファイル形式とエラー時の集計は [goalie の提案の説明](../../../tools/goalie/README.md#収集と採否) を参照する。

### Power Automate で提案の採否を返す

1. SharePoint の同期 outbox に作成された `*.proposal.json` を読み取る。トリガーの並列度は 1 に設定する。
2. 許可リストで指定した Teams のチーム・チャンネルに、許可された利用者が応答できるカードを出す。提案の題名と理由を表示し、承認または却下と、その理由を受け取る。応答者を投稿者の許可リストと照合する。
3. 採否ごとに一意な `decision_id` を割り当て、採否用の同期 inbox（例では `proposal-inbox`）に `<decision_id>.decision.json` を作る。`type` を `goalie-proposal-decision`、`version` を数値の `1` とし、送信元の `proposal_id` と `proposal_hash` はそのまま返す。`decision` は `approve` または `reject`、`reason` は入力された理由、`decided_by` は応答者、`decided_at` はタイムゾーン付きの応答日時を使う。

ローカルの goalie は採否 JSON の送信者を検証できない。Power Automate のチーム・チャンネル・投稿者の許可リストで応答元を確認し、SharePoint の inbox に書ける主体を制限する。

成果物フォルダ（例 `C:/work/artifacts`）を事前に作成する。フォルダセッションはその配下に資料・レポートを作り、終わりの報告のファイルに 1 件 1 行 `成果物: <絶対パス>` と書いて宣言する。成果物が無い場合は書かない。

Dagu が毎分起動する `goalie system jobs export` が、宣言されたファイルを同期 outbox の `<request_id>.artifacts/` 配下にコピーする。コピーがすべて完了してから結果 JSON を書き出す。結果 JSON の `artifacts[].path` は outbox からの相対パスで、Power Automate は各パスから SharePoint ファイルを取得してリンクを Teams の元投稿への返信に付ける。

成果物ファイルの同期処理は実装済み。実環境の Copilot、Teams、SharePoint、Power Automate、Dagu、Windows を通した一連の動作と、Power Automate による Teams 返信へのリンク追加は未検証。

## 定型業務とステートマシン

業務係ワークスペース（例 `C:/work/goals/routines`）の `policy.json` に次の設定を加える。

```json
{
  "routines": {
    "skills_dirs": ["C:/Users/you/.copilot/skills"],
    "sources": ["C:/work/repo/.statemachine"],
    "publish_to": "C:/work/goals/routines/.statemachine",
    "write_skills": ["teams-use"]
  }
}
```

`skills_dirs` は `statemachine-use` と業務で使うスキルが入ったディレクトリ、`sources` は既存の定義を読む場所、`publish_to` は承認済みの定義の登録先を指定する。`write_skills` には外部システムに書き込むスキルを列挙する。これらのスキルは試運転では動かない。Discovery を実行する目標の `policy.json` では、`discovery.routine_dir` に同じ業務係ワークスペース `C:/work/goals/routines` を指定する。

Teams から定型業務を受けたフォルダセッションは、作業フォルダの登録済み `.statemachine/*/workflow.yaml` と設定済みの `routines.sources` を確認し、合うマシンを `statemachine-use` の実行モードで使う。マシン名、入力、結果は `finish` で報告する。創造的な仕事や一回限りの仕事は通常どおり実行する。

合うマシンが無い繰り返し仕事は、今回の仕事を終えてから、手順・入力・完了条件・例外を作成候補として報告する。既存マシンの失敗や要見直しは改善提案として扱う。Discovery / proposals で `routine` の提案が承認されると、`discovery.routine_dir` の業務係に仕事が渡る。作成・改善では作成モードで下書き・検証・試運転を行い、[既存の goalie の登録承認フロー](../../../tools/goalie/README.md#手持ちに無い業務)で承認された定義を `.statemachine/` に登録する。

実際の GitHub Copilot が `statemachine-use` を選択・実行することと、Teams での提案承認からマシン登録までの通し動作は未検証。

## ナレッジと開発自動化

フォルダセッションは、作業前に利用可能で設定済みのスキルで必要な情報を検索し、作業に反映する。

| スキル | 作業前に確認する情報 | 作業後に記録する情報 |
| --- | --- | --- |
| `persona-use` | ユーザー本人の嗜好、専門領域、出力形式 | ユーザー本人について確認できた嗜好、専門領域、出力形式 |
| `ltm-use` | 関連する手順、過去の判断、エラー対処 | 再利用できる手順、設計判断、エラー原因と対処、運用知 |
| `wiki-use` | 関連する概念、ドメイン知識、外部ソース由来の知識 | 概念や用語、人物・組織・製品、外部ソースの要約、複数の情報源を横断して整理した知識 |

作業後は再利用できる学びの重複を検索し、未記録のものだけを 1 件につき 1 つのスキルに記録する。検索・記録に使ったスキルと要点を `job report` で短く報告し、記録しなかった場合は「記録なし」と記す。

各スキルの `SKILL.md` と `skill-registry.json` の backend 設定に従う。未導入・未設定なら初期化せず作業を続ける。folder backend では正本の保存先を設定し、再構築できる索引のディレクトリは正本の外に置く。

実際の GitHub Copilot 環境で各スキルが選択・実行されるかは未検証。

### 作法を確かめるフック

ウィザードは権限と作法の確認を、ハブ・業務係・各振り先のフォルダの `.github/hooks/goalie.json` に設定する（Copilot アプリのプラグインは使わない）。Copilot の開始時・ツール実行前後から `goalie policy hook --event <イベント>` を呼ぶ。作法の規則はナレッジ検索・記録、指名されたマシンの終端、完了報告を確認する。quiet では記録のみ、active では不足を一定回数止める。他の振り先の対象依頼では作法確認の報告を結果に追加する。ハブの作業では結果の形式を変えないようにし、作法の記録は台帳に分ける。以前入れた goalie プラグインの取り外しと既存フックからの切り替えはウィザードの案内に従う。旧 hookpack を新規に別途入れる必要はない。依頼が使うマシンを指名するときは `goalie.py job run` に `--machine <名前>` を付ける。Copilot アプリでの動作は未検証。

開発仕事は software-factory の `factory.json` に対象プロジェクト・作業フォルダ・`label`（例 `factory`）・`goalie_py` を設定し、`GITLAB_URL` と `GITLAB_TOKEN` を実行環境から渡す。対象ラベルと進捗ラベルを GitLab に用意し、[factory-controller DAG 例](../../../tools/software-factory/dags/factory-controller.example.yaml) のパスを置き換える。コントローラーがブランチ・MR・CI を扱い、人が MR を確認してマージする。

## Power Automate の復路レシピ（実機未検証）

1. SharePoint のファイル作成トリガーの対象を outbox に絞り、末尾が `.result.json` のファイルだけ処理する。ファイルの内容を読み、`request_id`、`job_id`、`status`、`report`、`exported_at`、省略可能な `artifacts` を解析する。
2. ファイル名と `request_id` が一致することを確認し、SharePoint の `inbox/<request_id>.json` を取得する。依頼の `request_id` と許可されたチーム・チャンネルを照合し、元の `team_id`、`channel_id`、`message_id` を Teams のチャネル返信アクションに渡す。返信本文は状態と報告をテキストとして整形する。成果物がある場合は、各 `artifacts[].path` を SharePoint の outbox パスに連結し、「パスによるファイル メタデータの取得」などで対象ファイルを取得する。対象者がアクセスできる SharePoint リンクを取得し、各 `artifacts[].name` とリンクを同じ返信本文に追加する。ファイルがまだ同期されていない場合は取得を再試行し、取得できないときは保留にする。
3. トリガーの並列度を 1 にする。返信前に一意列 `request_id` を持つ SharePoint リストで処理枠を確保し、成功後に `sent` と返信 ID を保存する。処理済み ID は再返信しない。枠確保後の中断や送信結果が不明な場合は保留にして、元スレッドを確認してから状態を修復する。依頼 JSON と返信記録は少なくとも再送や復旧があり得る期間保持する。

`export-results` は指定ハブに対応する提出台帳の全依頼を対象にし、宛先の `mode: result` に限定しない。既存の `issue` / `commit` モードの Teams ブリッジへ追加すると、GitLab への公開に加え、確定した結果が outbox に書き出され、復路フローが Teams の元投稿へ返信することがある。

## アクセス制御と疎通確認

SharePoint inbox、同期先、ハブの受け箱に書ける主体を絞る。投稿本文がプロンプトに入るため、チーム・チャンネル・投稿者の許可リストを適用し、外部操作は作業に必要な権限と承認範囲に絞る。トークンを資料や `targets.json` に書かない。

### ローカル診断と合成 E2E

Dagu と同じ実行ユーザーで一括診断する。ウィザードが生成した `setup-state.json` から設定を読み取る。`--dag` で Dagu に実際に登録した YAML を指定できる。手動構成では `--sync-dir`、`--artifact-dir`、`--prompt` も指定できる。プロンプトの待機時間はウィザードの記録を使う。診断時に変更するには `--stay` に分数を渡す。

```sh
python -B tools/goalie/goalie.py system doctor --dir "<ハブ>"
python -B tools/goalie/goalie.py system e2e --dir "<ハブ>"
```

`doctor` は Dagu の PATH・DAG と change-watch 設定の参照先、同期フォルダ、宛先表、生成プロンプトとの差分、作法フック、実行ユーザーのアクセス権、エンジン設定と Kiro クレジット台帳を点検する。共有する取得元が未登録なら警告を 1 行出す。すべて非共有として扱う安全側なので、この警告だけでは不合格にしない。「今日」の取得元が、共有区分の登録および実在する取得元と一つも一致しないとき、または以前の名前 `teams` が残っていて Teams の取得元が実名しか無いときも警告を 1 行出す（取得元の名前は出さない。不合格にはしない）。読み込み設定に読まないキー（以前の `archive_shared` など）が残っていればキー名だけの警告を 1 行出す（共有の範囲は広がらない。ウィザードの「Teams・メールの読み込み」で登録し直す）。集約マークダウンの置き場所を設定していれば、書式の棚卸しの 1 行要約（件数だけ。内訳は `posts check`）を出す。ナレッジの整理が反映を保留している・未解消の警告があるときは、理由の種別・件数・時刻だけを警告として出す。整理の未処理＋再訪待ちの件数を数え始めていれば、件数といまの間隔・理由を 1 行出す。これらはどれも合否に数えない。終了コードは合格が 0、指摘ありが 1。各指摘に対処を表示する。同期先が仮の場所のままで、`mode` か `gitlab_project` を持つ宛先も無いときは、Teams を使っていないものとして Teams 用の宛先を点検せず「未使用」と表示する。OneDrive の実同期、Copilot アプリ内のプロンプト貼り付けとフックの効き目、Kiro の実残量は実機で確認する。

#### テストイベントの経路追跡

ウィザードの疎通確認で置いたダミー依頼が Teams に返ってこない場合は、どこで止まったかを一度に確かめる。`request_id` を省略すると `setup-wizard-test` を追う。別の依頼を追う場合は ID を渡す。`--trace-test-event` を付けると経路追跡だけを行い、上記の通常の `doctor` 点検は行わない。通常の点検は `--trace-test-event` を外して別に実行する。

```sh
python -B tools/goalie/goalie.py system doctor --dir "<ハブ>" --trace-test-event
python -B tools/goalie/goalie.py system doctor --dir "<ハブ>" --trace-test-event "<request_id>"
```

依頼の流れに沿って次の 4 段階を調べ、ファイルの有無と更新時刻を根拠として表示する。

1. 同期 inbox に `<request_id>.json` があるか。`target` が空、または宛先表にない場合は受付で様式違反になるため、ここで異常とする。
2. 受付記録（`submitted.json`）に載っているか。様式違反として `invalid.jsonl` に記録されていれば、その理由を表示する。
3. ハブの受け箱で `pending`・`running`・`dispatched`・`done`・`results` のどこにあるか。ハブ以外の受け箱に置かれた場合は異常とする。
4. 同期 outbox に `<request_id>.result.json` があるか。

あわせて、Dagu の `agent-cycle.yaml` のパスとコマンドが運用パスと合っているか、change-watch が最後に依頼を調べた時刻、Copilot 自動実行のプロンプトファイルが同じハブと `runner.py` を指しているかを確かめる。最後に、確認できた最後の段階、止まった場所、次に直すべき 1 点を表示する。

Copilot アプリの自動実行の登録・有効化・実行履歴、Dagu のスケジューラの稼働、OneDrive の保持設定はこの PC のファイルから読めないため、「未確認」として確かめる内容を表示する。依頼本文・報告本文は表示せず、エラー文中のトークンらしき値は伏せる。ファイルは変更しない。終了コードは outbox まで届いていれば 0、途中で止まっていれば 1。

`e2e` は change-watch の検出・提出・確定、goalie の取得・振り分け・模擬完了、結果 JSON と成果物の回収、再出力の抑止をローカルで確認する。さらに、合成の出来事から振り分け、提案の方向性と下書き、見送り後の再発判定、本人の固定、学習記録、集約マークダウンの読み取りと再実行、ナレッジのまとめの生成と非共有の隔離（非共有の本文が共有のまとめに出ないこと）を確認する。Windows で壊れやすい条件として、空白と日本語を含むフォルダ（`テスト 環境`）、メモ帳で保存した形（UTF-8 BOM 付き・CRLF）の依頼・設定・ノート、大文字小文字だけ違う名前、開いたままのファイルの上で動かす。失敗時は段階名と理由を表示する。Windows のコンソールでもそのまま読める。出力をファイルへ保存すると UTF-8 になる。ウィザードのハブを指定するとインストール済みツールを使用する。リポジトリで `--dir` を省略すると同梱のツールを使用する。ハブの代わりに専用の一時フォルダを使い、成功・失敗ともに終了時に削除する。終了コードは合格が 0、失敗が 1。

既存の環境を更新する場合は、リポジトリで `python tools/goalie/install.py` を実行する。`agent-cycle.yaml.new` が生成された場合は、その変更を稼働中の DAG に反映する。

### 詰まり検知の運用通知

毎分の `goalie run` の jobs の段が `system jobs notify-stuck` で、`pending`、`running`、`dispatched` に同じ状態で 1 時間以上残る依頼を点検する。時間の起点はキューファイルの更新時刻。しきい値は `.goalie/config/goalie.json` の `run.stuck_threshold_sec` で変更できる。フックを置いた振り先では、作業セッションに 30 分動きが無いか開始の記録が無い `dispatched` の依頼も知らせる（`run.idle_threshold_sec`）。長い処理の途中でも届くので、止まっているかを確かめてから閉じる。

```sh
python -B tools/goalie/goalie.py system jobs notify-stuck --dir "<ハブ>" --outbox "<同期先>/outbox" --threshold-sec 3600
```

同期 outbox に `<notification_id>.stuck.json` を出力する。通知 JSON は `type: goalie-queue-stuck`、`version: 1`、`notification_id`、ラベルを除いた `job_ref`（旧形式の依頼では null）、`state`、`since`、`detected_at`、`elapsed_sec`、`threshold_sec`、`possible_causes`、次に行うこと（`next_step`。`running`・`dispatched` のみ）に加え、出力元のハブを区別する `source` を含む。同じ状態のまま続く詰まりは一度だけ出力する。依頼が進む・完了するなどで詰まりが解消すると、そのハブが出した通知ファイルを outbox から削除し、のちに再び詰まった場合は新しい `notification_id` で出力する。

Power Automate では同期 outbox のファイル作成をトリガーに、末尾が `.stuck.json` で種別と版が一致するファイルを処理する。`notification_id` を一意キーに投稿済みを管理し、指定の運用チャンネルへ `job_ref`、滞留状態・時間、原因候補を投稿する。

作業が承認待ちで止まったとき、または設定や記録の変更を止めたときは、同じ段が `<notification_id>.approval.json` を出力する。`type: goalie-approval`、`version: 1`、`notification_id`、`status`（承認待ちは `waiting`、止めただけなら `stopped`）、`summary`、`since` と、vault を使っていればノートへの `note` を含む。操作の内容・送信先は含めない。フローに末尾が `.approval.json` の分岐を足し、`summary` を自分宛てに投稿する。選択は Wiki の「実行の確認待ち」か端末で行う（[フックの扱い](../../../tools/goalie/README.md#フックの扱い補助と厳格)）。選び終えるとファイルは消える。

依頼 JSON で受けた依頼では、`.result.json`・`.approval.json`・`.stuck.json` のどれにも、元の依頼の全項目を `request` に写す。フローは `request.channel_id` や `request.message_id` を使って、元の投稿に直接返信できる。投稿の本文（`request.text`）も入るので、outbox を読める人の範囲は inbox と同じにする。受付時に控えた内容なので、後から inbox のファイルを直しても変わらない。この版より前に受け付けた依頼と、Obsidian などから出した依頼には付かない。

通知を受けて作業セッションが動いていないと確かめた依頼は、`goalie system jobs close --dir "<ハブ>"` で一覧し、`--id` と確認番号を付けて「失敗」として閉じる。印付けなど集約投稿に由来する依頼は自動ではやり直さないので、この手順で閉じるまで同じフォルダ宛ての依頼が流れない。手順は [goalie の README](../../../tools/goalie/README.md#動いていない依頼を片付ける) を参照。

### 設定のずれを確かめる

ウィザードが作ったファイルと、いまのファイルの違いを表示する。ファイルは変更しない。実行した `goalie.py` と同じ場所の雛形で作り直して比べる。リポジトリを更新した後、まだ反映していない変更も見るときは、リポジトリの `tools/goalie/goalie.py` から実行する。

```sh
python -B tools/goalie/goalie.py system drift --dir "<ハブ>"
```

対象は change-watch 設定、Dagu YAML（依頼の巡回・候補の収集・印付け）、Copilot 自動実行のプロンプト、各フォルダの作法フック（`.github/hooks/goalie.json`）、`targets.json`、出来事一覧の設定（ウィザードで選んだ場合。`obsidian.json` の `events.events` と `policy.json` の `posts.harvest` が選択と違えば「手編集」）。ファイルごとに状態と対処を表示し、内容に違いがあれば差分（`-` が現在、`+` がウィザードの生成物）を添える。

| 状態 | 意味 |
| --- | --- |
| 一致 | ウィザードの生成物と同じ。 |
| 手編集 | ウィザードが書いた後に手で変えた。ウィザードは再実行しても上書きしない。 |
| 更新あり | 手では変えていないが、ウィザードの雛形が新しくなった。`install.py` を実行すると更新される。 |
| 差分 | 違いはあるが、手編集か雛形の更新かの記録がない（この機能より前に作ったファイルなど）。 |
| なし | ファイルがない。 |
| 未反映 | ウィザードが既存ファイルを残して `.new` などの別名に出した生成物が残っている。 |
| 不足 | `targets.json` に、ウィザードが補う項目がない。 |

`targets.json` はウィザードが不足した項目だけを補うファイルなので、全文ではなく不足と、ウィザードの記録と違う値（作法フックの状態フォルダ、探索ルート）だけを報告する。Copilot プロンプトはウィザードが保存した待機時間で比較する。`--stay` で分数を上書きできる。Dagu に別の場所から登録した YAML は `--dag` で指定する。差分の表示行数は `--max-lines` で変えられ、`0` で差分を省く。終了コードは違いなしが 0、違いありが 1、比べられないときが 2。

### 設定の控えと復元

設定一式を zip に控える。既定の保存先は `<設定ルート>/backups/personal-agent-settings-<日時>.zip`。

```sh
python -B tools/goalie/goalie.py system backup --dir "<ハブ>"
python -B tools/goalie/goalie.py system restore --dir "<ハブ>" --input "<zip>"
```

控えるもの: `targets.json`、ウィザードの記録、ハブと業務係の `policy.json`、ハブの `.goalie/obsidian.json`（Obsidian の接続と出来事一覧の設定）、Copilot 自動実行のプロンプト、Dagu YAML、change-watch 設定、作法フックのプロファイルと各フォルダのフック、Copilot と Kiro のスキル設定。

含めないもの: 待ち行列と結果、提出台帳、Kiro クレジット台帳、ルーティング索引、成果物、ログ、秘密情報。JSON ではトークン・パスワード・API キーなどの名前の項目を取り除いて控える。認証情報付き URL や既知の形式のトークンなど、値から検出できる秘密情報も除去し、該当項目名を表示する。YAML とテキストでは、そうした項目に値が直接書かれていればファイルごと控えから外す（`${GITLAB_TOKEN}` のような環境変数の参照は控える）。

`restore` は、ないファイルを作り、同じ内容のファイルはそのままにする。内容の違う既存ファイルは 1 件ずつ上書きするかを確認し、了承したものだけを `<名前>.<日時>.bak` に退避してから書き戻す。確認に答えられない実行（端末でない場合）では既存を残す。`--overwrite` でハブ内と所定のスキル設定を確認なしで退避して上書きし、`--dry-run` で予定だけを表示する。上書きするファイルに取り除いた秘密情報があれば、その値を引き継ぐ。引き継げない項目は手で設定するよう表示する。控えの Dagu YAML が廃止した経路（`goalie intake`・`goalie derivatives`・`goalie cycle` など、廃止したコマンドを含む）を呼んでいる、または内容を解析できないときは、書き戻さずに「保持」と表示する。

ウィザードからも復元できる。起動直後のメニューで 3 を選び、控えの zip と復元先のハブを入力する。既存ファイルは対話で 1 件ずつ確認する。

ハブ内のファイルは `--dir`（ウィザードでは入力したハブ）に、Copilot と Kiro のスキル設定は現在のホームの所定位置に復元する。元のホーム配下にあった他のハブ外ファイルも現在のホーム配下に付け替える。固定のスキル設定パス以外でハブ外へ書き込む場合は、新規作成や `--overwrite` 指定時も対話で確認する。別の PC で使う場合は、復元後にウィザードを再実行してパスをそろえ、`doctor` で確認する。

### 状態ページ

待ち行列、直近の実行結果、Kiro のクレジット消費を 1 枚の HTML に書き出す。既定の出力先は `<ハブ>/.copilot-jobs/status.html`。ローカルのファイルを読むだけで、外部へは送信しない。ページはスクリプトや外部の読み込みを持たない。

```sh
python -B tools/goalie/goalie.py system jobs show --format html --dir "<ハブ>"
```

依頼本文、ラベル、振り先、完了報告は載せない。依頼はラベルを除いた ID で表示する。`--threshold-sec`（既定 3600）以上待っている依頼を目立たせる。直近の実行の件数は `--last`（既定 10）、クレジット消費の日数は `--days`（既定 7）で変えられる。クレジットは日次上限と同じ UTC の日で区切り、各日の始まりをローカル時刻で表示する（日本時間なら 9:00〜）。クレジットの上限は `targets.json` の `engine_switch.kiro.daily_credit_limit` を使う。

承認待ち・入力待ちの依頼があると、先頭の「対応が必要」に次の確認事項を表示する。単に長く待っている依頼は従来どおり待ち行列で確認する。このページから承認・実行・外部通知は行わない。

このコマンドで作ったものではないファイルは上書きしない。定期的に更新するには、Dagu などで同じコマンドを定期実行する。

**Dagu の実行履歴から見る:** [goalie-jobs-show.example.yaml](../../../tools/goalie/dags/goalie-jobs-show.example.yaml) の Python・`goalie.py`・ハブのパスを合わせて登録し、手動で実行する。`${context.paths.artifacts_dir}` に対応した Dagu では、実行履歴の **Artifacts → goalie-status.html** からダウンロードして開ける。HTML は実行時点のスナップショットで、更新するときは再実行する。既存の巡回 DAG や受け箱は変更しない。

成果物には依頼 ID、処理状況、クレジット消費が含まれる。運用者だけがアクセスできる Dagu で使い、成果物置き場を共有・同期しない。同じ例の `snapshot` のステップは、本文を出さない軽い Markdown の一覧を `goalie-status.md` に出す。

**仕事側の inbox/outbox も見る:** 状態ページに `--workspace "<goalie ワークスペース>"` を足す。Dagu の例では `args` に `--workspace` とパスを別々の行で追加する。未アーカイブの `.goalie/works/wN/` にある `inbox` と `outbox` の直下の JSON 件数と、最も古いファイルの更新からの経過をそれぞれ集計する。本文、ファイル名、仕事の名前は出さない。読めないフォルダがある場合は 0 件でなく「未確認」と表示する。Teams/SharePoint の同期 inbox/outbox やアーカイブは対象外。

### 実環境での疎通確認

1. ダミーの依頼 JSON を同期 inbox に 1 件置き、ファイルが落ち着いてから Dagu を 1 回実行する。`submitted.json` とハブの `.copilot-jobs/pending/` を確認する。
2. Copilot 自動実行を起動して宛先セッションで作業し、終わりの `job report` の後の `.copilot-jobs/results/<job_id>.md` を確認する。
3. 次の Dagu 実行または手動の `system jobs export` で、stdout の `exported` に依頼 ID が入り、同期 outbox に `<request_id>.result.json` ができることを確認する。再実行時は、不足していた成果物コピーを補修した場合は `exported`、結果 JSON と成果物コピーがすべて揃って一致している場合は `skipped` となる。
4. 実際の Teams 投稿で往路から通し、SharePoint outbox への同期、元スレッドへの返信、同じ結果での二重返信防止を確認する。

stdout の `conflicts` に依頼 ID が出た場合は、同期 outbox の `<request_id>.result.json` と、提出台帳の job ID に対応する `.copilot-jobs/results/<job_id>.md` の内容を確認する。成果物がある場合はマニフェスト、`--artifact-root`、`<request_id>.artifacts/` のコピー先も照合する。再出力する結果が正しいことを確認したら、衝突ファイルを同期 outbox の外へ退避するか削除し、同じ設定で `system jobs export` を再実行する。依頼 ID が `exported` に入り、生成された JSON の依頼 ID・job ID・状態・報告が提出台帳と受け箱の結果に一致することを確認する。

実 Teams・SharePoint・Power Automate・Copilot・Dagu・GitLab と Windows 上での通し動作は未検証。

## 既存資料

- Teams ブリッジの [README](../../../tools/change-watch/agents/teams-sharepoint-bridge-agent/README.md) と [ARCHITECTURE](../../../tools/change-watch/agents/teams-sharepoint-bridge-agent/ARCHITECTURE.md)
- [goalie README](../../../tools/goalie/README.md)
- [software-factory README](../../../tools/software-factory/README.md)
- [knowledge backend contract](../../../.github/lib/knowledge/knowledge-backend-contract.md)
