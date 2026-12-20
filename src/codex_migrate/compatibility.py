"""Codex CLI version compatibility matrix for MVP."""

from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass

from .errors import UnsupportedError

SUPPORTED_VERSIONS = {"0.179.0"}

# Set after an authorized native resume of a migrated compacted rollout on 0.179.0.
COMPACTED_NATIVE_RESUME_VERIFIED = True

MATRIX = [
    {
        "version": "0.179.0",
        "tag": "rust-v0.179.0",
        "status": "supported",
        "notes": (
            "Single completed rollout may be copied byte-for-byte. "
            "A compacted single rollout is supported only when the newest "
            "compaction is replayable. Multi-rollout, forked, and history_base "
            "sessions stay UNSUPPORTED."
        ),
    }
]


@dataclass(frozen=True)
class CodexVersion:
    raw: str
    version: str
    binary: str


def parse_version(text: str) -> str:
    match = re.search(r"(\d+\.\d+\.\d+)", text or "")
    if not match:
        raise UnsupportedError(f"unable to parse Codex CLI version from: {text!r}")
    return match.group(1)


def detect_codex_version(binary: str | None = None) -> CodexVersion:
    command = binary or shutil.which("codex")
    if not command:
        raise UnsupportedError("codex CLI was not found on PATH")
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
    raw = (completed.stdout or completed.stderr or "").strip()
    if completed.returncode != 0 or not raw:
        raise UnsupportedError(f"codex --version failed: {raw or completed.returncode}")
    return CodexVersion(raw=raw, version=parse_version(raw), binary=command)


def is_supported(version: str) -> bool:
    return version in SUPPORTED_VERSIONS


def require_supported(version: str, *, allow_apply: bool) -> None:
    if is_supported(version):
        return
    message = (
        f"Codex CLI {version} is not in the MVP compatibility matrix "
        f"({', '.join(sorted(SUPPORTED_VERSIONS))})"
    )
    if allow_apply:
        raise UnsupportedError(message)
