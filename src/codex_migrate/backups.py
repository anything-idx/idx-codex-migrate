from __future__ import annotations

import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .locking import migration_lock
from .manifests import MIGRATION_ID_RE, ROLLED_BACK, VERIFIED, append_log, backup_directory
from .manifests import list_history
from .paths import RuntimePaths
from .storage import fsync_directory

FINISHED = {ROLLED_BACK, VERIFIED}


def _created(migration_id: str) -> datetime:
    return datetime.strptime(migration_id[:16], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)


def _directory_size(path: Path) -> int:
    return sum(item.lstat().st_size for item in path.rglob("*") if not item.is_dir())


def list_backups(paths: RuntimePaths) -> dict:
    known = {item.get("migration_id"): item for item in list_history(paths)}
    items = []
    for path in sorted(paths.backup_dir.glob("*")):
        if path.is_symlink() or not path.is_dir() or not MIGRATION_ID_RE.fullmatch(path.name):
            continue
        manifest = known.get(path.name, {})
        items.append(
            {
                "migration_id": path.name,
                "session_uuid": manifest.get("session_uuid"),
                "mode": manifest.get("mode"),
                "status": manifest.get("status", "UNKNOWN"),
                "size": _directory_size(path),
            }
        )
    return {"backups": items, "total_size": sum(item["size"] for item in items)}


def plan_prune(paths: RuntimePaths, older_than_days: int) -> dict:
    limit = datetime.now(timezone.utc) - timedelta(days=older_than_days)
    selected, kept = [], []
    for item in list_backups(paths)["backups"]:
        removable = item["status"] in FINISHED and _created(item["migration_id"]) < limit
        (selected if removable else kept).append(item)
    return {
        "status": "READY",
        "older_than_days": older_than_days,
        "remove": selected,
        "keep": kept,
        "freed_size": sum(item["size"] for item in selected),
        "note": "Migrations whose backup is removed can no longer be rolled back.",
    }


def apply_prune(paths: RuntimePaths, older_than_days: int) -> dict:
    with migration_lock(paths):
        plan = plan_prune(paths, older_than_days)
        for item in plan["remove"]:
            shutil.rmtree(backup_directory(paths, item["migration_id"]))
            append_log(paths, f"migration {item['migration_id']} backup removed")
        fsync_directory(paths.backup_dir)
    return plan | {"status": "PRUNED"}
