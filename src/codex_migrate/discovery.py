from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from . import stores
from .codex_state import selected_rollout
from .errors import MigrateError, UsageError
from .locking import writer_lock_held
from .profiles import Profile
from .rollout import ACTIVE_DIR, ARCHIVED_DIR, RolloutFile
from .security import assert_no_traversal, require_uuid
from .session import BLOCKED, UNSUPPORTED, SessionInfo, inspect_session


@dataclass(frozen=True)
class SessionFiles:
    rollouts: list[RolloutFile]
    selected: RolloutFile


def index_rollouts(home: Path) -> dict[str, RolloutFile]:
    index: dict[str, RolloutFile] = {}
    for root in (home / ACTIVE_DIR, home / ARCHIVED_DIR):
        if root.is_symlink():
            continue
        for path in sorted(root.rglob("rollout-*")):
            rollout = RolloutFile.parse(path)
            if rollout and not path.is_symlink() and path.is_file():
                index.setdefault(rollout.rollout_id, rollout)
    return index


def session_rollouts(index: dict[str, RolloutFile]) -> dict[str, list[RolloutFile]]:
    sessions: dict[str, list[RolloutFile]] = {}
    for rollout in sorted(index.values(), key=lambda item: item.plain_name):
        sessions.setdefault(rollout.thread_id, []).append(rollout)
    return sessions


def session_files(home: Path, uuid: str, index: dict[str, RolloutFile]) -> SessionFiles | None:
    rollouts = session_rollouts(index).get(uuid)
    return _select(home, uuid, rollouts) if rollouts else None


def _select(home: Path, uuid: str, rollouts: list[RolloutFile]) -> SessionFiles:
    selected = rollouts[-1]
    if len(rollouts) > 1:
        row = selected_rollout(home, uuid)
        current = RolloutFile.parse(row.path) if row else None
        selected = next(
            (item for item in rollouts if current and item.rollout_id == current.rollout_id),
            selected,
        )
    return SessionFiles(rollouts, selected)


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
        session_id = item.get("id")
        title = item.get("thread_name")
        if isinstance(session_id, str) and isinstance(title, str):
            titles[session_id.lower()] = title
    return titles


def _load(
    profile: Profile,
    uuid: str,
    rollouts: list[RolloutFile],
    index: dict[str, RolloutFile],
    titles: dict[str, str],
) -> SessionInfo:
    home = Path(profile.home)
    files = _select(home, uuid, rollouts)
    for rollout in files.rollouts:
        assert_no_traversal(rollout.path, home)
    return inspect_session(
        profile=profile.name,
        home=home,
        rollouts=files.rollouts,
        selected=files.selected,
        index=index,
        writer_lock=writer_lock_held(home, uuid),
        title_hint=titles.get(uuid),
    )


def _load_or_report(
    profile: Profile,
    uuid: str,
    rollouts: list[RolloutFile],
    index: dict[str, RolloutFile],
    titles: dict[str, str],
) -> SessionInfo:
    try:
        return _load(profile, uuid, rollouts, index, titles)
    except (MigrateError, OSError) as exc:
        home = Path(profile.home)
        paths = [item.path for item in rollouts]
        locked = writer_lock_held(home, uuid)
        return SessionInfo(
            uuid=uuid,
            profile=profile.name,
            classification="unreadable",
            compatibility=BLOCKED if locked else UNSUPPORTED,
            title=titles.get(uuid),
            writer_lock=locked,
            archived=all(path.is_relative_to(home / ARCHIVED_DIR) for path in paths),
            reasons=[str(exc)],
            rollout_paths=[str(path) for path in paths],
        )


def list_sessions(
    profile: Profile, *, cwd: str | None = None, include_archived: bool = False
) -> list[SessionInfo]:
    if profile.tool != "codex":
        sessions = list(stores.sessions(profile, include_archived))
    else:
        home = Path(profile.home)
        titles = _index_titles(home)
        index = index_rollouts(home)
        active = home / ACTIVE_DIR
        sessions = [
            _load_or_report(profile, uuid, rollouts, index, titles)
            for uuid, rollouts in session_rollouts(index).items()
            if include_archived or any(item.path.is_relative_to(active) for item in rollouts)
        ]
    if cwd:
        target = os.path.realpath(cwd)
        sessions = [item for item in sessions if item.cwd and os.path.realpath(item.cwd) == target]
    return sorted(sessions, key=lambda item: (item.updated or "", item.uuid), reverse=True)


def find_session(profile: Profile, uuid: str) -> tuple[list[RolloutFile], dict[str, RolloutFile]]:
    index = index_rollouts(Path(profile.home))
    rollouts = session_rollouts(index).get(uuid)
    if not rollouts:
        raise UsageError(f"session {uuid} not found in profile {profile.name}")
    return rollouts, index


def load_session(profile: Profile, uuid: str) -> SessionInfo:
    uuid = require_uuid(uuid)
    if profile.tool != "codex":
        return stores.load(profile, uuid).info
    rollouts, index = find_session(profile, uuid)
    return _load(profile, uuid, rollouts, index, _index_titles(Path(profile.home)))
