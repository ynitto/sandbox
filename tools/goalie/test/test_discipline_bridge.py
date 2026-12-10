"""作法フック（hookpack の discipline パック）との受け渡し: job 印を置き、台帳の要約を結果に写す。"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import runner as job  # noqa: E402
from test_dispatch import Base, call  # noqa: E402


class DisciplineBridgeTest(Base):
    def setUp(self):
        super().setUp()
        self.state = Path(self.tmp.name).resolve() / "hookpack"
        self.state.mkdir()
        (self.state / "profile.json").write_text('{"packs": {"discipline": {"mode": "quiet"}}}', encoding="utf-8")

    def enable(self) -> None:
        data = json.loads((self.box / "targets.json").read_text(encoding="utf-8"))
        data["discipline"] = {"state_dir": str(self.state)}
        (self.box / "targets.json").write_text(json.dumps(data), encoding="utf-8")

    def mark_file(self, folder: Path, job_id: str) -> Path:
        return self.state / "discipline" / "marks" / job.folder_key(folder) / f"{job_id}.json"

    def dispatch(self, *extra: str) -> str:
        code, out, _ = call("run", "--dir", str(self.hub), "--to", str(self.a), "--prompt", "月次報告", "--no-wait", *extra)
        self.assertEqual(code, 0)
        job_id = out.strip()
        self.next()
        self.handed(job_id)
        return job_id

    def test_without_the_pack_nothing_changes(self):
        job_id = self.dispatch()
        self.assertFalse((self.state / "discipline").exists())
        self.assertEqual(self.finish(job_id, note="done"), 0)
        self.assertNotIn("作業の記録", self.result(job_id))

    def test_mark_records_job_and_designated_machine(self):
        self.enable()
        job_id = self.dispatch("--machine", "monthly-report")
        mark = json.loads(self.mark_file(self.a, job_id).read_text(encoding="utf-8"))
        self.assertEqual((mark["job_id"], mark["machine"], mark["dir"]), (job_id, "monthly-report", str(self.a)))
        self.assertEqual(mark["box"], str(self.box.resolve()))
        self.assertFalse(any(self.a.iterdir()))   # 作業フォルダには何も書かない

    def test_finish_copies_ledger_summary_and_clears_mark(self):
        self.enable()
        job_id = self.dispatch()
        ledger = self.state / "discipline" / "ledgers" / job.folder_key(self.a) / "s1.json"
        ledger.parent.mkdir(parents=True)
        ledger.write_text(json.dumps({"job_id": job_id, "session": "s1", "updated": "2026-12-10T10:00:00",
                                      "summary": ["- ナレッジの検索: ltm-use", "- 作法の確認: 問題なし"]}),
                          encoding="utf-8")
        self.assertEqual(self.finish(job_id, note="done"), 0)
        result = self.result(job_id)
        self.assertIn("done\n\n## 作業の記録\n- ナレッジの検索: ltm-use\n- 作法の確認: 問題なし", result)
        self.assertFalse(self.mark_file(self.a, job_id).exists())

    def test_finish_without_ledger_says_hook_not_running(self):
        self.enable()
        job_id = self.dispatch()
        self.assertEqual(self.finish(job_id, note="done"), 0)
        self.assertIn("## 作業の記録\n- 作法の確認：フック未稼働", self.result(job_id))

    def test_stale_dispatch_also_clears_mark(self):
        self.enable()
        job_id = self.dispatch()
        job.expire_dispatched(self.box, 1e12, 1)
        self.assertIn("フック未稼働", self.result(job_id))
        self.assertFalse(self.mark_file(self.a, job_id).exists())

    def test_marks_are_per_job_so_another_hub_to_the_same_folder_is_kept(self):
        self.enable()
        other = "20261210-000000000001-abcdef-other-hub"
        job.write_job_mark(self.box, self.hub, other, {"to": str(self.a), "machine": "invoice"})
        job_id = self.dispatch("--machine", "monthly-report")
        self.assertTrue(self.mark_file(self.a, other).exists())     # 後から振っても前の印を上書きしない
        ledgers = self.state / "discipline" / "ledgers" / job.folder_key(self.a)
        ledgers.mkdir(parents=True)
        for session, owner, line in (("s1", job_id, "- 自分の記録"), ("s2", other, "- ほかの job の記録")):
            (ledgers / f"{session}.json").write_text(json.dumps({"job_id": owner, "session": session,
                                                                 "summary": [line]}), encoding="utf-8")
        self.assertEqual(self.finish(job_id, note="done"), 0)
        result = self.result(job_id)
        self.assertIn("- 自分の記録", result)
        self.assertNotIn("ほかの job の記録", result)
        self.assertFalse(self.mark_file(self.a, job_id).exists())
        other_mark = json.loads(self.mark_file(self.a, other).read_text(encoding="utf-8"))
        self.assertEqual((other_mark["job_id"], other_mark["machine"]), (other, "invoice"))

    def test_invalid_machine_name_is_rejected(self):
        code, _, err = call("run", "--dir", str(self.hub), "--to", str(self.a), "--prompt", "x", "--no-wait",
                            "--machine", "../evil")
        self.assertEqual(code, job.EXIT_USAGE)
        self.assertIn("マシン名", err)

    def test_auto_route_keeps_designated_machine(self):
        box = self.box
        job.ensure_box(box)
        choices = {"default": "a", "choices": {"a": {"dir": str(self.a), "description": "A"}}}
        job_id = job.submit(box, "x", to=job.AUTO, choices=choices, machine="monthly")
        self.next()
        self.assertEqual(job.route(box, job_id, "a"), "")
        self.assertEqual(job.job_meta(box, "pending", job_id)["machine"], "monthly")


if __name__ == "__main__":
    unittest.main()
