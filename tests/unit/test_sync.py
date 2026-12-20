import os
import signal
from pathlib import Path
from unittest import mock

from codex_migrate import migration
from codex_migrate.codex_state import selected_rollout
from codex_migrate.errors import BlockedError, UnsupportedError
from codex_migrate.rollback import apply_rollback

from ..fixtures.build import BRANCH, SESSION_A, SESSION_B, SESSION_PARENT, make_home, write_profiles
from ..support import Lab, compress


class RoundTrip(Lab):
    def setUp(self):
        super().setUp()
        self.homes = {"codex1": self.home1, "codex2": self.home2}
        for name in ("codex3", "codex4"):
            self.homes[name] = make_home(self.root, name)
        write_profiles(self.root, self.homes)

    def travel(self, route: list[str]):
        path = self.add()
        relative = path.relative_to(self.home1)
        current = "codex1"
        for number, following in enumerate(route):
            here = self.homes[current] / relative
            self.append(here, f"work {number} at {current}")
            expected = here.read_bytes()
            there = self.homes[following] / relative
            status = "FAST_FORWARD" if there.exists() else "READY"
            self.assertEqual(self.plan(current, following)["status"], status)
            self.assertEqual(self.apply(current, following)["status"], "INTEGRITY_VERIFIED")
            self.assertEqual(there.read_bytes(), expected)
            self.assertEqual(self.files(self.homes[following]), [there])
            self.assertFalse(self.apply(current, following)["changed"])
            self.assertEqual(self.plan(following, current)["status"], "ALREADY_SYNCED")
            current = following
        for number in range(len(route)):
            self.assertIn(f"work {number} at".encode(), expected)

    def test_two_profiles_for_twenty_rounds(self):
        self.travel(["codex2", "codex1"] * 20)

    def test_return_through_every_profile(self):
        self.travel(["codex2", "codex3", "codex4", "codex1"] * 5)

    def test_alternating_profiles(self):
        self.travel([f"codex{number}" for number in (2, 1, 3, 2, 4, 3, 1, 4)])


class SyncStates(Lab):
    def test_direction_follows_history(self):
        source = self.add(compacted=True)
        dest = self.mirror(source)
        plan = self.plan()
        self.assertEqual(plan["status"], "ALREADY_SYNCED")
        self.assertIn("same conversation", plan["reasons"][0])
        self.append(source, "ahead")
        back = self.plan("codex2", "codex1")
        self.assertEqual(back["status"], "DESTINATION_NEWER")
        self.assertIn("codex-migrate codex1 codex2", back["next_steps"][0])
        with self.assertRaisesRegex(BlockedError, "codex-migrate codex1 codex2"):
            self.apply("codex2", "codex1")
        older = dest.read_bytes()
        result = self.apply()
        self.assertEqual(result["mode"], "fast_forward")
        self.assertEqual(dest.read_bytes(), source.read_bytes())
        self.assertEqual(Path(result["backup_references"][0]["backup"]).read_bytes(), older)

    def test_conflict_reports_both_branches_and_changes_nothing(self):
        source = self.add()
        dest = self.mirror(source)
        shared = source.stat().st_size
        self.append(source, "left")
        self.append(dest, "right", "task_started")
        self.append(dest, "right")
        before = dest.read_bytes()
        plan = self.plan()
        self.assertEqual(plan["status"], "CONFLICT")
        record = plan["files"][0]
        self.assertLessEqual(record["common_bytes"] - shared, 80)
        self.assertEqual(record["source_only"]["records"], 1)
        added = record["destination_only"]
        self.assertEqual((added["records"], added["turns"]), (2, 1))
        self.assertTrue(plan["next_steps"])
        with self.assertRaisesRegex(BlockedError, "Nothing was changed"):
            self.apply()
        self.assertEqual(dest.read_bytes(), before)
        self.assertEqual(self.manifests(), [])

    def test_settings_do_not_create_a_conflict(self):
        source = self.add()
        dest = self.mirror(source)
        self.settings(dest)
        self.settings(source, "third-model")
        self.assertEqual(self.plan()["status"], "ALREADY_SYNCED")
        self.assertIn("only in session settings", self.plan()["warnings"][0])
        self.append(source, "ahead")
        self.assertEqual(self.plan("codex2", "codex1")["status"], "DESTINATION_NEWER")
        older = dest.read_bytes()
        self.codex_databases(self.home2)
        self.project(self.home2, SESSION_A, len(older))
        self.project(self.home2, SESSION_B, 7)
        plan = self.plan()
        self.assertEqual(plan["status"], "FAST_FORWARD")
        self.assertIn("replaced by the source settings", plan["warnings"][0])
        result = self.apply()
        self.assertEqual(dest.read_bytes(), source.read_bytes())
        self.assertEqual(self.projected(self.home2), {SESSION_B: 7})
        self.assertEqual(Path(result["backup_references"][0]["backup"]).read_bytes(), older)

    def test_pure_extension_keeps_the_history_index(self):
        source = self.add()
        dest = self.mirror(source)
        size = dest.stat().st_size
        self.codex_databases(self.home2)
        self.project(self.home2, SESSION_A, size)
        self.append(source, "ahead")
        self.apply()
        self.assertEqual(self.projected(self.home2), {SESSION_A: size})

    def test_settings_behind_a_fork_point_are_not_replaced(self):
        source = self.add()
        dest = self.mirror(source)
        self.settings(dest)
        base = {"thread_id": SESSION_A, "end_byte_offset": dest.stat().st_size}
        self.add(SESSION_B, home=self.home2, history_base=base)
        self.append(source, "ahead")
        plan = self.plan()
        self.assertEqual(plan["status"], "BLOCKED")
        self.assertIn(SESSION_B, plan["reasons"][0])
        base["end_byte_offset"] = plan["files"][0]["common_bytes"]
        self.add(SESSION_B, home=self.home2, history_base=base)
        self.assertEqual(self.plan()["status"], "FAST_FORWARD")


class Locations(Lab):
    def test_archived_source_stays_archived(self):
        path = self.add()
        archive = self.home1 / "archived_sessions"
        archive.mkdir()
        path.rename(archive / path.name)
        self.assertIn("unarchive", self.plan()["warnings"][0])
        result = self.apply()
        self.assertEqual(Path(result["created_files"][0]).parent.name, "archived_sessions")

    def test_archived_destination_is_updated_in_place(self):
        source = self.add()
        archive = self.home2 / "archived_sessions"
        archive.mkdir()
        dest = archive / source.name
        dest.write_bytes(source.read_bytes())
        self.append(source, "ahead")
        plan = self.plan()
        self.assertEqual((plan["status"], len(plan["warnings"])), ("FAST_FORWARD", 1))
        self.assertIn("codex unarchive", plan["unarchive_command"])
        self.apply()
        self.assertEqual(dest.read_bytes(), source.read_bytes())
        self.assertEqual(self.files(self.home2), [])

    def test_archived_state_recorded_by_codex_is_used(self):
        source = self.add()
        self.codex_databases(self.home2)
        recorded = self.home2 / "archived_sessions" / source.name
        self.register(self.home2, recorded, archived=1)
        result = self.apply()
        self.assertEqual(result["created_files"], [str(recorded)])
        self.assertIsNone(result["selected_rollout"])

    def test_recorded_location_without_a_file_is_replaced(self):
        source = self.add()
        self.codex_databases(self.home2)
        dest = self.home2 / source.relative_to(self.home1)
        for parent in (self.root / "elsewhere", self.home2 / "sessions" / "2025"):
            self.register(self.home2, parent / source.name)
            with self.subTest(parent=parent):
                self.assertEqual(self.apply()["created_files"], [str(dest)])
                self.assertEqual(selected_rollout(self.home2, SESSION_A).path, dest)
                self.assertFalse(parent.exists())
            dest.unlink()

    def test_destination_moved_to_another_day_is_found(self):
        source = self.add()
        dest = self.mirror(source)
        moved = self.home2 / "sessions" / "2025" / dest.name
        moved.parent.mkdir()
        dest.rename(moved)
        self.append(source, "ahead")
        self.apply()
        self.assertEqual(self.files(self.home2), [moved])
        self.assertEqual(moved.read_bytes(), source.read_bytes())

    def test_compressed_sides(self):
        source = self.add()
        dest = self.mirror(source)
        compress(dest)
        self.append(source, "ahead")
        content = source.read_bytes()
        packed = compress(source)
        before = packed.read_bytes()
        self.assertEqual(self.plan()["status"], "FAST_FORWARD")
        result = self.apply()
        self.assertEqual(self.files(self.home2), [dest])
        self.assertEqual((dest.read_bytes(), packed.read_bytes()), (content, before))
        self.assertEqual(self.plan()["status"], "ALREADY_SYNCED")
        apply_rollback(self.paths, result["migration_id"])
        self.assertEqual(self.files(self.home2), [dest.with_name(dest.name + ".zst")])
        self.assertEqual(self.plan()["status"], "FAST_FORWARD")

    def test_rollback_keeps_an_unknown_archive(self):
        source = self.add()
        packed = compress(self.mirror(source))
        self.append(source, "ahead")
        result = self.apply()
        packed.write_bytes(compress(self.add(SESSION_B)).read_bytes())
        with self.assertRaisesRegex(BlockedError, "different content"):
            apply_rollback(self.paths, result["migration_id"])
        self.assertTrue(packed.exists())


class Branches(Lab):
    def revert(self, home: Path, first: Path) -> Path:
        base = {"thread_id": SESSION_A, "end_byte_offset": first.stat().st_size - 10}
        stamp = "2026-12-20T08-00-00"
        return self.add(home=home, history_base=base, rollout_id=BRANCH, stamp=stamp)

    def indexed(self, home: Path, first: Path) -> None:
        self.codex_databases(home)
        self.register(home, first)
        self.project(home, SESSION_A, first.stat().st_size)

    def test_reverted_session_moves_with_its_branches(self):
        first = self.add()
        branch = self.revert(self.home1, first)
        self.indexed(self.home1, first)
        self.register(self.home1, branch)
        self.codex_databases(self.home2)
        plan = self.plan()
        self.assertEqual((plan["status"], plan["history_copies"]), ("READY", [SESSION_A]))
        self.apply()
        self.assertEqual(len(self.files(self.home2)), 2)
        self.assertEqual(self.projected(self.home2), {SESSION_A: first.stat().st_size})
        self.assertEqual(self.plan()["status"], "ALREADY_SYNCED")

    def test_revert_selects_the_new_branch_at_the_destination(self):
        first = self.add()
        dest = self.mirror(first)
        self.indexed(self.home2, dest)
        branch = self.revert(self.home1, first)
        self.indexed(self.home1, first)
        self.register(self.home1, branch)
        self.assertEqual(self.plan()["status"], "FAST_FORWARD")
        result = self.apply()
        target = self.home2 / branch.relative_to(self.home1)
        self.assertEqual(selected_rollout(self.home2, SESSION_A).path, target)
        apply_rollback(self.paths, result["migration_id"])
        self.assertEqual(selected_rollout(self.home2, SESSION_A).path, dest)
        self.assertEqual(self.files(self.home2), [dest])

    def test_revert_on_one_side_and_work_on_the_other_conflict(self):
        first = self.add()
        dest = self.mirror(first)
        self.revert(self.home1, first)
        self.assertEqual(self.plan("codex2", "codex1")["status"], "DESTINATION_NEWER")
        self.append(dest, "work")
        self.assertEqual(self.plan()["status"], "CONFLICT")
        self.assertEqual(self.plan("codex2", "codex1")["status"], "CONFLICT")

    def test_branch_index_is_copied_only_when_it_is_complete(self):
        first = self.add()
        branch = self.revert(self.home1, first)
        end, size = first.stat().st_size - 10, first.stat().st_size
        self.indexed(self.home1, first)
        self.register(self.home1, branch)
        self.codex_databases(self.home2)
        for offset, complete in ((end - 1, False), (end, True), (size, True), (size + 1, False)):
            self.project(self.home1, SESSION_A, offset)
            plan = self.plan()
            with self.subTest(offset=offset):
                self.assertEqual(plan["status"], "READY")
                self.assertEqual(plan["history_copies"], [SESSION_A] if complete else [])
                self.assertEqual("may not display" in "; ".join(plan["warnings"]), not complete)

    def test_incomplete_branch_index_is_completed(self):
        first = self.add()
        branch = self.revert(self.home1, first)
        dest, target = self.mirror(first), self.mirror(branch)
        end = first.stat().st_size - 10
        self.indexed(self.home1, first)
        self.register(self.home1, branch)
        self.codex_databases(self.home2)
        self.register(self.home2, target)
        self.project(self.home2, SESSION_A, end)
        self.assertEqual(self.plan()["status"], "ALREADY_SYNCED")
        self.project(self.home2, SESSION_A, end - 1)
        plan = self.plan()
        self.assertEqual((plan["status"], plan["selected_rollout"]), ("FAST_FORWARD", None))
        self.assertIn("does not select or index", plan["reasons"][0])
        self.apply()
        self.assertEqual(self.projected(self.home2), {SESSION_A: first.stat().st_size})
        self.assertEqual(self.files(self.home2), sorted([dest, target]))

    def test_fork_keeps_a_complete_parent_index(self):
        parent = self.add(SESSION_PARENT)
        size = parent.stat().st_size
        self.add(history_base={"thread_id": SESSION_PARENT, "end_byte_offset": size})
        self.mirror(parent)
        for home, offset in ((self.home1, size), (self.home2, size)):
            self.codex_databases(home)
            self.project(home, SESSION_PARENT, offset)
        self.assertEqual(self.plan()["history_copies"], [])
        self.project(self.home2, SESSION_PARENT, 1)
        self.assertEqual(self.plan()["history_copies"], [SESSION_PARENT])

    def test_kill_after_selecting_a_branch_can_be_rolled_back(self):
        first = self.add()
        dest = self.mirror(first)
        self.indexed(self.home2, dest)
        branch = self.revert(self.home1, first)
        self.kill_at(migration, "_verify_files", self.apply)
        target = self.home2 / branch.relative_to(self.home1)
        self.assertEqual(selected_rollout(self.home2, SESSION_A).path, target)
        apply_rollback(self.paths, self.manifests()[0]["migration_id"])
        self.assertEqual(selected_rollout(self.home2, SESSION_A).path, dest)

    def test_kill_while_selecting_a_branch_can_be_rolled_back(self):
        first = self.add()
        dest = self.mirror(first)
        self.indexed(self.home2, dest)
        self.revert(self.home1, first)
        chosen = migration.select_rollout

        def select_then_die(*args):
            chosen(*args)
            os.kill(os.getpid(), signal.SIGKILL)

        with mock.patch.object(migration, "select_rollout", select_then_die):
            self.kill_at(migration, "_verify_files", self.apply)
        apply_rollback(self.paths, self.manifests()[0]["migration_id"])
        self.assertEqual(selected_rollout(self.home2, SESSION_A).path, dest)
        self.assertEqual(self.files(self.home2), [dest])

    def test_stale_selection_is_repaired(self):
        first = self.add()
        branch = self.revert(self.home1, first)
        dest, target = self.mirror(first), self.mirror(branch)
        self.indexed(self.home1, first)
        self.register(self.home1, branch)
        self.indexed(self.home2, dest)
        self.assertEqual(self.plan()["status"], "FAST_FORWARD")
        self.assertEqual(self.plan("codex2", "codex1")["status"], "DESTINATION_NEWER")
        result = self.apply()
        self.assertEqual(selected_rollout(self.home2, SESSION_A).path, target)
        self.assertEqual(result["rollouts"], [])
        self.assertEqual(self.apply()["status"], "ALREADY_SYNCED")
        apply_rollback(self.paths, result["migration_id"])
        self.assertEqual(selected_rollout(self.home2, SESSION_A).path, dest)

    def test_missing_source_segment_is_refused(self):
        self.add(history_base={"thread_id": SESSION_PARENT, "end_byte_offset": 9})
        self.assertIn("missing from this profile", self.plan()["reasons"][0])
        with self.assertRaisesRegex(UnsupportedError, "missing from this profile"):
            self.apply()
        self.assertEqual(self.files(self.home2), [])

    def test_fork_needs_its_parent(self):
        parent = self.add(SESSION_PARENT)
        base = {"thread_id": SESSION_PARENT, "end_byte_offset": parent.stat().st_size}
        self.add(history_base=base)
        plan = self.plan()
        self.assertEqual(plan["status"], "UNSUPPORTED")
        self.assertIn(f"forked from {SESSION_PARENT}", "; ".join(plan["reasons"]))
        with self.assertRaises(UnsupportedError):
            self.apply()
        self.apply(uuid=SESSION_PARENT)
        self.assertEqual(self.apply()["status"], "INTEGRITY_VERIFIED")

    def test_branches_need_an_initialized_destination(self):
        first = self.add()
        branch = self.revert(self.home1, first)
        self.indexed(self.home1, first)
        self.register(self.home1, branch)
        self.assertIn("never been opened by Codex", "; ".join(self.plan()["reasons"]))
        self.codex_databases(self.home2)
        self.assertEqual(self.plan()["status"], "READY")
