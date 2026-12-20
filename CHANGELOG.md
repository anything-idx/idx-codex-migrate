# Changelog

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
