"""DAG の生成、検査、実行環境の確認をテストする。"""

import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "build_dag.py"


def run_cli(*args, **kwargs):
    return subprocess.run([sys.executable, SCRIPT, *args], text=True, capture_output=True, **kwargs)


class BuildDagTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.profile = self.root / "profile.json"
        self.output = self.root / "dag.yaml"
        self.values = {"description": "集計", "python": "python3",
                       "script_path": "/home/you/work/report.py"}

    def write_profile(self, **checks):
        self.profile.write_text(json.dumps({"values": self.values, **checks}), encoding="utf-8")

    def build(self, *args):
        self.write_profile()
        return run_cli("build", "--template", "scheduled-script", "--profile", self.profile,
                       "-o", self.output, *args)

    def test_optional_lines_and_priority(self):
        result = self.build()
        self.assertEqual(result.returncode, 0, result.stderr)
        source = self.output.read_text(encoding="utf-8")
        for token in ("{{", "@if", "working_dir:", "dotenv:", "追加引数"):
            self.assertNotIn(token, source)
        self.assertIn('schedule: "0 7 * * *"', source)

        self.values.update(work_dir="/home/you/work", dotenv="/home/you/.config/report.env",
                           script_args="追加引数", schedule="5 7 * * *")
        result = self.build()
        self.assertEqual(result.returncode, 0, result.stderr)
        source = self.output.read_text(encoding="utf-8")
        for token in ('working_dir: "/home/you/work"', 'dotenv:\n  - "/home/you/.config/report.env"',
                      '- "追加引数"', 'schedule: "5 7 * * *"'):
            self.assertIn(token, source)
        self.assertNotIn("@if", source)
        self.assertEqual(self.build("--param", "schedule=10 7 * * *").returncode, 0)
        self.assertIn('schedule: "10 7 * * *"', self.output.read_text(encoding="utf-8"))

    def test_build_preserves_literal_braces_in_parameters(self):
        self.values["script_args"] = "{{literal}}"
        result = self.build()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('- "{{literal}}"', self.output.read_text(encoding="utf-8"))

    def test_missing_required(self):
        self.values = {"description": ""}
        self.output.write_text("既存の内容", encoding="utf-8")
        result = self.build()
        self.assertEqual(result.returncode, 1)
        for name in ("description", "python", "script_path"):
            self.assertIn(name, result.stderr)
        self.assertEqual(self.output.read_text(encoding="utf-8"), "既存の内容")

    def test_unknown_if_param(self):
        scripts = self.root / "scripts"
        scripts.mkdir()
        shutil.copyfile(SCRIPT, scripts / SCRIPT.name)
        templates = self.root / "templates"
        templates.mkdir()
        (templates / "manifest.json").write_text(json.dumps({"templates": [
            {"id": "example", "file": "example.yaml", "params": {}},
        ]}), encoding="utf-8")
        (templates / "example.yaml").write_text("dotenv: [] # @if missing\n", encoding="utf-8")

        result = subprocess.run(
            [sys.executable, scripts / SCRIPT.name, "build", "--template", "example", "-o", self.output],
            text=True, capture_output=True,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("@if が未知のパラメータ missing を参照", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(self.output.exists())

    def test_empty_values_fall_back(self):
        self.values["schedule"] = ""
        result = self.build("--param", "description=")
        self.assertEqual(result.returncode, 0, result.stderr)
        source = self.output.read_text(encoding="utf-8")
        self.assertIn('schedule: "0 7 * * *"', source)
        self.assertIn('description: "集計"', source)

    def test_build_other_templates(self):
        examples = {
            "watch-and-process": (
                "description=処理", "change_watch=change-watch", "connections=connections.json",
                "source=inbox", "consumer=worker", "process_command=python3", "process_script=process.py",
            ),
            "failure-notify": (
                "description=通知", "python=python3", "digest_script=digest.py", "digest_config=config.json",
            ),
        }
        for template, params in examples.items():
            with self.subTest(template=template):
                args = [arg for param in params for arg in ("--param", param)]
                result = run_cli("build", "--template", template, "-o", self.output, *args)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn("{{", self.output.read_text(encoding="utf-8"))

    def test_invalid_timeout(self):
        for value in ("0", "-1", "invalid"):
            with self.subTest(value=value):
                result = self.build("--param", f"timeout_sec={value}")
                self.assertEqual(result.returncode, 1)
                self.assertIn("timeout_sec", result.stderr)
                self.assertFalse(self.output.exists())

    def test_invalid_profile_json(self):
        self.profile.write_text("{", encoding="utf-8")
        result = run_cli("build", "--template", "scheduled-script", "--profile", self.profile, "-o", self.output)
        self.assertEqual(result.returncode, 1)
        self.assertIn("プロファイルの JSON", result.stderr)
        self.assertFalse(self.output.exists())

    def test_unknown_param(self):
        result = self.build("--param", "unknown=value")
        self.assertEqual(result.returncode, 2)
        self.assertIn("引数が正しくありません", result.stderr)
        self.assertFalse(self.output.exists())

    def test_validate_step_output_references(self):
        self.output.write_text(
            "steps:\n  - name: watch\n    output: CHANGE\n"
            "  - name: process\n    command: echo ${CHANGE} ${CHANGE.kind} ${CHANGE_OTHER.kind}\n",
            encoding="utf-8",
        )
        env = os.environ.copy()
        for name in ("CHANGE", "CHANGE_OTHER"):
            env.pop(name, None)
        result = run_cli("validate", self.output, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("環境変数 CHANGE ", result.stderr)
        self.assertIn("環境変数 CHANGE_OTHER ", result.stderr)

    def test_validate_unresolved_and_missing_name(self):
        self.output.write_text('steps:\n  - action: "{{action}}"\n', encoding="utf-8")
        result = run_cli("validate", self.output)
        self.assertEqual(result.returncode, 1)
        self.assertIn("{{action}}", result.stderr)
        self.assertIn("name", result.stderr)

    @unittest.skipUnless(importlib.util.find_spec("yaml"), "PyYAML が入っていない")
    def test_validate_invalid_yaml(self):
        self.output.write_text("steps: [\n", encoding="utf-8")
        result = run_cli("validate", self.output)
        self.assertEqual(result.returncode, 1)
        self.assertIn("YAML の構文", result.stderr)

    def test_validate_env_warnings(self):
        self.output.write_text(
            "env:\n  - BUILDER_DEFINED: 値\n"
            "steps:\n  - name: 集計\n    value: ${BUILDER_DEFINED} ${BUILDER_HOST} ${BUILDER_MISSING}\n",
            encoding="utf-8",
        )
        env = dict(os.environ, BUILDER_HOST="ダミー")
        env.pop("BUILDER_MISSING", None)
        result = run_cli("validate", self.output, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("BUILDER_MISSING", result.stderr)
        self.assertNotIn("BUILDER_DEFINED", result.stderr)
        self.assertNotIn("BUILDER_HOST", result.stderr)

    def test_doctor(self):
        work_dir = self.root / "work"
        self.values.update(work_dir=str(work_dir), python=sys.executable)
        self.write_profile(paths=["work_dir"], commands=["python"], required_env=["BUILDER_TEST_ENV"])
        env = os.environ.copy()
        for name in ("BUILDER_TEST_ENV", "GITLAB_TOKEN"):
            env.pop(name, None)
        args = ("doctor", "--profile", self.profile, "--template", "failure-notify")
        result = run_cli(*args, env=env)
        self.assertEqual(result.returncode, 1)
        for label in ("NG パス work_dir", "OK コマンド python",
                      "NG 環境変数 BUILDER_TEST_ENV", "NG 環境変数 GITLAB_TOKEN"):
            self.assertIn(label, result.stdout)
        work_dir.mkdir()
        env.update(BUILDER_TEST_ENV="ダミー", GITLAB_TOKEN="ダミー")
        result = run_cli(*args, env=env)
        self.assertEqual(result.returncode, 0)
        self.assertNotIn("NG", result.stdout)
        self.assertNotIn("ダミー", result.stdout)

    def test_doctor_requires_profile_or_template(self):
        result = run_cli("doctor")
        self.assertEqual(result.returncode, 2)
        self.assertIn("プロファイルかテンプレートを指定してください", result.stderr)

    def test_doctor_template_only(self):
        result = run_cli("doctor", "--template", "failure-notify",
                         env=dict(os.environ, GITLAB_TOKEN="ダミー"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "OK 環境変数 GITLAB_TOKEN")
