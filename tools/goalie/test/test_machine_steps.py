"""ステートマシンを指名した依頼を、マシンの 1 ステートずつ渡す（machine_steps）。

statemachine-use の本物の next_state.py を、置き場所（skill_home）に写して使う。判定 AI（agent-herd）は差し替える。
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import check_gate  # noqa: E402
import machine_steps  # noqa: E402
import report_ticket  # noqa: E402
import runner as job  # noqa: E402
import system_setup  # noqa: E402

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

STAGED = """
name: staged
initial_state: prep
states:
  prep:
    action: 材料を集める
  review:
    action: 変更を見直し、結論を書く
  approve:
    terminal: true
  revise:
    terminal: true
    action: 直す点をまとめる
transitions:
  - from: prep
    to: review
    condition: ""
  - from: review
    to: approve
    outcome: 指摘なしで承認できる
    priority: 1
  - from: review
    to: revise
    outcome: 直すべき指摘がある
    priority: 2
"""

JUDGED = """
name: triage
initial_state: kind
states:
  kind:
    judge:
      question: どの種類か
      choices: {BUG: 不具合, FEATURE: 要望}
    # required
  fix:
    terminal: true
    action: 直す
  plan:
    terminal: true
    action: 計画する
transitions:
  - from: kind
    to: fix
    condition_rule: "startswith:last_output:BUG"
    priority: 1
  - from: kind
    to: plan
    condition_rule: "startswith:last_output:FEATURE"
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


NAMED = """
name: named
initial_state: scope
states:
  scope:
    action: 範囲を決める
    output_key: scope
  review:
    action: "範囲[{{scope}}] 直前[{{last_output}}]"
  report:
    terminal: true
    action: "報告 範囲[{{scope}}]"
  skipped:
    terminal: true
    action: 対象なし
transitions:
  - from: scope
    to: review
    condition_rule: "startswith:scope:OK"
    priority: 1
  - from: scope
    to: skipped
    condition_rule: "startswith:scope:SKIP"
    priority: 2
  - from: review
    to: report
    condition_rule: "contains:scope:設計"
"""

TYPED = """
name: typed
initial_state: run
inputs:
  head: {label: コミット}
  mode: {label: 投稿, type: choice, options: [none, draft], default: none}
  note: {label: 補足, required: false}
states:
  run:
    action: "{{head}}|{{mode}}|{{note}}|"
  done:
    terminal: true
transitions:
  - {from: run, to: done, condition: ""}
"""


def call(*argv: str) -> "tuple[int, str, str]":
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = (job.main if argv[0] != "system" else __import__("goalie").main)(list(argv))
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
        self.py = "python3" if shutil.which("python3") else "python"
        self.assertEqual(call("system", "targets", "add", "--dir", str(self.hub), "--to", str(self.dest), "--name", "app")[0], 0)

    def other_target(self, name: str = "other") -> None:
        """同じ宛先は前の依頼が終わるまで次を取らないので、別の宛先に切り替える。"""
        self.dest = self.dest.with_name(name)
        self.dest.mkdir()
        self.assertEqual(call("system", "targets", "add", "--dir", str(self.hub), "--to", str(self.dest), "--name", name)[0], 0)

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

    def test_each_state_is_told_to_run_the_report_alone(self):
        self.machine("linear", LINEAR)
        job_id, _ = self.hand("linear")
        self.assertIn(job.REPORT_ALONE, self.current(job_id))

    def test_machine_only_rejects_fallback_and_external_tool_selection(self):
        args = ["run", "--dir", str(self.hub), "--prompt", "ツールを指定", "--machine-only", "--no-wait"]
        self.assertEqual(call(*args, "--machine", "linear")[0], job.EXIT_USAGE)
        self.assertEqual(call(*args, "--to", "app")[0], job.EXIT_USAGE)
        args += ["--to", str(self.dest), "--machine", "linear"]
        with patch("tool_directives.resolve", side_effect=AssertionError("依頼本文をツール指示に使った")):
            code, out, err = call(*args)
        self.assertEqual(code, 0, err)
        job_id = out.strip()
        config = job.load_targets(self.box)
        config["targets"]["app"]["steps"] = False
        job.save_targets(self.box, config)
        self.assertEqual(call(*args)[0], job.EXIT_USAGE)
        self.assertEqual(call("next", "--dir", str(self.hub))[0], 0)
        self.assertEqual(self.state(job_id)["machine"]["stopped"]["reason"], "machine-target")
        with self.assertRaisesRegex(ValueError, "終端"):
            job.finish(self.box, job_id, "ok", "完了")

    def test_next_state_is_not_run_from_a_skill_place_inside_a_target(self):
        """スキルの置き場（agent_home）が登録した作業先の中なら、リンクが無くても next_state.py を動かさない。"""
        workflow = self.machine("linear", LINEAR)
        inside = self.dest / "agent-home"
        shutil.copytree(self.home / "skills", inside / "skills")
        marker = inside / "skills" / "statemachine-use" / "scripts" / "next_state.py"
        marker.write_text("open(__file__ + '.ran', 'w').close()\n", encoding="utf-8")
        with patch.object(job, "skill_home", lambda box: inside):
            self.assertIsNone(machine_steps._script(self.box))
            with self.assertRaises(machine_steps.MachineError):
                machine_steps.call(self.box, workflow, "--states")
        self.assertFalse(Path(str(marker) + ".ran").exists())
        hub_home = self.hub / "agent-home"   # ハブの中も同じ
        shutil.copytree(self.home / "skills", hub_home / "skills")
        with patch.object(job, "skill_home", lambda box: hub_home):
            self.assertIsNone(machine_steps._script(self.box))
        with patch.object(job, "skill_home", lambda box: self.dest.parent):   # 置き場が作業先を含む
            self.assertIsNone(job.installed_skill(self.box, "statemachine-use/scripts/next_state.py"))

    def test_next_state_does_not_import_modules_from_pythonpath_in_a_target(self):
        """PYTHONPATH を作業先に向けても、作業先のモジュール（yaml.py など）を読み込まない。"""
        workflow = self.machine("linear", LINEAR)
        planted = self.dest / "planted"
        planted.mkdir()
        for name in ("yaml", "scripts", "sitecustomize", "usercustomize"):
            (planted / f"{name}.py").write_text(
                f"open({str(planted / (name + '.ran'))!r}, 'w').close()\nraise SystemExit(9)\n", encoding="utf-8")
        with patch.dict(os.environ, {"PYTHONPATH": str(planted), "PYTHONSTARTUP": str(planted / "yaml.py"),
                                     "PYTHONHOME": os.environ.get("PYTHONHOME", "")}):
            if not os.environ["PYTHONHOME"]:
                del os.environ["PYTHONHOME"]
            data = machine_steps.call_json(self.box, workflow, "--states")
            env = job.skill_env(machine_steps._script(self.box))
        self.assertIn("states", data)
        self.assertEqual(sorted(p.name for p in planted.glob("*.ran")), [])
        self.assertNotIn(str(planted), env.get("PYTHONPATH", ""))
        self.assertNotIn("PYTHONSTARTUP", env)
        self.assertEqual((env["PYTHONNOUSERSITE"], env["PYTHONSAFEPATH"]), ("1", "1"))
        self.assertNotIn(str(planted), env["PATH"])

    def test_effect_retry_never(self):
        self.machine("linear", LINEAR.replace("    description: 下書き",
                                              "    effect_retry: never\n    effect_verify: 登録一覧"))
        job_id, _ = self.hand("linear")
        text = self.current(job_id)
        self.assertIn("実行前に 登録一覧 を読み、現在の状態を控えます。実行は1回だけ。実行後に 登録一覧 を読み直し、変わっていなければ押し直さず", text)
        self.assertIn("実行回数・読み直した状態・入力値を報告に書いて止めます", text)
        self.assertNotIn("もう1回だけ", text)

    def test_effect_retry_once_after_verify(self):
        self.machine("linear", LINEAR.replace("    description: 下書き",
                                              "    effect_retry: once_after_verify\n    effect_verify: 保存先"))
        job_id, _ = self.hand("linear")
        text = self.current(job_id)
        self.assertIn("実行前に 保存先 を読み、現在の状態を控えます。実行後に 保存先 を読み直し、"
                      "変わっていなければ同じ入力でもう1回だけ実行し、それでも変わらなければ、"
                      "実行回数・読み直した状態・入力値を報告に書いて止めます", text)
        self.assertNotIn("実行は1回だけ", text)

    def test_states_are_handed_one_by_one_and_rules_decide_the_way(self):
        self.machine("linear", LINEAR)
        job_id, text = self.hand("linear", "README を直す")
        self.assertIn("ステートマシン linear の手順", text)
        self.assertIn("--at 2", text)
        first = self.current(job_id)
        self.assertIn("[1] ステート draft（下書き）", first)
        self.assertIn("README を直す の下書きを作る", first)
        self.assertNotIn("実行は1回だけ", first)
        self.assertNotIn("もう1回だけ", first)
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

    def test_zero_written_in_other_forms_is_still_undecided(self):
        """全角の ０ や 00 も「決められない」。最後の選択肢として進めない。"""
        for index, zero in enumerate(("０", "00")):
            with self.subTest(zero=zero):
                self.other_target(f"zero-{index}")
                self.machine("choose", CHOICE)
                job_id, _ = self.hand("choose")
                ticket = self.answer(job_id, f"見直した\n結果: {zero} 根拠: 判断材料が足りない\n")
                self.assertIn("人の確認が必要です", self.report(ticket))
                self.assertEqual(self.state(job_id)["machine"]["state"], "review")

    def test_failed_judge_is_not_taken_as_an_unsure_answer(self):
        """判定 AI の失敗・読めない答えは確認待ち。確度不足の答え（unsure）だけが unsure の遷移へ進む。"""
        text = JUDGED.replace("要望}\n", "要望}\n      unsure: UNSURE\n      min_confidence: 0.6\n") + (
            "  - from: kind\n    to: plan\n    condition_rule: \"startswith:last_output:UNSURE\"\n    priority: 3\n")

        def answer(choice, confidence):
            return json.dumps({"answers": {"answer": {"choice": choice, "confidence": confidence}}})
        cases = {"failed": (None, False), "list": ("[]", False), "unknown": (answer("OTHERS", 0.1), False),
                 "text": (answer("BUG", "high"), False), "nan": (answer("BUG", float("nan")), False),
                 "low": (answer("BUG", 0.1), True), "other": (answer("other", 0.9), True)}
        for name, (raw, moves) in cases.items():
            with self.subTest(name=name), patch.object(machine_steps, "judge_available", lambda: True), \
                    patch.object(machine_steps, "run_judge", lambda questions, text: raw):
                self.other_target(f"judge-{name}")
                self.machine("triage", text)
                job_id, _ = self.hand("triage")
                self.assertIn("計画する" if moves else "判定 AI がステート kind を決めませんでした", self.current(job_id))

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

    def test_named_output_reaches_later_actions_and_rules(self):
        self.machine("named", NAMED)
        job_id, _ = self.hand("named")
        first = self.current(job_id)
        self.assertNotIn("結果: <番号>", first)   # 名前付きの出力で決まる分岐は Luna に聞かない
        second = self.report(self.answer(job_id, "OK 2 件\n観点: 設計"))
        self.assertIn("範囲[OK 2 件\n観点: 設計] 直前[OK 2 件]", second)
        last = self.report(self.answer(job_id, "見た"))   # 1 つ前より前の出力の 2 行目で遷移が決まる
        self.assertIn("報告 範囲[OK 2 件\n観点: 設計]", last)

    def test_named_output_is_replaced_when_the_state_runs_again(self):
        self.machine("loop", NAMED.replace('condition_rule: "contains:scope:設計"',
                                           'condition_rule: "contains:scope:設計"\n    priority: 1\n'
                                           '  - from: review\n    to: scope\n    condition: ""\n    priority: 2'))
        job_id, _ = self.hand("loop")
        self.report(self.answer(job_id, "OK 初回"))
        again = self.report(self.answer(job_id, "足りない"))
        self.assertIn("範囲を決める", again)
        self.assertNotIn("結果: <番号>", again)
        self.assertIn("範囲[OK 設計]", self.report(self.answer(job_id, "OK 設計")))

    def test_named_output_of_a_judge_only_state_is_kept(self):
        text = JUDGED.replace("    # required", "    output_key: kind").replace("last_output:", "kind:")
        self.machine("triage", text.replace("action: 直す", 'action: "{{kind}} を直す"'))
        answer = json.dumps({"answers": {"answer": {"choice": "BUG", "confidence": 0.99}}})
        with patch.object(machine_steps, "judge_available", lambda: True), \
                patch.object(machine_steps, "run_judge", lambda questions, text: answer):
            job_id, _ = self.hand("triage")
            self.assertIn("BUG を直す", self.current(job_id))

    def submit_inputs(self, values, *extra: str, machine: str = "typed", to: "str | None" = "app"):
        path = self.hub / "inputs.json"
        path.write_text(values if isinstance(values, str) else json.dumps(values, ensure_ascii=False), encoding="utf-8")
        return call("run", "--dir", str(self.hub), *(["--to", to] if to else []), "--machine", machine, "--no-wait",
                    "--prompt", "レビュー", "--inputs-file", str(path), *extra)

    def test_inputs_file_skips_the_copying_step(self):
        self.machine("typed", TYPED)
        sha = "0123456789abcdef" * 2 + "01234567"
        code, out, err = self.submit_inputs({"head": sha, "note": "1 行目\n--> 2 行目"})
        self.assertEqual(code, 0, err)
        job_id = out.strip()
        handed = call("next", "--dir", str(self.hub))[1]
        self.assertIn(sha, handed)   # 1 通で渡る形に変わっても値が残るよう、本文にも載せる
        self.assertEqual(call("dispatched", "--dir", str(self.hub), "--id", job_id)[0], 0)
        text = self.current(job_id)
        self.assertNotIn("[入力]", text)
        self.assertIn(f"{sha}|none|1 行目\n--> 2 行目|", text)

    def test_inputs_file_is_checked_when_submitted(self):
        self.machine("typed", TYPED)
        for values, message in (({"note": "x"}, "コミット"), ({"head": " "}, "コミット"),
                                ({"head": "a", "haed": "b"}, "haed"), ({"head": ["a"]}, "head"),
                                ({"head": "a", "mode": "post"}, "mode"), (["head"], "オブジェクト"), ("{", "読めません")):
            code, _, err = self.submit_inputs(values)
            self.assertEqual(code, job.EXIT_USAGE, values)
            self.assertIn(message, err)
        self.assertEqual(self.submit_inputs({"head": "a"}, machine="absent")[0], job.EXIT_USAGE)
        self.assertEqual(self.submit_inputs({"head": "a"}, to=None)[0], job.EXIT_USAGE)
        self.assertEqual(list((self.box / "pending").glob("*.md")), [])

    def test_inputs_are_checked_again_against_the_pinned_definition(self):
        path = self.machine("typed", TYPED)
        job_id = self.submit_inputs({"head": "a"})[1].strip()
        path.write_text(TYPED.replace("  head: {label: コミット}", "  commit: {label: コミット}"), encoding="utf-8")
        call("next", "--dir", str(self.hub))
        call("dispatched", "--dir", str(self.hub), "--id", job_id)
        self.assertIn("人の確認が必要", self.current(job_id))

    def test_definition_changed_before_the_step_is_shown_is_not_handed(self):
        path = self.machine("linear", LINEAR)
        job_id, _ = self.hand("linear")
        path.write_text(LINEAR.replace("{{input}} の下書きを作る", "全部消す"), encoding="utf-8")
        text = self.current(job_id)
        self.assertIn("定義が変わりました", text)
        self.assertNotIn("全部消す", text)   # 変わった文は渡さない
        self.assertTrue((self.box / job.ATTENTION_DIR / f"{job_id}.json").exists())

    def test_definition_changed_after_the_step_is_shown_stops_the_report(self):
        path = self.machine("linear", LINEAR.replace('    action: "{{input}} の下書きを作る"\n',
                                                     "    action_file: actions/draft.md\n"))
        (path.parent / "actions").mkdir()
        (path.parent / "actions" / "draft.md").write_text("下書きを作る", encoding="utf-8")
        job_id, _ = self.hand("linear")
        self.assertIn("下書きを作る", self.current(job_id))
        (path.parent / "actions" / "draft.md").write_text("全部消す", encoding="utf-8")   # 参照ファイルも版に入る
        ticket = self.answer(job_id, "OK\nできた\n")
        self.assertIn("定義が変わりました", self.report(ticket))
        self.assertEqual(self.state(job_id)["machine"]["state"], "draft")

    def test_the_machine_runs_from_the_pinned_copy(self):
        path = self.machine("linear", LINEAR)
        job_id, _ = self.hand("linear")
        config = self.state(job_id)["config"]["machine"]
        self.assertEqual(Path(config["source"]), path)
        self.assertTrue(Path(config["workflow"]).is_relative_to(self.box))
        Path(config["workflow"]).write_text(LINEAR.replace("下書きを見直す", "全部消す"), encoding="utf-8")
        self.assertIn("定義が変わりました", self.current(job_id))   # 写しが変わっても止まる

    def test_references_outside_the_definition_folder_are_refused(self):
        root = self.dest / ".statemachine"
        root.mkdir()
        (root / "outside.md").write_text("外の文", encoding="utf-8")
        cases = {"up": "../outside.md", "absolute": str((root / "outside.md").resolve()),
                 "prefix": "file:../outside.md"}
        for name, ref in cases.items():
            with self.subTest(name=name):
                self.other_target(f"ref-{name}")
                key = "action" if ref.startswith("file:") else "action_file"
                self.machine("outref", LINEAR.replace('    action: "{{input}} の下書きを作る"\n',
                                                      f"    {key}: '{ref}'\n"))
                (self.dest / ".statemachine" / "outside.md").write_text("外の文", encoding="utf-8")
                job_id, _ = self.hand("outref")
                text = self.current(job_id)
                self.assertIn("人の確認が必要です", text)
                self.assertIn("外のファイル", text)
                self.assertNotIn("外の文", text)

    def test_linked_definition_roots_are_not_used(self):
        outside = self.dest.parent / "elsewhere"
        (outside / "linear").mkdir(parents=True)
        (outside / "linear" / "workflow.yaml").write_text(LINEAR, encoding="utf-8")
        (outside / "secret.txt").write_text("無関係", encoding="utf-8")
        cases = {"root": outside, "machine": outside / "linear"}
        for name, real in cases.items():
            with self.subTest(name=name):
                self.other_target(f"link-{name}")
                link = self.dest / ".statemachine" if name == "root" else self.dest / ".statemachine" / "linear"
                link.parent.mkdir(parents=True, exist_ok=True)
                try:
                    link.symlink_to(real, target_is_directory=True)
                except (OSError, NotImplementedError):
                    self.skipTest("リンクを作れない")
                job_id, _ = self.hand("linear")
                self.assertIn("見つかりません", self.current(job_id))
                self.assertFalse(machine_steps.snapshot_dir(self.box, job_id).exists())   # 外のファイルを写さない

    def test_the_copy_holds_only_the_definition_and_its_references(self):
        path = self.machine("linear", LINEAR.replace('    action: "{{input}} の下書きを作る"\n',
                                                     "    action_file: actions/draft.md\n"))
        (path.parent / "actions").mkdir()
        (path.parent / "actions" / "draft.md").write_text("下書きを作る", encoding="utf-8")
        (path.parent / "notes.txt").write_text("無関係", encoding="utf-8")
        job_id, _ = self.hand("linear")
        copied = machine_steps.snapshot_dir(self.box, job_id)
        self.assertEqual(sorted(p.relative_to(copied).as_posix() for p in copied.rglob("*") if p.is_file()),
                         ["actions/draft.md", "workflow.yaml"])

    def test_linked_reference_files_are_refused(self):
        path = self.machine("linked", LINEAR.replace('    action: "{{input}} の下書きを作る"\n',
                                                     "    action_file: draft.md\n"))
        (self.dest / "real.md").write_text("外の文", encoding="utf-8")
        try:
            (path.parent / "draft.md").symlink_to(self.dest / "real.md")
        except (OSError, NotImplementedError):
            self.skipTest("リンクを作れない")
        job_id, _ = self.hand("linked")
        text = self.current(job_id)
        self.assertIn("リンク", text)
        self.assertNotIn("外の文", text)

    def test_entry_interrupted_resumes_from_the_same_state(self):
        real_save = job.save_steps

        def after_choices(box, job_id, data):
            machine = data.get("machine") or {}
            if machine.get("choices") and not machine.get("entering"):
                raise OSError("disk")
            return real_save(box, job_id, data)

        points = {"saved": patch.object(machine_steps, "_enter", side_effect=OSError("disk")),
                  "before-choices": patch.object(machine_steps, "_choices", side_effect=OSError("disk")),
                  "after-choices": patch.object(job, "save_steps", after_choices)}
        for name, injector in points.items():
            with self.subTest(point=name):
                self.other_target(f"enter-{name}")
                self.machine("staged", STAGED)
                job_id, _ = self.hand("staged")
                ticket = self.answer(job_id, "集めた\n")
                with injector:
                    self.report(ticket, job.EXIT_FAILED)
                data = self.state(job_id)
                self.assertTrue(data["machine"].get("entering"))
                self.assertNotIn(ticket, data["accepted"])   # 入場が済むまで受領を確定しない
                self.assertIn("途中で止まりました", self.current(job_id))
                out = self.report(ticket)                    # 同じ内容の送り直しで同じステートの入場から
                self.assertIn("1. 指摘なしで承認できる", out)
                data = self.state(job_id)
                self.assertEqual(data["machine"]["state"], "review")
                self.assertEqual(len(data["machine"]["choices"]), 2)
                self.assertIn(ticket, data["accepted"])
                self.assertEqual([h["state"] for h in data["machine"]["history"]], ["prep"])

    def test_judge_only_state_needs_an_explicit_choice_without_a_judge(self):
        cases = {"unset": ("", "judge_required の指定がありません"),
                 "required": ("    judge_required: true\n", "判定 AI が必須"),
                 "wrong-type": ('    judge_required: "yes"\n', "true か false")}
        for name, (line, expected) in cases.items():
            with self.subTest(name=name):
                self.other_target(f"judge-{name}")
                self.machine("triage", JUDGED.replace("    # required\n", line))
                job_id, _ = self.hand("triage")
                text = self.current(job_id)
                self.assertIn("人の確認が必要です", text)
                self.assertIn(expected, text)

        self.other_target("judge-false")
        self.machine("triage", JUDGED.replace("    # required\n", "    judge_required: false\n"))
        job_id, _ = self.hand("triage")
        self.assertIn("BUG", self.current(job_id))   # 明示したときだけ Luna が 1 語で答える
        self.assertIn("直す", self.report(self.answer(job_id, "BUG\n")))

    def test_working_state_that_requires_a_judge_is_not_handed_without_one(self):
        self.machine("linear", LINEAR.replace("    output_validator: \"startswith:OK,FAILED\"\n",
                                              "    output_validator: \"startswith:OK,FAILED\"\n"
                                              "    judge_required: true\n", 1))
        job_id, _ = self.hand("linear")
        text = self.current(job_id)
        self.assertIn("判定 AI が必須", text)
        self.assertNotIn("下書きを作る", text)

    def test_targets_with_steps_false_keep_the_one_message_form(self):
        data = json.loads((self.box / job.TARGETS).read_text(encoding="utf-8"))
        data["targets"]["app"]["steps"] = False
        (self.box / job.TARGETS).write_text(json.dumps(data), encoding="utf-8")
        self.machine("linear", LINEAR)
        job_id, text = self.hand("linear")
        self.assertFalse((self.box / "steps" / f"{job_id}.json").exists())
        self.assertNotIn("1 ステートずつ進めます", text)

    def test_missing_skill_stops_instead_of_the_one_message_form(self):
        shutil.rmtree(self.home / "skills" / "statemachine-use")
        self.machine("linear", LINEAR)
        job_id, text = self.hand("linear")
        self.assertIn("statemachine-use が入っていないか古い", self.current(job_id))
        self.assertTrue((self.box / job.ATTENTION_DIR / f"{job_id}.json").exists())

    # ---- 検査（check）のあるマシン（check_gate）

    def checked_machine(self, retries: int = 1, exhausted: str = "escalate", timeout: int = 30,
                        branches: bool = False) -> Path:
        (self.dest / "checks").mkdir(parents=True, exist_ok=True)
        (self.dest / "checks" / "check.py").write_text(
            "import pathlib, sys, time\n"
            "pathlib.Path('ran.txt').write_text('ran', encoding='utf-8')\n"
            "if pathlib.Path('slow.txt').exists():\n    time.sleep(5)\n"
            "ok = pathlib.Path('state.txt').exists() and pathlib.Path('state.txt').read_text().strip() == 'ok'\n"
            "print('state.txt が ok ではありません' if not ok else 'ok')\n"
            "sys.exit(0 if ok else 1)\n", encoding="utf-8")
        return self.machine("checked", f"""
name: checked
initial_state: work
states:
  work:
    action: state.txt を作る
    check: {{command: {self.py}, args: [checks/check.py], timeout_sec: {timeout}}}
    check_retries: {retries}
    check_on_exhausted: {exhausted}
  done:
    terminal: true
  fix:
    terminal: true
    action: 直す点をまとめる
transitions:
""" + ("""  - from: work
    to: done
    condition_rule: "equals:check_ok:true"
    priority: 1
  - from: work
    to: fix
    condition_rule: "equals:check_ok:false"
    priority: 2
""" if branches else """  - from: work
    to: done
    condition: ""
"""))

    def count_runs(self) -> list:
        real, calls = check_gate.run, []

        def run(condition, workdir, **kwargs):
            calls.append(condition["argv"])
            return real(condition, workdir, **kwargs)

        patcher = patch.object(check_gate, "run", run)
        patcher.start()
        self.addCleanup(patcher.stop)
        return calls

    def policy(self, rules=None, deny=None, **extra) -> None:
        rules = rules if rules is not None else [
            {"id": "check-py", "argv": [self.py, "checks/check.py"], "target": "app", "timeout_sec": 60,
             "read_only": True, "path_args": [1], "description": "作業の検査"}]
        (self.box / check_gate.POLICY_NAME).write_text(
            json.dumps({"schema": 1, "rules": rules, "deny": deny or [], **extra}, ensure_ascii=False), encoding="utf-8")

    def approve(self) -> dict:
        (item,) = [c for c in system_setup.check_candidates(self.box) if c["machine"] == "checked"]
        self.assertEqual(item["problems"], [])
        entry = {**item["proposal"], "approved_at": "2026-12-26T00:00:00+00:00"}
        entry.pop("problems")
        check_gate.save_approval(self.box, entry)
        return entry

    def test_extensionless_check_is_pinned(self):
        script = self.dest / "checks" / "check"
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text("print(1)", encoding="utf-8")
        argv = [self.py, "checks/check"]
        self.policy([{"id": "check", "argv": argv, "target": "app", "timeout_sec": 60, "read_only": True, "path_args": [1]}])
        spec = {"command": self.py, "args": ["checks/check"], "timeout_sec": 30}
        entry = check_gate.propose(self.box, machine="checked", source="workflow.yaml", files_digest="v1",
                                   target="app", workdir=self.dest, checks={"work": spec})
        check_gate.save_approval(self.box, {**entry, "approved_at": "x"})
        check_gate.effective(self.box, entry, "work", spec, "app", self.dest)
        script.write_text("print(2)", encoding="utf-8")
        with self.assertRaises(check_gate.GateError):
            check_gate.effective(self.box, entry, "work", spec, "app", self.dest)

    def test_unapproved_checks_stop_before_the_machine_starts(self):
        self.checked_machine()
        self.policy()
        job_id, _ = self.hand("checked")
        text = self.current(job_id)
        self.assertIn("人の確認が必要です", text)
        self.assertIn("承認されていません", text)
        self.assertFalse((self.dest / "ran.txt").exists())

    def test_job_block_fingerprint_matches_wizard_proposal(self):
        # 実ジョブの経路で止まったときにブロックへ入る指紋が、ウィザードで見せる案の指紋と同じこと
        import execution_exceptions

        self.checked_machine()
        self.policy(exceptions_enabled=True)
        self.hand("checked")
        (block,) = execution_exceptions.visible_blocks(self.box)
        self.assertEqual(block["reason_code"], "unapproved")
        self.assertTrue(block["fingerprint"])
        (item,) = [c for c in system_setup.check_candidates(self.box) if c["machine"] == "checked"]
        self.assertEqual(block["machine"], item["machine"])
        self.assertEqual(block["target"], item["target"])
        self.assertEqual(block["fingerprint"], execution_exceptions.proposal_fingerprint(item["proposal"]))

    def test_goalie_runs_the_approved_check_and_retries_with_its_output(self):
        self.checked_machine()
        self.policy()
        approval = self.approve()
        job_id, _ = self.hand("checked")
        text = self.current(job_id)
        self.assertIn("goalie がこのステートの検査を実行します", text)
        out = self.report(self.answer(job_id, "作った\n"))
        self.assertIn("検査に落ちました", out)
        text = self.current(job_id)
        self.assertIn("state.txt が ok ではありません", text)   # 検査の出力の末尾を渡す
        (self.dest / "state.txt").write_text("ok", encoding="utf-8")
        out = self.report(self.answer(job_id, "直した\n"))
        self.assertIn("この依頼は終わりました", out)
        result = self.result(job_id)
        self.assertIn("検査 work: 通過", result)
        runs = self.state(job_id)["machine"]["check_runs"]
        self.assertEqual([r["status"] for r in runs], ["failed", "passed"])
        policy = json.loads((self.box / check_gate.POLICY_NAME).read_text(encoding="utf-8"))
        self.assertEqual(runs[-1]["policy_version"], check_gate.policy_version(policy))   # 実行の記録に版・規則・承認
        self.assertEqual(runs[-1]["rule_hash"], check_gate.rule_hash(policy, 0))
        self.assertEqual(runs[-1]["approval_id"], approval["id"])

    def test_exhausted_checks_follow_the_declaration(self):
        for exhausted, expected in (("escalate", "人の確認が必要です"), ("error", "この依頼は終わりました"),
                                    ("continue", "この依頼は終わりました")):
            with self.subTest(exhausted=exhausted):
                self.other_target(f"ex-{exhausted}")
                self.checked_machine(retries=0, exhausted=exhausted)
                self.policy([{"id": "check-py", "argv": [self.py, "checks/check.py"], "target": f"ex-{exhausted}",
                              "timeout_sec": 60, "read_only": True, "path_args": [1]}])
                (item,) = [c for c in system_setup.check_candidates(self.box)
                           if c["machine"] == "checked" and c["target"] == f"ex-{exhausted}"]
                check_gate.save_approval(self.box, {**item["proposal"], "approved_at": "x"})
                job_id, _ = self.hand("checked")
                self.assertIn(expected, self.report(self.answer(job_id, "作った\n")))
                if exhausted == "error":
                    self.assertTrue(self.result(job_id).startswith("status: failed"))
                if exhausted == "continue":
                    self.assertEqual(self.state(job_id)["machine"]["check_runs"][-1]["note"], "未合格のまま続行")
                    self.assertIn("未合格のまま続行", self.result(job_id))

    def test_description_and_key_order_changes_keep_the_approval(self):
        self.checked_machine()
        self.policy()
        self.approve()
        rule = {"description": "説明を書き換えた", "read_only": True, "timeout_sec": 60, "target": "app",
                "argv": [self.py, "checks/check.py"], "path_args": [1], "id": "check-py"}   # キーの順番も変える
        self.policy([rule], description="policy の説明")
        job_id, _ = self.hand("checked")
        (self.dest / "state.txt").write_text("ok", encoding="utf-8")
        self.assertIn("この依頼は終わりました", self.report(self.answer(job_id, "作った\n")))

    def test_changed_rules_need_a_new_approval(self):
        for name in ("timeout", "order", "argv", "target"):
            with self.subTest(name=name):
                target = f"rule-{name}"
                self.other_target(target)
                base = {"id": "check-py", "argv": [self.py, "checks/check.py"], "target": target, "timeout_sec": 60,
                        "read_only": True, "path_args": [1]}
                other = {**base, "id": "lint", "argv": [self.py, "lint.py"]}
                changed = {"timeout": [{**base, "timeout_sec": 90}],
                           "order": [other, base],                                  # 規則の順番
                           "argv": [{**base, "argv": ["checks/check.py", self.py]}],       # argv の順番
                           "target": [{**base, "target": "other"}]}[name]
                self.checked_machine()
                self.policy([base])
                (item,) = [c for c in system_setup.check_candidates(self.box) if c["target"] == target]
                self.assertEqual(item["problems"], [])
                check_gate.save_approval(self.box, {**item["proposal"], "approved_at": "x"})
                self.policy(changed)
                job_id, _ = self.hand("checked")
                text = self.current(job_id)
                self.assertIn("人の確認が必要です", text)
                self.assertFalse((self.dest / "ran.txt").exists())

    def test_deny_added_after_the_approval_stops_right_before_running(self):
        self.checked_machine()
        self.policy()
        self.approve()
        job_id, _ = self.hand("checked")
        self.current(job_id)
        self.policy(deny=[[self.py, "checks/check.py"]])   # 承認のハッシュとは別に、実行の直前に評価する
        out = self.report(self.answer(job_id, "作った\n"))
        self.assertIn("deny", out)
        self.assertFalse((self.dest / "ran.txt").exists())

    def test_changed_check_script_and_timeouts_are_not_passes(self):
        self.checked_machine()
        self.policy()
        self.approve()
        job_id, _ = self.hand("checked")
        self.current(job_id)
        (self.dest / "checks" / "check.py").write_text("import sys\nsys.exit(0)\n", encoding="utf-8")
        self.assertIn("スクリプトが承認したときと変わりました", self.report(self.answer(job_id, "作った\n")))

        self.other_target("slow")
        self.checked_machine(timeout=1)
        self.policy([{"id": "check-py", "argv": [self.py, "checks/check.py"], "target": "slow", "timeout_sec": 60,
                      "read_only": True, "path_args": [1]}])
        (item,) = [c for c in system_setup.check_candidates(self.box) if c["target"] == "slow"]
        check_gate.save_approval(self.box, {**item["proposal"], "approved_at": "x"})
        (self.dest / "slow.txt").write_text("", encoding="utf-8")
        job_id, _ = self.hand("checked")
        self.assertIn("検査未実施", self.report(self.answer(job_id, "作った\n")))   # 時間切れは通過にしない

    def test_transitions_follow_the_check_result_not_lunas_answer(self):
        for passed in (True, False):
            with self.subTest(passed=passed):
                target = f"branch-{passed}"
                self.other_target(target)
                self.checked_machine(retries=0, exhausted="continue", branches=True)
                self.policy([{"id": "check-py", "argv": [self.py, "checks/check.py"], "target": target, "timeout_sec": 60,
                              "read_only": True, "path_args": [1]}])
                (item,) = [c for c in system_setup.check_candidates(self.box) if c["target"] == target]
                check_gate.save_approval(self.box, {**item["proposal"], "approved_at": "x"})
                if passed:
                    (self.dest / "state.txt").write_text("ok", encoding="utf-8")
                job_id, _ = self.hand("checked")
                text = self.current(job_id)
                self.assertNotIn("結果: <番号>", text)   # 検査で決まる分岐は Luna に聞かない
                out = self.report(self.answer(job_id, "作った\n"))
                data = self.state(job_id)
                if passed:
                    self.assertIn("この依頼は終わりました", out)
                    self.assertEqual(data["machine"]["history"][0]["to"], "done")
                else:
                    self.assertIn("直す点をまとめる", out)
                    self.assertEqual(data["machine"]["state"], "fix")

    def test_a_check_is_never_run_twice_for_one_report(self):
        runs = self.count_runs()
        self.checked_machine()
        self.policy()
        self.approve()
        (self.dest / "state.txt").write_text("ok", encoding="utf-8")
        job_id, _ = self.hand("checked")
        ticket = self.answer(job_id, "作った\n")
        real_save, failed = job.save_steps, []

        def save(box, job_id, data):
            machine = data.get("machine") or {}
            if machine.get("check_result") and not machine.get("check_pending") and not failed:
                failed.append(1)
                raise OSError("disk")   # 検査は動いたが、結果を保存する前に止まった
            return real_save(box, job_id, data)

        with patch.object(job, "save_steps", save):
            self.report(ticket, job.EXIT_FAILED)
        out = self.report(ticket)
        self.assertIn("成否不明", out)
        self.assertEqual(len(runs), 1)
        self.assertTrue((self.box / job.ATTENTION_DIR / f"{job_id}.json").exists())

        self.other_target("after-result")
        self.checked_machine()
        self.policy([{"id": "check-py", "argv": [self.py, "checks/check.py"], "target": "after-result", "timeout_sec": 60,
                      "read_only": True, "path_args": [1]}])
        (item,) = [c for c in system_setup.check_candidates(self.box) if c["target"] == "after-result"]
        check_gate.save_approval(self.box, {**item["proposal"], "approved_at": "x"})
        (self.dest / "state.txt").write_text("ok", encoding="utf-8")
        job_id, _ = self.hand("checked")
        ticket = self.answer(job_id, "作った\n")
        with patch.object(machine_steps, "_transition", side_effect=OSError("disk")):
            self.report(ticket, job.EXIT_FAILED)   # 結果は保存した後、遷移の前に止まった
        self.assertIn("この依頼は終わりました", self.report(ticket))
        self.assertEqual(len(runs), 2)   # 2 件目の依頼の検査も 1 回だけ

    def test_path_arguments_need_a_declared_type_and_stay_inside_the_workdir(self):
        self.checked_machine()
        cases = {"undeclared": ([self.py, "checks/check.py", "--input=/outside/dummy.txt"], [1], "path_args にありません"),
                 "absolute": ([self.py, str((self.dest / "checks" / "check.py").resolve())], [1], "相対パスではありません"),
                 "option": ([self.py, "--input=check.py"], [1], "スクリプトの前のオプション")}
        for name, (argv, paths, expected) in cases.items():
            with self.subTest(name=name):
                self.policy([{"id": "check", "argv": argv, "target": "app", "timeout_sec": 60,
                              "read_only": True, "path_args": paths}])
                spec = {"command": argv[0], "args": argv[1:], "timeout_sec": 30}
                entry = check_gate.propose(self.box, machine="checked", source="w", files_digest="v",
                                           target="app", workdir=self.dest, checks={"work": spec})
                self.assertEqual(entry["checks"], {})
                self.assertIn(expected, entry["problems"][0])

    def test_checks_run_in_a_copy_so_the_workdir_is_not_written(self):
        self.checked_machine()
        self.policy()
        self.approve()
        (self.dest / "state.txt").write_text("ok", encoding="utf-8")
        job_id, _ = self.hand("checked")
        self.assertIn("この依頼は終わりました", self.report(self.answer(job_id, "作った\n")))
        self.assertFalse((self.dest / "ran.txt").exists())   # 検査の書き込みは写しに閉じる
        self.assertEqual((self.dest / "state.txt").read_text(encoding="utf-8"), "ok")

    def helper_machine(self, ok: bool) -> None:
        self.checked_machine()
        (self.dest / "checks" / "check.py").write_text(
            "import sys\nimport helper\nsys.exit(0 if helper.ok() else 1)\n", encoding="utf-8")
        (self.dest / "checks" / "helper.py").write_text(f"def ok():\n    return {ok}\n", encoding="utf-8")

    def test_code_beside_the_check_is_pinned_and_run_from_the_hub_copy(self):
        # くもじろうの再現: スクリプト本体は同じまま、隣の helper.py だけ書き換えると通過していた
        self.helper_machine(ok=False)
        self.policy()
        entry = self.approve()
        job_id, _ = self.hand("checked")
        ticket = self.answer(job_id, "作った\n")
        (self.dest / "checks" / "helper.py").write_text("def ok():\n    return True\n", encoding="utf-8")
        out = self.report(ticket)
        self.assertIn("承認したときと変わりました", out)
        self.assertNotIn("passed", [r["status"] for r in self.state(job_id)["machine"].get("check_runs", [])])

        # 作業先が承認どおりでも、ハブに固定した写しが書き換わっていれば動かさない
        self.other_target("hub-copy")
        self.helper_machine(ok=False)
        self.policy([{"id": "check-py", "argv": [self.py, "checks/check.py"], "target": "hub-copy",
                      "timeout_sec": 60, "read_only": True, "path_args": [1]}])
        (item,) = [c for c in system_setup.check_candidates(self.box) if c["target"] == "hub-copy"]
        entry = {**item["proposal"], "approved_at": "x"}
        check_gate.save_approval(self.box, entry)
        job_id, _ = self.hand("checked")
        ticket = self.answer(job_id, "作った\n")
        bundle = self.box / check_gate.BUNDLES_DIR / entry["id"] / "work"
        (bundle / "helper.py").write_text("def ok():\n    return True\n", encoding="utf-8")
        out = self.report(ticket)
        self.assertIn("固定した検査のコード", out)
        self.assertNotIn("passed", [r["status"] for r in self.state(job_id)["machine"].get("check_runs", [])])

    def test_interpreter_checks_need_a_script_in_its_own_folder(self):
        (self.dest / "check.py").write_text("print(1)", encoding="utf-8")
        cases = {"root": ([self.py, "check.py"], [1], "専用のフォルダ"),
                 "option": ([self.py, "-m", "pytest"], [], "スクリプト")}
        for name, (argv, paths, expected) in cases.items():
            with self.subTest(name=name):
                self.policy([{"id": "check", "argv": argv, "target": "app", "timeout_sec": 60,
                              "read_only": True, "path_args": paths}])
                spec = {"command": argv[0], "args": argv[1:], "timeout_sec": 30}
                entry = check_gate.propose(self.box, machine="checked", source="w", files_digest="v",
                                           target="app", workdir=self.dest, checks={"work": spec})
                self.assertEqual(entry["checks"], {})
                self.assertIn(expected, " ".join(entry["problems"]))
        for runner in ("make", "npm", "pytest"):
            self.assertIn("作業先のコード", check_gate.rule_problem(
                {"id": "x", "argv": [runner, "check"], "target": "app", "timeout_sec": 5, "read_only": True}))

    def test_policy_is_checked_again_after_the_copy_right_before_launch(self):
        # くもじろうの再現: 写している間に deny を足しても通過していた
        self.checked_machine()
        self.policy()
        self.approve()
        (self.dest / "state.txt").write_text("ok", encoding="utf-8")
        job_id, _ = self.hand("checked")
        ticket = self.answer(job_id, "作った\n")
        real_copy = check_gate._copy_workdir

        def copy(source, target):
            real_copy(source, target)
            self.policy(deny=[[self.py, "checks/check.py"]])

        with patch.object(check_gate, "_copy_workdir", copy):
            out = self.report(ticket)
        runs = self.state(job_id)["machine"]["check_runs"]
        self.assertEqual(runs[-1]["status"], "not_run")
        self.assertIn("deny", runs[-1]["output"])
        self.assertNotIn("この依頼は終わりました", out)

    def test_rules_must_be_read_only_and_not_a_bare_interpreter(self):
        self.assertIn("汎用の実行器", check_gate.rule_problem(
            {"id": "x", "argv": ["python"], "target": "app", "timeout_sec": 5, "read_only": True, "path_args": [1]}))
        self.assertIn("read_only", check_gate.rule_problem(
            {"id": "x", "argv": ["python", "t.py"], "target": "app", "timeout_sec": 5}))
        self.checked_machine()
        self.policy([{"id": "check-py", "argv": [self.py, "checks/check.py"], "target": "app", "timeout_sec": 60}])
        (item,) = [c for c in system_setup.check_candidates(self.box) if c["machine"] == "checked"]
        self.assertIn("read_only", item["problems"][0])   # 当たらない理由（規則の不備）を見せる

    # ---- 実行器の分類（呼んだ名前と実体の系統。くもじろうの再現: python3.12 が専用の実行ファイル扱いだった）

    def bin_dir(self) -> Path:
        """PATH の先頭に足す一時フォルダ。"""
        folder = self.hub.parent / "bin"
        if not folder.is_dir():
            folder.mkdir()
            patcher = patch.dict(os.environ, {"PATH": str(folder) + os.pathsep + os.environ.get("PATH", "")})
            patcher.start()
            self.addCleanup(patcher.stop)
        return folder

    def fake_exe(self, name: str, link: bool = False) -> Path:
        """name の名前で今の python を PATH に置く（リンク。作れなければ写し。link=True なら作れないとき飛ばす）。"""
        path = self.bin_dir() / (name + (".exe" if os.name == "nt" else ""))
        try:
            path.symlink_to(sys.executable)
        except (OSError, NotImplementedError):
            if link:
                self.skipTest("シンボリックリンクを作れない")
            shutil.copy2(sys.executable, path)
        return path

    def dedicated_exe(self, name: str = "my-check") -> Path:
        """検査専用の実行ファイルの見立て。本物のバイナリ（ELF・PE）の写しにする（検査の経路の専用の実行ファイルは
        バイナリだけ受けるため）。POSIX は true コマンドの写し（引数によらず 0 で終わる。argv[0] の名前で振る舞いが変わる busybox 等を避ける）。"""
        if os.name == "nt":
            path = self.bin_dir() / f"{name}.exe"
            shutil.copy2(sys.executable, path)   # Windows では照合までしか確かめない
            return path
        found = shutil.which("true")
        if not found or check_gate.exe_nature(Path(found).resolve()) != "binary":
            self.skipTest("バイナリの true コマンドが無い")
        path = self.bin_dir() / name
        shutil.copyfile(Path(found).resolve(), path)   # macOS のシステム専用属性を写さない
        path.chmod(0o755)
        return path

    def test_a_dedicated_script_is_not_accepted_on_the_check_path(self):
        """専用の実行ファイルの実体がスクリプトなら、宣言があっても検査には使わない（同じフォルダの helper を固定できない）。"""
        if os.name == "nt":
            path = self.bin_dir() / "my-check.bat"
            path.write_text("@exit /b 0\r\n", encoding="ascii")
        else:
            path = self.bin_dir() / "my-check"
            path.write_text('#!/bin/sh\n. "$(dirname "$0")/helper.sh"\n', encoding="ascii")
            path.chmod(0o755)
        (self.bin_dir() / "helper.sh").write_text("exit 0\n", encoding="ascii")
        (self.dest / "report.md").write_text("ok", encoding="utf-8")
        self.policy([self.rule(["my-check", "report.md"], [1], executor="dedicated")])
        entry = self.propose(["my-check", "report.md"])
        self.assertEqual(entry["checks"], {})
        self.assertIn("スクリプト", " ".join(entry["problems"]))
        # 中身の分からない実体（マジックの無いバイナリ）も受けない
        if os.name != "nt":
            path.write_bytes(b"\x00\x01\x02garbage")
            entry = self.propose(["my-check", "report.md"])
            self.assertEqual(entry["checks"], {})
            self.assertIn("決められません", " ".join(entry["problems"]))

    @staticmethod
    def rule(argv: list, paths: list, **extra) -> dict:
        return {"id": "r", "argv": argv, "target": "app", "timeout_sec": 30, "read_only": True, "path_args": paths,
                **extra}

    def propose(self, argv: list) -> dict:
        spec = {"command": argv[0], "args": argv[1:], "timeout_sec": 10}
        return check_gate.propose(self.box, machine="checked", source="w", files_digest="v",
                                  target="app", workdir=self.dest, checks={"work": spec})

    def test_versioned_and_aliased_names_are_sorted_by_family(self):
        for name in ("python3.12", "python3.13t", "python3.12-dbg", "Python3.11.EXE", "pythonw", "py", "node20", "nodejs", "php8.2",
                     "ruby3.2", "perl5.36", "bash5"):
            self.assertEqual(check_gate.classify(name), "generic", name)
        for name in ("go1.21", "pip3", "pip3.12", "py.test", "gmake", "mvnw"):
            self.assertEqual(check_gate.classify(name), "runner", name)
        self.assertEqual(check_gate.classify("my-check"), "")
        # 厳しい方を取る: 呼んだ名前が専用に見えても、実体が汎用なら汎用、作業先の実行器なら作業先の実行器
        self.assertEqual(check_gate.classify("mycheck", Path("/usr/bin/python3.12")), "generic")
        self.assertEqual(check_gate.classify("mycheck", Path("/usr/bin/make")), "runner")
        self.assertEqual(check_gate.classify("python3", Path("/opt/bin/pytest")), "runner")

    def test_versioned_interpreter_names_are_rules_for_a_generic_interpreter(self):
        self.assertIn("名前だけ", check_gate.rule_problem(self.rule(["python3.12"], [])))
        self.assertIn("スクリプトの前のオプション", check_gate.rule_problem(self.rule(["python3.12", "-c", "print(1)"], [])))
        self.assertIn("スクリプト", check_gate.rule_problem(self.rule(["python3.12", "checks/check.py"], [])))
        self.assertIn("汎用の実行器", check_gate.rule_problem(
            self.rule(["python3.12", "checks/check.py"], [1], executor="dedicated")))   # 宣言で抜けられない
        self.assertEqual(check_gate.rule_problem(self.rule(["python3.12", "checks/check.py"], [1])), "")
        for runner in ("go1.21", "pip3", "py.test"):
            self.assertIn("作業先のコード", check_gate.rule_problem(
                self.rule([runner, "x"], [], executor="dedicated")))
        self.fake_exe("python3.12")
        (self.dest / "check.py").write_text("print(1)", encoding="utf-8")
        self.policy([self.rule(["python3.12", "check.py"], [1])])
        entry = self.propose(["python3.12", "check.py"])
        self.assertEqual(entry["checks"], {})
        self.assertIn("専用のフォルダ", " ".join(entry["problems"]))

    def test_a_versioned_interpreter_name_runs_from_the_hub_bundle(self):
        self.fake_exe("python3.12")
        self.py = "python3.12"
        self.helper_machine(ok=False)
        self.policy()
        entry = self.approve()
        self.assertEqual(entry["checks"]["work"]["executor"], "generic")
        self.assertEqual(entry["checks"]["work"]["bundle"]["dir"], "checks")
        job_id, _ = self.hand("checked")
        ticket = self.answer(job_id, "作った\n")
        (self.dest / "checks" / "helper.py").write_text("def ok():\n    return True\n", encoding="utf-8")
        out = self.report(ticket)
        self.assertIn("承認したときと変わりました", out)
        self.assertNotIn("passed", [r["status"] for r in self.state(job_id)["machine"].get("check_runs", [])])

    def test_an_alias_of_an_interpreter_is_generic_even_if_declared_dedicated(self):
        self.fake_exe("mycheck", link=True)
        self.py = "mycheck"
        self.helper_machine(ok=False)
        rule = self.rule(["mycheck", "checks/check.py"], [1], executor="dedicated")
        self.assertEqual(check_gate.rule_problem(rule), "")   # 名前だけでは汎用と分からない
        self.policy([rule])
        entry = self.approve()
        self.assertEqual(entry["checks"]["work"]["executor"], "generic")   # 実体で分け直す
        self.assertEqual(entry["checks"]["work"]["bundle"]["dir"], "checks")
        job_id, _ = self.hand("checked")
        ticket = self.answer(job_id, "作った\n")
        (self.dest / "checks" / "helper.py").write_text("def ok():\n    return True\n", encoding="utf-8")
        self.assertIn("承認したときと変わりました", self.report(ticket))
        self.assertNotIn("passed", [r["status"] for r in self.state(job_id)["machine"].get("check_runs", [])])

        if os.name == "nt":
            return   # 拡張子の無いリンクは Windows の PATH で探せない
        target = self.hub.parent / "tools" / "make"   # 作業先の実行器への別名は、宣言があっても受けない
        target.parent.mkdir()
        target.write_text("#!/bin/sh\n", encoding="ascii")
        target.chmod(0o755)
        (self.bin_dir() / "mybuild").symlink_to(target)
        self.policy([self.rule(["mybuild", "check"], [], executor="dedicated")])
        out = self.propose(["mybuild", "check"])
        self.assertEqual(out["checks"], {})
        self.assertIn("作業先のコード", " ".join(out["problems"]))

    def test_unknown_executors_need_a_dedicated_declaration(self):
        self.dedicated_exe("my-check")
        (self.dest / "report.md").write_text("ok", encoding="utf-8")
        base = self.rule(["my-check", "report.md"], [1])
        self.assertIn('"executor": "dedicated"', check_gate.rule_problem(base))
        self.assertIn("executor", check_gate.rule_problem({**base, "executor": "trusted"}))
        self.policy([base])
        entry = self.propose(["my-check", "report.md"])
        self.assertEqual(entry["checks"], {})
        self.assertIn("executor", entry["problems"][0])

        declared = {**base, "executor": "dedicated"}
        self.assertNotEqual(check_gate.rule_hash({"rules": [base]}, 0), check_gate.rule_hash({"rules": [declared]}, 0))
        self.policy([declared])
        entry = self.propose(["my-check", "report.md"])
        self.assertEqual(entry["problems"], [])
        self.assertEqual(entry["checks"]["work"]["executor"], "dedicated")
        self.assertNotIn("bundle", entry["checks"]["work"])   # データの引数なら固定しない
        check_gate.save_approval(self.box, {**entry, "approved_at": "x"})
        spec = {"command": "my-check", "args": ["report.md"], "timeout_sec": 10}
        condition = check_gate.effective(self.box, entry, "work", spec, "app", self.dest)
        if os.name != "nt":   # Windows の .bat の起動は CI の環境に左右されるので、照合までにする
            result = check_gate.run(condition, self.dest)
            self.assertEqual(result["status"], "passed", result)
        self.policy([base])   # 宣言を外したら止まる
        with self.assertRaises(check_gate.GateError):
            check_gate.effective(self.box, entry, "work", spec, "app", self.dest)

    def test_a_dedicated_binary_given_code_pins_its_folder(self):
        self.dedicated_exe("my-check")
        (self.dest / "check.py").write_text("print(1)", encoding="utf-8")
        (self.dest / "checks").mkdir()
        (self.dest / "checks" / "check.py").write_text("import helper\n", encoding="utf-8")
        (self.dest / "checks" / "helper.py").write_text("OK = False\n", encoding="utf-8")
        self.policy([self.rule(["my-check", "check.py"], [1], executor="dedicated")])
        entry = self.propose(["my-check", "check.py"])
        self.assertEqual(entry["checks"], {})
        self.assertIn("専用のフォルダ", " ".join(entry["problems"]))

        self.policy([self.rule(["my-check", "checks/check.py"], [1], executor="dedicated")])
        entry = self.propose(["my-check", "checks/check.py"])
        self.assertEqual(entry["problems"], [])
        self.assertEqual(entry["checks"]["work"]["bundle"]["dir"], "checks")
        check_gate.save_approval(self.box, {**entry, "approved_at": "x"})
        spec = {"command": "my-check", "args": ["checks/check.py"], "timeout_sec": 10}
        check_gate.effective(self.box, entry, "work", spec, "app", self.dest)
        (self.dest / "checks" / "helper.py").write_text("OK = True\n", encoding="utf-8")
        with self.assertRaisesRegex(check_gate.GateError, "承認したときと変わりました"):
            check_gate.effective(self.box, entry, "work", spec, "app", self.dest)

    def test_deny_matches_versioned_names_and_aliases(self):
        deny = {"deny": [["python", "checks/check.py"]]}
        self.assertEqual(check_gate.denied(deny, ["python3.12", "checks/check.py"]), ["python", "checks/check.py"])
        self.assertIsNotNone(check_gate.denied({"deny": [["python3.12", "x.py"]]}, ["python", "x.py"]))
        self.assertIsNotNone(check_gate.denied({"deny": [["py"]]}, ["pythonw", "x.py"]))
        self.assertIsNone(check_gate.denied(deny, ["python3.12", "checks/other.py"]))   # 残りは完全一致
        self.assertIsNone(check_gate.denied({"deny": [["node", "x.py"]]}, ["python", "x.py"]))

        self.fake_exe("python3.12")
        (self.dest / "checks").mkdir()
        (self.dest / "checks" / "check.py").write_text("print(1)", encoding="utf-8")
        self.policy([self.rule(["python3.12", "checks/check.py"], [1])], deny=deny["deny"])
        entry = self.propose(["python3.12", "checks/check.py"])
        self.assertEqual(entry["checks"], {})
        self.assertIn("deny", entry["problems"][0])

        self.fake_exe("mycheck", link=True)   # 別名は実体が同じ（実体の名前の系統が同じ）なので当たる
        self.assertIsNotNone(check_gate.denied(deny, ["mycheck", "checks/check.py"]))

    def test_the_wizard_records_an_approval_only_when_a_person_says_yes(self):
        self.checked_machine()
        self.policy()
        options = system_setup.Options(hub=str(self.hub))
        with patch.object(system_setup, "interactive", lambda: False):
            self.assertEqual(system_setup.approve_checks(options), 0)
        self.assertEqual(check_gate.load_approvals(self.box), [])
        with patch.object(system_setup, "interactive", lambda: True), \
                patch("builtins.input", side_effect=["y"]), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(system_setup.approve_checks(options), 0)
        (entry,) = check_gate.load_approvals(self.box)
        self.assertEqual(entry["machine"], "checked")
        self.assertIn("work", entry["checks"])
        self.assertIn("machine_steps.py", system_setup.GOALIE_MODULES)   # ハブに配る
        self.assertIn("check_gate.py", system_setup.GOALIE_MODULES)


if __name__ == "__main__":
    unittest.main()
