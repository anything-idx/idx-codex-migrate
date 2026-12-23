import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from codex_migrate.codex_state import history_checkpoint, selected_rollout
from codex_migrate.errors import BlockedError
from codex_migrate.locking import writer_lease
from codex_migrate.migration import apply_migration, plan_migration
from codex_migrate.paths import runtime_paths
from codex_migrate.rollback import apply_rollback
from codex_migrate.sync import FAST_FORWARD, READY

from ..fixtures.build import write_profiles
from ..support import compress
from .codex import AppServer, CodexError, write_home
from .mock_model import MockModel, message_texts

VERIFIED = "INTEGRITY_VERIFIED"


def questions(turns: list[dict]) -> list[str]:
    return [
        part["text"]
        for turn in turns
        for item in turn["items"]
        if item["type"] == "userMessage"
        for part in item["content"]
    ]


@unittest.skipUnless(os.environ.get("CODEX_MIGRATE_NATIVE") == "1", "run tests/native/run.sh")
class NativeResume(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.model = MockModel()
        self.addCleanup(self.model.close)
        self.homes = {name: self.root / name for name in "ABCD"}
        for home in self.homes.values():
            write_home(home, self.model.url)
        environ = mock.patch.dict(
            os.environ,
            {
                "CODEX_MIGRATE_STATE": str(self.root / "state"),
                "CODEX_MIGRATE_CONFIG": str(write_profiles(self.root, self.homes)),
            },
        )
        environ.start()
        self.addCleanup(environ.stop)
        self.paths = runtime_paths()

    def server(self, name: str) -> AppServer:
        return AppServer(self.homes[name], self.workspace)

    def start(self, name: str, *prompts: str) -> str:
        with self.server(name) as codex:
            uuid = codex.call("thread/start", cwd=str(self.workspace))["thread"]["id"]
            for prompt in prompts:
                codex.ask(uuid, prompt)
        return uuid

    def ask(self, name: str, uuid: str, *prompts: str) -> None:
        with self.server(name) as codex:
            codex.call("thread/resume", threadId=uuid)
            for prompt in prompts:
                codex.ask(uuid, prompt)

    def seen(self, name: str, uuid: str) -> list[str]:
        return questions(self.turns(name, uuid))

    def turns(self, name: str, uuid: str) -> list[dict]:
        with self.server(name) as codex:
            codex.call("thread/resume", threadId=uuid)
            return codex.turns(uuid)

    def model_context(self) -> list[str]:
        texts = message_texts(self.model.requests[-1].items, "user")
        return [text for text in texts if not text.startswith("<")]

    def migrate(self, source: str, dest: str, uuid: str) -> dict:
        return apply_migration(self.paths, source, dest, uuid)

    def status(self, source: str, dest: str, uuid: str) -> str:
        return plan_migration(self.paths, source, dest, uuid)["status"]

    def rollouts(self, name: str) -> list[Path]:
        return sorted(self.homes[name].glob("*sessions/**/rollout-*"))

    def change_settings(self, name: str, uuid: str) -> None:
        before = self.rollouts(name)[0].stat().st_size
        with self.server(name) as codex:
            codex.call("thread/resume", threadId=uuid)
            codex.call("thread/settings/update", threadId=uuid, model="second-model")
            codex.wait_for("thread/settings/updated")
        self.assertGreater(self.rollouts(name)[0].stat().st_size, before)

    def revert(self, name: str, uuid: str, position: int) -> None:
        with self.server(name) as codex:
            codex.call("thread/resume", threadId=uuid)
            target = codex.turns(uuid)[position]["id"]
            codex.call("thread/revert", threadId=uuid, beforeTurnId=target)

    def assert_complete(self, name: str, uuid: str, prompts: list[str], model="mock-model") -> None:
        self.assertEqual(self.model.requests[-1].model, model)
        self.assertEqual(self.model_context(), prompts)
        self.assertEqual(self.seen(name, uuid), prompts)


class RoundTrip(NativeResume):
    def test_every_profile_continues_the_full_history(self):
        prompts = ["question 1 RUNTOOL"]
        uuid = self.start("A", *prompts)
        current = "A"
        for number, following in enumerate("BABABCDACBDA", 2):
            expected = FAST_FORWARD if self.rollouts(following) else READY
            self.assertEqual(self.status(current, following, uuid), expected)
            self.assertEqual(self.migrate(current, following, uuid)["status"], VERIFIED)
            prompts.append(f"question {number} RUNTOOL")
            self.ask(following, uuid, prompts[-1])
            self.assert_complete(following, uuid, prompts)
            outputs = [
                item
                for item in self.model.requests[-1].items
                if item["type"] == "function_call_output"
            ]
            self.assertEqual(len(outputs), len(prompts))
            self.assertEqual(len(self.rollouts(following)), 1)
            current = following
        with self.server("A") as codex:
            listed = [item["id"] for item in codex.call("thread/list")["data"]]
        self.assertEqual(listed, [uuid])

    def test_compaction_survives_both_directions(self):
        uuid = self.start("A", "question 1 RUNTOOL")
        with self.server("A") as codex:
            codex.call("thread/resume", threadId=uuid)
            codex.call("thread/compact/start", threadId=uuid)
            codex.wait_for("turn/completed")
        self.ask("A", uuid, "question 2")
        context = self.model_context()
        self.migrate("A", "B", uuid)
        self.ask("B", uuid, "question 3")
        self.assertEqual(self.model_context(), [*context, "question 3"])
        view = self.turns("B", uuid)
        self.migrate("B", "A", uuid)
        self.assertEqual(self.turns("A", uuid), view)
        self.ask("A", uuid, "question 4")
        self.assertEqual(self.model_context(), [*context, "question 3", "question 4"])

    def test_running_app_server_sees_the_migrated_history(self):
        uuid = self.start("A", "question 1")
        self.migrate("A", "B", uuid)
        with self.server("A") as idle:
            idle.call("thread/resume", threadId=uuid)
            idle.call("thread/unsubscribe", threadId=uuid)
            idle.wait_for("thread/closed")
            self.ask("B", uuid, "question 2")
            self.assertEqual(self.migrate("B", "A", uuid)["status"], VERIFIED)
            idle.call("thread/resume", threadId=uuid)
            self.assertEqual(questions(idle.turns(uuid)), ["question 1", "question 2"])
            idle.ask(uuid, "question 3")
            self.assertEqual(self.model_context(), ["question 1", "question 2", "question 3"])


class Divergence(NativeResume):
    def test_settings_change_does_not_block_the_return(self):
        uuid = self.start("A", "question 1")
        self.migrate("A", "B", uuid)
        self.ask("B", uuid, "question 2", "question 3")
        self.change_settings("A", uuid)
        self.assertEqual(self.status("B", "A", uuid), FAST_FORWARD)
        self.migrate("B", "A", uuid)
        self.assertEqual(self.seen("A", uuid), ["question 1", "question 2", "question 3"])
        self.ask("A", uuid, "question 4")
        self.assert_complete(
            "A", uuid, [f"question {number}" for number in range(1, 5)], model="second-model"
        )

    def test_work_on_both_sides_is_a_conflict(self):
        uuid = self.start("A", "question 1")
        self.migrate("A", "B", uuid)
        self.ask("A", uuid, "left")
        self.ask("B", uuid, "right")
        plan = plan_migration(self.paths, "A", "B", uuid)
        self.assertEqual(plan["status"], "CONFLICT")
        self.assertEqual(plan["files"][0]["source_only"]["turns"], 1)
        with self.assertRaises(BlockedError):
            self.migrate("A", "B", uuid)
        self.assertEqual(self.seen("A", uuid), ["question 1", "left"])
        self.assertEqual(self.seen("B", uuid), ["question 1", "right"])

    def test_rollback_restores_the_visible_history(self):
        uuid = self.start("A", "question 1")
        self.migrate("A", "B", uuid)
        self.ask("B", uuid, "question 2")
        result = self.migrate("B", "A", uuid)
        with self.server("A") as codex:
            self.assertEqual(questions(codex.turns(uuid)), ["question 1"])
            codex.call("thread/read", threadId=uuid, includeTurns=True)
        rollout = self.rollouts("A")[0]
        before = rollout.read_bytes()
        self.seen("A", uuid)
        self.assertEqual(rollout.read_bytes(), before)
        self.assertEqual(history_checkpoint(self.homes["A"], uuid), len(before))
        apply_rollback(self.paths, result["migration_id"])
        self.assertEqual(self.seen("A", uuid), ["question 1"])
        self.ask("A", uuid, "question 3")
        self.assert_complete("A", uuid, ["question 1", "question 3"])


class Interruption(NativeResume):
    def test_killed_codex_leaves_a_resumable_session(self):
        uuid = self.start("A", "question 1")
        with self.server("A") as codex:
            codex.call("thread/resume", threadId=uuid)
            prompt = [{"type": "text", "text": "question 2 STALL"}]
            codex.call("turn/start", threadId=uuid, input=prompt)
            self.assertTrue(self.model.stalled.wait(30))
            self.assertEqual(self.status("A", "B", uuid), "BLOCKED")
            codex.kill()
        self.model.release.set()
        plan = plan_migration(self.paths, "A", "B", uuid)
        self.assertEqual(plan["status"], READY)
        self.assertIn("interrupted", plan["warnings"][0])
        self.migrate("A", "B", uuid)
        self.assertEqual(self.turns("B", uuid)[-1]["status"], "interrupted")
        self.ask("B", uuid, "question 3")
        self.migrate("B", "A", uuid)
        self.ask("A", uuid, "question 4")
        expected = ["question 1", "question 2 STALL", "question 3", "question 4"]
        self.assertEqual(self.seen("A", uuid), expected)

    def test_damaged_last_record_is_carried_over(self):
        uuid = self.start("A", "question 1")
        with self.rollouts("A")[0].open("ab") as handle:
            handle.write(b'{"timestamp":"2026-12-20T00:00:00.000Z","type":"event_m')
        self.migrate("A", "B", uuid)
        self.ask("B", uuid, "question 2")
        self.migrate("B", "A", uuid)
        self.ask("A", uuid, "question 3")
        self.assert_complete("A", uuid, ["question 1", "question 2", "question 3"])

    def test_codex_and_the_tool_exclude_each_other(self):
        uuid = self.start("A", "question 1")
        with self.server("A") as codex:
            with writer_lease(self.homes["A"], uuid), self.assertRaises(CodexError):
                codex.call("thread/resume", threadId=uuid)
            codex.call("thread/resume", threadId=uuid)
            with self.assertRaisesRegex(BlockedError, "open in Codex"):
                self.migrate("A", "B", uuid)
            other = codex.call("thread/start", cwd=str(self.workspace))["thread"]["id"]
            codex.ask(other, "unrelated")
            codex.call("thread/unsubscribe", threadId=uuid)
            codex.wait_for("thread/closed")
            self.assertEqual(self.migrate("A", "B", uuid)["status"], VERIFIED)


class Storage(NativeResume):
    def test_compressed_sessions(self):
        uuid = self.start("A", "question 1")
        compress(self.rollouts("A")[0])
        self.migrate("A", "B", uuid)
        self.ask("B", uuid, "question 2")
        self.assertEqual(self.rollouts("A")[0].suffix, ".zst")
        self.migrate("B", "A", uuid)
        self.ask("A", uuid, "question 3")
        self.assert_complete("A", uuid, ["question 1", "question 2", "question 3"])
        self.assertEqual([path.suffix for path in self.rollouts("A")], [".jsonl"])

    def test_archived_destination(self):
        uuid = self.start("A", "question 1")
        self.migrate("A", "B", uuid)
        self.seen("B", uuid)
        with self.server("B") as codex:
            codex.call("thread/archive", threadId=uuid)
        self.ask("A", uuid, "question 2")
        result = self.migrate("A", "B", uuid)
        self.assertIn("unarchive", result["plan"]["warnings"][0])
        with self.server("B") as codex:
            codex.call("thread/unarchive", threadId=uuid)
        self.ask("B", uuid, "question 3")
        self.assert_complete("B", uuid, ["question 1", "question 2", "question 3"])

    def test_archived_record_without_its_file(self):
        uuid = self.start("A", "question 1")
        self.migrate("A", "B", uuid)
        self.seen("B", uuid)
        with self.server("B") as codex:
            codex.call("thread/archive", threadId=uuid)
        self.rollouts("B")[0].unlink()
        self.migrate("A", "B", uuid)
        with self.server("B") as codex:
            codex.call("thread/unarchive", threadId=uuid)
        self.ask("B", uuid, "question 2")
        self.assert_complete("B", uuid, ["question 1", "question 2"])


class Branches(NativeResume):
    def test_reverted_session_round_trip(self):
        uuid = self.start("A", "question 1", "question 2")
        self.migrate("A", "B", uuid)
        self.assertEqual(self.seen("B", uuid), ["question 1", "question 2"])
        self.seen("C", self.start("C", "initialize"))
        self.revert("A", uuid, 1)
        self.ask("A", uuid, "question 3")
        kept = ["question 1", "question 3"]
        self.assertEqual(self.seen("A", uuid), kept)
        for dest in "BC":
            self.assertEqual(self.migrate("A", dest, uuid)["status"], VERIFIED)
            self.assertEqual(self.seen(dest, uuid), kept)
        self.ask("B", uuid, "question 4")
        self.assert_complete("B", uuid, [*kept, "question 4"])
        self.migrate("B", "A", uuid)
        self.ask("A", uuid, "question 5")
        self.assert_complete("A", uuid, [*kept, "question 4", "question 5"])

    def test_rollback_after_a_revert_selects_the_earlier_branch(self):
        uuid = self.start("A", "question 1", "question 2")
        self.migrate("A", "B", uuid)
        self.seen("B", uuid)
        before = selected_rollout(self.homes["B"], uuid)
        self.revert("A", uuid, 1)
        self.ask("A", uuid, "question 3")
        result = self.migrate("A", "B", uuid)
        apply_rollback(self.paths, result["migration_id"])
        self.assertEqual(selected_rollout(self.homes["B"], uuid), before)
        self.ask("B", uuid, "question 4")
        self.assert_complete("B", uuid, ["question 1", "question 2", "question 4"])

    def test_fork_follows_its_parent(self):
        parent = self.start("A", "question 1", "question 2")
        with self.server("A") as codex:
            codex.call("thread/resume", threadId=parent)
            fork = codex.call("thread/fork", threadId=parent)["thread"]["id"]
            codex.ask(fork, "fork question")
        self.assertEqual(self.status("A", "B", fork), "UNSUPPORTED")
        self.migrate("A", "B", parent)
        self.seen("B", parent)
        self.migrate("A", "B", fork)
        self.assertEqual(self.turns("B", fork), self.turns("A", fork))
        self.ask("B", fork, "fork question 2")
        context = ["question 1", "question 2", "fork question", "fork question 2"]
        self.assertEqual(self.model_context(), context)


class Contents(NativeResume):
    def test_rollout_records_keep_their_order(self):
        uuid = self.start("A", "question 1 RUNTOOL")
        self.migrate("A", "B", uuid)
        self.ask("B", uuid, "question 2 RUNTOOL")
        self.migrate("B", "A", uuid)
        records = [json.loads(line) for line in self.rollouts("A")[0].read_text().splitlines()]
        self.assertEqual([item["ordinal"] for item in records], list(range(len(records))))
        self.assertEqual(self.rollouts("A")[0].read_bytes(), self.rollouts("B")[0].read_bytes())
