#!/bin/sh
# Keep the Pi image's display stack off the sampler's core, ON THE PI, as root.
#   sudo sh ~qnxuser/cp/cp-pin-display.sh apply     # edit the startup scripts (backups kept), then reboot
#   sudo sh ~qnxuser/cp/cp-pin-display.sh restore   # put the original scripts back, then reboot
#   sudo sh ~qnxuser/cp/cp-pin-display.sh check     # CPU masks of the running display processes
#
# The image starts drm-rpi5 (threads at priority 140), screen, mtouch, mm-renderer,
# vncserv, the window manager and the demo launcher on all four cores; a kernel trace
# showed drm-rpi5 threads pre-empting the sampler on core 3 (results/d5-trace.txt).
# Clockproof does not use the display. QNX 8 only accepts a run mask that matches a CPU
# cluster, and this image defines one per core plus all four ("on -R 0x7" is refused:
# "Invalid cluster runmask"), so the stack is pinned to a single core, core 1, with
# "on -C 1". The driver's interrupt threads (254i) keep the mask the driver gives them.
set -eu
D=/system/etc/startup
B=/data/home/qnxuser/cp-backup

case "${1:-}" in
apply)
    mkdir -p "$B"
    [ -f "$B/post_startup.sh.orig" ] || cp -p "$D/post_startup.sh" "$B/post_startup.sh.orig"
    [ -f "$B/full_startup.sh.orig" ] || cp -p "$D/full_startup.sh" "$B/full_startup.sh.orig"
    sed -e 's|^drm-rpi5 -u 36:36|on -C 1 drm-rpi5 -u 36:36|' \
        -e 's|^time screen -u 36:36|time on -C 1 screen -u 36:36|' \
        -e 's|^   mtouch -c|   on -C 1 mtouch -c|' \
        -e 's|^mm-renderer -C|on -C 1 mm-renderer -C|' \
        -e 's|^    vncserv -password|    on -C 1 vncserv -password|' \
        -e 's|^vncserv -display|on -C 1 vncserv -display|' \
        "$B/post_startup.sh.orig" > /tmp/post_startup.sh
    sed -e 's|^    lottie-player|    on -C 1 lottie-player|' \
        -e 's|^    fullscreen-winmgr|    on -C 1 fullscreen-winmgr|' \
        -e 's|^    demolauncher -a|    on -C 1 demolauncher -a|' \
        "$B/full_startup.sh.orig" > /tmp/full_startup.sh
    n=$(diff "$B/post_startup.sh.orig" /tmp/post_startup.sh | grep -c -E '^(>|[+][^+])' || true)
    m=$(diff "$B/full_startup.sh.orig" /tmp/full_startup.sh | grep -c -E '^(>|[+][^+])' || true)
    [ "$n" -eq 6 ] && [ "$m" -eq 3 ] || { echo "expected 6 + 3 changed lines, got $n + $m: image differs, nothing written"; exit 1; }
    sh -n /tmp/post_startup.sh && sh -n /tmp/full_startup.sh
    cat /tmp/post_startup.sh > "$D/post_startup.sh"
    cat /tmp/full_startup.sh > "$D/full_startup.sh"
    echo "display stack will start on core 1 from the next boot (originals in $B)"
    ;;
restore)
    cat "$B/post_startup.sh.orig" > "$D/post_startup.sh"
    cat "$B/full_startup.sh.orig" > "$D/full_startup.sh"
    echo "original startup scripts restored; reboot to apply"
    ;;
check)
    for n in drm-rpi5 screen mtouch mm-renderer vncserv fullscreen-winmgr demolauncher; do
        p=$(pidin -F "%a %N" | grep -w -- "$n" | head -1 | awk '{print $1}')
        [ -n "$p" ] || { echo "$n: not running"; continue; }
        echo "$n (pid $p): $(pidin -p "$p" rmasks | grep Runmask | awk '{print $3}' | sort | uniq -c | tr '\n' ' ')"
    done
    ;;
*) echo "usage: $0 apply | restore | check" >&2; exit 2 ;;
esac
