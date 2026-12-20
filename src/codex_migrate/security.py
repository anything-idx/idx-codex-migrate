"""Path, permission, and credential safety checks."""

from __future__ import annotations

import os
import stat
from pathlib import Path

from .errors import BlockedError, IntegrityError

FORBIDDEN_NAMES = {
    "auth.json",
    "auth.json.bak",
    "credentials.json",
    "id_token",
    "access_token",
    "refresh_token",
}

UUID_RE_TEXT = r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"


def assert_no_traversal(path: Path, root: Path) -> Path:
    resolved_root = root.resolve()
    resolved = path.resolve()
    try:
        resolved.relative_to(resolved_root)
    except ValueError as exc:
        raise BlockedError(f"path escapes allowed root: {path}") from exc
    if ".." in path.parts:
        raise BlockedError(f"path traversal rejected: {path}")
    return resolved


def assert_regular_file(path: Path) -> None:
    if path.is_symlink():
        raise BlockedError(f"symlink rejected: {path}")
    if not path.is_file():
        raise BlockedError(f"expected regular file: {path}")
    mode = path.lstat().st_mode
    if not stat.S_ISREG(mode):
        raise BlockedError(f"non-regular file rejected: {path}")


def assert_not_credential(path: Path) -> None:
    name = path.name.lower()
    if name in FORBIDDEN_NAMES or name.startswith("auth.json"):
        raise BlockedError(f"credential file must not be copied or read: {path.name}")


def assert_safe_permissions(path: Path, *, directory: bool = False) -> None:
    info = path.stat()
    mode = stat.S_IMODE(info.st_mode)
    if mode & 0o002:
        raise BlockedError(f"world-writable path rejected: {path}")
    if directory and mode & 0o022:
        raise BlockedError(f"group/other-writable directory rejected: {path}")


def assert_owner_accessible(path: Path) -> None:
    if not os.access(path, os.R_OK):
        raise BlockedError(f"path is not readable: {path}")


def uuid_ok(value: str) -> bool:
    import re

    return bool(re.fullmatch(UUID_RE_TEXT, value or ""))


def require_uuid(value: str) -> str:
    if not uuid_ok(value):
        raise IntegrityError(f"invalid session UUID: {value}")
    return value.lower()


def safe_relative(path: Path, root: Path) -> str:
    resolved = assert_no_traversal(path, root)
    return str(resolved.relative_to(root.resolve()))


def chmod_sensitive_file(path: Path) -> None:
    os.chmod(path, 0o600)


def chmod_sensitive_dir(path: Path) -> None:
    os.chmod(path, 0o700)
