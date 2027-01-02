"""出来事の面を停止した後の、参照先・許可・判断経路・切り戻し。"""
import ast
import datetime as dt
import itertools
import json
from pathlib import Path
import unittest
from unittest import mock

import discovery
import event_audit
import event_cards
import event_list
import event_levels
import event_switch
import event_triage
import goalie
import layout
import obsidian_frontend as ob
import posts as post_store
import posts_doctor
import posts_fixtures as fixtures
import runner
import stages
import test_event_cards as cards
import today_view


class RemovalTests(unittest.TestCase):
    def test_consumers(self):
        modules = {}
        ledgers = set()
        names = {"events.json", "event-cards.json", "event-recurrence.json", "event-triage.json", "card-choices"}
        for path in Path(event_list.__file__).parent.glob("*.py"):
            nodes = list(ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))))
            aliases = {a.asname or a.name for n in nodes if isinstance(n, (ast.Import, ast.ImportFrom))
                       for a in n.names if a.name == "event_list"}
            direct = {a.name for n in nodes if isinstance(n, ast.ImportFrom) and n.module == "event_list"
                      for a in n.names}
            if aliases or direct:
                attrs = {n.attr for n in nodes if isinstance(n, ast.Attribute)
                         and isinstance(n.value, ast.Name) and n.value.id in aliases}
                modules[path.stem] = " ".join(sorted(attrs | direct))
            if any(isinstance(n, ast.Constant) and isinstance(n.value, str)
                   and n.value.removeprefix(".goalie/") in names for n in nodes):
                ledgers.add(path.stem)
        self.assertEqual(modules, {
            "derivatives": "STATE load sync_source_ids", "domain_cli": "main",
            "event_cards": "channel_of event_key excerpt item_time parse_time post_of sha source_link",
            "event_switch": "STATE",
            "daily_report": "item_time parse_time source_link",
            "event_triage": "OPEN excerpt load ordered pin post_of title_of", "goalie": "settled",
            "knowledge_digest": "config_me excerpt learning_scope load pin post_of",
            "knowledge_pages": "evidence policy_ready post_of", "obsidian_frontend": "sync_internal",
            "personal_ops": "DISMISSED OPEN READY STATE WORKING", "posts_doctor": "load",
            "posts_mark": "backfill_horizon", "today_pilot": "backfill_horizon item_time",
            "today_view": "excerpt load parse_time",
        })
        # 本番から面の生成へ届く呼び出しは無い。
        for path in Path(event_list.__file__).parent.glob("*.py"):
            self.assertNotIn("surfaces=True)", "".join(line for line in path.read_text(encoding="utf-8").splitlines()
                                                       if "sync_internal(" in line), path.name)
        self.assertEqual(ledgers, {"layout", "posts", "system_setup", "internal_requests",
                                   "event_cards", "event_list", "event_triage"})
        self.assertEqual({Path(p).name for p in (event_list.STATE, event_list.RECURRENCE, event_cards.CARDS,
                                                 event_triage.LEDGER, event_cards.CHOICES)}, names)
        self.assertEqual(set(event_list.DEFAULTS), {"notes", "backfill_hours", "direction_days",
                                                    "max_drafts_per_day", "due_days", "remind_days",
                                                    "chase_after_days", "chase_within_days"})

        self.assertEqual(set(event_levels.settings({})), {
            "watch_keywords", "mute_keywords", "watch_senders", "mute_senders", "watch_channels", "mute_channels",
            "me", "learning", "model_version", "learning_version", "audit_l2_threshold", "audit_min_confirmations",
            "audit_max_per_day", "audit_percent"})
        self.assertEqual(event_switch.effective_from(dict(event_triage={})),
                         dict(events=False, triage=True, digest=True))

    def scene(self):
        """面を作らない本番と同じ同期で動く場面。"""
        case = cards.CardTests()
        case.setUp()
        self.addCleanup(case.doCleanups)

        def sync(now=None):
            with goalie.locked(case.ws):
                event_list.sync_internal(case.ws, goalie, case.base, ob.read(case.ws / ob.CONFIG), 0, now or cards.NOW)
                ob.ideas(case.ws, goalie, case.base, 0)

        case.sync = sync
        return case

    def surfaces(self, case):
        return sorted(p.name for p in (case.base / "events").rglob("*") if p.is_file()) + sorted(
            p.name for p in case.base.rglob("events.base"))

    def proposals(self, case):
        return [ob.read(p) for p in sorted((case.ws / ".goalie/discovery/proposals").glob("pf*.json"))]

    def old_note(self, case, title, **checks):
        """以前の版が作ったノート。戻り値は（パス, 中身）。"""
        event = case.event(title)
        ident = next(key for key, row in event_list.load(case.ws)["events"].items() if row["identities"] == event["identities"])
        path = case.base / "events/2026-12" / f"{ident}-出来事.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        ob.create(path, dict(note_type="goalie-event", category="出来事", event_id=ident, title=title, **checks), "以前の本文")
        return path, path.read_bytes()

    def test_routes(self):
        """36 通り（harvest × 今日 × 廃止した events × 非共有の表示）。経路が無ければ必ず無いと言い、非共有は伏せる。"""
        case = self.scene()
        case.prepare()
        path = case.ws / fixtures.CONFIG
        base = json.loads(path.read_text(encoding="utf-8"))
        state = event_list.load(case.ws)
        state.update(last_received=cards.NOW.isoformat(), source_counts={"未処理": 7})
        ob.save(case.ws / event_list.STATE, state)
        seen = 0
        for harvest, mode, events, private in itertools.product((True, False, None), range(3), (True, False), (True, False)):
            with self.subTest(harvest=harvest, mode=mode, events=events, private=private):
                seen += 1
                collector = dict(enabled=True)
                if harvest is not None:
                    collector["harvest"] = harvest
                case.policy["discovery"] = dict(enabled=True, collectors=dict(posts=collector))
                case.save_policy()
                today = dict(base["today_pilot"], enabled=mode > 0, private_vault=private, copilot_dispatch=mode == 2)
                ob.save(path, {**base, "harvest": {}, "today_pilot": today})
                ob.save(case.ws / ob.CONFIG, {**ob.read(case.ws / ob.CONFIG), "events": {"events": events}})
                before = (case.ws / "policy.json").read_bytes()
                result = event_switch.routes_of(case.ws)
                wanted = ([event_switch.ROUTE_HARVEST] if harvest is not False else []) + (
                    [event_switch.ROUTE_TODAY] if mode == 2 else []) + ([event_switch.ROUTE_CARD] if mode else [])
                self.assertEqual(result["routes"], wanted)
                message = event_switch.route_message(case.ws)
                self.assertEqual("経路がありません" in message, not wanted)
                self.assertEqual("未選択" in message, harvest is None)
                self.assertEqual("既定値で収集は動作中" in message, harvest is None)
                self.assertEqual("明示停止" in message, harvest is False)
                self.assertEqual("提示先なし" in message, mode == 0)
                self.assertEqual((case.ws / "policy.json").read_bytes(), before)   # 調べるだけで値を変えない
                status = "\n".join(today_view.source_status(case.ws, private))
                for shown in ("7件", "2026-12-19"):
                    self.assertEqual(shown in status, private)
                self.assertEqual(today_view.NO_PRIVATE in status, not private)
                if mode:
                    page = case.today()
                    self.assertIn(message, page)
                    self.assertNotIn("決めることはありません", page)   # 未処理がある
                    self.assertEqual("7件" in page, private)
        self.assertEqual(seen, 36)

    def test_routes_tell_stop_and_unconfirmed_apart(self):
        today = dict(enabled=True, private_hub=True, ui_approve=True, copilot_dispatch=True, prepare_candidates=True)
        policy = dict(discovery=dict(enabled=True, collectors=dict(posts=dict(enabled=True, harvest=False))))
        full = dict(event_triage={}, today_pilot=today)
        self.assertEqual(event_switch.proposal_routes(full, policy)["routes"],
                         [event_switch.ROUTE_TODAY, event_switch.ROUTE_CARD])
        for key in ("enabled", "private_hub"):
            for invalid in (1, "true", None):
                self.assertFalse(event_switch.proposal_routes({**full, "today_pilot": {**today, key: invalid}}, policy)["routes"])
        for key, route in (("ui_approve", event_switch.ROUTE_CARD), ("copilot_dispatch", event_switch.ROUTE_TODAY),
                           ("prepare_candidates", event_switch.ROUTE_TODAY)):
            self.assertNotIn(route, event_switch.proposal_routes({**full, "today_pilot": {**today, key: 1}}, policy)["routes"])
        no_ui = event_switch.proposal_routes({**full, "today_pilot": {**today, "ui_approve": False}}, policy)
        self.assertIn("ui_approve", no_ui["message"])
        stopped = event_switch.proposal_routes({**full, "event_triage": {"enabled": False}}, policy)
        self.assertNotIn(event_switch.ROUTE_CARD, stopped["routes"])
        self.assertIn("振り分けは明示停止", stopped["message"])
        self.assertIn("振り分けは未設定", event_switch.proposal_routes({"today_pilot": today}, policy)["message"])
        case = self.scene()
        case.prepare()
        (case.ws / fixtures.CONFIG).write_text("{", encoding="utf-8")
        self.assertIsNone(event_switch.routes_of(case.ws))
        self.assertIn("未確認", event_switch.route_message(case.ws))

    def test_unset_runtime_default_is_not_consent(self):
        hub = Path.cwd()
        self.assertIs(discovery.parse_policy({}, hub)["collectors"]["posts"]["harvest"], True)
        for config, expected in (({}, False), ({"harvest": {}}, True)):
            self.assertEqual(any(name == "harvest" for _, name, *_ in stages.slow_stages(hub, config)), expected)

    def test_population_without_notes(self):
        events = {"a": dict(status="未完了", propose=dict(proposal_id="p", pinned="v")),
                  "b": dict(status="見送り"), "c": dict(status="未完了")}
        state = dict(events=events, items={key: dict(event=key) for key in events})
        scanned = {key: dict(content_hash="h") for key in "abcd"}
        rows = list(event_audit.source_population(state, scanned, dict(a="v", b="v"), {}, {}))
        self.assertEqual(rows[1][3], "見送り")
        self.assertEqual([row[:3] for row in rows], list(zip("abcd", "hhhh", ("提案化", "対象外", "判定不能", "未処理"))))
        self.assertNotIn("rules", state)

    def test_status_does_not_disclose_private_activity(self):
        case = cards.CardTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.prepare()
        hidden = today_view.source_status(case.ws, False)
        self.assertIn("非共有の投稿は元のアプリ（Teams・メール）で確認してください。", "".join(hidden))
        case.sync()
        state = event_list.load(case.ws)
        state.update(last_received=cards.NOW.isoformat(), source_counts={
            "未処理": 1, "判定不能": 2, "失敗・期限切れ": 3, "対象外": 4})
        ob.save(case.ws / event_list.STATE, state)
        for value in (False, None, "true", 1):
            self.assertEqual(today_view.source_status(case.ws, value), hidden)
        [line] = today_view.source_status(case.ws, True)
        for part in ("2026-12-19", "未処理 1件", "判定不能 2件", "失敗・期限切れ 3件", "対象外 4件"):
            self.assertIn(part, line)
        with mock.patch("knowledge_digest.status", return_value=("投稿 7 件を整理済み", "")), \
                mock.patch("knowledge_pages.status", return_value=("", "")), \
                mock.patch("knowledge_pages.today_lines", return_value=[]) as pages, \
                mock.patch("posts.warning_lines", return_value=["非共有 7 件"]):
            page = case.today()
        for holds, failures in ((732, 0), (0, 732)):
            with mock.patch("derivatives.summary", return_value={"holds": holds, "stop_failures": failures}):
                warning = case.today()
            self.assertIn("撤回に確認待ちがあります。goalie system doctor", warning)
            self.assertNotIn("732 件", warning)
        self.assertIs(pages.call_args.kwargs["public_only"], True)
        self.assertNotIn("投稿 7 件", page)
        self.assertNotIn("非共有 7 件", page)
        self.assertNotIn("決めることはありません", page)

    def test_same_decision_without_surfaces(self):
        def scenario(surfaces):
            case = cards.CardTests()
            case.setUp()
            self.addCleanup(case.doCleanups)

            def sync(now=None):
                with goalie.locked(case.ws):
                    event_list.sync_internal(case.ws, goalie, case.base, ob.read(case.ws / ob.CONFIG),
                                             0, now or cards.NOW)

            if not surfaces:
                case.sync = sync
            case.scene()
            case.judge({"plan": (cards.CARD, 4)})
            self.assertEqual(bool(case.events()), surfaces)
            self.assertEqual((case.base / event_cards.LIST_NOTE).exists(), surfaces)
            [row] = event_cards.load(case.ws)["cards"]
            row.pop("note")
            self.assertFalse(list((case.ws / ".goalie/discovery/proposals").glob("pf*.json")))
            for value in (None, False, 1, "true"):
                case.set_private_vault(value)
                page = case.today()
                self.assertIn("この画面には非共有の判断は出ません", page)
                self.assertNotIn("決めることはありません", page)
                self.assertNotIn("最終受信（同期で検出）", page)
            case.set_private_vault(True)
            page = case.today()
            self.assertIn("最終受信（同期で検出）", page)
            self.assertIn("元投稿のリンク", page)
            self.assertNotIn("この画面には非共有の判断は出ません", page)
            case.click("提案を作る（承認は別に確認）")
            [path] = (case.ws / ".goalie/discovery/proposals").glob("pf*.json")
            proposal = ob.read(path)
            self.assertEqual(proposal["status"], "pending")
            self.assertEqual(event_list.load(case.ws)["source_counts"]["提案化"], 1)
            return row, {k: proposal[k] for k in ("title", "why", "risk", "status")}

        self.assertEqual(scenario(True), scenario(False))

    def test_old_check_and_derivative_reference_survive_internal_sync(self):
        case = cards.CardTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.prepare(notes="all")
        case.post("a", "thread", "最初", posted=case.at(-10))
        case.sync()
        [path] = case.events()
        ob.Note(path).update(dict(dismiss=True))
        before = path.read_bytes()
        reference = case.event("a")["note"]
        with goalie.locked(case.ws):
            event_list.sync_internal(case.ws, goalie, case.base, ob.read(case.ws / ob.CONFIG), 0, cards.NOW)
        event = case.event("a")
        self.assertEqual((event["status"], event["note"]), (event_list.DISMISSED, reference))
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(event_list.load(case.ws)["excluded_reasons"], {"見送り": 1})

    def test_post_to_proposal_without_surfaces(self):
        """投稿 → 振り分け → カード → 今日 → 進める → 提案 → 台帳。面は作らず、以前のノートは変わらない。"""
        case = self.scene()
        case.scene()
        note, before = self.old_note(case, "noise")
        card = {**cards.CARD, "draft": ""}
        case.judge({"plan": (card, 4)})
        self.assertEqual(self.proposals(case), [])   # 答えるまで何も実行しない
        self.assertFalse(list((case.box / "pending").glob(f"*-{event_list.LABEL}.md")))
        self.assertIn(card["ask"], case.today())
        case.click("おすすめで進める")
        [row] = self.proposals(case)
        self.assertEqual((row["status"], row["origin"]), ("approved", "events"))
        event = case.event("plan")
        self.assertEqual(event["propose"]["proposal_id"], row["id"])
        self.assertIn(event["identities"][0], post_store.proposal_hashes(row))   # 出典までたどれる
        case.sync(cards.NOW + dt.timedelta(minutes=5))
        self.assertEqual(len(self.proposals(case)), 1)
        self.assertEqual(self.surfaces(case), [note.name])
        self.assertEqual(note.read_bytes(), before)

    def test_stop_recovers_checked_notes_and_finished_draft(self):
        case = self.scene()
        case.scene()
        plan, p = self.old_note(case, "plan", propose=True)
        noise, n = self.old_note(case, "noise", dismiss=True)
        config = case.ws / fixtures.CONFIG
        ob.save(config, {**ob.read(config), "event_triage": {"enabled": False}})
        with mock.patch.object(event_list, "write_cards") as write:
            case.sync()
            [job] = (case.box / "pending").glob(f"*-{event_list.LABEL}.md")
            cards.base.EventListTests.answer(case, job)
            case.sync()
            write.assert_not_called()
        self.assertEqual(case.event("noise")["status"], event_list.DISMISSED)
        self.assertEqual(case.event("plan")["propose"]["status"], event_list.READY)
        self.assertEqual(len(self.proposals(case)), 1)
        self.assertEqual((plan.read_bytes(), noise.read_bytes()), (p, n))

    def test_self_only_settles_the_answered_revision(self):
        case = self.scene()
        case.scene()
        case.judge({"plan": (cards.CARD, 4)})
        case.today()
        case.click("自分でやる")
        rows = event_list.evidence(goalie, [case.inbox], [i for i in post_store.scan(case.ws) if i["title"] == "plan"])
        self.assertTrue(event_list.settled(case.ws, {"evidence": rows}, []))
        state = event_list.load(case.ws)
        answered = next(e for e in state["events"].values() if e.get("card_choice") == "self")
        del answered["self_versions"]
        ob.save(case.ws / event_list.STATE, state)
        self.assertTrue(event_list.settled(case.ws, {"evidence": rows}, []))
        rows[0]["content_hash"] = "changed"
        self.assertFalse(event_list.settled(case.ws, {"evidence": rows}, []))

    def test_harvest_first_does_not_duplicate_or_approve_a_different_text(self):
        case = self.scene()
        case.scene()
        case.judge({"plan": ({**cards.CARD, "draft": ""}, 4)})
        case.today()
        rows = event_list.evidence(goalie, [case.inbox], [i for i in post_store.scan(case.ws) if i["title"] == "plan"])
        existing = dict(id="harvest-first", status="pending", evidence=rows, title="別の提案")
        with mock.patch.object(goalie, "proposal_queue", return_value=[existing]):
            case.click("おすすめで進める")
        self.assertEqual(case.event("plan")["propose"]["proposal_id"], existing["id"])
        self.assertEqual(self.proposals(case), [])
        self.assertEqual(existing["status"], "pending")

    def test_go_is_not_tied_to_a_rejected_proposal(self):
        case = self.scene()
        case.scene()
        case.judge({"plan": ({**cards.CARD, "draft": ""}, 4)})
        case.today()
        rows = event_list.evidence(goalie, [case.inbox], [i for i in post_store.scan(case.ws) if i["title"] == "plan"])
        existing = dict(id="harvest-first", status="rejected", evidence=rows, title="別の提案")
        with mock.patch.object(goalie, "proposal_queue", return_value=[existing]):
            case.click("おすすめで進める")
        self.assertNotEqual(case.event("plan")["propose"]["proposal_id"], existing["id"])
        self.assertEqual(len(self.proposals(case)), 1)

    def test_sources_are_counted_once(self):
        case = self.scene()
        case.scene()
        case.judge({"plan": (cards.CARD, 4)})
        state = event_list.load(case.ws)
        self.assertEqual(sum(state["source_counts"].values()), len(post_store.scan(case.ws)))
        self.assertEqual(sum(state["excluded_reasons"].values()), state["source_counts"].get("対象外", 0))

    def test_partial_answer_and_interrupted_sync(self):
        """一部だけの回答では残りを未処理のまま数え、途中で止まっても続きから重複なく進む。"""
        case = self.scene()
        case.scene()
        case.post("other", "o", "来週の予定です", author="鈴木", posted=case.at(-10))
        case.sync()
        self.assertEqual(event_triage.run(case.ws, ["山田"], now=cards.NOW)["submitted"]["state"], "submitted")
        pending = event_triage.load_ledger(case.ws)["pending"]
        self.assertGreater(len(pending["events"]), 1)
        self.assertEqual(runner.claim_next(case.box), pending["job_id"])
        row = dict(id=pending["events"][0]["id"], summary="要約", level=3, reason="理由", next="", card=None)
        runner.finish(case.box, pending["job_id"], "ok", json.dumps(dict(batch_id=pending["batch_id"], events=[row])))
        event_triage.run(case.ws, ["山田"], now=cards.NOW + dt.timedelta(minutes=1))
        with mock.patch.object(event_list, "write_cards", side_effect=OSError("停止")):
            case.sync()
        case.sync()
        state = event_list.load(case.ws)
        self.assertEqual(sum(state["source_counts"].values()), len(post_store.scan(case.ws)))
        self.assertGreater(sum(state["source_counts"].get(k, 0) for k in ("未処理", "判定不能", "失敗・期限切れ")), 0)
        self.assertEqual(len(state["events"]), 3)
        case.set_private_vault(True)
        self.assertNotIn("決めることはありません", case.today())

    def test_old_note_checks_are_taken_once(self):
        """ノートは書き換えないので、付いたままのチェックは 1 回だけ。外して付け直せばもう一度受ける。"""
        case = self.scene()
        case.scene()
        path, before = self.old_note(case, "plan", propose=True)
        config = case.ws / fixtures.CONFIG
        ob.save(config, {**ob.read(config), "event_triage": {"enabled": False}})

        def jobs():
            return sorted((case.box / "pending").glob(f"*-{event_list.LABEL}.md"))

        for minute in (1, 2):
            case.sync(cards.NOW + dt.timedelta(minutes=minute))
            self.assertEqual(len(jobs()), 1)
        self.assertEqual(path.read_bytes(), before)
        [job] = jobs()
        self.assertEqual(runner.claim_next(case.box), job.stem)
        runner.finish(case.box, job.stem, "failed", "失敗")
        case.sync(cards.NOW + dt.timedelta(minutes=3))
        case.sync(cards.NOW + dt.timedelta(minutes=4))
        self.assertEqual((case.event("plan")["propose"]["status"], jobs()), (event_list.FAILED, []))   # 勝手に送り直さない
        ob.Note(path).update(dict(propose=False))
        case.sync(cards.NOW + dt.timedelta(minutes=5))
        ob.Note(path).update(dict(propose=True))
        case.sync(cards.NOW + dt.timedelta(minutes=6))
        self.assertEqual(len(jobs()), 1)

    def test_late_dismiss_check_and_unchecked_notes(self):
        """同期が遅れて届いたチェックも見送りになる。チェックの無いノートは見送りにも学習にもしない。"""
        import learning
        case = self.scene()
        case.scene()
        late, _ = self.old_note(case, "plan")
        self.old_note(case, "noise")
        case.sync(cards.NOW + dt.timedelta(minutes=1))
        for title in ("plan", "noise"):
            self.assertEqual(case.event(title)["status"], event_list.OPEN)
            self.assertNotIn("checks", case.event(title))
        self.assertFalse(layout.at(case.ws, learning.LEDGER).exists())
        ob.Note(late).update(dict(dismiss=True))
        case.sync(cards.NOW + dt.timedelta(minutes=2))
        self.assertEqual([case.event(t)["status"] for t in ("plan", "noise")], [event_list.DISMISSED, event_list.OPEN])

    def test_rollback_rebuilds_notes_from_the_ledger(self):
        """台帳の形は変えていない。面を戻せば、面なしの間の分もノートと一覧になる。旧形式の台帳も読める。"""
        case = self.scene()
        case.scene()
        case.judge({"plan": (cards.CARD, 4)})
        self.assertEqual(self.surfaces(case), [])
        state = event_list.load(case.ws)
        self.assertEqual(state["version"], 1)
        for event in state["events"].values():
            event.pop("checks", None)
        state["audit"].pop("unreviewable", None)   # 任意項目の無い、以前の版が書いた形
        ob.save(case.ws / event_list.STATE, state)
        with goalie.locked(case.ws):
            event_list.sync_internal(case.ws, goalie, case.base, {}, 0, cards.NOW + dt.timedelta(minutes=9), surfaces=True)
        self.assertEqual([ob.Note(p).fields["title"] for p in case.events()], ["plan"])
        self.assertIn("**noise**", (case.base / event_cards.LIST_NOTE).read_text(encoding="utf-8"))

    def test_audit_is_recorded_without_surfaces(self):
        case = self.scene()
        case.prepare()
        for index in range(3):
            case.post(f"n{index}", f"t{index}", "定期メンテナンスが成功しました", author="build-bot", posted=case.at(-60 + index))
        case.sync()
        state = event_list.load(case.ws)
        self.assertGreater(state["audit"]["unreviewable"], 0)
        self.assertTrue(state["audit"]["ids"])
        self.assertTrue(any(layer["population"] and layer["sampled"] for layer in state["strata"].values()))
        self.assertFalse(any(rule["status"] == "enabled" for rule in state["rules"].values()))
        self.assertIn(str(state["audit"]["unreviewable"]), posts_doctor._audit_line(case.ws))
        self.assertEqual(self.surfaces(case), [])

    def test_harvest_does_not_ask_again_about_a_settled_post(self):
        case = self.scene()
        case.scene()
        case.judge({"plan": (cards.CARD, 4)})
        case.today()
        item = next(i for i in post_store.scan(case.ws) if i["title"] == "plan")
        case.click("提案を作る（承認は別に確認）")
        [queued] = self.proposals(case)
        other = {**queued, "origin": "harvest"}
        self.assertTrue(event_list.settled(case.ws, other, [queued]))
        self.assertFalse(event_list.settled(case.ws, other, []))
        self.assertIn(item["identity"], post_store.proposal_hashes(other))

    def test_nothing_to_decide_is_said_only_when_sure(self):
        case = self.scene()
        case.prepare()
        self.assertNotIn("決めることはありません", case.today())   # 集約ファイルがまだ無い
        case.post("done", "t", "了解です", posted=case.at(-30))
        ready = dict(version=1, sync_ok=True, last_received=cards.NOW.isoformat(), source_counts={"対象外": 2}, scan_warning=False)
        ob.save(case.ws / event_list.STATE, ready)
        case.set_private_vault(True)
        self.assertIn("今日は決めることはありません", case.today())
        for name in ("assign", "write_cards"):
            ob.save(case.ws / event_list.STATE, ready)
            with mock.patch.object(event_list, name, side_effect=OSError("停止")):
                ob.import_notes(case.ws, goalie, 0)
            self.assertIs(event_list.load(case.ws)["sync_ok"], False)
            self.assertNotIn("決めることはありません", case.today())
        for change in (dict(sync_ok=False), dict(source_counts={"未処理": 1}), dict(source_counts={"判定不能": 1}),
                       dict(source_counts={"失敗・期限切れ": 1}), dict(scan_warning=True), dict(last_received="")):
            with self.subTest(change):
                ob.save(case.ws / event_list.STATE, {**ready, **change})
                self.assertNotIn("決めることはありません", case.today())
        ob.save(case.ws / event_list.STATE, ready)
        for value in (None, False, 1):
            case.set_private_vault(value)
            self.assertNotIn("決めることはありません", case.today())
