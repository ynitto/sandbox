"""テンプレートから環境に合わせた DAG を生成・検査する。"""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import sys

try:
    import yaml
except ImportError:
    yaml = None


YAML_ERRORS = (yaml.YAMLError,) if yaml is not None else ()

TEMPLATES = Path(__file__).resolve().parent.parent / "templates"
PARAM_NAME = r"[a-z][a-z0-9_]*"
PLACEHOLDER = re.compile(r"\{\{([^\n]*?)\}\}")
CONDITION = re.compile(r"\s+# @if (" + PARAM_NAME + r")\s*$")
ENV_NAME = r"[A-Za-z_][A-Za-z0-9_]*"


class Parser(argparse.ArgumentParser):
    """使い方と引数エラーを日本語で表示する。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, add_help=False, **kwargs)
        self.add_argument("-h", "--help", action="help", help="使い方を表示する")

    def format_help(self):
        return (super().format_help().replace("usage:", "使い方:", 1)
                .replace("positional arguments:", "位置引数:")
                .replace("options:", "オプション:").replace("optional arguments:", "オプション:"))

    def error(self, message):
        self.exit(2, f"引数が正しくありません。{self.prog} --help で使い方を確認してください。\n")


def read_profile(path):
    if path is None:
        return {}
    profile = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(profile, dict):
        raise ValueError("プロファイルは JSON オブジェクトで指定してください。")
    values = profile.get("values", {})
    if not isinstance(values, dict) or any(
        not re.fullmatch(PARAM_NAME, key) or not isinstance(value, (str, int))
        or isinstance(value, bool)
        for key, value in values.items()
    ):
        raise ValueError("values にはパラメータ名と文字列または整数を指定してください。")
    for field in ("paths", "commands", "required_env"):
        names = profile.get(field, [])
        pattern = ENV_NAME if field == "required_env" else PARAM_NAME
        if not isinstance(names, list) or any(
            not isinstance(name, str) or not re.fullmatch(pattern, name) for name in names
        ):
            raise ValueError(f"{field} には名前の配列を指定してください。")
    return profile


def env_names(env):
    """Dagu のマッピング形式と配列形式から変数名を得る。"""
    entries = env if isinstance(env, list) else [env]
    names = set()
    for entry in entries:
        if isinstance(entry, dict):
            names.update(entry)
        elif isinstance(entry, str) and "=" in entry:
            names.add(entry.split("=", 1)[0])
    return names


def block_entries(source, key):
    """PyYAML がないとき、指定されたトップレベルのブロックを読む。"""
    match = re.search(rf"^{key}:[ \t]*([^\n]*)", source, re.MULTILINE)
    if not match:
        return "", []
    lines = []
    for line in source[match.end():].splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line[0].isspace() and not line.startswith("- "):
            break
        lines.append(line)
    return match[1].strip(), lines


def read_dag(source):
    """検査・診断で使うステップと環境変数定義を読む。"""
    if yaml is not None:
        dag = yaml.safe_load(source)
        if not isinstance(dag, dict):
            return None, set()
        return dag.get("steps"), env_names(dag.get("env"))

    # 標準ライブラリだけの場合も同梱テンプレートのブロック形式を検査する。
    try:
        dag = json.loads(source)
    except ValueError:
        pass
    else:
        return (dag.get("steps"), env_names(dag.get("env"))) if isinstance(dag, dict) else (None, set())

    inline, lines = block_entries(source, "steps")
    steps = None
    if lines and (not inline or inline.startswith("#")):
        indent = min(len(line) - len(line.lstrip()) for line in lines)
        steps = []
        for line in lines:
            item = re.match(rf"^ {{{indent}}}-\s+(.*)", line)
            field = re.match(rf"^ {{{indent + 2}}}(name|output):\s*(.*)", line)
            if item:
                steps.append({})
                field = re.match(r"(name|output):\s*(.*)", item[1])
            if field and steps:
                steps[-1][field[1]] = field[2].split(" #", 1)[0].strip(" \"'")

    _, lines = block_entries(source, "env")
    names = set()
    if lines:
        indent = min(len(line) - len(line.lstrip()) for line in lines)
        for line in lines:
            match = re.match(rf"^ {{{indent}}}(?:-\s+)?[\"']?({ENV_NAME})[\"']?\s*[:=]", line)
            if match:
                names.add(match[1])
    return steps, names


def validate(source, *, check_placeholders=True):
    errors = []
    unresolved = sorted({match[0] for match in PLACEHOLDER.finditer(source)}) if check_placeholders else []
    if unresolved:
        errors.append("未解決のプレースホルダ: " + "、".join(unresolved))
    if yaml is None:
        print("注記: PyYAML がないため、YAML の構文検査を省略し、ブロック形式を簡易検査します。", file=sys.stderr)
    try:
        steps, defined = read_dag(source)
    except YAML_ERRORS as exc:
        mark = getattr(exc, "problem_mark", None)
        location = f"（{mark.line + 1} 行目、{mark.column + 1} 列目）" if mark else ""
        errors.append(f"YAML の構文が正しくありません{location}。")
    else:
        outputs = set()
        if not isinstance(steps, list) or not steps:
            errors.append("steps に少なくとも 1 件のステップを指定してください。")
        else:
            for index, step in enumerate(steps, 1):
                name = step.get("name") if isinstance(step, dict) else None
                if not isinstance(name, str) or not name.strip():
                    errors.append(f"steps の {index} 件目に name がありません。")
                output = step.get("output") if isinstance(step, dict) else None
                if isinstance(output, str):
                    outputs.add(output)
        referenced = set(re.findall(r"\$\{(" + ENV_NAME + r")(?:\.[^}\n]+)?\}", source))
        for name in sorted(referenced - outputs - defined - os.environ.keys()):
            print(f"警告: 環境変数 {name} の参照が未定義です。dotenv で設定する場合は実行環境を確認してください。", file=sys.stderr)

    for error in errors:
        print(f"エラー: {error}", file=sys.stderr)
    return int(bool(errors))


def render(template, profile, overrides):
    params = template["params"]
    profile_values = profile.get("values", {})
    values = {}
    for name, spec in params.items():
        value = overrides.get(name, "")
        if value == "":
            value = profile_values.get(name, "")
        if value == "":
            value = spec.get("default", "")
        values[name] = value
    missing = [name for name, spec in params.items() if spec.get("required") and values[name] == ""]
    if missing:
        raise ValueError("必須パラメータが不足しています: " + "、".join(missing))

    encoded = {name: json.dumps(str(value), ensure_ascii=False) for name, value in values.items()}
    if "timeout_sec" in values:
        timeout = str(values["timeout_sec"])
        if not re.fullmatch(r"[1-9][0-9]*", timeout):
            raise ValueError("timeout_sec には正の整数を指定してください。")
        encoded["timeout_sec"] = timeout

    unresolved = set()

    def substitute(match):
        if match[1] in encoded:
            return encoded[match[1]]
        unresolved.add(match[0])
        return match[0]

    lines = []
    for line in (TEMPLATES / template["file"]).read_text(encoding="utf-8").splitlines():
        condition = CONDITION.search(line)
        if condition:
            name = condition[1]
            if name not in values:
                raise ValueError(f"@if が未知のパラメータ {name} を参照しています。")
            if values[name] == "":
                continue
            line = line[:condition.start()]
        lines.append(PLACEHOLDER.sub(substitute, line))
    if unresolved:
        raise ValueError("未解決のプレースホルダ: " + "、".join(sorted(unresolved)))
    return "\n".join(lines) + "\n"


def doctor(profile, template):
    values = profile.get("values", {})
    checks = []
    for name in profile.get("paths", []):
        value = str(values.get(name, ""))
        checks.append((f"パス {name}", bool(value and Path(value).exists())))
    for name in profile.get("commands", []):
        value = str(values.get(name, ""))
        checks.append((f"コマンド {name}", bool(value and (shutil.which(value) or Path(value).is_file()))))
    env = set(profile.get("required_env", [])) | set(template.get("env", []))
    checks.extend((f"環境変数 {name}", bool(os.environ.get(name))) for name in sorted(env))
    for label, ok in checks:
        print(f"{'OK' if ok else 'NG'} {label}")
    if not checks:
        print("検査項目はありません。")
    return int(any(not ok for _, ok in checks))


def main(argv=None):
    manifest = json.loads((TEMPLATES / "manifest.json").read_text(encoding="utf-8"))
    templates = {item["id"]: item for item in manifest["templates"]}
    parser = Parser(description=__doc__)
    commands = parser.add_subparsers(dest="operation", required=True, title="サブコマンド")
    commands.add_parser("list", help="テンプレートを一覧表示する")
    build = commands.add_parser("build", help="DAG を生成して検査する")
    build.add_argument("--template", choices=templates, required=True, help="テンプレート ID")
    build.add_argument("--profile", type=Path, help="プロファイルのパス")
    build.add_argument("--param", action="append", default=[], metavar="名前=値", help="パラメータを上書きする")
    build.add_argument("-o", type=Path, required=True, metavar="出力先", help="生成した DAG の出力先")
    check = commands.add_parser("validate", help="既存 DAG を検査する")
    check.add_argument("dag", type=Path, help="検査する DAG のパス")
    health = commands.add_parser("doctor", help="実行環境を検査する")
    health.add_argument("--profile", type=Path, help="プロファイルのパス")
    health.add_argument("--template", choices=templates, help="テンプレート ID")
    args = parser.parse_args(argv)

    try:
        if args.operation == "list":
            for name, template in templates.items():
                required = "、".join(key for key, spec in template["params"].items() if spec.get("required"))
                print(f"{name} — {template['summary']}（必須: {required or 'なし'}）")
            return 0
        if args.operation == "validate":
            status = validate(args.dag.read_text(encoding="utf-8"))
            if not status:
                print("DAG の検査を通過しました。")
            return status
        template = templates.get(args.template, {})
        profile = read_profile(args.profile)
        if args.operation == "doctor":
            if args.profile is None and args.template is None:
                print("エラー: プロファイルかテンプレートを指定してください。", file=sys.stderr)
                return 2
            return doctor(profile, template)
        overrides = {}
        for item in args.param:
            name, separator, value = item.partition("=")
            if not separator or name not in template["params"]:
                build.error("パラメータが正しくありません。")
            overrides[name] = value
        source = render(template, profile, overrides)
        if validate(source, check_placeholders=False):
            return 1
        args.o.write_text(source, encoding="utf-8", newline="\n")
        print(f"DAG を書き出しました: {args.o}")
        return 0
    except (ValueError, OSError) as exc:
        if isinstance(exc, json.JSONDecodeError):
            message = f"プロファイルの JSON が正しくありません（{exc.lineno} 行目、{exc.colno} 列目）。"
        elif isinstance(exc, UnicodeError):
            message = "ファイルを UTF-8 として読み書きできません。"
        elif isinstance(exc, OSError):
            message = f"ファイルを読み書きできません: {exc.filename}"
        else:
            message = str(exc)
        print(f"エラー: {message}", file=sys.stderr)
        return 2 if isinstance(exc, (OSError, UnicodeError)) and args.operation == "validate" else 1


if __name__ == "__main__":
    sys.exit(main())
