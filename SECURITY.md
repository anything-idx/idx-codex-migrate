# Security model

## Boundaries

- Profiles stay isolated by `CODEX_HOME`.
- The tool copies rollout files only.
- `auth.json`, access tokens, refresh tokens, and credential files are not read, printed, copied, or backed up.
- `creator_user_id`, `creator_account_id`, and `account_scoped` are not rewritten.
- Feature flags are not changed to bypass account checks.
- Quota and rate limits are not bypassed.
- If native Codex refuses resume because of account scope, migration stops at that point. The operator must not work around the refusal.

Sharing a workspace does not imply permission to share session data across user IDs. The operator is responsible for confirming that both profiles may hold the session. The tool cannot prove account permission from local files alone, and it does not read credentials to infer it.

## Filesystem checks

- Symlinks are rejected for rollout files and profile homes.
- Paths must stay inside the profile home.
- World-writable rollout files are rejected.
- A new destination file is created with `O_EXCL`.
- Fast-forward may replace an existing destination rollout only when that file is a byte prefix of the source, after a backup, and only if the destination hash is unchanged at commit.
- Sensitive runtime directories are `0700`. Sensitive files are `0600`.

## Logging

Logs record migration IDs, profile names, session UUIDs, and status. They do not record conversation text, tool output, or credentials.

## Process safety

The tool inspects `/proc`. It does not kill processes, delete writer locks, or restart app-server. A migration lock is not evidence that Codex has stopped writing.

## Production verification boundary

- One authorized compacted session was copied to the destination profile and resumed there.
- The source rollout was not modified.
- Credentials were not copied, and creator metadata was not rewritten.
- Backups, manifests, and rollout copies stay outside Git.
