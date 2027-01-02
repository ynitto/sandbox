"""内部依頼の目的の表と、出典の重なりの読み取り専用計測。"""
from pathlib import Path
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

import internal_requests
import layout
import runner


def _hub_tree(hub: Path):
    rows = []
    for path in sorted(hub.rglob("*")):
        rel = path.relative_to(hub).as_posix()
        rows.append((rel, path.read_bytes() if path.is_file() else None))
    return rows


class PurposeTableTests(unittest.TestCase):
    def test_five_purposes_keep_current_and_legacy_labels(self):
        self.assertEqual(set(internal_requests.PURPOSES),
                         {"posts_mark", "event_triage", "knowledge_pages", "today_pilot", "discovery"})
        self.assertEqual(internal_requests.of("20270102-000000000000-000000-posts-mark"), "posts_mark")
        self.assertEqual(internal_requests.of("20270102-000000000000-000000-intake-mark"), "posts_mark")
        self.assertEqual(internal_requests.of("20270102-000000000000-000000-event-triage"), "event_triage")
        self.assertEqual(internal_requests.of("20270102-000000000000-000000-knowledge-pages"), "knowledge_pages")
        self.assertEqual(internal_requests.of("today-cand-" + "a" * 32), "today_pilot")
        self.assertEqual(internal_requests.of("today-job-" + "b" * 32), "today_pilot")
        self.assertEqual(internal_requests.of("today-job-" + "b" * 32 + "-2"), "today_pilot")
        self.assertEqual(internal_requests.of("20270102-000000000000-abcdef-goalie"), "discovery")
        self.assertIsNone(internal_requests.of("20270102-000000000000-000000-event-draft"))
        self.assertIsNone(internal_requests.of("20270102-000000000000-000000-goalie-w1"))
        self.assertTrue(internal_requests.is_intake("x-event-draft"))
        self.assertEqual(runner.INTAKE_LABELS,
                         ("-event-draft", "-event-triage", "-knowledge-pages", "-posts-mark", "-intake-mark"))
        self.assertEqual(runner.POST_BATCH_LABELS,
                         ("-posts-mark", "-intake-mark", "-event-triage", "-knowledge-pages"))
        self.assertEqual(internal_requests.PURPOSES["today_pilot"]["stages"],
                         ("candidate_generation", "investigation", "reply_draft"))
        for name, row in internal_requests.PURPOSES.items():
            for key in ("labels", "ledger", "lock", "eligible", "unknown"):
                self.assertTrue(row[key], name)

    def test_today_prefix_and_suffix_labels_match_legacy_independent_checks(self):
        prefixes = ("today-cand-", "today-job-")
        labels = ("posts-mark", "intake-mark", "event-triage", "knowledge-pages", "event-draft", "goalie")
        old_today = ("today-job-", "today-cand-")
        old_batch = ("-posts-mark", "-intake-mark", "-event-triage", "-knowledge-pages")
        old_intake = ("-event-draft", "-event-triage", "-knowledge-pages", "-posts-mark", "-intake-mark")
        for prefix in prefixes:
            for label in labels:
                job_id = prefix + "x" * 32 + "-" + label
                self.assertEqual(internal_requests.is_today(job_id), job_id.startswith(old_today), job_id)
                self.assertEqual(internal_requests.is_discovery(job_id), job_id.endswith("-goalie"), job_id)
                self.assertEqual(internal_requests.is_batch(job_id), job_id.endswith(old_batch), job_id)
                self.assertEqual(internal_requests.is_intake(job_id), job_id.endswith(old_intake), job_id)
                self.assertEqual(internal_requests.matches("today_pilot", job_id),
                                 job_id.startswith(old_today), job_id)
                self.assertEqual(internal_requests.matches("posts_mark", job_id),
                                 job_id.endswith(("-posts-mark", "-intake-mark")), job_id)
                self.assertEqual(internal_requests.matches("event_triage", job_id),
                                 job_id.endswith("-event-triage"), job_id)
                self.assertEqual(internal_requests.matches("knowledge_pages", job_id),
                                 job_id.endswith("-knowledge-pages"), job_id)
                self.assertEqual(internal_requests.matches("discovery", job_id),
                                 job_id.endswith("-goalie"), job_id)

    def test_overlap_counts_shared_sources_without_writing(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        hub = Path(tmp.name)
        (hub / ".goalie/discovery").mkdir(parents=True)
        (hub / ".goalie").mkdir(exist_ok=True)
        marks = hub / ".goalie/discovery/posts-marks.json"
        marks.write_text('{"pending":{"items":[{"identity":"teams:general:a"}]}}', encoding="utf-8")
        triage = hub / ".goalie/event-triage.json"
        triage.write_text('{"pending":{"events":[{"identities":["teams:general:a","teams:general:b"]}]}}',
                          encoding="utf-8")
        before = _hub_tree(hub)
        report = internal_requests.overlap(hub)
        self.assertEqual(report["sources"], 1)
        self.assertEqual(report["pairs"], {"event_triage+posts_mark": 1})
        self.assertEqual(_hub_tree(hub), before)
        self.assertIn("複数目的 1 件", internal_requests.doctor_lines(hub)[0])
        self.assertNotIn("teams:general:a", internal_requests.doctor_lines(hub)[0])
        self.assertEqual(_hub_tree(hub), before)

    def test_overlap_reads_migrated_ledger_places(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        hub = Path(tmp.name)
        (hub / ".goalie/discovery").mkdir(parents=True)
        (hub / ".goalie/ledger").mkdir(parents=True)
        (hub / ".goalie/layout.json").write_text('{"version": 2}', encoding="utf-8")
        self.assertTrue(layout.migrated(hub))
        marks = hub / ".goalie/discovery/posts-marks.json"
        marks.write_text('{"pending":{"items":[{"identity":"teams:general:a"}]}}', encoding="utf-8")
        triage = layout.at(hub, ".goalie/event-triage.json")
        pages = layout.at(hub, ".goalie/knowledge-pages.json")
        self.assertEqual(triage, hub / ".goalie/ledger/event-triage.json")
        self.assertEqual(pages, hub / ".goalie/ledger/knowledge-pages.json")
        self.assertFalse((hub / ".goalie/event-triage.json").exists())
        self.assertFalse((hub / ".goalie/knowledge-pages.json").exists())
        triage.write_text('{"pending":{"events":[{"identities":["teams:general:a"]}]}}', encoding="utf-8")
        pages.write_text('{"pending":{"hashes":{"teams:general:b":"h"}}}', encoding="utf-8")
        before = _hub_tree(hub)
        report = internal_requests.overlap(hub)
        self.assertEqual(report["sources"], 1)
        self.assertEqual(report["pairs"], {"event_triage+posts_mark": 1})
        self.assertEqual(report["by_purpose"]["knowledge_pages"], 1)
        self.assertEqual(_hub_tree(hub), before)

    def test_doctor_lines_survive_deeply_nested_ledger(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        hub = Path(tmp.name)
        (hub / ".goalie").mkdir()
        nested = '{"a":' * 20000 + "1" + "}" * 20000
        (hub / ".goalie/event-triage.json").write_text(nested, encoding="utf-8")
        lines = internal_requests.doctor_lines(hub)
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith(("正常 ", "警告 ")))
