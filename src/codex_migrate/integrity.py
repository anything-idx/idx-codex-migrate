from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from pathlib import Path

from .errors import IntegrityError
from .security import assert_not_credential, assert_regular_file

CHUNK_SIZE = 1024 * 1024


def sha256_file(path: Path) -> str:
    assert_regular_file(path)
    assert_not_credential(path)
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def assert_same_hash(path: Path, expected: str) -> None:
    if sha256_file(path) != expected:
        raise IntegrityError(f"SHA256 mismatch for {path.name}")


def iter_records(path: Path, digest) -> Iterator[dict]:
    assert_regular_file(path)
    assert_not_credential(path)
    with path.open("rb") as handle:
        for line_no, raw in enumerate(handle, start=1):
            digest.update(raw)
            if not raw.strip():
                continue
            try:
                item = json.loads(raw.decode("utf-8"))
            except UnicodeDecodeError as exc:
                raise IntegrityError(f"JSONL is not valid UTF-8: {path.name}") from exc
            except (json.JSONDecodeError, RecursionError) as exc:
                raise IntegrityError(
                    f"corrupted JSONL at line {line_no} in {path.name}"
                ) from exc
            if not isinstance(item, dict):
                raise IntegrityError(f"JSONL line {line_no} is not an object in {path.name}")
            yield item


def _shares_prefix(left: Path, right: Path, size: int) -> bool:
    with left.open("rb") as one, right.open("rb") as two:
        while size:
            chunk = one.read(min(CHUNK_SIZE, size))
            if not chunk or chunk != two.read(len(chunk)):
                return False
            size -= len(chunk)
    return True


def rollout_relation(source: Path, dest: Path) -> str:
    assert_regular_file(source)
    assert_regular_file(dest)
    source_size = source.stat().st_size
    dest_size = dest.stat().st_size
    if not _shares_prefix(source, dest, min(source_size, dest_size)):
        return "conflict"
    if source_size == dest_size:
        return "equal"
    return "fast_forward" if dest_size < source_size else "destination_newer"
