from __future__ import annotations

import json
import re
from pathlib import Path

from .errors import IntegrityError, UnsupportedError
from .session import SessionInfo
from .transcript import Message, Transcript, content_text, records, timestamp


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
            if data.get("sessionId") != uuid:
                continue
            process = Path(f"/proc/{int(data['pid'])}")
        except (ValueError, KeyError, AttributeError, TypeError, OSError):
            continue
        if not process.exists():
            continue
        if data.get("procStart") is None:
            return True
        try:
            stat = (process / "stat").read_bytes()
            start = stat.rsplit(b")", 1)[1].split()[19]
        except (OSError, IndexError):
            return True
        if not start.isdigit() or start.decode() == str(data["procStart"]):
            return True
    return False


def read(info: SessionInfo, path: Path) -> Transcript:
    transcript = Transcript(info, path)
    chain = {}
    stamp = None
    for record in records(path):
        kind = record.get("type")
        if record.get("isSidechain"):
            continue
        stamp = record.get("timestamp") or stamp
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
        if kind == "attachment":
            attachment = record.get("attachment")
            if not isinstance(attachment, dict):
                continue
            if not record.get("timestamp"):
                stamp = attachment.get("timestamp") or stamp
            if (
                attachment.get("type") != "queued_command"
                or attachment.get("commandMode") != "prompt"
                or attachment.get("isMeta")
            ):
                continue
            origin = attachment.get("origin")
            if origin is not None and (
                not isinstance(origin, dict) or origin.get("kind") != "human"
            ):
                continue
            kind = "user"
            message = dict(role=kind, content=attachment.get("prompt"))
        elif kind in ("user", "assistant"):
            message = record.get("message")
        else:
            continue
        if not record.get("uuid"):
            raise IntegrityError("Claude message has no UUID")
        if record.get("sessionId", info.uuid) != info.uuid:
            raise IntegrityError("Claude sessionId does not match filename")
        if not isinstance(message, dict) or message.get("role") != kind:
            raise IntegrityError("invalid Claude message")
        if not stamp:
            stamp = timestamp(path.stat().st_mtime_ns // 1_000_000)
        info.cwd = info.cwd or record.get("cwd")
        info.created = info.created or stamp
        info.updated = stamp
        model = message.get("model")
        if model and model not in ("<synthetic>", "imported"):
            info.model = model
        info.cli_version = record.get("version") or info.cli_version
        if record.get("isCompactSummary"):
            info.compaction = "summary"
        elif not record.get("isMeta") and not record.get("isApiErrorMessage"):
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
                model="<synthetic>",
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
