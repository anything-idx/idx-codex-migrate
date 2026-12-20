"""Command line interface for codex-migrate."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .compatibility import MATRIX, detect_codex_version
from .discovery import list_sessions, load_session
from .errors import EXIT_OK, MigrateError, UsageError
from .migration import apply_migration, list_history, plan_migration, verify_destination
from .paths import runtime_paths
from .profiles import doctor, get_profile, list_profiles
from .rollback import apply_rollback, plan_rollback
from .session import inspect_session
from .workspace import inspect_workspace

KNOWN = {
    "doctor",
    "profiles",
    "list",
    "inspect",
    "verify",
    "history",
    "rollback",
    "help",
}


def _print(payload, as_json: bool) -> None:
    if as_json:
        json.dump(payload, sys.stdout, indent=2, sort_keys=True)
        sys.stdout.write("\n")
        return
    if isinstance(payload, str):
        print(payload)
        return
    print(json.dumps(payload, indent=2, sort_keys=True))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="codex-migrate",
        description="Migrate a Codex session between local profiles without changing the source.",
    )
    parser.add_argument("--version", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("args", nargs=argparse.REMAINDER)
    return parser


def _home_root() -> Path | None:
    import os

    raw = os.environ.get("CODEX_MIGRATE_HOME_ROOT")
    return Path(raw) if raw else None


def _check_processes() -> bool:
    import os

    return os.environ.get("CODEX_MIGRATE_SKIP_PROCESS_CHECK") != "1"


def cmd_doctor(as_json: bool) -> int:
    _print(doctor(runtime_paths()), as_json)
    return EXIT_OK


def cmd_profiles(as_json: bool) -> int:
    items = [item.to_dict() for item in list_profiles(runtime_paths(), home_root=_home_root())]
    _print(items, as_json)
    return EXIT_OK


def cmd_list(argv: list[str], as_json: bool) -> int:
    parser = argparse.ArgumentParser(prog="codex-migrate list")
    parser.add_argument("profile")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--cwd")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    as_json = as_json or args.json
    profile = get_profile(runtime_paths(), args.profile, home_root=_home_root())
    sessions = [
        item.to_dict()
        for item in list_sessions(profile, cwd=args.cwd, include_archived=args.all)
    ]
    _print(sessions, as_json)
    return EXIT_OK


def cmd_inspect(argv: list[str], as_json: bool) -> int:
    parser = argparse.ArgumentParser(prog="codex-migrate inspect")
    parser.add_argument("profile")
    parser.add_argument("session_uuid")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    as_json = as_json or args.json
    profile = get_profile(runtime_paths(), args.profile, home_root=_home_root())
    session = load_session(profile, args.session_uuid)
    payload = session.to_dict()
    payload["workspace"] = inspect_workspace(session)
    _print(payload, as_json)
    return EXIT_OK


def cmd_migrate(argv: list[str], as_json: bool) -> int:
    parser = argparse.ArgumentParser(prog="codex-migrate SOURCE DEST SESSION")
    parser.add_argument("source")
    parser.add_argument("dest")
    parser.add_argument("session_uuid")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    as_json = as_json or args.json
    paths = runtime_paths()
    if args.dry_run:
        plan = plan_migration(
            paths,
            args.source,
            args.dest,
            args.session_uuid,
            home_root=_home_root(),
            check_processes=_check_processes(),
        )
        _print(plan, as_json)
        return EXIT_OK
    result = apply_migration(
        paths,
        args.source,
        args.dest,
        args.session_uuid,
        home_root=_home_root(),
        check_processes=_check_processes(),
    )
    _print(result, as_json)
    return EXIT_OK


def cmd_verify(argv: list[str], as_json: bool) -> int:
    parser = argparse.ArgumentParser(prog="codex-migrate verify")
    parser.add_argument("profile")
    parser.add_argument("session_uuid")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    as_json = as_json or args.json
    payload = verify_destination(
        runtime_paths(),
        args.profile,
        args.session_uuid,
        home_root=_home_root(),
    )
    _print(payload, as_json)
    return EXIT_OK


def cmd_history(as_json: bool) -> int:
    _print(list_history(runtime_paths()), as_json)
    return EXIT_OK


def cmd_rollback(argv: list[str], as_json: bool) -> int:
    parser = argparse.ArgumentParser(prog="codex-migrate rollback")
    parser.add_argument("migration_id")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    as_json = as_json or args.json
    paths = runtime_paths()
    if args.dry_run:
        _print(plan_rollback(paths, args.migration_id, check_processes=_check_processes()), as_json)
        return EXIT_OK
    _print(apply_rollback(paths, args.migration_id, check_processes=_check_processes()), as_json)
    return EXIT_OK


def _ask(prompt: str) -> str:
    try:
        return input(prompt).strip()
    except EOFError:
        return ""


def interactive() -> int:
    paths = runtime_paths()
    print(f"codex-migrate {__version__}")
    profiles = list_profiles(paths, home_root=_home_root())
    if not profiles:
        raise UsageError("no profiles found")
    for index, profile in enumerate(profiles, start=1):
        print(f"{index}. {profile.name} ({profile.codex_home})")
    source_raw = _ask("Source profile number: ")
    dest_raw = _ask("Destination profile number: ")
    try:
        source = profiles[int(source_raw) - 1]
        dest = profiles[int(dest_raw) - 1]
    except (ValueError, IndexError) as exc:
        raise UsageError("invalid profile selection") from exc
    sessions = list_sessions(source)
    if not sessions:
        raise UsageError("source profile has no sessions")
    for index, session in enumerate(sessions, start=1):
        title = session.title or "(untitled)"
        print(f"{index}. {session.uuid} {session.compatibility} {title}")
    choice = _ask("Session number: ")
    try:
        session = sessions[int(choice) - 1]
    except (ValueError, IndexError) as exc:
        raise UsageError("invalid session selection") from exc
    print(json.dumps(session.to_dict(), indent=2))
    plan = plan_migration(
        paths,
        source.name,
        dest.name,
        session.uuid,
        home_root=_home_root(),
        check_processes=_check_processes(),
    )
    print(json.dumps({"status": plan["status"], "reasons": plan["reasons"], "workspace": plan["workspace"]}, indent=2))
    if plan["status"] not in {"READY", "FAST_FORWARD"}:
        print("Migration is not READY or FAST_FORWARD. No data was written.")
        return 3 if plan["status"] in {"BLOCKED", "CONFLICT", "DESTINATION_NEWER", "ALREADY_SYNCED"} else 4
    confirm = _ask("Type APPLY to migrate or fast-forward, anything else cancels: ")
    if confirm != "APPLY":
        print("Cancelled. No data was written.")
        return EXIT_OK
    result = apply_migration(
        paths,
        source.name,
        dest.name,
        session.uuid,
        home_root=_home_root(),
        check_processes=_check_processes(),
    )
    print(json.dumps({"migration_id": result["migration_id"], "status": result["status"]}, indent=2))
    verified = verify_destination(paths, dest.name, session.uuid, home_root=_home_root())
    print(json.dumps({"verify": verified["status"]}, indent=2))
    if plan.get("resume_command"):
        print("Native resume command:")
        print(plan["resume_command"])
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    # Manual dispatch so `codex1 codex2 UUID` works without a subcommand.
    as_json = False
    if "--json" in argv:
        as_json = True
        argv = [item for item in argv if item != "--json"]
    if not argv:
        try:
            return interactive()
        except MigrateError as exc:
            print(str(exc), file=sys.stderr)
            return exc.exit_code
    if argv[0] in {"-h", "--help", "help"}:
        parser.print_help()
        print(
            "\nCommands:\n"
            "  doctor\n"
            "  profiles\n"
            "  list PROFILE [--all] [--cwd PATH]\n"
            "  inspect PROFILE SESSION_UUID\n"
            "  SOURCE DEST SESSION_UUID --dry-run|--apply\n"
            "  verify PROFILE SESSION_UUID\n"
            "  history\n"
            "  rollback MIGRATION_ID --dry-run|--apply\n"
        )
        return EXIT_OK
    if argv[0] == "--version" or argv == ["--version"]:
        print(__version__)
        return EXIT_OK
    try:
        command = argv[0]
        rest = argv[1:]
        if command == "doctor":
            return cmd_doctor(as_json)
        if command == "profiles":
            return cmd_profiles(as_json)
        if command == "list":
            return cmd_list(rest, as_json)
        if command == "inspect":
            return cmd_inspect(rest, as_json)
        if command == "verify":
            return cmd_verify(rest, as_json)
        if command == "history":
            return cmd_history(as_json)
        if command == "rollback":
            return cmd_rollback(rest, as_json)
        if len(argv) >= 3 and command not in KNOWN:
            return cmd_migrate(argv, as_json)
        raise UsageError(f"unknown command: {command}")
    except MigrateError as exc:
        print(str(exc), file=sys.stderr)
        return exc.exit_code
    except SystemExit:
        raise
    except Exception as exc:
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


# Imported by tests that want matrix data without running the CLI.
__all__ = ["main", "MATRIX", "detect_codex_version", "inspect_session"]
