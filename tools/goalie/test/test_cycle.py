"""仕事の起床・提案の処理と、ワークスペースの巡回を確かめる。"""

from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import goalie
from registration import register


class CycleTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Path(tmp.name) / "workspace"
        self.ts = goalie.now_ts()
        goalie.init_workspace(self.ws, "作業場", self.ts)
        self.out = self.enter_redirect()

    def check_script(self, body: str) -> "list[str]":
        """ワークスペースの外の専用のフォルダに置いたスクリプト（明示登録して動かす設定コマンド）。"""
        path = self.ws.parent / "checks" / "check.py"
        path.parent.mkdir(exist_ok=True)
        path.write_text(body, encoding="utf-8")
        return [sys.executable, str(path)]

    def enter_redirect(self):
        out = io.StringIO()
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(contextlib.redirect_stdout(out))
        stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
        return out

    def cli(self, *args, folder=None):
        return goalie.main([*args, "--dir", str(folder or self.ws)])

    def add(self, *args):
        self.assertEqual(self.cli("work", "add", "下書きを作る", *args), 0)
        return goalie.work_dir(self.ws, self.out.getvalue().splitlines()[-1])

    def propose(self, d, filename, **proposal):
        goalie.write_json(d / "outbox" / (filename + ".json"), proposal)

    def budget(self):
        workspace = goalie.read_json(self.ws / ".goalie" / "workspace.json", {})
        return workspace["wakes"][goalie.today(self.ts)]

    def test_work_prompt(self):
        d = self.add("--done", "3項目が揃う", "--label", "見積り",
                     "--issue", "https://gitlab.example/g/p/-/issues/3")
        self.assertTrue(goalie._tick_work(d, self.ts))
        text = (d / "prompt.md").read_text(encoding="utf-8")
        for expected in ("仕事 w1", "command", "ワークスペース", "下書きを作る", "完了の条件",
                         "3項目が揃う", "見積り", "https://gitlab.example/g/p/-/issues/3",
                         ".goalie/works/w1/outbox/", "この仕事の issue"):
            self.assertIn(expected, text)
        self.assertNotIn("## 受け付け確認", text)

    def test_intake_asked_once_and_answered(self):
        d = self.add()
        self.assertTrue(goalie._tick_work(d, self.ts))
        text = (d / "prompt.md").read_text(encoding="utf-8")
        self.assertIn("## 受け付け確認", text)
        self.assertIn('"tag": "intake"', text)
        self.assertIn("それ以外の提案は書かない", text)

        proposal = {"kind": "ask", "tag": "intake", "question": "この条件で進めますか",
                    "options": ["はい"], "recommendation": "はい", "reason": "依頼に合うため"}
        for name in ("01", "02"):
            self.propose(d, name, **proposal)
        goalie._act_work(d, self.ts)
        state = goalie.load_state(d)
        rows = [r for r in goalie.json_lines(d / "journal.jsonl") if r["kind"] == "proposal"]
        self.assertEqual([r["result"] for r in rows], ["done", "denied"])
        self.assertEqual(state["intake"], {"status": "asked", "question": "q1"})
        self.assertEqual(state["questions"][0]["tag"], "intake")
        text = (d / "hub-comment.txt").read_text(encoding="utf-8")
        self.assertIn("（「q1 はい」と、この issue へのコメントで返信してください）", text)

        policy = goalie.load_policy(d)
        reply = goalie.take_reply(d, state, policy, "user", "q1 はい", {"from": "hub"}, self.ts)
        self.assertEqual(reply, "answer")
        self.assertEqual(state["intake"]["status"], "done")
        self.assertEqual(goalie.handle(d, state, policy, proposal, self.ts, [], [])["result"], "denied")

    def test_done_and_proactive_blocked_during_intake(self):
        d = self.add()
        state = goalie.load_state(d)
        state.update(last_wake=goalie.iso(self.ts), last_wake_ts=self.ts)
        policy = {**goalie.load_policy(d), "proactive_per_day": 1}
        for status in ("pending", "asked"):
            with self.subTest(status=status):
                state["intake"]["status"] = status
                result = goalie.handle(d, state, policy, {"kind": "done"}, self.ts, [], [])
                self.assertEqual(result, {"result": "denied", "why": "受け付け確認が終わるまで完了にはできない"})
                self.assertEqual(goalie.work_wake_reasons(d, state, policy, self.ts + 86400), [])

    def test_busy_only_blocks_matching_work(self):
        first, second = self.add(), self.add()
        box = self.ws / ".copilot-jobs/pending"
        (box / "job-goalie-w1-extra.md").touch()
        (box / "job-goalie-w1.md").touch()
        self.assertFalse(goalie._tick_work(first, self.ts))
        self.assertTrue(goalie._tick_work(second, self.ts))
        (box / "job-goalie-w1.md").unlink()
        self.assertTrue(goalie._tick_work(first, self.ts))

    def test_workspace_budget_recovers_saved_id_once(self):
        first, second = self.add(), self.add()
        goalie.write_json(self.ws / "policy.json", {"workspace_wake_per_day": 1})
        write_json = goalie.write_json

        def interrupt(path, data):
            if path.name == "workspace.json":
                raise OSError("合算の保存前に中断")
            write_json(path, data)

        with patch.object(goalie, "write_json", side_effect=interrupt):
            with self.assertRaises(OSError):
                goalie._tick_work(first, self.ts)
        wake_id = goalie.load_state(first)["inflight"]["wake_id"]
        self.assertFalse(goalie._tick_work(second, self.ts))
        self.assertFalse(goalie._tick_work(second, self.ts))
        goalie._act_work(first, self.ts)
        self.assertEqual(self.budget(), {"count": 1, "ids": [wake_id]})
        self.assertEqual(goalie.load_state(first)["wakes"][goalie.today(self.ts)], 1)

    def test_workspace_budget_limits_second_work(self):
        first, second = self.add(), self.add()
        goalie.write_json(self.ws / "policy.json", {"workspace_wake_per_day": 1})
        self.assertTrue(goalie._tick_work(first, self.ts))
        self.assertFalse(goalie._tick_work(second, self.ts))
        wake_id = goalie.load_state(first)["inflight"]["wake_id"]
        self.assertEqual(self.budget(), {"count": 1, "ids": [wake_id]})

    def test_hourly_limit_is_per_work_and_reported_in_status(self):
        first, second = self.add(), self.add()
        goalie.write_json(self.ws / "policy.json", {"wake_per_hour": 1})
        now = goalie.now_ts()
        self.assertTrue(goalie._tick_work(first, now))
        state = goalie.load_state(first)
        state["inflight"] = None
        goalie.put_event(first, state, {"text": "追加"}, now)
        goalie.save_state(first, state)
        self.assertFalse(goalie._tick_work(first, now + 1))
        self.assertTrue(goalie._tick_work(second, now + 1))
        goalie._act_work(first, now + 1)
        self.assertIn("1 時間に 1 回起きたので", (first / "hub-comment.txt").read_text(encoding="utf-8"))
        self.assertEqual(self.cli("system", "status"), 0)
        self.assertIn("起きた回数: 直近 1 時間 1/1 回、今日 ", self.out.getvalue())

    def test_cycle_prioritizes_events_and_runs_act_without_wake(self):
        first, second = self.add(), self.add()
        state = goalie.load_state(second)
        goalie.put_event(second, state, {"text": "追加の出来事"}, self.ts)
        goalie.save_state(second, state)
        goalie.write_json(self.ws / "policy.json", {"workspace_wake_per_day": 1})
        self.propose(first, "01", kind="act", action="hub.comment", body="遅れて届いた報告")

        def job(ws, d):
            self.assertEqual(ws, self.ws)
            with goalie.locked(d, wait=0):
                self.propose(d, "01", kind="note", body="作業メモ")

        with patch.object(goalie, "run_work_job", side_effect=job) as runner:
            self.assertEqual(self.cli("work", "cycle", "--now", str(self.ts)), 0)
        runner.assert_called_once_with(self.ws, second)
        lines = self.out.getvalue().splitlines()
        self.assertLess(lines.index("w2: wake: start,events"), lines.index("w1: act"))
        self.assertIn(str(first / "hub-comment.txt"), lines)
        self.assertFalse((self.ws / ".goalie/cycle.lock").exists())

    def test_cycle_lock_and_workspace_usage(self):
        path = self.ws / ".goalie/cycle.lock"
        path.touch()
        self.assertEqual(self.cli("work", "cycle"), 3)
        self.assertTrue(path.exists())
        stale = self.ts - goalie.LOCK_STALE_SEC - 1
        os.utime(path, (stale, stale))
        self.assertEqual(self.cli("work", "cycle"), 0)
        self.assertFalse(path.exists())
        for command in ("tick", "act"):
            self.assertEqual(self.cli(command), 2)

    def test_auto_comment_in_work_folder(self):
        d = self.add()
        self.propose(d, "01", kind="act", action="hub.comment", body="確認しました。")
        self.assertEqual(self.cli("goal", "act", folder=d), 0)
        self.assertEqual((d / "hub-comment.txt").read_text(encoding="utf-8"), "確認しました。\n")

    def test_approved_command_runs_in_workspace(self):
        d = self.add("--no-intake")
        goalie.write_json(self.ws / "policy.json", {"commands": {"check": {
            "run": self.check_script("import os\nopen('ran.txt', 'w').write(os.getcwd())\n")}}})
        register(self.ws)   # ウィザードの「検査・設定コマンドを承認・登録する」と同じ明示登録
        self.propose(d, "01", kind="act", action="run", name="check", why="結果の確認")
        goalie._act_work(d, self.ts)
        comment = (d / "hub-comment.txt").read_text(encoding="utf-8")
        self.assertIn("「承認 a1」か「却下 a1」", comment)
        state = goalie.load_state(d)
        result = goalie.take_reply(d, state, goalie.load_policy(d), "user", "承認 a1", {}, self.ts)
        self.assertEqual(result, "approved")
        goalie.save_state(d, state)
        goalie._act_work(d, self.ts)
        self.assertEqual(goalie.load_state(d)["approvals"][0]["status"], "done")
        self.assertEqual(Path((self.ws / "ran.txt").read_text(encoding="utf-8")).resolve(), self.ws.resolve())

    def test_act_syncs_review_status_to_index(self):
        d = self.add("--no-intake")
        self.propose(d, "01", kind="done", evidence=["検査済み"])
        self.assertEqual(self.cli("goal", "act", folder=d), 0)
        self.assertEqual(goalie.load_state(d)["status"], "review")
        self.assertEqual(goalie.load_index(self.ws)["works"][d.name]["status"], "review")
        self.assertEqual(self.cli("goal", "show"), 0)
        self.assertIn(f"{d.name}  [review]", self.out.getvalue())
        self.assertNotIn("不整合", self.out.getvalue())

    def test_done_updates_index_and_requests_issue_close(self):
        d = self.add("--done", "検査が通る", "--issue", "https://gitlab.example/g/p/-/issues/3")
        self.propose(d, "01", kind="done", evidence=["検査済み"])
        goalie.write_json(self.ws / "policy.json", {"done_check": self.check_script("open('checked', 'w').write('1')\n")})
        register(self.ws)
        self.assertEqual(goalie._act_work(d, self.ts), 0)
        self.assertTrue((self.ws / "checked").exists())   # 起動先はワークスペース
        self.assertEqual(goalie.load_state(d)["status"], "done")
        entry = goalie.load_index(self.ws)["works"][d.name]
        self.assertEqual(entry["status"], "done")
        self.assertEqual(entry["issue_state"], "close-requested")
        goalie._act_work(d, self.ts)
        rows = [r for r in goalie.json_lines(d / "journal.jsonl") if r["kind"] == "issue"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["result"], "close-requested")
        self.assertEqual(rows[0]["issue"], entry["issue"])
        self.assertFalse(goalie._tick_work(d, self.ts))
