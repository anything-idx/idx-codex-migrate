# Security model

## Boundaries

- Profiles use separate `CODEX_HOME`, `CLAUDE_CONFIG_DIR` or `GROK_HOME` directories.
- The tool writes Codex rollouts and their index records, Claude main project transcripts, or Grok session-local SQLite and metadata files. Grok global state is untouched.
- `auth.json`, access tokens, refresh tokens, and credential files are not read, printed, copied, or backed up.
- `creator_user_id`, `creator_account_id`, and `account_scoped` are not rewritten.
- Feature flags are not changed to bypass account checks.
- Quota and rate limits are not bypassed.
- If native Codex refuses resume because of account scope, migration stops at that point. The operator must not work around the refusal.

Sharing a workspace does not imply permission to share session data across user IDs. The operator is responsible for confirming that both profiles may hold the session. The tool cannot prove account permission from local files alone, and it does not read credentials to infer it.

## Filesystem checks

- Symlinks are rejected for rollout files, profile homes, and any destination path component.
- Paths must stay inside the profile home.
- World-writable rollout files are rejected.
- A new destination file is written to a private staging file and published with a hard link, which never overwrites.
- Rollback targets must stay inside the recorded profile home, and backups inside the backup directory.
- An existing destination rollout is replaced only when the source contains all of its conversation, after a backup, and only if its hash is unchanged at commit. There is no force option.
- Database changes are limited to the rows of the migrated session and run in one transaction.
- Sensitive runtime directories are `0700`. Sensitive files are `0600`.

## Logging

Logs record migration IDs, profile names, session UUIDs, and status. They do not record conversation text, tool output, or credentials.

## Process safety

The tool holds the Codex writer lock of the session while it writes. It also inspects `/proc` for processes that have the rollout open for writing. It does not kill processes, break held locks, or restart app-server.

Claude and Grok do not share the Codex writer lease. Their process and journal checks are best effort. Keep both sessions closed for the transfer. A mixed route stores temporary converted data in a private directory under the state root and verifies the reconstructed conversation before publication. Ordinary exits remove the directory. A forced process kill may leave a private scratch directory.

Only use trusted local profiles and workspaces. Session text, JSONL and backups may contain secrets or untrusted instructions. The destination CLI may send imported messages to its model provider on resume. A dry-run can show the session title and workspace. The migration tool never submits a prompt.

## Earlier production verification

- One authorized compacted session was copied to the destination profile and resumed there.
- The source rollout was not modified.
- Credentials were not copied, and creator metadata was not rewritten.
- Backups, manifests, and rollout copies stay outside Git.
