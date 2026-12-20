from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO

from .errors import IntegrityError, UnsupportedError
from .security import UUID_RE, assert_not_credential, assert_regular_file

CHUNK_SIZE = 1024 * 1024
COMPRESSED_SUFFIX = ".zst"
ACTIVE_DIR = "sessions"
ARCHIVED_DIR = "archived_sessions"
SETTINGS_EVENT = "thread_settings_applied"
TITLE_LIMIT = 120
NAME_RE = re.compile(
    r"(rollout-(\d{4})-(\d\d)-(\d\d)T.+?"
    rf"-({UUID_RE.pattern})(?:_({UUID_RE.pattern}))?\.jsonl)(\.zst)?"
)
HEAD_RE = re.compile(
    rb'\{"timestamp":"([^"\\]+)",(?:"ordinal":\d+,)?"type":"(\w+)"(?:,"payload":\{"type":"(\w+)")?'
)
TURN_EVENTS = {
    "task_started": "in_progress",
    "turn_started": "in_progress",
    "task_complete": "completed",
    "turn_complete": "completed",
    "turn_aborted": "aborted",
}
PARSED_RECORDS = {"session_meta", "turn_context", "compacted", "compaction"}
TITLE_EVENTS = {"user_message", "item_completed"}


@dataclass(frozen=True)
class RolloutFile:
    path: Path
    plain_name: str
    thread_id: str
    rollout_id: str
    date: tuple[str, str, str]

    @classmethod
    def parse(cls, path: Path) -> RolloutFile | None:
        match = NAME_RE.fullmatch(path.name)
        if not match:
            return None
        name, year, month, day, thread_id, rollout_id, _ = match.groups()
        thread_id = thread_id.lower()
        return cls(path, name, thread_id, (rollout_id or thread_id).lower(), (year, month, day))

    @property
    def compressed(self) -> bool:
        return self.path.suffix == COMPRESSED_SUFFIX

    @property
    def plain_path(self) -> Path:
        return self.path.with_name(self.plain_name)

    @property
    def active_location(self) -> Path:
        return Path(ACTIVE_DIR, *self.date, self.plain_name)


@contextmanager
def open_rollout(path: Path) -> Iterator[BinaryIO]:
    assert_regular_file(path)
    assert_not_credential(path)
    if path.suffix != COMPRESSED_SUFFIX:
        with path.open("rb") as handle:
            yield handle
        return
    decoder = shutil.which("zstd")
    if decoder is None:
        raise UnsupportedError("compressed rollout needs the zstd command; install zstd and retry")
    with subprocess.Popen(
        [decoder, "-dcq", "--", str(path)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    ) as process:
        try:
            yield process.stdout
            complete = not process.stdout.read(1)
        except BaseException:
            complete = False
            raise
        finally:
            if not complete:
                process.kill()
    if complete and process.returncode:
        raise IntegrityError(f"compressed rollout is corrupted: {path.name}")


def measure_rollout(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with open_rollout(path) as handle:
        while chunk := handle.read(CHUNK_SIZE):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def rollout_sha256(path: Path) -> str:
    return measure_rollout(path)[0]


def _mapping(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _parse(raw: bytes) -> dict | None:
    try:
        item = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    return item if isinstance(item, dict) else None


def _first_line(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip().splitlines()[0][:TITLE_LIMIT]


@dataclass(frozen=True)
class HistoryBase:
    rollout_id: str
    end_byte_offset: int


def parse_history_base(value: object) -> HistoryBase | None:
    if value is None:
        return None
    base = _mapping(value)
    rollout_id = base.get("thread_id")
    end = base.get("end_byte_offset")
    if not isinstance(rollout_id, str) or not UUID_RE.fullmatch(rollout_id) or type(end) is not int:
        raise UnsupportedError("history_base has an unknown format")
    return HistoryBase(rollout_id.lower(), end)


def read_history_base(path: Path) -> HistoryBase | None:
    with open_rollout(path) as handle:
        item = _parse(handle.readline())
    return parse_history_base(_mapping(_mapping(item).get("payload")).get("history_base"))


@dataclass
class RolloutScan:
    session_id: str | None = None
    sha256: str = ""
    size: int = 0
    title: str | None = None
    cwd: str | None = None
    created: str | None = None
    updated: str | None = None
    model: str | None = None
    model_provider: str | None = None
    reasoning_effort: str | None = None
    imported: bool = False
    import_provider: str | None = None
    cli_version: str | None = None
    history_mode: str | None = None
    account_scoped: bool | None = None
    git_commit: str | None = None
    git_branch: str | None = None
    turn_status: str = "unknown"
    compaction: str = "none"
    history_base: HistoryBase | None = None
    forked_from_id: str | None = None
    unreadable_records: int = 0

    def read(self, item: dict) -> None:
        kind = item.get("type")
        payload = _mapping(item.get("payload"))
        if kind == "session_meta" and self.session_id is None:
            self._read_meta(item, payload)
        elif kind == "turn_context":
            self.model = payload.get("model") or self.model
            self.reasoning_effort = payload.get("effort")
            self.model_provider = payload.get("model_provider") or self.model_provider
            self.cwd = payload.get("cwd") or self.cwd
        elif kind in ("compacted", "compaction"):
            if isinstance(payload.get("replacement_history"), list):
                self.compaction = "replacement_history"
            elif self.compaction == "none":
                self.compaction = "compacted_without_replacement_history"
        elif kind == "event_msg":
            self._read_event(payload)

    def _read_meta(self, item: dict, payload: dict) -> None:
        session_id = payload.get("id")
        if not isinstance(session_id, str) or not session_id:
            raise IntegrityError("session_meta has no session id")
        git = _mapping(payload.get("git"))
        self.session_id = session_id.lower()
        self.cwd = payload.get("cwd")
        self.created = payload.get("timestamp") or item.get("timestamp")
        self.model_provider = payload.get("model_provider")
        self.imported = payload.get("originator") == "codex-migrate"
        if self.imported:
            self.import_provider = self.model_provider
        self.cli_version = payload.get("cli_version")
        self.history_mode = payload.get("history_mode")
        self.account_scoped = payload.get("account_scoped")
        self.history_base = parse_history_base(payload.get("history_base"))
        self.forked_from_id = payload.get("forked_from_id")
        self.git_commit = git.get("commit_hash")
        self.git_branch = git.get("branch")

    def _read_event(self, payload: dict) -> None:
        kind = payload.get("type")
        if kind == SETTINGS_EVENT:
            settings = _mapping(payload.get("thread_settings"))
            self.model = settings.get("model") or self.model
            self.model_provider = settings.get("model_provider_id") or self.model_provider
            self.reasoning_effort = settings.get("reasoning_effort", self.reasoning_effort)
        elif kind in TURN_EVENTS:
            self.turn_status = TURN_EVENTS[kind]
        elif self.title is None and kind == "user_message":
            self.title = _first_line(payload.get("message"))
        elif self.title is None and kind == "item_completed":
            entry = _mapping(payload.get("item"))
            content = entry.get("content")
            if entry.get("type") == "UserMessage" and isinstance(content, list):
                lines = (_first_line(_mapping(part).get("text")) for part in content)
                self.title = next(filter(None, lines), None)


def _needs_parsing(kind: str, event: str, has_title: bool) -> bool:
    if kind in PARSED_RECORDS:
        return True
    return kind == "event_msg" and (
        event == SETTINGS_EVENT
        or event in TURN_EVENTS
        or not event
        or (event in TITLE_EVENTS and not has_title)
    )


def scan_rollout(path: Path) -> RolloutScan:
    scan = RolloutScan()
    digest = hashlib.sha256()
    with open_rollout(path) as handle:
        for raw in handle:
            digest.update(raw)
            scan.size += len(raw)
            head = HEAD_RE.match(raw)
            if head:
                timestamp, kind, event = (part.decode() if part else "" for part in head.groups())
                if raw.endswith(b"}\n") and not _needs_parsing(kind, event, scan.title is not None):
                    scan.updated = timestamp
                    continue
            elif not raw.strip():
                continue
            item = _parse(raw)
            if item is None:
                scan.unreadable_records += 1
                continue
            scan.updated = item.get("timestamp") or scan.updated
            scan.read(item)
    if scan.session_id is None:
        raise IntegrityError(f"JSONL has no session_meta record: {path.name}")
    scan.sha256 = digest.hexdigest()
    return scan


@dataclass
class Tail:
    records: int = 0
    turns: int = 0
    kinds: Counter = field(default_factory=Counter)
    first_timestamp: str | None = None
    last_timestamp: str | None = None

    def add(self, raw: bytes) -> None:
        if not raw.strip():
            return
        item = _parse(raw)
        kind = "unreadable"
        if item is not None:
            kind = str(item.get("type"))
            if kind == "event_msg":
                kind = str(_mapping(item.get("payload")).get("type"))
            timestamp = item.get("timestamp")
            self.first_timestamp = self.first_timestamp or timestamp
            self.last_timestamp = timestamp or self.last_timestamp
        self.records += 1
        self.turns += TURN_EVENTS.get(kind) == "in_progress"
        self.kinds[kind] += 1

    @property
    def settings_only(self) -> bool:
        return set(self.kinds) <= {SETTINGS_EVENT}

    def to_dict(self) -> dict:
        return {
            "records": self.records,
            "turns": self.turns,
            "kinds": dict(self.kinds),
            "first_timestamp": self.first_timestamp,
            "last_timestamp": self.last_timestamp,
        }


@dataclass
class Comparison:
    common_bytes: int
    source_size: int
    dest_size: int
    source_sha256: str
    dest_sha256: str
    source_tail: Tail
    dest_tail: Tail

    @property
    def relation(self) -> str:
        if self.common_bytes == self.source_size == self.dest_size:
            return "equal"
        if self.common_bytes == self.dest_size:
            return "fast_forward"
        if self.common_bytes == self.source_size:
            return "destination_newer"
        if self.dest_tail.settings_only:
            return "settings_only" if self.source_tail.settings_only else "fast_forward"
        return "destination_newer" if self.source_tail.settings_only else "conflict"


class _Side:
    def __init__(self, handle: BinaryIO) -> None:
        self.handle = handle
        self.digest = hashlib.sha256()
        self.size = 0
        self.tail = Tail()

    def _account(self, data: bytes) -> bytes:
        self.digest.update(data)
        self.size += len(data)
        return data

    def read(self) -> bytes:
        return self._account(self.handle.read(CHUNK_SIZE))

    def drain(self, pending: bytes) -> None:
        if not pending.endswith(b"\n"):
            pending += self._account(self.handle.readline())
        for raw in pending.split(b"\n"):
            self.tail.add(raw)
        for raw in self.handle:
            self.tail.add(self._account(raw))


def _common_length(left: bytes, right: bytes) -> int:
    low, high = 0, min(len(left), len(right))
    if left[:high] == right[:high]:
        return high
    while low < high:
        middle = (low + high + 1) // 2
        if left[low:middle] == right[low:middle]:
            low = middle
        else:
            high = middle - 1
    return low


def compare_rollouts(source: Path, dest: Path) -> Comparison:
    with open_rollout(source) as one, open_rollout(dest) as two:
        left, right = _Side(one), _Side(two)
        common = 0
        line_start = b""
        while True:
            first, second = left.read(), right.read()
            shared = _common_length(first, second)
            common += shared
            newline = first.rfind(b"\n", 0, shared)
            line_start = b"" if newline >= 0 else line_start
            line_start += first[newline + 1 : shared]
            if shared < CHUNK_SIZE:
                break
        left.drain(line_start + first[shared:])
        right.drain(line_start + second[shared:])
    return Comparison(
        common_bytes=common,
        source_size=left.size,
        dest_size=right.size,
        source_sha256=left.digest.hexdigest(),
        dest_sha256=right.digest.hexdigest(),
        source_tail=left.tail,
        dest_tail=right.tail,
    )
