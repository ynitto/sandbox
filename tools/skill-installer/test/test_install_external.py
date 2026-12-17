"""install_external.py の単体テスト（標準ライブラリだけ）。

    python -m unittest test_install_external.py -v

Windows / Mac のパス処理は platform・環境変数を差し替えて確かめる。ネットワークは使わない。
"""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path, PureWindowsPath
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import install_external as ie  # noqa: E402


class AdaptSkillMdTest(unittest.TestCase):
    def test_name_follows_folder(self):
        text = "---\nname: Draw IO\ndescription: x\n---\nbody\n"
        out, notes = ie.adapt_skill_md(text, "drawio", Path("/h/.kiro/skills/drawio"), "kiro")
        self.assertIn("name: drawio\n", out)
        self.assertTrue(any("name" in n for n in notes))

    def test_long_description_is_cut_to_limit(self):
        desc = "あ" * 600 + "。" + "い" * 600
        text = f"---\nname: s\ndescription: {desc}\n---\n"
        out, _ = ie.adapt_skill_md(text, "s", Path("/x"), "copilot")
        line = next(ln for ln in out.splitlines() if ln.startswith("description:"))
        value = json.loads(line.split(":", 1)[1])
        self.assertLessEqual(len(value), ie.MAX_DESCRIPTION)
        self.assertTrue(value.endswith("。…"))

    def test_folded_description_is_read_as_text(self):
        lines = ["description: >", "  first line", "  second line"]
        self.assertEqual(ie._scalar_text(lines), "first line second line")

    def test_kiro_moves_unknown_keys_into_existing_metadata(self):
        text = ("---\nname: s\ndescription: d\nallowed-tools: Bash(x *)\n"
                "metadata:\n  version: \"1\"\nargument-hint: \"[file]\"\n---\nbody\n")
        out, notes = ie.adapt_skill_md(text, "s", Path("/x"), "kiro")
        fm = out.split("---")[1]
        self.assertIn("metadata:\n  version: \"1\"\n  allowed-tools: Bash(x *)\n  argument-hint: \"[file]\"", fm)
        self.assertNotIn("\nallowed-tools:", fm)
        self.assertEqual(len(notes), 2)

    def test_kiro_creates_metadata_for_block_values(self):
        text = "---\nname: s\ndescription: d\ntools:\n  - Read\n  - Grep\n---\n"
        out, _ = ie.adapt_skill_md(text, "s", Path("/x"), "kiro")
        self.assertIn("metadata:\n  tools:\n    - Read\n    - Grep", out)

    def test_copilot_keeps_unknown_keys(self):
        text = "---\nname: s\ndescription: d\nallowed-tools: Bash(x *)\n---\n"
        out, notes = ie.adapt_skill_md(text, "s", Path("/x"), "copilot")
        self.assertEqual(out, text)
        self.assertEqual(notes, [])

    def test_claude_skill_dir_becomes_real_path_on_windows(self):
        text = "---\nname: s\ndescription: d\n---\nrun python ${CLAUDE_SKILL_DIR}/scripts/a.py\n"
        win = PureWindowsPath(r"C:\Users\nitto\.kiro\skills\s")
        out, _ = ie.adapt_skill_md(text, "s", win, "kiro")
        self.assertIn("run python C:/Users/nitto/.kiro/skills/s/scripts/a.py", out)

    def test_missing_frontmatter_gets_one(self):
        out, _ = ie.adapt_skill_md("# hello\n", "hello", Path("/x"), "kiro")
        self.assertTrue(out.startswith("---\nname: hello\ndescription: "))

    def test_crlf_frontmatter(self):
        text = "---\r\nname: s\r\ndescription: d\r\n---\r\nbody\r\n"
        out, _ = ie.adapt_skill_md(text, "s", Path("/x"), "kiro")
        self.assertIn("name: s", out)
        self.assertTrue(out.endswith("body\r\n"))


class PathsTest(unittest.TestCase):
    def test_detect_os(self):
        with mock.patch("platform.system", return_value="Windows"):
            self.assertEqual(ie.detect_os(), "windows")
        with mock.patch("platform.system", return_value="Darwin"):
            self.assertEqual(ie.detect_os(), "mac")
        with mock.patch("platform.system", return_value="Linux"), \
                mock.patch("builtins.open", mock.mock_open(read_data="Linux 5.15 microsoft-standard-WSL2")):
            self.assertEqual(ie.detect_os(), "wsl")
        with mock.patch("platform.system", return_value="Linux"), \
                mock.patch("builtins.open", mock.mock_open(read_data="Linux 6.1 generic")):
            self.assertEqual(ie.detect_os(), "linux")

    def test_agent_homes(self):
        with mock.patch.object(ie, "user_home", return_value=Path("/home/n")), \
                mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("KIRO_HOME", None)
            self.assertEqual(ie.skill_dir("copilot", "drawio"), Path("/home/n/.copilot/skills/drawio"))
            self.assertEqual(ie.skill_dir("kiro", "drawio"), Path("/home/n/.kiro/skills/drawio"))
            self.assertEqual(ie.steering_file("rtk"), Path("/home/n/.kiro/steering/rtk.md"))
            with mock.patch.dict(os.environ, {"KIRO_HOME": "/opt/kiro"}):
                self.assertEqual(ie.skill_dir("kiro", "x"), Path("/opt/kiro/skills/x"))

    def test_drawio_candidates(self):
        with mock.patch.dict(os.environ, {"ProgramFiles": r"C:\Program Files",
                                          "LOCALAPPDATA": r"C:\Users\n\AppData\Local"}):
            win = [str(p) for p in ie.drawio_desktop_candidates("windows")]
        self.assertTrue(any("draw.io.exe" in p for p in win))
        self.assertEqual(ie.drawio_desktop_candidates("wsl"),
                         [Path("/mnt/c/Program Files/draw.io/draw.io.exe")])
        self.assertIn("draw.io.app", str(ie.drawio_desktop_candidates("mac")[0]))

    def test_drawio_install_command(self):
        with mock.patch.object(ie, "which", side_effect=lambda c: c in ("winget", "brew")):
            self.assertEqual(ie.drawio_install_command("windows")[:4], ["winget", "install", "--id", "JGraph.Draw"])
            self.assertEqual(ie.drawio_install_command("mac"), ["brew", "install", "--cask", "drawio"])
            self.assertIsNone(ie.drawio_install_command("linux"))
        with mock.patch.object(ie, "which", side_effect=lambda c: c == "winget.exe"):
            self.assertEqual(ie.drawio_install_command("wsl")[0], "winget.exe")


class HelpersTest(unittest.TestCase):
    def test_is_outdated(self):
        self.assertTrue(ie.is_outdated("1.2.3", "1.10.0"))
        self.assertFalse(ie.is_outdated("v1.3.0", "1.3.0"))
        self.assertIsNone(ie.is_outdated(None, "1.0.0"))

    def test_is_outdated_treats_missing_patch_as_zero(self):
        self.assertFalse(ie.is_outdated("1.2", "1.2.0"))
        self.assertFalse(ie.is_outdated("1.2.0", "1.2"))
        self.assertTrue(ie.is_outdated("1.2", "1.2.1"))
        self.assertFalse(ie.is_outdated("1.3", "1.2.9"))

    def test_version_boundaries(self):
        self.assertTrue(ie.is_outdated("1.2.0-rc.2", "1.2.0-rc.10"))
        self.assertTrue(ie.is_outdated("1.2.0-rc.1", "1.2"))
        self.assertFalse(ie.is_outdated("1.2.0", "1.2.0-beta"))
        self.assertFalse(ie.is_outdated("1.2+build.1", "1.2.0+build.2"))
        self.assertTrue(ie.is_outdated("1.2.0.1", "1.2.0.2"))
        for invalid in ("unknown", "1.2.x", "1.2..3", "x1.2", 123):
            self.assertIsNone(ie.is_outdated(invalid, "2.0"))

    def test_cli_preserves_prerelease(self):
        with mock.patch.object(ie, "which", return_value=True), \
                mock.patch.object(ie, "run", return_value=(0, "tool v1.2.0rc1\n")):
            current = ie.cli_version(["tool", "--version"])
        self.assertEqual(current, "1.2.0rc1")
        self.assertTrue(ie.is_outdated(current, "1.2.0"))

    def test_corrupt_lock_is_rebuilt(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(ie, "agent_home", return_value=Path(d)):
            ctx = ie.Ctx(agents=["kiro"])
            self.addCleanup(ctx.close)
            for raw in (b"\xff", b"{", b"[]"):
                (Path(d) / ie.LOCK_NAME).write_bytes(raw)
                ie.save_lock_entry("kiro", "a", {"version": "1.0"}, ctx)
                self.assertTrue(ie.lock_matches("kiro", "a", version="1.0"))

    def test_save_lock_entry_keeps_old_lock_when_write_fails(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            ctx = ie.Ctx(agents=["kiro"])
            self.addCleanup(ctx.close)
            with mock.patch.object(ie, "agent_home", return_value=home):
                ie.save_lock_entry("kiro", "a", {"version": "1.0.0"}, ctx)
                before = (home / ie.LOCK_NAME).read_text(encoding="utf-8")
                for target, method in ((ie.json, "load"), (ie.json, "dump"), (ie.os, "replace")):
                    with self.subTest(method=method), mock.patch.object(target, method, side_effect=OSError), \
                            self.assertRaises(OSError):
                        ie.save_lock_entry("kiro", "b", {"version": "2.0.0"}, ctx)
                    self.assertEqual((home / ie.LOCK_NAME).read_text(encoding="utf-8"), before)
                    self.assertEqual(sorted(p.name for p in home.iterdir()), [ie.LOCK_NAME])
                ie.save_lock_entry("kiro", "b", {"version": "2.0.0"}, ctx)
                self.assertEqual(set(ie.load_lock("kiro")), {"a", "b"})

    def test_safe_extract_rejects_traversal(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("repo-main/skills/a/SKILL.md", "ok")
            z.writestr("repo-main/../evil.txt", "bad")
        with zipfile.ZipFile(buf) as z, tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ValueError):
                ie.safe_extract(z, "repo-main/", Path(d))

    def test_safe_extract_ok(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("repo-main/skills/a/SKILL.md", "ok")
            z.writestr("repo-main/skills/a/scripts/x.py", "print(1)")
        with zipfile.ZipFile(buf) as z, tempfile.TemporaryDirectory() as d:
            self.assertEqual(ie.safe_extract(z, "repo-main/", Path(d)), 2)
            self.assertTrue((Path(d) / "skills/a/scripts/x.py").is_file())

    def test_empty_archive(self):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w"):
            pass
        ctx = ie.Ctx(agents=["kiro"])
        self.addCleanup(ctx.close)
        with mock.patch.object(ie, "which", return_value=None), \
                mock.patch.object(ie, "http_get", return_value=data.getvalue()), \
                self.assertRaises(ValueError):
            ie.fetch_repo_path("o/r", "main", "skills/demo", ctx, None)

    def test_obsidian_group(self):
        names = ie.expand_names(["obsidian", "drawio", "defuddle"])
        self.assertEqual(names[0], "obsidian-markdown")
        self.assertEqual(len(names), len(ie.OBSIDIAN_SKILLS) + 1)
        self.assertEqual(ie.parse_args(["--only", "obsidian"]).only, ["obsidian"])

    def test_args(self):
        a = ie.parse_args(["--agent", "kiro", "--only", "drawio", "rtk"])
        self.assertEqual((a.agent, a.only), ("kiro", ["drawio", "rtk"]))
        with self.assertRaises(SystemExit), mock.patch("sys.stderr", io.StringIO()):
            ie.parse_args(["--only", "headroom"])
        with self.assertRaises(SystemExit), mock.patch("sys.stderr", io.StringIO()):
            ie.parse_args(["--agent", "aider"])


class RepoSkillRevisionTest(unittest.TestCase):
    def test_branch_move_installs_the_revision_written_to_lock(self):
        requested, moved = "a" * 40, "b" * 40
        repo, path = "o/r", "skills/demo"
        spec = {"name": "demo", "repo": repo, "branch": "main", "path": path}

        def skill_text(body):
            return f"---\nname: demo\ndescription: demo\n---\n{body}\n"

        def git(cmd, **kwargs):
            if cmd[1] == "clone":
                dest = Path(cmd[-1]) / path
                dest.mkdir(parents=True)
                (dest / "SKILL.md").write_text(skill_text("moved branch"), encoding="utf-8")
                return 0, ""
            if cmd[3:] == ["rev-parse", "HEAD"]:
                return 0, moved + "\n"
            self.assertEqual(cmd[3], "sparse-checkout")
            return 0, ""

        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr(f"repo-{requested}/{path}/SKILL.md", skill_text("requested revision"))
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            ctx = ie.Ctx(agents=["copilot"])
            self.addCleanup(ctx.close)
            with mock.patch.object(ie, "user_home", return_value=home), \
                    mock.patch.object(ie, "remote_head", return_value=requested), \
                    mock.patch.object(ie, "which", return_value="git"), \
                    mock.patch.object(ie, "run", side_effect=git), \
                    mock.patch("sys.stdout", io.StringIO()), \
                    mock.patch.object(ie, "http_get", return_value=archive.getvalue()) as download:
                self.assertTrue(ie.install_repo_skill(spec, ctx))
            installed = home / ".copilot" / "skills" / "demo" / "SKILL.md"
            self.assertIn("requested revision", installed.read_text(encoding="utf-8"))
            download.assert_called_once_with(
                f"https://codeload.github.com/{repo}/zip/{requested}", timeout=120
            )
            lock = json.loads((home / ".copilot" / ie.LOCK_NAME).read_text(encoding="utf-8"))
            self.assertEqual(lock["demo"]["commit"], requested)


class RepoSkillIdempotencyTest(unittest.TestCase):
    """配布元の先頭が変わったときだけ入れ直すこと。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.home = root / "home"
        self.src = root / "src" / "skills" / "demo"
        self.src.mkdir(parents=True)
        (self.src / "SKILL.md").write_text("---\nname: demo\ndescription: d\nx-extra: 1\n---\nhi\n")
        self.spec = {"name": "demo", "repo": "o/r", "branch": "main", "path": "skills/demo"}
        self.patches = [
            mock.patch.object(ie, "user_home", return_value=self.home),
            mock.patch.object(ie, "fetch_repo_path", side_effect=self._fetch),
            mock.patch("sys.stdout", io.StringIO()),
        ]
        for p in self.patches:
            p.start()
        os.environ.pop("KIRO_HOME", None)
        self.fetches = 0

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def _fetch(self, *a, **k):
        self.fetches += 1
        return self.src

    def _install(self, head):
        ctx = ie.Ctx(agents=["copilot", "kiro"])
        with mock.patch.object(ie, "remote_head", return_value=head):
            ok = ie.install_repo_skill(self.spec, ctx)
        ctx.close()
        return ok

    def test_invalid_lock_entry(self):
        head = "a" * 40
        self.assertTrue(self._install(head))
        lock = self.home / ".kiro" / ie.LOCK_NAME
        for entry in (None, {"commit": 123}):
            with self.subTest(entry=entry):
                lock.write_text(json.dumps({"demo": entry}))
                self.assertTrue(self._install(head))
                self.assertEqual(json.loads(lock.read_text())["demo"]["commit"], head)

    def test_reject_source_links(self):
        self.assertTrue(self._install("a" * 40))
        target = self.home / "external"
        target.write_text("original")
        try:
            (self.src / "LICENSE").symlink_to(target)
        except OSError as exc:
            self.skipTest(str(exc))
        self.assertFalse(self._install("b" * 40))
        self.assertFalse((self.home / ".kiro/skills/demo/LICENSE").exists())
        self.assertEqual(target.read_text(), "original")

    def test_install_then_skip_then_update(self):
        self.assertTrue(self._install("a" * 40))
        self.assertEqual(self.fetches, 1)
        kiro_md = (self.home / ".kiro/skills/demo/SKILL.md").read_text()
        self.assertIn("metadata:\n  x-extra: 1", kiro_md)
        self.assertIn("x-extra: 1\n", (self.home / ".copilot/skills/demo/SKILL.md").read_text())
        self.assertTrue(self._install("a" * 40))
        self.assertEqual(self.fetches, 1)  # 最新なので取りに行かない
        self.assertTrue(self._install("b" * 40))
        self.assertEqual(self.fetches, 2)
        lock = json.loads((self.home / ".kiro" / ie.LOCK_NAME).read_text())
        self.assertEqual(lock["demo"]["commit"], "b" * 40)

    def test_unknown_head_keeps_installed(self):
        self._install("a" * 40)
        self.assertTrue(self._install(None))
        self.assertEqual(self.fetches, 1)


if __name__ == "__main__":
    unittest.main()
