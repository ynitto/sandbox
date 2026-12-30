### goalie: 導入・更新を `install.py` に分離

- `python tools/goalie/install.py` を追加。goalie・change-watch・Teams 依頼の受付・スキルの導入と更新をまとめて行い、初回は続けて `goalie system setup` を開く。同じリポジトリからの更新では、前回の設定のまま定期実行の設定やプロンプトを作り直す。
- 導入済みの change-watch と Teams 依頼の受付も更新するようにした。これまでは既存のものを再利用し、再実行しても新しくならなかった。
- `goalie system setup` は設定だけを行う。外部スキルとリポジトリ内スキルの選択は `install.py` の画面に移し、選択を次回も使うようにした。
- 自動更新は、取得、導入、設定の作り直しの順に行う。`goalie system setup` がある版からは、そのまま更新できる。
- `skill-selector` を、業務係を使わない場合も入れるようにした。
- エージェントのツールから goalie の `install.py` を実行できないようにした。
- 「設定で変わる内容を見る」が、まだ設定していないハブに受け箱のフォルダを作ることがある問題を直した。
