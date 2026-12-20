# Compatibility

Checked on 2026-12-20 against the installed CLI and official sources.

## Installed CLI

`codex-cli 0.179.0`

Release tag referenced: [rust-v0.179.0](https://github.com/openai/codex/releases/tag/rust-v0.179.0).

## Matrix

| Codex CLI | MVP apply | Notes |
|---|---|---|
| 0.179.0 | Allowed only for supported session class | Other versions are refused for `--apply` |
| Any other version | Refused | Re-verify rollout layout before widening the matrix |

## Session classes on 0.179.0

| Class | Discovery | Apply |
|---|---|---|
| Completed single rollout, no `history_base` | Yes | Yes, byte copy |
| Compacted | Yes | `UNSUPPORTED` until native resume is tested |
| Multiple rollouts | Yes | `UNSUPPORTED` |
| Forked | Yes | `UNSUPPORTED` |
| `history_base` | Yes | `UNSUPPORTED` |
| Missing dependency | Yes | `UNSUPPORTED` |
| Circular dependency | Yes | `UNSUPPORTED` |
| Active writer or in-progress turn | Yes | `BLOCKED` |

## Upstream notes rechecked

- [Issue #69055](https://github.com/openai/codex/issues/69055): copying rollouts without the matching history projection can drop inherited paginated history. This is why MVP does not copy only the latest file of a `history_base` session.
- [Issue #50859](https://github.com/openai/codex/issues/50859): a persistent app-server can keep previous auth after `auth.json` changes inside one home. This tool migrates between separate homes and does not swap credentials. Destination Codex processes must be idle before apply.
- [Issue #20165](https://github.com/openai/codex/issues/20165): the resume picker can omit a session that direct UUID resume can still open. Discovery in this tool scans rollout files and does not trust the picker.

## Verified locally

- CLI reports `0.179.0`.
- Synthetic tests cover the matrix above.

## Not verified

- Process detection was checked read-only against live homes that export `CODEX_HOME`, and against a synthetic default home. A process is treated as active when its executable name is `codex` or starts with `codex-`.
- Native `codex resume` of a migrated real or lab session.
- Whether destination SQLite reconstruction lists the copied rollout.
- Cross-user resume behavior when `cli_resume_account_check` is enabled or disabled on a live account.
