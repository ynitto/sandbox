"""agent-batch から初期設定に使った clone を更新し、新しい版のウィザードを別プロセスで動かす。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys


def settings_for(hub: Path) -> dict:
    state = json.loads((hub / ".copilot-jobs/setup-state.json").read_text(encoding="utf-8-sig"))
    if not isinstance(state, dict) or not isinstance(state.get("settings"), dict):
        raise ValueError("初期設定の記録が読めません")
    settings = state["settings"]
    for key in ("hub", "root_dir", "update_source", "update_vault", "dagu"):
        value = settings.get(key)
        if not isinstance(value, str) or not Path(value).is_absolute() or not Path(value).is_dir():
            raise ValueError(f"前回の {key} を確認できません。clone からウィザードを再実行してください")
    if Path(settings["hub"]).resolve() != hub.resolve():
        raise ValueError("初期設定のハブが一致しません")
    if not isinstance(settings.get("local_skills"), list):
        raise ValueError("前回のスキル選択を確認できません")
    return settings


def pull(repo: Path) -> None:
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never")
    env.setdefault("GIT_SSH_COMMAND", "ssh -o BatchMode=yes")

    def git(*args: str) -> bytes:
        result = subprocess.run(["git", *args], cwd=repo, env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=180)
        if result.returncode:
            # リモート URL や資格情報を含み得る Git の出力を Dagu に流さない。
            raise ValueError(f"git {args[0]} に失敗しました。追跡先・認証・履歴を確認してください")
        return result.stdout.strip()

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
    git("ls-files", "--error-unmatch", "tools/goalie/auto_update.py", "tools/goalie/setup_wizard.py")
    print(f"auto_update: {before[:12].decode()} → {after[:12].decode()}", file=sys.stderr)


def main(argv: list[str]) -> int:
    import runner
    import stages

    hub = Path(argv[0]).resolve()
    repo = Path(settings_for(hub)["update_source"])
    if not (repo / ".git").is_dir():
        raise ValueError("初期設定に使った Git clone がありません")
    # batch の排他はハブごと。別ハブから同じ clone を同時に更新することも防ぐ。
    with runner.result_export_lock(repo / ".git/goalie-update.lock"):
        with runner.result_export_lock(hub / stages.UPDATE_LOCK, blocking=True):
            pull(repo)
            # 差分なしでも実行する。前回 pull 後に中断した場合もここで再開できる。
            # 読み込み済みの旧モジュールを再利用せず、引数はコードと分けて渡す。
            code = "import sys, auto_update; sys.exit(auto_update.apply_update(sys.argv[1]))"
            result = subprocess.run([sys.executable, "-B", "-c", code, str(hub)], cwd=repo / "tools/goalie",
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    env=dict(os.environ, PYTHONIOENCODING="utf-8"))
            if result.returncode:
                print("auto_update: ウィザードに失敗しました。ハブの setup-report.md を確認してください",
                      file=sys.stderr)
                return 1
    return 0


def apply_update(directory: str) -> int:
    import setup_wizard

    hub = Path(directory)
    settings = settings_for(hub)
    if setup_wizard.REPO != Path(settings["update_source"]).resolve():
        raise ValueError("初期設定に使った clone と一致しません")
    options = setup_wizard.Options(yes=True, hub=str(hub), obsidian_vault=settings["update_vault"],
                                   dagu_dir=settings["dagu"], external_skills=())
    wizard = setup_wizard.Wizard(options)
    wizard.local_skills = [name for name in setup_wizard.LOCAL_SKILLS if name in settings["local_skills"]]
    return wizard.run()
