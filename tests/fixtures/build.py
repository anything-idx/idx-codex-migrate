from __future__ import annotations

import json
import os
from pathlib import Path

SESSION_A = "11111111-1111-4111-8111-111111111111"
SESSION_B = "22222222-2222-4222-8222-222222222222"
SESSION_PARENT = "33333333-3333-4333-8333-333333333333"
BRANCH = "44444444-4444-4444-8444-444444444444"


def write_profiles(root: Path, names: dict[str, Path]) -> Path:
    config = root / "profiles.json"
    payload = {
        "profiles": {name: {"codex_home": str(path)} for name, path in names.items()},
        "discover_homes": False,
        "alias_file": None,
    }
    config.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return config


def make_home(root: Path, name: str) -> Path:
    home = root / name
    (home / "sessions" / "2026" / "12" / "20").mkdir(parents=True)
    os.chmod(home, 0o700)
    return home


def rollout_path(
    home: Path, uuid: str, stamp: str = "2026-12-20T07-02-18", rollout_id: str | None = None
) -> Path:
    name = f"{uuid}_{rollout_id}" if rollout_id else uuid
    return home / "sessions" / "2026" / "12" / "20" / f"rollout-{stamp}-{name}.jsonl"


def write_rollout(
    home: Path,
    uuid: str,
    *,
    cwd: str,
    title: str = "synthetic session",
    compacted: bool = False,
    compacted_legacy: bool = False,
    history_base: dict | None = None,
    rollout_id: str | None = None,
    cli_version: str = "0.179.0",
    forked_from_id: str | None = None,
    turn_end: str | None = "task_complete",
    extra: list[dict] | None = None,
    account_scoped: bool = False,
    creator_user_id: str = "user-synthetic-source",
    stamp: str = "2026-12-20T07-02-18",
) -> Path:
    path = rollout_path(home, uuid, stamp, rollout_id)
    meta = {
        "timestamp": "2026-12-20T00:02:18.000Z",
        "type": "session_meta",
        "payload": {
            "id": uuid,
            "timestamp": "2026-12-20T00:02:18.000Z",
            "cwd": cwd,
            "originator": "codex_cli_rs",
            "cli_version": cli_version,
            "model_provider": "openai",
            "history_mode": "paginated",
            "account_scoped": account_scoped,
            "creator_user_id": creator_user_id,
            "creator_account_id": "acct-synthetic",
        },
    }
    if history_base:
        meta["payload"]["history_base"] = history_base
    if forked_from_id:
        meta["payload"]["forked_from_id"] = forked_from_id
    records = [
        meta,
        {
            "timestamp": "2026-12-20T00:02:19.000Z",
            "type": "turn_context",
            "payload": {"cwd": cwd, "model": "gpt-6.3-astra", "model_provider": "openai"},
        },
        {
            "timestamp": "2026-12-20T00:02:20.000Z",
            "type": "event_msg",
            "payload": {"type": "user_message", "message": title},
        },
        {
            "timestamp": "2026-12-20T00:02:21.000Z",
            "type": "event_msg",
            "payload": {"type": "task_started"},
        },
    ]
    if compacted or compacted_legacy:
        payload = {"message": ""}
        if compacted:
            payload.update(
                {
                    "replacement_history": [{"type": "message", "role": "user", "content": []}],
                    "window_number": 1,
                    "resume_metadata": {"last_started_turn_id": "turn-synthetic"},
                }
            )
        records.append(
            {
                "timestamp": "2026-12-20T00:03:00.000Z",
                "type": "compacted",
                "payload": payload,
            }
        )
    records.extend(extra or [])
    if turn_end:
        records.append(
            {
                "timestamp": "2026-12-20T00:04:00.000Z",
                "type": "event_msg",
                "payload": {"type": turn_end},
            }
        )
    lines = [json.dumps(item, separators=(",", ":")) for item in records]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.chmod(path, 0o600)
    index = home / "session_index.jsonl"
    with index.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"id": uuid, "thread_name": title}) + "\n")
    os.chmod(index, 0o600)
    return path
