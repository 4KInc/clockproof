#!/bin/sh
# build-typed-image.sh — drive the D6 "fully typed" rpi5 image, one command per step.
#
# WHAT THIS IS
#   The untyped stack is complete; this is the D6 experiment: a QNX image whose whole
#   process set is typed by a security policy captured from a live boot (secpolgenerate),
#   then enforced. See docs/local/typed-secpol-image.md for the why and the honest caveats.
#
# WHAT IT AUTOMATES vs WHAT YOU DO
#   Mac/Docker steps (this script runs them):  develop-build, fetch-saved-state, secure-build.
#   Pi steps (this script prints, never does):  flashing a card, booting, running secpolgenerate.
#   It NEVER writes an SD card (no dd, no mkqnximage --copy). Flashing stays manual and
#   deliberate — see docs/local/reflash-spare-card.md.
#
# PREREQS (staged 2026-12-07, see the runbook):
#   firmware : ~/qnx800-build/rpi5-fw/      (dtb's + overlays + config.txt + SHA256SUMS)
#   stack    : ~/qnx800-build/rpi5-stack/cp (aarch64le binaries + secpol.bin + scripts)
#   A reflashed, booting Pi for the two on-target steps.
#
# VERIFIED on the Mac 2026-12-07: mkqnximage runs in qnx800:latest; --type=rasppi5,
#   --secpol=develop|secure, --repos=<dir> are real flags (mkqnximage --help). The two
#   on-target steps and enforcement cannot be verified without the hardware.
#
# USAGE
#   scripts/build-typed-image.sh preflight            # check staged inputs verify
#   scripts/build-typed-image.sh develop              # build develop-mode image (Docker)
#   scripts/build-typed-image.sh pi-steps develop     # print the on-Pi capture steps
#   scripts/build-typed-image.sh fetch-saved-state [user@host]   # scp saved-state off the Pi
#   scripts/build-typed-image.sh secure               # rebuild enforcing with captured policy
#   scripts/build-typed-image.sh pi-steps secure      # print the on-Pi verify steps
#
set -eu

DOCKER=${DOCKER:-$HOME/.docker/bin/docker}
U=$(id -un)
QNX=$HOME/qnx800
FW=$HOME/qnx800-build/rpi5-fw
STACK=$HOME/qnx800-build/rpi5-stack
WORK_DEV=$HOME/qnx800-build/rpi5-develop
WORK_SEC=$HOME/qnx800-build/rpi5-secure
SAVED=$HOME/qnx800-build/saved-state        # fetched from the Pi between the two builds
PI=${PI:-qnxuser@qnxpi.local}
TYPE=rasppi5

say() { printf '%s\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

# Run mkqnximage inside the qnx800 image, cwd = a writable work dir.
#   $1 = work dir (host), rest = mkqnximage args
mkq() {
  work=$1; shift
  [ -x "$DOCKER" ] || die "docker not found at $DOCKER (set DOCKER=...)"
  [ -d "$QNX" ]    || die "SDP not found at $QNX"
  mkdir -p "$work"
  say "+ mkqnximage $*"
  say "  (work dir: $work)"
  "$DOCKER" run --rm --platform linux/amd64 \
    -v "$QNX:/home/$U/qnx800:ro" \
    -v "$HOME/.qnx:/home/$U/.qnx" \
    -v "$FW:/fw:ro" \
    -v "$work:/work" -w /work \
    ${SAVED_MOUNT:-} \
    qnx800:latest \
    bash -lc "source ~/qnx800/qnxsdp-env.sh >/dev/null && mkqnximage $*"
}

cmd_preflight() {
  rc=0
  for d in "$FW" "$STACK/cp"; do
    [ -d "$d" ] || { say "MISSING: $d"; rc=1; }
  done
  [ "$rc" = 0 ] || die "stage the inputs first (see docs/local/typed-secpol-image.md)"
  for f in bcm2712-rpi-5-b.dtb bcm2712d0-rpi-5-b.dtb; do
    [ -f "$FW/$f" ] || { say "firmware MISSING: $f"; rc=1; }
  done
  say "=== firmware manifest ($FW) ==="
  ( cd "$FW" && shasum -a 256 -c SHA256SUMS >/dev/null 2>&1 && say "OK  firmware SHA256SUMS verified" \
      || { say "FAIL firmware SHA256SUMS"; rc=1; } )
  say "=== stack manifest ($STACK) ==="
  ( cd "$STACK" && shasum -a 256 -c SHA256SUMS >/dev/null 2>&1 && say "OK  stack SHA256SUMS verified" \
      || { say "FAIL stack SHA256SUMS"; rc=1; } )
  say "=== stack provenance ===" && [ -f "$STACK/STAGED.txt" ] && cat "$STACK/STAGED.txt"
  say ""
  [ "$rc" = 0 ] && say "preflight: OK" || die "preflight: FAILED"
}

cmd_develop() {
  cmd_preflight
  say ""
  say "=== Step 1/4: build develop-mode image (policy loaded, permissive+audited) ==="
  # develop: the stack runs while secpolgenerate records types. Firmware via --repos.
  mkq "$WORK_DEV" "--type=$TYPE --secpol=develop --repos=/fw:\$QNX_TARGET --force --clean --build"
  say ""
  say "Image built under: $WORK_DEV/output  (look for the .img)"
  find "$WORK_DEV" -name '*.img' -maxdepth 3 2>/dev/null | sed 's/^/  /' || true
  say ""
  say "NEXT: flash it to the spare card (docs/local/reflash-spare-card.md), boot, then:"
  cmd_pi_steps develop
}

cmd_fetch_saved_state() {
  host=${1:-$PI}
  mkdir -p "$SAVED"
  say "=== fetch /data/var/secpol/saved-state from $host ==="
  # saved-state is written by secpolgenerate on the live develop system.
  scp -o MACs=hmac-sha2-256 "$host:/data/var/secpol/saved-state" "$SAVED/saved-state" \
    || die "could not fetch saved-state — did secpolgenerate run with the stack up?"
  say "fetched -> $SAVED/saved-state ($(wc -c < "$SAVED/saved-state") bytes)"
}

cmd_secure() {
  [ -f "$SAVED/saved-state" ] || die "no $SAVED/saved-state — run fetch-saved-state first"
  cmd_preflight
  say ""
  say "=== Step 3/4: rebuild enforcing, embedding the captured policy ==="
  # The saved-state captured on target is what makes secure mode enforce the real types.
  # It is consumed as an extra secpolgen/secpolused input; mount it and pass via --extra-dirs
  # of a tiny content dir, OR place it where mkqnximage's opt_secpol expects on rebuild.
  # VERIFY ON THE DAY: confirm the exact saved-state feedback path with
  #   mkqnximage --help=secpol   and   host/common/mkqnximage/opt_scripts/opt_secpol
  # (make_saved / EXTRA_FILE_PREFIX=(secpolgen secpolused)). The build+boot cycle below is
  # the verified shape; the saved-state wiring is the one knob to confirm on hardware.
  SAVED_MOUNT="-v $SAVED:/saved:ro"
  export SAVED_MOUNT
  mkq "$WORK_SEC" "--type=$TYPE --secpol=secure --repos=/fw:\$QNX_TARGET --force --clean --build"
  say ""
  say "Image built under: $WORK_SEC/output"
  find "$WORK_SEC" -name '*.img' -maxdepth 3 2>/dev/null | sed 's/^/  /' || true
  say ""
  cmd_pi_steps secure
}

cmd_pi_steps() {
  which=${1:-develop}
  case "$which" in
    develop)
      cat <<'EOF'

=== Step 2/4 (ON THE PI): capture the policy ===
  1. Flash the develop .img to the SPARE card (docs/local/reflash-spare-card.md). NOT the Lexar.
  2. Boot the Pi on the spare card.
  3. Deploy the stack the normal way (proven path), from the Mac:
       scripts/deploy.sh qnxuser@qnxpi.local
  4. On the Pi, start the full stack so its processes are live and typed:
       cd cp && ./cp-run.sh start
     Confirm odo-notary / odo-sampler / odo-uplink are running and /dev/odo exists.
  5. Run the capture (develop mode logs/permits; secpolgenerate records the types):
       secpolgenerate        # writes /data/var/secpol/saved-state
  6. Back on the Mac:
       scripts/build-typed-image.sh fetch-saved-state qnxuser@qnxpi.local
       scripts/build-typed-image.sh secure
EOF
      ;;
    secure)
      cat <<'EOF'

=== Step 4/4 (ON THE PI): verify enforcement ===
  1. Flash the secure .img to the spare card, boot.
  2. Deploy + start the stack again if it is not bundled:
       scripts/deploy.sh qnxuser@qnxpi.local ; ssh ... 'cd cp && ./cp-run.sh start'
  3. Verify the stack still works under enforcement:
       - /dev/odo present, chain advances, verifier on the Mac still agrees;
       - a refused write is still signed (M4 path), errno recorded;
       - pidin -p <procs> shows the Clockproof processes carrying their types.
  4. Log the run to results/d6-typed-image.txt (exact types, any refusals, errnos).
     If enforcement breaks the notary/uplink, that is the result to record — do not
     loosen the policy silently; note what ability was missing.
EOF
      ;;
    *) die "pi-steps: expected 'develop' or 'secure'" ;;
  esac
}

case "${1:-}" in
  preflight)         cmd_preflight ;;
  develop)           cmd_develop ;;
  fetch-saved-state) shift; cmd_fetch_saved_state "${1:-$PI}" ;;
  secure)            cmd_secure ;;
  pi-steps)          shift; cmd_pi_steps "${1:-develop}" ;;
  *) sed -n '1,45p' "$0"; exit 2 ;;
esac
