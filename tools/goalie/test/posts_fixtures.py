"""テスト用に集約マークダウンを書く（外の仕組みの役）。goalie 本体は集約マークダウンを書かない。"""
from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

CONFIG = Path(".goalie/config/goalie.json")


# テストで共有として扱うソース（共有の上限を public で登録する）。未登録のソースは非共有になる。
SHARED_SOURCES = {"teams": "public", "mail": "public"}


def configure(hub: Path, public=(), private=(), me=None, sources=None) -> Path:
    """ハブの goalie.json の posts に置き場所とソースの共有の上限を書く（ほかの設定は残す）。"""
    path = Path(hub) / CONFIG
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        data = {}
    block = data.get("posts") if isinstance(data.get("posts"), dict) else {}
    block["public"] = [str(Path(root)) for root in public]
    block["private"] = [str(Path(root)) for root in private]
    if me is not None:
        block["me"] = list(me)
    block["sources"] = dict(SHARED_SOURCES if sources is None else sources)
    # 本体の既定は「非共有も Copilot に渡す」。渡さない設定でも漏れないことを見るため、テストの既定は「渡さない」にする。
    block.setdefault("allow_private_copilot", False)
    data["posts"] = block
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="")
    return path


def _line(key: str, value) -> str:
    if isinstance(value, bool):
        value = "true" if value else "false"
    return f"{key}: {json.dumps(str(value), ensure_ascii=False)}"


_LAST = [dt.datetime.min.replace(tzinfo=dt.timezone.utc)]


def _now() -> dt.datetime:
    """書くたびに必ず進む時刻。Windows の時計は続けて読むと同じ値を返すことがあり、
    続けて書いた 2 つのファイルが「同じ版で中身が違う」（競合）になってしまう。"""
    now = dt.datetime.now(dt.timezone.utc)
    if now <= _LAST[0]:
        now = _LAST[0] + dt.timedelta(milliseconds=1)
    _LAST[0] = now
    return now


def front(fields: dict) -> str:
    fields.setdefault("updated_at", _now().isoformat())
    return "---\n" + "".join(_line(key, value) + "\n" for key, value in fields.items() if value not in (None, "")) + "---\n"


def post_file(root: Path, relative: str, *, id: str, body: str = "本文です", posted_at: str = "2026-12-19T09:00:00+09:00",
              author: str = "書き手", source: str = "teams", scope: str = "general", visibility: str = "public",
              **attrs) -> Path:
    """1 ファイル 1 投稿の集約マークダウン。"""
    path = Path(root) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = {"schema_version": "1", "source": source, "scope": scope, "visibility": visibility,
              "id": id, "posted_at": posted_at, "author": author, **attrs}
    path.write_text(front(fields) + body + ("\n" if body else ""), encoding="utf-8", newline="")  # Windowsでも改行を変換しない
    return path


def thread_file(root: Path, relative: str, posts: list[dict], *, source: str = "teams", scope: str = "general",
                visibility: str = "public", **meta) -> Path:
    """1 ファイル複数投稿の集約マークダウン。posts の各要素は属性（id など）と body。

    count は既定で投稿の数（count="" で省く）。"""
    meta.setdefault("count", len(posts))
    path = Path(root) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = {"schema_version": "1", "source": source, "scope": scope, "visibility": visibility, **meta}
    parts = [front(fields), f"# {meta.get('title') or scope}\n"]
    for post in posts:
        post = dict(post)
        body = post.pop("body", "")
        heading = post.pop("heading", None) or f"{post.get('posted_at', '')} {post.get('author', '')}".strip()
        parts.append(f"\n## {heading}\n" + "".join(f"{key}: {value}\n" for key, value in post.items() if value not in (None, ""))
                     + ("\n" + body + "\n" if body else ""))
    path.write_text("".join(parts), encoding="utf-8", newline="")  # Windowsでも改行を変換しない
    return path

def revise(path: Path, text: str) -> None:
    """外部の集約側が編集内容と版の日時を一緒に更新する。"""
    stamp = dt.datetime.now(dt.timezone.utc).isoformat()
    path.write_text(re.sub(r"(?m)^updated_at: .*?$", _line("updated_at", stamp), text, count=1),
                    encoding="utf-8", newline="")
