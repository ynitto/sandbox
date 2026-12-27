"""goalie run（薄い起動係）と、Vault に書くのは vault 段だけという決まりを確かめる。Dagu・Obsidian は使わない。"""
import contextlib
import datetime as dt
import io
import json
import unittest
from pathlib import Path
from unittest.mock import patch

import test_discovery_workspace as workspace
import feed_switch
import goalie
import layout
import obsidian_frontend as ob
import runner
import stages


class RunTests(unittest.TestCase):
    setUp = workspace.WorkspaceDiscoveryTests.setUp
    save_policy = workspace.WorkspaceDiscoveryTests.save_policy
    queue = workspace.WorkspaceDiscoveryTests.queue

    def install(self):
        vault = self.root / "Vault"
        vault.mkdir()
        self.base = vault / "agent"
        ob.install(self.ws, vault)
        self.box = self.ws / runner.BOX_NAME
        runner.save_targets(self.box, dict(default="dev", targets={"dev": {"dir": str(self.sources)}}))
        self.outbox = self.root / "outbox"
        self.outbox.mkdir()
        self.inbox = self.root / "proposal-inbox"
        self.inbox.mkdir()

    def run_goalie(self, *extra):
        stderr = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(stderr):
            code = goalie.main(["run", "--dir", str(self.ws), "--outbox", str(self.outbox),
                                "--proposal-inbox", str(self.inbox), "--settle-sec", "0", *extra])
        return code, stderr.getvalue()

    def test_stages_run_in_fixed_order_and_are_recorded(self):
        self.install()
        calls = []
        real = goalie.main

        def spy(argv):
            calls.append(" ".join(argv[:2]))
            return real(argv)

        with patch.object(goalie, "main", side_effect=spy):
            stderr = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(stderr):
                code = stages.run(self.ws, goalie.build_parser().parse_args(
                    ["run", "--dir", str(self.ws), "--outbox", str(self.outbox),
                     "--proposal-inbox", str(self.inbox), "--settle-sec", "0"]), goalie)
        self.assertEqual(code, 0, stderr.getvalue())
        self.assertEqual(calls, ["vault import", "system derivatives", "proposal import-decisions", "proposal export",
                                 "work cycle", "job route-sync", "job detect-stuck", "vault export"])
        data = json.loads((self.ws / stages.SCHEDULE).read_text(encoding="utf-8"))
        self.assertEqual(list(data["stages"]), ["vault-import", "derivatives", "proposals", "cycle", "jobs",
                                                "vault-export"])
        for row in data["stages"].values():
            self.assertEqual((row["state"], row["failures"]), ("成功", 0))

    def test_one_failing_stage_does_not_stop_the_rest(self):
        self.install()
        real = goalie.main

        def broken(argv):
            if argv[:2] == ["work", "cycle"]:
                raise RuntimeError("壊れた")
            return real(argv)

        with patch.object(goalie, "main", side_effect=broken):
            stderr = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(stderr):
                code = stages.run(self.ws, goalie.build_parser().parse_args(
                    ["run", "--dir", str(self.ws), "--outbox", str(self.outbox), "--settle-sec", "0"]), goalie)
        self.assertEqual(code, 1)
        data = json.loads((self.ws / stages.SCHEDULE).read_text(encoding="utf-8"))
        self.assertEqual(data["stages"]["cycle"]["state"], "失敗")
        self.assertEqual(data["stages"]["cycle"]["failures"], 1)
        self.assertEqual(data["stages"]["vault-export"]["state"], "成功")
        self.assertIn("run: cycle 失敗", stderr.getvalue())

    def test_without_vault_the_vault_stages_have_nothing_to_do(self):
        self.outbox = self.root / "outbox"
        self.outbox.mkdir()
        self.inbox = self.root / "proposal-inbox"
        self.inbox.mkdir()
        code, stderr = self.run_goalie()
        self.assertEqual(code, 0, stderr)
        data = json.loads((self.ws / stages.SCHEDULE).read_text(encoding="utf-8"))
        self.assertEqual(data["stages"]["vault-import"]["state"], "対象なし")
        self.assertEqual(data["stages"]["vault-export"]["state"], "対象なし")

    def test_new_proposal_gets_a_note_and_teams_link_in_one_run(self):
        self.install()
        self.queue(status="pending")
        code, stderr = self.run_goalie()
        self.assertEqual(code, 0, stderr)
        self.assertEqual(len(list((self.base / "ideas").glob("*.md"))), 1)
        exported = ob.read(self.outbox / "p1.proposal.json")
        self.assertIn("obsidian://open?", exported["note"]["uri"])

    def test_proposals_export_alone_does_not_write_the_vault(self):
        self.install()
        self.queue(status="pending")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(goalie.main(["proposal", "export", "--dir", str(self.ws),
                                          "--outbox", str(self.outbox)]), 0)
        self.assertEqual(list((self.base / "ideas").glob("*.md")), [])

    def test_feed_link_reserves_and_vault_export_writes_the_note(self):
        self.install()
        note = ob.feed_link(self.ws, "n1", "通知", "受け箱で依頼が滞留しています")
        self.assertIn("obsidian://open?", note["uri"])
        path = self.base.parent / note["path"]
        self.assertFalse(path.exists(), "jobs 段は Vault に書かない")
        # 同じ通知を何度予約しても、場所は変わらない。
        self.assertEqual(ob.feed_link(self.ws, "n1", "通知", "受け箱で依頼が滞留しています"), note)
        ob.export_notes(self.ws, goalie, 0)
        self.assertTrue(path.exists())
        text = path.read_text(encoding="utf-8")
        self.assertIn("受け箱で依頼が滞留しています", text)
        # 二度目の export は同じノートを作り直さない。
        before = path.stat().st_mtime_ns
        ob.export_notes(self.ws, goalie, 0)
        self.assertEqual(path.stat().st_mtime_ns, before)
        self.assertNotIn("pending", ob.read(ob.feed_ledger(self.ws, "n1")))



class DecideTests(unittest.TestCase):
    limits = stages.DEFAULT_LIMITS
    tz = dt.timezone(dt.timedelta(hours=9))

    def at(self, hour, minute=0, day=20):
        return dt.datetime(2026, 12, day, hour, minute, tzinfo=self.tz)

    def test_every_minutes(self):
        rule = {"every_min": 5}
        self.assertTrue(stages.decide(rule, {}, self.at(9), self.limits)[0])
        row = {"ended_at": self.at(9).isoformat()}
        self.assertFalse(stages.decide(rule, row, self.at(9, 4), self.limits)[0])
        self.assertTrue(stages.decide(rule, row, self.at(9, 5), self.limits)[0])

    def test_every_minutes_after_clock_rollback(self):
        row = {"ended_at": self.at(10).isoformat()}
        self.assertTrue(stages.decide({"every_min": 15}, row, self.at(9), self.limits)[0])
        row["ended_at"] = self.at(9).isoformat()
        self.assertFalse(stages.decide({"every_min": 15}, row, self.at(9, 1), self.limits)[0])

    def test_interval_is_kept_within_limits(self):
        row = {"ended_at": self.at(9).isoformat()}
        due, _, next_at, _ = stages.decide({"every_min": 0}, row, self.at(9), {"min_interval_min": 3,
                                                                                 "max_interval_min": 60})
        self.assertFalse(due)
        self.assertEqual(next_at, self.at(9, 3).isoformat(timespec="seconds"))
        self.assertTrue(stages.decide({"every_min": 9999}, row, self.at(10), {"min_interval_min": 1,
                                                                                "max_interval_min": 60})[0])

    def test_daily_runs_once_within_grace_and_never_replays_past_days(self):
        rule = {"at": "08:00", "grace_hours": 6}
        self.assertFalse(stages.decide(rule, {}, self.at(7, 59), self.limits)[0])
        due, slot, _, _ = stages.decide(rule, {}, self.at(13), self.limits)
        self.assertEqual((due, slot), (True, "2026-12-20"))
        self.assertFalse(stages.decide(rule, {"last_success_slot": "2026-12-20"}, self.at(13), self.limits)[0])
        due, _, _, reason = stages.decide(rule, {"last_success_slot": "2026-12-19"}, self.at(15), self.limits)
        self.assertFalse(due)
        self.assertIn("飛ばした", reason)
        tired = {"attempt_slot": "2026-12-20", "attempts": stages.DAILY_ATTEMPTS}
        self.assertFalse(stages.decide(rule, tired, self.at(9), self.limits)[0])

    harvest = {"at": ["06:00", "13:00", "20:00"], "grace_hours": 6}

    def test_several_times_run_once_per_slot(self):
        due, slot, next_at, reason = stages.decide(self.harvest, {}, self.at(6, 10), self.limits)
        self.assertEqual((due, slot), (True, "2026-12-20T06:00"))
        self.assertEqual(next_at, self.at(13).isoformat(timespec="seconds"))
        self.assertIn("06:00・13:00・20:00", reason)
        # 成功済みの枠は回さず、次の枠で 1 回。
        done = {"last_success_slot": "2026-12-20T06:00"}
        due, _, next_at, _ = stages.decide(self.harvest, done, self.at(9), self.limits)
        self.assertFalse(due)
        self.assertEqual(next_at, self.at(13).isoformat(timespec="seconds"))
        self.assertEqual(stages.decide(self.harvest, done, self.at(13, 1), self.limits)[:2], (True, "2026-12-20T13:00"))

    def test_several_times_skip_slots_past_grace(self):
        # 6 時の枠は 12 時まで有効。12:30 は猶予切れで、13 時を待つ。
        self.assertTrue(stages.decide(self.harvest, {}, self.at(12), self.limits)[0])
        due, _, next_at, reason = stages.decide(self.harvest, {}, self.at(12, 30), self.limits)
        self.assertFalse(due)
        self.assertEqual(next_at, self.at(13).isoformat(timespec="seconds"))
        self.assertIn("飛ばした", reason)

    def test_several_times_cross_midnight(self):
        # 20 時の枠は猶予 6 時間なら翌 2 時まで。日付をまたいでも前日の 20 時の枠として 1 回だけ。
        due, slot, next_at, _ = stages.decide(self.harvest, {}, self.at(1, day=21), self.limits)
        self.assertEqual((due, slot), (True, "2026-12-20T20:00"))
        self.assertEqual(next_at, self.at(6, day=21).isoformat(timespec="seconds"))
        self.assertFalse(stages.decide(self.harvest, {"last_success_slot": "2026-12-20T20:00"},
                                       self.at(1, 30, day=21), self.limits)[0])
        self.assertFalse(stages.decide(self.harvest, {}, self.at(2, 1, day=21), self.limits)[0])

    def test_several_times_never_replay_missed_slots(self):
        # 6 時を逃して 13:30 に起きたら、13 時の枠を 1 回だけ。済めば 6 時の枠をあとから回さない。
        last = {"last_success_slot": "2026-12-19T20:00"}
        due, slot, _, _ = stages.decide(self.harvest, last, self.at(13, 30), self.limits)
        self.assertEqual((due, slot), (True, "2026-12-20T13:00"))
        done = {"last_success_slot": "2026-12-20T13:00"}
        for hour in (14, 18, 19):
            self.assertFalse(stages.decide(self.harvest, done, self.at(hour, 59), self.limits)[0], hour)

    def test_several_times_count_failures_per_slot(self):
        tired = {"attempt_slot": "2026-12-20T06:00", "attempts": stages.DAILY_ATTEMPTS}
        due, _, _, reason = stages.decide(self.harvest, tired, self.at(7), self.limits)
        self.assertFalse(due)
        self.assertIn("失敗", reason)
        # 次の枠では数え直す。
        self.assertEqual(stages.decide(self.harvest, tired, self.at(13), self.limits)[:2], (True, "2026-12-20T13:00"))

    def test_single_time_in_a_list_keeps_the_date_slot(self):
        self.assertEqual(stages.decide({"at": ["08:00"]}, {}, self.at(9), self.limits)[:2], (True, "2026-12-20"))

    def test_bad_rules_raise_value_error(self):
        bad = [{"at": []}, {"at": ["06:00", "24:00"]}, {"at": "6:60"}, {"at": "0800"}, {"at": 8},
               {"at": ["06:00", None]}, {"at": "ab:cd"}, {"at": "06:00:00"}, {"at": "-1:00"},
               {"every_min": "5"}, {"every_min": True}, {"every_min": None},
               {"at": "06:00", "grace_hours": "6"}, {"at": "06:00", "grace_hours": -1}, "06:00", ["06:00"]]
        for rule in bad:
            with self.subTest(rule=rule):
                with self.assertRaises(ValueError) as caught:
                    stages.decide(rule, {}, self.at(9), self.limits)
                self.assertIn("番の規則", str(caught.exception))
        with self.assertRaisesRegex(ValueError, "番の規則 at が不正です: '24:00'"):
            stages.decide({"at": ["06:00", "24:00"]}, {}, self.at(9), self.limits)
        # 境界の正しい時刻は通る。
        for at in ("0:00", "00:00", "23:59", "6:05"):
            with self.subTest(at=at):
                stages.decide({"at": at}, {}, self.at(9), self.limits)

    def test_old_single_time_ledger_does_not_replay_earlier_slots(self):
        # 旧 8 時の規則で 08:04 に成功した台帳を、6・13・20 時の規則へ変えた直後の 10 時。6 時の枠は済んだ扱い。
        row = {"last_success_slot": "2026-12-20", "last_success_at": self.at(8, 4).isoformat()}
        due, slot, next_at, reason = stages.decide(self.harvest, row, self.at(10), self.limits)
        self.assertFalse(due)
        self.assertEqual(slot, "")
        self.assertEqual(next_at, self.at(13).isoformat(timespec="seconds"))
        self.assertIn("済んだ", reason)
        self.assertEqual(stages.decide(self.harvest, row, self.at(13, 1), self.limits)[:2], (True, "2026-12-20T13:00"))
        # last_success_at が無い旧台帳は、その日の終わりまで済んだとみなす（その日の枠は回さず、翌日から）。
        dated = {"last_success_slot": "2026-12-20"}
        self.assertFalse(stages.decide(self.harvest, dated, self.at(13, 1), self.limits)[0])
        self.assertFalse(stages.decide(self.harvest, dated, self.at(20, 1), self.limits)[0])
        self.assertEqual(stages.decide(self.harvest, dated, self.at(6, 1, day=21), self.limits)[:2],
                         (True, "2026-12-21T06:00"))
        # 日付より前の last_success_at（記録の不整合）は使わず、その日の終わりを水位にする。
        odd = {"last_success_slot": "2026-12-20", "last_success_at": self.at(8, day=19).isoformat()}
        self.assertFalse(stages.decide(self.harvest, odd, self.at(13, 1), self.limits)[0])

    def test_clock_moved_back_does_not_replay_earlier_slots(self):
        done = {"last_success_slot": "2026-12-20T13:00"}
        due, _, next_at, reason = stages.decide(self.harvest, done, self.at(10), self.limits)
        self.assertFalse(due)
        self.assertEqual(next_at, self.at(13).isoformat(timespec="seconds"))
        self.assertIn("済んだ", reason)
        # 単一時刻でも、時刻の枠の水位より前の日付の枠は回さない。
        self.assertFalse(stages.decide({"at": "08:00"}, done, self.at(9), self.limits)[0])

    def test_watermark_compares_in_local_wall_time(self):
        # 別の時差で記録された last_success_at も now の地方時に直して比べる（08:04 JST = 前日 23:04 UTC）。
        utc = self.at(8, 4).astimezone(dt.timezone.utc)
        row = {"last_success_slot": "2026-12-20", "last_success_at": utc.isoformat()}
        self.assertFalse(stages.decide(self.harvest, row, self.at(10), self.limits)[0])


class SlowStageTests(unittest.TestCase):
    setUp = workspace.WorkspaceDiscoveryTests.setUp
    save_policy = workspace.WorkspaceDiscoveryTests.save_policy

    def configure(self, **config):
        # 各段の単独動作を検証するため、独立した日次の整理は除く。
        config.setdefault("knowledge_curate", {"enabled": False})
        path = self.ws / stages.CONFIG
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")

    def feed(self, on=True, **extra):
        """obsidian.json の feed.events（出来事の一覧）。振り分けとまとめの実効はこれと goalie.json で決まる。"""
        path = layout.place(self.ws, "obsidian.json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"feed": {"events": on}, **extra}), encoding="utf-8")

    def quiet(self, fn, *args):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return fn(*args)

    def configured_stages(self, hub, config, now=None):
        # 常設の監査段を確認してから、各段の単独動作を検証する。
        specs = stages.slow_stages(hub, config, now)
        audit, = [spec for spec in specs if spec[0] == "knowledge_curate_audit"]
        self.assertEqual(audit[2], [["goalie", "knowledge", "audit", "--dir", str(hub)]])
        return [spec for spec in specs if spec != audit]

    def test_audit_interval_caps_global_minimum(self):
        now = dt.datetime.now().astimezone()
        explore, audit = stages.slow_stages(self.ws, {})
        row = {"ended_at": now.isoformat()}
        for minutes, expected in ((14, [False, False]), (15, [False, True]), (59, [False, True]), (60, [True, True])):
            later = now + dt.timedelta(minutes=minutes)
            self.assertEqual([stages.decide(spec[3], row, later, {"min_interval_min": 60})[0]
                              for spec in (explore, audit)], expected)
        with self.assertRaises(ValueError):
            stages.decide(dict(audit[3], max_every_min=True), row, now, {})

    def batch(self, now, main=None):
        calls = []
        # 設定に書いた段の番を検証するため、常設の日次の棚卸し（時刻次第で番になる）は除く（test_derivatives で検証）。
        with patch.object(goalie, "main", side_effect=main or (lambda argv: calls.append(argv) or 0)), \
                patch.object(stages, "batch_stages", self.configured_stages):
            code = self.quiet(stages.batch, self.ws, goalie, now)
        return code, calls

    def test_only_missing_schedule_keys_use_defaults(self):
        self.feed()
        now = dt.datetime(2026, 12, 20, 9, tzinfo=dt.timezone.utc)
        config = dict(posts={"public": ["C:/aggregated"], "me": ["にっと"]}, feed_triage={},
                      knowledge_curate={}, harvest={})
        rules = {key: rule for key, _, _, rule in stages.batch_stages(self.ws, config, now)}
        self.assertEqual(rules, {
            "marking": {"every_min": 5},
            "feed_triage": {"every_min": 15},
            "knowledge_curate": stages.curate_rule(self.ws, config, now),
            "knowledge_curate_audit": {"every_min": 15, "max_every_min": 15, "reason": "共有境界の監査の"},
            "harvest": {"at": ["06:00", "13:00", "20:00"], "grace_hours": 6},
            "derivatives": {"at": "04:30", "grace_hours": 6},
        })
        for key in rules.keys() - {"knowledge_curate_audit"}:  # 監査は schedule の対象外
            for bad in ([], None, False, {}):
                with self.subTest(stage=key, rule=bad):
                    layout.at(self.ws, stages.BATCH).unlink(missing_ok=True)
                    self.configure(**config, schedule={key: bad})
                    with patch.object(stages, "call", return_value=0):
                        for minute in range(len(rules) - 1):
                            self.assertEqual(self.quiet(stages.batch, self.ws, goalie,
                                                       now + dt.timedelta(minutes=minute)), 0)
                    rows = stages.load(self.ws, stages.BATCH)["stages"]
                    self.assertTrue(rows[key]["reason"].startswith("設定不正:"))
                    for name in rules:
                        self.assertEqual(rows[name]["state"], stages.FAILED if name == key else stages.OK)

    def test_batch_runs_one_due_stage_and_records_it(self):
        self.configure(harvest={}, schedule={"harvest": {"every_min": 60}})
        now = dt.datetime.now().astimezone()
        code, calls = self.batch(now)
        self.assertEqual((code, calls), (0, [["posts", "harvest", "--dir", str(self.ws)]]))
        row = stages.load(self.ws, stages.BATCH)["stages"]["harvest"]
        self.assertEqual((row["state"], row["failures"]), ("成功", 0))
        self.assertNotIn("last_success_slot", row)   # 分ごとの規則の枠は記録しない（"T" を含んでも時刻の枠ではない）
        # 次の番まではすぐ終わる。番が来たらまた 1 件。
        self.assertEqual(self.batch(now + dt.timedelta(minutes=1)), (0, []))
        self.assertEqual(len(self.batch(now + dt.timedelta(hours=2))[1]), 1)
        # run（毎分の段）の記録とは別のファイル。書くのは batch だけ。
        self.assertNotIn("harvest", stages.load(self.ws)["stages"])

    def test_batch_alternates_kinds_and_runs_harvest_per_goal(self):
        other = self.ws.parent / "goal-b"
        self.configure(posts={"public": ["C:/aggregated"], "me": ["にっと"]}, harvest={"goals": [str(self.ws), str(other)]},
                       schedule={"marking": {"every_min": 1}, "harvest": {"every_min": 60}})
        now = dt.datetime.now().astimezone()
        seen = []
        for minute in range(4):
            with patch.object(stages, "call", side_effect=lambda argv, g: seen.append(argv[0] if argv[0] != "goalie"
                                                                                     else argv[-1]) or 0), \
                    patch.object(stages, "batch_stages", self.configured_stages):
                self.quiet(stages.batch, self.ws, goalie, now + dt.timedelta(minutes=minute * 2))
        # 1 回 1 件、印付けと harvest を交互に。harvest は目標ごとに 1 件。
        self.assertEqual(seen, ["posts_mark", str(self.ws), "posts_mark", str(other)])

    def test_harvest_runs_once_per_slot_of_the_default_times(self):
        self.configure(harvest={})
        tz = dt.timezone(dt.timedelta(hours=9))
        at = lambda hour, minute=0, day=20: dt.datetime(2026, 12, day, hour, minute, tzinfo=tz)
        self.assertEqual(len(self.batch(at(13, 5))[1]), 1)
        row = stages.load(self.ws, stages.BATCH)["stages"]["harvest"]
        self.assertEqual((row["last_success_slot"], row["attempt_slot"]), ("2026-12-20T13:00", "2026-12-20T13:00"))
        self.assertEqual(self.batch(at(13, 20)), (0, []))     # 済んだ枠は回さない
        self.assertEqual(len(self.batch(at(20, 1))[1]), 1)
        self.assertEqual(self.batch(at(1, day=21)), (0, []))  # 20 時の枠は済み
        self.assertEqual(stages.load(self.ws, stages.BATCH)["stages"]["harvest"]["last_success_slot"],
                         "2026-12-20T20:00")

    def test_bad_rule_fails_only_that_stage(self):
        tz = dt.timezone(dt.timedelta(hours=9))
        now = dt.datetime(2026, 12, 20, 9, 0, tzinfo=tz)
        for bad in ({}, {"grace_hours": 6}, {"at": []}, {"at": ["06:00", "24:00"]}):
            with self.subTest(at=bad):
                layout.at(self.ws, stages.BATCH).unlink(missing_ok=True)
                # 時刻の欠落・不正は既定に倒さず、不正として扱う。
                self.configure(posts={"public": ["C:/aggregated"], "me": ["にっと"]}, harvest={},
                               knowledge_curate={}, schedule={"harvest": bad})
                seen = []
                main = lambda argv: seen.append(argv[2] if argv[0] == "goalie" else argv[0]) or 0   # noqa: E731
                with patch.object(stages, "call", side_effect=lambda argv, g: main(argv)):
                    for minute in range(3):
                        self.assertEqual(self.batch(now + dt.timedelta(minutes=minute * 20))[0], 0)
                # harvest の規則が不正でも、印付けと整理は動く。
                self.assertIn("posts_mark", seen)
                self.assertIn("curate", seen)
                self.assertNotIn("harvest", seen)
                row = stages.load(self.ws, stages.BATCH)["stages"]["harvest"]
                self.assertEqual(row["state"], "失敗")
                self.assertTrue(row["reason"].startswith("設定不正: 番の規則 at が不正です"), row["reason"])
                # 同じ理由が続く間は連続失敗を毎分は数えない。
                self.assertEqual(row["failures"], 1)
                self.assertNotIn("last_success_slot", row)

    def test_non_object_rule_fails_only_that_stage(self):
        tz = dt.timezone(dt.timedelta(hours=9))
        now = dt.datetime(2026, 12, 20, 9, 0, tzinfo=tz)
        for bad in (None, [], "", "08:00", 0):
            with self.subTest(rule=bad):
                layout.at(self.ws, stages.BATCH).unlink(missing_ok=True)
                # オブジェクトでない規則も既定に倒さず、その段だけ不正として扱う。
                self.configure(posts={"public": ["C:/aggregated"], "me": ["にっと"]}, harvest={},
                               knowledge_curate={}, schedule={"harvest": bad})
                seen = []
                main = lambda argv: seen.append(argv[2] if argv[0] == "goalie" else argv[0]) or 0   # noqa: E731
                with patch.object(stages, "call", side_effect=lambda argv, g: main(argv)):
                    for minute in range(3):
                        self.assertEqual(self.batch(now + dt.timedelta(minutes=minute * 20))[0], 0)
                self.assertIn("posts_mark", seen)
                self.assertIn("curate", seen)
                self.assertNotIn("harvest", seen)
                row = stages.load(self.ws, stages.BATCH)["stages"]["harvest"]
                self.assertEqual(row["state"], "失敗")
                self.assertTrue(row["reason"].startswith("設定不正: 番の規則はオブジェクトで書いてください"),
                                row["reason"])
                self.assertEqual(row["failures"], 1)

    def test_at_is_required_for_every_stage(self):
        # 時刻の既定（harvest の 6・13・20 時）はほかの段には無い。every_min も at も無ければその段だけ設定不正。
        tz = dt.timezone(dt.timedelta(hours=9))
        now = dt.datetime(2026, 12, 20, 9, 0, tzinfo=tz)
        self.configure(posts={"public": ["C:/aggregated"], "me": ["にっと"]}, knowledge_curate={},
                       schedule={"marking": {"grace_hours": 6}})
        seen = []
        with patch.object(stages, "call", side_effect=lambda argv, g: seen.append(argv[2] if argv[0] == "goalie" else argv[0]) or 0):
            self.assertEqual(self.batch(now)[0], 0)
        self.assertNotIn("posts_mark", seen)
        self.assertIn("curate", seen)
        row = stages.load(self.ws, stages.BATCH)["stages"]["marking"]
        self.assertTrue(row["reason"].startswith("設定不正: 番の規則 at が不正です"), row["reason"])

    def test_bad_rule_counts_again_when_the_reason_changes_and_recovers(self):
        tz = dt.timezone(dt.timedelta(hours=9))
        at = lambda hour, minute=0: dt.datetime(2026, 12, 20, hour, minute, tzinfo=tz)   # noqa: E731
        self.configure(harvest={}, schedule={"harvest": {"at": "25:00"}})
        self.assertEqual(self.batch(at(9)), (0, []))
        self.assertEqual(self.batch(at(9, 1)), (0, []))
        self.assertEqual(stages.load(self.ws, stages.BATCH)["stages"]["harvest"]["failures"], 1)
        self.configure(harvest={}, schedule={"harvest": {"at": "08:00", "grace_hours": "6"}})
        self.assertEqual(self.batch(at(9, 2)), (0, []))
        row = stages.load(self.ws, stages.BATCH)["stages"]["harvest"]
        self.assertEqual(row["failures"], 2)
        self.assertIn("grace_hours", row["reason"])
        # 直れば通常どおり番になり、設定不正の記録は残らない。
        self.configure(harvest={}, schedule={"harvest": {"at": "08:00", "grace_hours": 6}})
        self.assertEqual(len(self.batch(at(9, 3))[1]), 1)
        row = stages.load(self.ws, stages.BATCH)["stages"]["harvest"]
        self.assertEqual((row["state"], row["failures"], row["last_success_slot"]), ("成功", 0, "2026-12-20"))
        self.assertNotIn("before_config_error", row)
        self.assertNotIn("reason", row)

    def test_every_min_wins_and_records_no_slot_when_both_are_written(self):
        now = dt.datetime.now().astimezone()   # 終了時刻は実時刻で記録される
        self.configure(harvest={}, schedule={"harvest": {"every_min": 60, "at": ["06:00", "13:00"], "grace_hours": 6}})
        self.assertEqual(len(self.batch(now)[1]), 1)
        row = stages.load(self.ws, stages.BATCH)["stages"]["harvest"]
        for key in ("last_success_slot", "attempt_slot", "attempts"):
            self.assertNotIn(key, row)
        # 分ごとに番になる（時刻の枠の「済んだ」は効かない）。
        self.assertEqual(self.batch(now + dt.timedelta(minutes=30)), (0, []))
        self.assertEqual(len(self.batch(now + dt.timedelta(minutes=61))[1]), 1)

    def test_batch_stopped_midway_becomes_unknown_on_the_next_run(self):
        self.configure(harvest={}, schedule={"harvest": {"every_min": 60}})
        now = dt.datetime.now().astimezone()

        def killed(argv):
            raise KeyboardInterrupt   # Dagu の時間切れで止められた
        with self.assertRaises(KeyboardInterrupt):
            self.batch(now, killed)
        self.assertEqual(stages.load(self.ws, stages.BATCH)["stages"]["harvest"]["state"], "実行中")
        self.batch(now + dt.timedelta(minutes=1))
        row = stages.load(self.ws, stages.BATCH)["stages"]["harvest"]
        self.assertEqual((row["state"], row["failures"]), ("結果不明", 1))
        self.assertIn("途中で止まった", row["reason"])

    def test_failed_stage_is_recorded_and_returns_failure(self):
        self.configure(harvest={}, schedule={"harvest": {"every_min": 60}})
        code, _ = self.batch(dt.datetime.now().astimezone(), lambda argv: 1)
        row = stages.load(self.ws, stages.BATCH)["stages"]["harvest"]
        self.assertEqual((code, row["state"], row["failures"]), (1, "失敗", 1))

    def test_batch_refuses_unknown_commands(self):
        self.assertEqual(self.quiet(stages.call, ["os", "system"], goalie), 2)

    def test_second_batch_does_nothing_while_one_runs(self):
        import runner
        self.configure(harvest={}, schedule={"harvest": {"every_min": 60}})
        with runner.result_export_lock(self.ws / stages.BATCH_LOCK):
            self.assertEqual(self.batch(dt.datetime.now().astimezone()), (0, []))

    def test_marking_uses_only_common_locations_and_keeps_audit(self):
        block = {"public": ["/shared"], "me": ["new"]}
        for prior in ({"public": ["/other"]}, {"sources": []}):
            config = {"posts": block, "intake": prior}
            names = {spec[0] for spec in stages.batch_stages(self.ws, config)}
            self.assertNotIn("marking", names)
            self.assertTrue({"derivatives", "knowledge_curate_audit"} <= names)
        config = {"posts": block, "intake": {"public": ["/shared"], "me": ["old"]}}
        mark = next(spec for spec in stages.slow_stages(self.ws, config) if spec[0] == "marking")
        self.assertEqual(mark[2][0][-4:], ["--me", "new", "--me", "old"])

    def test_posts_stage_is_only_the_marking_batch(self):
        # 取得と集約マークダウンづくりは外の仕組み。goalie の段は印付け（marking）だけ。
        self.configure(posts={"public": ["C:/aggregated"], "private": ["C:/aggregated-private"], "me": ["にっと"]})
        (key, name, commands, rule), = self.configured_stages(self.ws, stages.read_config(self.ws))
        self.assertEqual((key, name, rule), ("marking", "marking", {"every_min": 5}))
        # 旧名の schedule.intake は読まない（互換層は無い）。
        self.configure(posts={"public": ["C:/aggregated"], "me": ["にっと"]},
                       schedule={"intake": {"every_min": 1}, "marking": {"every_min": 7}})
        (_, _, _, rule), = self.configured_stages(self.ws, stages.read_config(self.ws))
        self.assertEqual(rule, {"every_min": 7})
        self.configure(posts={"public": ["C:/aggregated"], "me": ["にっと"]}, schedule={"intake": {"every_min": 1}})
        (_, _, _, rule), = self.configured_stages(self.ws, stages.read_config(self.ws))
        self.assertEqual(rule, {"every_min": 5})
        self.assertEqual(commands, [["posts_mark", "--dir", str(self.ws), "run", "--me", "にっと"]])
        # 置き場所か本人の呼び名が無ければ段を作らない。旧の取り込み設定（teams など）は読まない。
        for posts in ({"me": ["にっと"]}, {"public": ["C:/aggregated"]}, {"teams": ["C:/raw"], "me": ["にっと"]}):
            self.configure(posts=posts)
            self.assertEqual(self.configured_stages(self.ws, stages.read_config(self.ws)), [], posts)
        for old in ("intake_adapters", "intake_archive", "intake_cleanup", "raw_cleanup"):
            self.assertNotIn(old, stages.ALLOWED)

    def test_feed_limits_ignore_booleans(self):
        self.feed()
        config = {"feed_triage": {"max_per_day": True}}
        commands = {key: cmds[0] for key, _, cmds, _ in self.configured_stages(self.ws, config)}
        self.assertNotIn("--max-per-day", commands["feed_triage"])

    def test_feed_triage_stage_comes_from_config(self):
        self.feed()
        self.configure(posts={"me": ["にっと"]}, feed_triage={"max_per_day": 50}, intake_cleanup={"days": 14})
        specs = {key: (commands, rule) for key, _name, commands, rule in self.configured_stages(self.ws, stages.read_config(self.ws))}
        self.assertEqual(set(specs), {"feed_triage"})   # 旧の片付けの設定は読まない
        (triage, digest), rule = specs["feed_triage"]
        self.assertEqual(rule, {"every_min": 15})
        self.assertEqual(triage[:4], ["feed_triage", "--dir", str(self.ws), "run"])
        self.assertIn("にっと", triage)
        self.assertEqual(triage[-2:], ["--max-per-day", "50"])
        self.assertIn("feed_triage", stages.ALLOWED)
        # ナレッジのまとめは新しい段にせず、振り分けと同じ回の 2 つ目のコマンドにする
        self.assertEqual(digest, ["goalie", "knowledge", "digest", "--dir", str(self.ws)])
        self.assertNotIn("knowledge_digest", stages.ALLOWED)

    def test_digest_switches_in_one_slot(self):
        for listing in (True, False):
            self.feed(listing)
            for feed in (True, False):
                for digest in (None, True, False):
                    with self.subTest(listing=listing, feed=feed, digest=digest):
                        config = {"feed_triage": {"enabled": feed}, "knowledge_curate": {"enabled": False},
                                  "knowledge_digest": {} if digest is None else {"enabled": digest}}
                        specs = self.configured_stages(self.ws, config)
                        triage = listing and feed
                        expected = ["feed_triage"] if triage else []
                        if digest is True or (digest is None and triage):
                            expected.append("goalie")
                        self.assertEqual(len(specs), int(bool(expected)))
                        if specs:
                            self.assertEqual([cmd[0] for cmd in specs[0][2]], expected)
                            self.assertEqual(specs[0][3], {"every_min": 15})

    def test_knowledge_digest_follows_feed_triage_and_can_be_disabled(self):
        self.feed()
        self.configure(feed_triage={}, knowledge_digest={"enabled": False})
        specs = {key: commands for key, _name, commands, _rule in self.configured_stages(self.ws, stages.read_config(self.ws))}
        self.assertEqual([argv[0] for argv in specs["feed_triage"]], ["feed_triage"])
        # 振り分けの設定がなくても、まとめの明示 ON なら同じ枠で単独実行する。
        specs = self.configured_stages(self.ws, {"knowledge_digest": {"enabled": True}})
        self.assertEqual([cmd[0] for cmd in specs[0][2]], ["goalie"])
        self.configure(knowledge_digest={})
        self.assertEqual(self.configured_stages(self.ws, stages.read_config(self.ws)), [])

    def test_off_is_shared_by_stage_selection_and_runs(self):
        import feed_triage
        import knowledge_digest
        cases = {
            "新規で一覧を使わない": (None, {}),
            "一覧を止めた旧設定": (False, {"feed_triage": {"max_per_day": 50}}),
            "振り分けを手で止めた": (True, {"feed_triage": {"enabled": False}}),
        }
        for name, (listing, config) in cases.items():
            with self.subTest(name):
                path = layout.place(self.ws, "obsidian.json")
                if listing is None:
                    path.unlink(missing_ok=True)
                else:
                    self.feed(listing)
                self.configure(**config)
                read = stages.read_config(self.ws)
                self.assertEqual(self.configured_stages(self.ws, read), [])
                self.assertEqual(feed_switch.effective(self.ws)["triage"], False)
                self.assertIs(knowledge_digest.settings(self.ws)["enabled"], False)
                self.assertEqual(feed_triage.run(self.ws)["submitted"]["state"], "disabled")
                # まとめを明示 ON にすると、一覧が止まっていても単独で動く。
                self.configure(**config, knowledge_digest={"enabled": True})
                specs = self.configured_stages(self.ws, stages.read_config(self.ws))
                self.assertEqual([cmd[0] for cmd in specs[0][2]], ["goalie"])
                self.assertIs(knowledge_digest.settings(self.ws)["enabled"], True)


if __name__ == "__main__":
    unittest.main()
