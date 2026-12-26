import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
from unittest import mock

from test_goalie_d2 import Base, run, goalie


class SyncBase(Base):
    def setUp(self):
        super().setUp()
        self.queue = self.d / ".goalie" / "discovery" / "proposals"
        self.queue.mkdir(parents=True)
        self.ledger = self.queue.parent / "proposal-decisions.json"
        self.outbox = self.tmp_path("outbox")
        self.inbox = self.tmp_path("inbox")
        self.inbox.mkdir()

    def tmp_path(self, name):
        return Path(self.tmp.name) / name

    def write_json(self, path, value):
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")

    def proposal(self, ident, **changes):
        row = dict(id=ident, status="pending", title="確認", why="理由", size="small", risk="readonly",
                   suggested_route="goal", received_at="2026-12-08T00:00:00+00:00",
                   evidence=[{"source_path": "/private/source", "locations": ["1"]}],
                   signal_ids=["secret"], execution_ref=None, append_target="/private/target")
        row.update(changes)
        self.write_json(self.queue / f"{ident}.json", row)
        return row

    def digest(self, row):
        keys = ("id", "title", "why", "size", "risk", "suggested_route", "received_at", "evidence", "signal_ids")
        raw = json.dumps({key: row[key] for key in keys}, sort_keys=True, ensure_ascii=False,
                         separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def decision(self, ident, row, **changes):
        value = dict(type="goalie-proposal-decision", version=1, decision_id=ident,
                     proposal_id=row["id"], proposal_hash=self.digest(row), decision="approve",
                     reason=" 確認済み ", decided_by="user", decided_at="2026-12-08T09:05:00+09:00")
        value.update(changes)
        path = self.inbox / f"{ident}.decision.json"
        self.write_json(path, value)
        return path

    def sync(self, operation):
        option, folder = ("--outbox", self.outbox) if operation == "export" else ("--inbox", self.inbox)
        code, stdout = run("proposal", operation, "--dir", str(self.d), option, str(folder))
        return code, json.loads(stdout) if stdout else None

    def record(self, ident):
        return json.loads((self.queue / f"{ident}.json").read_text(encoding="utf-8"))


class ProposalSyncTests(SyncBase):
    def test_private_result_stays_local(self):
        row = self.proposal("p1", visibility="private")
        self.assertEqual(self.sync("export")[1]["skipped"], ["p1"])
        self.assertFalse(list(self.outbox.iterdir()))
        goalie.discovery_history(self.d, row, "result", "done", "", 1)
        [result] = goalie.json_lines(self.queue.parent / "history.jsonl")
        self.assertEqual(result["visibility"], "private")

    def test_export_pending_public_fields_and_idempotency(self):
        row = self.proposal("p1")
        self.proposal("p2", status="approved")
        self.assertEqual(self.sync("export"), (0, dict(exported=["p1"], skipped=[], invalid=[], conflicts=[])))
        path = self.outbox / "p1.proposal.json"
        self.assertEqual(list(self.outbox.iterdir()), [path])
        original = path.read_bytes()
        value = json.loads(original)
        self.assertEqual(value.pop("proposal_hash"), self.digest(row))
        self.assertEqual(value.pop("check_state"), "skipped")
        self.assertEqual(value.pop("check_summary"), "")
        self.assertTrue(value.pop("exported_at").endswith("+00:00"))
        self.assertEqual(value, dict(type="goalie-proposal", version=1, proposal_id="p1",
                                     **{k: row[k] for k in ("title", "why", "size", "risk",
                                                            "suggested_route", "received_at")}))
        self.assertEqual(self.sync("export")[1]["skipped"], ["p1"])
        self.assertEqual(path.read_bytes(), original)
        self.proposal("p1", evidence=[])
        self.assertEqual(self.sync("export")[1]["conflicts"], ["p1"])
        self.assertEqual(path.read_bytes(), original)

    def test_export_marks_check_stale_after_content_changes(self):
        row = self.proposal("p1")
        check = goalie.check_record("passed", self.digest(row), 1800000000)
        row = self.proposal("p1", why="更新済み", check=check)
        self.assertEqual(self.sync("export")[0], 0)
        value = json.loads((self.outbox / "p1.proposal.json").read_bytes())
        self.assertEqual((value["check_state"], value["check_summary"]), ("stale", ""))
        self.assertEqual(value["proposal_hash"], self.digest(row))
        self.decision("team-1", row)
        self.assertEqual(self.sync("import-decisions")[1]["applied"], ["team-1"])

    def test_export_invalid_queue_entries_and_existing_destinations(self):
        self.outbox.mkdir()
        (self.outbox / "p1.proposal.json").mkdir()
        (self.outbox / "p2.proposal.json").write_text("{", encoding="utf-8")
        for ident in ("p1", "p2", "p3"):
            self.proposal(ident)
        (self.queue / "p4.json").write_text('{"id":"p4","id":"p4"}', encoding="utf-8")
        self.write_json(self.queue / "p5.json", dict(id="p5", status="pending"))
        self.assertEqual(self.sync("export"),
                         (1, dict(exported=["p3"], skipped=[], invalid=["p4.json", "p5.json"],
                                  conflicts=["p1", "p2"])))
        self.assertEqual((self.outbox / "p2.proposal.json").read_text(encoding="utf-8"), "{")

    def test_import_records_both_decisions_and_skips_replays(self):
        self.decision("team-2", self.proposal("p2"), decision="reject")
        self.decision("team-1", self.proposal("p1"))
        self.assertEqual(self.sync("import-decisions"),
                         (0, dict(applied=["team-1", "team-2"], skipped=[], conflicts=[], invalid=[])))
        self.assertEqual(self.record("p1")["status"], "approved")
        self.assertEqual(self.record("p2")["status"], "rejected")
        for ident in ("p1", "p2"):
            self.assertEqual(self.record(ident)["decision"],
                             dict(at="2026-12-08T09:05:00+09:00", by="teams:user", reason="確認済み"))
        self.assertEqual(self.sync("import-decisions")[1]["skipped"], ["team-1", "team-2"])
        ledger = json.loads(self.ledger.read_bytes())
        self.assertEqual(ledger["team-1"]["result"], "applied")
        self.assertEqual(ledger["team-2"]["decision"], "reject")

    def test_applied_decision_is_not_replayed_after_proposal_is_reopened(self):
        self.decision("team-1", self.proposal("p1"))
        self.assertEqual(self.sync("import-decisions")[1]["applied"], ["team-1"])
        self.proposal("p1")
        before = self.ledger.read_bytes()
        self.assertEqual(self.sync("import-decisions")[1]["skipped"], ["team-1"])
        self.assertEqual(self.record("p1")["status"], "pending")
        self.assertEqual(self.ledger.read_bytes(), before)

    def test_import_reports_conflicts_without_changing_prior_decision(self):
        row = self.proposal("p1")
        self.decision("team-1", row)
        self.assertEqual(self.sync("import-decisions")[0], 0)
        original = self.record("p1")
        self.decision("team-1", row, reason="別の理由")
        self.decision("team-2", row, decision="reject")
        self.decision("team-3", self.proposal("p2"), proposal_hash="1" * 64)
        self.decision("team-4", row)
        code, report = self.sync("import-decisions")
        self.assertEqual(code, 1)
        self.assertEqual(report["conflicts"], ["team-1", "team-2", "team-3"])
        self.assertEqual(report["skipped"], ["team-4"])
        self.assertEqual(self.record("p1"), original)
        self.assertEqual(self.record("p2")["status"], "pending")

    def test_import_rejects_invalid_files_and_continues(self):
        row = self.proposal("p1")
        files = [
            self.decision("extra", row, extra=1),
            self.decision("wrong-type", row, version=True),
            self.decision("too-long", row, reason="x" * 4097),
            self.decision("naive-time", row, decided_at="2026-12-08T09:05:00"),
            self.decision("mismatch", row, decision_id="other"),
            self.decision("trailing.", row),
            self.decision("Case-ID", row),
            self.decision("case-id", row),
        ]
        if len(list(self.inbox.iterdir())) < len(files):
            # 大文字・小文字を区別しないファイルシステムでは両名を作れない。
            for path in files[-2:]:
                path.unlink(missing_ok=True)
            files = files[:-2]
        self.assertFalse(goalie.safe_decision_id("NUL"))
        if os.name != "nt":
            files.append(self.decision("NUL", row))
        duplicate = self.decision("duplicate", row)
        duplicate.write_text(duplicate.read_text(encoding="utf-8").replace(
            '"version": 1', '"version": 1, "version": 1'), encoding="utf-8")
        files.extend([duplicate, self.decision("nan", row, version=float("nan"))])
        self.decision("valid", row)
        code, report = self.sync("import-decisions")
        self.assertEqual(code, 1)
        self.assertEqual(report["invalid"], sorted(path.name for path in files))
        self.assertEqual(report["applied"], ["valid"])

    def test_corrupt_ledger_prevents_all_decisions(self):
        self.decision("team-1", self.proposal("p1"))
        for raw in (b"{", b'{"team-1":1}', b'{"team-1":{},"team-1":{}}'):
            with self.subTest(raw=raw):
                self.ledger.write_bytes(raw)
                self.assertEqual(self.sync("import-decisions")[0], 1)
                self.assertEqual(self.record("p1")["status"], "pending")
                self.assertEqual(self.ledger.read_bytes(), raw)

    def test_interrupted_apply_resumes_with_same_decision_id(self):
        self.decision("team-1", self.proposal("p1"))
        write = goalie.write_proposal_sync_json

        def interrupted(path, value, **kwargs):
            if path.resolve() == self.queue.resolve() / "p1.json":
                raise OSError("interrupted")
            write(path, value, **kwargs)

        with mock.patch.object(goalie, "write_proposal_sync_json", side_effect=interrupted):
            self.assertEqual(self.sync("import-decisions")[0], 1)
        self.assertEqual(self.record("p1")["status"], "pending")
        self.assertEqual(self.sync("import-decisions")[1]["applied"], ["team-1"])
        self.assertEqual(self.sync("import-decisions")[1]["skipped"], ["team-1"])

    def test_conflict_can_apply_after_proposal_appears(self):
        row = self.proposal("p1")
        self.decision("team-1", row)
        (self.queue / "p1.json").unlink()
        self.assertEqual(self.sync("import-decisions")[1]["conflicts"], ["team-1"])
        self.proposal("p1")
        self.assertEqual(self.sync("import-decisions")[1]["applied"], ["team-1"])
        self.assertEqual(json.loads(self.ledger.read_bytes())["team-1"]["result"], "applied")

    def test_applying_ledger_recovers_applied_decision(self):
        row = self.proposal("p1", status="approved",
                            decision=dict(at="2026-12-08T09:05:00+09:00", by="teams:user", reason="確認済み"))
        path = self.decision("team-1", row)
        value = json.loads(path.read_bytes())
        self.write_json(self.ledger, {"team-1": dict(hash=goalie.proposal_sync_hash(value),
                                                     proposal_id="p1", decision="approve", result="applying")})
        self.assertEqual(self.sync("import-decisions")[1]["applied"], ["team-1"])
        self.assertEqual(json.loads(self.ledger.read_bytes())["team-1"]["result"], "applied")

    def test_lock_contention(self):
        with mock.patch.object(goalie, "LOCK_WAIT_SEC", 0), goalie.locked(self.d):
            for operation in ("export", "import-decisions"):
                code, report = self.sync(operation)
                self.assertEqual(code, 3)
                self.assertFalse(any(report.values()))

    def test_cli_help_and_invalid_paths(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(goalie.main(["proposal", "--help"]), 0)
        self.assertIn("export|import-decisions", output.getvalue())
        for operation, option in (("export", "--outbox"), ("import-decisions", "--inbox")):
            self.assertEqual(run("proposal", operation, "--dir", str(self.tmp_path("missing")),
                                 option, str(self.inbox))[0], 2)
        self.inbox.rmdir()
        self.assertEqual(self.sync("import-decisions")[0], 2)

    def test_symlinks_are_rejected(self):
        target = self.tmp_path("target.json")
        target.write_text("{}", encoding="utf-8")
        link = self.queue / "p3.json"
        try:
            link.symlink_to(target)
        except (NotImplementedError, OSError) as error:
            self.skipTest(f"symlink unavailable: {error}")
        self.outbox.mkdir()
        (self.outbox / "p1.proposal.json").symlink_to(target)
        row = self.proposal("p1")
        code, report = self.sync("export")
        self.assertEqual(code, 1)
        self.assertEqual(report["invalid"], [link.name])
        self.assertEqual(report["conflicts"], ["p1"])
        (self.inbox / "linked.decision.json").symlink_to(target)
        self.decision("valid", row)
        self.ledger.symlink_to(target)
        self.assertEqual(self.sync("import-decisions")[0], 1)
        self.assertEqual(self.record("p1")["status"], "pending")
        self.ledger.unlink()
        code, report = self.sync("import-decisions")
        self.assertEqual(code, 1)
        self.assertEqual(report["invalid"], ["linked.decision.json"])
        self.assertEqual(report["applied"], ["valid"])
        self.assertEqual(target.read_text(encoding="utf-8"), "{}")
        moved = self.queue.with_name("moved-proposals")
        self.queue.rename(moved)
        self.queue.symlink_to(moved, target_is_directory=True)
        for operation in ("export", "import-decisions"):
            self.assertEqual(self.sync(operation)[0], 1)


class IntakeProposalSyncTests(SyncBase):
    """非共有になった投稿に基づく提案は、記録済みの区分が共有でも共有先へ出さない。"""

    def setUp(self):
        super().setUp()
        from intake_fixtures import configure, post_file, thread_file
        self.post_file = post_file
        self.public = self.tmp_path("aggregated")
        self.private = self.tmp_path("aggregated-private")
        self.public.mkdir()
        self.private.mkdir()
        thread_file(self.private, "heartbeat.md", [], count=0)
        configure(self.d, [self.public], [self.private])
        for key in ("a", "b"):
            post_file(self.public, f"{key}.md", id=key)

    def intake_proposal(self, ident, key, **changes):
        import intake
        digest = intake.guard_snapshot(self.d)["items"][f"teams:general:{key}"]["content_hash"]
        evidence = [{"source_path": str(self.public / f"{key}.md"), "kind": "info_due_soon",
                     "content_hash": digest, "locations": [f"teams:general:{key}"], "signal_id": "s" + key,
                     "roots": [{"collector": "info_intake", "root": str(self.public)}]}]
        return self.proposal(ident, evidence=evidence, visibility="public", **changes)

    def make_private(self, key):
        # 共有の置き場に非共有の宣言が入った（誤配置）。共有側のコピーは読まれない。
        self.post_file(self.public, f"{key}.md", id=key, visibility="private")

    def move_private(self, key):
        (self.public / f"{key}.md").unlink()
        self.post_file(self.private, f"{key}.md", id=key, visibility="private")

    def test_version_and_incomplete_evidence(self):
        row = self.intake_proposal("p1", "a")
        self.post_file(self.public, "a.md", id="a", body="更新")
        self.assertEqual(self.sync("export")[1]["skipped"], ["p1"])
        del row["evidence"][0]["content_hash"]
        self.assertEqual(goalie.proposal_sources(self.d, row)[1], "stale")
        self.write_json(self.queue / "p1.json", row)
        for action, expected in (("approve", 1), ("reject", 0)):
            code, _ = run("proposal", action, "p1", "--dir", str(self.d), "--reason", "確認")
            self.assertEqual(code, expected)
        del row["evidence"][0]["locations"]
        self.assertEqual(goalie.proposal_sources(self.d, row)[1], "missing")

    def test_export_withdraws_proposal_after_post_turns_private(self):
        self.intake_proposal("p1", "a")
        self.intake_proposal("p2", "b")
        self.assertEqual(self.sync("export")[1]["exported"], ["p1", "p2"])
        self.make_private("a")
        (self.public / "b.md").unlink()
        code, report = self.sync("export")
        self.assertEqual(report["exported"], [])
        self.assertEqual(sorted(report["skipped"]), ["p1", "p2"])
        self.assertFalse((self.outbox / "p1.proposal.json").exists())
        self.assertEqual(self.record("p1")["visibility"], "private")
        # 欠落は判定の保留。書き出し済みのファイルも区分も変えない。
        self.assertTrue((self.outbox / "p2.proposal.json").exists())
        self.assertEqual(self.record("p2")["visibility"], "public")
        self.post_file(self.public, "b.md", id="b")
        self.assertEqual(self.sync("export")[1]["skipped"], ["p1", "p2"])
        self.assertFalse((self.outbox / "p1.proposal.json").exists())

    def test_export_keeps_unrelated_outbox_file(self):
        self.intake_proposal("p1", "a")
        self.outbox.mkdir()
        other = self.outbox / "p1.proposal.json"
        other.write_text(json.dumps({"proposal_id": "p9"}), encoding="utf-8")
        self.make_private("a")
        self.assertEqual(self.sync("export")[1]["skipped"], ["p1"])
        self.assertTrue(other.exists())

    def test_teams_approval_is_not_applied_after_post_turns_private(self):
        row = self.intake_proposal("p1", "a")
        self.decision("team-1", row)
        self.make_private("a")
        self.assertEqual(self.sync("import-decisions")[1]["conflicts"], ["team-1"])
        record = self.record("p1")
        self.assertEqual((record["status"], record["visibility"]), ("pending", "private"))
        self.assertNotIn("decision_conflict", record)

    def test_teams_rejection_applies_and_records_private(self):
        row = self.intake_proposal("p1", "a")
        self.decision("team-1", row, decision="reject")
        self.make_private("a")
        self.assertEqual(self.sync("import-decisions")[1]["applied"], ["team-1"])
        record = self.record("p1")
        self.assertEqual((record["status"], record["visibility"]), ("rejected", "private"))

    def test_teams_approval_waits_for_missing_post(self):
        row = self.intake_proposal("p1", "a")
        self.decision("team-1", row)
        moved = (self.public / "a.md").read_bytes()
        (self.public / "a.md").unlink()
        self.assertEqual(self.sync("import-decisions")[1]["conflicts"], ["team-1"])
        record = self.record("p1")
        self.assertEqual(record["status"], "pending")
        self.assertNotIn("decision_conflict", record)
        (self.public / "a.md").write_bytes(moved)
        self.assertEqual(self.sync("import-decisions")[1]["applied"], ["team-1"])
        self.assertEqual(self.record("p1")["status"], "approved")

    def test_local_decision_records_private(self):
        self.intake_proposal("p1", "a")
        self.intake_proposal("p2", "b")
        self.move_private("a")
        code, out = run("proposal", "approve", "p1", "--dir", str(self.d), "--reason", "確認")
        self.assertEqual(code, 0)
        self.assertIn("非共有", out)
        record = self.record("p1")
        self.assertEqual((record["status"], record["visibility"]), ("approved", "private"))
        (self.public / "b.md").unlink()
        code, _ = run("proposal", "approve", "p2", "--dir", str(self.d), "--reason", "確認")
        self.assertEqual(code, 1)
        self.assertEqual(self.record("p2")["status"], "pending")
        code, _ = run("proposal", "reject", "p2", "--dir", str(self.d), "--reason", "不要")
        self.assertEqual(code, 0)
        self.assertEqual(self.record("p2")["status"], "rejected")
