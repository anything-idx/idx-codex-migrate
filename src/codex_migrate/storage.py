from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from .errors import BlockedError, IntegrityError
from .rollout import CHUNK_SIZE, open_rollout, rollout_sha256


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
        while chunk := src.read(CHUNK_SIZE):
            dst.write(chunk)
        dst.flush()
        os.fsync(dst.fileno())
    _copy_times(source, destination)


def _copy_times(source: Path, destination: Path) -> None:
    info = source.stat()
    os.utime(destination, ns=(info.st_atime_ns, info.st_mtime_ns))


def _write_plain(source: Path, staging: Path, expected: str) -> None:
    digest = hashlib.sha256()
    with open_rollout(source) as src, os.fdopen(_create_private(staging), "wb") as dst:
        while chunk := src.read(CHUNK_SIZE):
            digest.update(chunk)
            dst.write(chunk)
        dst.flush()
        os.fsync(dst.fileno())
    if digest.hexdigest() != expected:
        raise IntegrityError(f"SHA256 mismatch for {source.name}")
    _copy_times(source, staging)


@contextmanager
def _staging_file(destination: Path) -> Iterator[Path]:
    staging = destination.with_name(f".{destination.name}.codex-migrate")
    staging.unlink(missing_ok=True)
    try:
        yield staging
    finally:
        staging.unlink(missing_ok=True)


@contextmanager
def staged_rollout(source: Path, destination: Path, expected: str) -> Iterator[Path]:
    with _staging_file(destination) as staging:
        _write_plain(source, staging, expected)
        if rollout_sha256(staging) != expected:
            raise IntegrityError(f"SHA256 mismatch for {staging.name}")
        yield staging


@contextmanager
def staged_file(source: Path, destination: Path) -> Iterator[Path]:
    with _staging_file(destination) as staging:
        copy_private(source, staging)
        yield staging


def publish_new(staging: Path, destination: Path) -> None:
    try:
        os.link(staging, destination, follow_symlinks=False)
    except FileExistsError as exc:
        raise BlockedError("destination file already exists") from exc


def write_json_atomic(path: Path, payload: dict | list) -> None:
    with _staging_file(path) as staging:
        with os.fdopen(_create_private(staging), "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(staging, path)
    fsync_directory(path.parent)
