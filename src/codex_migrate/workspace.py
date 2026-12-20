from __future__ import annotations

import subprocess
from pathlib import Path

from .session import SessionInfo


def _git(cwd: Path, *args: str) -> str | None:
    command = ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(cwd), *args]
    try:
        completed = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return completed.stdout.strip() if completed.returncode == 0 else None


def inspect_workspace(session: SessionInfo) -> dict:
    warnings: list[str] = []
    report = {
        "cwd": session.cwd,
        "exists": False,
        "is_git": False,
        "head": None,
        "branch": None,
        "dirty": None,
        "session_git_commit": session.git_commit,
        "session_git_branch": session.git_branch,
        "head_matches_session_snapshot": None,
        "warnings": warnings,
    }
    if not session.cwd:
        warnings.append("session has no cwd")
        return report
    path = Path(session.cwd)
    if not path.is_dir():
        warnings.append("workspace path no longer exists")
        return report
    report["exists"] = True
    if _git(path, "rev-parse", "--is-inside-work-tree") != "true":
        warnings.append("workspace is not a git checkout")
        return report
    report["is_git"] = True
    head = report["head"] = _git(path, "rev-parse", "HEAD")
    report["branch"] = _git(path, "rev-parse", "--abbrev-ref", "HEAD")
    status = _git(path, "status", "--porcelain")
    if status is None:
        warnings.append("git status could not be read")
    else:
        report["dirty"] = bool(status)
        if status:
            warnings.append("workspace has uncommitted changes")
    commit = session.git_commit
    if commit and head:
        same = head.startswith(commit)
        report["head_matches_session_snapshot"] = same
        if not same:
            warnings.append("current git HEAD differs from the git snapshot stored in the session")
    return report
