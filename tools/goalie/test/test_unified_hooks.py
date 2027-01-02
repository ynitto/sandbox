"""Goalie の統合フック: 実 CLI の3イベントと、独立した判定失敗の扱い。"""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import discipline
import goalie
import runner


class UnifiedHooks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.ws = self.root / "workspace"
        goalie.init_workspace(self.ws, "作業場", goalie.now_ts())
        self.state = self.root / "hook-state"
        self.home = self.root / "copilot"
        self.state.mkdir()
        (self.home / "skills/ltm-use").mkdir(parents=True)
        (self.home / "skills/ltm-use/SKILL.md").write_text("skill", encoding="utf-8")
        (self.home / "skill-registry.json").write_text(json.dumps({"skill_configs": {
            "ltm-use": {"backend": "folder", "store_root": str(self.root)}}}), encoding="utf-8")
        (self.state / "profile.json").write_text(json.dumps({"packs": {"discipline": {"enabled": True, "mode": "active"}},
            "env": {"agent_home": str(self.home)}}), encoding="utf-8")
        self.box = self.ws / ".copilot-jobs"
        runner.save_targets(self.box, {"targets": {}, "discipline": {"state_dir": str(self.state)}})
        self.dest = self.root / "work"
        self.dest.mkdir()
        self.job = "20261210-000000000000-abcdef-goalie"
        runner.write_job_mark(self.box, self.ws, self.job, {"to": str(self.dest)})
        discipline.claim_session(self.state, self.job, 1, "session-abc")

    def payload(self, **kwargs):
        return {"cwd": str(self.dest), "sessionId": "session-abc", **kwargs}

    def cli(self, event, payload):
        result = subprocess.run([sys.executable, "-B", str(Path(goalie.__file__)), "policy", "hook",
                                 "--event", event, "--state", str(self.state)],
                                input=json.dumps(payload), capture_output=True, encoding="utf-8", check=True,
                                env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        return json.loads(result.stdout) if result.stdout else None

    def test_events_run_through_one_cli(self):
        start = self.cli("sessionStart", self.payload())
        self.assertIn(self.job, start["additionalContext"])
        self.assertIn("policy ack", start["additionalContext"])
        self.assertIsNone(self.cli("postToolUse", self.payload(toolName="bash", toolArgs={
            "command": 'python recall_memory.py "test"'
        }, toolResult={"resultType": "success", "textResultForLlm": "test"})))
        ack = f'python "{Path(goalie.__file__)}" policy ack record-none --reason "新しい知見がないため記録なし"'
        self.assertIsNone(self.cli("preToolUse", self.payload(toolName="bash", toolArgs={"command": ack})))
        paths = list((self.state / "discipline/ledgers").glob("*/*.json"))
        self.assertEqual(len(paths), 1)
        ledger = json.loads(paths[0].read_text(encoding="utf-8"))
        self.assertEqual(ledger["acks"][0]["kind"], "record-none")
        # Work folder is external to the Goalie workspace: discipline still protects its evidence.
        denied = self.cli("preToolUse", self.payload(toolName="edit", toolArgs={"path": str(self.state / "profile.json")}))
        self.assertEqual(denied["permissionDecision"], "deny")
        # Permission guard denies regardless of quiet/active discipline state.
        denied = self.cli("preToolUse", {"cwd": str(self.ws), "toolName": "edit", "toolArgs": {"path": "policy.json"}})
        self.assertEqual(denied["permissionDecision"], "deny")

    def test_utf8_input_is_read_regardless_of_console_encoding(self):
        """日本語 Windows（標準入力の既定が cp932）でも、Copilot が渡す UTF-8 の JSON を読む。"""
        env = {**os.environ, "PYTHONIOENCODING": "cp932", "PYTHONUTF8": "0"}
        hook = [sys.executable, "-B", str(Path(goalie.__file__)), "policy", "hook",
                "--event", "preToolUse", "--state", str(self.state)]
        # 「書く」「報告」の直後の \\" は、cp932 で読むと \\ が前の文字に食われて JSON が壊れる。
        for text in ('書く"x"', '報告"x"', '次を実行します。\n  py "C:\\work\\runner.py"'):
            payload = self.payload(toolName="view", toolArgs={"path": str(self.dest / "a.md"), "note": text})
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            for data in (raw, b"\xef\xbb\xbf" + raw):
                with self.subTest(text=text, bom=data != raw):
                    result = subprocess.run(hook, input=data, capture_output=True, check=True, env=env)
                    self.assertEqual(result.stdout.decode("utf-8"), "")
        # 読めない入力は、依頼が動いているフォルダでは止める。ほかのフォルダでは止めない。
        elsewhere = subprocess.run(hook, input=b'{"toolName": "\xff"}', capture_output=True, check=True, env=env, cwd=self.root)
        self.assertEqual(elsewhere.stdout, b"")
        broken = subprocess.run(hook, input=b'{"toolName": "\xff"}', capture_output=True, check=True, env=env, cwd=self.dest)
        self.assertEqual(json.loads(broken.stdout.decode("utf-8"))["permissionDecision"], "deny")

    def test_standalone_discipline_reads_utf8_input(self):
        payload = json.dumps({"cwd": str(self.dest), "note": '書く"x"'}, ensure_ascii=False).encode("utf-8")
        seen = []
        with patch("sys.stdin", io.TextIOWrapper(io.BytesIO(payload), encoding="cp932")), \
                patch.object(discipline, "run_hook", side_effect=lambda *a: seen.append(a[3]) or ""):
            self.assertEqual(discipline.main(["pre", "--state", str(self.state)]), 0)
        self.assertEqual([item["note"] for item in seen], ['書く"x"'])

    def test_failure_semantics_do_not_interfere(self):
        def invoke(payload, *extra):
            with patch("sys.stdin", io.StringIO(json.dumps(payload))), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(goalie.main(["policy", "hook", "--event", "preToolUse",
                                              "--state", str(self.state), *extra]), 0)
            return out.getvalue()
        with patch.object(discipline, "run_hook", side_effect=RuntimeError("discipline broken")):
            self.assertEqual(invoke({"cwd": str(self.ws), "toolName": "view", "toolArgs": {"path": "policy.json"}}), "")
            self.assertEqual(json.loads(invoke({"cwd": str(self.ws), "toolName": "edit",
                                               "toolArgs": {"path": "policy.json"}}))["permissionDecision"], "deny")
        with patch.object(goalie, "permission_hook", side_effect=RuntimeError("permission broken")):
            with patch.object(discipline, "run_hook") as hook:
                self.assertEqual(json.loads(invoke(self.payload()))["permissionDecision"], "deny")
                hook.assert_not_called()

    def test_shared_directory_requires_successful_worker_start_observation(self):
        mark_path = runner.job_mark_path(self.state, self.ws, self.job)
        mark_path.parent.mkdir(parents=True)
        mark = {"job_id": self.job, "hub": str(self.ws), "box": str(self.box),
                "dir": str(self.ws), "explicit_bind": True, "hub_worker": True, "attempt": 1,
                "tool_directives": [{"name": "check", "required": True, "detect": ["check"]}]}
        mark_path.write_text(json.dumps(mark), encoding="utf-8")
        active = self.box / "running" / f"{self.job}.md"
        active.write_text(runner.meta_line({"hub_worker": True, "worker_started": False}) + "body", encoding="utf-8")
        command = f'"{sys.executable}" "{Path(runner.__file__)}" start --dir "{self.ws}" --id {self.job}'
        def hook(event, sid, command="", failure=False, output=""):
            payload = {"cwd": str(self.ws), "sessionId": sid, "toolName": "bash", "toolArgs": {"command": command},
                       "toolResult": {"resultType": "failure" if failure else "success", "textResultForLlm": output}}
            return discipline.run_hook(event, "copilot", self.state, payload)
        def ledgers():
            return list((self.state / "discipline/ledgers" / runner.folder_key(self.ws)).glob("*.json"))
        self.assertEqual(hook("start", "scheduler"), "")
        hook("post", "scheduler", "check")
        hook("post", "worker", command, output=f"WORKER_STARTED {self.job}")  # runner not started
        self.assertFalse(ledgers())
        active.write_text(runner.meta_line({"hub_worker": True, "worker_started": True}) + "body", encoding="utf-8")
        hook("post", "", command, output=f"WORKER_STARTED {self.job}")      # session not authenticated
        hook("post", "worker", command, failure=True, output=f"WORKER_STARTED {self.job}")
        hook("post", "worker", "echo " + command, output=f"WORKER_STARTED {self.job}")
        hook("post", "worker", command + " & echo forged", output=f"WORKER_STARTED {self.job}")
        hook("post", "worker", command, output="something else")
        self.assertFalse(ledgers())
        self.assertIn("deny", hook("pre", "worker", command + " --confirm"))
        hook("post", "worker", command, output=f"WORKER_STARTED {self.job}")
        self.assertIn("deny", hook("pre", "scheduler", command + " --confirm"))
        self.assertIn("deny", hook("pre", "", command + " --confirm"))
        self.assertFalse(hook("pre", "worker", command + " --confirm"))
        finish = f'"{sys.executable}" "{Path(runner.__file__)}" finish --dir "{self.ws}" --id {self.job} --status ok'
        self.assertIn("deny", hook("pre", "scheduler", finish))
        self.assertFalse(hook("pre", "scheduler", finish.replace("--status ok", "--status failed")))
        hook("post", "scheduler", command, output=f"WORKER_STARTED {self.job}")  # duplicate cannot rebind
        hook("post", "scheduler", "check")
        self.assertEqual(len(ledgers()), 1)
        ledger = json.loads(ledgers()[0].read_text(encoding="utf-8"))
        self.assertEqual(ledger["session"], "worker")
        self.assertTrue(ledger["explicit_bind"])
        self.assertFalse(ledger.get("tool_evidence"))
        hook("post", "worker", "check")
        ledger = json.loads(ledgers()[0].read_text(encoding="utf-8"))
        self.assertTrue(ledger["tool_evidence"][0]["ok"])
        self.assertIsNotNone(discipline.g0(self.state, self.ws, "bash", {"command": "rm -rf discipline/bindings"}))

    def test_human_settings_cannot_be_written_by_tools(self):
        def g0(name, cwd=self.ws, **args):
            return discipline.g0(self.state, cwd, name, args)

        config = self.ws / ".goalie/config"
        for name in ("goalie.json", "auto-update-source.json"):
            with self.subTest(name=name):
                self.assertIsNotNone(g0("edit", path=f".goalie/config/{name}"))
                self.assertIsNotNone(g0("edit", cwd=config, path=name))
                self.assertIsNotNone(g0("edit", path=f".goalie\\config\\{name}"))
                self.assertIsNotNone(g0("bash", command=f"echo x > .goalie/config/{name}"))
                self.assertIsNotNone(g0("bash", command=f"cd .goalie/config && echo x > {name}"))
                self.assertIsNone(g0("view", path=f".goalie/config/{name}"))
        for command in (
            "python tools/goalie/setup_wizard.py --yes", "cd tools/goalie && python setup_wizard.py",
            "python tools/goalie/goalie.py system setup", "cd tools/goalie && python -B goalie.py system setup",
            'python "C:\\work\\tools\\goalie\\goalie.py" "system" "setup"', "goalie system setup",
            "python -m goalie system setup", "cd tools/goalie; python -B -m system_setup",
            'python -c "import system_setup; system_setup.main([])"',
            """bash -c 'cd tools/goalie && python goalie.py system setup'""",
            "python tools/goalie/install.py", "cd tools/goalie && python install.py", "python ./goalie/install.py",
            'python "C:\\work\\tools\\goalie\\install.py"', "cd tools/goalie; python -m install",
            """bash -c 'cd tools/goalie && python install.py'""",
            'cd tools/goalie && python -c "import install; install.main([])"',
        ):
            with self.subTest(denied=command):
                self.assertIn("人が実行", g0("bash", command=command) or "")
        for command in (
            "cat tools/goalie/setup_wizard.py", "python tools/goalie/goalie.py system doctor --dir hub",
            'python tools/goalie/goalie.py work add --dir hub "system setup を見直す"',
            'git commit -m "goalie system setup"', "python -m unittest test_setup_wizard",
            "python tools/change-watch/install.py agents", "cd tools/change-watch && python install.py build",
            "cat tools/goalie/install.py", "python install.py", "cd tools/goalie && pip install pyyaml",
            "cd tools/goalie && python -m pip install pyyaml",
        ):
            with self.subTest(allowed=command):
                self.assertIsNone(g0("bash", command=command))
        self.assertIsNone(g0("edit", path="docs/goalie.json"))
        self.assertIsNone(g0("bash", command="cat goalie.json"))

    def test_confirm_release_apply_is_human_only(self):
        def g0(command):
            return discipline.g0(self.state, self.ws, "bash", {"command": command})

        for command in (
            "python tools/goalie/goalie.py posts check --dir hub --release-meetings --confirm-release tok",
            "goalie posts check --dir hub --release-source teams --confirm-release tok",
            'python "C:\\work\\tools\\goalie\\goalie.py" posts check --dir hub --release-meetings --confirm-release=tok',
            "python tools/goalie/goalie.py posts --dir hub check --release-meetings --confirm-release tok",
            """bash -c 'python tools/goalie/goalie.py posts check --dir hub --release-meetings --confirm-release tok'""",
            'powershell -Command "python tools/goalie/goalie.py posts check --dir hub --release-source teams --confirm-release=tok"',
            "python tools/goalie/goalie.py posts check --dir hub --release-meetings --confirm-rel tok",
            "python tools/goalie/goalie.py posts check --dir hub --release-meetings --confirm-rel=tok",
        ):
            with self.subTest(denied=command):
                self.assertIn("人が実行", g0(command) or "")
        for command in (
            "python tools/goalie/goalie.py posts check --dir hub --release-meetings",
            "python tools/goalie/goalie.py posts check --dir hub --release-source teams",
            "python tools/goalie/goalie.py posts check --dir hub --reconcile-source teams --confirm-reconcile tok",
            "python tools/goalie/goalie.py posts check --dir hub --reconcile-source teams --confirm-rec tok",
            "echo goalie posts check --confirm-release tok",
            'grep --confirm-release tools/goalie/README.md',
            'python tools/goalie/goalie.py work add --dir hub "posts check --confirm-release"',
        ):
            with self.subTest(allowed=command):
                self.assertIsNone(g0(command))

    def test_goalie_install_is_denied_by_working_folder(self):
        folder = self.ws / "tools/goalie"
        self.assertIn("人が実行", discipline.g0(self.state, folder, "bash", {"command": "python install.py"}) or "")
        self.assertIsNone(discipline.g0(self.state, folder.with_name("other"), "bash", {"command": "python install.py"}))

    def test_finish_report_is_checked_like_finish_and_other_reports_are_not(self):
        import report_ticket

        finish = report_ticket.issue(self.box, self.job, "finish", body="body")
        dispatch = report_ticket.issue(self.box, self.job, "dispatch", body="body")
        report_ticket.answer_file(self.box, self.job, finish).parent.mkdir(parents=True, exist_ok=True)

        def pre(ticket):
            command = f'"{sys.executable}" "{Path(runner.__file__)}" report --dir "{self.ws}" --ticket {ticket}'
            return discipline.run_hook("pre", "copilot", self.state, self.payload(toolName="bash", toolArgs={"command": command}))

        report_ticket.answer_file(self.box, self.job, finish).write_text("OK\n直しました\n", encoding="utf-8")
        denied = pre(finish)
        self.assertIn("deny", denied)
        self.assertIn("E1", denied)
        self.assertFalse(pre(dispatch))
        # 失敗の報告は成功の確認をしない（ナレッジ行の欠けだけで止めない）。
        report_ticket.answer_file(self.box, self.job, finish).write_text("FAILED\nできなかった\nナレッジ: 記録なし\n", encoding="utf-8")
        self.assertNotIn("T2", pre(finish) or "")

    def test_ack_allowlist_requires_exact_cli_and_no_chaining(self):
        cmd = f'"{sys.executable}" "{Path(goalie.__file__)}" policy ack record-none --reason "新しい知見がないため記録なし"'
        self.assertTrue(goalie.policy_ack_command(cmd, self.ws))
        self.assertFalse(goalie.policy_ack_command(cmd + " & git push", self.ws))
        self.assertFalse(goalie.policy_ack_command(cmd.replace(str(Path(goalie.__file__)), str(self.dest / "goalie.py")), self.ws))


if __name__ == "__main__":
    unittest.main()
