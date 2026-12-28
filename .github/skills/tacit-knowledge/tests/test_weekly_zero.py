"""判断表の全組合せを同梱の statemachine-use で再生する。"""
import sys
import unittest
from itertools import product
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL.parent / "statemachine-use"))
from scripts.engine import StateMachineEngine, load_workflow, validate_workflow


class WeeklyZeroTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.workflow = load_workflow(SKILL / "assets" / "weekly-zero.yaml",
                                      strict_references=True)
        self.assertEqual(validate_workflow(self.workflow), [])

        async def unexpected_llm(prompt):
            self.fail(f"判断を生成に委ねている: {prompt}")

        self.engine = StateMachineEngine(unexpected_llm)

    async def test_decision_table(self):
        known = {("一致", "完了"): "draft_zero", ("一致", "途中"): "wait"}
        for period, status in product(["一致", "不一致", "不明"], ["完了", "途中", "不明"]):
            with self.subTest(period=period, status=status):
                result = await self.engine.run(self.workflow, context={
                    "period": period, "import_status": status,
                })
                self.assertTrue(result.success, result.error)
                self.assertEqual(result.final_state, known.get((period, status), "ask"))

    async def test_missing_input_stops_before_decision(self):
        for context in [{}, {"period": "一致"}, {"import_status": "完了"}]:
            with self.subTest(context=context):
                result = await self.engine.run(self.workflow, context=context)
                self.assertFalse(result.success)
                self.assertEqual(result.steps, [])
