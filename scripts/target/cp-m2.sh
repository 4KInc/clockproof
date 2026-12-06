#!/bin/sh
# M2 helper, runs ON THE PI as root (tools/run-m2.sh calls it over ssh).
#   sh ~qnxuser/cp/cp-m2.sh start <load_seconds> [sampler args...]
#   sh ~qnxuser/cp/cp-m2.sh finish <expected_pulses> <label>
#   sh ~qnxuser/cp/cp-m2.sh stop
set -u
CP=/data/home/qnxuser/cp
SNAP=/tmp/cp-m2.snap
LOG=$CP/m2-results.log

case "${1:-}" in
start)
    secs=${2:?load seconds}
    shift 2
    # Entry 1 must not be running: both stacks use core 3 at high priority.
    if pidin -F "%N" 2>/dev/null | grep -qE "control_loop|watchdog|jointd|loopd"; then
        echo "cp-m2: entry 1 processes are running; reboot the Pi first" >&2
        exit 1
    fi
    if ! pidin -F "%N" | grep -q "odo-sampler"; then
        # Redirects matter: without them the ssh session hangs (lesson 3).
        "$CP/odo-sampler" "$@" </dev/null >/tmp/cp-sampler.log 2>&1 &
        sleep 1
        pidin -F "%N" | grep -q "odo-sampler" || { cat /tmp/cp-sampler.log; exit 1; }
    fi
    head -1 /tmp/cp-sampler.log
    "$CP/odo-ticks" -s "$SNAP" || exit 1
    "$CP/odo-load" -t "$secs" </dev/null >/tmp/cp-load.log 2>&1 &
    echo "cp-m2: load running for $secs s on cores 0-2"
    ;;
finish)
    n=${2:?expected pulses}
    label=${3:-run}
    # Let the load finish so its numbers are in the log.
    while pidin -F "%N" | grep -q "odo-load"; do sleep 1; done
    out=$("$CP/odo-ticks" -d "$SNAP" -n "$n")
    rc=$?
    {
        echo "=== $(date -u +%Y-%m-%dT%H:%M:%SZ) $label expected=$n"
        head -1 /tmp/cp-sampler.log
        echo "$out"
        cat /tmp/cp-load.log
    } | tee -a "$LOG"
    exit $rc
    ;;
stop)
    slay -f odo-load 2>/dev/null
    slay -f odo-sampler 2>/dev/null
    echo "cp-m2: stopped"
    ;;
*)
    echo "usage: cp-m2.sh start <secs> [sampler args] | finish <n> <label> | stop" >&2
    exit 2
    ;;
esac
