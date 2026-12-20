import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from codex_migrate.migration import apply_migration, plan_migration
from codex_migrate.paths import runtime_paths

from .codex import AppServer, write_home
from .mock_model import MockModel


@unittest.skipUnless(
    os.environ.get("CODEX_MIGRATE_NATIVE") == "1"
    and shutil.which("grok")
    and shutil.which("claude"),
    "needs all three CLIs in sandbox",
)
class NativeBridge(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.model = MockModel()
        self.addCleanup(self.model.close)
        self.cwd = self.root / "app_test.v1"
        self.cwd.mkdir()
        self.codex = self.root / "codex"
        self.claude = self.root / "claude"
        self.grok = self.root / "grok"
        write_home(self.codex, self.model.url)
        self.claude.mkdir()
        self.grok.mkdir()
        (self.grok / "config.toml").write_text(f"""
[models]
default = "mock"
[model.mock]
model = "mock"
name = "Mock"
base_url = "{self.model.url}"
api_key = "synthetic"
""")
        profiles = {
            tool: dict(tool=tool, home=str(self.root / tool))
            for tool in ("grok", "claude", "codex")
        }
        self.codex2 = self.root / "codex2"
        write_home(self.codex2, self.model.url)
        profiles["codex2"] = dict(tool="codex", home=str(self.codex2))
        self.other = self.root / "claude2"
        self.other.mkdir()
        profiles["claude2"] = dict(tool="claude", home=str(self.other))
        config = self.root / "profiles.json"
        config.write_text(json.dumps(dict(profiles=profiles, discover_homes=False)))
        env = patch.dict(
            os.environ,
            CODEX_MIGRATE_CONFIG=str(config),
            CODEX_MIGRATE_STATE=str(self.root / "state"),
        )
        env.start()
        self.addCleanup(env.stop)
        self.paths = runtime_paths()

    def invoke(self, args, **env):
        result = subprocess.run(
            args, cwd=self.cwd, env=os.environ | env, text=True, capture_output=True, timeout=45
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def migrate(self, source, dest, status):
        plan = plan_migration(self.paths, source, dest, self.uuid)
        self.assertEqual(plan["status"], status, plan)
        result = apply_migration(self.paths, source, dest, self.uuid)
        self.assertEqual(result["status"], "INTEGRITY_VERIFIED")
        plan = plan_migration(self.paths, dest, source, self.uuid)
        self.assertEqual(plan["status"], "ALREADY_SYNCED", plan)

    def check_context(self, *texts):
        def matches(req):
            data = json.dumps(req, ensure_ascii=False)
            cursor = 0
            for text in texts:
                pos = data.find(text, cursor)
                if pos < 0:
                    return False
                cursor = pos + len(text)
            return True

        self.assertTrue(
            any(map(matches, self.model.requests)), [str(x)[-500:] for x in self.model.requests]
        )
        self.model.requests.clear()

    def check_openai_resume(self, source, dest, home, warm):
        (home / "config.toml").write_text(
            'model = "gpt-6.3-astra"\nmodel_reasoning_effort = "high"\n'
        )
        if warm:
            with AppServer(home, self.cwd) as server:
                server.call("thread/list", limit=1)
        cli = Path(__file__).resolve().parents[2] / "codex-migrate"

        def call(*args):
            return json.loads(self.invoke(["python3", "-B", str(cli), *args]))

        expected = ("openai", "gpt-6.3-astra", "high")

        def check_index():
            with sqlite3.connect(home / "state_5.sqlite") as db:
                row = db.execute(
                    "SELECT model_provider, model, reasoning_effort FROM threads WHERE id = ?",
                    (self.uuid,),
                ).fetchone()
            self.assertEqual(row, expected)

        result = call(source, dest, self.uuid, "--apply")
        self.assertEqual(result["status"], "INTEGRITY_VERIFIED")
        check_index()
        self.assertEqual(call("verify", dest, self.uuid)["status"], "INTEGRITY_VERIFIED")
        for rebuild in (False, True):
            if rebuild:
                with sqlite3.connect(home / "state_5.sqlite") as db:
                    db.execute("DELETE FROM threads WHERE id = ?", (self.uuid,))
            with AppServer(home, self.cwd) as server:
                result = server.call("thread/resume", threadId=self.uuid)
                for obj in (result, result["thread"]):
                    self.assertFalse(obj.get("providerError"))
                    self.assertEqual(
                        (obj["modelProvider"], obj["model"], obj["reasoningEffort"]), expected
                    )
                self.assertEqual(len(server.turns(self.uuid)), 1)
            check_index()
        info = call("inspect", dest, self.uuid)
        self.assertEqual(
            (info["model_provider"], info["model"], info["reasoning_effort"]), expected
        )
        self.assertEqual(call("verify", dest, self.uuid)["status"], "INTEGRITY_VERIFIED")

    def test_openai_grok_initialized_home(self):
        self.uuid = str(uuid.uuid4())
        self.ask_grok("origin grok", new=True)
        self.check_openai_resume("grok", "codex", self.codex, warm=True)

    def test_openai_claude_fresh_home(self):
        self.uuid = str(uuid.uuid4())
        self.ask_claude(self.claude, "seed from claude", new=True)
        self.check_openai_resume("claude", "codex2", self.codex2, warm=False)

    def test_mixed_round_trip(self):
        with AppServer(self.codex, self.cwd) as server:
            self.uuid = server.call("thread/start", cwd=str(self.cwd))["thread"]["id"]
            server.ask(self.uuid, "first codex")
        self.migrate("codex", "claude", "READY")
        self.model.requests.clear()
        self.ask_claude(self.claude, "second claude")
        self.check_context("first codex", "answer to first codex", "second claude")
        self.migrate("claude", "grok", "READY")
        self.ask_grok("third grok")
        self.check_context("first codex", "Claude reply", "third grok")
        self.migrate("grok", "codex", "FAST_FORWARD")
        with AppServer(self.codex, self.cwd) as server:
            server.call("thread/resume", threadId=self.uuid)
            server.ask(self.uuid, "fourth codex")
        self.check_context(
            "first codex",
            "second claude",
            "Claude reply",
            "third grok",
            "Grok reply",
            "fourth codex",
        )
        self.migrate("codex", "grok", "FAST_FORWARD")
        self.ask_grok("fifth grok")
        self.check_context(
            "first codex", "second claude", "third grok", "fourth codex", "fifth grok"
        )
        self.migrate("grok", "claude", "FAST_FORWARD")

        self.ask_claude(self.claude, "sixth claude")
        self.check_context("fourth codex", "fifth grok", "sixth claude")
        self.migrate("claude", "codex", "FAST_FORWARD")

    def ask_claude(self, home, prompt, new=False):
        out = self.invoke(
            [
                "claude",
                "--session-id" if new else "--resume",
                self.uuid,
                "--tools",
                "",
                "-p",
                prompt,
            ],
            CLAUDE_CONFIG_DIR=str(home),
            ANTHROPIC_API_KEY="synthetic",
            ANTHROPIC_BASE_URL=self.model.url[:-3],
            CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
        )
        self.assertIn("Claude reply", out)

    def test_claude_profiles_and_cold_codex(self):
        self.uuid = str(uuid.uuid4())
        self.ask_claude(self.claude, "seed from claude", new=True)
        self.migrate("claude", "claude2", "READY")
        self.ask_claude(self.other, "second profile")
        self.migrate("claude2", "claude", "FAST_FORWARD")
        self.migrate("claude", "codex", "READY")
        self.model.requests.clear()
        with AppServer(self.codex, self.cwd) as server:
            server.call("thread/resume", threadId=self.uuid)
            turns = server.turns(self.uuid)
            self.assertEqual(len(turns), 2, turns)
            server.ask(self.uuid, "fresh codex")
        self.check_context("seed from claude", "Claude reply", "second profile", "fresh codex")
        self.migrate("codex", "claude2", "FAST_FORWARD")
        self.ask_claude(self.other, "back in claude")
        self.check_context("seed from claude", "second profile", "fresh codex", "back in claude")

    def ask_grok(self, prompt, new=False):
        result = self.invoke(
            [
                "grok",
                "--no-memory",
                "--no-subagents",
                "-m",
                "mock",
                "-s" if new else "-r",
                self.uuid,
                "-p",
                prompt,
            ],
            GROK_HOME=str(self.grok),
        )
        self.assertIn("Grok reply", result)

    def test_native_grok_return_and_export(self):
        self.uuid = str(uuid.uuid4())
        self.ask_grok("origin grok", new=True)
        self.migrate("grok", "claude", "READY")
        self.ask_claude(self.claude, "from claude")
        self.migrate("claude", "grok", "FAST_FORWARD")
        exported = self.invoke(["grok", "export", self.uuid], GROK_HOME=str(self.grok))
        for message in ("origin grok", "Grok reply", "from claude", "Claude reply"):
            self.assertIn(message, exported)
        self.model.requests.clear()
        self.ask_grok("return grok")
        self.check_context("origin grok", "from claude", "Claude reply", "return grok")
        self.migrate("grok", "codex", "READY")
        with AppServer(self.codex, self.cwd) as server:
            server.call("thread/resume", threadId=self.uuid)
            server.ask(self.uuid, "cold codex")
        self.check_context("origin grok", "from claude", "return grok", "cold codex")

    def test_return_from_an_independently_imported_profile(self):
        with AppServer(self.codex, self.cwd) as server:
            self.uuid = server.call("thread/start", cwd=str(self.cwd))["thread"]["id"]
            server.ask(self.uuid, "original question")
        self.migrate("codex", "claude", "READY")
        self.ask_claude(self.claude, "another question")
        self.migrate("claude", "codex2", "READY")
        with AppServer(self.codex2, self.cwd) as server:
            server.call("thread/resume", threadId=self.uuid)
            server.ask(self.uuid, "independent codex")
        self.migrate("codex2", "codex", "FAST_FORWARD")
        self.model.requests.clear()
        with AppServer(self.codex, self.cwd) as server:
            server.call("thread/resume", threadId=self.uuid)
            server.ask(self.uuid, "back at origin")
        self.check_context(
            "original question", "another question", "independent codex", "back at origin"
        )
        self.migrate("codex", "claude2", "READY")
        self.ask_claude(self.other, "independent claude")
        self.migrate("claude2", "claude", "FAST_FORWARD")
        self.model.requests.clear()
        self.ask_claude(self.claude, "last question")
        self.check_context(
            "original question",
            "another question",
            "independent codex",
            "back at origin",
            "independent claude",
            "last question",
        )
