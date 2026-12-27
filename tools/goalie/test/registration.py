"""テストの明示登録: ウィザードの「検査・設定コマンドを承認・登録する」で人が y と答えたのと同じ登録をする。

setup_wizard.configured_candidates が作る案（人に見せる内容）を、check_gate.save_configured で承認台帳に保存する。
本番の経路は自動で登録しない（登録はウィザードの対話だけ）。テストで正当な実行を確かめるときはこれを呼ぶ。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import check_gate  # noqa: E402
import setup_wizard  # noqa: E402


def register(hub, *keys: str) -> "list[str]":
    """hub（ハブ・ワークスペース・目標のフォルダ）の設定コマンドを明示登録する。keys を渡したら、対象キーに
    その文字列を含むものだけ。登録できない案があれば AssertionError（理由つき。deny のコマンドは飛ばす）。
    登録したキーを返す。"""
    done = []
    for item in setup_wizard.configured_candidates(Path(hub)):
        if keys and not any(k in item["key"] for k in keys):
            continue
        if item["spec"] is None:
            continue   # deny のコマンドなど、登録の対象にならないもの（ウィザードも聞かない）
        if item["plan"] is None:
            raise AssertionError(f"{item['key']} を登録できません: {item['problem']}")
        check_gate.save_configured(item["box"], item["plan"])
        done.append(item["key"])
    return done
