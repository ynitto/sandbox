"""ステートマシンの検査（check）を goalie が実行してよいかの照合と、実行（Luna 向けの段階 2 の残り）。

2026-12-26 にくもじろう・もふおと合意した形:
- 実行できるコマンドの上限はハブの policy（受け箱の check-policy.json）。人の承認はハブの承認台帳
  （受け箱の check-approvals.json。ウィザードの「検査の承認」でだけ書く）。業務係の routine の ready とは別。
- 実効権限 = 人が承認した範囲 ∩ 最新の policy。承認には、定義と参照ファイルの版、検査の実体（実行ファイル・
  作業フォルダの中のスクリプト）の版、argv、作業先、timeout、policy の規則のハッシュを固定する。
- policy の規則のハッシュは実効的な実行条件だけ（規則 ID・argv・振り先・timeout・読み取り専用の明示・
  path_args・executor の宣言・規則の順番・goalie の共通の制約の版）。説明文と JSON のキー順は含めない。argv の順番は並べ替えない。
  ハッシュが承認時と同じ規則だけ承認を保つ。違えば確認待ち（再承認）。
- deny（policy の禁止）は承認のハッシュとは別に、実行の直前に毎回評価する。
- 検査は読み取り専用と明示した規則だけ。実行の直前にも実行ファイルとスクリプトの実体とハッシュを照合する。
  シェルは通さず、環境変数は最小、標準入力は渡さず、出力は上限で切る。
- 読み取り専用は宣言だけにしない: 検査は作業フォルダの写し（一時フォルダ、リンクは写さない）で動かし、HOME・
  TEMP などの書き込み先も一時フォルダに向ける。写せない（大きすぎる・読めない）なら検査未実施で確認待ち。
- 引数は型と範囲を明示する: パスの引数は規則の path_args（argv の位置）に書いたものだけ受け、作業フォルダの中の
  リンクを通らない相対パスに限る。宣言の無い引数がパスに見えたら（`--input=/x` の値も含む）受けない。
- 起動できない・時間切れは「検査未実施」。通過にしない。
- 作業先はデータだけ（2026-12-27 くもじろう・もふお）: 汎用の実行器（python など）の検査は、スクリプトを
  作業先の専用のフォルダ（直下は不可）に置き、承認のときにそのフォルダ一式をハブ（受け箱の check-bundles/）へ
  写して版を固定する。実行はハブの写しから（作業先の helper などは読まない）。作業先の同じフォルダが承認時と
  違っても止める。作業先のコードを動かす実行器（make・npm・pytest など）と、スクリプトの前の
  オプション（-m・-c など）は規則・承認として受けない（確認待ち）。
- 実行器は名前の綴りでなく系統で分ける（2026-12-27 くもじろう・もふお）: 呼んだ名前と実体（PATH で探して
  リンクを辿った先）の両方を、版の付いた名前（python3.12・node20・php8.2・pip3 など）も含めて系統にそろえて
  分類する。どちらかが作業先のコードを動かす実行器なら受けない。どちらかが汎用の実行器なら汎用として扱う
  （mycheck → python3.12 のような別名も汎用）。どちらでもない実行器は、規則に `"executor": "dedicated"`（検査
  専用の実行ファイル）の宣言があるときだけ受ける。専用でも argv の 2 番目がコードのファイル（.py・.js など）なら、
  汎用の実行器と同じく専用のフォルダ一式をハブに固定する。deny の先頭は名前・系統・実体のどれかが同じなら当たる。
- 実行の直前の照合は写しの後にもう一度: 作業フォルダとハブの写しを一時フォルダへ写したあと、承認台帳と同じ
  排他の中で最新の承認・policy・deny・実行ファイル・固定した写しを照合し直し、違えば検査未実施にする。

不変条件（長期方針）: goalie は LLM が書き込める場所のファイルを実行しない。制限の対象は goalie が
実行時に LLM の書けるファイルを実行する経路だけであり、コーディング作業自体は制限しない。既定は厳格で、
例外は対象を名指しした明示登録（期限・理由・版と共有/非共有の区分の固定。execution_exceptions）だけ。
全体を緩めるスイッチ（全部許可）は作らない。例外もこの承認台帳に入り、policy ∩ deny の再評価を通る
（二重の許可経路は作らない）。例外の承認は、取り消しの印が無く、policy に "exceptions_enabled": true が
あるときだけ通る（承認台帳と policy を LLM が書けない環境が前提）。

標準ライブラリだけで動く。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

POLICY_NAME = "check-policy.json"
APPROVALS_NAME = "check-approvals.json"
SCHEMA = 1
# goalie の共通の制約の版。中身を変えたら上げる（規則のハッシュに入るので、既存の承認は確認待ちに戻る）。
CONSTRAINTS = ("v4: no-shell, env=minimal, stdin=none, declared-path-args-inside-workdir, no-links, "
               "output<=6000, run-in-workdir-copy, interpreter-script-from-hub-bundle, recheck-after-copy, "
               "executor-family-by-name-and-resolved-entity, unknown-executor-needs-dedicated-declaration, "
               "dedicated-code-arg-from-hub-bundle")
BUNDLES_DIR = "check-bundles"
LOCK_NAME = "check-gate.lock"
BUNDLE_MAX_FILES = 2000
BUNDLE_MAX_BYTES = 50 * 1024 * 1024
BUNDLE_SKIP = {"__pycache__"}
COPY_MAX_FILES = 20000
COPY_MAX_BYTES = 500 * 1024 * 1024
OUTPUT_LIMIT = 6000
MAX_TIMEOUT_SEC = 1800
# 実行器の系統（版の付いた名前・別名は _family でそろえてから引く）。
# 汎用の実行器（インタプリタ・起動器）: 名前だけで許すと何でも実行できる。スクリプトは専用のフォルダごとハブに固定する。
GENERIC = {"python", "pypy", "node", "deno", "bun", "bash", "sh", "zsh", "dash", "ksh", "csh", "tcsh", "fish",
           "busybox", "cmd", "powershell", "pwsh", "wscript", "cscript", "mshta", "osascript", "ruby", "perl", "php",
           "lua", "luajit", "tclsh", "wish", "rscript", "julia", "java", "groovy", "kotlin", "scala", "dotnet",
           "awk", "gawk", "mawk", "nawk", "env", "npx", "uv", "uvx", "pipx", "nice", "nohup", "timeout", "xargs",
           "sudo", "doas", "runas", "stdbuf", "setsid", "taskset", "ionice", "chrt", "time", "watch"}
# 作業先のコード（Makefile・package.json・テストなど）を動かす実行器。依存一式を固定できないので受けない。
RUNNERS = {"make", "npm", "yarn", "pnpm", "corepack", "pytest", "tox", "nox", "cargo", "go", "gradle", "mvn", "rake",
           "bundle", "just", "task", "invoke", "poetry", "pipenv", "pdm", "rye", "hatch", "msbuild", "ant", "ctest",
           "cmake", "ninja", "meson", "scons", "bazel", "sbt", "mix", "composer", "phpunit", "jest", "vitest",
           "mocha", "rspec", "pip", "conda"}
# 系統へそろえる別名（版の数字を落とした後にも引く）。
FAMILY_ALIASES = {"py": "python", "pythonw": "python", "nodejs": "node", "py.test": "pytest", "gmake": "make",
                  "nmake": "make", "bmake": "make", "gradlew": "gradle", "mvnw": "mvn", "bundler": "bundle",
                  "bazelisk": "bazel", "powershell_ise": "powershell", "mamba": "conda", "micromamba": "conda"}
# 検査専用の実行ファイルでも、argv の 2 番目がこれらのファイルならコードとして専用のフォルダごとハブに固定する。
CODE_SUFFIXES = (".py", ".pyw", ".js", ".mjs", ".cjs", ".ts", ".rb", ".pl", ".php", ".sh", ".ps1", ".psm1", ".bat",
                 ".cmd", ".lua", ".r", ".jl", ".jar", ".vbs", ".groovy", ".kt", ".kts", ".scala", ".awk", ".tcl",
                 ".exe", ".com", ".dll")
DEDICATED = "dedicated"
ENV_KEEP = ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "HOME", "USERPROFILE",
            "LANG", "LC_ALL")


class GateError(Exception):
    """検査を実行してよいと言えない（確認待ちの理由）。code はブロック台帳の集約に使う理由コード。"""

    def __init__(self, message: str, code: str = "blocked"):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------- 人が書いた設定の argv（検査以外の実行経路）
def _inside(path: Path, folder: Path) -> bool:
    """path（リンクは辿った先も）が folder の中か。folder もリンクを辿って比べる。"""
    try:
        base = folder.resolve()
    except (OSError, RuntimeError):
        return True   # 確かめられないなら中とみなす（fail-closed）
    candidates = [Path(os.path.abspath(path))]
    try:
        candidates.append(path.resolve())
    except (OSError, RuntimeError):
        return True
    return any(c == base or base in c.parents for c in candidates)


def _arg_path(arg: str, cwd: Path) -> Path:
    """引数をファイルのパスとして読んだとき、cwd を起点にした場所（~ は展開する）。"""
    value = os.path.expanduser(arg)
    return Path(value) if os.path.isabs(value) else cwd / value


def configured_argv_problem(argv, workdir: "Path | None", cwd: "Path | None" = None,
                            extra_workdirs=()) -> str:
    """人が書いた設定（policy.json の done_check・commands[].run、targets.json の steps.check・Kiro の command）
    の argv を、LLM が書き込める作業フォルダ workdir の近くで実行してよいか。実行しない理由（空なら実行してよい）。

    不変条件「goalie は LLM が書き込める場所のファイルを実行しない」を検査（check）以外の経路にも当てる。
    遮断するもの:
    - argv が空・文字列でない・NUL を含む
    - argv[0] が作業フォルダの中のファイル（相対パス・絶対パス・リンクの実体のどれでも）、または相対パス
    - 作業先のコードを動かす実行器（make・npm・pytest など。呼んだ名前と PATH で探した実体の両方で分ける）
    - 汎用の実行器（python・node など）で、スクリプトの引数が無い・オプションで始まる（-c・-m など）・
      スクリプトが作業フォルダの中か相対パス
    - 専用・不明の実行ファイルでも、2 番目の引数が作業フォルダの中（か相対パス）のコードのファイル（CODE_SUFFIXES）
    許すもの: 作業フォルダの外のスクリプトを指す汎用の実行器、PATH 上の専用の実行ファイルなど。設定ファイル
    （policy.json・targets.json）は LLM が書けない（フックの PROTECTED・受け箱）ので、そこに書かれた作業フォルダの
    外の実行ファイルは「設定を書いた人の登録」として扱う。検査と違い承認台帳・ハブの写しは持たないので、例外登録の
    経路も作らない。止まったら、スクリプトを作業フォルダの外に置くか、専用の実行ファイルに直すのが解消法。

    extra_workdirs は workdir 以外の LLM が書ける場所（登録した全ての振り先・ハブ・受け箱など）。
    そこにあるファイルを指す argv も同じく止める（作業先 A の検査が作業先 B のスクリプトを実行しない）。
    workdir が None（作業フォルダが決まらない経路）でも、相対パスと実行器の形は判定する。cwd は相対パスを読む起点
    （既定は workdir）。理由の文には argv と実行器の名前だけを入れる（作業の題名などは入れない）。
    """
    if not (isinstance(argv, (list, tuple)) and argv and isinstance(argv[0], str) and argv[0].strip()
            and all(isinstance(a, str) and "\x00" not in a for a in argv)):
        return "コマンドは先頭が空でない文字列の配列にします（NUL は使えません）"
    argv = list(argv)
    base = cwd if cwd is not None else workdir
    folders = [f for f in (workdir, *extra_workdirs) if f is not None]
    head = argv[0]
    has_sep = "/" in head or "\\" in head
    if has_sep:
        expanded = os.path.expanduser(head)
        if not os.path.isabs(expanded) and not re.match(r"^[A-Za-z]:", expanded):
            return f"実行ファイル {head} が相対パスです（作業フォルダのファイルを実行しません。PATH 上の名前か作業フォルダの外の絶対パスにします）"
        exe: "Path | None" = Path(expanded)
    else:
        if base is not None and workdir is not None:
            # Windows は名前だけの実行ファイルを起動先のフォルダからも探す（.exe などを補う）ので、その候補も見る
            # PATH の相対の項目（"." など）は起動先のフォルダを起点に探されるので、それも見る
            relative = [entry for entry in os.environ.get("PATH", "").split(os.pathsep)
                        if not entry or not os.path.isabs(entry)]
            for folder in {"", *relative}:
                for name in (head, *(head + ext for ext in (".exe", ".com", ".bat", ".cmd"))):
                    local = base / folder / name
                    try:
                        present = local.exists() or local.is_symlink()
                    except (OSError, ValueError):
                        present = True   # 確かめられないならあるとみなす（fail-closed）
                    if present and any(_inside(local, f) for f in folders):
                        return f"実行ファイル {head} が作業フォルダの中にあります（作業フォルダのファイルは実行しません）"
        exe = _real(head)
    if exe is not None and any(_inside(exe, f) for f in folders):
        return f"実行ファイル {head} が作業フォルダの中にあります（作業フォルダのファイルは実行しません）"
    real = None
    if exe is not None:
        try:
            real = exe.resolve()
        except (OSError, RuntimeError):
            real = exe
    kind = classify(head, real)
    if kind == "runner":
        return f"{head} は作業先のコード（Makefile・package.json・テストなど）を動かす実行器なので実行しません"

    def script_problem(arg: str, what: str) -> str:
        value = os.path.expanduser(arg)
        if not os.path.isabs(value) and not re.match(r"^[A-Za-z]:", value):
            return f"{what} {arg} が相対パスです（作業フォルダのファイルは実行しません。作業フォルダの外の絶対パスにします）"
        if folders and any(_inside(_arg_path(arg, base or folders[0]), f) for f in folders):
            return f"{what} {arg} が作業フォルダの中にあります（作業フォルダのファイルは実行しません）"
        return ""

    if kind == "generic":
        if len(argv) < 2:
            return f"汎用の実行器 {head} を名前だけでは実行しません（作業フォルダの外のスクリプトを 2 番目に書きます）"
        if argv[1].startswith("-"):
            return (f"汎用の実行器 {head} のスクリプトの前のオプション（{argv[1]}）は受けません"
                    "（作業フォルダの外のスクリプトを 2 番目に書きます）")
        problem = script_problem(argv[1], "スクリプト")
        if problem:
            return problem
    # 2 番目以降の引数も見る（env・timeout のような起動器は GENERIC で上の判定に掛かるが、
    # sed -f <ファイル> や専用ツールの第3引数のように、後ろの引数がコードのファイルになる形がある）。
    # コードの拡張子の引数は相対・作業フォルダの中なら止め、拡張子によらず作業フォルダの中を
    # 絶対パスで指す引数も止める（データかコードかはツール次第で見分けられないため）。
    for arg in argv[1:]:
        value = arg.split("=", 1)[1] if arg.startswith("-") and "=" in arg else arg
        if value.lower().endswith((*CODE_SUFFIXES, ".sed")):
            problem = script_problem(value, "コードのファイル")
            if problem:
                return problem
        elif folders and (os.path.isabs(os.path.expanduser(value))
                                      or re.match(r"^[A-Za-z]:[\\/]", value)) \
                and any(_inside(_arg_path(value, base or folders[0]), f) for f in folders):
            return f"引数 {value} が作業フォルダの中にあります（作業フォルダのファイルは実行しません）"
    return ""



def argv_file_digests(argv) -> dict:
    """argv が指す実行ファイル・コードのファイルの内容の指紋（承認・開始時点で固定し、差し替えを検知する）。

    argv[0]（PATH で探した実体）と、コードの拡張子を持つ絶対パスの引数が対象。読めないものは
    空文字で記録する（後で読めるようになったら指紋が変わるので、固定した版とは一致しない）。
    """
    out = {}
    if not (isinstance(argv, (list, tuple)) and argv and all(isinstance(a, str) for a in argv)):
        return out
    head = argv[0]
    exe = Path(os.path.expanduser(head)) if ("/" in head or "\\" in head) else _real(head)
    if exe is None:
        out[head] = ""   # 実体なし。指紋が無いことは照合対象が無いことではない（空文字で止める）
    candidates = [exe] if exe is not None else []
    for arg in argv[1:]:
        value = arg.split("=", 1)[1] if arg.startswith("-") and "=" in arg else arg
        if value.lower().endswith((*CODE_SUFFIXES, ".sed")) and os.path.isabs(os.path.expanduser(value)):
            candidates.append(Path(os.path.expanduser(value)))
    for path in candidates:
        try:
            out[str(path)] = _sha(path.read_bytes())
        except OSError:
            out[str(path)] = ""
    # スクリプトのフォルダ一式（helper など依存）も固定する。大きすぎる・読めないフォルダは
    # 空文字で記録し、固定した版と一致しなければ実行しない側に倒す
    for path in candidates[1:] if exe is not None else candidates:
        folder = path.parent
        try:
            files = sorted(f for f in folder.rglob("*") if f.is_file() and not f.is_symlink())
            if len(files) > BUNDLE_MAX_FILES or sum(f.stat().st_size for f in files) > BUNDLE_MAX_BYTES:
                out[str(folder) + "/"] = ""
                continue
            out[str(folder) + "/"] = _sha("".join(
                f.relative_to(folder).as_posix() + "\0" + _sha(f.read_bytes()) + "\0" for f in files))
        except OSError:
            out[str(folder) + "/"] = ""
    return out

# ---------------------------------------------------------------- policy
def _canonical(value) -> str:
    """辞書のキー順だけをそろえる（配列の順番は意味があるので並べ替えない）。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha(text: "str | bytes") -> str:
    return hashlib.sha256(text.encode("utf-8") if isinstance(text, str) else text).hexdigest()


def load_policy(box: Path) -> dict:
    """受け箱の check-policy.json。無ければ規則なし（検査のあるマシンは確認待ちになる）。形が違えば GateError。"""
    try:
        data = json.loads((box / POLICY_NAME).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {"schema": SCHEMA, "rules": [], "deny": []}
    except (OSError, ValueError) as error:
        raise GateError(f"検査の policy（{POLICY_NAME}）を読めません: {error}") from None
    if not isinstance(data, dict) or data.get("schema", SCHEMA) != SCHEMA:
        raise GateError(f"検査の policy（{POLICY_NAME}）の形か schema の版が違います")
    rules, deny = data.get("rules", []), data.get("deny", [])
    if not isinstance(rules, list) or not isinstance(deny, list):
        raise GateError(f"検査の policy（{POLICY_NAME}）の rules と deny は配列にします")
    if not all(isinstance(d, list) and d and all(isinstance(a, str) and a for a in d) for d in deny):
        raise GateError(f"検査の policy（{POLICY_NAME}）の deny は argv の先頭の並び（文字列の配列）の配列にします")
    return data


def rule_problem(rule) -> str:
    """規則として受けない理由（空なら受ける）。"""
    if not isinstance(rule, dict):
        return "規則がオブジェクトではありません"
    if not isinstance(rule.get("id"), str) or not rule["id"].strip():
        return "規則に id がありません"
    argv = rule.get("argv")
    if not (isinstance(argv, list) and argv and all(isinstance(a, str) and a and "\x00" not in a for a in argv)):
        return f"規則 {rule.get('id')} の argv は空でない文字列の配列にします"
    kind = classify(argv[0])   # 規則は呼んだ名前で分ける（実体はこの PC で探すので fingerprint・effective で）
    if len(argv) == 1 and kind == "generic":
        return f"規則 {rule['id']} は汎用の実行器 {argv[0]} を名前だけで許しています"
    if rule.get("read_only") is not True:
        return f"規則 {rule['id']} に read_only: true（読み取り専用の明示）がありません"
    timeout = rule.get("timeout_sec")
    if isinstance(timeout, bool) or not isinstance(timeout, int) or not 0 < timeout <= MAX_TIMEOUT_SEC:
        return f"規則 {rule['id']} の timeout_sec は 1〜{MAX_TIMEOUT_SEC} の整数にします"
    if not isinstance(rule.get("target"), str) or not rule["target"].strip():
        return f"規則 {rule['id']} に target（振り先の名前）がありません"
    paths = rule.get("path_args", [])
    if not (isinstance(paths, list) and all(type(i) is int and 1 <= i < len(argv) for i in paths)
            and len(set(paths)) == len(paths)):
        return f"規則 {rule['id']} の path_args は argv の位置（1 以上の整数）の配列にします"
    executor = rule.get("executor")
    if executor is not None and executor != DEDICATED:
        return f"規則 {rule['id']} の executor に書けるのは \"{DEDICATED}\"（検査専用の実行ファイルの宣言）だけです"
    if kind == "runner":
        return f"規則 {rule['id']} の {argv[0]} は作業先のコードを動かす実行器なので受けません（依存一式を固定できません）"
    if kind == "generic" and executor == DEDICATED:
        return (f"規則 {rule['id']} の {argv[0]} は汎用の実行器なので、検査専用の実行ファイル（executor: \"{DEDICATED}\"）"
                "とは宣言できません")
    if kind == "generic" and (argv[1].startswith("-") or 1 not in paths):
        return (f"規則 {rule['id']} の汎用の実行器 {argv[0]} は、argv の 2 番目をスクリプト（path_args に 1）に"
                "します（スクリプトの前のオプションは受けません）")
    if not kind and executor != DEDICATED:
        return (f"規則 {rule['id']} の実行ファイル {argv[0]} は、汎用の実行器か検査専用かを名前で決められません。"
                f"検査専用の実行ファイルなら規則に \"executor\": \"{DEDICATED}\" を書きます")
    return ""


def _exe_name(command: str) -> str:
    name = re.split(r"[\\/]", command)[-1].lower()
    return re.sub(r"\.(exe|cmd|bat|com)$", "", name)


def _family(command: str) -> str:
    """実行器の系統（python3.12・pythonw・py → python、node20 → node、pip3 → pip など）。知らない名前なら空。"""
    name = _exe_name(command)
    for candidate in (name, re.sub(r"(?<=[a-z])[-_]?v?\d+(?:[._-]\d+)*[a-z]?(?:[-_].*)?$", "", name)):
        candidate = FAMILY_ALIASES.get(candidate, candidate)
        if candidate in GENERIC or candidate in RUNNERS:
            return candidate
    return ""


def _kind_of(family: str) -> str:
    return "runner" if family in RUNNERS else "generic" if family in GENERIC else ""


def classify(command: str, real: "Path | None" = None) -> str:
    """呼んだ名前と実体の系統で分ける（runner・generic・空 = 不明）。どちらかが当たれば厳しい方を取る。"""
    kinds = {_kind_of(_family(command)), *([_kind_of(_family(real.name))] if real is not None else [])}
    return "runner" if "runner" in kinds else "generic" if "generic" in kinds else ""


def _real(command: str) -> "Path | None":
    """実行ファイルの実体（deny の照合用。探せなければ None で、名前と系統だけで比べる）。"""
    try:
        found = shutil.which(command)
        return Path(found).resolve() if found else None
    except (OSError, ValueError):
        return None


def _same_exe(left: str, right: str) -> bool:
    """deny の先頭の照合: 名前・系統（呼んだ名前か実体の名前）・実体のどれかが同じなら同じ実行器とみなす。"""
    if _exe_name(left) == _exe_name(right):
        return True
    reals = (_real(left), _real(right))
    families = [{f for f in (_family(command), _family(real.name) if real else "") if f}
                for command, real in zip((left, right), reals)]
    return bool(families[0] & families[1]) or (reals[0] is not None and reals[0] == reals[1])


def executor_kind(command: str, declared: "str | None") -> "tuple[str, Path]":
    """（"generic" か "dedicated", 実体）。作業先のコードを動かす実行器と、宣言の無い不明な実行器は GateError。

    規則は呼んだ名前で分けるので、ここで実体も入れて分け直す（専用に見える別名で汎用・作業先の実行器を呼ぶのを止める）。
    """
    exe = resolve_exe(command)
    kind = classify(command, exe)
    if kind == "runner":
        raise GateError(f"検査の実行ファイル {command}（実体 {exe.name}）は作業先のコードを動かす実行器なので受けません", "executor-runner")
    if kind == "generic":
        return "generic", exe
    if declared != DEDICATED:
        raise GateError(f"検査の実行ファイル {command} は、汎用の実行器か検査専用かを決められません"
                        f"（検査専用なら規則に \"executor\": \"{DEDICATED}\" を書きます）", "executor-unknown")
    return DEDICATED, exe


def rule_hash(policy: dict, index: int) -> str:
    """規則の実効的な実行条件のハッシュ（説明文・キー順は含めない。argv・規則の順番・executor の宣言は含める）。"""
    rule = policy["rules"][index]
    material = {"schema": policy.get("schema", SCHEMA), "constraints": CONSTRAINTS, "position": index,
                "id": rule["id"], "argv": list(rule["argv"]), "target": rule["target"],
                "timeout_sec": rule["timeout_sec"], "read_only": True, "path_args": list(rule.get("path_args") or []),
                "executor": rule.get("executor")}
    return _sha(_canonical(material))


def policy_version(policy: dict) -> str:
    """policy 全体の版（実行の記録に残す。説明文は含めない）。"""
    def strip(value):
        if isinstance(value, dict):
            return {k: strip(v) for k, v in value.items() if k != "description"}
        if isinstance(value, list):
            return [strip(v) for v in value]
        return value
    return _sha(_canonical(strip(policy)))[:16]


def match_rule(policy: dict, argv: list, target: str) -> "tuple[int, dict] | None":
    """検査の argv と振り先に当たる最初の規則（受けない規則は飛ばす）。"""
    for index, rule in enumerate(policy.get("rules") or []):
        if rule_problem(rule):
            continue
        if list(rule["argv"]) == list(argv) and rule["target"] == target:
            return index, rule
    return None


def denied(policy: dict, argv: list) -> "list | None":
    """deny の中で argv の先頭に当たるもの（実行ファイルは名前・系統・実体のどれかが同じなら当たる。残りは完全一致）。"""
    for prefix in policy.get("deny") or []:
        if len(prefix) <= len(argv) and list(argv[1:len(prefix)]) == list(prefix[1:]) and _same_exe(argv[0], prefix[0]):
            return prefix
    return None


# ---------------------------------------------------------------- 実体
def _plain(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    return not stat.S_ISLNK(info.st_mode) and not (
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def _looks_like_path(text: str) -> bool:
    return bool(text) and ("/" in text or "\\" in text or text.startswith((".", "~")) or bool(re.match(r"^[A-Za-z]:", text))
                           or bool(re.search(r"\.[A-Za-z0-9]{1,5}$", text)))


def resolve_exe(command: str) -> Path:
    """実行ファイルの実体（PATH で探し、リンクは辿った先）。相対パス・見つからなければ GateError。"""
    if "/" in command or "\\" in command:
        raise GateError(f"検査の実行ファイルはパスでなく名前で書きます: {command}")
    found = shutil.which(command)
    if not found:
        raise GateError(f"検査の実行ファイル {command} が見つかりません")
    real = Path(found).resolve()
    if not real.is_file():
        raise GateError(f"検査の実行ファイル {command} の実体がありません")
    return real


def path_args(argv: list, workdir: Path, declared: "list[int] | None" = None) -> "list[str]":
    """パスの引数（規則の path_args の位置）。作業フォルダの中の、リンクを通らない相対パスだけ受ける。

    宣言の無い引数がパスに見えたら（`--opt=値` の値も含む）、型・範囲の明示が無いとして GateError。
    declared が None（承認の案を作る前）なら、パスに見える引数をすべて調べて返す。
    """
    out = []
    for index, arg in enumerate(argv[1:], 1):
        value = arg.split("=", 1)[1] if arg.startswith("-") and "=" in arg else arg
        is_path = declared is None and _looks_like_path(value) or declared is not None and index in declared
        if not is_path:
            if _looks_like_path(value) or ".." in re.split(r"[\\/]", value):
                raise GateError(f"検査の引数 {arg} はパスに見えますが、規則の path_args にありません（型・範囲の明示が要ります）")
            continue
        parts = [p for p in re.split(r"[\\/]", value) if p not in ("", ".")]
        if (os.path.isabs(value) or re.match(r"^[A-Za-z]:", value) or value.startswith(("/", "\\", "~"))
                or ".." in parts or value != arg):
            raise GateError(f"検査の引数 {arg} が作業フォルダの中の相対パスではありません")
        current = workdir
        for part in parts:
            current = current / part
            if (current.exists() or current.is_symlink()) and not _plain(current):
                raise GateError(f"検査の引数 {arg} がリンクを通っています")
        out.append(arg)
    return out


def file_digests(argv: list, workdir: Path, declared: "list[int] | None" = None) -> dict:
    """作業フォルダの中のファイルを指す引数（スクリプトなど）の実体のハッシュ。"""
    digests = {}
    for arg in path_args(argv, workdir, declared):
        path = workdir / arg
        if path.is_file():
            digests[arg] = _sha(path.read_bytes())
    return digests


def fingerprint(spec: dict, workdir: Path, declared: list, executor: "str | None" = None) -> dict:
    """承認に固定する検査の実体（argv・実行ファイルの実体とハッシュと分類・スクリプトのハッシュ・作業先・timeout）。"""
    argv = [spec["command"], *[str(a) for a in spec.get("args") or []]]
    kind, exe = executor_kind(argv[0], executor)
    if kind == "generic" and 1 not in declared:
        raise GateError(f"検査の実行ファイル {argv[0]}（実体 {exe.name}）は汎用の実行器なので、argv の 2 番目を"
                        "スクリプト（path_args に 1）にします")
    out = {"argv": argv, "exe": str(exe), "exe_sha256": _sha(exe.read_bytes()), "executor": kind,
           "path_args": list(declared), "files": file_digests(argv, workdir, declared), "workdir": str(workdir),
           "timeout_sec": int(spec.get("timeout_sec") or 0)}
    folder = script_dir(argv, workdir, kind, declared)
    if folder is not None:
        out["bundle"] = {"dir": folder, "digest": tree_digest(workdir / folder)}
    return out


def script_dir(argv: list, workdir: Path, kind: str, declared: "list[int]") -> "str | None":
    """ハブに固定するスクリプトのフォルダ（作業先からの相対パス）。固定しないなら None。

    汎用の実行器は常に固定する。検査専用の実行ファイルでも、argv の 2 番目（path_args に 1）がコードのファイル
    （.py・.js など）なら同じく固定する（データの引数なら固定しない）。
    """
    if kind == DEDICATED:
        if len(argv) < 2 or 1 not in declared or not argv[1].lower().endswith(CODE_SUFFIXES):
            return None
    elif kind != "generic":
        return None
    elif len(argv) < 2 or argv[1].startswith("-"):
        raise GateError(f"汎用の実行器 {argv[0]} の検査は、2 番目にスクリプトを書きます（オプションは受けません）")
    parts = [p for p in re.split(r"[\\/]", argv[1]) if p not in ("", ".")]
    if len(parts) < 2:
        raise GateError(f"検査のスクリプト {argv[1]} は作業先の直下でなく、専用のフォルダ（例 checks/）に置きます"
                        "（そのフォルダ一式をハブに固定します）")
    return "/".join(parts[:-1])


def tree_digest(folder: Path) -> str:
    """フォルダ一式（リンクは不可、__pycache__ は除く）の版。大きすぎる・リンクがあれば GateError。"""
    if not _plain(folder) or not folder.is_dir():
        raise GateError(f"検査のフォルダ {folder} がないか、リンクです")
    entries, files, size = [], 0, 0
    for root, dirs, names in os.walk(folder, followlinks=False):
        here = Path(root)
        dirs[:] = sorted(d for d in dirs if d not in BUNDLE_SKIP)
        for name in [*dirs, *names]:
            if not _plain(here / name):
                raise GateError(f"検査のフォルダにリンクがあります: {here / name}")
        for name in sorted(names):
            path = here / name
            if name.endswith(".pyc") or not path.is_file():
                continue
            files += 1
            size += path.stat().st_size
            if files > BUNDLE_MAX_FILES or size > BUNDLE_MAX_BYTES:
                raise GateError(f"検査のフォルダが大きすぎます（{BUNDLE_MAX_FILES} 件・"
                                f"{BUNDLE_MAX_BYTES // 1024 // 1024} MB まで）。検査だけのフォルダに分けます")
            entries.append([path.relative_to(folder).as_posix(), _sha(path.read_bytes())])
    return _sha(_canonical(entries))


def _copy_tree(source: Path, target: Path) -> None:
    for root, dirs, names in os.walk(source, followlinks=False):
        here = Path(root)
        dirs[:] = [d for d in dirs if d not in BUNDLE_SKIP and _plain(here / d)]
        (target / here.relative_to(source)).mkdir(parents=True, exist_ok=True)
        for name in names:
            path = here / name
            if name.endswith(".pyc") or not _plain(path) or not path.is_file():
                continue
            shutil.copy2(path, target / path.relative_to(source))


def bundle_path(box: Path, approval_id: str, state: str) -> Path:
    return box / BUNDLES_DIR / approval_id / state


# ---------------------------------------------------------------- 承認台帳
def load_approvals(box: Path) -> list:
    try:
        data = json.loads((box / APPROVALS_NAME).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as error:
        raise GateError(f"検査の承認台帳（{APPROVALS_NAME}）を読めません: {error}") from None
    items = data.get("approvals") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise GateError(f"検査の承認台帳（{APPROVALS_NAME}）の形が違います")
    return [item for item in items if isinstance(item, dict)]


def save_approval(box: Path, entry: dict) -> None:
    """承認を台帳に足す（同じマシンと振り先の古い承認は置き換える）。人の承認（ウィザード）からだけ呼ぶ。"""
    import runner

    with runner.result_export_lock(box / LOCK_NAME, blocking=True):
        old = [item for item in load_approvals(box)
               if item.get("source") == entry["source"] and item.get("target") == entry["target"]]
        for state, check in (entry.get("checks") or {}).items():
            bundle = check.get("bundle")
            if not bundle:
                continue
            target = bundle_path(box, entry["id"], state)
            if target.exists():
                shutil.rmtree(target)
            _copy_tree(Path(check["workdir"]) / bundle["dir"], target)
            if tree_digest(target) != bundle["digest"]:
                shutil.rmtree(box / BUNDLES_DIR / entry["id"], ignore_errors=True)
                raise GateError(f"ステート {state} の検査のフォルダが承認の案を作った後に変わりました（選び直します）")
        items = [item for item in load_approvals(box) if item not in old]
        runner.write_export_json(box / APPROVALS_NAME, {"approvals": [*items, entry]})
        for item in old:
            if item.get("id") and item.get("id") != entry["id"]:
                shutil.rmtree(box / BUNDLES_DIR / str(item["id"]), ignore_errors=True)


def propose(box: Path, *, machine: str, source: str, files_digest: str, target: str, workdir: Path,
            checks: dict) -> dict:
    """承認の案（ウィザードが人に見せて、承認されたら save_approval する）。

    checks は {ステート: --state-check の check}。policy に当たらない検査があれば problems に理由を入れる。
    """
    policy = load_policy(box)
    out = {"id": uuid.uuid4().hex, "machine": machine, "source": source, "files_digest": files_digest,
           "target": target, "policy_version": policy_version(policy), "checks": {}, "problems": [],
           "approved_at": None}
    for state, spec in checks.items():
        argv = [str(spec.get("command") or ""), *[str(a) for a in spec.get("args") or []]]
        hit = match_rule(policy, argv, target)
        if hit is None:
            bad = [rule_problem(r) for r in policy.get("rules") or []
                   if isinstance(r, dict) and r.get("argv") == argv and r.get("target") == target and rule_problem(r)]
            out["problems"].append(f"ステート {state}: " + (bad[0] if bad else
                                   f"検査 {' '.join(argv)} は policy に当たる規則がありません"))
            continue
        index, rule = hit
        try:
            fp = fingerprint(spec, workdir, list(rule.get("path_args") or []), rule.get("executor"))
        except GateError as error:
            out["problems"].append(f"ステート {state}: {error}")
            continue
        if fp["timeout_sec"] > rule["timeout_sec"]:
            out["problems"].append(f"ステート {state}: timeout {fp['timeout_sec']} 秒が規則 {rule['id']} の上限を超えます")
            continue
        if denied(policy, fp["argv"]):
            out["problems"].append(f"ステート {state}: 検査 {' '.join(fp['argv'])} は policy の deny に当たります")
            continue
        out["checks"][state] = {**fp, "rule_id": rule["id"], "rule_hash": rule_hash(policy, index)}
    return out


def exception_of(approval: dict) -> "dict | None":
    """承認に付いた例外登録（期限・理由・区分・版）。通常のウィザード承認には無い。"""
    value = approval.get("exception") if isinstance(approval, dict) else None
    return value if isinstance(value, dict) and value.get("id") else None


def _parse_time(value) -> "datetime | None":
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def exception_expired(approval: dict, now: "datetime | None" = None) -> bool:
    """例外登録の期限切れ（期限が読めない例外も期限切れとして扱い、実行を許可しない）。"""
    exception = exception_of(approval)
    if exception is None:
        return False
    expires = _parse_time(exception.get("expires_at"))
    return expires is None or expires <= (now or datetime.now(timezone.utc))


def exception_hold(box: Path, approval: dict) -> str:
    """例外登録の承認を実行に使えない理由のコード（使えるなら空）。

    取り消しの印は承認台帳の例外の中にある（LLM が書ける控えの台帳だけには頼らない）。加えて、控えの
    台帳が読めない・控えが無い・控えに取り消しの印があるときも実行しない（fail-closed）。
    """
    exception = exception_of(approval)
    if exception is None:
        return ""
    if exception.get("revoke_requested_at") or exception.get("revoked_at"):
        return "exception-revoked"
    import execution_exceptions

    return execution_exceptions.record_hold(box, approval)


def exception_revoked(box: Path, approval: dict) -> bool:
    """例外登録の承認を実行に使えないか（取り消しの印・控えを確かめられない場合を含む）。"""
    return bool(exception_hold(box, approval))


def mark_exception_revoking(box: Path, approval_id: str, exception_id: str, stamp: str) -> bool:
    """承認台帳の例外に取り消しの印を付ける（以後、この承認では実行しない）。見つかれば True。"""
    import runner

    with runner.result_export_lock(box / LOCK_NAME, blocking=True):
        items = load_approvals(box)
        found = changed = False
        for item in items:
            exception = exception_of(item)
            if exception is None or str(exception["id"]) != str(exception_id):
                continue
            if approval_id and str(item.get("id")) != str(approval_id):
                continue
            found = True
            if not exception.get("revoke_requested_at"):
                exception["revoke_requested_at"] = stamp
                changed = True
        if changed:
            runner.write_export_json(box / APPROVALS_NAME, {"approvals": items})
        return found


def find_approval(box: Path, source: str, files_digest: str, target: str,
                  now: "datetime | None" = None) -> "dict | None":
    for item in reversed(load_approvals(box)):
        if (item.get("source") == source and item.get("files_digest") == files_digest
                and item.get("target") == target and item.get("approved_at")
                and not exception_expired(item, now) and not exception_revoked(box, item)):
            return item
    return None


def find_expired_exception(box: Path, source: str, files_digest: str, target: str,
                           now: "datetime | None" = None) -> "dict | None":
    """期限切れで確認待ちに戻った例外承認（理由を「期限切れ」と出すため）。"""
    for item in reversed(load_approvals(box)):
        if (item.get("source") == source and item.get("files_digest") == files_digest
                and item.get("target") == target and item.get("approved_at")
                and exception_expired(item, now)):
            return item
    return None


def remove_approval(box: Path, approval_id: str) -> int:
    """承認を台帳から取り消す（例外の取り消し用）。消した件数を返す。"""
    import runner

    with runner.result_export_lock(box / LOCK_NAME, blocking=True):
        items = load_approvals(box)
        kept = [item for item in items if str(item.get("id")) != str(approval_id)]
        if len(kept) == len(items):
            return 0
        runner.write_export_json(box / APPROVALS_NAME, {"approvals": kept})
        shutil.rmtree(box / BUNDLES_DIR / str(approval_id), ignore_errors=True)
        return len(items) - len(kept)


def effective(box: Path, approval: dict, state: str, spec: dict, target: str, workdir: Path,
              visibility: "str | None" = None, version: "str | None" = None,
              now: "datetime | None" = None) -> dict:
    """実行の直前の照合（実効権限 = 承認 ∩ 最新の policy）。通れば実行条件、通らなければ GateError。

    例外登録の承認は、期限・共有/非共有の区分・版もここで再照合する（不一致・期限切れは実行しない）。
    """
    exception = exception_of(approval)
    if exception is not None:
        hold = exception_hold(box, approval)
        if hold == "exception-revoked":
            raise GateError(f"ステート {state} の検査の例外登録は取り消されています", "exception-revoked")
        if hold:
            raise GateError(f"ステート {state} の検査の例外登録の控えを確かめられないので実行しません"
                            "（ウィザードで登録し直します）", hold)
        if exception_expired(approval, now):
            raise GateError(f"ステート {state} の検査の例外登録は期限切れです（確認待ちに戻ります）", "exception-expired")
        if visibility is not None and exception.get("visibility") != visibility:
            raise GateError(f"ステート {state} の検査の共有/非共有の区分が例外登録のときと違います", "visibility-mismatch")
        if version is not None and exception.get("version") != version:
            raise GateError(f"ステート {state} の検査の版が例外登録のときと違います", "version-mismatch")
    approved = (approval.get("checks") or {}).get(state)
    if not isinstance(approved, dict):
        raise GateError(f"ステート {state} の検査は承認されていません", "unapproved")
    argv = [spec["command"], *[str(a) for a in spec.get("args") or []]]
    if argv != approved.get("argv") or int(spec.get("timeout_sec") or 0) != approved.get("timeout_sec"):
        raise GateError(f"ステート {state} の検査が承認した形と違います", "shape-changed")
    if str(workdir) != approved.get("workdir"):
        raise GateError(f"ステート {state} の検査の作業先が承認したものと違います", "shape-changed")
    policy = load_policy(box)
    if exception is not None and policy.get("exceptions_enabled") is not True:
        raise GateError(f"ステート {state} の検査は例外登録の承認ですが、この環境では例外登録を使えません"
                        "（policy に \"exceptions_enabled\": true がありません）", "exception-disabled")
    blocked = denied(policy, argv)
    if blocked:
        raise GateError(f"ステート {state} の検査は policy の deny（{' '.join(blocked)}）に当たります", "deny")
    hit = match_rule(policy, argv, target)
    if hit is None or hit[1]["id"] != approved.get("rule_id") or rule_hash(policy, hit[0]) != approved.get("rule_hash"):
        raise GateError(f"ステート {state} の検査の policy の規則が承認したときと変わりました（再承認が要ります）", "policy-changed")
    kind, exe = executor_kind(argv[0], hit[1].get("executor"))
    if str(exe) != approved.get("exe") or _sha(exe.read_bytes()) != approved.get("exe_sha256"):
        raise GateError(f"ステート {state} の検査の実行ファイルが承認したときと変わりました", "exe-changed")
    declared = list(hit[1].get("path_args") or [])
    if declared != approved.get("path_args") or file_digests(argv, workdir, declared) != approved.get("files"):
        raise GateError(f"ステート {state} の検査のスクリプトが承認したときと変わりました", "script-changed")
    bundle, code = approved.get("bundle"), None
    folder = script_dir(argv, workdir, kind, declared)
    if kind != approved.get("executor") or (folder is not None) != bool(bundle):
        raise GateError(f"ステート {state} の検査の形が承認したときと違います（再承認が要ります）", "shape-changed")
    if bundle:
        if folder != bundle.get("dir") or tree_digest(workdir / bundle["dir"]) != bundle.get("digest"):
            raise GateError(f"ステート {state} の検査のフォルダ（{bundle.get('dir')}）が承認したときと変わりました")
        code = bundle_path(box, str(approval.get("id")), state)
        try:
            same = tree_digest(code) == bundle["digest"]
        except GateError:
            same = False
        if not same:
            raise GateError(f"ステート {state} のハブに固定した検査のコードが承認したときと違います（再承認が要ります）")
    return {"argv": [str(exe), *argv[1:]], "timeout_sec": approved["timeout_sec"], "path_args": declared,
            "files": approved.get("files") or {},
            "bundle": {"path": str(code), "dir": bundle["dir"], "digest": bundle["digest"]} if bundle else None,
            "rule_id": approved["rule_id"], "rule_hash": approved["rule_hash"],
            "policy_version": policy_version(policy), "approval_id": approval.get("id"),
            "exception_id": exception.get("id") if exception else None,
            "exception_expires_at": exception.get("expires_at") if exception else None}


# ---------------------------------------------------------------- 実行
def _copy_workdir(workdir: Path, target: Path) -> None:
    """作業フォルダを写す（リンク・junction は写さない）。大きすぎる・読めなければ GateError。"""
    files = size = 0
    for root, dirs, names in os.walk(workdir, followlinks=False):
        here = Path(root)
        dirs[:] = [d for d in dirs if _plain(here / d)]
        (target / here.relative_to(workdir)).mkdir(parents=True, exist_ok=True)
        for name in names:
            source = here / name
            if not _plain(source) or not source.is_file():
                continue
            files += 1
            size += source.stat().st_size
            if files > COPY_MAX_FILES or size > COPY_MAX_BYTES:
                raise GateError(f"作業フォルダが大きすぎて写せません（{COPY_MAX_FILES} 件・"
                                f"{COPY_MAX_BYTES // 1024 // 1024} MB まで）。読み取り専用を保証できません")
            shutil.copy2(source, target / source.relative_to(workdir))


def run(condition: dict, workdir: Path, *, recheck=None, lock: "Path | None" = None) -> dict:
    """検査を作業フォルダの写しで実行する。{"status": passed|failed|not_run, "exit", "output", …記録の項目}。

    書き込みは写しと一時フォルダに閉じる（作業フォルダの中身は変えない）。写せないときは検査未実施。
    汎用の実行器のスクリプトは、ハブに固定した写しを一時フォルダへ写して、そこから動かす。
    recheck は写した後、起動の直前に呼ぶ照合（effective と同じ実行条件を返すか GateError）。lock の排他の中で
    照合して起動し、承認台帳の書き換えと重ならないようにする。
    """
    import tempfile
    from contextlib import nullcontext

    started = time.time()
    record = {key: condition.get(key) for key in
              ("rule_id", "rule_hash", "policy_version", "approval_id", "exception_id")}

    def not_run(message: str) -> dict:
        return {**record, "status": "not_run", "exit": None, "output": message,
                "seconds": round(time.time() - started, 1)}

    with tempfile.TemporaryDirectory(prefix="goalie-check-") as tmp:
        sandbox, home, code = Path(tmp) / "work", Path(tmp) / "home", Path(tmp) / "code"
        home.mkdir()
        argv = list(condition["argv"])
        try:
            _copy_workdir(workdir, sandbox)
            if file_digests(argv, sandbox, condition.get("path_args") or []) != condition.get("files", {}):
                raise GateError("写した検査のスクリプトが承認したものと違います")
            bundle = condition.get("bundle")
            if bundle:
                _copy_tree(Path(bundle["path"]), code)
                if tree_digest(code) != bundle["digest"]:
                    raise GateError("写した検査のコードがハブに固定したものと違います")
                argv[1] = str(code / re.split(r"[\\/]", argv[1])[-1])
        except (OSError, GateError) as error:
            return not_run(f"作業フォルダを写せませんでした（{error}）")
        env = {key: os.environ[key] for key in ENV_KEEP if key in os.environ}
        env.update(PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1",
                   HOME=str(home), USERPROFILE=str(home),
                   TEMP=str(home), TMP=str(home), TMPDIR=str(home), APPDATA=str(home), LOCALAPPDATA=str(home),
                   XDG_CACHE_HOME=str(home), XDG_CONFIG_HOME=str(home), XDG_DATA_HOME=str(home))
        if lock is not None:
            import runner

            guard = runner.result_export_lock(lock, blocking=True)
        else:
            guard = nullcontext()
        try:
            with guard:
                if recheck is not None:
                    try:
                        latest = recheck()
                    except GateError as error:
                        return not_run(f"起動の直前の照合で止めました: {error}")
                    keys = ("argv", "timeout_sec", "path_args", "files", "bundle", "rule_id", "rule_hash", "approval_id",
                            "exception_id")
                    if any(latest.get(key) != condition.get(key) for key in keys):
                        return not_run("起動の直前の照合で止めました: 承認か policy の規則が写している間に変わりました")
                    record["policy_version"] = latest.get("policy_version", record["policy_version"])
                process = subprocess.Popen(argv, cwd=str(sandbox), env=env, stdin=subprocess.DEVNULL,
                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except OSError as error:
            return not_run(f"検査を起動できません: {error}")
        try:
            stdout, stderr = process.communicate(timeout=condition["timeout_sec"] or 60)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            return not_run(f"{condition['timeout_sec']} 秒で打ち切りました")
    output = (stdout + stderr).decode("utf-8", errors="replace").strip()
    return {**record, "status": "passed" if process.returncode == 0 else "failed", "exit": process.returncode,
            "output": output[-OUTPUT_LIMIT:], "seconds": round(time.time() - started, 1)}
