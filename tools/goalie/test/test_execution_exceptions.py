"""実行ブロックの台帳・例外登録（execution_exceptions）と check_gate の期限・再照合。

架空のデータだけを使う。例外は承認台帳への期限・理由付き登録であり、policy ∩ deny を迂回しない。
詳細ノート（Vault）のチェックは申請だけで、確定はウィザードの対話だけ。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import check_gate  # noqa: E402
import execution_exceptions as ee  # noqa: E402
import runner as job  # noqa: E402
import setup_wizard  # noqa: E402

NOW = datetime(2026, 12, 27, tzinfo=timezone.utc)
SEVEN = "- [ ] 例外登録を申請する（7 日）"


class ExecutionExceptionsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.root = root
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

    # ------------------------------------------------------------ 部品
    def policy(self, rules=None, deny=None, enabled=True):
        rules = rules if rules is not None else [
            {"id": "check-py", "argv": [self.py, "checks/check.py"], "target": "app",
             "timeout_sec": 60, "read_only": True, "path_args": [1]}]
        data = {"schema": 1, "rules": rules, "deny": deny or []}
        if enabled:
            data[ee.ENABLE_KEY] = True
        (self.box / check_gate.POLICY_NAME).write_text(json.dumps(data), encoding="utf-8")

    def proposal(self, **over):
        args = dict(machine="secret-machine", source="workflow.yaml", files_digest="v1",
                    target="app", workdir=self.dest, checks={"work": self.spec})
        args.update(over)
        return check_gate.propose(self.box, **args)

    def fingerprint(self):
        return ee.proposal_fingerprint(self.proposal())

    def block(self, **over):
        args = dict(machine="secret-machine", target="app", state="work", source="workflow.yaml",
                    files_digest="v1", argv=[self.py, "checks/check.py"], reason_code="unapproved",
                    reason="承認されていません", visibility="private", stopped=True,
                    fingerprint=self.fingerprint(), now=NOW)
        args.update(over)
        return ee.record_block(self.box, **args)

    def register(self, **over):
        proposal = over.pop("proposal", None) or self.proposal()
        args = dict(proposal=proposal, reason="この版で実行してよい", days=30,
                    fingerprint=ee.proposal_fingerprint(proposal), now=NOW)
        args.update(over)
        return ee.register_exception(self.box, **args)

    def check_in_note(self, line=SEVEN, reason=None):
        path = ee.write_note(self.hub, self.box, NOW)
        self.assertIsNotNone(path)
        text = path.read_text(encoding="utf-8")
        self.assertIn(line, text)
        text = text.replace(line, line.replace("- [ ]", "- [x]"))
        if reason:
            text = text.replace("secret-machine の検査をこの版で実行してよい", reason)
        path.write_text(text, encoding="utf-8")
        return path, text

    def sync(self, proposer="current"):
        if proposer == "current":
            proposer = lambda block: self.proposal()   # noqa: E731
        return ee.sync_note(self.hub, self.box, proposer, NOW)

    def confirm(self, key):
        return ee.confirm_request(self.box, key, proposal=self.proposal(), shown_fingerprint=self.fingerprint(),
                                  now=NOW)

    def effective(self, approval, now=NOW):
        return check_gate.effective(self.box, approval, "work", self.spec, "app", self.dest, visibility="private",
                                    version=ee.version_of("workflow.yaml", "v1", "app"), now=now)

    # ------------------------------------------------------------ 集約・通知
    def test_blocks_aggregate_by_target_reason_and_version(self):
        for _ in range(3):
            entry = self.block()
        self.assertEqual(entry["count"], 3)
        blocks = ee.visible_blocks(self.box, NOW)
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0]["count"], 3)
        self.block(reason_code="deny")          # 理由が違えば別件
        self.block(files_digest="v2")           # 版が違えば別件
        self.block(fingerprint="other")         # コード一式の指紋が違えば別件
        self.assertEqual(len(ee.visible_blocks(self.box, NOW)), 4)

    def test_suggests_registration_after_three_blocks_without_auto_registering(self):
        for _ in range(3):
            self.block()
        note = ee.render_note(self.box, NOW)
        self.assertIn("おすすめ", note)
        self.assertIn("自動では登録しません", note)
        self.assertEqual(ee.list_exceptions(self.box, NOW), [])

    def test_note_check_is_only_a_request_and_wizard_confirms(self):
        entry = self.block()
        path, _ = self.check_in_note(reason="理由は確認済み")
        self.assertIn("private", path.parts)   # 詳細は非共有の置き場所
        result = self.sync()
        self.assertEqual(result["requested"], 1)
        # チェックだけでは承認にならない
        self.assertEqual(check_gate.load_approvals(self.box), [])
        self.assertEqual(ee.list_exceptions(self.box, NOW), [])
        (request,) = ee.pending_requests(self.box)
        self.assertEqual(request["days"], 7)
        self.assertEqual(request["reason"], "理由は確認済み")
        self.assertIn("申請済み", ee.render_note(self.box, NOW))
        item = self.confirm(entry["key"])
        (listed,) = ee.list_exceptions(self.box, NOW)
        self.assertEqual(listed["state"], "有効")
        self.assertEqual(listed["days"], 7)
        approval = check_gate.find_approval(self.box, "workflow.yaml", "v1", "app", NOW)
        self.assertEqual(check_gate.exception_of(approval)["id"], item["id"])
        self.assertEqual(ee.pending_requests(self.box), [])
        # 登録しただけでは解消しない。実行直前の照合を通ったら解消
        self.assertEqual(len(ee.visible_blocks(self.box, NOW)), 1)
        self.effective(approval)
        ee.resolve_blocks(self.box, source="workflow.yaml", files_digest="v1", target="app", state="work", now=NOW)
        self.assertEqual(ee.visible_blocks(self.box, NOW), [])

    def test_wizard_never_confirms_without_terminal_or_with_yes(self):
        self.block()
        self.check_in_note()
        self.sync()
        with mock.patch.object(setup_wizard, "check_candidates",
                               return_value=[{"machine": "secret-machine", "target": "app",
                                              "proposal": self.proposal(), "checks": {}, "problems": []}]):
            with mock.patch.object(setup_wizard, "interactive", return_value=True), \
                    mock.patch("builtins.input", return_value="y") as asked:
                setup_wizard.review_exceptions(self.hub, self.box, setup_wizard.Options(yes=True))
            asked.assert_not_called()
            with mock.patch.object(setup_wizard, "interactive", return_value=False), \
                    mock.patch("builtins.input", return_value="y") as asked:
                setup_wizard.review_exceptions(self.hub, self.box, setup_wizard.Options())
            asked.assert_not_called()
        self.assertEqual(check_gate.load_approvals(self.box), [])
        self.assertEqual(len(ee.pending_requests(self.box)), 1)

    def test_wizard_confirms_on_terminal_and_rechecks_just_before(self):
        self.block()
        self.check_in_note()
        self.sync()
        candidates = lambda box: [{"machine": "secret-machine", "target": "app",  # noqa: E731
                                   "proposal": self.proposal(), "checks": {}, "problems": []}]
        with mock.patch.object(setup_wizard, "check_candidates", side_effect=candidates), \
                mock.patch.object(setup_wizard, "interactive", return_value=True), \
                mock.patch("builtins.input", side_effect=["y", "n"]), \
                mock.patch("builtins.print") as printed:
            setup_wizard.review_exceptions(self.hub, self.box, setup_wizard.Options())
        shown = "\n".join(str(c.args[0]) for c in printed.call_args_list if c.args)
        for word in ("対象", "コード一式の指紋", "許可規則 check-py", "期限: 7 日", "理由"):
            self.assertIn(word, shown)
        self.assertEqual(shown.count("コード一式の指紋"), 1)   # 一度だけ
        self.assertEqual([i["state"] for i in ee.list_exceptions(self.box, NOW)], ["有効"])

    def test_wizard_refuses_when_code_changes_between_display_and_confirm(self):
        self.block()
        self.check_in_note()
        self.sync()
        calls = []

        def candidates(box):
            calls.append(1)
            if len(calls) > 1:   # 表示の後、確定の直前に検査コードが変わった
                (self.dest / "checks" / "check.py").write_text("print('changed')\n", encoding="utf-8")
            return [{"machine": "secret-machine", "target": "app", "proposal": self.proposal(),
                     "checks": {}, "problems": []}]

        with mock.patch.object(setup_wizard, "check_candidates", side_effect=candidates), \
                mock.patch.object(setup_wizard, "interactive", return_value=True), \
                mock.patch("builtins.input", return_value="y"), mock.patch("builtins.print"):
            setup_wizard.review_exceptions(self.hub, self.box, setup_wizard.Options())
        self.assertEqual(check_gate.load_approvals(self.box), [])
        self.assertEqual(ee.pending_requests(self.box), [])   # 新しい確認に戻る

    # ------------------------------------------------------------ 指摘 1: 取消しの原子性
    def test_revoke_failure_is_fail_closed_and_resumable(self):
        item = self.register()
        with mock.patch.object(check_gate, "remove_approval", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                ee.revoke_exception(self.box, item["id"], NOW)
        # 途中で止まった取り消し: 承認台帳に残っていても実行しない
        self.assertIsNone(check_gate.find_approval(self.box, "workflow.yaml", "v1", "app", NOW))
        approval = check_gate.load_approvals(self.box)[0]
        with self.assertRaises(check_gate.GateError) as caught:
            self.effective(approval)
        self.assertEqual(caught.exception.code, "exception-revoked")
        self.assertTrue(ee.list_exceptions(self.box, NOW)[0]["state"].startswith("取り消し中"))
        # やり直すと続きから終わる（冪等）
        self.assertTrue(ee.revoke_exception(self.box, item["id"], NOW))
        self.assertEqual(check_gate.load_approvals(self.box), [])
        self.assertEqual(ee.list_exceptions(self.box, NOW)[0]["state"], "取り消し済み")
        self.assertFalse(ee.revoke_exception(self.box, item["id"], NOW))

    def test_revoke_mark_lives_in_approval_ledger(self):
        item = self.register()
        with mock.patch.object(ee, "_save", side_effect=OSError("disk")):   # 控えに書けない
            with self.assertRaises(OSError):
                ee.revoke_exception(self.box, item["id"], NOW)
        approval = check_gate.load_approvals(self.box)[0]
        self.assertTrue(check_gate.exception_of(approval)["revoke_requested_at"])   # 印は承認台帳側
        self.assertIsNone(check_gate.find_approval(self.box, "workflow.yaml", "v1", "app", NOW))
        self.assertTrue(ee.list_exceptions(self.box, NOW)[0]["state"].startswith("取り消し中"))
        self.assertTrue(ee.revoke_exception(self.box, item["id"], NOW))
        self.assertEqual(check_gate.load_approvals(self.box), [])

    def test_revoke_in_progress_survives_missing_or_emptied_ledger(self):
        for broken in ("missing", "empty", "unmarked"):
            with self.subTest(broken=broken):
                item = self.register()
                with mock.patch.object(check_gate, "remove_approval", side_effect=OSError("disk")):
                    with self.assertRaises(OSError):
                        ee.revoke_exception(self.box, item["id"], NOW)
                ledger = self.box / ee.LEDGER_NAME
                if broken == "missing":
                    ledger.unlink()
                elif broken == "empty":
                    ledger.write_text(json.dumps({"schema": 1}), encoding="utf-8")
                else:   # 控えから取り消しの印だけを消す
                    data = json.loads(ledger.read_text(encoding="utf-8"))
                    data["exceptions"][item["id"]].pop("revoke_requested_at")
                    ledger.write_text(json.dumps(data), encoding="utf-8")
                self.assertIsNone(check_gate.find_approval(self.box, "workflow.yaml", "v1", "app", NOW))
                approval = check_gate.load_approvals(self.box)[0]
                with self.assertRaises(check_gate.GateError) as caught:
                    self.effective(approval)
                self.assertEqual(caught.exception.code, "exception-revoked")
                # やり直すと終わる
                self.assertTrue(ee.revoke_exception(self.box, item["id"], NOW))
                self.assertEqual(check_gate.load_approvals(self.box), [])

    def test_missing_record_without_revoke_is_not_executable(self):
        item = self.register()
        (self.box / ee.LEDGER_NAME).unlink()   # 控えが欠けた（消された）
        self.assertIsNone(check_gate.find_approval(self.box, "workflow.yaml", "v1", "app", NOW))
        approval = check_gate.load_approvals(self.box)[0]
        with self.assertRaises(check_gate.GateError) as caught:
            self.effective(approval)
        self.assertEqual(caught.exception.code, "exception-unconfirmed")
        (listed,) = ee.list_exceptions(self.box, NOW)
        self.assertTrue(listed["state"].startswith("確かめられません"))
        self.assertTrue(ee.revoke_exception(self.box, item["id"], NOW))   # ウィザードからは取り消せる
        self.assertEqual(check_gate.load_approvals(self.box), [])

    def test_record_save_failure_does_not_register(self):
        with mock.patch.object(ee, "_save", side_effect=OSError("disk")):
            with self.assertRaises(check_gate.GateError) as caught:
                self.register()
        self.assertEqual(caught.exception.code, "exception-record-failed")
        self.assertEqual(check_gate.load_approvals(self.box), [])   # 控えの無い例外を残さない
        self.assertEqual(ee.list_exceptions(self.box, NOW), [])

    def test_unreadable_ledger_blocks_exception_execution(self):
        self.register()
        approval = check_gate.load_approvals(self.box)[0]
        (self.box / ee.LEDGER_NAME).write_text("{broken", encoding="utf-8")
        self.assertIsNone(check_gate.find_approval(self.box, "workflow.yaml", "v1", "app", NOW))
        with self.assertRaises(check_gate.GateError):
            self.effective(approval)

    def test_note_revoke_needs_current_ticket(self):
        item = self.register()
        path = ee.write_note(self.hub, self.box, NOW)
        text = path.read_text(encoding="utf-8")
        self.assertIn(f"goalie-revoke:{item['id']}:{item['revoke_ticket']}", text)
        # 票の無い・違う「取り消す」は通らない（古い形のノート・書き換え）
        for forged in (f"- [x] 取り消す <!-- goalie-revoke:{item['id']} -->",
                       f"- [x] 取り消す <!-- goalie-revoke:{item['id']}:{'0' * 32} -->"):
            path.write_text(text + "\n" + forged + "\n", encoding="utf-8")
            self.assertEqual(self.sync()["revoked"], 0)
            self.assertEqual(ee.list_exceptions(self.box, NOW)[0]["state"], "有効")
        checked = text.replace("- [ ] 取り消す", "- [x] 取り消す")
        path.write_text(checked, encoding="utf-8")
        self.assertEqual(self.sync()["revoked"], 1)
        self.assertEqual(check_gate.load_approvals(self.box), [])
        # 同じ形で登録し直した例外は、前のノートの再生では止まらない
        again = self.register()
        path.write_text(checked, encoding="utf-8")
        self.assertEqual(self.sync()["revoked"], 0)
        self.assertEqual([i["state"] for i in ee.list_exceptions(self.box, NOW) if i["id"] == again["id"]],
                         ["有効"])

    def test_wizard_handles_missing_fresh_proposal(self):
        entry = self.block()
        self.check_in_note()
        self.sync()
        calls = []

        def candidates(box):
            calls.append(1)
            if len(calls) > 1:   # 確定の直前にマシンが見つからなくなった
                return []
            return [{"machine": "secret-machine", "target": "app", "proposal": self.proposal(),
                     "checks": {}, "problems": []}]

        with mock.patch.object(setup_wizard, "check_candidates", side_effect=candidates), \
                mock.patch.object(setup_wizard, "interactive", return_value=True), \
                mock.patch("builtins.input", return_value="y"), mock.patch("builtins.print") as printed:
            setup_wizard.review_exceptions(self.hub, self.box, setup_wizard.Options())
        shown = "\n".join(str(c.args[0]) for c in printed.call_args_list if c.args)
        self.assertIn("登録しませんでした", shown)
        self.assertEqual(check_gate.load_approvals(self.box), [])
        self.assertEqual(ee.pending_requests(self.box), [])
        with self.assertRaises(check_gate.GateError):
            ee.confirm_request(self.box, entry["key"], proposal=None, shown_fingerprint="x", now=NOW)

    # ------------------------------------------------------------ 指摘 2: 古いチェックの再使用
    def test_restored_old_checked_note_does_not_revive_exception(self):
        entry = self.block()
        path, saved = self.check_in_note()
        self.assertEqual(self.sync()["requested"], 1)
        item = self.confirm(entry["key"])
        self.assertTrue(ee.revoke_exception(self.box, item["id"], NOW))
        path.write_text(saved, encoding="utf-8")   # 保存していたチェック済みノートを翌日戻す
        result = ee.sync_note(self.hub, self.box, lambda block: self.proposal(), NOW + timedelta(days=1))
        self.assertEqual(result["requested"], 0)
        self.assertEqual(result["skipped"], [entry["key"]])
        self.assertEqual(ee.pending_requests(self.box), [])
        self.assertNotIn("有効", [i["state"] for i in ee.list_exceptions(self.box, NOW)])
        self.assertIsNone(check_gate.find_approval(self.box, "workflow.yaml", "v1", "app", NOW))
        # 止まり直しても票は新しくなるので、古いノートはやはり通らない
        ee.resolve_blocks(self.box, source="workflow.yaml", files_digest="v1", target="app", state="work", now=NOW)
        self.block()
        path.write_text(saved, encoding="utf-8")
        self.assertEqual(self.sync()["requested"], 0)

    def test_old_request_replay_after_rejection_is_refused(self):
        entry = self.block()
        path = ee.write_note(self.hub, self.box, NOW)
        fresh = path.read_text(encoding="utf-8")
        request_checked = fresh.replace(SEVEN, SEVEN.replace("- [ ]", "- [x]"))
        path.write_text(fresh.replace("- [ ] 却下する", "- [x] 却下する"), encoding="utf-8")
        self.assertEqual(self.sync()["rejected"], 1)
        path.write_text(request_checked, encoding="utf-8")   # 却下の前の版のノートで申請を再生
        self.assertEqual(self.sync()["requested"], 0)
        self.assertEqual(ee.pending_requests(self.box), [])
        # 同じ申請のチェックを二度使えない
        other = self.block(state="other")
        path = ee.write_note(self.hub, self.box, NOW)
        text = path.read_text(encoding="utf-8")
        once = text.replace(f"{SEVEN} <!-- goalie-exception:{other['key']}",
                            f"{SEVEN.replace('- [ ]', '- [x]')} <!-- goalie-exception:{other['key']}")
        path.write_text(once, encoding="utf-8")
        self.assertEqual(self.sync()["requested"], 1)
        ee.drop_request(self.box, other["key"])
        path.write_text(once, encoding="utf-8")
        self.assertEqual(self.sync()["requested"], 0)

    # ------------------------------------------------------------ 指摘 3: 承認の対象版
    def test_code_change_after_check_is_not_requested_or_confirmed(self):
        entry = self.block()
        self.check_in_note()
        (self.dest / "checks" / "check.py").write_text("print('changed')\n", encoding="utf-8")
        self.assertEqual(self.sync()["requested"], 0)   # 表示時の指紋と今の指紋が違う
        self.assertEqual(check_gate.load_approvals(self.box), [])
        # 申請の後に変わった場合も確定しない
        (self.dest / "checks" / "check.py").write_text("print('ok')\n", encoding="utf-8")
        ee.resolve_blocks(self.box, source="workflow.yaml", files_digest="v1", target="app", state="work", now=NOW)
        entry = self.block()
        self.check_in_note()
        self.assertEqual(self.sync()["requested"], 1)
        shown = self.fingerprint()
        (self.dest / "checks" / "check.py").write_text("print('changed')\n", encoding="utf-8")
        with self.assertRaises(check_gate.GateError) as caught:
            ee.confirm_request(self.box, entry["key"], proposal=self.proposal(), shown_fingerprint=shown, now=NOW)
        self.assertEqual(caught.exception.code, "fingerprint-changed")
        self.assertEqual(check_gate.load_approvals(self.box), [])
        self.assertEqual(ee.pending_requests(self.box), [])

    def test_policy_rule_change_changes_fingerprint(self):
        before = self.fingerprint()
        self.policy(rules=[{"id": "check-py", "argv": [self.py, "checks/check.py"], "target": "app",
                            "timeout_sec": 90, "read_only": True, "path_args": [1]}])
        self.assertNotEqual(self.fingerprint(), before)
        with self.assertRaises(check_gate.GateError):
            ee.register_exception(self.box, proposal=self.proposal(), reason="x", fingerprint=before, now=NOW)

    # ------------------------------------------------------------ 指摘 4: 非共有ノートの読み取り境界
    def test_linked_private_folder_is_neither_read_nor_written(self):
        self.block()
        path, text = self.check_in_note()
        shared = self.root / "shared"
        shared.mkdir()
        (shared / ee.NOTE_NAME).write_text(text, encoding="utf-8")
        shutil.rmtree(path.parent)
        try:
            os.symlink(shared, path.parent, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("シンボリックリンクを作れない環境")
        self.assertIsNone(ee.private_note(self.hub))
        result = self.sync()
        self.assertEqual(result["requested"], 0)
        self.assertEqual(ee.pending_requests(self.box), [])
        self.assertIsNone(ee.write_note(self.hub, self.box, NOW))
        self.assertEqual((shared / ee.NOTE_NAME).read_text(encoding="utf-8"), text)   # 共有側に書かない

    def test_linked_wiki_folder_and_hardlinked_note_are_refused(self):
        self.block()
        path, text = self.check_in_note()
        shared = self.root / "shared-note.md"
        shutil.copy(path, shared)
        path.unlink()
        try:
            os.link(shared, path)
        except OSError:
            self.skipTest("ハードリンクを作れない環境")
        self.assertIsNone(ee.private_note(self.hub))
        self.assertEqual(self.sync()["requested"], 0)
        path.unlink()
        wiki = self.vault / "llm-wiki"
        moved = self.root / "elsewhere"
        shutil.move(str(wiki), str(moved))
        os.symlink(moved, wiki, target_is_directory=True)
        self.assertIsNone(ee.private_note(self.hub))
        self.assertEqual(self.sync()["requested"], 0)

    def swap_after_check(self, swap):
        """private の検査が通った直後に、経路を差し替える（TOCTOU）。"""
        real = ee._checked_note

        def checked(*args, **kwargs):
            ok = real(*args, **kwargs)
            if ok:
                swap()
            return ok

        return mock.patch.object(ee, "_checked_note", side_effect=checked)

    @unittest.skipUnless(os.name == "posix", "POSIX のリンクで確かめる")
    def test_folder_swapped_to_link_after_check_is_neither_read_nor_written(self):
        self.block()
        path, text = self.check_in_note()
        shared = self.root / "shared"
        shared.mkdir()
        (shared / ".gitignore").write_text("/*\n", encoding="utf-8")
        (shared / ee.NOTE_NAME).write_text(text, encoding="utf-8")
        moved = self.root / "moved-private"

        def swap():
            if not moved.exists():
                shutil.move(str(path.parent), str(moved))
                os.symlink(shared, path.parent, target_is_directory=True)

        with self.swap_after_check(swap):
            self.assertIsNone(ee.read_note(self.hub))
        with self.swap_after_check(lambda: None):
            self.assertIsNone(ee.write_note(self.hub, self.box, NOW))   # 既にリンク: 検査で止まる
        os.unlink(path.parent)
        shutil.move(str(moved), str(path.parent))
        with self.swap_after_check(swap):
            self.assertIsNone(ee.write_note(self.hub, self.box, NOW))
        self.assertEqual((shared / ee.NOTE_NAME).read_text(encoding="utf-8"), text)   # 共有側に書かない
        self.assertEqual(sorted(p.name for p in shared.iterdir()), [".gitignore", ee.NOTE_NAME])

    @unittest.skipUnless(os.name == "posix", "POSIX のリンクで確かめる")
    def test_note_swapped_after_check_is_not_read(self):
        self.block()
        path, text = self.check_in_note()
        shared = self.root / "shared-note.md"
        shared.write_text(text, encoding="utf-8")

        def to_symlink():
            path.unlink()
            os.symlink(shared, path)

        with self.swap_after_check(to_symlink):
            self.assertIsNone(ee.read_note(self.hub))
        path.unlink()
        path.write_text(text, encoding="utf-8")

        def to_hardlink():
            path.unlink()
            os.link(shared, path)

        try:
            with self.swap_after_check(to_hardlink):
                self.assertIsNone(ee.read_note(self.hub))
        except OSError:
            self.skipTest("ハードリンクを作れない環境")
        # 名前がリンクでも、書くときはリンク先を書き換えずに置き換える
        path.unlink()
        path.write_text(text, encoding="utf-8")

        def to_symlink_again():
            path.unlink()
            os.symlink(shared, path)

        with self.swap_after_check(to_symlink_again):
            self.assertIsNotNone(ee.write_note(self.hub, self.box, NOW))
        self.assertEqual(shared.read_text(encoding="utf-8"), text)
        self.assertFalse(path.is_symlink())

    def test_unverifiable_platform_neither_reads_nor_writes(self):
        self.block()
        self.check_in_note()
        with mock.patch.object(ee, "_posix_safe", return_value=False), \
                mock.patch.object(ee, "_windows", return_value=False):
            self.assertIsNone(ee.read_note(self.hub))
            self.assertIsNone(ee.write_note(self.hub, self.box, NOW))

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux だけで確かめる")
    def test_linux_is_a_verifiable_platform(self):
        # os.supports_dir_fd には os.replace が載らない。判定を誤ると正規のノートまで読み書きできなくなる
        self.assertTrue(ee._posix_safe())

    @unittest.skipUnless(shutil.which("git"), "git が無い環境")
    def test_note_tracked_by_git_is_not_read(self):
        self.block()
        path, _ = self.check_in_note()
        subprocess.run(["git", "init", "-q", str(self.vault)], check=True)
        subprocess.run(["git", "-C", str(self.vault), "add", "-f", str(path)], check=True)
        self.assertIsNone(ee.private_note(self.hub))
        self.assertEqual(self.sync()["requested"], 0)

    # ------------------------------------------------------------ P2: 通知
    def test_new_deny_after_registration_is_still_shown(self):
        self.register()
        self.policy(deny=[[self.py, "checks/check.py"]])
        self.block(reason_code="deny", reason="deny に当たります")
        blocks = ee.visible_blocks(self.box, NOW)
        self.assertEqual([b["reason_code"] for b in blocks], ["deny"])
        self.assertIn("要確認", ee.today_line(self.box, NOW))

    def test_reblock_after_resolution_is_shown_again(self):
        self.block()
        ee.resolve_blocks(self.box, source="workflow.yaml", files_digest="v1", target="app", state="work", now=NOW)
        self.assertEqual(ee.visible_blocks(self.box, NOW), [])
        self.block()
        self.assertEqual(len(ee.visible_blocks(self.box, NOW)), 1)
        self.assertIn("要確認", ee.today_line(self.box, NOW))

    # ------------------------------------------------------------ 既存の性質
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
        self.assertTrue(ee.reject_block(self.box, entry["key"], entry["ticket"], NOW))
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
        condition = self.effective(approval)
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

    def test_disabled_environment_neither_requests_nor_runs(self):
        self.register()
        approval = check_gate.load_approvals(self.box)[0]
        self.policy(enabled=False)
        with self.assertRaises(check_gate.GateError) as caught:
            self.effective(approval)
        self.assertEqual(caught.exception.code, "exception-disabled")
        with self.assertRaises(check_gate.GateError):
            self.register()
        self.block(state="other")
        note = ee.render_note(self.box, NOW)
        self.assertNotIn("例外登録を申請する", note)
        self.assertIn("この環境では例外登録を使えません", note)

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
                ee.register_exception(self.box, proposal=proposal, reason="x", fingerprint="x", now=NOW)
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
