#!/bin/bash
# card-guard.sh — a safety wrapper for every microSD dd in the Step 5 runbook (macOS).
# It refuses to touch anything that is not clearly the Clockproof SD card, so a mistyped
# disk number cannot overwrite the Mac's own disk.
#
#   tools/card-guard.sh read  <disk> <outfile>             # image the card  -> outfile
#   tools/card-guard.sh write <disk> <infile> [--force-blank]  # restore infile -> the card
#   tools/card-guard.sh dryrun                             # print ACCEPT/REFUSE for disk0/1/10
#
# <disk> may be disk10, /dev/disk10 or /dev/rdisk10. The dd direction is set BY the guard
# from the operation (read -> if=card of=file; write -> if=file of=card); it is never
# hand-typed by the caller.
#
# Acceptance (evaluate(), no side effects):
#   - whole disk only (diskN, never a slice diskNsM), and not disk0 / disk1
#   - HARD REFUSE: Protocol "Apple Fabric", or Removable Media "Fixed" (the Mac's own storage)
#   - External bus (Internal: No): Removable|Yes OR Ejectable: Yes, size 1 GiB..2 TiB
#   - Built-in SD slot (Internal: Yes) accepted ONLY when ALL hold:
#       Protocol "Secure Digital", Removable Media Removable|Yes,
#       Device/Media Name "Built In SDXC Reader",
#       whole-disk size within 1% of EXPECT_SD_BYTES (62.6 GB).
#   - If EXPECT_BYTES is set, the size must match it exactly.
# Writing (restore) also requires, before it will erase the card:
#   - the image file's size equals the disk size exactly, AND
#   - the card currently shows the Clockproof layout (FAT32 + 0xB2 + 0xB3),
#     unless --force-blank is given.
set -euo pipefail

EXPECT_SD_BYTES=62599987200          # card A/B nominal whole-disk size (62.6 GB)
SD_NAME="Built In SDXC Reader"       # the Mac's built-in microSD slot

fld() { echo "$1" | awk -F: -v k="$2" '$0 ~ "[[:space:]]*"k":" {sub(/^[^:]*:[[:space:]]*/,""); print; exit}'; }

usage() {
    echo "usage: $0 read|write <disk> <file> [--force-blank]   |   $0 dryrun" >&2
    exit 2
}

# evaluate <dnum> -> sets GUARD_VERDICT (ACCEPT|REFUSE), GUARD_REASON, and GN_* fields. No side effects.
evaluate() {
    local dnum=$1
    GUARD_VERDICT=REFUSE; GUARD_REASON=""
    GN_name=""; GN_bytes=""; GN_internal=""; GN_removable=""; GN_ejectable=""; GN_protocol=""
    case "$dnum" in disk[0-9]*) ;; *) GUARD_REASON="not a diskN identifier"; return 0 ;; esac
    if echo "$dnum" | grep -qE 's[0-9]+$'; then GUARD_REASON="partition slice; pass the whole disk (diskN)"; return 0; fi
    if [ "$dnum" = disk0 ] || [ "$dnum" = disk1 ]; then GUARD_REASON="internal Mac disk (disk0/disk1)"; return 0; fi
    local info
    info=$(diskutil info "$dnum" 2>/dev/null) || { GUARD_REASON="no such disk"; return 0; }
    GN_internal=$(fld "$info" "Internal")
    if [ -z "$GN_internal" ]; then
        # This macOS diskutil has no "Internal:" field; derive it from "Device Location".
        case "$(fld "$info" "Device Location")" in
            Internal) GN_internal=Yes ;;
            External) GN_internal=No ;;
        esac
    fi
    GN_removable=$(fld "$info" "Removable Media")
    GN_ejectable=$(fld "$info" "Ejectable")
    GN_protocol=$(fld "$info" "Protocol")
    GN_name=$(echo "$info" | awk -F: '/Device \/ Media Name|Media Name|Volume Name/ {sub(/^[^:]*:[[:space:]]*/,""); print; exit}')
    GN_bytes=$(echo "$info" | sed -nE 's/.*Disk Size:.*\(([0-9]+) Bytes.*/\1/p' | head -1)

    # Hard refuses that protect the Mac's own storage, whatever the bus says.
    if echo "$GN_protocol" | grep -qi "Apple Fabric"; then GUARD_REASON="Protocol Apple Fabric (Mac internal storage)"; return 0; fi
    if [ "$GN_removable" = "Fixed" ]; then GUARD_REASON="Removable Media: Fixed"; return 0; fi
    if ! echo "$GN_bytes" | grep -qE '^[0-9]+$'; then GUARD_REASON="could not read the disk size"; return 0; fi

    if [ "$GN_internal" = "Yes" ]; then
        # Built-in SD slot: accept only on a tight, specific match.
        echo "$GN_protocol" | grep -qi "Secure Digital" || { GUARD_REASON="Internal:Yes and Protocol not Secure Digital (got '$GN_protocol')"; return 0; }
        echo "$GN_removable" | grep -qiE 'removable|yes'  || { GUARD_REASON="Internal:Yes and not Removable (Removable='$GN_removable')"; return 0; }
        [ "$GN_name" = "$SD_NAME" ] || { GUARD_REASON="Internal:Yes and name != '$SD_NAME' (got '$GN_name')"; return 0; }
        local lo hi
        lo=$(( EXPECT_SD_BYTES - EXPECT_SD_BYTES / 100 )); hi=$(( EXPECT_SD_BYTES + EXPECT_SD_BYTES / 100 ))
        if [ "$GN_bytes" -lt "$lo" ] || [ "$GN_bytes" -gt "$hi" ]; then
            GUARD_REASON="size $GN_bytes B not within 1% of $EXPECT_SD_BYTES B"; return 0; fi
    else
        # External (USB) reader: the original path.
        if ! echo "$GN_removable" | grep -qiE 'removable|yes' && ! echo "$GN_ejectable" | grep -qi 'yes'; then
            GUARD_REASON="Internal:No but not removable/ejectable (Removable='$GN_removable' Ejectable='$GN_ejectable')"; return 0; fi
        local min max
        min=$((1024*1024*1024)); max=$((2*1024*1024*1024*1024))
        if [ "$GN_bytes" -lt "$min" ] || [ "$GN_bytes" -gt "$max" ]; then
            GUARD_REASON="size $GN_bytes B outside the SD range (1 GiB..2 TiB)"; return 0; fi
    fi

    if [ -n "${EXPECT_BYTES:-}" ] && [ "$GN_bytes" != "$EXPECT_BYTES" ]; then
        GUARD_REASON="size $GN_bytes B != EXPECT_BYTES $EXPECT_BYTES"; return 0; fi

    GUARD_VERDICT=ACCEPT; GUARD_REASON="passes all checks"
    return 0
}

# layout_ok <dnum> -> 0 if the card shows the Clockproof MBR layout (FAT32 + 0xB2 + 0xB3)
layout_ok() {
    local list
    list=$(diskutil list "$1" 2>/dev/null) || return 1
    echo "$list" | grep -qiE 'Windows_FAT_32|DOS_FAT_32|FAT_?32' \
        && echo "$list" | grep -q '0xB2' \
        && echo "$list" | grep -q '0xB3'
}

gib() { awk -v b="$1" 'BEGIN{printf "%.2f GiB", b/1073741824}'; }

# ---- dryrun: evaluate the fixed set and print the decision, no side effects ----
if [ "${1:-}" = dryrun ]; then
    [ $# -eq 1 ] || usage
    echo "card-guard dry-run — $(date '+%Y-%m-%d %H:%M:%S')"
    echo "EXPECT_SD_BYTES=$EXPECT_SD_BYTES (±1%)   SD_NAME='$SD_NAME'${EXPECT_BYTES:+   EXPECT_BYTES=$EXPECT_BYTES}"
    printf '%-8s  %-7s  %s\n' disk verdict reason
    for d in disk0 disk1 disk10; do
        evaluate "$d"
        printf '%-8s  %-7s  %s\n' "$d" "$GUARD_VERDICT" "$GUARD_REASON"
    done
    exit 0
fi

[ $# -ge 3 ] || usage
op=$1; raw=$2; file=$3; force_blank=0
[ "${4:-}" = "--force-blank" ] && force_blank=1
case "$op" in read|write) ;; *) usage ;; esac

dnum=$(echo "$raw" | sed -E 's#^/dev/(r)?##')
evaluate "$dnum"
if [ "$GUARD_VERDICT" != ACCEPT ]; then
    echo "card-guard: REFUSING $dnum — $GUARD_REASON" >&2; exit 1
fi

if [ "$op" = write ]; then
    [ -f "$file" ] || { echo "card-guard: image '$file' not found" >&2; exit 1; }
    fsize=$(stat -f%z "$file")
    if [ "$fsize" != "$GN_bytes" ]; then
        echo "card-guard: REFUSING write — image size $fsize B != disk size $GN_bytes B (exact match required)" >&2; exit 1
    fi
    if [ "$force_blank" -ne 1 ]; then
        if ! layout_ok "$dnum"; then
            echo "card-guard: REFUSING write $dnum — card does not show the Clockproof layout (FAT32 + 0xB2 + 0xB3)." >&2
            echo "card-guard: pass --force-blank only if you intend to write onto a blank/foreign card." >&2
            exit 1
        fi
    fi
fi

echo "------------------------------------------------------------"
echo "  disk      : /dev/$dnum   (raw: /dev/r$dnum)"
echo "  name      : ${GN_name:-?}"
echo "  size      : $GN_bytes B ($(gib "$GN_bytes"))"
echo "  protocol  : ${GN_protocol:-?}"
echo "  internal  : ${GN_internal:-?}   removable: ${GN_removable:-?}   ejectable: ${GN_ejectable:-?}"
echo "  operation : $op   file: $file"
if [ "$op" = write ]; then
    echo "  image size: $(stat -f%z "$file") B (== disk size)"
    [ "$force_blank" -eq 1 ] && echo "  --force-blank: layout check SKIPPED" || echo "  layout    : Clockproof (FAT32 + 0xB2 + 0xB3) confirmed"
    echo "  WARNING   : this ERASES /dev/$dnum and writes '$file' onto it"
else
    echo "  note      : reads /dev/$dnum into '$file' (no change to the card)"
fi
echo "------------------------------------------------------------"
printf "Type 'yes' to proceed: "
read -r ans
[ "$ans" = "yes" ] || { echo "card-guard: aborted."; exit 1; }

diskutil unmountDisk "/dev/$dnum"
if [ "$op" = read ]; then
    sudo dd if="/dev/r$dnum" of="$file" bs=4m
else
    sudo dd if="$file" of="/dev/r$dnum" bs=4m
    sync
    # Keep the card's bytes pristine: unmount all volumes right after the write so macOS does
    # not auto-mount the FAT boot partition and write .fseventsd/.Spotlight-V100 into it (which
    # would change the whole-card sha256). The QNX 0xB2/0xB3 partitions are never mounted anyway.
    diskutil unmountDisk "/dev/$dnum" >/dev/null 2>&1 || true
    echo "card-guard: unmounted /dev/$dnum after write (bytes left pristine for a read-back hash)."
fi
echo "card-guard: $op complete on /dev/$dnum."
