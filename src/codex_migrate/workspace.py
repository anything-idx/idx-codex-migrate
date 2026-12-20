"""Workspace and git awareness. Never mutates the workspace."""

from __future__ import annotations

import subprocess
from pathlib import Path

from .session import SessionInfo


def _git(cwd: Path, args: list[str]) -> str | None:
    try:
        completed = subprocess.run(
            ["git", "-C", str(cwd), *args],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.strip()


def inspect_workspace(session: SessionInfo) -> dict:
    cwd = session.cwd
    report = {
        "cwd": cwd,
        "exists": False,
        "is_git": False,
        "head": None,
        "branch": None,
        "dirty": None,
        "session_git_commit": session.git_commit,
        "session_git_branch": session.git_branch,
        "head_matches_session_snapshot": None,
        "warnings": [],
    }
    if not cwd:
        report["warnings"].append("session has no cwd")
        return report
    path = Path(cwd)
    if not path.exists():
        report["warnings"].append("workspace path no longer exists")
        return report
    report["exists"] = True
    if not (path / ".git").exists() and _git(path, ["rev-parse", "--is-inside-work-tree"]) != "true":
        report["warnings"].append("workspace is not a git checkout")
        return report
    report["is_git"] = True
    report["head"] = _git(path, ["rev-parse", "HEAD"])
    report["branch"] = _git(path, ["rev-parse", "--abbrev-ref", "HEAD"])
    status = _git(path, ["status", "--porcelain"])
    report["dirty"] = bool(status)
    if status:
        report["warnings"].append("workspace has uncommitted changes")
    if session.git_commit and report["head"]:
        same = report["head"].startswith(session.git_commit) or session.git_commit.startswith(
            report["head"][:7]
        )
        report["head_matches_session_snapshot"] = same
        if not same:
            report["warnings"].append(
                "current git HEAD differs from the git snapshot stored in the session"
            )
    return report
