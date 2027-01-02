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

![[agent/requests.base#確認待ち]]
![[agent/threads.base#確認待ち]]

> [!example]- 進行中
> ![[agent/requests.base#エージェントの番]]
> ![[agent/threads.base#エージェントの番]]

> [!calendar]- 今週の期限
> ```tasks
> not done
> path includes agent/
> due before in 7 days
> sort by due
> ```

[[agent/requests.base|依頼]] ・ [[agent/threads.base|スレッド]] ・ [[agent/ideas.base|提案]]
