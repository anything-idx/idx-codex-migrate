"""Session classification from rollout JSONL. Rollout is the source of truth."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .errors import IntegrityError
from .integrity import sha256_file, validate_jsonl
from .security import require_uuid

SUPPORTED = "SUPPORTED"
UNSUPPORTED = "UNSUPPORTED"
BLOCKED = "BLOCKED"


@dataclass
class SessionInfo:
    uuid: str
    title: str | None
    profile: str
    cwd: str | None
    created: str | None
    updated: str | None
    model: str | None
    model_provider: str | None
    rollout_size: int
    turn_status: str
    writer_lock: bool
    compaction: str
    history_base: str
    classification: str
    compatibility: str
    reasons: list[str] = field(default_factory=list)
    rollout_paths: list[str] = field(default_factory=list)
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


def _scan_records(path: Path) -> dict:
    validate_jsonl(path)
    compacted = False
    replacement_history = False
    history_base = False
    forked = False
    turn_status = "unknown"
    model = None
    model_provider = None
    title = None
    created = None
    updated = None
    cwd = None
    session_id = None
    cli_version = None
    history_mode = None
    account_scoped = None
    forked_from_id = None
    git_commit = None
    git_branch = None
    user_messages = 0
    compacted_records: list[dict] = []
    with path.open("r", encoding="utf-8") as handle:
        for raw in handle:
            if not raw.strip():
                continue
            item = json.loads(raw)
            updated = item.get("timestamp") or updated
            kind = item.get("type")
            payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
            if kind == "session_meta":
                session_id = payload.get("id") or session_id
                cwd = payload.get("cwd") or cwd
                created = payload.get("timestamp") or item.get("timestamp") or created
                model_provider = payload.get("model_provider") or model_provider
                cli_version = payload.get("cli_version") or cli_version
                history_mode = payload.get("history_mode") or history_mode
                if "account_scoped" in payload:
                    account_scoped = bool(payload.get("account_scoped"))
                if payload.get("history_base"):
                    history_base = True
                forked_from_id = payload.get("forked_from_id") or forked_from_id
                if forked_from_id:
                    forked = True
                git = payload.get("git") if isinstance(payload.get("git"), dict) else {}
                git_commit = git.get("commit_hash") or git.get("commit") or git_commit
                git_branch = git.get("branch") or git_branch
            elif kind == "turn_context":
                model = payload.get("model") or model
                model_provider = payload.get("model_provider") or model_provider
                cwd = payload.get("cwd") or cwd
            elif kind == "compacted" or kind == "compaction":
                compacted = True
                compacted_records.append(
                    {
                        "has_replacement_history": isinstance(payload.get("replacement_history"), list),
                        "has_window_number": payload.get("window_number") is not None,
                        "has_resume_metadata": isinstance(payload.get("resume_metadata"), dict),
                    }
                )
                if isinstance(payload.get("replacement_history"), list):
                    replacement_history = True
            elif kind == "event_msg":
                event_type = payload.get("type")
                if event_type == "task_complete":
                    turn_status = "completed"
                elif event_type == "task_started":
                    turn_status = "in_progress"
                elif event_type == "user_message":
                    user_messages += 1
                    if title is None:
                        message = payload.get("message")
                        if isinstance(message, str) and message.strip():
                            title = message.strip().splitlines()[0][:120]
            elif kind == "response_item":
                if payload.get("type") == "message" and payload.get("role") == "user":
                    user_messages += 1
    return {
        "session_id": session_id,
        "cwd": cwd,
        "created": created,
        "updated": updated,
        "model": model,
        "model_provider": model_provider,
        "title": title,
        "compacted": compacted,
        "replacement_history": replacement_history,
        "compacted_records": compacted_records,
        "compaction_replayable": _compaction_replayable(history_mode, compacted_records),
        "history_base": history_base,
        "forked": forked,
        "forked_from_id": forked_from_id,
        "turn_status": turn_status,
        "cli_version": cli_version,
        "history_mode": history_mode,
        "account_scoped": account_scoped,
        "git_commit": git_commit,
        "git_branch": git_branch,
        "user_messages": user_messages,
    }


def _compaction_replayable(history_mode: str | None, records: list[dict]) -> bool:
    """Match Codex 0.179.0 select_input_compaction for a self-contained rollout.

    Paginated history can bound replay when the newest compacted record has
    replacement_history and window_number. Other history modes also need
    resume_metadata. The tool never rewrites these records.
    """
    if not records:
        return False
    newest = records[-1]
    if not newest["has_replacement_history"] or not newest["has_window_number"]:
        return False
    if history_mode == "paginated":
        return True
    return bool(newest["has_resume_metadata"])


def classify(rollouts: list[Path], *, writer_lock: bool, scan: dict) -> tuple[str, str, list[str]]:
    reasons: list[str] = []
    classification = "single_rollout"
    if len(rollouts) > 1:
        classification = "multiple_rollouts"
        reasons.append("multiple rollout files")
    if scan["compacted"]:
        classification = "compacted" if classification == "single_rollout" else classification
        if scan.get("compaction_replayable"):
            reasons.append("compacted records present")
        else:
            reasons.append("compacted records are not replayable")
    if scan["history_base"]:
        classification = "history_base" if classification == "single_rollout" else classification
        reasons.append("history_base present")
    if scan["forked"]:
        classification = "forked" if classification == "single_rollout" else classification
        reasons.append("forked_from_id present")
    if writer_lock:
        reasons.append("writer lock present")
        return classification, BLOCKED, reasons
    if scan["turn_status"] == "in_progress":
        reasons.append("turn still in progress")
        return classification, BLOCKED, reasons
    unsupported = [
        reason
        for reason in reasons
        if reason != "compacted records present"
    ]
    if unsupported:
        return classification, UNSUPPORTED, reasons
    if not rollouts:
        return "missing", BLOCKED, ["no rollout file"]
    if scan["compacted"]:
        return (
            "compacted",
            SUPPORTED,
            ["completed single compacted rollout with replacement_history"],
        )
    return "single_rollout", SUPPORTED, ["completed single rollout without history_base"]


def inspect_session(
    *,
    profile: str,
    uuid: str,
    rollouts: list[Path],
    writer_lock: bool,
    archived: bool,
    title_hint: str | None = None,
) -> SessionInfo:
    uuid = require_uuid(uuid)
    if not rollouts:
        raise IntegrityError(f"session not found: {uuid}")
    primary = rollouts[-1]
    scan = _scan_records(primary)
    meta_id = scan["session_id"]
    if meta_id and str(meta_id).lower() != uuid:
        raise IntegrityError("session_meta id does not match requested UUID")
    classification, compatibility, reasons = classify(
        rollouts, writer_lock=writer_lock, scan=scan
    )
    compaction = "none"
    if scan["compacted"] and scan["replacement_history"]:
        compaction = "replacement_history"
    elif scan["compacted"]:
        compaction = "compacted_without_replacement_history"
    return SessionInfo(
        uuid=uuid,
        title=title_hint or scan["title"],
        profile=profile,
        cwd=scan["cwd"],
        created=scan["created"],
        updated=scan["updated"],
        model=scan["model"],
        model_provider=scan["model_provider"],
        rollout_size=sum(path.stat().st_size for path in rollouts),
        turn_status=scan["turn_status"],
        writer_lock=writer_lock,
        compaction=compaction,
        history_base="present" if scan["history_base"] else "absent",
        classification=classification,
        compatibility=compatibility,
        reasons=reasons,
        rollout_paths=[str(path) for path in rollouts],
        sha256=sha256_file(primary) if len(rollouts) == 1 else None,
        archived=archived,
        cli_version=scan["cli_version"],
        history_mode=scan["history_mode"],
        account_scoped=scan["account_scoped"],
        forked_from_id=scan["forked_from_id"],
        git_commit=scan["git_commit"],
        git_branch=scan["git_branch"],
    )
