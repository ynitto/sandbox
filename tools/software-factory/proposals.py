"""Factory records for the local goalie proposals approval queue."""

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import tempfile


def proposal_from_result(body, ident, received_at):
    if body.strip() == "NO_PROPOSAL":
        return None
    value = json.loads(body)
    if not isinstance(value, dict) or set(value) != {"title", "why", "file"}:
        raise ValueError("提案の形式が不正です")
    for key, limit in (("title", 150), ("why", 4000), ("file", 300)):
        if not isinstance(value[key], str) or not value[key].strip() or len(value[key]) > limit:
            raise ValueError("提案の項目が不正です")
    if any(char in value["title"] + value["file"] for char in "\r\n\x00"):
        raise ValueError("提案のタイトルまたは出典が不正です")
    source = PurePosixPath(value["file"])
    if (source.is_absolute() or source == PurePosixPath(".") or ".." in source.parts
            or ":" in value["file"] or "\\" in value["file"]
            or "<!-- factory:" in value["why"]):
        raise ValueError("提案の出典または本文が不正です")
    return dict(id=ident, title=value["title"].strip(), why=value["why"].strip(),
                size="small", risk="low", suggested_route="one-shot", status="pending",
                received_at=received_at, decision=None, signal_ids=[],
                evidence=[{"source_path": source.as_posix(), "locations": ["提案元ファイル"]}])


def proposal_digest(row):
    fields = ("id", "title", "why", "size", "risk", "suggested_route", "received_at",
              "signal_ids", "evidence")
    raw = json.dumps({key: row.get(key) for key in fields}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class ProposalQueue:
    def __init__(self, directory: Path):
        self.directory = directory
        self.folder = directory / ".goalie" / "discovery" / "proposals"

    def initialized(self):
        if (self.directory / ".goalie" / "workspace.json").is_file():
            return True
        try:
            return isinstance(json.loads((self.directory / "state.json").read_text(encoding="utf-8")), dict)
        except (FileNotFoundError, ValueError):
            return False

    def _path(self, ident):
        if self.folder.resolve() != self.folder:
            raise ValueError("提案キューにシンボリックリンクは使えません")
        path = self.folder / f"{ident}.json"
        if path.is_symlink():
            raise ValueError("提案ファイルにシンボリックリンクは使えません")
        return path

    def read(self, ident):
        try:
            return json.loads(self._path(ident).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None

    def publish(self, row):
        path = self._path(row["id"])
        existing = self.read(row["id"])
        if existing is not None:
            if proposal_digest(existing) != proposal_digest(row):
                raise ValueError("既存の提案の内容が一致しません")
            return
        if not self.initialized():
            raise ValueError("承認用 goalie フォルダを初期化してください")
        path.parent.mkdir(parents=True, exist_ok=True)
        stream = tempfile.NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False)
        temp = Path(stream.name)
        try:
            with stream:
                json.dump(row, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            temp.replace(path)
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
