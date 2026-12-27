"""ハブの承認と回答を、推奨と照らし合わせて記録する。"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import goalie  # noqa: E402
import state_store  # noqa: E402
from registration import register  # noqa: E402


def run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = goalie.main(list(argv))
    return code, out.getvalue().strip()


class ApprovalRecommendationTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name) / "estimate"
        self.scripts = Path(tmp.name) / "scripts"   # 登録するコマンドのスクリプトは目標フォルダ（LLM の作業先）の外に置く
        self.scripts.mkdir()
        self.command("init", "--name", "見積り")
        goalie.write_json(self.d / "policy.json", {
            "quiet_hours": "", "actions": {"hub.comment": "ask"},
            "commands": {"check": {"level": "auto", "run": [sys.executable, self.script("pass.py", "pass\n")]}},
        })
        register(self.d)   # ウィザードの「検査・設定コマンドを承認・登録する」と同じ明示登録（コマンドは登録した版だけ承認・実行する）

    def script(self, name, body):
        path = self.scripts / name
        path.write_text(body, encoding="utf-8")
        return str(path)

    def command(self, name, *args):
        group, action = {"event": ("intake", "event"), "approval-report": ("policy", "report")}.get(name, ("goal", name))
        code, out = run(group, action, "--dir", str(self.d), *args)
        self.assertEqual(code, 0)
        return out

    def propose(self, *props):
        for i, prop in enumerate(props):
            goalie.write_json(self.d / "outbox" / f"{i}.json", prop)

    def act(self):
        out = self.command("act", "--now", "1800000000")
        return Path(out).read_text(encoding="utf-8") if out else ""

    def reply(self, body):
        change = {"kind": "appeared", "record": {
            "body": f"【見積り】{body}", "author": {"username": "alice"},
        }}
        return self.command("event", "--change", json.dumps(change))

    def state(self):
        return json.loads((self.d / "state.json").read_text(encoding="utf-8"))

    def result(self):
        rows = (self.d / "journal.jsonl").read_text(encoding="utf-8").splitlines()
        return json.loads(rows[-1])

    def question(self, **fields):
        return {"kind": "ask", "question": "どちらで進めますか", "options": ["A", "B"], **fields}

    def action(self, **fields):
        return {"kind": "act", "action": "hub.comment", "body": "共有します", **fields}

    def assert_denied(self, prop, field):
        self.propose(prop)
        self.assertEqual(self.act(), "")
        result = self.result()
        self.assertEqual(result["result"], "denied")
        self.assertIn(field, result["why"])

    def test_missing_recommendation(self):
        self.assert_denied(self.question(reason="短時間で済む"), "recommendation")

    def test_recommendation_outside_options(self):
        self.assert_denied(self.question(recommendation="C", reason="短時間で済む"), "recommendation")

    def test_missing_reason(self):
        self.assert_denied(self.question(recommendation="B"), "reason")

    def test_multiline_reason_is_denied(self):
        self.assert_denied(self.question(recommendation="B", reason="短時間で済む\n確認しやすい"), "reason")

    def test_blank_recommendation_without_options_is_denied(self):
        self.assert_denied(self.question(options=[], recommendation=" \t ", reason="短時間で済む"), "recommendation")

    def test_question_stores_and_posts_recommendation(self):
        self.propose(self.question(recommendation="B", reason="短時間で済む"))
        self.assertIn("\n推奨: B（理由: 短時間で済む）\n", self.act())
        q = self.state()["questions"][0]
        self.assertEqual(q["recommendation"], "B")
        self.assertEqual(q["reason"], "短時間で済む")

    def test_answers_match_full_text_or_first_token(self):
        self.propose(self.question(recommendation="B", reason="短時間で済む"),
                     self.question(recommendation="B", reason="短時間で済む"),
                     {**self.question(recommendation="案 B", reason="短時間で済む"), "options": []})
        self.act()
        for i, answer in enumerate(("  B で  ", "B案", "案 B"), 1):
            self.assertEqual(self.reply(f"q{i} {answer}"), "受けました: answer")
        questions = state_store.rebuild(self.d)["questions"]
        self.assertIs(questions[0]["recommendation_hit"], True)
        self.assertIs(questions[1]["recommendation_hit"], False)
        self.assertIs(questions[2]["recommendation_hit"], True)

    def test_answers_match_after_normalization(self):
        for answer, recommendation, expected in (
            ("B。", "B", True),
            ("b", "B", True),
            ("Ｂ", "B", True),
            ("案 B で", "案 B", True),
            ("案 B、で", "案 B", True),
            ("Ｂ．", "b", True),
            ("案 B案", "案 B", False),
        ):
            with self.subTest(answer=answer, recommendation=recommendation):
                self.assertIs(goalie.answer_matches(answer, recommendation), expected)

    def test_ask_action_requires_and_records_why(self):
        self.assert_denied(self.action(why="  "), "why")
        self.propose(self.action(why="確認を依頼するため"))
        self.assertIn("\n推奨: 実行する。理由: 確認を依頼するため\n", self.act())
        self.assertEqual(self.result()["result"], "asked")
        entry = self.state()["approvals"][0]
        self.assertEqual(entry["recommendation"], "実行する")
        self.assertEqual(entry["recommendation_reason"], "確認を依頼するため")

    def test_ask_action_trims_why(self):
        self.propose(self.action(why="  確認を依頼するため \t"))
        self.assertIn("\n推奨: 実行する。理由: 確認を依頼するため\n", self.act())
        self.assertEqual(self.state()["approvals"][0]["recommendation_reason"], "確認を依頼するため")

    def test_auto_action_without_why_has_no_hit(self):
        self.propose({"kind": "act", "action": "run", "name": "check", "input": "x"})
        self.act()
        entry = state_store.rebuild(self.d)["approvals"][0]
        self.assertEqual(entry["status"], "done")
        self.assertEqual(entry["decided_by"], "policy")
        self.assertNotIn("recommendation_hit", entry)

    def test_decisions_survive_rebuild(self):
        self.propose(self.action(why="確認を依頼するため"), self.action(why="再確認のため"))
        self.act()
        self.assertEqual(self.reply("承認 a1"), "受けました: approved")
        self.assertEqual(self.reply("却下 a2 時期尚早"), "受けました: rejected")
        entries = {entry["id"]: entry for entry in state_store.rebuild(self.d)["approvals"]}
        self.assertIs(entries["a1"]["recommendation_hit"], True)
        self.assertIs(entries["a2"]["recommendation_hit"], False)

    def test_report(self):
        self.propose(self.action(why="確認を依頼するため"), self.action(why="再確認のため"),
                     self.question(recommendation="B", reason="短時間で済む"))
        self.act()
        self.reply("承認 a1")
        self.reply("却下 a2 時期尚早")
        self.reply("q1 A で")
        paths = [self.d / "state.json", state_store.events_path(self.d)]
        before = [p.read_bytes() for p in paths]
        out = self.command("approval-report")
        self.assertEqual(out, self.command("approval-report"))
        self.assertEqual([p.read_bytes() for p in paths], before)
        self.assertIn("承認: 2 件、ヒット 1 件（50.0%）", out)
        self.assertIn("質問: 1 件、ヒット 0 件（0.0%）", out)
        self.assertIn("hub.comment: 2 件、ヒット 1 件（50.0%）", out)
        self.assertIn("a2 ハブへの報告: 共有します", out)
        self.assertIn("決定: 却下（時期尚早）", out)
        self.assertIn("q1 どちらで進めますか", out)
        self.assertIn("推奨: B / 決定: A で / 決定者: alice", out)
        self.assertIn(self.state()["questions"][0]["answered_at"], out)

    def test_report_keeps_approvals_after_successful_and_failed_execution(self):
        policy_path = self.d / "policy.json"
        policy = json.loads(policy_path.read_text(encoding="utf-8"))
        policy["commands"]["fail"] = {
            "level": "ask", "run": [sys.executable, self.script("fail.py", "raise SystemExit(1)\n")],
        }
        goalie.write_json(policy_path, policy)
        register(self.d)   # スクリプトのフォルダが変わったので登録し直す
        self.propose(self.action(why="共有のため"),
                     {"kind": "act", "action": "run", "name": "fail", "why": "確認のため"})
        self.act()
        self.assertEqual(self.reply("承認 a1"), "受けました: approved")
        self.assertEqual(self.reply("承認 a2"), "受けました: approved")
        self.act()
        self.assertEqual([entry["status"] for entry in self.state()["approvals"]], ["done", "failed"])
        self.assertIn("承認: 2 件、ヒット 2 件（100.0%）", self.command("approval-report"))

    def test_empty_report(self):
        self.assertEqual(self.command("approval-report"), "まだ承認・回答の記録がありません")
