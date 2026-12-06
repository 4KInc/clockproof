#!/bin/sh
# Rollback demo (A5 / M10): restore an older copy of the notary's data, reboot,
# and watch the registry flag ROLLBACK, then FORK once the restored device
# writes past the anchor.
#
#   tools/demo-rollback.sh [user@pi] [registry_ip_as_seen_from_the_pi]
#
# Runs from the Mac. Needs: the Pi set up (scripts/target/cp-setup.sh), the
# device enrolled with the registry in build/registry/registry.sqlite, and the
# registry server running on the Mac (it is started here if it is not).
#
# This restores a copy of /data/cp, not a whole card image: for the chain the
# effect is the same (the notary's files, key included, go back to the copy),
# and it takes seconds instead of rewriting a 32 GB card. The card-image version
# is in docs: same steps, with dd of the card on the Mac instead of cp -a.
#
# The Pi is rebooted after the restore, as a card swap would. Everything is
# logged to results/a5-rollback.txt; certificates go to results/.
set -eu
PI=${1:-qnxuser@qnxpi.local}
REG_IP=${2:-192.168.2.1}
REPO=$(cd "$(dirname "$0")/.." && pwd)
DB=$REPO/build/registry/registry.sqlite
OUT=$REPO/results/a5-rollback.txt
PY=$REPO/.venv/bin/python
INTERVAL=10
ssh_pi() { ssh -n -o MACs=hmac-sha2-256 -o ConnectTimeout=8 "$PI" "$@"; }
say() { printf '\n### %s\n' "$*" | tee -a "$OUT"; }
run() { printf "\$ %s\n" "$*" | sed "s|$REPO/||g; s|.venv/bin/python ||" >>"$OUT"; "$@" 2>&1 | sed "s|$REPO/||g" | tee -a "$OUT"; }
pi_status() { ssh_pi 'cat /dev/odo/status'; }
seq_of() { sed -n 's/.*"seq":\([0-9]*\).*/\1/p'; }
start_stack() {
    ssh_pi "sudo -n sh -c 'UPLINK_INTERVAL=$INTERVAL sh /data/home/qnxuser/cp/cp-run.sh start $REG_IP >/tmp/cp-start.log 2>&1 </dev/null &'"
    n=0; until ssh_pi 'test -e /dev/odo/status' 2>/dev/null || [ $n -ge 20 ]; do n=$((n+1)); sleep 1; done
}
stop_stack() {
    ssh_pi "sudo -n sh -c 'sh /data/home/qnxuser/cp/cp-run.sh stop >/tmp/cp-stop.log 2>&1 </dev/null &'"
    n=0; while ssh_pi 'sudo -n pidin -F "%N" | grep -q odo-' 2>/dev/null && [ $n -lt 20 ]; do n=$((n+1)); sleep 1; done
}
mark_uplink() { MARK=$(ssh_pi 'sudo -n wc -l < /data/var/log/cp-uplink.log 2>/dev/null || echo 0' | tr -d ' '); }
wait_uplink() { # pattern, seconds: wait for the pattern in uplink lines written since mark_uplink
    n=0; until ssh_pi "sudo -n tail -n +$((MARK + 1)) /data/var/log/cp-uplink.log | grep -q '$1'" 2>/dev/null || [ $n -ge "$2" ]; do
        n=$((n+3)); sleep 3; done
    ssh_pi "sudo -n tail -n +$((MARK + 1)) /data/var/log/cp-uplink.log" | tee -a "$OUT"
    ssh_pi "sudo -n tail -n +$((MARK + 1)) /data/var/log/cp-uplink.log | grep -q '$1'" || { echo "!! expected '$1' within $2 s" | tee -a "$OUT"; exit 1; }
}
export_chain() { ssh_pi 'cat /dev/odo/chain' >"$1"; }

mkdir -p "$REPO/results" "$REPO/build/registry"
: >"$OUT"
echo "# A5/M10 rollback demo, $(date '+%Y-%m-%d %H:%M %Z') (Mac time). Output verbatim." | tee -a "$OUT"
echo "# Pi $PI, registry on the Mac at $REG_IP:47210, uplink every $INTERVAL s (demo; default 30 s)." | tee -a "$OUT"

if ! nc -z 127.0.0.1 47210 2>/dev/null; then
    "$PY" -u "$REPO/tools/cp-registry.py" --db "$DB" serve --port 47210 --stale 600 >>"$REPO/build/registry/serve.log" 2>&1 &
    REG_PID=$!
    trap 'kill $REG_PID 2>/dev/null || true' EXIT
    sleep 2
fi

say "0. Device enrolled with the registry"
if ! "$PY" "$REPO/tools/cp-registry.py" --db "$DB" status | grep -q .; then
    start_stack
    export_chain "$REPO/build/registry/enroll.bin"
    run "$PY" "$REPO/tools/cp-registry.py" --db "$DB" enroll "$REPO/build/registry/enroll.bin" --vin CLOCKPROOF-DEMO-0001
    stop_stack
fi
run "$PY" "$REPO/tools/cp-registry.py" --db "$DB" status

say "1. Car running and reporting"
mark_uplink
start_stack
ssh_pi 'sudo -n /data/opt/clockproof/odo-ctl checkpoint 3' | tee -a "$OUT"
wait_uplink "OK" 40
run "$PY" "$REPO/tools/cp-registry.py" --db "$DB" status

say "2. Copy of /data/cp taken (as an image of the card would be), car stopped cleanly first"
stop_stack
ssh_pi 'sudo -n rm -rf /data/cp-copy && sudo -n cp -a /data/cp /data/cp-copy && sudo -n ls -la /data/cp-copy' | tee -a "$OUT"
start_stack
COPY_SEQ=$(pi_status | seq_of)
echo "copy holds the chain up to about seq $COPY_SEQ (plus this start's records)" | tee -a "$OUT"

say "3. The car drives on: more records, anchored by the registry"
mark_uplink
ssh_pi 'sudo -n /data/opt/clockproof/odo-ctl checkpoint 20' | tee -a "$OUT"
wait_uplink "notary signed ANCHORED" 40
run "$PY" "$REPO/tools/cp-registry.py" --db "$DB" status
export_chain "$REPO/build/registry/before-restore.bin"

say "4. Attack: stop the car, put the old copy back, reboot"
stop_stack
ssh_pi 'sudo -n rm -rf /data/cp && sudo -n mv /data/cp-copy /data/cp && sudo -n ls -la /data/cp' | tee -a "$OUT"
ssh_pi 'sudo -n sh -c "shutdown </dev/null >/dev/null 2>&1 &"' || true
sleep 20
n=0; until ssh_pi true 2>/dev/null || [ $n -ge 60 ]; do n=$((n+1)); sleep 3; done
ssh_pi 'uname -a; pidin info | head -1' | tee -a "$OUT"

say "5. The restored car boots and reports"
mark_uplink
start_stack
pi_status | tee -a "$OUT"
wait_uplink "ROLLBACK" 60
run "$PY" "$REPO/tools/cp-registry.py" --db "$DB" status
export_chain "$REPO/build/registry/restored.bin"
run "$PY" "$REPO/tools/cp-verify.py" "$REPO/build/registry/restored.bin" --no-colour
"$PY" "$REPO/tools/cp-certificate.py" "$REPO/build/registry/restored.bin" --db "$DB" --stale 100000000 \
    -o "$REPO/results/a5-certificate-rollback.html" 2>&1 | tee -a "$OUT" || true

say "6. The restored car keeps writing until it passes the anchored seq: a second history"
mark_uplink
ssh_pi 'sudo -n /data/opt/clockproof/odo-ctl checkpoint 40' | tee -a "$OUT"
wait_uplink "FORK" 60
run "$PY" "$REPO/tools/cp-registry.py" --db "$DB" status
run "$PY" "$REPO/tools/cp-registry.py" --db "$DB" log
export_chain "$REPO/build/registry/forked.bin"
"$PY" "$REPO/tools/cp-certificate.py" "$REPO/build/registry/forked.bin" --db "$DB" --stale 100000000 \
    -o "$REPO/results/a5-certificate-fork.html" 2>&1 | tee -a "$OUT" || true

stop_stack
say "done"
