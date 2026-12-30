"""Exercise the public Goalie CLI used by the Dagu job-status example."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

GOALIE = Path(__file__).resolve().parents[1] / "goalie.py"
STATES = ("pending", "running", "dispatched", "done", "results")
FIRST = "20261208-090000123456-aa0001"
SECOND = "20261208-100000123456-bb0002"
THIRD = "20261208-110000123456-cc0003"


class JobReports(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.hub = Path(self.temp.name)
        self.box = self.hub / ".copilot-jobs"

    def status(self, *args):
        return subprocess.run(
            [sys.executable, str(GOALIE), "system", "jobs", "show", "--dir", str(self.hub), *args],
            encoding="utf-8", capture_output=True, timeout=10,
        )

    def initialize(self, box=None):
        for state in STATES:
            ((box or self.box) / state).mkdir(parents=True)

    def test_missing_and_empty_directories_are_distinct_and_read_only(self):
        report = self.status("--format", "json")
        self.assertEqual(report.returncode, 0, report.stderr)
        data = json.loads(report.stdout)
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(data["states"]["pending"], {"available": False, "count": None, "recent": []})
        self.assertFalse(self.box.exists())
        self.assertIn("未作成", self.status("--format", "markdown").stdout)

        override = self.hub / "other box"
        self.initialize(override)
        report = self.status("--format", "json", "--box", str(override))
        self.assertEqual(report.returncode, 0, report.stderr)
        self.assertTrue(all(s == {"available": True, "count": 0, "recent": []}
                            for s in json.loads(report.stdout)["states"].values()))
        self.assertFalse(self.box.exists())

    def test_snapshot_uses_result_header_and_never_outputs_payloads(self):
        self.initialize()
        label = "private-label"
        title = f"{SECOND}-{label}.md"
        (self.box / "pending" / title).write_text(
            '<!-- copilot-app-job: {"to": "private-target-path"} -->\nprivate-prompt',
            encoding="utf-8",
        )
        (self.box / "done" / f"{FIRST}.md").write_text("private-prompt", encoding="utf-8")
        for stem, payload in (
            (FIRST, "status: ok\n\nprivate-report"),
            (SECOND, "status: failed\n\nprivate-report"),
            (THIRD, "unrecognized\nstatus: ok\nprivate-report"),
            ("private-legacy-name", "status: failed\nprivate-report"),
        ):
            (self.box / "results" / f"{stem}.md").write_text(payload, encoding="utf-8")
        (self.box / "results" / "not-a-file.md").mkdir()
        report = self.status("--format", "json", "--last", "10")
        self.assertEqual(report.returncode, 0, report.stderr)
        states = json.loads(report.stdout)["states"]
        self.assertEqual(states["pending"]["recent"], [{"ref": SECOND}])
        self.assertEqual(states["done"]["count"], 1)
        self.assertEqual(states["results"], {"available": True, "count": 4, "recent": [
            {"ref": THIRD, "outcome": "unknown"},
            {"ref": SECOND, "outcome": "failed"},
            {"ref": FIRST, "outcome": "ok"},
            {"ref": None, "outcome": "failed"},
        ]})
        markdown = self.status("--format", "markdown", "--last", "10")
        self.assertEqual(markdown.returncode, 0, markdown.stderr)
        self.assertIn(f"`{SECOND}` — failed", markdown.stdout)
        self.assertIn("| `results` | 4 |", markdown.stdout)
        for output in (report.stdout, markdown.stdout):
            self.assertNotIn("private-", output)
            self.assertNotIn(str(self.hub), output)
        default = self.status()
        self.assertEqual(default.returncode, 0, default.stderr)
        self.assertIn(f"{SECOND}-{label}  → private-target-path", default.stdout)

    def test_limit_is_per_directory_and_zero_means_counts_only(self):
        self.initialize()
        for ident in (FIRST, SECOND, THIRD):
            (self.box / "pending" / f"{ident}.md").touch()
        (self.box / "pending" / "legacy.md").touch()
        for limit, expected in (("1", [{"ref": THIRD}]), ("0", [])):
            report = self.status("--format", "json", "--last", limit)
            self.assertEqual(report.returncode, 0, report.stderr)
            pending = json.loads(report.stdout)["states"]["pending"]
            self.assertEqual(pending["count"], 4)
            self.assertEqual(pending["recent"], expected)
        self.assertEqual(self.status("--format", "json", "--last", "-1").returncode, 2)

    def test_invalid_state_directory_fails_instead_of_reporting_zero(self):
        self.box.mkdir()
        (self.box / "pending").write_text("not a directory", encoding="utf-8")
        report = self.status("--format", "markdown")
        self.assertEqual(report.returncode, 1)
        self.assertEqual(report.stdout, "")
        self.assertIn("pending:", report.stderr)
        self.assertNotIn(str(self.hub), report.stderr)
