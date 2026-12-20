"""Profile discovery without reading credentials or executing aliases."""

from __future__ import annotations

import json
import os
import re
import stat
from dataclasses import asdict, dataclass
from pathlib import Path

from . import __version__
from .compatibility import detect_codex_version
from .errors import BlockedError, UsageError
from .paths import RuntimePaths
from .security import assert_owner_accessible

ALIAS_RE = re.compile(
    r"""^\s*alias\s+([A-Za-z0-9_]+)=['"]CODEX_HOME=([^'"]+)\s+codex""",
    re.IGNORECASE,
)
HOME_NAME_RE = re.compile(r"^\.codex(\d+)?$")


@dataclass
class Profile:
    name: str
    codex_home: str
    exists: bool
    readable: bool
    owner: str | None
    mode: str | None
    alias_home: str | None
    alias_matches: bool | None
    sessions_dir: bool
    source: str

    def to_dict(self) -> dict:
        return asdict(self)


def _load_config(path: Path) -> dict:
    if not path.exists():
        return {"profiles": {}, "discover_homes": True, "alias_file": None}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise UsageError(f"cannot read profile config: {path}") from exc
    if not isinstance(data, dict):
        raise UsageError("profile config must be a JSON object")
    profiles = data.get("profiles") or {}
    if not isinstance(profiles, dict):
        raise UsageError("profile config.profiles must be an object")
    return data


def _read_aliases(alias_file: Path | None) -> dict[str, str]:
    found: dict[str, str] = {}
    if alias_file is None or not alias_file.is_file() or alias_file.is_symlink():
        return found
    try:
        text = alias_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return found
    for line in text.splitlines():
        match = ALIAS_RE.match(line)
        if match:
            found[match.group(1)] = match.group(2)
    return found


def _stat_home(home: Path) -> tuple[bool, bool, str | None, str | None, bool]:
    if not home.exists():
        return False, False, None, None, False
    if home.is_symlink():
        raise BlockedError(f"CODEX_HOME symlink rejected: {home}")
    info = home.stat()
    owner = str(info.st_uid)
    mode = oct(stat.S_IMODE(info.st_mode))
    readable = os.access(home, os.R_OK | os.X_OK)
    return True, readable, owner, mode, (home / "sessions").is_dir()


def _discover_homes(root: Path) -> dict[str, Path]:
    found: dict[str, Path] = {}
    if not root.is_dir():
        return found
    try:
        entries = list(root.iterdir())
    except OSError:
        return found
    for entry in entries:
        if entry.is_symlink() or not entry.is_dir():
            continue
        if HOME_NAME_RE.match(entry.name):
            name = "codex" if entry.name == ".codex" else entry.name[1:]
            found[name] = entry
    return found


def list_profiles(paths: RuntimePaths, home_root: Path | None = None) -> list[Profile]:
    config = _load_config(paths.config_file)
    alias_file_raw = config.get("alias_file")
    aliases = _read_aliases(Path(alias_file_raw) if alias_file_raw else None)
    configured: dict[str, Path] = {}
    for name, spec in (config.get("profiles") or {}).items():
        if not isinstance(spec, dict) or "codex_home" not in spec:
            raise UsageError(f"profile {name} is missing codex_home")
        configured[str(name)] = Path(str(spec["codex_home"])).expanduser()

    discovered: dict[str, Path] = {}
    if config.get("discover_homes", True):
        discovered = _discover_homes(home_root or Path("/root"))

    names = sorted(set(configured) | set(discovered) | set(aliases))
    profiles: list[Profile] = []
    for name in names:
        home = configured.get(name) or discovered.get(name)
        if home is None and name in aliases:
            home = Path(aliases[name]).expanduser()
        if home is None:
            continue
        exists, readable, owner, mode, sessions = _stat_home(home)
        if exists and readable:
            assert_owner_accessible(home)
        alias_home = aliases.get(name)
        profiles.append(
            Profile(
                name=name,
                codex_home=str(home),
                exists=exists,
                readable=readable,
                owner=owner,
                mode=mode,
                alias_home=alias_home,
                alias_matches=(alias_home == str(home)) if alias_home else None,
                sessions_dir=sessions,
                source="config" if name in configured else "discovered",
            )
        )
    return profiles


def get_profile(paths: RuntimePaths, name: str, home_root: Path | None = None) -> Profile:
    for profile in list_profiles(paths, home_root=home_root):
        if profile.name == name:
            if not profile.exists:
                raise UsageError(f"profile does not exist: {name}")
            if not profile.readable:
                raise BlockedError(f"profile is not readable: {name}")
            return profile
    raise UsageError(f"unknown profile: {name}")


def doctor(paths: RuntimePaths) -> dict:
    version = None
    version_error = None
    try:
        detected = detect_codex_version()
        version = detected.raw
    except Exception as exc:  # doctor reports, does not hide the rest
        version_error = str(exc)
    profiles = [item.to_dict() for item in list_profiles(paths)]
    return {
        "tool_version": __version__,
        "python": os.sys.version.split()[0],
        "codex_version": version,
        "codex_version_error": version_error,
        "config_file": str(paths.config_file),
        "state_dir": str(paths.state_dir),
        "source_mode": paths.source_mode,
        "runtime_state_exists": paths.state_dir.exists(),
        "profiles": profiles,
        "auth_files_read": False,
    }
