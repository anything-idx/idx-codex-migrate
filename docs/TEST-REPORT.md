# Test report

Date: 2026-12-20
Tool: codex-migrate 0.3.0
Command: `python3 -m unittest discover -s tests -v`
Working directory: `/opt/codex-migrate`

## Result

34 tests, all passed.

## Covered cases

| Case | Result |
|---|---|
| Single rollout hash preserved, source unchanged | Pass |
| Replayable compacted session copies bytes unchanged | Pass |
| Fast-forward of a compacted prefix, including rollback restore | Pass |
| Identical rollouts return `ALREADY_SYNCED` | Pass |
| Newer destination returns `DESTINATION_NEWER` | Pass |
| Diverged rollouts return `CONFLICT` and refuse apply | Pass |
| Fast-forward refuses a destination change before commit | Pass |
| Non-replayable compacted session refused | Pass |
| Multiple rollouts refused | Pass |
| Forked session refused | Pass |
| `history_base` refused | Pass |
| Active writer lock blocked | Pass |
| Destination interactive process blocked | Pass |
| Profile name `codex` does not block its own dry-run | Pass |
| Idle app-server does not block dry-run | Pass |
| Copy rollback and post-change rollback refusal | Pass |
| CLI list, inspect, dry-run, apply, verify, history, rollback | Pass |

## Production boundary

These tests use synthetic homes only. No production session was fast-forwarded in this release step.

File copy or fast-forward success is not evidence of native resume.
