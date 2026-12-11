# Runbook — Task 8 Steps 4 & 5 (+ overnight), real 275 km chain

Hardware actions are marked **YOU:**. Everything else is a command to run from the Mac
(working dir `~/Projects/clockproof` unless noted). Nothing here resets or restores the
registry DB.

## Conventions / known values

```
MAC_IP=192.168.1.249
PI="ssh -o MACs=hmac-sha2-256 qnxuser@qnxpi.local"
SCP="scp -o MACs=hmac-sha2-256"
DEVICE_ID=4f3a514f0cd16d1997fefb5d037f471a          # resume-by-hash (VIN unavailable)
PINNED=examples/registry.pub                          # fingerprint e78a:1a27:...:704d
PY=~/Projects/clockproof/.venv/bin/python
REG=~/Projects/clockproof-registry                    # DB: registry.sqlite (DO NOT reset)
MEDIA=~/Projects/clockproof-media                      # big images live here, OUTSIDE the repo
fault binary sha256 : 0deceae40efbff6b026c4e54f4fb508bde854b91423bd65a78d8228c7fe057e2
prod  binary (on Pi): 52105fa2425ea20119967884e048d7fd55c68ebeda147787131f13476cae5d0e
```

Registry must stay up the whole time (it already serves on :47210). Keep the Mac awake:
```
caffeinate -dimsu &            # run once; kill it when fully done
lsof -nP -iTCP:47210 -sTCP:LISTEN | tail -1     # confirm the registry is listening
```

---

# STEP 4 — power-pull durability

## Part A — one controlled pull in the fsync→ANCHORED gap (fault binary)

4A.1  Stage the fault binary on the Pi and keep production safe:
```
$SCP build/aarch64le/odo-notary-faultpull qnxuser@qnxpi.local:cp/
$PI 'cp ~/cp/odo-notary ~/cp/odo-notary.prod && cp ~/cp/odo-notary-faultpull ~/cp/odo-notary && sha256sum ~/cp/odo-notary'
# expect: 0deceae4...  (the fault binary is now what cp-run will install as the notary)
```

4A.2  Launch with the fault notary (sampler+notary+uplink), resuming the real chain:
```
$PI 'sudo sh ~qnxuser/cp/cp-run.sh stop'
$PI "sudo env UPLINK_INTERVAL=10 DEVICE_ID=$DEVICE_ID sh ~qnxuser/cp/cp-run.sh start $MAC_IP >/dev/null 2>&1 &"
$PI 'sha256sum /data/opt/clockproof/odo-notary'     # confirm 0deceae4... is what is running
```

4A.3  Trigger one anchor so the notary enters the gap and blocks 30 s:
```
$PI '/data/opt/clockproof/odo-ctl checkpoint'       # new non-ANCHORED head -> uplink relays a receipt
$PI 'tail -f /data/var/log/cp-notary.log'           # watch for: "CP_FAULT_PULL: ... PULL NOW (holding 30 s)"
```

4A.4  **YOU:** the instant you see `PULL NOW`, pull the Pi's power. (If you miss the 30 s
window it logs "30 s elapsed with no pull" and writes ANCHORED normally — just redo 4A.3.)

4A.5  Restore the production notary, then boot:
```
$PI 'cp ~/cp/odo-notary.prod ~/cp/odo-notary && sha256sum ~/cp/odo-notary'   # expect 52105fa2...
```
**YOU:** power the Pi back on, wait ~30 s for boot.
```
$PI "sudo env UPLINK_INTERVAL=10 DEVICE_ID=$DEVICE_ID sh ~qnxuser/cp/cp-run.sh start $MAC_IP >/dev/null 2>&1 &"
$PI 'sha256sum /data/opt/clockproof/odo-notary'     # confirm 52105fa2... (production) is running
```

4A.6  Capture + checks (orphan harmless, no dangling ANCHORED, no COUNTER_RESET, next anchor VERIFIED):
```
TS=$(date +%Y%m%d-%H%M%S); OUT=results/rig/step4-faultpull/pullA-$TS; mkdir -p $OUT
$PI 'cat /dev/odo/chain'    > $OUT/chain.bin
$PI 'cat /dev/odo/receipts' > $OUT/device.receipts
# a) no COUNTER_RESET and no dangling ANCHORED, chain verifies end to end:
$PY tools/cp-verify.py $OUT/chain.bin | tee $OUT/verify.txt
$PY - $OUT/chain.bin <<'PYEOF'
import sys; sys.path.insert(0,"tools"); import cpchain as cc
_,recs=cc.split_export(open(sys.argv[1],"rb").read()); rs=[cc.parse(r) for r in recs]
print("COUNTER_RESET records:", sum(r["name"]=="COUNTER_RESET" for r in rs))
print("tail:", [(r["seq"],r["name"]) for r in rs[-6:]])
PYEOF
# b) force the NEXT anchor, then a certificate must read VERIFIED with the orphan called harmless:
$PI '/data/opt/clockproof/odo-ctl checkpoint'; sleep 12
$PI 'cat /dev/odo/chain' > $OUT/chain-after.bin
( cd $REG && $PY ~/Projects/clockproof/tools/cp-registry.py --db registry.sqlite export-bundle $DEVICE_ID $OLDPWD/$OUT/bundle )
$PY tools/cp-certificate.py $OUT/chain-after.bin --registry-pub $PINNED \
   --receipts $OUT/bundle.receipts --statement $OUT/bundle.statement --json > $OUT/cert.json
$PY -c "import json;f=json.load(open('$OUT/cert.json'));print('verdict',f['verdict']);print([a for a in (f.get('receipts') or {}).get('anchors',[])])"
# PASS = verify.txt OK, 0 COUNTER_RESET, no half-written ANCHORED at the tail,
#        cert verdict VERIFIED, and the pulled receipt shows "orphan receipt (harmless)".
```

## Part B (if time) — 5 random pulls on the PRODUCTION binary

Production is already installed (52105fa2). Drive an anchoring loop and pull at random:
```
$PI "sudo env UPLINK_INTERVAL=5 DEVICE_ID=$DEVICE_ID sh ~qnxuser/cp/cp-run.sh start $MAC_IP >/dev/null 2>&1 &"
$PI 'while true; do /data/opt/clockproof/odo-ctl checkpoint; sleep 3; done'   # leave running
```
**YOU:** pull power at 5 unpredictable moments. After EACH pull:
```
# YOU: power on, wait ~30 s
$PI "sudo env DEVICE_ID=$DEVICE_ID sh ~qnxuser/cp/cp-run.sh start $MAC_IP >/dev/null 2>&1 &"
N=1   # bump 1..5
$PI 'cat /dev/odo/chain' > results/rig/step4-faultpull/prodpull-$N.bin
$PY tools/cp-verify.py results/rig/step4-faultpull/prodpull-$N.bin | tee results/rig/step4-faultpull/prodpull-$N.verify.txt
# PASS each time = verify OK, chain intact, any power-loss handled honestly (no silent gap).
```
Restart the checkpoint loop after each boot; stop it (Ctrl-C) when the 5 are done.

---

# STEP 5 — rollback / fork + full card-image restore

Keep the registry serving and its DB intact throughout. `rdiskN` = raw device (faster).
`4m` block size. **Double-check the disk number every time — dd to the wrong disk destroys data.**

```
RES=results/rig/step5-rollback-fork-$(date +%Y%m%d-%H%M%S); mkdir -p $RES; mkdir -p $MEDIA
```

### 5.1  Clean shutdown, image card A (current state)
```
$PI 'sudo sh ~qnxuser/cp/cp-run.sh stop'            # signs SHUTDOWN
```
**YOU:** power off the Pi, remove the microSD, insert it into the Mac.
```
diskutil list                                        # YOU: identify the card by size; note /dev/diskN
# YOU: set CARD to the card's raw device, e.g.:
CARD=/dev/rdisk4                                     # <-- EDIT to the real one
sudo dd if=$CARD of=$MEDIA/cardA.img bs=4m
shasum -a 256 $MEDIA/cardA.img | tee $RES/cardA.sha256
```
**YOU:** put the card back in the Pi, power on.

### 5.2  Boot, make 3+ anchors, clean shutdown, image card B (ahead of A)
```
$PI "sudo env UPLINK_INTERVAL=10 DEVICE_ID=$DEVICE_ID sh ~qnxuser/cp/cp-run.sh start $MAC_IP >/dev/null 2>&1 &"
for i in 1 2 3 4; do $PI '/data/opt/clockproof/odo-ctl checkpoint'; sleep 12; done
$PI 'grep -o "\"seq\":[0-9]*\|\"anchor\":[-0-9]*" /dev/odo/status'    # note the anchor advanced
$PI 'sudo sh ~qnxuser/cp/cp-run.sh stop'
```
**YOU:** power off, card into the Mac (same CARD device).
```
sudo dd if=$CARD of=$MEDIA/cardB.img bs=4m
shasum -a 256 $MEDIA/cardB.img | tee $RES/cardB.sha256
```
(The registry's anchor is now at B's head. Leave the card in the Mac for 5.3.)

### 5.3  Restore A, boot, expect ROLLBACK
```
# YOU: card in the Mac. Restore the OLDER image A onto it:
sudo dd if=$MEDIA/cardA.img of=$CARD bs=4m && sync
```
**YOU:** card into the Pi, power on.
```
$PI "sudo env UPLINK_INTERVAL=10 DEVICE_ID=$DEVICE_ID sh ~qnxuser/cp/cp-run.sh start $MAC_IP >/dev/null 2>&1 &"
sleep 12
$PI 'tail -3 /data/var/log/cp-uplink.log'            # expect status ROLLBACK
$PI 'cat /dev/odo/chain' > $RES/A-export.bin
( cd $REG && $PY ~/Projects/clockproof/tools/cp-registry.py --db registry.sqlite export-bundle $DEVICE_ID $OLDPWD/$RES/bundle-afterB )
# bundle-only offline proof (export + bundle + pinned key, no live registry):
$PY tools/cp-certificate.py $RES/A-export.bin --registry-pub $PINNED \
   --statement $RES/bundle-afterB.statement --receipts $RES/bundle-afterB.receipts --json \
   | tee $RES/rollback-verdict.json | $PY -c "import json,sys;print('verdict',json.load(sys.stdin)['verdict'])"
# PASS = uplink logged ROLLBACK and the certificate verdict is ROLLBACK.
```

### 5.4  From A, drive and anchor, expect FORK
```
$PI '/data/opt/clockproof/odo-ctl checkpoint'; sleep 12      # A now has records at seqs B anchored differently
$PI 'tail -3 /data/var/log/cp-uplink.log'            # expect status FORK
$PI 'cat /dev/odo/chain' > $RES/A-forked-export.bin
$PY tools/cp-certificate.py $RES/A-forked-export.bin --registry-pub $PINNED \
   --statement $RES/bundle-afterB.statement --receipts $RES/bundle-afterB.receipts --json \
   | tee $RES/fork-verdict.json | $PY -c "import json,sys;print('verdict',json.load(sys.stdin)['verdict'])"
# PASS = uplink logged FORK and the certificate verdict is FORK.
$PI 'sudo sh ~qnxuser/cp/cp-run.sh stop'
```

### 5.5  Restore B, confirm its sha256, continue the main chain
```
# YOU: card in the Mac.
sudo dd if=$MEDIA/cardB.img of=$CARD bs=4m && sync
# confirm the restore byte-for-byte (re-read the card, compare to cardB.sha256):
SIZE=$(stat -f%z $MEDIA/cardB.img)
sudo dd if=$CARD bs=4m count=$(( (SIZE+4194303)/4194304 )) | head -c $SIZE | shasum -a 256
cat $RES/cardB.sha256        # the two hashes must match
```
**YOU:** card into the Pi, power on.
```
$PI "sudo env UPLINK_INTERVAL=10 DEVICE_ID=$DEVICE_ID sh ~qnxuser/cp/cp-run.sh start $MAC_IP >/dev/null 2>&1 &"
sleep 12
$PI 'tail -3 /data/var/log/cp-uplink.log'            # expect OK; main chain continues from B
$PI 'cat /dev/odo/chain' > $RES/B-restored-export.bin
$PY tools/cp-certificate.py $RES/B-restored-export.bin --registry-pub $PINNED --json \
   | $PY -c "import json,sys;print('verdict',json.load(sys.stdin)['verdict'])"
# Registry incidents (the ROLLBACK + FORK) are kept on purpose:
( cd $REG && $PY ~/Projects/clockproof/tools/cp-registry.py --db registry.sqlite log --device $DEVICE_ID | tail -8 ) | tee $RES/registry-incidents.txt
```

---

# Overnight + morning

**Tonight:** the rig is already anchoring at rest (sampler + uplink, idle). Just leave it,
with the registry up and the Mac awake (`caffeinate` above). Nothing to pull.

**In the morning:**
```
M=results/rig/overnight-$(date +%Y%m%d); mkdir -p $M
$PI 'cat /dev/odo/chain' > $M/chain.bin
( cd $REG && $PY ~/Projects/clockproof/tools/cp-registry.py --db registry.sqlite export-bundle $DEVICE_ID $OLDPWD/$M/bundle )
$PY tools/cp-certificate.py $M/chain.bin --registry-pub $PINNED \
   --receipts $M/bundle.receipts --statement $M/bundle.statement -o $M/certificate.html --json > $M/cert.json
$PY -c "import json;f=json.load(open('$M/cert.json'));print('verdict',f['verdict']); \
print('anchors VERIFIED:', all(a['verdict'] in ('VERIFIED','orphan receipt (harmless)') for a in (f.get('receipts') or {}).get('anchors',[])))"
# PASS = verdict VERIFIED and every anchor VERIFIED (orphans, if any, harmless).
```

When everything is captured, `kill %1` the `caffeinate`, and commit the `results/` artifacts (Step 6).
