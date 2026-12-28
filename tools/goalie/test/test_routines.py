"""業務係: 手持ちのステートマシンを選んで回す・無ければ作って試運転して登録する・記録から直して版を上げる・戻す。

statemachine-use はリポジトリの本物を一時フォルダへ写して使う（下書きの検証は本物の run_machine.py --dry-run）。
ステートを回すアプリ役はテストが演じる（outbox に結果を書く）。
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import goalie  # noqa: E402
import routines  # noqa: E402

REPO = HERE.parents[1]
T0 = 1_800_000_000.0

WORKFLOW = """\
name: 月次の報告
description: 月次の売上の報告を作って送る
initial_state: make
inputs:
  month:
    label: 対象の月
    type: month
states:
  make:
    action_file: actions/make.md
  send:
    action_file: actions/send.md
  complete:
    terminal: true
transitions:
  - from: make
    to: send
  - from: send
    to: complete
"""


def run(*argv: str, stdin: str = "") -> "tuple[int, str]":
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()), \
            mock.patch.object(sys, "stdin", io.StringIO(stdin)):
        code = goalie.main(list(argv))
    return code, out.getvalue().strip()


def write_machine(folder: Path, body: str = WORKFLOW) -> None:
    (folder / "actions").mkdir(parents=True, exist_ok=True)
    (folder / "workflow.yaml").write_text(body, encoding="utf-8")
    (folder / "actions" / "make.md").write_text("`report-maker` スキルで {{month}} の報告を作る。\n", encoding="utf-8")
    (folder / "actions" / "send.md").write_text("`mailer` スキルで報告を送る。\n", encoding="utf-8")


class RoutineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.skills = self.root / "skills"
        shutil.copytree(REPO / ".github" / "skills" / "statemachine-use", self.skills / "statemachine-use",
                        ignore=shutil.ignore_patterns("tests", "__pycache__"))
        for name in ("report-maker", "mailer", "skill-selector"):
            (self.skills / name / "scripts").mkdir(parents=True)
            (self.skills / name / "SKILL.md").write_text(f"---\nname: {name}\n---\n", encoding="utf-8")
            (self.skills / name / "scripts" / "main.py").write_text("print('ok')\n", encoding="utf-8")
        self.source = self.root / "repo" / ".statemachine"
        write_machine(self.source / "monthly-report")
        self.d = self.root / "goals" / "work"
        self.assertEqual(run("goal", "init", "--dir", str(self.d), "--name", "業務")[0], 0)
        self.set_policy(routines={"skills_dirs": [str(self.skills)], "sources": [str(self.source)],
                                  "write_skills": ["mailer"]})
        self.at = T0
        self.assertEqual(self.tick(), "wake: start")
        self.propose({"kind": "note", "body": "始めた"})
        self.act()

    def tearDown(self):
        self.tmp.cleanup()

    # -- 道具

    def set_policy(self, **kw) -> None:
        policy = json.loads((self.d / "policy.json").read_text(encoding="utf-8"))
        policy.update(kw)
        (self.d / "policy.json").write_text(json.dumps(policy, ensure_ascii=False), encoding="utf-8")

    def state(self) -> dict:
        return json.loads((self.d / "state.json").read_text(encoding="utf-8"))

    def registry(self) -> dict:
        return routines.load_registry(self.d)

    def step(self) -> float:
        self.at += 60
        return self.at

    def tick(self) -> str:
        code, out = run("goal", "tick", "--dir", str(self.d), "--now", str(self.step()))
        self.assertEqual(code, 0)
        return out

    def act(self) -> str:
        code, out = run("goal", "act", "--dir", str(self.d), "--now", str(self.step()))
        self.assertEqual(code, 0)
        return Path(out).read_text(encoding="utf-8") if out else ""

    def propose(self, *props: dict) -> None:
        for i, prop in enumerate(props, 1):
            (self.d / "outbox" / f"{i:02d}.json").write_text(json.dumps(prop, ensure_ascii=False), encoding="utf-8")

    def reply(self, text: str) -> str:
        change = json.dumps({"kind": "appeared", "key": "1", "record": {
            "id": 1, "body": f"【業務】{text}", "system": False, "author": {"username": "me"}}}, ensure_ascii=False)
        code, out = run("posts", "event", "--root", str(self.root / "goals"), "--change", change)
        self.assertEqual(code, 0)
        return out

    def prompt(self) -> str:
        return (self.d / ".goalie" / "prompt.md").read_text(encoding="utf-8")

    def hook(self, name: str, args: dict) -> "str | None":
        payload = {"toolName": name, "toolArgs": json.dumps(args), "cwd": str(self.d)}
        code, out = run("policy", "hook", stdin=json.dumps(payload))
        self.assertEqual(code, 0)
        return json.loads(out)["permissionDecisionReason"] if out else None

    def script(self, skill: str) -> str:
        return f'python "{self.skills / skill / "scripts" / "main.py"}" --x 1'

    def job(self) -> dict:
        return self.state()["routine"]

    def approve_last(self, text: str) -> str:
        aid = text.split("承認待ち ")[1].split(":")[0]
        self.assertEqual(self.reply(f"承認 {aid}"), "受けました: approved")
        return self.act()

    def run_existing(self) -> str:
        """手持ちの monthly-report を初めて使う（承認 → 実行の開始）。回しているジョブの id を返す。"""
        self.reply("10 月の報告を作って送って")
        self.assertEqual(self.tick(), "wake: events")
        prompt = self.prompt()
        self.assertIn("monthly-report: 月次の報告", prompt)
        self.assertIn("作業フォルダの絶対パス", prompt)
        self.assertIn("必須引数は推測せず", prompt)
        self.propose({"kind": "routine", "action": "run", "machine": "monthly-report", "inputs": {"month": "2026-10"},
                      "request": "10 月の報告"})
        text = self.act()
        self.assertIn("業務 monthly-report を使えるようにする（使うスキル: mailer（外へ書く）、report-maker）", text)
        self.approve_last(text)
        self.assertEqual(self.job()["mode"], "run")
        return self.job()["id"]

    def finish(self, rid: str, ok: bool = True, final: str = "complete", summary: str = "送りました") -> str:
        self.assertEqual(self.tick(), "wake: events")
        self.propose({"kind": "routine", "action": "result", "id": rid, "ok": ok, "final_state": final,
                      "summary": summary, "states": [{"state": "make", "output": "OK"}]})
        return self.act()

    # -- 定期見直し

    def review(self):
        code, out = run("goal", "review", "--dir", str(self.d), "--now", str(self.at))
        self.assertEqual(code, 0)
        report = json.loads((self.d / ".goalie" / "routines-review.json").read_text(encoding="utf-8"))
        self.assertEqual(report["reviewed_at"], self.at)
        self.assertIn(f"要見直し {sum(f['action'] == 'needs_review' for f in report['findings'])} 件", out)
        return report["findings"]

    def finish_months(self, *results):
        self.set_policy(wake_per_hour=0)   # 何か月分もの実行を短い時間に詰めて流す
        ids = []
        first_month = self.registry()["monthly-report"]["runs"]
        for index, (ok, final) in enumerate(results, first_month):
            self.propose({"kind": "routine", "action": "run", "machine": "monthly-report",
                          "inputs": {"month": f"2027-{index:02d}"}})
            self.act()
            rid = self.job()["id"]
            self.finish(rid, ok=ok, final=final)
            ids.append(rid)
        return ids

    def test_review_stale_failure(self):
        self.finish(self.run_existing(), ok=False, final="send")
        self.finish_months(*([(True, "complete")] * 2 + [(False, "make")] + [(True, "complete")] * 7))
        reg = self.registry()
        rec = reg["monthly-report"]
        self.assertEqual(rec["state_failures"], {"send": 1, "make": 1})
        findings = self.review()
        self.assertEqual([(f["kind"], f["action"]) for f in findings], [("stale_failure", "applied")])
        rec["state_failures"] = {"make": 1}
        self.assertEqual(self.registry(), reg)
        self.assertEqual(self.review(), [])

    def test_review_repeat_failure(self):
        first = self.run_existing()
        self.finish(first, ok=False, final="send")
        self.finish_months((True, "complete"))
        # 通常の処理が改善を積めなかった台帳を再現する。
        with mock.patch.object(routines, "queue_improve"):
            last, = self.finish_months((False, "send"))
        self.assertFalse(self.state().get("routine_queue"))
        findings = self.review()
        self.assertEqual([(f["kind"], f["action"], f["runs"]) for f in findings],
                         [("repeat_failure", "queued", [first, last])])
        queue = self.state()["routine_queue"]
        self.assertEqual([(q["name"], q["run"]) for q in queue], [("monthly-report", last)])
        self.assertEqual(self.review(), [])
        self.assertEqual(self.state()["routine_queue"], queue)
        self.act()
        self.assertEqual(self.job()["mode"], "improve")
        self.assertEqual(self.review(), [])
        self.assertFalse(self.state()["routine_queue"])
        self.propose({"kind": "routine", "action": "created", "id": self.job()["id"]})
        self.act()
        self.assertEqual(self.job()["mode"], "trial")
        os.utime(Path(self.job()["path"]) / "workflow.yaml", (self.at, self.at))
        self.assertEqual(self.review(), [])
        self.finish(self.job()["id"], final="complete")
        self.assertFalse(self.state()["routine_queue"])
        self.assertFalse(any(f["kind"] == "repeat_failure" for f in self.review()))

    def test_review_contradiction_and_orphan(self):
        first = self.run_existing()
        self.finish(first, ok=False, final="send")
        folder = self.d / ".goalie" / "runs"
        job = {"name": "monthly-report", "id": "r80", "mode": "run",
               "path": str(self.source / "monthly-report"), "inputs": {"month": "2026-10"}}
        routines.record_run(self.d, job, {"ok": True}, self.at)
        routines.record_run(self.d, {**job, "name": "retired", "id": "r81"}, {"ok": True}, self.at)
        routines.record_run(self.d, {**job, "name": "catalog-only", "id": "r82"}, {"ok": True}, self.at)
        write_machine(self.source / "catalog-only")
        orphan = folder / "retired" / "r81.json"
        original = orphan.read_bytes()
        (folder / "retired" / "r83.json").write_bytes(b"\xff")
        (folder / "retired" / "r84.json").write_text("[1, 2]", encoding="utf-8")
        (folder / "retired" / "r85.json").write_text("{", encoding="utf-8")

        findings = self.review()
        self.assertEqual([(f["kind"], f["machine"], f["action"], f["runs"]) for f in findings], [
            ("contradiction", "monthly-report", "needs_review", [first, "r80"]),
            ("orphan_run", "retired", "needs_review", ["r81"]),
        ])
        self.assertEqual(orphan.read_bytes(), original)
        self.at += 60
        self.assertEqual(self.review(), findings)
        _, status = run("goal", "show", "--dir", str(self.d))
        self.assertIn(f"見直し: {goalie.iso(self.at)}・要見直し 2 件", status)

    def test_review_stale_draft(self):
        rid = self.create_and_trial()
        workflow = Path(self.job()["path"]) / "workflow.yaml"
        os.utime(workflow, (self.at, self.at))
        self.at += routines.DRAFT_STALE_SEC
        findings = self.review()
        self.assertEqual([(f["kind"], f["action"], f["runs"]) for f in findings],
                         [("stale_draft", "needs_review", [])])
        self.finish(rid)
        finished = self.at
        self.at = finished + routines.DRAFT_STALE_SEC - 1
        self.assertEqual(self.review(), [])
        self.at += 1
        findings = self.review()
        self.assertEqual([(f["kind"], f["action"], f["runs"]) for f in findings],
                         [("stale_draft", "needs_review", [rid])])
        self.assertEqual(self.registry()["weekly-digest"]["draft"]["status"], "awaiting")

    def test_review_compares_json_inputs(self):
        job = {"name": "monthly-report", "mode": "run", "path": str(self.source / "monthly-report")}
        for i, (inputs, ok) in enumerate([
            ({"record": {"list": [1, 2], "active": True}}, True),
            ({"record": {"active": True, "list": [1.0, 2]}}, False),
            ({"record": {"list": [2, 1], "active": True}}, False),
            ({"record": {"list": [1, 2], "active": 1}}, False),
        ], 1):
            routines.record_run(self.d, {**job, "id": f"r{i}", "inputs": inputs}, {"ok": ok}, self.at)
        findings = self.review()
        self.assertEqual([(f["kind"], f["runs"]) for f in findings], [("contradiction", ["r1", "r2"])])

    def test_review_steady(self):
        self.finish(self.run_existing(), ok=False, final="send")
        ids = self.finish_months(*([(True, "complete")] * 10))
        reg = self.registry()
        self.assertEqual(reg["monthly-report"]["state_failures"], {"send": 1})
        findings = self.review()
        self.assertEqual([(f["kind"], f["action"], f["runs"]) for f in findings], [("steady", "applied", ids)])
        del reg["monthly-report"]["state_failures"]
        reg["monthly-report"]["steady"] = True
        self.assertEqual(self.registry(), reg)
        self.assertEqual(self.review(), [])
        _, status = run("goal", "show", "--dir", str(self.d))
        self.assertIn("10/11 回成功・安定", status)
        self.assertIn(f"見直し: {goalie.iso(self.at)}・要見直しなし", status)

    def test_review_steady_cleared_by_failure(self):
        self.finish(self.run_existing(), ok=False, final="send")
        self.finish_months(*([(True, "complete")] * 10))
        self.assertEqual([(f["kind"], f["action"]) for f in self.review()], [("steady", "applied")])
        self.assertTrue(self.registry()["monthly-report"]["steady"])
        self.finish_months((False, "send"))
        self.assertNotIn("steady", self.registry()["monthly-report"])
        _, status = run("goal", "show", "--dir", str(self.d))
        self.assertNotIn("安定", status)

    def test_review_stale_draft_unfinished_trial(self):
        self.create_and_trial()
        draft = Path(self.job()["path"])
        folder = self.d / ".goalie" / "runs" / "weekly-digest"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "r90.json").write_text(json.dumps(
            {"id": "r90", "machine": "weekly-digest", "mode": "trial", "path": str(draft),
             "inputs": {}, "ok": True}, ensure_ascii=False), encoding="utf-8")
        os.utime(draft / "workflow.yaml", (self.at, self.at))
        self.at += routines.DRAFT_STALE_SEC
        findings = self.review()
        self.assertEqual([(f["kind"], f["action"], f["runs"]) for f in findings],
                         [("stale_draft", "needs_review", [])])

    def test_review_stale_draft_outside_goal_ignored(self):
        self.publish_monthly_to_goal()
        outside = Path(self.tmp.name) / "outside"
        (outside).mkdir()
        (outside / "workflow.yaml").write_text("name: x\n", encoding="utf-8")
        os.utime(outside / "workflow.yaml", (self.at - routines.DRAFT_STALE_SEC, self.at - routines.DRAFT_STALE_SEC))
        reg = self.registry()
        reg["monthly-report"]["draft"] = {"status": "trial", "path": str(outside)}
        routines.save_registry(self.d, reg)
        self.assertEqual(self.review(), [])

    def test_review_repeat_failure_skipped_while_publish_pending(self):
        self.publish_monthly_to_goal()
        reg = self.registry()
        rec = reg["monthly-report"]
        rec["recent"] = [{"id": "r1", "ok": False}, {"id": "r2", "ok": False}, {"id": "r3", "ok": True}]
        rec["runs"], rec["ok"] = 3, 1
        routines.save_registry(self.d, reg)
        state = self.state()
        state["approvals"].append({"id": "a1", "action": "routine.publish",
                                  "proposal": {"machine": "monthly-report"}, "summary": "登録する",
                                  "created": "x", "created_ts": self.at, "status": "pending"})
        with goalie.locked(self.d):
            goalie.save_state(self.d, state)
        self.assertEqual(self.review(), [])
        self.assertFalse(self.state().get("routine_queue"))

    def test_review_keeps_first_seen(self):
        first = self.run_existing()
        self.finish(first, ok=False, final="send")
        job = {"name": "monthly-report", "id": "r80", "mode": "run",
               "path": str(self.source / "monthly-report"), "inputs": {"month": "2026-10"}}
        routines.record_run(self.d, job, {"ok": True}, self.at)
        findings = self.review()
        self.assertEqual([(f["kind"], f["first_seen"]) for f in findings],
                         [("contradiction", self.at)])
        self.at += 3600
        again = self.review()
        self.assertEqual(again[0]["first_seen"], self.at - 3600)

        path = self.d / ".goalie" / routines.REVIEW
        report = json.loads(path.read_text(encoding="utf-8"))
        del report["findings"][0]["first_seen"]
        path.write_text(json.dumps(report), encoding="utf-8")
        self.assertEqual(self.review()[0]["first_seen"], self.at)

        path.write_text("[]", encoding="utf-8")
        self.assertEqual(self.review()[0]["first_seen"], self.at)

    def test_review_disabled(self):
        self.set_policy(routines={})
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(goalie.main(["goal", "review", "--dir", str(self.d)]), 2)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("業務の見直し", err.getvalue())
        self.assertIn("skills_dirs", err.getvalue())
        self.assertFalse((self.d / ".goalie" / "routines-review.json").exists())

    # -- 手持ちのものを使う

    def test_shared_machine_prompt_uses_workspace_and_target_input(self):
        workspace = self.root / "業務係 workspace"
        target = self.root / "作業対象"
        machine = workspace / ".statemachine" / "report"
        job = {"id": "r1", "mode": "run", "path": str(machine), "inputs": {"target": str(target)}}
        prompt = "\n".join(routines.job_prompt(workspace, {}, {}, job, self.skills / "statemachine-use"))
        self.assertIn(f"の親 {workspace} でフォルダセッションを開いて実行する", prompt)
        self.assertIn(str(machine / "workflow.yaml"), prompt)
        self.assertIn(json.dumps(job["inputs"], ensure_ascii=False), prompt)
        self.assertIn("作業対象のフォルダは絶対パスで inputs の該当する引数に渡す", prompt)

    def test_existing_machine_needs_one_approval_then_runs(self):
        rid = self.run_existing()
        self.assertEqual(self.tick(), "wake: events")
        prompt = self.prompt()
        self.assertIn(f"今回は業務 {rid} の実行", prompt)
        self.assertIn('"month": "2026-10"', prompt)
        self.assertIn("--context に渡す JSON", prompt)
        self.assertIn("不足を結果に報告", prompt)
        self.assertIn(str(self.source / "monthly-report" / "workflow.yaml"), prompt)
        # 承認したスキルのスクリプトと statemachine-use は通し、ほかは止める
        self.assertIsNone(self.hook("powershell", {"command": self.script("report-maker")}))
        self.assertIsNone(self.hook("powershell", {"command": self.script("mailer")}))
        ns = self.skills / "statemachine-use" / "scripts" / "next_state.py"
        self.assertIsNone(self.hook("bash", {"command": f'python3 "{ns}" x.yaml --initial-state'}))
        self.assertIn("許していません", self.hook("bash", {"command": self.script("skill-selector")}))
        self.assertIn("許していません", self.hook("bash", {"command": self.script("report-maker") + " | tee x"}))
        self.assertIsNone(self.hook("view", {"path": str(self.source / "monthly-report" / "workflow.yaml")}))
        self.propose({"kind": "routine", "action": "result", "id": rid, "ok": True, "final_state": "complete",
                      "summary": "10 月の報告を送りました", "states": [{"state": "make", "output": "OK"}]})
        text = self.act()
        self.assertIn(f"業務 {rid}（monthly-report）: できました", text)
        rec = self.registry()["monthly-report"]
        self.assertEqual((rec["status"], rec["runs"], rec["ok"]), ("ready", 1, 1))
        record = json.loads((self.d / ".goalie" / "runs" / "monthly-report" / f"{rid}.json").read_text(encoding="utf-8"))
        self.assertEqual(record["inputs"], {"month": "2026-10"})
        self.assertIsNone(self.state()["routine"])
        # 2 回目は聞かずに始まる
        self.propose({"kind": "routine", "action": "run", "machine": "monthly-report", "inputs": {"month": "2026-11"}})
        self.assertEqual(self.act(), "")
        self.assertEqual(self.job()["inputs"], {"month": "2026-11"})

    def test_missing_inputs_are_asked(self):
        self.propose({"kind": "routine", "action": "run", "machine": "monthly-report", "inputs": {}})
        text = self.act()
        self.assertIn("入力が足りません: 対象の月（month）", text)
        self.assertIsNone(self.state().get("routine"))

    def test_changed_machine_needs_approval_again(self):
        rid = self.run_existing()
        self.finish(rid)
        (self.source / "monthly-report" / "actions" / "send.md").write_text("`mailer` スキルで全員に送る。\n", encoding="utf-8")
        self.propose({"kind": "routine", "action": "run", "machine": "monthly-report", "inputs": {"month": "2026-11"}})
        self.assertIn("承認待ち", self.act())

    def test_busy_and_unknown(self):
        self.run_existing()
        self.propose({"kind": "routine", "action": "run", "machine": "monthly-report", "inputs": {"month": "x"}},
                     {"kind": "routine", "action": "run", "machine": "nothing"},
                     {"kind": "routine", "action": "result", "id": "r99", "ok": True})
        self.act()
        why = [json.loads(x).get("why", "") for x in (self.d / "journal.jsonl").read_text(encoding="utf-8").splitlines()][-3:]
        self.assertIn("進行中", why[0])
        self.assertIn("進行中", why[1])
        self.assertIn("id が違う", why[2])

    def test_disabled_without_skills_dirs(self):
        self.set_policy(routines={})
        self.propose({"kind": "routine", "action": "run", "machine": "monthly-report"})
        self.act()
        last = json.loads((self.d / "journal.jsonl").read_text(encoding="utf-8").splitlines()[-1])
        self.assertIn("使えるようにしていない", last["why"])

    # -- 新しく作る

    def create_and_trial(self, name: str = "weekly-digest") -> str:
        self.reply("毎週の進捗のまとめを作って送って")
        self.tick()
        self.propose({"kind": "routine", "action": "create", "name": name, "purpose": "週次の進捗のまとめ",
                      "inputs": {"month": "2026-W47"}, "request": "週次のまとめ"})
        self.assertEqual(self.act(), "")
        job = self.job()
        self.assertEqual(job["mode"], "create")
        self.assertEqual(self.tick(), "wake: events")
        prompt = self.prompt()
        self.assertIn("作成モード", prompt)
        self.assertIn(f"--dir {self.d / 'routines'}", prompt)
        # 書けるのは下書きと notes / outbox だけ
        self.assertIsNone(self.hook("create", {"path": f"routines/{name}/workflow.yaml", "file_text": "x"}))
        self.assertIsNone(self.hook("create", {"path": "outbox/01.json", "file_text": "{}"}))
        self.assertIn("下書き", self.hook("create", {"path": "drafts/x.md", "file_text": "x"}))
        self.assertIn("書けません", self.hook("create", {"path": ".statemachine/x/workflow.yaml", "file_text": "x"}))
        scaffold = self.skills / "statemachine-use" / "scripts" / "scaffold.py"
        self.assertIsNone(self.hook("bash", {"command": f'python "{scaffold}" {name} --dir routines'}))
        self.assertIsNone(self.hook("bash", {"command": self.script("skill-selector")}))
        # 1 回目は壊れた下書き → 直させる
        (self.d / "routines" / name).mkdir(parents=True, exist_ok=True)
        (self.d / "routines" / name / "workflow.yaml").write_text("name: x\nstates: {}\n", encoding="utf-8")
        self.propose({"kind": "routine", "action": "created", "id": job["id"], "writes": []})
        self.assertEqual(self.act(), "")
        self.assertEqual(self.job()["tries"], 1)
        self.assertEqual(self.tick(), "wake: events")
        self.assertIn("前回の検証で落ちた理由", self.prompt())
        # 2 回目は正しい下書き → 試運転へ
        write_machine(self.d / "routines" / name)
        self.propose({"kind": "routine", "action": "created", "id": job["id"], "writes": [], "summary": "2 ステートで作った"})
        self.assertEqual(self.act(), "")
        trial = self.job()
        self.assertEqual((trial["mode"], trial["inputs"]), ("trial", {"month": "2026-W47"}))
        self.assertEqual(self.registry()[name]["draft"]["status"], "trial")
        self.assertEqual(self.tick(), "wake: events")
        self.assertIn("試運転なので、外へ書くスキル（mailer）は動かさない", self.prompt())
        self.assertIn("外へ書くスキルは動かしません", self.hook("bash", {"command": self.script("mailer")}))
        self.assertIsNone(self.hook("bash", {"command": self.script("report-maker")}))
        return trial["id"]

    def test_create_trial_publish(self):
        rid = self.create_and_trial()
        self.propose({"kind": "routine", "action": "result", "id": rid, "ok": True, "final_state": "complete",
                      "summary": "まとめの下書きを作った（送信は止めた）"})
        text = self.act()
        self.assertIn("業務 weekly-digest を登録する（使うスキル: mailer（外へ書く）、report-maker）", text)
        self.assertIn("試運転の結果: まとめの下書きを作った", text)
        self.assertIn("登録しました", self.approve_last(text))
        published = self.d / ".statemachine" / "weekly-digest"
        self.assertTrue((published / "workflow.yaml").is_file())
        self.assertFalse((self.d / "routines" / "weekly-digest").exists())
        rec = self.registry()["weekly-digest"]
        self.assertEqual((rec["status"], rec["version"]), ("ready", 1))
        self.assertNotIn("draft", rec)
        entry = routines.find_entry(self.d, json.loads((self.d / "policy.json").read_text(encoding="utf-8")), "weekly-digest")
        self.assertEqual(entry["status"], "ready")
        # 登録したものはそのまま回せる
        self.propose({"kind": "routine", "action": "run", "machine": "weekly-digest", "inputs": {"month": "2026-W48"}})
        self.assertEqual(self.act(), "")
        self.assertEqual(self.job()["mode"], "run")

    def test_rejected_trial_goes_to_improve(self):
        rid = self.create_and_trial()
        self.propose({"kind": "routine", "action": "result", "id": rid, "ok": True, "summary": "まとめを作った"})
        text = self.act()
        aid = text.split("承認待ち ")[1].split(":")[0]
        self.assertEqual(self.reply(f"却下 {aid} 宛先が違う"), "受けました: rejected")
        self.act()
        job = self.job()
        self.assertEqual((job["mode"], job["reason"]), ("improve", "宛先が違う"))

    def test_create_rejects_bad_or_taken_name(self):
        self.propose({"kind": "routine", "action": "create", "name": "Bad Name"},
                     {"kind": "routine", "action": "create", "name": "monthly-report"})
        self.act()
        why = [json.loads(x).get("why", "") for x in (self.d / "journal.jsonl").read_text(encoding="utf-8").splitlines()][-2:]
        self.assertIn("英小文字", why[0])
        self.assertIn("既にある", why[1])

    def test_create_gives_up_after_tries(self):
        self.propose({"kind": "routine", "action": "create", "name": "broken-one", "purpose": "x"})
        self.act()
        rid = self.job()["id"]
        text = ""
        for _ in range(routines.MAX_CREATE_TRIES):
            self.propose({"kind": "routine", "action": "created", "id": rid})
            text = self.act()
        self.assertIn("作成できませんでした", text)
        self.assertIsNone(self.state()["routine"])

    # -- 直す・戻す

    def publish_monthly_to_goal(self) -> None:
        """登録済みの monthly-report（目標のフォルダの .statemachine/）を用意する。"""
        rid = self.run_existing()
        self.finish(rid)

    def test_fix_request_improves_with_failed_inputs_and_versions(self):
        self.publish_monthly_to_goal()
        self.propose({"kind": "routine", "action": "run", "machine": "monthly-report", "inputs": {"month": "2026-12"}})
        self.act()
        rid = self.job()["id"]
        text = self.finish(rid, ok=False, final="send", summary="宛先が無い")
        self.assertIn("できませんでした", text)
        self.assertIn(f"直す {rid} 理由", text)
        self.assertEqual(self.registry()["monthly-report"]["state_failures"], {"send": 1})
        self.assertEqual(self.reply(f"直す {rid} 宛先を設定から読む"), "受けました: improve")
        self.act()
        job = self.job()
        self.assertEqual((job["mode"], job["inputs"]), ("improve", {"month": "2026-12"}))
        draft = self.d / "routines" / "monthly-report"
        self.assertTrue((draft / "workflow.yaml").is_file())
        self.assertEqual(self.tick(), "wake: events")
        prompt = self.prompt()
        self.assertIn("直す理由: 宛先を設定から読む", prompt)
        self.assertIn("宛先が無い", prompt)
        # 直して試運転 → 登録 → 版 2
        (draft / "actions" / "send.md").write_text("`mailer` スキルで、設定の宛先へ送る。\n", encoding="utf-8")
        self.propose({"kind": "routine", "action": "created", "id": job["id"], "summary": "宛先を設定から読む"})
        self.act()
        trial = self.job()
        self.assertEqual((trial["mode"], trial["inputs"]), ("trial", {"month": "2026-12"}))
        text = self.finish(trial["id"], summary="宛先を読めた")
        self.assertIn("直した版で差し替える", text)
        self.assertIn("版 2", self.approve_last(text))
        rec = self.registry()["monthly-report"]
        self.assertEqual((rec["version"], len(rec["history"])), (2, 1))
        published = self.d / ".statemachine" / "monthly-report"
        self.assertIn("設定の宛先", (published / "actions" / "send.md").read_text(encoding="utf-8"))
        # 戻す
        self.assertEqual(self.reply("戻す monthly-report"), "受けました: rollback")
        self.assertIn("版 1 に戻しました", self.act())
        self.assertNotIn("設定の宛先", (published / "actions" / "send.md").read_text(encoding="utf-8"))
        self.assertEqual(self.registry()["monthly-report"]["version"], 1)
        self.assertEqual(self.reply("戻す monthly-report"), "受けました: no-history")

    def test_repeated_failures_improve_without_asking(self):
        self.publish_monthly_to_goal()
        for i in range(2):
            self.propose({"kind": "routine", "action": "run", "machine": "monthly-report", "inputs": {"month": f"m{i}"}})
            self.act()
            text = self.finish(self.job()["id"], ok=False, final="make", summary="失敗")
        self.assertIn("失敗が続いているので", text)
        self.assertEqual(self.job()["mode"], "improve")
        self.assertIn("直近 3 回で 2 回失敗", self.job()["reason"])

    def test_fix_unknown(self):
        self.assertEqual(self.reply("直す nothing 理由"), "受けました: unknown-routine")

    def test_stale_job_is_dropped(self):
        self.run_existing()
        self.at += routines.JOB_STALE_SEC + 1
        self.assertIn("取り下げました", self.act())
        self.assertIsNone(self.state()["routine"])

    def test_status_lists_routines(self):
        code, out = run("goal", "show", "--dir", str(self.d))
        self.assertIn("業務の進行: なし", out)
        self.assertIn("monthly-report（unapproved・版 0・未実行）", out)

    def test_status_ignores_broken_review_report(self):
        path = self.d / ".goalie" / routines.REVIEW
        for content in ("{壊れた", '{"reviewed_at": 1}', '{"reviewed_at": 1, "findings": [null]}',
                        '{"reviewed_at": 1e99, "findings": []}'):
            with self.subTest(content=content):
                path.write_text(content, encoding="utf-8")
                code, out = run("goal", "show", "--dir", str(self.d))
                self.assertEqual(code, 0)
                self.assertIn("業務の進行: なし", out)
                self.assertNotIn("見直し:", out)


class HelperTest(unittest.TestCase):
    def test_script_of(self):
        self.assertEqual(routines.script_of('"C:\\Py\\python.exe" "C:\\s\\a.py" x'), "C:\\s\\a.py")
        self.assertEqual(routines.script_of("python3 /s/a.py"), "/s/a.py")
        self.assertEqual(routines.script_of("node x.js"), "x.js")
        self.assertIsNone(routines.script_of("curl x.py"))
        self.assertIsNone(routines.script_of("python -c print(1)"))

    def test_rank_prefers_matching_words(self):
        entries = [{"name": "a", "title": "請求書の発行", "description": "", "inputs": {}},
                   {"name": "b", "title": "月次の売上報告", "description": "", "inputs": {}}]
        self.assertEqual(routines.rank("10 月の売上の報告をお願い", entries)[0]["name"], "b")

    def test_digest_ignores_recordings_and_newlines(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            write_machine(folder)
            before = routines.digest(folder)
            (folder / "recordings").mkdir()
            (folder / "recordings" / "x.md").write_text("x", encoding="utf-8")
            (folder / "workflow.yaml").write_bytes(WORKFLOW.replace("\n", "\r\n").encode("utf-8"))
            self.assertEqual(routines.digest(folder), before)


if __name__ == "__main__":
    unittest.main()
