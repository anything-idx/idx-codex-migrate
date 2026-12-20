#!/bin/sh
set -eu

repo=$(cd "$(dirname "$0")/../.." && pwd)
codex=$(readlink -f "$(command -v "${CODEX_BIN:-codex}")")
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT INT TERM

bwrap --unshare-all --die-with-parent --new-session \
    --ro-bind / / --proc /proc --dev /dev \
    --tmpfs /root --tmpfs /home --tmpfs /tmp --tmpfs /opt --tmpfs /var/lib --tmpfs /run \
    --ro-bind "$codex" /tmp/bin/codex \
    --ro-bind "$repo" /tmp/repo \
    --bind "$work" /tmp/work \
    --clearenv \
    --setenv HOME /tmp/work \
    --setenv TMPDIR /tmp/work \
    --setenv PATH /tmp/bin:/usr/bin:/bin \
    --setenv MOCK_KEY synthetic \
    --setenv CODEX_MIGRATE_NATIVE 1 \
    --chdir /tmp/repo \
    python3 -B -m unittest "${@:-tests.native.test_resume}"
