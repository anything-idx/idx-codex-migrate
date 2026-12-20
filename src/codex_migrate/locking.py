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


def _comm(pid: str) -> str:
    try:
        return (Path("/proc") / pid / "comm").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _script_name(cmdline: str) -> str:
    parts = cmdline.split()
    if not parts:
        return ""
    first = Path(parts[0]).name
    if first in {"python", "python3"} or first.startswith("python3."):
        if len(parts) > 1 and not parts[1].startswith("-"):
            return Path(parts[1]).name
    return first


def _is_migrate_tool(cmdline: str, comm: str = "") -> bool:
    names = {comm, _script_name(cmdline), Path(cmdline.split(" ", 1)[0]).name if cmdline else ""}
    return any(name == "codex-migrate" or name.startswith("codex-migrate") for name in names)


def _looks_like_codex(cmdline: str, comm: str = "") -> bool:
    """Match a Codex executable. A profile argument named codex is not enough."""
    if _is_migrate_tool(cmdline, comm):
        return False
    if comm == "codex" or (comm.startswith("codex-") and comm != "codex-migrate"):
        return True
    name = _script_name(cmdline)
    if name == "codex" or name.startswith("codex-"):
        return True
    first = cmdline.split(" ", 1)[0] if cmdline else ""
    if first.endswith("/codex") or first.endswith("/bin/codex"):
        return True
    return False


def _process_codex_home(pid: str) -> str | None:
    explicit = _environ_value(pid, "CODEX_HOME")
    if explicit:
        return explicit
    home = _environ_value(pid, "HOME")
    if home:
        return str(Path(home) / ".codex")
    return None


def codex_processes_for_home(codex_home: str) -> list[dict]:
    """Return Codex processes whose effective home matches. Does not signal them."""
    found: list[dict] = []
    home = str(Path(codex_home).resolve())
    proc = Path("/proc")
    if not proc.is_dir():
        return found
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        if entry.name == str(os.getpid()):
            continue
        cmdline = _cmdline(entry.name)
        if not cmdline or not _looks_like_codex(cmdline, _comm(entry.name)):
            continue
        env_home = _process_codex_home(entry.name)
        if env_home is None:
            continue
        try:
            resolved = str(Path(env_home).expanduser().resolve())
        except OSError:
            resolved = env_home
        if resolved == home:
            found.append({"pid": int(entry.name), "cmdline": cmdline[:200]})
    return found


def _fd_flags(pid: str, fd_name: str) -> int | None:
    try:
        text = (Path("/proc") / pid / "fdinfo" / fd_name).read_text(encoding="utf-8")
    except OSError:
        return None
    for line in text.splitlines():
        if line.startswith("flags:"):
            try:
                return int(line.split(":", 1)[1].strip(), 8)
            except ValueError:
                return None
    return None


def _open_paths(pid: str) -> list[tuple[str, int | None]] | None:
    fd_dir = Path("/proc") / pid / "fd"
    try:
        entries = list(fd_dir.iterdir())
    except OSError:
        return None
    opened: list[tuple[str, int | None]] = []
    for entry in entries:
        try:
            target = os.readlink(entry)
        except OSError:
            return None
        opened.append((target, _fd_flags(pid, entry.name)))
    return opened


def _writable(flags: int | None) -> bool:
    if flags is None:
        return True
    return (flags & 0o3) in {0o1, 0o2}


def classify_process(cmdline: str) -> str:
    text = f" {cmdline} "
    if " app-server daemon " in text or cmdline.rstrip().endswith("pid-update-loop"):
        return "daemon-helper"
    if " app-server" in text:
        return "app-server"
    if "codex-code-mode-host" in cmdline or " code-mode-host" in text:
        return "helper"
    if " --version " in text or cmdline.rstrip().endswith("--version"):
        return "probe"
    if " --help " in text or cmdline.rstrip().endswith("--help"):
        return "probe"
    return "tui"


def thread_writer_held(home: Path, uuid: str) -> bool | None:
    """Return True if the thread writer flock is held, False if free or absent.

    None means the lock state could not be verified. The lock file is not
    opened for writing and is never removed.
    """
    lock_path = home / "thread-writer-locks" / f"{uuid.lower()}.lock"
    if not lock_path.exists():
        return False
    try:
        stat = lock_path.stat()
    except OSError:
        return None
    try:
        lines = Path("/proc/locks").read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    inode = str(stat.st_ino)
    for line in lines:
        parts = line.split()
        if len(parts) < 6 or parts[1] != "FLOCK":
            continue
        dev_inode = parts[5]
        if dev_inode.endswith(f":{inode}"):
            return True
    return False


def home_writer_locks_held(home: Path) -> bool | None:
    lock_dir = home / "thread-writer-locks"
    if not lock_dir.is_dir():
        return False
    try:
        entries = list(lock_dir.iterdir())
    except OSError:
        return None
    for entry in entries:
        if entry.name == ".coordination.lock" or not entry.name.endswith(".lock"):
            continue
        thread_id = entry.name[: -len(".lock")]
        held = thread_writer_held(home, thread_id)
        if held is None:
            return None
        if held:
            return True
    return False


def inspect_home_processes(codex_home: str) -> dict:
    """Classify Codex processes for one home and whether they conflict with a file copy."""
    processes = []
    unverifiable = False
    home = Path(codex_home).resolve()
    for item in codex_processes_for_home(str(home)):
        pid = str(item["pid"])
        kind = classify_process(item["cmdline"])
        opened = _open_paths(pid)
        rollout_writes: list[str] = []
        if opened is None:
            unverifiable = True
        else:
            for target, flags in opened:
                if "/sessions/" in target or "/archived_sessions/" in target:
                    if target.endswith(".jsonl") and _writable(flags):
                        rollout_writes.append(target)
        conflict = kind == "tui" or bool(rollout_writes) or opened is None
        processes.append(
            {
                "pid": item["pid"],
                "kind": kind,
                "cmdline": item["cmdline"],
                "rollout_writes": rollout_writes,
                "conflict": conflict,
            }
        )
    locks_held = home_writer_locks_held(home)
    if locks_held is None:
        unverifiable = True
    return {
        "processes": processes,
        "writer_locks_held": locks_held,
        "unverifiable": unverifiable,
    }


def destination_conflict_reasons(codex_home: str) -> list[str]:
    report = inspect_home_processes(codex_home)
    reasons: list[str] = []
    if report["unverifiable"]:
        reasons.append("destination Codex process state could not be verified")
    if report["writer_locks_held"]:
        reasons.append("destination has an active session writer lock")
    for item in report["processes"]:
        if item["kind"] == "tui":
            reasons.append(f"destination has an interactive Codex process: {item['pid']}")
        if item["rollout_writes"]:
            reasons.append(f"destination process {item['pid']} is writing a rollout")
    return reasons


def source_conflict_reasons(codex_home: str, rollout_paths: list[str]) -> list[str]:
    report = inspect_home_processes(codex_home)
    reasons: list[str] = []
    if report["unverifiable"]:
        reasons.append("source Codex process state could not be verified")
    wanted = {str(Path(path).resolve()) for path in rollout_paths}
    for item in report["processes"]:
        for target in item["rollout_writes"]:
            try:
                resolved = str(Path(target).resolve())
            except OSError:
                resolved = target
            if resolved in wanted:
                reasons.append(f"source rollout is open for write by pid {item['pid']}")
    return reasons


def assert_destination_idle(codex_home: str) -> None:
    reasons = destination_conflict_reasons(codex_home)
    if reasons:
        raise BlockedError(
            "; ".join(reasons)
            + ". This tool does not kill processes, restart daemons, or delete locks."
        )
