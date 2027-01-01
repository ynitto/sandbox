"""溜まり続ける記録の時限削除（goalie system prune）。

消すのは「済んだ依頼の控え」と「診断のための記録」だけ。判断・承認・出典・提案・版の台帳と journal.jsonl は
正本なので消さない（keep_report で大きさだけ見せる）。迷うものは残す側に倒す:
  - 依頼は、同じ ID のファイル（依頼文・結果・手の記録・報告の目印など）がすべて保持日数より古く、待ち・実行中・
    確認待ちのどれにも無いときだけ、ひとまとまりで消す。
  - Teams へまだ書き出していない結果と、Vault のスレッド・依頼がまだ受け取っていない結果は、古くても残す
    （結果が無いと「出していない」とみなして出し直す処理があるため、消すと古い依頼が再実行されうる）。
  - リンクはたどらない。消せないファイル（Windows で開かれているなど）は飛ばし、次の回に消す。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import stat
import sys
import tempfile
import time
from pathlib import Path

import layout
import routines
import runner
import state_store

KEEP_DAYS = 90
MIN_DAYS = 14                       # 運用の振り返り（直近 7 日）と、依頼の期限切れの判定に要る分は必ず残す
MAX_DAYS = 3650
HOOK_MAX_BYTES = 20 * 1024 * 1024   # フックの記録は、日数より先にこの大きさで切り替える
RUNS_KEEP = 20                      # 業務ごとに、日数にかかわらず残す直近の実行記録
ACTIVE = ("pending", "running", "dispatched", runner.ATTENTION_DIR)
LABELS = {"jobs": "済んだ依頼と結果", "engine": "Kiro の実行記録", "hooks": "フックの記録",
          "handled": "処理済みの提案・捨てた出来事の控え", "runs": "業務の実行記録", "events": "状態の変更履歴の古い分"}


def settings(config: dict) -> tuple[bool, int]:
    """goalie.json の retention（enabled・days）。不正なら ValueError（何も消さない）。"""
    block = config.get("retention", {})
    if not isinstance(block, dict):
        raise ValueError("goalie.json の retention はオブジェクトで書いてください")
    enabled = block.get("enabled", False)   # 未設定は消さない。明示の true だけ自動で消す
    if not isinstance(enabled, bool):
        raise ValueError("retention.enabled は true か false で書いてください")
    return enabled, check_days(block.get("days", KEEP_DAYS))


def check_days(days) -> int:
    if type(days) is not int or not MIN_DAYS <= days <= MAX_DAYS:
        raise ValueError(f"保持日数は {MIN_DAYS}〜{MAX_DAYS} の整数で指定してください: {days!r}")
    return days


def _entries(folder: Path) -> list[os.DirEntry]:
    """フォルダの中身。無い・リンク（ジャンクションを含む）なら空。"""
    try:
        if folder.is_symlink() or folder.resolve() != folder.parent.resolve() / folder.name:
            return []
        with os.scandir(folder) as found:
            return sorted(found, key=lambda entry: entry.name)
    except (FileNotFoundError, NotADirectoryError):
        return []


def _files(folder: Path, suffix: str = "") -> list[tuple[Path, os.stat_result]]:
    found = []
    for entry in _entries(folder):
        try:
            info = entry.stat(follow_symlinks=False)
        except FileNotFoundError:
            continue
        if stat.S_ISREG(info.st_mode) and entry.name.endswith(suffix):
            found.append((Path(entry.path), info))
    return found


def _tree(folder: Path) -> list[tuple[Path, os.stat_result]]:
    """フォルダの下の通常ファイルすべて。"""
    found = _files(folder)
    for entry in _entries(folder):
        if entry.is_dir(follow_symlinks=False):
            found += _tree(Path(entry.path))
    return found


def _read(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}


class Pruner:
    def __init__(self, root: Path, config: dict, days: int, *, apply: bool, locked, now: float):
        self.root, self.config, self.apply, self.locked = root, config, apply, locked
        self.box = runner.box_of(root)
        self.meta = root / layout.WORK
        self.now, self.cutoff = now, now - days * 86400
        self.rows = {key: [0, 0] for key in LABELS}   # 件数・バイト
        self.problems: list[str] = []
        self.oldest: float | None = None

    def old(self, info: os.stat_result) -> bool:
        return info.st_mtime < self.cutoff

    def count(self, key: str, size: int, number: int = 1, mtime: float | None = None) -> None:
        self.rows[key][0] += number
        self.rows[key][1] += size
        if mtime is not None and (self.oldest is None or mtime < self.oldest):
            self.oldest = mtime

    def remove(self, key: str, path: Path, info: os.stat_result) -> bool:
        if self.apply:
            try:
                path.unlink()
            except FileNotFoundError:
                return True
            except OSError as error:
                self.problems.append(f"{LABELS[key]}: 消せないファイルを残しました（{type(error).__name__}）")
                return False
        self.count(key, info.st_size, mtime=info.st_mtime)
        return True

    # ---- 受け箱

    def protected(self) -> tuple[set[str], tuple[str, ...]]:
        """古くても残す依頼の ID と、ID の接頭辞（状態を読めないスレッド・依頼の分）。"""
        keep = {entry.name.split(".", 1)[0] for state in ACTIVE for entry in _entries(self.box / state)}
        prefixes = []
        for name in ("threads", "requests"):
            for path, _ in _files(self.meta / name, ".json"):
                try:
                    state = _read(path)
                    if not isinstance(state, dict):
                        raise ValueError
                except (OSError, ValueError):
                    prefixes.append(path.stem)
                    continue
                if state.get("active") and isinstance(state.get("job"), str):
                    keep.add(state["job"])
        run = self.config.get("run") if isinstance(self.config.get("run"), dict) else {}
        if run.get("outbox") and run.get("ledger"):
            submitted = runner.export_jobs(_read(Path(run["ledger"])), self.root, [])
            exported = _read(self.box / "exported-results.json")
            keep.update(job for request, job in submitted.items()
                        if (exported.get(request) or {}).get("job_id") != job)
        return keep, tuple(prefixes)

    def jobs(self) -> None:
        keep, prefixes = self.protected()
        groups: dict[str, list[tuple[Path, os.stat_result]]] = {}
        finished = set()

        def add(job: str, path: Path, info: os.stat_result) -> None:
            groups.setdefault(job, []).append((path, info))

        folders = ["tmp", runner.STEPS_DIR, "escalations", "tickets/current", "results", "done"]
        held = [Path(entry.path) for entry in _entries(self.box / "held") if entry.is_dir(follow_symlinks=False)]
        for folder in [*held, *(self.box / name for name in folders)]:
            for path, info in _files(folder):
                job = path.name.split(".", 1)[0]
                add(job, path, info)
                if folder.name in ("results", "done") or path.name.endswith("withdrawn.md"):
                    finished.add(job)
        for path, info in _files(self.box / "tickets"):
            job = path.name.split(".", 1)[0]
            if path.suffix == ".json":
                try:
                    job = _read(path)["job_id"]
                except (OSError, ValueError, KeyError, TypeError):
                    continue
            add(job, path, info)
        machines: dict[str, list[Path]] = {}
        for entry in _entries(self.box / runner.STEPS_DIR):
            if entry.name.endswith(".machine") and entry.is_dir(follow_symlinks=False):
                job = entry.name.removesuffix(".machine")
                machines.setdefault(job, []).append(Path(entry.path))
                groups[job] = _tree(Path(entry.path)) + groups.get(job, [])
        for job in sorted(finished):
            files = groups[job]
            if (not runner.JOB_ID.fullmatch(job) or job in keep or (prefixes and job.startswith(prefixes))
                    or not all(self.old(info) for _, info in files)):
                continue
            # 依頼文（done）と結果を最後に消す。途中で消せなくなったら止め、次の回に残りを同じ依頼として見つける。
            files.sort(key=lambda item: ("results", "done").index(item[0].parent.name) + 1
                       if item[0].parent in (self.box / "results", self.box / "done") else 0)
            if all(self.remove("jobs", path, info) for path, info in files) and self.apply:
                for folder in machines.get(job, []):
                    self.remove_empty(folder)

    @staticmethod
    def remove_empty(folder: Path) -> None:
        for entry in _entries(folder):
            if entry.is_dir(follow_symlinks=False):
                Pruner.remove_empty(Path(entry.path))
        try:
            folder.rmdir()
        except OSError:
            pass

    def engine(self) -> None:
        path = self.box / runner.ENGINE_LEDGER
        if not path.is_file():
            return
        with runner.result_export_lock(self.box / ".kiro-credits.lock"):
            ledger = runner.read_credit_ledger(path)
            limit = dt.datetime.fromtimestamp(self.cutoff, dt.timezone.utc).date().isoformat()
            kept = {key: row for key, row in ledger.items() if row["state"] == "reserved" or row["day"] >= limit}
            if len(kept) == len(ledger):
                return
            size = len(json.dumps(ledger, ensure_ascii=False).encode()) - len(json.dumps(kept, ensure_ascii=False).encode())
            if self.apply:
                runner.write_export_json(path, kept)
            self.count("engine", size, len(ledger) - len(kept))

    # ---- ワークスペース

    def folders(self) -> list[tuple[Path, bool]]:
        """(記録の置き場, 動いているか)。ハブ・目標の .goalie と、仕事ごとのフォルダ。"""
        found = [(self.meta, True)]
        for name, live in (("works", True), ("archive", False)):
            found += [(Path(entry.path), live) for entry in _entries(self.meta / name)
                      if entry.is_dir(follow_symlinks=False)]
        return found

    def hooks(self) -> None:
        """hook.jsonl は 1 世代だけ hook.1.jsonl に切り替える。フックはロックなしで追記するので、書き直さずに改名する。"""
        for folder, live in self.folders():
            files = {path.name: (path, info) for path, info in _files(folder, ".jsonl")}
            current, previous = files.get("hook.jsonl"), files.get("hook.1.jsonl")
            if previous and self.old(previous[1]):
                self.remove("hooks", *previous)
                previous = None
            if not current:
                continue
            path, info = current
            if self.old(info):
                self.remove("hooks", path, info)   # 長く動いていない
            elif live and (info.st_size >= HOOK_MAX_BYTES or self.first_at(path) < self.cutoff):
                if self.apply:
                    try:
                        os.replace(path, folder / "hook.1.jsonl")
                    except OSError as error:
                        self.problems.append(f"{LABELS['hooks']}: 切り替えられませんでした（{type(error).__name__}）")
                        continue
                if previous:
                    self.count("hooks", previous[1].st_size)

    def first_at(self, path: Path) -> float:
        """最初の行の時刻。読めなければ今（切り替えない）。"""
        try:
            with path.open("rb") as stream:
                return dt.datetime.fromisoformat(json.loads(stream.readline(65536))["at"]).timestamp()
        except (OSError, ValueError, KeyError, TypeError):
            return self.now

    def handled(self) -> None:
        folders = [folder for folder, _ in self.folders()] + [self.meta / "discovery"]
        for folder in folders:
            for name in ("outbox-done", "dropped"):
                for path, info in _files(folder / name, ".json"):
                    if self.old(info):
                        self.remove("handled", path, info)

    def runs(self) -> None:
        registry = routines.load_registry(self.root)
        for entry in _entries(self.meta / "runs"):
            if not entry.is_dir(follow_symlinks=False):
                continue
            record = registry.get(entry.name)
            recent = {row.get("id") for row in (record or {}).get("recent") or [] if isinstance(row, dict)}
            files = sorted(_files(Path(entry.path), ".json"), key=lambda item: item[1].st_mtime, reverse=True)
            for path, info in files[RUNS_KEEP:]:
                if self.old(info) and path.stem not in recent:
                    self.remove("runs", path, info)

    def events(self) -> None:
        """state-events.jsonl を、保持日数より前の最後のスナップショットから始まる形に縮める（再生した状態は同じ）。"""
        targets = [(self.root, self.meta)] + [(folder, folder) for folder, _ in self.folders()[1:]]
        for folder, metadata in targets:
            path = metadata / "state-events.jsonl"
            if path.is_symlink() or not path.is_file() or not self.shrunk(path):
                continue
            if not self.apply:
                before, after = self.shrunk(path)
                self.count("events", len(before) - len(after))
                continue
            with self.locked(folder):
                found = self.shrunk(path)
                if not found:
                    continue
                before, after = found
                self.write(path, after)
                self.count("events", len(before) - len(after))

    def shrunk(self, path: Path) -> "tuple[bytes, bytes] | None":
        before = path.read_bytes()
        lines = before.splitlines(keepends=True)
        events, start = [], 0
        for number, line in enumerate(lines):
            try:
                event = json.loads(line.decode("utf-8"))
            except (ValueError, RecursionError):
                event = None
            events.append(event)
            if state_store._operation(event) == "snapshot":
                at = event["at"]
                at = dt.datetime.fromisoformat(at[:-1] + "+00:00" if at.endswith("Z") else at).timestamp()
                if at < self.cutoff:
                    start = number
        if not start:
            return None
        if not state_store._same_json(state_store.reduce_events(events), state_store.reduce_events(events[start:])):
            raise ValueError("状態の変更履歴を縮めると状態が変わるため、そのまま残しました")
        return before, b"".join(lines[start:])

    @staticmethod
    def write(path: Path, data: bytes) -> None:
        fd, name = tempfile.mkstemp(dir=path.parent, prefix=".state-events.", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, path)
        finally:
            Path(name).unlink(missing_ok=True)

    def run(self) -> None:
        for key in LABELS:
            try:
                getattr(self, key)()
            except Exception as error:   # noqa: BLE001  1 種類の失敗でほかの片付けを止めない（消さない側に倒れる）
                self.problems.append(f"{LABELS[key]}: 確かめられないので残しました（{type(error).__name__}: {error}）")


def preview(root: Path, config: dict, days: int | None = None) -> tuple[int, str, list[str]]:
    """消す候補の件数・最古日（YYYY-MM-DD）・走査の問題。消さない。対象が無ければ最古は「なし」。"""
    _, default_days = settings(config)
    pruner = Pruner(root, config, default_days if days is None else check_days(days),
                    apply=False, locked=lambda *_: None, now=time.time())
    pruner.run()
    count = sum(number for number, _ in pruner.rows.values())
    oldest = (dt.datetime.fromtimestamp(pruner.oldest, dt.timezone.utc).date().isoformat()
              if pruner.oldest is not None else "なし")
    return count, oldest, list(dict.fromkeys(pruner.problems))


def preview_targets(hub: Path, config: dict) -> list[tuple[Path, dict]]:
    """自動の片付けと同じ対象。ハブと harvest.goals（ハブ自身は重ねない）。"""
    found = [(Path(hub), config)]
    harvest = config.get("harvest") if isinstance(config.get("harvest"), dict) else {}
    for goal in harvest.get("goals") or []:
        if goal and goal != str(hub):
            found.append((Path(goal), {}))
    return found


def preview_all(hub: Path, config: dict) -> tuple[int, str, int, list[str]]:
    """自動実行と同じ対象の総件数・全体の最古日・実効日数・走査の問題。消さない。"""
    import stages

    _, days = settings(config)
    total, oldest, problems = 0, None, []
    for root, fallback in preview_targets(hub, config):
        if not root.is_dir():
            problems.append(f"{root}: フォルダがありません")
            continue
        try:
            target = config if root.resolve() == Path(hub).resolve() else stages.read_config(root)
        except ValueError as error:
            problems.append(f"{root}: {error}")
            continue
        if not isinstance(target, dict):
            target = fallback
        try:
            count, oldest_text, found = preview(root, target if isinstance(target, dict) else {}, days)
        except (OSError, ValueError, TypeError) as error:
            problems.append(f"{root}: 調べられません（{type(error).__name__}）")
            continue
        total += count
        problems.extend(found)
        if oldest_text != "なし" and (oldest is None or oldest_text < oldest):
            oldest = oldest_text
    return total, oldest or "なし", days, list(dict.fromkeys(problems))


def size_text(size: int) -> str:
    return f"{size / 1024 ** 2:.1f} MB" if size >= 1024 ** 2 else f"{size / 1024:.1f} KB"


def keep_report(root: Path) -> list[tuple[str, int]]:
    """自動では消さないもののうち、大きくなりうるもの（見せるだけ）。"""
    meta, box = root / layout.WORK, runner.box_of(root)

    def size(*paths: Path) -> int:
        return sum(path.lstat().st_size if path.is_file() and not path.is_symlink()
                   else sum(info.st_size for _, info in _tree(path)) for path in paths)

    works = [Path(entry.path) for name in ("works", "archive") for entry in _entries(meta / name)]
    return [("やったことの記録（journal.jsonl）", size(root / "journal.jsonl", *(work / "journal.jsonl" for work in works))),
            ("出典・提案・印の台帳", size(meta / "discovery", meta / "ledger")),
            ("移行と設定の控え（.goalie/backups）", size(meta / "backups")),
            ("検査の承認時の写し", size(box / "check-bundles"))]


def main(args: argparse.Namespace, locked) -> int:
    import stages

    root = Path(args.dir).resolve()
    if not root.is_dir():
        print(f"system prune: フォルダがありません: {root}", file=sys.stderr)
        return 2
    try:
        config = stages.read_config(root)
        _, days = settings(config)
        if args.days is not None:
            days = check_days(args.days)
    except ValueError as error:
        print(f"system prune: {error}", file=sys.stderr)
        return 2
    pruner = Pruner(root, config, days, apply=args.apply, locked=locked, now=time.time())
    pruner.run()
    print(f"{days} 日より古い記録を{'消しました' if args.apply else '調べました（まだ消していません。--apply で消します）'}")
    for key, (number, size) in pruner.rows.items():
        print(f"  {LABELS[key]}: {number} 件・{size_text(size)}")
    if not args.apply:
        print("自動では消さないもの:")
        for label, size in keep_report(root):
            print(f"  {label}: {size_text(size)}")
    for problem in dict.fromkeys(pruner.problems):
        print(f"system prune: {problem}", file=sys.stderr)
    return 1 if pruner.problems else 0
