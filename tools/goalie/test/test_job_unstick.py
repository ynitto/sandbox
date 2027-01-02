"""system jobs close（以前の job unstick）: 動いていない取りかかり中の依頼を、人が確かめて閉じる。next と system jobs show は待ちの理由を出す。"""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import os
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import goalie  # noqa: E402
import job_unstick
import posts_mark as pm
import runner
from test_event_triage import Base, NOW


def age(path, seconds):
    old = time.time() - seconds
    os.utime(path, (old, old))


class UnstickTests(Base):
    def setUp(self):
        super().setUp()
        self.prepare()
        self.post("p", "t", "山田さん、確認をお願いします。", posted=self.at(-30))
        self.sync()
        self.mark = pm.run(self.ws, ["山田"], now=NOW)["submitted"]["job_id"]
        # 印付けを Copilot が取ったまま、作業セッションが落ちた状態にする。
        self.assertEqual(runner.claim_next(self.box), self.mark)
        self.running = self.box / "running" / f"{self.mark}.md"
        age(self.running, 3 * 3600)
        self.normal = runner.submit(self.box, "通常の依頼")

    def cli(self, *args):
        out, err = StringIO(), StringIO()
        moved = {"unstick": ["system", "jobs", "close"], "status": ["system", "jobs", "show"]}
        command = [*moved[args[0]], *args[1:]] if args[0] in moved else ["job", *args]
        with redirect_stdout(out), redirect_stderr(err):
            code = goalie.main([*command, "--dir", str(self.ws)])
        return code, out.getvalue(), err.getvalue()

    def token(self):
        code, out, err = self.cli("unstick", "--id", self.mark)
        self.assertEqual(code, 0, err)
        return next(line.split(": ", 1)[1] for line in out.splitlines() if line.startswith("確認番号: "))

    def test_stuck_mark_blocks_hub_and_unstick_releases_it(self):
        # 結果不明の印付けはやり直さず保留になり、同じ振り先（ハブ）の通常依頼を待たせ続ける。
        self.assertIsNone(runner.claim_next(self.box))
        self.assertTrue((self.box / "held" / "unknown" / f"{self.mark}.md").exists())
        code, out, _ = self.cli("status")
        self.assertEqual(code, 0)
        self.assertIn("待ちの理由:", out)
        self.assertIn(self.mark, out)
        self.assertIn("結果不明で保留中", out)
        self.assertIn("system jobs close", out)
        code, out, _ = self.cli("unstick")
        self.assertEqual(code, 0)
        self.assertIn(self.mark, out)
        self.assertIn("後ろで待つ pending 1 件", out)
        token = self.token()
        self.assertEqual(self.cli("unstick", "--id", self.mark, "--confirm", token)[0], 0)
        self.assertFalse(self.running.exists())
        self.assertTrue((self.box / "done" / f"{self.mark}.md").exists())
        self.assertFalse((self.box / "held" / "unknown" / f"{self.mark}.md").exists())
        self.assertEqual(runner.report_outcome(self.box / "results" / f"{self.mark}.md"), "failed")
        # 閉じるだけで、次の依頼は取り出さない。
        self.assertTrue((self.box / "pending" / f"{self.normal}.md").exists())
        self.assertEqual(runner.claim_next(self.box), self.normal)
        # 回収側は失敗として受け取り、同じ投稿を出し直す。
        result = pm.run(self.ws, ["山田"], now=NOW)
        self.assertEqual(result["collected"]["state"], "failed")
        self.assertNotEqual(result["submitted"]["job_id"], self.mark)

    def test_next_explains_the_wait_on_stderr_only(self):
        runner.claim_next(self.box)   # 保留にする
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = runner.main(["next", "--dir", str(self.ws), "--stay", "0"])
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue(), "なし\n")
        self.assertIn(self.mark, err.getvalue())
        self.assertIn("system jobs close", err.getvalue())

    def test_confirmation_refuses_changed_or_finished_job(self):
        token = self.token()
        self.running.write_text(self.running.read_text(encoding="utf-8") + "\n", encoding="utf-8")
        age(self.running, 3 * 3600)
        self.assertNotEqual(self.cli("unstick", "--id", self.mark, "--confirm", token)[0], 0)
        self.assertTrue(self.running.exists())
        token = self.token()
        self.assertTrue(runner.finish(self.box, self.mark, "ok", "済みました"))
        self.assertNotEqual(self.cli("unstick", "--id", self.mark, "--confirm", token)[0], 0)
        self.assertEqual(runner.report_outcome(self.box / "results" / f"{self.mark}.md"), "ok")

    def test_recent_job_is_not_closed(self):
        age(self.running, 60)
        code, _, err = self.cli("unstick", "--id", self.mark)
        self.assertNotEqual(code, 0)
        self.assertIn("動いている途中", err)
        self.assertTrue(self.running.exists())

    def test_confirm_needs_id_and_unknown_id_fails(self):
        self.assertNotEqual(self.cli("unstick", "--confirm", "0" * 16)[0], 0)
        code, _, err = self.cli("unstick", "--id", self.normal)
        self.assertNotEqual(code, 0)
        self.assertIn("ありません", err)

    def test_copilot_hook_does_not_allow_unstick(self):
        command = runner.self_command("python", self.ws, None).replace("<CMD>", "unstick")
        reason = []
        self.assertFalse(goalie.evaluation_job_command(self.ws, self.ws, command, {}, workspace=True, reason=reason))
        self.assertTrue(reason)

    def test_blocker_lines_skip_fresh_work(self):
        age(self.running, 60)
        self.assertEqual(runner.blocker_lines(self.box, str(self.ws)), [])
        age(self.running, job_unstick.MIN_AGE + 60)
        self.assertEqual(len(runner.blocker_lines(self.box, str(self.ws))), 1)


class PendingReasonTests(Base):
    """running が空でも pending を取らないとき、取り出せない理由を見せる（読むだけ）。"""

    cli = UnstickTests.cli

    def setUp(self):
        super().setUp()
        self.prepare()
        self.post("p", "t", "山田さん、確認をお願いします。", posted=self.at(-30))
        self.sync()
        self.mark = pm.run(self.ws, ["山田"], now=NOW)["submitted"]["job_id"]

    def split_ledgers(self):
        import posts
        old = self.ws / posts.OLD_MARKS_LEDGER
        old.parent.mkdir(parents=True, exist_ok=True)
        old.write_text("{}", encoding="utf-8")
        new = self.ws / posts.MARKS_LEDGER
        if not new.exists():
            new.write_text("{}", encoding="utf-8")

    def test_reasons_are_read_only_and_match_claim(self):
        self.split_ledgers()
        before = sorted(p.name for p in (self.box / "pending").iterdir())
        [(name, why)] = runner.pending_reasons(self.box, str(self.ws))
        self.assertEqual(name, self.mark)
        self.assertIn("印台帳", why)
        self.assertEqual(sorted(p.name for p in (self.box / "pending").iterdir()), before)
        self.assertIsNone(runner.claim_next(self.box))

    def test_show_and_next_explain_unclaimable_pending(self):
        self.split_ledgers()
        code, out, _ = self.cli("status")
        self.assertEqual(code, 0)
        self.assertIn("取り出せない pending:", out)
        self.assertIn(f"{self.mark}: 新旧の印台帳", out)
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = runner.main(["next", "--dir", str(self.ws), "--stay", "0"])
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue(), "なし\n")
        self.assertIn("どれも今は取り出せません", err.getvalue())
        self.assertIn(self.mark, err.getvalue())

    def test_busy_destination_is_named(self):
        pending = self.box / "pending" / f"{self.mark}.md"
        aside = self.box / "tmp" / pending.name
        pending.rename(aside)
        other = runner.submit(self.box, "先に動いている依頼")
        self.assertEqual(runner.claim_next(self.box), other)
        aside.rename(pending)
        reasons = dict(runner.pending_reasons(self.box, str(self.ws)))
        self.assertIn(other, reasons.get(self.mark) or "")

    def test_claimable_job_hides_the_wait_lines(self):
        self.split_ledgers()
        runner.submit(self.box, "取り出せる依頼")
        self.assertEqual(runner.waiting_lines(self.box, str(self.ws)), [])


if __name__ == "__main__":
    unittest.main()
