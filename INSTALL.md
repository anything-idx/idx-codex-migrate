# Install

Global installation is prepared but not performed in the current phase.

## Requirements

- Linux
- Python 3.10 or newer, standard library only
- `codex` CLI on `PATH`
- root, for the planned install paths

## Planned install

After approval:

```bash
cd /opt/codex-migrate
bash scripts/install.sh
```

The script:

- checks Python and `codex --version`
- creates `/etc/codex-migrate`, `/var/lib/codex-migrate`, `/var/log/codex-migrate`, and `/run/lock/codex-migrate`
- writes `profiles.json` only when that file does not already exist
- installs `/usr/local/bin/codex-migrate`
- does not modify any `CODEX_HOME`
- does not modify shell aliases

The install is safe to re-run. Existing configuration is kept.

## Source-tree use before install

```bash
/opt/codex-migrate/codex-migrate --help
```

Mutable state for source runs stays under `/opt/codex-migrate/.runtime` if an apply is executed. Tests use a temporary `CODEX_MIGRATE_STATE`.

## Uninstall

```bash
bash /opt/codex-migrate/scripts/uninstall.sh
```

Uninstall removes the CLI wrapper only. It does not delete backups, migration history, or configuration.
