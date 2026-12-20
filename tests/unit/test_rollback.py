import json
import os
import signal
from pathlib import Path
from unittest import mock

from codex_migrate import migration, rollback
from codex_migrate.errors import BlockedError, IntegrityError
from codex_migrate.manifests import list_history
from codex_migrate.rollback import apply_rollback, plan_rollback

from ..support import Lab


class Rollback(Lab):
    def undo(self, migration_id: str) -> dict:
        return apply_rollback(self.paths, migration_id, check_processes=False)

    def preview(self, migration_id: str) -> dict:
        return plan_rollback(self.paths, migration_id, check_processes=False)

    def edit_manifest(self, migration_id: str, **changes) -> None:
        path = self.paths.migration_dir / f"{migration_id}.json"
        path.write_text(json.dumps(json.loads(path.read_text()) | changes))

    def fast_forward(self) -> tuple[Path, Path, bytes, str]:
        source = self.add()
        dest = self.mirror(source)
        older = dest.read_bytes()
        self.append(source, "ahead")
        return source, dest, older, self.apply()["migration_id"]

    def test_copy_is_removed_once(self):
        source = self.add()
        before = source.read_bytes()
        migration_id = self.apply()["migration_id"]
        self.assertEqual(self.undo(migration_id)["status"], "ROLLED_BACK")
        self.assertEqual(self.files(self.home2), [])
        self.assertEqual(source.read_bytes(), before)
        with self.assertRaisesRegex(BlockedError, "already rolled back"):
            self.undo(migration_id)

    def test_changed_copy_is_kept(self):
        self.add()
        result = self.apply()
        self.append(Path(result["created_files"][0]), "resumed")
        self.assertEqual(self.preview(result["migration_id"])["status"], "BLOCKED")

    def test_moved_copy_is_reported(self):
        self.add()
        result = self.apply()
        dest = Path(result["created_files"][0])
        archive = self.home2 / "archived_sessions"
        archive.mkdir()
        for target in (archive / dest.name, dest.with_name(dest.name + ".zst")):
            with self.subTest(target=target.name):
                dest.rename(target)
                with self.assertRaisesRegex(BlockedError, "moved, archived, or compressed"):
                    self.undo(result["migration_id"])
                target.rename(dest)

    def test_fast_forward_restores_backup(self):
        source, dest, older, migration_id = self.fast_forward()
        newer = source.read_bytes()
        self.assertEqual(self.undo(migration_id)["status"], "ROLLED_BACK")
        self.assertEqual((dest.read_bytes(), source.read_bytes()), (older, newer))
        self.assertEqual(self.files(self.home2), [dest])

    def test_fast_forward_problems_are_refused(self):
        _, dest, _, migration_id = self.fast_forward()
        synced = dest.read_bytes()
        backup = Path(self.manifests()[0]["backup_references"][0]["backup"])
        backup.write_bytes(b"tampered")
        self.assertIn("hash mismatch", self.preview(migration_id)["reasons"][0])
        backup.unlink()
        self.assertIn("backup is missing", self.preview(migration_id)["reasons"][0])
        self.assertEqual(dest.read_bytes(), synced)
        dest.unlink()
        self.assertIn("rollout is missing", self.preview(migration_id)["reasons"][0])

    def test_interrupt_after_publish_can_be_rolled_back(self):
        self.add()
        with mock.patch.object(migration, "fsync_directory", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.apply()
        manifest = self.manifests()[0]
        self.assertEqual((manifest["status"], manifest["error"]), ("FAILED", "KeyboardInterrupt"))
        self.assertEqual(len(self.files(self.home2)), 1)
        self.undo(manifest["migration_id"])
        self.assertEqual(self.files(self.home2), [])

    def test_interrupt_before_replace_keeps_previous_bytes(self):
        source = self.add()
        dest = self.mirror(source)
        older = dest.read_bytes()
        self.append(source, "ahead")
        replace = migration.os.replace

        def interrupted(origin, target):
            if Path(target) == dest:
                raise KeyboardInterrupt
            replace(origin, target)

        with mock.patch.object(migration.os, "replace", interrupted):
            with self.assertRaises(KeyboardInterrupt):
                self.apply()
        migration_id = self.manifests()[0]["migration_id"]
        self.assertEqual(self.undo(migration_id)["files"][0]["action"], "already_restored")
        self.assertEqual(dest.read_bytes(), older)

    def kill_during_apply(self, name: str) -> dict:
        child = os.fork()
        if child == 0:
            try:
                with mock.patch.object(
                    migration, name, side_effect=lambda *_: os.kill(os.getpid(), signal.SIGKILL)
                ):
                    self.apply()
            finally:
                os._exit(1)
        _, status = os.waitpid(child, 0)
        self.assertEqual(os.WTERMSIG(status), signal.SIGKILL)
        return self.manifests()[-1]

    def test_kill_after_publish_can_be_rolled_back(self):
        self.add()
        manifest = self.kill_during_apply("fsync_directory")
        self.assertEqual(manifest["status"], "COPYING")
        self.assertEqual(self.undo(manifest["migration_id"])["files"][0]["action"], "delete")
        self.assertEqual(self.plan()["status"], "READY")

    def test_kill_before_publish_allows_retry(self):
        source = self.add()
        dest = self.home2 / source.relative_to(self.home1)
        manifest = self.kill_during_apply("publish_new")
        self.assertFalse(dest.exists())
        self.assertEqual(self.undo(manifest["migration_id"])["files"][0]["action"], "already_absent")
        self.assertEqual(self.apply()["status"], "INTEGRITY_VERIFIED")
        self.assertEqual(self.files(self.home2), [dest])

    def test_interrupted_rollback_can_be_repeated(self):
        self.add()
        migration_id = self.apply()["migration_id"]
        with mock.patch.object(rollback, "save_manifest", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.undo(migration_id)
        self.assertEqual(self.undo(migration_id)["files"][0]["action"], "already_absent")

    def test_failed_migration_has_nothing_to_undo(self):
        self.add()
        with mock.patch.object(migration, "staged_copy", side_effect=OSError):
            with self.assertRaises(OSError):
                self.apply()
        with self.assertRaisesRegex(BlockedError, "changed no destination files"):
            self.undo(self.manifests()[0]["migration_id"])

    def test_writer_lock_blocks(self):
        self.add()
        migration_id = self.apply()["migration_id"]
        with self.writer_lock(self.home2), self.assertRaises(BlockedError):
            self.undo(migration_id)

    def test_writer_lock_before_restore_aborts(self):
        source, dest, _, migration_id = self.fast_forward()
        with self.lock_during_copy(self.home2), self.assertRaisesRegex(BlockedError, "writer lock"):
            self.undo(migration_id)
        self.assertEqual(dest.read_bytes(), source.read_bytes())

    def test_manifest_paths_are_confined(self):
        _, dest, _, migration_id = self.fast_forward()
        victim = self.root / "victim.jsonl"
        victim.write_bytes(dest.read_bytes())
        reference = {"source": str(dest), "backup": str(victim)}
        self.edit_manifest(migration_id, backup_references=[reference])
        with self.assertRaisesRegex(BlockedError, "escapes"):
            self.undo(migration_id)
        self.edit_manifest(migration_id, updated_files=[str(victim)])
        with self.assertRaisesRegex(BlockedError, "escapes"):
            self.undo(migration_id)
        self.assertTrue(victim.exists())

    def test_manifest_from_first_release_is_accepted(self):
        self.add()
        migration_id = self.apply()["migration_id"]
        path = self.paths.migration_dir / f"{migration_id}.json"
        manifest = json.loads(path.read_text())
        for key in ("mode", "updated_files", "previous_destination_sha256"):
            del manifest[key]
        path.write_text(json.dumps(manifest))
        self.assertEqual(self.undo(migration_id)["status"], "ROLLED_BACK")

    def test_invalid_ids_and_manifests(self):
        self.add()
        migration_id = self.apply()["migration_id"]
        for value in ("../../etc/passwd", "", migration_id + "x"):
            with self.subTest(value=value), self.assertRaisesRegex(IntegrityError, "invalid"):
                self.preview(value)
        path = self.paths.migration_dir / f"{migration_id}.json"
        for content in ("{", "[]", "{}", json.dumps({"migration_id": migration_id})):
            path.write_text(content)
            with self.subTest(content=content), self.assertRaisesRegex(IntegrityError, "corrupted"):
                self.preview(migration_id)
        path.write_text("{")
        self.assertEqual(
            list_history(self.paths), [{"migration_id": migration_id, "status": "UNREADABLE"}]
        )
