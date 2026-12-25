"""情報インテークの共通形式（schema_version 1）を、Teams のアダプタとダミーのチケット元で確かめる。

どちらのアダプタも intake.write_item / delete_item だけで書き、読み手は共通形式だけを読む。
- 取り込み直しても重ならない
- 元で直した内容は同じ項目を更新する
- 取得が途中で切れても（入力に無いだけでは）削除しない。削除は operation: delete で明示する
"""
import datetime as dt
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import feed_events as fe
import intake
import teams_adapter as ta


def ticket_adapter(root: Path, tickets: list[dict], deleted: tuple = ()) -> None:
    """ダミーのチケット元のアダプタ。取得できた分だけ書き、消えたと元が言った分だけ消す。"""
    for ticket in tickets:
        intake.write_item(root, "tickets/demo", source="tickets", external_id=ticket["id"], title=ticket["title"],
                          body=ticket["body"], fields={"url": f"https://tickets.example/{ticket['id']}",
                                                       "thread_id": ticket.get("parent", ""),
                                                       "observed_at": "2026-12-20T09:00:00+09:00"})
    for ticket_id in deleted:
        intake.delete_item(root, "tickets/demo", source="tickets", external_id=ticket_id)


TEAMS = ('---\ntype: "teams-channel"\nteam: "開発"\nchannel: "general"\nchannel_id: "C1"\nmessage_id: "m1"\n'
         'date: "2026-11-05"\n---\n山田 10:00\nmessage_id: m1\n親\n---\n田中 10:05\nmessage_id: m2\n返信\n')


class SchemaTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.hub = self.base / "hub"
        self.root = self.base / "inbox"
        intake.write_root(self.hub, self.root)
        self.tickets = [{"id": "T-1", "title": "ログインできない", "body": "再現手順"},
                        {"id": "T-2", "title": "表示が崩れる", "body": "スマホで"}]

    def scan(self):
        return {item["identity"]: item for item in intake.scan(self.root)}

    def test_written_items_carry_required_fields(self):
        ticket_adapter(self.root, self.tickets)
        path = next((self.root / "tickets/demo").glob("T-1-*.md"))
        meta, body = intake.parse_frontmatter(path.read_text(encoding="utf-8"))
        self.assertEqual((meta["schema_version"], meta["operation"]), ("1", "upsert"))
        self.assertEqual(meta["observed_at"], "2026-12-20T09:00:00+09:00")
        self.assertNotIn("posted_at", meta)   # 不明な投稿日時を取り込み時刻で埋めない
        self.assertEqual(intake.problems(meta, body), [])
        self.assertEqual(intake.check(self.root), [])

    def test_reingest_edit_partial_fetch_and_explicit_delete(self):
        ticket_adapter(self.root, self.tickets)
        before = {p: p.read_bytes() for p in self.root.rglob("*.md")}
        ticket_adapter(self.root, self.tickets)   # 取り込み直し: 何も書き換えない（observed_at だけ違っても）
        self.assertEqual({p: p.read_bytes() for p in self.root.rglob("*.md")}, before)
        ticket_adapter(self.root, [dict(self.tickets[0], body="再現手順（追記あり）")])   # 直した 1 件だけ取得
        items = self.scan()
        self.assertEqual(len(items), 2)   # 取得に無い T-2 は残る
        self.assertIn("追記", Path(items["tickets:T-1"]["path"]).read_text(encoding="utf-8"))
        ticket_adapter(self.root, [], deleted=("T-2",))
        items = self.scan()
        self.assertEqual(items["tickets:T-2"]["status"], "removed")
        meta, body = intake.parse_frontmatter(Path(items["tickets:T-2"]["path"]).read_text(encoding="utf-8"))
        self.assertEqual((meta["operation"], body), ("delete", ""))

    def test_teams_and_tickets_share_one_reader(self):
        raw = self.base / "teams-raw/2026-11-05.md"   # 生データは goalie の inbox の外
        raw.parent.mkdir(parents=True)
        raw.write_text(TEAMS, encoding="utf-8")
        ticket_adapter(self.root, self.tickets)
        ta.run(self.hub, raw.parent)
        items = self.scan()
        self.assertEqual(sorted(items), ["teams:m1", "teams:m2", "tickets:T-1", "tickets:T-2"])
        self.assertEqual(items["teams:m2"]["thread_id"], "m1")   # 返信ごとの ID と親投稿
        state = {"items": {}, "keys": {}, "events": {}, "drafts": {}, "pruned": {}}
        created = fe.assign(state, items, [], dt.datetime.now().astimezone(), 168)
        self.assertEqual(len(created), 3)   # Teams のスレッド 1 つとチケット 2 つ
        ticket_adapter(self.root, [], deleted=("T-1",))
        ta.run(self.hub, raw.parent, {"full": True})
        self.assertEqual(len(self.scan()), 4)   # 取り込み直しで重ならない

    def test_reader_skips_broken_schema_items(self):
        path = self.root / "x/bad.md"
        path.parent.mkdir(parents=True)
        path.write_text('---\nschema_version: "1"\nsource: "tickets"\nexternal_id: "T-9"\noperation: "upsert"\n---\n\n',
                        encoding="utf-8")
        self.assertEqual(self.scan(), {})
        [(bad, found)] = intake.check(self.root)
        self.assertIn("observed_at がありません", found)
        self.assertIn("upsert には本文が要ります", found)
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(intake.main(["--dir", str(self.hub), "check"]), 1)
        self.assertIn("bad.md", out.getvalue())

    def test_unknown_schema_version_is_quarantined(self):
        path = self.root / "x/v2.md"
        path.parent.mkdir(parents=True)
        path.write_text('---\nschema_version: "2"\nsource: "tickets"\nexternal_id: "T-9"\noperation: "upsert"\n'
                        'observed_at: "2026-12-20T09:00:00+09:00"\n---\n本文\n', encoding="utf-8")
        self.assertEqual(self.scan(), {})
        [(_, found)] = intake.check(self.root)
        self.assertIn("schema_version 2 は読めません（1 のみ）", found)

    def test_items_require_version(self):
        path = self.root / "old/a.md"
        path.parent.mkdir(parents=True)
        path.write_text('---\nsource: "teams"\nexternal_id: "old-1"\nstatus: "open"\n---\n本文\n', encoding="utf-8")
        self.assertEqual(self.scan(), {})
        self.assertIn("schema_version がありません", intake.check(self.root)[0][1])

    def test_cli_delete(self):
        ticket_adapter(self.root, self.tickets)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(intake.main(["--dir", str(self.hub), "delete", "--subfolder", "tickets/demo",
                                          "--source", "tickets", "--external-id", "T-1"]), 0)
        self.assertEqual(self.scan()["tickets:T-1"]["status"], "removed")
        with self.assertRaises(ValueError):
            intake.write_item(self.root, "x", source="s", external_id="e", title="t", body="  \n")


if __name__ == "__main__":
    unittest.main()
