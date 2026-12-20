"""Migration lock and Codex process detection. Never kills processes."""

from __future__ import annotations

import fcntl
import os
from pathlib import Path

from .errors import BlockedError
from .paths import RuntimePaths, ensure_runtime_dirs


class MigrationLock:
    def __init__(self, paths: RuntimePaths) -> None:
        self.paths = paths
        self._handle = None

    def __enter__(self) -> "MigrationLock":
        ensure_runtime_dirs(self.paths)
        lock_path = self.paths.lock_dir / "migration.lock"
        self._handle = lock_path.open("a+", encoding="utf-8")
        os.chmod(lock_path, 0o600)
        try:
            fcntl.flock(self._handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            self._handle.close()
            self._handle = None
            raise BlockedError("another codex-migrate operation holds the migration lock") from exc
        self._handle.seek(0)
        self._handle.truncate()
        self._handle.write(str(os.getpid()))
        self._handle.flush()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._handle is None:
            return
        try:
            fcntl.flock(self._handle.fileno(), fcntl.LOCK_UN)
        finally:
            self._handle.close()
            self._handle = None


def _environ_value(pid: str, key: str) -> str | None:
    path = Path("/proc") / pid / "environ"
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    prefix = key.encode("utf-8") + b"="
    for item in raw.split(b"\0"):
        if item.startswith(prefix):
            return item[len(prefix) :].decode("utf-8", "replace")
    return None


def _cmdline(pid: str) -> str:
    try:
        raw = (Path("/proc") / pid / "cmdline").read_bytes()
    except OSError:
        return ""
    return raw.replace(b"\0", b" ").decode("utf-8", "replace").strip()


def codex_processes_for_home(codex_home: str) -> list[dict]:
    """Return Codex processes whose CODEX_HOME matches. Does not signal them."""
    found: list[dict] = []
    home = str(Path(codex_home).resolve())
    proc = Path("/proc")
    if not proc.is_dir():
        return found
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        cmdline = _cmdline(entry.name)
        if not cmdline:
            continue
        first = cmdline.split(" ", 1)[0]
        base = Path(first).name
        looks_like_codex = (
            base == "codex"
            or first.endswith("/codex")
            or cmdline.startswith("codex ")
            or " codex " in f" {cmdline} "
            or cmdline.rstrip().endswith("/codex")
            or "/codex " in cmdline
        )
        if not looks_like_codex:
            continue
        env_home = _environ_value(entry.name, "CODEX_HOME")
        if env_home is None:
            # Default home is ~/.codex only when CODEX_HOME is unset.
            continue
        try:
            resolved = str(Path(env_home).resolve())
        except OSError:
            resolved = env_home
        if resolved == home:
            found.append({"pid": int(entry.name), "cmdline": cmdline[:200]})
    return found


def assert_destination_idle(codex_home: str) -> None:
    processes = codex_processes_for_home(codex_home)
    if processes:
        pids = ", ".join(str(item["pid"]) for item in processes)
        raise BlockedError(
            f"destination profile has active Codex process(es): {pids}. "
            "Stop them yourself before apply; this tool does not kill processes."
        )
