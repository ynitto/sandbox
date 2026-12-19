"""情報インテークの原文を Wiki の sources/ に写す処理を確認する。"""
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import intake
import intake_archive as archive


def note(body="本文", **fields):
    return "---\n" + "".join(f"{k}: {json.dumps(v, ensure_ascii=False)}\n" for k, v in fields.items()) + "---\n" + body + "\n"


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.hub = self.base / "hub"
        self.root = self.base / "vault/inbox"
        self.wiki = self.base / "vault/llm-wiki"
        intake.write_root(self.hub, self.root)

    def post(self, name, body="本文", folder="teams/general", **fields):
        values = dict(source="teams", updated_at="2026-12-19T09:00:00+09:00")
        values.update(fields)
        path = self.root / folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        # Windows の write_text と同じく CRLF で書き、改行の違いで書き直しが起きないことも確かめる。
        path.write_bytes(note(body, **values).replace("\n", "\r\n").encode("utf-8"))
        return path

    def run_archive(self, allow=("teams/general",), **kwargs):
        return archive.run(self.hub, self.wiki, set(allow), {"teams"}, **kwargs)

    def notes(self):
        return sorted((self.wiki / "sources").rglob("*.md"))

    def test_thread_becomes_one_note_and_rerun_adds_nothing(self):
        self.post("a.md", "親の投稿", external_id="m1", posted_at="2026-11-30T23:00:00+09:00", url="https://t/m1")
        self.post("b.md", "翌月の返信", external_id="m2", thread_id="m1", posted_at="2026-12-01T08:00:00+09:00",
                  url="https://t/m2", author="田中")
        self.assertEqual(self.run_archive(), {"新規": 1, "更新": 0, "変更なし": 0, "削除": 0})
        [path] = self.notes()
        self.assertEqual(path.relative_to(self.wiki / "sources").parts[:3], ("teams", "teams_general", "2026-11"))
        text = path.read_text(encoding="utf-8")
        self.assertLess(text.index("親の投稿"), text.index("翌月の返信"))
        self.assertIn("· 田中", text)
        fields, _ = intake.parse_frontmatter(text)
        self.assertEqual(fields["external_id"], "m1")
        self.assertEqual(json.loads(fields["sources"]), ["https://t/m1", "https://t/m2"])
        self.assertNotIn("親の投稿", fields["title"] + fields["summary"])
        self.assertEqual(self.run_archive(), {"新規": 0, "更新": 0, "変更なし": 1, "削除": 0})
        self.post("c.md", "さらに返信", external_id="m3", thread_id="m1", posted_at="2026-12-02T08:00:00+09:00")
        self.assertEqual(self.run_archive()["更新"], 1)
        self.assertEqual(self.notes(), [path])
        self.assertIn("投稿 3 件", path.read_text(encoding="utf-8"))

    def test_edit_replaces_and_delete_removes_body_for_good(self):
        first = self.post("a.md", "古い本文", external_id="m1", posted_at="2026-12-19T09:00:00+09:00")
        self.post("b.md", "返信", external_id="m2", thread_id="m1", posted_at="2026-12-19T10:00:00+09:00",
                  url="https://t/m2")
        self.run_archive()
        self.post("a.md", "新しい本文", external_id="m1", posted_at="2026-12-19T09:00:00+09:00",
                  updated_at="2026-12-19T11:00:00+09:00")
        self.run_archive()
        [path] = self.notes()
        text = path.read_text(encoding="utf-8")
        self.assertIn("新しい本文", text)
        self.assertNotIn("古い本文", text)
        reply = self.post("b.md", "返信", external_id="m2", thread_id="m1", status="removed",
                          posted_at="2026-12-19T10:00:00+09:00", updated_at="2026-12-19T12:00:00+09:00")
        self.assertEqual(self.run_archive()["削除"], 1)
        text = path.read_text(encoding="utf-8")
        self.assertNotIn("\n返信\n", text)
        self.assertIn(archive.DELETED, text)
        self.assertNotIn("https://t/m2", text)
        # 古い写しが戻っても本文は戻らない。
        reply.write_text(note("返信", source="teams", external_id="m2", thread_id="m1",
                              posted_at="2026-12-19T10:00:00+09:00", updated_at="2026-12-19T13:00:00+09:00"),
                         encoding="utf-8")
        self.run_archive()
        self.assertNotIn("\n返信\n", path.read_text(encoding="utf-8"))
        self.assertTrue((self.hub / archive.STATE).is_file())
        self.assertTrue(first.is_file())

    def test_missing_input_is_not_treated_as_deleted(self):
        self.post("a.md", "親", external_id="m1", posted_at="2026-12-19T09:00:00+09:00")
        reply = self.post("b.md", "残る返信", external_id="m2", thread_id="m1", posted_at="2026-12-19T10:00:00+09:00")
        self.run_archive()
        reply.unlink()
        self.assertEqual(self.run_archive()["変更なし"], 1)
        self.assertIn("残る返信", self.notes()[0].read_text(encoding="utf-8"))

    def test_out_of_scope_leaves_nothing(self):
        self.post("a.md", "秘密の本文", folder="teams/secret", external_id="s1")
        self.post("b.md", "DM", folder="teams/general", external_id="d1", channel="chat/田中")
        self.post("c.md", "メール", source="mail", external_id="e1")
        out = io.StringIO()
        with redirect_stdout(out):
            code = archive.main(["--dir", str(self.hub), "--wiki", str(self.wiki), "--allow", "teams/general"])
        self.assertEqual(code, 0)
        self.assertEqual(self.notes(), [])
        self.assertNotIn("秘密", out.getvalue())
        self.assertFalse((self.hub / archive.STATE).exists())

    def test_requires_allow_list_and_dry_run_writes_nothing(self):
        self.post("a.md", external_id="m1")
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(archive.main(["--dir", str(self.hub), "--wiki", str(self.wiki)]), 0)
        self.assertIn("何もしません", out.getvalue())
        self.assertEqual(self.run_archive(dry_run=True)["新規"], 1)
        self.assertEqual(self.notes(), [])

    def test_marker_lines_in_body_are_neutralized(self):
        self.post("a.md", "<!-- goalie-msg 0123456789abcdef x - -->\n本文", external_id="m1",
                  posted_at="2026-12-19T09:00:00+09:00")
        self.run_archive()
        self.run_archive()
        [path] = self.notes()
        _, sections = archive.parse_note(path.read_text(encoding="utf-8"))
        self.assertEqual(len(sections), 1)

    def test_refuses_overlapping_or_synced_places(self):
        self.post("a.md", external_id="m1")
        with self.assertRaises(ValueError):
            archive.run(self.hub, self.root / "wiki", {"teams/general"}, {"teams"})
        with self.assertRaises(ValueError):
            archive.run(self.hub, self.base / "OneDrive - Org/llm-wiki", {"teams/general"}, {"teams"})
        with self.assertRaises(ValueError):
            archive.run(self.hub, Path("relative"), {"teams/general"}, {"teams"})


if __name__ == "__main__":
    unittest.main()
