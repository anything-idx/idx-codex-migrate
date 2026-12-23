import json
import os
import shlex
import subprocess
from pathlib import Path
from unittest import mock

from codex_migrate import codex_state, migration, storage
from codex_migrate.compatibility import parse_version, session_version_issue
from codex_migrate.errors import BlockedError, IntegrityError, MigrateError, UnsupportedError
from codex_migrate.errors import UsageError

from ..fixtures.build import SESSION_A
from ..support import Lab, compress


class Planning(Lab):
    def test_unsupported_version_is_reported_by_dry_run(self):
        self.add()
        for version in ("9.9.9", "0.179.0-alpha.1", "0.180.0-rc.1", "0.180.1"):
            with mock.patch.dict(os.environ, FAKE_CODEX_VERSION=f"codex-cli {version}"):
                self.assertEqual(self.plan()["status"], "UNSUPPORTED")
                with self.assertRaisesRegex(UnsupportedError, version):
                    self.apply()

    def test_codex_180_accepts_its_own_sessions(self):
        self.add(cli_version="0.180.0")
        with mock.patch.dict(os.environ, FAKE_CODEX_VERSION="codex-cli 0.180.0"):
            self.assertEqual(self.plan()["status"], "READY")

    def test_session_from_newer_codex_is_unsupported(self):
        self.add(cli_version="0.180.0")
        plan = self.plan()
        self.assertEqual(plan["status"], "UNSUPPORTED")
        self.assertIn("0.180.0", plan["reasons"][0])
        for created in ("0.179.0", "0.99.9", "0.179.0-alpha.3", "", None, "dev"):
            with self.subTest(created=created):
                self.assertIsNone(session_version_issue(created, "0.179.0"))

    def test_failing_codex_is_unsupported(self):
        self.add()
        for script in ("#!/bin/sh\necho codex-cli 0.179.0\nexit 1\n", "#!/bin/sh\n"):
            self.codex.write_text(script)
            with self.subTest(script=script), self.assertRaisesRegex(UnsupportedError, "failed"):
                self.plan()

    def test_unknown_session_leaves_no_trace(self):
        with self.assertRaisesRegex(UsageError, "not found"):
            self.apply()
        self.assertFalse((self.home1 / "thread-writer-locks").exists())
        self.assertFalse((self.root / "state").exists())

    def test_version_parsing(self):
        self.assertEqual(parse_version("codex-cli 0.179.0"), "0.179.0")
        self.assertEqual(parse_version("codex-cli 0.179.0-alpha.1 (x)"), "0.179.0-alpha.1")
        with self.assertRaises(UnsupportedError):
            parse_version("codex")

    def test_symlinked_destination_is_refused(self):
        source = self.add()
        outside = self.root / "outside"
        self.home2.joinpath("sessions").rename(outside)
        self.home2.joinpath("sessions").symlink_to(outside)
        self.assertEqual(self.plan()["status"], "BLOCKED")
        with self.assertRaises(BlockedError):
            self.apply()
        self.assertFalse((outside / source.relative_to(self.home1 / "sessions")).exists())

    def test_dangling_symlink_at_destination_is_refused(self):
        source = self.add()
        (self.home2 / source.relative_to(self.home1)).symlink_to(self.root / "nowhere")
        self.assertEqual(self.plan()["status"], "BLOCKED")

    def test_world_writable_files_are_refused(self):
        source = self.add()
        dest = self.mirror(source)
        for path in (source, dest):
            path.chmod(0o666)
            with self.subTest(path=path), self.assertRaises(BlockedError):
                self.plan()
            path.chmod(0o600)

    def test_same_home_is_refused(self):
        self.add()
        with self.assertRaises(BlockedError):
            self.plan(dest="codex1")

    def test_resume_command_is_shell_safe(self):
        self.workspace = self.root / "a b; touch pwned"
        self.add()
        command = self.plan()["resume_command"]
        self.assertEqual(shlex.split(command)[:2], ["cd", str(self.workspace)])
        self.assertIn(f"codex resume {SESSION_A}", command)

    def test_shared_codex_database_is_unsupported(self):
        self.add()
        for home in (self.home1, self.home2):
            (home / "config.toml").write_text('model = "x"\nsqlite_home = "../shared"\n[a]\n')
        self.assertIn("share one Codex database", "; ".join(self.plan()["reasons"]))

    def test_unfinished_turn_and_damaged_records_warn(self):
        path = self.add(turn_end=None)
        with path.open("ab") as handle:
            handle.write(b'{"cut')
        plan = self.plan()
        self.assertEqual(plan["status"], "READY")
        self.assertIn("interrupted", plan["warnings"][0])
        self.assertIn("1 unreadable", plan["warnings"][1])
        self.apply()
        self.assertEqual(self.files(self.home2)[0].read_bytes(), path.read_bytes())

    def test_workspace_report(self):
        def git(*args):
            subprocess.run(
                ["git", "-c", "user.name=lab", "-c", "user.email=lab@example.invalid", *args],
                cwd=self.workspace,
                check=True,
                capture_output=True,
            )

        git("init")
        git("commit", "--allow-empty", "-m", "init")
        self.add()
        self.assertIs(self.plan()["workspace"]["dirty"], False)
        (self.workspace / "dirty.txt").write_text("change\n")
        self.assertIs(self.plan()["workspace"]["dirty"], True)
        (self.workspace / ".git" / "index").write_bytes(b"broken")
        self.assertIsNone(self.plan()["workspace"]["dirty"])


class Applying(Lab):
    def test_copy_preserves_bytes_mtime_and_source(self):
        for kwargs in ({"account_scoped": True}, {"compacted": True}, {"compacted_legacy": True}):
            with self.subTest(**kwargs):
                source = self.add(**kwargs)
                os.utime(source, (1_700_000_000, 1_700_000_000))
                before = self.snapshot(self.home1)
                result = self.apply()
                dest = Path(result["created_files"][0])
                self.assertEqual(result["status"], "INTEGRITY_VERIFIED")
                self.assertEqual(dest.read_bytes(), source.read_bytes())
                after = self.snapshot(self.home1)
                after.pop("thread-writer-locks/.coordination.lock")
                before.pop("thread-writer-locks/.coordination.lock", None)
                self.assertEqual(before, after)
                self.assertEqual(dest.stat().st_mtime, 1_700_000_000)
                self.assertEqual(dest.stat().st_mode & 0o777, 0o600)
                self.assertEqual(dest.stat().st_nlink, 1)
                self.assertEqual(self.files(self.home2), [dest])
                dest.unlink()

    def test_changes_during_copy_abort(self):
        source = self.add()
        dest = self.mirror(source)
        self.append(source, "ahead")
        with (
            self.during_publish(lambda: self.append(dest, "race")),
            self.assertRaisesRegex(IntegrityError, "changed during migration"),
        ):
            self.apply()
        self.assertIn(b"race", dest.read_bytes())
        manifest = self.manifests()[0]
        self.assertEqual(manifest["status"], "FAILED")
        self.assertEqual(manifest["created_files"] + manifest["updated_files"], [])

    def test_source_that_changes_after_planning_aborts(self):
        source = self.add()
        original = migration._transfer

        def transfer(*args):
            self.append(source, "race")
            original(*args)

        with mock.patch.object(migration, "_transfer", transfer):
            with self.assertRaisesRegex(IntegrityError, "SHA256 mismatch"):
                self.apply()
        self.assertEqual(self.files(self.home2), [])

    def test_damaged_write_is_detected_before_publishing(self):
        self.add()
        original = storage._write_plain

        def damaged(source, staging, expected):
            original(source, staging, expected)
            staging.write_bytes(b"damaged")

        with mock.patch.object(storage, "_write_plain", damaged):
            with self.assertRaisesRegex(IntegrityError, "SHA256 mismatch"):
                self.apply()
        self.assertEqual(self.files(self.home2), [])

    def test_publish_never_overwrites(self):
        source = self.add()
        dest = self.home2 / source.relative_to(self.home1)
        with (
            self.during_publish(lambda: dest.write_bytes(b"winner")),
            self.assertRaisesRegex(BlockedError, "already exists"),
        ):
            self.apply()
        self.assertEqual(dest.read_bytes(), b"winner")
        self.assertEqual(self.manifests()[0]["created_files"], [])
        self.assertEqual(self.files(self.home2), [dest])

    def test_disk_failure_leaves_destination_clean(self):
        source = self.add()
        with mock.patch.object(storage.os, "fsync", side_effect=OSError(28, "full")):
            with self.assertRaises(OSError):
                self.apply()
        self.assertEqual(self.files(self.home2), [])
        dest = self.mirror(source)
        before = dest.read_bytes()
        self.append(source, "ahead")
        with mock.patch.object(storage, "_write_plain", side_effect=OSError(28, "full")):
            with self.assertRaises(OSError):
                self.apply()
        self.assertEqual(dest.read_bytes(), before)
        self.assertEqual(self.files(self.home2), [dest])
        self.assertEqual(self.manifests()[-1]["error"], "OSError")

    def test_stale_staging_file_is_replaced(self):
        source = self.add()
        dest = self.home2 / source.relative_to(self.home1)
        dest.with_name(f".{dest.name}.codex-migrate").write_bytes(b"crashed")
        self.apply()
        self.assertEqual(self.files(self.home2), [dest])

    def test_locked_database_fails_without_losing_history(self):
        source = self.add()
        dest = self.mirror(source)
        self.codex_databases(self.home2)
        self.settings(dest)
        self.append(source, "ahead")
        self.project(self.home2, SESSION_A, dest.stat().st_size)
        before = dest.read_bytes()
        holder = codex_state.sqlite3.connect(self.home2 / codex_state.HISTORY_DB)
        self.addCleanup(holder.close)
        holder.execute("BEGIN IMMEDIATE")
        with mock.patch.object(codex_state, "BUSY_TIMEOUT_SECONDS", 0.1):
            with self.assertRaisesRegex(MigrateError, "locked"):
                self.apply()
        self.assertEqual(dest.read_bytes(), before)
        holder.rollback()
        self.assertEqual(self.apply()["status"], "INTEGRITY_VERIFIED")

    def test_manifest_and_log_hold_no_conversation(self):
        self.add(title="private words")
        self.apply()
        state = self.root / "state"
        text = json.dumps(self.manifests()) + (state / "logs" / "codex-migrate.log").read_text()
        self.assertNotIn("private words", text)
        for path in state.rglob("*"):
            self.assertEqual(path.stat().st_mode & 0o077, 0, path)


class CrashRecovery(Lab):
    def test_kill_at_every_step_then_retry(self):
        steps = [
            (migration, "save_manifest", occurrence) for occurrence in (1, 2, 3)
        ] + [
            (migration, "copy_private", 1),
            (migration, "staged_rollout", 1),
            (migration, "drop_stale_history", 1),
            (migration, "drop_stale_history", 2),
            (migration.os, "replace", 1),
            (migration, "_verify_files", 1),
        ]
        for module, name, occurrence in steps:
            with self.subTest(name=name, occurrence=occurrence):
                source = self.add()
                dest = self.mirror(source)
                self.settings(dest)
                older = dest.read_bytes()
                self.append(source, "ahead")
                self.kill_at(module, name, self.apply, occurrence)
                self.assertIn(dest.read_bytes(), (older, source.read_bytes()))
                self.assertIn(self.apply()["status"], ("INTEGRITY_VERIFIED", "ALREADY_SYNCED"))
                self.assertEqual(dest.read_bytes(), source.read_bytes())
                self.assertEqual(self.files(self.home2), [dest])

    def test_kill_between_publish_and_archive_removal(self):
        source = self.add()
        packed = compress(self.mirror(source))
        self.append(source, "ahead")
        self.kill_at(Path, "unlink", self.apply, when=lambda path, **_: path == packed)
        self.assertEqual(len(self.files(self.home2)), 2)
        self.assertEqual(self.apply()["status"], "ALREADY_SYNCED")
        plain = packed.with_suffix("")
        self.assertEqual(plain.read_bytes(), source.read_bytes())
