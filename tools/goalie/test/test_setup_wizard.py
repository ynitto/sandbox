"""初期設定ウィザードの動作を検証する。"""

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import yaml


WIZARD = Path(__file__).resolve().parents[1] / "setup_wizard.py"
sys.path.insert(0, str(WIZARD.parent))

import setup_wizard  # noqa: E402
import runner  # noqa: E402


class SetupWizardTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / "agent home"
        environment = patch.dict(os.environ, {
            "GOALIE_SETUP_HOME": str(self.home), "APPDATA": str(self.home / "AppData/Roaming"),
        })
        environment.start()
        self.addCleanup(environment.stop)
        self.hub = self.root / "ハブ with space"
        self.box = self.hub / ".copilot-jobs"
        self.targets = self.box / "targets.json"
        self.sync = self.root / "同期"
        self.dag = self.root / "dagu/agent-cycle.yaml"
        self.harvest = self.dag.with_name("goalie-harvest.yaml")
        self.prompt = self.hub / "copilot-automation-prompt.txt"
        self.report = self.hub / "setup-report.md"
        self.state = self.box / "setup-state.json"

    def invoke(self, *options, answers=""):
        return self.run_wizard(*options, answers=answers).stdout

    def run_wizard(self, *options, answers=""):
        return subprocess.run(
            [sys.executable, "-B", str(WIZARD), "--root-dir", str(self.root), "--hub", str(self.hub), *options],
            input=answers, capture_output=True, encoding="utf-8", check=True,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )

    def snapshot(self):
        return {
            path.relative_to(self.root): path.read_bytes() if path.is_file() else None
            for path in self.root.rglob("*")
        }

    def test_failed_copy_can_be_retried(self):
        source = self.root / "source"
        destination = self.root / "destination"
        source.write_bytes(b"complete")

        def interrupted(original, output):
            output.write(b"partial")
            raise OSError("write failed")

        with patch.object(setup_wizard.shutil, "copyfileobj", side_effect=interrupted):
            with self.assertRaises(OSError):
                setup_wizard.copy_missing(source, destination)
        self.assertTrue(setup_wizard.copy_missing(source, destination))
        self.assertEqual(destination.read_bytes(), b"complete")

    def test_failed_dag_write_can_be_retried_at_the_same_path(self):
        destination = self.root / "agent-cycle.yaml"
        content = "description: complete\nsteps: []\n"
        real_open = Path.open

        def interrupted(path, mode="r", **kwargs):
            stream = real_open(path, mode, **kwargs)
            if path != destination or mode != "x":
                return stream

            class PartialOutput:
                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    stream.close()

                def write(self, text):
                    stream.write(text[:5])
                    raise OSError("write failed")

            return PartialOutput()

        with patch.object(Path, "open", interrupted):
            with self.assertRaisesRegex(OSError, "write failed"):
                setup_wizard.write_generated(destination, content)
        self.assertEqual(setup_wizard.write_generated(destination, content), destination)
        self.assertEqual(destination.read_text(encoding="utf-8"), content)
        self.assertFalse(destination.with_name(destination.name + ".new").exists())

    def test_windows_recommendation_and_pyz_dag(self):
        self.assertEqual(setup_wizard.recommended_root(True).as_posix(), "C:/work")
        self.assertEqual(setup_wizard.recommended_root(False), Path.home() / "work")
        pyz = self.root / "tools/change-watch/change-watch.pyz"
        python = self.root / "Python with space/python.exe"
        goalie = self.root / "tools/goalie/goalie.py"
        template = setup_wizard.render_dag(self.hub, self.sync, self.root, self.root, pyz, goalie, python)
        dag = yaml.safe_load(template)
        steps = {step["name"]: step["with"] for step in dag["steps"]}
        for name in ("get", "check", "submit", "record-invalid", "commit"):
            self.assertEqual(steps[name]["command"], python.as_posix())
            self.assertEqual(steps[name]["args"][0], pyz.as_posix())
        self.assertEqual(steps["route-sync"]["command"], python.as_posix())
        self.assertEqual(dag["env"][0]["TEAMS_BRIDGE_GOALIE_JOB"], goalie.as_posix())

    def test_root_defaults_install_a_working_binary_and_local_config(self):
        root = self.root / "作業 with space"
        output = subprocess.check_output(
            [sys.executable, "-B", str(WIZARD), "--root-dir", str(root), "--yes"],
            encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        self.assertIn("Windows 実機では未検証", output)
        report = (root / "hub/setup-report.md").read_text(encoding="utf-8")
        self.assertIn("推奨ルート", report)
        watch_dir = root / "change-watch"
        config = watch_dir / "change-watch.yaml"
        settings = yaml.safe_load(config.read_text(encoding="utf-8"))
        self.assertEqual(settings["state_dir"], (watch_dir / "state").as_posix())
        source = settings["sources"]["teams-requests"]
        self.assertEqual(source["schedule"], "* * * * *")
        self.assertEqual(source["folder"]["path"], (root / "sync/inbox").as_posix())
        self.assertEqual(source["folder"]["settle_sec"], 10)
        self.assertIs(source["folder"]["hash"], True)
        self.assertTrue((watch_dir / "state").is_dir())
        self.assertTrue((root / "artifacts").is_dir())
        self.assertTrue((root / "routines/.statemachine").is_dir())
        self.assertFalse((root / "routines/.goalie").exists())
        for folder in setup_wizard.SYNC_DIRS:
            self.assertTrue((root / "sync" / folder).is_dir())
            self.assertIn((root / "sync" / folder).as_posix(), report)
        box = root / "hub/.copilot-jobs"
        routing = json.loads((box / "targets.json").read_text(encoding="utf-8"))["auto_routing"]
        self.assertEqual(routing["roots"], [str(root)])
        self.assertEqual(routing["statemachines"], str(root / "routines/.statemachine"))
        for module in setup_wizard.GOALIE_MODULES:
            self.assertTrue((root / "tools/goalie" / module).is_file())
        dag = yaml.safe_load((root / "dagu/agent-cycle.yaml").read_text(encoding="utf-8"))
        steps = {step["name"]: step["with"] for step in dag["steps"]}
        get = steps["get"]
        args = get["args"]
        prefix = [get["command"]]
        if os.name == "nt":
            prefix.append(args[0])
        expected_watch = "change-watch.pyz" if os.name == "nt" else "change-watch"
        self.assertEqual(prefix[-1], (root / "tools/change-watch" / expected_watch).as_posix())
        subprocess.run([*prefix, "--config", str(config), "check"], check=True, capture_output=True)
        bridge = steps["check"]["args"]
        plugin = bridge[bridge.index("--plugin") + 1]
        self.assertEqual(plugin, (watch_dir / "teams_bridge.py").as_posix())
        subprocess.run([*prefix, "--plugin", plugin, "check-file", "--help"], check=True, capture_output=True)

    def test_replay_reuses_tools_and_keeps_config_and_report_drafts(self):
        self.invoke("--yes")
        binary = self.root / "tools/change-watch" / ("change-watch.pyz" if os.name == "nt" else "change-watch")
        binary.write_bytes(b"already installed")
        module = self.root / "tools/goalie/runner.py"
        module.write_bytes(module.read_bytes() + b"\n# local edit\n")
        original = module.read_bytes()
        config = self.root / "change-watch/change-watch.yaml"
        config.write_bytes(b"\xffcustom")
        report = self.report.read_bytes()
        self.invoke("--yes", "--sync-dir", str(self.sync))
        self.assertEqual(binary.read_bytes(), b"already installed")
        self.assertEqual(module.read_bytes(), original)
        self.assertEqual(config.read_bytes(), b"\xffcustom")
        self.assertEqual(self.report.read_bytes(), report)
        draft = config.with_name(config.name + ".new")
        self.assertIn((self.sync / "inbox").as_posix(), draft.read_text(encoding="utf-8"))
        report_draft = self.report.with_name("setup-report.md.new")
        self.assertIn(self.sync.as_posix(), report_draft.read_text(encoding="utf-8"))
        self.invoke("--yes")
        self.assertFalse(config.with_name(config.name + ".2.new").exists())

    def test_existing_tool_paths_are_used_and_resumed(self):
        root = self.root / "deployment"
        custom = self.root / "custom tools"
        custom.mkdir()
        self.hub.mkdir()
        (self.hub / "state.json").write_text("{}", encoding="utf-8")
        watch = custom / "watch.pyz"
        watch.touch()
        goalie = custom / "goalie.py"
        for name in setup_wizard.GOALIE_MODULES:
            (custom / name).write_bytes((WIZARD.parent / name).read_bytes())
        runner = custom / "runner.py"
        runner.write_bytes(runner.read_bytes() + b"""
def ensure_box(box):
    box.mkdir(parents=True, exist_ok=True)
    (box / "used-selected-runner").touch()
""")
        output = self.invoke(
            "--root-dir", str(root), "--change-watch-path", str(watch),
            "--goalie-path", str(goalie), "--yes",
        )
        self.assertIn("change-watch はルート外", output)
        self.assertIn("goalie はルート外", output)
        self.assertTrue((self.box / "used-selected-runner").is_file())
        harvest = yaml.safe_load((root / "dagu/goalie-harvest.yaml").read_text(encoding="utf-8"))
        self.assertEqual(harvest["schedule"], "0 8 * * *")
        self.assertEqual(harvest["env"], [{"GOAL": self.hub.as_posix()}])
        self.assertEqual(harvest["steps"][0]["with"], {
            "command": Path(sys.executable).absolute().as_posix(),
            "args": [goalie.as_posix(), "harvest", "--dir", "${GOAL}"],
        })
        prompt = self.prompt.read_text(encoding="utf-8").replace("\\", "/")
        self.assertIn(runner.as_posix(), prompt)
        output = self.invoke("--root-dir", str(root), "--yes")
        self.assertIn(watch.as_posix(), output)
        self.assertIn(goalie.as_posix(), output)
        self.assertFalse((root / "tools").exists())

    def test_crlf_dag_is_recognized_and_reused(self):
        self.invoke("--yes")
        crlf = self.dag.read_text(encoding="utf-8").replace("\n", "\r\n")
        self.dag.write_bytes(crlf.encode("utf-8"))
        self.assertIn("Dagu 設定（済）", self.invoke("--check"))
        self.assertEqual(setup_wizard.write_generated(self.dag, crlf), self.dag)
        self.assertIn("Dagu 設定（済）", self.invoke("--yes"))
        self.assertEqual(self.dag.read_bytes(), crlf.encode("utf-8"))
        self.assertFalse(self.dag.with_name("agent-cycle.yaml.new").exists())

    def test_dag_proposal_steps_follow_hub_type(self):
        self.hub.mkdir()
        state = self.hub / "state.json"
        workspace = self.hub / ".goalie/workspace.json"
        workspace.parent.mkdir()
        for content, is_workspace, proposals in (
            (None, False, False),
            ("broken", False, False),
            ("[]", False, False),
            ("{}", False, True),
            ("broken", True, True),
        ):
            with self.subTest(content=content, workspace=is_workspace):
                if content is not None:
                    state.write_text(content, encoding="utf-8")
                if is_workspace:
                    workspace.touch()
                dag = setup_wizard.render_dag(self.hub, self.sync, self.root, self.root, self.root)
                self.assertIn("name: export-results", dag)
                self.assertEqual("name: export-proposals" in dag, proposals)
                self.assertEqual("name: import-proposal-decisions" in dag, proposals)
                self.assertEqual("name: goalie-cycle" in dag, is_workspace)
                if proposals:
                    steps = {step["name"]: step for step in yaml.safe_load(dag)["steps"]}
                    for name, folder in (("export-proposals", "outbox"),
                                         ("import-proposal-decisions", "proposal-inbox")):
                        self.assertNotIn("depends", steps[name])
                        self.assertEqual(steps[name]["with"]["args"][-1], (self.sync / folder).as_posix())
                output = self.invoke("--dry-run")
                self.assertEqual("ハブをワークスペース化してウィザードを再実行" in output, not proposals)
                self.assertEqual("採否用 JSON を proposal-inbox に保存" in output, proposals)
                self.assertEqual("毎朝 8 時" in output, proposals)
                self.assertFalse(self.harvest.exists())

    def test_harvest_generation_and_replay_preserve_manual_dag(self):
        directory = self.root / "custom dags"
        harvest = directory / self.harvest.name
        draft = directory / (harvest.name + ".new")
        options = ("--dagu-dir", str(directory))
        self.assertIn("ハブがワークスペースまたは目標の場合に", self.invoke("--yes"))
        self.assertTrue(self.dag.is_file())
        self.assertFalse(self.harvest.exists())

        goalie = self.root / "tools/goalie/goalie.py"
        subprocess.run(
            [sys.executable, "-B", str(goalie), "init", "--dir", str(self.hub), "--name", "hub", "--workspace"],
            check=True, capture_output=True,
        )
        policy = self.hub / "policy.json"
        settings = json.loads(policy.read_text(encoding="utf-8"))
        settings["discovery"] = {"enabled": True}
        policy.write_text(json.dumps(settings), encoding="utf-8")
        self.invoke("--yes", *options)
        self.assertTrue((directory / self.dag.name).is_file())
        original = harvest.read_bytes()
        dag = yaml.safe_load(original)
        command = dag["steps"][0]["with"]
        [goalie_path, action, directory_flag, _] = command["args"]
        subprocess.run(
            [command["command"], "-B", goalie_path, action, directory_flag, dag["env"][0]["GOAL"]],
            check=True, capture_output=True,
        )
        self.assertTrue((self.hub / ".goalie/discovery/coverage.json").is_file())
        self.assertIn("Dagu 設定（済）", self.invoke("--check", *options))
        harvest.write_bytes(b"manual DAG\n")
        before = self.snapshot()
        for mode in ("--check", "--dry-run"):
            output = self.invoke(mode, *options)
            self.assertIn(f"{harvest.name}.new", output)
            self.assertEqual(self.snapshot(), before)
        self.assertIn("Dagu 設定（差分確認）", self.invoke("--yes", *options))
        self.assertEqual(harvest.read_bytes(), b"manual DAG\n")
        self.assertEqual(draft.read_bytes(), original)
        self.invoke("--yes", *options)
        self.assertEqual(set(directory.glob("goalie-harvest.yaml*")), {harvest, draft})

    def test_dag_rejects_missing_proposal_sync_marker(self):
        name = "agent-cycle.example.yaml"
        template = (setup_wizard.DAG_TEMPLATES / name).read_text(encoding="utf-8")
        (self.root / name).write_text(
            template.replace("提案同期は独立ステップ", "提案同期のステップ"), encoding="utf-8"
        )
        with patch.object(setup_wizard, "DAG_TEMPLATES", self.root):
            with self.assertRaisesRegex(ValueError, "提案同期マーカーがありません"):
                setup_wizard.render_dag(self.hub, self.sync, self.root, self.root, self.root)

    def test_dag_template_lives_in_goalie_folder(self):
        template = setup_wizard.DAG_TEMPLATES / "agent-cycle.example.yaml"
        self.assertTrue(template.is_file())
        self.assertTrue(template.resolve().is_relative_to(WIZARD.parent))
        # docs のガイドが無くても生成できる（ウィザードは goalie フォルダ内の雛形だけを読む）。
        with patch.object(setup_wizard, "GUIDE", self.root / "missing-guide"):
            rendered = setup_wizard.render_dag(
                self.hub, self.sync, self.root / "artifacts", self.root / "change-watch.yaml",
                self.root / "change-watch", python=Path(sys.executable),
            )
        self.assertTrue(rendered.startswith("description:"))
        self.assertNotIn("/home/you", rendered)
        self.assertNotIn("C:/work", rendered)
        names = [step["name"] for step in yaml.safe_load(rendered)["steps"]]
        self.assertIn("export-results", names)
        self.assertIn("detect-stuck", names)

    def human_wizard(self, check=False, yes=False):
        wizard = setup_wizard.Wizard(SimpleNamespace(check=check, dry_run=False, yes=yes))
        wizard.hub = self.hub
        wizard.sync_path = self.sync
        return wizard

    def wait(self, wizard, answer=None, tty=True, error=None):
        stdin = SimpleNamespace(isatty=lambda: tty)
        screen = io.StringIO()
        with patch.object(sys, "stdin", stdin), patch("builtins.input", return_value=answer,
                                                      side_effect=error) as prompt, \
                redirect_stdout(screen):
            done = wizard.wait_for_human("テストの作業", ("一つ目をします。", "二つ目をします。"))
        return done, prompt, screen.getvalue()

    def test_human_work_waits_for_enter_in_interactive_mode(self):
        wizard = self.human_wizard()
        done, prompt, screen = self.wait(wizard, "")
        self.assertTrue(done)
        prompt.assert_called_once()
        self.assertIn("s と Enter でスキップ", prompt.call_args.args[0])
        self.assertIn("テストの作業 1. 一つ目をします。", screen)
        self.assertIn("テストの作業 2. 二つ目をします。", screen)
        self.assertEqual(wizard.lines, [
            "  - テストの作業 1. 一つ目をします。",
            "  - テストの作業 2. 二つ目をします。",
            "  - テストの作業を終えました。",
        ])

    def test_human_work_can_be_skipped(self):
        for answer, error in (("s", None), (" S ", None), (None, EOFError)):
            with self.subTest(answer=answer, error=error):
                wizard = self.human_wizard()
                done, prompt, _ = self.wait(wizard, answer, error=error)
                self.assertFalse(done)
                prompt.assert_called_once()
                self.assertEqual(wizard.lines[-1], "  - テストの作業はスキップしました。上の手順を後で行います。")
                self.assertIn("  - テストの作業 1. 一つ目をします。", wizard.lines)

    def test_human_work_does_not_confirm_unrecognized_input(self):
        wizard = self.human_wizard()
        done, prompt, screen = self.wait(wizard, error=["n", "s"])
        self.assertFalse(done)
        self.assertEqual(prompt.call_count, 2)
        self.assertIn("Enter または s", screen)
        self.assertNotIn("テストの作業を終えました。", screen)

    def test_human_work_is_only_shown_without_interactive_terminal(self):
        for wizard, tty in ((self.human_wizard(yes=True), True), (self.human_wizard(check=True), True),
                            (self.human_wizard(), False)):
            with self.subTest(interactive=wizard.interactive, tty=tty):
                done, prompt, _ = self.wait(wizard, error=AssertionError("待ってはいけない"), tty=tty)
                self.assertFalse(done)
                prompt.assert_not_called()
                self.assertEqual(wizard.lines, [
                    "  - テストの作業 1. 一つ目をします。",
                    "  - テストの作業 2. 二つ目をします。",
                ])

    def test_sync_setup_defers_missing_onedrive_folder_until_it_exists(self):
        wizard = self.human_wizard()
        wizard.root = self.root
        wizard.args.sync_dir = str(self.sync)
        wizard.set_hub(self.hub)
        wizard.runner = runner
        with patch.object(sys, "stdin", SimpleNamespace(isatty=lambda: True)), redirect_stdout(io.StringIO()):
            for answer, error in (("s", None), (None, EOFError), ("", None)):
                with self.subTest(answer=answer, error=error), \
                        patch("builtins.input", return_value=answer, side_effect=error):
                    self.assertEqual(wizard.sync_setup(), "手動")
                    self.assertFalse(self.sync.exists())
                    self.assertIsNone(wizard.sync)
                    self.assertNotIn("sync", wizard.completed)
            self.sync.mkdir()
            with patch("builtins.input", return_value=""):
                self.assertEqual(wizard.sync_setup(), "済")
                self.assertTrue(all((self.sync / name).is_dir() for name in setup_wizard.SYNC_DIRS))

    def test_power_automate_waits_once_and_stays_manual(self):
        wizard = self.human_wizard()
        with patch.object(sys, "stdin", SimpleNamespace(isatty=lambda: True)), \
                patch("builtins.input", return_value="s") as prompt, redirect_stdout(io.StringIO()):
            self.assertEqual(wizard.power_automate(), "手動")
        prompt.assert_called_once()
        self.assertIn("  - 往路 1. Teams のチャンネル新規投稿をトリガーにし、並列度を 1 にします。", wizard.lines)
        self.assertIn("  - Power Automate のフロー作成はスキップしました。上の手順を後で行います。", wizard.lines)

    def test_missing_tool_sources_are_reported_with_guidance(self):
        missing = self.root / "missing/install.py"
        with self.assertRaisesRegex(ValueError, "change-watch のインストーラーが見つかりません") as caught:
            setup_wizard.require_sources(
                "change-watch のインストーラー", (missing,), "--change-watch-path で指定してください。")
        self.assertIn(missing.as_posix(), str(caught.exception))
        self.assertIn("--change-watch-path", str(caught.exception))
        setup_wizard.require_sources("ある", (WIZARD,), "")
        wizard = self.human_wizard(yes=True)
        wizard.root = self.root
        bridge = self.root / "missing/teams_bridge.py"
        with patch.object(setup_wizard, "BRIDGE", bridge), redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(ValueError, "プラグイン（Teams 依頼の受付）が見つかりません"):
                wizard.watch_config_setup()
        self.assertFalse((self.root / "change-watch").exists())

    def test_prerequisites_report_missing_modules(self):
        names = ("job_token.py", "route_sync.py", "discovery.py", "routines.py")
        (self.root / "runner.py").touch()
        wizard = setup_wizard.Wizard(SimpleNamespace(check=True, dry_run=False))
        with patch.object(setup_wizard, "HERE", self.root), patch.object(wizard, "note") as note:
            self.assertEqual(wizard.prerequisites(), "要確認")
        self.assertTrue(wizard.failed)
        for name in names:
            note.assert_any_call(f"{self.root / name} (なし)")

    def test_routine_policy_ignores_indexed_machine_paths(self):
        self.box.mkdir(parents=True)
        store = self.root / ".statemachine"
        (store / "legacy-machine").mkdir(parents=True)
        index = {
            "skills_dirs": [{"dir": str(self.root / "missing-skills"), "has_statemachine_use": True}],
            "machines": [{"path": str(store / "legacy-machine")}],
        }
        (self.box / "routing-index.json").write_text(json.dumps(index), encoding="utf-8")
        wizard = setup_wizard.Wizard(SimpleNamespace(check=True, dry_run=False))
        wizard.box = self.box
        wizard.root = self.root
        policy = wizard.routine_policy(self.root / "routines")
        self.assertEqual(policy["routines"]["skills_dirs"], [str(self.home / ".copilot/skills")])
        self.assertEqual(policy["routines"]["sources"], [str(self.root / "routines/.statemachine")])
        self.assertEqual(policy["routines"]["publish_to"], str(self.root / "routines/.statemachine"))

    def test_skills_install_and_replay_only_copies_missing_files(self):
        names = ("persona-use", "ltm-use", "wiki-use", "statemachine-use", "gitlab-idd")
        knowledge = self.root / "knowledge"
        defaults = {
            "persona-use": {"persona_home": str(knowledge / "persona")},
            "ltm-use": {"backend": "folder", "store_root": str(knowledge)},
            "wiki-use": {"backend": "folder", "store_root": str(knowledge)},
        }
        self.invoke("--yes")
        report = self.report.read_text(encoding="utf-8")
        self.assertIn("スキルのインストール（済）", report)
        self.assertEqual(
            {path.name for path in knowledge.iterdir() if path.is_dir()},
            {"persona", "memory", "atom", "topic", "memo", "shared", "meta"},
        )
        for agent in (".copilot", ".kiro"):
            with self.subTest(agent=agent):
                agent_home = self.home / agent
                skills = agent_home / "skills"
                self.assertIn(skills.as_posix(), report)
                self.assertEqual({path.name for path in skills.iterdir()}, set(names))
                for name in names:
                    original = setup_wizard.REPO / ".github/skills" / name
                    self.assertEqual((skills / name / "SKILL.md").read_bytes(), (original / "SKILL.md").read_bytes())
                for name in ("ltm-use", "wiki-use"):
                    self.assertTrue((skills / name / "scripts/knowledge_store.py").is_file())
                registry = agent_home / "skill-registry.json"
                self.assertEqual(json.loads(registry.read_text(encoding="utf-8")), {
                    "skill_configs": defaults,
                })
                registry.write_bytes(b'{"custom": true, "skill_configs": {"persona-use": {"persona_home": "manual"},'
                                     b' "ltm-use": {"backend": "custom"}, "wiki-use": {"store_root": "wiki"},'
                                     b' "other": {"setting": 42}}}\n')
                (skills / "persona-use/SKILL.md").write_bytes(b"local instructions")
                (skills / "wiki-use/scripts/knowledge_store.py").unlink()
        before = self.snapshot()
        for mode in ("--check", "--dry-run"):
            self.invoke(mode)
            self.assertEqual(self.snapshot(), before)
        self.invoke("--yes")
        expected = {
            "custom": True,
            "skill_configs": {
                "persona-use": {"persona_home": "manual"},
                "ltm-use": {"backend": "custom", "store_root": str(knowledge)},
                "wiki-use": {"backend": "folder", "store_root": "wiki"},
                "other": {"setting": 42},
            },
        }
        registries = []
        for agent in (".copilot", ".kiro"):
            agent_home = self.home / agent
            registry = agent_home / "skill-registry.json"
            self.assertEqual(json.loads(registry.read_text(encoding="utf-8")), expected)
            registry.write_bytes(json.dumps(expected).encode("utf-8"))
            registries.append((registry, registry.stat().st_mtime_ns))
            self.assertEqual((agent_home / "skills/persona-use/SKILL.md").read_bytes(), b"local instructions")
            self.assertTrue((agent_home / "skills/wiki-use/scripts/knowledge_store.py").is_file())
        self.invoke("--yes")
        for registry, modified in registries:
            self.assertEqual(registry.read_bytes(), json.dumps(expected).encode("utf-8"))
            self.assertEqual(registry.stat().st_mtime_ns, modified)

    def test_unreadable_registries_are_preserved_and_reported(self):
        for agent, content in ((".copilot", b"\xffbroken"), (".kiro", b'{"skill_configs": []}')):
            registry = self.home / agent / "skill-registry.json"
            registry.parent.mkdir(parents=True)
            registry.write_bytes(content)
        before = self.snapshot()
        for mode in ("--check", "--dry-run", "--yes"):
            output = self.invoke(mode)
            self.assertIn("スキルのインストール（要確認）", output)
            for registry in self.home.glob("*/skill-registry.json"):
                self.assertIn(f"{registry} を読み込めないため保持します", output)
                self.assertEqual(registry.read_bytes(), before[registry.relative_to(self.root)])
            if mode != "--yes":
                self.assertEqual(self.snapshot(), before)

    def test_skill_installation_does_not_write_through_symlinks(self):
        skills = self.home / ".copilot/skills"
        skills.mkdir(parents=True)
        outside = self.root / "outside"
        outside.mkdir()
        installed = skills / "persona-use"
        installed.mkdir()
        try:
            (installed / "SKILL.md").symlink_to(outside / "instructions")
            (skills / "ltm-use").symlink_to(outside, target_is_directory=True)
        except OSError as error:
            if os.name == "nt" and error.winerror in (5, 1314):
                self.skipTest("シンボリックリンクを作成する権限がありません")
            raise
        result = subprocess.run(
            [sys.executable, "-B", str(WIZARD), "--root-dir", str(self.root), "--yes"],
            capture_output=True, encoding="utf-8",
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("スキルのインストール（要確認）", result.stdout)
        self.assertEqual(list(outside.iterdir()), [])
        self.assertTrue((installed / "SKILL.md").is_symlink())

    def test_report_with_different_heading_is_preserved_with_warning(self):
        self.hub.mkdir()
        original = "# 手動レポート\r\n記録\r\n".encode("utf-8")
        self.report.write_bytes(original)
        result = self.run_wizard("--yes")
        self.assertIn("初期設定レポート", result.stdout)
        self.assertIn("警告: 見出しが一致しないため", result.stderr)
        self.assertIn(str(self.report), result.stderr)
        self.assertEqual(self.report.read_bytes(), original)

    def test_read_only_modes_leave_new_and_existing_installations_untouched(self):
        for mode in ("--check", "--dry-run"):
            output = self.invoke(mode, "--yes", "--sync-dir", str(self.sync))
            self.assertIn("初期設定レポート", output)
            status = "未設定" if mode == "--check" else "実行予定"
            self.assertIn(f"スキルのインストール（{status}）", output)
            self.assertIn((self.home / ".copilot/skills").as_posix(), output)
            self.assertEqual(self.snapshot(), {})
        self.invoke("--yes")
        self.state.write_bytes(b"bad state")
        (self.home / ".kiro/skills/wiki-use/SKILL.md").unlink()
        before = self.snapshot()
        for mode in ("--check", "--dry-run"):
            self.assertIn("状態ファイルを読めない", self.invoke(mode, "--sync-dir", str(self.sync)))
            self.assertEqual(self.snapshot(), before)

    def test_yes_creates_local_files_and_keeps_manual_targets_on_replay(self):
        self.box.mkdir(parents=True)
        manual = {"dir": str(self.root), "mode": "issue", "description": "手動"}
        self.targets.write_text(json.dumps({"targets": {"manual": manual}, "custom": 42}), encoding="utf-8")
        target_root = self.root / "projects"
        project = target_root / "project"
        project.mkdir(parents=True)
        (project / "goal.md").write_text("# 作業", encoding="utf-8")
        extra_root = self.root / "extra"
        extra_root.mkdir()
        options = ("--yes", "--root", str(target_root), "--root", str(extra_root), "--sync-dir", str(self.sync))
        output = self.invoke(*options)
        self.assertIn(self.report.read_text(encoding="utf-8"), output)
        self.assertIn("最短の 1 時間間隔", output)
        self.assertIn("異なる宛先は並列、同じ宛先は順番", output)
        for name in ("pending", "running", "dispatched", "done", "results", "tmp"):
            self.assertTrue((self.box / name).is_dir())
        for name in ("inbox", "proposal-inbox", "outbox"):
            self.assertTrue((self.sync / name).is_dir())
        self.assertTrue((self.root / "artifacts").is_dir())
        self.assertFalse(any((self.sync / "inbox").iterdir()))
        targets = json.loads(self.targets.read_text(encoding="utf-8"))
        self.assertEqual(targets["targets"]["manual"], manual)
        self.assertEqual(targets["targets"]["project"]["mode"], "result")
        self.assertEqual(targets["custom"], 42)
        self.assertEqual(targets["auto_routing"]["roots"], [str(target_root), str(extra_root)])
        self.assertIn("--stay 3000", self.prompt.read_text(encoding="utf-8"))
        self.assertIn((self.sync / "inbox").as_posix(), self.dag.read_text(encoding="utf-8"))
        before = {path: path.read_bytes() for path in (
            self.targets, self.dag, self.prompt, self.state, self.box / "routing-index.json",
        )}
        self.assertIn("前回の設定を確認しました", self.invoke("--yes"))
        for path, content in before.items():
            self.assertEqual(path.read_bytes(), content)

    def test_discipline_hooks_are_placed_in_quiet_mode_and_kept_on_replay(self):
        output = self.invoke("--yes")
        state = self.home / ("AppData/Local/hookpack" if os.name == "nt" else ".local/state/hookpack")
        install = self.root / "tools/hookpack"
        for relative in setup_wizard.HOOKPACK_FILES:
            self.assertEqual((install / relative).read_bytes(), (setup_wizard.HOOKPACK / relative).read_bytes())
        profile = json.loads((state / "profile.json").read_text(encoding="utf-8"))
        self.assertEqual(profile["packs"]["discipline"], {"enabled": True, "mode": "quiet"})
        self.assertEqual(profile["env"]["agent_home"], str(self.home / ".copilot"))
        targets = json.loads(self.targets.read_text(encoding="utf-8"))
        self.assertEqual(targets["discipline"], {"state_dir": str(state)})
        plugin = state / "plugin-marketplace/plugins" / setup_wizard.DISCIPLINE_PLUGIN
        hooks = json.loads((plugin / "hooks.json").read_text(encoding="utf-8"))["hooks"]
        self.assertEqual(set(hooks), {"sessionStart", "preToolUse", "postToolUse"})
        command = hooks["preToolUse"][0]["bash"]
        self.assertIn(str(install / "runtime/hook_dispatch.py"), command)
        self.assertIn(f'pre --client copilot --state "{state}"', command)
        self.assertTrue((state / "plugin-marketplace/.github/plugin/marketplace.json").is_file())
        self.assertIn("16. 作法フック（済）", self.report.read_text(encoding="utf-8"))
        self.assertIn("packs.discipline.mode を active", output)
        self.assertIn("実機では未検証", output)
        # 利用者が active に変えたプロファイルは、再実行でも保つ
        profile["packs"]["discipline"]["mode"] = "active"
        (state / "profile.json").write_text(json.dumps(profile), encoding="utf-8")
        self.invoke("--yes")
        self.assertIn("active", (state / "profile.json").read_text(encoding="utf-8"))
        # 置いたフックは、ウィザードが入れたナレッジ系スキルを使えるものとして注入する
        hook = subprocess.run(
            [sys.executable, "-B", str(install / "runtime/hook_dispatch.py"), "start", "--state", str(state)],
            input=json.dumps({"cwd": str(self.root)}), capture_output=True, encoding="utf-8", check=True,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        context = json.loads(hook.stdout)["additionalContext"]
        self.assertIn("ltm-use（folder）", context)
        self.assertIn("persona-use", context)

    def test_preserves_existing_machine_store_setting(self):
        self.box.mkdir(parents=True)
        configured_store = self.root / "existing-machines"
        workflow = configured_store / "report/workflow.yaml"
        workflow.parent.mkdir(parents=True)
        workflow.write_text("title: report\n", encoding="utf-8")
        routing = {"roots": [], "mode": "result", "statemachines": str(configured_store)}
        self.targets.write_text(json.dumps({
            "targets": {}, "auto_routing": routing,
            "engine_switch": {"force_copilot": True, "stage_engines": {}},
            "discipline": {"state_dir": str(self.root / "existing-hookpack")},
        }), encoding="utf-8")
        before = self.targets.read_bytes()
        routines = self.root / "new routines"
        self.state.write_text(json.dumps({"settings": {"routines": str(routines)}}), encoding="utf-8")
        output = self.invoke("--yes")
        self.assertEqual(self.targets.read_bytes(), before)
        self.assertIn(f"共通のステートマシン定義フォルダ {configured_store}", output)
        self.assertFalse((routines / ".statemachine").exists())
        policy = json.loads((routines / "policy.json").read_text(encoding="utf-8"))["routines"]
        self.assertEqual(policy["sources"], [str(configured_store)])
        self.assertEqual(policy["publish_to"], str(configured_store))
        index = json.loads((self.box / "routing-index.json").read_text(encoding="utf-8"))
        self.assertEqual([item["path"] for item in index["machines"]], [str(workflow.parent)])

    def test_engine_defaults_and_existing_kiro_settings(self):
        before = self.snapshot()
        for mode in ("--check", "--dry-run"):
            output = self.invoke(mode)
            self.assertIn("--stage-approved", output)
            self.assertIn("daily_credit_limit", output)
            self.assertEqual(self.snapshot(), before)

        self.invoke("--yes")
        data = json.loads(self.targets.read_text(encoding="utf-8"))
        self.assertEqual(data["engine_switch"], {"force_copilot": True, "stage_engines": {}})
        switch = {"stage_engines": {"investigation": "kiro"}, "kiro": {
            "daily_credit_limit": 25, "remaining_credit_threshold": 2, "max_credits_per_run": 5,
        }}
        data["engine_switch"] = switch
        self.targets.write_text(json.dumps(data), encoding="utf-8")
        self.invoke("--yes")
        switch["force_copilot"] = False
        self.assertEqual(json.loads(self.targets.read_text(encoding="utf-8"))["engine_switch"], switch)
        before = self.targets.read_bytes()
        self.invoke("--yes")
        self.assertEqual(self.targets.read_bytes(), before)

    def test_intake_creates_source_folders_without_registering_watchers(self):
        output = self.invoke("--yes")
        self.assertIn("情報インテーク（設計段階）", output)
        for name in ("info-intake", "info-store"):
            self.assertEqual({p.name for p in (self.root / name).iterdir()}, {"teams", "mail", "jira", "manual"})
            self.assertNotIn(name, self.dag.read_text(encoding="utf-8"))
        raw = self.root / "info-intake/mail/example.eml"
        raw.write_text("Subject: test", encoding="utf-8")
        self.invoke("--yes")
        self.assertEqual(raw.read_text(encoding="utf-8"), "Subject: test")
        config = yaml.safe_load((self.root / "change-watch/change-watch.yaml").read_text(encoding="utf-8"))
        self.assertEqual(set(config["sources"]), {"teams-requests"})

    def write_obsidian_settings(self, vaults):
        settings = setup_wizard.obsidian_settings_path(self.home)
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(json.dumps({"vaults": vaults}), encoding="utf-8")
        return settings

    def test_detects_multiple_obsidian_vaults_and_defaults_to_open(self):
        first, opened = self.root / "First", self.root / "Open Vault"
        first.mkdir()
        opened.mkdir()
        settings = self.write_obsidian_settings({
            "first": {"path": str(first)},
            "missing": {"path": str(self.root / "missing"), "open": True},
            "opened": {"path": str(opened), "open": True},
        })
        self.assertEqual(setup_wizard.detect_obsidian_vaults(settings), [(first, False), (opened, True)])
        for mode in ("--check", "--dry-run"):
            with self.subTest(mode=mode):
                before = self.snapshot()
                output = self.invoke(mode)
                self.assertIn(f"検出した Obsidian vault 1. {first}", output)
                self.assertIn(f"検出した Obsidian vault 2. {opened}", output)
                self.assertIn(f"選んだ Obsidian 接続先（予定） {opened}", output)
                self.assertEqual(self.snapshot(), before)

        note = opened / "existing.md"
        note.write_text("original", encoding="utf-8")
        output = self.invoke("--yes")
        self.assertIn(f"書き込み先フォルダ {opened / 'llm-wiki'}", output)
        self.assertEqual(note.read_text(encoding="utf-8"), "original")
        self.assertFalse((first / "llm-wiki").exists())
        self.assertEqual({p.name for p in (opened / "llm-wiki").iterdir()}, set(setup_wizard.WIKI_DIRS))
        self.assertTrue((self.root / "knowledge/persona").is_dir())
        for agent in (".copilot", ".kiro"):
            agent_home = self.home / agent
            configs = json.loads((agent_home / "skill-registry.json").read_text(encoding="utf-8"))["skill_configs"]
            self.assertEqual(configs["obsidian-use"], {
                "vault": str(opened), "vault_name": opened.name, "wiki_dir": "llm-wiki",
            })
            self.assertEqual(configs["ltm-use"], {"backend": "obsidian"})
            self.assertEqual(configs["wiki-use"], {"backend": "obsidian"})
            self.assertTrue((agent_home / "skills/obsidian-use/scripts/vault.py").is_file())

    def test_obsidian_preserves_folder_backend_and_existing_vault_settings(self):
        vault, existing = self.root / "Explicit", self.root / "Configured"
        vault.mkdir()
        existing.mkdir()
        registry = self.home / ".copilot/skill-registry.json"
        registry.parent.mkdir(parents=True)
        folder = {"backend": "folder", "store_root": str(self.root / "manual")}
        registry.write_text(json.dumps({"skill_configs": {
            "ltm-use": folder, "obsidian-use": {"vault": str(existing), "wiki_dir": "custom"},
        }}), encoding="utf-8")
        output = self.invoke("--obsidian-vault", str(vault), "--obsidian-wiki-dir", "notes/wiki")
        self.assertIn("ltm-use は既存のフォルダストア設定を保持します", output)
        configs = json.loads(registry.read_text(encoding="utf-8"))["skill_configs"]
        self.assertEqual(configs["ltm-use"], folder)
        self.assertEqual(configs["wiki-use"], {"backend": "obsidian"})
        self.assertEqual(configs["obsidian-use"], {
            "vault": str(existing), "vault_name": existing.name, "wiki_dir": "custom",
        })
        self.assertTrue((existing / "custom/memory").is_dir())
        self.assertTrue((vault / "notes/wiki/memory").is_dir())
        for agent in (".copilot", ".kiro"):
            self.assertTrue((self.home / agent / "skills/obsidian-use/scripts/vault.py").is_file())

    def test_no_obsidian_uses_folder_store_even_with_a_vault(self):
        vault = self.root / "Vault"
        vault.mkdir()
        self.write_obsidian_settings({"vault": {"path": str(vault), "open": True}})
        output = self.invoke("--yes", "--no-obsidian")
        self.assertIn("Obsidian の自動検出は無効", output)
        self.assertFalse((vault / "llm-wiki").exists())
        self.assert_folder_store()

    def test_missing_or_unreadable_obsidian_settings_use_folder_store(self):
        settings = setup_wizard.obsidian_settings_path(self.home)
        for content in (None, b"\xffbroken"):
            with self.subTest(content=content):
                if content is not None:
                    settings.parent.mkdir(parents=True, exist_ok=True)
                    settings.write_bytes(content)
                output = self.invoke("--yes")
                self.assertIn("Obsidian vault が見つかりませんでした", output)
                self.assertIn("--obsidian-vault PATH", output)
                self.assert_folder_store()

    def assert_folder_store(self):
        for agent in (".copilot", ".kiro"):
            registry = self.home / agent / "skill-registry.json"
            configs = json.loads(registry.read_text(encoding="utf-8"))["skill_configs"]
            self.assertNotIn("obsidian-use", configs)
            for name in ("ltm-use", "wiki-use"):
                self.assertEqual(configs[name], {"backend": "folder", "store_root": str(self.root / "knowledge")})
        self.assertTrue((self.root / "knowledge/memory").is_dir())

    def test_obsidian_selection_accepts_numbers_and_folder_store(self):
        vault = self.root / "Vault"
        vault.mkdir()
        self.write_obsidian_settings({"vault": {"path": str(vault)}})
        wizard = self.human_wizard()
        wizard.args.obsidian_vault = None
        wizard.args.no_obsidian = False
        with patch.object(sys.stdin, "isatty", return_value=True), redirect_stdout(io.StringIO()):
            with patch("builtins.input", side_effect=["bad", "1"]):
                self.assertEqual(wizard.select_obsidian_vault(), vault)
            with patch("builtins.input", return_value="0"):
                self.assertIsNone(wizard.select_obsidian_vault())
        self.assertIn("  - 0. 使わない（フォルダストア）", wizard.lines)

    def test_obsidian_noninteractive_without_yes_applies_folder_store_and_copies_skills(self):
        vault = self.root / "Vault"
        vault.mkdir()
        self.write_obsidian_settings({"vault": {"path": str(vault)}})
        output = self.invoke()
        self.assertIn(f"検出した Obsidian vault 1. {vault}", output)
        self.assertIn("自動検出した Obsidian vault への接続を見送ります", output)
        self.assertIn("--yes または --obsidian-vault PATH", output)
        self.assertNotIn("Obsidian の接続先を番号で選んでください", output)
        self.assertFalse((vault / "llm-wiki").exists())
        self.assert_folder_store()
        for agent in (".copilot", ".kiro"):
            skills_dir = self.home / agent / "skills"
            for name in setup_wizard.PERSONAL_SKILLS:
                self.assertTrue((skills_dir / name / "SKILL.md").is_file())
            self.assertFalse((skills_dir / "obsidian-use").exists())

    def test_knowledge_keeps_legacy_wiki_and_obsidian_backend(self):
        self.invoke("--yes")
        registry = self.home / ".copilot/skill-registry.json"
        data = json.loads(registry.read_text(encoding="utf-8"))
        configs = data["skill_configs"]
        configs["wiki-use"] = {"wiki_root": str(self.root / "existing-wiki")}
        configs["ltm-use"] = {"backend": "obsidian"}
        configs["obsidian-use"] = {"vault": str(self.root / "vault")}
        registry.write_text(json.dumps(data), encoding="utf-8")
        output = self.invoke("--yes")
        self.assertEqual(json.loads(registry.read_text(encoding="utf-8")), data)
        self.assertIn("knowledge.ltm-index", output)
        self.assertIn("knowledge.knowledge-index", output)

    def test_corrupt_state_and_custom_generated_files_are_preserved_or_repaired(self):
        self.box.mkdir(parents=True)
        self.state.write_bytes(b"\xffbroken")
        self.dag.parent.mkdir()
        self.dag.write_text("custom DAG\n", encoding="utf-8")
        new = self.dag.with_name("agent-cycle.yaml.new")
        new.write_text("previous draft\n", encoding="utf-8")
        self.prompt.write_text("custom prompt\n", encoding="utf-8")
        output = self.invoke("--yes")
        self.assertIn("状態ファイルを読めない", output)
        self.assertIn("agent-cycle.yaml.2.new", output)
        self.assertEqual(self.dag.read_text(encoding="utf-8"), "custom DAG\n")
        self.assertEqual(new.read_text(encoding="utf-8"), "previous draft\n")
        self.assertEqual(self.prompt.read_text(encoding="utf-8"), "custom prompt\n")
        self.assertTrue(json.loads(self.state.read_text(encoding="utf-8"))["completed"])
        self.invoke("--yes")
        self.assertFalse(self.dag.with_name("agent-cycle.yaml.3.new").exists())

    def test_interactive_dummy_request_without_result_target(self):
        output = self.invoke("--root", str(self.root), "--sync-dir", str(self.sync),
                             answers="\n\n\n\n\ny\n")

        self.assertFalse((self.sync / "inbox/setup-wizard-test.json").exists())
        self.assertIn("ダミー依頼は投入しませんでした", output)
        self.assertIn("job target add", output)
        self.assertIn('"mode": "result"', output)

    def test_interactive_optional_workspace_and_dummy_request(self):
        project = self.root / "project"
        project.mkdir()
        (project / "goal.md").touch()
        routines = self.root / "業務係 workspace"
        store = routines / ".statemachine"
        for name in ("first", "second"):
            machine = store / name
            machine.mkdir(parents=True)
            (machine / "workflow.yaml").write_text("title: test\n", encoding="utf-8")
        skills = self.root / ".github/skills"
        unrelated_skills = self.root / "local-skills"
        for skill in (skills / "statemachine-use", unrelated_skills / "other"):
            skill.mkdir(parents=True)
            (skill / "SKILL.md").touch()
        workspace = self.hub / ".goalie/workspace.json"
        workspace.parent.mkdir(parents=True)
        workspace.touch()
        hub_policy = self.hub / "policy.json"
        original_hub_policy = {"discovery": {"enabled": True, "auto_execute": []}, "custom": 42}
        hub_policy.write_text(json.dumps(original_hub_policy), encoding="utf-8")
        options = ("--root", str(self.root), "--sync-dir", str(self.sync))
        # ツールの選択 2 件、業務係を使うか、業務係の場所、成果物、DAG、ダミー依頼を置くか。
        self.invoke(*options, answers=f"\n\ny\n{routines}\n\n\ny\n")
        report = self.report.read_text(encoding="utf-8")
        self.assertIn("- [ ] 期限: YYYY-MM-DD", report)
        self.assertIn("[x] または [X] にすると対象から外れます", report)
        routing = json.loads(self.targets.read_text(encoding="utf-8"))["auto_routing"]
        self.assertEqual(routing["statemachines"], str(store))
        self.assertFalse((self.root / "routines/.statemachine").exists())
        index = json.loads((self.box / "routing-index.json").read_text(encoding="utf-8"))
        self.assertEqual({item["path"] for item in index["machines"]}, {str(store / "first"), str(store / "second")})
        policy = routines / "policy.json"
        self.assertTrue((routines / ".goalie/workspace.json").is_file())
        data = json.loads(policy.read_text(encoding="utf-8"))
        self.assertEqual(data["routines"]["skills_dirs"], [str(skills), str(self.home / ".copilot/skills")])
        self.assertTrue((self.home / ".kiro/skills/statemachine-use/SKILL.md").is_file())
        self.assertEqual(data["routines"]["sources"], [str(store)])
        self.assertEqual(data["routines"]["publish_to"], str(store))
        self.assertEqual(data["routines"]["write_skills"], [])
        self.assertEqual(data["discovery"]["routine_dir"], str(routines))
        self.assertEqual(data["discovery"]["auto_execute"], [])
        self.assertFalse(data["discovery"]["enabled"])
        request = self.sync / "inbox/setup-wizard-test.json"
        payload = json.loads(request.read_text(encoding="utf-8"))
        self.assertEqual(payload["request_id"], "setup-wizard-test")
        self.assertEqual(payload["target"], "project")
        original_hub_policy["discovery"]["routine_dir"] = str(routines)
        self.assertEqual(json.loads(hub_policy.read_text(encoding="utf-8")), original_hub_policy)
        del original_hub_policy["discovery"]["routine_dir"]
        hub_policy.write_text(json.dumps(original_hub_policy), encoding="utf-8")
        before = self.snapshot()
        for mode in ("--check", "--dry-run"):
            self.assertIn("discovery.routine_dir", self.invoke(mode))
            self.assertEqual(self.snapshot(), before)
        for invalid in (None, "", "  ", 42, False, [], {}):
            with self.subTest(routine_dir=invalid):
                original_hub_policy["discovery"]["routine_dir"] = invalid
                hub_policy.write_text(json.dumps(original_hub_policy), encoding="utf-8")
                self.assertIn("discovery.routine_dir", self.invoke("--yes"))
                original_hub_policy["discovery"]["routine_dir"] = str(routines)
                self.assertEqual(json.loads(hub_policy.read_text(encoding="utf-8")), original_hub_policy)
        original_hub_policy["discovery"]["routine_dir"] = str(self.root / "manual")
        hub_policy.write_text(json.dumps(original_hub_policy), encoding="utf-8")
        manual_hub_policy = hub_policy.read_bytes()
        data["custom"] = "手動設定"
        policy.write_text(json.dumps(data), encoding="utf-8")
        previous = request.read_bytes()
        self.invoke("--yes")
        self.assertEqual(hub_policy.read_bytes(), manual_hub_policy)
        self.assertEqual(json.loads(policy.read_text(encoding="utf-8")), data)
        self.assertEqual(request.read_bytes(), previous)

    def test_workspace_without_hub_policy_leaves_routine_link_unconfigured(self):
        routines = self.root / "routines"
        for folder in (self.hub, routines):
            workspace = folder / ".goalie/workspace.json"
            workspace.parent.mkdir(parents=True)
            workspace.touch()
        (routines / "policy.json").write_text("{}", encoding="utf-8")
        self.box.mkdir()
        self.state.write_text(json.dumps({
            "settings": {"routines": str(routines)},
            "completed": {"routines": str(routines)},
        }), encoding="utf-8")

        for mode in ("--check", "--dry-run", "--yes"):
            with self.subTest(mode=mode):
                output = self.invoke(mode)
                self.assertIn("業務係へのリンク (discovery.routine_dir) は未設定", output)
                self.assertNotIn("業務係・Discovery（済）", output)
                self.assertFalse((self.hub / "policy.json").exists())
        self.assertNotIn("routines", json.loads(self.state.read_text(encoding="utf-8"))["completed"])


if __name__ == "__main__":
    unittest.main()
