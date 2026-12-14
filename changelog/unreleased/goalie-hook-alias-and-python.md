### goalie 書き込みフックの判定漏れと change-watch の起動 Python を修正

- ワークスペースをリンク経由のパス（macOS の `/var` など）で指定したとき、担当外の仕事にあるリンク自体への書き込みを止めるようにしました。
- 初期設定ウィザードが入れる change-watch は、ウィザードを実行した Python で起動します。`PATH` の `python3` が古い環境でも動きます。既に入れてある change-watch は変更しません。
