"""--read-only の検索は、索引も access_count も書かない（goalie のハブの作業が使う形）。"""

from test_store_backend import IsolatedLtm, recall_memory


class RecallReadOnlyTests(IsolatedLtm):
    def snapshot(self):
        return {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

    def test_read_only_search_writes_nothing_even_without_an_index(self):
        path = self.legacy(1, "認証のローカル記憶")
        before = self.snapshot()
        output, _ = self.run_main(recall_memory, "--read-only", "--no-track", "--scope", "all", "--no-hybrid",
                                  "--limit", "3", "--", "認証")
        self.assertIn("認証のローカル記憶", output)
        self.assertEqual(self.snapshot(), before)
        self.assertIn("access_count: 3", path.read_text(encoding="utf-8"))

    def test_read_only_implies_no_track_and_skips_the_shared_fallback(self):
        self.legacy(1, "認証のローカル記憶")
        before = self.snapshot()
        output, _ = self.run_main(recall_memory, "--read-only", "--no-hybrid", "--", "認証")
        self.assertIn("認証のローカル記憶", output)
        output, _ = self.run_main(recall_memory, "--read-only", "--no-hybrid", "--", "存在しない語")
        self.assertNotIn("shared を検索します", output)
        self.assertEqual(self.snapshot(), before)

    def test_plain_search_still_builds_the_index(self):
        self.legacy(1, "認証のローカル記憶")
        before = self.snapshot()
        self.run_main(recall_memory, "--no-track", "--no-hybrid", "--", "認証")
        self.assertNotEqual(self.snapshot(), before)
