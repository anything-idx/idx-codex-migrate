# Architecture

## Layout

```text
codex-migrate          launcher
src/codex_migrate/     Python package
config/                profile examples
tests/                 synthetic tests
scripts/               install and uninstall
```

## Modules

| Module | Role |
|---|---|
| `cli.py` | Commands, JSON output, interactive confirmation |
| `profiles.py` | Config, home discovery, alias text parse |
| `discovery.py` | Rollout scan, index titles, read-only SQLite hint |
| `session.py` | Classification and inspect fields |
| `dependency.py` | `history_base` and fork graph, missing refs, cycles |
| `compatibility.py` | Codex CLI version gate |
| `migration.py` | Dry-run plan and single-rollout apply |
| `integrity.py` | SHA256 and JSONL structure |
| `security.py` | Symlink, traversal, permissions, UUID |
| `locking.py` | `flock` migration lock and `/proc` scan |
| `backup.py` | Manifest and backup writes |
| `rollback.py` | Delete an unchanged copied file, or restore a fast-forward backup |
| `workspace.py` | Read-only cwd and Git warnings |
| `paths.py` | Runtime path resolution |

## Data flow

1. Resolve profiles from config, then optional home discovery.
2. Find sessions by scanning `sessions/` and, when asked, `archived_sessions/`.
3. Treat rollout JSONL as the source of truth. `session_index.jsonl` supplies titles only. SQLite is opened read-only and is not required for existence.
4. Classify the session. A completed single rollout is `READY` when it has no inherited history and, if compacted, the newest compaction is replayable.
5. If the destination already has the UUID, compare rollout bytes and classify `ALREADY_SYNCED`, `FAST_FORWARD`, `DESTINATION_NEWER`, or `CONFLICT`.
6. Dry-run prints the plan and writes nothing.
7. Apply rechecks hashes, prefix relation, writer locks, and processes, then either creates the destination file exclusively or atomically replaces an older prefix after backup.
8. Verify hashes and JSONL structure. This is not a resume test.
9. Rollback removes an unchanged copied file, or restores the destination backup after a fast-forward.

## Runtime paths

| Path | Use after approved install |
|---|---|
| `/etc/codex-migrate/profiles.json` | Profile config |
| `/var/lib/codex-migrate/backups/` | Per-migration backups |
| `/var/lib/codex-migrate/migrations/` | Manifests |
| `/var/log/codex-migrate/` | Logs |
| `/run/lock/codex-migrate/` | Migration lock |

Until install is approved, source runs use `config/profiles.example.json` and, only if apply runs, `/opt/codex-migrate/.runtime`.
