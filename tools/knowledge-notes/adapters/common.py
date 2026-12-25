"""参照アダプタの共通部分: 一時置き場（スプール）への確定、書き込み部品への受け渡し、取得位置の記録。

取得のたびにバッチをスプールへ原子的に確定し、書き込み部品が受領を返したときだけスプールを片付けて取得位置を進める。
失敗した回のスプールは残り、次の回に古い順から書き直す。重なった取得は投稿の ID と版で吸収される。
"""
from __future__ import annotations

import datetime as dt
import json
import sys
import uuid
from fnmatch import fnmatchcase
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import knowledge_notes as kn  # noqa: E402

GOALIE = HERE.parents[1] / "goalie"   # 参照実装は goalie の既存の解析を使う（段階 2 でこちらへ移す）


def goalie_modules() -> None:
    if str(GOALIE) not in sys.path:
        sys.path.insert(0, str(GOALIE))


def now_iso() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def load_state(work: Path) -> dict:
    data = kn.read_json(work / "state.json", {})
    return data if isinstance(data, dict) else {}


def save_state(work: Path, state: dict) -> None:
    kn.write_json(work / "state.json", state)


def shared(channel: str, patterns: list[str]) -> bool:
    return any(fnmatchcase(channel, pattern) for pattern in patterns)


def make_batch(adapter: str, source: str, scope: str, posts: list[dict], range_: dict | None = None) -> dict:
    return {"schema": kn.SCHEMA, "adapter": {"name": adapter, "version": "1"}, "source": source, "scope": scope,
            "observed_at": now_iso(), "range": range_ or {}, "posts": posts}


def deliver(wiki: Path, work: Path, batch: dict) -> list[dict]:
    """バッチをスプールに確定してから、たまっているスプールを古い順に書く。受領したものだけ片付ける。"""
    spool = work / "spool"
    spool.mkdir(parents=True, exist_ok=True)
    if batch["posts"]:
        name = f"{dt.datetime.now().strftime('%Y%m%dT%H%M%S%f')}-{uuid.uuid4().hex[:8]}.json"
        kn.write_json(spool / name, batch)
    receipts = []
    for path in sorted(spool.glob("*.json")):
        data = kn.read_json(path, None)
        try:
            receipt = kn.write_batch(wiki, data)
        except kn.Unsupported:
            raise   # 書き込み部品の版が合わない。スプールは残す
        except (kn.ContractError, OSError) as error:
            kn.record_failure(wiki, batch["source"], batch["scope"], f"書き込みに失敗: {error}")
            raise
        path.unlink()
        receipts.append(receipt)
    if not batch["posts"] and not receipts:
        # 0 件の成功も記録する（動いていないことと区別する）。
        receipts.append(kn.write_batch(wiki, batch))
    return receipts


def common_arguments(parser) -> None:
    parser.add_argument("--wiki", required=True, help="Vault 内の Wiki フォルダの絶対パス")
    parser.add_argument("--work", required=True, help="このアダプタの作業フォルダ（スプールと取得位置）。Vault の外に置く")
    parser.add_argument("--scope", required=True, help="アカウントやテナントの名前（英数字と . _ - @）")
    parser.add_argument("--interval-min", type=int, default=5, help="このアダプタが動く間隔（分）。止まったときの検知に使う")
    parser.add_argument("--share", action="append", default=[],
                        help="共有してよいチャンネルの glob（既定は共有なし。チャットと会議は常に非共有）")


def run_main(source: str, collect, args) -> int:
    """取得 → スプール → 書き込み → 受領なら取得位置を進める、を 1 回まわす。"""
    wiki, work = Path(args.wiki), Path(args.work)
    try:
        kn.register(wiki, source, args.scope, args.interval_min)
        state = load_state(work)
        posts, next_state, held = collect(args, state)
        receipts = deliver(wiki, work, make_batch(f"{source}-ref", source, args.scope, posts))
        save_state(work, next_state)
    except kn.Unsupported as error:
        print(f"{source}: 保留: {error}", file=sys.stderr)
        return 3
    except (kn.ContractError, OSError, ValueError) as error:
        try:
            kn.record_failure(wiki, source, args.scope, str(error))
        except (kn.ContractError, OSError):
            pass
        print(f"{source}: {error}", file=sys.stderr)
        return 1
    for receipt in receipts:
        print(f"{source}: " + "・".join(f"{k} {v}" for k, v in receipt["counts"].items() if v) or f"{source}: 変更なし")
        for notice in receipt["notices"]:
            print(f"{source}: {notice}")
    if held:
        print(f"{source}: 取り違えるおそれがあるので保留 {held} 件")
    return 0
