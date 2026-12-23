# Changelog

## 0.6.2 - 2026-12-23

- Allow verification and mixed transfers after a native Codex copy of an import, even before Codex creates the thread index row.
- Support Codex 0.180.0 alongside 0.179.0. Accept plain Claude Code 2.1.x releases from 2.1.353 onward and warn above 2.1.357. Grok Build stays pinned to 2.0.25.
- Mark converted Claude replies as `<synthetic>` so Claude can use the profile default or restore the session's own model. Earlier imports can still show a harmless warning once about the model `imported`. Claude uses the default model.
- Include the workspace path in new Grok imports. Grok chooses and records the profile default on first resume and may display a one-time notice.
- Test interactive resume without model overrides and verify which model receives the earlier conversation.
- Preserve queued human prompts in Claude history and exclude API error text. Sessions imported from Claude by an earlier release that contain queued prompts or API error records can now compare as `CONFLICT`. Nothing is changed in that case.
- Check Claude process start times so a reused PID no longer blocks migration. Report a missing conversation before a missing workspace path.

## 0.6.1 - 2026-12-21

- Fix Codex resume after Grok and Claude imports. Validate destination model settings, write provider and turn context, and verify the thread index. Reapply to repair an untouched 0.6.0 import.

## 0.6.0 - 2026-12-20

- Migrate sessions among Codex, Claude Code and Grok Build profiles with dry-run, fast-forward, conflict detection, verification and rollback.
- Discover numbered Claude and Grok homes alongside Codex. Existing Codex configuration and migration manifests remain compatible.
- Preserve native Codex and Claude profile histories. Across formats, transfer visible user and assistant messages and keep tool state local.
- Exercise all six directions with native CLI binaries and local mock endpoints. See [compatibility](docs/COMPATIBILITY.md) and [test results](docs/TEST-REPORT.md).

## 0.5.0 - 2026-12-20

Upgrade notes:

- No data conversion is needed. Profiles, state directory, and earlier manifests stay valid.
- Scripts that treated exit code 3 as "already synced" must check `status` or `changed` instead.
- Scripts that read `dependencies`, `dependency_graph`, `sync`, or the top-level `previous_destination_sha256` must use `ancestors` and the entries in `files` or `rollouts`.
- Install `zstd` only if you need to migrate compressed sessions.

Added:

- Unlimited round trips of one session among any number of profiles. An existing copy at the destination never blocks by itself.
- Compare histories by record when bytes differ. `CONFLICT` reports where the profiles diverged, what each side added, and what to do next.
- Migrate reverted sessions with all their branches, and forked sessions whose parent session is already at the destination.
- Read compressed `.jsonl.zst` rollouts on both sides through the `zstd` command. The source stays compressed. The destination receives a plain file, as native resume does.
- `backups` reports backup sizes. `prune --older-than DAYS` removes backups of finished migrations on request.
- Optional test suite that runs the real Codex binary offline in a sandbox: `tests/native/run.sh`.

Fixed:

- A settings change alone no longer causes a false `CONFLICT`. Codex records `thread_settings_applied` when settings change without new conversation.
- Reset the Codex history index of a session when its rollout is replaced by different or shorter content. After a rollback, Codex used to show removed turns and hide new ones.
- Select the right branch in the Codex state database when a session was reverted in the source profile.
- Follow the archived state and path that the destination profile recorded for the session. An archived record without its file no longer makes a reported success impossible to resume.
- Accept a session whose last turn never finished when no Codex process has it open. A crash used to block it forever.
- Accept damaged or cut-off records. They are copied unchanged and reported. Codex skips them.

Changed:

- Hold the writer lock that Codex itself uses while copying and rolling back, on both profiles. Codex cannot open the session during the operation.
- Block only when this session is open. Other sessions, an open Codex window, and an idle app-server no longer block.
- `--apply` on an `ALREADY_SYNCED` session exits with 0 and reports `"changed": false`. It used to exit with 3.
- Refuse a session created by a newer Codex version than the installed one.
- A copy to a new location no longer stores a second copy of the rollout as backup. A fast-forward backs up only the replaced destination file.
- Manifests use `schema: 2`. Manifests from earlier releases can still be rolled back.
- `inspect` and plans replace `dependencies`, `dependency_graph`, and `sync` with `ancestors` and per-file details.

Removed:

- `CODEX_MIGRATE_SKIP_PROCESS_CHECK`. The narrower checks make it unnecessary.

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
