#!/bin/sh
# Start or stop sampler, notary and uplink ON THE PI, as root.
#   sudo sh ~qnxuser/cp/cp-run.sh start <registry_host> [vin]
#   sudo sh ~qnxuser/cp/cp-run.sh stop
#   sudo sh ~qnxuser/cp/cp-run.sh status
# Environment: UPLINK_INTERVAL (s, default 30); NOTARY_ARGS (extra odo-notary options, e.g. "-I none": no IMU).
#   sudo drops the caller's environment, so pass them through it:
#   sudo env NOTARY_ARGS="-I none" UPLINK_INTERVAL=10 sh ~qnxuser/cp/cp-run.sh start <registry_host>
# Logs: /data/var/log/cp-{sampler,notary,uplink}.log
set -u
CP=/data/home/qnxuser/cp
BIN=/data/opt/clockproof
LOG=/data/var/log
UPLINK_INTERVAL=${UPLINK_INTERVAL:-30}

running() { pidin -F "%N" | grep -q "$1"; }

case "${1:-}" in
start)
    reg=${2:?registry host}
    vin=${3:-CLOCKPROOF-DEMO-0001}
    mkdir -p "$LOG"
    for p in odo-sampler odo-notary odo-uplink odo-ticks odo-ctl; do
        cp "$CP/$p" "$BIN/$p.new" && chmod 755 "$BIN/$p.new" && mv -f "$BIN/$p.new" "$BIN/$p"
    done
    # Redirect all three streams, or the ssh session that started them hangs.
    running odo-sampler || nohup "$BIN/odo-sampler" </dev/null >>"$LOG/cp-sampler.log" 2>&1 &
    sleep 1
    [ -s /data/cp/key ] && key= || key=-K
    running odo-notary || nohup "$BIN/odo-notary" -V "$vin" $key ${NOTARY_ARGS:-} </dev/null >>"$LOG/cp-notary.log" 2>&1 &
    sleep 2
    running odo-uplink || nohup on -u cpuplink "$BIN/odo-uplink" -H "$reg" -i "$UPLINK_INTERVAL" </dev/null >>"$LOG/cp-uplink.log" 2>&1 &
    sleep 1
    "$0" status
    ;;
stop)
    for p in odo-uplink odo-notary odo-sampler; do slay -f -s SIGTERM "$p" 2>/dev/null; done
    sleep 1
    "$0" status
    ;;
status)
    pidin -F "%a %b %N %p %U %J" | grep -E "odo-|pid" || true
    for f in sampler notary uplink; do echo "--- $f"; tail -4 "$LOG/cp-$f.log" 2>/dev/null; done
    ;;
*) echo "usage: $0 start <registry_host> [vin] | stop | status" >&2; exit 2 ;;
esac
