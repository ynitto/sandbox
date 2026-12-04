"""Wiki への書き込み成功後にだけエピソードをアーカイブする。"""

from unittest.mock import patch

from test_store_backend import IsolatedLtm, parse_note
import consolidate_memory


class ConsolidateWikiTests(IsolatedLtm):
    def setUp(self):
        super().setUp()
        self.episodes = [self.legacy(i, f"認証記録 {i}") for i in (1, 2)]
        first = self.episodes[0]
        original = first.read_text(encoding="utf-8")
        first.write_text(original.replace('consolidated_to: ""\n', ""), encoding="utf-8")
        self.args = ("--to-wiki", "--yes", "--ids", "mem-20261201-001,mem-20261201-002")

    def test_archive_after_put(self):
        wiki = self.root / "wiki"
        self.configure(**{"wiki-use": {"backend": "folder", "store_root": str(wiki)}})
        self.run_main(consolidate_memory, *self.args)
        path, = (wiki / "atom").glob("*.md")
        note, body = parse_note(path.read_text(encoding="utf-8"))
        self.assertEqual(note["kind"], "atom")
        self.assertEqual(note["tags"], ["auth"])
        self.assertIn("認証記録 1", body)
        for path in self.episodes:
            meta, _ = parse_note(path.read_text(encoding="utf-8"))
            self.assertEqual((meta["status"], meta["consolidated_to"]), ("archived", note["title"]))

    def test_unresolved_or_failed_put_leaves_episodes_intact(self):
        originals = [path.read_bytes() for path in self.episodes]
        self.run_main(consolidate_memory, *self.args, code=1)
        self.configure(**{"wiki-use": {"backend": "folder", "store_root": str(self.root / "wiki")}})
        with patch("consolidate_memory.store_backend.store_call", side_effect=RuntimeError("put failed")):
            _, errors = self.run_main(consolidate_memory, *self.args, code=1)
            self.assertIn("put failed", errors)
        self.assertEqual([path.read_bytes() for path in self.episodes], originals)
