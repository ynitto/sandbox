### goalie: 初期設定を `goalie system setup` に統合

- 初期設定ウィザードを `goalie system setup` で起動するようにした。`system doctor` と `system drift` は調べるだけ、直す操作は `system setup` に分け、診断の対処欄も新しいコマンドを案内する。
- 配置した goalie からも設定を最後まで変更できるようにした。ツールとスキルの導入・更新は `install.py` で行う。
- 定期実行の雛形も配置するようにし、配置した goalie の `system drift` が雛形を読めずに失敗する問題を直した。
- エージェントのツールから `goalie system setup` を実行できないようにした。
- 開始メニューの「ファイルを変えずに確認する」を「設定で変わる内容を見る（変更なし）」に改めた。
