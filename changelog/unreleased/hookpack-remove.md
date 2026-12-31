### hookpack: goalie に統合済みのため削除しました

- `tools/hookpack/` を削除しました。旧フックの入口（`hook_dispatch.py`）と、Kiro V3・Agent Plugins 1.1 向けの定義変換アダプタも無くなります。
- 作法フックは goalie のフック（`goalie policy hook`）をそのまま使えます。`hook_dispatch.py` を指す古いフック設定や `hookpack-discipline` プラグインが残っている場合は、`goalie system hooks --dir <フォルダ>` で切り替えて無効にしてください。
- 既存の状態フォルダ（`hookpack` という名前のものを含む）と `HOOKPACK_HOME` は、これまでどおり引き継ぎます。状態フォルダは消さないでください。
- 作法フックのテストと、確認項目（E1〜E5）の説明は goalie に移しました。
