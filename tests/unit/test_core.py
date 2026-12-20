from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from fixtures.build import (  # noqa: E402
    SESSION_A,
    SESSION_B,
    SESSION_CYCLE,
    SESSION_PARENT,
    make_home,
    write_profiles,
    write_rollout,
)
from codex_migrate.cli import main  # noqa: E402
from codex_migrate.compatibility import is_supported, parse_version  # noqa: E402
from codex_migrate.dependency import build_graph  # noqa: E402
from codex_migrate.discovery import list_sessions, load_session  # noqa: E402
from codex_migrate.errors import BlockedError, IntegrityError, UnsupportedError  # noqa: E402
from codex_migrate.integrity import sha256_file, validate_jsonl  # noqa: E402
from codex_migrate.locking import MigrationLock, _looks_like_codex, classify_process  # noqa: E402
from codex_migrate.migration import apply_migration, plan_migration, verify_destination  # noqa: E402
from codex_migrate.paths import runtime_paths  # noqa: E402
from codex_migrate.profiles import get_profile  # noqa: E402
from codex_migrate.rollback import apply_rollback, plan_rollback  # noqa: E402
from codex_migrate.security import assert_no_traversal, require_uuid  # noqa: E402


class Lab(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state = self.root / "state"
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        (self.workspace / "README").write_text("lab\n", encoding="utf-8")
        self.home1 = make_home(self.root, "codex1")
        self.home2 = make_home(self.root, "codex2")
        self.config = write_profiles(
            self.root, {"codex1": self.home1, "codex2": self.home2}
        )
        os.environ["CODEX_MIGRATE_STATE"] = str(self.state)
        os.environ["CODEX_MIGRATE_CONFIG"] = str(self.config)
        os.environ["CODEX_MIGRATE_HOME_ROOT"] = str(self.root)
        os.environ["CODEX_MIGRATE_SKIP_PROCESS_CHECK"] = "1"
        self.paths = runtime_paths()

    def tearDown(self) -> None:
        self.tmp.cleanup()
        for key in (
            "CODEX_MIGRATE_STATE",
            "CODEX_MIGRATE_CONFIG",
            "CODEX_MIGRATE_HOME_ROOT",
            "CODEX_MIGRATE_SKIP_PROCESS_CHECK",
        ):
            os.environ.pop(key, None)

    def add_single(self, uuid: str = SESSION_A, **kwargs) -> Path:
        return write_rollout(self.home1, uuid, cwd=str(self.workspace), **kwargs)


class TestBasics(Lab):
    def test_migrate_process_is_not_codex(self) -> None:
        cmdline = (
            "/usr/bin/python3 /opt/codex-migrate/codex-migrate "
            "codex1 codex 11111111-1111-4111-8111-111111111111 --dry-run --json"
        )
        self.assertFalse(_looks_like_codex(cmdline, "python3"))
        self.assertFalse(_looks_like_codex("/usr/local/bin/codex-migrate codex1 codex UUID", "codex-migrate"))
        self.assertTrue(_looks_like_codex("/root/.codex/packages/standalone/bin/codex resume UUID", "codex"))
        self.assertTrue(_looks_like_codex("codex --version", "codex"))
        self.assertEqual(classify_process("codex --version"), "probe")
        self.assertEqual(classify_process("codex resume UUID"), "tui")

    def test_version_and_uuid(self) -> None:
        self.assertEqual(parse_version("codex-cli 0.179.0"), "0.179.0")
        self.assertTrue(is_supported("0.179.0"))
        self.assertFalse(is_supported("0.178.0"))
        self.assertEqual(require_uuid(SESSION_A), SESSION_A)

    def test_list_and_inspect_single(self) -> None:
        self.add_single(title="keep context")
        profile = get_profile(self.paths, "codex1", home_root=self.root)
        sessions = list_sessions(profile)
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0].compatibility, "SUPPORTED")
        loaded = load_session(profile, SESSION_A)
        self.assertEqual(loaded.title, "keep context")
        self.assertEqual(loaded.history_base, "absent")

    def test_cwd_filter(self) -> None:
        self.add_single()
        profile = get_profile(self.paths, "codex1", home_root=self.root)
        self.assertEqual(list_sessions(profile, cwd="/no/such"), [])
        self.assertEqual(len(list_sessions(profile, cwd=str(self.workspace))), 1)


class TestMigration(Lab):
    def test_single_rollout_preserves_hash_and_source(self) -> None:
        source = self.add_single()
        before = source.read_bytes()
        digest = sha256_file(source)
        plan = plan_migration(
            self.paths, "codex1", "codex2", SESSION_A, home_root=self.root, check_processes=False
        )
        self.assertEqual(plan["status"], "READY")
        result = apply_migration(
            self.paths, "codex1", "codex2", SESSION_A, home_root=self.root, check_processes=False
        )
        dest = Path(result["created_files"][0])
        self.assertEqual(sha256_file(dest), digest)
        self.assertEqual(source.read_bytes(), before)
        self.assertEqual(result["status"], "INTEGRITY_VERIFIED")
        verified = verify_destination(self.paths, "codex2", SESSION_A, home_root=self.root)
        self.assertEqual(verified["sha256"], digest)
        meta = validate_jsonl(dest)["session_meta"]
        self.assertTrue(meta["has_creator_user_id"])
        self.assertFalse(meta["account_scoped"])

    def test_no_overwrite_and_uuid_conflict(self) -> None:
        self.add_single()
        write_rollout(self.home2, SESSION_A, cwd=str(self.workspace), title="already there")
        plan = plan_migration(
            self.paths, "codex1", "codex2", SESSION_A, home_root=self.root, check_processes=False
        )
        self.assertEqual(plan["status"], "CONFLICT")
        with self.assertRaises(BlockedError):
            apply_migration(
                self.paths, "codex1", "codex2", SESSION_A, home_root=self.root, check_processes=False
            )

    def test_verified_compacted_is_ready(self) -> None:
        self.add_single(compacted=True)
        plan = plan_migration(
            self.paths, "codex1", "codex2", SESSION_A, home_root=self.root, check_processes=False
        )
        self.assertEqual(plan["session"]["classification"], "compacted")
        self.assertEqual(plan["status"], "READY")
        self.assertEqual(plan["session"]["compaction"], "replacement_history")

    def test_legacy_compacted_unsupported(self) -> None:
        self.add_single(compacted_legacy=True)
        plan = plan_migration(
            self.paths, "codex1", "codex2", SESSION_A, home_root=self.root, check_processes=False
        )
        self.assertEqual(plan["status"], "UNSUPPORTED")
        self.assertTrue(any("not replayable" in item for item in plan["reasons"]))

    def test_verified_compacted_copy_preserves_bytes(self) -> None:
        source = self.add_single(compacted=True)
        before = source.read_bytes()
        plan = plan_migration(
            self.paths, "codex1", "codex2", SESSION_A, home_root=self.root, check_processes=False
        )
        self.assertEqual(plan["status"], "READY")
        result = apply_migration(
            self.paths, "codex1", "codex2", SESSION_A, home_root=self.root, check_processes=False
        )
        dest = Path(result["created_files"][0])
        self.assertEqual(dest.read_bytes(), before)
        self.assertEqual(source.read_bytes(), before)
        self.assertIn(b'"type":"compacted"', dest.read_bytes())
        self.assertIn(b"replacement_history", dest.read_bytes())
        self.assertIn(b"window_number", dest.read_bytes())
        self.assertIn(b"resume_metadata", dest.read_bytes())
        verified = verify_destination(
            self.paths, "codex2", SESSION_A, home_root=self.root, expected_sha256=plan["files"][0]["sha256"]
        )
        self.assertEqual(verified["status"], "INTEGRITY_VERIFIED")
        rolled = apply_rollback(self.paths, result["migration_id"], check_processes=False)
        self.assertEqual(rolled["status"], "ROLLED_BACK")
        self.assertFalse(dest.exists())
        self.assertEqual(source.read_bytes(), before)

    def test_multiple_rollouts_unsupported(self) -> None:
        self.add_single()
        write_rollout(
            self.home1,
            SESSION_A,
            cwd=str(self.workspace),
            stamp="2026-12-20T08-00-00",
        )
        plan = plan_migration(
            self.paths, "codex1", "codex2", SESSION_A, home_root=self.root, check_processes=False
        )
        self.assertEqual(plan["status"], "UNSUPPORTED")

    def test_history_base_and_missing_dependency(self) -> None:
        path = self.add_single(history_base=SESSION_PARENT)
        plan = plan_migration(
            self.paths, "codex1", "codex2", SESSION_A, home_root=self.root, check_processes=False
        )
        self.assertEqual(plan["status"], "UNSUPPORTED")
        self.assertTrue(any("missing dependency" in item or "history_base" in item for item in plan["reasons"]))
        graph = build_graph([path], {SESSION_A})
        self.assertIn(SESSION_PARENT, graph["missing"])

    def test_forked_unsupported(self) -> None:
        self.add_single(forked_from_id=SESSION_PARENT)
        plan = plan_migration(
            self.paths, "codex1", "codex2", SESSION_A, home_root=self.root, check_processes=False
        )
        self.assertEqual(plan["status"], "UNSUPPORTED")

    def test_circular_dependency(self) -> None:
        path = self.add_single(history_base=SESSION_A)
        graph = build_graph([path], {SESSION_A})
        self.assertTrue(graph["circular"])
        plan = plan_migration(
            self.paths, "codex1", "codex2", SESSION_A, home_root=self.root, check_processes=False
        )
        self.assertEqual(plan["status"], "UNSUPPORTED")
        self.assertTrue(any("circular" in item for item in plan["reasons"]))

    def test_stale_writer_lock_file_does_not_block(self) -> None:
        self.add_single()
        lock_dir = self.home1 / "thread-writer-locks"
        lock_dir.mkdir()
        (lock_dir / f"{SESSION_A}.lock").write_text("", encoding="utf-8")
        plan = plan_migration(
            self.paths, "codex1", "codex2", SESSION_A, home_root=self.root, check_processes=False
        )
        self.assertEqual(plan["status"], "READY")
        self.assertTrue((lock_dir / f"{SESSION_A}.lock").exists())

    def test_writer_lock_blocks(self) -> None:
        import fcntl

        self.add_single()
        lock_dir = self.home1 / "thread-writer-locks"
        lock_dir.mkdir()
        lock_path = lock_dir / f"{SESSION_A}.lock"
        handle = lock_path.open("a+")
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            plan = plan_migration(
                self.paths, "codex1", "codex2", SESSION_A, home_root=self.root, check_processes=False
            )
            self.assertEqual(plan["status"], "BLOCKED")
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            handle.close()

    def test_corrupted_jsonl(self) -> None:
        path = self.add_single(corrupt=True)
        with self.assertRaises(IntegrityError):
            validate_jsonl(path)

    def test_interrupted_migration_and_rollback(self) -> None:
        source = self.add_single()
        before = sha256_file(source)
        with self.assertRaises(IntegrityError):
            apply_migration(
                self.paths,
                "codex1",
                "codex2",
                SESSION_A,
                home_root=self.root,
                check_processes=False,
                fault="interrupt",
            )
        self.assertEqual(sha256_file(source), before)
        self.assertFalse(any(self.home2.rglob("*.jsonl")))

    def test_source_change_fault(self) -> None:
        source = self.add_single()
        before = source.read_bytes()
        with self.assertRaises(IntegrityError):
            apply_migration(
                self.paths,
                "codex1",
                "codex2",
                SESSION_A,
                home_root=self.root,
                check_processes=False,
                fault="source_changed",
            )
        self.assertEqual(source.read_bytes(), before)

    def test_rollback_and_changed_destination(self) -> None:
        self.add_single()
        result = apply_migration(
            self.paths, "codex1", "codex2", SESSION_A, home_root=self.root, check_processes=False
        )
        dry = plan_rollback(self.paths, result["migration_id"], check_processes=False)
        self.assertEqual(dry["status"], "READY")
        dest = Path(result["created_files"][0])
        dest.write_text(dest.read_text(encoding="utf-8") + "\n", encoding="utf-8")
        blocked = plan_rollback(self.paths, result["migration_id"], check_processes=False)
        self.assertEqual(blocked["status"], "BLOCKED")
        # Restore exact bytes then roll back a second migration.
        self.add_single(SESSION_B, title="second")
        second = apply_migration(
            self.paths, "codex1", "codex2", SESSION_B, home_root=self.root, check_processes=False
        )
        rolled = apply_rollback(self.paths, second["migration_id"], check_processes=False)
        self.assertEqual(rolled["status"], "ROLLED_BACK")
        self.assertFalse(Path(second["created_files"][0]).exists())
        self.assertTrue((self.home1 / "sessions").exists())

    def test_account_metadata_unchanged(self) -> None:
        source = self.add_single(account_scoped=True, creator_user_id="user-original")
        apply_migration(
            self.paths, "codex1", "codex2", SESSION_A, home_root=self.root, check_processes=False
        )
        dest = next(self.home2.rglob("*.jsonl"))
        self.assertEqual(source.read_bytes(), dest.read_bytes())
        payload = json.loads(dest.read_text(encoding="utf-8").splitlines()[0])["payload"]
        self.assertEqual(payload["creator_user_id"], "user-original")
        self.assertTrue(payload["account_scoped"])

    def test_workspace_warning(self) -> None:
        self.add_single()
        plan = plan_migration(
            self.paths, "codex1", "codex2", SESSION_A, home_root=self.root, check_processes=False
        )
        self.assertTrue(plan["workspace"]["exists"])

    def test_symlink_and_traversal(self) -> None:
        target = self.add_single()
        link = self.home1 / "sessions" / "2026" / "12" / "20" / "rollout-link.jsonl"
        link.symlink_to(target)
        with self.assertRaises(BlockedError):
            assert_no_traversal(self.home1 / "sessions" / ".." / ".." / "etc" / "passwd", self.home1)

    def test_world_writable_rejected(self) -> None:
        path = self.add_single()
        os.chmod(path, 0o666)
        with self.assertRaises(BlockedError):
            plan_migration(
                self.paths, "codex1", "codex2", SESSION_A, home_root=self.root, check_processes=False
            )

    def test_concurrent_lock(self) -> None:
        with MigrationLock(self.paths):
            with self.assertRaises(BlockedError):
                with MigrationLock(self.paths):
                    pass

    def test_cli_dry_run_and_history(self) -> None:
        import io
        from contextlib import redirect_stdout

        self.add_single()
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["codex1", "codex2", SESSION_A, "--dry-run", "--json"])
        self.assertEqual(code, 0)
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["--version"])
        self.assertEqual(code, 0)
        self.assertIn("0.3.0", buf.getvalue())

    def test_uncommitted_workspace_warning(self) -> None:
        subprocess_mod = __import__("subprocess")
        subprocess_mod.run(["git", "init"], cwd=self.workspace, check=True, capture_output=True)
        subprocess_mod.run(["git", "config", "user.email", "lab@example.invalid"], cwd=self.workspace, check=True)
        subprocess_mod.run(["git", "config", "user.name", "lab"], cwd=self.workspace, check=True)
        subprocess_mod.run(["git", "add", "README"], cwd=self.workspace, check=True, capture_output=True)
        subprocess_mod.run(["git", "commit", "-m", "init"], cwd=self.workspace, check=True, capture_output=True)
        (self.workspace / "dirty.txt").write_text("change\n", encoding="utf-8")
        self.add_single()
        plan = plan_migration(
            self.paths, "codex1", "codex2", SESSION_A, home_root=self.root, check_processes=False
        )
        self.assertTrue(plan["workspace"]["dirty"])
        self.assertTrue(any("uncommitted" in item for item in plan["workspace"]["warnings"]))

    def _append_record(self, path: Path, marker: str) -> None:
        record = {
            "timestamp": "2026-12-20T00:05:00.000Z",
            "type": "event_msg",
            "payload": {"type": "task_complete", "marker": marker},
        }
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, separators=(",", ":")) + "\n")

    def test_fast_forward_sync_states_and_rollback(self) -> None:
        source = self.add_single(compacted=True)
        dest = self.home2 / source.relative_to(self.home1)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(source.read_bytes())
        os.chmod(dest, 0o600)

        equal = plan_migration(
            self.paths, "codex1", "codex2", SESSION_A, home_root=self.root, check_processes=False
        )
        self.assertEqual(equal["status"], "ALREADY_SYNCED")
        with self.assertRaises(BlockedError):
            apply_migration(
                self.paths, "codex1", "codex2", SESSION_A, home_root=self.root, check_processes=False
            )

        older = dest.read_bytes()
        self._append_record(source, "source-only")
        forward = plan_migration(
            self.paths, "codex1", "codex2", SESSION_A, home_root=self.root, check_processes=False
        )
        self.assertEqual(forward["status"], "FAST_FORWARD")
        self.assertEqual(forward["sync"]["relation"], "fast_forward")
        newer = plan_migration(
            self.paths, "codex2", "codex1", SESSION_A, home_root=self.root, check_processes=False
        )
        self.assertEqual(newer["status"], "DESTINATION_NEWER")

        result = apply_migration(
            self.paths, "codex1", "codex2", SESSION_A, home_root=self.root, check_processes=False
        )
        self.assertEqual(result["status"], "INTEGRITY_VERIFIED")
        self.assertEqual(result["mode"], "fast_forward")
        self.assertEqual(dest.read_bytes(), source.read_bytes())
        self.assertTrue(result["backup_references"])
        self.assertEqual(Path(result["backup_references"][0]["backup"]).read_bytes(), older)

        rolled = apply_rollback(self.paths, result["migration_id"], check_processes=False)
        self.assertEqual(rolled["status"], "ROLLED_BACK")
        self.assertEqual(dest.read_bytes(), older)
        self.assertNotEqual(source.read_bytes(), older)

        self._append_record(dest, "dest-diverged")
        conflict = plan_migration(
            self.paths, "codex1", "codex2", SESSION_A, home_root=self.root, check_processes=False
        )
        self.assertEqual(conflict["status"], "CONFLICT")
        with self.assertRaises(BlockedError):
            apply_migration(
                self.paths, "codex1", "codex2", SESSION_A, home_root=self.root, check_processes=False
            )

    def test_fast_forward_refuses_changed_destination(self) -> None:
        source = self.add_single()
        dest = self.home2 / source.relative_to(self.home1)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(source.read_bytes())
        os.chmod(dest, 0o600)
        before = dest.read_bytes()
        self._append_record(source, "ahead")
        with self.assertRaises(IntegrityError):
            apply_migration(
                self.paths,
                "codex1",
                "codex2",
                SESSION_A,
                home_root=self.root,
                check_processes=False,
                fault="dest_changed",
            )
        self.assertEqual(dest.read_bytes(), before)


class TestUnsupportedVersion(Lab):
    def test_apply_rejects_unknown_version(self) -> None:
        from unittest import mock

        self.add_single()
        fake = mock.Mock(raw="codex-cli 9.9.9", version="9.9.9", binary="codex")
        with mock.patch("codex_migrate.migration.detect_codex_version", return_value=fake):
            with self.assertRaises(UnsupportedError):
                apply_migration(
                    self.paths,
                    "codex1",
                    "codex2",
                    SESSION_A,
                    home_root=self.root,
                    check_processes=False,
                )


if __name__ == "__main__":
    unittest.main()
