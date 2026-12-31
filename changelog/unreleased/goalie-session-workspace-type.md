### goalie: 作業セッションを宛先フォルダそのもので起こすよう指示します

- 依頼を渡す指示に、`create_session` の `workspace_type` は `branch`（既存のフォルダをそのまま使う）と明記しました。これまでは指定が無く、Copilot が `folder` を渡して `workspace_type must be 'worktree' or 'branch'` で一度失敗することがあり、`worktree` で別フォルダに複製した場所で作業するおそれもありました。
- Git 管理外のフォルダで `branch` が断られたときだけ、指定を省略して起こします。
