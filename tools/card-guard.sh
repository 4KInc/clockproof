#!/bin/bash
# card-guard.sh — a safety wrapper for every microSD dd in the Step 5 runbook (macOS).
# It refuses to touch anything that is not clearly the external, removable SD card, so a
# mistyped disk number cannot overwrite the Mac's own disk.
#
#   tools/card-guard.sh read  <disk> <outfile>   # image the card  -> outfile
#   tools/card-guard.sh write <disk> <infile>    # restore infile  -> the card
#
# <disk> may be disk4, /dev/disk4 or /dev/rdisk4. Checks, all must pass:
#   - not disk0 / disk1 (the Mac's internal disks)
#   - Internal: No  AND  (Removable Media: Removable|Yes  OR  Ejectable: Yes)
#   - whole disk (diskN, not a slice diskNsM)
#   - size within a sane SD range (1 GiB .. 2 TiB); if EXPECT_BYTES is set, exact match
# Then it unmounts the disk, prints its name and size, and requires you to type "yes".
set -euo pipefail

usage() { echo "usage: $0 read|write <disk> <file>" >&2; exit 2; }
[ $# -eq 3 ] || usage
op=$1; raw=$2; file=$3
case "$op" in read|write) ;; *) usage ;; esac

# Normalise disk id -> diskN
dnum=$(echo "$raw" | sed -E 's#^/dev/(r)?##')
case "$dnum" in
    disk[0-9]*) ;;
    *) echo "card-guard: '$raw' is not a disk identifier (expected diskN)" >&2; exit 1 ;;
esac
if echo "$dnum" | grep -qE 's[0-9]+$'; then
    echo "card-guard: '$dnum' is a partition slice; pass the whole disk (diskN)" >&2; exit 1
fi
if [ "$dnum" = disk0 ] || [ "$dnum" = disk1 ]; then
    echo "card-guard: REFUSING $dnum — that is an internal Mac disk" >&2; exit 1
fi

info=$(diskutil info "$dnum" 2>/dev/null) || { echo "card-guard: no such disk $dnum" >&2; exit 1; }
field() { echo "$info" | awk -F: -v k="$1" '$0 ~ k":" {sub(/^[^:]*:[[:space:]]*/,""); print; exit}'; }

internal=$(field "Internal")
removable=$(field "Removable Media")
ejectable=$(field "Ejectable")
name=$(echo "$info" | awk -F: '/Device \/ Media Name|Media Name|Volume Name/ {sub(/^[^:]*:[[:space:]]*/,""); print; exit}')
bytes=$(echo "$info" | sed -nE 's/.*Disk Size:.*\(([0-9]+) Bytes.*/\1/p' | head -1)

if [ "$internal" = "Yes" ]; then
    echo "card-guard: REFUSING $dnum — Internal: Yes (not external media)" >&2; exit 1
fi
if ! echo "$removable" | grep -qiE 'removable|yes' && ! echo "$ejectable" | grep -qi 'yes'; then
    echo "card-guard: REFUSING $dnum — not removable/ejectable (Removable='$removable' Ejectable='$ejectable')" >&2; exit 1
fi
if ! echo "$bytes" | grep -qE '^[0-9]+$'; then
    echo "card-guard: could not read the disk size for $dnum" >&2; exit 1
fi
min=$((1024*1024*1024)); max=$((2*1024*1024*1024*1024))
if [ "$bytes" -lt "$min" ] || [ "$bytes" -gt "$max" ]; then
    echo "card-guard: REFUSING $dnum — size $bytes B is outside the SD range (1 GiB..2 TiB)" >&2; exit 1
fi
if [ -n "${EXPECT_BYTES:-}" ] && [ "$bytes" != "$EXPECT_BYTES" ]; then
    echo "card-guard: REFUSING $dnum — size $bytes B != EXPECT_BYTES $EXPECT_BYTES" >&2; exit 1
fi
if [ "$op" = write ] && [ ! -f "$file" ]; then
    echo "card-guard: image '$file' not found" >&2; exit 1
fi

gib() { awk -v b="$1" 'BEGIN{printf "%.2f GiB", b/1073741824}'; }
echo "------------------------------------------------------------"
echo "  disk      : /dev/$dnum   (raw: /dev/r$dnum)"
echo "  name      : ${name:-?}"
echo "  size      : $bytes B ($(gib "$bytes"))"
echo "  internal  : ${internal:-?}   removable: ${removable:-?}   ejectable: ${ejectable:-?}"
echo "  operation : $op   file: $file"
[ "$op" = write ] && echo "  WARNING   : this ERASES /dev/$dnum and writes '$file' onto it"
[ "$op" = read  ] && echo "  note      : reads /dev/$dnum into '$file' (no change to the card)"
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
fi
echo "card-guard: $op complete on /dev/$dnum."
