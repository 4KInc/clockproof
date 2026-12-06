#!/bin/sh
# D5 on the Pi, as root: a kernel event trace of the running stack under full load.
#   sudo sh ~qnxuser/cp/cp-trace.sh [secs] [load MiB] [tracelogger priority] > /tmp/cp-trace.txt 2>&1
# Clockproof must be running (cp-run.sh start). Writes ~qnxuser/cp-trace.kev (readable
# by qnxuser) for traceprinter on the Mac, and prints the thread table needed to read it.
#
# tracelogger pins one buffer-draining thread to each CPU. The sampler busy-polls core 3
# at FIFO 60, so at tracelogger's default priority (10) the core-3 thread never runs and
# tracelogger never exits (seen 2026-12-06). It is therefore run at a priority above
# the sampler (default 61): its core-3 thread pre-empts the sampler while it drains,
# and the odo-ticks figures below, taken around the trace only, include that cost.
# A watchdog raises any thread still alive after the trace, so the script cannot hang.
set -u
CP=/data/home/qnxuser/cp
OUT=/data/home/qnxuser/cp-trace.kev
SECS=${1:-5}
MIB=${2:-1}
PRIO=${3:-61}

pidin -F "%N" | grep -q odo-sampler || { echo "start Clockproof first (cp-run.sh start)"; exit 1; }
echo "# D5 kernel trace: $SECS s, full load on cores 0-2 ($MIB MiB per core), tracelogger at priority $PRIO, QNX $(uname -r), $(date)"
echo "\$ pidin (Clockproof threads)"
pidin -F "%a %b %N %p" | grep -E " pid|odo-"
"$CP/odo-load" -t $((SECS + 8)) -b "$MIB" </dev/null >/dev/null 2>&1 &
LOAD=$!
sleep 2
rm -f "$OUT"
"$CP/odo-ticks" -s /tmp/cp-trace.snap >/dev/null
echo "\$ on -p ${PRIO}r tracelogger -s $SECS -b 2048 -k 64 -f $OUT"
on -p "${PRIO}r" tracelogger -s "$SECS" -b 2048 -k 64 -f "$OUT" >/tmp/cp-trace.tl 2>&1 &
TL=$!
sleep 1
"$CP/odo-ticks" -s /tmp/cp-trace-in.snap >/dev/null
echo "\$ pidin (tracelogger threads, priority and run mask)"
pidin -p "$TL" 2>/dev/null
pidin -p "$TL" rmasks 2>/dev/null | grep -E "tracelogger|Runmask"
sleep $((SECS - 2))
echo "\$ odo-ticks -d (inner window: from 1 s after tracelogger started to 1 s before it stops)"
"$CP/odo-ticks" -d /tmp/cp-trace-in.snap
i=$((SECS - 1))
while pidin -F "%a" | grep -qw "$TL" && [ $i -lt $((SECS + 10)) ]; do sleep 1; i=$((i + 1)); done
if pidin -F "%a" | grep -qw "$TL"; then
    echo "!! tracelogger still running $i s after start; raising its threads to $((PRIO + 1))"
    for t in 1 2 3 4 5 6 7 8 9 10; do slay -f -P $((PRIO + 1)) -T $t tracelogger 2>/dev/null; done
    sleep 3
fi
echo "\$ odo-ticks -d (outer window: from just before tracelogger started until it exited, about ${i} s)"
"$CP/odo-ticks" -d /tmp/cp-trace.snap
cat /tmp/cp-trace.tl
wait $LOAD
chmod 644 "$OUT" 2>/dev/null
ls -l "$OUT"
echo "\$ pidin (all threads, for the trace's pid/tid names)"
pidin -F "%a %b %N %p"
