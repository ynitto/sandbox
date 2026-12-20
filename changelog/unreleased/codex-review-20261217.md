### ClipIt・notify-ledger・goalie を修正

- ClipIt は macOS の `.app` をプログラムとして扱い、既存履歴からも直接開かない。ファイル一覧では NUL を含む不正な URI だけを飛ばす。
- notify-ledger の `status` は未解決レコードの登録時刻に文字列や無限大が混ざっている場合、誤った集計を返さずエラーを報告する。
- goalie はリンク先の feed-inbox を読み込まず、深すぎる JSON や UTF-8 に変換できない通知を飛ばして後続の同期を続ける。
