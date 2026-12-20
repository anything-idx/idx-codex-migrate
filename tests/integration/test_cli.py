import json
import os
import subprocess
import sys
from pathlib import Path

from ..fixtures.build import SESSION_A, SESSION_B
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
        self.assertEqual((result["status"], result["changed"]), ("INTEGRITY_VERIFIED", True))
        repeated = self.run_json(*migrate, "--apply")
        self.assertEqual((repeated["status"], repeated["changed"]), ("ALREADY_SYNCED", False))
        self.assertEqual(self.run_json("verify", "codex2", SESSION_A)["status"], "INTEGRITY_VERIFIED")
        self.assertEqual(len(self.run_json("history")), 1)
        migration_id = result["migration_id"]
        self.assertEqual(self.run_json("rollback", migration_id, "--dry-run")["status"], "READY")
        self.assertEqual(self.run_json("rollback", migration_id, "--apply")["status"], "ROLLED_BACK")
        self.assertEqual(self.files(self.home2), [])
        self.assertTrue(source.exists())

    def test_exit_codes(self):
        base = {"thread_id": SESSION_B, "end_byte_offset": 9}
        self.add(history_base=base)
        route = ("codex1", "codex2")
        self.run_cli("unknown", code=2)
        self.run_cli("inspect", "nobody", SESSION_A, code=2)
        self.run_cli(*route, SESSION_B, "--apply", code=2)
        self.run_cli(*route, SESSION_A, "--app", code=2)
        self.run_cli(*route, SESSION_A, "--apply", "--dry-run", code=2)
        self.run_cli(*route, SESSION_A, "--apply", code=4)
        self.run_cli("verify", "codex1", SESSION_A, code=4)
        self.add(SESSION_B).write_bytes(b"{broken")
        self.run_cli(*route, SESSION_B, "--apply", code=5)
        self.run_cli("rollback", "../x", "--apply", code=5)
        self.assertEqual(self.files(self.home2), [])

    def test_conflict_exit_code(self):
        source = self.add()
        self.append(self.mirror(source), "right")
        self.append(source, "left")
        plan = self.run_json("codex1", "codex2", SESSION_A, "--dry-run")
        self.assertEqual(plan["status"], "CONFLICT")
        error = self.run_cli("codex1", "codex2", SESSION_A, "--apply", code=3).stderr
        self.assertIn("Nothing was changed", error)

    def test_backup_commands(self):
        source = self.add()
        self.mirror(source)
        self.append(source, "ahead")
        self.run_json("codex1", "codex2", SESSION_A, "--apply")
        self.assertEqual(len(self.run_json("backups")["backups"]), 1)
        self.assertEqual(self.run_json("prune", "--older-than", "30", "--dry-run")["remove"], [])
        self.assertEqual(self.run_json("prune", "--older-than", "30", "--apply")["status"], "PRUNED")
        for args in (("--older-than", "-1", "--apply"), ("--older-than", "1"), ("--apply",)):
            with self.subTest(args=args):
                self.run_cli("prune", *args, code=2)
        self.assertEqual(len(self.run_json("backups")["backups"]), 1)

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
        self.assertIn("Nothing to do", self.run_cli(stdin="1\n2\n1\n").stdout)
        self.append(self.files(self.home2)[0], "newer")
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
