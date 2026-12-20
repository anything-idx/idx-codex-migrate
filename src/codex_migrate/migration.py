from __future__ import annotations

import os
import shlex
from pathlib import Path

from . import __version__
from .codex_state import copy_history, drop_stale_history, select_rollout
from .compatibility import detect_codex_version, session_version_issue, version_issue
from .discovery import find_session, index_rollouts, load_session
from .errors import BlockedError, IntegrityError, UnsupportedError
from .locking import migration_lock, processes_writing, writer_lease, writer_lock_held
from .manifests import (
    SCHEMA,
    VERIFIED,
    append_log,
    backup_directory,
    new_migration_id,
    save_manifest,
    utc_now,
)
from .paths import RuntimePaths
from .profiles import Profile, get_profile
from .rollout import rollout_sha256
from .security import require_uuid
from .session import UNSUPPORTED
from .storage import copy_private, fsync_directory, publish_new, staged_rollout
from .sync import ALREADY_SYNCED, CONFLICT, DESTINATION_NEWER, FAST_FORWARD, READY, plan_sync
from .workspace import inspect_workspace

APPLY_STATUSES = {READY, FAST_FORWARD}
ACCOUNT_NOTE = (
    "Account metadata is copied unchanged inside the rollout. "
    "This tool does not read auth.json and does not bypass account checks. "
    "If native resume rejects the session for account scope, stop."
)
CONFLICT_STEPS = [
    "Nothing was changed. Both profiles keep their own complete history.",
    "Compare source_only and destination_only in the files section to see what each side added.",
    "Continue in the profile that holds the work you need, and keep using that copy.",
    "If both sides matter, ask Codex in one profile to summarize its branch "
    "and paste the summary into the other.",
]


def _profiles(
    paths: RuntimePaths, source_name: str, dest_name: str, home_root: Path | None
) -> tuple[Profile, Profile]:
    source = get_profile(paths, source_name, home_root=home_root)
    dest = get_profile(paths, dest_name, home_root=home_root)
    if Path(source.codex_home).resolve() == Path(dest.codex_home).resolve():
        raise BlockedError("source and destination CODEX_HOME must differ")
    return source, dest


def _crosses_symlink(path: Path, home: Path) -> bool:
    relative = path.relative_to(home)
    return any((home / part).is_symlink() for part in (relative, *relative.parents[:-1]))


def _codex_command(home: Path, action: str, session_uuid: str) -> str:
    return f"CODEX_HOME={shlex.quote(str(home))} codex {action} {session_uuid}"


def _next_steps(status: str, source: Profile, dest: Profile, session_uuid: str) -> list[str]:
    if status == CONFLICT:
        return CONFLICT_STEPS
    if status == DESTINATION_NEWER:
        return [
            "To bring the newer history back, run: "
            f"codex-migrate {dest.name} {source.name} {session_uuid} --dry-run"
        ]
    return []


def _build_plan(source: Profile, dest: Profile, session_uuid: str, locked: list[str]) -> dict:
    source_home = Path(source.codex_home)
    dest_home = Path(dest.codex_home)
    detected = detect_codex_version()
    session = load_session(source, session_uuid)
    sync = plan_sync(session, source_home, dest_home)
    files = [item.to_dict() for item in sync.files]

    blocked = locked + sync.blocked
    if any(_crosses_symlink(item.destination, dest_home) for item in sync.files):
        blocked.append("destination path crosses a symlink")
    writers = processes_writing(
        [item.path for side in sync.files for item in (side.source, side.current) if item]
    )
    if writers:
        blocked.append("a process is writing this session: " + ", ".join(map(str, writers)))
    unsupported = list(sync.unsupported)
    if session.compatibility == UNSUPPORTED:
        unsupported += session.reasons
    issues = (
        version_issue(detected.version),
        session_version_issue(session.cli_version, detected.version),
    )
    unsupported += filter(None, issues)

    status = sync.status
    if blocked:
        status = "BLOCKED"
    elif unsupported:
        status = "UNSUPPORTED"
    warnings = list(sync.warnings)
    if session.turn_status == "in_progress":
        warnings.append("the last turn never finished; Codex shows it as interrupted after resume")
    if session.unreadable_records:
        warnings.append(
            f"{session.unreadable_records} unreadable records are copied unchanged; "
            "Codex skips them"
        )
    resume = _codex_command(dest_home, "resume", session_uuid)
    return {
        "status": status,
        "reasons": list(dict.fromkeys(blocked + unsupported + sync.reasons)),
        "warnings": list(dict.fromkeys(warnings)),
        "next_steps": _next_steps(status, source, dest, session_uuid),
        "tool_version": __version__,
        "codex_cli": detected.raw,
        "codex_version": detected.version,
        "source_profile": source.name,
        "destination_profile": dest.name,
        "source_home": str(source_home),
        "destination_home": str(dest_home),
        "session_uuid": session_uuid,
        "session": session.to_dict(),
        "workspace": inspect_workspace(session),
        "files": files,
        "history_copies": sync.history_copies,
        "selected_rollout": sync.pointer,
        "resume_command": f"cd {shlex.quote(session.cwd)} && {resume}" if session.cwd else resume,
        "unarchive_command": _codex_command(dest_home, "unarchive", session_uuid),
        "account_note": ACCOUNT_NOTE,
    }


def plan_migration(
    paths: RuntimePaths,
    source_name: str,
    dest_name: str,
    session_uuid: str,
    *,
    home_root: Path | None = None,
) -> dict:
    session_uuid = require_uuid(session_uuid)
    source, dest = _profiles(paths, source_name, dest_name, home_root)
    locked = [
        f"session is open in Codex in profile {profile.name}; close it there and retry"
        for profile in (source, dest)
        if writer_lock_held(Path(profile.codex_home), session_uuid)
    ]
    return _build_plan(source, dest, session_uuid, locked)


def _require_applicable(plan: dict) -> None:
    if plan["status"] in APPLY_STATUSES:
        return
    error = UnsupportedError if plan["status"] == "UNSUPPORTED" else BlockedError
    raise error("; ".join(plan["reasons"] + plan["next_steps"]))


def _new_manifest(plan: dict) -> dict:
    return {
        "schema": SCHEMA,
        "migration_id": new_migration_id(),
        "tool_version": __version__,
        "codex_cli_version": plan["codex_cli"],
        "source_profile": plan["source_profile"],
        "destination_profile": plan["destination_profile"],
        "source_home": plan["source_home"],
        "destination_home": plan["destination_home"],
        "session_uuid": plan["session_uuid"],
        "workspace": plan["session"]["cwd"],
        "timestamp": utc_now(),
        "mode": "fast_forward" if plan["status"] == FAST_FORWARD else "copy",
        "rollouts": [item for item in plan["files"] if item["action"] != "keep"],
        "selected_rollout": plan["selected_rollout"],
        "pointer_changed": False,
        "created_files": [],
        "updated_files": [],
        "backup_references": [],
        "status": "STARTED",
        "verification_status": "NOT_RUN",
        "error": None,
        "resume_command": plan["resume_command"],
    }


def _back_up(paths: RuntimePaths, manifest: dict) -> None:
    replaced = [item for item in manifest["rollouts"] if item["action"] == "replace"]
    if not replaced:
        return
    target = backup_directory(paths, manifest["migration_id"])
    target.mkdir(mode=0o700)
    for item in replaced:
        previous = Path(item["previous_path"])
        backup = target / previous.name
        copy_private(previous, backup)
        if rollout_sha256(backup) != item["previous_sha256"]:
            raise IntegrityError("destination changed while it was being backed up")
        manifest["backup_references"].append(
            {"source": str(previous), "backup": str(backup), "sha256": item["previous_sha256"]}
        )
    fsync_directory(target)


def _publish(paths: RuntimePaths, manifest: dict, item: dict) -> None:
    home = Path(manifest["destination_home"])
    destination = Path(item["destination"])
    previous = Path(item["previous_path"]) if item["previous_path"] else None
    recorded = manifest["created_files" if item["action"] == "create" else "updated_files"]
    destination.parent.mkdir(parents=True, exist_ok=True)
    with staged_rollout(Path(item["source"]), destination, item["sha256"]) as staging:
        if previous and rollout_sha256(previous) != item["previous_sha256"]:
            raise IntegrityError("destination changed during migration")
        recorded.append(str(destination))
        save_manifest(paths, manifest)
        drop_stale_history(home, item["rollout_id"], item["common_bytes"])
        try:
            if previous == destination:
                os.replace(staging, destination)
            else:
                publish_new(staging, destination)
        except (OSError, BlockedError):
            recorded.remove(str(destination))
            raise
    if previous and previous != destination:
        previous.unlink()
    fsync_directory(destination.parent)
    drop_stale_history(home, item["rollout_id"], item["common_bytes"])


def _transfer(paths: RuntimePaths, manifest: dict, history_copies: list[str]) -> None:
    source_home = Path(manifest["source_home"])
    home = Path(manifest["destination_home"])
    session_uuid = manifest["session_uuid"]
    _back_up(paths, manifest)
    manifest["status"] = "COPYING"
    for item in manifest["rollouts"]:
        _publish(paths, manifest, item)
    for rollout_id in history_copies:
        copy_history(source_home, home, rollout_id)
    pointer = manifest["selected_rollout"]
    if pointer:
        manifest["pointer_changed"] = True
        save_manifest(paths, manifest)
        select_rollout(home, session_uuid, Path(pointer["previous"]), Path(pointer["selected"]))


def _verify_files(manifest: dict) -> None:
    index = index_rollouts(Path(manifest["destination_home"]))
    for item in manifest["rollouts"]:
        rollout = index.get(item["rollout_id"])
        if rollout is None or str(rollout.path) != item["destination"]:
            raise IntegrityError("destination rollout is not visible to Codex")
        if rollout_sha256(rollout.path) != item["sha256"]:
            raise IntegrityError("destination SHA256 does not match expected value")


def _execute(paths: RuntimePaths, plan: dict) -> dict:
    manifest = _new_manifest(plan)
    migration_id = manifest["migration_id"]
    save_manifest(paths, manifest)
    route = f"{plan['source_profile']}->{plan['destination_profile']}"
    append_log(paths, f"migration {migration_id} started {route} {plan['session_uuid']}")
    try:
        _transfer(paths, manifest, plan["history_copies"])
        _verify_files(manifest)
        manifest["status"] = manifest["verification_status"] = VERIFIED
        save_manifest(paths, manifest)
    except BaseException as exc:
        manifest["status"] = "FAILED"
        manifest["error"] = type(exc).__name__
        save_manifest(paths, manifest)
        append_log(paths, f"migration {migration_id} failed {type(exc).__name__}")
        raise
    append_log(paths, f"migration {migration_id} verified")
    return manifest


def apply_migration(
    paths: RuntimePaths,
    source_name: str,
    dest_name: str,
    session_uuid: str,
    *,
    home_root: Path | None = None,
) -> dict:
    session_uuid = require_uuid(session_uuid)
    source, dest = _profiles(paths, source_name, dest_name, home_root)
    find_session(source, session_uuid)
    with (
        migration_lock(paths),
        writer_lease(Path(source.codex_home), session_uuid),
        writer_lease(Path(dest.codex_home), session_uuid),
    ):
        plan = _build_plan(source, dest, session_uuid, [])
        details = {
            key: plan[key] for key in ("workspace", "warnings", "resume_command", "account_note")
        }
        if plan["status"] == ALREADY_SYNCED:
            return {
                "status": ALREADY_SYNCED,
                "changed": False,
                "migration_id": None,
                "session_uuid": session_uuid,
                "reasons": plan["reasons"],
                "plan": details,
            }
        _require_applicable(plan)
        manifest = _execute(paths, plan)
    return manifest | {"changed": True, "plan": details}


def verify_destination(
    paths: RuntimePaths, profile_name: str, session_uuid: str, *, home_root: Path | None = None
) -> dict:
    session = load_session(get_profile(paths, profile_name, home_root=home_root), session_uuid)
    verified = session.compatibility != UNSUPPORTED
    return {
        "status": VERIFIED if verified else "UNSUPPORTED",
        "reasons": session.reasons,
        "profile": profile_name,
        "session_uuid": session.uuid,
        "sha256": session.sha256,
        "session": session.to_dict(),
        "note": (
            "The rollout and its history segments are readable. "
            "Native resume is not executed by this command."
        ),
    }
