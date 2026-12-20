#!/usr/bin/env bash
# Remove the CLI wrapper only. Backups, history, and configuration stay in place.
set -euo pipefail

if [[ "$(id -u)" -ne 0 ]]; then
  echo "uninstall.sh must run as root" >&2
  exit 1
fi

if [[ -e /usr/local/bin/codex-migrate ]]; then
  rm -f /usr/local/bin/codex-migrate
  echo "removed /usr/local/bin/codex-migrate"
else
  echo "CLI wrapper was not installed"
fi

echo "kept /etc/codex-migrate, /var/lib/codex-migrate, and /var/log/codex-migrate"
echo "CODEX_HOME directories and shell aliases were not modified"
