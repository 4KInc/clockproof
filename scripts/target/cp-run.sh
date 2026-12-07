#!/bin/sh
# Start or stop sampler, notary and uplink ON THE PI, as root.
#   sudo sh ~qnxuser/cp/cp-run.sh start <registry_host> [vin]
#   sudo sh ~qnxuser/cp/cp-run.sh stop
#   sudo sh ~qnxuser/cp/cp-run.sh status
# Environment: UPLINK_INTERVAL (s, default 30); NOTARY_ARGS (extra odo-notary options, e.g. "-I none": no IMU).
#   CP_SECPOL=1: D6. Push the Clockproof security policy (cp/secpol.bin, mutable) and start the
#   three services with their types through cp-typed. The boot image is not changed: a reboot
#   comes back with no policy. Without CP_SECPOL=1 nothing here touches security policy.
#   sudo drops the caller's environment, so pass them through it:
#   sudo env NOTARY_ARGS="-I none" UPLINK_INTERVAL=10 sh ~qnxuser/cp/cp-run.sh start <registry_host>
# Logs: /data/var/log/cp-{sampler,notary,uplink}.log
set -u
CP=/data/home/qnxuser/cp
BIN=/data/opt/clockproof
LOG=/data/var/log
UPLINK_INTERVAL=${UPLINK_INTERVAL:-30}

running() { pidin -F "%N" | grep -q "$1"; }

# D6: with CP_SECPOL=1, push the policy and prefix each service with cp-typed <its type id>.
TS= TN= TU=
secpol_on() {
    cp "$CP/secpol.bin" "$BIN/secpol.bin.new" && cp "$CP/cp-typed" "$BIN/cp-typed.new" &&
        chmod 644 "$BIN/secpol.bin.new" && chmod 755 "$BIN/cp-typed.new" &&
        mv -f "$BIN/secpol.bin.new" "$BIN/secpol.bin" && mv -f "$BIN/cp-typed.new" "$BIN/cp-typed" || return 1
    secpolpush "$BIN/secpol.bin" || { echo "cp-run: secpolpush failed (exit $?)" >&2; return 1; }
    echo "cp-run: policy pushed; $(secpol -Q)"
    TS="$BIN/cp-typed $(secpol -i "$BIN/secpol.bin" -t cp_sampler_t)"
    TN="$BIN/cp-typed $(secpol -i "$BIN/secpol.bin" -t cp_notary_t)"
    TU="$BIN/cp-typed $(secpol -i "$BIN/secpol.bin" -t cp_uplink_t)"
}

case "${1:-}" in
start)
    reg=${2:?registry host}
    vin=${3:-CLOCKPROOF-DEMO-0001}
    mkdir -p "$LOG"
    if [ "${CP_SECPOL:-0}" = 1 ]; then secpol_on || exit 1; fi
    for p in odo-sampler odo-notary odo-uplink odo-ticks odo-ctl; do
        cp "$CP/$p" "$BIN/$p.new" && chmod 755 "$BIN/$p.new" && mv -f "$BIN/$p.new" "$BIN/$p"
    done
    # Redirect all three streams, or the ssh session that started them hangs.
    running odo-sampler || nohup $TS "$BIN/odo-sampler" </dev/null >>"$LOG/cp-sampler.log" 2>&1 &
    sleep 1
    [ -s /data/cp/key ] && key= || key=-K
    running odo-notary || nohup $TN "$BIN/odo-notary" -V "$vin" $key ${NOTARY_ARGS:-} </dev/null >>"$LOG/cp-notary.log" 2>&1 &
    sleep 2
    running odo-uplink || nohup $TU on -u cpuplink "$BIN/odo-uplink" -H "$reg" -i "$UPLINK_INTERVAL" </dev/null >>"$LOG/cp-uplink.log" 2>&1 &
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
    echo "--- types (0 or - = none); $(secpol -Q 2>&1)"
    pidin -f a_n 2>/dev/null | grep -E "odo-|cp-typed" || true
    for f in sampler notary uplink; do echo "--- $f"; tail -4 "$LOG/cp-$f.log" 2>/dev/null; done
    ;;
*) echo "usage: $0 start <registry_host> [vin] | stop | status" >&2; exit 2 ;;
esac
