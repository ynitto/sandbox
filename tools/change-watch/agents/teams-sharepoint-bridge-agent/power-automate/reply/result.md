# SharePoint の完了ファイルから Teams の親投稿に返信する

固定マシンの経路と、依頼 JSON の `target` で振り先を決めた経路（結果を GitLab に上げないもの）用。GitLab、Outlook、Graph 用の独自アプリは使いません。接続には Teams の対象チャンネルへの返信権限、SharePoint の元依頼・結果の読み取り、送信台帳の作成・更新権限が必要です。Teams 管理者が Workflows を許可していることを確認してください。[Microsoft Teams コネクタ](https://learn.microsoft.com/en-us/connectors/teams/)

以下はフローの組み立て例です。テナントでの動作は未検証です。英字の名前をアクションの内部名に合わせ、テスト時は返信の直前で止めて実行履歴を確認してください。

## 1. 受付のフロー

[依頼ファイル作成手順](../request/flow.md) と [作成式](../request/expressions.md) を使用します。Teams の **When a new channel message is added** は親投稿だけが対象です。対象チーム・チャンネルを固定し、投稿者は既定で運用者本人のユーザー ID と照合します。表示名や依頼 JSON の `author` では判定しません。`author` は表示用です。アプリからの投稿、送信者不明、投稿者 ID の欠落、空本文は終了し、依頼 JSON は作りません。許可する投稿者を本人以外へ広げるのは明示的な判断とし、既定にはしません。専用チャンネルを使い、無関係の投稿も届く場合は受付タグを必須にします。HTML からテキストに変換した本文は 20,000 字までです。

- この例ではチャンネルごとに固有の短い英数字を割り当てます。開発用は `dev`。数字だけの MessageId は文字列のまま保持し、上限は 121 桁とします。RequestId の式を `concat('tm-dev-', outputs('MessageId'))` に変更します。複数の入口で同じ接頭辞を再利用しません。
- SharePoint の専用ライブラリの `inbox` 直下に `<request_id>.json` を作成します。`target` には、固定マシンなら `teams_machines` のキー、それ以外は登録した振り先の名前か `auto` を入れます。原本は返信の照合に使うため上書きせず、再処理期間中は保持します。
- 入口フローの接続だけに原本の書き込みを許可します。結果用の `outbox` は結果の転送元だけに書き込みを許可します。チャンネル参加者には JSON を直接編集させません。

## 2. 結果を受け取るフロー

1. SharePoint リスト `TeamsReplies` を作ります。1 行テキストの `RequestId` に一意制約を付け、`State`、`JobId`、`ReplyId` も用意します。既定の Title が必須なら RequestId を入れます。
2. [SharePoint の When a file is created (properties only)](https://learn.microsoft.com/en-us/connectors/sharepointonline/#when-a-file-is-created-(properties-only)) を専用の `outbox` に設定し、同時実行数を 1 にします。サブフォルダを除外します。拡張子付きファイル名を Compose の `ResultName` に入れ、`tm-dev-` で始まり `.result.json` で終わるものだけ続けます。
3. トリガーの識別子で「ファイル コンテンツの取得」`ReadResult` を実行し、「JSON の解析」`Result` に渡します。コンテンツがバイナリ包装された場合は `json(base64ToString(body('ReadResult')?['$content']))`、文字列なら `json(body('ReadResult'))`、既にオブジェクトならそのまま渡します。[結果スキーマ](result.schema.json) を貼り付けます。
4. Compose `MessageId` を `body('Result')?['teams']?['message_id']` とし、往路と同じ InvalidMessageIdChars で数字のみ、1〜121 桁を確認します。下の条件が真のときだけ、チームとチャンネルを設定値で固定したまま原本を読みます。書き出した回答をパスや URL に使いません。

```text
and(
  equals(body('Result')?['request_id'], concat('tm-dev-', outputs('MessageId'))),
  equals(outputs('ResultName'), concat('tm-dev-', outputs('MessageId'), '.result.json')),
  equals(body('Result')?['teams']?['team_id'], 'TEAM_ID'),
  equals(body('Result')?['teams']?['channel_id'], 'CHANNEL_ID'),
  not(empty(trim(body('Result')?['report']))),
  lessOrEquals(length(body('Result')?['report']), 2000)
)
```

## 3. 原本との照合

結果の `request` には受付時の依頼 JSON の全項目が入ります。元の投稿の情報を使うだけなら `body('Result')?['request']?['text']` のように取り出せ、原本の読み込みは要りません。この節は、書き出しの後に改変されていないかを SharePoint の原本で確かめる場合の手順です。省くときは、次の節の `outputs('Request')` を `body('Result')?['request']` に読み替えます。

「パスによるファイル コンテンツの取得」`ReadRequest` で次のパスを読みます。ライブラリとフォルダのパスは環境に合わせます。

```text
concat('/Shared Documents/TeamsBridge/inbox/tm-dev-', outputs('MessageId'), '.json')
```

ReadResult と同様に JSON オブジェクトへ変換し、Compose `Request` に入れます。下の式が偽、読み込み失敗、形式違反、長すぎる回答の場合は送信を保留し、運用担当者が確認します。

```text
and(
  equals(outputs('Request')?['request_id'], body('Result')?['request_id']),
  equals(outputs('Request')?['team_id'], body('Result')?['teams']?['team_id']),
  equals(outputs('Request')?['channel_id'], body('Result')?['teams']?['channel_id']),
  equals(outputs('Request')?['message_id'], outputs('MessageId'))
)
```

## 4. 一意な送信枠を取り、スレッドに返信する

1. `TeamsReplies` に RequestId、JobId、State = `pending` で「項目の作成」。**作成成功時だけ**送信します。一意制約の競合では再送せず既存状態を確認します。ほかの作成エラーでも送信しません。
2. Teams **Reply with a message in a channel** を選び、接続で許可された投稿者、固定チーム、固定チャンネル、親メッセージ ID に `outputs('Request')?['message_id']` を指定します。返信アクションの再試行ポリシーを「なし」にします。HTML の本文には次の式で作った値を入れます。失敗時は固定文にし、モデルの出力を HTML として解釈させません。

```text
concat(
  '<p>',
  if(equals(body('Result')?['status'], 'ok'),
     replace(replace(replace(replace(body('Result')?['report'], '&', '&amp;'), '<', '&lt;'), '>', '&gt;'), decodeUriComponent('%0A'), '<br>'),
     '処理できませんでした。運用担当者にお問い合わせください。'),
  '</p><p>受付番号 ', body('Result')?['request_id'], '</p>'
)
```

3. 成功時は作成した項目の ID で State を `sent` にし、返ったメッセージ ID を ReplyId に記録します。タイムアウトや更新失敗では `pending` を保持します。元スレッドの受付番号を検索し、返信済みなら記録を補い、未送信を確認できたときだけ枠を解除して失敗した実行を再送信します。結果ファイルを削除しても goalie が再生成する場合があります。

最初は送信を無効にして誤ったチャンネル、原本なし、同じ結果の再取り込みを試します。次にテストチャンネルで実際の親投稿に 1 回だけ返信され、受付フローが再起動しないことを確認します。回答が公開可能かをマシンだけで判定できない場合は、項目作成の前に承認を置きます。
