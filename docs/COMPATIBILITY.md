# Compatibility

Checked on 2026-12-20 against the installed CLI and official sources.

## Installed CLI

`codex-cli 0.179.0`

Release tag referenced: [rust-v0.179.0](https://github.com/openai/codex/releases/tag/rust-v0.179.0).

## Matrix

| Codex CLI | Apply | Notes |
|---|---|---|
| 0.179.0 | Allowed only for a supported session class | Other versions are refused for `--apply` |
| Any other version, including pre-releases | Refused, dry-run reports `UNSUPPORTED` | Re-verify rollout layout before widening the matrix |

## Session classes on 0.179.0

| Class | Discovery | Apply |
|---|---|---|
| Completed single rollout, no `history_base` | Yes | Yes, byte copy or fast-forward |
| Single rollout whose last turn was interrupted | Yes | Yes, byte copy or fast-forward |
| Compressed `.jsonl.zst` rollout on either side | Yes | `UNSUPPORTED` |
| Compacted single rollout with replayable newest compaction | Yes | Yes, byte copy or fast-forward |
| Same UUID, identical destination bytes | Yes | `ALREADY_SYNCED` |
| Same UUID, destination is an older prefix | Yes | `FAST_FORWARD` |
| Same UUID, destination is newer | Yes | `DESTINATION_NEWER` |
| Same UUID, histories diverged | Yes | `CONFLICT` |
| Compacted rollout whose newest compaction is not replayable | Yes | `UNSUPPORTED` |
| Multiple rollouts | Yes | `UNSUPPORTED` |
| Forked | Yes | `UNSUPPORTED` |
| `history_base` | Yes | `UNSUPPORTED` |
| Missing dependency | Yes | `UNSUPPORTED` |
| Circular dependency | Yes | `UNSUPPORTED` |
| Active writer or in-progress turn | Yes | `BLOCKED` |

Replayable means the newest compacted record has `replacement_history` and `window_number`. Paginated history can stop there. Other history modes also need `resume_metadata`. The tool never rewrites those records.

## Upstream notes rechecked

- [Issue #69055](https://github.com/openai/codex/issues/69055): copying rollouts without the matching history projection can drop inherited paginated history. This is why the tool does not copy only the latest file of a `history_base` session.
- [Issue #50859](https://github.com/openai/codex/issues/50859): a persistent app-server can keep previous auth after `auth.json` changes inside one home. This tool migrates between separate homes and does not swap credentials.
- [Issue #20165](https://github.com/openai/codex/issues/20165): the resume picker can omit a session that direct UUID resume can still open. Discovery scans rollout files and does not trust the picker.
- [PR #58890](https://github.com/openai/codex/pull/58890): `cli_resume_account_check` is disabled by default. When enabled, UUID resume rejects a creator user or account mismatch. This tool does not enable or bypass that check.

## Verified locally

- CLI reports `0.179.0`.
- Synthetic tests cover the matrix above, including fast-forward, already-synced, newer-destination, and conflict cases.
- An authorized production copy of one compacted paginated session kept the source bytes unchanged and resumed on the destination profile with read-only sandbox. The destination continued from the prior context. Session content is not stored in this repository.
- Idle managed app-server daemons did not hold the tested session writer lock.

## Not verified

- Native resume of a copied session whose last turn was interrupted.
- How the destination refreshes its SQLite history projection after a fast-forward.
- Native resume for multi-rollout, forked, or `history_base` sessions.
- Native resume on a Codex CLI version other than `0.179.0`.
- Resume when `cli_resume_account_check` is enabled and the destination login differs from the session creator.
- Whether every destination picker lists the copied rollout after SQLite reconstruction.
