import os
from unittest import mock

from codex_migrate import locking
from codex_migrate.errors import BlockedError
from codex_migrate.locking import MigrationLock, classify_process, looks_like_codex

from ..fixtures.build import SESSION_A, SESSION_B
from ..support import Lab


class ProcessMatching(Lab):
    def test_looks_like_codex(self):
        accepted = (
            ["codex", "--version"],
            ["/root/.codex/bin/codex", "resume", SESSION_A],
            ["node", "/usr/bin/codex"],
            ["/bin/sh", "/opt/bin/codex"],
        )
        rejected = (
            [],
            ["python3", "/opt/codex-migrate/codex-migrate", "codex1", "codex", SESSION_A],
            ["/usr/local/bin/codex-migrate", "codex1", "codex"],
            ["vim", "codex"],
        )
        for argv in accepted:
            with self.subTest(argv=argv):
                self.assertTrue(looks_like_codex(argv))
        for argv in rejected:
            with self.subTest(argv=argv):
                self.assertFalse(looks_like_codex(argv))

    def test_classification_uses_arguments_not_prompt_text(self):
        cases = {
            ("codex",): "tui",
            ("codex", "resume", SESSION_A): "tui",
            ("codex", "exec", "fix the app-server daemon now"): "tui",
            ("codex", "exec", "app-server"): "tui",
            ("codex", "explain --version please"): "tui",
            ("codex", "exec", "explain", "--version"): "tui",
            ("codex", "--version"): "probe",
            ("codex", "app-server", "--listen", "unix://"): "app-server",
            ("codex", "-c", "model=x", "app-server"): "app-server",
            ("node", "/usr/bin/codex", "app-server"): "app-server",
            ("codex", "app-server", "daemon", "pid-update-loop"): "daemon-helper",
            ("/x/codex-code-mode-host",): "helper",
        }
        for argv, kind in cases.items():
            with self.subTest(argv=argv):
                self.assertEqual(classify_process(list(argv)), kind)


class Conflicts(Lab):
    def test_prompt_mentioning_app_server_blocks(self):
        self.add()
        with self.codex_process("exec", "fix app-server crash", CODEX_HOME=str(self.home2)):
            plan = self.plan(check_processes=True)
        self.assertEqual(plan["status"], "BLOCKED")
        self.assertIn("interactive Codex process", plan["reasons"][0])

    def test_idle_app_server_is_allowed(self):
        self.add()
        with self.codex_process("app-server", "--listen", "unix://", CODEX_HOME=str(self.home2)):
            self.assertEqual(self.plan(check_processes=True)["status"], "READY")

    def test_app_server_writing_rollout_blocks_both_sides(self):
        source = self.add()
        self.mirror(source)
        for home in (self.home1, self.home2):
            target = home / source.relative_to(self.home1)
            env = {"CODEX_HOME": str(home), "FAKE_ROLLOUT": str(target)}
            with self.subTest(home=home.name), self.codex_process("app-server", **env):
                self.assertEqual(self.plan(check_processes=True)["status"], "BLOCKED")

    def test_default_home_is_resolved_from_environment(self):
        home = self.root / "operator" / ".codex"
        home.mkdir(parents=True)
        with self.codex_process(HOME=str(home.parent), CODEX_HOME="") as process:
            found = locking.codex_processes_for_home(str(home))
        self.assertEqual(found, [{"pid": process.pid, "kind": "tui"}])

    def test_exited_process_is_not_a_conflict(self):
        with self.codex_process(CODEX_HOME=str(self.home2)) as process:
            pass
        self.assertEqual(locking._rollout_writes(process.pid), [])

    def test_unreadable_process_is_a_conflict(self):
        process = [{"pid": 1, "kind": "app-server"}]
        with (
            mock.patch.object(locking, "codex_processes_for_home", return_value=process),
            mock.patch.object(locking, "_rollout_writes", return_value=None),
        ):
            self.assertIn("could not be verified", locking.destination_conflict_reasons("/x")[0])
            self.assertIn("could not be verified", locking.source_conflict_reasons("/x", [])[0])

    def test_closed_descriptor_is_skipped(self):
        with mock.patch.object(locking.os, "readlink", side_effect=FileNotFoundError):
            self.assertEqual(locking._rollout_writes(os.getpid()), [])


class Locks(Lab):
    def test_held_writer_lock_blocks(self):
        self.add()
        for home in (self.home1, self.home2):
            with self.subTest(home=home.name), self.writer_lock(home):
                plan = self.plan()
                self.assertEqual(plan["status"], "BLOCKED")
                self.assertEqual(len(plan["reasons"]), 1)

    def test_other_session_lock_in_destination_blocks(self):
        self.add()
        with self.writer_lock(self.home2, SESSION_B):
            self.assertEqual(self.plan(check_processes=True)["status"], "BLOCKED")

    def test_stale_lock_file_is_ignored(self):
        self.add()
        with self.writer_lock(self.home1):
            pass
        self.assertEqual(self.plan()["status"], "READY")
        self.assertTrue((self.home1 / "thread-writer-locks" / f"{SESSION_A}.lock").exists())

    def test_unverifiable_lock_blocks(self):
        self.add()
        with (
            self.writer_lock(self.home1),
            mock.patch.object(locking, "_held_flock_inodes", return_value=None),
        ):
            self.assertEqual(self.plan()["status"], "BLOCKED")

    def test_migration_lock_is_exclusive_and_leaves_no_manifest(self):
        self.add()
        with MigrationLock(self.paths):
            with self.assertRaises(BlockedError):
                self.apply()
        self.assertEqual(self.manifests(), [])
        self.assertEqual(self.apply()["status"], "INTEGRITY_VERIFIED")
