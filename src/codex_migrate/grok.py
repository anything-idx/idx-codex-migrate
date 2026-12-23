from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .errors import BlockedError, IntegrityError, UnsupportedError
from .session import SessionInfo
from .transcript import Transcript, milliseconds, timestamp

MANIFEST = "agentHost:sessionManifest"
LISTING = "agentHost:listingProjection"


def _varint(value: int) -> bytes:
    if value < 0:
        raise UnsupportedError("negative Grok timestamp")
    result = bytearray()
    while value >= 128:
        result.append(128 | (value & 127))
        value >>= 7
    result.append(value)
    return bytes(result)


def _field(number: int, value: bytes | str | int) -> bytes:
    if isinstance(value, int):
        return _varint(number << 3) + _varint(value)
    if isinstance(value, str):
        value = value.encode()
    return _varint((number << 3) | 2) + _varint(len(value)) + value


def _fields(data: bytes):
    pos = 0

    def integer():
        nonlocal pos
        value = 0
        for shift in range(0, 70, 7):
            if pos == len(data):
                break
            byte = data[pos]
            pos += 1
            value |= (byte & 127) << shift
            if byte < 128:
                return value
        raise IntegrityError("invalid Grok varint")

    while pos < len(data):
        tag = integer()
        number, wire = divmod(tag, 8)
        if not number or wire not in (0, 2):
            raise UnsupportedError("unsupported Grok wire format")
        value = integer()
        if wire == 2:
            end = pos + value
            if end > len(data):
                raise IntegrityError("truncated Grok field")
            value = data[pos:end]
            pos = end
        yield number, value


def _item(db, key):
    row = db.execute("SELECT value FROM ItemTable WHERE key=?", (key,)).fetchone()
    if not row:
        raise IntegrityError(f"missing Grok {key}")
    return json.loads(row[0])


def _blob(db, digest: bytes) -> bytes:
    name = "agentKv:blob:" + digest.hex()
    row = db.execute("SELECT value FROM cursorDiskKV WHERE key=?", (name,)).fetchone()
    if not row or hashlib.sha256(row[0]).digest() != digest:
        raise IntegrityError("missing or damaged Grok session blob")
    return row[0]


def _put(db, data: bytes) -> bytes:
    digest = hashlib.sha256(data).digest()
    db.execute(
        "INSERT OR IGNORE INTO cursorDiskKV VALUES (?,?)", ("agentKv:blob:" + digest.hex(), data)
    )
    return digest


def _root(db, manifest):
    if manifest["manifestVersion"] != 1 or manifest["origin"] != "host-native":
        raise UnsupportedError("requires Grok Build host-native session format v1")
    return _blob(db, bytes.fromhex(manifest["latestRootBlobIdHex"]))


def _read_turn(db, transcript, reference):
    turn = dict(_fields(_blob(db, reference)))
    if 1 not in turn:
        raise UnsupportedError("unknown Grok turn type")
    for key, ref in _fields(turn[1]):
        if key == 1:
            prompt = dict(_fields(_blob(db, ref)))
            stamp = timestamp(prompt[25]) if 25 in prompt else transcript.info.created
            transcript.add("user", prompt.get(1, b"").decode(), stamp)
        elif key == 2:
            for kind, block in _fields(_blob(db, ref)):
                if kind == 1:
                    answer = dict(_fields(block))
                    stamp = timestamp(answer[2]) if 2 in answer else transcript.info.updated
                    transcript.add("assistant", answer[1].decode(), stamp)


def read(info: SessionInfo, path: Path) -> Transcript:
    transcript = Transcript(info, path)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        manifest = _item(db, MANIFEST)
        listing = _item(db, LISTING)
        meta = json.loads(path.with_name("meta.json").read_bytes())
        if (
            meta.get("sessionId") != info.uuid
            or meta.get("latestRootBlobIdHex") != manifest["latestRootBlobIdHex"]
        ):
            raise BlockedError(
                "Grok session metadata is out of sync; check history and rollback an interrupted transfer"
            )
        if manifest["sessionId"] != info.uuid:
            raise IntegrityError("Grok session ID does not match directory")
        info.title = listing.get("title")
        info.created = timestamp(manifest["createdAtMs"])
        info.updated = timestamp(listing["updatedAtMs"])
        info.archived = bool(listing.get("isArchived"))
        for key, value in _fields(_root(db, manifest)):
            if key == 8:
                _read_turn(db, transcript, value)
            elif key == 9 and not info.cwd:
                url = urlsplit(value.decode())
                if url.scheme == "file" and not url.netloc:
                    info.cwd = unquote(url.path)
    return transcript


def _message(db, role, content):
    raw = json.dumps(dict(role=role, content=content), ensure_ascii=False).encode()
    return _field(1, _put(db, raw))


def _answers(db, messages):
    result = bytearray()
    for msg in messages:
        ms = milliseconds(msg.timestamp)
        answer = _field(1, msg.text) + _field(2, ms) + _field(3, ms)
        result.extend(_field(2, _put(db, _field(1, answer))))
    return bytes(result)


def _continue_turn(db, root, messages):
    parts = list(_fields(root))
    last = max(i for i, (key, _) in enumerate(parts) if key == 8)
    turn = dict(_fields(_blob(db, parts[last][1])))[1]
    updated = _field(1, turn + _answers(db, messages))
    parts[last] = 8, _put(db, updated)
    return bytearray(b"".join(_field(k, v) for k, v in parts))


def _encode_turn(db, source, start, end):
    first = source.messages[start]
    pid = source.identifier(start, "grok")
    tid = source.identifier(start, "turn")
    ms = milliseconds(first.timestamp)
    prompt = (
        _field(1, first.text)
        + _field(2, pid)
        + _field(3, b"")
        + _field(4, 1)
        + _field(25, ms)
        + _field(26, ms)
    )
    turn = bytearray(_field(1, _put(db, prompt)))
    turn.extend(_answers(db, source.messages[start + 1 : end]))
    turn.extend(_field(3, tid) + _field(5, 0) + _field(10, pid))
    return _field(8, _put(db, _field(1, bytes(turn)))) + _field(38, pid)


def _write(db, source, current):
    info = source.info
    if current:
        manifest = _item(db, MANIFEST)
        listing = _item(db, LISTING)
        root = bytearray(_root(db, manifest))
    else:
        for table in ("ItemTable", "cursorDiskKV"):
            db.execute(f"CREATE TABLE {table} (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)")
        created = milliseconds(info.created or source.messages[0].timestamp)
        manifest = dict(
            sessionId=info.uuid,
            origin="host-native",
            createdAtMs=created,
            migratedBlobCount=0,
            manifestVersion=1,
        )
        listing = dict(title=info.title or source.messages[0].text[:120])
        user_info = f"<user_info>\nWorkspace Path: {info.cwd}\n</user_info>"
        root = bytearray(_message(db, "system", "") + _message(db, "user", user_info))
        root.extend(
            _field(9, Path(info.cwd).as_uri())
            + _field(10, 1)
            + _field(22, "ide")
            + _field(26, created)
            + _field(27, "UTC")
            + _field(39, 0)
            + _field(46, 1)
        )
        db.execute(
            "INSERT INTO ItemTable VALUES (?,?)", ("agentHost:owningClientInstanceId", '"grok-tui"')
        )
    start = len(current.messages) if current else 0
    for i in range(start, len(source.messages)):
        msg = source.messages[i]
        text = msg.text
        if msg.role == "user":
            text = f"<user_query>\n{text}\n</user_query>"
            start = i
        root.extend(_message(db, msg.role, [dict(type="text", text=text)]))
        if i + 1 == len(source.messages) or source.messages[i + 1].role == "user":
            if source.messages[start].role == "user":
                root.extend(_encode_turn(db, source, start, i + 1))
            else:
                root = _continue_turn(db, root, source.messages[start : i + 1])
    manifest["latestRootBlobIdHex"] = _put(db, bytes(root)).hex()
    listing["updatedAtMs"] = milliseconds(source.messages[-1].timestamp)
    for key, item in ((MANIFEST, manifest), (LISTING, listing)):
        db.execute("INSERT OR REPLACE INTO ItemTable VALUES (?,?)", (key, json.dumps(item)))
    return dict(
        schemaVersion=1,
        sessionId=info.uuid,
        origin=manifest["origin"],
        createdAtMs=manifest["createdAtMs"],
        updatedAtMs=listing["updatedAtMs"],
        title=listing.get("title"),
        isArchived=bool(listing.get("isArchived")),
        workspacePaths=[info.cwd],
        latestRootBlobIdHex=manifest["latestRootBlobIdHex"],
    )


def write(source: Transcript, current: Transcript | None, path: Path) -> None:
    with closing(sqlite3.connect(path)) as db, db:
        meta = _write(db, source, current)
    if current:
        previous = json.loads(current.path.with_name("meta.json").read_bytes())
        meta = previous | meta
    path.with_name("meta.json").write_text(json.dumps(meta))
