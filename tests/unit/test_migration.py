import json
import os
import shlex
import subprocess
from pathlib import Path
from unittest import mock

from codex_migrate import migration, storage
from codex_migrate.compatibility import parse_version
from codex_migrate.errors import BlockedError, IntegrityError, UnsupportedError

from ..fixtures.build import SESSION_A, SESSION_PARENT
from ..support import Lab


class Planning(Lab):
    def test_unsupported_sources(self):
        cases = {
            "not replayable": {"compacted_legacy": True},
            "missing dependency": {"history_base": SESSION_PARENT},
            "circular dependency": {"history_base": SESSION_A},
            "forked_from_id": {"forked_from_id": SESSION_PARENT},
        }
        for reason, kwargs in cases.items():
            with self.subTest(reason=reason):
                self.add(**kwargs)
                plan = self.plan()
                self.assertEqual(plan["status"], "UNSUPPORTED")
                self.assertIn(reason, "; ".join(plan["reasons"]))
                with self.assertRaises(UnsupportedError):
                    self.apply()
        self.assertEqual(self.files(self.home2), [])

    def test_unsupported_version_is_reported_by_dry_run(self):
        self.add()
        for version in ("9.9.9", "0.179.0-alpha.1"):
            with mock.patch.dict(os.environ, FAKE_CODEX_VERSION=f"codex-cli {version}"):
                self.assertEqual(self.plan()["status"], "UNSUPPORTED")
                with self.assertRaisesRegex(UnsupportedError, version):
                    self.apply()

    def test_version_parsing(self):
        self.assertEqual(parse_version("codex-cli 0.179.0"), "0.179.0")
        self.assertEqual(parse_version("codex-cli 0.179.0-alpha.1 (x)"), "0.179.0-alpha.1")
        with self.assertRaises(UnsupportedError):
            parse_version("codex")

    def test_compressed_or_duplicated_destination(self):
        source = self.add()
        dest = self.mirror(source)
        compressed = dest.with_name(dest.name + ".zst")
        dest.rename(compressed)
        self.assertEqual(self.plan()["status"], "UNSUPPORTED")
        compressed.rename(dest)
        self.add(home=self.home2, stamp="2026-12-20T08-00-00")
        self.assertEqual(self.plan()["status"], "UNSUPPORTED")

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

    def test_world_writable_source(self):
        self.add().chmod(0o666)
        with self.assertRaises(BlockedError):
            self.plan()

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

    def test_archived_session_warns(self):
        path = self.add()
        archive = self.home1 / "archived_sessions"
        archive.mkdir()
        path.rename(archive / path.name)
        self.assertIn("codex unarchive", self.plan()["warnings"][0])
        result = self.apply()
        self.assertEqual(Path(result["created_files"][0]).parent.name, "archived_sessions")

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
        for kwargs in ({"account_scoped": True}, {"compacted": True}):
            with self.subTest(**kwargs):
                source = self.add(**kwargs)
                os.utime(source, (1_700_000_000, 1_700_000_000))
                before = source.read_bytes()
                result = self.apply()
                dest = Path(result["created_files"][0])
                self.assertEqual(result["status"], "INTEGRITY_VERIFIED")
                self.assertEqual((source.read_bytes(), dest.read_bytes()), (before, before))
                self.assertEqual(dest.stat().st_mtime, 1_700_000_000)
                self.assertEqual(dest.stat().st_mode & 0o777, 0o600)
                self.assertEqual(dest.stat().st_nlink, 1)
                self.assertEqual(self.files(self.home2), [dest])
                dest.unlink()

    def test_sync_states(self):
        source = self.add(compacted=True)
        dest = self.mirror(source)
        self.assertEqual(self.plan()["status"], "ALREADY_SYNCED")
        self.append(source, "ahead")
        self.assertEqual(self.plan()["status"], "FAST_FORWARD")
        self.assertEqual(self.plan("codex2", "codex1")["status"], "DESTINATION_NEWER")
        with self.assertRaises(BlockedError):
            self.apply("codex2", "codex1")
        older = dest.read_bytes()
        result = self.apply()
        self.assertEqual(result["mode"], "fast_forward")
        self.assertEqual(dest.read_bytes(), source.read_bytes())
        self.assertEqual(Path(result["backup_references"][0]["backup"]).read_bytes(), older)
        self.append(source, "left")
        self.append(dest, "right")
        self.assertEqual(self.plan()["status"], "CONFLICT")
        with self.assertRaises(BlockedError):
            self.apply()

    def test_changes_before_commit_abort(self):
        source = self.add()
        dest = self.home2 / source.relative_to(self.home1)
        with self.during_copy(lambda: self.append(source, "race")), self.assertRaises(IntegrityError):
            self.apply()
        self.assertEqual(self.files(self.home2), [])

        with self.during_copy(lambda: self.mirror(source)), self.assertRaises(BlockedError):
            self.apply()
        self.assertEqual(self.files(self.home2), [dest])

        self.append(source, "ahead")
        with self.during_copy(lambda: self.append(dest, "race")), self.assertRaises(IntegrityError):
            self.apply()
        self.assertIn(b"race", dest.read_bytes())
        for manifest in self.manifests():
            self.assertEqual(manifest["status"], "FAILED")
            self.assertEqual(manifest["created_files"] + manifest["updated_files"], [])

    def test_writer_lock_before_commit_aborts(self):
        self.add()
        with self.lock_during_copy(self.home2):
            with self.assertRaisesRegex(BlockedError, "writer lock"):
                self.apply()
        self.assertEqual(self.files(self.home2), [])

    def test_publish_never_overwrites(self):
        source = self.add()
        dest = self.home2 / source.relative_to(self.home1)

        def late_winner(staging, destination):
            destination.write_bytes(b"winner")
            storage.publish_new(staging, destination)

        with mock.patch.object(migration, "publish_new", late_winner):
            with self.assertRaises(BlockedError):
                self.apply()
        self.assertEqual(dest.read_bytes(), b"winner")
        self.assertEqual(self.manifests()[0]["created_files"], [])
        self.assertEqual(self.files(self.home2), [dest])

    def test_disk_failure_leaves_destination_clean(self):
        self.add()
        with mock.patch.object(storage.shutil, "copyfileobj", side_effect=OSError(28, "full")):
            with self.assertRaises(OSError):
                self.apply()
        self.assertEqual(self.files(self.home2), [])
        self.assertEqual(self.manifests()[0]["error"], "OSError")

    def test_stale_staging_file_is_replaced(self):
        source = self.add()
        dest = self.home2 / source.relative_to(self.home1)
        dest.with_name(f".{dest.name}.codex-migrate").write_bytes(b"crashed")
        self.apply()
        self.assertEqual(self.files(self.home2), [dest])

    def test_manifest_and_log_hold_no_conversation(self):
        self.add(title="private words")
        self.apply()
        state = self.root / "state"
        text = json.dumps(self.manifests()) + (state / "logs" / "codex-migrate.log").read_text()
        self.assertNotIn("private words", text)
        for path in state.rglob("*"):
            self.assertEqual(path.stat().st_mode & 0o077, 0, path)
