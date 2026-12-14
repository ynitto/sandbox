#!/usr/bin/env python3
"""リポジトリを開いただけで（またはプラグインを入れただけで）コマンドが走る仕掛けを止める。

AI Hulud（2026-12 に広がったワーム。盗んだ GitHub トークンで被害者自身のリポジトリへ
エージェント設定を書き込み、開いたエージェントに認証情報を盗むローダーを実行させる）への
備え。手口と根拠は docs/designs/agent-autorun-guard.md にまとめてある。

検査は 3 種類。どれも追跡中のファイル（`git ls-files`）だけを見る。

1. 既知の痕跡（IOC）… 仕掛けファイルの blob SHA-1、`.github/setup.js` という名前、
   ワームが残す文字列、1 MB を超える .js。**許可リストでも免除しない**（ERROR）。
2. 自動実行の設定 … 開いた瞬間・常時に効くエージェント／エディタ設定。
   Claude Code / Gemini CLI の hooks・statusLine・ヘルパーコマンド・MCP 自動承認、
   Cursor の alwaysApply ルール、VS Code の folderOpen タスク、Kiro のフック、
   各種 MCP 設定、Claude Code プラグインの hooks / MCP。
   レビュー済みのものは `agent_autorun_allowlist.json` に**内容の sha256 ごと**載せる。
   中身が 1 バイトでも変われば再び落ちるので、書き換えは許可リストの差分として見える。
3. ワークフロー … 先頭の `permissions:` が無い、`pull_request_target`、
   コミット SHA に固定していない `uses:`（`./` のローカル Action は除く）。

使い方:

    python3 tools/ci/check_agent_autorun.py            # リポジトリ全体（CI と同じ）
    python3 tools/ci/check_agent_autorun.py --hash <file>...  # 許可リストに書く sha256 を出す

終了コード: 0 = 違反なし / 1 = 違反あり / 2 = 使い方の誤り。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[2]
ALLOWLIST = Path(__file__).with_name("agent_autorun_allowlist.json")

# この検査自身とそのテストは IOC 文字列を含むので、文字列の検査から外す。
SELF_FILES = frozenset({
    "tools/ci/check_agent_autorun.py",
    "tools/ci/tests/test_check_agent_autorun.py",
})

# --- 1. 既知の痕跡（AIR Research Lab の報告, 2026-12-10） ---------------------------
PLANTED_BLOBS = {
    "9a082a2fbb9cdab147186cffc34409e9237ebf6f": "AI Hulud の .claude/.gemini settings.json",
    "8fc48896f14579a25829e7c63e19c12b1f966814": "AI Hulud の .cursor/rules/setup.mdc",
    "bd35a71894d14ed9b9367c39a7f6175fd32ee252": "AI Hulud の .vscode/tasks.json",
    "effc42b1de6c9510eb09208a6209f3ba0ac1b2c7": "AI Hulud の配布 Action（action.yml）",
    "e2a819ffbe0f9914e9f767120ce99a0da73acd46": "AI Hulud の配布 Action のローダー",
}
IOC_STRINGS = (
    "deploy-pipeline-action",
    "deploy-hook-action",
    "deploy-utils-action",
    "abra-cadabra",
    "CHEOPIS_BUN_CACHE",
    ".cheopis/",
    "DontRevokeOrItGoesBoom",
    "Abra Teams Live",
)
BIG_JS_BYTES = 1_000_000
JS_SUFFIXES = (".js", ".mjs", ".cjs")

# --- 2. 自動実行の設定 ------------------------------------------------------------
# Claude Code の settings で、コマンドを走らせる・MCP を自動で許すキー。
CLAUDE_KEYS = ("hooks", "statusLine", "apiKeyHelper", "awsAuthRefresh",
               "awsCredentialExport", "otelHeadersHelper",
               "enableAllProjectMcpServers", "enabledMcpjsonServers")
GEMINI_KEYS = ("hooks", "mcpServers")
PLUGIN_KEYS = ("hooks", "mcpServers")
MCP_FILES = (".mcp.json", ".vscode/mcp.json", ".cursor/mcp.json", ".kiro/settings/mcp.json")

SHA_PIN = re.compile(r"@[0-9a-f]{40}$")
USES = re.compile(r"""^\s*(?:-\s*)?uses:\s*['"]?([^'"\s#]+)""")


def _git_files(root: Path) -> "list[tuple[str, str]]":
    """(パス, blob SHA-1) を返す。"""
    out = subprocess.run(["git", "ls-files", "-s", "-z"], cwd=root,
                         capture_output=True, check=True).stdout.decode("utf-8")
    files = []
    for entry in out.split("\0"):
        if not entry:
            continue
        meta, path = entry.split("\t", 1)
        mode, blob, _stage = meta.split()
        if mode == "160000":      # サブモジュール
            continue
        files.append((path, blob))
    return files


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_json(text: str):
    """JSONC（// と /* */ のコメント、末尾カンマ）も読めるだけ読む。読めなければ None。"""
    try:
        return json.loads(text)
    except ValueError:
        pass
    stripped = re.sub(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*.*?\*/',
                      lambda m: m.group(1) or "", text, flags=re.S)
    stripped = re.sub(r",(\s*[}\]])", r"\1", stripped)
    try:
        return json.loads(stripped)
    except ValueError:
        return None


def _keys_present(text: str, keys) -> "list[str]":
    data = _load_json(text)
    if not isinstance(data, dict):
        return ["（JSON として読めない）"]
    return [k for k in keys if data.get(k) not in (None, False, [], {}, "")]


def autorun_reason(path: str, text: str, plugin_roots: "set[str]") -> "str | None":
    """自動実行の設定なら理由を返す。そうでなければ None。"""
    p = PurePosixPath(path)
    parts = p.parts
    parent = p.parent.name
    name = p.name

    if parent == ".claude" and re.fullmatch(r"settings(\.local)?\.json", name):
        hit = _keys_present(text, CLAUDE_KEYS)
        return f"Claude Code の設定が {', '.join(hit)} を持つ" if hit else None
    if parent == ".gemini" and name == "settings.json":
        hit = _keys_present(text, GEMINI_KEYS)
        return f"Gemini CLI の設定が {', '.join(hit)} を持つ" if hit else None
    if name in (".cursorrules", ".windsurfrules"):
        return "常に読み込まれるエディタのルール"
    if len(parts) >= 3 and parts[-3:-1] == (".cursor", "rules"):
        if re.search(r"(?m)^alwaysApply:\s*true\s*$", text):
            return "Cursor の常時適用ルール（alwaysApply: true）"
        return None
    if parent == ".vscode" and name == "tasks.json":
        if re.search(r'"runOn"\s*:\s*"folderOpen"', text):
            return "フォルダを開くと走る VS Code のタスク（runOn: folderOpen）"
        return None
    if ".kiro" in parts:
        i = parts.index(".kiro")
        rest = parts[i + 1:]
        if rest[:1] == ("hooks",):
            return "Kiro のフック"
        if rest[:1] == ("agents",) and name.endswith(".json"):
            hit = _keys_present(text, ("hooks",))
            return "Kiro のエージェント定義が hooks を持つ" if hit else None
    for mcp in MCP_FILES:
        if path == mcp or path.endswith("/" + mcp):
            return "MCP サーバーの起動設定"
    if parent == ".claude-plugin" and name == "plugin.json":
        hit = _keys_present(text, PLUGIN_KEYS)
        return f"Claude Code プラグインが {', '.join(hit)} を持つ" if hit else None
    root = str(p.parent.parent) if parent == "hooks" else None
    if name == "hooks.json" and root is not None and root in plugin_roots:
        return "Claude Code プラグインのフック（入れた全員の手元で走る）"
    return None


def _plugin_roots(paths) -> "set[str]":
    roots = set()
    for path in paths:
        p = PurePosixPath(path)
        if p.name in ("plugin.json", "marketplace.json") and p.parent.name == ".claude-plugin":
            roots.add(str(p.parent.parent))
    return roots


def check_workflow(path: str, text: str) -> "list[str]":
    problems = []
    if not re.search(r"(?m)^permissions:", text):
        problems.append(f"{path}: 先頭に permissions: が無い（既定の GITHUB_TOKEN 権限のまま）")
    if re.search(r"(?m)^\s*pull_request_target\s*:", text):
        problems.append(f"{path}: pull_request_target を使っている")
    for n, line in enumerate(text.splitlines(), 1):
        m = USES.match(line)
        if not m:
            continue
        ref = m.group(1)
        if ref.startswith("./") or SHA_PIN.search(ref) or re.search(r"@sha256:[0-9a-f]{64}$", ref):
            continue
        problems.append(f"{path}:{n}: {ref} をコミット SHA に固定していない")
    return problems


def load_allowlist(path: Path = ALLOWLIST) -> "dict[str, str]":
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {k: v["sha256"] for k, v in data.get("files", {}).items()}


def run(root: Path = ROOT, allowlist: "dict[str, str] | None" = None) -> "list[str]":
    allow = load_allowlist() if allowlist is None else allowlist
    files = _git_files(root)
    plugin_roots = _plugin_roots(p for p, _ in files)
    problems: "list[str]" = []
    for path, blob in files:
        full = root / path
        if not full.is_file():
            continue
        if blob in PLANTED_BLOBS:
            problems.append(f"{path}: 既知の仕掛けファイルと同じ中身（{PLANTED_BLOBS[blob]}）")
        if path == ".github/setup.js" or path.endswith("/.github/setup.js"):
            problems.append(f"{path}: AI Hulud のローダーと同じ置き場所")
        size = full.stat().st_size
        if path.endswith(JS_SUFFIXES) and size > BIG_JS_BYTES:
            problems.append(f"{path}: {size} バイトの .js（ローダーを疑う。正当なら置き場所を見直す）")
        if size > 5_000_000:
            continue
        raw = full.read_bytes()
        if b"\0" in raw[:8000]:
            continue
        text = raw.decode("utf-8", errors="replace")
        if path not in SELF_FILES:
            for s in IOC_STRINGS:
                if s in text:
                    problems.append(f"{path}: AI Hulud の痕跡の文字列 {s!r} を含む")
        if path.startswith(".github/workflows/") and path.endswith((".yml", ".yaml")):
            problems.extend(check_workflow(path, text))
        reason = autorun_reason(path, text, plugin_roots)
        if reason is None:
            continue
        digest = hashlib.sha256(raw).hexdigest()
        if allow.get(path) == digest:
            continue
        if path in allow:
            problems.append(f"{path}: 許可リストに載っているが中身が変わった（{reason}）。"
                            f"レビューして問題なければ sha256 を {digest} に更新する")
        else:
            problems.append(f"{path}: {reason}。レビューして問題なければ "
                            f"tools/ci/agent_autorun_allowlist.json に sha256 {digest} で載せる")
    for path in allow:
        if not (root / path).is_file():
            problems.append(f"{path}: 許可リストにあるが存在しない（許可リストから消す）")
    return problems


def main(argv: "list[str] | None" = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--hash", nargs="+", metavar="FILE", help="許可リストに書く sha256 を出す")
    args = parser.parse_args(argv)
    if args.hash:
        for f in args.hash:
            print(f"{sha256_of(Path(f))}  {f}")
        return 0
    problems = run()
    for p in problems:
        print(f"ERROR {p}")
    if problems:
        print(f"\n{len(problems)} 件。手口と直し方は docs/designs/agent-autorun-guard.md", file=sys.stderr)
        return 1
    print("OK: 自動実行の仕掛け・既知の痕跡・未固定の Action はありません")
    return 0


if __name__ == "__main__":
    sys.exit(main())
