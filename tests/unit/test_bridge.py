import json
import os
import sqlite3
import uuid
from pathlib import Path
from unittest.mock import patch

from codex_migrate import bridge, migration
from codex_migrate.discovery import list_sessions, load_session
from codex_migrate.errors import BlockedError, IntegrityError, UnsupportedError, UsageError
from codex_migrate.profiles import list_profiles
from codex_migrate.rollback import apply_rollback, plan_rollback

from ..fixtures.build import SESSION_A
from ..support import Lab, compress


class Bridge(Lab):
    def setUp(self):
        super().setUp()
        self.claude = self.root / ".claude"
        self.other = self.root / ".claude2"
        self.grok = self.root / ".grok"
        for directory in (self.claude, self.other, self.grok):
            directory.mkdir()
        profiles = json.loads(self.config.read_text())["profiles"]
        profiles.update(
            claude=dict(claude_config_dir=str(self.claude)),
            claude2=dict(tool="claude", home=str(self.other)),
            grok=dict(grok_home=str(self.grok)),
        )
        self.config.write_text(json.dumps(dict(profiles=profiles, discover_homes=False)))
        for name, version in bridge.VERSIONS.items():
            binary = self.codex.parent / name
            binary.write_text(f"#!/bin/sh\necho {name} {version}\n")
            binary.chmod(0o700)
        self.toml = self.home2 / "config.toml"
        self.toml.write_text('model = "target"\nmodel_reasoning_effort = "high"\n')
        self.state = self.home2 / "state_5.sqlite"
        with sqlite3.connect(self.state) as db:
            db.execute("""CREATE TABLE threads (
                id TEXT PRIMARY KEY, rollout_path, archived DEFAULT 0, model_provider, model,
                reasoning_effort, cwd, title, source, created_at, updated_at, created_at_ms,
                updated_at_ms, recency_at, recency_at_ms, sandbox_policy, approval_mode,
                cli_version, originator, history_mode, has_user_event, first_user_message, preview
            )""")
        self.source = self.add(title="xin chào 🪴\nline two")
        self.append(self.source, "original answer", "agent_message")

    def add_claude(self, text, home=None, **extra):
        path = next((home or self.claude).glob("projects/*/*.jsonl"))
        parent = json.loads(path.read_bytes().splitlines()[-1])["uuid"]
        self.write(
            path,
            dict(
                type="user",
                uuid=str(uuid.uuid4()),
                parentUuid=parent,
                sessionId=SESSION_A,
                cwd=str(self.workspace),
                message=dict(role="user", content=text),
            )
            | extra,
        )
        return path

    def index_row(self):
        with sqlite3.connect(self.state) as db:
            return db.execute(
                "SELECT model_provider, model, reasoning_effort FROM threads WHERE id = ?",
                (SESSION_A,),
            ).fetchone()

    def test_import_settings_and_index_rollback(self):
        self.apply(dest="grok")
        for source, expected in [
            ("grok", ("openai", "target", "high")),
            ("claude", ("local", "other", "low")),
        ]:
            if source == "claude":
                self.apply(dest=source)
                self.toml.write_text("""model = 'other'
model_provider = "local"
model_reasoning_effort = "low"
[model_providers.local]
name = "Local"
base_url = "http://localhost"
env_key = "NEVER_COPY_THIS"
""")
            result = self.apply(source, "codex2")
            self.assertEqual(self.index_row(), expected)
            content = Path(result["created_files"][0]).read_text()
            for key in ("creator_account_id", "creator_user_id", "NEVER_COPY_THIS", "auth.json"):
                self.assertNotIn(key, content + json.dumps(result))
            meta, start, context, *_ = map(json.loads, content.splitlines())
            self.assertEqual(meta["payload"]["model_provider"], expected[0])
            self.assertEqual(context["type"], "turn_context")
            ctx = context["payload"]
            self.assertEqual(ctx["turn_id"], start["payload"]["turn_id"])
            self.assertEqual((ctx["model"], ctx["effort"]), expected[1:])
            verification = migration.verify_destination(self.paths, "codex2", SESSION_A)
            self.assertEqual(verification["status"], "INTEGRITY_VERIFIED")
            apply_rollback(self.paths, result["migration_id"])
            self.assertIsNone(self.index_row())

    def test_invalid_destination_model_does_not_publish(self):
        self.apply(dest="claude")
        self.toml.unlink()
        self.assertEqual(self.plan("claude", "codex2")["status"], "UNSUPPORTED")
        for text in (
            "",
            'model = " "',
            "model = 1",
            'model = "x"\nmodel_provider = ""',
            'model = "x"\nmodel_provider = "unknown"',
            'model = "missing',
            '[model_providers.x]\nmodel = "nested"',
        ):
            self.toml.write_text(text)
            self.assertEqual(self.plan("claude", "codex2")["status"], "UNSUPPORTED")
            with self.assertRaises(UnsupportedError):
                self.apply("claude", "codex2")
        self.assertFalse(self.files(self.home2))
        self.assertIsNone(self.index_row())

    def test_verify_rejects_damaged_thread_and_rollback_refuses_changed_index(self):
        self.apply(dest="grok")
        result = self.apply("grok", "codex2")
        with sqlite3.connect(self.state) as db:
            db.execute("UPDATE threads SET model_provider = '', model = NULL")
        with self.assertRaises(IntegrityError):
            migration.verify_destination(self.paths, "codex2", SESSION_A)
        self.assertEqual(plan_rollback(self.paths, result["migration_id"])["status"], "BLOCKED")
        with self.assertRaises(BlockedError):
            apply_rollback(self.paths, result["migration_id"])
        self.assertTrue(self.files(self.home2))

    def test_incomplete_writer_is_rejected_before_publishing(self):
        self.apply(dest="grok")
        writer = bridge.codex_records

        def broken(*args):
            for record in writer(*args):
                if record["type"] == "session_meta":
                    del record["payload"]["model_provider"]
                yield record

        with patch.object(bridge, "codex_records", broken), self.assertRaises(IntegrityError):
            self.apply("grok", "codex2")
        self.assertFalse(self.files(self.home2))
        self.assertIsNone(self.index_row())

    def test_import_interrupted_before_index_commit(self):
        self.apply(dest="claude")
        self.kill_at(migration, "_verify_files", lambda: self.apply("claude", "codex2"))
        self.assertIsNone(self.index_row())
        self.assertTrue(self.files(self.home2))
        manifest = next(m for m in self.manifests() if m["destination_profile"] == "codex2")
        apply_rollback(self.paths, manifest["migration_id"])
        self.assertFalse(self.files(self.home2))
        self.apply("claude", "codex2")
        self.assertEqual(self.index_row(), ("openai", "target", "high"))

    def test_import_fast_forward_keeps_local_settings(self):
        self.apply(dest="claude")
        self.apply("claude", "codex2")
        self.toml.write_text('model = "different-default"')
        path = self.files(self.home2)[0]
        before = path.read_bytes()
        self.add_claude("subsequent question")
        result = self.apply("claude", "codex2")
        self.assertTrue(path.read_bytes().startswith(before))
        self.assertEqual(self.index_row(), ("openai", "target", "high"))
        self.assertEqual(self.plan("codex2", "claude")["status"], "ALREADY_SYNCED")
        apply_rollback(self.paths, result["migration_id"])
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.index_row(), ("openai", "target", "high"))

    def test_import_rollback_rejects_mismatched_manifest_path(self):
        self.apply(dest="claude")
        result = self.apply("claude", "codex2")
        migration_id = result["migration_id"]
        file = self.paths.migration_dir / f"{migration_id}.json"
        manifest = json.loads(file.read_text())
        manifest["codex_index"]["selected"][0] = str(self.source)
        file.write_text(json.dumps(manifest))
        with self.assertRaises(IntegrityError):
            apply_rollback(self.paths, migration_id)
        self.assertEqual(self.index_row(), ("openai", "target", "high"))
        self.assertTrue(self.files(self.home2))

    def test_legacy_import_repair_is_reversible(self):
        self.apply(dest="claude")
        result = self.apply("claude", "codex2")
        path = Path(result["created_files"][0])
        records = [json.loads(line) for line in path.read_text().splitlines()]
        records = [r for r in records if r["type"] != "turn_context"]
        for key in ("model_provider", "history_mode"):
            del records[0]["payload"][key]
        path.write_text(
            "".join(json.dumps(r | dict(ordinal=i)) + "\n" for i, r in enumerate(records))
        )
        before = path.read_bytes()
        with sqlite3.connect(self.state) as db:
            db.execute(
                "UPDATE threads SET model_provider = '', model = NULL, reasoning_effort = NULL"
            )
        with self.assertRaises(IntegrityError):
            migration.verify_destination(self.paths, "codex2", SESSION_A)
        self.assertEqual(self.plan("claude", "codex2")["status"], "FAST_FORWARD")
        result = self.apply("claude", "codex2")
        self.assertEqual(self.index_row(), ("openai", "target", "high"))
        self.assertEqual(self.apply("claude", "codex2")["status"], "ALREADY_SYNCED")
        apply_rollback(self.paths, result["migration_id"])
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.index_row(), ("", None, None))

    def test_all_routes_and_rollback(self):
        for dest in ("claude", "grok"):
            plan = self.plan(dest=dest)
            self.assertEqual(plan["status"], "READY", plan)
            self.assertNotIn("original answer", json.dumps(plan))
        self.assertFalse(self.paths.state_dir.exists())
        self.apply(dest="claude")
        self.add_claude("new question")
        self.apply("claude", "grok")
        self.assertEqual(self.plan("grok", "claude")["status"], "ALREADY_SYNCED")
        self.assertEqual(self.plan("codex1", "grok")["status"], "DESTINATION_NEWER")
        with self.assertRaises(BlockedError):
            self.apply("codex1", "grok")
        self.apply("grok", "codex2")
        original = self.source.read_bytes()
        result = self.apply("grok", "codex1")
        self.assertTrue(self.source.read_bytes().startswith(original))
        self.assertEqual(self.plan("codex1", "claude")["status"], "ALREADY_SYNCED")
        apply_rollback(self.paths, result["migration_id"])
        self.assertEqual(self.source.read_bytes(), original)
        before = self.snapshot(self.grok)
        self.add_claude("next")
        result = self.apply("claude", "grok")
        self.assertEqual(result["mode"], "fast_forward")
        self.assertEqual(len(result["backup_references"]), 2)
        self.assertEqual(self.apply("claude", "grok")["changed"], False)
        self.assertEqual(
            apply_rollback(self.paths, result["migration_id"])["status"], "ROLLED_BACK"
        )
        self.assertEqual(self.snapshot(self.grok), before)
        self.assertNotIn("original answer", json.dumps(self.manifests()))

    def test_claude_native_keeps_tool_bytes_and_detects_divergence(self):
        self.apply(dest="claude")
        source = self.add_claude([dict(type="tool_result", content="do not replay")])
        result = self.apply("claude", "claude2")
        dest = Path(result["created_files"][0])
        self.assertEqual(source.read_bytes(), dest.read_bytes())
        self.add_claude("reverse", self.other)
        self.apply("claude2", "claude")
        self.assertEqual(source.read_bytes(), dest.read_bytes())
        self.add_claude("a")
        self.add_claude("b", self.other)
        self.assertEqual(self.plan("claude", "claude2")["status"], "CONFLICT")
        self.apply("claude", "codex2")
        self.assertNotIn(b"do not replay", self.files(self.home2)[0].read_bytes())

    def test_cross_format_conflict_and_changed_rollback(self):
        result = self.apply(dest="claude")
        self.add_claude("right")
        self.append(self.source, "left")
        plan = self.plan(dest="claude")
        self.assertEqual(
            (
                plan["status"],
                plan["common_messages"],
                plan["source_only"],
                plan["destination_only"],
            ),
            ("CONFLICT", 2, 1, 1),
        )
        with self.assertRaises(BlockedError):
            self.apply(dest="claude")
        with self.assertRaises(BlockedError):
            apply_rollback(self.paths, result["migration_id"])

    def test_grok_copy_rollback_and_corruption(self):
        result = self.apply(dest="grok")
        self.assertEqual(len(list_sessions(self.profile("grok"), cwd=str(self.workspace))), 1)
        self.assertEqual(list_sessions(self.profile("grok"), cwd="/"), [])
        for f in result["created_files"]:
            self.assertEqual(Path(f).stat().st_mode & 0o777, 0o600)
        apply_rollback(self.paths, result["migration_id"])
        self.assertFalse(self.snapshot(self.grok))
        result = self.apply(dest="grok")
        with sqlite3.connect(result["created_files"][0]) as db:
            db.execute("DELETE FROM cursorDiskKV")
        with self.assertRaises(IntegrityError):
            load_session(self.profile("grok"), SESSION_A)
        self.assertEqual(list_sessions(self.profile("grok"))[0].classification, "unreadable")
        self.assertEqual(plan_rollback(self.paths, result["migration_id"])["status"], "BLOCKED")

    def test_crash_between_grok_files_can_be_undone(self):
        self.kill_at(migration, "_publish", lambda: self.apply(dest="grok"), occurrence=2)
        (manifest,) = self.manifests()
        apply_rollback(self.paths, manifest["migration_id"])
        self.assertFalse(self.snapshot(self.grok))
        self.apply(dest="grok")

    def test_unsafe_paths_and_duplicate_sessions(self):
        projects = self.claude / "projects"
        projects.symlink_to(self.workspace)
        self.assertEqual(self.plan(dest="claude")["status"], "BLOCKED")
        projects.unlink()
        result = self.apply(dest="claude")
        other = projects / "other" / f"{SESSION_A}.jsonl"
        other.parent.mkdir()
        other.write_bytes(Path(result["created_files"][0]).read_bytes())
        self.assertEqual(self.plan("claude", "grok")["status"], "BLOCKED")
        other.unlink()
        (self.grok / "agent-host").symlink_to(self.workspace)
        with self.assertRaises(BlockedError):
            self.apply("claude", "grok")
        self.assertFalse(list(self.workspace.iterdir()))

    def test_profiles_discovery_and_aliases(self):
        alias = self.root / "aliases"
        alias.write_text(
            f"alias work='CLAUDE_CONFIG_DIR={self.other} claude'\nalias bad='GROK_HOME=/tmp claude'"
        )
        self.config.write_text(json.dumps(dict(alias_file=str(alias))))
        found = {p.name: p for p in list_profiles(self.paths, self.root)}
        self.assertEqual(found["work"].tool, "claude")
        self.assertTrue(found["work"].alias_matches)
        self.assertEqual(found["grok"].home, str(self.grok))
        self.assertNotIn("bad", found)
        self.config.write_text(
            json.dumps(dict(profiles=dict(bad=dict(claude_config_dir="/tmp", codex_home="/tmp"))))
        )
        with self.assertRaises(UsageError):
            self.profile("bad")

    def test_native_locks_and_pending_wal(self):
        with self.writer_lock(self.home1):
            self.assertEqual(self.plan(dest="claude")["status"], "BLOCKED")
            with self.assertRaises(BlockedError):
                self.apply(dest="claude")
        result = self.apply(dest="claude")
        active = self.claude / "sessions" / "live.json"
        active.parent.mkdir()
        active.write_text(json.dumps(dict(sessionId=SESSION_A, pid=os.getpid())))
        self.assertEqual(self.plan("claude", "grok")["status"], "BLOCKED")
        self.assertEqual(plan_rollback(self.paths, result["migration_id"])["status"], "BLOCKED")
        active.unlink()
        db = self.apply(dest="grok")["created_files"][0]
        Path(db + "-wal").write_bytes(b"pending")
        self.assertEqual(self.plan("claude", "grok")["status"], "BLOCKED")
        self.assertEqual(self.plan("grok", "claude")["status"], "BLOCKED")

    def test_compressed_source_and_unsupported_version(self):
        compress(self.source)
        self.apply(dest="claude")
        (self.codex.parent / "grok").write_text("#!/bin/sh\necho grok 99.1.1\n")
        self.assertEqual(self.plan("claude", "grok")["status"], "UNSUPPORTED")
        with self.assertRaises(UnsupportedError):
            self.apply("claude", "grok")

    def test_failed_verification_never_publishes(self):
        with patch.object(bridge.claude, "encode", return_value=[]):
            with self.assertRaises(IntegrityError):
                self.apply(dest="claude")
        self.assertFalse(self.snapshot(self.claude))

    def test_grok_continues_interrupted_reply(self):
        self.apply(dest="grok")
        self.append(self.source, "late completion", "agent_message")
        self.assertEqual(self.apply(dest="grok")["mode"], "fast_forward")
        self.assertEqual(self.plan("grok", "codex1")["status"], "ALREADY_SYNCED")

    def test_compressed_destination_and_rollback(self):
        self.apply(dest="claude")
        self.add_claude("more work")
        packed = compress(self.source)
        before = packed.read_bytes()
        result = self.apply("claude", "codex1")
        self.assertFalse(packed.exists())
        self.assertIn(b"more work", self.source.read_bytes())
        apply_rollback(self.paths, result["migration_id"])
        self.assertEqual(packed.read_bytes(), before)
        self.assertFalse(self.source.exists())

    def test_rewound_claude_uses_selected_chain(self):
        path = Path(self.apply(dest="claude")["created_files"][0])
        parent = json.loads(path.read_bytes().splitlines()[-1])["uuid"]
        self.add_claude("discarded")
        self.add_claude("active branch", parentUuid=parent)
        dest = Path(self.apply("claude", "codex2")["created_files"][0])
        self.assertNotIn(b"discarded", dest.read_bytes())
        self.assertIn(b"active branch", dest.read_bytes())

    def test_changed_source_after_conversion(self):
        original = migration._transfer

        def race(*args):
            self.append(self.source, "another turn")
            original(*args)

        with patch.object(migration, "_transfer", race), self.assertRaises(IntegrityError):
            self.apply(dest="claude")
        self.assertFalse(self.snapshot(self.claude))

    def test_cli_multi_tool_cycle(self):
        import subprocess
        import sys

        cli = Path(__file__).resolve().parents[2] / "codex-migrate"

        def call(*args):
            return json.loads(subprocess.check_output([sys.executable, "-B", cli, *args]))

        result = call("codex1", "claude", SESSION_A, "--apply")
        self.assertIn("CLAUDE_CONFIG_DIR=", result["resume_command"])
        self.assertEqual(call("inspect", "claude", SESSION_A)["uuid"], SESSION_A)
        self.assertEqual(call("list", "claude", "--cwd", self.workspace)[0]["uuid"], SESSION_A)
        self.assertEqual(call("verify", "claude", SESSION_A)["status"], "INTEGRITY_VERIFIED")
        result = call("claude", "grok", SESSION_A, "--apply")
        self.assertIn("GROK_HOME=", result["resume_command"])
        self.assertEqual(call("verify", "grok", SESSION_A)["status"], "INTEGRITY_VERIFIED")
        self.assertEqual(call("grok", "codex1", SESSION_A, "--dry-run")["status"], "ALREADY_SYNCED")
        self.assertEqual(
            call("rollback", result["migration_id"], "--apply")["status"], "ROLLED_BACK"
        )
        self.assertEqual(call("list", "grok"), [])

    def test_repeated_mixed_round_trips(self):
        for i in range(6):
            self.append(self.source, f"codex turn {i}")
            self.apply("codex1", "claude")
            self.add_claude(f"claude turn {i}")
            self.apply("claude", "grok")
            self.apply("grok", "codex1")
            plan = self.plan("codex1", "grok")
            self.assertEqual(plan["status"], "ALREADY_SYNCED")
            self.assertEqual(plan["common_messages"], 2 + (i + 1) * 2)

    def test_independent_import_keeps_native_destination_and_refuses_divergence(self):
        self.apply(dest="claude")
        self.add_claude("from claude")
        self.apply("claude", "codex2")
        before = self.source.read_bytes()
        result = self.apply("codex2", "codex1")
        self.assertEqual(result["comparison"], "visible_messages")
        self.assertTrue(self.source.read_bytes().startswith(before))
        self.assertEqual(self.plan("codex1", "codex2")["status"], "ALREADY_SYNCED")
        self.append(self.source, "left")
        self.append(self.files(self.home2)[0], "right")
        self.assertEqual(self.plan("codex2", "codex1")["status"], "CONFLICT")
        with self.assertRaises(BlockedError):
            self.apply("codex2", "codex1")

    def test_same_native_lineage_requires_native_prefix(self):
        self.apply(dest="claude")
        self.apply("claude", "codex2")
        imported = self.files(self.home2)[0]
        self.source.write_bytes(imported.read_bytes())
        self.write(
            self.source, dict(type="response_item", payload=dict(type="function_call", name="one"))
        )
        self.write(
            imported, dict(type="response_item", payload=dict(type="function_call", name="two"))
        )
        self.assertEqual(self.plan("codex1", "codex2")["status"], "CONFLICT")
