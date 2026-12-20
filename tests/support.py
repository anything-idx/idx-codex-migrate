from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

from codex_migrate import storage
from codex_migrate.migration import apply_migration, plan_migration
from codex_migrate.paths import runtime_paths
from codex_migrate.profiles import get_profile

from .fixtures.build import SESSION_A, make_home, write_profiles, write_rollout

FAKE_CODEX = f"""#!{sys.executable}
import os
import sys
import time

if sys.argv[1:] == ["--version"]:
    print(os.environ.get("FAKE_CODEX_VERSION", "codex-cli 0.179.0"))
    sys.exit()
handle = open(os.environ["FAKE_ROLLOUT"], "a") if "FAKE_ROLLOUT" in os.environ else None
print("ready", flush=True)
time.sleep(60)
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
                "CODEX_MIGRATE_SKIP_PROCESS_CHECK": "1",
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
        dest.write_bytes(source.read_bytes())
        dest.chmod(0o600)
        return dest

    def append(self, path: Path, marker: str) -> None:
        record = {
            "timestamp": "2026-12-20T00:05:00.000Z",
            "type": "event_msg",
            "payload": {"type": "task_complete", "marker": marker},
        }
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, separators=(",", ":")) + "\n")

    def plan(self, source="codex1", dest="codex2", uuid=SESSION_A, check_processes=False) -> dict:
        return plan_migration(
            self.paths, source, dest, uuid, home_root=self.root, check_processes=check_processes
        )

    def apply(self, source="codex1", dest="codex2", uuid=SESSION_A, check_processes=False) -> dict:
        return apply_migration(
            self.paths, source, dest, uuid, home_root=self.root, check_processes=check_processes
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

    def during_copy(self, action):
        original = storage.copy_private

        def copy(origin, target):
            original(origin, target)
            if target.name.startswith("."):
                action()

        return mock.patch.object(storage, "copy_private", copy)

    def lock_during_copy(self, home: Path):
        lock = self.writer_lock(home)
        self.addCleanup(lock.__exit__, None, None, None)
        return self.during_copy(lock.__enter__)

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
