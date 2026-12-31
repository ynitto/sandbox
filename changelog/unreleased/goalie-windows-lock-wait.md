### tools/goalie: Windows で「Resource deadlock avoided」と出て止まる不具合を修正

- Windows で、毎分の `goalie run` などがロックを使っている間に「今日」・依頼・設定などのコマンドを打つと、約 10 秒で `[Errno 36] Resource deadlock avoided` になっていた。最大 60 秒待ってから続けるようにした。
- 60 秒待っても空かないときは、ほかの処理が使用中であることとロックファイルの場所を表示して止まるようにした。
