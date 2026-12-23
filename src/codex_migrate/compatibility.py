from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass

from .errors import UnsupportedError

SUPPORTED_VERSIONS = frozenset({"0.179.0", "0.180.0"})
CLAUDE_MIN = "2.1.353"
CLAUDE_TESTED = "2.1.357"
GROK_VERSION = "2.0.25"
VERSION_RE = re.compile(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.+-]+)?")


@dataclass(frozen=True)
class CliVersion:
    raw: str
    version: str


def parse_version(text: str) -> str:
    match = VERSION_RE.search(text)
    if not match:
        raise UnsupportedError(f"unable to parse CLI version from: {text!r}")
    return match.group()


def detect_codex_version() -> CliVersion:
    return detect_version("codex")


def detect_version(tool: str) -> CliVersion:
    command = shutil.which(tool)
    if not command:
        raise UnsupportedError(f"{tool} CLI was not found on PATH")
    try:
        completed = subprocess.run(
            [command, "--version"],
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise UnsupportedError(f"failed to run {command} --version") from exc
    raw = (completed.stdout or completed.stderr).strip()
    if completed.returncode != 0 or not raw:
        raise UnsupportedError(f"{tool} --version failed: {raw or completed.returncode}")
    return CliVersion(raw=raw, version=parse_version(raw))


def version_issue(version: str) -> str | None:
    if version in SUPPORTED_VERSIONS:
        return None
    return (
        f"Codex CLI {version} is not in the compatibility matrix "
        f"({', '.join(sorted(SUPPORTED_VERSIONS))})"
    )


def _release(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.split(r"[-+]", version)[0].split("."))


def check_cli_version(tool: str, version: str) -> str | None:
    if tool == "codex":
        issue = version_issue(version)
        if issue:
            raise UnsupportedError(issue)
    elif tool == "claude":
        series, minimum = CLAUDE_MIN.rsplit(".", 1)
        prefix, _, patch = version.rpartition(".")
        if (
            prefix != series
            or not re.fullmatch(r"[1-9][0-9]*", patch)
            or int(patch) < int(minimum)
        ):
            raise UnsupportedError(
                f"Claude Code {version} is unsupported; expected {CLAUDE_MIN} or a later "
                f"{series}.x release"
            )
        if _release(version) > _release(CLAUDE_TESTED):
            return (
                f"Claude Code {version} is untested. "
                "The converted file is checked before publishing."
            )
    elif tool == "grok" and version != GROK_VERSION:
        raise UnsupportedError(f"grok {version} is untested; expected {GROK_VERSION}")
    return None


def session_version_issue(created_with: str | None, installed: str) -> str | None:
    if not created_with or not VERSION_RE.fullmatch(created_with):
        return None
    if _release(created_with) <= _release(installed):
        return None
    return (
        f"session was created by Codex {created_with}, newer than the installed {installed}; "
        "use a tool release that supports that version"
    )
