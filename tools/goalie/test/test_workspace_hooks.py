"""ワークスペースの担当判定とフックの書き込み範囲を確かめる。"""

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import goalie


class WorkspaceHooksTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Path(tmp.name) / "workspace"
        goalie.init_workspace(self.ws, "作業場", goalie.now_ts())
        self.w1 = self.add_work("最初の仕事")
        self.w2 = self.add_work("二番目の仕事")
        self.running = self.ws / ".copilot-jobs/running"

    def add_work(self, request):
        work_id = goalie.register_work(self.ws, request, goalie.now_ts())
        return goalie.work_dir(self.ws, work_id)

    def hook(self, tool, path, *, cwd=None):
        payload = {"cwd": str(cwd or self.ws), "toolName": tool, "toolArgs": {"path": str(path)}}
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

    def test_no_running_job_is_read_only_even_with_tool_allow(self):
        policy = goalie.load_policy(self.ws)
        policy["tools"] = {"allow": ["edit"]}
        goalie.write_json(self.ws / "policy.json", policy)
        self.assert_denied(self.w1 / "outbox/result.md", reason="担当の仕事が特定できないため読み取りのみ")
        self.assertIsNone(self.hook("view", "policy.json"))
        log = (self.ws / ".goalie/hook.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual([json.loads(line)["decision"] for line in log], ["deny", "would_deny", "allow"])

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
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(goalie.main(["system", "hooks", "--dir", str(self.ws)]), 0)
        self.assertEqual(goalie.read_json(self.ws / ".github/hooks/goalie.json", None),
                         goalie.hooks_json(sys.executable))
