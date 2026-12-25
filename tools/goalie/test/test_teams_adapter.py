"""Teams のアダプタ（生データの inbox → goalie の inbox の共通形式の項目）を確かめる。"""
import datetime as dt
import io
import json
import os
import shutil
import subprocess
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import feed_events as fe
import intake
import intake_archive
import intake_mark
import teams_adapter as ta

HEAD = ('---\ntype: "teams-channel"\nteam: "開発"\nchannel: "general"\nteam_id: "T1"\nchannel_id: "C1"\n'
        'message_id: "m1"\ndate: "{day}"\nupdated: "{day}T18:00:00+09:00"\n---\n')
DAY1 = HEAD.format(day="2026-11-05") + (
    "**山田 太郎** 10:03\nmessage_id: m1\n親の投稿\n![](attachments/img1.png)\n\n---\n"
    "田中 15:04\nmessage_id: m2\n返信です\n")
DAY2 = HEAD.format(day="2026-11-06") + "—-\n佐藤 · 09:00\n<!-- message_id: m3 -->\n翌日の返信\n"


class AdapterTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.hub = self.base / "hub"
        self.root = self.base / "vault/inbox"          # goalie の inbox
        self.raw = self.base / "teams-raw"             # 生データの inbox（ほかの用途にも使う）
        intake.write_root(self.hub, self.root)
        self.root.mkdir(parents=True)

    def put(self, name, text, encoding="utf-8"):
        path = self.raw / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.replace("\n", "\r\n").encode(encoding))
        return path

    def run_adapter(self, dry_run=False, src=None, **options):
        return ta.run(self.hub, src or self.raw, options, dry_run)

    def fields(self, path):
        return intake.parse_frontmatter(Path(path).read_text(encoding="utf-8"))

    def snapshot(self):
        return {p: p.read_bytes() for p in self.raw.rglob("*.md")}

    def test_unreadable_file_is_retried(self):
        """読み取りに一度失敗したファイル（別のアプリが開いている・同期の途中など）を、読み済みにしない。"""
        locked = self.put("b.md", DAY1)
        self.put("a.md", DAY2)
        original = Path.read_bytes

        def read_bytes(path):
            if path == locked:
                raise PermissionError(13, "使用中")
            return original(path)

        with mock.patch.object(Path, "read_bytes", read_bytes):
            counts, _ = self.run_adapter()
        self.assertEqual((counts["新規"], counts["読めない"]), (1, 1))
        counts, rows = self.run_adapter()
        self.assertEqual(counts["新規"], 2)
        self.assertNotIn("読めない", counts)
        self.assertEqual({row["file"] for row in rows}, {"b.md"})

    @unittest.skipUnless(shutil.which("git"), "Git is required")
    def test_private_chat_excluded_from_git_for_both_past_and_new_intake(self):
        vault = self.root.parent
        wiki = vault / "llm-wiki"
        subprocess.run(["git", "init", "-q", str(vault)], check=True)
        (self.root / ".gitignore").write_text("# user rule\n/personal/\n", encoding="utf-8")
        historic = self.base / "old"
        historic.mkdir()
        chat = HEAD.format(day="2026-11-07").replace("teams-channel", "teams-chat")
        (historic / "chat.md").write_text(chat + "田中 09:00\nmessage_id: c1\n非公開の過去の本文\n", encoding="utf-8")
        self.put("channel.md", DAY1)
        self.put("chat.md", chat + "田中 10:00\nmessage_id: c2\n非公開の新着本文\n")
        self.run_adapter(src=historic, dry_run=True, status="done")
        self.assertNotIn("Goalie", (self.root / ".gitignore").read_text(encoding="utf-8"))
        self.run_adapter(src=historic, status="done")
        _, rows = self.run_adapter()
        self.assertIn("status: \"done\"", next((self.root / "teams/chat").rglob("c1-*.md")).read_text(encoding="utf-8"))
        self.assertIn("# user rule", (self.root / ".gitignore").read_text(encoding="utf-8"))
        config = self.hub / intake_archive.ARCHIVE_CONFIG
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text('{"intake": {"archive_shared": ["teams:*"], "archive_shared_confirmed": true}}',
                          encoding="utf-8")   # チャンネルを共有すると明示した設定
        intake_archive.run(self.hub, wiki, {"teams/開発/general", "teams/chat/general"}, {"teams"})
        subprocess.run(["git", "-C", str(vault), "add", "-A"], check=True)
        staged = subprocess.check_output(["git", "-C", str(vault), "ls-files", "-z"]).decode("utf-8").split("\0")
        self.assertFalse(any(file.startswith("inbox/") and file.endswith(".md") for file in staged))
        self.assertTrue(any(file.startswith("llm-wiki/sources/teams/teams_開発_general/") for file in staged))
        self.assertFalse(any("teams/chat/" in file or "teams_chat_" in file or file.startswith("llm-wiki/private/") for file in staged))
        self.assertEqual(len(list((wiki / "private/sources/teams/chat").rglob("*.md"))), 1)   # チャットは月ごとのノート
        chat_file = next((self.root / "teams/chat").rglob("c2-*.md"))
        before = chat_file.read_bytes()
        subprocess.run(["git", "-C", str(vault), "add", "-f", str(chat_file)], check=True)
        self.put("chat.md", chat + "田中 10:00\nmessage_id: c2\n変更した非公開本文\n")
        with self.assertRaisesRegex(ValueError, "Git"):
            self.run_adapter(full=True)
        self.assertEqual(chat_file.read_bytes(), before)

    def test_invalid_source_cache_is_ignored(self):
        self.put("a.md", DAY1)
        state = {"sources": {str(self.raw.resolve()): []}}
        (self.hub / ta.STATE).write_text(json.dumps(state), encoding="utf-8")
        self.assertGreater(self.run_adapter()[0]["新規"], 0)

    def test_chat_iso_header_preserves_offset_and_author(self):
        head = HEAD.format(day="2026-11-07").replace("teams-channel", "teams-chat")
        self.put("chat.md", head + "田中 2026-11-08T00:02:00.123+09:00\nmessage_id: c1\n本文\n")
        row = self.run_adapter()[1][0]
        self.assertEqual(row["posted_at"], "2026-11-08T00:02:00+09:00")
        self.assertEqual(row["author"], "田中")
        self.assertEqual(row["thread_id"], "chat-C1-2026-11-08")
        self.assertEqual(ta.parse_header("田中 2026-11-07T15:02:00Z")[1], "田中")

    def test_raw_files_become_common_schema_items_without_touching_raw(self):
        self.put("a/2026-11-05.md", DAY1)
        self.put("a/2026-11-06.md", DAY2)
        before = self.snapshot()
        counts, rows = self.run_adapter()
        self.assertEqual(self.snapshot(), before)
        self.assertEqual((counts["新規"], len(rows)), (3, 3))
        self.assertEqual([r["external_id"] for r in rows if r["file"].endswith("05.md")], ["m1", "m2"])
        self.assertEqual({r["thread_id"] for r in rows}, {"m1"})   # 日をまたいでも 1 スレッド
        meta, body = self.fields(next(r["path"] for r in rows if r["external_id"] == "m1"))
        self.assertEqual((meta["schema_version"], meta["operation"], meta["source"]), ("1", "upsert", "teams"))
        self.assertEqual((meta["channel"], meta["connection"], meta["adapter"]), ("teams/開発/general", "T1", ta.ADAPTER))
        self.assertEqual(meta["origin"], "a/2026-11-05.md")
        self.assertEqual(len(meta["origin_hash"]), 64)
        self.assertEqual(meta["posted_at"][:16], "2026-11-05T10:03")
        self.assertEqual(meta["author"], "山田 太郎")
        self.assertIn("（添付: img1.png）", body)
        self.assertNotIn("親の投稿", meta["title"])
        self.assertEqual(intake.problems(meta, body), [])
        self.assertEqual(Path(rows[0]["path"]).parent, self.root / "teams/開発/general")
        self.assertEqual(self.run_adapter(full=True)[0]["変更なし"], 3)
        self.assertEqual(self.run_adapter()[0]["変更なし"], 0)   # 変わらないファイルは読み直さない

    def test_new_reply_joins_same_thread_and_feed_event(self):
        self.put("2026-11-05.md", DAY1)
        self.run_adapter()
        scanned = {i["identity"]: i for i in intake.scan(self.root)}
        state = {"items": {}, "keys": {}, "events": {}, "drafts": {}, "pruned": {}}
        now = dt.datetime.now().astimezone()
        self.assertEqual(len(fe.assign(state, scanned, [], now, 168)), 1)
        self.put("2026-11-05.md", DAY1 + "---\n鈴木 16:00\nmessage_id: m4\n追加\n")
        self.assertEqual(self.run_adapter()[0]["新規"], 1)
        scanned = {i["identity"]: i for i in intake.scan(self.root)}
        self.assertEqual(fe.assign(state, scanned, [], now, 168), [])
        [event] = state["events"].values()
        self.assertEqual(len(event["identities"]), 3)

    def test_readers_use_converted_items_only(self):
        self.put("2026-11-05.md", DAY1)
        wiki = self.base / "vault/llm-wiki"
        self.assertEqual(intake_archive.run(self.hub, wiki, {"teams/開発/general"}, {"teams"})["新規"], 0)
        self.run_adapter()
        self.assertEqual(intake_archive.run(self.hub, wiki, {"teams/開発/general"}, {"teams"})["新規"], 1)
        self.assertEqual(len(intake_mark.candidates(self.root, intake_mark.load_ledger(self.hub))), 2)

    def test_old_exports_without_reply_ids_fall_back_and_hold_ambiguous(self):
        old = HEAD.format(day="2026-11-05").replace('message_id: "m1"', 'message_id: "p1"')
        self.put("t.md", old + "山田 10:00\nA\n---\n田中 10:05\nB\n---\n佐藤 10:10\nC\n"
                 "---\n鈴木 11:00\nD1\n---\n鈴木 11:00\nD2\n---\nただの段落\n")
        counts, rows = self.run_adapter()
        self.assertEqual((counts["新規"], counts["ID なし"]), (5, 1))   # 時刻の無い節は書かない
        ids = {r["author"] + r["posted_at"][11:16]: r["external_id"] for r in rows}
        self.assertTrue(all(value.startswith("arc-") for value in ids.values()))
        self.put("t.md", old + "山田 10:00\nA\n---\n佐藤 10:10\nC 直し\n---\n鈴木 11:00\nD1\n---\n鈴木 11:00\nD2\n")
        counts, rows = self.run_adapter()
        # B が消えても C の ID は変わらず同じ項目を更新する。同じ時刻・書き手の 2 件は保留、B の写しは消さない。
        self.assertEqual(next(r["external_id"] for r in rows if r["author"] == "佐藤"), ids["佐藤10:10"])
        self.assertEqual(counts, {"新規": 0, "更新": 1, "変更なし": 1, "保留": 2, "ID なし": 0})
        self.assertEqual(len(list(self.root.rglob("*.md"))), 5)

    def test_chat_shift_jis_and_non_export_files(self):
        self.put("chat/2026-11-07.md", '---\ntype: "teams-chat"\nchannel: "田中さん"\nchannel_id: "X"\n'
                 'message_id: "c1"\ndate: "2026-11-07"\n---\n田中 10:00\nmessage_id: c1\nおはよう\n', encoding="cp932")
        self.put("notes.md", "Teams の書き出しではないメモ\n")
        _, rows = self.run_adapter()
        self.assertEqual([(r["external_id"], r["channel"]) for r in rows], [("c1", "teams/chat/田中さん")])

    def test_chat_groups_by_chat_and_posted_day(self):
        chat = ('---\ntype: "teams-chat"\nchannel: "田中さん"\nchannel_id: "19:abc@thread.v2"\nmessage_id: "{first}"\n'
                'date: "{day}"\n---\n')
        self.put("chat/a.md", chat.format(first="c1", day="2026-11-07") + "田中 10:00\nmessage_id: c1\nおはよう\n---\n"
                 "自分 10:05\nmessage_id: c2\n了解です\n---\n田中 23:58\nmessage_id: c3\n夜分すみません\n")
        self.put("chat/b.md", chat.format(first="c4", day="2026-11-08") + "田中 00:02\nmessage_id: c4\n続きです\n")
        _, rows = self.run_adapter()
        threads = {r["external_id"]: r["thread_id"] for r in rows}
        self.assertEqual(threads["c1"], "chat-19:abc@thread.v2-2026-11-07")
        self.assertEqual({threads["c1"], threads["c2"], threads["c3"]}, {threads["c1"]})   # 発言ごとに分けない
        self.assertEqual(threads["c4"], "chat-19:abc@thread.v2-2026-11-08")   # 日付が変われば別
        self.put("chat/late.md", chat.format(first="c5", day="2026-11-07") + "鈴木 2026-11-07 12:00\nmessage_id: c5\n遅れて届いた\n")
        _, rows = self.run_adapter()
        late = [r for r in rows if r["external_id"] == "c5"]
        self.assertEqual(late[0]["thread_id"], threads["c1"])   # 遅れて取り込んでも元の日に入る
        scanned = {item["identity"]: item for item in intake.scan(self.root)}
        state = {"items": {}, "keys": {}, "events": {}, "pruned": {}}
        now = dt.datetime(2026, 11, 9, 9, 0).astimezone()
        self.assertEqual(len(fe.assign(state, scanned, [], now, 24 * 30)), 2)   # 2 日分で 2 つの出来事

    def test_chat_day_follows_written_offset_not_machine(self):
        utc = ta.parse_moment("2026-11-07T15:02:00+00:00")
        self.assertEqual(ta.chat_thread("k", utc, ""), "chat-k-2026-11-07")   # 日本の PC でも書かれた日のまま

    @unittest.skipUnless(hasattr(time, "tzset"), "tzset は Windows に無い")
    def test_chat_day_does_not_follow_machine_timezone(self):
        moment = ta.parse_moment("2026-11-08T00:02:00+09:00")
        with mock.patch.dict(os.environ, {"TZ": "UTC"}):
            time.tzset()
            self.assertEqual(ta.chat_thread("k", moment, ""), "chat-k-2026-11-08")   # UTC では前日だが書かれた日のまま
        time.tzset()

    def test_unknown_time_stays_empty(self):
        self.put("x.md", HEAD.format(day="2026-11-05") + "山田 10:00\nmessage_id: m1\nA\n---\n本文だけの節\nmessage_id: m9\n")
        _, rows = self.run_adapter()
        meta, _ = self.fields(next(r["path"] for r in rows if r["external_id"] == "m9"))
        self.assertNotIn("posted_at", meta)   # 取り込み時刻で埋めない

    def test_dry_run_limit_since_status_and_overlap(self):
        self.put("2026-11-05.md", DAY1)
        self.put("2026-11-06.md", DAY2)
        counts, rows = self.run_adapter(dry_run=True)
        self.assertEqual(counts["新規"], 3)
        self.assertFalse(self.root.exists() and any(self.root.rglob("*.md")))
        self.assertEqual([r["external_id"] for r in self.run_adapter(dry_run=True, limit=1)[1]], ["m3"])
        _, rows = self.run_adapter(since=dt.date(2026, 11, 6), status="done")
        self.assertEqual(self.fields(rows[0]["path"])[0]["status"], "done")
        self.assertFalse((self.hub / ta.STATE).exists())   # 絞り込んだ実行は読み直しの記録を残さない
        for src in (self.root / "raw", self.root.parent):
            src.mkdir(parents=True, exist_ok=True)
            with self.assertRaises(ValueError):
                self.run_adapter(src=src)

    def test_cli_with_several_sources(self):
        self.put("2026-11-05.md", DAY1)
        archive = self.base / "archive"
        (archive / "old").mkdir(parents=True)
        (archive / "old/2026-11-06.md").write_text(DAY2, encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(ta.main(["--dir", str(self.hub), "--src", str(self.raw), "--src", str(archive)]), 0)
        self.assertIn("新規 3", out.getvalue())
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(ta.main(["--dir", str(self.hub), "--src", str(self.raw), "--full", "--json"]), 0)
        self.assertEqual(len(json.loads(out.getvalue())), 2)
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(ta.main(["--dir", str(self.hub), "--src", str(self.root)]), 1)


class ParseTests(unittest.TestCase):
    def test_moments_and_headers(self):
        cases = {"2026-01-02 10:03": (2026, 1, 2, 10, 3), "2026/1/2 午後3:04": (2026, 1, 2, 15, 4),
                 "2026年1月2日(金) 10:03": (2026, 1, 2, 10, 3), "2026/01/02 12:30 AM": (2026, 1, 2, 0, 30)}
        for text, expected in cases.items():
            moment = ta.parse_moment(text)
            self.assertEqual((moment.year, moment.month, moment.day, moment.hour, moment.minute), expected, text)
        self.assertIsNone(ta.parse_moment("2026-13-40"))
        for line, expected in {"山田 太郎 10:03": ("10:03", "山田 太郎"), "10:03 · 山田": ("10:03", "山田"),
                               "**山田** 2026/11/05 10:03": ("2026/11/05 10:03", "山田")}.items():
            self.assertEqual(ta.parse_header(line), expected, line)
        self.assertIsNone(ta.parse_header("時刻の無い行"))


if __name__ == "__main__":
    unittest.main()
