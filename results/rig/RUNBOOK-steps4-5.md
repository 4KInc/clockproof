# Runbook — Task 8 Steps 4 & 5 (+ overnight), real 275 km chain

Hardware actions are marked **YOU:**. Everything else is a command to run from the Mac
(working dir `~/Projects/clockproof` unless noted). Nothing here resets or restores the
registry DB.

> **SECURITY — card images hold the device private key.** A full card image contains
> `/data/cp/key`. Keep every `.img` under `~/Projects/clockproof-media` (OUTSIDE the repo).
> **Never commit or upload an image.** Only the sha256 text files go into `results/`.

## Conventions / known values

```
MAC_IP=192.168.1.249
PI="ssh -o MACs=hmac-sha2-256 qnxuser@qnxpi.local"
SCP="scp -o MACs=hmac-sha2-256"
DEVICE_ID=4f3a514f0cd16d1997fefb5d037f471a          # resume-by-hash (VIN unavailable)
PINNED=examples/registry.pub                          # fingerprint e78a:1a27:...:704d
PY=~/Projects/clockproof/.venv/bin/python
REG=~/Projects/clockproof-registry                    # DB: registry.sqlite (DO NOT reset/restore)
MEDIA=~/Projects/clockproof-media                      # big .img live here, OUTSIDE the repo; never commit
PROD_SHA=6d845dbaad47f973773d163a171d6e675d524be42466783a92c960147aee48b2   # production odo-notary on the Pi (reproducible HEAD build; provenance: results/rig/notary-provenance-20261213.md). Retired: 52105fa2...
# fault binary sha256: see results/rig/step4-faultpull/odo-notary-faultpull.sha256 (verify before staging)
```

Shell helpers (paste once per terminal):
```
PI() { ssh -o MACs=hmac-sha2-256 qnxuser@qnxpi.local "$@"; }
pihead()   { PI 'cat /dev/odo/status' | sed -nE 's/.*"seq":([0-9]+).*/\1/p'; }          # device head seq
reganchor(){ PI 'tail -60 /data/var/log/cp-uplink.log' | sed -nE 's/.*anchored seq ([0-9]+).*/\1/p' | tail -1; }
# After EVERY power-on, BEFORE cp-run start: sanity-check the clock and record it.
bootcheck(){ d=$(PI date); echo "$(date -u +%FT%TZ) boot: $d" | tee -a "$1"; echo "$d" | grep -q 2026 \
             || echo "!! CLOCK NOT 2026 — fix before starting: PI 'sudo date MMDDhhmm2026'"; }
```

Registry must stay up the whole time (already serving on :47210). Keep the Mac awake:
```
caffeinate -dimsu &            # run once; kill (%1) when fully done
lsof -nP -iTCP:47210 -sTCP:LISTEN | tail -1     # confirm the registry is listening
```

### Time & disk estimates (the 4 card transfers in Step 5)

Full-card `dd` over a USB reader runs ~20–40 MB/s. Per transfer and total, by card size:

| Card | Per transfer (~30 MB/s) | 4 transfers | Disk on $MEDIA (cardA.img + cardB.img) |
|------|-------------------------|-------------|----------------------------------------|
| 16 GB | ~9 min   | ~35 min | ~32 GB |
| 32 GB | ~18 min  | ~70 min | ~64 GB |
| 64 GB | ~35 min  | ~140 min| ~128 GB |

The 4 transfers are: read A, read B, restore A, restore B. Only two images are ever stored
(A and B); restores read those back. Make sure `$MEDIA` has room for two full-card images.

---

# STEP 4 — power-pull durability

The fault binary (`odo-notary-faultpull`) is armed ONLY when `CP_FAULT_PULL=1` is in its
environment, and fires at most ONCE per process; without that env it behaves exactly like
production. It is run from its own path via `NOTARY_BIN=` — the production `odo-notary` is
never overwritten, so a reboot can only ever bring up production.

## Part A — one controlled pull in the fsync→ANCHORED gap

4A.0  **STALE-SCRIPT GAP — do this first (learned 2026-12-13).** `NOTARY_BIN`/`CP_FAULT_PULL`
and the faultpull entry in the copy loop exist only in the CURRENT `scripts/target/cp-run.sh`.
An older `~/cp/cp-run.sh` on the Pi silently ignores them and the copy loop never stages the
fault binary into BIN, so arming falls back to the production notary with NO error. Push the
current script and confirm it has the Step-4 tokens:
```
$SCP scripts/target/cp-run.sh qnxuser@qnxpi.local:cp/cp-run.sh
PI 'sha256sum ~/cp/cp-run.sh'                        # must equal scripts/target/cp-run.sh (95a68c8d...)
PI 'grep -c "NOTARY_BIN\|CP_FAULT_PULL\|faultpull" ~/cp/cp-run.sh'   # expect >= 7, not 0
```

4A.1  Stage the fault binary (do NOT touch odo-notary) and verify hashes. Stage it into BIN
explicitly too — do not trust the copy loop to do it:
```
$SCP build/aarch64le/odo-notary-faultpull qnxuser@qnxpi.local:cp/
PI 'sudo cp ~/cp/odo-notary-faultpull /data/opt/clockproof/odo-notary-faultpull.new && sudo chmod 755 /data/opt/clockproof/odo-notary-faultpull.new && sudo mv -f /data/opt/clockproof/odo-notary-faultpull.new /data/opt/clockproof/odo-notary-faultpull'
PI 'sha256sum ~/cp/odo-notary-faultpull /data/opt/clockproof/odo-notary-faultpull ~/cp/odo-notary'
# expect: both odo-notary-faultpull = (the sha in results/rig/step4-faultpull/...),  odo-notary = $PROD_SHA (untouched)
```

4A.2  Launch with the fault notary via NOTARY_BIN, armed, resuming the real chain:
```
PI 'sudo sh ~qnxuser/cp/cp-run.sh stop'
PI 'sleep 2; sudo pidin -f a_n | grep -iE "odo-(notary|sampler|uplink)" || echo STOPPED'   # confirm a clean stop
PI "sudo env UPLINK_INTERVAL=10 DEVICE_ID=$DEVICE_ID NOTARY_BIN=/data/opt/clockproof/odo-notary-faultpull CP_FAULT_PULL=1 sh ~qnxuser/cp/cp-run.sh start $MAC_IP >/dev/null 2>&1 &"
sleep 6
# VERIFY the running notary is the fault binary by its EXEC PATH (run pidin as root: a non-root
# pidin over ssh only sees its own processes and will look empty even when services are up):
PI 'sudo pidin -f a_n | grep -iE "odo-notary"'       # MUST read .../odo-notary-faultpull, not .../odo-notary
PI "sha256sum /data/opt/clockproof/odo-notary"       # production copy still $PROD_SHA, untouched
```

4A.3  **This build fires on the FIRST anchor at startup** — not on a manual `odo-ctl checkpoint`.
So the 30 s "PULL NOW" window opens as soon as the armed notary comes up in 4A.2. Have your hand
on the plug before you launch. Watch for the window:
```
PI 'tail -n 20 /data/var/log/cp-notary.log'          # look for: "CP_FAULT_PULL armed: ... PULL NOW (holding 30 s)"
```

4A.4  **YOU:** the instant you see `PULL NOW`, pull the Pi's power. (Miss the 30 s window and it
logs "30 s elapsed … will not fire again this process" and writes ANCHORED — just redo from 4A.2:
`stop`, confirm stopped, relaunch armed, be ready.)

4A.5  First post-boot checks, BEFORE starting anything (production integrity + sane clock):
```
TS=$(date +%Y%m%d-%H%M%S); OUT=results/rig/step4-faultpull/pullA-$TS; mkdir -p $OUT
# YOU: power the Pi back on, wait ~30 s for boot.
bootcheck $OUT/boot-times.txt                        # clock must read 2026 (item 5)
PI "sha256sum /data/opt/clockproof/odo-notary"       # MUST equal $PROD_SHA (production, not the fault binary)
PI 'sudo pidin -f a_n | grep -iE "odo-(notary|sampler|uplink)" || echo "nothing auto-started (good)"'   # pidin as root
```

4A.6  Start PRODUCTION (no CP_FAULT_PULL; default NOTARY_BIN = production odo-notary) and check:
```
PI "sudo env UPLINK_INTERVAL=10 DEVICE_ID=$DEVICE_ID sh ~qnxuser/cp/cp-run.sh start $MAC_IP >/dev/null 2>&1 &"
PI 'cat /dev/odo/chain'    > $OUT/chain.bin
PI 'cat /dev/odo/receipts' > $OUT/device.receipts
$PY tools/cp-verify.py $OUT/chain.bin | tee $OUT/verify.txt     # chain verifies end to end
$PY - $OUT/chain.bin <<'PYEOF'
import sys; sys.path.insert(0,"tools"); import cpchain as cc
_,recs=cc.split_export(open(sys.argv[1],"rb").read()); rs=[cc.parse(r) for r in recs]
print("COUNTER_RESET records:", sum(r["name"]=="COUNTER_RESET" for r in rs))
print("tail:", [(r["seq"],r["name"]) for r in rs[-6:]])   # no half-written ANCHORED at the tail
PYEOF
# next anchor must certify VERIFIED and the pulled receipt must be an orphan (harmless):
PI '/data/opt/clockproof/odo-ctl checkpoint'; sleep 12
PI 'cat /dev/odo/chain' > $OUT/chain-after.bin
( cd $REG && $PY ~/Projects/clockproof/tools/cp-registry.py --db registry.sqlite export-bundle $DEVICE_ID $OLDPWD/$OUT/bundle )
$PY tools/cp-certificate.py $OUT/chain-after.bin --registry-pub $PINNED \
   --receipts $OUT/bundle.receipts --statement $OUT/bundle.statement --json > $OUT/cert.json
$PY -c "import json;f=json.load(open('$OUT/cert.json'));print('verdict',f['verdict']);print([a for a in (f.get('receipts') or {}).get('anchors',[])])"
# PASS = verify OK, 0 COUNTER_RESET, no dangling ANCHORED at the tail, cert VERIFIED,
#        the pulled receipt shows "orphan receipt (harmless)".
```

## Part B (if time) — 5 random pulls on the PRODUCTION binary

Production is already installed ($PROD_SHA). Drive an anchoring loop and pull at random:
```
PI "sudo env UPLINK_INTERVAL=5 DEVICE_ID=$DEVICE_ID sh ~qnxuser/cp/cp-run.sh start $MAC_IP >/dev/null 2>&1 &"
PI 'while true; do /data/opt/clockproof/odo-ctl checkpoint; sleep 3; done'   # leave running
```
**YOU:** pull power at 5 unpredictable moments. After EACH pull (N = 1..5):
```
# YOU: power on, wait ~30 s
bootcheck results/rig/step4-faultpull/prodpull-$N.boot.txt
PI "sha256sum /data/opt/clockproof/odo-notary"      # still $PROD_SHA
PI "sudo env DEVICE_ID=$DEVICE_ID sh ~qnxuser/cp/cp-run.sh start $MAC_IP >/dev/null 2>&1 &"
PI 'cat /dev/odo/chain' > results/rig/step4-faultpull/prodpull-$N.bin
$PY tools/cp-verify.py results/rig/step4-faultpull/prodpull-$N.bin | tee results/rig/step4-faultpull/prodpull-$N.verify.txt
# PASS each = verify OK, chain intact, any power-loss handled honestly (no silent gap).
```
Restart the checkpoint loop after each boot; stop it (Ctrl-C) when the 5 are done.

---

# STEP 5 — rollback / fork + full card-image restore

Keep the registry serving and its DB intact throughout. **Every dd goes through
`tools/card-guard.sh`**, which refuses disk0/disk1 and any internal/non-removable disk,
unmounts the card, prints its name+size, and makes you type "yes".

```
RES=results/rig/step5-rollback-fork-$(date +%Y%m%d-%H%M%S); mkdir -p $RES; mkdir -p $MEDIA
```

**PREFLIGHT — run before EVERY boot below, and after EVERY card restore** (restoring an image
brings back that card's binaries, which could be a stale/wrong build — the Step-4 stale-script
trap). It sha256s the deployed `cp-run.sh` / `odo-notary` / `odo-uplink` against the pinned
known-good builds and refuses (exit 1) on any mismatch, writing a report into `$RES`:
```
scripts/step5-preflight.sh $RES <label>    # e.g. 5.1-baseline, 5.3-afterRestoreA, 5.5-afterRestoreB
```
Pins + how to reproduce `odo-notary`: `results/rig/notary-provenance-20261213.md`. Card A/B are
imaged with the pinned build already deployed, so the preflight must PASS after each restore;
a FAIL means the card holds the wrong binary — stop and re-deploy before booting services.

### 5.1  Clean shutdown, image card A (current state)
```
PI 'sudo sh ~qnxuser/cp/cp-run.sh stop'              # signs SHUTDOWN
```
**YOU:** power off the Pi, remove the microSD, insert it into the Mac.
```
diskutil list                                        # YOU: identify the card by size; note diskN
CARD=disk4                                            # <-- YOU: EDIT to the real one
tools/card-guard.sh read $CARD $MEDIA/cardA.img      # guard: external+removable, unmount, "yes", then dd
shasum -a 256 $MEDIA/cardA.img | tee $RES/cardA.sha256
# lock in the exact card size so later writes must match the same card:
export EXPECT_BYTES=$(stat -f%z $MEDIA/cardA.img)
```
**YOU:** put the card back in the Pi, power on.

### 5.2  Boot, make 3+ anchors, clean shutdown, image card B (ahead of A)
```
bootcheck $RES/boot-5.2.txt
PI "sudo env UPLINK_INTERVAL=10 DEVICE_ID=$DEVICE_ID sh ~qnxuser/cp/cp-run.sh start $MAC_IP >/dev/null 2>&1 &"
for i in 1 2 3 4; do PI '/data/opt/clockproof/odo-ctl checkpoint'; sleep 12; done
echo "head $(pihead)   anchored $(reganchor)"        # anchor advanced
PI 'sudo sh ~qnxuser/cp/cp-run.sh stop'
```
**YOU:** power off, card into the Mac (same card).
```
tools/card-guard.sh read $CARD $MEDIA/cardB.img      # EXPECT_BYTES guards same-card
shasum -a 256 $MEDIA/cardB.img | tee $RES/cardB.sha256
```
(The registry's anchor is now at B's head. Leave the card in the Mac for 5.3.)

### 5.3  Restore A, boot, expect ROLLBACK
```
tools/card-guard.sh write $CARD $MEDIA/cardA.img     # restore the OLDER image A onto the card
```
**YOU:** card into the Pi, power on.
```
bootcheck $RES/boot-5.3.txt
PI "sudo env UPLINK_INTERVAL=10 DEVICE_ID=$DEVICE_ID sh ~qnxuser/cp/cp-run.sh start $MAC_IP >/dev/null 2>&1 &"
sleep 12
PI 'tail -5 /data/var/log/cp-uplink.log'             # expect status ROLLBACK
PI 'cat /dev/odo/chain' > $RES/A-export.bin
( cd $REG && $PY ~/Projects/clockproof/tools/cp-registry.py --db registry.sqlite export-bundle $DEVICE_ID $OLDPWD/$RES/bundle-afterB )
# bundle-only offline proof (export + bundle + pinned key, no live registry):
$PY tools/cp-certificate.py $RES/A-export.bin --registry-pub $PINNED \
   --statement $RES/bundle-afterB.statement --receipts $RES/bundle-afterB.receipts --json \
   | tee $RES/rollback-verdict.json | $PY -c "import json,sys;print('verdict',json.load(sys.stdin)['verdict'])"
# ASSERT the refused upload issued NO receipt and appended NO ANCHORED:
PI 'tail -5 /data/var/log/cp-uplink.log | grep -q "notary signed ANCHORED" && echo "FAIL: an ANCHORED was signed" || echo "OK: no ANCHORED signed for the refused upload"'
$PY - $RES/A-export.bin <<'PYEOF'
import sys; sys.path.insert(0,"tools"); import cpchain as cc
_,recs=cc.split_export(open(sys.argv[1],"rb").read()); rs=[cc.parse(r) for r in recs]
print("A head:", rs[-1]["seq"], rs[-1]["name"], " (no new ANCHORED should have been appended)")
PYEOF
( cd $REG && $PY ~/Projects/clockproof/tools/cp-registry.py --db registry.sqlite log --device $DEVICE_ID | tail -3 )  # last decision ROLLBACK, not OK -> no receipt issued
# PASS = uplink logged ROLLBACK, cert verdict ROLLBACK, no ANCHORED signed, last registry decision ROLLBACK (no receipt).
```

### 5.4  From A, drive PAST the anchor, then anchor → expect FORK
The registry checks ROLLBACK (head behind the anchor) BEFORE FORK, so A must climb strictly
**past** the anchored seq with its own divergent records for the upload to be judged FORK.
```
echo "A head $(pihead)   registry anchored $(reganchor)"
# add divergent records until A's head seq > the registry's anchored seq (checkpoints, or YOU: turn the wheel):
while [ "$(pihead)" -le "$(reganchor)" ]; do PI '/data/opt/clockproof/odo-ctl checkpoint'; sleep 2; done
echo "A head $(pihead) > anchored $(reganchor)  (precondition for FORK satisfied)"
[ "$(pihead)" -gt "$(reganchor)" ] || { echo "NOT AHEAD — add more checkpoints/turns before continuing"; }
sleep 12
PI 'tail -5 /data/var/log/cp-uplink.log'             # expect status FORK
PI 'cat /dev/odo/chain' > $RES/A-forked-export.bin
$PY tools/cp-certificate.py $RES/A-forked-export.bin --registry-pub $PINNED \
   --statement $RES/bundle-afterB.statement --receipts $RES/bundle-afterB.receipts --json \
   | tee $RES/fork-verdict.json | $PY -c "import json,sys;print('verdict',json.load(sys.stdin)['verdict'])"
PI 'sudo sh ~qnxuser/cp/cp-run.sh stop'
# PASS = A head > anchored, uplink logged FORK, cert verdict FORK.
```

### 5.5  Restore B, confirm its sha256, continue the main chain
```
tools/card-guard.sh write $CARD $MEDIA/cardB.img     # restore B onto the card
# confirm the restore byte-for-byte (re-read the card, compare to cardB.sha256):
SIZE=$(stat -f%z $MEDIA/cardB.img)
sudo dd if=/dev/r$CARD bs=4m count=$(( (SIZE+4194303)/4194304 )) 2>/dev/null | head -c $SIZE | shasum -a 256
cat $RES/cardB.sha256        # the two hashes MUST match
```
**YOU:** card into the Pi, power on.
```
bootcheck $RES/boot-5.5.txt
PI "sudo env UPLINK_INTERVAL=10 DEVICE_ID=$DEVICE_ID sh ~qnxuser/cp/cp-run.sh start $MAC_IP >/dev/null 2>&1 &"
sleep 12
PI 'tail -5 /data/var/log/cp-uplink.log'             # expect OK; main chain continues from B
PI 'cat /dev/odo/chain' > $RES/B-restored-export.bin
$PY tools/cp-certificate.py $RES/B-restored-export.bin --registry-pub $PINNED --json \
   | $PY -c "import json,sys;print('verdict',json.load(sys.stdin)['verdict'])"
# registry incidents (the ROLLBACK + FORK) are kept on purpose:
( cd $REG && $PY ~/Projects/clockproof/tools/cp-registry.py --db registry.sqlite log --device $DEVICE_ID | tail -8 ) | tee $RES/registry-incidents.txt
unset EXPECT_BYTES
```

---

# Overnight + morning

**Tonight:** the rig is already anchoring at rest (sampler + uplink, idle). Just leave it,
with the registry up and the Mac awake (`caffeinate` above). Nothing to pull.

**In the morning:**
```
M=results/rig/overnight-$(date +%Y%m%d); mkdir -p $M
PI 'cat /dev/odo/chain' > $M/chain.bin
( cd $REG && $PY ~/Projects/clockproof/tools/cp-registry.py --db registry.sqlite export-bundle $DEVICE_ID $OLDPWD/$M/bundle )
# -o writes whatever --json selects (JSON when --json is set), so run twice:
# once for the HTML certificate, once for the JSON facts to stdout.
$PY tools/cp-certificate.py $M/chain.bin --registry-pub $PINNED \
   --receipts $M/bundle.receipts --statement $M/bundle.statement -o $M/certificate.html
$PY tools/cp-certificate.py $M/chain.bin --registry-pub $PINNED \
   --receipts $M/bundle.receipts --statement $M/bundle.statement --json > $M/cert.json
$PY -c "import json;f=json.load(open('$M/cert.json'));print('verdict',f['verdict']); \
print('anchors VERIFIED:', all(a['verdict'] in ('VERIFIED','orphan receipt (harmless)') for a in (f.get('receipts') or {}).get('anchors',[])))"
# PASS = verdict VERIFIED and every anchor VERIFIED (orphans, if any, harmless).
```

When everything is captured, `kill %1` the `caffeinate`, and commit the `results/` artifacts (Step 6).
Remember: `$MEDIA/*.img` are never committed — only the sha256 text files under `results/`.
