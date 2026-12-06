#!/bin/sh
# D1 on the Pi, as root: the sampler with and without its privilege drop, each for
# SECS seconds under full load on cores 0-2, compared on the same counters.
#   sudo sh ~qnxuser/cp/cp-d1.sh [secs] > /tmp/cp-d1.txt 2>&1
# Nothing else from Clockproof may be running (cp-run.sh stop first).
set -u
CP=/data/home/qnxuser/cp
SECS=${1:-60}

run() { # label, extra sampler flags
    echo "### $1: odo-sampler $2"
    rm -f /tmp/cp-d1.err
    nohup "$CP/odo-sampler" $2 </dev/null >/dev/null 2>/tmp/cp-d1.err &
    sleep 2
    echo "\$ pidin (sampler)"
    pidin -F "%a %b %N %p %U %V %J" | grep -E "pid|odo-sampler"
    "$CP/odo-ticks" -s /tmp/cp-d1.snap
    echo "\$ odo-load -t $SECS   (cores 0-2, FIFO 9)"
    "$CP/odo-load" -t "$SECS" </dev/null >/dev/null 2>&1
    echo "\$ odo-ticks -d (over the load)"
    "$CP/odo-ticks" -d /tmp/cp-d1.snap
    slay -f odo-sampler 2>/dev/null
    sleep 1
    echo "\$ sampler log"
    cat /tmp/cp-d1.err
    echo
}

if pidin -F "%N" | grep -q "odo-"; then echo "stop Clockproof first (cp-run.sh stop)"; exit 1; fi
echo "# D1: sampler privilege drop, $SECS s under load per run. QNX $(uname -r), $(date)"
run "A, keeps root (-N), for comparison" "-N"
run "B, drops to cpsampler and denies all abilities (default)" ""
