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

## あなたの番

![[agent/feed.base#あなたの番]]

![[agent/feed.base#方向性あり]]

> [!example]- 進行中と相手待ち
> ![[agent/feed.base#エージェントの番]]
> ![[agent/feed.base#相手待ち]]
> [[agent/requests.base|依頼]] ・ [[agent/threads.base|スレッド]] ・ [[agent/feed.base#番ボード|番ボード]]

> [!calendar]- 今週の期限
> ```tasks
> not done
> path includes agent/
> due before in 7 days
> sort by due
> ```

[[agent/feed.base#新着|新着]] ・ [[agent/feed.base|全件]] ・ [[agent/ideas.base|提案]] ・ [[agent/feed.base#計測|計測]]
