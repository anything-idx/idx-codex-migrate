import json
import os

from codex_migrate.discovery import list_sessions, load_session
from codex_migrate.errors import BlockedError, IntegrityError, UnsupportedError
from codex_migrate.security import assert_no_traversal, require_uuid

from ..fixtures.build import BRANCH, SESSION_A, SESSION_B, SESSION_PARENT
from ..support import Lab, compress


class SessionClassification(Lab):
    def load(self, **kwargs):
        if kwargs:
            self.add(**kwargs)
        return load_session(self.profile(), SESSION_A)

    def status(self, **kwargs):
        session = self.load(**kwargs)
        return session.classification, session.compatibility, session.turn_status

    def test_turn_states(self):
        for turn_end, status in {
            "task_complete": "completed",
            "turn_complete": "completed",
            "turn_aborted": "aborted",
            "turn_started": "in_progress",
            None: "in_progress",
        }.items():
            with self.subTest(turn_end=turn_end):
                expected = ("single_rollout", "SUPPORTED", status)
                self.assertEqual(self.status(turn_end=turn_end), expected)

    def test_compaction(self):
        for kwargs in ({"compacted": True}, {"compacted_legacy": True}):
            with self.subTest(**kwargs):
                self.assertEqual(self.status(**kwargs)[:2], ("compacted", "SUPPORTED"))

    def test_open_session_is_blocked(self):
        self.add()
        with self.writer_lock(self.home1):
            session = self.load()
        self.assertEqual((session.compatibility, session.writer_lock), ("BLOCKED", True))
        self.assertEqual(session.reasons, ["session is open in Codex"])

    def test_self_contained_fork(self):
        parent = {"type": "session_meta", "payload": {"id": SESSION_PARENT, "cwd": "/parent"}}
        session = self.load(forked_from_id=SESSION_PARENT, extra=[parent])
        self.assertEqual(session.compatibility, "SUPPORTED")
        self.assertEqual((session.uuid, session.cwd), (SESSION_A, str(self.workspace)))

    def test_fork_lineage(self):
        base = {"thread_id": SESSION_PARENT, "end_ordinal_exclusive": 2, "end_byte_offset": 9}
        session = self.load(history_base=base)
        self.assertEqual((session.classification, session.compatibility), ("forked", "UNSUPPORTED"))
        self.assertIn(SESSION_PARENT, session.reasons[0])
        self.add(SESSION_PARENT)
        session = self.load()
        self.assertEqual(session.compatibility, "SUPPORTED")
        self.assertEqual(session.ancestors[0]["session_uuid"], SESSION_PARENT)

    def test_reverted_session_follows_the_selected_rollout(self):
        first = self.add()
        base = {"thread_id": SESSION_A, "end_ordinal_exclusive": 2, "end_byte_offset": 9}
        branch = self.add(history_base=base, rollout_id=BRANCH, stamp="2026-12-20T08-00-00")
        session = self.load()
        self.assertEqual((session.classification, session.compatibility), ("reverted", "SUPPORTED"))
        self.assertEqual(session.selected_rollout, BRANCH)
        self.assertEqual(session.rollout_paths, [str(first), str(branch)])
        self.codex_databases(self.home1)
        self.register(self.home1, first)
        self.assertEqual(self.load().selected_rollout, SESSION_A)

    def test_invalid_lineage_is_rejected(self):
        self.add(history_base={"thread_id": SESSION_A, "end_byte_offset": 9})
        with self.assertRaisesRegex(IntegrityError, "circular"):
            self.load()
        without_id = {"thread_id": "x", "end_byte_offset": 1}
        for base in ("text", {"unknown": 1}, {"thread_id": SESSION_A}, without_id):
            with self.subTest(base=base), self.assertRaisesRegex(UnsupportedError, "history_base"):
                self.load(history_base=base)

    def test_compressed_rollout(self):
        compress(self.add())
        session = self.load()
        self.assertEqual((session.compatibility, session.compressed), ("SUPPORTED", True))

    def test_damaged_tail_is_tolerated(self):
        path = self.add()
        with path.open("ab") as handle:
            handle.write(b'{"timestamp":"2026')
        session = self.load()
        self.assertEqual((session.compatibility, session.unreadable_records), ("SUPPORTED", 1))

    def test_missing_identity_is_rejected(self):
        cases = {
            b"": "no session_meta",
            b"{not-json\n": "no session_meta",
            b'{"type":"session_meta","payload":{}}\n': "no session id",
            b'{"type":"session_meta","payload":{"id":5}}\n': "no session id",
            b'{"type":"session_meta","payload":{"id":""}}\n': "no session id",
        }
        path = self.add()
        cases[path.read_bytes().replace(SESSION_A.encode(), SESSION_B.encode())] = "does not match"
        for content, message in cases.items():
            path.write_bytes(content)
            with self.subTest(content=content), self.assertRaisesRegex(IntegrityError, message):
                self.load()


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
        self.add().write_bytes(b"{broken")
        self.add(SESSION_B)
        sessions = {item.uuid: item for item in list_sessions(self.profile())}
        self.assertEqual(sessions[SESSION_A].classification, "unreadable")
        self.assertEqual(sessions[SESSION_A].compatibility, "UNSUPPORTED")
        self.assertIn("no session_meta", sessions[SESSION_A].reasons[0])
        self.assertEqual(sessions[SESSION_B].compatibility, "SUPPORTED")

    def test_cwd_filter_normalizes(self):
        self.add()
        link = self.root / "link"
        link.symlink_to(self.workspace)
        for cwd in (str(self.workspace), f"{self.workspace}/", str(link), os.path.relpath(self.workspace)):
            with self.subTest(cwd=cwd):
                self.assertEqual(len(list_sessions(self.profile(), cwd=cwd)), 1)
        self.assertEqual(list_sessions(self.profile(), cwd="/no/such"), [])

    def test_newest_session_is_listed_first(self):
        self.add()
        self.append(self.add(SESSION_B), "later")
        listed = [item.uuid for item in list_sessions(self.profile())]
        self.assertEqual(listed, [SESSION_B, SESSION_A])

    def test_archived_only_on_request(self):
        path = self.add()
        archive = self.home1 / "archived_sessions"
        archive.mkdir()
        path.rename(archive / path.name)
        self.assertEqual(list_sessions(self.profile()), [])
        self.assertTrue(list_sessions(self.profile(), include_archived=True)[0].archived)

    def test_listing_leaves_home_untouched(self):
        self.add()
        self.codex_databases(self.home1)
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
