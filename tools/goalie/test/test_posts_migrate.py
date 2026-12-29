"""Frontmatter format and explicit migration through the public CLI."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import posts
import posts_migrate

STAMP = "2026-12-29T10:00:00+09:00"


def legacy(records, *, count=True, source="teams", scope="general", visibility="public"):
    header = f"---\nschema_version: 1\nsource: {source}\nscope: {scope}\nvisibility: {visibility}\nupdated_at: {STAMP}\n"
    if count:
        header += f"count: {len(records)}\n"
    return header + "---\n" + "".join(
        "# " + title + "\n\n<!-- post " + json.dumps({"id": ident, "at": STAMP, "author": "書き手", **fields}, ensure_ascii=False)
        + " -->\n\n" + body + "\n\n" for title, ident, fields, body in records)


class PostsMigrateTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.path = self.root / "nested" / "a.md"
        self.path.parent.mkdir()

    def run_cli(self, *args):
        return subprocess.run([sys.executable, str(Path(posts.__file__).with_name("goalie.py")), "posts", "migrate",
                               "--dir", str(self.root), *args], capture_output=True, text=True, encoding="utf-8")

    def rows(self, path=None, place="public"):
        reader = posts._FileReader({"teams": "public", "mail": "public"})
        posts._read_file(path or self.path, self.root, place, reader)
        return reader

    def test_roundtrip_recursive_preview_apply_idempotent(self):
        data = legacy([
            ("一", "p1", {"container": "project/general", "share": "public", "url": "https://example.test/1",
                         "custom": {"a": 2}}, '本文\n## 通常見出し\n```md\n## [post:2]\n<!-- post {"id":"fake"} -->\n```'),
            ("二", "p2", {"container": "project/general", "share": "public", "thread_id": "t1"}, "返信"),
        ]).encode()
        data = b"\xef\xbb\xbf" + data.replace(b"\n", b"\r\n")
        self.path.write_bytes(data)
        unrelated = self.root / "notes.md"
        unrelated.write_text("# notes\n", encoding="utf-8")
        before = self.rows().record()
        preview = self.run_cli()
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertIn("変換候補: 1", preview.stdout)
        self.assertEqual(self.path.read_bytes(), data)
        applied = self.run_cli("--apply")
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertIn("変換済み: 1", applied.stdout)
        after = self.path.read_bytes()
        self.assertNotEqual(after, data)
        self.assertTrue(after.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\n", after.replace(b"\r\n", b""))
        self.assertEqual(self.rows().record(), before)
        self.assertEqual(unrelated.read_text(encoding="utf-8"), "# notes\n")
        raw, body = posts.parse_frontmatter(after.decode("utf-8-sig").replace("\r\n", "\n"))
        array = json.loads(raw["posts"][0])
        self.assertEqual(array[0]["custom"], {"a": 2})
        self.assertEqual(array[0]["channel"], "project/general")
        self.assertEqual(array[0]["visibility"], "public")
        self.assertIn('<!-- post {"id":"fake"} -->', body)
        self.assertEqual(self.run_cli("--apply").returncode, 0)
        self.assertEqual(self.path.read_bytes(), after)
        report = posts.inventory_places({"public": [self.root]}, {"teams": "public"})
        self.assertEqual(report["posts"], 2)

    def test_count_absent_mail_and_deletion_version(self):
        data = legacy([
            ("mail", "m1", {"subject": "件名", "share": "private", "to": ["a", "b"]}, "本文"),
            ("deleted", "m2", {"deleted": True, "share": "private"}, ""),
        ], count=False, source="mail", scope="outlook", visibility="private").encode()
        self.path.write_bytes(data)
        self.assertEqual(self.run_cli("--apply").returncode, 0)
        raw, _ = posts.parse_frontmatter(self.path.read_text(encoding="utf-8"))
        self.assertEqual(raw["count"], "2")
        rows = [op[2] for op in self.rows(place="private").ops if op[0] == "item"]
        self.assertEqual([r["external_id"] for r in rows], ["m1", "m2"])
        self.assertEqual((rows[0]["title"], rows[0]["to"], rows[0]["visibility"]), ("件名", "a, b", "private"))
        self.assertTrue(rows[1]["deleted"])

    def test_invalid_or_ambiguous_files_are_not_modified(self):
        base = legacy([("a", "id", {}, "body")])
        for text in (base.replace("count: 1", "count: 2"),
                     base.replace('"author": "書き手"', '"author": ""'),
                     base.replace('"id": "id"', '"id": "id", "id": "other"'),
                     base.replace(" -->", " ->"), base + "\n```\n<!-- post {} -->\n",
                     base + "\n## [post:2] collision\n",
                     base.replace("schema_version: 1", "schema_version: 2")):
            with self.subTest(text=text):
                self.path.write_text(text, encoding="utf-8")
                before = self.path.read_bytes()
                self.assertEqual(self.run_cli("--apply").returncode, 1)
                self.assertEqual(self.path.read_bytes(), before)

    def test_frontmatter_rejects_broken_sections_and_restricts_private(self):
        data = legacy([("a", "id", {"share": "private"}, "body"),
                       ("b", "id2", {"share": "public"}, "other")]).encode()
        converted = posts_migrate.convert(data, self.path, self.root).decode()
        for malformed in (converted.replace("## [post:2]", "## [post:3]"),
                          converted.replace("count: 2", "count: 3"),
                          converted.replace("schema_version: 1", "schema_version: 9"),
                          converted.replace('"visibility":"private"', '"visibility":"private","share":"public"').replace("## [post:2]", "## [post:3]")):
            self.path.write_text(malformed, encoding="utf-8")
            reader = self.rows()
            self.assertIn("teams:general:id", reader.restricted)
            self.assertFalse(any(op[0] == "item" for op in reader.ops))
        self.path.write_text(converted, encoding="utf-8")
        reader = self.rows()
        self.assertIn("teams:general:id", reader.restricted)
        self.assertEqual([op[2]["external_id"] for op in reader.ops if op[0] == "item"], ["id2"])

    def test_link_and_concurrent_edit_not_overwritten(self):
        source = self.root / "real.txt"
        source.write_text(legacy([("a", "id", {}, "body")]), encoding="utf-8")
        try:
            self.path.symlink_to(source)
        except OSError:
            self.skipTest("symlinks unavailable")
        self.assertEqual(self.run_cli("--apply").returncode, 0)
        self.assertTrue(self.path.is_symlink())
        real = source.read_bytes()
        self.path.unlink()
        self.path.write_bytes(real)
        before = self.path.stat()
        self.path.write_bytes(real + b"change")
        with self.assertRaises(ValueError):
            posts_migrate._replace(self.path, real, b"replacement", before)
        self.assertEqual(self.path.read_bytes(), real + b"change")
