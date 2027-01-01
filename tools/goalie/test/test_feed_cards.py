"""判断カード（feed_cards）を、投稿 → AI の整理 → 「今日」のボタン → 仕事まで通して確かめる。"""
import datetime as dt
import json
import unittest

import test_feed_events as base
import test_feed_triage as triage
import feed_cards as fc
import feed_events as fe
import feed_triage as ft
import layout
import obsidian_frontend as ob
import posts
import posts_fixtures as fixtures
import runner
import today_pilot as tp
import today_view as tv

NOW = base.NOW
CARD = dict(ask="田中さんに、移行を B 案で進めてよいと返しますか？", background="12/12 の打合せで A 案と B 案が残った",
            recommend="B 案で進める", why="停止時間が短い", unknown="夜間作業の担当者", draft="B 案でお願いします。",
            sources=["s0", "s1"])


class CardTests(unittest.TestCase):
    setUp = base.FeedTests.setUp
    save_policy = base.FeedTests.save_policy
    post = base.FeedTests.post
    sync = base.FeedTests.sync
    events = base.FeedTests.events
    at = base.FeedTests.at

    def prepare(self, **feed):
        base.FeedTests.prepare(self, **{"backfill_hours": 168, **feed})
        path = self.ws / fixtures.CONFIG
        data = json.loads(path.read_text(encoding="utf-8"))
        data["feed_triage"] = {}
        data["posts"]["me"] = ["山田"]
        data["today_pilot"] = dict(enabled=True, private_hub=True, sources=["teams"], prepare_candidates=True,
                                   write_vault=True, ui_approve=True, copilot_dispatch=False)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def judge(self, answers, minute=1, nexts=None):
        """題 → (card, level) の回答を返し、送った依頼文を返す。"""
        now = NOW + dt.timedelta(minutes=minute)
        self.assertEqual(ft.run(self.ws, ["山田"], now=now)["submitted"]["state"], "submitted")
        pending = ft.load_ledger(self.ws)["pending"]
        job = self.box / "pending" / f"{pending['job_id']}.md"
        prompt = runner.split_meta(job.read_text(encoding="utf-8"), strict=True)[1]
        titles = {item["identity"]: item["title"] for item in posts.scan(self.ws)}
        rows = []
        for event in pending["events"]:
            title = titles[event["identities"][0]]
            card, level = answers.get(title, (None, 2))
            rows.append(dict(id=event["id"], summary="要約", level=level, reason="理由",
                             next=(nexts or {}).get(title, ""), card=card))
        self.assertEqual(runner.claim_next(self.box), job.stem)
        runner.finish(self.box, job.stem, "ok", json.dumps(dict(batch_id=pending["batch_id"], events=rows), ensure_ascii=False))
        ft.run(self.ws, ["山田"], now=now + dt.timedelta(seconds=1))
        self.sync(now + dt.timedelta(seconds=2))
        return prompt

    def today(self, minute=2):
        pilot = tp.Pilot(self.ws, (NOW + dt.timedelta(minutes=minute)).astimezone(dt.timezone.utc))
        pilot.write_note()
        return (self.base / "today.md").read_text(encoding="utf-8")

    def click(self, label, minute=3):
        """画面に描かれたボタンと同じ値を、Obsidian と同じ形で frontmatter に書く。"""
        path = self.base / "today.md"
        text = path.read_text(encoding="utf-8")
        block = text[text.index(f"label: {label}"):]
        key = block.split("bindTarget: ")[1].split("\n")[0]
        value = block.split('value: "')[1].split('"')[0]
        path.write_text(text.replace("---\n", f'---\n{key}: "{value}"\n', 1), encoding="utf-8")
        shown = self.today(minute)
        self.sync(NOW + dt.timedelta(minutes=minute))
        return shown

    def scene(self, **feed):
        self.prepare(**feed)
        self.post("prior", "t", "A 案と B 案の見積りです", author="田中", posted=(NOW - dt.timedelta(days=20)).isoformat())
        self.post("plan", "t", "山田さん、B 案で進めてよいですか", author="田中", posted=self.at(-30), due_at="2026-12-19")
        self.post("noise", "n", "了解です", author="鈴木", posted=self.at(-20))
        self.sync()

    def event(self, title):
        ids = {item["title"]: item["identity"] for item in posts.scan(self.ws)}
        return next(e for e in fe.load(self.ws)["events"].values() if ids[title] in e["identities"])

    def test_card_is_the_only_note_and_carries_context(self):
        self.scene()
        prompt = self.judge({"plan": (CARD, 4)})
        self.assertIn("[s1 同じ会話の前]", prompt)   # 過去分は出来事にせず、材料としてだけ渡す
        self.assertIn("A 案と B 案の見積りです", prompt)
        self.assertEqual([ob.Note(p).fields["title"] for p in self.events()], ["plan"])
        page = self.today()
        self.assertIn("**決めること 1件**", page)
        self.assertIn("### 田中さんに、移行を B 案で進めてよいと返しますか？　今日中", page)
        for part in ("**背景**　12/12", "**おすすめ**　B 案で進める（停止時間が短い）", "**不明な点**　夜間作業の担当者",
                     "返信の下書き", "判断不要とみたもの 1件", "|別の答えにする]]"):
            self.assertIn(part, page)
        listed = (self.base / fc.LIST_NOTE).read_text(encoding="utf-8")
        self.assertIn("**noise** 要約（理由）", listed)

    def test_recommended_answer_becomes_an_approved_proposal_once(self):
        self.scene()
        card = {**CARD, "draft": ""}
        self.judge({"plan": (card, 4)})
        page = self.today()
        self.assertIn("おすすめで進める", page)
        self.assertNotIn("田中さんに", self.click("おすすめで進める"))
        [path] = (self.ws / ".goalie/discovery/proposals").glob("pf*.json")
        row = ob.read(path)
        self.assertEqual((row["status"], row["risk"], row["title"]), ("approved", "local-write", card["ask"]))
        self.sync(NOW + dt.timedelta(minutes=4))
        self.assertEqual(len(list((self.ws / ".goalie/discovery/proposals").glob("pf*.json"))), 1)
        self.assertFalse(fc.choices(self.ws))

    def test_go_with_draft_leaves_the_proposal_pending(self):
        self.scene()
        self.judge({"plan": (CARD, 4)})
        page = self.today()
        self.assertIn("提案を作る（承認は別に確認）", page)
        self.assertNotIn("おすすめで進める", page)
        self.click("提案を作る（承認は別に確認）")
        [path] = (self.ws / ".goalie/discovery/proposals").glob("pf*.json")
        row = ob.read(path)
        self.assertEqual((row["status"], row["risk"], row["title"]), ("pending", "external", CARD["ask"]))
        self.assertIn(CARD["draft"], row["why"])

    def test_skip_and_self_close_the_card_until_the_thread_moves(self):
        self.scene()
        self.judge({"plan": (CARD, 4)})
        self.today()
        self.click("自分でやる")
        self.assertEqual(fc.load(self.ws)["cards"], [])
        self.assertEqual(self.event("plan")["status"], fe.OPEN)
        self.post("more", "t", "山田さん、どうですか", author="田中", posted=self.at(70))
        self.sync(NOW + dt.timedelta(minutes=80))
        self.judge({"plan": (CARD, 4)}, minute=81)
        self.today(82)
        self.click("判断不要", 83)
        self.assertEqual(self.event("plan")["status"], fe.DISMISSED)
        self.assertEqual(fe.stats(self.ws, NOW + dt.timedelta(hours=2))["cards"],
                         {"shown": 1, "same_day": 1, "skipped": 1})

    def test_answer_to_an_older_card_is_ignored(self):
        self.scene()
        self.judge({"plan": (CARD, 4)})
        fc.choose(self.ws, next(iter(c["event"] for c in fc.load(self.ws)["cards"])), "0" * 64, "go")
        self.sync(NOW + dt.timedelta(minutes=3))
        self.assertEqual(len(fc.load(self.ws)["cards"]), 1)
        self.assertFalse(list((self.ws / ".goalie/discovery/proposals").glob("pf*.json")))

    def test_incomplete_card_keeps_the_summary_and_says_so_when_due(self):
        self.scene()
        self.judge({"plan": ({**CARD, "sources": ["s99"]}, 4)})
        self.assertEqual(ob.Note(self.events()[0]).fields["summary"], "要約")
        page = self.today()
        self.assertIn("### plan　今日中", page)
        self.assertIn("残す条件に当たるため表示しています", page)
        self.assertNotIn("整理できませんでした", page)
        self.assertNotIn("おすすめで進める", page)

    def test_checked_line_in_the_list_becomes_a_note(self):
        self.scene()
        self.judge({"plan": (CARD, 4)})
        path = self.base / fc.LIST_NOTE
        path.write_text(path.read_text(encoding="utf-8").replace("- [ ] **noise**", "- [x] **noise**"), encoding="utf-8")
        self.sync(NOW + dt.timedelta(minutes=5))
        found = {ob.Note(p).fields["title"]: ob.Note(p).fields for p in self.events()}
        self.assertEqual(found["noise"]["pinned"], "true")
        self.assertNotIn("noise", path.read_text(encoding="utf-8"))

    def test_private_posts_never_become_context_of_a_shared_event(self):
        self.prepare()
        private = self.inbox.parent / "dm"
        config = self.ws / fixtures.CONFIG
        before = json.loads(config.read_text(encoding="utf-8"))
        fixtures.configure(self.ws, [self.inbox], [private])
        data = json.loads(config.read_text(encoding="utf-8"))
        data = {**before, "posts": {**data["posts"], "me": ["山田"], "allow_private_copilot": True}}
        config.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        fixtures.post_file(private, "s.md", id="s", body="極秘の話", author="田中", posted_at=self.at(-60))
        self.post("plan", "t", "山田さん、進めてよいですか", author="田中", posted=self.at(-30))
        self.sync()
        pool = posts.scan(self.ws)
        event = self.event("plan")
        rows, hashes = fc.context(event, [i for i in pool if i["title"] == "plan"], pool, {"works": [], "pages": []})
        self.assertEqual((rows, hashes), ([], {}))

    def test_untouched_old_home_gets_the_new_sections(self):
        self.scene()
        old = ("## あなたの番\n\n![[agent/feed.base#あなたの番]]\n\n![[agent/feed.base#方向性あり]]\n")
        new = "## 確認待ち\n\n![[agent/feed.base#確認待ち]]\n"
        path = self.base / "today.md"
        text = path.read_text(encoding="utf-8").replace(new, old).replace(
            "[[agent/feed/判断不要|判断不要の一覧]] ・ ", "")
        self.assertIn(old, text)
        path.write_text(text, encoding="utf-8")
        page = self.today()
        self.assertIn(new, page)
        self.assertNotIn("方向性あり", page)

    def test_history_that_already_leaked_is_not_judged_or_shown(self):
        self.prepare(backfill_hours=24 * 365, notes="all")
        for n in range(3):
            self.post(f"old{n}", f"o{n}", "山田さん、お願いします", posted=(NOW - dt.timedelta(days=60)).isoformat(),
                      assignee="self", due_at="2026-11-01")
        self.sync()
        state = fe.load(self.ws)
        for event in state["events"].values():
            event.pop("backfilled")   # 前の版が作った台帳
        ob.save(self.ws / fe.STATE, state)
        config = ob.read(self.ws / ob.CONFIG)
        config["feed"]["backfill_hours"] = 168
        ob.save(self.ws / ob.CONFIG, config)
        self.sync(NOW + dt.timedelta(minutes=1))
        self.assertEqual(ft.run(self.ws, ["山田"], now=NOW + dt.timedelta(minutes=2))["submitted"]["state"], "empty")
        self.assertEqual(fc.load(self.ws)["cards"], [])
        self.assertEqual(len(self.events()), 3)   # 既存のノートは消さない

    def test_all_notes_can_be_restored_by_setting(self):
        self.scene(notes="all")
        self.assertEqual({ob.Note(p).fields["title"] for p in self.events()}, {"plan", "noise"})

    def cards(self):
        return fc.load(self.ws).get("cards", [])

    def test_floor_keeps_strong_or_next_or_due_without_a_card(self):
        self.prepare()
        self.post("mine", "a", "山田さん、確認をお願いします", author="田中", posted=self.at(-30))
        self.post("todo", "b", "資料を共有します", author="田中", posted=self.at(-25))
        self.post("soon", "c", "見積りの提出", author="田中", posted=self.at(-20), due_at="2026-12-19")
        self.post("noise", "n", "了解です", author="鈴木", posted=self.at(-15))
        self.sync()
        self.judge({"mine": (None, 4), "todo": (None, 2), "soon": (None, 4), "noise": (None, 1)},
                   nexts={"todo": "資料を読む"})
        found = {row["title"]: row for row in self.cards()}
        self.assertEqual(set(found), {"mine", "todo", "soon"})
        for row in found.values():
            self.assertTrue(row.get("floor"))
            self.assertNotIn("ask", row)
            self.assertEqual(row["visibility"], "public")
            self.assertTrue(row["sources"])
        page = self.today()
        self.assertIn("残す条件に当たるため表示しています", page)
        self.assertNotIn("おすすめで進める", page)
        listed = (self.base / fc.LIST_NOTE).read_text(encoding="utf-8")
        self.assertIn("**noise**", listed)
        self.assertNotIn("**mine**", listed)

    def test_floor_stays_waiting_until_ai_or_timeout(self):
        self.prepare()
        self.post("mine", "a", "山田さん、確認をお願いします", author="田中", posted=self.at(-30))
        self.sync()
        self.assertEqual(self.cards(), [])
        self.assertGreaterEqual(fc.load(self.ws).get("waiting", 0), 1)

    def test_answered_floor_version_is_not_shown_again(self):
        self.prepare()
        self.post("mine", "a", "山田さん、確認をお願いします", author="田中", posted=self.at(-30))
        self.sync()
        self.judge({"mine": (None, 4)})
        self.today()
        self.click("判断不要")
        self.assertEqual(self.cards(), [])

    def test_private_card_hides_all_source_text_on_today(self):
        self.prepare()
        private = self.open_private()
        fixtures.post_file(private, "PRIVATE-FILENAME-MARKER.md", id="plan", body="山田さん、B 案で進めてよいですか",
                           author="PRIVATE-AUTHOR-MARKER", posted_at=self.at(-30), thread_id="t",
                           title="PRIVATE-TITLE-MARKER")
        self.sync()
        card = {**CARD, "ask": "PRIVATE-ASK-MARKER を進めますか？", "sources": ["s0"]}
        self.judge({"PRIVATE-TITLE-MARKER": (card, 4)})
        [row] = self.cards()
        self.assertEqual(row["visibility"], "private")
        self.assertEqual(row.get("ask"), card["ask"])
        # 下流の失敗理由も非共有本文を含み得る。
        path = layout.at(self.ws, fc.CARDS)
        data = ob.read(path)
        data["cards"][0]["problem"] = "PRIVATE-ERROR-MARKER"
        ob.save(path, data)
        page = self.today()
        self.assertIn("非共有の出来事を確認", page)
        self.assertIn("非共有のため詳細は元の会話で確認", page)
        self.assertIn("出来事を開く", page)
        self.assertIn("提案を作る（承認は別に確認）", page)
        self.assertNotIn("PRIVATE-", page)
        for hidden in (CARD["background"], CARD["recommend"], CARD["why"], CARD["unknown"], CARD["draft"],
                       "**背景**", "返信の下書き"):
            self.assertNotIn(hidden, page)
        self.click("提案を作る（承認は別に確認）")
        [path] = (self.ws / ".goalie/discovery/proposals").glob("pf*.json")
        self.assertEqual(ob.read(path)["status"], "pending")
        # 提案ノート名にも問いが含まれる。今日にはリンク先名も出さない。
        page = self.today(4)
        self.assertIn("非共有のため詳細は提案ノートで確認", page)
        self.assertIn("提案一覧を開く", page)
        self.assertNotIn("PRIVATE-", page)
        for hidden in (CARD["background"], CARD["why"], CARD["draft"]):
            self.assertNotIn(hidden, page)

    def test_floor_does_not_hide_existing_verified_offer(self):
        self.prepare()
        self.post("mine", "a", "山田さん、確認をお願いします", author="田中", posted=self.at(-30))
        self.sync()
        pilot = tp.Pilot(self.ws, NOW.astimezone(dt.timezone.utc))
        result = pilot.prepare()
        [item] = tp.read_json(pilot.pending)["snapshot"]
        pilot.collect(json.dumps({"work_id": result["batch_id"], "proposals": [
            {"kind": "investigate", "summary": "既存作業案マーカー", "source_ids": [item["source_id"]]}]}))
        [row] = pilot._catalog()["rows"].values()
        tp.write_json(pilot.evidence, {"candidates": {row["candidate_id"]: {
            "kind": row["kind"], "version": row["version"], "checked_at": NOW.isoformat(), "coverage_complete": True}}})
        self.assertIn("OK（表示した案を依頼）", self.today(0))
        self.judge({"mine": (None, 4)})
        self.assertTrue(self.cards()[0]["floor"])
        page = self.today()
        self.assertIn("OK（表示した案を依頼）", page)
        self.assertIn("既存作業案マーカー", page)
        self.assertNotIn("残す条件に当たるため表示しています", page)

    def test_partial_overlap_does_not_hide_any_work(self):
        now = {"a": {"identity": "one"}, "b": {"identity": "two"}}
        offer = {"source_ids": ["a", "b"]}
        for card in ({"identities": ["one"], "ask": "question", "visibility": "public"},
                     {"identities": ["one", "unseen"], "floor": True}):
            with self.subTest(card=card):
                self.assertEqual(tv.deduplicate_decisions([card], [offer], now), ([card], [offer]))
        card = {"identities": ["one", "two"], "ask": "question", "visibility": "public"}
        self.assertEqual(tv.deduplicate_decisions([card], [offer], now), ([card], []))

    def test_private_stale_note_path_is_not_rendered(self):
        now = NOW
        card = {"event": "fe-" + "a" * 24, "version": "1"*64, "title": "SECRET-TITLE",
                "note": "agent/feed/SECRET-NOTE", "due": "", "sources": ["SECRET-SOURCE"],
                "visibility": "private", "problem": "SECRET-ERR"}
        page = "\n".join(tv.card_lines(card, now, buttons=True))
        self.assertNotIn("SECRET-", page)
        self.assertIn("出来事の一覧を開く", page)

    def open_private(self, *, allow=True):
        private = self.inbox.parent / "dm"
        config = self.ws / fixtures.CONFIG
        before = json.loads(config.read_text(encoding="utf-8"))
        fixtures.configure(self.ws, [self.inbox], [private])
        data = json.loads(config.read_text(encoding="utf-8"))
        data = {**before, "posts": {**data["posts"], "me": ["山田"], "allow_private_copilot": allow}}
        config.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return private

    def test_missing_visibility_hides_card_details_on_today(self):
        self.scene()
        self.judge({"plan": ({**CARD, "draft": ""}, 4)})
        path = layout.at(self.ws, fc.CARDS)
        data = ob.read(path)
        data["cards"][0].pop("visibility", None)
        ob.save(path, data)
        page = self.today()
        self.assertIn("非共有のため詳細は元の会話で確認", page)
        self.assertIn("提案を作る（承認は別に確認）", page)
        for hidden in (CARD["background"], CARD["recommend"], CARD["why"], CARD["unknown"], "**背景**"):
            self.assertNotIn(hidden, page)

    def test_held_keeps_strong_without_due_when_model_is_blocked(self):
        self.prepare()
        private = self.open_private(allow=False)
        fixtures.post_file(private, "mine.md", id="mine", body="山田さん、確認をお願いします",
                           author="田中", posted_at=self.at(-30), thread_id="a", title="mine")
        self.sync()
        [row] = self.cards()
        self.assertEqual(row["title"], "mine")
        self.assertNotIn("ask", row)
        self.assertNotIn("floor", row)
        page = self.today()
        self.assertIn("### 非共有の出来事を確認", page)
        self.assertNotIn("### mine", page)
        self.assertIn("判断カードはありません。元の会話を見てください。", page)
        self.assertNotIn("おすすめで進める", page)

    def test_held_keeps_strong_without_due_after_wait(self):
        self.prepare()
        self.post("mine", "a", "山田さん、確認をお願いします", author="田中", posted=self.at(-30))
        self.sync()
        self.assertEqual(self.cards(), [])
        self.sync(NOW + dt.timedelta(hours=fc.WAIT_HOURS))
        [row] = self.cards()
        self.assertEqual(row["title"], "mine")
        self.assertNotIn("ask", row)
        listed = self.base / fc.LIST_NOTE
        if listed.exists():
            self.assertNotIn("**mine**", listed.read_text(encoding="utf-8"))
        page = self.today(int(fc.WAIT_HOURS * 60) + 1)
        self.assertIn("### mine", page)
        self.assertIn("判断カードはありません。元の会話を見てください。", page)

    def test_private_go_without_draft_stays_pending(self):
        self.prepare()
        private = self.open_private()
        fixtures.post_file(private, "plan.md", id="plan", body="山田さん、B 案で進めてよいですか",
                           author="田中", posted_at=self.at(-30), thread_id="t", title="plan")
        self.sync()
        card = {**CARD, "draft": "", "sources": ["s0"]}
        self.judge({"plan": (card, 4)})
        page = self.today()
        self.assertIn("提案を作る（承認は別に確認）", page)
        self.assertNotIn("おすすめで進める", page)
        self.click("提案を作る（承認は別に確認）")
        [path] = (self.ws / ".goalie/discovery/proposals").glob("pf*.json")
        self.assertEqual(ob.read(path)["status"], "pending")

    def test_public_card_is_redacted_before_feed_sync_after_visibility_change(self):
        self.scene()
        self.judge({"plan": ({**CARD, "draft": ""}, 4)})
        self.assertIn(CARD["ask"], self.today())
        fixtures.configure(self.ws, [], [self.inbox])
        # フィードの控えはまだ公開のまま。今日の描画は最新の出典区分を使う。
        page = self.today(3)
        self.assertEqual(self.cards()[0]["visibility"], "public")
        self.assertIn("非共有の出来事を確認", page)
        self.assertNotIn(CARD["ask"], page)
        self.assertNotIn("おすすめで進める", page)

    def test_visibility_change_discards_the_shown_answer(self):
        self.scene()
        self.judge({"plan": ({**CARD, "draft": ""}, 4)})
        page = self.today()
        self.assertIn("おすすめで進める", page)
        fixtures.configure(self.ws, [], [self.inbox])
        config = self.ws / fixtures.CONFIG
        data = json.loads(config.read_text(encoding="utf-8"))
        data["posts"]["me"] = ["山田"]
        data["posts"]["allow_private_copilot"] = True
        config.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        self.click("おすすめで進める")
        self.assertFalse(list((self.ws / ".goalie/discovery/proposals").glob("pf*.json")))
        self.assertEqual(len(self.cards()), 1)
        self.assertEqual(self.cards()[0]["visibility"], "private")


if __name__ == "__main__":
    unittest.main()
