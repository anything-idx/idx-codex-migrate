from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4, uuid5

from .errors import IntegrityError, UnsupportedError
from .rollout import open_rollout
from .security import UUID_RE
from .session import SessionInfo


@dataclass(frozen=True)
class Message:
    role: str
    text: str
    timestamp: str = field(compare=False)


@dataclass
class Transcript:
    info: SessionInfo
    path: Path
    messages: list[Message] = field(default_factory=list)
    parent: str | None = None
    ordinal: int = 0

    def add(self, role: str, text: str, timestamp: str) -> None:
        if isinstance(text, str) and text.strip():
            self.messages.append(Message(role, text, timestamp))

    def identifier(self, index: int, kind: str) -> str:
        return str(uuid5(UUID(self.info.uuid), f"{kind}/{index}"))


def timestamp(ms: int) -> str:
    return (
        datetime.fromtimestamp(ms / 1000, timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def milliseconds(value: str) -> int:
    return round(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1000)


def records(path: Path, limit: int | None = None):
    with open_rollout(path) as handle:
        size = 0
        for line, raw in enumerate(handle, 1):
            if size == limit:
                break
            size += len(raw)
            if not raw.strip():
                continue
            try:
                record = json.loads(raw)
            except ValueError as exc:
                raise IntegrityError(f"invalid JSON at {path.name}:{line}") from exc
            if not isinstance(record, dict):
                raise IntegrityError(f"expected object at {path.name}:{line}")
            yield record
        if limit is not None and limit != size:
            raise IntegrityError("history offset is outside a record boundary")


def content_text(content) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(
        part["text"]
        for part in content
        if isinstance(part, dict)
        and part.get("type") in ("text", "Text", "input_text", "output_text")
        and isinstance(part.get("text"), str)
    )


def independent_imports(source: Path, dest: Path) -> bool:
    def origin(path: Path):
        with open_rollout(path) as handle:
            try:
                header = json.loads(handle.readline())
            except ValueError:
                return None
        marker = header.get("codex_migrate_import_id") if isinstance(header, dict) else None
        if marker is not None and (not isinstance(marker, str) or not UUID_RE.fullmatch(marker)):
            raise IntegrityError("invalid import marker")
        return marker

    return origin(source) != origin(dest)


def append_records(path: Path, items) -> None:
    with path.open("a+b") as out:
        if out.tell():
            out.seek(-1, 2)
            if out.read() != b"\n":
                out.write(b"\n")
        new = out.tell() == 0
        for record in items:
            if new:
                record["codex_migrate_import_id"] = str(uuid4())
                new = False
            out.write(
                json.dumps(record, separators=(",", ":"), ensure_ascii=False).encode() + b"\n"
            )


def read_codex(info: SessionInfo, path: Path) -> Transcript:
    transcript = Transcript(info, path)
    segments = [(Path(a["path"]), a["end_byte_offset"]) for a in reversed(info.ancestors)]
    for segment, limit in [*segments, (path, None)]:
        pending = []
        events = []
        for record in records(segment, limit):
            if limit is None:
                transcript.ordinal = record.get("ordinal", transcript.ordinal) + 1
            kind, data = record.get("type"), record.get("payload")
            if not isinstance(data, dict):
                continue
            stamp = record.get("timestamp") or info.created
            event = data.get("type")
            if kind == "response_item" and event == "message":
                role = data.get("role")
                text = content_text(data.get("content"))
                if (
                    role in ("user", "assistant")
                    and text
                    and not text.startswith(("<environment_context>", "# AGENTS.md instructions"))
                ):
                    pending.append(Message(role, text, stamp))
            if kind != "event_msg":
                continue
            if event in ("task_started", "turn_started"):
                transcript.messages.extend(events or pending)
                events.clear()
                pending.clear()
            if event == "thread_rolled_back":
                raise UnsupportedError("legacy inline Codex rollback cannot be converted safely")
            if event == "item_completed":
                item = data.get("item", {})
                role = {"UserMessage": "user", "AgentMessage": "assistant"}.get(item.get("type"))
                text = content_text(item.get("content"))
            else:
                role = {"user_message": "user", "agent_message": "assistant"}.get(event)
                text = data.get("message")
            if role and isinstance(text, str) and text.strip():
                events.append(Message(role, text, stamp))
        transcript.messages.extend(events or pending)
    return transcript


def codex_records(source: Transcript, current: Transcript | None):
    info = source.info
    ordinal = current.ordinal if current else 0

    def emit(kind, payload):
        nonlocal ordinal
        ordinal += 1
        return dict(timestamp=stamp, ordinal=ordinal - 1, type=kind, payload=payload)

    if not current:
        stamp = info.created or source.messages[0].timestamp
        yield emit(
            "session_meta",
            dict(
                id=info.uuid,
                session_id=info.uuid,
                timestamp=stamp,
                cwd=info.cwd,
                originator="codex-migrate",
                cli_version="0.179.0",
                source="cli",
            ),
        )
    start = len(current.messages) if current else 0
    for i in range(start, len(source.messages)):
        msg = source.messages[i]
        stamp = msg.timestamp
        ms = milliseconds(stamp)
        user = msg.role == "user"
        if i == start or user:
            turn = source.identifier(i, "turn")
            yield emit("event_msg", dict(type="task_started", turn_id=turn, started_at=ms // 1000))
        mid = source.identifier(i, "message")
        content = dict(type="input_text" if user else "output_text", text=msg.text)
        yield emit("response_item", dict(type="message", id=mid, role=msg.role, content=[content]))
        block = (
            dict(type="text", text=msg.text, text_elements=[])
            if user
            else dict(type="Text", text=msg.text)
        )
        item = dict(type="UserMessage" if user else "AgentMessage", id=mid, content=[block])
        yield emit(
            "event_msg",
            dict(
                type="item_completed",
                item=item,
                thread_id=info.uuid,
                turn_id=turn,
                started_at_ms=ms,
                completed_at_ms=ms,
            ),
        )
        if i + 1 == len(source.messages) or source.messages[i + 1].role == "user":
            yield emit(
                "event_msg",
                dict(
                    type="task_complete",
                    turn_id=turn,
                    completed_at=ms // 1000,
                    last_agent_message=None if user else msg.text,
                ),
            )
