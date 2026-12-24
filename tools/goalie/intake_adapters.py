"""情報インテークのアダプタ（Teams・メール・会議）を 1 回でまとめて動かす。取り込みの DAG はこれ 1 本を呼ぶ。

元ごとに --teams・--mail・--meetings でフォルダを渡す（複数可）。空の値は「使わない」として読み飛ばすので、
DAG は使わない元の値を空にしておけばよい。1 つの元で失敗しても、ほかの元は続けて取り込み、最後に失敗として終わる。
モデルは使わない。各アダプタの決まり（読むだけ・共通形式・削除を書かない）はそれぞれのファイルにある。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mail_adapter  # noqa: E402
import meeting_adapter  # noqa: E402
import teams_adapter  # noqa: E402

ADAPTERS = {"teams": teams_adapter, "mail": mail_adapter, "meetings": meeting_adapter}


def run_all(hub: Path, sources: dict[str, list[str]], options: dict | None = None,
            dry_run: bool = False) -> tuple[dict[str, dict], list[str]]:
    """元ごとの集計と、失敗したときの 1 行ずつの理由を返す。"""
    totals, errors = {}, []
    for name, module in ADAPTERS.items():
        for src in (value.strip() for value in sources.get(name, [])):
            if not src:
                continue
            try:
                counts, _rows = module.run(Path(hub), Path(src), dict(options or {}), dry_run)
            except (OSError, ValueError) as error:
                errors.append(f"{name}: {error}")
                continue
            total = totals.setdefault(name, {})
            for key, value in counts.items():
                total[key] = total.get(key, 0) + value
    return totals, errors


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="情報インテークのアダプタ（Teams・メール・会議）をまとめて動かす")
    parser.add_argument("--dir", required=True, help="ハブのフォルダ（.goalie/intake.json のあるところ）")
    for name, label in (("teams", "Teams の生データのフォルダ"), ("mail", "メールを置いたフォルダ"), ("meetings", "Teams 会議 JSON のフォルダ")):
        parser.add_argument(f"--{name}", action="append", default=[],
                            help=f"{label}。複数可。空の値は読み飛ばす。goalie の inbox の外に置く")
    parser.add_argument("--status", default="open", choices=["open", "done"],
                        help="open はフィードに出る。done は記録だけ")
    parser.add_argument("--full", action="store_true", help="前回から変わっていないファイルも読み直す")
    parser.add_argument("--dry-run", action="store_true", help="書かずに件数だけ表示する")
    args = parser.parse_args(argv)
    sources = {name: getattr(args, name) for name in ADAPTERS}
    if not any(value.strip() for values in sources.values() for value in values):
        print("取り込む元がありません（--teams、--mail、--meetings のいずれかにフォルダを指定してください）")
        return 0
    totals, errors = run_all(Path(args.dir), sources, {"status": args.status, "full": args.full}, args.dry_run)
    for name, counts in totals.items():
        print(f"{name} {'予定' if args.dry_run else '結果'}: " + "・".join(f"{k} {v}" for k, v in counts.items()))
    for error in errors:
        print(error, file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
