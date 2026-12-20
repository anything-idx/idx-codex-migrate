from __future__ import annotations

import os
from pathlib import Path

from .discovery import find_rollouts
from .errors import BlockedError
from .integrity import assert_same_hash, sha256_file
from .locking import MigrationLock, destination_conflict_reasons, writer_lock_present
from .manifests import append_log, load_manifest, save_manifest
from .paths import RuntimePaths
from .security import assert_no_traversal, assert_not_credential, require_uuid
from .storage import fsync_directory, staged_copy

FAST_FORWARD = "fast_forward"
LIMITATIONS = [
    "Copy rollback removes only files created by this migration.",
    "Fast-forward rollback restores the destination bytes saved before the update.",
    "SQLite and session_index changes created later by native Codex are not edited.",
    "If Codex already rebuilt metadata after resume, report that leftover state.",
]


def _backup_for(paths: RuntimePaths, manifest: dict, destination: Path) -> tuple[Path | None, str]:
    for item in manifest["backup_references"]:
        if item["source"] != str(destination):
            continue
        backup = Path(item["backup"])
        assert_no_traversal(backup, paths.backup_dir)
        if not backup.is_file():
            break
        if sha256_file(backup) != manifest["previous_destination_sha256"]:
            return None, "fast-forward backup hash mismatch"
        return backup, ""
    return None, "fast-forward backup is missing"


def _plan_file(paths: RuntimePaths, manifest: dict, path: Path) -> tuple[dict, str | None]:
    home = Path(manifest["destination_home"])
    fast_forward = manifest.get("mode") == FAST_FORWARD
    assert_not_credential(path)
    assert_no_traversal(path, home)
    record = {"path": str(path), "exists": os.path.lexists(path), "sha256": None, "action": "refuse"}
    if not record["exists"]:
        if find_rollouts(home, require_uuid(manifest["session_uuid"]))[0]:
            return record, "destination rollout was moved, archived, or compressed after migration"
        if fast_forward:
            return record, "destination rollout is missing"
        record["action"] = "already_absent"
        return record, None
    digest = record["sha256"] = sha256_file(path)
    if fast_forward and digest == manifest["previous_destination_sha256"]:
        record["action"] = "already_restored"
        return record, None
    if digest != manifest["rollouts"][0]["sha256"]:
        return record, "destination rollout changed after migration; automatic rollback refused"
    if not fast_forward:
        record["action"] = "delete"
        return record, None
    backup, problem = _backup_for(paths, manifest, path)
    if backup is None:
        return record, problem
    record.update(action="restore", backup=str(backup))
    return record, None


def _activity_reasons(manifest: dict, check_processes: bool) -> list[str]:
    home = manifest["destination_home"]
    reasons = []
    if writer_lock_present(Path(home), require_uuid(manifest["session_uuid"])):
        reasons.append("destination writer lock is present")
    if check_processes:
        reasons += destination_conflict_reasons(home)
    return reasons


def plan_rollback(
    paths: RuntimePaths, migration_id: str, *, check_processes: bool = True
) -> dict:
    manifest = load_manifest(paths, migration_id)
    mode = manifest.get("mode") or "copy"
    targets = manifest.get("updated_files" if mode == FAST_FORWARD else "created_files") or []
    reasons = []
    files = []
    if manifest["status"] == "ROLLED_BACK":
        reasons.append("migration already rolled back")
    elif not targets:
        reasons.append("migration changed no destination files")
    else:
        for target in targets:
            record, problem = _plan_file(paths, manifest, Path(target))
            files.append(record)
            if problem:
                reasons.append(problem)
    reasons += _activity_reasons(manifest, check_processes)
    return {
        "status": "BLOCKED" if reasons else "READY",
        "reasons": reasons,
        "migration_id": migration_id,
        "manifest_status": manifest["status"],
        "mode": mode,
        "files": files,
        "limitations": LIMITATIONS,
    }


def _restore(path: Path, record: dict, manifest: dict, check_processes: bool) -> None:
    with staged_copy(Path(record["backup"]), path) as staging:
        assert_same_hash(staging, manifest["previous_destination_sha256"])
        assert_same_hash(path, record["sha256"])
        late = _activity_reasons(manifest, check_processes)
        if late:
            raise BlockedError("; ".join(late))
        os.replace(staging, path)


def apply_rollback(
    paths: RuntimePaths, migration_id: str, *, check_processes: bool = True
) -> dict:
    with MigrationLock(paths):
        plan = plan_rollback(paths, migration_id, check_processes=check_processes)
        if plan["status"] != "READY":
            raise BlockedError("; ".join(plan["reasons"]))
        manifest = load_manifest(paths, migration_id)
        for record in plan["files"]:
            path = Path(record["path"])
            if record["action"] == "delete":
                assert_same_hash(path, record["sha256"])
                path.unlink()
            elif record["action"] == "restore":
                _restore(path, record, manifest, check_processes)
            else:
                continue
            fsync_directory(path.parent)
        restored = plan["mode"] == FAST_FORWARD
        manifest["status"] = "ROLLED_BACK"
        manifest["verification_status"] = (
            "ROLLBACK_RESTORED" if restored else "ROLLBACK_FILES_REMOVED"
        )
        save_manifest(paths, manifest)
        append_log(paths, f"migration {migration_id} rolled back")
    plan["status"] = "ROLLED_BACK"
    plan["note"] = (
        "Fast-forward rollback restored the previous destination rollout."
        if restored
        else "Created rollout files were removed. "
        "Native metadata created after resume, if any, was not modified."
    )
    return plan
