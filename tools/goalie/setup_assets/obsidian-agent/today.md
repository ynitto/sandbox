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

## 確認待ち

![[agent/events.base#確認待ち]]

> [!example]- 進行中と相手待ち
> ![[agent/events.base#エージェントの番]]
> ![[agent/events.base#相手待ち]]
> [[agent/requests.base|依頼]] ・ [[agent/threads.base|スレッド]] ・ [[agent/events.base#番ボード|番ボード]]

> [!calendar]- 今週の期限
> ```tasks
> not done
> path includes agent/
> due before in 7 days
> sort by due
> ```

[[agent/events/判断不要|判断不要の一覧]] ・ [[agent/events.base#新着|新着]] ・ [[agent/events.base|全件]] ・ [[agent/ideas.base|提案]] ・ [[agent/events.base#計測|計測]]
