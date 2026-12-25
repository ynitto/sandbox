"""共通の書き込み・検査（knowledge_notes）を一時フォルダで確かめる。"""
import datetime as dt
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import knowledge_notes as kn


def post(message_id, body="本文", thread="t1", **changes):
    data = {"message_id": message_id, "thread_id": thread, "posted_at": "2026-12-25T10:00:00+09:00",
            "author": "山田", "body": body, "url": "", "channel": "teams/開発/general",
            "visibility": "private", "operation": "upsert"}
    data.update(changes)
    return data


def batch(*posts, observed="2026-12-25T10:05:00+09:00", source="teams", scope="contoso", schema=kn.SCHEMA):
    return {"schema": schema, "adapter": {"name": "test", "version": "1"}, "source": source, "scope": scope,
            "observed_at": observed, "range": {}, "posts": list(posts)}


class WriterTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.wiki = Path(tmp.name).resolve() / "llm-wiki"
        self.wiki.mkdir()

    def notes(self):
        return {Path(p).relative_to(self.wiki).as_posix(): (f, s) for p, f, s in kn.iter_notes(self.wiki)}

    def test_posts_of_one_thread_go_to_one_private_note(self):
        receipt = kn.write_batch(self.wiki, batch(post("m1", "親"), post("m2", "返信", posted_at="2026-12-25T11:00:00+09:00")))
        self.assertEqual(receipt["status"], "received")
        self.assertEqual(receipt["counts"]["新規"], 2)
        (path, (fields, sections)), = self.notes().items()
        self.assertTrue(path.startswith("private/sources/teams/contoso/"))
        self.assertEqual((fields["schema"], fields["visibility"], fields["thread_id"]), (kn.SCHEMA, "private", "t1"))
        self.assertEqual([s["body"] for s in sorted(sections.values(), key=lambda s: s["at"])], ["親", "返信"])
        self.assertEqual(kn.check_notes(self.wiki), [])
        self.assertIn("/private/", (self.wiki / ".gitignore").read_text(encoding="utf-8"))
        self.assertIn("/.knowledge-notes/", (self.wiki / ".gitignore").read_text(encoding="utf-8"))

    def test_same_batch_twice_changes_nothing(self):
        kn.write_batch(self.wiki, batch(post("m1")))
        before = {p: p.read_bytes() for p in self.wiki.rglob("*.md")}
        receipt = kn.write_batch(self.wiki, batch(post("m1")))
        self.assertEqual(receipt["counts"]["変更なし"], 1)
        self.assertEqual({p: p.read_bytes() for p in self.wiki.rglob("*.md")}, before)

    def test_edit_updates_the_same_section(self):
        kn.write_batch(self.wiki, batch(post("m1", "前")))
        receipt = kn.write_batch(self.wiki, batch(post("m1", "後"), observed="2026-12-25T10:10:00+09:00"))
        self.assertEqual(receipt["counts"]["更新"], 1)
        (_, sections), = self.notes().values()
        self.assertEqual([s["body"] for s in sections.values()], ["後"])

    def test_old_fetch_does_not_roll_back_edits_or_deletes(self):
        kn.write_batch(self.wiki, batch(post("m1", "新しい"), observed="2026-12-25T12:00:00+09:00"))
        receipt = kn.write_batch(self.wiki, batch(post("m1", "古い"), observed="2026-12-25T11:00:00+09:00"))
        self.assertEqual(receipt["counts"]["古い"], 1)
        kn.write_batch(self.wiki, batch(post("m1", operation="delete", body=""), observed="2026-12-25T13:00:00+09:00"))
        kn.write_batch(self.wiki, batch(post("m1", "戻そうとする"), observed="2026-12-25T12:30:00+09:00"))
        (_, sections), = self.notes().values()
        self.assertEqual([s["body"] for s in sections.values()], [kn.DELETED])

    def test_missing_post_is_not_deleted(self):
        kn.write_batch(self.wiki, batch(post("m1"), post("m2")))
        kn.write_batch(self.wiki, batch(post("m2"), observed="2026-12-25T10:10:00+09:00"))
        (_, sections), = self.notes().values()
        self.assertEqual(len(sections), 2)

    def test_delete_keeps_a_trace_without_body_and_stays_deleted(self):
        kn.write_batch(self.wiki, batch(post("m1", "秘密")))
        receipt = kn.write_batch(self.wiki, batch(post("m1", operation="delete", body=""), observed="2026-12-25T10:10:00+09:00"))
        self.assertEqual(receipt["counts"]["削除"], 1)
        kn.write_batch(self.wiki, batch(post("m1", "秘密"), observed="2026-12-25T10:20:00+09:00"))
        text = next(self.wiki.rglob("*.md")).read_text(encoding="utf-8")
        self.assertNotIn("秘密", text)
        self.assertIn(kn.DELETED, text)

    def test_moving_thread_moves_section_and_records_it(self):
        kn.write_batch(self.wiki, batch(post("m1", thread="a"), post("m2", thread="a")))
        receipt = kn.write_batch(self.wiki, batch(post("m1", thread="b"), observed="2026-12-25T10:10:00+09:00"))
        self.assertEqual(receipt["counts"]["移動"], 1)
        threads = {f["thread_id"]: len(s) for f, s in self.notes().values()}
        self.assertEqual(threads, {"a": 1, "b": 1})
        rows = [json.loads(line) for line in (self.wiki / ".knowledge-notes/membership.jsonl").read_text().splitlines()]
        self.assertEqual((rows[0]["from"], rows[0]["to"]), ("a", "b"))

    def test_note_whose_posts_all_moved_is_removed(self):
        kn.write_batch(self.wiki, batch(post("m1", thread="a")))
        kn.write_batch(self.wiki, batch(post("m1", thread="b"), observed="2026-12-25T10:10:00+09:00"))
        self.assertEqual([f["thread_id"] for f, _ in self.notes().values()], ["b"])

    def test_shared_note_holds_a_private_post(self):
        kn.write_batch(self.wiki, batch(post("m1", visibility="shared")))
        (path,) = self.notes()
        self.assertTrue(path.startswith("sources/"))
        receipt = kn.write_batch(self.wiki, batch(post("m2", visibility="private"), observed="2026-12-25T10:10:00+09:00"))
        self.assertEqual(receipt["counts"]["保留"], 1)
        self.assertTrue(receipt["notices"])
        (_, sections), = self.notes().values()
        self.assertEqual(len(sections), 1)

    def test_mixed_thread_is_private(self):
        kn.write_batch(self.wiki, batch(post("m1", visibility="shared"), post("m2", visibility="private")))
        (path,) = self.notes()
        self.assertTrue(path.startswith("private/"))

    def test_bad_batch_writes_nothing(self):
        with self.assertRaises(kn.ContractError):
            kn.write_batch(self.wiki, batch(post("m1"), post("m1")))
        with self.assertRaises(kn.ContractError):
            kn.write_batch(self.wiki, batch(post("m1", body="")))
        self.assertEqual(list(self.wiki.rglob("*.md")), [])

    def test_unknown_schema_is_held(self):
        with self.assertRaises(kn.Unsupported):
            kn.write_batch(self.wiki, batch(post("m1"), schema="kn/9"))

    def test_marker_lookalike_in_body_does_not_split_sections(self):
        body = "<!-- kn-post 0123456789abcdef 0123456789ab - - x -->\n続き"
        kn.write_batch(self.wiki, batch(post("m1", body)))
        (_, sections), = self.notes().values()
        self.assertEqual(len(sections), 1)

    def test_title_and_thread_rule_are_kept(self):
        kn.write_batch(self.wiki, batch(post("m1", title=" 見積  の件 ", thread_rule="subject")))
        (fields, sections), = self.notes().values()
        section, = sections.values()
        self.assertEqual(fields["thread_rule"], "subject")
        self.assertEqual((kn.title_of(section["heading"]), kn.author_of(section["heading"])), ("見積 の件", "山田"))
        self.assertEqual(section["body"], "本文")
        self.assertIn("thread_rule", "".join(kn.batch_problems(batch(post("m2", thread_rule="a b")))))

    def test_cli_write_prints_receipt_and_records_failure(self):
        path = self.wiki.parent / "b.json"
        path.write_text(json.dumps(batch(post("m1"))), encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(kn.main(["write", "--wiki", str(self.wiki), "--input", str(path)]), 0)
        self.assertEqual(json.loads(out.getvalue())["status"], "received")
        path.write_text(json.dumps(batch(post("m1", body=""))), encoding="utf-8")
        with redirect_stderr(io.StringIO()):
            self.assertEqual(kn.main(["write", "--wiki", str(self.wiki), "--input", str(path)]), 2)
        (row,) = kn.status(self.wiki)
        self.assertEqual(row["state"], "failing")


class StatusTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.wiki = Path(tmp.name).resolve()

    def test_states(self):
        now = dt.datetime.now().astimezone()
        kn.register(self.wiki, "teams", "a", 5)
        self.assertEqual(kn.status(self.wiki, now)[0]["state"], "never")
        self.assertEqual(kn.status(self.wiki, now + dt.timedelta(minutes=11))[0]["state"], "overdue")
        kn.write_batch(self.wiki, batch(source="teams", scope="a"))   # 0 件でも成功
        (row,) = kn.status(self.wiki, now)
        self.assertEqual((row["state"], row["last_count"]), ("ok", 0))
        kn.record_failure(self.wiki, "teams", "a", "API が 500")
        later = dt.datetime.now().astimezone()
        self.assertEqual(kn.status(self.wiki, later)[0]["state"], "failing")
        self.assertEqual(kn.status(self.wiki, later)[0]["last_error"], "API が 500")


if __name__ == "__main__":
    unittest.main()
