"""集約マークダウンのリーダー（intake.py）を確かめる。goalie は読むだけで、集約マークダウンに書き戻さない。"""
import io
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import intake
from intake_fixtures import configure, post_file, thread_file


class IntakeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.hub = self.base / "hub"
        self.public = self.base / "aggregated"
        self.private = self.base / "aggregated-private"
        self.public.mkdir()
        self.private.mkdir()
        thread_file(self.private, "heartbeat.md", [], count=0)
        configure(self.hub, [self.public], [self.private])

    def write(self, root, relative, text, *, encoding="utf-8", raw=None):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw if raw is not None else text.encode(encoding))
        return path

    def load(self):
        return intake.load(self.hub)

    def test_roots_come_from_goalie_json(self):
        self.assertEqual(intake.read_roots(self.hub), {"public": [self.public], "private": [self.private]})
        configure(self.hub, [], [])
        self.assertIsNone(intake.read_roots(self.hub))
        self.assertEqual(self.load(), ([], []))
        configure(self.hub, ["relative/path"], [])
        with self.assertRaisesRegex(ValueError, "絶対パス"):
            intake.read_roots(self.hub)
        configure(self.hub, [self.public], [self.public / "dm"])
        with self.assertRaisesRegex(ValueError, "重ねられません"):
            intake.read_roots(self.hub)

    def test_multi_post_file(self):
        path = thread_file(self.public, "teams/general/2026-12-19.md", [
            {"id": "m1", "thread_id": "t1", "posted_at": "2026-12-19T09:00:00+09:00", "author": "田中",
             "url": "https://teams.example/m1", "body": "見積りの締切を決めたいです。\n\n## 本文中の見出し\n続き"},
            {"id": "m2", "posted_at": "2026-12-19T09:05:00+09:00", "author": "佐藤", "needs_reply": "true",
             "body": "金曜でどうでしょう"},
        ], source="teams", scope="general", thread_id="t-file", channel="teams/general")
        items, warnings = self.load()
        self.assertEqual(warnings, [])
        self.assertEqual([item["identity"] for item in items], ["teams:general:m1", "teams:general:m2"])
        first, second = items
        self.assertEqual(first["body"], "見積りの締切を決めたいです。\n\n## 本文中の見出し\n続き")   # 属性の無い見出しは本文
        self.assertEqual((first["thread_id"], second["thread_id"]), ("t1", "t-file"))           # ファイルの所属を継ぐ
        self.assertEqual((first["author"], first["url"], first["channel"]), ("田中", "https://teams.example/m1", "teams/general"))
        self.assertTrue(second["needs_reply"])
        self.assertEqual(first["path"], str(path))
        self.assertEqual((first["visibility"], first["scope"], first["external_id"]), ("public", "general", "m1"))
        self.assertEqual(first["posted_at"], "2026-12-19T09:00:00+09:00")

    def test_single_post_file(self):
        post_file(self.public, "mail/a.md", id="<abc@example.com>", source="mail", scope="me@example.com",
                  author="山田", title="見積りの件", due_at="2026-12-24", body="添付の通りです")
        [item], warnings = self.load()
        self.assertEqual(warnings, [])
        self.assertEqual(item["identity"], "mail:me@example.com:<abc@example.com>")
        self.assertEqual((item["title"], item["due_at"], item["body"]), ("見積りの件", "2026-12-24", "添付の通りです"))
        self.assertEqual(item["channel"], "mail")   # channel が無ければ置き場所からのフォルダ

    def test_missing_required_fields_are_skipped_with_warnings(self):
        self.write(self.public, "no-front.md", "# ただのメモ\n")
        self.write(self.public, "no-scope.md", "---\nschema_version: 1\nsource: teams\nvisibility: public\n---\n")
        self.write(self.public, "future.md", "---\nschema_version: 9\nsource: teams\nscope: x\nvisibility: public\n---\n")
        thread_file(self.public, "t.md", [
            {"id": "ok", "posted_at": "2026-12-19T09:00:00+09:00", "author": "田中", "body": "読める"},
            {"id": "no-author", "posted_at": "2026-12-19T09:00:00+09:00", "body": "書き手なし"},
            {"id": "no-body", "posted_at": "2026-12-19T09:00:00+09:00", "author": "田中"},
            {"id": "bad-time", "posted_at": "きのう", "author": "田中", "body": "日時が読めない"},
        ])
        items, warnings = self.load()
        self.assertEqual([item["external_id"] for item in items], ["ok"])
        reasons = {(Path(w["path"]).name, w["post"]): w["reason"] for w in warnings}
        self.assertIn("frontmatter がありません", reasons[("no-front.md", "")])
        self.assertIn("scope がありません", reasons[("no-scope.md", "")])
        self.assertIn("schema_version 9 は読めません", reasons[("future.md", "")])
        self.assertTrue(any(post.endswith("") and "author がありません" in reason for (_, post), reason in reasons.items()))
        self.assertTrue(any("本文 がありません" in reason for reason in reasons.values()))
        self.assertTrue(any("日時を読めません" in reason for reason in reasons.values()))
        self.assertEqual(len(warnings), 6)

    def test_private_in_public_place_is_not_read(self):
        post_file(self.public, "dm.md", id="d1", visibility="private", body="非共有の本文")
        thread_file(self.public, "mixed.md", [
            {"id": "p1", "posted_at": "2026-12-19T09:00:00+09:00", "author": "田中", "body": "共有"},
            {"id": "p2", "posted_at": "2026-12-19T09:00:00+09:00", "author": "田中", "visibility": "private",
             "body": "非共有の投稿"},
        ])
        items, warnings = self.load()
        self.assertEqual([item["external_id"] for item in items], ["p1"])
        self.assertEqual(len(warnings), 2)
        self.assertTrue(all("非共有" in warning["reason"] for warning in warnings))
        self.assertNotIn("非共有の本文", json.dumps([items, warnings], ensure_ascii=False))

    def test_public_in_private_place_is_treated_as_private(self):
        thread_file(self.public, "heartbeat.md", [], count=0)
        post_file(self.private, "dm.md", id="d1", visibility="public", body="DM")
        [item], warnings = self.load()
        self.assertEqual((item["visibility"], item["place"], warnings), ("private", "private", []))

    def test_heartbeat_is_per_scope_and_zero_is_success(self):
        path = thread_file(self.public, "empty.md", [], count=0, scope="a")
        self.assertEqual(self.load(), ([], []))
        thread_file(self.public, "past.md", [], scope="b", count=0, updated_at="2000-01-01T00:00:00Z")
        items, warnings = self.load()
        self.assertEqual(items, [])
        self.assertEqual(len(warnings), 1)
        self.assertIn("teams / b", warnings[0]["reason"])
        path.unlink()
        self.assertTrue(any("teams / a" in w["reason"] for w in self.load()[1]))
        (self.public / "past.md").unlink()
        self.assertTrue(self.load()[1])

    def test_scope_and_delimiters(self):
        for n, (scope, ident) in enumerate([("a", "x"), ("b", "x"), ("a:c", "x"), ("a", "c:x")]):
            post_file(self.public, f"{n}.md", scope=scope, id=ident)
        self.assertEqual(len({i["identity"] for i in intake.scan(self.hub)}), 4)

    def test_older_observation_cannot_undo_edit_or_deletion(self):
        def write(day, **attrs):
            post_file(self.public, "a.md", id="x", observed_at=f"2026-12-{day}T00:00:00Z", **attrs)
            return self.load()
        self.assertEqual(write(21, body="編集")[0][0]["body"], "編集")
        self.assertFalse(write(20, deleted=True)[0])
        self.assertTrue(write(22, deleted=True)[0][0]["deleted"])
        for day in (21, 22):
            rows, warnings = write(day, body="過去")
            self.assertEqual(rows, [])
            self.assertIn("古い版", warnings[0]["reason"])
        self.assertEqual(write(23, body="復元")[0][0]["body"], "復元")

    def test_explicit_delete_only(self):
        thread_file(self.public, "t.md", [
            {"id": "m1", "posted_at": "2026-12-19T09:00:00+09:00", "author": "田中", "deleted": "true"},
            {"id": "m2", "posted_at": "2026-12-19T09:00:00+09:00", "author": "田中", "body": "残る"},
        ])
        items, warnings = self.load()
        self.assertEqual(warnings, [])
        removed = {item["external_id"]: item for item in items}["m1"]
        self.assertEqual((removed["status"], removed["body"], removed["deleted"]), ("removed", "", True))

    def test_version_hash_is_per_post(self):
        posts = [{"id": "m1", "posted_at": "2026-12-19T09:00:00+09:00", "author": "田中", "body": "一つめ"},
                 {"id": "m2", "posted_at": "2026-12-19T09:05:00+09:00", "author": "佐藤", "body": "二つめ"}]
        thread_file(self.public, "t.md", posts, updated_at="2026-12-19T10:00:00+09:00", count="2")
        before = {item["identity"]: item["content_hash"] for item in self.load()[0]}
        posts[1]["body"] = "二つめ（編集）"
        thread_file(self.public, "t.md", posts, updated_at="2026-12-19T11:00:00+09:00", count="2")
        after = {item["identity"]: item["content_hash"] for item in self.load()[0]}
        self.assertEqual(before["teams:general:m1"], after["teams:general:m1"])        # 稼働の印や他の投稿の編集では変わらない
        self.assertNotEqual(before["teams:general:m2"], after["teams:general:m2"])
        posts[0]["assignee"] = "self"
        thread_file(self.public, "t.md", posts, updated_at="2026-12-19T11:00:01+09:00", count="2")
        self.assertNotEqual(after["teams:general:m1"], {i["identity"]: i["content_hash"] for i in self.load()[0]}["teams:general:m1"])

    def test_unresolved_id_is_skipped(self):
        thread_file(self.public, "t.md", [
            {"id": "未確定", "posted_at": "2026-12-19T09:00:00+09:00", "author": "田中", "body": "衝突"},
            {"heading": "ID なし", "thread_id": "t", "posted_at": "2026-12-19T09:00:00+09:00", "author": "田中",
             "body": "ID が無い"},
        ])
        items, warnings = self.load()
        self.assertEqual(items, [])
        self.assertEqual(len(warnings), 2)
        self.assertTrue(all("採番しません" in warning["reason"] for warning in warnings))

    def test_format_variations(self):
        text = ("---\r\nschema_version: \"1\"\r\nsource: teams\r\nscope: general\r\nvisibility: public\r\nupdated_at: 2099-01-01T00:00:00Z\r\n---\r\n"
                "## 投稿\r\nPost-ID: m1\r\n日時: 2026-12-19T09:00:00Z\r\nAuthor: 田中\r\n\r\n本文\r\n二行目\r\n"
                "## 次\r\nmessage_id: m2\r\ndate: 2026-12-19T09:01:00+09:00\r\nauthor: 佐藤\r\n\r\n返信\r\n")
        self.write(self.public, "bom.md", "", raw=b"\xef\xbb\xbf" + text.encode("utf-8"))
        items, warnings = self.load()
        self.assertEqual(warnings, [])
        self.assertEqual([(i["external_id"], i["author"], i["body"]) for i in items],
                         [("m1", "田中", "本文\n二行目"), ("m2", "佐藤", "返信")])
        lf = text.replace("\r\n", "\n").encode("utf-8")
        hashes = [item["content_hash"] for item in items]
        self.write(self.public, "bom.md", "", raw=lf)
        self.assertEqual([item["content_hash"] for item in self.load()[0]], hashes)   # 改行や BOM の違いは版を変えない

    def test_same_id_in_two_files_keeps_newest_and_private_wins(self):
        post_file(self.public, "a.md", id="m1", posted_at="2026-12-19T09:00:00+09:00", body="古い")
        post_file(self.private, "b.md", id="m1", posted_at="2026-12-19T10:00:00+09:00", body="新しい")
        [item], _ = self.load()
        self.assertEqual((item["body"], item["visibility"]), ("新しい", "private"))

    def test_marks_overlay_only_on_same_body_and_never_override(self):
        post_file(self.public, "a.md", id="m1", body="来週までにお願いします")
        post_file(self.public, "b.md", id="m2", body="確認ください", due_at="2026-12-31")
        [first, second] = self.load()[0]
        ledger = self.hub / intake.MARKS_LEDGER
        ledger.parent.mkdir(parents=True, exist_ok=True)
        ledger.write_text(json.dumps({"version": 2, "marks": {
            "teams:general:m1": {"body_hash": first["body_hash"], "assignee": "self", "due_at": "2026-12-25", "needs_reply": True},
            "teams:general:m2": {"body_hash": second["body_hash"], "due_at": "2026-12-20", "assignee": "self"},
        }}), encoding="utf-8")
        before = (self.public / "a.md").read_bytes()
        first, second = intake.scan(self.hub)
        self.assertEqual((first["assignee"], first["due_at"], first["needs_reply"]), ("self", "2026-12-25", True))
        self.assertEqual((second["due_at"], second["assignee"]), ("2026-12-31", "self"))   # 集約側の値が優先
        self.assertEqual((self.public / "a.md").read_bytes(), before)                      # 書き戻さない
        post_file(self.public, "a.md", id="m1", body="来週までにお願いします（訂正）")
        first = intake.scan(self.hub)[0]
        self.assertEqual((first["assignee"], first["due_at"], first["needs_reply"]), ("", "", False))   # 本文が変われば外す

    def test_private_names_and_hidden_folders_are_skipped(self):
        post_file(self.public, "secrets.md", id="s1")
        post_file(self.public, ".hidden/a.md", id="h1")
        post_file(self.public, "ok.md", id="ok")
        self.assertEqual([item["external_id"] for item in intake.scan(self.hub)], ["ok"])

    def test_duplicate_visibility_and_private_list(self):
        path = post_file(self.public, "bad.md", id="x")
        path.write_text(path.read_text().replace("id:", "Visibility: private\nid:"))
        post_file(self.private, "dm.md", id="dm", body="秘密")
        rows, warnings = self.load()
        self.assertEqual([r["external_id"] for r in rows], ["dm"])
        self.assertIn("非共有", warnings[0]["reason"])
        for flags in ([], ["--include-private"]):
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                self.assertEqual(intake.main(["--dir", str(self.hub), "list", *flags]), 0)
            self.assertEqual("秘密" in out.getvalue(), bool(flags))

    def test_equal_rank_conflict_and_naive_time(self):
        stamp = "2026-12-19T09:00:00Z"
        post_file(self.public, "a.md", id="x", observed_at=stamp)
        self.assertTrue(self.load()[0])
        post_file(self.public, "a.md", id="x", observed_at=stamp, body="変更")
        self.assertFalse(self.load()[0])
        post_file(self.public, "b.md", id="x", observed_at=stamp)
        post_file(self.public, "c.md", id="y", posted_at=stamp[:-1])
        rows, warnings = self.load()
        self.assertFalse(rows)
        self.assertEqual(len(warnings), 2)

    def test_minimal_deletion(self):
        post_file(self.public, "a.md", id="x", deleted=True, author="", posted_at="", body="")
        [row], warnings = self.load()
        self.assertTrue(row["deleted"])
        self.assertFalse(warnings)

    def test_cli_list_and_check(self):
        post_file(self.public, "ok.md", id="ok")
        self.write(self.public, "bad.md", "---\nschema_version: 1\n---\n")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(intake.main(["--dir", str(self.hub), "list"]), 0)
        self.assertEqual([item["identity"] for item in json.loads(out.getvalue())], ["teams:general:ok"])
        self.assertIn("1 件", err.getvalue())
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(intake.main(["--dir", str(self.hub), "check"]), 1)
        self.assertIn("bad.md", out.getvalue())
        self.assertIn("source・scope・visibility がありません", out.getvalue())


if __name__ == "__main__":
    unittest.main()
