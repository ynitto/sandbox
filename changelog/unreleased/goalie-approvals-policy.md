### tools/goalie: 返信経路の承認ポリシー

- `policy.json` の `approvals.reply_auto_send_channels` に列挙した経路で、パターンの権限に応じて返信を自動送信する。既定は GitLab のみ。ポリシー外の経路では人に確認し、`approval-report` に件数・分岐・経路を表示する。
