from __future__ import annotations

import json
import re
from pathlib import Path

from .errors import IntegrityError, UnsupportedError
from .session import SessionInfo
from .transcript import Message, Transcript, content_text, records


def project_name(cwd: str) -> str:
    name = re.sub("[^A-Za-z0-9]", "-", cwd)
    if len(name) > 200:
        raise UnsupportedError("Claude project path requires a hashed directory")
    return name


def active(home: Path, uuid: str) -> bool:
    directory = home / "sessions"
    if directory.is_symlink():
        return True
    for file in directory.glob("*.json"):
        if file.is_symlink() or not file.is_file():
            continue
        try:
            data = json.loads(file.read_bytes())
            if data.get("sessionId") == uuid and Path(f"/proc/{int(data['pid'])}").exists():
                return True
        except (ValueError, KeyError, AttributeError, TypeError, OSError):
            continue
    return False


def read(info: SessionInfo, path: Path) -> Transcript:
    transcript = Transcript(info, path)
    chain = {}
    for record in records(path):
        kind = record.get("type")
        if record.get("isSidechain"):
            continue
        if kind == "custom-title":
            info.title = record.get("customTitle")
        if kind in ("user", "assistant", "system", "attachment") and record.get("uuid"):
            parent = record.get("parentUuid")
            if parent and parent not in chain:
                raise UnsupportedError("Claude message parent is missing")
            if not parent and record.get("subtype") == "compact_boundary":
                parent = transcript.parent
            chain[record["uuid"]] = (parent, None)
            transcript.parent = record["uuid"]
        if kind not in ("user", "assistant"):
            continue
        if not record.get("uuid"):
            raise IntegrityError("Claude message has no UUID")
        if record.get("sessionId", info.uuid) != info.uuid:
            raise IntegrityError("Claude sessionId does not match filename")
        message = record.get("message")
        if not isinstance(message, dict) or message.get("role") != kind:
            raise IntegrityError("invalid Claude message")
        stamp = record.get("timestamp")
        info.cwd = info.cwd or record.get("cwd")
        info.created = info.created or stamp
        info.updated = stamp
        info.model = message.get("model") or info.model
        info.cli_version = record.get("version") or info.cli_version
        if record.get("isCompactSummary"):
            info.compaction = "summary"
        elif not record.get("isMeta"):
            text = content_text(message.get("content"))
            if text.strip():
                chain[transcript.parent] = (parent, Message(kind, text, stamp))
    cursor = transcript.parent
    active_ids = set()
    selected = []
    while cursor:
        if cursor in active_ids:
            raise IntegrityError("circular Claude message lineage")
        active_ids.add(cursor)
        cursor, entry = chain[cursor]
        if entry:
            selected.append(entry)
    transcript.messages = selected[::-1]
    return transcript


def encode(source: Transcript, current: Transcript | None):
    parent = current.parent if current else None
    start = len(current.messages) if current else 0
    for i in range(start, len(source.messages)):
        msg = source.messages[i]
        mid = source.identifier(i, "claude")
        message = dict(role=msg.role, content=msg.text)
        if msg.role == "assistant":
            message.update(
                id="msg_" + mid,
                model="imported",
                type="message",
                content=[dict(type="text", text=msg.text)],
                stop_reason="end_turn",
                stop_sequence=None,
                usage=dict(input_tokens=0, output_tokens=0),
            )
        yield dict(
            parentUuid=parent,
            isSidechain=False,
            type=msg.role,
            message=message,
            uuid=mid,
            timestamp=msg.timestamp,
            cwd=source.info.cwd,
            sessionId=source.info.uuid,
            userType="external",
        )
        parent = mid
