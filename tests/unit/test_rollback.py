import json
import os
from pathlib import Path
from unittest import mock

from codex_migrate import backups, migration, rollback
from codex_migrate.backups import apply_prune, list_backups, plan_prune
from codex_migrate.errors import BlockedError, IntegrityError
from codex_migrate.manifests import list_history
from codex_migrate.rollback import apply_rollback, plan_rollback

from ..fixtures.build import BRANCH, SESSION_A, SESSION_B
from ..support import Lab


class RollbackLab(Lab):
    def undo(self, migration_id: str) -> dict:
        return apply_rollback(self.paths, migration_id)

    def preview(self, migration_id: str) -> dict:
        return plan_rollback(self.paths, migration_id)

    def edit_manifest(self, migration_id: str, change) -> None:
        path = self.paths.migration_dir / f"{migration_id}.json"
        manifest = json.loads(path.read_text())
        change(manifest)
        path.write_text(json.dumps(manifest))

    def fast_forward(self) -> tuple[Path, Path, bytes, str]:
        source = self.add()
        dest = self.mirror(source)
        older = dest.read_bytes()
        self.append(source, "ahead")
        return source, dest, older, self.apply()["migration_id"]


class Rollback(RollbackLab):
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
        archived = self.home2 / "archived_sessions" / dest.name
        archived.parent.mkdir()
        dest.rename(archived)
        with self.assertRaisesRegex(BlockedError, "moved, archived, or compressed"):
            self.undo(result["migration_id"])
        self.assertTrue(archived.exists())

    def test_fast_forward_restores_content_and_drops_the_newer_index(self):
        source = self.add()
        dest = self.mirror(source)
        os.utime(dest, (1_700_000_000, 1_700_000_000))
        self.codex_databases(self.home2)
        older = dest.read_bytes()
        self.append(source, "ahead")
        newer = source.read_bytes()
        first = self.apply()["migration_id"]
        self.project(self.home2, SESSION_A, len(newer))
        self.project(self.home2, SESSION_B, 7)
        self.assertEqual(self.undo(first)["status"], "ROLLED_BACK")
        self.assertEqual((dest.read_bytes(), source.read_bytes()), (older, newer))
        self.assertEqual(self.files(self.home2), [dest])
        self.assertEqual(dest.stat().st_mtime, 1_700_000_000)
        self.assertEqual(self.projected(self.home2), {SESSION_B: 7})
        second = self.apply()["migration_id"]
        self.project(self.home2, SESSION_A, len(older))
        self.undo(second)
        self.assertEqual(self.projected(self.home2), {SESSION_A: len(older), SESSION_B: 7})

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

    def test_history_added_after_migration_is_protected(self):
        self.add()
        result = self.apply()
        base = {"thread_id": SESSION_A, "end_byte_offset": 50}
        fork = self.add(SESSION_B, home=self.home2, history_base=base)
        self.assertIn(SESSION_B, self.preview(result["migration_id"])["reasons"][0])
        fork.unlink()
        self.add(home=self.home2, history_base=base, rollout_id=BRANCH)
        self.assertIn("added after migration", self.preview(result["migration_id"])["reasons"][0])

    def test_changed_selection_is_refused(self):
        first = self.add()
        self.codex_databases(self.home2)
        self.register(self.home2, self.home2 / "sessions" / "gone" / first.name)
        migration_id = self.apply()["migration_id"]
        self.assertEqual(self.preview(migration_id)["status"], "READY")
        self.edit_manifest(
            migration_id,
            lambda item: item.update(
                pointer_changed=True, selected_rollout={"previous": "/a", "selected": "/b"}
            ),
        )
        self.assertIn("selected another rollout", self.preview(migration_id)["reasons"][0])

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

    def test_kill_after_publish_can_be_rolled_back(self):
        self.add()
        self.kill_at(migration, "fsync_directory", self.apply)
        manifest = self.manifests()[0]
        self.assertEqual(manifest["status"], "COPYING")
        self.assertEqual(self.undo(manifest["migration_id"])["files"][0]["action"], "delete")
        self.assertEqual(self.plan()["status"], "READY")

    def test_kill_before_publish_leaves_nothing_to_undo(self):
        source = self.add()
        dest = self.mirror(source)
        older = dest.read_bytes()
        self.append(source, "ahead")
        self.kill_at(migration.os, "replace", self.apply, when=lambda _, target: target == dest)
        action = self.undo(self.manifests()[0]["migration_id"])["files"][0]["action"]
        self.assertEqual((action, dest.read_bytes()), ("already_restored", older))

    def test_kill_during_rollback_can_be_repeated(self):
        steps = (
            (rollback, "drop_stale_history", 1),
            (rollback, "drop_stale_history", 2),
            (rollback, "fsync_directory", 1),
            (rollback, "save_manifest", 1),
            (rollback.os, "replace", 1),
        )
        for module, name, occurrence in steps:
            with self.subTest(name=name, occurrence=occurrence):
                _, dest, older, _ = self.fast_forward()
                migration_id = self.manifests()[-1]["migration_id"]
                for item in self.manifests():
                    if item["status"] == "INTEGRITY_VERIFIED":
                        migration_id = item["migration_id"]
                self.kill_at(module, name, lambda: self.undo(migration_id), occurrence)
                self.assertEqual(self.undo(migration_id)["status"], "ROLLED_BACK")
                self.assertEqual(dest.read_bytes(), older)

    def test_failed_migration_has_nothing_to_undo(self):
        self.add()
        with mock.patch.object(migration, "staged_rollout", side_effect=OSError):
            with self.assertRaises(OSError):
                self.apply()
        with self.assertRaisesRegex(BlockedError, "changed no destination files"):
            self.undo(self.manifests()[0]["migration_id"])

    def test_open_session_blocks(self):
        self.add()
        migration_id = self.apply()["migration_id"]
        with self.writer_lock(self.home2):
            self.assertIn("open in Codex", self.preview(migration_id)["reasons"][0])
            with self.assertRaisesRegex(BlockedError, "open in Codex"):
                self.undo(migration_id)

    def test_writing_process_blocks(self):
        _, dest, _, migration_id = self.fast_forward()
        with self.codex_process(FAKE_ROLLOUT=str(dest)) as process:
            self.assertIn(str(process.pid), self.preview(migration_id)["reasons"][0])

    def test_damaged_restore_is_reported(self):
        _, dest, _, migration_id = self.fast_forward()
        original = rollback.os.replace

        def damage(origin, target):
            original(origin, target)
            if target == dest:
                dest.write_bytes(b"damaged")

        with mock.patch.object(rollback.os, "replace", damage):
            with self.assertRaisesRegex(IntegrityError, "does not match"):
                self.undo(migration_id)
        self.assertEqual(self.manifests()[0]["status"], "INTEGRITY_VERIFIED")

    def test_log_records_each_step(self):
        *_, migration_id = self.fast_forward()
        self.undo(migration_id)
        with mock.patch.object(migration, "_transfer", side_effect=OSError):
            with self.assertRaises(OSError):
                self.apply()
        log = (self.paths.log_dir / "codex-migrate.log").read_text()
        steps = [line.split(" ", 3)[3].split()[0] for line in log.splitlines()]
        self.assertEqual(steps, ["started", "verified", "rolled", "started", "failed"])

    def test_manifest_paths_are_confined(self):
        _, dest, _, migration_id = self.fast_forward()
        victim = self.root / dest.name
        victim.write_bytes(dest.read_bytes())

        def redirect_backup(item):
            item["backup_references"] = [{"source": str(dest), "backup": str(victim)}]

        def redirect_destination(item):
            item["updated_files"] = [str(victim)]
            item["rollouts"][0]["destination"] = str(victim)

        def redirect_previous(item):
            item["rollouts"][0].update(destination=str(dest), previous_path=str(victim))
            item["updated_files"] = [str(dest)]

        for change in (redirect_backup, redirect_destination, redirect_previous):
            self.edit_manifest(migration_id, change)
            with self.subTest(change=change.__name__):
                with self.assertRaisesRegex(BlockedError, "escapes"):
                    self.undo(migration_id)
        self.edit_manifest(migration_id, lambda item: item.update(updated_files=["/etc/passwd"]))
        self.assertIn("did not plan", self.preview(migration_id)["reasons"][0])
        self.assertTrue(victim.exists())

    def test_invalid_ids_and_manifests(self):
        self.add()
        migration_id = self.apply()["migration_id"]
        for value in ("../../etc/passwd", "", migration_id + "x"):
            with self.subTest(value=value), self.assertRaisesRegex(IntegrityError, "invalid"):
                self.preview(value)
        path = self.paths.migration_dir / f"{migration_id}.json"
        valid = json.loads(path.read_text())
        damaged = [valid | change for change in (
            {"schema": 3}, {"rollouts": [{}]}, {"rollouts": [valid["rollouts"][0] | {"action": "x"}]},
            {"backup_references": [{"source": 1, "backup": "/a"}]}, {"session_uuid": "x"}, {"created_files": None},
            {"pointer_changed": "no"}, {"destination_home": 1}, {"selected_rollout": {}},
        )]
        contents = ["{", "[]", "{}", json.dumps({"migration_id": migration_id})]
        for content in contents + [json.dumps(item) for item in damaged]:
            path.write_text(content)
            with self.subTest(content=content), self.assertRaisesRegex(IntegrityError, "corrupted"):
                self.preview(migration_id)
        path.write_text("{")
        self.assertEqual(
            list_history(self.paths), [{"migration_id": migration_id, "status": "UNREADABLE"}]
        )


class EarlierManifests(RollbackLab):
    def downgrade(self, migration_id: str, *dropped: str) -> None:
        def change(item):
            rollout = item["rollouts"][0]
            item["previous_destination_sha256"] = rollout["previous_sha256"]
            item["rollouts"] = [{key: rollout[key] for key in ("source", "destination", "sha256")}]
            for key in ("schema", "selected_rollout", "pointer_changed", *dropped):
                del item[key]

        self.edit_manifest(migration_id, change)

    def test_copy_from_first_release(self):
        self.add()
        migration_id = self.apply()["migration_id"]
        self.downgrade(migration_id, "mode", "updated_files")
        self.edit_manifest(migration_id, lambda item: item.pop("previous_destination_sha256"))
        result = self.undo(migration_id)
        self.assertEqual((result["status"], result["mode"]), ("ROLLED_BACK", "copy"))
        self.assertEqual(self.files(self.home2), [])

    def test_fast_forward_from_previous_release(self):
        source, dest, older, migration_id = self.fast_forward()
        self.codex_databases(self.home2)
        self.project(self.home2, SESSION_A, source.stat().st_size)
        self.downgrade(migration_id)
        copied = {"source": str(source), "backup": str(source)}
        missing = {"source": str(dest), "backup": str(self.root / "missing")}
        self.edit_manifest(
            migration_id,
            lambda item: item.update(
                backup_references=[copied, *item["backup_references"], copied, missing]
            ),
        )
        self.assertEqual(self.undo(migration_id)["status"], "ROLLED_BACK")
        self.assertEqual(dest.read_bytes(), older)
        self.assertEqual(self.projected(self.home2), {})


class Retention(RollbackLab):
    def test_prune_removes_only_old_finished_backups(self):
        _, _, older, migration_id = self.fast_forward()
        report = list_backups(self.paths)
        self.assertEqual(report["total_size"], len(older))
        self.assertEqual(report["backups"][0]["status"], "INTEGRITY_VERIFIED")
        self.assertEqual(apply_prune(self.paths, 1)["remove"], [])
        stranger = self.paths.backup_dir / "notes"
        stranger.mkdir()
        unknown = self.paths.backup_dir / "20200101T000000Z-00000000"
        unknown.mkdir()
        listed = [item["migration_id"] for item in list_backups(self.paths)["backups"]]
        self.assertEqual(listed, [unknown.name, migration_id])
        long_ago = backups.datetime(2000, 1, 1, tzinfo=backups.timezone.utc)
        with mock.patch.object(backups, "_created", return_value=long_ago):
            self.edit_manifest(migration_id, lambda item: item.update(status="FAILED"))
            self.assertEqual(plan_prune(self.paths, 1)["remove"], [])
            self.edit_manifest(migration_id, lambda item: item.update(status="INTEGRITY_VERIFIED"))
            self.assertEqual(plan_prune(self.paths, 1)["freed_size"], len(older))
            self.assertTrue((self.paths.backup_dir / migration_id).exists())
            apply_prune(self.paths, 1)
        self.assertEqual(sorted(self.paths.backup_dir.iterdir()), [unknown, stranger])
        self.assertIn("backup is missing", self.preview(migration_id)["reasons"][0])

    def test_report_without_state(self):
        self.assertEqual(list_backups(self.paths), {"backups": [], "total_size": 0})
