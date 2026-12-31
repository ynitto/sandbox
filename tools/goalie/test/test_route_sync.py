"""Exercise discovery, reconciliation and routing prompts through runner."""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import route_sync
import goalie  # noqa: E402
import runner


class RouteSyncTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.store = self.root / "routines/.statemachine"
        self.hub = self.root / "hub"
        self.hub.mkdir()
        self.box = runner.box_of(self.hub)
        self.targets = self.box / runner.TARGETS
        self.index = self.box / route_sync.INDEX_NAME

    def write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def config(self, **values):
        data = {"auto_routing": {"roots": [str(self.root)], "mode": "result", "statemachines": str(self.store)},
                "hub_steps": False, **values}
        self.write(self.targets, json.dumps(data))

    def machine(self, name="monthly-report", text=None, *, store=None):
        if text is None:
            text = "name: 月次報告\ndescription: 集計\ninputs:\n  month: {type: text}\n"
        self.write((store or self.store) / name / "workflow.yaml", text)

    def sync(self, expected=0):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
            code = goalie.main(["system", "targets", "sync", "--dir", str(self.hub)])
        self.assertEqual(code, expected)
        return json.loads(output.getvalue()) if code == 0 else None

    def test_no_roots_through_goalie(self):
        result = subprocess.run(
            [sys.executable, str(Path(runner.__file__).with_name("goalie.py")),
             "system", "targets", "sync", "--dir", str(self.hub)],
            capture_output=True, text=True, check=True,
        )
        self.assertEqual(json.loads(result.stdout)["added"], 0)
        self.assertFalse(self.box.exists())
        self.config(auto_routing={"roots": []})
        before = self.targets.read_bytes()
        self.assertEqual(self.sync()["scanned"], 0)
        self.assertEqual(self.targets.read_bytes(), before)
        self.assertEqual(list(self.box.iterdir()), [self.targets])

    def test_scan_runs_without_the_lock_and_restarts_when_targets_change(self):
        self.config()
        self.machine()
        real, calls = route_sync.Scan.discover, []

        def discover(scan, *args):
            with runner.result_export_lock(self.box / runner.TARGETS_LOCK):   # ほかのコマンドが待たずに取れる
                if not calls:
                    data = json.loads(self.targets.read_text(encoding="utf-8"))
                    data["added_during_scan"] = True
                    self.write(self.targets, json.dumps(data))
            calls.append(1)
            return real(scan, *args)

        with patch.object(route_sync.Scan, "discover", discover):
            self.sync()
        self.assertEqual(len(calls), 2)
        self.assertTrue(json.loads(self.targets.read_text(encoding="utf-8"))["added_during_scan"])
        self.assertTrue(self.index.is_file())

    def test_common_index_and_prompts(self):
        docs, ops = self.root / "docs", self.root / "ops"
        self.machine()
        self.machine("broken", "states: [")
        self.machine(store=docs / ".statemachine")
        self.machine("local-only", store=ops / ".statemachine")
        self.machine("hub-only", store=self.hub / ".statemachine")
        self.write(docs / "goal.md", "# 資料作成")
        self.write(self.root / ".github/skills/statemachine-use/SKILL.md", "")
        self.write(self.root / "local-skills/other/SKILL.md", "")
        (self.root / "artifacts").mkdir()
        (ops / "knowledge").mkdir()
        self.config()
        self.assertEqual(self.sync()["conflicts"], 1)
        index = json.loads(self.index.read_bytes())
        self.assertEqual(index["machines"], [{
            "qualified_name": "monthly-report", "name": "monthly-report",
            "folder": str(self.store), "path": str(self.store / "monthly-report"),
            "title": "月次報告", "description": "集計", "inputs": {"month": {"type": "text"}},
        }])
        self.assertEqual(index["artifact_dirs"], [str(self.root / "artifacts")])
        self.assertEqual(index["knowledge_dirs"], [str(ops / "knowledge")])
        self.assertEqual(index["skills_dirs"], [
            {"dir": str(self.root / ".github/skills"), "has_statemachine_use": True},
            {"dir": str(self.root / "local-skills"), "has_statemachine_use": False},
        ])
        choices = runner.load_hub_choices(self.box)
        self.assertEqual(set(choices["choices"]), {"docs"})
        job = runner.submit(self.box, "依頼の本文")
        (self.box / "pending" / f"{job}.md").rename(self.box / "running" / f"{job}.md")
        direct = runner.job_text(self.box, job, "goalie.py job <CMD>", 0, 0, "python")
        data = json.loads(self.targets.read_text(encoding="utf-8"))
        data["targets"]["docs"]["steps"] = False   # 1 手ずつ渡す形では 2 手目に載せる（test_job_step）
        self.targets.write_text(json.dumps(data), encoding="utf-8")
        dispatch = runner.dispatch_text(self.box, job, "goalie.py job <CMD>", "", str(docs), 0, 0, "python", 0)
        for prompt in (direct, dispatch):
            for expected in (str(self.index), str(self.targets), "auto_routing.statemachines",
                             "qualified_name（マシン名）", "--context", "絶対パス", "必須引数は推測せず"):
                self.assertIn(expected, prompt)
            self.assertIn("auto_routing.statemachines の親（業務係ワークスペース）でフォルダセッションを開き", prompt)

    def test_common_store_without_roots_preserves_target_configuration(self):
        self.machine()
        self.config(auto_routing={"roots": [], "statemachines": str(self.store)},
                    targets={"manual": {"dir": str(self.hub)}}, default="manual")
        before = self.targets.read_bytes()
        self.assertEqual(self.sync()["added"], 0)
        index = json.loads(self.index.read_bytes())
        self.assertEqual([item["name"] for item in index["machines"]], ["monthly-report"])
        self.assertEqual(self.targets.read_bytes(), before)

    def test_unconfigured_store_clears_stale_machines(self):
        self.machine()
        self.machine(store=self.hub / ".statemachine")
        for roots in ([str(self.root)], []):
            with self.subTest(roots=roots):
                self.config(auto_routing={"roots": roots, "statemachines": str(self.store)})
                self.sync()
                self.assertEqual(len(json.loads(self.index.read_bytes())["machines"]), 1)
                self.config(auto_routing={"roots": roots})
                self.sync()
                self.assertEqual(json.loads(self.index.read_bytes())["machines"], [])

    def test_updates_ownership_and_idempotence(self):
        docs, ops = self.root / "docs", self.root / "ops"
        self.config()
        self.write(docs / "goal.md", "# 最初の説明\n")
        self.assertEqual(self.sync()["added"], 1)
        data = json.loads(self.targets.read_bytes())
        self.assertEqual(data["targets"]["docs"], {
            "auto": True, "dir": str(docs), "description": "最初の説明", "mode": "result",
        })
        self.assertEqual(data["default"], "docs")
        self.assertEqual(data["routing"]["default"], "docs")
        before = [p.stat().st_mtime_ns for p in (self.targets, self.index)]
        self.sync()
        self.assertEqual([p.stat().st_mtime_ns for p in (self.targets, self.index)], before)

        self.write(docs / "goal.md", "# 更新した説明\n")
        self.write(ops / ".goalie/state.json", "{}")
        summary = self.sync()
        self.assertEqual((summary["added"], summary["updated"]), (1, 1))
        data = json.loads(self.targets.read_bytes())
        self.assertEqual(data["targets"]["docs"]["description"], "更新した説明")
        self.assertNotIn("default", data)
        self.assertNotIn("default", data["routing"])

        (docs / "goal.md").unlink()
        self.assertEqual(self.sync()["deleted"], 1)
        self.assertEqual(json.loads(self.targets.read_bytes())["default"], "ops")
        shutil.rmtree(ops)
        self.assertEqual(self.sync()["deleted"], 1)
        self.assertNotIn("default", json.loads(self.targets.read_bytes()))

    def test_missing_root_preserves_automatic_routes_until_scan_recovers(self):
        docs = self.root / "docs"
        self.write(docs / "goal.md", "# Docs")
        self.config(auto_routing={"roots": [str(docs)]})
        self.assertEqual(self.sync()["added"], 1)
        before = self.targets.read_bytes()

        moved = docs.rename(self.root / "offline")
        summary = self.sync()
        self.assertEqual(summary["conflicts"], 1)
        self.assertEqual(summary["deleted"], 0)
        self.assertEqual(self.targets.read_bytes(), before)

        moved.rename(docs)
        self.assertEqual(self.sync()["added"], 0)
        self.assertEqual(self.targets.read_bytes(), before)

    @unittest.skipIf(os.name == "nt", "backslash is a path separator on Windows")
    def test_posix_backslash_in_folder_name_is_not_a_separator(self):
        nested = self.root / "team" / "docs"
        literal = self.root / r"team\docs"
        self.write(nested / "goal.md", "# Nested")
        self.write(literal / "goal.md", "# Literal")
        self.config()
        self.assertEqual(self.sync()["added"], 2)
        targets = json.loads(self.targets.read_bytes())["targets"]
        self.assertEqual({entry["dir"] for entry in targets.values()}, {str(nested), str(literal)})
        self.assertEqual(self.sync()["updated"], 0)

    def test_manual_configuration_and_slug_collision(self):
        self.write(self.root / "manual/goal.md", "# 別の説明")
        self.write(self.root / "case A/goal.md", "")
        self.write(self.root / "case-A/goal.md", "")
        manual = {"dir": str(self.root / "manual"), "description": "手動", "publish_to": "keep"}
        routing = {"targets": ["manual"], "instructions": "そのまま", "default": "manual"}
        self.config(targets={"manual": manual}, default="manual", routing=routing)
        self.assertEqual(self.sync()["added"], 2)
        data = json.loads(self.targets.read_bytes())
        self.assertEqual(data["targets"]["manual"], manual)
        self.assertEqual(data["default"], "manual")
        self.assertEqual(data["routing"], routing)
        self.assertEqual(set(data["targets"]) - {"manual", "case-a"},
                         {"case-a-" + route_sync.short_hash(self.root / "case-A")})

    def test_depth_exclusions_links_and_limit(self):
        target = self.root / "docs"
        self.write(target / "goal.md", "")
        for folder in (".hidden", "node_modules", ".git", ".goalie", ".copilot-jobs", "deep/a/b/c",
                       ".venv", "venv", "dist", "build", ".tox"):
            self.write(self.root / folder / "goal.md", "")
        try:
            alias = self.root / "alias"
            alias.symlink_to(target, target_is_directory=True)
            (self.root / "linked-marker").mkdir()
            (self.root / "linked-marker/goal.md").symlink_to(target / "goal.md")
        except OSError as error:
            self.skipTest(f"symlink unavailable: {error}")
        self.config()
        self.assertEqual(self.sync()["added"], 1)
        self.assertEqual(json.loads(self.index.read_bytes())["machines"], [])
        with patch.object(route_sync, "MAX_ENTRIES", 2):
            summary = self.sync()
        self.assertTrue(summary["truncated"])
        self.assertGreater(summary["conflicts"], 0)
        self.assertEqual(summary["deleted"], 0)
        self.assertIn("docs", json.loads(self.targets.read_bytes())["targets"])

    def test_description_read_error_falls_back_and_scan_continues(self):
        self.config()
        blocked = self.root / "docs/goal.md"
        self.write(blocked, "# 見出し")
        self.write(blocked.with_name("README.md"), "# 代替の見出し")
        self.write(self.root / "ops/goal.md", "# 運用")
        open_path = Path.open

        for error in (PermissionError("denied"), OSError("read failed")):
            with self.subTest(error=error):
                def open_file(path, *args, **kwargs):
                    if path == blocked:
                        raise error
                    return open_path(path, *args, **kwargs)

                with patch.object(Path, "open", open_file):
                    self.assertEqual(self.sync()["conflicts"], 1)
                self.assertIn(str(blocked), json.loads(self.index.read_bytes())["conflicts"][0])
                targets = json.loads(self.targets.read_bytes())["targets"]
                self.assertEqual(targets["docs"]["description"], "代替の見出し")
                self.assertEqual(targets["ops"]["description"], "運用")

    def test_description_skips_frontmatter(self):
        cases = {"heading": ("---\ntitle: 内部\ntags: [a]\n---\n\n# 見出し\n", "見出し"),
                 "list": ("---\ntags:\n  - a\n# メモ\n---\n見出し\n===\n", "見出し"),
                 "only": ("---\ntitle: 内部\n---\n本文\n", ""),
                 "crlf": ("---\r\ntitle: 内部\r\n---\r\n# 見出し\r\n", "見出し"),
                 "rule": ("---\n# 見出し\n---\n# 次\n", "見出し"),
                 "unclosed": ("---\ntitle: 内部\n\n# 見出し\n", "見出し")}
        for name, (text, expected) in cases.items():
            with self.subTest(name=name):
                folder = self.root / name
                folder.mkdir()
                (folder / "README.md").write_bytes(text.encode("utf-8"))
                self.assertEqual(route_sync.description(folder, []), expected)

    def test_metadata_size_limit(self):
        docs = self.root / "docs"
        self.config()
        self.machine("large", "name: " + "x" * 59)
        self.machine("small", "name: " + "x" * 58)
        self.write(docs / "goal.md", "# " + "x" * 63)
        self.write(docs / "README.md", "# 代替の見出し")
        with patch.object(route_sync, "MAX_METADATA_BYTES", 64):
            self.assertEqual(self.sync()["conflicts"], 2)
        index = json.loads(self.index.read_bytes())
        self.assertEqual([item["name"] for item in index["machines"]], ["small"])
        for filename in ("workflow.yaml", "goal.md"):
            self.assertTrue(any(filename in item and "サイズ上限 64" in item for item in index["conflicts"]))
        self.assertEqual(json.loads(self.targets.read_bytes())["targets"]["docs"]["description"], "代替の見出し")

    def test_equivalent_roots_are_scanned_once(self):
        docs = self.root / "docs"
        self.write(docs / "goal.md", "")
        self.config(auto_routing={"roots": [str(docs)]})
        scanned = self.sync()["scanned"]
        alias = self.root / "alias"
        try:
            alias.symlink_to(docs, target_is_directory=True)
        except OSError as error:
            self.skipTest(f"symlink unavailable: {error}")
        self.config(auto_routing={"roots": [str(alias), str(self.hub / ".." / "docs"), str(docs)]})
        summary = self.sync()
        self.assertEqual(summary["scanned"], scanned)
        self.assertEqual(summary["conflicts"], 0)
        index = json.loads(self.index.read_bytes())
        self.assertEqual(index["roots"], [str(docs)])
        self.assertEqual(index["machines"], [])
        self.assertEqual(set(json.loads(self.targets.read_bytes())["targets"]), {"docs"})

    def test_configuration_and_io_exit_codes(self):
        self.config(auto_routing={"roots": "invalid"})
        self.sync(expected=2)
        self.assertFalse(self.index.exists())
        for store in ("relative", 1, None):
            self.config(auto_routing={"statemachines": store})
            self.sync(expected=2)
            self.assertFalse(self.index.exists())
        self.config()
        with patch.object(route_sync.os, "scandir", side_effect=PermissionError("denied")):
            self.sync(expected=1)
        self.assertFalse(self.index.exists())


if __name__ == "__main__":
    unittest.main()
