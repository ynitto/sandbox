#!/usr/bin/env python3
"""ローカルの廃止表を使って GitHub Copilot のモデル指定を監査する。"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import defaultdict, deque
from datetime import date
from pathlib import Path

DEFAULT_DEPRECATIONS = Path(__file__).resolve().parents[1] / "references/model-deprecations.json"

# 引用符内のカンマやコメント記号は区切りとして扱わない。
JSON_STRING = r'"(?:\\.|[^"\\])*"'
QUOTED = JSON_STRING + r"|'(?:''|[^'])*'"
YAML_COMMENT = re.compile(rf"{QUOTED}|(?<!\S)(?P<comment>#.*)")
LIST_VALUE = re.compile(rf"{QUOTED}|[^,\s][^,]*")
FRONTMATTER_KEY = re.compile(r"(\s*)(model|models|model-policy|modelPolicy):\s*(.*)")
BLOCK_SCALAR = re.compile(r"[|>](?:[1-9][+-]?|[+-][1-9]?)?")
JSON_TOKEN = re.compile(rf"(?P<key>{JSON_STRING})\s*:\s*(?P<value>{JSON_STRING})|{JSON_STRING}")
SETTINGS_FALLBACK = re.compile(rf'"model"\s*:\s*(?P<value>{JSON_STRING})')
WORKFLOW_KEY = re.compile(
    r"(?<![\w-])(?P<yaml>COPILOT_MODEL:\s*)"
    r"|(?<![\w-])(?:COPILOT_MODEL=\s*|--model(?:=\s*|\s+))"
)
WORKFLOW_VALUE = re.compile(rf"\$\{{\{{.*?\}}\}}|{QUOTED}|[^\s;&|<>\"']+")


def normalize(model: str) -> str:
    """表示名と ID を完全一致で比較できる形にそろえる。"""
    return re.sub(r"-+", "-", re.sub(r"[\s_]", "-", model.lower()))


def parse_date(value: str) -> date:
    """YYYY-MM-DD 形式の日付を読む。"""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError(f"日付は YYYY-MM-DD 形式で指定してください（{value!r}）")
    return date.fromisoformat(value)


def load_deprecations(path: Path) -> dict[str, tuple[date, str | None]]:
    """廃止表を検証し、正規化したモデル名とエイリアスで索引を作る。"""
    try:
        table = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(table["source"], str) or not isinstance(table["deprecations"], list):
            raise ValueError("source は文字列、deprecations は配列で指定してください")
        parse_date(table["updated"])
        index = {}
        for entry in table["deprecations"]:
            model, aliases = entry["model"], entry["aliases"]
            alternative = entry["alternative"]
            if not isinstance(aliases, list) or any(
                not isinstance(name, str) or not name.strip() for name in [model, *aliases]
            ):
                raise ValueError("model は空でない文字列、aliases は空でない文字列の配列で指定してください")
            if alternative is not None and not isinstance(alternative, str):
                raise ValueError("alternative は文字列または null で指定してください")
            details = parse_date(entry["deprecation_date"]), alternative
            keys = dict.fromkeys(normalize(name) for name in [model, *aliases])
            for key in keys:
                if key in index:
                    raise ValueError(f"正規化したモデル名が重複しています（{key}）")
                index[key] = details
        return index
    except (ValueError, KeyError, TypeError) as error:
        raise ValueError(f"{path}: 廃止表の形式エラー（{error}）") from error


def unquote(value: str) -> str:
    """前後の空白と、対になった引用符を外す。"""
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def yaml_value(line: str) -> str:
    """引用符の外にある YAML の行末コメントを除く。"""
    for match in YAML_COMMENT.finditer(line):
        if match.group("comment") is not None:
            return line[:match.start()].rstrip()
    return line.rstrip()


def frontmatter_pins(content: str) -> tuple[list[tuple[int, str]], int | None]:
    """フロントマターからモデル指定と required の行番号を取得する。"""
    lines = content.splitlines()
    if not lines or lines[0].strip() != "---":
        return [], None

    pins = []
    required_line = None
    in_block_list = False
    block_indent = None
    for number, line in enumerate(lines[1:], start=2):
        if block_indent is not None:
            if not line.strip() or len(line) - len(line.lstrip()) > block_indent:
                continue
            block_indent = None
        if line.strip() == "---":
            return pins, required_line

        line = yaml_value(line)
        if not line.strip():
            continue
        item = re.fullmatch(r"\s*-\s+(.*)", line)
        if in_block_list and item:
            model = unquote(item[1])
            if model:
                pins.append((number, model))
            continue

        in_block_list = False
        field = FRONTMATTER_KEY.fullmatch(line)
        if not field:
            continue
        indent, key, value = field.groups()
        if key in ("model-policy", "modelPolicy"):
            if unquote(value) == "required":
                required_line = number
        elif not value:
            in_block_list = True
        elif BLOCK_SCALAR.fullmatch(value):
            block_indent = len(indent)
        else:
            values = (
                LIST_VALUE.findall(value[1:-1])
                if value.startswith("[") and value.endswith("]")
                else [value]
            )
            for raw_model in values:
                model = unquote(raw_model)
                if model:
                    pins.append((number, model))
    return pins, required_line


def settings_models(value):
    """設定オブジェクトや配列に含まれる文字列のモデル値を返す。"""
    if isinstance(value, dict):
        for key, child in value.items():
            if key == "model" and isinstance(child, str):
                yield child
            else:
                yield from settings_models(child)
    elif isinstance(value, list):
        for child in value:
            yield from settings_models(child)


def settings_pins(content: str) -> list[tuple[int, str]]:
    """JSON のモデル値を読み、キーの位置から行番号を求める。"""
    try:
        settings = json.loads(content)
    except json.JSONDecodeError:
        return [
            (content.count("\n", 0, match.start()) + 1, json.loads(match.group("value")))
            for match in SETTINGS_FALLBACK.finditer(content)
        ]

    # 文字列トークン全体を消費して、文字列中のキーに見える断片を除外する。
    lines_by_model = defaultdict(deque)
    for match in JSON_TOKEN.finditer(content):
        if match.group("key") and json.loads(match.group("key")) == "model":
            model = json.loads(match.group("value"))
            lines_by_model[model].append(content.count("\n", 0, match.start()) + 1)
    pins = []
    for model in settings_models(settings):
        lines = lines_by_model[model]
        pins.append((lines.popleft() if lines else 1, model))
    return pins


def workflow_pins(content: str) -> list[tuple[int, str]]:
    """ワークフローの CLI 引数と環境変数から静的なモデル名を取得する。"""
    pins = []
    for number, line in enumerate(content.splitlines(), start=1):
        line = yaml_value(line)
        position = 0
        while key := WORKFLOW_KEY.search(line, position):
            position = key.end()
            if key.group("yaml"):
                raw_model = line[position:]
                position = len(line)
            else:
                value = WORKFLOW_VALUE.match(line, position)
                if not value:
                    continue
                raw_model = value[0]
                position = value.end()
            model = unquote(raw_model)
            if model and not model.startswith("$") and "${{" not in model:
                pins.append((number, model))
    return pins


def target_files(root: Path):
    """指定のディレクトリ直下にある監査対象をパス順に返す。"""
    targets = {
        "agents": (".agent.md",),
        "copilot": (),
        "prompts": (".prompt.md",),
        "workflows": (".yml", ".yaml"),
    }
    for directory, suffixes in targets.items():
        try:
            paths = sorted((root / ".github" / directory).iterdir())
        except FileNotFoundError:
            continue
        for path in paths:
            if not path.is_file():
                continue
            if path.name.endswith(suffixes) or (directory == "copilot" and path.name == "settings.json"):
                yield path


def audit(root: Path, deprecations: dict, today: date, within_days: int) -> list[dict]:
    """対象ファイルを読み、廃止予定とフォールバック不足を報告する。"""
    if not root.is_dir():
        raise ValueError(f"走査対象ルートがディレクトリではありません（{root}）")

    findings = []
    for path in target_files(root):
        content = path.read_text(encoding="utf-8-sig")
        relative = path.relative_to(root).as_posix()
        required_line = None
        if path.suffix == ".md":
            pins, required_line = frontmatter_pins(content)
        elif path.suffix == ".json":
            pins = settings_pins(content)
        else:
            pins = workflow_pins(content)

        for number, model in pins:
            details = deprecations.get(normalize(model))
            if details and (details[0] - today).days <= within_days:
                findings.append(dict(
                    path=relative, line=number, model=model, reason="deprecated",
                    deprecation_date=details[0].isoformat(), alternative=details[1],
                ))
        if required_line is not None and len({normalize(model) for _, model in pins}) <= 1:
            number, model = pins[0] if pins else (required_line, None)
            findings.append(dict(
                path=relative, line=number, model=model, reason="required_without_fallback",
                deprecation_date=None, alternative=None,
            ))
    return findings


def finding_message(finding: dict) -> str:
    model = finding["model"] or "モデル指定なし"
    if finding["reason"] == "deprecated":
        alternative = finding["alternative"] or "なし"
        reason = f"廃止日 {finding['deprecation_date']}、代替候補 {alternative}"
    else:
        reason = "required でフォールバックなし"
    return f"{model} — {reason}"


def gitlab_code_quality(findings: list[dict]) -> list[dict]:
    counters = defaultdict(int)
    report = []
    for finding in findings:
        path = finding["path"]
        reason = finding["reason"]
        key = (path, reason, normalize(finding["model"] or ""))
        # Line numbers are display locations, not identity. Distinguish repeated
        # occurrences of the same rule and model within a file.
        counters[key] += 1
        identity = json.dumps(["model-pin-audit/v1", *key, counters[key]], ensure_ascii=True)
        report.append({
            "description": finding_message(finding),
            "check_name": f"model-pin-audit.{reason}",
            "fingerprint": hashlib.sha256(identity.encode("ascii")).hexdigest(),
            "severity": "major" if reason == "deprecated" else "minor",
            "location": {"path": path, "lines": {"begin": finding["line"]}},
        })
    return report


class AuditArgumentParser(argparse.ArgumentParser):
    def __init__(self, *, json_errors: bool, **kwargs):
        super().__init__(**kwargs)
        self.json_errors = json_errors

    def error(self, message: str) -> None:
        if self.json_errors:
            print(json.dumps({"error": message, "findings": []}, ensure_ascii=False))
        super().error(message)


def main(argv: list[str] | None = None) -> int:
    """CLI 引数を処理し、監査結果に応じた終了コードを返す。"""
    argv = sys.argv[1:] if argv is None else argv
    option_args = argv[:argv.index("--")] if "--" in argv else argv
    parser = AuditArgumentParser(
        description=__doc__, json_errors=any(arg in ("--j", "--js", "--jso", "--json") for arg in option_args),
    )
    parser.add_argument("root", nargs="?", type=Path, default=Path("."))
    parser.add_argument("--deprecations", type=Path, default=DEFAULT_DEPRECATIONS)
    parser.add_argument("--within-days", type=int, default=30)
    parser.add_argument("--today")
    formats = parser.add_mutually_exclusive_group()
    formats.add_argument("--json", action="store_true")
    formats.add_argument("--gitlab-code-quality", action="store_true", help="GitLab Code Quality 形式で出力")
    try:
        args = parser.parse_args(argv)
    except SystemExit as error:
        return error.code
    try:
        if args.within_days < 0:
            raise ValueError("--within-days は 0 以上で指定してください")
        today = parse_date(args.today) if args.today is not None else date.today()
        findings = audit(args.root, load_deprecations(args.deprecations), today, args.within_days)
        if args.json:
            print(json.dumps({"findings": findings}, ensure_ascii=False))
        elif args.gitlab_code_quality:
            print(json.dumps(gitlab_code_quality(findings), ensure_ascii=True))
        elif not findings:
            print("モデルピン監査: 検出事項なし")
        else:
            for finding in findings:
                print(f"{finding['path']}:{finding['line']} {finding_message(finding)}")
    except (OSError, ValueError) as error:
        if args.json:
            print(json.dumps({"error": str(error), "findings": []}, ensure_ascii=False))
        print(f"モデルピン監査エラー: {error}", file=sys.stderr)
        return 2
    return int(bool(findings))


if __name__ == "__main__":
    sys.exit(main())
