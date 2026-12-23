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
from .tui import chat, compact

CLAUDE_DEFAULT = "claude-opus-5-6"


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

    def check_context(self, model, *texts):
        def matches(req):
            data = json.dumps(req, ensure_ascii=False)
            cursor = 0
            for text in texts:
                pos = data.find(text, cursor)
                if pos < 0:
                    return False
                cursor = pos + len(text)
            return True

        found = {req.model for req in self.model.requests if matches(req.items)}
        self.assertEqual(found, {model}, "unexpected model or missing ordered context")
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
        self.start_codex()
        self.migrate("codex", "claude", "READY")
        self.model.requests.clear()
        self.ask_claude(self.claude, "second claude")
        self.check_context(CLAUDE_DEFAULT, "first codex", "answer to first codex", "second claude")
        self.migrate("claude", "grok", "READY")
        self.ask_grok("third grok")
        self.check_context("mock", "first codex", "Claude reply", "third grok")
        self.migrate("grok", "codex", "FAST_FORWARD")
        with AppServer(self.codex, self.cwd) as server:
            server.call("thread/resume", threadId=self.uuid)
            server.ask(self.uuid, "fourth codex")
        self.check_context(
            "mock-model",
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
            "mock", "first codex", "second claude", "third grok", "fourth codex", "fifth grok"
        )
        self.migrate("grok", "claude", "FAST_FORWARD")

        self.ask_claude(self.claude, "sixth claude")
        self.check_context(CLAUDE_DEFAULT, "fourth codex", "fifth grok", "sixth claude")
        self.migrate("claude", "codex", "FAST_FORWARD")

    def claude_env(self, home):
        return dict(
            CLAUDE_CONFIG_DIR=str(home),
            ANTHROPIC_API_KEY="synthetic",
            ANTHROPIC_BASE_URL=self.model.url[:-3],
            CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
        )

    def ask_claude(self, home, prompt, new=False, model=None):
        out = self.invoke(
            [
                "claude",
                "--session-id" if new else "--resume",
                self.uuid,
                *(["--model", model] if model else []),
                "--tools",
                "",
                "-p",
                prompt,
            ],
            **self.claude_env(home),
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
        self.check_context(
            "mock-model", "seed from claude", "Claude reply", "second profile", "fresh codex"
        )
        self.migrate("codex", "claude2", "FAST_FORWARD")
        self.ask_claude(self.other, "back in claude")
        self.check_context(
            CLAUDE_DEFAULT, "seed from claude", "second profile", "fresh codex", "back in claude"
        )

    def ask_grok(self, prompt, new=False):
        result = self.invoke(
            [
                "grok",
                "--no-memory",
                "--no-subagents",
                *(["-m", "mock", "-s"] if new else ["-r"]),
                self.uuid,
                "-p",
                prompt,
            ],
            GROK_HOME=str(self.grok),
        )
        self.assertIn("Grok reply", result)

    def test_claude_import_resumes_after_native_codex_copy(self):
        self.uuid = str(uuid.uuid4())
        self.ask_claude(self.claude, "seed from claude", new=True)
        self.migrate("claude", "codex", "READY")
        self.migrate("codex", "codex2", "READY")
        plan = plan_migration(self.paths, "claude", "codex2", self.uuid)
        self.assertEqual(plan["status"], "ALREADY_SYNCED")
        self.model.requests.clear()
        with AppServer(self.codex2, self.cwd) as server:
            server.call("thread/resume", threadId=self.uuid)
            server.ask(self.uuid, "after native copy")
        self.check_context("mock-model", "seed from claude", "Claude reply", "after native copy")
        self.migrate("codex2", "claude", "FAST_FORWARD")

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
        self.check_context("mock", "origin grok", "from claude", "Claude reply", "return grok")
        self.migrate("grok", "codex", "READY")
        with AppServer(self.codex, self.cwd) as server:
            server.call("thread/resume", threadId=self.uuid)
            server.ask(self.uuid, "cold codex")
        self.check_context("mock-model", "origin grok", "from claude", "return grok", "cold codex")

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
            "mock-model",
            "original question",
            "another question",
            "independent codex",
            "back at origin",
        )
        self.migrate("codex", "claude2", "READY")
        self.ask_claude(self.other, "independent claude")
        self.migrate("claude2", "claude", "FAST_FORWARD")
        self.model.requests.clear()
        self.ask_claude(self.claude, "last question")
        self.check_context(
            CLAUDE_DEFAULT,
            "original question",
            "another question",
            "independent codex",
            "back at origin",
            "independent claude",
            "last question",
        )

    def check_tui(self, args, env, model, reply, *history):
        self.model.requests.clear()
        prompt = "nextprompt"
        ready = "shortcuts" if args[0] == "codex" else history[-1]
        screen = chat(args, self.cwd, env, ready, prompt, reply)
        self.check_context(model, *history, prompt)
        for warning in (
            "could not be restored",
            "no matching model",
            "model not found",
            "unknown model",
            "model is not available",
            "using the default model instead",
        ):
            self.assertFalse(compact(warning) in screen, f"{args[0]} displayed {warning}")
        if compact("opened on") in screen or compact("wasn't recorded") in screen:
            self.assertEqual(args[0], "grok")
            self.assertTrue(
                compact(f"Opened on {model}:") in screen
                or compact(f"wasn't recorded, so it continues on {model}.") in screen,
                "Grok notice did not name the default model",
            )

    def start_codex(self):
        with AppServer(self.codex, self.cwd) as server:
            self.uuid = server.call("thread/start", cwd=str(self.cwd))["thread"]["id"]
            server.ask(self.uuid, "first codex")

    def resume_claude(self, model, *history):
        path = self.claude / ".claude.json"
        config = json.loads(path.read_text()) if path.exists() else {}
        config.update(
            hasCompletedOnboarding=True,
            theme="dark",
            customApiKeyResponses=dict(approved=["synthetic"], rejected=[]),
        )
        config.setdefault("projects", {})[str(self.cwd)] = dict(
            hasTrustDialogAccepted=True, hasCompletedProjectOnboarding=True
        )
        path.write_text(json.dumps(config))
        self.check_tui(
            ["claude", "--resume", self.uuid],
            self.claude_env(self.claude),
            model,
            "Claude reply",
            *history,
        )

    def resume_codex(self, source, *history):
        self.migrate(source, "codex", "READY")
        with (self.codex / "config.toml").open("a") as config:
            config.write(f'\n[projects."{self.cwd}"]\ntrust_level = "trusted"\n')
        self.check_tui(
            ["codex", "resume", self.uuid, "--no-daemon"],
            dict(CODEX_HOME=str(self.codex)),
            "mock-model",
            "answer to nextprompt",
            *history,
        )

    def test_codex_to_claude_tui(self):
        self.start_codex()
        self.migrate("codex", "claude", "READY")
        self.resume_claude(CLAUDE_DEFAULT, "first codex", "answer to first codex")

    def test_claude_to_codex_tui(self):
        self.uuid = str(uuid.uuid4())
        self.ask_claude(self.claude, "seed from claude", new=True)
        self.resume_codex("claude", "seed from claude", "Claude reply")

    def test_grok_to_codex_tui(self):
        self.uuid = str(uuid.uuid4())
        self.ask_grok("origin grok", new=True)
        self.resume_codex("grok", "origin grok", "Grok reply")

    def test_codex_to_grok_tui(self):
        self.start_codex()
        self.migrate("codex", "grok", "READY")
        self.check_tui(
            ["grok", "--no-memory", "-r", self.uuid],
            dict(GROK_HOME=str(self.grok)),
            "mock",
            "Grok reply",
            f"Workspace Path: {self.cwd}",
            "first codex",
            "answer to first codex",
        )

    def test_return_to_claude_tui_keeps_model(self):
        self.uuid = str(uuid.uuid4())
        model = "claude-haiku-5-5"
        self.ask_claude(self.claude, "seed from claude", new=True, model=model)
        self.migrate("claude", "codex", "READY")
        with AppServer(self.codex, self.cwd) as server:
            server.call("thread/resume", threadId=self.uuid)
            server.ask(self.uuid, "first codex")
        self.migrate("codex", "claude", "FAST_FORWARD")
        self.resume_claude(
            model, "seed from claude", "Claude reply", "first codex", "answer to first codex"
        )
