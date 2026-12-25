"""参照アダプタ（Teams・メール・会議）と、架空の 4 つめのソースを一時フォルダで確かめる。"""
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "adapters"))
import knowledge_notes as kn
import common
import mail
import meeting
import teams

HEAD = ('---\ntype: "{kind}"\nteam: "開発"\nchannel: "{channel}"\nteam_id: "T1"\nchannel_id: "{cid}"\n'
        'message_id: "m1"\ndate: "{day}"\n---\n')
CHANNEL = HEAD.format(kind="teams-channel", channel="general", cid="C1", day="2026-11-05") + (
    "山田 10:03\nmessage_id: m1\n親の投稿\n\n---\n田中 15:04\nmessage_id: m2\n返信です\n")
CHAT1 = HEAD.format(kind="teams-chat", channel="雑談", cid="X9", day="2026-11-05") + "山田 10:03\nmessage_id: c1\nおはよう\n"
CHAT2 = HEAD.format(kind="teams-chat", channel="雑談", cid="X9", day="2026-11-06") + "田中 09:00\nmessage_id: c2\nおはよう2\n"
MAIL = "差出人: 田中 <tanaka@example.com>\n送信日時: 2026/12/18 10:10\n件名: 見積\n\n本文\n"


class AdapterTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.wiki, self.src, self.work = self.base / "wiki", self.base / "raw", self.base / "work"
        self.wiki.mkdir()
        self.src.mkdir()

    def put(self, name, text):
        path = self.src / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def args(self, *extra):
        return ["--src", str(self.src), "--wiki", str(self.wiki), "--work", str(self.work), "--scope", "contoso", *extra]

    def run_quiet(self, module, *extra):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return module.main(self.args(*extra))

    def notes(self):
        return [(f, s) for _, f, s in kn.iter_notes(self.wiki)]

    def test_teams_channel_thread_and_monthly_chat(self):
        self.put("a.md", CHANNEL)
        self.put("b.md", CHAT1)
        self.put("c.md", CHAT2)
        self.assertEqual(self.run_quiet(teams, "--share", "teams/開発/*"), 0)
        threads = {f["thread_id"]: (f["visibility"], len(s)) for f, s in self.notes()}
        self.assertEqual(threads["m1"], ("shared", 2))
        chat = [k for k in threads if k.startswith("chat-")]
        self.assertEqual(len(chat), 1)
        self.assertTrue(chat[0].endswith("-2026-11"))
        self.assertEqual(threads[chat[0]], ("private", 2))
        self.assertEqual(kn.status(self.wiki)[0]["state"], "ok")

    def test_unchanged_files_are_not_read_again(self):
        self.put("a.md", CHANNEL)
        self.run_quiet(teams)
        with mock.patch.object(teams.teams_adapter, "convert_file", side_effect=AssertionError("読み直した")):
            self.assertEqual(self.run_quiet(teams), 0)

    def test_failed_write_keeps_spool_and_retries(self):
        self.put("a.md", CHANNEL)
        with mock.patch.object(kn, "write_batch", side_effect=kn.ContractError("書けない")):
            self.assertEqual(self.run_quiet(teams), 1)
        self.assertEqual(len(list((self.work / "spool").glob("*.json"))), 1)
        self.assertEqual(kn.status(self.wiki)[0]["state"], "failing")
        # 取得位置を進めていないので、次の回は同じファイルをもう一度読み、スプールも書き直す（重なりは ID と版で吸収）。
        self.assertEqual(self.run_quiet(teams), 0)
        self.assertEqual(list((self.work / "spool").glob("*.json")), [])
        (fields, sections), = self.notes()
        self.assertEqual(len(sections), 2)

    def test_mail_is_private_by_default(self):
        self.put("inbox/a.txt", MAIL)
        self.assertEqual(self.run_quiet(mail), 0)
        (fields, sections), = self.notes()
        self.assertEqual((fields["source"], fields["visibility"]), ("mail", "private"))

    def test_meeting_occurrence_note_and_held_conflict(self):
        packet = dict(schema_version=1, source="teams-meeting", scope="work", kind="transcript", event_id="occ-1",
                      meeting_id="m", artifact_id="vtt-1", call_id="call-1", title="定例",
                      start_at="2026-12-19T09:00:00+09:00", end_at="2026-12-19T09:30:00+09:00",
                      artifact_created_at="2026-12-19T09:29:00+09:00", content="WEBVTT\n\n<v A>原文</v>\n")
        self.put("a.json", json.dumps(packet))
        self.assertEqual(self.run_quiet(meeting), 0)
        (fields, sections), = self.notes()
        self.assertEqual((fields["source"], fields["visibility"], len(sections)), ("teams-meeting", "private", 1))
        # 同じ callId の資料が別の開催回として来たら保留する。
        self.put("b.json", json.dumps(dict(packet, event_id="occ-2", artifact_id="vtt-2")))
        self.assertEqual(self.run_quiet(meeting), 0)
        self.assertEqual(len(self.notes()), 1)


class FourthSourceTest(unittest.TestCase):
    """架空の 4 つめのソースを、goalie も共通部品も変えずに足せる（CLI だけで書ける）。"""

    def test_new_source_through_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            wiki = Path(tmp).resolve()
            data = {"schema": kn.SCHEMA, "adapter": {"name": "redmine-x", "version": "0.1"}, "source": "redmine",
                    "scope": "work", "observed_at": "2026-12-25T10:00:00+09:00", "range": {},
                    "posts": [{"message_id": "issue-12-note-3", "thread_id": "issue-12", "body": "対応しました",
                               "posted_at": "2026-12-25T09:00:00+09:00", "author": "佐藤", "visibility": "private"}]}
            path = wiki / "batch.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            with redirect_stdout(io.StringIO()):
                self.assertEqual(kn.main(["register", "--wiki", str(wiki), "--source", "redmine", "--scope", "work",
                                          "--interval-min", "30"]), 0)
                self.assertEqual(kn.main(["write", "--wiki", str(wiki), "--input", str(path)]), 0)
            (_, fields, sections), = list(kn.iter_notes(wiki))
            self.assertEqual((fields["source"], fields["thread_id"]), ("redmine", "issue-12"))
            self.assertEqual(kn.status(wiki)[0]["state"], "ok")


class CopyTest(unittest.TestCase):
    def test_goalie_copy_matches_canonical(self):
        sys.path.insert(0, str(HERE))
        import sync_copy
        self.assertEqual(sync_copy.main(["--check"]), 0)


if __name__ == "__main__":
    unittest.main()
