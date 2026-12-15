### goalie の policy simulate・job step を修正

- policy simulate の候補ポリシーで、`1e999` のように無限大に変換される数値を読み込み時に拒否する。
- job step の手順ファイルが破損している場合、`finish --status ok` を通さない（`--status failed` は引き続き許可）。
- job step の4手目の報告途中で中断しても完了済みと誤表示せず、報告を再開できるようにする。

### notify-ledger・skill-installer を修正

- notify-ledger は NaN・無限大の時刻や保持期間を拒否し、期限判定のすり抜けを防ぐ。
- skill-installer は不正な型のロック情報で例外を起こさず、空の ZIP を処理可能なエラーにする。
- skill-installer は取得元にシンボリックリンクがある場合に拒否し、意図しない外部ファイルの読み書きを防ぐ。

### hookpack の Kiro V3 変換を修正

- 空文字・空白のみ・非文字列のフック名、NUL 文字を含むコマンド、Stop 以外のトリガーへの `confirm` 指定を変換時に拒否する。
