"""ハブの .goalie/ の置き場所を 1 つの表で引く。

.goalie/ の直下に平置きしていた Obsidian・取り込み・出来事一覧・起動まわりのファイルを、書き手と役割で 4 つに分ける。

  config/  人とウィザードが書く設定。goalie は読むだけ
  ledger/  goalie だけが書く状態（再開に要る）
  queue/   外から入る受け口。処理したら消す
  log/     診断用の記録（消えても動きを取り戻せるものだけ。バッチの実行履歴 batch-runs/）

ワークスペースの中核（state.json・状態ストア state-events.jsonl・works/・archive/・discovery/・routines・runs/・
prompt.md・hook.jsonl）とロックは動かさない。どのワークスペースでも同じ形で、ほかの道具も読むため。

新しい場所を使うのは、ウィザードの「移行」が最後に .goalie/layout.json（version 2）を書いたハブだけ。
layout.json が無いハブは旧の場所のまま動く（両方へ書くことはしない）。移すのは人がウィザードで選んだときだけで、
goalie が初回の起動などで勝手に動かすことはない。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

WORK = ".goalie"
MARKER = "layout.json"
MIGRATING = "layout-migrating.json"   # 移行台帳。あいだは通常の処理を止める
VERSION = 2


class Migrating(RuntimeError):
    """移行の途中。ウィザードの「移行」で再開するか元に戻すまで、通常の処理はしない。"""

# 論理名（旧の .goalie/ 直下での名前） → 新しい置き場所のフォルダ。ここに無い名前は動かさない。
PLACES = {
    # 設定（人とウィザードが書く）
    "obsidian.json": "config",
    # 状態（goalie だけが書く）
    "events.json": "ledger",
    "event-recurrence.json": "ledger",
    "event-triage.json": "ledger",
    "event-cards.json": "ledger",       # 「今日」に出す判断カードの控え（event_cards.py）
    "knowledge-digest.json": "ledger",   # ナレッジのまとめの処理済み（knowledge_digest.py）
    "knowledge-pages.json": "ledger",    # 再編したページの正本と、読み終えた投稿（knowledge_pages.py）
    "knowledge-curate.json": "ledger",   # ナレッジの整理の処理済み・提案・警告（knowledge_curate.py）
    "derivative-inventory.json": "ledger",  # 派生物の出典ID棚卸しの状態（derivatives.py）
    "derivative-restricted": "ledger",  # 厳格化の逆引きの受け口（イベントごとのファイル。ロック競合でも失わない）
    "events": "ledger",                  # 一覧ノートの予約（events/<sha>.json）
    "schedule.json": "ledger",
    "batch.json": "ledger",
    "today-pilot": "ledger",
    # 受け口（外から入り、処理したら消す）
    "vault-decisions": "queue",
    "event-inbox": "queue",
    "card-choices": "queue",             # 「今日」で押した判断カードの答え（1 回答 1 ファイル）
    "tool-directives.jsonl": "ledger",   # ツール指示の実績の正本（診断ログではない）
    "learning.jsonl": "ledger",          # トリアージの学習台帳（learning.py）
    # 診断用の記録（消えても動きは変わらない）
    "batch-runs": "log",                 # バッチの実行履歴（batch-runs/YYYY-MM-DD.jsonl。stages.py）
}
# 新しい台帳を足すときは、読み書きを place() で引くようにしてから、ここに足す（旧の場所に書き続けると移行後に二重になる）。


class InvalidLayout(Migrating):
    """配置の版を確定できない。旧配置に戻さず処理を止める。"""


def migrated(root: Path) -> bool:
    """マーカーが無いときだけ旧配置。破損・未対応版の場合は停止する。"""
    marker = Path(root) / WORK / MARKER
    hint = f"{marker} を確認してください。配置を確定できないため、旧・新のどちらにも書きません。"
    if marker.is_symlink():
        raise InvalidLayout(f"layout.json にリンクは使えません。{hint}")
    try:
        data = json.loads(marker.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return False
    except (OSError, ValueError) as error:
        raise InvalidLayout(f"layout.json を読めません: {error}。{hint}") from error
    if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != VERSION:
        raise InvalidLayout(f"layout.json の版が不正または未対応です (対応版: {VERSION})。{hint}")
    return True


def old_path(root: Path, name: str) -> Path:
    return Path(root) / WORK / name


def new_path(root: Path, name: str) -> Path:
    return Path(root) / WORK / PLACES[name] / name


def migrating(root: Path) -> bool:
    return (Path(root) / WORK / MIGRATING).exists()


def place(root: Path, name: str) -> Path:
    """論理名のファイル・フォルダの、いまの場所。移行の途中なら Migrating を上げる（どちらにも書かせない）。"""
    if name not in PLACES:
        raise KeyError(f"置き場所の表に無い名前です: {name}")
    if migrating(root):
        raise Migrating(f"{Path(root) / WORK / MIGRATING} があります。.goalie の置き場所の移行の途中です。"
                        "初期設定ウィザードの「移行」で再開するか元に戻してください")
    return new_path(root, name) if migrated(root) else old_path(root, name)


def stale(root: Path) -> list[Path]:
    """移行した後なのに旧の場所にあるもの（古い goalie が動いた跡など）。"""
    if not migrated(root):
        return []
    return [old_path(root, name) for name in PLACES if old_path(root, name).exists()]


def at(root: Path, relative) -> Path:
    """旧の相対パス（".goalie/obsidian.json" など）を、いまの場所に。表に無いものは root / relative のまま。"""
    relative = Path(relative)
    parts = relative.parts
    if len(parts) >= 2 and parts[0] == WORK and parts[1] in PLACES:
        return place(root, parts[1]).joinpath(*parts[2:])
    return Path(root) / relative


def rel(root: Path, name: str) -> Path:
    """place() をハブからの相対パスで（表示や、相対パスで比べる読み手のため）。"""
    return place(root, name).relative_to(Path(root))


# ---- 移行（ウィザードの「移行」メニューから呼ぶ。goalie 本体は呼ばない） ----
#
# 1. 移行台帳（layout-migrating.json）に、動かすもの・元・先・中身の digest を先に書く。台帳があるあいだは
#    place() が Migrating を上げるので、Dagu などが起動しても通常の処理は止まる。
# 2. 1 つずつ rename し、そのたびに台帳の進み具合を書く。
# 3. 新しい場所へ移すときは最後に layout.json を書き、台帳を消す。戻すときは layout.json を先に消す。
# 途中で止まったら（強制終了など）、台帳を見て再開するか元に戻す。両方にある・中身が違うときは上書きしない。

LOCKS = ("learning.jsonl.lock", ".obsidian.lock", "event-triage.lock", "batch.lock", "update.lock", "cycle.lock", "lock",
         "derivative-inventory.lock")


def plan(root: Path, *, back: bool = False) -> list[tuple[str, Path, Path]]:
    """動かすもの（論理名, 元, 先）。元が無いものは含めない。back は新 → 旧（元に戻す）。"""
    moves = []
    for name in PLACES:
        source, target = (new_path(root, name), old_path(root, name)) if back else \
            (old_path(root, name), new_path(root, name))
        if source.exists() or source.is_symlink():
            moves.append((name, source, target))
    return moves


def _linked(root: Path, path: Path) -> bool:
    return path.is_symlink() or path.parent.resolve() != root.resolve() / path.parent.relative_to(root)


def problems(root: Path, moves, *, busy=None) -> list[str]:
    """移す前に止める理由。空なら移してよい。busy は動いているロックを調べる関数（テスト用に差し替え可）。"""
    found = []
    if migrating(root):
        found.append("前の移行が途中で止まっています。先に再開するか元に戻してください")
    for name, source, target in moves:
        if _linked(Path(root), source) or _linked(Path(root), target):
            found.append(f"{name} の移行経路にリンクがあります。リンクは移しません")
        if target.exists() or target.is_symlink():
            found.append(f"{name} が移し先にもあります（{target}）。どちらを使うか決めてから移してください")
    check = busy or lock_held
    for lock in LOCKS:
        path = Path(root) / WORK / lock
        if path.exists() and check(path):
            found.append(f"{path} を使っている処理があります。Dagu の agent-cycle と agent-batch、"
                         "Copilot の定期実行を止め、動いている処理が終わってから移してください")
    return found


def lock_held(path: Path) -> bool:
    """ロックファイルを誰かが握っているか。握れたらすぐ離す。"""
    import runner
    try:
        with runner.result_export_lock(path):
            return False
    except OSError:
        return True


def digest(path: Path) -> str:
    """ファイルなら中身、フォルダなら中のファイルの相対パスと中身から作る。"""
    import hashlib
    h = hashlib.sha256()
    files = [path] if path.is_file() else sorted(p for p in path.rglob("*") if p.is_file())
    for item in files:
        h.update(item.relative_to(path).as_posix().encode() if item != path else b".")
        h.update(b"\0")
        h.update(item.read_bytes())
        h.update(b"\0")
    return h.hexdigest()


def apply(root: Path, moves, *, back: bool = False) -> list[str]:
    """移行台帳を書いてから 1 つずつ rename する。例外のときは移したものを戻し、戻せたら台帳を消す。"""
    root = Path(root)
    ledger = root / WORK / MIGRATING
    moves = list(moves)
    if _linked(root, ledger) or any(_linked(root, src) or _linked(root, dst) for _, src, dst in moves):
        raise ValueError("移行経路にリンクがあります")
    entries = [dict(name=name, source=source.relative_to(root).as_posix(), target=target.relative_to(root).as_posix(),
                    digest=digest(source), done=False) for name, source, target in moves]
    state = dict(version=1, back=back, entries=entries)
    import runner
    runner.write_export_json(ledger, state, create=True)
    marker = root / WORK / MARKER
    if back:
        marker.unlink(missing_ok=True)
    try:
        _run(root, state, ledger)
    except BaseException:
        try:
            _undo(root, state, ledger)
        except OSError:
            pass   # 戻せなければ台帳を残す（通常の処理は止まったまま。ウィザードで再開か元に戻す）
        raise
    return _finish(root, state, ledger)


def _run(root: Path, state: dict, ledger: Path) -> None:
    for entry in state["entries"]:
        if entry["done"]:
            continue
        source, target = root / entry["source"], root / entry["target"]
        if target.exists() or target.is_symlink():
            raise FileExistsError(f"移し先が既にあります: {target}")
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(source, target)
        entry["done"] = True
        _write_json(ledger, state)


def _undo(root: Path, state: dict, ledger: Path) -> None:
    for entry in reversed(state["entries"]):
        source, target = root / entry["source"], root / entry["target"]
        if entry["done"] or (target.exists() and not source.exists()):
            if source.exists():
                raise FileExistsError(f"元の場所にも {entry['name']} があります。上書きしません")
            os.replace(target, source)
            entry["done"] = False
            _write_json(ledger, state)
    marker = root / WORK / MARKER
    if state["back"] and not marker.exists():
        _write_json(marker, {"version": VERSION})
    elif not state["back"]:
        marker.unlink(missing_ok=True)
    ledger.unlink()


def _finish(root: Path, state: dict, ledger: Path) -> list[str]:
    for entry in state["entries"]:
        target = root / entry["target"]
        if not target.exists() or digest(target) != entry["digest"]:
            raise RuntimeError(f"{entry['name']} の中身が移す前と違います。台帳 {ledger} を残しました")
    leftovers = [root / entry["source"] for entry in state["entries"] if (root / entry["source"]).exists()]
    if leftovers:
        raise RuntimeError(f"移したはずの元の場所に、またファイルができています（{leftovers[0]}）。"
                           "動いている処理を止めてから再開してください")
    marker = root / WORK / MARKER
    if state["back"]:
        marker.unlink(missing_ok=True)
    else:
        _write_json(marker, {"version": VERSION})
    ledger.unlink()
    return [f"{entry['source']} → {entry['target']}" for entry in state["entries"]]


def pending(root: Path) -> dict | None:
    """途中で止まった移行の台帳。無ければ None。"""
    try:
        data = json.loads((Path(root) / WORK / MIGRATING).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        raise ValueError(f"移行台帳を読めません: {Path(root) / WORK / MIGRATING}")
    return data


def resume(root: Path) -> list[str]:
    """途中で止まった移行を、台帳に沿って最後まで進める。"""
    root = Path(root)
    ledger = root / WORK / MIGRATING
    state = pending(root)
    _check(root, state)
    _run(root, state, ledger)
    return _finish(root, state, ledger)


def rollback(root: Path) -> None:
    """途中で止まった移行を、台帳に沿って元に戻す。"""
    root = Path(root)
    state = pending(root)
    _check(root, state)
    _undo(root, state, root / WORK / MIGRATING)


def _check(root: Path, state: dict) -> None:
    """台帳と実物を照合する。どちらにもある・どちらにも無い・中身が違うときは止める。"""
    if not isinstance(state, dict) or not isinstance(state.get("back"), bool) or _linked(root, root / WORK / MIGRATING):
        raise ValueError("移行台帳が不正です")
    seen = set()
    for entry in state["entries"]:
        name = entry.get("name") if isinstance(entry, dict) else None
        if not isinstance(name, str) or name not in PLACES or name in seen:
            raise ValueError("移行台帳の名前が不正です")
        seen.add(name)
        source, target = old_path(root, name), new_path(root, name)
        if state["back"]:
            source, target = target, source
        if (entry.get("source") != source.relative_to(root).as_posix()
                or entry.get("target") != target.relative_to(root).as_posix()
                or _linked(root, source) or _linked(root, target)):
            raise ValueError("移行台帳の経路が不正です")
        if source.exists() and target.exists():
            raise FileExistsError(f"{entry['name']} が元と先の両方にあります。どちらを使うか決めてください")
        if not source.exists() and not target.exists():
            raise FileNotFoundError(f"{entry['name']} が元にも先にもありません")
        here = target if target.exists() else source
        if digest(here) != entry.get("digest"):
            raise RuntimeError(f"{entry['name']} の中身が移す前と違います（{here}）。上書きしません")
        entry["done"] = target.exists()


def _write_json(path: Path, data: dict) -> None:
    import runner
    runner.write_export_json(path, data)
