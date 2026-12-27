"""保存済みの承認・返信履歴を候補ポリシーで比較する。"""

import contextlib
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_patterns import goalie, pattern


class PolicySimulateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / "target"
        self.folder.mkdir()
        self.candidate = self.root / "candidate.json"
        self.ts = 1760000000
        self.state = {"name": "目標", "seq": 0, "approvals": []}

    def approval(self, action, **fields):
        request = {"kind": "act", "action": action, "why": "非公開の理由", **fields}
        if action == "run":
            # コマンドの承認は明示登録と照合して発行する（実体の無い program には発行しない）。ここでは履歴の
            # 比較だけを見るので、handle が残すのと同じ形の承認の記録を直接作る
            entry = {"id": goalie.next_id(self.state, "a"), "action": action, "proposal": request,
                     "summary": f"コマンド {request.get('name')}", "created": goalie.iso(self.ts),
                     "created_ts": self.ts, "status": "pending"}
            self.state["approvals"].append(entry)
            goalie.write_json(self.folder / "state.json", self.state)
            return entry["id"]
        policy = {"actions": {"hub.comment": "ask"}}
        result = goalie.handle(self.folder, self.state, policy, request, self.ts, [], [])
        self.assertEqual(result["result"], "asked")
        goalie.write_json(self.folder / "state.json", self.state)
        return result["id"]

    def simulate(self, policy, *, directory=None):
        goalie.write_json(self.candidate, policy)
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            self.assertEqual(goalie.main(self.args(directory)), 0)
        return stdout.getvalue()

    def args(self, directory=None):
        return ["policy", "simulate", "--dir", str(directory or self.folder),
                "--candidate", str(self.candidate)]

    def test_transitions_and_limited_examples(self):
        ids = [self.approval("run", name="publish", input="非公開の入力") for _ in range(6)]
        comment = self.approval("hub.comment", body="非公開の本文")
        goalie.write_json(self.folder / "policy.json", {"commands": {"publish": {"run": ["program"]}}})
        goalie.append_journal(self.folder, {"kind": "approval", "id": comment, "action": "hub.comment",
                                            "decision": "却下", "summary": "非公開の要約"}, self.ts)
        out = self.simulate({"actions": {"hub.comment": "deny"},
                             "commands": {"publish": {"run": ["program"], "level": "auto"}}})
        self.assertIn("承認経路: 評価した8件中 承認区分の判定差あり 8 件", out)
        self.assertIn("ask→auto: 6 件", out)
        self.assertIn("auto→deny: 2 件", out)
        self.assertIn("変化なし: 0 件（評価した8件中）", out)
        self.assertIn("返信経路: 未確認（評価した記録が0件）", out)
        self.assertIn(f'"{comment}" "hub.comment"', out)
        for ident in ids[:5]:
            self.assertIn(f'"{ident}" "publish"', out)
        self.assertNotIn(f'"{ids[5]}"', out)
        self.assertNotIn("非公開", out)

    def test_unchanged_including_unregistered_command(self):
        self.approval("hub.comment", body="報告")
        self.approval("run", name="removed")
        self.assertEqual(goalie.level_of(goalie.load_policy(self.folder), "run", {"name": "removed"}), "deny")
        out = self.simulate({})
        self.assertIn("承認経路: 評価した2件で承認区分（auto / ask / deny）の差なし", out)
        self.assertNotIn("変化なし", out)
        self.assertNotIn("→", out)
        self.assertNotIn("removed", out)

    def test_unevaluable_records_are_counted_individually(self):
        ident = self.approval("run", name="publish")
        goalie.append_journal(self.folder, {"kind": "approval", "id": ident, "action": "run",
                                            "decision": "承認", "summary": "publish"}, self.ts)
        goalie.append_journal(self.folder, {"kind": "approval", "id": "a2", "result": "expired"}, self.ts)
        self.state["approvals"].append({"id": "a3", "action": "run", "proposal": {"kind": "act"}})
        goalie.write_json(self.folder / "state.json", self.state)
        out = self.simulate({})
        self.assertIn("評価不能: 3 件", out)
        # 評価不能は評価した件数に含めない。
        self.assertIn("承認経路: 評価した1件で承認区分（auto / ask / deny）の差なし", out)
        self.assertNotIn("publish", out)

    def test_invalid_candidate_exits_nonzero(self):
        for value in ("{", "[]", '{"actions":[]}', '{"actions":{"hub.comment":"always"}}',
                      '{"commands":{"publish":{"run":"program"}}}',
                      '{"approvals":{"reply_auto_send_channels":"gitlab"}}', '{"wake_per_day":NaN}',
                      '{"approval_expire_days":1e999}'):
            with self.subTest(value=value):
                self.candidate.write_text(value, encoding="utf-8")
                result = subprocess.run([sys.executable, goalie.__file__, *self.args()], capture_output=True)
                self.assertEqual(result.returncode, goalie.EXIT_USAGE)
                self.assertEqual(result.stdout, b"")
                self.assertIn("候補ポリシー", result.stderr.decode("utf-8"))

    def test_read_only(self):
        self.approval("hub.comment", body="報告")
        goalie.write_json(self.folder / "policy.json", {})
        goalie.append_journal(self.folder, {"kind": "approval", "id": "a2", "result": "expired"}, self.ts)
        goalie.write_json(self.candidate, {"actions": {"hub.comment": "deny"}})

        def snapshot():
            return {p.relative_to(self.root): (p.read_bytes(), p.stat().st_mtime_ns) if p.is_file() else None
                    for p in self.root.rglob("*")}

        before = snapshot()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(goalie.main(self.args()), 0)
        self.assertEqual(snapshot(), before)

    def test_hub_compares_recorded_reply_channel(self):
        goalie.init_workspace(self.folder, "ハブ", self.ts)
        ident = goalie.register_work(self.folder, "返信予約", self.ts, intake="skipped")
        work = goalie.work_dir(self.folder, ident)
        state = goalie.load_state(work)
        state["pattern"] = pattern(status="registered", form="free", delegation="auto",
                                   target={"channel": " Teams ", "counterpart": "先方"})
        reply = {"kind": "reply", "branch": "accept", "body": "非公開の返信"}
        result = goalie.handle_reply_draft(work, state, goalie.load_policy(work), reply, self.ts, [])
        self.assertEqual(result["result"], "draft")
        goalie.handle_reply_draft(work, state, goalie.load_policy(work), {**reply, "branch": None}, self.ts, [])
        out = self.simulate({"approvals": {"reply_auto_send_channels": ["teams"]}})
        self.assertIn("返信経路: 評価した1件中 送信可否の判定差あり 1 件", out)
        self.assertIn("返信経路 不許可→許可: 1 件", out)
        self.assertIn("返信経路 許可→不許可: 0 件", out)
        self.assertIn("返信経路 変化なし: 0 件（評価した1件中）", out)
        self.assertNotIn("非公開", out)

    def reply_journal(self, channel):
        goalie.append_journal(self.folder, {"kind": "reply", "channel": channel}, self.ts)

    def test_empty_history_is_unconfirmed_on_both_routes(self):
        out = self.simulate({"actions": {"hub.comment": "deny"},
                             "approvals": {"reply_auto_send_channels": ["teams"]}})
        self.assertIn("承認経路: 未確認（評価した記録が0件）", out)
        self.assertIn("返信経路: 未確認（評価した記録が0件）", out)
        self.assertNotIn("変化なし", out)
        self.assertNotIn("の差なし", out)
        self.assertNotIn("判定差あり", out)
        self.assertNotIn("→", out)

    def test_unevaluable_only_is_still_unconfirmed(self):
        goalie.append_journal(self.folder, {"kind": "approval", "id": "a2", "result": "expired"}, self.ts)
        out = self.simulate({})
        self.assertIn("承認経路: 未確認（評価した記録が0件）", out)
        self.assertIn("返信経路: 未確認（評価した記録が0件）", out)
        self.assertIn("評価不能: 1 件", out)

    def test_approval_history_only_leaves_reply_route_unconfirmed(self):
        self.approval("hub.comment", body="報告")
        out = self.simulate({"approvals": {"reply_auto_send_channels": ["teams"]}})
        self.assertIn("承認経路: 評価した1件で承認区分（auto / ask / deny）の差なし", out)
        self.assertIn("返信経路: 未確認（評価した記録が0件）", out)
        self.assertNotIn("返信経路 変化なし", out)

    def test_reply_history_only_leaves_approval_route_unconfirmed(self):
        self.reply_journal("teams")
        self.reply_journal("gitlab")
        out = self.simulate({"actions": {"hub.comment": "deny"}})
        self.assertIn("承認経路: 未確認（評価した記録が0件）", out)
        self.assertIn("返信経路: 評価した2件で送信可否の差なし", out)
        self.assertNotIn("変化なし", out)

    def test_reply_route_shows_denominator_when_changed(self):
        self.reply_journal("teams")
        self.reply_journal("gitlab")
        self.reply_journal("slack")
        # 既定の許可経路は gitlab。teams だけが不許可→許可に変わる。
        out = self.simulate({"approvals": {"reply_auto_send_channels": ["gitlab", "teams"]}})
        self.assertIn("返信経路: 評価した3件中 送信可否の判定差あり 1 件", out)
        self.assertIn("返信経路 不許可→許可: 1 件", out)
        self.assertIn("返信経路 変化なし: 2 件（評価した3件中）", out)
