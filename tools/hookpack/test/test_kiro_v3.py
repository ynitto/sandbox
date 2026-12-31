"""Kiro V3 のフック変換と権限応答を検証する。"""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tools.hookpack.adapters import kiro_v3


class KiroV3Test(unittest.TestCase):
    def test_canonical_events(self) -> None:
        expected = {
            "session_start": "SessionStart",
            "prompt_submit": "UserPromptSubmit",
            "prompt_transformed": None,
            "tool_success": "PostToolUse",
            "tool_failure": "PostToolUse",
            "turn_stop": "Stop",
            "session_end": "SessionEnd",
        }
        self.assertEqual(
            {name: mapping["trigger"] for name, mapping in kiro_v3.CANONICAL_EVENTS.items()},
            expected,
        )
        definitions = [
            {"name": event, "event": event, "command": "python hook.py"} for event in expected
        ]
        definitions[3].update(matcher="read", timeout=0, enabled=False)
        standalone, warnings = kiro_v3.convert_canonical(definitions)
        self.assertEqual(standalone["version"], "v1")
        self.assertEqual(
            {hook["name"]: hook["trigger"] for hook in standalone["hooks"]},
            {event: trigger for event, trigger in expected.items() if trigger is not None},
        )
        self.assertEqual(standalone["hooks"][2], {
            "name": "tool_success", "trigger": "PostToolUse",
            "action": {"type": "command", "command": "python hook.py"},
            "matcher": "read", "timeout": 0, "enabled": False,
        })
        self.assertTrue(any("prompt_transformed" in warning and "対応なし" in warning for warning in warnings))
        self.assertTrue(any("tool_failure" in warning and "成否判別は未確認" in warning for warning in warnings))
        self.assertTrue(any("tool_failure" in warning and "失敗時に所見が届くかは未確認" in warning for warning in warnings))
        self.assertTrue(any(
            "tool_success" in warning and "次ステップで読まれる" in warning and "取り消せない" in warning
            for warning in warnings
        ))
        self.assertTrue(any(
            "両方があります" in warning and "毎回実行されます" in warning and "失敗時に所見が届くかは未確認" in warning
            for warning in warnings
        ))
        success = kiro_v3.CANONICAL_EVENTS["tool_success"]
        failure = kiro_v3.CANONICAL_EVENTS["tool_failure"]
        self.assertIn("成否を絞る変換にはならない", success["note"])
        self.assertIn("stdin での成否判別は未確認", success["note"])
        self.assertIn("CLI 3.10.3+", success["status"])
        self.assertIn("実機での所見の届き方は未確認", success["status"])
        self.assertIn("失敗時に所見が届くかは未確認", failure["note"])
        self.assertIn("失敗時に所見が届くかは未確認", failure["status"])

    def test_unknown_canonical_event(self) -> None:
        with self.assertRaisesRegex(ValueError, "未知の正規イベント: unknown"):
            kiro_v3.convert_canonical([{"name": "x", "event": "unknown", "command": "echo x"}])

    def test_invalid_hook_name(self) -> None:
        for name in (None, 123, "", "  "):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "name"):
                kiro_v3.convert_canonical([{"name": name, "event": "session_start", "command": "echo"}])

    def test_canonical_rejects_incomplete_definition(self) -> None:
        valid = {"name": "開始", "event": "session_start", "command": "echo"}
        cases = [
            ({"name": "x", "command": "echo"}, "2 番目の定義 \\(x\\): event"),
            ({"name": "x", "event": 1, "command": "echo"}, "2 番目の定義 \\(x\\): event"),
            ({"event": "prompt_transformed", "command": "echo"}, "2 番目の定義: name"),
            ("session_start", "2 番目の定義: オブジェクト"),
        ]
        for definition, message in cases:
            with self.subTest(definition=definition), self.assertRaisesRegex(ValueError, message):
                kiro_v3.convert_canonical([valid, definition])

    def test_canonical_rejects_duplicate_names(self) -> None:
        definitions = [
            {"name": "案内", "event": "session_start", "command": "echo start"},
            {"name": "案内", "event": "turn_stop", "command": "echo stop"},
        ]
        with self.assertRaisesRegex(ValueError, "2 番目の定義 \\(案内\\): name が 1 番目の定義と重複"):
            kiro_v3.convert_canonical(definitions)

    def test_confirm_only_for_stop(self) -> None:
        definition = {"command": "echo", "confirm": True}
        with self.assertRaisesRegex(ValueError, "confirm"):
            kiro_v3.convert_legacy_v2({"preToolUse": [definition]})
        standalone, _ = kiro_v3.convert_legacy_v2({"stop": [definition]})
        self.assertIs(standalone["hooks"][0]["confirm"], True)

    def test_legacy_v2(self) -> None:
        standalone, warnings = kiro_v3.convert_legacy_v2({
            "agentSpawn": [{"command": "echo start"}],
            "userPromptSubmit": [{"command": "echo prompt"}],
            "preToolUse": [
                {"command": "echo read", "matcher": "fs_read"},
                {"command": "echo shell", "matcher": "execute_cmd"},
            ],
            "postToolUse": [{"command": "echo post", "matcher": "^custom$"}],
            "stop": [{"command": "echo stop"}],
            "unknownTrigger": [{"command": "echo unknown"}],
        })
        self.assertEqual(standalone["version"], "v1")
        hooks = standalone["hooks"]
        self.assertEqual([hook["trigger"] for hook in hooks], [
            "SessionStart", "UserPromptSubmit", "PreToolUse", "PreToolUse", "PostToolUse", "Stop",
        ])
        self.assertEqual([hook.get("matcher") for hook in hooks[2:5]], ["read", "shell", "^custom$"])
        self.assertEqual(hooks[3]["name"], "preToolUse-1")
        self.assertEqual(hooks[0]["action"], {"type": "command", "command": "echo start"})
        self.assertEqual(sum("広く当たる" in warning for warning in warnings), 2)
        self.assertTrue(any("unknownTrigger" in warning for warning in warnings))

    def test_tool_failure_only_warning(self) -> None:
        _, warnings = kiro_v3.convert_canonical([
            {"name": "失敗時", "event": "tool_failure", "command": "python hook.py"},
        ])
        self.assertTrue(any(
            "tool_failure" in warning and "失敗時に所見が届くかは未確認" in warning
            for warning in warnings
        ))
        self.assertFalse(any("両方があります" in warning for warning in warnings))

    def test_post_tool_use_findings(self) -> None:
        self.assertEqual(kiro_v3.post_tool_use_findings("lint の指摘"), {
            "hookSpecificOutput": {
                "hookEventName": "PostToolUse",
                "additionalContext": "lint の指摘",
            }
        })
        with self.assertRaises(ValueError):
            kiro_v3.post_tool_use_findings("")

    def test_permission_decision(self) -> None:
        allow = {"hookSpecificOutput": {"decision": {"behavior": "allow"}}}
        deny = {"hookSpecificOutput": {"decision": {"behavior": "deny", "message": "確認が必要"}}}
        self.assertEqual(kiro_v3.permission_decision("allow"), allow)
        self.assertEqual(kiro_v3.permission_decision("deny", "確認が必要"), deny)
        self.assertEqual(kiro_v3.parse_permission_decision(allow), "allow")
        self.assertEqual(kiro_v3.parse_permission_decision(deny), "deny")
        for behavior, message in [("ask", None), ("deny", None), ("deny", " ")]:
            with self.subTest(behavior=behavior, message=message), self.assertRaises(ValueError):
                kiro_v3.permission_decision(behavior, message)

    def test_permission_decision_without_valid_output(self) -> None:
        for payload in (
            None,
            {"hookSpecificOutput": {"permissionDecision": "allow"}},
            {"decision": {"behavior": "allow"}},
            {"hookSpecificOutput": {"decision": {"behavior": "ask"}}},
            {"hookSpecificOutput": {"decision": {"behavior": "deny"}}},
        ):
            with self.subTest(payload=payload):
                self.assertIsNone(kiro_v3.parse_permission_decision(payload))

    def test_cli_output(self) -> None:
        adapter = Path(kiro_v3.__file__)
        cases = [
            ("canonical", [
                {"name": "開始", "event": "session_start", "command": "echo start"},
                {"name": "追記", "event": "prompt_transformed", "command": "echo hint"},
            ], "開始", "prompt_transformed"),
            ("legacy-v2", {
                "agentSpawn": [{"command": "echo start"}],
                "unknownTrigger": [{"command": "echo unknown"}],
            }, "agentSpawn-0", "unknownTrigger"),
        ]
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "input.json"
            for mode, payload, name, warning in cases:
                with self.subTest(mode=mode):
                    source.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                    result = subprocess.run(
                        [sys.executable, str(adapter), mode, str(source)],
                        capture_output=True, encoding="utf-8", check=True,
                    )
                    self.assertEqual(json.loads(result.stdout), {
                        "version": "v1",
                        "hooks": [{
                            "name": name, "trigger": "SessionStart",
                            "action": {"type": "command", "command": "echo start"},
                        }],
                    })
                    self.assertIn(warning, result.stderr)

    def test_cli_rejects_invalid_command_without_emitting_a_hook_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "input.json"
            for command in (None, 123, ["echo", "sample"], "", "  \t", "echo\x00test"):
                for mode, payload in (
                    ("canonical", [{"name": "sample", "event": "session_start", "command": command}]),
                    ("legacy-v2", {"agentSpawn": [{"command": command}]}),
                ):
                    with self.subTest(mode=mode, command=command):
                        source.write_text(json.dumps(payload), encoding="utf-8")
                        result = subprocess.run(
                            [sys.executable, kiro_v3.__file__, mode, str(source)],
                            capture_output=True, encoding="utf-8",
                        )
                        self.assertEqual(result.returncode, 2)
                        self.assertEqual(result.stdout, "")
                        self.assertIn("sample" if mode == "canonical" else "agentSpawn-0", result.stderr)
                        self.assertIn("command", result.stderr)

    def test_cli_names_the_definition_missing_event(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "input.json"
            source.write_text(json.dumps([
                {"name": "開始", "event": "session_start", "command": "echo start"},
                {"name": "終了", "command": "echo end"},
            ], ensure_ascii=False), encoding="utf-8")
            result = subprocess.run(
                [sys.executable, kiro_v3.__file__, "canonical", str(source)],
                capture_output=True, encoding="utf-8",
            )
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("2 番目の定義 (終了): event", result.stderr)

    def test_cli_invalid_arguments(self) -> None:
        result = subprocess.run(
            [sys.executable, kiro_v3.__file__, "invalid", "input.json"],
            capture_output=True, encoding="utf-8",
        )
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("invalid", result.stderr)


if __name__ == "__main__":
    unittest.main()
