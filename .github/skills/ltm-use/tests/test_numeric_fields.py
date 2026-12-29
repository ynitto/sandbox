"""数値欄（access_count など）が空欄・小数・文字でも、索引づくりと検索・評価が止まらない。"""

import json

from test_store_backend import IsolatedLtm, memory_utils, recall_memory

import rate_memory


class NumericFieldTests(IsolatedLtm):
    def test_as_int_and_as_float_read_what_they_can(self):
        self.assertEqual(memory_utils.as_int(""), 0)
        self.assertEqual(memory_utils.as_int("abc"), 0)
        self.assertEqual(memory_utils.as_int(None), 0)
        self.assertEqual(memory_utils.as_int("2.5"), 2)
        self.assertEqual(memory_utils.as_int(" 4 "), 4)
        self.assertEqual(memory_utils.as_int("-1"), -1)
        self.assertEqual(memory_utils.as_int(3.9), 3)
        self.assertEqual(memory_utils.as_int("nan"), 0)
        self.assertEqual(memory_utils.as_int("", 5), 5)
        self.assertEqual(memory_utils.as_float("0.75"), 0.75)
        self.assertEqual(memory_utils.as_float("high"), 0.0)
        self.assertEqual(memory_utils.as_float("", 1.0), 1.0)
        self.assertEqual(memory_utils.as_float("inf", 1.0), 1.0)

    def test_index_entry_reads_unreadable_numbers_as_zero(self):
        path = self.legacy(1, "壊れた数値の記憶", access_count="", user_rating="2.5",
                           correction_count="many", share_score='"abc"', retention_score="high")
        entry = memory_utils.build_index_entry(str(path), str(self.home))
        self.assertEqual(entry["access_count"], 0)
        self.assertEqual(entry["user_rating"], 2)
        self.assertEqual(entry["correction_count"], 0)
        self.assertEqual(entry["share_score"], 0)
        self.assertEqual(entry["retention_score"], 1.0)   # 読めない値は未設定と同じ扱い

    def test_one_broken_memory_does_not_stop_search(self):
        self.legacy(1, "認証のローカル記憶")
        self.legacy(2, "認証の壊れた記憶", access_count="", user_rating="good")
        output, _ = self.run_main(recall_memory, "--no-track", "--scope", "home", "--no-hybrid",
                                  "--json", "--", "認証")
        titles = [r["title"] for r in json.loads(output)["results"]]
        self.assertIn("認証のローカル記憶", titles)
        self.assertIn("認証の壊れた記憶", titles)

    def test_rating_a_memory_with_blank_counts(self):
        path = self.legacy(1, "認証のローカル記憶", user_rating="", correction_count="1.0")
        updates = rate_memory.apply_rating(str(path), correction=True)
        self.assertEqual(updates["user_rating"], -1)
        self.assertEqual(updates["correction_count"], 2)


class CorrectionNoteTests(IsolatedLtm):
    def write(self, body):
        path = self.home / "auth/entry-1.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('---\nid: mem-20261201-001\ntitle: "認証"\nstatus: active\n---\n\n' + body,
                        encoding="utf-8")
        return path

    def body(self, path):
        return memory_utils.parse_frontmatter(path.read_text(encoding="utf-8"))[1]

    def test_note_goes_inside_the_existing_correction_log(self):
        path = self.write("## 学び・結論\n認証の記録\n\n## 修正ログ\n- [2026-12-01] 最初の修正\n\n"
                          "## 関連\n- 別の記憶\n")
        rate_memory.apply_rating(str(path), correction=True, note="二度目の修正")
        today = memory_utils.today_str()
        self.assertEqual(self.body(path),
                         "## 学び・結論\n認証の記録\n\n## 修正ログ\n- [2026-12-01] 最初の修正\n"
                         f"- [{today}] 二度目の修正\n\n## 関連\n- 別の記憶")

    def test_note_appends_when_the_log_is_last(self):
        path = self.write("## 学び・結論\n認証の記録\n\n## 修正ログ\n- [2026-12-01] 最初の修正\n")
        rate_memory.apply_rating(str(path), correction=True, note="二度目の修正")
        today = memory_utils.today_str()
        self.assertTrue(self.body(path).endswith(f"- [2026-12-01] 最初の修正\n- [{today}] 二度目の修正"))

    def test_note_creates_the_log_when_missing(self):
        path = self.write("## 学び・結論\n認証の記録\n")
        rate_memory.apply_rating(str(path), correction=True, note="最初の修正")
        today = memory_utils.today_str()
        self.assertTrue(self.body(path).endswith(f"認証の記録\n\n## 修正ログ\n- [{today}] 最初の修正"))

    def test_a_heading_that_only_mentions_the_log_is_not_the_log(self):
        path = self.write("## 学び・結論\n「## 修正ログ」の書き方を学んだ\n")
        rate_memory.apply_rating(str(path), correction=True, note="最初の修正")
        today = memory_utils.today_str()
        self.assertTrue(self.body(path).endswith(f"書き方を学んだ\n\n## 修正ログ\n- [{today}] 最初の修正"))
