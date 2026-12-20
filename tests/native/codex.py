from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
from pathlib import Path

CONFIG = """model = "mock-model"
model_provider = "mock"
approval_policy = "never"
sandbox_mode = "danger-full-access"
thread_unload_delay_secs = 1
[model_providers.mock]
name = "mock"
base_url = "{url}"
env_key = "MOCK_KEY"
wire_api = "responses"
"""


class CodexError(Exception):
    pass


class AppServer:
    def __init__(self, home: Path, cwd: Path) -> None:
        self._process = subprocess.Popen(
            ["codex", "app-server"],
            env=os.environ | {"CODEX_HOME": str(home)},
            cwd=cwd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        self._messages: queue.Queue = queue.Queue()
        threading.Thread(target=self._pump, daemon=True).start()
        self._next_id = 0
        self.call(
            "initialize",
            clientInfo={"name": "harness", "title": "harness", "version": "0"},
            capabilities={"experimentalApi": True},
        )
        self._write({"method": "initialized"})

    def __enter__(self) -> AppServer:
        return self

    def __exit__(self, *_: object) -> None:
        self._process.stdin.close()
        try:
            self._process.wait(15)
        except subprocess.TimeoutExpired:
            self.kill()
        self._process.stdout.close()

    def kill(self) -> None:
        self._process.kill()
        self._process.wait()

    def _pump(self) -> None:
        for line in self._process.stdout:
            self._messages.put(json.loads(line))
        self._messages.put(None)

    def _write(self, message: dict) -> None:
        self._process.stdin.write(json.dumps(message) + "\n")
        self._process.stdin.flush()

    def _receive(self, matches) -> dict:
        while True:
            message = self._messages.get(timeout=40)
            if message is None:
                raise CodexError("app-server exited")
            if matches(message):
                return message

    def call(self, method: str, **params) -> dict:
        self._next_id += 1
        request_id = self._next_id
        self._write({"id": request_id, "method": method, "params": params})
        reply = self._receive(lambda item: item.get("id") == request_id and "method" not in item)
        if "error" in reply:
            raise CodexError(f"{method}: {reply['error']}")
        return reply["result"]

    def wait_for(self, method: str) -> dict:
        return self._receive(lambda item: item.get("method") == method)["params"]

    def ask(self, thread_id: str, prompt: str) -> None:
        self.call("turn/start", threadId=thread_id, input=[{"type": "text", "text": prompt}])
        self.wait_for("turn/completed")

    def turns(self, thread_id: str) -> list[dict]:
        found = []
        cursor = None
        while True:
            page = self.call(
                "thread/turns/list",
                threadId=thread_id,
                cursor=cursor,
                limit=50,
                sortDirection="asc",
                itemsView="full",
            )
            found += page["data"]
            cursor = page.get("nextCursor")
            if not cursor:
                return found


def write_home(home: Path, url: str) -> None:
    home.mkdir(mode=0o700, parents=True)
    (home / "config.toml").write_text(CONFIG.format(url=url), encoding="utf-8")
