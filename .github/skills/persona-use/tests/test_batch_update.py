"""観察ログの記録（update）と一括反映（batch-update）の検証。"""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import batch_update_persona  # noqa: E402
import update_persona  # noqa: E402


class BatchUpdateTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, name, text):
        path = self.home / name
        path.write_text(text, encoding="utf-8")
        return path

    def test_unchanged_files_are_deleted(self):
        first = self.write("2026-12-25-update.md", "# ペルソナ更新 2026-12-25\n\n- 観察A\n")
        second = self.write("2026-12-26-update.md", "# ペルソナ更新 2026-12-26\n\n- 観察B\n")
        with mock.patch("builtins.print"):
            self.assertTrue(batch_update_persona.run_batch_update(self.home))
        self.assertFalse(first.exists())
        self.assertFalse(second.exists())

    def test_file_appended_after_display_is_kept(self):
        """表示してから消すまでに別セッションが追記した観察は消さずに次回へ回す。"""
        appended = self.write("2026-12-25-update.md", "# ペルソナ更新 2026-12-25\n\n- 観察A\n")
        other = self.write("2026-12-26-update.md", "# ペルソナ更新 2026-12-26\n\n- 観察B\n")

        def print_then_append(*args, **kwargs):
            if args and "観察A" in str(args[0]):
                update_persona.append_daily_log(self.home, "反映中に届いた観察", "2026-12-25")

        with mock.patch("builtins.print", side_effect=print_then_append):
            self.assertTrue(batch_update_persona.run_batch_update(self.home))
        self.assertTrue(appended.exists())
        self.assertIn("反映中に届いた観察", appended.read_text(encoding="utf-8"))
        self.assertFalse(other.exists())


class AppendDailyLogTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self.log = self.home / "2026-12-27-update.md"

    def tearDown(self):
        self._tmp.cleanup()

    def bullets(self):
        lines = self.log.read_text(encoding="utf-8").splitlines()
        return [line for line in lines if line.startswith("- ")]

    def test_multiline_observation_becomes_one_bullet(self):
        update_persona.append_daily_log(self.home, "一行目\n\n  二行目  \r\n三行目", "2026-12-27")
        self.assertEqual(self.bullets(), ["- 一行目 二行目 三行目"])

    def test_blank_observation_is_not_recorded(self):
        update_persona.append_daily_log(self.home, " \n\t ", "2026-12-27")
        self.assertFalse(self.log.exists())
        update_persona.append_daily_log(self.home, "観察", "2026-12-27")
        update_persona.append_daily_log(self.home, "", "2026-12-27")
        self.assertEqual(self.bullets(), ["- 観察"])


if __name__ == "__main__":
    unittest.main()
