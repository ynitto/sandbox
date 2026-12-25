"""Wiki のスレッドノートを読み、変わった投稿だけを情報インテークの項目にする橋渡し（knowledge_intake）を確かめる。"""
import datetime as dt
import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import intake
import knowledge_intake as ki
import knowledge_notes as kn


def post(message_id, body="本文", thread="t1", **changes):
    data = {"message_id": message_id, "thread_id": thread, "posted_at": "2026-12-25T10:00:00+09:00",
            "author": "山田", "body": body, "url": "", "channel": "teams/開発/general",
            "visibility": "private", "operation": "upsert"}
    data.update(changes)
    return data


def batch(*posts, observed="2026-12-25T10:05:00+09:00"):
    return {"schema": kn.SCHEMA, "adapter": {"name": "test", "version": "1"}, "source": "teams", "scope": "contoso",
            "observed_at": observed, "range": {}, "posts": list(posts)}


class BridgeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.hub, self.root, self.wiki = base / "hub", base / "vault/inbox", base / "vault/llm-wiki"
        intake.write_root(self.hub, self.root)
        self.root.mkdir(parents=True)
        self.wiki.mkdir(parents=True)

    def items(self):
        return {i["external_id"]: i for i in intake.scan(self.root)}

    def run_bridge(self, now=None):
        return ki.run(self.hub, self.wiki, notices=[], now=now)

    def test_does_nothing_without_knowledge_notes(self):
        self.assertFalse(any(self.run_bridge().values()))
        self.assertEqual(self.items(), {})

    def test_first_run_is_a_baseline_and_writes_no_items(self):
        kn.write_batch(self.wiki, batch(*(post(f"m{i}") for i in range(30))))
        counts = self.run_bridge()
        self.assertEqual((counts["基準"], counts["新規"]), (30, 0))
        self.assertEqual(self.items(), {})

    def test_new_and_edited_posts_become_items_once(self):
        kn.write_batch(self.wiki, batch(post("m1")))
        self.run_bridge()
        kn.write_batch(self.wiki, batch(post("m1"), post("m2", "新しい投稿"), observed="2026-12-25T10:10:00+09:00"))
        self.assertEqual(self.run_bridge()["新規"], 1)
        item = self.items()["m2"]
        self.assertEqual((item["source"], item["thread_id"]), ("teams", "t1"))
        self.assertIn("新しい投稿", Path(item["path"]).read_text(encoding="utf-8"))
        self.assertEqual(self.run_bridge()["新規"], 0)   # 同じ版は二度書かない
        kn.write_batch(self.wiki, batch(post("m2", "直した"), observed="2026-12-25T10:20:00+09:00"))
        self.assertEqual(self.run_bridge()["更新"], 1)

    def test_moved_post_is_not_new(self):
        kn.write_batch(self.wiki, batch(post("m1", thread="a")))
        self.run_bridge()
        kn.write_batch(self.wiki, batch(post("m1", thread="b"), observed="2026-12-25T10:10:00+09:00"))
        counts = self.run_bridge()
        self.assertEqual((counts["新規"], counts["更新"]), (0, 1))
        self.assertEqual(self.items()["m1"]["thread_id"], "b")

    def test_deleted_post_becomes_removed(self):
        kn.write_batch(self.wiki, batch(post("m1")))
        self.run_bridge()
        kn.write_batch(self.wiki, batch(post("m2")))
        self.run_bridge()
        kn.write_batch(self.wiki, batch(post("m2", operation="delete", body=""), observed="2026-12-25T10:10:00+09:00"))
        self.assertEqual(self.run_bridge()["削除"], 1)
        self.assertEqual(self.items()["m2"]["status"], "removed")

    def test_monthly_chat_note_becomes_daily_feed_thread(self):
        kn.write_batch(self.wiki, batch(post("m0")))
        self.run_bridge()
        kn.write_batch(self.wiki, batch(post("c1", thread="chat-X9-2026-12", posted_at="2026-12-24T09:00:00+09:00")))
        self.run_bridge()
        self.assertEqual(self.items()["c1"]["thread_id"], "chat-X9-2026-12-24")

    def test_stopped_adapter_is_reported_then_cleared(self):
        now = dt.datetime.now().astimezone()
        kn.register(self.wiki, "teams", "contoso", 5)
        kn.write_batch(self.wiki, batch())
        self.run_bridge(now=now)
        self.assertEqual(self.run_bridge(now=now + dt.timedelta(minutes=30))["知らせ"], 1)
        (alert,) = [i for i in self.items().values() if i["source"] == ki.HEALTH_SOURCE]
        self.assertIn("teams/contoso", alert["title"])
        kn.write_batch(self.wiki, batch(observed=now.isoformat()))
        self.run_bridge(now=dt.datetime.now().astimezone())
        (alert,) = [i for i in self.items().values() if i["source"] == ki.HEALTH_SOURCE]
        self.assertEqual(alert["status"], "removed")

    def test_note_with_unknown_schema_is_held(self):
        kn.write_batch(self.wiki, batch(post("m1")))
        path = next(self.wiki.rglob("*.md"))
        path.write_text(path.read_text(encoding="utf-8").replace(f'"{kn.SCHEMA}"', '"kn/9"'), encoding="utf-8")
        notices = []
        self.assertEqual(ki.run(self.hub, self.wiki, notices=notices)["保留"], 1)
        self.assertTrue(notices)

    def test_cli_reads_wiki_from_config(self):
        (self.hub / ".goalie/config").mkdir(parents=True, exist_ok=True)
        (self.hub / ".goalie/config/goalie.json").write_text(
            '{"intake": {"wiki": "%s"}}' % str(self.wiki).replace("\\", "/"), encoding="utf-8")
        kn.write_batch(self.wiki, batch(post("m1")))
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(ki.main(["--dir", str(self.hub), "run"]), 0)
        self.assertIn("基準 1", out.getvalue())


if __name__ == "__main__":
    unittest.main()
