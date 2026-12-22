import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import intake_archive
import intake_import
import setup_wizard


class ImportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.hub = self.base / "hub"
        self.wiki = self.base / "vault/llm-wiki"
        self.src = self.base / "archive"
        self.src.mkdir()
        self.wiki.mkdir(parents=True)
        config = self.hub / intake_archive.ARCHIVE_CONFIG
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"intake": {"wiki": str(self.wiki)}}), encoding="utf-8")

    @unittest.skipUnless(shutil.which("git"), "Git is required")
    def test_copy_shared_and_private_without_intake(self):
        (self.src / "sub").mkdir()
        (self.src / "sub" / "資料.md").write_bytes("内容\r\n".encode())
        (self.src / ".gitignore").write_text("!**", encoding="utf-8")
        subprocess.run(["git", "init", "-q", str(self.wiki)], check=True)
        self.assertEqual(intake_import.run(self.hub, self.src, "legacy/team", "shared", True)["新規"], 1)
        self.assertFalse((self.wiki / "sources").exists())
        self.assertEqual(intake_import.run(self.hub, self.src, "legacy/team", "shared")["新規"], 1)
        self.assertEqual(intake_import.run(self.hub, self.src, "legacy/team", "private")["新規"], 1)
        for root in ("sources", "private/sources"):
            self.assertEqual((self.wiki / root / "legacy/team/sub/資料.md").read_bytes(), (self.src / "sub/資料.md").read_bytes())
            self.assertFalse((self.wiki / root / "legacy/team/.gitignore").exists())
        subprocess.run(["git", "-C", str(self.wiki), "add", "-A"], check=True)
        paths = subprocess.check_output(["git", "-C", str(self.wiki), "ls-files", "-z"]).decode().split("\0")
        self.assertTrue(any(path.startswith("sources/legacy/team/") for path in paths))
        self.assertFalse(any(path.startswith("private/") for path in paths))
        self.assertFalse((self.hub / ".goalie/intake.json").exists())
        self.assertEqual(intake_import.run(self.hub, self.src, "legacy/team", "private")["変更なし"], 1)

    def test_wizard_import_menu_requires_visibility_and_confirmation(self):
        (self.src / "old.md").write_text("old", encoding="utf-8")
        options = setup_wizard.Options(hub=str(self.hub))
        with patch.object(setup_wizard, "interactive", return_value=True), patch(
            "builtins.input", side_effect=["4", "", str(self.src), "history", "2", "n"]
        ):
            self.assertEqual(setup_wizard.start(options), 130)
        self.assertFalse((self.wiki / "private").exists())
        with patch.object(setup_wizard, "interactive", return_value=True), patch(
            "builtins.input", side_effect=["4", "", str(self.src), "history", "2", "y"]
        ):
            self.assertEqual(setup_wizard.start(options), 0)
        self.assertTrue((self.wiki / "private/sources/history/old.md").is_file())

    def test_reject_overwrite_traversal_and_chat_share(self):
        file = self.src / "chat.md"
        file.write_text("---\ntype: teams-chat\n---\nprivate", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "非共有"):
            intake_import.run(self.hub, file, "legacy", "shared")
        with self.assertRaises(ValueError):
            intake_import.run(self.hub, file, "../other", "private")
        self.assertEqual(intake_import.run(self.hub, file, "legacy", "private")["新規"], 1)
        file.write_text("changed", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "上書き"):
            intake_import.run(self.hub, file, "legacy", "private")
        self.assertIn("private", (self.wiki / "private/sources/legacy/chat.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
