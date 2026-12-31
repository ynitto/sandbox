"""フック定義を Kiro CLI V3 の standalone 形式へ変換する。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Literal, TypedDict


class EventMapping(TypedDict):
    trigger: str | None
    note: str
    status: str


CANONICAL_EVENTS: dict[str, EventMapping] = {
    "session_start": {
        "trigger": "SessionStart", "note": "stdin の公式例では agentSpawn。",
        "status": "トリガーは公式確認済み、stdin のイベント名は実機未確認",
    },
    "prompt_submit": {
        "trigger": "UserPromptSubmit", "note": "プロンプトは USER_PROMPT で取得する。",
        "status": "非ゼロ終了によるブロックは公式記述あり、CLI のブロックと stdout は実機未確認",
    },
    "prompt_transformed": {
        "trigger": None, "note": "プロンプト本文を変換するトリガーは対応なし。",
        "status": "公式一覧で対応なし",
    },
    "tool_success": {
        "trigger": "PostToolUse",
        "note": "実行後に発火し、成功時だけには限定されない。成否を絞る変換にはならない。"
                "CLI 3.10.3+ の V3 session では成功後の所見をモデルへ返せ、次ステップで読まれる。"
                "実行済みの呼び出しは取り消せない。stdin での成否判別は未確認。",
        "status": "CLI 3.10.3+ の成功後所見返却は公式確認済み。stdin での成否判別と実機での所見の届き方は未確認",
    },
    "tool_failure": {
        "trigger": "PostToolUse",
        "note": "失敗専用トリガーがなく、stdin での成否判別は未確認。失敗時に所見が届くかは未確認。",
        "status": "stdin での成否判別は未確認。失敗時に所見が届くかは未確認",
    },
    "turn_stop": {
        "trigger": "Stop", "note": "ターン完了時に発火する。",
        "status": "block による継続の上限と再発火条件は未確認",
    },
    "session_end": {
        "trigger": "SessionEnd", "note": "V3 のみ。出力はエージェントに渡らず保存もされない。",
        "status": "公式確認済み",
    },
}

_LEGACY_TRIGGERS = {
    "agentSpawn": "SessionStart",
    "userPromptSubmit": "UserPromptSubmit",
    "preToolUse": "PreToolUse",
    "postToolUse": "PostToolUse",
    "stop": "Stop",
}
_LEGACY_MATCHERS = {"fs_read": "read", "execute_cmd": "shell"}


def _command_hook(name: str, trigger: str, definition: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(name, str) or not name.strip():
        raise ValueError("name には空でない文字列が必要です。")
    command = definition.get("command") if isinstance(definition, dict) else None
    if not isinstance(command, str) or not command.strip():
        raise ValueError(f"{name}: command には空でない文字列が必要です。")
    if "\x00" in command:
        raise ValueError(f"{name}: command に NUL 文字は使用できません。")
    if "confirm" in definition and trigger != "Stop":
        raise ValueError(f"{name}: confirm は Stop 専用です。")
    hook = {
        "name": name,
        "trigger": trigger,
        "action": {"type": "command", "command": command},
    }
    for key in ("description", "matcher", "timeout", "enabled", "confirm"):
        if key in definition:
            hook[key] = definition[key]
    return hook


def convert_canonical(
    definitions: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[str]]:
    """正規イベントの定義を変換し、互換上の警告を返す。"""
    if not isinstance(definitions, list):
        raise ValueError("canonical の入力には定義の配列が必要です。")
    seen: dict[str, int] = {}
    for position, definition in enumerate(definitions, start=1):
        label = f"{position} 番目の定義"
        if not isinstance(definition, dict):
            raise ValueError(f"{label}: オブジェクトが必要です。")
        name = definition.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"{label}: name には空でない文字列が必要です。")
        if not isinstance(definition.get("event"), str):
            raise ValueError(f"{label} ({name}): event には文字列が必要です。")
        if name in seen:
            raise ValueError(
                f"{label} ({name}): name が {seen[name]} 番目の定義と重複しています。Kiro では区別できません。"
            )
        seen[name] = position
    hooks = []
    warnings = []
    events = [d["event"] for d in definitions]
    if "tool_success" in events and "tool_failure" in events:
        warnings.append("tool_success と tool_failure の両方があります。どちらも PostToolUse になるため、"
                        "成否にかかわらず両方のコマンドが毎回実行されます。"
                        "CLI 3.10.3+ の成功後所見返却は失敗時には広げていません。失敗時に所見が届くかは未確認です。")
    for definition in definitions:
        event = definition["event"]
        if event not in CANONICAL_EVENTS:
            raise ValueError(f"未知の正規イベント: {event}")
        mapping = CANONICAL_EVENTS[event]
        trigger = mapping["trigger"]
        if trigger is None or event in ("tool_success", "tool_failure"):
            warnings.append(f'{definition["name"]} ({event}): {mapping["note"]}')
        if trigger is not None:
            hooks.append(_command_hook(definition["name"], trigger, definition))
    return {"version": "v1", "hooks": hooks}, warnings


def convert_legacy_v2(
    hooks_object: dict[str, list[dict[str, Any]]],
) -> tuple[dict[str, Any], list[str]]:
    """CLI 2.x の hooks オブジェクトを変換する。"""
    if not isinstance(hooks_object, dict):
        raise ValueError("legacy-v2 の入力には hooks オブジェクトが必要です。")
    hooks = []
    warnings = []
    for legacy_trigger, definitions in hooks_object.items():
        trigger = _LEGACY_TRIGGERS.get(legacy_trigger)
        if trigger is None:
            warnings.append(f"{legacy_trigger}: 未知の v2 トリガーのため変換を省略しました。")
            continue
        if not isinstance(definitions, list):
            raise ValueError(f"{legacy_trigger}: 定義の配列が必要です。")
        for index, definition in enumerate(definitions):
            name = f"{legacy_trigger}-{index}"
            hook = _command_hook(name, trigger, definition)
            matcher = hook.get("matcher")
            if matcher in _LEGACY_MATCHERS:
                group = _LEGACY_MATCHERS[matcher]
                hook["matcher"] = group
                warnings.append(
                    f"{name}: matcher を {matcher} → {group} に変換しました。旧名より広く当たる場合があります。"
                )
            hooks.append(hook)
    return {"version": "v1", "hooks": hooks}, warnings


def post_tool_use_findings(additional_context: str) -> dict[str, Any]:
    """PostToolUse の所見をモデルへ返す応答を生成する。

    形式は既存ドキュメントが公式例として引いている
    ``hookSpecificOutput`` の ``hookEventName: "PostToolUse"`` と
    ``additionalContext``。``decision: "block"`` と ``reason`` も公式例にあるが、
    公式 changelog は実行済みの呼び出しを取り消せず、所見は次ステップで読まれると
    書くため、遮断に読める block ではなく文脈追加の形を選んだ。
    CLI 3.10.3 実機での届き方は未確認。
    """
    if not isinstance(additional_context, str) or additional_context == "":
        raise ValueError("additionalContext には空でない文字列が必要です。")
    return {
        "hookSpecificOutput": {
            "hookEventName": "PostToolUse",
            "additionalContext": additional_context,
        }
    }


def permission_decision(behavior: str, message: str | None = None) -> dict[str, Any]:
    """PermissionRequest の応答を生成する。"""
    if behavior not in ("allow", "deny"):
        raise ValueError("behavior は allow または deny が必要です。")
    decision = {"behavior": behavior}
    if behavior == "deny":
        if not isinstance(message, str) or not message.strip():
            raise ValueError("deny には空でない message が必要です。")
        decision["message"] = message
    return {"hookSpecificOutput": {"decision": decision}}


def parse_permission_decision(payload: object) -> Literal["allow", "deny"] | None:
    """デコード済みの公式応答形式から判断を読む。"""
    if not isinstance(payload, dict):
        return None
    output = payload.get("hookSpecificOutput")
    if not isinstance(output, dict):
        return None
    decision = output.get("decision")
    if decision == {"behavior": "allow"}:
        return "allow"
    if isinstance(decision, dict) and decision.get("behavior") == "deny":
        message = decision.get("message")
        if decision.keys() == {"behavior", "message"} and isinstance(message, str) and message.strip():
            return "deny"
    return None


def main(argv: list[str] | None = None) -> int:
    """入力ファイルを変換して JSON を標準出力へ書く。"""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("canonical", "legacy-v2"))
    parser.add_argument("input", type=Path, help="入力 JSON ファイル")
    args = parser.parse_args(argv)
    converter = convert_canonical if args.mode == "canonical" else convert_legacy_v2
    try:
        with args.input.open(encoding="utf-8") as source:
            payload = json.load(source)
        standalone, warnings = converter(payload)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))

    for warning in warnings:
        print(warning, file=sys.stderr)
    print(json.dumps(standalone, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
