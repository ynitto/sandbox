"""Dagu の失敗ログを分類し、修正案を出す。"""

import json
from pathlib import Path
import re
import sys

from build_dag import ENV_NAME, Parser, YAML_ERRORS, read_dag, yaml


ENV_PATTERNS = [
    re.compile(r"KeyError:\s*['\"]([A-Z][A-Z0-9_]*)['\"]"),
    re.compile(r"environment variable\s+['\"]?(" + ENV_NAME + r")['\"]?\s+is not set", re.I),
    re.compile(r"\b(" + ENV_NAME + r"):\s*parameter not set", re.I),
]
EXIT_CODE = re.compile(r"(?:\bexit(?:ed\s+with)?\s+(?:code|status)|終了コード)\s*[:：=]?\s*(\d+)\b", re.I)
QUOTED_PATH = re.compile(r"""['"]([^'"]+)['"]""")
BARE_PATH = re.compile(r"""(?<!\w)((?:[A-Za-z]:[\\/]|[~.]?[/\\]|[\w.-]+[/\\])[^\s'":;,]+)""")
COMMAND_NOT_FOUND = r"command not found|コマンドが見つかりません"
COMMAND = re.compile(rf"(?:^|:\s+|\s)([^\s:]+)[:：]\s*(?:{COMMAND_NOT_FOUND})", re.I)
MISSING_BASENAME = re.compile(
    r":\s+([\w.-]+):\s*(?:No such file or directory|そのようなファイルやディレクトリはありません)",
    re.I,
)
SUGGESTIONS = {
    "command_not_found": "command のパスをプロファイルで実行環境に合わせ、インストール先を確認する。",
    "path_not_found": "該当するパスの値をプロファイルで実行環境に合わせる。",
    "permission_denied": "実行権限、所有者、実行アカウントを確認する。",
    "timeout": "該当ステップの timeout_sec を延長するか、処理を分割する。",
    "retryable_transient": "retry_policy（exit_code: [3]）を確認する。再試行で回復する一時的な失敗なので、DAG の変更は原則不要。",
    "unknown": "ログ全文と DAG を確認する。",
}


def path_in(line):
    for match in QUOTED_PATH.finditer(line):
        value = match[1]
        if re.search(r"[/\\]|\.[\w-]+$", value):
            return value
    match = BARE_PATH.search(line)
    return match[1] if match else None


def clues(line):
    for pattern in ENV_PATTERNS:
        for match in pattern.finditer(line):
            yield "env_missing", match[1]
    codes = set(EXIT_CODE.findall(line))
    if re.search(COMMAND_NOT_FOUND, line, re.I) or "127" in codes:
        command = COMMAND.search(line)
        yield "command_not_found", command[1].strip("'\"") if command else None
    japanese_path_error = "そのようなファイルやディレクトリはありません" in line
    if japanese_path_error or re.search(r"No such file or directory|FileNotFoundError", line, re.I):
        basename = MISSING_BASENAME.search(line)
        path = basename[1] if basename else path_in(line)
        if path or japanese_path_error or "filenotfounderror" in line.lower():
            yield "path_not_found", path
    if "126" in codes or re.search(r"Permission denied|Operation not permitted", line, re.I):
        yield "permission_denied", path_in(line)
    if re.search(r"\b(?:timed out|timeout|deadline exceeded)\b", line, re.I):
        yield "timeout", None
    if "3" in codes:
        yield "retryable_transient", None


def evidence(line):
    line = line.strip()
    return line if len(line) <= 240 else line[:239] + "…"


def diagnose(log, step_names, defined_env):
    step_patterns = [
        (name, re.compile(rf"(?<![\w.-]){re.escape(name)}(?![\w.-])"))
        for name in sorted(step_names, key=lambda name: (-len(name), name))
    ]
    findings = {}
    for line in log.splitlines():
        for category, detail in clues(line):
            key = (category, detail)
            step = next((name for name, pattern in step_patterns if pattern.search(line)), None)
            if key in findings and (findings[key]["step"] or not step):
                continue
            if category == "env_missing":
                suggestion = (
                    "DAG の env に定義済み。dotenv 側の定義と読み込みを確認する。"
                    if detail in defined_env else
                    "DAG の env に環境変数への参照を追加するか、dotenv ファイルに定義する。"
                )
                suggestion += "プロファイルの required_env にも変数名を追加する。"
            else:
                suggestion = SUGGESTIONS[category]
            findings[key] = dict(category=category, detail=detail, evidence=evidence(line),
                                 step=step, suggestion=suggestion)
    if not findings:
        first_line = next((line for line in log.splitlines() if line.strip()), "")
        return [dict(category="unknown", detail=None, evidence=evidence(first_line),
                     step=None, suggestion=SUGGESTIONS["unknown"])]
    priority = ["env_missing", *SUGGESTIONS]
    return sorted(findings.values(), key=lambda finding: priority.index(finding["category"]))


def main(argv=None):
    parser = Parser(description=__doc__)
    parser.add_argument("log", type=Path, nargs="?", metavar="ログファイル", help="省略時は標準入力から読む")
    parser.add_argument("--dag", type=Path, metavar="DAG", help="ステップ名と環境変数の定義を読む DAG")
    parser.add_argument("--json", action="store_true", help="JSON で出力する")
    args = parser.parse_args(argv)
    if args.dag and yaml is None:
        print("注記: PyYAML が無いため DAG の解析は簡易パースであり、壊れた YAML を検出できないことがあります。",
              file=sys.stderr)
    try:
        log = args.log.read_text(encoding="utf-8") if args.log else sys.stdin.read()
        steps, defined_env = read_dag(args.dag.read_text(encoding="utf-8")) if args.dag else ([], set())
    except (OSError, UnicodeError):
        print("エラー: ログまたは DAG を読み込めません。", file=sys.stderr)
        return 2
    except YAML_ERRORS:
        print("エラー: DAG の YAML の構文が正しくありません。", file=sys.stderr)
        return 2

    names = {step["name"] for step in steps if isinstance(step, dict)
             and isinstance(step.get("name"), str) and step["name"].strip()} if isinstance(steps, list) else set()
    findings = diagnose(log, names, defined_env)
    if args.json:
        print(json.dumps({"findings": findings}, ensure_ascii=False, indent=2))
    else:
        for finding in findings:
            detail = f"（{finding['detail']}）" if finding["detail"] else ""
            step = f"［ステップ: {finding['step']}］" if finding["step"] else ""
            print(f"{finding['category']}{detail}{step}")
            print(f"  根拠: {finding['evidence'] or '該当するログ行なし'}")
            print(f"  修正案: {finding['suggestion']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
