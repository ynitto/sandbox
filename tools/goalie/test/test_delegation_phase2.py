"""自動追従、前例、返信予約の段階的な委任を確かめる。"""

import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from test_patterns import goalie, pattern


class DelegationPhase2Test(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Path(tmp.name)
        self.ts = 1760000000
        goalie.init_workspace(self.ws, "作業場", self.ts)

    def work(self, request="資料の確認", **reservation):
        ident = goalie.register_work(self.ws, request, self.ts, intake="skipped")
        folder = goalie.work_dir(self.ws, ident)
        if reservation:
            state = goalie.load_state(folder)
            state["pattern"] = pattern(status="registered", form="free", **reservation)
            goalie.save_state(folder, state)
        return folder

    def journal(self, folder, kind):
        return [row for row in goalie.json_lines(folder / "journal.jsonl") if row["kind"] == kind]

    def act(self, folder, ts=None):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(goalie._act_work(folder, self.ts if ts is None else ts), 0)
        return goalie.load_state(folder)

    def answer(self, folder, text):
        state = goalie.load_state(folder)
        self.assertEqual(goalie.take_reply(folder, state, {}, "利用者", text, {}, self.ts), "answer")
        goalie.save_state(folder, state)
        return state

    def ask(self, state, **overrides):
        prop = {"question": "資料を確認しますか", "recommendation": "確認する",
                "reason": "提出前に必要", **overrides}
        return goalie.handle_ask(state, prop, self.ts - 3600, [])

    def propose_reply(self, folder):
        goalie.write_json(folder / "outbox" / "01.json",
                          {"kind": "reply", "branch": "accept", "body": "ありがとうございます。"})
        return self.act(folder)

    def test_auto_follow_respects_policy_age_and_exclusions(self):
        folder = self.work()
        state = goalie.load_state(folder)
        for options in ({}, {"auto_follow": False}, {"tag": "intake"}, {"tag": "pattern"},
                        {"tag": "reply-send"}, {}):
            self.ask(state, **options)
        state["questions"][-1]["at"] = goalie.iso(self.ts - 3599)
        goalie.save_state(folder, state)
        goalie.write_json(self.ws / "policy.json", {"delegation": {"ask_auto_follow_hours": 0}})
        self.assertTrue(all("answer" not in q for q in self.act(folder)["questions"]))

        goalie.write_json(self.ws / "policy.json", {"delegation": {"ask_auto_follow_hours": 1}})
        first, *others = self.act(folder)["questions"]
        self.assertEqual(first["answer"], "確認する")
        self.assertEqual(first["answered_by"], "goalie-auto")
        self.assertEqual(first["answered_at"], goalie.iso(self.ts))
        self.assertIs(first["recommendation_hit"], True)
        self.assertIs(first["auto_follow"], True)
        self.assertTrue(all("answer" not in q for q in others))
        self.assertEqual([row["result"] for row in self.journal(folder, "question")], ["auto-follow"])
        event_file, = (folder / "inbox").glob("*.json")
        self.assertEqual(goalie.read_json(event_file, {})["question"], first["id"])
        self.assertIn("上書きできます", (folder / "hub-comment.txt").read_text(encoding="utf-8"))

    def test_override_and_approval_report(self):
        folder = self.work(send_permission="confirm")
        state = goalie.load_state(folder)
        self.ask(state)
        self.ask(state)
        goalie.save_state(folder, state)
        goalie.write_json(self.ws / "policy.json", {"delegation": {"ask_auto_follow_hours": 1}})
        first, _ = self.act(folder)["questions"]
        state = self.answer(folder, f"{first['id']} 見送る")
        q = state["questions"][0]
        self.assertEqual((q["answer"], q["auto_answer"], q["answered_by"]),
                         ("見送る", "確認する", "利用者"))
        self.assertIs(q["overridden"], True)
        self.assertIs(q["recommendation_hit"], False)
        override = self.journal(folder, "question")[-1]
        self.assertEqual((override["result"], override["auto_answer"], override["hit"]),
                         ("override", "確認する", False))
        for result in ("confirmed", "sent", "unknown", "stopped-answered"):
            goalie.append_journal(folder, {"kind": "reply", "result": result}, self.ts)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(goalie.main(["policy", "report", "--dir", str(folder)]), 0)
        self.assertIn("質問: 1 件、ヒット 0 件", out.getvalue())
        self.assertIn("自動追従: 2 件（うち覆し 1 件）", out.getvalue())
        # confirmed は数えず、終端の sent / unknown だけで集計する。
        self.assertIn("返信予約: 2 件、ヒット 1 件", out.getvalue())
        self.assertIn("現在の段階: 確認あり", out.getvalue())

    def test_precedents_across_work_use_latest_judgment_and_prioritize_misses(self):
        past = self.work()
        folder = self.work("資料の確認")
        for ident, question, answer, hit in (
            ("q1", "資料の確認", "確認する", True),
            ("q2", "提出資料の確認", "古い判断", True),
            ("q2", "提出資料の確認", "見送る", False),
            ("q3", "料理の味付け", "塩", False),
        ):
            goalie.append_journal(past, {"kind": "question", "id": ident, "question": question,
                                         "recommendation": "確認する", "answer": answer,
                                         "by": "利用者", "hit": hit}, self.ts)
        state = goalie.load_state(folder)
        def prompt(limit):
            return goalie.build_work_prompt(folder, state, {"delegation": {"precedent_limit": limit}},
                                            [], ["event"], self.ts)
        limited = prompt(1)
        self.assertIn(f"[{past.name} q2]", limited)
        self.assertIn("見送る（推奨と相違）", limited)
        self.assertNotIn(f"[{past.name} q1]", limited)
        expanded = prompt(10)
        self.assertLess(expanded.index(f"[{past.name} q2]"), expanded.index(f"[{past.name} q1]"))
        self.assertNotIn("料理の味付け", expanded)
        self.assertNotIn("古い判断", expanded)
        self.assertNotIn("過去の判断（前例）", prompt(0))

    def test_approval_journal_takes_precedence_over_saved_state(self):
        folder = self.work()
        state = goalie.load_state(folder)
        state["approvals"] = [
            {"id": "a1", "action": "hub.comment", "summary": "資料を公開", "status": "pending"},
            {"id": "a2", "action": "hub.comment", "summary": "資料を報告", "status": "pending"},
        ]
        for author, text in (("利用者", "却下 a1"), ("policy", "承認 a2")):
            goalie.take_reply(folder, state, {}, author, text, {}, self.ts)
        row, = self.journal(folder, "approval")
        self.assertEqual((row["id"], row["decision"], row["recommendation"], row["hit"]),
                         ("a1", "却下", "実行する", False))
        state["approvals"][0]["status"] = "approved"
        goalie.save_state(folder, state)
        judgment, = goalie.collect_judgments([folder])
        self.assertEqual(judgment["decision"], "却下")

    def test_explicit_auto_send_and_confirmed_send(self):
        for permission in ("auto", "confirm"):
            with self.subTest(permission=permission):
                folder = self.work(send_permission=permission)
                state = self.propose_reply(folder)
                if permission == "confirm":
                    self.assertNotIn("reply_send", state)
                    question, = state["questions"]
                    self.assertEqual((question["tag"], question["reply_result"]), ("reply-send", "draft"))
                    state = self.answer(folder, f"{question['id']} 送る")
                    self.assertEqual(state["reply_send"]["status"], "queued")
                    self.assertNotIn("reply_draft", state)
                    state = self.act(folder)
                    expected = ["draft", "confirmed", "sent"]
                else:
                    self.assertEqual(state["questions"], [])
                    expected = ["sending", "sent"]
                self.assertEqual(state["reply_send"]["status"], "sent")
                self.assertEqual((folder / "hub-comment.txt").read_text(encoding="utf-8"),
                                 "ありがとうございます。\n")
                self.assertEqual([row["result"] for row in self.journal(folder, "reply")], expected)

    def test_answer_to_old_draft_does_not_send_new_stopped_draft(self):
        folder = self.work(send_permission="confirm")
        question, = self.propose_reply(folder)["questions"]
        goalie.write_json(folder / "outbox" / "01.json",
                          {"kind": "reply", "branch": "accept", "body": "金額を変更します。"})
        stopped = self.act(folder)["questions"][-1]
        state = self.answer(folder, f"{question['id']} 送る")
        self.assertNotIn("reply_send", state)
        self.assertEqual(self.journal(folder, "reply")[-1]["result"], "stale")
        state = self.answer(folder, f"{stopped['id']} 送る")
        self.assertNotIn("reply_send", state)
        self.assertNotIn("reply_draft", state)
        self.assertEqual(self.journal(folder, "reply")[-1]["result"], "stopped-answered")

    def test_interrupted_send_is_unknown_and_is_not_repeated(self):
        folder = self.work(send_permission="auto")
        state = goalie.load_state(folder)
        state["reply_send"] = {"status": "sending", "branch": "accept", "body": "ありがとうございます。",
                               "comment": "ありがとうございます。", "at": goalie.iso(self.ts), "via": "auto"}
        goalie.save_state(folder, state)
        state = self.propose_reply(folder)
        self.assertEqual(state["reply_send"]["status"], "unknown")
        self.assertEqual([row["result"] for row in self.journal(folder, "reply")], ["unknown"])
        self.assertNotIn("ありがとうございます。", (folder / "hub-comment.txt").read_text(encoding="utf-8"))
        self.assertIn("再送しないでください", goalie.build_work_prompt(folder, state, {}, [], ["event"], self.ts))

    def test_in_flight_send_denies_new_reply_proposals(self):
        folder = self.work(send_permission="confirm")
        state = goalie.load_state(folder)
        state["reply_send"] = {"status": "queued", "branch": "accept", "body": "先の返信",
                               "comment": "先の返信", "at": goalie.iso(self.ts), "via": "confirmed"}
        goalie.save_state(folder, state)
        state = self.propose_reply(folder)
        self.assertNotIn("reply_draft", state)
        self.assertEqual(state["questions"], [])
        proposals = [row for row in goalie.json_lines(folder / "journal.jsonl")
                     if row["kind"] == "proposal"]
        self.assertEqual(proposals[-1]["result"], "denied")

    def test_confirmed_send_held_in_quiet_hours(self):
        folder = self.work(send_permission="confirm")
        hour = goalie.dt.datetime.fromtimestamp(self.ts).hour
        goalie.write_json(self.ws / "policy.json",
                          {"quiet_hours": f"{hour:02d}:00-{(hour + 1) % 24:02d}:00"})
        question, = self.propose_reply(folder)["questions"]
        self.answer(folder, f"{question['id']} 送る")
        state = self.act(folder)
        self.assertEqual(state["reply_send"]["status"], "sending")
        self.assertIn("ありがとうございます。", state["held"])
        self.assertFalse((folder / "hub-comment.txt").exists())
        state = self.act(folder, self.ts + 3600)
        self.assertEqual(state["reply_send"]["status"], "sent")

    def test_resolve_send_recovers_unknown(self):
        for result, expected in (("sent", "sent"), ("not-sent", None)):
            with self.subTest(result=result):
                folder = self.work(send_permission="auto")
                state = goalie.load_state(folder)
                state["reply_send"] = {"status": "unknown", "branch": "accept",
                                       "body": "ありがとうございます。", "comment": "ありがとうございます。",
                                       "at": goalie.iso(self.ts), "via": "auto"}
                goalie.save_state(folder, state)
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = goalie.main(["work", "resolve-send", "--dir", str(self.ws),
                                        "--id", folder.name, "--result", result])
                self.assertEqual(code, 0, out.getvalue())
                state = goalie.load_state(folder)
                if expected is None:
                    self.assertNotIn("reply_send", state)
                else:
                    self.assertEqual(state["reply_send"]["status"], expected)
                self.assertEqual(self.journal(folder, "reply")[-1]["result"], f"resolved-{result}")
                event_file, = (folder / "inbox").glob("*.json")
                self.assertIn("確認しました", goalie.read_json(event_file, {})["text"])
                # 照合が済めば、新しい返信をまた作れる。
                self.assertEqual(self.propose_reply(folder)["reply_send"]["status"], "sent")

    def test_quiet_hours_hold_send_until_output(self):
        folder = self.work(send_permission="auto")
        hour = goalie.dt.datetime.fromtimestamp(self.ts).hour
        quiet = f"{hour:02d}:00-{(hour + 1) % 24:02d}:00"
        goalie.write_json(self.ws / "policy.json", {"quiet_hours": quiet})
        state = self.propose_reply(folder)
        self.assertEqual(state["reply_send"]["status"], "sending")
        self.assertEqual(state["held"], ["ありがとうございます。"])
        self.assertFalse((folder / "hub-comment.txt").exists())
        state = self.act(folder, self.ts + 3600)
        self.assertEqual(state["reply_send"]["status"], "sent")
        self.assertEqual([row["result"] for row in self.journal(folder, "reply")], ["sending", "sent"])

    def test_confirmed_send_counts_as_one_processed_reply(self):
        folder = self.work(send_permission="confirm")
        question, = self.propose_reply(folder)["questions"]
        self.answer(folder, f"{question['id']} 送る")
        self.act(folder)
        rows = self.journal(folder, "reply")
        self.assertEqual([row["result"] for row in rows], ["draft", "confirmed", "sent"])
        self.assertEqual(goalie.reply_hit_counts(rows), (1, 1))

    def test_unknown_send_blocks_confirmed_queueing(self):
        folder = self.work(send_permission="confirm")
        question, = self.propose_reply(folder)["questions"]
        state = goalie.load_state(folder)
        state["reply_send"] = {"status": "unknown", "branch": "accept", "body": "前の返信",
                               "comment": "前の返信", "at": goalie.iso(self.ts), "via": "auto"}
        goalie.save_state(folder, state)
        state = self.answer(folder, f"{question['id']} 送る")
        self.assertEqual(state["reply_send"]["status"], "unknown")
        self.assertIn("reply_draft", state)
        self.assertEqual(self.journal(folder, "reply")[-1]["result"], "blocked")

    def test_pattern_graduates_and_demotes_with_explicit_auto_exempt(self):
        folder = self.work(send_permission="confirm")
        goalie.write_json(self.ws / "policy.json", {"delegation": {"pattern_graduation_min_count": 3}})
        for _ in range(3):
            goalie.append_journal(folder, {"kind": "reply", "result": "sent"}, self.ts)
        self.assertEqual(self.act(folder)["pattern"]["delegation"], "auto")
        self.assertEqual(self.propose_reply(folder)["reply_send"]["status"], "sent")
        for _ in range(5):
            goalie.append_journal(folder, {"kind": "reply", "result": "rejected"}, self.ts)
        self.assertEqual(self.act(folder)["pattern"]["delegation"], "confirm")
        self.assertEqual([row["result"] for row in self.journal(folder, "pattern")], ["graduated", "demoted"])

        explicit = self.work(send_permission="auto", delegation="auto")
        for _ in range(5):
            goalie.append_journal(explicit, {"kind": "reply", "result": "rejected"}, self.ts)
        self.assertEqual(self.act(explicit)["pattern"]["delegation"], "auto")
        self.assertEqual(self.journal(explicit, "pattern"), [])

    def test_demotion_uses_only_post_graduation_results(self):
        folder = self.work(send_permission="confirm")
        goalie.write_json(self.ws / "policy.json", {"delegation": {"pattern_graduation_min_count": 3}})
        for _ in range(10):
            goalie.append_journal(folder, {"kind": "reply", "result": "sent"}, self.ts)
        self.assertEqual(self.act(folder)["pattern"]["delegation"], "auto")
        for _ in range(3):
            goalie.append_journal(folder, {"kind": "reply", "result": "rejected"}, self.ts)
        # 全履歴では 10/13 で下回らないが、卒業後だけなら 0/3 で降格する。
        self.assertEqual(self.act(folder)["pattern"]["delegation"], "confirm")
