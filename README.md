# codex-migrate

`codex-migrate` copies one Codex session from one local profile to another on the same machine. It keeps the session UUID and the original rollout bytes so the destination profile can continue with native `codex resume`.

Version: `0.2.0`.

This tool does not create a new session and paste the old prompt. It does not read `auth.json`, rewrite account metadata, or edit SQLite.

## What this version supports

Supported for `--apply`:

- One completed rollout file
- No `history_base`
- No fork parent
- No active writer lock
- Destination does not already contain the UUID
- Codex CLI `0.179.0`
- A compacted rollout only when the newest compaction has `replacement_history` and `window_number`, and paginated history or `resume_metadata`

Marked `UNSUPPORTED` and refused:

- Compacted rollouts whose newest compaction is not replayable
- Multiple rollouts
- Forked sessions
- Sessions with `history_base`
- Missing or circular dependencies

An idle app-server daemon does not block a copy. An interactive Codex process, an active writer lock, or a process writing the rollout does block it.

A successful file copy is `FILES_COPIED` / `INTEGRITY_VERIFIED`. That is not proof that native resume restored the full context.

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
```

Add `--json` for machine-readable output. Running the CLI with no arguments starts interactive mode. Interactive mode writes nothing unless the operator types `APPLY`.

## Configuration

Source-tree runs read `config/profiles.json` when present, otherwise `config/profiles.example.json`.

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
4. Stop destination Codex processes yourself if the plan reports them
5. `--apply`
6. `verify`
7. Resume with the printed native command

Example resume command printed by the tool:

```bash
cd /path/to/workspace
CODEX_HOME=/root/.codex2 codex resume SESSION_UUID
```

The tool does not resume the session, does not add `--yolo`, and does not replay tool calls.

## Backup and rollback

Each apply writes a manifest under the runtime migration directory and a copy of files created by that migration. Rollback deletes only those files, and only when their SHA256 still matches the migrated bytes.

If the destination session was resumed and the rollout changed, automatic rollback stops.

Rollback does not edit SQLite or `session_index.jsonl`. If Codex already rebuilt metadata after resume, that leftover state is reported as outside automatic rollback.

## Troubleshooting

| Symptom | What to check |
|---|---|
| `BLOCKED` and writer lock | A Codex process may still be writing the source session |
| `BLOCKED` and destination process | Exit the destination TUI yourself; the tool will not kill processes or restart daemons |
| `UNSUPPORTED` | Session is a non-replayable compaction, forked, multi-rollout, or has `history_base` |
| UUID conflict | Destination already has that session |
| Codex version error | MVP apply allows only `0.179.0` |
| Resume rejected for account | Stop. Do not rewrite creator IDs or copy credentials |

## Known limitations

- Native resume was verified for one authorized compacted paginated session on Codex CLI `0.179.0`. Other session classes remain unverified.
- SQLite is read-only and is not copied.
- The destination picker may hide a migrated session because of account or provider filters. Direct UUID resume is the intended continuation path.
- `cli_resume_account_check` is not changed by this tool. If that check is enabled and the destination account does not match the session creator, native resume can refuse the session.
- Issue [openai/codex#69055](https://github.com/openai/codex/issues/69055) is why `history_base` sessions stay unsupported.
- Workspace warnings do not change Git state.

## Upgrade

Replace the source tree, keep `/etc/codex-migrate/profiles.json`, and re-run `scripts/install.sh` only after approval. Re-check the compatibility matrix before applying migrations on a new Codex CLI version.
