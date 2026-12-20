from __future__ import annotations

import fcntl
import os
import re
from pathlib import Path

from .errors import BlockedError
from .paths import RuntimePaths, ensure_runtime_dirs

PROC = Path("/proc")
TOOL_NAME = "codex-migrate"
MODE_HOST = "code-mode-host"
INTERPRETER_RE = re.compile(r"python[\d.]*|node|(?:ba|da)?sh")
OPTION_RE = re.compile(r"-|[\w.]+=")
PROBE_FLAGS = {"--version", "-V", "--help", "-h"}


class MigrationLock:
    def __init__(self, paths: RuntimePaths) -> None:
        self.paths = paths
        self._handle = None

    def __enter__(self) -> MigrationLock:
        ensure_runtime_dirs(self.paths)
        lock_path = self.paths.lock_dir / "migration.lock"
        handle = lock_path.open("a+", encoding="utf-8")
        try:
            os.chmod(lock_path, 0o600)
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            handle.truncate(0)
            handle.write(str(os.getpid()))
            handle.flush()
        except BaseException as exc:
            handle.close()
            if isinstance(exc, BlockingIOError):
                raise BlockedError(
                    "another codex-migrate operation holds the migration lock"
                ) from exc
            raise
        self._handle = handle
        return self

    def __exit__(self, *_: object) -> None:
        self._handle.close()


def _environ(pid: str) -> dict[str, str]:
    try:
        raw = (PROC / pid / "environ").read_bytes()
    except OSError:
        return {}
    pairs = (item.partition("=") for item in os.fsdecode(raw).split("\0"))
    return {key: value for key, _, value in pairs}


def _argv(pid: str) -> list[str]:
    try:
        raw = (PROC / pid / "cmdline").read_bytes()
    except OSError:
        return []
    return os.fsdecode(raw).rstrip("\0").split("\0") if raw else []


def _comm(pid: str) -> str:
    try:
        return os.fsdecode((PROC / pid / "comm").read_bytes()).strip()
    except OSError:
        return ""


def _command(argv: list[str]) -> list[str]:
    if len(argv) > 1 and not argv[1].startswith("-") and INTERPRETER_RE.fullmatch(Path(argv[0]).name):
        return argv[1:]
    return argv


def looks_like_codex(argv: list[str], comm: str = "") -> bool:
    if not argv:
        return False
    names = {comm, Path(_command(argv)[0]).name}
    if any(name.startswith(TOOL_NAME) for name in names):
        return False
    return any(name == "codex" or name.startswith("codex-") for name in names)


def classify_process(argv: list[str]) -> str:
    program, *args = _command(argv)
    if Path(program).name == f"codex-{MODE_HOST}" or args[:1] == [MODE_HOST]:
        return "helper"
    if args and args[0] in PROBE_FLAGS:
        return "probe"
    if "app-server" in args:
        position = args.index("app-server")
        if all(OPTION_RE.match(item) for item in args[:position]):
            return "daemon-helper" if args[position + 1 : position + 2] == ["daemon"] else "app-server"
    return "tui"


def _process_codex_home(pid: str) -> str | None:
    env = _environ(pid)
    if env.get("CODEX_HOME"):
        return env["CODEX_HOME"]
    return str(Path(env["HOME"]) / ".codex") if env.get("HOME") else None


def codex_processes_for_home(codex_home: str) -> list[dict]:
    home = os.path.realpath(codex_home)
    found = []
    for entry in PROC.iterdir():
        pid = entry.name
        if not pid.isdigit() or pid == str(os.getpid()):
            continue
        argv = _argv(pid)
        if not looks_like_codex(argv, _comm(pid)):
            continue
        process_home = _process_codex_home(pid)
        if process_home and os.path.realpath(os.path.expanduser(process_home)) == home:
            found.append({"pid": int(pid), "kind": classify_process(argv)})
    return found


def _descriptor_writable(pid: str, descriptor: str) -> bool:
    text = (PROC / pid / "fdinfo" / descriptor).read_text(encoding="utf-8")
    for line in text.splitlines():
        if line.startswith("flags:"):
            return int(line.split()[1], 8) & os.O_ACCMODE != os.O_RDONLY
    return True


def _rollout_writes(pid: int) -> list[str] | None:
    writes = []
    try:
        descriptors = list((PROC / str(pid) / "fd").iterdir())
    except (FileNotFoundError, ProcessLookupError):
        return writes
    except OSError:
        return None
    for entry in descriptors:
        try:
            target = os.readlink(entry)
            if (
                target.endswith(".jsonl")
                and ("/sessions/" in target or "/archived_sessions/" in target)
                and _descriptor_writable(str(pid), entry.name)
            ):
                writes.append(target)
        except (FileNotFoundError, ProcessLookupError):
            continue
        except OSError:
            return None
    return writes


def _held_flock_inodes() -> set[str] | None:
    try:
        lines = (PROC / "locks").read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    rows = (line.split() for line in lines)
    return {row[5].rsplit(":", 1)[-1] for row in rows if len(row) > 5 and row[1] == "FLOCK"}


def _any_lock_held(lock_files: list[Path]) -> bool | None:
    inodes = set()
    for path in lock_files:
        try:
            inodes.add(str(path.stat().st_ino))
        except FileNotFoundError:
            continue
        except OSError:
            return None
    if not inodes:
        return False
    held = _held_flock_inodes()
    return None if held is None else not inodes.isdisjoint(held)


def writer_lock_present(home: Path, uuid: str) -> bool:
    return _any_lock_held([home / "thread-writer-locks" / f"{uuid}.lock"]) is not False


def home_writer_locks_held(home: Path) -> bool | None:
    try:
        entries = list((home / "thread-writer-locks").iterdir())
    except FileNotFoundError:
        return False
    except OSError:
        return None
    return _any_lock_held(
        [entry for entry in entries if entry.suffix == ".lock" and not entry.name.startswith(".")]
    )


def destination_conflict_reasons(codex_home: str) -> list[str]:
    reasons = []
    locks_held = home_writer_locks_held(Path(codex_home))
    if locks_held is None:
        reasons.append("destination writer lock state could not be verified")
    elif locks_held:
        reasons.append("destination has an active session writer lock")
    for process in codex_processes_for_home(codex_home):
        pid = process["pid"]
        writes = _rollout_writes(pid)
        if process["kind"] == "tui":
            reasons.append(f"destination has an interactive Codex process: {pid}")
        if writes is None:
            reasons.append(f"destination Codex process {pid} could not be verified")
        elif writes:
            reasons.append(f"destination process {pid} is writing a rollout")
    return reasons


def source_conflict_reasons(codex_home: str, rollout_paths: list[str]) -> list[str]:
    reasons = []
    wanted = {os.path.realpath(path) for path in rollout_paths}
    for process in codex_processes_for_home(codex_home):
        pid = process["pid"]
        writes = _rollout_writes(pid)
        if writes is None:
            reasons.append(f"source Codex process {pid} could not be verified")
        elif wanted.intersection(map(os.path.realpath, writes)):
            reasons.append(f"source rollout is open for write by pid {pid}")
    return reasons
