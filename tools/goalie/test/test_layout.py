"""ハブの .goalie の置き場所（config・ledger・queue・log）と、ウィザードの「移行」を確かめる。"""
import contextlib
import io
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

import test_discovery_workspace as workspace
import test_stages
import goalie
import layout
import obsidian_frontend as ob
import runner
import stages


class LayoutTests(unittest.TestCase):
    setUp = workspace.WorkspaceDiscoveryTests.setUp
    save_policy = workspace.WorkspaceDiscoveryTests.save_policy
    queue = workspace.WorkspaceDiscoveryTests.queue
    install = test_stages.RunTests.install
    run_goalie = test_stages.RunTests.run_goalie

    def migrate(self, back=False):
        moves = layout.plan(self.ws, back=back)
        self.assertEqual(layout.problems(self.ws, moves, busy=lambda path: False), [])
        return layout.apply(self.ws, moves, back=back)

    def test_apply_preserves_pending_ledger(self):
        ledger = self.ws / layout.WORK / layout.MIGRATING
        layout._write_json(ledger, {"entries": []})
        before = ledger.read_bytes()
        with self.assertRaises(FileExistsError):
            layout.apply(self.ws, [])
        self.assertEqual(ledger.read_bytes(), before)

    def test_marker_write_ignores_preexisting_temp_link(self):
        victim = self.ws / "keep"
        victim.write_bytes(b"keep")
        tmp = self.ws / layout.WORK / "layout.json.tmp"
        tmp.parent.mkdir(exist_ok=True)
        tmp.symlink_to(victim)
        layout.apply(self.ws, [])
        self.assertEqual(victim.read_bytes(), b"keep")

    def test_migration_rejects_linked_destination(self):
        source = layout.old_path(self.ws, "events.json")
        source.parent.mkdir(exist_ok=True)
        source.write_bytes(b"{}")
        (source.parent / "ledger").symlink_to(self.ws, target_is_directory=True)
        moves = layout.plan(self.ws)
        self.assertTrue(layout.problems(self.ws, moves))
        with self.assertRaises(ValueError):
            layout.apply(self.ws, moves)
        self.assertTrue(source.exists())

    def test_resume_rejects_unrelated_target(self):
        source = layout.old_path(self.ws, "schedule.json")
        source.parent.mkdir(exist_ok=True)
        source.write_bytes(b"{}")
        entry = {"name": source.name, "source": ".goalie/schedule.json", "target": "unrelated", "done": False,
                 "digest": layout.digest(source)}
        layout._write_json(source.parent / layout.MIGRATING, {"version": 1, "back": False, "entries": [entry]})
        with self.assertRaises(ValueError):
            layout.resume(self.ws)
        self.assertTrue(source.exists())

    def test_rollback_after_marker_write_restores_old_layout(self):
        layout.apply(self.ws, [])
        layout._write_json(self.ws / layout.WORK / layout.MIGRATING, {"version": 1, "back": False, "entries": []})
        layout.rollback(self.ws)
        self.assertFalse(layout.migrated(self.ws))

    def test_resume_reverse_clears_marker_after_interruption(self):
        layout.apply(self.ws, [])
        layout._write_json(self.ws / layout.WORK / layout.MIGRATING, {"version": 1, "back": True, "entries": []})
        layout.resume(self.ws)
        self.assertFalse(layout.migrated(self.ws))

    def test_old_place_until_the_wizard_moves_it(self):
        self.assertEqual(layout.place(self.ws, "obsidian.json"), self.ws / ".goalie/obsidian.json")
        self.assertEqual(layout.at(self.ws, ".goalie/events/x.json"), self.ws / ".goalie/events/x.json")
        self.assertEqual(layout.at(self.ws, ".goalie/state.json"), self.ws / ".goalie/state.json")   # 表に無いものはそのまま
        layout.apply(self.ws, [])
        self.assertTrue(layout.migrated(self.ws))
        self.assertEqual(layout.place(self.ws, "obsidian.json"), self.ws / ".goalie/config/obsidian.json")
        self.assertEqual(layout.at(self.ws, ".goalie/events/x.json"), self.ws / ".goalie/ledger/events/x.json")
        self.assertEqual(layout.place(self.ws, "event-inbox"), self.ws / ".goalie/queue/event-inbox")
        self.assertEqual(layout.place(self.ws, "tool-directives.jsonl"), self.ws / ".goalie/ledger/tool-directives.jsonl")
        with self.assertRaises(KeyError):
            layout.place(self.ws, "state.json")

    def test_invalid_marker_stops_run_batch_and_vault_without_recreating_old_ledgers(self):
        self.install()
        self.assertEqual(self.run_goalie()[0], 0)
        self.migrate()
        marker = self.ws / layout.WORK / layout.MARKER
        before = {name: layout.digest(layout.new_path(self.ws, name)) for name in layout.PLACES
                  if layout.new_path(self.ws, name).exists()}
        for broken in (b"{", b"{}", b'{"version":1}', b'{"version":3}', b'{"version":true}', b'{"version":2.0}'):
            with self.subTest(broken=broken):
                marker.write_bytes(broken)
                code, err = self.run_goalie()
                self.assertEqual(code, 3, err)
                self.assertIn("layout.json", err)
                with contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(goalie.main(["batch", "--dir", str(self.ws)]), 3)
                    self.assertEqual(goalie.main(["vault", "export", "--dir", str(self.ws)]), 3)
                self.assertEqual(marker.read_bytes(), broken)
                for name in layout.PLACES:
                    self.assertFalse(layout.old_path(self.ws, name).exists(), name)
                for name, digest in before.items():
                    self.assertEqual(layout.digest(layout.new_path(self.ws, name)), digest, name)
        marker.write_bytes(b'\xef\xbb\xbf{"version":2}\r\n')
        self.assertEqual(self.run_goalie()[0], 0)

    def test_wizard_refuses_unknown_marker_without_moving_files(self):
        import system_setup
        self.install()
        self.migrate()
        marker = self.ws / layout.WORK / layout.MARKER
        marker.write_text('{"version":3}', encoding="utf-8")
        with patch.object(system_setup, "ask_path", return_value=self.ws), \
                patch("builtins.input", side_effect=AssertionError("must not offer migration")), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(system_setup.migrate_layout(system_setup.Options()), 1)
        self.assertIn("layout.json", err.getvalue())
        self.assertTrue(layout.new_path(self.ws, "obsidian.json").exists())
        self.assertFalse(layout.old_path(self.ws, "obsidian.json").exists())
        self.assertEqual(marker.read_text(encoding="utf-8"), '{"version":3}')

    def test_migrated_hub_keeps_running_and_writes_only_the_new_places(self):
        import posts
        import posts_fixtures as fixtures
        self.install()
        inbox_root = (self.root / "aggregated").resolve()
        inbox_root.mkdir(parents=True)
        fixtures.configure(self.ws, public=[inbox_root])
        note = ob.event_link(self.ws, "n1", "通知", "受け箱で依頼が滞留しています")
        code, err = self.run_goalie()
        self.assertEqual(code, 0, err)
        before = {name for name in layout.PLACES if (self.ws / ".goalie" / name).exists()}
        self.assertTrue({"obsidian.json", "schedule.json", "events", "event-inbox"} <= before, before)
        moved = self.migrate()
        self.assertEqual(len(moved), len(before))
        for name in before:
            self.assertFalse((self.ws / ".goalie" / name).exists(), name)
            self.assertTrue(layout.new_path(self.ws, name).exists(), name)
        # 移した後も同じハブとして動き、旧の場所にファイルを作り直さない。
        self.assertEqual(ob.event_link(self.ws, "n1", "通知", "受け箱で依頼が滞留しています"), note)
        self.assertEqual(posts.read_roots(self.ws), {"public": [inbox_root], "private": []})   # goalie.json は動かさない
        code, err = self.run_goalie()
        self.assertEqual(code, 0, err)
        self.assertIn("run: vault-import 成功", err)
        for name in layout.PLACES:
            self.assertFalse((self.ws / ".goalie" / name).exists(), f"旧の場所に {name} ができた")
        data = stages.load(self.ws)
        self.assertEqual(data["stages"]["vault-export"]["state"], "成功")
        # 元に戻すと旧の場所で動く。
        self.migrate(back=True)
        self.assertFalse(layout.migrated(self.ws))
        self.assertTrue((self.ws / ".goalie/obsidian.json").is_file())
        code, err = self.run_goalie()
        self.assertEqual(code, 0, err)

    def test_refuses_when_both_places_exist_or_a_lock_is_held(self):
        self.install()
        new = layout.new_path(self.ws, "obsidian.json")
        new.parent.mkdir(parents=True)
        new.write_text("{}", encoding="utf-8")
        moves = layout.plan(self.ws)
        found = layout.problems(self.ws, moves, busy=lambda path: False)
        self.assertTrue(any("obsidian.json が移し先にもあります" in line for line in found), found)
        new.unlink()
        lock = self.ws / ".goalie/batch.lock"
        lock.write_text("", encoding="utf-8")
        found = layout.problems(self.ws, layout.plan(self.ws), busy=lambda path: path == lock)
        self.assertTrue(any("batch.lock を使っている処理があります" in line for line in found), found)

    def test_a_failed_move_puts_everything_back(self):
        self.install()
        self.run_goalie()
        moves = layout.plan(self.ws)
        real = os.replace
        calls = []

        def flaky(source, target):
            calls.append(source)
            if len(calls) == 2:
                raise OSError("disk full")
            return real(source, target)

        with patch.object(layout.os, "replace", side_effect=flaky):
            with self.assertRaises(OSError):
                layout.apply(self.ws, moves)
        self.assertFalse(layout.migrated(self.ws))
        for name, source, target in moves:
            self.assertTrue(source.exists(), name)
            self.assertFalse(target.exists(), name)

    def test_stopped_midway_blocks_normal_work_until_resumed_or_rolled_back(self):
        self.install()
        self.run_goalie()
        before = {name: layout.digest(layout.old_path(self.ws, name)) for name, _s, _t in layout.plan(self.ws)}
        moves = layout.plan(self.ws)
        real = os.replace
        calls = []

        def killed(source, target):
            calls.append(source)
            if len(calls) == 3:          # 2 件を移した直後に強制停止（例外で巻き戻しもさせない）
                raise SystemExit(9)
            return real(source, target)

        with patch.object(layout.os, "replace", side_effect=killed), \
                patch.object(layout, "_undo", side_effect=OSError("killed")):
            with self.assertRaises(SystemExit):
                layout.apply(self.ws, moves)
        self.assertTrue(layout.migrating(self.ws))
        # Dagu が起動しても、毎分の処理とバッチはどちらの場所にも書かずに止まる。
        code, err = self.run_goalie()
        self.assertEqual(code, 3, err)
        self.assertIn("移行の途中", err)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(goalie.main(["batch", "--dir", str(self.ws)]), 3)
            self.assertEqual(goalie.main(["vault", "export", "--dir", str(self.ws)]), 3)
        # 再開すると最後まで移り、中身は移す前と同じ。
        layout.resume(self.ws)
        self.assertTrue(layout.migrated(self.ws))
        self.assertFalse(layout.migrating(self.ws))
        for name, value in before.items():
            self.assertEqual(layout.digest(layout.new_path(self.ws, name)), value, name)
        code, err = self.run_goalie()
        self.assertEqual(code, 0, err)

    def test_stopped_midway_can_be_rolled_back(self):
        self.install()
        self.run_goalie()
        moves = layout.plan(self.ws)
        real = os.replace
        calls = []

        def killed(source, target):
            calls.append(source)
            if len(calls) == 2:
                raise SystemExit(9)
            return real(source, target)

        with patch.object(layout.os, "replace", side_effect=killed), \
                patch.object(layout, "_undo", side_effect=OSError("killed")):
            with self.assertRaises(SystemExit):
                layout.apply(self.ws, moves)
        layout.rollback(self.ws)
        self.assertFalse(layout.migrating(self.ws))
        self.assertFalse(layout.migrated(self.ws))
        for name, source, _target in moves:
            self.assertTrue(source.exists(), name)
        code, err = self.run_goalie()
        self.assertEqual(code, 0, err)

    def test_wizard_migrate_menu_backs_up_and_moves(self):
        import system_setup
        from wizard_options import parse

        self.install()
        self.run_goalie()
        answers = iter([str(self.ws), "y"])
        out = io.StringIO()
        with patch("builtins.input", side_effect=lambda prompt="": next(answers)), \
                patch.object(layout, "lock_held", return_value=False), contextlib.redirect_stdout(out):
            code = system_setup.migrate_layout(parse([]))
        self.assertEqual(code, 0, out.getvalue())
        self.assertTrue(layout.migrated(self.ws))
        self.assertIn(".goalie/obsidian.json → .goalie/config/obsidian.json", out.getvalue())
        backup, = (self.ws / ".goalie/backups").glob("layout-*.zip")
        import zipfile
        with zipfile.ZipFile(backup) as bundle:
            self.assertIn(".goalie/obsidian.json", bundle.namelist())
        # 2 回目は戻す（中止を選べば何も変えない）。
        answers = iter([str(self.ws), "n"])
        with patch("builtins.input", side_effect=lambda prompt="": next(answers)), \
                patch.object(layout, "lock_held", return_value=False), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(system_setup.migrate_layout(parse([])), 130)
        self.assertTrue(layout.migrated(self.ws))


if __name__ == "__main__":
    unittest.main()
