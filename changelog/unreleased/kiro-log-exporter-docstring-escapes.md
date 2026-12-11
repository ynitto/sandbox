### kiro-log-exporter: 起動時の SyntaxWarning を消す

- Windows のパスを書いた説明文の `\.` や `\<` が不正なエスケープとして警告されていた。説明文を raw 文字列にし、`\\wsl$\<distro>\...` も書いたとおりに表示されるようにした。
