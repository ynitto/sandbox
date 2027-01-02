"""デイリーレポートの生成・件数照合・標本・保持・非共有・削除耐性。"""
import datetime as dt
import io
import os
import unittest
from unittest import mock

import test_event_cards as cards
import test_event_removal as removal
import daily_report
import event_list
import posts
import posts_fixtures as fixtures


class DailyReportTests(unittest.TestCase):
    def scene(self):
        owner = removal.RemovalTests()
        case = owner.scene()
        self.addCleanup(owner.doCleanups)
        case.scene()
        case.judge({"plan": (cards.CARD, 4)})
        return case

    def report(self, case, day=None):
        day = day or cards.NOW.date()
        return (case.base / "reports" / f"{day.isoformat()}.md").read_text(encoding="utf-8")

    def samples(self, text):
        return [line for line in text.splitlines() if line.startswith("- 取得元 ")]

    def test_one_file_counts_samples_and_no_source_text(self):
        case = self.scene()
        for index in range(6):
            case.post(f"skip{index}", f"s{index}", f"本文SKIP{index}です", author="鈴木", posted=case.at(-15 + index))
        case.sync(cards.NOW + dt.timedelta(minutes=2))
        case.judge({f"skip{index}": (None, 1) for index in range(6)}, minute=3)
        first = self.report(case)
        case.sync(cards.NOW + dt.timedelta(minutes=4))
        second = self.report(case)
        files = sorted(p.name for p in (case.base / "reports").glob("*.md"))
        self.assertEqual(files, ["2026-12-19.md"])
        self.assertEqual(first, second)
        state = event_list.load(case.ws)
        total = sum(state["source_counts"].values())
        import posts
        self.assertEqual(total, len(posts.scan(case.ws)))
        self.assertIn(f"この時点の累計　受信総数 {total}件", first)
        for name in daily_report.BUCKETS:
            self.assertIn(f"{name} {state['source_counts'].get(name, 0)}件", first)
        self.assertEqual(sum(state["source_counts"].get(name, 0) for name in daily_report.BUCKETS), total)
        self.assertLessEqual(len(self.samples(first)), 5)
        self.assertGreaterEqual(state["source_counts"].get("対象外", 0), 6)
        self.assertEqual(len(self.samples(first)), 5)
        for hidden in ("本文SKIP", "了解です", "B 案で進めてよい", cards.CARD["ask"], "- [ ]", "INPUT["):
            self.assertNotIn(hidden, first)
        self.assertNotIn("# ", first)

    def test_samples_are_deterministic(self):
        case = self.scene()
        for index in range(6):
            case.post(f"skip{index}", f"s{index}", "定例です", posted=case.at(-12))
        case.sync(cards.NOW + dt.timedelta(minutes=2))
        case.judge({f"skip{index}": (None, 1) for index in range(6)}, minute=3)
        before = self.samples(self.report(case))
        case.sync(cards.NOW + dt.timedelta(minutes=5))
        self.assertEqual(self.samples(self.report(case)), before)

    def test_retention_keeps_ninety_days_by_filename(self):
        case = self.scene()
        folder = case.base / "reports"
        old = folder / "2026-09-19.md"
        keep = folder / "2026-09-20.md"
        other = folder / "notes.md"
        old.write_bytes(daily_report.MARKER + b"old")
        keep.write_text("残す", encoding="utf-8")
        other.write_text("対象外ファイル", encoding="utf-8")
        case.sync(cards.NOW + dt.timedelta(minutes=6))
        self.assertFalse(old.exists())
        self.assertEqual(keep.read_text(encoding="utf-8"), "残す")
        self.assertEqual(other.read_text(encoding="utf-8"), "対象外ファイル")

    def test_private_samples_only_when_vault_is_private(self):
        case = cards.CardTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.prepare()
        private = case.open_private()
        case.post("noise", "n", "了解です", posted=case.at(-18))
        case.sync()
        case.judge({"noise": (None, 1)})
        later = cards.NOW + dt.timedelta(minutes=10)
        fixtures.post_file(private, "PRIVATE-FILENAME-MARKER.md", id="secret", body="漏れてはいけない本文",
                           author="PRIVATE-AUTHOR", posted_at=case.at(-5), thread_id="sec",
                           title="PRIVATE-TITLE-MARKER")
        case.sync(later)
        case.judge({"PRIVATE-TITLE-MARKER": (None, 1), "noise": (None, 1)}, minute=11)
        hidden = self.report(case)
        scanned = posts.scan(case.ws)
        public_n = sum(item.get("visibility") == "public" for item in scanned)
        self.assertEqual(public_n, 1)
        self.assertEqual(len(scanned), 2)
        self.assertIn(f"受信総数 {public_n}件", hidden)
        self.assertNotIn(f"受信総数 {len(scanned)}件", hidden)
        reasons = event_list.load(case.ws).get("excluded_reasons") or {}
        self.assertEqual(sum(reasons.values()), 2)
        why = next(line for line in hidden.splitlines() if line.startswith("対象外の理由 "))
        self.assertEqual(sum(int(part.rsplit(" ", 1)[1][:-1]) for part in why.removeprefix("対象外の理由 ").split("、")), 1)
        for reason, count in reasons.items():
            if count > 1:
                self.assertNotIn(f"{reason} {count}件", hidden)
        leaked = event_list.parse_time(event_list.load(case.ws).get("last_received", ""))
        self.assertIsNotNone(leaked)
        self.assertEqual(leaked.replace(second=0, microsecond=0), later.astimezone().replace(second=0, microsecond=0))
        self.assertNotIn("最終受信（同期で検出）", hidden)
        self.assertNotIn(later.astimezone().strftime("%Y-%m-%d %H:%M"), hidden)
        self.assertIn("この画面には非共有の判断は出ません", hidden)
        for marker in ("PRIVATE-FILENAME-MARKER", "PRIVATE-TITLE-MARKER", "漏れてはいけない本文", "PRIVATE-AUTHOR"):
            self.assertNotIn(marker, hidden)
        self.assertNotIn("非共有 ", hidden)
        case.set_private_vault(True)
        case.sync(later + dt.timedelta(minutes=1))
        shown = self.report(case)
        self.assertIn(f"受信総数 {len(scanned)}件", shown)
        reasons = event_list.load(case.ws).get("excluded_reasons") or {}
        for reason, count in reasons.items():
            self.assertIn(f"{reason} {count}件", shown)
        self.assertIn("最終受信（同期で検出）", shown)
        self.assertIn(leaked.strftime("%Y-%m-%d %H:%M"), shown)
        self.assertNotIn("この画面には非共有の判断は出ません", shown)
        self.assertIn("PRIVATE-FILENAME-MARKER", shown)
        self.assertNotIn("漏れてはいけない本文", shown)
        self.assertNotIn("PRIVATE-TITLE-MARKER", shown)

    def test_same_content_does_not_change_mtime(self):
        case = self.scene()
        path = case.base / "reports" / "2026-12-19.md"
        self.assertTrue(path.is_file())
        old = case.base / "reports" / "2026-09-19.md"
        old.write_bytes(daily_report.MARKER + b"old")
        stamp = path.stat().st_mtime_ns - 2_000_000_000
        os.utime(path, ns=(stamp, stamp))
        before = path.stat().st_mtime_ns
        text = path.read_bytes()
        case.sync(cards.NOW + dt.timedelta(minutes=4))
        self.assertEqual(path.read_bytes(), text)
        self.assertEqual(path.stat().st_mtime_ns, before)
        self.assertFalse(old.exists())

    def test_missing_report_does_not_break_sync(self):
        case = self.scene()
        path = case.base / "reports" / "2026-12-19.md"
        self.assertTrue(path.is_file())
        path.unlink()
        case.sync(cards.NOW + dt.timedelta(minutes=7))
        self.assertTrue(path.is_file())
        self.assertTrue(event_list.load(case.ws)["sync_ok"])

    def test_failed_sync_does_not_keep_old_success(self):
        case = self.scene()
        path = case.base / "reports" / "2026-12-19.md"
        self.assertIn("受信総数", path.read_text(encoding="utf-8"))
        with mock.patch.object(event_list, "write_cards", side_effect=OSError("停止")):
            case.sync(cards.NOW + dt.timedelta(minutes=8))
        text = path.read_text(encoding="utf-8")
        self.assertIn("同期に失敗しました", text)
        self.assertNotIn("受信総数", text)
        self.assertIs(event_list.load(case.ws)["sync_ok"], False)

    def test_unmarked_files_survive_write_failure_and_prune(self):
        case = self.scene()
        paths = [case.base / "reports" / name for name in ("2026-09-19.md", "2026-12-19.md")]
        for path in paths:
            path.write_bytes(b"personal")
        case.sync()
        daily_report.failed(case.base, cards.NOW)
        for path in paths:
            self.assertEqual(path.read_bytes(), b"personal")

    def test_retraction_retries_after_marker_is_restored(self):
        case = self.scene()
        case.set_private_vault(True)
        case.sync()
        day = cards.NOW.date()
        path = daily_report.path_of(case.base, day)
        original = path.read_bytes()
        row = event_list.load(case.ws)["daily_reports"][day.isoformat()]
        path.write_bytes(b"personal")
        case.set_private_vault(False)
        tomorrow = cards.NOW + dt.timedelta(days=1)
        with mock.patch("sys.stderr", new_callable=io.StringIO) as warning:
            case.sync(tomorrow)
        self.assertEqual(path.read_bytes(), b"personal")
        self.assertEqual(event_list.load(case.ws)["daily_reports"][day.isoformat()], row)
        self.assertIn("手元で確認", warning.getvalue())

        path.write_bytes(original)
        case.sync(tomorrow)
        self.assertTrue(self.report(case).endswith(daily_report.RETRACTED))
        self.assertNotIn(day.isoformat(), event_list.load(case.ws)["daily_reports"])

    def test_retract_past_sample_on_private_or_deleted(self):
        for attrs in ({"visibility": "private"}, {"deleted": True}):
            with self.subTest(attrs):
                case = self.scene()
                case.post("skip", "s", "了解です", posted=case.at(-12))
                case.sync(cards.NOW + dt.timedelta(minutes=2))
                case.judge({"skip": (None, 1)}, minute=3)
                identity = next(i["identity"] for i in posts.scan(case.ws) if i["title"] == "skip")
                row = event_list.load(case.ws)["daily_reports"]["2026-12-19"]
                self.assertEqual(row["samples"][identity], "public")
                case.post("skip", "s", "了解です", posted=case.at(-12), **attrs)
                case.sync(cards.NOW + dt.timedelta(days=1))
                self.assertTrue(self.report(case).endswith(daily_report.RETRACTED))
                self.assertNotIn("受信総数", self.report(case))

    def test_vault_change_and_stopped_triage(self):
        case = self.scene()
        case.set_private_vault(True)
        case.sync()
        self.assertIn("最終受信", self.report(case))
        tomorrow = cards.NOW + dt.timedelta(days=1)
        case.sync(tomorrow)
        case.set_private_vault(False)
        config = case.ws / fixtures.CONFIG
        ob = event_list.ob
        ob.save(config, {**ob.read(config), "event_triage": {"enabled": False}})
        case.sync(tomorrow)
        self.assertTrue(self.report(case).endswith(daily_report.RETRACTED))
        self.assertTrue(self.report(case, tomorrow.date()).endswith(daily_report.STOPPED))

    def test_last_save_failure_does_not_publish_success(self):
        case = self.scene()
        save = event_list.ob.save

        def fail_success(path, data):
            if data.get("sync_ok") is True:
                raise OSError("保存失敗")
            save(path, data)

        with mock.patch.object(event_list.ob, "save", side_effect=fail_success):
            case.sync()
        self.assertTrue(self.report(case).endswith(daily_report.FAILED))
        self.assertFalse(event_list.load(case.ws)["sync_ok"])
