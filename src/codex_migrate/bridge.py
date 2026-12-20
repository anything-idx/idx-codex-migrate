from __future__ import annotations

import os
import shlex
from datetime import datetime
from pathlib import Path

from . import __version__, claude, codex_import, grok, stores
from .codex_state import selected_rollout
from .compatibility import detect_version, parse_version, session_version_issue, version_issue
from .discovery import index_rollouts, load_session
from .errors import BlockedError, IntegrityError, UnsupportedError, UsageError
from .locking import processes_writing
from .profiles import ENV, STORES, Profile
from .rollout import ARCHIVED_DIR, RolloutFile, compare_rollouts, measure_rollout, rollout_sha256
from .security import check_path, require_uuid
from .session import BLOCKED, UNSUPPORTED, SessionInfo
from .storage import copy_private, staged_rollout
from .sync import (
    ALREADY_SYNCED,
    CONFLICT,
    DESTINATION_NEWER,
    FAST_FORWARD,
    READY,
    dependent_sessions,
)
from .transcript import (
    Transcript,
    append_records,
    codex_records,
    independent_imports,
    legacy_marker,
    milliseconds,
    read_codex,
)
from .workspace import inspect_workspace

VERSIONS = {"claude": "2.1.353", "grok": "2.0.25"}


def _read(profile: Profile, uuid: str, leased: bool) -> Transcript:
    if profile.tool != "codex":
        return stores.load(profile, uuid)
    info = load_session(profile, uuid)
    if info.compatibility == UNSUPPORTED:
        raise UnsupportedError("; ".join(info.reasons))
    if info.writer_lock and leased:
        info.reasons.clear()
        info.writer_lock = False
        info.compatibility = "SUPPORTED"
    paths = [Path(p) for p in info.rollout_paths]
    for path in paths + [Path(a["path"]) for a in info.ancestors]:
        check_path(Path(profile.home), path)
    path = next(p for p in paths if RolloutFile.parse(p).rollout_id == info.selected_rollout)
    result = read_codex(info, path)
    if not result.messages:
        raise UnsupportedError("no visible Codex messages to convert")
    return result


def _destination(profile: Profile, source: Transcript) -> Path:
    info = source.info
    root = Path(profile.home) / STORES[profile.tool]
    if profile.tool == "claude":
        return root / claude.project_name(info.cwd) / f"{info.uuid}.jsonl"
    if profile.tool == "grok":
        return root / info.uuid / "session.sqlite"
    stamp = datetime.fromisoformat(
        (info.created or source.messages[0].timestamp).replace("Z", "+00:00")
    )
    return (
        root / stamp.strftime("%Y/%m/%d") / f"rollout-{stamp:%Y-%m-%dT%H-%M-%S}-{info.uuid}.jsonl"
    )


def _compare(source: Transcript, current: Transcript | None, native: bool) -> tuple[str, int]:
    if not current:
        return READY, 0
    common = 0
    for left, right in zip(source.messages, current.messages, strict=False):
        if left != right:
            return CONFLICT, common
        common += 1
    if native:
        comp = compare_rollouts(source.path, current.path)
        if comp.source_sha256 == comp.dest_sha256:
            return ALREADY_SYNCED, common
        if comp.common_bytes == comp.dest_size:
            return FAST_FORWARD, common
        if comp.common_bytes == comp.source_size:
            return DESTINATION_NEWER, common
        return CONFLICT, common
    if len(source.messages) != common:
        return FAST_FORWARD, common
    if len(current.messages) != common:
        return DESTINATION_NEWER, common
    return ALREADY_SYNCED, common


def _render(
    source: Transcript,
    current: Transcript | None,
    dest: Profile,
    target: Path,
    directory: Path,
    native: bool,
    settings: codex_import.Model | None,
    marker: str | None,
) -> None:
    path = directory / target.name
    if native:
        copy_private(source.path, path)
    else:
        if current:
            with staged_rollout(current.path, path, current.info.sha256) as staging:
                staging.rename(path)
        if dest.tool == "grok":
            grok.write(source, current, path)
        elif dest.tool == "claude":
            append_records(path, claude.encode(source, current))
        else:
            append_records(path, codex_records(source, current, settings, marker))
    info = SessionInfo(source.info.uuid, dest.name, dest.tool, "SUPPORTED")
    if dest.tool == "codex":
        converted = read_codex(current.info if current else info, path)
    else:
        converted = (claude if dest.tool == "claude" else grok).read(info, path)
    if source.messages != converted.messages:
        raise IntegrityError("converted conversation does not match source")


def _files(dest, target, source, current, status):
    home = Path(dest.home)
    paths = [target]
    if dest.tool == "grok":
        stores.check_database(home, target)
        paths.append(target.with_name("meta.json"))
    files = []
    for path in paths:
        check_path(home, path)
        previous = current.path if current and path == target else path
        if path != previous and path.exists():
            raise BlockedError("both plain and compressed destination rollouts exist")
        exists = previous.exists()
        if not current and exists:
            raise BlockedError(f"unrecognized file already exists: {path}")
        if current and not exists:
            raise BlockedError(f"destination session file is missing: {path}")
        digest, size = measure_rollout(previous) if exists else (None, 0)
        action = "replace" if exists else "create"
        files.append(
            dict(
                rollout_id=current.info.selected_rollout if current else source.info.uuid,
                source=str(source.path),
                destination=str(path),
                action=action if status in (READY, FAST_FORWARD) else "keep",
                previous_path=str(previous) if exists else None,
                previous_sha256=digest,
                common_bytes=size if dest.tool == "codex" else 0,
            )
        )
    return files


def _versions(source: Profile, dest: Profile, transcript: Transcript) -> dict[str, str]:
    versions = {}
    for tool in sorted({source.tool, dest.tool}):
        detected = detect_version(tool)
        versions[tool] = detected.raw
        if tool == "codex":
            issue = version_issue(detected.version)
            if source.tool == tool:
                issue = issue or session_version_issue(
                    transcript.info.cli_version, detected.version
                )
            if issue:
                raise UnsupportedError(issue)
        elif detected.version != VERSIONS[tool]:
            raise UnsupportedError(
                f"{tool} {detected.version} is untested; expected {VERSIONS[tool]}"
            )
    return versions


def _codex_target(plan, home: Path, target: Path, current: Transcript | None):
    uuid = plan["session_uuid"]
    marker = None
    if current and current.info.import_provider:
        settings = codex_import.verify_import(home, current.info)
    else:
        settings = codex_import.destination_model(home)
        if current:
            marker = legacy_marker(current)
            if dependent_sessions(index_rollouts(home), uuid, 0, {uuid}):
                raise BlockedError("another session depends on the legacy import")
            plan["warnings"].append("Repairing missing model metadata in a 0.6.0 import.")
    plan["codex_index"] = codex_import.index_plan(home, uuid, target, settings)
    plan["selected_rollout"] = None
    return settings, marker


def _prepare(plan: dict, source: Profile, dest: Profile, directory: Path | None) -> None:
    uuid = plan["session_uuid"]
    transcript = _read(source, uuid, directory is not None)
    info = transcript.info
    if not isinstance(info.cwd, str) or not os.path.isabs(info.cwd) or "\x00" in info.cwd:
        raise UnsupportedError("session needs an absolute workspace path")
    plan.update(session=info.to_dict(), workspace=inspect_workspace(info))
    if info.compatibility == BLOCKED:
        raise BlockedError("; ".join(info.reasons))
    versions = _versions(source, dest, transcript)
    if dest.tool == "codex" and source.tool != "codex":
        check_path(Path(dest.home), Path(dest.home) / "config.toml")
    try:
        current = _read(dest, uuid, directory is not None)
    except UsageError:
        current = None
    if not current and dest.tool == "claude" and claude.active(Path(dest.home), uuid):
        raise BlockedError("session is open in Claude Code")
    if current:
        if dest.tool == "codex":
            issue = session_version_issue(
                current.info.cli_version, parse_version(versions["codex"])
            )
            if issue:
                raise UnsupportedError(issue)
        if current.info.compatibility == BLOCKED:
            raise BlockedError("; ".join(current.info.reasons))
        if current.info.cwd != info.cwd:
            raise BlockedError("destination UUID belongs to a different workspace")
    target = current.path if current else _destination(dest, transcript)
    if dest.tool == "codex":
        row = selected_rollout(Path(dest.home), uuid)
        if current:
            target = RolloutFile.parse(target).plain_path
        elif row and row.archived:
            target = Path(dest.home) / ARCHIVED_DIR / target.name
        if row and row.path != target and not current:
            plan["selected_rollout"] = dict(previous=str(row.path), selected=str(target))
    native = source.tool == dest.tool == "claude"
    if native and current and independent_imports(transcript.path, current.path):
        native = False
    plan["comparison"] = "native_jsonl" if native else "visible_messages"
    status, common = _compare(transcript, current, native)
    settings = marker = None
    if (
        dest.tool == "codex"
        and source.tool != "codex"
        and status in (READY, FAST_FORWARD, ALREADY_SYNCED)
    ):
        if not current or current.info.imported:
            settings, marker = _codex_target(plan, Path(dest.home), target, current)
            if marker:
                status = FAST_FORWARD
        elif not current.info.model_provider or not current.info.model:
            raise UnsupportedError("existing Codex thread is missing provider or model")
    files = _files(dest, target, transcript, current, status)
    if marker:
        files[0]["common_bytes"] = 0
    if current and current.info.sha256 != files[0]["previous_sha256"]:
        raise IntegrityError("destination changed during conversion")
    watched = [Path(item["destination"]) for item in files] + [transcript.path]
    if current:
        watched.append(current.path)
    writers = processes_writing(watched)
    if writers:
        raise BlockedError("a process is writing this session: " + ", ".join(map(str, writers)))
    if not native:
        plan["warnings"].append(
            "Only ordered user and assistant text transfers on this route. "
            "Tool state, attachments, private reasoning and native settings stay local."
        )
    if status == CONFLICT:
        plan["reasons"].append("history diverged; both profiles are unchanged")
    if status == DESTINATION_NEWER:
        plan["reasons"].append("destination has additional history")
        plan["next_steps"].append(
            shlex.join(["codex-migrate", dest.name, source.name, uuid, "--dry-run"])
        )
    resume = "resume" if dest.tool == "codex" else "--resume"
    command = f"{ENV[dest.tool]}={shlex.quote(dest.home)} {dest.tool} {resume} {uuid}"
    if dest.tool == "codex" and target.is_relative_to(Path(dest.home) / ARCHIVED_DIR):
        plan["unarchive_command"] = f"CODEX_HOME={shlex.quote(dest.home)} codex unarchive {uuid}"
        plan["warnings"].append("unarchive before resume")
    plan.update(
        status=status,
        files=files,
        cli_versions=versions,
        codex_cli=versions.get("codex"),
        common_messages=common,
        source_only=len(transcript.messages) - common,
        destination_only=len(current.messages) - common if current else 0,
        resume_command=f"cd {shlex.quote(info.cwd)} && {command}",
    )
    if status not in (READY, FAST_FORWARD):
        return
    if not native:
        for msg in transcript.messages[common:]:
            milliseconds(msg.timestamp)
        if dest.tool == "grok" and not current and transcript.messages[0].role != "user":
            raise UnsupportedError(
                "Grok import needs a user message at the start of the new history"
            )
    if directory:
        _render(
            transcript,
            None if marker else current,
            dest,
            target,
            directory,
            native,
            settings,
            marker,
        )
        for item in files:
            generated = directory / Path(item["destination"]).name
            item.update(sha256=rollout_sha256(generated), size=generated.stat().st_size)


def prepare(source: Profile, dest: Profile, uuid: str, directory: Path | None = None) -> dict:
    plan = dict(
        source_tool=source.tool,
        destination_tool=dest.tool,
        tool_version=__version__,
        source_profile=source.name,
        destination_profile=dest.name,
        source_home=source.home,
        destination_home=dest.home,
        session_uuid=require_uuid(uuid),
        session={},
        workspace={},
        reasons=[],
        warnings=[],
        next_steps=[],
        files=[],
        selected_rollout=None,
        history_copies=[],
        account_note="No account or login files are transferred.",
    )
    try:
        _prepare(plan, source, dest, directory)
    except (ValueError, OverflowError, TypeError, AttributeError, KeyError) as exc:
        raise IntegrityError("invalid session data for conversion") from exc
    except (BlockedError, UnsupportedError) as exc:
        plan.update(
            status=BLOCKED if isinstance(exc, BlockedError) else UNSUPPORTED, reasons=[str(exc)]
        )
    return plan
