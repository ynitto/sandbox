"""BOM/LF normalization is independent of aggregate metadata and opt-in only."""
from contextlib import redirect_stderr, redirect_stdout
import io
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import posts
import posts_normalize
import setup_wizard

BOM = b"\xef\xbb\xbf"
DATA = '''---
schema_version: 1
source: teams
scope: general
count: 1
---

# 本文

<!-- post {"id":"id","at":"2026-12-29T10:00:00+09:00","author":"書き手","container":"general","share":"public","additional":{"custom":1}} -->

原文。
```md
<!-- post {"id":"fake"} -->
```
'''.encode("utf-8")


class PostsNormalizeTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.path = self.root / "nested" / "a.md"
        self.path.parent.mkdir()

    def run_cli(self, *args, action="normalize"):
        return subprocess.run([sys.executable, str(Path(posts.__file__).with_name("goalie.py")), "posts", action,
                               "--dir", str(self.root), *args], capture_output=True, text=True, encoding="utf-8")

    def run_wizard(self, *answers):
        menu = str(next(i for i, (mode, _) in enumerate(setup_wizard.MODES, 1)
                        if mode == "posts-normalize"))
        screen = io.StringIO()
        with patch.object(sys, "stdin", SimpleNamespace(isatty=lambda: True)), \
                patch("builtins.input", side_effect=[menu, *answers]) as prompt, \
                patch.object(setup_wizard.Wizard, "run", side_effect=AssertionError("not setup")), \
                redirect_stdout(screen), redirect_stderr(screen):
            code = setup_wizard.main([])
        self.assertEqual(prompt.call_count, len(answers) + 1)
        return code, screen.getvalue()

    def read_record(self):
        reader = posts._FileReader({"teams": "public"})
        posts._read_file(self.path, self.root, "public", reader)
        return reader.record()

    def test_recursive_preview_apply_repeat_and_metadata_preserved(self):
        data = BOM + DATA.replace(b"\n", b"\r\n")
        self.path.write_bytes(data)
        # A second Markdown need not be a valid Goalie aggregate. Its metadata is not parsed.
        deep = self.path.parent / "deep"
        deep.mkdir()
        arbitrary = deep / "日本語.MD"
        arbitrary.write_bytes(BOM + b"# notes\r\n<!-- post {broken -->\rplain\n")
        plain = self.root / "plain.md"
        plain.write_bytes(DATA)
        ignored = deep / "credentials.md"
        ignored.write_bytes(data)
        other = deep / "data.txt"
        other.write_bytes(data)
        before = self.read_record()
        code, screen = self.run_wizard(f'"{self.root}"', "")
        self.assertEqual(code, 130)
        self.assertIn("変換候補: 2", screen)
        self.assertEqual(self.path.read_bytes(), data)
        result = self.run_cli("--apply")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("変換済み: 2", result.stdout)
        self.assertEqual(self.path.read_bytes(), DATA)
        self.assertEqual(arbitrary.read_bytes(), b"# notes\n<!-- post {broken -->\nplain\n")
        self.assertEqual(self.read_record(), before)
        self.assertEqual(plain.read_bytes(), DATA)
        self.assertEqual(ignored.read_bytes(), data)
        self.assertEqual(other.read_bytes(), data)
        mtime = self.path.stat().st_mtime_ns
        self.assertEqual(self.run_wizard(str(self.root))[0], 0)
        self.assertEqual(self.path.stat().st_mtime_ns, mtime)
        self.assertEqual(self.run_cli("--apply", action="migrate").returncode, 2)

    def test_normalize_checks_and_repairs_unclosed_final_fence(self):
        for marker in (b"```", b"~~~~", b"````"):
            with self.subTest(marker=marker):
                raw = DATA.replace(b"count: 1\n", b"").replace(b"```md\n<!-- post", marker + b"md\n<!-- post")
                # 末尾のフェンスだけ未終端。別投稿を含まない実本文。
                raw = raw[:raw.index(b"<!-- post {\"id\":\"fake\"} -->")] + b"code"
                self.path.write_bytes(raw)
                preview = self.run_cli()
                self.assertEqual(preview.returncode, 0, preview.stderr)
                self.assertIn("コードフェンス補完候補: 1", preview.stdout)
                self.assertEqual(self.path.read_bytes(), raw)
                self.assertTrue(any(op[0] == "warn" for op in self.read_record()["ops"]))
                self.assertEqual(self.run_cli("--apply").returncode, 0)
                expected = raw + b"\n" + marker + b"\n"
                self.assertEqual(self.path.read_bytes(), expected)
                rows = self.read_record()["ops"]
                self.assertFalse(any(op[0] == "warn" for op in rows))
                self.assertEqual(len([op for op in rows if op[0] == "item"]), 1)
                self.assertEqual(self.run_cli("--apply").returncode, 0)
                self.assertEqual(self.path.read_bytes(), expected)

    def test_normalize_ambiguous_cross_post_fence_holds_entire_file(self):
        raw = BOM + DATA.replace(b"```\n", b"").replace(b"count: 1\n", b"") + b'\n# next\n<!-- post {"id":"next"} -->\nbody\n'
        self.path.write_bytes(raw)
        for args in ((), ("--apply",)):
            result = self.run_cli(*args, "--details")
            self.assertEqual(result.returncode, 1)
            self.assertIn("コードフェンス保留: 1", result.stdout)
            self.assertIn("a.md", result.stdout)
            self.assertNotIn('{"id":"next"}', result.stdout)
            self.assertEqual(self.path.read_bytes(), raw)

    def test_normalize_never_repairs_across_other_boundary_formats(self):
        prefix = b"---\nschema_version: 1\nsource: teams\nscope: general\n---\n# old\n```md\ncode\n"
        for tail in (b"## [post:2] next\nbody", b"## next\nid: b\n\nbody"):
            data = prefix + tail
            with self.subTest(tail=tail), self.assertRaises(posts_normalize.FenceHeld):
                posts_normalize.normalize(data)
        # Frontmatter fields may contain a literal fence; do not modify those bytes.
        header = b"---\ntitle: ```\n---\nbody\n"
        self.assertIsNone(posts_normalize.normalize(header))
        with self.assertRaises(posts_normalize.FenceHeld):
            posts_normalize.normalize(b"---\nmissing end\n```md\nbody")
        # Truly closed fences with a quoted example are not affected.
        self.assertIsNone(posts_normalize.normalize(DATA))

    def test_html_comment_internal_fence_is_ignored_by_normalize(self):
        raw = DATA + b"<!-- comment\n```md\ntext\n-->\n"
        self.path.write_bytes(raw)
        preview = self.run_cli("--details")
        self.assertEqual(preview.returncode, 0, preview.stdout)
        self.assertIn("コードフェンス補完候補: 0", preview.stdout)
        self.assertIn("コードフェンス保留: 0", preview.stdout)
        self.assertEqual(self.run_cli("--apply").returncode, 0)
        self.assertEqual(self.path.read_bytes(), raw)
        # コメント終了後の本物のフェンスは補完される。
        tail = raw + b"~~~~js\ncode"
        self.path.write_bytes(tail)
        self.assertEqual(self.run_cli("--apply").returncode, 0)
        self.assertEqual(self.path.read_bytes(), tail + b"\n~~~~\n")
        broken = raw + b"<!-- not closed\n```md\n"
        self.path.write_bytes(broken)
        self.assertEqual(self.run_cli("--apply").returncode, 1)
        self.assertEqual(self.path.read_bytes(), broken)

    def test_normalize_wizard_repairs_fence_but_preserves_metadata(self):
        raw = DATA.replace(b"count: 1\n", b"")
        raw = raw[:raw.index(b"<!-- post {\"id\":\"fake\"} -->")] + b"code\n"
        self.path.write_bytes(raw)
        code, out = self.run_wizard(str(self.root), "")
        self.assertEqual(code, 130)
        self.assertIn("コードフェンス補完候補: 1", out)
        self.assertEqual(self.path.read_bytes(), raw)
        code, out = self.run_wizard(str(self.root), "y")
        self.assertEqual(code, 0)
        self.assertIn("コードフェンス補完済み: 1", out)
        self.assertEqual(self.path.read_bytes(), raw + b"```\n")

    def test_wizard_apply_holds_bad_utf8_and_invalid_root(self):
        self.path.write_bytes(BOM + DATA)
        broken = self.root / "bad.md"
        broken.write_bytes(b"\xff\xfe\r\n")
        code, screen = self.run_wizard(str(self.root), "y")
        self.assertEqual(code, 1)
        self.assertIn("変換済み: 1", screen)
        self.assertIn("保留: 1", screen)
        self.assertEqual(self.path.read_bytes(), DATA)
        self.assertEqual(broken.read_bytes(), b"\xff\xfe\r\n")
        self.assertEqual(self.run_wizard(str(self.root / "missing"))[0], 1)
        self.assertEqual(self.run_wizard("")[0], 130)

    def test_links_and_concurrent_edit_not_overwritten(self):
        source = self.root / "real.txt"
        source.write_bytes(BOM + DATA)
        try:
            self.path.symlink_to(source)
        except OSError:
            self.skipTest("symlinks unavailable")
        self.assertEqual(self.run_cli("--apply").returncode, 0)
        self.assertTrue(self.path.is_symlink())
        self.assertEqual(source.read_bytes(), BOM + DATA)
        self.path.unlink()
        self.path.write_bytes(BOM + DATA)
        link = self.root / "link"
        link.symlink_to(self.path.parent, target_is_directory=True)
        self.assertEqual(self.run_wizard(str(link))[0], 1)
        self.assertEqual(self.path.read_bytes(), BOM + DATA)
        identity = self.path.stat()
        self.path.write_bytes(BOM + DATA + b"changed")
        with self.assertRaises(ValueError):
            posts_normalize._replace(self.path, BOM + DATA, DATA, identity)
        self.assertEqual(self.path.read_bytes(), BOM + DATA + b"changed")

    def test_legacy_converter_is_not_installed_and_is_detected(self):
        self.assertNotIn("posts_migrate.py", setup_wizard.GOALIE_MODULES)
        self.assertIn("posts_normalize.py", setup_wizard.GOALIE_MODULES)
        self.assertIn("posts_migrate", setup_wizard.OLD_MODULES)
        self.assertTrue(setup_wizard.old_cli_invocation("python", ["goalie.py", "posts", "migrate", "--apply"]))
        self.assertFalse(setup_wizard.old_cli_invocation("python", ["goalie.py", "posts", "normalize", "--apply"]))
