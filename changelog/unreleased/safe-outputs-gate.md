### software-factory の safe-outputs ゲート

- `factory.json` で Issue・MR コメントと push の宛先を宣言できる。既定は無効。有効時は未宣言の書き込みを送信前に止め、終了コード 5 とジャーナルの `safe_output_pending` で確認を促す。
- factory の送信直前の操作を固定ルールで照合する。実行ログの安全性評価と併用できる。Copilot アプリ内のコマンドは goalie から送信前に検査できないため、配線は factory に限定した。
- 実 GitLab、Copilot アプリ、Dagu での動作は未検証。
