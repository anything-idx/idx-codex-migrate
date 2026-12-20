# Compatibility

Checked on 2026-12-20 against the installed CLI and official sources.

## Profile and storage matrix

| Tool | Version | Profile root | Session data |
|---|---|---|---|
| Codex | 0.179.0 | `CODEX_HOME` | Active or archived JSONL rollouts with optional Zstandard compression |
| Claude Code | 2.1.353 | `CLAUDE_CONFIG_DIR` | `projects/<encoded-cwd>/<uuid>.jsonl` |
| Grok Build | 2.0.25 unified | `GROK_HOME` | `agent-host/sessions/<uuid>/session.sqlite` and `meta.json`, host-native manifest v1 |

The selected CLI versions must match the matrix. A third tool can be absent. Profile roots must already exist. The native offline suite exercised all six directed tool pairs, return transfers with new messages, independently imported copies and two Claude homes. Temporary homes contained synthetic data.

### Conversion boundaries

- Claude transfers between homes copy the main JSONL. Subagent files, snapshots, paste cache and application state stay in the original profile. Conversion follows the latest parent chain, excludes sidechains, summary records and tool blocks, and rejects missing parents or ambiguous UUIDs. New Claude destinations currently require a project directory name of at most 200 characters.
- Grok transfers use the standalone local Build store. Cloud sessions, the separate daemon store, legacy renderer stores, encrypted blobs and legacy ACP update logs are outside this matrix. The adapter verifies content addresses and reconstructs the ordered prompt and reply text. A nonempty SQLite journal or WAL blocks conversion. New conversations must begin with a user message.
- Mixed transfers preserve the selected conversation. A Codex fork or revert uses the available ancestor segments up to the recorded byte offsets. Other native branches stay in Codex. Incomplete JSONL or an unsupported inline rollback can prevent conversion even when native Codex can resume the rollout.
- An import into an empty Codex or Claude profile gets a new local import marker and retains the original session UUID. Single-rollout Codex conflicts and Claude histories with different import origins use the text comparison. Matching native origins keep their stricter native history checks.
- The destination may compact long histories when resumed. The conversion step makes no model requests and cannot guarantee how much a provider retains in a context window.

### Mixed imports into Codex 0.179.0

A direct UUID resume on an initialized home can [rebuild a missing index row with an empty provider](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/rollout/src/state_db.rs#L614-L629). The [resume path](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/app-server/src/request_processors/thread_processor.rs#L4612-L4639) can then select that saved value. In a fresh home the initial backfill may supply a default, masking a missing header.

New imports write `session_meta.model_provider` and `turn_context.model` with optional `effort`, following [Codex metadata extraction](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/state/src/extract.rs#L117-L182). The [default provider](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/core/src/config/mod.rs#L4376-L4380) is `openai` when omitted. The writer uses `legacy` history for a self-contained rollout. Both `legacy` and `paginated` passed the direct resume check. A synthetic `thread_settings_applied` snapshot is unnecessary and could override destination permissions.

The importer reads the home configuration. It does not resolve command-line, managed policy or per-project overrides. The SQLite directory for mixed imports must be inside that profile. Direct `thread/resume` with the built-in `openai` provider was tested offline on initialized and fresh homes without submitting a model request.

### Evidence

The [Codex CLI documentation](https://developers.openai.com/codex/cli/features/) covers session continuation. Anthropic documents [Claude Code session persistence](https://code.claude.com/docs/en/how-claude-code-works) and [profile environment variables](https://code.claude.com/docs/en/env-vars). The [Grok Build guide](https://github.com/xai-org/grok-build/blob/main/crates/codegen/xai-grok-pager/docs/user-guide/01-getting-started.md) describes UUID resume. The bundled Grok guide also describes a legacy `sessions/<encoded-cwd>` store. Storage decisions here follow the files the installed binaries produced and the history they actually submitted to a local mock model. These private formats can change between releases.

## Codex release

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
