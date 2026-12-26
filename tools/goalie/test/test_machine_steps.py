"""ステートマシンを指名した依頼を、マシンの 1 ステートずつ渡す（machine_steps）。

statemachine-use の本物の next_state.py を、置き場所（skill_home）に写して使う。判定 AI（agent-herd）は差し替える。
"""

from __future__ import annotations

import contextlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import machine_steps  # noqa: E402
import report_ticket  # noqa: E402
import runner as job  # noqa: E402

SKILL = Path(__file__).resolve().parents[3] / ".github" / "skills" / "statemachine-use"

LINEAR = """
name: linear
initial_state: draft
states:
  draft:
    description: 下書き
    action: "{{input}} の下書きを作る"
    output_validator: "startswith:OK,FAILED"
  review:
    description: 見直し
    action: 下書きを見直す
  done:
    terminal: true
    action: 仕上げて報告する
transitions:
  - from: draft
    to: review
    condition_rule: "startswith:last_output:OK"
    priority: 1
  - from: draft
    to: done
    condition_rule: "startswith:last_output:FAILED"
    priority: 2
  - from: review
    to: done
    condition: ""
"""

CHOICE = """
name: choose
initial_state: review
states:
  review:
    action: 変更を見直し、結論を書く
  approve:
    terminal: true
  revise:
    terminal: true
    action: 直す点をまとめる
transitions:
  - from: review
    to: approve
    outcome: 指摘なしで承認できる
    priority: 1
  - from: review
    to: revise
    outcome: 直すべき指摘がある
    priority: 2
"""

INPUTS = """
name: monthly
initial_state: run
inputs:
  month:
    label: 対象の月
states:
  run:
    action: "{{month}} の集計をする"
  done:
    terminal: true
transitions:
  - from: run
    to: done
    condition: ""
"""


def call(*argv: str) -> "tuple[int, str, str]":
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = job.main(list(argv))
    return code, out.getvalue(), err.getvalue()


@unittest.skipUnless(SKILL.is_dir(), "statemachine-use が無い")
class MachineStepsTest(unittest.TestCase):
    def setUp(self):
        try:
            import yaml  # noqa: F401
        except ImportError:
            self.skipTest("PyYAML が無い")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.hub, self.dest, self.home = root / "hub", root / "app", root / "copilot"
        for folder in (self.hub, self.dest):
            folder.mkdir()
        shutil.copytree(SKILL, self.home / "skills" / "statemachine-use",
                        ignore=shutil.ignore_patterns("tests", "__pycache__"))
        for name, patcher in (("skill_home", patch.object(job, "skill_home", lambda box: self.home)),
                              ("judge", patch.object(machine_steps, "judge_available", lambda: False))):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.box = self.hub / job.BOX_NAME
        self.assertEqual(call("target", "add", "--dir", str(self.hub), "--to", str(self.dest), "--name", "app")[0], 0)

    def other_target(self, name: str = "other") -> None:
        """同じ宛先は前の依頼が終わるまで次を取らないので、別の宛先に切り替える。"""
        self.dest = self.dest.with_name(name)
        self.dest.mkdir()
        self.assertEqual(call("target", "add", "--dir", str(self.hub), "--to", str(self.dest), "--name", name)[0], 0)

    def machine(self, name: str, text: str) -> Path:
        path = self.dest / ".statemachine" / name / "workflow.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def hand(self, machine: str, body: str = "README") -> "tuple[str, str]":
        job_id = job.submit(self.box, body, to=str(self.dest), machine=machine)
        text = call("next", "--dir", str(self.hub))[1]
        self.assertEqual(call("dispatched", "--dir", str(self.hub), "--id", job_id)[0], 0)
        return job_id, text

    def state(self, job_id: str) -> dict:
        return json.loads((self.box / "steps" / f"{job_id}.json").read_text(encoding="utf-8"))

    def current(self, job_id: str) -> str:
        return call("step", "--dir", str(self.hub), "--id", job_id, "--at", "2")[1]

    def answer(self, job_id: str, text: str) -> str:
        if not self.state(job_id)["ticket"]:
            self.current(job_id)   # 目印は今の手を出したときに作る
        ticket = self.state(job_id)["ticket"]
        report_ticket.answer_file(self.box, job_id, ticket).write_text(text, encoding="utf-8")
        return ticket

    def report(self, ticket: str, code: int = 0) -> str:
        result = call("report", "--dir", str(self.hub), "--ticket", ticket)
        self.assertEqual(result[0], code, result[1] + result[2])
        return result[1] + result[2]

    def result(self, job_id: str) -> str:
        return (self.box / "results" / f"{job_id}.md").read_text(encoding="utf-8")

    def test_states_are_handed_one_by_one_and_rules_decide_the_way(self):
        self.machine("linear", LINEAR)
        job_id, text = self.hand("linear", "README を直す")
        self.assertIn("ステートマシン linear の手順", text)
        self.assertIn("--at 2", text)
        first = self.current(job_id)
        self.assertIn("[1] ステート draft（下書き）", first)
        self.assertIn("README を直す の下書きを作る", first)
        self.assertIn("1 行目は OK か FAILED のどれか", first)
        self.assertNotIn("結果: <番号>", first)   # 機械で決まる分岐は Luna に訊かない
        ticket = self.answer(job_id, "ちがう\n")
        self.assertIn("1 行目は OK か FAILED で始めます", self.report(ticket, job.EXIT_USAGE))   # 出力の形を直させる
        self.answer(job_id, "OK\n下書きを作った\n")
        out = self.report(ticket)
        self.assertIn("[2] ステート review（見直し）", out)
        self.assertIn("受領済み", self.report(ticket))   # 同じ報告の送り直しでは進まない
        self.assertEqual(self.state(job_id)["machine"]["state"], "review")
        self.answer(job_id, "見直した\n")
        out = self.report(self.state(job_id)["ticket"])
        self.assertIn("ステート done", out)
        self.assertIn("仕上げて報告する", out)
        self.answer(job_id, "OK\n仕上げた\n")
        self.assertIn("この依頼は終わりました", self.report(self.state(job_id)["ticket"]))
        result = self.result(job_id)
        self.assertTrue(result.startswith("status: ok"))
        self.assertIn("ステートマシン linear: draft → review → done", result)

    def test_luna_picks_the_outcome_without_a_judge_and_unknown_stops(self):
        self.machine("choose", CHOICE)
        job_id, _ = self.hand("choose")
        text = self.current(job_id)
        self.assertIn("最後の行: 結果: <番号>", text)
        self.assertIn("1. 指摘なしで承認できる", text)
        ticket = self.answer(job_id, "見直した\n")
        self.assertIn("最後の行を「結果: <番号> 根拠: <1 文>」にします", self.report(ticket, job.EXIT_USAGE))
        self.answer(job_id, "見直した\n結果: 2 根拠: テストが無い\n")
        self.assertIn("直す点をまとめる", self.report(ticket))
        self.assertEqual(self.state(job_id)["machine"]["state"], "revise")

        self.other_target()
        self.machine("choose", CHOICE)
        other, _ = self.hand("choose")
        ticket = self.answer(other, "見直した\n結果: 0 根拠: 判断材料が足りない\n")
        self.assertIn("人の確認が必要です", self.report(ticket))
        self.assertTrue((self.box / job.ATTENTION_DIR / f"{other}.json").exists())
        self.assertIn("人の確認が必要です", self.current(other))

    def judge(self, *choices):
        """判定 AI の答えを順に返す（遷移の choice の index。None は確度不足）。"""
        answers = iter(choices)
        seen = []

        def run(questions, text):
            seen.append(text)
            pick = next(answers)
            if pick is None:
                return json.dumps({"answers": {}, "abstained": ["__outcome__"]})
            return json.dumps({"answers": {"__outcome__": {"choice": pick, "confidence": 0.9}}})

        patchers = [patch.object(machine_steps, "judge_available", lambda: True),
                    patch.object(machine_steps, "run_judge", run)]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        return seen

    def test_judge_agrees_without_seeing_luna_conclusion(self):
        seen = self.judge("0")
        self.machine("choose", CHOICE)
        job_id, _ = self.hand("choose")
        ticket = self.answer(job_id, "問題なし\n結果: 1 根拠: テストが通る\n")
        self.assertIn("この依頼は終わりました", self.report(ticket))   # approve は出力の要らない終端
        self.assertNotIn("結果:", seen[0])   # 判定 AI には Luna の結論を見せない
        self.assertIn("問題なし", seen[0])

    def test_disagreement_asks_for_evidence_once_then_stops_with_both_views(self):
        seen = self.judge("1", "1")
        self.machine("choose", CHOICE)
        job_id, _ = self.hand("choose")
        ticket = self.answer(job_id, "問題なし\n結果: 1 根拠: テストが通る\n")
        out = self.report(ticket)
        self.assertIn("根拠を足します", out)
        self.assertIn("判定 AI の答えは", out)
        self.assertEqual(self.state(job_id)["machine"]["phase"], "evidence")
        ticket = self.answer(job_id, "テストの出力を確かめた\n結果: 1 根拠: 全部通った\n")
        out = self.report(ticket)
        self.assertIn("人の確認が必要です", out)
        attention = json.loads((self.box / job.ATTENTION_DIR / f"{job_id}.json").read_text(encoding="utf-8"))
        self.assertIn("Luna: 指摘なしで承認できる", attention["detail"])
        self.assertIn("判定 AI: revise", attention["detail"])
        self.assertIn("テストの出力を確かめた", seen[1])   # 2 回目は足した根拠も材料にする

    def test_judge_abstaining_is_not_forced_into_a_choice(self):
        self.judge(None, None)
        self.machine("choose", CHOICE)
        job_id, _ = self.hand("choose")
        ticket = self.answer(job_id, "問題なし\n結果: 1 根拠: テストが通る\n")
        self.assertIn("根拠を足します", self.report(ticket))
        ticket = self.answer(job_id, "追加の確認\n結果: 1 根拠: 同じ\n")
        self.assertIn("人の確認が必要です", self.report(ticket))

    def test_interrupted_report_moves_the_machine_only_once(self):
        self.machine("linear", LINEAR)
        job_id, _ = self.hand("linear")
        ticket = self.answer(job_id, "OK\n下書き\n")
        with patch.object(report_ticket, "_save_receipt", side_effect=OSError("disk")):
            self.report(ticket, job.EXIT_FAILED)   # 遷移は記録したが、受領を保存する前に止まった
        self.assertEqual(self.state(job_id)["machine"]["state"], "review")
        self.answer_file = report_ticket.answer_file(self.box, job_id, ticket)
        self.answer_file.write_text("OK\n別の内容\n", encoding="utf-8")
        self.report(ticket, job.EXIT_USAGE)   # 別の内容は受けない
        self.answer_file.write_text("OK\n下書き\n", encoding="utf-8")
        self.report(ticket)                   # 同じ内容の送り直しは受領だけ
        data = self.state(job_id)
        self.assertEqual(data["machine"]["state"], "review")
        self.assertEqual([h["state"] for h in data["machine"]["history"]], ["draft"])
        self.assertIn("受領済み", self.report(ticket))

    def test_completion_interrupted_after_the_result_resumes_with_the_same_report(self):
        self.machine("linear", LINEAR)
        job_id, _ = self.hand("linear")
        self.report(self.answer(job_id, "FAILED\nできない\n"))   # draft → done（仕上げの手）
        ticket = self.answer(job_id, "FAILED\n仕上げられない\n")
        with patch.object(job, "clear_job_mark", side_effect=OSError("disk")):
            self.report(ticket, job.EXIT_FAILED)
        self.assertTrue(self.result(job_id).startswith("status: failed"))
        self.assertIn("この依頼は終わりました", self.report(ticket))
        self.assertIn("受領済み", self.report(ticket))

    def test_named_machine_that_is_missing_stops_instead_of_skipping(self):
        job_id, text = self.hand("absent")
        self.assertIn("--at 2", text)
        self.assertIn("見つかりません", self.current(job_id))
        self.assertTrue((self.box / job.ATTENTION_DIR / f"{job_id}.json").exists())

    def test_required_inputs_are_never_guessed(self):
        self.machine("monthly", INPUTS)
        job_id, _ = self.hand("monthly", "今月の集計")
        text = self.current(job_id)
        self.assertIn("[入力]", text)
        self.assertIn("month: 対象の月（必須）", text)
        ticket = self.answer(job_id, "month:\n")
        self.assertIn("必須の入力（対象の月）が依頼文にありません", self.report(ticket))

        self.other_target()
        self.machine("monthly", INPUTS)
        other, _ = self.hand("monthly", "2026-12 の集計")
        ticket = self.answer(other, "month: 2026-12\n")
        self.assertIn("2026-12 の集計をする", self.report(ticket))

    def test_definition_changed_during_the_work_stops(self):
        path = self.machine("linear", LINEAR)
        job_id, _ = self.hand("linear")
        path.write_text(LINEAR.replace("下書きを見直す", "全部やり直す"), encoding="utf-8")
        ticket = self.answer(job_id, "OK\nできた\n")
        self.assertIn("定義が変わりました", self.report(ticket))
        self.assertTrue((self.box / job.ATTENTION_DIR / f"{job_id}.json").exists())

    def test_machines_with_checks_keep_the_one_message_form(self):
        self.machine("checked", LINEAR.replace("    output_validator: \"startswith:OK,FAILED\"\n",
                                               "    output_validator: \"startswith:OK,FAILED\"\n"
                                               "    check:\n      command: python\n      args: [\"-c\", \"print(1)\"]\n"))
        job_id, text = self.hand("checked")
        self.assertFalse((self.box / "steps" / f"{job_id}.json").exists())
        self.assertNotIn("ステートマシン checked の手順", text)


if __name__ == "__main__":
    unittest.main()
