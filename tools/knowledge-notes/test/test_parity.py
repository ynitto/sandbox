"""旧アダプタ（goalie の teams・mail・meeting_adapter）と、参照アダプタ → ノート → knowledge_intake の項目が
同じ入力から同じ出来事になることを、knowledge_intake compare で確かめる（移行の順番 3 の比較の土台）。"""
import datetime as dt
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE / "adapters"))
sys.path.insert(0, str(HERE.parent / "goalie"))
sys.path.insert(0, str(HERE / "test"))
import intake
import knowledge_intake as ki
import knowledge_notes as kn
import mail
import mail_adapter
import meeting
import meeting_adapter
import teams
import teams_adapter
from test_adapters import CHANNEL, CHAT1, CHAT2, MAIL

MIGRATED = dt.datetime(2026, 11, 1, tzinfo=dt.timezone.utc)


class ParityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.hub, self.root, self.wiki = base / "hub", base / "vault/inbox", base / "vault/llm-wiki"
        self.src, self.work = base / "raw", base / "work"
        for folder in (self.root, self.wiki / kn.STATE_DIR, self.src):
            folder.mkdir(parents=True)
        intake.write_root(self.hub, self.root)
        ki.run(self.hub, self.wiki, now=MIGRATED)   # 移行の時点を入力より前に置く

    def put(self, name, text):
        path = self.src / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def both(self, old, new, scope="contoso"):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            old()
            self.assertEqual(new.main(["--src", str(self.src), "--wiki", str(self.wiki), "--work", str(self.work),
                                       "--scope", scope]), 0)
        ki.run(self.hub, self.wiki, now=MIGRATED)
        return ki.compare(self.hub)

    def assert_same(self, result, count):
        self.assertEqual([result[k] for k in ("一致", "旧だけ", "新だけ", "違い")], [count, 0, 0, 0], result["例"])

    def test_teams(self):
        for name, text in (("a.md", CHANNEL), ("b.md", CHAT1), ("c.md", CHAT2)):
            self.put(name, text)
        self.assert_same(self.both(lambda: teams_adapter.main(["--dir", str(self.hub), "--src", str(self.src)]), teams), 4)

    def test_mail(self):
        self.put("inbox/a.txt", MAIL)
        self.assert_same(self.both(lambda: mail_adapter.main(["--dir", str(self.hub), "--src", str(self.src)]), mail), 1)

    def test_meeting(self):
        packet = dict(schema_version=1, source="teams-meeting", scope="work", kind="transcript", event_id="occ-1",
                      meeting_id="m", artifact_id="vtt-1", call_id="call-1", title="定例",
                      start_at="2026-12-19T09:00:00+09:00", end_at="2026-12-19T09:30:00+09:00",
                      artifact_created_at="2026-12-19T09:29:00+09:00", content="WEBVTT\n\n<v A>原文</v>\n")
        self.put("a.json", json.dumps(packet))
        self.assert_same(self.both(lambda: meeting_adapter.run(self.hub, self.src), meeting, scope="work"), 1)


if __name__ == "__main__":
    unittest.main()
