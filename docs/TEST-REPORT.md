# Test report

Date: 2026-12-20
Tool: codex-migrate 0.4.0
Command: `python3 -m unittest discover -s tests -t . -v`
Working directory: `/opt/codex-migrate`

## Result

79 tests, all passed. Tests use a fake `codex` executable and temporary homes, so no installed CLI is needed.

## Covered cases

| Area | Cases |
|---|---|
| Session scan | Completed, interrupted, and running turns, event aliases, compaction, forks, embedded parent metadata, `history_base`, multiple and compressed rollouts, corrupted input |
| Discovery | Titles, unreadable sessions, `--cwd` normalization, archived sessions, no writes while listing |
| Processes and locks | Argument-based classification, prompts that mention `app-server`, idle and writing app-server, exited or unreadable processes, held and stale writer locks, exclusive migration lock |
| Planning | Unsupported classes and versions, symlinked destinations, permissions, shell-safe resume command, workspace state |
| Apply | Byte and mtime preservation, sync states, source or destination changes and writer locks before commit, no overwrite, disk failure, stale staging file, private state files |
| Rollback | Copy and fast-forward, changed, moved, or missing destination, damaged backup, interrupt and `SIGKILL` around publish, repeated rollback, path confinement, 0.1.0 manifests, invalid IDs |
| CLI | Full cycle, exit codes, interactive selection, closed pipe, self-detection |

## Additional checks for this release

- 33 deliberate source mutations were each detected by the suite.
- The full suite passed 20 runs, five in sequence on each of four parallel workers, with `ResourceWarning` as an error.
- Listing 106 local sessions gave the same data as 0.3.0, except for 10 interrupted sessions that are now supported and 20 sessions that now have a title.
- A 37 MB copy of a local session went through copy, verify, rollback, fast-forward, and rollback in temporary homes with identical bytes.

## Production boundary

No production profile was modified in this release step. Dry-runs against local profiles left the rollout trees unchanged.

File copy or fast-forward success is not evidence of native resume.
