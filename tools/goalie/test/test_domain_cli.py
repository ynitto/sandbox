"""利用者が打つコマンドが、決めた名前だけで各ドメインの処理に届くこと。"""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

import test_today_pilot


GOALIE = Path(__file__).resolve().parents[1]


def run(*args):
    return subprocess.run([sys.executable, str(GOALIE / "goalie.py"), *map(str, args)],
                          capture_output=True, text=True, encoding="utf-8", check=False)


class DomainCliTests(unittest.TestCase):
    def okay(self, *args):
        result = run(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_new_domains_and_retired_commands(self):
        for command in ("intake", "derivatives", "obsidian", "e2e", "harvest", "proposals", "cycle"):
            result = run(command, "--help")
            self.assertEqual(result.returncode, 2)
            self.assertIn("知らないコマンドです", result.stderr)
        self.okay("knowledge", "selfcheck")
        with tempfile.TemporaryDirectory() as hub:
            self.okay("posts", "mark", "preview", "--dir", hub)
            self.okay("posts", "--dir", hub, "mark", "preview")
            self.okay("system", "derivatives", "status", "--dir", hub)
            self.okay("system", "--dir", hub, "derivatives", "status")

    def test_help_shows_the_public_command_names(self):
        for command in (("knowledge", "curate"), ("knowledge", "digest"), ("knowledge", "undo"),
                        ("posts", "mark", "run"), ("posts", "stats"), ("posts", "format"), ("posts", "normalize"), ("job", "run"), ("vault",), ("run",), ("batch",)):
            with self.subTest(command=command):
                name = " ".join(command)
                self.assertRegex(self.okay(*command, "--help"), rf"^usage: goalie {name}\s")

    def test_posts_format_matches_installed_spec_and_examples(self):
        import posts
        spec = GOALIE / "setup_assets/posts-format.md"
        output = self.okay("posts", "format")
        self.assertIn("format", self.okay("posts", "--help"))
        self.assertNotIn("migrate", self.okay("posts", "--help"))
        self.assertIn("normalize", self.okay("posts", "--help"))
        self.assertEqual(run("posts", "migrate", "--help").returncode, 2)
        self.assertEqual(output, spec.read_text(encoding="utf-8"))
        self.assertIn(f"{posts.HEADER_BYTES // 1024} KiB・{posts.HEADER_LINES} 行以内", output)
        examples = re.findall(r"(?ms)^```markdown\n(.*?)^```$", output)
        self.assertEqual(len(examples), 3)
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            for i, (example, place, expected) in enumerate(zip(examples, ["public", "private", "public"], [2, 1, 0])):
                path = root / f"post-{i}.md"
                path.write_text(example, encoding="utf-8")
                reader = posts._FileReader({"teams": "public", "mail": "private"})
                posts._read_file(path, root, place, reader)
                self.assertFalse([op for op in reader.ops if op[0] == "warn"], reader.ops)
                items = [op[2] for op in reader.ops if op[0] == "item"]
                self.assertEqual(len(items), expected)
                self.assertTrue(all(row["visibility"] == place for row in items))
                if i == 0:
                    self.assertTrue(items[1]["deleted"])
                    self.assertEqual(items[1]["observed_at"], "2026-12-26T10:00:00+09:00")
                    self.assertEqual(items[0]["author"], "")
                if i == 1:
                    self.assertEqual(items[0]["title"], "件名")
                    self.assertEqual(items[0]["to"], "user@example.invalid")
            # リポジトリ・docs・ハブに依存しない単独配置、出力は UTF-8。
            tool = root / "standalone"
            shutil.copytree(GOALIE, tool, ignore=shutil.ignore_patterns("test", "__pycache__"))
            cmd = [sys.executable, str(tool / "goalie.py"), "posts", "format"]
            before = set(tool.rglob("*"))
            result = subprocess.run(cmd, cwd=root, capture_output=True, encoding="utf-8")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, output)
            self.assertEqual(set(tool.rglob("*")), before)
            (tool / "setup_assets/posts-format.md").unlink()
            result = subprocess.run(cmd, cwd=root, capture_output=True, encoding="utf-8")
            self.assertEqual(result.returncode, 1)
            self.assertEqual(result.stdout, "")
            self.assertIn("書式ファイルを読めません", result.stderr)
            self.assertEqual(run("posts", "format", "--dir", root).returncode, 2)

    def test_every_parser_is_a_public_command(self):
        # 引数の定義に、利用者が打てない内部だけのコマンド名を残さない。
        import argparse
        import domain_cli
        import goalie
        parser = goalie.build_parser()
        commands = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction)).choices
        for name in commands:
            with self.subTest(command=name):
                self.assertIn(f"usage: goalie {name} ", self.okay(*name.split(), "--help").replace("\n", " "))
        public = {f"{group} {action}" for table in (domain_cli.ACTIONS, domain_cli.GROUPS)
                  for group, actions in table.items() for action in actions}
        self.assertEqual({name for name in commands if not name.startswith("proposal ")} - public,
                         {"run", "batch", "vault"})

    def test_every_command_documents_its_arguments(self):
        # どのコマンドのヘルプにも --dir が出て、引数にはどれも説明がある。
        import argparse
        import domain_cli
        import goalie
        from unittest.mock import patch
        import queue_cli
        nested = {"posts mark": ("preview", "run"), "system derivatives": ("run", "status"),
                  "system jobs": queue_cli.JOBS, "system targets": queue_cli.TARGETS, **domain_cli.GROUPS}
        commands = [f"{group} {action}" for group, actions in domain_cli.ACTIONS.items() for action in actions]
        commands = [f"{name} {last}" for name in commands for last in nested.get(name, ("",))]
        commands += [f"proposal {name}" for name in ("list", "show", "approve", "reject", "export", "import-decisions")]
        commands += [f"proposal {name} --kind today" for name in (
            "list", "show", "check-source", "approve", "reject", "prepare", "model-prompt", "collect", "discard")]
        commands += [f"proposal {name} --kind pattern" for name in ("list", "show", "approve", "reject")]
        commands += [f"request {name}" for name in ("list", "show", "cancel", "done", "start", "finish")]
        commands += ["job next", "vault", "run", "batch"]
        seen = []

        def formatted(parser, *args, **kwargs):
            seen.append(parser)

        for name in commands:
            seen.clear()
            with self.subTest(command=name), patch.object(argparse.ArgumentParser, "print_help", formatted):
                with self.assertRaises(SystemExit):
                    goalie.main([*name.split(), "--help"])
                [parser] = seen
                self.assertEqual(parser.prog, f"goalie {name}".strip())
                if name.strip() not in {"policy ack", "posts format", "system setup"}:
                    self.assertIn("--dir", parser.format_help())
                self.assertEqual([action.dest for action in parser._actions if not action.help], [])

    def test_system_setup_takes_no_arguments_and_needs_a_terminal(self):
        for extra, message in ((["--dir", "hub"], "オプションを取りません"), (["--yes"], "オプションを取りません"),
                               ([], "端末で起動してください")):
            with self.subTest(extra=extra):
                result = subprocess.run([sys.executable, str(GOALIE / "goalie.py"), "system", "setup", *extra],
                                        input="", capture_output=True, encoding="utf-8")   # Windows の NUL は端末扱い
                self.assertEqual(result.returncode, 2)
                self.assertIn(f"goalie system setup は{message}", result.stderr)
        # --dir を操作の前に書いても、無視せず断る。
        self.assertEqual(run("system", "--dir", "hub", "setup").returncode, 2)
        self.assertIn("usage: goalie system setup", self.okay("system", "setup", "--help"))

    def test_modules_are_not_run_directly(self):
        # 手で動かす入口は goalie。直接動かすのは受け箱の runner と、初期設定・夜間メニュー・フックの入口だけ。
        direct = {path.name for path in GOALIE.glob("*.py") if '__name__ == "__main__"' in path.read_text(encoding="utf-8")}
        self.assertEqual(direct, {"goalie.py", "runner.py", "install.py", "nightly_menu.py", "discipline.py",
                                  "job_token.py"})

    def test_read_only_system_commands_do_not_write_bytecode(self):
        env = {key: value for key, value in os.environ.items() if not key.startswith("PYTHON")}
        with tempfile.TemporaryDirectory() as tmp:
            tool = Path(tmp) / "goalie"
            shutil.copytree(GOALIE, tool, ignore=shutil.ignore_patterns("test", "__pycache__"))
            subprocess.run([sys.executable, str(tool / "goalie.py"), "system", "drift", "--dir", tmp],
                           capture_output=True, env=env, check=False)
            self.assertFalse((tool / "__pycache__").exists())

    def test_current_guides_dags_and_diagrams_do_not_call_retired_commands(self):
        import system_setup
        retired = "|".join(system_setup.OLD_COMMANDS)
        # 文書・図・DAG 例の「goalie.py harvest」「goalie intake」「"goalie.py"\n- "cycle"」の形を見る。
        call = re.compile(rf"""goalie(?:\.py)?["']?(?:\s+|,\s*|\s*\n\s*-\s*)["']?(?:{retired})(?![\w-])""")
        docs = GOALIE.parents[1] / "docs/guides"
        paths = [GOALIE / "README.md", *GOALIE.glob("dags/*.yaml"), *(docs / "personal-agent").glob("*.md"),
                 *(docs / "personal-agent").glob("*.py"), *(docs / "personal-agent").glob("*.drawio"),
                 *docs.glob("*goalie*.md")]
        found = []
        for path in paths:
            text = path.read_text(encoding="utf-8")
            for match in call.finditer(text):
                line = text.splitlines()[text.count("\n", 0, match.start())]
                if not re.search("廃止した|旧コマンド|以前の入口", line):   # 移行の案内だけは旧名を書く
                    found.append(f"{path}: {match[0]!r}")
        self.assertEqual(found, [])
        for path in GOALIE.glob("dags/*.yaml"):
            self.assertEqual(system_setup.legacy_dag_text(path.read_text(encoding="utf-8")), "", path.name)

    def test_knowledge_and_mark_arguments(self):
        import domain_cli
        from unittest.mock import patch
        for module, args, expected in (
            ("knowledge_curate", ["knowledge", "curate", "--max-pages", "4", "--max-memories", "2"],
             ["--max-pages", "4", "--max-memories", "2"]),
            ("knowledge_digest", ["knowledge", "digest", "--max-topics", "2", "--max-posts", "5"],
             ["--max-topics", "2", "--max-posts", "5"]),
            ("knowledge_pages", ["knowledge", "pages", "--undo", "abc"], ["--undo", "abc"]),
            ("knowledge_curate", ["knowledge", "audit"], []),
            ("knowledge_curate", ["knowledge", "undo", "abc"], ["abc"]),
            ("posts_mark", ["posts", "mark", "run"], []),
        ):
            flags = [] if "undo" in args else ["--json"]
            for index in (1, len(args)):
                with patch(module + ".main", return_value=0) as main:
                    path = ["--dir", "hub"]
                    domain_cli.main(args[:index] + path + args[index:] + flags, None)
                    first = [] if module in ("knowledge_digest", "knowledge_pages") else [args[-1] if module == "posts_mark" else args[1]]
                    main.assert_called_once_with(first + path + expected + flags)

    def test_today_approval_replay_uses_the_same_request(self):
        fixture = test_today_pilot.TodayPilot()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        row = fixture.candidate()
        ref, version = row["candidate_id"], row["version"]
        hub = fixture.hub
        listed = json.loads(self.okay("proposal", "list", "--kind", "today", "--dir", hub))
        self.assertEqual([candidate["candidate_id"] for candidate in listed], [ref])
        displayed = json.loads(self.okay("proposal", "show", f"today:{ref}", "--dir", hub))
        self.assertEqual((displayed["version"], displayed["prompt"]), (version, row["prompt"]))
        self.assertEqual(run("proposal", "show", f"pattern:{ref}", "--dir", hub).returncode, 2)
        self.assertEqual(run("proposal", "show", f"today:{ref}", "--kind", "discovery", "--dir", hub).returncode, 2)
        self.okay("proposal", "check-source", ref, version, "--outcome", "open", "--dir", hub)
        first = self.okay("proposal", "approve", ref, version, "--dir", hub)
        self.assertEqual(self.okay("proposal", "approve", f"today:{ref}", version, "--dir", hub), first)
        job_id = json.loads(first)["request_id"]
        jobs = json.loads(self.okay("request", "list", "--dir", hub))
        self.assertEqual([job["request_id"] for job in jobs], [job_id])
        request = json.loads(self.okay("request", "--dir", hub, "show", f"request:{job_id}"))
        self.assertEqual(request["prompt"], row["prompt"])
        self.assertNotIn("result", request)
        self.assertNotIn("job_id", request)
        self.assertEqual(run("request", "done", job_id, "--dir", hub).returncode, 1)
        self.assertIn("今日", self.okay("vault", "today", "--dir", hub))
        self.assertEqual(json.loads(self.okay("request", "start", job_id, "--dir", hub))["prompt"], row["prompt"])
        result = fixture.root / "result.txt"
        result.write_text("調べた結果", encoding="utf-8")
        self.assertEqual(json.loads(self.okay("request", "finish", job_id, result, "--dir", hub))["status"], "published")
        self.assertEqual(json.loads(self.okay("request", "show", job_id, "--dir", hub))["result"], "調べた結果")
        fixture.proof(row)  # Fixed old test-clock proof is stale for the actual CLI.
        self.assertNotIn("result", json.loads(self.okay("request", "show", job_id, "--dir", hub)))
        self.assertEqual(json.loads(self.okay("request", "done", job_id, "--dir", hub))["status"], "done")

    def test_discovery_and_pattern_help_dispatch_without_rewriting_json_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            hub = Path(tmp) / "goal"
            self.okay("goal", "init", "--dir", hub)
            self.assertIn("名前", self.okay("goal", "show", "--dir", hub))
            self.assertEqual(json.loads(self.okay("proposal", "list", "--dir", hub, "--json")), [])
            self.assertEqual(run("proposals", "list", "--dir", hub).returncode, 2)
            self.assertEqual(run("today", "--dir", hub).returncode, 2)
            self.assertIn("--reservation-file", self.okay("work", "pattern", "revise", "--help"))
            self.assertEqual(self.okay("posts", "list", "--dir", hub).strip(), "[]")
            self.assertEqual(self.okay("posts", "--dir", hub, "check"), "")
            self.assertIn("usage: goalie system doctor", self.okay("system", "doctor", "--help"))
            self.assertNotIn("batch", self.okay("system", "--help"))
