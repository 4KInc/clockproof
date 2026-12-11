#!/bin/sh
# M10 FULL CARD-IMAGE rollback demo. Same registry flow as tools/demo-rollback.sh
# (A5, which passed), but step 2 images the WHOLE physical card with dd and step 4
# writes that image back, instead of cp -a / mv of /data/cp. Everything else --
# enroll, drive, anchor, ROLLBACK, FORK, verify, certificates -- is unchanged.
#
#   tools/demo-rollback-cardimage.sh [user@pi] [registry_ip_as_seen_from_the_pi]
#
# Runs from the Mac. The card lives in the Pi; this script pauses and tells you
# when to move it to the Mac and back. The destructive write (step 4) is confirmed
# twice and refuses anything that is not an external, removable disk.
#
# Needs: the Pi set up (scripts/target/cp-setup.sh), the device enrolled or
# enrollable, the registry runnable on the Mac, and a few km of driving between
# image and restore (the rig wheel for real km, or odo-ctl checkpoint N to advance
# records). Oracle for the expected timeline: .venv/bin/python -I tools/dryrun-m10.py
# Runbook this automates: docs/local/m10-card-image.md
#
# >>> USE THE SPARE CARD. Never the Lexar card that holds the real chain + key. <<<
set -eu

PI=${1:-qnxuser@qnxpi.local}
REG_IP=${2:-192.168.2.1}
REPO=$(cd "$(dirname "$0")/.." && pwd)
DB=$REPO/build/registry/registry.sqlite
OUT=$REPO/results/m10-cardimage.txt
PY=$REPO/.venv/bin/python
IMGDIR=${CP_M10_IMGDIR:-$HOME/cp-m10}
INTERVAL=10
PORT=47210

ssh_pi() { ssh -n -o MACs=hmac-sha2-256 -o ConnectTimeout=8 "$PI" "$@"; }
say() { printf '\n### %s\n' "$*" | tee -a "$OUT"; }
run() { printf "\$ %s\n" "$*" | sed "s|$REPO/||g; s|.venv/bin/python ||" >>"$OUT"; "$@" 2>&1 | sed "s|$REPO/||g" | tee -a "$OUT"; }
pi_status() { ssh_pi 'cat /dev/odo/status'; }
seq_of() { sed -n 's/.*"seq":\([0-9]*\).*/\1/p'; }
km_of()  { sed -n 's/.*"km":\([0-9.]*\).*/\1/p'; }
pause()  { printf '\n>>> %s\n    press Enter to continue ' "$*"; read -r _; }

start_stack() {
    ssh_pi "sudo -n sh -c 'UPLINK_INTERVAL=$INTERVAL sh /data/home/qnxuser/cp/cp-run.sh start $REG_IP >/tmp/cp-start.log 2>&1 </dev/null &'"
    n=0; until ssh_pi 'test -e /dev/odo/status' 2>/dev/null || [ $n -ge 20 ]; do n=$((n+1)); sleep 1; done
}
stop_stack() {
    ssh_pi "sudo -n sh -c 'sh /data/home/qnxuser/cp/cp-run.sh stop >/tmp/cp-stop.log 2>&1 </dev/null &'"
    n=0; while ssh_pi 'sudo -n pidin -F "%N" | grep -q odo-' 2>/dev/null && [ $n -lt 20 ]; do n=$((n+1)); sleep 1; done
}
powerdown_pi() {
    ssh_pi 'sudo -n sh -c "shutdown </dev/null >/dev/null 2>&1 &"' 2>/dev/null || true
    sleep 20
}
wait_pi_up() { n=0; until ssh_pi true 2>/dev/null || [ $n -ge 60 ]; do n=$((n+1)); sleep 3; done; }
mark_uplink() { MARK=$(ssh_pi 'sudo -n wc -l < /data/var/log/cp-uplink.log 2>/dev/null || echo 0' | tr -d ' '); }
wait_uplink() { # pattern, seconds
    n=0; until ssh_pi "sudo -n tail -n +$((MARK + 1)) /data/var/log/cp-uplink.log | grep -q '$1'" 2>/dev/null || [ $n -ge "$2" ]; do
        n=$((n+3)); sleep 3; done
    ssh_pi "sudo -n tail -n +$((MARK + 1)) /data/var/log/cp-uplink.log" | tee -a "$OUT"
    ssh_pi "sudo -n tail -n +$((MARK + 1)) /data/var/log/cp-uplink.log | grep -q '$1'" || { echo "!! expected '$1' within $2 s" | tee -a "$OUT"; exit 1; }
}
export_chain() { ssh_pi 'cat /dev/odo/chain' >"$1"; }

# --- card / dd safety -----------------------------------------------------------
# Prompt for the disk node, show diskutil's own facts, and REFUSE anything that is
# not external + removable (never touch the Mac's internal disk). Returns the raw
# node in DISK_RAW (/dev/rdiskN) and the plain node in DISK (/dev/diskN).
pick_card() {
    printf '\n%s\n' "Insert the SPARE card in the Mac, then find it with:  diskutil list"
    printf '%s' "Enter its disk node (e.g. disk4, NOT the Lexar, NOT disk0): "
    read -r node
    node=${node#/dev/}; node=${node#r}            # accept disk4, /dev/disk4, /dev/rdisk4
    case "$node" in
        disk0|disk0s*) echo "REFUSED: disk0 is the Mac's internal/boot disk." >&2; exit 1 ;;
        disk[0-9]*) : ;;
        *) echo "REFUSED: '$node' is not a disk node." >&2; exit 1 ;;
    esac
    info=$(diskutil info "/dev/$node" 2>/dev/null) || { echo "REFUSED: no such disk /dev/$node." >&2; exit 1; }
    loc=$(printf '%s\n' "$info" | sed -n 's/.*Device Location: *//p' | head -1)
    rem=$(printf '%s\n' "$info" | sed -n 's/.*Removable Media: *//p' | head -1)
    virt=$(printf '%s\n' "$info" | sed -n 's/.*Virtual: *//p' | head -1)
    size=$(printf '%s\n' "$info" | sed -n 's/.*Disk Size: *//p' | head -1)
    printf '  %s\n' "$node: location=$loc removable=$rem virtual=$virt size=$size"
    case "$loc" in Internal*) echo "REFUSED: $node is an Internal disk." >&2; exit 1 ;; esac
    case "$rem" in Fixed*)    echo "REFUSED: $node is Fixed (not removable) media." >&2; exit 1 ;; esac
    case "$virt" in Yes*)     echo "REFUSED: $node is a Virtual disk." >&2; exit 1 ;; esac
    DISK="/dev/$node"; DISK_RAW="/dev/r$node"
}

image_card() {  # $1 = output .img path
    pick_card
    printf '%s' "About to READ $DISK -> $1 (non-destructive to the card). Proceed? [y/N] "
    read -r a; [ "$a" = y ] || { echo "aborted."; exit 1; }
    diskutil unmountDisk "$DISK"
    run sudo dd if="$DISK_RAW" of="$1" bs=4m
    diskutil eject "$DISK"
    echo "imaged $DISK -> $1 ($(ls -l "$1" | awk '{print $5}') bytes)" | tee -a "$OUT"
}

restore_card() {  # $1 = image .img path to write back (DESTRUCTIVE)
    pick_card
    printf '\n!!! DESTRUCTIVE: this ERASES %s and writes %s onto it.\n' "$DISK" "$1"
    printf '    Confirm this is the SPARE card, not the Lexar chain card.\n'
    printf '    Type exactly  erase %s  to proceed: ' "$DISK"
    read -r a; [ "$a" = "erase $DISK" ] || { echo "aborted (phrase did not match)."; exit 1; }
    diskutil unmountDisk "$DISK"
    run sudo dd if="$1" of="$DISK_RAW" bs=4m
    sync
    diskutil eject "$DISK"
    echo "restored $1 -> $DISK" | tee -a "$OUT"
}

# --------------------------------------------------------------------------------
command -v diskutil >/dev/null 2>&1 || { echo "this script is macOS-only (needs diskutil/dd)." >&2; exit 1; }
mkdir -p "$REPO/results" "$REPO/build/registry" "$IMGDIR"
: >"$OUT"
echo "# M10 full card-image rollback, $(date '+%Y-%m-%d %H:%M %Z') (Mac time). Output verbatim." | tee -a "$OUT"
echo "# Pi $PI, registry on the Mac at $REG_IP:$PORT, uplink every $INTERVAL s (demo; default 30 s)." | tee -a "$OUT"
echo "# Images under $IMGDIR. USE THE SPARE CARD ONLY." | tee -a "$OUT"

if ! nc -z 127.0.0.1 "$PORT" 2>/dev/null; then
    "$PY" -u "$REPO/tools/cp-registry.py" --db "$DB" serve --port "$PORT" --stale 600 >>"$REPO/build/registry/serve.log" 2>&1 &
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

say "2. Image the whole card (replaces A5's cp -a /data/cp)"
IMG_STATUS=$(pi_status)
IMAGE_SEQ=$(printf '%s' "$IMG_STATUS" | seq_of)
IMAGE_KM=$(printf '%s' "$IMG_STATUS" | km_of)
echo "status before imaging: head seq $IMAGE_SEQ at $IMAGE_KM km" | tee -a "$OUT"
stop_stack
powerdown_pi
pause "Pi is powered down. Move the SPARE card from the Pi to the Mac."
IMG=$IMGDIR/image-at-seq$IMAGE_SEQ.img
image_card "$IMG"
pause "Put the card back in the Pi and power it on."
wait_pi_up
start_stack

say "3. The car drives on: more records, anchored by the registry"
mark_uplink
echo "Drive the rig now for real km, OR let this advance records via odo-ctl." | tee -a "$OUT"
ssh_pi 'sudo -n /data/opt/clockproof/odo-ctl checkpoint 20' | tee -a "$OUT"
wait_uplink "notary signed ANCHORED" 40
run "$PY" "$REPO/tools/cp-registry.py" --db "$DB" status
export_chain "$REPO/build/registry/before-restore.bin"
ANCH_STATUS=$(pi_status)
ANCHOR_SEQ=$(printf '%s' "$ANCH_STATUS" | sed -n 's/.*"anchor":\([0-9]*\).*/\1/p')
ANCHOR_KM=$(printf '%s' "$ANCH_STATUS" | km_of)
echo "anchored to seq $ANCHOR_SEQ at $ANCHOR_KM km" | tee -a "$OUT"

say "4. Attack: write the OLD image back onto the card (replaces A5's mv)"
stop_stack
powerdown_pi
pause "Pi is powered down. Move the SPARE card from the Pi to the Mac."
restore_card "$IMG"
pause "Put the card back in the Pi and power it on."
BOOT_T=$(date +%s)
wait_pi_up
ssh_pi 'uname -a; pidin info | head -1' | tee -a "$OUT"

say "5. The restored card boots and reports -> ROLLBACK at the first report"
mark_uplink
start_stack
pi_status | tee -a "$OUT"
wait_uplink "ROLLBACK" 60
FLAG_T=$(date +%s)
run "$PY" "$REPO/tools/cp-registry.py" --db "$DB" status
export_chain "$REPO/build/registry/restored.bin"
run "$PY" "$REPO/tools/cp-verify.py" "$REPO/build/registry/restored.bin" --no-colour
"$PY" "$REPO/tools/cp-certificate.py" "$REPO/build/registry/restored.bin" --db "$DB" --stale 100000000 \
    -o "$REPO/results/m10-certificate-rollback.html" 2>&1 | tee -a "$OUT" || true

say "6. The restored car writes past the anchored seq -> FORK"
mark_uplink
ssh_pi 'sudo -n /data/opt/clockproof/odo-ctl checkpoint 40' | tee -a "$OUT"
wait_uplink "FORK" 60
run "$PY" "$REPO/tools/cp-registry.py" --db "$DB" status
run "$PY" "$REPO/tools/cp-registry.py" --db "$DB" log
export_chain "$REPO/build/registry/forked.bin"
"$PY" "$REPO/tools/cp-certificate.py" "$REPO/build/registry/forked.bin" --db "$DB" --stale 100000000 \
    -o "$REPO/results/m10-certificate-fork.html" 2>&1 | tee -a "$OUT" || true
stop_stack

say "M10 RESULT (full card image): ROLLBACK then FORK, as required"
{
    echo "  image taken at     : seq $IMAGE_SEQ  $IMAGE_KM km   ($IMG)"
    echo "  drove/anchored to  : seq $ANCHOR_SEQ  $ANCHOR_KM km"
    echo "  ROLLBACK flagged   : at the first report after restore (head seq $IMAGE_SEQ < anchor $ANCHOR_SEQ)"
    echo "  time boot -> flag  : $((FLAG_T - BOOT_T)) s (<= one uplink interval, ${INTERVAL}s demo; grep the uplink log above for the exact line)"
    echo "  FORK flagged       : see the FORK line in step 6 (restored car wrote past the anchor)"
    echo "  certificates       : results/m10-certificate-rollback.html, results/m10-certificate-fork.html"
} | tee -a "$OUT"
say "done -- full log in results/m10-cardimage.txt"
