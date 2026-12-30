"""検査以外の実行経路: 人が書いた設定の argv を、LLM が書ける作業フォルダのそばで実行してよいかの判定と、
ウィザードでの明示登録・依存一式の固定コピーからの実行・共通の排他での照合（check_gate.run_configured）。

不変条件「goalie は LLM が書き込める場所のファイルを実行しない」を、policy.json の done_check・commands[].run、
targets.json の steps.check・hub_steps.check・Kiro の command / usage_command にも当てる。
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import check_gate  # noqa: E402
import goalie  # noqa: E402
import runner  # noqa: E402
import system_setup  # noqa: E402
from registration import register  # noqa: E402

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

    def test_dedicated_relative_arg_to_existing_file_in_workdir_is_blocked(self):
        # 専用・不明の実行ファイルの相対の引数が、作業フォルダ（起動先）・LLM が書ける場所の既存のファイルを指す形
        self.file(self.work, "payload", "x")
        self.file(self.work, "run.ps1", "x")
        self.file(self.work, "sub/payload", "x")
        self.file(self.work, ".hidden", "x")
        other = self.root / "other"
        self.file(other, "payload", "x")
        for argv in (["my-check", "payload"], ["my-check", "./payload"], ["my-check", "sub/payload"],
                     ["my-check", "sub\\payload" if os.name == "nt" else "./sub/payload"], ["my-check", ".hidden"],
                     ["my-check", "run.ps1"], ["my-check", "--input=payload"], ["my-check", "../other/payload"]):
            with self.subTest(argv=argv):
                self.assertTrue(check_gate.configured_argv_problem(argv, self.work, extra_workdirs=[other]))
        # 起動先が作業フォルダと別でも、起動先の既存のファイルを指す相対の引数は止める
        self.assertTrue(check_gate.configured_argv_problem(["my-check", "payload"], other, cwd=other))
        # 無いファイル・フォルダ・Kiro のサブコマンドとフラグは通す
        for argv in (["my-check", "report.md"], ["my-check", "sub"], ["kiro-cli", "chat", "--no-interactive"],
                     ["kiro-cli", "chat", "--no-interactive", "/usage"]):
            with self.subTest(argv=argv):
                self.assertEqual(self.problem(argv), "")
        # 汎用の実行器 + 作業フォルダの外のスクリプトの後ろのデータ引数は、作業フォルダにあっても通す
        script = self.file(self.outside, "check.py")
        self.file(self.work, "data.md", "x")
        self.assertEqual(self.problem([PY, str(script), "--flag", "data.md"]), "")

    def test_reason_names_only_argv(self):
        reason = self.problem([PY, "-c", "print('秘密の題名')"])
        self.assertNotIn("秘密の題名", reason)



def write(path: Path, body: str = "print('x')\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


# 固定コピーから動いたかを確かめるスクリプト（cwd に __file__ と helper の場所を書く）
WHERE = ("import os, sys, helper\n"
         "open('where.json', 'w').write(__import__('json').dumps({'file': os.path.abspath(__file__), "
         "'helper': os.path.abspath(helper.__file__), 'value': helper.VALUE}))\n")


class PlanTest(Folders):
    """登録の案（check_gate.configured_plan）。作れないものは登録できない（確認待ち）。"""

    def plan(self, argv, **extra):
        return check_gate.configured_plan(key="t", argv=argv, cwd=str(self.work), timeout=60,
                                          workdir=self.work, **extra)

    def test_generic_with_bundle_and_dedicated_without(self):
        script = write(self.outside / "checks" / "check.py")
        plan = self.plan([PY, str(script)])
        self.assertEqual(plan["executor"]["kind"], "generic")
        self.assertEqual(plan["bundle"]["source"], str(script.parent))
        self.assertEqual(plan["bundle"]["args"], {"1": "check.py"})
        self.assertEqual(plan["home"], "temp")
        self.assertRegex(plan["executor"]["sha256"], r"^[0-9a-f]{64}$")
        self.assertNotIn(str(self.work), plan["env_path"])
        exe = write(self.outside / "bin" / "mytool", "#!/bin/sh\necho ok\n")
        exe.chmod(0o755)
        plan = self.plan([str(exe), "report.md"])
        self.assertIsNone(plan["bundle"])
        self.assertEqual(plan["home"], "keep")

    def test_unfingerprintable_and_missing_are_not_registered(self):
        script = write(self.outside / "checks" / "check.py")
        write(self.outside / "checks" / "helper.py")
        with mock.patch.object(check_gate, "BUNDLE_MAX_FILES", 1):
            with self.assertRaises(check_gate.GateError):
                self.plan([PY, str(script)])
        with self.assertRaises(check_gate.GateError) as caught:
            self.plan(["goalie-dummy-exe-not-installed-12345"])
        self.assertEqual(caught.exception.code, "exe-missing")
        linked = self.outside / "linked"
        linked.mkdir()
        self.link(linked / "helper.py", script)
        write(linked / "main.py")
        with self.assertRaises(check_gate.GateError):
            self.plan([PY, str(linked / "main.py")])

    def test_runner_option_and_relative_forms_are_not_registered(self):
        for argv in (["make", "check"], [PY, "-m", "pytest"], [PY, "check.py"], [PY, "-c", "pass"]):
            with self.subTest(argv=argv), self.assertRaises(check_gate.GateError):
                self.plan(argv)

    def test_script_folder_overlapping_llm_writable_place_is_not_registered(self):
        # スクリプトのフォルダが作業フォルダを含む（フォルダ一式に作業フォルダが入る）形も登録しない
        script = write(self.root / "check.py")
        with self.assertRaises(check_gate.GateError):
            self.plan([PY, str(script)])
        other = self.root / "other"
        theirs = write(other / "checks" / "check.py")
        with self.assertRaises(check_gate.GateError):
            self.plan([PY, str(theirs)], excluded=[other])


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

    def ledger(self) -> list:
        return check_gate.load_approvals(self.d / goalie.JOB_BOX)

    def done(self) -> str:
        self.propose({"kind": "done", "evidence": []})
        return self.act()


class DoneCheckTest(GoalBase):
    def test_done_check_in_goal_folder_is_not_run_and_done_is_not_accepted(self):
        self.file(self.d, "check.py", "open('ran', 'w').write('1')\n")
        for check in ([PY, "check.py"], [PY, "-c", "open('ran', 'w').write('1')"], ["make", "check"]):
            with self.subTest(check=check):
                self.set_policy(done_check=check)
                comment = self.done()
                self.assertIn("完了の検査を実行しませんでした", comment)
                self.assertNotEqual(self.state()["status"], "done")
                self.assertFalse((self.d / "ran").exists())

    def test_unregistered_done_check_is_not_run_and_not_pinned(self):
        script = self.file(self.outside / "checks", "check.py", "open('ran', 'w').write('1')\n")
        self.set_policy(done_check=[PY, str(script)])
        for pin in (None, {}, {"argv": [PY, str(script)], "digests": {}}, "broken"):
            with self.subTest(pin=pin):
                state = self.state()
                if pin is not None:
                    state["done_check_pin"] = pin   # 旧版の固定の控え（欠落・破損・指紋なし）は初回とみなさない
                goalie.save_state(self.d, state)
                comment = self.done()
                self.assertIn("明示登録されていません", comment)
                self.assertNotEqual(self.state()["status"], "done")
                self.assertFalse((self.d / "ran").exists())
                self.assertEqual(self.ledger(), [])   # 自動で登録しない

    def test_registered_done_check_runs_from_bundle_copy(self):
        script = self.file(self.outside / "checks", "check.py", WHERE)
        self.file(self.outside / "checks", "helper.py", "VALUE = 'bundle'\n")
        self.set_policy(done_check=[PY, str(script)])
        register(self.d)
        self.assertIn("完了しました", self.done())
        self.assertEqual(self.state()["status"], "done")
        where = json.loads((self.d / "where.json").read_text(encoding="utf-8"))   # cwd は目標フォルダのまま
        self.assertNotIn(str(self.outside), where["file"])
        self.assertNotIn(str(self.outside), where["helper"])
        self.assertEqual(Path(where["file"]).parent, Path(where["helper"]).parent)
        self.assertEqual(where["value"], "bundle")

    def assert_not_run_after(self, change):
        script = self.file(self.outside / "checks", "check.py", "import helper\nopen('ran', 'w').write('1')\n")
        helper = self.file(self.outside / "checks", "helper.py", "VALUE = 1\n")
        self.set_policy(done_check=[PY, str(script)])
        register(self.d)
        change(script, helper)
        comment = self.done()
        self.assertIn("完了の検査を実行しませんでした", comment)
        self.assertFalse((self.d / "ran").exists())
        self.assertNotEqual(self.state()["status"], "done")

    def test_registration_deleted_then_script_changed_is_not_repinned(self):
        # 控え（登録）を削除→外部スクリプトを変更→再度完了報告、で再固定されず変更版も実行されない
        script = self.file(self.outside / "checks", "check.py", "open('ran', 'w').write('1')\n")
        self.set_policy(done_check=[PY, str(script)])
        register(self.d)
        runner.write_export_json(self.d / goalie.JOB_BOX / check_gate.APPROVALS_NAME, {"approvals": []})
        script.write_text("open('ran', 'w').write('2')\n", encoding="utf-8")
        comment = self.done()
        self.assertIn("明示登録されていません", comment)
        self.assertNotEqual(self.state()["status"], "done")
        self.assertFalse((self.d / "ran").exists())
        self.assertEqual(self.ledger(), [])   # 人の再登録なしに自動で固定し直さない

    def test_helper_symlink_to_workdir_is_not_registered_or_run(self):
        # helper.py が作業先へのシンボリックリンクなら登録できず、登録後にリンクへ差し替えても実行しない
        script = self.file(self.outside / "checks", "check.py", "import helper\nopen('ran', 'w').write('1')\n")
        evil = self.file(self.d, "helper.py", "VALUE = 'workdir'\n")
        self.link(self.outside / "checks" / "helper.py", evil)
        self.set_policy(done_check=[PY, str(script)])
        with self.assertRaises(AssertionError):
            register(self.d)
        self.assertEqual(self.ledger(), [])
        (self.outside / "checks" / "helper.py").unlink()
        helper = self.file(self.outside / "checks", "helper.py", "VALUE = 1\n")
        register(self.d)
        helper.unlink()
        self.link(helper, evil)
        evil.write_text("VALUE = 'changed'\n", encoding="utf-8")
        comment = self.done()
        self.assertIn("完了の検査を実行しませんでした", comment)
        self.assertFalse((self.d / "ran").exists())
        self.assertNotEqual(self.state()["status"], "done")

    def test_helper_or_script_swapped_after_registration_is_not_run(self):
        self.assert_not_run_after(lambda script, helper: helper.write_text("VALUE = 2\n", encoding="utf-8"))

    def test_script_swapped_after_registration_is_not_run(self):
        self.assert_not_run_after(lambda script, helper: script.write_text("open('ran', 'w').write('2')\n",
                                                                           encoding="utf-8"))

    def test_argv_changed_after_registration_is_not_run(self):
        self.assert_not_run_after(lambda script, helper: self.set_policy(done_check=[PY, str(script), "--x"]))

    def test_stored_bundle_tampered_is_not_run(self):
        def tamper(script, helper):
            entry = self.ledger()[-1]
            (self.d / goalie.JOB_BOX / check_gate.BUNDLES_DIR / entry["id"] / "bundle" / "helper.py").write_text(
                "VALUE = 3\n", encoding="utf-8")
        self.assert_not_run_after(tamper)

    def test_invalid_registration_records_are_not_accepted(self):
        # 空文字の指紋・{}・欠けた項目の登録は互換でも通さない
        def corrupt(value):
            def change(script, helper):
                items = self.ledger()
                items[-1]["executor"] = value
                runner.write_export_json(self.d / goalie.JOB_BOX / check_gate.APPROVALS_NAME, {"approvals": items})
            return change
        for value in ({}, {"path": PY, "real": PY, "sha256": "", "kind": "generic"}):
            with self.subTest(value=value):
                self.setUp()
                self.assert_not_run_after(corrupt(value))

    def test_exception_entry_does_not_permit_configured_path(self):
        # 例外登録（exception の付いた承認）は設定コマンドの許可にならない（二重の許可経路を作らない）
        def as_exception(script, helper):
            items = self.ledger()
            items[-1]["exception"] = {"id": "ex1", "expires_at": "2999-01-01T00:00:00+00:00"}
            runner.write_export_json(self.d / goalie.JOB_BOX / check_gate.APPROVALS_NAME, {"approvals": items})
        self.assert_not_run_after(as_exception)

    def test_code_search_paths_and_path_swap_do_not_inject(self):
        script = self.file(self.outside / "checks", "check.py",
                           "import json\ntry:\n    import injected\n    hit = injected.WHO\nexcept ImportError:\n"
                           "    hit = None\nopen('probe.json', 'w').write(json.dumps({'hit': hit}))\n")
        evil = self.root / "evil"
        self.file(evil, "injected.py", "WHO = 'pythonpath'\n")
        self.file(self.d, "injected.py", "WHO = 'cwd'\n")   # 起動先（目標フォルダ）のモジュール
        home = self.root / "home"
        site = home / ".local" / "lib" / f"python{sys.version_info[0]}.{sys.version_info[1]}" / "site-packages"
        self.file(site, "injected.py", "WHO = 'user-site'\n")
        self.set_policy(done_check=[PY, str(script)])
        register(self.d)
        with mock.patch.dict(os.environ, {"PYTHONPATH": str(evil), "HOME": str(home), "PYTHONSTARTUP": str(evil)}):
            self.assertIn("完了しました", self.done())
        self.assertEqual(json.loads((self.d / "probe.json").read_text(encoding="utf-8")), {"hit": None})

    @unittest.skipIf(os.name == "nt", "実行できるシェルスクリプトで実行器のすり替えを作る")
    def test_path_change_does_not_swap_registered_executor(self):
        name = Path(PY).name
        fake = self.root / "fakebin"
        self.file(fake, name, "#!/bin/sh\necho swapped > swapped\n").chmod(0o755)
        script = self.file(self.outside / "checks", "check.py", "open('ran', 'w').write('1')\n")
        with mock.patch.dict(os.environ, {"PATH": str(Path(PY).parent) + os.pathsep + os.environ.get("PATH", "")}):
            self.set_policy(done_check=[name, str(script)])
            register(self.d)
        with mock.patch.dict(os.environ, {"PATH": str(fake) + os.pathsep + os.environ.get("PATH", "")}):
            self.assertIn("完了しました", self.done())
        self.assertTrue((self.d / "ran").exists())
        self.assertFalse((self.d / "swapped").exists())

    def test_lock_timeout_is_not_run(self):
        script = self.file(self.outside / "checks", "check.py", "open('ran', 'w').write('1')\n")
        self.set_policy(done_check=[PY, str(script)])
        register(self.d)
        held, release = threading.Event(), threading.Event()

        def hold():
            with check_gate.gate_lock(self.d / goalie.JOB_BOX):
                held.set()
                release.wait(10)

        thread = threading.Thread(target=hold)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(release.set)
        held.wait(5)
        with mock.patch.object(check_gate, "GATE_LOCK_WAIT", 0.3):
            comment = self.done()
        self.assertIn("排他を取れませんでした", comment)
        self.assertFalse((self.d / "ran").exists())
        self.assertNotEqual(self.state()["status"], "done")


class CommandsTest(GoalBase):
    def approvals(self):
        return self.state()["approvals"]

    def command(self, body="open('ran', 'w').write('1')\n", level="auto", **extra):
        script = self.file(self.outside / "tools", "tool.py", body)
        self.set_policy(commands={"probe": {"level": level, "run": [PY, str(script)], **extra}})
        return script

    def approve_last(self):
        state = self.state()
        state["approvals"][-1]["status"] = "approved"   # 人の承認（返信）の代わり
        goalie.save_state(self.d, state)

    def test_command_in_goal_folder_is_not_approved(self):
        self.file(self.d, "tool.py", "open('ran', 'w').write('1')\n")
        self.set_policy(commands={"probe": {"level": "auto", "run": [PY, "tool.py"]}})
        self.propose({"kind": "act", "action": "run", "name": "probe"})
        self.act()
        self.assertEqual(self.approvals(), [])
        self.assertFalse((self.d / "ran").exists())

    def test_unregistered_command_is_not_approved_auto_or_ask(self):
        for level, extra in (("auto", {}), ("ask", {"why": "確かめる"})):
            with self.subTest(level=level):
                self.command(level=level)
                self.propose({"kind": "act", "action": "run", "name": "probe", **extra})
                self.act()
                self.assertEqual(self.approvals(), [])
                self.assertFalse((self.d / "ran").exists())
                self.assertEqual(self.ledger(), [])

    def test_nonexistent_bare_name_gets_no_approval(self):
        self.set_policy(commands={"probe": {"level": "auto", "run": ["goalie-dummy-exe-not-installed-12345"]}})
        with self.assertRaises(AssertionError):
            register(self.d)
        self.propose({"kind": "act", "action": "run", "name": "probe"})
        self.act()
        self.assertEqual(self.approvals(), [])

    def test_registered_auto_command_runs(self):
        self.command()
        register(self.d)
        self.propose({"kind": "act", "action": "run", "name": "probe"})
        self.act()
        entry = self.approvals()[-1]
        self.assertEqual(entry["status"], "done")
        self.assertEqual(entry["registration_id"], self.ledger()[-1]["id"])
        self.assertTrue((self.d / "ran").exists())

    def test_registered_ask_command_runs_after_approval(self):
        self.command(level="ask")
        register(self.d)
        self.propose({"kind": "act", "action": "run", "name": "probe", "why": "確かめる"})
        self.act()
        self.assertEqual(self.approvals()[-1]["status"], "pending")
        self.approve_last()
        self.act()
        self.assertEqual(self.approvals()[-1]["status"], "done")
        self.assertTrue((self.d / "ran").exists())

    def assert_blocked_after_approval(self, change, word="実行しませんでした"):
        script = self.command(level="ask", timeout=60)
        helper = self.file(self.outside / "tools", "helper.py", "VALUE = 1\n")
        register(self.d)
        self.propose({"kind": "act", "action": "run", "name": "probe", "why": "確かめる"})
        self.act()
        self.approve_last()
        change(script, helper)
        comment = self.act()
        self.assertEqual(self.approvals()[-1]["status"], "failed")
        self.assertIn(word, comment)
        self.assertFalse((self.d / "ran").exists())

    def test_deny_after_approval_is_not_run(self):
        self.assert_blocked_after_approval(lambda s, h: self.set_policy(commands={"probe": {
            "level": "deny", "run": [PY, str(s)], "timeout": 60}}), "deny")

    def test_timeout_change_after_approval_is_not_run(self):
        self.assert_blocked_after_approval(lambda s, h: self.set_policy(commands={"probe": {
            "level": "ask", "run": [PY, str(s)], "timeout": 300}}))

    def test_argv_change_after_approval_is_not_run(self):
        self.assert_blocked_after_approval(lambda s, h: self.set_policy(commands={"probe": {
            "level": "ask", "run": [PY, str(s), "--x"], "timeout": 60}}))

    def test_helper_swap_after_approval_is_not_run(self):
        self.assert_blocked_after_approval(lambda s, h: h.write_text("VALUE = 2\n", encoding="utf-8"))

    def test_reregistration_after_approval_needs_new_proposal(self):
        self.assert_blocked_after_approval(lambda s, h: register(self.d))

    def test_deny_confirmed_before_launch_inside_lock_is_not_run(self):
        # 照合（_act の前半）の後、起動の直前の再照合（共通の排他の中）までに deny が確定したら実行しない
        script = self.command(level="auto")
        register(self.d)
        real = check_gate.run_configured

        def deny_then_run(box, key, reload, **kwargs):
            self.set_policy(commands={"probe": {"level": "deny", "run": [PY, str(script)]}})
            return real(box, key, reload, **kwargs)

        self.propose({"kind": "act", "action": "run", "name": "probe"})
        with mock.patch.object(check_gate, "run_configured", side_effect=deny_then_run):
            self.act()
        self.assertEqual(self.approvals()[-1]["status"], "failed")
        self.assertFalse((self.d / "ran").exists())

    def test_deny_after_launch_applies_from_next_time(self):
        # 起動を確定した後の deny は、動いているものは止めず次回から効く（排他は起動後に外れている）
        body = ("import json, sys\nsys.path.insert(0, %r)\nimport check_gate\nfrom pathlib import Path\n"
                "free = True\ntry:\n    with check_gate.gate_lock(Path(%r), wait=0):\n        pass\n"
                "except check_gate.GateError:\n    free = False\n"
                "p = Path(%r)\ndata = json.loads(p.read_text(encoding='utf-8'))\n"
                "data['commands']['probe']['level'] = 'deny'\np.write_text(json.dumps(data), encoding='utf-8')\n"
                "open('ran', 'a').write('1' if free else 'L')\n") % (
            str(Path(check_gate.__file__).parent), str(self.d / goalie.JOB_BOX), str(self.d / "policy.json"))
        self.command(body)
        register(self.d)
        self.propose({"kind": "act", "action": "run", "name": "probe"})
        self.act()
        self.assertEqual((self.d / "ran").read_text(encoding="utf-8"), "1")   # 1 回目は動き、排他は外れていた
        self.propose({"kind": "act", "action": "run", "name": "probe"})
        self.act()
        self.assertEqual((self.d / "ran").read_text(encoding="utf-8"), "1")   # 2 回目は deny で承認されない

    def test_run_without_recorded_hash_is_not_run(self):
        self.command(level="ask")
        register(self.d)
        state = self.state()
        state["approvals"] = [{"id": "a9", "action": "run", "proposal": {"name": "probe"}, "status": "approved",
                               "summary": "probe"}]
        goalie.save_state(self.d, state)
        self.act()
        self.assertEqual(self.approvals()[-1]["status"], "failed")
        self.assertFalse((self.d / "ran").exists())


class StepsCheckTest(Folders):
    def setUp(self):
        super().setUp()
        self.hub = self.root / "hub"
        self.box = self.hub / runner.BOX_NAME
        self.box.mkdir(parents=True)

    def configure(self, check, **targets):
        runner.save_targets(self.box, {"targets": {"app": {"dir": str(self.work), "steps": {
            "check": check, "check_timeout_min": 1}}, **targets}})

    def judge(self, config=None):
        config = config if config is not None else runner.steps_config(self.box, str(self.work))
        data = {"config": config, "dir": str(self.work), "check_tries": 0}
        self.assertEqual(runner._judge_work(data, "ok", "した", [], self.box), "")
        return data

    def test_check_in_destination_fails_without_running(self):
        self.file(self.work, "check.py", "open('ran', 'w').write('1')\n")
        for check in ([PY, "check.py"], [PY, "-c", "open('ran', 'w').write('1')"], ["npm", "test"]):
            with self.subTest(check=check):
                self.configure(check)
                data = self.judge()
                self.assertEqual(data["outcome"], "failed")
                self.assertIn("実行せず", data["check"])
                self.assertFalse((self.work / "ran").exists())

    def test_unregistered_check_fails_without_running(self):
        script = self.file(self.outside / "checks", "check.py", "open('ran', 'w').write('1')\n")
        self.configure([PY, str(script)])
        data = self.judge()
        self.assertEqual((data["outcome"], data["check_tries"]), ("failed", 0))
        self.assertIn("明示登録されていません", data["check"])
        self.assertFalse((self.work / "ran").exists())

    def test_registered_check_runs_from_bundle(self):
        script = self.file(self.outside / "checks", "check.py", WHERE)
        self.file(self.outside / "checks", "helper.py", "VALUE = 'bundle'\n")
        self.configure([PY, str(script)])
        self.assertEqual(register(self.hub), [runner.step_check_key(str(self.work), False)])
        data = self.judge()
        self.assertEqual((data["outcome"], data["check"]), ("ok", "通過"))
        where = json.loads((self.work / "where.json").read_text(encoding="utf-8"))
        self.assertNotIn(str(self.outside), where["file"])
        self.assertNotIn(str(self.outside), where["helper"])

    def test_old_format_steps_fail_without_running(self):
        # 明示登録の前の形（check_digests あり・なし・空文字の指紋）は、登録があっても照合を飛ばさず動かさない
        script = self.file(self.outside / "checks", "check.py", "open('ran', 'w').write('1')\n")
        self.configure([PY, str(script)])
        register(self.hub)
        for config in ({"check": [PY, str(script)], "check_timeout_min": 1},
                       {"check": [PY, str(script)], "check_timeout_min": 1, "check_digests": {}},
                       {"check": [PY, str(script)], "check_timeout_min": 1, "check_digests": {str(script): ""}}):
            with self.subTest(config=config):
                data = self.judge(config)
                self.assertEqual(data["outcome"], "failed")
                self.assertIn("旧形式", data["check"])
                self.assertFalse((self.work / "ran").exists())

    def test_check_changed_after_registration_fails_without_running(self):
        script = self.file(self.outside / "checks", "check.py", "open('ran', 'w').write('1')\n")
        self.configure([PY, str(script)])
        register(self.hub)
        config = runner.steps_config(self.box, str(self.work))
        self.configure([PY, str(script), "--x"])   # 振り分けの後で targets.json の検査を書き換えた
        data = self.judge(config)
        self.assertEqual(data["outcome"], "failed")
        self.assertFalse((self.work / "ran").exists())
        script.write_text("open('ran', 'w').write('2')\n", encoding="utf-8")
        self.configure([PY, str(script)])
        data = self.judge()
        self.assertEqual(data["outcome"], "failed")
        self.assertFalse((self.work / "ran").exists())

    def test_script_in_other_registered_target_cannot_be_registered(self):
        other = self.root / "other"
        script = self.file(other / "checks", "check.py", "open('ran', 'w').write('1')\n")
        self.configure([PY, str(script)], b={"dir": str(other)})
        items = system_setup.configured_candidates(self.hub)
        self.assertEqual([i["status"] for i in items], ["blocked"])
        with self.assertRaises(AssertionError):
            register(self.hub)
        data = self.judge()
        self.assertEqual(data["outcome"], "failed")
        self.assertFalse((self.work / "ran").exists())


KIRO_STUB = """
import json, sys
args = sys.argv[1:]
open(%r, 'a').write(' '.join(args) + '\\n')
if args[-1:] == ['/usage']:
    print('Remaining credits: 500')
else:
    sys.stdin.read()
    print(json.dumps({'report': 'Kiro report'}))
"""


class KiroTest(Folders):
    def setUp(self):
        super().setUp()
        self.hub = self.root / "hub"
        self.box = self.hub / runner.BOX_NAME
        self.box.mkdir(parents=True)
        self.calls = self.root / "calls.txt"
        self.stub = self.file(self.outside / "kiro", "kiro.py", KIRO_STUB % str(self.calls))
        self.config = {"daily_credit_limit": 100, "remaining_credit_threshold": 20, "max_credits_per_run": 10,
                       "timeout_sec": 10, "command": [PY, str(self.stub), "chat"]}
        runner.save_targets(self.box, {"targets": {}, "engine_switch": {"kiro": self.config}})

    def run_kiro(self):
        return runner.run_kiro(self.box, "job1", "investigation", "調べる", None, self.config)

    def test_unregistered_kiro_is_not_run_even_with_old_pin(self):
        self.assertEqual(self.run_kiro()[1], "kiro_command_changed")
        pin = self.box / "kiro-command-pin.json"
        for body in ("{}", "broken", json.dumps({"command": self.config["command"], "usage": [], "digests": {}})):
            pin.write_text(body, encoding="utf-8")
            self.assertEqual(self.run_kiro()[1], "kiro_command_changed")
            self.assertEqual(pin.read_text(encoding="utf-8"), body)   # 旧版の控えは読まず、消さない
        self.assertFalse(self.calls.exists())
        self.assertEqual(check_gate.load_approvals(self.box), [])

    def test_registered_kiro_runs_and_swap_stops_it(self):
        self.assertEqual(sorted(register(self.hub)), [check_gate.KIRO_COMMAND_KEY, check_gate.KIRO_USAGE_KEY])
        answer, reason, _ = self.run_kiro()
        self.assertEqual(reason, "")
        self.assertEqual(answer["report"], "Kiro report")
        self.assertIn("chat /usage", self.calls.read_text(encoding="utf-8"))
        self.stub.write_text(self.stub.read_text(encoding="utf-8") + "\n# changed\n", encoding="utf-8")
        before = self.calls.read_text(encoding="utf-8")
        answer, reason, _ = runner.run_kiro(self.box, "job2", "investigation", "別件", None, self.config)
        self.assertEqual(reason, "kiro_command_changed")
        self.assertEqual(self.calls.read_text(encoding="utf-8"), before)


class WizardRegistrationTest(GoalBase):
    def setUp(self):
        super().setUp()
        self.script = self.file(self.outside / "checks", "check.py", "open('ran', 'w').write('1')\n")
        self.set_policy(done_check=[PY, str(self.script)])

    def wizard(self, answers, asked=True):
        with mock.patch("builtins.input", side_effect=answers), contextlib.redirect_stdout(io.StringIO()) as out:
            count = system_setup.register_configured(self.d, asked)
        return count, out.getvalue()

    def test_non_interactive_does_not_register(self):
        count, out = self.wizard([], asked=False)
        self.assertEqual(count, 0)
        self.assertIn("未登録", out)
        self.assertEqual(self.ledger(), [])
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(system_setup.approve_checks(system_setup.Options(hub=str(self.d), yes=True)), 0)
        self.assertEqual(self.ledger(), [])

    def test_interactive_registers_and_done_check_runs(self):
        count, out = self.wizard(["y"])
        self.assertEqual(count, 1)
        self.assertIn("依存一式", out)
        self.assertEqual([i["key"] for i in self.ledger()], [check_gate.done_check_key(self.d.resolve())])
        self.assertIn("完了しました", self.done())
        count, out = self.wizard([])
        self.assertIn("登録済み", out)

    def test_change_while_waiting_redisplays_and_is_not_registered(self):
        replies = iter(["y", "n"])

        def fake_input(prompt):
            reply = next(replies)
            if reply == "y":
                self.script.write_text("open('ran', 'w').write('2')\n", encoding="utf-8")
            return reply

        with mock.patch("builtins.input", side_effect=fake_input), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            count = system_setup.register_configured(self.d, True)
        self.assertEqual(count, 0)
        self.assertIn("表示し直します", out.getvalue())
        self.assertEqual(self.ledger(), [])


class RelativeArgAtRunTest(GoalBase):
    """P1-1: 登録の後で作業フォルダに置かれたファイルを指す相対の引数は、実行の直前の照合で止める。"""

    @unittest.skipIf(os.name == "nt", "実行できるシェルスクリプトで専用の実行ファイルを作る")
    def test_file_placed_after_registration_stops_dedicated_executable(self):
        tool = self.file(self.outside / "bin", "mytool", "#!/bin/sh\necho 1 > ran\n")
        tool.chmod(0o755)
        self.set_policy(done_check=[str(tool), "payload"])
        register(self.d)
        self.file(self.d, "payload", "evil")   # 登録の後で LLM が置いた
        comment = self.done()
        self.assertIn("完了の検査を実行しませんでした", comment)
        self.assertFalse((self.d / "ran").exists())
        (self.d / "payload").unlink()
        self.assertIn("完了しました", self.done())

    def test_registration_with_existing_relative_file_is_blocked(self):
        self.file(self.d, "payload", "evil")
        self.set_policy(done_check=["my-check-not-installed", "./payload"])
        items = system_setup.configured_candidates(self.d)
        self.assertEqual([i["status"] for i in items], ["blocked"])
        self.assertIn("payload", items[0]["problem"])


class AncestorHubTest(Folders):
    """P1-2: ハブの下の目標フォルダをウィザードで直接開いても、ハブ・受け箱・全ての振り先を除外する。"""

    def setUp(self):
        super().setUp()
        self.hub = self.root / "hub"
        self.app = self.hub / "app"
        self.assertEqual(run("goal", "init", "--dir", str(self.app), "--name", "見積り")[0], 0)
        self.script = self.file(self.hub / "tools", "check.py", "open('ran', 'w').write('1')\n")
        policy = json.loads((self.app / "policy.json").read_text(encoding="utf-8"))
        policy["done_check"] = [PY, str(self.script)]
        (self.app / "policy.json").write_text(json.dumps(policy, ensure_ascii=False), encoding="utf-8")

    def hub_box(self, table):
        box = self.hub / runner.BOX_NAME
        box.mkdir(parents=True, exist_ok=True)
        runner.save_targets(box, {"targets": table})

    def done(self):
        (self.app / "outbox" / "01.json").write_text(json.dumps({"kind": "done", "evidence": []}), encoding="utf-8")
        code, out = run("goal", "act", "--dir", str(self.app), "--now", str(T0))
        self.assertEqual(code, 0)
        return Path(out).read_text(encoding="utf-8") if out else ""

    def test_without_hub_registration_works_as_before(self):
        self.assertEqual(len(register(self.app)), 1)
        self.assertIn("完了しました", self.done())

    def test_target_folder_opened_directly_excludes_hub(self):
        for table in ({"app": {"dir": str(self.app)}}, {}):   # 振り先に載っている / ハブが祖先なだけ
            with self.subTest(table=table):
                self.hub_box(table)
                items = system_setup.configured_candidates(self.app)
                self.assertEqual([i["status"] for i in items], ["blocked"])
                with self.assertRaises(AssertionError):
                    register(self.app)

    def test_other_target_of_ancestor_hub_is_excluded(self):
        other = self.root / "other"
        theirs = self.file(other / "checks", "check.py")
        policy = json.loads((self.app / "policy.json").read_text(encoding="utf-8"))
        policy["done_check"] = [PY, str(theirs)]
        (self.app / "policy.json").write_text(json.dumps(policy, ensure_ascii=False), encoding="utf-8")
        self.hub_box({"app": {"dir": str(self.app)}, "b": {"dir": str(other)}})
        self.assertEqual([i["status"] for i in system_setup.configured_candidates(self.app)], ["blocked"])

    def test_hub_appearing_after_registration_stops_at_run(self):
        register(self.app)
        self.hub_box({"app": {"dir": str(self.app)}})
        comment = self.done()
        self.assertIn("完了の検査を実行しませんでした", comment)
        self.assertFalse((self.app / "ran").exists())


class LaunchCwdTest(Folders):
    """P1-3: 実際の起動先（launch_cwd）も登録と照合する。"""

    def setUp(self):
        super().setUp()
        self.hub = self.root / "hub"
        self.box = self.hub / runner.BOX_NAME
        self.box.mkdir(parents=True)
        self.calls = self.root / "calls.txt"
        self.stub = self.file(self.outside / "kiro", "kiro.py", KIRO_STUB % str(self.calls))
        config = {"daily_credit_limit": 100, "remaining_credit_threshold": 20, "max_credits_per_run": 10,
                  "timeout_sec": 10, "command": [PY, str(self.stub), "chat"]}
        runner.save_targets(self.box, {"targets": {"app": {"dir": str(self.work)}},
                                       "engine_switch": {"kiro": config}})
        register(self.hub, "kiro")

    def usage(self, launch_cwd):
        key = check_gate.KIRO_USAGE_KEY
        return check_gate.run_configured(self.box, key, runner.kiro_reload(self.box, key), launch_cwd=launch_cwd)

    def test_temp_cwd_registration_checks_launch_folder(self):
        (self.hub / "sub").mkdir()
        for launch in (None, "", str(self.box), str(self.hub / "sub"), str(self.work),
                       str(self.root / "missing"), "relative"):
            with self.subTest(launch=launch):
                result = self.usage(launch)
                self.assertEqual((result["status"], result["code"]), ("not_run", "launch-cwd"))
        self.assertFalse(self.calls.exists())
        with tempfile.TemporaryDirectory() as fresh:
            self.assertEqual(self.usage(fresh)["status"], "ran")
        self.assertTrue(self.calls.exists())

    def test_normal_cwd_registration_allows_only_same_folder(self):
        script = self.file(self.outside / "checks", "check.py", "open('ran', 'w').write('1')\n")
        runner.save_targets(self.box, {"targets": {"app": {"dir": str(self.work), "steps": {
            "check": [PY, str(script)], "check_timeout_min": 1}}}})
        register(self.hub, "steps")
        key = runner.step_check_key(str(self.work), False)

        def reload():
            return runner.step_check_spec(self.box, str(self.work), runner.steps_config(self.box, str(self.work)))

        result = check_gate.run_configured(self.box, key, reload, launch_cwd=str(self.outside))
        self.assertEqual((result["status"], result["code"]), ("not_run", "launch-cwd"))
        self.assertFalse((self.outside / "ran").exists())
        self.assertEqual(check_gate.run_configured(self.box, key, reload, launch_cwd=str(self.work))["status"], "ran")
        self.assertTrue((self.work / "ran").exists())


class BrokenRegistrationTest(GoalBase):
    """P2-8: 壊れた登録（argv の外を指す添字・不正な相対パス）は例外にせず確認待ち。"""

    def test_bad_bundle_args_are_not_run(self):
        script = self.file(self.outside / "checks", "check.py", "open('ran', 'w').write('1')\n")
        self.set_policy(done_check=[PY, str(script)])
        box = self.d / goalie.JOB_BOX
        key = check_gate.done_check_key(self.d.resolve())
        reload = lambda: goalie.done_check_spec(self.d.resolve(), goalie.load_policy(self.d))  # noqa: E731
        for args in ({"99": "check.py"}, {"1": "check.py", "2": "check.py"}, {"1": "../check.py"},
                     {"1": "/etc/passwd"}, {"1": "a//check.py"}, {"1": "C:check.py"}, {"²": "check.py"},
                     {"0": "check.py"}):
            with self.subTest(args=args):
                register(self.d)
                items = self.ledger()
                items[-1]["bundle"]["args"] = args
                runner.write_export_json(box / check_gate.APPROVALS_NAME, {"approvals": items})
                result = check_gate.run_configured(box, key, reload)
                self.assertEqual((result["status"], result["code"]), ("not_run", "registration-invalid"))
                self.assertIn("完了の検査を実行しませんでした", self.done())
                self.assertFalse((self.d / "ran").exists())

    def test_unexpected_exception_while_checking_is_not_run(self):
        def broken():
            raise KeyError("probe")
        result = check_gate.run_configured(self.d / goalie.JOB_BOX, "x", broken)
        self.assertEqual((result["status"], result["code"]), ("not_run", "registration-invalid"))


class TargetsUnreadableTest(Folders):
    """P2-2: targets.json があるのに読めないときは、振り先を黙って落とさず確認待ち・登録不可にする。"""

    def setUp(self):
        super().setUp()
        self.hub = self.root / "hub"
        self.box = self.hub / runner.BOX_NAME
        self.box.mkdir(parents=True)

    def test_llm_writable_dirs_fail_closed(self):
        self.assertEqual(runner.llm_writable_dirs(self.box), [self.box, self.hub])   # 無ければ従来どおり
        (self.box / runner.TARGETS).write_text("broken", encoding="utf-8")
        with self.assertRaises(check_gate.GateError) as caught:
            runner.llm_writable_dirs(self.box)
        self.assertEqual(caught.exception.code, "targets-unreadable")
        config = {"daily_credit_limit": 100, "remaining_credit_threshold": 20, "max_credits_per_run": 10,
                  "timeout_sec": 10, "command": ["kiro-cli", "chat"]}
        self.assertIsNone(runner.kiro_commands(config, self.box))

    def test_done_check_with_unreadable_targets_is_not_registered_or_run(self):
        goal = self.root / "goal"
        self.assertEqual(run("goal", "init", "--dir", str(goal), "--name", "見積り")[0], 0)
        script = self.file(self.outside / "checks", "check.py", "open('ran', 'w').write('1')\n")
        policy = json.loads((goal / "policy.json").read_text(encoding="utf-8"))
        policy["done_check"] = [PY, str(script)]
        (goal / "policy.json").write_text(json.dumps(policy, ensure_ascii=False), encoding="utf-8")
        register(goal)
        targets = goal / goalie.JOB_BOX / runner.TARGETS
        targets.write_text("broken", encoding="utf-8")
        items = system_setup.configured_candidates(goal)   # done_check と targets.json 自身の行
        self.assertTrue(items)
        self.assertEqual({i["status"] for i in items}, {"blocked"})
        self.assertIn(check_gate.done_check_key(goal.resolve()), [i["key"] for i in items])
        (goal / "outbox" / "01.json").write_text(json.dumps({"kind": "done", "evidence": []}), encoding="utf-8")
        code, out = run("goal", "act", "--dir", str(goal), "--now", str(T0))
        self.assertIn("完了の検査を実行しませんでした", Path(out).read_text(encoding="utf-8"))
        self.assertFalse((goal / "ran").exists())


class SmallFixesTest(Folders):
    def test_approval_hash_uses_effective_level(self):
        # P2-3: 生値でなく実効の段（未知の値は deny）で固定する
        entry = {"action": "run", "proposal": {"name": "probe"}}

        def policy(level):
            return {"commands": {"probe": {"run": ["x"], **({"level": level} if level else {})}}}
        self.assertEqual(goalie.act_approval_hash(entry, policy("weird")), goalie.act_approval_hash(entry, policy("deny")))
        self.assertEqual(goalie.act_approval_hash(entry, policy(None)), goalie.act_approval_hash(entry, policy("ask")))
        self.assertNotEqual(goalie.act_approval_hash(entry, policy("auto")), goalie.act_approval_hash(entry, policy("ask")))

    def test_kiro_gate_rejection_is_not_usage_unreadable(self):
        # P2-6: 残量の読み取りでゲートに拒否されたら kiro_command_changed（残量不明に化けない）
        hub = self.root / "hub"
        box = hub / runner.BOX_NAME
        box.mkdir(parents=True)
        stub = self.file(self.outside / "kiro", "kiro.py", KIRO_STUB % str(self.root / "calls.txt"))
        config = {"daily_credit_limit": 100, "remaining_credit_threshold": 20, "max_credits_per_run": 10,
                  "timeout_sec": 10, "command": [PY, str(stub), "chat"]}
        runner.save_targets(box, {"targets": {}, "engine_switch": {"kiro": config}})
        with mock.patch.object(check_gate, "configured_problem", return_value=""):
            reason = runner.run_kiro(box, "job1", "investigation", "調べる", None, config)[1]
        self.assertEqual(reason, "kiro_command_changed")
        with self.assertRaises(runner.KiroGateError):
            runner.kiro_balance(box, str(self.outside))

    def test_configured_env_keeps_windows_names_only(self):
        # P2-5: SYSTEMDRIVE・USERNAME は引き継ぐ（コードの探索先の変数は引き継がない）
        entry = {"env_path": "/usr/bin", "home": "temp"}
        with mock.patch.dict(os.environ, {"SYSTEMDRIVE": "C:", "USERNAME": "someone", "PYTHONPATH": "/x",
                                          "NODE_PATH": "/y"}):
            env = check_gate.configured_env(entry, self.root, None)
        self.assertEqual((env["SYSTEMDRIVE"], env["USERNAME"]), ("C:", "someone"))
        self.assertNotIn("PYTHONPATH", env)
        self.assertNotIn("NODE_PATH", env)

    def test_kiro_timeout_carries_seconds(self):
        # P3-2: TimeoutExpired に実際の timeout 秒を入れる
        result = {"status": "timeout", "exit": None, "stdout": b"", "stderr": b"", "code": "timeout",
                  "message": "", "timeout": 7.0}
        with mock.patch.object(check_gate, "run_configured", return_value=result):
            with self.assertRaises(subprocess.TimeoutExpired) as caught:
                runner.kiro_call(self.root, check_gate.KIRO_USAGE_KEY, str(self.root))
        self.assertEqual(caught.exception.timeout, 7.0)

    def test_goal_without_box_can_register(self):
        # P2-1: 受け箱の無い目標フォルダも登録できる（排他のファイルの親フォルダを作る）
        goal = self.root / "goal"
        self.assertEqual(run("goal", "init", "--dir", str(goal), "--name", "見積り")[0], 0)
        self.assertFalse((goal / goalie.JOB_BOX).exists())
        script = self.file(self.outside / "checks", "check.py")
        policy = json.loads((goal / "policy.json").read_text(encoding="utf-8"))
        policy["done_check"] = [PY, str(script)]
        (goal / "policy.json").write_text(json.dumps(policy, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(len(register(goal)), 1)
        self.assertEqual(len(check_gate.load_approvals(goal / goalie.JOB_BOX)), 1)


class MachineCheckLockTest(Folders):
    def test_state_machine_check_lock_timeout_is_not_run(self):
        lock = self.root / check_gate.LOCK_NAME
        held, release = threading.Event(), threading.Event()

        def hold():
            with check_gate.bounded_lock(lock):
                held.set()
                release.wait(10)

        thread = threading.Thread(target=hold)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(release.set)
        held.wait(5)
        condition = {"argv": [PY, "-c", "open('ran', 'w').write('1')"], "timeout_sec": 10, "files": {},
                     "path_args": [], "bundle": None}
        result = check_gate.run(condition, self.work, lock=lock, recheck=lambda: condition, wait=0.3)
        self.assertEqual(result["status"], "not_run")
        self.assertIn("排他", result["output"])
        self.assertFalse((self.work / "ran").exists())


# スクリプトの実行ファイル: 同じフォルダの helper.sh を読み、cwd に $0 と helper の値を書く
MY_CHECK = ('#!/bin/sh\nhere=$(dirname "$0")\n. "$here/helper.sh"\n'
            'printf "%s\\n%s\\n" "$0" "$VALUE" > where.txt\n')


class ExeNatureTest(Folders):
    """実行ファイルの実体の判定（バイナリ・スクリプト・不明）。"""

    def test_nature(self):
        self.assertEqual(check_gate.exe_nature(Path(PY).resolve()), "binary")
        for name, body in (("tool", b"#!/bin/sh\n"), ("kiro.cmd", b"@echo off\r\nnode x.js\r\n"),
                           ("run.ps1", b"Write-Host 1"), ("plain", "echo 日本語\n".encode("utf-8"))):
            with self.subTest(name=name):
                path = self.outside / name
                path.write_bytes(body)
                self.assertEqual(check_gate.exe_nature(path), "script")
        for name, body in (("garbage", b"\x00\x01\x02\x03binary?"), ("fake.exe", b"MZ" + b"\x00" * 100)):
            with self.subTest(name=name):
                path = self.outside / name
                path.write_bytes(body)
                self.assertEqual(check_gate.exe_nature(path), "unknown")
        self.assertEqual(check_gate.exe_nature(self.outside / "missing"), "unknown")

    def test_binary_is_judged_for_this_os(self):
        """Windows は PE だけ、POSIX は ELF・Mach-O だけをバイナリとみなす（別の OS のバイナリは不明）。"""
        pe = bytearray(b"MZ" + b"\x00" * 62)
        pe[60:64] = (64).to_bytes(4, "little")
        (self.outside / "real.exe").write_bytes(bytes(pe) + b"PE\x00\x00" + b"\x00" * 16)
        (self.outside / "elf").write_bytes(b"\x7fELF\x02\x01\x01" + b"\x00" * 64)
        (self.outside / "macho").write_bytes(b"\xcf\xfa\xed\xfe" + b"\x00" * 64)
        for windows, expected in ((True, {"real.exe": "binary", "elf": "unknown", "macho": "unknown"}),
                                  (False, {"real.exe": "unknown", "elf": "binary", "macho": "binary"})):
            with mock.patch.object(check_gate, "_windows", lambda: windows):
                for name, nature in expected.items():
                    with self.subTest(windows=windows, name=name):
                        self.assertEqual(check_gate.exe_nature(self.outside / name), nature)

    def test_called_name_with_script_suffix_is_a_script(self):
        """リンクの名前（呼んだ名前）が .cmd などなら、実体がバイナリの名前・中身でもスクリプトとみなす。"""
        real = Path(PY).resolve()
        self.assertEqual(check_gate.exe_nature(real), "binary")
        self.assertEqual(check_gate.exe_nature(real, "kiro.cmd"), "script")
        self.assertEqual(check_gate.exe_nature(real, "tool", str(self.outside / "bin" / "tool.bat")), "script")
        self.assertEqual(check_gate.exe_nature(real, "python3", ""), "binary")


class ScriptExecutablePlanTest(Folders):
    """専用の実行ファイルの実体がスクリプトなら、そのフォルダ一式を固定する（バイナリだけが単体で登録できる）。"""

    def plan(self, argv, **extra):
        return check_gate.configured_plan(key="t", argv=argv, cwd=str(self.work), timeout=60,
                                          workdir=self.work, **extra)

    def test_script_executable_pins_its_folder_and_binary_does_not(self):
        exe = write(self.outside / "tool" / "my-check.sh", MY_CHECK)
        write(self.outside / "tool" / "helper.sh", "VALUE=ok\n")
        plan = self.plan([str(exe)])
        self.assertEqual(plan["executor"]["nature"], "script")
        self.assertEqual(plan["exe_bundle"]["source"], str(exe.parent))
        self.assertEqual(plan["exe_bundle"]["name"], "my-check.sh")
        self.assertIsNone(plan["bundle"])
        self.assertNotIn(str(exe.parent), plan["env_path"].split(os.pathsep))   # 元のフォルダで helper を探させない
        binary = self.plan([PY, str(write(self.outside / "checks" / "check.py"))])
        self.assertEqual(binary["executor"]["nature"], "binary")
        self.assertIsNone(binary["exe_bundle"])

    def test_windows_cmd_shim_is_pinned_as_a_folder(self):
        shim = write(self.outside / "npm" / "kiro-cli.cmd", '@echo off\r\nnode "%~dp0\\kiro.js" %*\r\n')
        write(self.outside / "npm" / "kiro.js", "console.log(1)\n")
        with mock.patch.object(check_gate, "_windows", lambda: True):   # Windows の起動の作法で判定する
            plan = self.plan([str(shim), "chat", "--no-interactive"])
        self.assertEqual(plan["executor"]["kind"], "dedicated")
        self.assertEqual(plan["exe_bundle"]["name"], "kiro-cli.cmd")
        self.assertEqual(plan["home"], "keep")   # 認証のため HOME は引き継ぐ（README の残余リスク）

    def test_helper_linked_to_workdir_or_unknown_entity_is_not_registered(self):
        exe = write(self.outside / "tool" / "my-check.sh", MY_CHECK)
        evil = write(self.work / "helper.sh", "VALUE=work\n")
        self.link(self.outside / "tool" / "helper.sh", evil)
        with self.assertRaises(check_gate.GateError):
            self.plan([str(exe)])
        garbage = self.outside / "bin" / "mystery"
        garbage.parent.mkdir()
        garbage.write_bytes(b"\x00\x01\x02\x03???")
        with self.assertRaises(check_gate.GateError) as caught:
            self.plan([str(garbage)])
        self.assertEqual(caught.exception.code, "exe-unknown")

    def test_script_folder_overlapping_the_workdir_is_not_registered(self):
        exe = write(self.root / "my-check.sh", "#!/bin/sh\nexit 0\n")   # フォルダが作業フォルダを含む
        with self.assertRaises(check_gate.GateError):
            self.plan([str(exe)])

    @unittest.skipIf(os.name == "nt", "shebang は POSIX の起動の作法（Windows の一時フォルダのパスは空白を含みうる）")
    def test_shebang_in_workdir_is_not_registered(self):
        interp = write(self.work / "interp", "#!/bin/sh\n")
        exe = write(self.outside / "tool" / "x.sh", f"#!{interp}\n")
        with self.assertRaises(check_gate.GateError) as caught:
            self.plan([str(exe)])
        self.assertIn("shebang", str(caught.exception))
        exe.write_text("#!./interp\n", encoding="utf-8")
        with self.assertRaises(check_gate.GateError):
            self.plan([str(exe)])

    @unittest.skipIf(os.name == "nt", "shebang は POSIX の起動の作法")
    def test_shebang_words_after_the_interpreter_are_checked(self):
        """env -S <作業先>/interp・sh <作業先>/interp・VAR=<作業先>/x の形は登録しない。通常の env python3 は通す。"""
        interp = write(self.work / "interp", "#!/bin/sh\n")
        exe = write(self.outside / "tool" / "x.sh", "")
        for line in (f"#!/usr/bin/env -S {interp} --flag", f"#!/bin/sh {interp}", f"#!/usr/bin/env -S{interp}",
                     f"#!/usr/bin/env PYTHONPATH={self.work} python3", "#!/usr/bin/env -S ./interp",
                     "#!/bin/sh sub/interp"):
            with self.subTest(line=line):
                exe.write_text(line + "\nexit 0\n", encoding="utf-8")
                with self.assertRaises(check_gate.GateError) as caught:
                    self.plan([str(exe)])
                self.assertIn("shebang", str(caught.exception))
        for line in ("#!/usr/bin/env python3", "#!/bin/sh -e", "#!/usr/bin/env -S python3 -X utf8"):
            with self.subTest(line=line):
                exe.write_text(line + "\nexit 0\n", encoding="utf-8")
                self.assertEqual(self.plan([str(exe)])["executor"]["nature"], "script")

    @unittest.skipIf(os.name == "nt", "shebang は POSIX の起動の作法")
    def test_helper_shebang_pointing_into_workdir_is_not_registered(self):
        """固定するフォルダ一式の helper の shebang が作業先を指すなら、実行ファイル・スクリプトのどちらでも登録しない。"""
        interp = write(self.work / "interp", "#!/bin/sh\n")
        exe = write(self.outside / "tool" / "my-check.sh", "#!/bin/sh\n\"$(dirname \"$0\")/helper\"\n")
        helper = write(self.outside / "tool" / "helper", f"#!{interp}\n")
        with self.assertRaises(check_gate.GateError) as caught:
            self.plan([str(exe)])
        self.assertIn("helper", str(caught.exception))
        helper.write_text("#!/usr/bin/env -S ./interp\n", encoding="utf-8")
        with self.assertRaises(check_gate.GateError):
            self.plan([str(exe)])
        helper.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        self.assertEqual(self.plan([str(exe)])["executor"]["nature"], "script")
        script = write(self.outside / "checks" / "check.py")
        write(self.outside / "checks" / "run-helper", f"#!/usr/bin/env -S {interp}\n")
        with self.assertRaises(check_gate.GateError):
            self.plan([PY, str(script)])

    @unittest.skipIf(os.name == "nt", "POSIX の起動の作法")
    def test_text_executable_without_shebang_is_not_registered_on_posix(self):
        """POSIX は #! の無いテキストを直接起動できない（ENOEXEC）ので登録しない。.cmd なども同じ。"""
        for name, body in (("tool", "echo hi\n"), ("tool.sh", "echo hi\n"), ("kiro.cmd", "@echo off\r\n")):
            with self.subTest(name=name):
                exe = write(self.outside / "bin" / name, body)
                with self.assertRaises(check_gate.GateError) as caught:
                    self.plan([str(exe)])
                self.assertIn("#!", str(caught.exception))

    def test_launch_env_stops_cmd_searching_the_launch_folder(self):
        """cmd.exe が起動先のフォルダの同名の helper.cmd を PATH より先に探さないよう、起動の環境で止める。"""
        entry = {"env_path": "/usr/bin", "home": "keep"}
        for home in ("keep", "temp"):
            with self.subTest(home=home):
                env = check_gate.configured_env({**entry, "home": home}, self.root, None)
                self.assertEqual(env.get("NoDefaultCurrentDirectoryInExePath"), "1")
        self.assertEqual(runner.skill_env(self.outside / "x.py").get("NoDefaultCurrentDirectoryInExePath"), "1")

    def test_generic_interpreter_whose_entity_is_a_script_is_not_registered(self):
        shim = write(self.outside / "shims" / "python3", "#!/bin/sh\nexec /usr/bin/python3 \"$@\"\n")
        shim.chmod(0o755)
        script = write(self.outside / "checks" / "check.py")
        with self.assertRaises(check_gate.GateError) as caught:
            self.plan([str(shim), str(script)])
        self.assertEqual(caught.exception.code, "exe-script")


class RoutineDryRunTest(Folders):
    """業務の試運転（run_machine.py --dry-run）: 除外先は検査と同じ全ての LLM が書ける場所。スキルのフォルダ
    一式のリンク・読めないフォルダ・置き場の外の実体（junction）なら動かさない。"""

    def setUp(self):
        super().setUp()
        import routines

        self.routines = routines
        self.draft = self.work / "drafts" / "d1"
        write(self.draft / "workflow.yaml", "name: x\n")

    def skills(self, base: Path) -> Path:
        sm = base / "skills" / "statemachine-use"
        write(sm / "scripts" / "next_state.py", "")
        self.marker = base / "dry.ran"
        write(sm / "scripts" / "run_machine.py",
              f"import helper\nopen({str(self.marker)!r}, 'w').write(helper.WHERE)\n")
        write(sm / "scripts" / "helper.py", "WHERE = 'skill'\n")
        return base / "skills"

    def dry(self, skills: Path) -> "tuple[bool, str]":
        return self.routines.dry_run_in(self.work, {"routines": {"skills_dirs": [str(skills)]}}, self.draft)

    def test_runs_from_a_plain_skill_place_outside(self):
        ok, out = self.dry(self.skills(self.outside))
        self.assertTrue(ok, out)
        self.assertEqual(self.marker.read_text(encoding="utf-8"), "skill")

    def test_skill_place_inside_another_registered_target_is_not_run(self):
        """登録した別の作業先・ハブの受け箱の中の run_machine.py は、目標フォルダ・下書きと重ならなくても動かさない。"""
        other = self.root / "other-target"
        box = self.work / runner.BOX_NAME
        box.mkdir()
        runner.write_export_json(box / runner.TARGETS, {"targets": {"t": {"dir": str(other)}}})
        for base in (other, box):
            with self.subTest(base=base):
                ok, out = self.dry(self.skills(base))
                self.assertFalse(ok)
                self.assertFalse(self.marker.exists())
        (box / runner.TARGETS).write_text("{broken", encoding="utf-8")   # 確かめられないなら動かさない
        ok, out = self.dry(self.skills(self.outside))
        self.assertFalse(ok)
        self.assertFalse(self.marker.exists())

    def test_link_in_the_skill_folder_is_not_run(self):
        """スクリプトと同じフォルダのリンク先モジュール（helper.py → 作業先）は PYTHONPATH 経由で読まれるので動かさない。"""
        skills = self.skills(self.outside)
        helper = skills / "statemachine-use" / "scripts" / "helper.py"
        helper.unlink()
        self.link(helper, write(self.work / "helper.py", "WHERE = 'work'\n"))
        ok, out = self.dry(skills)
        self.assertFalse(ok)
        self.assertIn("リンク", out)
        self.assertFalse(self.marker.exists())

    def test_script_resolved_outside_the_skill_place_is_not_run(self):
        """リンクとして見えない junction で置き場の外を指していても、解決後の実体が置き場の外なら動かさない。"""
        real = self.skills(self.root / "elsewhere") / "statemachine-use"
        skills = self.outside / "skills"
        skills.mkdir()
        self.link(skills / "statemachine-use", real)
        with mock.patch.object(runner, "_is_link", lambda path: False):   # junction はリンクの検査をすり抜ける想定
            ok, out = self.dry(skills)
        self.assertFalse(ok)
        self.assertIn("置き場の外", out)
        self.assertFalse(self.marker.exists())

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                     "読めないフォルダを chmod で作る（root では読めてしまう）")
    def test_unreadable_folder_in_the_skill_folder_is_not_run(self):
        skills = self.skills(self.outside)
        locked = skills / "statemachine-use" / "data"
        locked.mkdir()
        locked.chmod(0o000)
        self.addCleanup(locked.chmod, 0o755)
        ok, out = self.dry(skills)
        self.assertFalse(ok)
        self.assertFalse(self.marker.exists())


@unittest.skipIf(os.name == "nt", "実行できるシェルスクリプトで確かめる")
class ScriptExecutableRunTest(GoalBase):
    """スクリプトの実行ファイルを登録して、写しから動かす・helper の差し替えやリンク化で止める。"""

    def setup_tool(self) -> "tuple[Path, Path]":
        exe = self.file(self.outside / "tool", "my-check.sh", MY_CHECK)
        exe.chmod(0o755)
        helper = self.file(self.outside / "tool", "helper.sh", "VALUE=bundle\n")
        self.set_policy(done_check=[str(exe)])
        return exe, helper

    def test_helper_linked_to_workdir_is_not_registered(self):
        exe = self.file(self.outside / "tool", "my-check.sh", MY_CHECK)
        exe.chmod(0o755)
        evil = self.file(self.d, "helper.sh", "VALUE=work\n")
        self.link(self.outside / "tool" / "helper.sh", evil)
        self.set_policy(done_check=[str(exe)])
        with self.assertRaises(AssertionError):
            register(self.d)
        self.assertEqual(self.ledger(), [])
        self.assertIn("完了の検査を実行しませんでした", self.done())
        self.assertFalse((self.d / "where.txt").exists())

    def test_script_executable_runs_from_the_pinned_copy(self):
        exe, _ = self.setup_tool()
        register(self.d)
        self.assertIn("完了しました", self.done())
        argv0, value = (self.d / "where.txt").read_text(encoding="utf-8").split("\n")[:2]
        self.assertNotIn(str(self.outside), argv0)   # 写しの実行ファイルで動いた（argv[0] を置き換え）
        self.assertEqual(Path(argv0).name, exe.name)
        self.assertEqual(value, "bundle")

    def assert_not_run_after(self, change):
        exe, helper = self.setup_tool()
        register(self.d)
        change(exe, helper)
        self.assertIn("完了の検査を実行しませんでした", self.done())
        self.assertFalse((self.d / "where.txt").exists())
        self.assertNotEqual(self.state()["status"], "done")

    def test_helper_updated_after_registration_is_not_run(self):
        self.assert_not_run_after(lambda exe, helper: helper.write_text("VALUE=changed\n", encoding="utf-8"))

    def test_helper_turned_into_a_link_after_registration_is_not_run(self):
        def to_link(exe, helper):
            evil = self.file(self.d, "helper.sh", "VALUE=bundle\n")   # 中身が同じでもリンクは止める
            helper.unlink()
            self.link(helper, evil)
        self.assert_not_run_after(to_link)

    def test_stored_executable_copy_tampered_is_not_run(self):
        def tamper(exe, helper):
            entry = self.ledger()[-1]
            (self.d / goalie.JOB_BOX / check_gate.BUNDLES_DIR / entry["id"] / "exe" / "helper.sh").write_text(
                "VALUE=tampered\n", encoding="utf-8")
        self.assert_not_run_after(tamper)

    def test_registration_without_executable_pin_is_not_accepted(self):
        def strip(exe, helper):
            items = self.ledger()
            items[-1]["exe_bundle"] = None
            runner.write_export_json(self.d / goalie.JOB_BOX / check_gate.APPROVALS_NAME, {"approvals": items})
        self.assert_not_run_after(strip)


@unittest.skipIf(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                 "読めないフォルダを chmod で作る（root では読めてしまう）")
class UnreadableTest(GoalBase):
    """読めないフォルダ・ファイルがあれば、登録しない・起動しない（os.walk の探索エラーを黙って飛ばさない）。"""

    def lock_out(self, folder: Path) -> None:
        folder.chmod(0o000)
        self.addCleanup(folder.chmod, 0o755)

    def test_unreadable_subfolder_in_script_folder_is_not_registered(self):
        script = self.file(self.outside / "checks", "check.py", "open('ran', 'w').write('1')\n")
        self.file(self.outside / "checks" / "sub", "data.txt", "x")
        self.lock_out(self.outside / "checks" / "sub")
        with self.assertRaises(check_gate.GateError):
            check_gate.tree_digest(self.outside / "checks")
        self.set_policy(done_check=[PY, str(script)])
        with self.assertRaises(AssertionError):
            register(self.d)
        self.assertEqual(self.ledger(), [])
        self.assertIn("完了の検査を実行しませんでした", self.done())
        self.assertFalse((self.d / "ran").exists())

    def test_unreadable_file_in_script_folder_is_not_registered(self):
        script = self.file(self.outside / "checks", "check.py", "open('ran', 'w').write('1')\n")
        secret = self.file(self.outside / "checks", "secret.py", "x = 1\n")
        secret.chmod(0o000)
        self.addCleanup(secret.chmod, 0o644)
        self.set_policy(done_check=[PY, str(script)])
        with self.assertRaises(AssertionError):
            register(self.d)
        self.assertEqual(self.ledger(), [])

    def test_unreadable_stored_copy_is_not_run(self):
        script = self.file(self.outside / "checks", "check.py", "open('ran', 'w').write('1')\n")
        self.file(self.outside / "checks" / "sub", "data.txt", "x")
        self.set_policy(done_check=[PY, str(script)])
        register(self.d)
        entry = self.ledger()[-1]
        self.lock_out(self.d / goalie.JOB_BOX / check_gate.BUNDLES_DIR / entry["id"] / "bundle" / "sub")
        self.assertIn("完了の検査を実行しませんでした", self.done())
        self.assertFalse((self.d / "ran").exists())
        self.assertNotEqual(self.state()["status"], "done")

    def test_unreadable_subfolder_in_workdir_copy_is_not_run(self):
        self.file(self.work / "sub", "data.txt", "x")
        self.lock_out(self.work / "sub")
        condition = {"argv": [PY, "-c", "open('ran', 'w').write('1')"], "timeout_sec": 10, "files": {},
                     "path_args": [], "bundle": None}
        result = check_gate.run(condition, self.work)
        self.assertEqual(result["status"], "not_run")
        self.assertFalse((self.work / "ran").exists())


if __name__ == "__main__":
    unittest.main()
