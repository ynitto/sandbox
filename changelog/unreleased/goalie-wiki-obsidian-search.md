### goalie / wiki-use / obsidian-use: Wiki を Obsidian の検索で探すようにし、速くした

- goalie: 作業前の Wiki 検索が、Wiki を Obsidian に置いていても Obsidian の検索を使わず、知らせずに文字列一致で探していたのを直した。Obsidian を使えなかったときは、報告の検索欄に「Obsidian は使えず文字列一致」と出す。
- wiki-use 1.12.0: Obsidian に置いた Wiki の検索を、2 文字ごとの検索とノートごとのプロセス起動から、種類ごとに 1 回の検索にまとめた。語が多いときの時間切れがなくなる。順位は題・タグ・概要・本文の重みで付ける。
- obsidian-use 1.5.1: Obsidian が見つからないときや応答が空のときに、「0 件」ではなく文字列一致で探し直す。CLI が `PATH` に無くても、既定のインストール先から見つける。文字列一致でも `OR` を使える。
