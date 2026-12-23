"""返信予約の登録、分岐照合、下書きの確認を確かめる。"""

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import goalie


def pattern(**overrides):
    return {
        "target": {"channel": "gitlab", "counterpart": "先方"},
        "branches": [
            {"key": "reject", "condition": "先方が拒否した", "intent": "お礼"},
            {"key": "accept", "condition": "先方が了承した", "draft": "ありがとうございます"},
        ],
        "arrange": {"allowed": ["言い回し"], "forbidden": ["金額"]},
        **overrides,
    }


class PatternTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Path(tmp.name) / "workspace"
        self.file = Path(tmp.name) / "reservation.json"
        self.ts = 1760000000
        goalie.init_workspace(self.ws, "作業場", self.ts)

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = goalie.main([*args, "--dir", str(self.ws)])
        return code, out.getvalue().strip(), err.getvalue().strip()

    def reserve(self, value):
        goalie.write_json(self.file, value)
        return self.cli("work", "add", "--reservation-file", str(self.file))

    def outbox(self, folder, prop):
        goalie.write_json(folder / "outbox" / "01.json", prop)
        self.assertEqual(goalie._act_work(folder, self.ts), 0)
        return goalie.load_state(folder)

    def answer(self, folder, question, answer):
        state = goalie.load_state(folder)
        result = goalie.take_reply(folder, state, goalie.load_policy(folder), "利用者",
                                   f"{question['id']} {answer}", {}, self.ts)
        self.assertEqual(result, "answer")
        goalie.save_state(folder, state)
        return state

    def journal(self, folder):
        return list(goalie.json_lines(folder / "journal.jsonl"))

    def test_validation_collects_errors(self):
        errors = goalie.validate_pattern(pattern(target={}, branches=[], form="hybrid",
                                                 arrange={"forbidden": "金額"}, send_permission="yes"))
        self.assertEqual(len(errors), 5)
        for field in ("target.counterpart", "branches", "machine", "arrange.forbidden", "send_permission"):
            self.assertTrue(any(field in e for e in errors), errors)
        branches = [{"key": "a", "condition": "了承", "intent": "感謝"}, {"key": "a"}]
        errors = goalie.validate_pattern(pattern(branches=branches, form="state-machine", machine="../a"))
        for field in ("重複", "condition", "intent", "machine"):
            self.assertTrue(any(field in e for e in errors), errors)
        self.assertEqual(goalie.validate_pattern(pattern(form="state-machine", machine="reply-flow")), [])

    def test_direct_registration_and_invalid_file(self):
        code, _, err = self.reserve(pattern(branches=[], form="state-machine"))
        self.assertEqual(code, 2)
        self.assertIn("branches", err)
        self.assertIn("machine", err)
        self.assertEqual(goalie.load_index(self.ws)["works"], {})
        self.file.write_text("{", encoding="utf-8")
        self.assertEqual(self.cli("work", "add", "--reservation-file", str(self.file))[0], 2)

        code, ident, err = self.reserve(pattern())
        self.assertEqual(code, 0, err)
        folder = goalie.work_dir(self.ws, ident)
        state = goalie.load_state(folder)
        self.assertEqual(state["source"], "reservation")
        self.assertEqual(state["intake"]["status"], "skipped")
        self.assertEqual(state["pattern"], pattern(status="registered", form="free", send_permission="confirm"))
        self.assertIn("先方が了承した", state["request"])
        self.assertEqual(goalie.load_index(self.ws)["works"][ident]["summary"], "返信予約: 先方")

    def test_pattern_proposal_confirmation_and_discard(self):
        for answer in ("登録する", "登録しない"):
            with self.subTest(answer=answer):
                ident = goalie.register_work(self.ws, "会話例から教える", self.ts, intake="skipped")
                folder = goalie.work_dir(self.ws, ident)
                state = goalie.load_state(folder)
                prompt = goalie.build_work_prompt(folder, state, goalie.load_policy(folder), [], ["start"], self.ts)
                self.assertIn('"kind": "pattern"', prompt)
                prop = {"kind": "pattern", "pattern": pattern(form="hybrid", machine="reply-flow"),
                        "examples": ["例への参照"]}
                state = self.outbox(folder, prop)
                self.assertEqual(state["pattern"]["status"], "draft")
                self.assertEqual(state["pattern"]["form"], "free")
                self.assertNotIn("machine", state["pattern"])
                self.assertEqual(state["pattern"]["examples"], prop["examples"])
                question = state["questions"][-1]
                self.assertEqual(question["tag"], "pattern")
                self.assertEqual(question["question"], "このパターンを登録しますか")
                self.assertEqual(question["options"], ["登録する", "登録しない"])
                state = self.answer(folder, question, answer)
                if answer == "登録する":
                    self.assertEqual(state["pattern"]["status"], "registered")
                    after = self.outbox(folder, prop)
                    self.assertEqual(after["pattern"], state["pattern"])
                    self.assertEqual(self.journal(folder)[-1]["result"], "denied")
                else:
                    self.assertNotIn("pattern", state)
                    self.assertTrue(any(row["result"] == "discarded" for row in self.journal(folder)))

    def test_event_prompt_ranks_candidates_and_points_to_machine(self):
        for form in ("state-machine", "hybrid"):
            with self.subTest(form=form):
                code, ident, err = self.reserve(pattern(form=form, machine="reply-flow"))
                self.assertEqual(code, 0, err)
                folder = goalie.work_dir(self.ws, ident)
                self.assertEqual(self.cli("intake", "event", "--work", ident, "--text", "先方が了承した")[0], 0)
                with patch.object(goalie, "run_work_job"):
                    self.assertTrue(goalie._tick_work(folder, self.ts))
                prompt = (folder / "prompt.md").read_text(encoding="utf-8")
                self.assertIn("## 返信予約", prompt)
                self.assertIn(".statemachine/reply-flow/workflow.yaml", prompt)
                self.assertIn("状態遷移と遷移条件" if form == "state-machine" else "各状態の処理", prompt)
                self.assertLess(prompt.index("- accept: 1.000"), prompt.index("- reject:"))
                state = goalie.load_state(folder)
                unrelated = goalie.build_work_prompt(folder, state, goalie.load_policy(folder),
                                                     [{"text": "hello"}], ["event"], self.ts)
                self.assertIn("一致しそうな分岐はありません", unrelated)

    def test_reply_sends_in_scope_and_stops_outside_scope(self):
        for branch, body, result in (
            ("accept", "ありがとうございます。\n次の手順をお知らせします。", "sent"),
            ("accept", "金額を変更します。", "stopped"),
            (None, "確認します。", "stopped"),
        ):
            with self.subTest(branch=branch, result=result):
                code, ident, err = self.reserve(pattern(send_permission="auto"))
                self.assertEqual(code, 0, err)
                folder = goalie.work_dir(self.ws, ident)
                prop = {"kind": "reply", "branch": branch, "body": body, "why": "想定と異なる反応"}
                with patch.object(goalie, "execute") as execute:
                    state = self.outbox(folder, prop)
                    self.assertEqual(state["approvals"], [])
                    comment = (folder / "hub-comment.txt").read_text(encoding="utf-8")
                    self.assertIn(body, comment)
                    if result == "stopped":
                        self.assertEqual(state["reply_draft"], {"branch": branch, "body": body, "at": goalie.iso(self.ts)})
                        question = state["questions"][-1]
                        self.assertEqual(question["tag"], "reply-send")
                        self.assertEqual(question["options"], ["送る", "送らない"])
                        self.assertEqual(question["recommendation"], "送らない")
                        self.assertIs(question["auto_follow"], False)
                        self.assertIn("想定外のため止めました", comment)
                    else:
                        self.assertEqual(state["questions"], [])
                        self.assertEqual(state["reply_send"]["status"], "sent")
                        self.assertEqual(comment, body + "\n")
                    execute.assert_not_called()
                rows = [row for row in self.journal(folder) if row["kind"] == "reply"]
                expected = ["sending", "sent"] if result == "sent" else ["stopped"]
                self.assertEqual([(row["result"], row["branch"]) for row in rows],
                                 [(outcome, branch) for outcome in expected])

    def test_reply_requires_registered_pattern_and_known_branch(self):
        ident = goalie.register_work(self.ws, "普通の仕事", self.ts, intake="skipped")
        prop = {"kind": "reply", "branch": "unknown", "body": "下書き"}
        folder = goalie.work_dir(self.ws, ident)
        self.assertNotIn("reply_draft", self.outbox(folder, prop))
        self.assertEqual(self.journal(folder)[-1]["result"], "denied")

        _, ident, _ = self.reserve(pattern())
        folder = goalie.work_dir(self.ws, ident)
        self.assertNotIn("reply_draft", self.outbox(folder, prop))
        self.assertEqual(self.journal(folder)[-1]["result"], "denied")

        for proposal in (prop, {"kind": "pattern", "pattern": pattern()}):
            result = goalie.handle(self.ws, {}, {}, proposal, self.ts, [], [])
            self.assertEqual(result["result"], "denied")

    def test_invalid_pattern_proposal_and_ordinary_ask_auto_follow(self):
        ident = goalie.register_work(self.ws, "普通の仕事", self.ts, intake="skipped")
        folder = goalie.work_dir(self.ws, ident)
        state = self.outbox(folder, {"kind": "pattern", "pattern": pattern(target={}, branches=[])})
        self.assertNotIn("pattern", state)
        denial = self.journal(folder)[-1]
        self.assertEqual(denial["result"], "denied")
        self.assertIn("target.counterpart", denial["why"])
        self.assertIn("branches", denial["why"])
        state = self.outbox(folder, {"kind": "ask", "question": "続けますか", "recommendation": "はい",
                                     "reason": "次の手順の確認", "auto_follow": False})
        self.assertIs(state["questions"][-1]["auto_follow"], False)
