import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError


SOURCE = Path(__file__).resolve().parents[1] / "factory.py"
SPEC = importlib.util.spec_from_file_location("factory", SOURCE)
factory = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = factory
with patch.object(sys, "path", [str(SOURCE.parent), *sys.path]):
    SPEC.loader.exec_module(factory)


CLEAR_REVIEW = "\n".join([
    "FACTORY-VERDICT: clear",
    *(f"### {role}\n指摘はありません" for role in factory.SPECIALISTS.values()),
])


class FakeGitLab:
    def __init__(self):
        self.issues = {}
        self.mrs = {}
        self.issue_comments = []
        self.mr_comments = []
        self.checks = "pending"
        self.create_calls = []
        self.mutate_diff = False

    def add_issue(self, number, progress=None, repository=None):
        self.issues[number] = {
            "repository": repository,
            "number": number, "title": "タイトル", "body": "要件 {{BRANCH}}",
            "labels": [{"name": label} for label in ("factory", progress) if label],
            "updatedAt": "2026-11-26T00:00:00Z",
        }

    def list_factory_issues(self, repo, label):
        return [issue for issue in self.issues.values()
                if issue["repository"] in (None, repo)]

    def set_progress_label(self, repo, number, progress):
        labels = factory.label_names(self.issues[number]).difference(factory.PROGRESS)
        if progress:
            labels.add(progress)
        self.issues[number]["labels"] = [{"name": label} for label in labels]

    def comment_issue(self, repo, number, body):
        self.issue_comments.append((number, body))

    def comment_mr(self, repo, number, body):
        self.mr_comments.append((number, body))

    def mr_comment_exists(self, repo, number, marker):
        return any(mr == number and marker in body for mr, body in self.mr_comments)

    def find_review_comment(self, repo, mr, sha):
        return next((body for number, body in self.mr_comments
                     if number == mr and "<!-- factory:review " in body and f"sha={sha} -->" in body), None)

    def find_mr_by_head(self, repo, branch):
        mr = self.mrs.get(branch)
        return mr if mr and mr["state"] == "OPEN" else None

    def add_mr(self, branch):
        mr = {"number": len(self.mrs) + 42, "url": "https://example.test/-/merge_requests/42",
              "state": "OPEN", "isDraft": True, "headRefOid": "sha-one"}
        self.mrs[branch] = mr
        return mr

    def mr_head_sha(self, repo, number, fresh=False):
        return next(mr["headRefOid"] for mr in self.mrs.values() if mr["number"] == number)

    def mr_checks_state(self, repo, number, fresh=False):
        return self.checks

    def mr_diff(self, repo, number):
        if self.mutate_diff:
            next(mr for mr in self.mrs.values() if mr["number"] == number)["headRefOid"] = "sha-two"
        return "diff --git a/example b/example\n"

    def create_draft_mr(self, repo, head, title, body, label, *, draft=True):
        self.create_calls.append((head, body, label))
        mr = self.add_mr(head)
        mr["isDraft"] = draft
        return mr["number"]

    def default_branch(self, repo):
        return "main"


class NoCommands(factory.Runner):
    def run(self, argv, cwd=None):
        raise AssertionError(f"Unexpected subprocess: {argv[0]}")


class FakeGoalie(factory.GoalieClient):
    # Use the real file protocol against the temporary inbox; replace job submission.
    def __init__(self):
        super().__init__(NoCommands(), Path("unused"))
        self.calls = []
        self.usage_error = False

    def submit(self, work_dir, prompt_file, name):
        self.calls.append((work_dir, prompt_file, name))
        if self.usage_error:
            raise factory.GoalieUsageError("invalid goalie setting")
        job_id = f"job-{len(self.calls)}"
        self.write(job_id, "pending", "prompt")
        return job_id

    def path(self, job_id, state):
        work_dir = self.calls[int(job_id.split("-")[1]) - 1][0]
        return work_dir / ".copilot-jobs" / state / f"{job_id}.md"

    def write(self, job_id, state, body):
        path = self.path(job_id, state)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")

    def finish(self, job_id, body, status="ok"):
        self.path(job_id, "pending").unlink()
        self.write(job_id, "results", f"status: {status}\n\n{body}")


class FakeGit:
    def __init__(self):
        self.pushes = []
        self.has_branch = True
        self.ahead = 1
        self.dirty = False
        self.head = "sha-two"
        self.verification_calls = []

    def fetch(self, work_dir):
        self.verification_calls.append(("fetch", work_dir))

    def branch_exists(self, work_dir, branch):
        self.verification_calls.append(("branch_exists", work_dir, branch))
        return self.has_branch

    def commits_ahead(self, work_dir, base, branch):
        self.verification_calls.append(("commits_ahead", work_dir, base, branch))
        return self.ahead

    def tracked_dirty(self, work_dir):
        return self.dirty

    def branch_head(self, work_dir, branch):
        self.verification_calls.append(("branch_head", work_dir, branch))
        return self.head

    def push(self, work_dir, branch, *, repository=None):
        self.pushes.append(branch)


class ControllerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        # Windows の一時フォルダは短い名前（RUNNER~1）で渡ることがある。作業フォルダは resolve() 済みなので揃える。
        self.root = Path(directory.name).resolve()
        self.values = json.loads((SOURCE.parent / "factory.example.json").read_text(encoding="utf-8"))
        self.values.update(work_root=str(self.root), journal=str(self.root / "journal.jsonl"),
                           job_timeout_sec=60, max_concurrent=2)
        self.now = 1000
        self.gitlab = FakeGitLab()
        self.goalie = FakeGoalie()
        self.git = FakeGit()
        self.config_path = self.root / "factory.json"
        self.gitlab.add_issue(1)

    def controller(self):
        self.config_path.write_text(json.dumps(self.values), encoding="utf-8")
        return factory.Controller(factory.Config.load(self.config_path),
                                  self.gitlab, self.goalie, self.git, lambda: self.now)

    def poll(self):
        controller = self.controller()
        controller.poll()
        return controller.journal

    def assert_progress(self, progress, number=1):
        self.assertEqual(factory.label_names(self.gitlab.issues[number]),
                         {"factory", progress} if progress else {"factory"})

    def open_mr(self):
        self.poll()
        self.goalie.finish("job-1", "BRANCH: factory/issue-1")
        self.poll()
        return self.gitlab.mrs["factory/issue-1"]

    def test_round_trip(self):
        self.poll()
        self.assert_progress("factory:implementing")
        self.assertEqual(self.goalie.calls[0][2], "factory-impl-1")
        self.assertIn("要件 {{BRANCH}}", self.goalie.calls[0][1].read_text(encoding="utf-8"))
        self.goalie.finish("job-1", "BRANCH: factory/issue-1")
        self.poll()
        self.assert_progress("factory:mr-open")
        self.assertEqual(self.git.pushes, ["factory/issue-1"])
        self.assertEqual(self.gitlab.create_calls, [
            ("factory/issue-1", "Closes #1\n\n<!-- factory:issue=1 -->\n", "factory"),
        ])
        self.gitlab.checks = "success"
        self.poll()
        self.assert_progress("factory:in-review")
        work_dir, prompt, name = self.goalie.calls[1]
        self.assertEqual(name, "factory-review-42")
        diff = prompt.with_name(prompt.stem + "-diff.patch")
        self.assertIn(diff.relative_to(work_dir).as_posix(), prompt.read_text(encoding="utf-8"))
        self.goalie.finish("job-2", CLEAR_REVIEW)
        journal = self.poll()
        self.assert_progress("factory:reviewed")
        self.assertEqual(len(self.gitlab.mr_comments), 1)
        self.assertIn("指摘はありません", self.gitlab.mr_comments[0][1])
        self.assertFalse(journal.unresolved())
        self.assertEqual(journal.last_sha(self.values["repositories"][0], 1), "sha-one")
        self.assertNotIn("指摘はありません", journal.path.read_text(encoding="utf-8"))
        comments = self.gitlab.mr_comments.copy()
        self.poll()
        self.assert_progress("factory:reviewed")
        self.assertEqual([name for _, _, name in self.goalie.calls],
                         ["factory-impl-1", "factory-review-42"])
        self.assertEqual(self.gitlab.mr_comments, comments)

    def test_pending_review_resumes_from_the_existing_job(self):
        self.open_mr()
        self.gitlab.checks = "success"
        self.poll()
        self.goalie.finish("job-2", CLEAR_REVIEW)
        self.values["safe_outputs"] = {"enabled": True, "allow": []}
        send = self.gitlab.comment_mr
        repository = None

        def gated_comment(repo, mr, body):
            gate.check("comment_mr", repository, mr)
            send(repo, mr, body)

        with patch.object(self.gitlab, "comment_mr", side_effect=gated_comment):
            controller = self.controller()
            gate = controller.config.safe_outputs
            for _ in range(2):
                with self.assertRaises(factory.PendingWrite) as pending_write:
                    controller.poll()
                self.assertIsNone(pending_write.exception.fields["repository"])
            self.assert_progress("factory:in-review")
            self.assertFalse(self.gitlab.mr_comments)
            run, = controller.journal.unresolved()
            pending, = [event for event in controller.journal.events
                        if event["event"] == "safe_output_pending"]
            self.assertEqual((pending["run_id"], pending["job_id"]), (run["run_id"], "job-2"))
            self.assertEqual((pending["repository"], pending["issue"]),
                             (self.values["repositories"][0], 1))
            repository = run["repository"]
            self.values["safe_outputs"]["allow"].append(
                {"operation": "comment_mr", "repository": self.values["repositories"][0], "target": "42"})
            controller = self.controller()
            gate = controller.config.safe_outputs
            controller.poll()
            self.assertFalse(controller.journal.unresolved())
        self.assert_progress("factory:reviewed")
        self.assertEqual(len(self.gitlab.mr_comments), 1)
        self.assertEqual(len(self.goalie.calls), 2)

    def test_in_review_does_not_submit_another_review(self):
        self.open_mr()
        self.gitlab.checks = "success"
        self.poll()
        for _ in range(2):
            self.assert_progress("factory:in-review")
            journal = self.poll()
            self.assertEqual([name for _, _, name in self.goalie.calls],
                             ["factory-impl-1", "factory-review-42"])
            self.assertEqual([run["job_id"] for run in journal.unresolved()], ["job-2"])
        self.assert_progress("factory:in-review")

    def test_pending_is_idempotent_and_work_dir_has_one_slot(self):
        self.values["max_concurrent"] = 5
        self.gitlab.add_issue(2)
        self.poll()
        journal = self.poll()
        self.assertEqual(len(self.goalie.calls), 1)
        self.assertEqual(journal.unresolved()[0]["job_id"], "job-1")
        self.assert_progress(None, 2)

    def test_two_repositories_submit_implementations_in_one_poll(self):
        first_repo, second_repo = "group/first", "group/second"
        self.values.update(repositories=[first_repo, second_repo], max_concurrent=2)
        self.gitlab.add_issue(1, repository=first_repo)
        self.gitlab.add_issue(2, repository=second_repo)
        journal = self.poll()
        self.assertCountEqual([(work_dir, name) for work_dir, _, name in self.goalie.calls], [
            (self.root / "first", "factory-impl-1"),
            (self.root / "second", "factory-impl-2"),
        ])
        self.assertCountEqual([(run["repository"], run["issue"]) for run in journal.unresolved()],
                              [(first_repo, 1), (second_repo, 2)])
        self.assert_progress("factory:implementing", 1)
        self.assert_progress("factory:implementing", 2)

    def test_withdraw_and_retry_on_next_cycle(self):
        self.poll()
        self.now += 61
        journal = self.poll()
        withdrawn = self.goalie.path("job-1", "tmp").with_name("job-1.withdrawn.md")
        self.assertTrue(withdrawn.is_file())
        self.assertFalse(self.goalie.path("job-1", "pending").exists())
        self.assertEqual(len(self.goalie.calls), 1)
        self.assert_progress(None)
        self.assertIn(3, [event["exit_code"] for event in journal.events if event["event"] == "job_finished"])
        self.poll()
        self.assertEqual(len(self.goalie.calls), 2)
        self.assert_progress("factory:implementing")

    def test_running_timeout_leaves_job_and_blocks_retry(self):
        mr = self.open_mr()
        self.gitlab.checks = "success"
        self.poll()
        self.goalie.path("job-2", "pending").unlink()
        self.goalie.write("job-2", "dispatched", "request")
        self.now += 61
        journal = self.poll()
        self.assert_progress("factory:failed")
        self.assertTrue(self.goalie.path("job-2", "dispatched").is_file())
        self.assertIn(4, [event["exit_code"] for event in journal.events if event["event"] == "job_finished"])
        mr["headRefOid"] = "sha-two"
        self.poll()
        self.assert_progress("factory:failed")
        self.assertEqual(len(self.goalie.calls), 2)
        self.goalie.path("job-2", "dispatched").unlink()
        self.poll()
        self.assert_progress("factory:mr-open")
        self.assertEqual(len(self.goalie.calls), 2)
        journal = self.poll()
        self.assert_progress("factory:in-review")
        self.assertEqual([name for _, _, name in self.goalie.calls],
                         ["factory-impl-1", "factory-review-42", "factory-review-42"])
        self.assertEqual([(run["job_id"], run["input_revision"]) for run in journal.unresolved()],
                         [("job-3", "sha-two")])

    def test_running_implementation_times_out_without_retry(self):
        self.poll()
        self.goalie.path("job-1", "pending").unlink()
        self.goalie.write("job-1", "running", "request")
        self.now += self.values["job_timeout_sec"] - 1
        self.poll()
        self.assert_progress("factory:implementing")
        self.now += 2
        journal = self.poll()
        self.assert_progress("factory:failed")
        self.assertTrue(self.goalie.path("job-1", "running").is_file())
        self.assertEqual([event["exit_code"] for event in journal.events
                          if event["event"] == "job_finished"], [4])
        self.poll()
        self.assert_progress("factory:failed")
        self.assertEqual([name for _, _, name in self.goalie.calls], ["factory-impl-1"])
        self.assertFalse(self.gitlab.create_calls)

    def test_ci_pending_failure_deduplication_and_new_head(self):
        mr = self.open_mr()
        self.poll()
        self.assert_progress("factory:mr-open")
        self.gitlab.checks = "failure"
        self.poll()
        self.assert_progress("factory:failed")
        self.assertEqual(len(self.goalie.calls), 1)
        self.gitlab.set_progress_label("", 1, "factory:mr-open")
        self.poll()
        self.assertEqual(len(self.gitlab.mr_comments), 1)
        mr["headRefOid"] = "sha-two"
        self.poll()
        self.assert_progress("factory:mr-open")
        self.poll()
        self.assertEqual(len(self.gitlab.mr_comments), 2)
        self.assert_progress("factory:failed")

    def test_ci_success_on_same_head_reopens_failed_issue(self):
        mr = self.open_mr()
        self.gitlab.checks = "failure"
        self.poll()
        self.assert_progress("factory:failed")
        self.gitlab.checks = "pending"
        self.poll()
        self.assert_progress("factory:failed")
        self.gitlab.checks = "success"
        journal = self.poll()
        self.assert_progress("factory:mr-open")
        passed = [event for event in journal.events if event["event"] == "ci_passed"]
        self.assertEqual([(event["mr"], event["input_revision"]) for event in passed],
                         [(mr["number"], mr["headRefOid"])])
        self.assertEqual(len(self.goalie.calls), 1)

    def test_major_review_after_ci_failure_keeps_failed_label(self):
        self.open_mr()
        self.gitlab.checks = "failure"
        self.poll()
        self.gitlab.set_progress_label("", 1, "factory:mr-open")
        self.gitlab.checks = "success"
        self.poll()
        self.goalie.finish("job-2", "FACTORY-VERDICT: major")
        self.poll()
        journal = self.poll()
        self.assert_progress("factory:failed")
        self.assertFalse(any(event["event"] == "ci_passed" for event in journal.events))

    def test_existing_review_comment_is_not_reposted(self):
        mr = self.open_mr()
        self.gitlab.checks = "success"
        run = self.poll().unresolved()[0]
        body = CLEAR_REVIEW
        comment = factory.format_review_comment(run["run_id"], run["input_revision"], body)
        self.gitlab.comment_mr(run["repository"], mr["number"], comment)
        self.goalie.finish("job-2", body)
        journal = self.poll()
        self.assert_progress("factory:reviewed")
        self.assertEqual(self.gitlab.mr_comments, [(mr["number"], comment)])
        posted = [event for event in journal.events if event["event"] == "review_posted"]
        self.assertEqual([(event["run_id"], event["verdict"]) for event in posted],
                         [(run["run_id"], "clear")])
        self.assertFalse(journal.unresolved())

    def post_major_review(self):
        mr = self.open_mr()
        self.gitlab.checks = "success"
        self.poll()
        self.goalie.finish("job-2", "FACTORY-VERDICT: major\n- [重大] 修正してください")
        self.poll()
        self.assert_progress("factory:failed")
        return mr

    def start_fix(self, max_rounds=3):
        self.values["fix"] = {"enabled": True, "max_rounds": max_rounds}
        mr = self.post_major_review()
        self.poll()
        self.assertEqual(self.goalie.calls[-1][2], "factory-fix-42")
        return mr

    def finish_fix(self, mr):
        self.goalie.finish("job-3", "BRANCH: factory/issue-1")
        journal = self.poll()
        self.assert_progress("factory:mr-open")
        self.assertEqual(self.git.pushes, ["factory/issue-1", "factory/issue-1"])
        repo = self.values["repositories"][0]
        applied = journal.last_for_key([repo, mr["number"], "fix", "sha-one"], {"fix_applied"})
        self.assertEqual((applied["input_revision"], applied["mr"]), ("sha-two", mr["number"]))
        self.assertEqual(journal.last_sha(repo, 1), "sha-two")
        mr["headRefOid"] = self.git.head

    def test_fix_is_disabled_by_default(self):
        self.post_major_review()
        self.poll()
        self.poll()
        self.assert_progress("factory:failed")
        self.assertEqual(len(self.goalie.calls), 2)

    def test_fix_enabled_does_not_treat_ci_failure_as_a_major_review(self):
        self.values["fix"]["enabled"] = True
        self.open_mr()
        self.gitlab.checks = "failure"
        self.poll()
        self.poll()
        self.assert_progress("factory:failed")
        self.assertEqual(len(self.goalie.calls), 1)
        self.gitlab.checks = "success"
        self.poll()
        self.assert_progress("factory:mr-open")
        self.poll()
        self.assertEqual(self.goalie.calls[-1][2], "factory-review-42")

    def test_fix_submits_review_file_and_keeps_failed_label_while_pending(self):
        self.start_fix()
        work_dir, prompt, name = self.goalie.calls[-1]
        self.assertEqual(name, "factory-fix-42")
        review_file = prompt.with_name(prompt.stem + "-review.md")
        self.assertEqual(review_file.read_text(encoding="utf-8"), self.gitlab.mr_comments[0][1])
        request = prompt.read_text(encoding="utf-8")
        for value in ("factory/issue-1", "sha-one", review_file.relative_to(work_dir).as_posix()):
            self.assertIn(value, request)
        self.assert_progress("factory:failed")
        self.poll()
        journal = self.poll()
        self.assert_progress("factory:failed")
        self.assertEqual(len(self.goalie.calls), 3)
        self.assertEqual([(run["job_id"], run["transition"]) for run in journal.unresolved()],
                         [("job-3", "fix")])

    def test_fix_pushes_and_returns_to_ci_then_review(self):
        mr = self.start_fix()
        self.gitlab.checks = "pending"
        self.finish_fix(mr)
        self.poll()
        self.assertEqual(len(self.goalie.calls), 3)
        self.gitlab.checks = "success"
        journal = self.poll()
        self.assert_progress("factory:in-review")
        self.assertEqual(self.goalie.calls[-1][2], "factory-review-42")
        self.assertEqual(journal.unresolved()[0]["input_revision"], "sha-two")
        self.goalie.finish("job-4", CLEAR_REVIEW)
        self.poll()
        self.assert_progress("factory:reviewed")

    def test_fix_escalates_once_after_second_major_review(self):
        mr = self.start_fix(max_rounds=1)
        self.finish_fix(mr)
        self.poll()
        self.goalie.finish("job-4", "FACTORY-VERDICT: major\n- [重大] 指摘が残っています")
        self.poll()
        self.poll()
        journal = self.poll()
        self.assert_progress("factory:failed")
        self.assertEqual(len(self.goalie.calls), 4)
        self.assertEqual(len(self.gitlab.mr_comments), 3)
        number, comment = self.gitlab.mr_comments[-1]
        self.assertEqual(number, mr["number"])
        self.assertTrue(comment.startswith("<!-- factory:fix-escalated sha=sha-two -->"))
        self.assertIn("上限（1 回）", comment)
        self.assertIn(self.gitlab.mr_comments[-2][1], comment)
        self.assertEqual(sum(event["event"] == "fix_escalated" for event in journal.events), 1)

    def test_fix_does_not_escalate_while_running_at_round_limit(self):
        self.start_fix(max_rounds=1)
        self.goalie.path("job-3", "pending").unlink()
        self.goalie.write("job-3", "running", "request")
        for _ in range(3):
            journal = self.poll()
            self.assert_progress("factory:failed")
            self.assertEqual(len(self.goalie.calls), 3)
            self.assertEqual(len(self.gitlab.mr_comments), 1)
            self.assertEqual(journal.fix_rounds(self.values["repositories"][0], 1), 0)

    def test_fix_escalates_once_after_fourth_major_review_with_default_limit(self):
        self.values["fix"] = {"enabled": True}
        mr = self.post_major_review()
        repo = self.values["repositories"][0]
        for round_number, sha in enumerate(("sha-two", "sha-three", "sha-four"), start=1):
            journal = self.poll()
            run, = journal.unresolved()
            self.assertEqual(run["transition"], "fix")
            self.assertEqual(journal.fix_rounds(repo, 1), round_number - 1)
            self.git.head = sha
            self.goalie.finish(run["job_id"], "BRANCH: factory/issue-1")
            journal = self.poll()
            self.assertEqual(journal.fix_rounds(repo, 1), round_number)
            self.assert_progress("factory:mr-open")
            mr["headRefOid"] = sha
            journal = self.poll()
            run, = journal.unresolved()
            self.assertEqual((run["transition"], run["input_revision"]), ("review", sha))
            self.goalie.finish(run["job_id"], "FACTORY-VERDICT: major\n- [重大] 指摘が残っています")
            self.poll()
            self.assert_progress("factory:failed")
            self.assertEqual(len(self.gitlab.mr_comments), round_number + 1)

        for _ in range(3):
            journal = self.poll()
        self.assert_progress("factory:failed")
        self.assertFalse(journal.unresolved())
        self.assertEqual([name for _, _, name in self.goalie.calls],
                         ["factory-impl-1", "factory-review-42"]
                         + ["factory-fix-42", "factory-review-42"] * 3)
        self.assertEqual(len(self.gitlab.mr_comments), 5)
        number, comment = self.gitlab.mr_comments[-1]
        self.assertEqual(number, mr["number"])
        self.assertTrue(comment.startswith("<!-- factory:fix-escalated sha=sha-four -->"))
        self.assertIn("上限（3 回）", comment)
        self.assertEqual(sum(event["event"] == "fix_escalated" for event in journal.events), 1)

    def test_fix_not_picked_is_withdrawn_and_retried_on_next_cycle(self):
        self.start_fix(max_rounds=2)
        repo = self.values["repositories"][0]
        self.now += 61
        journal = self.poll()
        withdrawn = self.goalie.path("job-3", "tmp").with_name("job-3.withdrawn.md")
        self.assertTrue(withdrawn.is_file())
        self.assertEqual(journal.events[-2]["exit_code"], 3)
        self.assertEqual(journal.fix_rounds(repo, 1), 0)
        self.assertEqual(len(self.goalie.calls), 3)
        self.assert_progress("factory:failed")
        journal = self.poll()
        self.assertEqual(len(self.goalie.calls), 4)
        self.assertEqual(self.goalie.calls[-1][2], "factory-fix-42")
        self.assertEqual(journal.fix_rounds(repo, 1), 0)
        self.goalie.finish("job-4", "BRANCH: factory/issue-1")
        journal = self.poll()
        self.assertEqual(journal.fix_rounds(repo, 1), 1)
        self.assert_progress("factory:mr-open")

    def test_fix_running_timeout_is_not_retried_even_after_inbox_cleanup(self):
        self.start_fix()
        self.goalie.path("job-3", "pending").unlink()
        self.goalie.write("job-3", "running", "request")
        self.now += 61
        journal = self.poll()
        self.assertEqual(journal.events[-2]["exit_code"], 4)
        self.assertEqual(journal.fix_rounds(self.values["repositories"][0], 1), 0)
        self.assert_progress("factory:failed")
        self.poll()
        self.goalie.path("job-3", "running").unlink()
        self.poll()
        self.assertEqual(len(self.goalie.calls), 3)
        self.assertEqual(len(self.gitlab.issue_comments), 1)

    def test_fix_missing_review_comment_is_recorded_only_once(self):
        self.values["fix"]["enabled"] = True
        self.post_major_review()
        self.gitlab.mr_comments.clear()
        self.poll()
        journal = self.poll()
        self.assert_progress("factory:failed")
        self.assertEqual(len(self.goalie.calls), 2)
        blocked = [event for event in journal.events if event["event"] == "fix_blocked"]
        self.assertEqual([event["reason"] for event in blocked], ["review_comment_not_found"])
        self.assertEqual(blocked[0]["idempotency_key"],
                         [self.values["repositories"][0], 42, "fix", "sha-one"])
        self.assertEqual(len(self.gitlab.issue_comments), 1)
        number, comment = self.gitlab.issue_comments[0]
        self.assertEqual(number, 1)
        self.assertIn("sha-one", comment)
        self.assertIn("自動修正を開始できません", comment)
        self.assertIn("MR のレビューコメントを確認してください", comment)

    def test_fix_rejects_invalid_artifacts(self):
        self.start_fix()
        for attributes, message in (
            ({"has_branch": False}, "見つかりません"),
            ({"has_branch": True, "dirty": True}, "未コミット"),
            ({"dirty": False, "head": "sha-one"}, "新しいコミットがありません"),
        ):
            with self.subTest(attributes=attributes):
                for name, value in attributes.items():
                    setattr(self.git, name, value)
                controller = self.controller()
                controller.journal.load()
                run = controller.journal.unresolved()[0]
                self.assertEqual(controller._apply_fix(run), "invalid_fix")
                self.assertIn(message, self.gitlab.issue_comments[-1][1])
                self.assert_progress("factory:failed")
        self.assertEqual(self.git.pushes, ["factory/issue-1"])

    def test_fix_recovery_does_not_push_again_after_milestone(self):
        mr = self.start_fix()
        self.goalie.finish("job-3", "BRANCH: factory/issue-1")
        with patch.object(self.gitlab, "set_progress_label", side_effect=factory.GitLabError("label")):
            with self.assertRaises(factory.GitLabError):
                self.poll()
        journal = self.poll()
        self.assert_progress("factory:mr-open")
        self.assertFalse(journal.unresolved())
        self.assertEqual(self.git.pushes, ["factory/issue-1", "factory/issue-1"])
        applied = [event for event in journal.events if event["event"] == "fix_applied"]
        self.assertEqual([event["mr"] for event in applied], [mr["number"]])

    def test_interrupted_fix_does_not_adopt_an_earlier_fix_job_with_the_same_name(self):
        mr = self.start_fix()
        work_dir = self.goalie.calls[-1][0]
        result = self.goalie.path("job-3", "results")
        previous_job_id = "job-3-factory-fix-42"
        self.finish_fix(mr)
        result.rename(result.with_name(f"{previous_job_id}.md"))
        self.poll()
        self.goalie.finish("job-4", "FACTORY-VERDICT: major")
        self.poll()
        journal = self.poll()
        self.assertEqual(self.goalie.calls[-1][2], "factory-fix-42")
        for event in journal.events:
            if event.get("job_id") == "job-3":
                event["job_id"] = previous_job_id
        journal.path.write_text(
            "".join(json.dumps(event) + "\n" for event in journal.events
                    if event["event"] != "job_submitted" or event["job_id"] != "job-5"),
            encoding="utf-8",
        )
        self.goalie.path("job-5", "pending").unlink()
        self.assertTrue((work_dir / ".copilot-jobs" / "results" / f"{previous_job_id}.md").is_file())
        journal = self.poll()
        self.assertEqual(journal.events[-2]["reason"], "interrupted_before_submit")
        self.assertEqual(journal.fix_rounds(self.values["repositories"][0], 1), 1)
        self.assert_progress("factory:failed")
        self.assertEqual(len(self.git.pushes), 2)

    def test_existing_mr_is_adopted_without_implementation(self):
        self.assert_existing_mr_adopted(None)

    def test_existing_mr_is_adopted_while_implementing(self):
        self.assert_existing_mr_adopted("factory:implementing")

    def assert_existing_mr_adopted(self, progress):
        mr = self.gitlab.add_mr("factory/issue-1")
        self.gitlab.set_progress_label("", 1, progress)
        journal = self.poll()
        self.assert_progress("factory:mr-open")
        self.assertFalse(self.goalie.calls)
        self.assertFalse(self.gitlab.create_calls)
        created = [event for event in journal.events if event["event"] == "mr_created"]
        self.assertEqual([(event["mr"], event["input_revision"]) for event in created],
                         [(mr["number"], mr["headRefOid"])])

    def test_null_issue_title_and_body_are_submitted_as_empty(self):
        self.gitlab.issues[1].update(title=None, body=None)
        self.poll()
        self.assert_progress("factory:implementing")
        self.assertEqual(len(self.goalie.calls), 1)
        prompt = self.goalie.calls[0][1].read_text(encoding="utf-8")
        self.assertNotIn("None", prompt)
        self.assertNotIn("{{ISSUE_", prompt)

    def test_implementation_fetches_before_comparing_to_origin_default_branch(self):
        self.open_mr()
        work_dir = self.goalie.calls[0][0]
        self.assertEqual(self.git.verification_calls, [
            ("fetch", work_dir),
            ("branch_exists", work_dir, "factory/issue-1"),
            ("commits_ahead", work_dir, "origin/main", "factory/issue-1"),
        ])

    def test_implementation_reuses_open_mr_without_push(self):
        self.poll()
        mr = self.gitlab.add_mr("factory/issue-1")
        self.goalie.finish("job-1", "BRANCH: factory/issue-1")
        journal = self.poll()
        self.assert_progress("factory:mr-open")
        self.assertEqual(self.git.pushes, [])
        self.assertEqual(self.gitlab.create_calls, [])
        self.assertEqual([event["mr"] for event in journal.events if event["event"] == "mr_created"],
                         [mr["number"]])

    def test_implementation_pushes_and_creates_new_mr_when_existing_mr_is_closed(self):
        self.poll()
        closed = self.gitlab.add_mr("factory/issue-1")
        closed["state"] = "CLOSED"
        self.goalie.finish("job-1", "BRANCH: factory/issue-1")
        journal = self.poll()
        self.assert_progress("factory:mr-open")
        self.assertEqual(self.git.pushes, ["factory/issue-1"])
        self.assertEqual([call[0] for call in self.gitlab.create_calls], ["factory/issue-1"])
        new_mr = self.gitlab.mrs["factory/issue-1"]
        self.assertNotEqual(new_mr["number"], closed["number"])
        self.assertEqual([event["mr"] for event in journal.events if event["event"] == "mr_created"],
                         [new_mr["number"]])

    def test_implementation_fails_when_branch_is_missing(self):
        self.git.has_branch = False
        self.assert_implementation_verification_failed("が見つかりません")

    def test_implementation_fails_when_branch_has_no_commits_ahead(self):
        self.git.ahead = 0
        self.assert_implementation_verification_failed("既定ブランチより先のコミットがありません")

    def test_implementation_fails_when_tracked_files_are_dirty(self):
        self.git.dirty = True
        self.assert_implementation_verification_failed("追跡対象のファイルに未コミットの変更があります")

    def assert_implementation_verification_failed(self, message):
        self.poll()
        self.assert_progress("factory:implementing")
        self.goalie.finish("job-1", "BRANCH: factory/issue-1")
        journal = self.poll()
        self.assert_progress("factory:failed")
        self.assertFalse(self.gitlab.create_calls)
        self.assertFalse(self.git.pushes)
        self.assertFalse(journal.unresolved())
        self.assertEqual(len(self.gitlab.issue_comments), 1)
        number, comment = self.gitlab.issue_comments[0]
        self.assertEqual(number, 1)
        self.assertIn(message, comment)

    def test_hold_until_config_changes(self):
        self.gitlab.add_issue(2)
        self.goalie.usage_error = True
        self.poll()
        self.assertEqual(len(self.goalie.calls), 1)
        self.assertEqual(len(self.gitlab.issue_comments), 1)
        self.goalie.usage_error = False
        self.poll()
        self.assertEqual(len(self.goalie.calls), 1)
        self.values["poll_interval_sec"] = 60
        self.poll()
        self.assertEqual(len(self.goalie.calls), 2)

    def test_goalie_usage_recovery_posts_only_until_reported(self):
        self.values["safe_outputs"] = {"enabled": True, "allow": []}
        self.goalie.usage_error = True
        repo = self.values["repositories"][0]
        controller = self.controller()
        with patch.object(self.gitlab, "comment_issue", side_effect=lambda repo, issue, body:
                          controller.config.safe_outputs.check("comment_issue", repo, issue)):
            with self.assertRaises(factory.PendingWrite):
                controller.poll()
            with self.assertRaises(factory.PendingWrite):
                controller.poll()
        run, = controller.journal.unresolved()
        pending, = [entry for entry in controller.journal.events if entry["event"] == "safe_output_pending"]
        self.assertEqual(pending["run_id"], run["run_id"])
        self.assertEqual(pending["issue"], run["issue"])
        self.assertEqual(pending["exit_code"], 5)
        self.assertIsNone(controller._milestone(run, "goalie_usage_reported"))
        self.assertFalse(self.gitlab.issue_comments)

        self.values["safe_outputs"]["allow"].append(
            {"operation": "comment_issue", "repository": repo, "target": "1"})
        controller = self.controller()
        record = controller._run_event

        def interrupt_before_finish(event, run, **fields):
            if event == "job_finished":
                raise RuntimeError("interrupted before job_finished")
            record(event, run, **fields)

        with patch.object(controller, "_run_event", side_effect=interrupt_before_finish):
            with self.assertRaisesRegex(RuntimeError, "interrupted before job_finished"):
                controller.poll()
        self.assertEqual(len(self.gitlab.issue_comments), 1)
        self.assertIsNotNone(controller._milestone(run, "goalie_usage_reported"))

        with patch.object(self.gitlab, "comment_issue") as comment:
            journal = self.poll()
            comment.assert_not_called()
        self.assertFalse(journal.unresolved())
        finished, = [event for event in journal.events if event["event"] == "job_finished"]
        self.assertEqual((finished["run_id"], finished["exit_code"], finished["reason"]),
                         (run["run_id"], 2, "goalie_usage"))

    def test_review_does_not_use_moving_diff_or_stale_result(self):
        mr = self.open_mr()
        self.gitlab.checks = "success"
        self.gitlab.mutate_diff = True
        self.poll()
        self.assertEqual(len(self.goalie.calls), 1)
        self.gitlab.mutate_diff = False
        self.poll()
        self.goalie.finish("job-2", "FACTORY-VERDICT: major")
        mr["headRefOid"] = "sha-three"
        journal = self.poll()
        self.assert_progress("factory:mr-open")
        self.assertFalse(self.gitlab.mr_comments)
        self.assertIn("stale_revision", [event["reason"] for event in journal.events])

    def test_review_waits_for_checks_again_before_posting(self):
        self.open_mr()
        self.gitlab.checks = "success"
        self.poll()
        self.goalie.finish("job-2", "FACTORY-VERDICT: major\n重要な指摘")
        self.gitlab.checks = "pending"
        self.assertEqual(len(self.poll().unresolved()), 1)
        self.assertFalse(self.gitlab.mr_comments)
        self.gitlab.checks = "success"
        self.poll()
        self.assert_progress("factory:failed")
        self.assertIn("重要な指摘", self.gitlab.mr_comments[0][1])

    def test_five_roles_review_and_important_findings_prevent_merge(self):
        self.values["merge"] = {"mode": "auto"}
        mr = self.open_mr()
        self.assertFalse(mr["isDraft"])
        self.gitlab.checks = "success"
        self.gitlab.merge_if_eligible = Mock()
        self.poll()
        prompt = self.goalie.calls[-1][1].read_text(encoding="utf-8")
        for role in factory.SPECIALISTS.values():
            self.assertIn(f"### {role}", prompt)
        self.goalie.finish("job-2", "FACTORY-VERDICT: clear\n- [重要] file:1 — 互換性破壊")
        self.poll()
        self.poll()
        self.poll()
        self.assert_progress("factory:failed")
        self.gitlab.merge_if_eligible.assert_not_called()
        notes = [body for _, body in self.gitlab.mr_comments if "手動マージに回しました" in body]
        self.assertEqual(len(notes), 1)
        self.assertIn("[重要]", notes[0])

    def test_failed_ci_hands_off_same_head_to_manual_even_if_ci_recovers(self):
        self.values["merge"] = {"mode": "auto"}
        self.open_mr()
        self.gitlab.merge_if_eligible = Mock()
        self.gitlab.checks = "failure"
        self.poll()
        self.assertIn("手動マージに回しました", self.gitlab.mr_comments[0][1])
        self.assertIn("CI チェックに失敗", self.gitlab.mr_comments[0][1])
        self.gitlab.checks = "success"
        self.poll()
        self.poll()
        self.goalie.finish("job-2", CLEAR_REVIEW)
        self.poll()
        self.poll()
        self.assert_progress("factory:reviewed")
        self.gitlab.merge_if_eligible.assert_not_called()

    def test_clear_review_requires_all_five_roles_for_auto_merge(self):
        for complete in (False, True):
            with self.subTest(complete=complete):
                if complete:
                    self.values["journal"] = str(self.root / "second.jsonl")
                    self.gitlab = FakeGitLab()
                    self.gitlab.add_issue(1)
                    self.goalie = FakeGoalie()
                self.values["merge"] = {"mode": "auto", "sensitive_paths": ["private/**"]}
                mr = self.open_mr()
                self.gitlab.checks = "success"
                self.gitlab.merge_if_eligible = Mock(return_value=None)
                self.poll()
                body = CLEAR_REVIEW if complete else "FACTORY-VERDICT: clear\n- [軽微] style"
                self.goalie.finish("job-2", body)
                self.poll()
                self.assert_progress("factory:reviewed" if complete else "factory:failed")
                journal = self.poll()
                self.poll()
                if complete:
                    self.gitlab.merge_if_eligible.assert_called_once_with(
                        self.values["repositories"][0], mr["number"], mr["headRefOid"], ["private/**"])
                    self.assertIn("merge_succeeded", [entry["event"] for entry in journal.events])
                else:
                    self.gitlab.merge_if_eligible.assert_not_called()
                    self.assertIn("5役のレビュー完了", self.gitlab.mr_comments[-1][1])

    def test_incomplete_review_stays_failed_when_recovering_posted_result(self):
        self.open_mr()
        self.gitlab.checks = "success"
        run, = self.poll().unresolved()
        self.goalie.finish("job-2", "FACTORY-VERDICT: clear")
        with patch.object(self.gitlab, "set_progress_label", side_effect=RuntimeError("interrupted")):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                self.poll()
        self.assert_progress("factory:in-review")
        self.poll()
        self.assert_progress("factory:failed")
        self.gitlab.set_progress_label(run["repository"], 1, "factory:mr-open")
        self.poll()
        self.assert_progress("factory:failed")
        self.assertEqual(len(self.gitlab.mr_comments), 1)
        self.assertEqual(len(self.goalie.calls), 2)

    def enable_proposals(self, limit):
        approval = self.root / "approvals"
        goalie = SOURCE.parents[1] / "goalie" / "goalie.py"
        command = [sys.executable, str(goalie)]
        subprocess.run([*command, "init", "--dir", str(approval)], check=True, capture_output=True)
        self.gitlab.issues.clear()
        self.values["proposals"] = {"max_per_day": limit, "approval_dir": str(approval)}
        return approval, command

    def test_goalie_proposals_approval_is_required_for_existing_issue_path(self):
        approval, command = self.enable_proposals(1)
        created = []

        def create(repo, proposal, label):
            created.append((repo, proposal["id"], label))
            self.gitlab.add_issue(7)
            return 7

        self.gitlab.create_proposal_issue = create
        self.controller().poll(propose=True)
        body = json.dumps({"title": "改善", "why": "現状と検証条件", "file": "README.md"})
        self.goalie.finish("job-1", body)
        self.poll()
        self.controller().poll(propose=True)
        self.assertEqual(len(self.goalie.calls), 1)

        def proposals(*args):
            return subprocess.run([*command, "proposals", *args, "--dir", str(approval)],
                                  check=True, capture_output=True, encoding="utf-8").stdout

        row, = json.loads(proposals("list", "--json"))
        self.assertEqual(row["status"], "pending")
        self.assertFalse(created)
        proposals("approve", row["id"], "--reason", "内容を確認")
        self.poll()
        self.poll()
        self.assertEqual(created, [(self.values["repositories"][0], row["id"], "factory")])
        self.assertEqual(self.goalie.calls[-1][2], "factory-impl-7")
        self.assertNotIn("現状と検証条件", (self.root / "journal.jsonl").read_text(encoding="utf-8"))

    def test_rejected_and_edited_proposals_do_not_create_issues(self):
        approval, command = self.enable_proposals(3)
        self.gitlab.create_proposal_issue = Mock()
        roles = []
        for index in range(1, 4):
            controller = self.controller()
            controller.poll(propose=True)
            run, = controller.journal.unresolved()
            roles.append(run["role"])
            self.goalie.finish(f"job-{index}", json.dumps({
                "title": f"改善 {index}", "why": "完了条件", "file": "README.md",
            }))
            self.poll()
            operation = "reject" if index == 1 else "approve"
            if index == 3:
                continue
            subprocess.run([*command, "proposals", operation, run["proposal_id"], "--reason", "確認済み",
                            "--dir", str(approval)], check=True, capture_output=True)
            if index == 2:
                record = approval / ".goalie" / "discovery" / "proposals" / f'{run["proposal_id"]}.json'
                row = json.loads(record.read_text(encoding="utf-8"))
                row["why"] = "承認後に書き換えた本文"
                record.write_text(json.dumps(row), encoding="utf-8")
        self.poll()
        self.assertEqual(roles, list(factory.SPECIALISTS)[:3])
        self.gitlab.create_proposal_issue.assert_not_called()

    def test_proposal_and_implementation_share_slots_and_use_stage_timeout(self):
        self.enable_proposals(2)
        self.values["stage_timeout_sec"] = {"proposal": 10}
        self.values["max_concurrent"] = 1
        other = "group/other"
        self.values["repositories"].append(other)
        self.controller().poll(propose=True)
        job_id = "job-1"
        running = self.goalie.path(job_id, "running")
        running.parent.mkdir(parents=True)
        self.goalie.path(job_id, "pending").replace(running)
        self.gitlab.add_issue(2, repository=other)
        self.now += 11
        journal = self.poll()
        self.assertIn("not_finished", [entry["reason"] for entry in journal.events])
        self.assertEqual(len(self.goalie.calls), 1)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.controller().status()
        self.assertIn("残存ジョブ", output.getvalue())
        self.goalie.path(job_id, "running").unlink()
        self.poll()
        self.assertEqual(self.goalie.calls[-1][2], "factory-impl-2")

    def test_status_is_read_only_and_reports_pending_run(self):
        journal = self.poll()
        before = journal.path.read_bytes()
        output = io.StringIO()
        controller = self.controller()
        with contextlib.redirect_stdout(output):
            controller.status()
        self.assertEqual(journal.path.read_bytes(), before)
        self.assertIn("未解決の実行: 1", output.getvalue())
        self.assertIn("job=job-1", output.getvalue())
        self.assertIn("保留: なし", output.getvalue())

    def test_fresh_lock_skips_cycle_and_stale_lock_is_reclaimed(self):
        lock = self.root / "factory.lock"
        lock.write_text("other poll", encoding="utf-8")
        os.utime(lock, (self.now, self.now))
        with contextlib.redirect_stdout(io.StringIO()):
            self.poll()
        self.assertTrue(lock.exists())
        self.assertFalse(self.goalie.calls)
        self.now += 3601
        self.poll()
        self.assertFalse(lock.exists())
        self.assertEqual(len(self.goalie.calls), 1)

    def test_interrupted_submission_is_not_retried(self):
        journal = self.poll()
        self.goalie.path("job-1", "pending").unlink()
        self.remove_submission_record(journal)
        journal = self.poll()
        self.assert_progress("factory:failed")
        self.assertEqual(len(self.gitlab.issue_comments), 1)
        self.assertIn("interrupted_before_submit", [event["reason"] for event in journal.events])

    def remove_submission_record(self, journal):
        journal.path.write_text(
            "".join(json.dumps(event) + "\n" for event in journal.events
                    if event["event"] != "job_submitted"), encoding="utf-8",
        )

    def test_interrupted_submission_adopts_orphan_job_by_name(self):
        journal = self.poll()
        self.remove_submission_record(journal)
        self.goalie.finish("job-1", "BRANCH: factory/issue-1")
        result = self.goalie.path("job-1", "results")
        job_id = "job-1-factory-impl-1"
        orphan = result.rename(result.with_name(f"{job_id}.md"))
        os.utime(orphan, (self.now - 5, self.now - 5))
        journal = self.poll()
        self.assert_progress("factory:mr-open")
        self.assertFalse(journal.unresolved())
        self.assertEqual(len(self.goalie.calls), 1)
        submitted = [event for event in journal.events if event["event"] == "job_submitted"]
        self.assertEqual([(event["job_id"], event["submitted_at"]) for event in submitted],
                         [(job_id, self.now - 5)])

    def test_partial_result_waits_and_missing_job_is_not_retried(self):
        self.poll()
        self.goalie.path("job-1", "pending").unlink()
        self.goalie.write("job-1", "results", "stat")
        self.now += 59
        self.assertEqual(len(self.poll().unresolved()), 1)
        self.now += 1
        journal = self.poll()
        self.assertFalse(journal.unresolved())
        self.assertEqual([event["reason"] for event in journal.events
                          if event["event"] == "job_finished"], ["missing"])
        self.assert_progress("factory:failed")
        self.poll()
        self.assertEqual(len(self.goalie.calls), 1)


class ProposalQueueTests(unittest.TestCase):
    def test_publish_preserves_proposal_and_only_cleans_up_failed_replace(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "state.json").write_text("{}", encoding="utf-8")
            queue = factory.ProposalQueue(root)
            row = {"id": "proposal-1", "title": "改善"}

            with patch.object(Path, "replace", side_effect=OSError("replace failed")):
                with self.assertRaisesRegex(OSError, "replace failed"):
                    queue.publish(row)
            self.assertEqual(list(queue.folder.iterdir()), [])

            with patch.object(Path, "unlink", side_effect=AssertionError("unexpected cleanup")):
                queue.publish(row)
            self.assertEqual(queue.read(row["id"]), row)
            self.assertEqual(list(queue.folder.iterdir()), [queue.folder / "proposal-1.json"])


class FakeTransport:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.calls = []

    def request(self, method, path, params=None, json_body=None):
        self.calls.append((method, path, params, json_body))
        return next(self.responses)


class ClientTests(unittest.TestCase):
    def test_delegated_merge_selects_sources_for_mr_and_project_endpoints(self):
        repo = "group/project"
        mr = {"state": "opened", "sha": "head", "target_branch": "release/main",
              "source_project_id": 1, "target_project_id": 1,
              "head_pipeline": {"sha": "head", "status": "success"}}
        project = {"id": 1, "merge_method": "ff", "only_allow_merge_if_pipeline_succeeds": True}
        changes = {"diff_refs": {"head_sha": "head", "base_sha": "target"},
                   "overflow": False, "changes": []}
        runner = Mock()
        runner.run.side_effect = [(0, json.dumps(response), "") for response in (
            mr, project, changes, {"commit": {"id": "target"}}, mr, {"state": "merged"},
        )]
        client = factory.ChangeWatchGitLabClient(
            runner, {"command": ["change-watch"], "config": "config", "connections": "connections",
                     "sources": {repo: {"issues": "issue-source", "merge_requests": "mr-source"}},
                     "ci_max_age_sec": 240}, "factory")
        self.assertIsNone(client.merge_if_eligible(repo, 42, "head", ["private/**"]))
        prefix = "/api/v4/projects/group%2Fproject"
        self.assertEqual([call.args[0][6:10] for call in runner.run.call_args_list], [
            ["GET", prefix + "/merge_requests/42", "--source", "mr-source"],
            ["GET", prefix, "--source", "issue-source"],
            ["GET", prefix + "/merge_requests/42/changes", "--source", "mr-source"],
            ["GET", prefix + "/repository/branches/release%2Fmain", "--source", "issue-source"],
            ["GET", prefix + "/merge_requests/42", "--source", "mr-source"],
            ["PUT", prefix + "/merge_requests/42/merge", "--source", "mr-source"],
        ])

    def test_automatic_merge_uses_fresh_head_pipeline_and_target_ancestry(self):
        mr = {"state": "opened", "sha": "head", "target_branch": "release/main",
              "source_project_id": 1, "target_project_id": 1,
              "head_pipeline": {"sha": "head", "status": "success"},
              "diff_refs": {"head_sha": "head", "base_sha": "target"}}
        project = {"id": 1, "merge_method": "ff", "only_allow_merge_if_pipeline_succeeds": True}
        changes = {"diff_refs": mr["diff_refs"], "overflow": False,
                   "changes": [{"old_path": "src/old.py", "new_path": "src/new.py"}]}
        target = {"commit": {"id": "target"}}
        with self.subTest(case="eligible"):
            transport = FakeTransport(mr, project, changes, target, mr, {"state": "merged"})
            client = factory.GitLabClient(transport)
            self.assertIsNone(client.merge_if_eligible("group/project", 42, "head", ["private/**"]))
            self.assertTrue(transport.calls[3][1].endswith("/repository/branches/release%2Fmain"))
            self.assertEqual(transport.calls[-1], ("PUT", "/projects/group%2Fproject/merge_requests/42/merge",
                                                   None, {"sha": "head"}))
        cases = [
            ([{**mr, "head_pipeline": {"sha": "other", "status": "success"}}], "CI"),
            ([{**mr, "head_pipeline": {"sha": "head", "status": "skipped"}}], "CI"),
            ([mr, project, changes, {"commit": {"id": "advanced"}}], "最新コミット"),
            ([mr, project, {**changes, "overflow": True}, target], "すべて"),
            ([mr, project, {**changes, "changes": [
                {"old_path": "private/config.yml", "new_path": "src/config.yml"}]}, target], "要確認"),
            ([mr, project, changes, target, {**mr, "sha": "another"}], "マージ直前"),
            ([mr, {**project, "merge_method": "merge"}], "GitLab 側"),
            ([mr, {**project, "automatic_rebase_enabled": True}], "GitLab 側"),
        ]
        for responses, reason in cases:
            with self.subTest(reason=reason):
                transport = FakeTransport(*responses)
                client = factory.GitLabClient(transport)
                self.assertIn(reason, client.merge_if_eligible("group/project", 42, "head", ["private/**"]))
                self.assertTrue(all(call[0] == "GET" for call in transport.calls))
        transport = FakeTransport(mr, project, changes, target, mr)
        gate = factory.SafeOutputs({"enabled": True}, ["group/project"])
        self.assertIn("safe_outputs", factory.GitLabClient(transport, gate).merge_if_eligible(
            "group/project", 42, "head", ["private/**"]))
        self.assertTrue(all(call[0] == "GET" for call in transport.calls))

    def test_approved_proposal_issue_has_retry_marker_and_configured_label(self):
        row = {"id": "pfactory123456789abc", "title": "改善", "why": "完了条件"}
        transport = FakeTransport([], {"iid": 7},
                                  [{"iid": 7, "description": "完了条件\n\n<!-- factory:proposal=pfactory123456789abc -->"}])
        client = factory.GitLabClient(transport)
        self.assertEqual(client.create_proposal_issue("group/project", row, "factory"), 7)
        self.assertEqual(client.create_proposal_issue("group/project", row, "factory"), 7)
        post, = [call for call in transport.calls if call[0] == "POST"]
        self.assertEqual(post[3]["labels"], "factory")
        self.assertIn(row["id"], post[3]["description"])

    def test_find_review_comment_matches_marker_and_sha_across_pages(self):
        matching = "<!-- factory:review run=abc sha=target -->\nレビュー結果"
        earlier = [{"body": "<!-- factory:review run=old sha=target-extra -->"},
                   {"body": "<!-- factory:review-other run=old sha=target -->"},
                   {"body": "sha=target -->"}, {"body": None}]
        transport = FakeTransport(earlier + [{}] * (100 - len(earlier)), [{"body": matching}], earlier)
        client = factory.GitLabClient(transport)
        self.assertEqual(client.find_review_comment("group/project", 42, "target"), matching)
        self.assertIsNone(client.find_review_comment("group/project", 42, "missing"))

    def test_urllib_transport_builds_authenticated_json_request(self):
        transport = factory.UrllibTransport("https://gitlab.example.test/", "dummy-token")
        with patch.object(transport.opener, "open", return_value=io.BytesIO(b'{"iid": 42}')) as open_request:
            result = transport.request("POST", "/projects/group%2Frepo/merge_requests",
                                       params={"source_branch": "test/branch"}, json_body={"title": "題名"})
        request = open_request.call_args.args[0]
        self.assertEqual(result, {"iid": 42})
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.full_url,
                         "https://gitlab.example.test/api/v4/projects/group%2Frepo/merge_requests"
                         "?source_branch=test%2Fbranch")
        self.assertEqual(request.get_header("Private-token"), "dummy-token")
        self.assertEqual(request.get_header("Content-type"), "application/json")
        self.assertEqual(json.loads(request.data), {"title": "題名"})

    def test_urllib_transport_hides_http_error_body_and_reason(self):
        transport = factory.UrllibTransport("https://gitlab.example.test", "dummy-token")
        error = HTTPError("https://gitlab.example.test", 401, "dummy-token", None,
                          io.BytesIO(b"dummy-token"))
        with patch.object(transport.opener, "open", side_effect=error):
            with self.assertRaisesRegex(factory.GitLabError, "HTTP 401") as raised:
                transport.request("GET", "/projects/group%2Frepo")
        self.assertNotIn("dummy-token", str(raised.exception))

    def test_mr_comment_exists_matches_marker_in_body(self):
        marker = "<!-- factory:review run=run sha=abc -->"
        notes = [{"body": None}, {"body": "other"}, {"body": "prefix " + marker + "\ntext"}]
        transport = FakeTransport(notes, notes)
        gitlab = factory.GitLabClient(transport)
        self.assertTrue(gitlab.mr_comment_exists("group/repo", 42, marker))
        self.assertFalse(gitlab.mr_comment_exists("group/repo", 42, marker.replace("abc", "def")))
        self.assertEqual(transport.calls, [
            ("GET", "/projects/group%2Frepo/merge_requests/42/notes", {"per_page": 100, "page": 1}, None),
        ] * 2)

    def test_mr_comment_exists_finds_marker_on_second_page(self):
        marker = "<!-- factory:review run=run sha=abc -->"
        transport = FakeTransport([{"body": None}] * 100, [{"body": marker}])
        gitlab = factory.GitLabClient(transport)
        self.assertTrue(gitlab.mr_comment_exists("group/repo", 42, marker))
        self.assertEqual(transport.calls, [
            ("GET", "/projects/group%2Frepo/merge_requests/42/notes", {"per_page": 100, "page": page}, None)
            for page in (1, 2)
        ])

    def test_list_pagination_stops_after_fifty_full_pages(self):
        transport = FakeTransport(*([[{"body": None}] * 100] * 50))
        gitlab = factory.GitLabClient(transport)
        self.assertFalse(gitlab.mr_comment_exists("group/repo", 42, "marker"))
        self.assertEqual([params["page"] for _, _, params, _ in transport.calls], list(range(1, 51)))

    def test_runner_excludes_gitlab_tokens_from_child_environment(self):
        argv = ["git", "status"]
        env = {"GITLAB_TOKEN": "primary", "GL_TOKEN": "fallback", "PATH": "/test/bin"}
        result = subprocess.CompletedProcess(argv, 0, stdout="output", stderr="")
        with patch.dict(os.environ, env, clear=True), patch("factory.subprocess.run", return_value=result) as run:
            self.assertEqual(factory.Runner().run(argv), (0, "output", ""))
            self.assertEqual(dict(os.environ), env)
        self.assertEqual(run.call_args.kwargs["env"], {
            "PATH": "/test/bin", "GH_PROMPT_DISABLED": "1", "GIT_TERMINAL_PROMPT": "0",
        })

    def test_find_job_by_name_prefers_inbox_state_order(self):
        goalie = factory.GoalieClient(NoCommands(), Path("unused"))
        with tempfile.TemporaryDirectory() as directory:
            work_dir = Path(directory)
            paths = []
            for index, state in enumerate(("pending", "running", "dispatched", "results", "done")):
                path = work_dir / ".copilot-jobs" / state / f"job-{index}-factory-impl-1.md"
                path.parent.mkdir(parents=True)
                path.touch()
                os.utime(path, (1000 + index, 1000 + index))
                paths.append(path)
            paths[0].with_name("job-factory-impl-10.md").touch()
            for index, path in enumerate(paths):
                self.assertEqual(goalie.find_job_by_name(work_dir, "factory-impl-1"),
                                 (path.stem, 1000 + index))
                path.unlink()
            self.assertIsNone(goalie.find_job_by_name(work_dir, "factory-impl-1"))

    def test_list_factory_issues_normalizes_response_and_encodes_project(self):
        transport = FakeTransport([
            {"iid": 7, "title": "要件", "description": None, "labels": ["factory", "extra"],
             "updated_at": "2026-11-26T00:00:00Z"},
        ])
        gitlab = factory.GitLabClient(transport)
        self.assertEqual(gitlab.list_factory_issues("group/sub/project", "factory"), [
            {"number": 7, "title": "要件", "body": "", "labels": [{"name": "factory"}, {"name": "extra"}],
             "updatedAt": "2026-11-26T00:00:00Z"},
        ])
        self.assertEqual(transport.calls, [
            ("GET", "/projects/group%2Fsub%2Fproject/issues",
             {"labels": "factory", "state": "opened", "per_page": 100, "page": 1}, None),
        ])

    def test_progress_label_replacement_preserves_other_labels(self):
        path = "/projects/group%2Frepo/issues/7"
        transport = FakeTransport(
            {"labels": ["factory", "factory:implementing", "extra"]}, {},
            {"labels": ["factory", "extra", "factory:mr-open"]}, {},
            {"labels": ["factory", "extra"]},
        )
        gitlab = factory.GitLabClient(transport)
        gitlab.set_progress_label("group/repo", 7, "factory:mr-open")
        gitlab.set_progress_label("group/repo", 7, None)
        gitlab.set_progress_label("group/repo", 7, None)
        self.assertEqual(transport.calls, [
            ("GET", path, None, None),
            ("PUT", path, None, {"labels": "factory,extra,factory:mr-open"}),
            ("GET", path, None, None),
            ("PUT", path, None, {"labels": "factory,extra"}),
            ("GET", path, None, None),
        ])

    def test_head_pipeline_status(self):
        for status, expected in (
            ("success", "success"),
            ("skipped", "success"),
            ("failed", "failure"),
            ("canceled", "failure"),
            ("running", "pending"),
            ("manual", "pending"),
            (None, "pending"),
        ):
            with self.subTest(status=status):
                pipeline = {"status": status} if status is not None else None
                transport = FakeTransport({"head_pipeline": pipeline})
                gitlab = factory.GitLabClient(transport)
                self.assertEqual(gitlab.mr_checks_state("group/repo", 1), expected)
                self.assertEqual(transport.calls, [
                    ("GET", "/projects/group%2Frepo/merge_requests/1", None, None),
                ])

    def test_create_draft_mr_uses_default_branch_and_draft_prefix(self):
        for title in ("題名", "Draft: 題名"):
            with self.subTest(title=title):
                transport = FakeTransport({"default_branch": "main"}, {"iid": 42})
                gitlab = factory.GitLabClient(transport)
                self.assertEqual(gitlab.create_draft_mr("group/repo", "feature", title, "本文", "factory"), 42)
                self.assertEqual(transport.calls, [
                    ("GET", "/projects/group%2Frepo", None, None),
                    ("POST", "/projects/group%2Frepo/merge_requests", None,
                     {"source_branch": "feature", "target_branch": "main", "title": "Draft: 題名",
                      "description": "本文", "labels": "factory"}),
                ])

    def test_find_mr_normalizes_first_open_match_and_draft_fields(self):
        for draft_fields, expected in (
            ({"draft": True}, True),
            ({"draft": False, "work_in_progress": True}, False),
            ({"work_in_progress": True}, True),
            ({}, False),
        ):
            with self.subTest(draft_fields=draft_fields):
                url = "https://example.test/group/repo/-/merge_requests/42"
                mr = {"iid": 42, "web_url": url, "sha": "abc", "state": "opened", **draft_fields}
                closed = {**mr, "iid": 41, "state": "closed"}
                transport = FakeTransport([closed, mr, {**mr, "iid": 43}], [closed])
                gitlab = factory.GitLabClient(transport)
                self.assertEqual(gitlab.find_mr_by_head("group/repo", "feature"),
                                 {"number": 42, "url": url, "headRefOid": "abc",
                                  "state": "OPEN", "isDraft": expected})
                self.assertIsNone(gitlab.find_mr_by_head("group/repo", "feature"))
                self.assertEqual(transport.calls, [
                    ("GET", "/projects/group%2Frepo/merge_requests",
                     {"source_branch": "feature", "state": "opened", "per_page": 100, "page": 1}, None),
                ] * 2)

    def test_mr_diff_includes_header_for_each_change(self):
        transport = FakeTransport({"changes": [
            {"old_path": "old.txt", "new_path": "new.txt", "diff": "@@ -1 +1 @@\n-old\n+new"},
            {"old_path": "rename.txt", "new_path": "renamed.txt", "diff": ""},
        ]})
        gitlab = factory.GitLabClient(transport)
        self.assertEqual(gitlab.mr_diff("group/repo", 42),
                         "diff --git a/old.txt b/new.txt\n@@ -1 +1 @@\n-old\n+new\n"
                         "diff --git a/rename.txt b/renamed.txt\n")
        self.assertEqual(transport.calls, [
            ("GET", "/projects/group%2Frepo/merge_requests/42/changes", None, None),
        ])

    def test_mr_diff_rejects_incomplete_changes(self):
        for response in ({"overflow": True}, {"overflow": False, "changes": [{"too_large": True}]}):
            with self.subTest(response=response):
                gitlab = factory.GitLabClient(FakeTransport(response))
                with self.assertRaisesRegex(factory.GitLabError, "^差分が大きすぎて取得できません$"):
                    gitlab.mr_diff("group/repo", 42)


class CliAndFormattingTests(unittest.TestCase):
    def test_fix_max_rounds_defaults_and_rejects_invalid_values(self):
        values = json.loads((SOURCE.parent / "factory.example.json").read_text(encoding="utf-8"))
        values["fix"] = {"enabled": False}
        config = factory.Config(values)
        self.assertFalse(config.fix_enabled)
        self.assertEqual(config.fix_max_rounds, 3)
        for value in (0, -1, 4, True, False, "3", 1.5, None):
            with self.subTest(value=value), self.assertRaisesRegex(factory.ConfigError, "fix.max_rounds"):
                factory.Config({**values, "fix": {"enabled": True, "max_rounds": value}})

    def test_config_rejects_invalid_limits_and_empty_repositories(self):
        values = json.loads((SOURCE.parent / "factory.example.json").read_text(encoding="utf-8"))
        for key, value in (
            ("job_timeout_sec", 0),
            ("job_timeout_sec", -1),
            ("poll_interval_sec", 0),
            ("poll_interval_sec", -1),
            ("max_concurrent", 0),
            ("max_concurrent", 1.5),
            ("repositories", []),
        ):
            with self.subTest(key=key, value=value):
                with self.assertRaisesRegex(factory.ConfigError, key):
                    factory.Config({**values, key: value})

    def test_config_accepts_nested_paths_and_rejects_invalid_segments_or_duplicate_names(self):
        values = json.loads((SOURCE.parent / "factory.example.json").read_text(encoding="utf-8"))
        config = factory.Config({**values, "repositories": ["group/sub/project"]})
        self.assertEqual(config.work_dir("group/sub/project"), (config.work_root / "project").resolve())
        for paths in (["/project"], ["group/"], ["group//project"], ["project"],
                      ["group/../x"], ["group/./x"], ["group/my project"], ["https://group/project"],
                      ["group/sub/project", "other/project"]):
            with self.subTest(paths=paths), self.assertRaises(factory.ConfigError):
                factory.Config({**values, "repositories": paths})

    def test_config_gitlab_url_precedence_and_missing_value(self):
        values = json.loads((SOURCE.parent / "factory.example.json").read_text(encoding="utf-8"))
        with patch.dict(os.environ, {"GITLAB_URL": "https://env.example.test"}, clear=True):
            self.assertEqual(factory.Config(values).gitlab_url, values["gitlab_url"])
            del values["gitlab_url"]
            self.assertEqual(factory.Config(values).gitlab_url, "https://env.example.test")
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(factory.ConfigError, "GITLAB_URL"):
                factory.Config(values)

    def test_config_rejects_gitlab_urls_with_invalid_scheme_or_missing_host(self):
        values = json.loads((SOURCE.parent / "factory.example.json").read_text(encoding="utf-8"))
        del values["gitlab_url"]
        for url in ("ftp://gitlab.example.test", "https:///path", "https://[invalid"):
            with self.subTest(url=url), patch.dict(os.environ, {"GITLAB_URL": url}):
                with self.assertRaisesRegex(factory.ConfigError, "gitlab_url"):
                    factory.Config(values)
                with self.assertRaisesRegex(factory.ConfigError, "gitlab_url"):
                    factory.Config({**values, "gitlab_url": url})

    def test_cli_reads_token_only_from_environment(self):
        values = json.loads((SOURCE.parent / "factory.example.json").read_text(encoding="utf-8"))
        values["gitlab_token"] = "ignored-dummy"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "factory.json"
            path.write_text(json.dumps(values), encoding="utf-8")
            args = ["status", "--config", str(path)]
            with patch.dict(os.environ, {}, clear=True), contextlib.redirect_stderr(io.StringIO()) as stderr:
                self.assertEqual(factory.main(args), 2)
                self.assertIn("GITLAB_TOKEN または GL_TOKEN", stderr.getvalue())
                self.assertNotIn("ignored-dummy", stderr.getvalue())
            for env, token in (
                ({"GITLAB_TOKEN": "primary-dummy", "GL_TOKEN": "fallback-dummy"}, "primary-dummy"),
                ({"GL_TOKEN": "fallback-dummy"}, "fallback-dummy"),
            ):
                with self.subTest(env=env), patch.dict(os.environ, env, clear=True):
                    with patch.object(factory, "UrllibTransport") as transport, patch.object(factory, "Controller"):
                        self.assertEqual(factory.main(args), 0)
                        transport.assert_called_once_with(values["gitlab_url"], token)

    def test_config_rejects_duplicate_resolved_work_dirs(self):
        values = json.loads((SOURCE.parent / "factory.example.json").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "first").mkdir()
            (root / "alias").symlink_to(root / "first", target_is_directory=True)
            values.update(repositories=["group/first", "group/second"], work_root=str(root))
            factory.Config(values)
            for overrides in (
                {"group/second": str(root / "alias")},
                {"group/first": str(root / "shared"),
                 "group/second": str(root / "nested" / ".." / "shared")},
            ):
                with self.subTest(overrides=overrides):
                    values["work_dirs"] = overrides
                    with self.assertRaisesRegex(factory.ConfigError, "作業フォルダが重複"):
                        factory.Config(values)

    def test_review_format(self):
        body = "FACTORY-VERDICT: major\n\n- [重大] 例\n"
        self.assertEqual(factory.parse_verdict(body), "major")
        self.assertEqual(factory.parse_verdict("FACTORY-VERDICT: clear"), "clear")
        self.assertEqual(factory.parse_verdict("判定行なし"), "clear")
        self.assertEqual(
            factory.format_review_comment("run", "abc", body),
            "<!-- factory:review run=run sha=abc -->\n"
            "## ファクトリーレビュー結果\n\n"
            "対象リビジョン: `abc`\n判定: 重大な指摘あり\n\n- [重大] 例\n",
        )

    def test_parse_verdict_major_finding_overrides_clear(self):
        body = "FACTORY-VERDICT: clear\n  - [重大] 例\n"
        self.assertEqual(factory.parse_verdict(body), "major")

    def test_parse_verdict_non_major_findings_remain_clear(self):
        body = "FACTORY-VERDICT: clear\n- [指摘] 例\n- [提案] 例\n"
        self.assertEqual(factory.parse_verdict(body), "clear")

    def test_init_and_configuration_errors(self):
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stderr(io.StringIO()):
            path = Path(directory) / "factory.json"
            args = ["--config", str(path)]
            self.assertEqual(factory.main(["init", *args]), 0)
            self.assertEqual(path.read_bytes(), (SOURCE.parent / "factory.example.json").read_bytes())
            factory.Config.load(path)
            self.assertEqual(factory.main(["init", *args]), 2)
            self.assertEqual(factory.main(["init", *args, "--force"]), 0)
            values = json.loads(path.read_text(encoding="utf-8"))
            values["repositories"] = ["group/repo", "other/repo"]
            path.write_text(json.dumps(values), encoding="utf-8")
            self.assertEqual(factory.main(["poll", *args]), 2)
            values["repositories"] = ["group/repo"]
            del values["goalie_py"]
            path.write_text(json.dumps(values), encoding="utf-8")
            self.assertEqual(factory.main(["run-once", *args]), 2)


class SafeOutputsTests(unittest.TestCase):
    repo = "group/project"
    push_url = "ssh://git@gitlab.example.test/group/project.git"

    def policy(self, *rules):
        return factory.SafeOutputs({"enabled": True, "allow": list(rules)}, [self.repo])

    def test_check_blocks_unknown_operation(self):
        with self.assertRaises(factory.PendingWrite) as pending:
            self.policy().check("unknown", self.repo, 7)
        self.assertEqual(pending.exception.fields, dict(
            operation="unknown", repository=self.repo, target=7, reason="unknown_operation"))

    def test_check_blocks_invalid_target_even_with_wildcard(self):
        gate = self.policy({"operation": "comment_issue", "repository": self.repo, "target": "*"})
        with self.assertRaises(factory.PendingWrite) as pending:
            gate.check("comment_issue", self.repo, "7/notes")
        self.assertEqual(pending.exception.fields["reason"], "unknown_target")
        self.assertIsNone(pending.exception.fields["target"])

    def test_check_blocks_missing_repository(self):
        gate = self.policy({"operation": "comment_issue", "repository": self.repo, "target": "*"})
        with self.assertRaises(factory.PendingWrite) as pending:
            gate.check("comment_issue", None, 7)
        self.assertEqual(pending.exception.fields["reason"], "undeclared_write")
        self.assertIsNone(pending.exception.fields["repository"])

    def test_invalid_safe_outputs_config_raises_config_error(self):
        values = json.loads((SOURCE.parent / "factory.example.json").read_text(encoding="utf-8"))
        for section, message in (
            ({"enabled": 1}, "safe_outputs.enabled"),
            ({"allow": [{"operation": "comment_issue", "repository": self.repo}]}, "target が必要"),
            ({"allow": [{"operation": "push", "repository": self.repo, "target": "*"}]}, "push_url が必要"),
        ):
            with self.subTest(section=section):
                with self.assertRaisesRegex(factory.ConfigError, message):
                    factory.Config({**values, "safe_outputs": section})

    def test_both_gitlab_clients_check_operation_and_target_before_sending(self):
        gate = self.policy({"operation": "comment_issue", "repository": self.repo, "target": "7"},
                           {"operation": "comment_mr", "repository": self.repo, "target": "*"})
        transport = Mock()
        direct = factory.GitLabClient(transport, gate)
        delegated = factory.ChangeWatchGitLabClient(
            NoCommands(), {"command": ["change-watch"], "config": "config", "connections": "connections",
                           "sources": {}, "ci_max_age_sec": 240}, "factory", gate)
        with patch.object(delegated, "_call") as call:
            for client, send in ((direct, transport.request), (delegated, call)):
                with self.subTest(client=type(client).__name__):
                    with self.assertRaises(factory.PendingWrite):
                        client.comment_issue(self.repo, 8, "review")
                    with self.assertRaises(factory.PendingWrite):
                        client.comment_mr(self.repo, "7/notes", "review")
                    send.assert_not_called()
                    client.comment_issue(self.repo, 7, "review")
                    client.comment_mr(self.repo, 42, "review")
                    self.assertEqual(send.call_count, 2)

    def test_push_checks_effective_destination_and_uses_single_ref(self):
        gate = self.policy({"operation": "push", "repository": self.repo, "target": "*",
                            "push_url": self.push_url})
        runner = Mock()
        git = factory.GitClient(runner, gate)
        work_dir = Path(".")
        branch = "factory/issue-7"
        for result in ((1, "", ""), (0, "unexpected\n", ""), (0, f"{self.push_url}\nunexpected\n", "")):
            with self.subTest(result=result):
                runner.reset_mock()
                runner.run.return_value = result
                with self.assertRaises(factory.PendingWrite):
                    git.push(work_dir, branch, repository=self.repo)
                runner.run.assert_called_once_with(["git", "remote", "get-url", "--push", "--all", "origin"],
                                                   work_dir)
        runner.reset_mock()
        runner.run.side_effect = [(0, self.push_url + "\n", ""), (0, "", "")]
        git.push(work_dir, branch, repository=self.repo)
        runner.run.assert_called_with(
            ["git", "-c", "remote.origin.mirror=false", "-c", "push.pushOption=", "push", "-u",
             "--no-follow-tags", "--recurse-submodules=no", "origin",
             "refs/heads/factory/issue-7:refs/heads/factory/issue-7"], work_dir)

    def test_default_keeps_the_original_push_command(self):
        runner = Mock()
        runner.run.return_value = (0, "", "")
        git = factory.GitClient(runner, factory.SafeOutputs({}, [self.repo]))
        git.push(Path("."), "factory/issue-7", repository=self.repo)
        runner.run.assert_called_once_with(["git", "push", "-u", "origin", "factory/issue-7"], Path("."))

    def test_cli_journals_pending_write_and_retries_after_declaration(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "factory.json"
            journal = root / "journal.jsonl"
            values = json.loads((SOURCE.parent / "factory.example.json").read_text(encoding="utf-8"))
            values.update(work_root=str(root), journal=str(journal),
                          safe_outputs={"enabled": True, "allow": []})
            path.write_text(json.dumps(values), encoding="utf-8")
            args = ["poll", "--config", str(path)]
            body = "review body stays in the source result"
            issue = {"iid": 7, "labels": ["factory"], "title": "example",
                     "description": "", "updated_at": "2026-11-30T00:00:00Z"}
            with patch.dict(os.environ, {"GITLAB_TOKEN": "dummy"}), contextlib.redirect_stderr(io.StringIO()), \
                    patch.object(factory, "UrllibTransport") as transport, \
                    patch.object(factory.Controller, "_advance", autospec=True) as advance:
                transport.return_value.request.return_value = [issue]
                advance.side_effect = lambda ctl, repo, item: ctl.gitlab.comment_issue(
                    repo, item["number"], body)
                self.assertEqual(factory.main(args), 5)
                self.assertEqual(factory.main(args), 5)
                self.assertTrue(all(call.args[0] == "GET"
                                    for call in transport.return_value.request.call_args_list))
                raw = journal.read_text(encoding="utf-8")
                entries = [json.loads(line) for line in raw.splitlines()]
                pending, = [entry for entry in entries if entry["event"] == "safe_output_pending"]
                self.assertEqual((pending["operation"], pending["repository"], pending["issue"], pending["target"],
                                  pending["exit_code"], entries[-1]["exit_code"]),
                                 ("comment_issue", self.repo, 7, "7", 5, 5))
                self.assertNotIn(body, raw)
                values["safe_outputs"]["allow"].append(
                    {"operation": "comment_issue", "repository": self.repo, "target": "7"})
                path.write_text(json.dumps(values), encoding="utf-8")
                self.assertEqual(factory.main(args), 0)
                transport.return_value.request.assert_called_with(
                    "POST", "/projects/group%2Fproject/issues/7/notes", json_body={"body": body})

    def test_cli_journals_pending_push_and_retries_after_declaration(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "factory.json"
            journal = root / "journal.jsonl"
            values = json.loads((SOURCE.parent / "factory.example.json").read_text(encoding="utf-8"))
            values.update(work_root=str(root), journal=str(journal),
                          safe_outputs={"enabled": True, "allow": []})
            path.write_text(json.dumps(values), encoding="utf-8")
            args = ["poll", "--config", str(path)]
            branch = "factory/issue-7"
            issue = {"iid": 7, "labels": ["factory"], "title": "example",
                     "description": "", "updated_at": "2026-11-30T00:00:00Z"}
            remote_command = ["git", "remote", "get-url", "--push", "--all", "origin"]
            with patch.dict(os.environ, {"GITLAB_TOKEN": "dummy"}), contextlib.redirect_stderr(io.StringIO()), \
                    patch.object(factory, "UrllibTransport") as transport, \
                    patch.object(factory.Controller, "_advance", autospec=True) as advance, \
                    patch.object(factory.Runner, "run") as run:
                transport.return_value.request.return_value = [issue]
                advance.side_effect = lambda ctl, repo, item: ctl.git.push(
                    root, factory.issue_branch(item["number"]), repository=repo)
                run.return_value = (0, self.push_url + "\n", "")
                self.assertEqual(factory.main(args), 5)
                run.assert_called_once_with(remote_command, root)
                raw = journal.read_text(encoding="utf-8")
                entries = [json.loads(line) for line in raw.splitlines()]
                pending, = [entry for entry in entries if entry["event"] == "safe_output_pending"]
                self.assertEqual((pending["operation"], pending["repository"], pending["issue"],
                                  pending["target"], pending["reason"], pending["exit_code"],
                                  entries[-1]["exit_code"]),
                                 ("push", self.repo, 7, branch, "undeclared_write", 5, 5))
                self.assertNotIn(self.push_url, raw)

                values["safe_outputs"]["allow"].append(
                    {"operation": "push", "repository": self.repo, "target": branch,
                     "push_url": self.push_url})
                path.write_text(json.dumps(values), encoding="utf-8")
                run.reset_mock()
                run.side_effect = [(0, self.push_url + "\n", ""), (0, "", "")]
                self.assertEqual(factory.main(args), 0)
                self.assertEqual(run.call_count, 2)
                ref = f"refs/heads/{branch}"
                run.assert_called_with(
                    ["git", "-c", "remote.origin.mirror=false", "-c", "push.pushOption=", "push", "-u",
                     "--no-follow-tags", "--recurse-submodules=no", "origin", f"{ref}:{ref}"], root)


if __name__ == "__main__":
    unittest.main()
