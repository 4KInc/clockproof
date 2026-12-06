#!/bin/sh
# Sampler timing matrix on the Pi, as root: hr timer vs spin, idle vs loaded.
#   sudo sh ~qnxuser/cp/cp-latency.sh [secs] > /tmp/cp-latency.txt 2>&1
# Nothing else from Clockproof may be running (cp-run.sh stop first).
set -u
CP=/data/home/qnxuser/cp
SECS=${1:-30}

run() { # label, sampler flags, load flags ("" = no load)
    echo "### $1"
    echo "\$ odo-sampler $2; load: ${3:-none}"
    rm -f /tmp/cp-lat.err
    nohup "$CP/odo-sampler" $2 </dev/null >/dev/null 2>/tmp/cp-lat.err &
    sleep 2
    "$CP/odo-ticks" -s /tmp/cp-lat.snap >/dev/null
    if [ -n "$3" ]; then
        "$CP/odo-load" -t "$SECS" $3 </dev/null >/dev/null 2>&1
    else
        sleep "$SECS"
    fi
    "$CP/odo-ticks" -d /tmp/cp-lat.snap
    slay -f odo-sampler 2>/dev/null
    sleep 1
    grep -E "stopped|armed|denied" /tmp/cp-lat.err
    echo
}

if pidin -F "%N" | grep -q "odo-"; then echo "stop Clockproof first (cp-run.sh stop)"; exit 1; fi
echo "# Sampler timing matrix, $SECS s per run, QNX $(uname -r), $(date). Sampler: core 3, FIFO 60, 100 us, drops root. Max values are 1 us histogram buckets within the window; late_max/gap_max since start include start-up."
run "1. hr timer, idle"                       "-m timer" ""
run "2. hr timer, load cores 0-2, 8 MiB"      "-m timer" "-b 8"
run "3. hr timer, load cores 0-2, 1 MiB"      "-m timer" "-b 1"
run "4. spin (default), idle"                 "-m spin"  ""
run "5. spin (default), load cores 0-2, 8 MiB" "-m spin" "-b 8"
run "6. spin (default), load cores 0-2, 1 MiB" "-m spin" "-b 1"
echo "### interrupts"
pidin irqs | grep -v "^ *1 *[0-9]* /proc/boot/procnto" | head -40
