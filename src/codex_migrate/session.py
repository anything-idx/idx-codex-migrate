from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path

from .errors import IntegrityError
from .rollout import ARCHIVED_DIR, HistoryBase, RolloutFile, read_history_base, scan_rollout

SUPPORTED = "SUPPORTED"
UNSUPPORTED = "UNSUPPORTED"
BLOCKED = "BLOCKED"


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
    reasoning_effort: str | None = None
    imported: bool = False
    import_provider: str | None = None
    rollout_size: int = 0
    turn_status: str = "unknown"
    writer_lock: bool = False
    compaction: str = "none"
    history_base: str = "absent"
    reasons: list[str] = field(default_factory=list)
    rollout_paths: list[str] = field(default_factory=list)
    selected_rollout: str | None = None
    ancestors: list[dict] = field(default_factory=list)
    sha256: str | None = None
    archived: bool = False
    compressed: bool = False
    unreadable_records: int = 0
    cli_version: str | None = None
    history_mode: str | None = None
    account_scoped: bool | None = None
    forked_from_id: str | None = None
    git_commit: str | None = None
    git_branch: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def _ancestors(base: HistoryBase | None, index: dict[str, RolloutFile]) -> list[dict]:
    found: list[dict] = []
    while base is not None:
        if any(item["rollout_id"] == base.rollout_id for item in found):
            raise IntegrityError("session history lineage is circular")
        rollout = index.get(base.rollout_id)
        found.append(
            {
                "rollout_id": base.rollout_id,
                "session_uuid": rollout.thread_id if rollout else None,
                "path": str(rollout.path) if rollout else None,
                "end_byte_offset": base.end_byte_offset,
            }
        )
        base = read_history_base(rollout.path) if rollout else None
    return found


def _classification(uuid: str, ancestors: list[dict], compaction: str) -> str:
    if any(item["session_uuid"] != uuid for item in ancestors):
        return "forked"
    if ancestors:
        return "reverted"
    return "single_rollout" if compaction == "none" else "compacted"


def inspect_session(
    *,
    profile: str,
    home: Path,
    rollouts: list[RolloutFile],
    selected: RolloutFile,
    index: dict[str, RolloutFile],
    writer_lock: bool,
    title_hint: str | None = None,
) -> SessionInfo:
    uuid = selected.thread_id
    scan = scan_rollout(selected.path)
    if scan.session_id != uuid:
        raise IntegrityError("session_meta id does not match requested UUID")
    ancestors = _ancestors(scan.history_base, index)
    missing = [item["rollout_id"] for item in ancestors if item["path"] is None]
    reasons = []
    compatibility = SUPPORTED
    if missing:
        compatibility = UNSUPPORTED
        reasons.append("history segment is missing from this profile: " + ", ".join(missing))
    elif writer_lock:
        compatibility = BLOCKED
        reasons.append("session is open in Codex")
    return SessionInfo(
        uuid=uuid,
        profile=profile,
        classification=_classification(uuid, ancestors, scan.compaction),
        compatibility=compatibility,
        title=title_hint or scan.title,
        cwd=scan.cwd,
        created=scan.created,
        updated=scan.updated,
        model=scan.model,
        model_provider=scan.model_provider,
        reasoning_effort=scan.reasoning_effort,
        imported=scan.imported,
        import_provider=scan.import_provider,
        rollout_size=sum(item.path.stat().st_size for item in rollouts),
        turn_status=scan.turn_status,
        writer_lock=writer_lock,
        compaction=scan.compaction,
        history_base="present" if scan.history_base else "absent",
        reasons=reasons,
        rollout_paths=[str(item.path) for item in rollouts],
        selected_rollout=selected.rollout_id,
        ancestors=ancestors,
        sha256=scan.sha256,
        archived=selected.path.is_relative_to(home / ARCHIVED_DIR),
        compressed=selected.compressed,
        unreadable_records=scan.unreadable_records,
        cli_version=scan.cli_version,
        history_mode=scan.history_mode,
        account_scoped=scan.account_scoped,
        forked_from_id=scan.forked_from_id,
        git_commit=scan.git_commit,
        git_branch=scan.git_branch,
    )
