"""検査以外の実行経路: 人が書いた設定の argv を、LLM が書ける作業フォルダのそばで実行してよいかの判定と遮断。

不変条件「goalie は LLM が書き込める場所のファイルを実行しない」を、policy.json の done_check・commands[].run、
targets.json の steps.check・Kiro の command にも当てる（check_gate.configured_argv_problem）。
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import check_gate  # noqa: E402
import goalie  # noqa: E402
import runner  # noqa: E402

T0 = 1_800_000_000.0
PY = sys.executable


def run(*argv: str) -> "tuple[int, str]":
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = goalie.main(list(argv))
    return code, out.getvalue().strip()


class Folders(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.work = self.root / "work"          # LLM が書ける作業フォルダ
        self.outside = self.root / "outside"    # 人が置いた検査・コマンドのスクリプト
        self.work.mkdir()
        self.outside.mkdir()

    def file(self, folder: Path, name: str, body: str = "print('x')\n") -> Path:
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        return path

    def link(self, link: Path, target: Path) -> None:
        try:
            link.symlink_to(target)
        except (OSError, NotImplementedError) as error:
            self.skipTest(f"リンクを作れません: {error}")


class ConfiguredArgvTest(Folders):
    def problem(self, argv, workdir="work"):
        return check_gate.configured_argv_problem(argv, self.work if workdir == "work" else workdir)

    def test_shape(self):
        for argv in ([], None, "python x.py", [""], ["  "], [1], ["tool", 2], ["tool", "a\x00b"]):
            with self.subTest(argv=argv):
                self.assertTrue(self.problem(argv))

    def test_executable_in_workdir_is_blocked(self):
        tool = self.file(self.work, "tool", "#!/bin/sh\n")
        for argv in (["./tool"], ["bin/tool"], [str(tool)], ["tool"]):
            with self.subTest(argv=argv):
                self.assertTrue(self.problem(argv))

    def test_bare_name_found_in_workdir_through_relative_path_entry(self):
        self.file(self.work, "bin/mytool", "#!/bin/sh\n")
        with mock.patch.dict(os.environ, {"PATH": "bin" + os.pathsep + os.environ.get("PATH", "")}):
            self.assertIn("作業フォルダの中", self.problem(["mytool"]))

    def test_link_outside_pointing_into_workdir_is_blocked(self):
        real = self.file(self.work, "real-tool", "#!/bin/sh\n")
        link = self.outside / "tool"
        self.link(link, real)
        self.assertIn("作業フォルダの中", self.problem([str(link)]))

    def test_runners_are_blocked_by_name_and_entity(self):
        for argv in (["make", "check"], ["npm", "test"], ["pytest"], ["python3.12", "-m", "pytest"], ["gmake"]):
            with self.subTest(argv=argv):
                self.assertTrue(self.problem(argv))
        entity = self.file(self.outside, "bin/pytest", "#!/bin/sh\n")
        alias = self.outside / "bin" / "mycheck"
        self.link(alias, entity)
        self.assertIn("作業先のコード", self.problem([str(alias)]))

    def test_generic_interpreter_needs_script_outside_workdir(self):
        inside = self.file(self.work, "checks/check.py")
        outside = self.file(self.outside, "check.py")
        for argv in ([PY], [PY, "-c", "pass"], [PY, "-m", "unittest"], [PY, "check.py"], [PY, "checks/check.py"],
                     [PY, str(inside)], ["node", "-e", "1"], ["bash", "-lc", "make"], ["env", "make"]):
            with self.subTest(argv=argv):
                self.assertTrue(self.problem(argv))
        self.assertEqual(self.problem([PY, str(outside)]), "")
        self.assertEqual(self.problem([PY, str(outside), "--flag", "data.md"]), "")

    def test_script_link_into_workdir_is_blocked(self):
        inside = self.file(self.work, "check.py")
        link = self.outside / "check.py"
        self.link(link, inside)
        self.assertIn("作業フォルダの中", self.problem([PY, str(link)]))

    def test_dedicated_executable(self):
        outside = self.file(self.outside, "rules.py")
        self.file(self.work, "check.py")
        self.assertEqual(self.problem(["kiro-cli", "chat", "--no-interactive"]), "")
        self.assertEqual(self.problem(["my-check", "report.md"]), "")
        self.assertEqual(self.problem(["my-check", str(outside)]), "")
        self.assertTrue(self.problem(["my-check", "check.py"]))
        self.assertTrue(self.problem(["my-check", str(self.work / "check.py")]))
        # 後ろの引数がコードのファイル・作業フォルダの中を指す形も止める（sed -f、専用ツールの第3引数など）
        for argv in (["sed", "-f", "pwn.sed"], ["sed", "-f", str(self.work / "pwn.sed")],
                     ["my-check", "run", str(self.work / "check.py")],
                     ["my-check", "--script=check.py"],
                     [PY, str(self.file(self.outside, "ok.py")), str(self.work / "check.py")],
                     ["my-check", str(self.work / "payload")]):
            with self.subTest(argv=argv):
                self.assertTrue(self.problem(argv))

    def test_without_workdir_relative_and_runner_forms_are_still_blocked(self):
        for argv in ([PY, "check.py"], ["./tool"], ["make"], [PY, "-c", "pass"], ["my-check", "x.js"]):
            with self.subTest(argv=argv):
                self.assertTrue(self.problem(argv, None))
        self.assertEqual(self.problem(["kiro-cli", "chat"], None), "")

    def test_reason_names_only_argv(self):
        reason = self.problem([PY, "-c", "print('秘密の題名')"])
        self.assertNotIn("秘密の題名", reason)


class GoalBase(Folders):
    def setUp(self):
        super().setUp()
        self.d = self.root / "goal"
        self.assertEqual(run("goal", "init", "--dir", str(self.d), "--name", "見積り")[0], 0)

    def set_policy(self, **values):
        policy = json.loads((self.d / "policy.json").read_text(encoding="utf-8"))
        policy.update(values)
        (self.d / "policy.json").write_text(json.dumps(policy, ensure_ascii=False), encoding="utf-8")

    def state(self) -> dict:
        return json.loads((self.d / "state.json").read_text(encoding="utf-8"))

    def act(self) -> str:
        code, out = run("goal", "act", "--dir", str(self.d), "--now", str(T0))
        self.assertEqual(code, 0)
        return Path(out).read_text(encoding="utf-8") if out else ""

    def propose(self, *props):
        for i, prop in enumerate(props, 1):
            (self.d / "outbox" / f"{i:02d}.json").write_text(json.dumps(prop, ensure_ascii=False), encoding="utf-8")


class DoneCheckTest(GoalBase):
    def test_done_check_in_goal_folder_is_not_run_and_done_is_not_accepted(self):
        self.file(self.d, "check.py", "open('ran', 'w').write('1')\n")
        for check in ([PY, "check.py"], [PY, "-c", "open('ran', 'w').write('1')"], ["make", "check"]):
            with self.subTest(check=check):
                self.set_policy(done_check=check)
                self.propose({"kind": "done", "evidence": []})
                with mock.patch.object(goalie, "run_command") as run_command:
                    comment = self.act()
                run_command.assert_not_called()
                self.assertIn("完了の検査を実行しませんでした", comment)
                self.assertNotEqual(self.state()["status"], "done")
                self.assertFalse((self.d / "ran").exists())

    def test_done_check_outside_runs(self):
        script = self.file(self.outside, "check.py", "open('ran', 'w').write('1')\n")
        self.set_policy(done_check=[PY, str(script)])
        self.propose({"kind": "done", "evidence": []})
        self.assertIn("完了しました", self.act())
        self.assertEqual(self.state()["status"], "done")
        self.assertTrue((self.d / "ran").exists())   # cwd は目標フォルダのまま（スクリプトの実体だけ外に置く）


class CommandsTest(GoalBase):
    def approvals(self):
        return self.state()["approvals"]

    def test_command_in_goal_folder_is_not_run(self):
        self.file(self.d, "tool.py", "open('ran', 'w').write('1')\n")
        self.set_policy(commands={"probe": {"level": "auto", "run": [PY, "tool.py"]}})
        self.propose({"kind": "act", "action": "run", "name": "probe"})
        comment = self.act()
        self.assertEqual(self.approvals()[-1]["status"], "failed")
        self.assertIn("実行しませんでした", comment)
        self.assertFalse((self.d / "ran").exists())

    def test_command_outside_runs(self):
        script = self.file(self.outside, "tool.py", "open('ran', 'w').write('1')\n")
        self.set_policy(commands={"probe": {"level": "auto", "run": [PY, str(script)]}})
        self.propose({"kind": "act", "action": "run", "name": "probe"})
        self.act()
        entry = self.approvals()[-1]
        self.assertEqual(entry["status"], "done")
        self.assertEqual(entry["approved_hash"], goalie.act_approval_hash(entry, goalie.load_policy(self.d)))
        self.assertTrue((self.d / "ran").exists())

    def test_argv_changed_after_approval_is_not_run(self):
        first = self.file(self.outside, "first.py", "open('first', 'w').write('1')\n")
        second = self.file(self.outside, "second.py", "open('second', 'w').write('1')\n")
        self.set_policy(commands={"publish": {"level": "ask", "run": [PY, str(first)]}})
        self.propose({"kind": "act", "action": "run", "name": "publish", "why": "共有する"})
        self.act()
        state = self.state()
        self.assertEqual(state["approvals"][-1]["status"], "pending")
        state["approvals"][-1]["status"] = "approved"   # 人の承認（返信）の代わり
        goalie.save_state(self.d, state)
        self.set_policy(commands={"publish": {"level": "ask", "run": [PY, str(second)]}})
        comment = self.act()
        self.assertEqual(self.approvals()[-1]["status"], "failed")
        self.assertIn("実行しませんでした", comment)
        self.assertFalse((self.d / "first").exists())
        self.assertFalse((self.d / "second").exists())
        rows = goalie.json_lines(self.d / "journal.jsonl")
        self.assertIn("mismatch", [r.get("result") for r in rows if r["kind"] == "approval-hash"])

    def test_auto_entry_left_approved_is_rechecked_against_latest_argv(self):
        first = self.file(self.outside, "first.py", "open('first', 'w').write('1')\n")
        second = self.file(self.outside, "second.py", "open('second', 'w').write('1')\n")
        self.set_policy(commands={"lint": {"level": "auto", "run": [PY, str(first)]}})
        entry = {"id": "a9", "action": "run", "proposal": {"name": "lint"}, "status": "approved",
                 "decided_by": "policy", "summary": "lint"}
        entry["approved_hash"] = goalie.act_approval_hash(entry, goalie.load_policy(self.d))
        state = self.state()
        state["approvals"] = [entry]
        goalie.save_state(self.d, state)
        self.set_policy(commands={"lint": {"level": "auto", "run": [PY, str(second)]}})
        self.act()
        self.assertEqual(self.approvals()[-1]["status"], "failed")
        self.assertFalse((self.d / "second").exists())

    def test_run_without_recorded_hash_is_not_run(self):
        script = self.file(self.outside, "tool.py", "open('ran', 'w').write('1')\n")
        self.set_policy(commands={"probe": {"level": "ask", "run": [PY, str(script)]}})
        state = self.state()
        state["approvals"] = [{"id": "a9", "action": "run", "proposal": {"name": "probe"}, "status": "approved",
                               "summary": "probe"}]
        goalie.save_state(self.d, state)
        self.act()
        self.assertEqual(self.approvals()[-1]["status"], "failed")
        self.assertFalse((self.d / "ran").exists())


    def test_deny_and_timeout_change_after_approval_are_not_run(self):
        # くもじろう再確認 P1: 承認後に level=deny・timeout 変更（argv 同一）でも実行しない
        script = self.file(self.outside, "tool.py", "open('ran', 'w').write('1')\n")
        self.set_policy(commands={"probe": {"level": "ask", "run": [PY, str(script)], "timeout": 1}})
        self.propose({"kind": "act", "action": "run", "name": "probe", "why": "確かめる"})
        self.act()
        state = self.state()
        state["approvals"][-1]["status"] = "approved"
        goalie.save_state(self.d, state)
        self.set_policy(commands={"probe": {"level": "deny", "run": [PY, str(script)], "timeout": 300}})
        comment = self.act()
        self.assertEqual(self.approvals()[-1]["status"], "failed")
        self.assertIn("deny", comment)
        self.assertFalse((self.d / "ran").exists())

    def test_script_swapped_after_approval_is_not_run(self):
        # argv が同一でも外部スクリプトの中身が差し替わったら、固定した版ではないので実行しない
        script = self.file(self.outside, "tool.py", "open('ran', 'w').write('1')\n")
        self.set_policy(commands={"probe": {"level": "ask", "run": [PY, str(script)]}})
        self.propose({"kind": "act", "action": "run", "name": "probe", "why": "確かめる"})
        self.act()
        state = self.state()
        state["approvals"][-1]["status"] = "approved"
        goalie.save_state(self.d, state)
        script.write_text("open('ran', 'w').write('2')\n", encoding="utf-8")
        self.act()
        self.assertEqual(self.approvals()[-1]["status"], "failed")
        self.assertFalse((self.d / "ran").exists())


    def test_helper_swapped_after_approval_is_not_run(self):
        # スクリプト単体でなくフォルダ一式（helper などの依存）も固定する
        script = self.file(self.outside, "tool.py", "import helper\nopen('ran', 'w').write(helper.VALUE)\n")
        helper = self.file(self.outside, "helper.py", "VALUE = 'old'\n")
        self.set_policy(commands={"probe": {"level": "ask", "run": [PY, str(script)]}})
        self.propose({"kind": "act", "action": "run", "name": "probe", "why": "確かめる"})
        self.act()
        state = self.state()
        state["approvals"][-1]["status"] = "approved"
        goalie.save_state(self.d, state)
        helper.write_text("VALUE = 'new'\n", encoding="utf-8")
        self.act()
        self.assertEqual(self.approvals()[-1]["status"], "failed")
        self.assertFalse((self.d / "ran").exists())


    def test_unfingerprintable_folder_is_not_approved(self):
        # 指紋を作れないフォルダ（上限超過）は空文字同士の一致で通さず、承認を発行しない
        script = self.file(self.outside, "tool.py", "import helper\nopen('ran', 'w').write('1')\n")
        self.file(self.outside, "helper.py", "VALUE = 1\n")
        self.set_policy(commands={"probe": {"level": "auto", "run": [PY, str(script)]}})
        self.propose({"kind": "act", "action": "run", "name": "probe"})
        with mock.patch.object(check_gate, "BUNDLE_MAX_FILES", 1):
            self.act()
        self.assertFalse((self.d / "ran").exists())
        self.assertFalse([a for a in self.approvals() if a.get("status") == "done"])


    def test_nonexistent_executable_is_not_approved(self):
        self.set_policy(commands={"probe": {"level": "auto", "run": ["goalie-dummy-exe-not-installed-12345"]}})
        self.propose({"kind": "act", "action": "run", "name": "probe"})
        self.act()
        self.assertFalse([a for a in self.approvals() if a.get("status") in ("approved", "done")])
        self.assertEqual(check_gate.argv_file_digests(["goalie-dummy-exe-not-installed-12345"]),
                         {"goalie-dummy-exe-not-installed-12345": ""})


class StepsCheckTest(Folders):
    def judge(self, check):
        data = {"config": {"check": check, "check_timeout_min": 1,
                           "check_digests": check_gate.argv_file_digests(check)},
                "dir": str(self.work), "check_tries": 0}
        self.assertEqual(runner._judge_work(data, "ok", "した", []), "")
        return data

    def test_check_in_destination_fails_without_running(self):
        self.file(self.work, "check.py", "open('ran', 'w').write('1')\n")
        for check in ([PY, "check.py"], [PY, "-c", "open('ran', 'w').write('1')"], ["npm", "test"]):
            with self.subTest(check=check):
                with mock.patch.object(runner, "run_check") as run_check:
                    data = self.judge(check)
                run_check.assert_not_called()
                self.assertEqual(data["outcome"], "failed")
                self.assertTrue(data["check"].startswith("不合格"))
                self.assertIn("実行せず", data["check"])
                self.assertFalse((self.work / "ran").exists())

    def test_check_outside_runs(self):
        script = self.file(self.outside, "check.py", "open('ran', 'w').write('1')\n")
        data = self.judge([PY, str(script)])
        self.assertEqual((data["outcome"], data["check"]), ("ok", "通過"))
        self.assertTrue((self.work / "ran").exists())

    def test_check_in_other_registered_target_fails_without_running(self):
        # くもじろう再確認 P1: 作業先 A の検査が、登録した別の作業先 B のスクリプトを実行しない
        hub = self.root / "hub"
        box = hub / ".copilot-jobs"
        box.mkdir(parents=True)
        other = self.root / "other"
        script = self.file(other, "check.py", "open('ran', 'w').write('1')\n")
        runner.save_targets(box, {"targets": {
            "a": {"dir": str(self.work)}, "b": {"dir": str(other)}}})
        data = {"config": {"check": [PY, str(script)], "check_timeout_min": 1},
                "dir": str(self.work), "check_tries": 0}
        with mock.patch.object(runner, "run_check") as run_check:
            self.assertEqual(runner._judge_work(data, "ok", "した", [], box), "")
        run_check.assert_not_called()
        self.assertEqual(data["outcome"], "failed")
        self.assertIn("実行せず", data["check"])

    def test_check_script_swapped_after_dispatch_fails_without_running(self):
        script = self.file(self.outside, "check.py", "open('ran', 'w').write('1')\n")
        check = [PY, str(script)]
        data = {"config": {"check": check, "check_timeout_min": 1,
                           "check_digests": check_gate.argv_file_digests(check)},
                "dir": str(self.work), "check_tries": 0}
        script.write_text("open('ran', 'w').write('2')\n", encoding="utf-8")
        with mock.patch.object(runner, "run_check") as run_check:
            self.assertEqual(runner._judge_work(data, "ok", "した", []), "")
        run_check.assert_not_called()
        self.assertEqual(data["outcome"], "failed")
        self.assertIn("変わっています", data["check"])

    def test_old_steps_without_digests_fail_without_running(self):
        script = self.file(self.outside, "check.py", "open('ran', 'w').write('1')\n")
        data = {"config": {"check": [PY, str(script)], "check_timeout_min": 1},
                "dir": str(self.work), "check_tries": 0}
        with mock.patch.object(runner, "run_check") as run_check:
            self.assertEqual(runner._judge_work(data, "ok", "した", []), "")
        run_check.assert_not_called()
        self.assertEqual(data["outcome"], "failed")
        self.assertIn("指紋が固定されていない", data["check"])

    def test_empty_digest_pin_fails_without_running(self):
        script = self.file(self.outside, "check.py", "open('ran', 'w').write('1')\n")
        check = [PY, str(script)]
        digests = check_gate.argv_file_digests(check)
        digests[str(self.outside) + "/"] = ""   # 旧形式の空文字指紋
        data = {"config": {"check": check, "check_timeout_min": 1, "check_digests": digests},
                "dir": str(self.work), "check_tries": 0}
        with mock.patch.object(runner, "run_check") as run_check:
            self.assertEqual(runner._judge_work(data, "ok", "した", []), "")
        run_check.assert_not_called()
        self.assertEqual(data["outcome"], "failed")




class KiroCommandsTest(Folders):
    def config(self, command, usage=None):
        config = {"daily_credit_limit": 100, "remaining_credit_threshold": 20, "max_credits_per_run": 10,
                  "timeout_sec": 5, "command": command}
        if usage is not None:
            config["usage_command"] = usage
        return config

    def test_kiro_commands(self):
        box = self.work   # 受け箱（LLM が報告を書く）を基準にする。ハブ（box の親）も除外する
        inside = self.file(box, "tmp/kiro.py")
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        outside = self.file(Path(other.name).resolve(), "kiro.py")
        in_hub = self.file(self.outside, "kiro.py")   # ハブの中（受け箱の外）も実行しない
        self.assertIsNone(runner.kiro_commands(self.config([PY, str(in_hub)]), box))
        self.assertIsNotNone(runner.kiro_commands(self.config(["kiro-cli", "chat"]), box))
        self.assertIsNotNone(runner.kiro_commands(self.config([PY, str(outside)]), box))
        self.assertIsNone(runner.kiro_commands(self.config([PY, str(inside)]), box))
        self.assertIsNone(runner.kiro_commands(self.config([PY, "kiro.py"])))
        self.assertIsNone(runner.kiro_commands(self.config(["kiro-cli", "chat"], ["make", "usage"])))
        self.assertIsNone(runner.kiro_commands(self.config([PY, "-c", "print(1)"])))


if __name__ == "__main__":
    unittest.main()
