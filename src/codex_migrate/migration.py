"""Migration engine. MVP copies one completed rollout byte-for-byte."""

from __future__ import annotations

import os
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .backup import backup_existing, write_json_atomic
from .dependency import build_graph
from .compatibility import detect_codex_version, require_supported
from .discovery import find_rollouts, load_session, writer_lock_present
from .errors import BlockedError, IntegrityError, UnsupportedError
from .integrity import assert_same_hash, rollout_relation, sha256_file, validate_jsonl
from .locking import MigrationLock, assert_destination_idle
from .paths import RuntimePaths, ensure_runtime_dirs
from .profiles import Profile, get_profile
from .security import (
    assert_no_traversal,
    assert_not_credential,
    assert_regular_file,
    assert_safe_permissions,
    require_uuid,
)
from .session import BLOCKED, SUPPORTED
from .workspace import inspect_workspace


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _log(paths: RuntimePaths, message: str) -> None:
    ensure_runtime_dirs(paths)
    log_path = paths.log_dir / "codex-migrate.log"
    with log_path.open("a", encoding="utf-8") as handle:
        handle.write(f"{_now()} {message}\n")
    os.chmod(log_path, 0o600)


def manifest_path(paths: RuntimePaths, migration_id: str) -> Path:
    return paths.migration_dir / f"{migration_id}.json"


def load_manifest(paths: RuntimePaths, migration_id: str) -> dict:
    path = manifest_path(paths, migration_id)
    if not path.is_file():
        raise IntegrityError(f"migration manifest not found: {migration_id}")
    import json

    return json.loads(path.read_text(encoding="utf-8"))


def list_history(paths: RuntimePaths) -> list[dict]:
    if not paths.migration_dir.exists():
        return []
    items = []
    for path in sorted(paths.migration_dir.glob("*.json")):
        import json

        try:
            items.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            continue
    return items


def _relative_under_home(path: Path, home: Path) -> Path:
    resolved = assert_no_traversal(path, home)
    return Path(os.path.relpath(resolved, home.resolve()))


APPLY_STATUSES = {"READY", "FAST_FORWARD"}


def _atomic_replace(staging: Path, destination: Path) -> None:
    os.chmod(staging, 0o600)
    with staging.open("rb") as handle:
        os.fsync(handle.fileno())
    os.replace(staging, destination)
    directory = os.open(destination.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    os.chmod(destination, 0o600)


def _exclusive_copy(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    fd = os.open(destination, flags, 0o600)
    try:
        with source.open("rb") as src, os.fdopen(fd, "wb") as dst:
            shutil.copyfileobj(src, dst, 1024 * 1024)
            dst.flush()
            os.fsync(dst.fileno())
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        if destination.exists():
            destination.unlink()
        raise
    os.chmod(destination, 0o600)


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
    if source_name == dest_name:
        raise BlockedError("source and destination profiles must differ")
    source = get_profile(paths, source_name, home_root=home_root)
    dest = get_profile(paths, dest_name, home_root=home_root)
    source_home = Path(source.codex_home)
    dest_home = Path(dest.codex_home)
    if source_home.resolve() == dest_home.resolve():
        raise BlockedError("source and destination CODEX_HOME must differ")

    detected = detect_codex_version()
    session = load_session(source, session_uuid)
    workspace = inspect_workspace(session)
    dest_rollouts, _ = find_rollouts(dest_home, session_uuid)

    reasons: list[str] = []
    status = "READY"
    if session.compatibility == BLOCKED:
        status = "BLOCKED"
        reasons.extend(session.reasons)
    elif session.compatibility != SUPPORTED:
        status = "UNSUPPORTED"
        reasons.extend(session.reasons)
    elif session.classification == "compacted":
        from .compatibility import COMPACTED_NATIVE_RESUME_VERIFIED

        if not COMPACTED_NATIVE_RESUME_VERIFIED:
            status = "UNSUPPORTED"
            reasons.append("compacted migration awaits native resume verification")
    sync = {
        "relation": "missing",
        "destination_path": None,
        "destination_sha256": None,
        "destination_size": None,
    }
    if len(dest_rollouts) > 1:
        if status not in {"BLOCKED", "UNSUPPORTED"}:
            status = "UNSUPPORTED"
        reasons.append("destination has multiple rollout files")
        sync["relation"] = "unsupported"
    elif len(dest_rollouts) == 1 and len(session.rollout_paths) == 1:
        dest_path = dest_rollouts[0]
        assert_regular_file(dest_path)
        assert_not_credential(dest_path)
        assert_no_traversal(dest_path, dest_home)
        assert_safe_permissions(dest_path)
        validate_jsonl(dest_path)
        relation = rollout_relation(Path(session.rollout_paths[0]), dest_path)
        sync = {
            "relation": relation,
            "destination_path": str(dest_path),
            "destination_sha256": sha256_file(dest_path),
            "destination_size": dest_path.stat().st_size,
        }
        if status == "READY":
            if relation == "equal":
                status = "ALREADY_SYNCED"
                reasons.append("destination already matches source")
            elif relation == "fast_forward":
                status = "FAST_FORWARD"
                reasons.append("destination rollout is an older prefix of source")
            elif relation == "destination_newer":
                status = "DESTINATION_NEWER"
                reasons.append("destination rollout is newer than source")
            else:
                status = "CONFLICT"
                reasons.append("source and destination rollouts diverged")
    elif dest_rollouts:
        status = "BLOCKED"
        reasons.append("destination already has this session UUID")
    if writer_lock_present(source_home, session_uuid):
        status = "BLOCKED"
        reasons.append("source writer lock is present")
    if dest_rollouts and writer_lock_present(dest_home, session_uuid):
        status = "BLOCKED"
        reasons.append("destination writer lock is present")
    if check_processes:
        from .locking import destination_conflict_reasons, source_conflict_reasons

        for reason in source_conflict_reasons(str(source_home), session.rollout_paths):
            status = "BLOCKED"
            reasons.append(reason)
        for reason in destination_conflict_reasons(str(dest_home)):
            status = "BLOCKED"
            reasons.append(reason)

    known_ids = {session_uuid}
    graph = build_graph([Path(item) for item in session.rollout_paths], known_ids)
    if graph["missing"] and status != "BLOCKED":
        status = "UNSUPPORTED"
        reasons.append("missing dependency: " + ", ".join(graph["missing"]))
    if graph["circular"] and status != "BLOCKED":
        status = "UNSUPPORTED"
        reasons.append("circular dependency")

    files = []
    for raw in session.rollout_paths:
        path = Path(raw)
        assert_regular_file(path)
        assert_not_credential(path)
        assert_no_traversal(path, source_home)
        assert_safe_permissions(path)
        rel = _relative_under_home(path, source_home)
        destination = dest_home / rel
        if sync.get("destination_path"):
            destination = Path(sync["destination_path"])
        files.append(
            {
                "relative": str(rel),
                "source": str(path),
                "destination": str(destination),
                "sha256": sha256_file(path),
                "size": path.stat().st_size,
            }
        )

    resume = None
    if session.cwd:
        resume = (
            f"cd {session.cwd} && CODEX_HOME={dest_home} codex resume {session_uuid}"
        )

    return {
        "status": status,
        "reasons": reasons,
        "tool_version": __version__,
        "codex_cli": detected.raw,
        "codex_version": detected.version,
        "source_profile": source.name,
        "destination_profile": dest.name,
        "source_home": str(source_home),
        "destination_home": str(dest_home),
        "session_uuid": session_uuid,
        "session": session.to_dict(),
        "workspace": workspace,
        "files": files,
        "sync": sync,
        "dependency_graph": graph,
        "resume_command": resume,
        "account_note": (
            "Account metadata is copied unchanged inside the rollout. "
            "This tool does not read auth.json and does not bypass account checks. "
            "If native resume rejects the session for account scope, stop."
        ),
    }


def apply_migration(
    paths: RuntimePaths,
    source_name: str,
    dest_name: str,
    session_uuid: str,
    *,
    home_root: Path | None = None,
    check_processes: bool = True,
    fault: str | None = None,
) -> dict:
    plan = plan_migration(
        paths,
        source_name,
        dest_name,
        session_uuid,
        home_root=home_root,
        check_processes=check_processes,
    )
    require_supported(plan["codex_version"], allow_apply=True)
    if plan["status"] == "UNSUPPORTED":
        raise UnsupportedError("; ".join(plan["reasons"]) or "session unsupported")
    if plan["status"] not in APPLY_STATUSES:
        raise BlockedError("; ".join(plan["reasons"]) or "migration blocked")
    if len(plan["files"]) != 1:
        raise UnsupportedError("apply supports only a single rollout file")
    fast_forward = plan["status"] == "FAST_FORWARD"

    migration_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
    ensure_runtime_dirs(paths)
    manifest = {
        "migration_id": migration_id,
        "tool_version": __version__,
        "codex_cli_version": plan["codex_cli"],
        "source_profile": source_name,
        "destination_profile": dest_name,
        "source_home": plan["source_home"],
        "destination_home": plan["destination_home"],
        "session_uuid": plan["session_uuid"],
        "workspace": plan["session"].get("cwd"),
        "timestamp": _now(),
        "rollouts": plan["files"],
        "dependencies": plan.get("dependency_graph", {}).get("edges", []),
        "mode": "fast_forward" if fast_forward else "copy",
        "created_files": [],
        "updated_files": [],
        "previous_destination_sha256": (plan.get("sync") or {}).get("destination_sha256"),
        "backup_references": [],
        "status": "STARTED",
        "verification_status": "NOT_RUN",
        "error": None,
        "resume_command": plan["resume_command"],
    }
    write_json_atomic(manifest_path(paths, migration_id), manifest)
    _log(paths, f"migration {migration_id} started {source_name}->{dest_name} {session_uuid}")

    with MigrationLock(paths):
        if check_processes:
            assert_destination_idle(plan["destination_home"])
        source_file = Path(plan["files"][0]["source"])
        dest_file = Path(plan["files"][0]["destination"])
        expected = plan["files"][0]["sha256"]
        assert_same_hash(source_file, expected)
        previous_hash = manifest["previous_destination_sha256"]
        if fast_forward:
            if not dest_file.exists() or dest_file.is_symlink():
                raise BlockedError("destination rollout disappeared before fast-forward")
            assert_same_hash(dest_file, previous_hash)
            if rollout_relation(source_file, dest_file) != "fast_forward":
                raise BlockedError("destination is no longer an older prefix of source")
            manifest["backup_references"] = backup_existing(
                paths, migration_id, [dest_file, source_file]
            )
            if not manifest["backup_references"] or manifest["backup_references"][0]["sha256"] != previous_hash:
                raise IntegrityError("destination backup hash mismatch")
            write_json_atomic(manifest_path(paths, migration_id), manifest)
        elif dest_file.exists() or dest_file.is_symlink():
            raise BlockedError("destination file already exists")

        staging_dir = Path(plan["destination_home"]) / ".codex-migrate-staging" / migration_id
        staging_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(staging_dir, 0o700)
        staging_file = staging_dir / source_file.name
        manifest["status"] = "COPYING"
        write_json_atomic(manifest_path(paths, migration_id), manifest)
        replaced = False
        try:
            if fault == "source_changed":
                # Test hook: simulate a race by refusing a mismatched rehash.
                raise IntegrityError("source changed during migration")
            shutil.copy2(source_file, staging_file)
            os.chmod(staging_file, 0o600)
            assert_same_hash(staging_file, expected)
            validate_jsonl(staging_file)
            if fault == "interrupt":
                raise IntegrityError("interrupted migration")
            # Recheck immediately before commit.
            assert_same_hash(source_file, expected)
            if writer_lock_present(Path(plan["source_home"]), plan["session_uuid"]):
                raise BlockedError("source writer lock appeared before commit")
            if writer_lock_present(Path(plan["destination_home"]), plan["session_uuid"]):
                raise BlockedError("destination writer lock appeared before commit")
            if check_processes:
                from .locking import destination_conflict_reasons, source_conflict_reasons

                late = source_conflict_reasons(plan["source_home"], [str(source_file)])
                late.extend(destination_conflict_reasons(plan["destination_home"]))
                if late:
                    raise BlockedError("; ".join(late))
            if fast_forward:
                if fault == "dest_changed":
                    raise IntegrityError("destination changed during migration")
                assert_same_hash(dest_file, previous_hash)
                if rollout_relation(source_file, dest_file) != "fast_forward":
                    raise BlockedError("destination diverged before commit")
                _atomic_replace(staging_file, dest_file)
                replaced = True
            else:
                if dest_file.exists():
                    raise BlockedError("destination conflict appeared before commit")
                _exclusive_copy(staging_file, dest_file)
            assert_same_hash(dest_file, expected)
            assert_same_hash(source_file, expected)
        except Exception as exc:
            manifest["status"] = "FAILED"
            manifest["error"] = type(exc).__name__
            write_json_atomic(manifest_path(paths, migration_id), manifest)
            if dest_file.exists() and sha256_file(dest_file) == expected:
                # Leave the file; rollback can undo an unchanged result.
                if fast_forward and replaced:
                    manifest["updated_files"] = [str(dest_file)]
                elif not fast_forward:
                    manifest["created_files"] = [str(dest_file)]
                write_json_atomic(manifest_path(paths, migration_id), manifest)
            _log(paths, f"migration {migration_id} failed {type(exc).__name__}")
            raise
        finally:
            if staging_file.exists():
                staging_file.unlink()
            if staging_dir.exists():
                try:
                    staging_dir.rmdir()
                except OSError:
                    pass

        if fast_forward:
            manifest["updated_files"] = [str(dest_file)]
        else:
            manifest["created_files"] = [str(dest_file)]
            manifest["backup_references"] = backup_existing(paths, migration_id, [dest_file])
        manifest["status"] = "FILES_COPIED"
        write_json_atomic(manifest_path(paths, migration_id), manifest)
        _log(paths, f"migration {migration_id} files copied")

    verified = verify_destination(
        paths,
        dest_name,
        plan["session_uuid"],
        home_root=home_root,
        expected_sha256=plan["files"][0]["sha256"],
    )
    manifest["verification_status"] = verified["status"]
    if verified["status"] == "INTEGRITY_VERIFIED":
        manifest["status"] = "INTEGRITY_VERIFIED"
    write_json_atomic(manifest_path(paths, migration_id), manifest)
    manifest["plan"] = {
        "workspace": plan["workspace"],
        "resume_command": plan["resume_command"],
        "account_note": plan["account_note"],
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
    profile = get_profile(paths, profile_name, home_root=home_root)
    session = load_session(profile, session_uuid)
    home = Path(profile.codex_home)
    rollouts, _ = find_rollouts(home, session.uuid)
    if len(rollouts) != 1:
        return {
            "status": "UNSUPPORTED",
            "reason": "verify currently checks a single rollout only",
            "session": session.to_dict(),
        }
    digest = sha256_file(rollouts[0])
    validate_jsonl(rollouts[0])
    if expected_sha256 and digest != expected_sha256:
        raise IntegrityError("destination SHA256 does not match expected value")
    return {
        "status": "INTEGRITY_VERIFIED",
        "profile": profile_name,
        "session_uuid": session.uuid,
        "sha256": digest,
        "session": session.to_dict(),
        "note": (
            "File integrity is verified. Native resume and context preservation "
            "are not verified by this command."
        ),
    }
