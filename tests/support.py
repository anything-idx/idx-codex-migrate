from __future__ import annotations

import fcntl
import json
import os
import signal
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from unittest import mock

from codex_migrate import migration
from codex_migrate.codex_state import HISTORY_DB, HISTORY_TABLES, STATE_DB
from codex_migrate.migration import apply_migration, plan_migration
from codex_migrate.paths import runtime_paths
from codex_migrate.profiles import get_profile

from .fixtures.build import SESSION_A, make_home, write_profiles, write_rollout

FAKE_CODEX = """#!/bin/sh
if [ "$*" = --version ]; then
    echo "${FAKE_CODEX_VERSION:-codex-cli 0.179.0}"
    exit
fi
[ -z "$FAKE_ROLLOUT" ] || exec 3>>"$FAKE_ROLLOUT"
[ -z "$FAKE_ROLLOUT_READ" ] || exec 4<"$FAKE_ROLLOUT_READ"
echo ready
exec sleep 60
"""


class Lab(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.home1 = make_home(self.root, "codex1")
        self.home2 = make_home(self.root, "codex2")
        self.config = write_profiles(self.root, {"codex1": self.home1, "codex2": self.home2})
        self.codex = self.root / "bin" / "codex"
        self.codex.parent.mkdir()
        self.codex.write_text(FAKE_CODEX, encoding="utf-8")
        self.codex.chmod(0o755)
        environ = mock.patch.dict(
            os.environ,
            {
                "CODEX_MIGRATE_STATE": str(self.root / "state"),
                "CODEX_MIGRATE_CONFIG": str(self.config),
                "CODEX_MIGRATE_HOME_ROOT": str(self.root),
                "PATH": f"{self.codex.parent}{os.pathsep}{os.environ['PATH']}",
            },
        )
        environ.start()
        self.addCleanup(environ.stop)
        self.paths = runtime_paths()

    def add(self, uuid: str = SESSION_A, home: Path | None = None, **kwargs) -> Path:
        return write_rollout(home or self.home1, uuid, cwd=str(self.workspace), **kwargs)

    def mirror(self, source: Path) -> Path:
        dest = self.home2 / source.relative_to(self.home1)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(source.read_bytes())
        dest.chmod(0o600)
        return dest

    def append(self, path: Path, marker: str, kind: str = "user_message") -> None:
        self.write(path, {"type": "event_msg", "payload": {"type": kind, "message": marker}})

    def settings(self, path: Path, model: str = "other-model") -> None:
        payload = {"type": "thread_settings_applied", "thread_settings": {"model": model}}
        self.write(path, {"type": "event_msg", "payload": payload})

    def write(self, path: Path, record: dict) -> None:
        record = {"timestamp": "2026-12-20T00:05:00.000Z"} | record
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, separators=(",", ":")) + "\n")

    def plan(self, source="codex1", dest="codex2", uuid=SESSION_A) -> dict:
        return plan_migration(
            self.paths, source, dest, uuid, home_root=self.root
        )

    def apply(self, source="codex1", dest="codex2", uuid=SESSION_A) -> dict:
        return apply_migration(
            self.paths, source, dest, uuid, home_root=self.root
        )

    def profile(self, name: str = "codex1"):
        return get_profile(self.paths, name, home_root=self.root)

    def manifests(self) -> list[dict]:
        return [
            json.loads(path.read_text(encoding="utf-8"))
            for path in sorted(self.paths.migration_dir.glob("*.json"))
        ]

    def files(self, home: Path) -> list[Path]:
        return [path for path in (home / "sessions").rglob("*") if not path.is_dir()]

    @contextmanager
    def writer_lock(self, home: Path, uuid: str = SESSION_A):
        directory = home / "thread-writer-locks"
        directory.mkdir(exist_ok=True)
        with (directory / f"{uuid}.lock").open("a+") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def during_publish(self, action):
        original = migration.staged_rollout

        @contextmanager
        def staged(*args):
            with original(*args) as staging:
                action()
                yield staging

        return mock.patch.object(migration, "staged_rollout", staged)

    def kill_at(self, module, name: str, call, occurrence: int = 1, when=lambda *_: True) -> None:
        child = os.fork()
        if child == 0:
            remaining = [occurrence]
            original = getattr(module, name)

            def killer(*args, **kwargs):
                remaining[0] -= when(*args)
                if remaining[0] == 0:
                    os.kill(os.getpid(), signal.SIGKILL)
                return original(*args, **kwargs)

            try:
                with mock.patch.object(module, name, killer):
                    call()
            finally:
                os._exit(1)
        _, status = os.waitpid(child, 0)
        self.assertTrue(os.WIFSIGNALED(status), f"{name} was not reached")
        self.assertEqual(os.WTERMSIG(status), signal.SIGKILL)

    def codex_databases(self, home: Path) -> None:
        with closing(sqlite3.connect(home / STATE_DB)) as state, state:
            state.execute(
                "CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT, archived INTEGER)"
            )
        with closing(sqlite3.connect(home / HISTORY_DB)) as history, history:
            for table in HISTORY_TABLES:
                history.execute(
                    f"CREATE TABLE {table} "
                    "(thread_id TEXT PRIMARY KEY, next_rollout_byte_offset INTEGER)"
                )

    def register(self, home: Path, path: Path, uuid: str = SESSION_A, archived: int = 0) -> None:
        with closing(sqlite3.connect(home / STATE_DB)) as state, state:
            state.execute(
                "INSERT OR REPLACE INTO threads VALUES (?, ?, ?)", (uuid, str(path), archived)
            )

    def project(self, home: Path, rollout_id: str, offset: int) -> None:
        with closing(sqlite3.connect(home / HISTORY_DB)) as history, history:
            for table in HISTORY_TABLES:
                history.execute(f"DELETE FROM {table} WHERE thread_id = ?", (rollout_id,))
                history.execute(f"INSERT INTO {table} VALUES (?, ?)", (rollout_id, offset))

    def projected(self, home: Path) -> dict[str, int]:
        with closing(sqlite3.connect(home / HISTORY_DB)) as history:
            tables = [
                dict(history.execute(f"SELECT * FROM {table}")) for table in HISTORY_TABLES
            ]
        self.assertTrue(all(table == tables[0] for table in tables))
        return tables[0]

    def snapshot(self, home: Path) -> dict[str, bytes]:
        return {
            str(path.relative_to(home)): path.read_bytes()
            for path in sorted(home.rglob("*"))
            if path.is_file()
        }

    @contextmanager
    def codex_process(self, *args: str, **env: str):
        process = subprocess.Popen(
            [str(self.codex), *args],
            env=os.environ | env,
            stdout=subprocess.PIPE,
            text=True,
        )
        try:
            self.assertEqual(process.stdout.readline(), "ready\n")
            yield process
        finally:
            process.kill()
            process.communicate()


def compress(path: Path) -> Path:
    subprocess.run(["zstd", "-q", "--rm", str(path)], check=True)
    return path.with_name(path.name + ".zst")
