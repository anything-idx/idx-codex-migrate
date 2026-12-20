"""Exit codes and tool errors."""

from __future__ import annotations


EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_BLOCKED = 3
EXIT_UNSUPPORTED = 4
EXIT_INTEGRITY = 5


class MigrateError(Exception):
    """Base error with a stable exit code and a safe message."""

    exit_code = EXIT_ERROR

    def __init__(self, message: str, exit_code: int | None = None) -> None:
        super().__init__(message)
        if exit_code is not None:
            self.exit_code = exit_code


class UsageError(MigrateError):
    exit_code = EXIT_USAGE


class BlockedError(MigrateError):
    exit_code = EXIT_BLOCKED


class UnsupportedError(MigrateError):
    exit_code = EXIT_UNSUPPORTED


class IntegrityError(MigrateError):
    exit_code = EXIT_INTEGRITY
