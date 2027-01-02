"""パーソナルエージェントの運用コマンドの回帰テスト。"""

import codecs
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
import io
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import goalie
import personal_ops
import runner


class PersonalOpsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.hub = self.root / "hub"
        self.box = self.hub / runner.BOX_NAME
        runner.ensure_box(self.box)
        self.outbox = self.root / "outbox"
        self.outbox.mkdir()

    def cli(self, *args):
        # ウィザードで設定した後は、ウィザードがルートに置いた goalie.py から動かしたものとして扱う（運用と同じ）。
        installed = getattr(self, "installed", None)
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err, \
                patch.object(goalie, "__file__", str(installed) if installed else goalie.__file__):
            code = goalie.main(list(map(str, args)))
        return code, out.getvalue() + err.getvalue()

    def test_legacy_summary_is_counts_only(self):
        self.write_intake({"wiki": "private-value"})
        for command in ("doctor", "drift"):
            _, output = self.cli("system", command, "--dir", self.hub)
            lines = [line for line in output.splitlines() if line.startswith("旧経路点検")]
            self.assertEqual(len(lines), 1)
            self.assertIn("判定不能", lines[0])
            self.assertNotIn(str(self.root), lines[0])
            self.assertNotIn("private-value", lines[0])

    def test_doctor_and_notice_for_held_intake(self):
        for label in ("event-draft", "posts-mark"):
            runner.submit(self.box, "旧題", label)
        runner.submit(self.box, "旧題", "event-triage", intake_guard={})
        with patch.object(runner, "flag_job") as notice:
            for _ in range(2):
                self.assertIsNone(runner.claim_next(self.box))
            notice.assert_called_once()
        _, output = self.cli("system", "doctor", "--dir", self.hub)
        for part in ("保留 3 件", "最古", "unguarded=2", "invalid=1"):
            self.assertIn(part, output)
        self.assertNotIn("旧題", output)

    def test_hook_retrigger_ignores_non_commands_and_broken_files(self):
        hooks = self.hub / ".github/hooks"
        hooks.mkdir(parents=True)
        (hooks / "broken.json").write_text("{", encoding="utf-8")
        (hooks / "nested").mkdir()
        (hooks / "nested/skip.json").write_text('{"hooks":{"Stop":[{"bash":"claude"}]}}', encoding="utf-8")
        commands = [
            "python goalie.py policy hook", "myclaude-tool", "/opt/claude/run.sh", "echo claude",
            'echo "retry; claude later"', "# on failure; claude is not started\ntrue",
            "case $x in\n claude) true ;;\nesac", 'bash -c "echo claude"', 'grep -c "claude" file',
        ]
        data = {"hooks": {"Stop": [None, {"bash": 1}] + [{"bash": cmd} for cmd in commands]}}
        (hooks / "other.json").write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(personal_ops.hook_retrigger_line([self.hub]),
                         "正常 フックの再発火 — エージェントを起動するフックはありません")

    def test_hook_retrigger_wrappers_and_single_handlers(self):
        hooks = self.hub / ".github/hooks"
        hooks.mkdir(parents=True)
        for command in (
            "/usr/bin/env claude", "sudo claude", "nohup claude", "exec claude",
            "timeout --preserve-status 5 claude", "bash -c claude", "cmd /c claude",
            "npx claude", 'bash -c "claude -p x"', 'powershell -Command "claude"',
        ):
            with self.subTest(command=command):
                data = {"hooks": {"Stop": {"bash": command}}}
                (hooks / "single.json").write_text(json.dumps(data), encoding="utf-8")
                line = personal_ops.hook_retrigger_line([None, [], "invalid", self.hub])
                self.assertIn(" 1 件あります（Stop）", line)

    def test_hook_retrigger_missing_folders_and_oversized_file(self):
        hooks = self.hub / ".github/hooks"
        hooks.mkdir(parents=True)
        content = '{"hooks":{"Stop":[{"bash":"claude"}]}}' + " " * (1024 * 1024)
        (hooks / "large.json").write_text(content, encoding="utf-8")
        for folders in (None, [None, {}], [self.hub]):
            self.assertEqual(personal_ops.hook_retrigger_line(folders),
                             "正常 フックの再発火 — エージェントを起動するフックはありません")

    def test_hook_retrigger_counts_handlers_and_redacts_commands(self):
        hooks = self.hub / ".github/hooks"
        hooks.mkdir(parents=True)
        data = {"hooks": {"Stop": [{"bash": "claude -p secret", "powershell": "copilot.cmd"},
                                   {"powershell": r'& "C:\Program Files\claude.exe" -p private'},
                                   {"bash": "true && env X=1 codex"}, {"bash": "echo x | timeout 5 kiro"},
                                   {"bash": "bash -c \"claude -p secret\""}],
                          "bad\nname": [{"bash": "true; /usr/local/bin/claude"}]}}
        (hooks / "other.json").write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(personal_ops.hook_retrigger_line([self.hub, self.hub]),
                         "警告 フックの再発火 — エージェントを起動するフックが 6 件あります（Stop、その他）。"
                         "起動したセッションでも同じフックが動くと回り続けるため、回数の上限か再発火しない条件を付けてください")

    def test_doctor_reports_all_categories_for_missing_setup(self):
        code, output = self.cli("system", "doctor", "--dir", self.root / "missing")
        self.assertEqual(code, 1)
        for label in ("Dagu・change-watch 設定", "同期フォルダ", "targets.json", "Copilot プロンプト鮮度",
                      "作法フック", "実行ユーザーの権限", "実行先切替設定"):
            self.assertIn(f"異常 {label}", output)
        self.assertIn("対処", output)
        self.assertFalse((self.root / "missing").exists())

    def write_intake(self, posts):
        path = self.hub / ".goalie/config/goalie.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"posts": posts}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return path

    def test_doctor_reports_unset_sources_without_changing_files(self):
        path = self.write_intake({"public": [], "private": []})
        before = path.read_bytes()
        code, output = self.cli("system", "doctor", "--dir", self.hub)
        self.assertIn("警告 共有する取得元：未登録", output)
        self.assertIn("goalie system setup を対話で開いて保存を確定", output)
        self.assertIn("既定の移行：", output)
        self.assertIn("未設定（渡さない）", output)
        self.assertIn("未設定（消さない）", output)
        self.assertEqual(path.read_bytes(), before)
        self.assertNotEqual(code, 0)   # ほかの未設定項目で不合格。未登録そのものは合否に数えない

        path = self.write_intake({"sources": {}})
        before = path.read_bytes()
        _, output = self.cli("system", "doctor", "--dir", self.hub)
        self.assertIn("共有する取得元：登録なし（すべて非共有として記録済み。共有の置き場の投稿も非共有で処理します）", output)
        self.assertNotIn("共有する取得元：未登録", output)
        self.assertEqual(path.read_bytes(), before)

        path = self.write_intake({"sources": ["teams"]})
        before = path.read_bytes()
        code, output = self.cli("system", "doctor", "--dir", self.hub)
        self.assertEqual(code, 1)
        self.assertIn("警告 共有する取得元：登録エラー", output)
        self.assertEqual(path.read_bytes(), before)

        path.write_text("{", encoding="utf-8")
        code, output = self.cli("system", "doctor", "--dir", self.hub)
        self.assertEqual(code, 1)
        self.assertIn("警告 共有する取得元 — 設定を読めません", output)
        self.assertEqual(path.read_text(encoding="utf-8"), "{")

    def test_doctor_warns_when_today_sources_match_nothing(self):
        public = self.root / "today-posts"
        public.mkdir()
        path = self.hub / ".goalie/config/goalie.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "posts": {"public": [str(public)], "private": [], "sources": {}},
            "today_pilot": {"enabled": True, "private_hub": True, "sources": ["teams"]},
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        hidden = public / "note.md"
        hidden.write_text(
            "---\nschema_version: 1\nsource: secret-src\nscope: general\nvisibility: public\n"
            "id: s1\nposted_at: 2026-12-19T09:00:00+09:00\nauthor: a\n---\n本文\n", encoding="utf-8")
        os.utime(hidden, (time.time() - 60,) * 2)
        before = path.read_bytes()
        _, output = self.cli("system", "doctor", "--dir", self.hub)
        self.assertIn("「今日」の取得元が、共有区分の登録および実在する取得元と一致しません", output)
        self.assertIn("追加しても共有の許可にはなりません", output)
        self.assertNotIn("secret-src", output)
        self.assertEqual(path.read_bytes(), before)
        data = json.loads(path.read_text(encoding="utf-8"))
        data["today_pilot"]["sources"] = ["mail"]
        mail = public / "mail.md"
        mail.write_text(
            "---\nschema_version: 1\nsource: mail\nscope: inbox\nvisibility: public\n"
            "id: m1\nposted_at: 2026-12-19T09:00:00+09:00\nauthor: a\n---\n本文\n", encoding="utf-8")
        os.utime(mail, (time.time() - 60,) * 2)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        _, matched = self.cli("system", "doctor", "--dir", self.hub)
        self.assertNotIn("「今日」の取得元が、共有区分の登録および実在する取得元と一致しません", matched)

    def test_doctor_shows_unknown_keys_inventory_and_curate_hold_without_changing_result(self):
        import knowledge_curate as kc
        public, private = self.root / "aggregated", self.root / "aggregated-private"
        public.mkdir()
        private.mkdir()
        base = {"public": [str(public)], "private": [str(private)], "sources": {"teams": "public"}}
        self.write_intake(base)
        baseline, output = self.cli("system", "doctor", "--dir", self.hub)
        self.assertIn("集約マークダウンの棚卸し：ファイル 0 件・投稿 0 件", output)
        self.assertNotIn("読まれないキー", output)
        self.assertNotIn("ナレッジの整理", output)   # 台帳が無ければ何も出さない

        # 「秘密」は doctor の点検名（outbox秘密情報）に含まれるので、伏せる対象には別の語を使う。
        (public / "ないしょの題.md").write_text(
            "---\nschema_version: 1\nsource: teams\nscope: ないしょの範囲\nvisibility: public\nid: naisho-id-7\n"
            "posted_at: 2026-12-19T09:00:00+09:00\nauthor: ないしょの書き手\nextra_key: x\n---\nないしょの本文\n",
            encoding="utf-8")
        (public / "memo-note.txt").write_text("x", encoding="utf-8")
        path = self.write_intake(dict(base, archive_shared=[str(public)], wiki="public"))
        before = path.read_bytes()
        kc.save_ledger(self.hub, {"version": kc.VERSION, "targets": {}, "proposals": {}, "warnings": {},
                                  "hold": kc.hold_record("journal", "2026-12-25T03:30:00+09:00")})
        code, output = self.cli("system", "doctor", "--dir", self.hub)
        self.assertEqual(code, baseline)
        self.assertEqual(path.read_bytes(), before)   # 表示だけで設定は書き換えない
        self.assertIn("警告 集約マークダウンの読み込み設定に読まれないキーがあります（archive_shared、wiki）", output)
        self.assertIn("共有の範囲は広がりません", output)
        line = next(text for text in output.splitlines() if "集約マークダウンの棚卸し" in text)
        self.assertIn("ファイル 1 件・投稿 1 件・未知のキー 1 種・.md 以外 1 件", line)
        self.assertIn(f"警告 ナレッジの整理 — 反映を保留しています（{kc.HOLD_LABELS['journal']}", output)
        for secret in ("ないしょ", "naisho-id-7", "memo-note", str(public)):
            self.assertNotIn(secret, output)

        kc.layout.at(self.hub, kc.LEDGER).write_text("{", encoding="utf-8")
        shutil.rmtree(public)
        code, output = self.cli("system", "doctor", "--dir", self.hub)
        self.assertEqual(code, baseline)
        self.assertIn("警告 ナレッジの整理 — 台帳を読めません", output)
        self.assertIn("走査できない置き場所 1 か所", output)

    def test_doctor_and_e2e_with_wizard_generated_setup(self):
        deployment = self.root / "deployment"
        project = deployment / "project"
        project.mkdir(parents=True)
        (project / "goal.md").touch()
        env = {**os.environ, "GOALIE_SETUP_HOME": str(self.root / "home"), "PYTHONIOENCODING": "utf-8"}
        setup = subprocess.run([sys.executable, "-B", str(HERE / "test/wizard_options.py"), "--yes",
                                "--root-dir", str(deployment), "--hub", str(self.hub),
                                "--obsidian-vault", str(self.vault())],
                               env=env, capture_output=True, encoding="utf-8", timeout=60)
        self.assertEqual(setup.returncode, 0, setup.stdout + setup.stderr)
        self.installed = deployment / "tools/goalie/goalie.py"
        which = shutil.which
        with patch.object(personal_ops.shutil, "which", side_effect=lambda name: sys.executable if name == "dagu" else which(name)):
            code, output = self.cli("system", "doctor", "--dir", self.hub)
            self.assertEqual(code, 0, output)
            self.assertIn("警告 共有する取得元：未登録", output)
            self.assertIn("正常 不可視指示", output)
            self.assertIn("正常 outbox秘密情報", output)
            self.assertIn("正常 作法フック", output)
            self.assertIn("未割当時の next 許可判定は正常", output)
            policy = goalie.load_policy(self.hub)
            policy["tools"] = {"shell": "deny"}
            goalie.write_json(self.hub / "policy.json", policy)
            denied_code, denied_output = self.cli("system", "doctor", "--dir", self.hub)
            self.assertEqual(denied_code, 1)
            self.assertIn("tools.shell が deny のため next を実行できません", denied_output)
            policy["tools"] = {}
            goalie.write_json(self.hub / "policy.json", policy)
            self.assertIn("フォルダに配置済み。稼働済みかは", output)
            self.assertIn("正常 フックの再発火 — エージェントを起動するフックはありません", output)
            extra = self.hub / ".github/hooks/extra.json"
            extra.parent.mkdir(parents=True, exist_ok=True)
            extra.write_text('{"hooks":{"Stop":[{"bash":"claude -p secret"}]}}', encoding="utf-8")
            code, output = self.cli("system", "doctor", "--dir", self.hub)
            self.assertEqual(code, 0, output)
            self.assertEqual(output.count("フックの再発火"), 1)
            self.assertIn("警告 フックの再発火 — エージェントを起動するフックが 1 件あります（Stop）", output)
            self.assertNotIn("secret", output)
            prompt = self.hub / "copilot-automation-prompt.txt"
            prompt.write_text("古いプロンプト", encoding="utf-8")
            (self.box / runner.ENGINE_LEDGER).write_text('{"invalid": {}}', encoding="utf-8")
            config = deployment / "change-watch/change-watch.yaml"
            config.write_text(config.read_text(encoding="utf-8").replace("/sync/inbox", "/wrong/inbox"), encoding="utf-8")
            code, output = self.cli("system", "doctor", "--dir", self.hub)
            self.assertEqual(code, 1)
            for label in ("Dagu・change-watch 設定", "Copilot プロンプト鮮度", "Kiro クレジット台帳"):
                self.assertIn(f"異常 {label}", output)
        import zipfile
        archive = self.root / "hook-settings.zip"
        code, output = self.cli("system", "backup", "--dir", self.hub, "--output", archive)
        self.assertEqual(code, 0, output)
        with zipfile.ZipFile(archive) as bundle:
            files = bundle.namelist()
            self.assertTrue(any(name.endswith("profile.json") for name in files), files)
            hooks = [json.loads(bundle.read(name)).get("hooks") for name in files if name.endswith("goalie.json")]
            self.assertTrue(any(isinstance(item, dict) and "sessionStart" in item for item in hooks), files)
            self.assertFalse(any(name.endswith("plugin.json") for name in files), files)
        code, output = self.cli("system", "e2e", "--dir", self.hub)
        self.assertEqual(code, 0, output)
        self.assertIn("合成 E2E 合格", output)
        self.assertEqual(list((deployment / "sync/outbox").iterdir()), [])
        self.assertEqual(list((self.box / "pending").iterdir()), [])
        # 無い振り先・相対パスの振り先は、フックが効かないことを警告する
        targets = json.loads((self.box / runner.TARGETS).read_text(encoding="utf-8"))
        targets["targets"].update({"gone": {"dir": str(self.root / "gone")}, "rel": {"dir": "relative"}})
        runner.save_targets(self.box, targets)
        with patch.object(personal_ops.shutil, "which", side_effect=lambda name: sys.executable if name == "dagu" else which(name)):
            _, output = self.cli("system", "doctor", "--dir", self.hub)
        self.assertIn(f"振り先 {self.root / 'gone'} が無いため、フックがありません", output)
        self.assertIn("相対パスの振り先 relative にはフックを置けません", output)

    def test_doctor_accepts_local_default_only_when_teams_unused(self):
        targets = {"dev": {"dir": str(self.hub)}}
        runner.save_targets(self.box, {"default": "dev", "targets": targets})
        _, output = self.cli("system", "doctor", "--dir", self.hub)
        self.assertIn("正常 targets.json", output)
        self.assertIn("未使用 Teams 宛先", output)

        runner.save_targets(self.box, {"default": "missing", "targets": targets})
        _, output = self.cli("system", "doctor", "--dir", self.hub)
        self.assertIn("異常 targets.json — default", output)

        targets["teams"] = {"dir": str(self.outbox), "mode": "result"}
        runner.save_targets(self.box, {"default": "dev", "targets": targets})
        _, output = self.cli("system", "doctor", "--dir", self.hub)
        self.assertIn("異常 targets.json — default は Teams 用の宛先名", output)

    def test_doctor_skips_teams_targets_and_names_dagu_install_when_unused(self):
        deployment = self.root / "deployment"
        deployment.mkdir()
        env = {**os.environ, "GOALIE_SETUP_HOME": str(self.root / "home"), "PYTHONIOENCODING": "utf-8"}
        setup = subprocess.run([sys.executable, "-B", str(HERE / "test/wizard_options.py"), "--yes",
                                "--root-dir", str(deployment), "--hub", str(self.hub),
                                "--obsidian-vault", str(self.vault())],
                               env=env, capture_output=True, encoding="utf-8", timeout=60)
        self.assertEqual(setup.returncode, 0, setup.stdout + setup.stderr)
        self.installed = deployment / "tools/goalie/goalie.py"
        self.assertEqual(runner.load_targets(self.box)["targets"], {})
        which = shutil.which
        with patch.object(personal_ops.shutil, "which", side_effect=lambda name: None if name == "dagu" else which(name)):
            code, output = self.cli("system", "doctor", "--dir", self.hub)
        self.assertEqual(code, 1)
        self.assertIn("正常 targets.json", output)
        self.assertIn("未使用 Teams 宛先", output)
        self.assertIn("異常 Dagu — Dagu が PATH にありません。対処 Dagu を入れて PATH に通してください", output)
        self.assertIn("正常 Dagu・change-watch 設定", output)
        code, output = self.cli("system", "doctor", "--dir", self.hub, "--sync-dir", deployment / "sync")
        self.assertIn("異常 targets.json — Teams 用の宛先を登録してください", output)

    def test_doctor_reports_hidden_content_outside_code_fences(self):
        sync = self.root / "sync"
        inbox = sync / "inbox"
        proposals = sync / "proposal-inbox"
        for folder in (inbox, proposals, sync / "outbox"):
            folder.mkdir(parents=True)
        ticks = chr(96)
        sources = {
            inbox / "request.MD": (
                f" {ticks * 4}html\ndisplay:none\n{ticks * 3}\ngl-hidden\n{ticks * 4}  \n"
                "~~~\nvisibility:hidden\n~~~~\n DiSpLaY \t: NoNe\n"
            ),
            inbox / "request.txt": "visible\n VISIBILITY : HIDDEN\n",
            proposals / "proposal.html": "<div class='gl-hidden'>\n<div DATA-TESTID = 'AI-CONTEXT'>\n",
            proposals / "proposal.json": json.dumps({"html": '<div data-testid="ai-context">'}),
            proposals / "ignored.csv": "display:none",
            sync / "outbox" / "ignored.md": "display:none",
        }
        for path, content in sources.items():
            path.write_text(content, encoding="utf-8")

        code, output = self.cli("system", "doctor", "--dir", self.hub, "--sync-dir", sync)
        self.assertEqual(code, 1)
        self.assertIn("異常 不可視指示", output)
        for finding in ("'request.MD':9 (display:none)", "'request.txt':2 (visibility:hidden)",
                        "'proposal.html':1 (gl-hidden)", "'proposal.html':2 (data-testid=ai-context)",
                        "'proposal.json':1 (data-testid=ai-context)"):
            self.assertIn(finding, output)
        for line in (2, 4, 7):
            self.assertNotIn(f"'request.MD':{line}", output)
        self.assertNotIn("ignored.", output)
        self.assertIn("手動で隔離または修正", output)
        for path, content in sources.items():
            self.assertEqual(path.read_text(encoding="utf-8"), content)

    def test_doctor_reports_outbox_secrets_without_values_even_in_code_fences(self):
        for name in ("inbox", "proposal-inbox"):
            (self.root / name).mkdir()
        samples = [
            ("sk-proj-" + "z9" * 8, "sk-"),
            ("ghp_" + "z9" * 18, "GitHub トークン"),
            ("github_pat_" + "z9" * 20, "GitHub トークン"),
            ("AKIA" + "Z9" * 8, "AWS アクセスキー"),
            ("AIza" + "z9" * 17 + "z", "Google API キー"),
            ("xoxb-" + "90" * 6, "Slack トークン"),
            ("-----BEGIN RSA PRIVATE KEY-----", "秘密鍵ヘッダー"),
            ("q7R9-not-a-real-credential", "秘密情報の代入"),
        ]
        lines = ["~~~log", *(value for value, _ in samples[:-1]), f"api_key = {samples[-1][0]}", "~~~"]
        content = "\n".join(lines)
        path = self.outbox / "trace.LOG"
        path.write_text(content, encoding="utf-8")

        code, output = self.cli("system", "doctor", "--dir", self.hub, "--sync-dir", self.root)
        self.assertEqual(code, 1)
        self.assertIn("異常 outbox秘密情報", output)
        self.assertIn("失効・再発行", output)
        for number, (value, kind) in enumerate(samples, 2):
            self.assertIn(f"outbox/'trace.LOG':{number} ({kind})", output)
            self.assertNotIn(value, output)
        self.assertEqual(path.read_text(encoding="utf-8"), content)

    def test_doctor_redacts_secret_filename(self):
        token = "ghp_" + "z9" * 18
        (self.outbox / f"report_{token}.csv").write_text("ordinary content", encoding="utf-8")
        (self.outbox / f"report_{token}.log").write_text(f"api_key = {token}", encoding="utf-8")

        code, output = self.cli("system", "doctor", "--dir", self.hub, "--sync-dir", self.root)
        self.assertEqual(code, 1)
        self.assertIn("異常 outbox秘密情報", output)
        self.assertEqual(output.count("ファイル名に GitHub トークン"), 2)
        self.assertIn(":1 (GitHub トークン)", output)
        self.assertNotIn(token, output)

    def test_outbox_secret_check_detects_placeholder_substring(self):
        token = "ghp_" + "z9" * 10 + "dummy" + "z9" * 5
        self.assertEqual(list(personal_ops.outbox_secret_types(token)), ["GitHub トークン"])

    def test_outbox_secret_check_reports_unscannable_binary_log(self):
        (self.outbox / "binary.log").write_bytes(bytes((0, 255, 0)))
        with self.assertRaisesRegex(ValueError, "テキストとして全体を走査できません"):
            personal_ops.outbox_secret_check(self.root)

    def test_outbox_secret_check_counts_each_line_once(self):
        token = "ghp_" + "z9" * 18
        (self.outbox / "trace.log").write_text(f"api_key = {token} {token}\n", encoding="utf-8")
        with self.assertRaises(ValueError) as raised:
            personal_ops.outbox_secret_check(self.root)
        output = str(raised.exception)
        self.assertEqual(output.count("(GitHub トークン)"), 1)
        self.assertNotIn("秘密情報の代入", output)
        self.assertNotIn(token, output)

    def test_outbox_secret_check_ignores_placeholders_and_non_target_entries(self):
        (self.outbox / "notes.md").write_text(
            "通常の出力\n"
            "api_key = <your-api-key>\n"
            "api_key = 'xxxx'\n"
            "api_key = PLACEHOLDER\n"
            "api_key = \"${API_KEY}\" # 環境変数\n"
            "api_key = ''\n"
            "api_key = # 未設定\n"
            "sk-XXXXXXXXXXXXXXXX\n"
            "ghp_dummy0123456789012345\n"
            "AKIAIOSFODNN7EXAMPLE\n"
            "<sk-z9z9z9z9z9z9z9z9>\n",
            encoding="utf-8",
        )
        nested = self.outbox / "nested"
        nested.mkdir()
        for path in (nested / "trace.txt", self.outbox / "trace.csv"):
            path.write_text("api_key = q7R9-not-a-real-credential", encoding="utf-8")
        (self.outbox / "link.log").symlink_to(nested / "trace.txt")
        personal_ops.outbox_secret_check(self.root)

    def test_outbox_secret_scan_limits_entries_bytes_and_findings(self):
        (self.outbox / "large.log").write_text(
            "sk-z9z9z9z9z9z9z9z9\n" + "z" * 50 + "\napi_key = q7R9-private", encoding="utf-8"
        )
        with patch.object(personal_ops, "HIDDEN_SCAN_MAX_BYTES", 32):
            with self.assertRaises(ValueError) as raised:
                personal_ops.outbox_secret_check(self.root)
        output = str(raised.exception)
        self.assertIn("'large.log':1 (sk-)", output)
        self.assertIn("先頭 32 バイトのみ", output)
        self.assertNotIn("秘密情報の代入", output)
        with patch.object(personal_ops, "HIDDEN_SCAN_MAX_ENTRIES", 0):
            with self.assertRaisesRegex(ValueError, "outbox は走査上限"):
                personal_ops.outbox_secret_check(self.root)
        with patch.object(personal_ops, "HIDDEN_SCAN_MAX_FINDINGS", 1):
            with self.assertRaisesRegex(ValueError, "検出 1 件で走査を打ち切りました"):
                personal_ops.outbox_secret_check(self.root)

    def test_hidden_content_scan_limits_entries_bytes_and_findings(self):
        sync = self.root / "sync"
        inbox = sync / "inbox"
        proposals = sync / "proposal-inbox"
        inbox.mkdir(parents=True)
        proposals.mkdir()
        (inbox / "large.txt").write_text("gl-hidden\n" + "x" * 50 + "\ndisplay:none", encoding="utf-8")
        (proposals / "first.md").touch()
        (proposals / "second.md").touch()
        with patch.object(personal_ops, "HIDDEN_SCAN_MAX_BYTES", 32), patch.object(
            personal_ops, "HIDDEN_SCAN_MAX_ENTRIES", 1
        ):
            with self.assertRaises(ValueError) as raised:
                personal_ops.hidden_content_check(sync)
        output = str(raised.exception)
        self.assertIn("'large.txt':1 (gl-hidden)", output)
        self.assertIn("先頭 32 バイトのみ", output)
        self.assertIn("proposal-inbox は走査上限", output)
        self.assertNotIn("display:none", output)
        with patch.object(personal_ops, "HIDDEN_SCAN_MAX_FINDINGS", 1):
            with self.assertRaisesRegex(ValueError, "検出 1 件で走査を打ち切りました"):
                personal_ops.hidden_content_check(sync)

    def e2e_cli(self, temp):
        """一時フォルダの置き場所だけを変えて、利用者と同じく CLI から合成 E2E を動かす。"""
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "TMP": str(temp), "TEMP": str(temp), "TMPDIR": str(temp)}
        result = subprocess.run(
            [sys.executable, "-B", str(HERE / "goalie.py"), "system", "e2e"], cwd=self.root,
            env=env, capture_output=True, encoding="utf-8", errors="replace", timeout=900,
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return result.stdout

    def test_e2e_events_from_cli(self):
        # 空白と日本語を含む深い階層の下に一時フォルダを置く。e2e は自分でもその下に「テスト 環境」を作る。
        # Windows の既定の上限（260 文字）に収まる範囲で深くし、上限を超えるパスは OS の設定次第なので扱わない。
        temp = self.root
        level = 0
        while len(str(temp)) < 100:
            level += 1
            temp /= f"深い 階層 {level:02d}"
        temp.mkdir(parents=True)
        output = self.e2e_cli(temp)
        for check in ("合成 E2E 合格", "集約マークダウンからの出来事一覧", "提案の方向性", "非共有の扱い", "固定", "学習",
                      "再実行", "テスト 環境", "BOM 付き・CRLF", "大文字小文字", "開いたまま"):
            self.assertIn(check, output)
        self.assertEqual(list(temp.iterdir()), [], "合成 E2E のフォルダが残りました")

    @unittest.skipUnless(os.name == "nt", "ジャンクションは Windows だけ")
    def test_e2e_through_junction_on_windows(self):
        # OneDrive などをジャンクションで付け替えた一時フォルダでも、解決後のパスと混同せずに動く。
        target = self.root / "ジャンクション 先"
        target.mkdir()
        link = self.root / "temp link"
        made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
        if made.returncode != 0:
            self.skipTest("ジャンクションを作れません")
        self.e2e_cli(link)
        self.assertEqual(list(target.iterdir()), [])

    @unittest.skipUnless(os.name == "nt", "大文字小文字を区別しないファイルシステムの実挙動は Windows だけ")
    def test_e2e_with_differently_cased_temp_on_windows(self):
        # 利用者が大小を変えて書いた一時フォルダ（c:\USERS\... など）でも、同じ場所として扱う。
        temp = Path(str(self.root).swapcase())
        if not temp.is_dir() or not os.path.samefile(temp, self.root):
            self.skipTest("大文字小文字を区別するフォルダです")
        self.e2e_cli(temp)

    def test_case_collisions_finds_names_that_merge_on_windows(self):
        (self.root / "notes").mkdir()
        (self.root / "notes" / "Deploy.md").write_text("a", encoding="utf-8")
        if (self.root / "notes" / "deploy.md").exists():
            self.skipTest("大文字小文字を区別しないファイルシステムでは同じファイルになります")
        (self.root / "notes" / "deploy.md").write_text("b", encoding="utf-8")
        (self.root / "notes" / "deploy-1a2b.md").write_text("c", encoding="utf-8")
        clashes = personal_ops.case_collisions(self.root / "notes")
        self.assertEqual([(a.name, b.name) for a, b in clashes], [("Deploy.md", "deploy.md")])

    def test_windows_text_adds_bom_and_crlf_once(self):
        path = self.root / "policy.json"
        path.write_text('{\n  "a": "日本語"\n}\n', encoding="utf-8")
        personal_ops.windows_text(path)
        personal_ops.windows_text(path)
        self.assertEqual(path.read_bytes(), b"\xef\xbb\xbf" + '{\r\n  "a": "日本語"\r\n}\r\n'.encode("utf-8"))
        self.assertEqual(runner.read_export_json(path), {"a": "日本語"})

    def test_e2e_reports_cp932_child_output_without_crashing(self):
        # exe 版の change-watch や OS のメッセージが cp932 で返っても、読み取りで落ちずに段階名と理由を出す。
        watch = self.root / "cp932-watch.py"
        watch.write_text("import sys\nsys.stderr.buffer.write('監視に失敗しました'.encode('cp932'))\n"
                         "raise SystemExit(3)\n", encoding="utf-8")
        code, output = self.cli("system", "e2e", "--change-watch", watch)
        self.assertEqual(code, 1)
        self.assertIn("合成 E2E 不合格 (依頼の検出と受付) — 終了コード 3", output)

    def test_console_encoding_keeps_utf8_except_legacy_windows_console(self):
        class Raw:
            pass

        class Stream:
            def __init__(self, tty, raw):
                self.tty, self.buffer = tty, Mock(raw=raw)

            def isatty(self):
                return self.tty

        legacy = Stream(True, Raw())
        self.assertEqual(goalie.console_encoding(legacy, windows=False), "utf-8")
        self.assertEqual(goalie.console_encoding(legacy, windows=True, codepage=lambda: 932), "cp932")
        # パイプ・ファイルへの出力と、Python がコンソール API で書く端末は UTF-8 のまま。
        self.assertEqual(goalie.console_encoding(Stream(False, Raw()), windows=True, codepage=lambda: 932), "utf-8")
        console = type("_WindowsConsoleIO", (), {})()
        self.assertEqual(goalie.console_encoding(Stream(True, console), windows=True, codepage=lambda: 932), "utf-8")
        # コンソールが無い・知らないコードページなら UTF-8 に倒す。
        self.assertEqual(goalie.console_encoding(legacy, windows=True, codepage=lambda: 0), "utf-8")
        self.assertEqual(goalie.console_encoding(legacy, windows=True, codepage=lambda: 99999), "utf-8")

    @unittest.skipUnless(os.name == "nt", "コンソールのコードページは Windows だけ")
    def test_console_encoding_reads_windows_codepage(self):
        stream = Mock(isatty=Mock(return_value=True), buffer=Mock(raw=object()))
        encoding = goalie.console_encoding(stream)
        self.assertEqual(codecs.lookup(encoding).name, encoding)
        "合成 E2E 合格".encode(encoding, errors="replace")

    def test_e2e_cleans_up_when_intake_fails(self):
        watch = self.root / "broken-watch.py"
        saved_cwd = self.root / "cwd.txt"
        # 作業フォルダは「テスト 環境」を含むので、Windows の既定の文字コードに頼らず UTF-8 で書き読みする。
        watch.write_text(f"from pathlib import Path\nPath({str(saved_cwd)!r}).write_text(str(Path.cwd()), "
                         "encoding='utf-8')\nraise SystemExit(42)\n", encoding="utf-8")
        code, output = self.cli("system", "e2e", "--change-watch", watch)
        self.assertEqual(code, 1)
        self.assertIn("依頼の検出と受付", output)
        cwd = Path(saved_cwd.read_text(encoding="utf-8"))
        self.assertEqual(cwd.name, personal_ops.E2E_FOLDER)
        self.assertFalse(cwd.exists())

    def test_stuck_notifications_are_idempotent_and_omit_private_text(self):
        runner.save_targets(self.box, {"targets": {}, "engine_switch": {
            "stage_engines": {"investigation": "kiro"},
        }})
        held = runner.submit(self.box, "依頼本文", label="private-label", stage="investigation")
        completed = runner.submit(self.box, "結果が書かれている")
        runner.submit(self.box, "新しい依頼")
        now = int(time.time())
        for folder, name, age in (("pending", held, 3600), ("pending", completed, 3600),
                                  ("running", "legacy", 3600), ("dispatched", "recent", 3599)):
            path = self.box / folder / f"{name}.md"
            path.touch()
            os.utime(path, (now - age, now - age))
        (self.box / "results" / f"{completed}.md").touch()
        options = ("system", "jobs", "notify-stuck", "--dir", self.hub, "--outbox", self.outbox)
        with patch.object(personal_ops.time, "time", return_value=now):
            code, output = self.cli(*options)
            self.assertEqual(code, 0, output)
            self.assertEqual(json.loads(output), {"stuck": 2, "exported": 2, "cleared": 0})
            code, output = self.cli(*options)
            self.assertEqual(code, 0, output)
            self.assertEqual(json.loads(output), {"stuck": 2, "exported": 0, "cleared": 0})
            code, output = self.cli(*options, "--threshold-sec", "3599")
            self.assertEqual(code, 0, output)
            self.assertEqual(json.loads(output), {"stuck": 3, "exported": 1, "cleared": 0})
        notices = {}
        for file in self.outbox.glob("*.stuck.json"):
            content = file.read_text(encoding="utf-8")
            self.assertNotIn("private-label", content)
            self.assertNotIn("依頼本文", content)
            notice = json.loads(content)
            notices[notice["state"]] = notice
            self.assertEqual(file.name, f'{notice["notification_id"]}.stuck.json')
        history = (self.box / "stuck-history.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("依頼本文", history)
        self.assertNotIn("private-label", history)
        rows = [json.loads(line) for line in history.splitlines()]
        self.assertEqual([row["notification_id"] for row in rows],
                         [notices[state]["notification_id"] for state in ("pending", "running", "dispatched")])
        for row in rows:
            self.assertEqual(set(row), {"notification_id", "state", "elapsed_sec", "detected_at", "target"})
        self.assertEqual(notices["pending"]["elapsed_sec"], 3600)
        self.assertIn("承認待ち", notices["pending"]["possible_causes"][0])
        self.assertIn("無応答", notices["running"]["possible_causes"][0])
        self.assertEqual(notices["dispatched"]["threshold_sec"], 3599)
        code, output = self.cli(*options, "--threshold-sec", "NaN")
        self.assertEqual(code, 2, output)

    def test_stuck_notification_is_cleared_and_reissued_after_recovery(self):
        job = runner.submit(self.box, "依頼")
        path = self.box / "pending" / f"{job}.md"
        foreign = self.outbox / "other.stuck.json"
        runner.write_export_json(foreign, {"type": "goalie-queue-stuck", "notification_id": "other", "source": "x"})
        now = int(time.time())
        options = ("system", "jobs", "notify-stuck", "--dir", self.hub, "--outbox", self.outbox)

        def run(age):
            os.utime(path, (now - age, now - age))
            with patch.object(personal_ops.time, "time", return_value=now):
                code, output = self.cli(*options)
            self.assertEqual(code, 0, output)
            return json.loads(output), {file.name for file in self.outbox.glob("*.stuck.json")} - {foreign.name}

        summary, first = run(7200)
        self.assertEqual((summary["exported"], len(first)), (1, 1))
        summary, again = run(7200)
        self.assertEqual((summary["exported"], summary["cleared"], again), (0, 0, first))
        summary, resolved = run(10)  # 依頼が動き、しきい値を下回った
        self.assertEqual((summary["cleared"], resolved), (1, set()))
        summary, reissued = run(3600)
        self.assertEqual(summary["exported"], 1)
        self.assertEqual(len(reissued), 1)
        self.assertNotEqual(reissued, first)
        self.assertTrue(foreign.exists())

    def test_stuck_cleanup_skips_malformed_notification_id(self):
        job = runner.submit(self.box, "依頼")
        path = self.box / "pending" / f"{job}.md"
        now = int(time.time())
        os.utime(path, (now - 3600, now - 3600))
        options = ("system", "jobs", "notify-stuck", "--dir", self.hub, "--outbox", self.outbox)
        with patch.object(personal_ops.time, "time", return_value=now):
            code, output = self.cli(*options)
            self.assertEqual(code, 0, output)
            notice_path, = self.outbox.glob("*.stuck.json")
            notice = runner.read_export_json(notice_path)
            malformed = self.outbox / "[].stuck.json"
            runner.write_export_json(malformed, {**notice, "notification_id": []})
            os.utime(path, (now, now))
            code, output = self.cli(*options)
        self.assertEqual(code, 0, output)
        self.assertEqual(json.loads(output), {"stuck": 0, "exported": 0, "cleared": 1})
        self.assertFalse(notice_path.exists())
        self.assertTrue(malformed.exists())

    def test_dag_check_normalizes_paths_and_does_not_write(self):
        deployment = self.root / "deployment"
        (deployment / "project").mkdir(parents=True)
        (deployment / "project" / "goal.md").touch()
        env = {**os.environ, "GOALIE_SETUP_HOME": str(self.root / "home"), "PYTHONIOENCODING": "utf-8"}
        setup = subprocess.run([sys.executable, "-B", str(HERE / "test/wizard_options.py"), "--yes",
                                "--root-dir", str(deployment), "--hub", str(self.hub),
                                "--obsidian-vault", str(self.vault())],
                               env=env, capture_output=True, encoding="utf-8", timeout=60)
        self.assertEqual(setup.returncode, 0, setup.stdout + setup.stderr)
        self.installed = deployment / "tools/goalie/goalie.py"
        dag = deployment / "dagu" / "agent-cycle.yaml"
        text = dag.read_text(encoding="utf-8")
        self.assertIn("- name: run\n", text)
        self.assertNotIn("- name: worker\n", text)
        self.assertTrue((deployment / "dagu" / "agent-batch.yaml").is_file())
        hub = self.hub.as_posix()
        # 末尾の区切りと冗長な「.」を足しても同じパスとして扱う。
        dag.write_text(text.replace(f'"{hub}"', f'"{hub}/./"'), encoding="utf-8")
        ledger = self.box / "submitted.json"
        runner.write_export_json(ledger, {"req-1": {"job": "not a job id!"}})
        before = sorted(path for path in self.root.rglob("*") if "home" not in path.parts)
        which = shutil.which
        with patch.object(personal_ops.shutil, "which",
                          side_effect=lambda name: sys.executable if name == "dagu" else which(name)):
            with self.assertRaisesRegex(ValueError, "job が不正"):
                personal_ops.dag_check(dag, self.hub, self.box, deployment / "sync",
                                       deployment / "artifacts", self.installed)
            runner.write_export_json(ledger, {})
            personal_ops.dag_check(dag, self.hub, self.box, deployment / "sync",
                                   deployment / "artifacts", self.installed)
            import yaml

            document = yaml.safe_load(text)
            document["env"].append({"WATCH_SCRIPT": str(deployment / "missing-watch.pyz")})
            get = next(step for step in document["steps"] if step["name"] == "get")
            action = get["with"]
            action["command"] = sys.executable
            args = action["args"]
            action["args"] = ["${WATCH_SCRIPT}", *args[args.index("--config"):]]
            dag.write_text(yaml.safe_dump(document), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "missing-watch.pyz"):
                personal_ops.dag_check(dag, self.hub, self.box, deployment / "sync",
                                       deployment / "artifacts", self.installed)
        self.assertEqual(sorted(path for path in self.root.rglob("*") if "home" not in path.parts), before)

    def test_batch_check_needs_the_batch_dag_on_the_same_hub(self):
        import system_setup

        dag = self.root / "agent-batch.yaml"
        goalie = HERE / "goalie.py"
        with self.assertRaisesRegex(ValueError, "バッチの DAG がありません"):
            personal_ops.batch_check(dag, self.hub, goalie)
        dag.write_text(system_setup.render_batch_dag(self.hub, goalie), encoding="utf-8")
        personal_ops.batch_check(dag, self.hub, goalie)
        dag.write_text(system_setup.render_batch_dag(self.root / "other", goalie), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "batch の --dir"):
            personal_ops.batch_check(dag, self.hub, goalie)

    def test_render_dag_requires_the_run_step(self):
        import system_setup

        template = (system_setup.DAG_TEMPLATES / "agent-cycle.example.yaml").read_text(encoding="utf-8")
        broken = template.replace("  - name: run\n", "  - name: something-else\n")
        with patch.object(Path, "read_text", return_value=broken):
            with self.assertRaisesRegex(ValueError, "run ステップ"):
                system_setup.render_dag(self.hub, self.root, self.root, self.root, self.root)

    def vault(self):
        """ウィザードが使う Obsidian の vault（テスト用の空のフォルダ）。"""
        vault = self.root / "vault"
        vault.mkdir(exist_ok=True)
        return vault

    def wizard(self, deployment, *options):
        (deployment / "project").mkdir(parents=True, exist_ok=True)
        (deployment / "project" / "goal.md").touch()
        env = {**os.environ, "GOALIE_SETUP_HOME": str(self.root / "home"), "PYTHONIOENCODING": "utf-8"}
        result = subprocess.run([sys.executable, "-B", str(HERE / "test/wizard_options.py"), "--yes",
                                 "--root-dir", str(deployment), "--hub", str(self.hub),
                                 "--obsidian-vault", str(self.vault()), *map(str, options)],
                                env=env, capture_output=True, encoding="utf-8", timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.installed = deployment / "tools/goalie/goalie.py"
        return result.stdout

    def snapshot(self):
        return {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()}

    def test_wizard_points_drift_at_installed_goalie(self):
        deployment = self.root / "deployment"
        output = self.wizard(deployment)
        self.assertIn(f'"{self.installed}" system drift --dir "{self.hub}"', output)
        self.assertIn(f'"{deployment / "tools/goalie/goalie.py"}" system backup --dir "{self.hub}"', output)
        code, output = self.cli("system", "drift", "--dir", self.hub)
        self.assertEqual(code, 0, output)
        _, output = self.cli("system", "doctor", "--dir", self.hub)
        self.assertIn("正常 Copilot プロンプト鮮度", output)

    def test_drift_classifies_differences_without_writing(self):
        deployment = self.root / "deployment"
        self.wizard(deployment, "--stay", 17)
        saved, _ = personal_ops.wizard_state(self.hub)
        self.assertEqual(saved["copilot_stay"], 17)
        code, output = self.cli("system", "drift", "--dir", self.hub)
        self.assertEqual(code, 0, output)
        self.assertIn("一致 Dagu YAML（依頼の巡回）", output)
        self.assertIn("一致 Copilot プロンプト", output)
        self.assertIn(f"一致 作法フック（{self.hub}）", output)
        code, output = self.cli("system", "drift", "--dir", self.hub, "--stay", "50")
        self.assertEqual(code, 1, output)
        self.assertIn("Copilot プロンプト", output)
        self.assertNotIn("一致 Copilot プロンプト", output)

        config = deployment / "change-watch/change-watch.yaml"
        config.write_text(config.read_text(encoding="utf-8").replace("settle_sec: 10", "settle_sec: 30"), encoding="utf-8")
        dag = deployment / "dagu/agent-cycle.yaml"
        updated = dag.read_text(encoding="utf-8") + "# 旧版の生成物\n"
        dag.write_text(updated, encoding="utf-8")
        state_path = self.box / "setup-state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["generated"][str(dag)] = personal_ops.text_digest(updated)  # 生成元が変わった扱い
        state_path.write_text(json.dumps(state), encoding="utf-8")
        (deployment / "dagu/agent-cycle.yaml.new").write_text("未反映", encoding="utf-8")
        (self.hub / "copilot-automation-prompt.txt").unlink()
        targets = json.loads((self.box / runner.TARGETS).read_text(encoding="utf-8"))
        del targets["engine_switch"]
        targets["discipline"]["state_dir"] = str(self.root / "elsewhere")
        runner.save_targets(self.box, targets)

        before = self.snapshot()
        code, output = self.cli("system", "drift", "--dir", self.hub)
        self.assertEqual(code, 1, output)
        self.assertEqual(self.snapshot(), before)
        self.assertIn("手編集 change-watch 設定", output)
        self.assertIn("-      settle_sec: 30", output)
        self.assertIn("+      settle_sec: 10", output)
        self.assertIn("更新あり Dagu YAML（依頼の巡回）", output)
        self.assertIn("未反映 Dagu YAML（依頼の巡回）", output)
        self.assertIn("なし Copilot プロンプト", output)
        self.assertIn("engine_switch.force_copilot", output)
        self.assertIn("discipline.state_dir が", output)
        self.assertEqual(output.count("  対処 "), 6)
        self.assertIn("ファイルは変更していません", output)
        code, output = self.cli("system", "drift", "--dir", self.hub, "--max-lines", "0")
        self.assertNotIn("+++ ウィザードの生成物", output)

        code, output = self.cli("system", "drift", "--dir", self.root / "missing")
        self.assertEqual(code, 2)
        self.assertIn("ウィザードの記録がありません", output)

    def test_backup_omits_secrets_and_queue_and_restore_keeps_existing(self):
        # 実際のホームのスキル設定を読み書きしない。restore は端末でないので確認を出さない。
        self.enterContext(patch.dict(os.environ, {"GOALIE_SETUP_HOME": str(self.root / "home")}))
        self.enterContext(patch("sys.stdin", io.StringIO()))
        registry = self.root / "home/.copilot/skill-registry.json"
        runner.write_export_json(registry, {"skill_configs": {"ltm-use": {"store_root": "/k", "access_token": "s3cr3t-d",
                                           "endpoint": "https://user:s3cr3t-e@example.invalid"}}})
        dagu = self.root / "dagu"
        dagu.mkdir()
        runner.write_export_json(self.box / "setup-state.json", {"settings": {
            "root_dir": str(self.root), "dagu": str(dagu)}})
        runner.save_targets(self.box, {"targets": {"team": {"dir": str(self.root)}}, "gitlab_token": "s3cr3t-a",
                                       "engine_switch": {"kiro": {"api_key": "s3cr3t-b", "daily_credit_limit": 5}}})
        (dagu / "agent-cycle.yaml").write_text("env:\n  - GITLAB_TOKEN: s3cr3t-c\n", encoding="utf-8")
        watch = self.root / "change-watch/change-watch.yaml"   # ハブの外のファイル
        watch.parent.mkdir()
        watch.write_text("sources: {}\n", encoding="utf-8")
        runner.write_export_json(self.hub / ".goalie/config/goalie.json", {"run": {"outbox": "o"}})
        (self.hub / "copilot-automation-prompt.txt").write_text(
            "https://example.invalid/prompt?access_token=s3cr3t-f", encoding="utf-8")
        runner.submit(self.box, "依頼本文")
        runner.write_export_json(self.box / runner.ENGINE_LEDGER, {})
        archive = self.root / "settings.zip"
        code, output = self.cli("system", "backup", "--dir", self.hub, "--output", archive)
        self.assertEqual(code, 0, output)
        self.assertIn("除外", output)
        import zipfile

        with zipfile.ZipFile(archive) as bundle:
            payload = b"".join(bundle.read(name) for name in bundle.namelist())
            names = bundle.namelist()
        for secret in (b"s3cr3t", "依頼本文".encode()):
            self.assertNotIn(secret, payload)
        self.assertFalse(any(name.endswith((runner.ENGINE_LEDGER, "agent-cycle.yaml")) for name in names))
        self.assertTrue(any(name.endswith("goalie.json") for name in names))
        self.assertTrue(any(name.endswith("change-watch.yaml") for name in names))
        code, output = self.cli("system", "backup", "--dir", self.hub, "--output", archive)
        self.assertEqual(code, 1, output)

        # 別のハブへ: 無いものだけ作り、除いた秘密情報は手で設定するよう案内する。
        other = self.root / "other"
        external = watch
        external.unlink()
        new_home = self.root / "new-home"
        with patch.dict(os.environ, {"GOALIE_SETUP_HOME": str(new_home)}):
            code, output = self.cli("system", "restore", "--dir", other, "--input", archive, "--overwrite")
        self.assertEqual(code, 0, output)
        self.assertIn("ハブ外への書き込みには確認が必要", output)
        self.assertFalse(external.exists())
        restored_registry = runner.read_export_json(new_home / ".copilot/skill-registry.json")
        self.assertIsNone(restored_registry["skill_configs"]["ltm-use"]["endpoint"])
        self.assertIn("s3cr3t-d", registry.read_text(encoding="utf-8"))
        restored = json.loads((other / runner.BOX_NAME / runner.TARGETS).read_text(encoding="utf-8"))
        self.assertEqual(restored["engine_switch"]["kiro"], {"daily_credit_limit": 5})
        self.assertIn("gitlab_token", output)
        self.assertFalse((other / runner.BOX_NAME / "pending").exists())

        # 元のハブ: 確認なしでは既存を保持し、了承したら退避してから上書きして秘密情報を引き継ぐ。
        targets = self.box / runner.TARGETS
        edited = {"targets": {}, "gitlab_token": "s3cr3t-a", "engine_switch": {"kiro": {"api_key": "s3cr3t-b"}}}
        runner.write_export_json(targets, edited)
        kept = targets.read_bytes()
        for options in (("--dry-run",), ()):
            code, output = self.cli("system", "restore", "--dir", self.hub, "--input", archive, *options)
            self.assertEqual(code, 0, output)
            self.assertEqual(targets.read_bytes(), kept)
        self.assertIn("保持 宛先表", output)
        code = personal_ops.restore_backup(archive, self.hub, confirm=lambda question: "y")
        self.assertEqual(code, 0)
        self.assertTrue(external.is_file())
        restored = json.loads(targets.read_text(encoding="utf-8"))
        self.assertEqual(restored["targets"], {"team": {"dir": str(self.root)}})
        self.assertEqual((restored["gitlab_token"], restored["engine_switch"]["kiro"]["api_key"]),
                         ("s3cr3t-a", "s3cr3t-b"))
        backups = list(self.box.glob("targets.json.*.bak"))
        self.assertEqual([path.read_bytes() for path in backups], [kept])

        # 確認できない復元（対話なし）は既存を保持する。
        runner.write_export_json(targets, edited)
        result = subprocess.run([sys.executable, "-B", str(HERE / "test/wizard_options.py"), "--restore", str(archive),
                                 "--hub", str(self.hub), "--yes"],
                                env={**os.environ, "PYTHONIOENCODING": "utf-8"}, stdin=subprocess.DEVNULL,
                                capture_output=True, encoding="utf-8", timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("保持 宛先表", result.stdout)
        self.assertEqual(json.loads(targets.read_text(encoding="utf-8")), edited)

    def test_backup_reports_invalid_output_parent(self):
        blocked = self.root / "file"
        blocked.write_text("keep", encoding="utf-8")
        code, output = self.cli("system", "backup", "--dir", self.hub, "--output", blocked / "dir" / "settings.zip")
        self.assertEqual(code, 1)
        self.assertIn("バックアップを作れません", output)
        self.assertEqual(blocked.read_text(encoding="utf-8"), "keep")

    def test_backup_cleans_up_after_archive_creation_failure(self):
        archive = self.root / "backup.zip"
        with patch.object(personal_ops.zipfile, "ZipFile", side_effect=FileExistsError("archive failure")):
            code, output = self.cli("system", "backup", "--dir", self.hub, "--output", archive)
        self.assertEqual(code, 1)
        self.assertIn("バックアップを作れません", output)
        self.assertNotIn("同じ名前のバックアップ", output)
        self.assertFalse(archive.exists())

    def test_restore_checks_later_members_before_writing(self):
        import zipfile

        self.enterContext(patch.dict(os.environ, {"GOALIE_SETUP_HOME": str(self.root / "home")}))
        runner.save_targets(self.box, {"targets": {}})
        runner.write_export_json(self.hub / "policy.json", {"policy": "new"})
        archive = self.root / "settings.zip"
        self.assertEqual(self.cli("system", "backup", "--dir", self.hub, "--output", archive)[0], 0)
        broken = self.root / "broken.zip"
        with zipfile.ZipFile(archive) as original, zipfile.ZipFile(broken, "w") as bundle:
            for name in original.namelist():
                bundle.writestr(name, b"{}" if name.endswith("-policy.json") else original.read(name))

        existing = {"targets": {"keep": {"dir": str(self.root)}}}
        runner.save_targets(self.box, existing)
        before = self.snapshot()
        code, output = self.cli("system", "restore", "--dir", self.hub, "--input", broken, "--overwrite")
        self.assertEqual(code, 1, output)
        self.assertIn("バックアップの内容が壊れています", output)
        self.assertEqual(self.snapshot(), before)

    def test_restore_checks_dag_names_and_references(self):
        import hashlib
        import zipfile

        archive = self.root / "dags.zip"
        for name, command, allowed in [
            ("intake-archive.yaml", "goalie.py", False),
            ("agent-batch.yaml", "intake_archive.py", False),
            ("agent-cycle.yaml", "intake-mark.yaml", False),
            ("agent-batch.yaml", "goalie.py", True),
        ]:
            with self.subTest(name=name, command=command):
                data = f"steps:\n  - command: python3\n    args: [{command}]\n".encode()
                target = self.hub / name
                entry = {"archive": "files/01", "path": str(target), "hub_relative": name,
                         "sha256": hashlib.sha256(data).hexdigest()}
                with zipfile.ZipFile(archive, "w") as bundle:
                    bundle.writestr("files/01", data)
                    bundle.writestr("manifest.json", json.dumps(
                        {"type": personal_ops.BACKUP_TYPE, "version": 1, "files": [entry]}))
                code, output = self.cli("system", "restore", "--dir", self.hub, "--input", archive, "--overwrite")
                self.assertEqual(code, 0, output)
                if allowed:
                    self.assertEqual(target.read_bytes(), data)
                else:
                    self.assertIn("保持", output)
                    self.assertFalse(target.exists())

    def test_restore_holds_retired_goalie_cli(self):
        # 旧 derivatives・旧 intake の呼び出しは書き戻さずに保持し、新 system derivatives・posts は作成する。
        import hashlib
        import zipfile

        archive = self.root / "cli.zip"
        retired = [
            "steps:\n  - command: python3\n    args: [goalie.py, derivatives, run]\n",
            "steps:\n  - command: python3\n    args: [/opt/goalie/goalie.py, intake, check]\n",
            "steps:\n  - command: python3 -B /opt/goalie/goalie.py derivatives run\n",
            "steps:\n  - command: python3 \"/opt/a b/goalie.py\" derivatives run\n",
            "steps:\n  - command: '\"C:\\Program Files\\goalie.cmd\" derivatives run'\n",
            "steps:\n  - command: goalie.cmd intake list\n",
        ]
        current = [
            "steps:\n  - command: python3\n    args: [goalie.py, system, derivatives, run]\n",
            "steps:\n  - command: python3 -B /opt/goalie/goalie.py posts check\n",
            "steps:\n  - command: goalie.cmd system derivatives run\n",
        ]
        target = self.hub / "agent-cycle.yaml"
        for body, allowed in [*((b, False) for b in retired), *((b, True) for b in current)]:
            with self.subTest(body=body):
                target.unlink(missing_ok=True)
                data = body.encode()
                entry = {"archive": "files/01", "path": str(target), "hub_relative": target.name,
                         "sha256": hashlib.sha256(data).hexdigest()}
                with zipfile.ZipFile(archive, "w") as bundle:
                    bundle.writestr("files/01", data)
                    bundle.writestr("manifest.json", json.dumps(
                        {"type": personal_ops.BACKUP_TYPE, "version": 1, "files": [entry]}))
                code, output = self.cli("system", "restore", "--dir", self.hub, "--input", archive, "--overwrite")
                self.assertEqual(code, 0, output)
                if allowed:
                    self.assertEqual(target.read_bytes(), data)
                    self.assertIn("作成", output)
                else:
                    self.assertIn("保持", output)
                    self.assertFalse(target.exists())

    def test_restore_rejects_unknown_destinations(self):
        import zipfile

        archive = self.root / "evil.zip"
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr("files/01", b"echo")
            bundle.writestr("manifest.json", json.dumps({"type": personal_ops.BACKUP_TYPE, "version": 1, "files": [
                {"archive": "files/01", "path": str(self.root / "evil.sh"), "hub_relative": None,
                 "sha256": "0" * 64}]}))
        code, output = self.cli("system", "restore", "--dir", self.hub, "--input", archive)
        self.assertEqual(code, 1)
        self.assertIn("項目が不正", output)
        self.assertFalse((self.root / "evil.sh").exists())

    def test_restore_holds_hub_path_through_symlink(self):
        self.enterContext(patch.dict(os.environ, {"GOALIE_SETUP_HOME": str(self.root / "home")}))
        runner.save_targets(self.box, {"targets": {}})
        archive = self.root / "settings.zip"
        self.assertEqual(self.cli("system", "backup", "--dir", self.hub, "--output", archive)[0], 0)
        other = self.root / "other"
        other.mkdir()
        outside = self.root / "outside"
        outside.mkdir()
        try:
            (other / runner.BOX_NAME).symlink_to(outside, target_is_directory=True)
        except OSError as error:
            self.skipTest(f"シンボリックリンクを作れません: {error}")
        code, output = self.cli("system", "restore", "--dir", other, "--input", archive, "--overwrite")
        self.assertEqual(code, 0, output)
        self.assertIn("保持 宛先表", output)
        self.assertEqual(list(outside.iterdir()), [])

    def test_status_page_keeps_listing_when_a_queue_entry_disappears(self):
        with patch.object(personal_ops.os, "scandir") as scandir:
            gone = Mock()
            gone.name = "gone.md"
            gone.stat.side_effect = FileNotFoundError
            remaining = Mock()
            remaining.name = "remaining.md"
            remaining.stat.return_value.st_mtime = 123
            scandir.return_value.__enter__.return_value = [gone, remaining]
            self.assertEqual(personal_ops.queue_files(self.box / "pending"), [("remaining.md", 123)])

    def test_status_page_handles_invalid_and_overflowing_credit_ledgers(self):
        today = datetime.now(timezone.utc).date().isoformat()
        ledger = self.box / runner.ENGINE_LEDGER
        for content in ("[", json.dumps({"a" * 64: {"day": today, "charge": []}}),
                        json.dumps({key * 64: {"day": today, "charge": 1e308, "state": "reserved"}
                                    for key in ("a", "b")})):
            with self.subTest(content=content):
                ledger.write_text(content, encoding="utf-8")
                code, output = self.cli("system", "jobs", "show", "--format", "html", "--dir", self.hub)
                self.assertEqual(code, 0, output)
                data = personal_ops.status_data(self.box, time.time(), 10, 7)
                self.assertFalse(data["credits"]["available"])
                self.assertTrue((self.box / "status.html").is_file())

    def test_status_page_separates_explicit_holds_from_ordinary_queue(self):
        runner.save_targets(self.box, {"targets": {}, "engine_switch": {
            "stage_engines": {"investigation": "kiro"},
        }})
        approval = runner.submit(self.box, "非公開の判断依頼", label="private-label", stage="investigation")
        missing = runner.submit(self.box, "", stage="investigation", stage_approved=True)
        predecessor = runner.submit(self.box, "実行中", to=self.hub)
        (self.box / "pending" / f"{predecessor}.md").rename(self.box / "running" / f"{predecessor}.md")
        queued = runner.submit(self.box, "通常の同じ振り先待ち", to=self.hub)
        queued_path = self.box / "pending" / f"{queued}.md"
        old = time.time() - 7200
        os.utime(queued_path, (old, old))

        def page():
            code, output = self.cli("system", "jobs", "show", "--format", "html", "--dir", self.hub)
            self.assertEqual(code, 0, output)
            return (self.box / "status.html").read_text(encoding="utf-8")

        rendered = page()
        attention, remaining = rendered.split("<h3>待ち行列</h3>", 1)
        self.assertIn("<h3>対応が必要</h3>", attention)
        self.assertIn(personal_ops.job_ref(f"{approval}.md"), attention)
        self.assertIn(personal_ops.job_ref(f"{missing}.md"), attention)
        self.assertIn("Kiro に渡す内容を確認", attention)
        self.assertIn("振り先候補", attention)
        ref = personal_ops.job_ref(f"{queued}.md")
        self.assertNotIn(ref, attention)
        self.assertIn(ref, remaining)
        for private in ("非公開の判断依頼", "private-label", "通常の同じ振り先待ち", "<form", "<button"):
            self.assertNotIn(private, rendered)

        for job in (approval, missing):
            (self.box / "results" / f"{job}.md").write_text("status: ok\n", encoding="utf-8")
        self.assertNotIn("<h3>対応が必要</h3>", page())

    def test_status_page_rejects_bad_threshold_and_leaves_no_temporary_file(self):
        output = self.root / "status.html"
        for value in ("0", "-1", "nan", "inf"):
            code, message = self.cli("system", "jobs", "show", "--format", "html", "--dir", self.hub, "--output", output, "--threshold-sec", value)
            self.assertEqual(code, 2, message)
            self.assertIn("--threshold-sec", message)
            self.assertFalse(output.exists())
        with patch.object(personal_ops.os, "replace", side_effect=OSError("disk full")):
            code, message = self.cli("system", "jobs", "show", "--format", "html", "--dir", self.hub, "--output", output)
        self.assertEqual(code, 1, message)
        self.assertEqual([path.name for path in self.root.iterdir() if path.name.endswith(".tmp")], [])

    def test_status_page_optionally_counts_work_mailboxes_without_content(self):
        ws = self.root / "PRIVATE_WORKSPACE"
        ws.mkdir()
        now = time.time()
        goalie.init_workspace(ws, "PRIVATE_WORKSPACE_NAME", now)
        for ident in ("w1", "w2"):
            for name in ("inbox", "outbox"):
                (goalie.work_dir(ws, ident) / name).mkdir(parents=True)
        path = goalie.work_dir(ws, "w1") / "inbox" / "PRIVATE_FILE_NAME.json"
        path.write_text("PRIVATE_BODY", encoding="utf-8")
        os.utime(path, (now - 7200, now - 7200))
        (goalie.work_dir(ws, "w2") / "outbox" / "proposal.json").write_text("not parsed", encoding="utf-8")
        (goalie.work_dir(ws, "w1") / "inbox" / "ignored.tmp").touch()
        (goalie.work_dir(ws, "w1") / "outbox" / "directory.json").mkdir()
        archive = ws / goalie.WORK / "archive" / "w8" / "inbox"
        archive.mkdir(parents=True)
        (archive / "archived.json").touch()
        before = self.snapshot()

        output = self.root / "status.html"
        with patch.object(personal_ops.time, "time", return_value=now):
            code, message = self.cli("system", "jobs", "show", "--format", "html", "--dir", self.hub, "--output", output, "--workspace", ws)
        self.assertEqual(code, 0, message)
        rendered = output.read_text(encoding="utf-8")
        self.assertIn("仕事の inbox / outbox", rendered)
        self.assertIn('<td class="">inbox</td><td class="num">1</td><td class="">2 時間</td>', rendered)
        self.assertIn('<td class="">outbox</td><td class="num">1</td>', rendered)
        for value in ("PRIVATE_WORKSPACE", "PRIVATE_BODY", "PRIVATE_FILE_NAME", "proposal.json"):
            self.assertNotIn(value, rendered)
        output.unlink()
        self.assertEqual(before, self.snapshot())

        (goalie.work_dir(ws, "w2") / "inbox").rmdir()
        code, message = self.cli("system", "jobs", "show", "--format", "html", "--dir", self.hub, "--output", output, "--workspace", ws)
        self.assertEqual(code, 0, message)
        self.assertIn('<td class="">inbox</td><td class="num">未確認</td>', output.read_text(encoding="utf-8"))
        code, message = self.cli("system", "jobs", "show", "--format", "html", "--dir", self.hub, "--output", output)
        self.assertEqual(code, 0, message)
        self.assertNotIn("仕事の inbox / outbox", output.read_text(encoding="utf-8"))

    def test_status_page_is_local_and_omits_private_text(self):
        runner.save_targets(self.box, {"targets": {}, "engine_switch": {"kiro": {"daily_credit_limit": 10}}})
        waiting = runner.submit(self.box, "依頼本文", label="private-label")
        now = time.time()
        os.utime(self.box / "pending" / f"{waiting}.md", (now - 7200, now - 7200))
        for status in ("ok", "failed"):
            job = runner.submit(self.box, "完了した依頼本文", label="private-label")
            (self.box / "pending" / f"{job}.md").unlink()
            (self.box / "results" / f"{job}.md").write_text(f"status: {status}\n完了報告\n", encoding="utf-8")
        today = datetime.now(timezone.utc).date().isoformat()
        runner.write_export_json(self.box / runner.ENGINE_LEDGER, {
            "a" * 64: {"day": today, "charge": 2.5, "credits": 2.5, "state": "ok", "output": "秘密の判断"},
            "b" * 64: {"day": today, "charge": 1, "state": "failed", "reason": "kiro_failed"},
        })
        code, output = self.cli("system", "jobs", "show", "--format", "html", "--dir", self.hub)
        self.assertEqual(code, 0, output)
        page = (self.box / "status.html").read_text(encoding="utf-8")
        for text in ("待ち行列", "直近の実行", "クレジット消費", "本日 3.5 / 10", "失敗 1 件", "1 時間以上"):
            self.assertIn(text, page)
        start = datetime.fromisoformat(today).replace(tzinfo=timezone.utc).timestamp()
        self.assertIn(f">{personal_ops.local_time(start)}〜</td>", page)
        self.assertNotIn("UTC", page)
        for text in ("private-label", "依頼本文", "完了報告", "秘密の判断", "http://", "https://", "<script", "src="):
            self.assertNotIn(text, page)
        code, output = self.cli("system", "jobs", "show", "--format", "html", "--dir", self.hub)
        self.assertEqual(code, 0, output)

        foreign = self.root / "page.html"
        foreign.write_text("手で書いたページ", encoding="utf-8")
        code, output = self.cli("system", "jobs", "show", "--format", "html", "--dir", self.hub, "--output", foreign)
        self.assertEqual(code, 1, output)
        self.assertEqual(foreign.read_text(encoding="utf-8"), "手で書いたページ")

    def test_drift_reports_unreadable_dag_and_continues_comparison(self):
        deployment = self.root / "deployment"
        self.wizard(deployment)
        dag = (deployment / "dagu" / "agent-cycle.yaml").resolve()
        pending = dag.with_suffix(".yaml.new")
        pending.write_text("pending", encoding="utf-8")
        before = self.snapshot()
        read_text = Path.read_text

        def read(path, *args, **kwargs):
            if path == dag:
                raise PermissionError("synthetic denied read")
            return read_text(path, *args, **kwargs)

        with patch.object(Path, "read_text", read):
            code, output = self.cli("system", "drift", "--dir", self.hub, "--dag", dag, "--max-lines", 0)
        self.assertEqual(code, 2, output)
        self.assertIn("比較不可 Dagu YAML（依頼の巡回）", output)
        self.assertIn(str(dag), output)
        self.assertIn(f"未反映 Dagu YAML（依頼の巡回） ({pending})", output)
        self.assertIn("差分 1 件、比較不可 1 件", output)
        self.assertIn("synthetic denied read", output)
        self.assertIn("一致 Copilot プロンプト", output)
        self.assertNotIn("差分はありません", output)
        self.assertEqual(self.snapshot(), before)

    # ------------------------------------------------------------ テストイベントの経路追跡

    TRACE_ID = "setup-wizard-test"

    def trace_setup(self):
        self.deployment = self.root / "deployment"
        self.wizard(self.deployment)
        self.sync = self.deployment / "sync"
        self.target = self.root / "target"
        self.target.mkdir()
        data = runner.load_targets(self.box)
        data["targets"]["test"] = {"dir": str(self.target), "mode": "result"}
        runner.save_targets(self.box, data)
        self.ledger = self.box / "submitted.json"

    def trace(self, *options):
        which = shutil.which
        fake = lambda name: sys.executable if name == "dagu" else which(name)  # noqa: E731
        with patch.object(personal_ops.shutil, "which", side_effect=fake):
            return self.cli("system", "doctor", "--dir", self.hub, "--trace-test-event", *options)

    def place_request(self, **overrides):
        request = {"request_id": self.TRACE_ID, "team_id": "t", "channel_id": "c", "message_id": "m",
                   "author": "setup-wizard", "posted_at": datetime.now(timezone.utc).isoformat(),
                   "target": "test", "text": "疎通確認です。", **overrides}
        path = self.sync / "inbox" / f"{self.TRACE_ID}.json"
        path.write_text(json.dumps(request, ensure_ascii=False), encoding="utf-8")
        return path

    def submit_job(self, box=None):
        box = box or self.box
        runner.ensure_box(box)
        prompt = f"疎通確認です。\n<!-- teams-bridge:request={self.TRACE_ID} teams-message=m -->\n"
        job = runner.submit(box, prompt, f"teams-{self.TRACE_ID}")
        runner.write_export_json(self.ledger, {self.TRACE_ID: {
            "message_id": "m", "submitted_at": "2026-12-14T00:00:00+00:00", "dir": str(box.parent),
            "job": job, "target": "test", "reason": "フローで指定"}})
        return job

    def move_job(self, job, state):
        source = next(self.box / name / f"{job}.md" for name in ("pending", "running")
                      if (self.box / name / f"{job}.md").exists())
        source.rename(self.box / state / f"{job}.md")

    def assert_conclusion(self, output, last, stop, fix):
        self.assertIn(f"確認できた最後の段階: {last}", output)
        self.assertIn(f"止まった場所: {stop}", output)
        self.assertRegex(output, f"次に直すべき 1 点: .*{fix}")

    def test_trace_stops_before_inbox_and_lists_unconfirmed_copilot_items(self):
        self.trace_setup()
        before = self.snapshot()
        code, output = self.trace()
        self.assertEqual(code, 1, output)
        self.assertIn("request_id=setup-wizard-test", output)
        self.assertIn("未到達 1. 同期 inbox", output)
        self.assert_conclusion(output, "なし", "1 の手前", "ダミー依頼を置き直す")
        self.assertIn("正常 5. Dagu agent-cycle", output)
        self.assertIn(f"正常 6. Copilot 自動実行プロンプト — {self.hub / 'copilot-automation-prompt.txt'}", output)
        self.assertIn(f"向き先 ハブ {self.hub}", output)
        self.assertIn("未確認（", output)
        self.assertIn("自動実行が登録・有効化され、間隔が 1 時間", output)
        self.assertEqual(self.snapshot(), before)

    def test_trace_flags_request_without_target(self):
        self.trace_setup()
        self.place_request(target=None)
        code, output = self.trace()
        self.assertEqual(code, 1, output)
        self.assertIn("異常 1. 同期 inbox", output)
        self.assert_conclusion(output, "1. 同期 inbox", "1 → 2", "target が未設定")

    def test_trace_reports_invalid_log_without_secrets(self):
        self.trace_setup()
        token = "ghp_" + "z9" * 18
        self.place_request(text=f"本文に {token} を含む")
        with (self.box / "invalid.jsonl").open("w", encoding="utf-8") as log:
            log.write(json.dumps({"at": "2026-12-14T00:00:00+00:00", "request_id": self.TRACE_ID,
                                  "errors": [f"宛先を解決できません（{token}）"]}) + "\n")
        code, output = self.trace()
        self.assertEqual(code, 1, output)
        self.assertIn("異常 2. 受付記録", output)
        self.assert_conclusion(output, "1. 同期 inbox", "1 → 2（受付で様式違反として拒否された）",
                               "様式違反を直す: 宛先を解決できません")
        self.assertNotIn("Dagu が受け付けていない", output)
        self.assertNotIn(token, output)
        self.assertNotIn("本文に", output)

    def test_trace_points_at_broken_dag_when_not_received(self):
        self.trace_setup()
        self.place_request()
        dag = self.deployment / "dagu/agent-cycle.yaml"
        dag.write_text(dag.read_text(encoding="utf-8").replace("/sync/inbox", "/wrong/inbox"), encoding="utf-8")
        code, output = self.trace()
        self.assertEqual(code, 1, output)
        self.assertIn("異常 5. Dagu agent-cycle", output)
        self.assert_conclusion(output, "1. 同期 inbox", "1 → 2", "Dagu の agent-cycle を直す: --inbox を運用パスにそろえて")

    def test_trace_points_at_scheduler_when_change_watch_never_ran(self):
        self.trace_setup()
        self.place_request()
        code, output = self.trace()
        self.assertEqual(code, 1, output)
        self.assertIn("get が一度も動いていない", output)
        self.assert_conclusion(output, "1. 同期 inbox", "1 → 2", "Dagu のスケジューラと agent-cycle を起動する")

    def test_trace_stops_when_ledger_job_is_missing_from_hub(self):
        self.trace_setup()
        self.place_request()
        job = self.submit_job()
        (self.box / "pending" / f"{job}.md").unlink()
        code, output = self.trace()
        self.assertEqual(code, 1, output)
        self.assertIn("確認 2. 受付記録", output)
        self.assert_conclusion(output, "2. 受付記録", "2 → 3", f"ジョブ {job} がありません")

    def test_trace_flags_job_placed_outside_hub(self):
        self.trace_setup()
        self.place_request()
        self.submit_job(self.target / runner.BOX_NAME)
        code, output = self.trace()
        self.assertEqual(code, 1, output)
        self.assertIn("異常 3. ハブ受け箱", output)
        self.assert_conclusion(output, "3. ハブ受け箱", "3（ハブ以外", "submit の --targets")

    def test_trace_points_at_copilot_app_when_pending(self):
        self.trace_setup()
        self.place_request()
        job = self.submit_job()
        code, output = self.trace()
        self.assertEqual(code, 1, output)
        self.assertIn(f"pending/{job}.md", output)
        self.assert_conclusion(output, "3. ハブ受け箱", "3 pending → running", "Copilot アプリの自動実行を確かめる")

    def test_trace_points_at_prompt_when_pending_and_prompt_targets_other_hub(self):
        self.trace_setup()
        self.place_request()
        self.submit_job()
        prompt = self.hub / "copilot-automation-prompt.txt"
        prompt.write_text(prompt.read_text(encoding="utf-8").replace(str(self.hub), str(self.root / "other")),
                          encoding="utf-8")
        code, output = self.trace()
        self.assertEqual(code, 1, output)
        self.assertIn("異常 6. Copilot 自動実行プロンプト", output)
        self.assert_conclusion(output, "3. ハブ受け箱", "3 pending", "プロンプトを直す: .*--dir がハブ")

    def test_trace_finds_job_by_marker_without_ledger(self):
        self.trace_setup()
        self.place_request()
        job = self.submit_job()
        self.ledger.write_text("{}", encoding="utf-8")
        code, output = self.trace()
        self.assertEqual(code, 1, output)
        self.assertIn(f"pending/{job}.md", output)
        self.assertIn("確認 2. 受付記録 — 後段の記録から通過済み", output)

    def test_trace_stops_while_running(self):
        self.trace_setup()
        self.place_request()
        job = self.submit_job()
        self.move_job(job, "running")
        code, output = self.trace()
        self.assertEqual(code, 1, output)
        self.assert_conclusion(output, "3. ハブ受け箱", "3 running → results", "job report")

    def test_trace_reports_invalid_with_bad_request_file_as_rejected(self):
        self.trace_setup()
        self.place_request(target=None)
        with (self.box / "invalid.jsonl").open("w", encoding="utf-8") as log:
            log.write(json.dumps({"at": "2026-12-14T00:00:00+00:00", "request_id": self.TRACE_ID,
                                  "errors": ["target が未設定です"]}) + "\n")
        code, output = self.trace()
        self.assertEqual(code, 1, output)
        self.assert_conclusion(output, "1. 同期 inbox", "1 → 2（受付で様式違反として拒否された）",
                               "様式違反を直す: target が未設定です")

    def test_trace_stops_when_done_has_no_result(self):
        self.trace_setup()
        self.place_request()
        job = self.submit_job()
        self.move_job(job, "done")
        code, output = self.trace()
        self.assertEqual(code, 1, output)
        self.assert_conclusion(output, "3. ハブ受け箱", "3 done → results",
                               re.escape(str(Path("results") / f"{job}.md")) + " がありません")
        self.assertNotIn("3 results → 4", output)

    def test_trace_stops_before_outbox_export(self):
        self.trace_setup()
        self.place_request()
        job = self.submit_job()
        self.move_job(job, "done")
        (self.box / "results" / f"{job}.md").write_text("ok\n", encoding="utf-8")
        code, output = self.trace()
        self.assertEqual(code, 1, output)
        self.assert_conclusion(output, "3. ハブ受け箱", "3 results → 4", "export-results")

    def test_trace_rejects_unreadable_or_mismatched_outbox_results(self):
        self.trace_setup()
        job = self.submit_job()
        self.move_job(job, "done")
        (self.box / "results" / f"{job}.md").write_text("status: ok\n\nreport\n", encoding="utf-8")
        result = self.sync / "outbox" / f"{self.TRACE_ID}.result.json"
        for content in ("{", json.dumps({"request_id": "other", "status": "ok"}),
                        json.dumps({"request_id": self.TRACE_ID, "status": "pending"})):
            with self.subTest(content=content):
                result.write_text(content, encoding="utf-8")
                code, output = self.trace()
                self.assertEqual(code, 1, output)
                self.assertIn("異常 4. outbox", output)
                self.assert_conclusion(output, "3. ハブ受け箱", "4（outbox の結果を確認できない）",
                                       "結果ファイルを確認")

    def test_trace_passes_when_result_reaches_outbox(self):
        self.trace_setup()
        job = self.submit_job()
        self.move_job(job, "done")
        runner.write_export_json(self.sync / "outbox" / f"{self.TRACE_ID}.result.json",
                                 {"request_id": self.TRACE_ID, "job_id": job, "status": "ok", "report": "秘密の報告"})
        code, output = self.trace()
        self.assertEqual(code, 0, output)
        self.assertIn("確認 1. 同期 inbox — 後段の記録から通過済み", output)
        self.assertIn("status ok", output)
        self.assertNotIn("秘密の報告", output)
        self.assert_conclusion(output, "4. outbox", "なし", "対応不要")

    def test_trace_accepts_request_id_and_rejects_unsafe_one(self):
        self.trace_setup()
        code, output = self.trace("my-test.1")
        self.assertEqual(code, 1, output)
        self.assertIn("request_id=my-test.1", output)
        self.assertIn(f"{Path('inbox') / 'my-test.1.json'} がありません", output)
        code, output = self.trace("../escape")
        self.assertEqual(code, 2, output)


if __name__ == "__main__":
    unittest.main()
