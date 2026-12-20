from __future__ import annotations

import json
import os
import subprocess
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import NamedTuple

from .codex_state import STATE_DB, _database, _read_one, _transaction
from .errors import BlockedError, IntegrityError, UnsupportedError
from .rollout import scan_rollout
from .security import check_path
from .storage import fsync_directory, publish_new
from .transcript import milliseconds

BUILTINS = {"openai", "amazon-bedrock", "amazon-bedrock-runtime", "gcp", "ollama", "lmstudio"}
READ_ONLY = json.dumps(
    {
        "type": "managed",
        "file_system": {
            "type": "restricted",
            "entries": [{"path": {"type": "special", "value": {"kind": "root"}}, "access": "read"}],
        },
        "network": "restricted",
    },
    separators=(",", ":"),
)
SELECT = "SELECT rollout_path, model_provider, model, reasoning_effort FROM threads WHERE id = ?"


class Model(NamedTuple):
    provider: str
    model: str
    effort: str | None

    @classmethod
    def from_session(cls, session):
        return cls(session.model_provider, session.model, session.reasoning_effort)


def _config(home: Path) -> dict:
    try:
        import tomllib
    except ImportError:
        try:
            import tomli as tomllib
        except ImportError as exc:
            raise UnsupportedError("Codex imports on Python 3.10 require tomli") from exc
    path = home / "config.toml"
    check_path(home, path)
    if not path.exists():
        raise UnsupportedError(f"set an explicit model in destination {path}")
    try:
        with path.open("rb") as file:
            config = tomllib.load(file)
    except (ValueError, OSError) as exc:
        raise UnsupportedError(f"cannot parse destination {path}") from exc
    if "profile" in config:
        raise UnsupportedError("Codex 0.179.0 does not support legacy profile in config.toml")
    sqlite_home = config.get("sqlite_home", os.environ.get("CODEX_SQLITE_HOME", str(home)))
    if not _text(sqlite_home) or home / Path(sqlite_home).expanduser() / STATE_DB != _database(
        home, STATE_DB
    ):
        raise UnsupportedError("cannot resolve sqlite_home for destination Codex profile")
    return config


def _text(value) -> bool:
    return isinstance(value, str) and bool(value) and value == value.strip() and value.isprintable()


def _check_provider(config: dict, provider: str) -> None:
    providers = config.get("model_providers", {})
    if (
        not _text(provider)
        or not isinstance(providers, dict)
        or (provider not in BUILTINS and not isinstance(providers.get(provider), dict))
    ):
        raise UnsupportedError("missing or unconfigured model_provider in destination config.toml")


def destination_model(home: Path, saved: Model | None = None) -> Model:
    config = _config(home)
    settings = Model(
        config.get("model_provider", "openai"),
        config.get("model"),
        config.get("model_reasoning_effort"),
    )
    _check_provider(config, settings.provider)
    if not _text(settings.model):
        raise UnsupportedError(f"set an explicit model in destination {home / 'config.toml'}")
    if settings.effort is not None and not _text(settings.effort):
        raise UnsupportedError("invalid model_reasoning_effort in destination config.toml")
    if saved:
        _check_provider(config, saved.provider)
        return saved
    return settings


def _state(home: Path) -> Path:
    check_path(home, home / "config.toml")
    path = _database(home, STATE_DB)
    if not path.is_relative_to(home):
        raise UnsupportedError("Codex imports require sqlite_home inside the destination home")
    for suffix in ("", "-wal", "-shm", "-journal"):
        check_path(home, path.with_name(path.name + suffix))
    if not path.exists() and any(
        path.with_name(path.name + suffix).exists() for suffix in ("-wal", "-shm", "-journal")
    ):
        raise BlockedError("orphaned Codex state journal")
    return path


def _initialize(path: Path) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as tmp:
        try:
            subprocess.run(
                ["codex", "app-server"],
                cwd=tmp,
                env={"HOME": tmp, "CODEX_HOME": tmp, "PATH": os.environ["PATH"]},
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15,
                check=True,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise UnsupportedError("cannot initialize Codex state database") from exc
        seed = Path(tmp) / STATE_DB
        with _transaction(seed) as db:
            db.execute("SELECT model_provider, model, reasoning_effort FROM threads LIMIT 0")
            db.execute(
                "UPDATE backfill_state SET status = 'pending', last_watermark = NULL, last_success_at = NULL"
            )
            if db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                raise BlockedError("Codex state initialization is busy")
        seed.chmod(0o600)
        publish_new(seed, path)
        fsync_directory(path.parent)


def index_plan(home: Path, uuid: str, target: Path, settings: Model) -> dict:
    path = _state(home)
    previous = _read_one(home, STATE_DB, SELECT, uuid)
    return dict(
        database=str(path),
        previous=list(previous) if previous else None,
        selected=[str(target), *settings],
    )


def validate_rollout(session, expected: Model) -> None:
    if (
        not _text(session.import_provider)
        or not _text(session.model)
        or Model.from_session(session) != expected
    ):
        raise IntegrityError("imported Codex rollout lacks matching provider, model or effort")


def verify_import(home: Path, session) -> Model:
    settings = Model.from_session(session)
    validate_rollout(session, settings)
    settings = destination_model(home, settings)
    _state(home)
    row = _read_one(home, STATE_DB, SELECT, session.uuid)
    if (
        not row
        or row[1:] != settings
        or not any(
            path.removesuffix(".zst") == row[0].removesuffix(".zst")
            for path in session.rollout_paths
        )
    ):
        raise IntegrityError(
            "Codex threads index is missing or disagrees with rollout model settings"
        )
    return settings


def rollback_problem(home: Path, uuid: str, change: dict) -> str | None:
    path = _state(home)
    if str(path) != change["database"]:
        return "destination sqlite_home changed"
    if path.exists():
        row = _read_one(home, STATE_DB, SELECT, uuid)
        if (list(row) if row else None) not in (change["previous"], change["selected"]):
            return "Codex thread settings changed after migration"
    return None


def _insert(db, uuid: str, selected: list, scan) -> None:
    created = milliseconds(scan.created)
    updated = milliseconds(scan.updated)
    db.execute(
        """INSERT INTO threads
        (id, rollout_path, model_provider, model, reasoning_effort, cwd, title, source,
         created_at, updated_at, created_at_ms, updated_at_ms, recency_at, recency_at_ms,
         sandbox_policy, approval_mode, cli_version, originator, history_mode, has_user_event,
         first_user_message, preview)
        VALUES (:uuid, :path, :provider, :model, :effort, :cwd, :title, 'cli',
                :created, :updated, :created_ms, :updated_ms, :updated, :updated_ms,
                :permissions, 'on-request', :version, 'codex-migrate', 'legacy',
                :has_user, :title, :title)""",
        dict(
            uuid=uuid,
            path=selected[0],
            **Model(*selected[1:])._asdict(),
            cwd=scan.cwd,
            title=scan.title or "",
            has_user=int(bool(scan.title)),
            created=created // 1000,
            updated=updated // 1000,
            created_ms=created,
            updated_ms=updated,
            permissions=READ_ONLY,
            version=scan.cli_version,
        ),
    )


@contextmanager
def index_change(manifest: dict, directory: Path | None = None, *, undo=False):
    change = manifest.get("codex_index")
    if not change:
        yield
        return
    home = Path(manifest["destination_home"])
    uuid = manifest["session_uuid"]
    path = _state(home)
    if str(path) != change["database"]:
        raise BlockedError("destination sqlite_home changed")
    if not path.exists():
        if undo:
            yield
            return
        _initialize(path)
    previous, selected = change["previous"], change["selected"]
    with _transaction(path) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(SELECT, (uuid,)).fetchone()
        actual = list(row) if row else None
        if actual != previous and not (undo and actual == selected):
            raise BlockedError("Codex thread settings changed during or after migration")
        if undo:
            yield
            if actual != previous and previous is None:
                db.execute("DELETE FROM threads WHERE id = ?", (uuid,))
            elif actual != previous:
                _update(db, uuid, previous)
        else:
            target = Path(selected[0])
            scan = scan_rollout(directory / target.name)
            validate_rollout(scan, Model(*selected[1:]))
            if scan.session_id != uuid:
                raise IntegrityError("unexpected thread in converted rollout")
            if previous is None:
                _insert(db, uuid, selected, scan)
            elif previous != selected:
                _update(db, uuid, selected)
            yield
            if db.execute(SELECT, (uuid,)).fetchone() != tuple(selected):
                raise IntegrityError("Codex threads index does not match converted rollout")
        db.execute("COMMIT")


def _update(db, uuid, values):
    db.execute(
        """UPDATE threads SET rollout_path = ?, model_provider = ?, model = ?,
           reasoning_effort = ? WHERE id = ?""",
        (*values, uuid),
    )
