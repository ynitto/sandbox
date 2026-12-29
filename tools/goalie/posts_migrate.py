"""Explicit, local migration of legacy aggregate comments to frontmatter.

Normal goalie ingestion remains read-only. No new files or copies of posts are
created except a same-directory temporary file for atomic replacement.
"""
from __future__ import annotations

import argparse
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile

import posts


def _unique_json(value):
    if isinstance(value, posts._JsonPairs):
        result = {}
        for key, entry in value:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = _unique_json(entry)
        return result
    if isinstance(value, list):
        return [_unique_json(entry) for entry in value]
    return value


def _read_record(path, root, header, body, place):
    reader = posts._FileReader()
    posts._read_posts(path, root, place, reader, header, io.StringIO(body))
    return reader.record()


def convert(data: bytes, path: Path, root: Path) -> bytes | None:
    """Return a complete replacement, None for unrelated/already migrated data.

    Refuse ambiguity instead of guessing. The old and new read paths must
    produce identical effective records, including all hashes and identities.
    """
    bom = data.startswith(b"\xef\xbb\xbf")
    text = data.decode("utf-8-sig")
    if "\r" in text:
        if "\r" in text.replace("\r\n", "") or "\n" in text.replace("\r\n", ""):
            raise ValueError("mixed newline")
        newline = "\r\n"
        text = text.replace("\r\n", "\n")
    else:
        newline = "\n"
    posts._check_text(text)
    raw, body = posts.parse_frontmatter(text, strict_visibility=True)
    meta = posts._normalize(raw)
    if "posts" in meta:
        # Already migrated; validate structurally without changing its body.
        if not posts._front_sections(meta, body)[1]:
            raise ValueError("invalid frontmatter posts")
        return None
    lines, starts, valid = posts._comment_starts(body)
    if not starts:
        return None
    if not raw or "id" in meta or posts._sections(body) or not valid or not _closed_fences(lines):
        raise ValueError("ambiguous format")
    if any(not meta.get(key) for key in posts.FILE_KEYS) or meta.get("schema_version") not in posts.SCHEMA_VERSIONS:
        raise ValueError("invalid frontmatter")
    if meta.get("count", str(len(starts))) != str(len(starts)):
        raise ValueError("count mismatch")
    # Preserve original header text and unrecognized metadata, without writing
    # a second declaration or discarding attributes. Normalize known aliases.
    records = []
    for _, cursor, _, fields in starts:
        match = posts.POST_COMMENT.fullmatch(lines[cursor - 1])
        obj = _unique_json(json.loads(match[1], object_pairs_hook=posts._JsonPairs,
                                      parse_constant=posts._invalid_json_constant))
        record = {}
        for key, value in obj.items():
            normalized = posts._key(key)
            normalized = posts.COMMENT_ALIASES.get(normalized, normalized)
            canonical = normalized if normalized in posts.POST_KEYS + posts.VERSION_KEYS + ("to",) else key
            if canonical in record:
                raise ValueError("duplicate alias")
            if canonical == "id" and type(value) is int:
                value = str(value)
            record[canonical] = value
        if not fields.get("id"):
            raise ValueError("missing id")
        records.append(record)
    if len({fields.get("id") for _, _, _, fields in starts}) != len(starts):
        raise ValueError("duplicate post id")
    # No count in old comment format: migration can add it only after checking
    # every explicitly marked record and the round trip. Never guess an ID.
    prefix = text[:len(text) - len(body)]
    header = prefix.splitlines(keepends=True)
    if len(header) < 2:
        raise ValueError("missing frontmatter")
    addition = ""
    if "count" not in meta:
        addition += f"count: {len(starts)}\n"
    old_header = "".join(header[:-1]) + addition + header[-1]
    addition += "posts: " + json.dumps(records, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n"
    new_header = "".join(header[:-1]) + addition + header[-1]
    if len(new_header.encode("utf-8")) > posts.HEADER_BYTES or len(new_header.splitlines()) > posts.HEADER_LINES:
        raise ValueError("header exceeds limit")
    output = lines[:starts[0][0]]
    for i, (start, cursor, title, _) in enumerate(starts, 1):
        end = starts[i][0] if i < len(starts) else len(lines)
        output.append(f"## [post:{i}]" + (" " + title if title else ""))
        output.extend(lines[cursor:end])
    new_body = "\n".join(output)
    old_meta, _ = posts.parse_frontmatter(old_header, strict_visibility=True)
    new_meta, _ = posts.parse_frontmatter(new_header, strict_visibility=True)
    before = _read_record(path, root, old_meta, body, "private")
    after = _read_record(path, root, new_meta, new_body, "private")
    if (sum(op[0] == "item" for op in before["ops"]) != len(starts) or
            any(op[0] == "warn" for op in before["ops"]) or before != after):
        raise ValueError("roundtrip differs")
    if _read_record(path, root, old_meta, body, "public") != _read_record(path, root, new_meta, new_body, "public"):
        raise ValueError("sharing differs")
    replacement = (new_header + new_body).replace("\n", newline).encode("utf-8")
    return (b"\xef\xbb\xbf" if bom else b"") + replacement


def _closed_fences(lines):
    fence = ""
    for line in lines:
        match = posts.FENCE.match(line)
        if not match:
            continue
        if fence:
            if match[1][0] == fence[0] and len(match[1]) >= len(fence) and not match[2].strip():
                fence = ""
        elif not (match[1][0] == "`" and "`" in match[2]):
            fence = match[1]
    return not fence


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
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".goalie-migrate-", delete=False) as stream:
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


def migrate_tree(path, *, apply=False):
    """Scan the selected folder recursively; return counts, or None for an invalid root."""
    root = Path(os.path.abspath(path))
    if not _safe(root) or not root.is_dir():
        print("posts migrate: フォルダが無効かリンクです", file=sys.stderr)
        return None
    changed = skipped = held = 0
    def scan_error(_):
        nonlocal held
        held += 1
    for path in _paths(root, scan_error):
        try:
            identity = path.stat()
            if identity.st_nlink != 1:
                raise ValueError("linked file")
            original = path.read_bytes()
            replacement = convert(original, path, root)
            if replacement is None:
                skipped += 1
                continue
            if apply:
                _replace(path, original, replacement, identity)
            changed += 1
        except (OSError, ValueError, UnicodeError, RecursionError):
            # Do not print file names or post contents; aggregates may be private.
            held += 1
    print(f"{'変換済み' if apply else '変換候補'}: {changed} / 対象外・移行済み: {skipped} / 保留: {held}")
    return changed, skipped, held


def main(argv=None):
    parser = argparse.ArgumentParser(prog="goalie posts migrate", description="HTML投稿コメントをfrontmatterへ移行（既定は確認のみ）")
    parser.add_argument("--dir", "--path", dest="path", required=True, help="集約Markdownの親フォルダ（ハブではない）")
    parser.add_argument("--apply", action="store_true", help="取得・集約の実行を止めたうえで、同じファイルを原子的に置換")
    args = parser.parse_args(argv)
    result = migrate_tree(args.path, apply=args.apply)
    return int(result is None or result[2] > 0)
