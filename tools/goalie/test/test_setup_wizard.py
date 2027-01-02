"""初期設定ウィザードの動作を検証する。"""

from contextlib import redirect_stderr, redirect_stdout
import datetime as dt
import io
import json
import re
import os
import time
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import yaml


WIZARD = Path(__file__).resolve().parents[1] / "system_setup.py"
# system_setup.py はオプションを取らないため、テストは初期値を渡す補助から動かす。
WIZARD_CLI = Path(__file__).resolve().with_name("wizard_options.py")
sys.path.insert(0, str(WIZARD.parent))

import system_setup  # noqa: E402
import runner  # noqa: E402
import posts_mark  # noqa: E402
import wizard_options  # noqa: E402
import posts_fixtures as fixtures  # noqa: E402


def edit(key, *answers):
    for number, (_, keys) in enumerate(system_setup.GROUPS, 1):
        if key in keys:
            return [str(number), str(keys.index(key) + 1), *answers, ""]
    raise ValueError(key)


class RenderGoalieConfigTests(unittest.TestCase):
    def test_audit_render(self):
        import personal_ops

        with tempfile.TemporaryDirectory() as root:
            hub = Path(root)
            path = fixtures.configure(hub)
            kept = {"knowledge_digest": {"enabled": False, "extra": 1}, "learning": False,
                    "event_triage": {"learning": False}, "extra": [1]}
            path.write_text(json.dumps(dict(kept, schedule={"intake": {"every_min": 9}, "extra": 2},
                                            run={"stuck_threshold_sec": 77, "extra": 3, "outbox": "old"})))
            for choice in ("", "off", "on"):
                data = json.loads(system_setup.render_goalie_config(hub, hub, hub, post_proposals=choice))
                for key in kept:   # 本人が書いた振り分けの設定も、選択で足しも削りもしない
                    self.assertEqual(data[key], kept[key])
                self.assertEqual(data["run"]["outbox"], (hub / "outbox").as_posix())
                self.assertEqual(data["run"]["stuck_threshold_sec"], 77)
                self.assertEqual(data["run"]["extra"], 3)
                self.assertEqual(data["schedule"]["intake"]["every_min"], 9)   # 旧名は残す（点検で消す）
                self.assertEqual(data["schedule"]["marking"], {"every_min": 5})
                self.assertEqual(data["schedule"]["extra"], 2)
                self.assertIn("harvest", data["schedule"])

                settings = {"dagu": root, "sync": root, "artifacts": root, "post_proposals": choice}
                expected = next(text for _, dest, text in personal_ops.expected_files(hub, settings) if dest == path)
                self.assertEqual(json.loads(expected), data)
            path.write_text("{")
            self.assertEqual(json.loads(system_setup.render_goalie_config(hub, hub, hub))["version"], 1)


    def test_render_keeps_retired_sources_as_is(self):
        # 廃止した sources は読まないが、足しも消しもしない。
        with tempfile.TemporaryDirectory() as root:
            hub = Path(root)
            path = hub / system_setup.GOALIE_CONFIG
            path.parent.mkdir(parents=True)
            cases = {
                "unset": ({"posts": {"public": ["x"]}}, None),
                "missing file": (None, None),
                "unreadable": ("{", None),
                "not an object": ([], None),
                "posts not an object": ({"posts": "teams"}, None),
                "empty": ({"posts": {"sources": {}}}, {}),
                "sources wrong type": ({"posts": {"sources": ["teams"]}}, ["teams"]),
                "explicit": ({"posts": {"sources": {"mail": "private"}}}, {"mail": "private"}),
                "explicit public": ({"posts": {"sources": {"teams": "public"}}}, {"teams": "public"}),
            }
            for name, (saved, expected) in cases.items():
                with self.subTest(name):
                    path.unlink(missing_ok=True)
                    if saved is not None:
                        path.write_text(saved if isinstance(saved, str) else json.dumps(saved), encoding="utf-8")
                    data = json.loads(system_setup.render_goalie_config(
                        hub, hub, hub, posts_public=[hub / "pub"], posts_private=[hub / "priv"]))
                    self.assertEqual(data["posts"].get("sources"), expected)


class SetupWizardTests(unittest.TestCase):
    def test_groups_and_feature_choices(self):
        self.assertEqual(len(system_setup.GROUPS), 7)
        self.assertCountEqual([key for _, keys in system_setup.GROUPS for key in keys], system_setup.FIELDS)
        self.assertEqual(system_setup.item("today"), "6「投稿の提案と今日」の3")
        self.assertEqual(system_setup.item("update_source"), "1「保存場所」の5")
        options = ("--sync-dir", str(self.sync))
        answers = (edit("post_proposals", "1") + edit("posts_copilot", "1") + edit("digest", "2") + [""])
        code, screen, _ = self.converse(answers, *options)
        self.assertEqual(code, 0)
        self.assertNotIn("取得元ごとの共有区分", screen)
        path = self.hub / system_setup.GOALIE_CONFIG
        self.converse([""], *options)
        data = system_setup.read_object(path)
        self.assertNotIn("sources", data["posts"])
        data["posts"].update(sources={"teams": "private"}, kinds={"meeting": "public"})   # 残っていた設定は断りなく消さない
        data["event_triage"]["watch_keywords"] = ["保持"]
        path.write_text(json.dumps(data), encoding="utf-8")
        self.converse(edit("post_proposals", "0") + [""], *options)
        self.converse([""], *options)
        data = system_setup.read_object(path)
        self.assertEqual(data["posts"]["sources"], {"teams": "private"})
        self.assertEqual(data["posts"]["kinds"], {"meeting": "public"})
        self.assertIs(data["posts"]["allow_private_copilot"], True)
        self.assertIs(data["knowledge_digest"]["enabled"], True)
        self.assertIsNot(data["event_triage"].get("enabled"), False)   # 「しない」でも振り分けとカードは使う
        self.assertEqual(data["event_triage"]["watch_keywords"], ["保持"])
        self.converse(edit("digest", "1") + edit("posts_copilot", "0") + [""], *options)
        data = system_setup.read_object(path)
        self.assertNotIn("enabled", data["knowledge_digest"])
        self.assertIs(data["posts"]["allow_private_copilot"], False)

    def fake_clone(self, name="更新元 clone"):
        clone = self.root / name
        (clone / ".git").mkdir(parents=True)
        goalie = clone / "tools/goalie"
        goalie.mkdir(parents=True)
        (goalie / "install.py").write_text("#\n", encoding="utf-8")
        (goalie / "auto_update.py").write_text("#\n", encoding="utf-8")
        return clone

    def test_confirm_screen_can_change_update_source(self):
        clone = self.fake_clone()
        options = ("--sync-dir", str(self.sync))
        _, screen, _ = self.confirm_screen(*options)
        self.assertIn(f"更新元 {system_setup.REPO.as_posix()}", screen)
        self.assertNotIn("update_source", screen)

        code, screen, _ = self.converse(edit("update_source", str(clone)) + [""], *options)
        self.assertEqual(code, 0)
        self.assertIn(clone.as_posix(), screen)
        settings = json.loads(self.state.read_text(encoding="utf-8"))["settings"]
        self.assertEqual(Path(settings["update_source"]).resolve(), clone.resolve())

        _, screen, _ = self.confirm_screen(*options)
        self.assertIn(f"更新元 {clone.as_posix()}", screen)

        self.invoke("--yes", *options)
        settings = json.loads(self.state.read_text(encoding="utf-8"))["settings"]
        self.assertEqual(Path(settings["update_source"]).resolve(), clone.resolve())

        bad = self.root / "not-a-clone"
        bad.mkdir()
        code, screen, _ = self.converse(edit("update_source", str(bad)) + ["q"], *options)
        self.assertEqual(code, 130)
        self.assertIn("Git の clone のルートを指定してください", screen)
        settings = json.loads(self.state.read_text(encoding="utf-8"))["settings"]
        self.assertEqual(Path(settings["update_source"]).resolve(), clone.resolve())

    def test_update_source_is_required_only_when_auto_update_is_on(self):
        options = ("--sync-dir", str(self.sync))
        path = self.hub / system_setup.GOALIE_CONFIG
        path.parent.mkdir(parents=True, exist_ok=True)
        # Git の clone ではない配布物（ZIP など）から起動した
        with patch.object(system_setup, "usable_update_source", return_value=False):
            for config in ({}, {"auto_update": {"enabled": False}}, {"auto_update": "on"}):
                with self.subTest(config=config):
                    path.write_text(json.dumps(config), encoding="utf-8")
                    confirmed, screen, _ = self.confirm_screen(*options, answer="")
                    self.assertTrue(confirmed)
                    self.assertIn("更新元 未選択（自動更新を使うときに選択）", screen)
                    self.assertNotIn("更新元のフォルダを", screen)
            path.write_text(json.dumps({"auto_update": {"enabled": True}}), encoding="utf-8")
            code, screen, _ = self.converse(["", "q"], *options)
            self.assertEqual(code, 130)
            self.assertIn("更新元 未選択（選んでください）", screen)
            self.assertEqual(screen.count("更新元のフォルダを"), 3)   # 一覧 2 回と、Enter への返事

    def confirm_screen(self, *options, answer="q"):
        screen = io.StringIO()
        with patch.object(sys, "stdin", SimpleNamespace(isatty=lambda: True)), redirect_stdout(screen), \
                patch("builtins.input", side_effect=[answer]):
            wizard = self.make_wizard("--root-dir", self.root, "--hub", self.hub, *options)
            confirmed = wizard.confirm_settings()
        return confirmed, screen.getvalue(), wizard

    def write_intake(self, posts):
        path = self.hub / system_setup.GOALIE_CONFIG
        path.parent.mkdir(parents=True, exist_ok=True)
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        data["posts"] = posts
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return path

    def test_setup_never_records_sources(self):
        options = ("--sync-dir", str(self.sync))
        self.invoke("--yes", *options)
        path = self.hub / system_setup.GOALIE_CONFIG
        posts = json.loads(path.read_text(encoding="utf-8")).get("posts") or {}
        self.assertNotIn("sources", posts)
        before = path.read_bytes()
        code, _, _ = self.converse(["q"], *options)
        self.assertEqual(code, 130)
        self.assertEqual(path.read_bytes(), before)
        self.converse([""], "--check", *options)
        self.assertEqual(path.read_bytes(), before)
        posts = json.loads(path.read_text(encoding="utf-8")).get("posts") or {}
        self.assertNotIn("sources", posts)
        code, _, _ = self.converse([""], *options)
        self.assertEqual(code, 0)
        self.assertNotIn("sources", json.loads(path.read_text(encoding="utf-8")).get("posts") or {})

    def test_new_defaults_are_recorded_only_after_interactive_confirm(self):
        public = self.root / "aggregated"
        public.mkdir()
        options = ("--sync-dir", str(self.sync), "--posts-public", str(public))
        self.invoke("--yes", *options)
        path = self.hub / system_setup.GOALIE_CONFIG
        posts = json.loads(path.read_text(encoding="utf-8")).get("posts") or {}
        self.assertNotIn("allow_private_copilot", posts)
        self.assertNotIn("retention", json.loads(path.read_text(encoding="utf-8")))
        before = path.read_bytes()
        code, _, _ = self.converse(["q"], *options)
        self.assertEqual(code, 130)
        self.assertEqual(path.read_bytes(), before)
        self.converse([""], "--check", *options)
        self.assertEqual(path.read_bytes(), before)
        with patch.object(sys, "stdin", SimpleNamespace(isatty=lambda: False)), redirect_stdout(io.StringIO()):
            wizard = self.make_wizard("--yes", "--root-dir", self.root, "--hub", self.hub, *options)
            self.assertEqual(wizard.run(), 0)
        self.assertNotIn("allow_private_copilot", json.loads(path.read_text(encoding="utf-8")).get("posts") or {})
        self.assertNotIn("retention", json.loads(path.read_text(encoding="utf-8")))
        code, screen, _ = self.converse([""], *options)
        self.assertEqual(code, 0)
        self.assertIn("保存を確定すると記録", screen)
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertIs(data["posts"]["allow_private_copilot"], True)
        self.assertNotIn("retention", data)   # 確認なしでは 90 日削除を有効にしない

    def test_retention_enables_only_after_preview_and_confirm(self):
        options = ("--sync-dir", str(self.sync))
        self.converse([""], *options)
        path = self.hub / system_setup.GOALIE_CONFIG
        old = self.hub / ".copilot-jobs/done/old.md"
        old.parent.mkdir(parents=True, exist_ok=True)
        old.write_text("依頼", encoding="utf-8")
        os.utime(old, (1, 1))
        code, screen, _ = self.converse(edit("retention", "1", "n") + [""], *options)
        self.assertEqual(code, 0)
        self.assertIn("90 日より古い記録の候補:", screen)
        self.assertIn("最古", screen)
        self.assertNotEqual(json.loads(path.read_text(encoding="utf-8")).get("retention", {}).get("enabled"), True)
        code, screen, _ = self.converse(edit("retention", "1", "y") + [""], *options)
        self.assertEqual(code, 0)
        self.assertIs(json.loads(path.read_text(encoding="utf-8"))["retention"]["enabled"], True)

    def test_retention_preview_covers_goals_days_and_holds_when_incomplete(self):
        options = ("--sync-dir", str(self.sync))
        self.converse([""], *options)
        path = self.hub / system_setup.GOALIE_CONFIG
        data = json.loads(path.read_text(encoding="utf-8"))
        goal = self.root / "goal-one"
        goal.mkdir()
        data["retention"] = {"days": 30}
        data["harvest"] = {"goals": [str(self.hub), str(goal), str(self.root / "missing-goal")]}
        path.write_text(json.dumps(data), encoding="utf-8")
        hub_old = self.hub / ".copilot-jobs/done/hub-old.md"
        hub_old.parent.mkdir(parents=True, exist_ok=True)
        hub_old.write_text("依頼", encoding="utf-8")
        os.utime(hub_old, (1, 1))
        goal_old = goal / ".copilot-jobs/done/goal-old.md"
        goal_old.parent.mkdir(parents=True, exist_ok=True)
        goal_old.write_text("依頼", encoding="utf-8")
        os.utime(goal_old, (2, 2))
        code, screen, _ = self.converse(edit("retention", "1") + [""], *options)
        self.assertEqual(code, 0)
        self.assertIn("30 日より古い記録の候補:", screen)
        self.assertIn("不完全", screen)
        self.assertIn("有効化は保留", screen)
        self.assertNotEqual(json.loads(path.read_text(encoding="utf-8")).get("retention", {}).get("enabled"), True)
        data = json.loads(path.read_text(encoding="utf-8"))
        data["harvest"] = {"goals": [str(goal)]}
        path.write_text(json.dumps(data), encoding="utf-8")
        code, screen, _ = self.converse(edit("retention", "1", "y") + [""], *options)
        self.assertEqual(code, 0)
        self.assertIn("30 日より古い記録の候補:", screen)
        self.assertNotIn("不完全", screen)
        self.assertRegex(screen, r"候補: [1-9]\d* 件")
        self.assertIs(json.loads(path.read_text(encoding="utf-8"))["retention"]["enabled"], True)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["retention"]["days"], 30)

    def test_unattended_migration_keeps_unset_distinct_from_false(self):
        options = ("--sync-dir", str(self.sync))
        self.invoke("--yes", *options)
        path = self.hub / system_setup.GOALIE_CONFIG
        public = str(self.root / "aggregated")
        Path(public).mkdir(exist_ok=True)
        path.write_text(json.dumps({"intake": {"public": [public], "sources": {"teams": "public"}},
                                    "posts": {"public": [public], "sources": {"teams": "public"}}}), encoding="utf-8")
        self.invoke("--yes", *options)
        posts = json.loads(path.read_text(encoding="utf-8")).get("posts") or {}
        self.assertNotIn("allow_private_copilot", posts)
        path.write_text(json.dumps({"posts": {"public": [public], "sources": {"teams": "public"},
                                              "allow_private_copilot": False}}), encoding="utf-8")
        self.invoke("--yes", *options)
        self.assertIs(json.loads(path.read_text(encoding="utf-8"))["posts"]["allow_private_copilot"], False)
        path.write_text(json.dumps({"intake": {"public": [public], "allow_private_copilot": True},
                                    "posts": {"public": [public]}}), encoding="utf-8")
        self.invoke("--yes", *options)
        self.assertIs(json.loads(path.read_text(encoding="utf-8"))["posts"]["allow_private_copilot"], True)

    def test_confirm_does_not_touch_retired_sources(self):
        options = ("--sync-dir", str(self.sync))
        self.invoke("--yes", *options)
        path = self.hub / system_setup.GOALIE_CONFIG
        for sources in ({"mail": "private"}, ["teams"], "teams"):
            with self.subTest(sources=sources):
                self.write_intake({"sources": sources})
                before = path.read_bytes()
                confirmed, _, wizard = self.confirm_screen(*options, answer="")
                self.assertTrue(confirmed)
                self.assertEqual(path.read_bytes(), before)
                self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["posts"]["sources"], sources)
        self.write_intake("teams")
        confirmed, screen, wizard = self.confirm_screen(*options, answer="")
        self.assertTrue(confirmed)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["posts"], "teams")
        path.write_text("{", encoding="utf-8")
        before = path.read_bytes()
        confirmed, _, wizard = self.confirm_screen(*options, answer="")
        self.assertTrue(confirmed)
        self.assertEqual(path.read_bytes(), before)
        # 破損した設定で保存まで進んでも、例外ではなく修復の案内と非ゼロ終了で止まる。
        errors = io.StringIO()
        with redirect_stderr(errors):
            code, _, _ = self.converse([""], *options)
        self.assertEqual(code, 1)
        self.assertIn("設定を修復してから再実行", errors.getvalue())
        self.assertEqual(path.read_bytes(), before)

    def test_manual_switches_survive(self):
        policy = self.make_workspace_hub()
        options = ("--sync-dir", str(self.sync), "--posts-me", "山田")
        self.invoke("--yes", *options, "--post-proposals", "on")
        config_path = self.hub / system_setup.GOALIE_CONFIG
        for path, section in ((policy, "discovery"), (config_path, "event_triage")):
            data = system_setup.read_object(path)
            data[section]["enabled"] = False
            path.write_text(json.dumps(data), encoding="utf-8")
        self.invoke("--yes", *options)
        self.assertIs(system_setup.read_object(policy)["discovery"]["enabled"], False)
        config = system_setup.read_object(config_path)
        self.assertIs(config["event_triage"]["enabled"], False)
        self.assertNotIn("sources", config["posts"])
        self.assertNotIn("allow_private_copilot", config["posts"])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / "agent home"
        environment = patch.dict(os.environ, {
            "KIRO_HOME": "", "GOALIE_SETUP_HOME": str(self.home), "APPDATA": str(self.home / "AppData/Roaming"),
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
        # ウィザードは Obsidian の vault を使う。既定では、アプリ設定に開いている vault を 1 つ置く。
        self.vault = self.root / "既定の vault"
        self.vault.mkdir()
        self.write_obsidian_settings({"default": {"path": str(self.vault), "open": True}})
        self.baseline = self.files()

    def invoke(self, *options, answers="", check=True):
        return self.run_wizard(*options, answers=answers, check=check).stdout

    def run_wizard(self, *options, answers="", check=True):
        # 端末ではないので、確認（--check）でなければ --yes で前回の値と既定値のまま進める。
        unattended = () if {"--check", "--yes"} & set(map(str, options)) else ("--yes",)
        return subprocess.run(
            [sys.executable, "-B", str(WIZARD_CLI), "--root-dir", str(self.root), "--hub", str(self.hub),
             *unattended, *options],
            input=answers, capture_output=True, encoding="utf-8", check=check,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )

    def files(self):
        return {
            path.relative_to(self.root): path.read_bytes() if path.is_file() else None
            for path in self.root.rglob("*")
        }

    def snapshot(self):
        """setUp の後に増えた・変わったファイル（既定の vault とアプリ設定は除く）。"""
        missing = object()
        return {path: data for path, data in self.files().items() if self.baseline.get(path, missing) != data}

    def run_deployed(self, *options, check=True):
        """配置したコピーの側からウィザードを動かす。"""
        cli = self.root / "tools/goalie/test/wizard_options.py"
        cli.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(WIZARD_CLI, cli)
        return subprocess.run(
            [sys.executable, "-B", str(cli), "--root-dir", str(self.root), "--hub", str(self.hub), *options],
            stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", check=check,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"})

    def test_deployed_copy_changes_settings_without_touching_installed_files(self):
        self.run_wizard("--sync-dir", str(self.sync))
        installed = self.root / "tools/goalie"
        for name in system_setup.DAG_TEMPLATE_FILES:
            self.assertEqual((installed / "dags" / name).read_bytes(), (WIZARD.parent / "dags" / name).read_bytes())
        before = json.loads(self.state.read_text(encoding="utf-8"))["settings"]
        # clone には無い手元の変更。配置した側からは、スキルを書き換えない。
        skill = self.home / ".copilot/skills/ltm-use/SKILL.md"
        skill.write_text("手元の変更\n", encoding="utf-8")
        moved = self.root / "別の成果物"
        result = self.run_deployed("--yes", "--artifact-dir", str(moved))
        self.assertNotIn("見つかりません（", result.stdout)
        self.assertIn("- [x] 12. スキルの設定", result.stdout)
        self.assertEqual(skill.read_text(encoding="utf-8"), "手元の変更\n")
        self.assertFalse((self.home / ".copilot/skill-backups").exists())
        after = json.loads(self.state.read_text(encoding="utf-8"))["settings"]
        self.assertEqual(after, {**before, "artifacts": str(moved)})
        # 配置した側の雛形だけで、生成物との差分を調べられる。
        drift = subprocess.run([sys.executable, "-B", str(installed / "goalie.py"), "system", "drift", "--dir", str(self.hub)],
                               capture_output=True, encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        self.assertIn("一致 Dagu YAML（依頼の巡回）", drift.stdout, drift.stderr)

    def test_setup_stops_when_goalie_is_missing_or_another_version(self):
        output = subprocess.run(
            [sys.executable, "-B", "-c", "import sys, system_setup, wizard_options; "
             "sys.exit(system_setup.start(wizard_options.parse(sys.argv[1:])))",
             "--yes", "--root-dir", str(self.root), "--hub", str(self.hub)],
            cwd=WIZARD_CLI.parent, capture_output=True, encoding="utf-8",
            env={**os.environ, "PYTHONPATH": str(WIZARD.parent), "PYTHONIOENCODING": "utf-8"})
        self.assertEqual(output.returncode, 1)
        self.assertIn("goalie が入っていない", output.stdout)
        self.assertFalse((self.hub / ".goalie").exists())
        self.run_wizard()
        (self.root / "tools/goalie/runner.py").write_bytes(b"# old runner\n")
        output = self.invoke("--check", check=False)
        self.assertIn("版が違います。リポジトリの clone で python tools/goalie/install.py を実行してください", output)

    def test_deployed_copy_points_to_the_clone_when_files_are_missing(self):
        self.run_wizard()
        shutil.rmtree(self.home / ".copilot/skills/ltm-use")
        result = self.run_deployed("--yes", check=False)
        self.assertIn("スキルが入っていません", result.stdout)
        self.assertIn("リポジトリの clone で python tools/goalie/install.py", result.stdout)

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
                system_setup.write_generated(destination, content)
        self.assertEqual(system_setup.write_generated(destination, content), destination)
        self.assertEqual(destination.read_text(encoding="utf-8"), content)
        self.assertFalse(destination.with_name(destination.name + ".new").exists())

    def test_windows_recommendation_and_pyz_dag(self):
        self.assertEqual(system_setup.recommended_root(True).as_posix(), "C:/work")
        self.assertEqual(system_setup.recommended_root(False), Path.home() / "work")
        pyz = self.root / "tools/change-watch/change-watch.pyz"
        python = self.root / "Python with space/python.exe"
        goalie = self.root / "tools/goalie/goalie.py"
        template = system_setup.render_dag(self.hub, self.sync, self.root, self.root, pyz, goalie, python)
        dag = yaml.safe_load(template)
        steps = {step["name"]: step["with"] for step in dag["steps"]}
        for name in ("get", "check", "submit", "record-invalid", "commit"):
            self.assertEqual(steps[name]["command"], python.as_posix())
            self.assertEqual(steps[name]["args"][0], pyz.as_posix())
        self.assertEqual(steps["run"]["command"], python.as_posix())
        self.assertNotIn("worker", steps)
        self.assertEqual(dag["env"][0]["TEAMS_BRIDGE_GOALIE_JOB"], goalie.as_posix())
        batch = yaml.safe_load(system_setup.render_batch_dag(self.hub, goalie, python))
        self.assertEqual(batch["steps"][0]["with"]["command"], python.as_posix())
        self.assertEqual(batch["steps"][0]["with"]["args"], ["${TEAMS_BRIDGE_GOALIE_JOB}", "batch", "--dir",
                                                              self.hub.as_posix()])
        self.assertEqual(batch["env"][0]["TEAMS_BRIDGE_GOALIE_JOB"], goalie.as_posix())

    def test_root_defaults_install_a_working_binary_and_local_config(self):
        root = self.root / "作業 with space"
        output = subprocess.check_output(
            [sys.executable, "-B", str(WIZARD_CLI), "--root-dir", str(root), "--yes"],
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
        for folder in system_setup.SYNC_DIRS:
            self.assertTrue((root / "sync" / folder).is_dir())
            self.assertIn((root / "sync" / folder).as_posix(), report)
        box = root / "hub/.copilot-jobs"
        routing = json.loads((box / "targets.json").read_text(encoding="utf-8"))["auto_routing"]
        self.assertEqual(routing["roots"], [str(root)])
        self.assertEqual(routing["statemachines"], str(root / "routines/.statemachine"))
        for module in system_setup.GOALIE_MODULES:
            self.assertTrue((root / "tools/goalie" / module).is_file())
        installed = root / "tools/goalie"
        spec = WIZARD.parent / "setup_assets/posts-format.md"
        self.assertEqual((installed / "setup_assets/posts-format.md").read_bytes(), spec.read_bytes())
        result = subprocess.run([sys.executable, str(installed / "goalie.py"), "posts", "format"],
                                capture_output=True, encoding="utf-8", cwd=root)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, spec.read_text(encoding="utf-8"))
        result = subprocess.run([sys.executable, str(installed / "goalie.py"), "system", "jobs", "withdraw", "--dir", str(root / "hub")],
                                capture_output=True, encoding="utf-8", cwd=root)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("取り下げ候補: 0 件", result.stdout)
        result = subprocess.run([sys.executable, str(installed / "goalie.py"), "system", "jobs", "close", "--dir", str(root / "hub")],
                                capture_output=True, encoding="utf-8", cwd=root)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("結果の無い依頼はありません", result.stdout)
        assets = root / "tools/goalie/setup_assets/obsidian-agent"
        for name in (
            "ideas.base", "events.base", "requests.base", "threads.base", "today.md",
            "templates/依頼.md", "templates/スレッド.md", "templates/回答.md", "templates/判定.md", "templates/抜粋依頼.md",
        ):
            self.assertTrue((assets / name).is_file(), name)
        events = yaml.safe_load((assets / "events.base").read_text(encoding="utf-8"))
        views = {view["name"]: view for view in events["views"]}
        # 優先（pinned）を先頭に、その後は待ちが長い順。pinned の無いノートも 1 として並ぶ。
        pinned_first = [{"property": "formula.pinned_rank", "direction": "ASC"},
                        {"property": "formula.when", "direction": "ASC"}]
        self.assertEqual(events["formulas"]["pinned_rank"], "if(pinned == true, 0, 1)")
        board = views["番ボード"]
        self.assertEqual(board["type"], "kanban")
        self.assertEqual(board["groupBy"], {"property": "formula.turn", "direction": "ASC"})
        self.assertEqual(board["groupOrder"], ["あなたの番", "エージェントの番", "その他"])
        self.assertEqual(board["sort"], pinned_first)
        self.assertEqual(board["order"], ["file.name", "formula.kind_label", "formula.shown_status",
                                          "formula.gist", "formula.when", "formula.pin_mark"])
        for name in ("kind_label", "shown_status", "gist", "when", "pin_mark"):
            self.assertIn(name, events["formulas"])
        # 番の 2 列は絞らず、その他の列だけ計測・出来事・15 日以上前を外す。
        keep, other = board["filters"]["or"]
        self.assertEqual(keep, 'formula.turn != "その他"')
        for fragment in ('note_type != "goalie-event-stats"', 'category != "出来事"',
                         "(now() - formula.when).days <= 14"):
            self.assertIn(fragment, other)
        self.assertIn('formula.turn == "その他"', views["新着"]["filters"]["and"])
        for turn in ("あなたの番", "エージェントの番"):
            self.assertIn(f'"{turn}"', events["formulas"]["turn"])
            self.assertEqual(views[turn]["type"], "table")
            self.assertEqual(views[turn]["filters"]["and"], [f'formula.turn == "{turn}"'])
            self.assertEqual(views[turn]["sort"], pinned_first)
        for fragment in ('category != "出来事"', 'status == "判定待ち"', 'status == "理由待ち"',
                         'status == "衝突"', 'status == "確認待ち"', 'seen != true',
                         "replied_at", "seen_at", 'propose_status == "作成中"',
                         'status == "受付"', 'status == "送信待ち"', 'status == "実行中"'):
            self.assertIn(fragment, events["formulas"]["turn"], fragment)
        self.assertLess(events["formulas"]["turn"].index('"あなたの番"'),
                        events["formulas"]["turn"].index('"エージェントの番"'))
        dag = yaml.safe_load((root / "dagu/agent-cycle.yaml").read_text(encoding="utf-8"))
        steps = {step["name"]: step["with"] for step in dag["steps"]}
        get = steps["get"]
        args = get["args"]
        prefix = [get["command"]]
        if os.name == "nt":
            prefix.append(args[0])
        expected_watch = "change-watch.pyz" if os.name == "nt" else "change-watch"
        self.assertEqual(prefix[-1], (root / "tools/change-watch" / expected_watch).as_posix())
        python = str(Path(sys.executable).absolute())
        if os.name != "nt" and " " not in python and len(python) < 120:
            with Path(prefix[-1]).open("rb") as launcher:
                self.assertEqual(launcher.readline().decode().strip(), f"#!{python}")
        subprocess.run([*prefix, "--config", str(config), "check"], check=True, capture_output=True)
        bridge = steps["check"]["args"]
        plugin = bridge[bridge.index("--plugin") + 1]
        self.assertEqual(plugin, (watch_dir / "teams_bridge.py").as_posix())
        subprocess.run([*prefix, "--plugin", plugin, "check-file", "--help"], check=True, capture_output=True)

    def test_replay_keeps_config_and_report_drafts(self):
        self.invoke("--yes")
        config = self.root / "change-watch/change-watch.yaml"
        config.write_bytes(b"\xffcustom")
        report = self.report.read_bytes()
        self.invoke("--yes", "--sync-dir", str(self.sync))
        self.assertEqual(config.read_bytes(), b"\xffcustom")
        self.assertEqual(self.report.read_bytes(), report)
        draft = config.with_name(config.name + ".new")
        self.assertIn((self.sync / "inbox").as_posix(), draft.read_text(encoding="utf-8"))
        report_draft = self.report.with_name("setup-report.md.new")
        self.assertIn(self.sync.as_posix(), report_draft.read_text(encoding="utf-8"))
        self.invoke("--yes")
        self.assertFalse(config.with_name(config.name + ".2.new").exists())

    def today_config(self):
        path = self.hub / system_setup.GOALIE_CONFIG
        return path, json.loads(path.read_text(encoding="utf-8")).get("today_pilot")

    def test_today_switch_rejects_linked_config_directory(self):
        wizard = system_setup.Wizard()
        wizard.hub = self.hub
        wizard.generated = {}
        wizard.sources["today"] = "指定"
        wizard.today_block = {"today_pilot": {"enabled": False}}
        path = self.hub / system_setup.GOALIE_CONFIG
        path.parent.parent.mkdir(parents=True)
        try:
            path.parent.symlink_to(self.vault, target_is_directory=True)
        except OSError as error:
            self.skipTest(str(error))
        path.write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "リンク"):
            wizard.apply_today()
        self.assertEqual(path.read_text(encoding="utf-8"), "{}")

    def test_today_explicit_on_replaces_numeric_flag(self):
        wizard = system_setup.Wizard(system_setup.Options(today="on"))
        wizard.hub = self.hub
        wizard.generated = {}
        path = self.hub / system_setup.GOALIE_CONFIG
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"today_pilot": {**system_setup.TODAY_DEFAULTS, "enabled": 1}}),
                        encoding="utf-8")
        wizard.today, wizard.today_block = wizard.resolve_today()
        wizard.apply_today()
        self.assertIs(self.today_config()[1]["enabled"], True)

    def test_regression_malformed_saved_today_mode(self):
        wizard = system_setup.Wizard()
        wizard.hub = self.hub
        wizard.settings = {"today_pilot": []}
        self.assertEqual(wizard.resolve_today()[0], "off")

    def test_today_pilot_is_on_for_a_new_setup_and_runs_as_configured(self):
        aggregated = self.root / "aggregated"
        aggregated.mkdir()
        output = self.invoke("--yes", "--posts-public", str(aggregated))
        path, today = self.today_config()
        self.assertEqual(today, {
            "max_unacted_offers": 5,
            "enabled": True, "private_hub": True,
            "sources": ["teams-chat", "teams-channel", "teams-meeting", "mail"], "link_hosts": [],
            "prepare_candidates": True, "write_vault": True, "ui_approve": True, "copilot_dispatch": False})
        self.assertIn("「今日」を使います", output)
        self.assertIn("today_pilot.enabled を false", output)
        self.assertNotIn("既存フック ", output)
        self.assertNotIn("sources", json.loads((self.hub / system_setup.GOALIE_CONFIG).read_text(encoding="utf-8"))["posts"])
        # 集約マークダウンの投稿が、書いた設定のまま候補の材料になる。
        fixtures.post_file(aggregated, "mail/inbox/m1.md", id="m1", source="mail", scope="inbox", title="見積りの件",
                           body="返事をください", posted_at=dt.datetime.now(dt.timezone.utc).isoformat())
        command = [sys.executable, "-B", str(WIZARD.with_name("goalie.py"))]
        env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
        prepared = subprocess.run([*command, "proposal", "prepare", "--kind", "today", "--dir", str(self.hub)],
                                  capture_output=True, encoding="utf-8", env=env)
        self.assertEqual(prepared.returncode, 0, prepared.stderr)
        self.assertEqual(json.loads(prepared.stdout)["state"], "prepared")
        synced = subprocess.run([*command, "vault", "today-sync", "--dir", str(self.hub)],
                                capture_output=True, encoding="utf-8", env=env)
        self.assertEqual(synced.returncode, 0, synced.stderr)
        self.assertTrue((self.vault / "agent/today.md").is_file())

    def test_today_sources_migrate_only_the_old_default(self):
        self.invoke("--yes")
        path, today = self.today_config()
        self.assertEqual(today["sources"], list(system_setup.POSTS_SOURCES))
        config = json.loads(path.read_text(encoding="utf-8"))
        posts_sources = {"teams-channel": "public", "mail": "private"}
        config.setdefault("posts", {})["sources"] = dict(posts_sources)
        # 旧既定ちょうどは再実行で新既定へ。共有区分は変えない。
        config["today_pilot"]["sources"] = ["teams", "mail"]
        path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        self.invoke("--yes")
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(saved["today_pilot"]["sources"], list(system_setup.POSTS_SOURCES))
        self.assertEqual(saved["posts"]["sources"], posts_sources)
        # 手で変えた値は順序違い・単独指定も含めて残す。
        for sources in (["mail", "teams"], ["teams"], ["teams-chat"], ["teams-channel", "mail"]):
            with self.subTest(sources=sources):
                saved["today_pilot"]["sources"] = list(sources)
                path.write_text(json.dumps(saved, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                self.invoke("--yes")
                self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["today_pilot"]["sources"], sources)
                self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["posts"]["sources"], posts_sources)

    def write_old_today(self, *, dispatch):
        path, _ = self.today_config()
        config = json.loads(path.read_text(encoding="utf-8"))
        config["custom"] = 1
        config["today_pilot"].update(sources=["teams", "mail"], copilot_dispatch=dispatch)
        path.write_text(system_setup.json_text(config), encoding="utf-8")
        return path

    def test_today_sources_stay_old_while_dispatching_until_reconfirmed(self):
        options = ("--sync-dir", str(self.sync))
        self.invoke("--yes", *options)
        path = self.write_old_today(dispatch=True)
        before = path.read_bytes()
        output = self.invoke("--yes", *options)
        self.assertEqual(path.read_bytes(), before)
        self.assertIn("以前の既定のままにしました", output)
        self.invoke("--yes", "--today", "on", *options)
        self.assertEqual(self.today_config()[1]["sources"], ["teams", "mail"])
        # Enter だけ・確認でやめたときも変えず、画面にも今の取得元を出す。
        names = "・".join(system_setup.POSTS_SOURCES)
        for answers in ([""], edit("today", "2", "") + [""]):
            with self.subTest(answers=answers):
                code, screen, _ = self.converse(answers, *options)
                self.assertEqual(code, 0)
                self.assertIn("Copilot配信あり（取得元 teams・mail、", screen)
                self.assertNotIn(f"（取得元 {names}、", screen)
                self.assertEqual(self.today_config()[1]["sources"], ["teams", "mail"])
        # 取得元を見せて y と答えたときだけ移す。
        code, screen, _ = self.converse(edit("today", "2", "y") + [""], *options)
        self.assertEqual(code, 0)
        self.assertIn(f"Copilot に渡す取得元: {names}。", screen)
        self.assertIn(f"Copilot配信あり（取得元 {names}、", screen)
        saved = self.today_config()[1]
        self.assertEqual((saved["sources"], saved["copilot_dispatch"]), (list(system_setup.POSTS_SOURCES), True))

    def test_choosing_display_only_writes_the_sources_shown(self):
        options = ("--sync-dir", str(self.sync))
        self.invoke("--yes", *options)
        self.write_old_today(dispatch=True)
        code, screen, _ = self.converse(edit("today", "1") + [""], *options)
        self.assertEqual(code, 0)
        self.assertIn("表示のみ（取得元 teams・mail、", screen)
        saved = self.today_config()[1]
        self.assertEqual((saved["sources"], saved["copilot_dispatch"]), (["teams", "mail"], False))

    def test_today_migration_keeps_hand_written_format(self):
        self.invoke("--yes")
        path, _ = self.today_config()
        # 既定ONで不足項目を補う変更が起きないよう、振り分けと候補収集は設定済みにする。
        new = '[ "teams-chat", "teams-channel", "teams-meeting", "mail" ]'
        text = ('\ufeff{ "event_triage": {}, "harvest": {}, "note": {"sources": ["teams", "mail"]},\r\n\t"today_pilot" : {"enabled":true, "private_hub":true,'
                '\r\n\t\t"sources": [ "teams", "mail" ], "x": 1.50 }, "text": "\\u3042"}')
        path.write_bytes(text.encode("utf-8"))
        self.invoke("--yes")
        self.assertEqual(path.read_bytes().decode("utf-8"), text.replace('[ "teams", "mail" ]', new))
        # 同じ項目が重なるなど、場所を 1 つに決められなければ書かずに .new へ出す。
        text = ('{"event_triage": {}, "harvest": {}, "today_pilot": {"enabled": true, "private_hub": true, "sources": ["mail"], '
                '"sources": ["teams", "mail"]}}')
        path.write_text(text, encoding="utf-8")
        for old in path.parent.glob("goalie.json*.new"):
            old.unlink()
        self.invoke("--yes")
        self.assertEqual(path.read_text(encoding="utf-8"), text)
        proposed = json.loads(path.with_name("goalie.json.new").read_text(encoding="utf-8"))
        self.assertEqual(proposed["today_pilot"]["sources"], list(system_setup.POSTS_SOURCES))

    def test_replace_old_today_sources_keeps_line_breaks(self):
        data = {"today_pilot": {"sources": ["teams", "mail"], "enabled": True}}
        expected = {"today_pilot": {"sources": list(system_setup.POSTS_SOURCES), "enabled": True}}
        self.assertEqual(system_setup.replace_old_today_sources(system_setup.json_text(data)),
                         system_setup.json_text(expected))
        for text in ('{}', '{"today_pilot": null}', '{"today_pilot": {"sources": ["mail", "teams"]}}',
                     '{"today_pilot": {}, "today_pilot": {"sources": ["teams", "mail"]}}'):
            with self.subTest(text=text):
                self.assertIsNone(system_setup.replace_old_today_sources(text))

    def test_confirm_screen_checks_today_sources_once(self):
        import posts
        options = ("--sync-dir", str(self.sync))
        self.invoke("--yes", *options)
        with patch.object(posts, "today_sources_unmatched", return_value=True) as check:
            _, screen, _ = self.converse(edit("post_proposals", "1") + edit("today", "") + ["q"], *options)
        self.assertGreater(screen.count("取得元が実在と一致しません"), 1)
        self.assertEqual(check.call_count, 1)

    def test_today_source_migration_does_not_change_sharing(self):
        aggregated = self.root / "aggregated-share"
        aggregated.mkdir()
        self.invoke("--yes", "--posts-public", str(aggregated))
        path, _ = self.today_config()
        config = json.loads(path.read_text(encoding="utf-8"))
        config["today_pilot"]["sources"] = ["teams", "mail"]
        path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        self.invoke("--yes")
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(saved["today_pilot"]["sources"], list(system_setup.POSTS_SOURCES))
        self.assertNotIn("sources", saved.get("posts", {}))
        import posts
        fixtures.post_file(aggregated, "chat.md", id="c1", source="teams-chat", visibility="public")
        fixtures.post_file(aggregated, "channel.md", id="ch1", source="teams-channel", visibility="public")
        items, _ = posts.load(self.hub)
        vis = {item["external_id"]: item["visibility"] for item in items}
        self.assertEqual(vis, {"c1": "public", "ch1": "public"})   # 共有かどうかは置き場所と visibility で決まる

    def test_today_pilot_switched_off_by_hand_stays_off_on_replay(self):
        self.invoke("--yes")
        path, _ = self.today_config()
        edited = path.read_text(encoding="utf-8").replace('"enabled": true', '"enabled": false')
        path.write_text(edited, encoding="utf-8")
        output = self.invoke("--yes")
        self.assertEqual(path.read_text(encoding="utf-8"), edited)
        self.assertIn("「今日」は使いません", output)
        self.assertFalse(path.with_name("goalie.json.new").exists())
        # ほかの設定が変わって書き直すときも OFF のまま。
        self.invoke("--yes", "--sync-dir", str(self.sync))
        path, today = self.today_config()
        self.assertFalse(today["enabled"])
        self.assertIn((self.sync / "outbox").as_posix(), path.read_text(encoding="utf-8"))
        drift = subprocess.run([sys.executable, "-B", str(WIZARD.with_name("goalie.py")), "system", "drift", "--dir", str(self.hub)],
                               capture_output=True, encoding="utf-8",
                               env={**os.environ, "PYTHONIOENCODING": "utf-8"}).stdout
        self.assertIn(f"一致 goalie の設定 ({path})", drift)

    def test_today_pilot_block_removed_by_hand_is_not_added_back(self):
        self.invoke("--yes")
        path, _ = self.today_config()
        config = json.loads(path.read_text(encoding="utf-8"))
        del config["today_pilot"]
        path.write_text(system_setup.json_text(config), encoding="utf-8")
        self.invoke("--yes")
        self.assertIsNone(self.today_config()[1])

    def test_today_pilot_choice_reaches_a_hand_edited_config(self):
        self.invoke("--yes")
        path, today = self.today_config()
        config = json.loads(path.read_text(encoding="utf-8"))
        config["custom"] = 1
        edits = {"link_hosts": ["teams.example"], "max_unacted_offers": 0}
        config["today_pilot"].update(edits)
        path.write_text(json.dumps(config), encoding="utf-8")
        for choice, enabled in (("off", False), ("on", True)):
            with self.subTest(choice=choice):
                self.invoke("--yes", "--today", choice)
                saved = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(saved["custom"], 1)
                self.assertEqual(saved["today_pilot"], {**today, **edits, "enabled": enabled})

    def test_confirm_screen_asks_today_pilot(self):
        hook = self.hub / ".github/hooks/goalie.json"
        hook.parent.mkdir(parents=True)
        original_hook = '{"custom": true}\n'
        hook.write_text(original_hook, encoding="utf-8")
        today = edit("today")[1]
        code, screen, _ = self.converse(["6", today, "3", today, "0", "", ""], "--sync-dir", str(self.sync))
        self.assertEqual(code, 0)
        self.assertIn(f"{today}. 今日のページ: 表示のみ", screen)
        self.assertIn(f'既存フック: {hook.as_posix()}', screen)
        self.assertIn("手編集したものは上書きせず .new に保存します", screen)
        self.assertIn("実行を再開する前", screen)
        self.assertEqual(hook.read_text(encoding="utf-8"), original_hook)
        self.assertNotIn("today_pilot", screen.split("既存フック")[0])
        self.assertIn("1、2、0 のいずれかを入力してください", screen)
        self.assertFalse(self.today_config()[1]["enabled"])
        # Enter だけの再実行では ON に戻らない。
        code, screen, _ = self.converse([""], "--sync-dir", str(self.sync))
        self.assertEqual(code, 0)
        self.assertIn("今日 停止", screen)
        self.assertFalse(self.today_config()[1]["enabled"])

    def test_today_delivery_is_chosen_with_confirmation_and_kept(self):
        options = ("--sync-dir", str(self.sync))
        self.converse([""], *options)
        path, today = self.today_config()
        self.assertIs(today["copilot_dispatch"], False)   # 既定は表示のみ
        config = json.loads(path.read_text(encoding="utf-8"))
        config["today_pilot"].update(sources=["teams"], link_hosts=["teams.example"])
        path.write_text(json.dumps(config), encoding="utf-8")
        # 配信ありは確認してから。やめれば変えない。
        code, screen, _ = self.converse(edit("today", "2", "") + [""], *options)
        self.assertEqual(code, 0)
        self.assertIn("Copilot に渡す取得元: teams。", screen)
        self.assertIn("配信の設定は変えませんでした", screen)
        self.assertIs(self.today_config()[1]["copilot_dispatch"], False)
        code, screen, _ = self.converse(edit("today", "2", "y") + [""], *options)
        self.assertEqual(code, 0)
        self.assertIn("今日のページ: Copilot配信あり（取得元 teams、本人専用ハブ）", screen)
        saved = self.today_config()[1]
        self.assertEqual((saved["copilot_dispatch"], saved["sources"], saved["link_hosts"], saved["private_hub"]),
                         (True, ["teams"], ["teams.example"], True))
        # Enter だけの再実行では変えない。表示のみを選ぶと配信だけを止め、手書きの値は残す。
        code, screen, _ = self.converse([""], *options)
        self.assertIn("今日 Copilot配信あり（取得元 teams、本人専用ハブ）", screen)
        self.assertIs(self.today_config()[1]["copilot_dispatch"], True)
        self.converse(edit("today", "1") + [""], *options)
        saved = self.today_config()[1]
        self.assertEqual((saved["copilot_dispatch"], saved["sources"], saved["enabled"]), (False, ["teams"], True))

    def test_today_vault_is_recorded_only_when_chosen(self):
        options = ("--sync-dir", str(self.sync))
        code, screen, _ = self.converse([""], *options)
        self.assertEqual(code, 0)
        self.assertNotIn("private_vault", self.today_config()[1])
        self.assertIn("共有または不明（非共有の詳細は伏せる）", screen)
        for flag in ("--check", "--yes"):
            with self.subTest(flag=flag):
                result = self.run_wizard(flag)
                self.assertEqual(result.returncode, 0)
                self.assertNotIn("private_vault", self.today_config()[1])
        code, screen, _ = self.converse(edit("today_vault", "") + [""], *options)
        self.assertEqual(code, 0)
        self.assertNotIn("private_vault", self.today_config()[1])
        code, screen, _ = self.converse(edit("today_vault", "1") + [""], *options)
        self.assertEqual(code, 0)
        self.assertIn("「今日」ノートのある Vault は、あなた本人だけが見るものですか？", screen)
        self.assertIs(self.today_config()[1]["private_vault"], True)
        code, _, _ = self.converse([""], *options)
        self.assertEqual(code, 0)
        self.assertIs(self.today_config()[1]["private_vault"], True)
        code, _, _ = self.converse(edit("today_vault", "0") + [""], *options)
        self.assertEqual(code, 0)
        self.assertIs(self.today_config()[1]["private_vault"], False)
        code, _, _ = self.converse([""], *options)
        self.assertEqual(code, 0)
        self.assertIs(self.today_config()[1]["private_vault"], False)
        path, today = self.today_config()
        today["private_vault"] = True
        data = json.loads(path.read_text(encoding="utf-8"))
        data["today_pilot"] = today
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        result = self.run_wizard("--yes")
        self.assertEqual(result.returncode, 0)
        self.assertIs(self.today_config()[1]["private_vault"], True)

    def test_today_vault_choice_is_not_applied_without_today_pilot(self):
        options = ("--sync-dir", str(self.sync))
        code, _, _ = self.converse([""], *options)
        self.assertEqual(code, 0)
        path, _ = self.today_config()
        config = json.loads(path.read_text(encoding="utf-8"))
        del config["today_pilot"]
        path.write_text(system_setup.json_text(config), encoding="utf-8")
        code, screen, _ = self.converse(edit("today_vault", "1") + [""], *options)
        self.assertEqual(code, 0)
        self.assertIsNone(self.today_config()[1])
        self.assertIn("今日のノートを見る範囲の選択を反映していません", screen)
        self.assertIn("未設定（選択を反映できません）", screen)
        self.assertNotIn("本人だけ（非共有の問いも表示）", screen)

    def test_digest_row_matches_what_batch_runs(self):
        import event_switch
        import stages
        options = ("--sync-dir", str(self.sync), "--post-proposals", "off")
        self.converse([""], *options)
        path = self.hub / system_setup.GOALIE_CONFIG
        for disabled in (False, True):
            with self.subTest(triage_disabled=disabled):
                data = system_setup.read_object(path)
                if disabled:
                    data["event_triage"]["enabled"] = False   # 振り分けを手で止めた
                path.write_text(json.dumps(data), encoding="utf-8")
                code, screen, _ = self.converse([""], *options)
                self.assertEqual(code, 0)
                running = any(key == "event_triage" for key, *_ in stages.slow_stages(self.hub, stages.read_config(self.hub)))
                self.assertIs(event_switch.effective(self.hub)["digest"], running)
                self.assertIs(running, not disabled)
                self.assertIn("まとめ 振り分けに追随（" + ("ON" if running else "OFF") + "）", screen)

    def test_today_pilot_modules_are_installed_and_hand_edits_are_kept(self):
        self.invoke("--yes", "--today", "off")
        dir_path = self.root / "tools/goalie"
        hub_config = self.hub / ".goalie/config/goalie.json"
        config = json.loads(hub_config.read_text(encoding="utf-8"))
        self.assertFalse(config["today_pilot"]["enabled"])
        for name in ("today_state.py", "today_candidates.py", "today_pilot.py", "domain_cli.py", "today_view.py", "today_common.py", "judgment_review.py"):
            self.assertEqual((dir_path / name).read_bytes(), (WIZARD.parent / name).read_bytes())
        cmd = [sys.executable, str(dir_path / "goalie.py"), "proposal"]
        env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
        help_proc = subprocess.run(cmd + ["--help"], encoding="utf-8", capture_output=True, env=env)
        self.assertEqual(help_proc.returncode, 0, help_proc.stderr)
        self.assertIn("check-source", help_proc.stdout)
        off = subprocess.run(cmd + ["prepare", "--kind", "today", "--dir", str(self.hub)], encoding="utf-8", capture_output=True, env=env)
        self.assertEqual(off.returncode, 1)
        self.assertIn("停止中", off.stderr)
        self.assertFalse((self.hub / ".goalie/today-pilot").exists())
        config["today_pilot"] = {"enabled": True, "private_hub": True, "sources": ["teams"]}
        original = json.dumps(config, ensure_ascii=False, indent=2)
        hub_config.write_text(original, encoding="utf-8")
        self.invoke("--yes")
        self.assertEqual(hub_config.read_text(encoding="utf-8"), original)

    def test_former_existing_tool_paths_are_replaced_by_the_root_copies(self):
        custom = self.root / "custom tools"
        custom.mkdir()
        self.box.mkdir(parents=True)
        self.state.write_text(json.dumps({"settings": {
            "goalie_path": str(custom / "goalie.py"), "goalie_path_mode": "existing",
            "change_watch_path": str(custom / "watch.pyz"), "change_watch_path_mode": "existing",
            "workspace": False,
        }}), encoding="utf-8")
        output = self.invoke()
        goalie = self.root / "tools/goalie/goalie.py"
        self.assertTrue(goalie.is_file())
        self.assertNotIn("ルート外", output)
        settings = json.loads(self.state.read_text(encoding="utf-8"))["settings"]
        self.assertEqual(settings["goalie_path"], str(goalie))
        self.assertTrue(Path(settings["change_watch_path"]).is_file())
        for key in ("goalie_path_mode", "change_watch_path_mode", "workspace"):
            self.assertNotIn(key, settings)
        # 以前の「ワークスペースにしない」も使わない。
        self.assertTrue(system_setup.is_workspace(self.hub))
        dag = yaml.safe_load(self.dag.read_text(encoding="utf-8"))
        self.assertEqual(dag["env"][0]["TEAMS_BRIDGE_GOALIE_JOB"], goalie.as_posix())

    def test_crlf_dag_is_recognized_and_reused(self):
        self.invoke("--yes")
        crlf = self.dag.read_text(encoding="utf-8").replace("\n", "\r\n")
        self.dag.write_bytes(crlf.encode("utf-8"))
        self.assertIn("Dagu 設定（済）", self.invoke("--check"))
        self.assertEqual(system_setup.write_generated(self.dag, crlf), self.dag)
        self.assertIn("Dagu 設定（済）", self.invoke("--yes"))
        self.assertEqual(self.dag.read_bytes(), crlf.encode("utf-8"))
        self.assertFalse(self.dag.with_name("agent-cycle.yaml.new").exists())

    def test_dag_proposal_steps_follow_hub_type(self):
        self.install_files("--root-dir", self.root)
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
                # DAG はハブの種類によらず同じ。どの段を動かすかは goalie run がハブと設定を見て決める。
                dag = system_setup.render_dag(self.hub, self.sync, self.root, self.root, self.root)
                names = [step["name"] for step in yaml.safe_load(dag)["steps"]]
                self.assertEqual(names[-1], "run")
                config = json.loads(system_setup.render_goalie_config(self.hub, self.sync, self.root))
                self.assertNotIn("harvest", config)   # 未選択なら段を足さない
                chosen = json.loads(system_setup.render_goalie_config(self.hub, self.sync, self.root,
                                                                      post_proposals="on"))
                self.assertEqual("harvest" in chosen, proposals)
                self.assertEqual(config["run"]["outbox"], (self.sync / "outbox").as_posix())
                self.assertEqual(config["run"]["proposal_inbox"], (self.sync / "proposal-inbox").as_posix())
                output = self.invoke("--check")
                self.assertEqual(("ハブをワークスペースにできない" in output
                                  or "ハブをワークスペースにした後" in output), not proposals)
                self.assertEqual("採否用 JSON を proposal-inbox に保存" in output, proposals)
                self.assertEqual("候補収集（harvest）は、設定にあれば 6 時・13 時・20 時に動きます" in output, proposals)
                self.assertNotIn("毎朝 8 時", output)
                self.assertFalse(self.harvest.exists())

    def test_old_dags_are_kept_and_guided_to_cleanup_menu(self):
        self.invoke("--yes")
        old, edited = self.dag.with_name("intake-mark.yaml"), self.harvest
        extra = [self.dag.with_name(name) for name in ("intake-teams.yaml", "intake-crawler.yaml")]
        for path in [old, *extra]:
            path.write_text("x: 1\n", encoding="utf-8")
        edited.write_text("y: 1\n", encoding="utf-8")
        state = json.loads(self.state.read_text(encoding="utf-8"))
        for path in [old, *extra]:
            state["generated"][str(path)] = system_setup.content_digest("x: 1\n")
        self.state.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        output = self.invoke("--check")
        self.assertIn("旧設定・旧経路の点検と削除", output)
        self.assertTrue(old.exists())
        output = self.invoke("--yes")
        # 通常設定では旧 DAG を消さない。削除は専用メニューの停止確認・控え・選択削除だけ。
        self.assertTrue(all(path.exists() for path in [old, *extra, edited]))
        self.assertIn("旧設定・旧経路の点検と削除", output)

    def test_dag_rejects_templates_without_their_steps(self):
        for name, step, render in (
                ("agent-cycle.example.yaml", "run",
                 lambda: system_setup.render_dag(self.hub, self.sync, self.root, self.root, self.root)),
                ("agent-batch.example.yaml", "batch", lambda: system_setup.render_batch_dag(self.hub))):
            with self.subTest(name=name):
                template = (system_setup.DAG_TEMPLATES / name).read_text(encoding="utf-8")
                (self.root / name).write_text(template.replace(f"  - name: {step}\n", "  - name: other\n"),
                                              encoding="utf-8")
                with patch.object(system_setup, "DAG_TEMPLATES", self.root):
                    with self.assertRaisesRegex(ValueError, f"{step} ステップがありません"):
                        render()

    def test_dag_template_lives_in_goalie_folder(self):
        template = system_setup.DAG_TEMPLATES / "agent-cycle.example.yaml"
        self.assertTrue(template.is_file())
        self.assertTrue(template.resolve().is_relative_to(WIZARD.parent))
        # ウィザードは goalie フォルダ内の雛形だけを読む（docs への参照が無いことは別のテストで確かめる）。
        rendered = system_setup.render_dag(
            self.hub, self.sync, self.root / "artifacts", self.root / "change-watch.yaml",
            self.root / "change-watch", python=Path(sys.executable),
        )
        self.assertTrue(rendered.startswith("description:"))
        self.assertNotIn("/home/you", rendered)
        self.assertNotIn("C:/work", rendered)
        names = [step["name"] for step in yaml.safe_load(rendered)["steps"]]
        self.assertIn("run", names)
        self.assertNotIn("worker", names)
        self.assertNotIn("export-results", names)

    def test_wizard_sources_do_not_reference_docs(self):
        # 文字列リテラル（f 文字列の地の文を含む）だけを調べ、コメントは対象にしない。
        import ast

        for path in (WIZARD, WIZARD.parent / "obsidian_frontend.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            found = [
                (node.lineno, node.value) for node in ast.walk(tree)
                if isinstance(node, ast.Constant) and isinstance(node.value, str)
                and "docs/" in node.value.replace("\\", "/")
            ]
            self.assertEqual(found, [], path.name)

    def make_wizard(self, *options):
        # 初期値を組み立ててウィザードを作る（起動直後のメニューは test_start_menu_* で確かめる）。
        # 端末の有無は呼び出し側で差し替える。
        return system_setup.Wizard(wizard_options.parse(options))

    def install_files(self, *options):
        """clone の install.py と同じ配置をしておく。"""
        with redirect_stdout(io.StringIO()):
            self.assertTrue(wizard_options.install_files(wizard_options.parse(options)))

    def converse(self, answers, *options, libraries=(), dagu=None, clipboard=True):
        # 端末での対話を再現し、(終了コード, 画面, ウィザード) を返す。
        if "--check" not in options and answers[-1:] != ["q"]:
            self.install_files("--root-dir", self.root, *options)
        screen = io.StringIO()
        with patch.object(sys, "stdin", SimpleNamespace(isatty=lambda: True)), \
                patch("builtins.input", side_effect=answers) as prompt, \
                patch.object(system_setup, "detect_sync_folders", return_value=list(libraries)), \
                patch.object(system_setup, "detect_dagu_dags", return_value=dagu), \
                patch.object(system_setup, "copy_to_clipboard", return_value=clipboard), redirect_stdout(screen):
            wizard = self.make_wizard("--root-dir", self.root, "--hub", self.hub, *options)
            code = wizard.run()
        self.assertEqual(prompt.call_count, len(answers))
        return code, screen.getvalue(), wizard

    def library(self, name="Muse", ready=True):
        folder = self.root / "Example Org" / name
        for child in ("inbox", "outbox") if ready else ("",):
            (folder / child).mkdir(parents=True, exist_ok=True)
        return folder

    def test_one_enter_configures_detected_folders(self):
        library, dags = self.library(), self.root / "live dags"
        code, screen, _ = self.converse([""], libraries=[library, self.library("Other", False)], dagu=dags)
        self.assertEqual(code, 0)
        self.assertIn(f"2. Teamsとの受け渡し: {library.as_posix()}（検出", screen)
        self.assertIn("すぐに定期実行されます", screen)
        self.assertIn("プロンプトはコピー済み", screen)
        self.assertNotIn("往路 1.", screen)
        self.assertIn("往路 1.", self.report.read_text(encoding="utf-8"))
        self.assertIn((library / "inbox").as_posix(), (dags / "agent-cycle.yaml").read_text(encoding="utf-8"))
        self.assertFalse(self.dag.exists())
        settings = json.loads(self.state.read_text(encoding="utf-8"))["settings"]
        self.assertEqual((settings["sync"], settings["dagu"]), (str(library), str(dags)))
        _, screen, _ = self.converse([""], dagu=dags)
        self.assertIn(f"2. Teamsとの受け渡し: {library.as_posix()}（前回）", screen)

    def test_quit_and_invalid_answers_change_nothing(self):
        library = self.library()
        before = self.snapshot()
        code, screen, _ = self.converse([str(len(system_setup.GROUPS) + 1), "6", "1", "5", "", "2", "1", "7", "q"], libraries=[library],
                                        dagu=self.root / "live")
        self.assertEqual(code, 130)
        self.assertIn(f"1 から {len(system_setup.GROUPS)} の番号", screen)
        self.assertIn("1 か 0 を入力してください", screen)
        self.assertIn("表示された番号かパス", screen)
        self.assertEqual(self.snapshot(), before)

    def test_ambiguous_sync_folder_is_left_to_the_user(self):
        first, second = self.library("First"), self.library("Second")
        dags = self.root / "live"
        _, screen, _ = self.converse([""], libraries=[first, second], dagu=dags)
        self.assertIn("未定（仮置き）（候補 2 件から選択）", screen)
        self.assertFalse(dags.exists())
        self.assertTrue(self.dag.is_file())
        # 手編集があれば残し、差分を確かめるまで Dagu に置かない。
        config = self.root / "change-watch/change-watch.yaml"
        original = config.read_bytes()
        config.write_bytes(original + b"# manual\n")
        _, screen, _ = self.converse(edit("sync", "2") + [""], libraries=[first, second], dagu=dags)
        self.assertIn(f"2. Teamsとの受け渡し: {second.as_posix()}（変更", screen)
        self.assertIn("change-watch.yaml.new", screen)
        self.assertIn("DAG は Dagu に置かず", screen)
        self.assertEqual(config.read_bytes(), original + b"# manual\n")
        self.assertFalse(dags.exists())

    def test_choosing_the_sync_folder_later_updates_unedited_files(self):
        library, dags = self.library(), self.root / "live"
        self.converse([""], dagu=dags)
        config = self.root / "change-watch/change-watch.yaml"
        config.write_bytes(config.read_bytes().replace(b"\n", b"\r\n"))
        before = self.snapshot()
        self.assertIn("手編集のない", self.invoke("--check", "--sync-dir", str(library)))
        self.assertEqual(self.snapshot(), before)
        _, screen, _ = self.converse([""], libraries=[library], dagu=dags)
        self.assertIn("[済] 8. change-watch 設定", screen)
        for path in (config, dags / "agent-cycle.yaml"):
            self.assertIn((library / "inbox").as_posix(), path.read_text(encoding="utf-8"))
        self.assertEqual([path.name for path in config.parent.iterdir() if "change-watch.yaml" in path.name],
                         [config.name])

    def test_saved_live_dagu_waits_for_change_watch_config(self):
        first, second = self.library("First"), self.library("Second")
        dags = self.root / "live"
        self.converse([""], libraries=[first], dagu=dags)
        live_dag = dags / "agent-cycle.yaml"
        before = live_dag.read_bytes()
        config = self.root / "change-watch/change-watch.yaml"
        config.write_bytes(config.read_bytes() + b"# manual\n")

        _, screen, _ = self.converse(edit("sync", "1") + [""], libraries=[second], dagu=dags)

        self.assertIn("DAG は Dagu に置かず", screen)
        self.assertEqual(live_dag.read_bytes(), before)
        self.assertTrue(self.dag.is_file())

    def test_dagu_waits_when_staging_directory_is_live(self):
        first, second = self.library("First"), self.library("Second")
        self.converse([""], libraries=[first])
        before = self.dag.read_bytes()
        config = self.root / "change-watch/change-watch.yaml"
        config.write_bytes(config.read_bytes() + b"# manual\n")

        _, screen, _ = self.converse(edit("sync", "1") + [""], libraries=[second], dagu=self.dag.parent)

        self.assertIn("[要確認] 9. Dagu 設定", screen)
        self.assertEqual(self.dag.read_bytes(), before)

    def test_files_without_a_record_are_kept(self):
        self.invoke("--yes")
        state = json.loads(self.state.read_text(encoding="utf-8"))
        del state["generated"]
        self.state.write_text(json.dumps(state), encoding="utf-8")
        config = self.root / "change-watch/change-watch.yaml"
        original = config.read_bytes()
        self.invoke("--yes", "--sync-dir", str(self.sync))
        self.assertEqual(config.read_bytes(), original)
        self.assertTrue(config.with_name(config.name + ".new").is_file())

    def test_picked_dagu_folder_waits_for_a_sync_folder(self):
        dags = self.root / "live"
        self.converse(edit("dagu", "1") + [""], dagu=dags)
        self.assertFalse(dags.exists())
        self.assertTrue(self.dag.is_file())

    def test_missing_sync_folder_is_not_created(self):
        dags = self.root / "live"
        _, screen, _ = self.converse([""], "--sync-dir", self.sync, dagu=dags)
        self.assertIn("同期フォルダを確認できません", screen)
        self.assertFalse(self.sync.exists())
        self.assertFalse(dags.exists())
        self.assertNotIn("sync", json.loads(self.state.read_text(encoding="utf-8"))["settings"])

    def test_picked_root_moves_the_default_hub(self):
        other = self.root / "other root"
        with patch.object(system_setup, "recommended_root", return_value=self.root / "default"):
            screen = io.StringIO()
            with patch.object(sys, "stdin", SimpleNamespace(isatty=lambda: True)), redirect_stdout(screen), \
                    patch("builtins.input", side_effect=edit("root_dir", f'"{other}"') + [""]):
                wizard = self.make_wizard()
                self.assertTrue(wizard.confirm_settings())
        self.assertEqual(wizard.root, other)
        self.assertEqual(wizard.hub, other / "hub")
        self.assertFalse(other.exists())

    def test_unattended_runs_ignore_detected_folders(self):
        self.install_files("--root-dir", self.root)
        library, dags = self.library(ready=False), self.root / "live"
        for options in (("--yes",),):
            screen = io.StringIO()
            with patch.object(sys, "stdin", SimpleNamespace(isatty=lambda: False)), redirect_stdout(screen), \
                    patch("builtins.input", side_effect=AssertionError("待ってはいけない")), \
                    patch.object(system_setup, "detect_sync_folders", return_value=[library]), \
                    patch.object(system_setup, "detect_dagu_dags", return_value=dags):
                wizard = self.make_wizard("--root-dir", self.root, "--hub", self.hub, *options)
                self.assertEqual(wizard.run(), 0)
            self.assertFalse(dags.exists())
            self.assertEqual(list(library.iterdir()), [])

    def test_sync_detection_prefers_a_single_prepared_library(self):
        ready, plain = self.library(), self.library("Plain", False)
        self.assertEqual(system_setup.default_sync_folder([plain, ready]), ready)
        self.assertEqual(system_setup.default_sync_folder([plain]), plain)
        self.assertIsNone(system_setup.default_sync_folder([]))
        self.assertIsNone(system_setup.default_sync_folder([ready, self.library("Second")]))
        shared = self.home / "Library/CloudStorage/OneDrive-SharedLibraries-Example/Muse"
        shared.mkdir(parents=True)
        (shared.parent / ".hidden").mkdir()
        (shared.parents[1] / "OneDrive-Personal/Documents").mkdir(parents=True)
        with patch.object(sys, "platform", "darwin"):
            self.assertEqual(system_setup.detect_sync_folders(self.home), [shared])
        with patch.object(sys, "platform", "linux"):
            self.assertEqual(system_setup.detect_sync_folders(self.home), [])

    def test_windows_libraries_skip_personal_onedrive(self):
        entries = {
            "team": {"LibraryType": "teamsite", "MountPoint": "C:/Users/you/Example Org/Muse"},
            "mine": {"LibraryType": "mysite", "MountPoint": "C:/Users/you/OneDrive"},
            "broken": {},
        }

        class Key:
            def __init__(self, name):
                self.name = name

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                pass

        def query(key, name):
            if name not in entries[key.name]:
                raise FileNotFoundError(name)
            return entries[key.name][name], 1

        registry = SimpleNamespace(
            HKEY_CURRENT_USER=None, OpenKey=lambda _, name: Key(name), QueryValueEx=query,
            QueryInfoKey=lambda _: (len(entries), 0, 0), EnumKey=lambda _, index: list(entries)[index],
        )
        with patch.dict(sys.modules, {"winreg": registry}):
            self.assertEqual(system_setup.onedrive_libraries(), ["C:/Users/you/Example Org/Muse"])
            registry.OpenKey = lambda *_: (_ for _ in ()).throw(FileNotFoundError())
            self.assertEqual(system_setup.onedrive_libraries(), [])

    def test_dagu_reports_its_own_dag_folder(self):
        dags = self.root / "my dags"
        output = f"Config file:      {self.root}\nDAGs directory:   {dags}\nWiki directory:   {dags}/wiki\n"
        for code, text, expected in ((0, output, dags), (1, output, None), (0, "unknown", None),
                                     (0, "DAGs directory:   relative\n", None)):
            with self.subTest(code=code, text=text), \
                    patch.object(system_setup.shutil, "which", return_value="dagu"), \
                    patch.object(system_setup.subprocess, "run",
                                 return_value=SimpleNamespace(returncode=code, stdout=text)):
                self.assertEqual(system_setup.detect_dagu_dags(), expected)
        with patch.object(system_setup.shutil, "which", return_value=None):
            self.assertIsNone(system_setup.detect_dagu_dags())

    def test_diagnosis_shows_only_problems(self):
        wizard = self.make_wizard("--yes")
        wizard.hub = self.hub
        doctor = SimpleNamespace(returncode=1, stdout="正常 A\n異常 B — 壊れています\n", stderr="")
        passed = SimpleNamespace(returncode=0, stdout="合格", stderr="")
        screen = io.StringIO()
        with patch.object(wizard, "run_goalie", side_effect=[doctor, passed]), redirect_stdout(screen):
            self.assertEqual(wizard.diagnose(), "要確認")
        self.assertEqual(screen.getvalue(), "  ! 異常 B — 壊れています\n")
        self.assertIn("  - doctor 正常 1 件、異常 1 件。", wizard.lines)
        self.assertIn("  - e2e 合格。", wizard.lines)
        failed = SimpleNamespace(returncode=1, stdout="不合格 Traceback\n  File x\nTypeError: y\n", stderr="")
        screen = io.StringIO()
        with patch.object(wizard, "run_goalie", side_effect=[passed, failed]), redirect_stdout(screen):
            self.assertEqual(wizard.diagnose(), "要確認")
        self.assertIn("不合格 Traceback … TypeError: y。", screen.getvalue())

    def test_prerequisites_report_missing_modules(self):
        names = ("job_token.py", "route_sync.py", "discovery.py", "routines.py")
        (self.root / "runner.py").touch()
        wizard = system_setup.Wizard(SimpleNamespace(check=True))
        with patch.object(system_setup, "HERE", self.root), patch.object(wizard, "note") as note:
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
        wizard = system_setup.Wizard(SimpleNamespace(check=True))
        wizard.box = self.box
        wizard.root = self.root
        policy = wizard.routine_policy(self.root / "routines")
        self.assertEqual(policy["routines"]["skills_dirs"], [str(self.home / ".copilot/skills")])
        self.assertEqual(policy["routines"]["sources"], [str(self.root / "routines/.statemachine")])
        self.assertEqual(policy["routines"]["publish_to"], str(self.root / "routines/.statemachine"))

    def test_skills_install_and_replay_updates_files_and_preserves_settings(self):
        (self.home / ".kiro").mkdir()
        names = ("persona-use", "ltm-use", "wiki-use", "statemachine-use", "gitlab-idd")
        knowledge = self.root / "knowledge"
        obsidian = {"vault": str(self.vault), "vault_name": self.vault.name, "wiki_dir": "llm-wiki"}
        defaults = {
            "persona-use": {"backend": "obsidian", "persona_home": str(self.vault / "llm-wiki/private/persona")},
            "ltm-use": {"backend": "obsidian"},
            "wiki-use": {"backend": "obsidian"},
            "obsidian-use": obsidian,
        }
        self.invoke("--yes")
        report = self.report.read_text(encoding="utf-8")
        self.assertIn("スキルの設定（済）", report)
        self.assertFalse((knowledge / "persona").exists())
        self.assertTrue((self.vault / "llm-wiki/private/persona").is_dir())
        for name in system_setup.WIKI_DIRS:
            self.assertTrue((self.vault / "llm-wiki" / name).is_dir())
        for agent in (".copilot", ".kiro"):
            with self.subTest(agent=agent):
                agent_home = self.home / agent
                skills = agent_home / "skills"
                self.assertIn(str(agent_home / "skill-registry.json"), report)
                for resource in ("references/goalie.md", "assets/weekly-zero-criterion.md"):
                    self.assertTrue((skills / "tacit-knowledge" / resource).is_file(), resource)
                expected_names = {*names, "obsidian-use", "git-skill-manager", "skill-selector",
                                  "agentic-search", "grill-with-docs",
                                  "commit-pr-writer", "doc-drift-detector", "tacit-knowledge"}
                self.assertEqual({path.name for path in skills.iterdir()}, expected_names)
                for name in expected_names:
                    original = system_setup.REPO / ".github/skills" / name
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
                (skills / "persona-use/SKILL.md").write_bytes(b"old version")
                (skills / "persona-use/settings.json").write_bytes(b"custom settings")
                (skills / "ltm-use/scripts/recall_memory.py").write_bytes(b"old script")
                (skills / "wiki-use/scripts/knowledge_store.py").unlink()
        before = self.snapshot()
        for mode in ("--check",):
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
                "obsidian-use": obsidian,
            },
        }
        registries = []
        for agent in (".copilot", ".kiro"):
            agent_home = self.home / agent
            registry = agent_home / "skill-registry.json"
            self.assertEqual(json.loads(registry.read_text(encoding="utf-8")), expected)
            registry.write_bytes(json.dumps(expected).encode("utf-8"))
            registries.append((registry, registry.stat().st_mtime_ns))
            for relative in ("persona-use/SKILL.md", "ltm-use/scripts/recall_memory.py"):
                self.assertEqual((agent_home / "skills" / relative).read_bytes(),
                                 (system_setup.REPO / ".github/skills" / relative).read_bytes())
            self.assertEqual((agent_home / "skills/persona-use/settings.json").read_bytes(), b"custom settings")
            self.assertTrue((agent_home / "skills/wiki-use/scripts/knowledge_store.py").is_file())
        self.invoke("--yes")
        for registry, modified in registries:
            self.assertEqual(registry.read_bytes(), json.dumps(expected).encode("utf-8"))
            self.assertEqual(registry.stat().st_mtime_ns, modified)

    def test_retired_skill_in_previous_choice_is_not_reported_missing(self):
        self.install_files("--root-dir", self.root)
        home = system_setup.setup_home()
        system_setup.remember(home, install={"source": str(system_setup.REPO),
                                             "local_skills": ["agentic-search", "codd-gate"]})
        output = self.invoke("--check")
        self.assertNotIn("スキルが入っていません", output)
        self.assertNotIn("codd-gate", output)

    def test_unreadable_registries_are_preserved_and_reported(self):
        for agent, content in ((".copilot", b"\xffbroken"), (".kiro", b'{"skill_configs": []}')):
            registry = self.home / agent / "skill-registry.json"
            registry.parent.mkdir(parents=True)
            registry.write_bytes(content)
        self.install_files("--root-dir", self.root)
        before = self.snapshot()
        for mode in ("--check", "--yes"):
            output = self.invoke(mode)
            self.assertIn("スキルの設定（要確認）", output)
            for registry in self.home.glob("*/skill-registry.json"):
                self.assertIn(f"{registry} を読み込めないため保持します", output)
                self.assertEqual(registry.read_bytes(), before[registry.relative_to(self.root)])
            if mode != "--yes":
                self.assertEqual(self.snapshot(), before)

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
        for mode in ("--check",):
            # --check は未設定があると終了コード 1 になる。
            output = self.invoke(mode, "--yes", "--sync-dir", str(self.sync), check=False)
            self.assertIn("初期設定レポート", output)
            self.assertIn("スキルの設定（要確認）", output)
            self.assertIn("python tools/goalie/install.py を実行してください", output)
            self.assertEqual(self.snapshot(), {})
        self.invoke("--yes")
        self.state.write_bytes(b"bad state")
        (self.home / ".copilot/skills/wiki-use/SKILL.md").unlink()
        before = self.snapshot()
        for mode in ("--check",):
            self.assertIn("状態ファイルを読めない", self.invoke(mode, "--sync-dir", str(self.sync)))
            self.assertEqual(self.snapshot(), before)

    def test_sync_hub_target_is_registered_and_original_request_can_be_retried(self):
        self.install_files("--root-dir", self.root)
        # 旧ウィザードで作った空の宛先表。既に届いた依頼は編集しない。
        self.box.mkdir(parents=True)
        self.targets.write_text(json.dumps({"targets": {}, "custom": 42}), encoding="utf-8")
        inbox = self.sync / "inbox"
        inbox.mkdir(parents=True)
        request = inbox / "tm-123.json"
        payload = {"request_id": "tm-123", "team_id": "team", "channel_id": "channel",
                   "message_id": "123", "author": "test", "posted_at": "2026-12-29T09:00:00Z",
                   "target": "hub", "text": "疎通確認"}
        request.write_text(json.dumps(payload), encoding="utf-8")
        before = request.read_bytes()
        bridge = WIZARD.parent.parent / "change-watch/agents/teams-sharepoint-bridge-agent/teams_bridge.py"
        common = ["--path", str(request), "--targets", str(self.targets),
                  "--ledger", str(self.box / "submitted.json")]
        def bridge_call(action, *extra):
            return subprocess.run([sys.executable, str(bridge), action, *common, *extra],
                                  capture_output=True, encoding="utf-8", check=True)
        self.assertEqual(bridge_call("check-file").stdout.strip(), "invalid")
        snapshot = self.snapshot()
        self.invoke("--check", "--sync-dir", str(self.sync))
        self.assertEqual(self.snapshot(), snapshot)

        self.invoke("--yes", "--sync-dir", str(self.sync))
        data = system_setup.read_object(self.targets)
        self.assertEqual(runner.norm(data["targets"]["hub"]["dir"]), runner.norm(self.hub))
        self.assertEqual(data["targets"]["hub"]["mode"], "result")
        self.assertEqual(data["default"], "hub")
        self.assertEqual(data["custom"], 42)
        self.assertEqual(bridge_call("check-file").stdout.strip(), "submit")
        goalie_path = self.root / "tools/goalie/goalie.py"
        result = json.loads(bridge_call("submit", "--jobs-py", str(goalie_path)).stdout)
        self.assertEqual(result["status"], "submitted")
        self.assertTrue((self.box / "pending" / (result["job"] + ".md")).is_file())
        self.assertEqual(json.loads(bridge_call("submit", "--jobs-py", str(goalie_path)).stdout)["status"], "already")
        self.assertEqual(request.read_bytes(), before)
        saved = self.targets.read_bytes()
        self.invoke("--yes", "--sync-dir", str(self.sync))
        self.assertEqual(self.targets.read_bytes(), saved)

    def test_sync_hub_default_preserves_existing_user_targets(self):
        self.box.mkdir(parents=True)
        self.sync.mkdir()
        other = self.root / "other"
        other.mkdir()
        manual = {"dir": str(other), "mode": "result", "description": "本人の宛先"}
        self.targets.write_text(json.dumps({"targets": {"other": manual}, "default": "other"}), encoding="utf-8")
        self.invoke("--yes", "--sync-dir", str(self.sync))
        data = system_setup.read_object(self.targets)
        self.assertEqual(data["targets"]["other"], manual)
        self.assertEqual(data["default"], "other")
        self.assertEqual(data["targets"]["hub"]["mode"], "result")
        # 同名の手編集済みの宛先は上書きしない。
        data["targets"]["hub"] = manual
        self.targets.write_text(json.dumps(data), encoding="utf-8")
        self.invoke("--yes", "--sync-dir", str(self.sync))
        self.assertEqual(system_setup.read_object(self.targets)["targets"]["hub"], manual)

    def test_no_sync_does_not_enable_teams_target(self):
        self.invoke("--yes")
        data = system_setup.read_object(self.targets)
        self.assertNotIn("hub", data["targets"])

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
        options = ("--yes", "--stay", "50", "--root", str(target_root), "--root", str(extra_root),
                   "--sync-dir", str(self.sync))
        output = self.invoke(*options)
        self.assertIn(self.report.read_text(encoding="utf-8"), output)
        self.assertIn("カスタム CRON でまず 15 分間隔（*/15 * * * *）", output)
        self.assertIn("待たない（0 分）", output)
        self.assertIn("1 時間間隔で居座り（50 分）", output)
        self.assertIn("今回の設定は 50 分です", output)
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
        import goalie
        output = self.invoke("--yes")
        state = self.home / ("AppData/Local/goalie" if os.name == "nt" else ".local/state/goalie")
        install = self.root / "tools/goalie"
        for relative in ("discipline.py", "setup_assets/discipline/discipline.rules.json", "setup_assets/discipline/discipline.pack.json"):
            self.assertEqual((install / relative).read_bytes(), (system_setup.HERE / relative).read_bytes())
        self.assertFalse((self.root / "tools/hookpack").exists())
        profile = json.loads((state / "profile.json").read_text(encoding="utf-8"))
        self.assertEqual(profile["packs"]["discipline"], {"enabled": True, "mode": "quiet"})
        self.assertEqual(profile["env"]["agent_home"], str(self.home / ".copilot"))
        targets = json.loads(self.targets.read_text(encoding="utf-8"))
        self.assertEqual(targets["discipline"], {"state_dir": str(state)})
        # プラグインは作らず、ハブのフォルダにフックを置く
        self.assertFalse((state / "plugin-marketplace").exists())
        hooks = json.loads((self.hub / ".github/hooks/goalie.json").read_text(encoding="utf-8"))["hooks"]
        self.assertEqual(set(hooks), set(goalie.COPILOT_HOOK_EVENTS))
        command = hooks["preToolUse"][0]["bash"]
        self.assertIn(str(install / "goalie.py"), command)
        self.assertIn(f"policy hook --event preToolUse --state '{state}'", command)
        self.assertIn("copilot plugin uninstall goalie@goalie", output)
        self.assertIn("16. 作法フック（済）", self.report.read_text(encoding="utf-8"))
        self.assertIn("packs.discipline.mode を active", output)
        self.assertIn("実機では未検証", output)
        # 利用者が active に変えたプロファイルは、再実行でも保つ
        profile["packs"]["discipline"]["mode"] = "active"
        (state / "profile.json").write_text(json.dumps(profile), encoding="utf-8")
        self.invoke("--yes")
        self.assertIn("active", (state / "profile.json").read_text(encoding="utf-8"))
        # 置いたフックは、ウィザードが入れたナレッジ系スキルを使えるものとして注入する
        # （目標のフォルダの中だけ。goalie 外のフォルダのセッションには何も出さない）
        goal = self.root / "goal"
        subprocess.run([sys.executable, "-B", str(install / "goalie.py"), "goal", "init", "--dir", str(goal), "--name", "業務"],
                       capture_output=True, check=True)
        def start(cwd):
            return subprocess.run(
                [sys.executable, "-B", str(install / "goalie.py"), "policy", "hook", "--event", "sessionStart", "--state", str(state)],
                input=json.dumps({"cwd": str(cwd), "sessionId": "s1"}), capture_output=True, encoding="utf-8", check=True,
                env={**os.environ, "PYTHONIOENCODING": "utf-8"}).stdout
        self.assertEqual(start(self.root), "")
        context = json.loads(start(goal))["additionalContext"]
        self.assertIn("ltm-use（obsidian）", context)
        self.assertIn("persona-use", context)

    def test_discipline_update_reuses_legacy_profile_and_state(self):
        legacy = self.home / ("AppData/Local/hookpack" if os.name == "nt" else ".local/state/hookpack")
        legacy.mkdir(parents=True)
        profile = legacy / "profile.json"
        original = json.dumps({"packs": {"discipline": {"enabled": True, "mode": "active"}}})
        profile.write_text(original, encoding="utf-8")
        marks = legacy / "discipline/marks"
        marks.mkdir(parents=True)
        sentinel = marks / "old-record.txt"
        sentinel.write_text("preserve", encoding="utf-8")
        self.invoke("--yes")
        self.assertEqual(profile.read_text(encoding="utf-8"), original)
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "preserve")
        targets = json.loads(self.targets.read_text(encoding="utf-8"))
        self.assertEqual(targets["discipline"]["state_dir"], str(legacy))
        hook = self.hub / ".github/hooks/goalie.json"
        command = json.loads(hook.read_text(encoding="utf-8"))["hooks"]["preToolUse"][0]["bash"]
        self.assertIn(f"policy hook --event preToolUse --state '{legacy}'", command)

    def test_discipline_hooks_go_to_each_target_folder(self):
        import goalie
        import goalie
        if shutil.which("git") is None:
            self.skipTest("git がありません")
        plain, edited, repo = self.root / "振り先 a", self.root / "振り先 b", self.root / "repo"
        target = repo / "work"
        for folder in (plain, edited, target):
            folder.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        tracked_repo = self.root / "tracked"
        subprocess.run(["git", "init", "-q", str(tracked_repo)], check=True)
        tracked = tracked_repo / ".github/hooks/goalie.json"
        tracked.parent.mkdir(parents=True)
        tracked.write_text("{}\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(tracked_repo), "add", "-f", ".github/hooks/goalie.json"], check=True)
        missing = self.root / "まだ無い振り先"
        old = plain / ".github/hooks/goalie.json"
        old.parent.mkdir(parents=True)
        old.write_text(json.dumps(goalie.hooks_json("C:/old/python.exe")), encoding="utf-8")   # 旧 system hooks --dir
        custom = edited / ".github/hooks/goalie.json"
        custom.parent.mkdir(parents=True)
        custom.write_text('{"custom": true}\n', encoding="utf-8")
        self.box.mkdir(parents=True)
        self.targets.write_text(json.dumps({"targets": {
            "a": {"dir": str(plain)}, "b": {"dir": str(edited)}, "c": {"dir": str(target)},
            "d": {"dir": str(missing)}, "e": {"dir": "relative"}, "f": {"dir": str(tracked_repo)}}}), encoding="utf-8")
        output = self.invoke("--yes")
        state = self.home / ("AppData/Local/goalie" if os.name == "nt" else ".local/state/goalie")
        for folder in (self.hub, plain, target):
            hooks = json.loads((folder / ".github/hooks/goalie.json").read_text(encoding="utf-8"))["hooks"]
            self.assertEqual(set(hooks), set(goalie.COPILOT_HOOK_EVENTS), folder)
            self.assertIn(f"--state '{state}'", hooks["sessionStart"][0]["bash"])
        self.assertIn("以前の形の", output)
        self.assertEqual(custom.read_text(encoding="utf-8"), '{"custom": true}\n')    # 手編集は保つ
        self.assertTrue((edited / ".github/hooks/goalie.json.new").is_file())
        self.assertFalse((missing / ".github").exists())
        self.assertNotIn("/work/.github/hooks/goalie.json", (repo / ".git/info/exclude").read_text(encoding="utf-8"))
        self.assertIn("相対パスの振り先 relative にはフックを置きません", output)
        self.assertEqual(tracked.read_text(encoding="utf-8"), "{}\n")  # 追跡中も手編集を保つ
        self.assertTrue(tracked.with_name("goalie.json.new").is_file())
        self.assertIn("配置済み。稼働はまだ確かめていません", output)
        self.assertIn("確かめる前には外しません", output)
        self.assertIn("16. 作法フック（差分確認）", self.report.read_text(encoding="utf-8"))

    def test_discipline_hooks_check_each_spare_name_and_japanese_paths(self):
        if shutil.which("git") is None:
            self.skipTest("git がありません")
        repo = self.root / "リポジトリ"
        negated, japanese = repo / "neg", repo / "日本語の振り先"
        for folder in (negated, japanese):
            folder.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        hooks = negated / ".github/hooks"
        hooks.mkdir(parents=True)
        edited = ("goalie.json", "goalie.json.new", "goalie.json.2.new")
        for name in edited:
            (hooks / name).write_text(json.dumps({"custom": name}) + "\n", encoding="utf-8")
        (repo / ".gitignore").write_text("!/neg/.github/hooks/goalie.json.3.new\n", encoding="utf-8")
        self.box.mkdir(parents=True)
        self.targets.write_text(json.dumps({"targets": {
            "n": {"dir": str(negated)}, "j": {"dir": str(japanese)}}}), encoding="utf-8")
        self.invoke("--yes")
        self.assertTrue((hooks / "goalie.json.3.new").exists())
        self.assertFalse((hooks / "goalie.json.4.new").exists())
        for name in edited:
            self.assertEqual(json.loads((hooks / name).read_text(encoding="utf-8")), {"custom": name})
        self.assertTrue((japanese / ".github/hooks/goalie.json").is_file())
        status = subprocess.run(["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all"],
                                capture_output=True, encoding="utf-8", check=True).stdout
        self.assertIn(".github", status)
        self.assertIn("16. 作法フック（差分確認）", self.report.read_text(encoding="utf-8"))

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
        self.install_files("--root-dir", self.root)
        before = self.snapshot()
        for mode in ("--check",):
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

    def test_intake_places_are_recorded_and_the_markdown_is_not_touched(self):
        config_path = self.hub / system_setup.GOALIE_CONFIG
        public, private = self.root / "aggregated", self.root / "aggregated-private"
        public.mkdir()
        private.mkdir()
        (public / "teams.md").write_text("---\nschema_version: 1\n---\n", encoding="utf-8")
        before = (public / "teams.md").read_bytes()
        output = self.invoke("--post-proposals", "off", "--posts-public", str(public), "--posts-private", str(private))
        self.assertIn("本人専用の Vault", output)
        posts = json.loads(config_path.read_text(encoding="utf-8"))["posts"]
        self.assertEqual(posts, {"public": [public.as_posix()], "private": [private.as_posix()]})
        self.assertEqual([p.name for p in public.iterdir()], ["teams.md"])   # 共有の置き場所には何も足さない
        self.assertEqual((public / "teams.md").read_bytes(), before)
        self.assertIn("/*", (private / ".gitignore").read_text(encoding="utf-8"))   # 非共有は全件を Git から外す
        self.assertFalse((self.hub / ".gitignore").exists())
        self.assertFalse((self.hub / ".goalie/posts.json").exists())
        self.assertFalse((self.hub / ".goalie/config/posts.json").exists())
        config = yaml.safe_load((self.root / "change-watch/change-watch.yaml").read_text(encoding="utf-8"))
        self.assertEqual(set(config["sources"]), {"teams-requests"})
        # 再実行は goalie.json の今の値を使う。
        self.invoke("--post-proposals", "off")
        self.assertEqual(json.loads(config_path.read_text(encoding="utf-8"))["posts"], posts)
        # 重なった置き場所は記録しない（要確認）。
        output = self.invoke("--post-proposals", "off", "--posts-private", str(public / "dm"), check=False)
        self.assertIn("重なっています", output)
        self.assertEqual(json.loads(config_path.read_text(encoding="utf-8"))["posts"], posts)

    def test_normal_wizard_retires_only_selected_old_scope_after_confirmation(self):
        import posts
        public, private = self.root / "aggregated", self.root / "aggregated-private"
        public.mkdir()
        private.mkdir()
        fixtures.configure(self.hub, [public], [private])
        # 古い mail/outlook と、別のメール範囲（こちらは監視継続）。
        old = fixtures.post_file(public, "outlook.md", id="m1", source="mail", scope="outlook")
        other = fixtures.post_file(public, "other.md", id="m2", source="mail", scope="other")
        fixtures.post_file(public, "current.md", id="t", source="teams")
        fixtures.thread_file(private, "zero.md", [], count=0)
        posts.load(self.hub)
        old.unlink()
        other.unlink()
        posts.load(self.hub)
        ledger_path = self.hub / ".goalie/discovery/intake-versions.json"
        prior = json.loads(ledger_path.read_text(encoding="utf-8"))
        # 確認のみ・非対話設定では選択も書き込みも行わない。
        for option in ("--check", "--yes"):
            before = ledger_path.read_bytes()
            with patch("builtins.input") as prompt:
                wizard = self.make_wizard("--root-dir", self.root, "--hub", self.hub, option)
                wizard.resolve_settings()
                wizard.review_missing_scopes()
            prompt.assert_not_called()
            self.assertEqual(ledger_path.read_bytes(), before)
        # 旧スコープを自動削除しない。通常の対話設定だけ、選択の機会を出す。
        code, screen, _ = self.converse(["", ""], "--post-proposals", "off")
        self.assertEqual(code, 0)
        self.assertIn("'mail' / 'outlook'", screen)
        self.assertEqual(json.loads(ledger_path.read_text(encoding="utf-8"))["sources"], prior["sources"])
        code, screen, _ = self.converse(["", "2"], "--post-proposals", "off")
        self.assertEqual(code, 0)
        self.assertIn("監視を 1 件解除", screen)
        after = json.loads(ledger_path.read_text(encoding="utf-8"))
        self.assertEqual(after["versions"], prior["versions"])
        self.assertNotIn("outlook", [parts[-1] for parts in after["sources"].values()])
        self.assertIn("other", [parts[-1] for parts in after["sources"].values()])
        self.assertEqual([w["identity"] for w in posts.load(self.hub)[1] if w["kind"] == "missing"], ["mail:other:"])

    def test_git_exclusions_are_limited_to_private_locations(self):
        import runner
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        public, private = self.root / "posts", self.root / "local"
        public.mkdir()
        private.mkdir()
        self.hub.mkdir()
        wiki = self.vault / "llm-wiki"
        wiki.mkdir()
        (wiki / ".gitignore").write_bytes(b"/manual/\r\n")
        (wiki / "manual").mkdir()
        (wiki / "manual/file").touch()
        subprocess.run(["git", "-C", str(wiki), "add", "-f", "manual/file"], check=True)
        wizard = self.make_wizard("--root-dir", self.root, "--hub", self.hub, "--yes", "--post-proposals", "off",
                                  "--posts-public", public, "--posts-private", private)
        wizard.resolve_settings()
        wizard.runner = runner
        wizard.resolve_knowledge_wiki()
        with redirect_stdout(io.StringIO()):
            wizard.aggregate_markdown()
        self.assertFalse(any("既に Git 追跡中" in line for line in wizard.lines))
        self.assertTrue((wiki / ".gitignore").read_bytes().startswith(b"/manual/\r\n"))
        for path in (private / "a.md", wiki / "private/a.md", public / "a.md", self.vault / "agent/events/a.md",
                     self.hub / ".goalie/log", self.hub / ".copilot-jobs/job", self.hub / "raw-old/a.md",
                     wiki / "sources/teams/teams_chat_x/a.md", wiki / "memory/a.md", wiki / "persona/a.md"):
            with self.subTest(path=path):
                result = subprocess.run(["git", "-C", str(self.root), "check-ignore", "-q", "--",
                                         str(path.relative_to(self.root))])
                self.assertEqual(result.returncode, 0 if path.parent in (private, wiki / "private") else 1)

        # 重複して設定に反映できない private 指定では共有側を除外しない。
        rejected = public / "nested"
        rejected.mkdir()
        wizard.posts_places["posts_private"] = [rejected]
        with redirect_stdout(io.StringIO()):
            wizard.aggregate_markdown()
        self.assertFalse((rejected / ".gitignore").exists())

    def test_intake_has_no_place_by_default(self):
        wizard = self.make_wizard("--root-dir", self.root, "--hub", self.hub)
        wizard.resolve_settings()
        self.assertEqual(wizard.posts_places, {"posts_public": [], "posts_private": []})
        self.invoke("--post-proposals", "off")
        self.assertNotIn("posts", json.loads((self.hub / system_setup.GOALIE_CONFIG).read_text(encoding="utf-8")))

    def make_workspace_hub(self):
        subprocess.run(
            [sys.executable, "-B", str(WIZARD.with_name("goalie.py")), "goal", "init", "--dir", str(self.hub),
             "--name", "hub", "--workspace"],
            check=True, capture_output=True,
        )
        return self.hub / "policy.json"

    def test_goalie_config_follows_the_new_harvest_default(self):
        hub = self.root / "ハブ"
        (hub / ".goalie/config").mkdir(parents=True)
        path = hub / system_setup.GOALIE_CONFIG
        new = {"at": ["06:00", "13:00", "20:00"], "grace_hours": 6}
        # 前の版のウィザードが書いた既定値はそのまま新しい既定へ置き換える。本人が変えた値は残す。
        for saved, expected in (({"at": "08:00", "grace_hours": 6}, new),
                                ({"at": "08:00", "grace_hours": 3}, {"at": "08:00", "grace_hours": 3}),
                                ({"at": "07:00", "grace_hours": 6}, {"at": "07:00", "grace_hours": 6}),
                                ({"every_min": 60}, {"every_min": 60}),   # 分ごとに既定の時刻を足さない
                                ({"grace_hours": 2}, dict(new, grace_hours=2))):
            with self.subTest(saved=saved):
                path.write_text(json.dumps({"schedule": {"harvest": saved}}), encoding="utf-8")
                config = json.loads(system_setup.render_goalie_config(hub, self.sync, self.root / "artifacts"))
                self.assertEqual(config["schedule"]["harvest"], expected)

    def test_goalie_config_never_mixes_every_min_and_at(self):
        hub = self.root / "ハブ"
        (hub / ".goalie/config").mkdir(parents=True)
        path = hub / system_setup.GOALIE_CONFIG
        # 保存済みが時刻なら既定の every_min を足さず、分ごとなら既定の at・grace_hours を足さない。
        path.write_text(json.dumps({"schedule": {"marking": {"at": "09:00"}, "event_triage": {"at": ["07:00"]},
                                                 "harvest": {"every_min": 30}}}), encoding="utf-8")
        schedule = json.loads(system_setup.render_goalie_config(hub, self.sync, self.root / "artifacts"))["schedule"]
        self.assertEqual(schedule["marking"], {"at": "09:00"})
        self.assertEqual(schedule["event_triage"], {"at": ["07:00"]})
        self.assertEqual(schedule["harvest"], {"every_min": 30})
        for name, rule in schedule.items():
            with self.subTest(name=name):
                self.assertFalse("every_min" in rule and "at" in rule)

    def test_goalie_config_renders_places_and_names(self):
        hub = self.root / "ハブ"
        hub.mkdir()
        (hub / "state.json").write_text("{}", encoding="utf-8")
        public, private = self.root / "aggregated", self.root / "aggregated-private"
        config = json.loads(system_setup.render_goalie_config(
            hub, self.sync, self.root / "artifacts", posts_public=[public], posts_private=[private],
            names=["山田 太郎", "@yamada"]))
        self.assertEqual(config["posts"], {
            "public": [public.as_posix()], "private": [private.as_posix()], "me": ["山田 太郎", "@yamada"]})
        self.assertEqual(set(config["schedule"]), {"marking", "harvest", "event_triage"})   # 旧の片付けの段は無い
        self.assertEqual(config["schedule"]["marking"], {"every_min": 5})
        self.assertEqual(config["schedule"]["harvest"], {"at": ["06:00", "13:00", "20:00"], "grace_hours": 6})
        self.assertEqual(config["run"]["ledger"], (hub / ".copilot-jobs/submitted.json").as_posix())
        for old in ("intake_cleanup", "raw_cleanup"):
            self.assertNotIn(old, config)
        # 目標形式でないハブでは、呼び名があっても印付けはしない。
        (hub / "state.json").unlink()
        config = json.loads(system_setup.render_goalie_config(hub, self.sync, self.root, names=["山田"]))
        self.assertNotIn("posts", config)
        self.assertNotIn("harvest", config)
        self.assertEqual(system_setup.split_names(["山田, @yamada、山田", " "]), ["山田", "@yamada"])
        for invalid in ("${HOME}", "a\nb"):
            with self.subTest(name=invalid), self.assertRaises(ValueError):
                system_setup.split_names(invalid)

    def test_intake_preserves_manual_sources_and_private_copilot(self):
        path = self.hub / system_setup.GOALIE_CONFIG
        path.parent.mkdir(parents=True, exist_ok=True)
        for sources in ({}, {"teams": "private"}, {"mail": "public"}):
            with self.subTest(sources=sources):
                kept = {"sources": sources, "allow_private_copilot": True}
                path.write_text(json.dumps({"posts": kept}), encoding="utf-8")
                config = json.loads(system_setup.render_goalie_config(
                    self.hub, self.sync, self.root, posts_public=[self.root / "aggregated"]))
                self.assertEqual(config["posts"]["sources"], sources)
                self.assertIs(config["posts"]["allow_private_copilot"], True)

    def test_posts_marking_is_opt_in(self):
        policy = self.make_workspace_hub()
        before = json.loads(policy.read_text(encoding="utf-8"))
        output = self.invoke("--post-proposals", "off")
        self.assertIn(f"確認画面の {system_setup.item('posts_me')} で本人の呼び名を指定すると動きます", output)
        self.assertIn(f"確認画面の {system_setup.item('posts_public')}・{system_setup.item('posts_private')} で指定する",
                      output)
        self.assertEqual(sorted(path.name for path in self.dag.parent.glob("*.yaml")), ["agent-batch.yaml", "agent-cycle.yaml"])
        self.assertNotIn("posts", json.loads((self.hub / system_setup.GOALIE_CONFIG).read_text(encoding="utf-8")))
        self.assertEqual(json.loads(policy.read_text(encoding="utf-8")),
                         {**before, "tools": {"allow": ["create_session"], "mode": "assist"},
                          "discovery": {**before.get("discovery", {}), "enabled": True,
                                        "collectors": {"posts": {"enabled": True, "harvest": False},
                                                       "goalie": {"enabled": False}, "plans": {"enabled": False},
                                                       "skill_feedback": {"enabled": False}}}})

    def test_posts_mark_and_collector_are_configured(self):
        self.install_files("--root-dir", self.root)
        policy = self.make_workspace_hub()
        original = json.loads(policy.read_text(encoding="utf-8"))
        vault = self.root / "Vault"
        vault.mkdir()
        public = self.root / "aggregated"   # 外の仕組みが集約マークダウンを書く（goalie は読むだけ）
        private = self.root / "aggregated-private"
        public.mkdir()
        private.mkdir()
        options = ("--obsidian-vault", str(vault), "--posts-me", "山田 太郎", "--posts-me", "@yamada",
                   "--posts-public", str(public), "--posts-private", str(private), "--post-proposals", "on")
        before = self.snapshot()
        for mode in ("--check",):
            output = self.invoke(mode, *options)
            self.assertIn("discovery.collectors.posts.enabled を true", output)
            self.assertIn("discovery.collectors.posts.harvest を true", output)
            self.assertEqual(self.snapshot(), before)
        output = self.invoke("--yes", *options)
        self.assertIn("Teams・メールの読み込み（済）", output)
        goalie = self.root / "tools/goalie"
        config = json.loads((self.hub / system_setup.GOALIE_CONFIG).read_text(encoding="utf-8"))
        self.assertEqual(config["posts"], {
            "public": [public.as_posix()], "private": [private.as_posix()], "me": ["山田 太郎", "@yamada"]})
        for name in ("stages.py", "posts.py", "posts_mark.py"):
            self.assertTrue((goalie / name).is_file(), name)
        for name in ("intake_archive.py", "intake_adapters.py", "intake_import.py", "intake_cleanup.py",
                     "raw_cleanup.py", "teams_adapter.py", "mail_adapter.py", "meeting_adapter.py"):
            self.assertFalse((goalie / name).exists(), name)   # 取得・集約は外の仕組み。旧のアダプタは配らない
        self.assertEqual(sorted(path.name for path in self.dag.parent.glob("*.yaml")), ["agent-batch.yaml", "agent-cycle.yaml"])
        data = json.loads(policy.read_text(encoding="utf-8"))
        self.assertTrue(data["discovery"]["enabled"])
        self.assertTrue(data["discovery"]["collectors"]["posts"]["enabled"])
        data["discovery"].pop("enabled")
        data["discovery"].pop("collectors")
        original.get("discovery", {}).pop("enabled", None)
        self.assertEqual(data, {**original, "discovery": {**original.get("discovery", {})},
                                "tools": {"allow": ["create_session"], "mode": "assist"}})   # 作業セッションの作成とフックの補助は既定で入る

        # 共有の上限は本人が明示して登録する（ウィザードは自動で足さない）。
        # 生成した agent-batch の goalie batch で、集約マークダウンを読む印付けがそのまま動く。
        recent = dt.datetime.now(dt.timezone.utc).isoformat()   # 1 週間より前の投稿は過去分として判定しない
        thread = fixtures.thread_file(public, "teams/開発/general.md", [
            dict(id="x1", posted_at=recent, author="田中", body="山田さん、確認をお願いします"),
            dict(id="x2", posted_at=recent, author="佐藤", body="補足です")], scope="開発")
        dm = fixtures.post_file(private, "teams/dm.md", id="d1", visibility="private", body="山田さん、今日話せますか",
                                posted_at=recent)
        originals = {path: path.read_bytes() for path in (thread, dm)}
        env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
        batch = yaml.safe_load(self.dag.with_name("agent-batch.yaml").read_text(encoding="utf-8"))
        step = batch["steps"][0]["with"]
        batch_env = {key: value for item in batch["env"] for key, value in item.items()}
        args = [re.sub(r"\$\{(\w+)\}", lambda found: batch_env[found[1]], arg) for arg in step["args"]]
        result = subprocess.run([step["command"], "-B", *args], capture_output=True, encoding="utf-8", env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        output = result.stdout + result.stderr
        self.assertIn("batch: marking 開始", output)   # まだ一度も動いていなければ、印付けが先
        # --yes では非共有の転送許可を記録しない。共有の 2 投稿だけを渡す。
        self.assertIn("2 件を判定に出しました", output)
        pending = posts_mark.load_ledger(self.hub)["pending"]
        self.assertCountEqual([item["identity"] for item in pending["items"]],
                              ["teams:開発:x1", "teams:開発:x2"])
        prompt = (self.box / "pending" / f"{pending['job_id']}.md").read_text(encoding="utf-8")
        self.assertIn("山田さん、確認をお願いします", prompt)
        self.assertIn("補足です", prompt)
        self.assertNotIn("山田さん、今日話せますか", prompt)
        self.assertEqual({path: path.read_bytes() for path in originals}, originals)   # 集約マークダウンは書き換えない
        self.assertFalse((vault / "inbox").exists())
        self.assertFalse((vault / "llm-wiki/sources").exists())   # 原文を Wiki に写さない

        # 再実行は前回の呼び名と置き場所を使い、何も変えない。
        state = json.loads(self.state.read_text(encoding="utf-8"))["settings"]
        self.assertEqual((state["posts_me"], state["posts_public"], state["posts_private"]),
                         (["山田 太郎", "@yamada"], [str(public)], [str(private)]))
        output = self.invoke("--check", "--obsidian-vault", str(vault))
        self.assertIn("Dagu 設定（済）", output)
        self.assertIn("Teams・メールの読み込み（済）", output)
        drift = subprocess.run(
            [sys.executable, "-B", str(WIZARD.with_name("goalie.py")), "system", "drift", "--dir", str(self.hub)],
            capture_output=True, encoding="utf-8").stdout
        self.assertIn(f"一致 goalie の設定 ({self.hub / system_setup.GOALIE_CONFIG})", drift)

    def test_legacy_places_overrides(self):
        wizard = self.make_wizard("--root-dir", self.root, "--hub", self.hub)
        wizard.resolve_settings()
        path = self.hub / system_setup.GOALIE_CONFIG
        path.parent.mkdir(parents=True)
        old = {"public": [str(self.root / "pub")], "private": [str(self.root / "priv")], "me": ["old"]}
        path.write_text(json.dumps({"intake": old}))
        wizard.posts_places = {"posts_public": [self.root], "posts_private": [self.root]}
        self.assertEqual(wizard.written_places(), ([self.root / "pub"], [self.root / "priv"]))
        old.update(sources={"teams": "private"}, allow_private_copilot=True)
        path.write_text(json.dumps({"intake": old, "posts": {"sources": {"teams": "public"}}}))
        rendered = system_setup.render_goalie_config(self.hub, self.root, self.root,
                                                     posts_public=[self.root / "new"], posts_private=[], names=["A"])
        self.assertEqual(json.loads(rendered)["posts"], {"public": [(self.root / "new").as_posix()],
                         "private": [], "me": ["A"], "sources": {"teams": "public"}, "allow_private_copilot": True})

    def test_migrate_post_settings_and_marks(self):
        import posts
        wizard = self.make_wizard("--root-dir", self.root, "--hub", self.hub)
        wizard.resolve_settings()
        path = self.hub / system_setup.GOALIE_CONFIG
        path.parent.mkdir(parents=True)
        data = {}
        public, private = str(self.root / "shared"), str(self.root / "private")
        data["intake"] = {"public": [public], "private": [private], "me": ["old"], "unused": 1,
                          "sources": {"teams": "private", "mail": "public"}}
        data["posts"] = {"public": [public, "/other"], "private": [private, "/extra"], "me": ["new"],
                         "sources": {"teams": "public", "mail": "public"}, "allow_private_copilot": True}
        path.write_text(json.dumps(data))
        old, new = self.hub / posts.OLD_MARKS_LEDGER, self.hub / posts.MARKS_LEDGER
        old.parent.mkdir(parents=True, exist_ok=True)
        old.write_text("original")
        for lock in (old.with_suffix(".lock"), new.with_suffix(".lock")):
            lock.touch()
            os.utime(lock, (1, 1))
            with self.assertRaisesRegex(ValueError, "使用中"):
                wizard.migrate_post_settings()
            self.assertEqual(system_setup.read_object(path), data)
            self.assertTrue(old.exists())
            self.assertFalse(new.exists())
            lock.unlink()
        wizard.migrate_post_settings()
        saved = system_setup.read_object(path)
        self.assertNotIn("intake", saved)
        self.assertEqual(saved["posts"], {"public": [public], "private": [private, "/extra"], "me": ["new", "old"],
                                         "sources": {"teams": "public", "mail": "public"},
                                         "allow_private_copilot": True})
        self.assertFalse(old.exists())
        self.assertEqual(new.read_text(), "original")
        old.write_text("other")
        for block in ({}, {"sources": {}}):
            path.write_text(json.dumps({"intake": dict(block, public=[public], extra=True)}))
            wizard.migrate_post_settings()
            self.assertEqual(system_setup.read_object(path)["posts"], {"public": [public]})
        self.assertEqual((old.read_text(), new.read_text()), ("other", "original"))

    def test_mixed_explicit_empty_names_survive_migration(self):
        # 混在 → 移行 → 再生成 → slow_stages まで、明示の空の呼び名（印付けの停止）を保つ。両方向。
        import posts
        import stages
        path = self.hub / system_setup.GOALIE_CONFIG
        path.parent.mkdir(parents=True, exist_ok=True)
        public, private = str(self.root / "shared"), str(self.root / "private")
        places = {"public": [public], "private": [private]}
        for empty, named in (("intake", "posts"), ("posts", "intake")):
            with self.subTest(empty=empty):
                data = {empty: dict(places, me=[]), named: dict(places, me=["A"])}
                path.write_text(json.dumps(data))
                self.assertNotIn("marking", [s[0] for s in stages.slow_stages(self.hub, data)])
                wizard = self.make_wizard("--root-dir", self.root, "--hub", self.hub)
                wizard.resolve_settings()
                self.assertEqual(wizard.names("posts_me", None), [])
                wizard.migrate_post_settings()
                saved = system_setup.read_object(path)
                self.assertNotIn("intake", saved)
                self.assertEqual(saved["posts"]["me"], [])
                self.assertNotIn("marking", [s[0] for s in stages.slow_stages(self.hub, saved)])
                rendered = json.loads(system_setup.render_goalie_config(
                    self.hub, self.root, self.root, posts_public=[Path(public)], posts_private=[Path(private)],
                    names=wizard.names("posts_me", None)))
                self.assertFalse(rendered["posts"].get("me"))
                self.assertNotIn("marking", [s[0] for s in stages.slow_stages(self.hub, rendered)])
                # 移行前の混在のまま再生成しても、旧設定を消した後に ["A"] を残さない。
                path.write_text(json.dumps(data))
                rendered = json.loads(system_setup.render_goalie_config(
                    self.hub, self.root, self.root, names=wizard.names("posts_me", None)))
                self.assertNotIn("intake", rendered)
                self.assertEqual(rendered["posts"]["me"], [])
                self.assertNotIn("marking", [s[0] for s in stages.slow_stages(self.hub, rendered)])

    def test_old_intake_settings_are_not_carried_over(self):
        # 旧の取り込み（アダプタ・原文の保管・片付け）の設定は引き継がない。置き場所は選び直す。
        self.invoke("--yes")
        path = self.hub / system_setup.GOALIE_CONFIG
        config = json.loads(path.read_text(encoding="utf-8"))
        config["intake"] = {"teams": ["C:/raw"], "wiki": "C:/Vault/llm-wiki", "archive_shared": []}
        config["raw_cleanup"] = {"mode": "move", "days": 30}
        path.write_text(json.dumps(config), encoding="utf-8")
        wizard = self.make_wizard("--root-dir", self.root, "--hub", self.hub)
        wizard.resolve_settings()
        self.assertEqual(wizard.posts_places, {"posts_public": [], "posts_private": []})
        self.assertFalse(hasattr(system_setup, "RAW_CLEANUP_MODES"))
        self.assertNotIn("import", dict(system_setup.MODES))


    def test_posts_mark_needs_a_workspace_and_hub_policy(self):
        self.hub.mkdir()
        (self.hub / "state.json").write_text("壊れた", encoding="utf-8")
        output = self.invoke("--posts-me", "山田")
        self.assertIn("ハブがワークスペースになってから動きます", output)
        self.assertNotIn("me", json.loads((self.hub / system_setup.GOALIE_CONFIG).read_text(encoding="utf-8"))
                         .get("posts", {}))
        self.assertFalse((self.hub / "policy.json").exists())
        (self.hub / "state.json").unlink()
        policy = self.make_workspace_hub()
        policy.unlink()
        output = self.invoke("--posts-me", "山田", "--post-proposals", "on")
        self.assertIn("posts）は未設定", output)
        self.assertIn("Teams・メールの読み込み（未設定）", output)
        self.assertFalse(policy.exists())

    def test_confirm_screen_asks_places_and_names(self):
        self.make_workspace_hub()
        vault = self.root / "Vault"
        vault.mkdir()
        public = self.root / "aggregated"
        me, shared, private = (edit(key)[1] for key in ("posts_me", "posts_public", "posts_private"))
        answers = ["5", me, "${X}", me, "山田 太郎, @yamada", shared, "相対/パス", shared, f'"{public}"', "", ""]
        code, screen, _ = self.converse(answers, "--obsidian-vault", str(vault), "--sync-dir", str(self.sync))
        self.assertEqual(code, 0)
        self.assertIn(f"{me}. 自分の呼び名: 未設定（印付けをしない）", screen)
        self.assertIn(f"{shared}. 共有の書き出しフォルダ: 未指定", screen)
        self.assertIn(f"{private}. 非共有の書き出しフォルダ: 未指定", screen)
        self.assertIn("$ と制御文字は使えません", screen)
        self.assertIn("置き場所は絶対パスで入力してください", screen)
        self.assertIn(f"{me}. 自分の呼び名: 山田 太郎, @yamada（変更）", screen)
        self.assertIn(f"{shared}. 共有の書き出しフォルダ: {public.as_posix()}（変更）", screen)
        posts = json.loads((self.hub / system_setup.GOALIE_CONFIG).read_text(encoding="utf-8"))["posts"]
        self.assertEqual(posts, {"public": [public.as_posix()], "private": [], "me": ["山田 太郎", "@yamada"],
                                  "allow_private_copilot": True})
        _, screen, _ = self.converse(["5", me, "0", shared, "0", "", ""], "--obsidian-vault", str(vault), "--sync-dir", str(self.sync))
        self.assertIn(f"{me}. 自分の呼び名: 山田 太郎, @yamada（前回）", screen)
        self.assertIn(f"{me}. 自分の呼び名: 未設定（印付けをしない）", screen)
        self.assertIn(f"{shared}. 共有の書き出しフォルダ: 未指定（変更）", screen)
        settings = json.loads(self.state.read_text(encoding="utf-8"))["settings"]
        self.assertEqual((settings["posts_me"], settings["posts_public"]), ([], []))

    def proposal_files(self):
        """経路に関わる設定（policy.json の収集元、goalie.json の候補収集と振り分け）。"""
        config = json.loads((self.hub / system_setup.GOALIE_CONFIG).read_text(encoding="utf-8"))
        policy = json.loads((self.hub / "policy.json").read_text(encoding="utf-8"))
        collector = policy.get("discovery", {}).get("collectors", {}).get("posts")
        return collector, config.get("harvest"), config.get("event_triage")

    def test_planned_routes_keep_old_triage_stop(self):
        preview = SimpleNamespace(hub=self.hub, today_block={}, make_workspace=False)
        config = {"feed_triage": {"enabled": False}, "event_triage": {},
                  "today_pilot": dict(enabled=True, private_hub=True, ui_approve=True)}
        policy = dict(discovery=dict(enabled=True, collectors=dict(posts=dict(enabled=True))))
        with patch.object(system_setup, "read_object", side_effect=[config, policy]):
            routes = system_setup.Wizard.planned_routes(preview)
        self.assertFalse(routes["triage"])
        self.assertNotIn("今日のカード", routes["routes"])

    def test_migrate_post_settings_keeps_stops(self):
        self.make_workspace_hub()
        vault = self.root / "Vault"
        vault.mkdir()
        options = ("--yes", "--obsidian-vault", str(vault))
        self.invoke(*options)
        obsidian = self.hub / ".goalie/obsidian.json"
        policy = self.hub / "policy.json"
        config = system_setup.read_object(obsidian)
        config["events"] = retired = {"intake": False, "max_drafts_per_day": 3}
        obsidian.write_text(json.dumps(config), encoding="utf-8")
        data = system_setup.read_object(policy)
        data.setdefault("discovery", {}).setdefault("collectors", {})["info_intake"] = {"enabled": False}
        policy.write_text(json.dumps(data), encoding="utf-8")
        issues = [x for x in system_setup.inspect_legacy(self.hub) if x.impact.startswith("旧設定 ")]
        self.assertEqual({x.path for x in issues}, {policy})
        self.assertFalse(any(x.selectable for x in issues))
        for _ in range(2):
            self.assertIn("振り分け依頼が再開", self.invoke(*options))
            collectors = system_setup.read_object(policy)["discovery"]["collectors"]
            self.assertEqual(collectors, {"posts": {"enabled": False, "harvest": True}})
            self.assertEqual(system_setup.read_object(obsidian)["events"], retired)   # 廃止した設定は移しも消しもしない

    def test_post_proposals_are_configured_and_switched(self):
        self.install_files("--root-dir", self.root)
        policy = self.make_workspace_hub()
        vault = self.root / "Vault"
        vault.mkdir()
        aggregated = self.root / "aggregated"
        aggregated.mkdir()
        options = ("--obsidian-vault", str(vault), "--post-proposals", "on", "--posts-public", str(aggregated))
        before = self.snapshot()
        output = self.invoke("--check", *options)
        self.assertIn("投稿を自動で提案にします", output)
        self.assertIn("discovery.collectors.posts.harvest を true にします", output)
        self.assertIn("投稿が提案になる経路", output)
        self.assertEqual(self.snapshot(), before)
        output = self.invoke("--yes", *options)
        self.assertIn("Teams・メールの読み込み（済）", output)
        self.assertEqual(self.proposal_files(), ({"enabled": True, "harvest": True}, {}, system_setup.TRIAGE_DEFAULTS))
        self.assertIs(system_setup.read_object(policy)["discovery"]["enabled"], True)
        obsidian = self.hub / ".goalie/obsidian.json"
        self.assertNotIn("events", system_setup.read_object(obsidian))
        self.assertIsNot(system_setup.read_object(self.hub / system_setup.GOALIE_CONFIG)["today_pilot"].get("copilot_dispatch"), True)
        self.assertEqual(json.loads(self.state.read_text(encoding="utf-8"))["settings"]["post_proposals"], "on")

        # ウィザードの設定のまま、投稿は台帳に入る。ノートと一覧は作らない。
        goalie = WIZARD.with_name("goalie.py")
        fixtures.post_file(aggregated, "teams/general/m1.md", id="m1", title="見積りの件", due_at=dt.date.today().isoformat(),
                           posted_at=dt.datetime.now(dt.timezone.utc).isoformat(), body="返事をください")
        for _ in range(2):
            subprocess.run([sys.executable, "-B", str(goalie), "vault", "sync", "--dir", str(self.hub), "--settle-sec", "0"],
                           check=True, capture_output=True, encoding="utf-8")
        ledger = json.loads(system_setup.layout.place(self.hub, "events.json").read_text(encoding="utf-8"))
        self.assertEqual([e["direction"] for e in ledger["events"].values()], ["予定に入れる"])
        self.assertEqual([p for p in (vault / "agent/events").rglob("*") if p.is_file()], [])
        self.assertFalse((vault / "agent/events.base").exists())

        # 再実行は前回の選択を使い、何も変えない（二度目も同じ）。
        files = (policy, self.hub / system_setup.GOALIE_CONFIG, obsidian)
        kept = [path.read_bytes() for path in files]
        for _ in range(2):
            self.assertIn("Teams・メールの読み込み（済）", self.invoke("--yes", "--obsidian-vault", str(vault)))
            self.assertEqual([path.read_bytes() for path in files], kept)
        drift = [sys.executable, "-B", str(goalie), "system", "drift", "--dir", str(self.hub)]
        self.assertNotIn("投稿の提案", subprocess.run(drift, capture_output=True, encoding="utf-8").stdout)

        # 「しない」は候補収集だけを止め、振り分けと「今日」のカードは残す。
        output = self.invoke("--yes", "--obsidian-vault", str(vault), "--post-proposals", "off")
        self.assertIn("投稿を自動で提案にしません", output)
        self.assertEqual(self.proposal_files(), ({"enabled": True, "harvest": False}, {}, system_setup.TRIAGE_DEFAULTS))

        # drift で差を知らせ、再実行で前回の明示OFFに戻す。
        data = system_setup.read_object(policy)
        data["discovery"]["collectors"]["posts"]["harvest"] = True
        policy.write_text(json.dumps(data), encoding="utf-8")
        output = subprocess.run(drift, capture_output=True, encoding="utf-8").stdout
        self.assertIn(f"手編集 投稿の提案 ({policy})", output)
        self.invoke("--yes", "--obsidian-vault", str(vault))
        self.assertIs(self.proposal_files()[0]["harvest"], False)
        archive = self.root / "settings.zip"
        output = subprocess.run([sys.executable, "-B", str(goalie), "system", "backup", "--dir", str(self.hub),
                                 "--output", str(archive)], capture_output=True, encoding="utf-8").stdout
        self.assertIn(f"控え Obsidian の接続設定 ({obsidian})", output)

    def test_post_proposals_default_on_and_saved_off(self):
        policy = self.make_workspace_hub()
        options = ("--sync-dir", str(self.sync))
        output = self.invoke("--yes", *options)
        self.assertIn("既定ON", output)
        self.assertEqual(self.proposal_files(), ({"enabled": True, "harvest": True}, {}, system_setup.TRIAGE_DEFAULTS))
        path = self.hub / system_setup.GOALIE_CONFIG
        config = system_setup.read_object(path)
        config.setdefault("posts", {})["allow_private_copilot"] = False
        config["today_pilot"].update(private_vault=False, copilot_dispatch=False)
        path.write_text(json.dumps(config), encoding="utf-8")
        for old in (None, "off", "on", None):
            state = system_setup.read_object(self.state)
            self.assertNotIn("post_proposals", state["settings"])
            if old:
                state["settings"]["events"] = old
            else:
                self.assertNotIn("events", state["settings"])
            self.state.write_text(json.dumps(state), encoding="utf-8")
            data = system_setup.read_object(policy)
            data["discovery"]["collectors"]["posts"].update(harvest=False, allow_private=False)
            policy.write_text(json.dumps(data), encoding="utf-8")
            _, screen, _ = self.converse([""], *options)
            expected = old == "on"
            label = "既定ONです" if expected else " harvest: false のためOFFを維持します"
            self.assertIn("  ! 投稿の自動提案は" + label, screen)
            self.assertIn("  投稿の自動提案は" + label, screen)
            self.assertEqual(self.proposal_files()[0], {"enabled": True, "harvest": expected, "allow_private": False})
            saved = system_setup.read_object(path)
            self.assertIs(saved["posts"]["allow_private_copilot"], False)
            self.assertEqual(saved["today_pilot"], config["today_pilot"])
        self.invoke("--yes", "--post-proposals", "off", *options)
        self.invoke("--yes", *options)
        self.assertIs(self.proposal_files()[0]["harvest"], False)

    def test_off_limits_new_discovery_to_post_verification(self):
        import discovery

        wizard = self.make_wizard("--root-dir", self.root, "--hub", self.hub, "--post-proposals", "off")
        wizard.post_proposals = "off"
        other = {"enabled": True, "paths": ["notes"]}
        policy = {"discovery": {"collectors": {"knowledge": other}}}
        planned = wizard.policy_with_choice(policy)
        parsed = discovery.parse_policy(planned, self.hub)
        self.assertTrue(parsed["enabled"])
        self.assertEqual([k for k, v in parsed["collectors"].items() if v["enabled"]], ["posts"])
        self.assertFalse(parsed["collectors"]["posts"]["harvest"])
        self.assertEqual(planned["discovery"]["collectors"]["knowledge"]["paths"], ["notes"])
        policy["discovery"]["enabled"] = True
        self.assertEqual(wizard.policy_with_choice(policy)["discovery"]["collectors"]["knowledge"], other)
        self.assertTrue(other["enabled"])

    def test_choice_never_resumes_an_explicit_stop(self):
        policy = self.make_workspace_hub()
        vault = self.root / "Vault"
        vault.mkdir()
        options = ("--yes", "--obsidian-vault", str(vault))
        self.invoke(*options, "--post-proposals", "off")
        config_path = self.hub / system_setup.GOALIE_CONFIG
        config = system_setup.read_object(config_path)
        config["event_triage"] = {"enabled": False, "watch_keywords": ["障害"]}
        config_path.write_text(json.dumps(config), encoding="utf-8")
        data = system_setup.read_object(policy)
        data["discovery"]["enabled"] = False
        policy.write_text(json.dumps(data), encoding="utf-8")
        for choice in ("on", "off"):
            with self.subTest(choice):
                output = self.invoke(*options, "--post-proposals", choice)
                self.assertIn("停止", output)
                collector, _, triage = self.proposal_files()
                self.assertIs(collector["harvest"], choice == "on")
                self.assertEqual(triage, {"enabled": False, "watch_keywords": ["障害"]})
                self.assertIs(system_setup.read_object(policy)["discovery"]["enabled"], False)

    def test_choice_does_not_touch_delivery_permission(self):
        self.make_workspace_hub()
        vault = self.root / "Vault"
        vault.mkdir()
        options = ("--yes", "--obsidian-vault", str(vault))
        self.invoke(*options)
        path = self.hub / system_setup.GOALIE_CONFIG
        for allowed in (False, True):
            config = system_setup.read_object(path)
            config["today_pilot"]["copilot_dispatch"] = allowed
            path.write_text(json.dumps(config), encoding="utf-8")
            today = config["today_pilot"]
            for choice in ("on", "off"):
                with self.subTest(allowed=allowed, choice=choice):
                    self.invoke(*options, "--post-proposals", choice)
                    self.assertEqual(system_setup.read_object(path)["today_pilot"], today)

    def test_a_vault_is_required(self):
        system_setup.obsidian_settings_path(self.home).unlink()
        self.install_files("--root-dir", self.root)
        self.baseline = self.files()
        result = self.run_wizard(check=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn("Obsidian の vault が必要です", result.stderr)
        self.assertEqual(self.snapshot(), {})
        # 確認画面では、vault を選ぶまで Enter で進まない。
        code, screen, wizard = self.converse([""] + edit("obsidian", str(self.vault)) + [""], "--sync-dir", str(self.sync))
        self.assertEqual(code, 0)
        self.assertIn("4. Obsidian: 未選択（選んでください）", screen)
        self.assertIn("Obsidian の vault を 4「Obsidian」の1 で選んでください", screen)
        self.assertNotIn("0. 使わない", screen)
        self.assertEqual(wizard.vault, self.vault)
        settings = json.loads(self.state.read_text(encoding="utf-8"))["settings"]
        self.assertEqual(settings["obsidian"], str(self.vault))


    def test_hub_becomes_a_workspace_by_default_and_keeps_its_policy(self):
        self.hub.mkdir()
        (self.hub / "policy.json").write_text(json.dumps({"custom": 1}), encoding="utf-8")
        output = self.invoke("--post-proposals", "off")
        self.assertIn("ハブをワークスペースにしました", output)
        self.assertTrue(system_setup.is_workspace(self.hub))
        self.assertEqual(json.loads((self.hub / "policy.json").read_text(encoding="utf-8")),
                         {"custom": 1, "tools": {"allow": ["create_session"], "mode": "assist"},
                          "discovery": {"enabled": True,
                                        "collectors": {"posts": {"enabled": True, "harvest": False},
                                                       "goalie": {"enabled": False}, "plans": {"enabled": False},
                                                       "skill_feedback": {"enabled": False}}}})
        config = json.loads((self.hub / system_setup.GOALIE_CONFIG).read_text(encoding="utf-8"))
        self.assertEqual(config["harvest"], {})
        self.assertFalse(self.harvest.exists())
        self.assertNotIn("ハブをワークスペースにしました", self.invoke("--post-proposals", "off"))


    def test_hub_with_an_unreadable_goal_state_is_not_converted(self):
        self.hub.mkdir()
        (self.hub / "state.json").write_text("壊れた", encoding="utf-8")
        code, screen, _ = self.converse([""], "--sync-dir", str(self.sync))
        self.assertEqual(code, 0)
        self.assertNotIn("ハブの種類", screen)
        self.assertIn("読めない目標の state.json があるため、ワークスペースにできません", screen)
        self.assertFalse(system_setup.is_workspace(self.hub))
        self.assertFalse(self.harvest.exists())

    def test_choice_works_without_a_hub_policy(self):
        self.make_workspace_hub().unlink()
        vault = self.root / "Vault"
        vault.mkdir()
        output = self.invoke("--yes", "--obsidian-vault", str(vault), "--post-proposals", "on", check=False)
        self.assertIn("Teams・メールの読み込み", output)
        self.assertIn("作成後に再実行してください", output)
        self.assertEqual(system_setup.read_object(self.state)["settings"]["post_proposals"], "on")
        self.assertNotIn("events", system_setup.read_object(self.hub / ".goalie/obsidian.json"))

    def test_confirm_screen_asks_post_proposals(self):
        self.make_workspace_hub()
        vault = self.root / "Vault"
        vault.mkdir()
        options = ("--obsidian-vault", str(vault), "--sync-dir", str(self.sync))
        code, screen, _ = self.converse(["6", "1", "2", "1", "0", "", ""], *options)
        self.assertEqual(code, 0)
        self.assertIn("6. 投稿の提案と今日", screen)
        self.assertIn("1. 投稿を自動で提案にする: する（既定ON）", screen)
        self.assertIn("1 か 0 を入力してください", screen)
        self.assertIn("1. 投稿を自動で提案にする: しない（振り分けと今日のカードは使う）（変更）", screen)
        self.assertIs(self.proposal_files()[0]["harvest"], False)
        _, screen, _ = self.converse(edit("post_proposals", "1") + [""], *options)
        self.assertIn("1. 投稿を自動で提案にする: しない（振り分けと今日のカードは使う）（前回）", screen)
        self.assertEqual(self.proposal_files()[0], {"enabled": True, "harvest": True})

    def write_obsidian_settings(self, vaults):
        settings = system_setup.obsidian_settings_path(self.home)
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(json.dumps({"vaults": vaults}), encoding="utf-8")
        return settings

    def test_detects_multiple_obsidian_vaults_and_defaults_to_open(self):
        self.install_files("--root-dir", self.root)
        (self.home / ".kiro").mkdir()
        first, opened = self.root / "First", self.root / "Open Vault"
        first.mkdir()
        opened.mkdir()
        settings = self.write_obsidian_settings({
            "first": {"path": str(first)},
            "missing": {"path": str(self.root / "missing"), "open": True},
            "opened": {"path": str(opened), "open": True},
        })
        self.assertEqual(system_setup.detect_obsidian_vaults(settings), [(first, False), (opened, True)])
        for mode in ("--check",):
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
        self.assertEqual({p.name for p in (opened / "llm-wiki").iterdir()}, set(system_setup.WIKI_DIRS) | {".gitignore", "private"})
        self.assertTrue((opened / "llm-wiki/private/persona").is_dir())
        self.assertFalse((opened / ".gitignore").exists())
        self.assertFalse((opened / "llm-wiki/memory/.gitignore").exists())
        self.assertEqual((opened / "llm-wiki/.gitignore").read_text().splitlines()[1:], ["/private/"])
        self.assertFalse((self.root / "knowledge/persona").exists())
        for agent in (".copilot", ".kiro"):
            agent_home = self.home / agent
            configs = json.loads((agent_home / "skill-registry.json").read_text(encoding="utf-8"))["skill_configs"]
            self.assertEqual(configs["obsidian-use"], {
                "vault": str(opened), "vault_name": opened.name, "wiki_dir": "llm-wiki",
            })
            self.assertEqual(configs["ltm-use"], {"backend": "obsidian"})
            self.assertEqual(configs["wiki-use"], {"backend": "obsidian"})
            self.assertEqual(configs["persona-use"], {"backend": "obsidian",
                "persona_home": str(opened / "llm-wiki/private/persona")})
            self.assertTrue((agent_home / "skills/obsidian-use/scripts/vault.py").is_file())

    def test_obsidian_preserves_folder_backend_and_existing_vault_settings(self):
        (self.home / ".kiro").mkdir()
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


    def test_missing_or_unreadable_obsidian_settings_ask_for_a_vault(self):
        settings = system_setup.obsidian_settings_path(self.home)
        for content in (None, b"\xffbroken"):
            with self.subTest(content=content):
                if content is None:
                    settings.unlink()
                else:
                    settings.write_bytes(content)
                code, screen, _ = self.converse(["q"])
                self.assertEqual(code, 130)
                self.assertIn("4. Obsidian: 未選択（選んでください）", screen)

    def test_obsidian_choice_is_kept_for_the_next_run(self):
        vault = self.root / "Vault"
        vault.mkdir()
        self.write_obsidian_settings({"default": {"path": str(self.vault), "open": True},
                                      "vault": {"path": str(vault)}})
        _, screen, _ = self.converse(edit("obsidian", "2") + [""])
        self.assertIn(f"4. Obsidian: {self.vault.as_posix()}", screen)
        self.assertIn(f"4. Obsidian: {vault.as_posix()}", screen)
        self.assertTrue((vault / "llm-wiki").is_dir())
        self.invoke()
        registry = json.loads((self.home / ".copilot/skill-registry.json").read_text(encoding="utf-8"))
        self.assertEqual(registry["skill_configs"]["obsidian-use"]["vault"], str(vault))
        self.assertFalse((self.vault / "llm-wiki").exists())

    def test_wizard_needs_a_terminal(self):
        self.install_files("--root-dir", self.root)
        self.baseline = self.files()
        result = subprocess.run(
            [sys.executable, "-B", str(WIZARD_CLI), "--root-dir", str(self.root), "--hub", str(self.hub)],
            capture_output=True, encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("端末で起動してください", result.stderr)
        self.assertEqual(self.snapshot(), {})

    def test_curate_defaults_on_and_preserves_explicit_off_on_replay(self):
        self.invoke("--yes")
        path = self.hub / system_setup.GOALIE_CONFIG
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertNotIn("knowledge_curate", data)
        report = self.report.read_text(encoding="utf-8")
        self.assertIn("ナレッジの整理は既定で有効", report)
        self.assertIn("共有境界の監査と回答処理は 15 分ごと", report)
        self.assertIn("無効にしても共有の撤回・監査は続きます", report)
        data["knowledge_curate"] = {"enabled": False, "max_pages": 8}
        path.write_text(json.dumps(data), encoding="utf-8")
        self.invoke("--yes")
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(saved["knowledge_curate"], data["knowledge_curate"])
        self.assertIn("ナレッジの整理は設定で無効", self.report.with_name("setup-report.md.new").read_text(encoding="utf-8"))

    def test_knowledge_keeps_legacy_wiki_and_obsidian_backend(self):
        self.invoke("--yes")
        registry = self.home / ".copilot/skill-registry.json"
        data = json.loads(registry.read_text(encoding="utf-8"))
        configs = data["skill_configs"]
        configs["wiki-use"] = {"wiki_root": str(self.root / "existing-wiki")}
        configs["ltm-use"] = {"backend": "obsidian"}
        configs["obsidian-use"] = {"vault": str(self.vault), "vault_name": "手で付けた名前", "wiki_dir": "llm-wiki"}
        registry.write_text(json.dumps(data), encoding="utf-8")
        self.invoke("--yes")
        self.assertEqual(json.loads(registry.read_text(encoding="utf-8")), data)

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

    def test_dummy_request_uses_default_hub_target(self):
        self.sync.mkdir()
        self.invoke("--root", str(self.root), "--sync-dir", str(self.sync), "--test-request")
        request = system_setup.read_object(self.sync / "inbox/setup-wizard-test.json")
        self.assertEqual(request["target"], "hub")

    def test_dummy_request_skips_relative_result_target(self):
        # 同名の手動設定を上書きしない。絶対パスでない宛先には投入しない。
        self.box.mkdir(parents=True)
        self.targets.write_text(json.dumps({"targets": {
            "hub": {"dir": ".", "mode": "result"},
        }}), encoding="utf-8")
        self.sync.mkdir()
        output = self.invoke("--sync-dir", str(self.sync), "--test-request")
        self.assertFalse((self.sync / "inbox/setup-wizard-test.json").exists())
        self.assertIn("ダミー依頼は投入しませんでした", output)

    def test_interactive_optional_workspace_and_dummy_request(self):
        (self.home / ".kiro").mkdir()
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
        options = ("--root", str(self.root), "--sync-dir", str(self.sync), "--post-proposals", "off")
        self.sync.mkdir()
        self.converse(edit("routines", str(routines)) + [""], *options, "--test-request")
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
        self.assertEqual(payload["target"], "hub")
        original_hub_policy["discovery"]["routine_dir"] = str(routines)
        original_hub_policy["discovery"]["collectors"] = {"posts": {"enabled": True, "harvest": False}}
        self.assertEqual(json.loads(hub_policy.read_text(encoding="utf-8")),
                         {**original_hub_policy, "tools": {"allow": ["create_session"], "mode": "assist"}})
        del original_hub_policy["discovery"]["routine_dir"]
        hub_policy.write_text(json.dumps(original_hub_policy), encoding="utf-8")
        before = self.snapshot()
        for mode in ("--check",):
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
        self.install_files("--root-dir", self.root)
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

        for mode in ("--check", "--yes"):
            with self.subTest(mode=mode):
                output = self.invoke(mode)
                self.assertIn("業務係へのリンク (discovery.routine_dir) は未設定", output)
                self.assertNotIn("業務係・Discovery（済）", output)
                self.assertFalse((self.hub / "policy.json").exists())
        self.assertNotIn("routines", json.loads(self.state.read_text(encoding="utf-8"))["completed"])

    def test_session_tool_is_allowed_by_default_and_keeps_other_policy(self):
        policy = self.hub / "policy.json"

        def saved():
            return json.loads(policy.read_text(encoding="utf-8"))

        def put(data):
            policy.write_text(json.dumps(data), encoding="utf-8")

        self.run_wizard()
        self.assertEqual(saved()["tools"]["allow"], ["create_session"])
        before = saved()
        self.run_wizard()   # 2 回目も重ねて足さない
        self.assertEqual(saved(), before)
        # 書いた後に人が外したら、戻さない
        put({**before, "tools": {"shell": "allowlist", "allow": ["my_tool"], "deny": ["x"]}})
        self.run_wizard()
        self.assertEqual(saved()["tools"], {"shell": "allowlist", "allow": ["my_tool"], "deny": ["x"]})
        self.run_wizard("--session-tool", "on")
        self.assertEqual(saved()["tools"], {"shell": "allowlist", "allow": ["my_tool", "create_session"], "deny": ["x"]})
        self.run_wizard("--session-tool", "off")
        self.assertEqual(saved()["tools"], {"shell": "allowlist", "allow": ["my_tool"], "deny": ["x"]})

    def test_session_tool_existing_hub_check_deny_and_broken_policy(self):
        self.run_wizard("--session-tool", "off")
        policy = self.hub / "policy.json"
        state = json.loads(self.state.read_text(encoding="utf-8"))
        del state["settings"]["session_tool"]   # この設定が無かった版のハブ
        self.state.write_text(json.dumps(state), encoding="utf-8")
        before = policy.read_bytes()
        self.assertIn("tools.allow に create_session を足します", self.invoke("--check", check=False))
        self.assertEqual(policy.read_bytes(), before)
        # 無人の更新では、人が選ぶまで許可を足さない
        wizard = system_setup.Wizard(system_setup.Options(yes=True, root_dir=str(self.root), hub=str(self.hub),
                                                         pin_source=False))
        with redirect_stdout(io.StringIO()):
            wizard.resolve_settings()
            self.assertEqual(wizard.session_tool_setup(), "済")
        self.assertEqual(policy.read_bytes(), before)
        policy.write_text(json.dumps({"tools": {"deny": ["create_session"]}}), encoding="utf-8")
        output = self.invoke(check=False)
        self.assertIn("deny から外します", output)
        self.assertEqual(json.loads(policy.read_text(encoding="utf-8"))["tools"]["deny"], ["create_session"])
        policy.write_text(json.dumps({"tools": {"allow": "create_session"}}), encoding="utf-8")
        self.assertIn("tools.allow はツール名の配列", self.invoke("--session-tool", "on", check=False))
        self.assertEqual(json.loads(policy.read_text(encoding="utf-8"))["tools"], {"allow": "create_session"})

    def test_session_tool_can_be_declined_on_the_confirmation_screen(self):
        code, screen, _ = self.converse(edit("session_tool", "0") + [""], "--sync-dir", str(self.sync))
        self.assertEqual(code, 0)
        self.assertIn("作業セッションの作成: 許可する（既定）", screen)
        self.assertIn("作業セッションの作成: 許可しない（変更）", screen)
        policy = json.loads((self.hub / "policy.json").read_text(encoding="utf-8"))
        self.assertNotIn("create_session", policy.get("tools", {}).get("allow", []))

    def test_hook_mode_defaults_to_assist_and_keeps_later_edits(self):
        policy = self.hub / "policy.json"

        def tools():
            return json.loads(policy.read_text(encoding="utf-8"))["tools"]

        self.run_wizard()
        self.assertEqual(tools()["mode"], "assist")
        self.run_wizard("--hook-mode", "strict")
        self.assertEqual(tools(), {"allow": ["create_session"], "mode": "strict"})
        self.run_wizard()
        self.assertEqual(tools()["mode"], "strict")
        policy.write_text(json.dumps({"tools": {"allow": ["create_session"], "confirm": ["x"]}}), encoding="utf-8")
        self.run_wizard()   # 人が消したら戻さない
        self.assertNotIn("mode", tools())
        self.run_wizard("--hook-mode", "assist")
        self.assertEqual(tools(), {"allow": ["create_session"], "confirm": ["x"], "mode": "assist"})

    def test_hook_mode_is_not_loosened_by_the_unattended_update(self):
        self.run_wizard("--hook-mode", "strict")
        policy = self.hub / "policy.json"
        policy.write_text(json.dumps({"tools": {"allow": ["create_session"]}}), encoding="utf-8")
        state = json.loads(self.state.read_text(encoding="utf-8"))
        del state["settings"]["hook_mode"]
        self.state.write_text(json.dumps(state), encoding="utf-8")
        before = policy.read_bytes()
        self.assertIn("フックの扱いを「補助」にします", self.invoke("--check", check=False))
        wizard = system_setup.Wizard(system_setup.Options(yes=True, root_dir=str(self.root), hub=str(self.hub),
                                                         pin_source=False))
        with redirect_stdout(io.StringIO()):
            wizard.resolve_settings()
            self.assertEqual(wizard.hook_mode_setup(), "済")
        self.assertEqual(policy.read_bytes(), before)

    def test_hook_mode_can_be_changed_on_the_confirmation_screen(self):
        code, screen, _ = self.converse(edit("hook_mode", "0") + [""], "--sync-dir", str(self.sync))
        self.assertEqual(code, 0)
        self.assertIn("フックの扱い: 補助（既定）", screen)
        self.assertIn("フックの扱い: 厳格（変更）", screen)
        self.assertEqual(json.loads((self.hub / "policy.json").read_text(encoding="utf-8"))["tools"].get("mode", "strict"), "strict")

    def test_wizard_takes_no_options(self):
        error = io.StringIO()
        with patch.object(system_setup.Wizard, "run", side_effect=AssertionError("動いてはいけない")), \
                patch.object(sys, "stderr", error):
            self.assertEqual(system_setup.main(["--stay", "0"]), 2)
        self.assertIn("オプションを取りません", error.getvalue())
        # 端末でなければ、何も聞かずに終える。
        error = io.StringIO()
        with patch.object(sys, "stdin", SimpleNamespace(isatty=lambda: False)), patch.object(sys, "stderr", error), \
                patch.object(system_setup.Wizard, "run", autospec=True, return_value=0) as run:
            self.assertEqual(system_setup.main([]), 2)
        run.assert_not_called()
        self.assertIn("端末で起動してください", error.getvalue())

    def start_with(self, answers, *options):
        screen = io.StringIO()
        with patch.object(sys, "stdin", SimpleNamespace(isatty=lambda: True)), redirect_stdout(screen), \
                patch("builtins.input", side_effect=answers) as prompt, \
                patch.object(system_setup.Wizard, "run", autospec=True, return_value=0) as run:
            code = system_setup.start(wizard_options.parse(options))
        self.assertEqual(prompt.call_count, len(answers))
        return code, screen.getvalue(), run

    def test_start_menu_chooses_what_to_do(self):
        code, screen, run = self.start_with([""])
        self.assertEqual(code, 0)
        self.assertIn("1. 設定する", screen)
        self.assertFalse(run.call_args.args[0].read_only)
        self.assertIn("2. 設定で変わる内容を見る（変更なし）", screen)
        _, screen, run = self.start_with(["9", "2"])
        self.assertIn(f"1 から {len(system_setup.MODES)} の番号", screen)
        self.assertTrue(run.call_args.args[0].args.check)
        code, screen, run = self.start_with(["q"])
        self.assertEqual(code, 130)
        run.assert_not_called()

    def test_start_menu_restores_into_the_chosen_hub(self):
        archive = self.root / "控え.zip"
        with patch("personal_ops.restore_backup", return_value=0) as restore:
            code, _, run = self.start_with(["3", f'"{archive}"', str(self.hub)])
        self.assertEqual(code, 0)
        run.assert_not_called()
        self.assertEqual(restore.call_args.args, (archive, self.hub))
        self.assertIsNotNone(restore.call_args.kwargs["confirm"])
        self.assertFalse(restore.call_args.kwargs["dry_run"])
        with patch("personal_ops.restore_backup", return_value=0) as restore:
            self.assertEqual(self.start_with(["3", ""])[0], 2)
        restore.assert_not_called()

    def test_screen_rows_replace_the_former_options(self):
        self.sync.mkdir()
        roots = [self.root / "projects", self.root / "extra"]
        private = self.root / "aggregated-private"
        number = {key: edit(key)[1] for key in system_setup.FIELDS}
        answers = (edit("posts_private", str(private)) + edit("artifacts", str(self.root / "成果物"))
                   + edit("roots", " ; ".join(map(str, roots))) + edit("stay", "50") + edit("wiki_dir", "../外")
                   + edit("wiki_dir", "notes/wiki") + edit("test_request") + [""])
        screen = io.StringIO()
        with patch.object(sys, "stdin", SimpleNamespace(isatty=lambda: True)), redirect_stdout(screen), \
                patch("builtins.input", side_effect=answers) as prompt:
            wizard = self.make_wizard("--root-dir", self.root, "--hub", self.hub, "--sync-dir", self.sync)
            self.assertTrue(wizard.confirm_settings())
        prompts = "\n".join(call.args[0] for call in prompt.call_args_list)
        self.assertEqual(wizard.artifacts, self.root / "成果物")
        self.assertEqual(wizard.requested_roots, [str(root) for root in roots])
        launcher = "change-watch.pyz" if os.name == "nt" else "change-watch"
        self.assertEqual(wizard.change_watch, self.root / "tools/change-watch" / launcher)
        self.assertEqual(wizard.goalie_path, self.root / "tools/goalie/goalie.py")
        self.assertEqual((wizard.stay, wizard.wiki_dir, wizard.test_request), (50, "notes/wiki", True))
        self.assertEqual(wizard.posts_places["posts_private"], [private])
        output = screen.getvalue()
        stay, test_request = number["stay"], number["test_request"]
        self.assertIn(f"{stay}. Copilotの待ち時間: 待たない（15 分間隔で起動する場合）（既定）", output)
        self.assertIn(f"{stay}. Copilotの待ち時間: 50 分まで待つ（1 時間間隔で起動する場合）（変更）", output)
        self.assertIn(f"{test_request}. 試しの依頼を1件置く: 置く", output)
        for removed in ("Teams 会議 JSON", "原文を写すチャンネル", "生データの退避", "Teams の生データ"):
            self.assertNotIn(removed, output)
        self.assertNotIn("ハブの種類", output)
        self.assertIn("vault 内の相対フォルダ", output)
        self.assertIn("Enter: この内容で設定", prompts)
        self.assertFalse((self.root / "成果物").exists())

    def test_read_only_modes_use_the_same_screen(self):
        screen = io.StringIO()
        with patch.object(sys, "stdin", SimpleNamespace(isatty=lambda: True)), redirect_stdout(screen), \
                patch("builtins.input", side_effect=edit("test_request") + [""]) as prompt:
            wizard = self.make_wizard("--check", "--root-dir", self.root, "--hub", self.hub)
            self.assertTrue(wizard.confirm_settings())
        self.assertIn("Enter: この内容で確認", prompt.call_args.args[0])
        self.assertIn("先に 2「Teamsとの受け渡し」の1 で同期先を選んでください", screen.getvalue())
        self.assertFalse(wizard.test_request)

    def test_default_waits_nothing_and_the_hub_is_remembered(self):
        self.invoke("--yes")
        settings = json.loads(self.state.read_text(encoding="utf-8"))["settings"]
        self.assertEqual(settings["copilot_stay"], 0)
        self.assertNotIn("--stay", self.prompt.read_text(encoding="utf-8"))
        remembered = json.loads((self.home / system_setup.LAST_HUB_FILE).read_text(encoding="utf-8"))
        self.assertEqual(remembered["hub"], str(self.hub))
        with patch.object(system_setup, "recommended_root", return_value=self.root / "default"), \
                patch.object(sys, "stdin", SimpleNamespace(isatty=lambda: False)):
            wizard = self.make_wizard()
            wizard.resolve_settings()
        self.assertEqual((wizard.hub, wizard.sources["hub"]), (self.hub, "前回"))
        self.assertEqual(wizard.root, self.root)
        self.assertEqual(wizard.stay, 0)

    def seed_old_event_names(self, vault, *, events_on=True, private_note=False):
        """現行の出来事の置き場所を、移行前の feed 名に戻す。"""
        import layout
        obsidian = layout.place(self.hub, "obsidian.json")
        data = json.loads(obsidian.read_text(encoding="utf-8"))
        section = data.pop("events", {"events": events_on})
        if isinstance(section, dict):
            section["events"] = events_on
        data["feed"] = section
        data["vault"] = str(vault)
        obsidian.write_text(json.dumps(data), encoding="utf-8")
        config_path = self.hub / system_setup.GOALIE_CONFIG
        config = json.loads(config_path.read_text(encoding="utf-8"))
        if "event_triage" in config:
            config["feed_triage"] = config.pop("event_triage")
        schedule = config.get("schedule")
        if isinstance(schedule, dict) and "event_triage" in schedule:
            schedule["feed_triage"] = schedule.pop("event_triage")
        config_path.write_text(json.dumps(config), encoding="utf-8")
        work = self.hub / ".goalie"
        for old, new in (("feed-events.json", "events.json"), ("feed-recurrence.json", "event-recurrence.json"),
                         ("feed-triage.json", "event-triage.json"), ("feed-cards.json", "event-cards.json"),
                         ("feed", "events"), ("feed-inbox", "event-inbox")):
            for folder in (work, work / "ledger", work / "queue"):
                current = folder / new
                if current.exists():
                    current.rename(folder / old)
        base = vault / "agent"
        if (base / "events").exists():
            (base / "events").rename(base / "feed")
        # 一覧の定義はもう配らないので、以前のハブに残っている分を、同梱のひな型から用意する。
        if (base / "events.base").exists():
            (base / "events.base").rename(base / "feed.base")
        assets = Path(system_setup.__file__).parent / "setup_assets/obsidian-agent"
        (base / "feed.base").write_bytes((assets / "events.base").read_bytes())
        if private_note:
            note = base / "feed" / "private.md"
            note.parent.mkdir(parents=True, exist_ok=True)
            note.write_text("---\nnote_type: goalie-feed\nfeed_id: e1\nvisibility: private\n---\n秘密\n", encoding="utf-8")
            (vault / ".gitignore").write_text("agent/feed/\n", encoding="utf-8")
        return obsidian

    def test_setup_migrates_old_feed_names(self):
        self.make_workspace_hub()
        vault = self.root / "Vault"
        vault.mkdir()
        options = ("--yes", "--obsidian-vault", str(vault))
        self.invoke(*options)
        sources_before = json.loads((self.hub / system_setup.GOALIE_CONFIG).read_text(encoding="utf-8")).get("posts", {}).get("sources")
        self.seed_old_event_names(vault, events_on=True)
        before = self.snapshot()
        self.invoke("--check", *options)
        self.assertEqual(self.snapshot(), before)
        self.invoke(*options)
        obsidian = json.loads((self.hub / ".goalie/obsidian.json").read_text(encoding="utf-8"))
        self.assertNotIn("feed", obsidian)
        self.assertIs(obsidian["events"]["events"], True)
        config = json.loads((self.hub / system_setup.GOALIE_CONFIG).read_text(encoding="utf-8"))
        self.assertNotIn("feed_triage", config)
        self.assertNotIn("feed_triage", config.get("schedule", {}))
        self.assertEqual(config.get("posts", {}).get("sources"), sources_before)
        self.assertTrue((vault / "agent/events").is_dir())
        self.assertFalse((vault / "agent/feed").exists())
        self.assertTrue((vault / "agent/events.base").is_file())
        self.assertFalse((self.hub / ".goalie/feed-events.json").exists())

    def test_setup_keeps_stop_when_old_and_new_event_keys_both_exist(self):
        self.make_workspace_hub()
        vault = self.root / "Vault"
        vault.mkdir()
        options = ("--yes", "--obsidian-vault", str(vault))
        self.invoke(*options)
        config_path = self.hub / system_setup.GOALIE_CONFIG
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config.setdefault("posts", {})["sources"] = {"teams": "private"}
        config["feed_triage"] = {"enabled": False}
        config["event_triage"] = {"enabled": True}
        config.setdefault("schedule", {})["feed_triage"] = {"at": ["07:00"]}
        config["schedule"]["event_triage"] = {"at": ["08:00"]}
        config_path.write_text(json.dumps(config), encoding="utf-8")
        obsidian = self.hub / ".goalie/obsidian.json"
        data = json.loads(obsidian.read_text(encoding="utf-8"))
        data["feed"] = {"events": False}
        data["events"] = {"events": True}
        obsidian.write_text(json.dumps(data), encoding="utf-8")
        self.invoke(*options)
        saved = json.loads(obsidian.read_text(encoding="utf-8"))
        self.assertNotIn("feed", saved)
        self.assertIs(saved["events"]["events"], False)
        config = json.loads(config_path.read_text(encoding="utf-8"))
        self.assertNotIn("feed_triage", config)
        self.assertIs(config["event_triage"]["enabled"], False)
        self.assertEqual(config["posts"]["sources"], {"teams": "private"})
        self.assertNotIn("feed_triage", config.get("schedule", {}))

    def test_setup_stops_when_old_and_new_event_files_both_exist(self):
        self.make_workspace_hub()
        vault = self.root / "Vault"
        vault.mkdir()
        options = ("--yes", "--obsidian-vault", str(vault))
        self.invoke(*options)
        ledger = next((path for path in (self.hub / ".goalie/events.json", self.hub / ".goalie/ledger/events.json")
                        if path.exists()), self.hub / ".goalie/events.json")
        ledger.parent.mkdir(parents=True, exist_ok=True)
        ledger.write_text('{"events":{}}', encoding="utf-8")
        old = ledger.with_name("feed-events.json")
        old.write_text('{"events":{"keep":1}}', encoding="utf-8")
        before_new, before_old = ledger.read_text(encoding="utf-8"), old.read_text(encoding="utf-8")
        result = self.run_wizard(*options, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("両方あります", result.stderr)
        self.assertEqual(ledger.read_text(encoding="utf-8"), before_new)
        self.assertEqual(old.read_text(encoding="utf-8"), before_old)
        old.unlink()
        (vault / "agent/feed").mkdir()
        result = self.run_wizard(*options, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("両方あります", result.stderr)
        self.assertTrue((vault / "agent/feed").is_dir())
        self.assertTrue((vault / "agent/events").is_dir())

    def test_setup_rename_keeps_private_isolation_and_git_exclude(self):
        self.make_workspace_hub()
        vault = self.root / "Vault"
        vault.mkdir()
        subprocess.run(["git", "init", "-q", str(vault)], check=True)
        options = ("--yes", "--obsidian-vault", str(vault))
        self.invoke(*options)
        self.seed_old_event_names(vault, private_note=True)
        self.invoke(*options)
        note = vault / "agent/events/private.md"
        self.assertTrue(note.is_file())
        text = note.read_text(encoding="utf-8")
        self.assertIn("visibility: private", text)
        self.assertIn("event_id: e1", text)
        self.assertNotIn("feed_id:", text)
        ignored = subprocess.run(["git", "-C", str(vault), "check-ignore", "-q", "agent/events/private.md"])
        self.assertEqual(ignored.returncode, 0)
        self.assertIn("agent/events/", (vault / ".gitignore").read_text(encoding="utf-8"))
        self.assertFalse((vault / "agent/feed").exists())

    def test_rename_git_exclude_keeps_old_rules_and_respects_folder_boundaries(self):
        self.make_workspace_hub()
        vault = self.root / "Vault"
        vault.mkdir()
        subprocess.run(["git", "init", "-q", str(vault)], check=True)
        options = ("--yes", "--obsidian-vault", str(vault))
        self.invoke(*options)
        self.seed_old_event_names(vault, private_note=True)
        obsidian = self.hub / ".goalie/obsidian.json"
        data = json.loads(obsidian.read_text(encoding="utf-8"))
        data["folder"] = "notes"
        obsidian.write_text(json.dumps(data), encoding="utf-8")
        (vault / "agent").rename(vault / "notes")
        (vault / ".gitignore").write_text(
            "notes/feed/\nnotes/feedback/\nnewsfeed/\nagent/feed/\n", encoding="utf-8")
        (vault / "notes" / ".gitignore").write_text("feed/\nnewsfeed/\n", encoding="utf-8")
        self.invoke(*options)
        ignore = (vault / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("notes/feed/", ignore)
        self.assertIn("notes/events/", ignore)
        self.assertIn("notes/feedback/", ignore)
        self.assertIn("newsfeed/", ignore)
        self.assertNotIn("notes/eventsback/", ignore)
        self.assertNotIn("newsevents/", ignore)
        folder_ignore = (vault / "notes" / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("feed/", folder_ignore)
        self.assertIn("events/", folder_ignore)
        self.assertIn("newsfeed/", folder_ignore)
        ignored = subprocess.run(["git", "-C", str(vault), "check-ignore", "-q", "notes/events/private.md"])
        self.assertEqual(ignored.returncode, 0)

    def test_rename_adds_git_exclude_before_unreadable_note_stops(self):
        self.make_workspace_hub()
        vault = self.root / "Vault"
        vault.mkdir()
        subprocess.run(["git", "init", "-q", str(vault)], check=True)
        options = ("--yes", "--obsidian-vault", str(vault))
        self.invoke(*options)
        self.seed_old_event_names(vault, private_note=True)
        (vault / "agent/feed/broken.md").write_bytes(b"\xff\xfe not utf-8")
        result = self.run_wizard(*options, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue((vault / "agent/feed").is_dir())
        self.assertFalse((vault / "agent/events").exists())
        ignore = (vault / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("agent/feed/", ignore)
        self.assertNotIn("agent/events/", ignore)

    def test_rename_rewrites_custom_folder_paths_quoted_types_and_base(self):
        self.make_workspace_hub()
        vault = self.root / "Vault"
        vault.mkdir()
        options = ("--yes", "--obsidian-vault", str(vault))
        self.invoke(*options)
        self.seed_old_event_names(vault)
        import layout
        obsidian = layout.place(self.hub, "obsidian.json")
        data = json.loads(obsidian.read_text(encoding="utf-8"))
        data["folder"] = "notes"
        obsidian.write_text(json.dumps(data), encoding="utf-8")
        (vault / "agent").rename(vault / "notes")
        note = vault / "notes/feed/quoted.md"
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text('---\nnote_type: "goalie-feed"\nfeed_id: e1\n---\nnote_type: goalie-feed\nfeed_id: keep\n',
                        encoding="utf-8")
        (vault / "notes/feed.base").write_text(
            'filters:\n  - \'note_type == "goalie-feed"\'\n  - \'file.inFolder("notes/feed")\'\n'
            '  - feed_id\n', encoding="utf-8")
        (vault / "notes/today.md").write_text("[[notes/feed/判断不要]] ![[notes/feed.base]]\n", encoding="utf-8")
        ledger = layout.place(self.hub, "events.json")
        ledger.parent.mkdir(parents=True, exist_ok=True)
        if not ledger.exists():
            old = ledger.with_name("feed-events.json")
            ledger = old if old.exists() else ledger
        ledger.write_text(json.dumps({"events": {"e1": {"note": "notes/feed/quoted.md", "feed_id": "e1"}}}),
                          encoding="utf-8")
        proposals = self.hub / ".goalie/discovery/proposals"
        proposals.mkdir(parents=True, exist_ok=True)
        (proposals / "p1.json").write_text(json.dumps({
            "id": "p1", "origin": "feed", "feed_note": "notes/feed/quoted.md"}), encoding="utf-8")
        system_setup.assert_event_renames_safe(self.hub)
        system_setup.migrate_event_vault(self.hub)
        system_setup.migrate_event_hub(self.hub)
        system_setup.migrate_event_config(self.hub)
        text = (vault / "notes/events/quoted.md").read_text(encoding="utf-8")
        self.assertIn('note_type: "goalie-event"', text)
        self.assertIn("event_id: e1", text)
        self.assertIn("note_type: goalie-feed", text)
        self.assertIn("feed_id: keep", text)
        base = (vault / "notes/events.base").read_text(encoding="utf-8")
        self.assertIn("goalie-event", base)
        self.assertIn("notes/events", base)
        self.assertIn("event_id", base)
        self.assertNotIn("goalie-feed", base)
        self.assertIn("notes/events/", (vault / "notes/today.md").read_text(encoding="utf-8"))
        saved = json.loads(layout.place(self.hub, "events.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["events"]["e1"]["note"], "notes/events/quoted.md")
        row = json.loads((proposals / "p1.json").read_text(encoding="utf-8"))
        self.assertEqual((row["origin"], row["event_note"]), ("events", "notes/events/quoted.md"))

    def test_rename_stops_on_bad_config_collision_link_and_keeps_files(self):
        self.make_workspace_hub()
        vault = self.root / "Vault"
        vault.mkdir()
        options = ("--yes", "--obsidian-vault", str(vault))
        self.invoke(*options)
        config_path = self.hub / system_setup.GOALIE_CONFIG
        before = config_path.read_text(encoding="utf-8")
        config = json.loads(before)
        config["feed_triage"] = "bad"
        config_path.write_text(json.dumps(config), encoding="utf-8")
        result = self.run_wizard(*options, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("オブジェクト", result.stderr)
        self.assertEqual(json.loads(config_path.read_text(encoding="utf-8"))["feed_triage"], "bad")
        config_path.write_text(before, encoding="utf-8")
        pending = self.hub / ".copilot-jobs/pending"
        pending.mkdir(parents=True, exist_ok=True)
        (pending / "j1-feed-draft.md").write_text("old\n", encoding="utf-8")
        (pending / "j1-event-draft.md").write_text("new\n", encoding="utf-8")
        ledger = next((path for path in (self.hub / ".goalie/events.json", self.hub / ".goalie/ledger/events.json")
                       if path.exists()), self.hub / ".goalie/events.json")
        ledger.parent.mkdir(parents=True, exist_ok=True)
        snapshot = ledger.read_bytes() if ledger.exists() else None
        result = self.run_wizard(*options, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("両方あります", result.stderr)
        self.assertEqual((pending / "j1-feed-draft.md").read_text(encoding="utf-8"), "old\n")
        if snapshot is not None:
            self.assertEqual(ledger.read_bytes(), snapshot)
        (pending / "j1-feed-draft.md").unlink()
        (pending / "j1-event-draft.md").unlink()
        target = vault / "outside"
        target.mkdir()
        (vault / "agent/feed").symlink_to(target, target_is_directory=True)
        result = self.run_wizard(*options, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue((vault / "agent/feed").is_symlink())
        self.assertTrue((vault / "agent/events").is_dir())

    def test_rename_allows_unused_lock_coexistence_and_blocks_held_lock(self):
        self.make_workspace_hub()
        vault = self.root / "Vault"
        vault.mkdir()
        options = ("--yes", "--obsidian-vault", str(vault))
        self.invoke(*options)
        self.seed_old_event_names(vault)
        work = self.hub / ".goalie"
        old_lock, new_lock = work / "feed-triage.lock", work / "event-triage.lock"
        old_lock.write_text("999999", encoding="utf-8")
        new_lock.write_text("999998", encoding="utf-8")
        past = time.time() - 7200
        os.utime(old_lock, (past, past))
        os.utime(new_lock, (past, past))
        self.invoke(*options)
        self.assertFalse(old_lock.exists())
        self.assertFalse(new_lock.exists())
        self.seed_old_event_names(vault)
        held = work / "feed-triage.lock"
        held.write_text(str(os.getpid()), encoding="utf-8")
        result = self.run_wizard(*options, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("使用中", result.stderr)
        self.assertTrue((vault / "agent/feed").is_dir())
        self.assertTrue(held.exists())

    def test_rename_refreshes_generated_digest_and_preview_keeps_old_stop(self):
        self.make_workspace_hub()
        vault = self.root / "Vault"
        vault.mkdir()
        options = ("--yes", "--obsidian-vault", str(vault), "--post-proposals", "on")
        self.invoke(*options)
        self.seed_old_event_names(vault, events_on=True)
        config_path = self.hub / system_setup.GOALIE_CONFIG
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["feed_triage"] = {"enabled": False}
        config.pop("knowledge_digest", None)
        config_path.write_text(json.dumps(config), encoding="utf-8")
        state = json.loads(self.state.read_text(encoding="utf-8"))
        state.setdefault("generated", {})[str(config_path)] = system_setup.content_digest(
            config_path.read_text(encoding="utf-8"))
        self.state.write_text(json.dumps(state), encoding="utf-8")
        wizard = self.make_wizard("--root-dir", self.root, "--hub", self.hub, "--yes",
                                  "--obsidian-vault", str(vault))
        wizard.resolve_settings()
        self.assertEqual(wizard.post_proposals, "on")
        self.assertEqual(wizard.feature_rows()["digest"], "振り分けに追随（OFF）")
        self.assertFalse(wizard.effective_features(config)["triage"])
        self.invoke("--yes", "--obsidian-vault", str(vault))
        saved = json.loads(config_path.read_text(encoding="utf-8"))
        self.assertNotIn("feed_triage", saved)
        self.assertIs(saved["event_triage"]["enabled"], False)
        digest = json.loads(self.state.read_text(encoding="utf-8"))["generated"][str(config_path)]
        self.assertEqual(digest, system_setup.content_digest(config_path.read_text(encoding="utf-8")))
        wizard = self.make_wizard("--root-dir", self.root, "--hub", self.hub, "--yes")
        wizard.resolve_settings()
        self.assertTrue(wizard.unedited(config_path))

    def test_rename_adds_root_feed_gitignore_aliases_without_touching_neighbors(self):
        self.make_workspace_hub()
        vault = self.root / "Vault"
        vault.mkdir()
        subprocess.run(["git", "init", "-q", str(vault)], check=True)
        options = ("--yes", "--obsidian-vault", str(vault))
        self.invoke(*options)
        self.seed_old_event_names(vault, private_note=True)
        (vault / ".gitignore").write_text(
            "feed/\n**/feed/\n/feed/\nfeedback/\nnewsfeed/\nagent/feedback/\n", encoding="utf-8")
        (vault / ".git/info/exclude").write_text("**/feed/\nnewsfeed/\n", encoding="utf-8")
        self.invoke(*options)
        ignore = (vault / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("feed/", ignore)
        self.assertIn("events/", ignore)
        self.assertIn("**/feed/", ignore)
        self.assertIn("**/events/", ignore)
        self.assertIn("/feed/", ignore)
        self.assertIn("/events/", ignore)
        self.assertIn("feedback/", ignore)
        self.assertIn("newsfeed/", ignore)
        self.assertIn("agent/feedback/", ignore)
        self.assertNotIn("eventsback/", ignore)
        self.assertNotIn("newsevents/", ignore)
        exclude = (vault / ".git/info/exclude").read_text(encoding="utf-8")
        self.assertIn("**/events/", exclude)
        self.assertIn("newsfeed/", exclude)
        ignored = subprocess.run(["git", "-C", str(vault), "check-ignore", "-q", "agent/events/private.md"])
        self.assertEqual(ignored.returncode, 0)

    def test_rename_moves_vault_and_ledger_before_config_and_can_retry(self):
        self.make_workspace_hub()
        vault = self.root / "Vault"
        vault.mkdir()
        options = ("--yes", "--obsidian-vault", str(vault))
        self.invoke(*options)
        self.seed_old_event_names(vault, private_note=True)
        with patch.object(system_setup, "migrate_event_config", side_effect=ValueError("設定の切替で止めた")):
            wizard = self.make_wizard("--root-dir", self.root, "--hub", self.hub, "--yes",
                                      "--obsidian-vault", str(vault))
            wizard.resolve_settings()
            with self.assertRaises(ValueError):
                wizard.migrate_event_names()
        self.assertTrue((vault / "agent/events").is_dir())
        self.assertFalse((vault / "agent/feed").exists())
        obsidian = json.loads((self.hub / ".goalie/obsidian.json").read_text(encoding="utf-8"))
        self.assertIn("feed", obsidian)
        self.assertNotIn("events", obsidian)
        self.invoke(*options)
        saved = json.loads((self.hub / ".goalie/obsidian.json").read_text(encoding="utf-8"))
        self.assertNotIn("feed", saved)
        self.assertTrue((vault / "agent/events/private.md").is_file())

    def test_rename_releases_first_lock_when_second_lock_is_held(self):
        self.make_workspace_hub()
        vault = self.root / "Vault"
        vault.mkdir()
        options = ("--yes", "--obsidian-vault", str(vault))
        self.invoke(*options)
        self.seed_old_event_names(vault)
        work = self.hub / ".goalie"
        first, second = work / "feed-triage.lock", work / "event-triage.lock"
        second.write_text(str(os.getpid()), encoding="utf-8")
        result = self.run_wizard(*options, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("使用中", result.stderr)
        self.assertFalse(first.exists())
        self.assertTrue(second.exists())
        self.assertTrue((vault / "agent/feed").is_dir())

    def test_pid_alive_does_not_use_os_kill_on_windows(self):
        kernel32 = SimpleNamespace(OpenProcess=lambda *args: 1, GetExitCodeProcess=lambda *args: 0,
                                   CloseHandle=lambda *args: None)
        fake_ctypes = SimpleNamespace(windll=SimpleNamespace(kernel32=kernel32),
                                      c_ulong=lambda: SimpleNamespace(value=0),
                                      byref=lambda value: value, GetLastError=lambda: 0)
        with patch.object(system_setup.sys, "platform", "win32"), \
                patch.object(system_setup.os, "kill") as kill, \
                patch.dict(sys.modules, {"ctypes": fake_ctypes}):
            self.assertTrue(system_setup._pid_alive(42))
            kill.assert_not_called()

    def test_rename_stops_when_old_request_is_running_and_keeps_ledger_job(self):
        self.make_workspace_hub()
        vault = self.root / "Vault"
        vault.mkdir()
        options = ("--yes", "--obsidian-vault", str(vault))
        self.invoke(*options)
        self.seed_old_event_names(vault)
        running = self.hub / ".copilot-jobs/running"
        running.mkdir(parents=True, exist_ok=True)
        job = "20261219-100500000000-abc123-feed-triage"
        (running / f"{job}.md").write_text("running\n", encoding="utf-8")
        import layout
        ledger = layout.place(self.hub, "event-triage.json")
        ledger.parent.mkdir(parents=True, exist_ok=True)
        if not ledger.exists():
            old = ledger.with_name("feed-triage.json")
            ledger = old if old.exists() else ledger
        ledger.write_text(json.dumps({"pending": {"job_id": job, "batch_id": "b", "submitted_at": "t",
                                                  "events": []}}), encoding="utf-8")
        result = self.run_wizard(*options, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("実行中の依頼", result.stderr)
        self.assertTrue((running / f"{job}.md").is_file())
        self.assertEqual(json.loads(ledger.read_text(encoding="utf-8"))["pending"]["job_id"], job)
        self.assertTrue((vault / "agent/feed").is_dir())
        (running / f"{job}.md").unlink()
        pending = self.hub / ".copilot-jobs/pending"
        pending.mkdir(parents=True, exist_ok=True)
        (pending / f"{job}.md").write_text("pending\n", encoding="utf-8")
        events = layout.place(self.hub, "events.json")
        events.parent.mkdir(parents=True, exist_ok=True)
        if not events.exists():
            old_events = events.with_name("feed-events.json")
            events = old_events if old_events.exists() else events
        events.write_text(json.dumps({"events": {"e1": {
            "note": "agent/feed/quoted.md", "propose": {"job_id": job, "note": "agent/feed/ keep-me"},
            "summary": "agent/feed/ は本文"}}}), encoding="utf-8")
        self.invoke(*options)
        new_job = job.replace("feed-triage", "event-triage")
        self.assertTrue((pending / f"{new_job}.md").is_file())
        self.assertFalse((pending / f"{job}.md").exists())
        saved = json.loads(layout.place(self.hub, "events.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["events"]["e1"]["note"], "agent/events/quoted.md")
        self.assertEqual(saved["events"]["e1"]["propose"]["job_id"], new_job)
        self.assertEqual(saved["events"]["e1"]["propose"]["note"], "agent/events/ keep-me")
        self.assertEqual(saved["events"]["e1"]["summary"], "agent/feed/ は本文")

    def test_rename_rewrites_cards_triage_ideas_and_keeps_crlf_bom(self):
        self.make_workspace_hub()
        vault = self.root / "Vault"
        vault.mkdir()
        options = ("--yes", "--obsidian-vault", str(vault))
        self.invoke(*options)
        self.seed_old_event_names(vault)
        import layout
        note = vault / "agent/feed/quoted.md"
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_bytes(b"\xef\xbb\xbf---\r\nnote_type: goalie-feed\r\nfeed_id: e1\r\n---\r\n[[agent/feed/other]]\r\n")
        ideas = vault / "agent/ideas"
        ideas.mkdir(parents=True, exist_ok=True)
        (ideas / "p1.md").write_bytes(b"\xef\xbb\xbfsee [[agent/feed/quoted]]\r\n")
        cards = layout.place(self.hub, "event-cards.json")
        cards.parent.mkdir(parents=True, exist_ok=True)
        if (layout.place(self.hub, "event-cards.json").with_name("feed-cards.json")).exists():
            cards = cards.with_name("feed-cards.json")
        cards.write_bytes(b"\xef\xbb\xbf" + json.dumps({
            "cards": [{"note": "agent/feed/quoted", "sources": ["[[agent/feed/quoted]]"],
                       "ask": "agent/feed/ は問い"}]}).encode("utf-8"))
        reserved = next((path for path in (self.hub / ".goalie/feed", self.hub / ".goalie/ledger/feed")
                         if path.exists()), self.hub / ".goalie/feed")
        reserved.mkdir(parents=True, exist_ok=True)
        (reserved / "r1.json").write_text(json.dumps({
            "note": {"path": "agent/feed/quoted.md", "uri": "obsidian://open?file=agent/feed/quoted.md"}}),
            encoding="utf-8")
        self.invoke(*options)
        raw = (vault / "agent/events/quoted.md").read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        self.assertIn(b"\r\n", raw)
        text = raw.decode("utf-8-sig")
        self.assertIn("note_type: goalie-event", text)
        self.assertIn("event_id: e1", text)
        self.assertIn("[[agent/events/other]]", text)
        idea = (vault / "agent/ideas/p1.md").read_bytes()
        self.assertTrue(idea.startswith(b"\xef\xbb\xbf"))
        self.assertIn(b"[[agent/events/quoted]]", idea)
        saved = json.loads(layout.place(self.hub, "event-cards.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(saved["cards"][0]["note"], "agent/events/quoted")
        self.assertEqual(saved["cards"][0]["sources"], ["[[agent/events/quoted]]"])
        self.assertEqual(saved["cards"][0]["ask"], "agent/feed/ は問い")
        reserved_saved = json.loads((layout.place(self.hub, "events") / "r1.json").read_text(encoding="utf-8"))
        self.assertEqual(reserved_saved["note"]["path"], "agent/events/quoted.md")
        self.assertIn("agent/events/quoted.md", reserved_saved["note"]["uri"])

    def test_rename_preflight_rejects_unreadable_reserved_json_and_feed_gitignore(self):
        self.make_workspace_hub()
        vault = self.root / "Vault"
        vault.mkdir()
        options = ("--yes", "--obsidian-vault", str(vault))
        self.invoke(*options)
        self.seed_old_event_names(vault, private_note=True)
        reserved = self.hub / ".goalie/feed"
        reserved.mkdir(parents=True, exist_ok=True)
        (reserved / "bad.json").write_bytes(b"\xff\xfe not utf-8")
        result = self.run_wizard(*options, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue((vault / "agent/feed").is_dir())
        (reserved / "bad.json").unlink()
        (vault / "agent/feed/.gitignore").write_bytes(b"\xff\xfe")
        result = self.run_wizard(*options, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue((vault / "agent/feed").is_dir())
        self.assertIn("agent/feed/", (vault / ".gitignore").read_text(encoding="utf-8"))


class LegacyCleanupTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.hub = self.root / "hub"
        self.dags = self.root / "dagu"
        self.dags.mkdir()
        self.goalie = self.root / "tools/goalie/goalie.py"
        self.goalie.parent.mkdir(parents=True)
        self.goalie.touch()
        self.config = self.hub / system_setup.GOALIE_CONFIG
        self.config.parent.mkdir(parents=True)
        record = self.hub / runner.BOX_NAME / "setup-state.json"
        record.parent.mkdir()
        record.write_text(json.dumps({"settings": {"goalie_path": str(self.goalie), "dagu": str(self.dags)}}))
        self.enterContext(patch.object(system_setup, "setup_home", return_value=self.root))
        self.live = self.enterContext(patch.object(system_setup, "detect_dagu_dags", return_value=self.dags))

    def scan(self):
        return system_setup.inspect_legacy(self.hub)

    def dialog(self, *answers):
        output = io.StringIO()
        with redirect_stdout(output), patch.object(output, "isatty", return_value=True), \
                patch.object(system_setup, "interactive", return_value=True), patch("builtins.input", side_effect=answers):
            system_setup.cleanup_legacy(system_setup.Options(hub=str(self.hub)))
        return output.getvalue()

    def test_old_post_paths_and_commands(self):
        data = {"intake": {"sources": {"teams": "private"}}}
        self.config.write_text(json.dumps(data))
        items = [i for i in self.scan() if i.path == self.config]
        self.assertTrue(any("intake → posts" in i.impact for i in items))
        self.assertFalse(any(i.selectable for i in items))
        data["posts"] = {"sources": {"teams": "public"}}
        self.config.write_text(json.dumps(data))
        import zipfile
        selected = [i for i in self.scan() if i.key == "intake" and i.selectable]
        self.assertEqual(len(selected), 1)
        with redirect_stdout(io.StringIO()):
            system_setup.remove_legacy(self.hub, selected)
        with zipfile.ZipFile(next(self.hub.glob(".goalie/backups/*.zip"))) as backup:
            self.assertEqual(json.loads(backup.read("0/goalie.json")), data)
        cleaned = system_setup.read_object(self.config)
        self.assertEqual(cleaned["posts"]["sources"], {"teams": "public"})
        self.assertNotIn("intake", cleaned)
        import posts
        old, new = self.hub / posts.OLD_MARKS_LEDGER, self.hub / posts.MARKS_LEDGER
        old.parent.mkdir(parents=True, exist_ok=True)
        old.touch()
        new.touch()
        self.assertTrue(any(i.path == old and "新旧" in i.impact and not i.selectable for i in self.scan()))
        for name in ("intake.py", "setup_wizard.py", "intake_mark.py"):
            module = self.goalie.with_name(name)
            module.touch()
            self.assertTrue(any(i.path == module and i.selectable for i in self.scan()))
        dag = self.dags / "custom.yaml"
        dag.write_text(yaml.safe_dump({"steps": [{"command": sys.executable, "args": [str(module)]}]}))
        self.assertTrue(any(i.path == dag and "旧モジュール" in i.impact for i in self.scan()))
        for name in ("intake", "derivatives"):
            dag.write_text(yaml.safe_dump({"steps": [{"command": sys.executable, "args": [str(self.goalie), name]}]}))
            self.assertTrue(any(i.path == dag and "旧 goalie" in i.impact for i in self.scan()))

            for exe in (r'"C:\Program Files\goalie.cmd"', "'/a b/goalie.py'", "goalie.cmd"):
                dag.write_text(yaml.safe_dump({"steps": [{"command": f"{exe} {name}"}]}))
                self.assertTrue(any(i.path == dag and "旧 goalie" in i.impact for i in self.scan()), exe)

    def test_old_cli_judgment_is_shared_with_restore(self):
        # 点検（inspect_legacy）と復元（legacy_dag_text）は同じ構造解析で旧 CLI を判定する。
        dag = self.dags / "custom.yaml"
        goalie = str(self.goalie)
        cases = [
            ({"command": sys.executable, "args": [goalie, "derivatives", "run"]}, True),
            ({"command": sys.executable, "args": [goalie, "intake", "check"]}, True),
            ({"command": f"{sys.executable} -B {goalie} derivatives run"}, True),
            ({"command": f"{sys.executable} '/a b/goalie.py' derivatives run"}, True),
            ({"command": r'"C:\Program Files\goalie.cmd" derivatives run'}, True),
            ({"command": "goalie.cmd intake list"}, True),
            ({"command": sys.executable, "args": [goalie, "system", "derivatives", "run"]}, False),
            ({"command": f"{sys.executable} -B {goalie} posts check"}, False),
            ({"command": "goalie.cmd system derivatives run"}, False),
            ({"command": sys.executable, "args": [goalie, "cycle", "--dir", "hub"]}, True),
            ({"command": sys.executable, "args": [goalie, "status-page"]}, True),
            ({"command": "goalie obsidian --dir hub"}, True),
            ({"command": sys.executable, "args": ["/opt/goalie/knowledge_curate.py", "run"]}, True),
            ({"command": sys.executable, "args": ["/opt/goalie/event_list.py", "--dir", "hub", "stats"]}, True),
            ({"command": sys.executable, "args": [goalie, "work", "cycle", "--dir", "hub"]}, False),
            ({"command": sys.executable, "args": [goalie, "job", "status", "--dir", "hub"]}, True),
            ({"command": sys.executable, "args": [goalie, "job", "next", "--dir", "hub"]}, False),
            ({"command": f"{sys.executable} -B {goalie} system status-page --dir hub"}, True),
            ({"command": sys.executable, "args": [goalie, "system", "jobs", "show", "--dir", "hub"]}, False),
            ({"command": sys.executable, "args": ["/opt/goalie/runner.py", "route-sync", "--dir", "hub"]}, True),
            ({"command": sys.executable, "args": ["change-watch.pyz", "get", "--agent", "goalie", "event"]}, False),
        ]
        for step, retired in cases:
            with self.subTest(step=step):
                text = yaml.safe_dump({"steps": [step]})
                dag.write_text(text)
                flagged = any(i.path == dag and "旧 goalie" in i.impact for i in self.scan())
                self.assertEqual(flagged, retired)
                self.assertEqual(bool(system_setup.legacy_dag_text(text)), retired)

    def test_doctor_reports_post_migration_and_mixed_keys_keep_stops(self):
        import personal_ops
        policy = self.hub / "policy.json"
        collectors = {system_setup.OLD_POSTS: {"enabled": False, "harvest": True},
                      "posts": {"enabled": True, "harvest": False}}
        data = {"discovery": {"collectors": collectors}}
        policy.write_text(json.dumps(data))
        obsidian = self.hub / ".goalie/obsidian.json"
        obsidian.write_text(json.dumps({"events": {"intake": True}}))
        output = io.StringIO()
        with redirect_stdout(output):
            personal_ops.print_legacy_summary(self.hub)
        self.assertNotIn("events.events", output.getvalue())   # 廃止した設定へは移さない
        self.assertIn("discovery.collectors.info_intake → discovery.collectors.posts", output.getvalue())
        self.assertEqual(system_setup.read_object(policy), data)
        self.assertTrue(system_setup.migrate_posts(data))
        self.assertEqual(collectors, {"posts": {"enabled": False, "harvest": False}})
        self.assertFalse(system_setup.migrate_posts(data))

    def test_legacy_schedules_pins_and_state_are_report_only(self):
        self.config.write_text(json.dumps({"schedule": {
            "knowledge_curate": {"at": "03:30"}, "harvest": system_setup.OLD_HARVEST_SCHEDULE}}))
        (self.hub / "state.json").write_text('{"done_check_pin": null}')
        (self.hub / runner.BOX_NAME / "kiro-command-pin.json").write_text("{}")
        old = self.root / ("AppData/Local" if os.name == "nt" else ".local/state") / "hookpack"
        old.mkdir(parents=True)
        items = self.scan()
        inert = [i for i in items if i.status == system_setup.INERT]
        self.assertCountEqual([i.path for i in inert], [self.hub / "state.json",
                                                       self.hub / runner.BOX_NAME / "kiro-command-pin.json"])
        # 旧既定の時刻は今も実行時刻を決めている現行の設定。残骸とは区別して表示だけにする。
        in_use = [i for i in items if i.status == system_setup.IN_USE]
        self.assertEqual([i.path for i in in_use], [self.config, self.config])
        self.assertTrue(all("実行中" in i.impact for i in in_use))
        self.assertTrue(any(i.path == old for i in items))
        self.assertFalse(any(i.selectable for i in items))

    def test_legacy_schedule_forms_are_in_use(self):
        for name, hour in (("knowledge_curate", "03:30"), ("harvest", "08:00")):
            for at in (hour, [hour]):
                for grace in ({}, {"grace_hours": 6}):
                    rule = {"at": at, **grace}
                    with self.subTest(stage=name, rule=rule):
                        self.config.write_text(json.dumps({"schedule": {name: rule}}))
                        items = [i for i in self.scan() if i.path == self.config]
                        self.assertEqual([i.status for i in items], [system_setup.IN_USE])
                        self.assertFalse(items[0].selectable)
                        self.assertIn("現行設定として使用中", system_setup.legacy_summary(items))

    def test_hookpack_home_is_never_a_removal_candidate(self):
        self.config.write_text("{}")
        old = self.root / "custom-state"
        old.mkdir()
        with patch.dict(os.environ, {"HOOKPACK_HOME": str(old)}):
            items = [i for i in self.scan() if i.path == old]
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0].selectable)

    def test_work_pin_and_custom_schedules(self):
        self.config.write_text(json.dumps({"schedule": {
            "knowledge_curate": {"at": "04:00"}, "harvest": {"at": "08:00", "grace_hours": 1}}}))
        state = self.hub / ".goalie/works/w1/state.json"
        state.parent.mkdir(parents=True)
        state.write_text('{"done_check_pin": {}}')
        items = self.scan()
        self.assertEqual([i.path for i in items if i.status == system_setup.INERT], [state])

    def test_external_export_is_reported_without_selecting_script(self):
        script = self.root / "teams_export.py"
        script.touch()
        dag = self.dags / "custom.yaml"
        dag.write_text(yaml.safe_dump({"steps": [{"command": sys.executable, "args": [str(script)]}]}))
        items = self.scan()
        self.assertTrue(any(i.path == dag and i.status == system_setup.ACTIVE for i in items))
        self.assertFalse(any(i.path == script and i.selectable for i in items))

    def test_plugin_keeps_unknown_and_installed_files(self):
        state = self.root / "custom"
        (self.hub / runner.BOX_NAME / "targets.json").write_text(
            json.dumps({"discipline": {"state_dir": str(state)}}))
        market = state / "plugin-marketplace"
        plugin = market / "plugins/goalie"
        plugin.mkdir(parents=True)
        installed = self.root / ".copilot/installed-plugins/goalie"
        installed.mkdir(parents=True)
        manifest = market / ".github/plugin/marketplace.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_text(json.dumps({"name": "goalie", "plugins": [{"name": "goalie"}]}))
        keep = [plugin / "notes.md", installed / "hooks.json", state / "ledger.json"]
        remove = [plugin / "hooks.json", plugin / "plugin.json"]
        for path in keep + remove:
            path.write_text("{}")
        output = self.dialog("全部", "y")
        self.assertIn("手動アンインストール", output)
        self.assertTrue(all(path.exists() for path in keep))
        self.assertFalse(any(path.exists() for path in remove + [manifest]))

    def test_missing_python_and_unregistered_dag(self):
        path = self.dags / "intake-mark.yaml"
        script = self.goalie.with_name("posts_mark.py")
        script.touch()
        path.write_text(yaml.safe_dump({"steps": [{"command": "no-such-python", "args": [str(script)]}]}))
        self.assertFalse(any(i.status == system_setup.ACTIVE for i in self.scan()))
        self.live.return_value = self.root / "elsewhere"
        self.live.return_value.mkdir()
        self.assertTrue(any(i.path == path and i.status == system_setup.INERT for i in self.scan()))

    def test_noninteractive_modes_cannot_select(self):
        with patch("builtins.input", side_effect=AssertionError):
            for opts in ({"yes": True}, {"check": True}, {}):
                with patch.object(system_setup, "interactive", return_value=bool(opts)):
                    self.assertEqual(system_setup.cleanup_legacy(system_setup.Options(**opts)), 2)

    def test_routes_and_drafts(self):
        module = self.goalie.with_name("intake_archive.py")
        module.touch()
        unrelated = self.root / "unrelated-project/intake_archive.py"
        unrelated.parent.mkdir()
        unrelated.write_text("dummy")
        custom = self.dags / "custom.yaml"
        custom.write_text(yaml.safe_dump({"steps": [{"with": {"command": sys.executable, "args": [str(unrelated)]}}]}))
        dag = self.dags / "intake-teams.yaml"
        dag.write_text(yaml.safe_dump({"steps": [{"with": {"command": sys.executable, "args": [str(module)]}}]}))
        draft = self.dags / "intake-crawler.yaml.2.new"
        draft.touch()
        cache = self.goalie.parent / "__pycache__/mail_adapter.cpython-312.pyc"
        cache.parent.mkdir()
        cache.touch()
        prompt = self.hub / "copilot-automation-prompt.txt"
        prompt.write_text("intake_archive")
        proposal = prompt.with_suffix(".txt.new")
        proposal.write_text("intake-archive.yaml")
        safe = prompt.with_suffix(".txt.2.new")
        safe.write_text("runner.py")
        found = {i.path: i for i in self.scan() if i.selectable}
        for path in (module, dag):
            self.assertEqual(found[path].status, system_setup.ACTIVE)
        for path in (draft, proposal, cache):
            self.assertEqual(found[path].status, system_setup.INERT)
        self.assertNotIn(prompt, found)
        self.assertNotIn(safe, found)
        self.assertNotIn(unrelated, found)   # 管理外は参照されても案内のみ
        self.live.return_value = None
        self.assertTrue(any(i.path == dag and i.status == system_setup.UNKNOWN for i in self.scan()))
        self.live.return_value = self.dags
        self.dialog("全部", "y")
        self.assertTrue(unrelated.exists())
        self.assertTrue(custom.exists())

    def test_selection_stop_and_backup(self):
        import zipfile
        dag = self.dags / "intake-teams.yaml"
        dag.write_bytes(b"# manually edited")
        other = self.goalie.with_name("meeting_adapter.py.new")
        other.touch()
        self.dialog("")
        self.dialog("全部", "n")
        self.assertTrue(dag.exists())
        self.assertFalse((self.hub / ".goalie/backups").exists())
        output = self.dialog("1", "y")
        self.assertIn("再診断", output)
        self.assertIn("更新未完了", output)
        self.assertFalse(dag.exists())
        self.assertTrue(other.exists())
        with zipfile.ZipFile(next(self.hub.glob(".goalie/backups/*.zip"))) as archive:
            self.assertEqual(archive.read("0/intake-teams.yaml"), b"# manually edited")

    def test_config_and_normal_render(self):
        import zipfile
        kept = {"posts": {"sources": [], "allow_private_copilot": False}, "event_triage": {"enabled": False},
                "today_pilot": {"enabled": False}, "schedule": {"marking": {"enabled": False}}}
        data = json.loads(json.dumps(kept))
        data["posts"].update(wiki="secret", archive_shared=True)
        data["schedule"]["raw_cleanup"] = {}
        data["schedule"]["intake"] = {"every_min": 9}   # 印付けの段の旧名
        data["intake_cleanup"] = False
        self.config.write_text(json.dumps(data))
        rendered = json.loads(system_setup.render_goalie_config(self.hub, self.root, self.root))
        self.assertEqual(rendered["posts"], kept["posts"])
        self.assertIn("raw_cleanup", rendered["schedule"])
        # 通常の設定は旧 schedule.intake を勝手に消さない。点検で旧設定として拾う。
        self.assertEqual(rendered["schedule"]["intake"], {"every_min": 9})
        self.assertIn("schedule.intake", {i.key for i in self.scan() if i.path == self.config})
        self.assertIn("intake_cleanup", rendered)
        self.dialog("全部", "y")
        self.assertEqual(json.loads(self.config.read_text()), kept)
        with zipfile.ZipFile(next(self.hub.glob(".goalie/backups/*.zip"))) as archive:
            self.assertEqual(json.loads(archive.read("0/goalie.json")), data)

    def test_changed_and_links_and_invalid_json(self):
        self.config.write_text("{")
        link = self.goalie.with_name("raw_cleanup.py")
        link.symlink_to(self.config)
        dag = self.dags / "intake-crawler.yaml"
        dag.touch()
        items = self.scan()
        for path in (link, self.config):
            self.assertTrue(any(i.path == path and i.status == system_setup.UNKNOWN and not i.selectable for i in items))
        dag.write_text("changed")
        with redirect_stdout(io.StringIO()):
            system_setup.remove_legacy(self.hub, [i for i in items if i.selectable])
        self.assertTrue(link.is_symlink())
        self.assertEqual(self.config.read_text(), "{")
        self.assertEqual(dag.read_text(), "changed")

    def test_backup_does_not_require_git_exclusion(self):
        self.config.write_text(json.dumps({"posts": {"wiki": "old"}}))
        subprocess.run(["git", "init", "-q", str(self.hub)], check=True)
        self.dialog("全部", "y")
        self.assertNotIn("wiki", self.config.read_text())
        self.assertTrue(list(self.hub.glob(".goalie/backups/*.zip")))
        self.assertFalse((self.hub / ".gitignore").exists())

    def test_backup_failure_and_alternate_execution(self):
        old = self.root / "goalie.py"
        old.touch()
        dag = self.dags / "agent-batch.yaml"
        dag.write_text(system_setup.render_batch_dag(self.hub, old))
        self.assertTrue(any(i.path == old and i.status == system_setup.ACTIVE and not i.selectable for i in self.scan()))
        module = self.goalie.with_name("intake_import.py")
        module.touch()
        with patch("zipfile.ZipFile", side_effect=OSError), self.assertRaises(OSError):
            self.dialog("全部", "y")
        self.assertTrue(module.exists())


if __name__ == "__main__":
    unittest.main()
