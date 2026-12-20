from __future__ import annotations

import os
import sqlite3
from pathlib import Path

from . import claude, grok
from .errors import BlockedError, IntegrityError, MigrateError, UnsupportedError, UsageError
from .profiles import STORES, Profile
from .rollout import rollout_sha256
from .security import UUID_RE, check_path
from .session import BLOCKED, SUPPORTED, UNSUPPORTED, SessionInfo
from .transcript import Transcript, milliseconds


def check_database(home: Path, path: Path) -> None:
    check_path(home, path.with_name("meta.json"))
    for suffix in ("-wal", "-journal", "-shm"):
        sidecar = path.with_name(path.name + suffix)
        check_path(home, sidecar)
        if suffix != "-shm" and sidecar.exists() and sidecar.stat().st_size:
            raise BlockedError("Grok session has a pending journal; close Grok and retry")


def _index(profile: Profile, uuid: str = "*") -> dict[str, list[Path]]:
    home = Path(profile.home)
    root = home / STORES[profile.tool]
    found = {}
    if root.is_symlink() or root.parent.is_symlink():
        raise BlockedError("session directory crosses a symlink")
    pattern = f"*/{uuid}.jsonl" if profile.tool == "claude" else f"{uuid}/session.sqlite"
    for path in sorted(root.glob(pattern)):
        key = path.stem if profile.tool == "claude" else path.parent.name
        if UUID_RE.fullmatch(key):
            found.setdefault(key, []).append(path)
    return found


def _read(profile: Profile, uuid: str, paths: list[Path]) -> Transcript:
    if len(paths) != 1:
        raise BlockedError(f"ambiguous session {uuid} in {profile.name}")
    path = paths[0]
    home = Path(profile.home)
    check_path(home, path)
    if profile.tool == "grok":
        check_database(home, path)
        if not path.with_name("meta.json").is_file():
            raise BlockedError(
                "Grok metadata missing; check history and rollback an interrupted transfer"
            )
    info = SessionInfo(
        uuid,
        profile.name,
        profile.tool,
        SUPPORTED,
        rollout_paths=[str(path)],
        selected_rollout=uuid,
        rollout_size=path.stat().st_size,
        sha256=rollout_sha256(path),
    )
    try:
        transcript = (claude if profile.tool == "claude" else grok).read(info, path)
        if not isinstance(info.cwd, str) or not os.path.isabs(info.cwd) or "\x00" in info.cwd:
            raise UnsupportedError("session has no absolute workspace path")
        if not transcript.messages:
            raise UnsupportedError("session has no visible conversation")
        info.title = info.title or transcript.messages[0].text.splitlines()[0][:120]
        for message in transcript.messages:
            milliseconds(message.timestamp)
    except (
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        AttributeError,
        OverflowError,
        sqlite3.Error,
    ) as exc:
        raise IntegrityError(f"invalid {profile.tool} session: {uuid}") from exc
    if profile.tool == "claude" and claude.active(home, uuid):
        info.compatibility = BLOCKED
        info.writer_lock = True
        info.reasons.append("session is open in Claude Code")
    return transcript


def load(profile: Profile, uuid: str) -> Transcript:
    paths = _index(profile, uuid).get(uuid)
    if not paths:
        raise UsageError(f"session {uuid} not found in profile {profile.name}")
    return _read(profile, uuid, paths)


def sessions(profile: Profile, include_archived: bool):
    for uuid, paths in _index(profile).items():
        try:
            info = _read(profile, uuid, paths).info
        except (MigrateError, OSError) as exc:
            status = BLOCKED if isinstance(exc, BlockedError) else UNSUPPORTED
            info = SessionInfo(
                uuid,
                profile.name,
                "unreadable",
                status,
                reasons=[str(exc)],
                rollout_paths=list(map(str, paths)),
            )
        if not info.archived or include_archived:
            yield info
