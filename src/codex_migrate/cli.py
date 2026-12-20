from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import __version__
from .backups import apply_prune, list_backups, plan_prune
from .discovery import list_sessions, load_session
from .errors import (
    EXIT_BLOCKED,
    EXIT_ERROR,
    EXIT_INTERRUPTED,
    EXIT_OK,
    EXIT_UNSUPPORTED,
    MigrateError,
    UsageError,
)
from .manifests import VERIFIED, list_history
from .migration import APPLY_STATUSES, apply_migration, plan_migration, verify_destination
from .paths import runtime_paths
from .profiles import doctor, get_profile, list_profiles
from .rollback import apply_rollback, plan_rollback
from .sync import ALREADY_SYNCED
from .workspace import inspect_workspace

MIGRATE = "migrate"
MAX_PRUNE_DAYS = 36500
COMMANDS_HELP = """commands:
  doctor
  profiles
  list PROFILE [--all] [--cwd PATH]
  inspect PROFILE SESSION_UUID
  SOURCE DEST SESSION_UUID --dry-run|--apply
  verify PROFILE SESSION_UUID
  history
  rollback MIGRATION_ID --dry-run|--apply
  backups
  prune --older-than DAYS --dry-run|--apply

Add --json anywhere for machine-readable output.
Run without arguments for interactive mode."""


def _print(payload: object) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True), flush=True)


def _home_root() -> Path | None:
    raw = os.environ.get("CODEX_MIGRATE_HOME_ROOT")
    return Path(raw) if raw else None


def cmd_doctor(_: argparse.Namespace) -> int:
    _print(doctor(runtime_paths(), home_root=_home_root()))
    return EXIT_OK


def cmd_profiles(_: argparse.Namespace) -> int:
    _print([item.to_dict() for item in list_profiles(runtime_paths(), home_root=_home_root())])
    return EXIT_OK


def cmd_list(args: argparse.Namespace) -> int:
    profile = get_profile(runtime_paths(), args.profile, home_root=_home_root())
    sessions = list_sessions(profile, cwd=args.cwd, include_archived=args.all)
    _print([item.to_dict() for item in sessions])
    return EXIT_OK


def cmd_inspect(args: argparse.Namespace) -> int:
    profile = get_profile(runtime_paths(), args.profile, home_root=_home_root())
    session = load_session(profile, args.session_uuid)
    _print(session.to_dict() | {"workspace": inspect_workspace(session)})
    return EXIT_OK


def cmd_migrate(args: argparse.Namespace) -> int:
    action = apply_migration if args.apply else plan_migration
    _print(
        action(
            runtime_paths(),
            args.source,
            args.dest,
            args.session_uuid,
            home_root=_home_root(),
        )
    )
    return EXIT_OK


def cmd_verify(args: argparse.Namespace) -> int:
    payload = verify_destination(
        runtime_paths(), args.profile, args.session_uuid, home_root=_home_root()
    )
    _print(payload)
    return EXIT_OK if payload["status"] == VERIFIED else EXIT_UNSUPPORTED


def cmd_history(_: argparse.Namespace) -> int:
    _print(list_history(runtime_paths()))
    return EXIT_OK


def cmd_rollback(args: argparse.Namespace) -> int:
    action = apply_rollback if args.apply else plan_rollback
    _print(action(runtime_paths(), args.migration_id))
    return EXIT_OK


def cmd_backups(_: argparse.Namespace) -> int:
    _print(list_backups(runtime_paths()))
    return EXIT_OK


def cmd_prune(args: argparse.Namespace) -> int:
    action = apply_prune if args.apply else plan_prune
    _print(action(runtime_paths(), args.older_than))
    return EXIT_OK


def _days(value: str) -> int:
    if not value.isdecimal() or int(value) > MAX_PRUNE_DAYS:
        raise argparse.ArgumentTypeError(f"expected 0 to {MAX_PRUNE_DAYS} days")
    return int(value)


def _add_mode(parser: argparse.ArgumentParser) -> None:
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")


def build_parser() -> tuple[argparse.ArgumentParser, set[str]]:
    parser = argparse.ArgumentParser(
        prog="codex-migrate",
        usage="codex-migrate [--version] [--json] [COMMAND ...]",
        description="Migrate a Codex, Claude Code or Grok session between local profiles without changing the source.",
        epilog=COMMANDS_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    parser.add_argument("--version", action="store_true")
    commands = parser.add_subparsers(help=argparse.SUPPRESS, metavar="COMMAND")

    def command(name: str, handler, *positionals: str, usage: str | None = None):
        child = commands.add_parser(
            name, prog=f"codex-migrate {name}", usage=usage, allow_abbrev=False
        )
        child.set_defaults(handler=handler)
        for positional in positionals:
            child.add_argument(positional)
        return child

    command("doctor", cmd_doctor)
    command("profiles", cmd_profiles)
    command("history", cmd_history)
    command("backups", cmd_backups)
    command("inspect", cmd_inspect, "profile", "session_uuid")
    command("verify", cmd_verify, "profile", "session_uuid")
    listing = command("list", cmd_list, "profile")
    listing.add_argument("--all", action="store_true")
    listing.add_argument("--cwd")
    _add_mode(command("rollback", cmd_rollback, "migration_id"))
    prune = command("prune", cmd_prune)
    prune.add_argument("--older-than", type=_days, required=True, metavar="DAYS")
    _add_mode(prune)
    _add_mode(
        command(
            MIGRATE,
            cmd_migrate,
            "source",
            "dest",
            "session_uuid",
            usage="codex-migrate SOURCE DEST SESSION_UUID --dry-run|--apply",
        )
    )
    return parser, set(commands.choices)


def _ask(prompt: str) -> str:
    try:
        return input(prompt).strip()
    except EOFError:
        return ""


def _pick(prompt: str, items: list, label: str):
    choice = _ask(prompt)
    if not choice.isdecimal() or not 1 <= int(choice) <= len(items):
        raise UsageError(f"invalid {label} selection")
    return items[int(choice) - 1]


def interactive() -> int:
    paths = runtime_paths()
    options = {"home_root": _home_root()}
    print(f"codex-migrate {__version__}")
    profiles = list_profiles(paths, home_root=_home_root())
    if not profiles:
        raise UsageError("no profiles found")
    for index, profile in enumerate(profiles, start=1):
        print(f"{index}. {profile.name} ({profile.tool}, {profile.home})")
    source = _pick("Source profile number: ", profiles, "profile")
    dest = _pick("Destination profile number: ", profiles, "profile")
    sessions = list_sessions(get_profile(paths, source.name, home_root=_home_root()))
    if not sessions:
        raise UsageError("source profile has no sessions")
    for index, session in enumerate(sessions, start=1):
        print(f"{index}. {session.uuid} {session.compatibility} {session.title or '(untitled)'}")
    session = _pick("Session number: ", sessions, "session")
    plan = plan_migration(paths, source.name, dest.name, session.uuid, **options)
    shown = ("session", "status", "reasons", "warnings", "next_steps", "workspace")
    _print({key: plan[key] for key in shown})
    if plan["status"] == ALREADY_SYNCED:
        print(f"Nothing to do. Native resume command:\n{plan['resume_command']}")
        return EXIT_OK
    if plan["status"] not in APPLY_STATUSES:
        print("Migration is not READY or FAST_FORWARD. No data was written.")
        return EXIT_UNSUPPORTED if plan["status"] == "UNSUPPORTED" else EXIT_BLOCKED
    if _ask("Type APPLY to migrate or fast-forward, anything else cancels: ") != "APPLY":
        print("Cancelled. No data was written.")
        return EXIT_OK
    result = apply_migration(paths, source.name, dest.name, session.uuid, **options)
    _print({key: result[key] for key in ("migration_id", "status", "verification_status")})
    print(f"Native resume command:\n{result['resume_command']}")
    return EXIT_OK


def _dispatch(argv: list[str]) -> int:
    argv = [item for item in argv if item != "--json"]
    if not argv:
        return interactive()
    parser, commands = build_parser()
    if argv[0] == "help":
        argv = ["--help"]
    elif not argv[0].startswith("-") and argv[0] not in commands:
        if len(argv) < 3:
            raise UsageError(f"unknown command: {argv[0]}")
        argv = [MIGRATE, *argv]
    args = parser.parse_args(argv)
    if args.version:
        print(__version__)
        return EXIT_OK
    return args.handler(args)


def main(argv: list[str] | None = None) -> int:
    try:
        return _dispatch(sys.argv[1:] if argv is None else argv)
    except MigrateError as exc:
        print(exc, file=sys.stderr)
        return exc.exit_code
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return EXIT_INTERRUPTED
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return EXIT_ERROR
    except Exception as exc:
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_ERROR
