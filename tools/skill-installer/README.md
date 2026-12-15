# install_external.py

外部スキルと外部ツールを **GitHub Copilot** と **Kiro** 向けにホームへ入れる・更新するスクリプト。
sandbox の `install.py` の外部ツール部分を単体にしたもの（headroom・aider・diagram-design・codegraph は外し、drawio を追加）。
MCP サーバーは入れない（MCP 設定ファイルには触らない）。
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

- 更新: 導入済みで最新ならスキップ。スキルは配布元の先頭コミットを `<ホーム>/.copilot|.kiro/external-skills.lock.json` に記録して比べる。`--force` で入れ直し。
- drawio の PNG/SVG/PDF 書き出しには draw.io Desktop が要る。無ければ案内を出す（`--install-drawio-desktop` で winget / brew / snap から導入）。WSL は Windows 側の draw.io を使う。
- Obsidian 公式スキルは Kiro でも `kiro-cli powers install obsidian` ではなくスキルとして入れる（Copilot と同じ中身を `~/.kiro/skills/` へ）。obsidian-cli は Obsidian デスクトップの CLI、defuddle・knap・obsidian-headless はそれぞれの CLI を使う（このスクリプトでは入れない）。
- 必要なもの: git（無ければ zip で取得）、Node.js（playwright-cli）、uv / pipx / pip のどれか（graphify）。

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
