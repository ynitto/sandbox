### hookpack: Kiro V3 変換で不正な定義を分かりやすく止める

- `kiro_v3.py canonical` で `name` や `event` が欠けた定義を、`'event'` とだけ出して止まるのではなく、何番目のどの定義が悪いかを示すエラーにした。
- Kiro では区別できない `name` の重複もエラーにした。
