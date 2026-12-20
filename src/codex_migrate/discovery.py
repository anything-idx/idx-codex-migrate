"""Discover sessions from rollout files, index, and read-only SQLite."""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

from .errors import IntegrityError, UsageError
from .integrity import validate_jsonl
from .profiles import Profile
from .security import assert_no_traversal, assert_not_credential, assert_regular_file, require_uuid
from .session import SessionInfo, inspect_session

ROLLOUT_RE = re.compile(
    r"^rollout-.+-([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})(?:_[0-9a-fA-F-]+)?\.jsonl$"
)


def _home(profile: Profile) -> Path:
    return Path(profile.codex_home)


def writer_lock_present(home: Path, uuid: str) -> bool:
    """True only when Codex currently holds the thread writer flock.

    A leftover `{uuid}.lock` file is not treated as an active writer. The file
    is never deleted by this tool.
    """
    from .locking import thread_writer_held

    held = thread_writer_held(home, uuid)
    if held is None:
        # Unreadable lock state is unsafe; callers treat True as blocked.
        return True
    return held


def _iter_rollouts(root: Path) -> list[Path]:
    found: list[Path] = []
    if not root.is_dir() or root.is_symlink():
        return found
    for path in root.rglob("*.jsonl"):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            assert_no_traversal(path, root)
        except Exception:
            continue
        if ROLLOUT_RE.match(path.name):
            found.append(path)
    return found


def uuid_from_rollout(path: Path) -> str | None:
    match = ROLLOUT_RE.match(path.name)
    if not match:
        return None
    return match.group(1).lower()


def _index_titles(home: Path) -> dict[str, str]:
    titles: dict[str, str] = {}
    index = home / "session_index.jsonl"
    if not index.is_file() or index.is_symlink():
        return titles
    try:
        assert_not_credential(index)
        with index.open("r", encoding="utf-8") as handle:
            for raw in handle:
                if not raw.strip():
                    continue
                try:
                    item = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if not isinstance(item, dict):
                    continue
                session_id = item.get("id") or item.get("session_id") or item.get("thread_id")
                title = item.get("thread_name") or item.get("title") or item.get("name")
                if isinstance(session_id, str) and isinstance(title, str):
                    titles[session_id.lower()] = title
    except OSError:
        return titles
    return titles


def _sqlite_ids(home: Path) -> set[str]:
    """Read-only UUID hint. Missing or unknown schema is ignored."""
    ids: set[str] = set()
    for name in ("state_5.sqlite", "state.sqlite"):
        db = home / name
        if not db.is_file() or db.is_symlink():
            continue
        uri = f"file:{db}?mode=ro"
        try:
            conn = sqlite3.connect(uri, uri=True)
        except sqlite3.Error:
            continue
        try:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            for table in tables:
                columns = {
                    row[1] for row in conn.execute(f"PRAGMA table_info({table})")
                }
                id_col = None
                for candidate in ("id", "thread_id", "session_id"):
                    if candidate in columns:
                        id_col = candidate
                        break
                if not id_col:
                    continue
                for (value,) in conn.execute(f"SELECT {id_col} FROM {table}"):
                    if isinstance(value, str) and len(value) == 36:
                        ids.add(value.lower())
        except sqlite3.Error:
            pass
        finally:
            conn.close()
    return ids


def find_rollouts(home: Path, uuid: str) -> tuple[list[Path], bool]:
    uuid = require_uuid(uuid)
    active = [
        path
        for path in _iter_rollouts(home / "sessions")
        if uuid_from_rollout(path) == uuid
    ]
    archived = [
        path
        for path in _iter_rollouts(home / "archived_sessions")
        if uuid_from_rollout(path) == uuid
    ]
    active.sort()
    archived.sort()
    if active:
        return active, False
    return archived, bool(archived)


def list_sessions(
    profile: Profile,
    *,
    cwd: str | None = None,
    include_archived: bool = False,
) -> list[SessionInfo]:
    home = _home(profile)
    titles = _index_titles(home)
    # SQLite is only a hint; rollout files decide existence.
    _sqlite_ids(home)
    grouped: dict[str, list[Path]] = {}
    archived_flag: dict[str, bool] = {}
    for path in _iter_rollouts(home / "sessions"):
        uuid = uuid_from_rollout(path)
        if not uuid:
            continue
        grouped.setdefault(uuid, []).append(path)
        archived_flag[uuid] = False
    if include_archived:
        for path in _iter_rollouts(home / "archived_sessions"):
            uuid = uuid_from_rollout(path)
            if not uuid or uuid in grouped:
                continue
            grouped.setdefault(uuid, []).append(path)
            archived_flag[uuid] = True
    sessions: list[SessionInfo] = []
    for uuid, paths in grouped.items():
        paths.sort()
        try:
            for path in paths:
                assert_regular_file(path)
                assert_no_traversal(path, home)
            info = inspect_session(
                profile=profile.name,
                uuid=uuid,
                rollouts=paths,
                writer_lock=writer_lock_present(home, uuid),
                archived=archived_flag.get(uuid, False),
                title_hint=titles.get(uuid),
            )
        except IntegrityError:
            continue
        if cwd and info.cwd != cwd:
            continue
        sessions.append(info)
    sessions.sort(key=lambda item: item.updated or "", reverse=True)
    return sessions


def load_session(profile: Profile, uuid: str) -> SessionInfo:
    uuid = require_uuid(uuid)
    home = _home(profile)
    rollouts, archived = find_rollouts(home, uuid)
    if not rollouts:
        raise UsageError(f"session {uuid} not found in profile {profile.name}")
    for path in rollouts:
        assert_regular_file(path)
        assert_no_traversal(path, home)
        validate_jsonl(path)
    titles = _index_titles(home)
    return inspect_session(
        profile=profile.name,
        uuid=uuid,
        rollouts=rollouts,
        writer_lock=writer_lock_present(home, uuid),
        archived=archived,
        title_hint=titles.get(uuid),
    )
