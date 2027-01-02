### goalie: 結果・承認待ち・滞留の JSON に元の依頼を写す

- 同期フォルダに出す `*.result.json`・`*.approval.json`・`*.stuck.json` に、元の依頼 JSON の全項目を `request` として入れる。Power Automate は原本を読み直さずに元の投稿へ返信できる。
- 依頼の内容は受付時に提出台帳へ控える。この版より前に受け付けた依頼には付かない。
