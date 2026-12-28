"""既存のワークスペースから、実際の「今日」の同期と判断基準の台帳を通す。"""
import contextlib
import io
import json
from datetime import timedelta
from unittest.mock import patch
import unittest

import test_today_pilot as pilot
import criteria
import goalie
import judgment_review as review
import learning
import today_pilot


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.env = pilot.TodayPilot()
        self.addCleanup(self.env.doCleanups)
        self.env.setUp()
        self.env.post()
        self.ws = self.env.hub
        self.p = self.env.p
        self.now = self.p.now
        self.note = self.env.note
        self.env.config["today_pilot"].update(ui_approve=True, copilot_dispatch=False)
        today_pilot.write_json(self.env.conf, self.env.config)
        self.p.cfg = self.p._config()
        goalie.init_workspace(self.ws, "テスト", self.now.timestamp())
        work = goalie.register_work(self.ws, "集計", self.now.timestamp(), intake="skipped")
        self.folder = goalie.work_dir(self.ws, work)
        self.number = 0

    def add(self, decision="確認してから送る", scene="納期の返信", **kw):
        self.number += 1
        goalie.append_journal(self.folder, {"kind": "question", "id": f"q{self.number}", "question": scene,
                              "answer": decision, "by": "担当", **kw},
                              (self.p.now - timedelta(hours=1) + timedelta(seconds=self.number)).timestamp())

    def sync(self, offset=0):
        self.p.now = self.now + timedelta(days=offset)
        self.p.sync(project=True)
        return self.note.read_text(encoding="utf-8")

    def click(self, action):
        note = self.note.read_text(encoding="utf-8")
        value, = [line.split('"')[1] for line in note.splitlines() if line.endswith(f':{action}"')]
        self.env.add_note_control(f'today_judgment: "{value}"')
        return self.note.read_bytes()

    def test_one_click_for_exact_repetition_is_versioned_and_idempotent(self):
        for _ in range(3):
            self.add()
        policy = (self.ws / "policy.json").read_bytes()
        first = self.sync()
        self.assertIn("基準にする", first)
        self.assertEqual(first, self.sync())
        self.assertFalse(criteria.load_ledger(self.ws))
        replay = self.click("use")
        self.assertNotIn("判断の確認", self.sync())
        row, = criteria.rows(self.ws, [])
        self.assertEqual(row["status"], "approved")
        self.assertEqual(row["card"]["decision"], "確認してから送る")
        before = criteria.ledger_path(self.ws).read_bytes()
        self.note.write_bytes(replay)
        self.sync()
        self.assertEqual(criteria.ledger_path(self.ws).read_bytes(), before)
        self.assertEqual((self.ws / "policy.json").read_bytes(), policy)
        self.assertEqual(self.p.list_jobs(), [])

    def test_no_authority_from_modified_or_outdated_display(self):
        for _ in range(3):
            self.add()
        first = self.sync()
        replay = self.click("use")
        self.note.write_bytes(replay.replace("納期の返信".encode(), b"changed"))
        self.assertEqual(self.sync(), first)
        self.note.write_bytes(replay)
        self.add("送らない")
        self.assertNotIn("判断の確認", self.sync())
        self.assertEqual(criteria.rows(self.ws, []), [])

    def test_future_decisions_are_held_out_and_comparison_is_only_a_draft(self):
        for answer in ("送る", "送る", "送る", "送らない", "送る"):
            self.add(answer)
        text = self.sync()
        self.assertIn("2件中1件", text)
        self.assertNotIn("基準にする", text)
        self.click("b")
        self.sync()
        row, = criteria.rows(self.ws, [])
        self.assertEqual(row["status"], "hypothesis")
        self.assertEqual(row["card"]["decision"], "送らない")
        self.assertNotIn("判断の確認", self.sync(15))

    def test_no_prompt_on_two_cases_private_or_auto_and_no_exposure_on_preview(self):
        self.add()
        self.add()
        self.add(by="goalie-auto")
        self.assertNotIn("判断の確認", self.sync())
        self.add()
        with patch.object(goalie, "comparable_judgments", side_effect=AssertionError):
            self.assertNotIn("判断の確認", self.sync())
        self.p.render()
        self.assertNotIn("questions", criteria.ledger_document(self.ws))
        with patch.object(goalie, "work_source_status", return_value="stale"):
            self.assertNotIn("判断の確認", self.sync(1))
        with patch.object(goalie, "is_private_work", return_value=True):
            self.assertNotIn("判断の確認", self.sync(2))
        self.assertIn("判断の確認", self.sync(3))

    def test_silence_is_not_consent_and_more_is_resumable(self):
        for _ in range(3):
            self.add()
        self.sync()
        self.assertNotIn("判断の確認", self.sync(1))
        self.add()
        self.assertNotIn("判断の確認", self.sync(13))
        self.assertIn("判断の確認", self.sync(14))
        self.click("more")
        self.assertNotIn("判断の確認", self.sync(14))
        self.assertFalse(criteria.rows(self.ws, []))
        self.assertNotIn("納期", criteria.ledger_path(self.ws).read_text(encoding="utf-8"))
        self.assertIn("more", str(criteria.ledger_document(self.ws)["questions"]))

    def test_three_weeks_of_background_sync_never_consume_another_question(self):
        for scene in ("単価", "納期", "出荷"):
            for _ in range(3):
                self.add(scene=scene)
        self.assertIn("判断の確認", self.sync())
        for day in range(1, 22):
            self.add(scene="無人", by="goalie-auto")
            self.assertNotIn("判断の確認", self.sync(day))
        self.assertEqual(len(criteria.ledger_document(self.ws)["questions"]), 1)
        for _ in range(3):
            self.add(scene="本人からの新しい回答")
        self.assertIn("判断の確認", self.sync(22))
        self.assertNotIn("判断の確認", self.sync(23))

    def test_budget_and_mute(self):
        for scene in ("発送時刻", "単価確認", "宛先選択", "週報集計"):
            for _ in range(3):
                self.add(scene=scene)
        first = self.sync()
        self.assertEqual(first.count("判断の確認"), 1)
        self.click("mute")
        self.assertNotIn("判断の確認", self.sync())
        for day in (1, 2, 7):
            self.p.now = self.now + timedelta(days=day)
            self.add(scene=f"新規の判断{day}")
            self.assertEqual(self.sync(day).count("判断の確認"), 1)
        self.assertNotIn("判断の確認", self.sync(8))
        for _ in range(3):
            self.add(scene="週報集計")
        self.assertNotIn("判断の確認", self.sync(15))

    def test_quiet_disabled_and_corrupt_ledger_do_not_block_today(self):
        for _ in range(3):
            self.add()
        with patch.object(goalie, "in_quiet", return_value=True):
            self.assertNotIn("判断の確認", self.sync())
        with patch.object(learning, "enabled", return_value=False):
            self.assertNotIn("判断の確認", self.sync())
        criteria.ledger_path(self.ws).write_bytes(b"{")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertIn("# 今日", self.sync())
        self.assertEqual(criteria.ledger_path(self.ws).read_bytes(), b"{")

    def test_learning_uses_human_feedback_only_without_names(self):
        def feedback(n, outcome="corrected", evidence="human"):
            return learning.feedback("routing", learning.subject("job", f"j{n}"), [], "original", outcome,
                                     key=f"test:{n}", now=self.now, evidence=evidence, corrected_to="secret" if outcome == "corrected" else "")
        learning.record(self.ws, [feedback(1), feedback(2), feedback(3, "success", "execution")])
        self.assertNotIn("判断の確認", self.sync())
        learning.record(self.ws, [feedback(4)])
        text = self.sync(1)
        self.assertIn("依頼の振り先", text)
        self.assertNotIn("secret", text)
        self.assertNotIn("基準にする", text)

    def test_users_and_actions_do_not_mix(self):
        self.add()
        self.add()
        self.add(by="別の担当")
        self.add(action="別の業務")
        self.assertNotIn("判断の確認", self.sync())

    def test_reason_across_unrelated_work_and_explicit_followup(self):
        for number, scene in enumerate(("請求の連絡", "委託先の紹介", "発表資料"), 1):
            goalie.append_journal(self.folder, {
                "kind": "approval", "summary": scene, "action": "hub.comment", "by": "本人",
                "decision": "却下", "reason": "契約前の社名", "id": f"a{number}", "hit": False,
            }, self.now.timestamp())
        text = self.sync()
        self.assertIn("同じ理由", text)
        self.assertNotIn("契約前の社名", text)
        self.click("more")
        self.sync()
        out = io.StringIO()
        with contextlib.redirect_stdout(out), patch.object(goalie, "now_ts", return_value=self.now.timestamp()):
            code = goalie.main(["policy", "criteria", "candidates", "--dir", str(self.ws), "--review", "--json"])
        self.assertEqual(code, 0)
        item, = json.loads(out.getvalue())
        self.assertEqual(item["answer"], "more")
        self.assertEqual(item["refs"], ["w1 a1", "w1 a2", "w1 a3"])

    def test_routine_contradiction_uses_existing_report_and_does_not_guess_a_rule(self):
        report = {"findings": [{"kind": "contradiction", "first_seen": self.now.timestamp(),
                                "machine": "private-report", "runs": ["r1", "r2", "r3"]}]}
        goalie.write_json(self.ws / ".goalie/routines-review.json", report)
        self.assertNotIn("定型業務の手戻り", self.sync())
        self.add()
        text = self.sync(1)
        self.assertIn("定型業務の手戻り", text)
        self.assertNotIn("private-report", text)
        self.assertNotIn("基準にする", text)

    def test_a_single_override_outranks_a_repeat_and_requires_review(self):
        for _ in range(4):
            self.add()
        sample = pilot.GOALIE.parents[1] / ".github/skills/tacit-knowledge/assets/weekly-zero-criterion.md"
        ident = criteria.add(self.ws, sample.read_text(encoding="utf-8").replace("private", "public"))
        criteria.decide(self.ws, ident, "approved", "確認", "本人", (self.now - timedelta(days=1)).isoformat())
        self.add("保留", "週報の集計", criteria=[ident], hit=False)
        text = self.sync()
        self.assertIn("以前の基準", text)
        self.assertNotIn("納期の返信", text)
        self.assertNotIn("基準にする", text)
        self.assertEqual(criteria.load_ledger(self.ws)[ident]["status"], "approved")

    def test_delayed_or_duplicate_metadata_cannot_approve_and_user_text_survives(self):
        for _ in range(3):
            self.add()
        self.sync()
        replay = self.click("use")
        control = next(line for line in replay.decode().splitlines() if line.startswith("today_judgment:"))
        self.env.add_note_control(control)
        self.sync()
        self.assertNotIn("today_judgment:", self.note.read_text(encoding="utf-8"))
        self.note.write_bytes(replay + "末尾の個人メモ\n".encode())
        self.assertIn("末尾の個人メモ", self.sync(1))
        self.assertEqual(criteria.rows(self.ws, []), [])

    def test_disable_daily_questions_does_not_disable_manual_review(self):
        for _ in range(3):
            self.add()
        goalie.write_json(self.ws / "policy.json", {"delegation": {"criteria": {"questions_per_day": 0}}})
        self.assertNotIn("判断の確認", self.sync())
        self.assertFalse(criteria.ledger_path(self.ws).exists())
        self.assertEqual(len(list(review.observe(self.ws, self.now))), 1)
