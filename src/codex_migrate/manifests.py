from __future__ import annotations

import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .errors import IntegrityError
from .paths import RuntimePaths
from .storage import write_json_atomic

MIGRATION_ID_RE = re.compile(r"\d{8}T\d{6}Z-[0-9a-f]{8}")
REQUIRED_TEXT = ("destination_home", "session_uuid", "status")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_migration_id() -> str:
    return f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:8]}"


def _manifest_path(paths: RuntimePaths, migration_id: str) -> Path:
    if not MIGRATION_ID_RE.fullmatch(migration_id):
        raise IntegrityError(f"invalid migration ID: {migration_id}")
    return paths.migration_dir / f"{migration_id}.json"


def save_manifest(paths: RuntimePaths, manifest: dict) -> None:
    write_json_atomic(_manifest_path(paths, manifest["migration_id"]), manifest)


def load_manifest(paths: RuntimePaths, migration_id: str) -> dict:
    path = _manifest_path(paths, migration_id)
    if not path.is_file():
        raise IntegrityError(f"migration manifest not found: {migration_id}")
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
        valid = (
            manifest["migration_id"] == migration_id
            and all(isinstance(manifest[key], str) for key in REQUIRED_TEXT)
            and isinstance(manifest["rollouts"][0]["sha256"], str)
        )
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise IntegrityError(f"migration manifest is corrupted: {migration_id}") from exc
    if not valid:
        raise IntegrityError(f"migration manifest is corrupted: {migration_id}")
    return manifest


def list_history(paths: RuntimePaths) -> list[dict]:
    items = []
    for path in sorted(paths.migration_dir.glob("*.json")):
        try:
            item = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            item = None
        if not isinstance(item, dict):
            item = {"migration_id": path.stem, "status": "UNREADABLE"}
        items.append(item)
    return items


def append_log(paths: RuntimePaths, message: str) -> None:
    log_path = paths.log_dir / "codex-migrate.log"
    descriptor = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(descriptor, "a", encoding="utf-8") as handle:
        handle.write(f"{utc_now()} {message}\n")
