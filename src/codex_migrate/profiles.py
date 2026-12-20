from __future__ import annotations

import json
import os
import platform
import re
import stat
from dataclasses import asdict, dataclass
from pathlib import Path

from . import __version__
from .compatibility import detect_version
from .errors import BlockedError, MigrateError, UsageError
from .paths import RuntimePaths

ENV = {"codex": "CODEX_HOME", "claude": "CLAUDE_CONFIG_DIR", "grok": "GROK_HOME"}
STORES = {"codex": "sessions", "claude": "projects", "grok": "agent-host/sessions"}
ALIAS_RE = re.compile(
    r"""^\s*alias\s+([\w.-]+)=['"](?:env\s+)?(\w+)=([^'"\s]+)\s+(codex|claude|grok)\b"""
)
HOME_NAME_RE = re.compile(r"\.(codex|claude|grok)\d*")
Location = tuple[str, Path]


@dataclass
class Profile:
    name: str
    tool: str
    home: str
    exists: bool
    readable: bool
    symlink: bool
    owner: str | None
    mode: str | None
    alias_home: str | None
    alias_matches: bool | None
    sessions_dir: bool
    source: str

    @property
    def codex_home(self) -> str | None:
        return self.home if self.tool == "codex" else None

    def to_dict(self) -> dict:
        return asdict(self) | {ENV[self.tool].lower(): self.home}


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


def _configured_homes(config: dict) -> dict[str, Location]:
    profiles = config.get("profiles", {})
    if not isinstance(profiles, dict):
        raise UsageError("profile config.profiles must be an object")
    homes = {}
    for name, spec in profiles.items():
        if not isinstance(spec, dict):
            raise UsageError(f"invalid profile: {name}")
        entries = [(tool, spec[key.lower()]) for tool, key in ENV.items() if key.lower() in spec]
        if "home" in spec:
            entries.append((spec.get("tool"), spec["home"]))
        if len(entries) != 1:
            raise UsageError(f"profile {name} needs exactly one home")
        tool, home = entries[0]
        if not isinstance(tool, str) or tool not in ENV or spec.get("tool", tool) != tool:
            raise UsageError(f"invalid tool for profile {name}")
        if not isinstance(home, str) or not home or "\x00" in home:
            raise UsageError(f"invalid home for profile {name}")
        homes[name] = tool, Path(home).expanduser().absolute()
    return homes


def _read_aliases(alias_file: str | None) -> dict[str, Location]:
    if not alias_file:
        return {}
    path = Path(alias_file).expanduser()
    if path.is_symlink():
        return {}
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}
    return {
        match[1]: (match[4], Path(match[3]).expanduser().absolute())
        for match in map(ALIAS_RE.match, lines)
        if match and ENV[match[4]] == match[2]
    }


def _discover_homes(root: Path) -> dict[str, Location]:
    try:
        entries = list(root.iterdir())
    except OSError:
        return {}
    return {
        entry.name[1:]: (match[1], entry.absolute())
        for entry in entries
        if (match := HOME_NAME_RE.fullmatch(entry.name))
        and entry.is_dir()
        and not entry.is_symlink()
    }


def _describe(name: str, location: Location, alias: Location | None, source: str) -> Profile:
    tool, home = location
    try:
        info = home.stat()
    except OSError:
        info = None
    readable = info is not None and os.access(home, os.R_OK | os.X_OK)
    return Profile(
        name=name,
        tool=tool,
        home=str(home),
        exists=info is not None,
        readable=readable,
        symlink=home.is_symlink(),
        owner=str(info.st_uid) if info else None,
        mode=oct(stat.S_IMODE(info.st_mode)) if info else None,
        alias_home=str(alias[1]) if alias else None,
        alias_matches=alias == location if alias else None,
        sessions_dir=readable and (home / STORES[tool]).is_dir(),
        source=source,
    )


def list_profiles(paths: RuntimePaths, home_root: Path | None = None) -> list[Profile]:
    config = _load_config(paths.config_file)
    aliases = _read_aliases(config.get("alias_file"))
    configured = _configured_homes(config)
    discovered = aliases.copy()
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
            raise BlockedError(f"profile home symlink rejected: {profile.home}")
        if not profile.exists or not Path(profile.home).is_dir():
            raise UsageError(f"profile does not exist: {name}")
        if not profile.readable:
            raise BlockedError(f"profile is not readable: {name}")
        return profile
    raise UsageError(f"unknown profile: {name}")


def doctor(paths: RuntimePaths, home_root: Path | None = None) -> dict:
    versions = {}
    for tool in ENV:
        try:
            versions[f"{tool}_version"] = detect_version(tool).raw
            versions[f"{tool}_version_error"] = None
        except MigrateError as exc:
            versions[f"{tool}_version"] = None
            versions[f"{tool}_version_error"] = str(exc)
    return {
        "tool_version": __version__,
        "python": platform.python_version(),
        **versions,
        "config_file": str(paths.config_file),
        "state_dir": str(paths.state_dir),
        "source_mode": paths.source_mode,
        "runtime_state_exists": paths.state_dir.exists(),
        "profiles": [item.to_dict() for item in list_profiles(paths, home_root=home_root)],
        "auth_files_read": False,
    }
