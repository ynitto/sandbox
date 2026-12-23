"""情報インテークの原文を Wiki の sources/ に写す処理を確認する。"""
import io
import json
import shutil
import subprocess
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
        return sorted([*(self.wiki / "sources").rglob("*.md"), *(self.wiki / "private/sources").rglob("*.md")])

    def test_invalid_archive_index_is_rejected_before_writing(self):
        self.post("a.md", external_id="c1", origin_hash="hash")
        (self.hub / archive.STATE).write_bytes(b'{"deleted": {}, "archived": []}')
        with self.assertRaises(ValueError):
            self.run_archive()
        self.assertEqual(self.notes(), [])

    def test_unrelated_note_at_generated_path_is_preserved(self):
        self.post("a.md", external_id="c1", thread_id="c1")
        self.run_archive()
        path, = self.notes()
        path.write_bytes(b"personal note")
        with self.assertRaises(ValueError):
            self.run_archive()
        self.assertEqual(path.read_bytes(), b"personal note")

    def test_all_channels_default_private_and_chats_by_month(self):
        self.post("a.md", "チャンネルの投稿", external_id="c1", thread_id="c1", posted_at="2026-12-01T09:00:00+09:00",
                  origin_hash="h1")
        self.post("x.md", "おはよう", folder="teams/chat/田中", channel="teams/chat/田中", external_id="d1",
                  thread_id="chat-19:abc-2026-12-01", posted_at="2026-12-01T09:00:00+09:00", origin_hash="h2")
        self.post("y.md", "翌日の続き", folder="teams/chat/田中", channel="teams/chat/田中", external_id="d2",
                  thread_id="chat-19:abc-2026-12-02", posted_at="2026-12-02T09:00:00+09:00", origin_hash="h3")
        self.post("z.md", "翌月", folder="teams/chat/田中", channel="teams/chat/田中", external_id="d3",
                  thread_id="chat-19:abc-2027-01-05", posted_at="2027-01-05T09:00:00+09:00", origin_hash="h4")
        self.assertEqual(self.run_archive(allow=(archive.ALL,))["新規"], 3)   # * はすべて。チャットは月ごと
        self.assertEqual(list((self.wiki / "sources").rglob("*.md")), [])   # 共有の既定はなし
        chats = sorted((self.wiki / "private/sources/teams/chat").rglob("*.md"))
        self.assertEqual([p.parent.name for p in chats], ["2026-12", "2027-01"])
        december = chats[0].read_text(encoding="utf-8")
        self.assertIn("おはよう", december)
        self.assertIn("翌日の続き", december)   # 日ごとに細切れにしない
        self.assertTrue(chats[0].name.endswith("-2026-12.md"))
        self.assertIn('title: "teams 田中 2026-12"', december)
        state = archive.load_state(self.hub)
        self.assertEqual(sorted(row["origin"] for row in state["archived"].values()), ["h1", "h2", "h3", "h4"])   # 写した版を記録する
        self.assertTrue(all(row["note"].startswith("private/sources/") and len(row["section"]) == 64
                            for row in state["archived"].values()))   # どのノートにどの中身で写したか
        self.post("w.md", "改名の後", folder="teams/chat/田中", channel="teams/chat/田中チーム", external_id="d4",
                  thread_id="chat-19:abc-2026-12-20", posted_at="2026-12-20T09:00:00+09:00", origin_hash="h5")
        notices = []
        self.assertEqual(self.run_archive(allow=(archive.ALL,), notices=notices)["新規"], 0)   # 改名でファイルを増やさない
        self.assertIn("田中チーム", chats[0].read_text(encoding="utf-8"))   # aliases に足す
        self.assertEqual(notices, ["新しく写し始めたチャンネル: teams:teams/chat/田中チーム（非共有）"])   # 新しく写し始めたものを一度だけ知らせる

    def test_any_chat_sign_keeps_it_private(self):
        config = self.hub / archive.ARCHIVE_CONFIG
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps({"intake": {"archive_shared": ["teams:*"], "archive_shared_confirmed": True}}),
                          encoding="utf-8")
        # frontmatter の channel が誤っていても、フォルダやスレッドの鍵がチャットなら共有しない。
        self.post("a.md", "非公開", folder="teams/chat/old", channel="teams/general", external_id="m1",
                  thread_id="chat-C1-2026-12-01", posted_at="2026-12-01T09:00:00+09:00")
        self.post("b.md", "非公開2", folder="teams/general", channel="teams/general", external_id="m2",
                  thread_id="chat-C2-2026-12-01", posted_at="2026-12-01T09:00:00+09:00")
        self.post("c.md", "公開", folder="teams/general", channel="teams/general", external_id="m3", thread_id="m3")
        self.run_archive(allow=(archive.ALL,))
        shared = [p.read_text(encoding="utf-8") for p in (self.wiki / "sources").rglob("*.md")]
        self.assertEqual(len(shared), 1)
        self.assertIn("公開", shared[0])
        self.assertNotIn("非公開", "".join(shared))

    def test_old_default_is_not_shared_until_confirmed(self):
        config = self.hub / archive.ARCHIVE_CONFIG
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps({"intake": {"archive_shared": ["teams:*"]}}), encoding="utf-8")   # 以前の既定
        self.post("c.md", "チャンネル", external_id="m3", thread_id="m3")
        notices = []
        self.run_archive(allow=(archive.ALL,), notices=notices)
        self.assertEqual(list((self.wiki / "sources").rglob("*.md")), [])
        self.assertTrue(any("以前の既定" in line for line in notices))

    def test_old_daily_chat_notes_fold_into_the_month(self):
        old = self.wiki / "private/sources/teams/teams_chat_田中/2026-12/chat-19_abc-2026-12-01-x.md"
        old.parent.mkdir(parents=True)
        key = archive.sha("teams\0d0")[:16]
        old.write_bytes(archive.render(  # Windows で手で開いて保存しても読めるよう、CRLF でも確かめる
            {"title": "古い", "source": "teams", "external_id": "chat-19:abc-2026-12-01", "channel": "teams/chat/田中",
             "aliases": ["旧名"], "archived_by": "goalie"},
            {key: ("2026-12-01T08:00", "", "## 2026-12-01 08:00\n\n前の日ごとのノートだけにある投稿")}).replace("\n", "\r\n").encode("utf-8"))
        self.post("x.md", "新しい投稿", folder="teams/chat/田中", channel="teams/chat/田中", external_id="d1",
                  thread_id="chat-19:abc-2026-12-02", posted_at="2026-12-02T09:00:00+09:00", origin_hash="h2")
        self.run_archive(allow=(archive.ALL,))
        self.assertFalse(old.exists())   # 日ごとのノートは片付ける
        notes = self.notes()
        self.assertEqual(len(notes), 1)
        text = notes[0].read_text(encoding="utf-8")
        self.assertIn("前の日ごとのノートだけにある投稿", text)
        self.assertIn("新しい投稿", text)
        self.assertEqual(archive.aliases_of(intake.parse_frontmatter(text)[0]), ["旧名", "田中"])   # 文字列でも名前を引き継ぐ

    @unittest.skipUnless(shutil.which("git"), "Git is required")
    def test_config_routes_other_sources_and_keeps_all_inbox_private(self):
        vault = self.wiki.parent
        subprocess.run(["git", "init", "-q", str(vault)], check=True)
        config = self.hub / archive.ARCHIVE_CONFIG
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps({"intake": {"archive_shared": ["teams:*", "slack:slack/project*"]}}),
                          encoding="utf-8")
        self.post("a.md", folder="teams/chat/person", external_id="chat1", channel="teams/chat/person")
        self.post("b.md", folder="teams/team/general", external_id="team1", channel="teams/team/general")
        self.post("c.md", folder="mail/inbox", source="mail", external_id="mail1", channel="mail/inbox")
        self.post("d.md", folder="slack/project-a", source="slack", external_id="slack1", channel="slack/project-a")
        self.post("e.md", folder="slack/direct", source="slack", external_id="slack2", channel="slack/direct")
        allowed = {"teams/chat/person", "teams/team/general", "mail/inbox", "slack/project-a", "slack/direct"}
        result = archive.run(self.hub, self.wiki, allowed, {"teams", "mail", "slack"})
        self.assertEqual(result["新規"], 5)
        self.assertEqual(len(list((self.wiki / "sources").rglob("*.md"))), 2)
        self.assertEqual(len(list((self.wiki / "private/sources").rglob("*.md"))), 3)
        subprocess.run(["git", "-C", str(vault), "add", "-A"], check=True)
        staged = subprocess.check_output(["git", "-C", str(vault), "ls-files", "-z"]).decode("utf-8").split("\0")
        self.assertEqual(len([name for name in staged if name.endswith(".md")]), 2)
        self.assertTrue(all(name.startswith("llm-wiki/sources/") for name in staged if name.endswith(".md")))
        # 設定変更で非共有の既存ノートを無確認で共有先に複製しない。
        config.write_text(json.dumps({"intake": {"archive_shared": ["teams:*", "slack:*", "mail:*"]}}),
                          encoding="utf-8")
        notices = []
        result = archive.run(self.hub, self.wiki, allowed, {"teams", "mail", "slack"}, notices=notices)
        self.assertEqual(result["保留"], 2)   # ぶつかったスレッドだけ止め、ほかは続ける
        self.assertTrue(any("振り分け先" in line for line in notices))
        self.assertEqual(len(list((self.wiki / "sources").rglob("*.md"))), 2)

    def test_empty_shared_patterns_keep_team_channels_private(self):
        config = self.hub / archive.ARCHIVE_CONFIG
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text('{"intake":{"archive_shared":[]}}', encoding="utf-8")
        self.post("a.md", external_id="m1")
        self.assertEqual(self.run_archive()["新規"], 1)
        self.assertFalse(list((self.wiki / "sources").rglob("*.md")))
        self.assertEqual(len(list((self.wiki / "private/sources").rglob("*.md"))), 1)

    def test_thread_becomes_one_note_and_rerun_adds_nothing(self):
        self.post("a.md", "親の投稿", external_id="m1", posted_at="2026-11-30T23:00:00+09:00", url="https://t/m1")
        self.post("b.md", "翌月の返信", external_id="m2", thread_id="m1", posted_at="2026-12-01T08:00:00+09:00",
                  url="https://t/m2", author="田中")
        self.assertEqual(self.run_archive(), {"新規": 1, "更新": 0, "変更なし": 0, "削除": 0})
        [path] = self.notes()
        self.assertEqual(path.relative_to(self.wiki / "private/sources").parts[:3], ("teams", "teams_general", "2026-11"))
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
