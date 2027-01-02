"""集約マークダウンのリーダー（posts.py）を確かめる。goalie は読むだけで、集約マークダウンに書き戻さない。"""
import io
import json
import os
import time
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import posts
from posts_fixtures import configure, post_file, thread_file


class PostsTests(unittest.TestCase):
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

    def test_mass_warning_diagnostics_and_today_are_bounded(self):
        # 39,244 件を同じファイルで検出した場合でも、Dagu・Today に本文や全 ID を出さない。
        path = self.public / "private-name.md"
        path.touch()
        warnings = [
            dict(kind="conflict", path=str(path), post=f"id-{i}", identity=f"id-{i}",
                 reason="private-text", **({"other_path": "confidential.md"} if i % 2 else {}))
            for i in range(39242)
        ]
        warnings += [dict(kind="stale", path=str(path), post="old-id", identity="old-id",
                          reason="private-text"),
                     dict(kind="fields", path=str(path), post="bad-id", identity="bad-id",
                          reason="private-text")]
        records = {}
        from types import SimpleNamespace
        with patch.object(posts.Path, "stat", return_value=SimpleNamespace(st_mtime_ns=5)) as stat:
            self.assertTrue(posts._record_warnings(records, warnings, {"public": [self.public]}))
        self.assertEqual(stat.call_count, 1)
        self.assertEqual(sum(row["count"] for row in records.values()), 39244)
        err = io.StringIO()
        with redirect_stderr(err):
            posts.report_warnings(warnings, "vault")
        line = err.getvalue()
        self.assertEqual(len(line.splitlines()), 1)
        self.assertIn("39244 件", line)
        self.assertIn("今回の集約同士）: 19621 件", line)
        self.assertIn("前回受理した版台帳との比較）: 19621 件", line)
        self.assertIn("古い版: 1 件", line)
        self.assertIn("必須項目不足: 1 件", line)
        self.assertNotIn("private-", line)
        self.assertNotIn("confidential.md", line)
        self.assertNotIn("id-", line)
        ledger = self.hub / ".goalie/discovery/intake-versions.json"
        ledger.parent.mkdir(parents=True, exist_ok=True)
        ledger.write_text(json.dumps({"warnings": records}), encoding="utf-8")
        today = posts.warning_lines(self.hub)
        self.assertEqual(len(today), 6)
        self.assertEqual("\n".join(today).count("元の投稿と版日時を照合"), 1)
        self.assertIn("同一版の競合（39242 件", "\n".join(today))
        self.assertNotIn("private-", "\n".join(today))
        out = io.StringIO()
        with patch.object(posts, "load", return_value=([], warnings)), \
                patch.object(posts, "inventory", side_effect=AssertionError("棚卸し不要")), redirect_stdout(out):
            self.assertEqual(posts.main(["check", "--dir", str(self.hub), "--summary"]), 1)
        self.assertEqual(len(out.getvalue().splitlines()), 1)
        self.assertIn("39244 件", out.getvalue())
        self.assertNotIn("id-", out.getvalue())
        self.assertNotIn("private-", out.getvalue())
        with patch.object(posts, "load", return_value=([], [])), redirect_stdout(out := io.StringIO()):
            self.assertEqual(posts.main(["check", "--dir", str(self.hub), "--summary"]), 0)
        self.assertIn("警告: 0 件", out.getvalue())

    def test_today_warns_without_echoing_broken_ledger(self):
        ledger = posts._scope_ledger_path(self.hub)
        ledger.parent.mkdir(parents=True, exist_ok=True)
        for body in ("hidden", '{"warnings": ["hidden"]}'):
            ledger.write_text(body, encoding="utf-8")
            [line] = posts.warning_lines(self.hub)
            self.assertIn("読み取れません", line)
            self.assertNotIn("hidden", line)
            self.assertEqual(ledger.read_text(encoding="utf-8"), body)

    def test_legacy_config_does_not_enable_reading_or_sharing(self):
        path = self.hub / posts.CONFIG
        old = {"public": [str(self.public)], "sources": {"teams": "private"},
               "me": ["A"], "allow_private_copilot": True, "unused": 1}
        path.write_text(json.dumps({"intake": old}))
        self.assertIsNone(posts.read_roots(self.hub))
        self.assertEqual(posts.read_config(self.hub), {"me": ["A"], "sources": {"teams": "private"}})
        for a, b in ((True, False), (False, True), (True, True)):
            old["allow_private_copilot"] = a
            current = {"public": [str(self.public), "/extra"], "private": ["/private"],
                       "sources": {"teams": "public", "mail": "public"}, "allow_private_copilot": b}
            path.write_text(json.dumps({"intake": old, "posts": current}))
            block = posts.read_config(self.hub)
            self.assertEqual(block["public"], [str(self.public)])
            self.assertEqual(block["private"], ["/private"])
            self.assertEqual(block["sources"], {"teams": "private", "mail": "private"})
            self.assertIs(block["allow_private_copilot"], a and b)
        path.write_text(json.dumps({"intake": {"public": [str(self.public)], "sources": {"teams": "private"}},
                                    "posts": {"public": [str(self.public)], "sources": {"teams": "public"},
                                              "allow_private_copilot": True}}))
        self.assertIs(posts.read_config(self.hub)["allow_private_copilot"], True)
        path.write_text(json.dumps({"intake": {"allow_private_copilot": False},
                                    "posts": {"public": [str(self.public)]}}))
        self.assertIs(posts.read_config(self.hub)["allow_private_copilot"], False)
        path.write_text(json.dumps({"intake": {"public": [str(self.public)]},
                                    "posts": {"public": [str(self.public)]}}))
        self.assertNotIn("allow_private_copilot", posts.read_config(self.hub))

    def test_mixed_places_normalize_and_keep_private_copies(self):
        data = {"posts": {"public": ["C:/A", "C:/B"], "private": ["C:/P", "C:/Q"]},
                "intake": {"public": [r"C:\A", "C:/C"], "private": ["C:/P/", "C:/R"]}}
        for migrate in (False, True):
            block = posts.config_block(data, migrate=migrate)
            self.assertEqual(block["public"], ["C:/A"])
            self.assertEqual(block["private"], ["C:/P", "C:/Q", "C:/R"])
        post_file(self.public, "a.md", id="x")
        post_file(self.private, "b.md", id="x")
        old = posts.read_config(self.hub)
        current = dict(old, private=[], public=[self.public.as_posix() + "/"])
        (self.hub / posts.CONFIG).write_text(json.dumps({"intake": old, "posts": current}))
        self.assertEqual(posts.model_items(self.hub), [])

    def test_mixed_explicit_empty_names_stop_marking(self):
        # 呼び名の明示の空配列は停止指定。和集合で失わない（どちら向きでも、移行時も）。
        import stages
        places = {"public": ["/pub"], "private": ["/priv"]}
        for empty, named in (("intake", "posts"), ("posts", "intake")):
            data = {empty: dict(places, me=[]), named: dict(places, me=["A"])}
            for migrate in (False, True):
                self.assertEqual(posts.config_block(data, migrate=migrate)["me"], [])
            self.assertNotIn("marking", [spec[0] for spec in stages.slow_stages(self.hub, data)])
        # 片方に me が無いだけなら、もう一方の呼び名を使う。
        data = {"intake": dict(places), "posts": dict(places, me=["A"])}
        self.assertEqual(posts.config_block(data)["me"], ["A"])

    def test_unmigrated_check_and_list(self):
        for data in ({"intake": {}}, {"intake": {}, "posts": {}}):
            (self.hub / posts.CONFIG).write_text(json.dumps(data))
            for command in ("check", "list"):
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    self.assertEqual(posts.main([command, "--dir", str(self.hub)]), int(command == "check"))
                warning = (out if command == "check" else err).getvalue()
                self.assertIn("intake", warning)
                self.assertIn("goalie system setup を再実行", warning)
                if command == "list":
                    self.assertEqual(json.loads(out.getvalue()), [])

    def write(self, root, relative, text, *, encoding="utf-8", raw=None):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw if raw is not None else text.encode(encoding))
        return path

    def load(self):
        return posts.load(self.hub)

    def test_guard_priority_consent_and_snapshot(self):
        post_file(self.public, "a.md", id="a")
        post_file(self.private, "b.md", id="b")
        post_file(self.public, "c.md", id="c", deleted=True)
        a, b, c = ["teams:general:" + x for x in "abc"]
        with patch.object(posts, "load_with_private_ids", wraps=posts.load_with_private_ids) as load:
            snapshot = posts.guard_snapshot(self.hub)

            def check(ids, **kwargs):
                return posts.guard(self.hub, iter(ids), snapshot=snapshot, **kwargs)

            self.assertEqual(check([a, "absent"]), "missing")
            self.assertEqual(check([a, "absent"], hashes={a: "wrong"}), "stale")
            self.assertEqual(check(["absent", c]), "stale")
            self.assertEqual(check(["absent", c, b]), "private")
            self.assertEqual(check([a], recorded="private"), "private")
            for field in ("content_hash", "body_hash"):
                self.assertEqual(check([a], hashes={a: snapshot["items"][a][field]}), "ok")
            load.assert_called_once_with(self.hub)
        config = self.hub / posts.CONFIG
        data = json.loads(config.read_text())
        data["posts"]["allow_private_copilot"] = True
        config.write_text(json.dumps(data))
        # 共有として作ったものは、渡す設定でも出典が非共有に変われば止める。
        self.assertEqual(posts.guard(self.hub, [b], recorded="public"), "private")
        for key, recorded in [(a, "private"), (b, "private"), (b, None)]:
            self.assertEqual(posts.guard(self.hub, [key], recorded=recorded), "ok")
            self.assertEqual(posts.guard(self.hub, [key], recorded=recorded, shared=True), "private")
        self.assertEqual(posts.guard(self.hub, [b], hashes={b: "wrong"}), "stale")

    def test_guard_misplaced_and_private_ledger_without_items(self):
        warnings = [{"identity": "x", "kind": "misplaced"}]
        with patch.object(posts, "load_with_private_ids", return_value=([], warnings, {"y"})):
            for key in ("x", "y"):
                self.assertEqual(posts.guard(self.hub, [key]), "private")

    def test_guard_unavailable_and_evidence(self):
        self.assertEqual(posts.guard(self.base, ["x"]), "missing")
        (self.hub / posts.CONFIG).write_text("{")
        self.assertEqual(posts.guard(self.hub, ["x"]), "missing")
        self.assertEqual(posts.guard(self.hub, [], recorded="private"), "ok")
        row = {"evidence": [{"kind": "post_assigned", "locations": ["a", "b"]},
                            {"kind": "other", "locations": ["c"]}]}
        self.assertEqual(posts.proposal_identities(row), ["a", "b"])

    def test_audit_broken_private(self):
        for i, attrs in enumerate([{"count": 2}, {"count": ""}, {"schema_version": 9},
                                   {"visibility": "bad"}, {"scope": ""}, {}, {"author": ""}]):
            key = str(i)
            post_file(self.public, key + ".md", id=key)
            if i < 5:
                thread_file(self.private, key + ".md", [{"id": key, "heading": "HIDDEN", "body": "SECRET"}], **attrs)
            else:
                path = post_file(self.private, key + ".md", id=key, body="SECRET", **attrs)
                if i == 5:
                    path.write_text(path.read_text().replace("\n---\n", "\n"))
        items, warnings, ids = posts.load_with_private_ids(self.hub)
        self.assertEqual(ids, {f"teams:general:{i}" for i in range(7)})
        self.assertEqual([(row["external_id"], row["visibility"]) for row in items], [("6", "private")])
        self.assertNotRegex(str(warnings), "HIDDEN|SECRET")
        for path in self.private.glob("[0-9].md"):
            path.unlink()
        self.assertEqual({item["visibility"] for item in self.load()[0]}, {"private"})

    def test_audit_unclosed_thread_and_invalid_encoding(self):
        for name in ("unclosed", "invalid"):
            post_file(self.public, name + ".md", id=name)
        path = thread_file(self.private, "bad.md", [{"heading": "ONE", "id": "unclosed", "body": "SECRET"},
                                                     {"heading": "TWO", "id": "second", "body": "SECRET"}])
        path.write_text(path.read_text().replace("\n---\n", "\n"))
        path = post_file(self.private, "invalid.md", id="invalid", title="TITLE")
        path.write_bytes(path.read_bytes().replace(b"TITLE", b"\xff"))
        items, warnings, ids = posts.load_with_private_ids(self.hub)
        self.assertEqual(ids, {"teams:general:" + name for name in ("unclosed", "second", "invalid")})
        self.assertFalse(items)
        self.assertNotRegex(str(warnings), "ONE|TWO|SECRET")

    def test_audit_sources(self):
        import event_list as fe
        import knowledge_digest as kd
        post_file(self.public, "p.md", source="Teams", id="a")
        post_file(self.private, "p.md", source="TEAMS", id="a")
        self.assertEqual([(i["identity"], i["visibility"]) for i in self.load()[0]],
                         [("teams:general:a", "private")])
        seen_scopes = {}
        root = self.base / "Mixed_Case"
        post_file(root, "x.md", source="Teams_Chat", id="a")
        posts.read_places({"private": [root]}, seen_scopes=seen_scopes)
        self.assertEqual(list(seen_scopes), [str(root).replace(":", "%3A") + ":teams-chat:general"])
        row = dict(source=" Teams_Chat ", scope="X", thread_id="a", visibility="private")
        for key in (fe.event_key, kd.unit_of):
            self.assertEqual(key(row), key(dict(row, source="teams-chat")))
        self.assertEqual(fe.learning_scope(" Test_Feed ", "", "public"), "test-feed:public")

    def test_forced_private_sources_ignore_spelling(self):
        # ウィザードと読み取りが同じ判定を使う。CamelCase・区切り文字・大文字小文字・全角の表記ゆれでも public を拒む。
        for name in ("chat", "Teams-DM", "my_DM", "TeamsDMs", "社内チャット", "meeting-chat", "会議チャット"):
            with self.subTest(name=name):
                self.assertEqual(posts.private_class(name), "fixed")
                self.assertTrue(posts.forced_private(name))
                with self.assertRaises(ValueError):
                    posts.read_sources({"sources": {name: "public"}})
                self.assertEqual(posts.read_sources({"sources": {name: "private"}}), {posts._source_name(name): "private"})
        for name in ("meeting", "MeetingNotes", "teams_meeting", "ＭｅｅｔｉｎｇＮｏｔｅｓ", "週次会議"):
            with self.subTest(name=name):   # 会議は既定で非共有。public の登録で共有になりうる
                self.assertEqual(posts.private_class(name), "meeting")
                self.assertTrue(posts.forced_private(name))
                self.assertTrue(posts.forced_private(name, sources=posts.read_sources({"sources": {name: "private"}})))
                shared = posts.read_sources({"sources": {name: "public"}})
                self.assertFalse(posts.forced_private(name, sources=shared))
                self.assertTrue(posts.forced_private(name, "teams/chat/person", sources=shared))
        for name in ("teams", "mail", "gitlab"):
            self.assertEqual(posts.private_class(name), "")
            self.assertEqual(posts.read_sources({"sources": {name: "public"}}), {name: "public"})

    def test_audit_nested_places(self):
        import event_list as fe
        for segment in ("chat", "chats", "dm", "meeting", "meetings"):
            channel = f"teams/project/{segment}/room"
            self.assertTrue(posts.forced_private("Teams", channel))
            self.assertFalse(posts.forced_private("mail", channel))
            expected = "teams:private" if segment.startswith("meeting") else "teams:dm"
            self.assertEqual(fe.learning_scope("teams", channel, "private"), expected)
        self.assertFalse(posts.forced_private("teams", "a/chatroom/meeting-notes"))
        for i, attrs in enumerate([{"channel": "project/chat/room"}, {"scope": "project/meeting/2026"}, {}]):
            post_file(self.public, f"{i}.md" if attrs else "teams/general/chat/p.md", id=str(i), **attrs)
        self.assertFalse(self.load()[0])

    def test_roots_come_from_goalie_json(self):
        self.assertEqual(posts.read_roots(self.hub), {"public": [self.public], "private": [self.private]})
        configure(self.hub, [], [])
        self.assertIsNone(posts.read_roots(self.hub))
        self.assertEqual(self.load(), ([], []))
        configure(self.hub, ["relative/path"], [])
        with self.assertRaisesRegex(ValueError, "絶対パス"):
            posts.read_roots(self.hub)
        configure(self.hub, [self.public], [self.public / "dm"])
        with self.assertRaisesRegex(ValueError, "重ねられません"):
            posts.read_roots(self.hub)

    def test_private_ids_include_rejected_duplicate_but_not_missing_post(self):
        post_file(self.public, "same.md", id="same")
        missing = post_file(self.public, "missing.md", id="missing")
        self.assertEqual(len(self.load()[0]), 2)
        missing.unlink()
        post_file(self.public, "teams/chat/person/same.md", id="same",
                  scope="general", channel="teams/chat/person")
        items, _, private_ids = posts.load_with_private_ids(self.hub)
        self.assertEqual(items, [])
        self.assertEqual(private_ids, {"teams:general:same"})

    def test_misplaced_private_duplicate(self):
        stamp = "2026-12-19T09:00:00Z"
        post_file(self.public, "a.md", id="x", observed_at=stamp)
        bad = post_file(self.public, "b.md", id="x", observed_at=stamp, visibility="private")
        before = posts.model_items(self.hub)
        bad.unlink()
        self.assertEqual((before, posts.model_items(self.hub)), ([], []))

    def test_forced_private_section_holds_public_copy(self):
        post_file(self.public, "a.md", id="x")
        bad = thread_file(self.public, "teams/chat/new.md", [{"heading": "投稿", "id": "x"}],
                          channel="teams/chat/person")
        before = posts.model_items(self.hub)
        bad.unlink()
        self.assertEqual((before, posts.model_items(self.hub)), ([], []))

    def test_private_ceiling_section_holds_returning_copy(self):
        copy = post_file(self.public, "a.md", id="x")
        self.assertEqual(len(posts.model_items(self.hub)), 1)
        copy.unlink()
        configure(self.hub, [self.public], [self.private], sources={"teams": "private"})
        bad = thread_file(self.public, "new.md", [{"heading": "投稿", "id": "x"}])
        self.load()
        bad.unlink()
        configure(self.hub, [self.public], [self.private])
        post_file(self.public, "a.md", id="x")
        self.assertEqual(posts.model_items(self.hub), [])

    def test_private_header_precedes_invalid_body_and_later_public_copy(self):
        bad = post_file(self.public, "bad.md", id="x", visibility="private")
        bad.write_bytes(bad.read_bytes() + b"\xff\0")
        items, warnings = self.load()
        self.assertFalse(items)
        self.assertIn("非共有", warnings[0]["reason"])
        bad.unlink()
        post_file(self.public, "a.md", id="x")
        post_file(self.public, "other.md", id="x", scope="other")
        self.assertEqual([item["scope"] for item in posts.model_items(self.hub)], ["other"])

    def test_restricted_unclosed_eof(self):
        post_file(self.public, "copy.md", id="x")
        self.write(self.public, "bad.md", "---\nsource: teams\nscope: general\nid: x\nvisibility: private")
        items, warnings = self.load()
        self.assertEqual(items, [])
        self.assertIn("frontmatter", {w["kind"] for w in warnings})

    def test_restricted_invalid_section_id(self):
        post_file(self.public, "copy.md", id="x")
        path = thread_file(self.public, "bad.md", [], visibility="private")
        path.write_bytes(path.read_bytes() + b"## bad\nid: \xff\n\n## valid\nid: x\n")
        self.assertEqual(posts.model_items(self.hub), [])

    def test_restricted_private_copy(self):
        post_file(self.public, "a.md", id="x", body="public")
        post_file(self.public, "b.md", id="x", visibility="private")
        post_file(self.private, "c.md", id="x", body="valid", observed_at="2026-01-01T00:00:00Z")
        self.assertEqual(posts.model_items(self.hub), [])
        config = self.hub / posts.CONFIG
        data = json.loads(config.read_text())
        data["posts"]["allow_private_copilot"] = True
        config.write_text(json.dumps(data))
        [item] = posts.model_items(self.hub)
        self.assertEqual((item["body"], item["place"], item["visibility"]), ("valid", "private", "private"))

    def test_restricted_sections(self):
        for ident in "xyz":
            post_file(self.public, ident + ".md", id=ident)
        thread_file(self.public, "bad.md", [
            dict(heading="dummy-heading", author="a", id="x", body="dummy-body\n~~~\n## example\nid: z\n~~~"),
            dict(heading="second", id="y")], visibility="private")
        items, warnings = self.load()
        self.assertEqual([i["external_id"] for i in items], ["z"])
        ledger = self.hub / ".goalie/discovery/intake-versions.json"
        self.assertNotIn("dummy-", str(warnings) + ledger.read_text())

    def test_restricted_open_header(self):
        for ident in "xy":
            post_file(self.public, ident + ".md", id=ident)
        for n, filler in enumerate(["#\n" * 1000, "a" * 100000 + "\n"]):
            self.write(self.public, f"bad{n}.md", "---\nsource: teams\nscope: general\nvisibility: private\nid: x\n"
                       + filler + "id: y\n---\n")
        items, warnings = self.load()
        self.assertEqual([i["external_id"] for i in items], ["y"])
        self.assertEqual(sum(w["kind"] == "frontmatter" for w in warnings), 2)

    def test_restricted_partial_identity(self):
        for source in ("teams", "mail"):
            for ident in "xy":
                post_file(self.public, source + ident + ".md", id=ident, source=source, scope="other")
        post_file(self.public, "a.md", id="x", scope="", visibility="private")
        post_file(self.public, "b.md", id="y", source="", scope="", visibility="private")
        self.assertEqual([(i["source"], i["external_id"]) for i in posts.model_items(self.hub)], [("mail", "x")])

    def test_warning_unknown_root(self):
        records = {}
        warning = dict(path=str(self.base / "outside"), kind="encoding", identity="")
        self.assertTrue(posts._record_warnings(records, [warning], posts.read_roots(self.hub)))
        self.assertFalse(next(iter(records.values()))["public"])

    def test_warning_without_root_ids_waits_for_complete_scan(self):
        records = {}
        places = posts.read_roots(self.hub)
        bad = dict(path=str(self.public / "bad.md"), kind="encoding", identity="")
        root = dict(path=str(self.public), kind="root", identity="")
        missing = dict(path=str(self.public), kind="missing", identity="dummy")
        posts._record_warnings(records, [bad], places)
        prior = records[bad["warning_id"]]
        prior.pop("root_ids", None)
        posts._record_warnings(records, [root, missing], places)
        self.assertFalse(prior["resolved_at"])
        posts._record_warnings(records, [], places)
        self.assertTrue(prior["resolved_at"])
        posts._record_warnings(records, [root, missing], places)
        for warning in (root, missing):
            self.assertEqual(records[warning["warning_id"]]["alerts"], 2)

    def test_warning_unchanged(self):
        post_file(self.public, "bad.md", id="x", posted_at="")
        self.load()
        ledger = self.hub / ".goalie/discovery/intake-versions.json"
        self.assertTrue(ledger.exists())
        with patch.object(posts, "_atomic_write") as write:
            self.load()
        write.assert_not_called()

    def test_warning_dedup_and_escalation(self):
        thread_file(self.public, "heartbeat.md", [], count=0)
        ledger = self.hub / ".goalie/discovery/intake-versions.json"

        def record():
            self.load()
            [entry] = json.loads(ledger.read_text(encoding="utf-8"))["warnings"].values()
            return entry

        bad = post_file(self.private, "bad.md", id="x", posted_at="")
        self.assertEqual(record()["alerts"], 1)
        bad.rename(self.public / "bad.md")
        self.assertEqual(record()["alerts"], 2)
        post_file(self.public, "again.md", id="x", posted_at="", body="変更")
        row = record()
        self.assertEqual((row["alerts"], row["count"]), (2, 2))
        (self.public / "again.md").unlink()
        self.assertEqual(record()["count"], 1)
        self.assertEqual(len(posts.warning_lines(self.hub)), 1)

    def test_warning_resolution_requires_readable_root(self):
        self.write(self.public, "bad.md", "dummy")
        other = self.write(self.private, "other.md", "dummy")
        _, warnings = self.load()
        keys = {Path(w["path"]).name: w["warning_id"] for w in warnings}
        ledger = self.hub / ".goalie/discovery/intake-versions.json"

        def records():
            return json.loads(ledger.read_text(encoding="utf-8"))["warnings"]

        away = self.public.rename(self.base / "away")
        other.unlink()
        _, warnings = self.load()
        root_key = next(w["warning_id"] for w in warnings if w["kind"] == "root")
        self.assertTrue(records()[keys["other.md"]]["resolved_at"])
        self.assertFalse(records()[keys["bad.md"]]["resolved_at"])
        away.rename(self.public)
        self.load()
        self.assertTrue(records()[root_key]["resolved_at"])
        row = records()[keys["bad.md"]]
        self.assertEqual(row["alerts"], 1)
        self.assertFalse(row["last_resolution"])
        (self.public / "bad.md").unlink()
        self.load()
        self.assertTrue(records()[keys["bad.md"]]["resolved_at"])
        self.write(self.public, "bad.md", "dummy")
        self.load()
        self.assertEqual(records()[keys["bad.md"]]["alerts"], 2)

    def test_missing_warning_survives_root_outage(self):
        heartbeat = thread_file(self.public, "heartbeat.md", [], count=0)
        self.load()
        heartbeat.unlink()
        _, warnings = self.load()
        key = next(w["warning_id"] for w in warnings if w["kind"] == "missing")
        ledger = self.hub / ".goalie/discovery/intake-versions.json"

        def row():
            return json.loads(ledger.read_text(encoding="utf-8"))["warnings"][key]

        self.assertEqual(row()["alerts"], 1)
        away = self.public.rename(self.base / "away")
        self.load()   # 取得不能の間も欠落は警告として残り、解消扱いにならない
        self.assertFalse(row()["resolved_at"])
        away.rename(self.public)
        self.load()
        self.assertEqual((row()["alerts"], row()["resolved_at"]), (1, ""))
        thread_file(self.public, "heartbeat.md", [], count=0)
        self.load()
        self.assertTrue(row()["resolved_at"])

    def test_retire_missing_scope_preserves_versions_and_tracks_return(self):
        old = post_file(self.private, "mail.md", id="m1", source="mail", scope="outlook")
        keep = post_file(self.private, "other.md", id="m2", source="mail", scope="other")
        self.load()
        old.unlink()
        keep.unlink()
        self.load()
        path = self.hub / ".goalie/discovery/intake-versions.json"
        original = path.read_bytes()
        candidates = posts.missing_scope_candidates(self.hub)
        self.assertEqual({tuple(parts[1:]) for parts in candidates.values()}, {("mail", "outlook"), ("mail", "other")})
        self.assertEqual(path.read_bytes(), original)
        selected = {key: parts for key, parts in candidates.items() if parts[-1] == "outlook"}
        self.assertEqual(posts.retire_missing_scopes(self.hub, selected), 1)
        ledger = json.loads(path.read_bytes())
        self.assertEqual(ledger["versions"], json.loads(original)["versions"])
        self.assertNotIn("outlook", [parts[-1] for parts in ledger["sources"].values()])
        self.assertIn("other", [parts[-1] for parts in ledger["sources"].values()])
        _, warnings = self.load()
        self.assertEqual([w["identity"] for w in warnings if w["kind"] == "missing"], ["mail:other:"])
        # 一時欠落した元が戻れば、監視対象へ自然に戻る。版・処理済みの記録はリセットされない。
        old = post_file(self.private, "mail.md", id="m1", source="mail", scope="outlook")
        self.load()
        old.unlink()
        self.assertIn("mail:outlook:", [w["identity"] for w in self.load()[1] if w["kind"] == "missing"])

    def test_retire_missing_scope_requires_readable_unchanged_current_snapshot(self):
        old = post_file(self.private, "mail.md", id="m1", source="mail", scope="outlook")
        self.load()
        old.unlink()
        plan = posts.missing_scope_candidates(self.hub)
        self.assertEqual(len(plan), 1)
        path = self.hub / ".goalie/discovery/intake-versions.json"
        before = path.read_bytes()
        for text in ("not a Markdown aggregate", "---\nschema_version: 1\nsource: mail\nscope: outlook\n---\n"):
            bad = self.write(self.private, "suspicious.md", text)
            self.assertEqual(posts.missing_scope_candidates(self.hub), {})
            with self.assertRaises(ValueError):
                posts.retire_missing_scopes(self.hub, plan)
            self.assertEqual(path.read_bytes(), before)
            bad.unlink()
        away = self.private.rename(self.base / "away")
        self.assertEqual(posts.missing_scope_candidates(self.hub), {})
        with self.assertRaises(ValueError):
            posts.retire_missing_scopes(self.hub, plan)
        self.assertEqual(path.read_bytes(), before)
        away.rename(self.private)
        post_file(self.private, "mail.md", id="m1", source="mail", scope="outlook")
        self.assertEqual(posts.missing_scope_candidates(self.hub), {})
        with self.assertRaises(ValueError):
            posts.retire_missing_scopes(self.hub, plan)
        self.assertEqual(path.read_bytes(), before)

    def test_warning_in_two_roots_waits_for_both(self):
        records = {}
        places = posts.read_roots(self.hub)
        both = [dict(path=str(root / "bad.md"), kind="encoding", identity="dummy") for root in (self.public, self.private)]
        posts._record_warnings(records, both, places)
        key = both[0]["warning_id"]
        self.assertEqual(len(records[key]["root_ids"]), 2)
        root = dict(path=str(self.private), kind="root", identity="")
        posts._record_warnings(records, [both[0], root], places)
        self.assertEqual(len(records[key]["root_ids"]), 2)   # 未確認の private 側を忘れない
        posts._record_warnings(records, [root], places)
        self.assertFalse(records[key]["resolved_at"])
        posts._record_warnings(records, [both[1]], places)
        self.assertEqual(records[key]["alerts"], 1)

    def test_unwalkable_root_is_unavailable_not_resolved(self):
        self.write(self.public, "bad.md", "dummy")
        _, warnings = self.load()
        key = warnings[0]["warning_id"]
        ledger = self.hub / ".goalie/discovery/intake-versions.json"

        def row():
            return json.loads(ledger.read_text(encoding="utf-8"))["warnings"][key]

        def failing_scan(folder):
            raise OSError("dummy")

        with patch.object(posts.os, "scandir", failing_scan):
            _, warnings = self.load()
        self.assertIn("root", {w["kind"] for w in warnings})
        self.assertFalse(row()["resolved_at"])
        self.load()
        self.assertEqual(row()["alerts"], 1)

    def test_conflict_alert_escalates_when_private_copy_appears(self):
        stamp = "2026-12-19T09:00:00Z"
        post_file(self.public, "a.md", id="x", body="a", observed_at=stamp)
        post_file(self.public, "b.md", id="x", body="b", observed_at=stamp)
        _, [warning] = self.load()
        post_file(self.private, "c.md", id="x", body="c", observed_at=stamp)
        for _ in range(2):
            self.load()
            ledger = self.hub / ".goalie/discovery/intake-versions.json"
            records = json.loads(ledger.read_text(encoding="utf-8"))["warnings"]
            self.assertEqual(records[warning["warning_id"]]["alerts"], 2)

    def test_warning_fallback_ignores_body_changes(self):
        bad = self.write(self.public, "hidden-path.md", "hidden-body")
        _, [first] = self.load()
        bad.write_text("hidden-revision", encoding="utf-8")
        _, [second] = self.load()
        self.assertEqual(first["warning_id"], second["warning_id"])
        ledger = self.hub / ".goalie/discovery/intake-versions.json"
        records = json.loads(ledger.read_text(encoding="utf-8"))["warnings"]
        self.assertNotIn("hidden-", str(records))
        self.assertEqual(records[first["warning_id"]]["alerts"], 1)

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

    def comment_note(self, root, name, records, *, source="teams", scope="general", count=True):
        stamp = "2026-12-19T09:00:00+09:00"
        header = f"---\nschema_version: 1\nsource: {source}\nscope: {scope}\nupdated_at: {posts.dt.datetime.now(posts.dt.timezone.utc).isoformat()}\n"
        if count:
            header += f"count: {len(records)}\n"
        chunks = [header + "---\n"]
        for title, fields, body in records:
            chunks.append(f"# {title}\n\n<!-- post " + json.dumps(
                {"at": stamp, "author": "書き手", **fields}, ensure_ascii=False) + " -->\n\n" + body + "\n\n")
        return self.write(root, name, "".join(chunks))

    def test_comment_posts_import_without_rewriting_source(self):
        teams = self.comment_note(self.public, "teams.md", [
            ("チャンネルの投稿", {"id": "one", "container": "teams/general", "share": "public",
                              "url": "https://example.test/1"}, "本文1"),
            ("続報", {"id": "two", "container": "teams/general", "share": "public"}, "本文2"),
        ])
        mail = self.comment_note(self.private, "mail.md", [
            ("見出し", {"id": "mail", "container": "inbox", "share": "private",
                     "subject": "連絡", "to": ["a", "b"]}, "メール本文"),
        ], source="mail", scope="outlook", count=False)
        before = {p: p.read_bytes() for p in (teams, mail)}
        items, warnings = self.load()
        self.assertEqual(warnings, [])
        by_id = {item["external_id"]: item for item in items}
        self.assertEqual(set(by_id), {"one", "two", "mail"})
        self.assertEqual(by_id["one"]["identity"], "teams:general:one")
        self.assertEqual(by_id["one"]["channel"], "teams/general")
        self.assertEqual(by_id["one"]["url"], "https://example.test/1")
        self.assertEqual(by_id["one"]["body"], "本文1")
        self.assertEqual(by_id["one"]["title"], "チャンネルの投稿")
        self.assertEqual(by_id["mail"]["title"], "連絡")
        self.assertEqual(by_id["mail"]["to"], "a, b")
        self.assertEqual(by_id["mail"]["visibility"], "private")
        self.assertEqual({item["external_id"] for item in posts.model_items(self.hub)}, {"one", "two"})
        self.assertEqual(self.check_output()[0], 0)
        self.assertEqual(posts.inventory(self.hub)["posts"], 3)
        for path, raw in before.items():
            self.assertEqual(path.read_bytes(), raw)

    def test_optional_author_is_read_without_warning_in_all_formats(self):
        stamp = "2026-12-19T09:00:00+09:00"
        paths = []
        for count in (True, False):
            for i, author in enumerate(("", "  ", None)):
                ident = f"author-{count}-{i}"
                paths.append(self.comment_note(self.public, ident + ".md", [
                    ("書き手不明", {"id": ident, "author": author}, "本文"),
                    ("通常", {"id": ident + "-other"}, "本文"),
                ], count=count))
            ident = f"absent-{count}"
            path = self.comment_note(self.public, ident + ".md", [
                ("省略", {"id": ident}, "本文"),
            ], count=count)
            path.write_text(path.read_text(encoding="utf-8").replace('"author": "書き手", ', ""), encoding="utf-8")
            paths.append(path)
        paths.extend([
            post_file(self.public, "single.md", id="single", author=""),
            thread_file(self.public, "thread.md", [
                {"id": "thread", "posted_at": stamp, "body": "本文"},
            ]),
        ])
        rows = [{"id": "array", "at": stamp, "author": None},
                {"id": "array-other", "at": stamp}]
        paths.append(self.write(self.public, "array.md",
            "---\nschema_version: 1\nsource: teams\nscope: general\nposts: " +
            json.dumps(rows) + "\n---\n## [post:1] a\n本文\n## [post:2] b\n本文\n"))
        before = {path: path.read_bytes() for path in paths}
        items, warnings = self.load()
        self.assertEqual(warnings, [])
        self.assertEqual(len(items), 18)
        for row in items:
            self.assertEqual(row["author"], "書き手" if row["external_id"].startswith("author-") and
                             row["external_id"].endswith("-other") else "")
        self.assertEqual(self.check_output()[0], 0)
        self.assertEqual(before, {path: path.read_bytes() for path in paths})

    def test_unknown_author_same_hash_and_prior_warning_resolves(self):
        # 以前の reader が記録した警告が、更新後に同じファイルで解消されること。
        path = self.comment_note(self.public, "unknown.md", [
            ("投稿", {"id": "unknown-author", "author": ""}, "本文"),
        ], count=False)
        ledger_path = self.hub / ".goalie/discovery/intake-versions.json"
        self.load()
        ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
        old_warning = {"path": str(path), "post": "", "kind": "fields", "identity": "",
                       "reason": "post JSON コメントに不完全な投稿があります。このファイルは保留します"}
        posts._record_warnings(ledger["warnings"], [old_warning], posts.read_roots(self.hub))
        posts._atomic_write(ledger_path, json.dumps(ledger).encode())
        original = path.read_bytes()
        code, result = self.check_output()
        self.assertEqual(code, 0, result)
        self.assertNotIn("不完全な投稿", result)
        saved = json.loads(ledger_path.read_text(encoding="utf-8"))
        self.assertTrue(all(row["resolved_at"] for row in saved["warnings"].values()))
        self.assertEqual(path.read_bytes(), original)
        before = self.load()[0][0]["content_hash"]
        path.write_bytes(original.replace(b'"author": "", ', b''))
        items, warnings = self.load()
        self.assertEqual(warnings, [])
        self.assertEqual(items[0]["content_hash"], before)

    def test_comment_partial_invalid_post_does_not_hold_other_valid_posts(self):
        for count in (False, True):
            path = self.comment_note(self.public, "partial.md", [
                ("正常", {"id": "ok", "author": ""}, "本文"),
                ("日時不正", {"id": "bad-date", "at": "yesterday"}, "本文"),
                ("本文なし", {"id": "bad-body"}, ""),
                ("共有不可", {"id": "private", "author": "", "share": "private"}, "秘密"),
            ], count=count)
            before = path.read_bytes()
            items, warnings = self.load()
            self.assertEqual([row["external_id"] for row in items], ["ok"])
            self.assertEqual({w["kind"] for w in warnings}, {"date", "fields", "misplaced"})
            self.assertEqual({w["identity"] for w in warnings},
                             {"teams:general:bad-date", "teams:general:bad-body", "teams:general:private"})
            self.assertEqual(before, path.read_bytes())

    def test_frontmatter_array_invalid_post_limited_to_its_id(self):
        rows = [{"id": "ok", "at": "2026-12-19T09:00:00Z", "author": ""},
                {"id": "bad", "at": "yesterday"},
                {"id": "private", "at": "2026-12-19T09:00:00Z", "share": "private"}]
        path = self.write(self.public, "array.md",
                          "---\nschema_version: 1\nsource: teams\nscope: general\n"
                          f"updated_at: {posts.dt.datetime.now(posts.dt.timezone.utc).isoformat()}\nposts: " +
                          json.dumps(rows) + "\n---\n## [post:1] 正常\n本文\n"
                          "## [post:2] 不正\n本文\n## [post:3] 私信\n秘密\n")
        before = path.read_bytes()
        items, warnings = self.load()
        self.assertEqual([row["external_id"] for row in items], ["ok"])
        self.assertEqual({w["kind"] for w in warnings}, {"date", "misplaced"})
        self.assertEqual(before, path.read_bytes())

    def test_comment_posts_protect_private_and_malformed_records(self):
        post_file(self.public, "prior.md", id="restricted")
        self.comment_note(self.public, "mixed.md", [
            ("私信", {"id": "restricted", "container": "general", "share": "private"}, "秘密"),
            ("チャット", {"id": "chat", "container": "teams/chat/person", "share": "public"}, "秘密"),
            ("通常", {"id": "ok", "container": "general", "share": "public"}, "本文"),
        ])
        items, warnings = self.load()
        self.assertEqual([item["external_id"] for item in items], ["ok"])
        self.assertEqual(sum(w["kind"] == "misplaced" for w in warnings), 2)
        # 数が違って丸ごと保留になる場合もコメントの非共有宣言を拾う。
        path = self.public / "mixed.md"
        path.write_text(path.read_text().replace("count: 3", "count: 4"), encoding="utf-8")
        self.assertEqual(posts.model_items(self.hub), [])
        self.assertTrue(any(w["kind"] == "count" for w in self.load()[1]))

    def test_comment_posts_fences_and_invalid_comments(self):
        path = self.comment_note(self.public, "notes.md", [
            ("実際の投稿", {"id": "ok", "share": "public", "container": "general"},
             '本文\n```md\n<!-- post {"id":"fake","share":"private"} -->\n```'),
        ])
        items, warnings = self.load()
        self.assertEqual(warnings, [])
        self.assertEqual([item["external_id"] for item in items], ["ok"])
        self.assertIn('<!-- post {"id":"fake","share":"private"} -->', items[0]["body"])
        path.write_text(path.read_text() + '\n<!-- post {"id": --->\n', encoding="utf-8")
        self.assertEqual(self.load()[0], [])
        self.assertTrue(self.load()[1])

    def test_html_comment_internal_code_is_not_a_fence_or_post_boundary(self):
        original = self.comment_note(self.public, "notes.md", [
            ("最初", {"id": "one"}, "本文\n<!-- 普通のコメント\n```md\n## 偽の見出し\nid: fake\nauthor: text\n-->\n本文の続き"),
            ("次", {"id": "two"}, "次の本文"),
        ], count=False)
        before = original.read_bytes()
        items, warnings = self.load()
        self.assertEqual(warnings, [])
        self.assertEqual({item["external_id"] for item in items}, {"one", "two"})
        self.assertIn("```md", next(item["body"] for item in items if item["external_id"] == "one"))
        self.assertEqual(original.read_bytes(), before)
        self.assertEqual(posts.inventory(self.hub)["posts"], 2)

    def test_nested_post_inside_ordinary_comment_holds_and_keeps_private_guard(self):
        post_file(self.public, "old.md", id="private")
        path = self.comment_note(self.public, "nested.md", [
            ("親", {"id": "one"}, "本文"),
            ("私信", {"id": "private", "share": "private"}, "秘密"),
        ], count=False)
        text = path.read_text(encoding="utf-8").replace("# 私信", "<!-- comment\n```md\n# 私信")
        path.write_text(text, encoding="utf-8")
        items, warnings = self.load()
        self.assertEqual(items, [])
        self.assertTrue(any(w["kind"] == "fields" for w in warnings))
        self.assertTrue(any(w["kind"] == "misplaced" and w["identity"] == "teams:general:private" for w in warnings))
        self.assertNotIn("秘密", json.dumps(warnings, ensure_ascii=False))

    def test_comment_posts_duplicate_identity_and_share_cannot_leak(self):
        for ident in ("a", "b", "c"):
            post_file(self.public, ident + ".md", id=ident)
        path = self.comment_note(self.public, "conflict.md", [
            ("競合", {"id": "a", "share": "private", "container": "general"}, "秘密"),
        ])
        text = path.read_text()
        path.write_text(text.replace('"id": "a"', '"id": "a", "id": "b"')
                        .replace('"share": "private"', '"share": "private", "share": "public"'), encoding="utf-8")
        self.comment_note(self.public, "location.md", [
            ("競合する場所", {"id": "c", "container": "general", "channel": "teams/chat/person", "share": "public"}, "秘密"),
        ])
        self.assertEqual(posts.model_items(self.hub), [])

    def test_comment_post_private_copy_with_invalid_frontmatter_restricts_id(self):
        post_file(self.public, "a.md", id="a")
        path = self.comment_note(self.private, "a.md", [
            ("秘密", {"id": "a", "share": "private", "container": "general"}, "本文"),
        ])
        path.write_text(path.read_text().replace("schema_version: 1", "schema_version: 9"), encoding="utf-8")
        self.assertEqual(posts.model_items(self.hub), [])

    def test_comment_posts_count_mismatch_or_mixed_format_not_partially_read(self):
        stamp = "2026-12-19T09:00:00+09:00"
        path = self.comment_note(self.public, "mixed.md", [
            ("投稿", {"id": "a", "share": "public", "container": "general"}, "本文"),
        ])
        original = path.read_text()
        for suffix in (f"\n## 古い形式\nid: b\nposted_at: {stamp}\nauthor: x\n\n本文\n",
                       '\n<!-- post {"id": "bad" -->\n'):
            path.write_text(original + suffix, encoding="utf-8")
            self.assertEqual(self.load()[0], [])
            self.assertTrue(self.load()[1])
        self.comment_note(self.public, "mixed.md", [
            ("一", {"id": "a", "share": "public", "container": "general"}, "本文"),
            ("二", {"id": "b", "share": "public", "container": "general"}, "本文"),
        ], count=False)
        items, warnings = self.load()
        self.assertEqual(warnings, [])
        self.assertEqual({row["external_id"] for row in items}, {"a", "b"})
        self.assertNotIn("count:", path.read_text(encoding="utf-8"))
        # 件数なしでも境界不明・未確定/重複IDなら全体を保留し、原文は変更しない。
        original = path.read_text(encoding="utf-8")
        for invalid in (original + "\n```md\n未終端\n",
                        original.replace('"id": "b"', '"id": "a"'),
                        original.replace('"id": "b"', '"id": ""')):
            with self.subTest(invalid=invalid):
                self.assertNotEqual(invalid, original)
                path.write_text(invalid, encoding="utf-8")
                before = path.read_bytes()
                self.assertEqual(self.load()[0], [])
                self.assertTrue(self.load()[1])
                self.assertEqual(path.read_bytes(), before)

    def test_frontmatter_array_remains_readable_and_holds_private(self):
        raw = """---
schema_version: 1
source: teams
scope: general
count: 2
posts: [{"id":"id","posted_at":"2026-12-19T09:00:00+09:00","author":"a","visibility":"private"},{"id":"id2","posted_at":"2026-12-19T09:00:00+09:00","author":"b","visibility":"public"}]
---

## [post:1] private

secret

## [post:2] public

body
"""
        path = self.public / "array.md"
        for malformed in (raw.replace("## [post:2]", "## [post:3]"),
                          raw.replace("count: 2", "count: 3"),
                          raw.replace("schema_version: 1", "schema_version: 9")):
            path.write_text(malformed, encoding="utf-8")
            reader = posts._FileReader({"teams": "public"})
            posts._read_file(path, self.public, "public", reader)
            self.assertIn("teams:general:id", reader.restricted)
            self.assertFalse(any(op[0] == "item" for op in reader.ops))
        path.write_text(raw, encoding="utf-8")
        reader = posts._FileReader({"teams": "public"})
        posts._read_file(path, self.public, "public", reader)
        self.assertIn("teams:general:id", reader.restricted)
        self.assertEqual([op[2]["external_id"] for op in reader.ops if op[0] == "item"], ["id2"])

    def test_visibility_omitted_inherits_place_and_source_ceiling(self):
        # ファイルと節の両方に区分がなくても、許可済みの共有側と非共有側を読める。
        stamp = "2026-12-19T09:00:00+09:00"
        single = post_file(self.public, "single.md", id="single", visibility="")
        thread = thread_file(self.public, "thread.md", [
            {"id": "one", "author": "x", "posted_at": stamp, "body": "本文"},
            {"id": "two", "author": "x", "posted_at": stamp, "body": "続報", "visibility": "public"},
        ], visibility="")
        private = post_file(self.private, "private.md", id="private", visibility="")
        thread_file(self.private, "private-thread.md", [
            {"id": "three", "author": "x", "posted_at": stamp, "body": "秘密", "visibility": "public"},
        ], visibility="")
        thread_file(self.public, "heartbeat.md", [], visibility="", count=0)
        before = {path: path.read_bytes() for path in (single, thread, private)}
        items, warnings = self.load()
        self.assertEqual(warnings, [])
        self.assertEqual({row["external_id"]: row["visibility"] for row in items},
                         {"single": "public", "one": "public", "two": "public",
                          "private": "private", "three": "private"})
        self.assertEqual({row["external_id"] for row in posts.model_items(self.hub)}, {"single", "one", "two"})
        self.assertEqual(self.check_output()[0], 0)
        for path, original in before.items():
            self.assertEqual(path.read_bytes(), original)

    def test_visibility_omitted_does_not_bypass_private_or_invalid_declarations(self):
        configure(self.hub, [self.public], [self.private], sources={"teams": "public", "mail": "private"})
        stamp = "2026-12-19T09:00:00+09:00"
        post_file(self.public, "unknown.md", id="unregistered", source="unknown", visibility="")
        post_file(self.public, "mail.md", id="misplaced", source="mail", visibility="")
        post_file(self.public, "chat.md", id="chat", kind="chat", visibility="")
        post_file(self.public, "bad.md", id="bad", visibility="maybe")
        thread_file(self.public, "mixed.md", [
            {"id": "public", "author": "x", "posted_at": stamp, "body": "本文"},
            {"id": "strict", "author": "x", "posted_at": stamp, "body": "秘密", "visibility": "private"},
            {"id": "badpost", "author": "x", "posted_at": stamp, "body": "本文", "visibility": "maybe"},
        ], visibility="")
        items, warnings = self.load()
        self.assertEqual({row["external_id"]: row["visibility"] for row in items},
                         {"public": "public", "chat": "public", "unregistered": "private"})
        self.assertEqual({row["external_id"] for row in posts.model_items(self.hub)}, {"public", "chat"})
        self.assertEqual(sum(w["kind"] == "misplaced" for w in warnings), 2)
        self.assertEqual(sum(w["kind"] == "visibility" for w in warnings), 2)
        self.assertTrue(all("visibility がありません" not in w.get("reason", "") for w in warnings))

    def test_visibility_omitted_does_not_hide_an_explicit_restriction(self):
        # 書式が旧仕様で認識されなかった明示区分を、省略と誤って共有しない。
        stamp = "2026-12-19T09:00:00+09:00"
        for ident, declaration in (("quoted", '"visibility": private'),
                                   ("blank", "visibility:"),
                                   ("empty", 'visibility: ""')):
            self.write(self.public, ident + ".md", (
                f"---\nschema_version: 1\nsource: teams\nscope: general\n{declaration}\n"
                f"id: {ident}\nposted_at: {stamp}\nauthor: x\n---\n本文\n"))
        thread_file(self.public, "section.md", [
            {"id": "private-section", "posted_at": stamp, "author": "x",
             '"visibility"': "private", "body": "秘密"},
        ], visibility="")
        post_file(self.public, "ok.md", id="ok", visibility="", unknownsecretkey="x")
        items, warnings = self.load()
        self.assertEqual([row["external_id"] for row in items], ["ok"])
        self.assertEqual(sum(w["kind"] == "misplaced" for w in warnings), 2)
        self.assertEqual(sum(w["kind"] == "visibility" for w in warnings), 2)
        self.assertNotIn("unknownsecretkey", "\n".join(posts.inventory_lines(posts.inventory(self.hub))))

    def test_visibility_omitted_preserves_previously_private_id(self):
        path = post_file(self.private, "a.md", id="same", visibility="")
        self.assertEqual(self.load()[0][0]["visibility"], "private")
        path.unlink()
        post_file(self.public, "a.md", id="same", visibility="")
        items, warnings = self.load()
        self.assertEqual(warnings, [])
        self.assertEqual(items[0]["visibility"], "private")
        self.assertEqual(posts.model_items(self.hub), [])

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
        self.assertEqual({item["external_id"] for item in items}, {"ok", "no-author"})
        reasons = {(Path(w["path"]).name, w["post"]): w["reason"] for w in warnings}
        self.assertIn("frontmatter がありません", reasons[("no-front.md", "")])
        self.assertIn("scope がありません", reasons[("no-scope.md", "")])
        self.assertIn("schema_version 9 は読めません", reasons[("future.md", "")])
        self.assertTrue(any("本文 がありません" in reason for reason in reasons.values()))
        self.assertTrue(any("日時を読めません" in reason for reason in reasons.values()))
        self.assertEqual(len(warnings), 5)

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

    def test_old_or_missing_updated_at_does_not_warn_but_missing_scope_does(self):
        path = thread_file(self.public, "empty.md", [], count=0, scope="a")
        self.assertEqual(self.load(), ([], []))
        thread_file(self.public, "past.md", [], scope="b", count=0, updated_at="2000-01-01T00:00:00Z")
        thread_file(self.public, "missing-time.md", [], scope="c", count=0, updated_at="")
        thread_file(self.public, "invalid-time.md", [], scope="d", count=0, updated_at="unknown")
        self.write(self.public, "array-empty.md",
                   "---\nschema_version: 1\nsource: teams\nscope: e\nposts: []\n---\n")
        post_file(self.public, "old.md", id="old", scope="f", updated_at="2000-01-01T00:00:00Z")
        post_file(self.public, "no-updated.md", id="no-updated", scope="g", updated_at="")
        post_file(self.public, "explicit-version.md", id="explicit-version", scope="h",
                  updated_at="unknown", observed_at="2026-12-19T09:00:00Z")
        items, warnings = self.load()
        self.assertEqual({row["external_id"] for row in items}, {"old", "no-updated", "explicit-version"})
        self.assertEqual(warnings, [])
        self.assertEqual(self.check_output()[0], 0)
        path.unlink()
        self.assertTrue(any(w["kind"] == "missing" and "teams / a" in w["reason"] for w in self.load()[1]))
        for file in self.public.glob("*.md"):
            file.unlink()
        self.assertTrue({w["kind"] for w in self.load()[1]} >= {"missing", "inactive"})

    def test_retired_heartbeat_warning_is_not_shown_even_if_root_unavailable(self):
        path = thread_file(self.public, "empty.md", [], count=0, scope="a")
        self.load()
        ledger_path = self.hub / ".goalie/discovery/intake-versions.json"
        ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
        old_warning = {"path": str(path), "post": "", "kind": "heartbeat",
                       "identity": "teams:a:", "heartbeat_only": True}
        posts._record_warnings(ledger["warnings"], [old_warning], posts.read_roots(self.hub))
        posts._atomic_write(ledger_path, json.dumps(ledger).encode())
        self.assertFalse(any("更新未確認" in line for line in posts.warning_lines(self.hub)))
        self.public.rename(self.base / "away")
        _, warnings = self.load()
        self.assertTrue(any(w["kind"] == "root" for w in warnings))
        self.assertFalse(any(w["kind"] == "heartbeat" for w in warnings))
        saved = json.loads(ledger_path.read_text(encoding="utf-8"))
        prior = saved["warnings"][old_warning["warning_id"]]
        self.assertTrue(prior["resolved_at"])
        self.assertTrue(any("置き場所不正" in line for line in posts.warning_lines(self.hub)))

    def test_invalid_updated_at_used_as_version_and_unmarked_empty_still_warn(self):
        post_file(self.public, "bad-version.md", id="bad", updated_at="unknown")
        self.write(self.public, "no-posts.md", "---\nschema_version: 1\nsource: teams\nscope: general\n---\n")
        items, warnings = self.load()
        self.assertEqual(items, [])
        self.assertEqual({w["kind"] for w in warnings}, {"date", "empty"})

    def test_scope_and_delimiters(self):
        for n, (scope, ident) in enumerate([("a", "x"), ("b", "x"), ("a:c", "x"), ("a", "c:x")]):
            post_file(self.public, f"{n}.md", scope=scope, id=ident)
        self.assertEqual(len({i["identity"] for i in posts.scan(self.hub)}), 4)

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
        text = ("---\r\nschema_version: \"1\"\r\nsource: teams\r\nscope: general\r\nvisibility: public\r\nupdated_at: 2099-01-01T00:00:00Z\r\ncount: 2\r\n---\r\n"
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
        ledger = self.hub / posts.MARKS_LEDGER
        ledger.parent.mkdir(parents=True, exist_ok=True)
        ledger.write_text(json.dumps({"version": 2, "marks": {
            "teams:general:m1": {"body_hash": first["body_hash"], "assignee": "self", "due_at": "2026-12-25", "needs_reply": True},
            "teams:general:m2": {"body_hash": second["body_hash"], "due_at": "2026-12-20", "assignee": "self"},
        }}), encoding="utf-8")
        before = (self.public / "a.md").read_bytes()
        first, second = posts.scan(self.hub)
        self.assertEqual((first["assignee"], first["due_at"], first["needs_reply"]), ("self", "2026-12-25", True))
        self.assertEqual((second["due_at"], second["assignee"]), ("2026-12-31", "self"))   # 集約側の値が優先
        self.assertEqual((self.public / "a.md").read_bytes(), before)                      # 書き戻さない
        post_file(self.public, "a.md", id="m1", body="来週までにお願いします（訂正）")
        first = posts.scan(self.hub)[0]
        self.assertEqual((first["assignee"], first["due_at"], first["needs_reply"]), ("", "", False))   # 本文が変われば外す

    def test_private_names_and_hidden_folders_are_skipped(self):
        post_file(self.public, "secrets.md", id="s1")
        post_file(self.public, ".hidden/a.md", id="h1")
        post_file(self.public, "ok.md", id="ok")
        self.assertEqual([item["external_id"] for item in posts.scan(self.hub)], ["ok"])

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
                self.assertEqual(posts.main(["list", "--dir", str(self.hub), *flags]), 0)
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

    def test_conflict_diagnosis_distinguishes_ledger_and_current_files(self):
        stamp = "2026-12-19T09:00:00Z"
        a = post_file(self.public, "a.md", id="diag", observed_at=stamp, title="old-secret-title",
                      body="old-secret-body")
        self.assertEqual(len(self.load()[0]), 1)
        post_file(self.public, "a.md", id="diag", observed_at=stamp, title="old-secret-title",
                  body="new-secret-body")
        items, warnings = self.load()
        self.assertEqual(items, [])
        self.assertEqual(len(warnings), 1)
        self.assertIn("版台帳との比較", warnings[0]["reason"])
        self.assertFalse(warnings[0].get("other_path"))
        b = post_file(self.public, "b.md", id="diag", observed_at=stamp, title="other-secret-title",
                      body="new-secret-body")
        code, screen = self.check_output()
        self.assertEqual(code, 1)
        self.assertIn("今回の集約同士", screen)
        self.assertIn("相違項目: title", screen)
        self.assertIn(str(a), screen)
        self.assertIn(str(b), screen)
        self.assertNotIn("secret-title", screen)
        self.assertNotIn("secret-body", screen)
        ledger = self.hub / ".goalie/discovery/intake-versions.json"
        self.assertNotIn("secret-", ledger.read_text(encoding="utf-8"))

    FIELD_STAMP = "2026-12-19T09:00:00Z"

    def field_post(self, **changes):
        values = dict(id="x", observed_at=self.FIELD_STAMP, title="secret-title", author="secret-author",
                      body="secret-body")
        return post_file(self.public, "x.md", **(values | changes))

    def field_ledger(self):
        path = self.hub / ".goalie/discovery/intake-versions.json"
        return path, json.loads(path.read_text(encoding="utf-8"))

    def field_record(self):
        return self.field_ledger()[1]["versions"]["teams:general:x"]

    def set_fields(self, value):
        """台帳の指紋を差し替える。None は旧台帳（fields なし）。"""
        path, ledger = self.field_ledger()
        record = ledger["versions"]["teams:general:x"]
        record.pop("fields", None)
        if value is not None:
            record["fields"] = value
        path.write_text(json.dumps(ledger, ensure_ascii=False), encoding="utf-8")

    def test_ledger_records_field_fingerprints_without_values(self):
        self.field_post()
        self.assertEqual(len(self.load()[0]), 1)
        fields = self.field_record()["fields"]
        self.assertEqual(set(fields), set(posts.VERSIONED) | {"body", "to"})
        for digest in fields.values():
            self.assertRegex(digest, r"\A[0-9a-f]{16}\Z")
        # 値が同じ欄（空の status と assignee）や別の投稿の同じ値も、同じ指紋にならない。
        self.assertEqual(len(set(fields.values())), len(fields))
        post_file(self.public, "y.md", id="y", observed_at=self.FIELD_STAMP, author="secret-author")
        self.load()
        path, ledger = self.field_ledger()
        self.assertNotEqual(ledger["versions"]["teams:general:y"]["fields"]["author"], fields["author"])
        self.assertNotIn("secret-", path.read_text(encoding="utf-8"))

    def test_ledger_conflict_names_only_changed_fields(self):
        self.field_post()
        self.load()
        for changes, expected in (({"author": "other-secret"}, ["author"]),
                                  ({"body": "other-secret"}, ["body"]),
                                  ({"body": "other-secret", "author": "other-secret", "title": "other-secret"},
                                   ["title", "author", "body"])):
            with self.subTest(expected=expected):
                self.field_post(**changes)
                items, warnings = self.load()
                self.assertEqual(items, [])
                self.assertEqual([w["kind"] for w in warnings], ["conflict"])
                self.assertEqual(warnings[0]["different_fields"], expected)
                self.assertNotIn("other_path", warnings[0])
                self.assertIn("版台帳との比較）: 1 件", posts.warning_counts(warnings))
                line = posts.describe_warning(warnings[0])
                self.assertTrue(line.endswith(" / 相違項目: " + ", ".join(expected)), line)
                self.assertNotIn("比較先", line)
                self.assertNotIn("secret", line)
                today = "\n".join(posts.warning_lines(self.hub))
                self.assertNotIn("相違項目", today)
                self.assertNotIn("different_fields", today)
                for name in expected:
                    self.assertNotIn(name, today)
                self.assertNotIn("secret", self.field_ledger()[0].read_text(encoding="utf-8"))

    def test_ledger_conflict_reports_added_recipient(self):
        def note(**fields):
            self.comment_note(self.public, "x.md", [
                ("題", {"id": "x", "observed_at": self.FIELD_STAMP, "share": "public", **fields}, "本文")])

        note()
        self.assertEqual(len(self.load()[0]), 1)
        # 宛先の有無自体が台帳から読めないよう、無い場合も指紋の欄はある。
        self.assertIn("to", self.field_record()["fields"])
        note(to=["a"])
        self.assertEqual(self.load()[1][0]["different_fields"], ["to"])
        note(to=["a"])
        self.field_ledger()[0].unlink()
        self.assertEqual(len(self.load()[0]), 1)
        note()
        self.assertEqual(self.load()[1][0]["different_fields"], ["to"])

    def test_old_or_broken_field_fingerprints_are_ignored_then_refilled(self):
        self.field_post()
        self.load()
        good = self.field_record()["fields"]
        broken = (None, [], "x", {}, {"author": good["author"]}, {**good, "author": 1},
                  {**good, "author": "secret"}, {**good, "unknown": good["author"]})
        for value in broken:
            with self.subTest(value=value):
                # 競合時は相違項目を推測せず、台帳の指紋も作らない。
                self.set_fields(value)
                self.field_post(author="changed")
                items, warnings = self.load()
                self.assertEqual(items, [])
                self.assertNotIn("different_fields", warnings[0])
                self.assertNotIn("相違項目", posts.describe_warning(warnings[0]))
                self.assertEqual(self.field_record().get("fields"), value)
                # 受理済みの内容と一致した読み取りだけで補完する。
                self.field_post()
                items, warnings = self.load()
                self.assertEqual((len(items), warnings), (1, []))
                self.assertEqual(self.field_record()["fields"], good)

    def test_stale_but_wellformed_fingerprints_are_replaced_on_match(self):
        self.field_post()
        self.load()
        good = self.field_record()["fields"]
        self.set_fields({**good, "author": "0" * 16})
        items, warnings = self.load()
        self.assertEqual((len(items), warnings), (1, []))
        self.assertEqual(self.field_record()["fields"], good)

    def test_held_reads_keep_accepted_field_fingerprints(self):
        self.field_post()
        self.load()
        accepted = self.field_record()
        for changes, kind in (({"author": "changed"}, "conflict"),
                              ({"author": "changed", "observed_at": "2026-12-18T09:00:00Z"}, "stale")):
            with self.subTest(kind=kind):
                self.field_post(**changes)
                items, warnings = self.load()
                self.assertEqual((items, [w["kind"] for w in warnings]), ([], [kind]))
                self.assertEqual(self.field_record(), accepted)
        self.field_post()
        items, warnings = self.load()
        self.assertEqual((len(items), warnings), (1, []))
        # 新しい版を受理したときは指紋も新しい版へ進む。
        self.field_post(author="changed", observed_at="2026-12-20T09:00:00Z")
        self.assertEqual(len(self.load()[0]), 1)
        changed = self.field_record()["fields"]
        self.assertEqual([k for k in changed if changed[k] != accepted["fields"][k]], ["author"])

    def test_reconcile_drops_old_field_fingerprints_until_next_read(self):
        for stamp, flags in ((self.FIELD_STAMP, ()), ("2026-12-18T09:00:00Z", ("--reconcile-older",))):
            with self.subTest(flags=flags):
                self.field_post(observed_at="2026-12-19T09:00:00Z")
                self.load()
                self.field_post(author="rebuilt", observed_at=stamp)
                self.load()
                _, out = self.reconcile(*flags)
                token = out.split("確認番号: ")[1].splitlines()[0]
                self.assertEqual(self.reconcile(*flags, "--confirm-reconcile", token)[0], 0)
                # 適用の最後に通常の読み取りが走っても、指紋は再受理した内容のものだけになる。
                self.assertEqual(len(self.load()[0]), 1)
                self.assertEqual("reaccepted_rank" in self.field_record(), bool(flags))
                self.field_post(author="rebuilt", body="changed", observed_at=stamp)
                self.assertEqual(self.load()[1][0]["different_fields"], ["body"])
                self.field_ledger()[0].unlink()

    def test_reaccepted_change_before_refill_does_not_become_baseline(self):
        # 再受理後の変更は競合として保留され、指紋の基準は作られない。
        self.field_post()
        self.load()
        self.field_post(author="rebuilt", observed_at="2026-12-18T09:00:00Z")
        self.load()
        token = self.reconcile("--reconcile-older")[1].split("確認番号: ")[1].splitlines()[0]
        with patch("derivatives.on_restricted"):
            self.assertEqual(self.reconcile("--reconcile-older", "--confirm-reconcile", token)[0], 0)
        self.field_post(author="rebuilt", body="changed", observed_at="2026-12-18T09:00:00Z")
        items, warnings = self.load()
        self.assertEqual((items, [w["kind"] for w in warnings]), ([], ["conflict"]))
        self.assertNotIn("different_fields", warnings[0])
        self.assertNotIn("fields", self.field_record())
        self.field_post(author="rebuilt", observed_at="2026-12-18T09:00:00Z")
        self.assertEqual(len(self.load()[0]), 1)
        self.assertIn("fields", self.field_record())
        self.field_post(author="rebuilt", body="changed", observed_at="2026-12-18T09:00:00Z")
        self.assertEqual(self.load()[1][0]["different_fields"], ["body"])

    def test_reconciled_record_has_no_stale_field_fingerprints(self):
        self.field_post()
        self.load()
        self.field_post(author="rebuilt")
        self.load()
        token = self.reconcile()[1].split("確認番号: ")[1].splitlines()[0]
        with patch("derivatives.on_restricted"):   # 適用直後の読み取りで補完される前の台帳を見る
            self.assertEqual(self.reconcile("--confirm-reconcile", token)[0], 0)
        self.assertNotIn("fields", self.field_record())

    def test_hash_version_change_drops_field_fingerprints(self):
        self.field_post()
        self.load()
        path, ledger = self.field_ledger()
        ledger["hash_version"] = posts.HASH_VERSION - 1
        ledger["versions"]["teams:general:gone"] = dict(ledger["versions"]["teams:general:x"])
        path.write_text(json.dumps(ledger), encoding="utf-8")
        self.assertEqual(len(self.load()[0]), 1)
        versions = self.field_ledger()[1]["versions"]
        self.assertNotIn("fields", versions["teams:general:gone"])
        self.assertIn("fields", versions["teams:general:x"])

    def reconcile(self, *args):
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = posts.main(["check", "--dir", str(self.hub), "--reconcile-source", "teams", *args])
        return code, out.getvalue() + err.getvalue()

    def test_regenerated_teams_reconcile_keeps_history_and_visibility(self):
        stamp = "2026-12-19T09:00:00Z"
        file = post_file(self.private, "teams.md", id="x", observed_at=stamp, visibility="private", body="before")
        post_file(self.public, "mail.md", source="mail", id="m", observed_at=stamp, body="before")
        self.assertEqual(len(self.load()[0]), 2)
        ledger = self.hub / ".goalie/discovery/intake-versions.json"
        old = json.loads(ledger.read_text())
        # 再生成で共有側に移っても以前の非共有は保持する。別ソースの競合は変更しない。
        file.unlink()
        thread_file(self.private, "heartbeat.md", [], count=0)
        file = post_file(self.public, "teams.md", id="x", observed_at=stamp, body="after")
        post_file(self.public, "mail.md", source="mail", id="m", observed_at=stamp, body="after")
        self.assertEqual(self.load()[0], [])
        before = ledger.read_bytes()
        source_bytes = file.read_bytes()
        code, output = self.reconcile()
        self.assertEqual(code, 0, output)
        self.assertIn("再受理候補: 1 件", output)
        token = output.split("確認番号: ")[1].splitlines()[0]
        self.assertEqual(ledger.read_bytes(), before)
        self.assertNotIn("after", output)
        self.assertEqual(self.reconcile("--confirm-reconcile", "bad")[0], 1)
        self.assertEqual(ledger.read_bytes(), before)
        with patch("derivatives.record_restricted", side_effect=OSError("failed")):
            self.assertEqual(self.reconcile("--confirm-reconcile", token)[0], 1)
        self.assertEqual(ledger.read_bytes(), before)
        code, output = self.reconcile("--confirm-reconcile", token)
        self.assertEqual(code, 0, output)
        rows, warnings = self.load()
        self.assertEqual([(r["external_id"], r["visibility"], r["body"]) for r in rows],
                         [("x", "private", "after")])
        self.assertEqual(len([w for w in warnings if w["kind"] == "conflict"]), 1)
        new = json.loads(ledger.read_text())
        self.assertEqual(old["versions"]["mail:general:m"], new["versions"]["mail:general:m"])
        self.assertEqual(old["versions"]["teams:general:x"]["rank"], new["versions"]["teams:general:x"]["rank"])
        self.assertEqual(new["reconciliations"][0]["versions"]["teams:general:x"]["old_hash"],
                         old["versions"]["teams:general:x"]["hash"])
        self.assertEqual(file.read_bytes(), source_bytes)
        self.assertIn("再受理候補: 0 件", self.reconcile()[1])

    def test_reconcile_rejects_changed_input_and_current_conflict(self):
        stamp = "2026-12-19T09:00:00Z"
        post_file(self.public, "a.md", id="x", observed_at=stamp)
        self.load()
        post_file(self.public, "a.md", id="x", observed_at=stamp, body="after")
        code, output = self.reconcile()
        self.assertEqual(code, 0, output)
        token = output.split("確認番号: ")[1].splitlines()[0]
        ledger = self.hub / ".goalie/discovery/intake-versions.json"
        before = ledger.read_bytes()
        post_file(self.public, "a.md", id="x", observed_at=stamp, body="changed again")
        self.assertEqual(self.reconcile("--confirm-reconcile", token)[0], 1)
        self.assertEqual(ledger.read_bytes(), before)
        post_file(self.public, "b.md", id="x", observed_at=stamp, body="conflict")
        self.assertEqual(self.reconcile()[0], 1)
        self.assertEqual(ledger.read_bytes(), before)

    def test_reconcile_never_accepts_older_rank_or_missing_scope(self):
        stamp = "2026-12-19T09:00:00Z"
        post_file(self.public, "a.md", id="x", observed_at=stamp)
        other = post_file(self.public, "b.md", id="y", scope="second", observed_at=stamp)
        self.load()
        post_file(self.public, "a.md", id="x", observed_at="2026-12-18T09:00:00Z", body="older")
        self.assertIn("再受理候補: 0 件", self.reconcile()[1])
        other.unlink()
        self.assertEqual(self.reconcile()[0], 1)
        self.assertIn("再受理候補: 0 件", self.reconcile("--reconcile-scope", "general")[1])

    def test_reconcile_gets_clean_ids_even_when_current_conflict_in_same_scope(self):
        stamp = "2026-12-19T09:00:00Z"
        for ident in ("x", "y"):
            post_file(self.public, f"{ident}.md", id=ident, observed_at=stamp, body="old")
        self.assertEqual(len(self.load()[0]), 2)
        for ident in ("x", "y"):
            post_file(self.public, f"{ident}.md", id=ident, observed_at=stamp, body="new")
        post_file(self.public, "x-copy.md", id="x", observed_at=stamp, body="other")
        ledger = self.hub / ".goalie/discovery/intake-versions.json"
        before = ledger.read_bytes()
        code, output = self.reconcile()
        self.assertEqual(code, 0, output)
        self.assertIn("同一版の競合: 1 件", output)
        self.assertIn("再受理候補: 1 件", output)
        self.assertEqual(ledger.read_bytes(), before)
        token = output.split("確認番号: ")[1].splitlines()[0]
        self.assertEqual(self.reconcile("--confirm-reconcile", token)[0], 0)
        rows, warnings = self.load()
        self.assertEqual([r["external_id"] for r in rows], ["y"])
        self.assertTrue(any(w["kind"] == "conflict" and w.get("other_path") for w in warnings))
        self.assertEqual(json.loads(ledger.read_text())["versions"]["teams:general:x"],
                         json.loads(before)["versions"]["teams:general:x"])

    def test_reconcile_can_skip_broken_or_missing_scopes_and_other_sources(self):
        stamp = "2026-12-19T09:00:00Z"
        for ident in ("clean", "broken", "missing"):
            post_file(self.public, f"{ident}.md", id=ident, scope=ident, observed_at=stamp, body="old")
        post_file(self.public, "mail.md", id="m", source="mail", observed_at=stamp)
        self.assertEqual(len(self.load()[0]), 4)
        for ident in ("clean", "broken"):
            post_file(self.public, f"{ident}.md", id=ident, scope=ident, observed_at=stamp, body="new")
        (self.public / "missing.md").unlink()
        # 集約を読めない別 scope のファイルと別ソースのファイル。全体を止めず該当範囲のみ保留。
        bad = post_file(self.public, "bad.md", id="bad", scope="broken", count=2, observed_at=stamp)
        post_file(self.public, "badmail.md", id="badmail", source="mail", count=2, observed_at=stamp)
        ledger = self.hub / ".goalie/discovery/intake-versions.json"
        old = json.loads(ledger.read_text())
        code, out = self.reconcile()
        self.assertEqual(code, 0, out)
        self.assertIn("再受理候補: 1 件", out)
        self.assertIn(str(bad), out)
        self.assertIn("集約欠落: 1 件", out)
        self.assertNotIn("badmail.md", out)
        token = out.split("確認番号: ")[1].splitlines()[0]
        code, out = self.reconcile("--confirm-reconcile", token)
        self.assertEqual(code, 0, out)
        new = json.loads(ledger.read_text())
        for ident in ("broken", "missing"):
            key = f"teams:{ident}:{ident}"
            self.assertEqual(new["versions"][key], old["versions"][key])
        self.assertNotEqual(new["versions"]["teams:clean:clean"]["hash"], old["versions"]["teams:clean:clean"]["hash"])

    def test_teams_chat_scope_hold_explains_zero_candidates(self):
        args = dict(source="teams-chat", scope="chat", visibility="private")
        post_file(self.private, "a.md", id="a", observed_at="2026-12-19T09:00:00Z", **args)
        self.load()
        post_file(self.private, "a.md", id="a", observed_at="2026-12-19T09:00:00Z", body="changed", **args)
        post_file(self.private, "empty.md", id="empty", body="", **args)
        post_file(self.private, "time.md", id="time", posted_at="", **args)
        broken = thread_file(self.private, "broken.md", [], **args)
        with broken.open("a", encoding="utf-8") as stream:
            stream.write('\n<!-- post {"id": --->\n')
        with redirect_stdout(summary := io.StringIO()):
            self.assertEqual(posts.main(["check", "--dir", str(self.hub), "--summary"]), 1)
        self.assertNotIn(str(self.private), summary.getvalue())
        self.assertIn("前回受理した版台帳との比較）: 1 件", summary.getvalue())
        with redirect_stdout(preview := io.StringIO()):
            self.assertEqual(posts.reconcile_versions(self.hub, "teams-chat"), 1)
        for output in (summary.getvalue(), preview.getvalue()):
            self.assertIn("本文 不足: 1 件", output)
            self.assertIn("posted_at 不足: 1 件", output)
            self.assertIn("コメント境界・JSON 不正または形式混在: 1 件", output)
        self.assertIn("範囲保留で除外: 1 件", preview.getvalue())
        self.assertIn("前回受理した版台帳との同一版の競合: 1 件", preview.getvalue())
        self.assertIn("再受理候補: 0 件", preview.getvalue())
        broken.unlink()
        with redirect_stdout(preview := io.StringIO()):
            self.assertEqual(posts.reconcile_versions(self.hub, "teams-chat"), 0)
        self.assertIn("再受理候補: 1 件", preview.getvalue())

    def test_reconcile_invalid_post_in_same_scope_keeps_other_candidate(self):
        stamp = "2026-12-19T09:00:00Z"
        for ident in ("x", "y"):
            post_file(self.public, f"{ident}.md", id=ident, observed_at=stamp, body="old")
        self.load()
        post_file(self.public, "x.md", id="x", observed_at=stamp, body="new", posted_at="")
        post_file(self.public, "y.md", id="y", observed_at=stamp, body="new")
        code, out = self.reconcile()
        self.assertEqual(code, 0, out)
        self.assertIn("保留投稿: 1 件", out)
        self.assertIn("保留範囲: 0 件", out)
        self.assertIn("再受理候補: 1 件", out)
        self.assertIn("posted_at がありません", out)

    def test_reconcile_unknown_scope_displays_blocker_and_changes_nothing(self):
        stamp = "2026-12-19T09:00:00Z"
        post_file(self.public, "a.md", id="x", observed_at=stamp)
        self.load()
        post_file(self.public, "a.md", id="x", observed_at=stamp, body="new")
        bad = self.private / "unknown.md"
        bad.write_text("not a valid aggregate", encoding="utf-8")
        ledger = self.hub / ".goalie/discovery/intake-versions.json"
        before = ledger.read_bytes()
        code, out = self.reconcile()
        self.assertEqual(code, 1, out)
        self.assertIn(str(bad), out)
        self.assertIn("取得範囲を特定できない", out)
        self.assertNotIn("確認番号:", out)
        self.assertEqual(ledger.read_bytes(), before)

    def test_check_summarizes_ledger_conflicts_but_preserves_reading_errors(self):
        stamp = "2026-12-19T09:00:00Z"
        for i in range(12):
            post_file(self.public, f"{i}.md", id=str(i), observed_at=stamp)
        self.load()
        for i in range(12):
            post_file(self.public, f"{i}.md", id=str(i), observed_at=stamp, body="changed")
        bad = self.public / "bad.md"
        bad.write_text("not an aggregate", encoding="utf-8")
        code, out = self.check_output()
        self.assertEqual(code, 1)
        self.assertIn("版台帳との比較）: 12 件", out)
        self.assertIn(str(bad), out)
        self.assertLessEqual(out.count("前回受理した版台帳との比較"), 4)
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            self.assertEqual(posts.main(["check", "--dir", str(self.hub), "--all-warnings"]), 1)
        self.assertEqual(out.getvalue().count("前回受理した版台帳との比較"), 12)
        self.assertIn(str(bad), out.getvalue())

    def test_reconcile_older_accepts_only_confirmed_version_and_keeps_high_watermark(self):
        high = "2026-12-19T10:00:00Z"
        low = "2026-12-18T10:00:00Z"
        newer = "2026-12-20T10:00:00Z"
        old_file = post_file(self.private, "x.md", id="x", observed_at=high,
                             visibility="private", body="old high")
        post_file(self.public, "mail.md", id="m", source="mail", observed_at=high)
        self.load()
        ledger = self.hub / ".goalie/discovery/intake-versions.json"
        original = json.loads(ledger.read_text())
        old_file.unlink()
        file = post_file(self.public, "x.md", id="x", observed_at=low, body="rebuilt")
        post_file(self.public, "mail.md", id="m", source="mail", observed_at=low, body="older different")
        rows, warnings = self.load()
        self.assertEqual(rows, [])
        self.assertEqual(len([w for w in warnings if w["kind"] == "stale"]), 2)
        before = ledger.read_bytes()
        self.assertIn("古い版 1 件は対象外", self.reconcile()[1])
        code, out = self.reconcile("--reconcile-older")
        self.assertEqual(code, 0, out)
        self.assertIn("うち古い版: 1 件", out)
        token = out.split("確認番号: ")[1].splitlines()[0]
        self.assertEqual(ledger.read_bytes(), before)
        self.assertEqual(self.reconcile("--confirm-reconcile", token)[0], 1)  # older flag is pinned too
        self.assertEqual(ledger.read_bytes(), before)
        self.assertEqual(self.reconcile("--reconcile-older", "--confirm-reconcile", token)[0], 0)
        rows, warnings = self.load()
        self.assertEqual([(r["external_id"], r["body"], r["visibility"]) for r in rows], [("x", "rebuilt", "private")])
        self.assertEqual(posts.model_items(self.hub), [])
        current = json.loads(ledger.read_text())["versions"]
        key = "teams:general:x"
        self.assertEqual(current[key]["rank"], original["versions"][key]["rank"])
        self.assertLess(current[key]["reaccepted_rank"], current[key]["rank"])
        self.assertEqual(current["mail:general:m"], original["versions"]["mail:general:m"])
        self.assertIn("再受理候補: 0 件", self.reconcile("--reconcile-older")[1])
        # 以前の高い版がもう一度届いても採用しない。違う同じ低い版も勝手に採用しない。
        post_file(self.public, "x.md", id="x", observed_at=high, body="old high")
        self.assertEqual(self.load()[0], [])
        self.assertTrue(any(w["kind"] == "stale" and w["identity"] == key for w in self.load()[1]))
        post_file(self.public, "x.md", id="x", observed_at=low, body="different")
        self.assertEqual(self.load()[0], [])
        self.assertTrue(any(w["kind"] == "conflict" and w["identity"] == key for w in self.load()[1]))
        post_file(self.public, "x.md", id="x", observed_at=low, body="rebuilt")
        self.assertEqual(self.load()[0][0]["body"], "rebuilt")
        # 本物の新しい版で例外を解除し、旧版は再び通常どおり拒否する。
        post_file(self.public, "x.md", id="x", observed_at=newer, body="new")
        self.assertEqual(self.load()[0][0]["body"], "new")
        self.assertNotIn("reaccepted_rank", json.loads(ledger.read_text())["versions"][key])
        post_file(self.public, "x.md", id="x", observed_at=low, body="rebuilt")
        self.assertEqual(self.load()[0], [])

    def test_reconcile_older_never_revives_deleted_or_accepts_older_tombstone(self):
        high = "2026-12-19T10:00:00Z"
        low = "2026-12-18T10:00:00Z"
        post_file(self.public, "dead.md", id="dead", observed_at=high, deleted=True, body="")
        post_file(self.public, "live.md", id="live", observed_at=high)
        self.assertEqual(len(self.load()[0]), 2)
        post_file(self.public, "dead.md", id="dead", observed_at=low, body="resurrect")
        post_file(self.public, "live.md", id="live", observed_at=low, deleted=True, body="")
        ledger = self.hub / ".goalie/discovery/intake-versions.json"
        before = ledger.read_bytes()
        code, out = self.reconcile("--reconcile-older")
        self.assertEqual(code, 1, out)
        self.assertNotIn("確認番号:", out)
        self.assertEqual(ledger.read_bytes(), before)

    def test_reconcile_deleted_to_deleted_preserves_high_rank_and_privacy(self):
        high = "2026-12-21T10:00:00Z"
        low = "2026-12-20T10:00:00Z"
        private = post_file(self.private, "x.md", id="x", observed_at=high, deleted=True, body="", title="old")
        post_file(self.public, "same.md", id="same", observed_at=high, deleted=True, title="before")
        self.load()
        ledger = self.hub / ".goalie/discovery/intake-versions.json"
        original = json.loads(ledger.read_bytes())["versions"]
        private.unlink()
        post_file(self.public, "x.md", id="x", deleted=low, body="", title="rebuilt")
        post_file(self.public, "same.md", id="same", deleted=high, title="after", body="")
        code, out = self.reconcile("--reconcile-older")
        self.assertEqual(code, 0, out)
        self.assertIn("再受理候補: 2 件", out)
        token = out.split("確認番号: ")[1].splitlines()[0]
        self.assertEqual(self.reconcile("--reconcile-older", "--confirm-reconcile", token)[0], 0)
        items, warnings = self.load()
        self.assertFalse([w for w in warnings if w["kind"] in ("stale", "conflict")])
        self.assertEqual({r["external_id"] for r in items}, {"x", "same"})
        self.assertTrue(all(r["deleted"] and not r["body"] for r in items))
        self.assertEqual(next(r["visibility"] for r in items if r["external_id"] == "x"), "private")
        records = json.loads(ledger.read_bytes())["versions"]
        self.assertEqual(records["teams:general:x"]["rank"], original["teams:general:x"]["rank"])
        self.assertTrue(records["teams:general:x"]["reaccepted_rank"][1])
        self.assertNotIn("reaccepted_deletion", records["teams:general:x"])
        post_file(self.public, "x.md", id="x", observed_at=high, body="not restored")
        self.assertFalse(any(r["external_id"] == "x" for r in self.load()[0]))

    def test_identical_older_tombstone_is_not_a_new_change(self):
        high = "2026-12-21T10:00:00Z"
        low = "2026-12-20T10:00:00Z"
        post_file(self.public, "x.md", id="x", observed_at=high, deleted=True, body="")
        self.load()
        ledger = self.hub / ".goalie/discovery/intake-versions.json"
        original = json.loads(ledger.read_bytes())["versions"]
        post_file(self.public, "x.md", id="x", deleted=low, body="")
        items, warnings = self.load()
        self.assertEqual(warnings, [])
        self.assertTrue(items[0]["deleted"])
        self.assertEqual(json.loads(ledger.read_bytes())["versions"], original)
        self.assertIn("再受理候補: 0 件", self.reconcile("--reconcile-older")[1])

    def test_explicit_deletion_recovery_is_pinned_and_rejects_ordinary_replay(self):
        high = "2026-12-21T10:00:00Z"
        low = "2026-12-20T10:00:00Z"
        newer = "2026-12-22T10:00:00Z"
        old = post_file(self.private, "restore.md", id="restore", observed_at=high, deleted=True, body="")
        post_file(self.public, "remove.md", id="remove", observed_at=high, body="old live")
        self.load()
        ledger = self.hub / ".goalie/discovery/intake-versions.json"
        before = ledger.read_bytes()
        old.unlink()
        post_file(self.public, "restore.md", id="restore", observed_at=low, body="confirmed live")
        post_file(self.public, "remove.md", id="remove", deleted=low, body="")
        self.assertNotIn("確認番号:", self.reconcile("--reconcile-older")[1])
        self.assertEqual(ledger.read_bytes(), before)
        code, out = self.reconcile("--reconcile-older", "--reconcile-deletion")
        self.assertEqual(code, 0, out)
        self.assertIn("復元 1 件", out)
        self.assertIn("削除 1 件", out)
        self.assertIn("再受理候補: 2 件", out)
        token = out.split("確認番号: ")[1].splitlines()[0]
        self.assertEqual(self.reconcile("--reconcile-older", "--confirm-reconcile", token)[0], 1)
        self.assertEqual(ledger.read_bytes(), before)
        # 確認後に内容が変われば、以前の番号では一件も変更できない。
        post_file(self.public, "restore.md", id="restore", observed_at=low, body="changed")
        self.assertEqual(self.reconcile("--reconcile-older", "--reconcile-deletion", "--confirm-reconcile", token)[0], 1)
        self.assertEqual(ledger.read_bytes(), before)
        post_file(self.public, "restore.md", id="restore", observed_at=low, body="confirmed live")
        code, out = self.reconcile("--reconcile-older", "--reconcile-deletion")
        token = out.split("確認番号: ")[1].splitlines()[0]
        self.assertEqual(self.reconcile("--reconcile-older", "--reconcile-deletion", "--confirm-reconcile", token)[0], 0)
        original = json.loads(before)["versions"]
        current = json.loads(ledger.read_bytes())["versions"]
        for ident in ("restore", "remove"):
            key = "teams:general:" + ident
            self.assertEqual(current[key]["rank"], original[key]["rank"])
            self.assertTrue(current[key]["reaccepted_deletion"])
            self.assertNotEqual(current[key]["reaccepted_rank"][1], current[key]["rank"][1])
        items, warnings = self.load()
        self.assertFalse([w for w in warnings if w["kind"] in ("stale", "conflict")])
        states = {row["external_id"]: row for row in items}
        self.assertFalse(states["restore"]["deleted"])
        self.assertEqual(states["restore"]["visibility"], "private")
        self.assertTrue(states["remove"]["deleted"])
        visible = posts.model_items(self.hub)
        self.assertEqual([(row["external_id"], row["deleted"], row["body"]) for row in visible],
                         [("remove", True, "")])  # 復元しても非共有は拡張しない
        self.assertEqual(posts.guard(self.hub, ["teams:general:restore"], shared=True), "private")
        self.assertEqual(posts.guard(self.hub, ["teams:general:remove"]), "stale")
        post_file(self.public, "restore.md", id="restore", observed_at=high, deleted=True, body="")
        post_file(self.public, "remove.md", id="remove", observed_at=high, body="old live")
        self.assertEqual(self.load()[0], [])
        self.assertNotIn("確認番号:", self.reconcile("--reconcile-older")[1])
        post_file(self.public, "restore.md", id="restore", observed_at=newer, body="new edition")
        post_file(self.public, "remove.md", id="remove", observed_at=newer, body="new edition")
        self.assertEqual(len(self.load()[0]), 2)
        for record in json.loads(ledger.read_bytes())["versions"].values():
            self.assertNotIn("reaccepted_rank", record)
            self.assertNotIn("reaccepted_deletion", record)

    def test_older_identical_content_is_read_without_resetting_highest_rank(self):
        high = "2026-12-19T10:00:00Z"
        low = "2026-12-18T10:00:00Z"
        post_file(self.public, "x.md", id="x", observed_at=high)
        self.load()
        ledger = self.hub / ".goalie/discovery/intake-versions.json"
        before = json.loads(ledger.read_text())["versions"]
        post_file(self.public, "x.md", id="x", observed_at=low)
        rows, warnings = self.load()
        self.assertEqual(len(rows), 1)
        self.assertFalse([w for w in warnings if w["kind"] == "stale"])
        self.assertEqual(json.loads(ledger.read_text())["versions"], before)
        self.assertIn("再受理候補: 0 件", self.reconcile("--reconcile-older")[1])

    def test_reconcile_older_confirmation_refuses_changed_snapshot_and_hash_migration_keeps_ceiling(self):
        high = "2026-12-19T10:00:00Z"
        low = "2026-12-18T10:00:00Z"
        post_file(self.public, "x.md", id="x", observed_at=high, body="old high")
        self.load()
        post_file(self.public, "x.md", id="x", observed_at=low, body="new")
        code, out = self.reconcile("--reconcile-older")
        self.assertEqual(code, 0, out)
        token = out.split("確認番号: ")[1].splitlines()[0]
        ledger = self.hub / ".goalie/discovery/intake-versions.json"
        before = ledger.read_bytes()
        post_file(self.public, "x.md", id="x", observed_at=low, body="changed before apply")
        self.assertEqual(self.reconcile("--reconcile-older", "--confirm-reconcile", token)[0], 1)
        self.assertEqual(ledger.read_bytes(), before)
        _, out = self.reconcile("--reconcile-older")
        token = out.split("確認番号: ")[1].splitlines()[0]
        self.assertEqual(self.reconcile("--reconcile-older", "--confirm-reconcile", token)[0], 0)
        record = json.loads(ledger.read_text())
        record["hash_version"] = 1
        ledger.write_text(json.dumps(record))
        post_file(self.public, "x.md", id="x", observed_at=high, body="old high")
        rows, warnings = self.load()
        self.assertEqual(rows, [])
        self.assertTrue(any(w["kind"] == "stale" for w in warnings))
        migrated = json.loads(ledger.read_text())
        self.assertEqual(migrated["versions"]["teams:general:x"], record["versions"]["teams:general:x"])

    def test_check_summarizes_old_versions(self):
        for i in range(12):
            post_file(self.public, f"{i}.md", id=str(i), observed_at="2026-12-19T09:00:00Z")
        self.load()
        for i in range(12):
            post_file(self.public, f"{i}.md", id=str(i), observed_at="2026-12-18T09:00:00Z", body="older different")
        code, out = self.check_output()
        self.assertEqual(code, 1)
        self.assertIn("古い版を無視しました: 12 件", out)
        self.assertLessEqual(out.count("古い版を無視しました"), 4)
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            self.assertEqual(posts.main(["check", "--dir", str(self.hub), "--all-warnings"]), 1)
        self.assertEqual(out.getvalue().count("古い版を無視しました"), 12)

    def test_conflict_warning_is_only_for_latest_rank_independent_of_scan_order(self):
        old = "2026-12-19T09:00:00Z"
        new = "2026-12-19T10:00:00Z"
        for first_new in (False, True):
            with self.subTest(first_new=first_new):
                root = self.public
                for f in root.glob("*.md"):
                    f.unlink()
                # 同じ版の古い食い違いがあっても、有効な新版が一意に決まるなら現在の競合はない。
                post_file(root, "a.md", id="x", observed_at=new if first_new else old, body="A")
                post_file(root, "b.md", id="x", observed_at=old, body="B")
                post_file(root, "c.md", id="x", observed_at=old if first_new else new, body="C")
                items, warnings = posts.read_places({"public": [root]}, sources={"teams": "public"})
                self.assertEqual(len(items), 1)
                self.assertEqual(items[0]["body"], "A" if first_new else "C")
                self.assertFalse([w for w in warnings if w["kind"] == "conflict"])
                # 新版にも競合があれば警告して保持する。
                post_file(root, "d.md", id="x", observed_at=new, body="D")
                items, warnings = posts.read_places({"public": [root]}, sources={"teams": "public"})
                self.assertEqual(items, [])
                conflicts = [w for w in warnings if w["kind"] == "conflict"]
                self.assertEqual(len(conflicts), 1)
                self.assertIn("body", conflicts[0]["different_fields"])

    def test_minimal_deletion(self):
        post_file(self.public, "a.md", id="x", deleted=True, author="", posted_at="", body="")
        [row], warnings = self.load()
        self.assertTrue(row["deleted"])
        self.assertFalse(warnings)

    def test_deleted_timestamp_formats_and_minimal_records(self):
        deleted_at = "2026-12-20T10:00:00+09:00"
        original_at = "2026-12-19T09:00:00+09:00"
        stamp = posts._moment(deleted_at)
        path = self.comment_note(self.public, "delete.md", [
            ("削除", {"id": "dated", "deleted": deleted_at, "author": "", "at": original_at}, "原文の残り"),
            ("最小", {"id": "minimal", "deleted": deleted_at, "author": None, "at": ""}, ""),
            ("真偽", {"id": "bool", "deleted": True, "author": "", "at": original_at}, ""),
            ("生存", {"id": "live", "deleted": False}, "本文"),
        ], count=False)
        # 取得・集約時刻が新しくても、削除の実時刻を版として使う。
        before = path.read_bytes()
        single = post_file(self.public, "single.md", id="single", posted_at="", author="", deleted=deleted_at, body="")
        rows = [{"id": "array", "deleted": deleted_at}]
        array = self.write(self.public, "array.md",
            "---\nschema_version: 1\nsource: teams\nscope: general\nposts: " + json.dumps(rows) +
            "\n---\n## [post:1] a\n")
        items, warnings = self.load()
        self.assertEqual(warnings, [])
        found = {row["external_id"]: row for row in items}
        self.assertEqual(set(found), {"dated", "minimal", "bool", "live", "single", "array"})
        for ident in ("dated", "minimal", "single", "array"):
            self.assertIs(found[ident]["deleted"], True)
            self.assertEqual(found[ident]["body"], "")
            self.assertEqual(posts._moment(found[ident]["observed_at"]), stamp)
        self.assertEqual(found["dated"]["posted_at"], original_at)
        self.assertEqual(found["minimal"]["posted_at"], deleted_at)
        self.assertTrue(found["bool"]["deleted"])
        self.assertFalse(found["live"]["deleted"])
        self.assertEqual(self.check_output()[0], 0)
        self.assertEqual(path.read_bytes(), before)

    def test_deleted_timestamp_is_not_promoted_by_later_observation(self):
        live = "2026-12-21T09:00:00+09:00"
        early = "2026-12-20T09:00:00+09:00"
        late_observation = "2026-12-22T09:00:00+09:00"
        path = post_file(self.public, "x.md", id="x", observed_at=live, body="新版")
        self.assertEqual(self.load()[0][0]["body"], "新版")
        ledger = self.hub / ".goalie/discovery/intake-versions.json"
        saved = json.loads(ledger.read_text())["versions"]
        post_file(self.public, "x.md", id="x", deleted=early, observed_at=late_observation, body="")
        items, warnings = self.load()
        self.assertEqual(items, [])
        self.assertEqual([w["kind"] for w in warnings], ["stale"])
        self.assertEqual(json.loads(ledger.read_text())["versions"], saved)
        code, out = self.reconcile("--reconcile-older")
        self.assertEqual(code, 1, out)
        self.assertNotIn("確認番号:", out)
        # 同時刻なら従来どおり削除を優先し、生存版の再送で復活しない。
        post_file(self.public, "x.md", id="x", deleted=live, observed_at=late_observation, body="")
        [row], warnings = self.load()
        self.assertTrue(row["deleted"])
        self.assertEqual(warnings, [])
        saved = json.loads(ledger.read_text())["versions"]
        post_file(self.public, "x.md", id="x", observed_at=live, body="新版")
        items, warnings = self.load()
        self.assertEqual(items, [])
        self.assertEqual([w["kind"] for w in warnings], ["stale"])
        self.assertEqual(json.loads(ledger.read_text())["versions"], saved)
        # 本当に新しい版は通常どおり受け取る。
        post_file(self.public, "x.md", id="x", observed_at=late_observation, body="復元")
        self.assertEqual(self.load()[0][0]["body"], "復元")

    def test_invalid_deleted_timestamp_does_not_remove_items(self):
        # 日付だけ、タイムゾーンなし、認識不能、投稿より前を削除確定としない。
        for i, value in enumerate(("2026-12-20", "2026-12-20T00:00:00",
                                    "not-a-date", "2026-12-18T00:00:00Z")):
            post_file(self.public, f"{i}.md", id=f"bad-{i}", deleted=value)
        items, warnings = self.load()
        self.assertEqual(items, [])
        self.assertEqual(len(warnings), 4)
        self.assertTrue(all(w["kind"] == "deleted" for w in warnings))
        ledger = self.hub / ".goalie/discovery/intake-versions.json"
        self.assertEqual(json.loads(ledger.read_text())["versions"], {})

    def test_unknown_intake_keys_warn_only_on_check(self):
        post_file(self.public, "ok.md", id="ok")
        block = dict(posts.read_config(self.hub), me=["山田"], allow_private_copilot=False)
        path = self.hub / posts.CONFIG
        path.write_text(json.dumps({"posts": block}), encoding="utf-8")
        args = ["--dir", str(self.hub)]
        self.assertEqual(posts.main(["check", *args]), 0)

        block.update(soruces={}, extra=True)
        path.write_text(json.dumps({"posts": block}), encoding="utf-8")
        self.assertEqual(self.load()[1], [])
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(posts.main(["list", *args]), 0)
        self.assertEqual(json.loads(out.getvalue())[0]["identity"], "teams:general:ok")
        self.assertEqual(err.getvalue(), "")
        with redirect_stdout(io.StringIO()) as warnings:
            self.assertEqual(posts.main(["check", *args]), 1)
        self.assertIn("soruces", warnings.getvalue())
        self.assertIn("extra", warnings.getvalue())

    def test_cli_list_and_check(self):
        post_file(self.public, "ok.md", id="ok")
        self.write(self.public, "bad.md", "---\nschema_version: 1\n---\n")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(posts.main(["list", "--dir", str(self.hub)]), 0)
        self.assertEqual([item["identity"] for item in json.loads(out.getvalue())], ["teams:general:ok"])
        self.assertIn("1 件", err.getvalue())
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(posts.main(["check", "--dir", str(self.hub)]), 1)
        self.assertIn("bad.md", out.getvalue())
        self.assertIn("source・scope がありません", out.getvalue())

    # ------------------------------------------------------------ 書式の棚卸し・種類（kind）は見ない

    def check_output(self):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = posts.main(["check", "--dir", str(self.hub)])
        return code, out.getvalue()

    def test_inventory_counts_format_drift_without_private_details(self):
        post_file(self.public, "one.md", id="p-1", title="共有の題", extra_key="x", kind="channel")
        thread_file(self.private, "秘密の会議フォルダ/thread.md", [
            {"heading": "秘密の見出し", "post_id": "secret-id-1", "date": "2026-12-19T09:00:00+09:00",
             "author": "秘密の書き手", "body": "秘密の本文"},
            {"id": "secret-id-2", "posted_at": "2026-12-19T10:00:00+09:00", "author": "秘密の書き手",
             "reaction": "like", "body": "秘密の本文2"},
        ], source="mail", scope="秘密のscope", title="秘密の題", kind="meeting")
        stamp = "2026-12-19T09:00:00+09:00"
        self.write(self.public, "dup.md", "", raw=(
            "\ufeff---\r\nschema_version: 1\r\nsource: teams\r\nscope: general\r\nvisibility: public\r\n"
            f"title: a\r\ntitle: b\r\nid: dup\r\nposted_at: {stamp}\r\nauthor: x\r\n---\r\n本文\r\n").encode("utf-8"))
        self.write(self.public, "bad.md", "", raw=b"---\n\xff\xfe\n---\n")
        self.write(self.public, "memo.txt", "メール")
        self.write(self.public, "sub/data.CSV", "a,b")
        self.write(self.public, ".hidden.txt", "x")            # ドットファイルは数えない
        self.write(self.public, "credentials.txt", "x")        # 資格情報らしい名前は数えない
        outside = self.write(self.base, "outside.txt", "x")
        try:
            (self.public / "link.txt").symlink_to(outside)     # リンクはたどらない
        except (OSError, NotImplementedError):
            pass

        report = posts.inventory(self.hub)
        self.assertEqual(report["other"], {".txt": 1, ".csv": 1})
        self.assertEqual((report["unreadable"], report["bom"], report["crlf"]), (1, 1, 1))
        self.assertEqual(report["duplicates"], {"title": 1})
        self.assertEqual(report["unknown_front"], {"extra_key": 1})
        # 非共有の置き場の未知のキーは名前を出さず、区分の件数だけ。
        self.assertEqual(report["unknown_attributes"], {posts.PRIVATE_NAMES: 1})
        self.assertEqual(report["aliases"], {"post_id": 1, "date": 1})
        self.assertNotIn("kinds", report)
        self.assertEqual(report["sources"], {"teams": 3, "mail": 1})
        self.assertEqual(report["schema"], {"1": 4})
        self.assertEqual(report["shapes"], {"1ファイル1投稿": 2, "複数投稿": 1, "投稿なし": 1})
        self.assertEqual([(row["label"], row["files"], row["posts"]) for row in report["roots"]],
                         [("共有1", 3, 2), ("非共有1", 2, 2)])
        text = "\n".join(posts.inventory_lines(report) + [posts.inventory_summary(report)])
        for secret in ("秘密", "secret-id", "p-1", "共有の題", "general", "書き手", "memo", "data",
                       str(self.base), "credentials", "hidden", "link", "reaction"):
            self.assertNotIn(secret, text)
        self.assertIn("extra_key=1", text)
        self.assertIn(".txt=1", text)
        self.assertIn("未知のキー 2 種", posts.inventory_summary(report))
        configure(self.hub)
        self.assertIsNone(posts.inventory(self.hub))   # 置き場所が無ければ棚卸ししない

    def test_inventory_does_not_parse_body_of_misplaced_shared_file(self):
        # 共有の置き場の visibility: private は、読み取りと同じく本文の節・属性を解析しない。
        thread_file(self.public, "misplaced.md", [
            {"heading": "秘密の見出し", "id": "secret-id-1", "posted_at": "2026-12-19T09:00:00+09:00",
             "author": "秘密の書き手", "secret_reaction": "like", "body": "秘密の本文"},
        ], visibility="private", scope="秘密のscope", title="秘密の題")
        report = posts.inventory(self.hub)
        self.assertEqual(report["unknown_attributes"], {})
        self.assertEqual(report["shapes"], {"誤配置（本文は読まない）": 1, "投稿なし": 1})   # 投稿なしは heartbeat
        self.assertEqual(report["sources"], {"teams": 2})
        self.assertEqual([(row["label"], row["files"], row["posts"]) for row in report["roots"]],
                         [("共有1", 1, 0), ("非共有1", 1, 0)])
        text = "\n".join(posts.inventory_lines(report) + [posts.inventory_summary(report)])
        for secret in ("secret_reaction", "秘密", "secret-id", "general"):
            self.assertNotIn(secret, text)
        self.assertIn("共有側の誤配置 1 件", posts.inventory_summary(report))

    def test_inventory_keeps_private_when_visibility_is_repeated_with_other_case(self):
        # visibility: private の後に綴りの違う Visibility: public が来ても緩めず、本文を解析しない。
        stamp = "2026-12-19T09:00:00+09:00"
        self.write(self.public, "dup-vis.md", (
            "---\nschema_version: 1\nsource: teams\nscope: general\nvisibility: private\nVisibility: public\n"
            f"VISIBILITY: public\ncount: 1\n---\n\n## 見出し\nid: secret-id-1\nposted_at: {stamp}\nauthor: a\n"
            "secret_reaction: like\n\n本文\n"))
        report = posts.inventory(self.hub)
        self.assertEqual(report["unknown_attributes"], {})
        self.assertEqual(report["shapes"]["誤配置（本文は読まない）"], 1)
        self.assertNotIn("secret_reaction", "\n".join(posts.inventory_lines(report)))

    def test_inventory_counts_only_the_line_that_ends_the_attribute_run(self):
        stamp = "2026-12-19T09:00:00+09:00"
        # キー名を出すのは共有の置き場の分だけなので、共有の置き場で確かめる。
        self.write(self.public, "runs.md", (
            "---\nschema_version: 1\nsource: teams\nscope: general\nvisibility: public\ncount: 3\n---\n"
            # 1: 属性の並びを終わらせた行だけ数え、続く key: value の行（本文）は数えない
            f"\n## a\nid: p1\nposted_at: {stamp}\nauthor: a\nreaction: like\nsecret-id-1: x\n\n本文\n"
            # 2: 空行の後の本文の key: value は数えない
            f"\n## b\nid: p2\nposted_at: {stamp}\nauthor: a\n\nsecret-id-2: x\nnote-secret: y\n"
            # 3: 直後に既知の属性が来ない見出しは本文（後ろに既知のキーがあっても数えない）
            f"\n## c\nsecret-id-3: x\nid: p3\nposted_at: {stamp}\nauthor: a\n"))
        report = posts.inventory(self.hub)
        self.assertEqual(report["unknown_attributes"], {"reaction": 1})
        text = "\n".join(posts.inventory_lines(report))
        for secret in ("secret-id", "note-secret"):
            self.assertNotIn(secret, text)

    def test_inventory_shows_only_identifier_like_values(self):
        post_file(self.private, "a.md", id="a1", source="秘密の取得元", schema_version="版 1", kind="whiteboard-secret")
        post_file(self.private, "b.md", id="b1", source="mail.v2", kind="ＭＡＩＬ")
        post_file(self.private, "c.md", id="c1", source="x" * 41, kind="secret-dm-room")
        post_file(self.private, "d.md", id="d1", kind="Email")
        report = posts.inventory(self.hub)
        # 未登録の source は識別子の形（mail.v2 など）でも名前を出さない。teams の 1 件は heartbeat。
        self.assertEqual(report["sources"], {"(未登録)": 3, "teams": 2})
        post_file(self.private, "channel.md", id="ch1", source="teams-channel")
        post_file(self.private, "chat.md", id="c1", source="teams-chat")
        named = posts.inventory(self.hub)
        self.assertEqual(named["sources"]["teams-channel"], 1)
        self.assertEqual(named["sources"]["teams-chat"], 1)
        self.assertNotIn("秘密の取得元", named["sources"])
        self.assertEqual(report["schema"], {"(その他)": 1, "1": 4})
        text = "\n".join(posts.inventory_lines(report) + [posts.inventory_summary(report)])
        for secret in ("秘密", "版", "whiteboard", "secret", "x" * 41, "mail.v2"):
            self.assertNotIn(secret, text)

    def test_check_exit_code_ignores_format_drift_but_not_unknown_settings(self):
        post_file(self.public, "ok.md", id="ok", extra_key="揺れ")
        thread_file(self.public, "t.md", [{"id": "t1", "posted_at": "2026-12-19T09:00:00+09:00", "author": "a",
                                           "reaction": "x", "body": "b"}])
        self.write(self.public, "memo.txt", "x")
        code, output = self.check_output()
        self.assertEqual(code, 0, output)
        tail = output[output.index("棚卸し"):]
        for part in ("extra_key=1", "reaction=1", ".txt=1", "共有1 ファイル 2 件・投稿 2 件"):
            self.assertIn(part, tail)
        self.assertNotIn(str(self.base), tail)

        path = self.hub / posts.CONFIG
        data = json.loads(path.read_text(encoding="utf-8"))
        data["posts"].update(archive_shared=[str(self.public)], teams={"x": "public"})
        path.write_text(json.dumps(data), encoding="utf-8")
        code, output = self.check_output()
        self.assertEqual(code, 1)
        self.assertIn("'archive_shared'", output)
        self.assertIn("棚卸し", output)
        self.assertEqual(posts.unknown_config_keys(data["posts"]), ["archive_shared", "teams"])
        # 旧キーで共有は広がらない（teams 以外の未登録ソースは非共有のまま）。
        post_file(self.public, "wiki.md", id="w1", source="wiki")
        items = {item["external_id"]: item["visibility"] for item in self.load()[0]}
        self.assertEqual(items["w1"], "private")

    def test_kind_narrows_dm_meeting_and_unknown_but_known_shared_kinds_follow_other_rules(self):
        """kind: dm / meeting / 未知は非共有に狭める。既知の共有 kind は従来どおり。共有化の根拠にはしない。"""
        configure(self.hub, [self.public], [self.private], sources={"teams": "public", "mail": "private"})
        at = "2026-12-19T09:00:00+09:00"
        post_file(self.public, "ok.md", id="ok", kind="channel")
        post_file(self.public, "chat.md", id="chat", kind="chat")
        post_file(self.public, "plain.md", id="plain")
        post_file(self.public, "dm.md", id="dm", kind="dm")
        post_file(self.public, "meet.md", id="meet", kind="meeting")
        post_file(self.public, "odd.md", id="odd", kind="whiteboard")
        post_file(self.public, "public-dm.md", id="public-dm", kind="dm", visibility="public")
        post_file(self.private, "private.md", id="private", kind="channel")
        post_file(self.public, "explicit.md", id="explicit", kind="channel", visibility="private")
        header = "---\nschema_version: 1\nsource: teams\nscope: general\nvisibility: public\n"
        self.write(self.public, "sections.md", header + (
            f"kind: meeting\nKind: chat\ncount: 2\n---\n\n## a\nkind: dm\nid: section\nposted_at: {at}\n"
            f"author: a\n\n秘密\n\n## b\nid: shared-section\nkind: channel\nposted_at: {at}\nauthor: a\n\n共有\n"))
        comment = {"id": "comment", "at": at, "kind": "meeting", "share": "public"}
        self.write(self.public, "comment.md", header + "---\n# 投稿\n<!-- post " + json.dumps(comment) + " -->\n本文\n")
        front = {"id": "array", "posted_at": at, "kind": "dm", "visibility": "public"}
        self.write(self.public, "array.md", header + "posts: " + json.dumps([front]) + "\n---\n## [post:1] 投稿\n本文\n")
        items, warnings = self.load()
        shared = {"ok", "chat", "plain"}
        self.assertEqual({r["external_id"]: r["visibility"] for r in items},
                         {**dict.fromkeys(shared, "public"), "private": "private"})
        misplaced = {w["identity"] for w in warnings if w["kind"] == "misplaced"}
        self.assertTrue({"teams:general:dm", "teams:general:meet", "teams:general:odd", "teams:general:public-dm",
                         "teams:general:comment", "teams:general:array", "teams:general:explicit"} <= misplaced)
        self.assertEqual(posts.guard(self.hub, ["teams:general:dm"]), "private")
        self.assertEqual(posts.guard(self.hub, ["teams:general:ok"]), "ok")
        self.assertEqual(posts.kind_state("dm"), "private")
        self.assertEqual(posts.kind_state("whiteboard"), "unknown")
        self.assertEqual(posts.kind_state("channel"), "known")
        report = posts.inventory(self.hub)
        self.assertEqual((report["unknown_front"], report["unknown_attributes"]), ({}, {}))

    def test_kind_file_channel_post_dm_duplicate_and_unregistered_source(self):
        configure(self.hub, [self.public], [self.private], sources={"teams": "public"})
        at = "2026-12-19T09:00:00+09:00"
        header = "---\nschema_version: 1\nsource: teams\nscope: general\nvisibility: public\nkind: channel\n"
        self.write(self.public, "mixed.md", header + (
            f"count: 1\n---\n\n## a\nkind: dm\nid: post-dm\nposted_at: {at}\nauthor: a\n\n秘密\n"))
        self.write(self.public, "dup.md",
                   "---\nschema_version: 1\nsource: teams\nscope: general\nvisibility: public\n"
                   f"kind: dm\nKind: channel\nid: dup\nposted_at: {at}\nauthor: a\n---\n本文\n")
        post_file(self.public, "open.md", id="open-kind", source="wiki", kind="channel")
        items, warnings = self.load()
        misplaced = {w["identity"] for w in warnings if w["kind"] == "misplaced"}
        self.assertTrue({"teams:general:post-dm", "teams:general:dup"} <= misplaced)
        self.assertEqual({item["external_id"]: item["visibility"] for item in items}.get("open-kind"), "private")
        # 共有登録なしの取得元は kind: channel でも共有にしない
        configure(self.hub, [self.public], [self.private], sources={})
        items, _ = self.load()
        self.assertEqual({item["external_id"]: item["visibility"] for item in items}.get("open-kind"), "private")

    def test_private_posts_reach_the_model_only_when_explicitly_allowed(self):
        post_file(self.private, "dm.md", id="d1", visibility="private", body="非共有の本文")
        path = self.hub / posts.CONFIG
        data = json.loads(path.read_text(encoding="utf-8"))
        identity = "teams:general:d1"
        for value, allowed in ((None, False), (True, True), (False, False), ("yes", False), (1, False)):
            with self.subTest(value):
                data["posts"].pop("allow_private_copilot", None)
                if value is not None:
                    data["posts"]["allow_private_copilot"] = value
                path.write_text(json.dumps(data), encoding="utf-8")
                self.assertEqual([item["identity"] for item in posts.model_items(self.hub)], [identity] if allowed else [])
                self.assertEqual(posts.guard(self.hub, [identity]), "ok" if allowed else "private")
                self.assertIs(posts.allowed(self.hub, {"visibility": "private"}), allowed)

    def test_private_post_moved_to_shared_place_stays_private(self):
        # 非共有に置いた投稿を、同じ ID のまま共有へ移しても戻さない。
        stamp = "2026-12-19T09:00:00Z"
        chat = post_file(self.private, "chat.md", id="x", observed_at=stamp, updated_at=stamp)
        [item], _ = self.load()
        self.assertEqual(item["visibility"], "private")
        chat.unlink()
        newer = "2026-12-20T09:00:00Z"   # 版を進めても、非共有の記録は緩まない
        post_file(self.public, "moved.md", id="x", observed_at=newer, updated_at=newer)
        [item], _ = self.load()
        self.assertEqual(item["visibility"], "private")

    def test_strictest_visibility(self):
        self.assertEqual(posts.strictest("public", "Private"), "Private")
        self.assertEqual(posts.strictest("private", "public"), "private")

    def test_private_declaration_with_incomplete_post_still_stops_shared_copy(self):
        # 公開で取り込んだ投稿を、同じ ID のまま visibility: private にして posted_at を欠落させても、欠落ではなく非共有で止める。
        at = "2026-12-19T09:00:00+09:00"
        identity = "teams:general:sec"
        path = thread_file(self.public, "t.md", [{"id": "sec", "posted_at": at, "author": "a", "body": "共有"}])
        self.assertEqual(posts.guard(self.hub, [identity]), "ok")
        thread_file(self.public, "t.md", [{"id": "sec", "visibility": "private", "body": "秘密の本文"}])
        items, warnings = self.load()
        self.assertEqual(items, [])
        self.assertIn(identity, [w["identity"] for w in warnings if w["kind"] == "misplaced"])
        self.assertNotIn("秘密の本文", json.dumps(warnings, ensure_ascii=False))
        self.assertEqual(posts.guard(self.hub, [identity]), "private")
        path.unlink()

    def test_private_declaration_in_invalid_frontmatter_file_still_stops_shared_copy(self):
        at = "2026-12-19T09:00:00+09:00"
        cases = {
            # frontmatter の必須欄（schema_version）欠落＋投稿節の visibility: private
            "missing": "---\nsource: teams\nscope: general\nvisibility: public\ncount: 1\n---\n"
                       f"\n## a\nid: {{id}}\nposted_at: {at}\nvisibility: private\n\n秘密の本文\n",
            # frontmatter の visibility が不正＋投稿節の visibility: private
            "badvis": "---\nschema_version: 1\nsource: teams\nscope: general\nvisibility: maybe\ncount: 1\n---\n"
                      f"\n## a\nid: {{id}}\nposted_at: {at}\nauthor: a\nvisibility: private\n\n秘密の本文\n",
            # count の不一致＋投稿節の visibility: private
            "count": "---\nschema_version: 1\nsource: teams\nscope: general\nvisibility: public\ncount: 5\n---\n"
                     f"\n## a\nid: {{id}}\nposted_at: {at}\nauthor: a\nvisibility: private\n\n秘密の本文\n",
            # frontmatter の終端なし＋frontmatter の visibility: private（1 ファイル 1 投稿）
            "unclosed": f"---\nschema_version: 1\nsource: teams\nscope: general\nvisibility: public\nvisibility: private\nid: {{id}}\n",
            # frontmatter の終端なし＋投稿節の visibility: private
            "unclosed-section": "---\nschema_version: 1\nsource: teams\nscope: general\nvisibility: public\n"
                                f"\n## a\nid: {{id}}\nposted_at: {at}\nvisibility: private\n\n秘密の本文\n",
        }
        for name, template in cases.items():
            with self.subTest(name):
                ident = f"sec-{name}"
                identity = f"teams:general:{ident}"
                path = post_file(self.public, f"{name}.md", id=ident)
                self.assertEqual(posts.guard(self.hub, [identity]), "ok")
                self.write(self.public, f"{name}.md", template.format(id=ident))
                items, warnings = self.load()
                self.assertNotIn(identity, [item["identity"] for item in items])
                self.assertIn(identity, [w["identity"] for w in warnings if w["kind"] == "misplaced"])
                self.assertNotIn("秘密の本文", json.dumps(warnings, ensure_ascii=False))
                self.assertEqual(posts.guard(self.hub, [identity]), "private")
                path.unlink()

    def test_private_declaration_without_resolved_id_only_warns(self):
        # ID が特定できなければ従来どおり警告だけ（ほかの投稿を止めない）。
        at = "2026-12-19T09:00:00+09:00"
        post_file(self.public, "ok.md", id="ok")
        self.write(self.public, "t.md", "---\nsource: teams\nscope: general\nvisibility: public\ncount: 1\n---\n"
                                       f"\n## a\nid: 未確定\nposted_at: {at}\nvisibility: private\n\n秘密の本文\n")
        items, warnings = self.load()
        self.assertEqual([item["external_id"] for item in items], ["ok"])
        self.assertEqual([w for w in warnings if w["kind"] == "misplaced"], [])
        self.assertIn("fields", [w["kind"] for w in warnings])
        self.assertEqual(posts.guard(self.hub, ["teams:general:ok"]), "ok")

    def test_inventory_uses_effective_visibility_not_the_place(self):
        # 共有の置き場でも、実効的に共有でないファイル・投稿の未知のキー名と、非共有で登録した source 名は出さない。
        at = "2026-12-19T09:00:00+09:00"
        configure(self.hub, [self.public], [self.private],
                  sources={"teams": "public", "mail": "private", "secret-src": "private", "open-src": "public"})
        # 1: 共有の置き場の visibility: private（誤配置）
        post_file(self.public, "misplaced.md", id="m1", visibility="private", misplacedkey="秘密の値")
        # 2: 未登録の取得元（非共有として読む）
        post_file(self.public, "unreg.md", id="u1", source="unknown-src", unregkey="秘密の値")
        # 3: visibility が不正（共有と確認できない）
        post_file(self.public, "badvis.md", id="b1", visibility="maybe", badviskey="秘密の値")
        # 4: 非共有で登録した任意の取得元と、非共有で登録した mail
        post_file(self.public, "s1.md", id="s1", source="secret-src")
        post_file(self.private, "mail.md", id="s2", source="mail", visibility="private")
        # 5: 共有のファイルでも、投稿節で非共有を宣言した投稿の未知のキー名は出さない
        self.write(self.public, "sections.md", (
            "---\nschema_version: 1\nsource: open-src\nscope: general\nvisibility: public\ncount: 2\n---\n"
            f"\n## a\nid: p1\nposted_at: {at}\nauthor: a\nvisibility: private\nsectionsecretkey: x\n\n本文\n"
            f"\n## b\nid: p2\nposted_at: {at}\nauthor: a\nshownkey: x\n\n本文\n"))
        report = posts.inventory(self.hub)
        self.assertEqual(report["unknown_front"], {posts.PRIVATE_NAMES: 3})
        self.assertEqual(report["unknown_attributes"], {posts.PRIVATE_NAMES: 1, "shownkey": 1})
        self.assertEqual(report["sources"], {"teams": 3, "open-src": 1, "(未登録)": 1,
                                             posts.PRIVATE_SOURCE_VALUE: 2})   # teams の 1 件は heartbeat
        text = "\n".join(posts.inventory_lines(report) + [posts.inventory_summary(report)])
        for secret in ("misplacedkey", "unregkey", "badviskey", "sectionsecretkey", "秘密", "secret-src",
                       "unknown-src", "mail="):
            self.assertNotIn(secret, text)
        for shown in ("shownkey=1", "open-src=1"):
            self.assertIn(shown, text)

    def test_inventory_hides_raw_names_from_the_private_place(self):
        # 非共有の置き場の未登録の source・未知のキー・拡張子は、識別子の形でも棚卸しに名前を出さない。
        stamp = "2026-12-19T09:00:00+09:00"
        self.write(self.private, "x.md", (
            "---\nschema_version: 2\nsource: acme-secret-project\nscope: s\nvisibility: private\n"
            "secretfrontkey: v\nsecretfrontkey: w\ncount: 1\n---\n"
            f"\n## a\nid: p1\nposted_at: {stamp}\nauthor: a\nsecretattrkey: x\n本文\n"))
        self.write(self.private, "y.secretext", "x")
        self.write(self.public, "z.txt", "x")
        post_file(self.public, "pub.md", id="p2", source="registered-src", pubkey="x")
        configure(self.hub, [self.public], [self.private], sources={"teams": "public", "registered-src": "public"})
        report = posts.inventory(self.hub)
        self.assertEqual(report["unknown_front"], {posts.PRIVATE_NAMES: 2, "pubkey": 1})   # 重ねた 2 行分
        self.assertEqual(report["unknown_attributes"], {posts.PRIVATE_NAMES: 1})
        self.assertEqual(report["duplicates"], {posts.PRIVATE_NAMES: 1})
        self.assertEqual(report["other"], {posts.PRIVATE_NAMES: 1, ".txt": 1})
        self.assertEqual(report["sources"], {"(未登録)": 1, "registered-src": 1, "teams": 1})   # teams は heartbeat
        self.assertEqual(report["schema"], {"(その他)": 1, "1": 2})
        text = "\n".join(posts.inventory_lines(report) + [posts.inventory_summary(report)])
        for secret in ("acme", "secretfrontkey", "secretattrkey", "secretext"):
            self.assertNotIn(secret, text)
        for shown in ("pubkey=1", ".txt=1", "registered-src=1"):
            self.assertIn(shown, text)

    # ------------------------------------------------------------ 非共有の境界（レビュー P1）

    def test_teams_chat_and_meeting_never_reach_the_model_even_if_declared_public(self):
        post_file(self.public, "dm.md", id="d1", source="teams", channel="teams/chat/person", body="DM の本文")
        post_file(self.public, "meeting.md", id="m1", source="teams-meeting", scope="定例", body="会議の本文")
        thread_file(self.public, "chat.md", [
            {"id": "c1", "posted_at": "2026-12-19T09:00:00+09:00", "author": "田中", "channel": "chat/田中",
             "body": "投稿だけチャット"},
            {"id": "ok", "posted_at": "2026-12-19T09:00:00+09:00", "author": "田中", "body": "共有"},
        ])
        items, warnings = self.load()
        self.assertEqual([item["external_id"] for item in items], ["ok"])
        self.assertEqual([item["external_id"] for item in posts.model_items(self.hub)], ["ok"])
        self.assertEqual(len([w for w in warnings if "非共有" in w["reason"]]), 3)
        self.assertNotIn("本文", json.dumps(warnings, ensure_ascii=False))
        # 非共有の置き場では読めて、非共有として扱う。
        post_file(self.private, "dm.md", id="d2", source="teams", channel="teams/chat/person", visibility="public")
        post_file(self.private, "meeting.md", id="m2", source="meeting", visibility="public")
        private = {item["external_id"]: item["visibility"] for item in self.load()[0]}
        self.assertEqual((private["d2"], private["m2"]), ("private", "private"))

    def test_source_ceiling_can_be_tightened_but_not_loosened(self):
        configure(self.hub, [self.public], [self.private], sources={"teams": "public", "teams-dm": "public"})
        with self.assertRaisesRegex(ValueError, "非共有に固定"):
            self.load()
        configure(self.hub, [self.public], [self.private], sources={"teams": "public", "chat": "maybe"})
        with self.assertRaisesRegex(ValueError, "public か private"):
            self.load()
        configure(self.hub, [self.public], [self.private], sources={"teams": "private"})
        post_file(self.public, "a.md", id="x", body="共有の上限が非共有")
        items, warnings = self.load()
        self.assertEqual(items, [])
        self.assertIn("非共有", warnings[0]["reason"])

    def _set_kinds(self, kinds):
        path = self.hub / posts.CONFIG
        data = json.loads(path.read_text(encoding="utf-8"))
        data["posts"]["kinds"] = kinds
        path.write_text(json.dumps(data), encoding="utf-8")

    def test_meetings_are_shared_only_by_explicit_settings(self):
        """会議は既定で非共有。取得元は sources、種類と Teams の会議の位置は kinds で、別々に共有へ切り替えられる。"""
        at = "2026-12-19T09:00:00+09:00"
        post_file(self.public, "source.md", id="source", source="teams-meeting")
        post_file(self.public, "kind.md", id="kind", kind="meeting")
        post_file(self.public, "place.md", id="place", channel="teams/meeting/定例")
        thread_file(self.public, "section.md", [
            {"id": "section", "posted_at": at, "author": "田中", "kind": "meeting", "body": "議事"}])
        post_file(self.public, "dm.md", id="dm", kind="dm")
        post_file(self.public, "chat.md", id="chat", channel="teams/chat/person")
        post_file(self.public, "mixed.md", id="mixed", kind="meeting", channel="teams/meeting/dm")
        self.write(self.public, "odd.md", "---\nschema_version: 1\nsource: teams\nscope: general\n"
                   f"kind: meeting\nKind: whiteboard\nid: odd\nposted_at: {at}\nauthor: a\n---\n本文\n")
        post_file(self.public, "declared.md", id="declared", kind="meeting", visibility="private")

        ledger = self.hub / ".goalie/discovery/intake-versions.json"

        def shared(fresh=True):
            if fresh:   # 一度非共有と記録した投稿は戻らないので、設定ごとに台帳の無い状態から読む
                ledger.unlink(missing_ok=True)
            return {row["external_id"] for row in self.load()[0] if row["visibility"] == "public"}

        items, warnings = self.load()
        self.assertEqual(items, [])
        reasons = {w["identity"].rpartition(":")[2]: w["reason"] for w in warnings}
        self.assertIn("posts.sources", reasons["source"])
        for ident in ("kind", "place", "section"):
            self.assertIn("posts.kinds", reasons[ident])
        both = {"teams": "public", "teams-meeting": "public"}
        configure(self.hub, [self.public], [self.private], sources=both)
        self.assertEqual(shared(fresh=False), set())   # 過去の非共有の記録は設定を変えても戻さない
        self.assertEqual(shared(), {"source"})
        self._set_kinds({"meeting": "public"})
        self.assertEqual(shared(), {"source", "kind", "place", "section"})
        self.assertEqual({row["external_id"] for row in posts.model_items(self.hub)},
                         {"source", "kind", "place", "section"})
        self.assertIn("共有可: meeting", posts.sources_line(posts.read_config(self.hub)))
        # kinds は取得元の登録の代わりにならない。
        configure(self.hub, [self.public], [self.private], sources={})
        self.assertEqual(shared(), set())
        # 非共有に戻せる。
        configure(self.hub, [self.public], [self.private], sources=both)
        self.assertIn("kind", shared())
        self._set_kinds({"meeting": "private"})
        self.assertEqual(shared(fresh=False), {"source"})

    def release(self, *args, target=("--release-meetings",)):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            code = posts.main(["check", "--dir", str(self.hub), *target, *args])
        return code, out.getvalue()

    def test_unknown_kinds_are_shared_only_when_registered(self):
        at = "2026-12-19T09:00:00+09:00"
        header = "---\nschema_version: 1\nsource: teams\nscope: general\nvisibility: public\n"
        post_file(self.public, "board.md", id="board", kind="White_Board")
        post_file(self.public, "memo.md", id="memo", kind="memo")
        post_file(self.private, "private.md", id="private", kind="white-board")
        # 重ねた種類は、1 つでも共有可でなければ非共有（順番によらない）。
        for name, kinds in {"bm": ("white-board", "memo"), "mb": ("memo", "white-board"),
                            "bg": ("white-board", "meeting"), "gb": ("meeting", "white-board"),
                            "bd": ("white-board", "dm")}.items():
            self.write(self.public, f"{name}.md", header + f"kind: {kinds[0]}\nKind: {kinds[1]}\nid: {name}\n"
                       f"posted_at: {at}\nauthor: a\n---\n本文\n")
            self.write(self.public, f"{name}-post.md", header + f"kind: {kinds[0]}\ncount: 1\n---\n\n## a\n"
                       f"kind: {kinds[1]}\nid: {name}-post\nposted_at: {at}\nauthor: a\n\n本文\n")
        ledger = self.hub / ".goalie/discovery/intake-versions.json"

        def shared(kinds):
            self._set_kinds(kinds)
            ledger.unlink(missing_ok=True)
            return {key for key, value in self._visibilities().items() if value == "public"}

        self.assertEqual(shared({}), set())
        self.assertTrue(any("posts.kinds" in w["reason"] for w in self.load()[1] if w["identity"].endswith(":memo")))
        self.assertEqual(shared({"white-board": "public"}), {"board"})
        self.assertEqual(shared({"white-board": "public", "memo": "private"}), {"board"})
        self.assertEqual(shared({"meeting": "public"}), set())
        self.assertEqual(shared({"white-board": "public", "memo": "public", "meeting": "public"}),
                         {"board", "memo", "bm", "mb", "bg", "gb", "bm-post", "mb-post", "bg-post", "gb-post"})
        self.assertEqual(self._visibilities()["private"], "private")

    def test_release_source_returns_other_recorded_posts_after_confirmation(self):
        moved = post_file(self.private, "moved.md", id="moved")
        other = post_file(self.private, "other.md", id="other", scope="別")
        post_file(self.private, "keep.md", id="keep")
        post_file(self.private, "keep2.md", id="keep2", scope="別")
        post_file(self.public, "board.md", id="board", kind="whiteboard")
        post_file(self.public, "wiki.md", id="wiki", source="wiki")
        post_file(self.public, "dm.md", id="dm", kind="dm")
        self.load()
        for file in (moved, other):
            file.rename(self.public / file.name)
        self._set_kinds({"whiteboard": "public"})
        self.assertNotIn("public", self._visibilities().values())
        self.assertIn("戻せる会議の投稿: 0 件", self.release()[1])
        target = ("--release-source", "Teams", "--release-scope", "general")
        code, output = self.release(target=target)
        self.assertEqual(code, 0, output)
        self.assertIn("戻せる投稿: 2 件", output)
        for name in ("other.md", "wiki.md", "dm.md", "keep.md"):
            self.assertNotIn(name, output)
        token = output.split("確認番号: ")[1].splitlines()[0]
        # 確認番号は対象の指定にも固定する。
        self.assertEqual(self.release("--confirm-release", token, target=target[:2])[0], 1)
        self.assertEqual(self.release("--confirm-release", token, target=target)[0], 0)
        self.assertEqual({key for key, value in self._visibilities().items() if value == "public"}, {"moved", "board"})
        for bad in (("--release-scope", "general"), ("--release-meetings", "--release-source", "teams"), ()):
            with self.subTest(bad=bad), self.assertRaises(SystemExit):
                self.release("--confirm-release", token, target=bad)

    def _visibilities(self):
        return {row["external_id"]: row["visibility"] for row in self.load()[0]}

    def test_release_meetings_returns_only_meetings_after_confirmation(self):
        import posts_mark
        both = {"teams": "public", "teams-meeting": "public"}
        post_file(self.public, "source.md", id="source", source="teams-meeting")
        post_file(self.public, "kind.md", id="kind", kind="meeting")
        post_file(self.public, "dm.md", id="dm", kind="dm")
        moved = post_file(self.private, "a.md", id="moved", kind="meeting")
        both_sides = post_file(self.private, "b.md", id="both", kind="meeting")
        plain = post_file(self.private, "c.md", id="plain")
        post_file(self.private, "keep.md", id="keep")   # 非共有側の取得範囲を残す
        items = {row["external_id"]: row for row in self.load()[0]}
        self.assertEqual(self.release()[0], 0)
        self.assertIn("戻せる会議の投稿: 0 件", self.release()[1])   # 設定する前は候補にしない
        ledger = posts_mark.load_ledger(self.hub)
        ledger["marks"]["teams:general:moved"] = {"body_hash": items["moved"]["body_hash"], "visibility": "private",
                                                  "assignee": "田中"}
        posts_mark.save_ledger(self.hub, ledger)
        configure(self.hub, [self.public], [self.private], sources=both)
        self._set_kinds({"meeting": "public"})
        for file in (moved, plain):   # 共有側へ移した
            file.rename(self.public / file.name)
        (self.public / "b.md").write_bytes(both_sides.read_bytes())
        before = self._visibilities()
        self.assertEqual({before[key] for key in ("source", "kind", "moved", "both", "plain", "keep")}, {"private"})
        path = self.hub / ".goalie/discovery/intake-versions.json"
        raw = path.read_bytes()
        code, output = self.release()
        self.assertEqual(code, 0, output)
        self.assertIn("戻せる会議の投稿: 3 件", output)
        self.assertIn("kind.md: 1 件", output)
        for name in ("dm.md", "b.md", "c.md"):
            self.assertNotIn(name, output)
        self.assertEqual(path.read_bytes(), raw)   # 確認だけでは変えない
        token = output.split("確認番号: ")[1].splitlines()[0]
        self.assertEqual(self.release("--confirm-release", "bad")[0], 1)
        self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(self.release("--confirm-release", token)[0], 0)
        after = self._visibilities()
        self.assertEqual({key for key, value in after.items() if value == "public"}, {"source", "kind", "moved"})
        self.assertEqual(after["plain"], "private")
        self.assertEqual(posts_mark.load_ledger(self.hub)["marks"]["teams:general:moved"]["assignee"], "田中")
        self.assertIn("戻せる会議の投稿: 0 件", self.release()[1])
        self.assertEqual(len(json.loads(path.read_text(encoding="utf-8"))["releases"][0]["identities"]), 3)
        self._set_kinds({"meeting": "private"})   # 設定を戻せばまた非共有になる
        self.assertNotIn("kind", self._visibilities())

    def test_release_meetings_holds_changed_or_unreadable_posts(self):
        stamp = "2026-12-19T09:00:00Z"
        file = post_file(self.public, "kind.md", id="kind", kind="meeting", observed_at=stamp)
        self.load()
        self._set_kinds({"meeting": "public"})
        self.load()   # 版も非共有として記録される
        token = self.release()[1].split("確認番号: ")[1].splitlines()[0]
        post_file(self.public, "kind.md", id="kind", kind="meeting", observed_at=stamp, body="同じ版で差し替え")
        code, output = self.release()
        self.assertEqual(code, 1)
        self.assertIn("保留: 1 件", output)
        self.assertEqual(self.release("--confirm-release", token)[0], 1)
        file.unlink()
        post_file(self.public, "kind.md", id="kind", kind="meeting", observed_at=stamp)
        (self.private / "broken.md").write_bytes(b"\xff\xfe\x00")   # 非共有の写しかもしれない
        code, output = self.release()
        self.assertEqual(code, 1)
        self.assertNotIn("確認番号", output)
        self.assertEqual(self._visibilities(), {"kind": "private"})

    def test_invalid_kinds_are_rejected_and_old_settings_do_not_widen(self):
        for kinds in ({"dm": "public"}, {"DM": "private"}, {"meeting-chat": "public"}, {"meeting": "maybe"}, {"mail": "public"},
                      {"会議": "public"}, {" ": "public"}, {"a\nb": "public"}, ["meeting"], {"meeting": ["public"]}):
            with self.subTest(kinds=kinds):
                self._set_kinds(kinds)
                with self.assertRaisesRegex(ValueError, "posts.kinds"):
                    self.load()
        merged = posts.config_block({"posts": {"kinds": {"meeting": "public"}}, "intake": {}})
        self.assertFalse(posts.read_sources(merged).kinds)
        self.assertNotEqual(posts._cache_stamp(posts.read_sources({"kinds": {"meeting": "public"}})),
                            posts._cache_stamp(posts.read_sources({})))

    def test_unregistered_source_is_private(self):
        post_file(self.public, "wiki.md", id="w1", source="wiki", body="未登録")
        post_file(self.public, "ok.md", id="ok")
        items, warnings = self.load()
        self.assertEqual({item["external_id"]: item["visibility"] for item in items}, {"w1": "private", "ok": "public"})
        self.assertEqual([item["external_id"] for item in posts.model_items(self.hub)], ["ok"])
        [warning] = warnings
        self.assertIn("未登録", warning["reason"])
        self.assertTrue(warning.get("heartbeat_only"))   # 取り込みは止めない（移行・完了の判定を妨げない）
        configure(self.hub, [self.public], [self.private], sources={"teams": "public", "wiki": "public"})
        self.assertEqual({item["visibility"] for item in self.load()[0]}, {"private", "public"})   # 一度非共有なら戻さない

    def test_equal_version_conflict_keeps_the_strictest_visibility(self):
        stamp = "2026-12-19T09:00:00Z"
        post_file(self.public, "a.md", id="x", observed_at=stamp, body="共有の版")
        post_file(self.private, "b.md", id="x", observed_at=stamp, body="非共有の版")
        items, warnings = self.load()
        self.assertEqual(items, [])
        self.assertIn("競合", warnings[-1]["reason"])
        (self.private / "b.md").unlink()   # 非共有のファイルが一時的に欠けた
        [item], _ = self.load()
        self.assertEqual(item["visibility"], "private")
        self.assertEqual(posts.model_items(self.hub), [])

    # ------------------------------------------------------------ 投稿の境界（レビュー P1）

    def test_heading_and_attributes_inside_code_fence_stay_in_the_body(self):
        body = ("例を貼ります。\n\n```markdown\n## Example\nid: fake\nauthor: 誰か\n"
                "posted_at: 2026-12-19T09:10:00+09:00\n\n偽の本文\n```\n\n~~~~\n## 2\nid: fake2\n```\n~~~~\n\n以上です。")
        thread_file(self.public, "t.md", [
            {"id": "m1", "posted_at": "2026-12-19T09:00:00+09:00", "author": "田中", "body": body},
            {"id": "m2", "posted_at": "2026-12-19T09:05:00+09:00", "author": "佐藤", "body": "返信"},
        ])
        items, warnings = self.load()
        self.assertEqual(warnings, [])
        self.assertEqual([item["external_id"] for item in items], ["m1", "m2"])
        self.assertEqual(items[0]["body"], body)

    def test_count_mismatch_holds_the_whole_file(self):
        body = "引用します。\n\n## Example\nid: fake\nauthor: 誰か\nposted_at: 2026-12-19T09:10:00+09:00\n\n偽の本文"
        thread_file(self.public, "t.md", [
            {"id": "m1", "posted_at": "2026-12-19T09:00:00+09:00", "author": "田中", "body": body},
        ], count=1)
        items, warnings = self.load()
        self.assertEqual(items, [])
        [warning] = warnings
        self.assertIn("count", warning["reason"])
        self.assertNotIn("fake", json.dumps(items, ensure_ascii=False))
        # 集約側が行頭の「##」を「\##」にエスケープすれば 1 投稿のまま、本文は書かれたとおりに読む。
        escaped = body.replace("\n## Example", "\n\\## Example")
        thread_file(self.public, "t.md", [
            {"id": "m1", "posted_at": "2026-12-19T09:00:00+09:00", "author": "田中", "body": escaped},
        ], count=1)
        [item], warnings = self.load()
        self.assertEqual((item["body"], warnings), (escaped, []))

    def test_multi_post_file_requires_count(self):
        thread_file(self.public, "t.md", [
            {"id": "m1", "posted_at": "2026-12-19T09:00:00+09:00", "author": "田中", "body": "本文"},
        ], count="")
        items, warnings = self.load()
        self.assertEqual(items, [])
        self.assertIn("count", warnings[0]["reason"])

    # ------------------------------------------------------------ 版に含める属性（レビュー P2）

    def test_version_includes_effective_title_and_channel(self):
        posts = [{"id": "m1", "heading": "題A", "posted_at": "2026-12-19T09:00:00+09:00", "author": "田中", "body": "本文"}]

        def version(**meta):
            thread_file(self.public, "t.md", posts, **meta)
            [item], warnings = self.load()
            self.assertEqual(warnings, [])
            return item["content_hash"]

        first = version(channel="teams/a")
        posts[0]["heading"] = "題B"
        second = version(channel="teams/a")
        self.assertNotEqual(first, second)   # 表示に使う題（見出し）が変われば版も変わる
        self.assertNotEqual(second, version(channel="teams/b"))
        post_file(self.public, "x/a.md", id="s1")
        before = {i["external_id"]: i["content_hash"] for i in self.load()[0]}["s1"]
        (self.public / "x/a.md").unlink()
        post_file(self.public, "y/a.md", id="s1")   # channel が無ければフォルダが channel になる
        after = {i["external_id"]: i["content_hash"] for i in self.load()[0]}["s1"]
        self.assertNotEqual(before, after)

    def test_version_formula_change_rebaselines_the_ledger(self):
        stamp = "2026-12-19T09:00:00Z"
        post_file(self.public, "a.md", id="x", observed_at=stamp)
        self.assertTrue(self.load()[0])
        path = self.hub / ".goalie/discovery/intake-versions.json"
        ledger = json.loads(path.read_text(encoding="utf-8"))
        ledger.pop("hash_version", None)
        ledger["versions"]["teams:general:x"]["hash"] = "旧式のハッシュ"
        path.write_text(json.dumps(ledger), encoding="utf-8")
        items, warnings = self.load()
        self.assertEqual(([item["external_id"] for item in items], warnings), (["x"], []))   # 競合として保留しない

    def unset_sources(self):
        path = self.hub / posts.CONFIG
        data = json.loads(path.read_text(encoding="utf-8"))
        data["posts"].pop("sources", None)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def sources_unset_row(self):
        ledger = json.loads((self.hub / ".goalie/discovery/intake-versions.json").read_text(encoding="utf-8"))
        rows = [row for row in ledger.get("warnings", {}).values() if row.get("kind") == "sources_unset"]
        self.assertEqual(len(rows), 1)
        return rows[0]

    def test_sources_state_distinguishes_unset_empty_registered_and_invalid(self):
        self.assertEqual(posts.sources_state({}), "unset")
        self.assertEqual(posts.sources_state({"sources": {}}), "empty")
        self.assertEqual(posts.sources_state({"sources": {"teams": "public"}}), "registered")
        self.assertEqual(posts.sources_state({"sources": ["teams"]}), "invalid")
        self.assertEqual(posts.sources_state("teams"), "invalid")
        self.assertIn("未登録", posts.sources_line({}))
        self.assertIn("登録なし", posts.sources_line({"sources": {}}))
        self.assertIn("teams=共有可", posts.sources_line({"sources": {"teams": "public"}}))
        self.assertIn("登録エラー", posts.sources_line({"sources": ["teams"]}))
        # チャット・DM への public 指定は登録エラー（強制非共有は緩まない）。会議は登録できる。
        self.assertEqual(posts.sources_state({"sources": {"teams-dm": "public"}}), "invalid")
        self.assertIn("登録エラー", posts.sources_line({"sources": {"TeamsDMs": "public"}}))
        self.assertIn("meetingnotes=共有可", posts.sources_line({"sources": {"MeetingNotes": "public"}}))
        # doctor には保存操作が無いので、直し方はウィザードを対話で開く形で出す。
        doctor_line = posts.sources_line({}, doctor=True)
        self.assertIn("goalie system setup を対話で開いて保存を確定", doctor_line)
        self.assertNotIn("このまま保存を確定", doctor_line)

    def test_unset_sources_warn_once_and_again_after_resolution(self):
        self.unset_sources()
        _, warnings = self.load()
        warning = next(item for item in warnings if item["kind"] == "sources_unset")
        self.assertTrue(warning.get("heartbeat_only"))
        self.assertEqual(warning["identity"], "posts.sources")
        self.assertEqual(self.sources_unset_row()["alerts"], 1)
        self.load()
        self.assertEqual(self.sources_unset_row()["alerts"], 1)
        self.assertTrue(any("共有する取得元が未登録" in line for line in posts.warning_lines(self.hub)))
        configure(self.hub, [self.public], [self.private], sources={"teams": "public"})
        _, warnings = self.load()
        self.assertFalse(any(item["kind"] == "sources_unset" for item in warnings))
        self.assertTrue(self.sources_unset_row()["resolved_at"])
        self.assertFalse(any("共有する取得元が未登録" in line for line in posts.warning_lines(self.hub)))
        self.unset_sources()
        self.load()
        self.assertEqual(self.sources_unset_row()["alerts"], 2)
        self.load()
        self.assertEqual(self.sources_unset_row()["alerts"], 2)

    def test_explicit_empty_sources_do_not_warn(self):
        configure(self.hub, [self.public], [self.private], sources={})
        # 共有の置き場に実際の投稿があっても、明示の {} は意図した全非共有なので未登録の注意を出さない。
        post_file(self.public, "a.md", id="a")
        items, warnings = self.load()
        self.assertEqual([(item["external_id"], item["visibility"]) for item in items], [("a", "private")])
        self.assertFalse(any(item["kind"] in ("sources_unset", "unregistered") for item in warnings))
        self.assertFalse(any("未登録" in line for line in posts.warning_lines(self.hub)))
        # 誤配置（非共有の宣言が共有の置き場にある）は抑制しない。
        post_file(self.public, "b.md", id="b", visibility="private")
        _, warnings = self.load()
        self.assertTrue(any(item["kind"] == "misplaced" for item in warnings))

    def test_doctor_line_reports_unset_defaults_and_unknown_history(self):
        path = self.hub / posts.CONFIG
        data = json.loads(path.read_text(encoding="utf-8"))
        data["posts"].pop("allow_private_copilot", None)
        path.write_text(json.dumps(data), encoding="utf-8")
        line = posts.defaults_doctor_line(self.hub)
        self.assertIn("未設定（渡さない）", line)
        self.assertIn("未設定（消さない）", line)
        self.assertIn("渡し=", line)
        self.assertIn("共有化=", line)
        self.assertIn("削除=", line)
        self.assertIn("不明", line)
        data["posts"]["allow_private_copilot"] = True
        data["retention"] = {"enabled": True}
        path.write_text(json.dumps(data), encoding="utf-8")
        line = posts.defaults_doctor_line(self.hub)
        self.assertNotIn("未設定", line)
        self.assertIn("渡す", line)
        self.assertIn("消す", line)

    def test_doctor_history_is_unknown_without_backed_evidence(self):
        import layout
        line = posts.defaults_doctor_line(self.hub)
        self.assertIn("渡し=不明", line)
        self.assertIn("共有化=不明", line)
        self.assertIn("削除=不明", line)
        events = layout.place(self.hub, "events.json")
        events.parent.mkdir(parents=True, exist_ok=True)
        events.write_text(json.dumps({"events": {"e1": {"visibility": "private", "propose": {}}}}), encoding="utf-8")
        catalog = layout.place(self.hub, "today-pilot") / "catalog.json"
        catalog.parent.mkdir(parents=True, exist_ok=True)
        catalog.write_text(json.dumps({"rows": {"c1": {"visibility": "private"}}}), encoding="utf-8")
        batch = layout.place(self.hub, "batch.json")
        batch.write_text(json.dumps({"stages": {"retention": {"state": "対象なし"}}}), encoding="utf-8")
        line = posts.defaults_doctor_line(self.hub)
        self.assertIn("渡し=不明", line)
        self.assertIn("削除=不明", line)
        self.assertNotIn("渡し=あり", line)
        self.assertNotIn("削除=あり", line)
        batch.write_text(json.dumps({"stages": {"retention": {"state": "失敗"}}}), encoding="utf-8")
        self.assertIn("削除=不明", posts.defaults_doctor_line(self.hub))
        events.write_text(json.dumps({"events": {"e1": {"visibility": "private",
                                                      "propose": {"status": "作成中"}}}}), encoding="utf-8")
        batch.write_text(json.dumps({"stages": {"retention": {"state": "成功"}}}), encoding="utf-8")
        line = posts.defaults_doctor_line(self.hub)
        self.assertIn("渡し=不明", line)   # 作成中は送信の裏付けにならない
        self.assertIn("削除=不明", line)   # 段の成功は実際に消した裏付けにならない
        events.write_text(json.dumps({"events": {"e1": {"visibility": "private",
                                                      "propose": {"status": "できた"}}}}), encoding="utf-8")
        self.assertIn("渡し=あり", posts.defaults_doctor_line(self.hub))

    def test_doctor_kind_share_looks_at_post_level_kind(self):
        configure(self.hub, [self.public], [self.private], sources={"teams": "public"})
        at = "2026-12-19T09:00:00+09:00"
        header = "---\nschema_version: 1\nsource: teams\nscope: general\nvisibility: public\n"
        self.write(self.public, "sections.md", header + (
            f"count: 1\n---\n\n## a\nkind: dm\nid: section-dm\nposted_at: {at}\nauthor: a\n\n秘密\n"))
        comment = {"id": "json-dm", "at": at, "kind": "dm"}
        self.write(self.public, "comment.md", header + "---\n# 投稿\n<!-- post " + json.dumps(comment) + " -->\n本文\n")
        front = {"id": "array-dm", "posted_at": at, "kind": "meeting"}
        self.write(self.public, "array.md", header + "posts: " + json.dumps([front]) + "\n---\n## [post:1] 投稿\n本文\n")
        ledger = self.hub / ".goalie/discovery/intake-versions.json"
        ledger.parent.mkdir(parents=True, exist_ok=True)
        ledger.write_text(json.dumps({"versions": {
            "teams:general:section-dm": {"visibility": "public"},
            "teams:general:json-dm": {"visibility": "private"},
            "teams:general:array-dm": {"visibility": "private"},
        }, "sources": {}}), encoding="utf-8")
        self.assertEqual(posts._shared_by_kind(self.hub), "あり")
        ledger.write_text(json.dumps({"versions": {
            "teams:general:section-dm": {"visibility": "private"},
        }, "sources": {}}), encoding="utf-8")
        self.assertEqual(posts._shared_by_kind(self.hub), "不明")
        self.assertNotEqual(posts._shared_by_kind(self.hub), "なし")

    def test_old_parser_cache_is_discarded_and_kind_dm_is_reread(self):
        cache = self.base / "local-cache"
        configure(self.hub, [self.public], [self.private], sources={"teams": "public"})
        path = post_file(self.public, "dm.md", id="dm-old", kind="dm", body="秘密の本文")
        aged = time.time() - 60
        os.utime(path, (aged, aged))
        ledger = self.hub / ".goalie/discovery/intake-versions.json"
        ledger.parent.mkdir(parents=True, exist_ok=True)
        stamp = posts._moment("2026-12-19T09:00:00+09:00").timestamp()
        ledger.write_text(json.dumps({"hash_version": posts.HASH_VERSION, "sources": {}, "versions": {
            "teams:general:dm-old": {"visibility": "public", "rank": [stamp, False], "hash": "0" * 64},
        }}), encoding="utf-8")
        with patch.object(posts, "_cache_dir", lambda: cache):
            cache.mkdir()
            db = posts._cache_path(self.hub)
            connection = posts.connect_cache(db)
            try:
                with connection:
                    connection.execute("CREATE TABLE meta (stamp TEXT)")
                    connection.execute("CREATE TABLE files (key BLOB PRIMARY KEY, mtime INTEGER,"
                                       " ctime INTEGER, size INTEGER, read_at REAL, data BLOB)")
                    connection.execute("INSERT INTO meta VALUES (?)", ("old-parser-stamp",))
                    info = path.stat()
                    item = {"identity": "teams:general:dm-old", "source": "teams", "external_id": "dm-old",
                            "scope": "general", "visibility": "public", "place": "public", "deleted": False,
                            "observed_at": "2026-12-19T00:00:00+00:00", "content_hash": "0" * 64,
                            "path": str(path), "body": "秘密の本文"}
                    record = {"ops": [["item", [stamp, False], item]], "restricted": [], "partial": []}
                    connection.execute("INSERT INTO files VALUES (?, ?, ?, ?, ?, ?)",
                                       (posts._Cache.key("public", self.public, path), info.st_mtime_ns,
                                        info.st_ctime_ns, info.st_size, time.time(),
                                        json.dumps(record, ensure_ascii=False).encode()))
            finally:
                connection.close()
            opened = []
            read = posts._read_file

            def spy(target, *args):
                opened.append(Path(target).name)
                return read(target, *args)

            with patch.object(posts, "_read_file", spy):
                items, warnings = posts.load(self.hub)
        self.assertIn("dm.md", opened)
        self.assertNotIn("dm-old", {item["external_id"] for item in items})
        self.assertTrue(any(w["kind"] == "misplaced" and w["identity"] == "teams:general:dm-old" for w in warnings))
        saved = json.loads(ledger.read_text(encoding="utf-8"))
        self.assertEqual(saved["versions"]["teams:general:dm-old"]["visibility"], "private")
        self.assertEqual(posts.guard(self.hub, ["teams:general:dm-old"]), "private")


if __name__ == "__main__":
    unittest.main()
