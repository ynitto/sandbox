"""goalie run（薄い起動係）と、Vault に書くのは vault 段だけという決まりを確かめる。Dagu・Obsidian は使わない。"""
import contextlib
import io
import json
import unittest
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


if __name__ == "__main__":
    unittest.main()
