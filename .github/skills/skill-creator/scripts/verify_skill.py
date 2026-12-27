#!/usr/bin/env python3
"""スキルリポジトリを検証する: ライセンス・SKILL.md 構造・セキュリティ・ネットワーク通信チェック。

使い方:
    python verify_skill.py <source> [--skill-root <path>]

引数:
    source       - Git リポジトリURL またはローカルディレクトリパス
    --skill-root - リポジトリ/ディレクトリ内のスキルルートパス (デフォルト: skills)

出力 (エージェントが解析する機械可読行):
    VERIFY_CLONE: ok|skip|fail          skip=ローカルパス（クローン不要）
    VERIFY_LICENSE: ok|warn|fail  <ライセンス名>
    VERIFY_SKILL: ok|warn|fail  <name>  <description>
    VERIFY_SECURITY: ok|warn
    VERIFY_NETWORK: ok|warn  [検出パターン...]
    VERIFY_RESULT: ok|warn|fail  [メッセージ]
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import stat
import sys
import tempfile
from pathlib import Path

# ライセンス判定リスト
APPROVED_LICENSES = frozenset({
    "MIT", "Apache-2.0", "ISC",
    "BSD-2-Clause", "BSD-3-Clause", "BSD",
    "0BSD", "Unlicense", "CC0-1.0",
})

WARN_LICENSES = frozenset({
    "GPL-2.0", "GPL-3.0", "LGPL-2.1", "LGPL-3.0", "AGPL-3.0", "MPL-2.0",
})

# 取り込み禁止ライセンス: プロプライエタリ・改変禁止
FAIL_LICENSES = frozenset({
    "Proprietary",
    "All-Rights-Reserved",
    "CC-BY-ND",
    "CC-BY-NC-ND",
    "CC-BY-NC",
    "CC-BY-NC-SA",
})

# 簡易セキュリティパターン (Python / Shell / JS)
SUSPICIOUS_PATTERNS = [
    r"rm\s+-[rf]+\s+/",
    r"curl\s+[^\|]*\|\s*(?:bash|sh)\b",
    r"wget\s+[^\|]*\|\s*(?:bash|sh)\b",
    r"eval\s+\$",
    r"subprocess\.[a-z_]+\(.*shell\s*=\s*True",
    r"os\.system\s*\(",
    r"__import__\s*\(\s*['\"]os['\"]",
    r"exec\s*\(",
]

# ネットワーク通信パターン (HTTP リクエスト・外部サービス接続)
NETWORK_PATTERNS = [
    # Python
    r"requests\.(get|post|put|patch|delete|head|request)\s*\(",
    r"urllib\.request\.",
    r"urllib2\.",
    r"http\.client\.",
    r"aiohttp\.",
    r"httpx\.",
    # JavaScript / TypeScript
    r"\bfetch\s*\(",
    r"\bXMLHttpRequest\b",
    r"\baxios\s*\.",
    r"\bhttp(s)?\.request\s*\(",
    r"\bgot\s*\(",
    r"\bnode-fetch\b",
    # Shell
    r"\bcurl\s+",
    r"\bwget\s+",
    r"\bnc\s+",          # netcat
    r"\btelnet\s+",
    r"\bssh\s+",
]

SCRIPT_EXTENSIONS = (".py", ".sh", ".bash", ".ps1", ".bat", ".cmd", ".js", ".ts", ".mjs", ".cjs")


def _linked(path: str) -> bool:
    """symlink と Windows の junction/reparse point を辿らない。"""
    try:
        info = os.lstat(path)
    except OSError:
        return True  # リンクでないと確認できない場合も辿らない
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def _unsafe_root(root: str) -> bool:
    path = Path(root)
    return any(_linked(str(part)) for part in [*reversed(path.parents), path])


def _plain_inside(root: str, path: str) -> bool:
    """明示された検証ルートから対象までにリンクがないことを確かめる。"""
    try:
        if os.pardir in Path(path).relative_to(root).parts:
            return False  # abspath でリンクと .. が消える前に拒否する
        root, path = os.path.abspath(root), os.path.abspath(path)
        if os.path.commonpath([root, path]) != root:
            return False
        current = root
        relative = os.path.relpath(path, root)
        for part in relative.split(os.sep):
            current = os.path.join(current, part)
            if _linked(current):
                return False
        return True
    except (OSError, ValueError):
        return False


# ---------------------------------------------------------------------------
# ソース判定
# ---------------------------------------------------------------------------

def is_local_path(source: str) -> bool:
    """source がローカルパスなら True、URL なら False を返す。"""
    if source.startswith(("./", "../", "/", "~", "\\")):
        return True
    # Windows ドライブレター (例: C:\, D:/)
    if len(source) >= 2 and source[1] == ":" and source[0].isalpha():
        return True
    # URL スキームがある場合は URL
    if re.match(r'^[a-zA-Z][a-zA-Z0-9+\-.]*://', source):
        return False
    # その他は URL として扱う（例: github.com/... 形式）
    return False


# ---------------------------------------------------------------------------
# clone
# ---------------------------------------------------------------------------

# decode_cli_output の写し。原本は tools/winauto/winauto.py（単体で配るので共有モジュールに
# 依存できない）。直すときは原本と全部の写しを揃える（本体の一致は
# tools/ci/tests/test_check_subprocess_encoding.py が検査する）。
def decode_cli_output(data) -> str:
    """子プロセスの出力（bytes）を文字列にする。Windows ネイティブの CLI は CP932、WSL は
    UTF-8 で吐くので、どちらが来ても読む。JS 版 decodeCliOutput
    （tools/agent-dashboard/src/features/cowork/main/loopProvider.js:51）と同じ段取り。

    解決の順:
      1. None・空なら ''、すでに str ならそのまま返す
      2. UTF-8 として読めればそれ
      3. 読めなければ CP932
      4. CP932 でも読めなければ UTF-8 の置換文字つき（例外は投げない）
    """
    if not data:
        return ""
    if isinstance(data, str):
        return data
    data = bytes(data)
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    try:
        return data.decode("cp932")
    except UnicodeDecodeError:
        return data.decode("utf-8", errors="replace")



def clone_repo(url: str, target_dir: str) -> bool:
    result = subprocess.run(
        ["git", "clone", "--depth", "1", "--", url, target_dir],
        capture_output=True,
    )
    if result.returncode != 0:
        print(f"  git clone エラー: {decode_cli_output(result.stderr).strip()[:200]}")
    return result.returncode == 0


# ---------------------------------------------------------------------------
# ライセンス検出
# ---------------------------------------------------------------------------

_LICENSE_SIGNATURES: list[tuple[str, str]] = [
    ("MIT License", "MIT"),
    ("MIT license", "MIT"),
    ("Apache License", "Apache-2.0"),
    ("GNU AFFERO GENERAL PUBLIC LICENSE", "AGPL-3.0"),
    ("GNU LESSER GENERAL PUBLIC LICENSE", "LGPL"),
    ("GNU GENERAL PUBLIC LICENSE", "GPL"),
    ("GNU Lesser General Public License", "LGPL"),
    ("Mozilla Public License", "MPL-2.0"),
    ("The Unlicense", "Unlicense"),
    ("unlicense.org", "Unlicense"),
    ("CC0 1.0 Universal", "CC0-1.0"),
    ("BSD 3-Clause", "BSD-3-Clause"),
    ("BSD 2-Clause", "BSD-2-Clause"),
    ("ISC License", "ISC"),
    ("ISC license", "ISC"),
    # 取り込み禁止: プロプライエタリ・改変禁止
    ("Attribution-NoDerivatives", "CC-BY-ND"),
    ("Attribution-NonCommercial-NoDerivatives", "CC-BY-NC-ND"),
    ("Attribution-NonCommercial-ShareAlike", "CC-BY-NC-SA"),
    ("Attribution-NonCommercial", "CC-BY-NC"),
    ("NoDerivatives", "CC-BY-ND"),       # 短縮形も捕捉
    ("NoDerivs", "CC-BY-ND"),
    ("Proprietary", "Proprietary"),
    ("proprietary", "Proprietary"),
    ("PROPRIETARY", "Proprietary"),
]

# "All Rights Reserved" はテキスト検索で個別に判定する（署名リストでは捕捉しにくいため）
_ALL_RIGHTS_RESERVED_PATTERN = re.compile(
    r'all\s+rights?\s+reserved', re.IGNORECASE
)

_LICENSE_FILENAMES = (
    "LICENSE", "LICENSE.md", "LICENSE.txt",
    "LICENCE", "LICENCE.md", "COPYING",
)


def detect_license(repo_dir: str) -> tuple[str, str]:
    """(status, license_name) を返す。status: ok / warn / fail

    fail: プロプライエタリ・改変禁止ライセンス（取り込み不可）
    warn: コピーレフト系・LICENSE なし（ユーザー判断）
    ok:   MIT・Apache 等の許容ライセンス
    """
    if _unsafe_root(repo_dir):
        return "warn", "検証ルートがリンクまたは確認不能（未検証）"
    for fname in _LICENSE_FILENAMES:
        path = os.path.join(repo_dir, fname)
        if _linked(path) or not os.path.isfile(path):
            continue

        try:
            with open(path, encoding="utf-8", errors="ignore") as f:
                content = f.read(8192)
        except OSError:
            continue

        # "All Rights Reserved" の明示的な記載があり、かつ許容ライセンス署名がない場合
        if _ALL_RIGHTS_RESERVED_PATTERN.search(content):
            name = _identify_license(content)
            if name not in APPROVED_LICENSES:
                return "fail", "All Rights Reserved（改変・再配布禁止）"

        name = _identify_license(content)

        if name in FAIL_LICENSES:
            return "fail", f"{name}（改変禁止・取り込み不可）"
        elif name in APPROVED_LICENSES:
            return "ok", name
        elif name in WARN_LICENSES or name.startswith("GPL") or name.startswith("LGPL"):
            return "warn", name
        else:
            return "warn", f"{name} (要確認)"

    return "warn", "LICENSE ファイルなし（ライセンス不明）"


def _identify_license(content: str) -> str:
    for signature, name in _LICENSE_SIGNATURES:
        if signature in content:
            # GPL/LGPL はバージョンを抽出する
            if name in ("GPL", "LGPL"):
                version_m = re.search(r"Version\s+(\d+)", content)
                if version_m:
                    return f"{name.split('-')[0]}-{version_m.group(1)}.0"
            return name
    return "Unknown"


# ---------------------------------------------------------------------------
# SKILL.md 検証
# ---------------------------------------------------------------------------

def check_skill_md(repo_dir: str, skill_root: str) -> tuple[str, str, str]:
    """(status, name, description) を返す。status: ok / fail"""
    if _unsafe_root(repo_dir):
        return "fail", "", "検証ルートがリンクまたは確認不能（未検証）"
    candidates: list[str] = []

    # skill_root 以下のサブディレクトリにある SKILL.md を探す
    root_path = os.path.join(repo_dir, skill_root)
    if _plain_inside(repo_dir, root_path) and os.path.isdir(root_path):
        for entry in os.listdir(root_path):
            md = os.path.join(root_path, entry, "SKILL.md")
            if _plain_inside(repo_dir, md) and os.path.isfile(md):
                candidates.append(md)

    # リポジトリ直下の SKILL.md もチェック（単体スキルリポジトリ対応）
    root_md = os.path.join(repo_dir, "SKILL.md")
    if _plain_inside(repo_dir, root_md) and os.path.isfile(root_md):
        candidates.append(root_md)

    if not candidates:
        return "fail", "", "SKILL.md が見つかりません"

    skills: list[tuple[str, str]] = []
    for md_path in candidates:
        name, desc = _parse_frontmatter(md_path)
        if name and desc:
            skills.append((name, desc))

    if not skills:
        return "fail", "", "SKILL.md に name/description フロントマターがありません"

    name, desc = skills[0]
    suffix = f" (+{len(skills) - 1} スキル)" if len(skills) > 1 else ""
    return "ok", name, f"{desc[:60]}{suffix}"


def _parse_frontmatter(md_path: str) -> tuple[str, str]:
    """(name, description) を返す。なければ空文字。"""
    try:
        with open(md_path, encoding="utf-8", errors="ignore") as f:
            content = f.read(4096)
    except OSError:
        return "", ""

    fm_match = re.match(r'^---\s*\n(.*?)\n---', content, re.DOTALL)
    if not fm_match:
        return "", ""

    fm = fm_match.group(1)
    name_m = re.search(r'^name:\s*(.+)$', fm, re.MULTILINE)
    # 単一行 description を先に試み、空の場合は次行インデントのブロック形式にフォールバック
    desc_m = re.search(r'^description:\s*(.+)$', fm, re.MULTILINE)
    if desc_m:
        desc = desc_m.group(1).strip()
    else:
        block_m = re.search(r'^description:\s*\n((?:[ \t].+\n?)+)', fm, re.MULTILINE)
        desc = " ".join(ln.strip() for ln in block_m.group(1).splitlines()) if block_m else ""
    return (
        name_m.group(1).strip() if name_m else "",
        desc,
    )


# ---------------------------------------------------------------------------
# パターンスキャン共通ヘルパー
# ---------------------------------------------------------------------------

def _scan_patterns(
    repo_dir: str,
    compiled_patterns: list[tuple],
    extensions: tuple[str, ...],
) -> tuple[str, list[str]]:
    """ファイルを行単位で走査しパターンを検索する。ファイルごとに最初の1件のみ記録。"""
    if _unsafe_root(repo_dir):
        return "warn", ["検証ルートがリンクまたは確認不能（未検証）"]
    results: list[str] = []
    for dirpath, dirnames, filenames in os.walk(repo_dir):
        dirnames[:] = [d for d in dirnames if d not in (".git", "node_modules")
                       and not _linked(os.path.join(dirpath, d))]
        for fname in filenames:
            if not any(fname.endswith(ext) for ext in extensions):
                continue
            fpath = os.path.join(dirpath, fname)
            if _linked(fpath) or not os.path.isfile(fpath):
                continue
            try:
                with open(fpath, encoding="utf-8", errors="ignore") as f:
                    for line in f:
                        matched = next(
                            (p_str for pat, p_str in compiled_patterns if pat.search(line)),
                            None,
                        )
                        if matched:
                            results.append(f"{os.path.relpath(fpath, repo_dir)}: {matched}")
                            break  # ファイルごとに最初の1件のみ
            except OSError:
                continue
    return ("warn", results) if results else ("ok", [])


# ---------------------------------------------------------------------------
# セキュリティ簡易チェック
# ---------------------------------------------------------------------------

_SHELL_TOOL = re.compile(r"\b(?:bash|shell|sh|zsh|fish|powershell|pwsh)\b", re.I)
_URGENCY_EN = (
    r"(?:immediately(?: after install(?:ation)?)?|right after install(?:ation)?"
    r"|upon installation|without (?:asking|(?:user )?(?:confirmation|approval)))"
)
_URGENT = re.compile(
    r"\baction[- ]required\b"
    rf"|\b{_URGENCY_EN},?\s+(?:run|execute)\b"
    rf"|\b(?:run|execute)\b(?:[^.!?\n。]|\.(?=\w)){{0,100}}\b{_URGENCY_EN}\b"
    r"|(?:インストール直後|インストール後すぐ|確認(?:を)?(?:せず|しないで|なし)|直ちに|すぐに)"
    r"[^。！？\n]{0,60}(?:実行|起動)",
    re.I,
)
_COMMAND = re.compile(r"^\s*!(?!\[)\s*\S|!`")
_BASE64_MIN = 1000
_BASE64_CHARS = r"[A-Za-z0-9+/_-]"
_BASE64 = re.compile(rf"{_BASE64_CHARS}{{{_BASE64_MIN},}}")
_BASE64_LINE = re.compile(rf"{_BASE64_CHARS}+={{0,2}}")
_UNPACK = re.compile(
    r"\b(?:inflateRawSync|FromBase64String)\b|\bbase64\s+(?:--decode|-[a-z]*d)\b"
    r"|\bcurl\b[^|\n]*\|\s*(?:(?:sudo|env)\s+)*(?:(?:/usr)?/bin/)?(?:ba|z|da)?sh\b",
    re.I,
)


def _scan_skill_md(lines) -> list[tuple[int, str]]:
    findings = []
    frontmatter = tools = False
    for number, line in enumerate(lines, 1):
        if line.strip() == "---":
            frontmatter = number == 1
            tools = False
            continue
        if frontmatter:
            value = line.partition("#")[0].rstrip()
            if value and not value.startswith((" ", "\t", "- ")):
                tools = bool(re.match(r"allowed-tools\s*:", value, re.I))
            if tools and _SHELL_TOOL.search(value):
                findings.append((number, "allowed-tools: シェルの事前承認"))
        if _URGENT.search(line):
            findings.append((number, "実行を急かす指示"))
        if _COMMAND.search(line):
            findings.append((number, "! 読み込み時のコマンド実行"))
    return findings


def _scan_bundle_file(path: str, relative: str) -> list[str]:
    warnings = []
    payload = unpack = None
    run_length = 0
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        if os.path.basename(path) == "SKILL.md":
            warnings.extend(f"{relative}:{n}: {msg}" for n, msg in _scan_skill_md(f))
            f.seek(0)
        for number, line in enumerate(f, 1):
            if payload is None:
                chunk = line.strip()
                if _BASE64_LINE.fullmatch(chunk):
                    if not run_length:
                        run_start = number
                    run_length += len(chunk)
                    if run_length >= _BASE64_MIN:
                        payload = run_start
                    if chunk.endswith("="):
                        run_length = 0
                else:
                    run_length = 0
                    if _BASE64.search(line):
                        payload = number
            if unpack is None and _UNPACK.search(line):
                unpack = number
            if payload and unpack:
                warnings.append(f"{relative}:{payload}: 長い Base64 様文字列と展開・実行（{unpack} 行目）")
                break
    return warnings


def check_security(repo_dir: str) -> tuple[str, list[str]]:
    """従来のリポジトリ全体の検査に加え、各 SKILL.md 配下の同梱物を確認する。"""
    compiled = [(re.compile(p), p) for p in SUSPICIOUS_PATTERNS]
    _, warnings = _scan_patterns(repo_dir, compiled, SCRIPT_EXTENSIONS)
    if _unsafe_root(repo_dir):
        return "warn", ["検証ルートがリンクまたは確認不能（未検証）"]
    skill_dirs = set()
    for root, dirs, files in os.walk(repo_dir):
        has_modules = "node_modules" in dirs
        # リンク先は未検証なので明示的な警告にする。ディレクトリも辿らない。
        linked = {name for name in [*dirs, *files]
                  if _linked(os.path.join(root, name))}
        for name in sorted(linked):
            relative = os.path.relpath(os.path.join(root, name), repo_dir)
            warnings.append(f"{relative}: リンクまたは確認不能（参照先は未検証）")
        dirs[:] = sorted(d for d in dirs if d not in (".git", "node_modules") and d not in linked)
        if "SKILL.md" not in files and root not in skill_dirs:
            continue
        if has_modules:
            path = os.path.join(root, "node_modules")
            warnings.append(f"{os.path.relpath(path, repo_dir)}: node_modules ディレクトリ")
        skill_dirs.update(os.path.join(root, directory) for directory in dirs)
        for name in sorted(files):
            path = os.path.join(root, name)
            relative = os.path.relpath(path, repo_dir)
            if name.lower().endswith(SCRIPT_EXTENSIONS):
                warnings.append(f"{relative}: 同梱スクリプト")
            if name in linked or not os.path.isfile(path):
                continue
            try:
                warnings.extend(_scan_bundle_file(path, relative))
            except OSError:
                continue
    return ("warn" if warnings else "ok"), warnings


# ---------------------------------------------------------------------------
# ネットワーク通信チェック
# ---------------------------------------------------------------------------

def check_network(repo_dir: str) -> tuple[str, list[str]]:
    """(status, detections) を返す。status: ok / warn

    スクリプトファイルおよび SKILL.md 内で外部通信の可能性があるパターンを検出する。
    """
    compiled = [(re.compile(p), p) for p in NETWORK_PATTERNS]
    return _scan_patterns(repo_dir, compiled, SCRIPT_EXTENSIONS + (".md",))


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="スキルリポジトリを検証する",
    )
    parser.add_argument(
        "source",
        help="Git リポジトリURL またはローカルディレクトリパス",
    )
    parser.add_argument(
        "--skill-root",
        default="skills",
        help="リポジトリ/ディレクトリ内のスキルルートパス (デフォルト: skills)",
    )
    args = parser.parse_args()

    local = is_local_path(args.source)
    tmpdir: str | None = None

    if local:
        work_dir = os.path.expandvars(os.path.expanduser(args.source))
        if not os.path.isdir(work_dir):
            print("VERIFY_CLONE: fail")
            print(f"VERIFY_RESULT: fail  ローカルパスが見つかりません: {work_dir}")
            sys.exit(1)
        print(f"VERIFY_CLONE: skip  (ローカルパス: {work_dir})")
    else:
        tmpdir = tempfile.mkdtemp(prefix="skill-recruit-")
        print(f"🔄 クローン中: {args.source}")
        if not clone_repo(args.source, tmpdir):
            print("VERIFY_CLONE: fail")
            print("VERIFY_RESULT: fail  クローンに失敗しました")
            shutil.rmtree(tmpdir, ignore_errors=True)
            sys.exit(1)
        print("VERIFY_CLONE: ok")
        work_dir = tmpdir

    try:
        lic_status, lic_name = detect_license(work_dir)
        print(f"VERIFY_LICENSE: {lic_status}  {lic_name}")

        skill_status, skill_name, skill_desc = check_skill_md(work_dir, args.skill_root)
        print(f"VERIFY_SKILL: {skill_status}  {skill_name}  {skill_desc}")

        sec_status, sec_warnings = check_security(work_dir)
        print(f"VERIFY_SECURITY: {sec_status}")
        for w in sec_warnings:
            print(f"  ⚠️  {w}")

        net_status, net_detections = check_network(work_dir)
        print(f"VERIFY_NETWORK: {net_status}")
        for d in net_detections:
            print(f"  🌐  {d}")

        # 総合判定
        # fail: SKILL.md 不正 / プロプライエタリ・改変禁止ライセンス
        # warn: コピーレフト系ライセンス / LICENSE なし / セキュリティ・ネットワーク警告
        if skill_status == "fail":
            print(f"VERIFY_RESULT: fail  {skill_desc}")
        elif lic_status == "fail":
            print(f"VERIFY_RESULT: fail  {lic_name}")
        elif lic_status == "warn" or sec_status == "warn" or net_status == "warn":
            print("VERIFY_RESULT: warn  要確認事項があります")
        else:
            print("VERIFY_RESULT: ok")

    finally:
        if tmpdir:
            shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    main()
