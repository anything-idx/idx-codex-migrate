# codex-migrate

`codex-migrate` moves the work on one Codex session between local profiles on the same machine. It keeps the session UUID and the original rollout bytes, so every profile can continue with native `codex resume`.

Version: `0.5.0`.

A session can travel as often as needed: from A to B, back to A, on to C, and back to any earlier profile. Each step brings the full history, including tool calls and compaction.

This tool does not create a new session and paste the old prompt. It does not read `auth.json` and does not rewrite account metadata.

## Status

A dry-run compares the histories in both profiles. File size and modification time never decide which side is newer.

| Status | Meaning | `--apply` |
|---|---|---|
| `READY` | The destination does not have the session | Copy it |
| `FAST_FORWARD` | The source continues the history of the destination | Back up, then update the destination |
| `ALREADY_SYNCED` | Both hold the same conversation | Write nothing, exit 0 |
| `DESTINATION_NEWER` | The destination continues the history of the source | Refuse, print the command for the other direction |
| `CONFLICT` | Both sides added different conversation after they last matched | Refuse, print what each side added |
| `UNSUPPORTED` | The session cannot be moved safely | Refuse, print the reason |
| `BLOCKED` | The session is open in Codex, or a safety check failed | Refuse, print the reason |

Codex writes a `thread_settings_applied` record when the model or permissions change. That record alone is not a conflict. When the other side has new conversation, its history wins, the plan prints a warning, and the backup keeps the replaced settings. Every other difference counts as conversation.

## What this version supports

- Codex CLI `0.179.0`
- Any number of profiles
- Compacted sessions
- Sessions whose last turn was interrupted or never finished, as long as no Codex process has them open
- Archived sessions. Run the printed `codex unarchive` command before resume
- Compressed `.jsonl.zst` rollouts, when the `zstd` command is installed
- Reverted sessions, with all their branches. The destination profile must have been opened by Codex once
- Forked sessions, after the parent session was migrated

`UNSUPPORTED`:

- Any other Codex CLI version, including pre-releases
- Sessions created by a newer Codex version than the installed one
- Forks and reverted sessions with a missing history segment
- Two profiles that share one Codex database through `sqlite_home`

A successful apply is `INTEGRITY_VERIFIED`. It means that the files are complete and identical. The tool does not run native resume itself.

## Commands

```bash
/opt/codex-migrate/codex-migrate --help
/opt/codex-migrate/codex-migrate --version
/opt/codex-migrate/codex-migrate doctor
/opt/codex-migrate/codex-migrate profiles
/opt/codex-migrate/codex-migrate list codex1
/opt/codex-migrate/codex-migrate list codex1 --all
/opt/codex-migrate/codex-migrate list codex1 --cwd /path/to/project
/opt/codex-migrate/codex-migrate inspect codex1 SESSION_UUID
/opt/codex-migrate/codex-migrate codex1 codex2 SESSION_UUID --dry-run
/opt/codex-migrate/codex-migrate codex1 codex2 SESSION_UUID --apply
/opt/codex-migrate/codex-migrate verify codex2 SESSION_UUID
/opt/codex-migrate/codex-migrate history
/opt/codex-migrate/codex-migrate rollback MIGRATION_ID --dry-run
/opt/codex-migrate/codex-migrate rollback MIGRATION_ID --apply
/opt/codex-migrate/codex-migrate backups
/opt/codex-migrate/codex-migrate prune --older-than 30 --dry-run
/opt/codex-migrate/codex-migrate prune --older-than 30 --apply
```

Output is JSON. `--json` is accepted anywhere. `list` reports unreadable sessions with `classification: unreadable`. Running the CLI with no arguments starts interactive mode. Interactive mode writes nothing unless the operator types `APPLY`.

Exit codes:

| Code | Meaning |
|---|---|
| 0 | Success, including a dry-run that reports a refusal in `status` and an apply on `ALREADY_SYNCED` |
| 1 | Unexpected error |
| 2 | Usage or unknown profile, session, or command |
| 3 | Blocked |
| 4 | Unsupported |
| 5 | Integrity failure or invalid ID |
| 130 | Interrupted |

## Configuration

When `/var/lib/codex-migrate` does not exist, source-tree runs read `config/profiles.json` when present, otherwise `config/profiles.example.json`.

```json
{
  "profiles": {
    "codex1": {"codex_home": "/root/.codex1"},
    "codex2": {"codex_home": "/root/.codex2"}
  },
  "discover_homes": true,
  "alias_file": "/root/.bash_aliases"
}
```

Aliases are parsed as text. They are not executed. Profile names are not limited to `codex1` through `codex4`.

Overrides used by tests and source runs:

- `CODEX_MIGRATE_CONFIG`
- `CODEX_MIGRATE_STATE`
- `CODEX_MIGRATE_HOME_ROOT`
- `CODEX_MIGRATE_RUNTIME=1` after an approved install

## Migration workflow

1. `doctor` and `profiles`
2. `list` and `inspect`
3. `--dry-run`
4. If the plan says that the session is open, close that session in Codex. Other sessions and an idle app-server can stay open
5. `--apply`
6. `verify`
7. Resume with the printed native command

Example resume command printed by the tool:

```bash
cd /path/to/workspace
CODEX_HOME=/root/.codex2 codex resume SESSION_UUID
```

The tool does not resume the session, does not add `--yolo`, and does not replay tool calls.

To continue in an earlier profile, run the same commands with source and destination swapped.

## When both profiles have new work

`CONFLICT` changes nothing. The plan shows the number of records and turns that each side added. Codex has no merge for two histories, and the tool does not invent one. Continue in the profile that holds the work you need. If both sides matter, ask Codex in one profile to summarize its branch and paste the summary into the other.

## Backup and rollback

Each apply writes a manifest under the runtime migration directory. A fast-forward backs up every destination file it replaces.

Rollback removes files that the migration created and restores files that it replaced. It also drops the Codex history index of that session when the index covers removed records. Codex rebuilds it on the next resume.

Automatic rollback stops when the destination changed after the migration: the session was resumed and grew, or was moved, archived, compressed, reverted, or forked.

The manifest names each destination file before it is published. After an interrupted apply, run the same apply again, or find the migration ID with `history` and run `rollback`.

Backups are never deleted automatically. `backups` shows their size. `prune` removes backups of finished migrations older than the given number of days. Those migrations can no longer be rolled back.

## Troubleshooting

| Symptom | What to do |
|---|---|
| `session is open in Codex` | Close the session in the named profile and retry. An app-server releases a session 60 seconds after the last client leaves it, by default |
| `a process is writing this session` | Check the printed process ID |
| `CONFLICT` | See the section above |
| `forked from ...; migrate that session first` | Migrate the printed parent session, then retry |
| `never been opened by Codex` | Start Codex once in the destination profile, then retry |
| `needs the zstd command` | Install `zstd`, or resume the session once in its profile. Codex then stores it uncompressed |
| `destination rollout changed after migration` | The session was used after the migration. Migrate it back instead of rolling back |
| Archived warning | Run the printed `codex unarchive` command before resume |
| Resume rejected for account | Stop. Do not rewrite creator IDs or copy credentials |

## Known limitations

- The tool writes only to the rollout files of the session, its rows in the Codex history index, and the selected rollout path of an existing session row. Titles and times in the Codex session list are refreshed by Codex on the next resume.
- `CODEX_SQLITE_HOME` in the environment of another Codex process cannot be detected. The tool reads `sqlite_home` from `config.toml`.
- The destination filesystem must support hard links.
- The session picker may hide a migrated session because of account or provider filters. Direct UUID resume is the intended continuation path.
- `cli_resume_account_check` is not changed by this tool. If that check is enabled and the destination account does not match the session creator, native resume can refuse the session.
- Workspace warnings do not change Git state.

## Upgrade

Replace the source tree, keep `/etc/codex-migrate/profiles.json`, and re-run `scripts/install.sh` only after approval. Re-check the compatibility matrix before applying migrations on a new Codex CLI version.
