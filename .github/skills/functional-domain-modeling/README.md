# functional-domain-modeling

このフォルダを対象リポジトリの `.agents/skills/functional-domain-modeling/` に置く。個人用なら `~/.agents/skills/functional-domain-modeling/` に置く。Codex で対象プロジェクトを開き、次のように依頼する。

> $functional-domain-modeling Python の経費申請で、申請中だけ取り下げられるように実装して。既存 API の形式を保って。

> $functional-domain-modeling TypeScript の注文モデルをレビューして。発送済みなのに追跡番号がない状態を作れる箇所を調べて。

[スキル本体](SKILL.md)と両言語の作例を同梱。作例は申請者が不変で、承認済みから申請中に戻らない前提。認証済み利用者と検証済み DB 行を外側から渡す。競合は条件付き更新の成否をテスト用の保存関数で再現する。実 DB の更新処理は含まない。

## 作例の検証

このフォルダで実行する。Python 3.11 以上、mypy、TypeScript 5 以上、Node.js を使用する。スキル自体にインストール作業やスクリプトの実行は不要。

```sh
python3 -m mypy --strict examples/approval.py examples/test_approval.py
python3 examples/test_approval.py
out=$(mktemp -d)
tsc --strict --target es2022 --module commonjs --outDir "$out" examples/approval.ts examples/approval.test.ts
node "$out/approval.test.js"
```
