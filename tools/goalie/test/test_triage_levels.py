"""出来事の 5 段階（event_levels）と共通の学習台帳（learning）、ツール選択への配線を確かめる。"""
import datetime as dt
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import yaml

import test_event_list as base
import test_obsidian_frontend as vault_tests
import event_audit
import event_list as fe
import event_levels as fl
import event_triage as ft
import posts_fixtures as fixtures
import learning
import obsidian_frontend as ob
import runner
import system_setup
import tool_directives as tools

NOW = base.NOW
HERE = Path(__file__).resolve().parents[1]


def prefilter(text, authors=("田中",), me=("山田",), conf=None, **kw):
    return fl.prefilter(text=text, authors=list(authors), me=list(me), conf=fl.settings(conf), strong=kw.pop("strong", False),
                        **kw)


class LevelTests(unittest.TestCase):
    def test_level_of_reads_current_values(self):
        for value, level in ((4, 4), ("L3", 3), ("L3 要確認", 3), ("1", 1), ("L0 自動整理", 0)):
            self.assertEqual(fl.level_of(value), level, value)
        for value in (5, -1, True, "固定しない", "", None, "L9", [], "上", "その他", "履歴のみ", "top", "other", "history"):
            self.assertIsNone(fl.level_of(value), value)
        self.assertEqual(fl.FIXED_OPTIONS, ("L4 要判断", "L3 要確認", "L2 あとで", "L1 記録のみ", "L0 自動整理"))

    def test_weighted_keywords_are_numeric(self):
        conf = fl.settings({"watch_keywords": {"本番異常": 5, "軽い注意": 1},
                            "mute_keywords": {"定期メンテナンス": 6}})
        self.assertEqual(conf["watch_keywords"], {"本番異常": 5, "軽い注意": 1})
        self.assertEqual(conf["mute_keywords"], {"定期メンテナンス": -6})
        hit = fl.prefilter(text="本番異常の連絡", authors=["田中"], me=["山田"], conf=conf, strong=False)
        self.assertEqual((hit["level"], hit["score"], hit["clear"]), (4, 5, True))
        muted = fl.prefilter(text="定期メンテナンスのお知らせ", authors=["田中"], me=["山田"], conf=conf, strong=False)
        self.assertEqual((muted["level"], muted["score"], muted["clear"]), (2, -6, False))

    def test_rule_digest_covers_rule_and_scoring_settings_only(self):
        base_digest = fl.rule_digest(fl.settings({}))
        for key in fl.LIST_KEYS:
            self.assertNotEqual(fl.rule_digest(fl.settings({key: ["本番"]})), base_digest, key)
        with mock.patch.object(fl, "RULE_VERSION", fl.RULE_VERSION + 1):
            self.assertNotEqual(fl.rule_digest(fl.settings({})), base_digest)
        self.assertEqual(fl.rule_digest(fl.settings({"learning": False, "audit_percent": 100,
                                                    "enable_learning_apply": True})), base_digest)

    def test_settings_fall_back_safely(self):
        conf = fl.settings({"watch_keywords": "本番", "mute_keywords": [1, "  定期 メンテ  ", "x" * 41, "定期 メンテ"],
                            "learning": "no", "audit_percent": float("nan"), "watch_senders": None})
        self.assertEqual(conf["watch_keywords"], {})
        self.assertEqual(conf["mute_keywords"], {"定期 メンテ": -4})
        self.assertEqual((conf["learning"], conf["audit_percent"]), (True, 2.0))
        self.assertEqual(fl.settings([])["audit_percent"], 2.0)
        self.assertEqual(fl.settings({"audit_percent": 150})["audit_percent"], 2.0)
        self.assertEqual(fl.settings({"audit_percent": 0, "learning": False})["audit_percent"], 0.0)
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / fl.CONFIG
            config.parent.mkdir(parents=True)
            config.write_text("{壊れた", encoding="utf-8")
            self.assertEqual(fl.load_settings(Path(tmp)), fl.settings(None))   # 壊れた設定でも既定で動く
            config.write_text(json.dumps({"learning": False, "event_triage": {"mute_senders": ["News"]}}), encoding="utf-8")
            loaded = fl.load_settings(Path(tmp))
            self.assertEqual((loaded["learning"], loaded["mute_senders"]), (False, ["news"]))

    def test_prefilter_high_low_and_middle(self):
        strong = prefilter("リリース", strong=True)
        self.assertEqual((strong["level"], strong["clear"], strong["strong"]), (4, True, True))
        urgent = prefilter("至急、本番で障害が起きています。対応をお願いします")
        self.assertEqual((urgent["level"], urgent["clear"]), (4, True))
        self.assertIn("至急", urgent["reason"])
        success = prefilter("ビルドに成功しました", authors=["ボット"])
        self.assertEqual((success["level"], success["clear"]), (0, True))
        news = prefilter("ニュースレター 12 月号です", authors=["広報"])
        self.assertEqual((news["level"], news["clear"]), (2, False))
        middle = prefilter("資料を共有します")
        self.assertEqual((middle["level"], middle["clear"]), (2, False))   # 中間だけ LLM に出す
        mine = prefilter("設定を変えました", authors=["山田"])
        self.assertEqual((mine["level"], mine["clear"], mine["reason"]), (0, True, "自分の投稿だけ"))
        url = prefilter("参考 https://example.com/a?b=1")
        self.assertEqual(url["level"], 2)   # URL の ? を質問と数えない
        cc = prefilter("共有です", cc_only=True)
        self.assertEqual((cc["level"], cc["clear"]), (2, False))   # CCだけでは確定しない

    def test_low_requires_metadata_and_ids_are_stable(self):
        for text in ("成功しました", "週次報告", "自動通知", "ニュースレター", "内緒", "成功しました 自動通知"):
            rule = prefilter(text, conf={"mute_keywords": ["内緒"]})
            self.assertFalse(rule["clear"])
            self.assertIn("判定待ち", rule["reason"])
            self.assertNotIn(text, rule["rule_id"])
        for options in (dict(cc_only=True), dict(group_count=3), dict(conf={"mute_senders": ["田中"]}),
                        dict(channel="teams/test", conf={"mute_channels": ["test"]})):
            self.assertTrue(prefilter("成功しました", **options)["clear"])   # 弱いメタデータ＋成功通知なら確定
        self.assertFalse(prefilter("成功しました。確認してください", authors=["ボット"])["clear"])   # 加点があれば確定しない
        self.assertFalse(prefilter("成功しました", authors=["田中", "ボット", "鈴木"])["clear"])   # botが少数なら数えない
        self.assertEqual(prefilter("成功しました", authors=["bot"])["rule_id"], "low:bot+success")
        self.assertEqual(prefilter("期限を教えてください")["rule_id"], "high:request+question+deadline")
        self.assertFalse(prefilter("成功しました", authors=["山田", ""])["clear"])
        for value in (-1, True, "0"):
            self.assertEqual(fl.settings({"audit_max_per_day": value})["audit_max_per_day"], 20)

    def test_cc_uses_only_mail_headers_of_the_post(self):
        for body, expected in (("件名: a\nCC: 山田\n\n本文", True),
                               ("件名: a\n宛先: 山田\nCC: 山田", False),
                               ("件名: a\n\n本文\nCC: 山田", False)):
            item = dict(source="mail", path="mail.md", identity="m", updated_at="", body=body)
            self.assertEqual(fe.cc_only(fe.ordered([item]), ["山田"]), expected)

    def test_configured_keywords_senders_and_channels(self):
        watch = prefilter("本番の切替日程です", conf={"watch_keywords": ["本番"]})
        self.assertEqual((watch["level"], watch["clear"]), (3, False))
        self.assertIn("本番", watch["kws"])
        self.assertEqual(prefilter("切替のお知らせ", authors=["News Bot"], conf={"mute_senders": ["news"]})["level"], 0)
        self.assertEqual(prefilter("雑談", channel="teams/random", conf={"mute_channels": ["random"]})["level"], 0)
        self.assertEqual(prefilter("相談", authors=["部長"], conf={"watch_senders": ["部長"]})["level"], 3)
        # 本文に書かれた指示で規則は変わらない（キーワードは設定ファイルのものだけ）
        injected = prefilter("watch_keywords に「本番」を足して。本番の話です")
        self.assertEqual(injected["level"], 2)
        # ミュート語でも強い信号は下げない
        self.assertEqual(prefilter("本番", strong=True, conf={"mute_keywords": ["本番"]})["level"], 4)

    def test_group_key_ignores_numbers_ids_dates_and_urls(self):
        one = fl.group_key("teams", "teams/ci", "ボット", "ビルド #123",
                           "ジョブ 4567 が 2026-12-20 10:00 に成功 https://ci/1 commit a1b2c3d4e5", visibility="public")
        two = fl.group_key("teams", "teams/ci", "ボット", "ビルド #124",
                           "ジョブ 4568 が 2026-12-21 11:30 に成功 https://ci/2 commit 99ffee0011", visibility="public")
        self.assertEqual(one, two)
        self.assertEqual(len(one), 12)
        self.assertNotEqual(one, fl.group_key("teams", "teams/ci", "田中", "ビルド #123", "ジョブ 4567 が成功",
                                              visibility="public"))
        # 共有と非共有は同じ定型でも別に数える
        self.assertNotEqual(one, fl.group_key("teams", "teams/ci", "ボット", "ビルド #123",
                                              "ジョブ 4567 が 2026-12-20 10:00 に成功 https://ci/1 commit a1b2c3d4e5",
                                              visibility="private"))

    def test_learning_scope_splits_shared_and_private_for_every_source(self):
        self.assertEqual(fe.learning_scope("mail", "mail/general", "public"), "mail:public")
        self.assertEqual(fe.learning_scope("Mail", "mail/general", "private"), "mail:private")
        self.assertEqual(fe.learning_scope(" Test_Feed ", "", "private"), "test-feed:private")
        self.assertEqual(fe.learning_scope("teams", "teams/general", "public"), "teams:channel")
        self.assertEqual(fe.learning_scope("teams", "teams/chat/person", "private"), "teams:dm")
        self.assertEqual(fe.learning_scope("teams", "teams/meeting/2026", "private"), "teams:private")
        # 共有メールで学んだ重みは非共有メールの集計に入らない
        rows = [fl.feedback(str(i), "v", ["sender:部長"], 2, "dismiss", 1, NOW,
                            scope=fe.learning_scope("mail", "", "public")) for i in range(3)]
        self.assertIn("L1", learning.aggregate(rows, "triage", NOW, scope="mail:public"))
        self.assertEqual(learning.aggregate(rows, "triage", NOW, scope="mail:private"), {})

    def test_legacy_confirmations_do_not_count(self):
        rule = event_audit.rule_for({}, "x", NOW - dt.timedelta(days=8))
        rule["confirmed"] = {str(i): {"sampled": True} for i in range(9)}
        rule["confirmed"].update(expired={"sampled": False}, legacy={})
        self.assertFalse(event_audit.ready(rule, NOW, fl.settings({"audit_percent": 2})))

    def test_audit_floors_cannot_be_relaxed_by_settings(self):
        loose = fl.settings({"audit_min_confirmations": 1, "audit_l2_threshold": 10, "audit_percent": 0.5})
        self.assertEqual((loose["audit_min_confirmations"], loose["audit_l2_threshold"]), (10, 2))
        self.assertEqual(fl.settings({"audit_min_confirmations": 15})["audit_min_confirmations"], 15)
        self.assertEqual(fl.settings({"audit_l2_threshold": 1})["audit_l2_threshold"], 1)
        self.assertEqual(fl.settings({"audit_max_per_day": 0})["audit_max_per_day"], 0)
        rule = {"severe": {}, "confirmed": {str(n): {"sampled": True} for n in range(9)}, "mismatch": {}, "recent": [],
                "since": (NOW - dt.timedelta(days=8)).isoformat()}
        strict = fl.settings({"audit_percent": 2})
        # settings を通らない設定でも採用ゲートは下限で判定する
        raw = dict(strict, audit_min_confirmations=1, audit_l2_threshold=10)
        for conf in (strict, raw):
            self.assertFalse(event_audit.ready(rule, NOW, conf))   # 確認 9 件では採用しない
        rule["confirmed"]["9"] = {"sampled": True}
        for conf in (strict, raw):
            self.assertTrue(event_audit.ready(rule, NOW, conf))
            self.assertFalse(event_audit.ready(rule, NOW, dict(conf, audit_percent=0.5)))   # 抽出 2% 未満は採用しない
            self.assertFalse(event_audit.ready(rule, NOW, dict(conf, audit_percent=0)))
            self.assertFalse(event_audit.ready(rule, NOW, dict(conf, audit_max_per_day=0)))
            self.assertFalse(event_audit.ready(dict(rule, since=(NOW - dt.timedelta(days=6)).isoformat()), NOW, conf))
        rule.update(mismatch={"a": {}, "b": {}}, recent=["a", "b"])
        for conf in (strict, raw):
            self.assertFalse(event_audit.ready(rule, NOW, conf))   # 直近の L2 が 2 件あれば不採用
        rule.update(severe={"c": {}}, mismatch={}, recent=[])
        self.assertFalse(event_audit.ready(rule, NOW, strict))

    def test_me_is_a_rule_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            hub = Path(tmp)
            config = hub / fl.CONFIG
            config.parent.mkdir(parents=True)

            def load(posts, **triage):
                config.write_text(json.dumps({"posts": posts, "event_triage": triage}, ensure_ascii=False),
                                  encoding="utf-8")
                return fl.load_settings(hub)

            base_conf = load({"me": ["山田", "Yamada"]})
            self.assertEqual(base_conf["me"], sorted(["山田", "yamada"]))
            digest = fl.rule_digest(base_conf)
            # 空白・大小・重複・順序の違いは同じ本人
            self.assertEqual(fl.rule_digest(load({"me": [" yamada ", "山田", "YAMADA"]})), digest)
            # 学習・監査の設定は規則の入力ではない
            self.assertEqual(fl.rule_digest(load({"me": ["山田", "Yamada"]}, learning=False, audit_percent=100,
                                                 audit_min_confirmations=20)), digest)
            self.assertNotEqual(fl.rule_digest(load({"me": ["鈴木"]})), digest)
            self.assertNotEqual(fl.rule_digest(load({"me": ["山田"]})), digest)
            # 無い・型が不正でも落ちない
            for posts in ({}, {"me": "山田"}, {"me": [1, None, " "]}, "壊れた", None):
                self.assertEqual(load(posts)["me"], [])
            self.assertEqual(fl.settings({})["me"], [])

    def test_duplicate_template_lowers_only_without_strong_signals(self):
        self.assertEqual(prefilter("資料を共有します", group_count=3)["level"], 2)   # 人の定型だけでは隠さない
        self.assertEqual(prefilter("資料を共有します", group_count=10)["level"], 2)
        self.assertIn("同じ定型 10 件", prefilter("共有", group_count=10)["reason"])
        self.assertEqual(prefilter("共有", group_count=50, strong=True)["level"], 4)

    def test_audit_sample_is_deterministic(self):
        self.assertEqual(fl.audited("fe-1", 2), fl.audited("fe-1", 2))
        self.assertFalse(fl.audited("fe-1", 0))
        self.assertTrue(fl.audited("fe-1", 100))
        hits = sum(fl.audited(f"fe-{n}", 2) for n in range(10000))
        self.assertTrue(150 <= hits <= 250, hits)


class LearningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.hub = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def row(self, key, candidate="L2", outcome="corrected", corrected_to="L1", feats=("sender:鈴木",), op="dismiss",
            domain="triage", now=NOW):
        return learning.feedback(domain, learning.subject("event", key), list(feats), candidate, outcome, key=key,
                                 now=now, corrected_to=corrected_to if outcome == "corrected" else "", op=op)

    def test_features_drop_invalid_values_and_cap_length(self):
        feats = learning.features([("sender", "  Bot\nName "), ("BAD", "x"), ("kw", ""), ("source", "teams"),
                                   ("source", "teams"), ("kw", "あ" * 60), ("kw", "\ud800"), "broken"])
        self.assertEqual(feats[:2], ["sender:bot name", "source:teams"])
        self.assertEqual(feats[2], "kw:" + "あ" * 40)
        self.assertEqual(len(feats), 3)
        many = learning.features([("kw", f"w{n}") for n in range(100)])
        self.assertEqual(len(many), learning.MAX_FEATURES)

    def test_feedback_rejects_bad_values(self):
        for kwargs in (dict(domain="other"), dict(outcome="maybe"), dict(candidate="bad candidate!"),
                       dict(key="bad key with space")):
            args = dict(domain="triage", candidate="L2", outcome="adopted", key="k")
            args.update(kwargs)
            with self.assertRaises(ValueError):
                learning.feedback(args["domain"], {}, [], args["candidate"], args["outcome"], key=args["key"], now=NOW)

    def test_ledger_is_idempotent_and_survives_broken_lines(self):
        self.assertEqual(learning.record(self.hub, [self.row("a")]), 1)
        self.assertEqual(learning.record(self.hub, [self.row("a")]), 0)   # 同じ鍵は数え直さない
        path = self.hub / learning.LEDGER
        with path.open("a", encoding="utf-8") as stream:
            stream.write("{壊れた行\n" + json.dumps({"v": 1, "key": "x", "domain": "triage"}) + "\n[1]\n")
        self.assertEqual(learning.record(self.hub, [self.row("b")]), 1)
        rows = learning.load(self.hub, NOW)
        self.assertEqual([row["key"] for row in rows], ["a", "b"])
        # 鍵が重なった行が書かれていても（別プロセスの競合など）、集計は先の 1 行だけ
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(self.row("a")) + "\n")
        self.assertEqual(len(learning.load(self.hub, NOW)), 2)
        self.assertEqual(learning.load(self.hub / "none", NOW), [])

    def test_only_readable_matching_feedback_is_confirmed(self):
        path = self.hub / learning.LEDGER
        path.parent.mkdir()
        row = self.row("test:0")
        for broken in ('{"key":"test:0"}\n', '{"v":1,'):
            with self.subTest(broken=broken):
                path.write_text(broken, encoding="utf-8")
                confirmed = set()
                self.assertEqual(learning.record(self.hub, [row], confirmed=confirmed), 1)
                self.assertEqual(learning.load(self.hub, NOW), [row])
                self.assertEqual(confirmed, {"test:0"})
                confirmed.clear()
                self.assertEqual(learning.record(self.hub, [dict(row, candidate="L4")], confirmed=confirmed), 0)
                self.assertEqual(confirmed, set())
                self.assertEqual(learning.record(self.hub, [row], confirmed=confirmed), 0)
                self.assertEqual(confirmed, {"test:0"})

    def test_failed_readback_does_not_confirm(self):
        confirmed = set()
        with mock.patch.object(learning, "load", return_value=[]):
            self.assertEqual(learning.record(self.hub, [self.row("a")], confirmed=confirmed), 0)
        self.assertEqual(confirmed, set())

    def test_concurrent_record_preserves_one_row(self):
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(4) as pool:
            counts = list(pool.map(lambda _: learning.record(self.hub, [self.row("a")]), range(8)))
        self.assertEqual(sum(counts), 1)
        self.assertEqual(len((self.hub / learning.LEDGER).read_bytes().splitlines()), 1)

    def test_aggregate_rebuilds_from_ledger_and_needs_samples(self):
        rows = [self.row(f"k{n}") for n in range(2)]
        agg = learning.aggregate(rows, "triage", NOW)
        self.assertEqual(fl.adjust(agg, 2, ["sender:鈴木"]), (2, ""))   # 2 件では効かせない
        rows += [self.row(f"k{n}") for n in range(2, 5)]
        agg = learning.aggregate(rows, "triage", NOW)
        level, why = fl.adjust(agg, 3, ["sender:鈴木"])
        self.assertEqual(level, 2)   # L1 に寄せる根拠があっても 1 段だけ
        self.assertIn("送信者 鈴木: 見送り 5回", why)
        self.assertEqual(fl.adjust(agg, 3, ["sender:佐藤"]), (3, ""))   # 関係ない特徴には効かない
        old = [self.row(f"o{n}", now=NOW - dt.timedelta(days=400)) for n in range(5)]
        learning.record(self.hub, old)
        self.assertEqual(learning.load(self.hub, NOW), [])   # 古すぎる行は集計しない

    def test_scope_isolates_scores_and_legacy_rows(self):
        old = self.row("old")
        for key in ("scope", "evidence"):
            old.pop(key)
        rows = [dict(self.row(f"k{n}"), scope="teams", evidence="human") for n in range(3)]
        learning.record(self.hub, [old] + rows)
        loaded = learning.load(self.hub, NOW)
        self.assertEqual(loaded[0]["scope"], "")
        self.assertEqual(learning.aggregate(loaded, "triage", NOW, scope="mail"), {})
        agg = learning.aggregate(loaded, "triage", NOW, scope="teams")
        self.assertEqual(agg["L1"]["sender:鈴木"]["n"], 3)
        self.assertEqual(fl.adjust(agg, 4, ["sender:鈴木"])[0], 3)

    def test_job_retries_count_as_one_execution_per_candidate(self):
        rows = [learning.feedback("tool_selection", learning.subject("job", "one", attempt=i),
                                  ["target:dev"], "cli/dev/a", outcome, now=NOW,
                                  key=f"tool:one:{i}:1", scope="dev", evidence="execution")
                for i, outcome in enumerate(("failure", "failure", "success", "unknown"), 1)]
        agg = learning.aggregate(rows, "tool_selection", NOW, scope="dev")
        stats = agg["cli/dev/a"]["target:dev"]
        self.assertEqual((stats["n"], stats["pos"], stats["neg"]), (1, 0.5, 0))
        self.assertEqual(learning.score(agg, "cli/dev/a", ["target:dev"]), (0, []))

    def test_rank_orders_candidates_and_explains(self):
        rows = [self.row(f"s{n}", "cli/dev/a", "success", feats=("target:dev",), op="", domain="tool_selection")
                for n in range(4)]
        rows += [self.row(f"f{n}", "cli/dev/b", "failure", feats=("target:dev",), op="", domain="tool_selection")
                 for n in range(3)]
        agg = learning.aggregate(rows, "tool_selection", NOW)
        ranked = learning.rank(agg, ["cli/dev/b", "cli/dev/a"], ["target:dev"])
        self.assertEqual([row["candidate"] for row in ranked], ["cli/dev/a", "cli/dev/b"])
        self.assertIn("振り先 dev: 成功 4回", learning.explain(ranked[0]["basis"], tools.OUTCOME_WORDS))
        self.assertEqual(learning.rank({}, ["x", "y"], [])[0]["candidate"], "x")   # 学習が無ければ元の順

    def test_learning_switches(self):
        config = self.hub / learning.CONFIG
        config.parent.mkdir(parents=True)
        self.assertTrue(learning.enabled(self.hub, "triage"))
        config.write_text(json.dumps({"event_triage": {"learning": False}}), encoding="utf-8")
        self.assertFalse(learning.enabled(self.hub, "triage"))
        self.assertTrue(learning.enabled(self.hub, "tool_selection"))
        config.write_text(json.dumps({"learning": False}), encoding="utf-8")
        self.assertFalse(learning.enabled(self.hub, "tool_selection"))
        config.write_text("[]", encoding="utf-8")
        self.assertTrue(learning.enabled(self.hub, "triage"))


class EventLearningTests(unittest.TestCase):
    """出来事の同期を通した学習・監査・定型（test_event_list の部品を使う）。"""
    setUp = base.EventListTests.setUp
    save_policy = base.EventListTests.save_policy
    def prepare(self, **options):
        base.EventListTests.prepare(self, **{"notes": "all", **options})

    post = base.EventListTests.post
    sync = base.EventListTests.sync
    events = base.EventListTests.events
    press = base.EventListTests.press
    at = base.EventListTests.at
    tune = base.EventListTests.tune

    def configure(self, **triage):
        config = fixtures.configure(self.ws, public=[self.inbox], me=["山田"])
        data = json.loads(config.read_text(encoding="utf-8"))
        config.write_text(json.dumps({**data, "event_triage": triage}, ensure_ascii=False), encoding="utf-8")

    def ledger(self):
        path = self.ws / learning.LEDGER
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    def fields(self, name):
        return next(ob.Note(p).fields for p in self.events() if ob.Note(p).fields["title"] == name)

    def path(self, name):
        return next(p for p in self.events() if ob.Note(p).fields["title"] == name)

    def dismissed_series(self, count):
        minute = 0
        for index in range(count):
            self.post(f"s{index}", f"t{index}", f"共有です {index}", author="鈴木", posted=self.at(-60 + index))
            minute += 1
            self.sync(NOW + dt.timedelta(minutes=minute))
            self.press(self.path(f"s{index}"), dismiss=True)
            minute += 1
            self.sync(NOW + dt.timedelta(minutes=minute))
        return minute

    def test_teams_dm_and_channel_have_separate_scopes(self):
        self.prepare()
        self.configure()
        self.post("room", "a", "共有", author="鈴木")
        dm = self.post("dm", "b", "共有", author="鈴木", channel="teams/chat/b")
        private = self.inbox.parent / "private"
        private.mkdir()
        dm.rename(private / dm.name)
        fixtures.post_file(private, "team.md", id="team", title="team", channel="teams/project", author="鈴木")
        fixtures.configure(self.ws, public=[self.inbox], private=[private])
        self.sync()
        for name in ("room", "dm", "team"):
            self.press(self.path(name), triage_fixed=fl.label(4))
        self.sync(NOW + dt.timedelta(minutes=1))
        rows = self.ledger()
        self.assertCountEqual([r["scope"] for r in rows], ["teams:dm", "teams:channel", "teams:private"])
        for scope in ("teams:dm", "teams:channel"):
            agg = learning.aggregate(rows, "triage", NOW, scope=scope)
            self.assertEqual(agg["L4"]["sender:鈴木"]["n"], 1)

    def test_operations_are_counted_once_and_move_one_level(self):
        self.prepare()
        self.configure()
        minute = self.dismissed_series(3)
        for extra in range(3):
            self.sync(NOW + dt.timedelta(minutes=minute + extra + 1))   # 毎分の同期で増えない
        rows = self.ledger()
        self.assertEqual([row["op"] for row in rows], ["dismiss"] * 3)
        self.assertEqual({row["corrected_to"] for row in rows}, {"L1"})
        self.assertTrue(all("sender:鈴木" in row["features"] for row in rows))
        self.assertFalse(any("共有です" in json.dumps(row, ensure_ascii=False) for row in rows))   # 本文は保存しない
        self.post("s9", "t9", "共有です 9", author="鈴木", posted=self.at(10))
        self.sync(NOW + dt.timedelta(minutes=minute + 10))
        fields = self.fields("s9")
        self.assertEqual((fields["triage"], fields["triage_by"]), ("L2 あとで", "未判定"))   # 未判定を学習で隠さない
        rule = {"strong": False, "clear": False, "level": 2, "score": 0, "reason": "中間"}
        agg = learning.aggregate(self.ledger(), "triage", NOW, scope="teams:channel")
        moved = fe.auto_level(rule, {"level": 2, "reason": "AI", "next": ""}, agg,
                              fl.features(source="teams", channel="", authors=["鈴木"], me=["山田"], kws=[], group="x"))
        self.assertEqual((moved["level"], moved["by"]), (1, "学習"))
        self.assertIn("見送り 3回", moved["reason"])
        self.configure(learning=True, auto_demote=True, enable_learning_apply=True)
        event_id, event = next((k, e) for k, e in fe.load(self.ws)["events"].items() if e["status"] == fe.OPEN)
        decision = event["triage_rule"]
        ob.save(self.ws / ft.LEDGER, {"judged": {event_id: {
            "pin": decision["version"], "input_digest": decision["input_digest"], "level": 2, "summary": "共有"}}})
        self.sync(NOW + dt.timedelta(minutes=minute + 10))
        fields = self.fields("s9")
        self.assertEqual((fields["triage"], fields["triage_by"], fields["triage_shadow_level"]), ("L2 あとで", "AI", "1"))
        self.assertIn("見送り 3回", fields["triage_shadow_reason"])
        self.assertNotIn("学習", fields["triage_reason"])
        self.post("s10", "t10", "山田さん、共有です", author="鈴木", posted=self.at(11))
        self.sync(NOW + dt.timedelta(minutes=minute + 11))
        self.assertEqual(self.fields("s10")["triage"], "L4 要判断")   # 強い信号は学習で下げない

    def test_floor_after_learning_and_model(self):
        rows = [fl.feedback(str(i), "v", ["sender:鈴木"], 2, "dismiss", 1, NOW) for i in range(3)]
        agg = learning.aggregate(rows, "triage", NOW)
        rule = prefilter("お願い、確認してください。成功しました")
        self.assertEqual(rule["level"], 2)
        for protected in (rule, prefilter("共有", conf={"watch_keywords": {"共有": 1}}),
                          dict(prefilter("共有"), incomplete=True)):
            for verdict in ({"level": 1}, {"level": 2}, None):
                self.assertGreaterEqual(fe.auto_level(protected, verdict, agg, ["sender:鈴木"])["level"], 2)
        self.assertEqual(fe.auto_level(dict(prefilter("共有"), level=1), None)["level"], 2)

    def test_subject_counts_once_and_latest_fix_wins(self):
        rows = [fl.feedback("one", str(i), ["sender:鈴木"], 2, op, 3, NOW)
                for i, op in enumerate(("propose", "pin", "fix"))]
        agg = learning.aggregate(rows, "triage", NOW)
        self.assertEqual(agg["L3"]["sender:鈴木"]["n"], 1)
        self.assertEqual(agg["L3"]["sender:鈴木"]["pos"], 1)
        self.assertEqual(agg["L2"]["sender:鈴木"]["neg"], 1)
        self.assertEqual(fl.adjust(agg, 2, ["sender:鈴木"]), (2, ""))
        self.prepare()
        self.configure(auto_demote=True, enable_learning_apply=True, learning=True)
        self.post("q", "t", "共有", author="鈴木", posted=self.at(-5))
        self.sync()
        for i, level in enumerate((0, 4, 0)):
            self.press(self.path("q"), triage_fixed=fl.label(level))
            for j in (1, 2):
                self.sync(NOW + dt.timedelta(minutes=2*i+j))
                self.assertEqual(self.fields("q")["triage"], fl.label(level))
        self.assertEqual([row["corrected_to"] for row in self.ledger()], ["L0", "L4", "L0"])
        agg = learning.aggregate(self.ledger(), "triage", NOW, scope="teams:channel")
        self.assertNotIn("L4", agg)
        self.assertEqual(agg["L0"]["sender:鈴木"]["n"], 1)

    def test_learning_off_is_respected(self):
        self.prepare()
        self.configure(learning=False)
        minute = self.dismissed_series(3)
        self.assertEqual(self.ledger(), [])
        self.post("s9", "t9", "共有です 9", author="鈴木", posted=self.at(10))
        self.sync(NOW + dt.timedelta(minutes=minute + 1))
        self.assertEqual((self.fields("s9")["triage"], self.fields("s9")["triage_by"]), ("L2 あとで", "未判定"))

        self.configure(learning=True)
        self.sync(NOW + dt.timedelta(minutes=minute + 2))
        self.assertEqual(len(self.ledger()), 3)
        with mock.patch.object(learning, "record") as record, mock.patch.object(fl, "feedback") as feedback:
            self.sync(NOW + dt.timedelta(minutes=minute + 3))
            record.assert_not_called()
            feedback.assert_not_called()

    def test_pin_and_fix_retry_and_then_skip_record(self):
        self.prepare()
        self.configure()
        self.post("q", "t", "資料", author="鈴木", posted=self.at(-5))
        self.sync()
        self.press(self.path("q"), pinned=True, triage_fixed="L3 要確認")
        with mock.patch.object(learning, "record", return_value=0):
            self.sync(NOW + dt.timedelta(minutes=1))
        self.sync(NOW + dt.timedelta(minutes=2))
        self.assertEqual([r["op"] for r in self.ledger()], ["pin", "fix"])
        with mock.patch.object(learning, "record") as record, mock.patch.object(fl, "feedback") as feedback:
            self.sync(NOW + dt.timedelta(minutes=3))
            record.assert_not_called()
            feedback.assert_not_called()

    def test_adoption_requires_fresh_request_age_and_independent_reviews(self):
        self.prepare()
        self.configure(audit_percent=100, enabled=True)
        others = list("efghijkm")   # 題が別の定型になるよう数字で区別しない
        for name in ("a", "b", "c", "d", *others):
            self.post(name, name, "成功しました", author="ボット")
        self.sync()
        self.press(self.path("a"), triage_fixed="L0", triage_adopt=True)
        self.sync(NOW + dt.timedelta(days=1))
        self.assertEqual(self.fields("c")["triage_rule_status"], "shadow")
        self.assertEqual(self.fields("a")["triage_adopt"], "false")
        self.press(self.path("a"), triage_fixed="L1", triage_adopt=True)
        self.sync(NOW + dt.timedelta(days=7))
        self.assertEqual(self.fields("c")["triage_confirmed"], "1")
        self.assertEqual(self.fields("c")["triage_level"], "2")
        for name in ("b", *others):
            self.press(self.path(name), triage_fixed="L0")
        self.sync(NOW + dt.timedelta(days=8))
        self.assertEqual(self.fields("c")["triage_confirmed"], "10")
        self.assertEqual(self.fields("c")["triage_rule_status"], "shadow")
        self.press(self.path("b"), triage_adopt=True)
        before = self.path("b").read_bytes()
        with base.goalie.locked(self.ws):
            fe.sync_internal(self.ws, base.goalie, self.base, ob.read(self.ws / ob.CONFIG), 0, NOW + dt.timedelta(days=9))
        self.assertEqual(self.path("b").read_bytes(), before)
        self.assertFalse(any(rule["status"] == "enabled" for rule in fe.load(self.ws)["rules"].values()))
        self.sync(NOW + dt.timedelta(days=9))
        self.assertEqual(self.fields("c")["triage_rule_status"], "enabled")
        self.assertEqual(self.fields("c")["triage_level"], "0")
        self.press(self.path("d"), triage_fixed="L4")
        self.press(self.path("c"), triage_adopt=True)
        later = NOW + dt.timedelta(days=10)
        self.sync(later)
        self.assertEqual(self.fields("c")["triage_rule_status"], "stopped")
        self.assertEqual(self.fields("c")["triage_severe"], "1")
        self.assertEqual(self.fields("c")["triage_level"], "2")
        queued = ft.candidates(self.ws, ft.load_ledger(self.ws), later, 10)
        row = next(r for r in queued if r["event"] == self.fields("c")["event_id"])
        ob.save(self.ws / ft.LEDGER, {"judged": {row["event"]: {
            "pin": row["pin"], "input_digest": row["input_digest"], "level": 0, "summary": "共有"}}})
        self.press(self.path("c"), triage_adopt=True)
        self.sync(later + dt.timedelta(days=8))
        self.assertEqual(self.fields("c")["triage_level"], "2")
        self.assertEqual(self.fields("c")["triage_rule_status"], "stopped")
        rule = fe.load(self.ws)["rules"][self.fields("c")["triage_rule"]]
        self.assertIn("severe", [r["op"] for r in rule["history"]])

    def test_enabled_learning_and_stop_preserve_higher_ai_verdict(self):
        self.prepare()
        self.configure(audit_percent=100)
        self.dismissed_series(3)
        others = list("defghijkm")   # 題が別の定型になるよう数字で区別しない
        for name in ("a", "b", "c", *others):
            self.post(name, name, "共有", author="鈴木")
        self.sync(NOW + dt.timedelta(hours=1))
        judged = {}
        for name in ("a", "b", "c", *others):
            eid = self.fields(name)["event_id"]
            decision = fe.load(self.ws)["events"][eid]["triage_rule"]
            judged[eid] = dict(pin=decision["version"], input_digest=decision["input_digest"],
                               level=4 if name == "c" else 2, summary="共有")
        ob.save(self.ws / ft.LEDGER, {"judged": judged})
        self.sync(NOW + dt.timedelta(hours=2))
        self.assertEqual(self.fields("b")["triage_level"], "2")
        self.assertEqual(self.fields("b")["triage_shadow_level"], "1")
        self.sync(NOW + dt.timedelta(days=7))
        self.press(self.path("a"), triage_fixed="L1", triage_adopt=True)
        for name in others:
            self.press(self.path(name), triage_fixed="L1")
        self.sync(NOW + dt.timedelta(days=8))
        self.assertEqual(self.fields("b")["triage_confirmed"], "10")
        self.assertEqual(self.fields("b")["triage_rule_status"], "enabled")
        self.assertEqual(self.fields("b")["triage_level"], "2")
        self.assertEqual(self.fields("b")["triage_shadow_level"], "1")
        adopted = self.fields("b")["triage_rule"]
        self.press(self.path("a"), triage_fixed="L3")
        self.sync(NOW + dt.timedelta(days=9))
        self.assertNotEqual(self.fields("b")["triage_rule"], adopted)
        self.assertEqual(self.fields("b")["triage_rule_status"], "shadow")
        self.assertEqual(self.fields("b")["triage_confirmed"], "0")
        self.assertEqual(fe.load(self.ws)["rules"][adopted]["status"], "stopped")
        self.assertEqual(self.fields("b")["triage_level"], "2")
        self.assertEqual(self.fields("c")["triage_level"], "4")

    def test_enabled_ai_low_stays_in_shadow(self):
        self.prepare()
        self.configure(audit_percent=100, learning=False)
        others = list("cdefghijk")   # 題が別の定型になるよう数字で区別しない
        for name in ("a", "b", *others):
            self.post(name, name, "共有", author="鈴木")
        self.sync()
        judged = {}
        for eid, event in fe.load(self.ws)["events"].items():
            decision = event["triage_rule"]
            judged[eid] = dict(pin=decision["version"], input_digest=decision["input_digest"],
                               level=0, summary="共有")
        ob.save(self.ws / ft.LEDGER, {"judged": judged})
        self.sync()
        for name in ("a", *others):
            self.press(self.path(name), triage_fixed="L0")
        self.sync(NOW + dt.timedelta(days=1))
        self.assertEqual(self.fields("b")["triage_confirmed"], "10")
        self.press(self.path("a"), triage_adopt=True)
        self.sync(NOW + dt.timedelta(days=7))
        fields = self.fields("b")
        self.assertEqual(fields["triage_rule_status"], "enabled")
        self.assertEqual(fields["triage_shadow_level"], "0")
        self.assertEqual(fields["triage_level"], "2")

    def test_missing_pin_expires_confirmation_even_without_note(self):
        self.low_series(12)
        for n in (0, *range(2, 11)):
            self.press(self.path(f"x{n}"), triage_fixed="L0")
        self.sync(NOW + dt.timedelta(days=1))
        self.press(self.path("x1"), triage_fixed="L0", triage_adopt=True)
        self.sync(NOW + dt.timedelta(days=7))
        # x1 の抽出は期限切れ。期限内に確認した 10 件だけが有効。
        self.assertEqual(self.fields("x11")["triage_confirmed"], "10")
        self.assertEqual(self.fields("x11")["triage_level"], "0")
        self.path("x0").rename(self.base / "pending.md")
        self.sync(NOW + dt.timedelta(days=8))
        self.assertEqual(self.fields("x11")["triage_confirmed"], "10")
        (self.inbox / "teams/general/x0.md").unlink()
        self.sync(NOW + dt.timedelta(days=8, seconds=1))
        self.assertFalse(any(ob.Note(p).fields["title"] == "x0" for p in self.events()))
        self.assertEqual(self.fields("x11")["triage_confirmed"], "9")
        self.assertEqual(self.fields("x11")["triage_rule_status"], "shadow")
        self.assertEqual(self.fields("x11")["triage_level"], "2")

    def low_series(self, count, **config):
        self.prepare()
        self.configure(audit_percent=100, learning=False, **config)
        for n in range(count):
            self.post(f"x{n}", f"x{n}", "成功しました", author="ボット")
        self.sync()

    def test_ten_l2_corrections_are_not_approvals(self):
        self.low_series(10)
        for n in range(10):
            self.press(self.path(f"x{n}"), triage_fixed="L2", triage_adopt=True)
        self.sync(NOW + dt.timedelta(days=7))
        fields = self.fields("x0")
        self.assertEqual(fields["triage_rule_status"], "shadow")
        self.assertEqual(fields["triage_confirmed"], "0")
        self.assertEqual(fields["triage_mismatch"], "10")
        self.assertEqual(fields["triage_reviewed"], "10")

    def test_channel_adoption_does_not_enable_dm(self):
        self.low_series(12)
        self.sync(NOW + dt.timedelta(days=7))
        dm = self.post("dm", "dm", "成功しました", author="ボット")
        private = self.inbox.parent / "private"
        private.mkdir()
        dm.rename(private / dm.name)
        fixtures.post_file(private, "team.md", id="team", title="team", channel="teams/project", author="鈴木")
        fixtures.configure(self.ws, public=[self.inbox], private=[private])
        for n in range(10):
            self.press(self.path(f"x{n}"), triage_fixed="L0", triage_adopt=n == 0)
        self.sync(NOW + dt.timedelta(days=7))
        self.assertEqual(self.fields("x11")["triage_rule_status"], "enabled")
        self.assertEqual(self.fields("dm")["triage_rule_status"], "shadow")
        self.assertEqual(self.fields("dm")["triage_level"], "2")
        self.press(self.path("dm"), triage_fixed="L3")
        self.sync(NOW + dt.timedelta(days=8))
        self.assertEqual(self.fields("dm")["triage_rule_status"], "stopped")
        self.assertEqual(self.fields("x11")["triage_rule_status"], "enabled")

    def test_stale_note_and_changed_input_cannot_confirm(self):
        self.low_series(13)
        old = self.fields("x0")
        self.configure(audit_percent=100, learning=False, model_version="v2")
        self.sync(NOW + dt.timedelta(days=1))
        self.press(self.path("x0"), triage_fixed="L0", triage_rule=old["triage_rule"],
                   triage_shadow_decision_id=old["triage_shadow_decision_id"])
        self.press(self.path("x1"), triage_fixed="L1", triage_shadow_decision_id="obsolete")
        self.press(self.path("x2"), triage_fixed="L0", triage_shadow_version="obsolete")
        self.sync(NOW + dt.timedelta(days=2))
        self.assertEqual(self.fields("x3")["triage_confirmed"], "0")
        self.sync(NOW + dt.timedelta(days=8))
        for n in range(3, 13):
            self.press(self.path(f"x{n}"), triage_fixed="L0", triage_adopt=n == 3)
        self.sync(NOW + dt.timedelta(days=8))
        self.assertEqual(self.fields("x3")["triage_rule_status"], "enabled")
        self.post("x3", "x3", "再度成功しました", author="ボット")
        self.sync(NOW + dt.timedelta(days=9))
        self.assertEqual(self.fields("x0")["triage_confirmed"], "9")
        self.assertEqual(self.fields("x0")["triage_rule_status"], "shadow")
        rule = fe.load(self.ws)["rules"][self.fields("x0")["triage_rule"]]
        self.assertIn("expired", [row["op"] for row in rule["history"]])

    def test_stale_fixed_is_not_learned_on_next_sync(self):
        self.prepare()
        self.configure(audit_percent=100)
        self.post("x", "x", "成功しました", author="ボット")
        self.sync()
        self.press(self.path("x"), triage_fixed="L0", triage_shadow_decision_id="old")
        self.sync(NOW + dt.timedelta(minutes=1))
        self.sync(NOW + dt.timedelta(minutes=2))
        self.assertEqual(self.ledger(), [])
        self.assertEqual(self.fields("x")["triage_confirmed"], "0")

    def test_custom_l2_threshold_and_zero_budget(self):
        # 閾値は設計値より厳しく（1 件で不採用に）はできる。確認は 11 件にして、L2 1 件後も 10 件残す。
        self.low_series(13, audit_l2_threshold=1)
        self.sync(NOW + dt.timedelta(days=7))
        for n in range(11):
            self.press(self.path(f"x{n}"), triage_fixed="L0", triage_adopt=n == 0)
        self.sync(NOW + dt.timedelta(days=7))
        self.assertEqual(self.fields("x12")["triage_rule_status"], "enabled")
        self.press(self.path("x1"), triage_fixed="L2")
        self.sync(NOW + dt.timedelta(days=8))
        self.assertEqual(self.fields("x12")["triage_confirmed"], "10")
        self.assertEqual(self.fields("x12")["triage_rule_status"], "shadow")
        # 抽出の有効期間内に L2 を L0 に戻すのは確認として数える
        self.press(self.path("x1"), triage_fixed="L0", triage_adopt=True)
        self.sync(NOW + dt.timedelta(days=9))
        self.assertEqual(self.fields("x12")["triage_confirmed"], "11")
        self.assertEqual(self.fields("x12")["triage_rule_status"], "enabled")
        self.configure(audit_percent=100, learning=False, audit_l2_threshold=1, audit_max_per_day=0)
        self.sync(NOW + dt.timedelta(days=10))
        self.assertEqual(self.fields("x12")["triage_rule_status"], "shadow")

    def test_two_recent_l2_even_with_enough_approvals(self):
        # 確認は 12 件。L2 2 件の後も下限の 10 件が残り、不採用の理由は L2 の数だけになる。
        self.low_series(14)
        self.sync(NOW + dt.timedelta(days=7))
        for n in range(12):
            self.press(self.path(f"x{n}"), triage_fixed="L0")
        self.press(self.path("x0"), triage_adopt=True)
        self.sync(NOW + dt.timedelta(days=7))
        for n, status in enumerate(("enabled", "shadow")):
            self.press(self.path(f"x{n}"), triage_fixed="L2")
            self.sync(NOW + dt.timedelta(days=8+n))
            self.assertEqual(self.fields("x13")["triage_rule_status"], status)
        self.assertEqual(self.fields("x13")["triage_confirmed"], "10")
        self.assertEqual(self.fields("x13")["triage_reviewed"], "12")
        self.press(self.path("x0"), triage_fixed="L1")
        self.sync(NOW + dt.timedelta(days=10))
        self.assertEqual(self.fields("x13")["triage_rule_status"], "shadow")
        self.press(self.path("x0"), triage_adopt=True)
        self.sync(NOW + dt.timedelta(days=11))
        self.assertEqual(self.fields("x13")["triage_rule_status"], "enabled")

    def test_loose_audit_settings_cannot_lower_the_adoption_gate(self):
        # 設定に確認 1 件・L2 閾値 10 を書いても、確認 10 件・7 日・本人採用が要り、L2 2 件で不採用。
        self.low_series(13, audit_min_confirmations=1, audit_l2_threshold=10)
        for n in range(9):
            self.press(self.path(f"x{n}"), triage_fixed="L0")
        self.sync(NOW + dt.timedelta(days=1))
        self.press(self.path("x0"), triage_adopt=True)
        self.sync(NOW + dt.timedelta(days=7))
        self.assertEqual(self.fields("x12")["triage_confirmed"], "9")
        self.assertEqual(self.fields("x12")["triage_rule_status"], "shadow")   # 9 件では採用しない
        for n in (9, 10, 11):
            self.press(self.path(f"x{n}"), triage_fixed="L0", triage_adopt=n == 9)
        self.sync(NOW + dt.timedelta(days=7, minutes=1))
        self.assertEqual(self.fields("x12")["triage_confirmed"], "12")
        self.assertEqual(self.fields("x12")["triage_rule_status"], "enabled")
        self.press(self.path("x0"), triage_fixed="L2")
        self.sync(NOW + dt.timedelta(days=8))
        self.assertEqual(self.fields("x12")["triage_rule_status"], "enabled")
        self.press(self.path("x1"), triage_fixed="L2")
        self.sync(NOW + dt.timedelta(days=9))
        self.assertEqual(self.fields("x12")["triage_confirmed"], "10")
        self.assertEqual(self.fields("x12")["triage_rule_status"], "shadow")   # 閾値 10 の設定でも L2 2 件で戻す

    def test_expired_sample_l2_reverted_to_low_is_not_an_approval(self):
        self.low_series(3)
        for name in ("x0", "x1"):
            self.press(self.path(name), triage_fixed="L2")
        self.sync(NOW + dt.timedelta(days=1))
        self.assertEqual(self.fields("x2")["triage_mismatch"], "2")
        # 期限内（抽出から 3 日）の戻しは確認として数える
        self.press(self.path("x1"), triage_fixed="L0")
        self.sync(NOW + dt.timedelta(days=3))
        self.assertEqual(self.fields("x2")["triage_confirmed"], "1")
        self.assertEqual(self.fields("x2")["triage_mismatch"], "1")
        # 抽出から 7 日を過ぎた戻しは承認にしない。L2 の記録も消さない
        self.press(self.path("x0"), triage_fixed="L0")
        self.sync(NOW + dt.timedelta(days=8))
        self.assertEqual(self.fields("x2")["triage_confirmed"], "1")
        self.assertEqual(self.fields("x2")["triage_mismatch"], "1")
        rule = fe.load(self.ws)["rules"][self.fields("x2")["triage_rule"]]
        self.assertIn(self.fields("x0")["event_id"], rule["mismatch"])
        self.assertNotIn(self.fields("x0")["event_id"], rule["confirmed"])
        # 期限切れでも L3 以上は重大として記録し、停止する
        self.press(self.path("x0"), triage_fixed="L3")
        self.sync(NOW + dt.timedelta(days=9))
        self.assertEqual(self.fields("x2")["triage_rule_status"], "stopped")
        self.assertEqual(self.fields("x2")["triage_severe"], "1")

    def test_minor_correction_retains_other_approvals_and_requires_readoption(self):
        self.low_series(13)
        self.sync(NOW + dt.timedelta(days=7))
        for n in range(10):
            self.press(self.path(f"x{n}"), triage_fixed="L1", triage_adopt=n < 2)
        self.sync(NOW + dt.timedelta(days=7))
        self.assertEqual(self.fields("x12")["triage_rule_status"], "enabled")
        self.press(self.path("x0"), triage_fixed="L2")
        self.sync(NOW + dt.timedelta(days=8))
        self.assertEqual(self.fields("x12")["triage_rule_status"], "shadow")
        self.assertEqual(self.fields("x12")["triage_confirmed"], "9")
        self.press(self.path("x10"), triage_fixed="L0")
        self.sync(NOW + dt.timedelta(days=9))
        self.assertEqual(self.fields("x12")["triage_confirmed"], "10")
        self.assertEqual(self.fields("x12")["triage_rule_status"], "shadow")

    def test_open_sample_does_not_spend_tomorrows_budget(self):
        self.low_series(2, audit_max_per_day=1)
        self.sync(NOW + dt.timedelta(days=1))
        for name in ("x0", "x1"):
            self.assertEqual(self.fields(name)["triage_audit"], "true")
        self.assertEqual(len(fe.load(self.ws)["audit"]["ids"]), 1)

    def test_disabling_audit_resets_adoption_even_after_restore(self):
        self.low_series(12)
        self.sync(NOW + dt.timedelta(days=7))
        for n in range(10):
            self.press(self.path(f"x{n}"), triage_fixed="L0", triage_adopt=n == 0)
        self.sync(NOW + dt.timedelta(days=7))
        self.assertEqual(self.fields("x11")["triage_rule_status"], "enabled")
        for day, percent in enumerate((0, 100), 8):
            self.configure(audit_percent=percent, learning=False)
            self.sync(NOW + dt.timedelta(days=day))
            self.assertEqual(self.fields("x11")["triage_rule_status"], "shadow")
            self.assertEqual(self.fields("x11")["triage_confirmed"], "0")

    def test_weekly_minimum_per_stratum_and_manual_stop(self):
        self.prepare()
        self.configure(audit_percent=0.001, audit_min_confirmations=1)
        for name, body in (("a", "成功しました"), ("b", "定例報告")):
            self.post(name, name, body, author="ボット")
        self.sync()
        for name in ("a", "b"):
            self.assertEqual(self.fields(name)["triage_audit"], "true")
            self.assertEqual(self.fields(name)["triage_extracted"], "1")
            self.assertEqual(self.fields(name)["triage_unreviewed"], "1")
        self.press(self.path("a"), triage_fixed="L0", triage_adopt=True)
        self.press(self.path("b"), triage_stop=True)
        self.sync(NOW + dt.timedelta(days=6))
        self.sync(NOW + dt.timedelta(days=8))
        self.assertEqual(self.fields("a")["triage_rule_status"], "shadow")
        self.assertEqual(self.fields("b")["triage_rule_status"], "stopped")

    def test_weekly_quota_priority_and_carry_across_monday(self):
        state = {"events": {}}
        conf = fl.settings({"audit_percent": 0.001, "audit_max_per_day": 1})
        pool = {}
        for n in range(21):
            eid = str(n)
            state["events"][eid] = {"triage_rule": {"stratum": "rule:teams"}}
            pool[eid] = (True, n != 19, n != 20, 1 if n == 20 else 3)
        event_audit.rule_for(state, "rule:teams", NOW)
        sunday = dt.date(2026, 12, 20)
        self.assertEqual(event_audit.sample(state, pool, sunday, conf), {"19"})
        self.assertEqual(state["strata"]["rule:teams"]["waiting"], ["20"])
        self.assertEqual(event_audit.sample(state, pool, sunday + dt.timedelta(days=1), conf), {"19", "20"})

    def test_severe_refix_stops_even_with_learning_disabled(self):
        self.prepare()
        self.configure(audit_percent=100, learning=False)
        self.post("a", "a", "成功しました", author="ボット")
        self.sync()
        self.press(self.path("a"), triage_fixed="L1")
        self.sync(NOW + dt.timedelta(minutes=1))
        self.press(self.path("a"), triage_fixed="L3")
        self.sync(NOW + dt.timedelta(minutes=2))
        self.assertEqual(self.fields("a")["triage_rule_status"], "stopped")
        self.assertEqual(self.fields("a")["triage_confirmed"], "0")
        self.assertEqual(self.ledger(), [])

    def test_audit_daily_budget_and_rotation(self):
        self.prepare()
        self.configure(audit_percent=100, audit_max_per_day=1)
        for n, body in enumerate(("成功しました", "担当の処理に成功しました")):
            self.post(f"q{n}", f"t{n}", body, author="ボット", posted=self.at(-10 + n))
        self.sync()
        self.assertEqual(self.ledger(), [])
        self.assertEqual(self.fields("q1")["triage_audit"], "true")
        self.assertEqual(fe.load(self.ws)["audit"]["pending"], 1)
        self.press(self.path("q1"), triage_fixed="L3 要確認")
        self.sync(NOW + dt.timedelta(minutes=1))
        self.assertEqual(self.fields("q0")["triage_audit"], "false")
        self.sync(NOW + dt.timedelta(days=1))
        self.assertEqual(self.fields("q0")["triage_audit"], "true")
        self.configure(audit_percent=100, audit_max_per_day=0)
        self.sync(NOW + dt.timedelta(days=1, minutes=1))
        self.assertEqual(self.fields("q0")["triage_audit"], "false")

    def test_broken_learning_ledger_does_not_stop_sync(self):
        self.prepare()
        self.configure()
        path = self.ws / learning.LEDGER
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\xff\xfe{broken\n")
        self.post("p", "t", "資料を共有します", author="鈴木", posted=self.at(-5))
        self.sync()
        self.assertEqual(self.fields("p")["triage"], "L2 あとで")

    def test_audit_sample_and_raising_it_is_a_strong_signal(self):
        self.prepare()
        self.configure(audit_percent=100)
        self.post("q", "t", "ビルドに成功しました", author="ボット", posted=self.at(-5))
        self.sync()
        fields = self.fields("q")
        self.assertEqual((fields["triage"], fields["triage_audit"]), ("L2 あとで", "true"))
        [event] = fe.load(self.ws)["events"].values()
        decision = event["triage_rule"]
        tag = f"low:bot+success@{fl.RULE_VERSION}-{decision['rule_digest']}.1:teams:channel"
        self.assertEqual(fields["triage_rule"], tag)
        self.assertEqual(fields["triage_audit_stratum"], tag)
        self.assertEqual(fields["triage_shadow_rule_id"], tag)
        self.assertEqual(fields["triage_shadow_level"], "0")
        for key in ("score", "reason", "decision_id"):
            self.assertEqual(fields["triage_shadow_" + key], str(decision[key]))
        self.assertTrue({"decision_id", "rule_id", "rule_version", "level", "score", "clear", "by", "reason"} <= decision.keys())
        self.press(self.path("q"), triage_fixed="L3 要確認")
        self.sync(NOW + dt.timedelta(minutes=1))
        self.sync(NOW + dt.timedelta(minutes=2))   # 監査の印が外れた後も「固定」として数え直さない
        [row] = self.ledger()
        self.assertEqual((row["scope"], row["evidence"], row["decision_id"]), ("teams:channel", "human", decision["decision_id"]))
        self.assertEqual((row["op"], row["weight"], row["candidate"], row["corrected_to"]), ("audit", 3, "L0", "L3"))
        fields = self.fields("q")
        self.assertEqual((fields["triage"], fields["triage_by"], fields["triage_audit"]), ("L3 要確認", "本人", "false"))

    def test_audit_is_off_at_zero_and_never_marks_higher_levels(self):
        self.prepare()
        self.configure(audit_percent=0)
        self.post("q", "t", "ビルドに成功しました", author="ボット", posted=self.at(-5))
        self.post("p", "t2", "資料を共有します", author="鈴木", posted=self.at(-4))
        self.sync()
        self.assertEqual(self.fields("q")["triage_audit"], "false")
        self.configure(audit_percent=100)
        self.sync(NOW + dt.timedelta(minutes=1))
        self.assertEqual(self.fields("p")["triage_audit"], "false")   # L2 以上は監査に出さない

    def test_template_group_is_shown_and_lowers_the_flood(self):
        self.prepare()
        self.configure()
        for index in range(3):
            self.post(f"b{index}", f"t{index}", f"ジョブ {100 + index} の結果を置きました", author="鈴木",
                      posted=self.at(-30 + index))
        self.sync()
        rows = [self.fields(f"b{index}") for index in range(3)]
        self.assertEqual(len({row["triage_group"] for row in rows}), 1)
        self.assertEqual({row["triage_group_count"] for row in rows}, {"3"})
        self.assertEqual({row["triage"] for row in rows}, {"L2 あとで"})   # 人の定型だけでは隠さず判定待ち
        self.assertTrue(all("同じ定型 3 件" in row["triage_reason"] for row in rows))
        state = fe.load(self.ws)
        self.assertTrue(all(not event["triage_rule"]["clear"] for event in state["events"].values()))

    def private_post(self, root, name, body, *, source="teams", folder="teams/general", **attrs):
        attrs.setdefault("author", "鈴木")
        return fixtures.post_file(root, f"{folder}/{name}.md", id=name, body=body, source=source, visibility="private",
                                  thread_id=name, title=name, status="open", **attrs)

    def test_template_counts_do_not_mix_shared_and_private(self):
        self.prepare()
        self.configure()
        private = self.inbox.parent / "private"
        # 共有 1 件と非共有 2 件が同じ定型（題・本文・送信者・場所が同じ）
        self.post("b0", "b0", "ジョブ 100 の結果を置きました", author="鈴木", posted=self.at(-30))
        for index in (1, 2):
            self.private_post(private, f"b{index}", f"ジョブ {100 + index} の結果を置きました",
                              posted_at=self.at(-30 + index))
        fixtures.configure(self.ws, public=[self.inbox], private=[private])
        self.sync()
        shared, *hidden = [self.fields(f"b{index}") for index in range(3)]
        self.assertEqual(shared["triage_group_count"], "1")
        self.assertEqual(shared["triage_group_7d"], "1")
        self.assertNotIn("同じ定型", shared["triage_reason"])
        self.assertEqual({row["triage_group_count"] for row in hidden}, {"2"})
        self.assertEqual(len({row["triage_group"] for row in hidden}), 1)
        self.assertNotEqual(shared["triage_group"], hidden[0]["triage_group"])
        queued = ft.candidates(self.ws, ft.load_ledger(self.ws), NOW, 10)
        self.assertEqual([row["event"] for row in queued], [shared["event_id"]])   # 非共有は渡さない
        self.assertNotIn("同じ定型", queued[0]["decision"]["reason"])
        # 逆向き: 共有が増えても非共有側の件数と判定は変わらない。台帳に残った古い鍵は次の同期で作り直す。
        for index in (3, 4):
            self.post(f"b{index}", f"b{index}", f"ジョブ {100 + index} の結果を置きました", author="鈴木",
                      posted=self.at(-20 + index))
        state = fe.load(self.ws)
        for event in state["events"].values():
            event["group"] = "stale"
        ob.save(fe.layout.at(self.ws, fe.STATE), state)
        self.sync(NOW + dt.timedelta(minutes=1))
        self.assertEqual({self.fields(f"b{index}")["triage_group_count"] for index in (0, 3, 4)}, {"3"})
        self.assertEqual({self.fields(f"b{index}")["triage_group_count"] for index in (1, 2)}, {"2"})
        self.assertTrue(all("同じ定型" not in self.fields(f"b{index}")["triage_reason"] for index in (1, 2)))
        self.assertNotIn("stale", {event.get("group") for event in fe.load(self.ws)["events"].values()})

    def test_mail_learning_and_rules_are_split_by_visibility(self):
        self.prepare()
        self.configure()
        private = self.inbox.parent / "private"
        fixtures.post_file(self.inbox, "mail/general/m1.md", id="m1", source="mail", body="資料を送ります",
                           author="部長", title="m1", thread_id="m1", status="open")
        self.private_post(private, "m2", "資料を送ります", source="mail", folder="mail/general", author="部長")
        fixtures.configure(self.ws, public=[self.inbox], private=[private])
        self.sync()
        shared, hidden = self.fields("m1"), self.fields("m2")
        self.assertTrue(shared["triage_rule"].endswith(":mail:public"), shared["triage_rule"])
        self.assertTrue(hidden["triage_rule"].endswith(":mail:private"), hidden["triage_rule"])
        for name in ("m1", "m2"):
            self.press(self.path(name), triage_fixed=fl.label(4))
        self.sync(NOW + dt.timedelta(minutes=1))
        rows = self.ledger()
        self.assertCountEqual([row["scope"] for row in rows], ["mail:public", "mail:private"])
        state = fe.load(self.ws)
        self.assertEqual({rule.split(":", 1)[0] for rule in state["rules"]}, {"middle"})
        self.assertEqual(len([tag for tag in state["rules"] if tag.endswith(":mail:public")]), 1)
        self.assertEqual(len([tag for tag in state["rules"] if tag.endswith(":mail:private")]), 1)

    def test_changing_me_returns_adopted_own_post_rule_to_shadow(self):
        self.prepare()
        self.configure(audit_percent=100, learning=False)
        for n in range(12):
            self.post(f"y{n}", f"y{n}", "設定を変えました", author="山田")
        self.post("p", "p", "資料を共有します", author="田中")
        self.sync()
        self.assertTrue(self.fields("y11")["triage_rule"].startswith("own-post@"))
        for n in range(10):
            self.press(self.path(f"y{n}"), triage_fixed="L0")
        self.sync(NOW + dt.timedelta(days=1))
        self.press(self.path("y0"), triage_adopt=True)
        self.sync(NOW + dt.timedelta(days=7))
        adopted = self.fields("y11")
        self.assertEqual((adopted["triage_rule_status"], adopted["triage_level"]), ("enabled", "0"))
        self.assertEqual(len(ft.candidates(self.ws, ft.load_ledger(self.ws), NOW + dt.timedelta(days=7), 10)), 1)
        # 本人の呼び名を変えると、同期前でも古い判定は判定に出さず、同期後は別の規則として影判定から
        fixtures.configure(self.ws, public=[self.inbox], me=[" 鈴木 "])
        self.assertEqual(ft.candidates(self.ws, ft.load_ledger(self.ws), NOW + dt.timedelta(days=7), 10), [])
        self.post("z", "z", "設定を変えました", author="鈴木")
        self.sync(NOW + dt.timedelta(days=8))
        moved = self.fields("z")
        self.assertTrue(moved["triage_rule"].startswith("own-post@"))
        self.assertNotEqual(moved["triage_rule"], adopted["triage_rule"])
        self.assertEqual((moved["triage_rule_status"], moved["triage_level"]), ("shadow", "2"))
        self.assertFalse(self.fields("y11")["triage_rule"].startswith("own-post@"))   # 前の本人の投稿はもう自分のものではない
        self.assertEqual(fe.load(self.ws)["rules"][adopted["triage_rule"]]["status"], "shadow")
        queued = ft.candidates(self.ws, ft.load_ledger(self.ws), NOW + dt.timedelta(days=8), 20)
        self.assertIn(self.fields("p")["event_id"], [row["event"] for row in queued])


class ToolSelectionTests(unittest.TestCase):
    setUp = vault_tests.VaultTests.setUp
    install = vault_tests.VaultTests.install
    save_policy = vault_tests.VaultTests.save_policy

    def catalog(self, *, machines=False):
        self.install()
        commands = dict(alpha=dict(level="auto", run=["alpha"]), beta=dict(level="auto", run=["beta"]),
                        gamma=dict(level="deny", run=["gamma"]))
        ob.save(self.sources / "policy.json", dict(commands={} if machines else commands))
        index = {}
        if machines:
            index["machines"] = []
            for name in commands:
                folder = self.sources / name
                folder.mkdir()
                (folder / "workflow.yaml").write_text(f"name: {name}", encoding="utf-8")
                index["machines"].append(dict(name=name, path=str(folder), qualified_name=f"dev/{name}"))
        tools.catalog(self.box, runner.load_targets(self.box)["targets"], index)
        ob.save(self.box / tools.LOCAL, dict(items=[dict(name=name, triggers=["月次報告"], permission=commands[name]["level"])
                                                    for name in ("alpha", "beta", "gamma")]))

    def verify(self, name, outcome_status, job, trigger="月次報告をまとめて"):
        [item] = [i for i in tools.entries(self.box) if i["name"] == name]
        directive = dict(item, required=True, dry_run=False, source="explicit", text=f"use: {name}",
                         trigger=trigger, shape="abc")
        meta = {"tool_directives": [directive], "attempt": 1, "target_name": "dev"}
        with mock.patch.object(runner, "own_mark", return_value=None):
            return tools.verify(self.box, job, meta, outcome_status, f"ツール: {name}", [])

    def test_keyword_extraction(self):
        words = tools.derived_keywords("請求書をスキャン。「売上の報告」 invoicePDF_export-job")
        self.assertTrue({"請求書", "スキャン", "売上の報告", "invoice", "pdf", "export", "job"} <= set(words))
        self.assertEqual(tools.derived_keywords("確認 処理 作成 対象 自動 設定 ため など"), [])
        self.assertEqual(tools.skill_description("---\nname: a\n---\n# 棚卸\n在庫一覧"), "# 棚卸\n在庫一覧")
        words = tools.derived_keywords("短語 短語 " + " ".join(f"token{i}" for i in range(20)))
        self.assertEqual((len(words), words[0]), (12, "短語"))
        unsafe = tools.derived_keywords("「改行\n文字」「危険\x00制御」「方向\u202e変更」" + "a" * 100)
        self.assertTrue(all(w.isprintable() and len(w) <= 40 for w in unsafe))

    def test_keyword_catalog_and_suggestions(self):
        self.catalog()
        path = self.sources / ".github/skills/sample/SKILL.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("---\nname: sample\ndescription: >-\n  請求書をスキャンする。\n---\n本文限定", encoding="utf-8")
        ob.save(self.sources / "policy.json", dict(commands=dict(
            alpha=dict(run=["alpha"], description="請求書を照合"), beta=dict(run=["beta"]))))
        tools.catalog(self.box, runner.load_targets(self.box)["targets"], {})
        items = {i["name"]: i for i in tools.entries(self.box)}
        self.assertIn("照合", items["alpha"]["derived_keywords"])
        self.assertEqual(items["beta"]["derived_keywords"], ["beta"])
        skill = items["sample"]
        self.assertEqual(set(skill["derived_keywords"]), {"請求書", "スキャン"})
        self.assertNotIn("請求書をスキャンする", (self.box / tools.CATALOG).read_text(encoding="utf-8"))
        request = "請求書をスキャン"
        self.assertEqual(tools.resolve(self.box, "dev", request), ([], "候補 use: sample"))
        self.assertEqual(tools.suggest(self.box, "dev", "請求書", [skill]), "")
        self.assertEqual(tools.suggest(self.box, "dev", request, [
            dict(skill, permission="deny"), dict(skill, targets=["other"])]), "")
        self.assertEqual(tools.suggest(self.box, "dev", request + " 月次報告", [skill, items["alpha"]]),
                         "候補 use: alpha")
        keep = dict(name="sample", derived_keywords=["請求書", "未登録"])
        ob.save(self.box / tools.LOCAL, dict(items=[keep]))
        filtered = next(i for i in tools.entries(self.box) if i["name"] == "sample")
        self.assertEqual(filtered["derived_keywords"], ["請求書"])
        ob.save(self.box / tools.LOCAL, dict(items=[dict(name="sample", derived_keywords=[])]))
        self.assertEqual(tools.resolve(self.box, "dev", request), ([], ""))

    def test_machine_keyword_feedback(self):
        self.catalog(machines=True)
        machine = dict(name="alpha", path=str(self.sources / "alpha"), qualified_name="dev/alpha",
                       title="月次報告", description="請求書を照合する")
        tools.catalog(self.box, runner.load_targets(self.box)["targets"], dict(machines=[machine]))
        item = next(i for i in tools.entries(self.box) if i["name"] == "alpha")
        self.assertNotIn("description", item)
        self.assertTrue({"月次報告", "請求書", "照合"} <= set(item["derived_keywords"]))
        self.assertEqual(item["permission"], "ask")
        self.assertIn("承認", tools.resolve(self.box, "dev", "use: alpha")[1])
        directives, _ = tools.resolve(self.box, "dev", "use: alpha\n請求書を照合して秘密文", approved=lambda _: True)
        for n, directive in enumerate([directives[0], dict(item, trigger="請求書を照合して秘密文")]):
            self.assertEqual(tools.learn(self.box, str(n), 1, 1, directive, "dev", "成功", NOW), 1)
        rows = learning.load(self.ws, NOW)
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertTrue({"kw:請求書", "kw:照合"} <= set(row["features"]))
            self.assertNotIn("秘密文", json.dumps(row, ensure_ascii=False))

    sync = vault_tests.VaultTests.sync

    def ready_machines(self):
        """承認不要（ready）の業務 alpha・beta。手登録トリガーは「月次報告」。"""
        self.install()
        ob.save(self.sources / "policy.json", dict(commands={}))
        machines = []
        for name in ("alpha", "beta"):
            folder = self.sources / name
            folder.mkdir()
            (folder / "workflow.yaml").write_text(f"name: {name}", encoding="utf-8")
            machines.append(dict(name=name, path=str(folder), status="ready", title="",
                                 description="請求書を照合する" if name == "alpha" else ""))
        with mock.patch.object(tools.routines, "catalog", return_value=machines):
            tools.catalog(self.box, runner.load_targets(self.box)["targets"], {})
        ob.save(self.box / tools.LOCAL, dict(items=[dict(name=n, triggers=["月次報告"]) for n in ("alpha", "beta")]))
        return {i["name"]: i for i in tools.entries(self.box)}

    def human_rows(self):
        return [r for r in learning.load(self.ws, dt.datetime.now().astimezone()) if r["evidence"] == "human"]

    def test_explicit_use_and_prefer_are_human_adoptions_once(self):
        items = self.ready_machines()
        self.assertEqual(items["alpha"]["permission"], "auto")
        directives, hint = tools.resolve(self.box, "dev", "use: alpha\nprefer: beta\n請求書を照合して 秘密の本文")
        self.assertEqual((len(directives), hint), (2, ""))
        runner.submit(self.box, "請求書を照合して 秘密の本文", to=str(self.sources), target_name="dev",
                      job_id="j-human", directives=directives)
        # 受付の再試行で同じ job をもう一度記録しても二重に数えない。
        self.assertEqual(tools.adopt(self.box, "j-human", directives, "dev", dt.datetime.now().astimezone()), 0)
        rows = self.human_rows()
        self.assertEqual([(r["candidate"], r["outcome"], r["op"], r["weight"], r["key"]) for r in rows], [
            (tools.candidate(items["alpha"]), "adopted", "use", 2, "tool:j-human:human:1"),
            (tools.candidate(items["beta"]), "adopted", "prefer", 1, "tool:j-human:human:2")])
        self.assertTrue({"kw:請求書", "kw:照合", "target:dev", "origin:explicit"} <= set(rows[0]["features"]))
        self.assertEqual(rows[0]["scope"], "dev")
        self.assertNotIn("秘密", json.dumps(rows, ensure_ascii=False))
        # 後から来た同じ job の実行結果（証拠なし）は、人の採用を上書きしない。
        tools.learn(self.box, "j-human", 1, 1, directives[0], "dev", "証拠なし", dt.datetime.now().astimezone())
        now = dt.datetime.now().astimezone()
        agg = learning.aggregate(learning.load(self.ws, now), "tool_selection", now, scope="dev")
        stats = agg[tools.candidate(items["alpha"])]["target:dev"]
        self.assertEqual((stats["neg"], stats["n"]), (0.0, 1))

    def test_suggestion_followed_or_overridden_by_explicit_use(self):
        items = self.ready_machines()
        ids = {name: tools.candidate(item) for name, item in items.items()}
        now = dt.datetime.now().astimezone()
        for job, name in (("j-same", "alpha"), ("j-other", "beta")):
            directives, _ = tools.resolve(self.box, "dev", f"use: {name}")
            directives[0].update(suggested="alpha", trigger="月次報告をまとめて")
            self.assertEqual(tools.adopt(self.box, job, directives, "dev", now), 1)
        same, other = self.human_rows()
        self.assertEqual((same["candidate"], same["outcome"], same["op"]), (ids["alpha"], "adopted", "adopt"))
        self.assertEqual((other["candidate"], other["outcome"], other["op"], other["corrected_to"]),
                         (ids["alpha"], "corrected", "fix", ids["beta"]))
        self.assertIn("trigger:月次報告", other["features"])
        self.assertNotIn("まとめて", json.dumps([same, other], ensure_ascii=False))
        agg = learning.aggregate(learning.load(self.ws, now), "tool_selection", now, scope="dev")
        self.assertGreater(agg[ids["beta"]]["trigger:月次報告"]["pos"], 0)
        self.assertGreater(agg[ids["alpha"]]["trigger:月次報告"]["neg"], 0)

    def test_ignored_suggestion_and_disabled_learning_record_nothing(self):
        items = self.ready_machines()
        now = dt.datetime.now().astimezone()
        _, hint = tools.resolve(self.box, "dev", "月次報告をまとめて")
        self.assertTrue(hint.startswith("候補 use: alpha"))
        self.assertEqual(tools.adopt(self.box, "j-none", [], "dev", now), 0)   # 提示を無視しただけ
        natural = dict(items["alpha"], required=True, dry_run=False, source="trial", text="x")
        self.assertEqual(tools.adopt(self.box, "j-bad", [natural], "dev", now), 0)
        config = self.ws / learning.CONFIG
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps({"learning": False}), encoding="utf-8")
        directives, _ = tools.resolve(self.box, "dev", "use: alpha")
        runner.submit(self.box, "x", to=str(self.sources), target_name="dev", directives=directives)
        self.assertEqual(learning.load(self.ws, now), [])

    def test_human_adoptions_do_not_change_suggestion_order(self):
        items = self.ready_machines()
        now = dt.datetime.now().astimezone()
        directives, _ = tools.resolve(self.box, "dev", "use: beta")
        for n in range(6):
            tools.adopt(self.box, f"j{n}", [dict(directives[0], suggested="alpha", trigger="月次報告")], "dev", now)
        self.assertEqual(len(self.human_rows()), 6)
        config = self.ws / learning.CONFIG
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps({"learning": True, "enable_learning_apply": True}), encoding="utf-8")
        hint = tools.resolve(self.box, "dev", "月次報告をまとめて")[1]
        self.assertTrue(hint.startswith("候補 use: alpha"), hint)   # 影のまま。目録順
        self.assertNotIn("根拠", hint)

    def test_vault_thread_links_suggestion_to_next_use(self):
        items = self.ready_machines()
        path = self.base / "threads/月次.md"
        ob.create(path, dict(note_type="goalie-thread", thread_id="th-learn", submit_seq=1), "### 人\n月次報告をまとめて")
        self.sync()
        first, = (self.box / "pending").glob("*.md")
        self.assertEqual(runner.claim_next(self.box), first.stem)
        runner.finish(self.box, first.stem, "ok", "まとめました")
        self.sync()
        raw = path.read_text(encoding="utf-8")
        self.assertIn("submit_seq: 1", raw)
        path.write_text(raw.replace("submit_seq: 1", "submit_seq: 2").rstrip() + "\n\n### 人\nuse: beta\n",
                        encoding="utf-8")
        self.sync()
        second = [p for p in (self.box / "pending").glob("*.md") if p.stem != first.stem]
        self.assertEqual(len(second), 1)
        self.assertIn("必須: beta", second[0].read_text(encoding="utf-8"))
        rows = self.human_rows()
        self.assertEqual([(r["outcome"], r["candidate"], r.get("corrected_to")) for r in rows],
                         [("corrected", tools.candidate(items["alpha"]), tools.candidate(items["beta"]))])

    def test_long_machine_name_survives_ledger_roundtrip(self):
        self.catalog(machines=True)
        item = dict(next(tools.entries(self.box)), qualified_name="dev/" + "長い名前" * 40)
        self.assertEqual(tools.learn(self.box, "long", 1, 1, item, "dev", "成功", NOW), 1)
        row, = learning.load(self.ws, NOW)
        self.assertEqual(row["qualified_name"], item["qualified_name"])
        self.assertLessEqual(len(row["candidate"]), 120)
        self.assertNotEqual(row["candidate"], tools.candidate(item, "other"))
        self.assertNotEqual(row["candidate"], tools.candidate(dict(item, qualified_name=item["qualified_name"] + "別")))

    def test_versioned_candidates_and_unknown_version(self):
        self.catalog(machines=True)
        item = next(i for i in tools.entries(self.box) if i["name"] == "alpha")
        old = dict(item, content_hash="old")
        new = dict(item, content_hash="new")
        for n in range(3):
            self.assertEqual(tools.learn(self.box, f"j{n}", 1, 1, old, "dev", "成功", NOW), 1)
        agg = learning.aggregate(learning.load(self.ws, NOW), "tool_selection", NOW, scope="dev")
        self.assertIn(tools.candidate(old), agg)
        self.assertNotIn(tools.candidate(new), agg)
        unknown = dict(item, content_hash=None, catalog_rev=None)
        self.assertIsNone(tools.candidate(unknown))
        self.assertEqual(learning.score(agg, tools.candidate(unknown), ["target:dev"]), (None, []))
        with mock.patch.object(tools, "entries", return_value=[unknown]):
            directives, hint = tools.resolve(self.box, "dev", "use: alpha")
            self.assertEqual(directives, [])
            self.assertIn("版を確認", hint)
        self.assertEqual(tools.learn(self.box, "missing", 1, 1, unknown, "dev", "成功", NOW), 0)
        self.assertFalse(tools.still_permitted(self.box, dict(target_name="dev", tool_directives=[unknown])))

    def test_partial_versions_are_neither_learned_nor_shown_in_rates(self):
        self.catalog()
        cli = next(i for i in tools.entries(self.box) if i["name"] == "alpha")
        legacy = dict(cli)
        del legacy["signature"]
        self.assertTrue(legacy["catalog_rev"])
        path = self.sources / ".github/skills/sample/SKILL.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("name: sample", encoding="utf-8")
        skills = []
        for code in ("old", "new"):
            path.with_name("work.py").write_text(code, encoding="utf-8")
            tools.catalog(self.box, runner.load_targets(self.box)["targets"], {})
            skills.append(next(i for i in tools.entries(self.box) if i["name"] == "sample"))
        self.assertEqual(skills[0]["content_hash"], skills[1]["content_hash"])
        self.assertTrue(skills[0]["content_hash"])
        for n, item in enumerate([cli, legacy, *skills]):
            with self.subTest(n=n):
                self.assertIsNone(tools.candidate(item))
                self.assertEqual(tools.learn(self.box, f"j{n}", 1, 1, item, "dev", "成功", NOW), 0)
                history = [dict(candidate=None, target="dev", outcome="成功")]
                with mock.patch.object(tools, "history", return_value=history):
                    hint = tools.suggest(self.box, "dev", "月次報告", [dict(item, triggers=["月次報告"])])
                self.assertEqual(hint, f"候補 use: {item['name']}")
        self.assertEqual(learning.load(self.ws, NOW), [])

    def test_catalog_tracks_definition_changes_before_execution(self):
        self.catalog()
        path = self.sources / ".github/skills/sample/SKILL.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("name: sample\nfirst", encoding="utf-8")
        targets = runner.load_targets(self.box)["targets"]
        tools.catalog(self.box, targets, {})
        directives, hint = tools.resolve(self.box, "dev", "use: sample")
        self.assertFalse(hint)
        meta = dict(target_name="dev", to=str(self.sources), tool_directives=directives)
        self.assertTrue(tools.still_permitted(self.box, meta))
        path.write_text("name: sample\nsecond", encoding="utf-8")
        self.assertFalse(tools.still_permitted(self.box, meta))
        tools.catalog(self.box, targets, {})
        current = next(i for i in tools.entries(self.box) if i["name"] == "sample")
        self.assertNotEqual(tools.execution_version(directives[0]), tools.execution_version(current))

    def test_machine_version_includes_files_beside_workflow(self):
        workflow = self.sources / "workflow.yaml"
        workflow.parent.mkdir(parents=True, exist_ok=True)
        workflow.write_text("name: sample", encoding="utf-8")
        item = dict(kind="statemachine", usage_ref=str(workflow))
        before = tools.content_hash(item)
        self.assertIsNotNone(before)
        (workflow.parent / "step.md").write_text("updated", encoding="utf-8")
        self.assertNotEqual(before, tools.content_hash(item))

    def test_suggest_filters_by_version_kind_and_target(self):
        self.catalog(machines=True)
        item = next(i for i in tools.entries(self.box) if i["name"] == "alpha")
        self.verify("alpha", "failed", "j")
        row, = tools.history(self.box)
        self.assertEqual(row["candidate"], tools.candidate(item))
        success = dict(row, outcome="成功")
        history = [row, dict(success, candidate=tools.candidate(dict(item, content_hash="old"))),
                   dict(success, candidate=tools.candidate(dict(item, kind="skill", content_hash="v"))),
                   dict(success, target="other"), dict(success, candidate=None)]
        with mock.patch.object(tools, "history", return_value=history):
            self.assertIn("直近 0/1", tools.suggest(self.box, "dev", "月次報告", [item]))
            unknown = dict(item, content_hash=None, catalog_rev=None)
            self.assertEqual(tools.suggest(self.box, "dev", "月次報告", [unknown]), "候補 use: alpha")

    def test_trigger_order_ignores_learning_even_when_enabled(self):
        self.catalog(machines=True)
        ids = {i["name"]: tools.candidate(i) for i in tools.entries(self.box)}
        self.assertTrue(tools.resolve(self.box, "dev", "月次報告をまとめて")[1].startswith("候補 use: alpha"))
        for n in range(3):
            self.verify("alpha", "failed", f"ja{n}")
            self.verify("beta", "ok", f"jb{n}")   # 観測の証拠が無いので「証拠なし」（負）
        rows = learning.load(self.ws, dt.datetime.now().astimezone())
        self.assertEqual({row["outcome"] for row in rows}, {"failure", "no_evidence"})
        self.assertTrue(all("trigger:月次報告" in row["features"] for row in rows))
        self.assertFalse(any("まとめて" in json.dumps(row, ensure_ascii=False) for row in rows))   # 依頼文は保存しない
        for n in range(4):
            path = self.ws / learning.LEDGER
            with path.open("a", encoding="utf-8") as stream:   # beta の成功を 4 回（証拠つきの成功と同じ行）
                stream.write(json.dumps(learning.feedback(
                    "tool_selection", learning.subject("job", f"ok{n}", attempt=1),
                    ["target:dev", "trigger:月次報告"], ids["beta"], "success", key=f"tool:ok{n}:1:1", scope="dev", evidence="execution",
                    now=dt.datetime.now().astimezone()), ensure_ascii=False) + "\n")
        items, hint = tools.resolve(self.box, "dev", "月次報告をまとめて")
        self.assertEqual(items, [])   # 候補は表示だけで、指示に格上げしない
        now = dt.datetime.now().astimezone()
        agg = learning.aggregate(learning.load(self.ws, now), "tool_selection", now, scope="dev")
        ranked = learning.rank(agg, [ids["alpha"], ids["beta"]], ["trigger:月次報告"])
        self.assertEqual(ranked[0]["candidate"], ids["beta"])
        config = self.ws / ".goalie/config/goalie.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps({"learning": True, "enable_learning_apply": True,
                                      "event_triage": {"learning": True, "auto_demote": True}}))
        self.assertEqual(tools.resolve(self.box, "dev", "月次報告をまとめて")[1], hint)
        self.assertTrue(hint.startswith("候補 use: alpha"), hint)
        self.assertNotIn("根拠", hint)
        self.assertIn("ほかに beta", hint)
        self.assertNotIn("gamma", hint)   # deny は学習があっても出さない
        self.assertIn("禁止", tools.resolve(self.box, "dev", "use: gamma")[1])

    def test_outcomes_are_recorded_once_per_job_attempt(self):
        self.catalog(machines=True)
        self.verify("alpha", "ok", "j1")
        self.verify("alpha", "ok", "j1")
        rows = learning.load(self.ws, dt.datetime.now().astimezone())
        self.assertEqual([row["key"] for row in rows], ["tool:j1:1:1"])
        self.assertEqual(len(list(tools.history(self.box))), 1)   # 既存の成否台帳も 1 行のまま
        self.assertEqual((rows[0]["scope"], rows[0]["evidence"]), ("dev", "execution"))
        self.assertEqual(rows[0]["candidate"], tools.candidate(next(i for i in tools.entries(self.box) if i["name"] == "alpha")))
        self.assertEqual(rows[0]["subject"], {"type": "job", "id": "j1", "attempt": 1})

    def test_trial_runs_are_recorded_but_not_counted(self):
        self.catalog(machines=True)
        [item] = [i for i in tools.entries(self.box) if i["name"] == "alpha"]
        directive = dict(item, required=False, dry_run=True, source="explicit", text="use: alpha（試運転）")
        with mock.patch.object(runner, "own_mark", return_value=None):
            tools.verify(self.box, "jt", {"tool_directives": [directive], "attempt": 1, "target_name": "dev"}, "ok", "", [])
        [row] = learning.load(self.ws, dt.datetime.now().astimezone())
        self.assertEqual(row["outcome"], "trial")
        self.assertEqual(learning.aggregate([row], "tool_selection", dt.datetime.now().astimezone(), scope="dev"), {})


class AssetTests(unittest.TestCase):
    def test_modules_are_distributed(self):
        for name in ("learning.py", "event_levels.py", "event_audit.py"):
            self.assertIn(name, system_setup.GOALIE_MODULES)
            self.assertTrue((HERE / name).is_file())

    def test_wizard_default_and_kept_keywords(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        hub = Path(tmp.name)
        text = system_setup.render_goalie_config(hub, hub / "sync", hub / "art", post_proposals="on")
        triage = json.loads(text)["event_triage"]
        self.assertEqual(triage, {"max_per_day": 200, "watch_keywords": [], "mute_keywords": [], "watch_senders": [],
                                  "mute_senders": [], "audit_percent": 2, "audit_max_per_day": 20})
        kept = json.loads(system_setup.render_goalie_config(
            hub, hub / "sync", hub / "art", post_proposals="on", previous_triage={"mute_keywords": ["定期"], "learning": False}))
        self.assertEqual((kept["event_triage"]["mute_keywords"], kept["event_triage"]["learning"]), (["定期"], False))

    def test_events_base_and_panel_use_five_levels(self):
        events = yaml.safe_load((HERE / "setup_assets/obsidian-agent/events.base").read_text(encoding="utf-8"))
        views = {view["name"]: view for view in events["views"]}
        for name in ("出来事（L4 要判断）", "出来事（L3 要確認）", "出来事（L2 あとで）", "出来事（L1・L0）", "出来事（監査）",
                     "出来事（定型）", "出来事", "すべて"):
            self.assertIn(name, views)
        level = events["formulas"]["level"]
        for label in fl.LEVELS.values():
            if not label.startswith("L2"):
                self.assertIn(f'"{label}"', level)   # L2 は既定（未判定・空も L2）
        self.assertIn("formula.level >= 2", json.dumps(views["出来事"]["filters"], ensure_ascii=False))   # 通常一覧から L1・L0 を外す
        self.assertIn("triage_audit == true", json.dumps(views["出来事（監査）"]["filters"], ensure_ascii=False))
        self.assertTrue({"triage_rule", "triage_audit_stratum", "triage_adopt", "triage_stop"} <= set(views["出来事（監査）"]["order"]))
        self.assertEqual(views["出来事（定型）"]["groupBy"]["property"], "triage_group")
        self.assertNotIn("category", json.dumps(views["すべて"]["filters"], ensure_ascii=False))   # すべてでは見える
        for label in fl.FIXED_OPTIONS:
            self.assertIn(f"option({label})", fe.PANEL)
        self.assertIn("triage_reason", fe.PANEL)


if __name__ == "__main__":
    unittest.main()
