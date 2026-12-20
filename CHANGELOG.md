# Changelog

## 0.4.0 - 2026-12-20

Fixed:

- Treat `turn_aborted` as a finished turn. Interrupted sessions are no longer `BLOCKED` forever.
- Classify Codex processes by argument, not by text search. A prompt that mentions `app-server` or `--version` no longer hides an interactive process.
- Detect compressed `.jsonl.zst` rollouts and refuse them, instead of reporting `READY` and creating a second copy of the session.
- Record the destination file in the manifest before publishing it, so an interrupted apply can be rolled back.
- Plan, apply, and roll back inside the migration lock. A refused apply no longer leaves a `STARTED` manifest.
- Publish new rollouts atomically without overwrite. A partly written rollout is never visible to Codex, and the modification time is kept.
- Refuse a destination path that crosses a symlink.
- Refuse rollback when the destination rollout was moved, archived, or compressed, instead of reporting success.
- Confine rollback targets and backups to the recorded home and backup directory. Validate migration IDs and manifests.
- Report an unsupported Codex CLI version in dry-run. Pre-release versions no longer match a supported release.
- Use the first `session_meta` as the session identity, so a fork with embedded parent metadata is listed as `UNSUPPORTED`.
- List unreadable sessions with a reason instead of hiding them.
- Reject `0` and negative numbers in interactive selection. They used to pick an item from the end of the list.
- Quote paths in the printed resume command.
- Keep other profiles usable when one `CODEX_HOME` is a symlink.
- Do not refresh the workspace Git index. Report `dirty` as unknown when `git status` fails.
- Ignore processes and file descriptors that disappear during the `/proc` scan.
- `doctor` respects `CODEX_MIGRATE_HOME_ROOT`. Home discovery uses the current user home instead of `/root`.

Changed:

- `verify` exits with code 4 when the session cannot be verified.
- Abbreviated options such as `--app` are rejected.
- `list --cwd` accepts relative paths, trailing slashes, and symlinks.
- Titles fall back to the first user message when the session index has none.
- Plans include `warnings`, for example when the copied session is archived.

Removed:

- SQLite reads, the fault-injection parameter in `apply_migration`, the `.codex-migrate-staging` directory, and unused helpers.

## 0.3.0 - 2026-12-20

- Add fast-forward session sync for the same UUID across local profiles.
- Report `READY`, `FAST_FORWARD`, `ALREADY_SYNCED`, `DESTINATION_NEWER`, and `CONFLICT` from a byte comparison.
- Fast-forward only when the destination rollout is an older prefix of the source. Do not merge diverged histories.
- Back up the destination before replacement, recheck hashes, locks, and processes immediately before commit, and restore the backup on rollback.
- Stop treating the `codex-migrate` process itself as an interactive Codex session when the destination profile is named `codex`.
- Discover and migrate among `codex`, `codex1`, `codex2`, `codex3`, and `codex4`.

## 0.2.0 - 2026-12-20

- Support one completed compacted rollout when the newest compaction record is replayable.
- Keep legacy compacted rollouts, multi-rollout sessions, forks, and `history_base` unsupported.
- Treat an idle app-server daemon as non-conflicting. Block an interactive Codex process or an active rollout writer.
- Treat a leftover writer-lock file as inactive unless its `flock` is held.
- Dry-run, apply, verify, and rollback use the same compacted checks and still refuse overwrite, source mutation, and post-resume rollback.
- Record the authorized native resume verification without storing session content.

## 0.1.0 - 2026-12-20

- Initial MVP.
- Profile discovery, session listing, inspect, dry-run, apply, verify, history, and rollback.
- Byte-identical copy for one completed rollout without `history_base`.
- Safe refusal for compacted, multi-rollout, forked, `history_base`, locked, conflicting, and unsupported-version sessions.
- Synthetic unit and integration tests.
- Install and uninstall scripts prepared and not executed.
