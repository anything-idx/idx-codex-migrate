#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PREFIX_BIN="/usr/local/bin"
CONFIG_DIR="/etc/codex-migrate"
STATE_DIR="/var/lib/codex-migrate"
LOG_DIR="/var/log/codex-migrate"
LOCK_DIR="/run/lock/codex-migrate"
PYTHON="/usr/bin/python3"

need() {
  command -v "$1" >/dev/null 2>&1 || {
    echo "missing dependency: $1" >&2
    exit 1
  }
}

need "$PYTHON"

"$PYTHON" - <<'PY'
import sys
if sys.version_info < (3, 10):
    raise SystemExit("Python 3.10 or newer is required")
print("python", sys.version.split()[0])
PY

found=0
for tool in codex claude grok; do
  if command -v "$tool" >/dev/null 2>&1; then
    "$tool" --version
    found=1
  fi
done
if (( ! found )); then
  echo "install Codex, Claude Code or Grok Build first" >&2
  exit 1
fi

if [[ "$(id -u)" -ne 0 ]]; then
  echo "install.sh must run as root" >&2
  exit 1
fi

if [[ "$ROOT" != "/opt/codex-migrate" ]]; then
  echo "source is not /opt/codex-migrate; copy the tree there before installing" >&2
  exit 1
fi

install -d -m 0700 "$CONFIG_DIR" "$STATE_DIR" "$STATE_DIR/backups" "$STATE_DIR/migrations" "$LOG_DIR" "$LOCK_DIR"

if [[ ! -e "$CONFIG_DIR/profiles.json" ]]; then
  install -m 0600 "$ROOT/config/profiles.example.json" "$CONFIG_DIR/profiles.json"
  echo "wrote $CONFIG_DIR/profiles.json"
else
  echo "kept existing $CONFIG_DIR/profiles.json"
fi

cat > "$PREFIX_BIN/codex-migrate" <<'EOF'
#!/usr/bin/env bash
export CODEX_MIGRATE_RUNTIME=1
exec /usr/bin/python3 /opt/codex-migrate/codex-migrate "$@"
EOF
chmod 0755 "$PREFIX_BIN/codex-migrate"

echo "installed $PREFIX_BIN/codex-migrate"
echo "profile directories and shell aliases were not modified"
