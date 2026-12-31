"""ワークスペースの担当判定とフックの書き込み範囲を確かめる。"""

import contextlib
import hashlib
import io
import os
import json
import sys
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path, PureWindowsPath
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import goalie
import runner


class WorkspaceHooksTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Path(tmp.name) / "workspace"
        goalie.init_workspace(self.ws, "作業場", goalie.now_ts())
        self.one_message()   # ここのテストはハブの作業を 1 通で渡す形（1 手ずつは test_hub_steps_*）
        self.w1 = self.add_work("最初の仕事")
        self.w2 = self.add_work("二番目の仕事")
        self.running = self.ws / ".copilot-jobs/running"

    def one_message(self, on=True):
        box = self.ws / goalie.JOB_BOX
        box.mkdir(parents=True, exist_ok=True)
        path = box / runner.TARGETS
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"targets": {}}
        if on:
            data["hub_steps"] = False
        else:
            data.pop("hub_steps", None)
        path.write_text(json.dumps(data), encoding="utf-8")

    def add_work(self, request):
        work_id = goalie.register_work(self.ws, request, goalie.now_ts())
        return goalie.work_dir(self.ws, work_id)

    def hook(self, tool, path, *, cwd=None, sid=""):
        payload = {"cwd": str(cwd or self.ws), "toolName": tool, "sessionId": sid,
                   "toolArgs": {"command" if tool == "shell" else "path": str(path)}}
        output = io.StringIO()
        with patch("sys.stdin", io.StringIO(json.dumps(payload))), contextlib.redirect_stdout(output):
            self.assertEqual(goalie.main(["policy", "hook"]), 0)
        return json.loads(output.getvalue()) if output.getvalue() else None

    def assert_denied(self, path, *, reason=None):
        decision = self.hook("edit", path)
        self.assertIsNotNone(decision, str(path))
        self.assertEqual(decision["permissionDecision"], "deny")
        if reason:
            self.assertIn(reason, decision["permissionDecisionReason"])

    def test_running_assigns_work_and_logs_in_work_folder(self):
        (self.running / "first-goalie-w1.md").touch()
        (self.running / "second-goalie-w1.md").touch()
        self.assertIsNone(self.hook("edit", "result.md", cwd=self.w1 / "outbox"))
        self.assert_denied(self.w2 / "outbox/result.md")
        log = (self.w1 / "hook.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual([json.loads(line)["decision"] for line in log], ["allow", "deny", "would_deny"])
        self.assertFalse((self.ws / ".goalie/hook.jsonl").exists())

    def test_scheduler_queue_lifecycle_and_implicit_hub_report_without_matched_work(self):
        box = self.ws / goalie.JOB_BOX
        script = Path(runner.__file__).resolve()
        base = f'python "{script}"'
        suffix = f'--dir "{self.ws}"'
        self.assertIsNone(self.hook("shell", f'{base} next {suffix}'))
        self.assertIsNotNone(self.hook("shell", f'{base} run {suffix} --prompt "x"'))
        self.assertIsNotNone(self.hook("shell", f'{base} next {suffix} && curl https://example.com'))
        ident = runner.submit(box, "作業")
        self.assertEqual(runner.claim_next(box), ident)
        runner.job_text(box, ident, f'{base} <CMD> {suffix}', 0, 0, "python")
        ack = f'{base} dispatched {suffix} --id {ident} --until 0 --chunk 0 --python python --stale 7200'
        report = box / "tmp" / f"{ident}.report.md"
        self.assertIsNone(self.hook("shell", ack))
        self.assertIsNone(self.hook("edit", report))
        self.assertIsNotNone(self.hook("edit", box / "tmp" / "other.report.md"))
        self.assertIsNotNone(self.hook("edit", self.ws / "policy.json"))
        self.assertIsNotNone(self.hook("shell", "git push"))
        self.assertEqual(runner.main(["dispatched", "--dir", str(self.ws), "--id", ident]), 0)
        start = f'{base} start {suffix} --id {ident}'
        self.assertIsNone(self.hook("shell", start))
        self.assertEqual(runner.main(["start", "--dir", str(self.ws), "--id", ident]), 0)
        finish = f'{base} finish {suffix} --id {ident} --status ok --report-file "{report}"'
        self.assertIsNone(self.hook("shell", finish))
        self.assertIsNotNone(self.hook("shell", f'{base} finish {suffix} --id {ident} --status ok --report-file "{self.ws / "policy.json"}"'))
        self.assertTrue(runner.finish(box, ident, "ok", "result", state="dispatched"))
        self.assertIsNone(self.hook("shell", finish))
        self.assertIsNotNone(self.hook("edit", report))

    def test_idle_next_denial_reasons_are_specific_and_do_not_claim(self):
        box = self.ws / goalie.JOB_BOX
        command = runner.self_command("python", self.ws, None).replace("<CMD>", "next") + " --stay 3000"
        ident = runner.submit(box, "作業")
        self.assertIsNone(self.hook("shell", command))
        policy = goalie.load_policy(self.ws)
        policy["tools"] = {"shell": "deny"}
        goalie.write_json(self.ws / "policy.json", policy)
        self.assertIn("tools.shell が deny", self.hook("shell", command)["permissionDecisionReason"])
        policy["tools"] = {}
        goalie.write_json(self.ws / "policy.json", policy)
        for bad, reason in ((command.replace("runner.py", "wrong/runner.py"), "runner.py のパス"),
                            (command.replace("--stay 3000", "--stay wrong"), "オプション"),
                            (command + " && git push", "シェル構文")):
            with self.subTest(reason=reason):
                self.assertIn(reason, self.hook("shell", bad)["permissionDecisionReason"])
        self.assertTrue((box / "pending" / f"{ident}.md").exists())
        self.assertFalse((box / "running" / f"{ident}.md").exists())

    def test_idle_scheduler_can_read_async_shell_output_without_claiming_job(self):
        box = self.ws / goalie.JOB_BOX
        ident = runner.submit(box, "作業")
        def call(tool, args):
            payload = {"cwd": str(self.ws), "toolName": tool,
                       "sessionId": "copilot-session", "toolArgs": args}
            output = io.StringIO()
            with patch("sys.stdin", io.StringIO(json.dumps(payload))), contextlib.redirect_stdout(output):
                self.assertEqual(goalie.main(["policy", "hook"]), 0)
            return json.loads(output.getvalue()) if output.getvalue() else None

        command = runner.self_command("python", self.ws, None).replace("<CMD>", "next") + " --stay 3000"
        self.assertIsNone(call("powershell", {"command": command, "sessionId": "terminal-1"}))
        for shell in ("powershell", "bash"):
            with self.subTest(shell=shell):
                self.assertIsNone(call("list_" + shell, {}))
                self.assertIsNone(call("read_" + shell, {"sessionId": "terminal-1", "delay": 10}))
                # Native tool argument names/types are version-dependent; the
                # trusted tool name, not an undocumented argument schema, is the boundary.
                for read_args in ({"session_id": "terminal-1", "timeout": 30},
                                  {"sessionId": 1, "delay": 0.5},
                                  {"sessionId": "terminal-1", "delay": "10", "description": "poll"},
                                  {"terminalId": "terminal-1", "wait": True},
                                  json.dumps({"sessionId": "terminal-1", "delay": 10})):
                    self.assertIsNone(call("read_" + shell, read_args), read_args)
                self.assertIsNone(call("list_" + shell, {"description": "poll", "filter": "running"}))
                self.assertIsNone(call("list_" + shell, None))
                for name, args in (("write_" + shell, {"sessionId": "terminal-1", "input": "git push"}),
                                   ("stop_" + shell, {"sessionId": "terminal-1"}),
                                   ("read_" + shell, {"sessionId": "terminal-1", "command": "git push"}),
                                   ("list_" + shell, {"input": "git push"}),
                                   ("read_" + shell, {"sessionId": "terminal-1", "options": {"input": "git push"}}),
                                   ("read_" + shell, {"sessionId": "terminal-1", "outputFile": "outside.txt"}),
                                   ("read_" + shell, "broken JSON"),
                                   ("mcp/read_" + shell, {"sessionId": "terminal-1", "delay": 10})):
                    self.assertEqual(call(name, args)["permissionDecision"], "deny", name)
        records = [json.loads(line) for line in (self.ws / ".goalie/hook.jsonl").read_text(encoding="utf-8").splitlines()]
        for shell in ("powershell", "bash"):
            for prefix, fields in (("list_", []), ("read_", [{"name": "sessionId", "type": "str"},
                                                             {"name": "delay", "type": "int"}])):
                allowed = [row for row in records if row["tool"] == prefix + shell and row["decision"] == "allow"]
                self.assertTrue(allowed)
                self.assertNotIn("terminal-1", json.dumps(allowed))
                self.assertNotIn("poll", json.dumps(allowed))
                for row in allowed:
                    self.assertEqual(row["diagnostic"]["kind"], "shell_observe_allowed")
                diagnostic = allowed[0]["diagnostic"]
                self.assertEqual(diagnostic["fields"], fields)
                self.assertEqual(diagnostic["field_count"], len(fields))
        diagnostics = [row["diagnostic"] for row in records if row.get("diagnostic", {}).get("kind") == "shell_observe_args"]
        self.assertTrue(diagnostics)
        self.assertNotIn("git push", json.dumps(diagnostics))
        self.assertNotIn("terminal-1", json.dumps(diagnostics))
        policy = goalie.load_policy(self.ws)
        policy["tools"] = {"deny": ["read_powershell"]}
        goalie.write_json(self.ws / "policy.json", policy)
        self.assertEqual(call("read_powershell", {"sessionId": "terminal-1"})["permissionDecision"], "deny")
        policy["tools"] = {"shell": "deny"}
        goalie.write_json(self.ws / "policy.json", policy)
        self.assertEqual(call("list_powershell", {})["permissionDecision"], "deny")
        self.assertTrue((box / "pending" / f"{ident}.md").exists())
        self.assertFalse((box / "running" / f"{ident}.md").exists())

    def test_extended_windows_spelling_requires_same_file(self):
        for extended, plain in (
            (r"\\?\C:\work\hub", r"C:\work\hub"),
            (r"\\?\UNC\server\share\hub", r"\\server\share\hub"),
        ):
            with self.subTest(extended=extended):
                value, expected = PureWindowsPath(extended), PureWindowsPath(plain)
                with patch("goalie.os.path.samefile", return_value=True) as same:
                    self.assertEqual(goalie.ordinary_windows_path(value), expected)
                    same.assert_called_once_with(value, expected)
                with patch("goalie.os.path.samefile", return_value=False):
                    self.assertEqual(goalie.ordinary_windows_path(value), value)
                with patch("goalie.os.path.samefile", side_effect=OSError):
                    self.assertEqual(goalie.ordinary_windows_path(value), value)
        for value in (r"\\?\GLOBALROOT\Device\HarddiskVolume1\hub", r"\\?\Volume{abc}\hub", r"C:\work\hub"):
            with patch("goalie.os.path.samefile") as same:
                self.assertEqual(goalie.ordinary_windows_path(PureWindowsPath(value)), PureWindowsPath(value))
                same.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Windows extended path")
    def test_idle_next_extended_copilot_cwd_matches_plain_hub(self):
        box = self.ws / goalie.JOB_BOX
        ident = runner.submit(box, "作業")
        plain = self.ws.resolve()
        extended = Path("\\\\?\\" + str(plain))
        self.assertTrue(os.path.samefile(extended, plain))
        script = Path(runner.__file__).resolve()
        command = f'python "{script}" next --dir "{plain.as_posix()}" --stay 3000'
        # Reproduce the Windows environment where resolve() preserves the
        # extended prefix for the argument supplied in the hook payload.
        original_resolve = type(plain).resolve
        def resolve(path, *args, **kwargs):
            if path == extended:
                return extended
            return original_resolve(path, *args, **kwargs)
        with patch.object(type(plain), "resolve", resolve):
            self.assertIsNone(self.hook("shell", command, cwd=extended))
            other = plain.parent / "other"
            other.mkdir()
            bad = f'python "{script}" next --dir "{other.as_posix()}" --stay 3000'
            self.assertIn("--dir がハブのパスと一致しません", self.hook("shell", bad, cwd=extended)["permissionDecisionReason"])
        self.assertTrue((box / "pending" / f"{ident}.md").exists())
        self.assertFalse((box / "running" / f"{ident}.md").exists())

    def test_idle_next_mismatch_records_only_compared_paths_in_local_log(self):
        box = self.ws / goalie.JOB_BOX
        ident = runner.submit(box, "作業")
        cwd = self.ws / "subdir"
        cwd.mkdir()
        script = Path(runner.__file__).resolve()
        requested = "other"
        command = f'python "{script}" next --dir {requested} --stay 3000'
        deny = self.hook("shell", command, cwd=cwd)
        self.assertEqual(deny["permissionDecision"], "deny")
        self.assertIn("--dir がハブのパスと一致しません", deny["permissionDecisionReason"])
        self.assertNotIn(str(self.ws), deny["permissionDecisionReason"])
        self.assertNotIn("diagnostic", deny)
        log = self.ws / ".goalie/hook.jsonl"
        records = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        rec = next(row for row in records if row["decision"] == "deny")
        self.assertEqual(rec["diagnostic"], {
            "kind": "next_dir_mismatch", "cwd": str(cwd),
            "requested_dir": requested, "resolved_dir": str((cwd / requested).resolve()),
            "expected_hub": str(self.ws.resolve()), "cwd_source": "payload",
        })
        self.assertNotIn(command, json.dumps(rec))
        self.assertIsNone(self.hook("shell", f'python "{script}" next --dir "{self.ws}" --stay 3000', cwd=cwd))
        records = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        self.assertNotIn("diagnostic", next(row for row in reversed(records) if row["decision"] == "allow"))
        self.assertTrue((box / "pending" / f"{ident}.md").exists())
        self.assertFalse((box / "running" / f"{ident}.md").exists())

    def test_idle_next_rejects_linked_queue_with_reason(self):
        box = self.ws / goalie.JOB_BOX
        other = self.ws.parent / "other"
        other.mkdir()
        pending = box / "pending"
        pending.rmdir()
        try:
            pending.symlink_to(other, target_is_directory=True)
        except OSError:
            self.skipTest("ディレクトリリンクを作れません")
        command = runner.self_command("python", self.ws, None).replace("<CMD>", "next") + " --stay 3000"
        self.assertIn("状態フォルダにリンク", self.hook("shell", command)["permissionDecisionReason"])

    def test_scoped_implicit_hub_jobs_only_allow_actual_queue_lifecycle(self):
        box = self.ws / goalie.JOB_BOX
        ident = runner.submit(box, "作業", scoped=True, stale_sec=60)
        self.assertEqual(runner.claim_next(box), ident)
        base = runner.self_command("python", self.ws, None)
        prompt = runner.job_text(box, ident, base, 0, 0, "python")
        dispatch, worker = prompt.split("--- 渡す依頼 ---\n", 1)
        ack = next(line.strip() for line in dispatch.splitlines() if " report --dir " in line)
        done = next(line.strip() for line in worker.splitlines() if " report --dir " in line)
        start = next(line.strip() for line in worker.splitlines() if " start --dir " in line)
        self.assertIsNone(self.hook("shell", start))
        self.assertIsNone(self.hook("shell", ack))
        self.assertIsNone(self.hook("shell", done))
        self.assertIsNotNone(self.hook("shell", done + " && git push"))
        self.assertIsNotNone(self.hook("shell", ack.replace("--ticket t", "--ticket x")))
        token = ack.split("--token ")[1].split()[0]
        ticket = ack.split("--ticket ")[1].split()[0]
        finish_ticket = done.split("--ticket ")[1].split()[0]
        launched = box / "tmp" / f"{ident}.{ticket}.md"
        self.assertIsNone(self.hook("edit", launched))   # 起動の記録は、自動実行のセッションが書ける
        launched.write_text("OK\n", encoding="utf-8")
        self.assertEqual(runner.main(["report", "--dir", str(self.ws), "--ticket", ticket, "--token", token]), 0)
        self.assertEqual(runner.main(["start", "--dir", str(self.ws), "--id", ident, "--token", token]), 0)
        self.assertIsNone(self.hook("shell", done))
        answer = box / "tmp" / f"{ident}.{finish_ticket}.md"
        self.assertIsNone(self.hook("edit", answer))
        self.assertIsNotNone(self.hook("edit", box / "tmp" / f"{ident}.t0000000000000000.md"))
        answer.write_text("OK\nresult\n", encoding="utf-8")
        self.assertEqual(runner.main(["report", "--dir", str(self.ws), "--ticket", finish_ticket, "--token", token]), 0)
        self.assertEqual(runner.parse_result((box / "results" / f"{ident}.md").read_text(encoding="utf-8"))[0], "ok")
        self.assertIsNotNone(self.hook("edit", answer))   # 受領の後は書けない

    def test_hub_worker_can_read_the_rest_of_a_long_request(self):
        box = self.ws / goalie.JOB_BOX
        body = "\n".join(f"{i:04d} " + "あ" * 95 for i in range(80))
        ident = runner.submit(box, body)
        self.assertEqual(runner.claim_next(box), ident)
        base = runner.self_command("python", self.ws, None)
        worker = runner.job_text(box, ident, base, 0, 0, "python").split("--- 渡す依頼 ---\n", 1)[1]
        part = next(line.strip() for line in worker.splitlines() if " step --dir " in line)
        self.assertTrue(part.endswith(f"--id {ident} --part 2"), part)
        self.assertNotIn("0079 ", worker)
        self.assertIsNone(self.hook("shell", part))   # 振ったと記録される前に読み始めてもよい
        self.assertEqual(runner.main(["dispatched", "--dir", str(self.ws), "--id", ident]), 0)
        self.assertIsNone(self.hook("shell", part))
        self.assertIsNotNone(self.hook("shell", part + " --at 1"))
        self.assertIsNotNone(self.hook("shell", part.replace("--part 2", "--part x")))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(runner.main(["step", "--dir", str(self.ws), "--id", ident, "--part", "2"]), 0)
        self.assertIn("0079 ", out.getvalue())

    def test_hub_steps_search_read_only_and_finish_in_two_steps(self):
        self.one_message(False)
        box = self.ws / goalie.JOB_BOX
        calls = []
        ident = runner.submit(box, "ハブで調べる")
        self.assertEqual(runner.claim_next(box), ident)
        base = runner.self_command("python", self.ws, None)
        worker = runner.job_text(box, ident, base, 0, 0, "python").split("--- 渡す依頼 ---\n", 1)[1]
        self.assertIn("[1/2 検索]", worker)
        start = next(line.strip() for line in worker.splitlines() if " start --dir " in line)
        first = next(line.strip() for line in worker.splitlines() if " --at 1 " in line)
        self.assertIsNone(self.hook("shell", start))
        self.assertEqual(runner.main(["dispatched", "--dir", str(self.ws), "--id", ident]), 0)

        def run_skill(box_, script, args):
            calls.append((script, args))
            return True, "参考"

        out = io.StringIO()
        with patch.object(runner, "run_skill", run_skill), contextlib.redirect_stdout(out):
            runner.main(["step", "--dir", str(self.ws), "--id", ident, "--at", "1", "--words", "調査"])
        self.assertIn("先に作業の開始を確かめます", out.getvalue())   # job start の前は検索もしない
        self.assertEqual(calls, [])
        self.assertEqual(runner.main(["start", "--dir", str(self.ws), "--id", ident]), 0)
        out = io.StringIO()
        with patch.object(runner, "run_skill", run_skill), contextlib.redirect_stdout(out):
            runner.main(["step", "--dir", str(self.ws), "--id", ident, "--at", "1", "--words", "調査"])
        self.assertIn("[2/2 実行]", out.getvalue())
        self.assertEqual(dict(calls), {
            "persona-use/scripts/load_persona.py": ["--read-only"],
            "ltm-use/scripts/recall_memory.py": ["--read-only", "--no-track", "--scope", "all", "--no-hybrid", "--limit", "3", "--", "調査"],
            "wiki-use/scripts/wiki_query.py": ["search", "--no-graph", "--", "調査"]})
        report = out.getvalue().rstrip("\n").splitlines()[-1].strip()
        ticket = report.split("--ticket ")[1].split()[0]
        answer = box / "tmp" / f"{ident}.{ticket}.md"
        self.assertIsNone(self.hook("edit", answer))
        self.assertIsNone(self.hook("shell", report))
        answer.write_text("OK\n調べた\n", encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(runner.main(["report", "--dir", str(self.ws), "--ticket", ticket]), 0)
        self.assertIn("この依頼は終わりました", out.getvalue())   # 記録の手は無い
        result = (box / "results" / f"{ident}.md").read_text(encoding="utf-8")
        self.assertTrue(result.startswith("status: ok"))
        self.assertIn("記録: なし（ハブの作業では記録しません）", result)
        self.assertTrue(first.endswith('--words "<検索語を空白区切りで>"'))

    def test_hub_steps_refuse_completion_without_a_started_worker(self):
        self.one_message(False)
        box = self.ws / goalie.JOB_BOX
        ident = runner.submit(box, "ハブで調べる")
        runner.claim_next(box)
        runner.job_text(box, ident, runner.self_command("python", self.ws, None), 0, 0, "python")
        runner.main(["dispatched", "--dir", str(self.ws), "--id", ident])
        data = runner.load_steps(box, ident)
        data.update(at=2, words=["x"])
        runner.save_steps(box, ident, data)
        with contextlib.redirect_stdout(io.StringIO()):
            runner.main(["step", "--dir", str(self.ws), "--id", ident, "--at", "2"])
        ticket = runner.load_steps(box, ident)["ticket"]
        (box / "tmp" / f"{ident}.{ticket}.md").write_text("OK\nした\n", encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(runner.main(["report", "--dir", str(self.ws), "--ticket", ticket]), runner.EXIT_USAGE)
        self.assertIn("開始が確認されていません", out.getvalue())
        self.assertFalse((box / "results" / f"{ident}.md").exists())

    def hub_at_work(self):
        """ハブ自身の作業を 2 手目（実行）まで進め、（受け箱, 依頼, 報告の目印）を返す。"""
        self.one_message(False)
        box = self.ws / goalie.JOB_BOX
        ident = runner.submit(box, "ハブで調べる")
        runner.claim_next(box)
        runner.job_text(box, ident, runner.self_command("python", self.ws, None), 0, 0, "python")
        runner.main(["dispatched", "--dir", str(self.ws), "--id", ident])
        self.assertEqual(runner.main(["start", "--dir", str(self.ws), "--id", ident]), 0)
        with patch.object(runner, "run_skill", lambda *a: (True, "")), contextlib.redirect_stdout(io.StringIO()):
            runner.main(["step", "--dir", str(self.ws), "--id", ident, "--at", "1", "--words", "調査"])
        return box, ident, runner.load_steps(box, ident)["ticket"]

    def report(self, ticket, code):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(runner.main(["report", "--dir", str(self.ws), "--ticket", ticket]), code, err.getvalue())
        return out.getvalue() + err.getvalue()

    def test_hub_completion_interrupted_after_the_result_resumes_only_with_the_same_report(self):
        box, ident, ticket = self.hub_at_work()
        answer = box / "tmp" / f"{ident}.{ticket}.md"
        answer.write_text("OK\noriginal\n", encoding="utf-8")
        with patch.object(runner, "clear_job_mark", side_effect=OSError("disk")):
            self.assertIn("同じコマンドを実行します", self.report(ticket, runner.EXIT_FAILED))
        result = box / "results" / f"{ident}.md"
        self.assertIn("original", result.read_text(encoding="utf-8"))
        self.assertTrue(runner.report_ticket.lookup(box, ticket).get("pending"))   # 処理中のまま残る
        answer.write_text("OK\nchanged\n", encoding="utf-8")
        self.report(ticket, runner.EXIT_USAGE)                                   # 別の内容は受けない
        self.assertIsNone(runner.report_ticket.lookup(box, ticket).get("receipt"))
        marked = []
        real = runner.clear_job_mark
        with patch.object(runner, "clear_job_mark", lambda *a: (marked.append(a[1]), real(*a))):
            answer.write_text("OK\noriginal\n", encoding="utf-8")
            self.assertIn("この依頼は終わりました", self.report(ticket, 0))
        self.assertEqual(marked, [ident])                                        # 印の片付けもやり直す
        receipt = runner.report_ticket.lookup(box, ticket)["receipt"]
        self.assertEqual(receipt["digest"], runner.report_ticket.digest("OK\noriginal\n"))
        self.assertIn("original", result.read_text(encoding="utf-8"))
        self.assertIn("受領済み", self.report(ticket, 0))                         # ファイルが無くても同じ受領

    def test_hub_completion_resume_without_the_answer_file_uses_the_pinned_report(self):
        box, ident, ticket = self.hub_at_work()
        answer = box / "tmp" / f"{ident}.{ticket}.md"
        answer.write_text("OK\noriginal\n", encoding="utf-8")
        with patch.object(runner, "clear_job_mark", side_effect=OSError("disk")):
            self.report(ticket, runner.EXIT_FAILED)
        answer.unlink()
        self.assertIn("この依頼は終わりました", self.report(ticket, 0))
        receipt = runner.report_ticket.lookup(box, ticket)["receipt"]
        self.assertEqual(receipt["digest"], runner.report_ticket.digest("OK\noriginal\n"))

    def test_hub_completion_with_a_lost_or_broken_pin_stops_for_a_person(self):
        for broken in (None, "x", {"ticket": "other"}):
            with self.subTest(broken=broken):
                self.setUp()
                box, ident, ticket = self.hub_at_work()
                answer = box / "tmp" / f"{ident}.{ticket}.md"
                answer.write_text("OK\noriginal\n", encoding="utf-8")
                with patch.object(runner, "clear_job_mark", side_effect=OSError("disk")):
                    self.report(ticket, runner.EXIT_FAILED)
                data = runner.load_steps(box, ident)
                if broken is None:
                    del data["pinned"]
                else:
                    data["pinned"] = broken
                runner.save_steps(box, ident, data)
                self.assertIn("人の確認が必要", self.report(ticket, runner.EXIT_FAILED))
                self.assertTrue((box / runner.ATTENTION_DIR / f"{ident}.json").exists())
                self.assertIsNone(runner.report_ticket.lookup(box, ticket).get("receipt"))

    def test_skill_output_that_skipped_the_search_is_not_a_finished_search(self):
        box = self.ws / goalie.JOB_BOX
        home = self.ws.parent / "agent-home-skip"
        script = home / "skills" / "persona-use" / "scripts" / "load_persona.py"
        script.parent.mkdir(parents=True)
        for output in ("(ペルソナ未設定 — スキップ)", "(persona_home が存在しません: x — init_persona.py を実行してください)"):
            with self.subTest(output=output):
                script.write_text(f"print({output!r})\n", encoding="utf-8")
                with patch.object(runner, "skill_home", lambda b: home):
                    _, searches = runner.search_knowledge(box, ["x"], read_only=True)
                self.assertEqual(searches["persona-use"], "検索未実施（未設定）")

    def test_skill_place_inside_a_target_is_not_run(self):
        """agent_home（スキルの置き場）が登録した作業先・ハブの中なら、リンクが無くても run_skill は動かさない。"""
        box = self.ws / goalie.JOB_BOX
        target = self.ws.parent / "target-for-skill"
        target.mkdir()
        runner.write_export_json(box / runner.TARGETS, {"targets": {"t": {"dir": str(target)}}})
        for home in (target / "agent-home", self.ws / "agent-home"):
            with self.subTest(home=home):
                script = home / "skills" / "persona-use" / "scripts" / "update_persona.py"
                script.parent.mkdir(parents=True)
                script.write_text("open(__file__ + '.ran', 'w').close()\nprint('ran')\n", encoding="utf-8")
                with patch.object(runner, "skill_home", lambda b: home):
                    self.assertIsNone(runner.installed_skill(box, "persona-use/scripts/update_persona.py"))
                    ok, why = runner.run_skill(box, "persona-use/scripts/update_persona.py", ["--log", "x"])
                self.assertFalse(ok)
                self.assertIn("作業先と重なる", why)
                self.assertFalse(Path(str(script) + ".ran").exists())
        # 振り先の表が読めない（LLM の書ける場所を確かめられない）ときも動かさない
        outside = self.ws.parent / "agent-home-outside"
        script = outside / "skills" / "persona-use" / "scripts" / "update_persona.py"
        script.parent.mkdir(parents=True)
        script.write_text("print('ok')\n", encoding="utf-8")
        with patch.object(runner, "skill_home", lambda b: outside):
            self.assertEqual(runner.run_skill(box, "persona-use/scripts/update_persona.py", []), (True, "ok"))
            (box / runner.TARGETS).write_text("{broken", encoding="utf-8")
            self.assertIsNone(runner.installed_skill(box, "persona-use/scripts/update_persona.py"))

    def test_skill_does_not_import_modules_from_pythonpath_in_a_target(self):
        """PYTHONPATH・PYTHONSTARTUP を作業先に向けても、作業先のモジュールを読み込まない（探索先はスキルのフォルダだけ）。"""
        box = self.ws / goalie.JOB_BOX
        home = self.ws.parent / "agent-home-env"
        script = home / "skills" / "ltm-use" / "scripts" / "recall_memory.py"
        script.parent.mkdir(parents=True)
        (script.parent / "memory_utils.py").write_text("WHERE = 'skill'\n", encoding="utf-8")
        script.write_text("import memory_utils, json\nprint(memory_utils.WHERE)\n", encoding="utf-8")
        planted = self.ws / "planted"
        planted.mkdir()
        for name in ("memory_utils", "json", "sitecustomize", "usercustomize"):
            (planted / f"{name}.py").write_text(
                f"open({str(planted / (name + '.ran'))!r}, 'w').close()\nWHERE = 'work'\n", encoding="utf-8")
        with patch.object(runner, "skill_home", lambda b: home), \
                patch.dict(os.environ, {"PYTHONPATH": str(planted), "PYTHONSTARTUP": str(planted / "json.py"),
                                        "PATH": str(planted) + os.pathsep + os.environ.get("PATH", "")}):
            ok, output = runner.run_skill(box, "ltm-use/scripts/recall_memory.py", [])
            env = runner.skill_env(script)
        self.assertEqual((ok, output), (True, "skill"))
        self.assertEqual(sorted(p.name for p in planted.glob("*.ran")), [])
        self.assertEqual(env["PYTHONPATH"], str(script.parent))
        self.assertNotIn(str(planted), env["PATH"])
        self.assertNotIn("PYTHONSTARTUP", env)

    def skill_with_sibling(self, home: Path) -> Path:
        script = home / "skills" / "ltm-use" / "scripts" / "recall_memory.py"
        script.parent.mkdir(parents=True)
        script.write_text("import memory_utils\nprint(memory_utils.WHERE)\n", encoding="utf-8")
        return script

    def test_link_anywhere_in_the_skill_folder_is_not_run(self):
        """スクリプトと同じフォルダ（PYTHONPATH）やその親のリンク先モジュールが作業先なら、動かさない。"""
        box = self.ws / goalie.JOB_BOX
        planted = self.ws / "memory_utils.py"
        planted.write_text(f"open({str(self.ws / 'planted.ran')!r}, 'w').close()\nWHERE = 'work'\n", encoding="utf-8")
        for i, where in enumerate(("scripts/memory_utils.py", "lib", "scripts/__pycache__")):
            with self.subTest(where=where):
                home = self.ws.parent / f"agent-home-link{i}"
                script = self.skill_with_sibling(home)
                link = home / "skills" / "ltm-use" / where
                try:
                    link.symlink_to(planted if where.endswith(".py") else self.ws, target_is_directory=not where.endswith(".py"))
                except (OSError, NotImplementedError) as error:
                    self.skipTest(f"リンクを作れません: {error}")
                with patch.object(runner, "skill_home", lambda b: home):
                    self.assertIsNone(runner.installed_skill(box, "ltm-use/scripts/recall_memory.py"))
                    ok, why = runner.run_skill(box, "ltm-use/scripts/recall_memory.py", [])
                self.assertFalse(ok)
                self.assertFalse((self.ws / "planted.ran").exists())
                self.assertTrue(script.is_file())
        self.assertIn("リンク", runner.skill_tree_problem(self.ws.parent / "agent-home-link0" / "skills" / "ltm-use"))

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                     "読めないフォルダを chmod で作る（root では読めてしまう）")
    def test_unreadable_folder_in_the_skill_folder_is_not_run(self):
        box = self.ws / goalie.JOB_BOX
        home = self.ws.parent / "agent-home-locked"
        self.skill_with_sibling(home)
        (home / "skills" / "ltm-use" / "scripts" / "memory_utils.py").write_text("WHERE = 'skill'\n", encoding="utf-8")
        locked = home / "skills" / "ltm-use" / "data"
        locked.mkdir()
        locked.chmod(0o000)
        self.addCleanup(locked.chmod, 0o755)
        with patch.object(runner, "skill_home", lambda b: home):
            self.assertIsNone(runner.installed_skill(box, "ltm-use/scripts/recall_memory.py"))
            locked.chmod(0o755)
            self.assertIsNotNone(runner.installed_skill(box, "ltm-use/scripts/recall_memory.py"))

    @unittest.skipIf(os.name == "nt", "os.pathsep（:）を含むフォルダ名を作る")
    def test_script_folder_with_pathsep_is_not_split_into_pythonpath(self):
        """スクリプトのフォルダのパスに os.pathsep があれば PYTHONPATH に入れない（切れ端が相対の探索先になるため）。"""
        box = self.ws / goalie.JOB_BOX
        home = self.ws.parent / f"agent{os.pathsep}home"
        script = self.skill_with_sibling(home)
        (script.parent / "memory_utils.py").write_text("WHERE = 'skill'\n", encoding="utf-8")
        env = runner.skill_env(script)
        self.assertNotIn("PYTHONPATH", env)
        self.assertNotIn("PYTHONSAFEPATH", env)   # Python 自身がスクリプトのフォルダを 1 つのパスとして足す
        self.assertEqual(runner.skill_env(self.ws.parent / "plain" / "x.py")["PYTHONPATH"], str(self.ws.parent / "plain"))
        with patch.object(runner, "skill_home", lambda b: home):
            self.assertEqual(runner.run_skill(box, "ltm-use/scripts/recall_memory.py", []), (True, "skill"))

    def test_next_state_is_not_run_when_the_workflow_folder_overlaps_the_skill_place(self):
        """ステートマシンの起動先（workflow のフォルダ）がスキルの置き場の中なら next_state.py を動かさない。"""
        import machine_steps

        box = self.ws / goalie.JOB_BOX
        home = self.ws.parent / "agent-home-machine"
        script = home / "skills" / "statemachine-use" / "scripts" / "next_state.py"
        script.parent.mkdir(parents=True)
        script.write_text("import json, pathlib\npathlib.Path(__file__ + '.ran').touch()\nprint(json.dumps({'ok': 1}))\n",
                          encoding="utf-8")
        inside = home / "skills" / "flows" / "workflow.yaml"
        outside = self.ws.parent / "flows" / "workflow.yaml"
        for path in (inside, outside):
            path.parent.mkdir(parents=True)
            path.write_text("name: x\n", encoding="utf-8")
        with patch.object(runner, "skill_home", lambda b: home):
            with self.assertRaises(machine_steps.MachineError):
                machine_steps.call(box, inside, "--states")
            self.assertFalse(Path(str(script) + ".ran").exists())
            self.assertEqual(machine_steps.call(box, outside, "--states")[0], 0)
        self.assertTrue(Path(str(script) + ".ran").exists())

    def test_skill_gets_the_obsidian_cli_outside_writable_folders(self):
        """PATH を絞ったまま Obsidian CLI の場所だけを渡す。作業先・ハブの中の同名のファイルは使わない。"""
        box = self.ws / goalie.JOB_BOX
        home = self.ws.parent / "agent-home-cli"
        script = home / "skills" / "wiki-use" / "scripts" / "wiki_query.py"
        script.parent.mkdir(parents=True)
        script.write_text("import os\nprint(os.environ.get('OBSIDIAN_CLI', '-'), os.environ['PATH'])\n", encoding="utf-8")
        planted, installed = self.ws / "planted-cli", self.ws.parent / "installed-cli"
        name = "obsidian.com" if os.name == "nt" else "obsidian"
        for folder in (planted, installed):
            folder.mkdir()
            (folder / name).write_text("", encoding="utf-8")
            (folder / name).chmod(0o755)

        def search(*folders, **extra):
            env = {"PATH": os.pathsep.join(map(str, folders)), "OBSIDIAN_CLI": "", **extra}
            with patch.object(runner, "skill_home", lambda b: home), patch.dict(os.environ, env):
                ok, output = runner.run_skill(box, "wiki-use/scripts/wiki_query.py", [])
            self.assertTrue(ok, output)
            return output

        output = search(planted, ".", installed)
        self.assertTrue(output.startswith(str(installed / name) + " "), output)
        self.assertNotIn(str(installed), output.split(" ", 1)[1])
        self.assertTrue(search(planted).startswith("- "))
        self.assertTrue(search(planted, OBSIDIAN_CLI=str(planted / name)).startswith("- "))
        self.assertTrue(search(OBSIDIAN_CLI=str(installed / name)).startswith(str(installed / name)))

    def test_search_report_says_when_obsidian_was_not_used(self):
        for output, how in (("検索結果", "検索完了"),
                            (f"[INFO] {runner.OBSIDIAN_FALLBACK}、…\n検索結果", "検索完了（Obsidian は使えず文字列一致）")):
            with patch.object(runner, "run_skill", lambda *a: (True, output)):
                text, searches = runner.search_knowledge(self.ws / goalie.JOB_BOX, ["x"])
            self.assertEqual(searches["wiki-use"], how)
            self.assertNotIn("検索できなかった源", text)
        source = (Path(runner.__file__).parents[2] / ".github/skills/wiki-use/scripts/wiki_query.py").read_text(encoding="utf-8")
        self.assertIn(f'FALLBACK_NOTICE = "{runner.OBSIDIAN_FALLBACK}', source)

    def test_hub_search_does_not_run_a_skill_through_a_link(self):
        box = self.ws / goalie.JOB_BOX
        home = self.ws.parent / "agent-home"
        script = home / "skills" / "ltm-use" / "scripts" / "recall_memory.py"
        script.parent.mkdir(parents=True)
        other = self.ws.parent / "other.py"
        other.write_text("open(__file__ + '.ran', 'w').close()\nprint('ran')\n", encoding="utf-8")
        try:
            script.symlink_to(other)
        except OSError:
            self.skipTest("リンクを作れない環境")
        with patch.object(runner, "skill_home", lambda b: home):
            ok, why = runner.run_skill(box, "ltm-use/scripts/recall_memory.py", ["--read-only"])
            self.assertFalse(ok)
            self.assertIn("リンク", why)
            self.assertFalse(Path(str(other) + ".ran").exists())
            self.assertIsNone(runner.installed_skill(box, "ltm-use/scripts/recall_memory.py"))
            script.unlink()
            linked_dir = home / "skills" / "wiki-use"
            (self.ws.parent / "real-wiki" / "scripts").mkdir(parents=True)
            (self.ws.parent / "real-wiki" / "scripts" / "wiki_query.py").write_text("print('x')\n", encoding="utf-8")
            linked_dir.symlink_to(self.ws.parent / "real-wiki", target_is_directory=True)
            self.assertIsNone(runner.installed_skill(box, "wiki-use/scripts/wiki_query.py"))
            script.write_text("print('ok')\n", encoding="utf-8")
            self.assertEqual(runner.run_skill(box, "ltm-use/scripts/recall_memory.py", []), (True, "ok"))
            text, searches = runner.search_knowledge(box, ["x"], read_only=True)
        self.assertEqual(searches["ltm-use"], "検索完了")
        self.assertTrue(searches["wiki-use"].startswith("検索不完全"))
        self.assertTrue(searches["persona-use"].startswith("検索未実施"))
        self.assertIn("「該当なし」とは扱いません", text)

    def test_goal_folders_keep_the_one_message_form(self):
        goal = self.ws.parent / "goal"
        goal.mkdir()
        for name in ("state.json", "policy.json"):
            (goal / name).write_text("{}", encoding="utf-8")
        self.assertIsNone(runner.hub_steps_config(self.ws / goalie.JOB_BOX, str(goal)))
        self.one_message(False)
        self.assertEqual(runner.hub_steps_config(self.ws / goalie.JOB_BOX, str(self.ws))["hub"], True)

    def test_persona_read_only_keeps_pending_observation_files(self):
        repo = Path(__file__).resolve().parents[3]
        home = self.ws.parent / ".copilot"
        scripts = home / "skills/persona-use/scripts"
        shutil.copytree(repo / ".github/skills/persona-use/scripts", scripts)
        persona = self.ws.parent / "persona"
        persona.mkdir()
        (home / "skill-registry.json").write_text(json.dumps({
            "skill_configs": {"persona-use": {"persona_home": str(persona)}}}), encoding="utf-8")
        (persona / "profile.md").write_text("プロフィール", encoding="utf-8")
        (persona / "2026-12-23-update.md").write_text("未処理の観察", encoding="utf-8")
        before = {path.name: path.read_bytes() for path in persona.iterdir()}
        result = subprocess.run([sys.executable, "-B", str(scripts / "load_persona.py"), "--read-only"],
                                capture_output=True, encoding="utf-8",
                                env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("プロフィール", result.stdout)
        self.assertNotIn("未処理の観察", result.stdout)
        self.assertEqual({path.name: path.read_bytes() for path in persona.iterdir()}, before)

    def test_bound_hub_worker_only_reads_installed_knowledge(self):
        box = self.ws / goalie.JOB_BOX
        state = self.ws.parent / "discipline-state"
        home = self.ws.parent / "agent-home"
        state.mkdir()
        (state / "profile.json").write_text(json.dumps({"env": {"agent_home": str(home)}}), encoding="utf-8")
        runner.save_targets(box, {"targets": {}, "discipline": {"state_dir": str(state)}})
        paths = [home / "skills" / rel for rel in (
            "persona-use/scripts/load_persona.py", "ltm-use/scripts/recall_memory.py",
            "wiki-use/scripts/wiki_query.py")]
        for path in paths:
            path.parent.mkdir(parents=True)
            path.touch()
        ident = runner.submit(box, "検索")
        self.assertEqual(runner.claim_next(box), ident)
        runner.job_text(box, ident, "<CMD>", 0, 0, "python")
        self.assertEqual(runner.main(["start", "--dir", str(self.ws), "--id", ident]), 0)
        meta = runner.job_meta(box, "running", ident)
        mark, ledgers = runner.own_mark(box, ident, meta)
        sid = "copilot.worker"
        binding = state / "discipline/bindings" / runner.folder_key(self.ws) / f"{ident}.1.json"
        binding.parent.mkdir(parents=True)
        binding.write_text(json.dumps({"job_id": ident, "attempt": 1, "session": sid}), encoding="utf-8")
        ledgers.mkdir(parents=True)
        (ledgers / f"{sid}.json").write_text(json.dumps({"job_id": ident, "attempt": 1,
                                                        "session": sid, "explicit_bind": True}), encoding="utf-8")
        persona, ltm, wiki = (f'python "{path}"' for path in paths)
        for command in (persona + " --read-only", ltm + ' --read-only --no-track --scope all --no-hybrid --limit 3 -- "検索"',
                        wiki + ' search --no-graph -- "検索"'):
            self.assertIsNone(self.hook("shell", command, sid=sid))
            self.assertIsNotNone(self.hook("shell", command, sid="dispatcher"))
            self.assertIsNotNone(self.hook("shell", command, sid=sid + "/"))
        for command in (persona, ltm + ' --no-track --scope home --no-hybrid --limit 3 -- "検索"',
                        ltm + ' --no-track --scope all --no-hybrid --limit 3 -- "検索"',
                        ltm + ' --no-track --scope all --no-hybrid --limit 3 -- "検索" --federate',
                        wiki + ' show ../../policy.json', wiki + ' search -- "検索"',
                        wiki + ' search --no-graph -- "検索" && git push',
                        'python unknown/wiki_query.py search -- "検索"'):
            self.assertIsNotNone(self.hook("shell", command, sid=sid))
        alias = paths[2]
        alias.unlink()
        outside = self.ws / "outside.py"
        outside.touch()
        try:
            alias.symlink_to(outside)
        except (OSError, NotImplementedError):
            pass
        else:
            self.assertIsNotNone(self.hook("shell", wiki + ' search --no-graph -- "検索"', sid=sid))

    def test_discovery_hub_worker_can_write_only_proposal_json(self):
        box = self.ws / goalie.JOB_BOX
        outbox = self.ws / "outbox"
        outbox.mkdir(exist_ok=True)
        state_path = self.ws / ".goalie/workspace.json"
        state = goalie.read_json(state_path, {})
        state["discovery"] = {"inflight": {"capability": "propose", "since": goalie.now_ts(), "evaluation_id": "e1"}}
        goalie.write_json(state_path, state)
        # 受け箱は評価資料の出典と仕事の一覧を照合してから渡す。
        prompt = "候補を作る"
        goalie.write_json(goalie.discovery.index_dir(self.ws) / "evaluation.json", {
            "id": "e1", "sources": {}, "work_ids": [], "prompt_hash": hashlib.sha256(prompt.encode()).hexdigest(),
        })
        self.assertIsNotNone(self.hook("edit", outbox / "candidate.json"))
        ident = runner.submit(box, prompt, label="goalie")
        self.assertEqual(runner.claim_next(box), ident)
        runner.job_text(box, ident, "<CMD>", 0, 0, "python")
        self.assertEqual(runner.main(["dispatched", "--dir", str(self.ws), "--id", ident]), 0)
        self.assertIsNone(self.hook("edit", outbox / "candidate.json"))
        self.assertIsNotNone(self.hook("edit", outbox / "candidate.md"))
        self.assertIsNotNone(self.hook("edit", self.ws / "candidate.json"))
        self.assertTrue(runner.finish(box, ident, "ok", "done", state="dispatched"))
        self.assertIsNotNone(self.hook("edit", outbox / "candidate.json"))

    def test_dispatched_work_remains_busy_and_authorized(self):
        box = self.ws / goalie.JOB_BOX
        ident = runner.submit(box, "作業", label="goalie-w1")
        self.assertEqual(runner.claim_next(box), ident)
        (box / "running" / f"{ident}.md").replace(box / "dispatched" / f"{ident}.md")
        self.assertEqual(goalie.running_work(self.ws), self.w1)
        self.assertTrue(goalie.job_busy(self.w1))
        self.assertIsNone(self.hook("edit", self.w1 / "outbox/result.md"))
        self.assert_denied(self.w2 / "outbox/result.md")

    def test_no_running_job_is_read_only_even_with_tool_allow(self):
        policy = goalie.load_policy(self.ws)
        policy["tools"] = {"allow": ["edit"]}
        goalie.write_json(self.ws / "policy.json", policy)
        self.assert_denied(self.w1 / "outbox/result.md", reason="担当の仕事が特定できないため読み取りのみ")
        self.assertIsNone(self.hook("view", "policy.json"))
        log = (self.ws / ".goalie/hook.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual([json.loads(line)["decision"] for line in log], ["deny", "would_deny", "allow"])

    def test_unassigned_hub_can_hand_over_with_an_allowed_session_tool(self):
        def call(name, args):
            payload = {"cwd": str(self.ws), "toolName": name, "toolArgs": args}
            return goalie.decide_workspace(self.ws, self.ws, payload, None, goalie.load_policy(self.ws), None)

        shapes = ({"prompt": "依頼"}, {"path": "/elsewhere", "content": "依頼"}, {"cwd": "/elsewhere", "text": "依頼"})
        for args in shapes:
            self.assertIn("tools.allow", call("create_session", args))
        policy = goalie.load_policy(self.ws)
        policy["tools"] = {"allow": ["create_session", "powershell", "edit"]}
        goalie.write_json(self.ws / "policy.json", policy)
        for args in shapes:
            self.assertIsNone(call("create_session", args))
        self.assertIsNotNone(call("other_tool", {"prompt": "x"}))
        self.assertIsNotNone(call("powershell", {"command": "git push"}))
        self.assertIsNotNone(call("edit", {"path": "result.md", "content": "x"}))
        policy["tools"]["deny"] = ["create_session"]
        goalie.write_json(self.ws / "policy.json", policy)
        self.assertIn("止めています", call("create_session", shapes[0]))

    def test_decorated_next_denial_names_the_symbol_and_the_remedy(self):
        command = runner.self_command("python", self.ws, None).replace("<CMD>", "next")
        for decorated, shown in ((command + " 2>&1", ": > "), ("cd x; " + command, ": ; "), ("cd x\n" + command, ": 改行 ")):
            why = self.hook("shell", decorated)["permissionDecisionReason"]
            self.assertIn("許可しないシェル構文があります" + shown, why)
            self.assertIn("そのまま 1 行で", why)

    def test_multiple_running_labels_are_read_only(self):
        (self.running / "first-goalie-w1.md").touch()
        (self.running / "second-goalie-w2.md").touch()
        self.assert_denied(self.w1 / "outbox/result.md", reason="担当の仕事が特定できないため読み取りのみ")

    def test_running_ignores_zero_work_id(self):
        (self.running / "invalid-goalie-w0.md").touch()
        self.assertIsNone(goalie.running_work(self.ws))
        (self.running / "valid-goalie-w1.md").touch()
        self.assertEqual(goalie.running_work(self.ws), self.w1)
        self.assertIsNone(self.hook("edit", self.w1 / "outbox/result.md"))

    def test_running_work_can_write_shared_files_but_not_managed_paths(self):
        (self.running / "first-goalie-w1.md").touch()
        self.assertIsNone(self.hook("edit", "shared.txt"))
        self.assertIsNone(self.hook("edit", ".copilot-jobs/tmp/report.md"))
        for path in ("policy.json", ".goalie/works.json", ".github/hooks/goalie.json",
                     ".copilot-jobs/pending/request.md", self.w1 / "state.json",
                     self.w1 / "state-events.jsonl", self.w1 / "inbox/event.json",
                     self.w1 / "journal.jsonl", self.w1 / "prompt.md", self.w1 / "hub-comment.txt"):
            with self.subTest(path=path):
                self.assert_denied(path)

    def test_proactive_limits_writes(self):
        (self.running / "first-goalie-w1.md").touch()
        state = goalie.load_state(self.w1)
        state["inflight"] = {"reasons": ["proactive"]}
        goalie.save_state(self.w1, state)
        self.assert_denied("shared.txt", reason="調べものの回")
        self.assertIsNone(self.hook("edit", self.w1 / "outbox/result.md"))
        self.assertIsNone(self.hook("edit", self.w1 / "notes/research.md"))
        self.assertIsNone(self.hook("edit", ".copilot-jobs/tmp/report.md"))

    def test_write_checks_symlink_and_its_target(self):
        (self.running / "first-goalie-w1.md").touch()
        (self.ws / "other-outbox").symlink_to(self.w2 / "outbox", target_is_directory=True)
        (self.w2 / "shared-link").symlink_to(self.ws / "shared.txt")
        self.assert_denied("other-outbox/result.md")
        self.assert_denied(self.w2 / "shared-link")

    def test_write_checks_symlink_through_an_aliased_workspace(self):
        (self.running / "first-goalie-w1.md").touch()
        link = self.w2 / "shared-link"
        link.symlink_to(self.ws / "shared.txt")
        alias = self.ws.parent / "alias"
        alias.symlink_to(self.ws, target_is_directory=True)
        self.assert_denied(alias / link.relative_to(self.ws))
        self.assert_denied(alias / "notes/../.goalie/works/w2/shared-link")
        self.assertIsNone(self.hook("edit", alias / "shared.txt"))
        self.assertIsNone(self.hook("edit", alias / self.w1.relative_to(self.ws) / "outbox/result.md"))

    def test_write_checks_workspace_boundary_for_link_entry(self):
        target = self.ws / "shared.txt"
        target.write_text("shared\n", encoding="utf-8")
        link = self.ws.parent / "external-link"
        link.symlink_to(target)
        self.assertIsNone(goalie.check_workspace_path(
            self.ws, self.w1, self.ws, str(link), False, False, {}, {}))
        self.assertIsNotNone(goalie.check_workspace_path(
            self.ws, self.w1, self.ws, str(link), True, False, {}, {}))

    def test_write_checks_draft_boundary_for_link_entry(self):
        draft = self.ws / "draft"
        draft.mkdir()
        target = draft / "report.md"
        target.write_text("report\n", encoding="utf-8")
        link = self.ws / "draft-link"
        link.symlink_to(target)
        scope = {"write_only": str(draft)}
        self.assertIsNone(goalie.check_workspace_path(
            self.ws, self.w1, self.ws, "draft/report.md", True, False, {}, scope))
        self.assertIsNotNone(goalie.check_workspace_path(
            self.ws, self.w1, self.ws, str(link), True, False, {}, scope))

    def test_external_read_requires_policy_permission(self):
        outside = self.ws.parent / "external"
        self.assertEqual(self.hook("view", outside / "file.txt")["permissionDecision"], "deny")
        policy = goalie.load_policy(self.ws)
        policy["tools"] = {"read_allow": [str(outside)]}
        goalie.write_json(self.ws / "policy.json", policy)
        self.assertIsNone(self.hook("view", outside / "file.txt"))

    def test_hooks_installs_workspace_config(self):
        import discipline
        empty = self.ws.parent / "no-profile"
        with patch.object(discipline, "default_state", return_value=empty), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(goalie.main(["system", "hooks", "--dir", str(self.ws)]), 0)
        # 作法の状態フォルダが無ければ、権限判定だけを置く
        self.assertEqual(goalie.read_json(self.ws / ".github/hooks/goalie.json", None),
                         goalie.hooks_json(sys.executable))
        self.assertIn("権限判定だけを置きました", out.getvalue())

    def test_hooks_dir_places_all_copilot_events_with_state(self):
        state = self.ws.parent / "hook-state"
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(goalie.main(["system", "hooks", "--dir", str(self.ws), "--state", str(state)]), 0)
        data = goalie.read_json(self.ws / ".github/hooks/goalie.json", None)
        self.assertEqual(data, goalie.hooks_json(sys.executable, state.resolve()))
        self.assertEqual(set(data["hooks"]), set(goalie.COPILOT_HOOK_EVENTS))
        self.assertIn("配置済み", out.getvalue())
        self.assertIn("確かめるまでは、以前入れた goalie プラグインを外さないでください", out.getvalue())

    def test_hooks_dir_profile_in_default_state_enables_discipline(self):
        import discipline
        state = self.ws.parent / "default-state"
        state.mkdir()
        (state / "profile.json").write_text("{}", encoding="utf-8")
        with patch.object(discipline, "default_state", return_value=state):
            data = goalie.folder_hooks("python")
        self.assertEqual(set(data["hooks"]), set(goalie.COPILOT_HOOK_EVENTS))
        self.assertIn(f"--state '{state}'", data["hooks"]["postToolUse"][0]["bash"])

    def git_repo(self, name="repo"):
        if shutil.which("git") is None:
            self.skipTest("git がありません")
        repo = self.ws.parent / name
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        return repo

    def hooks_cli(self, folder, *extra):
        out, err = io.StringIO(), io.StringIO()
        if not goalie.is_workspace(folder):
            goalie.init_workspace(folder, "振り先", goalie.now_ts())
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = goalie.main(["system", "hooks", "--dir", str(folder), "--state", str(self.ws.parent / "st"), *extra])
        return code, out.getvalue() + err.getvalue()

    def test_hooks_leave_git_exclusions_unchanged(self):
        repo = self.git_repo()
        exclude = (repo / ".git/info/exclude").read_text(encoding="utf-8")
        folder = repo / "target folder"
        code, output = self.hooks_cli(folder)
        self.assertEqual(code, 0, output)
        ignored = subprocess.run(["git", "-C", str(repo), "check-ignore", "--",
                                  "target folder/.github/hooks/goalie.json", "target folder/.github/hooks/goalie.json.new"],
                                 capture_output=True)
        self.assertEqual(ignored.returncode, 1)
        self.assertEqual(self.hooks_cli(folder)[0], 0)
        self.assertEqual((repo / ".git/info/exclude").read_text(encoding="utf-8"), exclude)
        self.assertIsNone(goalie.hook_file_problem(self.ws.parent / "outside/.github/hooks/goalie.json"))

    def test_tracked_custom_hook_gets_spare(self):
        repo = self.git_repo()
        hook = repo / ".github/hooks/goalie.json"
        hook.parent.mkdir(parents=True)
        hook.write_text("{}\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "-f", ".github/hooks/goalie.json"], check=True)
        code, output = self.hooks_cli(repo)
        self.assertEqual(code, 1)
        self.assertEqual(hook.read_text(encoding="utf-8"), "{}\n")
        self.assertTrue(hook.with_name("goalie.json.new").is_file())
        self.assertIn("手編集", output)

    def test_tracked_generated_hook_is_accepted(self):
        repo = self.git_repo()
        self.assertEqual(self.hooks_cli(repo)[0], 0)
        subprocess.run(["git", "-C", str(repo), "add", ".github/hooks/goalie.json"], check=True)
        self.assertEqual(self.hooks_cli(repo)[0], 0)

    def test_linked_github_folder_is_refused(self):
        folder = self.ws.parent / "linked"
        elsewhere = self.ws.parent / "elsewhere"
        folder.mkdir()
        elsewhere.mkdir()
        try:
            (folder / ".github").symlink_to(elsewhere, target_is_directory=True)
        except OSError:
            self.skipTest("シンボリックリンクを作れません")
        self.assertIn("リンク", goalie.hook_file_problem(folder / ".github/hooks/goalie.json"))
        code, output = self.hooks_cli(folder)
        self.assertEqual(code, 1)
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_hooks_dir_keeps_hand_edited_file(self):
        folder = self.ws.parent / "edited"
        hook = folder / ".github/hooks/goalie.json"
        hook.parent.mkdir(parents=True)
        legacy = goalie.hooks_json("C:/Python/python.exe")
        legacy["hooks"]["preToolUse"][0]["timeoutSec"] = 99          # 旧生成物に手を加えたもの
        hook.write_text(json.dumps(legacy), encoding="utf-8")
        code, output = self.hooks_cli(folder)
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(hook.read_text(encoding="utf-8")), legacy)
        self.assertIn("上書きせず", output)
        self.assertTrue(hook.with_name("goalie.json.new").is_file())
        # 手を加えていない旧生成物は更新する
        hook.write_text(json.dumps(goalie.hooks_json("C:/Python/python.exe")), encoding="utf-8")
        self.assertEqual(self.hooks_cli(folder)[0], 0)
        self.assertEqual(set(json.loads(hook.read_text(encoding="utf-8"))["hooks"]), set(goalie.COPILOT_HOOK_EVENTS))

    def test_hooks_dir_keeps_hand_edited_spare_files(self):
        folder = self.ws.parent / "spares"
        hooks = folder / ".github/hooks"
        hooks.mkdir(parents=True)
        (hooks / "goalie.json").write_text('{"custom": "main"}\n', encoding="utf-8")
        (hooks / "goalie.json.new").write_text('{"custom": "new"}\n', encoding="utf-8")
        code, output = self.hooks_cli(folder)
        self.assertEqual(code, 1, output)
        # 手編集の .new は上書きせず、.2.new に保存する（ウィザードと同じ）
        self.assertEqual((hooks / "goalie.json.new").read_text(encoding="utf-8"), '{"custom": "new"}\n')
        self.assertIn("goalie.json.2.new", output)
        generated = (hooks / "goalie.json.2.new").read_text(encoding="utf-8")
        self.assertEqual(set(json.loads(generated)["hooks"]), set(goalie.COPILOT_HOOK_EVENTS))
        # 再実行は同じ内容の .2.new を使い、名前を増やさない
        self.assertEqual(self.hooks_cli(folder)[0], 1)
        self.assertFalse((hooks / "goalie.json.3.new").exists())
        # 退避先が上限まで手編集で埋まっていたら、それ以上は探さずに止める
        for spare in goalie.hook_spare_names(hooks / "goalie.json"):
            spare.write_text('{"custom": "spare"}\n', encoding="utf-8")
        code, output = self.hooks_cli(folder)
        self.assertEqual(code, 1)
        self.assertIn("これ以上は書きません", output)
        self.assertFalse((hooks / f"goalie.json.{goalie.HOOK_SPARE_LIMIT + 1}.new").exists())

    def test_negated_rule_for_a_later_spare_name_allows_writing(self):
        repo = self.git_repo()
        hooks = repo / ".github/hooks"
        hooks.mkdir(parents=True)
        for name in ("goalie.json", "goalie.json.new", "goalie.json.2.new"):
            (hooks / name).write_text(json.dumps({"custom": name}) + "\n", encoding="utf-8")
        (repo / ".gitignore").write_text("!/.github/hooks/goalie.json.3.new\n", encoding="utf-8")
        code, output = self.hooks_cli(repo)
        self.assertEqual(code, 1)
        self.assertTrue((hooks / "goalie.json.3.new").exists())
        self.assertFalse((hooks / "goalie.json.4.new").exists())      # 別の名前を探して迂回しない
        for name in ("goalie.json", "goalie.json.new", "goalie.json.2.new"):
            self.assertEqual(json.loads((hooks / name).read_text(encoding="utf-8")), {"custom": name})
        status = subprocess.run(["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all"],
                                capture_output=True, encoding="utf-8", check=True).stdout
        self.assertIn(".github/hooks", status)

    def test_temporary_name_link_does_not_redirect_the_write(self):
        folder = self.ws.parent / "tmp-link"
        hooks = folder / ".github/hooks"
        hooks.mkdir(parents=True)
        hook = hooks / "goalie.json"
        hook.write_text(json.dumps(goalie.hooks_json("C:/Python/python.exe")), encoding="utf-8")   # 更新される旧生成物
        external = self.ws.parent / "external.txt"
        external.write_text("外部のファイル\n", encoding="utf-8")
        try:
            (hooks / "goalie.json.tmp").symlink_to(external)
        except OSError:
            self.skipTest("シンボリックリンクを作れません")
        code, output = self.hooks_cli(folder)
        self.assertEqual(code, 0, output)
        self.assertEqual(external.read_text(encoding="utf-8"), "外部のファイル\n")
        self.assertTrue((hooks / "goalie.json.tmp").is_symlink())
        self.assertFalse(hook.is_symlink())
        self.assertEqual(set(json.loads(hook.read_text(encoding="utf-8"))["hooks"]), set(goalie.COPILOT_HOOK_EVENTS))
        self.assertEqual(sorted(path.name for path in hooks.iterdir()), ["goalie.json", "goalie.json.tmp"])
        # 退避先がリンクなら、たどらずに止める
        hook.write_text('{"custom": true}\n', encoding="utf-8")
        (hooks / "goalie.json.new").symlink_to(external)
        code, output = self.hooks_cli(folder)
        self.assertEqual(code, 1)
        self.assertIn("リンク", output)
        self.assertEqual(external.read_text(encoding="utf-8"), "外部のファイル\n")
        self.assertFalse((hooks / "goalie.json.2.new").exists())

    def test_hook_that_becomes_a_link_after_the_check_is_not_read(self):
        folder = self.ws.parent / "race-link"
        hook = folder / ".github/hooks/goalie.json"
        content = '{"hooks": {}}\n'
        external = self.ws.parent / "external.json"
        external.write_text(content, encoding="utf-8")            # リンク先は同じ内容
        real = goalie._write_new_exclusive

        def lose_the_race(path, text):
            if Path(path) == hook:                                 # 排他作成の直前に本体をリンクで作られる
                Path(path).symlink_to(external)
                raise FileExistsError(path)
            return real(path, text)

        probe = self.ws.parent / "probe"
        try:
            probe.symlink_to(external)
        except OSError:
            self.skipTest("シンボリックリンクを作れません")
        probe.unlink()
        with patch.object(goalie, "_write_new_exclusive", side_effect=lose_the_race):
            actual, problem = goalie.place_folder_hook(hook, content)
        self.assertIsNone(actual)
        self.assertIn("リンク", problem)
        self.assertEqual(external.read_text(encoding="utf-8"), content)
        self.assertFalse(hook.with_name("goalie.json.new").exists())
        # 読み取りもリンクをたどらない
        self.assertIsNone(goalie._read_regular_text(hook))
        self.assertFalse(goalie._hook_text_matches(hook, content))

    def test_replace_cleanup_keeps_a_file_made_later_with_the_temporary_name(self):
        folder = self.ws.parent / "tmp-reuse"
        hook = folder / ".github/hooks/goalie.json"
        hook.parent.mkdir(parents=True)
        hook.write_text("old\n", encoding="utf-8")
        real = os.replace
        made = []

        def replace_then_reuse(source, target):
            real(source, target)
            Path(source).write_text("別のもの\n", encoding="utf-8")   # 置き換え直後に同じ一時名で作られる
            made.append(Path(source))

        with patch.object(goalie.os, "replace", side_effect=replace_then_reuse):
            goalie._replace_hook_file(hook, "new\n")
        self.assertEqual(hook.read_text(encoding="utf-8"), "new\n")
        self.assertEqual(len(made), 1)
        self.assertEqual(made[0].read_text(encoding="utf-8"), "別のもの\n")
        # 置き換えに失敗したときは、自分が作った一時ファイルを消す
        with patch.object(goalie.os, "replace", side_effect=OSError("失敗")):
            with self.assertRaises(OSError):
                goalie._replace_hook_file(hook, "newer\n")
        self.assertEqual(sorted(p.name for p in hook.parent.iterdir()), sorted(["goalie.json", made[0].name]))

    def test_hand_edit_after_the_temporary_file_is_made_is_not_overwritten(self):
        folder = self.ws.parent / "edit-race"
        hooks = folder / ".github/hooks"
        hooks.mkdir(parents=True)
        hook = hooks / "goalie.json"
        old = json.dumps(goalie.hooks_json("C:/Python/python.exe"))        # 置き換えると判断される旧生成物
        real = goalie._write_new_exclusive

        def edit_after_the_temporary(edit):
            def write(path, text):
                identity = real(path, text)
                if Path(path).name.endswith(".tmp"):           # 一時ファイルを作った直後に人が本体を手編集する
                    edit()
                return identity
            return write

        edited = '{"custom": "手編集"}\n'
        saved = folder / ".github/saved-by-editor.json"

        def save_as_new_file():                                # 編集ソフトが別の実体を作って差し替える（中身は同じ）
            saved.write_text(old, encoding="utf-8")
            os.replace(saved, hook)

        cases = {   # (手編集, 残るべき本文)
            "同じ実体のまま書き換える": (lambda: hook.write_text(edited, encoding="utf-8"), edited),
            "別の実体で同じ中身に差し替える": (save_as_new_file, old),
        }
        for name, (edit, remains) in cases.items():
            with self.subTest(name):
                hook.write_text(old, encoding="utf-8")
                with patch.object(goalie, "_write_new_exclusive", side_effect=edit_after_the_temporary(edit)):
                    code, output = self.hooks_cli(folder)
                self.assertEqual(code, 1, output)
                self.assertIn("読み取った後に変更されたため上書きしません", output)
                self.assertEqual(hook.read_text(encoding="utf-8"), remains)
                self.assertEqual([p.name for p in hooks.iterdir()], ["goalie.json"])   # 一時ファイルは残さない
        # 差し込みが無ければ同じ旧生成物は置き換わる
        hook.write_text(old, encoding="utf-8")
        self.assertEqual(self.hooks_cli(folder)[0], 0)
        self.assertEqual(set(json.loads(hook.read_text(encoding="utf-8"))["hooks"]), set(goalie.COPILOT_HOOK_EVENTS))

    def test_update_without_git_exclusion_leaves_no_temporary_file(self):
        repo = self.git_repo()
        hooks = repo / ".github/hooks"
        hooks.mkdir(parents=True)
        hook = hooks / "goalie.json"
        old = json.dumps(goalie.hooks_json("C:/Python/python.exe"))        # 置き換えると判断される旧生成物
        hook.write_text(old, encoding="utf-8")
        (repo / ".gitignore").write_text("!/.github/hooks/goalie.json.*.tmp\n", encoding="utf-8")
        code, output = self.hooks_cli(repo)
        self.assertEqual(code, 0, output)
        self.assertNotEqual(hook.read_text(encoding="utf-8"), old)
        self.assertEqual([p.name for p in hooks.iterdir()], ["goalie.json"])
        status = subprocess.run(["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all"],
                                capture_output=True, encoding="utf-8", check=True).stdout
        self.assertIn(".github/hooks", status)

    def test_wildcard_folder_name_does_not_affect_other_tracked_hooks(self):
        repo = self.git_repo()
        other = repo / "x/.github/hooks/goalie.json"
        other.parent.mkdir(parents=True)
        other.write_text("{}\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "-f", "x/.github/hooks/goalie.json"], check=True)
        folder = repo / "[x]"
        code, output = self.hooks_cli(folder)
        self.assertEqual(code, 0, output)
        self.assertTrue((folder / ".github/hooks/goalie.json").is_file())
        self.assertIsNone(goalie.hook_file_problem(folder / ".github/hooks/goalie.json"))
        status = subprocess.run(["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all"],
                                capture_output=True, encoding="utf-8", check=True).stdout
        self.assertIn("[x]/.github", status)

    def test_hook_in_japanese_folder_is_visible_to_git(self):
        repo = self.git_repo()
        folder = repo / "振り先 日本語"
        code, output = self.hooks_cli(folder)
        self.assertEqual(code, 0, output)
        hook = folder / ".github/hooks/goalie.json"
        self.assertTrue(hook.is_file())
        self.assertIsNone(goalie.hook_file_problem(hook))
        status = subprocess.run(["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all"],
                                capture_output=True, encoding="utf-8", check=True).stdout
        self.assertIn(".github", status)

    def test_legacy_folder_hook_is_recognized(self):
        self.assertTrue(goalie.legacy_folder_hook(goalie.hooks_json("C:/Python/python.exe")))
        edited = goalie.hooks_json("C:/Python/python.exe")
        edited["hooks"]["preToolUse"][0]["powershell"] += " -Verbose"
        self.assertFalse(goalie.legacy_folder_hook(edited))
        self.assertFalse(goalie.legacy_folder_hook(goalie.hooks_json("python", Path("/state"))))
        self.assertFalse(goalie.legacy_folder_hook({"custom": True}))
