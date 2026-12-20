import fcntl
import os
from unittest import mock

from codex_migrate import locking
from codex_migrate.errors import BlockedError
from codex_migrate.locking import migration_lock, processes_writing, writer_lease

from ..fixtures.build import SESSION_A, SESSION_B
from ..support import Lab


class WriterLease(Lab):
    def lock_file(self, home):
        return home / "thread-writer-locks" / f"{SESSION_A}.lock"

    def test_lease_excludes_codex_and_removes_its_file(self):
        with writer_lease(self.home1, SESSION_A):
            with self.lock_file(self.home1).open("r+") as codex:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(codex, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertTrue(locking.writer_lock_held(self.home1, SESSION_A))
        self.assertFalse(self.lock_file(self.home1).exists())
        self.assertFalse(locking.writer_lock_held(self.home1, SESSION_A))

    def test_lease_is_refused_while_codex_holds_the_session(self):
        with self.writer_lock(self.home1), self.assertRaisesRegex(BlockedError, "open in Codex"):
            with writer_lease(self.home1, SESSION_A):
                self.fail("lease was granted")
        self.assertTrue(self.lock_file(self.home1).exists())

    def test_lease_waits_for_coordination_and_gives_up(self):
        directory = self.home1 / "thread-writer-locks"
        directory.mkdir()
        with (
            (directory / ".coordination.lock").open("a+") as codex,
            mock.patch.object(locking, "COORDINATION_TIMEOUT_SECONDS", 0.1),
        ):
            fcntl.flock(codex, fcntl.LOCK_EX)
            with self.assertRaisesRegex(BlockedError, "coordination"):
                with writer_lease(self.home1, SESSION_A):
                    self.fail("lease was granted")

    def test_busy_coordination_keeps_the_lock_file(self):
        with writer_lease(self.home1, SESSION_A):
            codex = (self.home1 / "thread-writer-locks" / ".coordination.lock").open("r+")
            self.addCleanup(codex.close)
            fcntl.flock(codex, fcntl.LOCK_SH)
        self.assertTrue(self.lock_file(self.home1).exists())
        self.assertFalse(locking.writer_lock_held(self.home1, SESSION_A))

    def test_symlinked_lock_file_is_refused(self):
        victim = self.root / "victim"
        self.lock_file(self.home1).parent.mkdir()
        self.lock_file(self.home1).symlink_to(victim)
        with self.assertRaises(OSError):
            with writer_lease(self.home1, SESSION_A):
                self.fail("lease was granted")
        self.assertFalse(victim.exists())


class Blocking(Lab):
    def test_open_session_blocks_on_both_sides(self):
        self.add()
        for home in (self.home1, self.home2):
            with self.subTest(home=home.name), self.writer_lock(home):
                plan = self.plan()
                self.assertEqual(plan["status"], "BLOCKED")
                self.assertIn(f"profile {home.name};", plan["reasons"][0])
                with self.assertRaisesRegex(BlockedError, "open in Codex"):
                    self.apply()
        self.assertEqual(self.files(self.home2), [])

    def test_other_open_sessions_do_not_block(self):
        self.add()
        with self.writer_lock(self.home1, SESSION_B), self.writer_lock(self.home2, SESSION_B):
            self.assertEqual(self.plan()["status"], "READY")
            self.assertEqual(self.apply()["status"], "INTEGRITY_VERIFIED")

    def test_idle_codex_process_does_not_block(self):
        self.add()
        for args in (("resume",), ("app-server",)):
            with self.subTest(args=args), self.codex_process(*args, CODEX_HOME=str(self.home2)):
                self.assertEqual(self.plan()["status"], "READY")

    def test_stale_lock_file_is_ignored(self):
        self.add()
        with self.writer_lock(self.home1):
            pass
        self.assertEqual(self.plan()["status"], "READY")
        self.assertEqual(self.apply()["status"], "INTEGRITY_VERIFIED")

    def test_process_writing_a_rollout_blocks_both_sides(self):
        source = self.add()
        rollouts = [source, self.mirror(source)]
        for target in rollouts:
            environ = {"FAKE_ROLLOUT": str(target)}
            with self.subTest(target=target), self.codex_process(**environ) as process:
                self.assertEqual(processes_writing(rollouts), [process.pid])
                plan = self.plan()
                self.assertEqual(plan["status"], "BLOCKED")
                self.assertIn(str(process.pid), plan["reasons"][0])

    def test_reader_is_not_a_writer(self):
        source = self.add()
        with self.codex_process(FAKE_ROLLOUT_READ=str(source)):
            self.assertEqual(processes_writing([source]), [])

    def test_process_that_exits_during_the_check_is_skipped(self):
        source = self.add()
        with self.codex_process(FAKE_ROLLOUT=str(source)):
            with mock.patch.object(locking.os, "readlink", side_effect=FileNotFoundError):
                self.assertEqual(processes_writing([source]), [])

    def test_migration_lock_is_exclusive_and_leaves_no_manifest(self):
        self.add()
        with migration_lock(self.paths), self.assertRaisesRegex(BlockedError, "migration lock"):
            self.apply()
        self.assertEqual(self.manifests(), [])
        self.assertEqual(self.apply()["status"], "INTEGRITY_VERIFIED")

    def test_dry_run_changes_nothing(self):
        source = self.add()
        self.mirror(source)
        self.append(source, "ahead")
        for home in (self.home1, self.home2):
            self.codex_databases(home)
        homes = (self.home1, self.home2)
        before = [sorted(home.rglob("*")) + [self.snapshot(home)] for home in homes]
        self.assertEqual(self.plan()["status"], "FAST_FORWARD")
        after = [sorted(home.rglob("*")) + [self.snapshot(home)] for home in homes]
        self.assertEqual(before, after)
        self.assertFalse((self.root / "state").exists())
