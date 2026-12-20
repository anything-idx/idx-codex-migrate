from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from .errors import MigrateError, UnsupportedError

STATE_DB = "state_5.sqlite"
HISTORY_DB = "thread_history_1.sqlite"
CHECKPOINT_TABLE = "thread_history_projection_state"
HISTORY_TABLES = ("thread_items", "thread_realtime_items", "thread_turns", CHECKPOINT_TABLE)
BUSY_TIMEOUT_SECONDS = 15
SQLITE_HOME_RE = re.compile(r"""^\s*sqlite_home\s*=\s*(["'])(.+?)\1""")


@dataclass(frozen=True)
class SelectedRollout:
    path: Path
    archived: bool


def _database(home: Path, name: str) -> Path:
    try:
        lines = (home / "config.toml").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        lines = []
    for line in lines:
        if line.lstrip().startswith("["):
            break
        match = SQLITE_HOME_RE.match(line)
        if match:
            return home / Path(match.group(2)).expanduser() / name
    return home / name


def _read_uri(database: Path) -> str:
    live = database.with_name(database.name + "-wal").exists()
    return f"file:{quote(str(database))}?mode=ro{'' if live else '&immutable=1'}"


def _read_one(home: Path, name: str, query: str, value: str) -> tuple | None:
    database = _database(home, name)
    if not database.is_file():
        return None
    try:
        with closing(
            sqlite3.connect(_read_uri(database), uri=True, timeout=BUSY_TIMEOUT_SECONDS)
        ) as connection:
            return connection.execute(query, (value,)).fetchone()
    except sqlite3.Error as exc:
        raise UnsupportedError(f"cannot read Codex database {database}: {exc}") from exc


@contextmanager
def _transaction(database: Path) -> Iterator[sqlite3.Connection]:
    try:
        with closing(
            sqlite3.connect(
                f"file:{quote(str(database))}?mode=rw",
                uri=True,
                timeout=BUSY_TIMEOUT_SECONDS,
                isolation_level=None,
            )
        ) as connection:
            connection.execute("PRAGMA synchronous = FULL")
            yield connection
    except sqlite3.Error as exc:
        raise MigrateError(f"cannot update Codex database {database}: {exc}") from exc


def selected_rollout(home: Path, thread_id: str) -> SelectedRollout | None:
    row = _read_one(
        home, STATE_DB, "SELECT rollout_path, archived FROM threads WHERE id = ?", thread_id
    )
    return SelectedRollout(Path(row[0]), bool(row[1])) if row else None


def select_rollout(home: Path, thread_id: str, previous: Path, replacement: Path) -> None:
    with _transaction(_database(home, STATE_DB)) as connection:
        updated = connection.execute(
            "UPDATE threads SET rollout_path = ? WHERE id = ? AND rollout_path = ?",
            (str(replacement), thread_id, str(previous)),
        ).rowcount
    if updated != 1:
        raise MigrateError("Codex changed the selected rollout during the operation")


def share_database(first: Path, second: Path) -> bool:
    return any(
        _database(first, name).resolve() == _database(second, name).resolve()
        for name in (STATE_DB, HISTORY_DB)
    )


def has_history_index(home: Path) -> bool:
    return _database(home, HISTORY_DB).is_file()


def history_checkpoint(home: Path, rollout_id: str) -> int:
    row = _read_one(
        home,
        HISTORY_DB,
        f"SELECT next_rollout_byte_offset FROM {CHECKPOINT_TABLE} WHERE thread_id = ?",
        rollout_id,
    )
    return row[0] if row else 0


def _delete_history(connection: sqlite3.Connection, rollout_id: str) -> None:
    for table in HISTORY_TABLES:
        connection.execute(f"DELETE FROM main.{table} WHERE thread_id = ?", (rollout_id,))


def reset_history(home: Path, rollout_id: str) -> None:
    with _transaction(_database(home, HISTORY_DB)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        _delete_history(connection, rollout_id)
        connection.execute("COMMIT")


def drop_stale_history(home: Path, rollout_id: str, kept_bytes: int) -> None:
    if history_checkpoint(home, rollout_id) > kept_bytes:
        reset_history(home, rollout_id)


def copy_history(source_home: Path, dest_home: Path, rollout_id: str) -> None:
    source = _database(source_home, HISTORY_DB)
    with _transaction(_database(dest_home, HISTORY_DB)) as connection:
        connection.execute("ATTACH DATABASE ? AS origin", (f"file:{quote(str(source))}?mode=ro",))
        connection.execute("BEGIN IMMEDIATE")
        _delete_history(connection, rollout_id)
        for table in HISTORY_TABLES:
            columns, origin = (
                [row[1] for row in connection.execute(f"PRAGMA {schema}.table_info({table})")]
                for schema in ("main", "origin")
            )
            if set(columns) != set(origin):
                raise UnsupportedError("source and destination Codex databases differ in schema")
            names = ", ".join(f'"{column}"' for column in columns)
            connection.execute(
                f"INSERT INTO main.{table} ({names}) "
                f"SELECT {names} FROM origin.{table} WHERE thread_id = ?",
                (rollout_id,),
            )
        connection.execute("COMMIT")
