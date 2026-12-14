### goalie doctor にテストイベントの経路追跡を追加

- `goalie.py doctor --dir <ハブ> --trace-test-event [request_id]` で、ウィザードのダミー依頼（既定 `setup-wizard-test`）が同期 inbox・受付記録（`submitted.json` / `invalid.jsonl`）・ハブの受け箱（pending〜results）・outbox の `result.json` のどこまで進んだかを、ファイルの有無と更新時刻を根拠に表示する。
- Dagu の `agent-cycle.yaml` のパス・コマンドの整合、change-watch の最終更新時刻、Copilot 自動実行プロンプトの向き先（ハブと `runner.py`）もあわせて確認し、確認できた最後の段階・止まった場所・次に直すべき 1 点を出す。
- `target` が未設定のダミー依頼（result モードの宛先が無いままウィザードで投入した場合）は受付で様式違反になるため、段階 1 で異常として示す。
- Copilot アプリの自動実行の登録・履歴、Dagu スケジューラの稼働、OneDrive の保持設定は「未確認」として確かめる内容を列挙する。読み取りのみで、依頼・報告の本文とトークンらしき値は出力しない。
