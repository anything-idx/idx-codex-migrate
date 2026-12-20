# Test report

Date: 2026-12-20
Tool: codex-migrate 0.1.0
Command: `python3 -m unittest discover -s tests -v`
Working directory: `/opt/codex-migrate`

## Result

26 tests, all passed.

## Covered cases

| Case | Result |
|---|---|
| Single rollout hash preserved, source unchanged | Pass |
| Compacted session refused | Pass |
| Multiple rollouts refused | Pass |
| Forked session refused | Pass |
| `history_base` refused | Pass |
| Missing dependency detected | Pass |
| Circular dependency detected | Pass |
| Active writer lock blocked | Pass |
| Destination Codex process blocked | Pass |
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

## Not run

- Native Codex login and resume in an isolated lab
- Migration of any real session under `/root/.codex1` through `/root/.codex4`
- Global installation

File copy success in these tests is not evidence of context preservation.
