"""goalie・change-watch・スキルを、このリポジトリの clone から導入・更新する。

オプションは取らない。端末で起動し、置き場所とスキルを画面で選ぶ。ここではファイルを置くだけで、設定は
配置した goalie の `goalie system setup` が行う。初回は続けてその画面を開き、更新のときは前回の設定のまま
生成物を新しい版に合わせる。自動更新（auto_update.py）も同じ処理を使う。このファイル自体は配置しない。
"""

from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import time
import zipfile

import auto_update
import system_setup
from system_setup import (BRIDGE_NAME, DAG_TEMPLATES, DAG_TEMPLATE_FILES, GOALIE_MODULES, HERE, REPO,
                          STANDARD_SKILLS, check_skill_directory, content_digest, path_for, path_stat, same_bytes)
import toolkit


CHANGE_WATCH = REPO / "tools/change-watch"
SKILL_INSTALLER = REPO / "tools/skill-installer/install_external.py"
BRIDGE = CHANGE_WATCH / "agents/teams-sharepoint-bridge-agent" / BRIDGE_NAME
SKILLS = REPO / ".github/skills"
# 受け箱が案内するスキルだけを候補にする。フックやプラグインは含めない。
EXTERNAL_SKILL_FIELDS = {name: (name, usage) for _, name, usage, kind in toolkit.TOOLS if kind == "skill"}
EXTERNAL_SKILLS = tuple(EXTERNAL_SKILL_FIELDS)
SKILL_CLI = {"playwright-cli": "npm で CLI も導入", "graphify": "PyPI から CLI も導入"}
LOCAL_SKILL_FIELDS = {
    "agentic-search": ("agentic-search", "記憶や Wiki の検索で次に調べる手がかりを出します。"),
    "grill-with-docs": ("grill-with-docs", "設計を詰めたり、対話で判断基準を聞き出したりします。"),
    "commit-pr-writer": ("commit-pr-writer", "夜間メニューで変更履歴の下書きを作ります。"),
    "doc-drift-detector": ("doc-drift-detector", "文書とコードの食い違いを調べます。"),
    "codd-gate": ("codd-gate", "文書・コード・テストの整合を検査します。CLI は別途必要です。"),
    "tacit-knowledge": ("tacit-knowledge", "判断が割れた履歴から違いを聞き出し、別の例で確かめて判断基準カードを作ります。"),
}
LOCAL_SKILLS = tuple(LOCAL_SKILL_FIELDS)


def copy_missing(source: Path, destination: Path) -> bool:
    with source.open("rb") as original:
        try:
            output = destination.open("xb")
        except FileExistsError:
            if not destination.is_file():
                raise
            return False
        try:
            with output:
                shutil.copyfileobj(original, output)
        except (OSError, KeyboardInterrupt):
            destination.unlink(missing_ok=True)
            raise
    return True


def skill_history(source: Path) -> set[str]:
    """同じパスの直近 200 版をまとめて読む。履歴が取れないときは控えを優先する。"""
    def git(*args: str, data: bytes | None = None) -> bytes:
        return subprocess.run(["git", *args], cwd=source.parent, input=data, capture_output=True,
                              check=True, timeout=10).stdout

    try:
        if "\n" in source.name:  # cat-file --batch の入力は 1 行 1 件。
            return set()
        commits = git("--literal-pathspecs", "log", "-n", "200", "--format=%H", "--", source.name).splitlines()
        if not commits:
            return set()
        requests = b"".join(commit + b":./" + os.fsencode(source.name) + b"\n"
                            for commit in commits)
        blobs = io.BytesIO(git("cat-file", "--batch", data=requests))
        digests = set()
        for _ in commits:
            header = blobs.readline()
            if header.endswith(b" missing\n"):  # 削除された版
                continue
            _, kind, size = header.split()
            content = blobs.read(int(size))
            if kind != b"blob" or blobs.read(1) != b"\n":
                return set()
            try:
                digests.add(content_digest(content.decode("utf-8")))
            except UnicodeDecodeError:
                continue
        return digests
    except (OSError, subprocess.SubprocessError, ValueError):
        return set()


def replace_copy(source: Path, destination: Path) -> None:
    """稼働中の goalie が書きかけを読まないよう、別名へ書き終えてから置き換える。"""
    temporary = destination.with_name(f"{destination.name}.{os.getpid()}.tmp")
    try:
        with source.open("rb") as original, temporary.open("xb") as output:
            shutil.copyfileobj(original, output)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def require_sources(label: str, paths) -> None:
    """コピー元・実行元となる他ツールのファイルが揃っているかを事前に確かめる。"""
    missing = [path for path in paths if not path.exists()]
    if missing:
        raise ValueError(
            f"{label}が見つかりません（{', '.join(path.as_posix() for path in missing)}）。"
            f"リポジトリ一式の clone から実行してください。"
        )


def archive_contents(path: Path) -> "tuple | None":
    """change-watch の中身の指紋（先頭の #! と、入っているファイル）。日時は見ない。"""
    try:
        with path.open("rb") as stream:
            head = stream.readline() if stream.read(2) == b"#!" else b""
        with zipfile.ZipFile(path) as archive:
            return head, {info.filename: (info.CRC, info.file_size) for info in archive.infolist()}
    except (OSError, zipfile.BadZipFile):
        return None


class Installer:
    def __init__(self, root: Path, *, external_skills=EXTERNAL_SKILLS, local_skills=LOCAL_SKILLS, read_only=False):
        self.root = root
        self.goalie = root / "tools/goalie"
        self.windows = os.name == "nt"
        self.change_watch = root / "tools/change-watch" / ("change-watch.pyz" if self.windows else "change-watch")
        self.python = Path(sys.executable).absolute()
        self.home = system_setup.setup_home()
        self.skill_homes = system_setup.skill_homes(self.home)
        self.external_skills = list(external_skills)
        self.local_skills = [name for name in LOCAL_SKILLS if name in local_skills]
        self.read_only = read_only
        self.failed = False
        self.alerts: list[str] = []
        self.changes = 0
        self.skill_versions: dict[Path, set[str]] = {}
        self.skill_backups = 0
        self.skill_backup_failures = 0

    # ---- 表示

    def note(self, message: str, alert: bool = False) -> None:
        if alert:
            self.alerts.append(message)
        print(f"  {'!' if alert else '-'} {message}")

    def step(self, title: str, action) -> None:
        self.changes = 0
        try:
            status = action()
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            status = "要確認"
            self.note(str(error), alert=True)
        # スキルの控え作成失敗など、例外ではなく状態で返る失敗もある。
        if status == "要確認":
            self.failed = True
        print(f"[{status}] {title}")

    def status(self) -> str:
        return "変更あり" if self.read_only and self.changes else "済"

    # ---- goalie と change-watch

    def place(self, source: Path, target: Path) -> None:
        """target が無いか source と違えば、source の内容にする。リンクは置き換えない。"""
        if target.is_symlink():
            if not target.is_file():
                raise ValueError(f"コピー先のシンボリックリンクを確認してください ({target})")
            return
        if same_bytes(source, target):
            return
        self.changes += 1
        self.note(f"{target}{' を更新します' if self.read_only else ''}")
        if self.read_only:
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            replace_copy(source, target)
        else:
            copy_missing(source, target)

    def install_goalie(self) -> str:
        assets = HERE / "setup_assets"
        sources = [HERE / name for name in GOALIE_MODULES] + [DAG_TEMPLATES / name for name in DAG_TEMPLATE_FILES]
        require_sources("goalie のファイル", [*sources, assets])
        # 基準フォルダがリポジトリで、配置先がコピー元と同じなら何もしない。
        if self.goalie.resolve() == HERE:
            return "済"

        def walk(folder: Path):
            for child in sorted(folder.iterdir()):
                if child.is_symlink() or child.name == "__pycache__" or child.suffix == ".pyc":
                    continue
                yield from walk(child) if child.is_dir() else (child,)

        for source in [*sources, *walk(assets)]:
            target = self.goalie / source.relative_to(HERE)
            for folder in target.relative_to(self.goalie).parents:
                if (self.goalie / folder).is_symlink() and folder != Path("."):
                    raise ValueError(f"コピー先がシンボリックリンクです ({self.goalie / folder})")
            self.place(source, target)
        return self.status()

    def install_change_watch(self) -> str:
        path = self.change_watch
        installer = CHANGE_WATCH / "install.py"
        require_sources("change-watch のインストーラー", [installer])
        if path.is_symlink() and path.is_file():
            return "済"
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError(f"change-watch のファイルを確認してください ({path})")
        if self.read_only:
            # 中身の比較には組み立てが要るため、作業用のフォルダで組み立てて比べる。
            import tempfile

            with tempfile.TemporaryDirectory(prefix="goalie-install-") as folder:
                self.replace_change_watch(path, Path(folder) / path.name)
            return self.status()
        import runner

        with runner.result_export_lock(path.parent / ".setup.lock", blocking=True):
            staged = path.with_name(f".{path.name}.{os.getpid()}.new")
            try:
                self.replace_change_watch(path, staged)
            finally:
                staged.unlink(missing_ok=True)
        return self.status()

    def replace_change_watch(self, path: Path, staged: Path) -> None:
        """別名で組み立て、中身が違うときだけ置き換える。毎分の処理が作りかけを読まないようにする。"""
        python = str(self.python)
        command = [python, "-B", str(CHANGE_WATCH / "install.py"), "build", "--out", str(staged)]
        if not self.windows:
            # PATH の python3 は別の版のことがある。#! に書けない空白入りや長いパスは PATH に任せる。
            command += ["--python", python if " " not in python and len(python) < 120 else "/usr/bin/env python3"]
        result = subprocess.run(command, capture_output=True, encoding="utf-8", errors="replace",
                                env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        new = archive_contents(staged)
        if result.returncode or new is None:
            raise ValueError(f"change-watch を組み立てられません ({result.stderr.strip() or result.stdout.strip()})")
        old = archive_contents(path)
        launcher = path.with_suffix(".cmd")
        if self.windows and not launcher.exists() and not self.read_only:
            launcher.write_text(f'@"{python}" "%~dp0{path.name}" %*\r\n', encoding="utf-8")
        if old == new:
            return
        if old and "yaml/__init__.py" in old[1] and "yaml/__init__.py" not in new[1]:
            raise ValueError("この Python に PyYAML が無いため、change-watch を更新しません。"
                             "python -m pip install pyyaml を実行してからやり直してください")
        self.changes += 1
        self.note(f"{path}{' を更新します' if self.read_only else ''}")
        if self.read_only:
            return
        if not self.windows:
            staged.chmod(0o755)
        # Windows では、毎分の処理が読んでいる間は置き換えられない。
        for attempt in range(10):
            try:
                os.replace(staged, path)
                return
            except PermissionError:
                if attempt == 9:
                    raise
                time.sleep(1)

    def install_bridge(self) -> str:
        require_sources("Teams 依頼の受付のプラグイン", [BRIDGE])
        self.place(BRIDGE, self.root / "change-watch" / BRIDGE_NAME)
        return self.status()

    # ---- スキル

    def skill_directory(self, path: Path) -> bool:
        return system_setup.ensure_skill_directory(path, self.read_only)

    def backup_skill_file(self, source: Path, target: Path, skills_dir: Path) -> None:
        content = target.read_bytes()
        try:
            digest = content_digest(content.decode("utf-8"))
        except UnicodeDecodeError:
            digest = None
        if digest is not None:
            if source not in self.skill_versions:
                self.skill_versions[source] = skill_history(source)
            if digest in self.skill_versions[source]:
                return

        folder = skills_dir.parent / "skill-backups"
        self.skill_directory(folder)
        for part in target.parent.relative_to(skills_dir).parts:
            folder /= part
            self.skill_directory(folder)
        fingerprint = hashlib.sha256(content).hexdigest()[:12]
        backup = folder / f"{target.name}.{fingerprint}.bak"
        try:
            output = backup.open("xb")
        except FileExistsError:
            # 短いハッシュの衝突や書きかけの控えを同一視しない。
            if not stat.S_ISREG(backup.lstat().st_mode) or backup.read_bytes() != content:
                raise ValueError(f"既存の控えを確認してください ({backup})")
        else:
            try:
                with output:
                    output.write(content)
            except (OSError, KeyboardInterrupt):
                # 書きかけの控えを残すと次回も更新が止まるため消す。
                backup.unlink(missing_ok=True)
                raise
        self.skill_backups += 1

    def copy_skill(self, source: Path, destination: Path, skills_dir: Path | None = None) -> bool:
        if skills_dir is None:
            skills_dir = destination.parent
        ready = self.skill_directory(destination)
        for item in sorted(source.iterdir()):
            if item.name == "__pycache__" or item.is_symlink():
                continue
            target = destination / item.name
            if item.is_dir():
                present = self.copy_skill(item, target, skills_dir)
            else:
                info = path_stat(target)
                if info is not None and not stat.S_ISREG(info.st_mode):
                    raise ValueError(f"スキルの配置先が通常のファイルではありません ({target})")
                present = info is not None and same_bytes(item, target)
                if not present and not self.read_only:
                    if info is None:
                        copy_missing(item, target)
                    else:
                        try:
                            self.backup_skill_file(item, target, skills_dir)
                        except (OSError, ValueError) as exc:
                            self.skill_backup_failures += 1
                            self.note(f"{target} の控えを保存できず、上書きを見送りました（{exc}）。", alert=True)
                        else:
                            replace_copy(item, target)
            ready = present and ready
        return ready

    def install_skills(self) -> str:
        skills = (*STANDARD_SKILLS, *self.local_skills)
        require_sources("スキルのコピー元", [SKILLS / name / "SKILL.md" for name in skills]
                        + [SKILLS / "git-skill-manager/scripts/registry.py",
                           SKILLS / "skill-selector/scripts/discover_skills.py"])
        self.skill_backup_failures = 0
        self.skill_versions.clear()
        for agent in self.skill_homes.values():
            self.skill_directory(agent)
            skills_dir = agent / "skills"
            self.skill_directory(skills_dir)
            self.skill_backups = 0
            for name in skills:
                failures = self.skill_backup_failures
                if not self.copy_skill(SKILLS / name, skills_dir / name) and self.skill_backup_failures == failures:
                    self.changes += 1
                    self.note(f"{skills_dir / name}{' を更新します' if self.read_only else ''}")
            if self.skill_backups:
                self.note(f"未知の差分 {self.skill_backups} 件を {agent / 'skill-backups'} に控えました。")
        return "要確認" if self.skill_backup_failures else self.status()

    def install_external_skills(self) -> str:
        names = self.external_skills
        if not names:
            return "対象なし"
        manifests = []
        for agent in self.skill_homes.values():
            skills = agent / "skills"
            check_skill_directory(agent)
            check_skill_directory(skills)
            self.note(f"{', '.join(names)} → {skills.as_posix()}。")
            for name in names:
                folder = skills / name
                manifest = folder / "SKILL.md"
                if check_skill_directory(folder) and any(folder.iterdir()):
                    info = path_stat(manifest)
                    if info is None or not stat.S_ISREG(info.st_mode):
                        raise ValueError(f"{folder} に通常の SKILL.md がありません。既存の内容を確認してください。")
                manifests.append(manifest)
        if self.read_only:
            self.note("導入状況のみ確認しました。配布元の最新版は照会していません。")
            return "済" if all(path.is_file() for path in manifests) else "未設定"
        require_sources("外部スキルのインストーラー", [SKILL_INSTALLER])
        env = {**os.environ, "HOME": str(self.home), "USERPROFILE": str(self.home)}
        target = "copilot"
        if "kiro" in self.skill_homes:
            target = "all"
            env["KIRO_HOME"] = str(self.skill_homes["kiro"])
        result = subprocess.run(
            [str(self.python), "-B", str(SKILL_INSTALLER), "--agent", target, "--keep-extra-files", "--only", *names],
            env=env,
        )
        missing = [str(path.parent) for path in manifests if not path.is_file()]
        if result.returncode or missing:
            raise ValueError(f"外部スキルの導入・更新を確認してください（終了コード {result.returncode}、"
                             f"未導入 {', '.join(missing) or 'なし'}）。")
        return "済"

    # ---- 全体

    def run(self) -> bool:
        """導入・更新する。途中で失敗したら、後の設定に進ませないよう False を返す。"""
        self.step("goalie", self.install_goalie)
        self.step("change-watch", self.install_change_watch)
        self.step("Teams 依頼の受付", self.install_bridge)
        self.step("スキル", self.install_skills)
        if self.external_skills:
            self.step("外部スキル", self.install_external_skills)
        return not self.failed


def run_deployed(root: Path, code: str, *args: str, **kwargs) -> subprocess.CompletedProcess:
    """配置したコピーのモジュールで code を動かす。読み込み済みの clone 側のモジュールは使わない。"""
    return subprocess.run([sys.executable, "-B", "-c", code, *args], cwd=root / "tools/goalie",
                          env={**os.environ, "PYTHONIOENCODING": "utf-8"}, **kwargs)


def regenerate(root: Path, hub: Path) -> int:
    """前回の設定のまま、設定ファイルとプロンプトを新しい版に合わせる。"""
    result = run_deployed(root, "import sys, system_setup; sys.exit(system_setup.regenerate(sys.argv[1]))", str(hub),
                          stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace")
    for line in result.stdout.splitlines():
        if line.startswith("  ! "):
            print(line)
    if result.returncode:
        print(result.stderr.strip()[-2000:] or f"詳しくは {hub / 'setup-report.md'} を確認してください。", file=sys.stderr)
    print(f"[{'要確認' if result.returncode else '済'}] 設定の再生成（{(hub / 'setup-report.md').as_posix()}）")
    return result.returncode


def run_setup(root: Path) -> int:
    """配置した goalie の設定の画面を、この端末で開く。"""
    return subprocess.run([sys.executable, "-B", str(root / "tools/goalie/goalie.py"), "system", "setup"]).returncode


def previous_settings(home: Path) -> tuple["Path | None", dict]:
    """前回設定したハブと、その設定。読めなければ空にする。"""
    hub = system_setup.last_hub(home)
    if hub is None:
        return None, {}
    try:
        settings = system_setup.read_object(hub / ".copilot-jobs/setup-state.json").get("settings")
    except (OSError, ValueError, RecursionError):
        settings = None
    return hub, settings if isinstance(settings, dict) else {}


def can_regenerate(root: Path, hub: "Path | None") -> bool:
    """前回と同じ clone・基準フォルダの更新か。違えば、設定の画面で人が確かめる。"""
    if hub is None:
        return False
    try:
        settings = auto_update.settings_for(hub)
        return path_for(settings["update_source"]).resolve() == REPO and path_for(settings["root_dir"]).resolve() == root.resolve()
    except (OSError, ValueError):
        return False


def choose_skills(installer: Installer, names, selected: list[str]) -> None:
    external = names is EXTERNAL_SKILLS
    while True:
        print(f"\n{'外部スキル' if external else 'リポジトリ内スキル'}")
        print("番号で選択・解除します（複数はカンマ区切り）。")
        if external:
            print("0 で外部スキルをすべて解除します。配布元から取得し、導入済みのスキルも更新します。")
        else:
            print(f"標準スキル　{'、'.join(STANDARD_SKILLS)}")
        for number, name in enumerate(names, 1):
            label, usage = (EXTERNAL_SKILL_FIELDS if external else LOCAL_SKILL_FIELDS)[name]
            cli = f"（{SKILL_CLI[name]}）" if name in SKILL_CLI else ""
            print(f"  {number}. {label}{cli}: {'選択中' if name in selected else '未選択'}")
            print(f"     {usage}")
        answer = input("番号: 変更 / Enter: 戻る > ").strip()
        if not answer:
            return
        numbers = [part.strip() for part in answer.split(",")]
        if external and answer == "0":
            selected.clear()
        elif all(part.isdecimal() and 1 <= int(part) <= len(names) for part in numbers):
            for name in (names[number - 1] for number in dict.fromkeys(map(int, numbers))):
                selected.remove(name) if name in selected else selected.append(name)
        else:
            print("表示された番号を入力してください。")


def confirm(installer: Installer, source: str) -> "Installer | None":
    """導入する内容を見せ、Enter で確定する。中止なら None。"""
    while True:
        homes = "、".join(str(path / "skills") for path in installer.skill_homes.values())
        print("\n導入・更新する内容")
        print(f"  1. 基準フォルダ: {installer.root.as_posix()}（{source}）")
        print(f"  2. 外部スキル: {'、'.join(installer.external_skills) or '選択なし'}")
        print(f"  3. リポジトリ内スキル: 自動 {len(STANDARD_SKILLS)}個、追加 {'、'.join(installer.local_skills) or 'なし'}")
        print(f"  スキルの導入・更新先　{homes}（配布ファイルは置き換え、設定値は保持）")
        cli = [name for name in installer.external_skills if name in SKILL_CLI]
        if cli:
            print(f"  {'、'.join(cli)} は CLI も導入・更新します（npm / PyPI）。")
        answer = input("Enter: この内容で導入 / 番号: 変更 / c: 変わる内容を見る（変更なし） / q: 中止 > ").strip().lower()
        if not answer:
            return installer
        if answer == "q":
            return None
        if answer == "c":
            Installer(installer.root, external_skills=installer.external_skills,
                      local_skills=installer.local_skills, read_only=True).run()
        elif answer == "1":
            chosen = input("基準フォルダ（Enter: 変更しない） > ").strip().strip('"')
            if chosen:
                installer = Installer(path_for(chosen), external_skills=installer.external_skills,
                                      local_skills=installer.local_skills)
                source = "変更"
        elif answer == "2":
            choose_skills(installer, EXTERNAL_SKILLS, installer.external_skills)
        elif answer == "3":
            choose_skills(installer, LOCAL_SKILLS, installer.local_skills)
        else:
            print("Enter、1 から 3 の番号、c、q のいずれかを入力してください。")


def start() -> int:
    if not system_setup.interactive():
        print("install.py は端末で起動してください（置き場所とスキルを選んで導入します）。", file=sys.stderr)
        return 2
    home = system_setup.setup_home()
    hub, settings = previous_settings(home)
    record = system_setup.install_record(home)
    saved = settings.get("root_dir")
    root, source = ((path_for(saved), "前回") if isinstance(saved, str) and saved
                    else (path_for(system_setup.recommended_root(os.name == "nt")), "既定"))
    chosen = next((names for names in (record.get("local_skills"), settings.get("local_skills"))
                   if isinstance(names, list)), LOCAL_SKILLS)
    external = record.get("external_skills")
    installer = confirm(Installer(root, local_skills=chosen,
                                  external_skills=[name for name in EXTERNAL_SKILLS
                                                   if not isinstance(external, list) or name in external]), source)
    if installer is None:
        print("中止しました。ファイルは変更していません。")
        return 130
    print()
    if not installer.run():
        print("導入を完了できませんでした。上の内容を直してからやり直してください。設定は変更していません。", file=sys.stderr)
        return 1
    system_setup.remember(home, install={"source": str(REPO), "local_skills": installer.local_skills,
                                         "external_skills": installer.external_skills})
    update_source = settings.get("update_source")
    if isinstance(update_source, str) and update_source and path_for(update_source).resolve() != REPO:
        print(f"\n自動更新の更新元は前回の {update_source} のままです。この clone に変えるときは、続く設定の画面で選んでください。")
    if can_regenerate(installer.root, hub):
        return regenerate(installer.root, hub)
    print("\n続けて設定します（goalie system setup）。\n", flush=True)
    return run_setup(installer.root)


def main(argv: "list[str] | None" = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    if sys.argv[1:] if argv is None else argv:
        print("install.py はオプションを取りません。引数なしで起動し、画面の中で選びます。", file=sys.stderr)
        return 2
    try:
        return start()
    except (EOFError, KeyboardInterrupt):
        print("\n中断しました。もう一度起動するとやり直せます。", file=sys.stderr)
        return 130
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.exit(main())
