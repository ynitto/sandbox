#!/usr/bin/env python3
"""
wiki_init.py — Wiki を初期化する

使い方:
  python scripts/wiki_init.py              # 対話的に設定して初期化
  python scripts/wiki_init.py --non-interactive \
      --wiki-root ~/Documents/wiki         # 非対話モード
  python scripts/wiki_init.py --backend obsidian \
      --vault ~/Documents/Obsidian/Main    # Obsidian の Vault に置く
"""

import argparse
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

# wiki_utils を同ディレクトリから import
sys.path.insert(0, str(Path(__file__).parent))
from wiki_utils import (
    get_registry_path,
    load_config,
    load_registry,
    meta_dir,
    page_dirs,
    SKILL_NAME,
    save_config,
    sources_dir,
)


SCHEMA_TEMPLATE = """\
# Wiki スキーマ

このファイルは Wiki の構造・規約を定義します。LLM はこのファイルを参照して
一貫したページを作成・更新してください。このファイル自体を LLM とユーザーが
協力して育てることで、ドメインに最適化された Wiki 運用ルールを確立していく。

## ディレクトリ構造

- `atom/`    — 個別トピックのページ（概念・用語・人物・製品・組織など）
- `topic/`   — 複数 atom を横断するまとめ・比較・分析ページ
- `sources/` — 取り込み元の原文（変更しない）。`sources/assets/` はページが参照する画像など
- `meta/`    — hot.md（最近のコンテキスト）、queries.md（価値あるクエリ）

## ページ規約

- フロントマター必須: title, kind, created, updated, summary
  - `kind`: atom | topic（配置と一致させる）
  - `type`: atom のみ必須（concept | term | person | organization | product）。topic では省略する
  - `aliases` は任意。別名・表記ゆれ・訳語・略称を列挙すると検索ヒット率が上がる（search は title と同じ重みで参照）。移行・変換で欠落させない
  - `sources` には wiki 相対パスまたは URL など、解決可能な識別子だけを書く
  - `summary` は query が最初に走査する TL;DR。1文・80文字以内
  - `last_verified`（任意・推奨）: 主張を出典と照合した日。内容だけの更新では進めない
  - `confidence`（任意）: high | medium | low。新規ページは単一ソースなら low、複数ソースなら medium から始める
  - `contradicts`（任意）: 矛盾するページの slug。上書きせず両方残す
  - `status`（任意）: draft | stable | deprecated（省略時は stable）。deprecated では `superseded_by` に後継ページの slug を書く
- `tags` は「タグ分類」に登録済みのものだけを使う
- ウィキリンク形式: [[ファイル名]]（拡張子なし）
- ファイル名: 英小文字 + ハイフン（例: attention-mechanism.md）
- 各ページに `## 関連` セクションを設け、関連ページをリンクする

## タグ分類

（使うタグはここに先に登録する。未登録のタグは lint が警告する）
<!-- 例: - `architecture` — 設計・構造に関するページ -->

## 運用ルール

- sources/ の原文は変更しない。取り込み時に `ingested` と `sha256` のフロントマターを付け、改変は lint が検出する
- ページを更新したら `updated` を進める。出典と照合したら `last_verified` も進める
- 複数のエージェントが並行して作業する場合は、hot.md を `meta/hot-<担当名>.md` に分けてよい（全員が全ファイルを読み、書くのは自分の分だけ）
- この SCHEMA.md は短く保つ。エージェントが毎回読む前提の長さにする

## このWikiのドメイン

（このWikiが扱うテーマ・領域をここに記入してください）

## カスタムルール

（このWikiに特有の運用ルール・強調したい観点があれば追記してください）
"""

INDEX_TEMPLATE = """\
# Wiki インデックス

最終更新: {today}

## atoms

## topics
"""

LOG_TEMPLATE = """\
# Wiki 操作ログ

## {today} — init

- Wiki を初期化しました
- wiki_root: {wiki_root}
"""

HOT_TEMPLATE = """\
# Hot Pages（最近のコンテキスト）

最終更新: {today}

<!-- 新しい取り込みで更新される。最大20件 -->
"""

QUERIES_TEMPLATE = """\
# Queries（価値あるクエリの記録）

最終更新: {today}

<!-- query で価値ある回答が生まれたクエリを記録する。最大50件 -->
"""


# graphify のグラフに入れないファイル（目録・ログは全ページにつながり、グラフを平らにする）
GRAPHIFYIGNORE_TEMPLATE = """\
index.md
log.md
SCHEMA.md
meta/
"""


def create_structure(wiki_root: Path) -> None:
    """Wiki のディレクトリ構造を作成する。

    既存の Wiki に対して再実行した場合は、その Wiki のレイアウトに合わせる
    （旧レイアウトの Wiki に v2 の空ディレクトリを作って配置判定を変えない）。
    """
    meta = meta_dir(wiki_root)
    dirs = [directory for _, _, directory in page_dirs(wiki_root)]
    dirs += [sources_dir(wiki_root), meta]
    for d in dirs:
        d.mkdir(parents=True, exist_ok=True)
        gitkeep = d / ".gitkeep"
        if not gitkeep.exists():
            gitkeep.touch()

    (sources_dir(wiki_root) / "assets").mkdir(exist_ok=True)
    today = date.today().isoformat()

    # SCHEMA.md
    schema_path = wiki_root / "SCHEMA.md"
    if not schema_path.exists():
        schema_path.write_text(SCHEMA_TEMPLATE, encoding="utf-8")
        print(f"  作成: {schema_path}")
    else:
        print(f"  スキップ（既存）: {schema_path}")

    # index.md
    index_path = wiki_root / "index.md"
    if not index_path.exists():
        index_path.write_text(INDEX_TEMPLATE.format(today=today), encoding="utf-8")
        print(f"  作成: {index_path}")
    else:
        print(f"  スキップ（既存）: {index_path}")

    # log.md
    log_path = wiki_root / "log.md"
    if not log_path.exists():
        log_path.write_text(
            LOG_TEMPLATE.format(today=today, wiki_root=wiki_root), encoding="utf-8"
        )
        print(f"  作成: {log_path}")
    else:
        print(f"  スキップ（既存）: {log_path}")

    # meta/hot.md
    hot_path = meta / "hot.md"
    if not hot_path.exists():
        hot_path.write_text(HOT_TEMPLATE.format(today=today), encoding="utf-8")
        print(f"  作成: {hot_path}")
    else:
        print(f"  スキップ（既存）: {hot_path}")

    # .graphifyignore（meta の所在はレイアウトに合わせる）
    ignore_path = wiki_root / ".graphifyignore"
    if not ignore_path.exists():
        meta_rel = meta.relative_to(wiki_root).as_posix()
        ignore_path.write_text(
            GRAPHIFYIGNORE_TEMPLATE.replace("meta/", f"{meta_rel}/"), encoding="utf-8")
        print(f"  作成: {ignore_path}")
    else:
        print(f"  スキップ（既存）: {ignore_path}")

    # meta/queries.md
    queries_path = meta / "queries.md"
    if not queries_path.exists():
        queries_path.write_text(QUERIES_TEMPLATE.format(today=today), encoding="utf-8")
        print(f"  作成: {queries_path}")
    else:
        print(f"  スキップ（既存）: {queries_path}")


def print_directories(wiki_root: Path) -> None:
    """初期化したディレクトリを表示する。"""
    directories = [directory for _, _, directory in page_dirs(wiki_root)]
    directories += [sources_dir(wiki_root), meta_dir(wiki_root)]
    for directory in directories:
        label = directory.relative_to(wiki_root).as_posix() + "/"
        print(f"  {label:12}: {directory}")


def cmd_init_interactive() -> None:
    """対話的に設定を作成して Wiki を初期化する。"""
    registry_path = get_registry_path()
    existing = {}
    try:
        existing = load_config()
        print(f"既存の設定が見つかりました: {registry_path} (skill_configs.wiki-use)")
        print(f"  wiki_root : {existing.get('wiki_root', '(未設定)')}")
        print()
    except RuntimeError:
        pass

    print("=== wiki-use 初期化 ===")
    current_root = existing.get("wiki_root", "~/Documents/wiki")
    wiki_root_str = input(f"wiki_root [{current_root}]: ").strip() or current_root

    config = {
        "wiki_root": wiki_root_str,
    }
    save_config(config)
    print(f"\n[OK] 設定を保存しました: {registry_path} (skill_configs.wiki-use)")

    wiki_root = Path(os.path.expanduser(wiki_root_str))
    print(f"\nディレクトリ構造を作成します: {wiki_root}")
    create_structure(wiki_root)

    print("\n=== 初期化完了 ===")
    print(f"  wiki_root   : {wiki_root}")
    print_directories(wiki_root)
    print(f"  SCHEMA.md   : {wiki_root / 'SCHEMA.md'}")
    print(f"  index.md    : {wiki_root / 'index.md'}")
    print(f"  log.md      : {wiki_root / 'log.md'}")
    print()
    print("次のステップ:")
    print("  1. SCHEMA.md の「このWikiのドメイン」欄にテーマ・領域を記入する")
    print("  2. ソースファイルを取り込む: python scripts/wiki_ingest.py copy --source <path>")


def cmd_init_non_interactive(wiki_root_str: str) -> None:
    """非対話モードで Wiki を初期化する。"""
    config = {
        "wiki_root": wiki_root_str,
    }
    save_config(config)
    registry_path = get_registry_path()
    print(f"[OK] 設定を保存しました: {registry_path} (skill_configs.wiki-use)")

    wiki_root = Path(os.path.expanduser(wiki_root_str))
    print(f"ディレクトリ構造を作成します: {wiki_root}")
    create_structure(wiki_root)
    print_directories(wiki_root)
    print("[OK] 初期化完了")


def init_obsidian(vault: Path, wiki_dir: str) -> None:
    """Vault 内に Wiki を作り、wiki-use の設定だけに保存先を書く（obsidian-use の設定は変えない）。"""
    from knowledge_store import find_vault_py

    vault = vault.expanduser().resolve()
    folder = Path(wiki_dir)
    if not vault.is_dir():
        raise RuntimeError(f"Vault のフォルダがありません: {vault}")
    if not folder.parts or folder.anchor or ".." in folder.parts:
        raise RuntimeError("--wiki-dir には Vault 内の相対フォルダを指定してください")
    result = subprocess.run(
        [sys.executable, str(find_vault_py(None)), "init", "--vault", str(vault),
         "--wiki-dir", folder.as_posix(), "--no-config"],
        capture_output=True, encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "Vault に Wiki を作れませんでした")
    root = vault / folder
    (sources_dir(root) / "assets").mkdir(parents=True, exist_ok=True)
    today = date.today().isoformat()
    for name, template in (("hot.md", HOT_TEMPLATE), ("queries.md", QUERIES_TEMPLATE)):
        path = root / "meta" / name
        if not path.exists():
            path.write_text(template.format(today=today), encoding="utf-8")
    existing = load_registry().get("skill_configs", {}).get(SKILL_NAME) or {}
    save_config({**existing, "backend": "obsidian", "vault": str(vault), "wiki_dir": folder.as_posix()})
    print(f"[OK] 初期化完了: {root}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Wiki を初期化する",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--non-interactive",
        action="store_true",
        help="非対話モード（--wiki-root が必須）",
    )
    parser.add_argument("--backend", choices=["folder", "obsidian"], help="保存先の種類")
    parser.add_argument("--store-root", type=Path, help="フォルダストアの保存ルート")
    parser.add_argument("--vault", type=Path, help="obsidian の Vault のフォルダ")
    parser.add_argument("--wiki-dir", help="Vault 内の Wiki のフォルダ（既定: llm-wiki）")
    parser.add_argument("--wiki-root", help="wiki のルートディレクトリ")

    args = parser.parse_args()

    if args.backend == "obsidian":
        if not args.vault or args.store_root or args.wiki_root:
            parser.error("--backend obsidian と --vault を組み合わせて指定してください")
        try:
            init_obsidian(args.vault, args.wiki_dir or "llm-wiki")
        except (OSError, RuntimeError) as exc:
            parser.exit(1, f"[ERROR] {exc}\n")
        return
    if args.vault or args.wiki_dir:
        parser.error("--vault と --wiki-dir は --backend obsidian と一緒に指定してください")

    if args.backend or args.store_root:
        if not (args.backend and args.store_root) or args.wiki_root:
            parser.error("--backend folder と --store-root を組み合わせて指定してください")
        root = args.store_root.expanduser().resolve()
        for kind in ("persona", "memory", "atom", "topic", "memo", "shared", "meta"):
            (root / kind).mkdir(parents=True, exist_ok=True)
        (sources_dir(root) / "assets").mkdir(parents=True, exist_ok=True)
        today = date.today().isoformat()
        files = {
            "SCHEMA.md": SCHEMA_TEMPLATE,
            "index.md": INDEX_TEMPLATE.format(today=today),
            "meta/hot.md": HOT_TEMPLATE.format(today=today),
            "meta/queries.md": QUERIES_TEMPLATE.format(today=today),
        }
        for name, content in files.items():
            path = root / name
            if not path.exists():
                path.write_text(content, encoding="utf-8")
        existing = load_registry().get("skill_configs", {}).get(SKILL_NAME) or {}
        save_config({**existing, "backend": "folder", "store_root": str(root), "wiki_root": str(root)})
        print(f"[OK] 初期化完了: {root}")
    elif args.non_interactive:
        if not args.wiki_root:
            parser.error("--non-interactive モードでは --wiki-root が必須です")
        cmd_init_non_interactive(args.wiki_root)
    else:
        cmd_init_interactive()


if __name__ == "__main__":
    main()
