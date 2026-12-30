# goalie：似たサブコマンドの整理（2026-12-31）

状態: 実装（この設計と同じ PR）。基盤は [ドメイン別 CLI](2026-12-22-goalie-domain-cli.md) と [CLI ドメイン再編](2026-12-27-goalie-cli-domain-reorg-design.md)。[Luna の job 設計](2026-12-23-goalie-luna-job-design.md) の段階 3（人向けのコマンドを移す）の一部をここで行う。

## 何が乱立していたか

`goalie job` に、モデルが打つ受け渡しのコマンドと、人が受け箱を見る・片付けるコマンドが混ざっていた。2026-12-30 に `job unstick` が加わり、似た役割が次のように散らばった。

| 役割 | 整理の前 |
|---|---|
| 受け箱を見る | `job status`（件数・最近の ID）、`system status-page`（HTML）、`system status`（`goal show` と同じ処理の別名） |
| 受け箱を片付ける | `job sweep`（未送信の自動生成を取り下げ）、`job unstick`（動いていない依頼を閉じる） |
| `goalie run` の段 | `job route-sync`・`job export-results`・`job detect-stuck` |
| 振り先 | `job target add/remove/list`・`job route-sync`・`job route-feedback` |
| 自動実行の文 | `job prompt` |

## 決めたこと

境目は「機械が受け渡しで打つか」で引く。

| 入口 | 役割 | 操作 |
|---|---|---|
| `job` | Copilot・Luna・外のツール（change-watch のエージェントなど）が受け箱とやり取りする | `next`・`step`・`report`・`start`・`run` |
| `system jobs` | 受け箱の保守。人が見る・片付ける。`goalie run` が呼ぶ回収と通知もここ | `show`・`close`・`withdraw`・`notify-stuck`・`export` |
| `system targets` | 振り先 | `add`・`remove`・`list`・`sync`・`correct` |
| `system prompt` | 自動実行に貼る文 | （なし） |

- `show` は一覧（text・json・markdown）と状態ページ（`--format html`）を 1 つにした。状態ページだけのオプション（`--output`・`--workspace`・`--days`・`--threshold-sec`）を一覧で使うと、引数の誤り（終了コード 2）にする。
- `close` と `withdraw` は同じ形（既定は一覧のみ、確認番号を出して `--confirm` で適用）のまま並べた。対象が違う（取りかかり中・振った後で結果の無い依頼と、未送信の自動生成の依頼）ので 1 つにはしない。
- `system status` は消し、`goal show` に一本化した。
- 旧の報告のコマンド（`done`・`dispatched`・`route`・`finish`）は、以前の形で渡した依頼を終えられるよう動くまま残し、ヘルプの一覧からは外した。作法フックの判定（`JOB_COMMAND`）も変えていない。
- 以前の名前は別名として残さない（再編の設計と同じ方針）。打つと移り先を案内して終了コード 2 で止まる。旧経路点検（`system doctor`・`system drift`）は、以前の名前を呼ぶ DAG を「旧 goalie」の参照として知らせる。
- 中身の処理（runner・personal_ops・job_sweep・job_unstick）は変えていない。入口の引数の定義を `queue_cli.py` に移しただけで、`goalie run` の段も同じ処理を新しい名前で呼ぶ。

## 採らなかったこと

- **`job run` を `request run` に移す（Luna の設計の案）**: change-watch のエージェントや Dagu の例が外から `job run` で依頼を置いている。依頼を置くのは受け渡しなので `job` に残した。
- **旧の名前を別名として残す**: 再編の設計で、互換の入口を残さないと決めている。打てば移り先が出るので、手で打つ人は迷わない。

## 移行

- Windows の配置先では、更新後に `python tools/goalie/install.py` を実行し、DAG と自動実行のプロンプトを作り直す（手編集のあるファイルは `.new` の差分で確かめる）。
- 自分で作った DAG やスクリプトが以前の名前を呼んでいれば、doctor の旧経路点検に出るので、上の表の名前に書き換える。

## 未確認

- 実機（Windows・Copilot アプリ・Dagu）での動作。
