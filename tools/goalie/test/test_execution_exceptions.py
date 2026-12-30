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
import system_setup  # noqa: E402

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

    def snapshot(self, key):
        (request,) = [r for r in ee.pending_requests(self.box) if r["key"] == key]
        return request["snapshot"]

    def confirm(self, key, snapshot=None):
        return ee.confirm_request(self.box, key, snapshot=snapshot or self.snapshot(key),
                                  proposal=self.proposal(), now=NOW)

    def edit_ledger(self, change):
        path = self.box / ee.LEDGER_NAME
        data = json.loads(path.read_text(encoding="utf-8"))
        change(data)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def candidates(self):
        return lambda box: [{"machine": "secret-machine", "target": "app",
                             "proposal": self.proposal(), "checks": {}, "problems": []}]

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
        with mock.patch.object(system_setup, "check_candidates",
                               return_value=[{"machine": "secret-machine", "target": "app",
                                              "proposal": self.proposal(), "checks": {}, "problems": []}]):
            with mock.patch.object(system_setup, "interactive", return_value=True), \
                    mock.patch("builtins.input", return_value="y") as asked:
                system_setup.review_exceptions(self.hub, self.box, system_setup.Options(yes=True))
            asked.assert_not_called()
            with mock.patch.object(system_setup, "interactive", return_value=False), \
                    mock.patch("builtins.input", return_value="y") as asked:
                system_setup.review_exceptions(self.hub, self.box, system_setup.Options())
            asked.assert_not_called()
        self.assertEqual(check_gate.load_approvals(self.box), [])
        self.assertEqual(len(ee.pending_requests(self.box)), 1)

    def test_wizard_confirms_on_terminal_and_rechecks_just_before(self):
        self.block()
        self.check_in_note()
        self.sync()
        candidates = lambda box: [{"machine": "secret-machine", "target": "app",  # noqa: E731
                                   "proposal": self.proposal(), "checks": {}, "problems": []}]
        with mock.patch.object(system_setup, "check_candidates", side_effect=candidates), \
                mock.patch.object(system_setup, "interactive", return_value=True), \
                mock.patch("builtins.input", side_effect=["y", "n"]), \
                mock.patch("builtins.print") as printed:
            system_setup.review_exceptions(self.hub, self.box, system_setup.Options())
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

        with mock.patch.object(system_setup, "check_candidates", side_effect=candidates), \
                mock.patch.object(system_setup, "interactive", return_value=True), \
                mock.patch("builtins.input", return_value="y"), mock.patch("builtins.print"):
            system_setup.review_exceptions(self.hub, self.box, system_setup.Options())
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

        with mock.patch.object(system_setup, "check_candidates", side_effect=candidates), \
                mock.patch.object(system_setup, "interactive", return_value=True), \
                mock.patch("builtins.input", return_value="y"), mock.patch("builtins.print") as printed:
            system_setup.review_exceptions(self.hub, self.box, system_setup.Options())
        shown = "\n".join(str(c.args[0]) for c in printed.call_args_list if c.args)
        self.assertIn("登録しませんでした", shown)
        self.assertEqual(check_gate.load_approvals(self.box), [])
        self.assertEqual(ee.pending_requests(self.box), [])
        with self.assertRaises(check_gate.GateError):
            ee.confirm_request(self.box, entry["key"], proposal=None, snapshot={"request_id": "x"}, now=NOW)

    # ------------------------------------------------------------ 人に見せた申請と確定する申請の一致
    def test_wizard_refuses_days_and_reason_rewritten_after_display(self):
        entry = self.block()
        self.check_in_note(reason="最初の理由")
        self.sync()
        key = entry["key"]
        answers = []

        def answer(prompt):
            answers.append(prompt)
            if len(answers) == 1:   # 「期限: 7日」を見せて入力を待つ間に、控えの同じ申請を書き換える
                def change(data):
                    data["requests"][key]["days"] = 90
                    data["requests"][key]["reason"] = "書き換えた理由"
                self.edit_ledger(change)
                return "y"
            return "n"   # 今の内容（90日）で表示し直されたものは確定しない

        with mock.patch.object(system_setup, "check_candidates", side_effect=self.candidates()), \
                mock.patch.object(system_setup, "interactive", return_value=True), \
                mock.patch("builtins.input", side_effect=answer), \
                mock.patch("builtins.print") as printed:
            system_setup.review_exceptions(self.hub, self.box, system_setup.Options())
        shown = "\n".join(str(c.args[0]) for c in printed.call_args_list if c.args)
        self.assertIn("期限: 7 日", shown)
        self.assertIn("最初の理由", shown)
        self.assertIn("登録しませんでした", shown)
        self.assertLess(shown.index("期限: 7 日"), shown.index("期限: 90 日"))   # 今の内容で表示し直す
        self.assertIn("書き換えた理由", shown)
        self.assertEqual(len(answers), 2)
        # 承認台帳にも控えにも何も入らない
        self.assertEqual(check_gate.load_approvals(self.box), [])
        self.assertEqual(ee.load_ledger(self.box)["exceptions"], {})
        self.assertEqual(ee.list_exceptions(self.box, NOW), [])

    def test_confirm_refuses_any_change_to_the_shown_request(self):
        changes = {
            "days": lambda d, k: d["requests"][k].update(days=90),
            "reason": lambda d, k: d["requests"][k].update(reason="書き換えた理由"),
            "request_id": lambda d, k: d["requests"][k].update(request_id="0" * 32),
            "request_fingerprint": lambda d, k: d["requests"][k].update(fingerprint="0" * 32),
            "block_fingerprint": lambda d, k: d["blocks"][k].update(fingerprint="0" * 32),
            "target": lambda d, k: d["blocks"][k].update(target="other"),
            "machine": lambda d, k: d["blocks"][k].update(machine="other-machine"),
            "source": lambda d, k: d["blocks"][k].update(source="other.yaml"),
            "visibility": lambda d, k: d["blocks"][k].update(visibility="public"),
        }
        for index, (name, change) in enumerate(changes.items()):
            with self.subTest(changed=name):
                entry = self.block(state=f"s{index}")
                key = entry["key"]
                self.assertTrue(ee.request_exception(self.box, key, entry["ticket"], days=7, reason="理由", now=NOW))
                shown = self.snapshot(key)
                self.edit_ledger(lambda data: change(data, key))
                before = (self.box / ee.LEDGER_NAME).read_text(encoding="utf-8")
                with self.assertRaises(check_gate.GateError) as caught:
                    self.confirm(key, shown)
                self.assertEqual(caught.exception.code, "request-changed")
                self.assertEqual(check_gate.load_approvals(self.box), [])
                # 副作用なし（控えも書き換えない）
                self.assertEqual((self.box / ee.LEDGER_NAME).read_text(encoding="utf-8"), before)
        # 表示し直した内容なら、その内容で確定できる（日数・理由は表示したもの）
        entry = self.block(state="again")
        ee.request_exception(self.box, entry["key"], entry["ticket"], days=7, reason="理由", now=NOW)
        shown = self.snapshot(entry["key"])
        self.edit_ledger(lambda d: d["requests"][entry["key"]].update(days=90, reason="後の理由"))
        with self.assertRaises(check_gate.GateError):
            self.confirm(entry["key"], shown)
        record = self.confirm(entry["key"], self.snapshot(entry["key"]))
        self.assertEqual((record["days"], record["reason"]), (90, "後の理由"))

    def test_request_rewritten_during_registration_is_rolled_back(self):
        entry = self.block()
        ee.request_exception(self.box, entry["key"], entry["ticket"], days=7, reason="理由", now=NOW)
        shown = self.snapshot(entry["key"])
        original = check_gate.save_approval

        def save_then_rewrite(box, approval):   # 排他を守らない書き換えが、承認台帳に書いた直後に入った
            original(box, approval)
            self.edit_ledger(lambda d: d["requests"][entry["key"]].update(days=90))

        with mock.patch.object(check_gate, "save_approval", side_effect=save_then_rewrite):
            with self.assertRaises(check_gate.GateError) as caught:
                self.confirm(entry["key"], shown)
        self.assertEqual(caught.exception.code, "request-changed")
        self.assertEqual(check_gate.load_approvals(self.box), [])
        self.assertEqual(ee.load_ledger(self.box)["exceptions"], {})

    def test_confirm_and_reject_or_withdraw_only_one_wins(self):
        # 確定が先: 後から来た却下は何もしない
        entry = self.block(state="a")
        ee.request_exception(self.box, entry["key"], entry["ticket"], days=7, now=NOW)
        shown = self.snapshot(entry["key"])
        self.confirm(entry["key"], shown)
        self.assertFalse(ee.reject_request(self.box, entry["key"], shown["request_id"], NOW))
        self.assertNotIn(entry["key"], ee.load_ledger(self.box)["rejections"])
        self.assertEqual(len(check_gate.load_approvals(self.box)), 1)
        # 却下・取り下げが先: 後から来た確定は何も書かずに拒否
        for name, cancel in (("reject", lambda k, s: ee.reject_request(self.box, k, s["request_id"], NOW)),
                             ("withdraw", lambda k, s: ee.drop_request(self.box, k))):
            with self.subTest(first=name):
                entry = self.block(state=f"b-{name}", files_digest=f"v-{name}")
                ee.request_exception(self.box, entry["key"], entry["ticket"], days=7, now=NOW)
                shown = self.snapshot(entry["key"])
                self.assertTrue(cancel(entry["key"], shown))
                approvals = (self.box / check_gate.APPROVALS_NAME).read_text(encoding="utf-8")
                with self.assertRaises(check_gate.GateError) as caught:
                    self.confirm(entry["key"], shown)
                self.assertEqual(caught.exception.code, "request-missing")
                self.assertEqual((self.box / check_gate.APPROVALS_NAME).read_text(encoding="utf-8"), approvals)

    def test_reject_or_revoke_waits_for_confirm_in_progress(self):
        import threading

        older = self.register(proposal=self.proposal(source="older.yaml"))
        for name in ("reject", "revoke"):
            with self.subTest(during=name):
                entry = self.block(state=f"c-{name}")
                ee.request_exception(self.box, entry["key"], entry["ticket"], days=7, now=NOW)
                shown = self.snapshot(entry["key"])
                entered, release, results = threading.Event(), threading.Event(), {}
                original = check_gate.save_approval

                def slow(box, approval):   # 確定が承認台帳に書く途中で止まっている
                    entered.set()
                    release.wait(5)
                    return original(box, approval)

                def cancel():
                    if name == "reject":
                        results["cancel"] = ee.reject_request(self.box, entry["key"], shown["request_id"], NOW)
                    else:
                        results["cancel"] = ee.revoke_exception(self.box, older["id"], NOW)

                with mock.patch.object(check_gate, "save_approval", side_effect=slow):
                    confirming = threading.Thread(
                        target=lambda: results.__setitem__("confirm", self.confirm(entry["key"], shown)))
                    confirming.start()
                    self.assertTrue(entered.wait(5))
                    other = threading.Thread(target=cancel)
                    other.start()
                    other.join(0.3)
                    self.assertTrue(other.is_alive())   # 同じ排他なので、確定が終わるまで待つ
                    release.set()
                    confirming.join(5)
                    other.join(5)
                self.assertIn("confirm", results)
                if name == "reject":
                    self.assertFalse(results["cancel"])   # 確定が先に成立。却下は何もしない
                    self.assertNotIn(entry["key"], ee.load_ledger(self.box)["rejections"])
                else:
                    self.assertTrue(results["cancel"])
                self.assertIn(results["confirm"]["id"],
                              [i["id"] for i in ee.list_exceptions(self.box, NOW) if i["state"] == "有効"])

    def test_wizard_can_reject_the_shown_request(self):
        entry = self.block()
        self.check_in_note()
        self.sync()
        with mock.patch.object(system_setup, "check_candidates", side_effect=self.candidates()), \
                mock.patch.object(system_setup, "interactive", return_value=True), \
                mock.patch("builtins.input", return_value="r"), mock.patch("builtins.print"):
            system_setup.review_exceptions(self.hub, self.box, system_setup.Options())
        self.assertEqual(ee.pending_requests(self.box), [])
        self.assertIn(entry["key"], ee.load_ledger(self.box)["rejections"])
        self.assertEqual(ee.visible_blocks(self.box, NOW), [])
        self.assertEqual(check_gate.load_approvals(self.box), [])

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
        shown = self.snapshot(entry["key"])
        (self.dest / "checks" / "check.py").write_text("print('changed')\n", encoding="utf-8")
        with self.assertRaises(check_gate.GateError) as caught:
            ee.confirm_request(self.box, entry["key"], proposal=self.proposal(), snapshot=shown, now=NOW)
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

    def test_revoke_ignores_approval_id_from_untrusted_record(self):
        item = self.register()
        other = self.proposal(source="other.yaml")
        check_gate.save_approval(self.box, other)
        self.edit_ledger(lambda data: data["exceptions"][item["id"]].update(approval_id=other["id"]))
        self.assertTrue(ee.revoke_exception(self.box, item["id"], NOW))
        self.assertEqual([a["id"] for a in check_gate.load_approvals(self.box)], [other["id"]])

    def test_other_visibility_does_not_hide_request(self):
        self.register(visibility="public")
        self.block(visibility="private")
        self.assertIn(SEVEN, ee.render_note(self.box, NOW))

    def test_oversized_days_do_not_prevent_other_actions(self):
        text = "- [x] <!-- goalie-exception:a:b:" + "9" * 5000 + " -->\n- [x] <!-- goalie-reject:a:b -->"
        self.assertEqual([a["kind"] for a in ee.parse_note(text)["actions"]], ["reject"])

    def test_linked_ledger_cannot_confirm_execution(self):
        self.register()
        approval = check_gate.load_approvals(self.box)[0]
        path = self.box / ee.LEDGER_NAME
        outside = path.rename(self.root / "outside.json")
        try:
            path.symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("symlink unavailable")
        self.assertEqual(ee.record_hold(self.box, approval), "exception-unconfirmed")

    def test_incomplete_record_is_not_confirmation(self):
        item = self.register()
        approval = check_gate.load_approvals(self.box)[0]
        self.edit_ledger(lambda data: data["exceptions"].update({item["id"]: {"approval_id": approval["id"]}}))
        self.assertEqual(ee.record_hold(self.box, approval), "exception-unconfirmed")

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

    def test_disabled_environment_keeps_requests_but_never_confirms_or_runs(self):
        item = self.register()
        approval = check_gate.load_approvals(self.box)[0]
        self.policy(enabled=False)
        # 登録済みの例外は実行しない。一覧でも「有効」と見せない
        with self.assertRaises(check_gate.GateError) as caught:
            self.effective(approval)
        self.assertEqual(caught.exception.code, "exception-disabled")
        (listed,) = ee.list_exceptions(self.box, NOW)
        self.assertEqual(listed["state"], ee.STATE_DISABLED)
        self.assertNotEqual(listed["state"], "有効")
        with self.assertRaises(check_gate.GateError):
            self.register()
        # 申請は受けて残す（確定・実行はしないと明示）
        entry = self.block()
        note = ee.render_note(self.box, NOW)
        self.assertIn("例外登録を申請する", note)
        self.assertIn("確定も実行もしません", note)
        self.assertIn("状態: 無効", note)
        self.assertNotIn("状態: 有効", note)
        self.check_in_note()
        self.assertEqual(self.sync()["requested"], 1)
        (request,) = ee.pending_requests(self.box)
        self.assertIn("申請済みです。この環境では確定も実行もしません", ee.render_note(self.box, NOW))
        with self.assertRaises(check_gate.GateError) as caught:
            self.confirm(entry["key"])
        self.assertEqual(caught.exception.code, "exception-disabled")
        self.assertEqual(len(ee.pending_requests(self.box)), 1)   # 申請は消さない
        self.assertEqual([a["id"] for a in check_gate.load_approvals(self.box)], [approval["id"]])
        # ウィザードは確定を聞かない（申請の却下と、無効の例外の取り消しだけは聞ける）
        with mock.patch.object(system_setup, "check_candidates", side_effect=self.candidates()), \
                mock.patch.object(system_setup, "interactive", return_value=True), \
                mock.patch("builtins.input", return_value="n") as asked, \
                mock.patch("builtins.print") as printed:
            system_setup.review_exceptions(self.hub, self.box, system_setup.Options())
        shown = "\n".join(str(c.args[0]) for c in printed.call_args_list if c.args)
        prompts = "\n".join(str(c.args[0]) for c in asked.call_args_list)
        self.assertIn("申請は残していますが、この環境では確定も実行もしません", shown)
        self.assertNotIn("この申請をどうしますか", prompts)
        self.assertIn("この申請を却下しますか（r: 却下、その他: 保留）", prompts)
        self.assertEqual(asked.call_count, 2)   # 申請の却下と、無効の例外の取り消しだけ
        self.assertEqual(len(ee.pending_requests(self.box)), 1)
        self.assertEqual([i["id"] for i in ee.list_exceptions(self.box, NOW)], [item["id"]])
        self.assertEqual([a["id"] for a in check_gate.load_approvals(self.box)], [approval["id"]])

    def test_disabled_environment_can_reject_request_from_note(self):
        self.policy(enabled=False)
        entry = self.block()
        _, before_request = self.check_in_note()
        self.assertEqual(self.sync()["requested"], 1)
        # 申請中でも却下の行は出る（申請ごとの使い切りの却下票）
        path = ee.write_note(self.hub, self.box, NOW)
        pending_note = path.read_text(encoding="utf-8")
        reject_ticket = ee.load_ledger(self.box)["requests"][entry["key"]]["reject_ticket"]
        self.assertIn(f"- [ ] 却下する（版が変わるまで表示しない） <!-- goalie-reject:{entry['key']}:{reject_ticket} -->",
                      pending_note)
        # 確定は無効のまま拒否する
        with self.assertRaises(check_gate.GateError) as caught:
            self.confirm(entry["key"])
        self.assertEqual(caught.exception.code, "exception-disabled")
        # 申請の前のノートの却下行（ブロックの票）は申請で使い終わっているので通らない
        self.assertNotEqual(entry["ticket"], reject_ticket)
        path.write_text(pending_note.replace(f"goalie-reject:{entry['key']}:{reject_ticket}",
                                             f"goalie-reject:{entry['key']}:{entry['ticket']}")
                        .replace("- [ ] 却下する", "- [x] 却下する"), encoding="utf-8")
        self.assertEqual(self.sync()["rejected"], 0)
        self.assertEqual(len(ee.pending_requests(self.box)), 1)
        # 今の却下行なら無効のままでも却下できる
        checked_reject = pending_note.replace("- [ ] 却下する", "- [x] 却下する")
        path.write_text(checked_reject, encoding="utf-8")
        self.assertEqual(self.sync()["rejected"], 1)
        self.assertEqual(ee.pending_requests(self.box), [])
        self.assertIn(entry["key"], ee.load_ledger(self.box)["rejections"])
        self.assertEqual(ee.visible_blocks(self.box, NOW), [])
        # 却下の後に古いチェックを戻しても、申請も却下も復活しない
        path.write_text(before_request, encoding="utf-8")
        result = self.sync()
        self.assertEqual(result["requested"], 0)
        self.assertEqual(ee.pending_requests(self.box), [])
        path.write_text(checked_reject, encoding="utf-8")
        self.assertEqual(self.sync()["rejected"], 0)
        # 確定は依然として拒否する（申請はもう無い）
        with self.assertRaises(check_gate.GateError) as caught:
            ee.confirm_request(self.box, entry["key"], snapshot={"request_id": "x", "key": entry["key"]},
                               proposal=self.proposal(), now=NOW)
        self.assertEqual(caught.exception.code, "request-missing")
        self.assertEqual(check_gate.load_approvals(self.box), [])

    def test_request_reject_line_is_single_use_across_rerequests(self):
        self.policy(enabled=False)
        entry = self.block()
        self.check_in_note()
        self.assertEqual(self.sync()["requested"], 1)
        path = ee.write_note(self.hub, self.box, NOW)
        old_reject = path.read_text(encoding="utf-8").replace("- [ ] 却下する", "- [x] 却下する")
        # 取り下げて申請し直すと却下票も新しくなり、前の申請の却下行は通らない
        self.assertTrue(ee.drop_request(self.box, entry["key"]))
        self.check_in_note()
        self.assertEqual(self.sync()["requested"], 1)
        path.write_text(old_reject, encoding="utf-8")
        self.assertEqual(self.sync()["rejected"], 0)
        self.assertEqual(len(ee.pending_requests(self.box)), 1)
        self.assertNotIn(entry["key"], ee.load_ledger(self.box)["rejections"])

    def test_disabled_environment_wizard_can_reject_request(self):
        self.policy(enabled=False)
        entry = self.block()
        self.check_in_note()
        self.assertEqual(self.sync()["requested"], 1)
        with mock.patch.object(system_setup, "check_candidates", side_effect=self.candidates()), \
                mock.patch.object(system_setup, "interactive", return_value=True), \
                mock.patch("builtins.input", return_value="r") as asked, mock.patch("builtins.print"):
            system_setup.review_exceptions(self.hub, self.box, system_setup.Options())
        self.assertNotIn("この申請をどうしますか", "\n".join(str(c.args[0]) for c in asked.call_args_list))
        self.assertEqual(ee.pending_requests(self.box), [])
        self.assertIn(entry["key"], ee.load_ledger(self.box)["rejections"])
        self.assertEqual(ee.visible_blocks(self.box, NOW), [])
        self.assertEqual(check_gate.load_approvals(self.box), [])
        # 非対話・--yes では却下もしない（申請は残る）
        other = self.block(state="other")
        self.check_in_note(line=f"{SEVEN} <!-- goalie-exception:{other['key']}")
        self.assertEqual(self.sync()["requested"], 1)
        with mock.patch.object(system_setup, "check_candidates", side_effect=self.candidates()), \
                mock.patch.object(system_setup, "interactive", return_value=True), \
                mock.patch("builtins.input", return_value="r") as asked, mock.patch("builtins.print"):
            system_setup.review_exceptions(self.hub, self.box, system_setup.Options(yes=True))
        self.assertEqual(asked.call_count, 0)
        self.assertEqual([r["key"] for r in ee.pending_requests(self.box)], [other["key"]])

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
        code = system_setup.approve_checks(system_setup.Options(yes=True, hub=str(self.hub)))
        self.assertEqual(code, 0)
        self.assertEqual((self.box / ee.LEDGER_NAME).read_text(encoding="utf-8"), before)
        self.assertEqual((self.box / check_gate.APPROVALS_NAME).read_text(encoding="utf-8"),
                         approvals_before)
        self.assertIn("execution_exceptions.py", system_setup.GOALIE_MODULES)


if __name__ == "__main__":
    unittest.main()
