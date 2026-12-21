### skill-installer: --audit-mcp の Windows パス表示を修正

- `C:\Program Files\nodejs\node.exe` のように空白を含むパスで、フォルダ名の一部ではなく実行ファイル名（`node.exe`）を表示するようにした。引用符で囲んだパスにも対応。
- 読み取れなかった設定ファイルを「対象ファイル」の数に含めないようにした。
