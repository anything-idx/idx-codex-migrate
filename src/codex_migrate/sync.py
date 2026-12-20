from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .codex_state import (
    SelectedRollout,
    has_history_index,
    history_checkpoint,
    selected_rollout,
    share_database,
)
from .discovery import index_rollouts, session_files
from .rollout import (
    ARCHIVED_DIR,
    Comparison,
    RolloutFile,
    compare_rollouts,
    measure_rollout,
    read_history_base,
)
from .security import assert_no_traversal, assert_safe_permissions
from .session import SessionInfo

READY = "READY"
FAST_FORWARD = "FAST_FORWARD"
ALREADY_SYNCED = "ALREADY_SYNCED"
DESTINATION_NEWER = "DESTINATION_NEWER"
CONFLICT = "CONFLICT"


@dataclass
class FilePlan:
    rollout_id: str
    relation: str
    source: RolloutFile | None
    current: RolloutFile | None
    destination: Path
    comparison: Comparison | None = None
    sha256: str | None = None
    size: int | None = None

    @property
    def action(self) -> str:
        if self.relation == "missing":
            return "create"
        return "replace" if self.relation == FAST_FORWARD.lower() else "keep"

    @property
    def common_bytes(self) -> int:
        return self.comparison.common_bytes if self.comparison else 0

    def to_dict(self) -> dict:
        record = {
            "rollout_id": self.rollout_id,
            "relation": self.relation,
            "action": self.action,
            "source": str(self.source.path) if self.source else None,
            "destination": str(self.destination),
            "sha256": self.sha256,
            "size": self.size,
            "common_bytes": self.common_bytes,
            "previous_path": str(self.current.path) if self.current else None,
            "previous_sha256": None,
            "previous_size": None,
        }
        if self.comparison:
            record.update(
                previous_sha256=self.comparison.dest_sha256,
                previous_size=self.comparison.dest_size,
                source_only=self.comparison.source_tail.to_dict(),
                destination_only=self.comparison.dest_tail.to_dict(),
            )
        return record


@dataclass
class SyncPlan:
    status: str = READY
    files: list[FilePlan] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    unsupported: list[str] = field(default_factory=list)
    blocked: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    history_copies: list[str] = field(default_factory=list)
    pointer: dict | None = None


def _new_location(source: RolloutFile, dest_home: Path, archived: bool) -> Path:
    if archived:
        return dest_home / ARCHIVED_DIR / source.plain_name
    return dest_home / source.active_location


def _compare_file(
    source: RolloutFile | None, dest: RolloutFile | None, location: Path | None
) -> FilePlan:
    if source is None:
        return FilePlan(dest.rollout_id, "destination_only", None, dest, dest.plain_path)
    if dest is None:
        sha256, size = measure_rollout(source.path)
        return FilePlan(
            source.rollout_id, "missing", source, None, location, sha256=sha256, size=size
        )
    comparison = compare_rollouts(source.path, dest.path)
    return FilePlan(
        source.rollout_id,
        comparison.relation,
        source,
        dest,
        dest.plain_path,
        comparison,
        comparison.source_sha256,
        comparison.source_size,
    )


def _status(
    files: list[FilePlan], source: RolloutFile, dest: RolloutFile | None
) -> tuple[str, str]:
    if dest is None:
        return READY, "destination does not have this session"
    relations = {item.relation for item in files}
    ahead = bool(relations & {"fast_forward", "missing"})
    behind = bool(relations & {"destination_newer", "destination_only"})
    if "conflict" in relations or (ahead and behind):
        return CONFLICT, "both profiles added different conversation after they last matched"
    if ahead:
        return FAST_FORWARD, "source continues the history stored in the destination"
    if behind:
        return DESTINATION_NEWER, "destination continues the history stored in the source"
    if source.plain_name > dest.plain_name:
        return FAST_FORWARD, "source selects a newer branch of the same history"
    if source.plain_name < dest.plain_name:
        return DESTINATION_NEWER, "destination selects a newer branch of the same history"
    return ALREADY_SYNCED, "both profiles hold the same conversation history"


def _check_replaced(plan: SyncPlan, dest_home: Path, index: dict[str, RolloutFile]) -> None:
    for item in plan.files:
        if item.relation == "settings_only":
            plan.warnings.append("profiles differ only in session settings; each keeps its own")
        if item.action != "replace" or item.common_bytes == item.comparison.dest_size:
            continue
        plan.warnings.append(
            "destination session settings changed there without new conversation are replaced "
            "by the source settings and kept in the backup"
        )
        planned = {other.rollout_id for other in plan.files}
        blockers = dependent_sessions(index, item.rollout_id, item.common_bytes, planned)
        if blockers:
            plan.blocked.append(
                "destination sessions were forked from history this update replaces: "
                + ", ".join(blockers)
            )


def dependent_sessions(
    index: dict[str, RolloutFile], rollout_id: str, kept_bytes: int, planned: set[str]
) -> list[str]:
    found = set()
    for rollout in index.values():
        if rollout.rollout_id in planned:
            continue
        base = read_history_base(rollout.path)
        if base and base.rollout_id == rollout_id and base.end_byte_offset > kept_bytes:
            found.add(rollout.thread_id)
    return sorted(found)


def _plan_ancestors(
    plan: SyncPlan,
    session: SessionInfo,
    source_home: Path,
    dest_home: Path,
    dest_index: dict[str, RolloutFile],
) -> None:
    planned = {item.rollout_id: item for item in plan.files}
    needed = []
    for ancestor in session.ancestors:
        if ancestor["path"] is None:
            return
        rollout_id, end = ancestor["rollout_id"], ancestor["end_byte_offset"]
        item = planned.get(rollout_id)
        if item is None:
            parent = dest_index.get(rollout_id)
            parent_uuid = ancestor["session_uuid"]
            shared = compare_rollouts(Path(ancestor["path"]), parent.path) if parent else None
            if shared is None or shared.common_bytes < end:
                plan.unsupported.append(
                    f"this session was forked from {parent_uuid}; migrate that session first"
                )
                continue
            final_common, reset = shared.common_bytes, False
        else:
            final_common = item.size if item.action != "keep" else item.common_bytes
            reset = history_checkpoint(dest_home, rollout_id) > item.common_bytes
        if not reset and history_checkpoint(dest_home, rollout_id) >= end:
            continue
        if end <= history_checkpoint(source_home, rollout_id) <= final_common:
            needed.append(rollout_id)
        else:
            plan.warnings.append(
                "Codex may not display turns from before the last revert or fork, because the "
                "source profile has no complete index for them; the model still receives them"
            )
    if needed and not has_history_index(dest_home):
        plan.unsupported.append(
            "the destination profile has never been opened by Codex; "
            "start Codex there once and retry"
        )
    plan.history_copies = needed


def _plan_pointer(plan: SyncPlan, source: RolloutFile, row: SelectedRollout | None) -> None:
    target = next(item for item in plan.files if item.rollout_id == source.rollout_id).destination
    recorded = RolloutFile.parse(row.path) if row else None
    if row and (recorded is None or recorded.plain_path != target):
        plan.pointer = {"previous": str(row.path), "selected": str(target)}


def plan_sync(session: SessionInfo, source_home: Path, dest_home: Path) -> SyncPlan:
    source_index = index_rollouts(source_home)
    dest_index = index_rollouts(dest_home)
    source = session_files(source_home, session.uuid, source_index)
    dest = session_files(dest_home, session.uuid, dest_index)
    row = selected_rollout(dest_home, session.uuid)
    if dest:
        archived = dest.selected.path.is_relative_to(dest_home / ARCHIVED_DIR)
    else:
        archived = row.archived if row else session.archived

    by_id = {item.rollout_id: item for item in source.rollouts}
    held = {item.rollout_id: item for item in dest.rollouts} if dest else {}
    plan = SyncPlan()
    if share_database(source_home, dest_home):
        plan.unsupported.append("both profiles share one Codex database through sqlite_home")
    for home, rollouts in ((source_home, by_id.values()), (dest_home, held.values())):
        for rollout in rollouts:
            assert_no_traversal(rollout.path, home)
            assert_safe_permissions(rollout.path)
    for rollout_id in dict.fromkeys((*by_id, *held)):
        origin = by_id.get(rollout_id)
        location = _new_location(origin, dest_home, archived) if origin else None
        plan.files.append(_compare_file(origin, held.get(rollout_id), location))

    plan.status, reason = _status(plan.files, source.selected, dest.selected if dest else None)
    plan.reasons.append(reason)
    if plan.status in (READY, FAST_FORWARD, ALREADY_SYNCED):
        _check_replaced(plan, dest_home, dest_index)
        _plan_ancestors(plan, session, source_home, dest_home, dest_index)
        _plan_pointer(plan, source.selected, row)
        if plan.status == ALREADY_SYNCED and (plan.history_copies or plan.pointer):
            plan.status = FAST_FORWARD
            plan.reasons = ["destination has the history but Codex does not select or index it yet"]
    if archived:
        plan.warnings.append("destination session is archived; unarchive it before resume")
    return plan
