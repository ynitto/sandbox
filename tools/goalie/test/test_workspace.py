"""ワークスペースの初期化と、仕事の登録・一覧・保管を確かめる。"""

from __future__ import annotations

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import goalie  # noqa: E402


ISSUE_URL = "https://gitlab.example/g/p/-/issues/3"
ISSUE_JSON = '{"project": "g/p", "iid": 3}'


class WorkspaceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Path(tmp.name) / "workspace"
        self.assertEqual(self.run_cli("goal", "init", "--workspace", "--name", "作業場")[0], 0)

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = goalie.main([*argv, "--dir", str(self.ws)])
        return code, out.getvalue().strip(), err.getvalue().strip()

    def add(self, text, *options):
        code, out, err = self.run_cli("work", "add", *options, text)
        self.assertEqual(code, 0, err)
        return out

    def folder(self, work_id):
        return goalie.work_dir(self.ws, work_id)

    def change_state(self, work_id, **changes):
        folder = self.folder(work_id)
        with goalie.locked(folder):
            state = goalie.load_state(folder)
            state.update(changes)
            goalie.save_state(folder, state)

    def test_init(self):
        workspace = goalie.read_json(self.ws / ".goalie/workspace.json", None)
        self.assertEqual(workspace, {"format": 1, "name": "作業場", "created": workspace["created"], "wakes": {}})
        self.assertEqual(goalie.load_index(self.ws), {"next": 1, "works": {}})
        policy = goalie.read_json(self.ws / "policy.json", None)
        self.assertEqual(policy["workspace_wake_per_day"], 0)
        self.assertEqual(policy["delegation"], {"ask_auto_follow_hours": 0, "precedent_limit": 3})
        self.assertEqual({p.name for p in (self.ws / ".copilot-jobs").iterdir()},
                         {"pending", "running", "dispatched", "done", "results", "tmp"})
        self.assertTrue((self.ws / ".goalie/works").is_dir())
        self.assertEqual(self.run_cli("goal", "init", "--workspace")[0], 2)

    def test_init_rejects_workspace_as_goal(self):
        code, _, err = self.run_cli("goal", "init")
        self.assertEqual(code, goalie.EXIT_USAGE)
        self.assertIn("既にワークスペース", err)
        self.assertFalse((self.ws / "state.json").exists())

    def test_init_rejects_goal_as_workspace(self):
        self.ws = self.ws.with_name("goal")
        self.assertEqual(self.run_cli("goal", "init")[0], 0)
        code, _, err = self.run_cli("goal", "init", "--workspace")
        self.assertEqual(code, goalie.EXIT_USAGE)
        self.assertIn("既に目標のフォルダ", err)
        self.assertFalse(goalie.is_workspace(self.ws))

    def test_add_creates_numbered_records_and_uses_workspace_policy(self):
        self.assertEqual(self.add("  最初の依頼  "), "w1")
        self.assertEqual(self.add("次の依頼", "--done", "確認済み"), "w2")
        index = goalie.load_index(self.ws)
        self.assertEqual(index["next"], 3)
        self.assertEqual(index["works"]["w1"]["summary"], "最初の依頼")
        for work_id, status in (("w1", "pending"), ("w2", "skipped")):
            folder = self.folder(work_id)
            self.assertTrue(goalie.is_work_unit(folder))
            self.assertEqual(goalie.workspace_root(folder), self.ws)
            for name in ("inbox", "outbox", "notes", "inflight"):
                self.assertTrue((folder / name).is_dir())
            for name in ("state.json", "state-events.jsonl"):
                self.assertTrue((folder / name).is_file())
            self.assertEqual(goalie.load_state(folder)["intake"], {"status": status, "question": None})
        goalie.write_json(self.ws / "policy.json", {"wake_per_day": 3})
        self.assertEqual(goalie.load_policy(self.folder("w1"))["wake_per_day"], 3)

    def test_invalid_requests(self):
        for text in ("", "  ", "一行目\n二行目", "依頼\n"):
            with self.subTest(text=text):
                code, _, err = self.run_cli("work", "add", text)
                self.assertEqual(code, 2)
                self.assertIn("一行", err)
        self.assertEqual(goalie.load_index(self.ws)["next"], 1)

    def test_intake_overrides(self):
        self.add("定型業務", "--source", "routine")
        self.add("確認する業務", "--source", "routine", "--intake")
        self.add("確認を省く依頼", "--no-intake")
        for work_id, status in (("w1", "skipped"), ("w2", "pending"), ("w3", "skipped")):
            self.assertEqual(goalie.load_state(self.folder(work_id))["intake"]["status"], status)

    def test_invalid_sources(self):
        for source, message in (("reservation", "--reservation-file"), ("other", "--source")):
            with self.subTest(source=source):
                code, _, err = self.run_cli("work", "add", "依頼", "--source", source)
                self.assertEqual(code, goalie.EXIT_USAGE)
                self.assertIn(message, err)
        self.assertEqual(goalie.load_index(self.ws)["works"], {})

    def test_bind_and_archive_reject_malformed_work_id(self):
        for operation, options in (("bind", ("--issue", ISSUE_JSON)), ("archive", ())):
            with self.subTest(operation=operation):
                code, _, err = self.run_cli("work", operation, "--id", "w0", *options)
                self.assertEqual(code, goalie.EXIT_USAGE)
                self.assertIn("仕事 ID の形式が不正", err)

    def test_issue_deduplication(self):
        self.assertEqual(self.add("最初の依頼", "--issue", ISSUE_URL), "w1")
        out = self.add("重複", "--issue", ISSUE_JSON)
        self.assertTrue(out.startswith("w1"))
        self.assertIn("既に", out)
        self.assertEqual(goalie.load_index(self.ws)["next"], 2)
        self.assertEqual(goalie.parse_issue_ref(ISSUE_JSON), {"project": "g/p", "iid": 3, "url": None})
        for value in ("https://gitlab.example/g/p/-/issues/0", '{"project":"g/p","iid":true}', "不正"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                goalie.parse_issue_ref(value)

    def test_bind(self):
        self.add("結び付ける依頼")
        self.add("別の依頼")
        self.assertEqual(self.run_cli("work", "bind", "--id", "w1", "--issue", ISSUE_JSON)[0], 0)
        state = goalie.load_state(self.folder("w1"))
        entry = goalie.load_index(self.ws)["works"]["w1"]
        self.assertEqual(state["issue"], entry["issue"])
        self.assertEqual(state["issue_state"], "open")
        self.assertEqual(entry["issue_state"], "open")
        different = ISSUE_URL.replace("/3", "/4")
        self.assertEqual(self.run_cli("work", "bind", "--id", "w1", "--issue", different)[0], 2)
        self.assertEqual(self.run_cli("work", "bind", "--id", "w2", "--issue", ISSUE_URL)[0], 2)

    def test_list_and_status(self):
        self.add("ふたつの確認", "--label", "見積り", "--issue", ISSUE_URL)
        for n in range(2, 11):
            self.add(f"依頼 {n}")
        self.change_state("w1", questions=[{"question": "確認"}], approvals=[{"status": "pending"}],
                          inflight={"job": "試行"}, next_wake=1_800_000_000)
        goalie.write_json(self.folder("w1") / "inbox/event.json", {})
        self.change_state("w2", status="done")
        code, out, err = self.run_cli("work", "list")
        self.assertEqual(code, 0, err)
        self.assertEqual([line.split()[0] for line in out.splitlines()], [f"w{n}" for n in range(1, 11)])
        self.assertIn(f"w1  [active]  ふたつの確認（command・見積り・{ISSUE_URL}）", out)
        code, out, err = self.run_cli("goal", "show")
        self.assertEqual(code, 0, err)
        for part in ("作業場（仕事 10 件）", "w1  [active]", "返事待ちの質問: 1 件", "承認待ち: 1 件",
                     goalie.iso(1_800_000_000), "届いている出来事: 1 件", "取りかかり中: はい",
                     "ラベル別:", "見積り [active] 1 件", "状態別: active 10 件", "不整合: w2", ISSUE_URL):
            self.assertIn(part, out)

    def test_archive(self):
        self.add("保管する依頼")
        self.assertEqual(self.run_cli("work", "archive", "--id", "w1")[0], 2)
        self.change_state("w1", status="done")
        rename = Path.rename

        def check_rename(folder, destination):
            self.assertTrue((self.ws / ".goalie/lock").is_file())
            self.assertFalse((folder / "lock").exists())
            return rename(folder, destination)

        with patch.object(Path, "rename", check_rename):
            self.assertEqual(self.run_cli("work", "archive", "--id", "w1")[0], 0)
        entry = goalie.load_index(self.ws)["works"]["w1"]
        self.assertEqual((entry["storage"], entry["status"]), ("archive/w1", "done"))
        self.assertFalse(self.folder("w1").exists())
        archive = self.ws / ".goalie/archive/w1"
        self.assertTrue((archive / "state-events.jsonl").is_file())
        load_work_state = goalie.load_work_state

        def check_bind_lock(folder):
            self.assertEqual(folder, archive)
            self.assertTrue((folder / "lock").is_file())
            self.assertTrue((self.ws / ".goalie/lock").is_file())
            return load_work_state(folder)

        with patch.object(goalie, "load_work_state", side_effect=check_bind_lock) as load:
            self.assertEqual(self.run_cli("work", "bind", "--id", "w1", "--issue", ISSUE_JSON)[0], 0)
        load.assert_called_once_with(archive)
        state = goalie.load_state(archive)
        self.assertEqual((state["status"], state["issue_state"]), ("done", "open"))
        self.assertEqual(state["issue"], goalie.parse_issue_ref(ISSUE_JSON))
        self.assertFalse((archive / "lock").exists())
        code, out, err = self.run_cli("goal", "show")
        self.assertEqual(code, 0, err)
        self.assertIn("w1  [done]", out)
        self.assertNotIn("不整合", out)
        self.assertEqual(self.add("次の依頼"), "w2")

    def test_archive_retry_after_index_write_failure(self):
        work_id = self.add("保管する依頼")
        self.change_state(work_id, status="done")
        args = ("work", "archive", "--id", work_id)
        with patch.object(goalie, "save_index", side_effect=OSError("書き込み中断")):
            with self.assertRaises(OSError):
                self.run_cli(*args)
        entry = goalie.load_index(self.ws)["works"][work_id]
        self.assertEqual(entry["storage"], f"works/{work_id}")
        archive = self.ws / ".goalie/archive" / work_id
        self.assertEqual(goalie.load_state(archive)["status"], "done")
        self.assertFalse((archive / "lock").exists())
        self.assertEqual(self.run_cli(*args)[0], 0)
        self.assertEqual(self.run_cli(*args)[0], 0)
        self.assertEqual(goalie.load_index(self.ws)["works"][work_id]["storage"], f"archive/{work_id}")

    def test_registration_recovers_work_after_index_write_failure(self):
        save = goalie.save_index

        def interrupt(ws, index):
            if index["works"]:
                raise OSError("索引への書き込み中断")
            save(ws, index)

        issue = goalie.parse_issue_ref(ISSUE_JSON)
        with patch.object(goalie, "save_index", side_effect=interrupt), self.assertRaises(OSError):
            goalie.register_work(self.ws, "登録中の依頼", 1_800_000_000, issue=issue)
        self.assertEqual(goalie.load_index(self.ws), {"next": 2, "works": {}})
        self.assertIn("既に", self.add("再試行", "--issue", ISSUE_JSON))
        self.assertEqual(self.add("次の依頼"), "w2")

    def test_legacy_status(self):
        self.ws = self.ws.parent / "legacy"
        self.assertEqual(self.run_cli("goal", "init", "--name", "従来の目標")[0], 0)
        code, out, err = self.run_cli("goal", "show")
        self.assertEqual(code, 0, err)
        self.assertTrue(out.startswith("名前: 従来の目標\n状態: active\n"))
        self.assertIn("届いている出来事: 0 件", out)
        self.assertEqual(self.run_cli("work", "list")[0], 2)


if __name__ == "__main__":
    unittest.main()
