# codex-migrate

Version `0.6.2` transfers a local session between Codex, Claude Code and Grok Build profiles on one machine. The UUID stays the same. Resume in the destination, do more work, then migrate back or continue in another profile.

| Route | What travels |
|---|---|
| Codex ↔ Codex | Native rollout history including tool calls, compaction, forks and branches under the Codex rules below |
| Claude Code ↔ Claude Code | The main project JSONL file, byte for byte, including tool events |
| Any pair of different tools, in either direction | Ordered user and assistant text, workspace, UUID and message times where available |
| Grok Build ↔ Grok Build | The same text transfer as a mixed route |

The native rows apply to copies with a shared file history. A session can also travel from Codex A through Claude to Codex B and back to Codex A. When the two profiles have independent import origins, the tool checks the visible conversation and preserves each profile's local records. The same rule applies to two Claude homes. See the [compatibility matrix](docs/COMPATIBILITY.md) for branch restrictions.

A mixed transfer writes a native session at the destination. On return it adds only the new messages to that profile's existing session. Earlier native records stay in place. Tool calls and results, attachments, hidden reasoning, account details, system prompts, permissions, checkpoints and subagent files do not transfer between formats. Important results that appear only in tool output should be summarized in the conversation first. Text in messages may itself contain sensitive data.

Claude prompts typed while a reply is in progress count as user messages in their original order. Claude API error text is excluded. If an earlier release imported a session with either kind of record, a new comparison can report `CONFLICT`. Both profiles stay unchanged in that case.

## Which model answers after a transfer?

- **Codex** uses the destination profile's configured model and provider for a new import. An existing session keeps its own settings.
- **Claude Code** uses the destination default for a new import. A session returning to its original Claude profile keeps its previous model. An earlier import may show a harmless warning once that Claude could not restore the model `imported`. Claude uses the default and you can keep chatting.
- **Grok Build** opens a new import on the destination profile's default model. On first resume, Grok may say that the session's model was not recorded and name the model it chose. Grok records that choice itself. You can chat normally.

### Imports into Codex

Set an explicit top-level `model` in the destination home's `config.toml`. The importer also reads `model_reasoning_effort` when configured and `model_provider` (Codex defaults to `openai`). A custom provider needs a matching `[model_providers.NAME]` table. Python 3.10 needs `tomli` for this route.

For an untouched 0.6.0 import that fails with an empty provider, close the session and repeat the original migration with `--dry-run`, then `--apply`. A repair is shown as `FAST_FORWARD` with a warning even when no messages were added. The tool checks the old writer's exact record structure and refuses to rewrite a modified or referenced history. The backup and rollback include the previous thread settings.

## Round trip

Start with an existing session. Close it in both profiles before applying. Check `status` in each dry-run and use the printed `resume_command` after a successful transfer.

```bash
codex-migrate doctor
codex-migrate list codex1
codex-migrate codex1 claude SESSION_UUID --dry-run
codex-migrate codex1 claude SESSION_UUID --apply
codex-migrate verify claude SESSION_UUID
```

After adding work in Claude, close that session and transfer it to Grok.

```bash
codex-migrate claude grok SESSION_UUID --dry-run
codex-migrate claude grok SESSION_UUID --apply
```

After continuing in Grok, close it and return to the original Codex profile.

```bash
codex-migrate grok codex1 SESSION_UUID --dry-run
codex-migrate grok codex1 SESSION_UUID --apply
```

For a mixed route, `common_messages`, `source_only` and `destination_only` count visible messages. The comparison uses the exact role and text in order. Two histories with the same visible text are synced for this purpose, even if local tool state differs. Independent new messages on both sides cause a conflict. A matching UUID in a different workspace blocks conversion.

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
| `BLOCKED` | A session is open or a safety check failed | Refuse, print the reason |

For Codex ↔ Codex, Codex writes a `thread_settings_applied` record when the model or permissions change. That record alone is not a conflict. When the other side has new conversation, its history wins, the plan prints a warning, and the backup keeps the replaced settings. Every other difference counts as conversation.

## Compatibility

Migration checks the CLI versions for the selected tools. Codex must be `0.179.0` or `0.180.0`. Grok Build must be `2.0.25` (unified). Claude Code accepts plain `2.1.x` releases starting at `2.1.353`. For patches newer than `2.1.357`, the plan warns that the release is untested. Apply checks the converted file before publishing. See [the storage formats and limits](docs/COMPATIBILITY.md).

### Codex profile transfers

- Codex CLI `0.179.0` or `0.180.0`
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
- Two Codex profiles that share one database through `sqlite_home`

A successful apply reports `INTEGRITY_VERIFIED` after checking the published hashes. Mixed transfers also check the ordered conversation. New Codex imports check the rollout provider, model and effort against the destination configuration and the thread index. The separate `verify` command checks readability and accepts a native copy before Codex indexes it, but any existing index row must match the imported rollout's path, provider, model and effort. Neither command runs a native resume or tests model access.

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
    "codex2": {"codex_home": "/root/.codex2"},
    "claude": {"claude_config_dir": "/root/.claude"},
    "claude2": {"tool": "claude", "home": "/root/.claude2"},
    "grok": {"grok_home": "/root/.grok"}
  },
  "discover_homes": true,
  "alias_file": "/root/.bash_aliases"
}
```

An entry can use `tool` and `home` or the corresponding environment variable name in lowercase. Use existing, distinct profile directories. With discovery enabled, `.codex`, `.claude`, `.grok` and their numbered siblings are detected. The installed configuration remains in `/etc/codex-migrate/profiles.json`. Explicit entries take priority. The alias reader parses simple environment assignments as text and never executes the alias.

```bash
alias claude2='CLAUDE_CONFIG_DIR=/root/.claude2 claude'
alias codex2='CODEX_HOME=/root/.codex2 codex'
alias grok2='GROK_HOME=/root/.grok2 grok'
```

Initialize and sign in to each profile separately. No login files are copied.

Overrides used by tests and source runs:

- `CODEX_MIGRATE_CONFIG`
- `CODEX_MIGRATE_STATE`
- `CODEX_MIGRATE_HOME_ROOT`
- `CODEX_MIGRATE_RUNTIME=1` after an approved install

## Migration workflow

1. `doctor` and `profiles`
2. `list` and `inspect`
3. `--dry-run`
4. Close the selected session in both tools. An idle Codex app-server can stay open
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

`CONFLICT` changes nothing. Native Codex plans show added records and turns. Mixed plans show added messages. Codex has no merge for two histories, and the tool does not invent one. Continue in the profile that holds the work you need. If both sides matter, ask Codex in one profile to summarize its branch and paste the summary into the other.

## Backup and rollback

Each apply writes a manifest under the runtime migration directory. A fast-forward backs up every destination file it replaces.

Rollback removes files that the migration created and restores files that it replaced. It also drops the Codex history index of that session when the index covers removed records. Codex rebuilds it on the next resume.

Automatic rollback stops when the destination changed after the migration: the session was resumed and grew, or was moved, archived, compressed, reverted, or forked.

The manifest names each destination file before it is published. After an interrupted apply, use `history` to find the migration ID. If the Grok database and metadata disagree, roll back that migration before retrying. Each file is published atomically. A pair of files can be interrupted between writes.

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

- For Codex destinations, the tool writes only to the rollout files of the session, its rows in the Codex history index, and the selected rollout path of an existing session row. Titles and times in the Codex session list are refreshed by Codex on the next resume.
- `CODEX_SQLITE_HOME` in the environment of another Codex process cannot be detected. The tool reads `sqlite_home` from `config.toml`.
- The destination filesystem must support hard links.
- The session picker may hide a migrated session because of account or provider filters. Direct UUID resume is the intended continuation path.
- `cli_resume_account_check` is not changed by this tool. If that check is enabled and the destination account does not match the session creator, native resume can refuse the session.
- Workspace warnings do not change Git state.

## Upgrade

Replace the source tree, keep `/etc/codex-migrate/profiles.json`, and re-run `scripts/install.sh` only after approval. Re-check the compatibility matrix before applying migrations on a new Codex CLI version.
