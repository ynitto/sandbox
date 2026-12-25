# 取得スクリプトの作り方（knowledge-notes）

Teams・メール・会議などの情報を Vault の Wiki に貯め、goalie やほかのエージェントが使えるようにするための手引き。
設計は [取り込み整理の設計](../plans/2026-12-25-goalie-knowledge-intake-design.md)。

> 設計は「薄いB」に変わった。原文の正本は Vault の外の正本ストアにし、Wiki のノートは正本から作る投影にする。
> 今の実装（段階 1）はまだ Wiki のノートへ直接書く形で、書き込み先を正本ストアへ移す直しがこれから入る。
> 取得スクリプトが渡すバッチの形と、この手引きの「期待すること」は変わらない。

## 全体の形

```
取得スクリプト（ソースごと）  →  knowledge-notes（共通）  →  Vault の Wiki  →  goalie・ほかのエージェント
  取得・解析・取り直し           書き込み・検査・記録        スレッドノート        読むだけ
```

- 図: [Obsidian 周りの配線](personal-agent/obsidian-wiring.png)（左下の「外部アダプタ → knowledge-notes → llm-wiki/ → intake」）
- 取得スクリプトはマークダウンを自分で書かない。決まった形の JSON（バッチ）を knowledge-notes に渡すだけ。
- goalie はソースのことを知らない。新しいソースを足しても goalie は直さない。

## 取得スクリプトに期待すること

1. **取得と解析だけをする。** API や書き出しから投稿を読み、バッチ（下記）にする。
2. **取得の直後に渡す。** 生データ（JSON）が次の取得で上書きされる前に `knowledge_notes.py write` を呼ぶ。
3. **受領を確かめてから先へ進む。** 書き込みが成功して受領（JSON）が返ったときだけ、取得位置（次はどこから取るか）を進める。
   失敗したらバッチを残して次の回に送り直す。同じ投稿を何度送っても重複しない。
4. **取得の期間を少し重ねる。** 前回の終わりより少し前から取る。重なった分は投稿の ID と版で吸収される。
5. **失敗したら記録する。** 取得に失敗したら `knowledge_notes.py fail` で理由を残す。goalie が「止まっている」と知らせる。
6. **削除ははっきりしたときだけ送る。** 元で消えたと分かった投稿だけ `operation: delete` にする。取れなかっただけの投稿は送らない。
7. **共有してよいものだけ shared にする。** 迷ったら private。チャット・DM・会議は常に private。

## 設定すること

| 何を | どこで | 例 |
|---|---|---|
| Wiki の場所 | `--wiki`（Vault 内の Wiki の絶対パス。OneDrive の中は不可） | `C:/Vault/llm-wiki` |
| ソースの名前とアカウント | バッチの `source` と `scope`（英数字と `. _ - @`） | `teams` と `contoso` |
| 動く間隔 | `knowledge_notes.py register --interval-min`（間隔の 2 倍を過ぎて成功が無いと知らせる） | `5` |
| 作業フォルダ | 取得位置とスプールの置き場。Vault の外 | `C:/goalie-work/teams` |
| 実行の順番 | Dagu などで「取得 → write」を 1 本の流れにする | 下の例 |

goalie 側の設定は要らない。ウィザードで Wiki の場所を決めてあれば、Wiki に `.knowledge-notes/` ができたときから自動で読む。

## バッチの形（schema `kn/1`）

```json
{
  "schema": "kn/1",
  "adapter": {"name": "teams-fetch", "version": "1"},
  "source": "teams",
  "scope": "contoso",
  "observed_at": "2026-12-25T10:00:00+09:00",
  "range": {"from": "2026-12-25T09:00:00+09:00", "to": "2026-12-25T10:00:00+09:00"},
  "posts": [
    {"message_id": "1712", "thread_id": "1700", "posted_at": "2026-12-25T09:58:00+09:00",
     "author": "山田", "body": "本文", "url": "", "channel": "teams/開発/general",
     "visibility": "private", "operation": "upsert"}
  ]
}
```

| 欄 | 必須 | 意味 |
|---|---|---|
| `message_id` | ○ | 投稿の変わらない ID。編集しても変わらないもの |
| `thread_id` | ○ | どのノートに入るか。チャンネルはスレッド、チャットは「チャット ID＋年月」、会議は開催回、メールは会話 |
| `body` | upsert なら ○ | 原文 |
| `posted_at` | | 投稿日時（タイムゾーン付き）。分からなければ空 |
| `author`・`url`・`channel` | | 書き手・元へのリンク・表示用のチャンネル名 |
| `title` | | 投稿の題（メールの件名・会議名など、1 行）。無ければ goalie が「チャンネル · 時刻 · 書き手」にする |
| `thread_rule` | | `thread_id` をどの決まりで作ったか（例 `subject`・`gitlab`）。通知のように同じ鍵で何度も来るものの見分けに使う |
| `visibility` | | `shared` か `private`（既定 private） |
| `operation` | | `upsert`（既定）か `delete` |

## コマンド

```
python knowledge_notes.py register --wiki W --source teams --scope contoso --interval-min 5
python knowledge_notes.py write    --wiki W --input batch.json      # 受領を JSON で出す。0 で成功、2 で契約違反、3 で版が合わない
python knowledge_notes.py fail     --wiki W --source teams --scope contoso --reason "API が 500"
python knowledge_notes.py status   --wiki W                          # ok・overdue・failing・never
python knowledge_notes.py check    --input batch.json                # 送る前の検査
python knowledge_notes.py check    --wiki W                          # ノートの検査
```

`knowledge_notes.py` は `tools/knowledge-notes/` にある。Vault に書く PC ごとに 1 つ置き、全部の取得スクリプトから同じものを呼ぶ。

## 参照アダプタ

今の Teams・メール・会議の取り込みは、そのまま使える参照アダプタになっている（`tools/knowledge-notes/adapters/`）。
自分の取得スクリプトの最後に呼ぶか、取得のあとに続けて動かす。

```
python adapters/teams.py   --src C:/raw/teams    --wiki C:/Vault/llm-wiki --work C:/goalie-work/teams --scope contoso --interval-min 5
python adapters/mail.py    --src C:/raw/mail     --wiki C:/Vault/llm-wiki --work C:/goalie-work/mail  --scope work    --interval-min 15
python adapters/meeting.py --src C:/raw/meetings --wiki C:/Vault/llm-wiki --work C:/goalie-work/meet  --scope work    --interval-min 60
```

- 共有してよいチャンネルは `--share "teams/開発/*"` のように glob で足す（既定は共有なし）。
- 参照アダプタは goalie の既存の解析を使うので、`tools/goalie/` が隣に要る（段階 2 でこちらへ移す）。

## goalie での見え方

- 新しい投稿・直った投稿だけがフィードの出来事になる。同じ版は二度出ない。別のスレッドへ移っただけの投稿は新着にならない。
- 初めて読むときは、今あるノートを基準として記録するだけで、出来事は出さない。その時刻が移行の時点になる。
- 移行の時点より 2 日以上前の投稿は、あとから過去分をまとめて入れても新着にしない（2 日以内に遅れて届いた投稿は新着にする）。
- 取得スクリプトが間隔を過ぎても届かない・失敗が続く・版が合わないときは、フィードに「取り込みが止まっています」が 1 件出る。直れば消える。

## 新旧の比較（移行の間）

今の goalie の取り込み（ウィザードで設定した Teams・メール・会議のフォルダ）はまだ動いている。
新しい流れを実機で並べて動かすのは、正本ストアへの書き込みと投影の生成ができ、今の inbox を正本ストアへ写したあと（設計の移行の順番 4）。

- 比べる道具は先に入っている。Wiki に `.knowledge-notes/` があると、診断（ウィザードの「診断」か `goalie system doctor`）に「新しい取り込みの比較」が出る。揃っていれば正常、違えば一致・旧だけ・新だけ・違いの数が出る。
- 違いの例は `python knowledge_intake.py --dir <ハブ> compare` で見る。投稿の ID と、違った項目の名前だけを出す（本文は出さない）。
- 比べるのは、移行の時点より後の投稿で、両方の流れにあるソースだけ。同じ投稿は同じ出来事として扱われるので、並べている間にフィードが二重になることはない。
- Windows・実際の Vault・Dagu ではまだ確かめていない。
