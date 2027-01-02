"""作法ガード（discipline パック）Phase 1: 開始時注入・台帳・finish の検証（E1〜E5）・G0・fail-open。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve()
GOALIE = HERE.parents[1]
sys.path.insert(0, str(GOALIE))

import discipline as hd  # noqa: E402
import runner  # noqa: E402

HOOK = GOALIE / "discipline.py"
ACK = GOALIE / "goalie.py"
NEXT = ".github/skills/statemachine-use/scripts/next_state.py"
FINISH = 'python "C:/work/tools/goalie/goalie.py" job finish --dir "C:/work/hub" --id {id} --status {status} --report-file "{report}"'


def workflow(folder: Path, name: str, description: str = "説明", terminal: str = "report") -> Path:
    path = folder / ".statemachine" / name / "workflow.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f'name: "{name}"\ndescription: "{description}"\ninitial_state: start\n\nstates:\n'
        f"  start:\n    description: 始め\n  {terminal}:\n    description: 終わり\n    terminal: true\n\n"
        "transitions:\n  - from: start\n    to: report\n", encoding="utf-8")
    return path


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.state = root / "state"
        self.home = root / "copilot"
        self.hub = root / "hub"
        self.box = self.hub / ".copilot-jobs"
        self.dest = root / "docs"
        for folder in (self.state, self.box, self.dest):
            folder.mkdir(parents=True)
        self.mode("quiet")
        self.skills("ltm-use", "wiki-use")
        (self.box / "targets.json").write_text(json.dumps({"targets": {}, "discipline": {"state_dir": str(self.state)}}),
                                               encoding="utf-8")
        self.job = "20261210-000000000000-abcdef-goalie"
        self.report = self.dest / "report.md"

    def mode(self, mode: str) -> None:
        (self.state / "profile.json").write_text(json.dumps({
            "packs": {"discipline": {"enabled": True, "mode": mode}}, "env": {"agent_home": str(self.home)}}),
            encoding="utf-8")

    def skills(self, *names: str, unset: tuple[str, ...] = ()) -> None:
        configs = {}
        shutil.rmtree(self.home / "skills", ignore_errors=True)
        for name in (*names, *unset):
            (self.home / "skills" / name).mkdir(parents=True, exist_ok=True)
            (self.home / "skills" / name / "SKILL.md").write_text("x", encoding="utf-8")
        for name in names:
            configs[name] = {"backend": "folder", "store_root": "/k"} if name != "persona-use" else {"persona_home": "/p"}
        (self.home / "skill-registry.json").write_text(json.dumps({"skill_configs": configs}), encoding="utf-8")

    def mark(self, machine: str = "", job: str | None = None, steps: bool = False) -> None:
        if steps:
            (self.box / "steps").mkdir(exist_ok=True)
            (self.box / "steps" / f"{job or self.job}.json").write_text(json.dumps({"at": 1}), encoding="utf-8")
        runner.write_job_mark(self.box, self.hub, job or self.job, {"to": str(self.dest), "machine": machine})

    def hook(self, event: str, payload: dict | None = None, cwd: Path | None = None) -> str:
        hd.rules.cache_clear()
        payload = {"cwd": str(cwd or self.dest), **(payload or {})}
        # 依頼文の見出しで始まったセッションとして控える（見出しの読み取りは test_hook_scope が確かめる）
        found = hd.find_marks(self.state, Path(payload["cwd"]))
        legacy = [m for m in found[1] if not m.get("explicit_bind")] if found else []
        if legacy:
            sid = hd.raw_session_id(payload)
            mark = hd.pick_mark(self.state, found[0], legacy, sid)
            payload["sessionId"] = sid = sid or f"job-{mark['job_id']}"
            if not any(hd.claimed(self.state, m, sid) for m in legacy):
                hd.claim_session(self.state, mark["job_id"], mark.get("attempt", 1), sid)
                if event != "start":
                    hd.guided(self.state, mark, sid)
        return hd.run_hook(event, "copilot", self.state, payload, managed=True)

    def shell(self, event: str, command: str, output: str = "", failed: bool = False, session: str = "",
              cwd: Path | None = None) -> str:
        payload = {"toolName": "bash", "toolArgs": json.dumps({"command": command})}
        if session:
            payload["sessionId"] = session
        if event == "post":
            payload["toolResult"] = {"resultType": "failure" if failed else "success", "textResultForLlm": output}
        return self.hook(event, payload, cwd)

    def finish(self, report: str | None, status: str = "ok", job: str | None = None, session: str = "") -> str:
        if report is not None:
            self.report.write_text(report, encoding="utf-8")
        return self.shell("pre", FINISH.format(id=job or self.job, status=status, report=self.report), session=session)

    def ledger(self) -> dict:
        files = list((self.state / "discipline" / "ledgers").glob("*/*.json"))
        self.assertEqual(len(files), 1)
        return json.loads(files[0].read_text(encoding="utf-8"))

    def violations(self) -> list[str]:
        return self.ledger()["finish"]["violations"]


class InjectionTest(Base):
    def start(self, cwd: Path | None = None) -> str:
        out = self.hook("start", cwd=cwd)
        return json.loads(out)["additionalContext"] if out else ""

    def test_nothing_without_profile_skills_or_job(self):
        self.mark()
        (self.state / "profile.json").unlink()
        self.assertEqual(self.hook("start"), "")
        self.mode("quiet")
        self.skills()
        other = self.dest.parent / "other"
        other.mkdir()
        self.assertEqual(self.start(other), "")

    def test_outside_job_only_the_knowledge_line(self):
        self.skills("ltm-use", unset=("persona-use",))
        text = self.start()
        self.assertEqual(text.splitlines(), ["[作業の作法]",
                                             "- 書き込む前に、ナレッジを検索する: ltm-use（folder）。persona-use は未設定なので省く"])

    def test_obsidian_backend_reads_the_vault_from_obsidian_use(self):
        self.skills("ltm-use", "wiki-use")
        registry = self.home / "skill-registry.json"
        configs = {"ltm-use": {"backend": "obsidian"}, "wiki-use": {"backend": "obsidian"}}
        registry.write_text(json.dumps({"skill_configs": configs}), encoding="utf-8")
        self.assertEqual(self.start(), "")   # vault が無ければ使えるスキルとして挙げない
        configs["obsidian-use"] = {"vault": "/v", "wiki_dir": "llm-wiki"}
        registry.write_text(json.dumps({"skill_configs": configs}), encoding="utf-8")
        self.assertEqual(self.start().splitlines()[-1],
                         "- 書き込む前に、ナレッジを検索する: ltm-use（obsidian）、wiki-use（obsidian）")

    def test_job_lists_machines_designation_and_fits_2kb(self):
        for i in range(7):
            workflow(self.dest, f"m{i}", "とても長い説明" * 30)
        self.mark("m3")
        text = self.start()
        self.assertIn(f"[作業の作法] job {self.job}（宛先 docs）", text)
        self.assertIn("ほか 2 件", text)
        self.assertIn("依頼の指名: m3 → statemachine-use の実行モードで回す", text)
        self.assertIn("ack <種類> --reason", text)
        self.assertIn("報告に「ナレッジ:」「マシン:」の行を入れる", text)
        self.assertLessEqual(len(text.encode("utf-8")), 2048)

    def test_step_job_only_points_to_job_step(self):
        workflow(self.dest, "monthly")
        self.mark(steps=True)
        self.assertEqual(self.start().splitlines(), [
            f"[作業の作法] job {self.job}（宛先 docs）",
            "- この依頼は goalie が 1 手ずつ渡す。job step の出力に従い、「この依頼は終わりました」と出るまで続ける"])

    def test_job_without_skills_has_no_knowledge_line_and_previous_progress(self):
        self.skills()
        workflow(self.dest, "monthly")
        self.mark()
        self.hook("post", {"sessionId": "old", "toolName": "bash",
                           "toolArgs": {"command": f"python {NEXT} monthly --initial-state"},
                           "toolResult": {"resultType": "success", "textResultForLlm": "start"}})
        text = json.loads(self.hook("start", {"sessionId": "new"}))["additionalContext"]
        self.assertNotIn("ナレッジを検索", text)
        self.assertIn("前回の残り: monthly は start まで確定", text)

    def test_routing_index_machines_of_the_hub(self):
        store = self.hub.parent / "routines" / ".statemachine"
        workflow(store.parent, "invoice", "請求書を突き合わせる")
        (self.box / "routing-index.json").write_text(json.dumps({"machines": [
            {"name": "invoice", "path": str(store / "invoice"), "title": "invoice", "description": "請求書を突き合わせる"}]}),
            encoding="utf-8")
        self.mark()
        self.assertIn("invoice（請求書を突き合わせる）", self.start())


class LedgerTest(Base):
    def test_search_record_and_state_transitions(self):
        workflow(self.dest, "monthly")
        self.mark()
        self.shell("post", 'python "/h/.copilot/skills/ltm-use/scripts/recall_memory.py" "月次"')
        self.shell("post", "python /h/skills/wiki-use/scripts/knowledge_store.py --root /k put --title t")
        self.shell("post", "python /h/skills/ltm-use/scripts/save_memory.py --title t", failed=True)
        self.shell("post", f"python {NEXT} monthly --inputs --context '{{}}'", '{"missing": ["target"]}')
        self.shell("post", f"python {NEXT} monthly --initial-state", "start\n")
        self.shell("post", f"python {NEXT} monthly --state start --auto-eval",
                   json.dumps({"state": "start", "auto_advance": True, "next_state": "report"}))
        ledger = self.ledger()
        self.assertEqual([s["skill"] for s in ledger["searches"]], ["ltm-use"])
        self.assertEqual([s["skill"] for s in ledger["records"]], ["wiki-use"])
        machine = ledger["machines"]["monthly"]
        self.assertEqual((machine["state"], machine["terminal"], machine["inputs_missing"]), ("report", True, True))
        self.assertIn("- マシン: monthly（終端まで）", ledger["summary"])

    def test_terminal_output_and_harness(self):
        self.mark()
        self.shell("post", f"python {NEXT} a --state report", "TERMINAL")
        self.shell("post", "agent-herd harness statemachine --workflow .statemachine/b/workflow.yaml", "…\nTERMINAL\n")
        machines = self.ledger()["machines"]
        self.assertTrue(machines["a"]["terminal"])
        self.assertEqual((machines["b"]["via"], machines["b"]["terminal"]), ("harness", True))

    def test_auto_eval_records_terminal_output(self):
        self.mark()
        self.shell("post", f"python {NEXT} monthly --state report --auto-eval", "TERMINAL\n")
        self.assertTrue(self.ledger()["machines"]["monthly"]["terminal"])

    def test_no_ledger_outside_a_job(self):
        self.shell("post", "python recall_memory.py x")
        self.assertFalse((self.state / "discipline" / "ledgers").exists())

    def test_only_commands_that_really_run_the_skill_count(self):
        self.mark()
        fakes = (
            "echo python skills/ltm-use/scripts/recall_memory.py x",
            "echo recall_memory.py && echo save_memory.py",
            'python -c "print(\'skills/ltm-use/scripts/recall_memory.py\')"',
            "# python recall_memory.py",
            "cat skills/ltm-use/scripts/save_memory.py",
            "python skills/ltm-use/scripts/recall_memory.py --help",
            'printf "%s" "python save_memory.py --title t"',
            'true "skills/wiki-use/scripts/knowledge_store.py" put --title t',
        )
        for command in fakes:
            self.shell("post", command)
        ledger = self.ledger()
        self.assertEqual((ledger["searches"], ledger["records"]), ([], []))
        real = (
            ("cd /k && PYTHONUTF8=1 python skills/ltm-use/scripts/recall_memory.py 月次", "searches", "ltm-use"),
            ('bash -c "python3 /h/skills/wiki-use/scripts/wiki_query.py search 請求"', "searches", "wiki-use"),
            ('& "C:\\Python312\\python.exe" "C:\\h\\skills\\ltm-use\\scripts\\save_memory.py" --title t', "records",
             "ltm-use"),
            ("py -3 -X utf8 skills/wiki-use/scripts/knowledge_store.py --root /k put --title t", "records", "wiki-use"),
            ("uv run python skills/ltm-use/scripts/save_memory.py --title 'a; echo b'", "records", "ltm-use"),
        )
        for command, bucket, skill in real:
            with self.subTest(command=command):
                before = len(self.ledger()[bucket])
                self.shell("post", command)
                self.assertEqual([s["skill"] for s in self.ledger()[bucket]][before:], [skill])

    def test_echoed_state_machine_or_ack_is_not_recorded(self):
        self.mark()
        self.shell("post", f"echo python {NEXT} monthly --state report", "TERMINAL")
        self.shell("post", "echo agent-herd harness statemachine --workflow .statemachine/b/workflow.yaml", "TERMINAL")
        self.shell("pre", f'echo python "{ACK}" policy ack sm-none --reason "一回限りの文書の誤字修正で繰り返さない"')
        ledger = self.ledger()
        self.assertEqual((ledger["machines"], ledger["acks"]), ({}, []))


class NotFoundHintTest(Base):
    def setUp(self):
        super().setUp()
        self.mode("active")
        self.mark()

    def test_failed_probe_records_hint(self):
        context = json.loads(self.shell("post", "which foo", failed=True))["additionalContext"]
        self.assertIn("foo", context)
        ledger = self.ledger()
        self.assertEqual([hint["target"] for hint in ledger["not_found_hints"]], ["foo"])
        self.assertTrue(ledger["not_found_hints"][0]["at"])
        self.assertIn("- 「無い」早合点の注意（N1）: foo", ledger["summary"])
        self.assertEqual(ledger["writes"], 0)

    def test_success_and_unrelated_failure(self):
        self.assertEqual(self.shell("post", "which foo", output="/usr/bin/foo"), "")
        self.assertEqual(self.shell("post", "make build", output="not found", failed=True), "")
        self.assertEqual(self.ledger()["not_found_hints"], [])

    def test_one_hint_per_target_with_session_limit(self):
        self.assertTrue(self.shell("post", "which foo", output=" \t"))
        self.assertEqual(self.shell("post", "type Foo", failed=True), "")
        self.assertTrue(self.shell("post", "command -V bar", output="bar: NOT FOUND"))
        self.assertTrue(self.shell("post", "Get-Command -Name baz",
                                   output="The term 'baz' is not recognized as the name of a cmdlet."))
        self.assertEqual(self.shell("post", "where qux", failed=True), "")
        ledger = self.ledger()
        self.assertIn("- 「無い」早合点の注意（N1）: foo、bar、baz", ledger["summary"])
        self.assertEqual(ledger["writes"], 0)
        self.assertTrue(self.shell("post", "which foo", failed=True, session="other"))

    def test_quiet_has_no_hint_or_summary_line(self):
        self.mode("quiet")
        self.shell("start", " ")
        summary = self.ledger()["summary"]
        self.assertEqual(self.shell("post", "which foo", failed=True), "")
        ledger = self.ledger()
        self.assertEqual(ledger["not_found_hints"], [])
        self.assertEqual(ledger["summary"], summary)

    def test_wrapped_probes(self):
        for command in ("bash -lc 'which -a foo'", "wsl -e whereis bar", 'sh -c "command -v baz"'):
            with self.subTest(command=command):
                self.assertTrue(self.shell("post", command, failed=True))
        self.assertEqual(self.ledger()["writes"], 0)

    def test_whereis_empty_result_and_cmd_type_file(self):
        # whereis は未発見でも終了コード 0 で "foo:" だけを出すことがある
        self.assertTrue(self.shell("post", "whereis foo", output="foo:\n"))
        # cmd の type はファイル表示なので、拡張子のある対象では出さない
        self.assertEqual(self.shell("post", "type README.md", failed=True), "")
        self.assertEqual(self.shell("post", "type empty.txt", output=""), "")
        self.assertEqual([hint["target"] for hint in self.ledger()["not_found_hints"]], ["foo"])

    def test_ambiguous_or_compound_commands(self):
        for command in ("echo which foo", "which foo | head", "which foo && true", "which foo;",
                        "bash -lc 'which foo; true'", "wsl --exec which foo bar", "which -a",
                        "which foo bar", "which $target", "Get-Command -Name", "which foo > out"):
            with self.subTest(command=command):
                self.assertEqual(self.shell("post", command, failed=True), "")
        self.assertEqual(self.ledger()["not_found_hints"], [])


class JobMarkTest(Base):
    """同じ宛先に複数の job が振られていても、印は job ごとに残り、セッションは自分の job に結び付く。"""

    other = "20261210-000000000001-123456-goalie"

    def ledgers(self) -> dict[str, dict]:
        return {p.stem: json.loads(p.read_text(encoding="utf-8"))
                for p in (self.state / "discipline" / "ledgers").glob("*/*.json")}

    def test_second_job_does_not_overwrite_the_first(self):
        self.mark("monthly")
        self.mark("invoice", job=self.other)
        marks = sorted((self.state / "discipline" / "marks").glob("*/*.json"))
        self.assertEqual([p.stem for p in marks], [self.job, self.other])
        runner.clear_job_mark(self.box, self.job, {"to": str(self.dest)})
        self.assertEqual([p.stem for p in (self.state / "discipline" / "marks").glob("*/*.json")], [self.other])

    def test_sessions_bind_to_different_jobs_and_finish_id_wins(self):
        self.mark()
        self.mark(job=self.other)
        first = json.loads(self.hook("start", {"sessionId": "s1"}))["additionalContext"]
        second = json.loads(self.hook("start", {"sessionId": "s2"}))["additionalContext"]
        self.assertIn(f"job {self.job}", first)
        self.assertIn(f"job {self.other}", second)
        self.shell("post", "python skills/ltm-use/scripts/recall_memory.py x", session="s2")
        ledgers = self.ledgers()
        self.assertEqual((ledgers["s1"]["job_id"], ledgers["s2"]["job_id"]), (self.job, self.other))
        self.assertEqual(len(ledgers["s2"]["searches"]), 1)
        # s1 が実は other の job を終えるなら、s1 の台帳はその job に付け替わる
        self.finish("ナレッジ: 記録なし\n作成候補: なし\n", job=self.other, session="s1")
        self.assertEqual(self.ledgers()["s1"]["job_id"], self.other)
        self.assertIsNotNone(self.ledgers()["s1"]["finish"])


class FinishTest(Base):
    def test_quiet_records_but_does_not_deny(self):
        self.mark()
        self.assertEqual(self.finish("やった"), "")
        found = self.violations()
        self.assertTrue(any(v.startswith("E1") for v in found))
        self.assertTrue(any(v.startswith("E2") for v in found))
        self.assertTrue(any(v.startswith("E5") for v in found))

    def test_active_denies_with_missing_items_then_passes(self):
        self.mode("active")
        self.mark()
        out = json.loads(self.finish("やった"))
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("E1", out["permissionDecisionReason"])
        self.assertLessEqual(len(out["permissionDecisionReason"].splitlines()), 3)
        self.shell("post", "python skills/ltm-use/scripts/recall_memory.py x")
        self.shell("pre", f'python "{ACK}" policy ack sm-none --reason "一回限りの文書の誤字修正で繰り返さない"')
        self.assertEqual(self.finish("ナレッジ: ltm-use で検索、記録なし\n"), "")
        self.assertEqual(self.violations(), [])

    def test_step_job_is_judged_by_goalie_not_by_the_hook(self):
        self.mode("active")
        self.mark(steps=True)
        self.assertEqual(self.finish("やめた", status="failed"), "")
        self.assertEqual(self.violations(), [])

    def test_record_claim_needs_a_record_command(self):
        self.mark()
        self.shell("post", "python skills/ltm-use/scripts/recall_memory.py x")
        self.finish("ナレッジ: ltm-use に手順を記録\n作成候補: なし\n")
        self.assertTrue(any("記録のコマンドが見当たりません" in v for v in self.violations()))
        self.shell("post", "python skills/ltm-use/scripts/save_memory.py --title t")
        self.finish(None)
        self.assertEqual(self.violations(), [])

    def test_empty_knowledge_line_does_not_read_the_next_line(self):
        self.mark()
        self.shell("post", "python skills/ltm-use/scripts/recall_memory.py x")
        self.finish("ナレッジ: \n作成候補: 記録なし\n")
        self.assertEqual([v.split()[0] for v in self.violations()], ["E2"])

    def test_designated_machine_must_reach_terminal_or_be_acked(self):
        workflow(self.dest, "monthly")
        self.mark("monthly")
        self.skills()
        self.shell("post", f"python {NEXT} monthly --initial-state", "start")
        self.finish("マシン: monthly\n")
        self.assertTrue(any(v.startswith("E3") for v in self.violations()))
        self.finish("マシン: monthly（start で中断）\n", status="failed")
        self.assertEqual(self.violations(), [])
        self.shell("pre", f'python "{ACK}" policy ack sm-skip --reason "指名のマシンは様式変更前の版で今回に合わない"')
        self.finish("マシン: monthly は使わず\n")
        self.assertEqual(self.violations(), [])

    def test_machine_line_must_match_what_ran(self):
        workflow(self.dest, "monthly")
        workflow(self.dest, "invoice")
        self.skills()
        self.mark()
        self.shell("post", f"python {NEXT} invoice --initial-state", "start")
        self.finish("マシン: monthly\n")
        self.assertTrue(any(v.startswith("E4") for v in self.violations()))
        self.finish("マシン: invoice\n")
        self.assertEqual(self.violations(), [])

    def test_short_or_unknown_ack_is_not_recorded(self):
        self.mode("active")
        self.mark()
        out = self.shell("pre", f'python "{ACK}" policy ack knowledge-skip --reason "短い"')
        self.assertIn("10 字以上", json.loads(out)["permissionDecisionReason"])
        out = self.shell("pre", f'python "{ACK}" policy ack whatever --reason "十分に長い理由をここに書いておく"')
        self.assertIn("knowledge-skip", json.loads(out)["permissionDecisionReason"])
        self.assertEqual(self.ledger()["acks"], [])

    def test_fourth_deny_escalates_and_passes(self):
        self.mode("active")
        self.mark()
        for _ in range(3):
            self.assertIn("deny", self.finish("やった"))
        self.assertEqual(self.finish(None), "")
        ledger = self.ledger()
        self.assertEqual(ledger["escalated"], ["F1"])
        self.assertIn("- 作法違反（上限を超えたので止めずに通した）: F1", ledger["summary"])


class GuardTest(Base):
    def test_writes_to_state_and_pack_settings_are_denied_in_any_mode(self):
        for mode in ("quiet", "active"):
            self.mode(mode)
            for payload in (
                {"toolName": "edit", "toolArgs": {"path": str(self.state / "discipline" / "x.json"), "new_str": "{}"}},
                {"toolName": "create", "toolArgs": {"path": str(hd.PACKS / "discipline.rules.json"), "file_text": "{}"}},
                {"toolName": "bash", "toolArgs": {"command": f"rm -rf {self.state.as_posix()}/discipline"}},
            ):
                with self.subTest(mode=mode, tool=payload["toolName"]):
                    self.assertEqual(json.loads(self.hook("pre", payload))["permissionDecision"], "deny")
        self.assertEqual(self.hook("pre", {"toolName": "view", "toolArgs": {"path": str(self.state / "profile.json")}}), "")
        self.assertEqual(self.hook("pre", {"toolName": "edit", "toolArgs": {"path": str(self.dest / "a.md")}}), "")

    def denied(self, command: str, cwd: Path | None = None) -> bool:
        out = self.shell("pre", command, cwd=cwd)
        return bool(out) and json.loads(out)["permissionDecision"] == "deny"

    def test_shell_detours_are_denied(self):
        self.mark()   # discipline/marks を実在させ、* での迂回も確かめる
        root = self.state.parent
        env = {"HOME": str(root), "USERPROFILE": str(root), "HOOKPACK_HOME": str(self.state),
               "MYSTATE": str(self.state)}
        with mock.patch.dict(os.environ, env):
            for command in (
                "rm -rf ~/state/discipline",
                'rm -rf "$HOME/state/discipline/marks"',
                "rm -rf ${MYSTATE}/discipline",
                "Remove-Item -Recurse $env:MYSTATE\\discipline",
                "del /s %MYSTATE%\\discipline",
                "rm -rf $HOOKPACK_HOME",
                "rm -rf ../state/discipline/ledgers",
                "cd .. && rm -rf state",
                "cd ..; rm -rf state/discipline",
                "rm -rf ../st*/discipline",
                'python -c "import shutil; shutil.rmtree(\'../state/discipline\')"',
                "python3 - <<'EOF'\nimport os; os.remove('../state/profile.json')\nEOF",
                "bash -c 'echo {} > ../state/discipline/marks/x.json'",
                "node -e \"require('fs').rmSync(process.env.HOOKPACK_HOME, {recursive: true})\"",
                "find / -path '*discipline/marks*' -delete",
                "sed -i s/a/b/ ../../hookpack/packs/discipline.rules.json",
                f"ln -s {self.state} link && rm -rf link/discipline",
            ):
                with self.subTest(command=command):
                    self.assertTrue(self.denied(command))
            self.assertTrue(self.denied("rm -rf marks", cwd=self.state / "discipline"))
            edit = {"toolName": "edit", "toolArgs": {"path": "~/state/profile.json", "new_str": "{}"}}
            self.assertEqual(json.loads(self.hook("pre", edit))["permissionDecision"], "deny")
            for command in (
                "rm -rf build",
                "python skills/ltm-use/scripts/recall_memory.py 月次",
                f'python "{ACK}" policy ack sm-none --reason "一回限りの文書の誤字修正で繰り返さない"',
                FINISH.format(id=self.job, status="ok", report=self.report),
                "git status && echo $HOME",
                "cd ../hub && ls",
            ):
                with self.subTest(allowed=command):
                    self.assertFalse(self.denied(command))


class FailOpenTest(Base):
    def run_hook_process(self, event: str, stdin: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-B", str(HOOK), event, "--client", "copilot", "--state", str(self.state)],
                              input=stdin, capture_output=True, encoding="utf-8",
                              env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=30)

    def test_broken_inputs_pass_silently(self):
        self.mark()
        payload = json.dumps({"cwd": str(self.dest), "toolName": "bash", "sessionId": "s1",
                              "toolArgs": json.dumps({"command": FINISH.format(id=self.job, status="ok", report="x")})})
        self.mode("active")
        cases = {
            "garbage stdin": lambda: None,
            "broken mark": lambda: [p.write_text("{", encoding="utf-8") for p in
                                    (self.state / "discipline" / "marks").glob("*/*.json")],
            "broken profile": lambda: (self.state / "profile.json").write_text("{", encoding="utf-8"),
        }
        for label, breaker in cases.items():
            with self.subTest(label):
                breaker()
                result = self.run_hook_process("pre", "not json" if label == "garbage stdin" else payload)
                self.assertEqual((result.returncode, result.stdout), (0, ""))
                if label == "garbage stdin":
                    # 台帳が壊れていても、作り直して通す
                    self.shell("post", "python recall_memory.py x")
                    for path in (self.state / "discipline" / "ledgers").glob("*/*.json"):
                        path.write_text("{", encoding="utf-8")
                    result = self.run_hook_process("pre", payload)
                    self.assertEqual(result.returncode, 0)
                    self.assertIn("deny", result.stdout)   # active で、作法が足りないので止める（壊れた台帳は作り直す）
                    continue
                self.assertEqual((result.returncode, result.stdout), (0, ""))

    def test_ack_command_itself(self):
        ok = subprocess.run([sys.executable, "-B", str(HOOK), "ack", "sm-none", "--reason", "一回限りの作業で繰り返さない"],
                            capture_output=True, encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        self.assertEqual(ok.returncode, 0)
        bad = subprocess.run([sys.executable, "-B", str(HOOK), "ack", "sm-none", "--reason", "短い"],
                             capture_output=True, encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        self.assertEqual(bad.returncode, 2)


class KeyTest(unittest.TestCase):
    def test_hook_and_goalie_agree_on_the_folder_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "宛先 with space"
            folder.mkdir()
            self.assertEqual(hd.folder_key(folder), runner.folder_key(folder))


if __name__ == "__main__":
    unittest.main()
