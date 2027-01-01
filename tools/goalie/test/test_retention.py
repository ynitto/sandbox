"""古い記録の時限削除（goalie system prune・batch の retention 段）。"""
import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import discovery  # noqa: E402
import goalie  # noqa: E402
import retention  # noqa: E402
import stages  # noqa: E402
import state_store  # noqa: E402

DAY = 86400


class RetentionTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.hub = Path(temporary.name).resolve() / "hub"
        self.box = self.hub / ".copilot-jobs"
        self.meta = self.hub / ".goalie"
        self.meta.mkdir(parents=True)
        self.now = time.time()

    def put(self, path, text="x", days=100):
        path = self.hub / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text if isinstance(text, str) else json.dumps(text), encoding="utf-8")
        os.utime(path, (self.now - days * DAY,) * 2)
        return path

    def job(self, name, days=100):
        return [self.put(f".copilot-jobs/done/{name}.md", "依頼", days),
                self.put(f".copilot-jobs/results/{name}.md", "status: ok\n\n報告\n", days)]

    def config(self, **values):
        self.put(".goalie/config/goalie.json", values, 0)

    def prune(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = goalie.main(["system", "prune", "--dir", str(self.hub), *args])
        return code, out.getvalue(), err.getvalue()

    def test_removes_every_file_of_an_old_finished_job_only_with_apply(self):
        old, recent = self.job("old"), self.job("recent", 10)
        old += [self.put(".copilot-jobs/" + name) for name in (
            "steps/old.json", "steps/old.lock", "steps/old.machine/a/b.txt", "tmp/old.t1.md", "held/unknown/old.md",
            "results/old.artifacts.json", "tickets/old.lock", "tickets/current/old.json")]
        old.append(self.put(".copilot-jobs/tickets/t1.json", {"job_id": "old"}))
        lock = self.put(".copilot-jobs/tmp/export-results.lock")
        code, out, _ = self.prune()
        self.assertEqual(code, 0)
        self.assertIn(f"済んだ依頼と結果: {len(old)} 件", out)
        self.assertIn("自動では消さないもの", out)
        self.assertTrue(all(path.exists() for path in old))
        self.assertEqual(self.prune("--apply")[0], 0)
        self.assertFalse([path for path in old if path.exists()])
        self.assertFalse((self.box / "steps/old.machine").exists())
        self.assertTrue(all(path.exists() for path in (*recent, lock)))

    def test_keeps_old_jobs_that_are_still_needed(self):
        kept = []
        for state in ("pending", "running", "dispatched"):
            kept += self.job("in-" + state) + [self.put(f".copilot-jobs/{state}/in-{state}.md")]
        kept += self.job("asked") + [self.put(".copilot-jobs/attention/asked.json")]
        kept += self.job("mixed")[:1] + [self.put(".copilot-jobs/steps/mixed.json", days=5)]
        # 結果が消えると依頼を出し直すスレッド（active）は、受け取るまで残す。
        kept += self.job("th-1-t2") + self.job("ob-9")
        self.put(".goalie/threads/th-1.json", {"active": True, "job": "th-1-t2"})
        self.put(".goalie/requests/ob-9.json", "{壊れた")
        self.put(".goalie/threads/th-2.json", {"active": False, "job": "th-2-t1"})
        gone = self.job("th-2-t1")
        self.assertEqual(self.prune("--apply")[0], 0)
        self.assertTrue(all(path.exists() for path in kept))
        self.assertFalse(any(path.exists() for path in gone))

    def test_keeps_results_until_exported_and_does_not_reopen_them_afterwards(self):
        outbox = self.hub.parent / "outbox"
        outbox.mkdir()
        ledger = self.put("submitted.json", {"r1": {"job": "sent"}, "r2": {"job": "waiting"}})
        self.config(run={"outbox": str(outbox), "ledger": str(ledger)})
        exported = {"r1": {"job_id": "sent", "status": "ok", "path": "x", "exported_at": "2026-01-01T00:00:00+00:00"}}
        self.put(".copilot-jobs/exported-results.json", exported)
        sent, waiting = self.job("sent"), self.job("waiting")
        self.assertEqual(self.prune("--apply")[0], 0)
        self.assertFalse(any(path.exists() for path in sent))
        self.assertTrue(all(path.exists() for path in waiting))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = goalie.main(["system", "jobs", "export", "--dir", str(self.hub), "--ledger", str(ledger), "--outbox", str(outbox)])
        summary = json.loads(out.getvalue())
        self.assertEqual((code, summary["skipped"], summary["exported"], summary["pending"]), (0, ["r1"], ["r2"], []))

        ledger.write_text("{壊れた", encoding="utf-8")
        old = self.job("later")
        code, _, err = self.prune("--apply")
        self.assertEqual(code, 1)
        self.assertIn("確かめられないので残しました", err)
        self.assertTrue(all(path.exists() for path in old))

    @unittest.skipIf(os.name == "nt", "リンクの作成に権限が要る")
    def test_does_not_follow_links(self):
        outside = self.put("../outside/old.md")
        self.box.mkdir()
        (self.box / "done").symlink_to(outside.parent, target_is_directory=True)
        self.assertEqual(self.prune("--apply")[0], 0)
        self.assertTrue(outside.exists())

    def test_trims_workspace_records_and_keeps_ledgers(self):
        gone = [self.put(".goalie/" + name, "{}") for name in (
            "outbox-done/a.json", "discovery/outbox-done/a.json", "works/w1/outbox-done/a.json", "dropped/a.json",
            "archive/w2/hook.jsonl", "hook.1.jsonl")]
        kept = [self.put(name, "{}") for name in (
            "journal.jsonl", ".goalie/discovery/proposals/p1.json", ".goalie/discovery/history.jsonl",
            ".goalie/backups/a.zip", ".goalie/works/w1/journal.jsonl", "notes/a.md")]
        runs = [self.put(f".goalie/runs/m/r{n}.json", "{}", 200 - n) for n in range(retention.RUNS_KEEP + 3)]
        with patch.object(retention.routines, "load_registry", return_value={"m": {"recent": [{"id": "r1"}]}}):
            self.assertEqual(self.prune("--apply")[0], 0)
        self.assertFalse([path for path in gone if path.exists()])
        self.assertTrue(all(path.exists() for path in kept))
        self.assertEqual([path.stem for path in runs if not path.exists()], ["r0", "r2"])

    def test_switches_the_hook_log_and_discovery_still_reads_it(self):
        def rows(days):
            return "".join(json.dumps({"at": goalie.iso(self.now - days * DAY), "tool": "shell", "decision": "deny",
                                       "why": "禁止: x"}, ensure_ascii=False) + "\n" for _ in range(5))
        log = self.put(".goalie/hook.jsonl", rows(100) + rows(1), 0)
        self.assertEqual(self.prune("--apply")[0], 0)
        self.assertFalse(log.exists())
        self.assertTrue((self.meta / "hook.1.jsonl").exists())
        self.put(".goalie/hook.jsonl", rows(1), 0)
        signals = discovery.operations([self.hub], discovery.dt.datetime.fromtimestamp(self.now).astimezone())
        self.assertEqual([row["kind"] for row in signals], ["hook_deny_frequent"])
        self.assertEqual(self.prune("--apply")[0], 0)
        self.assertTrue(log.exists())   # 新しい記録は切り替えない

    def test_shrinks_state_events_without_changing_the_state(self):
        def at(days):
            return state_store._iso(self.now - days * DAY)
        events = [{"v": 1, "at": at(300), "op": "snapshot", "state": {"n": 0, "long": "x" * 1000}},
                  {"v": 1, "at": at(200), "op": "snapshot", "state": {"n": 1}},
                  {"v": 1, "at": at(150), "op": "update", "changes": {"n": 2}, "removed": []},
                  {"v": 1, "at": at(5), "op": "snapshot", "state": {"n": 3}},
                  {"v": 1, "at": at(1), "op": "update", "changes": {"m": 4}, "removed": []}]
        path = self.put(".goalie/state-events.jsonl", "".join(json.dumps(row) + "\n" for row in events), 0)
        before = state_store.rebuild(self.hub)
        self.prune()
        self.assertEqual(len(path.read_text().splitlines()), 5)
        self.assertEqual(self.prune("--apply")[0], 0)
        self.assertEqual([json.loads(line) for line in path.read_text().splitlines()], events[1:])
        self.assertEqual(state_store.rebuild(self.hub), before)
        self.assertFalse((self.meta / "lock").exists())

    def test_trims_the_engine_ledger(self):
        self.put(".copilot-jobs/kiro-credits.json", {
            "a" * 64: {"day": "2020-01-01", "charge": 1, "state": "failed", "reason": "kiro_failed"},
            "b" * 64: {"day": time.strftime("%Y-%m-%d", time.gmtime()), "charge": 1, "state": "failed", "reason": "kiro_failed"}})
        code, _, err = self.prune("--apply")
        self.assertEqual(code, 0, err)
        self.assertEqual(list(json.loads((self.box / "kiro-credits.json").read_text())), ["b" * 64])

    def test_settings_control_the_daily_stage_and_mistakes_delete_nothing(self):
        def stage(config):
            return [spec for spec in stages.batch_stages(self.hub, config) if spec[0] == "retention"]
        self.assertEqual(stage({}), [])   # 未設定は自動では消さない
        (_, _, commands, rule), = stage({"retention": {"enabled": True}, "harvest": {"goals": [str(self.hub), "/goal"]}})
        self.assertEqual(commands, [["goalie", "system", "prune", "--dir", str(self.hub), "--apply"],
                                    ["goalie", "system", "prune", "--dir", "/goal", "--days", "90", "--apply"]])
        self.assertEqual(rule["at"], "03:30")
        self.assertEqual(stage({"retention": {"enabled": False}}), [])
        old = self.job("old")
        for value in ({"days": 1}, {"days": "90"}, {"days": True}, {"enabled": "no"}, []):
            with self.subTest(value):
                self.assertEqual(len(stage({"retention": value})), 1)
                self.config(retention=value)
                self.assertEqual(self.prune("--apply")[0], 2)
                self.assertTrue(all(path.exists() for path in old))
        self.assertEqual(stage({"retention": {"days": 120}}), [])
        self.config(retention={"days": 120})
        self.assertEqual(self.prune("--apply")[0], 0)
        self.assertTrue(all(path.exists() for path in old))
        self.assertEqual(self.prune("--apply", "--days", "30")[0], 0)
        self.assertFalse(any(path.exists() for path in old))

    def test_preview_all_counts_hub_and_goals_and_reports_problems(self):
        self.job("hub-old")
        goal = self.hub.parent / "goal"
        (goal / ".copilot-jobs/done").mkdir(parents=True)
        old = goal / ".copilot-jobs/done/goal-old.md"
        old.write_text("依頼", encoding="utf-8")
        result = goal / ".copilot-jobs/results/goal-old.md"
        result.parent.mkdir(parents=True, exist_ok=True)
        result.write_text("status: ok\n\n報告\n", encoding="utf-8")
        os.utime(old, (self.now - 40 * DAY,) * 2)
        os.utime(result, (self.now - 40 * DAY,) * 2)
        config = {"retention": {"days": 30}, "harvest": {"goals": [str(self.hub), str(goal)]}}
        count, oldest, days, problems = retention.preview_all(self.hub, config)
        self.assertEqual(days, 30)
        self.assertGreaterEqual(count, 4)
        self.assertNotEqual(oldest, "なし")
        self.assertEqual(problems, [])
        hub_only, _, _ = retention.preview(self.hub, {"retention": {"days": 30}})
        self.assertLess(hub_only, count)
        missing = {"retention": {"days": 30}, "harvest": {"goals": [str(self.hub.parent / "missing")]}}
        _, _, days, problems = retention.preview_all(self.hub, missing)
        self.assertEqual(days, 30)
        self.assertTrue(problems)


if __name__ == "__main__":
    unittest.main()
