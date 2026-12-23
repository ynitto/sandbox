"""README の手作業による移行を確かめる。"""

import contextlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import goalie  # noqa: E402


class MigrationGuideTest(unittest.TestCase):
    def run_cli(self, folder, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = goalie.main([*argv, "--dir", str(folder)])
        return code, out.getvalue(), err.getvalue()

    def test_manual_migration(self):
        for with_history in (False, True):
            with self.subTest(with_history=with_history), tempfile.TemporaryDirectory() as tmp:
                self.check_migration(Path(tmp) / "goal", with_history)

    def check_migration(self, folder, with_history):
        ts = 1796292000
        subject = "見積りを確定する"
        goalie.init_goal(folder, "見積り", ts)
        (folder / "goal.md").write_text(f"# {subject}\n", encoding="utf-8")
        state = goalie.load_state(folder)
        state["questions"].append({"id": "q1", "text": "金額を確認しますか"})
        event = goalie.put_event(folder, state, {"from": "human", "text": "先方から連絡あり"}, ts)
        goalie.save_state(folder, state)
        goalie.append_journal(folder, {"kind": "test", "text": "旧配置で記録した行"}, ts)
        journal = (folder / "journal.jsonl").read_bytes()
        policy = (folder / "policy.json").read_bytes()

        for argv in (("goal", "init", "--workspace"), ("work", "cycle"), ("work", "list")):
            code, _, err = self.run_cli(folder, *argv)
            self.assertEqual(code, goalie.EXIT_USAGE)
            self.assertIn("旧形式の目標フォルダからワークスペースへの移行（手作業）", err)

        old = folder / "_old"
        old.mkdir()
        for name in ("goal.md", "state.json", "inbox", "outbox", "notes", "journal.jsonl",
                     ".goalie/state-events.jsonl"):
            (folder / name).rename(old / Path(name).name)

        code, _, err = self.run_cli(folder, "goal", "init", "--workspace", "--name", "見積り")
        self.assertEqual(code, goalie.EXIT_OK, err)
        self.assertEqual((folder / "policy.json").read_bytes(), policy)

        work = folder / ".goalie/works/w1"
        work.mkdir()
        for name in ("state.json", "journal.jsonl", "inbox", "outbox", "notes"):
            source = old / name
            if source.is_dir():
                shutil.copytree(source, work / name)
            else:
                shutil.copy2(source, work / name)
        state = json.loads((work / "state.json").read_text(encoding="utf-8"))
        state.update(work_id="w1", name="見積り", workspace="見積り",
                     request=(old / "goal.md").read_text(encoding="utf-8").removeprefix("# ").strip(),
                     done_condition="先方の確認済み", source="human", label=None, issue=None,
                     intake={"status": "skipped", "question": None}, seen_comment_ids=[])
        (work / "state.json").write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        if with_history:
            history = work / "state-events.jsonl"
            shutil.copy2(old / history.name, history)
            snapshot = {"v": 1, "at": goalie.iso(ts), "op": "snapshot", "state": state}
            with history.open("a", encoding="utf-8") as f:
                f.write(json.dumps(snapshot, ensure_ascii=False) + "\n")

        code, out, err = self.run_cli(folder, "goal", "show")
        self.assertEqual(code, goalie.EXIT_OK, err)
        self.assertIn("索引に無い仕事フォルダ: w1（次の work add で索引へ復元されます）", out)
        self.assertEqual(goalie.load_index(folder)["works"], {})

        code, out, err = self.run_cli(folder, "work", "add", "移行の確認")
        self.assertEqual(code, goalie.EXIT_OK, err)
        self.assertEqual(out.strip(), "w2")
        index = goalie.load_index(folder)
        self.assertEqual(index["works"]["w1"]["summary"], subject)
        self.assertEqual(index["works"]["w2"]["summary"], "移行の確認")

        code, out, err = self.run_cli(folder, "goal", "show")
        self.assertEqual(code, goalie.EXIT_OK, err)
        self.assertIn(f"w1  [active]  {subject}", out)
        self.assertIn("w2  [active]  移行の確認", out)
        self.assertIn("返事待ちの質問: 1 件", out)
        self.assertIn("届いている出来事: 1 件", out)
        self.assertNotIn("索引に無い仕事フォルダ", out)
        self.assertEqual(goalie.load_work_state(work), state)
        self.assertTrue((work / "inbox" / event.name).is_file())
        self.assertEqual((work / "journal.jsonl").read_bytes(), journal)
