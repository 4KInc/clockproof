#!/bin/sh
# Copy the Pi binaries and target scripts to the board, into ~/cp (never ~/ul).
#   scripts/deploy.sh [user@host]      default qnxuser@qnxpi.local
# examples/registry.pub (the pinned registry PUBLIC key) lands in ~/cp for cp-setup.sh to install.
# QNX's quick-start image asks for hmac-sha2-256 on some clients; harmless elsewhere.
#
# Files go to a staging folder first and are then renamed over the old ones:
# QNX refuses to overwrite a program that is running (e.g. one slm supervises),
# but a rename replaces it, and the running copy keeps going until it restarts.
set -eu
host=${1:-qnxuser@qnxpi.local}
repo=$(cd "$(dirname "$0")/.." && pwd)
files=$(find "$repo"/build/aarch64le -maxdepth 1 -type f; ls "$repo"/build/secpol.bin 2>/dev/null; ls "$repo"/examples/registry.pub 2>/dev/null; ls "$repo"/scripts/target/*.sh "$repo"/scripts/target/*.xml "$repo"/scripts/target/*.py 2>/dev/null || true)
[ -n "$files" ] || { echo "nothing to deploy: run scripts/build.sh first" >&2; exit 1; }
ssh -o MACs=hmac-sha2-256 "$host" 'mkdir -p cp/.incoming && rm -f cp/.incoming/*'
# shellcheck disable=SC2086
scp -q -o MACs=hmac-sha2-256 $files "$host":cp/.incoming/
ssh -o MACs=hmac-sha2-256 "$host" 'for f in cp/.incoming/*; do mv -f "$f" cp/ || exit 1; done'
echo "deployed to $host:cp/"
