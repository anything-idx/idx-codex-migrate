# Install

The CLI is installed at `/usr/local/bin/codex-migrate` and reads the source tree in `/opt/codex-migrate`.

## Requirements

- Linux
- Python 3.11 or newer includes TOML support. On Python 3.10 install `tomli` for Grok and Claude imports into Codex, for example with `apt install python3-tomli` on Debian or Ubuntu.
- The CLI for each selected profile on `PATH` (see [tested versions](docs/COMPATIBILITY.md))
- `zstd` on `PATH`, only for compressed sessions
- `bwrap` on `PATH`, only for `tests/native/run.sh`
- root, for the planned install paths

## Install

Re-run only when the wrapper or runtime directories need to be restored:

```bash
cd /opt/codex-migrate
bash scripts/install.sh
```

The script:

- checks Python and the versions of available CLIs
- creates `/etc/codex-migrate`, `/var/lib/codex-migrate`, `/var/log/codex-migrate`, and `/run/lock/codex-migrate`
- writes `profiles.json` only when that file does not already exist
- installs `/usr/local/bin/codex-migrate`
- leaves profile directories unchanged
- does not modify shell aliases

The install is safe to re-run. Existing configuration is kept.

## Source-tree use

```bash
/opt/codex-migrate/codex-migrate --help
```

The installed wrapper sets `CODEX_MIGRATE_RUNTIME=1`, so apply state goes to `/var/lib/codex-migrate`. A source run without that variable also uses `/var/lib/codex-migrate` when that directory exists, otherwise `/opt/codex-migrate/.runtime`. Tests use a temporary `CODEX_MIGRATE_STATE`.

## Uninstall

```bash
bash /opt/codex-migrate/scripts/uninstall.sh
```

Uninstall removes the CLI wrapper only. It does not delete backups, migration history, or configuration.
