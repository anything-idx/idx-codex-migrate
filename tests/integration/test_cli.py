import json
import os
import subprocess
import sys
from pathlib import Path

from ..fixtures.build import SESSION_A, SESSION_B, write_profiles
from ..support import Lab

ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / "codex-migrate"


class Cli(Lab):
    def run_cli(self, *args: str, code: int = 0, stdin: str = "", **env: str):
        result = subprocess.run(
            [sys.executable, str(CLI), *args],
            input=stdin,
            capture_output=True,
            text=True,
            env=os.environ | env,
        )
        self.assertEqual(result.returncode, code, result.stderr + result.stdout)
        return result

    def run_json(self, *args: str, **kwargs):
        return json.loads(self.run_cli(*args, "--json", **kwargs).stdout)

    def test_full_cycle(self):
        source = self.add()
        migrate = ("codex1", "codex2", SESSION_A)
        self.assertEqual(self.run_json("list", "codex1")[0]["uuid"], SESSION_A)
        self.assertTrue(self.run_json("inspect", "codex1", SESSION_A)["workspace"]["exists"])
        self.assertEqual(self.run_json(*migrate, "--dry-run")["status"], "READY")
        self.assertFalse((self.root / "state").exists())
        result = self.run_json(*migrate, "--apply")
        self.assertEqual(result["status"], "INTEGRITY_VERIFIED")
        self.run_cli(*migrate, "--apply", code=3)
        self.assertEqual(self.run_json("verify", "codex2", SESSION_A)["status"], "INTEGRITY_VERIFIED")
        self.assertEqual(len(self.run_json("history")), 1)
        migration_id = result["migration_id"]
        self.assertEqual(self.run_json("rollback", migration_id, "--dry-run")["status"], "READY")
        self.assertEqual(self.run_json("rollback", migration_id, "--apply")["status"], "ROLLED_BACK")
        self.assertEqual(self.files(self.home2), [])
        self.assertTrue(source.exists())

    def test_exit_codes(self):
        self.add(compacted_legacy=True)
        self.add(SESSION_B, corrupt=True)
        apply = ("codex1", "codex2")
        self.run_cli("unknown", code=2)
        self.run_cli("inspect", "nobody", SESSION_A, code=2)
        self.run_cli(*apply, SESSION_A, "--app", code=2)
        self.run_cli(*apply, SESSION_A, "--apply", "--dry-run", code=2)
        self.run_cli(*apply, SESSION_A, "--apply", code=4)
        self.run_cli(*apply, SESSION_B, "--apply", code=5)
        self.run_cli("rollback", "../x", "--apply", code=5)
        self.add(stamp="2026-12-20T08-00-00")
        self.run_cli("verify", "codex1", SESSION_A, code=4)
        self.assertEqual(self.files(self.home2), [])

    def test_help_and_version(self):
        version = (ROOT / "VERSION").read_text()
        self.assertEqual(self.run_cli("--version").stdout, version)
        self.assertIn("rollback MIGRATION_ID", self.run_cli("help").stdout)
        self.assertEqual(self.run_json("doctor")["tool_version"], version.strip())
        self.assertIn(f"## {version.strip()} ", (ROOT / "CHANGELOG.md").read_text())

    def test_interactive(self):
        self.add()
        cancelled = self.run_cli(stdin="1\n2\n1\nno\n")
        self.assertIn("No data was written", cancelled.stdout)
        self.assertEqual(self.files(self.home2), [])
        for stdin in ("0\n", "-1\n", "3\n", "x\n", "", "1\n2\n0\n"):
            with self.subTest(stdin=stdin):
                self.assertIn("selection", self.run_cli(stdin=stdin, code=2).stderr)
        self.assertIn("codex resume", self.run_cli(stdin="1\n2\n1\nAPPLY\n").stdout)
        self.assertEqual(len(self.files(self.home2)), 1)
        self.run_cli(stdin="1\n2\n1\n", code=3)

    def test_closed_pipe_is_quiet(self):
        self.add()
        reader, writer = os.pipe()
        os.close(reader)
        with os.fdopen(writer, "w") as broken:
            result = subprocess.run(
                [sys.executable, str(CLI), "list", "codex1"],
                stdout=broken,
                stderr=subprocess.PIPE,
                text=True,
            )
        self.assertEqual((result.returncode, result.stderr), (1, ""))

    def test_tool_does_not_block_itself(self):
        self.add()
        dest = self.root / "operator" / ".codex"
        (dest / "sessions").mkdir(parents=True)
        write_profiles(self.root, {"codex1": self.home1, "codex": dest})
        env = {"HOME": str(dest.parent), "CODEX_HOME": "", "CODEX_MIGRATE_SKIP_PROCESS_CHECK": "0"}
        plan = self.run_json("codex1", "codex", SESSION_A, "--dry-run", **env)
        self.assertEqual(plan["status"], "READY", plan["reasons"])

    def test_running_codex_blocks_apply(self):
        self.add()
        env = {"CODEX_MIGRATE_SKIP_PROCESS_CHECK": "0"}
        with self.codex_process("resume", CODEX_HOME=str(self.home2)):
            self.run_cli("codex1", "codex2", SESSION_A, "--apply", code=3, **env)
        self.assertEqual(self.files(self.home2), [])
