from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))

from fixtures.build import SESSION_A, make_home, write_profiles, write_rollout  # noqa: E402

CLI = ROOT / "codex-migrate"


class CliIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.workspace = self.root / "ws"
        self.workspace.mkdir()
        self.home1 = make_home(self.root, "codex1")
        self.home2 = make_home(self.root, "codex2")
        self.config = write_profiles(self.root, {"codex1": self.home1, "codex2": self.home2})
        self.state = self.root / "state"
        write_rollout(self.home1, SESSION_A, cwd=str(self.workspace), title="cli fixture")
        self.env = os.environ.copy()
        self.env["CODEX_MIGRATE_STATE"] = str(self.state)
        self.env["CODEX_MIGRATE_CONFIG"] = str(self.config)
        self.env["CODEX_MIGRATE_HOME_ROOT"] = str(self.root)
        self.env["CODEX_MIGRATE_SKIP_PROCESS_CHECK"] = "1"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_cli(self, args: list[str], env: dict | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(CLI), *args],
            check=False,
            capture_output=True,
            text=True,
            env=env or self.env,
        )

    def test_discovery_dry_run_apply_verify_rollback(self) -> None:
        listed = self.run_cli(["list", "codex1", "--json"])
        self.assertEqual(listed.returncode, 0, listed.stderr)
        sessions = json.loads(listed.stdout)
        self.assertEqual(sessions[0]["uuid"], SESSION_A)

        inspect = self.run_cli(["inspect", "codex1", SESSION_A, "--json"])
        self.assertEqual(inspect.returncode, 0, inspect.stderr)

        dry = self.run_cli(["codex1", "codex2", SESSION_A, "--dry-run", "--json"])
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertEqual(json.loads(dry.stdout)["status"], "READY")
        self.assertFalse(any(self.home2.rglob("rollout-*.jsonl")))

        applied = self.run_cli(["codex1", "codex2", SESSION_A, "--apply", "--json"])
        self.assertEqual(applied.returncode, 0, applied.stderr + applied.stdout)
        manifest = json.loads(applied.stdout)
        self.assertEqual(manifest["status"], "INTEGRITY_VERIFIED")

        verified = self.run_cli(["verify", "codex2", SESSION_A, "--json"])
        self.assertEqual(verified.returncode, 0, verified.stderr)

        history = self.run_cli(["history", "--json"])
        self.assertEqual(history.returncode, 0, history.stderr)
        self.assertTrue(json.loads(history.stdout))

        rolled = self.run_cli(["rollback", manifest["migration_id"], "--apply", "--json"])
        self.assertEqual(rolled.returncode, 0, rolled.stderr + rolled.stdout)
        self.assertFalse(any(self.home2.rglob("rollout-*.jsonl")))
        self.assertTrue(any(self.home1.rglob("rollout-*.jsonl")))

    def test_destination_process_blocks_apply(self) -> None:
        fake_bin = self.root / "bin"
        fake_bin.mkdir()
        codex = fake_bin / "codex"
        codex.write_text("#!/bin/sh\nsleep 30\n", encoding="utf-8")
        os.chmod(codex, 0o755)
        env = self.env.copy()
        env.pop("CODEX_MIGRATE_SKIP_PROCESS_CHECK", None)
        env["CODEX_HOME"] = str(self.home2)
        proc = subprocess.Popen(["/bin/bash", "-c", f"exec -a codex {codex}"], env=env)
        try:
            time.sleep(0.2)
            dry = self.run_cli(["codex1", "codex2", SESSION_A, "--dry-run", "--json"], env=env)
            self.assertEqual(dry.returncode, 0, dry.stderr)
            payload = json.loads(dry.stdout)
            self.assertEqual(payload["status"], "BLOCKED")
            applied = self.run_cli(["codex1", "codex2", SESSION_A, "--apply", "--json"], env=env)
            self.assertNotEqual(applied.returncode, 0)
            self.assertFalse(any(self.home2.rglob("rollout-*.jsonl")))
        finally:
            proc.terminate()
            proc.wait(timeout=5)

    def test_idle_app_server_does_not_block_dry_run(self) -> None:
        fake_bin = self.root / "bin-daemon"
        fake_bin.mkdir()
        daemon = fake_bin / "codex"
        daemon.write_text("#!/bin/sh\nsleep 30\n", encoding="utf-8")
        os.chmod(daemon, 0o755)
        env = self.env.copy()
        env.pop("CODEX_MIGRATE_SKIP_PROCESS_CHECK", None)
        env["CODEX_HOME"] = str(self.home2)
        proc = subprocess.Popen(
            ["/bin/bash", "-c", f"exec -a codex {daemon} app-server --listen unix://"],
            env=env,
        )
        try:
            time.sleep(0.2)
            dry = self.run_cli(["codex1", "codex2", SESSION_A, "--dry-run", "--json"], env=env)
            self.assertEqual(dry.returncode, 0, dry.stderr)
            payload = json.loads(dry.stdout)
            self.assertEqual(payload["status"], "READY", payload.get("reasons"))
        finally:
            proc.terminate()
            proc.wait(timeout=5)

    def test_default_profile_name_does_not_block_itself(self) -> None:
        fake_home = self.root / "operator-home"
        dest = fake_home / ".codex"
        (dest / "sessions").mkdir(parents=True)
        config = write_profiles(self.root, {"codex1": self.home1, "codex": dest})
        env = self.env.copy()
        env["CODEX_MIGRATE_CONFIG"] = str(config)
        env["HOME"] = str(fake_home)
        env.pop("CODEX_HOME", None)
        env.pop("CODEX_MIGRATE_SKIP_PROCESS_CHECK", None)
        dry = self.run_cli(["codex1", "codex", SESSION_A, "--dry-run", "--json"], env=env)
        self.assertEqual(dry.returncode, 0, dry.stderr)
        payload = json.loads(dry.stdout)
        self.assertEqual(payload["status"], "READY", payload.get("reasons"))

    def test_default_home_process_is_detected(self) -> None:
        sys.path.insert(0, str(ROOT / "src"))
        from codex_migrate.locking import codex_processes_for_home

        fake_home = self.root / "home"
        default_codex = fake_home / ".codex"
        default_codex.mkdir(parents=True)
        fake_bin = self.root / "bin-default"
        fake_bin.mkdir()
        codex = fake_bin / "codex"
        codex.write_text("#!/bin/sh\nsleep 30\n", encoding="utf-8")
        os.chmod(codex, 0o755)
        env = os.environ.copy()
        env["HOME"] = str(fake_home)
        env.pop("CODEX_HOME", None)
        proc = subprocess.Popen(["/bin/bash", "-c", f"exec -a codex {codex}"], env=env)
        try:
            time.sleep(0.2)
            found = codex_processes_for_home(str(default_codex))
            self.assertTrue(any(item["pid"] == proc.pid for item in found))
        finally:
            proc.terminate()
            proc.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
