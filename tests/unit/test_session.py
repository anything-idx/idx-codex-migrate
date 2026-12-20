import json
import os

from codex_migrate.discovery import list_sessions, load_session
from codex_migrate.errors import BlockedError, IntegrityError
from codex_migrate.security import assert_no_traversal, require_uuid

from ..fixtures.build import SESSION_A, SESSION_B, SESSION_PARENT
from ..support import Lab


class SessionClassification(Lab):
    def status(self, **kwargs):
        self.add(**kwargs)
        session = load_session(self.profile(), SESSION_A)
        return session.classification, session.compatibility, session.turn_status

    def test_completed(self):
        self.assertEqual(self.status(), ("single_rollout", "SUPPORTED", "completed"))

    def test_interrupted_turn_is_finished(self):
        self.assertEqual(
            self.status(turn_end="turn_aborted"), ("single_rollout", "SUPPORTED", "aborted")
        )

    def test_event_aliases(self):
        self.assertEqual(self.status(turn_end="turn_complete")[2], "completed")
        self.assertEqual(self.status(turn_end="turn_started")[1:], ("BLOCKED", "in_progress"))

    def test_running_turn_is_blocked(self):
        self.assertEqual(self.status(turn_end=None), ("single_rollout", "BLOCKED", "in_progress"))

    def test_compaction(self):
        self.assertEqual(self.status(compacted=True)[:2], ("compacted", "SUPPORTED"))
        self.assertEqual(self.status(compacted_legacy=True)[:2], ("compacted", "UNSUPPORTED"))

    def test_newest_compaction_decides(self):
        for payload in ({"message": ""}, {"replacement_history": []}, {"window_number": 2}):
            newest = {"type": "compacted", "payload": payload}
            with self.subTest(payload=payload):
                self.assertEqual(self.status(compacted=True, extra=[newest])[1], "UNSUPPORTED")

    def test_inherited_history(self):
        self.assertEqual(self.status(forked_from_id=SESSION_PARENT)[:2], ("forked", "UNSUPPORTED"))
        for base in (SESSION_PARENT, {"thread_id": SESSION_PARENT}, {"unknown": 1}):
            self.assertEqual(self.status(history_base=base)[:2], ("history_base", "UNSUPPORTED"))

    def test_embedded_parent_meta_keeps_identity(self):
        parent = {"type": "session_meta", "payload": {"id": SESSION_PARENT, "cwd": "/parent"}}
        self.assertEqual(self.status(extra=[parent])[:2], ("forked", "UNSUPPORTED"))
        session = load_session(self.profile(), SESSION_A)
        self.assertEqual(session.cwd, str(self.workspace))
        self.assertEqual(session.dependencies[0]["refs"], [SESSION_PARENT])

    def test_multiple_rollouts(self):
        self.add(stamp="2026-12-20T08-00-00")
        self.assertEqual(self.status()[:2], ("multiple_rollouts", "UNSUPPORTED"))

    def test_compressed_rollout(self):
        path = self.add()
        path.rename(path.with_name(path.name + ".zst"))
        session = load_session(self.profile(), SESSION_A)
        self.assertEqual((session.classification, session.compatibility), ("compressed", "UNSUPPORTED"))

    def test_invalid_content_is_rejected(self):
        cases = {
            b"{not-json\n": "line 1",
            b"[]\n": "not an object",
            b"\xff\xfe\n": "UTF-8",
            b"": "no session_meta",
            b'{"type":"session_meta","payload":{}}\n': "no session id",
            b'{"type":"session_meta","payload":{"id":"' + SESSION_B.encode() + b'"}}\n': "does not match",
        }
        path = self.add()
        for content, message in cases.items():
            path.write_bytes(content)
            with self.subTest(content=content), self.assertRaisesRegex(IntegrityError, message):
                load_session(self.profile(), SESSION_A)


class Discovery(Lab):
    def test_titles(self):
        path = self.add(title="from index")
        self.assertEqual(load_session(self.profile(), SESSION_A).title, "from index")
        index = self.home1 / "session_index.jsonl"
        index.write_bytes(b"\xff broken\n[]\n")
        self.assertEqual(load_session(self.profile(), SESSION_A).title, "from index")
        records = [json.loads(line) for line in path.read_text().splitlines()]
        records[2]["payload"] = {
            "type": "item_completed",
            "item": {
                "type": "UserMessage",
                "content": [{"type": "local_image"}, {"type": "text", "text": "first\nsecond"}],
            },
        }
        path.write_text("".join(json.dumps(item) + "\n" for item in records))
        self.assertEqual(load_session(self.profile(), SESSION_A).title, "first")

    def test_corrupted_session_is_listed(self):
        self.add(corrupt=True)
        self.add(SESSION_B)
        sessions = {item.uuid: item for item in list_sessions(self.profile())}
        self.assertEqual(sessions[SESSION_A].classification, "unreadable")
        self.assertEqual(sessions[SESSION_A].compatibility, "UNSUPPORTED")
        self.assertIn("corrupted JSONL", sessions[SESSION_A].reasons[0])
        self.assertEqual(sessions[SESSION_B].compatibility, "SUPPORTED")

    def test_cwd_filter_normalizes(self):
        self.add()
        link = self.root / "link"
        link.symlink_to(self.workspace)
        for cwd in (str(self.workspace), f"{self.workspace}/", str(link), os.path.relpath(self.workspace)):
            with self.subTest(cwd=cwd):
                self.assertEqual(len(list_sessions(self.profile(), cwd=cwd)), 1)
        self.assertEqual(list_sessions(self.profile(), cwd="/no/such"), [])

    def test_archived_only_on_request(self):
        path = self.add()
        archive = self.home1 / "archived_sessions"
        archive.mkdir()
        path.rename(archive / path.name)
        self.assertEqual(list_sessions(self.profile()), [])
        self.assertTrue(list_sessions(self.profile(), include_archived=True)[0].archived)

    def test_listing_leaves_home_untouched(self):
        self.add()
        (self.home1 / "state_5.sqlite").write_bytes(b"")
        before = sorted(self.home1.rglob("*"))
        list_sessions(self.profile())
        self.assertEqual(sorted(self.home1.rglob("*")), before)

    def test_path_and_uuid_guards(self):
        self.assertEqual(require_uuid(SESSION_A.upper()), SESSION_A)
        for value in ("", "x", SESSION_A + "\n"):
            with self.subTest(value=value), self.assertRaises(IntegrityError):
                require_uuid(value)
        outside = self.home1 / "escape"
        outside.symlink_to("/etc")
        for path in (self.home1 / "sessions" / ".." / "x", outside / "passwd"):
            with self.subTest(path=path), self.assertRaises(BlockedError):
                assert_no_traversal(path, self.home1)
