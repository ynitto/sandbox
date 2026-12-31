"""依頼単位のトークンと、別プロセスの CLI 間での受け渡しを確かめる。"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import runner as job  # noqa: E402


class JobScopeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.box = job.box_of(self.work)
        # ハブ自身の作業は 1 通で渡す形（トークンの扱いを見るテスト。1 手ずつは test_workspace_hooks）
        self.box.mkdir(parents=True, exist_ok=True)
        (self.box / job.TARGETS).write_text(json.dumps({"targets": {}, "hub_steps": False}), encoding="utf-8")

    def cli(self, command, *args, goalie=False, code=0):
        prefix = [str(Path(job.__file__).with_name("goalie.py")), "job"] if goalie else [job.__file__]
        if command.startswith("system "):   # 人が使う操作（goalie system jobs / targets）
            prefix, command, args = [str(Path(job.__file__).with_name("goalie.py")), *command.split()[:-1]], command.split()[-1], args
        result = subprocess.run([sys.executable, *prefix, command, "--dir", str(self.work), *args],
                                capture_output=True, text=True, encoding="utf-8", timeout=10)
        self.assertEqual(result.returncode, code, result.stderr)
        return result.stdout

    def token_in(self, text):
        match = re.search(r" --token ([A-Za-z0-9_-]+)", text)
        self.assertIsNotNone(match)
        return match.group(1)

    def scoped_job(self, **kwargs):
        job_id = job.submit(self.box, "依頼本文", scoped=True, **kwargs)
        self.assertEqual(job.claim_next(self.box), job_id)
        token = self.token_in(job.job_text(self.box, job_id, "<CMD>", 0, 0, "python"))
        return job_id, token

    def assert_finish_rejected(self, job_id, token, reason):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.assertFalse(job.finish(self.box, job_id, "ok", "報告", token=token))
        self.assertIn(reason, stderr.getvalue())
        self.assertFalse((self.box / "results" / f"{job_id}.md").exists())
        self.assertTrue((self.box / "running" / f"{job_id}.md").is_file())

    def test_plaintext_is_absent_from_metadata_and_correct_token_finishes(self):
        before = datetime.now(timezone.utc)
        job_id = job.submit(self.box, "依頼本文", scoped=True, stale_sec=60)
        after = datetime.now(timezone.utc)
        path = self.box / "pending" / f"{job_id}.md"
        pending = path.read_text(encoding="utf-8")
        self.assertEqual(job.claim_next(self.box), job_id)
        token = self.token_in(job.job_text(self.box, job_id, "<CMD>", 0, 0, "python"))
        self.assertNotIn(token, pending)
        scope = job.job_meta(self.box, "running", job_id)["scope"]
        self.assertEqual(scope["agent_id"], job_id)
        self.assertEqual(scope["actions"], ["finish"])
        self.assertIsNone(scope["target"])
        expires_at = datetime.fromisoformat(scope["expires_at"])
        self.assertLessEqual(before + timedelta(seconds=60), expires_at)
        self.assertLessEqual(expires_at, after + timedelta(seconds=60))
        self.assertEqual(scope["token_sha256"], hashlib.sha256(token.encode()).hexdigest())
        self.assertTrue(job.finish(self.box, job_id, "ok", "報告", token=token))
        self.assertNotIn(token, (self.box / "done" / path.name).read_text(encoding="utf-8"))

    def test_corrupt_job_header_fails_closed(self):
        job_id, token = self.scoped_job()
        path = self.box / "running" / f"{job_id}.md"
        _, body = job.split_meta(path.read_text(encoding="utf-8"))
        path.write_text("<!-- copilot-app-job: {broken} -->\n" + body, encoding="utf-8")
        self.assert_finish_rejected(job_id, token, "scope の設定が不正")

    def test_result_export_preserves_destination_created_during_export(self):
        job_id = job.submit(self.box, "依頼本文")
        self.assertEqual(job.claim_next(self.box), job_id)
        artifact = self.work.resolve() / "artifact.txt"
        artifact.write_text("artifact", encoding="utf-8")
        self.assertTrue(job.finish(self.box, job_id, "ok", "報告", artifacts=[str(artifact)]))
        outbox = self.work.resolve() / "outbox"
        path = outbox / "req.result.json"
        publish = job.publish_new_file

        def concurrent_write(temporary, destination):
            if destination == path:
                path.write_bytes(b"existing")
            publish(temporary, destination)

        summary = {key: [] for key in ("pending", "exported", "skipped", "conflicts")}
        ledger = {}
        with patch.object(job, "publish_new_file", side_effect=concurrent_write):
            job.export_job_result(self.box, outbox, "req", job_id, ledger, summary, self.work.resolve(), outbox)
        self.assertEqual(path.read_bytes(), b"existing")
        self.assertEqual(summary["conflicts"], ["req"])
        self.assertEqual(ledger, {})

    def test_incorrect_and_missing_tokens_are_rejected(self):
        job_id, _ = self.scoped_job()
        for token in ("wrong", ""):
            with self.subTest(token=token):
                self.assert_finish_rejected(job_id, token, "一致しません")

    def test_expired_token_is_rejected(self):
        job_id, token = self.scoped_job()
        path = self.box / "running" / f"{job_id}.md"
        meta, body = job.split_meta(path.read_text(encoding="utf-8"))
        meta["scope"]["expires_at"] = "2000-01-01T00:00:00+00:00"
        path.write_text(job.meta_line(meta) + body, encoding="utf-8")
        self.assert_finish_rejected(job_id, token, "期限が切れています")
        self.assertIn("期限が切れています", job.route(self.box, job_id, None, token=token))

    def test_route_token_cannot_finish_and_is_rotated_at_handoff(self):
        target = self.work / "target"
        target.mkdir()
        self.cli("system targets add", "--name", "target", "--to", str(target))
        data = json.loads((self.box / job.TARGETS).read_text(encoding="utf-8"))
        data["targets"]["target"]["steps"] = False   # 1 通で渡す形の完了トークン（1 手ずつは test_job_step）
        (self.box / job.TARGETS).write_text(json.dumps(data), encoding="utf-8")
        choices = {"default": "target", "choices": {"target": {"dir": str(target)}}}
        job_id, token = self.scoped_job(to=job.AUTO, choices=choices)
        original_scope = job.job_meta(self.box, "running", job_id)["scope"]
        self.assertEqual(original_scope["actions"], ["route"])
        self.assert_finish_rejected(job_id, token, "finish の権限がありません")
        self.assertIn("一致しません", job.route(self.box, job_id, "target", token="wrong"))
        handoff = self.cli("route", "--id", job_id, "--to", "target", "--token", token)
        finish_token = self.token_in(handoff)
        self.assertNotEqual(token, finish_token)
        self.assertRegex(handoff, rf"report --dir \S+ --ticket t[0-9a-f]{{16}} --token {finish_token}\n")
        scope = job.job_meta(self.box, "running", job_id)["scope"]
        self.assertEqual(scope["actions"], ["finish"])
        self.assertEqual(scope["target"], str(target.resolve()))
        self.assertEqual(scope["expires_at"], original_scope["expires_at"])
        self.assert_finish_rejected(job_id, token, "一致しません")
        self.cli("dispatched", "--id", job_id, "--failed", "失敗", code=job.EXIT_USAGE)
        self.cli("dispatched", "--id", job_id, "--token", finish_token)
        self.cli("finish", "--id", job_id, "--status", "ok", "--token", finish_token)

    def test_dispatched_requires_finish_token(self):
        target = self.work / "target"
        target.mkdir()
        self.cli("system targets add", "--name", "target", "--to", str(target))
        job_id = job.submit(self.box, "依頼本文", to=str(target), scoped=True)
        handoff = self.cli("next")
        commands = [line.strip() for line in handoff.split("--- 渡す依頼 ---")[0].splitlines() if " report --dir " in line]
        self.assertEqual(len(commands), 1)
        token = self.token_in(commands[0])
        ticket = re.search(r"--ticket (t[0-9a-f]{16})", commands[0])[1]
        running = self.box / "running" / f"{job_id}.md"
        dispatched = self.box / "dispatched" / running.name
        original = running.read_bytes()
        (self.box / "tmp" / f"{job_id}.{ticket}.md").write_text("OK\n", encoding="utf-8")
        for token_args in (("--token", "wrong"), ()):
            with self.subTest(token_args=token_args):
                self.cli("dispatched", "--id", job_id, *token_args, code=job.EXIT_USAGE)
                self.cli("report", "--ticket", ticket, *token_args, code=job.EXIT_USAGE)
                self.assertEqual(running.read_bytes(), original)
                self.assertFalse(dispatched.exists())
                self.assertFalse((self.box / "results" / running.name).exists())
        self.cli("report", "--ticket", ticket, "--token", token)
        self.assertFalse(running.exists())
        moved_meta, moved_body = job.split_meta(dispatched.read_text(encoding="utf-8"))
        original_meta, original_body = job.split_meta(original.decode("utf-8").replace("\r\n", "\n"))
        self.assertEqual(moved_meta.pop("applied"), {"dispatch": ticket})
        self.assertEqual((moved_meta, moved_body), (original_meta, original_body))

    def test_scoped_route_reject_writes_result(self):
        choices = {"configured_route": True, "choices": {"target": {"dir": str(self.work)}}}
        job_id, token = self.scoped_job(to=job.AUTO, choices=choices)
        self.cli("route", "--id", job_id, "--reject", "--why", "対象外", "--token", token)
        result = (self.box / "results" / f"{job_id}.md").read_text(encoding="utf-8")
        self.assertEqual(job.parse_result(result), ("failed", "振り先が決まりませんでした: 対象外"))

    def test_unscoped_job_finishes_without_token(self):
        job_id = job.submit(self.box, "依頼本文")
        self.assertEqual(job.claim_next(self.box), job_id)
        self.assertTrue(job.finish(self.box, job_id, "ok", "報告"))

    def test_export_includes_scope_summary_only(self):
        job_id, token = self.scoped_job()
        scope = job.job_meta(self.box, "running", job_id)["scope"]
        token_hash = scope["token_sha256"]
        self.assertTrue(job.finish(self.box, job_id, "ok", f"報告 {token} {token_hash}", token=token))
        ledger = self.work / "submitted.json"
        ledger.write_text(json.dumps({"req": {"job": job_id}}), encoding="utf-8")
        outbox = self.work / "outbox"
        args = ("--ledger", str(ledger), "--outbox", str(outbox))
        self.assertEqual(json.loads(self.cli("system jobs export", *args))["exported"], ["req"])
        raw = (outbox / "req.result.json").read_text(encoding="utf-8")
        self.assertEqual(json.loads(raw)["scope"],
                         {key: scope[key] for key in ("agent_id", "actions", "target", "expires_at")})
        for secret in (token, token_hash, "token_sha256", "scope_endpoint"):
            self.assertNotIn(secret, raw)
        self.assertEqual(json.loads(self.cli("system jobs export", *args))["skipped"], ["req"])

    def test_goalie_run_next_dispatched_and_finish_use_separate_processes(self):
        job_id = self.cli("run", "--prompt", "依頼本文", "--no-wait", "--scoped", "--stale", "60",
                          goalie=True).strip()
        token = self.token_in(self.cli("next"))
        self.cli("dispatched", "--id", job_id, code=job.EXIT_USAGE)
        self.cli("dispatched", "--id", job_id, "--token", token)
        self.cli("start", "--id", job_id, code=job.EXIT_USAGE)
        self.cli("start", "--id", job_id, "--token", token)
        self.cli("finish", "--id", job_id, "--status", "ok", code=job.EXIT_USAGE)
        self.cli("finish", "--id", job_id, "--status", "ok", "--token", token)
        self.assertTrue((self.box / "results" / f"{job_id}.md").is_file())
