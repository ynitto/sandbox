"""配布コピー検査の正常系、内容差分、欠落を検証する。"""
from contextlib import redirect_stdout
import io
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check_knowledge_store_copies as checker


class KnowledgeStoreCopiesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / ".github/lib/knowledge/knowledge_store.py"
        self.copies = {
            name: self.root / ".github/skills" / name / "scripts/knowledge_store.py"
            for name in ("ltm-use", "wiki-use", "obsidian-use", "moltbook-use")
        }
        for path in [self.source, *self.copies.values()]:
            path.parent.mkdir(parents=True)
            path.write_bytes(b"# source\n")

    def check(self):
        output = io.StringIO()
        with redirect_stdout(output):
            status = checker.main(self.root)
        return status, output.getvalue()

    def test_all_copies_match(self):
        self.assertEqual(self.check()[0], 0)

    def test_reports_every_mismatched_or_missing_copy_without_writing(self):
        changed = [self.copies[name] for name in ("ltm-use", "obsidian-use")]
        missing = [self.copies[name] for name in ("wiki-use", "moltbook-use")]
        for path in changed:
            path.write_bytes(b"# source\r\n")
        for path in missing:
            path.unlink()
        status, output = self.check()
        self.assertEqual(status, 1)
        for path in changed + missing:
            self.assertIn(path.relative_to(self.root).as_posix(), output)
        for path in changed:
            self.assertEqual(path.read_bytes(), b"# source\r\n")
        for path in missing:
            self.assertFalse(path.exists())

    def test_rejects_copy_symlink_to_source(self):
        path = self.copies["ltm-use"]
        path.unlink()
        path.symlink_to(self.source)

        status, output = self.check()

        self.assertEqual(status, 1)
        self.assertIn(path.relative_to(self.root).as_posix(), output)
        self.assertIn("シンボリックリンク", output)
        self.assertEqual(path.readlink(), self.source)

    def test_reports_missing_source(self):
        self.source.unlink()
        status, output = self.check()
        self.assertEqual(status, 1)
        self.assertIn(self.source.relative_to(self.root).as_posix(), output)
