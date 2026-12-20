"""Rollback files created or replaced by one migration."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from .backup import write_json_atomic
from .discovery import writer_lock_present
from .errors import BlockedError, IntegrityError
from .integrity import sha256_file
from .locking import MigrationLock, assert_destination_idle
from .migration import load_manifest, manifest_path
from .paths import RuntimePaths
from .security import assert_not_credential, assert_regular_file


def _backup_for(manifest: dict, destination: Path) -> Path | None:
    for item in manifest.get("backup_references") or []:
        if item.get("source") == str(destination) and item.get("backup"):
            return Path(item["backup"])
    return None


def plan_rollback(
    paths: RuntimePaths,
    migration_id: str,
    *,
    check_processes: bool = True,
) -> dict:
    manifest = load_manifest(paths, migration_id)
    reasons: list[str] = []
    status = "READY"
    if manifest.get("status") == "ROLLED_BACK":
        status = "BLOCKED"
        reasons.append("migration already rolled back")
    mode = manifest.get("mode") or "copy"
    created = [Path(item) for item in manifest.get("created_files") or []]
    updated = [Path(item) for item in manifest.get("updated_files") or []]
    expected = None
    rollouts = manifest.get("rollouts") or []
    if rollouts:
        expected = rollouts[0].get("sha256")
    previous = manifest.get("previous_destination_sha256")
    files = []
    targets = updated if mode == "fast_forward" else created
    for path in targets:
        assert_not_credential(path)
        record = {"path": str(path), "exists": path.exists(), "sha256": None, "action": "none"}
        if path.exists():
            assert_regular_file(path)
            digest = sha256_file(path)
            record["sha256"] = digest
            if expected and digest != expected:
                status = "BLOCKED"
                reasons.append(
                    "destination rollout changed after migration; automatic rollback refused"
                )
                record["action"] = "refuse"
            elif mode == "fast_forward":
                backup = _backup_for(manifest, path)
                if backup is None or not backup.is_file():
                    status = "BLOCKED"
                    reasons.append("fast-forward backup is missing")
                    record["action"] = "refuse"
                elif previous and sha256_file(backup) != previous:
                    status = "BLOCKED"
                    reasons.append("fast-forward backup hash mismatch")
                    record["action"] = "refuse"
                else:
                    record["action"] = "restore"
                    record["backup"] = str(backup)
            else:
                record["action"] = "delete"
        else:
            record["action"] = "already_absent"
        files.append(record)
    dest_home = manifest.get("destination_home")
    session_uuid = manifest.get("session_uuid")
    if dest_home and session_uuid and writer_lock_present(Path(dest_home), session_uuid):
        status = "BLOCKED"
        reasons.append("destination writer lock is present")
    if check_processes and dest_home:
        from .locking import destination_conflict_reasons

        conflict = destination_conflict_reasons(dest_home)
        if conflict:
            status = "BLOCKED"
            reasons.extend(conflict)
    return {
        "status": status,
        "reasons": reasons,
        "migration_id": migration_id,
        "manifest_status": manifest.get("status"),
        "mode": mode,
        "files": files,
        "limitations": [
            "Copy rollback removes only files created by this migration.",
            "Fast-forward rollback restores the destination bytes saved before the update.",
            "SQLite and session_index changes created later by native Codex are not edited.",
            "If Codex already rebuilt metadata after resume, report that leftover state.",
        ],
    }


def apply_rollback(
    paths: RuntimePaths,
    migration_id: str,
    *,
    check_processes: bool = True,
) -> dict:
    plan = plan_rollback(paths, migration_id, check_processes=check_processes)
    if plan["status"] != "READY":
        raise BlockedError("; ".join(plan["reasons"]) or "rollback blocked")
    manifest = load_manifest(paths, migration_id)
    with MigrationLock(paths):
        if check_processes and manifest.get("destination_home"):
            assert_destination_idle(manifest["destination_home"])
        for item in plan["files"]:
            path = Path(item["path"])
            if item["action"] == "delete":
                current = sha256_file(path)
                if item["sha256"] != current:
                    raise IntegrityError("destination changed during rollback")
                path.unlink()
            elif item["action"] == "restore":
                current = sha256_file(path)
                if item["sha256"] != current:
                    raise IntegrityError("destination changed during rollback")
                backup = Path(item["backup"])
                staging = path.with_name(path.name + ".rollback-staging")
                shutil.copy2(backup, staging)
                os.chmod(staging, 0o600)
                os.replace(staging, path)
                os.chmod(path, 0o600)
                expected_previous = manifest.get("previous_destination_sha256")
                if expected_previous and sha256_file(path) != expected_previous:
                    raise IntegrityError("restored destination hash mismatch")
        manifest["status"] = "ROLLED_BACK"
        manifest["verification_status"] = (
            "ROLLBACK_RESTORED" if plan.get("mode") == "fast_forward" else "ROLLBACK_FILES_REMOVED"
        )
        write_json_atomic(manifest_path(paths, migration_id), manifest)
    plan["status"] = "ROLLED_BACK"
    plan["note"] = (
        "Fast-forward rollback restored the previous destination rollout."
        if plan.get("mode") == "fast_forward"
        else "Created rollout files were removed. Native metadata created after resume, if any, was not modified."
    )
    return plan
