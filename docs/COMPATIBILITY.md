# Compatibility

Checked on 2026-12-20 against the installed CLI and official sources.

## Installed CLI

`codex-cli 0.179.0`

Release tag referenced: [rust-v0.179.0](https://github.com/openai/codex/releases/tag/rust-v0.179.0).

## Matrix

| Codex CLI | Apply | Notes |
|---|---|---|
| 0.179.0 | Allowed | Writer lock, databases, and rollout layout were checked in the source of this release |
| Any other version, including pre-releases | `UNSUPPORTED` | Run `tests/native/run.sh` with that binary before widening the matrix |

## Session classes on 0.179.0

| Class | Result | Native resume tested |
|---|---|---|
| Single rollout, repeated round trips | Supported | Yes |
| Compacted, including records without `replacement_history` | Supported | Yes, with `replacement_history` |
| Last turn interrupted or never finished, session not open | Supported | Yes, after a killed Codex process |
| Cut-off last record | Supported | Yes |
| Compressed `.jsonl.zst` on either side | Supported with `zstd` | Yes |
| Archived | Supported, needs `codex unarchive` | Yes |
| Reverted | Supported | Yes |
| Forked, parent at the destination | Supported | Yes |
| Forked, parent missing | `UNSUPPORTED` | Not applicable |
| Open in Codex | `BLOCKED` | Yes |

Native tests run the real binary without network, with a local model server and temporary profiles. They do not use an account.

## Upstream notes rechecked

- [Issue #69055](https://github.com/openai/codex/issues/69055): copying rollouts without the matching history projection can drop inherited paginated history. This is why the tool copies the history rows of earlier branches together with the files.
- [Issue #50859](https://github.com/openai/codex/issues/50859): a persistent app-server can keep previous auth after `auth.json` changes inside one home. This tool migrates between separate homes and does not swap credentials.
- [Issue #20165](https://github.com/openai/codex/issues/20165): the resume picker can omit a session that direct UUID resume can still open. Discovery scans rollout files and does not trust the picker.
- [PR #58890](https://github.com/openai/codex/pull/58890): `cli_resume_account_check` is disabled by default. When enabled, UUID resume rejects a creator user or account mismatch. This tool does not enable or bypass that check.

## Not verified

- Native resume with a real account and the real model service in this release. An authorized resume was done once with release 0.2.0.
- Any Codex CLI version other than `0.179.0`.
- Resume when `cli_resume_account_check` is enabled and the destination login differs from the session creator.
- Whether every session picker lists a migrated session.
