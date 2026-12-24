### changelog-collect: BOM の付いたフラグメントを二重に取り込まないようにする

- Windows のエディタや PowerShell で作ったフラグメントの先頭に BOM があると、見出しの重複を見落として二重に取り込み、`CHANGELOG.md` の途中にも BOM が残っていた。フラグメントと `CHANGELOG.md` を BOM を外して読み込むようにした。
