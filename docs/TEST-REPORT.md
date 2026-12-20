# Test report

Date: 2026-12-20
Tool: codex-migrate 0.2.0
Command: `python3 -m unittest discover -s tests -v`
Working directory: `/opt/codex-migrate`

## Result

30 tests, all passed.

## Covered cases

| Case | Result |
|---|---|
| Single rollout hash preserved, source unchanged | Pass |
| Replayable compacted session is ready and copies bytes unchanged | Pass |
| Compacted copy verifies and rolls back while destination bytes are unchanged | Pass |
| Non-replayable compacted session refused | Pass |
| Multiple rollouts refused | Pass |
| Forked session refused | Pass |
| `history_base` refused | Pass |
| Missing dependency detected | Pass |
| Circular dependency detected | Pass |
| Active writer lock blocked | Pass |
| Stale writer-lock file does not block | Pass |
| Destination interactive process blocked | Pass |
| Idle app-server does not block dry-run | Pass |
| Default home process without `CODEX_HOME` detected | Pass |
| UUID conflict blocked | Pass |
| Corrupted JSONL rejected | Pass |
| Source-change fault leaves source intact | Pass |
| Interrupted migration leaves destination empty | Pass |
| Concurrent migration lock rejected | Pass |
| Rollback of unchanged destination | Pass |
| Rollback refused after destination change | Pass |
| Account metadata bytes unchanged | Pass |
| Unsupported Codex version refused | Pass |
| Workspace warning | Pass |
| Uncommitted changes warning | Pass |
| Symlink path and traversal rejected | Pass |
| World-writable rollout rejected | Pass |
| CLI list, inspect, dry-run, apply, verify, history, rollback | Pass |

## Production integration

One authorized compacted paginated session was copied between two local profiles and resumed with a read-only sandbox. The source bytes stayed unchanged. The destination continued the same session and answered context checks from before compaction. Session identifiers, hashes, and conversation text are omitted here.

After that resume, the destination rollout had changed, so automatic rollback correctly refused to delete it.

## Not covered by the synthetic suite

- Native resume of multi-rollout, forked, or `history_base` sessions
- Resume with `cli_resume_account_check` enabled
