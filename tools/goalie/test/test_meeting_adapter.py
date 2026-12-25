import datetime as dt
import json
from pathlib import Path
import tempfile
import unittest
import io
from contextlib import redirect_stdout
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import intake
import layout
import runner
import intake_adapters
import intake_archive
import meeting_adapter as meeting
import stages
import setup_wizard
import feed_events
import goalie
import obsidian_frontend as ob
import test_feed_events


def packet(**changes):
    data = dict(schema_version=1, source="teams-meeting", scope="work", kind="transcript", event_id="occ-1",
                outlook_event_id="outlook-1", meeting_id="recurring-1", artifact_id="vtt-1", call_id="call-1",
                title="合成会議", start_at="2026-12-19T09:00:00+09:00", end_at="2026-12-19T09:30:00+09:00",
                artifact_created_at="2026-12-19T09:29:00+09:00", url="https://outlook.office.com/calendar/item/1",
                content="WEBVTT\n\n00:00:01.000 --> 00:00:03.000\n<v A>原文</v>\n")
    data.update(changes)
    return data


class AdapterTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.hub, self.src, self.root = (self.base / n for n in ("hub", "raw", "intake"))
        self.src.mkdir()
        intake.write_root(self.hub, self.root)

    def put(self, filename, **changes):
        path = self.src / filename
        path.write_text(json.dumps(packet(**changes), ensure_ascii=False), encoding="utf-8-sig")
        return path

    def test_linked_folder_does_not_bind_occurrence(self):
        self.put("one.json")
        target = self.root / "other"
        target.mkdir(parents=True)
        try:
            (self.root / meeting.SOURCE).symlink_to(target, target_is_directory=True)
        except OSError as error:
            self.skipTest(str(error))
        for dry_run in (True, False):
            counts, _ = meeting.run(self.hub, self.src, dry_run=dry_run)
            self.assertEqual(counts["保留"], 1)
        self.assertFalse(layout.place(self.hub, meeting.STATE).exists())

    def test_transcript_and_recap_share_occurrence_not_recurring_series(self):
        self.put("one.json")
        self.put("recap.json", kind="recap", artifact_id="recap-1", content={"meetingNotes": [{"title": "合成", "text": "決定"}], "actionItems": [{"title": "対応"}]})
        self.put("two.json", artifact_id="vtt-2", event_id="occ-2", call_id="call-2")
        before = {p.name: p.read_bytes() for p in self.src.iterdir()}
        counts, _ = meeting.run(self.hub, self.src, dry_run=True)
        self.assertEqual(counts["新規"], 3)
        self.assertFalse(self.root.exists())
        counts, _ = meeting.run(self.hub, self.src)
        self.assertEqual(counts["新規"], 3)
        rows = intake.scan(self.root)
        self.assertEqual(len({feed_events.event_key(i) for i in rows}), 2)
        original = {p: p.stat().st_mtime_ns for p in self.root.rglob("*.md")}
        self.assertEqual(meeting.run(self.hub, self.src)[0]["変更なし"], 3)
        self.assertEqual({p: p.stat().st_mtime_ns for p in original}, original)
        self.assertEqual({p.name: p.read_bytes() for p in self.src.iterdir()}, before)
        self.assertEqual(intake.check(self.root), [])

    def test_conflict_and_pending_bad_files_do_not_mix_occurrences(self):
        self.put("one.json")
        self.put("two.json", event_id="occ-2", artifact_id="vtt-2")
        self.put("bad.json", end_at="2026-12-19T09:30:00")
        self.put("partial.tmp")
        self.assertEqual(meeting.run(self.hub, self.src)[0]["保留"], 3)
        self.assertEqual(intake.scan(self.root), [])
        (self.src / "two.json").unlink()
        self.assertEqual(meeting.run(self.hub, self.src)[0]["新規"], 1)
        self.put("one.json", event_id="wrong")
        self.assertEqual(meeting.run(self.hub, self.src)[0]["保留"], 2)
        self.assertEqual(len(intake.scan(self.root)), 1)

    def test_call_binding_survives_removed_raw_and_intake_copy(self):
        original = self.put("one.json")
        self.assertEqual(meeting.run(self.hub, self.src)[0]["新規"], 1)
        original.unlink()
        # The binding must outlive the raw file and intake cleanup.
        for path in self.root.rglob("*.md"):
            path.unlink()
        wrong = self.put("wrong.json", kind="recap", artifact_id="recap-wrong", event_id="occ-2",
                         content={"meetingNotes": [{"text": "別の開催回"}]})
        self.assertEqual(meeting.run(self.hub, self.src)[0]["保留"], 1)
        self.assertEqual(intake.scan(self.root), [])
        wrong.unlink()
        self.put("right.json", kind="recap", artifact_id="recap-right",
                 content={"meetingNotes": [{"text": "元の開催回"}]})
        self.assertEqual(meeting.run(self.hub, self.src)[0]["新規"], 1)
        original_thread = meeting.parse(packet())["fields"]["thread_id"]
        self.assertEqual(intake.scan(self.root)[0]["thread_id"], original_thread)

    def test_binding_dry_run_and_migration(self):
        self.put("one.json")
        state = layout.place(self.hub, meeting.STATE)
        self.assertEqual(meeting.run(self.hub, self.src, dry_run=True)[0]["新規"], 1)
        self.assertFalse(state.exists())
        self.assertFalse(layout.old_path(self.hub, meeting.LOCK).exists())
        meeting.run(self.hub, self.src)
        layout.apply(self.hub, layout.plan(self.hub))
        self.assertFalse(state.exists())
        migrated = layout.place(self.hub, meeting.STATE)
        self.assertTrue(migrated.is_file())
        (self.src / "one.json").unlink()
        self.put("wrong.json", event_id="occ-2", artifact_id="vtt-2")
        self.assertEqual(meeting.run(self.hub, self.src)[0]["保留"], 1)
        self.assertEqual(len(intake.scan(self.root)), 1)

    def test_corrupt_binding_fails_closed_and_parallel_import_is_locked(self):
        self.put("one.json")
        meeting.run(self.hub, self.src)
        with runner.result_export_lock(layout.old_path(self.hub, meeting.LOCK)):
            with self.assertRaises(OSError):
                meeting.run(self.hub, self.src)
        state = layout.place(self.hub, meeting.STATE)
        state.write_text('{"version":1,"bindings":[]}', encoding="utf-8")
        self.put("other.json", artifact_id="vtt-2", event_id="occ-2")
        with self.assertRaises(ValueError):
            meeting.run(self.hub, self.src)
        self.assertEqual(len(intake.scan(self.root)), 1)

    def test_artifact_binding_without_call_id_survives_cleanup(self):
        self.put("one.json", call_id="")
        meeting.run(self.hub, self.src)
        for path in self.root.rglob("*.md"):
            path.unlink()
        self.put("one.json", call_id="", event_id="occ-2")
        self.assertEqual(meeting.run(self.hub, self.src)[0]["保留"], 1)
        self.assertEqual(intake.scan(self.root), [])

    def test_repeat_does_not_reopen_done_or_copy_same_artifact_twice(self):
        self.put("one.json")
        self.put("copy.json")
        self.assertEqual(meeting.run(self.hub, self.src, {"status": "done"})[0]["新規"], 1)
        self.assertEqual(meeting.run(self.hub, self.src)[0]["変更なし"], 1)
        self.assertEqual(intake.scan(self.root)[0]["status"], "done")

    def test_private_archive_even_if_wildcard_shared(self):
        self.put("one.json")
        self.put("recap.json", kind="recap", artifact_id="recap-1", content={"meetingNotes": [{"text": "議事録"}], "actionItems": []})
        config = self.hub / stages.CONFIG
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps({"intake": {"archive_shared": ["*:*"]}}), encoding="utf-8")
        meeting.run(self.hub, self.src)
        wiki = self.base / "wiki"
        self.assertEqual(intake_archive.run(self.hub, wiki, {"*"}, {meeting.SOURCE})["新規"], 1)
        self.assertFalse(list((wiki / "sources").rglob("*.md")))
        note, = (wiki / "private/sources").rglob("*.md")
        text = note.read_text(encoding="utf-8")
        self.assertIn("原文", text)
        self.assertIn("議事録", text)

    def test_wizard_batch_and_cli_share_contract(self):
        self.put("one.json")
        config = json.loads(setup_wizard.render_goalie_config(self.hub, self.base / "sync", self.base / "artifacts", meetings_raw=self.src))
        self.assertEqual(config["intake"]["meetings"], [self.src.as_posix()])
        specs = stages.slow_stages(self.hub, config)
        command = next(commands[0] for key, name, commands, rule in specs if key == "intake")
        self.assertIn(f"--meetings={self.src.as_posix()}", command)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(intake_adapters.main([*command[1:], "--dry-run"]), 0)
        self.assertFalse(self.root.exists())
        config_path = self.hub / stages.CONFIG
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(json.dumps(config), encoding="utf-8")
        self.assertEqual(goalie.main(["batch", "--dir", str(self.hub)]), 0)
        self.assertEqual(len(intake.scan(self.root)), 1)
        self.assertIn("meeting_adapter.py", setup_wizard.GOALIE_MODULES)

    def test_source_git_tracked_data_is_held(self):
        import shutil, subprocess
        if not shutil.which("git"):
            self.skipTest("git not installed")
        subprocess.run(["git", "init", "-q", str(self.src)], check=True)
        self.put("one.json")
        self.assertEqual(meeting.run(self.hub, self.src)[0]["保留"], 1)
        self.assertEqual(intake.scan(self.root), [])


class FeedMeetingTests(unittest.TestCase):
    setUp = test_feed_events.FeedTests.setUp
    save_policy = test_feed_events.FeedTests.save_policy
    prepare = test_feed_events.FeedTests.prepare
    sync = test_feed_events.FeedTests.sync
    events = test_feed_events.FeedTests.events

    def test_late_recap_updates_same_feed_event(self):
        self.prepare()
        src = self.inbox.parent / "meeting-raw"
        src.mkdir()
        (src / "one.json").write_text(json.dumps(packet()), encoding="utf-8")
        meeting.run(self.ws, src)
        self.sync()
        path, = self.events()
        self.assertIn("原文", path.read_text(encoding="utf-8"))
        (src / "recap.json").write_text(json.dumps(packet(kind="recap", artifact_id="recap", content={"meetingNotes": [{"text": "追加の議事録"}], "actionItems": []})), encoding="utf-8")
        meeting.run(self.ws, src)
        self.sync(test_feed_events.NOW + dt.timedelta(minutes=1))
        self.assertEqual(self.events(), [path])
        self.assertIn("追加の議事録", path.read_text(encoding="utf-8"))
        ob.Note(path).update({"propose": True})
        self.sync(test_feed_events.NOW + dt.timedelta(minutes=2))
        job, = self.box.joinpath("pending").glob(f"*-{feed_events.LABEL}.md")
        self.assertIn("追加の議事録", job.read_text(encoding="utf-8"))
