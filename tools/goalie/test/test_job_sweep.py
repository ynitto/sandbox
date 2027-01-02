"""system jobs withdraw（以前の job sweep）の CLI と次回の回収を実物のバッチで確かめる。"""
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
import unittest

import event_triage as ft
import goalie
import posts_mark as pm
import runner
from test_event_triage import Base, NOW


class SweepTests(Base):
    def setUp(self):
        super().setUp()
        self.prepare()
        self.post("p", "t", "山田さん、確認をお願いします。", posted=self.at(-30))
        self.sync()
        self.mark = pm.run(self.ws, ["山田"], now=NOW)["submitted"]["job_id"]
        self.triage = ft.run(self.ws, ["山田"], now=NOW)["submitted"]["job_id"]
        self.teams = runner.submit(self.box, "通常の依頼", job_id="teams-tm-1798536010608")
        self.manual = runner.submit(self.box, "同名だが手動依頼", label="posts-mark")

    def cli(self, *args):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = goalie.main(["system", "jobs", "withdraw", "--dir", str(self.ws), *args])
        return code, out.getvalue(), err.getvalue()

    def pending(self, job):
        return self.box / "pending" / f"{job}.md"

    def preview(self, *args):
        code, out, err = self.cli(*args)
        self.assertEqual(code, 0, err)
        return next(line.split(": ", 1)[1] for line in out.splitlines() if line.startswith("確認番号: "))

    def test_only_generated_pending_withdraw_and_regenerate(self):
        token = self.preview()
        before = {job: self.pending(job).read_bytes() for job in (self.mark, self.triage, self.teams, self.manual)}
        self.assertEqual(self.cli("--confirm", token)[0], 0)
        for job in (self.mark, self.triage):
            self.assertFalse(self.pending(job).exists())
            saved = self.box / "tmp" / f"{job}.operator-withdrawn.md"
            self.assertEqual(saved.read_bytes(), before[job])
        for job in (self.teams, self.manual):
            self.assertEqual(self.pending(job).read_bytes(), before[job])
        self.assertNotEqual(self.cli("--confirm", token)[0], 0)
        m = pm.run(self.ws, ["山田"], now=NOW)
        t = ft.run(self.ws, ["山田"], now=NOW)
        self.assertEqual(m["collected"]["state"], "unsent")
        self.assertEqual(t["collected"]["state"], "unsent")
        self.assertNotEqual(m["submitted"]["job_id"], self.mark)
        self.assertNotEqual(t["submitted"]["job_id"], self.triage)
        self.assertEqual(pm.load_ledger(self.ws)["attempts"], {})
        self.assertEqual(ft.load_ledger(self.ws)["attempts"], {})

    def test_confirmation_refuses_changed_or_claimed_job(self):
        token = self.preview()
        p = self.pending(self.triage)
        p.write_text(p.read_text(encoding="utf-8") + "change", encoding="utf-8")
        self.assertNotEqual(self.cli("--confirm", token)[0], 0)
        self.assertTrue(self.pending(self.mark).exists())
        token = self.preview()
        # 先に実行が始まった方は取り下げない。
        self.pending(self.mark).rename(self.box / "running" / f"{self.mark}.md")
        self.assertNotEqual(self.cli("--confirm", token)[0], 0)
        self.assertTrue(self.pending(self.triage).exists())

    def test_held_missing_can_withdraw_but_result_unknown_cannot(self):
        for reason, job in (("missing", self.mark), ("unknown", self.triage)):
            path = self.box / "held" / reason / f"{job}.md"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        token = self.preview()
        self.assertEqual(self.cli("--confirm", token)[0], 0)
        self.assertTrue(self.pending(self.triage).exists())
        self.assertFalse(self.pending(self.mark).exists())

    def test_result_or_existing_retreat_is_not_overwritten(self):
        path = self.box / "results" / f"{self.mark}.md"
        path.write_text("status: ok", encoding="utf-8")
        token = self.preview()
        target = self.box / "tmp" / f"{self.triage}.operator-withdrawn.md"
        target.write_text("older", encoding="utf-8")
        self.assertNotEqual(self.cli("--confirm", token)[0], 0)
        self.assertEqual(target.read_text(encoding="utf-8"), "older")
        self.assertTrue(self.pending(self.mark).exists())
        self.assertTrue(self.pending(self.triage).exists())

    def test_running_batch_lock_refuses(self):
        with pm.LedgerLock(self.ws):
            self.assertNotEqual(self.cli()[0], 0)
        self.assertTrue(self.pending(self.mark).exists())

    def test_different_kind_cannot_use_token(self):
        token = self.preview("--kind", "posts-mark")
        self.assertNotEqual(self.cli("--kind", "event-triage", "--confirm", token)[0], 0)
        self.assertEqual(self.cli("--kind", "posts-mark", "--confirm", token)[0], 0)
        self.assertFalse(self.pending(self.mark).exists())
        self.assertTrue(self.pending(self.triage).exists())
