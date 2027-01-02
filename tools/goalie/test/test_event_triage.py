"""出来事の要約・振り分け（event_triage）を確かめる。Copilot は受け箱の結果で模擬する。"""
import datetime as dt
import json
from pathlib import Path
import unittest
from unittest import mock

import test_event_list as base
import event_list as fe
import event_switch
import event_triage as ft
import posts
import posts_fixtures as fixtures
import obsidian_frontend as ob
import runner

NOW = base.NOW


def enable_triage(hub, **block):
    """goalie.json に event_triage を書く（これだけで振り分けが実効になる）。"""
    path = Path(hub) / fixtures.CONFIG
    data = json.loads(path.read_text(encoding="utf-8"))
    data["event_triage"] = dict(block)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


class Base(unittest.TestCase):
    setUp = base.EventListTests.setUp
    save_policy = base.EventListTests.save_policy

    def prepare(self, **options):
        base.EventListTests.prepare(self, **{"notes": "all", **options})
        enable_triage(self.ws)

    post = base.EventListTests.post
    sync = base.EventListTests.sync
    events = base.EventListTests.events
    press = base.EventListTests.press
    at = base.EventListTests.at
    tune = base.EventListTests.tune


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

    def test_pending_missing_only_skips_affected_event(self):
        self.prepare()
        source = self.post("p", "t", "議題を共有します", posted=self.at(-30))
        self.post("q", "u", "別の議題を共有します", posted=self.at(-25))
        self.sync()
        self.triage(NOW)
        pending = ft.load_ledger(self.ws)["pending"]
        events = pending["events"]
        self.assertEqual(len(events), 2)
        prompt = self.answer([dict(id=e["id"], summary="議題", level=2, reason="共有", next="") for e in events])
        for e in events:
            self.assertNotIn(e["identities"][0], prompt)
            self.assertNotIn(next(iter(e["hashes"].values())), prompt)
        hidden = source.rename(source.with_suffix(".offline"))
        self.assertEqual(self.triage(NOW)["collected"]["events"], 1)
        self.assertFalse(ft.load_ledger(self.ws)["attempts"])
        hidden.rename(source)
        self.assertEqual(self.triage(NOW)["submitted"]["events"], 1)

    def test_missing_without_alternatives_waits_until_one_day(self):
        self.prepare()
        source = self.post("p", "t", "議題を共有します", posted=self.at(-30))
        self.sync()
        job = self.triage(NOW)["submitted"]["job_id"]
        source.rename(source.with_suffix(".offline"))
        self.assertIsNone(runner.claim_next(self.box))
        deadline = NOW + dt.timedelta(seconds=ft.PENDING_STALE)
        self.assertEqual(self.triage(deadline)["collected"]["state"], "waiting")
        self.assertEqual(self.triage(deadline + dt.timedelta(seconds=1))["collected"]["state"], "unsent")
        self.assertTrue(runner.posts_unsent(self.box, job))

    def test_missing_pending_reselects_only_complete_events(self):
        self.enterContext(mock.patch.object(ft, "_now", return_value=NOW))
        self.prepare()
        source = self.post("p", "t", "議題を共有します", posted=self.at(-30))
        self.post("q", "u", "別の議題を共有します", posted=self.at(-25))
        self.sync()
        job = self.triage(NOW)["submitted"]["job_id"]
        source.rename(source.with_suffix(".offline"))
        self.assertIsNone(runner.claim_next(self.box))
        marker = self.box / "held/missing" / f"{job}.md"
        self.assertTrue(marker.is_file())
        self.assertIn("選び直す", dict(runner.pending_reasons(self.box))[job])
        later = NOW + dt.timedelta(minutes=15)
        capped = ft.run(self.ws, ["山田"], per_day=2, now=later)
        self.assertEqual(capped["collected"]["state"], "waiting")
        with mock.patch("job_sweep.os.rename", side_effect=PermissionError):
            self.assertEqual(self.triage(later)["collected"]["state"], "waiting")
        self.assertEqual(ft.load_ledger(self.ws)["pending"]["job_id"], job)
        self.assertTrue(marker.is_file())
        result = self.triage(later)
        self.assertEqual(result["collected"]["state"], "unsent")
        self.assertFalse(marker.exists())
        self.assertTrue(runner.posts_unsent(self.box, job))
        self.assertFalse(ft.load_ledger(self.ws)["attempts"])
        self.assertEqual(result["submitted"]["events"], 1)
        self.assertEqual(runner.claim_next(self.box), result["submitted"]["job_id"])

    def test_same_version_body_conflict_holds_triage_even_with_file_present(self):
        self.prepare()
        source = self.post("p", "t", "議題を共有します", posted=self.at(-30))
        self.sync()
        job = self.triage(NOW)["submitted"]["job_id"]
        original = source.read_bytes()
        source.write_bytes(original.replace("議題".encode(), "別の議題".encode()))
        rows, warnings = posts.load(self.ws)
        self.assertFalse(rows)
        self.assertEqual([w["different_fields"] for w in warnings if w["kind"] == "conflict"], [["body"]])
        self.assertTrue(runner.posts_held(self.box, job))
        self.assertIsNone(runner.claim_next(self.box))
        source.write_bytes(original)
        self.assertEqual(runner.claim_next(self.box), job)

    def test_waiting_for_capacity_is_not_a_failed_attempt(self):
        self.prepare()
        self.post("p", "t", "議題を共有します", posted=self.at(-30))
        self.sync()
        job = self.triage(NOW)["submitted"]["job_id"]
        later = NOW + dt.timedelta(hours=25)
        for fault in (mock.patch("job_sweep.os.rename", side_effect=PermissionError), runner.claim_lock(self.box)):
            with fault:
                self.assertEqual(self.triage(later)["collected"]["state"], "waiting")
            self.assertEqual(ft.load_ledger(self.ws)["pending"]["job_id"], job)
            self.assertEqual([p.stem for p in (self.box / "pending").glob("*.md")], [job])
        for n in range(1, 4):
            result = self.triage(NOW + dt.timedelta(hours=25 * n))
            self.assertEqual(result["collected"]["state"], "unsent")
            self.assertTrue(runner.posts_unsent(self.box, job))
            self.assertFalse(ft.load_ledger(self.ws)["attempts"])
            job = result["submitted"]["job_id"]
        self.assertEqual(runner.claim_next(self.box), job)

    def test_approved_job_keeps_its_id_after_a_day(self):
        import action_approvals as approvals
        self.prepare()
        self.post("p", "t", "議題を共有します", posted=self.at(-30))
        self.sync()
        job = self.triage(NOW)["submitted"]["job_id"]
        self.assertEqual(runner.claim_next(self.box), job)
        self.assertTrue(runner.prepare_engine(self.box, job))
        runner.job_text(self.box, job, "goalie job <CMD>", 0, 0, "python")
        approvals._request(box=self.box, kind="tool", title="tool", target="tool", detail="test", values=["test"],
                           cwd=self.ws, sid="sid", job_id=job, hub=True, folder=self.ws)
        approval = approvals.waiting(self.box)[0]["id"]
        self.assertTrue(approvals.choose(self.box, approval, "once"))
        approvals.settle(self.box)
        self.assertEqual(self.triage(NOW + dt.timedelta(hours=25))["collected"]["state"], "waiting")
        self.assertEqual(runner.job_meta(self.box, "pending", job)["approval_id"], approval)
        self.assertEqual(runner.claim_next(self.box), job)

    def test_missing_after_claim_still_waits(self):
        self.prepare()
        source = self.post("p", "t", "議題を共有します", posted=self.at(-30))
        self.sync()
        job = self.triage(NOW)["submitted"]["job_id"]
        self.assertEqual(runner.claim_next(self.box), job)
        source.rename(source.with_suffix(".offline"))
        self.assertEqual(self.triage(NOW + dt.timedelta(days=2))["collected"]["state"], "waiting")
        self.assertTrue((self.box / "running" / f"{job}.md").exists())

    def test_legacy_pending(self):
        self.prepare()
        self.post("p", "t", "共有", posted=self.at(-30))
        self.sync()
        self.triage(NOW)
        ledger = ft.load_ledger(self.ws)
        for key in ('identities', 'hashes'):
            del ledger["pending"]["events"][0][key]
        ft.save_ledger(self.ws, ledger)
        loaded = ft.load_ledger(self.ws)
        self.assertIsNone(loaded["pending"])
        self.assertEqual(loaded["attempts"], ledger["attempts"])

    def test_stopped_while_sending_checks_the_box_before_sending_again(self):
        self.prepare()
        self.post("p", "t", "議題を共有します", posted=self.at(-30))
        self.sync()
        with mock.patch.object(runner, "submit", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.triage(NOW)
        pending = ft.load_ledger(self.ws)["pending"]
        self.assertTrue(pending["sending"])
        result = self.triage(NOW)
        self.assertEqual(result["collected"]["state"], "unsent")
        self.assertEqual(result["submitted"]["state"], "submitted")
        self.assertEqual(len(list((self.box / "pending").glob("*-event-triage.md"))), 1)
        self.assertNotIn("sending", ft.load_ledger(self.ws)["pending"])
        ledger = ft.load_ledger(self.ws)
        ledger["pending"]["sending"] = True
        ft.save_ledger(self.ws, ledger)
        result = self.triage(NOW)
        self.assertEqual(result["collected"]["state"], "waiting")
        self.assertEqual(len(list((self.box / "pending").glob("*-event-triage.md"))), 1)
        self.assertNotIn("sending", ft.load_ledger(self.ws)["pending"])

    def test_unknown_execution_is_not_resent(self):
        self.prepare()
        self.post("p", "t", "議題を共有します", posted=self.at(-30))
        self.sync()
        job = self.triage(NOW)["submitted"]["job_id"]
        self.assertEqual(runner.claim_next(self.box), job)
        self.assertIsNone(runner.claim_next(self.box, stale_sec=0))
        self.assertTrue((self.box / "held" / "unknown" / f"{job}.md").exists())
        result = self.triage(NOW)
        self.assertEqual(result["collected"]["state"], "waiting")
        self.assertEqual(ft.load_ledger(self.ws)["pending"]["job_id"], job)
        self.assertEqual([p.stem for p in (self.box / "pending").glob("*.md")], [])
        self.assertTrue((self.box / "running" / f"{job}.md").exists())

    def test_changed_body_is_not_judged_and_is_triaged_again(self):
        from posts_fixtures import revise
        self.prepare()
        source = self.post("p", "t", "議題を共有します", posted=self.at(-30))
        self.sync()
        self.triage(NOW)
        pending = ft.load_ledger(self.ws)["pending"]
        self.answer([dict(id="e1", summary="旧要約", level=2, reason="共有", next="")])
        revise(source, source.read_text(encoding="utf-8").replace("議題を共有します", "議題を更新します"))
        self.sync()
        result = self.triage(NOW)
        self.assertEqual(result["collected"]["events"], 0)
        self.assertFalse(ft.judged(self.ws))
        self.assertEqual(result["submitted"]["state"], "submitted")

    def test_private_before_claim(self):
        self.prepare()
        self.post("p", "t", "議題を共有します", posted=self.at(-30))
        self.sync()
        self.triage(NOW)
        job = ft.load_ledger(self.ws)["pending"]["job_id"]
        fixtures.configure(self.ws, private=[self.inbox])
        self.assertIsNone(runner.claim_next(self.box))
        self.assertTrue((self.box / "tmp" / f"{job}.withdrawn.md").exists())

    def test_private_before_collect(self):
        self.prepare()
        self.post("p", "t", "議題を共有します", posted=self.at(-30))
        self.sync()
        self.triage(NOW)
        self.answer([dict(id="e1", summary="議題", level=2, reason="共有", next="")])
        fixtures.configure(self.ws, private=[self.inbox])
        self.triage(NOW)
        self.assertFalse(ft.judged(self.ws))

    def test_private_summary_needs_consent_and_stays_private(self):
        self.prepare()
        config = fixtures.configure(self.ws, private=[self.inbox])
        self.post("p", "t", "議題を共有します", posted=self.at(-30))
        self.sync()
        self.triage(NOW)
        self.assertIsNone(ft.load_ledger(self.ws)["pending"])
        data = ob.read(config)
        data["posts"]["allow_private_copilot"] = True
        ob.save(config, data)
        self.triage(NOW)
        [event] = ft.load_ledger(self.ws)["pending"]["events"]
        self.answer([dict(id=event["id"], summary="議題", level=2, reason="共有", next="")])
        self.triage(NOW)
        self.assertEqual(ft.judged(self.ws)[event["event"]]["visibility"], "private")

    def test_summary_and_level_reach_the_note(self):
        self.prepare()
        self.post("p", "t", "来週の定例の議題を決めたいです。", author="田中", posted=self.at(-30))
        self.sync()
        [path] = self.events()
        # 目立つ印の無い出来事は中間（L2）の仮のレベルで、LLM の判定に出す
        self.assertEqual((self.summary(path)["triage"], self.summary(path)["triage_by"]), ("L2 あとで", "未判定"))
        result = self.triage(NOW + dt.timedelta(minutes=1))
        self.assertEqual(result["submitted"]["state"], "submitted")
        prompt = self.answer([{"id": "e1", "summary": "田中さんが来週の定例の議題を相談している",
                               "next": "田中さんに議題案を返す", "level": 4, "reason": "判断が要る"}])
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
        config = fixtures.configure(self.ws, public=[self.inbox], me=["山田"])
        data = json.loads(config.read_text(encoding="utf-8"))
        if triage:
            data["event_triage"] = triage
        config.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def by_title(self):
        return {ob.Note(p).fields["title"]: p for p in self.events()}

    def test_low_events_skip_the_model_and_fixed_level_wins(self):
        # 事前フィルターで明らかに低い（bot の成功・定例の通知）ものは LLM に出さない。自分宛ては整理のために出す
        self.prepare()
        self.me()
        self.post("p", "t1", "山田さん、見積りの確認をお願いします", author="田中", posted=self.at(-30))
        self.post("q", "t2", "ビルドに成功しました", author="ボット", posted=self.at(-20))
        self.post("w", "t3", "週次の集計を置きました", author="ボット", posted=self.at(-10))
        self.sync()
        self.assertEqual(self.triage(NOW + dt.timedelta(minutes=1))["submitted"]["events"], 1)
        notes = self.by_title()
        quote, build, weekly = (self.summary(notes[name]) for name in ("p", "q", "w"))
        self.assertEqual((quote["triage"], quote["triage_by"]), ("L4 要判断", "規則"))   # 本人へのメンションは強い信号
        self.assertEqual((build["triage"], build["triage_by"]), ("L2 あとで", "規則"))   # bot の成功通知
        self.assertIn("成功通知", build["triage_shadow_reason"])
        self.assertEqual(build["triage_shadow_level"], "0")
        self.assertEqual((weekly["triage"], weekly["triage_shadow_level"]), ("L2 あとで", "0"))
        path = notes["q"]
        self.press(path, triage_fixed="L1 記録のみ")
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

    def test_pending_requires_input_digest(self):
        self.prepare()
        self.post("p", "t", "共有します", author="田中", posted=self.at(-30))
        self.sync()
        self.triage(NOW)
        ledger = ft.load_ledger(self.ws)
        ledger["pending"]["events"][0].pop("visibility")
        ft.save_ledger(self.ws, ledger)
        self.assertEqual(ft.load_ledger(self.ws)["pending"]["events"][0]["visibility"], "private")
        ledger["pending"]["events"][0].pop("input_digest")
        ft.save_ledger(self.ws, ledger)
        with self.assertRaises(ValueError):
            ft.load_ledger(self.ws)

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
        ob.save(self.ws / ft.LEDGER, {"judged": {eid: {"pin": pin, "level": 1, "input_digest": "stale", "summary": "旧要約"}}})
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
        fixtures.configure(self.ws, public=[self.inbox], me=["山田"])
        parent = self.post("p", "t", "リリースの準備です", author="田中", posted=self.at(-30))
        self.with_due(parent, "2027-01-28")
        self.sync()
        [path] = self.events()
        self.press(path, triage_fixed="L2 あとで")
        self.sync(NOW + dt.timedelta(minutes=1))
        self.assertEqual((self.summary(path)["triage"], self.summary(path)["triage_by"]), ("L2 あとで", "本人"))
        text = parent.read_text(encoding="utf-8").replace('due_at: "2027-01-28"', 'due_at: "2027-01-30"')
        fixtures.revise(parent, text)   # 延期は知らせない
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
        fixtures.revise(parent, text)   # 延期の後に戻った（基準の 30 日より前）
        self.sync(NOW + dt.timedelta(minutes=6))
        fields = self.summary(path)
        self.assertEqual((fields["triage"], fields["triage_reason"]), ("L4 要判断", "期限の前倒し: 2027-01-30 → 2027-01-28"))

    def test_seen_applies_only_to_mentions_already_shown(self):
        event = {}
        fields = {"triage_fixed": "L1 記録のみ"}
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
            fixtures.revise(parent, txt.replace(f'due_at: "{before}"', f'due_at: "{after}"'))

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
        self.answer([{"id": "e1", "summary": "親の投稿", "level": 2, "reason": ""}])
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
        for field, value in (("id", []), ("level", {}), ("next", "\ud800"), ("summary", "\udfff"),
                             ("level", 5), ("level", True), ("level", "上"), ("level", None)):
            row = {"id": "e1", "level": 1, "summary": "要約", field: value}
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                ft.parse_answer(json.dumps({"batch_id": "b", "events": [row]}), "b", {"e1"})

    def test_answer_levels(self):
        for row, level in (({"level": 3}, 3), ({"level": "L0"}, 0), ({"level": 0}, 0)):
            answer = {"batch_id": "b", "events": [{"id": "e1", "summary": "要約", **row}]}
            with self.subTest(row=row):
                self.assertEqual(ft.parse_answer(json.dumps(answer), "b", {"e1"})["e1"]["level"], level)
        self.prepare()
        ob.save(self.ws / ft.LEDGER, {"judged": {"bad": {"bucket": "top", "summary": "x"}}})
        with self.assertRaises(ValueError):
            ft.load_ledger(self.ws)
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
        scanned = {item["identity"]: item for item in posts.scan(self.ws)}
        text = ft.conversation(fe, [scanned[ident] for ident in event["identities"]])
        self.assertLessEqual(len(text), ft.MAX_BODY + 100)
        self.assertIn("親の話題です", text)   # 親投稿は必ず渡す
        self.assertIn("返信5 ", text)
        self.assertIn("件は省略", text)


class SwitchTests(Base):
    """振り分けの OFF が段の選択だけでなく、run と依頼の取り出しにも同じように効く。"""

    def retired(self, value):
        """廃止した obsidian.json の events を残す。"""
        ob.save(self.ws / ob.CONFIG, {**ob.read(self.ws / ob.CONFIG), "events": value})

    def placed(self):
        self.prepare()
        self.post("p", "t", "議題を共有します", posted=self.at(-30))
        self.sync()
        result = ft.run(self.ws, ["山田"], now=NOW)
        self.assertEqual(result["submitted"]["state"], "submitted")
        return result["submitted"]["job_id"]

    def test_pending_job_is_kept_but_not_claimed_while_off(self):
        job = self.placed()
        before = ft.load_ledger(self.ws)["pending"]
        other = runner.submit(self.box, "ふつうの依頼", "plain")
        for retired in ({"events": False}, {"events": True}):
            with self.subTest(retired=retired):
                self.retired(retired)   # 廃止した設定がどちらでも、止めるのは event_triage だけ
                enable_triage(self.ws, enabled=False)
                # 未送信の依頼は消さずに残し、取り出さない。ほかの依頼は止めない（busy を塞がない）。
                claimed = runner.claim_next(self.box)
                self.assertNotEqual(claimed, job)
                self.assertTrue((self.box / "pending" / f"{job}.md").is_file())
                self.assertEqual(ft.run(self.ws, ["山田"], now=NOW),
                                 {"collected": {"state": "disabled"}, "submitted": {"state": "disabled"}})
                self.assertEqual(ft.load_ledger(self.ws)["pending"], before)
                if claimed == other:
                    runner.finish(self.box, other, "ok", "済み")
                enable_triage(self.ws)
        self.assertEqual(runner.claim_next(self.box), job)

    def test_direct_run_does_not_place_jobs_while_off(self):
        self.prepare()
        self.post("p", "t", "議題を共有します", posted=self.at(-30))
        self.sync()
        enable_triage(self.ws, enabled=False)
        self.assertEqual(ft.run(self.ws, ["山田"], now=NOW)["submitted"]["state"], "disabled")
        self.assertFalse(list((self.box / "pending").glob(f"*-{ft.LABEL}.md")))
        self.assertIsNone(ft.load_ledger(self.ws)["pending"])
        self.assertEqual(ft.main(["--dir", str(self.ws), "run"]), 0)

    def test_only_event_triage_switches(self):
        """廃止した events は値も型も効かず、event_triage の有無と明示停止だけで決まる。"""
        self.prepare()
        for retired in ({"intake": False, "events": True}, {"events": False}, {"intake": 1}, [], "x", None):
            self.retired(retired)
            for block, enabled in (({}, True), ({"enabled": True}, True), ({"enabled": False}, False)):
                with self.subTest(retired=retired, block=block):
                    enable_triage(self.ws, **block)
                    self.assertIs(event_switch.effective(self.ws)["triage"], enabled)
                    self.assertIs(runner._event_triage_active(self.box), enabled)
                    self.assertTrue(event_switch.internal_on(self.ws))  # prepare で台帳を作成済み
                    notice = event_switch.retired_notice(self.ws)
                    resumed = enabled and retired in ({"events": False}, {"intake": False, "events": True})
                    self.assertEqual("振り分け依頼が再開" in notice, resumed)
                    self.assertEqual("event_triage.enabled を false" in notice, resumed)

    def test_explicit_stop_only_imports_existing_notes(self):
        """明示停止中も台帳があれば既存の操作だけ取り込む。"""
        self.prepare()
        self.post("p", "t", "議題を共有します", posted=self.at(-30))
        self.sync()
        before = fe.load(self.ws)
        enable_triage(self.ws, enabled=False)
        self.retired({"events": True})
        self.assertEqual(event_switch.effective(self.ws), {"events": False, "triage": False, "digest": False})
        self.assertEqual(ft.run(self.ws, ["山田"], now=NOW)["submitted"]["state"], "disabled")
        self.post("q", "u", "次の議題です", posted=self.at(-10))
        self.sync()
        self.assertEqual(fe.load(self.ws)["items"], before["items"])
        self.assertTrue(event_switch.internal_on(self.ws))


class SourceGoneTests(Base):
    def test_version_ignores_newlines_but_not_attributes(self):
        base = {"title": "t", "thread_id": "t1"}
        self.assertEqual(posts.version_hash(base, "本文\n"), posts.version_hash(base, "本文\r\n"))
        self.assertNotEqual(posts.version_hash(base, "本文\n"), posts.version_hash(dict(base, due_at="2027-01-05"), "本文\n"))

    def test_event_note_keeps_full_text_after_source_is_gone(self):
        self.prepare()
        self.post("p", "t", "残しておきたい全文", author="田中", posted=self.at(-30))
        self.post("r", "t", "返信", author="佐藤", posted=self.at(-20))
        self.sync()
        [note] = self.events()
        (self.inbox / "teams/general/p.md").rename(self.ws / "away.md")   # 外の仕組みが集約マークダウンを片付けた
        self.sync(NOW + dt.timedelta(minutes=1))
        self.assertIn("残しておきたい全文", note.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
