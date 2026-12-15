### goalie: 定型業務を Canvas で設計する仕組みの設計書を追加

- Copilot App の Canvas でスイムレーンと工程ごとの AI の設計を詰め、レビューした設計を同じセッションの Chat に渡して statemachine の下書きを作らせる設計を `docs/guides/personal-agent/routine-canvas-design.md` に追加した。上流の拡張を fork し、外部通信を行う機能の削除、レビューを人の画面操作に限ること、保存先を業務係の下へ移すことを定めた。
- Obsidian と重ねるのは PC で腰を据えたときの設計・承認・状態確認だけに限り、待ち状態は Obsidian の提案ノートに集めて見る場所を増やさないことを採用の条件にした。Canvas での登録承認は判定依頼のファイルを goalie が取り込む形とし、Obsidian・Teams で先に判定された場合や古い版への承認は弾く。試行で Obsidian と Chat だけの設計と比べ、明確に勝たなければ採用しない判断の段を設けた。
- パーソナルエージェントの README に設計書への案内を追加した。
