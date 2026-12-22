"""返信予約の誤判定の蓄積、再生、委任への反映を確かめる。"""

import contextlib
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from test_patterns import goalie, pattern


class JudgmentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Path(tmp.name)
        self.ts = 1760000000
        goalie.init_workspace(self.ws, "作業場", self.ts)
        ident = goalie.register_work(self.ws, "返信予約", self.ts, intake="skipped")
        self.folder = goalie.work_dir(self.ws, ident)
        state = goalie.load_state(self.folder)
        state["pattern"] = pattern(status="registered", form="free", send_permission="confirm")
        goalie.save_state(self.folder, state)

    def cases(self):
        return list(goalie.json_lines(self.folder / "judgment-tests.jsonl"))

    def journal(self, kind):
        return [row for row in goalie.json_lines(self.folder / "journal.jsonl") if row["kind"] == kind]

    def propose(self, branch="accept", body="ありがとうございます。"):
        with contextlib.redirect_stdout(io.StringIO()):
            goalie.write_json(self.folder / "outbox" / "01.json",
                              {"kind": "reply", "branch": branch, "body": body})
            self.assertEqual(goalie._act_work(self.folder, self.ts), 0)
        return goalie.load_state(self.folder)["questions"][-1]

    def answer(self, q, answer):
        state = goalie.load_state(self.folder)
        self.assertEqual(goalie.take_reply(self.folder, state, {}, "利用者",
                                          f"{q['id']} {answer}", {}, self.ts), "answer")
        goalie.save_state(self.folder, state)
        return state

    def change_pattern(self, **changes):
        # 確認済みのパターンを同じ仕事に再登録した状態と等価。
        state = goalie.load_state(self.folder)
        state["pattern"].update(changes)
        goalie.save_state(self.folder, state)
        return state["pattern"]

    def sent(self, count):
        for _ in range(count):
            goalie.append_journal(self.folder, {"kind": "reply", "result": "sent"}, self.ts)

    def evaluate(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(goalie._act_work(self.folder, self.ts), 0)
        return goalie.load_state(self.folder)["pattern"].get("delegation", "confirm")

    def report(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(goalie.main(["policy", "report", "--dir", str(self.folder)]), 0)
        return out.getvalue()

    def patterns(self, operation, *args, expected=0):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            result = goalie.main(["work", "pattern", operation, "--dir", str(self.ws),
                                  self.folder.name, *args])
        self.assertEqual(result, expected, out.getvalue())
        return out.getvalue()

    def revise(self, reason, **changes):
        path = self.ws / "revision.json"
        goalie.write_json(path, changes)
        return self.patterns("revise", "--reservation-file", str(path), "--reason", reason)

    def test_revision_rejects_ambiguous_or_nonfinite_json(self):
        path = self.ws / "revision.json"
        before = goalie.load_state(self.folder)["pattern"]
        for content in (
            '{"send_permission": "confirm", "send_permission": "auto"}',
            '{"examples": [NaN]}',
        ):
            with self.subTest(content=content):
                path.write_text(content, encoding="utf-8")
                self.patterns("revise", "--reservation-file", str(path), "--reason", "改訂", expected=1)
                self.assertEqual(goalie.load_state(self.folder)["pattern"], before)

    def test_revision_replays_cases_at_graduation_threshold(self):
        for i in range(5):
            self.answer(self.propose(body=f"下書き {i}"), "送らない")
        self.sent(20)
        original = self.cases()
        self.assertEqual(self.evaluate(), "confirm")
        self.assertIn("改訂 1", self.revise("誤送信を防ぐ", arrange={"forbidden": ["下書き 0"]}))
        self.assertEqual(self.evaluate(), "confirm")
        arrange = {"forbidden": [f"下書き {i}" for i in range(4)]}
        self.revise("禁止要素を追加", arrange=arrange)
        replay = json.loads(self.patterns("rejudge"))
        self.assertEqual(replay, {"revision": 2, "total": 5, "passed": 4, "failed": original[4:],
                                  "pending": [original[4]["id"]]})
        self.assertIn("判定テスト: 5 件、ヒット 4 件（80.0%）", self.report())
        self.assertEqual(self.evaluate(), "auto")
        row, = self.journal("pattern")
        self.assertEqual((row["judgment_total"], row["judgment_passed"], row["judgment_rate"]), (5, 4, 0.8))
        self.assertEqual(self.cases(), original)
        first, second = goalie.load_state(self.folder)["pattern"]["revisions"]
        self.assertTrue(first["at"])
        self.assertEqual(first["reason"], "誤送信を防ぐ")
        self.assertEqual(first["changes"]["arrange"]["before"], pattern()["arrange"])
        self.assertEqual(second["changes"]["arrange"],
                         {"before": {"forbidden": ["下書き 0"]}, "after": arrange})
        self.assertEqual((first["judgment_total"], first["judgment_passed"]), (5, 1))
        self.assertEqual(first["judgment_failed_ids"], [case["id"] for case in original[1:]])
        self.assertEqual((second["judgment_total"], second["judgment_passed"]), (5, 4))
        self.assertEqual(second["judgment_failed_ids"], [original[4]["id"]])

    def test_manual_rejudgments_preserve_history_without_changing_the_gate(self):
        self.answer(self.propose(branch=None, body="分岐を見落とした下書き"), "送る")
        for i in range(2):
            self.answer(self.propose(body=f"下書き {i}"), "送らない")
        self.sent(12)
        original = self.cases()
        case = original[0]
        self.assertEqual(self.evaluate(), "confirm")
        manual = ("--reason", "口頭で了承を確認")
        self.patterns("rejudge", case["id"], "--branch", "accept", "--revision", "0",
                      *manual, expected=1)
        branches = pattern()["branches"]
        branches[1]["condition"] = "書面でも口頭でも了承した"
        self.revise("了承の条件を明確にする", branches=branches)
        args = (case["id"], "--revision", "1")
        self.patterns("rejudge", *args, "--branch", "accept", expected=1)
        self.patterns("rejudge", *args, "--branch", "missing", *manual, expected=1)
        self.assertIn("手動判定 send", self.patterns("rejudge", *args, "--branch", "accept", *manual))
        self.assertIn("手動判定 stop", self.patterns("rejudge", *args, "--branch", "",
                                                    "--reason", "了承を再確認できず"))
        for rejected in original[1:]:
            self.patterns("rejudge", rejected["id"], "--revision", "1", "--branch", "",
                          "--reason", "該当分岐なしと判断")
        replay = json.loads(self.patterns("rejudge"))
        self.assertEqual(replay["failed"], original)
        self.assertEqual(replay["pending"], [item["id"] for item in original])
        self.assertIn("判定テスト: 3 件、ヒット 0 件（0.0%）", self.report())
        self.assertEqual(self.evaluate(), "confirm")
        self.revise("禁止要素を追加", arrange={"forbidden": ["金額", "個人情報"]})
        self.patterns("rejudge", *args, "--branch", "accept", *manual, expected=1)
        first, second = goalie.load_state(self.folder)["pattern"]["revisions"]
        history = first["rejudgments"][case["id"]]
        self.assertEqual([(item["branch"], item["result"], item["reason"]) for item in history],
                         [("accept", "send", "口頭で了承を確認"), (None, "stop", "了承を再確認できず")])
        self.assertTrue(all(item["at"] for item in history))
        self.assertEqual((first["judgment_total"], first["judgment_passed"]), (3, 0))
        self.assertEqual(first["judgment_failed_ids"], [item["id"] for item in original])
        self.assertNotIn("rejudgments", second)
        self.assertEqual(self.cases(), original)

    def test_revision_replay_demotes_an_auto_pattern(self):
        self.sent(5)
        self.assertEqual(self.evaluate(), "auto")
        self.ts += 1
        for i in range(3):
            self.sent(2)
            self.answer(self.propose(body=f"金額のご案内 {i}"), "送る")
        self.revise("金額の案内を許可", arrange={"forbidden": []})
        self.assertEqual(json.loads(self.patterns("rejudge"))["passed"], 3)
        self.assertEqual(self.evaluate(), "auto")
        self.revise("金額の案内を再び禁止", arrange={"forbidden": ["金額"]})
        replay = json.loads(self.patterns("rejudge"))
        self.assertEqual(replay, {"revision": 2, "total": 3, "passed": 0,
                                  "failed": self.cases(), "pending": []})
        self.assertEqual(self.evaluate(), "confirm")
        _, row = self.journal("pattern")
        self.assertEqual(row["result"], "demoted")
        self.assertEqual((row["processed"], row["rate"]), (9, 6 / 9))
        self.assertEqual((row["judgment_total"], row["judgment_passed"], row["judgment_rate"]), (3, 0, 0))

    def test_rejected_draft_records_stop(self):
        q = self.propose(body="下書き")
        state = self.answer(q, "送らない")
        self.assertNotIn("reply_draft", state)
        self.assertEqual(self.journal("reply")[-1]["result"], "rejected")
        digest = hashlib.sha256("accept\n下書き\nstop".encode()).hexdigest()[:16]
        self.assertEqual(self.cases(), [
            {"id": "jt" + digest, "at": goalie.iso(self.ts), "branch": "accept", "body": "下書き",
             "expected": "stop", "source": "rejected-draft", "question": q["id"]},
        ])

    def test_stopped_draft_records_send_with_original_body(self):
        q = self.propose(branch=None, body="最初の下書き")
        latest = self.propose(body="金額を確認します。")
        state = self.answer(q, "送る")
        self.assertEqual(state["reply_draft"]["body"], "金額を確認します。")
        state = self.answer(latest, "送る")
        self.assertNotIn("reply_draft", state)
        self.assertNotIn("reply_send", state)
        self.assertEqual(self.journal("reply")[-1]["result"], "stopped-answered")
        self.assertEqual([(case["branch"], case["body"], case["expected"], case["source"], case["question"])
                          for case in self.cases()],
                         [(None, "最初の下書き", "send", "stopped-answered", q["id"]),
                          ("accept", "金額を確認します。", "send", "stopped-answered", latest["id"])])

    def test_other_outcomes_do_not_record_cases(self):
        old = self.propose()
        current = self.propose(body="別の下書き")
        self.answer(old, "送らない")
        self.assertEqual(self.journal("reply")[-1]["result"], "stale")
        state = goalie.load_state(self.folder)
        state["reply_send"] = {"status": "unknown", "branch": "accept"}
        goalie.save_state(self.folder, state)
        self.answer(current, "送る")
        self.assertEqual(self.journal("reply")[-1]["result"], "blocked")
        for result in ("not-sent", "sent"):
            state = goalie.load_state(self.folder)
            state["reply_send"] = {"status": "unknown", "branch": "accept"}
            goalie.save_state(self.folder, state)
            goalie.resolve_send(self.ws, self.folder.name, result, self.ts)
            self.assertEqual(self.journal("reply")[-1]["result"], f"resolved-{result}")
        current = self.propose()
        self.answer(current, "送る")
        self.assertEqual(self.journal("reply")[-1]["result"], "confirmed")
        self.evaluate()
        stopped = self.propose(branch=None)
        self.answer(stopped, "送らない")
        self.assertEqual(self.journal("reply")[-1]["result"], "stopped-answered")
        self.change_pattern(send_permission="auto")
        self.propose()
        self.assertEqual([row["result"] for row in self.journal("reply")[-2:]], ["sending", "sent"])
        self.assertEqual(self.cases(), [])

    def test_deferring_a_draft_does_not_record_a_stop_judgment(self):
        state = self.answer(self.propose(), "確認してから決めます")
        self.assertNotIn("reply_send", state)
        self.assertEqual(self.cases(), [])

    def test_replay_passes_after_branch_is_restored(self):
        q = self.propose(body="金額のご案内")
        self.answer(q, "送る")
        branches = pattern()["branches"]
        current = self.change_pattern(branches=[branches[0]], arrange={"forbidden": []})
        self.assertEqual(goalie.judgment_test_pass_rate(self.folder, current), (1, 0))
        current = self.change_pattern(branches=branches)
        self.assertEqual(goalie.judgment_test_pass_rate(self.folder, current), (1, 1))

    def test_three_failed_cases_block_graduation_and_exact_threshold_allows_it(self):
        for i in range(3):
            self.answer(self.propose(body=f"下書き {i}"), "送らない")
        self.sent(12)
        self.assertEqual(goalie.reply_hit_counts(self.journal("reply")), (15, 12))
        self.assertEqual(self.evaluate(), "confirm")
        self.assertEqual(self.journal("pattern"), [])
        for i in range(3, 5):
            self.answer(self.propose(body=f"下書き {i}"), "送らない")
        self.sent(8)
        self.change_pattern(arrange={"forbidden": ["下書き 0", "下書き 1", "下書き 2", "下書き 3"]})
        self.assertEqual(self.evaluate(), "auto")
        row, = self.journal("pattern")
        self.assertEqual((row["judgment_total"], row["judgment_passed"], row["judgment_rate"]), (5, 4, 0.8))

    def test_fewer_cases_than_minimum_do_not_block_graduation(self):
        for i in range(2):
            self.answer(self.propose(body=f"下書き {i}"), "送らない")
        self.sent(8)
        self.assertEqual(self.evaluate(), "auto")
        row, = self.journal("pattern")
        self.assertEqual((row["judgment_total"], row["judgment_passed"], row["judgment_rate"]), (2, 0, 0))

    def test_demotion_counts_post_graduation_cases_and_resets_graduation_window(self):
        for i in range(2):
            self.answer(self.propose(branch=None, body=f"卒業前 {i}"), "送る")
        self.sent(8)
        self.assertEqual(self.evaluate(), "auto")
        self.ts += 1
        for i in range(3):
            self.sent(2)
            self.answer(self.propose(branch=None, body=f"卒業後 {i}"), "送る")
            if i < 2:
                self.assertEqual(self.evaluate(), "auto")
        self.assertEqual(self.evaluate(), "confirm")
        _, row = self.journal("pattern")
        self.assertEqual(row["result"], "demoted")
        self.assertEqual((row["processed"], row["rate"]), (9, 6 / 9))
        self.assertEqual((row["judgment_total"], row["judgment_passed"], row["judgment_rate"]), (3, 0, 0))
        self.assertEqual(self.evaluate(), "confirm")
        self.ts += 1
        self.sent(5)
        self.assertEqual(self.evaluate(), "auto")
        row = self.journal("pattern")[-1]
        self.assertEqual((row["judgment_total"], row["judgment_passed"], row["judgment_rate"]), (0, 0, None))

    def test_report_lists_failed_cases_only_for_reply_work(self):
        self.assertNotIn("判定テスト", self.report())
        self.answer(self.propose(body="別の下書き"), "送らない")
        self.answer(self.propose(body="この案は見送り"), "送らない")
        failed, passed = self.cases()
        self.change_pattern(arrange={"forbidden": ["見送り"]})
        out = self.report()
        self.assertIn("判定テスト: 2 件、ヒット 1 件（50.0%）", out)
        self.assertIn(f"{failed['id']} / branch: accept / expected: stop / source: rejected-draft", out)
        self.assertNotIn(passed["id"], out)

    def test_report_uses_post_graduation_window_for_graduated_pattern(self):
        for i in range(2):
            self.answer(self.propose(branch=None, body=f"卒業前 {i}"), "送る")
        self.sent(8)
        self.assertEqual(self.evaluate(), "auto")
        self.ts += 1
        self.answer(self.propose(branch=None, body="卒業後"), "送る")
        out = self.report()
        self.assertIn("判定テスト: 1 件、ヒット 0 件（0.0%）", out)
        self.assertNotIn("卒業前", out)

    def test_empty_body_case_is_not_recorded(self):
        q = self.propose(branch=None, body="最初の下書き")
        state = goalie.load_state(self.folder)
        state["questions"][-1].pop("reply_body", None)
        state.pop("reply_draft", None)
        goalie.save_state(self.folder, state)
        self.answer(q, "送る")
        self.assertEqual(self.journal("reply")[-1]["result"], "stopped-answered")
        self.assertEqual(self.cases(), [])

    def test_policy_override_changes_judgment_gate(self):
        for i in range(3):
            self.answer(self.propose(body=f"下書き {i}"), "送らない")
        self.sent(12)
        # 既定（3件・0.8）では判定テストのゲートで卒業が止まる。
        self.assertEqual(self.evaluate(), "confirm")
        # 件数の下限を上げるとゲートが素通りして卒業する。
        goalie.write_json(self.ws / "policy.json", {"delegation": {
            "pattern_graduation_judgment_min_count": 10}})
        self.assertEqual(self.evaluate(), "auto")

    def test_identical_cases_are_recorded_once(self):
        first = self.propose()
        self.answer(first, "送らない")
        self.ts += 1
        second = self.propose()
        self.assertNotEqual(first["id"], second["id"])
        self.answer(second, "送らない")
        case, = self.cases()
        self.assertEqual(case["question"], first["id"])
