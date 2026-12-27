"""判断記録と返信実績から候補を出し、人の判断を記録する。"""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import goalie


class PatternDiscoveryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.ws = Path(directory.name)
        self.ts = 1_796_256_000
        goalie.init_workspace(self.ws, "workspace", self.ts)

    def cli(self, *args, code=0):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(goalie.main(["proposal", *args, "--kind", "pattern", "--dir", str(self.ws)]), code, err.getvalue())
        return out.getvalue()

    def add_judgment(self, decision="PDF の見積書を送る", *, kind="question"):
        work_id = goalie.register_work(self.ws, "見積書の依頼", self.ts)
        situation = "取引先から製品の見積書を依頼された"
        fields = ({"question": situation, "answer": decision} if kind == "question"
                  else {"summary": situation, "decision": decision})
        goalie.append_journal(goalie.work_dir(self.ws, work_id), {
            "kind": kind, "id": "q1" if kind == "question" else "a1", **fields,
        }, self.ts)
        return work_id

    def pattern_candidate(self):
        for kind in ("question", "approval", "question"):
            self.add_judgment(kind=kind)
        row, = goalie.detect_pattern_candidates(self.ws, self.ts)
        return row

    def reservation(self, form="free"):
        pattern = {
            "target": {"counterpart": "取引先"},
            "branches": [{"key": "default", "condition": "見積書の依頼", "draft": "見積書を送る"}],
            "form": form, "status": "registered",
        }
        work_id, _ = goalie._register_work(self.ws, "返信予約", self.ts, source="reservation",
                                           done=None, label=None, issue=None, intake="skipped", pattern=pattern)
        return work_id, goalie.work_dir(self.ws, work_id)

    def replies(self, folder, *results):
        for result in results:
            goalie.append_journal(folder, {"kind": "reply", "result": result}, self.ts)

    def test_candidate_has_three_refs_and_is_visible(self):
        row = self.pattern_candidate()
        self.assertEqual((row["kind"], row["status"], row["count"]), ("pattern", "pending", 3))
        self.assertEqual(row["refs"], [
            {"work": "w1", "kind": "question", "id": "q1"},
            {"work": "w2", "kind": "approval", "id": "a1"},
            {"work": "w3", "kind": "question", "id": "q1"},
        ])
        self.assertEqual(json.loads(self.cli("list", "--json")), [row])
        self.assertEqual(json.loads(self.cli("show", row["id"], "--json")), row)
        self.assertIn("w2 approval a1", self.cli("show", row["id"]))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(goalie.workspace_status(self.ws), 0)
        self.assertIn("パターン候補: 1 件（goalie proposal list --kind pattern で確認）", out.getvalue())
        self.assertEqual(len(goalie.load_index(self.ws)["works"]), 3)

    def test_two_matches_and_different_decision_do_not_qualify(self):
        self.add_judgment()
        self.add_judgment()
        self.assertEqual(goalie.detect_pattern_candidates(self.ws, self.ts), [])
        self.add_judgment("見積書を送らない")
        self.add_judgment(" ")
        self.assertEqual(goalie.detect_pattern_candidates(self.ws, self.ts), [])

    def test_repeated_detection_and_rejection(self):
        row = self.pattern_candidate()
        self.assertEqual(goalie.detect_pattern_candidates(self.ws, self.ts + 1), [])
        self.cli("reject", row["id"], "--reason", "今回限り")
        self.add_judgment()
        self.assertEqual(goalie.detect_pattern_candidates(self.ws, self.ts + 2), [])
        self.assertEqual(json.loads(self.cli("list", "--json")), [])
        rejected, = json.loads(self.cli("list", "--status", "rejected", "--json"))
        self.assertEqual((rejected["id"], rejected["decision"]["reason"]), (row["id"], "今回限り"))

    def test_approve_pattern_requires_counterpart_and_registers_reservation(self):
        row = self.pattern_candidate()
        args = ("approve", row["id"], "--reason", "確認済み")
        self.cli(*args, code=1)
        self.assertEqual(goalie.load_pattern_candidates(self.ws), [row])
        self.assertEqual(len(goalie.load_index(self.ws)["works"]), 3)
        self.cli(*args, "--counterpart", "取引先")
        self.cli(*args, "--counterpart", "取引先", code=1)
        registered, = goalie.load_pattern_candidates(self.ws)
        self.assertEqual(registered["status"], "registered")
        self.assertEqual(registered["decision"]["reason"], "確認済み")
        state = goalie.load_work_state(goalie.work_dir(self.ws, registered["work_id"]))
        self.assertEqual(state["source"], "reservation")
        self.assertEqual(state["intake"]["status"], "skipped")
        self.assertEqual(state["pattern"]["status"], "registered")
        self.assertEqual(state["pattern"]["send_permission"], "confirm")
        self.assertEqual(state["pattern"]["branches"][0]["draft"], row["response"])
        self.assertEqual(state["pattern"]["discovered"], {"candidate": row["id"], "refs": row["refs"]})
        self.assertEqual(len(goalie.load_index(self.ws)["works"]), 4)

    def test_approval_retry_reuses_work_after_candidate_store_error(self):
        row = self.pattern_candidate()
        args = ("approve", row["id"], "--reason", "確認済み", "--counterpart", "取引先")
        with patch.object(goalie, "save_pattern_candidates", side_effect=OSError("候補を保存できません")):
            self.cli(*args, code=1)
        self.assertEqual(len(goalie.load_index(self.ws)["works"]), 4)
        self.assertEqual(goalie.load_pattern_candidates(self.ws), [row])
        self.cli(*args)
        registered, = goalie.load_pattern_candidates(self.ws)
        self.assertEqual((registered["status"], registered["work_id"]), ("registered", "w4"))
        self.assertEqual(len(goalie.load_index(self.ws)["works"]), 4)

    def test_form_candidate_requires_five_completed_replies(self):
        work_id, folder = self.reservation()
        self.replies(folder, *["sent"] * 3, "confirmed")
        self.assertEqual(goalie.detect_form_candidates(self.ws, self.ts), [])
        self.replies(folder, "sent", "sent")
        row, = goalie.detect_form_candidates(self.ws, self.ts)
        self.assertEqual((row["kind"], row["status"], row["work_id"]), ("form", "pending", work_id))
        self.assertEqual((row["processed"], row["rate"]), (5, 1.0))
        self.assertEqual(goalie.detect_form_candidates(self.ws, self.ts + 1), [])

    def test_form_candidate_obeys_demotion_window_and_policy(self):
        _, folder = self.reservation()
        _, hybrid = self.reservation("hybrid")
        self.replies(hybrid, *["sent"] * 6)
        goalie.write_json(self.ws / "policy.json", {
            "delegation": {"pattern_graduation_min_count": 6, "pattern_graduation_min_rate": 0.75},
        })
        self.replies(folder, *["sent"] * 6)
        goalie.append_journal(folder, {"kind": "pattern", "result": "demoted"}, self.ts)
        self.replies(folder, "sent", "sent", "sent", "stopped", "unknown")
        self.assertEqual(goalie.detect_form_candidates(self.ws, self.ts), [])
        self.replies(folder, "sent")
        self.assertEqual(goalie.detect_form_candidates(self.ws, self.ts), [])
        self.replies(folder, "sent", "sent")
        row, = goalie.detect_form_candidates(self.ws, self.ts)
        self.assertEqual((row["processed"], row["rate"]), (8, 0.75))

    def test_approve_form_creates_conversion_work(self):
        work_id, folder = self.reservation()
        self.replies(folder, *["sent"] * 5)
        row, = goalie.detect_form_candidates(self.ws, self.ts)
        self.cli("approve", row["id"], "--reason", "定型化する", "--form", "hybrid")
        approved, = goalie.load_pattern_candidates(self.ws)
        self.assertEqual((approved["status"], approved["work_id"]), ("approved", work_id))
        self.assertEqual(approved["decision"]["reason"], "定型化する")
        self.assertEqual(len(goalie.load_index(self.ws)["works"]), 2)
        conversion = goalie.load_work_state(goalie.work_dir(self.ws, approved["conversion_work_id"]))
        self.assertEqual(conversion["source"], "command")
        self.assertEqual(conversion["request"].splitlines(), [conversion["request"]])
        self.assertIn(f".statemachine/pattern-{work_id}/workflow.yaml", conversion["request"])
        self.assertIn("hybrid に切り替える提案", conversion["request"])
        self.assertEqual(goalie.load_work_state(folder)["pattern"]["form"], "free")

    def test_cycle_detects_only_when_starting_an_evaluation(self):
        for _ in range(3):
            self.add_judgment()
        _, folder = self.reservation()
        self.replies(folder, *["sent"] * 5)
        policy = {"discovery": {"enabled": True}}
        workspace_path = self.ws / goalie.WORK / "workspace.json"
        workspace = goalie.read_json(workspace_path, {})
        workspace["discovery"] = {"last_evaluation_ts": self.ts}
        goalie.write_json(workspace_path, workspace)
        due = self.ts + goalie.DISCOVERY_EVALUATION_INTERVAL_SEC
        with (
            patch.object(goalie.discovery, "evaluation_material", return_value=None) as material,
            patch.object(goalie, "run_discovery_job") as job,
            patch.object(goalie, "evaluation_code", return_value=None),
            patch.object(goalie, "detect_pattern_candidates", wraps=goalie.detect_pattern_candidates) as patterns,
            patch.object(goalie, "detect_form_candidates", wraps=goalie.detect_form_candidates) as forms,
        ):
            goalie.cycle_discovery(self.ws, policy, due - 1)
            material.assert_not_called()
            goalie.cycle_discovery(self.ws, policy, due)
            patterns.assert_not_called()
            forms.assert_not_called()
            job.assert_not_called()
            material.return_value = ("評価用の資料", [])
            goalie.cycle_discovery(self.ws, policy, due)
            goalie.cycle_discovery(self.ws, policy, due + 1)
            job.assert_called_once_with(self.ws)
            patterns.assert_called_once_with(self.ws, due)
            forms.assert_called_once_with(self.ws, due)
        self.assertEqual({row["kind"] for row in goalie.load_pattern_candidates(self.ws)}, {"pattern", "form"})
        self.assertEqual(len(goalie.load_index(self.ws)["works"]), 4)
