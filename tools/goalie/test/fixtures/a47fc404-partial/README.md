# 旧版で2範囲を確認した台帳（合成入力、固定 fixture）

生成版: `a47fc404732291e7678f4a10908e7818daf25542`。この台帳は旧形式互換性の証拠であり、現行形式に合わせて更新しない。

生成手順（旧版の tools/goalie で PYTHONPATH=.:test）:

- 一時フォルダ内に hub/inbox/vault を用意。today_pilot は enabled/private_hub/prepare_candidates/write_vault/copilot_dispatch=true、sources=["teams"]、posts.public は inbox、posts.private=[]、posts.sources=posts_fixtures.SHARED_SOURCES。hub/.goalie/obsidian.json は vault のパス。
- 判定時刻 `2026-12-21T00:00:00+00:00`。posts_fixtures.post_file で a.md (id=a, title=a, scope=A) と b.md (id=b, title=b, scope=B) を生成（posted_at と updated_at は判定時刻、他の項目は fixture の既定）。
- Pilot.prepare() → a/b の2件を確認 → Pilot.collect() に work_id と空 proposals を渡す。生成した catalog.json をそのまま固定。
- 次に main `36f9f20`（#1481 マージ済み、今回修正前）へ切替。b.md を一時退避し、lateB.md (id=lateB, title=lateB, scope=B, posted_at=2026-10-29T23:00:00-07:00, updated_at=判定時刻) を追加。prepare() が no_new_items であることを確認。SQLite の initial_scopes / initial_items / reviewed_items / history_recheck_scopes の実際の行を SQL として抽出し state-after-1481.sql に固定。テストの他テーブルは現行構造で空にする。

期待: 部分照合で未照合の B の確認済みIDが失われず、b.md が戻るまでの保留を通知し、戻った時に lateB のみが一度候補化する。A/Bの確認済み版・新規Cの通常初回履歴は再候補化しない。既に誤分類された台帳でも回復する。実ユーザーデータは一切使用していない。
