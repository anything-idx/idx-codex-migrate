"""Hashing and JSONL integrity checks. Never logs conversation content."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .errors import IntegrityError
from .security import assert_not_credential, assert_regular_file


def sha256_file(path: Path) -> str:
    assert_regular_file(path)
    assert_not_credential(path)
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_jsonl(path: Path) -> dict:
    """Validate JSONL structure and return non-sensitive counters.

    Conversation text, tool outputs, and tokens are not returned.
    """
    assert_regular_file(path)
    assert_not_credential(path)
    lines = 0
    records = 0
    types: dict[str, int] = {}
    session_meta = None
    try:
        with path.open("r", encoding="utf-8") as handle:
            for line_no, raw in enumerate(handle, start=1):
                if raw.strip() == "":
                    continue
                lines += 1
                try:
                    item = json.loads(raw)
                except json.JSONDecodeError as exc:
                    raise IntegrityError(
                        f"corrupted JSONL at line {line_no} in {path.name}"
                    ) from exc
                if not isinstance(item, dict):
                    raise IntegrityError(
                        f"JSONL line {line_no} is not an object in {path.name}"
                    )
                records += 1
                kind = str(item.get("type") or "unknown")
                types[kind] = types.get(kind, 0) + 1
                if kind == "session_meta" and session_meta is None:
                    payload = item.get("payload")
                    if isinstance(payload, dict):
                        session_meta = {
                            "id": payload.get("id"),
                            "cwd": payload.get("cwd"),
                            "originator": payload.get("originator"),
                            "cli_version": payload.get("cli_version"),
                            "model_provider": payload.get("model_provider"),
                            "history_mode": payload.get("history_mode"),
                            "account_scoped": payload.get("account_scoped"),
                            "has_creator_user_id": bool(payload.get("creator_user_id")),
                            "has_creator_account_id": bool(payload.get("creator_account_id")),
                            "has_history_base": "history_base" in payload
                            and payload.get("history_base") not in (None, "", {}),
                            "forked_from_id": payload.get("forked_from_id"),
                        }
    except UnicodeDecodeError as exc:
        raise IntegrityError(f"JSONL is not valid UTF-8: {path.name}") from exc
    if records == 0:
        raise IntegrityError(f"JSONL has no records: {path.name}")
    if session_meta is None:
        raise IntegrityError(f"JSONL has no session_meta record: {path.name}")
    return {
        "lines": lines,
        "records": records,
        "types": types,
        "session_meta": session_meta,
    }


def assert_same_hash(path: Path, expected: str) -> str:
    actual = sha256_file(path)
    if actual != expected:
        raise IntegrityError(f"SHA256 mismatch for {path.name}")
    return actual


def _is_byte_prefix(prefix: Path, full: Path) -> bool:
    prefix_size = prefix.stat().st_size
    if full.stat().st_size < prefix_size:
        return False
    remaining = prefix_size
    with prefix.open("rb") as left, full.open("rb") as right:
        while remaining:
            chunk = left.read(min(1024 * 1024, remaining))
            other = right.read(len(chunk))
            if chunk != other:
                return False
            remaining -= len(chunk)
    return True


def rollout_relation(source: Path, dest: Path) -> str:
    """Compare two rollout files without returning conversation content."""
    assert_regular_file(source)
    assert_regular_file(dest)
    source_size = source.stat().st_size
    dest_size = dest.stat().st_size
    if source_size == dest_size and sha256_file(source) == sha256_file(dest):
        return "equal"
    if dest_size < source_size and _is_byte_prefix(dest, source):
        return "fast_forward"
    if source_size < dest_size and _is_byte_prefix(source, dest):
        return "destination_newer"
    return "conflict"
