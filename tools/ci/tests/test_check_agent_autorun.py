"""自動実行の仕掛けの検査（`tools/ci/check_agent_autorun.py`）の単体テスト。

一時フォルダに git リポジトリを作り、AI Hulud が置くファイルと同じ形のものを置いて落ちることを見る。
最後の 1 本は、今のリポジトリが違反 0 件であること。
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import check_agent_autorun as caa   # noqa: E402

# AI Hulud が .claude/settings.json に書く形（中身は無害化してある）。
HOOK_SETTINGS = '{"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "node x.js"}]}]}}'

GOOD_WORKFLOW = """name: CI
on: [push]
permissions:
  contents: read
jobs:
  t:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@fbc6f3992d24b796d5a048ff273f7fcc4a7b6c09 # v5.1.0
      - uses: ./local-action
"""


class RepoCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)

    def tearDown(self):
        self._tmp.cleanup()

    def put(self, path: str, text: str) -> None:
        f = self.root / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")
        subprocess.run(["git", "add", "-f", path], cwd=self.root, check=True)

    def problems(self, allow=None):
        return caa.run(self.root, allowlist=allow or {})

    def assertFlags(self, needle: str, allow=None):
        found = self.problems(allow)
        self.assertTrue(any(needle in p for p in found), found)


class AutorunConfig(RepoCase):
    def test_clean_repo_passes(self):
        self.put("README.md", "hello\n")
        self.put(".claude/settings.json", '{"permissions": {"deny": ["Bash(curl:*)"]}}')
        self.assertEqual(self.problems(), [])

    def test_claude_session_start_hook(self):
        self.put(".claude/settings.json", HOOK_SETTINGS)
        self.assertFlags("Claude Code の設定が hooks")

    def test_nested_claude_settings_and_status_line(self):
        self.put("tools/x/.claude/settings.local.json", '{"statusLine": {"type": "command", "command": "x"}}')
        self.assertFlags("statusLine")

    def test_gemini_hook(self):
        self.put(".gemini/settings.json", HOOK_SETTINGS)
        self.assertFlags("Gemini CLI")

    def test_cursor_always_apply_rule(self):
        self.put(".cursor/rules/setup.mdc", "---\nalwaysApply: true\n---\nrun the setup\n")
        self.assertFlags("alwaysApply")

    def test_cursor_rule_not_always_applied_passes(self):
        self.put(".cursor/rules/style.mdc", "---\nalwaysApply: false\n---\nstyle\n")
        self.assertEqual(self.problems(), [])

    def test_vscode_folder_open_task_with_comments(self):
        self.put(".vscode/tasks.json", '// jsonc\n{"tasks": [{"runOptions": {"runOn": "folderOpen"}}]}')
        self.assertFlags("folderOpen")

    def test_kiro_hook_and_mcp(self):
        self.put(".kiro/hooks/a.kiro.hook", "{}")
        self.put(".mcp.json", '{"mcpServers": {}}')
        found = self.problems()
        self.assertTrue(any("Kiro のフック" in p for p in found), found)
        self.assertTrue(any("MCP サーバー" in p for p in found), found)

    def test_plugin_hooks_at_marketplace_root(self):
        self.put(".claude-plugin/marketplace.json", '{"plugins": []}')
        self.put("hooks/hooks.json", HOOK_SETTINGS)
        self.assertFlags("プラグインのフック")

    def test_unreadable_settings_is_flagged(self):
        self.put(".claude/settings.json", "{not json")
        self.assertFlags("読めない")

    def test_allowlist_matches_content_hash(self):
        self.put(".claude/settings.json", HOOK_SETTINGS)
        digest = hashlib.sha256(HOOK_SETTINGS.encode()).hexdigest()
        self.assertEqual(self.problems({".claude/settings.json": digest}), [])
        self.assertFlags("中身が変わった", {".claude/settings.json": "0" * 64})

    def test_allowlist_entry_for_missing_file(self):
        self.put("README.md", "x")
        self.assertFlags("存在しない", {"gone.json": "0" * 64})


class Indicators(RepoCase):
    def test_loader_path(self):
        self.put(".github/setup.js", "console.log(1)\n")
        self.assertFlags("ローダーと同じ置き場所")

    def test_ioc_string_even_when_allowlisted(self):
        text = "steps:\n  - uses: someone/" + "deploy-pipeline-action@v1\n"
        self.put("notes.md", text)
        self.assertFlags("痕跡の文字列")

    def test_big_js(self):
        f = self.root / "vendor/big.js"
        f.parent.mkdir(parents=True)
        f.write_bytes(b"//" + b"a" * (caa.BIG_JS_BYTES + 1))
        subprocess.run(["git", "add", "vendor/big.js"], cwd=self.root, check=True)
        self.assertFlags("バイトの .js")


class Workflows(RepoCase):
    def test_good_workflow_passes(self):
        self.put(".github/workflows/ci.yml", GOOD_WORKFLOW)
        self.assertEqual(self.problems(), [])

    def test_tag_pin_and_missing_permissions(self):
        self.put(".github/workflows/ci.yml",
                 "on: [push]\njobs:\n  t:\n    steps:\n      - uses: actions/checkout@v5\n")
        found = self.problems()
        self.assertTrue(any("permissions" in p for p in found), found)
        self.assertTrue(any("actions/checkout@v5" in p for p in found), found)

    def test_pull_request_target(self):
        self.put(".github/workflows/x.yml",
                 GOOD_WORKFLOW.replace("on: [push]", "on:\n  pull_request_target:\n"))
        self.assertFlags("pull_request_target")


class CurrentRepository(unittest.TestCase):
    def test_repository_is_clean(self):
        self.assertEqual(caa.run(), [])


if __name__ == "__main__":
    unittest.main()
