from __future__ import annotations

import os
import shlex
from pathlib import Path

from . import __version__
from .backup import backup_files
from .compatibility import detect_codex_version, version_issue
from .dependency import build_graph
from .discovery import ARCHIVED_DIR, find_rollouts, load_session
from .errors import BlockedError, IntegrityError, UnsupportedError
from .integrity import assert_same_hash, rollout_relation, sha256_file
from .locking import (
    MigrationLock,
    destination_conflict_reasons,
    source_conflict_reasons,
    writer_lock_present,
)
from .manifests import append_log, new_migration_id, save_manifest, utc_now
from .paths import RuntimePaths
from .profiles import get_profile
from .security import assert_no_traversal, assert_safe_permissions, require_uuid
from .session import (
    BLOCKED,
    COMPRESSED_SUFFIX,
    UNSUPPORTED,
    WRITER_LOCK_REASON,
    SessionInfo,
    scan_rollout,
)
from .storage import fsync_directory, publish_new, staged_copy
from .workspace import inspect_workspace

APPLY_STATUSES = {"READY", "FAST_FORWARD"}
SYNC_STATES = {
    "missing": ("READY", None),
    "equal": ("ALREADY_SYNCED", "destination already matches source"),
    "fast_forward": ("FAST_FORWARD", "destination rollout is an older prefix of source"),
    "destination_newer": ("DESTINATION_NEWER", "destination rollout is newer than source"),
    "conflict": ("CONFLICT", "source and destination rollouts diverged"),
    "unsupported": ("UNSUPPORTED", None),
}
ACCOUNT_NOTE = (
    "Account metadata is copied unchanged inside the rollout. "
    "This tool does not read auth.json and does not bypass account checks. "
    "If native resume rejects the session for account scope, stop."
)


def _activity_reasons(
    source_home: Path,
    dest_home: Path,
    session_uuid: str,
    source_rollouts: list[str],
    check_processes: bool,
) -> list[str]:
    reasons = []
    if writer_lock_present(source_home, session_uuid):
        reasons.append(WRITER_LOCK_REASON)
    if writer_lock_present(dest_home, session_uuid):
        reasons.append("destination writer lock is present")
    if check_processes:
        reasons += source_conflict_reasons(str(source_home), source_rollouts)
        reasons += destination_conflict_reasons(str(dest_home))
    return reasons


def _compare_destination(
    session: SessionInfo, dest_home: Path, rollouts: list[Path]
) -> tuple[dict, list[str]]:
    sync = {
        "relation": "missing",
        "destination_path": None,
        "destination_sha256": None,
        "destination_size": None,
    }
    if not rollouts:
        return sync, []
    sync["relation"] = "unsupported"
    if len(rollouts) > 1:
        return sync, ["destination has multiple rollout files"]
    if rollouts[0].suffix == COMPRESSED_SUFFIX:
        return sync, ["destination rollout is compressed"]
    if session.sha256 is None:
        return sync, ["destination already has this session UUID"]
    path = rollouts[0]
    assert_no_traversal(path, dest_home)
    assert_safe_permissions(path)
    sync.update(
        relation=rollout_relation(Path(session.rollout_paths[0]), path),
        destination_path=str(path),
        destination_sha256=scan_rollout(path).sha256,
        destination_size=path.stat().st_size,
    )
    return sync, []


def _plan_files(
    session: SessionInfo, source_home: Path, dest_home: Path, existing: str | None
) -> list[dict]:
    files = []
    for path in map(Path, session.rollout_paths):
        assert_no_traversal(path, source_home)
        assert_safe_permissions(path)
        relative = path.relative_to(source_home)
        files.append(
            {
                "relative": str(relative),
                "source": str(path),
                "destination": existing or str(dest_home / relative),
                "sha256": session.sha256 or sha256_file(path),
                "size": path.stat().st_size,
            }
        )
    return files


def _crosses_symlink(path: Path, home: Path) -> bool:
    relative = path.relative_to(home)
    return any((home / part).is_symlink() for part in (relative, *relative.parents[:-1]))


def _resume_command(cwd: str | None, dest_home: Path, session_uuid: str) -> str:
    command = f"CODEX_HOME={shlex.quote(str(dest_home))} codex resume {session_uuid}"
    return f"cd {shlex.quote(cwd)} && {command}" if cwd else command


def plan_migration(
    paths: RuntimePaths,
    source_name: str,
    dest_name: str,
    session_uuid: str,
    *,
    home_root: Path | None = None,
    check_processes: bool = True,
) -> dict:
    session_uuid = require_uuid(session_uuid)
    source = get_profile(paths, source_name, home_root=home_root)
    dest = get_profile(paths, dest_name, home_root=home_root)
    source_home = Path(source.codex_home)
    dest_home = Path(dest.codex_home)
    if source_home.resolve() == dest_home.resolve():
        raise BlockedError("source and destination CODEX_HOME must differ")

    detected = detect_codex_version()
    session = load_session(source, session_uuid)
    dest_rollouts, _ = find_rollouts(dest_home, session_uuid)
    sync, unsupported = _compare_destination(session, dest_home, dest_rollouts)
    files = _plan_files(session, source_home, dest_home, sync["destination_path"])
    graph = build_graph(session_uuid, session.dependencies)

    blocked = _activity_reasons(
        source_home, dest_home, session_uuid, session.rollout_paths, check_processes
    )
    if any(_crosses_symlink(Path(item["destination"]), dest_home) for item in files):
        blocked.append("destination path crosses a symlink")
    if session.compatibility == BLOCKED:
        blocked = session.reasons + blocked
    elif session.compatibility == UNSUPPORTED:
        unsupported = session.reasons + unsupported
    if graph["missing"]:
        unsupported.append("missing dependency: " + ", ".join(graph["missing"]))
    if graph["circular"]:
        unsupported.append("circular dependency")
    issue = version_issue(detected.version)
    if issue:
        unsupported.append(issue)

    status, sync_reason = SYNC_STATES[sync["relation"]]
    if blocked:
        status = "BLOCKED"
    elif unsupported:
        status = "UNSUPPORTED"
    reasons = blocked + unsupported + ([sync_reason] if sync_reason else [])

    warnings = []
    archived_root = dest_home / ARCHIVED_DIR
    if any(Path(item["destination"]).is_relative_to(archived_root) for item in files):
        warnings.append(
            "destination rollout is archived; before resume run: "
            f"CODEX_HOME={shlex.quote(str(dest_home))} codex unarchive {session_uuid}"
        )
    return {
        "status": status,
        "reasons": list(dict.fromkeys(reasons)),
        "warnings": warnings,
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
        "sync": sync,
        "dependency_graph": graph,
        "resume_command": _resume_command(session.cwd, dest_home, session_uuid),
        "account_note": ACCOUNT_NOTE,
    }


def _require_applicable(plan: dict) -> None:
    if plan["status"] in APPLY_STATUSES:
        return
    error = UnsupportedError if plan["status"] == "UNSUPPORTED" else BlockedError
    raise error("; ".join(plan["reasons"]))


def _new_manifest(plan: dict) -> dict:
    return {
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
        "rollouts": plan["files"],
        "dependencies": plan["dependency_graph"]["edges"],
        "mode": "fast_forward" if plan["status"] == "FAST_FORWARD" else "copy",
        "created_files": [],
        "updated_files": [],
        "previous_destination_sha256": plan["sync"]["destination_sha256"],
        "backup_references": [],
        "status": "STARTED",
        "verification_status": "NOT_RUN",
        "error": None,
        "resume_command": plan["resume_command"],
    }


def _transfer(paths: RuntimePaths, manifest: dict, check_processes: bool) -> None:
    rollout = manifest["rollouts"][0]
    source = Path(rollout["source"])
    dest = Path(rollout["destination"])
    expected = rollout["sha256"]
    previous = manifest["previous_destination_sha256"]
    fast_forward = manifest["mode"] == "fast_forward"
    target_key = "updated_files" if fast_forward else "created_files"
    migration_id = manifest["migration_id"]

    if fast_forward:
        manifest["backup_references"] = backup_files(paths, migration_id, [dest, source])
        if manifest["backup_references"][0]["sha256"] != previous:
            raise IntegrityError("destination backup hash mismatch")
    manifest["status"] = "COPYING"
    save_manifest(paths, manifest)

    dest.parent.mkdir(parents=True, exist_ok=True)
    with staged_copy(source, dest) as staging:
        assert_same_hash(staging, expected)
        assert_same_hash(source, expected)
        if fast_forward:
            assert_same_hash(dest, previous)
        elif find_rollouts(Path(manifest["destination_home"]), manifest["session_uuid"])[0]:
            raise BlockedError("destination conflict appeared before commit")
        late = _activity_reasons(
            Path(manifest["source_home"]),
            Path(manifest["destination_home"]),
            manifest["session_uuid"],
            [str(source)],
            check_processes,
        )
        if late:
            raise BlockedError("; ".join(late))
        manifest[target_key] = [str(dest)]
        save_manifest(paths, manifest)
        try:
            if fast_forward:
                os.replace(staging, dest)
            else:
                publish_new(staging, dest)
        except (OSError, BlockedError):
            manifest[target_key] = []
            raise
    fsync_directory(dest.parent)
    assert_same_hash(dest, expected)
    assert_same_hash(source, expected)
    if not fast_forward:
        manifest["backup_references"] = backup_files(paths, migration_id, [dest])
    manifest["status"] = "FILES_COPIED"
    save_manifest(paths, manifest)


def apply_migration(
    paths: RuntimePaths,
    source_name: str,
    dest_name: str,
    session_uuid: str,
    *,
    home_root: Path | None = None,
    check_processes: bool = True,
) -> dict:
    with MigrationLock(paths):
        plan = plan_migration(
            paths,
            source_name,
            dest_name,
            session_uuid,
            home_root=home_root,
            check_processes=check_processes,
        )
        _require_applicable(plan)
        manifest = _new_manifest(plan)
        migration_id = manifest["migration_id"]
        save_manifest(paths, manifest)
        append_log(
            paths,
            f"migration {migration_id} started {source_name}->{dest_name} {plan['session_uuid']}",
        )
        try:
            _transfer(paths, manifest, check_processes)
            verified = verify_destination(
                paths,
                dest_name,
                session_uuid,
                home_root=home_root,
                expected_sha256=plan["files"][0]["sha256"],
            )
            if verified["status"] != "INTEGRITY_VERIFIED":
                raise IntegrityError(verified["reason"])
            manifest["status"] = manifest["verification_status"] = "INTEGRITY_VERIFIED"
            save_manifest(paths, manifest)
        except BaseException as exc:
            manifest["status"] = "FAILED"
            manifest["error"] = type(exc).__name__
            save_manifest(paths, manifest)
            append_log(paths, f"migration {migration_id} failed {type(exc).__name__}")
            raise
        append_log(paths, f"migration {migration_id} verified")
    manifest["plan"] = {
        key: plan[key] for key in ("workspace", "warnings", "resume_command", "account_note")
    }
    return manifest


def verify_destination(
    paths: RuntimePaths,
    profile_name: str,
    session_uuid: str,
    *,
    home_root: Path | None = None,
    expected_sha256: str | None = None,
) -> dict:
    session = load_session(get_profile(paths, profile_name, home_root=home_root), session_uuid)
    if session.sha256 is None:
        return {
            "status": "UNSUPPORTED",
            "reason": "verify checks one uncompressed rollout only",
            "session": session.to_dict(),
        }
    if expected_sha256 and session.sha256 != expected_sha256:
        raise IntegrityError("destination SHA256 does not match expected value")
    return {
        "status": "INTEGRITY_VERIFIED",
        "profile": profile_name,
        "session_uuid": session.uuid,
        "sha256": session.sha256,
        "session": session.to_dict(),
        "note": (
            "File integrity is verified. Native resume and context preservation "
            "are not verified by this command."
        ),
    }
