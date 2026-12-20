"""正規イベントのフック定義を Agent Plugins 1.1 の hooks.json へ変換する。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, TypedDict


SCHEMA_URL = "https://agent-plugins.org/schemas/1.1.0/hooks.schema.json"


class EventMapping(TypedDict):
    trigger: str | None
    note: str
    status: str


CANONICAL_EVENTS: dict[str, EventMapping] = {
    "session_start": {
        "trigger": "SessionStart", "note": "セッション開始時に発火する。",
        "status": "公式確認済み",
    },
    "prompt_submit": {
        "trigger": "UserPromptSubmit", "note": "プロンプト送信時に発火する。",
        "status": "公式確認済み",
    },
    "prompt_transformed": {
        "trigger": None, "note": "プロンプト本文を変換するトリガーがありません。",
        "status": "対応なし",
    },
    "pre_tool_use": {
        "trigger": "PreToolUse", "note": "ツール実行前に発火する。",
        "status": "docs/kiro-v3-compat.md の拡張提案にある正規7種以外の候補",
    },
    "tool_success": {
        "trigger": "PostToolUse", "note": "PostToolUse は成否で絞れません。",
        "status": "成功時限定にはハンドラ側の判別が必要",
    },
    "tool_failure": {
        "trigger": "PostToolUse",
        "note": "失敗専用トリガーはなく、PostToolUse は成否で絞れません。ハンドラ側で成否を判別してください。",
        "status": "失敗専用トリガーなし",
    },
    "turn_stop": {
        "trigger": "Stop", "note": "ターン終了時に発火する。",
        "status": "公式確認済み",
    },
    "session_end": {
        "trigger": None, "note": "Agent Plugins 1.1 に SessionEnd はありません。",
        "status": "対応なし",
    },
}


def _handler(name: str, definition: dict[str, Any]) -> dict[str, Any]:
    """実行ファイルと引数を検証し、展開せずに返す。"""
    command = definition.get("command")
    if not isinstance(command, str) or not command:
        raise ValueError(f"{name}: command には空でない文字列が必要です。")
    if "\x00" in command:
        raise ValueError(f"{name}: command に NUL 文字は使用できません。")
    if any(char.isspace() for char in command):
        raise ValueError(f"{name}: 空白を含むコマンドは command と args に分けてください。")
    if "${PLUGIN_ROOT}" in command or "${PLUGIN_DATA}" in command:
        raise ValueError(f"{name}: command では変数を展開できません。展開は args のみです。")
    if any(char in ";&|<>$`()*?#~'\"=,:![]{}" or ord(char) < 32 or ord(char) == 127
           for char in command):
        raise ValueError(f"{name}: command にシェルメタ文字や制御文字は使用できません。")
    if ("\\" in command or ("/" in command and not command.startswith("./"))
            or ".." in command.split("/") or command.endswith(("/", "/.")) or command == "."):
        raise ValueError(f"{name}: command は実行ファイル名か .. を含まない ./ 相対パスが必要です。")
    args = definition.get("args", [])
    if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
        raise ValueError(f"{name}: args には文字列の配列が必要です。")
    if any("\x00" in arg for arg in args):
        raise ValueError(f"{name}: args に NUL 文字は使用できません。")
    return {"command": command, "args": list(args)} if args else {"command": command}


def convert_canonical(
    definitions: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[str]]:
    """正規イベントの定義を変換し、互換上の警告を返す。"""
    if not isinstance(definitions, list):
        raise ValueError("入力には定義の配列が必要です。")
    hooks: dict[str, list[dict[str, Any]]] = {}
    warnings = []
    outcomes: dict[str, str] = {}
    for index, definition in enumerate(definitions):
        if not isinstance(definition, dict):
            raise ValueError(f"定義[{index}] にはオブジェクトが必要です。")
        name = definition.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"定義[{index}]: name には空でない文字列が必要です。")
        event = definition.get("event")
        if not isinstance(event, str) or event not in CANONICAL_EVENTS:
            raise ValueError(f"{name}: 未知の正規イベント: {event}")
        handler = _handler(name, definition)
        enabled = definition.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ValueError(f"{name}: enabled には真偽値が必要です。")

        label = f"{name} ({event})"
        mapping = CANONICAL_EVENTS[event]
        trigger = mapping["trigger"]
        omitted = trigger is None or not enabled
        for key in definition:
            if key in ("name", "event", "command", "args", "enabled"):
                continue
            if key == "matcher":
                if omitted:
                    warnings.append(f"{label}: 定義の省略に伴い matcher も落としました。")
                elif event in ("pre_tool_use", "tool_success", "tool_failure"):
                    warnings.append(f"{label}: matcher を落としたため、対象が全ツールに広がります。")
                else:
                    warnings.append(f"{label}: このイベントでは matcher が意味を持たないため落としました。")
            elif key in ("description", "timeout", "confirm"):
                warnings.append(f"{label}: hooks.json に置き場がないため {key} を落としました。")
            else:
                warnings.append(f"{label}: 未知のキー {key} を落としました。")
        if trigger is None:
            warnings.append(f'{label}: {mapping["note"]}変換を省略しました。')
        if not enabled:
            warnings.append(f"{label}: 無効化された定義を省略しました。")
        if omitted:
            continue
        if event in ("tool_success", "tool_failure"):
            warnings.append(f'{label}: {mapping["note"]}')
            outcomes.setdefault(event, label)
        hooks.setdefault(trigger, []).append(handler)

    if len(outcomes) == 2:
        warnings.append(" と ".join(outcomes.values()) +
                        ": PostToolUse で成否にかかわらず両方のコマンドが毎回実行されます。")
    return {"$schema": SCHEMA_URL, "hooks": hooks}, warnings


def main(argv: list[str] | None = None) -> int:
    """ファイルまたは標準入力を変換して JSON を標準出力へ書く。"""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", nargs="?", default="-", help="入力 JSON ファイル（- は標準入力）")
    args = parser.parse_args(argv)
    try:
        if args.input == "-":
            if hasattr(sys.stdin, "reconfigure"):
                sys.stdin.reconfigure(encoding="utf-8", errors="strict")
            payload = json.load(sys.stdin)
        else:
            with Path(args.input).open(encoding="utf-8") as source:
                payload = json.load(source)
        result, warnings = convert_canonical(payload)
    except (OSError, ValueError) as error:
        parser.error(str(error))

    for warning in warnings:
        print(warning, file=sys.stderr)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
