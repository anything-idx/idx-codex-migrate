"""Codex session migration between local profiles."""

from pathlib import Path

_VERSION_FILE = Path(__file__).resolve().parents[2] / "VERSION"


def read_version() -> str:
    try:
        return _VERSION_FILE.read_text(encoding="utf-8").strip() or "0.1.0"
    except OSError:
        return "0.1.0"


__version__ = read_version()
