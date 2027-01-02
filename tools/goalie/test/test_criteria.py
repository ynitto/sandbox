"""判断の理由の引き継ぎと、判断基準カードの読み書き・承認・掲載・割れた組を確かめる。"""

import contextlib
import io
import json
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
        self.reject("p4", "設計済みで未実装の plan を消す", "出典不明の理由", origin="events",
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


CARD = """---
kind: judgment-criterion
topic: 社外への返信
visibility: public
decision: 自分で確かめてから送る
---
# 納期に触れた社外への返信は確かめる

## 条件
- A社など社外宛ての返信で、納期の日付に触れている

## 例外
- 日付が合意済み

## 根拠
- 2026-12-27 の回答

## 未確認
- 社内宛てでも同じか
"""


class CardTest(JudgmentBase):
    def add(self, text=CARD, *, approve=True):
        path = self.ws / "card.md"
        path.write_text(text, encoding="utf-8")
        code, out, err = self.cli("import", str(path), "--dir", str(self.ws))
        self.assertEqual(code, 0, err)
        ident = out.split()[0]
        if approve:
            self.approve(ident)
        return ident, self.ws / "criteria" / f"{ident}.md"

    def approve(self, ident, ts=None):
        with patch.object(goalie, "now_ts", return_value=self.ts if ts is None else ts):
            code, _, err = self.cli("approve", ident, "--dir", str(self.ws), "--reason", "確かめた")
        self.assertEqual(code, 0, err)

    def status(self):
        return self.cli("list", "--dir", str(self.ws))[1]

    def shown(self, folder=None, policy=None):
        folder = folder or self.work("A社への返信で納期を伝える")
        with contextlib.redirect_stderr(io.StringIO()) as err:
            text = self.prompt(folder, policy)
        return text, err.getvalue()

    def test_import_is_a_hypothesis_until_approved(self):
        ident, path = self.add(approve=False)
        self.assertEqual(self.add(approve=False)[0], ident)
        self.assertIn("status: hypothesis", path.read_text(encoding="utf-8"))
        self.assertNotIn(ident, self.shown()[0])
        self.approve(ident)
        self.assertIn("status: approved", path.read_text(encoding="utf-8"))
        text, _ = self.shown()
        self.assertIn(ident, text)
        self.assertIn("例外: - 日付が合意済み", text)
        self.assertNotIn(ident, self.shown(self.work("料理の味付け"))[0])

    def test_the_sample_card_of_the_elicitation_guide_can_be_imported(self):
        guide = Path(__file__).resolve().parents[3] / ".github/skills/grill-with-docs/references/elicitation.md"
        sample = guide.read_text(encoding="utf-8").split("```md\n", 1)[1].split("```", 1)[0]
        ident, _ = self.add(sample, approve=False)
        self.assertIn(ident, self.status())

    def test_tacit_knowledge_card_needs_approval_and_a_private_match(self):
        sample = Path(__file__).resolve().parents[3] / ".github/skills/tacit-knowledge/assets/weekly-zero-criterion.md"
        ident, _ = self.add(sample.read_text(encoding="utf-8"), approve=False)
        request = "週報の集計が0件で取込途中のときの記載"
        private = self.work(request, private=True)
        self.assertNotIn(ident, self.shown(private)[0])
        self.approve(ident)
        self.assertNotIn(ident, self.shown(self.work(request))[0])
        prompt, _ = self.shown(private)
        self.assertIn(ident, prompt)
        self.assertIn("集計待ち", prompt)
        self.assertIn("訂正", prompt)

    def test_bad_cards_are_refused(self):
        for old, new in (("kind: judgment-criterion", "kind: memo"), ("visibility: public\n", ""),
                         ("visibility: public", "visibility: all"), ("decision: 自分で確かめてから送る", "decision:"),
                         ("## 未確認\n- 社内宛てでも同じか\n", ""), ("## 例外", "## 覚え書き"),
                         ("- 日付が合意済み", "長" * 3000)):
            with self.subTest(new=new[:20]):
                path = self.ws / "bad.md"
                path.write_text(CARD.replace(old, new), encoding="utf-8")
                self.assertEqual(self.cli("import", str(path), "--dir", str(self.ws))[0], 1)
        self.assertFalse((self.ws / "criteria").exists())

    def test_editing_an_approved_card_needs_a_new_approval(self):
        ident, path = self.add()
        path.write_text(path.read_text(encoding="utf-8").replace("合意済み", "未定"), encoding="utf-8")
        self.assertNotIn(ident, self.shown()[0])
        self.assertIn("承認した後に内容が変わりました", self.status())
        self.approve(ident)
        self.assertIn("日付が未定", self.shown()[0])

    def test_rejected_card_is_not_shown(self):
        ident, _ = self.add()
        self.assertEqual(self.cli("reject", ident, "--dir", str(self.ws), "--reason", "古い")[0], 0)
        self.assertNotIn(ident, self.shown()[0])

    def test_private_cards_reach_only_private_work(self):
        ident, _ = self.add(CARD.replace("visibility: public", "visibility: private"))
        self.assertNotIn(ident, self.shown()[0])
        self.assertIn(ident, self.shown(self.work("A社への返信で納期を伝える", private=True))[0])

    def test_private_cards_say_where_they_are_used(self):
        note = "非共有の仕事だけに載ります"
        private, _ = self.add(CARD.replace("visibility: public", "visibility: private"))
        self.assertIn(note, self.status())
        self.assertIn(note, self.cli("approve", private, "--dir", str(self.ws), "--reason", "x")[1])
        public, _ = self.add()
        self.assertNotIn(note, self.cli("approve", public, "--dir", str(self.ws), "--reason", "x")[1])

    def test_two_overridden_recommendations_stop_the_card_until_reapproved(self):
        ident, _ = self.add()
        folder = self.work()
        self.judge(folder, "a1", "却下", "A社への返信", criteria=[ident], ts=self.ts + 10)
        self.judge(folder, "a2", "承認", "A社への返信", criteria=[ident], ts=self.ts + 20)
        self.assertIn(ident, self.shown()[0])
        self.judge(folder, "a3", "却下", "A社への返信", criteria=[ident], ts=self.ts + 30)
        self.assertNotIn("## 承認済みの判断基準", self.shown()[0])
        self.assertIn("2 件覆された", self.status())
        self.approve(ident, self.ts + 40)
        self.assertIn("## 承認済みの判断基準", self.shown()[0])

    def test_overrides_trace_only_sourced_misses_for_this_approval(self):
        ident, _ = self.add()
        folder = self.work()
        self.judge(folder, "a1", "却下", "承認前", criteria=[ident], ts=self.ts - 5)
        self.judge(folder, "a2", "却下", "別の基準", ts=self.ts + 5)
        self.judge(folder, "a3", "承認", "一致", criteria=[ident], ts=self.ts + 6)
        self.judge(folder, "a4", "却下 未確定", "日付の返信", criteria=[ident], ts=self.ts + 7)
        hidden = self.work(private=True)  # 元の提案をたどれない
        self.judge(hidden, "a5", "却下", "非共有の本文", criteria=[ident], ts=self.ts + 8)
        self.assertIn("2 件覆された", self.status())
        args = ("overrides", ident, "--dir", str(self.ws))
        code, text, err = self.cli(*args)
        self.assertEqual(code, 0, err)
        self.assertIn("未確定", text)
        self.assertNotIn("非共有の本文", text)
        item, = json.loads(self.cli(*args, "--json")[1])
        self.assertEqual((item["id"], item["decision"], item["reason"]), ("a4", "却下", "未確定"))
        self.approve(ident, self.ts + 10)
        self.assertEqual(json.loads(self.cli(*args, "--json")[1]), [])

    def test_only_shown_cards_are_recorded_as_followed(self):
        ident, _ = self.add()
        folder = self.work("A社への返信で納期を伝える")
        state = goalie.load_state(folder)
        goalie.build_work_prompt(folder, state, {}, [], ["event"], self.ts)
        self.assertEqual(state["criteria_shown"], [ident])
        ask = {"question": "送りますか", "options": ["送る", "送らない"], "recommendation": "送る",
               "reason": "基準どおり", "criteria": [ident, "jc-unknown", 3]}
        self.assertEqual(goalie.handle_ask(state, ask, self.ts, [])["result"], "done")
        self.assertEqual(state["questions"][0]["criteria"], [ident])
        goalie.take_reply(folder, state, {}, "利用者", "q1 送らない", {}, self.ts + 1)
        goalie.save_state(folder, state)
        self.assertEqual(self.rows(folder)[0]["criteria"], [ident])
        for bad in (None, ident, {"a": 1}):
            self.assertEqual(goalie.followed_criteria(state, {"criteria": bad}), [])

    def test_wake_journal_names_the_shown_cards(self):
        ident, _ = self.add()
        folder = self.work("A社への返信で納期を伝える")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(goalie._tick_work(folder, self.ts))
        wake, = [row for row in goalie.json_lines(folder / "journal.jsonl") if row.get("result") == "wake"]
        self.assertEqual(wake["criteria"], [ident])

    def test_broken_files_and_settings_stop_only_the_cards(self):
        ident, path = self.add()
        good = path.read_text(encoding="utf-8")
        path.write_text("壊れた", encoding="utf-8")
        self.assertNotIn("## 承認済みの判断基準", self.shown()[0])
        self.assertIn("読めません", self.status())
        path.write_text(good, encoding="utf-8")
        for setting in ("yes", {"enabled": "yes"}, {"prompt_limit": -1}, {"prompt_limit": True}, {"prompt_limit": 9}):
            with self.subTest(setting=setting):
                text, err = self.shown(policy={"delegation": {"criteria": setting}})
                self.assertNotIn("## 承認済みの判断基準", text)
                self.assertIn("判断基準", err)
        self.assertNotIn(ident, self.shown(policy={"delegation": {"criteria": {"enabled": False}}})[0])
        ledger = self.ws / ".goalie" / "criteria.json"
        for broken in ("{", "[]", '{"cards": {"x": 1}}'):
            with self.subTest(broken=broken):
                ledger.write_text(broken, encoding="utf-8")
                text, err = self.shown()
                self.assertNotIn("## 承認済みの判断基準", text)
                self.assertIn("## やり方", text)
                self.assertIn("判断基準", err)
                self.assertEqual(self.cli("approve", ident, "--dir", str(self.ws), "--reason", "x")[0], 1)
                self.assertEqual(ledger.read_text(encoding="utf-8"), broken)

    def test_symlinks_are_not_followed(self):
        outside = self.ws / "outside"
        outside.mkdir()
        try:
            (self.ws / "criteria").symlink_to(outside, target_is_directory=True)
        except OSError as error:
            self.skipTest(str(error))
        path = self.ws / "card.md"
        path.write_text(CARD, encoding="utf-8")
        self.assertEqual(self.cli("import", str(path), "--dir", str(self.ws))[0], 1)
        self.assertEqual(list(outside.iterdir()), [])

    def test_unknown_ids_and_paths_are_refused(self):
        self.add()
        for ident in ("jc-000000000000", "../card", "card"):
            self.assertEqual(self.cli("show", ident, "--dir", str(self.ws))[0], 1)

    def test_approval_levels_do_not_change(self):
        policy = {"actions": {"hub.comment": "ask"}}
        folder = self.work("A社への返信で納期を伝える")
        self.add()
        state = goalie.load_state(folder)
        goalie.build_work_prompt(folder, state, policy, [], ["event"], self.ts)
        prop = {"kind": "act", "action": "hub.comment", "body": "送った", "why": "基準どおり",
                "criteria": state["criteria_shown"]}
        self.assertEqual(goalie.level_of(policy, "hub.comment", prop), "ask")


class SplitPairTest(JudgmentBase):
    def pairs(self, *folders):
        import criteria
        return [(pair["left"]["id"], pair["right"]["id"]) for pair in criteria.split_pairs(self.rows(*folders))]

    def test_similar_situations_with_opposite_decisions_are_paired(self):
        folder = self.work()
        self.judge(folder, "a1", "承認", "A社への返信: 担当を紹介する")
        self.judge(folder, "a2", "却下 納期が未確定", "B社への返信: 納期を伝える")
        self.judge(folder, "a3", "却下", "サーバーの再起動")
        self.assertEqual(self.pairs(folder), [("a1", "a2")])
        code, out, _ = self.cli("candidates", "--dir", str(self.ws), "--explain")
        self.assertEqual(code, 0)
        for part in ("類似度", "A社への返信", "B社への返信", "理由: 納期が未確定", "割れた組: 1 件"):
            self.assertIn(part, out)

    def test_pairs_need_the_same_kind_of_judgment(self):
        public, private = self.work(), self.work(private=True)
        self.judge(public, "a1", "承認", "A社への返信")
        self.judge(public, "a2", "承認", "A社への返信 2")
        self.judge(public, "a3", "却下", "A社への返信 3", action="run")
        self.judge(private, "a4", "却下", "A社への返信 4")
        self.judge(public, "a5", "却下", "A社への返信")
        self.assertEqual(self.pairs(public, private), [("a2", "a5")])

    def test_questions_need_the_same_options_and_one_of_them_as_the_answer(self):
        folder = self.work()
        state = goalie.load_state(folder)
        state["questions"] = [
            {"id": f"q{n}", "question": f"資料 {n} を公開しますか", "options": options, "answer": answer,
             "answered_at": goalie.iso(self.ts), "answered_by": "利用者"}
            for n, (options, answer) in enumerate((
                (["公開", "保留"], "公開"), (["保留", "公開"], "保留。来週に"), (["公開", "中止"], "中止"),
                (["公開", "保留"], "先に相談"), ([], "保留")), 1)]
        goalie.save_state(folder, state)
        self.assertEqual(self.pairs(folder), [("q1", "q2")])

    def test_one_judgment_belongs_to_one_pair(self):
        folder = self.work()
        self.judge(folder, "a1", "承認", "A社への返信")
        self.judge(folder, "a2", "却下", "A社への返信 納期")
        self.judge(folder, "a3", "却下", "A社への返信 納期 見積もり 契約 請求")
        self.assertEqual(self.pairs(folder), [("a1", "a2")])


class SplitProposalTest(WorkspaceBase):
    def test_human_decisions_on_proposals_are_compared(self):
        for ident, title, status, by in (("p1", "設計書の索引を作る", "approved", "利用者"),
                                         ("p2", "設計書の索引を直す", "rejected", "利用者"),
                                         ("p3", "設計書の索引を消す", "rejected", "policy")):
            path = self.queue(ident, status=status)
            row = goalie.read_json(path, {})
            row.update(title=title)
            row["decision"]["by"] = by
            goalie.write_json(path, row)
        rows = goalie.comparable_judgments(self.ws)
        self.assertEqual([(row["id"], row["decision"], row["reason"]) for row in rows],
                         [("p1", "採用", "確認済み"), ("p2", "見送り", "確認済み")])


if __name__ == "__main__":
    unittest.main()
