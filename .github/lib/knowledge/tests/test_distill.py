"""蒸留候補の CLI 契約を検証する。"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

STORE = Path(__file__).resolve().parents[1] / "knowledge_store.py"


class DistillTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "notes"
        self.meta = self.root / "meta"
        self.meta.mkdir(parents=True)

    def cli(self, *args, code=0, with_root=True):
        root = ["--root", str(self.root)] if with_root else []
        result = subprocess.run([sys.executable, str(STORE), *root, *args],
                                capture_output=True, encoding="utf-8")
        self.assertEqual(result.returncode, code, result.stderr)
        if code:
            self.assertEqual(result.stdout, "")
            return json.loads(result.stderr)["error"]
        return json.loads(result.stdout)

    def write_log(self, content):
        (self.meta / "log.md").write_text(content, encoding="utf-8")

    def test_normalization_boundaries_and_order(self):
        self.write_log("# ログ\n\n"
                       "- 2026-12-03 09:00   Straße\t  CHECK  \n"
                       "- 2026-12-02 09:00  strasse check\n"
                       "- 2026-12-01 09:00 STRASSE CHECK\n"
                       "- 2026-12-02 09:00 retry once\n"
                       "- 2026-12-03 09:00 Retry Once\n"
                       "- 2026-12-01 09:00 pin version\n"
                       "- 2026-12-02 09:00 Pin Version\n"
                       "- 2026-12-01 09:00 once only\n"
                       "- 2026-11-31 09:00 once only\n")
        candidates = self.cli("distill")["candidates"]
        self.assertEqual([(c["observation"], c["count"], c["suggestion"]) for c in candidates],
                         [("strasse check", 3, "hook"), ("pin version", 2, "skill"),
                          ("retry once", 2, "skill")])
        self.assertEqual(candidates[0], {
            "observation": "strasse check", "count": 3, "suggestion": "hook",
            "first_seen": "2026-12-01", "last_seen": "2026-12-03",
            "sources": [{"date": "2026-12-03", "line": 3}, {"date": "2026-12-02", "line": 4},
                        {"date": "2026-12-01", "line": 5}],
        })

    def test_whitespace_only_observation_is_ignored(self):
        self.write_log("- 2026-12-01 09:00    \n")
        self.assertEqual(self.cli("distill", "--skill-threshold", "1"), {"candidates": []})

    def test_equal_count_and_first_seen_follow_log_order(self):
        self.write_log("- 2026-12-02 09:00 zebra\n"
                       "- 2026-12-01 09:00 apple\n"
                       "- 2026-12-01 10:00 zebra\n"
                       "- 2026-12-02 10:00 apple\n")
        candidates = self.cli("distill")["candidates"]
        self.assertEqual([(c["observation"], c["count"], c["first_seen"]) for c in candidates],
                         [("zebra", 2, "2026-12-01"), ("apple", 2, "2026-12-01")])

    def test_since_and_custom_thresholds(self):
        self.write_log("- 2026-12-01 09:00 learn\n- 2026-12-02 09:00 learn\n"
                       "- 2026-12-03 09:00 learn\n")
        candidate, = self.cli("distill", "--since", "2026-12-02", "--skill-threshold", "1",
                              "--hook-threshold", "2")["candidates"]
        self.assertEqual((candidate["count"], candidate["suggestion"], candidate["first_seen"]),
                         (2, "hook", "2026-12-02"))
        for date in ("2026-02-29", "2026-1-01", ""):
            with self.subTest(date=date):
                self.assertIn("--since", self.cli("distill", "--since", date, code=2))
        self.assertIn("--hook-threshold", self.cli("distill", "--hook-threshold", "0", code=2))

    def test_proposals_are_suppressed_unless_requested(self):
        log = '- 2026-12-01 09:00 Use "quotes"\n- 2026-12-02 09:00 use "quotes"\n'
        self.write_log(log)
        first, = self.cli("distill")["candidates"]
        path = self.meta / "distill.md"
        history = path.read_text(encoding="utf-8")
        self.assertEqual(len(history.splitlines()), 1)
        entry = json.loads(history.removeprefix("- "))
        self.assertRegex(entry.pop("date"), r"^\d{4}-\d{2}-\d{2}$")
        self.assertEqual(entry, {key: first[key] for key in ("observation", "count", "suggestion")})
        lock = self.meta / "distill.lock"
        lock.unlink()
        self.write_log(log + '- 2026-12-03 09:00 USE "QUOTES"\n')
        self.assertEqual(self.cli("distill"), {"candidates": []})
        replay, = self.cli("distill", "--include-proposed")["candidates"]
        self.assertEqual((replay["count"], replay["suggestion"]), (3, "hook"))
        self.assertEqual(path.read_text(encoding="utf-8"), history)
        self.assertFalse(lock.exists())

    def test_missing_or_empty_log(self):
        self.assertEqual(self.cli("distill"), {"candidates": []})
        self.write_log("")
        self.assertEqual(self.cli("distill"), {"candidates": []})
        self.assertFalse((self.meta / "distill.md").exists())

    def test_invalid_utf8_in_log_or_history_is_a_file_error(self):
        log = "- 2026-12-01 09:00 learn\n- 2026-12-02 09:00 learn\n"
        for filename in ("log.md", "distill.md"):
            with self.subTest(filename=filename):
                self.write_log(log)
                (self.meta / filename).write_bytes(b"\xff")
                self.cli("distill", code=1)

    def test_obsidian_requires_explicit_wiki_root(self):
        message = "obsidian バックエンドの distill には Wiki ルート（--obsidian-wiki-root 付きの --root）が必要です"
        self.assertEqual(self.cli("--backend", "obsidian", "distill", with_root=False, code=2), message)
        self.assertEqual(self.cli("--backend", "obsidian", "distill", code=2), message)
        self.write_log("- 2026-12-01 09:00 learn\n- 2026-12-02 09:00 learn\n")
        candidate, = self.cli("--backend", "obsidian", "--obsidian-wiki-root", "--vault-py",
                              "/missing/vault.py", "distill")["candidates"]
        self.assertEqual(candidate["observation"], "learn")
