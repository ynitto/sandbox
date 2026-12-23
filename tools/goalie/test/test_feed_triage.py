"""出来事の要約・振り分け（feed_triage）と、情報インテークの片付け（intake_cleanup）を確かめる。Copilot は受け箱の結果で模擬する。"""
import datetime as dt
import hashlib
import json
from pathlib import Path
import unittest
from unittest import mock

import test_feed_events as base
import feed_events as fe
import feed_triage as ft
import intake
import intake_cleanup as ic
import obsidian_frontend as ob
import runner

NOW = base.NOW


class Base(unittest.TestCase):
    setUp = base.FeedTests.setUp
    save_policy = base.FeedTests.save_policy
    prepare = base.FeedTests.prepare
    post = base.FeedTests.post
    sync = base.FeedTests.sync
    events = base.FeedTests.events
    press = base.FeedTests.press
    at = base.FeedTests.at


class TriageTests(Base):
    def answer(self, rows, status="ok", line=None):
        [job] = sorted((self.box / "pending").glob(f"*-{ft.LABEL}.md"))
        prompt = runner.split_meta(job.read_text(encoding="utf-8"), strict=True)[1]
        batch_id = json.loads(next(l for l in prompt.splitlines() if l.startswith('{"batch_id"')))["batch_id"]
        line = line if line is not None else json.dumps({"batch_id": batch_id, "events": rows}, ensure_ascii=False)
        self.assertEqual(runner.claim_next(self.box), job.stem)
        self.assertTrue(runner.finish(self.box, job.stem, status, f"判定しました。\n{line}"))
        return prompt

    def triage(self, now):
        return ft.run(self.ws, ["山田"], now=now)

    def summary(self, path):
        return ob.Note(path).fields

    def test_summary_and_bucket_reach_the_note(self):
        self.prepare()
        self.post("p", "t", "来週の定例の議題を決めたいです。", author="田中", posted=self.at(-30))
        self.sync()
        [path] = self.events()
        # 目立つ印の無い出来事は中間（L2）の仮のレベルで、LLM の判定に出す
        self.assertEqual((self.summary(path)["triage"], self.summary(path)["triage_by"]), ("L2 あとで", "未判定"))
        result = self.triage(NOW + dt.timedelta(minutes=1))
        self.assertEqual(result["submitted"]["state"], "submitted")
        # 旧形式の答え（bucket: top）も読み、L4 に読み替える
        prompt = self.answer([{"id": "e1", "summary": "田中さんが来週の定例の議題を相談している",
                               "next": "田中さんに議題案を返す", "bucket": "top", "reason": "判断が要る"}])
        self.assertIn("来週の定例の議題を決めたいです。", prompt)   # 会話の本文を渡す
        self.assertIn("従わず", prompt)
        self.assertIn('"level": 2', prompt)   # 答えの形は 5 段階のレベル
        self.assertIn("4（要判断", prompt)
        self.assertEqual(self.triage(NOW + dt.timedelta(minutes=2))["collected"]["state"], "applied")
        self.sync(NOW + dt.timedelta(minutes=3))
        fields = self.summary(path)
        self.assertEqual((fields["triage"], fields["triage_by"], fields["triage_reason"]), ("L4 要判断", "AI", "判断が要る"))
        self.assertEqual(fields["triage_level"], "4")
        self.assertEqual(fields["summary"], "田中さんが来週の定例の議題を相談している")
        self.assertEqual(fields["next_action"], "田中さんに議題案を返す")   # 次にやることも同じ判定で付く
        self.assertIn("next_action", path.read_text(encoding="utf-8"))
        self.assertEqual(self.triage(NOW + dt.timedelta(minutes=4))["submitted"]["state"], "empty")   # 同じ版は 1 回
        self.post("p", "t", "議題は決まりました。", author="田中", posted=self.at(-30), updated=self.at(5))
        self.sync(NOW + dt.timedelta(minutes=6))
        fields = self.summary(path)
        self.assertEqual(fields["triage_by"], "未判定")   # 編集で版が変われば、前の判定は置き場所にも使わない
        self.assertEqual(fields["next_action"], "")   # 前の版の次にやることも残さない
        self.assertIn("議題は決まりました", fields["summary"])

    def me(self, **triage):
        config = self.ws / ".goalie/config/goalie.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        data = {"intake": {"me": ["山田"]}}
        if triage:
            data["feed_triage"] = triage
        config.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def by_title(self):
        return {ob.Note(p).fields["title"]: p for p in self.events()}

    def test_clear_events_skip_the_model_and_fixed_level_wins(self):
        # 事前フィルターで明らかに高い（自分宛て）・低い（bot の成功・定例の通知）ものは LLM に出さない
        self.prepare()
        self.me()
        self.post("p", "t1", "山田さん、見積りの確認をお願いします", author="田中", posted=self.at(-30))
        self.post("q", "t2", "ビルドに成功しました", author="ボット", posted=self.at(-20))
        self.post("w", "t3", "週次の集計を置きました", author="ボット", posted=self.at(-10))
        self.sync()
        self.assertEqual(self.triage(NOW + dt.timedelta(minutes=1))["submitted"]["state"], "empty")
        notes = self.by_title()
        quote, build, weekly = (self.summary(notes[name]) for name in ("p", "q", "w"))
        self.assertEqual((quote["triage"], quote["triage_by"]), ("L4 要判断", "規則"))   # 本人へのメンションは強い信号
        self.assertEqual((build["triage"], build["triage_by"]), ("L2 あとで", "規則"))   # bot の成功通知
        self.assertIn("成功通知", build["triage_shadow_reason"])
        self.assertEqual(build["triage_shadow_level"], "0")
        self.assertEqual((weekly["triage"], weekly["triage_shadow_level"]), ("L2 あとで", "0"))
        path = notes["q"]
        self.press(path, triage_fixed="履歴のみ")   # 旧い固定値も読む（L1）
        self.sync(NOW + dt.timedelta(minutes=4))
        self.assertEqual((self.summary(path)["triage"], self.summary(path)["triage_by"]), ("L1 記録のみ", "本人"))
        self.post("q2", "t2", "山田さん、次は失敗したので見てください", author="ボット", posted=self.at(5))
        self.sync(NOW + dt.timedelta(minutes=6))
        fields = self.summary(path)
        self.assertEqual((fields["triage"], fields["triage_by"]), ("L4 要判断", "規則"))   # 固定の後の自分宛ては上に出す
        self.assertEqual(fields["triage_reason"], "固定の後に自分宛ての投稿")
        self.assertEqual(fields["seen"], "false")   # 新着に戻して知らせる
        self.press(path, seen=True)
        self.sync(NOW + dt.timedelta(minutes=7))
        self.assertEqual(self.summary(path)["triage"], "L1 記録のみ")   # 読んだら固定に戻り、今の印が次の基準になる

    def test_model_judges_only_the_middle_and_next_is_not_hidden(self):
        self.prepare()
        self.me()
        self.post("a", "t1", "ビルドに失敗しました", author="ボット", posted=self.at(-20))   # 失敗 +2・自動の送信者 -2
        self.post("b", "t2", "資料を共有します", author="佐藤", posted=self.at(-10))
        self.sync()
        self.triage(NOW + dt.timedelta(minutes=1))
        prompt = self.answer([{"id": "e1", "summary": "資料の共有", "next": "資料を読む", "level": 1, "reason": "参考"},
                              {"id": "e2", "summary": "ビルド失敗の通知", "level": 0, "reason": "自動の通知"}])
        self.assertIn("ビルドに失敗しました", prompt)
        self.triage(NOW + dt.timedelta(minutes=2))
        self.sync(NOW + dt.timedelta(minutes=3))
        notes = self.by_title()
        shared, failed = self.summary(notes["b"]), self.summary(notes["a"])
        self.assertEqual((failed["triage"], failed["triage_by"]), ("L2 あとで", "規則"))   # 失敗の加点はモデル判定後にも保護
        self.assertEqual(failed["triage_shadow_level"], "2")
        self.assertEqual(shared["triage"], "L2 あとで")   # 次にやることが付いたものは L0・L1 に隠さない
        self.assertEqual(shared["triage_reason"], "次にやることがあるので隠さない")

    def test_legacy_pending_is_collected_without_reusing_its_verdict(self):
        self.prepare()
        self.post("p", "t", "共有します", author="田中", posted=self.at(-30))
        self.sync()
        self.triage(NOW)
        ledger = ft.load_ledger(self.ws)
        ledger["pending"]["events"][0].pop("input_digest")
        ft.save_ledger(self.ws, ledger)
        self.answer([{"id": "e1", "level": 0, "summary": "古い結果", "reason": "参考", "next": ""}])
        result = self.triage(NOW + dt.timedelta(minutes=1))
        self.assertEqual(result["submitted"]["state"], "submitted")
        self.sync()
        fields = self.summary(self.events()[0])
        self.assertNotEqual(fields["summary"], "古い結果")
        self.assertEqual(fields["triage"], "L2 あとで")

    def test_shadow_upgrade_and_weight_change_requeue_same_pin(self):
        self.prepare()
        self.post("p", "t", "資料を共有します", author="田中", posted=self.at(-30))
        self.sync()
        [path] = self.events()
        [eid] = fe.load(self.ws)["events"]
        def decision():
            return fe.load(self.ws)["events"][eid]["triage_rule"]
        pin = decision()["version"]
        self.press(path, triage="L0 自動整理", triage_level="0")
        ob.save(self.ws / ft.LEDGER, {"judged": {eid: {"pin": pin, "bucket": "history", "summary": "旧要約"}}})
        self.sync()
        self.assertEqual(self.summary(path)["triage"], "L2 あとで")
        self.assertNotEqual(self.summary(path)["summary"], "旧要約")
        for i, flags in enumerate(({}, {"auto_demote": True, "learning": True, "enable_learning_apply": True,
                                       "apply_shadow": True, "watch_keywords": {"無関係": 1}})):
            self.me(**flags)
            self.sync()
            self.triage(NOW + dt.timedelta(minutes=3*i+1))
            [pending] = ft.load_ledger(self.ws)["pending"]["events"]
            self.assertEqual(pending["input_digest"], decision()["input_digest"])
            self.answer([{"id": "e1", "level": 1, "summary": "モデル要約", "reason": "参考", "next": ""}])
            self.triage(NOW + dt.timedelta(minutes=3*i+2))
            self.sync()
            self.assertEqual(ft.judged(self.ws)[eid]["input_digest"], pending["input_digest"])
            fields = self.summary(path)
            self.assertEqual((fields["triage"], fields["triage_shadow_level"]), ("L2 あとで", "1"))
            self.assertEqual(fields["summary"], "モデル要約")
        old = decision()
        self.me(watch_keywords={"無関係": 2})
        self.sync()
        self.assertEqual(decision()["version"], pin)
        for key in ("rule_digest", "input_digest", "decision_id"):
            self.assertNotEqual(decision()[key], old[key])
        self.assertNotEqual(self.summary(path)["summary"], "モデル要約")
        self.assertEqual(self.triage(NOW + dt.timedelta(minutes=8))["submitted"]["state"], "submitted")

    def test_model_cannot_lower_strong_signals(self):
        self.prepare()
        self.me(mute_keywords=["見積り"])
        self.post("p", "t1", "見積りの件、山田さんに返事が欲しいです", author="田中", posted=self.at(-30))
        self.sync()
        fields = self.summary(self.events()[0])
        self.assertEqual((fields["triage"], fields["triage_by"]), ("L4 要判断", "規則"))   # ミュート語でも下げない
        state = fe.load(self.ws)
        [event_id] = state["events"]
        version = state["events"][event_id]["triage_rule"]["version"]
        ledger = ft.load_ledger(self.ws)
        ledger["judged"][event_id] = {"summary": "見積り", "level": 0, "reason": "不要", "next": "", "pin": version,
                                      "input_digest": state["events"][event_id]["triage_rule"]["input_digest"],
                                      "at": NOW.isoformat()}
        ft.save_ledger(self.ws, ledger)
        self.sync(NOW + dt.timedelta(minutes=1))
        fields = self.summary(self.events()[0])
        self.assertEqual((fields["triage"], fields["triage_by"]), ("L4 要判断", "規則"))   # モデルの L0 でも下げない
        self.assertEqual(fields["summary"], "見積り")   # 要約は同じ版の判定を使う

    def with_due(self, path, due):
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace('status: "open"\n', f'status: "open"\ndue_at: "{due}"\n', 1), encoding="utf-8")

    def test_fixed_event_raises_only_new_signals(self):
        self.prepare()
        config = self.ws / ".goalie/config/goalie.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps({"intake": {"me": ["山田"]}}), encoding="utf-8")
        parent = self.post("p", "t", "リリースの準備です", author="田中", posted=self.at(-30))
        self.with_due(parent, "2027-01-28")
        self.sync()
        [path] = self.events()
        self.press(path, triage_fixed="その他")   # 旧い固定値（L2 として読む）
        self.sync(NOW + dt.timedelta(minutes=1))
        self.assertEqual((self.summary(path)["triage"], self.summary(path)["triage_by"]), ("L2 あとで", "本人"))
        text = parent.read_text(encoding="utf-8").replace('due_at: "2027-01-28"', 'due_at: "2027-01-30"')
        parent.write_text(text, encoding="utf-8")   # 延期は知らせない
        self.sync(NOW + dt.timedelta(minutes=2))
        self.assertEqual(self.summary(path)["triage"], "L2 あとで")
        self.post("r", "t", "山田さん、確認お願いします", author="佐藤", posted=self.at(3))   # 期限が既にあっても新しい自分宛ては拾う
        self.sync(NOW + dt.timedelta(minutes=4))
        fields = self.summary(path)
        self.assertEqual((fields["triage"], fields["triage_reason"]), ("L4 要判断", "固定の後に自分宛ての投稿"))
        self.press(path, seen=True)
        self.sync(NOW + dt.timedelta(minutes=5))
        self.assertEqual(self.summary(path)["triage"], "L2 あとで")
        text = parent.read_text(encoding="utf-8").replace('due_at: "2027-01-30"', 'due_at: "2027-01-28"')
        parent.write_text(text, encoding="utf-8")   # 延期の後に戻った（基準の 30 日より前）
        self.sync(NOW + dt.timedelta(minutes=6))
        fields = self.summary(path)
        self.assertEqual((fields["triage"], fields["triage_reason"]), ("L4 要判断", "期限の前倒し: 2027-01-30 → 2027-01-28"))

    def test_seen_applies_only_to_mentions_already_shown(self):
        event = {}
        fields = {"triage_fixed": "履歴のみ"}
        sig = {"mentions": [], "assignees": [], "due": ""}
        fe.fixed_alert(event, fields, sig)
        fe.fixed_alert(event, fields, dict(sig, mentions=["a"]))
        fields["seen"] = "true"
        both = dict(sig, mentions=["a", "b"])
        self.assertTrue(fe.fixed_alert(event, fields, both)[1])
        self.assertEqual(fe.fixed_alert(event, fields, both), ("", False))

    def test_due_comparison_ignores_precision(self):
        self.assertFalse(fe.due_earlier("2027-01-28T09:00:00+09:00", "2027-01-28"))   # 時刻が分かっただけ
        self.assertFalse(fe.due_earlier("2027-01-28", "2027-01-28T17:00:00+09:00"))   # 時刻が消えただけ
        self.assertTrue(fe.due_earlier("2027-01-28T09:00:00+09:00", "2027-01-28T17:00:00+09:00"))
        self.assertTrue(fe.due_earlier("2027-01-26", "2027-01-28"))
        self.assertFalse(fe.due_earlier("2027-01-30", "2027-01-28"))

    def test_fixed_event_keeps_precise_due_through_date_only_snapshot(self):
        self.prepare()
        parent = self.post("p", "t", "確認事項", author="田中", posted=self.at(-30))
        original = "2027-01-28T17:00:00+09:00"
        self.with_due(parent, original)
        self.sync()
        [path] = self.events()
        self.press(path, triage_fixed="L2 あとで")
        self.sync(NOW + dt.timedelta(minutes=1))

        def change_due(before, after):
            txt = parent.read_text(encoding="utf-8")
            parent.write_text(txt.replace(f'due_at: "{before}"', f'due_at: "{after}"'), encoding="utf-8")

        date_only = "2027-01-28"
        change_due(original, date_only)
        self.sync(NOW + dt.timedelta(minutes=2))
        self.assertEqual(self.summary(path)["triage"], "L2 あとで")

        earlier = "2027-01-28T09:00:00+09:00"
        change_due(date_only, earlier)
        self.sync(NOW + dt.timedelta(minutes=3))
        fields = self.summary(path)
        self.assertEqual(fields["triage"], "L4 要判断")
        self.assertEqual(fields["triage_reason"], "期限の前倒し: 2027-01-28T17:00 → 2027-01-28T09:00")
        self.press(path, seen=True)
        self.sync(NOW + dt.timedelta(minutes=4))
        self.assertEqual(self.summary(path)["triage"], "L2 あとで")

    def test_new_post_waits_an_hour_and_bad_answers_are_retried(self):
        self.prepare()
        self.post("p", "t", "親", author="田中", posted=self.at(-30))
        self.sync()
        self.triage(NOW + dt.timedelta(minutes=1))
        self.answer([], line="JSON ではない")
        self.assertEqual(self.triage(NOW + dt.timedelta(minutes=2))["collected"]["state"], "invalid")
        self.answer([{"id": "e1", "summary": "親の投稿", "bucket": "other", "reason": ""}])
        self.triage(NOW + dt.timedelta(minutes=3))
        self.post("r", "t", "返信", author="佐藤", posted=self.at(5))
        self.sync(NOW + dt.timedelta(minutes=6))
        [path] = self.events()
        self.assertIn("返信", self.summary(path)["summary"])   # 判定より新しい版は抜粋に戻す
        self.assertEqual(self.triage(NOW + dt.timedelta(minutes=10))["submitted"]["state"], "empty")
        self.assertEqual(self.triage(NOW + dt.timedelta(minutes=70))["submitted"]["state"], "submitted")

    def test_body_only_low_score_waits_for_model_even_after_failure(self):
        self.prepare()
        self.me(mute_keywords=["定期"])
        self.post("p", "t", "定期の処理に成功しました", author="田中", posted=self.at(-30))
        self.sync()
        [path] = self.events()
        self.assertEqual(self.summary(path)["triage"], "L2 あとで")
        self.assertEqual(self.triage(NOW + dt.timedelta(minutes=1))["submitted"]["state"], "submitted")
        self.answer([], line="invalid")
        self.assertEqual(self.triage(NOW + dt.timedelta(minutes=2))["collected"]["state"], "invalid")
        self.sync(NOW + dt.timedelta(minutes=3))
        fields = self.summary(path)
        self.assertEqual((fields["triage"], fields["triage_by"]), ("L2 あとで", "未判定"))

    def test_malformed_answer_is_retryable(self):
        for field, value in (("id", []), ("bucket", {}), ("next", "\ud800"), ("summary", "\udfff"),
                             ("level", 5), ("level", True), ("level", "上"), ("level", None)):
            row = {"id": "e1", "bucket": "history", "summary": "要約", field: value}
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                ft.parse_answer(json.dumps({"batch_id": "b", "events": [row]}), "b", {"e1"})

    def test_answer_levels_new_and_legacy(self):
        for row, level in (({"level": 3}, 3), ({"level": "L0"}, 0), ({"level": 0}, 0), ({"bucket": "top"}, 4),
                           ({"bucket": "other"}, 2), ({"bucket": "history"}, 1), ({"level": 1, "bucket": "top"}, 1)):
            answer = {"batch_id": "b", "events": [{"id": "e1", "summary": "要約", **row}]}
            with self.subTest(row=row):
                self.assertEqual(ft.parse_answer(json.dumps(answer), "b", {"e1"})["e1"]["level"], level)
        self.prepare()
        ob.save(self.ws / ft.LEDGER, {"judged": {"old": {"bucket": "history", "summary": "旧", "pin": "x"},
                                                 "new": {"level": 0, "summary": "新", "pin": "y"}}})
        self.assertEqual(set(ft.load_ledger(self.ws)["judged"]), {"old", "new"})   # 旧い台帳の行も読む
        ob.save(self.ws / ft.LEDGER, {"judged": {"bad": {"level": 7, "summary": "x"}}})
        with self.assertRaises(ValueError):
            ft.load_ledger(self.ws)

    def test_missing_parent_waits_for_complete_conversation(self):
        self.prepare()
        parent = self.post("p", "t", "親")
        self.post("r", "t", "返信")
        self.sync()
        parent.unlink()
        self.assertEqual(self.triage(NOW)["submitted"]["state"], "empty")

    def test_invalid_metadata_does_not_break_sync(self):
        self.prepare()
        self.post("p", "t", "本文", author=r"\ud800")
        self.sync()
        self.assertIn("本文", self.events()[0].read_text(encoding="utf-8"))

    def test_duplicate_event_members_are_rejected(self):
        self.prepare()
        self.post("p", "t", "親")
        self.sync()
        state = fe.load(self.ws)
        [event] = state["events"].values()
        event["identities"] *= 2
        ob.save(self.ws / fe.STATE, state)
        with self.assertRaises(ValueError):
            fe.load(self.ws)

    def test_invalid_ledger_values_are_rejected(self):
        self.prepare()
        for data in ({"daily": {"2026-12-19": []}}, {"attempts": {"x": -1}},
                     {"judged": {"x": ["bad"]}}, {"judged": {"x": {"bucket": []}}}):
            ob.save(self.ws / ft.LEDGER, data)
            with self.assertRaises(ValueError):
                ft.load_ledger(self.ws)

    def test_daily_cap(self):
        self.prepare()
        # 別々の話題にする（「話題 0/1/2」は数字を伏せると同じ定型になり、事前フィルターで L1 に決まる）
        for index, topic in enumerate(("見積りの相談", "日程の調整", "資料の置き場所")):
            self.post(f"p{index}", f"t{index}", topic, posted=self.at(-30 + index))
        self.sync()
        result = ft.run(self.ws, [], limit=10, per_day=2, now=NOW + dt.timedelta(minutes=1))
        self.assertEqual(result["submitted"]["events"], 2)


    def test_conversation_keeps_parent_and_latest(self):
        self.prepare()
        self.post("p", "t", "親の話題です " + "あ" * 3000, author="田中", posted=self.at(-60))
        for index in range(1, 6):
            self.post(f"r{index}", "t", f"返信{index} " + "い" * 2000, author="佐藤", posted=self.at(-60 + index))
        self.sync()
        state = fe.load(self.ws)
        [event] = state["events"].values()
        scanned = {item["identity"]: item for item in intake.scan(self.inbox)}
        text = ft.conversation(fe, [scanned[ident] for ident in event["identities"]])
        self.assertLessEqual(len(text), ft.MAX_BODY + 100)
        self.assertIn("親の話題です", text)   # 親投稿は必ず渡す
        self.assertIn("返信5 ", text)
        self.assertIn("件は省略", text)


class CleanupTests(Base):
    def item_file(self, external_id):
        return next(self.inbox.rglob(f"{external_id}-*.md"))

    def test_done_items_move_after_days_and_are_not_rewritten(self):
        self.prepare()
        old = NOW - dt.timedelta(days=40)
        path = intake.write_item(self.inbox, "teams/general", source="teams", external_id="m1", title="t",
                                 body="終わった話\n", fields={"thread_id": "t1"})
        keep = intake.write_item(self.inbox, "teams/general", source="teams", external_id="m2", title="t",
                                 body="まだ続く話\n", fields={"thread_id": "t2"})
        self.sync(old)
        for target in (path, keep):
            text = target.read_text(encoding="utf-8")
            target.write_text(text.replace(text.split("updated_at: ", 1)[1].split("\n", 1)[0],
                                           json.dumps(old.isoformat())), encoding="utf-8")
        path.write_text(path.read_text(encoding="utf-8").replace('status: "open"', 'status: "done"'), encoding="utf-8")
        self.sync(old + dt.timedelta(minutes=1))   # 出来事が完了になる
        state = fe.load(self.ws)
        for event in state["events"].values():
            if event["status"] == fe.DONE:
                event["ended_at"] = old.isoformat()
        ob.save(self.ws / fe.STATE, state)
        dry = ic.run(self.ws, 30, dry_run=True, now=NOW)
        self.assertEqual([row["relative"] for row in dry["rows"]], [path.relative_to(self.inbox).as_posix()])
        self.assertTrue(path.exists())   # 試しでは動かさない
        result = ic.run(self.ws, 30, now=NOW)
        self.assertEqual(result["moved"], 1)
        self.assertFalse(path.exists())
        self.assertTrue(keep.exists())   # 未完了の出来事は残す
        moved = self.ws / ic.OLD / NOW.strftime("%Y-%m") / path.relative_to(self.inbox)
        self.assertTrue(moved.exists())
        # 同じ版はアダプタが書き直さない。本文が変われば新しい写しとして書く
        intake.write_item(self.inbox, "teams/general", source="teams", external_id="m1", title="t",
                          body="終わった話\n", fields={"thread_id": "t1"})
        self.assertFalse(path.exists())
        intake.write_item(self.inbox, "teams/general", source="teams", external_id="m1", title="t",
                          body="終わった話\n", fields={"thread_id": "t1", "assignee": "nitto"})
        self.assertTrue(path.exists())   # 本文が同じでも担当が付けば取り込み直す
        path.unlink()
        intake.write_item(self.inbox, "teams/general", source="teams", external_id="m1", title="t",
                          body="終わった話（編集）\n", fields={"thread_id": "t1"})
        self.assertTrue(path.exists())
        path.unlink()
        self.assertEqual(ic.restore(self.ws), 1)   # 戻せる
        self.assertTrue(path.exists())
        self.assertEqual(intake.moved(self.inbox), {})

    def test_version_ignores_marks_status_and_observed_at(self):
        base = {"title": "t", "thread_id": "t1", "status": "open", "observed_at": "a"}
        marked = dict(base, status="done", observed_at="b", assignee="nitto", marked_keys="assignee")
        self.assertEqual(intake.version_hash(base, "本文\n"), intake.version_hash(marked, "本文\r\n"))
        self.assertNotEqual(intake.version_hash(base, "本文\n"), intake.version_hash(dict(base, due_at="2027-01-05"), "本文\n"))

    def move(self, path, now):
        meta, body = intake.parse_frontmatter(intake._read(path)[0])
        row = {"content_hash": hashlib.sha256(path.read_bytes()).hexdigest(), "identity": f"teams:{meta['external_id']}", "path": path,
               "relative": path.relative_to(self.inbox).as_posix(), "version": intake.version_hash(meta, body), "why": "試験"}
        with mock.patch.object(ic, "candidates", return_value=[row]):
            self.assertEqual(ic.run(self.ws, 30, now=now)["moved"], 1)

    def test_cleanup_skips_changed_candidate(self):
        self.prepare()
        path = self.post("p", "t", "元", updated=self.at(-60000))
        path.write_text(path.read_text(encoding="utf-8").replace('"open"', '"done"'), encoding="utf-8")
        rows = ic.candidates(self.ws, self.inbox, 30, NOW)
        self.assertEqual(len(rows), 1)
        self.post("p", "t", "再開")
        with mock.patch.object(ic, "candidates", return_value=rows):
            self.assertEqual(ic.run(self.ws, now=NOW)["moved"], 0)
        self.assertTrue(path.exists())

    def test_restore_only_latest_when_paths_differ(self):
        self.prepare()
        path = self.post("p", "t", "旧版")
        self.move(path, NOW)
        newer = self.inbox / "new.md"
        self.post("p", "t", "新版").rename(newer)
        self.move(newer, NOW + dt.timedelta(days=1))
        record = ic._load_moved(self.inbox)
        rows = sorted(record["items"].items(), key=lambda pair: pair[1]["at"], reverse=True)
        with mock.patch.object(ic, "_load_moved", return_value={"items": dict(rows)}):
            ic.restore(self.ws)
        self.assertTrue(newer.exists())
        self.assertFalse(path.exists())

    def test_invalid_pending_does_not_move_items(self):
        self.prepare()
        ob.save(self.ws / ft.LEDGER, {"pending": [1]})
        with self.assertRaises(ValueError):
            ic.run(self.ws, now=NOW)

    def test_archive_rejects_link_and_restore_rejects_escape(self):
        self.prepare()
        path = self.post("p", "t", "親")
        outside = self.ws / "outside"
        outside.mkdir()
        link = self.ws / ic.OLD
        link.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.move(path, NOW)
        self.assertTrue(path.exists())
        link.unlink()
        self.move(path, NOW)
        record = ic._load_moved(self.inbox)
        [row] = record["items"].values()
        row["relative"] = "../escape.md"
        ic._save_moved(self.inbox, record)
        with self.assertRaises(ValueError):
            ic.restore(self.ws)
        self.assertTrue((self.ws / row["moved_to"]).exists())

    def test_archived_replay_does_not_replace_live_edit(self):
        self.prepare()
        def write(body):
            return intake.write_item(self.inbox, "teams", source="teams", external_id="p", title="t", body=body)
        path = write("旧版")
        self.move(path, NOW)
        write("新版")
        write("旧版")
        self.assertIn("新版", path.read_text(encoding="utf-8"))

    def test_three_moves_in_same_second_keep_all_versions(self):
        self.prepare()
        for body in ("一", "二", "三"):
            self.move(self.post("p", "t", body), NOW)
        self.assertEqual(len(list((self.ws / ic.OLD).rglob("*.md"))), 3)
        latest = intake.latest_moved(intake.moved(self.inbox), "teams:p")
        self.assertIn("三", (self.ws / latest["moved_to"]).read_text(encoding="utf-8"))

    def test_two_versions_archived_restore_month_extracts_history(self):
        self.prepare()
        write = lambda body: intake.write_item(self.inbox, "teams/general", source="teams", external_id="m1",
                                               title="t", body=body, fields={"thread_id": "t1"})
        path = write("A 版\n")
        self.move(path, dt.datetime(2027, 1, 10, 9, 0).astimezone())
        write("B 版\n")
        self.move(path, dt.datetime(2027, 2, 10, 9, 0).astimezone())
        self.assertEqual(len(intake.moved(self.inbox)), 2)   # 版ごとに記録し、B が A を上書きしない
        write("A 版\n")
        self.assertFalse(path.exists())   # 古い A の再送も取り込み直さない
        self.assertEqual(ic.restore(self.ws, "2027-01"), 1)
        self.assertFalse(path.exists())   # 新しい B を退避しているので、A は inbox に戻さない
        [history] = (self.ws / ic.RESTORED / "2027-01").rglob("*.md")
        self.assertIn("A 版", history.read_text(encoding="utf-8"))   # 履歴として取り出せる
        self.assertEqual(len(intake.moved(self.inbox)), 2)   # 再取り込みを止める記録は残す
        write("A 版\n")
        self.assertFalse(path.exists())
        self.assertEqual(ic.restore(self.ws, "2027-02"), 1)
        self.assertIn("B 版", path.read_text(encoding="utf-8"))   # いちばん新しい版で今の写しが無ければ inbox に戻す

    def test_reply_after_cleanup_keeps_old_text_and_open_backlog_stays(self):
        self.prepare()
        old = NOW - dt.timedelta(days=40)
        first = self.post("p", "t", "退避される親投稿", author="田中", posted=(old - dt.timedelta(minutes=5)).isoformat(),
                          updated=old.isoformat())
        self.sync(old)
        first.write_text(first.read_text(encoding="utf-8").replace('status: "open"', 'status: "done"'), encoding="utf-8")
        self.sync(old + dt.timedelta(minutes=1))
        state = fe.load(self.ws)
        [event] = state["events"].values()
        event["ended_at"] = old.isoformat()
        ob.save(self.ws / fe.STATE, state)
        backlog = self.post("b", "other", "古い未完了の山", updated=old.isoformat())
        state = fe.load(self.ws)
        state["items"]["teams:b"] = {"hash": "x", "event": "", "open": True}   # 初回より古くて出来事にしなかった
        ob.save(self.ws / fe.STATE, state)
        import os
        os.utime(first, (old.timestamp(), old.timestamp()))
        os.utime(backlog, (old.timestamp(), old.timestamp()))
        self.assertEqual(ic.run(self.ws, 30, now=NOW)["moved"], 1)
        self.assertFalse(first.exists())
        self.assertTrue(backlog.exists())   # 未完了の写しは出来事になっていなくても残す
        self.post("r", "t", "片付けの後の返信", author="佐藤", posted=self.at(1))
        self.sync(NOW + dt.timedelta(minutes=2))
        [note] = [p for p in self.events() if "退避される親投稿" in p.read_text(encoding="utf-8")]
        text = note.read_text(encoding="utf-8")
        self.assertIn("片付けの後の返信", text)   # 開き直した出来事に続報が載り、退避した親投稿の全文も残る
        self.assertIn("退避される親投稿", text)
        self.assertIn("· 退避済み", text)   # 「元」の代わりに退避済みと書く
        self.assertNotIn(str(self.ws), text)   # 同期されるノートに PC のパスを出さない
        self.assertEqual(ob.Note(note).fields["status"], fe.OPEN)
        # 開き直した出来事を判定に出すときも、退避した親投稿を会話に含める（続報だけでは要約できない）
        self.assertEqual(ft.run(self.ws, ["山田"], now=NOW + dt.timedelta(minutes=3))["submitted"]["state"], "submitted")
        [job] = sorted((self.box / "pending").glob(f"*-{ft.LABEL}.md"))
        prompt = job.read_text(encoding="utf-8")
        self.assertIn("片付けの後の返信", prompt)
        self.assertIn("退避される親投稿", prompt)
        self.assertNotIn(str(self.ws), prompt)

    def test_feed_note_keeps_full_text_after_cleanup(self):
        self.prepare()
        self.post("p", "t", "残しておきたい全文", author="田中", posted=self.at(-30))
        self.post("r", "t", "返信", author="佐藤", posted=self.at(-20))
        self.sync()
        [note] = self.events()
        (self.inbox / "teams/general/p.md").rename(self.ws / "away.md")   # 写しが退避された状態
        self.sync(NOW + dt.timedelta(minutes=1))
        self.assertIn("残しておきたい全文", note.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
