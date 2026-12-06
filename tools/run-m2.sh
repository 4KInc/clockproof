#!/bin/sh
# M2 gate, run from the Mac with the Pico on USB and wired to GPIO 5 (and 6).
#   tools/run-m2.sh [pulses] [hz] [label] [-- sampler args]
# Default: 1,000,000 pulses at 1250 Hz on both channels, under full load on cores 0-2.
# Results are appended to ~/cp/m2-results.log on the Pi and to results/m2.log here.
set -eu
n=${1:-1000000}
hz=${2:-1250}
label=${3:-m2}
[ $# -ge 3 ] && shift 3 || shift $#
[ "${1:-}" = "--" ] && shift
host=${CP_HOST:-qnxuser@qnxpi.local}
ssh_pi() { ssh -o MACs=hmac-sha2-256 "$host" "$@"; }
repo=$(cd "$(dirname "$0")/.." && pwd)
mp=${MPREMOTE:-$repo/.venv/bin/mpremote}

secs=$(( n / hz + 30 ))
echo "M2: $n pulses at $hz Hz (~$(( n / hz )) s), load for $secs s"

"$mp" cp "$repo/pico/pulsegen.py" :pulsegen.py >/dev/null
ssh_pi "sudo -n sh cp/cp-m2.sh start $secs $*"
"$mp" exec "import pulsegen; pulsegen.go($n, $hz, both=True)"
sleep 1
mkdir -p "$repo/results"
set +e
ssh_pi "sudo -n sh cp/cp-m2.sh finish $n $label" | tee -a "$repo/results/m2.log"
rc=$?
set -e
[ $rc -eq 0 ] && echo "M2 run PASSED" || echo "M2 run FAILED (exit $rc)"
exit $rc
