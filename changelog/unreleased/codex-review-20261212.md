### goalie・ClipIt の診断・期限検知・Markdown 出力を修正

- goalie の doctor が DAG の環境変数を展開した後に Python スクリプトの存在と読み取り権限を確認し、detect-stuck が不正な通知 ID のファイルをスキップして解消済み通知の削除を続ける。
- goalie の期限予防検知が極端に長いリード日数でも止まらず、引き渡し済みの依頼への失敗通知で待ち行列を進めない。
- ClipIt の Markdown テーブルコピーで列名の記号をエスケープする。
