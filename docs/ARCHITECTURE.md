# Architecture

## Layout

```text
codex-migrate          launcher
src/codex_migrate/     Python package
config/                profile examples
tests/                 synthetic tests, and tests/native for real CLI binaries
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
| `codex_import.py` | Destination model configuration, imported thread indexing, verification and rollback |
| `codex_state.py` | Access to the Codex SQLite databases |
| `locking.py` | Codex writer lock, migration lock, check for writing processes |
| `storage.py` | Durable copy, staging, atomic publish |
| `manifests.py` | Migration IDs, manifests, history, log |
| `backups.py` | Backup report and pruning |
| `compatibility.py` | CLI version detection, exact Codex and Grok releases, Claude patch range and warnings |
| `stores.py` | Claude and Grok discovery, UUID lookup, file and journal checks |
| `bridge.py` | Cross-tool and Claude/Grok profile planning, comparison and conversion |
| `transcript.py` | Ordered role, text and timestamp records plus the Codex reader and encoder |
| `claude.py` | Parent-linked project JSONL and active session checks |
| `grok.py` | Host-native SQLite, content-addressed messages, turn records and metadata |
| `security.py` | Symlink, traversal, permissions, UUID |
| `workspace.py` | Read-only cwd and Git warnings |
| `paths.py` | Runtime path resolution |

## Mixed transfers

One local CLI coordinates adapters for each store. It uses the same migration lock, manifests, backups, publication and rollback as the native Codex route. No background service is required.

1. Read the selected history. Codex follows ancestor offsets and prefers completed message events to avoid counting model input twice. Claude walks the latest parent chain, including earlier compacted history. Grok follows the session manifest to the root and its ordered turn references, verifying the referenced blobs.
2. Compare the common prefix of ordered role and text pairs. This takes linear time and holds the visible text in memory. Timestamps and generated message IDs do not decide which side is newer. Claude copies with shared native history additionally require the entire earlier file as a byte prefix. A newly encoded Codex or Claude file carries a random `codex_migrate_import_id` on its first record. Native copies keep that marker. Different markers distinguish independent imports when the same UUID returns via a second profile of the original tool. Only single-rollout Codex conflicts qualify for this comparison.
3. On apply, build a private copy of the destination and add only the missing suffix. A new Codex rollout includes both model inputs and visible events. Claude chains entries through `parentUuid`. Grok stores model messages and visible turns separately and updates the session root and local metadata.
4. Read the staged result through the destination adapter and compare every visible message to the source. Check source and destination hashes, back up replacements, record each target before publishing, and verify the final hashes. A failed or interrupted Grok update can be undone using the same manifest even if only one file was published.
5. A changed destination blocks rollback. Legacy manifests default to Codex. Each backup is checked against the corresponding destination path, including both Grok files sharing one session UUID.

## Claude history and active sessions

Claude stores prompts typed during a reply as `queued_command` attachments. The reader includes prompt text at the attachment's position in the parent chain when the origin is human or absent. It skips task notifications, meta messages and API error text while keeping the links to earlier messages. Sidechains are excluded. A missing record timestamp falls back to the attachment timestamp, then the last timestamp seen. If neither exists, the reader uses the file modification time.

For a matching session ID and live PID, the reader compares `procStart` with field 22 of `/proc/PID/stat`, counting fields after the final `)` of the process name. A mismatch indicates a reused PID. A missing `procStart` or unreadable process status leaves the session blocked while the PID exists.

## Codex profile data flow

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
| `state_5.sqlite` | Select a native rollout or register the path and model settings of a mixed import |
| `thread_history_1.sqlite` | Codex keeps the displayed turns here, with a byte offset into the rollout. Codex continues from that offset |

A new mixed import takes its provider and model from the destination. The writer emits a CLI session header and turn contexts with conservative read-only permissions. It leaves native settings snapshots to Codex. For a fresh home, the installed `codex app-server` creates an empty database in a temporary home with closed input and a minimal environment. Only the checkpointed state database is published. Rollback leaves that shared schema in place.

The generated `session_meta.cli_version` stays at `0.179.0` for both supported Codex releases. It must remain at or below every supported version. The legacy repair check regenerates this header and compares it with the original before allowing a rewrite.

The writer lease covers file publication and the transaction on the session's `threads` row. The manifest stores the previous and selected path, provider, model and effort. Rollback removes a newly inserted row or restores the previous values. A changed selection blocks rollback. File recovery uses the existing backup and hash checks.

After a native copy, `verify` and mixed plans accept a missing `threads` row because Codex can rebuild it on resume, but an existing row must match the rollout path, provider, model and effort.

For the history projection a pure extension needs no change. Codex reads the new records on the next resume. When the replaced file differs before the offset, the tool deletes the rows of that rollout in one transaction and Codex rebuilds them. Codex does not rebuild rows of earlier branches of a reverted or forked session, so the tool copies those rows from the source profile.

## Runtime paths

| Path | Use after approved install |
|---|---|
| `/etc/codex-migrate/profiles.json` | Profile config |
| `/var/lib/codex-migrate/backups/` | Per-migration backups |
| `/var/lib/codex-migrate/migrations/` | Manifests |
| `/var/log/codex-migrate/` | Logs |
| `/run/lock/codex-migrate/` | Migration lock |

While `/var/lib/codex-migrate` does not exist, source runs use `config/profiles.example.json` and, only if apply runs, `/opt/codex-migrate/.runtime`.
