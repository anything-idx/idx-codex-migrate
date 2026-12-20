from __future__ import annotations

import json
import os
import platform
import re
import stat
from dataclasses import asdict, dataclass
from pathlib import Path

from . import __version__
from .compatibility import detect_codex_version
from .errors import BlockedError, MigrateError, UsageError
from .paths import RuntimePaths

ALIAS_RE = re.compile(
    r"""^\s*alias\s+([A-Za-z0-9_]+)=['"]CODEX_HOME=([^'"]+)\s+codex""",
    re.IGNORECASE,
)
HOME_NAME_RE = re.compile(r"\.codex\d*")


@dataclass
class Profile:
    name: str
    codex_home: str
    exists: bool
    readable: bool
    symlink: bool
    owner: str | None
    mode: str | None
    alias_home: str | None
    alias_matches: bool | None
    sessions_dir: bool
    source: str

    def to_dict(self) -> dict:
        return asdict(self)


def _load_config(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise UsageError(f"cannot read profile config: {path}") from exc
    if not isinstance(data, dict):
        raise UsageError("profile config must be a JSON object")
    return data


def _configured_homes(config: dict) -> dict[str, Path]:
    profiles = config.get("profiles", {})
    if not isinstance(profiles, dict):
        raise UsageError("profile config.profiles must be an object")
    homes = {}
    for name, spec in profiles.items():
        home = spec.get("codex_home") if isinstance(spec, dict) else None
        if not isinstance(home, str) or not home:
            raise UsageError(f"profile {name} is missing codex_home")
        homes[name] = Path(home).expanduser()
    return homes


def _read_aliases(alias_file: str | None) -> dict[str, str]:
    if not alias_file:
        return {}
    path = Path(alias_file).expanduser()
    if path.is_symlink():
        return {}
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}
    return {match.group(1): match.group(2) for match in map(ALIAS_RE.match, lines) if match}


def _discover_homes(root: Path) -> dict[str, Path]:
    try:
        entries = list(root.iterdir())
    except OSError:
        return {}
    return {
        entry.name[1:]: entry
        for entry in entries
        if HOME_NAME_RE.fullmatch(entry.name) and entry.is_dir() and not entry.is_symlink()
    }


def _describe(name: str, home: Path, alias_home: str | None, source: str) -> Profile:
    try:
        info = home.stat()
    except OSError:
        info = None
    readable = info is not None and os.access(home, os.R_OK | os.X_OK)
    return Profile(
        name=name,
        codex_home=str(home),
        exists=info is not None,
        readable=readable,
        symlink=home.is_symlink(),
        owner=str(info.st_uid) if info else None,
        mode=oct(stat.S_IMODE(info.st_mode)) if info else None,
        alias_home=alias_home,
        alias_matches=(alias_home == str(home)) if alias_home else None,
        sessions_dir=readable and (home / "sessions").is_dir(),
        source=source,
    )


def list_profiles(paths: RuntimePaths, home_root: Path | None = None) -> list[Profile]:
    config = _load_config(paths.config_file)
    aliases = _read_aliases(config.get("alias_file"))
    configured = _configured_homes(config)
    discovered = {name: Path(home).expanduser() for name, home in aliases.items()}
    if config.get("discover_homes", True):
        discovered |= _discover_homes(home_root or Path.home())
    return [
        _describe(name, home, aliases.get(name), "config" if name in configured else "discovered")
        for name, home in sorted((discovered | configured).items())
    ]


def get_profile(paths: RuntimePaths, name: str, home_root: Path | None = None) -> Profile:
    for profile in list_profiles(paths, home_root=home_root):
        if profile.name != name:
            continue
        if profile.symlink:
            raise BlockedError(f"CODEX_HOME symlink rejected: {profile.codex_home}")
        if not profile.exists:
            raise UsageError(f"profile does not exist: {name}")
        if not profile.readable:
            raise BlockedError(f"profile is not readable: {name}")
        return profile
    raise UsageError(f"unknown profile: {name}")


def doctor(paths: RuntimePaths, home_root: Path | None = None) -> dict:
    version = version_error = None
    try:
        version = detect_codex_version().raw
    except MigrateError as exc:
        version_error = str(exc)
    return {
        "tool_version": __version__,
        "python": platform.python_version(),
        "codex_version": version,
        "codex_version_error": version_error,
        "config_file": str(paths.config_file),
        "state_dir": str(paths.state_dir),
        "source_mode": paths.source_mode,
        "runtime_state_exists": paths.state_dir.exists(),
        "profiles": [item.to_dict() for item in list_profiles(paths, home_root=home_root)],
        "auth_files_read": False,
    }
