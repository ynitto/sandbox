"""判断の理由の引き継ぎと、判断基準カードの読み書き・承認・掲載・割れた組を確かめる。"""

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_patterns import goalie
from test_discovery_workspace import WorkspaceBase


class JudgmentBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Path(tmp.name).resolve()
        self.ts = 1760000000
        goalie.init_workspace(self.ws, "作業場", self.ts)

    def work(self, request="A社への返信", *, private=False):
        ident = goalie.register_work(self.ws, request, self.ts, intake="skipped")
        folder = goalie.work_dir(self.ws, ident)
        if private:
            state = goalie.load_state(folder)
            state["discovery_origin"] = {"visibility": "private"}
            goalie.save_state(folder, state)
        return folder

    def judge(self, folder, ident, verdict, summary, *, action="hub.comment", body="", criteria=(), ts=None):
        """承認待ちを 1 件作り、利用者の返事で決める。"""
        state = goalie.load_state(folder)
        entry = {"id": ident, "action": action, "summary": summary, "status": "pending",
                 "proposal": {"body": body}}
        if criteria:
            entry["criteria"] = list(criteria)
        state.setdefault("approvals", []).append(entry)
        verb, _, why = verdict.partition(" ")
        goalie.take_reply(folder, state, {}, "利用者", f"{verb} {ident} {why}".strip(), {},
                          self.ts if ts is None else ts)
        goalie.save_state(folder, state)

    def rows(self, *folders):
        return goalie.collect_judgments(folders)

    def prompt(self, folder, policy=None):
        return goalie.build_work_prompt(folder, goalie.load_state(folder), policy or {}, [], ["event"], self.ts)

    def cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = goalie.main(["policy", "criteria", *argv])
        return code, out.getvalue(), err.getvalue()


class JudgmentReasonTest(JudgmentBase):
    def test_rejection_reason_and_action_reach_the_judgment_and_the_prompt(self):
        folder = self.work()
        self.judge(folder, "a1", "却下 納期が未確定", "A社への返信")
        row, = self.rows(folder)
        self.assertEqual((row["action"], row["reason"], row["decision"], row["visibility"]),
                         ("hub.comment", "納期が未確定", "却下", "public"))
        self.assertIn("人の判断: 却下（推奨と相違） / 理由: 納期が未確定", self.prompt(self.work()))

    def test_old_journal_rows_take_the_reason_from_state(self):
        folder = self.work()
        state = goalie.load_state(folder)
        state["approvals"] = [{"id": "a1", "action": "run", "summary": "公開", "status": "rejected",
                               "decided_by": "利用者", "note": "まだ早い"}]
        goalie.save_state(folder, state)
        goalie.append_journal(folder, {"kind": "approval", "id": "a1", "summary": "公開", "decision": "却下",
                                       "recommendation": "実行する", "hit": False, "by": "利用者"}, self.ts)
        goalie.append_journal(folder, {"kind": "question", "id": "q9", "question": "公開しますか",
                                       "answer": "はい", "by": "利用者"}, self.ts)
        rows = {row["id"]: row for row in self.rows(folder)}
        self.assertEqual((rows["a1"]["reason"], rows["a1"]["action"]), ("まだ早い", "run"))
        self.assertEqual((rows["q9"]["reason"], rows["q9"]["options"]), ("", []))

    def test_reason_is_one_bounded_line(self):
        folder = self.work()
        self.judge(folder, "a1", "却下 一行目\n## 次の見出し" + "長" * 300, "A社への返信")
        reason = self.rows(folder)[0]["reason"]
        self.assertTrue(reason.startswith("一行目 ## 次の見出し"))
        self.assertEqual(len(reason), 200)

    def test_private_reason_is_not_carried_into_other_work(self):
        self.judge(self.work(private=True), "a1", "却下 極秘の理由", "A社への返信")
        self.assertNotIn("極秘の理由", self.prompt(self.work()))
        self.assertIn("極秘の理由", self.prompt(self.work(private=True)))


class RejectedProposalTest(WorkspaceBase):
    def reject(self, ident, title, reason, **fields):
        path = self.queue(ident, status="rejected")
        row = goalie.read_json(path, {})
        row.update(title=title, why="設計", signal_ids=["old"], **fields)
        row["decision"] = {"at": goalie.iso(self.ts), "by": "利用者", "reason": reason}
        goalie.write_json(path, row)

    def section(self):
        return goalie.rejected_section(self.ws, self.evidence)

    def test_only_similar_public_human_rejections_are_shown(self):
        self.assertEqual(self.section(), ("", []))
        self.reject("p1", "設計済みで未実装の plan を進める", "来期まで\n待つ")
        self.reject("p2", "lunch menu", "関係ない理由")
        self.reject("p3", "設計済みで未実装の plan を直す", "極秘の理由", visibility="private")
        self.reject("p4", "設計済みで未実装の plan を消す", "出典不明の理由", origin="feed",
                    evidence=[], source_ids=["x"], source_held={"state": "missing"})
        text, ids = self.section()
        self.assertEqual(ids, ["p1"])
        self.assertIn("- 設計済みで未実装の plan を進める / 見送った理由: 来期まで 待つ", text)
        for hidden in ("関係ない", "極秘", "出典不明"):
            self.assertNotIn(hidden, text)

    def test_at_most_five_rejections(self):
        for number in range(7):
            self.reject(f"p{number}", f"設計済みで未実装の plan {number}", f"理由{number}")
        self.assertEqual(len(self.section()[1]), 5)

    def test_evaluation_carries_the_reason_and_stops_when_it_turns_private(self):
        self.reject("p1", "設計済みで未実装の plan を進める", "来期まで待つ")
        with patch.object(goalie, "run_discovery_job"):
            goalie.cycle_discovery(self.ws, self.policy, self.ts)
        self.assertIn("来期まで待つ", (self.folder / "prompt.md").read_text(encoding="utf-8"))
        self.assertEqual(goalie.evaluation_source_status(self.ws), "ok")
        row = goalie.read_json(self.folder / "proposals" / "p1.json", {})
        goalie.write_json(self.folder / "proposals" / "p1.json", {**row, "visibility": "private"})
        self.assertEqual(goalie.evaluation_source_status(self.ws), "private")


if __name__ == "__main__":
    unittest.main()
