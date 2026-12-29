"""Explicit, local BOM and newline normalization of Markdown.

No parsing or rewriting of aggregate metadata, no changes to the source during
normal ingestion. Preserve all bytes except an initial UTF-8 BOM and CR/CRLF.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import stat
import sys
import tempfile

import posts


def normalize(data: bytes) -> bytes | None:
    # UTF-8 以外・バイナリらしいファイルは推測で変換しない。
    text = data.decode("utf-8-sig")
    posts._check_text(text)
    replacement = text.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")
    return None if replacement == data else replacement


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


def normalize_tree(path, *, apply=False):
    """Scan the selected folder recursively; return counts, or None for an invalid root."""
    root = Path(os.path.abspath(path))
    if not _safe(root) or not root.is_dir():
        print("posts normalize: フォルダが無効かリンクです", file=sys.stderr)
        return None
    changed = skipped = held = 0
    def scan_error(_):
        nonlocal held
        held += 1
    for path in _paths(root, scan_error):
        try:
            identity = path.stat()
            if not stat.S_ISREG(identity.st_mode) or identity.st_nlink != 1:
                raise ValueError("linked file")
            original = path.read_bytes()
            replacement = normalize(original)
            if replacement is None:
                skipped += 1
                continue
            if apply:
                _replace(path, original, replacement, identity)
            changed += 1
        except (OSError, ValueError, UnicodeError, RecursionError):
            # Do not print file names or post contents; aggregates may be private.
            held += 1
    print(f"{'変換済み' if apply else '変換候補'}: {changed} / 対象外・変換不要: {skipped} / 保留: {held}")
    return changed, skipped, held


def main(argv=None):
    parser = argparse.ArgumentParser(prog="goalie posts normalize", description="UTF-8 BOMを除去し改行をLFへ統一（既定は確認のみ、本文・属性には触れない）")
    parser.add_argument("--dir", "--path", dest="path", required=True, help="集約Markdownの親フォルダ（ハブではない）")
    parser.add_argument("--apply", action="store_true", help="取得・集約の実行を止めたうえで、同じファイルを原子的に置換")
    args = parser.parse_args(argv)
    result = normalize_tree(args.path, apply=args.apply)
    return int(result is None or result[2] > 0)
