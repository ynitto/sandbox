"""生データ（Teams の書き出し・メールのフォルダ）の退避を確かめる。"""
from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import intake  # noqa: E402
import intake_archive  # noqa: E402
import raw_cleanup as rc  # noqa: E402
import teams_adapter as ta  # noqa: E402
from test_teams_adapter import DAY1, DAY2  # noqa: E402

NOW = dt.datetime(2027, 3, 1, 9, 0).astimezone()
OLD = NOW - dt.timedelta(days=40)


class RawCleanupTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.hub = self.base / "hub"
        self.root = self.base / "vault/inbox"
        self.wiki = self.base / "vault/llm-wiki"
        self.raw = self.base / "teams-raw"
        intake.write_root(self.hub, self.root)
        self.root.mkdir(parents=True)
        config = self.hub / rc.CONFIG
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps({"intake": {"teams": [self.raw.as_posix()], "wiki": self.wiki.as_posix()}}),
                          encoding="utf-8")

    def put(self, name, text, when=OLD):
        path = self.raw / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.replace("\n", "\r\n").encode("utf-8"))
        os.utime(path, (when.timestamp(), when.timestamp()))
        return path

    def intake_and_archive(self, allow=(intake_archive.ALL,)):
        ta.run(self.hub, self.raw, {}, False)
        intake_archive.run(self.hub, self.wiki, set(allow), {"teams"})

    def test_restore_rejects_unconfigured_source(self):
        saved = self.hub / "raw-old/2027-03/teams/a.md"
        saved.parent.mkdir(parents=True)
        saved.write_bytes(b"data")
        row = {"kind": "teams", "src": str(self.base), "relative": "a.md", "hash": rc.digest(saved),
               "moved_to": saved.relative_to(self.hub).as_posix()}
        rc.save_ledger(self.hub, {"confirmed": {}, "moved": [row]})
        self.assertEqual(rc.restore(self.hub)[0], 0)
        self.assertTrue(saved.exists())

    def test_invalid_moved_row_is_rejected(self):
        rc.save_ledger(self.hub, {"confirmed": {}, "moved": [None]})
        with self.assertRaises(ValueError):
            rc.restore(self.hub)

    def test_restore_rejects_redirected_source_root(self):
        outside = self.base / "outside"
        outside.mkdir()
        self.raw.symlink_to(outside, target_is_directory=True)
        saved = self.hub / "raw-old/2027-03/teams/a.md"
        saved.parent.mkdir(parents=True)
        saved.write_bytes(b"data")
        row = {"kind": "teams", "src": str(self.raw), "relative": "a.md", "hash": rc.digest(saved),
               "moved_to": saved.relative_to(self.hub).as_posix()}
        rc.save_ledger(self.hub, {"confirmed": {}, "moved": [row]})
        self.assertEqual(rc.restore(self.hub)[0], 0)
        self.assertTrue(saved.exists())

    def test_pending_cannot_move_unrelated_file(self):
        other = self.put("other.md", "keep")
        target = self.hub / "raw-old/2027-03/teams/a.md"
        target.parent.mkdir(parents=True)
        row = {"kind": "teams", "src": str(self.raw), "relative": "a.md", "hash": rc.digest(other), "state": "pending",
               "moved_to": target.relative_to(self.hub).as_posix(), "staging": str(other)}
        problems = []
        rc.settle(self.hub, {"moved": [row]}, problems)
        self.assertTrue(other.exists())
        self.assertTrue(problems)

    def test_moves_only_after_archive_confirmed_for_days_and_restores(self):
        first = self.put("2026-11-05.md", DAY1)
        self.intake_and_archive()
        self.assertEqual(rc.run(self.hub, 30, dry_run=False, now=NOW)["moved"], 0)   # 確認した日から数える
        self.assertTrue(first.exists())
        later = NOW + dt.timedelta(days=31)
        dry = rc.run(self.hub, 30, dry_run=True, now=later)
        self.assertEqual([row["relative"] for row in dry["rows"]], ["2026-11-05.md"])
        self.assertTrue(first.exists())   # 候補だけ記録するときは移さない
        result = rc.run(self.hub, 30, dry_run=False, now=later)
        self.assertEqual(result["moved"], 1)
        self.assertFalse(first.exists())
        moved = self.hub / rc.OLD / later.strftime("%Y-%m") / "teams" / "2026-11-05.md"
        self.assertTrue(moved.exists())
        ta.run(self.hub, self.raw, {}, False)   # 元が無くなってもアダプタは削除扱いにしない
        self.assertTrue(any(self.root.rglob("*.md")))
        self.put("2026-11-05.md", "別のファイル\n")
        self.assertEqual(rc.restore(self.hub)[1], ["teams/2026-11-05.md（元の場所に同じ名前があります）"])   # 上書きしない
        first.unlink()
        self.assertEqual(rc.restore(self.hub), (1, []))
        self.assertIn("親の投稿", first.read_text(encoding="utf-8"))
        before = sorted(p.name for p in self.wiki.rglob("*.md"))
        self.intake_and_archive()   # 戻した後にもう一度取り込んでも重複しない
        self.assertEqual(sorted(p.name for p in self.wiki.rglob("*.md")), before)

    def test_section_removed_by_hand_is_not_trusted(self):
        self.put("2026-11-05.md", DAY1)
        self.intake_and_archive()
        [note] = list(self.wiki.rglob("*.md"))
        text = note.read_text(encoding="utf-8")
        note.write_text(text.split("<!-- goalie-msg", 2)[0] + "<!-- goalie-msg" + text.split("<!-- goalie-msg", 2)[1],
                        encoding="utf-8")   # 1 節を手で消した
        rc.run(self.hub, 30, dry_run=False, now=NOW)
        self.assertEqual(rc.load_ledger(self.hub)["confirmed"], {})

    def confirm_then_later(self):
        """確認を記録し、30 日たった時刻を返す。"""
        rc.run(self.hub, 30, dry_run=False, now=NOW)
        return NOW + dt.timedelta(days=31)

    def test_note_body_replaced_but_marker_kept_is_not_trusted(self):
        first = self.put("2026-11-05.md", DAY1)
        self.intake_and_archive()
        later = self.confirm_then_later()
        [note] = list(self.wiki.rglob("*.md"))
        note.write_text(note.read_text(encoding="utf-8").replace("返信です", "書き換えた"), encoding="utf-8")
        self.assertEqual(rc.run(self.hub, 30, dry_run=False, now=later)["moved"], 0)   # 節の中身が記録と違う
        self.assertTrue(first.exists())

    def test_partially_parsed_file_stays(self):
        # 本文の無い投稿は書かれない。一部しか写せない原文は移さない。
        first = self.put("2026-11-05.md", DAY1 + "\n---\n鈴木 16:00\nmessage_id: m9\n")
        self.intake_and_archive()
        later = self.confirm_then_later()
        self.assertEqual(rc.run(self.hub, 30, dry_run=False, now=later)["moved"], 0)
        self.assertTrue(first.exists())

    def test_stop_after_rename_is_settled_on_next_run_and_restorable(self):
        first = self.put("2026-11-05.md", DAY1)
        self.intake_and_archive()
        later = self.confirm_then_later()
        original = rc.place

        def crash(source, target, **options):
            raise KeyboardInterrupt   # 元を移す途中の置き場へ移した直後に止まった
        rc.place = crash
        try:
            with self.assertRaises(KeyboardInterrupt):
                rc.run(self.hub, 30, dry_run=False, now=later)
        finally:
            rc.place = original
        self.assertEqual([row["state"] for row in rc.load_ledger(self.hub)["moved"]], ["pending"])   # 予定が残る
        self.assertFalse(first.exists())
        self.assertEqual(rc.run(self.hub, 30, dry_run=True, now=later)["moved"], 0)
        rc.run(self.hub, 30, dry_run=False, now=later)   # 次の回に、実物に合わせて確定する
        self.assertEqual([row["state"] for row in rc.load_ledger(self.hub)["moved"]], ["done"])
        self.assertEqual(rc.orphans(self.hub, rc.load_ledger(self.hub)), [])
        self.assertEqual(rc.restore(self.hub), (1, []))
        self.assertIn("親の投稿", first.read_text(encoding="utf-8"))

    def test_stop_after_link_leaves_one_file(self):
        first = self.put("2026-11-05.md", DAY1)
        self.intake_and_archive()
        later = self.confirm_then_later()
        link = os.link

        def link_then_stop(source, target):
            link(source, target)
            raise KeyboardInterrupt   # 退避先の名前を付けた直後、置き場の名前を消す前に止まった
        with mock.patch("raw_cleanup.os.link", side_effect=link_then_stop):
            with self.assertRaises(KeyboardInterrupt):
                rc.run(self.hub, 30, dry_run=False, now=later)
        rc.run(self.hub, 30, dry_run=False, now=later)
        [row] = rc.load_ledger(self.hub)["moved"]
        self.assertEqual(row["state"], "done")
        self.assertEqual([p.name for p in (self.hub / row["moved_to"]).parent.iterdir()
                          if p.name != ".gitignore"], ["2026-11-05.md"])   # 置き場の名前は残さない
        self.assertFalse(first.exists())

    def test_no_copy_when_hardlinks_are_unavailable(self):
        first = self.put("2026-11-05.md", DAY1)
        self.intake_and_archive()
        later = self.confirm_then_later()
        rename = os.rename
        calls = []

        def append_after_first(source, target):
            rename(source, target)
            calls.append(target)
            if len(calls) == 1:
                with open(target, "ab") as handle:   # 置き場へ移した直後に書き足された
                    handle.write("\r\n追記\r\n".encode("utf-8"))
        with mock.patch("raw_cleanup.os.link", side_effect=OSError("hardlink not supported")), \
                mock.patch("raw_cleanup.WINDOWS", False), \
                mock.patch("raw_cleanup.os.rename", side_effect=append_after_first):
            result = rc.run(self.hub, 30, dry_run=False, now=later)
        self.assertEqual(result["moved"], 0)
        # 元の場所へ rename で戻すと、書き出し側が作り直した新しい元を上書きしかねない。置き場に残して知らせる。
        [row] = rc.load_ledger(self.hub)["moved"]
        self.assertEqual(row["state"], "conflict")
        self.assertIn("追記", Path(row["staging"]).read_text(encoding="utf-8"))   # コピーしないので追記を失わない
        self.assertTrue(any("置き場" in line for line in result["problems"]))
        self.assertFalse(first.exists())

    def test_run_and_restore_take_turns(self):
        import runner
        with runner.result_export_lock(self.hub / rc.LOCK):
            with self.assertRaisesRegex(ValueError, "ほかの退避"):
                rc.run(self.hub, 30, dry_run=False, now=NOW)

    def test_append_while_moving_goes_back(self):
        first = self.put("2026-11-05.md", DAY1)
        self.intake_and_archive()
        later = self.confirm_then_later()
        rename = os.rename

        def append_after(source, target):
            rename(source, target)
            with open(target, "ab") as handle:   # 書き込み中のツールが、移した直後に書き足した
                handle.write("\r\n追記\r\n".encode("utf-8"))
        with mock.patch("raw_cleanup.os.rename", side_effect=append_after):
            result = rc.run(self.hub, 30, dry_run=False, now=later)
        self.assertEqual(result["moved"], 0)
        self.assertIn("追記", first.read_text(encoding="utf-8"))   # 追記も失わずに元へ戻す
        self.assertEqual(rc.load_ledger(self.hub)["moved"], [])

    def test_linked_month_folder_is_refused(self):
        first = self.put("2026-11-05.md", DAY1)
        self.intake_and_archive()
        later = self.confirm_then_later()
        outside = self.base / "outside"
        outside.mkdir()
        (self.hub / rc.OLD).mkdir(parents=True, exist_ok=True)
        (self.hub / rc.OLD / later.strftime("%Y-%m")).symlink_to(outside, target_is_directory=True)
        result = rc.run(self.hub, 30, dry_run=False, now=later)
        self.assertEqual(result["moved"], 0)
        self.assertTrue(first.exists())
        self.assertEqual(list(outside.rglob("*")), [])
        self.assertTrue(any("リンク" in line for line in result["problems"]))

    def test_orphans_and_changed_backup_are_reported(self):
        first = self.put("2026-11-05.md", DAY1)
        self.intake_and_archive()
        later = self.confirm_then_later()
        self.assertEqual(rc.run(self.hub, 30, dry_run=False, now=later)["moved"], 1)
        stray = self.hub / rc.OLD / "2027-01/teams/stray.md"
        stray.parent.mkdir(parents=True)
        stray.write_text("台帳に無い", encoding="utf-8")
        self.assertTrue(any("stray.md" in line for line in rc.run(self.hub, 30, dry_run=True, now=later)["problems"]))
        [row] = rc.load_ledger(self.hub)["moved"]
        (self.hub / row["moved_to"]).write_text("退避先を書き換えた", encoding="utf-8")
        count, blocked = rc.restore(self.hub)
        self.assertEqual(count, 0)   # 中身が記録と違う退避は戻さない
        self.assertIn("中身が記録と違います", blocked[0])
        self.assertFalse(first.exists())

    def test_unarchived_post_changed_content_and_recent_files_stay(self):
        unarchived = self.put("2026-11-05.md", DAY1)
        self.intake_and_archive(allow=("teams/開発/other",))   # 写していないチャンネル
        rc.run(self.hub, 30, dry_run=False, now=NOW)
        self.assertEqual(rc.load_ledger(self.hub)["confirmed"], {})   # 写していない投稿があるファイルは数えない
        recent = self.put("2026-11-06.md", DAY2, when=NOW - dt.timedelta(days=3))
        ta.run(self.hub, self.raw, {}, False)
        intake_archive.run(self.hub, self.wiki, {intake_archive.ALL}, {"teams"})
        rc.run(self.hub, 30, dry_run=False, now=NOW)
        self.assertEqual(set(rc.load_ledger(self.hub)["confirmed"]), {rc.file_id("teams", self.raw, "2026-11-05.md")})
        unarchived.write_bytes(unarchived.read_bytes() + b"\r\n")   # 中身が変わった（同じ更新時刻に戻す）
        os.utime(unarchived, (OLD.timestamp(), OLD.timestamp()))
        result = rc.run(self.hub, 30, dry_run=False, now=NOW + dt.timedelta(days=31))
        self.assertEqual(result["moved"], 0)   # アダプタが今の版を読んでいないので数え直す
        self.assertTrue(unarchived.exists() and recent.exists())


if __name__ == "__main__":
    unittest.main()
