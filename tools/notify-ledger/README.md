# notify-ledger

change-watch が差分を検出し、通知する側が notify-ledger で送信予定と結果を記録する。
既存ツールへの組み込みは行わない。送信や投稿先への照会は利用側が行う。
Python 標準ライブラリと SQLite を使う。以下はこのディレクトリで実行する。

## CLI

```sh
python notify_ledger.py --db ledger.db register --destination ops --target-id 42 --rule severity --version v3
python notify_ledger.py --db ledger.db check --destination ops --target-id 42 --rule severity --version v3
```

初回送信は register の `created` が true の呼び出しに限り、check の
`decision` が `send` であることを確認してから行う。既存の予定を再開する場合は、
他の処理が送信中でないことや前回の投稿結果を利用側で確認する。
check は読み取り専用で、送信権を排他的に取得する操作ではない。

送信結果に応じて次のコマンドを選ぶ。応答が消失した場合は mark-unknown を使い、
後から投稿を確認できたら mark-sent で確定する。破棄を決めた場合のみ mark-discarded を使う。

```sh
python notify_ledger.py --db ledger.db mark-sent --destination ops --target-id 42 --rule severity --version v3 --post-id p123
python notify_ledger.py --db ledger.db mark-unknown --destination ops --target-id 42 --rule severity --version v3
python notify_ledger.py --db ledger.db mark-discarded --destination ops --target-id 42 --rule severity --version v3
```

標準出力は JSON 1 行。日本語などは Unicode エスケープする。
register と mark 系はキー・状態・登録時刻・確定時刻・投稿 ID を返す。
register は新規作成の真偽値 `created` も返す。cleanup は削除件数 `deleted` を返す。

| 操作と結果 | 終了コード |
| --- | --- |
| check が `{"decision": "send"}` | 0 |
| check が sent / needs_reconciliation / discarded | 1 |
| その他の操作が成功（既存キーの register、observe を含む） | 0 |
| 未登録キーの check・mark、確定結果の競合、引数や DB のエラー（`error` を返す） | 2 |

## 未解決の件数を確認する

```sh
python notify_ledger.py --db ledger.db --retention-days 14 status
python notify_ledger.py --db ledger.db --retention-days 14 status --group-by destination
python notify_ledger.py --db ledger.db --retention-days 14 status --group-by rule
```

既存の台帳から、`pending`（期限切れを含む）、`unknown`、`expired_pending`、
`needs_reconciliation`（unknown と期限切れ pending の合計）を JSON で返す。
`oldest_unresolved_age_seconds` は未解決の最古の登録からの秒数で、対象がなければ null。
期限の判定をそろえるため、`check` と同じ `--retention-days` を指定する。

`--group-by destination`（通知先別）または `--group-by rule`（ルール別）を指定すると、
全体の集計に加えて `groups` 配列を返す。各要素には `destination` または `rule` と、
グループごとの同じ件数・最古の未解決通知の経過秒数が入る。
未解決の通知があるグループだけを名前の昇順で並べ、該当がなければ空配列を返す。

対象 ID（`target_id`）、投稿 ID（`post_id`）、版（`version`）、本文（`body`）は出力しない。
ただし `--group-by` 指定時はグループ名として通知先名・ルール名そのものが出力されるため、
通知先名に URL やトークンのような秘密を含めないこと。グループ化した JSON は従来の合計だけの出力より共有範囲に注意する。
通知送信・再送・台帳の更新は行わない。
読み取り成功は件数にかかわらず終了コード 0。DB がない場合は新規作成せず 2 を返す。
指定したパスが台帳として読めないときは、原因に応じて次の `error` を返す（いずれも終了コード 2、ファイルは作らず変更もしない）。

| 状況 | `error` |
|---|---|
| パスが存在しない | `ledger database not found` |
| パスがフォルダなど通常のファイルではない | `ledger path is not a file` |
| SQLite ではない、または通知台帳ではない SQLite ファイル | `not a notify-ledger database` |
この集計は送信の可否や投稿先への到達を確認するものではない。

## キーと状態遷移

通知先 destination、対象 ID target_id、ルール rule、変化の版 version の組を一意にする。
重要度が変わった場合などは新しい版で登録する。同じキーの再登録は状態も登録時刻も変えない。

| 状態 | check の判定 | 次の操作 |
| --- | --- | --- |
| pending（新規登録） | 登録から期限未満なら send、期限以降は needs_reconciliation | 成功確認、応答消失、明示的な破棄 |
| unknown（応答消失） | 常に needs_reconciliation | 照合後に成功確認または明示的な破棄 |
| sent（成功確認） | sent | 投稿 ID と確定時刻を保持 |
| discarded（破棄確定） | discarded | 確定時刻を保持 |

同じ確定操作の繰り返しは確定時刻を更新しない。確定後の状態変更や投稿 ID の上書きはエラーになる。

## ライブラリと版のない変化

```python
from contextlib import closing
from notify_ledger import NotifyLedger

key = ("ops", "42", "severity")
with closing(NotifyLedger("ledger.db", retention_days=14)) as ledger:
    for level in ("A", "A", "B", "A"):
        version = ledger.observe(*key, {"severity": level})
        event = (*key, version)
        record = ledger.register(*event)
        if record["created"] and ledger.check(*event) == "send":
            print("送信対象", version)  # seq:1, seq:2, seq:3
            # 実際の送信成功を確認したら ledger.mark_sent(*event, post_id)
            # 応答消失なら ledger.mark_unknown(*event)
```

CLI からは observe サブコマンドで同じ版を得られる。`--fields` には意味のある項目だけを
JSON オブジェクトで渡し、出力の `version` を register 以降の `--version` に使う。
JSON として読めない値やオブジェクト以外はエラー（終了コード 2）になる。

```sh
python notify_ledger.py --db ledger.db observe --destination ops --target-id 42 --rule severity --fields '{"severity": "A"}'
# {"version": "seq:1"}
```

observe は通知先・対象 ID・ルールごとに直近の指紋と連番を DB に残す。
呼び出し側が取得時刻などを除き、意味のある項目だけを文字列キーの JSON 辞書で渡す。
fingerprint は辞書のキーを再帰的にソートして SHA-256 を計算する。
配列の順序にも意味がない場合は事前に並べ替える。
同じ指紋が続く間は同じ版を返し、A→B→A の再発には別の版を付ける。
同じ対象の観測は時系列順に渡し、外部の版と連番の `seq:` 接頭辞を混用しない。
接続はスレッドごとに作る。テストでは register、mark_sent、mark_discarded、
check、cleanup に `now=0` などの Unix 秒を指定できる。

## 保持期限と整理

```sh
python notify_ledger.py --db ledger.db --retention-days 21 cleanup
```

保持期間は再処理可能期間に余裕を足して決める。**既定の14日は例であり、仕様値ではない。**
1 日を 86400 秒として計算する。期間設定は DB に保存されないため、
check と cleanup で同じ設定を使う。pending の期限は初回登録から数える。
初回登録以前のイベントの古さは利用側で判定する。

cleanup は確定から保持期間以上経過した sent と discarded だけを削除する。
本文用のカラムは持たず、確定までの管理情報とキー・結果・投稿 ID・確定時刻を記録する。
pending と unknown は削除しない。連番の再利用を防ぐため観測情報も残す。
削除後は同じキーを再登録できるため、古いイベントの再取り込みに注意する。

## 未確認事項と責務の境界

- unknown の照合方法は送信経路に依存し、未検証。投稿先で確認するまでは自動再送しない。
- SQLite の一意制約で同時登録を 1 件にできても、外部投稿と台帳更新の間に停止する可能性がある。二重投稿の完全な防止は保証できない。
- 解消判定は台帳の責務外。取得エラーや部分取得を解消とみなさず、不完全な観測を observe に渡さない。破棄は利用側が明示的に指示する。

テストはリポジトリのルートから `python -m unittest discover -s tools/notify-ledger/test` で実行する。
