"""--read-only の検索は、索引も access_count も書かない（goalie のハブの作業が使う形）。"""

from test_store_backend import IsolatedLtm, recall_memory


class RecallReadOnlyTests(IsolatedLtm):
    def setUp(self):
        super().setUp()
        self.addCleanup(recall_memory.memory_utils.set_read_only, False)   # main は同じプロセスで動く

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

    def test_read_only_ids_lookup_writes_nothing(self):
        self.legacy(1, "認証のローカル記憶")
        before = self.snapshot()
        output, _ = self.run_main(recall_memory, "--read-only", "--ids", "mem-20261201-001", "--no-hybrid")
        self.assertIn("認証のローカル記憶", output)
        self.assertEqual(self.snapshot(), before)

    def test_read_only_mode_refuses_every_write_entry(self):
        from test_store_backend import memory_utils
        import embeddings
        import similarity
        memory_utils.set_read_only(True)
        for call in (lambda: memory_utils.save_index(str(self.home), {"entries": []}),
                     lambda: similarity.save_corpus(str(self.home), {}),
                     lambda: embeddings.save_embeddings(str(self.home), {}),
                     lambda: memory_utils.update_frontmatter_fields(str(self.legacy(2, "x")), {"access_count": 9})):
            with self.subTest(call=call):
                with self.assertRaises(RuntimeError):
                    call()

    def test_plain_search_still_builds_the_index(self):
        self.legacy(1, "認証のローカル記憶")
        before = self.snapshot()
        self.run_main(recall_memory, "--no-track", "--no-hybrid", "--", "認証")
        self.assertNotEqual(self.snapshot(), before)

    def test_search_shows_ids_and_ids_lookup_tracks_only_those(self):
        used, other = self.legacy(1, "認証のローカル記憶"), self.legacy(2, "認証の別の記憶")
        output, _ = self.run_main(recall_memory, "--no-track", "--no-hybrid", "--", "認証")
        self.assertIn("    ID: mem-20261201-001\n", output)
        self.assertIn("access_count: 3", used.read_text(encoding="utf-8"))
        self.run_main(recall_memory, "--scope", "all", "--ids", "mem-20261201-001")
        self.assertIn("access_count: 4", used.read_text(encoding="utf-8"))
        self.assertIn("access_count: 3", other.read_text(encoding="utf-8"))
