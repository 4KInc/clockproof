#!/bin/sh
# step5-preflight.sh <results-dir> [label]
# Before each Step 5 boot (and after EVERY card restore, since restoring an image brings back
# that card's binaries), confirm the Pi's deployed cp-run.sh / odo-notary / odo-uplink match the
# pinned known-good builds. Refuses (exit 1) on any mismatch and writes a report into <results-dir>.
# Pinned values + how to reproduce odo-notary: results/rig/notary-provenance-20261213.md
set -eu
RES=${1:?usage: step5-preflight.sh <results-dir> [label]}
LABEL=${2:-preflight}
PI="ssh -o MACs=hmac-sha2-256 qnxuser@qnxpi.local"

EXP_NOTARY=6d845dbaad47f973773d163a171d6e675d524be42466783a92c960147aee48b2
EXP_UPLINK=ed897f33ddc33c5be9fb7284e06b5a35441b77247941f9ce81b10899feb65660
EXP_CPRUN=95a68c8d1a2405b55ca20cb9481547e04627c4ca4bebdfe2bc86c0eb3be7f51a

mkdir -p "$RES"
rep="$RES/preflight-$LABEL-$(date -u +%Y%m%dT%H%M%SZ).txt"
# paths to check: what runs (BIN + the cp-run.sh that is exec'd) AND the ~/cp staging that
# cp-run.sh copies into BIN on the next start.
got=$($PI 'sha256sum /data/opt/clockproof/odo-notary /data/opt/clockproof/odo-uplink \
           /data/home/qnxuser/cp/odo-notary /data/home/qnxuser/cp/odo-uplink \
           /data/home/qnxuser/cp/cp-run.sh 2>&1')

check() { # <sha> <path-substr> <expected> ; sets FAIL
    line=$(printf '%s\n' "$got" | grep "$2" | head -1)
    actual=$(printf '%s\n' "$line" | awk '{print $1}')
    if [ "$actual" = "$3" ]; then echo "OK    $2 = $actual"; else echo "MISMATCH $2"; echo "  expected $3"; echo "  actual   ${actual:-<missing>}"; FAIL=1; fi
}
FAIL=0
{
    echo "Step 5 preflight ($LABEL) $(date -u +%FT%TZ)"
    echo "Pi: qnxuser@qnxpi.local   pins: results/rig/notary-provenance-20261213.md"
    echo "--- raw ---"; printf '%s\n' "$got"; echo "--- checks ---"
    check x /data/opt/clockproof/odo-notary        "$EXP_NOTARY"
    check x /data/opt/clockproof/odo-uplink        "$EXP_UPLINK"
    check x /data/home/qnxuser/cp/odo-notary       "$EXP_NOTARY"
    check x /data/home/qnxuser/cp/odo-uplink       "$EXP_UPLINK"
    check x /data/home/qnxuser/cp/cp-run.sh        "$EXP_CPRUN"
    if [ "$FAIL" = 0 ]; then echo "PREFLIGHT PASS"; else echo "PREFLIGHT FAIL - refusing to proceed"; fi
} | tee "$rep"
exit $FAIL
