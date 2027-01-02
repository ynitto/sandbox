"""ナレッジの再編（knowledge_pages）を確かめる。Copilot は受け箱の結果で模擬する。"""
import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

import event_cards
import event_switch
import job_sweep
import knowledge_digest as kd
import knowledge_pages as kp
import posts
import posts_fixtures as fixtures
import runner

JST = dt.timezone(dt.timedelta(hours=9))
NOW = dt.datetime(2026, 12, 20, 10, tzinfo=JST)
WIKI_USE = HERE.parents[2] / ".github/skills/wiki-use/scripts"


class PagesTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()   # mac の一時フォルダはリンク経由。リンクは安全のため拒まれる
        self.ws, self.vault = root / "hub", root / "vault"
        self.shared, self.private = self.vault / "集約", self.vault / "非共有"
        for folder in (self.ws / ".goalie", self.shared, self.private):
            folder.mkdir(parents=True)
        fixtures.configure(self.ws, public=[self.shared], private=[self.private])
        (self.ws / ".goalie/obsidian.json").write_text(
            json.dumps({"vault": str(self.vault), "events": {"events": True}}), encoding="utf-8")
        self.config(event_triage={})
        self.wiki, self.box = self.vault / "llm-wiki", runner.ensure_box(runner.box_of(self.ws)) or runner.box_of(self.ws)

    def config(self, **block):
        path = self.ws / fixtures.CONFIG
        data = json.loads(path.read_text(encoding="utf-8"))
        for key, value in block.items():
            data[key] = {**data.get(key, {}), **value}
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def post(self, name, body, *, place="public", day=1, thread=None, hour=9, **attrs):
        root = self.shared if place == "public" else self.private
        return fixtures.post_file(root, f"teams/{name}.md", id=name, body=body, visibility=place, thread_id=thread or name,
                                  posted_at=f"2026-12-{day:02d}T{hour:02d}:00:00+09:00", title=attrs.pop("title", name),
                                  author=attrs.pop("author", "田中"), **attrs)

    def ledger(self):
        return kp.load_ledger(self.ws)

    def run_pages(self, now=NOW):
        return kp.run(self.ws, now=now)

    def prompt(self):
        path = self.box / "pending" / f"{self.ledger()['pending']['job_id']}.md"
        return runner.split_meta(path.read_text(encoding="utf-8"), strict=True)[1]

    def reply(self, answer, now=NOW, status="ok"):
        """answer(束, {投稿の題: m の id}) → 操作。結果を返して次の回まで動かす。"""
        pending = self.ledger()["pending"]
        titles = {item["identity"]: item["title"] for item in posts.scan(self.ws)}
        rows = []
        for bundle in pending["bundles"]:
            ids = {titles[key.split("|", 1)[1]]: name for name, key in bundle["posts"].items()}
            rows.append({"id": bundle["id"], "actions": answer(bundle, ids)})
        self.assertEqual(runner.claim_next(self.box), pending["job_id"])
        runner.finish(self.box, pending["job_id"], status, json.dumps({"batch_id": pending["batch_id"], "bundles": rows}, ensure_ascii=False))
        return self.run_pages(now + dt.timedelta(minutes=15))

    @staticmethod
    def line(section, text, *sources):
        return {"section": section, "text": text, "sources": list(sources)}

    def migration(self, now=NOW):
        """「移行」の案件ページを 1 枚作る。"""
        self.post("plan", "基幹システム移行の本番日は 1/31 に決めました", day=5)
        self.run_pages(now)
        self.reply(lambda b, m: [{"op": "new", "type": "案件", "title": "基幹システム移行", "question": "移行はいつ、どう進めるか？",
                                  "lines": [self.line("決定", "本番日は 1/31", m["plan"])]}], now)
        [(pid, page)] = self.ledger()["pages"].items()
        return pid, self.wiki / page["file"]

    # ------------------------------------------------------------ 束ねる

    def test_bundles_by_thread_and_identifier_but_not_by_common_words_or_visibility(self):
        self.post("a", "見積.xlsx を更新しました", day=1)
        self.post("b", "見積.xlsx の金額を直しました", day=2)
        self.post("c", "評価シートを更新しました", day=3)
        self.post("d", "見積.xlsx の非共有の話", day=4, place="private")
        items, _ = kp.load_items(self.ws)
        rows = [sorted(key.rsplit(":", 1)[1] for key in keys) for keys in kp.bundles(items, set(items))]
        self.assertEqual(sorted(rows), [["a", "b"], ["c"], ["d"]])

    def test_noise_is_dropped_but_approval_in_a_thread_is_kept(self):
        self.post("ask", "B 案で進めてよいですか", day=1, thread="t")
        self.post("ok", "了解です", day=1, thread="t", hour=10)
        self.post("alone", "ありがとうございます！", day=2)
        for day in range(3, 8):
            self.post(f"n{day}", f"夜間バッチは {day} 件を正常に処理しました", day=day, author="bot")
        items, _ = kp.load_items(self.ws)
        self.assertEqual({key.rsplit(":", 1)[1] for key in kp.noise(items)}, {"alone", "n4", "n5", "n6", "n7"})
        for day in range(3, 7):
            self.post(f"price{day}", f"単価は {day}00 円に変更します", day=day)
        items, _ = kp.load_items(self.ws)
        self.assertFalse([key for key in kp.noise(items) if "price" in key])

    def test_waits_until_the_conversation_is_quiet(self):
        self.post("old", "きのう決めた話の続き", day=18, thread="t")
        self.post("new", "まだ相談中です。どちらがよいですか", day=20, thread="t", hour=9)
        self.assertEqual(self.run_pages()["submitted"], "empty")
        self.assertEqual(self.run_pages(NOW + dt.timedelta(days=1))["submitted"], "submitted")

    def test_long_bundle_is_read_in_parts(self):
        for n in range(1, 5):
            self.post(f"p{n}", "あいうえお"[n] * 4000, day=n, thread="t")
        self.run_pages()
        self.assertEqual(len(self.ledger()["pending"]["bundles"][0]["keys"]), 2)
        self.reply(lambda b, m: [{"op": "skip", "reason": "x"}])
        pending = self.ledger()["pending"]["bundles"][0]
        self.assertEqual([key.rsplit(":", 1)[1] for key in pending["keys"]], ["p3", "p4"])
        self.assertEqual(len(pending["context"]), 2)   # 読んだ分は文脈として添える

    # ------------------------------------------------------------ 作る・足す・直す

    def test_page_is_written_searchable_and_reported(self):
        pid, path = self.migration()
        text = path.read_text(encoding="utf-8")
        self.assertEqual(path.name, "基幹システム移行（案件）.md")
        self.assertIn("## 決定\n- 本番日は 1/31 — [[集約/teams/plan|2026-12-05 田中]] ^p1-1", text)
        self.assertIn('source_ids: ["teams:general:plan"]', text)
        sys.path.insert(0, str(WIKI_USE))
        self.addCleanup(sys.path.remove, str(WIKI_USE))
        import wiki_utils
        config = {"wiki_root": str(self.wiki), "store": "folder"}
        with patch.object(wiki_utils, "store_process", side_effect=lambda _c, *args: self.folder_store(*args)):
            [hit] = wiki_utils.store_call(config, "search", "移行はいつ", "--kind", "topic")
        self.assertEqual(hit["title"], "基幹システム移行（案件）")

    def folder_store(self, *args):
        sys.path.insert(0, str(HERE.parents[2] / ".github/lib/knowledge"))
        self.addCleanup(sys.path.pop, 0)
        import knowledge_store as store
        return json.dumps(store.search(list(store.folder_notes(self.wiki)), args[1], args[3], 10), ensure_ascii=False)

    def test_fix_moves_the_old_line_and_today_shows_what_was_learned(self):
        pid, path = self.migration()
        later = NOW + dt.timedelta(days=3)
        self.post("move", "基幹システム移行の本番日を 2/14 に変更します", day=21)
        self.run_pages(later)
        prompt = self.prompt()
        self.assertIn("p1-1 [決定 2026-12-05] 本番日は 1/31", prompt)
        self.reply(lambda b, m: [{"op": "fix", "page": "p1", "replaces": ["p1-1"], "reason": "検証の遅れ",
                                  "lines": [self.line("決定", "本番日は 2/14", m["move"])]}], later)
        text = path.read_text(encoding="utf-8")
        self.assertRegex(text, r"## 決定\n- 本番日は 2/14 —")
        self.assertRegex(text, r"## 以前\n- 本番日は 1/31（2026-12-21 に変更: 検証の遅れ）")
        lines = kp.today_lines(self.ws, later + dt.timedelta(minutes=20))
        self.assertEqual(lines[1], "## 覚えたこと（きのうから 1 ページ）")
        self.assertEqual(lines[2], "- 直した　**[[llm-wiki/digest/基幹システム移行（案件）|基幹システム移行]]**　本番日は 2/14（前は 本番日は 1/31）")

    def test_older_post_does_not_overwrite_the_current_decision(self):
        pid, path = self.migration()
        self.post("old", "基幹システム移行の本番日は 12/20 の予定", day=1)
        self.run_pages(NOW + dt.timedelta(hours=1))
        self.reply(lambda b, m: [{"op": "fix", "page": "p1", "replaces": ["p1-1"], "reason": "",
                                  "lines": [self.line("決定", "本番日は 12/20 の予定", m["old"])]}], NOW + dt.timedelta(hours=1))
        sections = {row["text"]: row["section"] for row in self.ledger()["pages"][pid]["lines"]}
        self.assertEqual(sections, {"本番日は 1/31": "決定", "本番日は 12/20 の予定": "経緯"})

    def test_bad_answers_are_refused_and_only_that_bundle_is_retried(self):
        self.post("a", "障害の原因はログの肥大化でした", day=1)
        self.post("b", "請求の締めは毎月 25 日です", day=2)
        self.run_pages()

        def answer(bundle, ids):
            if "a" in ids:
                return [{"op": "new", "type": "対処", "title": "障害", "question": "障害が起きたら？",
                         "lines": [self.line("原因", "ログの肥大化", "m99")]}]
            return [{"op": "new", "type": "決まりごと", "title": "請求の締め", "question": "締めはいつか？",
                     "lines": [self.line("規則", "毎月 25 日", ids["b"])]}]
        self.assertEqual(self.reply(answer)["collected"], "invalid")
        self.assertEqual([page["title"] for page in self.ledger()["pages"].values()], ["請求の締め"])
        self.assertEqual([row["n"] for row in self.ledger()["failures"].values()], [1])
        for _ in range(2):
            self.reply(lambda b, m: [{"op": "add", "page": "p77", "lines": []}])
        self.assertIsNone(self.ledger()["pending"])   # 3 回失敗したら止める
        self.assertIn("1 束は 3 回失敗", kp.status(self.ws, NOW)[1])

    def test_update_is_discarded_when_the_page_changed_meanwhile(self):
        pid, path = self.migration()
        self.post("more", "基幹システム移行の連絡は佐藤さんへ", day=6)
        self.run_pages(NOW + dt.timedelta(hours=1))
        path.write_text(path.read_text(encoding="utf-8").replace("- 本番日は 1/31 —", "- 本番日は 1/31 の夜 —"), encoding="utf-8")
        self.reply(lambda b, m: [{"op": "fix", "page": "p1", "replaces": ["p1-1"], "reason": "", "lines": [self.line("決定", "別の日", m["more"])]}],
                   NOW + dt.timedelta(hours=1))
        self.assertEqual([row["text"] for row in self.ledger()["pages"][pid]["lines"]], ["本番日は 1/31 の夜"])
        self.assertEqual(self.ledger()["failures"], {})
        self.assertIn("本番日は 1/31 の夜", self.prompt())   # 変わった後のページで出し直す

    def test_conflict_keeps_both_and_asks_until_one_is_removed(self):
        pid, path = self.migration()
        self.post("other", "基幹システム移行の本番日は 2/14 と聞いています", day=6)
        self.run_pages(NOW + dt.timedelta(hours=1))
        self.reply(lambda b, m: [{"op": "conflict", "page": "p1", "line": "p1-1", "lines": [self.line("決定", "本番日は 2/14", m["other"])]}])
        later = NOW + dt.timedelta(days=10)   # 変更の期間を過ぎても、解けるまで聞く
        self.assertIn("どちらが正しいですか", "\n".join(kp.today_lines(self.ws, later)))
        text = path.read_text(encoding="utf-8")
        self.assertEqual(text.count(kp.CONFLICT), 2)
        path.write_text("\n".join(line for line in text.split("\n") if "^p1-1" not in line), encoding="utf-8")
        self.run_pages(later)
        self.assertEqual(kp.today_lines(self.ws, later), [])
        self.assertNotIn(kp.CONFLICT, path.read_text(encoding="utf-8"))

    def test_edited_post_is_read_again_with_its_lines_flagged(self):
        pid, path = self.migration()
        self.post("plan", "基幹システム移行の本番日は 2/1 に決めました", day=5)
        self.run_pages(NOW + dt.timedelta(hours=1))
        self.assertIn("本番日は 1/31（元の投稿が編集された", self.prompt())
        self.assertEqual(self.ledger()["counts"]["new_left"], 1)   # 既読の編集は、古い投稿でも新着

    # ------------------------------------------------------------ 本人の手直し

    def test_struck_line_is_removed_and_not_rebuilt_from_the_same_post(self):
        pid, path = self.migration()
        path.write_text(path.read_text(encoding="utf-8").replace("- 本番日は 1/31 —", "- ~~本番日は 1/31~~ —") + "\n手書きのメモ\n", encoding="utf-8")
        self.post("plan", "基幹システム移行の本番日は 1/31 に決めました。担当は佐藤さん", day=5)
        self.run_pages(NOW + dt.timedelta(hours=1))
        self.reply(lambda b, m: [{"op": "new", "type": "案件", "title": "基幹システム移行", "question": "移行はいつ？", "lines": [
            self.line("決定", "本番日は 1/31。", m["plan"]), self.line("現状", "担当は佐藤さん", m["plan"])]}])
        [page] = self.ledger()["pages"].values()
        self.assertEqual([row["text"] for row in page["lines"]], ["担当は佐藤さん"])

    def test_human_line_is_not_overwritten(self):
        pid, path = self.migration()
        path.write_text(path.read_text(encoding="utf-8").replace("- 本番日は 1/31 —", "- 本番日は 1/31 で確定 —"), encoding="utf-8")
        self.post("move", "基幹システム移行の本番日を 2/14 に変更します", day=6)
        self.run_pages(NOW + dt.timedelta(hours=1))
        self.reply(lambda b, m: [{"op": "fix", "page": "p1", "replaces": ["p1-1"], "reason": "", "lines": [self.line("決定", "本番日は 2/14", m["move"])]}])
        rows = self.ledger()["pages"][pid]["lines"]
        self.assertEqual([(row["section"], bool(row.get("conflict"))) for row in rows], [("決定", True), ("決定", True)])

    def test_mass_disappearance_is_not_taken_as_the_users_edit(self):
        for n, word in enumerate(("請求", "障害", "採用"), 1):
            self.post(word, f"{word}の決まりを書きました", day=n)
        self.run_pages()
        self.reply(lambda b, m: [{"op": "new", "type": "決まりごと", "title": next(iter(m)), "question": "何を守るか？",
                                  "lines": [self.line("規則", next(iter(m)) + "の決まり", "m1")]}])
        self.assertEqual(len(self.ledger()["pages"]), 3)
        for path in (self.wiki / "digest").glob("*（決まりごと）.md"):
            path.unlink()
        self.assertEqual(self.run_pages(NOW + dt.timedelta(hours=1))["held"], 3)
        self.assertEqual((len(self.ledger()["pages"]), self.ledger()["cancelled"]), (3, []))

    def test_undo_restores_the_previous_version(self):
        pid, path = self.migration()
        self.post("move", "基幹システム移行の本番日を 2/14 に変更します", day=6)
        self.run_pages(NOW + dt.timedelta(hours=1))
        self.reply(lambda b, m: [{"op": "fix", "page": "p1", "replaces": ["p1-1"], "reason": "", "lines": [self.line("決定", "本番日は 2/14", m["move"])]}])
        first, last = self.ledger()["history"]
        with self.assertRaises(ValueError):
            kp.undo(self.ws, first["id"], NOW)      # そのあと変わったページは戻さない
        kp.undo(self.ws, last["id"], NOW)
        text = path.read_text(encoding="utf-8")
        self.assertIn("本番日は 1/31 —", text)
        self.assertNotIn("2/14", text)

    def test_users_own_note_with_the_same_name_is_never_touched(self):
        mine = self.wiki / "digest/基幹システム移行（案件）.md"
        mine.parent.mkdir(parents=True)
        mine.write_text("自分のメモ\n", encoding="utf-8")
        pid, path = self.migration()
        self.assertEqual(path.name, "基幹システム移行（案件）-p1.md")
        self.assertTrue(path.is_file())
        self.post("plan", "基幹システム移行の本番日は 1/31 に決めました", day=5, deleted=True)
        kd.retract(self.ws, NOW + dt.timedelta(hours=1))
        self.assertEqual((path.exists(), mine.read_text(encoding="utf-8")), (False, "自分のメモ\n"))

    # ------------------------------------------------------------ 共有と非共有

    def test_private_posts_never_share_a_request_page_or_list(self):
        self.config(posts={"allow_private_copilot": True})
        self.post("open", "経費精算は月末締めです", day=1)
        self.post("inner", "極秘案件の単価は 500 円です", day=2, place="private")
        for _ in range(2):
            self.run_pages() if not self.ledger()["pending"] else None
            pending = self.ledger()["pending"]
            self.assertEqual({key.split("|")[0] for b in pending["bundles"] for key in b["keys"]}, {pending["visibility"]})
            self.reply(lambda b, m: [{"op": "new", "type": "決まりごと", "title": "極秘単価" if "inner" in m else "経費精算",
                                      "question": "何を守るか？", "lines": [self.line("規則", "決まり", "m1")]}])
        shared = "".join(p.read_text(encoding="utf-8") for p in (self.wiki / "digest").glob("*.md"))
        self.assertIn("経費精算", shared)
        self.assertNotIn("極秘", shared)
        self.assertIn("極秘単価", (self.wiki / "private/digest/ナレッジの一覧（非共有）.md").read_text(encoding="utf-8"))
        today = "\n".join(kp.today_lines(self.ws, NOW))
        self.assertNotIn("極秘", today)
        shared_today = "\n".join(kp.today_lines(self.ws, NOW, public_only=True))
        self.assertNotIn("非共有", shared_today)
        self.assertNotIn("2 ページ", shared_today)
        self.assertIn("1 ページ", shared_today)

    def test_private_posts_are_not_read_when_not_allowed(self):
        self.post("inner", "極秘案件の単価は 500 円です", day=2, place="private")
        self.assertEqual(self.run_pages()["submitted"], "empty")

    def test_withdrawn_post_drops_its_lines_even_when_stopped(self):
        self.post("a", "障害の原因はログの肥大化でした", day=1, thread="t")
        self.post("b", "保存期間を 30 日にして直りました", day=2, thread="t")
        self.run_pages()
        self.reply(lambda b, m: [{"op": "new", "type": "対処", "title": "夜間停止", "question": "止まったら？", "lines": [
            self.line("原因", "ログの肥大化", m["a"])]}, {"op": "new", "type": "決まりごと", "title": "ログの保存", "question": "何日残すか？",
                                                  "lines": [self.line("規則", "30 日", m["b"]), self.line("適用範囲", "肥大化したサーバー", m["a"], m["b"])]}])
        keep = self.wiki / "digest/ログの保存（決まりごと）.md"
        keep.write_text(keep.read_text(encoding="utf-8") + "\n肥大化の手書きメモ\n", encoding="utf-8")
        self.config(knowledge_pages={"enabled": False}, knowledge_digest={"enabled": False})
        self.post("b", "保存期間を 30 日にして直りました", day=2, thread="t", deleted=True)
        kd.retract(self.ws, NOW + dt.timedelta(hours=1))
        self.assertTrue((self.wiki / "digest/夜間停止（対処）.md").is_file())
        self.assertFalse(keep.exists())   # 題の元になった投稿が消えたので、ページごと外す
        self.assertEqual([p["title"] for p in self.ledger()["pages"].values()], ["夜間停止"])
        self.assertNotIn("ログの保存", (self.wiki / "digest/ナレッジの一覧.md").read_text(encoding="utf-8"))
        self.assertEqual(self.ledger()["posts"].keys(), set())      # 残った出典は読み直す
        self.assertIn("肥大化の手書きメモ", "".join(p.read_text(encoding="utf-8") for p in (self.wiki / "private/digest").glob("*.bak")))

    def test_missing_post_keeps_its_lines(self):
        pid, path = self.migration()
        (self.shared / "teams/plan.md").unlink()
        self.run_pages(NOW + dt.timedelta(hours=1))
        self.assertIn("- 本番日は 1/31 — ", path.read_text(encoding="utf-8"))

    def test_index_leaves_search_once_all_posts_are_reorganized(self):
        self.config(knowledge_digest={"min_units": 1})
        self.post("a", "デプロイの手順", day=1)
        kd.run(self.ws, now=NOW)
        note = next(path for path in (self.wiki / "digest").glob("*.md"))
        self.assertIn("kind: topic", note.read_text(encoding="utf-8"))
        self.run_pages()
        self.reply(lambda b, m: [{"op": "skip", "reason": "x"}])
        kd.run(self.ws, now=NOW)
        self.assertNotIn("kind: topic", note.read_text(encoding="utf-8"))
        self.post("a", "デプロイの手順を変えました", day=1)
        kd.run(self.ws, now=NOW)
        self.assertIn("kind: topic", note.read_text(encoding="utf-8"))

    # ------------------------------------------------------------ 進め方

    def test_trial_then_waits_for_the_user_before_the_backlog(self):
        for n in range(1, 41):
            self.post(f"x{n}", "話題" + chr(0x4E00 + n) * 30, day=1 + n % 15)
        skip = lambda b, m: [{"op": "skip", "reason": "x"}]  # noqa: E731
        total = 0
        for day in range(3):
            now = NOW + dt.timedelta(days=day)
            self.run_pages(now)
            while self.ledger()["pending"]:
                total += len(self.ledger()["pending"]["bundles"])
                self.reply(skip, now)
            self.assertEqual(total, 10 * (day + 1))
            self.assertIn(f"お試し {day + 1} 日目・きょう 10 / 10 束", kp.status(self.ws, now)[0])
        now = NOW + dt.timedelta(days=3)
        self.assertEqual(self.run_pages(now)["submitted"], "capped")
        self.assertIn("--start", kp.status(self.ws, now)[0])
        self.post("fresh", "新しい決まりができました", day=22)
        self.run_pages(now)
        self.assertEqual(len(self.ledger()["pending"]["bundles"]), 1)   # 新着は待たせない
        self.reply(skip, now)
        kp.start(self.ws)
        self.run_pages(now)
        self.assertTrue(self.ledger()["pending"]["bundles"][0]["past"])
        self.assertIn("過去分 30 / 40 件（きょう 1 回・あと約 1 日）", kp.status(self.ws, now)[0])

    def test_days_and_counts_follow_the_settings(self):
        for n in range(1, 9):
            self.post(f"x{n}", "話題" + chr(0x4E00 + n) * 30, day=n)
        self.post("today", "きょう決めたことを書きます", day=20, hour=8)
        skip = lambda b, m: [{"op": "skip", "reason": "x"}]  # noqa: E731
        self.config(knowledge_pages={"trial_days": 1, "trial_bundles": 2, "quiet_hours": 1, "max_attempts": 1})
        self.run_pages()
        self.assertIn("きょう 2 / 2 束", kp.status(self.ws, NOW)[0])
        titles = {item["identity"]: item["title"] for item in posts.scan(self.ws)}
        read = [titles[key.split("|", 1)[1]] for b in self.ledger()["pending"]["bundles"] for key in b["keys"]]
        self.assertIn("today", read)                          # 1 時間止まれば読む
        self.reply(lambda b, m: [{"op": "x"}])
        self.assertIn("2 束は 1 回失敗", kp.status(self.ws, NOW)[1])
        later = NOW + dt.timedelta(days=1)
        self.assertEqual(self.run_pages(later)["submitted"], "capped")   # お試しは 1 日で終わり
        self.config(knowledge_pages={"trial_days": 0})        # お試しを省けば、始める操作を待たない
        self.assertEqual(self.run_pages(later)["submitted"], "submitted")
        self.reply(skip, later)
        kp.start(self.ws)
        self.config(knowledge_pages={"trial_days": 30})       # 始めたあとは、お試しに戻らない
        self.assertNotIn("お試し", kp.status(self.ws, later)[0])

    def test_wrong_settings_fall_back_to_the_defaults(self):
        self.config(knowledge_pages={"trial_days": -1, "quiet_hours": "24", "max_attempts": True, "keep_days": 999, "review_days": 0})
        conf = kp.settings(self.ws)
        self.assertEqual([conf[k] for k in ("trial_days", "quiet_hours", "max_attempts", "keep_days", "review_days")], [3, 24, 3, 30, 0])
        ledger = self.ledger() | {"started_at": "2026-01-01T00:00:00+09:00"}
        self.assertFalse(kp.review_due(ledger, conf, NOW))

    def test_failed_request_rests_for_the_day_without_counting(self):
        self.post("a", "障害の原因はログの肥大化でした", day=1)
        self.run_pages()
        self.assertEqual(self.reply(lambda b, m: [], status="failed")["submitted"], "rest")
        self.assertEqual([row["n"] for row in self.ledger()["failures"].values()], [0])
        self.assertEqual(self.run_pages(NOW + dt.timedelta(days=1))["submitted"], "submitted")

    def test_switches_and_withdrawal_of_an_unsent_request(self):
        self.post("a", "障害の原因はログの肥大化でした", day=1)
        self.run_pages()
        job_id = self.ledger()["pending"]["job_id"]
        self.config(knowledge_pages={"enabled": False})
        self.assertIsNone(runner.claim_next(self.box))
        self.assertEqual(self.run_pages()["state"], "disabled")
        self.config(knowledge_pages={"enabled": True})
        self.assertTrue(job_sweep.withdraw_unsent(self.ws, self.box, job_id, kp.LABEL))
        self.assertEqual(self.run_pages()["collected"], "unsent")
        self.config(knowledge_pages={"enabled": True}, event_triage={"enabled": False})
        self.assertFalse(event_switch.pages(self.ws, event_switch.read_config(self.ws)))   # まとめも止まるので動かない

    def test_review_regroups_lines_without_changing_or_losing_them(self):
        self.post("a", "基幹システム移行の本番日は 1/31", day=1)
        self.run_pages()
        texts = [f"内容その{n}" for n in range(12)] + ["経理の締めは 25 日", "経理の窓口は鈴木さん", "経理の休みは水曜"]

        def many(bundle, ids):
            return [{"op": "new", "type": "案件", "title": "移行", "question": "移行はどうなっているか？",
                     "lines": [self.line("現状", text, ids["a"]) for text in texts[:12]]},
                    {"op": "new", "type": "案件", "title": "移行", "question": "移行？", "lines": [self.line("現状", t, ids["a"]) for t in texts[12:]]}]
        self.reply(many)
        [page] = self.ledger()["pages"].values()          # 同じ題の 2 枚目は作らず、足す
        self.assertEqual(len(page["lines"]), 15)
        ledger = self.ledger()
        ledger["trial"] = ["2026-12-18", "2026-12-19", "2026-12-20"]
        kp.save_ledger(self.ws, ledger)
        later = NOW + dt.timedelta(days=8)
        self.run_pages(later)
        pending = self.ledger()["pending"]
        self.assertEqual(pending["kind"], "review")
        ids = [row["id"] for row in page["lines"]]

        def review(groups):
            return {"batch_id": pending["batch_id"], "pages": [
                {"page": p, "type": t, "title": title, "question": "何？", "lines": [{"id": i, "section": s} for i in rows]}
                for p, t, title, s, rows in groups]}
        with self.assertRaises(ValueError):               # 行が欠けた回答
            kp.apply_review(self.ledger(), pending, review([("p1", "案件", "移行", "現状", ids[:-1])]), later)
        runner.claim_next(self.box)
        runner.finish(self.box, pending["job_id"], "ok", json.dumps(review([
            ("p1", "案件", "基幹の移行", "現状", ids[:12]), ("", "決まりごと", "経理", "規則", ids[12:])]), ensure_ascii=False))
        self.run_pages(later + dt.timedelta(minutes=15))
        pages = self.ledger()["pages"]
        self.assertEqual([(p["title"], [row["text"] for row in p["lines"]]) for p in pages.values()], [("基幹の移行", texts[:12]), ("経理", texts[12:])])
        names = sorted(path.name for path in (self.wiki / "digest").glob("*.md"))
        self.assertEqual(names, ["ナレッジの一覧.md", "基幹の移行（案件）.md", "経理（決まりごと）.md"])
        self.assertIn('title: "基幹の移行（案件）"', (self.wiki / "digest/基幹の移行（案件）.md").read_text(encoding="utf-8"))
        kp.undo(self.ws, self.ledger()["history"][-1]["id"], later)
        self.assertEqual([len(p["lines"]) for p in self.ledger()["pages"].values()], [15])

    # ------------------------------------------------------------ 判断カードと人のページ

    def test_card_gets_the_decision_with_its_date_and_skips_stale_or_private_pages(self):
        self.migration()
        event = {"identities": ["teams:general:q"], "visibility": "public"}
        self.post("q", "基幹システム移行を 2/14 にしてよいですか", day=19)
        pool = posts.scan(self.ws)
        member = next(item for item in pool if item["title"] == "q")
        shelf = {"works": [], "pages": [], "knowledge": kp.shelf(self.ws)}
        rows, hashes = event_cards.context(event, [member], pool, shelf)
        [row] = [row for row in rows if row["kind"] == "ナレッジ"]
        self.assertRegex(row["text"], r"決定（(2026/)?12/5）本番日は 1/31")
        self.assertIn("teams:general:plan", hashes)
        self.assertTrue(event_cards.uses_past({"sources": [row["ref"]]}))
        edited = [{**item, "content_hash": "x"} if item["title"] == "plan" else item for item in pool]
        hidden = {**shelf, "knowledge": [{**page, "visibility": "private"} for page in shelf["knowledge"]]}
        for items, table in ((edited, shelf), (pool, hidden)):
            self.assertNotIn("ナレッジ", [row["kind"] for row in event_cards.context(event, [member], items, table)[0]])

    def test_human_page_gets_a_proposal_and_is_not_rewritten(self):
        import goalie
        page = {"rel": "topic/契約.md", "title": "契約", "aliases": [], "body": "更新は 3 月", "visibility": "public", "version": "v1"}
        self.post("a", "契約の更新は 4 月になりました", day=1)
        with patch.object(kp, "human_pages", return_value={page["rel"]: page}):
            self.run_pages()
            self.assertIn("[h1 人が書いたページ] 契約", self.prompt())
            self.reply(lambda b, m: [{"op": "fix", "page": "h1", "replaces": [], "lines": [self.line("現状", "更新は 4 月", m["a"])]}])
        self.assertEqual(self.ledger()["pages"], {})
        [path] = (goalie.discovery.index_dir(self.ws) / "proposals").glob("*.json")
        row, _ = goalie.read_sync_proposal(path)
        self.assertEqual((row["title"], row["status"]), ("Wiki「契約」を直す", "pending"))
        self.assertEqual(goalie.proposal_sources(self.ws, row), ("public", "ok"))

    def test_stopped_while_sending_checks_the_box_before_sending_again(self):
        self.post("a", "障害の原因はログの肥大化でした", day=1)
        with patch.object(runner, "submit", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.run_pages()
        self.assertTrue(self.ledger()["pending"]["sending"])
        result = self.run_pages()
        self.assertEqual(result["collected"], "unsent")
        self.assertEqual(result["submitted"], "submitted")
        self.assertEqual(len(list((self.box / "pending").glob("*-knowledge-pages.md"))), 1)
        self.assertNotIn("sending", self.ledger()["pending"])
        ledger = self.ledger()
        ledger["pending"]["sending"] = True
        kp.save_ledger(self.ws, ledger)
        result = self.run_pages()
        self.assertEqual(result["collected"], "waiting")
        self.assertEqual(len(list((self.box / "pending").glob("*-knowledge-pages.md"))), 1)
        # 受け箱で依頼を確認できたら sending を外す。
        pending = self.ledger()["pending"]
        self.assertNotIn("sending", pending)
        (self.box / "pending" / f"{pending['job_id']}.md").unlink()
        later = NOW + dt.timedelta(minutes=15)
        result = self.run_pages(later)
        self.assertEqual(result["collected"], "expired")
        self.assertEqual(result["submitted"], "submitted")
        ledger = self.ledger()
        self.assertNotEqual(ledger["pending"]["job_id"], pending["job_id"])
        self.assertEqual(ledger["failures"][pending["bundles"][0]["attempt"]], {"n": 0, "at": kp._stamp(later)})
        self.assertFalse(ledger["rest"])

    def test_incomplete_result_waits_without_resending(self):
        self.post("a", "障害の原因はログの肥大化でした")
        self.run_pages()
        pending = self.ledger()["pending"]
        path = self.box / "results" / f"{pending['job_id']}.md"
        later = NOW + dt.timedelta(days=2)
        request = self.box / "pending" / path.name
        # 書きかけの結果と依頼が残っていれば、期限を過ぎても再送しない。
        for folder, now in (("pending", NOW), ("pending", later), ("running", later), ("done", later)):
            if request.parent.name != folder:
                request = request.rename(self.box / folder / path.name)
            for text in ("", "状態行のない回答"):
                with self.subTest(folder=folder, now=now, text=text):
                    path.write_text(text, encoding="utf-8")
                    with patch.object(runner, "submit") as send:
                        result = self.run_pages(now)
                    self.assertEqual(result["collected"], "waiting")
                    self.assertEqual(result["submitted"], "busy")
                    self.assertEqual(self.ledger()["pending"], pending)
                    send.assert_not_called()

        request.unlink()
        self.assertEqual(self.run_pages(later)["collected"], "expired")
        ledger = self.ledger()
        self.assertEqual(ledger["failures"][pending["bundles"][0]["attempt"]], {"n": 0, "at": kp._stamp(later)})
        self.assertFalse(ledger["rest"])

    def test_stale_request_withdrawn_after_incomplete_result_disappears(self):
        self.post("a", "障害の原因はログの肥大化でした")
        self.run_pages()
        pending = self.ledger()["pending"]
        path = self.box / "results" / f"{pending['job_id']}.md"
        path.touch()

        def parse_and_remove(text):
            path.unlink(missing_ok=True)  # 結果を読んだあと、撤回時の再確認までに消えた
            return None

        with patch.object(runner, "parse_result", side_effect=parse_and_remove):
            result = self.run_pages(NOW + dt.timedelta(days=2))
        self.assertEqual(result["collected"], "unsent")
        self.assertFalse((self.box / "pending" / path.name).exists())
        self.assertFalse(self.ledger()["failures"])

    def test_unreadable_submitted_at_does_not_trigger_withdrawal(self):
        self.post("a", "障害の原因はログの肥大化でした")
        self.run_pages()
        ledger = self.ledger()
        ledger["pending"]["submitted_at"] = "unknown"
        kp.save_ledger(self.ws, ledger)
        with patch.object(job_sweep, "withdraw_unsent") as withdraw:
            result = self.run_pages(NOW + dt.timedelta(days=2))
        self.assertEqual(result["collected"], "waiting")
        self.assertEqual(self.ledger()["pending"], ledger["pending"])
        withdraw.assert_not_called()

    def test_unknown_execution_is_not_resent(self):
        self.post("a", "障害の原因はログの肥大化でした", day=1)
        self.run_pages()
        job = self.ledger()["pending"]["job_id"]
        self.assertEqual(runner.claim_next(self.box), job)
        self.assertIsNone(runner.claim_next(self.box, stale_sec=0))
        self.assertTrue((self.box / "held" / "unknown" / f"{job}.md").exists())
        self.assertEqual(self.run_pages()["collected"], "waiting")
        self.assertEqual(self.ledger()["pending"]["job_id"], job)
        self.assertEqual([p.stem for p in (self.box / "pending").glob("*.md")], [])
        self.assertTrue((self.box / "running" / f"{job}.md").exists())

    def test_changed_post_is_not_applied(self):
        from posts_fixtures import revise
        path = self.post("a", "障害の原因はログの肥大化でした", day=1)
        self.run_pages()
        pending = self.ledger()["pending"]
        self.assertEqual(runner.claim_next(self.box), pending["job_id"])
        runner.finish(self.box, pending["job_id"], "ok", json.dumps({
            "batch_id": pending["batch_id"],
            "bundles": [{"id": pending["bundles"][0]["id"], "actions": [
                {"op": "new", "type": "対処", "title": "障害", "question": "原因は？",
                 "lines": [self.line("原因", "ログの肥大化", "m1")]}]}]}, ensure_ascii=False))
        revise(path, path.read_text(encoding="utf-8").replace("ログの肥大化", "設定の誤り"))
        self.run_pages(NOW + dt.timedelta(minutes=15))
        self.assertEqual(self.ledger()["pages"], {})
        self.assertEqual(self.ledger()["failures"], {})

    def test_private_before_claim(self):
        self.post("a", "障害の原因はログの肥大化でした", day=1)
        self.run_pages()
        job_id = self.ledger()["pending"]["job_id"]
        fixtures.configure(self.ws, private=[self.shared])
        self.assertIsNone(runner.claim_next(self.box))
        self.assertTrue((self.box / "tmp" / f"{job_id}.withdrawn.md").exists())
        self.assertEqual(self.ledger()["pages"], {})


if __name__ == "__main__":
    unittest.main()
