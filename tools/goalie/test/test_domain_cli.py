"""Canonical operator command routes through the same stores as the legacy CLI."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import test_today_pilot


GOALIE = Path(__file__).resolve().parents[1]


def run(*args):
    return subprocess.run([sys.executable, str(GOALIE / "goalie.py"), *map(str, args)],
                          capture_output=True, text=True, encoding="utf-8", check=False)


class DomainCliTests(unittest.TestCase):
    def okay(self, *args):
        result = run(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_today_approval_replay_uses_the_same_request(self):
        fixture = test_today_pilot.TodayPilot()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        row = fixture.candidate()
        ref, version = row["candidate_id"], row["version"]
        hub = fixture.hub
        listed = json.loads(self.okay("proposal", "list", "--kind", "today", "--dir", hub))
        self.assertEqual([candidate["candidate_id"] for candidate in listed], [ref])
        displayed = json.loads(self.okay("proposal", "show", f"today:{ref}", "--dir", hub))
        self.assertEqual((displayed["version"], displayed["prompt"]), (version, row["prompt"]))
        self.assertEqual(run("proposal", "show", f"pattern:{ref}", "--dir", hub).returncode, 2)
        self.assertEqual(run("proposal", "show", f"today:{ref}", "--kind", "discovery", "--dir", hub).returncode, 2)
        self.okay("proposal", "check-source", ref, version, "--outcome", "open", "--dir", hub)
        first = self.okay("proposal", "approve", ref, version, "--dir", hub)
        self.assertEqual(self.okay("proposal", "approve", f"today:{ref}", version, "--dir", hub), first)
        job_id = json.loads(first)["request_id"]
        jobs = json.loads(self.okay("request", "list", "--dir", hub))
        self.assertEqual([job["request_id"] for job in jobs], [job_id])
        request = json.loads(self.okay("request", "--dir", hub, "show", f"request:{job_id}"))
        self.assertEqual(request["prompt"], row["prompt"])
        self.assertNotIn("result", request)
        self.assertNotIn("job_id", request)
        self.assertEqual(run("request", "done", job_id, "--dir", hub).returncode, 2)
        self.assertIn("今日", self.okay("vault", "today", "--dir", hub))
        self.assertEqual(json.loads(self.okay("request", "start", job_id, "--dir", hub))["prompt"], row["prompt"])
        result = fixture.root / "result.txt"
        result.write_text("調べた結果", encoding="utf-8")
        self.assertEqual(json.loads(self.okay("request", "finish", job_id, result, "--dir", hub))["status"], "published")
        self.assertEqual(json.loads(self.okay("request", "show", job_id, "--dir", hub))["result"], "調べた結果")
        fixture.proof(row)  # Fixed old test-clock proof is stale for the actual CLI.
        self.assertNotIn("result", json.loads(self.okay("request", "show", job_id, "--dir", hub)))
        self.assertEqual(json.loads(self.okay("request", "done", job_id, "--dir", hub))["status"], "done")

    def test_discovery_and_pattern_help_dispatch_without_rewriting_json_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            hub = Path(tmp) / "goal"
            self.okay("goal", "init", "--dir", hub)
            self.assertIn("名前", self.okay("goal", "show", "--dir", hub))
            self.assertEqual(json.loads(self.okay("proposal", "list", "--dir", hub, "--json")), [])
            self.assertEqual(run("proposals", "list", "--dir", hub).returncode, 2)
            self.assertEqual(run("today", "--dir", hub).returncode, 2)
            self.assertIn("--reservation-file", self.okay("work", "pattern", "revise", "--help"))
            self.assertEqual(self.okay("intake", "list", "--dir", hub).strip(), "[]")
            self.assertEqual(self.okay("intake", "--dir", hub, "check"), "")
            self.assertIn("usage: goalie system doctor", self.okay("system", "doctor", "--help"))
            self.assertNotIn("batch", self.okay("system", "--help"))
