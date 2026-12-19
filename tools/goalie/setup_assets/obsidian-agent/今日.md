```meta-bind-button
label: 依頼を書く
style: primary
actions:
  - type: command
    command: quickadd:choice:goalie-request
```

```meta-bind-button
label: スレッドを始める
style: default
actions:
  - type: command
    command: quickadd:choice:goalie-thread
```

QuickAdd が無いとボタンは効きません（templates/ のノートを複製して作れます）。

## あなたの番

[[agent/feed.base#番ボード|番ボード]]・[[agent/ideas.base|アイデアの一覧]]

![[agent/feed.base#あなたの番]]

## 未読の出来事（方向性あり）

[[agent/feed.base|フィードの一覧]]・[[agent/feed.base#提案を作っている|提案を作っている]]・[[agent/feed.base#提案ができた|提案ができた]]（方向性の無い出来事は一覧の「出来事」にだけ並ぶ）

![[agent/feed.base#方向性あり]]

![[agent/feed.base#計測]]

## その他の新着

[[agent/feed.base|フィードの一覧]]

![[agent/feed.base#新着]]

## エージェントの番

[[agent/feed.base|フィードの一覧]]・[[agent/requests.base|依頼の一覧]]・[[agent/threads.base|スレッドの一覧]]

![[agent/feed.base#エージェントの番]]

## 依頼

[[agent/requests.base|依頼の一覧]]（動いている依頼と確認していない結果は上の番に並ぶ）

## 期限

```tasks
not done
path includes agent/
due before in 7 days
sort by due
```
