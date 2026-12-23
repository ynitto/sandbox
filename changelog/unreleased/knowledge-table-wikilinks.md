### wiki-use / obsidian-use / goalie: 表の中のリンク `[[題\|表示名]]` を正しく読む
- Obsidian の表では区切りを `\|` と書くが、この形のリンクを読み落としたり、題を取り違えたりしていた。wiki-use の lint が登録済みのページを「孤立ページ」と警告し、`--fix` で index.md に重ねて追加する、リンク切れを見逃す、といった誤りを直した。
- ナレッジストアの `links`（ltm-use・wiki-use・obsidian-use・moltbook-use 共通）と obsidian-use の `links`・`lint` も同じ形を読む。
- wiki-use の移行で、表の中のリンクも新しい題に書き換える（`\|` はそのまま残す）。
- goalie の候補探しも、表の中のリンクを被リンクとして数える。
