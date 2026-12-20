from __future__ import annotations

import os
from contextlib import nullcontext
from pathlib import Path

from . import claude, codex_import
from .codex_state import drop_stale_history, select_rollout, selected_rollout
from .discovery import index_rollouts
from .errors import BlockedError, IntegrityError
from .locking import (
    WRITER_ACTIVE,
    migration_lock,
    processes_writing,
    writer_lease,
    writer_lock_held,
)
from .manifests import ROLLED_BACK, append_log, backup_directory, load_manifest, save_manifest
from .paths import RuntimePaths
from .rollout import RolloutFile, rollout_sha256
from .security import assert_no_traversal, check_path, require_uuid
from .storage import fsync_directory, staged_file
from .stores import check_database
from .sync import dependent_sessions

CHANGING_ACTIONS = {"delete", "restore"}
LIMITATIONS = [
    "Files created by this migration are removed; replaced files get their previous bytes back.",
    "Codex rebuilds its history index for restored files on the next resume.",
    "Session list entries that native Codex created later are not edited.",
]


def _confined(path: str, home: Path, manifest: dict) -> Path:
    target = Path(path)
    check_path(home, target)
    tool = manifest.get("destination_tool", "codex")
    uuid = manifest["session_uuid"]
    if tool == "grok":
        root = home / "agent-host" / "sessions" / uuid
        if target.parent != root or target.name not in ("meta.json", "session.sqlite"):
            raise BlockedError("not a Grok session file")
        check_database(home, root / "session.sqlite")
    elif tool == "claude":
        if target.parent.parent != home / "projects" or target.name != f"{uuid}.jsonl":
            raise BlockedError("not a Claude session file")
    elif tool != "codex" or RolloutFile.parse(target) is None:
        raise BlockedError(f"not a rollout file: {target}")
    return target


def _backup_problem(paths: RuntimePaths, manifest: dict, item: dict, record: dict) -> str | None:
    root = backup_directory(paths, manifest["migration_id"])
    for reference in manifest["backup_references"]:
        if reference["source"] != item["previous_path"]:
            continue
        backup = Path(reference["backup"])
        assert_no_traversal(backup, root)
        if not backup.is_file():
            break
        if rollout_sha256(backup) != item["previous_sha256"]:
            return "backup hash mismatch"
        record["backup"] = str(backup)
        return None
    return "backup is missing"


def _plan_file(
    paths: RuntimePaths, manifest: dict, item: dict, index: dict[str, RolloutFile]
) -> tuple[dict, str | None]:
    home = Path(manifest["destination_home"])
    path = _confined(item["destination"], home, manifest)
    replaced = item["action"] == "replace"
    previous = _confined(item["previous_path"], home, manifest) if replaced else None
    record = {
        "path": str(path),
        "previous_path": item["previous_path"] if replaced else None,
        "rollout_id": item["rollout_id"],
        "kept_bytes": item["common_bytes"],
        "sha256": None,
        "action": "refuse",
    }
    present = index.get(item["rollout_id"])
    actual = present.path if present else None
    if manifest.get("destination_tool", "codex") != "codex":
        if replaced and previous != path:
            raise BlockedError("unexpected previous session location")
        actual = path if path.exists() else None
    if actual is None:
        if replaced:
            return record, "destination rollout is missing"
        record["action"] = "already_absent"
        return record, None
    digest = record["sha256"] = rollout_sha256(actual)
    if replaced and actual == previous and digest == item["previous_sha256"]:
        record["action"] = "already_restored"
        return record, None
    if actual != path:
        return record, "destination rollout was moved, archived, or compressed after migration"
    if digest != item["sha256"]:
        return record, "destination rollout changed after migration; automatic rollback refused"
    planned = {other["rollout_id"] for other in manifest["rollouts"]}
    users = dependent_sessions(index, item["rollout_id"], item["common_bytes"], planned)
    if users:
        return record, "history added after migration needs this file: " + ", ".join(users)
    if not replaced:
        record["action"] = "delete"
        return record, None
    if (
        previous != path
        and previous.exists()
        and rollout_sha256(previous) != item["previous_sha256"]
    ):
        return record, "previous destination file exists with different content"
    problem = _backup_problem(paths, manifest, item, record)
    if problem is None:
        record["action"] = "restore"
    return record, problem


def _pointer_problem(manifest: dict) -> str | None:
    if manifest.get("codex_index"):
        return codex_import.rollback_problem(
            Path(manifest["destination_home"]), manifest["session_uuid"], manifest["codex_index"]
        )
    if not manifest["pointer_changed"]:
        return None
    row = selected_rollout(Path(manifest["destination_home"]), manifest["session_uuid"])
    if row and str(row.path) in manifest["selected_rollout"].values():
        return None
    return "Codex selected another rollout after migration; automatic rollback refused"


def _build_plan(paths: RuntimePaths, manifest: dict, locked: list[str]) -> dict:
    tool = manifest.get("destination_tool", "codex")
    home = Path(manifest["destination_home"])
    if tool == "claude" and claude.active(home, manifest["session_uuid"]):
        locked.append("session is open in Claude Code")
    targets = set(manifest["created_files"] + manifest["updated_files"])
    items = [item for item in manifest["rollouts"] if item["destination"] in targets]
    reasons = list(locked)
    files = []
    if manifest["status"] == ROLLED_BACK:
        reasons.append("migration already rolled back")
    elif len(items) != len(targets):
        reasons.append("migration manifest lists files it did not plan")
    elif not items and not manifest["pointer_changed"]:
        reasons.append("migration changed no destination files")
    else:
        index = index_rollouts(home) if tool == "codex" else {}
        for item in items:
            record, problem = _plan_file(paths, manifest, item, index)
            files.append(record)
            if problem:
                reasons.append(problem)
        problem = _pointer_problem(manifest)
        if problem:
            reasons.append(problem)
        writers = processes_writing([Path(item["destination"]) for item in items])
        if writers:
            reasons.append("a process is writing this session: " + ", ".join(map(str, writers)))
    return {
        "status": "BLOCKED" if reasons else "READY",
        "reasons": list(dict.fromkeys(reasons)),
        "migration_id": manifest["migration_id"],
        "manifest_status": manifest["status"],
        "mode": manifest["mode"],
        "files": files,
        "limitations": LIMITATIONS if tool == "codex" else LIMITATIONS[:1],
    }


def plan_rollback(paths: RuntimePaths, migration_id: str) -> dict:
    manifest = load_manifest(paths, migration_id)
    home = Path(manifest["destination_home"])
    held = manifest.get("destination_tool", "codex") == "codex" and writer_lock_held(
        home, require_uuid(manifest["session_uuid"])
    )
    return _build_plan(paths, manifest, [WRITER_ACTIVE.format(home=home)] if held else [])


def _undo_file(home: Path, record: dict, codex: bool) -> None:
    path = Path(record["path"])
    rollout_id, kept = record["rollout_id"], record["kept_bytes"]
    if codex:
        drop_stale_history(home, rollout_id, kept)
    if rollout_sha256(path) != record["sha256"]:
        raise IntegrityError("destination changed during rollback")
    if record["action"] == "delete":
        path.unlink()
    else:
        previous = Path(record["previous_path"])
        with staged_file(Path(record["backup"]), previous) as staging:
            os.replace(staging, previous)
        if previous != path:
            path.unlink()
            fsync_directory(previous.parent)
    fsync_directory(path.parent)
    if codex:
        drop_stale_history(home, rollout_id, kept)


def _undo_pointer(home: Path, manifest: dict) -> None:
    pointer = manifest["selected_rollout"]
    row = selected_rollout(home, manifest["session_uuid"])
    if row and str(row.path) == pointer["selected"]:
        select_rollout(
            home, manifest["session_uuid"], Path(pointer["selected"]), Path(pointer["previous"])
        )


def _verify(plan: dict, manifest: dict) -> None:
    expected = {item["destination"]: item["previous_sha256"] for item in manifest["rollouts"]}
    for record in plan["files"]:
        if record["action"] == "restore":
            if rollout_sha256(Path(record["previous_path"])) != expected[record["path"]]:
                raise IntegrityError("restored rollout does not match its previous content")


def apply_rollback(paths: RuntimePaths, migration_id: str) -> dict:
    manifest = load_manifest(paths, migration_id)
    home = Path(manifest["destination_home"])
    if not home.is_dir():
        raise BlockedError(f"destination profile home is missing: {home}")
    codex = manifest.get("destination_tool", "codex") == "codex"
    lease = writer_lease(home, require_uuid(manifest["session_uuid"])) if codex else nullcontext()
    with migration_lock(paths), lease:
        manifest = load_manifest(paths, migration_id)
        plan = _build_plan(paths, manifest, [])
        if plan["status"] != "READY":
            raise BlockedError("; ".join(plan["reasons"]))
        with codex_import.index_change(manifest, undo=True):
            if manifest["pointer_changed"]:
                _undo_pointer(home, manifest)
            for record in plan["files"]:
                if record["action"] in CHANGING_ACTIONS:
                    _undo_file(home, record, codex)
            _verify(plan, manifest)
        manifest["status"] = ROLLED_BACK
        manifest["verification_status"] = "ROLLBACK_VERIFIED"
        save_manifest(paths, manifest)
        append_log(paths, f"migration {migration_id} rolled back")
    return plan | {"status": ROLLED_BACK}
