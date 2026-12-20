import os
import random
import subprocess
from unittest import mock

from codex_migrate import rollout
from codex_migrate.errors import BlockedError, IntegrityError, UnsupportedError
from codex_migrate.rollout import compare_rollouts, measure_rollout, rollout_sha256, scan_rollout

from ..support import Lab, compress


class Comparing(Lab):
    def compare(self, left: bytes, right: bytes):
        one, two = self.root / "one.jsonl", self.root / "two.jsonl"
        one.write_bytes(left)
        two.write_bytes(right)
        result = compare_rollouts(one, two)
        mirrored = compare_rollouts(two, one)
        self.assertEqual(result.common_bytes, mirrored.common_bytes)
        self.assertEqual(result.source_tail, mirrored.dest_tail)
        self.assertEqual((result.source_sha256, result.source_size), measure_rollout(one))
        self.assertEqual((result.dest_sha256, result.dest_size), measure_rollout(two))
        return result

    def test_matches_a_direct_prefix_search(self):
        generator = random.Random(5)
        with mock.patch.object(rollout, "CHUNK_SIZE", 16):
            for _ in range(400):
                shared = bytes(generator.choices(b'{"}\n', k=generator.randrange(70)))
                left = shared + bytes(generator.choices(b"ab\n", k=generator.randrange(40)))
                right = shared + bytes(generator.choices(b"ab\n", k=generator.randrange(40)))
                result = self.compare(left, right)
                self.assertEqual(result.common_bytes, len(os.path.commonprefix([left, right])))
                for data, tail in ((left, result.source_tail), (right, result.dest_tail)):
                    start = data.rfind(b"\n", 0, result.common_bytes) + 1
                    lines = [line for line in data[start:].split(b"\n") if line.strip()]
                    self.assertEqual(tail.records, len(lines), (left, right))

    def test_relations(self):
        settings = b'{"type":"event_msg","payload":{"type":"thread_settings_applied"}}\n'
        question = b'{"type":"event_msg","payload":{"type":"user_message"}}\n'
        base = b'{"type":"session_meta"}\n'
        cases = {
            (b"", b""): "equal",
            (question, b""): "fast_forward",
            (b"", question): "destination_newer",
            (settings, b""): "fast_forward",
            (settings + question, settings): "fast_forward",
            (question, settings): "fast_forward",
            (question, settings + settings): "fast_forward",
            (settings, question): "destination_newer",
            (settings, settings.replace(b"}}", b',"x":1}}')): "settings_only",
            (question, question.replace(b"}}", b',"x":1}}')): "conflict",
            (question, settings + question): "conflict",
            (question, b"{broken\n"): "conflict",
            (question, b'{"type":"turn_context","payload":{}}\n'): "conflict",
            (question, b'{"type":"event_msg","payload":"thread_settings_applied"}\n'): "conflict",
        }
        for (left, right), relation in cases.items():
            with self.subTest(left=left, right=right):
                self.assertEqual(self.compare(base + left, base + right).relation, relation)

    def test_tail_describes_each_branch(self):
        path = self.add()
        left = path.read_bytes()
        self.append(path, "one", "task_started")
        self.append(path, "two")
        self.append(path, "three")
        tail = self.compare(path.read_bytes(), left + b'{"type":"compacted"}\n').source_tail
        self.assertEqual((tail.records, tail.turns), (3, 1))
        self.assertEqual(dict(tail.kinds), {"task_started": 1, "user_message": 2})
        self.assertEqual(tail.last_timestamp, "2026-12-20T00:05:00.000Z")


class Reading(Lab):
    def test_compressed_content_equals_plain_content(self):
        path = self.add(compacted=True)
        self.append(path, "x" * 3_000_000)
        scan, digest = scan_rollout(path), rollout_sha256(path)
        self.assertEqual((scan.sha256, scan.size), measure_rollout(path))
        packed = compress(path)
        self.assertEqual(scan_rollout(packed), scan)
        self.assertEqual(rollout_sha256(packed), digest)

    def test_damaged_archive_is_rejected(self):
        packed = compress(self.add())
        data = packed.read_bytes()
        for content in (data[:-9], b"not zstd", data + b"junk"):
            packed.write_bytes(content)
            with self.subTest(size=len(content)), self.assertRaises(IntegrityError):
                rollout_sha256(packed)

    def test_decoder_is_stopped_when_reading_ends_early(self):
        path = self.add()
        self.append(path, "".join(map(chr, random.Random(1).choices(range(97, 122), k=4_000_000))))
        packed = compress(path)
        started = []
        original = subprocess.Popen

        def remember(*args, **kwargs):
            started.append(original(*args, **kwargs))
            return started[-1]

        with mock.patch.object(rollout.subprocess, "Popen", remember):
            self.assertIsNone(rollout.read_history_base(packed))
        self.assertIsNotNone(started[0].returncode)

    def test_missing_decoder_is_explained(self):
        packed = compress(self.add())
        with mock.patch.object(rollout.shutil, "which", return_value=None):
            with self.assertRaisesRegex(UnsupportedError, "install zstd"):
                rollout_sha256(packed)

    def test_unsafe_files_are_rejected(self):
        link = self.root / "link.jsonl"
        link.symlink_to(self.add())
        secret = self.root / "auth.json"
        secret.write_text("{}")
        for path in (link, secret, self.root, self.root / "absent"):
            with self.subTest(path=path), self.assertRaises(BlockedError):
                rollout_sha256(path)

    def test_unreadable_records_are_counted(self):
        path = self.add()
        with path.open("ab") as handle:
            handle.write(b'{"cut\n\xff\xfe\n[]\n\n{"timestamp":"t","type":"event_msg","payl')
        self.assertEqual(scan_rollout(path).unreadable_records, 4)

    def test_fast_path_matches_full_parsing(self):
        path = self.add(compacted=True)
        for kind in ("task_started", "agent_message", "turn_aborted", "token_count"):
            self.append(path, 'quote " and \\ slash', kind)
        self.write(path, {"type": "event_msg", "payload": {"id": 1, "type": "turn_started"}})
        self.write(path, {"type": "turn_context", "payload": {"cwd": None, "model": "newest"}})
        fast = scan_rollout(path)
        with mock.patch.object(rollout, "_needs_parsing", return_value=True):
            self.assertEqual(scan_rollout(path), fast)
        self.assertEqual((fast.turn_status, fast.model), ("in_progress", "newest"))
        self.assertEqual((fast.model_provider, fast.cwd), ("openai", str(self.workspace)))
