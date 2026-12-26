"""today_common.reject_link: リンクだけを断り、Windows の短い名前などの綴りの違いでは断らない。"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from today_common import reject_link


class RejectLinkTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_a_plain_path_passes_even_when_resolve_spells_it_differently(self):
        path = self.root / "hub" / "goalie.json"
        path.parent.mkdir()
        path.write_text("{}", encoding="utf-8")
        real = Path.resolve
        # Windows の RUNNER~1 のように、リンクが無くても resolve() が別の綴りを返す場合
        with patch.object(Path, "resolve", lambda self, strict=False: Path(str(real(self, strict)).upper())):
            reject_link(path)
            reject_link(self.root / "hub" / "absent.json")

    def test_links_and_parent_steps_are_refused(self):
        target = self.root / "real"
        target.mkdir()
        (target / "goalie.json").write_text("{}", encoding="utf-8")
        link_dir = self.root / "linked"
        try:
            link_dir.symlink_to(target, target_is_directory=True)
            (self.root / "file.json").symlink_to(target / "goalie.json")
        except OSError:
            self.skipTest("リンクを作れない環境")
        for path in (link_dir / "goalie.json", self.root / "file.json", self.root / "real" / ".." / "real" / "goalie.json"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                reject_link(path)


if __name__ == "__main__":
    unittest.main()
