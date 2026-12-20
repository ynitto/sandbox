"""過去のアーカイブ（frontmatter の無い Markdown）を情報インテークの項目に変換する処理を確かめる。"""
import datetime as dt
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import feed_events as fe
import intake
import intake_archive
import intake_import as imp
import intake_mark

THREAD = """# 週次定例の件

## 2026/11/05 10:03 · 山田 太郎
来週の定例は火曜に移します。
![](attachments/img1.png)

## 2026/11/05 午後3:04 · 田中
了解です。資料は誰が？ ![[議事録.pdf]]

## 2026/11/05 15:10 · 山田 太郎
私が作ります。
"""


def options(**extra):
    return {"source": "teams", "subfolder": "", "channel": "", "status": "open", "split": "auto",
            "message_pattern": None, "thread": "file", "since": None, "until": None, "limit": 0,
            "use_mtime": False, "id_pattern": imp.ID_LINE, **extra}


class ImportTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.hub = self.base / "hub"
        self.root = self.base / "vault/inbox"
        self.src = self.base / "archive"
        intake.write_root(self.hub, self.root)

    def archive(self, name, text, encoding="utf-8"):
        path = self.src / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.replace("\n", "\r\n").encode(encoding))
        return path

    def run_import(self, dry_run=False, **extra):
        return imp.run(self.hub, self.src, options(**extra), dry_run)

    def items(self):
        return sorted(intake.scan(self.root), key=lambda item: item["path"])

    def fields(self, path):
        return intake.parse_frontmatter(Path(path).read_text(encoding="utf-8"))

    def test_thread_file_splits_into_posts_with_one_thread(self):
        self.archive("general/2026-11-05_定例.md", THREAD)
        counts, rows = self.run_import()
        self.assertEqual(counts, {"新規": 3, "更新": 0, "変更なし": 0, "保留": 0})
        parent = rows[0]["external_id"]
        self.assertTrue(parent.startswith("arc-"))
        self.assertEqual({row["thread_id"] for row in rows}, {parent})
        self.assertEqual([row["author"] for row in rows], ["山田 太郎", "田中", "山田 太郎"])
        metas = [self.fields(row["path"]) for row in rows]
        self.assertEqual(metas[1][0]["posted_at"][:16], "2026-11-05T15:04")
        self.assertEqual({meta["channel"] for meta, _ in metas}, {"teams/general"})
        self.assertEqual(Path(rows[0]["path"]).parent, self.root / "teams/imported/general")
        # 題は本文から作らない。添付は名前だけにする。見出し行は本文から外す。
        self.assertNotIn("火曜", "".join(meta["title"] for meta, _ in metas))
        self.assertIn("週次定例の件", metas[0][0]["title"])
        self.assertIn("（添付: img1.png）", metas[0][1])
        self.assertIn("（添付: 議事録.pdf）", metas[1][1])
        self.assertNotIn("##", metas[0][1])

    def test_rerun_is_idempotent_and_keeps_marks(self):
        self.archive("general/a.md", THREAD)
        _, rows = self.run_import()
        path = Path(rows[1]["path"])
        text = path.read_text(encoding="utf-8")
        # 印付けと同じくバイト列で LF のまま書く（Windows の write_text は CRLF にしてしまう）。
        path.write_bytes(text.replace('status: "open"\n', 'status: "open"\nneeds_reply: "true"\n'
                                      'marked_by: "copilot"\nmarked_keys: "needs_reply"\n', 1).encode("utf-8"))
        marked = path.read_bytes()
        counts, _ = self.run_import()
        self.assertEqual(counts, {"新規": 0, "更新": 0, "変更なし": 3, "保留": 0})
        self.assertEqual(path.read_bytes(), marked)
        self.archive("general/a.md", THREAD.replace("了解です。", "了解しました。"))
        counts, _ = self.run_import()
        self.assertEqual(counts["更新"], 1)
        self.assertNotIn("needs_reply", self.fields(path)[0])   # 本文が変わったら印は判定し直し

    def test_plain_file_is_one_post_dated_by_file_name(self):
        self.archive("memo-20261003.md", "ただのメモ\n二行目\n")
        _, [row] = self.run_import()
        meta, body = self.fields(row["path"])
        self.assertEqual(meta["posted_at"][:10], "2026-10-03")
        self.assertEqual(meta["thread_id"], meta["external_id"])
        self.assertEqual(meta["channel"], "teams/archive")
        self.assertEqual(meta["title"], "memo-20261003")
        self.assertEqual(body, "ただのメモ\n二行目\n")

    def test_unknown_date_stays_empty_unless_mtime_is_asked(self):
        self.archive("memo.md", "日付のないメモ\n")
        _, [row] = self.run_import(dry_run=True)
        self.assertEqual(row["posted_at"], "")   # 取り込んだ時刻で埋めない
        _, [row] = self.run_import(use_mtime=True)
        self.assertTrue(self.fields(row["path"])[0]["posted_at"])

    def test_shift_jis_chat_log_with_bracket_lines(self):
        self.archive("chat.md", "[2026-10-01 09:00] Sato: hello\nsecond line\n[2026-10-01 09:05] Ito: hi\n",
                     encoding="cp932")
        self.archive("ja.md", "[2026-10-02 09:00] 佐藤: おはようございます\n", encoding="cp932")
        _, rows = self.run_import()
        bodies = {row["author"]: self.fields(row["path"])[1] for row in rows}
        self.assertEqual(bodies["Sato"], "hello\nsecond line\n")
        self.assertEqual(bodies["Ito"], "hi\n")
        self.assertEqual(bodies["佐藤"], "おはようございます\n")

    def test_existing_frontmatter_supplies_hints(self):
        self.archive("x.md", '---\ntitle: "移行の相談"\ndate: "2026-09-01"\nchannel: "teams/移行"\n---\n本文だけ\n')
        _, [row] = self.run_import()
        meta, body = self.fields(row["path"])
        self.assertEqual((meta["title"], meta["channel"], meta["posted_at"][:10]),
                         ("移行の相談", "teams/移行", "2026-09-01"))
        self.assertEqual(body, "本文だけ\n")

    def test_teams_export_frontmatter_gives_channel_and_stable_id(self):
        head = ('---\ntype: "teams-channel"\nteam: "開発"\nchannel: "general"\nteam_id: "T1"\n'
                'channel_id: "C1"\ndate: "2026-11-05"\nupdated: "2026-11-05T18:00:00+09:00"\n---\n')
        self.archive("a/2026-11-05.md", head + "その日のやり取り\n")
        _, [row] = self.run_import()
        meta, _ = self.fields(row["path"])
        self.assertEqual((meta["channel"], meta["posted_at"][:10]), ("teams/開発/general", "2026-11-05"))
        # ID はチャンネルの ID と日付で決まるので、ファイルを移しても同じ項目になる。
        (self.src / "a/2026-11-05.md").rename(self.src / "moved.md")
        _, [moved] = self.run_import(dry_run=True)
        self.assertEqual(moved["external_id"], row["external_id"])
        self.archive("chat.md", '---\ntype: "teams-chat"\nchannel: "田中さん"\nchannel_id: "X"\n'
                                'date: "2026-11-06"\n---\n雑談\n')
        channels = {r["channel"] for r in self.run_import(dry_run=True)[1]}
        self.assertIn("teams/chat/田中さん", channels)

    def test_day_file_with_time_headers_and_post_ids(self):
        self.archive("2026-11-05.md", '---\ntype: "teams-channel"\nteam: "開発"\nchannel: "general"\n'
                     'channel_id: "C1"\nmessage_id: "100"\ndate: "2026-11-05"\n---\n'
                     "## 10:03 · 山田\n<!-- message_id: 100 -->\n親の投稿\n\n"
                     "## 午後3:04 · 田中\nmessage_id: 101\n返信です\n")
        _, rows = self.run_import()
        self.assertEqual([(r["external_id"], r["thread_id"]) for r in rows], [("100", "100"), ("101", "100")])
        metas = [self.fields(r["path"]) for r in rows]
        self.assertEqual([m["posted_at"][:16] for m, _ in metas], ["2026-11-05T10:03", "2026-11-05T15:04"])
        self.assertEqual(metas[1][1], "返信です\n")   # ID の行は本文から外す
        self.assertEqual(self.run_import()[0]["変更なし"], 2)

    def test_teams_thread_day_files_split_on_rules(self):
        head = ('---\ntype: "teams-channel"\nteam: "開発"\nchannel: "general"\nteam_id: "T1"\nchannel_id: "C1"\n'
                'message_id: "1700000000000"\ndate: "{day}"\nupdated: "{day}T18:00:00+09:00"\n---\n')
        self.archive("general/2026-11-05_a.md", head.format(day="2026-11-05")
                     + "**山田 太郎** 10:03\n親の投稿\n\n---\n田中 15:04\n返信です\n---\n山田 太郎 15:10\n了解\n")
        self.archive("general/2026-11-06_a.md", head.format(day="2026-11-06") + "—-\n佐藤 · 09:00\n翌日の返信\n")
        _, rows = self.run_import()
        self.assertEqual(len(rows), 4)
        self.assertEqual({r["thread_id"] for r in rows}, {"1700000000000"})   # 日をまたいでも 1 スレッド
        by_author = {r["author"]: self.fields(r["path"]) for r in rows}
        self.assertEqual(set(by_author), {"山田 太郎", "田中", "佐藤"})
        self.assertEqual(by_author["田中"][0]["posted_at"][:16], "2026-11-05T15:04")
        self.assertEqual(by_author["佐藤"][0]["posted_at"][:16], "2026-11-06T09:00")
        self.assertEqual(by_author["田中"][1], "返信です\n")
        self.assertEqual(len({r["external_id"] for r in rows}), 4)
        self.assertEqual(self.run_import()[0]["変更なし"], 4)
        scanned = {item["identity"]: item for item in intake.scan(self.root)}
        state = {"items": {}, "keys": {}, "events": {}, "drafts": {}, "pruned": {}}
        self.assertEqual(len(fe.assign(state, scanned, [], dt.datetime.now().astimezone(), 24)), 1)

    def test_post_ids_survive_removal_and_ambiguous_posts_are_held(self):
        head = ('---\ntype: "teams-channel"\nteam: "開発"\nchannel: "general"\nchannel_id: "C1"\n'
                'message_id: "p1"\ndate: "2026-11-05"\n---\n')
        self.archive("t.md", head + "山田 10:00\nA\n---\n田中 10:05\nB\n---\n佐藤 10:10\nC\n"
                     "---\n鈴木 11:00\nD1\n---\n鈴木 11:00\nD2\n")
        _, rows = self.run_import()
        ids = {r["author"] + r["posted_at"][11:16]: r["external_id"] for r in rows}
        # B を消しても C の ID は変わらず、印も残る。入力に無いだけの B の写しは消さない。
        self.archive("t.md", head + "山田 10:00\nA\n---\n佐藤 10:10\nC\n---\n鈴木 11:00\nD1\n---\n鈴木 11:00\nD2 直し\n")
        counts, rows = self.run_import()
        self.assertEqual({r["author"] + r["posted_at"][11:16]: r["external_id"] for r in rows
                          if r["author"] != "鈴木"}, {k: ids[k] for k in ("山田10:00", "佐藤10:10")})
        self.assertEqual(counts, {"新規": 0, "更新": 0, "変更なし": 2, "保留": 2})   # 同じ時刻・書き手の 2 件は保留
        self.assertEqual(len(list((self.root).rglob("*.md"))), 5)

    def test_teams_chat_day_file_uses_same_layout(self):
        self.archive("chat/2026-11-07.md", '---\ntype: "teams-chat"\nchannel: "田中さん"\nchannel_id: "X"\n'
                     'message_id: "m1"\ndate: "2026-11-07"\n---\n田中 10:00\nおはよう\n---\n山田 10:01\nはい\n')
        _, rows = self.run_import()
        self.assertEqual([(r["author"], r["thread_id"], r["channel"]) for r in rows],
                         [("田中", "m1", "teams/chat/田中さん"), ("山田", "m1", "teams/chat/田中さん")])

    def test_rule_section_without_time_stays_in_body(self):
        self.archive("x.md", "冒頭のメモ\n---\nただの段落\n")
        _, rows = self.run_import(split="rule")
        self.assertEqual([self.fields(r["path"])[1] for r in rows], ["冒頭のメモ\n", "ただの段落\n"])

    def test_header_groups_for_id_and_reply(self):
        self.archive("d.md", "[1] 10:00 A > -\nx\n[2] 10:05 B > 1\ny\n")
        _, rows = self.run_import(message_pattern=r"^\[(?P<id>\d+)\] (?P<at>\S+) (?P<author>\w+) > (?:-|(?P<reply_to>\d+))$",
                                  id_pattern="")
        self.assertEqual([(r["external_id"], r["thread_id"]) for r in rows], [("1", "1"), ("2", "1")])

    def test_custom_pattern_split_file_and_thread_per_message(self):
        self.archive("c.md", "From: A @ 2026-08-01 10:00\nx\nFrom: B @ 2026-08-01 11:00\ny\n")
        _, rows = self.run_import(message_pattern=r"^From: (?P<author>\w+) @ (?P<at>.+)$", thread="message")
        self.assertEqual([row["author"] for row in rows], ["A", "B"])
        self.assertEqual({row["thread_id"] for row in rows}, {""})
        self.assertEqual(len(self.run_import(split="file", subfolder="teams/one")[1]), 1)

    def test_dry_run_limit_since_and_status(self):
        self.archive("old.md", "## 2025/01/01 10:00 · A\n古い\n")
        self.archive("new.md", "## 2026/12/01 10:00 · B\n新しい\n")
        counts, rows = self.run_import(dry_run=True)
        self.assertEqual((counts["新規"], len(rows)), (2, 2))
        self.assertFalse(self.root.exists() and any(self.root.rglob("*.md")))
        _, rows = self.run_import(dry_run=True, limit=1)
        self.assertEqual([row["author"] for row in rows], ["B"])
        _, rows = self.run_import(dry_run=True, since=dt.date(2026, 1, 1))
        self.assertEqual([row["author"] for row in rows], ["B"])
        _, [row] = self.run_import(since=dt.date(2026, 1, 1), status="done")
        self.assertEqual(self.fields(row["path"])[0]["status"], "done")

    def test_refuses_overlapping_folders(self):
        self.archive("a.md", "x\n")
        with self.assertRaises(ValueError):
            imp.run(self.hub, self.root.parent, options())
        self.root.mkdir(parents=True)
        with self.assertRaises(ValueError):
            imp.run(self.hub, self.root / "old", options())

    def test_skips_private_and_hidden_files(self):
        self.archive("secrets.md", "## 2026/01/01 10:00 · A\nx\n")
        self.archive(".hidden/a.md", "x\n")
        self.archive("ok.md", "y\n")
        _, rows = self.run_import(dry_run=True)
        self.assertEqual([row["file"] for row in rows], ["ok.md"])

    def test_imported_thread_becomes_one_feed_event_and_one_wiki_note(self):
        self.archive("general/a.md", THREAD)
        self.run_import()
        scanned = {item["identity"]: item for item in intake.scan(self.root)}
        state = {"items": {}, "keys": {}, "events": {}, "drafts": {}, "pruned": {}}
        created = fe.assign(state, scanned, [], dt.datetime.now().astimezone(), 24)
        self.assertEqual(len(created), 1)   # 取り込んだ時刻が updated_at なので初回でも新着として出る
        self.assertEqual(len(state["events"][created[0]]["identities"]), 3)
        counts = intake_archive.run(self.hub, self.base / "vault/llm-wiki", {"teams/general"}, {"teams"})
        self.assertEqual(counts["新規"], 1)

    def test_cli_and_intake_write_extra_fields(self):
        self.archive("general/a.md", THREAD)
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(imp.main(["--dir", str(self.hub), "--src", str(self.src), "--dry-run"]), 0)
        self.assertIn("import 予定: 新規 3", out.getvalue())
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(imp.main(["--dir", str(self.hub), "--src", str(self.src), "--json"]), 0)
        self.assertEqual(len(json.loads(out.getvalue())), 3)
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(imp.main(["--dir", str(self.hub), "--src", str(self.src), "--message-pattern", "("]), 1)
        body = self.base / "body.txt"
        body.write_text("本文", encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(intake.main(["--dir", str(self.hub), "write", "--source", "teams", "--external-id", "m9",
                                          "--title", "t", "--thread-id", "m1", "--channel", "teams/general",
                                          "--author", "田中", "--posted-at", "2026-12-01T08:00:00+09:00",
                                          "--body-file", str(body)]), 0)
        meta, _ = self.fields(out.getvalue().strip())
        self.assertEqual((meta["thread_id"], meta["channel"], meta["author"]), ("m1", "teams/general", "田中"))


EXPORT = ('---\ntype: "teams-channel"\nteam: "開発"\nchannel: "general"\nteam_id: "T1"\nchannel_id: "C1"\n'
          'message_id: "1700000000000"\ndate: "2026-11-05"\n---\n山田 10:03\n親の投稿\n---\n田中 15:04\n返信です\n')


class InboxTests(unittest.TestCase):
    """inbox に直接届く Teams の書き出しを、元のファイルを書き換えずに投稿ごとの項目へ変換する。"""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.hub = self.base / "hub"
        self.root = self.base / "vault/inbox"
        intake.write_root(self.hub, self.root)
        self.raw = self.root / "teams/2026-11-05_general.md"
        self.raw.parent.mkdir(parents=True)
        self.raw.write_bytes(EXPORT.encode("utf-8"))

    def test_raw_export_is_hidden_and_converted_without_touching_it(self):
        original = self.raw.read_bytes()
        self.assertEqual(intake.scan(self.root), [])
        self.assertEqual(intake_mark.candidates(self.root, intake_mark.load_ledger(self.hub)), [])
        self.assertEqual(imp.sync_inbox(self.hub), {"新規": 2, "更新": 0, "変更なし": 0, "保留": 0})
        self.assertEqual(self.raw.read_bytes(), original)
        items = intake.scan(self.root)
        self.assertEqual({i["thread_id"] for i in items}, {"1700000000000"})
        self.assertEqual({Path(i["path"]).parent for i in items}, {self.root / "teams/posts/開発/general"})
        self.assertEqual(imp.sync_inbox(self.hub), {"新規": 0, "更新": 0, "変更なし": 0, "保留": 0})   # 変わらないファイルは読まない
        self.raw.write_bytes((EXPORT + "---\n佐藤 16:00\n追加の返信\n").encode("utf-8"))
        self.assertEqual(imp.sync_inbox(self.hub)["新規"], 1)
        self.assertEqual(len(intake.scan(self.root)), 3)

    def test_feed_mark_and_archive_paths_convert_first(self):
        self.assertEqual(len(intake_mark.candidates(self.root, intake_mark.load_ledger(self.hub))), 0)
        counts = intake_archive.run(self.hub, self.base / "vault/llm-wiki", {"teams/開発/general"}, {"teams"})
        self.assertEqual(counts["新規"], 1)
        self.assertEqual(len(intake_mark.candidates(self.root, intake_mark.load_ledger(self.hub))), 2)
        scanned = {item["identity"]: item for item in intake.scan(self.root)}
        state = {"items": {}, "keys": {}, "events": {}, "drafts": {}, "pruned": {}}
        self.assertEqual(len(fe.assign(state, scanned, [], dt.datetime.now().astimezone(), 24)), 1)

    def test_past_archive_and_inbox_share_one_copy(self):
        imp.sync_inbox(self.hub)
        src = self.base / "archive"
        (src / "old").mkdir(parents=True)
        (src / "old/a.md").write_bytes(EXPORT.encode("utf-8"))
        counts, _ = imp.run(self.hub, src, options())
        self.assertEqual(counts["新規"], 0)
        self.assertEqual(len(list(self.root.rglob("*.md"))), 3)   # 元の 1 件と写し 2 件

    def test_feed_backfill_default_is_one_week(self):
        self.assertEqual(fe.settings({"feed": {"intake": True}})["backfill_hours"], 168)

    def test_cli_inbox(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(imp.main(["--dir", str(self.hub), "--inbox"]), 0)
        self.assertIn("新規 2", out.getvalue())


class ParseTests(unittest.TestCase):
    def test_moments(self):
        cases = {"2026-01-02 10:03": (2026, 1, 2, 10, 3), "2026/1/2 午後3:04": (2026, 1, 2, 15, 4),
                 "2026年1月2日(金) 10:03": (2026, 1, 2, 10, 3), "2026/01/02 12:30 AM": (2026, 1, 2, 0, 30),
                 "2026-01-02": (2026, 1, 2, 0, 0)}
        for text, expected in cases.items():
            moment = imp.parse_moment(text)
            self.assertEqual((moment.year, moment.month, moment.day, moment.hour, moment.minute), expected, text)
        self.assertIsNone(imp.parse_moment("2026-13-40"))
        self.assertEqual(imp.parse_moment("2026-01-02T10:00:00+09:00").utcoffset(), dt.timedelta(hours=9))

    def test_header_shapes(self):
        for line in ("## 山田 · 2026/11/05 10:03", "**山田** 2026/11/05 10:03", "山田 (2026/11/05 10:03): 本文"):
            pattern = imp.choose_pattern([line], None, "auto")
            self.assertIsNotNone(pattern, line)
            match = pattern.match(line)
            self.assertEqual((match["author"].strip("*"), match["at"]), ("山田", "2026/11/05 10:03"), line)


if __name__ == "__main__":
    unittest.main()
