from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .errors import MigrateError, UsageError
from .locking import writer_lock_present
from .profiles import Profile
from .security import UUID_RE, assert_no_traversal, require_uuid
from .session import BLOCKED, UNSUPPORTED, SessionInfo, inspect_session

ACTIVE_DIR = "sessions"
ARCHIVED_DIR = "archived_sessions"
ROLLOUT_RE = re.compile(
    rf"rollout-.+-({UUID_RE.pattern})(?:_[0-9a-fA-F-]+)?\.jsonl(?:\.zst)?"
)


def _group_rollouts(root: Path) -> dict[str, list[Path]]:
    grouped: dict[str, list[Path]] = {}
    if root.is_symlink():
        return grouped
    for path in sorted(root.rglob("rollout-*")):
        match = ROLLOUT_RE.fullmatch(path.name)
        if match and not path.is_symlink() and path.is_file():
            grouped.setdefault(match.group(1).lower(), []).append(path)
    return grouped


def _index_titles(home: Path) -> dict[str, str]:
    titles: dict[str, str] = {}
    index = home / "session_index.jsonl"
    if index.is_symlink() or not index.is_file():
        return titles
    try:
        lines = index.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return titles
    for raw in lines:
        try:
            item = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(item, dict):
            continue
        session_id = item.get("id") or item.get("session_id") or item.get("thread_id")
        title = item.get("thread_name") or item.get("title") or item.get("name")
        if isinstance(session_id, str) and isinstance(title, str):
            titles[session_id.lower()] = title
    return titles


def find_rollouts(home: Path, uuid: str) -> tuple[list[Path], bool]:
    active = _group_rollouts(home / ACTIVE_DIR).get(uuid)
    if active:
        return active, False
    archived = _group_rollouts(home / ARCHIVED_DIR).get(uuid, [])
    return archived, bool(archived)


def _load(
    profile: Profile, uuid: str, rollouts: list[Path], archived: bool, titles: dict[str, str]
) -> SessionInfo:
    home = Path(profile.codex_home)
    for path in rollouts:
        assert_no_traversal(path, home)
    return inspect_session(
        profile=profile.name,
        uuid=uuid,
        rollouts=rollouts,
        writer_lock=writer_lock_present(home, uuid),
        archived=archived,
        title_hint=titles.get(uuid),
    )


def _load_or_report(
    profile: Profile, uuid: str, rollouts: list[Path], archived: bool, titles: dict[str, str]
) -> SessionInfo:
    try:
        return _load(profile, uuid, rollouts, archived, titles)
    except (MigrateError, OSError) as exc:
        locked = writer_lock_present(Path(profile.codex_home), uuid)
        return SessionInfo(
            uuid=uuid,
            profile=profile.name,
            classification="unreadable",
            compatibility=BLOCKED if locked else UNSUPPORTED,
            title=titles.get(uuid),
            writer_lock=locked,
            archived=archived,
            reasons=[str(exc)],
            rollout_paths=[str(path) for path in rollouts],
        )


def list_sessions(
    profile: Profile,
    *,
    cwd: str | None = None,
    include_archived: bool = False,
) -> list[SessionInfo]:
    home = Path(profile.codex_home)
    titles = _index_titles(home)
    active = _group_rollouts(home / ACTIVE_DIR)
    archived = _group_rollouts(home / ARCHIVED_DIR) if include_archived else {}
    sessions = [
        _load_or_report(profile, uuid, rollouts, uuid not in active, titles)
        for uuid, rollouts in (archived | active).items()
    ]
    if cwd:
        wanted = os.path.realpath(cwd)
        sessions = [item for item in sessions if item.cwd and os.path.realpath(item.cwd) == wanted]
    return sorted(sessions, key=lambda item: item.updated or "", reverse=True)


def load_session(profile: Profile, uuid: str) -> SessionInfo:
    uuid = require_uuid(uuid)
    home = Path(profile.codex_home)
    rollouts, archived = find_rollouts(home, uuid)
    if not rollouts:
        raise UsageError(f"session {uuid} not found in profile {profile.name}")
    return _load(profile, uuid, rollouts, archived, _index_titles(home))
