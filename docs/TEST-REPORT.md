# Test report

Date: 2026-12-20 to 2026-12-23
Tool: codex-migrate 0.6.2

## Commands

```bash
python3 -m unittest discover -s tests -t .
tests/native/run.sh
```

The first command runs synthetic tests with temporary homes and skips the native cases. The second runs real binaries with a local model server inside a network-isolated Bubblewrap sandbox. Mixed tests run when Claude and Grok are also installed. No login or paid model endpoint is used.

## Results

| Suite | Tests | Result |
|---|---|---|
| Unit and CLI | 178 | Passed |
| Native Codex, on 0.179.0 and on 0.180.0 | 16 each | Passed |
| Native mixed profiles, on 0.179.0 and on 0.180.0 | 12 each | Passed |

## Mixed resume checks

Two tests use the built-in Codex `openai` provider with `gpt-6.3-astra` and `high` in the destination config. Grok targets a previously initialized home and Claude targets a fresh second home. Both exercise CLI apply and verify, direct app-server `thread/resume`, inspection and a second verify. They check the three values in SQLite before and after resume and in both the response and the returned thread. They also delete the test row and resume again so Codex must rebuild the metadata from the rollout alone. No OpenAI turn is submitted.

The other mixed tests inspect ordered message content in requests received by the mock model. The harness uses Codex 0.179.0 and 0.180.0, Claude Code 2.1.357 and Grok Build 2.0.25. The mock model records the requested model and answers 404 for a model it does not know.

Five tests resume in the interactive interface without a model option, submit a prompt, and check the screen for model warnings, the requested model and the earlier conversation: Codex → Claude, Claude → Codex, Grok → Codex, Codex → Grok, and a session returned to its original Claude profile. Another test imports a Claude session into one Codex profile, copies it to a second, resumes there and returns to Claude.

| Route | Checked |
|---|---|
| Codex → Claude → Grok → Codex → Grok → Claude → Codex | New work after each hop, prior context delivered on return, immediate reverse plan already synced |
| Claude A → Claude B → Claude A → Codex → Claude B | Native JSONL copy and fast-forward, cold Codex resume with both turns displayed, continued work in Claude |
| Grok → Claude → Grok → Codex | Grok-generated store, native Markdown export, resumed Grok and cold Codex context |
| Codex A → Claude A → Codex B → Codex A → Claude B → Claude A | Independently imported histories with one UUID, resumed original profiles receive the new conversation |

Synthetic cases also cover six repeated mixed loops, branch selection, interrupted replies, two-file rollback after a forced kill, pending WALs, stale backups, changed sources, divergent native tool records and rejected paths.

A separate 0.6.0 synthetic stress run transferred 2,002 messages from Codex A through Claude and Grok to Codex B. It compared every role and text at each hop, including Unicode, repeated replies and embedded Markdown headings, then rolled back the last import and checked that no destination rollout remained.

## Real session check

On 2026-12-23 every session in the local profiles was converted into empty temporary homes, 492 conversions in total. Real profiles were only read. All sessions with a conversation converted, except sessions that were open and three without a leading user message, which Grok imports require. Each converted file was read back and compared with its source. No model was called.

Removing the synthetic model marker, the Grok workspace path, the queued prompt rule, the API error rule or the process start check makes a test fail.

## Native resume checks

Each check reads the conversation back through the Codex app-server and, where the session continues, inspects the request that Codex sends to the model.

| Case | Checked |
|---|---|
| 12 migrations among four profiles, new work with a tool call after each | Every earlier question and tool result reaches the model, all turns are displayed, one rollout per profile, one list entry |
| Compaction in both directions | The compacted context is identical after each migration |
| App-server that stays running and had the session loaded before | It shows and continues the migrated history |
| Settings changed in the older profile | No conflict, full history displayed |
| New work in both profiles | `CONFLICT`, both histories intact |
| Rollback after Codex indexed the newer history | Removed turns disappear, new turns appear |
| Codex killed in the middle of a turn | The turn is shown as interrupted, the session continues in both profiles |
| Cut-off last record | The session continues in both profiles |
| Codex and the tool at the same time | Each refuses while the other holds the session. Other sessions keep working |
| Compressed source | Source unchanged, destination plain, round trip complete |
| Archived destination, with and without its file | Full history after `codex unarchive` |
| Reverted session | All branches displayed in an existing and in a new profile, rollback selects the earlier branch |
| Forked session | Refused without its parent, complete after the parent was migrated |

Removing the index reset, the branch index copy, the branch selection, the writer lock, or the settings rule from the source makes a native test fail.

## Unit and CLI coverage

| Area | Cases |
|---|---|
| Round trips | 40 migrations between two profiles, 20 through four profiles, alternating order, repeated apply |
| Comparison | 400 random pairs against a direct prefix search, settings records, unknown and damaged records |
| Crash recovery | `SIGKILL` at nine points of an apply and five points of a rollback, each followed by a successful retry |
| Locks | Codex writer lock protocol, busy coordination lock, leftover lock files, symlinked lock file, processes writing a rollout |
| Safety | Symlinks, permissions, path confinement, damaged backups and manifests, no overwrite, disk failure, locked database, no conversation text in state files |
| Rollback | Manifests of 0.1.0 and 0.4.0 format, changed, moved, forked, and reverted sessions |

## Historical 0.5.0 mutation testing

459 generated source mutations in 13 modules: 405 were detected. The other 54 were reviewed one by one. Most cannot be seen by a test: disk flushes, default values, polling details, and checks that repeat an earlier one. The rest concern display titles, handling of invalid list input, and boundary cases without effect on stored data.

## Historical 0.5.0 performance

Synthetic data, same machine, median of five runs each, alternating order. The profile holds 151 sessions with 283 MB. The migrated session has 156 MB.

| Operation | 0.4.0 time | 0.5.0 time | 0.4.0 read / written | 0.5.0 read / written |
|---|---|---|---|---|
| List 151 sessions | 1.50 s | 1.35 s | 285 / 0 MB | 285 / 0 MB |
| List one small session | 0.07 s | 0.07 s | 1 / 0 MB | 2 / 0 MB |
| Plan, new copy | 0.93 s | 0.88 s | 158 / 0 MB | 315 / 0 MB |
| Apply, new copy | 3.13 s | 1.65 s | 1410 / 313 MB | 784 / 157 MB |
| Plan, fast-forward | 1.66 s | 1.14 s | 581 / 0 MB | 455 / 0 MB |
| Apply, fast-forward | 4.64 s | 2.51 s | 2255 / 454 MB | 1347 / 297 MB |
| Plan, already synced | 1.79 s | 1.09 s | 628 / 0 MB | 471 / 0 MB |
| Verify | 0.94 s | 0.76 s | 158 / 0 MB | 158 / 0 MB |

Peak memory is 17 to 20 MB for 0.4.0 and 19 to 23 MB for 0.5.0. It does not grow with the session. Backup size is 0 MB instead of 157 MB for a new copy, and 141 MB instead of 297 MB for the fast-forward.

## Not covered

- Native resume with a real account and the real model service
- Codex CLI versions other than 0.179.0 and 0.180.0

Production checks were limited to read-only inspection, discovery and dry-run. All transfer and rollback tests used temporary profiles.
