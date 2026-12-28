"""フェイクの履歴コマンドと GitLab API で集約を検証する。"""

from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dagu_failure_digest as digest


class DigestTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.config_path = self.root / "config.json"
        self.state_path = self.root / "state.json"
        self.now = datetime.now(timezone.utc)
        (self.root / "history.py").write_text(
            "from pathlib import Path\n"
            "import sys\n"
            "name = sys.argv[1] if len(sys.argv) > 1 else 'all'\n"
            "if name == 'broken':\n"
            "    sys.exit(7)\n"
            "if name == 'slow':\n"
            "    import time\n"
            "    time.sleep(5)\n"
            "print(Path(name + '.json').read_text(encoding='utf-8'))\n",
            encoding="utf-8",
        )
        self.config = {
            "history_command": [sys.executable, "history.py", "{dag}"],
            "dags": ["nightly"],
            "state_file": "state.json",
        }
        self.enter_patch(patch.dict(os.environ, {
            "GITLAB_HUB_ISSUE_URL": "https://gitlab.example/group/sub/project/-/issues/15",
            "GITLAB_TOKEN": "test-token",
            "DAGU_FAILURE_DIGEST_DRY_RUN": "",
        }))
        self.opener = self.enter_patch(patch.object(digest, "build_opener"))
        self.response = self.opener.return_value.open.return_value.__enter__.return_value
        self.response.status = 201

    def enter_patch(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def at(self, hours):
        return (self.now - timedelta(hours=hours)).isoformat().replace("+00:00", "Z")

    def record(self, run_id, status="failed", hours=1):
        return {
            "dagRunId": run_id,
            "status": status,
            "startedAt": self.at(hours + 0.25),
            "finishedAt": self.at(hours),
            "nodes": [{"name": "収集", "status": "Error"}, {"name": "準備", "status": "succeeded"}],
        }

    def history(self, rows, source="nightly"):
        (self.root / f"{source}.json").write_text(json.dumps(rows), encoding="utf-8")

    def state(self, watermark, ids, source="nightly"):
        self.state_path.write_text(json.dumps({
            "version": 1, "sources": {source: {"watermark": watermark, "reported_ids": ids}},
        }), encoding="utf-8")

    def invoke(self, *extra):
        self.config_path.write_text(json.dumps(self.config), encoding="utf-8")
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = digest.main(["--config", str(self.config_path), "--date", "2026-11-21", *extra])
        return code, stdout.getvalue(), stderr.getvalue()

    def test_failure_status_and_steps(self):
        selected = ["FAILED", "error", "Partially_Succeeded", "partial_success"]
        ignored = ["running", "queued", "cancelled"]
        success = self.record("clean", "succeeded")
        success["nodes"] = [{"name": "準備", "status": "succeeded"}]
        self.history([self.record(status, status) for status in selected + ignored] + [success])
        code, body, _ = self.invoke()
        self.assertEqual(code, 0)
        self.assertTrue(body.startswith("<!-- dagu-failure-digest 2026-11-21 -->\n"))
        for status in selected:
            self.assertIn(f"実行 ID: {digest.markdown(status)}", body)
        for status in ignored:
            self.assertNotIn(f"実行 ID: {status}", body)
        self.assertNotIn("実行 ID: clean", body)
        self.assertIn("失敗ステップ: 収集", body)
        self.assertNotIn("準備", body)

    def test_succeeded_run_with_failed_step(self):
        run = self.record("step-failure", "succeeded")
        run["nodes"] = [{"name": "収集", "status": "failed"}]
        self.history([run])
        code, body, _ = self.invoke()
        self.assertEqual(code, 0)
        self.assertIn("失敗ステップ: 収集 — 実行 ID: step-failure", body)

    def test_partial_history_does_not_hide_unreadable_rows(self):
        self.config["dry_run"] = False
        clean = self.record("newer", "succeeded")
        clean["nodes"] = []
        self.history([clean, {"status": "failed"}])
        code, body, _ = self.invoke()
        self.assertEqual(code, 0)
        self.assertIn("未確認", body)
        self.assertNotIn("実行失敗はありません", body)
        self.history([clean, self.record("recovered", hours=3)])
        self.assertIn("実行 ID: recovered", self.invoke()[1])

    def test_equal_timestamp_prefers_confirmed_failure(self):
        failure = self.record("duplicate")
        self.history([dict(failure, status=None), failure])
        body = self.invoke()[1]
        self.assertIn("失敗ステップ: 収集", body)
        self.assertEqual(body.count("実行 ID:"), 1)

    def test_padded_status_label(self):
        self.history([dict(self.record("padded"), status=4, statusLabel=" FAILED ")])
        self.assertIn("実行 ID: padded", self.invoke()[1])

    def test_watermark_and_reported_ids(self):
        self.state(self.at(2), ["duplicate"])
        self.history([self.record("old", hours=3), self.record("boundary", hours=2),
                      self.record("duplicate"), self.record("new")])
        code, body, _ = self.invoke()
        self.assertEqual(code, 0)
        self.assertIn("実行 ID: new", body)
        self.assertIn("実行 ID: boundary", body)
        self.assertEqual(body.count("実行 ID:"), 2)

    def test_history_limit_keeps_oldest_watermark(self):
        self.config.update(history_limit=2, dry_run=False)
        success = self.record("latest", "succeeded", hours=0.5)
        success["nodes"] = []
        self.history([success, self.record("first")])
        code, body, _ = self.invoke()
        self.assertEqual(code, 0)
        self.assertIn("実行 ID: first", body)
        self.assertIn("### ⚠️ 注意（履歴の上限）", body)
        self.assertIn("nightly — 履歴が上限 2 件に達した", body)
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["sources"]["nightly"]["watermark"],
                         digest.parse_time(self.at(1)).isoformat())

        self.history([success, self.record("same-time")])
        code, body, _ = self.invoke()
        self.assertEqual(code, 0)
        self.assertIn("実行 ID: same-time", body)
        self.assertEqual(body.count("実行 ID:"), 1)

        code, body, _ = self.invoke()
        self.assertEqual(code, 0)
        self.assertNotIn("実行 ID:", body)
        self.assertIn("### ⚠️ 注意（履歴の上限）", body)
        self.assertEqual(self.opener.call_count, 3)

    def test_missing_finished_at_ignores_watermark_for_unreported_failure(self):
        self.state(self.at(2), ["duplicate"])
        rows = [self.record("unfinished", hours=3), self.record("duplicate", hours=3)]
        for row in rows:
            del row["finishedAt"]
        self.history(rows)
        code, body, _ = self.invoke()
        self.assertEqual(code, 0)
        self.assertIn("実行 ID: unfinished", body)
        self.assertNotIn("実行 ID: duplicate", body)

    def test_dry_run_preserves_pending(self):
        self.config["dry_run"] = False
        self.history([self.record("new")])
        with patch.dict(os.environ, {"DAGU_FAILURE_DIGEST_DRY_RUN": "1"}):
            first = self.invoke()
        with patch.dict(os.environ, {"DAGU_FAILURE_DIGEST_DRY_RUN": "0"}):
            second = self.invoke("--dry-run")
        self.assertEqual(first, second)
        self.assertEqual(first[0], 0)
        self.assertIn("実行 ID: new", first[1])
        self.assertIn("dry-run", first[2])
        self.opener.assert_not_called()
        self.assertFalse(self.state_path.exists())
        self.assertFalse(self.state_path.with_suffix(".json.lock").exists())

    def test_post_and_second_run(self):
        latest = self.record("latest", "succeeded", hours=0.5)
        latest["nodes"] = []
        self.history([self.record("older", hours=2), self.record("new"),
                      latest])
        with patch.dict(os.environ, {"DAGU_FAILURE_DIGEST_DRY_RUN": "0"}):
            code, body, _ = self.invoke()
            second = self.invoke()
        self.assertEqual(code, 0)
        self.opener.assert_called_once()
        self.assertIsInstance(self.opener.call_args.args[0], digest.NoRedirect)
        request = self.opener.return_value.open.call_args.args[0]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.full_url,
                         "https://gitlab.example/api/v4/projects/group%2Fsub%2Fproject/issues/15/notes")
        self.assertEqual(request.get_header("Private-token"), "test-token")
        self.assertEqual(json.loads(request.data), {"body": body})
        saved = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["sources"]["nightly"], {
            "watermark": digest.parse_time(self.at(0.5)).isoformat(),
            "reported_ids": ["new", "older"], "unconfirmed_ids": [],
        })
        self.assertEqual(second[0], 0)
        self.assertIn("✅ Dagu の実行失敗はありません", second[1])
        self.assertIn("投稿対象がない", second[2])

    def test_all_sources_fail(self):
        (self.root / "invalid.json").write_text("invalid JSON", encoding="utf-8")
        for command, source, reason in (
            ([sys.executable, "history.py", "{dag}"], "broken", "終了コード 7"),
            (["./missing"], "nightly", "見つかりません"),
            ([sys.executable, "history.py", "{dag}"], "invalid", "JSON を読み取れません"),
            ([sys.executable, "history.py", "{dag}"], "slow", "タイムアウト"),
        ):
            with self.subTest(source=source, reason=reason):
                self.config.update(history_command=command, dags=[source],
                                   dry_run=False, timeout_seconds=0.2)
                code, body, _ = self.invoke()
                self.assertEqual(code, 3)
                self.assertIn("未確認（履歴を取得できませんでした）", body)
                self.assertIn(reason, body)
                self.assertNotIn("実行失敗はありません", body)
                self.assertFalse(self.state_path.exists())
        self.assertEqual(self.opener.call_count, 4)

    def test_partial_failure_preserves_failed_source(self):
        self.config.update(dags=["nightly", "broken"], dry_run=False)
        self.state(self.at(3), ["previous"], "broken")
        old = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.history({"dagRuns": [self.record("new")]})
        code, body, _ = self.invoke()
        self.assertEqual(code, 0)
        self.assertIn("nightly —", body)
        self.assertIn("実行 ID: new", body)
        self.assertIn("broken — 履歴取得コマンド失敗", body)
        sources = json.loads(self.state_path.read_text(encoding="utf-8"))["sources"]
        self.assertEqual(sources["broken"], old["sources"]["broken"])
        self.assertEqual(sources["nightly"]["reported_ids"], ["new"])

    def test_initial_lookback_uses_finish_time(self):
        self.config["lookback_hours"] = 2
        recent = self.record("new")
        recent["startedAt"] = self.at(10)
        self.history({"history": [self.record("old", hours=3), recent]})
        code, body, _ = self.invoke()
        self.assertEqual(code, 0)
        self.assertIn("実行 ID: new", body)
        self.assertNotIn("実行 ID: old", body)

    def test_single_command_and_field_aliases(self):
        self.config.update(history_command=[sys.executable, "history.py"], dry_run=False)
        del self.config["dags"]
        self.history({"items": [
            {"dag": "backup", "runId": "abc", "status": "failed", "started_at": self.at(1),
             "steps": [{"name": "失敗\n<step>", "status": "partial_success"}]},
            {"dagName": "deploy", "id": "def", "status": "error", "updatedAt": self.at(2)},
            {"dagName": "skip", "status": "failed", "createdAt": self.at(1)},
        ]}, "all")
        code, body, _ = self.invoke()
        self.assertEqual(code, 0)
        self.assertIn("backup —", body)
        self.assertIn("失敗 &#60;step&#62;", body)
        self.assertIn("deploy — 開始時刻不明 — 失敗ステップ: ステップ不明", body)
        self.assertNotIn("skip", body)
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["sources"]["__all__"]["reported_ids"], ["abc", "def"])

    def test_rows_without_readable_runs_are_unconfirmed(self):
        self.config["dry_run"] = False
        self.history([{"run": "abc"}, {"dagRunId": "no-time", "status": "failed"}])
        code, body, _ = self.invoke()
        self.assertEqual(code, 3)
        self.assertIn("未確認（履歴を取得できませんでした）", body)
        self.assertIn("nightly — 履歴に 2 行ありますが、実行として読める行がありません", body)
        self.assertNotIn("実行失敗はありません", body)
        self.opener.assert_called_once()
        self.assertFalse(self.state_path.exists())

    def test_unreadable_status_is_unconfirmed(self):
        self.config["dry_run"] = False
        numeric = self.record("numeric")
        numeric["status"] = 4
        missing = self.record("missing", hours=2)
        del missing["status"]
        clean = self.record("clean", "succeeded", hours=3)
        clean["nodes"] = [{"name": "準備", "status": "succeeded"}]
        self.history([numeric, missing, clean])
        code, body, _ = self.invoke()
        self.assertEqual(code, 0)
        self.assertIn("未確認（ステータスを読めない実行）", body)
        self.assertIn("nightly — 実行 ID: numeric", body)
        self.assertIn("nightly — 実行 ID: missing", body)
        self.assertNotIn("実行失敗はありません", body)
        self.opener.assert_called_once()
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["sources"]["nightly"]["reported_ids"], [])
        self.assertEqual(state["sources"]["nightly"]["unconfirmed_ids"], ["numeric", "missing"])

        second = self.invoke()
        self.assertEqual(second[0], 0)
        self.assertIn("既報の未確認実行: 2 件", second[1])
        self.assertNotIn("実行失敗はありません", second[1])
        self.opener.assert_called_once()

    def test_unconfirmed_run_later_fails_even_before_watermark(self):
        self.config["dry_run"] = False
        unknown = self.record("eventually-failed", hours=3)
        unknown["status"] = 4
        clean = self.record("newer", "succeeded", hours=1)
        clean["nodes"] = []
        self.history([unknown, clean])
        code, body, _ = self.invoke()
        self.assertEqual(code, 0)
        self.assertIn("未確認（ステータスを読めない実行）", body)
        self.assertIn("実行 ID: eventually-failed", body)
        # A later adapter run can supply the label without altering the original finishedAt.
        unknown["statusLabel"] = "failed"
        self.history([unknown, clean])
        code, body, _ = self.invoke()
        self.assertEqual(code, 0)
        self.assertIn("失敗ステップ: 収集 — 実行 ID: eventually-failed", body)
        self.assertEqual(self.opener.call_count, 2)
        self.invoke()
        self.assertEqual(self.opener.call_count, 2)

    def test_legacy_unconfirmed_id_is_reclassified_without_duplicate(self):
        self.config["dry_run"] = False
        self.state(self.at(1), ["old-unknown", "known-failed"])
        unknown = self.record("old-unknown", hours=3)
        unknown["status"] = 4
        failed = self.record("known-failed", hours=2)
        self.history([unknown, failed])
        code, body, _ = self.invoke()
        self.assertEqual(code, 0)
        self.assertIn("既報の未確認実行: 1 件", body)
        self.opener.assert_not_called()
        unknown["statusLabel"] = "failed"
        self.history([unknown, failed])
        self.assertIn("実行 ID: old-unknown", self.invoke()[1])
        self.opener.assert_called_once()

    def test_unconfirmed_run_that_succeeds_clears_waiting(self):
        self.config["dry_run"] = False
        unknown = self.record("eventually-clean")
        unknown["status"] = 4
        unknown["nodes"] = []
        self.history([unknown])
        self.invoke()
        unknown["statusLabel"] = "succeeded"
        self.history([unknown])
        code, body, _ = self.invoke()
        self.assertEqual(code, 0)
        self.assertNotIn("未確認", body)
        self.opener.assert_called_once()
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["sources"]["nightly"]["unconfirmed_ids"], [])

    def test_numeric_status_with_label(self):
        run = self.record("labeled")
        run["status"] = 4
        run["statusLabel"] = "Failed"
        run["nodes"] = [{"name": "収集", "status": 3, "statusLabel": "failed"},
                        {"name": "準備", "status": 4, "statusLabel": "succeeded"}]
        self.history([run])
        code, body, _ = self.invoke()
        self.assertEqual(code, 0)
        self.assertIn("失敗ステップ: 収集 — 実行 ID: labeled", body)
        self.assertNotIn("未確認", body)

    def test_invalid_header_does_not_echo_credentials(self):
        from http.client import HTTPConnection

        def check_header(request, **kwargs):
            conn = HTTPConnection("example.invalid")
            conn.putrequest("POST", "/")
            conn.putheader("PRIVATE-TOKEN", request.get_header("Private-token"))

        self.opener.return_value.open.side_effect = check_header
        self.config["dry_run"] = False
        self.history([self.record("failed")])
        os.environ["GITLAB_TOKEN"] = "dummy-marker\n"
        code, _, errors = self.invoke()
        self.assertEqual(code, 2)
        self.assertNotIn("dummy-marker", errors)
        self.assertFalse(self.state_path.exists())

    def test_failed_post_leaves_state_untouched(self):
        self.config["dry_run"] = False
        self.state(self.at(2), ["previous"])
        old = self.state_path.read_bytes()
        self.history([self.record("new")])
        self.response.status = 302
        code, body, stderr = self.invoke()
        self.assertEqual(code, 2)
        self.assertIn("実行 ID: new", body)
        self.assertIn("HTTP 302", stderr)
        self.assertEqual(self.state_path.read_bytes(), old)

    def test_corrupt_state_is_initial(self):
        self.state_path.write_text('{"version": 1, "sources": {"nightly": {}}}', encoding="utf-8")
        self.history([self.record("new")])
        code, body, stderr = self.invoke()
        self.assertEqual(code, 0)
        self.assertIn("実行 ID: new", body)
        self.assertIn("状態ファイルが壊れている", stderr)

    def test_state_save_failure_after_post(self):
        self.config["dry_run"] = False
        self.history([self.record("new")])
        with patch.object(digest, "save_state", side_effect=OSError("disk full")):
            code, _, stderr = self.invoke()
        self.assertEqual(code, 2)
        self.opener.assert_called_once()
        self.assertIn("状態保存に失敗しました", stderr)
        self.assertIn("重複して投稿される可能性があります", stderr)

    def test_invalid_config(self):
        for updates in (
            {"dags": []}, {"dry_run": "true"}, {"history_command": "dagu"},
            {"timeout_seconds": True}, {"lookback_hours": float("inf")}, {"state_file": 0},
            *({"history_limit": value} for value in (True, 0, -1, 2.0, "2", None)),
        ):
            with self.subTest(updates=updates), patch.dict(self.config, updates):
                self.assertEqual(self.invoke()[0], 2)
        self.opener.assert_not_called()


if __name__ == "__main__":
    unittest.main()
