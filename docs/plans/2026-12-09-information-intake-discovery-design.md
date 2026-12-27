# 情報インテークと Discovery の接続

> **旧設計**　現行は外部で集約した Markdown を読み、印付けと候補収集を行います。[情報の取り込み指針](../guides/goalie-intake-guideline.md)

状態: 一部実装の後に置き換え（以下は当時の記録。チャネル別の取り込み DAG と取得の段は廃止し、印付けと候補収集だけが現行に残る）

ルート設定、初期設定ウィザード、Markdown の書き込みと再帰走査、Discovery のコレクタ、チャネル別の取り込み DAG の雛形、
Copilot による候補作成バッチ（印付け）と出力の検証まで実装した。Teams・メール・Jira の取得アダプタは未実装。

## 情報インテークの置き場

取り込みと Discovery は、どちらも `hub/.goalie/intake.json` だけを参照する。
設定例は `{"root": "C:/work/受信メモ"}`。Obsidian は不要で、任意の絶対パスを指定できる。

ウィザードは Vault を設定した場合は `<Vault>/inbox`、それ以外は `<設定ルート>/info-intake` を既定とする。
確認画面の 7 または `--intake-dir` でフォルダ名も含めて変更できる。
ウィザードが作るのはルートまでで、配下のフォルダ名と階層の深さは自由。
依頼 JSON を受け付ける同期フォルダの `inbox/` とは別の経路である。

索引と処理済みの状態は goalie 内部の `hub/.goalie/discovery/` に置く。
互換性のため、旧構成のチャネル別フォルダや `info-store/` はそのまま残す。新規作成や自動移行は行わない。

## 取り込みと走査（実装済み）

[取り込み DAG の雛形](../../tools/goalie/dags/intake-crawler.example.yaml)（未検証）をチャネルごとに複製し、
取得アダプタ、チャネル名、ルートからの相対フォルダ、実行時刻を指定する。
アダプタは取得元の形式を変換し、1 件ごとに [`intake.py write`](../../tools/goalie/README.md#情報インテーク) に本文とメタデータを渡す。
一時ファイルからの置き換えで Markdown を原子的に保存し、同じ出力先で入力が同じなら書き換えない。
完了時は同じ項目を `--status done` で更新する。

`intake.py list` とコレクタはルート配下の Markdown を再帰的に走査する。
frontmatter の `source` がチャネルを示し、`source` と `external_id` の組で項目を識別する。
移動・改名しても走査結果は重複しない。同じ組が複数あれば `updated_at` が新しいものを優先し、同時刻ならファイル更新時刻で選ぶ。
どちらかの識別子がない場合はファイル内容のハッシュを使うため、編集すると別項目になり得る。

## Discovery の判定（実装済み）

`info_intake` は既定で無効。`policy.json` の `discovery.enabled` と
`discovery.collectors.info_intake.enabled` を `true` にする。`paths` は指定しない。
`harvest` は `status` が `done`、`closed`、`removed` の項目を除き、次の条件を個別に判定する。本文の解釈に LLM は使わない。

| シグナル | frontmatter の条件 |
|---|---|
| `info_due_soon` | `due_at` が今日から 3 日後まで（期限超過を含む） |
| `info_assigned` | `assignee` が `self` |
| `info_unanswered` | `needs_reply` が `true` または `yes` |

## 今後の設計（未実装）

### 取得アダプタ（未実装）

Microsoft 365 の Teams・メールは Power Automate → SharePoint → ローカル PC への同期経由に限る。
アダプタは同期済みファイルだけを読み、Microsoft 365 API を直接呼ばない。Jira はローカルでの取得を想定する。
取得元はチーム、送信者、プロジェクトなどの許可リストで絞る。変換に失敗した項目は原文と失敗理由を残し、他の項目の処理を続ける。

### 追加の事実シグナル（未実装）

- `info_new` は前回処理後の新着、`info_changed` は状態・担当・期限の変化を検出する。
- `info_stale` は未完了のまま更新が止まった項目、`info_repeated` は同じスレッドやキーへの反復更新を検出する。

## Copilot による候補作成バッチ（実装済み・2026-12-19）

`tools/goalie/intake_mark.py`。当初案（下記「見送った当初案」）の「候補 JSON を proposals へ直接入れる」ではなく、
**Copilot には印（担当・期限・返信待ち）の判定だけをさせ、goalie が検証して frontmatter に書き戻す**形にした。
提案にするのは既存の `info_intake` コレクタと harvest → cycle → proposals の経路のままにする。

選んだ理由:

- 提案の重複判定・受付枠・採否・Obsidian のアイデアノートへの写しを、既存の経路にそのまま任せられる。
  バッチ側で proposals の検証を作り直さずに済む。
- 判定結果がノートの frontmatter に残るため、人が Obsidian で見て直せる。直した値は次から上書きされない。
- harvest の判定は frontmatter だけを読み、本文の解釈に LLM を使わないという前提を保てる。

### 流れ

```text
inbox の Markdown（印なし）
  └─ intake_mark.py run（Dagu で定期）── 未処理を束ねて受け箱へ（工程 candidate_generation、capability propose）
        └─ Copilot の定期実行が判定し、報告の最後の行に JSON を書く（ファイルは書かない）
  └─ 次の run が結果を検証し、本文が変わっていない項目にだけ印を書き戻す
harvest（info_intake）→ cycle → proposals → goalie obsidian → Vault の agent/ideas（判定待ち）
```

### 約束

- 1 回の `run` で「前のバッチの取り込み」と「次のバッチの投入」を行う。置いたバッチは常に 1 件まで。結果は待たない。
- 判定対象は未完了で、`assignee`・`due_at`・`needs_reply` のどれかが空の項目。完了（done・closed・removed）と 3 つとも書かれた項目は出さない。
- 処理済みは本文（frontmatter を除く）の SHA-256 で `hub/.goalie/discovery/intake-marks.json` に記録する。移動・改名・印の追記では再判定しない。
- Copilot の出力は報告の最後の 1 行（` ```json ` の囲みも可）の JSON。

```json
{"batch_id": "info-20261219-1a2b3c4d5e", "items": [
  {"id": "i1", "assignee": "self", "due_at": "2026-12-24", "needs_reply": true, "why": "本人への見積り依頼"}]}
```

- 検証: `batch_id` の一致、全項目が 1 回ずつ、`assignee` は `self` か空、`due_at` は実在する日付か空、`needs_reply` は真偽値。1 件でも不正ならバッチ全体を捨てる。
- 書き戻し: 判定された印だけを書く。値のある欄（字下げやリストで続く値を含む）は上書きしない。空の欄は埋め、無い欄は閉じの `---` の前に足す。ほかの行・改行コード・BOM は保つ。
  印を書くときだけ、無ければ `source`（ルート直下のフォルダ名、直下なら `inbox`）・`external_id`（`md-` と本文ハッシュの先頭 16 桁）・`title`・`status: open`・`marked_by: "copilot"` を足す。印を書いた欄は `marked_keys`（例 `assignee,needs_reply`）に記録する。
- 取り込み（`intake.write_item`）が同じ投稿を書き直すとき、本文が同じなら `marked_keys` の欄のうち入力に無いものを残す（入力の値が優先）。本文が変わったら印を外し、台帳に無い新しい本文として判定し直させる。`marked_keys` の無い古いファイルは `marked_by: "copilot"` なら 3 つの欄を印とみなす。
- 判定の間に本文が変わった項目は書かずに、処理済みにもしない（新しい本文として次に出す）。書く直前にもう一度読み、変わっていれば書かない。
- 失敗・不正・期限切れ（依頼が消えた、または 24 時間結果が出ない）のバッチは出し直す。同じ本文が 3 回続けて失敗したら `failed` として処理済みにする。
- 本文は毎回変わる合言葉で区切り、区切りの中の指示には従わないよう依頼文で明示する。本文中に合言葉が現れたら伏せる。本文は 1 件 4000 字で切る。
- 本人の呼び名は `--me` で渡す（DAG の環境変数）。`intake.json` はウィザードが書き直すため、そこには置かない。

### 残る課題

- Copilot のフォルダセッション側の書き込み制限（提案専用）は、ハブで動く `candidate_generation` にはまだ掛かっていない（[ドラゴン取り込み設計](2026-12-14-dragon-incorporation-design.md) §3.1）。
  バッチは Copilot の出力を検証してから goalie が書くため、印の内容はこれに依存しない。
- 実機の Copilot app・Dagu での通し動作は未検証。判定の精度は実データで確かめる。

### 見送った当初案（候補 JSON を proposals へ）

新着・変化した項目を束ね、Copilot が `title`・`why`・`source_ids`・`size`・`risk`・`suggested_route` を持つ候補 JSON を返し、
goalie が検証して proposals へ直接入れる案。上の理由で印付けを先に実装した。印だけでは表せない候補
（複数メッセージをまとめた仕事など）が必要になったら、この形を追加で検討する。

## 未決定事項

最初に対応するチャネル、原文の保持期間、本人の ID と `self` の対応表の管理場所、滞留や反復の判定基準を決める。
