"""Rollback only files created by one migration."""

from __future__ import annotations

from pathlib import Path

from .backup import write_json_atomic
from .discovery import writer_lock_present
from .errors import BlockedError, IntegrityError
from .integrity import sha256_file
from .locking import MigrationLock, assert_destination_idle
from .migration import load_manifest, manifest_path
from .paths import RuntimePaths
from .security import assert_not_credential, assert_regular_file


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
    created = [Path(item) for item in manifest.get("created_files") or []]
    expected = None
    rollouts = manifest.get("rollouts") or []
    if rollouts:
        expected = rollouts[0].get("sha256")
    files = []
    for path in created:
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
        from .locking import codex_processes_for_home

        if codex_processes_for_home(dest_home):
            status = "BLOCKED"
            reasons.append("destination profile has an active Codex process")
    return {
        "status": status,
        "reasons": reasons,
        "migration_id": migration_id,
        "manifest_status": manifest.get("status"),
        "files": files,
        "limitations": [
            "Rollback removes only files created by this migration.",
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
        manifest["status"] = "ROLLED_BACK"
        manifest["verification_status"] = "ROLLBACK_FILES_REMOVED"
        write_json_atomic(manifest_path(paths, migration_id), manifest)
    plan["status"] = "ROLLED_BACK"
    plan["note"] = (
        "Created rollout files were removed. Native metadata created after resume, "
        "if any, was not modified."
    )
    return plan
