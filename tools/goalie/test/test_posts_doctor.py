"""system doctor --posts は直接走査の結果と記録済みの警告を区別し、原文も保存先も出さない。"""
from contextlib import closing, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import event_triage
import goalie
import posts
import runner
from posts_fixtures import configure, post_file, thread_file


class PostsDoctorTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(posts, "_cache_dir", return_value=self.base / "cache"))
        self.hub = self.base / "hub"
        self.private = self.base / "private"
        self.private.mkdir()
        configure(self.hub, private=[self.private], sources={"teams-chat": "private"})

    def write(self, source, body="非公開の本文"):
        path = post_file(self.private, source + ".md", source=source, scope="非公開の範囲", id="非公開のID",
                         visibility="private", observed_at="2026-12-19T09:00:00Z", body=body)
        os.utime(path, (time.time() - 60,) * 2)

    def diagnose(self, expect=0):
        def files():
            return {p: p.read_bytes() for p in self.base.rglob("*") if p.is_file()}

        before = files()
        with redirect_stdout(out := io.StringIO()), redirect_stderr(out):
            code = goalie.main(["system", "doctor", "--dir", str(self.hub), "--posts"])
        self.assertEqual(code, expect, out.getvalue())
        self.assertEqual(files(), before)
        for secret in ("非公開", str(self.base), "custom-source", ".md"):
            self.assertNotIn(secret, out.getvalue())
        return out.getvalue()

    def test_other_source_conflict_and_pending_evidence(self):
        self.write("teams-chat")
        self.write("teams")
        self.write("custom-source")
        items, _ = posts.load(self.hub)
        keys = [item["identity"] for item in items] + ["absent"]
        runner.write_export_json(self.hub / event_triage.LEDGER, {"pending": {
            "job_id": runner.new_job_id("event-triage"), "batch_id": "b", "submitted_at": "2026-12-19T10:00:00Z",
            "events": [dict(id="e", event="event", pin="v", input_digest="i", identities=keys,
                            hashes=dict.fromkeys(keys, "hash"))]}})
        self.write("teams", "非公開の変更")
        self.write("custom-source", "")
        posts.load(self.hub)
        output = self.diagnose()
        self.assertIn("teams-chat　台帳 1 / 記録済み競合 0 / 直接読取 1 / 台帳と同一版競合 0", output)
        self.assertIn("teams　台帳 1 / 記録済み競合 1 / 直接読取 1 / 台帳と同一版競合 1", output)
        self.assertIn("その他　本文 不足: 1 件", output)
        self.assertIn("goalie posts format", output)
        self.assertIn("--reconcile-source teams\n", output)
        self.assertNotIn("--reconcile-source teams-chat", output)
        self.assertNotIn("--confirm-reconcile", output)
        self.assertIn("振り分け待ちの出典 4 件 / 今回競合 1 件 / 競合以外で直接読取なし 2 件", output)
        self.write("teams")
        self.assertIn("teams　台帳 1 / 記録済み競合 1 / 直接読取 1 / 台帳と同一版競合 0", self.diagnose())

    def test_direct_scan_ignores_divergent_cache_and_reports_scope_hold(self):
        self.write("teams-chat")
        posts.load(self.hub)
        self.write("teams-chat", "非公開の変更")
        posts.load(self.hub)
        bad = thread_file(self.private, "非公開.md", [], source="teams-chat", scope="非公開の範囲", visibility="private")
        with bad.open("a", encoding="utf-8") as stream:
            stream.write('\n<!-- post {"id": --->\n')
        self.assertIn("直接読取と異なる分 0 ファイル", self.diagnose())
        with closing(sqlite3.connect(posts._cache_path(self.hub))) as db:
            with db:
                db.execute("UPDATE files SET data=?", (b'{"ops":[],"partial":[],"restricted":[]}',))
        output = self.diagnose()
        self.assertIn("再利用可能 1 ファイル / 直接読取と異なる分 1 ファイル", output)
        self.assertIn("保留範囲 1 / 保留投稿 0 / 保留された台帳競合 1", output)
        self.assertIn("コメント境界・JSON 不正または形式混在: 1 件", output)
        self.assertIn("保留された競合は集約の不備を先に", output)
        self.assertNotIn("--reconcile-source", output)
        self.assertIn("--refresh-cache", output)
        ledger = posts._scope_ledger_path(self.hub)
        before = ledger.read_bytes(), bad.read_bytes()
        with redirect_stdout(io.StringIO()):
            self.assertEqual(goalie.main(["posts", "check", "--dir", str(self.hub), "--refresh-cache"]), 0)
        self.assertEqual((ledger.read_bytes(), bad.read_bytes()), before)
        output = self.diagnose()
        self.assertIn("直接読取と異なる分 0 ファイル", output)
        self.assertNotIn("--refresh-cache", output)
        self.assertIn("保留された台帳競合 1", output)
        posts._cache_path(self.hub).write_bytes(b"broken")
        self.assertIn("読取キャッシュ　読み取り不可", self.diagnose())

    def test_refresh_refuses_missing_root_and_mixed_options(self):
        self.write("teams")
        posts.load(self.hub)
        cache = posts._cache_path(self.hub)
        before = cache.read_bytes()
        self.private.rename(self.base / "offline")
        argv = ["posts", "check", "--dir", str(self.hub), "--refresh-cache"]
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(goalie.main(argv), 1)
            with self.assertRaises(SystemExit):
                goalie.main([*argv, "--reconcile-source", "teams"])
        self.assertEqual(cache.read_bytes(), before)

    def test_channel_source_is_named_and_today_mismatch_hides_custom_names(self):
        self.write("teams-channel")
        posts.load(self.hub)
        output = self.diagnose()
        self.assertIn("teams-channel　台帳 1 / 記録済み競合 0 / 直接読取 1 / 台帳と同一版競合 0", output)
        path = self.hub / ".goalie/config/goalie.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["today_pilot"] = {"enabled": True, "private_hub": True, "sources": ["teams"]}
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        warned = self.diagnose()
        self.assertIn("「今日」の取得元が、共有区分の登録および実在する取得元と一致しません", warned)
        self.assertNotIn("custom-source", warned)

    def test_today_check_reuses_the_direct_scan(self):
        self.write("teams-channel")
        posts.load(self.hub)
        path = self.hub / ".goalie/config/goalie.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["today_pilot"] = {"enabled": True, "private_hub": True, "sources": ["teams", "mail"]}
        path.write_text(json.dumps(data), encoding="utf-8")
        with patch.object(posts, "read_places", wraps=posts.read_places) as scan:
            output = self.diagnose()
        self.assertEqual(scan.call_count, 1)
        self.assertEqual(output.count("「今日」の取得元が"), 1)

    def test_today_sources_scan_only_when_registration_cannot_decide(self):
        def check(wanted, registered, present=()):
            configure(self.hub, private=[self.private], sources=dict.fromkeys(registered, "private"))
            today = {"enabled": True, "sources": wanted}
            items = [{"source": name} for name in present]
            with patch.object(posts, "read_places", return_value=(items, [])) as scan:
                result = posts.today_sources_unmatched(self.hub, today)
                self.assertEqual(posts.today_sources_unmatched(self.hub, today, known=set(present)), result)
            return result, scan.call_count

        self.assertEqual(check(["teams-chat", "mail"], ["mail"]), (False, 0))
        self.assertEqual(check(["teams", "mail"], ["teams"], ["teams-chat"]), (False, 0))
        self.assertEqual(check(["teams-chat"], ["mail"], ["teams-chat"]), (False, 1))
        # 旧名が残り実名しか無ければ、mail が一致していても不一致。旧名の投稿が実在すれば一致。
        for name in ("teams-chat", "teams-channel", "teams-meeting"):
            with self.subTest(name=name):
                self.assertEqual(check(["teams", "mail"], ["mail", name], ["mail"]), (True, 1))
                self.assertEqual(check(["teams", "mail"], ["mail"], ["mail", name]), (True, 1))
                self.assertEqual(check(["teams", "mail"], ["mail", name], ["teams"]), (False, 1))
        self.assertEqual(check(["teams", "mail"], ["mail"], ["mail"]), (False, 1))

    def test_no_ledger_or_unreadable_ledger(self):
        self.assertIn("版台帳がありません", self.diagnose(1))
        path = posts._scope_ledger_path(self.hub)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"hash_version": -1}), encoding="utf-8")
        self.assertIn("比較方式が違う", self.diagnose(1))
        path.write_text("非公開", encoding="utf-8")
        self.assertIn("診断を完了できませんでした", self.diagnose(1))
