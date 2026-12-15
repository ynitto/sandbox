"""外部スキル・ツール（tools/skill-installer で入れるもの）を、場面に合えば自分から使うよう案内する。

手元に入っているものだけを並べる。何も入っていなければ案内を出さない（依頼の無い回やプロンプトを短く保つ）。
置き場は runner の skill_home（作法フックの profile.json の agent_home、無ければ ~/.copilot）。
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

# (見出し, 名前, 使う場面, 見つけ方)。見つけ方: skill = <置き場>/skills/<名前>/SKILL.md、
# cli = PATH にある、plugin = Copilot の installed-plugins か Kiro の steering にある。
# 同じ見出しの項目は 1 行にまとめる。
TOOLS: tuple[tuple[str, str, str, str], ...] = (
    ("図", "drawio", "構成図・フロー図・シーケンス図。.drawio を作り、要れば PNG/SVG に書き出す", "skill"),
    ("Web 画面", "playwright-cli", "表示の確認・操作の再現・スクリーンショット・E2E の確認", "skill"),
    ("Web ページの取り込み", "defuddle", "本文を Markdown にして読む", "skill"),
    ("全体像の把握", "graphify", "初めてのコードベースや資料の束を知識グラフにして関係をたどる", "skill"),
    ("Obsidian", "obsidian-markdown", "ノート .md の wikilink・callout・frontmatter", "skill"),
    ("Obsidian", "obsidian-bases", ".base の一覧", "skill"),
    ("Obsidian", "json-canvas", ".canvas", "skill"),
    ("Obsidian", "obsidian-cli", "vault の検索・操作。デスクトップ起動中だけ", "skill"),
    ("Obsidian", "obsidian-headless", "Sync・Publish", "skill"),
    ("Obsidian", "knap", "テンプレートと JSON・CSV から一括生成", "skill"),
    ("日本語の推敲", "yomiyasu", "報告・質問・下書き・文書を出す前に読みやすく直す", "skill"),
    ("短い作業メモ", "caveman", "作業メモ・途中経過だけ。利用者向けの文には使わない", "skill"),
    ("コマンド出力", "rtk", "テスト・ビルド・git log など出力の長いコマンドに rtk を前置する", "cli"),
    ("最小実装", "ponytail", "コードを変えるときは依頼に要る最小限にとどめる", "plugin"),
)

HEADER = (
    "このマシンに入っている外部スキル・ツールです。場面に合えば指示を待たずに使い、各スキルの SKILL.md に従います。"
    "外へ書く操作（送信・投稿・公開・push・Sync・Publish など）は、依頼とこの手順の決まりに従い、決まりが無ければしません。"
    "使ったものは報告に短く含めます。\n"
)

PLUGIN_SEARCH_DEPTH = 3


def _plugin_installed(home: Path, name: str) -> bool:
    if (home / "steering" / f"{name}.md").is_file():          # Kiro は steering として入る
        return True
    root = home / "installed-plugins"                          # Copilot CLI の plugin
    if not root.is_dir():
        return False
    stack = [(root, 0)]
    while stack:
        folder, depth = stack.pop()
        try:
            entries = list(os.scandir(folder))
        except OSError:
            continue
        for entry in entries:
            try:
                if not entry.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            if entry.name.lower().startswith(name):
                return True
            if depth + 1 < PLUGIN_SEARCH_DEPTH:
                stack.append((Path(entry.path), depth + 1))
    return False


def installed(home: Path) -> list[str]:
    """入っているものの名前（TOOLS の順）。調べられないものは入っていない扱い。"""
    found = []
    for _, name, _, how in TOOLS:
        try:
            if how == "skill":
                ok = (home / "skills" / name / "SKILL.md").is_file()
            elif how == "cli":
                ok = shutil.which(name) is not None
            else:
                ok = _plugin_installed(home, name)
        except OSError:
            ok = False
        if ok:
            found.append(name)
    return found


def guidance(home: Path) -> str:
    """入っているものの使い分け。1 つも無ければ空文字。"""
    have = set(installed(home))
    if not have:
        return ""
    lines: dict[str, list[str]] = {}
    for label, name, when, _ in TOOLS:
        if name in have:
            lines.setdefault(label, []).append(f"{name}（{when}）")
    return HEADER + "".join(f"- {label}: {'、'.join(items)}\n" for label, items in lines.items())
