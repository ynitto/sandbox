"""ログの分類、出力形式、DAG との紐づけをテストする。"""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "diagnose.py"


def run_cli(log, *args):
    return subprocess.run([sys.executable, SCRIPT, "--json", *args],
                          input=log, text=True, capture_output=True)


class DiagnoseTest(unittest.TestCase):
    def test_categories(self):
        examples = [
            ("KeyError: 'GITLAB_TOKEN'", "env_missing", "GITLAB_TOKEN"),
            ("KeyError: 'items'", "unknown", None),
            ("environment variable TEST_TOKEN is not set", "env_missing", "TEST_TOKEN"),
            ("TEST_TOKEN: parameter not set", "env_missing", "TEST_TOKEN"),
            ("python3: command not found", "command_not_found", "python3"),
            ("python3: コマンドが見つかりません", "command_not_found", "python3"),
            ("exit code: 127", "command_not_found", None),
            ("exited with code 127", "command_not_found", None),
            ("cat: /home/you/report.json: No such file or directory", "path_not_found", "/home/you/report.json"),
            ("cat: report.json: No such file or directory", "path_not_found", "report.json"),
            ("FileNotFoundError: 'report.json'", "path_not_found", "report.json"),
            ("cat: /tmp/report.json: そのようなファイルやディレクトリはありません", "path_not_found", "/tmp/report.json"),
            ("Permission denied", "permission_denied", None),
            ("Operation not permitted", "permission_denied", None),
            ("exit status 126", "permission_denied", None),
            ("Exit  Status: 126", "permission_denied", None),
            ("deadline exceeded", "timeout", None),
            ("timed out", "timeout", None),
            ("timeout", "timeout", None),
            ("終了コード 3", "retryable_transient", None),
            ("別の失敗", "unknown", None),
        ]
        for log, category, detail in examples:
            with self.subTest(log=log):
                result = run_cli(log)
                self.assertEqual(result.returncode, 0, result.stderr)
                findings = json.loads(result.stdout)["findings"]
                self.assertEqual(len(findings), 1)
                self.assertEqual(set(findings[0]), {"category", "detail", "evidence", "step", "suggestion"})
                self.assertEqual(findings[0]["category"], category)
                self.assertEqual(findings[0]["detail"], detail)

    def test_missing_log_file(self):
        with tempfile.TemporaryDirectory() as temp:
            result = run_cli("", Path(temp) / "missing.log")
        self.assertEqual(result.returncode, 2)
        self.assertIn("ログまたは DAG を読み込めません", result.stderr)

    def test_order_and_duplicates(self):
        result = run_cli("exit status 3\nKeyError: 'TOKEN'\nTOKEN: parameter not set\n")
        findings = json.loads(result.stdout)["findings"]
        self.assertEqual([item["category"] for item in findings], ["env_missing", "retryable_transient"])

    def test_dag_step_and_env(self):
        with tempfile.TemporaryDirectory() as temp:
            dag = Path(temp) / "example.yaml"
            dag.write_text("env:\n  - TEST_TOKEN: ダミー\nsteps:\n  - name: collect\n", encoding="utf-8")
            result = run_cli("KeyError: 'TEST_TOKEN'\n[collect] TEST_TOKEN: parameter not set\n", "--dag", dag)
        self.assertEqual(result.returncode, 0, result.stderr)
        findings = json.loads(result.stdout)["findings"]
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["step"], "collect")
        self.assertIn("定義済み", findings[0]["suggestion"])
        self.assertIn("dotenv", findings[0]["suggestion"])

    def test_dag_without_pyyaml(self):
        with tempfile.TemporaryDirectory() as temp:
            dag = Path(temp) / "example.yaml"
            dag.write_text("steps: [\n", encoding="utf-8")
            result = subprocess.run(
                [sys.executable, "-S", SCRIPT, "--json", "--dag", dag],
                input="KeyError: 'items'", text=True, capture_output=True,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("壊れた YAML を検出できない", result.stderr)
        self.assertEqual(json.loads(result.stdout)["findings"][0]["category"], "unknown")
