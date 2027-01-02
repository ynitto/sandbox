"""No Obsidian installation, plugin, network or real agent is needed."""
import hashlib
import json
import shutil
import contextlib
import io
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_discovery_workspace as workspace
import goalie
import runner
import obsidian_frontend as ob
import tool_directives as tools
from registration import register


class VaultTests(unittest.TestCase):
    setUp = workspace.WorkspaceDiscoveryTests.setUp
    save_policy = workspace.WorkspaceDiscoveryTests.save_policy
    queue = workspace.WorkspaceDiscoveryTests.queue
    reconcile = workspace.WorkspaceDiscoveryTests.reconcile

    def install(self):
        vault = self.root / "日本語 Vault"
        vault.mkdir()
        self.base = vault / "agent"
        ob.install(self.ws, vault)
        ob.doctor(self.ws)
        self.box = self.ws / runner.BOX_NAME
        runner.save_targets(self.box, dict(default="dev", targets={"dev": {"dir": str(self.sources)}}))

    def settings_vault(self, plugins=True):
        vault = self.root / "Vault"
        settings = vault / ".obsidian"
        settings.mkdir(parents=True)
        if plugins:
            for plugin in ("quickadd", "templater-obsidian"):
                (settings / "plugins" / plugin).mkdir(parents=True)
        return vault, settings

    def test_unchanged_boolean_fields_do_not_replace_open_note(self):
        path = self.root / "出来事.md"
        path.write_bytes(("---\nstatus: open\nstatus_at: old\nupdated_at: old\n"
                          "seen: false\npinned: true\n---\n本文\n").replace("\n", "\r\n").encode("utf-8-sig"))
        with path.open("rb"), patch.object(ob.os, "replace", side_effect=PermissionError):
            self.assertTrue(ob.Note(path).update(dict(status="open", seen=False, pinned=True)))
        self.assertTrue(ob.Note(path).update(dict(status="open", seen=True)))
        self.assertEqual(ob.Note(path).fields["seen"], "true")

    def test_zero_settle_reads_note_even_if_file_clock_is_ahead(self):
        self.install()
        path = self.base / "events" / "clock-skew.md"
        ob.create(path, {"note_type": "test"}, "body")
        with patch.object(ob.time, "time", return_value=path.stat().st_mtime - 0.01):
            self.assertIn(path, [note.path for note in ob.notes(self.base, "events", 0)])
            self.assertNotIn(path, [note.path for note in ob.notes(self.base, "events", 1)])

    def test_vault_normal_path_with_alternate_os_spelling(self):
        # Simulate the sole difference between a Windows 8.3 alias and
        # the same directory's long spelling without relying on NTFS policy.
        configured = self.root / "VAULT~1"
        canonical = self.root / "Vault with spaces"
        configured.mkdir()
        canonical.mkdir()
        original = Path.resolve

        def resolve(path, *args, **kwargs):
            if path == configured:
                return canonical
            if path.is_relative_to(configured):
                return canonical / path.relative_to(configured)
            return original(path, *args, **kwargs)

        with patch.object(Path, "resolve", resolve):
            self.assertEqual(ob.root({"vault": str(configured)}), canonical / "agent")

    @unittest.skipIf(os.name == "nt", "Windows junction is covered separately")
    def test_vault_root_and_agent_subfolder_cannot_be_symlinks(self):
        vault = self.root / "vault"
        vault.mkdir()
        link = self.root / "vault-link"
        link.symlink_to(vault, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "リンク"):
            ob.root({"vault": str(link)})
        (vault / "agent").symlink_to(self.root, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "リンク"):
            ob.root({"vault": str(vault)})

    @unittest.skipUnless(os.name == "nt", "requires a Windows junction")
    def test_vault_root_and_agent_subfolder_cannot_be_junctions(self):
        vault = self.root / "vault"
        vault.mkdir()
        target = self.root / "elsewhere"
        target.mkdir()
        for junction in (self.root / "vault-junction", vault / "agent"):
            proc = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J",
                                   str(junction), str(target)], capture_output=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.addCleanup(os.rmdir, junction)
            with self.assertRaisesRegex(ValueError, "リンク"):
                ob.root({"vault": str(junction if junction.parent == self.root else vault)})

    def test_home_turn_views(self):
        self.install()
        home = (self.base / "today.md").read_text(encoding="utf-8")
        self.assertIn("![[agent/requests.base#確認待ち]]", home)
        self.assertIn("![[agent/requests.base#エージェントの番]]", home)
        self.assertNotIn("![[agent/ideas.base#判定待ち]]", home)
        self.assertNotIn("![[agent/threads.base#未読]]", home)
        self.assertNotIn("![[agent/threads.base#動いているもの]]", home)
        self.assertNotIn("![[agent/events.base#方向性あり]]", home)
        self.assertIn("![[agent/threads.base#確認待ち]]", home)
        self.assertIn("![[agent/threads.base#エージェントの番]]", home)
        self.assertIn("> [!example]- 進行中", home)
        # 廃止した一覧は配らず、ホームからも指さない。
        self.assertNotIn("events", home)
        self.assertFalse((self.base / "events.base").exists())
        for name in ("requests", "threads"):
            views = (self.base / f"{name}.base").read_text(encoding="utf-8")
            for view in ("確認待ち", "エージェントの番"):
                self.assertRegex(views, rf"name: \"?{view}")
        self.assertIn("```tasks", home)
        self.assertLess(home.index("![[agent/requests.base#確認待ち]]"), home.index("進行中"))

    def test_pinned_templates(self):
        self.install()
        for name in ("依頼.md", "スレッド.md"):
            fields = ob.Note(self.base / "templates" / name).fields
            self.assertEqual(fields["pinned"], "false", name)
        panel = (self.base / "templates/判定.md").read_text(encoding="utf-8")
        self.assertIn("`INPUT[toggle:pinned]` 優先", panel)
        # 既存のチェックボックス型をそのまま使う（新しい欄の型を足さない）。
        types = {}
        ob.property_settings(types, "agent")
        self.assertEqual(types["types"]["pinned"], "checkbox")

    def test_settings_idempotent(self):
        vault, settings = self.settings_vault()
        ob.save(self.ws / ob.CONFIG, {"folder": "仕事"})
        result = ob.install(self.ws, vault)
        self.assertEqual(len(result["written"]), 5)
        choices = ob.read(settings / "plugins/quickadd/data.json")["choices"]
        self.assertEqual([c["id"] for c in choices], ["goalie-request", "goalie-thread", "goalie-excerpt"])
        self.assertEqual(choices[2]["templatePath"], "仕事/templates/抜粋依頼.md")
        self.assertEqual(choices[2]["folder"]["folders"], ["仕事/requests"])
        self.assertNotIn("VALUE", choices[2]["fileNameFormat"]["format"])
        self.assertEqual(choices[0]["templatePath"], "仕事/templates/依頼.md")
        self.assertEqual(choices[1]["folder"]["folders"], ["仕事/threads"])
        self.assertEqual(choices[0]["fileNameFormat"]["format"], "{{DATE:YYYYMMDD-HHmm}} {{VALUE:件名}}")
        templater = ob.read(settings / "plugins/templater-obsidian/data.json")
        self.assertEqual(templater["templates_folder"], "仕事/templates")
        self.assertEqual(templater["folder_templates"][1]["template"], "仕事/templates/スレッド.md")
        self.assertNotIn("trigger_on_file_creation_mode", templater)
        keys = ob.read(settings / "hotkeys.json")
        self.assertEqual(keys["quickadd:choice:goalie-excerpt"], [dict(modifiers=["Mod", "Alt"], key="E")])
        self.assertEqual(keys["quickadd:choice:goalie-thread"], [dict(modifiers=["Mod", "Alt"], key="T")])
        items = ob.read(settings / "bookmarks.json")["items"]
        self.assertEqual([i["path"] for i in items], ["仕事/today.md", "仕事/ideas.base"])
        self.assertLess(items[0]["ctime"], items[1]["ctime"])
        types = ob.read(settings / "types.json")["types"]
        self.assertEqual(len(types), 16)
        self.assertEqual(types["submit"], "checkbox")
        self.assertEqual(types["seen"], "checkbox")
        self.assertEqual(types["submit_seq"], "number")

        def snapshot():
            return {p: p.read_bytes() for p in settings.rglob("*.json")}

        before = snapshot()
        self.assertEqual(ob.doctor(self.ws), [])
        self.assertEqual(ob.install(self.ws, vault)["written"], [])
        self.assertEqual(snapshot(), before)

    def test_home_directory_collision_and_edited_home(self):
        vault, settings = self.settings_vault()
        home = vault / "agent/today.md"
        home.mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, "today.md"):
            ob.install(self.ws, vault)
        self.assertFalse((settings / "bookmarks.json").exists())
        home.rmdir()
        ob.install(self.ws, vault)
        current = home.read_bytes()
        edited = current + b"\nmy notes"
        home.write_bytes(edited)
        self.assertFalse(any("today.md" in w for w in ob.doctor(self.ws)))
        self.assertEqual(ob.install(self.ws, vault)["updated"], [])
        self.assertEqual(home.read_bytes(), edited)
        self.assertFalse(home.with_name("today.md.bak").exists())

    def test_legacy_home_migration_preserves_edits_and_moves_managed_bookmark(self):
        vault, settings = self.settings_vault()
        base = vault / "agent"
        base.mkdir()
        old = base / "今日.md"
        text = "# 古いホーム\n\n自分のメモ。\n"
        old.write_text(text, encoding="utf-8")
        bookmark = dict(type="file", path="agent/今日.md", title="今日（goalie）", ctime=123)
        ob.save(settings / "bookmarks.json", {"items": [bookmark]})
        ob.install(self.ws, vault)
        home = base / "today.md"
        self.assertEqual(home.read_text(encoding="utf-8"), text)
        self.assertEqual(old.read_text(encoding="utf-8"), text)
        first = ob.read(settings / "bookmarks.json")["items"][0]
        self.assertEqual(first, {**bookmark, "path": "agent/today.md"})

    def test_stale_templates_are_refreshed_with_backup(self):
        vault, _ = self.settings_vault()
        ob.install(self.ws, vault)
        base = vault / "agent"
        thread = base / "templates/スレッド.md"
        current = thread.read_bytes()
        note = base / "threads/会話.md"
        note.write_bytes(b"old thread note\n")
        old = b"---\nbutton: meta-bind\n---\n"
        thread.write_bytes(old)
        crlf = base / "requests.base"
        crlf.write_bytes(crlf.read_bytes().replace(b"\n", b"\r\n"))
        result = ob.install(self.ws, vault)
        self.assertEqual(result["updated"], ["templates/スレッド.md"])
        self.assertEqual(thread.read_bytes(), current)
        self.assertEqual(thread.with_name("スレッド.md.bak").read_bytes(), old)
        self.assertEqual(note.read_bytes(), b"old thread note\n")
        self.assertFalse(crlf.with_name("requests.base.bak").exists())
        self.assertEqual(list(base.rglob("*.tmp")), [])
        self.assertEqual(ob.install(self.ws, vault)["updated"], [])

        # 退避先が既にあれば、上書きも差し替えもせずに結果表示で知らせる。
        thread.write_bytes(b"second edit\n")
        result = ob.install(self.ws, vault)
        self.assertEqual(result["updated"], [])
        self.assertTrue(any("スレッド.md.bak" in s for s in result["skipped"]))
        self.assertTrue(any("スレッド.md.bak" in w for w in result["warnings"]))
        self.assertEqual(thread.read_bytes(), b"second edit\n")
        self.assertEqual(thread.with_name("スレッド.md.bak").read_bytes(), old)

    def test_interrupted_template_refresh_can_be_retried(self):
        vault, _ = self.settings_vault()
        ob.install(self.ws, vault)
        thread = vault / "agent/templates/スレッド.md"
        backup = thread.with_name("スレッド.md.bak")
        current, old = thread.read_bytes(), b"old template\n"
        thread.write_bytes(old)
        # Windows では、同期ソフトなどが開いているファイルは置き換えられない。
        with patch.object(ob.os, "replace", side_effect=PermissionError("使用中")):
            with self.assertRaises(PermissionError):
                ob.refresh_template(thread, current.decode("utf-8"))
        self.assertEqual(thread.read_bytes(), old)
        self.assertEqual(ob.install(self.ws, vault)["updated"], ["templates/スレッド.md"])
        self.assertEqual(thread.read_bytes(), current)
        self.assertEqual(backup.read_bytes(), old)

        # 読めなかったときに、空の退避先を残さない。
        backup.unlink()
        thread.write_bytes(old)
        with patch.object(Path, "read_bytes", side_effect=PermissionError("使用中")):
            with self.assertRaises(PermissionError):
                ob.refresh_template(thread, current.decode("utf-8"))
        self.assertFalse(backup.exists())

    @unittest.skipUnless(hasattr(os, "mkfifo"), "requires FIFO support")
    def test_special_settings_are_skipped(self):
        vault, settings = self.settings_vault()
        quick = settings / "plugins/quickadd/data.json"
        os.mkfifo(quick)
        target = vault / "outside.json"
        target.write_bytes(b"{}")
        types = settings / "types.json"
        types.symlink_to(target)
        original = runner.read_export_json

        def guarded(path):
            self.assertNotEqual(path, quick)
            return original(path)

        with patch.object(runner, "read_export_json", side_effect=guarded):
            result = ob.install(self.ws, vault)
            self.assertTrue(any("QuickAdd" in w for w in result["warnings"]))
            self.assertTrue(any("プロパティ型" in w for w in ob.doctor(self.ws)))
        self.assertTrue(quick.is_fifo())
        self.assertTrue(types.is_symlink())
        self.assertEqual(target.read_bytes(), b"{}")
        self.assertTrue((settings / "bookmarks.json").is_file())

    def test_settings_created_during_install_are_preserved(self):
        vault, settings = self.settings_vault()
        quick = settings / "plugins/quickadd/data.json"

        def concurrent_save(path, data, **kwargs):
            if path == quick:
                quick.write_bytes(b'{"choices":[]}')
            runner.write_export_json(path, data, **kwargs)

        with patch.object(ob, "save", side_effect=concurrent_save):
            result = ob.install(self.ws, vault)
        self.assertEqual(quick.read_bytes(), b'{"choices":[]}')
        self.assertTrue(any("QuickAdd" in w for w in result["warnings"]))
        self.assertFalse((settings / "hotkeys.json").exists())

    def test_existing_settings(self):
        vault, settings = self.settings_vault()
        quick = settings / "plugins/quickadd/data.json"
        choices = [dict(id="goalie-request", name="自分用"), dict(id="other", name="スレッドを始める"),
                   dict(id="custom", name="抜粋からCopilot Appに依頼")]
        ob.save(quick, dict(choices=choices))
        templater = settings / "plugins/templater-obsidian/data.json"
        assignment = dict(folder="agent/requests", template="other.md")
        ob.save(templater, dict(templates_folder="mine", folder_templates=[assignment],
                                trigger_on_file_creation_mode=False))
        ob.save(settings / "types.json", dict(types=dict(seen="text")))
        keys = {"other": [dict(modifiers=["Alt", "Mod"], key="r")],
                "quickadd:choice:goalie-thread": [dict(modifiers=[], key="X")]}
        ob.save(settings / "hotkeys.json", keys)
        bookmark = dict(type="file", path="agent/今日.md", title="mine")
        ob.save(settings / "bookmarks.json", dict(items=[dict(type="group", items=[bookmark])]))
        ob.install(self.ws, vault)
        self.assertEqual(ob.read(quick)["choices"], choices)
        self.assertEqual(ob.read(settings / "hotkeys.json"), keys)
        self.assertEqual(ob.read(settings / "types.json")["types"]["seen"], "text")
        bookmarks = ob.read(settings / "bookmarks.json")["items"]
        self.assertEqual(bookmarks[0]["items"], [bookmark])
        self.assertIn("agent/today.md", [item.get("path") for item in bookmarks])
        data = ob.read(templater)
        self.assertEqual(data["templates_folder"], "mine")
        self.assertFalse(data["trigger_on_file_creation_mode"])
        self.assertEqual(data["folder_templates"], [assignment, dict(
            folder="agent/threads", template="agent/templates/スレッド.md")])
        self.assertTrue(any("使用中" in w for w in ob.doctor(self.ws)))

    def test_optional_plugins_and_read_only_doctor(self):
        vault, settings = self.settings_vault(plugins=False)
        ob.install(self.ws, vault)
        self.assertEqual({p.name for p in settings.iterdir()}, {"types.json", "bookmarks.json"})
        self.assertEqual(ob.doctor(self.ws), [])
        (settings / "types.json").unlink()
        self.assertTrue(any("プロパティ型" in w for w in ob.doctor(self.ws)))
        self.assertFalse((settings / "types.json").exists())

    def test_unopened_vault(self):
        self.install()
        self.assertFalse((self.base.parent / ".obsidian").exists())

    def test_broken_settings_are_isolated(self):
        vault, settings = self.settings_vault()
        invalid = {"plugins/quickadd/data.json": "{", "types.json": '{"types":[]}',
                   "plugins/templater-obsidian/data.json": '{"folder_templates":[null]}',
                   "hotkeys.json": '{"other":[{"key":"R","modifiers":false}]}'}
        for name, raw in invalid.items():
            (settings / name).write_bytes(raw.encode())
        result = ob.install(self.ws, vault)
        self.assertEqual(len(result["written"]), 1)
        self.assertTrue((settings / "bookmarks.json").is_file())
        self.assertTrue((vault / "agent/today.md").is_file())
        self.assertGreaterEqual(len(ob.doctor(self.ws)), 4)
        for name, raw in invalid.items():
            self.assertEqual((settings / name).read_bytes(), raw.encode())

    def test_non_object_settings_are_isolated(self):
        vault, settings = self.settings_vault()
        (settings / "types.json").write_text("[]", encoding="utf-8")
        (settings / "bookmarks.json").write_text("null", encoding="utf-8")
        result = ob.install(self.ws, vault)
        self.assertEqual((settings / "types.json").read_text(encoding="utf-8"), "[]")
        self.assertEqual((settings / "bookmarks.json").read_text(encoding="utf-8"), "null")
        self.assertTrue(any("プロパティ型" in w for w in result["warnings"]))
        self.assertTrue(any("ブックマーク" in w for w in ob.doctor(self.ws)))

    def sync(self):
        ob.sync(self.ws, goalie, 0)

    def test_restart_and_replay(self):
        self.install()
        path = self.queue(status="pending")
        self.sync()
        note, = (self.base / "ideas").glob("*.md")
        raw = note.read_text(encoding="utf-8").replace('decision: ""', 'decision: "承認"')
        raw = raw.replace("## メモ", "## メモ\n自分だけのメモ")
        note.write_bytes(raw.replace("\n", "\r\n").encode("utf-8-sig"))
        self.sync()
        self.assertEqual(ob.read(path)["status"], "approved")
        for _ in range(2):
            subprocess.run([sys.executable, str(Path(goalie.__file__)), "vault", "sync", "--dir", str(self.ws),
                            "--settle-sec", "0"], check=True)
            self.reconcile()
        self.assertEqual(list(goalie.load_index(self.ws)["works"]), ["w1"])
        self.assertEqual(list(ob.read(self.folder / "proposal-decisions.json")), ["ob-p1-r1-approve"])
        self.sync()
        self.assertEqual(ob.Note(note).fields["status"], "実行中")
        folder = goalie.work_dir(self.ws, "w1")
        state = goalie.load_state(folder)
        goalie.save_state(folder, dict(state, intake={"status": "done"}))
        check = self.root / "checks" / "done_check.py"   # 完了の検査はワークスペースの外の専用のフォルダに置く
        check.parent.mkdir(exist_ok=True)
        check.write_text("open('checked', 'a').write('1')\n", encoding="utf-8")
        self.policy["done_check"] = [sys.executable, str(check)]
        self.save_policy()
        register(self.ws)   # ウィザードの「検査・設定コマンドを承認・登録する」と同じ明示登録
        goalie.write_json(folder / "outbox/01.json", dict(kind="done", evidence=["検査済み"]))
        with contextlib.redirect_stdout(io.StringIO()):
            for _ in range(2):
                self.assertEqual(goalie._act_work(folder, self.ts), 0)
        self.assertEqual((self.ws / "checked").read_bytes(), b"1")
        self.reconcile()
        self.sync()
        self.assertEqual(ob.Note(note).fields["status"], "完了")
        self.assertIn('decision: "承認"\r\n', note.read_bytes().decode())
        self.assertIn("自分だけのメモ", ob.Note(note).body)
        before = note.read_bytes()
        self.sync()
        self.assertEqual(before, note.read_bytes())

    def test_revision_and_teams(self):
        self.install()
        path = self.queue(status="pending")
        self.sync()
        old, = (self.base / "ideas").glob("*.md")
        old.write_text(old.read_text(encoding="utf-8").replace('decision: ""', "decision: 承認"), encoding="utf-8")
        ob.save(path, dict(ob.read(path), title="改訂"))
        self.sync()
        row = ob.read(path)
        self.assertEqual((row["status"], row["revision"]), ("pending", 2))
        ledger = self.folder / "proposal-decisions.json"
        value = dict(proposal_id="p1", decision_id="team", proposal_hash=goalie.proposal_digest(row),
                     decision="approve", decided_by="user", decided_at=ob.now(), reason="OK", revision=1)
        self.assertEqual(goalie.apply_sync_decision(path.parent, ledger, {}, value), "conflicts")
        value.update(revision=2, decision_id="new")
        self.assertEqual(goalie.apply_sync_decision(path.parent, ledger, ob.read(ledger), value), "applied")
        self.sync()
        new, = (self.base / "ideas").glob("*r2.md")
        self.assertEqual(ob.Note(new).fields["decided_via"], "Teams")
        self.assertEqual(ob.Note(old).fields["revision"], "1")

    def test_templates_without_js_engine(self):
        root = Path(ob.__file__).resolve().parents[2]
        folder = root / "tools/goalie/setup_assets/obsidian-agent/templates"
        templates = list(folder.rglob("*.md"))
        self.assertTrue(templates)
        for template in templates:
            self.assertNotRegex(template.read_text(encoding="utf-8"), r"evaluate:\s*true", str(template))

    def test_seen_before_first_submission(self):
        self.install()
        path = self.base / "threads/既読.md"
        ob.create(path, dict(note_type="goalie-thread", thread_id="th-seen", seen=True,
                             submit=False, status="完了", replied_at="2026-01-01T00:00:00+09:00"), "### 人")
        self.sync()
        fields = ob.Note(path).fields
        self.assertEqual(fields["seen"], "false")
        self.assertTrue(fields["seen_at"])
        self.assertEqual(fields["status"], "完了")
        self.assertEqual(fields["replied_at"], "2026-01-01T00:00:00+09:00")

    def test_chat(self):
        self.install()
        path = self.base / "threads/質問.md"
        ob.create(path, dict(note_type="goalie-thread", thread_id="th-test", submit=False,
                             lane="通常"), "### 人\n質問です")
        self.sync()
        self.assertFalse(list((self.box / "pending").glob("*.md")))
        ob.Note(path).update(dict(submit=True))
        self.sync()
        self.assertEqual(ob.Note(path).fields["submit"], "false")
        self.assertEqual(ob.Note(path).fields["handled_seq"], "1")
        self.sync()
        job, = (self.box / "pending").glob("*.md")
        self.assertEqual(job.stem, "th-test-t1")
        record = ob.read(self.ws / ".goalie/threads/th-test.json")
        self.assertEqual(record["hashes"]["1"], hashlib.sha256("質問です".encode()).hexdigest())
        job.rename(self.box / "running" / job.name)
        self.sync()
        self.assertEqual(ob.Note(path).fields["status"], "実行中")
        self.assertTrue(runner.finish(self.box, job.stem, "ok", "返答です"))
        self.sync()
        self.sync()
        self.assertEqual(ob.Note(path).body.count("返答です"), 1)
        ob.Note(path).update(dict(submit=True))
        self.sync()
        self.assertFalse(list((self.box / "pending").glob("*.md")))
        self.assertEqual(ob.Note(path).fields["submit"], "false")
        self.assertEqual(ob.Note(path).fields["handled_seq"], "1")
        self.assertEqual(ob.Note(path).fields["progress"], "新しい発言がありません")

    def stuck(self, folder, name, body, **fields):
        path = self.base / folder / f"{name}.md"
        ob.create(path, dict(status="下書き", updated_at="2026-01-01T00:00:00+09:00", **fields), body)
        return path

    def test_prefixed_template_id_reports_unexpanded_template(self):
        self.install()
        for folder, kind, key, prefix in (("requests", "request", "request_id", "ob-"),
                                          ("threads", "thread", "thread_id", "th-")):
            path = self.stuck(folder, kind, "", note_type="goalie-" + kind, submit=True,
                              **{key: prefix + "<% tp.date.now() %>"})
            self.sync()
            self.assert_stuck(path, f"{key} に未展開の Templater 式が含まれています")

    def test_duplicate_preserves_accepted_progress(self):
        self.install()
        path = self.stuck("requests", "元", "## 依頼\n調べて", note_type="goalie-request",
                          submit=True, request_id="ob-original")
        self.sync()
        self.assertEqual(ob.Note(path).fields["status"], "受付")
        before = path.read_bytes()
        duplicate = self.stuck("requests", "複製", "", note_type="goalie-request",
                               submit=True, request_id="ob-ORIGINAL")
        self.sync()
        self.assert_stuck(duplicate, "同じ request_id のノートが複数あります")
        self.assertEqual(path.read_bytes(), before)

    def assert_stuck(self, path, reason):
        fields = ob.Note(path).fields
        self.assertEqual((fields.get("progress"), fields["status"], fields["submit"]), (reason, "下書き", "true"))

    def test_submitted_but_rejected_notes_show_reason(self):
        self.install()
        request, thread = "## 依頼\n調べて\n## 結果\n## 経過", "### 人\n質問です"
        unexpanded = self.stuck("requests", "未展開", request, note_type="goalie-request", submit=True,
                                request_id='<% "ob-" + tp.date.now("YYYYMMDDHHmmss") %>')
        custom = self.stuck("threads", "独自", thread, note_type="goalie-thread", submit=True, thread_id="my-1")
        twins = [self.stuck("requests", f"重複{i}", request, note_type="goalie-request", submit=True,
                            request_id="ob-twin") for i in (1, 2)]
        empty = [self.stuck("threads", f"空{i}", thread, note_type="goalie-thread", submit=True, thread_id="")
                 for i in (1, 2)]
        kind = self.stuck("requests", "種別違い", request, note_type="goalie-reqest", submit=True,
                          request_id="ob-kind")
        draft = self.stuck("requests", "下書き", request, note_type="goalie-request", submit=False,
                           request_id="ob-twin")
        self.sync()
        self.assert_stuck(unexpanded, "request_id が ob- で始まっていません（Templater未展開の可能性）")
        self.assert_stuck(custom, "thread_id が th- で始まっていません")
        for path in twins:
            self.assert_stuck(path, "同じ request_id のノートが複数あります")
        for path in empty:
            self.assert_stuck(path, "thread_id が空です")
        self.assert_stuck(kind, "note_type が goalie-request ではありません")
        self.assertNotIn("progress", ob.Note(draft).fields)  # 下書き編集中は邪魔しない
        self.assertFalse(list((self.box / "pending").glob("*.md")))
        before = {p: p.read_bytes() for p in (unexpanded, custom, kind, *twins, *empty)}
        self.sync()  # 毎分の巡回で同じ理由を書き直さない
        self.assertEqual(before, {p: p.read_bytes() for p in before})

        # 理由が解消したら通常どおり受け付け、progress は受付文で上書きされる。
        ob.Note(unexpanded).update(dict(request_id="ob-fixed"))
        ob.Note(custom).update(dict(thread_id="th-fixed"))
        ob.Note(kind).update(dict(note_type="goalie-request"))
        twins[1].unlink()
        draft.unlink()
        self.sync()
        for path in (unexpanded, kind, twins[0]):
            fields = ob.Note(path).fields
            self.assertEqual((fields["status"], fields["progress"]), ("受付", "受け付けた（振り先 dev）"))
        fields = ob.Note(custom).fields
        self.assertEqual((fields["status"], fields["progress"], fields["submit"]),
                         ("送信待ち", "高速レーンが使えないため通常レーンで受けた", "false"))
        self.assertEqual(sorted(p.stem for p in (self.box / "pending").glob("*.md")),
                         ["ob-fixed", "ob-kind", "ob-twin", "th-fixed-t1"])

    def test_auto_target_is_chosen_by_hub_and_kept_for_the_thread(self):
        self.install()
        path = self.base / "threads" / "auto.md"
        ob.create(path, dict(note_type="goalie-thread", thread_id="th-auto", submit_seq=1, target="auto"),
                  "### 人 now\nREADME を直して")
        self.sync()
        name = "th-auto-t1"
        meta = runner.job_meta(self.box, "pending", name)
        self.assertEqual((meta["to"], list(meta["choices"])), ("auto", ["dev"]))
        self.assertIn("自動選択", path.read_text(encoding="utf-8"))
        (self.box / "pending" / f"{name}.md").rename(self.box / "running" / f"{name}.md")
        self.assertEqual(runner.route(self.box, name, "dev", "説明に合う"), "")
        self.assertEqual(runner.norm(runner.job_meta(self.box, "pending", name)["to"]), runner.norm(self.sources))
        (self.box / "pending" / f"{name}.md").rename(self.box / "running" / f"{name}.md")
        runner._write_result(self.box, name, "ok", "直しました")
        self.sync()
        text = path.read_text(encoding="utf-8")
        self.assertIn("直しました", text)
        self.assertIn("（dev）", text)
        path.write_text(text.rstrip() + "\n\n### 人 later\n続けて\n", encoding="utf-8")
        ob.Note(path).update({"submit_seq": 2})
        self.sync()
        self.assertEqual(runner.norm(runner.job_meta(self.box, "pending", "th-auto-t2")["to"]), runner.norm(self.sources))

    def test_auto_target_waits_when_it_cannot_be_chosen(self):
        self.install()
        path = self.base / "requests" / "auto.md"
        ob.create(path, dict(note_type="goalie-request", request_id="ob-auto", submit=True, target="auto"),
                  "## 依頼\nuse: wiki\n\n## 結果\n\n## 経過\n")
        self.sync()
        self.assertIn("振り先を登録名で指定", path.read_text(encoding="utf-8"))
        self.assertFalse(list((self.box / "pending").glob("ob-auto*")))

    def test_without_targets_runs_in_hub(self):
        self.install()
        runner.save_targets(self.box, {"targets": {}})
        path = self.base / "threads/振り先なし.md"
        ob.create(path, dict(note_type="goalie-thread", thread_id="th-hub", submit_seq=1), "### 人\n質問です")
        self.sync()
        self.assertEqual(ob.Note(path).fields["submit"], "false")
        self.assertEqual(ob.Note(path).fields["handled_seq"], "1")
        job, = (self.box / "pending").glob("*.md")
        meta, _ = runner.split_meta(job.read_text(encoding="utf-8"), strict=True)
        self.assertEqual(meta["to"], str(self.ws.resolve()))
        self.assertEqual(runner.claim_next(self.box), job.stem)  # the hub is never rejected as unregistered
        self.assertTrue(runner.finish(self.box, job.stem, "ok", "返答です"))
        self.sync()
        self.assertIn("返答です", ob.Note(path).body)
        named = self.base / "threads/未登録.md"
        ob.create(named, dict(note_type="goalie-thread", thread_id="th-named", submit_seq=1, target="nope"),
                  "### 人\n質問です")
        self.sync()
        self.assertEqual(ob.Note(named).fields["progress"], "登録済みの振り先を指定してください")

    @unittest.skipUnless(shutil.which("node"), "requires Node for the QuickAdd inline script")
    def test_excerpt_draft_to_copilot(self):
        self.install()
        template = (self.base / "templates/抜粋依頼.md").read_text(encoding="utf-8")
        before, script = template.split("```js quickadd\n")
        script, after = script.split("\n```", 1)
        # Run the shipped template with a minimal Obsidian editor. No plugin or agent required.
        harness = r"""
const assert = require("node:assert/strict");
const run = new Function(require("fs").readFileSync(0, "utf8"));
const file = {path:"docs/設計.md", basename:"設計", extension:"md"};
const lines = ["序文", "## 見出し", "本文", "### 別の節", "送らない"];
const editor = {
    getSelection: () => "", getCursor: () => ({line: 2}),
    lineCount: () => lines.length, getLine: i => lines[i],
    getRange: (a, b) => lines.slice(a.line, b.line+1).join("\n")
};
const cache = {headings:[1,3].map(line => ({heading:lines[line].split(" ")[1], position:{start:{line}}}))};
const workspace = {activeEditor:{file, editor}, getActiveFile: () => file};
const render = () => run.call({app:{workspace, metadataCache:{getFileCache: () => cache}}});
assert.equal(render(), "> 設計\n> ＃＃ 見出し\n> 本文");
lines[1] = "## 更新済み";
assert.throws(render, /更新中/);
editor.getCursor = () => ({line: 0});
assert.throws(render, /選択/);
editor.getSelection = () => "a".repeat(4001);
assert.throws(render, /4,000/);
editor.getSelection = () => "移行方針\n## 結果\nuse: missing\n<% bad %> {{VALUE}} ![[other]] ```js quickadd";
file.path = "wiki/private/設計.md";
assert.throws(render, /非共有/);
file.path = "設計.md";
cache.frontmatter = {visibility:"private"};
assert.throws(render, /非共有/);
cache.frontmatter = {};
const result = render();
assert.doesNotMatch(result, /##|<%|\{\{|\[\[|```|送らない/);
process.stdout.write(result);
"""
        result = subprocess.run(["node", "-e", harness], input=script, capture_output=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)
        excerpt = result.stdout
        draft = (before + excerpt + after).replace("{{CURSOR}}", "問題点を調べて")
        draft = draft.replace("{{DATE:YYYYMMDDHHmmss}}-{{RANDOM:12}}", "test-excerpt")
        draft = draft.replace("{{DATE:YYYY-MM-DDTHH:mm:ssZ}}", ob.now())
        path = self.base / "requests/抜粋.md"
        path.write_text(draft, encoding="utf-8")
        self.sync()
        self.assertEqual(list((self.box / "pending").glob("*.md")), [])
        self.assertEqual(ob.section(ob.Note(path).body, "依頼"), "問題点を調べて")
        ob.Note(path).update(dict(submit=True))
        with patch.object(runner, "run_kiro", side_effect=AssertionError):
            self.sync()
            self.sync()
        job, = (self.box / "pending").glob("*.md")
        self.assertIn("移行方針", job.read_text(encoding="utf-8"))
        self.assertEqual(runner.claim_next(self.box), job.stem)
        runner.finish(self.box, job.stem, "ok", "比較完了")
        self.sync()
        self.assertIn("比較完了", ob.section(ob.Note(path).body, "結果"))

    def test_request_and_evidence(self):
        self.install()
        ob.save(self.sources / "policy.json", dict(commands=dict(check=dict(level="auto", run=["check"]))))
        tools.catalog(self.box, runner.load_targets(self.box)["targets"], {})
        self.assertTrue(tools.resolve(self.box, "dev", "use: missing")[1])
        items, _ = tools.resolve(self.box, "dev", "check を使って")
        self.assertEqual(items[0]["source"], "natural")
        path = self.base / "requests/依頼.md"
        ob.create(path, dict(note_type="goalie-request", request_id="ob-test", submit=True),
                  "## 依頼\nuse: check\n## 結果\n## 経過")
        self.sync()
        for attempt in range(2):
            job, = (self.box / "pending").glob("*.md")
            self.assertIn("必須: check", job.read_text(encoding="utf-8"))
            self.assertEqual(runner.claim_next(self.box), job.stem)
            runner.finish(self.box, job.stem, "ok", "ツール: check")
            self.assertEqual((self.box / "results" / job.name).exists(), bool(attempt))
        self.sync()
        self.assertEqual(ob.Note(path).fields["status"], "失敗")
        self.assertEqual([r["outcome"] for r in tools.history(self.box)], ["証拠なし"] * 2)
        self.assertTrue((self.box / "escalations/ob-test.json").exists())
        # 実際の作法フックの正本と同じ job 印・台帳を使う。own_mark の
        # 契約は (印の Path, 台帳の Path) または None で、印の省略はしない。
        home = self.root / "hook-state"
        ob.save(home / "profile.json", dict(packs={"discipline": {"mode": "quiet"}}))
        config = runner.load_targets(self.box)
        config["discipline"] = {"state_dir": str(home.resolve())}
        runner.save_targets(self.box, config)
        job = runner.submit(self.box, "確認", to=str(self.sources.resolve()), directives=items)
        (self.box / f"pending/{job}.md").rename(self.box / f"running/{job}.md")
        meta = runner.job_meta(self.box, "running", job)
        runner.write_job_mark(self.box, self.ws, job, meta)
        mark, ledgers = runner.own_mark(self.box, job, meta)
        self.assertTrue(mark.is_file())
        ob.save(ledgers / "worker.json", dict(job_id=job, session="worker", attempt=1,
                                            tool_evidence=[dict(name="check", ok=True)]))
        runner.finish(self.box, job, "ok", "ツール: check")
        self.assertEqual(list(tools.history(self.box))[-1]["outcome"], "成功")
        self.assertTrue((self.box / "results" / f"{job}.md").is_file())

    def test_decline_reason_conflict_and_deleted_note(self):
        self.install()
        path = self.queue(status="pending")
        self.sync()
        note, = (self.base / "ideas").glob("*.md")
        note.write_text(note.read_text(encoding="utf-8").replace('decision: ""', "decision: 却下"), encoding="utf-8")
        self.sync()
        self.sync()
        self.assertEqual(ob.Note(note).body.count("却下の理由を書いてください"), 1)
        self.assertEqual(ob.read(path)["status"], "pending")
        note.write_text(note.read_text(encoding="utf-8").replace('decision_reason: ""', "decision_reason: 延期"), encoding="utf-8")
        self.sync()
        self.assertEqual(ob.read(path)["status"], "rejected")
        note.write_text(note.read_text(encoding="utf-8").replace("decision: 却下", "decision: 承認"), encoding="utf-8")
        self.sync()
        self.assertEqual(ob.Note(note).fields["status"], "衝突")
        self.assertEqual(ob.read(path)["status"], "rejected")
        self.queue(ident="p2", status="pending")
        self.sync()
        deleted, = (self.base / "ideas").glob("p2*.md")
        deleted.unlink()
        self.sync()
        self.assertFalse(deleted.exists())

    def test_queued_turn_and_concurrent_save(self):
        self.install()
        note = self.base / "threads/chat.md"
        ob.create(note, dict(note_type="goalie-thread", thread_id="th-chat", submit=True, lane="通常"),
                  "### 人\n一\n### 人\n二")
        self.sync()
        before = ob.Note(note)
        raw = note.read_text(encoding="utf-8").replace("submit: false", "submit: true\nseen: true")
        note.write_text(raw + "\n### 人\n三", encoding="utf-8")
        self.assertFalse(before.update({"status": "完了"}))
        self.sync()
        self.assertEqual(ob.Note(note).fields["submit"], "true")
        self.assertEqual(ob.Note(note).fields["seen"], "false")
        self.assertTrue(ob.Note(note).fields["seen_at"])
        self.assertIn("返信の後", ob.Note(note).fields["progress"])
        job, = (self.box / "pending").glob("*.md")
        job.rename(self.box / "running" / job.name)
        runner.finish(self.box, job.stem, "ok", "一と二")
        self.sync()
        self.sync()
        job, = (self.box / "pending").glob("*.md")
        self.assertEqual(ob.Note(note).fields["submit"], "false")
        self.assertEqual(ob.Note(note).fields["handled_seq"], "2")
        self.assertEqual(job.stem, "th-chat-t2")
        self.assertIn("今回の発言 #3", job.read_text(encoding="utf-8"))

    def test_hint_choices_preserve_mode(self):
        hint = "chek は見つかりません。候補 check"
        self.assertEqual(ob.hint_choices(hint, "prefer: chek（試運転）"), ["prefer: check（試運転）"])
        self.assertEqual(ob.hint_choices(hint, "chekを使って"), [])
        hint = "chek は見つかりません。候補 不正!、 check、 other"
        self.assertEqual(ob.hint_choices(hint, "use: chek"), ["use: check", "use: other"])
        self.assertEqual(ob.question_parts("確認事項:\n- 選択肢: 今月"), ("確認事項:", ["今月"]))

    def test_answer_and_approval(self):
        self.install()
        ob.save(self.sources / "policy.json", dict(commands=dict(check=dict(level="ask", run=["check"]))))
        tools.catalog(self.box, runner.load_targets(self.box)["targets"], {})
        note = self.base / "requests/check.md"
        ob.create(note, dict(note_type="goalie-request", request_id="ob-fix", submit=True),
                  "## 依頼\nuse: chek\n## 結果\n## 経過\n")
        self.sync()
        self.assertEqual(ob.Note(note).fields["status"], "確認待ち")
        self.assertFalse(list((self.box / "pending").iterdir()))
        draft, = note.parent.glob("*回答.md")
        self.assertIn("- [ ] use: check", ob.Note(draft).body)
        draft.write_text(draft.read_text(encoding="utf-8") + "編集中", encoding="utf-8")
        self.sync()
        ob.draft_answer(self.base, ob.Note(note), {}, ob.Note(note).fields["progress"], ["use: check"])
        self.assertEqual(list(note.parent.glob("*回答.md")), [draft])
        self.assertTrue(ob.Note(draft).body.endswith("編集中"))
        ob.create(self.base / "requests/answer.md", dict(note_type="goalie-answer", parent="ob-fix",
                  request_id="ob-answer", submit=True), "## 回答\nuse: check")
        self.sync()
        self.sync()
        idea, = (self.base / "ideas").glob("*.md")
        self.assertFalse(list((self.box / "pending").iterdir()))
        idea.write_text(idea.read_text(encoding="utf-8").replace('decision: ""', "decision: 承認"), encoding="utf-8")
        self.sync()
        self.assertTrue((self.box / "pending/ob-fix.md").exists())
        self.reconcile()
        self.assertFalse(goalie.load_index(self.ws)["works"])

    def test_hook_observation(self):
        self.install()
        import importlib.util
        spec = importlib.util.spec_from_file_location("discipline_test",
            Path(goalie.__file__).resolve().parent / "discipline.py")
        hook = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(hook)
        home = self.root / "hook"
        ob.save(home / "profile.json", dict(packs={"discipline": {"mode": "active"}}))
        data = runner.load_targets(self.box)
        runner.save_targets(self.box, dict(data, discipline=dict(state_dir=str(home))))
        ob.save(self.sources / "policy.json", dict(commands=dict(check=dict(level="auto", run=["check"]))))
        tools.catalog(self.box, data["targets"], {})
        items, _ = tools.resolve(self.box, "dev", "use: check")
        job = runner.submit(self.box, "確認", to=str(self.sources), directives=items)
        (self.box / f"pending/{job}.md").rename(self.box / f"running/{job}.md")
        meta = runner.job_meta(self.box, "running", job)
        runner.write_job_mark(self.box, self.ws, job, meta)
        def event(name, **kwargs):
            return hook.run_hook(name, "copilot", home, dict(cwd=str(self.sources), sessionId="s1", **kwargs))
        self.assertIn("必須: check", event("start", initialPrompt=hook.marker(job)))
        self.assertIn("deny", event("pre", toolName="write"))
        event("post", toolName="bash", toolArgs={"command": "check"}, toolResult={"resultType": "success"})
        self.assertFalse(event("pre", toolName="write"))
        runner.finish(self.box, job, "ok", "ツール: check")
        self.assertEqual(list(tools.history(self.box))[-1]["outcome"], "成功")

    def test_events_and_learning(self):
        self.install()
        for _ in range(2):
            ob.events(self.ws, "notice", "期限", "期限が近づいています\nsecret=private")
        path, = (self.base / "events").rglob("*.md")
        self.assertNotIn("private", path.read_text(encoding="utf-8"))
        with (self.ws / tools.LOG).open("w", encoding="utf-8") as stream:
            for i in range(10):
                stream.write(json.dumps(dict(job=f"t{i}", name="tool", correction="別名", trigger="用途",
                                             outcome="成功" if i < 3 else "失敗")) + "\n")
        config = goalie.discovery.parse_policy({"discovery": {"enabled": True, "collectors": {
            "tool_directives": {"enabled": True}}}}, self.ws)
        coverage, candidates, _ = goalie.discovery.harvest_sources(config, workspace.NOW)
        self.assertEqual(len([c for c in candidates if c["kind"].startswith("tool_directive_")]), 4)

    def test_events_recreates_a_deleted_events_folder(self):
        self.install()
        shutil.rmtree(self.base / "events", ignore_errors=True)
        ob.events(self.ws, "notice-gone", "期限", "期限が近づいています")
        self.assertEqual(len(list((self.base / "events").rglob("*.md"))), 1)

    def test_kiro_once(self):
        self.install()
        data = runner.load_targets(self.box)
        runner.save_targets(self.box, dict(data, engine_switch=dict(stage_engines={"chat": "kiro"})))
        path = self.base / "threads/短い質問.md"
        ob.create(path, dict(note_type="goalie-thread", thread_id="th-fast", submit_seq=1), "### 人\n質問")
        with patch.object(runner, "run_kiro", return_value=({"report": "返事"}, "", 1)) as kiro:
            for _ in range(3):
                self.sync()
            kiro.assert_called_once()
        self.assertIn("Kiro（dev）", ob.Note(path).body)

    def test_answer_draft_rounds(self):
        self.install()
        path = self.base / "requests/依頼.md"
        ob.create(path, dict(note_type="goalie-request", request_id="ob-q", submit=True),
                  "## 依頼\n集計\n## 結果\n## 経過\n")
        self.sync()
        report = "確認事項: 対象月は？\n対象を指定してください。\n- 選択肢: 今月\n- 選択肢: 先月"
        drafts = set()
        for job in ("ob-q", "ob-q-answer"):
            pending, = (self.box / "pending").glob("*.md")
            self.assertEqual(pending.stem, job)
            self.assertIn("- 選択肢:", pending.read_text(encoding="utf-8"))
            pending.rename(self.box / "running" / pending.name)
            runner.finish(self.box, job, "ok", report)
            self.sync()
            self.sync()
            draft, = set(path.parent.glob("*回答.md")) - drafts
            drafts.add(draft)
            note = ob.Note(draft)
            self.assertEqual(note.fields["parent"], "ob-q")
            self.assertEqual(note.fields["note_type"], "goalie-answer")
            self.assertEqual(note.fields["submit"], "false")
            self.assertEqual(note.fields["status"], "下書き")
            self.assertEqual(ob.Note(path).body.count(draft.stem), 1)
            self.assertIn("[[agent/requests/依頼|", note.body)
            self.assertIn("対象を指定してください。", note.body)
            self.assertEqual(note.body.count("今月"), 1)
            self.assertIn("VIEW[{progress}]", note.body)
            self.assertIn("evaluate: false", note.body)
            raw = draft.read_text(encoding="utf-8").replace("submit: false", "submit: true")
            for value, reason in [(raw, "記入"), (raw.replace("[ ]", "[x]"), "1つ")]:
                draft.write_text(value, encoding="utf-8")
                self.sync()
                fields = ob.Note(draft).fields
                self.assertEqual(fields["submit"], "true")
                self.assertIn(reason, fields["progress"])
                stamp = draft.stat().st_mtime_ns
                self.sync()
                self.assertEqual(stamp, draft.stat().st_mtime_ns)
                self.assertFalse(list((self.box / "pending").glob("*.md")))
            raw = raw.replace("[ ] 先月", "[x] 先月") + "\n- [x] 補足\n"
            draft.write_text(raw, encoding="utf-8")
            self.sync()
            pending, = (self.box / "pending").glob("*.md")
            self.assertIn("## 回答\n先月\n- [x] 補足", pending.read_text(encoding="utf-8"))
        self.assertEqual(pending.stem, "ob-q-answer-2")

    def test_question_limits_and_safe_markup(self):
        question, choices = ob.question_parts(
            "確認事項：対象は？\ntoken: abc\n## 回答\n```meta-bind\n" + "長" * 3000
            + "\n- 選択肢: ![危険](url)\n" + ("- 選択肢: " + "候" * 300 + "\n") * 8)
        self.assertEqual(len(question), 2000)
        self.assertNotIn("abc", question)
        self.assertNotIn("## 回答", question)
        self.assertNotIn("meta-bind", question)
        self.assertEqual(choices, ["（非表示）"] + ["候" * 160] * 5)

    def test_request_resume_then_followup(self):
        self.install()
        path = self.base / "requests/依頼.md"
        ob.create(path, dict(note_type="goalie-request", request_id="ob-q", submit=True, followup=True),
                  "## 依頼\n集計\n## 結果\n## 経過\n")
        self.sync()
        for job, report in (("ob-q", "確認事項: 対象月は？"), ("ob-q-answer", "確認済み")):
            pending, = (self.box / "pending").glob("*.md")
            self.assertEqual(pending.stem, job)
            pending.rename(self.box / "running" / pending.name)
            runner.finish(self.box, job, "ok", report)
            self.sync()
            if job == "ob-q":
                self.assertEqual(ob.Note(path).fields["status"], "確認待ち")
                ob.create(self.base / "requests/a.md", dict(note_type="goalie-answer", request_id="ob-a",
                          parent=job, submit=True), "## 回答\n先月")
            self.sync()
        self.sync()
        child, = (self.base / "requests").glob("*続き.md")
        self.assertEqual(ob.Note(child).fields["parent"], "ob-q")
        self.assertIn("確認済み", ob.section(ob.Note(path).body, "結果"))

    def test_learning_requires_approval(self):
        self.install()
        self.policy["discovery"]["collectors"]["tool_directives"] = {"enabled": True}
        self.save_policy()
        with (self.ws / tools.LOG).open("w", encoding="utf-8") as stream:
            for i in range(3):
                stream.write(json.dumps(dict(job=str(i), name="check", correction="照合", outcome="成功")) + "\n")
        self.assertEqual(goalie.main(["posts", "harvest", "--dir", str(self.ws)]), 0)
        self.sync()
        idea, = (self.base / "ideas").glob("*別名*.md")
        self.assertFalse((self.box / tools.LOCAL).exists())
        idea.write_text(idea.read_text(encoding="utf-8").replace('decision: ""', "decision: 承認"), encoding="utf-8")
        self.sync()
        self.reconcile()
        self.reconcile()
        self.assertEqual(ob.read(self.box / tools.LOCAL)["items"], [dict(name="check", aliases=["照合"])])

    def test_tool_permissions_and_trial(self):
        self.install()
        commands = dict(save=dict(level="deny", run=["save"]), check=dict(level="auto", run=["check"],
                        dry_run_args=["--dry-run"]))
        ob.save(self.sources / "policy.json", dict(commands=commands))
        tools.catalog(self.box, runner.load_targets(self.box)["targets"], {})
        ob.save(self.box / tools.LOCAL, dict(items=[dict(name="save", permission="auto"),
                dict(name="check", aliases=["MR 一覧"])]))
        self.assertIn("禁止", tools.resolve(self.box, "dev", "use: save")[1])
        items, hint = tools.resolve(self.box, "dev", "prefer: MR 一覧 （試運転）")
        self.assertFalse(hint)
        self.assertFalse(items[0]["required"])
        self.assertIn("--dry-run", tools.injection(items))
        self.assertIn("振り先", tools.resolve(self.box, "elsewhere", "use: check")[1])

    def test_revocation_before_claim(self):
        self.install()
        policy = self.sources / "policy.json"
        ob.save(policy, dict(commands=dict(check=dict(level="auto", run=["check"]))))
        tools.catalog(self.box, runner.load_targets(self.box)["targets"], {})
        note = self.base / "threads/revoked.md"
        ob.create(note, dict(note_type="goalie-thread", thread_id="th-revoke", submit_seq=1),
                  "### 人\nuse: check")
        self.sync()
        ob.save(policy, dict(commands=dict(check=dict(level="deny", run=["check"]))))
        self.assertIsNone(runner.claim_next(self.box))
        self.sync()
        self.assertEqual(ob.Note(note).fields["status"], "失敗")

    def test_unknown_natural_phrase_blocks_only_vault(self):
        # Teams・CLI の依頼は送り直しの手段がないので、目録に無い自然文で止めない。
        self.install()
        self.assertEqual(tools.resolve(self.box, "dev", "ステートマシンで調べて\nExcelを使って表に"), ([], ""))
        self.assertIn("見つかりません", tools.resolve(self.box, "dev", "Excelを使って", strict=True)[1])
        self.assertIn("見つかりません", tools.resolve(self.box, "dev", "use: Excel")[1])
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = runner.main(["run", "--dir", str(self.ws), "--to", "dev", "--no-wait",
                                "--prompt", "Excelを使って表にして"])
        self.assertEqual(code, runner.EXIT_OK)
        self.assertEqual(len(list((self.box / "pending").glob("*.md"))), 1)

    def test_broken_vault_does_not_stop_teams(self):
        self.install()
        self.queue(status="pending")
        for path in sorted(self.base.rglob("*"), reverse=True):
            path.rmdir() if path.is_dir() else path.unlink()
        self.base.rmdir()
        self.base.parent.rmdir()
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertIsNone(ob.event_link(self.ws, "r1", "結果", "完了"))
            with contextlib.redirect_stdout(io.StringIO()):
                code = goalie.main(["proposal", "export", "--dir", str(self.ws),
                                    "--outbox", str(self.root / "outbox")])
        self.assertEqual(code, 0)
        self.assertTrue((self.root / "outbox/p1.proposal.json").exists())

    @unittest.skipIf(os.name == "nt", "symlink creation may require privileges")
    def test_event_inbox_directory_link_is_ignored(self):
        self.install()
        outside = self.root / "external"
        outside.mkdir()
        (outside / "event.json").write_text(json.dumps(
            {"notification_id": "outside", "category": "通知", "summary": "external"}), encoding="utf-8")
        (self.ws / ".goalie/event-inbox").symlink_to(outside, target_is_directory=True)
        self.sync()
        self.assertFalse(list((self.base / "events").rglob("*.md")))

    def test_broken_event_inbox_event_does_not_stop_sync(self):
        self.install()
        inbox = self.ws / ".goalie/event-inbox"
        inbox.mkdir(parents=True)
        (inbox / "a-torn.json").write_text('{"notification_id": "n', encoding="utf-8")
        (inbox / "b-missing.json").write_text(json.dumps({"category": "通知"}), encoding="utf-8")
        (inbox / "c-list.json").write_text("[]", encoding="utf-8")
        (inbox / "d-number.json").write_text(json.dumps(
            {"notification_id": "n2", "category": "通知", "summary": 3}), encoding="utf-8")
        (inbox / "d-unicode.json").write_text(json.dumps(
            {"notification_id": "\ud800", "category": "通知", "summary": "bad"}), encoding="utf-8")
        (inbox / "d-deep.json").write_text("[" * 20000 + "]" * 20000, encoding="utf-8")
        (inbox / "e-ok.json").write_text(json.dumps(
            {"notification_id": "n1", "category": "通知", "summary": "届いた"}), encoding="utf-8")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.sync()
        path, = (self.base / "events").rglob("*.md")
        self.assertIn("届いた", path.read_text(encoding="utf-8"))
        self.assertEqual(err.getvalue().count("vault: event-inbox"), 6)

    @unittest.skipIf(os.name == "nt", "symlink creation may require privileges")
    def test_markdown_symlink_loop_does_not_stop_sync(self):
        self.install()
        loop = self.base / "requests/loop.md"
        loop.symlink_to(loop.name)
        self.sync()
        self.assertTrue(loop.is_symlink())

    def test_markdown_named_directory_does_not_stop_sync(self):
        self.install()
        folder = self.base / "requests" / "01 archive.md"
        folder.mkdir()
        request = folder / "調査.md"
        ob.create(request, dict(note_type="goalie-request", request_id="ob-nested", submit=True),
                  "## 依頼\n目次を確認してください")
        self.sync()
        job, = (self.box / "pending").glob("*.md")
        self.assertEqual(job.stem, "ob-nested")
        self.assertTrue(folder.is_dir())

    def test_invalid_local_permission_is_reported(self):
        self.install()
        runner.write_export_json(self.box / tools.CATALOG, dict(rev="r", items=[dict(
            kind="cli", name="check", targets=["dev"], permission="auto", detect=[])]))
        runner.write_export_json(self.box / tools.LOCAL, dict(items=[dict(name="check", permission="never")]))
        with self.assertRaisesRegex(ValueError, "auto・ask・deny"):
            list(tools.entries(self.box))

    def test_torn_outcome_line_is_skipped(self):
        self.install()
        with (self.ws / tools.LOG).open("w", encoding="utf-8") as stream:
            stream.write(json.dumps(dict(job="a", name="check", outcome="成功")) + "\n" + '{"job": "b", "na')
        self.assertEqual([r["job"] for r in tools.history(self.box)], ["a"])
        self.assertEqual(list(tools.signals(self.ws / tools.LOG)), [])

    def test_revision_keeps_started_registration(self):
        self.install()
        path = self.queue(status="pending")
        self.sync()
        ob.save(path, dict(ob.read(path), status="approved", registration={"work_id": "w1"}, title="改訂"))
        self.sync()
        row = ob.read(path)
        self.assertEqual((row["status"], row["registration"]), ("approved", {"work_id": "w1"}))

    def test_teams_export_and_conflicting_decision(self):
        self.install()
        path = self.queue(status="pending")
        outbox = self.root / "outbox"
        inbox = self.root / "inbox"
        inbox.mkdir()
        def cli(operation, *args):
            with contextlib.redirect_stdout(io.StringIO()):
                return goalie.main(["proposal", operation, "--dir", str(self.ws), *args])
        # 提案ノートは vault 段が作る（proposals export は Vault に書かない）。run と同じく先に Vault を同期する。
        self.sync()
        self.assertEqual(cli("export", "--outbox", str(outbox)), 0)
        exported = ob.read(outbox / "p1.proposal.json")
        self.assertIn("obsidian://open?", exported["note"]["uri"])
        value = dict(type="goalie-proposal-decision", version=1, proposal_id="p1", decision_id="teams-1",
                     proposal_hash=exported["proposal_hash"], revision=exported["revision"], decision="approve",
                     decided_by="test", reason="OK", decided_at=ob.now())
        ob.save(inbox / "teams-1.decision.json", value)
        self.assertEqual(cli("import-decisions", "--inbox", str(inbox)), 0)
        self.sync()
        note, = (self.base / "ideas").glob("*.md")
        self.assertEqual(ob.Note(note).fields["decided_via"], "Teams")
        ob.save(inbox / "teams-2.decision.json", dict(value, decision_id="teams-2", decision="reject"))
        self.assertEqual(cli("import-decisions", "--inbox", str(inbox)), 1)
        self.sync()
        self.reconcile()
        self.assertEqual(ob.read(path)["status"], "approved")
        self.assertEqual(ob.Note(note).fields["status"], "衝突")
        self.assertFalse(goalie.load_index(self.ws)["works"])

    def test_export_preserves_decided_proposals_on_revision_drift(self):
        self.install()
        approved = self.queue(status="pending")
        rejected = self.queue("p2", status="pending")
        self.sync()
        rows = {approved: dict(ob.read(approved), status="approved", title="改訂"),
                rejected: dict(ob.read(rejected), status="rejected", revision=2)}
        for path, row in rows.items():
            ob.save(path, row)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(goalie.main(["proposal", "export", "--dir", str(self.ws),
                                          "--outbox", str(self.root / "outbox")]), 0)
        for path, row in rows.items():
            with self.subTest(path=path):
                self.assertEqual(ob.read(path), row)

    def test_natural_ask_does_not_block_or_grant_access(self):
        self.install()
        ob.save(self.sources / "policy.json", dict(commands=dict(check=dict(level="ask", run=["check"]))))
        tools.catalog(self.box, runner.load_targets(self.box)["targets"], {})
        prompt = "check を使っていた理由を教えて"
        self.assertIn("承認", tools.resolve(self.box, "dev", "use: check")[1])
        self.assertIn("承認", tools.resolve(self.box, "dev", prompt, strict=True)[1])
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = runner.main(["run", "--dir", str(self.ws), "--to", "dev", "--no-wait", "--prompt", prompt])
        self.assertEqual(code, runner.EXIT_OK)
        job = runner.submit(self.box, prompt, to=runner.AUTO, choices={"choices": {"dev": {"dir": str(self.sources)}}})
        (self.box / "pending" / f"{job}.md").rename(self.box / "running" / f"{job}.md")
        self.assertEqual(runner.route(self.box, job, "dev"), "")
        jobs = list((self.box / "pending").glob("*.md"))
        self.assertEqual(len(jobs), 2)
        for path in jobs:
            meta, body = runner.split_meta(path.read_text(encoding="utf-8"))
            self.assertNotIn("tool_directives", meta)
            self.assertIn(prompt, body)

    def test_masks_vault_snapshots_in_state_and_jobs(self):
        self.install()
        body = "要約して\npassword=private-value"
        ob.create(self.base / "threads/chat.md", dict(note_type="goalie-thread", thread_id="th-mask",
                  submit_seq=1), "### 人\n" + body)
        ob.create(self.base / "requests/request.md", dict(note_type="goalie-request", request_id="ob-mask",
                  submit=True), "## 依頼\n" + body + "\n## 結果\n## 経過")
        self.sync()
        for record, job in (("threads/th-mask", "th-mask-t1"), ("requests/ob-mask", "ob-mask")):
            state = ob.read(self.ws / f".goalie/{record}.json")
            for value in (json.dumps(state, ensure_ascii=False),
                          (self.box / f"pending/{job}.md").read_text(encoding="utf-8")):
                self.assertNotIn("private-value", value)
                self.assertIn("要約して", value)
                self.assertIn("（非表示）", value)


class BundledSampleTests(unittest.TestCase):
    def test_samples_live_in_goalie_folder(self):
        goalie_dir = Path(ob.__file__).resolve().parent
        self.assertTrue(ob.SAMPLES.resolve().is_relative_to(goalie_dir))
        for name in ob.FILES:
            self.assertTrue((ob.SAMPLES / name).is_file(), name)

    def test_docs_hold_examples_only(self):
        # 雛形の正本は setup_assets だけ。docs には例のノートだけを置き、雛形を複製しない。
        # goalie フォルダだけを持ち出した環境では調べない。
        examples = Path(ob.__file__).resolve().parents[2] / "docs/guides/personal-agent/obsidian-frontend/agent"
        if not examples.is_dir():
            self.skipTest("例のノートがありません")
        for name in ob.FILES:
            self.assertFalse((examples / name).exists(),
                             f"{name} の複製が docs にあります。雛形は setup_assets/obsidian-agent/ だけに置いてください")
        for example in ("ideas/p123 計画を確認する.md",
                        "events/2026-12/20261215-0905 手順書の確認.md",
                        "events/2026-12/20261219-1005 出来事 3f2a9c1d0b7e.md",
                        "threads/20261215-1000 売上報告の数字を確かめる.md"):
            self.assertTrue((examples / example).is_file(), example)
        # 提案ノートの例は、goalie が作るときと同じ判定パネルを持つ。
        panel = (ob.SAMPLES / "templates/判定.md").read_text(encoding="utf-8")
        sample = (examples / "ideas/p123 計画を確認する.md").read_text(encoding="utf-8")
        self.assertIn(panel, sample)


class IntakeIdeaTests(workspace.IntakeBase):
    """提案ノートの作成・更新・判定の直前に根拠の投稿を照合する。"""
    install = VaultTests.install
    sync = VaultTests.sync

    def decide_in_note(self, note):
        note.write_text(note.read_text(encoding="utf-8").replace('decision: ""', "decision: 承認"), encoding="utf-8")

    def test_local_approval_of_private_proposal_registers_privately(self):
        self.install()
        path = self.intake_queue(status="pending", decision=None)
        self.sync()
        note, = (self.base / "ideas").glob("*.md")
        self.assertEqual(ob.Note(note).fields["visibility"], "public")
        self.move_private()
        self.decide_in_note(note)
        self.sync()
        row = ob.read(path)
        self.assertEqual((row["status"], row["visibility"]), ("approved", "private"))
        self.assertEqual(ob.Note(note).fields["visibility"], "private")
        self.reconcile()
        state = goalie.load_work_state(goalie.work_dir(self.ws, "w1"))
        self.assertEqual(state["discovery_origin"]["visibility"], "private")

    def test_missing_post_holds_decision(self):
        self.install()
        path = self.intake_queue(status="pending", decision=None)
        self.sync()
        note, = (self.base / "ideas").glob("*.md")
        body = (self.public / "a.md").read_bytes()
        (self.public / "a.md").unlink()
        self.decide_in_note(note)
        self.sync()
        self.assertEqual(ob.read(path)["status"], "pending")
        self.assertEqual(ob.Note(note).fields["status"], "保留")
        (self.public / "a.md").write_bytes(body)
        self.sync()
        self.assertEqual(ob.read(path)["status"], "approved")
        self.assertEqual(ob.Note(note).fields["status"], "承認")
