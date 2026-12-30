"""agent-batch から導入元の clone を更新し、新しい版の導入と設定の作り直しを別プロセスで動かす。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

# 人が goalie system setup を実行したときの出所。無人実行はこれと一致したときだけ pull する。
SOURCE = Path(".goalie/config/auto-update-source.json")
SOURCE_VERSION = 1
PINNED_PATHS = ("update_source", "update_vault", "dagu", "root_dir")
RERUN = "goalie system setup を端末で開き、更新元のフォルダを確かめて設定を確定してください"


def settings_for(hub: Path) -> dict:
    state = json.loads((hub / ".copilot-jobs/setup-state.json").read_text(encoding="utf-8-sig"))
    if not isinstance(state, dict) or not isinstance(state.get("settings"), dict):
        raise ValueError("初期設定の記録が読めません")
    settings = state["settings"]
    for key in ("hub", "root_dir", "update_source", "update_vault", "dagu"):
        value = settings.get(key)
        if not isinstance(value, str) or not Path(value).is_absolute() or not Path(value).is_dir():
            raise ValueError(f"前回の {key} を確認できません。clone の install.py を実行してください")
    if Path(settings["hub"]).resolve() != hub.resolve():
        raise ValueError("初期設定のハブが一致しません")
    if not isinstance(settings.get("local_skills"), list):
        raise ValueError("前回のスキル選択を確認できません")
    return settings


def run_git(repo: Path, *args: str) -> bytes:
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never")
    env.setdefault("GIT_SSH_COMMAND", "ssh -o BatchMode=yes")
    # clone に置かれたフックを動かさない。いま作った一時フォルダの中なら、確実に存在しない場所を指せる。
    with tempfile.TemporaryDirectory(prefix="goalie-update-") as folder:
        hooks = (Path(folder) / "no-hooks").as_posix()
        result = subprocess.run(["git", "-c", f"core.hooksPath={hooks}", *args], cwd=repo, env=env,
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=180)
    if result.returncode:
        # リモート URL や資格情報を含み得る Git の出力を Dagu に流さない。
        raise ValueError(f"git {args[0]} に失敗しました。追跡先・認証・履歴を確認してください")
    return result.stdout.strip()


def source_of(repo: Path) -> dict:
    """いま git pull が取りに行く先。URL は insteadOf を展開した後の実効値。"""
    if not (repo / ".git").is_dir() or run_git(repo, "rev-parse", "--show-prefix"):
        raise ValueError("更新元が Git clone のルートではありません")
    branch = os.fsdecode(run_git(repo, "symbolic-ref", "--short", "HEAD"))
    remote = os.fsdecode(run_git(repo, "config", "--get", f"branch.{branch}.remote"))
    merge = os.fsdecode(run_git(repo, "config", "--get-all", f"branch.{branch}.merge"))
    if len(merge.splitlines()) != 1:
        raise ValueError("更新元の追跡先を 1 つに決められません")
    return {"remote_url": os.fsdecode(run_git(repo, "ls-remote", "--get-url", remote)), "branch": merge}


def record_source(hub: Path, settings: dict) -> None:
    """人が goalie system setup を実行したときだけ呼ぶ。無人の自動更新からは呼ばない。"""
    import runner

    paths = {key: str(Path(settings[key]).resolve()) for key in PINNED_PATHS}
    runner.write_export_json(hub / SOURCE, {"version": SOURCE_VERSION, **paths,
                                            **source_of(Path(paths["update_source"]))})


def pinned_settings(hub: Path) -> tuple[dict, dict]:
    """前回の設定と出所の記録。LLM も書ける前回の設定が、人の記録と違えば止める。"""
    try:
        pin = json.loads((hub / SOURCE).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        pin = None
    if (not isinstance(pin, dict) or type(pin.get("version")) is not int or pin["version"] != SOURCE_VERSION
            or not all(isinstance(pin.get(key), str) and pin[key] for key in (*PINNED_PATHS, "remote_url", "branch"))):
        raise ValueError(f"更新元の記録がないか読めません。{RERUN}")
    settings = settings_for(hub)
    for key in PINNED_PATHS:
        # 記録側は解決し直さない。記録した場所が後からリンクに替わった場合も不一致にする。
        if Path(settings[key]).resolve() != Path(pin[key]):
            raise ValueError(f"前回の {key} が、人が確定した記録と一致しません。{RERUN}")
    return settings, pin


def check_remote(repo: Path, pin: dict) -> None:
    # URL は資格情報を含み得るので、どちらの値も出さない。
    if any(pin[key] != value for key, value in source_of(repo).items()):
        raise ValueError(f"更新元の追跡先が、人が確定した記録と一致しません。{RERUN}")


def pull(repo: Path) -> None:
    def git(*args: str) -> bytes:
        return run_git(repo, *args)

    if git("rev-parse", "--show-prefix"):
        raise ValueError("更新元がリポジトリのルートではありません")
    if git("status", "--porcelain", "--untracked-files=normal"):
        raise ValueError("更新元に未コミットの変更があります")
    before = git("rev-parse", "HEAD")
    git("pull", "--ff-only", "--no-rebase")
    after = git("rev-parse", "HEAD")
    # ローカルだけが先に進んでいる場合も pull は成功する。
    if after != git("rev-parse", "@{upstream}"):
        raise ValueError("更新元に追跡先と異なるコミットがあります")
    git("ls-files", "--error-unmatch", "tools/goalie/auto_update.py", "tools/goalie/install.py")
    print(f"auto_update: {before[:12].decode()} → {after[:12].decode()}", file=sys.stderr)


def main(argv: list[str]) -> int:
    import runner
    import stages

    hub = Path(argv[0]).resolve()
    settings, pin = pinned_settings(hub)
    repo = Path(settings["update_source"])
    if not (repo / ".git").is_dir():
        raise ValueError("初期設定に使った Git clone がありません")
    # batch の排他はハブごと。別ハブから同じ clone を同時に更新することも防ぐ。
    with runner.result_export_lock(repo / ".git/goalie-update.lock"):
        with runner.result_export_lock(hub / stages.UPDATE_LOCK, blocking=True):
            check_remote(repo, pin)
            pull(repo)
            # 差分なしでも実行する。前回 pull 後に中断した場合もここで再開できる。
            # 読み込み済みの旧モジュールを再利用せず、引数はコードと分けて渡す。
            code = "import sys, auto_update; sys.exit(auto_update.apply_update(sys.argv[1]))"
            result = subprocess.run([sys.executable, "-B", "-c", code, str(hub)], cwd=repo / "tools/goalie",
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    env=dict(os.environ, PYTHONIOENCODING="utf-8"))
            if result.returncode:
                print("auto_update: 導入か設定に失敗しました。上の表示とハブの setup-report.md を確認してください",
                      file=sys.stderr)
                return 1
    return 0


def apply_update(directory: str) -> int:
    """pull した後の clone で、導入し直してから設定を作り直す。"""
    import install

    hub = Path(directory)
    # 別プロセスで設定を読み直すので、pull の間に書き換えられていないかもう一度照合する。
    settings, _ = pinned_settings(hub)
    if install.REPO != Path(settings["update_source"]).resolve():
        raise ValueError("初期設定に使った clone と一致しません")
    root = Path(settings["root_dir"]).resolve()
    # 外部スキルは配布元から取得するため、無人では更新しない。
    installer = install.Installer(root, local_skills=settings["local_skills"], external_skills=())
    done = installer.run()
    for alert in installer.alerts:   # 標準出力は捨てられるので、対処が要ることだけを残す。
        print(f"auto_update: {alert}", file=sys.stderr)
    return install.regenerate(root, hub) if done else 1
