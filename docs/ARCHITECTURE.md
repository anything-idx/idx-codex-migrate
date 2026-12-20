# Architecture

## Layout

```text
codex-migrate          launcher
src/codex_migrate/     Python package
config/                profile examples
tests/                 synthetic tests, and tests/native for the real Codex binary
scripts/               install and uninstall
```

## Modules

| Module | Role |
|---|---|
| `cli.py` | Commands, JSON output, interactive confirmation |
| `profiles.py` | Config, home discovery, alias text parse |
| `discovery.py` | Rollout index, selected rollout, session listing |
| `rollout.py` | Rollout names, plain and compressed reading, scan, hash, history comparison |
| `session.py` | Session summary and history lineage |
| `sync.py` | Status, per-file actions, branch and fork handling |
| `migration.py` | Dry-run plan and apply |
| `rollback.py` | Undo of one migration |
| `codex_state.py` | Access to the Codex SQLite databases |
| `locking.py` | Codex writer lock, migration lock, check for writing processes |
| `storage.py` | Durable copy, staging, atomic publish |
| `manifests.py` | Migration IDs, manifests, history, log |
| `backups.py` | Backup report and pruning |
| `compatibility.py` | Codex CLI version gate |
| `security.py` | Symlink, traversal, permissions, UUID |
| `workspace.py` | Read-only cwd and Git warnings |
| `paths.py` | Runtime path resolution |

## Data flow

1. Resolve profiles from config, then optional home discovery.
2. Index rollout files in `sessions/` and `archived_sessions/`. Rollout JSONL is the source of truth.
3. Compare every rollout of the session on both sides and derive one status.
4. Dry-run prints the plan and writes nothing, not even a lock file.
5. Apply takes the migration lock and the Codex writer lock of the session in both homes, then plans again.
6. Back up each destination file that will be replaced, write the new content to a staging file, read it back, and check its hash.
7. Record the target in the manifest, then publish without overwrite or replace atomically.
8. Bring the Codex databases in line with the files, then verify the result.

## Comparison

Two rollouts are read once, in parallel, up to the first different byte. The rest of each side is its tail.

- No destination tail: the source continues the destination.
- A destination tail with only `thread_settings_applied` records: still the same conversation.
- Conversation in both tails: conflict.

An unknown record type counts as conversation.

## Codex writer lock

Codex holds an exclusive `flock` on `thread-writer-locks/UUID.lock` while a session is loaded. It takes a shared lock on `.coordination.lock` first. The tool follows the same protocol. Codex cannot load the session while the tool writes, and the tool cannot write while Codex has it loaded. A lock file without a lock is a leftover and is ignored.

## Codex databases

| Database | Use |
|---|---|
| `state_5.sqlite` | Read the recorded rollout path. Update it only when another branch becomes the selected one |
| `thread_history_1.sqlite` | Codex keeps the displayed turns here, with a byte offset into the rollout. Codex continues from that offset |

A pure extension needs no change: Codex reads the new records on the next resume. When the replaced file differs before the offset, the tool deletes the rows of that rollout in one transaction and Codex rebuilds them. Codex does not rebuild rows of earlier branches of a reverted or forked session, so the tool copies those rows from the source profile.

## Runtime paths

| Path | Use after approved install |
|---|---|
| `/etc/codex-migrate/profiles.json` | Profile config |
| `/var/lib/codex-migrate/backups/` | Per-migration backups |
| `/var/lib/codex-migrate/migrations/` | Manifests |
| `/var/log/codex-migrate/` | Logs |
| `/run/lock/codex-migrate/` | Migration lock |

While `/var/lib/codex-migrate` does not exist, source runs use `config/profiles.example.json` and, only if apply runs, `/opt/codex-migrate/.runtime`.
