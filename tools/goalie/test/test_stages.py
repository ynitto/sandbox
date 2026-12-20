"""goalie run（薄い起動係）と、Vault に書くのは vault 段だけという決まりを確かめる。Dagu・Obsidian は使わない。"""
import contextlib
import datetime as dt
import io
import json
import unittest
from pathlib import Path
from unittest.mock import patch

import test_discovery_workspace as workspace
import goalie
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
        self.assertEqual(calls, ["vault import", "proposals import-decisions", "proposals export", "cycle --dir",
                                 "job route-sync", "job detect-stuck", "vault export"])
        data = json.loads((self.ws / stages.SCHEDULE).read_text(encoding="utf-8"))
        self.assertEqual(list(data["stages"]), ["vault-import", "proposals", "cycle", "jobs", "vault-export"])
        for row in data["stages"].values():
            self.assertEqual((row["state"], row["failures"]), ("成功", 0))

    def test_one_failing_stage_does_not_stop_the_rest(self):
        self.install()
        real = goalie.main

        def broken(argv):
            if argv[:1] == ["cycle"]:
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
            self.assertEqual(goalie.main(["proposals", "export", "--dir", str(self.ws),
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


class SlowStageTests(unittest.TestCase):
    setUp = workspace.WorkspaceDiscoveryTests.setUp
    save_policy = workspace.WorkspaceDiscoveryTests.save_policy

    def configure(self, **config):
        path = self.ws / stages.CONFIG
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")

    def quiet(self, fn, *args):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return fn(*args)

    def test_due_stage_is_queued_once_run_by_worker_and_recorded_by_run(self):
        self.configure(harvest={}, schedule={"harvest": {"every_min": 60}})
        now = dt.datetime.now().astimezone()
        data = stages.load(self.ws)
        stages.plan(self.ws, stages.read_config(self.ws), data, now)
        queued = self.ws / stages.RUNS / "harvest.json"
        self.assertEqual(stages.read_run(queued)["state"], "待ち")
        # 番がまた来ても積み上げない。
        stages.plan(self.ws, stages.read_config(self.ws), data, now + dt.timedelta(hours=2))
        self.assertEqual(len(list((self.ws / stages.RUNS).glob("*.json"))), 1)
        calls = []
        with patch.object(goalie, "main", side_effect=lambda argv: calls.append(argv) or 0):
            self.assertEqual(self.quiet(stages.work, self.ws, goalie), 0)
        self.assertEqual(calls, [["harvest", "--dir", str(self.ws)]])
        self.assertEqual(stages.read_run(queued)["state"], "成功")
        self.quiet(stages.plan, self.ws, stages.read_config(self.ws), data, now + dt.timedelta(minutes=1))
        self.assertFalse(queued.exists())
        self.assertEqual((data["stages"]["harvest"]["state"], data["stages"]["harvest"]["failures"]), ("成功", 0))

    def test_run_left_running_by_a_dead_worker_becomes_unknown(self):
        self.configure(harvest={}, schedule={"harvest": {"every_min": 60}})
        path = self.ws / stages.RUNS / "harvest.json"
        stages.write_run(path, dict(run_id="r1", key="harvest", stage="harvest", slot="x", commands=[],
                                    state="実行中", queued_at="2026-12-20T09:00:00+09:00",
                                    started_at="2026-12-20T09:00:01+09:00"))
        data = stages.load(self.ws)
        self.quiet(stages.plan, self.ws, stages.read_config(self.ws), data, dt.datetime.now().astimezone())
        row = data["stages"]["harvest"]
        self.assertEqual(row["failures"], 1)
        self.assertIn("worker", row["reason"])

    def test_worker_refuses_unknown_commands(self):
        path = self.ws / stages.RUNS / "x.json"
        stages.write_run(path, dict(run_id="r1", key="x", stage="x", commands=[["os", "system"]], state="待ち",
                                    queued_at="2026-12-20T09:00:00+09:00"))
        self.assertEqual(self.quiet(stages.work, self.ws, goalie), 1)
        self.assertEqual(stages.read_run(path)["state"], "失敗")

    def test_detach_starts_a_worker_only_when_something_waits(self):
        with patch("subprocess.Popen") as popen:
            self.assertEqual(self.quiet(stages.detach, self.ws, Path(goalie.__file__)), 0)
            popen.assert_not_called()
            stages.write_run(self.ws / stages.RUNS / "harvest.json",
                             dict(run_id="r1", key="harvest", stage="harvest", commands=[], state="待ち",
                                  queued_at="2026-12-20T09:00:00+09:00"))
            popen.return_value.pid = 4242
            self.assertEqual(self.quiet(stages.detach, self.ws, Path(goalie.__file__)), 0)
            argv = popen.call_args[0][0]
            self.assertEqual(argv[-3:], ["worker", "--dir", str(self.ws)])

    def test_intake_commands_come_from_config(self):
        self.configure(intake={"teams": ["C:/raw/teams"], "mail": [], "wiki": "C:/Vault/llm-wiki",
                               "allow": ["teams/general"], "me": ["にっと"]})
        (key, name, commands, rule), = stages.slow_stages(self.ws, stages.read_config(self.ws))
        self.assertEqual((key, rule), ("intake", {"every_min": 5}))
        self.assertEqual([c[0] for c in commands], ["intake_adapters", "intake_archive", "intake_mark"])
        self.assertIn("--teams=C:/raw/teams", commands[0])
        self.assertEqual(commands[2][-2:], ["--me", "にっと"])


if __name__ == "__main__":
    unittest.main()
