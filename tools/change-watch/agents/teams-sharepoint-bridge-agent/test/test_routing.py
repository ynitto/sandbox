"""投稿の中身で宛先を振る: 投稿の #名前 → フローの target → チャンネル → キーワード → ハブのセッション → 既定。

ハブがあるときは、本物の goalie.py でハブの受け箱に置き、選ぶ指示・route・振る指示までをたどる。
"""
from __future__ import annotations

import importlib.util
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("teams_bridge", HERE / "teams_bridge.py")
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)
JOBS_PY = HERE.parents[2] / "goalie" / "goalie.py"
sys.path.insert(0, str(JOBS_PY.parent))
import goalie  # noqa: E402
import runner as jobs  # noqa: E402

REQUEST_ID = "req-1"


def call(module, *argv) -> "tuple[int, str, str]":
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = module.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class RoutingTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()   # Windows の短い名前を正式な形にそろえる
        self.app, self.docs, self.ops, self.hub = (self.root / n for n in ("app", "docs", "ops", "hub"))
        for folder in (self.app, self.docs, self.ops, self.hub):
            folder.mkdir()
        self.path = self.root / f"{REQUEST_ID}.json"
        self.targets = self.root / "targets.json"
        self.ledger = self.root / "state" / "submitted.json"
        self.config = {
            "default": "app",
            "targets": {
                "app": {"dir": str(self.app), "gitlab_project": "g/app", "mode": "issue",
                        "description": "業務アプリのコードと不具合", "keywords": ["バグ", "画面"]},
                "docs": {"dir": str(self.docs), "gitlab_project": "g/docs", "mode": "commit",
                         "description": "手順書とマニュアル", "keywords": ["マニュアル", "手順書"],
                         "channels": ["ch-docs"]},
                "ops": {"dir": str(self.ops), "gitlab_project": "g/ops", "mode": "issue",
                        "description": "障害の対応と再発防止", "keywords": ["障害"]},
            },
        }
        self.write(text="お願いします")

    def write(self, text: str, **extra) -> None:
        request = {"request_id": REQUEST_ID, "team_id": "t", "channel_id": "ch-general", "message_id": "m-1",
                   "author": "依頼者", "posted_at": "2026-11-23T12:00:00Z", "text": text, **extra}
        self.path.write_text(json.dumps(request, ensure_ascii=False), encoding="utf-8")
        self.targets.write_text(json.dumps(self.config, ensure_ascii=False), encoding="utf-8")

    def dry(self) -> dict:
        code, out, err = call(bridge, "submit", "--path", str(self.path), "--targets", str(self.targets),
                              "--ledger", str(self.ledger), "--jobs-py", str(JOBS_PY), "--dry-run")
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def route(self) -> "tuple[str, str]":
        r = self.dry()["route"]
        return r["target"], r["reason"]

    # -- 決まる順

    def test_explicit_tag_wins(self):
        self.write(text="#docs 障害の手順を直して")
        self.assertEqual(self.route(), ("docs", "投稿で指定（#docs）"))
        self.write(text="\n【ops】 マニュアルの件", target="app")
        self.assertEqual(self.route(), ("ops", "投稿で指定（【ops】）"))

    def test_unknown_tag_is_ignored(self):
        self.write(text="#nothing マニュアルを直して")
        self.assertEqual(self.route(), ("docs", "キーワード（マニュアル）"))

    def test_flow_target_before_rules(self):
        self.write(text="マニュアルを直して", target="ops")
        self.assertEqual(self.route(), ("ops", "フローで指定"))

    def test_channel(self):
        self.write(text="画面のバグ", channel_id="ch-docs")
        self.assertEqual(self.route(), ("docs", "投稿したチャンネル"))

    def test_keywords_unique_best(self):
        self.write(text="画面にバグがある。マニュアルにも書いて")
        self.assertEqual(self.route(), ("app", "キーワード（バグ・画面）"))

    def test_no_hub_falls_back_to_default(self):
        self.write(text="来週の打ち合わせの資料を作って")
        self.assertEqual(self.route(), ("app", "既定の宛先"))
        self.write(text="障害のマニュアル")                 # 同点も、ハブが無ければ既定
        self.assertEqual(self.route(), ("app", "既定の宛先"))

    def test_hub_gets_the_rest(self):
        self.config["hub"] = str(self.hub)
        self.write(text="来週の打ち合わせの資料を作って")
        out = self.dry()
        self.assertEqual(out["route"]["target"], "auto")
        self.assertEqual(out["route"]["choices"], ["app", "docs", "ops"])
        self.assertIn("--to", out["command"])
        self.assertEqual(out["command"][out["command"].index("--to") + 1], "auto")
        self.assertEqual(out["command"][out["command"].index("--dir") + 1], str(self.hub))
        self.assertNotIn("g/app", out["prompt"])             # 宛先ごとの続きは候補に持たせる
        self.write(text="障害のマニュアル")                  # 同点の 2 つだけを候補にする
        self.assertEqual(self.dry()["route"]["choices"], ["docs", "ops"])

    def test_hub_with_decided_target_dispatches(self):
        self.config["hub"] = str(self.hub)
        self.write(text="#ops ログを見て")
        out = self.dry()
        cmd = out["command"]
        self.assertEqual((cmd[cmd.index("--dir") + 1], cmd[cmd.index("--to") + 1]), (str(self.hub), str(self.ops)))
        self.assertIn("宛先: ops（投稿で指定（#ops））", out["prompt"])

    def test_relative_hub_is_invalid(self):
        self.config["hub"] = "hub"
        self.write(text="x")
        code, out, _ = call(bridge, "check-file", "--path", str(self.path), "--targets", str(self.targets),
                            "--ledger", str(self.ledger))
        self.assertEqual(out.strip(), "invalid")

    # -- ハブの受け箱をたどる

    def use_hub_file(self) -> None:
        """宛先表をハブの受け箱に置く（goalie の振り先の表と同じファイル）。hub は書かない。"""
        self.targets = self.hub / ".copilot-jobs" / "targets.json"
        self.targets.parent.mkdir(parents=True)
        self.config["targets"]["scratch"] = {"dir": str(self.ops)}   # Teams 以外から振るために登録した振り先
        self.write(text="お願いします")

    def test_hub_is_inferred_from_file_location(self):
        self.use_hub_file()
        self.write(text="来週の打ち合わせの資料を作って")
        out = self.dry()
        self.assertEqual(out["command"][out["command"].index("--dir") + 1], str(self.hub))
        self.assertEqual(out["route"]["choices"], ["app", "docs", "ops"])   # scratch は Teams の宛先ではない
        self.write(text="#scratch これは振れない")
        self.assertEqual(self.dry()["route"]["target"], "auto")

    def test_machine_allowlist(self):
        self.use_hub_file()
        self.config["targets"]["app"] = {"dir": str(self.app), "mode": "result"}
        route = {"target": "app", "machine": "review", "team_id": "t", "channel_id": "ch-general"}
        self.config["teams_machines"] = {"audit": route}
        self.write("確認", machine="unknown", dir=str(self.ops))
        cmd = self.dry()["command"]
        self.assertEqual(cmd[cmd.index("--to") + 1], str(self.app))
        self.assertEqual(cmd[cmd.index("--machine") + 1], "review")
        self.assertIn("--machine-only", cmd)
        self.config["teams_machines"]["fix"] = dict(route, machine="fix")
        self.write("【fix】確認")
        self.assertEqual(self.dry()["route"]["machine"], "fix")
        self.write("確認", target="audit")
        self.assertEqual(self.dry()["route"]["machine"], "review")

        def rejected(text, **extra):
            self.write(text, **extra)
            code, _, err = call(bridge, "submit", "--path", str(self.path), "--targets", str(self.targets),
                                "--ledger", str(self.ledger), "--dry-run")
            self.assertEqual(code, 2, err)

        rejected("障害のマニュアル")
        rejected("#docs 確認")
        rejected("#audit 確認", channel_id="other")
        rejected("#audit 確認", team_id="other")
        rejected("#audit 確認", target="fix")
        rejected("#audit/other 確認")
        route["machine"] = "../escape"
        rejected("#audit 確認")
        route["machine"] = "review"
        self.config["targets"]["app"]["steps"] = False
        rejected("#audit 確認")
        self.config["targets"]["app"] = {"dir": str(self.hub), "mode": "result"}
        rejected("#audit 確認")
        self.config["teams_machines"] = {}
        rejected("#docs 確認")

    def test_flow_target_overrides_machine_table(self):
        self.use_hub_file()
        self.config["teams_machines"] = {"audit": {"target": "app", "machine": "review", "team_id": "t",
                                                    "channel_id": "ch-general"}}
        self.write("資料を直して", target="scratch")
        out = self.dry()
        self.assertEqual(out["route"], {"target": "scratch", "reason": "フローで指定"})
        self.assertNotIn("--machine", out["command"])
        self.write("障害の資料を直して", target="auto")
        self.assertEqual(self.dry()["route"]["choices"], ["app", "docs", "ops", "scratch"])
        self.write("#docs 直して", target="auto")
        self.assertEqual(self.route()[0], "docs")

        self.write("資料を直して", target="auto")
        code, out, err = call(bridge, "submit", "--path", str(self.path), "--targets", str(self.targets),
                              "--ledger", str(self.ledger), "--jobs-py", str(JOBS_PY), "--python", sys.executable)
        self.assertEqual(code, 0, err)
        box, job_id = self.targets.parent, json.loads(out)["job"]
        meta = jobs.job_meta(box, "pending", job_id)
        self.assertEqual((meta["to"], meta["default"], meta["configured_route"]), ("auto", "app", True))
        self.assertIn("g/app", meta["choices"]["app"]["append"])
        self.assertEqual(json.loads(self.ledger.read_text(encoding="utf-8"))[REQUEST_ID]["teams"],
                         {"team_id": "t", "channel_id": "ch-general", "message_id": "m-1"})
        (box / "pending" / f"{job_id}.md").rename(box / "running" / f"{job_id}.md")
        jobs._write_result(box, job_id, "ok", "結果の要約\n\n## 作業の記録\n- 検索: 内部")
        outbox = self.root / "outbox"
        outbox.mkdir()
        code, _, err = call(goalie, "system", "jobs", "export", "--dir", str(self.hub), "--ledger",
                            str(self.ledger), "--outbox", str(outbox))
        self.assertEqual(code, 0, err)
        result = json.loads((outbox / f"{REQUEST_ID}.result.json").read_text(encoding="utf-8"))
        self.assertEqual(result["report"], "結果の要約")
        self.assertEqual(result["request"], json.loads(self.path.read_text(encoding="utf-8")))

    def test_flow_auto_needs_hub(self):
        self.write("x", target="auto")
        self.assertEqual(call(bridge, "check-file", "--path", str(self.path), "--targets", str(self.targets),
                              "--ledger", str(self.ledger))[1].strip(), "invalid")

    def test_machine_recovery_matches_original_route_and_request(self):
        self.use_hub_file()
        self.config["targets"]["app"] = {"dir": str(self.app), "mode": "result"}
        self.config["teams_machines"] = {
            "audit": {"target": "app", "machine": "review", "team_id": "t", "channel_id": "ch-general"}}
        self.write("#audit 確認")
        args = ["submit", "--require-machines", "--path", str(self.path), "--targets", str(self.targets),
                "--ledger", str(self.ledger), "--jobs-py", str(JOBS_PY)]
        code, out, err = call(bridge, *args)
        self.assertEqual(code, 0, err)
        self.ledger.unlink()
        self.write("#audit 別の内容")
        self.assertEqual(call(bridge, *args)[0], 2)
        self.assertFalse(self.ledger.exists())
        self.write("#audit 確認")
        self.assertEqual(json.loads(call(bridge, *args)[1])["job"], json.loads(out)["job"])
        del self.config["teams_machines"]
        self.write("#docs 旧経路には送らない")
        self.assertEqual(call(bridge, *args)[0], 2)

    def test_end_to_end_through_hub(self):
        self.use_hub_file()
        self.write(text="先月の障害の再発防止策を手順書にまとめて")   # 障害・手順書 → 同点で ops と docs
        with patch.dict(bridge.os.environ, {"TEAMS_BRIDGE_GOALIE_JOB": ""}):
            code, out, err = call(bridge, "submit", "--path", str(self.path), "--targets", str(self.targets),
                                  "--ledger", str(self.ledger), "--python", sys.executable)
        self.assertEqual(code, 0, err)
        submitted = json.loads(out)
        self.assertEqual((submitted["status"], submitted["target"]), ("submitted", "auto"))
        job_id = submitted["job"]
        text = call(jobs, "next", "--dir", str(self.hub))[1]
        self.assertIn("- docs: 手順書とマニュアル", text)
        self.assertIn("- ops: 障害の対応と再発防止", text)
        self.assertNotIn("- app:", text)
        code, text, err = call(jobs, "route", "--dir", str(self.hub), "--id", job_id, "--to", "docs", "--why", "手順書にまとめる依頼")
        self.assertEqual(code, 0, err)
        self.assertIn(f"ローカルフォルダ {self.docs}", text)
        self.assertIn("結果を GitLab のプロジェクト `g/docs` にコミットして push してください", text)
        self.assertIn("宛先: docs（ハブのセッションが選んだ）", text)
        self.assertIn("<!-- teams-bridge:request=req-1 teams-message=m-1 -->", text)
        # 台帳が消えても、ハブの受け箱（振った依頼）からマーカーで見つけ直す
        call(jobs, "dispatched", "--dir", str(self.hub), "--id", job_id)
        self.ledger.unlink()
        code, out, _ = call(bridge, "submit", "--path", str(self.path), "--targets", str(self.targets),
                            "--ledger", str(self.ledger), "--jobs-py", str(JOBS_PY), "--python", sys.executable)
        self.assertEqual(json.loads(out)["job"], job_id)
        # 振り先の表も同じファイル。target add は Teams の項目を残して説明だけを変える
        code, _, err = call(goalie, "system", "targets", "add", "--dir", str(self.hub), "--to", str(self.docs),
                            "--name", "docs", "--description", "手順書")
        self.assertEqual(code, 0, err)
        kept = json.loads(self.targets.read_text(encoding="utf-8"))["targets"]["docs"]
        self.assertEqual((kept["gitlab_project"], kept["description"]), ("g/docs", "手順書"))

if __name__ == "__main__":
    unittest.main()
