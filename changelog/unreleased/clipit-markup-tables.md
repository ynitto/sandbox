### ClipIt: Markdown・AsciiDoc の表と Excel の表を相互に変換
- Markdown の表や AsciiDoc の表（`|===`、`,===`、`:===`）をコピーすると表として読み取り、「変換」の「TSV（表計算向け）」で Excel にそのまま貼り付けられる。エスケープや `<br>` は元の文字・改行に戻し、セル結合は結合先を空欄にする。表の集計や JSON Lines にも使える。
- 「変換」に「AsciiDoc表」を追加。Excel からコピーした表を AsciiDoc の表としてコピーできる（Markdown 表は従来どおり）。
