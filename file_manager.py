"""Safe shared file manager for Phone-to-Laptop Bridge."""

import os
import re
from pathlib import Path, PureWindowsPath
from typing import Optional

MAX_UPLOAD_BYTES = 100 * 1024 * 1024  # 100 MB

_ILLEGAL_WIN_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_DRIVE_PREFIX = re.compile(r"^[A-Za-z]:")
_RESERVED_WIN_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def get_default_shared_dir() -> str:
    return os.environ.get("BRIDGE_SHARED_DIR") or os.path.join(
        os.path.expanduser("~"), "Downloads", "PhoneBridge"
    )


def _sanitize_filename(filename: str) -> str:
    if not filename or "\x00" in filename:
        raise ValueError("Invalid filename")

    # Take basename across both POSIX and Windows separators
    name = filename.replace("\\", "/").split("/")[-1]
    name = _ILLEGAL_WIN_CHARS.sub("", name).strip().rstrip(".")

    if not name or name in (".", ".."):
        raise ValueError("Invalid filename")

    stem, suffix = os.path.splitext(name)
    if stem.upper() in _RESERVED_WIN_NAMES:
        name = f"_{name}"

    # Keep filename reasonably bounded for filesystem limits
    if len(name) > 200:
        stem, suffix = os.path.splitext(name)
        name = f"{stem[: 200 - len(suffix)]}{suffix}"

    return name


class FileManager:
    """Manages uploads, listings, downloads, and deletions inside a sandboxed root."""

    def __init__(self, root_dir: Optional[str] = None):
        self._explicit_root = Path(root_dir) if root_dir is not None else None

    @property
    def root_dir(self) -> Path:
        if self._explicit_root is not None:
            return self._explicit_root
        return Path(get_default_shared_dir())

    def _ensure_root(self) -> Path:
        root = self.root_dir
        root.mkdir(parents=True, exist_ok=True)
        return root.resolve()

    def resolve_safe_path(self, rel_path: str) -> Path:
        root_resolved = self._ensure_root()

        if rel_path is None:
            raise ValueError("Invalid path")
        if "\x00" in rel_path:
            raise ValueError("Invalid path")

        cleaned = rel_path.strip()
        if not cleaned or cleaned == ".":
            return root_resolved

        # Reject absolute paths, UNC paths, and Windows drive-letter paths
        if (
            cleaned.startswith(("/", "\\"))
            or os.path.isabs(cleaned)
            or _DRIVE_PREFIX.match(cleaned)
            or PureWindowsPath(cleaned).is_absolute()
            or bool(PureWindowsPath(cleaned).drive)
        ):
            raise ValueError("Invalid path")

        # Reject any '..' traversal segment across both separator styles
        parts = [p for p in re.split(r"[\\/]+", cleaned) if p]
        if any(part == ".." for part in parts):
            raise ValueError("Invalid path")

        candidate = (root_resolved / Path(*parts)).resolve()
        try:
            candidate.relative_to(root_resolved)
        except ValueError as exc:
            raise ValueError("Invalid path") from exc

        return candidate

    def _metadata(self, path: Path, root_resolved: Path) -> dict:
        stat = path.stat()
        is_dir = path.is_dir()
        return {
            "name": path.name,
            "rel_path": path.relative_to(root_resolved).as_posix(),
            "size": 0 if is_dir else stat.st_size,
            "modified": stat.st_mtime,
            "is_dir": is_dir,
        }

    def list_files(self, subpath: str = "") -> list[dict]:
        root_resolved = self._ensure_root()
        target = self.resolve_safe_path(subpath)

        if not target.exists():
            raise FileNotFoundError("Directory not found")
        if not target.is_dir():
            raise ValueError("Path is not a directory")

        entries: list[dict] = []
        for entry in target.iterdir():
            # Skip symlinks escaping root
            try:
                entry.resolve().relative_to(root_resolved)
            except ValueError:
                continue
            try:
                entries.append(self._metadata(entry, root_resolved))
            except OSError:
                continue

        entries.sort(key=lambda item: (not item["is_dir"], item["name"].lower()))
        return entries

    def save_upload(self, filename: str, data: bytes) -> dict:
        if len(data) > MAX_UPLOAD_BYTES:
            raise ValueError(
                f"File too large: exceeds maximum upload size of {MAX_UPLOAD_BYTES} bytes"
            )

        root_resolved = self._ensure_root()
        safe_name = _sanitize_filename(filename)

        stem, suffix = os.path.splitext(safe_name)
        dest = root_resolved / safe_name
        counter = 1
        while dest.exists():
            dest = root_resolved / f"{stem} ({counter}){suffix}"
            counter += 1

        dest.write_bytes(data)
        return self._metadata(dest, root_resolved)

    def get_file_path(self, rel_path: str) -> Path:
        if not rel_path or not rel_path.strip():
            raise ValueError("Invalid path")
        root_resolved = self._ensure_root()
        target = self.resolve_safe_path(rel_path)

        if target == root_resolved:
            raise ValueError("Invalid path")
        if not target.exists():
            raise FileNotFoundError("File not found")
        if not target.is_file():
            raise ValueError("Path is not a file")

        return target

    def delete_file(self, rel_path: str) -> bool:
        if not rel_path or not rel_path.strip():
            raise ValueError("Invalid path")
        root_resolved = self._ensure_root()
        target = self.resolve_safe_path(rel_path)

        if target == root_resolved:
            raise ValueError("Invalid path")
        if not target.exists():
            raise FileNotFoundError("File not found")
        if target.is_dir() or not target.is_file():
            raise ValueError("Cannot delete directories")

        target.unlink()
        return True
