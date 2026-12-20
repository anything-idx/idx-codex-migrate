"""Backup only migration-owned files. Never backups credentials."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from .integrity import sha256_file
from .paths import RuntimePaths, ensure_runtime_dirs
from .security import assert_not_credential, chmod_sensitive_dir, chmod_sensitive_file


def backup_existing(paths: RuntimePaths, migration_id: str, files: list[Path]) -> list[dict]:
    """Copy existing destination files that would otherwise be touched.

    MVP refuses destination conflicts, so this is used for rollback snapshots
    of files the migration itself created, recorded after copy.
    """
    ensure_runtime_dirs(paths)
    target = paths.backup_dir / migration_id
    target.mkdir(parents=True, exist_ok=True)
    chmod_sensitive_dir(target)
    records: list[dict] = []
    for index, source in enumerate(files):
        assert_not_credential(source)
        if not source.exists():
            continue
        dest = target / f"{index:02d}-{source.name}"
        shutil.copy2(source, dest)
        chmod_sensitive_file(dest)
        records.append(
            {
                "source": str(source),
                "backup": str(dest),
                "sha256": sha256_file(dest),
            }
        )
    manifest = target / "backup.json"
    manifest.write_text(json.dumps(records, indent=2) + "\n", encoding="utf-8")
    chmod_sensitive_file(manifest)
    return records


def write_json_atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    os.chmod(path, 0o600)
