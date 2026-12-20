"""Runtime path resolution.

Production defaults are used only when those directories already exist or when
CODEX_MIGRATE_RUNTIME=1. Source-tree and test runs stay inside an override
directory so this phase does not create global runtime paths.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


DEFAULT_CONFIG = Path("/etc/codex-migrate/profiles.json")
DEFAULT_STATE = Path("/var/lib/codex-migrate")
DEFAULT_LOG = Path("/var/log/codex-migrate")
DEFAULT_LOCK = Path("/run/lock/codex-migrate")

REPO_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class RuntimePaths:
    config_file: Path
    state_dir: Path
    backup_dir: Path
    migration_dir: Path
    log_dir: Path
    lock_dir: Path
    source_mode: bool


def _env_path(name: str) -> Path | None:
    raw = os.environ.get(name)
    if not raw:
        return None
    return Path(raw).expanduser()


def runtime_paths() -> RuntimePaths:
    override = _env_path("CODEX_MIGRATE_STATE")
    config = _env_path("CODEX_MIGRATE_CONFIG")
    if override is not None:
        state = override
        return RuntimePaths(
            config_file=config or (state / "profiles.json"),
            state_dir=state,
            backup_dir=state / "backups",
            migration_dir=state / "migrations",
            log_dir=state / "logs",
            lock_dir=state / "locks",
            source_mode=True,
        )

    installed = os.environ.get("CODEX_MIGRATE_RUNTIME") == "1" or DEFAULT_STATE.exists()
    if installed:
        state = DEFAULT_STATE
        return RuntimePaths(
            config_file=config or DEFAULT_CONFIG,
            state_dir=state,
            backup_dir=state / "backups",
            migration_dir=state / "migrations",
            log_dir=DEFAULT_LOG,
            lock_dir=DEFAULT_LOCK,
            source_mode=False,
        )

    # Source checkout: keep mutable state out of global paths and out of Git.
    state = REPO_ROOT / ".runtime"
    local_config = REPO_ROOT / "config" / "profiles.json"
    example = REPO_ROOT / "config" / "profiles.example.json"
    return RuntimePaths(
        config_file=config or (local_config if local_config.exists() else example),
        state_dir=state,
        backup_dir=state / "backups",
        migration_dir=state / "migrations",
        log_dir=state / "logs",
        lock_dir=state / "locks",
        source_mode=True,
    )


def ensure_runtime_dirs(paths: RuntimePaths) -> None:
    for directory in (
        paths.state_dir,
        paths.backup_dir,
        paths.migration_dir,
        paths.log_dir,
        paths.lock_dir,
    ):
        directory.mkdir(parents=True, exist_ok=True)
        os.chmod(directory, 0o700)
