from __future__ import annotations

import fcntl
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TextIO

from .errors import BlockedError
from .paths import RuntimePaths, ensure_runtime_dirs

PROC = Path("/proc")
WRITER_LOCK_DIR = "thread-writer-locks"
COORDINATION_LOCK = ".coordination.lock"
COORDINATION_TIMEOUT_SECONDS = 30
COORDINATION_POLL_SECONDS = 0.05
WRITER_ACTIVE = "session is open in Codex in profile home {home}; close it there and retry"


@contextmanager
def migration_lock(paths: RuntimePaths) -> Iterator[None]:
    ensure_runtime_dirs(paths)
    lock_path = paths.lock_dir / "migration.lock"
    with lock_path.open("a+", encoding="utf-8") as handle:
        os.chmod(lock_path, 0o600)
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise BlockedError("another codex-migrate operation holds the migration lock") from exc
        yield


def _open_lock(path: Path) -> TextIO:
    return os.fdopen(os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), "r+")


def _share_coordination(handle: TextIO) -> None:
    deadline = time.monotonic() + COORDINATION_TIMEOUT_SECONDS
    while True:
        try:
            fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return
        except BlockingIOError as exc:
            if time.monotonic() >= deadline:
                raise BlockedError("Codex holds its writer coordination lock; retry later") from exc
            time.sleep(COORDINATION_POLL_SECONDS)


@contextmanager
def writer_lease(home: Path, session_uuid: str) -> Iterator[None]:
    directory = home / WRITER_LOCK_DIR
    directory.mkdir(mode=0o700, exist_ok=True)
    coordination = directory / COORDINATION_LOCK
    lock_path = directory / f"{session_uuid}.lock"
    with _open_lock(coordination) as shared:
        _share_coordination(shared)
        lock = _open_lock(lock_path)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            lock.close()
            raise BlockedError(WRITER_ACTIVE.format(home=home)) from exc
    try:
        yield
    finally:
        with lock, _open_lock(coordination) as exclusive:
            try:
                fcntl.flock(exclusive, fcntl.LOCK_EX | fcntl.LOCK_NB)
                lock_path.unlink(missing_ok=True)
            except BlockingIOError:
                pass


def writer_lock_held(home: Path, session_uuid: str) -> bool:
    try:
        inode = str((home / WRITER_LOCK_DIR / f"{session_uuid}.lock").stat().st_ino)
    except FileNotFoundError:
        return False
    rows = (line.split() for line in (PROC / "locks").read_text(encoding="utf-8").splitlines())
    return any(
        len(row) > 5 and row[1] == "FLOCK" and row[5].rsplit(":", 1)[-1] == inode for row in rows
    )


def _writable(process: str, descriptor: str) -> bool:
    for line in (PROC / process / "fdinfo" / descriptor).read_text(encoding="utf-8").splitlines():
        if line.startswith("flags:"):
            return int(line.split()[1], 8) & os.O_ACCMODE != os.O_RDONLY
    return True


def _writes_any(process: str, wanted: set[str]) -> bool:
    directory = f"{PROC}/{process}/fd"
    try:
        descriptors = os.listdir(directory)
    except OSError:
        return False
    for descriptor in descriptors:
        try:
            if os.readlink(f"{directory}/{descriptor}") in wanted:
                if _writable(process, descriptor):
                    return True
        except OSError:
            continue
    return False


def processes_writing(paths: list[Path]) -> list[int]:
    wanted = {os.path.realpath(path) for path in paths}
    others = (name for name in os.listdir(PROC) if name.isdigit() and int(name) != os.getpid())
    return sorted(int(process) for process in others if _writes_any(process, wanted))
