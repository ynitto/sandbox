"""実行ブロックの台帳・例外登録（execution_exceptions）と check_gate の期限・再照合。

架空のデータだけを使う。例外は承認台帳への期限・理由付き登録であり、policy ∩ deny を迂回しない。
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import check_gate  # noqa: E402
import execution_exceptions as ee  # noqa: E402
import runner as job  # noqa: E402
import setup_wizard  # noqa: E402

NOW = datetime(2026, 12, 27, tzinfo=timezone.utc)


class ExecutionExceptionsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.hub, self.dest, self.vault = root / "hub", root / "app", root / "vault"
        for folder in (self.hub, self.dest, self.vault):
            folder.mkdir(parents=True)
        self.box = self.hub / job.BOX_NAME
        self.box.mkdir(parents=True)
        self.py = "python3" if shutil.which("python3") else "python"
        (self.dest / "checks").mkdir()
        (self.dest / "checks" / "check.py").write_text("print('ok')\n", encoding="utf-8")
        self.spec = {"command": self.py, "args": ["checks/check.py"], "timeout_sec": 30}
        self.policy()
        # 詳細ノート（Wiki の private/ 配下）の置き場所
        config = self.hub / ".goalie" / "obsidian.json"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"vault": str(self.vault), "wiki_dir": "llm-wiki"}), encoding="utf-8")

    def policy(self, rules=None, deny=None):
        rules = rules if rules is not None else [
            {"id": "check-py", "argv": [self.py, "checks/check.py"], "target": "app",
             "timeout_sec": 60, "read_only": True, "path_args": [1]}]
        (self.box / check_gate.POLICY_NAME).write_text(
            json.dumps({"schema": 1, "rules": rules, "deny": deny or []}), encoding="utf-8")

    def proposal(self, **over):
        args = dict(machine="secret-machine", source="workflow.yaml", files_digest="v1",
                    target="app", workdir=self.dest, checks={"work": self.spec})
        args.update(over)
        return check_gate.propose(self.box, **args)

    def block(self, **over):
        args = dict(machine="secret-machine", target="app", state="work", source="workflow.yaml",
                    files_digest="v1", argv=[self.py, "checks/check.py"], reason_code="unapproved",
                    reason="承認されていません", visibility="private", stopped=True, now=NOW)
        args.update(over)
        return ee.record_block(self.box, **args)

    def register(self, **over):
        args = dict(proposal=self.proposal(), reason="この版で実行してよい", days=30, now=NOW)
        args.update(over)
        return ee.register_exception(self.box, **args)

    def test_blocks_aggregate_by_target_reason_and_version(self):
        for _ in range(3):
            entry = self.block()
        self.assertEqual(entry["count"], 3)
        blocks = ee.visible_blocks(self.box, NOW)
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0]["count"], 3)
        self.block(reason_code="deny")          # 理由が違えば別件
        self.block(files_digest="v2")           # 版が違えば別件
        self.assertEqual(len(ee.visible_blocks(self.box, NOW)), 3)

    def test_suggests_registration_after_three_blocks_without_auto_registering(self):
        for _ in range(3):
            self.block()
        note = ee.render_note(self.box, NOW)
        self.assertIn("おすすめ", note)
        self.assertIn("自動では登録しません", note)
        self.assertEqual(ee.list_exceptions(self.box, NOW), [])

    def test_checkbox_in_detail_note_registers_exception(self):
        self.block()
        path = ee.write_note(self.hub, self.box, NOW)
        self.assertIsNotNone(path)
        self.assertIn("private", path.parts)   # 詳細は非共有の置き場所
        text = path.read_text(encoding="utf-8")
        text = text.replace("- [ ] 例外として登録する（7 日）", "- [x] 例外として登録する（7 日）")
        text = text.replace("secret-machine の検査をこの版で実行してよい", "理由は確認済み")
        path.write_text(text, encoding="utf-8")
        result = ee.sync_note(self.hub, self.box, lambda block: self.proposal(), NOW)
        self.assertEqual(result["registered"], 1)
        (item,) = ee.list_exceptions(self.box, NOW)
        self.assertEqual(item["state"], "有効")
        self.assertEqual(item["reason"], "理由は確認済み")
        self.assertEqual(item["days"], 7)
        approval = check_gate.find_approval(self.box, "workflow.yaml", "v1", "app", NOW)
        self.assertIsNotNone(approval)
        self.assertEqual(check_gate.exception_of(approval)["id"], item["id"])
        self.assertEqual(ee.visible_blocks(self.box, NOW), [])   # 解消済みは表示しない

    def test_expired_exception_returns_to_pending(self):
        item = self.register(days=7)
        later = NOW + timedelta(days=8)
        self.assertIsNone(check_gate.find_approval(self.box, "workflow.yaml", "v1", "app", later))
        self.assertIsNotNone(check_gate.find_expired_exception(self.box, "workflow.yaml", "v1", "app", later))
        approval = check_gate.load_approvals(self.box)[0]
        with self.assertRaises(check_gate.GateError) as caught:
            check_gate.effective(self.box, approval, "work", self.spec, "app", self.dest, now=later)
        self.assertEqual(caught.exception.code, "exception-expired")
        self.assertEqual(ee.list_exceptions(self.box, later)[0]["state"],
                         "期限切れ（確認待ちに戻っています）")
        self.assertEqual(item["days"], 7)

    def test_revoke_removes_approval(self):
        item = self.register()
        self.assertTrue(ee.revoke_exception(self.box, item["id"], NOW))
        self.assertIsNone(check_gate.find_approval(self.box, "workflow.yaml", "v1", "app", NOW))
        self.assertEqual(ee.list_exceptions(self.box, NOW)[0]["state"], "取り消し済み")

    def test_rejection_suppresses_until_version_changes(self):
        entry = self.block()
        self.assertTrue(ee.reject_block(self.box, entry["key"], entry["version"], NOW))
        self.assertEqual(ee.visible_blocks(self.box, NOW), [])
        self.assertEqual(ee.today_line(self.box, NOW), "")
        self.block(files_digest="v2")   # 版が変われば再表示
        self.assertEqual(len(ee.visible_blocks(self.box, NOW)), 1)

    def test_private_titles_never_reach_shared_side(self):
        self.block()
        line = ee.today_line(self.box, NOW)
        self.assertIn("要確認", line)          # 頼んだ作業が止まっているので目立つ表示
        self.assertIn("1 件", line)
        for secret in ("secret-machine", "workflow.yaml", "checks/check.py", "app"):
            self.assertNotIn(secret, line)
        # 詳細ノートは非共有側なので題名を出してよい
        self.assertIn("secret-machine", ee.render_note(self.box, NOW))

    def test_execution_via_exception_is_recorded(self):
        item = self.register()
        approval = check_gate.find_approval(self.box, "workflow.yaml", "v1", "app", NOW)
        condition = check_gate.effective(
            self.box, approval, "work", self.spec, "app", self.dest, visibility="private",
            version=ee.version_of("workflow.yaml", "v1", "app"), now=NOW)
        self.assertEqual(condition["exception_id"], item["id"])
        result = check_gate.run(condition, self.dest)
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["exception_id"], item["id"])
        ee.record_execution(self.box, exception_id=result["exception_id"],
                            approval_id=result["approval_id"], machine="secret-machine",
                            target="app", state="work", status=result["status"], now=NOW)
        (record,) = ee.executions(self.box)
        self.assertEqual(record["exception_id"], item["id"])
        self.assertEqual(record["status"], "passed")
        self.assertIn("例外で実行した記録", ee.render_note(self.box, NOW))

    def test_version_and_visibility_mismatch_block_execution(self):
        self.register()
        approval = check_gate.find_approval(self.box, "workflow.yaml", "v1", "app", NOW)
        with self.assertRaises(check_gate.GateError) as caught:
            check_gate.effective(self.box, approval, "work", self.spec, "app", self.dest,
                                 visibility="private", version="stale", now=NOW)
        self.assertEqual(caught.exception.code, "version-mismatch")
        with self.assertRaises(check_gate.GateError) as caught:
            check_gate.effective(self.box, approval, "work", self.spec, "app", self.dest,
                                 visibility="public",
                                 version=ee.version_of("workflow.yaml", "v1", "app"), now=NOW)
        self.assertEqual(caught.exception.code, "visibility-mismatch")

    def test_stale_note_checkbox_does_not_register(self):
        entry = self.block()
        path = ee.write_note(self.hub, self.box, NOW)
        text = path.read_text(encoding="utf-8").replace(
            "- [ ] 例外として登録する（30 日（既定））", "- [x] 例外として登録する（30 日（既定））")
        path.write_text(text, encoding="utf-8")
        # 版が変わった proposal では登録しない
        result = ee.sync_note(self.hub, self.box,
                              lambda block: self.proposal(files_digest="v2"), NOW)
        self.assertEqual(result["registered"], 0)
        self.assertEqual(result["skipped"], [entry["key"]])
        self.assertEqual(ee.list_exceptions(self.box, NOW), [])

    def test_exception_never_bypasses_policy_deny_or_executor_rules(self):
        cases = []
        self.policy(rules=[])                                   # policy に当たる規則が無い
        cases.append(self.proposal())
        self.policy(deny=[[self.py, "checks/check.py"]])        # deny
        cases.append(self.proposal())
        self.policy(rules=[{"id": "m", "argv": ["make", "check"], "target": "app",
                            "timeout_sec": 60, "read_only": True, "path_args": []}])
        cases.append(self.proposal(checks={"work": {"command": "make", "args": ["check"],
                                                    "timeout_sec": 30}}))   # runner
        self.policy(rules=[{"id": "u", "argv": ["my-check", "report.md"], "target": "app",
                            "timeout_sec": 60, "read_only": True, "path_args": [1]}])
        cases.append(self.proposal(checks={"work": {"command": "my-check", "args": ["report.md"],
                                                    "timeout_sec": 30}}))   # dedicated 宣言なし
        for proposal in cases:
            self.assertTrue(proposal["problems"], proposal)
            with self.assertRaises(check_gate.GateError):
                ee.register_exception(self.box, proposal=proposal, reason="x", now=NOW)
        self.assertEqual(check_gate.load_approvals(self.box), [])

    def test_no_allow_all_switch_and_days_are_bounded(self):
        with self.assertRaises(check_gate.GateError):
            self.register(days=3650)
        self.assertEqual(ee.DAY_CHOICES, (7, 30, 90))
        self.assertEqual(ee.DEFAULT_DAYS, 30)

    def test_resolved_block_disappears_from_today(self):
        self.block()
        self.assertIn("要確認", ee.today_line(self.box, NOW))
        ee.resolve_blocks(self.box, source="workflow.yaml", files_digest="v1", target="app",
                          state="work", now=NOW)
        self.assertEqual(ee.visible_blocks(self.box, NOW), [])
        self.assertEqual(ee.today_line(self.box, NOW), "")

    def test_wizard_approve_checks_does_not_delete_or_add_exceptions(self):
        self.register()
        before = (self.box / ee.LEDGER_NAME).read_text(encoding="utf-8")
        approvals_before = (self.box / check_gate.APPROVALS_NAME).read_text(encoding="utf-8")
        code = setup_wizard.approve_checks(setup_wizard.Options(yes=True, hub=str(self.hub)))
        self.assertEqual(code, 0)
        self.assertEqual((self.box / ee.LEDGER_NAME).read_text(encoding="utf-8"), before)
        self.assertEqual((self.box / check_gate.APPROVALS_NAME).read_text(encoding="utf-8"),
                         approvals_before)
        self.assertIn("execution_exceptions.py", setup_wizard.GOALIE_MODULES)


if __name__ == "__main__":
    unittest.main()
