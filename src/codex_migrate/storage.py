from __future__ import annotations

import json
import os
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from .errors import BlockedError
from .integrity import CHUNK_SIZE


def fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _create_private(path: Path) -> int:
    return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)


def copy_private(source: Path, destination: Path) -> None:
    with source.open("rb") as src, os.fdopen(_create_private(destination), "wb") as dst:
        shutil.copyfileobj(src, dst, CHUNK_SIZE)
        dst.flush()
        info = os.fstat(src.fileno())
        os.utime(dst.fileno(), ns=(info.st_atime_ns, info.st_mtime_ns))
        os.fsync(dst.fileno())


@contextmanager
def staged_copy(source: Path, destination: Path) -> Iterator[Path]:
    staging = destination.with_name(f".{destination.name}.codex-migrate")
    staging.unlink(missing_ok=True)
    try:
        copy_private(source, staging)
        yield staging
    finally:
        staging.unlink(missing_ok=True)


def publish_new(staging: Path, destination: Path) -> None:
    try:
        os.link(staging, destination, follow_symlinks=False)
    except FileExistsError as exc:
        raise BlockedError("destination file already exists") from exc


def write_json_atomic(path: Path, payload: dict | list) -> None:
    staging = path.with_name(f".{path.name}.tmp")
    staging.unlink(missing_ok=True)
    try:
        with os.fdopen(_create_private(staging), "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(staging, path)
    finally:
        staging.unlink(missing_ok=True)
    fsync_directory(path.parent)
