from __future__ import annotations

import re
import stat
from pathlib import Path

from .errors import BlockedError, IntegrityError

FORBIDDEN_NAMES = {
    "credentials.json",
    "id_token",
    "access_token",
    "refresh_token",
}
UUID_RE = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")


def assert_no_traversal(path: Path, root: Path) -> Path:
    if ".." in path.parts:
        raise BlockedError(f"path traversal rejected: {path}")
    resolved = path.resolve()
    if not resolved.is_relative_to(root.resolve()):
        raise BlockedError(f"path escapes allowed root: {path}")
    return resolved


def assert_regular_file(path: Path) -> None:
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError as exc:
        raise BlockedError(f"expected regular file: {path}") from exc
    if stat.S_ISLNK(mode):
        raise BlockedError(f"symlink rejected: {path}")
    if not stat.S_ISREG(mode):
        raise BlockedError(f"non-regular file rejected: {path}")


def assert_not_credential(path: Path) -> None:
    name = path.name.lower()
    if name in FORBIDDEN_NAMES or name.startswith("auth.json"):
        raise BlockedError(f"credential file must not be copied or read: {path.name}")


def assert_safe_permissions(path: Path) -> None:
    if path.stat().st_mode & stat.S_IWOTH:
        raise BlockedError(f"world-writable path rejected: {path}")


def require_uuid(value: str) -> str:
    if not UUID_RE.fullmatch(value or ""):
        raise IntegrityError(f"invalid session UUID: {value}")
    return value.lower()


def check_path(home: Path, path: Path) -> None:
    assert_no_traversal(path, home)
    relative = path.relative_to(home)
    if any((home / part).is_symlink() for part in (relative, *relative.parents)):
        raise BlockedError(f"session path crosses a symlink: {path}")
    if path.exists():
        assert_regular_file(path)
        assert_safe_permissions(path)
