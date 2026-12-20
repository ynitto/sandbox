"""Agent Plugins 1.1 のフック定義変換を検証する。"""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tools.hookpack.adapters import agent_plugins


SCHEMA = "https://agent-plugins.org/schemas/1.1.0/hooks.schema.json"
BASE = {"name": "開始", "event": "session_start", "command": "node"}


class AgentPluginsTest(unittest.TestCase):
    def test_canonical_events(self) -> None:
        expected = {
            "session_start": "SessionStart", "prompt_submit": "UserPromptSubmit",
            "prompt_transformed": None, "pre_tool_use": "PreToolUse",
            "tool_success": "PostToolUse", "tool_failure": "PostToolUse",
            "turn_stop": "Stop", "session_end": None,
        }
        self.assertEqual(
            {key: value["trigger"] for key, value in agent_plugins.CANONICAL_EVENTS.items()},
            expected,
        )
        args = ["${PLUGIN_ROOT}/開始.js", "", "${PLUGIN_DATA}"]
        result, warnings = agent_plugins.convert_canonical([
            dict(BASE, event="turn_stop", args=[]),
            dict(BASE, args=args, enabled=True),
            dict(BASE, event="tool_success"),
            dict(BASE, event="prompt_submit"),
            dict(BASE, command="./hooks/run"),
            dict(BASE, event="pre_tool_use"),
        ])
        hooks = {
            "Stop": [{"command": "node"}],
            "SessionStart": [{"command": "node", "args": args}, {"command": "./hooks/run"}],
            "PostToolUse": [{"command": "node"}],
            "UserPromptSubmit": [{"command": "node"}],
            "PreToolUse": [{"command": "node"}],
        }
        self.assertEqual(result, {"$schema": SCHEMA, "hooks": hooks})
        self.assertEqual(list(result["hooks"]), list(hooks))
        self.assertEqual(len(warnings), 1)
        self.assertIn("成否", warnings[0])
        self.assertEqual(agent_plugins.convert_canonical([]), ({"$schema": SCHEMA, "hooks": {}}, []))

    def test_omissions(self) -> None:
        for event, reason in (("prompt_transformed", "本文"), ("session_end", "SessionEnd"),
                              ("session_start", "無効")):
            with self.subTest(event=event):
                definition = dict(BASE, event=event, enabled=event != "session_start")
                result, warnings = agent_plugins.convert_canonical([definition])
                self.assertEqual(result["hooks"], {})
                self.assertEqual(len(warnings), 1)
                for word in ("開始", event, reason, "省略"):
                    self.assertIn(word, warnings[0])
                for field in ({"command": None}, {"args": [1]}, {"name": ""}):
                    with self.assertRaises(ValueError):
                        agent_plugins.convert_canonical([{**definition, **field}])

    def test_post_tool_use(self) -> None:
        result, warnings = agent_plugins.convert_canonical([
            dict(BASE, name="成功", event="tool_success"),
            dict(BASE, name="失敗", event="tool_failure", command="./error"),
        ])
        self.assertEqual(result["hooks"]["PostToolUse"], [{"command": "node"}, {"command": "./error"}])
        self.assertEqual(len(warnings), 3)
        self.assertTrue(all("成否" in warning for warning in warnings))
        self.assertTrue(any("両方" in warning and "成功" in warning and "失敗" in warning
                            for warning in warnings))

    def test_dropped_fields(self) -> None:
        extra = dict(matcher="read", description="", timeout=0, confirm=False, custom=1)
        result, warnings = agent_plugins.convert_canonical([{**BASE, **extra}])
        self.assertEqual(result["hooks"], {"SessionStart": [{"command": "node"}]})
        self.assertEqual(len(warnings), len(extra))
        for key in extra:
            self.assertTrue(any(key in w and "開始" in w and "session_start" in w for w in warnings))
        self.assertTrue(any("matcher" in w and "意味を持たない" in w for w in warnings))

    def test_matcher_warnings(self) -> None:
        for event, enabled, broadens in (
            ("session_end", True, False), ("pre_tool_use", False, False),
            ("session_start", True, False), ("prompt_submit", True, False),
            ("turn_stop", True, False), ("pre_tool_use", True, True),
            ("tool_success", True, True), ("tool_failure", True, True),
        ):
            with self.subTest(event=event, enabled=enabled):
                definition = dict(BASE, event=event, enabled=enabled, matcher="read")
                _, warnings = agent_plugins.convert_canonical([definition])
                self.assertEqual(any("全ツール" in w for w in warnings), broadens)

    def test_tool_failure_alone(self) -> None:
        _, warnings = agent_plugins.convert_canonical([dict(BASE, event="tool_failure")])
        self.assertEqual(len(warnings), 1)
        self.assertIn("成否", warnings[0])
        self.assertNotIn("両方", warnings[0])

    def test_args_are_copied(self) -> None:
        args = ["run.js"]
        result, _ = agent_plugins.convert_canonical([dict(BASE, args=args)])
        args.append("--verbose")
        self.assertEqual(result["hooks"]["SessionStart"][0]["args"], ["run.js"])

    def test_command_characters(self) -> None:
        for command in ("node;rm", "node$(id)", "a|b", "a&b", "a>b", "a<b", "a`b",
                        "a*b", "a?b", "a#b", "a~b", "a'b", 'a"b', "a=b", "a,b",
                        "node:run", "a\x01b", "a\x1fb", "a\x7fb"):
            with self.subTest(command=command), self.assertRaises(ValueError):
                agent_plugins.convert_canonical([dict(BASE, command=command)])
        for command in ("g++", "./hooks/run.sh", "my_tool-1@dev"):
            with self.subTest(command=command):
                result, _ = agent_plugins.convert_canonical([dict(BASE, command=command)])
                self.assertEqual(result["hooks"]["SessionStart"], [{"command": command}])
        for command in ("${PLUGIN_ROOT}/run", "${PLUGIN_DATA}"):
            with self.subTest(command=command), self.assertRaisesRegex(ValueError, "変数を展開できません"):
                agent_plugins.convert_canonical([dict(BASE, command=command)])

    def test_invalid_fields(self) -> None:
        invalid = {
            "command": [None, 1, [], "", " ", "a\x00", "python hook.py", "a\tb",
                        "${PLUGIN_ROOT}/run", "${PLUGIN_DATA}", "/usr/bin/python",
                        r"C:\tools\hook.exe", "C:run", r".\run", "../hook", "hooks/run",
                        "./hooks/../run", "./"],
            "args": ["run", None, [1], ["a\x00"]],
            "enabled": [1, None, "false"],
            "event": ["unknown", None, []],
        }
        for key, values in invalid.items():
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaisesRegex(ValueError, "開始"):
                    agent_plugins.convert_canonical([{**BASE, key: value}])
        with self.assertRaisesRegex(ValueError, "command と args"):
            agent_plugins.convert_canonical([dict(BASE, command="python hook.py")])

    def test_invalid_definitions(self) -> None:
        for payload in ({}, None, [1], [{}], [{"name": "開始"}], [{"name": "開始", "event": "turn_stop"}],
                        [dict(BASE, name=1)], [dict(BASE, name="  ")]):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                agent_plugins.convert_canonical(payload)

    def run_cli(self, *args: str, data: str = "") -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, agent_plugins.__file__, *args], input=data,
            capture_output=True, encoding="utf-8",
        )

    def test_cli_utf8_stdin(self) -> None:
        data = json.dumps([dict(BASE, args=["開始.js"], timeout=0)], ensure_ascii=False)
        with patch.dict(os.environ, PYTHONIOENCODING="latin-1"):
            result = self.run_cli("-", data=data)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["hooks"]["SessionStart"][0]["args"], ["開始.js"])
        self.assertIn("開始", result.stderr)

    def test_cli(self) -> None:
        data = json.dumps([dict(BASE, args=["開始.js"], timeout=0)])
        expected = {"$schema": SCHEMA, "hooks": {"SessionStart": [{"command": "node", "args": ["開始.js"]}]}}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "hooks.json"
            path.write_text(data, encoding="utf-8")
            for args in ((str(path),), ("-",), ()):
                result = self.run_cli(*args, data="" if args == (str(path),) else data)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, json.dumps(expected, ensure_ascii=False, indent=2) + "\n")
                self.assertIn("timeout", result.stderr)
            for result in (self.run_cli(data="{"), self.run_cli("-", data="[{}]"),
                           self.run_cli(str(path) + ".missing")):
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                self.assertTrue(result.stderr)


if __name__ == "__main__":
    unittest.main()
