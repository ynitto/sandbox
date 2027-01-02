# install_external.py

外部スキルと外部ツールを **GitHub Copilot** と **Kiro** 向けにホームへ入れる・更新するスクリプト。
sandbox の `install.py` の外部ツール部分を単体にしたもの（headroom・aider・diagram-design・codegraph は外し、drawio を追加）。
MCP サーバーは入れない（設定ファイルは `--audit-mcp` の読み取り点検以外では触らない）。
Windows / Mac / Linux（WSL 含む）、Python 3.9 以上、標準ライブラリだけで動く。

## 使い方

```bash
python install_external.py                  # Copilot と Kiro の両方へ入れる・更新する（再実行で最新へ）
python install_external.py --agent kiro --only drawio obsidian   # 絞り込み（obsidian で公式7スキル）。--dry-run で確認だけ、--list で一覧
```

| 名前 | 種類 | Copilot | Kiro |
|---|---|---|---|
| caveman / yomiyasu / drawio | スキル | `~/.copilot/skills/` | `~/.kiro/skills/` |
| Obsidian 公式（obsidian-markdown / obsidian-bases / json-canvas / obsidian-cli / obsidian-headless / defuddle / knap） | スキル | 同上 | 同上 |
| playwright-cli | npm + スキル | 同上 | 同上 |
| graphify | PyPI + スキル | `graphify install --platform copilot` | `--platform kiro` |
| rtk | CLI | hook（`rtk init -g --copilot`） | `~/.kiro/steering/rtk.md` |
| ponytail | plugin / steering | Copilot CLI の plugin | `~/.kiro/steering/ponytail.md` |

- `--keep-extra-files` を付けると、スキルのコピー時に配置先だけにあるファイルを残します。配布物と同名のファイルは更新します。外部 CLI が直接配置する graphify はその CLI の動作に従います。
- `--keep-extra-files` で Obsidian 公式スキルを更新すると、固定版（`9c9560a`）の未編集の出典メモ `SOURCE.md` が残っている場合は公式版を再配置し、古いメモを削除します。追記したメモは残します。
- 更新: 導入済みで最新ならスキップ。スキルは配布元の先頭コミットを `<ホーム>/.copilot|.kiro/external-skills.lock.json` に記録して比べる。`--force` で入れ直し。
- drawio の PNG/SVG/PDF 書き出しには draw.io Desktop が要る。無ければ案内を出す（`--install-drawio-desktop` で winget / brew / snap から導入）。WSL は Windows 側の draw.io を使う。
- Obsidian 公式スキルは Kiro でも `kiro-cli powers install obsidian` ではなくスキルとして入れる（Copilot と同じ中身を `~/.kiro/skills/` へ）。obsidian-cli は Obsidian デスクトップの CLI、defuddle・knap・obsidian-headless はそれぞれの CLI を使う（このスクリプトでは入れない）。
- 必要なもの: git（無ければ zip で取得）、Node.js（playwright-cli）、uv / pipx / pip のどれか（graphify）。

## 導入済みスキルの外部参照を点検する

```bash
python install_external.py --audit-refs
python install_external.py --audit-refs --agent kiro --only obsidian drawio --skip defuddle
```

既定では Copilot と Kiro の両方で、各ホームの `skills/<スキル名>/` 以下の `*.md` を再帰的に読み取る。
手動で置いたスキルも対象。`--only` と `--skip` にはスキル名やグループ名を指定できる。
ファイルの変更、コマンドの実行、ネットワーク通信は行わない。

バッククォートまたはチルダを3個以上並べたフェンス付きコードブロック内だけを調べる。
誤検知を避けるため、文章とインラインコードは対象外。シェルの簡易解析なので、変数展開や複雑なオプションを含む例では見落としや誤検知があり得る。

監査の限界

- Docker は `latest` 以外のタグを `pinned` と判定する。`stable` や `edge` など、参照先が変わるタグも含む。
- `yarn`、`pnpm`、`bun`、`go install`、`uv add`、`pip install -r` で指定したファイルの中身、シェルにパイプしない `curl` / `wget` は対象外。

参照ごとに分類、コマンド、対象、スキル名、`skills/` からの相対パスと行番号（継続行は先頭行）を表示し、最後に件数を集計する。

- 終了コード `0` はすべて版固定（`pinned`）、または参照なし。スキル置き場がない場合もその旨を表示して次へ進む。
- 終了コード `1` は版未固定（`unpinned`）または固定されていない URL 直指定（`url`）が1件以上。

分類は記述形式に基づく。レジストリ上の実在や所有者は確認しないため、未登録の名前かどうか、所有者が替わったかどうかは分からない。
版固定でも安全性を保証するものではない。

## 導入済みスキルの中身を点検する

```sh
python install_external.py --audit-skills
python install_external.py --audit-skills --agent kiro --only custom
python install_external.py --audit-skills --agent copilot --skip custom
```

Copilot / Kiro の手動配置分も含め、各スキル直下の `SKILL.md` を frontmatter やコードブロックも含めて行単位で点検する。`hidden-unicode` だけは `references/` などスキル内のほかの `.md` も点検する。ファイルの変更、コマンド実行、通信は行わず、シンボリックリンクはたどらない。

- `install-time-exec` は導入直後の実行やダウンロードして実行するよう促す日英の指示。
- `suspicious-source` は `surge.sh` や `/.well-known/skills/` への言及。
- `bundled-exec` は同梱のスクリプト・実行ファイルの拡張子、隠しファイル・フォルダ、`node_modules`。名前だけを再帰的に調べ、隠しフォルダと `node_modules` は配下を調べず各1件とする。
- `script-candidate` は、`SKILL.md` に計算・集計・合計・件数・日付の差・calculate・total・count などの語があり、かつスキル内に `scripts/` も実行ファイルも無いときの目印。スキルごとに最初の該当行1件だけを出す。`script-candidate` は、決まった計算を AI に暗算させていないか見直す目印であり、スクリプト化すべきという判定ではない。
- `hidden-unicode` は画面に見えない Unicode タグ文字（U+E0000〜U+E007F）や、表示の向きだけを入れ替えて本文と見た目を食い違わせる制御文字（U+202A〜U+202E、U+2066〜U+2069）で指示を埋める手口の目印。国旗絵文字のタグ列（例: subdivision flag）や、アラビア語・ヘブライ語を混ぜた文のような正当な使用もありうる。スキル内の `.md` 全体で最初の該当行1件だけを出し、その行の該当文字数を種類ごとに添える。本文は表示しない。ゼロ幅接合子、ソフトハイフン、向きの印（U+200E、U+200F）など他の不可視文字は対象にしない。

検出箇所は分類、スキル名、相対パス、該当行番号（本文の検出時）のみを表示する。`hidden-unicode` は該当文字数も添える。`install-time-exec` / `suspicious-source` / `bundled-exec` / `hidden-unicode` が1件以上なら終了コード1、それらが無ければ0。`script-candidate` は総数の行に別枠で件数を添え、終了コードには含めない。

ランキングや監査バッジは安全の証拠にならない。正当なスキルにもスクリプトの同梱はあり、検出は目視確認の入口であって悪性判定ではない。パターンに合わない表現や複数行に分かれた指示は見落とすことがある。

## MCP 設定を点検する

```bash
python install_external.py --audit-mcp
python install_external.py --audit-mcp --mcp-config .mcp.json --mcp-config .vscode/mcp.json
```

既定ではカレントディレクトリの `.mcp.json`、`~/.claude.json`、`~/.copilot/mcp-config.json`、`~/.kiro/settings/mcp.json` のうち存在するものを読む。`--mcp-config` を指定すると指定ファイルだけを読む。
外部通信や書き込みは行わない。サーバー名、コマンドのファイル名または URL のホスト名、有効・無効を表示し、`env`・`args`・`headers` や URL のユーザー情報・パス・クエリは表示しない。

有効なサーバーがあり、どの対象にも `disableDirectMcpSkills` がなければ終了コードは 1。指定ファイルの不存在や読み取り・JSON 解析の失敗も 1。それ以外は 0。
明示的な選択と既定任せの状態を区別するため、`false` の明示も設定あり（終了コード 0）とする。真偽値以外は型名だけを表示し、設定ありと数える。

実機の Copilot / Kiro / Claude Code の設定ファイルでの読み取りは未検証。各ツールの一般的な形式（`mcpServers` / `servers`）を前提とし、`projects` 配下の各プロジェクトの `mcpServers` も点検する。

## Kiro への流用

Kiro は Copilot / Claude Code と同じ Agent Skills 形式（`SKILL.md`）を `~/.kiro/skills/` から読む（[Kiro docs](https://kiro.dev/docs/skills/)）。
なので Copilot 向けスキルはそのまま Kiro にも入れ、Kiro の決まりに合わせて次だけ直す。

- `name` をフォルダ名に合わせる、`description` は 1024 文字まで
- Kiro が挙げていない項目（`allowed-tools` など）は `metadata` の下へ移す
- `${CLAUDE_SKILL_DIR}` は Copilot / Kiro では展開されないので、スキルの実パスへ置き換える

スキルの仕組みを持たない rtk・ponytail は、Kiro では steering（常に読む指示）として入れる。
一覧に足すときは `REPO_SKILLS`（公開リポジトリのフォルダ）へ 1 行追加する。

## テスト

```bash
python -m unittest discover -s test -v   # Windows / Mac のパス処理は差し替えで確認
```
