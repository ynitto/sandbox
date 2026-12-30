"""Explicit local Markdown normalization: UTF-8 BOM, LF and safe terminal fences.

Do not rewrite aggregate metadata or infer boundaries for unterminated fences.
Only an unambiguous final fence may receive its matching closing marker.
Normal ingestion never modifies source files.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import stat
import sys
import tempfile

import posts


class FenceHeld(ValueError):
    """閉じる位置を安全に決められないため、ファイル全体を変更しない。"""


def _normalize(data: bytes) -> tuple[bytes | None, bool]:
    # UTF-8 以外・バイナリらしいファイルは推測で変換しない。
    text = data.decode("utf-8-sig")
    posts._check_text(text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    start = 0
    if lines and lines[0].strip() == "---":
        # frontmatter 内の文字列をコードフェンスと見なさない。属性の値には触れない。
        end = next((n for n in range(1, min(len(lines), posts.HEADER_LINES))
                    if lines[n].strip() in ("---", "...")), None)
        if end is None or len("\n".join(lines[:end + 1]).encode("utf-8")) > posts.HEADER_BYTES:
            if posts._unclosed_fence(lines):
                raise FenceHeld("冒頭の frontmatter の終端が確認できない")
            replacement = text.encode("utf-8")
            return (None if replacement == data else replacement), False
        start = end + 1

    state = posts._markdown_state(lines[start:])
    if state.comment_problem:
        number = state.nested_post if state.nested_post is not None else state.comment
        raise FenceHeld(f"HTMLコメントの境界が不明（{start + number + 1} 行）")
    opening = state.fence
    if opening is not None:
        offset, marker = opening
        number = start + offset
        # 未終端フェンスの中に次の投稿境界となり得る行があるとき、引用の例か実投稿かは判断できない。
        # count やメタデータを書き換えたり、次の投稿の直前に勝手に閉じ記号を挿入したりしない。
        for n in range(number + 1, len(lines)):
            line = lines[n]
            if (posts.POST_COMMENT_START.match(line) or posts.FRONT_SECTION.fullmatch(line)
                    or (posts.SECTION.match(line) and n + 1 < len(lines) and posts._attribute(lines[n + 1]))):
                raise FenceHeld(f"投稿境界の候補あり（開始 {number + 1} 行、候補 {n + 1} 行）")
        text += ("" if text.endswith("\n") else "\n") + marker + "\n"
    replacement = text.encode("utf-8")
    return (None if replacement == data else replacement), opening is not None


def normalize(data: bytes) -> bytes | None:
    return _normalize(data)[0]


def _linked(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return True
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def _safe(path: Path) -> bool:
    return all(not _linked(p) for p in (path, *path.parents))


def _paths(root, onerror):
    # Unlike a general scan, never traverse junctions (including ones pointing
    # back inside root) or hidden/credential-like paths. No escaping root.
    for folder, dirs, files in os.walk(root, followlinks=False, onerror=onerror):
        folder = Path(folder)
        if not _safe(folder):
            dirs[:] = []
            continue
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not posts._private(d)
                         and not _linked(folder / d))
        for name in sorted(files):
            path = folder / name
            if name.lower().endswith(".md") and not name.startswith(".") and not posts._private(name) and _safe(path):
                yield path


def _replace(path: Path, original: bytes, replacement: bytes, identity):
    temp = None
    uncertain = False
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".goalie-normalize-", delete=False) as stream:
            temp = Path(stream.name)
            stream.write(replacement)
            stream.flush()
            os.fsync(stream.fileno())
        if os.name != "nt":
            current = temp.stat()
            if (current.st_uid, current.st_gid) != (identity.st_uid, identity.st_gid):
                os.chown(temp, identity.st_uid, identity.st_gid)
            if hasattr(os, "listxattr"):
                # In particular POSIX ACLs, when available. Stop on failure.
                original_attrs = {key: os.getxattr(path, key) for key in os.listxattr(path)}
                for key in set(os.listxattr(temp)) - original_attrs.keys():
                    os.removexattr(temp, key)
                for key, value in original_attrs.items():
                    os.setxattr(temp, key, value)
        os.chmod(temp, stat.S_IMODE(identity.st_mode))
        if os.name != "nt" and hasattr(os, "listxattr"):
            if {key: os.getxattr(temp, key) for key in os.listxattr(temp)} != original_attrs:
                raise ValueError("file attributes differ")
        def key(info):
            return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_mode, info.st_nlink)
        if not _safe(path) or key(path.stat()) != key(identity) or path.read_bytes() != original or key(path.stat()) != key(identity):
            raise ValueError("source changed")
        if os.name == "nt":
            # ReplaceFileW preserves destination ACLs; do not ignore ACL errors
            # or fall back to an operation that loses file-specific ACLs.
            import ctypes
            replace = ctypes.WinDLL("kernel32", use_last_error=True).ReplaceFileW
            replace.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_wchar_p,
                                ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p]
            replace.restype = ctypes.c_int
            if not replace(str(path), str(temp), None, 0, None, None):
                uncertain = True
                raise ctypes.WinError(ctypes.get_last_error())
        else:
            os.replace(temp, path)
    finally:
        if temp is not None and not uncertain and path.exists():
            temp.unlink(missing_ok=True)


def normalize_tree(path, *, apply=False, details=False):
    """Scan the selected folder recursively; return counts, or None for an invalid root."""
    root = Path(os.path.abspath(path))
    if not _safe(root) or not root.is_dir():
        print("posts normalize: フォルダが無効かリンクです", file=sys.stderr)
        return None
    changed = skipped = held = fence_changed = fence_held = 0
    def scan_error(_):
        nonlocal held
        held += 1
    for path in _paths(root, scan_error):
        try:
            identity = path.stat()
            if not stat.S_ISREG(identity.st_mode) or identity.st_nlink != 1:
                raise ValueError("linked file")
            original = path.read_bytes()
            replacement, fence = _normalize(original)
            if replacement is None:
                skipped += 1
                continue
            if apply:
                _replace(path, original, replacement, identity)
            changed += 1
            fence_changed += int(fence)
        except FenceHeld as error:
            held += 1
            fence_held += 1
            if details:
                print(f"  {str(path.relative_to(root))!r}: {error}")
        except (OSError, ValueError, UnicodeError, RecursionError):
            # Do not print file names or post contents; aggregates may be private.
            held += 1
    print(f"{'変換済み' if apply else '変換候補'}: {changed} / 対象外・変換不要: {skipped} / 保留: {held}")
    print(f"コードフェンス{'補完済み' if apply else '補完候補'}: {fence_changed} / コードフェンス保留: {fence_held}")
    return changed, skipped, held


def main(argv=None):
    parser = argparse.ArgumentParser(prog="goalie posts normalize", description="UTF-8 BOM除去・LF統一・安全な終端コードフェンス補完（既定は確認のみ、投稿属性は変更しない）")
    parser.add_argument("--dir", "--path", dest="path", required=True, help="集約Markdownの親フォルダ（ハブではない）")
    parser.add_argument("--apply", action="store_true", help="取得・集約の実行を止めたうえで、同じファイルを原子的に置換")
    parser.add_argument("--details", action="store_true", help="保留したコードフェンスの相対パスと理由を端末に表示（本文は表示しない）")
    args = parser.parse_args(argv)
    result = normalize_tree(args.path, apply=args.apply, details=args.details)
    return int(result is None or result[2] > 0)
