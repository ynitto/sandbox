"""情報インテークのルート設定・走査・書き込みを確認する。"""
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import intake


def note(**fields):
    return "---\n" + "".join(f"{k}: {v}\n" for k, v in fields.items()) + "---\nbody\n"


class IntakeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.hub = self.base / "hub"
        self.root = self.base / "inbox"

    def write(self, relative, text):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_read_and_write_root(self):
        self.assertIsNone(intake.read_root(self.hub))
        config = intake.write_root(self.hub, self.root)
        self.assertEqual(config, self.hub / ".goalie/intake.json")
        self.assertEqual(json.loads(config.read_text(encoding="utf-8")), {"root": str(self.root)})
        self.assertEqual(intake.read_root(self.hub), self.root)
        self.assertEqual([p.name for p in config.parent.iterdir()], ["intake.json"])
        for bad in ("[]", "{}", '{"root": ""}', '{"root": 1}', '{"root": "relative"}', "{"):
            with self.subTest(bad=bad):
                config.write_text(bad, encoding="utf-8")
                with self.assertRaises(ValueError):
                    intake.read_root(self.hub)

    def test_scan_recurses_free_form_folders_and_reads_identity(self):
        self.write("teams/general/2026/12/a.md", note(source="teams", external_id="m1", title='"会議: 準備"',
                                                       assignee="self", needs_reply="yes"))
        self.write("anything.md", note(title="手動"))
        self.write(".hidden/x.md", note(source="x", external_id="1"))
        self.write("teams/.draft.md", note(source="x", external_id="2"))
        self.write("teams/raw.txt", "text")
        (self.root / "bin.md").write_bytes(b"\0\1\2")
        outside = self.base / "outside.md"
        outside.write_text(note(source="x", external_id="3"), encoding="utf-8")
        (self.root / "link.md").symlink_to(outside)
        items = intake.scan(self.root)
        self.assertEqual(len(items), 2)
        teams = next(item for item in items if item["source"] == "teams")
        self.assertEqual(teams["identity"], "teams:m1")
        self.assertEqual(teams["title"], "会議: 準備")
        self.assertTrue(teams["needs_reply"])
        self.assertEqual(teams["assignee"], "self")
        manual = next(item for item in items if item["source"] == "")
        self.assertTrue(manual["identity"].startswith("hash:"))
        self.assertEqual(manual["identity"], "hash:" + manual["content_hash"])
        self.assertEqual(items, sorted(items, key=lambda item: item["identity"]))
        self.assertEqual(intake.scan(self.base / "missing"), [])

    def test_move_and_rename_keep_one_identity_and_newest_wins(self):
        old = self.write("teams/a.md", note(source="teams", external_id="m1", title="旧"))
        moved = self.root / "archive/2026/renamed.md"
        moved.parent.mkdir(parents=True)
        old.rename(moved)
        items = intake.scan(self.root)
        self.assertEqual([(item["identity"], item["path"]) for item in items], [("teams:m1", str(moved))])
        self.write("copy/a.md", note(source="teams", external_id="m1", title="新",
                                     updated_at="2026-12-18T10:00:00+09:00"))
        self.write("copy/b.md", note(source="teams", external_id="m1", title="古",
                                     updated_at="2026-12-01T10:00:00+09:00"))
        items = intake.scan(self.root)
        self.assertEqual([item["title"] for item in items], ["新"])

    def test_write_item_is_idempotent_and_atomic(self):
        fields = {"assignee": "self", "due_at": "2026-12-20", "needs_reply": True}
        path = intake.write_item(self.root, "teams/general", source="teams", external_id="AAM/1 2",
                                 title="件名\n2 行目", body="本文\n", fields=fields)
        self.assertEqual(path.parent, self.root / "teams/general")
        self.assertRegex(path.name, r"^AAM_1_2-[0-9a-f]{8}\.md$")
        self.assertIn('body_hash: "', path.read_text(encoding="utf-8"))
        self.assertNotIn("content_hash", path.read_text(encoding="utf-8"))
        first = path.read_bytes()
        again = intake.write_item(self.root, "teams/general", source="teams", external_id="AAM/1 2",
                                  title="件名\n2 行目", body="本文\n", fields=fields)
        self.assertEqual(again, path)
        self.assertEqual(path.read_bytes(), first)
        self.assertEqual(sorted(p.name for p in path.parent.iterdir()), [path.name])
        [item] = intake.scan(self.root)
        self.assertEqual((item["identity"], item["title"], item["status"], item["due_at"]),
                         ("teams:AAM/1 2", "件名 2 行目", "open", "2026-12-20"))
        self.assertTrue(item["needs_reply"])
        intake.write_item(self.root, "teams/general", source="teams", external_id="AAM/1 2",
                          title="件名", body="本文\n", fields={"status": "done"})
        self.assertEqual(intake.scan(self.root)[0]["status"], "done")
        fallback = intake.write_item(self.root, "", source="manual", external_id="//", title="t", body="b")
        self.assertEqual(fallback.parent, self.root)
        self.assertRegex(fallback.name, r"^[0-9a-f]{16}\.md$")

    def test_write_item_rejects_escaping_subfolder(self):
        for subfolder in ("../out", "a/../../out", str(self.base / "abs")):
            with self.subTest(subfolder=subfolder), self.assertRaises(ValueError):
                intake.write_item(self.root, subfolder, source="s", external_id="1", title="t", body="b")
        self.assertFalse((self.base / "out").exists())

    def test_write_item_rejects_symlinked_subfolder(self):
        outside = self.base / "outside"
        outside.mkdir()
        self.root.mkdir()
        try:
            (self.root / "teams").symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"symlink unsupported: {exc}")
        for subfolder in ("teams", "teams/general"):
            with self.subTest(subfolder=subfolder), self.assertRaises(ValueError):
                intake.write_item(self.root, subfolder, source="s", external_id="1", title="t", body="b")
        self.assertEqual(list(outside.iterdir()), [])

    def test_write_item_filenames_do_not_collide(self):
        paths = {intake.write_item(self.root, "", source="teams", external_id=external_id, title="t", body="b")
                 for external_id in ("AAM/1", "AAM_1", "AAM 1")}
        paths.add(intake.write_item(self.root, "", source="mail", external_id="AAM/1", title="t", body="b"))
        self.assertEqual(len(paths), 4)
        self.assertEqual(len(intake.scan(self.root)), 4)

    def test_scan_skips_private_names(self):
        self.write("credentials.md", note(source="x", external_id="1"))
        self.write("api-key.md", note(source="x", external_id="2"))
        self.write("server.key.md", note(source="x", external_id="3"))
        self.write("secrets/a.md", note(source="x", external_id="4"))
        self.write("notes.md", note(source="x", external_id="5"))
        self.assertEqual([item["identity"] for item in intake.scan(self.root)], ["x:5"])

    def test_unclosed_frontmatter_falls_back_to_hash(self):
        self.write("open.md", "---\nsource: teams\nexternal_id: m1\nbody without closing\n")
        [item] = intake.scan(self.root)
        self.assertEqual(item["identity"], "hash:" + item["content_hash"])
        self.assertEqual((item["source"], item["title"]), ("", "open"))

    def test_cli_write_and_list(self):
        body = self.base / "body.txt"
        body.write_text("本文", encoding="utf-8")
        self.assertEqual(intake.main(["--dir", str(self.hub), "list"]), 0)
        with redirect_stdout(io.StringIO()), patch("sys.stderr", io.StringIO()):
            self.assertEqual(intake.main(["--dir", str(self.hub), "write", "--source", "jira", "--external-id",
                                          "P-1", "--title", "t", "--body-file", str(body)]), 1)
        intake.write_root(self.hub, self.root)
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(intake.main(["--dir", str(self.hub), "write", "--subfolder", "jira/p", "--source", "jira",
                                          "--external-id", "P-1", "--title", "t", "--needs-reply",
                                          "--body-file", str(body)]), 0)
        written = Path(out.getvalue().strip())
        self.assertEqual(written.parent, self.root / "jira/p")
        self.assertRegex(written.name, r"^P-1-[0-9a-f]{8}\.md$")
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(intake.main(["--dir", str(self.hub), "list"]), 0)
        [item] = json.loads(out.getvalue())
        self.assertEqual((item["identity"], item["needs_reply"]), ("jira:P-1", True))


if __name__ == "__main__":
    unittest.main()
