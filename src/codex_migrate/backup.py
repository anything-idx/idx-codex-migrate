from __future__ import annotations

from pathlib import Path

from .integrity import sha256_file
from .paths import RuntimePaths
from .security import assert_not_credential
from .storage import copy_private, write_json_atomic


def backup_files(paths: RuntimePaths, migration_id: str, files: list[Path]) -> list[dict]:
    target = paths.backup_dir / migration_id
    target.mkdir(mode=0o700)
    records = []
    for index, source in enumerate(files):
        assert_not_credential(source)
        backup = target / f"{index:02d}-{source.name}"
        copy_private(source, backup)
        records.append(
            {"source": str(source), "backup": str(backup), "sha256": sha256_file(backup)}
        )
    write_json_atomic(target / "backup.json", records)
    return records
