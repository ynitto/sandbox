"""メールのアダプタ（プレーンテキストのメール → goalie の inbox の共通形式の項目）と、取り込みの共通の入口を確かめる。"""
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import intake
import intake_adapters
import intake_archive
import mail_adapter as ma

SAMPLE = ("差出人：\t\ttest <test@example.com>\n送信日時：\t2026年12月18日金曜日\u300010:54\n"
          "宛先：\ttest.user\n件名：\tテスト\n\n本文です。\n")
REPLY = ("差出人：    田中 <tanaka@example.com>\n送信日時：    2026年12月18日金曜日　13:05\n"
         "宛先：    test <test@example.com>\nCC：    佐藤 <sato@example.com>;\n    鈴木 <suzuki@example.com>\n"
         "件名：    RE: テスト\n添付ファイル：    見積.pdf\n\n確認しました。\n\n"
         "差出人： test <test@example.com>\n送信日時： 2026年12月18日金曜日 10:54\n宛先： test.user\n件名： テスト\n\n"
         "本文です。\n")
ENGLISH = ("From:\tAlice <alice@example.com>\nSent:\tFriday, December 18, 2026 1:05 PM\nTo:\tBob\n"
           "Subject:\tFW: Budget\n\n-----Original Message-----\nFrom: Carol\nSent: Thursday\n\nForwarded body\n")
TEAMS = ('---\ntype: "teams-channel"\nteam: "開発"\nchannel: "general"\nteam_id: "T1"\nchannel_id: "C1"\n'
         'message_id: "m1"\ndate: "2026-11-05"\n---\n田中 15:04\nmessage_id: m1\n親の投稿\n')


class MailAdapterTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.hub = self.base / "hub"
        self.root = self.base / "vault/inbox"          # goalie の inbox
        self.raw = self.base / "mail-raw"              # Outlook から書き出したメール（ほかの用途にも使う）
        intake.write_root(self.hub, self.root)
        self.root.mkdir(parents=True)

    def put(self, name, text, encoding="utf-8", base=None):
        path = (base or self.raw) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        data = text.replace("\n", "\r\n").encode(encoding)
        path.write_bytes(data)
        return path

    def run_adapter(self, dry_run=False, **options):
        return ma.run(self.hub, self.raw, options, dry_run)

    def fields(self, path):
        return intake.parse_frontmatter(Path(path).read_text(encoding="utf-8"))

    def test_unreadable_file_is_retried(self):
        """読み取りに一度失敗したファイル（別のアプリが開いている・同期の途中など）を、読み済みにしない。"""
        locked = self.put("a.txt", SAMPLE)
        self.put("b.txt", ENGLISH)
        original = Path.read_bytes

        def read_bytes(path):
            if path == locked:
                raise PermissionError(13, "使用中")
            return original(path)

        with mock.patch.object(Path, "read_bytes", read_bytes):
            counts, _ = self.run_adapter()
        self.assertEqual((counts["新規"], counts["読めない"]), (1, 1))
        counts, rows = self.run_adapter()
        self.assertEqual(counts["新規"], 1)
        self.assertNotIn("読めない", counts)
        self.assertEqual({row["file"] for row in rows}, {"a.txt"})

    def test_invalid_source_cache_is_ignored(self):
        self.put("a.txt", SAMPLE)
        state = {"sources": {str(self.raw.resolve()): []}}
        (self.hub / ma.STATE).write_text(json.dumps(state), encoding="utf-8")
        self.assertGreater(self.run_adapter()[0]["新規"], 0)

    def test_internet_message_dates(self):
        for value, expected in (
                ("Fri, 18 Dec 2026 10:54:00 +0900", "2026-12-18T10:54:00+09:00"),
                ("Fri, 18 Dec 2026 10:54:00 +0900 (JST)", "2026-12-18T10:54:00+09:00"),
                ("18 Dec 2026 01:54 GMT", "2026-12-18T01:54:00+00:00"),
                ("Fri, 18 Dec 2026 01:54:00 -0000", "2026-12-18T01:54:00+00:00")):
            with self.subTest(value):
                moment = ma.parse_sent(value)
                self.assertIsNotNone(moment)
                self.assertEqual(moment.isoformat(), expected)
        for value in ("Fri, 31 Feb 2026 10:54:00 +0900", "Fri, 18 Dec 2026 25:54:00 +0900", "18 Foo 2026 10:54 +0900", "+0900",
                      "Fri, 18 Dec 2026 10:54:00 +9999", "Fri, 18 Dec 2026 10:54:00 +0960",
                      "Fri, 18 Dec 2026 10:54:00 -1265", "Fri, 18 Dec 2026 10:54:00 +0069"):
            with self.subTest(value):
                self.assertIsNone(ma.parse_sent(value))
        self.put("raw.txt", "From: Alice <alice@example.com>\nDate: Fri, 18 Dec 2026 10:54:00 +0900\n"
                            "Message-ID: <a@example.com>\nSubject: Budget\n\nHello\n")
        counts, rows = self.run_adapter()
        self.assertEqual((counts["新規"], counts["メール以外"]), (1, 0))
        self.assertEqual(rows[0]["posted_at"], "2026-12-18T10:54:00+09:00")

    def test_held_copy_is_retried_after_original_disappears(self):
        original = self.put("a.txt", SAMPLE)
        self.run_adapter()
        self.put("b.txt", SAMPLE)
        self.assertEqual(self.run_adapter()[0]["保留"], 1)
        original.unlink()
        self.assertEqual(self.run_adapter()[0]["更新"], 1)
        self.assertEqual(self.run_adapter()[1], [])

    def test_held_copy_does_not_block_original_update(self):
        self.put("b.txt", SAMPLE)
        self.run_adapter()
        self.put("a.txt", SAMPLE)
        self.put("b.txt", SAMPLE + "追記")
        counts, _ = self.run_adapter()
        self.assertEqual((counts["更新"], counts["保留"]), (1, 1))

    def test_notification_host_with_port(self):
        host = "git.example.com:8443"
        self.assertEqual(ma.gitlab_target(f"https://{host}/app/-/issues/1", "", "example.com"), f"{host}/app#1")
        self.assertEqual(ma.jira_target(f"https://{host}/browse/PR-1", "", "example.com"), f"{host}/PR-1")
        self.assertFalse(ma.related_host("other.example:8443", "example.com"))

    def test_sample_mail_becomes_common_schema_item_without_touching_raw(self):
        path = self.put("2026-12-18-1054.txt", SAMPLE)
        before = path.read_bytes()
        counts, rows = self.run_adapter()
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual((counts["新規"], len(rows)), (1, 1))
        meta, body = self.fields(rows[0]["path"])
        self.assertEqual((meta["schema_version"], meta["operation"], meta["source"]), ("1", "upsert", "mail"))
        self.assertTrue(meta["external_id"].startswith("mail-"))
        self.assertEqual((meta["title"], meta["author"], meta["channel"]), ("テスト", "test", "mail"))
        self.assertEqual(meta["posted_at"][:16], "2026-12-18T10:54")
        self.assertEqual((meta["adapter"], meta["origin"]), (ma.ADAPTER, "2026-12-18-1054.txt"))
        self.assertEqual(len(meta["origin_hash"]), 64)
        self.assertTrue(body.startswith("件名: テスト\n宛先: test.user\n\n本文です。"))
        self.assertEqual(intake.problems(meta, body), [])
        self.assertEqual(Path(rows[0]["path"]).parent, self.root / "mail/2026-12")
        self.assertEqual(self.run_adapter()[0]["変更なし"], 0)          # 変わらないファイルは読み直さない
        self.assertEqual(self.run_adapter(full=True)[0]["変更なし"], 1)

    def test_reply_joins_thread_folds_headers_and_drops_quoted_history(self):
        self.put("受信トレイ/a.txt", SAMPLE)
        self.put("受信トレイ/b.txt", REPLY, encoding="cp932")
        _counts, rows = self.run_adapter()
        by_file = {row["file"]: row for row in rows}
        reply = by_file["受信トレイ/b.txt"]
        self.assertEqual(reply["thread_id"], by_file["受信トレイ/a.txt"]["thread_id"])
        self.assertNotEqual(reply["external_id"], by_file["受信トレイ/a.txt"]["external_id"])
        self.assertEqual(reply["channel"], "mail/受信トレイ")
        meta, body = self.fields(reply["path"])
        self.assertEqual(meta["author"], "田中")
        self.assertIn("CC: 佐藤 <sato@example.com>; 鈴木 <suzuki@example.com>", body)
        self.assertIn("添付: 見積.pdf", body)
        self.assertIn("確認しました。", body)
        self.assertNotIn("本文です。", body)
        self.assertTrue(body.rstrip().endswith("（以前のやりとりは省略）"))

    def test_thread_rules_are_recorded(self):
        self.put("a.txt", SAMPLE)
        self.put("b.txt", REPLY)
        rules = {row["file"]: self.fields(row["path"])[0]["thread_rule"] for row in self.run_adapter()[1]}
        self.assertEqual(rules, {"a.txt": "subject", "b.txt": "subject"})

    def test_reply_headers_win_over_subject(self):
        head = "差出人: {who} <{who}@example.com>\n送信日時: 2026/12/18 {at}\n件名: {subject}\n{extra}\n本文 {at}\n"
        self.put("1.txt", head.format(who="a", at="10:00", subject="日報", extra="Message-ID: <m1@example.com>\n"))
        self.put("2.txt", head.format(who="b", at="11:00", subject="Re: 日報", extra=(
            "Message-ID: <m2@example.com>\nIn-Reply-To: <m1@example.com>\nReferences: <M1@example.com>\n")))
        self.put("3.txt", head.format(who="a", at="12:00", subject="日報", extra="Message-ID: <m3@example.com>\n"))
        rows = {row["file"]: row for row in self.run_adapter()[1]}
        self.assertEqual(rows["1.txt"]["thread_id"], rows["2.txt"]["thread_id"])
        self.assertNotEqual(rows["1.txt"]["thread_id"], rows["3.txt"]["thread_id"])   # 件名が同じでも別のメール
        self.assertEqual(self.fields(rows["2.txt"]["path"])[0]["thread_rule"], "references")

    def test_system_notifications_are_not_merged_by_subject(self):
        note = ("差出人: Redmine <redmine@example.com>\n送信日時: 2026/12/18 {at}\n件名: [app - 不具合] (Resolved)\n\n"
                "https://redmine.example.com/issues/{number}\n")   # Redmine の鍵はまだ無いので 1 通ずつ
        self.put("n1.txt", note.format(at="10:00", number=12))
        self.put("n2.txt", note.format(at="10:05", number=13))
        self.put("h.txt", "差出人: 田中 <tanaka@example.com>\n送信日時: 2026/12/18 10:10\n件名: 不具合\n\n人のメール\n")
        rows = {row["file"]: row for row in self.run_adapter()[1]}
        self.assertNotEqual(rows["n1.txt"]["thread_id"], rows["n2.txt"]["thread_id"])
        self.assertEqual(rows["n1.txt"]["thread_id"], rows["n1.txt"]["external_id"])
        self.assertEqual(self.fields(rows["n1.txt"]["path"])[0]["thread_rule"], "system")
        self.assertEqual(self.fields(rows["h.txt"]["path"])[0]["thread_rule"], "subject")
        self.assertEqual([ma.SYSTEM_SENDER.match(name) is not None for name in
                          ("noreply", "no-reply+abc", "notifications", "jira", "redmine", "tanaka", "gitlabber")],
                         [True, True, True, True, True, False, False])

    def test_gitlab_issues_and_merge_requests_group_by_target(self):
        note = ("差出人: GitLab <gitlab@git.example.com>\n送信日時: 2026/12/18 {at}\n件名: {subject}\n\n{text}\n"
                "https://git.example.com/group/app/-/{kind}/{number}{anchor}\n")
        self.put("i1.txt", note.format(at="10:00", subject="group/app | 不具合 (#12)", text="New issue",
                                       kind="issues", number=12, anchor=""))
        self.put("i2.txt", note.format(at="11:00", subject="Re: group/app | 不具合 (#12)", text="コメント",
                                       kind="issues", number=12, anchor="#note_5"))
        self.put("m1.txt", note.format(at="12:00", subject="group/app | 修正 (!12)", text="New merge request",
                                       kind="merge_requests", number=12, anchor=""))
        self.put("x.txt", "差出人: GitLab <gitlab@git.example.com>\n送信日時: 2026/12/18 13:00\n件名: お知らせ\n\n"
                          "https://other.test/group/app/-/issues/12\n")
        rows = {row["file"]: row for row in self.run_adapter()[1]}
        self.assertEqual(rows["i1.txt"]["thread_id"], "gitlab:git.example.com/group/app#12")
        self.assertEqual(rows["i2.txt"]["thread_id"], rows["i1.txt"]["thread_id"])   # 件名が変わっても同じ課題
        self.assertEqual(rows["m1.txt"]["thread_id"], "gitlab:git.example.com/group/app!12")   # 課題 #12 とは別
        self.assertEqual(self.fields(rows["i1.txt"]["path"])[0]["thread_rule"], "gitlab")
        meta = self.fields(rows["x.txt"]["path"])[0]   # 差出人のドメインと関係のないホストのリンクではまとめない
        self.assertEqual((meta["thread_rule"], meta["thread_id"]), ("system", rows["x.txt"]["external_id"]))

    def test_gitlab_ambiguous_links_use_the_subject_or_stay_alone(self):
        links = ("https://git.example.com/g/p/-/issues/1\nhttps://git.example.com/g/p/-/merge_requests/2\n")
        head = "差出人: GitLab <noreply@example.com>\n送信日時: 2026/12/18 {at}\n件名: {subject}\n\n"
        self.put("a.txt", head.format(at="10:00", subject="g/p | 修正 (!2)") + links)
        self.put("b.txt", head.format(at="10:01", subject="お知らせ") + links)
        rows = {row["file"]: row for row in self.run_adapter()[1]}
        self.assertEqual(rows["a.txt"]["thread_id"], "gitlab:git.example.com/g/p!2")
        self.assertEqual(self.fields(rows["b.txt"]["path"])[0]["thread_rule"], "system")
        self.assertEqual(ma.gitlab_target("https://git.example.com/groups/g/-/epics/5", "", "git.example.com"),
                         "git.example.com/groups/g&5")
        self.assertEqual(ma.gitlab_target("https://gitlab.com/g/p/-/merge_requests/3", "", "mg.gitlab.com"),
                         "gitlab.com/g/p!3")

    def test_jira_notifications_group_by_host_and_key(self):
        note = ("差出人: Jira <jira@example.atlassian.net>\n送信日時: 2026/12/18 {at}\n件名: {subject}\n\n{text}\n"
                "https://example.atlassian.net/browse/{key}{tail}\n")
        self.put("j1.txt", note.format(at="10:00", subject="[JIRA] (PROJ-123) ログインできない", text="作成",
                                       key="PROJ-123", tail=""))
        self.put("j2.txt", note.format(at="11:00", subject="[JIRA] (PROJ-123) ログインできない", text="状態: 解決",
                                       key="PROJ-123", tail="?focusedCommentId=10"))
        self.put("j3.txt", note.format(at="12:00", subject="[JIRA] (PROJ-124) 別件", text="作成", key="PROJ-124",
                                       tail=""))
        self.put("j4.txt", "差出人: Jira <jira@other.example>\n送信日時: 2026/12/18 13:00\n件名: (PROJ-123) 別の環境\n\n"
                           "https://jira.other.example/browse/PROJ-123\n")
        rows = {row["file"]: row for row in self.run_adapter()[1]}
        self.assertEqual(rows["j1.txt"]["thread_id"], "jira:example.atlassian.net/PROJ-123")
        self.assertEqual(rows["j2.txt"]["thread_id"], rows["j1.txt"]["thread_id"])
        self.assertNotEqual(rows["j3.txt"]["thread_id"], rows["j1.txt"]["thread_id"])
        self.assertEqual(rows["j4.txt"]["thread_id"], "jira:jira.other.example/PROJ-123")   # 別の環境は別の課題
        self.assertEqual(self.fields(rows["j1.txt"]["path"])[0]["thread_rule"], "jira")

    def test_jira_ambiguous_links_use_the_subject_key_or_stay_alone(self):
        links = "https://jira.example.com/browse/AB-1\nhttps://jira.example.com/browse/AB-2\n"
        head = "差出人: Jira <jira@example.com>\n送信日時: 2026/12/18 {at}\n件名: {subject}\n\n"
        self.put("a.txt", head.format(at="10:00", subject="[JIRA] Updates for AB-2: 題") + links)
        self.put("b.txt", head.format(at="10:01", subject="まとめ") + links)
        self.put("c.txt", head.format(at="10:02", subject="(AB-9) 題") + "https://evil.test/browse/AB-9\n")
        rows = {row["file"]: row for row in self.run_adapter()[1]}
        self.assertEqual(rows["a.txt"]["thread_id"], "jira:jira.example.com/AB-2")
        self.assertEqual(self.fields(rows["b.txt"]["path"])[0]["thread_rule"], "system")
        self.assertEqual(self.fields(rows["c.txt"]["path"])[0]["thread_rule"], "system")   # 関係のないホスト

    def test_human_mail_with_gitlab_link_is_not_grouped_by_it(self):
        self.put("h.txt", "差出人: 田中 <tanaka@git.example.com>\n送信日時: 2026/12/18 10:00\n件名: 見てください\n\n"
                          "https://git.example.com/group/app/-/issues/12\n")
        meta = self.fields(self.run_adapter()[1][0]["path"])[0]
        self.assertEqual(meta["thread_rule"], "subject")

    def test_english_headers_utf16_and_forward_without_comment_keeps_body(self):
        self.put("fw.txt", ENGLISH, encoding="utf-16")
        _counts, rows = self.run_adapter()
        meta, body = self.fields(rows[0]["path"])
        self.assertEqual((meta["title"], meta["author"]), ("FW: Budget", "Alice"))
        self.assertEqual(meta["posted_at"][:16], "2026-12-18T13:05")
        self.assertIn("Forwarded body", body)
        self.assertNotIn("省略", body)

    def test_same_mail_in_two_places_is_written_once(self):
        self.put("受信トレイ/a.txt", SAMPLE)
        self.put("保存/a-copy.txt", SAMPLE)
        counts, rows = self.run_adapter()
        self.assertEqual((counts["新規"], counts["保留"]), (1, 1))
        written = next(row for row in rows if row["state"] == "新規")
        other = next(row["file"] for row in rows if row["state"] == "保留")
        (self.raw / other).write_text(SAMPLE + "追記\n", encoding="utf-8")
        self.assertEqual(self.run_adapter()[0]["保留"], 1)   # 先の写しのファイルが残っているので書き換えない
        self.assertEqual(self.fields(written["path"])[0]["origin"], written["file"])

    def test_moved_mail_updates_its_origin_and_channel(self):
        self.put("受信トレイ/a.txt", SAMPLE)
        first = self.run_adapter()[1][0]
        (self.raw / "案件").mkdir()
        (self.raw / "受信トレイ/a.txt").rename(self.raw / "案件/a.txt")
        counts, rows = self.run_adapter()
        self.assertEqual((counts["更新"], rows[0]["path"]), (1, first["path"]))
        meta = self.fields(rows[0]["path"])[0]
        self.assertEqual((meta["origin"], meta["channel"]), ("案件/a.txt", "mail/案件"))
        self.assertEqual(len(list(self.root.rglob("*.md"))), 1)

    def test_non_mail_files_and_unreadable_dates_are_skipped(self):
        self.put("memo.txt", "ただのメモ\n差出人: だれか\n")
        self.put("nodate.txt", "差出人: a <a@example.com>\n送信日時: いつか\n件名: x\n\n本文\n")
        counts, rows = self.run_adapter()
        self.assertEqual((counts["メール以外"], rows), (2, []))

    def test_mail_folder_inside_goalie_inbox_is_rejected(self):
        self.raw = self.root / "mail-raw"
        self.put("a.txt", SAMPLE)
        with self.assertRaisesRegex(ValueError, "外に置いて"):
            self.run_adapter()

    def test_dry_run_writes_nothing_and_archive_reads_mail_channel(self):
        self.put("a.txt", SAMPLE)
        counts, rows = self.run_adapter(dry_run=True)
        self.assertEqual((counts["新規"], list(self.root.rglob("*.md"))), (1, []))
        self.run_adapter()
        wiki = self.base / "vault/llm-wiki"
        out = io.StringIO()
        with redirect_stdout(out):
            code = intake_archive.main(["--dir", str(self.hub), "--wiki", str(wiki), "--allow", "mail",
                                        "--source", "mail"])
        self.assertEqual((code, out.getvalue().split("・")[0]), (0, "archive: 新規 1"))
        self.assertFalse(list((wiki / "sources").rglob("*.md")))
        self.assertTrue(list((wiki / "private/sources").rglob("*.md")))


class SharedEntryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.hub = self.base / "hub"
        self.root = self.base / "vault/inbox"
        intake.write_root(self.hub, self.root)
        self.root.mkdir(parents=True)
        (self.base / "teams").mkdir()
        (self.base / "teams/2026-11-05.md").write_text(TEAMS, encoding="utf-8")
        (self.base / "mail").mkdir()
        (self.base / "mail/a.txt").write_text(SAMPLE, encoding="utf-8")

    def main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = intake_adapters.main(["--dir", str(self.hub), *args])
        return code, out.getvalue(), err.getvalue()

    def test_one_entry_runs_teams_and_mail(self):
        code, out, _err = self.main(f"--teams={self.base / 'teams'}", f"--mail={self.base / 'mail'}")
        self.assertEqual(code, 0)
        self.assertIn("teams 結果: 新規 1", out)
        self.assertIn("mail 結果: 新規 1", out)
        sources = {item["source"] for item in intake.scan(self.root)}
        self.assertEqual(sources, {"teams", "mail"})

    def test_empty_values_are_skipped(self):
        code, out, _err = self.main("--teams=", f"--mail={self.base / 'mail'}")
        self.assertEqual(code, 0)
        self.assertNotIn("teams", out)
        self.assertEqual(self.main("--teams=", "--mail=", "--meetings=")[:2], (0, "取り込む元がありません（--teams、--mail、--meetings のいずれかにフォルダを指定してください）\n"))

    def test_one_failing_source_does_not_stop_the_other(self):
        code, out, err = self.main(f"--teams={self.base / 'missing'}", f"--mail={self.base / 'mail'}")
        self.assertEqual(code, 1)
        self.assertIn("mail 結果: 新規 1", out)
        self.assertIn("teams:", err)


if __name__ == "__main__":
    unittest.main()
