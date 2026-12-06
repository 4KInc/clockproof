#!/bin/sh
# Build the Pi 5 binaries in the qnx800 Docker image (x86_64 under emulation on a Mac).
#   scripts/build.sh            -> make qnx
#   scripts/build.sh <targets>  -> make <targets>
# Mounts only the SDP (read-only), the QNX licence folder (qcc needs it writable) and this repo.
set -eu
repo=$(cd "$(dirname "$0")/.." && pwd)
[ $# -eq 0 ] && set -- qnx
docker run --rm --platform linux/amd64 \
  -v "$HOME/qnx800:/home/$USER/qnx800:ro" \
  -v "$HOME/.qnx:/home/$USER/.qnx" \
  -v "$repo:/home/$USER/clockproof" \
  -w "/home/$USER/clockproof" \
  qnx800:latest \
  bash -c 'source ~/qnx800/qnxsdp-env.sh >/dev/null && make "$@"' make "$@"
