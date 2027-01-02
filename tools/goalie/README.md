# goalie — 目標管理と依頼の受け箱

## CLI の入口

[ドメイン別CLIの設計と更新手順](../../docs/plans/2026-12-22-goalie-domain-cli.md)

| 名前 | 扱う対象 |
|---|---|
| `posts` | 集約マークダウンの投稿・出来事（`event`、`harvest`、`list`、`check`、印付けの `mark preview` / `mark run`、計測の `stats`、`format`、`normalize`） |
| `knowledge` | ナレッジの整理・まとめ・再編（`curate`、`digest`、`pages`、`audit`、`undo`、`selfcheck`） |
| `proposal` | 採否前の提案（`list`、`show`、`approve`、`reject`、`check-source`、`export`、`import-decisions`） |
| `request` | 受付後の依頼（`list`、`show`、`cancel`、`done`） |
| `goal` | 目標・ワークスペース（`init`、いまの状態を出す `show`、定期実行が呼ぶ `tick`・`act`・`review`） |
| `work` | 作業の実行・管理。パターンの改訂・再判定は `work pattern` |
| `policy` | 判定方針と、判断基準（`criteria`）。Copilot のフックが呼ぶ `hook` もここ |
| `system` | 初期設定（`setup`）、診断（`doctor`、`drift`、`e2e`）、設定の控え（`backup`、`restore`）、フックを置く `hooks`、派生物の出典の棚卸し `derivatives`（`run`、`status`） |
| `system jobs` | 受け箱の依頼を人が見る・片付ける（`show`、`close`、`withdraw`。`goalie run` が呼ぶ `notify-stuck`・`export`） |
| `system targets` | 振り先を見る・直す（`add`、`remove`、`list`、`sync`、`correct`） |
| `system prune` | 保持日数を過ぎた記録を片付ける（既定は調べるだけ。`--apply` で消す） |
| `system prompt` | Copilot アプリの自動実行に貼るプロンプト |
| `vault` | Vault の表示・同期。候補と依頼をまとめたホームの表示診断は `vault today`、内部の同期は `vault today-sync` |
| `job` | Copilot・Luna・外のツールが受け箱とやり取りする機械用の入口（`next`、`step`、`report`、`start`、`run`） |
| `run`・`batch` | Dagu の agent-cycle・agent-batch が毎分呼ぶ |

人が受け箱を見る・片付けるときは `system jobs`、機械が受け渡すときは `job`、と分けています。
2026-12-31 の整理で、次の名前を移しました。以前の名前は別名として残さず、打つと移り先を案内して止まります
（[設計](../../docs/plans/2026-12-31-goalie-subcommand-tidy-design.md)）。

| 以前 | いま |
|---|---|
| `job status`・`system status-page` | `system jobs show`（状態ページは `--format html`） |
| `job unstick` | `system jobs close` |
| `job sweep` | `system jobs withdraw` |
| `job detect-stuck`・`job export-results` | `system jobs notify-stuck`・`system jobs export` |
| `job target add/remove/list`・`job route-sync`・`job route-feedback` | `system targets add/remove/list`・`system targets sync`・`system targets correct` |
| `job prompt` | `system prompt` |
| `system status` | `goal show`（同じ表示の別名だった） |

引数の書き方と結果は、どのコマンドでもそろえています。`--dir` は操作の前後どちらにも書けます。失敗の理由は標準エラーに、コマンド名を頭に付けて出します（`knowledge digest: …`）。
終了コードは次のとおりです。`job` だけは受け渡しの結果を表すので、[別の表](#依頼を出す)に従います。

| 終了コード | 意味 |
|---|---|
| 0 | 完了 |
| 1 | ID が無い、記録済みの内容と合わない、読み書きの失敗など |
| 2 | 引数の誤り、または対象のフォルダ・設定が不正 |
| 3 | ほかの処理が動いている。少し待って再実行 |

以前の入口（`goalie intake`・`goalie derivatives`・`goalie e2e` などのトップレベルのコマンドと、`posts_mark.py`・`knowledge_curate.py`・`event_list.py` などの直接実行）は使えません（互換の入口はありません）。上の表のコマンドを使います。例: `goalie posts …`・`goalie system derivatives …`・`goalie system e2e`・`goalie posts mark …`・`goalie knowledge curate`。

CLI 更新時は、更新したリポジトリで `python tools/goalie/install.py` を実行し、DAG・設定・Copilot プロンプトを更新する。手編集のあるファイルは上書きせず、`.new` の差分を確認して必要な変更を取り込む。Dagu は `run`・`batch`、Copilot 自動実行は `job` を使用する。以前の名前を呼ぶ DAG は `system doctor` と `system drift` が知らせる。受け箱の作業記録と、利用者が承認・取り消しする対象は別に扱う。

上層の `goalie.py` は目標・出来事・提案を管理します。下層の runner は受け箱を通して GitHub Copilot の
デスクトップアプリに依頼を渡し、結果を受け取ります。下層は `goalie.py job` または `runner.py` で使えます。

利用者との対話チャネルは goalie の外で設定します。[ワークスペース](#ワークスペースを作る)では実行基盤を共有し、
仕事ごとの issue でやりとりします。以下は単独の目標を運用するときに、GitLab のハブの issue を報告・質問・承認に使う
Dagu の構成例です。

```text
Dagu（15 分おき）
  goal tick     起こす理由（始め・返事・決めた時刻）が無ければ、ここで終わる（アプリは動かない）
  ask      Copilot アプリに依頼を渡す（goalie job の受け箱）
             └ アプリは目標のフォルダで作業し、外へ出したいことを outbox/ に「提案」として書く
  goal act 提案を policy.json と照らして片付ける（許していないものは捨てて記録する）
             └ 聞いてからやるものは承認を頼み、承認されたら動かす
  comment  報告と質問をハブの issue にコメントする → GitLab の通知メール

Dagu（毎分）
  ハブの issue の「【名前】…」のコメント → その名前の目標の inbox/ に置く → 次の tick で起きる
```

起こすかどうかと、外へ書くかどうかは、このフォルダのスクリプトが決めます。エージェント（Copilot アプリ）は
提案を書くだけで、ハブの issue へは直接書きません。

## 用意

前提は Python 3.9 以上（標準ライブラリだけで動きます。業務係を使うときは PyYAML も）、GitHub Copilot のデスクトップアプリ、Dagu です。

パーソナルエージェントは、リポジトリのルートで、端末から `python tools/goalie/install.py` を実行して導入します。goalie・change-watch・スキルを置いた後、続けて初期設定の画面（`goalie system setup`、初期設定ウィザード）を開きます。どちらもオプションはなく、画面の中で選びます。

| コマンド | 使うとき | ファイルの変更 |
|---|---|---|
| `python tools/goalie/install.py`（リポジトリで実行） | goalie・change-watch・スキルの導入と更新 | する（端末で人が答える） |
| `goalie.py system setup` | 初期設定、設定の変更、検査の承認、移行 | する（端末で人が答える） |
| `goalie.py system doctor` | いま正しく動く状態かを調べる | しない |
| `goalie.py system drift` | 設定ファイルが生成したときの内容とずれていないかを調べる | しない |

`goalie.py` は、配置した `<基準フォルダ>/tools/goalie/goalie.py` です。`install.py` と `system setup` は、エージェントのツールからは実行できません。
以前の `setup_wizard.py` は削除しました。配置先に残ったものは、`system setup` の「旧設定・旧経路の点検と削除」で消せます。
`system setup` がまだ無い版からの自動更新は、このファイルが無いと止まります。その PC では一度だけ、リポジトリを `git pull` してから `install.py` を実行してください。

更新するときは、リポジトリを `git pull` してから `install.py` をもう一度実行します。前回と同じリポジトリ・基準フォルダなら、前回の設定のまま、定期実行の設定やプロンプトを新しい版に合わせて作り直します。リポジトリや基準フォルダを変えたときは、設定の画面を開いて確かめます。

設定の画面では内容を確認し、Enter で受け箱やローカル設定を用意します。同期先と Dagu の DAG フォルダは自動検出し、人が行う作業は最後に一覧で表示します。確認ではファイルを変更しません。

`install.py` は、既定で[スキル25個](../../docs/guides/personal-agent/README.md#導入と更新)を `~/.copilot/skills/` に導入・更新します。Kiro のホームまたは CLI を検出した場合は Kiro にも同じものを入れます。`skill-registry.json` への接続設定は `system setup` が補い、既存値は保持します。

リポジトリ内スキルの配置先は生成物です。調整はリポジトリ側か別名のスキルで行ってください。更新時に Git 履歴で旧版と確認できない差分は、各エージェントホーム直下の `skill-backups/` に控えてから上書きし、件数と保存先を画面に表示します。控えに失敗したファイルは上書きせず「要確認」とします。

「外部スキル」は[インストーラー](../skill-installer/README.md)で配布元の最新版を確認します。`playwright-cli` と `graphify` は CLI も導入・更新します。通信を避けるには「外部スキル」で `0` を入力してください。Obsidian 公式7個は「外部スキル」でのみ導入・更新します。「リポジトリ内スキル」は独自の `obsidian-use` などを手元のチェックアウトから更新します。

goalie と change-watch は基準フォルダの配下に置きます。`install.py` は、リポジトリ側と内容が違うファイルだけを置き換え、置き換えたファイルを表示します。画面で `c` を押すと、ファイルを変えずに、変わるものだけを表示します。
基準フォルダがリポジトリで、配置先がリポジトリの `tools/goalie` と同じ場合は、goalie を置き換えません。シンボリックリンクのファイルも置き換えません。Obsidian の `agent/` の雛形も、古い内容を `.bak` に退避してから更新します（後述の「ローカル Vault で判定・依頼・相談する」）。
Obsidian の vault は必ず使います。アプリ設定から自動検出し、確認画面では番号かパスで選択できます。既定は開いている vault です（該当がなければ一覧の先頭）。見つからなければ確認画面で選ぶまで進みません。
新規設定での書き込み先は vault 内の `llm-wiki/` で、「Obsidian／Wikiの置き場所」で変更できます。導入先のレジストリに不足分を補い、既存の `backend=folder` は保持します。
詳しくは[初期設定ウィザード](../../docs/guides/personal-agent/README.md#初期設定ウィザード)を参照してください。

旧版からの更新では、`install.py` の前に、リポジトリの `python tools/goalie/goalie.py system setup` で「旧設定・旧経路の点検と削除」を選びます。[点検・停止確認・控えの戻し方](../../docs/guides/personal-agent/README.md#初期設定ウィザード)を参照してください。doctor / drift の追加行は件数だけです。診断全体の終了コードと旧経路の確認状況は別です。

- 削除できる設定は `goalie.json` の `posts` 内の `wiki / allow / source / archive_shared / teams / mail / meetings` と、トップ階層および `schedule` 内の `intake_cleanup / raw_cleanup`、`schedule` 内の `intake`（印付けの段の旧名。今は `schedule.marking`）、移行済みの設定に残った旧 `intake` ブロック（下記）です。選択したキーだけを取り除き、`sources` を自動登録せず、共有上限、OFF、events、today を維持します。
- **集約マークダウンの設定の移行（`intake` → `posts`）。** 置き場所の設定ブロックは `intake` から `posts` に改名しました（中の `public`・`private`・`sources`・`me`・`allow_private_copilot` は同名）。初期設定ウィザードを再実行すると `intake` ブロックを `posts` に移し、旧ブロックを消します。
  - 新旧の両方がある場合は、共有を広げない側に寄せます（停止優先）。共有の置き場所は両方にあるものだけ、非共有の置き場所はどちらかにあるものすべて、`sources` は取得元ごとに厳しい方（両方で `public` の取得元だけ `public`、片方だけの登録は `private`）、`me` は両方の和（どちらかが明示の空配列 `[]` なら印付けの停止として空を優先し、移行後も空のまま残す）、`allow_private_copilot` はどちらかで止めていれば止めたまま。旧ブロックの未知のキーは引き継ぎません。
  - 旧 `intake` が残っている間は `posts check` が終了コード 1 を返し、`posts list` も標準エラーに警告を出します。ウィザードを再実行するまでは、旧 `intake` ブロックが残っていても同じ寄せ方で読みます。旧ブロックだけのときは置き場所を読みません（`sources` の上限と `me` だけは厳しい側として効きます）。
  - 旧設定の点検では、`posts` が既にあれば旧 `intake` ブロックを「旧設定のみ削除」の候補にします（選択削除・控え付き）。`posts` が無ければ削除候補にせず「旧設定 intake → posts（初期設定ウィザードを再実行）」と案内します。
  - 印の台帳は `.goalie/discovery/intake-marks.json` から `posts-marks.json` に改名しました。ウィザードを再実行すると、新しい台帳が無ければ旧台帳を移します。両方あれば消さずに点検で「新旧の印台帳を手で確認」と案内し、片方に整理するまで印付けの新しい依頼も、受け箱に残った印付けの依頼の取り出しも止めます（通常の依頼は止めません）。投稿を読むときは新旧両方の印を確認し、同じ投稿では非共有を優先します。旧台帳だけが残っている間は印付けを止め、ウィザードの再実行を案内します。
  - 配置先に残った `intake.py`・`intake_mark.py` は旧モジュールとして点検・選択削除の対象です。DAG が旧モジュールや、`goalie intake`・`goalie derivatives`・`goalie cycle` などの廃止したコマンドを呼んでいれば、手で確認する対象として表示します。
- 旧既定の時刻（整理 03:30、候補収集 08:00）は今も実行時刻を固定しているので、「現行設定として使用中」の区分で表示だけします（削除候補にせず、更新未完了にも数えません）。意図した設定か確認し、新しい既定に戻すなら `schedule` から手で外してください。ただし、前の版のウィザードが書いたままの候補収集（08:00・猶予 6 時間）は、通常設定を再実行すると新しい既定（6・13・20 時）に戻ります。旧 pin と hookpack の状態フォルダも表示だけです。作法の台帳や job 印を引き続き使っている場合があります。
- DAG は旧モジュールに加えて外部アダプター（`teams_export.py`）の参照も点検し、呼んでいれば「旧経路が稼働し得る」と表示します。スクリプト自体は削除候補にしません。
- 配置物は旧 DAG 6 本、廃止 Python モジュールと対応キャッシュ、旧版の配布用プラグイン定義、旧参照を含むプロンプト案が対象です。DAG とモジュールは `.new`・`.番号.new` も点検します。Wiki ノート・原文・台帳・不明ファイル・現行プロンプト・インストール済みプラグインは削除しません。
- 通常設定は旧 DAG を消さず、専用メニューへ案内します（削除は停止確認・控え・選択削除の単一経路）。控えには設定全文と実パスが含まれます。`.goalie/backups/` は自動で Git から除外しません。設定の生成時には従来どおり `posts` を組み直すため旧キーが落ちますが、トップ階層と `schedule` の旧キーは残ります。手編集で再生成案だけが書かれた場合は元ファイルにも旧キーが残ります。

初期設定後は `goalie.py system doctor --dir <ハブ>` で設定を一括診断し、`goalie.py system e2e --dir <ハブ>` で依頼の受付から結果回収までと、集約マークダウンの読み取り・出来事一覧・提案を確認できます。[運用ガイド](../../docs/guides/personal-agent/README.md#ローカル診断と合成-e2e)

リポジトリのルートでは `python tools/goalie/goalie.py system e2e` で同じ診断を実行できます。一時フォルダにハブ、Vault、投稿をまとめた集約マークダウンを作り、合成データだけで `run` と `batch` を動かします。失敗時は段階名と理由を表示します。

- 期限付き依頼は「予定に入れる」、要返信は「返信案」、通常の連絡は方向性なし。見送り後の会話の続きには再発の印を付けず、繰り返す障害通知だけを「再発防止を検討」とします。
- 振り分けと提案の回答を模擬し、出来事の `triage_level`、本人の固定、提案ノートへのリンク、学習台帳を確認します。
- 集約マークダウンが書き換わらず、ナレッジのまとめが `llm-wiki/digest/` と `llm-wiki/private/digest/` に分かれ、非共有の内容が共有のまとめに出ないことを照合します。再実行してもノートや学習記録が重複しないことを確認します。
- Windows で壊れやすい条件の上で動かします。一時フォルダの下に空白と日本語を含む `テスト 環境` を作り、依頼・設定・入力・ノートの一部を UTF-8 BOM 付き・CRLF に書き直し、大文字小文字だけ違う題とチャンネルを流します。入力やノートを開いたまま再実行しても止まらず、変わらないファイルを置き換えないことも確かめます。
- 出力は Windows のコンソールでも文字化けしません。ファイルへ保存した出力は UTF-8 です。ジャンクション、大文字小文字を区別しないパス、コンソールのコードページは Windows の CI で確認します。

「今日」は警告の種類ごとに、最初に確認する項目を案内します。投稿の警告と再受理の候補数が合わないときや、振り分けが出典待ちになったときは、次のコマンドで投稿だけを診断できます。

```powershell
goalie system doctor --dir C:/work/hub --posts
```

集約を全件読み直すため、通常の一括診断より時間がかかることがあります。投稿、台帳、キャッシュ、依頼は変更しません。
出力は固定の取得元名・分類・件数と、結果に応じた「対処の提案」です。独自の取得元は「その他」にまとめます。「今日」の取得元が登録・実在と一つも一致しないとき、または以前の名前 `teams` が残っていて Teams の取得元が実名しか無いときは、名前を出さずに警告を 1 行出します。

- 「記録済み競合」は台帳に残る未解消の警告です。「台帳と同一版競合」と「集約同士の競合」は今回の直接読み取りで見つかったものです。取得元ごとに見比べてください。
- 「直接読取と異なる分」は通常の読み込みで再利用できるキャッシュと今回の解析結果が異なるファイル数です。更新や設定変更でキャッシュが無効になった場合、変更前の状態は比較できません。
- 「必須項目不足」の内訳と、振り分け待ちの出典のうち競合している件数、競合以外で見つからない件数も表示します。件数だけで再受理の可否は判断できません。

**キャッシュに差があるとき**は、次の 1 行でこのハブの読取キャッシュだけを作り直せます。投稿・版台帳・依頼は変わりません。書き換え直後など、まだ保存できないファイルは次の読み込みで直接確認します。

```powershell
goalie posts check --dir C:/work/hub --refresh-cache
```

同じ診断を再実行して差が消えたか確認してください。集約の書式や版台帳との競合はキャッシュを作り直しても解消しません。診断が案内する正規化と再受理のコマンドは候補の確認までです。投稿の原本と照合し、原因が分かるまで変更は適用しないでください。

疎通確認のダミー依頼が返ってこない場合は、`goalie.py system doctor --dir <ハブ> --trace-test-event [request_id]` で、同期 inbox・受付記録・ハブの受け箱・outbox のどこまで進んだかと、Dagu の DAG と Copilot 自動実行プロンプトの向き先を一度に確かめられます。止まった場所と次に直すべき 1 点を表示し、ファイルは変更しません。このとき通常の `doctor` 点検は行わないため、必要なら `--trace-test-event` を外して別に実行します。[テストイベントの経路追跡](../../docs/guides/personal-agent/README.md#テストイベントの経路追跡)

`doctor` は同期先の `inbox` と `proposal-inbox` の直下にある `.md`、`.txt`、`.html`、`.json` を調べます。コードフェンスの外にある `display:none`、`visibility:hidden`、`gl-hidden`、`data-testid=ai-context` を検出すると、ファイル名・行番号・パターンを異常として報告します。

`doctor` の「outbox秘密情報」は、同期先の `outbox` 直下の項目名と、シンボリックリンクを除く `.md`、`.txt`、`.html`、`.json`、`.log` ファイルの本文を調べます。本文はコードフェンス内も対象です。検出時はファイル名・行番号・種別を報告し、ファイル名から検出した場合は名前を伏せて走査順を表示します。読み取れないファイルや UTF-8 テキストとして走査できないファイルも異常として報告します。診断で異常があれば終了コードは 1 です。検出したキーは失効・再発行し、`outbox` から該当箇所を除去してから再投入してください。

走査の上限は各フォルダ 500 項目、各ファイルの先頭 256 KiB、全体で検出 50 件です。上限で走査を打ち切った場合も異常として報告します。診断は読み取り専用です。検出したファイルの出所を確認し、不審な指示は処理前に手動で隔離または修正してください。

運用中は `goalie.py system drift --dir <ハブ>` でウィザード生成物との違いを確認し（読み取りのみ）、`goalie.py system backup` / `restore` で設定一式を控えて戻し、`goalie.py system jobs show --format html` で待ち行列・直近の実行・クレジット消費を 1 枚の HTML に書き出せます。[設定のずれ](../../docs/guides/personal-agent/README.md#設定のずれを確かめる) · [控えと復元](../../docs/guides/personal-agent/README.md#設定の控えと復元) · [状態ページ](../../docs/guides/personal-agent/README.md#状態ページ)

単独の目標を運用する場合は、[gitlab-issue-hub-agent](../change-watch/agents/gitlab-issue-hub-agent/README.md) を入れて、
ハブの issue を決めます（その README の「入れ方」の 1〜5）。ハブの issue の通知をオンにしておくと、報告と質問がメールで届きます。

### Git から goalie を自動更新する

1. 信頼できるリポジトリを更新専用の固定フォルダ（例 `C:/work/sandbox`）に clone します。設定ルートとハブはその外に置き、Dagu を動かすユーザーで、更新したいブランチの `git pull --ff-only` が入力なしで成功することを確認します。
2. その clone で `python tools/goalie/install.py` を実行し、続く設定の画面で対象ハブの通常設定を保存します。「保存場所／更新元のフォルダ」は、その clone が既定になります。前に別の clone を選んでいたときは前回の場所のままなので、手順 1 の clone に変えてください。自動更新を使わない場合は未選択のまま進めます。既存環境でも、`system setup` をもう一度開いて更新元を保存できます。生成された `agent-batch.yaml` を Dagu に登録済みなら、DAG の追加や書き換えは不要です。
3. ハブの `.goalie/config/goalie.json` の最上位に次の項目を追加します。既定は無効です。

```json
"auto_update": {"enabled": true}
```

毎日 06:00（現地時刻）から 12 時間以内に、`agent-batch` の順番が来たら現在のブランチの追跡先から早送りで更新します。時刻を変える場合は既存の `schedule` 内に例えば `"auto_update": {"at": "05:00", "grace_hours": 6}` を追加します。停止するときは最上位の `auto_update.enabled` を `false` にします。

- pull が成功したら、変更がない日も、取得先の goalie・change-watch・リポジトリ内スキルを導入し直し、前回の設定で定期実行の設定やプロンプトを作り直します。外部スキルや外部 CLI のインストールは行いません。更新中の `goalie run` は終了コード 3 で次の巡回に譲ります。
- 更新元は、手順 2 で人が設定を確定したときに固定されます。clone の場所・Vault・Dagu フォルダ・配置先・リモート URL・追跡先ブランチをハブの `.goalie/config/auto-update-source.json` に記録し、自動更新は取得の前に照合します。記録がない場合や一つでも違う場合は、取得も導入もせずに失敗します。自動更新がこの記録を作ったり書き換えたりすることはありません。
- clone の移動、リモート URL・ブランチ・Vault・Dagu フォルダ・配置先の変更をしたとき、またはこの記録がない版から更新したときは、`system setup` を端末で開き、更新元を確かめて設定を確定してください。追跡先のない clone や ZIP で取得したフォルダでは記録できず、ウィザードがその旨を表示します（自動更新以外の設定は続きます）。リモート URL はそのまま記録されるので、URL にパスワードやトークンを含めず、Git の資格情報マネージャーなどを使ってください。
- 取得のときは、clone に置かれた Git のフックを実行しません。
- 未コミットの変更（未追跡ファイルを含む）、未送信のコミット、履歴の分岐、認証エラーがある場合は導入しません。失敗時は同じ時刻枠で最大 3 回まで試みます。導入や設定の作り直しが途中で失敗しても Git や配置済みファイルは巻き戻しません。
- `python tools/goalie/goalie.py run --dir C:/work/hub --show` の `auto_update` と Dagu の実行ログで結果を確認します。正常に終わっても、手編集した設定の `.new` や診断で確認が必要な項目が残ることがあります。ハブの `setup-report.md` も確認してください。

## ワークスペースを作る

ワークスペース内の仕事は、Copilot の自動実行、Dagu の巡回、runner の受け箱、共通の `policy.json` を共有します。
各仕事の状態は `.goalie/works/<id>/` に保存します。Copilot アプリでワークスペースをプロジェクトとして開き、
`system prompt` が出すプロンプトで自動実行を 1 つ作ります。

```powershell
python goalie.py goal init --workspace --dir C:/work/estimate --name 見積り
python goalie.py system prompt --dir C:/work/estimate
python goalie.py system hooks --dir C:/work/estimate
```

```text
<ワークスペース>/
├─ policy.json                         共通の実行・権限設定
├─ .github/hooks/goalie.json            hooks で配置
├─ .copilot-jobs/                      共通の受け箱
├─ .goalie/
│  ├─ workspace.json                   名前・形式の版・起床記録
│  ├─ works.json                        仕事索引・採番
│  ├─ lock / cycle.lock                 操作中のロック
│  ├─ discovery/ / routines/            共有領域（設計上の配置）
│  └─ works/<id>/                       仕事別の状態と作業記録
│     ├─ state.json / state-events.jsonl
│     ├─ inbox/ / outbox/ / notes/ / journal.jsonl
│     └─ inflight/ / prompt.md / hub-comment.txt / lock
└─ 共有作業ファイル
```

共通 policy の設定項目は「やってよいことを決める」を参照してください。ワークスペースでは登録済みコマンドと
完了検査はワークスペースを作業フォルダとして実行します。`wake_per_day` と `wake_per_hour` は仕事ごとの上限、
`workspace_wake_per_day` はワークスペース全体の上限です（0 なら上限なし）。

### 仕事を登録する

`work add` に空でない 1 行の依頼を渡すと、ワークスペース内の連番 ID（`w1` など）が表示されます。
`--done` で完了条件、`--label` で一覧用のラベルを指定できます。

```powershell
python goalie.py work add --dir C:/work/estimate "見積りの前提を整理してください"
python goalie.py work add --dir C:/work/estimate "見積書を作ってください" --done "金額・内訳・前提が揃っている"
python goalie.py work list --dir C:/work/estimate
python goalie.py goal show --dir C:/work/estimate
```

通常の 1 行登録では、初回の起床で依頼・前提・完了条件を整理した受け付け確認（`intake`）の質問を 1 件作ります。
仕事の issue で質問番号を添えて `q1 この条件で進めてください` や `q1 対象は A のみです` のように答えます。
空でない回答が届くと受け付け確認が済み、次の起床でその回答を使って進めます。通常のコマンド登録で `--done` を
指定した仕事と、定期業務・返信予約は既定で確認を省きます。1 行登録では `--intake` / `--no-intake` で明示できます。

### 受け入れチェックリスト

仕事の登録時に `--check` を繰り返し指定すると、確認項目に指定順で `c1`、`c2` のような ID が付きます。
各項目は空でない 1 行で指定します。次の例では登録時に表示された仕事 ID を `w1` としています。

```powershell
python goalie.py work add --dir C:/work/estimate "見積書を作ってください" --done "見積書が揃っている" --check "内訳と合計が一致する" --check "見積りの前提が書かれている"
python goalie.py work check --dir C:/work/estimate --id w1 c1 --result pass --note "内訳を再計算した"
python goalie.py goal show --dir C:/work/estimate
```

初期状態は未判定です。`work check` で `pass`（合格）、`fail`（不合格）、`na`（対象外）を記録します。
再判定すると最新の判定で上書きされ、履歴は `journal.jsonl` に残ります。`--note` を省略すると補足は空になります。
`goal show` には全項目に対する合格数と、未判定・不合格・対象外の件数が表示されます。
仕事のプロンプトには未判定・不合格の項目だけが載り、完了報告前の自己確認を促します。
チェックリストは判定の記録と可視化に使い、仕事の完了可否には影響しません。

### 仕事を巡回する

```powershell
python goalie.py work cycle --dir C:/work/estimate
```

`work cycle` は二重起動を防ぎ、出来事・期限・初回・手の空いた時間の調査の順に仕事を優先します。同順位では ID の数値順です。
仕事ごとに tick で起床を判定し、起床する場合は共有受け箱に `goalie-w1` のようなジョブラベルで依頼を渡します。
起床しない仕事にも act を行い、遅着した提案や静穏時間明けの通知などを処理します。
Dagu で定期実行する場合は [cycle の DAG 例](./dags/goalie-cycle.example.yaml) をワークスペースごとに 1 つ配置し、
`WORKSPACE`、スクリプトのパス、巡回の間隔とタイムアウトを調整します。

### 仕事を issue に結び付ける

外部連携で用意した GitLab issue を `work bind` で仕事に結び付けます。`work add --issue` でも登録時に指定できます。
issue は URL または `{"project":"g/p","iid":3}` 形式の JSON で指定します。

```powershell
python goalie.py work bind --dir C:/work/estimate --id w1 --issue https://gitlab.example/g/p/-/issues/3
```

受信側の連携は `posts event --workspace C:/work/estimate --change <コメントの変化のJSON>` を呼びます。
`kind` が `appeared` の通知で、`record.issue` またはトップレベルの `issue` に `project` と `iid` を渡すと、
結び付けた仕事に届きます。コメント本文は `record.body` に入れます。質問・承認への返事は仕事の issue に直接書けます。
仕事 ID が分かっている連携は `posts event --dir C:/work/estimate --work w1 --text "<本文>"` で直接届けることもできます。

送信側の連携は、`work cycle` が標準出力に出すコメントファイルのパスから仕事を特定し、結び付いた issue へ投稿します。
投稿したコメントが受信側から戻ってきても、本文が同じなら仕事は起きません（投稿から 24 時間以内、1 件につき 1 度）。
本文を書き換えて投稿する連携では見分けられないので、受信側で自分の投稿を除いてください。
仕事が完了すると、結び付いた issue は索引で `close-requested` になり、実際のクローズは外部連携が行います。
完了後の遅着コメントは仕事を再開せず、journal と索引の `unhandled` に記録します。
`work archive --dir C:/work/estimate --id w1` で完了した仕事を保管した後も、結び付けと遅着コメントの記録は残ります。

### 返信を予約する

返信相手と想定分岐を UTF-8 の JSON ファイルに書き、`work add --dir C:/work/estimate --reservation-file reservation.json`
で登録します。下の例を `reservation.json` として保存できます。各分岐には固有の `key`、条件の説明 `condition`、
返信の意図 `intent` または素案 `draft` を書きます。`arrange` には変えてよい要素と触れてはいけない要素を列挙できます。

```json
{
  "target": {"channel": "gitlab", "counterpart": "見積りの依頼元"},
  "branches": [
    {"key": "accept", "condition": "先方が了承した", "draft": "ありがとうございます。"},
    {"key": "decline", "condition": "先方が見送った", "intent": "検討へのお礼を伝える"}
  ],
  "arrange": {"allowed": ["挨拶や言い回し"], "forbidden": ["金額変更"]},
  "form": "free"
}
```

| `form` | 依頼文でエージェントに指示する処理 |
|---|---|
| `free`（既定） | 分岐の意図や素案に沿って、許された範囲で返信を整える |
| `state-machine` | 定義の状態遷移と遷移条件に従う |
| `hybrid` | 流れは定義に従い、各状態の処理はアレンジ範囲と共通 policy の内側で判断する |

`state-machine` と `hybrid` では `machine` に定義名を指定します。定義の参照先はワークスペースの
`.statemachine/<名前>/workflow.yaml` です。

会話の実例からも登録できます。仕事の依頼や出来事で会話例を示すと、エージェントが条件や返信の意図、アレンジ範囲を
抽出して `kind: "pattern"` の提案を書きます。提示された案を確認し、質問番号を添えて `q1 登録する` のように答えると、
自由対応形式で登録されます。

返信が出来事として届くと、類似度順の分岐候補が依頼文に載り、エージェントが最終判定して下書きを提案します。
通常は送信前に下書きを確認し、質問番号を添えて `q1 送る` と答えると次の `act` が送信します。
`send_permission: "auto"` を登録時に指定した場合や、実績により自動送信へ卒業した場合は、経路が承認ポリシーに含まれていれば範囲内の返信を自動送信します。
自動送信を決めた時点の返信文案を正規化して SHA-256 ハッシュを保存し、送信直前に照合します。一致しなければ現在の文案を下書きとして確認に回し、`policy report` に記録を表示します。
GitLab への返信は `hub-comment.txt` を使う既存のコメント配送経路に載せます。静穏時間中の送信は保留し、
前回の送信結果が不明な場合は再送しません。送信は仕事ごとに直列化され、前の送信が終わるまで
新しい返信は作りません。結果不明の送信は、届いたかどうかを人が確かめてから
`work resolve-send --id <仕事ID> --result sent|not-sent` で照合を記録すると、仕事が再び起きて続けられます。
分岐に当てはまらない反応や、アレンジの範囲を超える内容は、
理由を添えて下書きで止め、人の判断を待ちます。

卒業と降格は、送信の完了をヒットとし、却下・停止・結果不明を外れとして集計します
（確認への了承は、送信が完了するまで数えません）。
既定では 5 件以上かつヒット率 80% 以上で卒業し、卒業後は卒業してからの実績が
3 件以上かつ 50% 未満で確認ありに戻ります。
登録時に明示した自動送信は降格の対象外です。

### 登録済みパターンを改訂して再判定する

改訂する項目を返信予約と同じ形式の UTF-8 JSON に書き、仕事 ID を指定します。
指定した項目は項目ごとに置き換わるため、たとえば `branches` には残す分岐も含めて全件を記載します。
下書きの確認や送信結果の照合が残っている場合は、それらを済ませてから改訂します。

```sh
python3 tools/goalie/goalie.py work pattern revise --dir ./workspace w1 --reservation-file revision.json --reason "了承の条件を明確にする"
python3 tools/goalie/goalie.py work pattern rejudge --dir ./workspace w1
```

改訂日時、変更前後の値、理由に加え、改訂直後の判定件数・通過件数・不合格ケース ID が
仕事の `state.json` の `pattern.revisions` に残ります。集計には改訂時点の卒業・降格の対象期間を使います。
人の判断と食い違った文案は `judgment-tests.jsonl` に残り、記録済みの分岐キーが現在も有効か、
元の本文に現在の禁止要素が含まれるかを自動で判定します。
`work pattern rejudge` は現在の改訂番号、件数、通過件数、不合格ケースの ID・元の分岐・本文・期待値を JSON で表示します。
分岐の選び直しで判定が変わり得る不合格ケースの ID は `pending` に表示します。

本番ではエージェントが出来事を読んで分岐を選びます。過去の文案について人が選んだ分岐を記録するには、
改訂後に現在の改訂番号と選択理由を指定します。該当する分岐がない場合は `--branch ""` を指定します。

```sh
python3 tools/goalie/goalie.py work pattern rejudge --dir ./workspace w1 <ケースID> --revision 1 --branch accept --reason "口頭で了承を確認した"
```

手動で選んだ分岐、理由、送信可否の結果は、改訂ごと・ケースごとの履歴に追記します。
卒業・降格のゲートには自動判定の結果だけを使います。`policy report --dir <仕事フォルダ>` で通過率を確認でき、
次の `act` が同じ集計で委任を評価します。判定テストは既定で卒業・降格それぞれの対象期間に 3 件以上ある場合にゲートに効き、
通過率が 80% 未満なら卒業を見送り、卒業後に 50% 未満なら確認ありに戻します。

### 対応パターンの候補を見る

`work cycle` の定期評価で、判断記録に同じ状況と対応の組が 3 件以上あると、返信パターンの候補を提案します。
安定した自由対応パターンには、形態の卒業候補を提案します。各コマンドに `--dir <ワークスペース>` を指定します。

- `proposal list --kind pattern` で確認待ちの候補を一覧し、`proposal show <候補ID> --kind pattern` で内容と根拠を確認します。
- 返信パターンの候補は `proposal approve <候補ID> --kind pattern --counterpart "<返信相手>" --reason "<理由>"` で自由対応の返信予約として登録します。
- 形態の卒業候補は `proposal approve <候補ID> --kind pattern --form state-machine --reason "<理由>"` で変換の仕事を登録します。
  `--form hybrid` で混成形式も選べます。元のパターンの切り替えは変換の仕事で扱います。
- `proposal reject <候補ID> --kind pattern --reason "<理由>"` で却下を記録します。却下した候補の再提示はありません。

### Phase 3 の実装範囲

- 既存の目標からワークスペースへ手作業で移行する手順と、旧形式を検出したときの案内を用意しました。移行ヘルパーは用意しません。
- `work cycle` に Discovery の評価サイクルを組み込みました。承認した提案は `discovery.target_workspace` のワークスペース
  （省略時は提案元）に仕事として登録し、出典が重なる仕事があれば追記します。
- 結び付きの無い issue へのコメントをワークスペースに配送すると、その issue の仕事を登録します。
- 判断記録から対応パターンの候補を自動で見つけ、`proposal --kind pattern` で採否を記録できます。自由対応パターンの形態の卒業も候補として提案します。

## 目標を作る

1. 目標のフォルダを作ります。名前は、ハブの issue で呼びかけるときに使います（空白と【】は使えません）。

   ```powershell
   python C:\tools\goalie\goalie.py goal init --dir C:\work\goals\estimate --name 見積り
   ```

2. `goal.md` に、目標と**完了の条件**を書きます。
3. Copilot アプリで、このフォルダをプロジェクトとして開き、自動実行を 1 つ作ります。貼るプロンプトは
   `goalie.py system prompt` が出します。ローカル Automation のカスタム CRON で、まず 15 分間隔（`*/15 * * * *`）を試します。分単位の指定が通るかは実機未確認です。

   ```powershell
   python C:\tools\goalie\goalie.py system prompt --dir C:\work\goals\estimate
   ```

4. ツールを止めるフックを置きます（下の「ツールを止める」）。

   ```powershell
   python C:\tools\goalie\goalie.py system hooks --dir C:\work\goals\estimate
   ```

5. [`dags/goalie-tick.example.yaml`](./dags/goalie-tick.example.yaml) を Dagu のワークフローの置き場にコピーし、
   名前・`GOAL`・パスを直します。目標ごとに 1 つ置きます。
6. [`dags/goalie-listen.example.yaml`](./dags/goalie-listen.example.yaml) を 1 つだけ置き、`GOALS`（目標のフォルダを並べた
   親フォルダ）とパスを直します。目標がいくつあっても 1 つで足ります。
7. 一度ハブの issue の今のコメントを読み飛ばします（今あるコメントを覚えるだけで、何もしません）。

   ```powershell
   change-watch --plugin gitlab_hub --config <設定> --connections <接続設定> get --source gitlab-hub-notes --consumer goalie --no-jitter
   ```

最初の tick で目標が動き出し、計画やメモを作って、報告か質問をハブの issue に書きます。

## 話しかける

ハブの issue に、1 行目を `【名前】` で始めたコメントを書きます。

```text
【見積り】 前提は B で進めてください
```

次の tick で目標が起き、このコメントを読んで続きを進めます。目標が書くコメントは `【名前より】` で始まります。

| 書き方 | 意味 |
|---|---|
| `【見積り】承認 a3` | 承認待ちの a3 を動かしてよい。次の片付けで動き、結果がハブの issue に書かれる |
| `【見積り】却下 a3 まだ早い` | a3 は動かさない。理由は目標に伝わる |
| `【見積り】q2 B で` | 質問 q2 への返事 |
| `【見積り】…` | それ以外はふつうの話しかけ |

承認待ちは、決めた日数（既定 7 日）返事が無いと取り下げます。

## 目標が書ける提案

エージェントは作業を終える前に、目標のフォルダの `outbox/` に提案を 1 件 1 ファイルの JSON で書きます。

| 提案 | 例 | どうなるか |
|---|---|---|
| メモ | `{"kind": "note", "body": "…"}` | `notes/` の日ごとのファイルに 1 行足す。次に起きたときの依頼に載る |
| 報告 | `{"kind": "act", "action": "hub.comment", "body": "…", "why": "…"}` | ハブの issue にコメントする |
| コマンドを動かす | `{"kind": "act", "action": "run", "name": "publish", "input": "…", "why": "…"}` | policy.json に登録したコマンドを、決めた段（すぐ動かす・承認を頼む）で動かす。`input` は標準入力に渡る。結果は次に起きたときに届く |
| 質問 | `{"kind": "ask", "question": "どちらで進めますか", "options": ["A", "B"], "recommendation": "B", "reason": "作業時間が短いため"}` | ハブの issue に番号（q1 …）、選択肢、推奨と理由を書く |
| 次に起きる時刻 | `{"kind": "wait", "until": "2026-11-25T09:00"}` | その時刻を過ぎた最初の tick で起きる（タイムゾーンを書かなければこの PC の時刻） |
| 完了 | `{"kind": "done", "evidence": ["…"]}` | 完了の検査があれば動かし、通れば終わる。無ければ「確かめてください」と書いて止まる |

質問には `recommendation`（推奨する選択肢）と `reason`（理由1行）が必須です。選択肢を指定した場合、
推奨はそのいずれかと一致させます。選択肢を省略する場合も、推奨には空でない文字列を書きます。
`act` の作用が `ask` の場合は、承認を頼む理由を `why` に書く必要があります。

時刻を決めなければ、次は返事が来るまで起きません。提案を 1 件も書かずに終わった回は、届いていた返事を戻して
やり直します（2 回まで。それでも無ければ捨てて記録します）。

## やってよいことを決める（policy.json）

```json
{
  "actions": {"hub.comment": "auto"},
  "commands": {
    "publish": {"run": ["python", "C:/tools/publish.py"], "level": "ask", "description": "下書きを共有フォルダに置く", "timeout": 600}
  },
  "approvals": {"reply_auto_send_channels": ["gitlab"]},
  "approvers": [],
  "approval_expire_days": 7,
  "quiet_hours": "22:00-07:00",
  "wake_per_day": 24,
  "wake_per_hour": 6,
  "delegation": {
    "ask_auto_follow_hours": 0,
    "precedent_limit": 3,
    "pattern_graduation_min_count": 5,
    "pattern_graduation_min_rate": 0.8,
    "pattern_demotion_min_count": 3,
    "pattern_demotion_rate": 0.5
  },
  "done_check": ["python", "C:/tools/goal-checks/estimate_done.py"]
}
```

- `actions`：ハブへの報告（`hub.comment`）を `auto`（聞かずに書く）・`ask`（承認されてから書く）・`deny`（書かない）の
  どれにするか。ここに書いても、知らない作用は通しません。
- `commands`：目標に動かしてよいコマンドを名前で登録します。`run` はコマンドと引数のリスト（シェルは通しません）、
  `level` は `auto`・`ask`（既定）・`deny`、`description` は承認を頼むときと依頼文に出す説明、`timeout` は秒です。
  コマンドは目標のフォルダで動き、提案の `input` を標準入力（UTF-8）で受け取ります。登録していないコマンドは動きません。
  コマンドは、ウィザードの「検査・設定コマンドを承認・登録する」で明示登録したもの（下の「設定コマンドの明示登録」）だけ
  承認を出して動かします（`auto` も同じ）。登録が無い・登録と違うコマンドの提案は、承認を出さずに断ります。
  承認には名前・入力に加えて `run` の内容・`level`・`timeout`・登録も固定します。承認の後（`auto` なら提案の後）に
  どれかを書き換えたり、スクリプトを差し替えたり、登録し直したりしたら、その承認では動かさず、もう一度提案して
  もらいます。この版より前に出した承認待ちのコマンドも動かしません（もう一度提案してもらいます）。
  `run` が目標のフォルダ（エージェントが書ける場所）のファイルを実行する形は登録できません（下の「実行してよい形」）。
- `approvals.reply_auto_send_channels`：卒業済みまたは `send_permission: "auto"` のパターンで、範囲内の返信を
  自動送信できる `target.channel` の一覧。`approvals` を省略すると `["gitlab"]` が適用されます。
  空の一覧や、空白だけの文字列・文字列以外を含む不正な一覧では全経路で人の確認が入ります。
  一覧にない経路のために確認に回した返信は、`policy report` に件数・分岐・経路を表示します。
- `approvers`：承認・却下できる GitLab のユーザー名。空なら、人が書いたコメントならだれでも。
- `approval_expire_days`：承認待ちを取り下げるまでの日数（0 なら取り下げない）。
- `quiet_hours`：コメントを書かない時間帯（日をまたいでよい）。この間の報告・質問・承認の依頼は溜めておき、明けてから
  まとめて書きます。空ならいつでも書きます。
- `wake_per_day`：1 日に起きてよい回数。使い切ると、その日は起きません（0 なら上限なし）。
- `wake_per_hour`：直近 1 時間に起きてよい回数（既定 6、0 なら上限なし）。相手の自動返信とのやりとりが止まらなくなったとき、
  1 日の回数を使い切る前に止めます。届いた用件は残り、上限が明けた後の回で続きから進みます。
  どちらの上限でも、待っている用件があるときは止めたことを 1 度だけコメントで知らせます。
  いまの回数は `goalie.py goal show` に出ます。
- `delegation.ask_auto_follow_hours`：未回答の質問を推奨で進めるまでの時間（既定の 0 は無効）。
  `auto_follow: false` の質問や、受け付け確認・パターン登録・返信送信の確認は対象外です。
  自動追従の後も、同じ質問番号への返信で回答を上書きできます。
- `delegation.precedent_limit`：依頼文に載せる前例の最大件数（既定は 3、0 で無効）。
  ワークスペース全体の人の判断から関連する前例を探し、推奨と異なった判断を優先します。
  前例に従うときは ID と理由を記録し、異なる判断をするときは通常どおり質問します。
  作用の承認段はこれまでどおり policy に従います。
  却下のときに書いた理由（「却下 a1 納期が未確定」）も前例に載ります。非共有の仕事の理由は、ほかの共有の仕事には載せません。
- `delegation.criteria`：[判断基準](#判断基準を使う)を依頼文に載せるか（`enabled`、既定 `true`）と最大件数
  （`prompt_limit`、0〜3、既定 3）。書き方が違うときは載せず、仕事はそのまま続けます。
- `delegation.pattern_graduation_min_count` と `delegation.pattern_graduation_min_rate`：返信予約の卒業に必要な件数とヒット率。
  `delegation.pattern_demotion_min_count` と `delegation.pattern_demotion_rate` は、卒業してからの実績で
  確認ありへ戻す件数とヒット率の境目です。
  これらの閾値を省略すると、上の例に示した既定値が適用されます。
- `done_check`：完了の検査。目標のフォルダで動かし、終了コード 0 で完了にします。空なら、完了は人が確かめます。
  ウィザードで明示登録した版だけを動かし、登録が無い・登録と違う・目標のフォルダ（エージェントが書ける場所）の
  ファイルを実行する形なら動かさず、完了も認めません（理由をコメントに書きます）。
  **移行の注意**: この版から、完了の検査は登録するまで動きません。以前の例の `["python", "check.py"]` のように目標の
  フォルダの中のスクリプトを指す書き方は登録もできません。スクリプトを依存一式ごと目標のフォルダの外の専用の
  フォルダ（例 `C:/tools/goal-checks/`）に移して絶対パスで書き、ウィザードで登録してください。止まった検査を例外
  として通す方法はありません。
- `proactive_per_day`・`proactive_idle_min`・`tools`：下の「手の空いた時間に調べる」と「ツールを止める」。
- 候補を適用する前に `python goalie.py policy simulate --dir <ハブまたは目標フォルダ> --candidate <候補policy.json>`
  で承認履歴に対する判定を比較できます。ハブでは索引に載っている仕事も対象です。
  `state.json` の承認と `journal.jsonl` の承認行はそれぞれ 1 件として数え、段が変わる例は遷移ごとに
  ID と作用名（`run` は登録コマンド名）を最大 5 件表示します。作用名や必要なコマンド名の記録が無い行は評価不能に数えます。
  返信経路は、ポリシー外で確認に回して経路が journal に残った行の許可・不許可を集計します。
  送信済み行には経路の記録が無く、経路付き行には返信 ID の記録がありません。
  結果は承認と返信の経路ごとに、評価した件数を添えて表示します。評価した記録が 0 件の経路は
  「未確認」と表示し、影響が無いとはみなしません。差の有無は、評価できた件数と比べた対象の範囲に限って
  表示します。承認経路は「承認経路: 評価したN件で承認区分（auto / ask / deny）の差なし」または
  「承認経路: 評価したN件中 承認区分の判定差あり X 件」、返信経路は「返信経路: 評価したN件で送信可否の差なし」
  または「返信経路: 評価したN件中 送信可否の判定差あり X 件」と表示します。評価不能の行は評価した件数に含めません。
  不正な候補はエラーになり、シミュレーションはポリシーや履歴を書き換えません。

実行してよい形（`done_check`・`commands` の `run`、受け箱の `targets.json` の `steps.check`・`hub_steps.check`・
Kiro の `command`・`usage_command` に共通）: これらは人が書く設定（エージェントは書けない）ですが、書いただけでは
動かず、ウィザードで明示登録したものだけが動きます（下の「設定コマンドの明示登録」）。作業フォルダ（目標の
フォルダ・振り先のフォルダ）・受け箱・ハブ・登録した振り先のファイルを実行する形は登録もできません。一覧は下の
「実行経路の棚卸し」にあります。

- 止める: 実行ファイルが作業フォルダの中にある（相対パス・絶対パス・リンクの実体のどれでも）か相対パス、
  作業先のコードを動かす実行器（`make`・`npm`・`pytest` など。書いた名前と実体の両方で見分けます）、
  `python`・`node` などの汎用の実行器で、スクリプトが無い・スクリプトの前にオプションがある（`-c`・`-m` など）・
  スクリプトが作業フォルダの中か相対パス、その他の実行ファイルでも 2 番目の引数が作業フォルダの中（か相対パス）の
  コードのファイル（`.py`・`.js`・`.sh` など）。汎用の実行器でない実行ファイルの相対パスの引数が、起動先・作業フォルダ
  の中にある既存のファイルを指す形（拡張子の無いファイル・`./x`・`sub/x` も。登録の後に置かれたファイルも実行の直前に
  止めます）。振り先・目標のフォルダをウィザードで直接開いたときも、上のフォルダにあるハブとその受け箱・全ての振り先を
  作業フォルダと同じに扱います。振り先の表（`targets.json`）があるのに読めないときは、確かめられないので登録も実行も
  しません（確認待ち）。
- 通す: 作業フォルダの外のスクリプトを絶対パスで指す汎用の実行器（例 `["python", "C:/tools/goal-checks/estimate_done.py"]`）、
  PATH 上の専用の実行ファイル（作業フォルダの外のデータのファイルを引数に渡すのは構いません。作業フォルダの中を
  絶対パスで指す引数は、データかコードか見分けられないので止めます）。

## 推奨と人の判断を答え合わせする

```bash
python goalie.py policy report --dir C:/work/goals/estimate
```

レポートは保存済みの状態を読み取り、承認と質問それぞれの件数・ヒット件数・ヒット率、作用別の承認ヒット率、
外れた決定の ID・内容・推奨・決定者・日時を表示します。承認の集計対象は、人が決定し、現在の状態が
`approved` または `rejected` の作用です。承認はヒット、却下は外れです。質問では、前後の空白と文末の句読点を除き、
全角・半角や大文字・小文字の違いを吸収して照合します。回答全文が推奨と一致するか、回答の先頭に推奨があり、
直後に空白や区切りの句読点があればヒットします。複数語の推奨 `案 B` に対する `案 B で` もヒットです。
質問のヒット率は人の回答で集計し、自動追従を覆した場合は人の回答で判定します。
journal から自動追従と覆しの件数を表示し、返信予約の記録があれば処理件数・ヒット率・現在の委任段階も表示します。

自動実行ポリシーを見直すときは、件数と外れた決定の内容を併せて確認し、ヒット率が低い作用は `ask` を維持します。
判断が安定している作用は、実行の影響も確認して `auto` への変更を検討します。Discovery の `auto_execute` は別の設定項目です。

Discovery の `proposal approve` / `proposal reject` で人が直接決める経路は答え合わせの対象外です。

## 判断基準を使う

「どんなときに、どう判断するか」を 1 件 1 枚の Markdown にして、goalie に使わせます。書くのは、条件・例外・根拠・
未確認の点です。自分で言葉にしにくいときは、`grill-with-docs` スキルに「判断基準を聞き出して」と頼むと、具体例を
比べる質問から 1 枚を作れます。過去の判断が割れた理由を調べたいときは、下の [履歴から判断基準を作る](#履歴から判断基準を作る) を参照してください。

```bash
python goalie.py policy criteria import docs/judgment/返信.md --dir C:/work/hub    # 仮説として取り込む
python goalie.py policy criteria show jc-3f2a91c07be4 --dir C:/work/hub            # 全文を確かめる
python goalie.py policy criteria approve jc-3f2a91c07be4 --dir C:/work/hub --reason "確かめた"
python goalie.py policy criteria list --dir C:/work/hub
```

- 承認した基準だけを、依頼と似た順に最大 3 件、前例の前に載せます。承認の要否（`auto` / `ask` / `deny`）は変わりません。
- 基準は `criteria/<ID>.md` に置きます。直接直せますが、承認した後に内容を変えると、承認し直すまで使いません。
- 基準に従った推奨を 2 件覆すと、使うのを止めます。`list` に理由が出るので、直してから承認し直すか `reject` します。
- `visibility: private` の基準は、非共有の投稿から登録した仕事だけに載せます。自分で登録した仕事にも使うなら、
  社名や非公開の話を除いて `public` にします。
- `criteria/` は `system backup` の対象外です。残したい基準は、ふだんのバックアップに含めてください。

### 「今日」で必要なときだけ答える

本人専用のワークスペースで「今日」のボタンが有効なら、通常の同期で「判断の確認（任意）」が最大 1 問出ます。
通知はありません。答えずに仕事を続けられます。**1 日 1 問、直近 7 日で 3 問まで**です。同じ話題は少なくとも 14 日空け、同じ記録では再度聞きません。

| 表示された操作 | 次の同期で起きること |
|---|---|
| 基準にする | 同じ問いと回答が続いたときだけ表示します。画面の条件と判断を共有可能な基準として承認します。実行の権限は変わりません |
| A・B | 選んだ判断を仮説として下書きします。承認するまでは使いません |
| 条件がある・あとで整理する | 追加の質問は止めます。「今日の判断の続きを整理したい」と頼むと、その話題から再開できます |
| 今後は聞かない | この話題を以後の質問から外します |

同じ人の判断が 3 件以上続く、別々の案件で同じ修正をする、道具や振り先を何度も選び直すといった場面を拾います。
承認済みの基準を覆したときや、業務係が同じ入力で成功と失敗の両方を見つけたときは、1 件の問題でも見直しの候補になります。
静かな時間や実行の確認待ちがあるときは新しい質問を控えます。前回の出題後に人の判断・回答や元資料の確認がなければ、日付が変わっても新しい質問を出しません。
「今日」の返信・調査では、関連する公開可能な承認済み基準を最大 2 件まで依頼文に反映します。基準が変わると旧承認は使えません。
質問だけを止める場合は既存の `policy.json` の `delegation.criteria.questions_per_day` を `0` にします。

### 履歴から判断基準を作る

`install.py` の「リポジトリ内スキル」で `tacit-knowledge` を選びます。既存環境では `install.py` をもう一度実行してスキルを更新します。
Copilot または Kiro に、対象のワークスペースと判断の場面を伝えます。

> tacit-knowledge で C:/work/hub の社外返信について、判断が割れた組を一つ選んで。違いを一問ずつ聞き、別の例で確かめて goalie 用の判断基準カードを下書きして。

「毎回追加している指示を手順にしたい」といった依頼でも始められます。
候補は手動でも確認できます。最初のコマンドは保留した話題、繰り返しや訂正を含む候補を優先順に、次は判断が割れた組を表示します。
どちらも読み取りだけで、質問の回数には入りません。

```bash
python goalie.py policy criteria candidates --dir C:/work/hub --review
python goalie.py policy criteria candidates --dir C:/work/hub --explain
```

比べるのは、同じ種類の承認・選択肢が同じ質問・提案の採否です。選択肢に無い自由記述の回答と、出典を確かめられない判断は除きます。

履歴が無ければ最近の一件から始められます。[カードの例](../../.github/skills/tacit-knowledge/assets/weekly-zero-criterion.md) のように
条件と例外を分け、確認できた範囲を根拠に残します。内容と公開範囲を確認したら上の手順で取り込み、承認してください。
基準が止まったら、同じスキルに「この ID の基準が外れた例から、見落とした条件を調べて」と頼めます。

承認後にその基準に従った推奨を人が覆した例は、基準の ID で調べられます。再承認すると、それ以降の分だけが対象です。
出典を現在確認できない仕事は表示しないため、利用停止の件数より少ない場合があります。

```bash
python goalie.py policy criteria overrides jc-3f2a91c07be4 --dir C:/work/hub
```

## 手の空いた時間に調べる

起こす理由が無くても、利用者とのやりとりが `proactive_idle_min` 分（既定 120）無ければ、1 日 `proactive_per_day` 回
（既定 0 = しない）まで、目標を起こして調べものをさせます。

```json
{"proactive_per_day": 2, "proactive_idle_min": 120}
```

- この回は読むだけです。書ける提案はメモ・質問・次に起きる時刻だけで、報告・コマンド・完了は捨てます。
- フックが、ファイルを作れる先を `notes/` と `outbox/` に絞り、`tools.shell_allow` のコマンドも止めます。
- `quiet_hours` の間と、決めた時刻がすぐ先にあるときは起こしません。`wake_per_day` と `wake_per_hour` の回数にも数えます。

## 蓄積から次の仕事を見つける（Discovery）

`posts harvest` は許可されたソースから候補を拾い、`.goalie/discovery/` の索引に保存します。手が空いたときの
`tick` で候補を評価し、`act` が受け付けた提案をキューに入れます。Phase 1 は全件が承認待ちになり、
承認後の `act` が仕事を登録します。登録先の目標や業務係が既存のループで進め、結果は提案元の
`.goalie/discovery/history.jsonl` に残ります。

Phase 2 の意味検索の第1段階では、標準ライブラリのみでローカル索引の候補間の TF-IDF
コサイン類似度を計算します。出典を確認済みの候補が 20 件を超える場合、評価資料に関連候補を
最大 10 件追加し、類似性の高い候補を同じ行にまとめます。提案の `sources` には各出典の表記を
個別に指定します。sqlite-vec などのベクトル永続化は後段で扱います。

評価の依頼文には、似た提案を過去に見送った理由も最大 5 件載せます。事情が変わっていれば同じ提案も出せます。
非共有の提案、出典を確かめられない提案の理由は載せません。

### 設定

目標の `policy.json` に次のように設定します。既存の目標は `discovery` 節を省略できます。

```json
{
  "proactive_per_day": 1,
  "discovery": {
    "enabled": true,
    "auto_execute": [],
    "proposals_per_day": 5,
    "max_pending": 0,
    "require_approval": ["medium以上", "external"],
    "collectors": {
      "goalie": {"enabled": true, "paths": ["C:/work/goals/estimate"]},
      "plans": {"enabled": true, "paths": ["C:/work/project/docs/plans"]},
      "skill_feedback": {"enabled": true, "paths": ["C:/work/agent-home/skill-registry.json"]},
      "vault": {"enabled": false, "paths": ["C:/work/Work Notes"], "vault": "Work Notes", "mode": "auto"}
    },
    "goal_root": "C:/work/goals",
    "routine_dir": "C:/work/goals/routines"
  }
}
```

| 項目 | 型・既定 | 意味 |
|---|---|---|
| `enabled` | boolean、`false` | 収集、評価、新規提案の受付、承認済み提案の新規登録を有効にする。停止中もキューの表示と登録済みの仕事の結果照合はできる |
| `target_workspace` | パス、省略時は提案元ワークスペース | ワークスペースからの提案を仕事として登録・追記する先 |
| `proposals_per_day` | 0 以上の整数、`5` | 目標単位の 1 日の受付上限。0 で新規受付と評価を止める。提案を受け付けた日で数える |
| `max_pending` | 0 以上の整数、`0`（無制限） | 日次の受付上限とは別に、日をまたいで承認待ち（`pending`）の件数を制限する。上限に達すると承認待ちになる提案は受け付けず、ファイルも書かないため、空きができれば再評価で再提案できる。自動承認される提案は対象外 |
| `auto_execute` | 文字列配列、`[]` | Phase 2 で有効。許可条件は `readonly` と `small/local-write`。前者はリスク、後者は規模とリスクの組で照合する |
| `require_approval` | 文字列配列、`["medium以上", "external"]` | `medium以上` は `medium` と `large`、`external` はリスク区分との一致。自動承認の条件より優先する |
| `check.enabled` | boolean、`false` | 提案の題・理由・出典の要約を Kiro に渡して事前チェックする。受け箱の `targets.json` で `engine_switch.stage_engines.proposal_evaluation` を `kiro` にし、Kiro の予算も設定する |
| `check.per_day` | 0 以上の整数、`2` | UTC 日ごとのチェック呼び出し上限。同じ評価の提案はまとめてチェックする |
| `check.max_share` | 0〜1 の数値、`0.3` | チェックに割り当てる Kiro 日次予算の割合 |
| `check.wait_min` | 正の整数、`60` | 提案受付からチェック結果を待つ最長時間（分） |
| `collectors.<名前>.enabled` | boolean、下表 | ソースごとの有効化。省略したコレクタにも下表の既定を適用 |
| `collectors.<名前>.paths` | パスの文字列配列、下表 | コレクタが読めるルートまたはファイル。相対パスは目標フォルダ基準。実体に解決して範囲を検査する |
| `collectors.vault.vault` | 文字列、省略可 | CLI に渡す Vault 名または ID。CLI を使う場合は `paths` に Vault ルートを 1 つ指定し、そのルートと対応づける |
| `collectors.vault.mode` | `auto` / `files`、`auto` | `auto` は公式 CLI を優先し、CLI が使えない場合に直接読みに切り替える。`files` は直接読みを使う |
| `goal_root` / `routine_dir` | ディレクトリのパス文字列、省略可 | 管理対象の目標を並べる親フォルダと業務係の目標。相対パスは提案元の目標基準。登録先を解決できない承認済み提案は理由を記録して待つ |

| コレクタ名 | Phase 1 既定 | `paths` の既定と指定先 |
|---|---|---|
| `goalie` | 有効 | 自分の目標。複数の目標を読むときは個別に指定 |
| `plans` | 有効 | 未指定。対象リポジトリの `docs/plans` を指定 |
| `skill_feedback` | 有効 | `skill-feedback-digest` と同じ規則で解決した `<AGENT_HOME>/skill-registry.json`。解決できなければ未指定扱い |
| `prompt_assets` / `session_logs` | 無効 | 未指定。スニペットやスキルの置き場、または各ツールの履歴フォルダをそれぞれ指定 |
| `knowledge` / `git_todo` | 無効 | 未指定。文書の置き場、またはローカルリポジトリのルートを指定 |
| `codd_retro` / `ltm_use` / `moltbook` | 無効 | 未指定。振り返りの出力先、記憶のファイルやエクスポート、ナレッジの蓄積先をそれぞれ指定 |
| `vault` | 無効 | 未指定。Vault のルートを指定 |
| `posts` | 無効 | `paths` は指定不可。[集約マークダウンの読み込み](#集約マークダウンの読み込み)のルートを使用 |
| `operations` | 無効 | 未指定。`collectors.operations.paths` に受け箱を置いたハブ、または対象の目標・ワークスペースのルートを指定 |

任意のパスが未指定なら、そのソースはスキップします。評価を起こす条件は既存の
`proactive_per_day`、`proactive_idle_min`、`wake_per_day`、`wake_per_hour`、`quiet_hours` です。
`proactive_per_day` が既定の 0 なら収集だけが動きます。登録後の仕事には実行先の policy が適用されます。

#### 文書に書く期限

`knowledge` コレクタは、文書に書かれた期限を次の 2 つの書き方で読み取ります。期限が近いものや過ぎたものを候補にします。

```markdown
見直し期限: 2026-12-15
- 期限: 2026-12-20 ｜ リード: 14日 ｜ 申請書を出す
- 期限: 2026-12-24 | 発表資料を仕上げる
```

| 書き方 | 候補になる条件 |
|---|---|
| `見直し期限: YYYY-MM-DD` | 期限まで 7 日以内なら予告、過ぎたら期限切れ |
| `- 期限: YYYY-MM-DD ｜ リード: N日 ｜ 内容` | 期限まで N 日以内なら予告、過ぎたら期限切れ。リードを省略すると 7 日 |

- 区切りには全角の `｜` と半角の `|` のどちらも使えます。リードと内容は省略できます。
- 候補の該当箇所は、行番号、期限日、残りの日数（期限切れなら過ぎた日数）です。内容の文は候補に含めません。
- 完了チェック済み（`[x]`・`[X]`）や、`~~期限: …~~` のように取り消し線で消した期限は読み取りません。日付として正しくない値も読み取りません。

### 集約マークダウンの読み込み

goalie は、外の収集の仕組みが書いた**集約マークダウン**を読むだけです。Teams・メールなどからの取得と集約マークダウンづくりは goalie の外で行い、goalie は集約マークダウンを書き換え・移動・削除しません。

置き場所は `hub/.goalie/config/goalie.json` の `posts` に、共有と非共有に分けて絶対パスで書きます（以前の `intake` ブロックからの移行は[用意](#用意)を参照）。

```json
{
  "posts": {
    "public": ["C:/work/aggregated"],
    "private": ["C:/Users/you/aggregated-private"],
    "sources": {"teams": "public", "mail": "public"},
    "me": ["山田 太郎", "@yamada"]
  }
}
```

- `public` は共有してよい置き場所、`private` は DM など共有しない置き場所です。どちらも複数書けます。共有と非共有の置き場所は重ねられません。
- `sources` はソースごとの共有の上限です。未登録のソースは共有の置き場所でも非共有として読み、`posts check` に注意を出します。`private` で登録したソースが共有の置き場所にあれば、読まずに警告します。`sources` が未設定なら非共有として扱い、ウィザードの確認画面と `system doctor` に警告を出します。対話で保存を確定すると「すべて非共有」として `{}` を記録し、警告は出なくなります。明示の `{}` は警告しません（共有の置き場の投稿も非共有で処理し、未登録の注意も出しません）。確認だけ・中止・`--yes` では未設定のままです。形式不正・強制非共有への public 指定は設定エラーです。共有にするのは本人が明示的に `public` で登録したときだけです（ウィザードの再実行で自動登録しません）。
- チャット・DM は設定や共有の宣言にかかわらず常に非共有です。共有の置き場所では読まずに警告します。対象は `source` の名前にチャット・DM を含むもの（`teams-chat`・`teams-dm` など）と、Teams・会議の `source` で `channel`・`scope`・置き場所からのフォルダの途中に `chat`・`chats`・`dm` があるものです。
- 会議は既定で非共有です。共有するときは次を書きます（共有の置き場所に置くことと、取得元の `public` 登録も必要です）。取得元と種類の両方に当てはまる投稿は両方の設定が要ります。
  - 会議の取得元（`teams-meeting`・`meeting` など）: `"sources": {"teams-meeting": "public"}`
  - 種類が会議の投稿（`kind: meeting`）と、`source: teams` で `channel`・`scope`・フォルダの途中に `meeting`・`meetings` があるもの: `"kinds": {"meeting": "public"}`
- goalie が知らない種類（例: `kind: whiteboard`）も既定で非共有です。共有するときは `"kinds": {"whiteboard": "public"}` のように種類の名前ごとに登録します（大文字小文字・全角半角・`_` と `-` の違いは同じ名前とみなします）。会議は表記によらず `meeting` と書きます。DM などの固定の種類と既知の種類（`mail` など）は `kinds` に書けません。1 つの投稿に違う種類を重ねて書いたときは、全部が共有できる種類のときだけ共有になります。
- 種類（`kind`）は非共有に狭める目印として読みます。`dm`、共有にしていない `meeting` と未知の種類は、置き場所・`visibility`・取得元の登録にかかわらず非共有です。既知の共有の種類（`channel`・`mail` など）と `chat` は、種類だけでは共有にしません。過去に非共有と記録した投稿は、設定を変えても自動で共有に戻しません。次の操作で確認してから戻せます。

  ```powershell
  python goalie.py posts check --dir C:/work/hub --release-meetings        # 会議の投稿
  python goalie.py posts check --dir C:/work/hub --release-source teams     # 取得元の投稿すべて（--release-scope <scope> で絞れます）
  # 表示されたファイルを確かめ、取得・集約・goalie の定期処理を停止してから、同じ指定に確認番号を付ける
  python goalie.py posts check --dir C:/work/hub --release-meetings --confirm-release <確認番号>
  ```

  共有に戻す適用は人が自分の端末で実行します。エージェントのツールからは実行できません。確認番号は候補の同一性を確かめるもので、人の承認の代わりにはなりません。
  候補は、今の設定と置き場所で共有になる投稿だけです。非共有の置き場所にも写しがある投稿、`visibility: private` の投稿、チャット・DM は戻しません。競合や読み取りの異常がある投稿・取得範囲は保留します。作成済みの出来事・提案・非共有側のまとめは非共有のまま残ります。意図して非共有にしていた投稿も候補に出るので、ファイルを確かめてから確定してください。
- 「今日」が読む取得元は `today_pilot.sources` で、集約の `source` と完全一致します。ウィザードの既定は `teams-chat`・`teams-channel`・`teams-meeting`・`mail` です。保存済みの値が以前の既定 `["teams", "mail"]` ちょうどのときだけ、ウィザードの再実行でこの既定へ合わせます（手編集した設定ファイルでは取得元の並びだけを書き換え、場所を特定できなければ `.new` に出します）。Copilot への配信ありで保存している場合は自動では合わせず、確認画面の「今日のページ」で `2` を選び直して取得元を確認したときだけ合わせます。手で変えた値は変えません。`today_pilot.sources` に名前を足しても共有の許可にはなりません。共有は `posts.sources` の登録どおりで、チャット・DM は常に非共有、会議は既定で非共有、未登録の `teams-channel` は非共有のままです。
- 非共有の置き場所から読んだ投稿は、ファイルの書き方にかかわらず非共有として扱います。共有の置き場所に `visibility: private` のファイル・投稿があれば、読まずに警告します。
- 非共有の置き場所は Vault・同期フォルダ・Git の外に置きます。ウィザードは非共有の置き場所に、全件を Git から外す `.gitignore` を置きます。
- `me` は本人の呼び名です。印付けと、出来事一覧の本人宛ての判定に使います。
- 初期設定ウィザードの「Teams・メールの読み込み」の「共有の書き出しフォルダ」「非共有の書き出しフォルダ」「自分の呼び名」で指定できます。さらに前の設定（`.goalie/intake.json`、旧ブロックの `teams`・`wiki` など）は読みません。置き場所は選び直してください。

#### 集約マークダウンの形式

1 ファイルに複数の投稿（1 スレッドなど）を書くか、1 ファイルに 1 投稿を書きます。文字コードは UTF-8 です（BOM 付き・CRLF も読みます）。
外部の集約スクリプトが `<!-- post {...} -->` で JSON の属性を出力する形も読み取ります。`at`・`share`・`container`・`subject` はそれぞれ投稿日時・共有区分・場所・題へ読み替え、`url` と宛先 `to` を保持します。詳しくは [集約マークダウンの書き出しガイドライン](../../docs/guides/goalie-posts-guideline.md#goalie-が読める書式) を参照してください。

集約Markdownの書式・投稿メタデータは外の集約側が所有します。Goalie は読み取り専用で、保存済みの投稿属性を生成・移動・変換・追記しません。インストール済みの Goalie が読む形式と属性は次のコマンドで参照できます（ハブ不要）。

```sh
python goalie.py posts format
```

[読み取り仕様](setup_assets/posts-format.md) と [書き出し・運用ガイド](../../docs/guides/goalie-posts-guideline.md) を参照してください。HTML コメント形式、frontmatter 配列、単一投稿、属性行形式をそのまま読みます。投稿の必須は ID・日時・本文（明示削除は例外）、author は省略・空値でも警告しません。

ウィザードの開始メニュー **「集約Markdownの正規化（BOM・LF・コードフェンス）」**、または次のCLIは、指定フォルダ配下のMarkdownのUTF-8 BOMを除き、CRLF/CRをLFへ統一し、未終端のコードフェンスを確認します。通常の HTML コメント内の記号はコードフェンスとして扱いません。次の投稿境界の候補が無い場合だけ末尾に一致する閉じ記号を追加します。曖昧ならファイル全体を保留します。投稿メタデータの形式変換は廃止しました。

```sh
python goalie.py posts normalize --dir C:/work/aggregated         # 再帰的に確認だけ
python goalie.py posts normalize --dir C:/work/aggregated --details # コードフェンス保留の相対パス・理由
python goalie.py posts normalize --dir C:/work/aggregated --apply # 明示的に適用
python goalie.py posts check --dir C:/work/hub
```

適用前に集約処理を停止して同じアクセス権の場所に控えを取ります。UTF-8で読めないファイルやリンクは変更せず、変換不要なファイルはそのままです。通常運用は読み取り専用です。

- 必須の欄が欠けたファイル・投稿、読めない日時、未確定の ID（`?`・`unknown`・`TBD` など）の投稿は読まずに警告します。goalie は ID を採番しません。
- 投稿の同一性は `source:scope:id` です。各欄の `%` は `%25`、`:` は `%3A` に置き換えてからつなぎます。スレッドも `source` と `scope` の範囲で識別します。
- 投稿の `observed_at` → `updated_at` → `edited_at` → ファイルの `observed_at` → `updated_at` → 投稿の `posted_at` の順で最初にある時刻が版の日時です。古い版は無視します。
- 「同じ版の内容が競合しています（今回の集約同士）」は同じ投稿ID・版日時の集約ファイル同士に食い違いがあります。端末の `posts check` は比較先パスと相違項目名だけを表示します。「前回受理した版台帳との比較」は今回読んだ版が以前受理したハッシュと違う場合です。台帳は本文・各属性の値を持たず、欄ごとの短いハッシュだけを控えます。控えがある投稿の競合では、相違項目を欄名だけ表示します（控えの無い以前の台帳は、受理済みの内容と一致した読み取りで補完します）。この控えは観測用で、受理・保留の判断には使いません。本人の端末で原文と取得側を確認してください。台帳の削除や推測での採用・取込元の変更は行いません。古い版同士の競合がより新しい有効版で解消されれば、現在の競合としては警告しません。 台帳との競合や古い版の警告がそれぞれ10件を超える場合は既定で件数と代表3件を表示し、本当に直すべき集約側の警告を省略しません。台帳との競合も全件確認したい場合だけ `posts check --all-warnings` を使います。

外の集約を再生成し、集約側が正本だと本人が確認できている場合に限り、版台帳だけを受け直せます。通常は集約側で実際に変わった投稿の版日時を進めてください。同じ ID・同じ版日時でも表示・判定用属性や本文が違えば競合です。再受理前には取得・集約・Goalie の定期処理を停止し、ハブを控えてください。初回は直接再走査する確認のみ、確認番号で対象と版を固定した場合にのみ適用します。

```powershell
python goalie.py posts check --dir C:/work/hub --reconcile-source teams
# 上の確認番号をコピー（必要なら両方のコマンドに --reconcile-scope <scope> を追加）
python goalie.py posts check --dir C:/work/hub --reconcile-source teams --confirm-reconcile <確認番号>
python goalie.py posts check --dir C:/work/hub
```

元のMarkdown・既読・印・出来事の台帳・版日時・既存の非共有制限は変えません。版台帳に同一版の旧新ハッシュを記録し、以前の版を根拠にした派生物を安全に失効させます。新しい本文・属性は通常の差分処理の対象になるため、必要に応じて出来事一覧や提案が再評価されます。現在の集約同士の競合・投稿単位の読み取り異常・削除状態が食い違う競合は該当IDを保留し、ファイル単位の異常・欠落はその取得範囲（source/scope）を保留します。正常と確認できた他の範囲・投稿だけをまとめて受け直せます。取得範囲を特定できない異常がある場合は全体を止めます。確認番号が変わった場合は再度確認してください。確認画面には集約側の保留の種別・件数と代表ファイル・理由だけが出ます。台帳全削除や通常処理での自動再受理はしません。

集約の再生成で版の日時が過去に戻っても、受理済みの本文・有効属性のハッシュが完全一致し削除状態も同じ投稿は、最高到達版を保持したまま読めます。内容も違い「古い版を無視しました」となる場合は、本人が現在の集約を正本と確認したときだけ、上の両コマンドに `--reconcile-older` を追加できます。日付を戻した投稿を確認候補に含めます（同一版競合も対象）。確認した現在版の日時とハッシュを一緒に固定し、以前の最高到達版は保持します。承認した内容と異なる古い版や、以前の高い版の再到着は採用せず、本当に新しい版が最高到達版を超えたときに例外を解除します。削除済み同士は削除状態を維持したまま再受理できます。通常の再受理では復元・古い削除の採用はしません。再生成の途中である場合は実行しないでください。

どうしても削除状態を修復する必要があり、取得元で実際の削除・復元を確認できた場合に限り、`--reconcile-older --reconcile-deletion` を付けて候補を表示し、同じオプションと確認番号で明示適用します。復元・削除の候補件数を確認し、取得・集約・Goalieを停止してから実行します。集約同士の競合や読取異常は解除しません。最高到達版・既存の非共有制限・処理履歴を保持し、確認済みの日時とハッシュだけを受理する特例として記録します。
- 投稿日時・版の日時にはタイムゾーン（`Z` または `+09:00` など）が必要です。編集・削除時は版の日時を進めてください。同時刻は削除を優先し、同じ版で内容が食い違う場合は警告して保留します。
- 古い版や競合する版しかない場合、最新の本文は復元できません。会話の一部でも確認できない間は既存ノートの題名・要約・投稿欄を維持し、モデル判定と提案の新規依頼を保留します。最新の集約を復元すると再開します。
- 投稿のないファイルは `count: 0` にします。`updated_at` は任意で、版の日時の既定値として使います。未記載や古さだけでは警告しません。取得側の稼働監視は外の集約側で行います。廃止済みの取得範囲が「集約が見つかりません」と出たときは、通常の対話ウィザードの「Teams・メールの読み込み」で番号または all を選び、監視だけ解除できます（取得・集約とDaguを停止して確認）。Enter・自動設定・確認モードでは解除せず、投稿履歴は保持します。
- 非共有の投稿は、`posts.allow_private_copilot` が `true` のときだけ Copilot に渡します（要約・提案・ナレッジの対象になります。結果は非共有側にだけ書きます）。未設定は渡しません。対話の初期設定で保存を確定すると、未設定は `true` として記録します。`--yes`・確認だけ・中止・自動更新では書きません。`true` 以外の値は「渡さない」として扱います。非共有の投稿も、本人専用の Vault の出来事ノートには本文が、ハブの Discovery 索引や収穫結果には題名・パス・投稿 ID が残ります。ハブと Vault を Git で管理する場合は、リモートや同期先のアクセス権を確認してください。これは Copilot に渡さない設定でも同じです。
- 読み込みは、変わったファイル（更新日時かサイズが違うもの）だけを開きます。変わっていないファイルは、この PC に控えた前回の読み取り結果を使います。共有・非共有、版、競合の判定は毎回すべての投稿で行い、変化がなくても 1 日以内に必ず読み直します。更新日時を戻して同じサイズで上書きした変更は、その読み直しまで反映されないことがあります。
- ナレッジのまとめは、既存の投稿も含めた全件から話題を探します。本文から抜き出した話題の語も同じ場所に控え、変わった会話だけ抜き出し直します。
- 控えは投稿の本文（非共有を含む）の写しなので、ハブ・Vault の外の `%LOCALAPPDATA%\goalie\posts-cache`（Windows 以外は `~/.cache/goalie/posts-cache`）に置きます。元のファイルや置き場所の設定が無くなると、次に読んだときに控えからも消えます。フォルダごと消してもかまいません（次の回に全件を読み直します）。
- 投稿の版は投稿ごとに本文と属性から作ります。同じファイルに投稿が足されても、ほかの投稿は更新扱いになりません。

```sh
python goalie.py posts list --dir C:/work/hub    # 共有投稿を JSON で表示
python goalie.py posts list --dir C:/work/hub --include-private  # 非共有の本文も表示
python goalie.py posts check --dir C:/work/hub   # 設定・集約マークダウンの警告（あれば終了コード 1）と書式の棚卸し
```

出来事一覧・「今日」・印付けは、読まなかったものがあると件数を表示します。Dagu のログは警告種別・件数だけを 1 行にまとめ、警告があるだけでは通常処理を失敗にしません。「今日」は同じ種別が 10 件を超えたら件数と代表 3 件を表示します。 `posts check --summary --dir C:/work/hub` で現在の警告の種別・件数と「必須項目不足」の理由別件数を確認できます（詳細な投稿・パスや書式の棚卸しを出さない、警告ありなら終了コード 1）。詳細は通常の `posts check` で見ます。`posts` に書けるキーは `public`・`private`・`sources`・`me`・`allow_private_copilot` の 5 つだけです。未知のキー（以前の `archive_shared`・`teams`・`wiki` など）は読みません。これで共有の範囲が広がることはなく、未登録の取得元は非共有のままです。`posts check` はキー名を示して警告し、終了コード 1 を返します（通常の読み取り・`list` は止めません）。`system doctor` にもキー名だけの警告を 1 行出します（合否には数えず、設定も書き換えません）。共有したい取得元はウィザードの「Teams・メールの読み込み」で登録し直してください。

`posts check --dir C:/work/hub --reconcile-source teams-chat` は再受理の候補を確認します。候補が 0 件なら、まず「保留で除外した投稿のうち、前回受理した版台帳との同一版の競合」を確認してください。「必須項目不足」には投稿の本文や日時の欠落に加えて、投稿の境界や ID が確定できない場合も含みます。投稿を特定できればその投稿だけを保留します。ファイル全体の不備は同じ取得元・取得範囲のほかの投稿も保留にします。取得範囲を特定できない異常がある場合は候補の計算前に止まります。

`posts check` は警告の後に、集約マークダウンの書式の棚卸しを出します。置き場所ごとのファイル数・投稿数、形（1 ファイル 1 投稿・複数投稿・frontmatter なし・投稿なし・誤配置）、`schema_version`・`source` 別の件数（`schema_version` は読める版 `1` だけをそのまま出し、それ以外は「(その他)」。`source` は `posts.sources` に `public` で登録した取得元と、既知の汎用名（`teams`・`teams-chat`・`teams-channel`・`teams-dm`・`teams-meeting`・`meeting`・`mail`）だけ名前を出し、`private` で登録した取得元は「(非共有の取得元)」、それ以外は「(未登録)」。任意の未登録名は出さない。旧名 `teams` は既存データの互換のため残す。`visibility` の重複は読み取りと同じく最も厳しい値で数えます）、frontmatter の未知のキーと投稿の属性の未知のキー（キー名と件数。キー名は明示的に共有を確認できた場合に限り、共有側のフォルダにあって `visibility: public`・取得元が `public` 登録済み・誤配置でないファイルの分だけ出します。非共有側・誤配置・取得元が未登録・`visibility` の不正や欠落のファイルと、投稿節で非共有を宣言した投稿の分は「(非共有・未確認の分・名前は出しません)」の件数だけ。投稿の属性は見出しの直後の属性の並びを終わらせた 1 行だけを数え、空行の後や本文の行は数えません）、別名（`post_id`・`date` など）の使用、frontmatter の重複キー、BOM・CRLF のファイル数、`.md` 以外のファイルの拡張子別の件数（読まないもの。非共有の置き場の分は件数だけ）、読めないファイルの数です。置き場所は「共有1」「非共有1」のような番号で示し、題・投稿 ID・書き手・`scope`・パス・本文は出しません。走査の規則（ドットファイル・資格情報らしい名前・リンクをたどらない）は読み取りと同じです。共有の置き場にある誤配置のファイル（`visibility: private`・常に非共有の取得元や `channel`・`scope`・フォルダ・共有の上限が非共有の取得元）は、読み取りと同じく本文の節・属性を読まず、frontmatter のキー名・`source`・`schema_version` だけを数えて「誤配置（本文は読まない）」とし、投稿数には入れません。ファイルは行単位で読み、全体をメモリに載せません。棚卸しの揺れは警告ではなく、終了コードを変えません。実物との突き合わせの手順は[集約マークダウンの書き出しガイドライン](../../docs/guides/goalie-posts-guideline.md#想定書式と未確認の前提)にあります。

`policy.json` の `discovery.enabled` と `discovery.collectors.posts.enabled` を `true` にすると、
`harvest` が未完了の投稿から期限超過・3 日以内の期限（`post_due_soon`）、自分の担当（`post_assigned`）、返信待ち（`post_unanswered`）を拾います。
[出来事一覧方式](#出来事一覧で出来事を選んで提案を作る)では `posts.harvest` を `false` にして、`harvest` で拾うのをやめられます。

#### 候補作成バッチ（Copilot で印を付ける）

`harvest` は投稿の `assignee`・`due_at`・`needs_reply` だけを見るため、印のない投稿からは提案が出ません。
`goalie posts mark` は未処理の投稿を Copilot に読ませ、自分の担当・期限・返信待ちを判定させて、goalie の台帳に印を記録します。集約マークダウンには書き戻しません。

```sh
python goalie.py posts mark preview --dir C:/work/hub                      # 次に判定へ出す項目（版情報は更新し、依頼は送らない）
python goalie.py posts mark run --dir C:/work/hub --me "山田 太郎" --me "@yamada"
```

`run` は 1 回ごとに、前のバッチの結果を取り込んで印を記録し、未処理があれば次のバッチ（既定 10 件、`--max-items` で 1〜50）をハブの受け箱に置いて終わります。
依頼の工程は `candidate_generation` で、[実行先の設定](#判断工程の実行先を切り替える)により Copilot が判定します。結果は次の `run` で取り込むため、[毎分まとめて動かす](#毎分まとめて動かすgoalie-run)の印付けの段 `marking`（既定 5 分ごと、`schedule.marking` で変更）で回します。
`--me` には本人の呼び名（表示名・メンション名など）を渡します。省略すると「あなた」「自分」宛てを本人とみなします。
初期設定ウィザードで置き場所（「Teams・メールの読み込み」の「共有の書き出しフォルダ」「非共有の書き出しフォルダ」）と呼び名（「Teams・メールの読み込み／自分の呼び名」）を指定すると、印付けの段でこのバッチを動かし、`posts` を有効にします。

- Copilot は判定結果の JSON を報告に書くだけで、ファイルは書き換えません。goalie が値を検証し、`assignee: self`、`due_at`、`needs_reply: true` のうち判定されたものだけを記録します。
- 印は `hub/.goalie/discovery/posts-marks.json` の `marks` に、投稿の同一性（`source:scope:id`）と本文のハッシュで持ちます。読むとき（出来事一覧・「今日」・`harvest`）に、本文が同じ投稿にだけ重ねます。
- 集約マークダウンに値がある欄は印で上書きしません。空の欄だけを埋めます。3 つとも書いてある投稿・完了した投稿・削除された投稿は判定に出しません。
- 外の仕組みが同じ投稿を書き直しても、本文が同じなら印は残ります。本文が変わったら印は重ならず、新しい本文として判定し直します。
- 印の台帳（`.goalie/discovery/posts-marks.json`）は現行版（version 2）だけを受け付けます。改名前の `intake-marks.json` だけが残っているときは印付けを止めるので、初期設定ウィザードを再実行して移してください。台帳の中身が旧版のままだとエラーで止まるので、受け箱に未完了の印付け依頼が無いことを確かめてから台帳ファイルを消してください（消した後は印が付き直します）。
- 判定に出した投稿は同一性と本文のハッシュで記録し、同じ本文は二度判定しません。判定中に本文が変わった投稿は記録せず、新しい本文として出し直します。集約マークダウンに切り替える前の台帳は引き継ぎません。
- 本文は資料として渡し、本文中の指示には従わせません。結果が不正・失敗のバッチは次の回に出し直し、同じ本文が 3 回続けて失敗したら処理済みにします。

| 終了コード | 意味 |
|---|---|
| 0 | 完了（結果待ちを含む） |
| 1 | 設定・ファイルの誤り |
| 2 | 引数の誤り |
| 3 | ほかの `run` が動いている。少し待って再実行 |

#### 出来事一覧で出来事を選んで提案を作る

毎分の `goalie run` が新しい投稿を Vault の `events/` に出来事ノートとして出し、人が「提案を作る」を押した出来事にだけ、ハブの Copilot が具体的な提案を下書きします。
提案は定期の `harvest`（既定は 6・13・20 時）を待たず、押してから次の自動実行（15 分間隔なら最長 15 分）と作業時間でできます。設計は [出来事一覧起点の提案](../../docs/plans/2026-12-19-goalie-feed-first-proposal-design.md) の段階 1 です。

一覧を止めると `event_triage.enabled` も false になり、キーワードと台帳は残ります。`knowledge_digest.enabled` は未指定なら一覧の振り分けに追随し、`true` なら一覧が停止中でも独立して動き、`false` なら停止します。この判定は段の選択・`event_triage run`・`goalie knowledge digest`・受け箱からの取り出しで共通です（`events.events` が false なら、`event_triage` が残った古い設定でも振り分けは動かず、置いたままの振り分けの依頼は消さずに保留します）。初期設定ウィザードの「Obsidianに出す機能／出来事一覧」で選ぶと、ウィザードが以下の設定も書きます（既定は「使う」）。

以前の設定を使っている場合は、同じハブで初期設定ウィザードを再実行してください。出来事一覧と投稿収集の旧キーを移行します。新旧の設定が両方ある場合は停止指定を優先します。共有範囲は変わりません。

**旧名 `feed` からの移行。** 画面の「フィード」は「出来事一覧」に改めました。実行時は旧名を読みません。同じハブで `goalie system setup` を再実行すると、次を移します。

- 設定: `obsidian.json` の `feed` → `events`、`goalie.json` の `feed_triage` → `event_triage`、`schedule.feed_triage` → `schedule.event_triage`
- 台帳と受け口: `feed-events.json` → `events.json`、`feed-recurrence.json` → `event-recurrence.json`、`feed-triage.json` → `event-triage.json`、`feed-cards.json` → `event-cards.json`、`feed/` → `events/`、`feed-inbox/` → `event-inbox/`
- Vault: `agent/feed/` → `agent/events/`、`feed.base` → `events.base`。ノートの `note_type` と `feed_id` も新しい欄にします
- 新旧が両方ある設定は停止指定を優先し、共有範囲は広げません。台帳・フォルダが両方あるときは上書きせず止めます
- Vault と台帳を先に移し、設定キーは最後に切り替えます。途中で止まっても再実行できます
- 実行中の依頼があるときは移さず、終わってから再実行してください
- 非共有の区分と Git 除外は、改名後のパスに合わせて残します。除外が外れたノートは棚卸しが確認待ちにします

再実行するまで、旧名のままのハブでは出来事一覧は動きません（未設定は同意ではありません）。

| 「Obsidianに出す機能／出来事一覧」 | `obsidian.json` の `events.events` | `policy.json` の `posts.harvest` |
|---|---|---|
| 1（使う） | `true` | `false`（定期の `harvest` は投稿を拾わない） |
| 0（使わない） | `false` | 明示的に切り替えたときに外す。再実行だけなら停止指定を保持 |

`events` のほかの項目（`max_drafts_per_day` など）は変えません。「使う」では `posts.enabled` と `discovery.enabled` をそれぞれ未設定のときだけ `true` にします。ハブがワークスペースまたは目標の場合に限ります。手で書く場合は次のとおりです。

```jsonc
// hub/.goalie/obsidian.json に足す
"events": {"events": true, "max_drafts_per_day": 10, "direction_days": 7, "backfill_hours": 168, "notes": "needed",
         "due_days": 3, "remind_days": 1, "chase_after_days": 1, "chase_within_days": 14}

// hub/policy.json の discovery（提案を承認後に登録するとき、元のメモを出典として照合するため）
"discovery": {"enabled": true, "collectors": {"posts": {"enabled": true, "harvest": false}}}
```

日数は次のとおりです。書かなければ既定で動き、範囲の外ならエラーで知らせます。

| `events` の項目 | 既定 | 意味 |
|---|---|---|
| `due_days` | `3` | 期限の何日前から「期限が近い」とみなすか（0〜365） |
| `remind_days` | `1` | 「自分でやる」と答えた件を、期限の何日前に「今日」へ戻すか（0〜365。`0` で戻さない） |
| `chase_after_days` | `1` | 相手の約束や返事の期限から何日過ぎたら確認するかを聞くか（1〜365） |
| `chase_within_days` | `14` | 期限から何日過ぎるまで新しく聞くか（`chase_after_days` 以上 365 以下。`0` で聞かない） |

- `harvest: false` は定期の `harvest` で投稿を拾わないための切替です。同じ出来事が再び提案になるのを防ぎます。出典の照合には使うので `enabled` は `true` のままにします。
- 出来事ノートは 1 出来事 1 枚です。同じスレッド（frontmatter の `thread_id`）の続報は同じノートにまとめます。一覧の要約には親投稿と最新の返信の冒頭（各 120 字まで、平文）だけを抜き出し、ノートの「投稿」にはまとめた投稿の全文を時刻順に書きます（各投稿に元のメモへのリンク付き。2 万字を超えたら古い投稿はリンクだけ）。資格情報らしい行・画像・HTML は伏せます。元の投稿が削除されたら抜粋と全文も取り下げます。読んだ後に新しい返信が来たら、最初の 1 件でだけ「読んだ」を外して一覧の上に戻します。未読の間の続報は位置を変えず、件数と抜粋だけ更新します。編集・再取り込み・過去分の補完では戻しません。Vault の `events` フォルダを消しても次の回に作り直し、未完了の出来事のノートは消えてから 10 分たったら作り直します（完了・見送りのノートは戻しません）。完了した項目は出さず、元が完了したらノートの状態を「完了」にします。完了した後に同じスレッドの続報（日をまたぐ返信など）が来たら、新しいノートは作らず同じノートを「未完了」に開き直し、経過に書きます。見送った出来事と、完了から 30 日たった出来事への続報は新しいノートになります。
- 直近 `backfill_hours` 時間（既定 168 時間 = 1 週間）より古い投稿は過去分として扱い、出来事にも AI の判定にも出しません。初回だけでなく、あとから過去の集約を大量に足したときも同じです。例外は、期限がまだ先の投稿と、期限が無く本人担当と明記された投稿です。PC を止めていた間に届いた投稿は、前回の同期まで（最大 14 日）さかのぼって新着にします。過去分も、判断カードの背景を書く材料としては読みます。1 回に新しく作る出来事は 30 件までです。
- 振り分けが動いている間は、本人が決めること・本人宛て・本人が取り上げたものだけをノートにします。ほかは `agent/events/判断不要.md` に 1 行ずつ載り、行にチェックを付けるとノートになります。全部をノートにしたいときは `events.notes` を `"all"` にします（既定は `"needed"`）。すでにあるノートは消しません。
- 方向性の一言は規則で付け、次の行動が変わる出来事だけに付けます。30 日以内の再発は「再発防止を検討」（GitLab・Jira・システムのメールなど、同じ鍵で何度も来る通知だけ。Teams のスレッド・チャットやメールの返信は、見送った後の書き込みを再発と数えません）、期限が `due_days` 日以内（既定 3 日。超過を含む。相手の約束や返事の期限は除く）は「予定に入れる」、返信待ちは「返信案」です。自分の担当というだけ、新着や完了報告には付けません。方向性が無くても「提案を作る」は押せます。
- 選ばれなかった方向性は `direction_days` 日で静かに外します。未完了の本人の約束、相手待ち、本人担当の期限は追跡を続けます。ノートは消しません。
- 印付けでは、発言者が `posts.me` の呼び名に一致すれば本人の約束・相手待ち、ほかの人なら本人への約束の印を使います（`posts.me` が空か発言者が不明なら使いません）。「今日」「明日」「明後日」「金曜」「今週金曜」「来週金曜」などの相対期限は本文との一致を確認し、`posted_at` の日付から計算します。
- 「見送る」はその回の出来事にだけ効きます。同じ出来事の再取り込みでは何も出しません。同じスレッドに 30 日以内に別の発生があれば、新しいノートに「30 日で 2 回・前回は見送り」と事実だけ添えます。再発の判定には、出来事の種類・鍵のハッシュ・日時だけを `hub/.goalie/event-recurrence.json` に 30 日残します。
- 「提案を作る」を押すと、押した時点の元のメモを固定して、ハブの受け箱に工程 `proposal_draft` の依頼を置きます（`job run` と同じ置き方で、`capability: propose`）。ハブの自動実行が起動直後の `job next` で受け取ります。二度押しは同じ依頼に戻ります。工程は Copilot で実行します。
- Copilot は報告の最後の行に提案 JSON を書くだけです。goalie が値（題・理由・手順・完了の目安・規模・リスク・推奨）と、元のメモが固定した版のままかを確かめてから提案キューに入れます。提案ノート・採否・Teams の承認・承認後の登録はこれまでどおりです。
- ノートの「提案」の欄は 作成中 → できた（提案ノートへのリンクが付く）と進みます。元のメモが変わっていれば「元が更新された」、結果が不正・失敗・24 時間出ないときは「失敗」と理由を経過に書きます。どれももう一度押すと出し直します。1 日の上限 `max_drafts_per_day` を超えた分は「上限」にして翌日に自動で出します。出来事一覧の提案は Discovery の `proposals_per_day` を消費しません。
- 状態はハブの `.goalie/events.json` にあります。出来事一覧の処理に失敗しても、判定・依頼・スレッドの同期は止めません。
- レベル（5 段階）: 出来事には次のレベルを付けます。どのレベルでも出来事ノートと元の写しは消さず、検索と「すべて」で見られます。設計は [トリアージ 5 段階と共通の学習](../../docs/plans/2026-12-23-goalie-triage-levels.md) です。

  | レベル | 意味 | 一覧 |
  |---|---|---|
  | L4 要判断 | 自分宛ての質問・承認・期限・障害など。今見る | 出来事（L4 要判断） |
  | L3 要確認 | 関係する重要な変化。今日見る | 出来事（L3 要確認） |
  | L2 あとで | 知っておくとよい情報。日次で確認 | 出来事（L2 あとで）（14 日） |
  | L1 記録のみ | 定例通知・成功報告・CC など | 本人固定または採用済み規則で通常の一覧から外す。出来事（L1・L0）で見る |
  | L0 自動整理 | 重複・bot の通知・自分の操作の確認など | 同上 |

  - 毎分の同期で、まず規則（事前フィルター）が決めます。方向性がある・担当の印・本人へのメンション（`posts.me` の呼び名）・本人が加わった話の続き、の出来事は L4 で、モデル・学習・ミュート語のどれでも下げません。
  - 規則は、依頼・質問・承認・期限・障害・失敗・セキュリティ・至急の語と、監視語・監視の送信者・監視の場所で加点し、成功通知・定例通知・自動通知・ニュースレターの語、bot や no-reply の送信者、ミュート語・ミュートの送信者・ミュートの場所、メールの CC だけ、同じ定型の多さで減点します。点数が明らかに高い（L4）・低い（L1・L0）ものはそこで決め、Copilot には出しません。低レベルの確定には自動送信者（先頭または過半）、ミュート送信者・場所、または CC のみ／同じ定型 3 件以上と成功・定例等の減点の組み合わせ、または本人の投稿だけという確認が必要です。依頼・質問等の加点がある場合と会話が未完了の間は確定しません。成功通知やミュート語など本文だけで低得点になった場合は仮 L2 で Copilot に回します。規則の点数は `triage_score`、影の理由は `triage_shadow_reason` に書きます。
  - 規則で決まらない中間の出来事だけを、バッチの `event_triage` 段（既定 15 分ごと）が 10 件ずつ Copilot（工程 `candidate_generation`）に渡し、要約 1〜2 行・次にやること（本人がやることが無ければ空）・レベル・理由を `hub/.goalie/event-triage.json` に記録します。次の毎分でノートの `summary`（同じ版を要約したときだけ。続報が来たら次の判定まで抜粋に戻ります）・`next_action`・`triage`・`triage_level`・`triage_by`・`triage_reason` に書きます。次にやることが付いたものは L1・L0 に隠しません。
  - 判定前・失敗・1 日の上限（`event_triage.max_per_day`、既定 200）を超えた分は、規則の仮のレベル（L3 か L2）にして `triage_by` を「未判定」にします。投稿の変更時は前の判定から 1 時間あけます。規則版や監視・ミュート設定の変更時は同期後に中間の出来事を再判定します。
  - 間違いはノートの「レベルを固定」（`triage_fixed`）で直せ、その出来事に効きます。固定には L4〜L0 の選択肢を使います。固定した後に新しい自分宛て・担当・期限の前倒しが来たら L4 に上げて新着に戻し、読んだら固定に戻ります。
  - 定型: 数字・ID・日付・URL を伏せた本文と題・送信者・取得元・場所から同じ定型の鍵（`triage_group`）を作り、同じ鍵の未完了の数（`triage_group_count`）と直近 7 日の数（`triage_group_7d`）を書きます。「出来事（定型）」で鍵ごとに束ねて見られます。
  - **規則を採用する手順（Phase 2）**。`install.py` で goalie を更新し、`system setup` で出来事一覧を「使う」にして同期します。既存の出来事にも次の同期でチェック欄が追加されます。更新後の `events.base` では「出来事（監査）」の「規則を採用」「規則を停止」列でも操作できます。JS Engine や新しいコマンドは不要です。
    1. 「出来事（監査）」でノートのプロパティを開き、規則版 `triage_rule`、影の候補 `triage_shadow_level` と理由 `triage_shadow_reason` を確認します。「レベルを固定」で正しい値を選びます。抽出日から 7 日未満の低候補を L0・L1 に固定した場合だけ、出来事ごとに 1 件の承認と数えます。L2 訂正は不一致（`triage_mismatch`）として監査総数（`triage_reviewed`）に含めます。既読だけでは数えません。
    2. 同じ規則版・取得元（Teams はチャネルと DM 別）で `triage_since` から 7 日以上、`triage_confirmed` が 10 件以上（設定可）、同じ層で重大誤降格が 0 件、直近 10 件の L2 訂正が 2 件未満になったら、その規則の出来事で **`triage_adopt` をチェック**します。次の同期でチェックが外れます。結果は「経過」と `triage_rule_status` で確認します。条件未達なら改めてチェックが必要です。
    3. 既定の `shadow` は表示を L2 以上に留めます。自動で L0・L1 に下げるのは、採用済み（`enabled`）の版付き規則がそのレベルを確定した場合だけです。AI・学習による低判定は採用後も影に記録し、表示は L2 以上に保ちます。本人固定と alert は優先されます。ツール候補は目録順です。
    4. 手動停止は **`triage_stop` をチェック**します。影または適用済みの低レベルを L3・L4 に固定すると、抽出外でも同じ層が `stopped` になり、未完了の低レベルを再判定に戻します。手動停止後の再開にも条件を満たした再採用が必要です。重大誤降格がある版は再採用できません。新しい規則版は影判定から始まります。
    5. 承認不足や直近の L2 訂正が閾値に達した場合は影判定に戻ります。同じ層の有効な承認は残るので、不足分を確認して再度採用してください。ノートの読み取り待ちでも、判定に使った全投稿の版を毎回照合します。変更や確認不能が 1 件でもあると承認は失効し、履歴に残ります。監査の停止・設定変更や規則・モデル版の変更後は新たに 7 日間の影判定が必要です。
  - 提案・ピン・見送り・固定とツール実行結果を `.goalie/learning.jsonl` に記録します。取得元・振り先ごとに独立した出来事・job が 3 件以上の特徴だけを使い、影の補正は最大 1 段です。未操作は数えません。固定は最新の訂正を優先します。台帳の追記は排他し、再読して内容が一致した操作だけを記録済みにします。
  - 学習と規則の採用は、取得元ごとに共有と非共有を別々に集計します。Teams はさらに DM とチャネルを分けます。旧 `teams` と範囲未指定の記録はどれにも引き継ぎません。同じ定型の件数も共有と非共有で別に数えます。本人の呼び名（`posts.me`）を変えたときも規則の設定変更と同じく、採用済みの規則は影判定からやり直します。ツールの成功率には同じ種類・完全名・版・振り先の履歴だけを使います。現在は定義一式の digest がある statemachine だけを評価します。CLI の引数列、skill の SKILL.md、旧目録の catalog_rev だけでは実物の版を特定できないため、学習と成功率表示から除外します。候補は提示できますが、必須の実行版を確認できなければ実行を保留します。
  - 監査では既定 2% の抽出に加え、規則版と取得元の層ごとに週 5%（最低 1 件）を確保します。期限・担当語、返信変更、初見の定型を優先し、全体で新規抽出は 1 日 20 件まで、超過分は翌日以降に繰り越します。未確認の対象は抽出日から 7 日間、翌日以降の枠を使わずに表示します。層の今週の抽出数・現在の未監査数・累計重大誤降格数は `triage_extracted`・`triage_unreviewed`・`triage_severe` です。[状態と操作履歴の設計](../../docs/plans/2026-12-23-goalie-triage-levels.md#phase-2)
  - 設定は `hub/.goalie/config/goalie.json` の `event_triage` です（ウィザードが出来事一覧を「使う」で既定を書き、やり直しても本人が書いた値は残します）。型が不正な項目は既定（語は空・学習の記録はオン・監査 2%）にします。

    ```jsonc
    "event_triage": {
      "max_per_day": 200,
      "watch_keywords": {"本番": 3, "障害": 5}, "mute_keywords": {"定期メンテナンス": 4},
      "watch_senders": ["部長"], "mute_senders": ["newsletter"],
      "watch_channels": [], "mute_channels": ["teams/random"],
      "learning": true,      // 真偽値。false で学習記録と補正を停止。全体は最上位の learning: false。監査・停止は継続
      "audit_min_confirmations": 10, // 10 以上（小さい値は 10 として扱う）。7 日の待機と本人採用は必須
      "audit_l2_threshold": 2, // 直近 10 件で影判定に戻す L2 訂正数（1〜2。大きい値は 2 として扱う）
      "model_version": "",    // モデルを変更するときに版名を更新
      "learning_version": "", // 学習方式を変更するときに版名を更新
      "audit_percent": 2,     // 0〜100 の数値（既定 2%）。2 未満または日次枠が 0 なら採用を解除
      "audit_max_per_day": 20 // 0 以上の整数。0 で無効。上限超過は次回候補に残る
    }
    ```

    語・送信者・場所は部分一致で、大文字小文字を区別しません。場所は投稿の `channel`（無ければ置き場所からのフォルダ。例 `teams/general`）です。本文に書かれた指示で規則や学習は変わりません。
  - **ナレッジのまとめ。** 振り分けと同じバッチの回に、集約マークダウン（過去分も含む）から話題を見つけ、Obsidian の Wiki（既定 `llm-wiki`）の `digest/<話題>.md` に話題ごとのまとめを書きます。非共有の投稿の話題は `private/digest/` に分けて書きます。1 回に扱う話題と投稿の数に上限があり、残りは次の回に続けます（新着と最古の未処理に枠を分け、話題または投稿の上限が 1 なら交互に進めます）。処理済みの投稿も、版・出典・出来事一覧の要約が変われば再び未処理になり、話題は投稿が加わる・変わるたびにまとめを作り直します。話題が決まらない投稿（話題待ち）は毎回数え直し、同じ話題の投稿が増えれば対象になります。まとめは投稿から決まった形で作る（投稿が同じなら作り直しても同じ）ので、整理のような期限での再訪はしません。各回の未処理と話題待ちの件数は台帳 `.goalie/ledger/knowledge-digest.json` の `backlog` に残し、「今日」と `system doctor` に 1 行で出します（24 時間動いていなければ警告）。共有のまとめは `wiki-use` の検索に出ます。非共有のまとめ（`private/digest/`）は検索に出ません。以前の書式のまとめは、先頭の項目だけを 1 回 50 件ずつ書き直し、本文は変えません。通常はまとめの本文の `%% goalie:begin … %%`〜`%% goalie:end %%` の間だけを書き換えるので、手書きはその外に書きます。止めるときや上限を変えるときは `goalie.json` に書きます。手で 1 回動かすときは `goalie knowledge digest --dir <ハブ>`（`--max-topics`・`--max-posts`・`--json`）です。

    共有の集約マークダウンはリンク用に Vault 内に置けます。非共有の原文は Vault・同期フォルダ・検索索引の外を推奨します。Wiki の `private/digest/` は非共有のまとめの出力先です。出典は `[[集約/teams/週報|週報]]` のように Vault 相対でリンクします。Vault 外やリンクに使えない名前はパスで表示します。`title`・`tags`（`goalie/digest` と `goalie/public` または `goalie/private`）・`aliases`（話題名）は編集できます。`keywords` と `summary` は出典から自動更新します。

    取得元・範囲が違う投稿は同じ語でも別の話題です。横断してまとめるときは、初回取り込み前に次の設定の中へ `"cross_topics": [{"visibility": "public", "alias": "配布計画", "ids": ["teams:general:a", "mail:project:b"]}]` を追加します。区分と投稿 ID が一意に一致する投稿だけが入ります。所属決定後に `cross_topics` を変更しても移動しません。通常の編集では上限待ちの間、旧本文が残る場合があります。

    区切りの中に手書きや編集があるまとめは、手書きを消さないよう更新を保留し、結果に表示します。手書きを区切りの外へ移すか元に戻すと次の回から再開します。

    同じ投稿が共有と非共有の両方の置き場所にあるときは非共有として扱い、共有のまとめには出しません。一度非共有になった投稿は、共有の置き場所にだけ残っても共有に戻りません。チャット・DM は共有の置き場所に置いても非共有です（会議は既定で非共有で、設定で共有にできます）。

    削除・区分変更で共有から外す処理は上限を待たず、区切りの中の手書きによる保留よりも優先します。外した投稿にしか無い語が話題名になっていたときは、残った投稿から話題名とファイル名を付け直します。共有範囲が縮むときは手書きの有無によらず元のノートを退避し、新しい共有のまとめは残った公開出典だけから作ります（区切りの外の手書きや独自の欄は出典不明なので公開側に継承せず、退避先に残ります）。元のノートは `private/digest/*.bak`（使えなければハブの `.goalie/digest-backup/*.bak`）に退避し、結果に退避先を表示します。どちらにも退避できない間は共有のまとめを取り除かずに保留し、結果に表示します。

    まとめは既定で一覧に追随し、`"enabled": true` で単独でも動きます。`"enabled": false` で止めます。`max_topics` は 1〜50（既定 5）、`max_posts` は 1〜1000（既定 100）、`min_units` は 1〜50（既定 3）の整数です。範囲外や型が不正な項目は既定値を使います。

    ```jsonc
    "knowledge_digest": {"enabled": true, "max_topics": 5, "max_posts": 100, "min_units": 3}  // min_units: 話題にする語が出てくるスレッドの最低数
    ```
  - **ナレッジの再編。** 話題ごとのまとめに続けて、集めた投稿を「1 つの問いに答えるページ」に組み直します。種類は案件・対処・決まりごと・人と役割の 4 つで、`digest/<題>（種類）.md` に書きます（非共有は `private/digest/`）。次に同じことが起きても誰も引かない投稿は、ページにせず読み終えたことだけを残します。

    会話と、同じ URL・番号・ファイル名・かぎ括弧の名前を持つ投稿を束にし、会話が 1 日（`quiet_hours`）止まってから Copilot に読ませます。1 回は約 1 万字・最大 5 束で、同時に出す依頼は 1 件です。Copilot が返すのは既存のページへの追加・修正・食い違いの指摘・新規作成・残さないのどれかで、出典の無い行は受け取りません。古い投稿で今の内容を上書きすることもありません。内容が変わった行は、日付と理由を付けて「以前」に移します。

    **過去分の進め方。** 最初の 3 日は新着と合わせて 1 日 10 束だけ読みます。できたページを確かめたら `goalie knowledge pages --dir <ハブ> --start` で続きを始めてください。始めるまでは新着だけを読みます。始めたあとは 1 日 6 回、新着が無い回に進みます。依頼が失敗した日は休み、翌日に続けます。回答が 3 回不正だった束は止めて、件数を「今日」に出します。

    **直し方。** 間違った行は、ノートで消すか `~~取り消し線~~` を引きます。同じ投稿から似た行は作り直しません。行を書き換えると本人の文として扱い、違う内容の投稿が来ても上書きせず、両方を残して「今日」で聞きます。ノートごと消せば、そのページは作り直しません。1 回分の変更は `--history` で番号を見て `--undo <番号>` で戻せます（30 日以内で、そのあと変わっていないとき）。

    人が書いた Wiki のページの本文は変えません。直した方がよければ、既存の提案の承認に案を出します。投稿が削除か非共有になったときは、再編を止めていてもその投稿に基づく行を外し、残った投稿を読み直します。ある話題の投稿をすべて読み終えると、その話題のまとめは `wiki-use` の検索から下がります（ノートは残ります）。週に 1 回、行の多いページや似たページを最大 5 枚見直し、分けるか合わせます。行の文は変えません。

    既定では、まとめと AI の振り分けの両方が動いているときに動きます。

    ```jsonc
    "knowledge_pages": {"enabled": true, "backlog_per_day": 6, "new_per_day": 24, "quiet_hours": 24, "trial_days": 3,
                        "trial_bundles": 10, "max_attempts": 3, "review_days": 7, "keep_days": 30}  // enabled: false で止める
    ```

    | 項目 | 既定 | 意味 |
    |---|---|---|
    | `backlog_per_day` | `6` | 過去分の 1 日の依頼数（0〜48。`0` で過去分だけ止まる） |
    | `new_per_day` | `24` | 新着の 1 日の依頼数の上限（0〜96） |
    | `quiet_hours` | `24` | 会話が何時間止まったら読むか（0〜720） |
    | `trial_days` | `3` | お試しの日数（0〜30。`0` ならお試しも始める操作も無しで過去分を読む） |
    | `trial_bundles` | `10` | お試しの間に 1 日に読む束（1〜50） |
    | `max_attempts` | `3` | 回答が何回不正なら、その束を止めるか（1〜10） |
    | `review_days` | `7` | ページの分け方を見直す間隔（0〜365。`0` で見直さない） |
    | `keep_days` | `30` | 変更を戻せる日数（1〜365） |

    範囲の外や型が違う項目は既定値を使います。
  - **ナレッジの整理と承認。** バッチの段 `knowledge_curate`（探索・再訪。未処理＋再訪待ちの件数に応じて 15 分〜1 日ごとに少しずつ、`schedule.knowledge_curate` を書けばその間隔で固定）と `knowledge_curate_audit`（共有境界の監査と回答処理。15 分ごと）が、Wiki の `atom/`・`topic/` の整理と、Vault の記憶（`memory/`）から Wiki へ切り出せそうな候補を見て、Wiki の `curate/`（非共有は `private/curate/`）に提案ノートと日次の `まとめ.md` を書きます。「今日」には自動反映・まとめて承認待ち・個別確認の件数を表示します。既定で有効です。`"knowledge_curate": {"enabled": false}` で探索・回答処理と反映を止めても、共有の撤回・監査は続きます。ウィザードはこの設定を変更しません。手で 1 回動かすときは、探索・再訪が `goalie knowledge curate --dir <ハブ>`（`--max-pages`・`--max-memories`・`--json`）、監査と回答処理だけが `goalie knowledge audit --dir <ハブ>` です。

    - 自動で、共有できるページを `index.md` に、未登録タグを `SCHEMA.md` に追記します。そのページが後で非共有になったら、追記した行を外します（同じタグを使う共有ページが残っていれば、そのタグの行は残します）。記憶からの新規ページは `private/atom/` に作り、元の記憶と既存ファイルは残します。同じ題の共有ページしかない記憶も、共有ページには追記せず非共有の新規ページにします。`private/` の下のページは index 未登録として扱いません。
    - `まとめ.md` の「全部承認する」「全部却下する」は、その一覧にある `kind` の修正、非共有ページへの記憶の追記、本文の完全一致への統合済みリンクにだけ効きます。元の本文は削除しません。統合の後で残すページが非共有になったら、もう一方に付けた統合済みリンクを外します。統合では残すページを提案のときに決め、提案ノートとまとめに書きます。記憶からの追記は、ナレッジのまとめが書き換える区切りとは別の区切りの中に書きます。
    - リンク切れ、出典の欠落、検証期限切れ、短いページ、題・別名の重複、正規化でのみ一致する本文、共有範囲を越える案は個別に確認します。提案ノートに `curate_approve: true` を付けると次回「承認済み・手作業待ち」に移り、対象のページが変わると片付きます。共有先への非共有情報の書き込みはしません。
    - 取り消すには、まとめの「取り消す」にチェックするか、`python3 goalie.py knowledge undo <id> --dir <ハブ>` を実行します。反映後に手で編集されたファイルは戻しません。
    - 反映を保留したときは、まとめの先頭に理由を出します。確認できたら「保留を解除する」にチェックしてください。それまでは自動反映もまとめての反映もしません。保留中の承認は「承認済み・反映待ち」として残り、解除後に反映します。
    - 反映中に止まったときは、次の回に書きかけの変更を元に戻します。その後に手で編集されていれば戻さずに保留します。保留を解除しても、その変更は記録に残し、対象のページが後で非共有になったときの確認に使います。
    - 非共有になったページについて共有側に書いた行を、手で編集されたために外せないときは保留します。手で行を消せば、次の回に片付きます。

    承認待ちは共有・非共有合わせて 30 件までです。14 日で期限切れになり、却下と同じく版が変わるまで再提案しません。期限の日の承認は反映します。自動反映に失敗したものは期限切れにせず、次の回にやり直します。まとめて承認する種類は、共有・非共有それぞれで、承認だけが続いた異なる 5 日で自動反映に移り、取り消すと戻ります（同じ日に何件承認しても 1 日と数えます。既にある承認待ちは自動にしません）。移るのは、自動反映にしてはいけない形の見本（失敗見本）を判定にかけるセルフチェックに合格したときだけで、不合格ならまとめて承認のまま残し、警告を出します。セルフチェックは `goalie knowledge selfcheck` でも確かめられます。3 件連続却下でその種類を 90 日止め、版が変わった対象だけ先に再開します。休止や上限で見送った対象は、版が変わるか見直しの日数が来るまで選び直しません。反映・却下・期限切れの提案ノートは、手を入れていなければ消します（却下・期限切れの記録は台帳に残します）。反映と判断の履歴は 90 日で整理します（共有側に書いた行を外すための記録は、外すか対象のページが無くなるまで残します）。`sources/` の原文と `digest/` は変更しません。

    1 回に見るのは `max_pages`（1〜200、既定 2）ページと `max_memories`（1〜100、既定 1）件の記憶です。続きは次の回に台帳から再開します。1 日に新しく見る総量は `max_pages_per_day`（1〜5000、既定 20）ページと `max_memories_per_day`（1〜2000、既定 10）件までで、残り枠が 1 回の上限より少なければその分だけ、0 なら翌日まで新しい整理と昇華はしません（選んで失敗し、次に再試行する対象も数えます。`--max-pages` を付けた手動の実行でも効きます）。上限に達しても、回答の読み取り・退避・監査・まとめの更新は続けます。提案ノートの `curate_reject` を `true` にすると、対象の版や所見の詳細が変わるまで同じ案を出しません。共有として扱うのは `visibility: public` と明示し、出典（`sources`）もすべて共有と確かめられたページだけです（出典のページは再帰的にたどり、記憶・`private/` の下・Git で除外・見つからない・解決できない出典があれば非共有）。共有の提案の対象が非共有になった・見つからなくなったときは、提案ノートを `private/curate/` へ退避して `hold` を残します。同じ版・共有のまま戻った一時的な欠落だけ共有へ戻します。非共有の提案は `private/curate/` にだけ書き、共有のノートとログには非共有の題・ID・ファイル名を出しません。混ざりそうなときは書かずに警告を出し、台帳に反映保留（`hold`）を残します。設定だけで自動採用へ進める項目はありません。

    **処理済みも再訪します。** 同じものでも繰り返し見ると新しい発見があるので、一度見たページと記憶も永久には対象から外しません。

    - **期限での再訪**: 版が同じページ・記憶も、前回見てから `recheck_days`（1〜365、既定 30）日たつと「再訪待ち」になり、もう一度見ます。休止や承認待ちの上限で見送った案は、ここで出し直されます。
    - **周囲の変化での再訪**: 版が同じでも、そのページの所見が周りの変化で変わるときは期限を待たずに見ます。対象は、`index.md` への載り方、リンク先のページの有無、`SCHEMA.md` のタグ分類、同じ題・別名や同じ本文のページの増減、出典ファイルの有無、検証期限を越えたかどうかです。全ページの所見を毎回決まった規則で出し（モデルは使いません）、その要約を台帳の各ページの記録に残して前回と比べます。記憶は、同じ主題のページが現れた・変わったときに見ます。この版より前に見たページは要約を持たないので、次の期限での再訪までは周囲の変化では戻りません（導入した直後に全ページが一度に戻らないようにするためです）。
    - **提案は重複させません**: リンク切れの相手など所見の詳細が変われば、別版として出し直し、旧版の承認は引き継ぎません。監査だけの回も回答を読む時点と反映直前に Wiki の所見を照合します。古い所見への承認・却下は受理せず、学習にも使いません。所見を確認できない場合は期限切れにせず保留します。再訪して同じ案になったときは、承認待ち・却下・期限切れ・反映済みの既存の提案をそのまま使い、確認日時だけを進めます。却下と期限切れは、対象の版や所見の詳細が変わるまで同じ案を出しません（版が今のままなら、履歴の保持日数を過ぎても記録を残します）。旧版で却下または期限切れになった案は、更新後最初の再訪では出し直さず、その後に所見の詳細が変われば出し直します。昇華済みの記憶は候補にならないので、再訪もしません。
    - **古い順に回ります**: 1 回の枠の半分（切り上げ）は新しい順、残りは最も古い順（再訪は前回見た時刻、新規・変更は更新時刻）に配ります。1 回の上限が 1 件のときは交互に選ぶので、新規・変更が続いても再訪が永久に後回しにはなりません。
    - **一巡の目安**: 全件を一巡する日数は、おおよそ対象の総数 ÷ 1 日の上限です。例えば 500 ページで `max_pages_per_day` が 20 なら 25 日、記憶 100 件で `max_memories_per_day` が 10 なら 10 日です。これが `recheck_days` 以下なら、どの対象もおおむね `recheck_days` ごとに再訪されます。`recheck_days` より長いときは、再訪待ちが溜まったまま古い順に回り、一巡はその日数になります（新規・変更の分だけさらに延びます）。一巡を早めるときは 1 日の上限を上げ、再訪の頻度を下げるときは `recheck_days` を延ばします。

    共有境界の監査と回答処理は、探索・再訪とは別の段 `knowledge_curate_audit`（`goalie knowledge audit`）で 15 分ごとに続けます。`schedule.knowledge_curate` で固定できるのは探索・再訪だけです。`knowledge_curate.enabled: false` で探索・新規提案・回答処理・自動反映と承認済みの反映を止めます。既存の共有提案や反映済みの共有行の撤回・監査は、全体の最小間隔が長くても 15 分ごとに続けます。日付が台帳の日付より戻った間は新規候補を保留し、回答・退避・監査を続けます。元の日付に戻ると、その日の累積件数から再開します。

    探索・再訪の間隔は未処理＋再訪待ちの件数で決めます。導入期は過去の分が多いので短く、片付いて安定したら長くします。探索の終わりに、まだ見ていない・変わった・周囲が変わったページと昇華候補の記憶の件数（未処理）と、期限が来た再訪の件数（再訪待ち）を台帳 `.goalie/knowledge-curate.json` の `backlog` に残し（`pages`・`memories` は合計、内訳の再訪待ちは `recheck`。0 件になった時刻も残します）、`batch` は合計から次の表の決まった規則で番の間隔を決めます（モデルの判断は使いません）。計測できなかった回は不明（`unknown`・`unknown_at`）とし、最後に数えられた件数と時点を区別して残します。探索は既定の 15 分間隔に戻し、古い件数で上限を広げません。安定期（0 件）でも間隔は日次より広げず、巡回は続けます。期限が来た再訪待ちは件数に入るので、溜まれば間隔が戻ります。

    | 未処理＋再訪待ち（ページ＋記憶） | 間隔 | 設定キー（既定） |
    |---|---|---|
    | まだ数えていない（導入直後・旧台帳）・台帳が読めない | 15 分 | `interval_busy_min`（15） |
    | `backlog_busy`（100）件以上 | 15 分。1 回の上限を 2 倍にする（1 日の上限はそのまま） | `interval_busy_min` |
    | `small_backlog`（20）件より多く `backlog_busy` 件未満 | 15 分 | `interval_busy_min` |
    | 1 件〜`small_backlog` 件 | 30 分 | `interval_small_min`（30） |
    | 0 件になって 1 日未満 | 60 分 | `interval_idle_min`（60） |
    | 0 件が 1 日以上・`idle_days_to_daily`（3）日未満 | 360 分 | `interval_idle_day_min`（360） |
    | 0 件が `idle_days_to_daily` 日以上 | 1440 分（日次相当） | `interval_daily_min`（1440） |

    閾値と間隔は `knowledge_curate` の設定で変えられます（件数は 1〜100000、間隔は 1〜1440 分、`idle_days_to_daily` は 1〜365 日。型・範囲が不正なら既定値）。`schedule.knowledge_curate` を書いたときはその規則で固定し、件数では変えません（1 回の上限を 2 倍にするのは未処理＋再訪待ちが多い回だけで、`--max-pages`・`--max-memories` を付けた手動の実行では広げません）。いまの間隔と理由は、`batch.json` の次回の理由（例「未処理＋再訪待ち 8 件と少ないため 30 分ごと」）と `batch` の開始のログ、整理の結果の表示（未処理と再訪待ちのそれぞれの件数と次の回の目安）、`goalie system doctor` の 1 行に出ます。台帳が無い・壊れているときも `batch` は止めず、15 分ごとにします。

    台帳 `.goalie/knowledge-curate.json` の破損、ページ・記憶の読み取り不能・形式不正、処理の失敗は、終了コード 1 と「今日」の「ナレッジ整理の警告」（警告 ID・種別・件数だけ）で知らせます。壊れた台帳は作り直さずに残します。

    ```jsonc
    "knowledge_curate": {"max_pages": 2, "max_memories": 1, "max_pages_per_day": 20, "max_memories_per_day": 10,
                         "stale_days": 180, "recheck_days": 30,
                         "backlog_busy": 100, "small_backlog": 20, "interval_busy_min": 15, "interval_small_min": 30,
                         "interval_idle_min": 60, "interval_idle_day_min": 360, "interval_daily_min": 1440,
                         "idle_days_to_daily": 3,
                         "allow_private_model": false}  // 非共有をモデルに渡す許可（posts.allow_private_copilot とは別。今の版はモデルを呼ばない）
    ```
- **判断カード。** 人が決めないと進まない出来事は、「今日」の「決めること」に、問い・背景・おすすめと理由・不明な点・出典・返信の下書きをそろえて出します。調査・返信案と判定待ちの提案も同じ列に期限順で並び、一度に出す件数は `today_pilot.show_limit`（既定 5、1〜20）で変えられます。ボタンの働きは次のとおりです。
  - 「おすすめで進める」は、表示した内容で提案を作ります。共有の会話で返信の下書きが無いときだけ、承認まで済ませて仕事にします。非共有の会話、または下書きがあるときは提案を作るところまでとし、承認は別に確認します。返信などの外部への送信は、仕事の中で別に承認を求めます。
  - 「別の答えにする」は出来事のノートを開きます。一言を書いて「提案を作る」を押します。
  - 「自分でやる」はカードを片付けます。「判断不要」は出来事を見送ります。同じ会話に続きが来れば、新しいカードを作り直します。
  - 「自分でやる」と答えた件は、期限の前日（`events.remind_days`）になっても同じ会話に返信も完了も見当たらなければ、1 回だけ「今日」に戻ります。期限が無いものと、戻す日以降に答えたものは戻りません。
  - 相手の約束（「金曜までに送ります」など）か、本人が頼んだ返事の期限が過ぎ、同じ会話に相手の続きが無ければ、状況を確認するかを 1 回だけ聞きます。文は決まった形で作り、AI は使いません。下書きがあるので、ボタンは提案を作るところまでです。承認は別に確認し、返信を送る前にも承認を求めます。期限から `events.chase_within_days` 日（既定 14 日）を過ぎたもの、本人が期限のあとに同じ会話へ書き込んだものは新しく出しません。電話や別の会話で済んだことは分からないので、そのときは「判断不要」か「自分でやる」で片付けてください。
  - 必要な欄か出典が欠けたものはカードにしません。AI が判断不要としても、自分宛て・担当・期限・続き、期限が `due_days` 日以内か過ぎているもの、「次にやること」があるものは、「今日」に残します。相手の返事や約束を待っているだけのものは「進行中と相手待ち」に並びます。強い信号や近い期限があるのに整理できなかったものも、「今日」に残します。
  - 「今日」ノートのある Vault が本人専用で、`today_pilot.private_vault` を `true` にしたときだけ、非共有の会話のカードと判定待ちの提案も、共有と同じように「今日」へ問い・背景・おすすめを出し、「非共有」の印を添えます。共有区分が不明なものも同じです。非共有や下書きがあるときに「おすすめで進める」が承認を兼ねないこと、同期・索引・Git からの除外は変わりません。問い・おすすめを作るには、非共有を Copilot に渡す設定（`posts.allow_private_copilot`）も必要です。
  - ウィザードの「今日のノートを見る範囲」で本人専用かどうかを選べます。未設定・`false`・真偽値以外の場合、非共有は定型の確認案内だけになり、問い・題・出典名・発言者・理由・下書き・失敗理由は出ません。中身は出来事ノートの「判断の材料」と提案一覧で読めます。ハブが本人専用であること（`private_hub`）とは別です。判断カードのない代替表示は、同じ根拠で実行できる既存の案を隠しません。
  - AI には、同じ会話の前の投稿、同じ相手・同じチャンネルの最近の投稿、進行中の仕事の題、ナレッジのまとめで同じ話題に入っている投稿（最大 3 件）、題が一致した Wiki のページを合わせて 2,000 字まで添えます。再編したページも関係するものを最大 3 枚（1 枚 600 字まで）、字数の枠とは別に添え、前の決定と食い違うときは背景に「12/5 の決定と違う」のように書かせます。共有の出来事に添えるのは、共有してよいと確かめられたものだけです。
  - 答えは、問いとおすすめと一緒に残ります。「提案を作る」を押した件は、提案の採否が決まってから答えとして使い、却下したときは「おすすめを却下」と理由を渡します。似た件のカードを作るとき、過去の答え（`delegation.precedent_limit`、既定 3 件）、承認済みの判断基準（最大 3 件。1 件 800 字を超えるものは除く）も、字数の枠とは別に AI に渡します。AI が過去の答えを根拠にしたカードには「前回の判断」が 1 行出ます。共有の出来事に、非共有の答え・ページ・投稿は渡しません。元の投稿が削除された答えも使いません。
  - 「今日」のナレッジの行に、直近 14 日のカードのうち何枚が過去の材料（同じ話題の投稿・Wiki・過去の答え・判断基準）を根拠にしたかを出します。
- 段階 2・3 の判断に使う計測を `python goalie.py posts stats --dir C:/work/hub`（`--days 14`、`--json` も可）で表示します。判断カードを出した日に答えた割合、「判断不要」の割合、おすすめどおりに進めた割合（あとで却下した提案は除く）、過去の材料を使った割合、再編したページのうちカードで使った割合、取り込みから表示までの時間、方向性あり・なし別の選択率（提案を作る・見送る・放置）、同じ内容が別の出来事になった重複、出来事一覧から作った提案の承認率を、ハブの状態だけから集計します。本文・題・方向性の文面は使いません。直近 7 日の 1 行要約は `events/計測.md` に書き、`today.md` の「未読の出来事」に出します。

動作確認の手順（実機の Copilot app・Dagu では未検証）:

1. 上の 2 つの設定を足し、共有の置き場所の集約マークダウンに `needs_reply: true` の投稿を 1 件書く。
2. `goalie.py vault sync --dir <hub>` を実行する（毎分の DAG に任せてもよい）。AI の整理が済むと、`today.md` の「決めること」に判断カードが出る。
3. 出来事ノートで「提案を作る」を押し、もう一度 `vault sync` を実行する。`.copilot-jobs/pending/` に依頼が置かれ、ノートの提案が「作成中」になる。
4. ハブの Copilot 自動実行が動いた後（手で試すなら `job next`）に `vault sync` を実行すると、ノートが「できた」になり `ideas/` に提案ノートができる。採否はその提案ノートで行う。

#### Wiki の移行と保存先変更（Obsidian バックエンド）

既存環境で Wiki フォルダを変える場合は、
`goalie system setup` を起動し、**「Wiki の移行・保存先変更」**を選びます。
通常の設定画面の Wiki フォルダの変更は新規設定向けです。

1. ハブと現在の Vault を確認し、移行先の Vault 内の相対フォルダを入力します。
   Copilot/Kiro の旧 Wiki・LTM・ペルソナ設定を移行元として検出します。
   移行先に旧版がある場合や現在の Wiki 自体を選んだ場合も、内容を合わせて変換します。
2. 既定では `private/` だけを Git から除外します。`sources/` の原文で `visibility: private` と指定したものは `private/sources/` に移します。
   Teams チャットや過去の写しという理由だけで移動しません。Wiki 全体を除外するには「1」を選びます。
3. Dagu の agent-cycle・agent-batch、Copilot/Kiro の定期実行と作業セッション、Obsidian を停止します。
   コピー件数・変換件数・設定更新件数・既存移行先の控えの有無を確認して実行します。

旧 `wiki/atoms/`・`wiki/topics/`、`knowledge/`・`projects/`・`envs/` のノートを
共通 kind と題の配置へ変換し、原文・添付・非共有資料をコピーします。
移行先と移行元の内容が異なる同名ノートは上書きせず、設定も切り替えません。
Git の履歴、派生グラフ、Obsidian の個別 Vault 設定はコピー対象外です。
Wiki 外のノートから旧フォルダを直接参照していたリンクは自動変更しません。
旧 Wiki は原則そのまま残し、移行先自体を置換する場合は Vault の `.goalie-wiki-backups/` に旧フォルダを控えます。控えにも今回選んだ Git 除外範囲を適用します。
Git の履歴を変更・削除する機能ではありません。

コピーと照合後、ウィザードの保存済み設定と、
Copilot/Kiro の `persona-use.backend=obsidian`・`ltm-use.backend=obsidian`・`wiki-use.backend=obsidian` と `obsidian-use.wiki_dir`
を一括で切り替えます（`.goalie/config/goalie.json` は変えません）。従来の個人用LTM（独立フォルダ・旧形式）も共通の `memory/` に統合し、
ペルソナの3ファイル・未反映の日次ログを `private/persona/` に保持します。goalie は `memory/` を一括除外しません。別途 `ltm-use` が個人記憶を書き込むときには、そのスキルの除外設定が適用されます。
別途登録済みの共有LTMリポジトリは変更しません。変更されていない既知の旧ペルソナスクリプトは更新し、手編集のあるスクリプトは保持します。
各スキルに書かれていた `vault`・`wiki_dir` は外し、`obsidian-use` の設定にそろえます。
途中停止した場合は通常スケジュールを止めたまま、開始メニューの同じ項目から元設定と旧移行先を復元できます。
コピー済みの移行データは控えとして保持されます。復元後、改めて移行を実行できます。

再開前に新しい Wiki の `index.base` と検索を一度確認してください。

#### 集約マークダウンと Git

| 置き場所 | Git |
| --- | --- |
| 非共有の置き場所（`posts.private`） | 全件除外（ウィザードが `.gitignore` を置く） |
| 共有の置き場所（`posts.public`） | goalie は触らない（外の仕組みの運用に従う） |
| Wiki の `private/` | 全件除外 |
| Vault の `agent/`、ハブの `.goalie/`・`.copilot-jobs/`、フック | 自動除外なし |

リモートの公開範囲は推測しません。Git からの除外と、投稿を Copilot に渡せるかの判定は別です。
旧版が追加した規則や手書きの規則、Git の索引・履歴は変更しません。旧版から切り替える場合は、各フォルダの `.gitignore` にある
`# Goalie: private intake (do not commit)` 以下の規則と、`.git/info/exclude` の `.github/hooks/goalie.json*` を確認してください。
Git で非共有のファイルが追跡中・再包含されている場合は知らせます（自動削除しません）。
非共有の投稿から共有側の要約や Wiki を作らないでください。Git の強制追加や他の同期サービスによるコピーは防げません。

#### 派生物の出典 ID と棚卸し（非共有化したときに止める）

集約マークダウンの投稿から goalie が作って残すもの（派生物）は、どの投稿から作ったかを共通の欄 `source_ids`（投稿の同一性 `source:scope:id` の昇順の配列）に持ちます。集約投稿に由来しないものは空の配列です。

| 派生物 | 置き場所 | 非共有になったとき |
| --- | --- | --- |
| 依頼 | `.copilot-jobs/pending`・`running`・`dispatched` の先頭の印 | 未送信は取り下げ（`tmp/*.withdrawn.md`）。取りかかり中・振った後は結果不明なので触らず、送信済みとして保留に数える |
| 提案 | `.goalie/discovery/proposals/*.json` | 非共有にする。書き出し済みの取り下げと承認・登録の保留は提案の同期が行う |
| 出来事 | `.goalie/events.json` | 一覧が止まっていても、state と出来事ノートの区分を非共有にする（ノート本文は残るので、`agent/events/` 自体を共有する運用では区分だけでは足りない）。Git 管理下で追跡中・再包含・除外なしのノートや、リンク・読めない・範囲外のノートや、台帳に指定があるのに Vault を特定できない場合は完了にせず停止失敗として確認待ちにする（履歴・同期済みは回収できない）。ほかの処理が使っている間は反映待ちとして保留に数える |
| Discovery 評価 | `.goalie/discovery/evaluation.json` | `prompt.md` を消す（依頼は取り下げる） |
| 登録済みの仕事 | `.goalie/works/*/state.json` の `discovery_origin` | 仕事の `prompt.md` を消す（依頼は取り下げる） |
| ナレッジまとめ・再編したページ | Wiki の `digest/`・`private/digest/` の frontmatter | 生成が止まっていても、共有のまとめから非共有・削除の出典を外す。再編したページは、その投稿に基づく行だけを外す（題の元になった投稿ならページごと）。台帳に無い共有のまとめは原本を退避して外す（公開分は生成の再開時に作り直されるまで共有側に無い）。退避できない間は共有側を消さず、停止失敗として次の回に再試行する |
| 「今日」の候補 | `.goalie/today-pilot/catalog.json` | 棚卸しの対象外。「今日」は非共有のハブだけで動き、表示・承認・受け渡しの直前に毎回出典を照合する |

止め方は 2 つです。どちらも、これまでの直前照合（依頼の取り出し・提案の承認・評価の受け取り・仕事の起動の直前の照合）はそのまま使い、足りない分だけを足しています。

- **逆引き**: 集約マークダウンを読んで、投稿の区分が共有から非共有に厳しくなったことを版の台帳で見つけた時点で、その出典 ID を持つ派生物を探して止めます。逆引き用の索引は持たず、その都度派生物の `source_ids` を読みます。ほかの処理が使っていて止められなかった分は、受け口（`.goalie/derivative-restricted/` のイベントごとのファイル）に、版の台帳を確定する前に保存します。保存に失敗したら台帳を進めずに止めます。棚卸しが取り込んで優先して照合し直し、取得できたファイルだけを消します（ロック競合・途中で止まっても記録を失いません。読めない受け口は未処理として残します）。共通欄 `source_ids` だけの依頼・提案も直前照合で止めます（版の記録が無い出典は保留）。
- **棚卸し**: 毎分の `goalie run` の段（未完走・最終完了から 24 時間超・逆引きの差分・共有側の残存や反映待ち・停止失敗があるとき）と、`goalie batch` の毎日 04:30 の段で、全派生物の出典 ID を照合します。起動直後も、残存が確認待ちのまま、または完走後に共有側の実体が同期・復元で戻った場合は、次の毎分段で再照合します。1 回に 200 件まで照合して状態を保存し、次の回は続きから始めます（`goalie system derivatives run --dir <ハブ> [--chunk N]`）。途中で変わった派生物は差分に戻し、差分が空になって全件を照合し終えたときだけ最終完了時刻を進めます。照合できなかった派生物は理由を記録して次の回に再試行し、1 件も進まなかった回は連続失敗に数えます。状態はハブの `.goalie/derivative-inventory.json`にあり、題・本文・ファイル名は入れません。棚卸しは設定では止められません。ナレッジのまとめや出来事一覧を止めていても、共有側の撤回は止まりません。集約マークダウンの置き場所が未設定のハブでも、旧形式の確認は行います。

判定は投稿の照合（出典 ID・版・区分、両方の置き場所と過去の版のうち最も厳しい区分）と同じです。

- 明示の非共有化・削除・版違いは、未送信の分を止めます。投稿 ID が確定した非共有の宣言（`visibility: private` など）は、同じ投稿の必須欄の欠落や frontmatter の不正があっても明示の非共有化として扱います（ID が未確定なら警告だけ）。
- 集約マークダウンに見当たらない投稿は削除扱いにせず、戻るまで保留します。印付け・振り分けの未送信バッチは、出典のそろった候補で組み直せます。
- 出典 ID の無い旧形式（共通の欄も旧の欄も無く、集約投稿に由来するとみられるもの）は、本文の似かたから出典を推測しません。削除もせず、一度だけ保留にします。依頼は `held/unguarded`・`held/invalid` に移し（移し済みなら動かさない）、提案・評価・仕事の記録には `source_held`（理由と初回時刻）を一度だけ書きます。保留した提案は承認・登録・書き出しに、仕事は起動に、評価は受け取りに進みません。ナレッジまとめのファイルは書き換えず、棚卸しの状態に保留として記録するだけです。
- 保留した依頼は受け箱の外（`held/`）か未送信のまま置くので、ほかの依頼の取り出しを塞ぎません。

`goalie system doctor` は常に「派生物の出典照合」の 1 行（未照合の件数・最終完了時刻か未完走・保留の件数と理由別の内訳・連続失敗の回数）を出します。保留があるだけでは異常にしません。最終完了から 48 時間を超えた・連続失敗があるときは警告です。`goalie system derivatives status --dir <ハブ>` も同じ件数を表示します（読むだけ）。続けて、共有する取得元の登録状態を常に 1 行出します。「今日」の取得元が、共有区分の登録および実在する取得元と一つも一致しないとき、または以前の名前 `teams` が残っていて Teams の取得元が実名しか無いときは警告を 1 行出します（取得元の名前は出さず、合否にも数えません）。非共有の Copilot 渡しと 90 日削除が未設定かどうか、以前の既定変更のあと渡し・共有化・削除が起きたかも 1 行出します。記録から分からないときは「不明」と出します。表示だけでは設定を変えません。未設定は警告ですが、すべて非共有として扱う安全側なので合否には数えません。明示の空の登録と登録済みは通常の行、登録エラーは警告で不合格です。表示だけでは設定を変えません。`posts` に読まないキー（以前の `archive_shared` など）があればキー名だけの警告を 1 行、置き場所が設定されていれば集約マークダウンの棚卸しの 1 行要約（ファイル数・投稿数と、未知のキー・`.md` 以外・未知の種類・共有側の誤配置・読めないファイルがあればその件数）を出します。ナレッジの整理の台帳があれば、反映保留の理由と開始時刻、未解消の警告の件数と最古の検出時刻を警告として出します（無効化していても保留が残っていれば出します。対象の名前・パスは出しません）。未処理と再訪待ちを数えた台帳なら、その件数といまの間隔・理由（`schedule.knowledge_curate` で固定しているときはその旨）を 1 行出します。これらと台帳・置き場所が読めないときの警告は、どれも合否に数えません。

「今日」には、最終完了から 48 時間を超えた（または未完走のまま 48 時間を超えた）・連続失敗が 3 回以上・保留が 1 件以上のときだけ、1 行にまとめて件数だけを出します。取り下げ・隔離に失敗したものは成功扱いにせず、連続失敗を待たずにすぐ出します。正常な分割処理の途中は出しません。どちらの表示にも、出典 ID・題・ファイル名は出しません。

**回収できないもの**: 既に外へ出た内容（Copilot や振り先に送った依頼、Teams・同期フォルダへ書き出した提案、同期クライアントが運んだノート、Git で追跡・コミットしたファイル）は取り戻せません。ローカルの取り下げや退避は、それ以上外へ出さないための処置で、回収できたことにはなりません。同期済みの過去分を、あとから回収済みとは扱いません。取りかかり中・振った後の依頼は「送信済み」として保留に数えるので、振り先のセッションと成果物を確かめてください。

### 収集と採否

`require_approval` に該当せず `auto_execute` に一致する提案は、受付時に自動承認します。
キューには `decision.by = "policy"` と承認理由が残り、journal には一致した条件が残ります。
次の `act` が現在の承認条件を再確認してから登録を進めます。条件から外れた提案は承認待ちに戻ります。
自動承認の効力は登録までで、
実行には登録先の既存 policy・フック・`done_check` が適用されます。
自動承認された提案も `proposals_per_day` の受付枠を消費します。

```sh
python goalie.py posts harvest --dir C:/work/goals/estimate
python goalie.py proposal list --dir C:/work/goals/estimate
python goalie.py proposal show --dir C:/work/goals/estimate p123
python goalie.py proposal approve --dir C:/work/goals/estimate p123 --reason "計画と完了条件を確認した"
python goalie.py proposal reject --dir C:/work/goals/estimate p456 --reason "既存の計画で対応済み"
```

`--dir` には同じ目標フォルダを指定し、一覧に出た ID を使います。

| コマンド | すること |
|---|---|
| `list --dir <目標> [--status pending\|approved\|rejected\|all] [--json]` | 既定は承認待ち。受付日時の新しい順、同時刻は ID 順。JSON は提案レコードの配列で、0 件なら `[]` |
| `show --dir <目標> <id> [--json]` | 根拠、全出典と該当箇所、規模・リスク、推奨ルート、採否と理由、登録先・処理状況を表示。JSON は提案レコード 1 件 |
| `approve --dir <目標> <id> --reason <理由>` | `pending` を `approved` にして、次の act に渡す |
| `reject --dir <目標> <id> --reason <理由>` | `pending` を `rejected` にして、次の act に渡す |

採否には空白以外の理由を書きます。同じ判断を再送すると最初の判断が表示されます。
承認した提案の登録が止まっている場合は `show` で理由を確認できます。

| 終了コード | `posts harvest` | `proposal` |
|---|---|---|
| 0 | 収集完了、または設定で無効 | 表示または判断の記録が完了。空の一覧、同じ判断の再送も含む |
| 1 | ソースや索引の処理に失敗。stderr と journal を確認 | ID が無い、逆の判断が記録済み、またはキューの読み書きに失敗。stderr を確認 |
| 2 | 引数、目標フォルダ、設定が不正 | 引数、目標フォルダ、理由の形式が不正 |
| 3 | 目標ロックの競合 | 目標ロックの競合 |

日次収集は [毎分まとめて動かす](#毎分まとめて動かすgoalie-run)の harvest の段が動かします（既定は毎日 6 時・13 時・20 時、逃した枠は 6 時間以内なら直近の枠を 1 回だけ、ロック競合の終了コード 3 は「再試行」）。
目標が複数ある場合は `.goalie/config/goalie.json` の `harvest.goals` に目標のフォルダを並べます。
既存の tick DAG が公開済みの索引を使い、依頼を起こさなかった回も `act` が採否を取り込みます。

#### 提案と採否を同期する

```sh
python goalie.py proposal export --dir C:/work/hub --outbox "C:/Users/you/Example Org/Muse/outbox"
python goalie.py proposal import-decisions --dir C:/work/hub --inbox "C:/Users/you/Example Org/Muse/proposal-inbox"
```

`--dir` はワークスペース、または有効な `state.json` のある目標です。
outbox は必要に応じて作成します。inbox は既存のフォルダを指定してください。
`export` は `.goalie/discovery/proposals/` の承認待ち提案を `<proposal_id>.proposal.json` に書き出します。

```json
{
  "type": "goalie-proposal",
  "version": 1,
  "proposal_id": "p123",
  "proposal_hash": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
  "title": "計画を確認する",
  "why": "完了条件を明確にする",
  "size": "small",
  "risk": "readonly",
  "suggested_route": "goal",
  "received_at": "2026-12-08T09:00:00+09:00",
  "exported_at": "2026-12-08T00:01:00+00:00"
}
```

`proposal_hash` は `id,title,why,size,risk,suggested_route,received_at,evidence,signal_ids` を
キー順でソートし、空白を挟まない UTF-8 JSON にした SHA-256 です。
`exported_at` は UTC の ISO 8601 です。`evidence`、`signal_ids`、`append_target`、`execution_ref` などの内部項目は出力しません。
同名の既存ファイルは `exported_at` 以外が一致すればスキップし、内容が違う場合や壊れた JSON の場合は衝突として報告します。
出力は一時ファイルから原子的に公開し、既存ファイルは上書きしません。

集約マークダウンの投稿を根拠にした提案は、書き出し・採否の取り込み・提案ノートの更新・登録の直前に、根拠の投稿の今の区分を確かめます。

- 投稿が非共有になっていれば、その提案を非共有として記録し直し、書き出しません。書き出し済みで未送信のファイルも outbox から消します。Teams 経由の承認は適用せず、登録もしません（却下は適用します）。本人のローカル承認（`proposal approve` と Obsidian）は非共有でも進められます。
- 根拠の投稿を確認できない、または変更・削除されたときは、判定を保留します。書き出し済みのファイルは消さず、投稿が戻れば同じ採否を取り込めます。`proposal approve` も保留の理由を出して止まります（却下はできます）。提案ノートの状態は「保留」になります。
- Teams 経由で承認したあとに根拠が非共有になった提案は、承認のまま登録を止めます。本人が `proposal approve` で承認し直すと登録に進みます。自動承認だった提案は承認待ちに戻します。

`import-decisions` は `<decision_id>.decision.json` をファイル名順に読みます。
次のキーをすべて指定し、余分なキーは入れないでください。

```json
{
  "type": "goalie-proposal-decision",
  "version": 1,
  "decision_id": "tm-12345-approve",
  "proposal_id": "p123",
  "proposal_hash": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
  "decision": "approve",
  "reason": "計画を確認した",
  "decided_by": "user-id",
  "decided_at": "2026-12-08T09:05:00+09:00"
}
```

- `decision_id` は名前と一致させ、先頭は ASCII 英数字、以降は ASCII 英数字・ハイフン・アンダースコア・ドットで最大 128 文字です。Windows の予約名、末尾のドット、大文字・小文字だけ違う重複は拒否します。
- `proposal_id` は `p` と 1〜128 文字の ASCII 英数字です。提案から `proposal_id` と 64 桁の小文字 16 進数の `proposal_hash` をそのまま返します。
- `decision` は `approve` または `reject` です。`reason`（最大 4096 文字）と `decided_by`（最大 256 文字）には空白以外の文字が必要です。`decided_at` は最大 64 文字のタイムゾーン付き ISO 8601 です。
- 採否の記録には指定の日時、`teams:` を付けた応答者、前後の空白を除いた理由を使います。承認済み提案は次の `work cycle`（ワークスペース）または `goal act`（目標）で登録します。
- 提案ハッシュの不一致、すでに記録された逆の判断、同じ採否 ID で異なる内容は衝突です。同じ判断はスキップします。衝突した採否は、提案が現れるなど条件が変われば同じ内容のまま再評価されます。`.goalie/discovery/proposal-decisions.json` は採否 ID ごとに採否 JSON 全体のハッシュと処理結果を保持します。台帳の破損時は採否の適用を止めます。取り込み済みの採否 JSON は削除しないため、必要に応じて定期的に退避してください。
- 両コマンドは目標またはワークスペースの既存ロックを使います。提案キュー、提案・出力先・採否・台帳の各ファイルにシンボリックリンクは使えません。JSON の重複キーと非有限数は拒否します。

stdout に JSON を 1 件出します。出力時は `{"exported":[],"skipped":[],"conflicts":[],"invalid":[]}`、
取り込み時は `{"applied":[],"skipped":[],"conflicts":[],"invalid":[]}` です。
`invalid` はファイル名、それ以外は出力時に提案 ID、取り込み時に採否 ID を返します。
個別の不正や衝突があっても他のファイルを処理します。

| 終了コード | 同期コマンドの結果 |
|---|---|
| 0 | 成功（対象 0 件やスキップを含む） |
| 1 | 衝突、不正ファイル、台帳の破損、入出力の失敗 |
| 2 | 不正な引数・`--dir`、または存在しないかフォルダでない inbox |
| 3 | ロック競合 |

### Obsidian Vault を読む

1. Obsidian を **1.12.7+ のインストーラ**で更新し、設定 → 一般 →「コマンドラインインターフェイス」を
   有効にして案内どおりに登録します。Windows ではターミナルを開き直し、ユーザーセッションで動く
   Dagu も起動し直して PATH を反映します。[Obsidian 公式 CLI リファレンス](https://obsidian.md/help/cli)
2. 対象 Vault を開き、harvest を動かすユーザーの GUI セッションで次を確認します。

   ```sh
   obsidian version
   obsidian vault="Work Notes" search query="task-todo:" format=json
   ```

3. `collectors.vault` に同じ Vault のルート 1 つと Vault 名または ID を設定し、
   `"enabled": true`、`"mode": "auto"` で harvest を一度動かします。出典が索引に載り、
   Vault のファイルが変わっていないことを確認します。
4. 公式 CLI は GUI セッションでアプリに接続します。Dagu が Windows サービスで動き、
   対話セッションに届かない場合は、サービス実行ユーザーが Vault を読めることを確認し、
   同じルートを指定して `"mode": "files"` で動かします。`auto` で CLI が使えなかった回は、
   journal に理由を残してファイルの直接読みに切り替えます。

### ローカル Vault で判定・依頼・相談する

wizard の Obsidian 選択か、次のコマンドで既存のローカル Vault に `agent/` を用意します。
雛形は [`tools/goalie/setup_assets/obsidian-agent/`](setup_assets/obsidian-agent/) に同梱したもの（雛形の正本はここだけ。設計書の [例のノート](../../docs/guides/personal-agent/obsidian-frontend/agent/) は配りません）から、不足分をコピーします。
同梱版と内容が違う雛形（`agent/` 直下の `.base` と `agent/templates/` の 5 つ）は、古い内容を同じフォルダの `<名前>.bak` に退避してから新しい雛形に差し替えます。
`agent/today.md` は初回だけ作成し、再設定で上書きしません。候補・承認・結果の区画だけを更新します。

内容の違う `.bak` が既にあるときは退避先を上書きせず、その雛形も差し替えずに結果へ表示します。`.bak` を確かめて片付けてから再実行してください。
`requests/` や `threads/` などに書いたノートは変更しません。
`.obsidian/` がある場合は既存設定を優先し、プロパティ型と「今日」「判定待ち」のブックマークを補います。
導入済みのプラグインに限り、QuickAdd の「依頼を書く」「スレッドを始める」「抜粋からCopilot Appに依頼」と空いているホットキー
（順に Mod+Alt+R、Mod+Alt+T、Mod+Alt+E）、Templater のテンプレートフォルダと依頼・スレッドの割当を追加します。
Templater のファイル作成時の自動実行は有効化しません。プラグインなしでも frontmatter を直接編集できます。
スレッドはプロパティの `submit` にチェックを入れて送信し、`seen` で既読にできます。Meta Bind は任意です。「送る」「既読にする」ボタンは固定値を書くだけなので JS Engine は不要です。

初期配置コマンドはリポジトリ側で実行してください。同期や Obsidian CLI は不要です。

```text
python tools/goalie/goalie.py vault setup --dir C:/work/hub --vault C:/work/Vault
python tools/goalie/goalie.py system targets sync --dir C:/work/hub
python tools/goalie/goalie.py vault sync --dir C:/work/hub
```

毎分の Dagu 例は最後の巡回を `goalie run` の vault の段（`goalie vault import` と `goalie vault export`）として実行します。`.goalie/obsidian.json` がなければ何もしません。
設定は `vault`（絶対パス）、`folder`（既定 agent）、`settle_sec`（既定10秒）です。
任意の `outbox` を設定すると返信と確認待ちの通知 JSON を出します。Vault は同期対象外に置き、
機密や資格情報は依頼・題・報告に含めないでください。既知の資格情報の文字列を伏せても機密の自動判定はできません。

**ノートの一部を Copilot App に渡す**（[QuickAdd](https://github.com/chhoumann/quickadd) の [Template とインラインスクリプト](https://quickadd.obsidian.guide/docs/InlineScripts/) を使用）

1. QuickAdd を有効にした Vault で、Obsidian を終了して上記の `vault setup` を再実行し、Obsidian を開き直します。既存のコマンドや使用中のキーは上書きしません。
2. Markdown の編集画面で文章を選び、**Mod+Alt+E**（Windows は Ctrl、Mac は Command）かコマンドパレットの「QuickAdd: 抜粋からCopilot Appに依頼」を実行します。未選択ならカーソル位置の見出しから次の見出しの手前までを使います。見出しが無ければ範囲を選択してください。
3. `requests/` に開いた下書きの「依頼」に、例えば「移行のリスクを重要順に3つ挙げて」と書きます。「参考資料」には元のノート名と抜粋だけが入ります。引用内の一部の記号はテンプレートや埋め込みとして動かないよう全角になります。内容と振り先を確認し、「送る」か `submit` で提出します。
4. 既存の巡回と Copilot App の自動実行で通常の依頼として処理します。「今日」から同じノートの結果を確認でき、完了後は「続きを頼む」を使えます。アプリの直接起動や Kiro の高速レーンは使いません。

抜粋は4,000文字までです。`private/` 配下と `visibility: private` のノートは対象外です。選んだ内容は送信前に依頼ノートへ複製されます。共有できる範囲だけを選び、機密や資格情報は含めないでください。QuickAdd が無い環境で手動複製する場合は「依頼」を使います。

- `ideas/` の `decision` に「承認」か「却下」を入力します。却下には `decision_reason` が必要です。
  Teams の採否には通知の `revision` も整数で返します。承認者本人の確認は Teams 側で行います。
  判定の取り込みは `proposal import-decisions` と台帳を共有します。登録は既存の cycle または act が行います。
- `requests/` に「依頼」を複製し、固有の `ob-` から始まる ID と本文を記入して `submit: true` にします。
  「確認事項:」で始まる報告には「回答」を複製し、`parent` に元の ID を指定します。続きの下書きは `followup: true` で作ります。
- `threads/` に「スレッド」を複製し、固有の `th-` から始まる ID を付けます。`### 人` に続けて書き、`submit` にチェックを入れます。goalie が受付番号を付けてチェックを外します。
  テンプレート式は手動なら日時と ID に置き換え、カーソル式を消します。振り先（`target`）には targets.json の登録名か `auto` を書きます。`auto` はハブの Copilot が登録済みの振り先の説明を見て選び、スレッドの続きの発言は同じ振り先に渡します。空なら既定値、既定値も無ければハブのフォルダでセッションを起こします。`use:`・`prefer:` でツールを指名する依頼は登録名で指定します。
  高速レーンは予算設定に加え `engine_switch.stage_engines.chat` を `kiro` にし、`force_copilot` を無効にした場合に利用できます。
- `events/` の出来事ノート（`category: 出来事`）は「提案を作る」「見送る」で選びます。設定と流れは [出来事一覧で出来事を選んで提案を作る](#出来事一覧で出来事を選んで提案を作る) を見てください。
- 通知・期限の連携元は `.goalie/event-inbox/*.json` に `notification_id`、`category`（通知・期限・結果）、`summary` を置けます。
  読めない・形式の違うファイルは標準エラーに名前を出して飛ばし、ほかの同期は続けます。
- `use: 名前` は必須、`prefer: 名前` は推奨です。目録は `.copilot-jobs/tool-catalog.json`、
  人の追記は同階層の `tool-catalog.local.json` の `items` 配列です。未登録・曖昧な指示は確認待ちになります。
  必須の指示は goalie の作法フックの観測と報告の「ツール: 名前」の両方が必要です。未観測なら一度再試行し、失敗は
  `.copilot-jobs/escalations/` に残します。試運転用 CLI 引数は policy の `dry_run_args` に配列で設定します。
- `system targets sync` はスキルの説明（なければ見出し・冒頭文）、業務のタイトルと説明、CLI の名前と説明から
  `derived_keywords` を最大 12 語抽出します。手登録の `triggers` に一致する候補がなければ、
  異なる 2 語以上で「候補 use:」を 1 行表示します。承認や実行の条件は変わりません。
  `tool-catalog.local.json` の `items` に `{"name":"monthly-report","derived_keywords":[]}` を入れると
  そのツールの抽出語を無効化できます。残したい語だけを配列に指定することもできます。
  学習対象の業務では一致語を `kw:` 特徴として記録し、候補の順位には使いません。
- 依頼に書いた `use:`・`prefer:`・「〇〇を使って」は、受け付けた時点で本人の選択として学習台帳に残します（`use:` を
  `prefer:` より重く数えます）。直前に「候補 use:」を返した依頼ノート・スレッドでは、次の送信で同じツールを指定すると
  候補の採用、別のツールを指定すると候補の修正として残します。指示を書かずに送った場合は何も残しません。
  特別な操作は不要で、依頼本文は残しません。候補の順位・権限・承認は変わりません。`learning: false` で止められます。
- `discovery.collectors.tool_directives.enabled` を有効にすると harvest が成否を集計します。
  別名・トリガーの追加は承認後に反映します。任意の `knowledge_log` に既存の `meta/log.md` の絶対パスを指定すると成功の観察を追記します。

[詳細設計と検証手順](../../docs/guides/personal-agent/obsidian-frontend.md)

## 権限・作法フック

### フックが効く範囲

フックのファイルは、そのフォルダで開いたすべての Copilot セッションから呼ばれます。goalie は次のセッションだけを扱い、
ほかには何も止めず、案内せず、記録しません。

| 場所 | 扱うセッション |
|---|---|
| ハブ・目標のフォルダの中 | すべて（設定と記録を守るため） |
| 振り先のフォルダ | goalie が渡した依頼のセッションだけ。同じフォルダで自分が開いたセッションは、依頼が動いている間も対象外 |

- 依頼のセッションは、渡した依頼文の先頭の `[goalie 依頼 …]` の行で見分けます。この行を消したり、自分のセッションの先頭に貼ったりしないでください。
- 見分けられないセッションは対象外として通します。危険な操作の確認も効きません。「作業の記録」の「フック未稼働」か、滞留の通知の「開始の記録がない」で気づけます。
- 呼び出し自体は全セッションで起きます。goalie や Python を消してフックのファイルだけを残すと、Copilot がそのフォルダのツールをすべて止めます。goalie を外すときは `.github/hooks/goalie.json` も消してください。

goalie の権限判定フックは、作業フォルダの
祖先からワークスペースを探し、共有受け箱の `running/` にある `goalie-w1` などのジョブラベルと仕事索引を照合します。
担当を一意に特定できないときは読み取りに制限します。担当が分かると、その仕事の `outbox/`・`notes/` と共有作業
ファイルへの書き込みを policy と作業範囲に従って許可します。他の仕事の領域と状態・索引・policy などの管理ファイルへの
書き込みは拒否します。

#### フックの扱い（補助と厳格）

ハブの `policy.json` の `tools.mode` で選びます。`goalie system setup` の確認画面の「自動実行／フックの扱い」が書き、
既定は「補助」です。項目が無いハブは「厳格」として動き、無人の自動更新では変えません。

| 操作 | 補助（`assist`） | 厳格（`strict`・項目なし） |
|---|---|---|
| 知らないツール、スキル、Web、MCP、ふつうのコマンドと書き込み | 通して記録する | 下の表で許したものだけ通す |
| `tools.git_push_hosts` に無い送信先への `git push`・remote の追加、広い範囲の削除、`tools.confirm` に書いたツール | 承認待ちにして知らせる | 許していなければ止める |
| 設定・承認の記録・受け箱・フックの直接変更、設定や承認など人が行う goalie のコマンド | 止めて知らせる | 止める |
| `tools.deny` に書いたツール | 止める | 止める |

- 補助では、振り先のフォルダでも、goalie が振った依頼のセッションに同じ確認をします。ほかのセッションには何もしません。
- `tools.git_push_hosts` が未設定なら、送信先は確認しません。送信を承認制にするには、確認なしで送ってよいホストだけを書きます（無ければ空配列）。
- 広い範囲の削除は、作業フォルダ全体・その外（一時フォルダを除く）・`.git`・対象を決められない指定の再帰的な削除と、`git clean -fd` などです。
  中のフォルダを名指しで消すのは通します。スクリプトの中で行う削除や送信は見分けられません。
- 調べものの回と、業務を作る・試す回の書き込みや外部送信の範囲は、補助でも変わりません。

```json
{ "tools": { "mode": "assist", "git_push_hosts": ["gitlab.example.local"], "confirm": ["mail_send"] } }
```

承認待ちになると、そのセッションは読むこと以外できなくなり、依頼は通常の期限切れの対象から外れて選択を待ちます。
14 日たっても選ばれなければ、承認待ちを期限切れとして依頼を終えます。途中の変更は作業フォルダに残ります。
却下したときは作業先を空けますが、期限切れのときは、変更が残っている作業先と、変更の有無を確かめられない作業先を確認待ちのまま残します。
同じ「実行の確認待ち」に、期限切れ時と現在のブランチ・HEAD・変更の件数、同じ作業先で待つ依頼の件数、結果へのリンク、解放の操作を出します。変更の有無が分からない作業先は、「解放可能」とは分けて出します。操作の本文や差分は出しません。作業先がリポジトリの一部フォルダでも、そのフォルダの中だけを見ます。
毎分の処理では解放せず、片付けを確認した人が解放するまで、同じ作業先の次の依頼は待ちます。解放するときに状態が変わっていれば、確認をやり直します。
最初から変更なしと確かめられた作業先は、期限切れでも保留しません。ほかのフォルダ宛ての依頼は止まりません。
同じフォルダ宛ての次の依頼も、途中の変更が残っていなければ（ハブ、または変更をすべてコミット済みの Git フォルダ）先に進めます。
Git では追跡中の変更と通常の未追跡を見ます。無視設定の対象は原則として数えませんが、その依頼が作ったと分かる成果物は数えます。
コミットしていない変更が残っているとき、Git 管理外のフォルダ、削除の承認では、変更が混ざらないよう選ぶまで待たせ、ノートにそう表示します。
許可した依頼は、いま動いている依頼が終わってから再開します。待つ間にコミットが増えたり、ブランチが変わったりしたら、送信はもう一度確認します。
毎分の `goalie run` が、出来事一覧・「今日」・同期フォルダ（`outbox/<番号>.approval.json`）で知らせ、
Wiki の `private/実行の確認待ち.md` に操作の内容と選択欄を出します。選べるのは次の 3 つです。

- **1 回だけ許可して再開する**: 依頼を受け箱に戻し、続きから新しいセッションに渡します。許可は、同じ依頼・同じ作業場所・同じ内容の操作 1 回だけに効きます。
- **この作業場所では、この送信先（ツール）を90日間確認せずに許可して再開する**: 表示した送信先のリポジトリ、またはツールを、同じ作業場所に限り 90 日間は確認しません。使っても期限は延びません。期限が切れるか作業場所が違うときは、また承認待ちになります。
  この版より前に許した送信先・ツールは、移行した時点から 90 日で失効します。その間は作業場所の記録がないため、従来の範囲で有効です。再確認して改めて許したときは、その作業場所に限ります。
- **却下して依頼を終える**: 依頼を失敗として終えます。途中の変更は作業フォルダに残ります。

有効な 90 日間の許可は同じノートに一覧し、取り消せます。チェックは次の `goalie run` で取り込みます。Wiki を使っていないときや、すぐ反映したいときは端末で行います。

```bash
goalie system jobs approvals --dir <ハブ>
goalie system jobs approvals --dir <ハブ> --id <番号> --decision once   # always / reject / ack（止めた操作を確認した） / revoke（90日間の許可を取り消す） / release（期限切れのあと作業先を解放する）
```

「今日」の依頼と期限付きトークンの依頼は途中から再開できないため、承認を求めずに止めて知らせます。
選択と使用の経緯は受け箱の `action-approvals-history.jsonl` に残ります。90 日間許した送信先・ツールは
受け箱の `action-approvals.json` の `always` にあり、ノートの取消か `--decision revoke` で消せます。

補助は事故を減らすためのもので、悪意への防壁ではありません。同じ OS ユーザーで動く以上、選択欄を人が押したことは
確かめられません。社外の人が書ける入力を扱うハブでは「厳格」にします。

#### 厳格で通すもの

フォルダのフック（`.github/hooks/goalie.json`）の `preToolUse` は `policy.json` の `tools` と照らして、次のものを止めます。

| ツール | 通すもの | 足し方 |
|---|---|---|
| ファイルを読む | 目標のフォルダの中 | `tools.read_allow` にフォルダを足す |
| ファイルを書く | 目標のフォルダの中。ただし `policy.json`・`state.json`・`journal.jsonl`・`.goalie/`・`.github/`・受け箱は変えられない（受け箱の `tmp/` に報告を書くのは通す） | 足せない |
| コマンド | 受け箱とのやりとり（`goalie.py job next` / `report` など）だけ。`;`・`&&`・パイプ・リダイレクトなどでつないだものは止める | `tools.shell_allow` に正規表現を足す。`tools.shell` を `allow` にすると通常のコマンド検査を省き、`deny` にすると止める |
| Git の送信先 | `tools.git_push_hosts` が未設定なら無検査。設定すると `git push` と remote の追加・URL 変更の送信先を `tools.shell: "allow"` でも先に検査する | `tools.git_push_hosts` にホスト名を足す（サブドメインも許可、`*` で全ホストを許可、空配列で全送信先を拒否） |
| Web | なし | `tools.web_allow` にホスト名を足す（`*` で全部） |
| そのほか（MCP のツールなど） | なし | `tools.allow` にツールの名前を足す。`tools.deny` に書いたツールは必ず止める |

受け箱の `.claim.lock` は OS の排他に使います。競合中の `next` は待機時間の範囲で再試行し、
時間切れでも空の受け箱（「なし」）と扱いません。引き渡し・開始時の取得ロックも最大60秒待ちます。
ロックファイルは削除せず、残っている別のセッションや処理を確認してください。

Windows では、「今日」・依頼・設定などほかのコマンドも、別の処理がロックを使っている間は最大60秒待ちます。
それでも空かなければ「ほかの goalie の処理が使用中です」とロックファイルの場所を出して止まります。
終わらないときは、表示されたロックを使っている処理（毎分の `goalie run` など）が残っていないか確認してください。

ハブでは、担当未割当でも Copilot の組み込み `read_powershell` / `list_powershell`（Bash 版も同様）で
実行済みコマンドの出力・状態を確認できます。新しいコマンドの実行、端末への入力・停止は別の権限判定のままです。
`tools.deny` と `tools.shell: "deny"` はこの確認にも優先します。
引数の形式は Copilot の版によって異なるため、組み込みツール自体に検証を任せ、goalie はコマンド・入力・書き込み先などの操作指定と不正な JSON を拒否します。許可時も拒否時も、引数についてはキー名と型だけを `hook.jsonl` に記録し、値は記録しません。

ハブの自動実行が依頼を別の作業セッションへ渡すとき、Copilot がツール（例: `create_session`）を使う版では、
ハブの `policy.json` の `tools.allow` にその名前が要ります。無いと拒否され、依頼を渡せません。
`create_session` は `goalie system setup` が既定で足します。やめるときは確認画面の「自動実行／作業セッションの作成」で
「許可しない」を選びます。後から `policy.json` を手で直した場合は、選び直すまでその状態を保ちます。
無人の自動更新では、新しい許可を足しません。`tools.deny` にあるときは変えずに知らせます。
goalie は `create_session` の `workspace_type` に `branch`（既存のフォルダをそのまま使う）を指定するよう指示します。
`worktree` では別フォルダに複製され、コミットしていない変更やハブの受け箱が見えないため使いません。
担当未割当でも効くのは、このようなそのほかのツールだけです。ファイルの書き込みとコマンドは、`tools.allow` に書いても通りません。

```json
{ "tools": { "allow": ["create_session"] } }
```

`git push` で送信先を省略した場合は、Git の設定から既定の remote を特定し、push URL を検査します。

```json
{
  "tools": {
    "read_allow": ["C:/work/specs"],
    "shell_allow": ["^git (status|log|diff)\\b"],
    "web_allow": ["docs.example.com"],
    "git_push_hosts": ["github.com", "gitlab.example.local"]
  }
}
```

止めたときは、理由がエージェントに伝わります。通したもの・止めたものは `.goalie/hook.jsonl` に 1 行ずつ残ります
（ツールの名前と理由だけ。中身は残しません）。判定に失敗したときは止めます。

### フォルダのフックの導入と確認

Copilot アプリはセッションを開いたフォルダの `.github/hooks/*.json` を読みます。
ウィザードと `system hooks --dir` はフォルダごとに `.github/hooks/goalie.json` を置きます（`~/.copilot/hooks` の個人フックは Copilot CLI だけが読みます）。

初期設定ウィザードは権限・作法のフックを、ハブ・業務係・`targets.json` の各振り先のフォルダに置き、状態フォルダのパスを
受け箱の `targets.json` の `discipline.state_dir` に記録します。
既存の状態フォルダ・プロファイルは移動せず再利用します。複数ハブを使う場合は全ハブの `discipline.state_dir` を
同じ共有状態フォルダにそろえます。

フックの設置では Git の追跡や除外を条件にせず、`.git/info/exclude` も変更しません。
フックには機械ごとのパスが入るため、コミット前に内容を確認してください。
`.github`・`hooks` フォルダやフックのファイル・退避先がリンク（Windows のジャンクションを含む）なら書かずに止めます。

手を加えていない以前の goalie の生成物と完全に一致するフックだけを、いまの内容に更新し、
それ以外の既存のフックは手編集として上書きせず `goalie.json.new` に保存します（`system hooks --dir` も同じ）。
`.new` も手編集されていれば残して `.2.new`、`.3.new` … と次の名前に保存し、`.5.new` まで埋まっていたら書かずに止めます。
置き換えるときは同じフォルダに一意な名前の一時ファイルを新しく作って書き、決まった名前の一時ファイルは使いません。

これらの確認は、置き換える直前にもう一度行いますが、最後の確認から実際に置き換えるまでのごくわずかな間に
ほかの誰かがファイルを変えることまでは防げません。また、これらの確認は OS のアクセス権の代わりにはなりません。
フォルダを守るには OS のアクセス権を使ってください。
**フックを移すとき（ウィザードの実行・`system hooks --dir`）は、対象フォルダの Copilot セッションを閉じ、
ほかの人や別のツールによる同時の編集と、Git の操作（pull・checkout・merge など）を止めた状態で行ってください。**

無い振り先・相対パスの振り先には置かず、`system doctor` が警告します。
ハブの未割当時に生成された `runner.py next` が許可されることも、ウィザードの診断と `system doctor` の「作法フック」で点検します。ジョブは取得しません。拒否された場合は policy の shell 設定、フックと runner のパス、ハブと受け箱の経路などの理由を表示します。権限制御を無効化せず設定を確認してください。実際の Copilot セッションでの稼働確認は別に必要です。
実セッションの `next` が `--dir がハブのパスと一致しません` で拒否された場合は、ハブの `.goalie/hook.jsonl` を確認します。拒否行の `diagnostic` に、実際の cwd（`cwd_source` は payload または process）、指定された `requested_dir`、解決後の `resolved_dir`、照合先 `expected_hub` を記録します。PowerShell では `Get-Content .goalie/hook.jsonl -Encoding UTF8 -Tail 10` で読みます。ローカルパスを含むのでログを外部へ共有する際は伏せてください。コマンド全文や報告トークンは記録せず、許可判定も変更しません。 Windows の Copilot が拡張パス（例 `\\?\C:\work\hub`）を cwd に渡す場合は、通常の DOS/UNC 表記と同じ実体であることを確認してから揃えます。実体が違う・確認できない場合は表記を変えず、従来のパス照合を通します。

振り先を足したときはウィザードを再実行するか、手動で置きます。手動でも同じ状態フォルダを指定します。

```powershell
python C:\tools\goalie\goalie.py system hooks --dir C:\work\estimate --state C:\work\goalie-state
```

置いた（配置済み）ことと、効いている（稼働済み）ことは別です。各フォルダで Copilot アプリのセッションを開き、
禁止したダミー操作が断られて deny が記録されるのを確かめてください。すべてのフォルダで確かめるまでは、
以前入れた goalie プラグインを外さないでください。確かめた後に、二重に動かないよう外します。

```powershell
copilot plugin uninstall goalie@goalie
copilot plugin marketplace remove goalie
```

旧 `hookpack-discipline` を登録済みなら、既存設定を控えてから goalie の旧登録だけを無効化してください。他のフックは消しません。
旧プロファイルはそのまま再利用し、手編集された設定をウィザードで上書きしません。
フックはそのフォルダで開いたセッションだけで効きます。ファイルを置いていないフォルダのセッションには効きません。
管理設定の `strictPluginOnlyCustomization` に `hooks` が入っている環境では、フォルダのフックは読まれません。
Windows の Copilot アプリが Git 管理でないフォルダのフックを読むかは、実機では未確認です。

**フックが効いているかを最初に確かめてください。** ダミーの目標フォルダで、禁止したダミーファイルへの
書き込みを頼み、断られて `.goalie/hook.jsonl` に deny が増えることを確認します。
ナレッジ検索と完了報告の記録もダミー依頼で確認します（Copilot 実機の接続は未確認です）。

### 権限制御と作法確認の違い

Copilot のフックは `goalie policy hook --event <イベント> --state <状態フォルダ>` に統一しました。イベントは
`sessionStart`・`userPromptSubmitted`・`preToolUse`・`postToolUse`・`agentStop`・`errorOccurred`・`sessionEnd` です。

- 権限制御: 操作前に `policy.json` を読み、拒否された操作は実行させません。判定に失敗したときは止めます。
  目標・ワークスペースの外では、goalie が振った依頼のセッションだけを確かめます。
- 作法確認: 開始時に使用できるナレッジとステートマシンを案内し、検索・記録・ステート遷移を観測します。
  作法そのものを自動実行するのではなく、判定に失敗したら通します。quiet では不足を記録、active では完了報告の不足を
  同じ規則につき最大3回止めます。台帳・job 印・規則と、ハブの `.goalie/config/` にある `goalie.json`・
  `auto-update-source.json` をツールで変更する操作はモードを問わず止めます。
- 振り先の job 印を状態フォルダに置き（作業フォルダには書きません）、終わりの報告（`job report`）で台帳の要約を結果の末尾に
  「作業の記録」として写し、印を消します。印があるのに台帳がなければ「フック未稼働」と書きます。
  `job run --machine <名前>` で指名したマシンの終端も確認します。理由を残して省略する場合は
  `goalie policy ack knowledge-skip --reason "省略する理由（10字以上）"` のように記録します。
  種類は `knowledge-skip`（検索しない）・`sm-skip`（指名のマシンを使わない）・`sm-none`（作成候補を出さない）・
  `record-none`（記録しない）です。

  | 確認 | 内容 |
  |---|---|
  | E1 | ナレッジを検索した（または理由を残して省いた） |
  | E2 | 報告に `ナレッジ:` の行があり、記録したと書いたなら記録のコマンドを打った（記録しなければ「記録なし」） |
  | E3 | 依頼が指名したマシンを終端まで回した（途中でやめたなら失敗として報告し、最後のステートを書く） |
  | E4 | 報告の `マシン:` の行が、回したマシンと合う |
  | E5 | このフォルダにマシンが無く、マシンを使わなかったなら、報告に「作成候補」がある |

- 直接のナレッジ実行を goalie が制御する `job step` の依頼は、作法フックと重複して検査しません。
- 状態フォルダの `profile.json` で `packs.discipline.enabled` を有効にすると作法フックが動きます。
  quiet で記録を確認してから必要に応じて active に変更します。
  作法の台帳と job 印を引き継ぐため、状態フォルダを指定しないときは `GOALIE_HOOK_HOME`、`HOOKPACK_HOME` の順に参照します。
  どちらもなければ OS の状態領域の `goalie` を使います。そこに `profile.json` がなく、隣の `hookpack` にある場合は旧配置を使い続けます。

## 定型業務を頼む（業務係）

目標の 1 つを「業務係」にすると、ハブの issue に書いた依頼に合うステートマシン（statemachine-use の定義）を選んで
回します。合うものが無ければ、スキルを組み合わせて新しく作り、試運転してから登録します。実行の記録から直して、版を上げていきます。

Teams からの定型業務や Discovery の提案を業務係につなぐ設定は、[パーソナルエージェントの定型業務とステートマシン](../../docs/guides/personal-agent/README.md#定型業務とステートマシン)を参照してください。

```powershell
python C:\tools\goalie\goalie.py goal init --dir C:\work\goals\work --name 業務
```

```json
{
  "routines": {
    "skills_dirs": ["C:/Users/you/.copilot/skills"],
    "sources": ["C:/work/repo/.statemachine"],
    "write_skills": ["outlook-use", "redmine-use", "teams-use"]
  }
}
```

- `skills_dirs`：スキルの置き場（statemachine-use と、業務に使うスキルが入っているところ）。これを書くと業務係になります。
- `sources`：既にあるステートマシンの置き場（読むだけで、書き換えません）。agent-app のタスクの `.statemachine/` も使えます。
- `write_skills`：外のシステムに書き込むスキル。試運転では動かしません。
- `publish_to`：作ったステートマシンを登録する場所（既定は目標のフォルダの `.statemachine/`）。

### 頼む

```text
【業務】10 月の売上の報告を作って、部長に送って
```

1. 業務係が手持ちの一覧から合うものを選び、依頼から入力を埋めます。足りない入力は質問が来ます。
2. そのステートマシンを初めて使うときは、使うスキル（外へ書くものに印）を見せて承認を求めます。承認すると、
   以後は聞かずに回します。中身が変わったら、もう一度承認を求めます。
3. 次に起きたとき、Copilot アプリがステートマシンを最後まで回し、結果をハブの issue に書きます。

### 手持ちに無い業務

1. 業務係がスキルを選んで、目標のフォルダの `routines/<名前>/` に下書きを作ります。下書きは検証され、通らなければ直させます（3 回まで）。
2. 元の依頼の入力で試運転します。外へ書くスキルは動かさず、書く中身を作るところまでにします。
3. 試運転の結果と使うスキルを見せて承認を求めます。承認すると `.statemachine/<名前>/` に登録します。
   却下すると、理由を添えて直します。

### 直す・戻す

| 書き方 | 意味 |
|---|---|
| `【業務】直す r3 宛先は設定から読む` | その回の記録と理由をもとに直した版を作り、r3 と同じ入力で試運転して、承認されたら版を上げて差し替える |
| `【業務】直す monthly-report 件名を変える` | 最後の回の入力で、同じように直す |
| `【業務】戻す monthly-report` | 1 つ前の版に戻す |

同じステートマシンが直近 3 回で 2 回失敗したら、聞かずに直す版を作ります（登録するには承認が要ります）。
ほかの置き場（`sources`）のものを直したときは、元は書き換えず、目標のフォルダに直した版を登録します（以後はそちらを使います）。

業務は 1 件ずつ進めます。12 時間進まなかった業務は取り下げます。

| ファイル | 中身 |
|---|---|
| `routines/<名前>/` | 作っている・直している下書き |
| `.statemachine/<名前>/` | 登録したステートマシン |
| `.goalie/routines.json` | 台帳（承認した中身の指紋・使うスキル・版・実行の回数と成否） |
| `.goalie/runs/<名前>/<rN>.json` | 実行の記録（入力・最後のステート・成否・各ステートの出力の 1 行目） |
| `.goalie/routines-review.json` | 最新の見直し報告（日時・検査結果・関連する回 ID・処置） |
| `.goalie/routines-history/<名前>/` | 前の版 |

### 見直し（定期）

```powershell
python goalie.py goal review --dir C:/work/goals/estimate
```

業務が有効な目標で、台帳と実行記録を決定的な条件で検査します。定期実行には週 1 回の [Dagu の例](dags/goalie-review.example.yaml) を使えます。最新の報告は `.goalie/routines-review.json` にあり、`goal show` で日時と要見直しの件数を確認できます。

| 検査 | 処置 |
|---|---|
| `stale_failure` | 直近の実行で失敗していないステートの失敗集計を自動で整理 |
| `repeat_failure` | 直近 3 回で 2 回以上失敗し、改善の予定・進行中の改善・下書きの登録承認待ちがなければ、改善の回を追加 |
| `contradiction` | 同じ入力で成功と失敗が混じる回を要見直しにする |
| `orphan_run` | 台帳にも一覧にも無い業務の記録を要見直しにする |
| `stale_draft` | 試運転中・承認待ちで、関連する回の終了から 7 日以上たった下書きを要見直しにする。回がなければ下書きの `workflow.yaml` の更新日時を使う |
| `steady` | 実行が 10 回以上あり、直近 10 回がすべて成功したら、失敗集計を消して `goal show` に「安定」を表示。その後失敗すると外れる |

「要見直し」は、報告書の該当する回や下書きを人が確認する項目です。原因の記録や下書きが変わるまで毎回の見直しで出続け、同じ項目は初出の日時（`first_seen`）で見分けられます。改善の予定は通常の業務の流れで扱い、版の差し替えには承認が要ります。

## 様子を見る

```powershell
python C:\tools\goalie\goalie.py goal show --dir C:\work\goals\estimate
```

やったこと・捨てた提案・起きた理由は `journal.jsonl` に 1 行ずつ残ります。

| ファイル | 中身 |
|---|---|
| `goal.md` | 目標と完了の条件（人が書く） |
| `policy.json` | やってよいこと・起きる回数・完了の検査 |
| `state.json` | いまの状態・承認待ち・質問の実体化キャッシュ（スクリプトだけが書く。手で直さない） |
| `.goalie/state-events.jsonl` | 状態の変更履歴とスナップショット（状態の正本） |
| `inbox/` | 届いた返事 |
| `outbox/` | エージェントの提案（片付けると `.goalie/outbox-done/` へ移る） |
| `notes/` | エージェントの自分へのメモ |
| `journal.jsonl` | 記録 |
| `.goalie/hook.jsonl` | フックが通したツール・止めたツール |
| `.github/hooks/goalie.json` | フックの設定（`goalie.py system hooks` が置く） |

## 毎分まとめて動かす（goalie run）

Dagu の DAG は 2 本です。[agent-cycle](dags/agent-cycle.example.yaml) は毎分、① 依頼の受付（change-watch）→ ② `goalie run` の順に動きます。
[agent-batch](dags/agent-batch.example.yaml) は毎分 `goalie batch` を呼び、印付けや harvest などのバッチの段を動かします。

```powershell
python goalie.py run --dir C:/work/hub          # 毎分の段を順に動かす
python goalie.py batch --dir C:/work/hub        # 番が来たバッチの段を 1 件だけ動かす
python goalie.py run --dir C:/work/hub --show   # 段ごとの前回・次回・理由を見るだけ
```

- `run` は段の表を見て、番が来た段を呼ぶだけです。段の中身や Obsidian は知りません。毎分の段は `vault import → system derivatives run --if-due → proposal import-decisions/export → work cycle → jobs（system targets sync・system jobs export・system jobs notify-stuck）→ vault export → vault today-sync（有効時）` の固定の順で、1 つの段が失敗してもほかの段は動きます（`system derivatives run --if-due` は派生物の出典の棚卸しで、前回の完走から 24 時間たったとき、未完走の続きがあるとき、共有側の残存・反映待ち・停止失敗が残っているときに 1 区切り進めます）。印付けや harvest などのバッチの段は待ちません。
- 通常の出来事一覧・提案ノートに書くのは vault の段です（[「今日」](../../docs/guides/personal-agent/README.md#今日)の共通ホーム `agent/today.md` では、毎分の vault today-sync が候補・承認・結果の領域を更新します）。`goalie vault import` が Vault の操作（判定・承認・依頼・出来事の選択）をハブに取り込み、`goalie vault export` がハブの状態を Vault に書きます。
- 本人は `agent/today.md` の Meta Bind 操作で、元スレッド確認後に「未対応を確認」「返信済み」「対応済み」を記録し、未対応なら更新後に OK できます。受付・実行中の「取り消す」も次の `vault today-sync` が反映します。毎分の agent-cycle の「今日」はこのコマンド一つでノートの操作、処理、表示更新まで行います。新規候補のモデル依頼だけ既定15分間隔です。ボタンを使えないとき、`goalie proposal check-source --dir HUB --kind today ID VERSION --outcome open|replied|done` は、本人が元の会話を確認したことを記録します。`goalie request --dir HUB cancel REQUEST_ID` は依頼の取消です。対象は現在「今日」の依頼に限り。`job` は受け箱の実行用、`work` はワークスペースや Issue の確認用で、依頼の操作とは別です。
- `batch` の段は `marking`（印付け）・`event_triage`（振り分けと、`goalie knowledge digest` のナレッジのまとめ、`goalie knowledge pages` のナレッジの再編）・`knowledge_curate`（`goalie knowledge curate`。ナレッジの整理の探索・再訪。既定で有効）・`knowledge_curate_audit`（`goalie knowledge audit`。共有境界の監査と回答処理。15 分ごと）・`harvest`（`goalie posts harvest`）・`derivatives`（`goalie system derivatives run`。派生物の出典照合）・`auto_update`（[Git からの自動更新](#git-から-goalie-を自動更新する)、任意）です。`retention`（`goalie system prune --apply`。[古い記録の片付け](#古い記録を片付ける)）は、片付けを有効にしたときだけ毎日動きます。段の名前と `schedule` のキーは以前のままです。番が来た段のうち前の回と違う種類を優先し、1 回に 1 件だけ前景で動かします。番が無ければすぐ終わります。harvest は目標ごとに 1 件です。
- 「今日」の新しい候補は初回の範囲を出来事一覧と共有し、1 回に最大 5 投稿を扱います。候補作りの報告は種類・資料 ID・要約に限定し、Python が承認対象の依頼文を組み立てます。既存の配信設定と本人確認の期限は変わりません。[不在中の動きと設計](../../docs/plans/2026-12-28-goalie-resident-design.md)
- 「今日」では、根拠を確認できた候補のうち、却下もジョブ化もされていないものが `today_pilot.max_unacted_offers`（既定 5、整数 0〜80）に達すると、新規候補の生成を停止し、`agent/today.md` に停止中と表示します。
  表示枠を超えた候補も数えます。停止中は 1 日の生成枠を消費せず、未対応が上限を下回ると生成を再開します。0 でこの制限を無効にできます。
- 前の回が動いている間に来た回は Dagu が飛ばし、手で重ねて起動しても 2 つ目は何もしません。時間切れで止められた段は、次の回が「結果不明」として記録し、番の規則でやり直します。外へ依頼を出す段（印付け）は送る前に「この ID で送る」を記録し、次の回に受け箱を照合するので、同じ依頼を二重に置きません。
- 番の規則は `.goalie/config/goalie.json` の `schedule` に書きます。各段の既定は次のとおりです。
  - `marking` は 5 分ごと。
  - `event_triage` は 15 分ごと。
  - `knowledge_curate`（探索・再訪）は未処理＋再訪待ちの件数に応じて 15〜1440 分ごと。`schedule.knowledge_curate` で固定できます。
  - `knowledge_curate_audit`（共有境界の監査と回答処理）は 15 分ごとに固定され、`schedule` では変更できません。
  - `harvest` は毎日 `["06:00", "13:00", "20:00"]`。
  - `derivatives` は毎日 `"04:30"` に派生物の出典の全件照合を開始します。
  - `retention` は毎日 `"03:30"`、猶予 20 時間です（夜に PC が止まっていれば日中に動きます）。
  - `auto_update` は有効にした場合だけ毎日 `"06:00"`、猶予 12 時間です。
- 時刻の段は逃した枠を重ねて回さず、猶予内（通常 6 時間）なら直近の枠を 1 回だけ動かします。`at` には時刻 1 つの文字列も書けます（`"HH:MM"`、時は 0〜23、分は 0〜59）。成功した時刻より前の枠は、規則を変えた直後や時計を戻したときもやり直しません。`every_min` の段は時計を戻した直後に 1 回すぐ動きます。`every_min` と `at` を両方書いたときは `every_min` を使います。
- 明示した規則は既定値で補いません。規則が不正な段（規則が `[]`・`null`・`false`・`{}`、`every_min` も `at` もない、`at` が空、`"24:00"`、数でない `every_min`・`grace_hours` など）は、その段だけを `batch.json` に「設定不正」の失敗として残し、ほかの段は続けます（同じ理由の間は連続失敗を毎分は数えません。直せば通常どおり番になります）。記録は毎分の段が `.goalie/schedule.json`（`run` だけが書く）、バッチの段が `.goalie/batch.json`（`batch` だけが書く）です。待った秒数と動いた秒数も残します。
- 次の番を決めるのは `batch.json` だけです。これとは別に、`batch` が実際に動かした段の開始と終了を `.goalie/batch-runs/YYYY-MM-DD.jsonl`（置き場所を移行したハブでは `.goalie/log/batch-runs/`。日付ごと、30 日分。ルーチンの実行記録 `.goalie/runs/` とは別）に 1 行ずつ足していき、あとから何をしたかを確かめられます。番の段が無い回は残しません。設定不正は理由が変わったときだけ 1 行残します。各行に残すのは段・時刻・結果・秒数と決まった結果の区分だけで、理由の文やファイル名は残しません。この履歴を書けなくても `batch` は止まりません。`run --show` は段ごとの状態に加えて、直近 24 時間のバッチの結果ごとの回数（成功・対象なし・再試行・失敗・結果不明）と直近の実行数件を表示します。開始だけで終了の記録が無い実行は「結果不明」として数えます（いま動いている実行は除く）。
- バッチの段を足すとき（Redmine の取り込みなど）は段の表に足すだけで、agent-batch の DAG は変えません。
- `.goalie/config/goalie.json` の `run` に、結果の書き出し先（`outbox`）、提案の採否の受け取り先（`proposal_inbox`）、提出台帳（`ledger`）、成果物（`artifact_root`）、滞留のしきい値（`stuck_threshold_sec`）、動きの無いセッションのしきい値（`idle_threshold_sec`、既定 1800 秒）を書きます。`run.settle_sec` は vault の段に渡す、ファイルの変更が落ち着くまでの待ち時間（秒）です。未指定なら `obsidian.json` の `settle_sec`（既定 10 秒）を使います。コマンドの引数で渡した値が優先です。初期設定ウィザードがこのファイルと 2 本の DAG を書きます。

## 古い記録を片付ける

済んだ依頼や動作の記録がディスクを埋めないよう、`retention.enabled` が `true` のときだけ、保持日数（既定 90 日）を過ぎたものを毎日自動で消します。未設定は消しません。有効にするときは、初期設定の対話で、ハブと `harvest.goals` の目標を合わせた対象の件数と最古日を確認します。走査できない対象があるときは件数を不完全として示し、有効にしません。

```powershell
python C:\tools\goalie\goalie.py system prune --dir C:\work\hub          # 何がどれだけ消えるかを見る（消さない）
python C:\tools\goalie\goalie.py system prune --dir C:\work\hub --apply  # いま消す
```

| 消すもの | 条件 |
|---|---|
| 済んだ依頼と結果（`.copilot-jobs/` の `done`・`results`・手の記録など） | 同じ依頼のファイルがすべて保持日数より古い |
| Kiro の実行記録、処理済みの提案（`outbox-done`・`dropped`） | 保持日数より古い |
| フックの記録（`hook.jsonl`） | 保持日数か 20 MB で 1 世代前（`hook.1.jsonl`）に切り替え、その前の世代を消す |
| 業務の実行記録（`.goalie/runs/`） | 保持日数より古い（業務ごとに直近 20 件は残す） |
| 状態の変更履歴（`state-events.jsonl`） | 保持日数より前の分。いまの状態の再生に要る行は残す |

- 待ち・実行中・確認待ちの依頼、Teams へまだ書き出していない結果、Vault がまだ受け取っていない結果は、古くても消しません。
- `journal.jsonl`、出典・判断・提案の台帳、設定の控え、集約マークダウン、`outbox` に書き出した結果は消しません。`--apply` を付けずに実行すると、`journal.jsonl`・台帳・控えなどの大きさを表示します。
- 保持日数は `.goalie/config/goalie.json` に `{"retention": {"days": 30}}` のように書きます（14〜3650）。自動の片付けを止めるには `{"retention": {"enabled": false}}`、時刻を変えるには `schedule.retention` を書きます。`enabled` が無いときは自動では消しません。設定が不正なときは何も消さず、失敗として記録します。

## ハブの .goalie の置き場所を移す

ハブの `.goalie/` に平置きしていた Obsidian・取り込み・出来事一覧・起動まわりのファイルを、書き手で分けます。初期設定ウィザードの開始画面「ハブの .goalie の置き場所を移す・戻す」で、人が選んだときだけ移します（goalie が勝手に移すことはありません）。

| フォルダ | 書き手 | 中身 |
| --- | --- | --- |
| `config/` | 人とウィザード | `goalie.json`・`obsidian.json` |
| `ledger/` | goalie | 出来事一覧（`events.json`・`event-recurrence.json`・`event-triage.json`・`events/`）、ナレッジのまとめ `knowledge-digest.json`、ナレッジの再編 `knowledge-pages.json`、ナレッジの整理 `knowledge-curate.json`、`tool-directives.jsonl`、トリアージの学習台帳 `learning.jsonl`、`schedule.json`・`batch.json`、`today-pilot/` |
| `queue/` | 外から入り、処理したら消す | `vault-decisions/`・`event-inbox/` |

- ワークスペースの中核（`state.json`・`state-events.jsonl`・`works/`・`archive/`・`discovery/`・routines・`runs/`・`prompt.md`・`hook.jsonl`）とロックは動かしません。`.copilot-jobs/` も変えません。
- 移した後は `.goalie/layout.json` ができ、goalie は新しい場所だけを使います。無いハブは今の場所のままです。 マーカーが読めない・壊れている・未対応の版なら旧配置に戻さず終了コード 3 で止まります。自動で作り直さず、控えと実際の配置を確認してください。
- 移す前に Dagu の agent-cycle・agent-batch と Copilot の定期実行を止めます。ロックを握っている処理がある、移し先にも同じものがある、のどれかならウィザードは止めます。動かすものは `.goalie/backups/` に zip で控えます。
- 移行台帳（`.goalie/layout-migrating.json`）があるあいだ、goalie は終了コード 3 で止まり、どちらの場所にも書きません。途中で止まったら、もう一度ウィザードで「最後まで移す」か「元に戻す」を選びます。
- 移した後に旧の場所にファイルがあれば、`goalie run` が Dagu のログに出します（古い goalie が動いた跡のことがあります）。
- 実機の Windows・Dagu での移行は未検証です。

## 状態ストア（state-events.jsonl）

目標の状態の正本は `.goalie/state-events.jsonl` です。1 行に 1 件のイベントを追記し、
reducer が先頭から順に再生して現在の状態を組み立てます。`snapshot` は状態全体を置き換え、
`update` はトップレベルのキーを更新・削除します。

読み込み時はイベントから再構築した状態を優先します。従来の目標は、有効な状態イベントが
無ければ目標フォルダ直下の `state.json` を読み、最初の保存で初期スナップショットとして取り込みます。
既存の外部読み取り用に、保存のたびに `state.json` にも現在の状態を書き出します。

前回のスナップショットから 200 件の更新が溜まると、次の差分の代わりにスナップショットを追記します。
保持日数より前の行は、それより古い最後のスナップショットから後ろだけを残して片付けます（再生した状態は変わりません）。JSON として読めない行や JSON オブジェクト以外の行は破損行として数え、
読み飛ばします。未知の操作や形式が不正なイベントも再生時に無視します。

## 目標管理で気をつけること

- **フックが止めるのは、Copilot が使うツールだけです。** 許したコマンド（`tools.shell_allow`・`commands`）の中で何が
  起きるかまでは見ません。目標のフォルダに触られて困るものを置かず、ハブの issue へ書けるトークンをアプリから
  見える場所に置かないでください。
- 業務係が回すステートマシンの中では、承認したスキルのスクリプトが外のシステムに書き込みます。登録の承認では、
  外へ書くスキルの一覧をよく見てください。
- ツールの名前と引数の形は Copilot の版で変わることがあります。知らないツールは止めるので、何かが動かなくなったら
  `.goalie/hook.jsonl` を見て `tools.allow` に足してください。
- 自動実行は、PC が起きていてアプリが開いているときだけ動きます。
- 完了の条件を検査にできるなら `done_check` を書きます。書かなければ、終わったかどうかは人が決めます。
- `commands` に登録するのは、入力を受けても困らないコマンドだけにします。目標は `input` の中身を自由に書けます。
- 承認されたコマンドが動いている途中で止まった（PC が落ちたなど）ときは、やり直さずに「途中で止まった」と書きます。
  二重に動くと困るためです。結果は自分で確かめてください。

## 下層の runner を使う

`goalie.py job --help` で、Copilot・Luna・外のツールが打つ受け渡しのコマンド（`next`・`step`・`report`・`start`・`run`）を表示します。runner 単体では `python runner.py <コマンド>` と実行できます。
受け箱を人が見る・片付ける操作は `goalie system jobs`、振り先は `goalie system targets`、自動実行に貼るプロンプトは `goalie system prompt` です。

Dagu などの外のワークフローから、GitHub Copilot のデスクトップアプリに作業を頼み、結果を受け取る
ための小さな道具です。GitHub のリポジトリが無いローカルのフォルダでも使えます。Copilot の CLI と
VS Code は要りません。

アプリには外からセッションを始める口がありません。そこで、作業フォルダの中に受け箱を作り、
**アプリの自動実行（オートメーション）が受け箱を見に来る**形にします。

```text
Dagu のステップ
  └─ goalie.py job run … 依頼を受け箱に置き、結果が出るまで待つ
        ↓ 受け箱（作業フォルダ/.copilot-jobs）        ↑
Copilot のデスクトップアプリ（作業フォルダをプロジェクトとして開いておく）
  └─ 自動実行が決まった間隔でセッションを始める
      └─ 受け箱の依頼を取り出し、ハブを含む作業先の別セッションを起こす
            └─ 作業セッションが依頼を処理して結果を書き戻す
```

## runner の準備

前提は Python 3.9 以上（標準ライブラリだけで動きます）と、GitHub Copilot のデスクトップアプリです。

1. このフォルダを、たとえば `C:\tools\goalie\` に置きます。
2. アプリで、作業フォルダをプロジェクトとして開きます（ローカルのフォルダを開く）。
3. 自動実行に貼るプロンプトを出します。受け箱もこのとき作られます。

   ```powershell
   python C:\tools\goalie\goalie.py system prompt --dir C:\work\my-folder
   ```

4. アプリで新しい自動実行を作ります。プロジェクトは 2 のフォルダ、実行する場所はローカル、
   プロンプトは 3 で出たものをそのまま貼ります。ローカル Automation のカスタム CRON で、まず 15 分間隔（`*/15 * * * *`）を試します。分単位の指定が通るかは実機未確認です。
   指定が通らない場合は、手順 5 の確認後に下の「空振りを小さくする」の 1 時間間隔に切り替えます。
5. 自動実行を一度手で動かし、「なし」とだけ答えて終わることを確かめます。

アプリからコマンド（`python`）を実行できることが前提です。

ローカルの自動実行は、**PC が起きていてアプリが開いているときだけ**動きます。

## 依頼を出す

```powershell
python C:\tools\goalie\goalie.py job run --dir C:\work\my-folder --prompt "docs フォルダの誤字を直して"
```

依頼の本文は `--prompt`、`--prompt-file <ファイル>`、標準入力のどれかで渡します。ファイルと標準入力は UTF-8 で
書きます。アプリが処理を
終えると、報告が標準出力に出ます。

報告ファイルは UTF-8（PowerShell では `-Encoding UTF8`）で保存します。
既存の Windows の報告は BOM 付き UTF-16 と CP932 も読み、UTF-8 の BOM 付き・無しを優先します。
どの文字コードでも読めない場合は受領せずに止めるため、報告ファイルを UTF-8 で保存し直して同じ報告コマンドを実行してください。
すでに文字化けして保存された結果や手順記録は自動では書き換えません。

| 終了コード | 意味 | やり直し |
|---|---|---|
| 0 | できた | — |
| 1 | アプリが「できなかった」と報告した（理由が標準出力に出る） | 依頼を直してから |
| 2 | 使い方の誤り（フォルダが無い・依頼が空・本文のファイルが無い） | — |
| 3 | 時間内にアプリが拾わなかった。依頼は取り下げ済み | してよい |
| 4 | 取りかかったが時間内に終わらなかった。依頼は残っている | しない（二重になる） |

待つ時間は `--timeout <秒>`（既定 3600）です。**自動実行の間隔 + 作業にかかる時間**より長くします。
置くだけで待たないときは `--no-wait`、受け箱の様子は `system jobs show --dir <フォルダ>` で見られます。

Dagu から呼ぶ例は [`dags/goalie-job.example.yaml`](./dags/goalie-job.example.yaml) にあります。

### 判断工程の実行先を切り替える

`job next` は、ハブの `.copilot-jobs/targets.json` に `engine_switch` を設定すると、判断工程を Kiro CLI で実行できます。
設定を省略すると、すべて Copilot で実行します。対象の工程 ID は `route_ambiguous`、`statemachine_design`、
`proposal_evaluation`、`investigation` の 4 つです。その他の工程（候補作成 `candidate_generation`、出来事一覧の提案の下書き
`proposal_draft` など）は Copilot で実行します。

```json
{
  "engine_switch": {
    "force_copilot": false,
    "stage_engines": {"investigation": "kiro"},
    "kiro": {
      "daily_credit_limit": 100,
      "remaining_credit_threshold": 20,
      "max_credits_per_run": 10,
      "timeout_sec": 180
    }
  },
  "targets": {}
}
```

`force_copilot: true` で全工程を Copilot に固定できます。通常は宛先の `stage_engines`、ハブの
`engine_switch.stage_engines`、宛先の `engine` の順で最初の指定を使います。`--to auto` の振り分け前はハブ設定を使います。
`--stage` を省略した `--to auto` の振り分けは Copilot が行います。
Kiro 非対応の工程で Kiro が選択された場合は、設定不正として Copilot で実行します。
設定例と全工程 ID は [実行先の設計書](../../docs/plans/2026-12-09-engine-allocation-design.md) にあります。

```powershell
python goalie.py job run --dir C:/work/hub --stage investigation --stage-approved --prompt-file C:/work/summary.md --no-wait
```

Kiro への入力を確認した提出者が `--stage-approved` を指定します。本文には失敗ログの抜粋や候補の要約など、
その判断に必要な情報を記載します。`route_ambiguous` は `--to auto` と組み合わせ、Kiro には登録済み候補の名前と説明を渡します。
この工程が選んだ宛先には、既存の受け箱経由で Copilot が依頼を引き継ぎます。承認や入力を待つ依頼は
`system jobs show` で確認できます。保留を解消するときは、信頼された受け箱の管理者が保留中の依頼を更新します。

Kiro は一時フォルダに生成したツール権限なしのエージェントで headless 起動します。
`kiro.command` と `kiro.usage_command` は、必要に応じて実行ファイルと引数の配列で指定できます。
`command` は標準入力でプロンプトを受け取り、標準出力の最終行に `{"report":"判断結果"}` を返します。
振り分け時は `target` にも候補名を返します。`usage_command` の既定値は `command` に `/usage` を加えたものです。
`timeout_sec` はコマンド呼び出しごとの上限です。上書きするコマンドにも判断に必要な最小限の権限を設定してください。
`command`・`usage_command` は「実行してよい形」（上の policy.json の節）に従い、ウィザードで明示登録したものだけを
動かします（「設定コマンドの明示登録」。以前の版の初回の自動固定はしません）。登録が無い・登録と違うときは
確認待ち（理由 `kiro_command_changed`）として Copilot で実行します。起動先は空の一時フォルダなので相対パスの
スクリプト・実行ファイルは使えず、受け箱（`.copilot-jobs`。セッションが報告を書く場所）の中のファイルも実行しません。
形が合わなければ設定不正として Copilot で実行します。

クレジットは UTC 日付単位で `.copilot-jobs/kiro-credits.json` に記録します。実行前に最大見積もりを予約し、
実行後は残量差分で精算します。差分を確認できない場合は予約額を計上します。
中断した予約は `2 × timeout_sec + 60` 秒で期限切れになり、期限情報のない旧形式の予約は記録された UTC 日付の終了時に期限切れになります。
期限切れや失敗の試行は、キュー回復時に予算の範囲で再試行できます。前回分の計上額も日次予算に含みます。
予算不足、残量取得失敗、実行失敗などでは
同じ依頼を待ち行列に戻し、次回の取得で Copilot に渡します。工程付きの依頼が待ち時間を超えた場合は、
終了コード 4 を返して待ち行列に残します。工程と選択・実行先、切替理由、判明した使用量は
結果 Markdown と outbox の `report` に含まれます。

goalie の切替と台帳はモックで検証済みです。実 Copilot app / Kiro CLI / Dagu での通し動作、
実機の非対話 `/usage` 出力とクレジット計測は未検証です。

### 依頼単位の短命トークン

```powershell
python goalie.py job run --dir C:/work/my-folder --prompt "手順書を確認して" --scoped --no-wait
```

`--scoped` は `goalie.py job run` と `runner.py run` で使えます。通常の依頼、登録済みの振り先を
指定する依頼、`--to auto` のいずれにも指定できます。定型メニューや goalie の巡回からの自動提出は
従来どおりです。フラグを付けていない依頼や既存依頼はトークンなしで完了・振り分けできます。

通常の依頼と振り先を指定した依頼には `finish` 権限が付きます。自動振り分けでは、候補を選ぶ
セッションに `route` 権限だけを渡します。候補が決まったら、作業先のセッションへ渡すために、
同じ依頼 ID と有効期限で `finish` 専用の新しいトークンを発行します。自動振り分けで候補が
見つからなかった場合の失敗記録は、認証済みの `route --reject` が行います。

`next` が出す依頼文に `--token` 付きのコマンドが表示されます。指示に従い `finish`、
`route`、または引き渡し結果を記録する `dispatched`（失敗時は `--failed` 付き）を実行します。
scoped 依頼の `dispatched` は、引き渡しの成功・失敗どちらも `finish` 権限のトークンを検証します。平文は依頼文の
コマンドにだけ表示されるので、報告やファイルへの保存は避けてください。受け箱のメタには
ハッシュとローカルの受け渡し先を記録します。`export-results` の `scope` には依頼 ID、権限、
振り先、有効期限だけを出力します。

`submit()` の戻り値は従来と同じ依頼 ID です。提出と `next` が別プロセスでも動くよう、平文は
期限付きのローカル補助プロセスのメモリに置き、依頼文を作るときに Unix 系ではユーザー専用の
FIFO、Windows では名前付きパイプで取得します。受け箱と補助プロセスにアクセスするローカル
ユーザーは信頼されている前提です。PC の再起動などで補助プロセスが止まると依頼文への
トークンの再表示ができなくなります。

有効期限は提出時刻 + `run --stale <秒>`（Python では `submit(stale_sec=...)`）です。既定値は
`next --stale` と同じ 7200 秒です。`next --stale` は取りかかり中の依頼を出し直す間隔を
指定します。出し直しや振り分けで有効期限は延長されません。

## 定型メニュー

夜間の依頼文を `nightly_menu.py` で生成できます。別の場所に設置する場合は、`runner.py` と
同じフォルダに `job_token.py`、`nightly_menu.py`、`menu/` を置きます。

| メニュー | 目的 | 必須パラメータ |
|---|---|---|
| [docs-followup](./menu/docs-followup.md) | コード変更に合わせたドキュメント更新案 | `target_dir` |
| [test-maintenance](./menu/test-maintenance.md) | テストケースとコードの追加・更新案 | `lint_results`、`bindings` |
| [changelog-draft](./menu/changelog-draft.md) | CHANGELOG の [Unreleased] 追記案 | `period` |
| [drift-scan](./menu/drift-scan.md) | 検査で見つかった乖離の一覧と優先度 | `doc_drift_results` |

```powershell
python nightly_menu.py list
python nightly_menu.py generate --menu docs-followup --param target_dir=src --param "revision_range=HEAD~3..HEAD" --out docs-request.md
python nightly_menu.py submit --menu docs-followup --param target_dir=src --dir C:/work/my-folder --name docs-followup
```

`--param k=v` は複数回指定できます。任意パラメータと既定値は各テンプレートの入力欄を参照してください。
相対パスで指定する作業対象・入力・成果物はアプリの作業フォルダを基準にします。
`generate` は `--out` を省略すると標準出力に依頼文を出します。ファイルに保存した場合は
`goalie.py job run --prompt-file docs-request.md --dir C:/work/my-folder` で依頼して結果を待てます。
`submit` は依頼を置いて ID を出し、すぐに終了します。別の受け箱を使う場合は `--box` を指定できます。

毎晩 02:00 に順番に実行する [Dagu の例](./dags/nightly-menu.example.yaml) と、
朝に結果を確認する [検収手順書](./menu/ACCEPTANCE.md) を同梱しています。

## 空振りを小さくする

ローカル Automation のカスタム CRON は、まず 15 分間隔（`*/15 * * * *`）を試し、空振りの回数と
依頼を置いてから拾われるまでの時間を見て調整します。短い間隔では `system prompt` に `--stay` を付けません。
ウィザードも既定では待ちません（「自動実行／Copilotの待ち時間」で変えられます）。

空振り 1 回のトークン消費は、セッション開始時の指示ファイルと拡張一覧の読み込み、コマンド 1 回、
短い応答が中心です。実際の消費量は実機未確認です。

- `system prompt` の短いプロンプトをそのまま使います。起動直後に `job next` を 1 回実行し、「なし」なら
  その一言で終了します。作業手順は依頼があるときだけコマンドの出力で渡ります。
- 依頼があれば、取り出せる依頼がなくなるまで同じ起動で処理します。異なる宛先フォルダは並列、
  同じ宛先は順番に処理します。
- 受け箱用のプロジェクトでは、使わない拡張・スキル・MCP サーバーを切り、長い指示ファイルを置きません。
- 自動実行ごとにモデルを選べるなら、料金の安い軽量モデルに固定します。作業先のモデルは Copilot アプリ側の設定に従います。

分単位の CRON 指定が通るかは実機未確認です。通らない場合は、1 時間間隔に設定し、
次の出力でプロンプトを置き換えてセッションに居座らせます。

```powershell
python C:\tools\goalie\goalie.py system prompt --dir C:\work\my-folder --stay 50
```

`--stay 50` では起動から 50 分まで、コマンドが次の依頼や宛先の空きを待ちます。待機中はモデルは動きません。
アプリが長く止まるコマンドを打ち切るときは、`--chunk 600` のように待ちを区切ります
（区切るたびに短い 1 往復が増えます）。

`python` が別の名前なら `--python py` のように渡します。

## 作業先のセッションに振る

自動実行は受付・振り分け専用です。依頼に振り先（`--to`）を付けるとそのフォルダで別のセッションを起こし、
`--to` を省いた依頼（候補作成・出来事一覧・Today の依頼など）はハブ自身で別のセッションを起こします。
ハブの既定の振り先は登録不要です。どちらも依頼を渡し、**終わりを待たずに**次の依頼へ進みます。
作業セッションが最後に `job report` で受け箱へ結果を返します。機械処理向けの報告形式は変わりません。
決まった時刻に振る Dagu の例は [goalie-dispatch.example.yaml](dags/goalie-dispatch.example.yaml) です。

ハブとその他の作業先のセッションには、`persona-use`、`ltm-use`、`wiki-use` を使い分ける指示が付きます。
作業前に関連情報を検索し、作業後は再利用できる学びを重複確認してから 1 件につき 1 つのスキルに記録します。
検索・記録の要点は `job report` で報告します（機械処理向けの報告では指定形式に従います）。

[外部スキル・ツールのインストーラー](../skill-installer/README.md)で入れたものがあれば、その一覧と使う場面も指示に付きます。
エージェントは場面に合えば指示を待たずに使い、使ったものを報告に含めます。並べるのは、このマシンに入っているものだけです。

| 場面 | 使うもの |
|---|---|
| 構成図・フロー図 | `drawio` |
| Web 画面の確認・操作・スクリーンショット | `playwright-cli` |
| Web ページの本文の取り込み | `defuddle` |
| 初めてのコードや資料の全体像 | `graphify` |
| Obsidian のノート・一覧・キャンバス・vault の操作 | `obsidian-markdown`、`obsidian-bases`、`json-canvas`、`obsidian-cli`、`obsidian-headless`、`knap` |
| 報告・質問・文書を出す前の日本語の推敲 | `yomiyasu` |
| 作業メモを短く書く（利用者向けの文には使わない） | `caveman` |
| 出力の長いコマンド | `rtk` |
| コードの変更を最小限にする | `ponytail` |

- スキルは作法フックの `profile.json` の `agent_home`（無ければ `~/.copilot`）の `skills` に `SKILL.md` があれば入っているとみなします。
  `rtk` は PATH、`ponytail` は `installed-plugins` か `steering` で確かめます。
- 外へ書く操作（送信・投稿・公開・push など）は、依頼とこの手順の決まりに従い、決まりが無ければしません。
- 1 手ずつ渡す振り先では、2 手目（実行）に同じ一覧を渡します。何も入っていなければ、指示は今までと同じです。

```text
Dagu などのステップ
  └─ goalie.py job run --to C:\work\sandbox --no-wait …   依頼を置いてすぐ終わる
        ↓ 受け箱（作業フォルダ/.copilot-jobs）
Copilot アプリの自動実行（作業フォルダのプロジェクト）
  └─ 振り先のフォルダでセッションを起こして依頼を渡し、出力にある report を呼んで次へ（待たない）
        ↓
sandbox フォルダのセッション
  └─ 作業 → 結果をファイルに書く → 出力にある report を呼ぶ（この振り先が空く）
```

**振り先はいくつでも登録でき、自動実行は受け箱のあるフォルダ（ハブ）に 1 つあれば足ります。** 振り先ごとに
自動実行を作る必要はありません。

**ハブを含め、同じ振り先へは同時に 1 つだけ振ります。** 振り先のセッションが終わりを報告するまで、同じ振り先の次の依頼は
受け箱で待ち、置いた順に振られます。振り先が違えば並べて振れます。

1. 振り先を名前を付けて登録します（登録していないフォルダには振りません）。振り先が複数あれば、1 つずつ足します。
   登録は受け箱の `targets.json` に書かれます。

   ```powershell
   python C:\tools\goalie\goalie.py system targets add --dir C:\work\my-folder --to C:\work\sandbox --name sandbox --description "アプリのコード"
   python C:\tools\goalie\goalie.py system targets add --dir C:\work\my-folder --to C:\work\docs --name docs --description "手順書"
   ```

2. 依頼に、結果をどこに書くかを書いて置きます。`--to` には振り先の名前か、登録したフォルダを書きます。

   ```powershell
   python C:\tools\goalie\goalie.py job run --dir C:\work\my-folder --to sandbox --no-wait --prompt "README の誤字を直して MR を出してください"
   ```

自動実行に貼るプロンプトは、`system prompt` が出すものです。設定済みの自動実行も作り直したプロンプトで置き換えてください。
`--to auto` の候補は従来どおり明示した候補だけです。自動振り分けでハブも候補にする場合は、ハブを名前付きで登録して候補へ追加します。

| コマンド | 呼ぶもの | すること |
|---|---|---|
| `system targets add --to <フォルダ> --name <名前>` / `remove --name <名前>` / `list` | 人 | 振り先を足す・外す・並べる（受け箱の `targets.json`。`goalie system targets` の操作） |
| `report --ticket <目印>` | 自動実行・振られたセッション | 報告する。目印が種類（振った・振り先を選んだ・終わった）を決める。コマンドは `next` の出力にあるものをそのまま使う |
| `start --id <ID>` | ハブ作業セッション | 作業開始の確認・同一フォルダの別セッションを識別 |
| `step --id <ID> --at <手>` | 振られたセッション | 1 手ずつ渡す振り先で、終えた手（1 手目の検索）を記録して次の手を出す。違う手の番号なら今の手を出し直す |
| `step --id <ID> --part <番号>` | 振られたセッション | 長い依頼文の続きを読む（どの渡し方の依頼でも使える。状態は変えない） |
| `dispatched`・`route`・`finish`・`done` | （旧） | 以前の報告のコマンド。今の出力では使わず、ヘルプにも出さない。以前の形で渡した依頼を終えられるよう、動くまま残している |

### 報告の目印（job report）

`next` は依頼を渡すたびに報告の目印（`t` と 16 桁の英数字）を作り、報告するコマンドとモデルが書くファイルを埋めた形で出します。
モデルは報告の種類を選ばず、ファイルを書いて、出力にあるコマンドをそのまま実行します
（[設計](../../docs/plans/2026-12-23-goalie-luna-job-design.md)）。

| 目印の種類 | 書くファイル（`.copilot-jobs/tmp/<依頼>.<目印>.md`） | すること |
|---|---|---|
| 振った | セッションを起動して渡せたら 1 行目 `OK`。渡せなかったときは 1 行目 `FAILED`、2 行目に理由。何も書かずに報告すると受け付けない | 依頼を `dispatched/` に移す（失敗なら失敗の結果を書く）。次の依頼を出す |
| 振り先を選んだ | 1 行目に候補の名前（振らないときは `なし`）、2 行目に理由 | 振り先を決めて待ち行列に戻し、次の依頼を出す |
| 終わった | 1 行目 `OK` か `FAILED`、2 行目から報告、成果物は 1 件 1 行 `成果物: <絶対パス>` | 結果を書き、振り先を空ける |
| 作業（1 手ずつの 2 手目） | 終わったと同じ形 | 検査を回す。通れば 3 手目を出し、落ちたら新しい目印で 2 手目を出し直す |
| 記録（1 手ずつの 3 手目） | 1 行目 `なし`・`手順`・`利用者`。なし以外は 2 行目に題、3 行目に要約、4 行目から本文 | 学びを保存し、続けて完了を記録する |

ハブの作業セッションがすでに開始を記録している場合、遅れて届いた振り分け側の起動失敗報告では依頼を終えません。開始済みであることを示し、`OK` の報告を求めます。

- 同じ目印で同じ内容の報告が 2 回来たら、前の受領を返すだけで状態は変えません。出力は「受領済み（再送・状態変更なし）」と「次の操作」の 2 行で、次の依頼は取りません（次の操作が無ければ「なし」）。違う内容なら受け付けません。
- 同じ依頼に新しい目印を出したら（出し直し・再試行）、古い目印の報告は受け付けません。依頼の中身や試行の番号が変わったときも同じです。
- 状態を変える前に「処理中」と内容を記録し、依頼の印にも「この目印で処理した」を書きます。状態を変えた直後に止まっても、同じ目印で送り直せば、その印を確かめてから状態を変え直さずに受領だけを書きます（状態が変わっていても印が無ければ、この報告の処理とはみなしません）。
- 書式が違うときは直す点を返します。直しは 2 回までで、3 回目は失敗として記録します（振り先を選ぶ報告は、書き直すまで受け付けません）。
- 目印と受領は受け箱の `tickets/` に置きます。受領の後、書いたファイルは消します。
- 渡す依頼文は 1 回 6,000 字ほどを目安にします。長い依頼は行の切れ目で分け、1 つ目に「依頼文 1/3」と続きを読む
  `step --id <ID> --part 2` を添えます。中身は落としません。

- 起動指示を返した後に起動記録が途絶えても、同じ依頼を自動で起動し直しません。振ったまま 6 時間
  終わりの報告が来ない依頼も二重に振りません。時間は `next --dispatch-stale <秒>` で変えられます。
  Today の結果が不明な依頼は失敗の報告による再試行とは区別します。
- ハブ作業先と自動実行はフォルダが同一です。ハブ作業先は作業前に `job start` を呼び、
  成功したコマンドを Copilot のフックがセッション ID に明示的に紐付けます。使用証拠が必須の指示ツール
  （required）はさらに `job start --confirm` を通らないと作業を始めません。
  機械処理向け報告や承認済み結果は変更せず、作法の台帳は別に保持します。
  同一フォルダでの実際のセッション識別は Copilot アプリで未確認です。
  担当仕事がないハブ作業先では、紐付け済みセッションに対して導入済みナレッジスキルの
  読み取り専用コマンド（persona の `--read-only`、ltm のローカル検索、wiki の `--no-graph` 検索）だけを許します。
  更新・記録や任意コマンドは追加しません。
- `run --to` に待つ形（`--no-wait` なし）を使うと、`finish` が来るまで待ちます。振る目的からすると、ふつうは待ちません。
- 振り先のフォルダも、アプリで一度プロジェクトとして開いておきます。

### 1 手ずつ渡す（既定）

小さいモデルは、最初にまとめて渡した手順の後半（ナレッジの検索や記録）を飛ばしがちです。登録した振り先には、
手順をまとめて渡さず、goalie が 1 手ずつ渡します（既定）。決まったコマンドは goalie が実行し、
セッションには判断と作文だけが残ります。検査のコマンドは `targets.json` の `steps` に書きます。

```json
{"targets": {"app": {"dir": "C:/work/app",
  "steps": {"check": ["python", "C:/tools/checks/app_check.py"], "check_timeout_min": 10}},
  "old": {"dir": "C:/work/old", "steps": false}}}
```

| 手 | セッションがすること | goalie がすること |
|---|---|---|
| 1 検索 | 検索語を選び、`step --at 1 --words` を実行する | `persona-use`・`ltm-use`・`wiki-use` で検索し、結果を参考として渡す |
| 2 実行 | 作業し、結果を目印のファイルに書いて `report` を実行する | `check` のコマンドを振り先のフォルダで実行する |
| 3 記録 | 学びを書くか「なし」と書いて `report` を実行する | 「手順」は `ltm-use`、「利用者」は `persona-use` に保存し、続けて報告を組み立てて完了を記録する |

- 出力の 1 行目は `[手/3] やること`、最後の行は次に打つコマンド（`step` か `report`）です。同じコマンドを 2 回
  呼んでも手は進みません。2・3 手目の報告は、上の「報告の目印」と同じく、送り直し・古い目印・途中で止まったときの
  再開・書式の直し（2 回まで）を goalie が受け持ちます。処理した証拠の無い再開は、新しい報告と同じく、いまの試行・依頼の
  中身と照らし直します。
- 記録の報告で学びを保存したら、その報告の内容を固定します。完了の記録に失敗したときは、同じ内容の報告（答えのファイルが
  無ければ固定した内容）で完了だけをやり直し、違う内容は受け付けません。別の経路（`finish` など）で先に終わった依頼への
  遅れた報告は、学びを保存せず手の状態も変えずに、受領にその実際の結果を書きます（スコープ付きの依頼はトークンも確かめます）。
- 1 手ずつの記録（`steps/`）が読めない、固定した控えが欠けている・合わないときは、受領・学び・手の状態を変えずに
  終了コード 1 で止まります。セッションには直させず、受け箱の `attention/<依頼>.json` に記録し、Obsidian を使っていれば
  出来事一覧に「確認が必要です」の通知を出します。同じ依頼・同じ理由の知らせは 1 回だけです（通知の予約が一時的に失敗したら、
  次に止まったとき、または次の `next` のついでに、同じ通知 ID で予約し直します）。スコープ付きの依頼は、トークンを確かめてから記録を調べます。
- 手の報告と、取消・終了の記録（`finish` など）は、依頼ごとの同じ排他の中で書きます。もう一方が処理中なら最大 60 秒待ち、
  取れた後に依頼の状態を読み直します（先に終わっていれば何も変えません）。待ちきれなければ「処理中」と出して止まり、
  送り直しに任せます。競合しただけでは確認待ちにしません。振ったまま止まった依頼を失敗にする処理も、同じ排他の中で
  状態を読み直してから結果を書きます（記録が壊れた依頼も同じ）。
- Wiki を Obsidian に置いているときは、Obsidian の検索（公式 CLI）を使います。Obsidian の設定で CLI を有効にし、起動しておいてください。
  CLI は環境変数 `OBSIDIAN_CLI`・`PATH`・既定のインストール先の順に探します（作業先・ハブの中にあるものは使いません）。
  使えなかったときはファイルの文字列一致で探し、報告の検索欄に「検索完了（Obsidian は使えず文字列一致）」と出します。
- 検索で渡した記憶には ID が付き、実際に役に立ったものだけを報告の「役に立った参考: <ID>」に書かせます。書かれた記憶だけを
  参照済みにするので、使われている記憶が「未参照」として整理の対象になりにくくなります（ltm-use 5.9.0 以降。それより前の版と、
  ハブ自身の作業では記録しません）。
- 完了の記録（以前の 4 手目）を通らない `finish --status ok` は断ります。途中でやめるときは `--status failed` を使えます。
- `check` は引数の配列で書き、シェルを通さずに実行します。落ちたら出力の末尾を渡してやり直させ、3 回落ちたら
  失敗で終えます。書かなければ、結果の「作業の記録」に「検査: なし」と残ります。
  検査はウィザードで明示登録した版だけを動かします。登録が無い・登録と違う・振り先のフォルダ（セッションが書ける
  場所）のファイルを実行する形（`["python", "-m", "unittest"]`・`["npm", "test"]`・`["python", "check.py"]` など。
  上の「実行してよい形」）は実行せず、やり直させずに「検査: 不合格（実行せず…）」で終えます。
  **移行の注意**: この版から検査は登録するまで動かず、この版より前に振り分けた依頼の検査も動きません。以前の例の
  `["python", "-m", "unittest"]` は登録もできません。検査のスクリプトを依存一式ごと振り先の外の専用のフォルダに
  置いて絶対パスで書き、ウィザードで登録してください（振り先の中のスクリプトで検査したいときは、承認のときに
  スクリプトのフォルダをハブに固定するステートマシンの検査を使います）。
- `"steps": false` の振り先は、従来の 1 通で渡す形です。提案だけを許す依頼、指示ツールのある依頼、goalie の目標
  フォルダへの依頼、登録の無いフォルダにも使いません。
- ステートマシンを指名した依頼（`--machine`）は、マシンを正本にして 1 ステートずつ渡します（statemachine-use 2.4.0
  以降の `next_state.py --states`・`--state-action` を使う）。goalie が開始ステート・アクション文・遷移を出し、Luna は
  `[n] ステート名` の手で、そのステートの出力（と、機械で決まらない分岐では最後の行に `結果: <番号> 根拠: <1 文>`）を
  書いて `report` します。
  - `"steps": false` の振り先と登録の無いフォルダでは、マシンの依頼も従来の 1 通で渡します。
  - 定義は登録の起点（作業フォルダの `.statemachine`・`auto_routing.statemachines`）から `workflow.yaml` まで、
    どの要素もリンク（symlink・junction）でない実体のときだけ使います。
  - 開始時にマシンの名前・定義のパス・定義一式（`workflow.yaml` と参照ファイル）のハッシュ・実行 ID を固定し、
    その一式だけを受け箱の `steps/<依頼 ID>.machine/` に写して、以後は写しを読みます。手を渡す前・判定の前・報告を受ける前のたびに、写しと
    元の定義が固定したハッシュのままか確かめ、変わっていたら確認待ちにします。
  - 定義が読み込むファイル（`action_file`・`condition_file`・`file:`・`actions/`・`conditions/` の自動探索）は、定義
    フォルダの中のリンクでない実体だけを受けます（`next_state.py --strict-refs` が読む前に確かめる）。外を指す・
    リンクを通る参照があれば確認待ちにします。
  - 指名したマシンの定義が（作業フォルダの `.statemachine`・`auto_routing.statemachines`・受け箱の索引のどこにも）
    見つからないとき、statemachine-use が入っていない・古いときは、通常の依頼に戻さず確認待ちにします。
  - `condition_rule` で決まる分岐は先に決めます。決まらない分岐は、判定 AI（agent-herd の judge）があれば、Luna の
    結論を見せずに出力から独立に判定させ、一致で遷移します。割れたら根拠を足す手を 1 回だけ出し、なお割れたら両者の
    判断と根拠を残して確認待ちにします。判定 AI の確度不足、一致する遷移が無いとき、Luna が「分からない」と答えた
    ときも確認待ちです。判定 AI が無ければ Luna の答えで遷移します。判定だけのステートは判定 AI だけで決めます。
  - ステートに `judge_required: true` と書くと、判定 AI が無いときはそのステートを Luna に渡さず確認待ちにします。
    判定だけのステートで判定 AI が無いとき、Luna が 1 語で答えるのは `judge_required: false` と明示したときだけです
    （未指定なら確認待ちにして、どちらかを書いてもらいます）。
  - 必須の入力（`inputs:`）は、最初に `[入力]` の手で依頼文から書き出させ、欠けていれば推測せず確認待ちにします。
    手の上限（30 か、マシンの `max_steps` の小さい方）を超えたときも確認待ちです。
  - 入力の値が決まっているときは、`job run --inputs-file <JSON>` で渡せます（`{"head": "…", "iid": 42}` の形）。
    `[入力]` の手を飛ばし、値をそのまま使います。宣言に無い名前、必須の不足、選択肢に無い値は提出時に断ります
    （終了コード 2）。提出後に定義が変わって合わなくなったら確認待ちにします。`--machine` と、1 手ずつ渡す登録済みの
    振り先（`--to`）が要ります。値は依頼の本文にも残るので、秘密の値は入れないでください。
  - ステートに `output_key` を書くと、その出力の全文（6,000 字まで）を、以後のアクション文の `{{名前}}` と遷移・判定の
    条件で使えます。`{{last_output}}` は直前の出力の 1 行目だけです。長い結果は、出力にファイルの場所を書いて渡します。
  - 同じ報告の送り直しでは遷移しません（報告の目印ごとに 1 回）。次のステートへの入場（選択肢の生成・判定だけの
    ステートの判定）が済むまで受領を確定しないので、途中で止まっても同じ報告の送り直しで同じステートの入場から再開します。終端に着いたら、通ったステートの列を結果に残します。
  - 検査（`check`）を宣言したステートは、Luna の報告のあと goalie が検査を実行します。実行してよいのは、人が
    ウィザードの「検査・設定コマンドを承認・登録する」で承認した版だけです（実効の権限は、承認した範囲と最新の policy の
    重なり）。下の「ステートマシンの検査の承認と policy」を参照してください。検査に落ちたら、出力の末尾を付けて
    同じステートをやり直させます（`check_retries` まで）。尽きたら `check_on_exhausted` に従います（`escalate` は
    確認待ち、`error` は失敗で終える、`continue` は「未合格のまま続行」と記録して進む）。承認が無い・変わった、
    policy の deny に当たる、起動できない・時間切れ（検査未実施）は確認待ちで、通過にはしません。
  - 遷移は検査の結果で決めます（`check_ok`・`check_status`・`check_output` を `condition_rule` で使えます）。検査の
    結果で決まる分岐は Luna に聞きません。
  - 1 つの報告で検査を動かすのは 1 回だけです。動かす前に記録し、結果と扱いはその報告の目印に固定します。結果を
    保存する前に止まったときは成否不明として確認待ちにし、もう一度は動かしません。

#### ステートマシンの検査の承認と policy

検査で実行してよいコマンドの上限は、受け箱の `check-policy.json` に書きます（無ければ規則なしで、検査のあるマシンは
確認待ちになります）。

```json
{
  "schema": 1,
  "rules": [
    {"id": "app-check", "argv": ["python", "checks/app_check.py", "report.md"], "target": "app",
     "timeout_sec": 300, "read_only": true, "path_args": [1, 2], "description": "app の検査"}
  ],
  "deny": [["git", "push"]]
}
```

- 規則は、マシンの検査の argv（実行ファイルの名前と引数）と振り先の名前が完全に一致したときだけ当たります。
  `read_only: true`（読み取り専用の明示）の無い規則と、`python` などの汎用の実行器を名前だけで許す規則は使いません。
- 作業先はデータだけとして扱います。`python`・`node` などの汎用の実行器は、argv の 2 番目をスクリプト（`path_args` に
  `1`）にし、スクリプトは作業先の直下でなく専用のフォルダ（例 `checks/`。2,000 件・50 MB まで、リンク不可）に
  置きます。承認のときにそのフォルダ一式を受け箱の `check-bundles/` に写して固定し、検査はその写しから動かします
  （作業先の helper などは読みません）。作業先の同じフォルダが承認時と変われば止まり、承認し直します。
  スクリプトの前のオプション（`-m`・`-c` など）と、作業先のコードを動かす実行器（`make`・`npm`・`pytest`・
  `cargo` など）は、依存一式を固定できないので使えません。実行器自身が入れたライブラリ（site-packages など）は
  ハブの環境として信頼します。
- 実行器は名前の綴りでなく系統で見分けます。`python3.12`・`pythonw`・`py` は `python`、`node20` は `node`、`pip3` は
  `pip` と同じに扱います。さらに、書いた名前と、PATH で探してリンクを辿った先の実体の両方を見て、どちらかが作業先の
  コードを動かす実行器なら使えず、どちらかが汎用の実行器なら汎用の実行器として扱います（`python` への別名も汎用です）。
- そのどちらでもない実行ファイルは、検査専用の実行ファイルだと規則に `"executor": "dedicated"` で宣言したときだけ
  使えます（書ける値はこれだけです）。宣言の無い規則と、汎用の実行器への宣言は使いません。検査専用の実行ファイルでも、
  argv の 2 番目（`path_args` に `1`）がコードのファイル（`.py`・`.js`・`.sh`・`.ps1` など）なら、汎用の実行器と同じく
  専用のフォルダに置いてハブに固定します。データのファイル（`report.md` など）を渡すだけなら固定しません。
- 実行器・検査専用の実行ファイルは、実体の中身も確かめます。検査に使えるのは、実体がその OS で直接起動できる
  バイナリ（Windows は PE、macOS・Linux は ELF・Mach-O）と確かめられたものだけです。実体がスクリプト（`.sh`・`.bat`・`.cmd`・`.ps1`・`.py` などの拡張子、`#!` で始まる、
  テキスト）の検査専用の実行ファイルは、同じフォルダの helper などを固定できないので使えません。`sh`・`python` などの
  汎用の実行器と、作業先の専用のフォルダのスクリプトの形にしてください。`python` などの汎用の実行器でも、実体が
  スクリプト（pyenv などのシム）なら使えません（起動先の版の指定などを読むため、依存を確定できません）。中身が
  バイナリかスクリプトか決められないものも使えません。

  ```json
  {"id": "app-lint", "argv": ["app-lint", "report.md"], "target": "app", "timeout_sec": 120,
   "read_only": true, "path_args": [1], "executor": "dedicated"}
  ```
- パスの引数は、規則の `path_args`（argv の位置。上の例なら `"path_args": [1, 2]`）に書いたものだけ受け、作業フォルダの
  中のリンクを通らない相対パスに限ります。書いていない引数がパスに見えたら（`--input=/x` の値も含む）承認できません。
- 検査の timeout は規則の `timeout_sec` 以下にします。シェルは通さず、環境変数は最小にし、標準入力は渡しません。
- 読み取り専用は宣言だけにせず、検査は作業フォルダの写し（一時フォルダ。リンクは写さない）で動かし、HOME・TEMP
  なども一時フォルダに向けます。作業フォルダの中身は変わりません。写せない（2 万件・500 MB を超える、読めない）
  ときは検査未実施で確認待ちです。中のフォルダやファイルが 1 つでも読めなければ、黙って飛ばさずに写せないと
  扱います（ハブに固定するフォルダも、読めないものがあれば承認できず、固定した写しが読めなければ動かしません）。写しは OS の読み取り専用の隔離ではありません。作業フォルダの外への絶対パスでの
  書き込みやネットワークは止められないので、それをする検査は承認しないでください。
- 承認は受け箱の `check-approvals.json` に記録されます（ウィザードの承認と、下の例外登録）。承認には、定義と参照ファイルの版、
  実行ファイルの実体とハッシュ、作業フォルダの中のスクリプトのハッシュ、argv、作業先、timeout、当たった規則の
  ハッシュを固定します。
- 規則のハッシュは実効的な実行条件（規則 ID・argv・振り先・timeout・読み取り専用・path_args・executor の宣言・
  規則の順番・goalie の共通の制約の版）です。説明文と JSON のキーの順番だけの変更では承認はそのままで、それ以外を
  変えたら承認し直します。
- deny は承認とは別に、検査を実行する直前に毎回確かめます。deny の先頭（実行ファイル）は、名前・系統・実体のどれかが
  同じなら当たります（`["python", …]` は `python3.12` や `python` への別名にも当たり、`["python3.12", …]` は `python`
  にも当たります）。残りの引数は完全一致です。作業フォルダと固定したフォルダを写したあと、承認台帳の
  書き込みと同じ排他の中で、最新の承認・policy・deny・実行ファイル・固定したフォルダをもう一度照合してから起動し、
  違えば検査未実施にします。実行の記録（結果の「作業の記録」）には、policy の版・規則のハッシュ・承認 ID が残ります。

#### 不変条件と、止まった実行の通知・例外登録

長期方針（不変条件）: **goalie は LLM が書き込める場所のファイルを実行しません。** 制限の対象は
goalie が実行時に LLM の書けるファイルを実行する経路だけであり、コーディング作業自体（コードを
書くこと）は制限しません。既定は厳格で、例外は対象を名指しした明示登録だけです。全体を緩める
スイッチ（全部許可）は作りません。

- 検査がブロックされたら、受け箱の `execution-exceptions.json` に記録します（何を・いつ・なぜ・
  出典。同じ対象・同じ理由・同じ版は1件にまとめて回数表示）。都度通知はしません。「今日」には
  件数だけ1行出し、頼んだ作業が止まって進まない場合はその行を「要確認」と目立たせます。非共有が
  絡むものは、共有側（「今日」・共有ノート）に題名・ID・ファイル名を出さず件数だけにします。
- 詳細は Wiki の `private/実行の確認待ち.md`（非共有の専用ノート）に平易な日本語で集約します。
  ノートのチェックは**申請**です。Vault は LLM も書けるので、チェックだけでは例外になりません。
  チェックは依頼を再開・再送したときか、ウィザードの「検査・設定コマンドを承認・登録する」を開いたときに
  取り込まれます。却下と取り消しはチェックだけで済みます。繰り返し止まるもの（3回以上）は申請を
  おすすめ表示しますが、自動登録はしません。却下したものは版が変わるまで再表示しません。
- 申請の確定は、ウィザードの「検査・設定コマンドを承認・登録する」を**端末で**開いたときだけです。
  対象・区分・コード一式の指紋・許可規則・期限・理由を同じ画面に一度だけ出すので、ノートに出ていた
  指紋と同じか確かめて `y` で確定します（`r` で却下、それ以外は保留）。確定されるのは画面に出した
  内容そのものです。表示の後に申請の期限・理由・対象・区分・指紋が少しでも書き換えられていたら、何も
  登録せずに今の内容で表示し直すので、もう一度確かめて選び直してください。表示の後に検査のコード一式・
  規則・policy が変わっていたら登録せず、申請を取り下げて確認し直してもらいます。確定と、却下・取り下げ・
  取り消しが同時に起きても、成り立つのはどちらか一方だけです（後の方は「もう済んでいます」と出て
  何もしません）。`doctor`・端末でない起動・依頼の処理の中では確定しません。
- ノートのチェックは1回だけ使えます。申請・却下で使い終わり、止まり直したら新しいチェック欄に
  なります。申請中の「却下する」はその申請ごとの欄で、申請が確定・却下・取り下げで消えると使えません。
  保存しておいた古いノートを戻しても、取り消しや却下の後に同じ操作は通りません。
- 例外は1件ずつ名指し（マシン・振り先）、理由付き、期限付き（7日・30日・90日、既定30日）です。
  期限切れは確認待ちに戻ります。例外は新しい許可経路ではなく、同じ承認台帳
  （`check-approvals.json`）へ期限・理由・共有/非共有の区分・版・コード一式の指紋を付けて入り、
  実行は承認 ∩ 最新の policy ∩ deny の再評価を通ります。policy に当たる規則が無い・deny に当たる・
  作業先のコードを動かす実行器・`dedicated` 宣言の無い不明な実行器・実体がスクリプトか不明の実行ファイルは、
  例外登録でも実行できるようになりません。登録時と実行直前に区分と版を再照合し、不一致なら実行しません。区分が不明なものは
  非共有として扱い、例外登録で共有範囲を自動で広げません。例外で実行した記録は台帳に残ります。
- 登録中かどうかは承認台帳で決まります。取り消しは、まず承認台帳の例外に取り消しの印を付けてから
  承認台帳から消すので、途中で止まっても実行はしません（受け箱の `execution-exceptions.json` が消えたり
  書き換えられたりしても同じです）。一覧に「取り消し中」と出たら、もう一度取り消すと続きから終わります。
  ノートの「取り消す」は登録ごとに1回だけ使え、登録し直した例外を古いノートで止めることはできません。
- 例外には `execution-exceptions.json` に控えが要ります。控えを書けなかった登録は承認台帳から戻して
  失敗にし、控えが読めない・無い例外は実行しません（一覧に「確かめられません」と出ます。取り消すか
  登録し直してください）。
- 「今日」の件数は、実行の直前の照合を通ったときか却下したときだけ減ります。例外を登録した後に
  deny など別の理由で止まったものは、また表示します。
- 専用ノートは、読むときも書くときも同じ確かめ方をします。Vault から先の Wiki・`private/`・ノートに
  リンク（Windows の junction を含む）がある、実体が別の場所にある、ハードリンクで別の場所と同じ
  ファイルになっている、`private/` が Git で除外されていない、のどれかなら読まず書きません。
  確かめた後に差し替えられた場合に備え、開いたファイルが確かめた場所の通常のファイルかをもう一度見て、
  違えば読まず書きません。これを確かめられない環境では、専用ノートを読み書きしません。
- **前提**: 同じ OS ユーザーで動く LLM と人を、端末の対話だけでは見分けられません。例外登録は、
  受け箱の `check-approvals.json` と `check-policy.json` を LLM が書けないようにしてある（運用と
  ファイルの権限で守る）環境でだけ使います。守れる環境で、人が `check-policy.json` に
  `"exceptions_enabled": true` を書いたときだけ確定と例外での実行ができます。書いていなければ、申請
  は受け付けて残しますが、確定も例外での実行もしません。ノート・ウィザード・`doctor` にもそう出ます。
  残した申請は、この間もノートの「却下する」かウィザードの `r` で却下できます。前に登録した例外も、この間は一覧で「無効」と出て実行しません（取り消しはできます）。
  これは例外登録の仕組みを使えるようにするだけで、全部許可のスイッチではありません。
- `doctor` は確認待ち件数・確定待ちの申請件数・登録中の例外一覧（期限・理由）を表示するだけです。
  確定と取り消しはウィザードの「検査・設定コマンドを承認・登録する」で行います。通常の設定
  （ウィザード再実行）で例外登録を消したり勝手に増やしたりはしません。

#### 設定コマンドの明示登録

`policy.json` の `done_check`・`commands` の `run`、受け箱の `targets.json` の `steps.check`・`hub_steps.check`・
`engine_switch.kiro` の `command`・`usage_command`（まとめて「設定コマンド」）は、人がウィザードの
「検査・設定コマンドを承認・登録する」で明示登録した内容だけを動かします。

- **移行の注意**: この版から、設定コマンドは登録するまで動きません（完了の検査は完了を認めず、コマンドは承認を
  出さず、1 手ずつの検査は不合格、Kiro は確認待ちで Copilot へ）。以前の版が自動で固定した控え（目標の
  `done_check_pin`・受け箱の `kiro-command-pin.json`）は使いません（消しもしません）。振り分け済みの 1 手ずつの依頼の
  検査も、この版より前の形なら動かしません。
- **スクリプトは依存一式を専用のフォルダに置く**: `python`・`node` などの汎用の実行器のスクリプトと、専用の実行
  ファイルに渡すコードのファイルは、そのフォルダ一式を登録のときに受け箱の `check-bundles/` に写して版を固定し、
  実行のたびにその写しを一時フォルダへ写し直して、写しのスクリプトを動かします（元のフォルダからは動かしません）。
  フォルダは検査・コマンドだけの専用のフォルダにします（作業フォルダ・受け箱・ハブ・登録した振り先を含む・その中に
  あるフォルダ、リンクのあるフォルダ、読めないフォルダ・ファイルのあるフォルダ、2000 件・50 MB を超えるフォルダは
  登録できません）。
- **実行ファイルがスクリプトなら、そのフォルダ一式を固定する**: 実行ファイル自体の実体も確かめます。その OS で
  直接起動できるバイナリ（Windows は PE、macOS・Linux は ELF・Mach-O）と確かめられたものだけを単体で登録します。
  実体がスクリプト（`.sh`・`.bat`・`.cmd`・`.ps1`・`.py` などの拡張子、`#!` で始まる、テキスト。Windows の
  Kiro CLI の `.cmd` のような起動用のシムも含みます。呼んだ名前やリンクの名前が `.cmd` などなら実体の名前によらず
  スクリプトとみなします）なら、その
  フォルダ一式を上と同じく `check-bundles/` に固定し、写しの実行ファイルを起動します（実行の権限は写しでも保ちます）。
  元のフォルダは `PATH` に入れず、名前で呼ぶ helper も写しから探させます。helper の差し替え・リンクへの置き換えは、
  中身が同じでも動かしません。`#!` の行が相対パスか LLM の書けるところを指すもの（実行器だけでなく
  `#!/usr/bin/env -S <作業先>/interp`・`#!/bin/sh <作業先>/interp` のような後ろの語も見ます）は登録できず、固定する
  フォルダの中の helper の `#!` も同じく確かめます。`#!/usr/bin/env python3` のような名前で呼ぶ形は通します。
  macOS・Linux では `#!` の無いスクリプト（`.sh`・`.cmd` なども）は起動できないので登録できません。Windows の
  `.cmd`・`.bat` は、`cmd.exe` が名前で呼ぶ helper を `PATH` より先に起動先のフォルダ（作業フォルダ）から探すので、
  起動のときに環境変数 `NoDefaultCurrentDirectoryInExePath=1` を入れて、その探し方を止めます（作業フォルダの同名の
  `helper.cmd` が写しの helper より先に当たらないようにします）。フォルダが
  大きすぎる（npm の全体のフォルダにあるシムなど）ときは登録できないので、実行器の本体を絶対パスで書いてください。
  中身がバイナリかスクリプトか決められない実行ファイルと、`python` などの汎用の実行器で実体がスクリプト
  （pyenv などのシム）のものは登録できません。
- 登録には、argv・起動先のフォルダ・`timeout`・`level`（コマンド）、実行ファイルの場所と実体と指紋、スクリプトの
  フォルダ一式の指紋、固定する `PATH`、HOME の扱いが入ります。どれかが登録したときと違えば（`deny` に変えた・
  `timeout` を変えた・helper を差し替えた・実行ファイルを入れ替えたなど）動かさず、登録し直すまで確認待ちです。
  元のフォルダが登録したときと違うときも、古い写しのまま黙って動かすことはしません。
- ウィザードは 1 件ずつ内容を見せて聞き、見せた内容と保存の直前に作り直した内容が違えば（答えを待つ間に設定や
  スクリプトが変わった）登録せずに表示し直します。端末で開いたときだけ登録でき、非対話・`--yes` では
  「未登録」「登録と違います」と出すだけです。実体の無い実行ファイル・指紋を作れないもの（大きすぎる・読めない・
  リンク）は登録できません。
- 起動するときは、環境変数を最小限にし、`PATH` は登録で固定した値（実行ファイルの置き場と OS の置き場）にします。
  `PYTHONPATH`・`NODE_PATH` など今の環境のコードの探し先は渡さず、Python は利用者の site-packages と起動先・
  スクリプトのフォルダを探しません（写したフォルダ一式だけを探します）。Windows の `cmd.exe` が起動先のフォルダ
  から実行ファイルを探す動きも止めます（`NoDefaultCurrentDirectoryInExePath=1`）。HOME・一時フォルダは起動ごとの空の
  フォルダに向けます。Kiro CLI のような専用の実行ファイル（スクリプトのシムでフォルダ一式を固定したものを含む）は、
  設定・認証を読むため HOME をそのまま渡します（登録の画面にそう出ます）。
- 登録は承認台帳（`check-approvals.json`）に入ります。目標・ワークスペースの設定は、その `policy.json` のある
  フォルダの受け箱（`.copilot-jobs`）、`targets.json` の設定はハブの受け箱です。例外登録は設定コマンドの許可に
  なりません。

**排他と変更の手順**: 承認台帳・登録・例外登録の更新、ウィザードとエンジンが書く `targets.json`、ウィザードが書く
ハブの `policy.json`（業務係のリンク）は、受け箱の `check-gate.lock` を取ってから書きます。設定コマンドの起動も同じ
ロックを取り、その中で最新の設定と登録を読み直して照合し、起動を確定したら外します（終わるまでは塞ぎません）。
ロックを 30 秒待っても取れなければ動かさず確認待ちです。ロックの中で `deny` などが確定していれば動かず、起動を
確定した後の変更は次回から効きます。人がエディタで `policy.json`・`targets.json` を直接書き換えるときはロックを
取らないので、照合と起動の間に重なる可能性を消しきれません。設定コマンドを変えるときは、先に Dagu の定期実行と
自動実行を止め、書き換えてからウィザードで登録し直し、再開してください。

**防げること・残ること**:

- 防げる: 作業フォルダ・受け箱・ハブ・登録した振り先のファイルを実行する形、登録の後のスクリプト・helper・実行
  ファイルの差し替え（実行ファイル自体がスクリプトで、同じフォルダの helper を読む形を含む）、読めないフォルダを
  飛ばした固定、`PATH`・`PYTHONPATH`・HOME の site-packages・起動先のモジュールによる差し込み、`deny` の後付け
  （起動を確定する前のもの）、登録の無い・壊れた・指紋の無い登録での実行。
- 人の管理に依存する（残るリスク）: 写しは OS の隔離ではありません。起動先のフォルダ（作業フォルダ）の読み書き、
  絶対パスでの外部の読み書き、ネットワークは止めません。起動先の設定やプラグインを読み込む実行ファイル（リンター
  など）、Windows が起動先のフォルダから DLL を探す動き、専用の実行ファイル単体に渡す HOME の設定と認証、
  固定した `PATH` の置き場（OS の置き場を含む）の中身、Git の補助の実行（作業先の `.git/config` の fsmonitor など）
  は人が管理します。スクリプトが動的に読み込むフォルダの外の依存（絶対パスで読むファイル・インストール済みの
  パッケージ）も固定しません（静的に見て全部見つけられるわけではありません）。標準ライブラリ・実行器本体は
  信頼済みの実行環境として扱い、実行器本体の指紋だけを固定します。スクリプトの実行ファイルが起動先のフォルダの
  ファイルを相対パスで読み込む（`. ./x.sh` など）形は、データの読み込みと見分けられないので止められません。
- 制約（仕様として残すもの）: スクリプトのシムでフォルダ一式を固定した専用の実行ファイルにも、設定・認証を読むため
  HOME をそのまま渡します（HOME の中の設定から読み込まれるものは人が管理します）。`#!/usr/bin/env python3` や
  helper の中の `node` のように名前で呼ぶ実行器は、固定した `PATH`（実行ファイルの写しのフォルダと OS の置き場）
  から探します。そこに無ければ起動に失敗します（検査未実施・確認待ちになります）。その場合は `#!` に実行器の本体を
  絶対パスで書いてください。
- ナレッジ系スキル・`next_state.py`・業務の試運転の `run_machine.py`（下の棚卸し表）は、スキルの置き場が登録した
  全ての作業先・ハブ・受け箱の中にある・それらを含むとき、スキルのフォルダ一式（スクリプトのフォルダとその親の
  スキルのフォルダ。`__pycache__` も含みます）にリンクがある・読めないフォルダがあるとき、スクリプトの実体が
  置き場の外にあるとき（junction など）は動かしません。`next_state.py` は、起動先（`workflow.yaml` のフォルダ）が
  スキルの置き場と重なるときも動かしません。`PYTHONPATH` などの環境変数は引き継ぎません（探し先は
  スキルのスクリプトのフォルダだけ。フォルダのパスに `PATH` の区切り文字が含まれるときは `PYTHONPATH` を使わず、
  Python 自身がスクリプトのフォルダを探し先にします。`PATH` は Python の置き場と OS の置き場）。HOME はスキルの設定・認証
  （記憶・ペルソナ・Wiki の置き場の設定など）を読むため引き継ぎます。HOME の中の設定とスキルの置き場自体は人が
  管理します（置き場のフォルダの権限で守ります）。スキルの設定を環境変数（索引の置き場など）で変えていた場合は、
  この版から効かないので、設定ファイルに書いてください。

#### 実行経路の棚卸し

goalie が別のプログラムを起動する経路の全部と、それぞれが不変条件を守る仕組みです（2026-12-27 時点。テストは除く）。
「止める形」は上の policy.json の節の「実行してよい形」の判定です。設定コマンドの許可は上の明示登録だけで、例外登録の
経路はありません。

| 実行経路 | 実行する中身を書けるのは | 通る仕組み | 残るリスク |
|---|---|---|---|
| ステートマシンの検査（`check`） | 定義は作業先（エージェントも書ける）。上限は受け箱の `check-policy.json`、承認は `check-approvals.json`（人） | 承認台帳 ∩ policy ∩ deny、スクリプトはハブに固定した写しから、作業フォルダの写しで実行、例外登録。照合から起動までは `check-gate.lock` の中（待機の上限つき） | 写しは OS の隔離ではない（作業フォルダの外への絶対パスの書き込み・ネットワーク） |
| 完了の検査（`done_check`） | `policy.json`（フックでエージェントは書けない） | 明示登録と照合し、依存一式の写しから実行。登録なし・不一致・ロックを取れないなら実行せず、完了を認めずにコメントで理由 | 上の「人の管理に依存する」（起動先は目標のフォルダ） |
| 登録コマンド（`commands` の `run`） | `policy.json`（同上） | 明示登録と一致するものだけ承認を出す（`auto` も）。承認に `run`・`level`・`timeout`・登録を固定し、起動の直前にロックの中で最新の policy・`deny`・承認・登録を照合し直す | 同上 |
| 1 手ずつの検査（`targets.json` の `steps.check`・`hub_steps.check`） | 受け箱の `targets.json`（人） | 明示登録と照合し、依存一式の写しから実行。登録なし・不一致・この版より前の形なら実行せず、不合格で理由（通過にしない・やり直しの回数を使わない） | 同上（起動先は振り先のフォルダ） |
| Kiro の `command`・`usage_command` | 受け箱の `targets.json`（人） | 明示登録と照合して起動（バイナリの実行ファイルは実体を絶対パスで起動し指紋を照合。`.cmd` などのスクリプトのシムはフォルダ一式を固定して写しから起動）。登録なし・不一致なら確認待ち（`kiro_command_changed`）で Copilot へ | Kiro CLI 自身の権限設定（上の「判断工程の実行先を切り替える」）と、渡す HOME の設定・認証 |
| ナレッジ系スキル（`persona-use`・`ltm-use`・`wiki-use`）と `next_state.py` | 固定のスクリプト名。置き場は `profile.json` の `agent_home`（無ければ `~/.copilot`）の `skills` | 固定名・設置済み前提。実行の直前にスキルのフォルダ一式のリンク・読めないフォルダと実体の置き場所を確かめ、置き場（`skills` の実体）が登録した全ての作業先・ハブ・受け箱の中にある・それらを含む・確かめられない（`targets.json` が読めないなど）なら動かさない（`next_state.py` は起動先の `workflow.yaml` のフォルダが置き場と重なるときも）。環境変数は最小（`PYTHONPATH` などは継承せず、探し先はスクリプトのフォルダだけ、`PATH` は固定） | 作業先の外にあるスキルの置き場自体と、引き継ぐ HOME の設定・認証は人が管理する（置き場の権限で守る） |
| 業務の試運転（`run_machine.py --dry-run`） | 固定のスクリプト名（policy の業務係のスキルの置き場）。渡す `workflow.yaml` はエージェントの下書き | 固定名・設置済み前提。下書きはデータとして渡す。置き場やスキルのフォルダ一式にリンク・読めないフォルダがある・スクリプトの実体が置き場の外・下書きや登録した全ての作業先・ハブ・受け箱と重なる（確かめられないときも）なら動かさない。環境変数は上と同じ最小の形 | 下書きの扱いは statemachine-use の dry-run に依存 |
| `agent-herd`（判定 AI）・`obsidian`・`dagu`・クリップボード（`pbcopy`・`clip`） | PATH 上の固定名 | 固定名・設置済み前提（`dagu`・クリップボードはウィザードを人が対話で動かすときだけ） | PATH の前の方の置き場をエージェントが書ける環境 |
| change-watch の導入（`install.py`）・ウィザードからの goalie 呼び出し・`system e2e` | リポジトリの固定パス・人が引数やウィザードで指定 | 人が明示して実行 | — |
| goalie 自身（`job run`・短命トークン）・段のコマンド（固定の 4 つ） | 固定 | 固定名 | goalie の置き場をエージェントが書ける環境 |
| Git の固定サブコマンド（変更の取り込み・Discovery・派生物・Wiki の移行など） | 引数は固定 | 固定名 | 作業先の `.git/config` 由来の補助の実行（fsmonitor など）。設定を一律に無効にすると影響が広いので、今回はコードを変えない |
| 権限・作法フック（`.github/hooks/goalie.json`） | goalie が固定の形で書く。実行するのは Copilot | 固定の形・書き換えの検知 | 実行するのは Copilot 側 |
| Dagu の定義（`dags/*.example.yaml`） | ウィザードが作る。実行するのは Dagu | goalie は実行しない | Dagu の定義の置き場をエージェントが書ける環境。今回はコードを変えない |

- ハブ自身が作業する依頼も 1 手ずつ渡します。ハブの作業セッションの決まり（検索は読み取り専用、ナレッジに記録しない）
  に合わせ、検索は `persona-use --read-only`・`ltm-use --read-only --no-track --scope all --no-hybrid`（ltm-use 5.7.0 以降）・`wiki-use search --no-graph`
  だけで行い、記録の手を省いた 2 手（`[1/2 検索]`・`[2/2 実行]`）です。1 手目の文に `job start` を含め、
  `WORKER_STARTED` が出るまで検索も作業も進めません。工程のある依頼（`--stage`）と Today の依頼、goalie の目標フォルダの
  依頼は従来の形です。ハブだけ従来の形に戻すときは、受け箱の `targets.json` に `"hub_steps": false` を書きます。
- スレッドへの返信も 1 手ずつ渡します。2 手目に返信の本文を書かせ、結果（返信）には作業の記録を混ぜません。
- 提案だけを許す依頼は、`[1/2 書く]`（提案と結果を書く）と `[2/2 報告]`（`report` を実行する）の 2 手で 1 通に
  まとめて渡します。ナレッジの検索・記録やマシンの案内は渡しません。
- 登録済みのステートマシンを探す案内は、2 手目に渡します。
- この版より前に振った 1 手ずつの依頼は、以前のコマンド（`step --at 2`・`--at 3`）のまま終えられます。
- ナレッジ系スキルは、作法フックの `profile.json` の `agent_home`（無ければ `~/.copilot`）の `skills` から探します。
  未導入や失敗は「作業の記録」に残し、作業は止めません。`wiki-use` への記録はしません。
- 振り先のセッションが、そのフォルダの外にある `runner.py` を実行でき、ハブの `.copilot-jobs/tmp` に書けることが
  前提です。Copilot アプリでは未確認です。

### 振り先をセッションに選ばせる（`--to auto`）

`routing` が無ければ、登録済みの振り先すべてを候補にして `description` で選びます。合うものが無いときは `default` の振り先、それも無ければ理由を残して止めます。コマンドのほか、Obsidian の依頼・スレッドの `target`、Teams の依頼 JSON の `target` でも `auto` を使えます。

候補を絞る、判断の補助や引き渡す指示を足すときは、受け箱 `.copilot-jobs/targets.json` に判断の補助と引き渡す指示を置けます。以下は例です。

```json
{
  "routing": {
    "targets": ["app", "docs"],
    "instructions": "本番設定の変更は担当に回さない。文書だけの変更は docs、実装・調査は app。"
  },
  "targets": {
    "app": {
      "dir": "C:/work/app",
      "routing_hint": "業務アプリの実装、調査、テスト",
      "handoff_prompt": "statemachine-use を使い、.statemachine/teams-intake/workflow.yaml を実行。結果はローカルに保存する。"
    },
    "docs": {
      "dir": "C:/work/docs",
      "routing_hint": "手順書やマニュアルの編集",
      "handoff_prompt": "既存の文書を先に確認し、変更案と根拠をローカルに残す。"
    }
  }
}
```

```powershell
python C:/tools/goalie/goalie.py job run --dir C:/work/hub --to auto --no-wait --prompt-file request.md
```

- **選ぶ設定**: `routing.targets` に候補の登録名、`routing.instructions` に優先順位・対象外などを書く。ハブのエージェントが依頼本文と `routing_hint`（省略時は `description`）を参考に選ぶ。本文中のパスを宛先に使わない。
- **候補の見方**　`--to auto` でハブ設定を使うと、`description` と `routing_hint` から抽出した語を依頼文と照合し、一致語数（`score`）の多い順に一致語（`kw`）を添えて提示する。同点は設定順。先頭でも自動確定しない。明示した振り先と `--choices-file` は対象外。
- **振り分けの学習**　`shadow` は学習点、`shadow_basis` は特徴・件数・寄与の組で、いずれも観測専用。順位や権限は変わらない。学習台帳には依頼本文を入れず、一致語と依頼の形のハッシュで選択と作業成否を記録する。セッションを起こせなかった起動失敗は環境側の失敗として分け、振り先の評価には入れない。`learning: false` で記録と学習点の計算を止められる。
- **名前で指定したとき**　`job run --to <登録名>` や依頼ノート・スレッドの `target` に、`routing.targets` にある名前を書いて送ると、その振り先を本人の選択として学習台帳に一度だけ残す（同じノートの続きは数え直さない）。追加の操作は不要で、依頼本文は残さない。フォルダパスでの指定・既定の振り先・`routing.targets` に無い名前は残さない。
- **訂正**　完了後に `python goalie.py system targets correct --dir <ハブ> --id <依頼ID> --to <正しい登録名>` で、元の候補のうち現在も登録されている別の振り先を一度だけ記録できる。同じ訂正を再送しても重複せず、作業は再実行されない。
- **渡す設定**: 選ばれた宛先の `handoff_prompt` だけを、元の依頼と分けて渡す。ハブが選ぶときに他の宛先の実行指示は見せない。元の依頼は残し、宛先側からは `finish --note` でローカル成果物の場所も返せる。GitLab は不要。
- **該当なし**: `routing.default` を候補名で指定すれば未該当時の振り先になる。省略時はハブが `route --reject` で止め、理由を結果に残す。設定を信頼できる管理者だけが変更できるようにすること。判断補助はアクセス制御ではない。
- **適用範囲**: 設定は `--to auto` かつ `--choices-file` なしの依頼に適用。投入時の候補と指示を使い、選択時に登録先を再確認する。固定の `--to 名前` や下記の明示的な候補ファイルは従来どおり。Teams のブリッジは、依頼 JSON の `target` が `auto` のときだけこの設定を使う。

#### 依頼ごとに候補を変える（`--choices-file`）

振り先を決めずに置き、自動実行のセッションに候補から選ばせることもできます。候補は JSON で渡します。

```json
{
  "default": "app",
  "choices": {
    "app":  {"dir": "C:/work/app",  "description": "業務アプリのコードと不具合", "append": "結果を group/app に issue で上げてください"},
    "docs": {"dir": "C:/work/docs", "description": "手順書とマニュアル", "append": "結果を group/docs にコミットしてください"}
  }
}
```

```powershell
python C:\tools\goalie\goalie.py job run --dir C:\work\my-folder --to auto --choices-file choices.json --no-wait --prompt "…"
```

- 自動実行が拾うと、候補の名前と `description` を見て 1 つ選び、`route --id <ID> --to <名前> --why "<理由>"` を呼びます。
  合うものが無ければ `default` を選びます。
- 選ぶと、依頼の頭に「この依頼の振り先: 名前（理由）」が、末尾にその候補の `append` が付き、振り先の決まった依頼として
  受け箱の待ち行列に戻ります（置いた順はそのまま）。あとはふつうの振る依頼と同じです。
- 候補のフォルダは、どれも振り先として登録しておきます。

### 振り先とマシン索引を自動更新する

```powershell
python goalie.py system targets sync --dir C:/work/hub
```

ハブの `.copilot-jobs/targets.json` に設定した `auto_routing.roots` を探索し、振り先と `routing-index.json` を更新する。マシンは `auto_routing.statemachines` で指定した業務係ワークスペース直下の共通フォルダ `.statemachine/` から索引化する。振られたフォルダのセッションは、そのフォルダの `.statemachine/`、共通フォルダの順に `title` と `description` を見てマシンを選び、別のセッションを開かずに実行する。依頼文でマシンやスキルを名前で指定していれば、それを使う。作業対象のフォルダは絶対パスで `inputs` の該当する引数に渡す。探索ルートが空のときもマシン索引を更新できる。両方とも未指定で索引も無ければ、ファイルを作らず成功する。探索の深さは `max_depth`（既定 3、最大 10）で調整できる。`mode: "result"` を設定すると自動登録先が Teams の結果返却モードでも使える。マシン定義の索引化には PyYAML を使う。

自動登録した振り先は目印の変更に追従する。手動エントリを優先し、手動の振り分け方針と既定値を維持する。索引にはマシン、スキル置き場、成果物・ナレッジフォルダ候補、競合を記録する。設定例と編集範囲はパーソナルエージェントのガイドを参照。 [ルーティングの自動メンテ](../../docs/guides/personal-agent/README.md#ルーティングの自動メンテ)

標準出力は追加・更新・削除・競合件数などを含む 1 行の JSON。終了コードは成功が 0、I/O 失敗が 1、設定不正が 2。競合の内容は索引の `conflicts` で確認できる。

## 受け箱の中身

受け箱は作業フォルダの `.copilot-jobs` です（`--box` で別の場所にできます）。

| フォルダ | 中身 |
|---|---|
| `pending` | 置いた依頼。ファイルの本文がそのままプロンプトになる |
| `running` | アプリが取りかかった依頼 |
| `dispatched` | ほかのフォルダのセッションに振った依頼（そのセッションが終わりを `report` するまで） |
| `done` | 済んだ依頼 |
| `results` | 結果。1 行目が `status: ok` か `status: failed`、3 行目から報告 |
| `steps` | 1 手ずつ渡す依頼の現在の手と記録 |
| `attention` | 人の確認が必要な依頼（記録が壊れて止まったもの）。確かめて直したら消す |
| `targets.json` | 振り先の表（名前ごとの `dir`・`description`）。`system targets add` が書く。Teams のブリッジも同じファイルを読み、宛先ごとの項目を足して使う |

### 自動生成の未送信バッチだけを取り下げる

集約 Markdown を再生成して古い印付け（`posts-mark`）・トリアージ（`event-triage`）の依頼を取り下げたい場合は、
Dagu の agent-cycle/agent-batch と Copilot の自動実行を一時停止し、次を実行します。

```powershell
goalie system jobs withdraw --dir C:/work/hub
goalie system jobs withdraw --dir C:/work/hub --confirm <確認番号>
goalie system jobs show --dir C:/work/hub
```

既定では印付けとトリアージの台帳が指す未送信依頼だけを候補にします。`--kind posts-mark` または
`--kind event-triage` で片方に限定できます（確認・適用で同じ指定が必要）。ファイル名だけで判断せず、台帳・依頼の版と
確認番号を照合し、実行中・実行結果不明・結果あり・通常依頼には触れません。元の依頼文は
`.copilot-jobs/tmp/<ID>.operator-withdrawn.md` に退避します。結果回収側は未送信と判定するので失敗回数を増やさず、
次のバッチで現在の投稿から候補を選び直します。処理済みの印・判定済み要約・日次の上限・Teams からの依頼は維持します。
pending 全部を手で削除したり、台帳をリセットしたりする必要はありません。

### 集約の警告が出ていても依頼を進める

- `job next` は中断した依頼の再取得に続いて、通常の依頼、投稿からの提案、印付け・振り分けの順に調べます。投稿からの依頼も 1 時間待つと通常の依頼と同じ順番で扱います。出典待ちを確認した直後の 60 秒は通常の依頼を先に調べます。実行中の依頼が同じ宛先を使用している間は従来どおり待ちます。
- 印付け・振り分け・投稿からの提案の出典を照合するときは、受け箱の取得ロックを離して集約を読み、戻ってから宛先の空きと依頼の状態を再確認します。
- 同じ待機中に出典が見つからなかった投稿からの提案・印付け・振り分けの再照合は 60 秒間隔に抑えます。新しい依頼はそのまま調べ、送信前の出典確認は省きません。
- 出典待ちになった未送信の印付け・振り分けは、次のバッチで出典のそろった別の候補があれば、元の依頼を `.copilot-jobs/tmp/<ID>.unsent-withdrawn.md` に退避して選び直します。会話の一部だけで判定しません。失敗回数は増やさず、振り分けの日次上限を守ります。
- 24 時間を過ぎた未送信分も失敗に数えず選び直します。出典待ちの印付けで代わりの候補がないときと、一覧や振り分けの停止中の振り分けはそのまま待ちます。承認後の再開・実行中・結果不明・結果ありの依頼には触れません。退避できないときは元の依頼を残し、再発行しません。

### 動いていない依頼を片付ける

フックを置いた振り先では、作業セッションが報告しないまま止まると次のように扱います。

| 状況 | 動き |
|---|---|
| 手番が報告なしで終わった | そのセッションに 1 回だけ報告を促す（続けられないときは失敗として報告させる） |
| セッションの終了、または回復できないエラー | 1 分待って再開していなければ、次の `next` か毎分の `goalie run` が失敗にして作業先を空ける |
| 30 分動きが無い、または開始の記録が無い | 通知だけ出す。自動では失敗にしない（`run.idle_threshold_sec` で変更） |
| 振ってから 6 時間たった | 従来どおり失敗にする |

承認待ちの依頼は終わらせません。投稿の印付け・振り分けや「今日」の依頼は、二重に送らないよう自動では失敗にせず、作業先だけを空けます。
失敗にした後に元のセッションを再開しても、その報告は受け付けません。作業フォルダの途中の変更は残ります。
動いていないと確かめた依頼は、次の手順で手で閉じます。

作業セッションが落ちた依頼が `running` や `dispatched` に残ると、同じフォルダ宛ての `pending` は順番を待ち続けます。
ふつうの依頼は 2 時間たつと先にやり直されますが、印付け・振り分けなど集約投稿に由来する依頼は、二重に送らないよう
自動ではやり直さず「結果不明」として保留にするので、人が確かめて閉じるまで後ろの依頼が流れません。
待っている理由は `goalie system jobs show` の末尾と、`next` の標準エラー出力（アプリへの指示には混ぜません）に出ます。
ふさいでいる依頼が無いのに `pending` が流れないときは、`system jobs show` の末尾の「取り出せない pending」に、依頼ごとの理由を出します（新旧の印台帳の併存、出来事一覧や振り分けの停止、工程の承認・入力待ち、「今日」の依頼の条件、出典の照合での保留など）。`pending` がどれも取り出せないときは、`next` も待つ前に同じ理由を標準エラー出力に出します。どちらも読むだけで、依頼を動かしません。

```powershell
goalie system jobs close --dir C:/work/hub
goalie system jobs close --dir C:/work/hub --id <ID>
goalie system jobs close --dir C:/work/hub --id <ID> --confirm <確認番号>
```

1 行目は結果の無い取りかかり中・振った後の依頼を、経過時間・結果不明の保留かどうか・後ろで待つ件数とともに一覧します（変更しません）。
作業セッションとその成果物を見て、動いていないことを確かめてから `--id` で確認番号を出し、`--confirm` で閉じます。
閉じると「失敗」の結果を書いて `done` に移すだけで、次の依頼は取り出しません。後ろの依頼は動いている `next` が次に見に来たときに流れます。
印付け・振り分けは失敗として受け取り、同じ投稿を次の回に出し直します。取りかかってから 10 分たっていない依頼と、
確認番号を出した後に中身が変わった・先に結果が書かれた依頼は閉じません。Copilot の作法フックはこのコマンドを許可しません。


済んだものは、古い記録の片付けを有効にしたときだけ 90 日で消えます（[古い記録を片付ける](#古い記録を片付ける)）。作業フォルダを
git で管理しているなら、`.copilot-jobs/` を無視の対象に入れておきます。

## Dagu で受け箱を見る

受け箱への書き込みや外部コネクタは不要です。[goalie-jobs-show.example.yaml](dags/goalie-jobs-show.example.yaml)
の Python・スクリプト・ハブのフォルダを合わせて Dagu に追加し、一度実行します。
`stdout.artifact` 対応版では実行結果の **Artifacts → goalie-status.md**（一覧）と **goalie-status.html**（状態ページ）から確認できます。
未対応版では例の `stdout` ブロックを外し、ステップの stdout ログを確認します。

```powershell
python C:/tools/goalie/goalie.py system jobs show --dir C:/work/teams-hub --format markdown --last 8
python C:/tools/goalie/goalie.py system jobs show --dir C:/work/teams-hub --format json --last 0
```

- `--box` を使っている場合は同じパスを指定します。レポートは受け箱を変更しません。
- Markdown と JSON はプロンプト・報告本文・宛先・ローカルパス・`--name` のラベル部分を出しません。
  生成IDは接頭部だけ、旧形式のIDは非表示です。結果は先頭の `ok` / `failed` だけを識別し、不明なら `unknown` とします。
- 各フォルダを個別に観測するため、移動中の依頼は一時的に重複・欠落して見える場合があります。
  `done` と `results` は別種のファイル数です。全完了数として合算しません。既定のテキスト表示は従来どおりです。

## 受け箱で気をつけること

- **受け箱に置かれた文はそのまま実行されます。** 受け箱に書き込めるのを、依頼を出す人と仕組みだけに
  しておきます。振り先の表（`targets.json`）も同じです。
- アプリのセッションが途中で落ちた依頼は `running` に残り、2 時間たつと先にやり直されます
  （`next --stale <秒>` で変えられます）。
  集約投稿に由来する依頼は自動ではやり直さないので、[動いていない依頼を片付ける](#動いていない依頼を片付ける) の手順で閉じます。
- 同じ作業フォルダの依頼は 1 件ずつ順に処理されます。並べて走らせたいときはフォルダを分け、
  それぞれに自動実行を作ります。

## 既存の目標と自動実行の移行

1. 目標管理と受け箱の旧ツールパスは廃止しました。廃止したパスは [変更履歴](../../changelog/unreleased/goalie-integration.md) を参照してください。
   スクリプトや Copilot アプリの自動実行では、目標管理に `goalie.py`、受け箱に `goalie.py job` を使います。
2. 既存の目標では、作業フォルダの `.dot/` を手動で `.goalie/` に名前変更します。
   名前変更するまでは、その目標に対するコマンドは読み取り系も含めてエラーで止まります（無言で新しい `.goalie/` は作りません）。
   Copilot のフックは、名前変更の案内を付けてツール呼び出しを拒否します。
3. `.github/hooks/` に旧目標管理ツールと同名の JSON 設定がある場合は、手動で `goalie.json` に名前変更し、
   設定内のコマンドも更新します。`goalie.py system hooks --dir <目標フォルダ>` で現行の設定を出力できます。
4. `-dot` で終わる依頼名は受け付けません。進行中の依頼は切り替え前に完了させるか、
   `--name goalie` を使う形式で出し直します。Dagu の例は [dags/](./dags/) にあります。
5. 既存の listen DAG では、change-watch の取得と `commit` の両方で `--consumer` を `dots` から `goalie` に切り替えます。
   オフセットは consumer ごとに別管理されるため、切り替え時にコメントが再処理されたり、
   旧 consumer の未処理コメントが取りこぼされたりする可能性があります。必要に応じて、切り替え前に旧 consumer で未処理分を処理してください。

## 旧形式の目標フォルダからワークスペースへの移行（手作業）

設計の決定により、移行ヘルパーは用意しません。以下の手順を手作業で行い、途中で失敗したら退避したコピーから復元します。
通常は旧フォルダを同名のワークスペースにします。複数の旧フォルダを統合する場合は、移行元と統合先を明示し、
共有ファイル名・共通 `policy.json`・参照先の衝突を先に解消します。仕事には重複しない ID（`w1`、`w2` など）を割り当て、
旧フォルダ名との対応を控えてください。

1. 対象の `tick`、`listen` からの配送、Copilot 自動実行を止めます。実行中の依頼を完了させ、結果や未配送の通知を確認し、
   `inflight` が残っていれば旧配置で処理を済ませます。
2. 設定や隠しフォルダ、作業ファイルを含め、対象フォルダ全体を別の場所にコピーします。
3. 旧 `goal.md` の常設部分（進め方・完了の標準など）を移す先として、エージェント基盤のプロジェクト指示ファイルを確認します。
   この指示の移し替えは goalie の移行対象外です。目標ごとの件名と完了条件は手順 6 で使います。
4. 元のフォルダに `_old/` を作り、`goal.md`、`state.json`、`inbox/`、`outbox/`、`notes/`、`journal.jsonl`、
   `state-events.jsonl` のうち存在するものを寄せます。状態イベントは通常 `.goalie/state-events.jsonl` にあります。
5. `goalie.py goal init --dir "<フォルダ>" --name "<名前>" --workspace` を実行します。既存の `policy.json` はそのまま使われます。
6. `.goalie/works/w1/` を作り、`_old/` から `state.json` をコピーして次の項目を書き足します。既存の状態、作成日時、
   質問・承認・連番は引き継ぎます。

   | 項目 | 入れる値 |
   |---|---|
   | `work_id` | `"w1"` |
   | `name`、`workspace` | 手順 5 のワークスペース名 |
   | `request` | 旧 `goal.md` の件名を 1 行で |
   | `done_condition` | 旧目標固有の完了条件。無ければ `null` |
   | `source` | `"human"` |
   | `label`、`issue` | `null`（issue は手順 8 で結び付けます） |
   | `intake` | `{"status": "skipped", "question": null}` |
   | `seen_comment_ids` | `[]` |

   `journal.jsonl`、`inbox/`、`outbox/`、`notes/` はそのまま仕事フォルダにコピーします。
   状態イベントがある場合は `w1/state-events.jsonl` に既存の行をそのままコピーし、末尾に新しいスナップショットを 1 行追記します。
   新しい行は `v` が `1`、`at` が ISO 形式の移行日時（例 `"2026-12-03T10:00:00+00:00"`）、
   `op` が `"snapshot"`、`state` が上で編集した `state.json` の内容全体の JSON オブジェクトです。
   状態イベントの再生結果が優先されるため、この行で仕事用の項目を再生結果にも反映します。
7. `goalie.py work add --dir "<フォルダ>" "移行の確認"` で 1 件登録します。その際、索引に無い仕事フォルダから仕事を復元します。
   `goalie.py goal show --dir "<フォルダ>"` で引き継いだ `w1` と確認用の仕事が見え、質問や出来事の件数が合うことを確認します。
   確認用の仕事が不要なら、完了後に `goalie.py work archive --dir "<フォルダ>" --id w2` で保管できます（ID は登録時の出力を使います）。
8. `goalie.py system hooks --dir "<フォルダ>"` を実行して Copilot のフック設定を更新し、Dagu と Copilot 自動実行を
   ワークスペース単位の `work cycle` に切り替えます。[cycle の DAG 例](./dags/goalie-cycle.example.yaml) を参照してください。
   旧配置を `listen` の配送対象から外します。進行中の仕事ごとに issue を開き、
   `goalie.py work bind --dir "<フォルダ>" --id w1 --issue "<issue URL>"` で結び付けます。
   未回答の質問や承認を対応する issue に移し、配送先、共有ファイルや業務定義への参照、コマンドの作業ディレクトリ、
   完了判定を確認して運用を再開します。
9. うまくいかなければ新配置の巡回・配送・Copilot 自動実行を止め、手順 2 のコピーでフォルダ全体と旧設定を復元します。

## テスト

```sh
python -m unittest discover -s tools/goalie/test
```

アプリ役をテストが演じます。アプリ本体・GitLab・Dagu は呼びません。

## Teams の結果を outbox に書き出す

[Teams の固定マシン方式](../../docs/guides/teams-machine-reply.md) では `job run --to <登録フォルダ> --machine <名前> --machine-only`
を使います。Copilot が 1 ステートずつ実行し、投稿本文をツール選択に使いません。ハブ自身、ステップ実行が無効な宛先、工程指定との併用は拒否します。
この経路の提出台帳には `teams`（team_id、channel_id、message_id）があり、結果 JSON にも引き継ぎます。成功時は終端の回答だけを、失敗時は定型文を出力します。

同期 outbox に出す `*.result.json`・`*.approval.json`・`*.stuck.json` には、元の依頼 JSON の全項目を `request` に写します
（`request.message_id`、`request.text` など。Power Automate で足した独自の項目も残ります）。受付時に提出台帳へ控えた内容を使うので、
`inbox` の原本を読み直す必要はありません。控えのない依頼（この版より前に受け付けたもの、Obsidian やコマンドからの依頼）には付きません。

```powershell
python goalie.py system jobs export --dir C:/work/hub --ledger C:/TeamsBridge/state/submitted.json --artifact-root C:/work/artifacts --outbox "C:/Users/you/Example Org/Muse/outbox"
```

`--box` の既定は
`<hub>/.copilot-jobs`、`--export-ledger` の既定は受け箱の `exported-results.json` です。
`--ledger` は Teams ブリッジの提出台帳（依頼 ID をキーに `job` や `dir` を持つ JSON）です。
初回の空台帳は `{}` で用意します。`dir` が指定ハブと異なる依頼はスキップし、`dir` を省略した依頼は対象にします。

受け箱の `results/<job_id>.md` から状態と報告を読み、UTF-8 の
`<request_id>.result.json` を原子的に作成します。

```json
{
  "request_id": "tm-12345",
  "job_id": "20261208-090000000000-abcdef",
  "status": "ok",
  "report": "手順書を確認しました。",
  "exported_at": "2026-12-08T09:05:00+00:00"
}
```

成果物を渡す場合は、成果物フォルダの配下にファイルを作成し、終わりの報告のファイルに 1 件 1 行
`成果物: <絶対パス>` と書きます（旧の `job finish`・`job done` では `--artifact "<絶対パス>"`。相対パスの基準はコマンド実行時の
カレントフォルダ）。通常ファイルだけを受け付け、同じ解決済みパスは 1 件として扱います。
宣言は `results/<job_id>.artifacts.json` に `version: 1`、`job_id`、絶対パスの配列 `artifacts`
を持つ JSON として、結果 Markdown より先に原子的に保存します。宣言が無ければマニフェストは作りません。
宣言が不正な場合は終了コード 2、完了処理のロックを取得できない場合は終了コード 1 です。どちらの場合も依頼は完了扱いになりません。

`--artifact-root` には実在する通常ディレクトリを指定します。コピー対象はその配下にある宣言済みの
通常ファイルで、リンクを経由するパスや Windows で使えない名前、大小文字だけが異なる相対パスは拒否します。
ルート配下かどうかは出力時に検証し、ルート外の宣言は `conflicts` になります。
ルートを広げる場合は、設定者が同期対象に含めてよい範囲を判断してください。
POSIX では読取時にもパス各階層のリンクを拒否し、開いた通常ファイルが検証時と同じ実体かを確認します。
Windows では開いたファイルの種類と実体を読取前に再確認しますが、POSIX と同等のパス各階層の
リンク追跡防止は行えず、検証と読取の間にパスを差し替えられる場合の保護には限界があります。
上限は依頼ごとに 20 件、1 ファイル 100 MiB、合計 500 MiB、宣言パスは 4,096 文字です。
コピー先は `<request_id>.artifacts/<ルートからの相対パス>` です。すべてのコピーの確定後に
結果 JSON を公開し、結果 JSON と出力台帳の `artifacts` に各ファイルの `name`
（ルートからの相対パス）、`path`（outbox からの相対パス）、`size`（バイト）、`sha256` を記録します。
成果物の宣言がある依頼でルート未指定、不正な宣言、容量超過、既存コピーとの衝突があれば
`conflicts` となり、その依頼の結果 JSON を作成・更新しません。再試行で同じサイズ・SHA-256 のコピーは再利用します。
一致する結果 JSON があり、欠けたコピーを補修した場合は `exported` です。

`status` は `ok` または `failed`、`exported_at` は UTC の ISO 8601 です。
stdout は `{"exported":[],"skipped":[],"pending":[],"conflicts":[]}` の JSON 1 件で、
各配列の要素は依頼 ID です。結果が未着または状態行が未確定なら `pending`、
既存の結果 JSON の依頼 ID・job ID・状態・報告・成果物一覧と、成果物のコピーがすべて一致すれば `skipped` です。
UTF-8 として読めない報告は `conflicts` に出し、ほかの依頼の書き出しは続けます。
出力台帳には依頼 ID ごとに `job_id`、`status`、`path`、`exported_at` を記録し、
一致するファイルがあれば欠けた台帳を補います。ファイルが消えていれば再作成します。

終了コードは成功が 0、競合・ロック取得失敗・入出力失敗が 1、
成果物ルートの設定や台帳、ID の不正が 2 です。競合ファイルは保持されます。
受け箱の `tmp/export-results.lock` で同じ受け箱からの同時実行を防ぎます。
毎分の実行例と Power Automate の手順は [パーソナルエージェント](../../docs/guides/personal-agent/) を参照してください。
