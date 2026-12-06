"""Restricted, non-overwriting UTF-8 exports. Paths never come from the model."""
from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import quote

from app.errors import AppError
from app.storage import validate_session_id


class FileSandbox:
    ALLOWED_SUFFIXES = {".txt", ".md", ".json", ".csv"}
    RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{x}" for x in range(1, 10)), *(f"LPT{x}" for x in range(1, 10))}

    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _directory(self, session_id: str) -> Path:
        validate_session_id(session_id)
        directory = self.root / session_id
        if not directory.resolve().is_relative_to(self.root) or directory.is_symlink():
            raise AppError("invalid_path", "导出目录不可用。")
        return directory

    def resolve_file(self, session_id: str, filename: str) -> Path:
        if (
            not filename or len(filename) > 160 or filename != filename.strip()
            or any(char in filename for char in '/\\:*?"<>|')
            or any(ord(char) < 32 for char in filename)
            or filename.endswith((".", " ")) or filename in {".", ".."}
            or Path(filename).stem.upper().split(".")[0] in self.RESERVED
            or Path(filename).suffix.lower() not in self.ALLOWED_SUFFIXES
        ):
            raise AppError("invalid_filename", "文件名仅支持单个 .md、.txt、.json、.csv 文件，不能包含路径或特殊字符。")
        directory = self._directory(session_id)
        target = directory / filename
        if not target.resolve().is_relative_to(directory.resolve()) or target.is_symlink():
            raise AppError("invalid_path", "文件路径超出当前会话导出目录。")
        return target

    def write_file(self, session_id: str, filename: str, content: str) -> dict:
        if not isinstance(content, str) or not content.strip():
            raise AppError("empty_file", "不能保存空文件。")
        data = content.encode("utf-8")
        if len(data) > 2 * 1024 * 1024:
            raise AppError("file_too_large", "导出文件不能超过 2 MB。", 413)
        target = self.resolve_file(session_id, filename)
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            with target.open("x", encoding="utf-8", newline="") as handle:
                handle.write(content)
        except FileExistsError:
            raise AppError("file_exists", "同名文件已存在，请换一个文件名。", 409) from None
        return self._metadata(session_id, target)

    @staticmethod
    def download_url(session_id: str, filename: str) -> str:
        return f"/api/files/{session_id}/{quote(filename)}"

    def _metadata(self, session_id: str, path: Path) -> dict:
        return {
            "filename": path.name, "size": path.stat().st_size,
            "download_url": self.download_url(session_id, path.name),
        }

    def list_files(self, session_id: str) -> list[dict]:
        directory = self._directory(session_id)
        if not directory.exists():
            return []
        return [self._metadata(session_id, path) for path in sorted(directory.iterdir())
                if path.is_file() and not path.is_symlink() and path.suffix.lower() in self.ALLOWED_SUFFIXES]
