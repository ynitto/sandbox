"""出来事の面を停止する前に守る参照先・許可・判断経路。"""
import ast
import itertools
from pathlib import Path
import unittest

import discovery
import event_audit
import event_cards
import event_list
import event_levels
import event_switch
import event_triage
import goalie
import obsidian_frontend as ob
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
            "event_triage": "OPEN excerpt load ordered pin post_of title_of",
            "knowledge_digest": "config_me excerpt learning_scope load pin post_of",
            "knowledge_pages": "evidence policy_ready post_of", "obsidian_frontend": "link sync",
            "personal_ops": "STATE", "posts_mark": "backfill_horizon",
            "today_pilot": "DEFAULTS item_time settings", "today_view": "excerpt load parse_time",
        })
        self.assertEqual(ledgers, {"layout", "posts", "system_setup", "internal_requests",
                                   "event_cards", "event_list", "event_triage"})
        self.assertEqual({Path(p).name for p in (event_list.STATE, event_list.RECURRENCE, event_cards.CARDS,
                                                 event_triage.LEDGER, event_cards.CHOICES)}, names)
        self.assertEqual(set(event_list.DEFAULTS), {"events", "notes", "backfill_hours", "direction_days",
                                                    "max_drafts_per_day", "due_days", "remind_days",
                                                    "chase_after_days", "chase_within_days"})

        self.assertEqual(set(event_levels.settings({})), {
            "watch_keywords", "mute_keywords", "watch_senders", "mute_senders", "watch_channels", "mute_channels",
            "me", "learning", "model_version", "learning_version", "audit_l2_threshold", "audit_min_confirmations",
            "audit_max_per_day", "audit_percent"})
        self.assertFalse(event_switch.events_enabled(dict(events=True, intake=False)))
        self.assertEqual(event_switch.effective_from(True, dict(event_triage={})),
                         dict(events=True, triage=True, digest=True))

    def test_routes(self):
        for harvest, mode, events, private in itertools.product((True, False, None), range(3), (True, False), (True, False)):
            with self.subTest(harvest=harvest, mode=mode, events=events, private=private):
                posts = dict(enabled=True)
                if harvest is not None:
                    posts["harvest"] = harvest
                policy = dict(discovery=dict(enabled=True, collectors=dict(posts=posts)))
                today = dict(enabled=mode > 0, private_hub=True, private_vault=private,
                             copilot_dispatch=mode == 2, prepare_candidates=True)
                result = event_switch.proposal_routes(dict(harvest={}, today_pilot=today), policy, events)
                self.assertEqual((result["evaluate"], result["present"], result["dispatch"]),
                                 (harvest is True, mode > 0, mode == 2))
                expected = harvest is True or mode == 2 or events
                self.assertEqual(bool(result["routes"]), expected)
                self.assertEqual("経路なし" in result["message"], not expected)
                self.assertIs(posts.get("harvest"), harvest)
        for key in ("enabled", "private_hub", "copilot_dispatch", "prepare_candidates"):
            for invalid in (1, "true", None):
                cfg = dict(today_pilot={**today, key: invalid})
                self.assertFalse(event_switch.proposal_routes(cfg, policy, False)["routes"])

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
        self.assertNotIn("決めることはありません", case.today())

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
