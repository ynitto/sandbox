"""出来事の台帳と、選んだ出来事だけの提案の下書きを確かめる。Copilot は受け箱の結果で模擬する。

本番はノートと一覧を作らない（面なしは test_event_removal）。ここでは surfaces=True で、台帳から面を作り直せることも確かめる。"""
import datetime as dt
import json
import shutil
from pathlib import Path
import unittest
from unittest import mock

import test_obsidian_frontend as base_tests
import discovery
import event_list as fe
import goalie
import posts
import posts_fixtures as fixtures
import obsidian_frontend as ob
import runner

NOW = dt.datetime(2026, 12, 19, 10, 0, tzinfo=dt.timezone(dt.timedelta(hours=9)))


class EventListTests(unittest.TestCase):
    setUp = base_tests.VaultTests.setUp
    save_policy = base_tests.VaultTests.save_policy

    def prepare(self, *, policy=True, **events):
        base_tests.VaultTests.install(self)
        self.inbox = self.base.parent / "inbox"
        self.inbox.mkdir()
        fixtures.configure(self.ws, public=[self.inbox])
        self.tune(**{"backfill_hours": 24 * 365, **events})
        # 振り分けの設定が無いハブでも、台帳が既にあれば取り込みを続ける。
        ledger = self.ws / fe.STATE
        if not ledger.exists():
            ob.save(ledger, {"version": 1})
        if policy:
            self.policy["discovery"]["collectors"]["posts"] = {"enabled": True, "harvest": False}
            self.save_policy()

    def tune(self, **values):
        """件数と日数の調整値を、このテストの間だけ変える（利用者の設定ではなくコードの既定値）。"""
        patcher = mock.patch.dict(fe.DEFAULTS, values)
        patcher.start()
        self.addCleanup(patcher.stop)

    def item(self, external_id, body="本文です", **fields):
        fields.setdefault("status", "open")
        return fixtures.post_file(self.inbox, f"teams/general/{external_id}.md", id=external_id, body=body,
                                  title=fields.pop("title", f"件名 {external_id}"), **fields)

    def notice(self, name, thread, body, **kwargs):
        """同じ鍵で何度も来る通知（GitLab の課題など）。"""
        return self.post(name, thread, body, thread_rule="gitlab", **kwargs)

    def post(self, name, thread, body, updated="2026-12-19T09:00:00+09:00", author="書き手", posted="", **attrs):
        """1 ファイル 1 投稿の集約マークダウン（スレッドは thread_id でまとめる）。"""
        return fixtures.post_file(self.inbox, f"teams/general/{name}.md", id=name, body=body, author=author,
                                  posted_at=posted or updated, thread_id=thread, title=name, status="open", **attrs)

    def sync(self, now=None):
        with goalie.locked(self.ws):
            fe.sync_internal(self.ws, goalie, self.base, ob.read(self.ws / ob.CONFIG), 0, now=now or NOW, surfaces=True)
            ob.ideas(self.ws, goalie, self.base, 0)

    def events(self):
        return sorted((self.base / "events").rglob("*出来事*.md"))

    def note(self, index=-1):
        return ob.Note(self.events()[index])

    def press(self, path, **fields):
        note = ob.Note(path)
        note.update({key: value for key, value in fields.items()})

    def jobs(self):
        return sorted((self.box / "pending").glob(f"*-{fe.LABEL}.md"))

    def answer(self, job, line=None, status="ok", **prop):
        job_id = job.stem
        draft = runner.split_meta(job.read_text(encoding="utf-8"), strict=True)[1]
        draft_id = json.loads(next(l for l in draft.splitlines() if l.startswith('{"draft_id"')))["draft_id"]
        proposal = {"title": "見積りに返信する", "why": "金曜までの見積り依頼が届いている",
                    "steps": ["過去の見積りを探す", "返信案を作る"], "done_when": "返信案が承認待ちになる",
                    "size": "small", "risk": "readonly", "route": "one-shot", **prop}
        line = line if line is not None else json.dumps({"draft_id": draft_id, "proposal": proposal},
                                                        ensure_ascii=False)
        self.assertEqual(runner.claim_next(self.box), job_id)
        self.assertTrue(runner.finish(self.box, job_id, status, f"下書きしました。\n{line}"))
        return draft_id

    def at(self, minutes):
        return (NOW + dt.timedelta(minutes=minutes)).isoformat()

    def test_summary_shows_parent_and_latest_reply(self):
        self.prepare()
        self.post("p", "t", "見積りの締切を決めたいです。", author="田中", posted=self.at(-60))
        for index in range(1, 6):
            self.post(f"r{index}", "t", f"返信 {index} です", author="佐藤", posted=self.at(-60 + index))
        self.sync()
        [path] = self.events()   # 返信ごとにノートは作らない
        note = ob.Note(path)
        self.assertEqual(note.fields["summary"], "田中：見積りの締切を決めたいです。 ／ 返信 5 件・最新 佐藤：返信 5 です")
        posts = note.body.split("\n## 投稿\n", 1)[1].split("\n## 経過", 1)[0]
        heads = [line for line in posts.splitlines() if line.startswith("#### ")]
        self.assertEqual(len(heads), 6)   # まとめた全文を時刻順に（親投稿が先頭）
        self.assertTrue(heads[0].endswith("田中 · [[inbox/teams/general/p|元]]"))
        self.assertIn("見積りの締切を決めたいです。", posts)
        self.assertLess(posts.index("返信 1 です"), posts.index("返信 5 です"))

    def test_thread_file_with_many_posts_is_one_event(self):
        """1 ファイル複数投稿の集約マークダウン。非共有のファイルが共有の置き場にあれば読まない。"""
        self.prepare()
        posts = [dict(id="m1", posted_at=self.at(-60), author="田中", body="見積りの件です。"),
                 dict(id="m2", posted_at=self.at(-50), author="佐藤", body="金曜までに出します。")]
        fixtures.thread_file(self.inbox, "teams/営業/見積り.md", posts, scope="営業", thread_id="th-1", title="見積り")
        fixtures.thread_file(self.inbox, "teams/営業/秘密.md", [dict(id="x1", posted_at=self.at(-40), author="鈴木",
                                                                    body="漏れてはいけない本文")],
                             scope="営業", visibility="private", thread_id="th-2")
        self.sync()
        [path] = self.events()
        note = ob.Note(path)
        self.assertEqual(note.fields["summary"], "田中：見積りの件です。 ／ 返信 1 件・最新 佐藤：金曜までに出します。")
        self.assertNotIn("漏れてはいけない", "".join(p.read_text(encoding="utf-8") for p in self.events()))

    def test_full_text_is_safe_and_capped(self):
        self.prepare()
        self.post("p", "t", "## 見出しの行\npassword: hunter2\n```\n閉じていない", author="田中", posted=self.at(-60))
        for index in range(1, 4):
            self.post(f"r{index}", "t", f"返信{index} " + "あ" * 9000, author="佐藤", posted=self.at(-60 + index))
        self.sync()
        note = self.note()
        posts = note.body.split("\n## 投稿\n", 1)[1].split("\n## 経過", 1)[0]
        self.assertIn("\n## 経過\n", note.body)   # 本文の見出しやフェンスで節が壊れない
        self.assertNotIn("hunter2", note.path.read_text(encoding="utf-8"))
        self.assertIn("> [!note]- 長いので前の 2 件は元のメモへのリンクだけ", posts)   # 上限を超えたら古い方をリンクに
        self.assertIn("> - [[inbox/teams/general/p]]", posts)
        self.assertIn("返信3 ", posts)
        self.assertNotIn("返信1 ", posts)

    def test_one_huge_post_is_cut(self):
        self.prepare()
        self.post("p", "t", "```\n" + "い" * 25000, author="田中", posted=self.at(-60))
        self.sync()
        posts = self.note().body.split("\n## 投稿\n", 1)[1].split("\n## 経過", 1)[0]
        self.assertLess(len(posts), fe.MAX_FULL + 500)   # 1 件だけでも上限で切る
        self.assertIn("（長いので先頭だけ。続きは元のメモ）", posts)
        self.assertIn("\n## 経過\n", self.note().body)   # 切ってもフェンスが閉じる

    def test_followup_after_read_surfaces_once(self):
        self.prepare()
        self.post("p", "t", "親投稿", author="田中", posted=self.at(-30))
        self.sync()
        [path] = self.events()
        self.press(path, seen=True)
        self.sync(NOW + dt.timedelta(minutes=1))
        self.assertEqual(ob.Note(path).fields["seen"], "true")   # 何も無ければ読んだまま
        self.post("r1", "t", "続報です", author="佐藤", posted=self.at(2))
        self.sync(NOW + dt.timedelta(minutes=3))
        note = ob.Note(path)
        self.assertEqual(note.fields["seen"], "false")   # 読んだ後の最初の続報で新着に戻る
        surfaced = note.fields["surfaced_at"]
        self.assertTrue(surfaced)
        self.assertIn("返信 1 件（新着 1）", note.fields["summary"])
        self.post("r2", "t", "もう一つ", author="鈴木", posted=self.at(4))
        self.sync(NOW + dt.timedelta(minutes=5))
        note = ob.Note(path)
        self.assertEqual(note.fields["surfaced_at"], surfaced)   # 未読の間は位置を変えない
        self.assertIn("返信 2 件（新着 2）・最新 鈴木：もう一つ", note.fields["summary"])

    def test_edit_or_backfill_does_not_surface(self):
        self.prepare()
        self.post("p", "t", "親投稿", author="田中", posted=self.at(-30))
        reply = self.post("r1", "t", "返信", author="佐藤", posted=self.at(-20))
        self.sync()
        [path] = self.events()
        self.press(path, seen=True)
        self.sync(NOW + dt.timedelta(minutes=1))
        fixtures.revise(reply, reply.read_text(encoding="utf-8").replace("返信\n", "返信（編集）\n"))
        self.post("old", "t", "過去分の補完", author="鈴木", posted=self.at(-25))   # 読んだ投稿より古い
        self.sync(NOW + dt.timedelta(minutes=2))
        note = ob.Note(path)
        self.assertEqual(note.fields["seen"], "true")
        self.assertEqual(note.fields["surfaced_at"], "")
        self.assertIn("最新 佐藤：返信（編集）", note.fields["summary"])

    def test_reply_seen_late_still_counts_after_read(self):
        """取り込みが遅れても、読んだ投稿より新しければ続報に数える。"""
        self.prepare()
        self.post("p", "t", "親投稿", posted=self.at(-30))
        self.sync()
        [path] = self.events()
        self.press(path, seen=True)
        self.sync(NOW + dt.timedelta(minutes=10))
        self.post("r1", "t", "5 分前の返信", posted=self.at(5))
        self.sync(NOW + dt.timedelta(minutes=11))
        self.assertEqual(ob.Note(path).fields["seen"], "false")

    def test_removed_post_is_withdrawn_from_summary_and_embeds(self):
        self.prepare()
        path = self.post("p", "t", "取り下げる内容", author="田中", posted=self.at(-30))
        self.post("r1", "t", "返信", posted=self.at(-20))
        self.sync()
        path.write_text(path.read_text(encoding="utf-8").replace('status: "open"', 'deleted: "true"')
                        .replace("取り下げる内容", ""), encoding="utf-8")   # 削除は deleted: true でだけ伝わる
        self.sync(NOW + dt.timedelta(minutes=1))
        text = self.events()[0].read_text(encoding="utf-8")
        self.assertNotIn("取り下げる内容", text)
        self.assertIn("田中：（削除された投稿）", ob.Note(self.events()[0]).fields["summary"])
        self.assertNotIn("![[inbox/teams/general/p]]", text)

    def test_excerpt_is_plain_and_masks_secrets(self):
        body = ("# 見出し\n件名: RE: 見積りの件\n宛先: someone@example.com\n\n**太字**と[リンク](https://example.com/x)と"
                "[[ノート|別名]]\npassword: hunter2\n![画像](a.png)\n<b>html</b>\n" + "長い" * 100)
        text = fe.excerpt(body)
        self.assertTrue(text.startswith("見出し RE: 見積りの件 太字とリンクと別名"))
        for word in ("宛先", "someone@", "hunter2", "https://", "画像", "<b>", "**", "[["):
            self.assertNotIn(word, text)
        self.assertEqual(len(text), fe.EXCERPT)
        self.assertTrue(text.endswith("…"))

    def test_deleted_events_folder_is_recreated(self):
        self.prepare()
        self.post("p", "t1", "親", posted=self.at(-30))
        self.post("d", "t3", "完了済みにする", posted=self.at(-30))
        self.sync()
        self.assertEqual(len(self.events()), 2)
        done = self.inbox / "teams/general/d.md"
        fixtures.revise(done, done.read_text(encoding="utf-8").replace('status: "open"', 'status: "done"'))
        self.sync(NOW + dt.timedelta(minutes=1))
        shutil.rmtree(self.base / "events")
        self.post("q", "t2", "新しいスレッド", posted=self.at(2))
        self.sync(NOW + dt.timedelta(minutes=2))
        self.assertEqual([ob.Note(p).fields["summary"] for p in self.events()], ["書き手：新しいスレッド"])   # events/ が無くても書ける
        self.assertTrue((self.base / fe.STATS_NOTE).exists())
        self.sync(NOW + dt.timedelta(minutes=5))
        self.assertEqual(len(self.events()), 1)   # 消えてすぐは作り直さない（同期の入れ替えを待つ）
        self.sync(NOW + dt.timedelta(minutes=13))
        summaries = sorted(ob.Note(p).fields["summary"] for p in self.events())
        self.assertEqual(summaries, ["書き手：新しいスレッド", "書き手：親"])   # 未完了だけ作り直し、完了した出来事は戻さない
        self.sync(NOW + dt.timedelta(minutes=30))
        self.assertEqual(len(self.events()), 2)   # 作り直しは一度だけ

    def test_followup_after_prune_has_distinct_id(self):
        self.prepare()
        path = self.post("a", "thread", "最初")
        self.sync()
        fixtures.revise(path, path.read_text(encoding="utf-8").replace('status: "open"', 'status: "done"'))
        self.sync()
        later = NOW + dt.timedelta(days=31)
        self.sync(later)
        self.post("b", "thread", "続報")
        self.sync(later)
        self.assertEqual(len({ob.Note(p).fields["event_id"] for p in self.events()}), 2)

    def test_late_reply_reopens_the_same_note(self):
        self.prepare()
        path = self.post("a", "thread", "最初")
        self.sync()
        fixtures.revise(path, path.read_text(encoding="utf-8").replace('status: "open"', 'status: "done"'))
        self.sync()
        self.assertEqual(self.note().fields["status"], fe.DONE)
        later = NOW + dt.timedelta(days=2)
        self.post("b", "thread", "翌々日の返信", updated=later.isoformat())
        self.sync(later)
        self.assertEqual(len(self.events()), 1)   # 新しいノートは作らない
        note = self.note()
        self.assertEqual(note.fields["status"], fe.OPEN)
        self.assertIn("完了の後に続報が来たので開き直した", note.path.read_text(encoding="utf-8"))
        state = fe.load(self.ws)
        [event] = state["events"].values()
        self.assertEqual(len(event["followups"]), 1)
        self.assertEqual(len(event["identities"]), 2)
        recurrence = ob.read(self.ws / fe.RECURRENCE).get("entries", [])
        self.assertEqual(len(recurrence), 1)   # 開き直しは再発に数えない
        self.sync(later)
        self.assertEqual(len(self.events()), 1)

    def test_reply_after_dismiss_is_a_new_occurrence(self):
        self.prepare()
        self.post("a", "thread", "最初")
        self.sync()
        self.press(self.events()[0], dismiss=True)
        self.sync(NOW + dt.timedelta(minutes=5))
        self.post("b", "thread", "続報", updated=(NOW + dt.timedelta(hours=1)).isoformat())
        self.sync(NOW + dt.timedelta(hours=1))
        self.assertEqual(len(self.events()), 2)
        latest = [p for p in self.events() if "続報" in p.read_text(encoding="utf-8")][0]
        self.assertEqual(ob.Note(latest).fields["recurrence"], "")   # 会話の書き込みは再発と数えない
        self.assertEqual(ob.Note(latest).fields["direction"], "")

    def test_old_conversation_recurrence_is_dropped(self):
        self.prepare()
        self.post("a", "thread", "最初")
        self.sync()
        state = fe.load(self.ws)
        [event] = state["events"].values()
        event["recurrence"] = "30 日で 2 回"   # 前の版で会話にも付けていた
        ob.save(self.ws / fe.STATE, state)
        self.sync(NOW + dt.timedelta(minutes=1))
        fields = self.note().fields
        self.assertEqual((fields["recurrence"], fields["direction"]), ("", ""))   # 方向性あり（今日.md）から外れる

    def test_failed_note_creation_retries_once(self):
        self.prepare()
        self.post("a", "thread", "本文")
        folder = self.base / "events" / "2026-12"
        folder.touch()
        self.sync()
        folder.unlink()
        self.sync()
        self.sync()
        self.assertEqual(len(self.events()), 1)

    def test_link_skips_replaced_note(self):
        self.prepare()
        self.item("a")
        self.sync()
        [path] = self.events()
        self.press(path, propose=True)
        self.sync()
        self.answer(self.jobs()[0])
        other = self.base.parent / "other.md"
        path.rename(other)
        path.symlink_to(other)
        before = other.read_bytes()
        self.sync()
        self.assertTrue(path.is_symlink())
        self.assertEqual(other.read_bytes(), before)

    def test_nonfinite_report(self):
        with self.assertRaises(ValueError):
            fe.parse_answer(json.dumps(dict(draft_id="d", extra=float("nan"), proposal=dict(
                title="題", why="理由", steps=["確認"], done_when="完了", size="small",
                risk="readonly", route="goal"))), "d")

    def test_unused_hub_starts_nothing(self):
        """振り分けの設定も台帳も無いハブでは、廃止した events が残っていても何も始めない。"""
        self.prepare()
        (self.ws / fe.STATE).unlink()
        config = ob.read(self.ws / ob.CONFIG)
        ob.save(self.ws / ob.CONFIG, {**config, "events": {"events": True}})
        self.item("m1", needs_reply=True)
        ob.sync(self.ws, goalie, 0)
        self.assertEqual(self.events(), [])
        self.assertFalse((self.ws / fe.STATE).exists())

    def test_old_feed_key_does_not_enable_runtime(self):
        self.prepare()
        config = ob.read(self.ws / ob.CONFIG)
        config["feed"] = {"feed": True}
        (self.ws / fe.STATE).unlink()
        ob.save(self.ws / ob.CONFIG, config)
        self.item("m1", needs_reply=True)
        ob.sync(self.ws, goalie, 0)
        self.assertEqual(self.events(), [])

    def private_draft(self):
        self.prepare()
        self.item("m1", "確認願います", needs_reply=True)
        self.sync()
        [path] = self.events()
        self.press(path, propose=True)
        self.sync()
        [job] = self.jobs()
        return job

    def legacy_draft(self):
        job = self.private_draft()
        self.answer(job)
        state = fe.load(self.ws)
        event, = state["events"].values()
        del event["propose"]["intake_guard"]
        ob.save(self.ws / fe.STATE, state)
        return self.inbox / "teams/general/m1.md"

    def test_legacy_draft_private(self):
        self.legacy_draft()
        fixtures.configure(self.ws, private=[self.inbox])
        self.sync()
        self.assertFalse(list((self.folder / "proposals").glob("pf*.json")))

    def test_legacy_draft_changed(self):
        source = self.legacy_draft()
        fixtures.revise(source, source.read_text().replace("確認願います", "更新"))
        self.sync()
        event, = fe.load(self.ws)["events"].values()
        self.assertEqual(event["propose"]["status"], fe.OUTDATED)

    def test_legacy_draft(self):
        source = self.legacy_draft()
        hidden = source.rename(source.with_suffix(".offline"))
        self.sync()
        event, = fe.load(self.ws)["events"].values()
        self.assertEqual(event["propose"]["status"], fe.WORKING)
        hidden.rename(source)
        self.sync()
        path, = (self.folder / "proposals").glob("pf*.json")
        self.assertTrue(json.loads(path.read_text())["evidence"][0]["content_hash"])

    def test_missing_draft_waits_for_same_version(self):
        job = self.private_draft()
        self.answer(job)
        source = self.inbox / "teams/general/m1.md"
        hidden = source.rename(source.with_suffix(".offline"))
        self.sync()
        self.assertFalse(list((self.folder / "proposals").glob("pf*.json")))
        hidden.rename(source)
        self.sync()
        self.assertEqual(len(list((self.folder / "proposals").glob("pf*.json"))), 1)

    def test_changed_draft_withdrawn_before_claim(self):
        job = self.private_draft()
        source = self.inbox / "teams/general/m1.md"
        fixtures.revise(source, source.read_text(encoding="utf-8").replace("確認願います", "内容を更新"))
        self.assertIsNone(runner.claim_next(self.box))
        self.assertTrue((self.box / "tmp" / f"{job.stem}.withdrawn.md").exists())

    def test_private_before_claim(self):
        job = self.private_draft()
        fixtures.configure(self.ws, private=[self.inbox])
        self.assertIsNone(runner.claim_next(self.box))
        self.assertFalse(job.exists())

    def test_private_before_collect(self):
        job = self.private_draft()
        self.answer(job)
        fixtures.configure(self.ws, private=[self.inbox])
        self.sync()
        self.assertFalse(list((self.folder / "proposals").glob("pf*.json")))

    def prepare_today_reply(self):
        import today_pilot as tp
        self.prepare()
        path = self.ws / fixtures.CONFIG
        config = ob.read(path)
        config["today_pilot"] = dict(enabled=True, private_hub=True, sources=["teams"], prepare_candidates=True)
        ob.save(path, config)
        self.item("question", "見積りをください", needs_reply=True)
        pilot = tp.Pilot(self.ws, NOW)
        batch = pilot.prepare()["batch_id"]
        ref = tp.read_json(pilot.pending)["snapshot"][0]["source_id"]
        pilot.collect(json.dumps({"work_id": batch, "proposals": [
            dict(kind="reply", summary="見積りの依頼", source_ids=[ref])]}))
        self.sync()
        [note] = self.events()
        return pilot, note

    def test_dismissed_today_reply_does_not_block_manual_event_draft(self):
        pilot, note = self.prepare_today_reply()
        row, = pilot._catalog()["rows"].values()
        pilot.dismiss(row["candidate_id"], row["version"])
        self.press(note, propose=True)
        self.sync()
        self.sync()
        self.assertEqual(len(self.jobs()), 1)

    def test_today_reply_suppresses_event_draft_but_preserves_human_note(self):
        _, note = self.prepare_today_reply()
        self.press(note, propose=True)
        self.sync()
        self.assertFalse(self.jobs())
        self.assertIn("同じ返信は「今日」", ob.Note(note).body)
        self.press(note, propose=True, propose_note="関連する資料も探す")
        self.sync()
        self.assertEqual(len(self.jobs()), 1)

    def test_event_pick_draft_and_approve(self):
        self.prepare()
        source = self.item("m1", "田中です。金曜までに見積りをください。", needs_reply=True, author="田中")
        self.item("m2", "全体連絡です。", status="done")
        ob.sync(self.ws, goalie, 0)   # 毎分の巡回の入口は台帳だけを進め、面は作らない
        self.assertEqual(len(fe.load(self.ws)["events"]), 1)
        self.assertEqual(self.events(), [])
        self.sync()
        [path] = self.events()
        note = ob.Note(path)
        self.assertEqual((note.fields["category"], note.fields["direction"], note.fields["status"]),
                         ("出来事", "返信案", "未完了"))
        self.assertIn("|元]]", note.body)   # 元のメモへのリンク
        self.assertEqual(note.fields["summary"], "田中：田中です。金曜までに見積りをください。")   # 一覧には冒頭だけ
        self.assertIn("\n田中です。金曜までに見積りをください。\n", note.body)   # ノートには全文
        self.assertIn("label: 提案を作る", note.body)
        self.assertEqual(self.jobs(), [])   # 押すまでモデルは動かない

        self.press(path, propose=True, propose_note="丁寧に")
        self.sync()
        self.press(path, propose=True)   # 二度押しは同じ依頼に戻る
        self.sync()
        [job] = self.jobs()
        meta, prompt = runner.split_meta(job.read_text(encoding="utf-8"), strict=True)
        self.assertEqual((meta["stage"], meta["capability"]), ("proposal_draft", "propose"))
        self.assertNotIn("to", meta)   # ハブ自身が job next で受け取る
        self.assertIn("金曜までに見積り", prompt)
        self.assertIn("利用者の一言（方向性より優先する）: 丁寧に", prompt)
        note = ob.Note(path)
        self.assertEqual((note.fields["propose"], note.fields["propose_status"]), ("false", "作成中"))

        self.answer(job)
        self.sync()
        [queued] = (self.folder / "proposals").glob("pf*.json")
        row = ob.read(queued)
        self.assertEqual((row["origin"], row["status"], row["suggested_route"]), ("events", "pending", "one-shot"))
        self.assertIn("手順: 過去の見積りを探す → 返信案を作る", row["why"])
        goalie.read_sync_proposal(queued)   # 既存の提案キューの形式に合う
        [idea] = (self.base / "ideas").glob("*.md")
        self.assertEqual(ob.Note(path).fields["propose_status"], "できた")
        [event] = fe.load(self.ws)["events"].values()
        self.assertEqual(event["propose"]["proposal_id"], row["id"])   # 台帳から提案をたどれる

        # 採否は今の提案ノートで行い、承認後は既存の登録で仕事になる（出典は集約マークダウン）。
        idea.write_text(idea.read_text(encoding="utf-8").replace('decision: ""', "decision: 承認"), encoding="utf-8")
        self.sync()
        self.assertEqual(ob.read(queued)["status"], "approved")
        goalie.reconcile_workspace_discovery(self.ws, self.ts)
        ref = ob.read(queued)["execution_ref"]
        self.assertEqual(ref["kind"], "work")
        state = goalie.load_work_state(goalie.work_dir(self.ws, ref["work_id"]))
        self.assertEqual(state["discovery_origin"]["source_paths"], [discovery.path_key(source)])

    def test_outdated_source_invalid_answer_and_retry(self):
        self.prepare()
        source = self.item("m1", "最初の本文", needs_reply=True)
        self.sync()
        [path] = self.events()
        self.press(path, propose=True)
        self.sync()
        [job] = self.jobs()
        self.answer(job)
        fixtures.revise(source, source.read_text(encoding="utf-8").replace("最初の本文", "直した本文"))
        self.sync()
        self.assertEqual(ob.Note(path).fields["propose_status"], "元が更新された")
        self.assertEqual(list((self.folder / "proposals").glob("pf*.json")), [])

        self.press(path, propose=True)
        self.sync()
        [job] = self.jobs()
        self.assertIn("直した本文", job.read_text(encoding="utf-8"))
        self.answer(job, risk="delete-everything")
        self.sync()
        note = ob.Note(path)
        self.assertEqual(note.fields["propose_status"], "失敗")
        self.assertIn("risk の値が不正です", note.body)

        self.press(path, propose=True)   # 同じカードの「提案を作る」で出し直す
        self.sync()
        [job] = self.jobs()
        self.answer(job, line="JSON はありません")
        self.sync()
        self.assertIn("最後の行が JSON ではありません", ob.Note(path).body)
        state = fe.load(self.ws)
        self.assertEqual(next(iter(state["events"].values()))["propose"]["attempt"], 2)

    def test_injected_secret_in_answer_is_refused(self):
        self.prepare()
        self.item("m1", needs_reply=True)
        self.sync()
        [path] = self.events()
        self.press(path, propose=True)
        self.sync()
        [job] = self.jobs()
        self.answer(job, why="token は ghp_abcdefghijklmnop です")
        self.sync()
        self.assertEqual(ob.Note(path).fields["propose_status"], "失敗")

    def test_dismiss_notice_followups_and_recurrence(self):
        self.prepare()
        self.notice("p1", "t1", "障害の報告です")
        self.sync()
        [first] = self.events()
        self.notice("p2", "t1", "続報です")   # 同じスレッドの続報は同じノートにまとめる
        self.sync()
        self.assertEqual(len(self.events()), 1)
        self.assertIn("（2 件）", ob.Note(first).fields["title"])
        self.assertIn("続報があった", ob.Note(first).body)

        self.press(first, dismiss=True)
        self.sync()
        self.assertEqual(ob.Note(first).fields["status"], "見送り")
        self.notice("p1", "t1", "障害の報告です")   # 再取り込みでは何も出さない
        self.sync()
        self.assertEqual(len(self.events()), 1)

        self.notice("p3", "t1", "また同じ障害です")   # 別の発生
        self.sync(NOW + dt.timedelta(days=3))
        self.assertEqual(len(self.events()), 2)
        second = [p for p in self.events() if p != first][0]
        note = ob.Note(second)
        self.assertEqual(note.fields["recurrence"], "30 日で 2 回・前回は見送り")
        self.assertEqual(note.fields["direction"], "再発防止を検討")
        self.assertEqual(ob.Note(first).fields["status"], "見送り")   # 古いノートは復活させない
        recurrence = ob.read(self.ws / fe.RECURRENCE)["entries"]
        self.assertEqual(len(recurrence), 2)
        self.assertNotIn("障害", json.dumps(recurrence, ensure_ascii=False))   # 原文は残さない

        # 30 日を過ぎた事実は消え、再発とみなさない。
        self.press(second, dismiss=True)
        self.sync(NOW + dt.timedelta(days=3))
        self.notice("p4", "t1", "さらに後の報告")
        self.sync(NOW + dt.timedelta(days=40))
        third = [p for p in self.events() if p not in (first, second)][0]
        self.assertEqual(ob.Note(third).fields["recurrence"], "")

    def test_mark_added_after_first_sync_recovers_an_old_promise_once(self):
        self.prepare(backfill_hours=24)
        self.post("old", "thread", "調べます", posted="2026-10-01T10:00:00+09:00")
        self.sync()
        self.assertFalse(self.events())
        [item] = posts.scan(self.ws)
        # 期限の無い昔の約束は過去分のまま。いまも生きている期限が付いたときだけ一度拾う。
        for minute, due, count in ((1, "", 0), (2, "2026-12-21", 1), (3, "2026-12-21", 1)):
            mark = dict(body_hash=item["body_hash"], follow_up="promised", assignee="self", due_at=due)
            ob.save(self.ws / posts.MARKS_LEDGER, dict(version=posts.MARKS_VERSION, marks={item["identity"]: mark}))
            self.sync(NOW + dt.timedelta(minutes=minute))
            self.assertEqual(len(self.events()), count)

    def test_history_added_later_never_floods_even_after_files_are_rewritten(self):
        self.prepare(backfill_hours=7 * 24)
        self.post("new", "t", "新着", posted=self.at(-1))
        self.sync()
        for n in range(40):
            self.post(f"old{n}", f"o{n}", f"過去 {n}", posted=(NOW - dt.timedelta(days=60 + n)).isoformat(),
                      assignee="self", due_at=(NOW - dt.timedelta(days=50 + n)).date().isoformat())
        for minute in (1, 2):
            self.sync(NOW + dt.timedelta(minutes=minute))
            for path in self.inbox.rglob("*.md"):
                path.touch()
        self.assertEqual([ob.Note(p).fields["title"] for p in self.events()], ["new"])

    def test_posts_that_arrived_while_the_machine_was_off_are_new(self):
        self.prepare(backfill_hours=24)
        self.post("before", "b", "休みの前の投稿", posted=self.at(-1))
        self.sync()
        self.post("away", "t", "休みの間の投稿", posted=(NOW + dt.timedelta(days=1)).isoformat())
        self.sync(NOW + dt.timedelta(days=10))
        self.assertEqual([ob.Note(p).fields["title"] for p in self.events()], ["before", "away"])

    def test_commitments_survive_three_weeks_without_user_activity(self):
        self.prepare(backfill_hours=7 * 24)
        self.post("old", "thread", "来週返します", posted="2026-12-01T10:00:00+09:00",
                  assignee="self", due_at="2026-12-20")
        self.sync()
        [note] = self.events()
        self.sync(NOW + dt.timedelta(days=21))
        self.assertEqual(ob.Note(note).fields["direction"], fe.DIRECTIONS["due"])
        for follow_up, label in [("promised", "約束を確認"), ("waiting", "相手の回答待ち")]:
            event = dict(status=fe.OPEN, identities=["id"], direction="", direction_at="",
                         direction_expired=True, propose={})
            members = [dict(status="open", needs_reply=True, follow_up=follow_up)]
            for day in (0, 21):
                fe.refresh(event, members, {"id": {"open": True}}, NOW + dt.timedelta(days=day), 7)
                self.assertEqual(event["direction"], label)

    def test_direction_rules_expiry_and_completion(self):
        self.prepare(direction_days=7)
        soon = self.item("due", due_at="2026-12-21")
        plain = self.item("mine", assignee="self")
        self.sync()
        notes = {ob.Note(p).fields["title"]: p for p in self.events()}
        self.assertEqual(ob.Note(notes["件名 due"]).fields["direction"], "予定に入れる")
        self.assertEqual(ob.Note(notes["件名 mine"]).fields["direction"], "")   # 自分の担当というだけでは付けない
        self.sync(NOW + dt.timedelta(days=8))
        note = ob.Note(notes["件名 due"])
        self.assertEqual(note.fields["direction"], "")
        self.assertIn("方向性を外した", note.body)
        self.assertTrue(notes["件名 due"].exists())   # ノートは消さない
        fixtures.revise(plain, plain.read_text(encoding="utf-8").replace('"status": "open"', '"status": "done"')
                         .replace('status: "open"', 'status: "done"'))
        self.sync(NOW + dt.timedelta(days=8))
        self.assertEqual(ob.Note(notes["件名 mine"]).fields["status"], "完了")

    def test_switch_from_unscoped_ledger_does_not_resurface_backlog(self):
        self.prepare()
        ob.save(self.ws / fe.STATE, {"started_at": NOW.isoformat(), "items": {"teams:p": {"event": ""}}})
        self.sync()
        self.post("p", "t", "既読")
        self.sync()
        self.assertFalse(self.events())
        self.post("next", "t", "続報")
        self.sync()
        self.assertEqual(self.note().fields["title"], "next")

    def test_partial_after_migration(self):
        self.prepare()
        ob.save(self.ws / fe.STATE, {"started_at": NOW.isoformat(), "scoped": True,
                                     "legacy_items": ["teams:p"], "items": {"teams:p": {"event": ""}}})
        self.post("p", "t", "new")
        (self.inbox / "bad.md").write_text("invalid")
        self.sync()
        self.assertEqual(len(self.events()), 1)

    def test_partial_first_scan(self):
        self.prepare(backfill_hours=24)
        self.post("old", "old", "old", updated="2026-12-01T09:00:00+09:00")
        self.post("new", "new", "new", posted=self.at(-1))
        (self.inbox / "bad.md").write_text("invalid")
        self.sync()
        self.assertEqual([ob.Note(p).fields["title"] for p in self.events()], ["new"])
        self.assertIn("started_at", fe.load(self.ws))

    def test_partial_switch_processes_new_only(self):
        self.prepare(backfill_hours=24)
        ob.save(self.ws / fe.STATE, {"started_at": NOW.isoformat(), "items": {"teams:p": {"event": ""}}})
        self.post("p", "t", "既読")
        self.post("new", "t2", "返信依頼", posted=self.at(-1), needs_reply=True)
        bad = self.inbox / "bad.md"
        bad.write_text("invalid", encoding="utf-8")
        for _ in range(2):
            self.sync()
            self.assertEqual([ob.Note(p).fields["title"] for p in self.events()], ["new"])
            self.assertIn("teams:p", fe.load(self.ws)["items"])
        bad.unlink()
        self.sync()
        self.assertEqual(len(self.events()), 1)
        self.assertIn("teams:general:p", fe.load(self.ws)["items"])

    def test_switch_surfaces_unmatched_new_thread(self):
        """切替時に抑えるのは旧 ID で照合できた投稿だけ。直前の新しいスレッドは新着として出す。"""
        self.prepare(backfill_hours=24)
        ob.save(self.ws / fe.STATE, {"started_at": NOW.isoformat(), "items": {"teams:p": {"event": ""}}})
        self.post("p", "t", "既読")
        self.post("new", "t2", "至急返信をお願いします", posted=self.at(-1), needs_reply=True)
        self.post("old", "t3", "旧経路でも見ていない古い投稿", posted=(NOW - dt.timedelta(days=3)).isoformat())
        self.sync()
        self.assertEqual([ob.Note(p).fields["title"] for p in self.events()], ["new"])
        state = fe.load(self.ws)
        self.assertTrue(state.get("scoped"))
        self.assertEqual(state["items"]["teams:general:p"]["event"], "")

    def test_hash_upgrade_rebases_once_per_item_during_partial_scans(self):
        self.prepare()
        self.post("p", "t", "既読")
        [item] = posts.scan(self.ws)
        ident = item["identity"]
        state = fe.load(self.ws)
        state.update(started_at=NOW.isoformat(), scoped=True, items={ident: {"hash": "旧式", "event": ""}})
        self.assertEqual(fe.assign(state, {ident: item}, [], NOW, 24, complete_scan=False), [])
        self.assertEqual(state["items"][ident]["hash"], item["content_hash"])
        self.post("p", "t", "変更")
        [edited] = posts.scan(self.ws)
        self.assertEqual(len(fe.assign(state, {ident: edited}, [], NOW, 24, complete_scan=False)), 1)

    def test_switch_does_not_suppress_ambiguous_ids(self):
        self.prepare()
        ob.save(self.ws / fe.STATE, {"started_at": NOW.isoformat(), "items": {"teams:p": {"event": ""}}})
        self.post("p", "t", "投稿")
        fixtures.post_file(self.inbox, "other.md", id="p", scope="other", thread_id="t")
        self.sync()
        self.assertEqual(len(self.events()), 2)
        self.assertIn("teams:p", fe.load(self.ws)["legacy_items"])

    def test_scope_isolates_threads_and_private_proposal_requires_opt_in(self):
        self.prepare()
        private = self.inbox.parent / "dm"
        config = fixtures.configure(self.ws, [self.inbox], [private])
        self.post("p", "t", "親")
        fixtures.post_file(private, "reply.md", id="r", thread_id="t", body="非共有")
        fixtures.post_file(self.inbox, "other.md", id="p", thread_id="t", scope="other", title="別件")
        self.sync()
        self.assertEqual(len(self.events()), 2)
        [note] = [ob.Note(p) for p in self.events() if ob.Note(p).fields["visibility"] == "private"]
        self.press(note.path, propose=True)
        self.sync()
        self.assertFalse(self.jobs())
        data = ob.read(config)
        data["posts"]["allow_private_copilot"] = True
        ob.save(config, data)
        self.press(note.path, propose=True)
        self.sync()
        [job] = self.jobs()
        self.answer(job)
        self.sync()
        [idea] = (self.base / "ideas").glob("*.md")
        self.assertEqual(ob.Note(idea).fields["visibility"], "private")

    def test_legacy_event_reconnects_after_partial_scan(self):
        self.prepare(backfill_hours=24)
        self.post("p", "t", "親")
        self.sync()
        state = fe.load(self.ws)
        state.pop("scoped")
        [event] = state["events"].values()
        old = "teams:p"
        state["items"][old] = state["items"].pop(event["identities"][0])
        event["identities"] = event["read"] = event["visible"] = [old]
        state["keys"] = {"legacy": next(iter(state["events"]))}
        event["key"] = "legacy"
        ob.save(self.ws / fe.STATE, state)
        private = self.inbox.parent / "later"
        fixtures.configure(self.ws, [self.inbox], [private])
        self.sync()
        self.assertFalse(fe.load(self.ws).get("scoped"))
        # 旧台帳で照合できない投稿は、取り込みの範囲（backfill_hours）より古ければ再通知しない。
        fixtures.post_file(private, "old.md", id="backlog", posted_at=(NOW - dt.timedelta(days=3)).isoformat())
        self.sync()
        self.post("r", "t", "続報")
        self.sync()
        [event] = fe.load(self.ws)["events"].values()
        self.assertEqual(event["read"], ["teams:general:p"])
        self.assertEqual(event["identities"], ["teams:general:p", "teams:general:r"])
        self.assertEqual(len(self.events()), 1)

    def test_stale_input_preserves_note(self):
        self.prepare()
        self.item("a", "直前本文", observed_at="2026-12-21T00:00:00Z")
        self.sync()
        visible = next(iter(fe.load(self.ws)["events"].values()))["visible"]
        self.item("a", "巻き戻し", observed_at="2026-12-20T00:00:00Z")
        self.sync()
        self.assertEqual(next(iter(fe.load(self.ws)["events"].values()))["visible"], visible)
        self.assertEqual(self.note().fields["title"], "件名 a")
        self.assertIn("直前本文", self.events()[0].read_text(encoding="utf-8"))

    def test_invalid_missing_and_late_post_do_not_change_status(self):
        self.prepare()
        path = self.item("a", observed_at="2026-12-21T00:00:00Z")
        self.sync()
        path.write_text("bad", encoding="utf-8")
        self.sync()
        self.assertEqual(self.note().fields["status"], fe.OPEN)
        path.unlink()
        self.sync()
        self.assertEqual(self.note().fields["status"], fe.OPEN)
        self.item("a", deleted=True, observed_at="2026-12-22T00:00:00Z")
        self.sync()
        self.item("a", observed_at="2026-12-21T00:00:00Z")
        self.sync()
        self.assertEqual(self.note().fields["status"], fe.DONE)

    def test_history_is_ignored_in_known_and_new_scopes_alike(self):
        pilot, _ = self.prepare_today_reply()
        state = fe.load(self.ws)
        state.pop("initial_scopes")  # 更新前の既存の出来事一覧
        ob.save(self.ws / fe.STATE, state)

        def add(ref, scope, **extra):
            fixtures.post_file(self.inbox, ref + ".md", id=ref, title=ref, scope=scope,
                               posted_at="2025-01-01T12:00:00+09:00", **extra)

        add("late", "general")
        add("old", "new:scope")
        add("mine", "new:scope", assignee="self")
        self.sync()
        self.assertEqual({ob.Note(path).fields["title"] for path in self.events()},
                         {"件名 question", "mine"})
        batch = pilot.prepare()["batch_id"]
        self.assertEqual({r["title"] for r in ob.read(pilot.pending)["snapshot"]}, {"mine"})
        pilot.collect(json.dumps({"work_id": batch, "proposals": []}))
        add("later", "new:scope")
        self.sync()
        self.assertEqual(len(self.events()), 2)
        self.assertEqual(pilot.prepare()["state"], "no_new_items")

    def test_first_run_does_not_flood_old_items(self):
        self.prepare(backfill_hours=24)
        old = self.post("old", "t-old", "昔の投稿", updated="2026-12-01T09:00:00+09:00")
        self.post("new", "t-new", "今朝の投稿", updated="2026-12-19T09:00:00+09:00")
        self.sync()
        self.assertEqual([ob.Note(p).fields["title"] for p in self.events()], ["new"])
        fixtures.revise(old, old.read_text(encoding="utf-8").replace("昔の投稿", "昔の投稿に変化"))
        self.sync()
        self.assertEqual(len(self.events()), 2)

    def test_daily_limit_moves_to_next_day(self):
        self.prepare(max_drafts_per_day=1)
        self.item("a", needs_reply=True)
        self.item("b", needs_reply=True)
        self.sync()
        for path in self.events():
            self.press(path, propose=True)
        self.sync()
        self.assertEqual(len(self.jobs()), 1)
        statuses = sorted(ob.Note(p).fields["propose_status"] for p in self.events())
        self.assertEqual(statuses, ["上限", "作成中"])
        self.sync(NOW + dt.timedelta(days=1))
        self.assertEqual(len(self.jobs()), 2)

    def test_policy_without_posts_collector_explains(self):
        self.prepare(policy=False)
        self.item("a", needs_reply=True)
        self.sync()
        [path] = self.events()
        self.press(path, propose=True)
        self.sync()
        note = ob.Note(path)
        self.assertEqual(note.fields["propose_status"], "失敗")
        self.assertIn("posts", note.body)
        self.assertEqual(self.jobs(), [])

    def test_harvest_switch_keeps_sources_verifiable(self):
        self.prepare()
        self.item("a", needs_reply=True)
        config = discovery.parse_policy(self.policy, self.ws)
        self.assertFalse(config["collectors"]["posts"]["harvest"])
        coverage, candidates, _ = discovery.harvest_sources(config, NOW)
        self.assertNotIn("posts", coverage)
        self.assertFalse(any(c["kind"].startswith("post_") for c in candidates))
        self.policy["discovery"]["collectors"]["posts"]["harvest"] = True
        coverage, candidates, _ = discovery.harvest_sources(discovery.parse_policy(self.policy, self.ws), NOW)
        self.assertIn("post_unanswered", {c["kind"] for c in candidates})
        self.policy["discovery"]["collectors"]["posts"]["harvest"] = "no"
        with self.assertRaises(discovery.DiscoveryConfigError):
            discovery.parse_policy(self.policy, self.ws)

    def test_event_proposals_do_not_use_discovery_quota(self):
        config = {"proposals_per_day": 1}
        rows = [{"received_at": goalie.iso(self.ts), "origin": "events"}]
        self.assertEqual(goalie.proposal_remaining(config, rows, self.ts), 1)
        rows.append({"received_at": goalie.iso(self.ts)})
        self.assertEqual(goalie.proposal_remaining(config, rows, self.ts), 0)

    def test_stats_for_stage_two_and_three(self):
        self.prepare()
        self.item("reply", "秘密の本文", needs_reply=True, title="社外秘の件名")
        self.item("plain", "ふつうの本文")
        self.item("copy", "ふつうの本文")   # 同じ内容が別の出来事になった（重複）
        self.post("t1", "th", "スレッドの本文")
        self.sync()
        notes = {ob.Note(p).fields["title"]: p for p in self.events()}
        self.press(notes["社外秘の件名"], propose=True)
        self.press(notes["t1"], dismiss=True)
        self.sync()
        [job] = self.jobs()
        self.answer(job)
        self.sync()
        [idea] = (self.base / "ideas").glob("*.md")
        idea.write_text(idea.read_text(encoding="utf-8").replace('decision: ""', "decision: 承認"), encoding="utf-8")
        self.sync()

        data = fe.stats(self.ws, NOW)
        self.assertEqual(data["events"], 4)
        self.assertEqual(data["selection"]["with_direction"], {"events": 1, "picked": 1, "dismissed": 0, "ignored": 0})
        self.assertEqual(data["selection"]["without_direction"], {"events": 3, "picked": 0, "dismissed": 1, "ignored": 2})
        self.assertEqual(data["duplicates"], 1)
        self.assertEqual(data["proposals"], {"approved": 1, "rejected": 0, "pending": 0})
        self.assertIsNotNone(data["latency_median_sec"])
        text = fe.describe_stats(data)
        self.assertIn("見送り 33%（1/3）", text)
        self.assertIn("方向性あり: 1 件。提案を作る 100%（1/1）", text)
        self.assertIn("承認率 100%（1/1）", text)

        # today.md に埋め込む 1 行の要約。本文や題は出さない。
        note = ob.Note(self.base / fe.STATS_NOTE)
        self.assertEqual(note.fields["note_type"], "goalie-event-stats")
        self.assertIn("選択率 方向性あり 100%（1/1） / なし 0%（0/3）", note.fields["summary"])
        for secret in ("秘密", "社外秘", "スレッドの本文", "返信案"):
            self.assertNotIn(secret, (self.base / fe.STATS_NOTE).read_text(encoding="utf-8"))
            self.assertNotIn(secret, json.dumps(data, ensure_ascii=False))

        # 期間の外の出来事は数えない。
        self.assertEqual(fe.stats(self.ws, NOW + dt.timedelta(days=8))["events"], 0)

    def test_stats_volume(self):
        self.prepare()
        events = {}

        def add(key, age=0, status=fe.OPEN, **fields):
            events[key] = dict(identities=[key], created=(NOW - dt.timedelta(days=age)).isoformat(),
                               status=status, **fields)

        low = dict(level=1, by="規則", clear=True, rule_level=1, stratum="a")
        add("shadow", group="g", triage_rule=dict(low, stratum="b"))
        add("low", triage_rule=low)
        add("missing", age=14, group="g")
        add("old", age=15, group="g")
        add("done", status=fe.DONE)
        add("other", triage_rule=dict(level=2, by="規則"))
        add("high", triage_rule=dict(level=3, by="規則"))
        add("urgent", triage_rule=dict(level=4, by="規則"))
        add("broken", triage_rule=None)
        add("bad-level", triage_rule=dict(level="x", by="規則"))
        ob.save(self.ws / fe.STATE, {"events": events, "rules": {"a": {"status": "enabled"}}})

        data = fe.stats(self.ws, NOW, days=1)
        self.assertEqual(data["volume"], {
            "open_14d": 8, "l4": 1, "l3": 1, "l2": 5, "low": 1,
            "l2_group3": 2, "l2_shadow_low": 1, "l2_unjudged": 3, "l2_other": 1,
        })
        self.assertIn("未完了L2 5件（定型2・影1）", fe.summary_line(data))
        self.assertIn("未判定 3・その他 1", fe.describe_stats(data))

    def test_stats_command(self):
        self.prepare()
        import contextlib, io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(fe.main(["--dir", str(self.ws), "--json"]), 0)
        self.assertEqual(json.loads(out.getvalue())["events"], 0)
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as stopped:
                fe.main(["--dir", str(self.ws), "--days", "0"])
        self.assertEqual(stopped.exception.code, 2)

    def test_bad_events_setting_does_not_stop_requests(self):
        self.prepare()
        config = ob.read(self.ws / ob.CONFIG)
        ob.save(self.ws / ob.CONFIG, {**config, "events": {"max_drafts_per_day": "many"}})
        path = self.base / "threads/相談.md"
        ob.create(path, dict(note_type="goalie-thread", thread_id="th-x", submit_seq=1), "### 人\n質問です")
        ob.sync(self.ws, goalie, 0)
        self.assertEqual(ob.Note(path).fields["handled_seq"], "1")


if __name__ == "__main__":
    unittest.main()
