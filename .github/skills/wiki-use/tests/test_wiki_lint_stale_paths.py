"""古いパス候補の検査を一時 Wiki で確認する。"""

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

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


class StalePathsTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        agent = self.root / ".claude"
        self.scripts = agent / "skills/wiki-use/scripts"
        shutil.copytree(SCRIPTS, self.scripts, ignore=shutil.ignore_patterns("__pycache__"))
        self.wiki = self.root / "wiki-root"
        self.page = self.wiki / "atom/test.md"
        self.page.parent.mkdir(parents=True)
        config = {"skill_configs": {"wiki-use": {"wiki_root": str(self.wiki)}}}
        (agent / "skill-registry.json").write_text(json.dumps(config), encoding="utf-8")

    def lint(self, body, *args, fields="", status=0):
        content = f"---\ntitle: test\nkind: atom\n{fields}---\n{body}\n"
        self.page.write_text(content, encoding="utf-8")
        env = {**os.environ, "HOME": str(self.root), "USERPROFILE": str(self.root),
               "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1",
               "KNOWLEDGE_STORE_VAULT_PY": str(self.root / "missing.py")}
        result = subprocess.run([sys.executable, str(self.scripts / "wiki_lint.py"), *args],
                                cwd=self.root, env=env, capture_output=True, encoding="utf-8")
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        self.assertEqual(self.page.read_text(encoding="utf-8"), content)
        return result.stdout + result.stderr

    def test_long_path_does_not_stop_lint(self):
        output = self.lint("atom/" + "a" * 300 + ".py tools/missing")
        self.assertIn("→ tools/missing（", output)

    def test_fix_warns_once(self):
        output = self.lint("参照は `tools/missing`。 (tools/missing).", "--fix")
        self.assertEqual(output.count("古いパス候補"), 1)
        self.assertIn(f"[WARN] 古いパス候補: {self.page.relative_to(self.wiki)} → tools/missing"
                      "（使う前に作業フォルダを一覧して現在の場所を確かめること。分からなければ作らずに聞くこと）", output)

    def test_absolute_and_home(self):
        absolute = self.root / "gone/file.py"
        output = self.lint(f"「{absolute}」、~/gone。 /single")
        self.assertEqual(output.count("古いパス候補"), 2)
        for path in (absolute, "~/gone"):
            self.assertIn(f"→ {path}（", output)

    def test_existing_paths(self):
        for base in (self.wiki, self.root, self.page.parent):
            (base / "docs").mkdir()
            (base / "docs" / base.name).touch()
        output = self.lint(f"docs/wiki-root docs/{self.root.name} docs/atom "
                           f"~/docs/{self.root.name} {self.page}")
        self.assertNotIn("古いパス候補", output)

    def test_store(self):
        with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
            import wiki_lint
        page = {"title": "test", "path": str(self.page)}
        note = {"body": "tools/gone atom/test.md", "frontmatter": {"files": ["tools/gone"]}}
        self.page.touch()
        with patch.object(wiki_lint, "require_store_root", return_value=self.wiki), \
                patch.object(wiki_lint, "store_pages", return_value=[page]), \
                patch.object(wiki_lint, "store_call", side_effect=[{"broken": []}, note]), \
                patch("sys.stdout", new_callable=io.StringIO) as output:
            wiki_lint.lint_store({}, False)
        self.assertEqual(output.getvalue().count("古いパス候補"), 1)
        self.assertIn("→ tools/gone（", output.getvalue())

    def test_extra_roots(self):
        for name in ("one", "two"):
            (self.root / name / "tools").mkdir(parents=True)
            (self.root / name / "tools" / name).touch()
        self.assertNotIn("古いパス候補", self.lint("tools/one tools/two", "--path-root", "one",
                                                 "--path-root", "two"))

    def test_exclusions(self):
        body = """```sh
tools/example
```
~~~python
/docs/example
~~~
https://example.org/tools/file.py [[docs/foo.md|tools/bar]]
tools/<name>/a.py tools/{name} tools/$VAR tools/%VAR% tools/*.py tools/a?.py
tools/.../file.py docs/… 2026/12/25 and/or
"""
        if os.name != "nt":
            body += r"C:\tools\gone.py C:/tools/gone.py"
        self.assertNotIn("古いパス候補", self.lint(body))

    def test_history(self):
        notes = "移した 移動済み 削除済み 削除した 旧パス 旧配置 移動した 移動して renamed removed deprecated 廃止 obsolete Moved deleted formerly"
        self.assertNotIn("古いパス候補", self.lint("\n".join(f"tools/foo {n}" for n in notes.split())))

    def test_frontmatter(self):
        fields = "sources:\n  - sources/missing.md\nfiles:\n  - lib/gone.py\n  - docs/a\nref: tools/b\n"
        output = self.lint("docs/a", fields=fields)
        self.assertIn("出典が見つかりません", output)
        self.assertEqual(output.count("古いパス候補"), 3)
        for path in ("lib/gone.py", "docs/a", "tools/b"):
            self.assertIn(f"→ {path}（", output)

    def test_invalid_root(self):
        self.assertIn("--path-root", self.lint("", "--path-root", "missing", status=2))

    def assert_paths(self, body, expected, **kwargs):
        output = self.lint(body, **kwargs)
        self.assertEqual(output.count("古いパス候補"), len(expected), output)
        for path in expected:
            self.assertIn(f"→ {path}（", output)

    def test_anchors_and_questions(self):
        (self.root / "docs").mkdir()
        (self.root / "docs/SCHEMA.md").touch()
        self.assert_paths("docs/SCHEMA.md#sources atom/test.md#手順 tools/gone.py? "
                          "Is the file docs/missing.md? tools/a?.py docs/lost.md#章",
                          ["tools/gone.py", "docs/missing.md", "docs/lost.md"])

    def test_markup(self):
        self.assert_paths("**tools/missing** *docs/gone.md* ~~lib/old.py~~ tools/*.py "
                          "<code>tools/gone.py</code> tools/<name>/a.py",
                          ["tools/missing", "docs/gone.md", "lib/old.py", "tools/gone.py"])

    def test_japanese(self):
        self.assert_paths("詳細はtools/old.pyを参照。tools/missingを更新した。"
                          "参照はtools/goalie/goalie.pyです。設定はlib/foo.pyにある atom/メモ.md",
                          ["tools/old.py", "tools/missing", "tools/goalie/goalie.py",
                           "lib/foo.py", "atom/メモ.md"])

    def test_domains(self):
        self.assert_paths("www.example.com/tools/file.py example.com/docs/readme.md "
                          "github.com/org/repo/blob/main/docs/a.md lib/foo.py", ["lib/foo.py"])

    def test_relative_files_and_extensions(self):
        paths = ["./script.py", "./README.md", "../notes.txt", "lib/main.rs",
                 "src/index.tsx", "data/table.jsonl"]
        paths.extend(f"lib/file.{ext}" for ext in "go jsx vue ipynb gif gz zip tar lock".split())
        self.assert_paths(" ".join(paths), paths)

    def test_windows_paths(self):
        paths = [r"docs\gone.md", r"tools\missing.py", r".\script.py", r"~\gone"]
        self.assert_paths(" ".join(paths) + r" atom\test.md", paths)
        with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
            import wiki_lint
        unc = r"\\server\share\file.py"
        self.assertEqual(list(wiki_lint.path_candidates(unc)), [unc])
        if os.name != "nt":
            self.assert_paths(unc, [])

    def test_missing_meta(self):
        with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
            import wiki_lint
        for meta in (None, []):
            warnings = wiki_lint.lint_paths(self.wiki, Path("atom/test.md"), meta, "tools/gone", ())
            self.assertEqual(len(warnings), 1)

    def test_current_paths(self):
        self.assert_paths("以前は別モジュールだったが、今は tools/current.py を使う。\nかつて docs/a",
                          ["tools/current.py", "docs/a"])

    def test_spaces(self):
        body = '"docs/my file.md"'
        fields = "ref: docs/other file.md\n"
        paths = ["docs/my file.md", "docs/other file.md"]
        self.assert_paths(body, paths, fields=fields)
        (self.root / "docs").mkdir()
        for path in paths:
            (self.root / path).touch()
        self.assert_paths(body, [], fields=fields)

    def test_existing_path_with_spaces_is_not_split(self):
        # `C:\Program Files\nodejs\node.exe` のように丸ごと実在するパスの断片を警告しない。
        node = self.root / "Program Files/nodejs/node.exe"
        node.parent.mkdir(parents=True)
        node.touch()
        (self.root / "docs/My Notes").mkdir(parents=True)
        (self.root / "docs/My Notes/a.md").touch()
        self.assert_paths(f"実行ファイルは `{node}`。メモは `docs/My Notes/a.md`。",
                          [], fields=f"tool: {node}\n")
        # 実在しないときは今までどおり断片を警告する。
        gone = self.root / "Gone Dir/nodejs/node.exe"
        self.assert_paths(f"`{gone}`", [str(self.root / "Gone")])

    def test_absolute_paths_need_existing_top_folder(self):
        # `/api/v1/users` のような URL パスは、先頭のフォルダが実在しないので候補にしない。
        top = Path(self.root.anchor) / self.root.parts[1]
        gone = top / "surely-gone-wiki-lint/file.py"
        self.assert_paths("API は `/api/v1/users` と /surely-missing-top/v2/items を呼ぶ。"
                          f"設定は {gone.as_posix()}", [gone.as_posix()])
