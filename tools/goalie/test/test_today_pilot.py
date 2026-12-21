from pathlib import Path
import json
import os
from unittest.mock import patch
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

GOALIE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(GOALIE))
import goalie
import intake
import stages
import today_pilot as tp

NOW = datetime(2026, 12, 21, 0, 0, tzinfo=timezone.utc)


class TodayPilot(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.hub = self.root / "hub"
        self.inbox = self.root / "inbox"
        self.inbox.mkdir()
        self.vault = self.root / "vault"
        self.vault.mkdir()
        self.conf = self.hub / stages.CONFIG
        self.config = {"today_pilot": {"enabled": True, "private_hub": True,
                   "sources": ["teams"], "prepare_candidates": True, "write_vault": True}}
        tp.write_json(self.conf, self.config)
        tp.write_json(self.hub / intake.CONFIG, {"root": str(self.inbox)})
        tp.write_json(self.hub / ".goalie/obsidian.json", {"vault": str(self.vault)})
        self.p = tp.Pilot(self.hub, NOW)
        self.note = self.vault / "agent" / tp.NOTE

    def post(self, body="CSVの空欄が欠ける。調べてください。", source="teams", *, ref="test", url=""):
        return intake.write_item(self.inbox, source, source=source, external_id=ref,
                                 title="CSV", body=body, fields={"status": "open", "url": url})

    def candidate(self, kind="investigate", prompt="ログを調べ、根拠付きで原因を報告。\n"):
        self.post()
        batch = self.p.prepare()["batch_id"]
        data = tp.read_json(self.p.pending)
        sid = data["snapshot"][0]["source_id"]
        answer = {"work_id": batch, "proposals": [
            {"kind": kind, "title": "CSV", "summary": "原因を調査", "prompt": prompt, "source_ids": [sid]}]}
        self.p.collect(json.dumps(answer, ensure_ascii=False))
        return next(iter(self.p._catalog()["rows"].values()))

    def proof(self, row, checked=NOW, **extra):
        tp.write_json(self.p.evidence, {"candidates": {
            row["candidate_id"]: {"kind": row["kind"], "version": row["version"],
                                  "checked_at": checked.isoformat(), "coverage_complete": True, **extra}}})

    def test_cycle6_opt_in_and_no_delta(self):
        tp.write_json(self.conf, {})
        self.assertEqual(stages.slow_stages(self.hub, {}), [])
        with self.assertRaisesRegex(ValueError, "disabled"):
            tp.Pilot(self.hub, NOW)
        self.assertFalse(self.p.path.exists())
        tp.write_json(self.conf, self.config)
        self.post(source="mail")
        self.assertEqual(self.p.prepare()["state"], "no_new_items")
        self.assertFalse(self.p.pending.exists())

    def test_cycle6_source_links_require_exact_approved_https_host(self):
        hosts = {"teams.example"}
        self.assertEqual(tp.source_url("https://teams.example/msg/17", hosts), "https://teams.example/msg/17")
        self.assertFalse(tp.source_url("https://teams.example.invalid/msg/17", hosts))
        self.assertFalse(tp.source_url("file:///private/file", hosts))
        self.assertFalse(tp.source_url("https://name@teams.example/msg", hosts))

    def test_cycle6_batch_replay_only_published_once(self):
        self.post()
        self.post("PRIVATE OTHER", source="mail")
        batch = self.p.prepare()
        self.assertEqual(self.p.prepare()["batch_id"], batch["batch_id"])
        self.assertNotIn("PRIVATE OTHER", self.p.model_prompt())
        with self.assertRaises(ValueError):
            self.p.collect('{"work_id":"bad","proposals":[]}')
        self.assertTrue(self.p.pending.exists())
        self.p.collect(json.dumps({"work_id": batch["batch_id"], "proposals": []}))
        self.assertEqual(self.p.prepare()["state"], "no_new_items")

    def test_discarded_report_rejected_for_identical_snapshot(self):
        self.post()
        old = self.p.prepare()["batch_id"]
        self.p.discard(old)
        new = self.p.prepare()["batch_id"]
        self.assertNotEqual(old, new)
        with self.assertRaisesRegex(ValueError, "work_id"):
            self.p.collect(json.dumps({"work_id": old, "proposals": []}))
        self.assertEqual(self.p.prepare()["batch_id"], new)

    def test_collect_recovers_interruption_after_catalog_commit(self):
        self.post()
        batch = self.p.prepare()["batch_id"]
        report = json.dumps({"work_id": batch, "proposals": []})
        with patch.object(Path, "unlink", side_effect=OSError("simulated interruption")):
            with self.assertRaisesRegex(OSError, "interruption"):
                self.p.collect(report)
        with self.assertRaisesRegex(ValueError, "already collected"):
            self.p.collect(report)
        self.assertEqual(self.p.prepare()["state"], "no_new_items")
        self.assertFalse(self.p.pending.exists())

    def test_candidate_freshness_does_not_borrow_other_timestamps(self):
        row = self.candidate()
        self.proof(row, checked=NOW - timedelta(minutes=21))
        proof = tp.read_json(self.p.evidence)
        proof["checked_at"] = NOW.isoformat()
        proof["candidates"]["other"] = {"checked_at": NOW.isoformat(), "coverage_complete": True}
        tp.write_json(self.p.evidence, proof)
        with self.assertRaisesRegex(ValueError, "stale"):
            self.p.approve(row["candidate_id"], row["version"])

    def test_bad_evidence_replaces_previously_rendered_result_with_pending_status(self):
        row = self.candidate()
        self.proof(row)
        job = self.p.approve(row["candidate_id"], row["version"])
        self.p.start(job.job_id)
        self.p.finish(job.job_id, "今は表示可能な結果")
        self.p.write_note()
        self.assertIn("今は表示可能な結果", self.note.read_text(encoding="utf-8"))
        self.p.evidence.write_text("{interrupted", encoding="utf-8")
        self.p.write_note()
        rendered = self.note.read_text(encoding="utf-8")
        self.assertNotIn("今は表示可能な結果", rendered)
        self.assertIn("未確認で保留: 1 件", rendered)
        self.assertEqual(self.p.state().get(job.job_id).status, "published")

    def test_terminal_jobs_do_not_occupy_offer_slots_and_results_have_separate_section(self):
        for group in (range(5), range(5, 7)):
            for i in group:
                self.post(body=f"資料 {i}", ref=str(i))
            bid = self.p.prepare()["batch_id"]
            snap = tp.read_json(self.p.pending)["snapshot"]
            self.assertEqual(len(snap), len(group))
            self.p.collect(json.dumps({"work_id": bid, "proposals": [
                {"kind": "investigate", "title": r["excerpt"], "summary": "調査", "prompt": r["excerpt"],
                 "source_ids": [r["source_id"]]} for r in snap]}))
        rows = list(self.p._catalog()["rows"].values())
        self.assertEqual(len(rows), 7)
        proof = {"candidates": {}}
        for row in rows:
            ref = row["candidate_id"]
            proof["candidates"][ref] = {"checked_at": NOW.isoformat(), "coverage_complete": True,
                                        "version": row["version"], "kind": row["kind"]}
        tp.write_json(self.p.evidence, proof)
        for i, row in enumerate(rows[:6]):
            job = self.p.approve(row["candidate_id"], row["version"])
            self.p.start(job.job_id)
            self.p.finish(job.job_id, f"RESULT {i}")
            if i < 5:
                self.p.done(job.job_id)
        rendered = self.p.render()
        self.assertIn(rows[6]["candidate_id"], rendered)
        self.assertNotIn(rows[0]["candidate_id"], rendered)
        self.assertNotIn("RESULT 0", rendered)
        self.assertIn("## 確認待ちの結果", rendered)
        self.assertIn("RESULT 5", rendered)

    def test_dismiss_hides_offer_without_authorizing_a_job_and_survives_replay(self):
        row = self.candidate()
        self.proof(row)
        self.assertIn(row["candidate_id"], self.p.render())
        with self.assertRaisesRegex(ValueError, "version"):
            self.p.dismiss(row["candidate_id"], "wrong")
        self.p.dismiss(row["candidate_id"], row["version"])
        restart = tp.Pilot(self.hub, NOW)
        self.assertNotIn(row["candidate_id"], restart.render())
        with self.assertRaisesRegex(ValueError, "dismissed"):
            restart.approve(row["candidate_id"], row["version"])
        self.assertFalse(restart.state().jobs())
        self.assertEqual(restart.prepare()["state"], "no_new_items")

    def test_batch_cli_projects_without_model_and_does_not_rewrite_unchanged_note(self):
        self.post(url="https://teams.example/msg/17")
        argv = [sys.executable, str(GOALIE / "goalie.py"), "batch", "--dir", str(self.hub)]
        proc = subprocess.run(argv, capture_output=True, encoding="utf-8",
                              env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(self.p.pending.is_file())
        self.assertTrue(self.note.is_file())
        self.assertFalse(self.p.state().jobs())
        self.assertEqual(self.p.write_note()["state"], "unchanged")

    def test_cycle7_exact_prompt_and_restart(self):
        prompt = "ログを調べてください。\n空欄を再現。\n"
        row = self.candidate(prompt=prompt)
        with self.assertRaisesRegex(ValueError, "stale"):
            self.p.approve(row["candidate_id"], row["version"])
        self.proof(row)
        self.assertIn("空欄を再現。", self.p.render())
        with self.assertRaisesRegex(ValueError, "version"):
            self.p.approve(row["candidate_id"], "wrong")
        job = self.p.approve(row["candidate_id"], row["version"])
        next_p = tp.Pilot(self.hub, NOW)
        self.assertEqual(job, next_p.approve(row["candidate_id"], row["version"]))
        self.assertEqual(next_p.start(job.job_id).prompt, prompt)

    def test_cycle8_external_reply_after_start_and_investigation_separate(self):
        row = self.candidate(kind="reply")
        self.proof(row)
        job = self.p.approve(row["candidate_id"], row["version"])
        self.p.start(job.job_id)
        self.proof(row, replied=True)
        with self.assertRaises(ValueError):
            self.p.finish(job.job_id, "古い返信")
        self.assertNotIn("古い返信", self.p.render())
        self.assertEqual(self.p.state().get(job.job_id).status, "cancelled")

    def test_cancelled_reply_cannot_be_reapproved_when_original_context_returns(self):
        row = self.candidate(kind="reply")
        self.proof(row)
        job = self.p.approve(row["candidate_id"], row["version"])
        self.proof(row, replied=True)
        self.p.render()
        self.assertEqual(self.p.state().get(job.job_id).status, "cancelled")

        self.proof(row)
        with self.assertRaisesRegex(ValueError, "cancelled"):
            self.p.approve(row["candidate_id"], row["version"])
        self.assertEqual([entry.job_id for entry in self.p.state().jobs()], [job.job_id])

        self.p.cfg["ui_approve"] = True
        self.p.write_note()
        existing = self.note.read_text(encoding="utf-8")
        stale_click = f'today_ok_{row["candidate_id"][6:]}: "{row["version"]}"\n'
        self.note.write_text(existing.replace("---\n", "---\n" + stale_click, 1), encoding="utf-8")
        self.p.write_note()
        note = self.note.read_text(encoding="utf-8")
        self.assertNotIn(stale_click, note)
        self.assertNotIn("bindTarget:", note)

    def test_cycle8_changed_evidence_invalidates_old_prompt(self):
        row = self.candidate()
        self.proof(row)
        job = self.p.approve(row["candidate_id"], row["version"])
        self.post("質問が別の問題に変わった")
        with self.assertRaises(ValueError):
            self.p.start(job.job_id)
        self.assertEqual(self.p.state().get(job.job_id).status, "cancelled")

    def test_cycle8_stale_wait_and_results_safe(self):
        row = self.candidate()
        self.proof(row)
        job = self.p.approve(row["candidate_id"], row["version"])
        self.p.start(job.job_id)
        stale = tp.Pilot(self.hub, NOW + timedelta(minutes=30))
        with self.assertRaises(ValueError):
            stale.finish(job.job_id, "old result")
        self.assertEqual(stale.state().get(job.job_id).status, "running")
        result = "draft\n```\n<button>untrusted</button>"
        self.p.finish(job.job_id, result)
        self.assertIn("````text\n" + result, self.p.render())
        self.assertNotIn("untrusted", stale.render())

    def test_cycle10_review_retires_changed_batch_without_refunding_cap(self):
        self.post()
        self.p.cfg["max_batches_per_day"] = 2
        first = self.p.prepare()["batch_id"]
        self.post("質問が更新された")
        with self.assertRaises(ValueError):
            self.p.collect(json.dumps({"work_id": first, "proposals": []}))
        self.assertEqual(self.p.prepare()["state"], "stale_batch_retired")
        second = self.p.prepare()["batch_id"]
        self.assertNotEqual(first, second)
        self.p.discard(second)
        self.assertEqual(self.p.prepare()["state"], "budget_limit")

    def test_cycle7_obsidian_metadata_accepts_exact_version_only_once(self):
        row = self.candidate()
        self.proof(row)
        self.p.cfg["ui_approve"] = True
        self.p.write_note()
        slug, version = row["candidate_id"][6:], row["version"]
        original = self.note.read_text(encoding="utf-8")
        self.assertIn(f"bindTarget: today_ok_{slug}", original)
        # The same syntax in the body (e.g. a model-produced prompt) is not an OK.
        self.note.write_text(original + f"\ntoday_ok_{slug}: {version}\n", encoding="utf-8")
        self.p.write_note()
        self.assertFalse(self.p.state().jobs())

        # Simulate Meta Bind writing a real note property, with Windows CRLF.
        current = self.note.read_text(encoding="utf-8")
        def click(note, value):
            line = f'today_ok_{slug}: "{value}"\n'
            body = note.replace("---\n", "---\n" + line, 1)
            self.note.write_bytes(body.replace("\n", "\r\n").encode("utf-8"))
        click(current, "0" * 64)
        self.p.write_note()
        self.assertFalse(self.p.state().jobs())
        click(current, version)
        self.p.write_note()
        click(current, version)
        self.p.write_note()
        [job] = self.p.state().jobs()
        self.assertEqual(job.prompt, row["prompt"])
        self.assertNotIn("bindTarget:", self.note.read_text(encoding="utf-8"))

    def test_cycle10_cli_end_to_end_with_dummy_classifier_and_worker(self):
        self.config["today_pilot"]["link_hosts"] = ["teams.example"]
        tp.write_json(self.conf, self.config)
        self.post(url="https://teams.example/msg/17")
        self.post("外のリンク", ref="external", url="https://unapproved.example/msg/18")
        cmd = [sys.executable, str(GOALIE / "goalie.py"), "today", "--dir", str(self.hub)]
        def run(*action):
            result = subprocess.run(cmd + list(action), capture_output=True, encoding="utf-8",
                                    env={**os.environ, "PYTHONIOENCODING": "utf-8"})
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout
        batch = json.loads(run("prepare"))["batch_id"]
        pending = tp.read_json(self.p.pending)
        refs = [item["source_id"] for item in pending["snapshot"]]
        self.assertEqual(len(refs), 2)
        for ref in refs:
            self.assertIn(ref, run("model-prompt"))
        report = self.root / "mock.json"
        prompt = "CSV の見出しを確認し、原因を根拠付きで報告。\n"
        report.write_text(json.dumps({"work_id": batch, "proposals": [{
            "kind": "investigate", "title": "CSV", "summary": "原因", "prompt": prompt,
            "source_ids": refs}]}), encoding="utf-8")
        self.assertEqual(json.loads(run("collect", str(report)))["count"], 1)
        [row] = json.loads(run("list"))
        self.proof(row, checked=tp.utcnow())
        rendered = run("render")
        self.assertIn("<https://teams.example/msg/17>", rendered)
        self.assertNotIn("unapproved.example", rendered)
        job = json.loads(run("approve", row["candidate_id"], row["version"]))
        self.assertEqual(json.loads(run("start", job["job_id"]))["prompt"], prompt)
        result = self.root / "result.txt"
        result.write_text("ダミー原因：入力値が空欄", encoding="utf-8")
        run("finish", job["job_id"], str(result))
        self.assertIn("ダミー原因", run("render"))
        self.assertEqual(json.loads(run("done", job["job_id"]))["status"], "done")
        self.assertNotIn("ダミー原因", run("render"))

    def test_one_switch_stops_everything_and_keeps_records(self):
        row = self.candidate()
        self.proof(row)
        job = self.p.approve(row["candidate_id"], row["version"])
        self.post("新しい依頼", ref="next")
        batch = self.p.prepare()["batch_id"]
        self.p.write_note()
        # enabled だけを false にする。ほかのスイッチは true のまま。
        self.config["today_pilot"]["enabled"] = False
        tp.write_json(self.conf, self.config)
        def saved():
            return {path: path.read_bytes() for path in (self.p.catalog, self.p.pending, self.p.evidence,
                                                         self.p.db, self.note)}
        before = saved()
        self.assertEqual(stages.slow_stages(self.hub, self.config), [])
        for action in (["prepare"], ["model-prompt"], ["write-note"], ["start", job.job_id],
                       ["approve", row["candidate_id"], row["version"]]):
            with self.subTest(action=action[0]):
                self.assertEqual(tp.main(["--dir", str(self.hub), *action]), 2)
        self.assertEqual(saved(), before)
        # ON に戻すと、止める前の記録から続けられる。
        self.config["today_pilot"]["enabled"] = True
        tp.write_json(self.conf, self.config)
        again = tp.Pilot(self.hub)
        self.assertEqual(again.state().get(job.job_id), job)
        self.assertEqual(tp.read_json(again.pending)["batch_id"], batch)

    def test_cycle9_real_goalie_cli_and_existing_note(self):
        row = self.candidate()
        self.proof(row, checked=tp.utcnow())
        cmd = [sys.executable, str(GOALIE / "goalie.py"), "today", "--dir", str(self.hub)]
        out = subprocess.run(cmd + ["write-note"], capture_output=True, encoding="utf-8",
                             env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertTrue(self.note.read_text(encoding="utf-8").startswith(tp.MARKER))
        self.note.write_text("# 利用者のノート\n", encoding="utf-8")
        again = subprocess.run(cmd + ["write-note"], capture_output=True, encoding="utf-8",
                             env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        self.assertEqual(again.returncode, 2)
        self.assertEqual(self.note.read_text(encoding="utf-8"), "# 利用者のノート\n")
        specs = stages.slow_stages(self.hub, self.config)
        self.assertEqual([spec[0] for spec in specs], ["today_pilot"])
        self.assertEqual(stages.call(specs[0][2][0], goalie), 0)


if __name__ == "__main__":
    unittest.main()
