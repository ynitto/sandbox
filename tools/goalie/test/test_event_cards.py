"""判断カード（event_cards）を、投稿 → AI の整理 → 「今日」のボタン → 仕事まで通して確かめる。"""
import datetime as dt
import json
import unittest

import test_event_list as base
import test_event_triage as triage
import event_cards as fc
import event_list as fe
import event_triage as ft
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
    setUp = base.EventListTests.setUp
    save_policy = base.EventListTests.save_policy
    post = base.EventListTests.post
    sync = base.EventListTests.sync
    events = base.EventListTests.events
    at = base.EventListTests.at
    tune = base.EventListTests.tune

    def prepare(self, **events):
        base.EventListTests.prepare(self, **{"backfill_hours": 168, **events})
        path = self.ws / fixtures.CONFIG
        data = json.loads(path.read_text(encoding="utf-8"))
        data["event_triage"] = {}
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

    def scene(self, **events):
        self.prepare(**events)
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
                     "返信の下書き", "別の答えにするときは「自分でやる」を選び"):
            self.assertIn(part, page)
        for gone in ("判断不要とみたもの", "agent/events", "出来事を開く"):
            self.assertNotIn(gone, page)   # ノートや一覧へは誘導しない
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
                         {"shown": 1, "same_day": 1, "skipped": 1, "used_past": 0, "answered": 1, "followed": 0})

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

    def later(self, body="山田さん、移行を B 案で進めてよいですか", thread="u", **extra):
        """翌日に届いた、別の会話の似た依頼。"""
        self.post("again", thread, body, author="佐藤", posted=self.at(60 * 24), **extra)
        self.sync(NOW + dt.timedelta(minutes=60 * 24 + 10))

    def test_past_answer_is_offered_and_shown_when_cited(self):
        self.scene()
        self.assertNotIn("前回の判断]", self.judge({"plan": (CARD, 4)}))
        self.today()
        self.click("自分でやる")
        self.later()
        prompt = self.judge({"again": ({**CARD, "sources": ["s0"]}, 4)}, minute=60 * 24 + 11)
        self.assertRegex(prompt, r"\[s\d+ 前回の判断\] .*「田中さんに、移行を B 案で進めてよいと返しますか？」に「自分でやる」と答えました"
                                 r"（そのときのおすすめ: B 案で進める）")
        self.assertNotIn("**前回の判断**", self.today(60 * 24 + 12))   # 根拠に挙げていなければ出さない
        self.post("more", "u", "どうでしょうか", author="佐藤", posted=self.at(60 * 26))
        self.sync(NOW + dt.timedelta(minutes=60 * 26 + 5))
        prompt = self.judge({"again": ({**CARD, "sources": ["s0", "s3"]}, 4)}, minute=60 * 26 + 6)
        number = prompt.split(" 前回の判断]")[0].rsplit("[", 1)[1]
        card = fc.load(self.ws)["cards"][0]
        self.assertEqual(bool(card["precedent"]), number == "s3")
        self.assertEqual(number, "s3")
        page = self.today(60 * 26 + 8)
        self.assertIn("**前回の判断**　", page)
        self.assertIn("「自分でやる」と答えました", page)
        self.assertEqual((fc.load(self.ws)["recent"], fc.load(self.ws)["used_past"]), (2, 1))

    def test_other_answer_from_the_note_is_remembered_with_its_words(self):
        self.scene()
        self.judge({"plan": (CARD, 4)})
        note = ob.Note(self.events()[0])
        note.update(dict(propose=True, propose_note="内訳を確認してから返す"))
        self.sync(NOW + dt.timedelta(minutes=5))
        [answer] = self.event("plan")["answers"]
        self.assertEqual((answer["choice"], answer["note"], answer["ask"]), ("other", "内訳を確認してから返す", CARD["ask"]))
        self.later()
        prompt = self.judge({"again": (None, 2)}, minute=60 * 24 + 11)
        self.assertIn("「別の答え: 内訳を確認してから返す」と答えました", prompt)

    def test_unsent_request_with_past_material_can_be_withdrawn(self):
        import job_sweep
        self.scene()
        self.judge({"plan": (CARD, 4)})
        self.today()
        self.click("自分でやる")
        self.later()
        now = NOW + dt.timedelta(minutes=60 * 24 + 11)
        ft.run(self.ws, ["山田"], now=now)
        job_id = ft.load_ledger(self.ws)["pending"]["job_id"]
        self.assertTrue(job_sweep.withdraw_unsent(self.ws, self.box, job_id, ft.LABEL))

    # ------------------------------------------------------------ 答えたあとを追う

    def day(self, days, hour=0):
        """NOW から days 日後の分。NOW は 12/19 の昼。"""
        return 60 * 24 * days + 60 * hour

    def sync_day(self, days):
        self.sync(NOW + dt.timedelta(minutes=self.day(days)))
        return fc.load(self.ws)["cards"]

    def asked(self, days):
        """その日に出ている、約束・返事の確認。"""
        return [c for c in self.sync_day(days) if "を確認しますか" in c.get("ask", "")]

    def handled(self, due, **events):
        """「自分でやる」と答えた、期限つきの 1 件。"""
        self.prepare(**events)
        self.post("plan", "t", "山田さん、B 案で進めてよいですか", author="田中", posted=self.at(-30), due_at=due)
        self.sync()
        self.judge({"plan": (CARD | {"sources": ["s0"]}, 4)})
        self.today()
        self.click("自分でやる")
        self.assertEqual(fc.load(self.ws)["cards"], [])

    def test_self_answer_comes_back_once_on_the_eve(self):
        self.handled("2026-12-23")
        self.assertEqual(self.sync_day(2), [])
        [card] = self.sync_day(3)
        page = self.today(self.day(3) + 1)
        self.assertIn("### 田中さんに、移行を B 案で進めてよいと返しますか？　明日まで", page)
        self.assertIn("12/19 に「自分でやる」と答えました。この会話に返信も完了も見当たりません。", page)
        self.assertEqual(len(self.sync_day(6)), 1)          # 答えるまでは残す
        self.today(self.day(6) + 1)
        self.click("自分でやる", self.day(6) + 2)
        self.assertEqual(self.sync_day(7), [])
        self.assertEqual(fe.stats(self.ws, NOW + dt.timedelta(days=7))["cards"], {"shown": 1, "same_day": 1, "skipped": 0, "used_past": 0, "answered": 1, "followed": 0})

    def test_self_answer_does_not_come_back_without_reason(self):
        self.handled("2026-12-20")                          # 前日に答えた
        self.assertEqual([self.sync_day(n) for n in (0, 1, 2)], [[], [], []])

    def test_self_answer_does_not_come_back_after_a_reply_or_without_deadline(self):
        self.handled("")
        self.assertEqual(self.sync_day(3), [])
        self.post("plan", "t", "山田さん、B 案で進めてよいですか", author="田中", posted=self.at(-30), due_at="2026-12-23")
        self.post("mine", "t", "返信しました。B 案でお願いします", author="山田", posted=self.at(90))
        self.assertFalse([c for c in self.sync_day(3) if c.get("again")])

    def promise(self, *later, author="佐藤", body="見積りは 22 日までに送ります", kind="owed", due="2026-12-22", **events):
        import posts_mark as pm
        self.prepare(**events)
        self.post("quote", "q", body, author=author, posted=self.at(-30))
        for n, (who, text, minute) in enumerate(later):
            self.post(f"later{n}", "q", text, author=who, posted=self.at(minute))
        item = next(i for i in posts.scan(self.ws) if i["title"] == "quote")
        path = self.ws / pm.LEDGER
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"version": pm.VERSION, "processed": {}, "attempts": {}, "daily": {}, "pending": None, "marks": {
            item["identity"]: {"body_hash": item["body_hash"], "follow_up": kind, "due_at": due, "visibility": "public"}}}), encoding="utf-8")
        self.sync()
        self.assertEqual(self.event("quote")["direction"], "相手の回答待ち" if not later else self.event("quote")["direction"])

    def test_overdue_promise_becomes_a_card_and_the_reminder_waits_for_approval(self):
        self.promise(("山田", "ありがとうございます", -20))
        self.assertEqual(self.asked(3), [])                 # 期限の当日までは聞かない
        [card] = self.asked(4)
        page = self.today(self.day(4) + 1)
        for part in ("### 佐藤さんに、「quote」の状況を確認しますか？　期限切れ（12/22）", "期限の 12/22 を過ぎました",
                     "**不明な点**　別の場所で連絡が済んでいないか", "状況はいかがでしょうか", "別の答えにするときは「自分でやる」を選び"):
            self.assertIn(part, page)
        self.click("提案を作る（承認は別に確認）", self.day(4) + 2)
        [path] = (self.ws / ".goalie/discovery/proposals").glob("pf*.json")
        row = ob.read(path)
        self.assertEqual((row["status"], row["risk"]), ("pending", "external"))   # 下書きがあるので承認は別
        self.assertEqual(self.sync_day(5), [])

    def test_promise_is_asked_once(self):
        self.promise()
        self.sync_day(4)
        self.today(self.day(4) + 1)
        self.click("自分でやる", self.day(4) + 2)
        self.assertEqual([self.sync_day(n) for n in (5, 10)], [[], []])

    def test_private_follow_up_hides_its_text(self):
        import today_view
        card = dict(CARD, event="fe-" + "0" * 24, version="v", title="題", due="2026-12-20", sources=["出典"], note="",
                    again="12/19 に答えました", precedent="前の答え", visibility="private")
        page = "\n".join(today_view.card_lines(card, NOW, buttons=True))
        for hidden in (CARD["ask"], CARD["draft"], "12/19 に答えました", "前の答え", "出典"):
            self.assertNotIn(hidden, page)
        self.assertIn("12/19 に答えました", "\n".join(today_view.card_lines({**card, "visibility": "public"}, NOW, buttons=True)))

    def test_promise_with_news_is_not_chased(self):
        self.promise(("佐藤", "送りました", 60))
        self.assertFalse([c for c in self.sync_day(4) if "状況を確認" in c.get("ask", "")])

    def test_own_request_without_reply_is_chased_but_not_when_too_old(self):
        self.promise(author="山田", body="佐藤さん、22 日までに見積りをください", kind="waiting")
        self.assertEqual(self.asked(30), [])
        [card] = self.asked(4)
        self.assertEqual(card["ask"], "「quote」の返事を確認しますか？")
        # 期限のあとに自分で確認したら下げる
        self.post("nudge", "q", "いかがですか", author="山田", posted=self.at(self.day(4) + 5))
        self.assertFalse([c for c in self.sync_day(5) if "返事を確認" in c.get("ask", "")])

    def test_return_day_and_chase_days_follow_the_settings(self):
        self.handled("2026-12-23", remind_days=2)
        self.assertEqual(len(self.sync_day(2)), 1)

    def test_return_can_be_stopped(self):
        self.handled("2026-12-23", remind_days=0)
        self.assertEqual([self.sync_day(n) for n in (3, 4)], [[], []])

    def test_chase_days_follow_the_settings(self):
        self.promise(chase_after_days=3, chase_within_days=5)
        self.assertEqual([len(self.asked(n)) for n in (9, 5, 6)], [0, 0, 1])   # 期限は 3 日後

    def test_chase_can_be_stopped(self):
        self.promise(chase_within_days=0)
        self.assertEqual(self.asked(4), [])

    def test_retired_settings_are_never_read(self):
        """廃止した設定は、値も型も見ない。壊れていても止まらず、既定値で動き、書き換えもしない。"""
        self.prepare()
        for events in ({"due_days": -1}, {"remind_days": "1"}, {"events": False}, {"chase_within_days": 366}, [], "x", None):
            with self.subTest(events):
                path = self.ws / ob.CONFIG
                ob.save(path, {**ob.read(path), "events": events})
                before = path.read_bytes()
                self.sync()
                self.assertEqual(fe.settings(), fe.DEFAULTS)
                self.assertEqual(path.read_bytes(), before)

    def test_due_days_decides_what_is_near(self):
        item = dict(status="open", needs_reply=False, due_at="2026-12-24")
        event = {"recurrence": ""}
        self.assertEqual([fe.direction(event, [item], NOW.date(), days) for days in (3, 5)], ["", fe.DIRECTIONS["due"]])

    def test_number_of_cards_follows_the_setting(self):
        import today_view
        from types import SimpleNamespace as NS
        self.assertEqual([today_view.show_limit(NS(cfg=cfg)) for cfg in ({}, {"show_limit": 8})], [5, 8])
        for wrong in (0, 21, "5", True):
            with self.assertRaises(ValueError):
                today_view.show_limit(NS(cfg={"show_limit": wrong}))

    def test_waiting_for_others_is_not_a_decision_before_the_deadline(self):
        self.promise()
        self.judge({})                                      # AI はカード不要と答えた
        self.assertEqual(self.sync_day(1), [])              # 相手の番。「相手待ち」に並ぶ
        self.assertEqual(self.event("quote")["direction"], fe.WAITING)
        self.assertEqual(len(self.asked(4)), 1)

    def test_private_card_can_be_read_in_its_note(self):
        self.prepare()
        self.set_private_vault(False)
        private = self.open_private()
        fixtures.post_file(private, "plan.md", id="plan", body="山田さん、B 案で進めてよいですか",
                           author="田中", posted_at=self.at(-30), thread_id="t", title="plan")
        self.sync()
        self.judge({"plan": ({**CARD, "draft": "## 経過\nB 案でお願いします", "sources": ["s0"]}, 4)})
        body = ob.Note(self.events()[0]).body
        section = body.split("\n## 判断の材料\n", 1)[1].split("\n## ", 1)[0]
        for part in (CARD["ask"], CARD["background"], CARD["recommend"], CARD["why"], CARD["unknown"], "B 案でお願いします"):
            self.assertIn(part, section)
        self.assertLess(body.index("## 判断の材料"), body.index("## 投稿"))
        self.assertNotIn(CARD["ask"], self.today())
        self.sync(NOW + dt.timedelta(minutes=5))
        self.assertEqual(ob.Note(self.events()[0]).body.count("## 判断の材料"), 1)
        # 続報で問いが古くなれば、前の問いを残さない。
        fixtures.post_file(private, "more.md", id="more", body="C 案も出ました", author="田中",
                           posted_at=self.at(6), thread_id="t", title="more")
        self.sync(NOW + dt.timedelta(minutes=7))
        body = ob.Note(self.events()[0]).body
        self.assertNotIn(CARD["ask"], body)
        self.assertIn("いま決めることはありません。", body)

    def test_answer_waits_for_the_proposal_and_keeps_its_rejection(self):
        import goalie
        self.scene()
        self.judge({"plan": (CARD, 4)})
        self.today()
        self.click("提案を作る（承認は別に確認）")
        scanned = {item["identity"]: item for item in posts.scan(self.ws)}
        answers = lambda: fc.judgments(self.ws, fe.load(self.ws)["events"], scanned)["answers"]  # noqa: E731
        self.assertEqual(answers(), [])                     # 提案を作っただけでは、答えが決まっていない
        queue = self.ws / ".goalie/discovery/proposals"
        [path] = queue.glob("pf*.json")
        row, digest = goalie.read_sync_proposal(path)
        note = type("Answer", (), {"fields": {"decision": "却下", "decision_reason": "費用の内訳が先"}})()
        ob.decide(self.ws, goalie, queue, row, digest, note)
        self.assertEqual(ob.read(path)["status"], "rejected")
        self.sync(NOW + dt.timedelta(minutes=5))
        [answer] = answers()
        self.assertIn("「おすすめを却下: 費用の内訳が先」と答えました", answer["said"])
        cards = fe.stats(self.ws, NOW + dt.timedelta(hours=1))["cards"]
        self.assertEqual((cards["answered"], cards["followed"]), (1, 0))

    def test_follow_ups_share_the_five_card_limit(self):
        import today_view
        self.promise()
        for n in range(6):
            self.post(f"p{n}", f"x{n}", f"山田さん、件{n} を見てください", author="田中", posted=self.at(-30 - n), due_at="2026-12-24")
        self.sync()
        self.judge({f"p{n}": (CARD | {"sources": ["s0"]}, 4) for n in range(6)})
        self.sync_day(4)
        page = self.today(self.day(4) + 1)
        self.assertIn("**決めること 7件**（5件ずつ表示）", page)
        self.assertEqual(page.count("**おすすめ**"), today_view.OFFER_LIMIT)
        path = self.ws / fixtures.CONFIG
        data = json.loads(path.read_text(encoding="utf-8"))
        data["today_pilot"]["show_limit"] = 2
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        page = self.today(self.day(4) + 2)
        self.assertIn("**決めること 7件**（2件ずつ表示）", page)
        self.assertEqual(page.count("**おすすめ**"), 2)

    def shelf(self, visibility):
        row = dict(id="x", kind="", locations=[], at="2026-12-01T00:00:00+09:00", summary="移行を B 案で進めてよいか",
                   visibility=visibility, hashes={"teams:g:old": "h"}, recommend="進める", said="答えの記録")
        page = dict(title="移行計画", aliases=[], body="手順", path=self.ws / "p.md", visibility=visibility)
        return {"works": [], "pages": [page], "answers": [row], "answer_limit": 3}

    def test_private_past_reaches_only_private_events(self):
        self.scene()
        member = next(item for item in posts.scan(self.ws) if item["title"] == "plan")
        member = {**member, "body": "移行計画を B 案で進めてよいですか"}
        event = self.event("plan")
        kinds = lambda event, item, shelf: [row["kind"] for row in fc.context(event, [item], [], shelf)[0]]
        self.assertEqual(kinds(event, member, self.shelf("private")), [])
        self.assertEqual(kinds(event, member, self.shelf("public")), ["Wiki", "前回の判断"])
        hidden = {**member, "visibility": "private"}
        self.assertEqual(kinds({**event, "visibility": "private"}, hidden, self.shelf("private")), ["Wiki", "前回の判断"])
        # 送る直前の確認に、答えの元になった投稿も含める。
        self.assertEqual(fc.context(event, [member], [], self.shelf("public"))[1], {"teams:g:old": "h"})

    def test_answer_is_dropped_when_its_post_is_gone_or_hidden(self):
        self.scene()
        self.judge({"plan": (CARD, 4)})
        self.today()
        self.click("自分でやる")
        events = fe.load(self.ws)["events"]
        scanned = {item["identity"]: item for item in posts.scan(self.ws)}
        self.assertEqual([row["visibility"] for row in fc.judgments(self.ws, events, scanned)["answers"]], ["public"])
        ident = self.event("plan")["identities"][0]
        hidden = {**scanned, ident: {**scanned[ident], "visibility": "private"}}
        self.assertEqual([row["visibility"] for row in fc.judgments(self.ws, events, hidden)["answers"]], ["private"])
        for lost in ({k: v for k, v in scanned.items() if k != ident},
                     {**scanned, ident: {**scanned[ident], "deleted": True}}):
            self.assertEqual(fc.judgments(self.ws, events, lost)["answers"], [])

    def test_digest_topic_brings_posts_from_other_channels(self):
        self.scene()
        pool = posts.scan(self.ws)
        ids = {item["title"]: item["identity"] for item in pool}
        import knowledge_digest as kd
        key = "public|teams:x|kw:移行計画"
        topic = dict(label="移行計画", file="digest/移行計画.md", visibility="public", deleted=[],
                     posts=["public|" + ids["noise"]])
        ledger = {"version": 2, "posts": {}, "topics": {key: topic}, "units": {}}
        kd.save_ledger(self.ws, ledger)
        pool = [{**item, "channel": "別の場所", "scope": "別",
                 "posted_at": (NOW - dt.timedelta(days=20)).isoformat()} if item["title"] == "noise" else item for item in pool]
        plan = next(item for item in pool if item["title"] == "plan")
        shelf = {"works": [], "pages": [], "topics": fc.topics(self.ws)}
        rows = lambda member: [row for row in fc.context(self.event("plan"), [member], pool, shelf)[0] if row["kind"] == "同じ話題"]
        self.assertEqual(rows(plan), [])
        [row] = rows({**plan, "body": "移行計画の件です"})   # まだ話題に入っていない会話は話題名で探す
        self.assertEqual(row["ref"], {"identity": ids["noise"], "via": "topic"})

    def test_approved_criterion_is_given_whole_and_linked(self):
        self.scene()
        card = {"title": "内訳を確認する", "条件": "費用が増えた", "decision": "確認する", "例外": "1 万円以下", "未確認": "なし"}
        shelf = {"works": [], "pages": [], "criteria": lambda query, private: [{"id": "jc-1", "card": card}]}
        member = next(item for item in posts.scan(self.ws) if item["title"] == "plan")
        [row] = fc.context(self.event("plan"), [member], [], shelf)[0]
        self.assertIn("例外: 1 万円以下", row["text"])
        self.assertEqual(fc.links(self.base, {"sources": [row["ref"]]}, {}), ["判断基準「内訳を確認する」"])
        card["条件"] = "長い" * fc.MAX_CRITERION
        self.assertEqual(fc.context(self.event("plan"), [member], [], shelf)[0], [])   # 切って渡さない

    def test_untouched_old_home_gets_the_new_sections(self):
        self.scene()
        path = self.base / "today.md"
        stock = path.read_text(encoding="utf-8")
        new = stock[stock.index("## 確認待ち"):]
        # 直前の版が配った形。一覧が無くなったので、手を入れていなければ新しい形に置き換える。
        last = """## 確認待ち

![[agent/events.base#確認待ち]]

> [!example]- 進行中と相手待ち
> ![[agent/events.base#エージェントの番]]
> ![[agent/events.base#相手待ち]]
> [[agent/requests.base|依頼]] ・ [[agent/threads.base|スレッド]] ・ [[agent/events.base#番ボード|番ボード]]

> [!calendar]- 今週の期限
> ```tasks
> not done
> path includes agent/
> due before in 7 days
> sort by due
> ```

[[agent/events/判断不要|判断不要の一覧]] ・ [[agent/events.base#新着|新着]] ・ [[agent/events.base|全件]] ・ [[agent/ideas.base|提案]] ・ [[agent/events.base#計測|計測]]
"""
        # その前の版が配った形。
        older = last.replace("## 確認待ち\n\n![[agent/events.base#確認待ち]]\n",
                             "## あなたの番\n\n![[agent/events.base#あなたの番]]\n\n![[agent/events.base#方向性あり]]\n"
                             ).replace("[[agent/events/判断不要|判断不要の一覧]] ・ ", "")
        views = self.base / "threads.base"
        current = views.read_bytes()
        views.write_text('views: []', encoding="utf-8")
        path.write_text(stock.replace(new, last), encoding="utf-8")
        self.assertIn("events.base#確認待ち", self.today())
        views.write_bytes(current)
        self.assertIn(new.strip(), self.today())
        for old in (last, older):
            with self.subTest(old[:10]):
                path.write_text(stock.replace(new, old), encoding="utf-8")
                page = self.today()
                self.assertIn(new.strip(), page)
                self.assertNotIn("events.base", page)
                self.assertNotIn("agent/events/", page)
        path.write_text(stock.replace(new, last.replace("今週の期限", "自分で直した見出し")), encoding="utf-8")
        self.assertIn("自分で直した見出し", self.today())   # 手を入れたホームは書き換えない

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
        self.tune(backfill_hours=168)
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
        self.set_private_vault(False)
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
        self.assertIn("この画面には非共有の判断は出ません", page)
        for hidden in ("PRIVATE-", "today_card_", "決めること ", "非共有の出来事"):
            self.assertNotIn(hidden, page)
        for hidden in (CARD["background"], CARD["recommend"], CARD["why"], CARD["unknown"], CARD["draft"],
                       "**背景**", "返信の下書き"):
            self.assertNotIn(hidden, page)
        self.set_private_vault(True)   # 非共有の vault と明示したときだけ、カードで決められる
        self.today()
        self.click("提案を作る（承認は別に確認）")
        [path] = (self.ws / ".goalie/discovery/proposals").glob("pf*.json")
        self.assertEqual(ob.read(path)["status"], "pending")
        # 提案ノート名にも問いが含まれる。今日にはリンク先名も件数も出さない。
        self.set_private_vault(False)
        page = self.today(4)
        for hidden in ("PRIVATE-", "決めること ", "非共有のため"):
            self.assertNotIn(hidden, page)
        for hidden in (CARD["background"], CARD["why"], CARD["draft"]):
            self.assertNotIn(hidden, page)

    def set_private_vault(self, value):
        path = self.ws / fixtures.CONFIG
        data = json.loads(path.read_text(encoding="utf-8"))
        if value is None:
            data["today_pilot"].pop("private_vault", None)
        else:
            data["today_pilot"]["private_vault"] = value
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def private_today_scene(self):
        self.prepare()
        private = self.open_private()
        fixtures.post_file(private, "PRIVATE-FILENAME-MARKER.md", id="plan", body="山田さん、B 案で進めてよいですか",
                           author="PRIVATE-AUTHOR-MARKER", posted_at=self.at(-30), thread_id="t",
                           title="PRIVATE-TITLE-MARKER")
        self.sync()
        card = {**CARD, "ask": "PRIVATE-ASK-MARKER を進めますか？", "sources": ["s0"]}
        self.judge({"PRIVATE-TITLE-MARKER": (card, 4)})
        return card

    def test_private_cards_and_proposals_are_shown_with_explicit_true(self):
        card = self.private_today_scene()
        self.set_private_vault(True)
        page = self.today()
        self.assertIn(card["ask"], page)
        self.assertIn(CARD["draft"], page)
        self.assertIn("非共有", page)
        self.assertIn("**背景**", page)
        self.assertIn(CARD["background"], page)
        self.assertIn("提案を作る（承認は別に確認）", page)
        self.assertNotIn("おすすめで進める", page)
        self.assertNotIn("この画面には非共有の判断は出ません", page)
        self.click("提案を作る（承認は別に確認）")
        [path] = (self.ws / ".goalie/discovery/proposals").glob("pf*.json")
        self.assertEqual(ob.read(path)["status"], "pending")
        page = self.today(4)
        self.assertIn("PRIVATE-ASK-MARKER", page)
        self.assertIn("提案を開いて判定する", page)
        proposal = ob.read(path)
        self.assertIn(proposal["title"], page)
        self.assertIn(CARD["draft"], page)
        for value in (None, False, 1, "true"):
            with self.subTest(value=value):
                self.set_private_vault(value)
                page = self.today(5)
                self.assertIn("この画面には非共有の判断は出ません", page)
                self.assertNotIn("決めること ", page)
                self.assertNotIn("提案を開いて判定する", page)
                self.assertNotIn(proposal["title"], page)
                self.assertNotIn(proposal["why"], page)
                self.assertNotIn("PRIVATE-", page)
                self.assertNotIn(CARD["draft"], page)

    def test_private_cards_are_hidden_unless_explicitly_enabled(self):
        card = self.private_today_scene()
        for value in (None, False, 1, "true"):
            with self.subTest(value=value):
                self.set_private_vault(value)
                page = self.today()
                self.assertIn("この画面には非共有の判断は出ません", page)
                self.assertNotIn("today_card_", page)
                self.assertNotIn(card["ask"], page)
                self.assertNotIn("PRIVATE-", page)
                self.assertNotIn(CARD["draft"], page)
                self.assertNotIn(CARD["background"], page)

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
                "note": "agent/events/SECRET-NOTE", "due": "", "sources": ["SECRET-SOURCE"],
                "visibility": "private", "problem": "SECRET-ERR"}
        self.assertEqual(tv.card_lines(card, now, buttons=True), [])
        page = "\n".join(tv.card_lines(card, now, buttons=True, reveal_private=True))
        self.assertNotIn("SECRET-NOTE", page)   # 見せるときも、残った出来事ノートへは誘導しない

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
        self.set_private_vault(False)
        self.judge({"plan": ({**CARD, "draft": ""}, 4)})
        path = layout.at(self.ws, fc.CARDS)
        data = ob.read(path)
        data["cards"][0].pop("visibility", None)
        ob.save(path, data)
        page = self.today()
        self.assertIn("この画面には非共有の判断は出ません", page)
        for hidden in (CARD["ask"], "today_card_", CARD["background"], CARD["recommend"], CARD["why"], CARD["unknown"], "**背景**"):
            self.assertNotIn(hidden, page)

    def test_held_keeps_strong_without_due_when_model_is_blocked(self):
        self.prepare()
        self.set_private_vault(False)
        private = self.open_private(allow=False)
        fixtures.post_file(private, "mine.md", id="mine", body="山田さん、確認をお願いします",
                           author="田中", posted_at=self.at(-30), thread_id="a", title="mine")
        self.sync()
        [row] = self.cards()
        self.assertEqual(row["title"], "mine")
        self.assertNotIn("ask", row)
        self.assertNotIn("floor", row)
        page = self.today()
        self.assertIn("この画面には非共有の判断は出ません", page)   # 固定文だけ。有無も件数も出さない
        for hidden in ("### mine", "決めること ", "today_card_", "おすすめで進める"):
            self.assertNotIn(hidden, page)
        self.set_private_vault(True)
        page = self.today()
        self.assertIn("### mine", page)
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
        self.set_private_vault(True)
        page = self.today()
        self.assertIn("提案を作る（承認は別に確認）", page)
        self.assertNotIn("おすすめで進める", page)
        self.click("提案を作る（承認は別に確認）")
        [path] = (self.ws / ".goalie/discovery/proposals").glob("pf*.json")
        self.assertEqual(ob.read(path)["status"], "pending")

    def test_public_card_is_redacted_before_event_sync_after_visibility_change(self):
        self.scene()
        self.judge({"plan": ({**CARD, "draft": ""}, 4)})
        self.assertIn(CARD["ask"], self.today())
        fixtures.configure(self.ws, [], [self.inbox])
        # カードの控えはまだ公開のまま。今日の描画は最新の出典区分を使う。
        self.set_private_vault(False)
        page = self.today(3)
        self.assertEqual(self.cards()[0]["visibility"], "public")
        self.assertIn("この画面には非共有の判断は出ません", page)
        self.assertNotIn("today_card_", page)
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
