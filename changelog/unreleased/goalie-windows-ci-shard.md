### Goalie の Windows CI を5分割してタイムアウトを解消

- 合成 E2E 拡充後、Windows の goalie 単体テストが20分のジョブ上限で打ち切られていたため、全テストをテスト単位で5つのジョブへラウンドロビン分割する。重い setup_wizard / personal_ops のテストも各ジョブへ均等に散り、将来追加されるテストも自動でどれか1つのジョブに入る。
- 分割で消えた stdout の UTF-8 化の副作用により、cp1252 の Windows ランナーで日本語 print が落ちるようになったため、単体テストのステップだけ `PYTHONUTF8=1` にする。合成 E2E は従来どおり Windows 既定環境で shard 1 で1回実行する。
