"""仕事の受け入れチェックの登録・判定・表示を確かめる。"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import goalie  # noqa: E402


class AcceptanceChecksTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Path(tmp.name) / "workspace"
        self.folder = goalie.work_dir(self.ws, "w1")
        self.assertEqual(self.run_cli("goal", "init", "--workspace", "--name", "作業場")[0], goalie.EXIT_OK)

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = goalie.main([*argv, "--dir", str(self.ws)])
            except SystemExit as e:
                code = e.code
        return code, out.getvalue().strip(), err.getvalue().strip()

    def add(self, *options):
        code, out, err = self.run_cli("work", "add", "見積書を作る", "--done", "見積書が揃う", *options)
        self.assertEqual(code, goalie.EXIT_OK, err)
        return out

    def check(self, check_id, result, *options):
        code, out, err = self.run_cli("work", "check", "--id", "w1", check_id, "--result", result, *options)
        self.assertEqual(code, goalie.EXIT_OK, err)
        self.assertEqual(out, f"w1 {check_id}: {result} を記録しました")

    def state(self):
        return goalie.load_work_state(self.folder)

    def prompt(self):
        return goalie.build_work_prompt(self.folder, self.state(), goalie.load_policy(self.folder),
                                        [], ["start"], 0)

    def test_register_multiple_checks(self):
        self.assertEqual(self.add("--check", "  内訳を確認　", "--check", "前提を確認"), "w1")
        expected = [
            {"id": "c1", "text": "内訳を確認", "status": "pending", "note": None, "checked_at": None},
            {"id": "c2", "text": "前提を確認", "status": "pending", "note": None, "checked_at": None},
        ]
        self.assertEqual(goalie.read_json(self.folder / "state.json", {})["acceptance_checks"], expected)
        self.assertEqual(self.state()["acceptance_checks"], expected)

    def test_no_checks(self):
        self.assertEqual(self.add(), "w1")
        self.assertEqual(self.state()["acceptance_checks"], [])
        self.assertNotIn("確認:", self.run_cli("goal", "show")[1])
        self.assertNotIn("### 受け入れチェック", self.prompt())

    def test_duplicate_issue_keeps_existing_checks(self):
        issue = ("--issue", '{"project": "g/p", "iid": 3}')
        self.add(*issue, "--check", "元の項目")
        before = self.state()
        self.assertIn("同じ issue の仕事が既にあります", self.add(*issue, "--check", "新しい項目"))
        self.assertEqual(self.state(), before)
        self.assertEqual(goalie.load_index(self.ws)["next"], 2)

    def test_record_and_replace_results(self):
        self.add("--check", "内訳を確認")
        expected_journal = []
        # Windows のローカル時刻変換にエポック直後の値を渡さない。
        outcomes = (("pass", "一致"), ("fail", "差額あり"), ("na", None))
        for ts, (result, note) in enumerate(outcomes, start=1_700_000_000):
            with self.subTest(result=result), patch.object(goalie, "now_ts", return_value=ts):
                self.check("c1", result, *(("--note", note) if note is not None else ()))
                expected = {"id": "c1", "text": "内訳を確認", "status": result,
                            "note": note, "checked_at": goalie.iso(ts)}
                self.assertEqual(self.state()["acceptance_checks"], [expected])
                self.assertEqual(goalie.read_json(self.folder / "state.json", {})["acceptance_checks"], [expected])
                expected_journal.append({"at": goalie.iso(ts), "kind": "acceptance-check",
                                         "check_id": "c1", "result": result, "note": note})
        journal = (self.folder / "journal.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual([json.loads(line) for line in journal], expected_journal)

    def test_invalid_check_text_does_not_register_work(self):
        before = goalie.load_index(self.ws)
        for check in ("", " 　", "一行目\n二行目", "末尾に改行\n", "一行目\r二行目"):
            with self.subTest(check=check):
                code, _, err = self.run_cli("work", "add", "依頼", "--check", "有効", "--check", check)
                self.assertEqual(code, goalie.EXIT_USAGE)
                self.assertIn("一行", err)
        self.assertEqual(goalie.load_index(self.ws), before)
        self.assertFalse(self.folder.exists())

    def test_invalid_verdict_does_not_change_state(self):
        self.add("--check", "内訳を確認")
        self.check("c1", "pass")
        paths = [self.folder / name for name in ("state.json", "state-events.jsonl", "journal.jsonl")]
        before = [path.read_bytes() for path in paths]
        for work_id, check_id, result, message in (
            ("w1", "c0", "fail", "形式が不正"),
            ("w1", "bad", "fail", "形式が不正"),
            ("w1", "c2", "fail", "確認項目が見つかりません"),
            ("w2", "c1", "fail", "仕事が見つかりません"),
            ("bad", "c1", "fail", "形式が不正"),
            ("w1", "c1", "pending", "invalid choice"),
        ):
            with self.subTest(work_id=work_id, check_id=check_id, result=result):
                code, _, err = self.run_cli("work", "check", "--id", work_id, check_id, "--result", result)
                self.assertEqual(code, goalie.EXIT_USAGE)
                self.assertIn(message, err)
                self.assertEqual([path.read_bytes() for path in paths], before)

    def test_invalid_note_does_not_change_state(self):
        self.add("--check", "内訳を確認")
        for note in ("", "  ", "一行目\n二行目"):
            with self.subTest(note=note):
                code, _, err = self.run_cli("work", "check", "--id", "w1", "c1",
                                            "--result", "fail", "--note", note)
                self.assertEqual(code, goalie.EXIT_USAGE)
                self.assertIn("--note は空でない一行", err)
        self.assertEqual(self.state()["acceptance_checks"][0]["status"], "pending")
        with self.assertRaises(ValueError):
            goalie.record_acceptance_check(self.ws, "w1", "c1", "pending", None, 0)

    def test_status_and_prompt_show_check_results(self):
        self.add("--check", "未確認の内訳", "--check", "不足している前提",
                 "--check", "確認済みの金額", "--check", "対象外の項目")
        self.check("c2", "fail", "--note", "記載がない")
        self.check("c3", "pass")
        self.check("c4", "na")
        code, out, err = self.run_cli("goal", "show")
        self.assertEqual(code, goalie.EXIT_OK, err)
        self.assertIn("  確認: 1/4 合格（未判定1、fail 1、na 1）", out.splitlines())

        prompt = self.prompt()
        self.assertIn("見積書が揃う\n\n### 受け入れチェック（未判定・不合格）\n"
                      "- [c1] 未確認の内訳（未判定）\n"
                      "- [c2] 不足している前提（fail: 記載がない）\n"
                      "完了を報告する前に、これらの項目を自分で確認してください。", prompt)
        self.assertNotIn("確認済みの金額", prompt)
        self.assertNotIn("対象外の項目", prompt)
        self.check("c1", "pass")
        self.check("c2", "pass")
        self.assertNotIn("### 受け入れチェック", self.prompt())
        self.check("c4", "pass")
        self.assertNotIn("### 受け入れチェック", self.prompt())

    def test_legacy_state_without_checks(self):
        self.add()
        with goalie.locked(self.folder):
            state = self.state()
            del state["acceptance_checks"]
            goalie.save_state(self.folder, state)
        code, out, err = self.run_cli("goal", "show")
        self.assertEqual(code, goalie.EXIT_OK, err)
        self.assertNotIn("確認:", out)
        self.assertNotIn("### 受け入れチェック", self.prompt())
        code, _, err = self.run_cli("work", "check", "--id", "w1", "c1", "--result", "pass")
        self.assertEqual(code, goalie.EXIT_USAGE)
        self.assertIn("確認項目が見つかりません", err)
        self.assertEqual(self.state(), state)
        self.assertFalse((self.folder / "journal.jsonl").exists())


if __name__ == "__main__":
    unittest.main()
