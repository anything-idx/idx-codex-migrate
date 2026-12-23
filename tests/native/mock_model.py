from __future__ import annotations

import itertools
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import NamedTuple

MODELS = {"mock-model", "second-model", "mock", "claude-opus-5-6", "claude-haiku-5-5"}

USAGE = {
    "input_tokens": 10,
    "input_tokens_details": {"cached_tokens": 0},
    "output_tokens": 5,
    "output_tokens_details": {"reasoning_tokens": 0},
    "total_tokens": 15,
}


def message_texts(items: list[dict], role: str) -> list[str]:
    return [
        part.get("text", "")
        for item in items
        if item.get("type") == "message" and item.get("role") == role
        for part in item.get("content") or []
    ]


class Request(NamedTuple):
    model: str
    items: list[dict]


class MockModel:
    def __init__(self) -> None:
        self.requests: list[Request] = []
        self.stalled = threading.Event()
        self.release = threading.Event()
        self._ids = itertools.count(1)
        model = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_: object) -> None:
                return

            def do_GET(self) -> None:
                self._send("application/json", b'{"models":[],"data":[]}')

            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                name = body.get("model", "")
                items = body.get("messages", body.get("input")) or []
                model.requests.append(Request(name, items))
                if name not in MODELS:
                    error = dict(type="not_found_error", code="not_found", message="Unknown model")
                    self._send("application/json", json.dumps(dict(error=error)).encode(), 404)
                    return
                if "messages" in body:
                    self._send("text/event-stream", chat_answer("completions" in self.path, name))
                else:
                    self._send("text/event-stream", model.answer(items))

            def _send(self, kind: str, payload: bytes, status: int = 200) -> None:
                try:
                    self.send_response(status)
                    self.send_header("content-type", kind)
                    self.send_header("content-length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                except (BrokenPipeError, ConnectionResetError):
                    return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_port}/v1"

    def close(self) -> None:
        self.release.set()
        self._server.shutdown()
        self._server.server_close()

    def answer(self, items: list[dict]) -> bytes:
        number = next(self._ids)
        last = items[-1] if items else {}
        prompt = (message_texts(items, "user") or [""])[-1]
        if "STALL" in prompt:
            self.stalled.set()
            self.release.wait(60)
        if "RUNTOOL" in prompt and last.get("type") == "message":
            output = {
                "type": "function_call",
                "id": f"fc_{number}",
                "call_id": f"call_{number}",
                "name": "exec_command",
                "arguments": json.dumps({"cmd": f"echo tool-output-{number}"}),
            }
        else:
            output = {
                "type": "message",
                "id": f"msg_{number}",
                "role": "assistant",
                "content": [
                    {"type": "output_text", "text": f"answer to {prompt[:80]}", "annotations": []}
                ],
            }
        response = {"id": f"resp_{number}"}
        events = (
            {"type": "response.created", "response": response},
            {"type": "response.output_item.done", "output_index": 0, "item": output},
            {"type": "response.completed", "response": response | {"usage": USAGE}},
        )
        return "".join(
            f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events
        ).encode()


def chat_answer(grok: bool, name: str) -> bytes:
    if grok:
        chunks = [
            dict(index=0, delta=dict(role="assistant", content="Grok reply"), finish_reason=None),
            dict(index=0, delta={}, finish_reason="stop"),
        ]
        data = [
            dict(id="chatcmpl-x", object="chat.completion.chunk", model=name, choices=[c])
            for c in chunks
        ]
        return ("".join(f"data: {json.dumps(c)}\n\n" for c in data) + "data: [DONE]\n\n").encode()
    events = [
        dict(
            type="message_start",
            message=dict(
                id="msg_mock",
                type="message",
                role="assistant",
                model=name,
                content=[],
                stop_reason=None,
                stop_sequence=None,
                usage=dict(input_tokens=5, output_tokens=1),
            ),
        ),
        dict(type="content_block_start", index=0, content_block=dict(type="text", text="")),
        dict(
            type="content_block_delta", index=0, delta=dict(type="text_delta", text="Claude reply")
        ),
        dict(type="content_block_stop", index=0),
        dict(
            type="message_delta",
            delta=dict(stop_reason="end_turn", stop_sequence=None),
            usage=dict(output_tokens=2),
        ),
        dict(type="message_stop"),
    ]
    return "".join(
        f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events
    ).encode()
