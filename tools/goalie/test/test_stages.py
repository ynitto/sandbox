"""goalie run（薄い起動係）と、Vault に書くのは vault 段だけという決まりを確かめる。Dagu・Obsidian は使わない。"""
import contextlib
import datetime as dt
import hashlib
import io
import json
import unittest
from pathlib import Path
from unittest.mock import patch

import test_discovery_workspace as workspace
import event_switch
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
                                 "work cycle", "system targets", "system jobs", "system jobs", "vault export"])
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

    def test_event_link_reserves_and_vault_export_writes_the_note(self):
        self.install()
        note = ob.event_link(self.ws, "n1", "通知", "受け箱で依頼が滞留しています")
        self.assertIn("obsidian://open?", note["uri"])
        path = self.base.parent / note["path"]
        self.assertFalse(path.exists(), "jobs 段は Vault に書かない")
        # 同じ通知を何度予約しても、場所は変わらない。
        self.assertEqual(ob.event_link(self.ws, "n1", "通知", "受け箱で依頼が滞留しています"), note)
        ob.export_notes(self.ws, goalie, 0)
        self.assertTrue(path.exists())
        text = path.read_text(encoding="utf-8")
        self.assertIn("受け箱で依頼が滞留しています", text)
        # 二度目の export は同じノートを作り直さない。
        before = path.stat().st_mtime_ns
        ob.export_notes(self.ws, goalie, 0)
        self.assertEqual(path.stat().st_mtime_ns, before)
        self.assertNotIn("pending", ob.read(ob.event_ledger(self.ws, "n1")))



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

    def events(self, on=True, **extra):
        """obsidian.json の events.events（出来事一覧）。振り分けとまとめの実効はこれと goalie.json で決まる。"""
        path = layout.place(self.ws, "obsidian.json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"events": {"events": on}, **extra}), encoding="utf-8")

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
        self.events()
        now = dt.datetime(2026, 12, 20, 9, tzinfo=dt.timezone.utc)
        config = dict(posts={"public": ["C:/aggregated"], "me": ["にっと"]}, event_triage={},
                      knowledge_curate={}, harvest={}, retention={"enabled": True})
        rules = {key: rule for key, _, _, rule in stages.batch_stages(self.ws, config, now)}
        self.assertEqual(rules, {
            "marking": {"every_min": 5},
            "event_triage": {"every_min": 15},
            "knowledge_digest": {"every_min": 15},
            "knowledge_pages": {"every_min": 15},
            "knowledge_curate": stages.curate_rule(self.ws, config, now),
            "knowledge_curate_audit": {"every_min": 15, "max_every_min": 15, "reason": "共有境界の監査の"},
            "harvest": {"at": ["06:00", "13:00", "20:00"], "grace_hours": 6},
            "derivatives": {"at": "04:30", "grace_hours": 6},
            "retention": {"at": "03:30", "grace_hours": 20},
        })
        self.assertNotIn("retention", {key for key, _, _, _ in stages.batch_stages(self.ws, dict(config, retention={}), now)})
        for key in rules.keys() - {"knowledge_curate_audit"}:  # 監査は schedule の対象外
            for bad in ([], None, False, {}):
                with self.subTest(stage=key, rule=bad):
                    layout.at(self.ws, stages.BATCH).unlink(missing_ok=True)
                    self.configure(**config, schedule={key: bad})
                    with patch.object(stages, "call", return_value=0):
                        for minute in range(len(rules) - 1):
                            tick = now + dt.timedelta(minutes=minute)
                            with patch.object(stages, "now_iso", return_value=tick.isoformat()):
                                self.assertEqual(self.quiet(stages.batch, self.ws, goalie, tick), 0)
                    rows = stages.load(self.ws, stages.BATCH)["stages"]
                    self.assertTrue(rows[key]["reason"].startswith("設定不正:"))
                    invalid = {key}
                    if key == "event_triage":
                        invalid.update(("knowledge_digest", "knowledge_pages"))
                    for name in rules:
                        self.assertEqual(rows[name]["state"], stages.FAILED if name in invalid else stages.OK)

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

    def history_lines(self):
        folder = layout.at(self.ws, stages.RUNS)
        return [json.loads(line) for path in sorted(folder.glob("*.jsonl"))
                for line in path.read_text(encoding="utf-8").splitlines()]

    def show_text(self, now):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(stages.show(self.ws, now), 0)
        return out.getvalue()

    def test_batch_appends_start_and_end_to_the_history(self):
        self.configure(harvest={}, schedule={"harvest": {"every_min": 60}})
        now = dt.datetime.now().astimezone()
        self.assertEqual(len(self.batch(now)[1]), 1)
        start, end = self.history_lines()
        run_id = stages.load(self.ws, stages.BATCH)["stages"]["harvest"]["run_id"]
        self.assertEqual(start, {"run_id": run_id, "stage": "harvest", "event": "start",
                                 "at": now.isoformat(timespec="seconds"), "waited_sec": None})
        self.assertEqual({k: end[k] for k in ("run_id", "stage", "event", "state", "reason_code")},
                         {"run_id": run_id, "stage": "harvest", "event": "end", "state": "成功", "reason_code": "ok"})
        self.assertIsInstance(end["seconds"], float)
        self.assertTrue(layout.at(self.ws, stages.RUNS / f"{now.date().isoformat()}.jsonl").is_file())
        # ルーチンの実行記録（.goalie/runs/）とは混ぜない。
        self.assertTrue((self.ws / ".goalie" / "batch-runs" / f"{now.date().isoformat()}.jsonl").is_file())
        # 番がない毎分の呼び出しは記録しない。
        self.assertEqual(self.batch(now + dt.timedelta(minutes=1)), (0, []))
        self.assertEqual(len(self.history_lines()), 2)

    def test_history_goes_to_log_after_layout_migration(self):
        marker = self.ws / layout.WORK / layout.MARKER
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(json.dumps({"version": layout.VERSION}), encoding="utf-8")
        self.assertEqual(layout.at(self.ws, stages.RUNS), self.ws / ".goalie" / "log" / "batch-runs")

    def test_no_due_stage_writes_no_history(self):
        self.configure(harvest={}, schedule={"harvest": {"at": "08:00", "grace_hours": 1}})
        now = dt.datetime(2026, 12, 20, 15, tzinfo=dt.timezone(dt.timedelta(hours=9)))
        self.assertEqual(self.batch(now), (0, []))
        self.assertFalse(layout.at(self.ws, stages.RUNS).exists())

    def test_config_error_is_recorded_once_per_reason(self):
        tz = dt.timezone(dt.timedelta(hours=9))
        at = lambda hour, minute=0: dt.datetime(2026, 12, 20, hour, minute, tzinfo=tz)   # noqa: E731
        self.configure(harvest={}, schedule={"harvest": {"at": "25:00"}})
        for minute in range(3):
            self.assertEqual(self.batch(at(9, minute)), (0, []))
        line, = self.history_lines()
        self.assertEqual(line, {"run_id": "harvest-20261220T090000", "stage": "harvest", "event": "end",
                                "at": at(9).isoformat(timespec="seconds"), "state": "失敗",
                                "reason_code": "config_error"})
        # 理由が変われば数え直すのと同じく、もう 1 行残す。
        self.configure(harvest={}, schedule={"harvest": {"at": "08:00", "grace_hours": "6"}})
        self.batch(at(9, 3))
        self.batch(at(9, 4))
        self.assertEqual([line["reason_code"] for line in self.history_lines()], ["config_error", "config_error"])

    def test_history_files_older_than_30_days_are_removed(self):
        self.configure(harvest={}, schedule={"harvest": {"every_min": 60}})
        now = dt.datetime.now().astimezone()
        folder = layout.at(self.ws, stages.RUNS)
        folder.mkdir(parents=True)
        old = folder / f"{(now.date() - dt.timedelta(days=31)).isoformat()}.jsonl"
        kept = folder / f"{(now.date() - dt.timedelta(days=30)).isoformat()}.jsonl"
        other = folder / "notes.jsonl"
        # 日付として読めても、ここで書く YYYY-MM-DD の綴りでない名前は消さない。
        compact = folder / f"{(now.date() - dt.timedelta(days=40)).strftime('%Y%m%d')}.jsonl"
        for path in (old, kept, other, compact):
            path.write_text("", encoding="utf-8")
        nested = folder / "some-folder" / "r1.json"   # 履歴のフォルダの下に置かれた別のものにも触らない
        nested.parent.mkdir()
        nested.write_text("{}", encoding="utf-8")
        self.batch(now)
        self.assertFalse(old.exists())
        for path in (kept, other, compact, nested):
            self.assertTrue(path.exists(), path)

    def test_history_records_the_stage_name_not_the_goal_key(self):
        other = self.ws.parent / "goal-b"
        self.configure(harvest={"goals": [str(other)]}, schedule={"harvest": {"every_min": 60}})
        key = "harvest@" + hashlib.sha256(str(other).encode()).hexdigest()[:8]
        now = dt.datetime.now().astimezone()
        self.assertEqual(len(self.batch(now)[1]), 1)
        start, end = self.history_lines()
        run_id = stages.load(self.ws, stages.BATCH)["stages"][key]["run_id"]
        self.assertTrue(run_id.startswith(key + "-"))   # run_id は batch.json と照合するのでキーのまま
        self.assertEqual((start["stage"], end["stage"]), ("harvest", "harvest"))
        self.assertEqual((start["run_id"], end["run_id"]), (run_id, run_id))
        # 設定不正の行も段名で残す。
        self.configure(harvest={"goals": [str(other)]}, schedule={"harvest": {"at": "25:00"}})
        self.batch(now + dt.timedelta(minutes=1))
        error = self.history_lines()[-1]
        self.assertEqual((error["stage"], error["reason_code"]), ("harvest", "config_error"))
        self.assertTrue(error["run_id"].startswith(key + "-"))

    def test_show_counts_harvest_goals_under_one_stage_name(self):
        other, third = self.ws.parent / "goal-b", self.ws.parent / "goal-c"
        self.configure(harvest={"goals": [str(other), str(third)]}, schedule={"harvest": {"every_min": 60}})
        now = dt.datetime.now().astimezone().replace(microsecond=0)
        self.batch(now)
        self.batch(now + dt.timedelta(minutes=1))
        text = self.show_text(now + dt.timedelta(minutes=2))
        self.assertIn("  harvest: 成功 2 / 対象なし 0 / 再試行 0 / 失敗 0 / 結果不明 0\n", text)
        self.assertNotIn("harvest@", text.split("直近24時間のバッチ:", 1)[1])

    def test_unexpected_outcome_is_recorded_as_failed(self):
        self.configure(harvest={}, schedule={"harvest": {"every_min": 60}})
        with patch.object(stages, "outcome_of", return_value="想定外"):
            self.batch(dt.datetime.now().astimezone())
        end = self.history_lines()[-1]
        self.assertEqual((end["event"], end["reason_code"]), ("end", "failed"))

    def test_history_write_failure_does_not_stop_batch(self):
        self.configure(harvest={}, schedule={"harvest": {"every_min": 60}})
        folder = layout.at(self.ws, stages.RUNS)
        folder.parent.mkdir(parents=True, exist_ok=True)
        folder.write_text("", encoding="utf-8")   # フォルダを作れない
        calls, err = [], io.StringIO()
        with patch.object(goalie, "main", side_effect=lambda argv: calls.append(argv) or 0), \
                patch.object(stages, "batch_stages", self.configured_stages), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = stages.batch(self.ws, goalie, dt.datetime.now().astimezone())
        self.assertEqual((code, len(calls)), (0, 1))
        self.assertEqual(stages.load(self.ws, stages.BATCH)["stages"]["harvest"]["state"], "成功")
        self.assertIn("実行履歴を書けませんでした", err.getvalue())

    def test_history_holds_no_free_text(self):
        self.configure(harvest={}, schedule={"harvest": {"every_min": 60}, "marking": {"at": "25:00"}},
                       posts={"public": ["C:/aggregated"], "me": ["にっと"]})
        self.assertEqual(self.batch(dt.datetime.now().astimezone(), lambda argv: 1)[0], 1)
        lines = self.history_lines()
        self.assertEqual({line["reason_code"] for line in lines if line["event"] == "end"},
                         {"failed", "config_error"})
        allowed = {"run_id", "stage", "event", "at", "waited_sec", "state", "seconds", "reason_code"}
        for line in lines:
            self.assertLessEqual(set(line), allowed)
            if "reason_code" in line:
                self.assertIn(line["reason_code"], (*stages.REASON_CODES.values(), stages.CONFIG_ERROR_CODE))
        text = "".join(path.read_text(encoding="utf-8")
                       for path in layout.at(self.ws, stages.RUNS).glob("*.jsonl"))
        for word in ("終了コード", "設定不正", "25:00", "goalie が", str(self.ws), "C:/aggregated"):
            self.assertNotIn(word, text)

    def test_show_summarizes_the_last_24_hours(self):
        tz = dt.timezone(dt.timedelta(hours=9))
        now = dt.datetime(2026, 12, 20, 12, tzinfo=tz)
        folder = layout.at(self.ws, stages.RUNS)
        folder.mkdir(parents=True)

        def run(rid, stage, start, state=None, seconds=None):
            lines = [{"run_id": rid, "stage": stage, "event": "start", "at": start.isoformat()}]
            if state:
                lines.append({"run_id": rid, "stage": stage, "event": "end", "at": start.isoformat(),
                              "state": state, "seconds": seconds, "reason_code": "ok"})
            return lines
        rows = [*run("old", "harvest", now - dt.timedelta(hours=25), "失敗", 1.0),        # 24 時間より前
                *run("h1", "harvest", now - dt.timedelta(hours=20), "成功", 3.5),
                *run("h2", "harvest", now - dt.timedelta(hours=2)),                       # 途中で落ちた
                *run("m1", "marking", now - dt.timedelta(hours=1), "対象なし", 0.2),
                *run("m2", "marking", now - dt.timedelta(minutes=30), "対象なし", 0.1),
                *run("m3", "marking", now - dt.timedelta(minutes=1))]                     # いま動いている
        for line in rows:
            day = dt.datetime.fromisoformat(line["at"]).date().isoformat()
            with (folder / f"{day}.jsonl").open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(line, ensure_ascii=False) + "\n")
        with (folder / "2026-12-20.jsonl").open("a", encoding="utf-8") as stream:
            stream.write("壊れた行\n")
        stages.save(self.ws, {"version": 1, "stages": {"marking": {"state": "実行中", "run_id": "m3"}}}, stages.BATCH)
        text = self.show_text(now)
        self.assertIn("  harvest: 成功 1 / 対象なし 0 / 再試行 0 / 失敗 0 / 結果不明 1\n", text)
        self.assertIn("  marking: 成功 0 / 対象なし 2 / 再試行 0 / 失敗 0 / 結果不明 0\n", text)
        recent = text.split("  直近の実行:\n", 1)[1].splitlines()
        self.assertEqual(recent, [
            f"    {(now - dt.timedelta(minutes=1)).isoformat()} marking 実行中 -",
            f"    {(now - dt.timedelta(minutes=30)).isoformat()} marking 対象なし 0.1 秒",
            f"    {(now - dt.timedelta(hours=1)).isoformat()} marking 対象なし 0.2 秒",
            f"    {(now - dt.timedelta(hours=2)).isoformat()} harvest 結果不明 -",
            f"    {(now - dt.timedelta(hours=20)).isoformat()} harvest 成功 3.5 秒",
        ])
        self.assertEqual(text, self.show_text(now))   # 決定的
        # batch が前の実行を「結果不明」にした後も、同じ判定になる。
        stages.save(self.ws, {"version": 1, "stages": {"marking": {"state": "結果不明", "run_id": "m3"}}},
                    stages.BATCH)
        self.assertIn("  marking: 成功 0 / 対象なし 2 / 再試行 0 / 失敗 0 / 結果不明 1\n", self.show_text(now))

    def test_show_without_history_says_so(self):
        self.assertIn("直近24時間のバッチ: 実行の記録はありません", self.show_text(dt.datetime.now().astimezone()))

    def write_history(self, day, *lines):
        folder = layout.at(self.ws, stages.RUNS)
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / f"{day}.jsonl").open("a", encoding="utf-8") as stream:
            for line in lines:
                stream.write(json.dumps(line, ensure_ascii=False) + "\n")

    def test_recent_runs_read_files_dated_in_another_time_zone(self):
        # 書いた側の地方時の日付でファイルが分かれる。読む側の日付の範囲の外のファイルにある 24 時間以内の実行も拾う。
        tz = lambda hours: dt.timezone(dt.timedelta(hours=hours))   # noqa: E731
        # 西の書き手: 12-19（-10:00）のファイル。読む側（+09:00）の範囲 12-20 09:00〜12-21 09:00 の前日。
        west = dt.datetime(2026, 12, 19, 20, tzinfo=tz(-10))            # = 12-20 15:00 +09:00
        # 東の書き手: 12-21（+14:00）のファイル。読む側（-10:00）の範囲 12-19 20:00〜12-20 20:00 の翌日。
        east = dt.datetime(2026, 12, 21, 10, tzinfo=tz(14))             # = 12-20 10:00 -10:00
        for rid, at in (("w1", west), ("e1", east)):
            self.write_history(at.date().isoformat(),
                               {"run_id": rid, "stage": "harvest", "event": "start", "at": at.isoformat()},
                               {"run_id": rid, "stage": "harvest", "event": "end", "at": at.isoformat(),
                                "state": "成功", "seconds": 1.0, "reason_code": "ok"})
        for now, expected in ((dt.datetime(2026, 12, 21, 9, tzinfo=tz(9)), "w1"),
                              (dt.datetime(2026, 12, 20, 20, tzinfo=tz(-10)), "e1")):
            self.assertIn(expected, [run["run_id"] for run in stages.recent_runs(self.ws, now)], now)

    def test_show_survives_broken_history_values(self):
        tz = dt.timezone(dt.timedelta(hours=9))
        now = dt.datetime(2026, 12, 20, 12, tzinfo=tz)
        at = (now - dt.timedelta(hours=1)).isoformat()
        self.write_history("2026-12-20",
                           {"run_id": "b1", "stage": "harvest", "event": "start", "at": at},
                           {"run_id": "b1", "stage": "harvest", "event": "end", "at": at, "state": ["成功"],
                            "seconds": 1.0, "reason_code": "ok"},
                           {"run_id": "b2", "stage": "marking", "event": "start", "at": at},
                           {"run_id": ["b3"], "stage": "marking", "event": "start", "at": at},
                           {"run_id": "b4", "stage": {"x": 1}, "event": "start", "at": at})
        stages.save(self.ws, {"version": 1, "stages": {
            "harvest": {"state": "実行中", "run_id": ["b1"]},
            "marking": {"state": ["実行中"], "run_id": "b2"},
        }}, stages.BATCH)
        text = self.show_text(now)
        self.assertIn("  harvest: 成功 0 / 対象なし 0 / 再試行 0 / 失敗 0 / 結果不明 1\n", text)
        self.assertIn("  marking: 成功 0 / 対象なし 0 / 再試行 0 / 失敗 0 / 結果不明 1\n", text)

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
        self.assertEqual(commands, [["posts_mark", "run", "--dir", str(self.ws), "--me", "にっと"]])
        # 置き場所か本人の呼び名が無ければ段を作らない。旧の取り込み設定（teams など）は読まない。
        for posts in ({"me": ["にっと"]}, {"public": ["C:/aggregated"]}, {"teams": ["C:/raw"], "me": ["にっと"]}):
            self.configure(posts=posts)
            self.assertEqual(self.configured_stages(self.ws, stages.read_config(self.ws)), [], posts)
        for old in ("intake_adapters", "intake_archive", "intake_cleanup", "raw_cleanup"):
            self.assertNotIn(old, stages.ALLOWED)

    def test_event_limits_ignore_booleans(self):
        self.events()
        config = {"event_triage": {"max_per_day": True}}
        commands = {key: cmds[0] for key, _, cmds, _ in self.configured_stages(self.ws, config)}
        self.assertNotIn("--max-per-day", commands["event_triage"])

    def test_event_triage_stage_comes_from_config(self):
        self.events()
        self.configure(posts={"me": ["にっと"]}, event_triage={"max_per_day": 50}, intake_cleanup={"days": 14})
        specs = {key: (commands, rule) for key, _name, commands, rule in self.configured_stages(self.ws, stages.read_config(self.ws))}
        self.assertEqual(set(specs), {"event_triage", "knowledge_digest", "knowledge_pages"})   # 旧の片付けの設定は読まない
        (triage,), rule = specs["event_triage"]
        (digest,), _ = specs["knowledge_digest"]
        (pages,), _ = specs["knowledge_pages"]
        self.assertEqual(rule, {"every_min": 15})
        self.assertEqual(triage[:4], ["event_triage", "--dir", str(self.ws), "run"])
        self.assertIn("にっと", triage)
        self.assertEqual(triage[-2:], ["--max-per-day", "50"])
        self.assertIn("event_triage", stages.ALLOWED)
        self.assertEqual(digest, ["goalie", "knowledge", "digest", "--dir", str(self.ws)])
        self.assertEqual(pages, ["goalie", "knowledge", "pages", "--dir", str(self.ws)])
        self.assertNotIn("knowledge_digest", stages.ALLOWED)

    def test_digest_switches(self):
        for listing in (True, False):
            self.events(listing)
            for events in (True, False):
                for digest in (None, True, False):
                    with self.subTest(listing=listing, events=events, digest=digest):
                        config = {"event_triage": {"enabled": events}, "knowledge_curate": {"enabled": False},
                                  "knowledge_digest": {} if digest is None else {"enabled": digest}}
                        specs = self.configured_stages(self.ws, config)
                        triage = listing and events
                        expected = ["event_triage"] if triage else []
                        if digest is True or (digest is None and triage):
                            expected.append("knowledge_digest")
                            if triage:
                                expected.append("knowledge_pages")
                        self.assertEqual([spec[0] for spec in specs], expected)
                        for spec in specs:
                            self.assertEqual(spec[3], {"every_min": 15})

    def test_independent_knowledge_rules_without_triage(self):
        self.events(False)
        rules = {"event_triage": {"at": "10:00"}}
        config = dict(schedule=rules, knowledge_digest={"enabled": True}, knowledge_pages={"enabled": True},
                      knowledge_curate={"enabled": False})
        def schedules():
            return {key: rule for key, _, _, rule in self.configured_stages(self.ws, config)}
        self.assertEqual(schedules(), {"knowledge_digest": rules["event_triage"], "knowledge_pages": rules["event_triage"]})
        rules.update(knowledge_digest={"every_min": 7}, knowledge_pages={"at": "11:00"})
        self.assertEqual(schedules(), {k: rules[k] for k in ("knowledge_digest", "knowledge_pages")})

    def test_split_interval_first_due_and_no_overwrite(self):
        self.events()
        self.configure(event_triage={})
        now = dt.datetime(2026, 12, 20, 9, tzinfo=dt.timezone.utc)
        old = {"ended_at": (now - dt.timedelta(minutes=15)).isoformat()}
        stages.save(self.ws, {"version": 1, "last_kind": "event_triage", "stages": {"event_triage": old}}, stages.BATCH)
        with patch.object(stages, "call", return_value=0), patch.object(stages, "now_iso", return_value=now.isoformat()):
            self.batch(now)
            self.batch(now + dt.timedelta(minutes=1))
        self.assertEqual([line["stage"] for line in self.history_lines() if line["event"] == "start"],
                         ["event_triage", "knowledge_digest"])
        self.assertEqual(stages.load(self.ws, stages.BATCH)["stages"]["knowledge_pages"]["ended_at"], old["ended_at"])

    def test_split_interval_prioritizes_triage_without_starving_digest(self):
        self.events()
        self.configure(event_triage={}, knowledge_pages={"enabled": False},
                       schedule={"event_triage": {"every_min": 1}, "knowledge_digest": {"every_min": 60}})
        now = dt.datetime(2026, 12, 20, 9, tzinfo=dt.timezone.utc)
        rows = {"event_triage": {"ended_at": now.replace(hour=8, minute=59).isoformat()},
                "knowledge_digest": {"ended_at": now.replace(hour=7).isoformat(),
                                     "next_at": now.replace(hour=8).isoformat()}}
        stages.save(self.ws, {"version": 1, "stages": rows}, stages.BATCH)
        for tick in (now, now + dt.timedelta(minutes=1)):
            with patch.object(stages, "call", return_value=0), patch.object(stages, "now_iso", return_value=tick.isoformat()):
                self.batch(tick)
        self.assertEqual([line["stage"] for line in self.history_lines() if line["event"] == "start"],
                         ["event_triage", "knowledge_digest"])

    def test_split_every_minute_runs_pages_and_audit(self):
        self.events()
        self.configure(event_triage={}, schedule={"event_triage": {"every_min": 1}})
        now = dt.datetime(2026, 12, 20, 12, tzinfo=dt.timezone.utc)
        ages = {"knowledge_pages": 30, "knowledge_curate_audit": 20, "event_triage": 2, "knowledge_digest": 1}
        rows = {key: {"ended_at": (now - dt.timedelta(minutes=age) + dt.timedelta(seconds=3)).isoformat()}
                for key, age in ages.items()}
        stages.save(self.ws, {"version": 1, "last_kind": "knowledge_digest", "stages": rows}, stages.BATCH)
        for minute in range(4):
            tick = now + dt.timedelta(minutes=minute)
            with patch.object(stages, "call", return_value=0), patch.object(
                    stages, "now_iso", return_value=(tick + dt.timedelta(seconds=3)).isoformat()):
                self.assertEqual(self.quiet(stages.batch, self.ws, goalie, tick), 0)
        starts = [line for line in self.history_lines() if line["event"] == "start"]
        self.assertEqual((starts[0]["stage"], starts[0]["waited_sec"]), ("knowledge_pages", 29 * 60 - 3))
        self.assertCountEqual([line["stage"] for line in starts], ages.keys())

    def test_split_late_first_batch_waits_from_slot(self):
        self.events()
        self.configure(event_triage={}, schedule={"event_triage": {"at": "10:00"}})
        now = dt.datetime(2026, 12, 20, 10, 5, tzinfo=dt.timezone.utc)
        with patch.object(stages, "call", return_value=0):
            self.batch(now)
        rows = stages.load(self.ws, stages.BATCH)["stages"]
        self.assertEqual(rows["event_triage"]["waited_sec"], 300)
        self.assertEqual(rows["knowledge_pages"]["next_at"], now.replace(minute=0).isoformat())

    def test_split_custom_slots_keep_times_only(self):
        self.events()
        self.configure(event_triage={}, schedule={"event_triage": {"at": "09:00"},
                                                  "knowledge_digest": {"at": "10:00"},
                                                  "knowledge_pages": {"at": "10:00"}})
        now = dt.datetime(2026, 12, 20, 9, tzinfo=dt.timezone.utc)
        old = dict(ended_at=now.isoformat(), last_success_at=now.isoformat(), last_success_slot="2026-12-20")
        stages.save(self.ws, {"version": 1, "stages": {"event_triage": old}}, stages.BATCH)
        self.assertEqual(self.batch(now)[1], [])
        rows = stages.load(self.ws, stages.BATCH)["stages"]
        for key in ("knowledge_digest", "knowledge_pages"):
            self.assertNotIn("last_success_slot", rows[key])
            self.assertEqual(rows[key]["ended_at"], old["ended_at"])
            self.assertEqual(rows[key]["last_success_at"], old["last_success_at"])
            self.assertEqual(rows[key]["next_at"], now.replace(hour=10).isoformat())

    def test_split_slot_and_wait(self):
        self.events()
        self.configure(event_triage={}, schedule={"event_triage": {"at": ["09:00", "10:00"]}})
        now = dt.datetime(2026, 12, 20, 9, tzinfo=dt.timezone.utc)
        old = dict(ended_at=now.isoformat(), last_success_at=now.isoformat(), last_success_slot="2026-12-20T09:00",
                   failures=2, reason="old", state=stages.FAILED)
        stages.save(self.ws, {"version": 1, "last_kind": "event_triage", "stages": {"event_triage": old}}, stages.BATCH)
        self.assertEqual(self.batch(now)[1], [])
        rows = stages.load(self.ws, stages.BATCH)["stages"]
        for key in ("knowledge_digest", "knowledge_pages"):
            self.assertEqual(rows[key]["last_success_slot"], old["last_success_slot"])
            self.assertEqual(rows[key]["ended_at"], old["ended_at"])
            self.assertFalse({"failures", "reason", "state"} & rows[key].keys())
        for minute, key in enumerate(("event_triage", "knowledge_digest", "knowledge_pages")):
            tick = now.replace(hour=10, minute=minute)
            with patch.object(stages, "call", return_value=0) as call, patch.object(stages, "now_iso", return_value=tick.isoformat()):
                self.batch(tick)
                call.assert_called_once()
            start = self.history_lines()[-2]
            self.assertEqual((start["stage"], start["waited_sec"]), (key, minute * 60))
            self.assertEqual(stages.load(self.ws, stages.BATCH)["stages"][key]["waited_sec"], minute * 60)
        self.assertIn("最大待ち 120 秒", self.show_text(tick))

    def test_show_candidate_schedule_read_only(self):
        import today_pilot
        now = dt.datetime.now().astimezone().replace(microsecond=0)
        cfg = dict(enabled=True, private_hub=True, prepare_candidates=True, copilot_dispatch=True)
        self.configure(today_pilot=cfg)
        path = today_pilot.Pilot(self.ws).dispatch
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(dict(batch=None, jobs={}, candidate_schedule=dict(started_at=now.isoformat()))))
        for minutes in (15, 23):
            if minutes == 23:
                self.configure(today_pilot=cfg, schedule={"today_pilot": {"every_min": minutes}})
            before = path.stat().st_mtime_ns
            line = next(line for line in self.show_text(now).splitlines() if "today_pilot" in line)
            self.assertIn(f"{minutes} 分ごと", line)
            self.assertIn("前回 " + now.isoformat(), line)
            self.assertIn("次回 " + (now + dt.timedelta(minutes=minutes)).isoformat(), line)
            self.assertEqual(before, path.stat().st_mtime_ns)
            self.assertFalse(layout.at(self.ws, stages.BATCH).exists())
        for flag in ("prepare_candidates", "copilot_dispatch"):
            self.configure(today_pilot=dict(cfg, **{flag: False}))
            self.assertNotIn("today_pilot", self.show_text(now))

    def test_show_candidate_schedule_read_errors(self):
        import today_pilot
        now = dt.datetime.now().astimezone()
        self.configure(today_pilot=dict(enabled=True, private_hub=True, prepare_candidates=True, copilot_dispatch=True))
        path = today_pilot.Pilot(self.ws).dispatch
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}")
        warning = "「今日」候補作成の番を確認できません"
        self.assertIn(warning, self.show_text(now))
        (self.ws / stages.CONFIG).write_text("{")
        self.assertNotIn(warning, self.show_text(now))

    def test_knowledge_digest_follows_event_triage_and_can_be_disabled(self):
        self.events()
        self.configure(event_triage={}, knowledge_digest={"enabled": False})
        specs = {key: commands for key, _name, commands, _rule in self.configured_stages(self.ws, stages.read_config(self.ws))}
        self.assertEqual([argv[0] for argv in specs["event_triage"]], ["event_triage"])
        # 振り分けの設定がなくても、まとめの明示 ON なら単独実行する。
        specs = self.configured_stages(self.ws, {"knowledge_digest": {"enabled": True}})
        self.assertEqual([cmd[0] for cmd in specs[0][2]], ["goalie"])
        self.configure(knowledge_digest={})
        self.assertEqual(self.configured_stages(self.ws, stages.read_config(self.ws)), [])

    def test_off_is_shared_by_stage_selection_and_runs(self):
        import event_triage
        import knowledge_digest
        cases = {
            "新規で一覧を使わない": (None, {}),
            "一覧を止めた旧設定": (False, {"event_triage": {"max_per_day": 50}}),
            "振り分けを手で止めた": (True, {"event_triage": {"enabled": False}}),
        }
        for name, (listing, config) in cases.items():
            with self.subTest(name):
                path = layout.place(self.ws, "obsidian.json")
                if listing is None:
                    path.unlink(missing_ok=True)
                else:
                    self.events(listing)
                self.configure(**config)
                read = stages.read_config(self.ws)
                self.assertEqual(self.configured_stages(self.ws, read), [])
                self.assertEqual(event_switch.effective(self.ws)["triage"], False)
                self.assertIs(knowledge_digest.settings(self.ws)["enabled"], False)
                self.assertEqual(event_triage.run(self.ws)["submitted"]["state"], "disabled")
                # まとめを明示 ON にすると、一覧が止まっていても単独で動く。
                self.configure(**config, knowledge_digest={"enabled": True})
                specs = self.configured_stages(self.ws, stages.read_config(self.ws))
                self.assertEqual([cmd[0] for cmd in specs[0][2]], ["goalie"])
                self.assertIs(knowledge_digest.settings(self.ws)["enabled"], True)


if __name__ == "__main__":
    unittest.main()
