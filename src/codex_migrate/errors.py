from __future__ import annotations

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_BLOCKED = 3
EXIT_UNSUPPORTED = 4
EXIT_INTEGRITY = 5
EXIT_INTERRUPTED = 130


class MigrateError(Exception):
    exit_code = EXIT_ERROR


class UsageError(MigrateError):
    exit_code = EXIT_USAGE


class BlockedError(MigrateError):
    exit_code = EXIT_BLOCKED


class UnsupportedError(MigrateError):
    exit_code = EXIT_UNSUPPORTED


class IntegrityError(MigrateError):
    exit_code = EXIT_INTEGRITY
