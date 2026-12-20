from __future__ import annotations

import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .errors import IntegrityError
from .paths import RuntimePaths
from .rollout import RolloutFile
from .security import require_uuid
from .storage import write_json_atomic

SCHEMA = 2
MIGRATION_ID_RE = re.compile(r"\d{8}T\d{6}Z-[0-9a-f]{8}")
ROLLED_BACK = "ROLLED_BACK"
VERIFIED = "INTEGRITY_VERIFIED"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_migration_id() -> str:
    return f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:8]}"


def _checked_id(migration_id: str) -> str:
    if not MIGRATION_ID_RE.fullmatch(migration_id):
        raise IntegrityError(f"invalid migration ID: {migration_id}")
    return migration_id


def _manifest_path(paths: RuntimePaths, migration_id: str) -> Path:
    return paths.migration_dir / f"{_checked_id(migration_id)}.json"


def backup_directory(paths: RuntimePaths, migration_id: str) -> Path:
    return paths.backup_dir / _checked_id(migration_id)


def save_manifest(paths: RuntimePaths, manifest: dict) -> None:
    write_json_atomic(_manifest_path(paths, manifest["migration_id"]), manifest)


def _upgrade(manifest: dict) -> dict:
    rollout = manifest["rollouts"][0]
    destination = rollout["destination"]
    parsed = RolloutFile.parse(Path(destination))
    if parsed is None:
        raise ValueError("unknown rollout name")
    replaced = manifest.get("mode") == "fast_forward"
    backups = manifest.get("backup_references") or []
    common = next(
        (
            Path(item["backup"]).stat().st_size
            for item in backups
            if item["source"] == destination and Path(item["backup"]).is_file()
        ),
        0,
    )
    item = {
        "rollout_id": parsed.rollout_id,
        "action": "replace" if replaced else "create",
        "destination": destination,
        "sha256": rollout["sha256"],
        "common_bytes": common if replaced else 0,
        "previous_path": destination if replaced else None,
        "previous_sha256": manifest["previous_destination_sha256"] if replaced else None,
    }
    return manifest | {
        "schema": SCHEMA,
        "mode": manifest.get("mode") or "copy",
        "rollouts": [item],
        "updated_files": manifest.get("updated_files") or [],
        "selected_rollout": None,
        "pointer_changed": False,
        "backup_references": backups,
    }


def _valid_rollout(item: dict) -> bool:
    text = ["rollout_id", "destination", "sha256"]
    if item["action"] == "replace":
        text += ["previous_path", "previous_sha256"]
    return (
        item["action"] in ("create", "replace")
        and type(item["common_bytes"]) is int
        and all(isinstance(item[key], str) for key in text)
    )


def _valid_index(manifest: dict) -> bool:
    change = manifest.get("codex_index")
    if change is None:
        return True
    if (
        manifest["destination_tool"] != "codex"
        or manifest["source_tool"] not in ("grok", "claude")
        or manifest["selected_rollout"] is not None
        or len(manifest["rollouts"]) != 1
        or not isinstance(change["database"], str)
    ):
        return False
    for row in (change["selected"], change["previous"]):
        if row is not None and (
            not isinstance(row, list)
            or len(row) != 4
            or not isinstance(row[0], str)
            or any(field is not None and not isinstance(field, str) for field in row[1:])
        ):
            return False
    return change["selected"][0] == manifest["rollouts"][0]["destination"]


def _valid(manifest: dict, migration_id: str) -> bool:
    require_uuid(manifest["session_uuid"])
    pointer = manifest["selected_rollout"]
    return (
        manifest["migration_id"] == migration_id
        and manifest.get("destination_tool", "codex") in ("codex", "grok", "claude")
        and (
            manifest.get("destination_tool", "codex") == "codex"
            or (pointer is None and not manifest["pointer_changed"])
        )
        and isinstance(manifest["destination_home"], str)
        and isinstance(manifest["status"], str)
        and _valid_index(manifest)
        and all(_valid_rollout(item) for item in manifest["rollouts"])
        and all(isinstance(manifest[key], list) for key in ("created_files", "updated_files"))
        and all(
            isinstance(item["source"], str) and isinstance(item["backup"], str)
            for item in manifest["backup_references"]
        )
        and isinstance(manifest["pointer_changed"], bool)
        and (
            pointer is None
            or all(isinstance(pointer[key], str) for key in ("previous", "selected"))
        )
    )


def load_manifest(paths: RuntimePaths, migration_id: str) -> dict:
    path = _manifest_path(paths, migration_id)
    if not path.is_file():
        raise IntegrityError(f"migration manifest not found: {migration_id}")
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
        if manifest.get("schema", 1) == 1:
            manifest = _upgrade(manifest)
        valid = manifest["schema"] == SCHEMA and _valid(manifest, migration_id)
    except (ValueError, KeyError, IndexError, TypeError, AttributeError, IntegrityError) as exc:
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
