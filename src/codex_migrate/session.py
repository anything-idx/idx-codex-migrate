from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .errors import IntegrityError
from .integrity import iter_records

SUPPORTED = "SUPPORTED"
UNSUPPORTED = "UNSUPPORTED"
BLOCKED = "BLOCKED"

COMPRESSED_SUFFIX = ".zst"
WRITER_LOCK_REASON = "session writer lock is present"
TITLE_LIMIT = 120
HISTORY_BASE_KEYS = ("thread_id", "session_id", "rollout_id", "id")
TURN_EVENTS = {
    "task_started": "in_progress",
    "turn_started": "in_progress",
    "task_complete": "completed",
    "turn_complete": "completed",
    "turn_aborted": "aborted",
}


@dataclass
class SessionInfo:
    uuid: str
    profile: str
    classification: str
    compatibility: str
    title: str | None = None
    cwd: str | None = None
    created: str | None = None
    updated: str | None = None
    model: str | None = None
    model_provider: str | None = None
    rollout_size: int = 0
    turn_status: str = "unknown"
    writer_lock: bool = False
    compaction: str = "none"
    history_base: str = "absent"
    reasons: list[str] = field(default_factory=list)
    rollout_paths: list[str] = field(default_factory=list)
    dependencies: list[dict] = field(default_factory=list)
    sha256: str | None = None
    archived: bool = False
    cli_version: str | None = None
    history_mode: str | None = None
    account_scoped: bool | None = None
    forked_from_id: str | None = None
    git_commit: str | None = None
    git_branch: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class RolloutScan:
    session_id: str | None = None
    sha256: str = ""
    title: str | None = None
    cwd: str | None = None
    created: str | None = None
    updated: str | None = None
    model: str | None = None
    model_provider: str | None = None
    cli_version: str | None = None
    history_mode: str | None = None
    account_scoped: bool | None = None
    git_commit: str | None = None
    git_branch: str | None = None
    turn_status: str = "unknown"
    compaction: str = "none"
    newest_compaction: dict | None = None
    has_history_base: bool = False
    forked_from_id: str | None = None
    embeds_other_session: bool = False
    refs: list[str] = field(default_factory=list)

    @property
    def replayable(self) -> bool:
        newest = self.newest_compaction or {}
        if not isinstance(newest.get("replacement_history"), list):
            return False
        if newest.get("window_number") is None:
            return False
        return self.history_mode == "paginated" or isinstance(newest.get("resume_metadata"), dict)

    def add_ref(self, value: object) -> None:
        if isinstance(value, str) and value and value.lower() not in self.refs:
            self.refs.append(value.lower())

    def read_meta(self, item: dict, payload: dict) -> None:
        session_id = payload.get("id")
        if not isinstance(session_id, str) or not session_id:
            raise IntegrityError("session_meta has no session id")
        session_id = session_id.lower()
        if self.session_id not in (None, session_id):
            self.embeds_other_session = True
            self.add_ref(session_id)
            return
        self.session_id = session_id
        self.cwd = payload.get("cwd") or self.cwd
        self.created = self.created or payload.get("timestamp") or item.get("timestamp")
        self.model_provider = payload.get("model_provider") or self.model_provider
        self.cli_version = payload.get("cli_version") or self.cli_version
        self.history_mode = payload.get("history_mode") or self.history_mode
        if "account_scoped" in payload:
            self.account_scoped = bool(payload["account_scoped"])
        history_base = payload.get("history_base")
        if history_base:
            self.has_history_base = True
            if isinstance(history_base, dict):
                for key in HISTORY_BASE_KEYS:
                    self.add_ref(history_base.get(key))
            else:
                self.add_ref(history_base)
        self.forked_from_id = payload.get("forked_from_id") or self.forked_from_id
        self.add_ref(self.forked_from_id)
        git = _mapping(payload.get("git"))
        self.git_commit = git.get("commit_hash") or git.get("commit") or self.git_commit
        self.git_branch = git.get("branch") or self.git_branch

    def read_event(self, payload: dict) -> None:
        kind = payload.get("type")
        if kind in TURN_EVENTS:
            self.turn_status = TURN_EVENTS[kind]
        elif self.title is None and kind == "user_message":
            self.title = _first_line(payload.get("message"))
        elif self.title is None and kind == "item_completed":
            entry = _mapping(payload.get("item"))
            content = entry.get("content")
            if entry.get("type") == "UserMessage" and isinstance(content, list):
                self.title = next(
                    filter(None, (_first_line(_mapping(part).get("text")) for part in content)),
                    None,
                )


def _mapping(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _first_line(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip().splitlines()[0][:TITLE_LIMIT]


def scan_rollout(path: Path) -> RolloutScan:
    scan = RolloutScan()
    digest = hashlib.sha256()
    for item in iter_records(path, digest):
        scan.updated = item.get("timestamp") or scan.updated
        kind = item.get("type")
        payload = _mapping(item.get("payload"))
        if kind == "session_meta":
            scan.read_meta(item, payload)
        elif kind == "turn_context":
            scan.model = payload.get("model") or scan.model
            scan.model_provider = payload.get("model_provider") or scan.model_provider
            scan.cwd = payload.get("cwd") or scan.cwd
        elif kind in ("compacted", "compaction"):
            scan.newest_compaction = payload
            if isinstance(payload.get("replacement_history"), list):
                scan.compaction = "replacement_history"
            elif scan.compaction == "none":
                scan.compaction = "compacted_without_replacement_history"
        elif kind == "event_msg":
            scan.read_event(payload)
    if scan.session_id is None:
        raise IntegrityError(f"JSONL has no session_meta record: {path.name}")
    scan.sha256 = digest.hexdigest()
    return scan


def classify(scan: RolloutScan, *, rollout_count: int, writer_lock: bool) -> tuple[str, str, list[str]]:
    compacted = scan.newest_compaction is not None
    traits: list[tuple[str, str]] = []
    if rollout_count > 1:
        traits.append(("multiple_rollouts", "multiple rollout files"))
    if compacted and not scan.replayable:
        traits.append(("compacted", "compacted records are not replayable"))
    if scan.has_history_base:
        traits.append(("history_base", "history_base present"))
    if scan.forked_from_id:
        traits.append(("forked", "forked_from_id present"))
    elif scan.embeds_other_session:
        traits.append(("forked", "rollout embeds another session"))

    default = "compacted" if compacted else "single_rollout"
    classification = traits[0][0] if traits else default
    reasons = [reason for _, reason in traits]
    activity = []
    if writer_lock:
        activity.append(WRITER_LOCK_REASON)
    if scan.turn_status == "in_progress":
        activity.append("turn still in progress")
    if activity:
        return classification, BLOCKED, reasons + activity
    if traits:
        return classification, UNSUPPORTED, reasons
    state = "interrupted" if scan.turn_status == "aborted" else "completed"
    detail = (
        "single compacted rollout with replacement_history"
        if compacted
        else "single rollout without history_base"
    )
    return classification, SUPPORTED, [f"{state} {detail}"]


def inspect_session(
    *,
    profile: str,
    uuid: str,
    rollouts: list[Path],
    writer_lock: bool,
    archived: bool,
    title_hint: str | None = None,
) -> SessionInfo:
    shared = {
        "uuid": uuid,
        "profile": profile,
        "writer_lock": writer_lock,
        "archived": archived,
        "rollout_size": sum(path.stat().st_size for path in rollouts),
        "rollout_paths": [str(path) for path in rollouts],
    }
    if any(path.suffix == COMPRESSED_SUFFIX for path in rollouts):
        return SessionInfo(
            **shared,
            title=title_hint,
            classification="compressed",
            compatibility=BLOCKED if writer_lock else UNSUPPORTED,
            reasons=["compressed rollout is not supported"]
            + ([WRITER_LOCK_REASON] if writer_lock else []),
        )
    scans = [scan_rollout(path) for path in rollouts]
    if any(scan.session_id != uuid for scan in scans):
        raise IntegrityError("session_meta id does not match requested UUID")
    scan = scans[-1]
    classification, compatibility, reasons = classify(
        scan, rollout_count=len(rollouts), writer_lock=writer_lock
    )
    return SessionInfo(
        **shared,
        title=title_hint or scan.title,
        classification=classification,
        compatibility=compatibility,
        reasons=reasons,
        cwd=scan.cwd,
        created=scan.created,
        updated=scan.updated,
        model=scan.model,
        model_provider=scan.model_provider,
        turn_status=scan.turn_status,
        compaction=scan.compaction,
        history_base="present" if scan.has_history_base else "absent",
        dependencies=[
            {"session_id": uuid, "path": str(path), "refs": item.refs}
            for path, item in zip(rollouts, scans)
        ],
        sha256=scan.sha256 if len(scans) == 1 else None,
        cli_version=scan.cli_version,
        history_mode=scan.history_mode,
        account_scoped=scan.account_scoped,
        forked_from_id=scan.forked_from_id,
        git_commit=scan.git_commit,
        git_branch=scan.git_branch,
    )
