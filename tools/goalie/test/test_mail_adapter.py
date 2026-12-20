"""メールのアダプタ（プレーンテキストのメール → goalie の inbox の共通形式の項目）と、取り込みの共通の入口を確かめる。"""
import io
from pathlib import Path
import sys
import tempfile
import unittest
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
        self.assertTrue(list((wiki / "sources").rglob("*.md")))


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
        self.assertEqual(self.main("--teams=", "--mail=")[:2], (0, "取り込む元がありません（--teams か --mail にフォルダを指定してください）\n"))

    def test_one_failing_source_does_not_stop_the_other(self):
        code, out, err = self.main(f"--teams={self.base / 'missing'}", f"--mail={self.base / 'mail'}")
        self.assertEqual(code, 1)
        self.assertIn("mail 結果: 新規 1", out)
        self.assertIn("teams:", err)


if __name__ == "__main__":
    unittest.main()
