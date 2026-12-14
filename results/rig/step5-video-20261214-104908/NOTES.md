# Filmed Step 5 re-run (reproduced on camera) — 2026-12-14 10:49 CST

Primary device 4f3a514f…, real attack on camera. The original
results/rig/step5-rollback-fork-20261213-115918/ run stays the PRIMARY evidence;
this run is cited in the README as "reproduced on camera".

## Pre-flight gate checks (host-only, before any rig action)
- 0a dist_b phantom check: PASS. Over the overnight soak (seq 5424->5695) the
  B-wheel did not move: dist_a delta 0 mm, dist_b delta 0 mm. Wheel genuinely at rest.
- 0b FORK-drive measurement: card A imaged head (seq 5386) sits at dist_a 275.842 km
  (= anchor) and dist_b 288.698 km (2.1 mm... 2.1 m below anchor 288.700). The binding
  witness is SEQ: ROLLBACK is checked before FORK (cp-registry.py), so A's head must
  clear the anchor on seq AND dist_a AND dist_b before FORK can fire. seq is the long
  pole: ~401 records (5386 -> past 5786).
- Rate reconcile: automatic checkpoints are time-gated at ~10 s (cp-notary default,
  every 100 m-A OR 10 s; 100 m unreachable on the rig). FORCED checkpoints via
  `odo-ctl checkpoint [count]` add a record each without changing distance (odo_ctl.c)
  at ~2.5 s each (Dec-13 rate) -> ~401 records ~= 17 min. The TT motor runs briefly to
  clear dist_b past 288.700 km (2.1 m). Decision: motor for dist_b, forced checkpoints
  for the seq climb.

## Beat 0 — freeze (host, no camera)
- Final OK upload: seq 5786 anchored at 275.842 km (cp-uplink.log).
- Stopped ONLY odo-uplink (slay -f -s SIGTERM odo-uplink); notary left running.
- Registry anchor frozen at seq 5786. Confirmed uplink log not growing.
- Reason: stop the uplink racking up ~400 refused ROLLBACK uploads during the climb;
  restart it only for the ROLLBACK beat (one upload) and the FORK beat. Keeps this
  run's refused-upload counts small and meaningful.
- Overnight soak report already exported, verified (686 anchors all VERIFIED) and
  committed (979a24a) at head 5695; this filmed run is a separate dir.

## Beat 1 — image card G (good/current state), host + you at the reader
- Clean stop: notary signed seq 5788 SHUTDOWN (km 275.842); card G head = seq 5788.
- Pi powered off (power-safe, stack stopped, synced), card moved to Mac UHS-II reader (disk10).
- card-guard read disk10 -> cardG.img: ACCEPT (Built In SDXC Reader, Secure Digital,
  62,599,987,200 B exact, Clockproof layout FAT32+0xB2+0xB3). 62599987200 bytes read, no errors.
- cardG.img sha256 = 754ec961252652e388c5e430635dced34b6dcf460bc728fde620506d2819a8a6 (cardG.img.sha256)
- Restore-image integrity: cardA.img sha256 5c9d3c8de84a2d1faa3ddbbb8dc200f5aa390ee7b4d752b2a7a75bbc1be62148 PASS (matches original).
- cardG.img, cardA.img live in ~/Projects/clockproof-media/ (OUTSIDE the repo, never committed; only .sha256 text is saved here).

## Beat 2 — ROLLBACK (filmed: screen recording of HUD + cp-verify)
- card-guard write disk10 <- cardA.img: layout confirmed, image size == disk size,
  62599987200 bytes written, no errors, unmounted (bytes pristine). Card now = card A (head 5386).
- Read-back hash skipped by design; integrity gated downstream by boot preflight (PROD_SHA pins)
  and cp-verify CHAIN OK (a faulty write fails both).

## Beat 2 — ROLLBACK RESULT (PASS)
- FINDING: the cp stack AUTO-STARTS on boot (first ROLLBACK 19:09:12, right after the
  card-A boot, before any manual start). Not a manual start as assumed.
- Card A boot: head 5386 -> boot CONFIG -> head 5389, km 275.842, km_b 288.698, boot 27.
- Registry refused every upload: "ROLLBACK, anchored seq 5786: head seq 5389 ... behind anchor 5786".
- This run's refused ROLLBACK uploads: 57 (19:09:12 -> 19:18:33). Registry rollback incidents 74 -> 131.
- Bundle-only cp-verify (A-rollback-export.bin vs bundle-rollback): chain CHAIN OK (overall VERIFIED),
  head-statement verdict ROLLBACK, anchored_seq 5786. No ANCHORED signed, no receipt issued.
- uplink stopped after the beat (slay odo-uplink); notary left running for the climb.

## Beat 3 — FORK climb (phone: wheel)
- Motor cleared dist_b to 288.716 km (10.7 m past anchor 288.700) and dist_a to 275.866 km.
  A SENSOR_MISMATCH event logged (A +24 m vs B +19 m during the spin) — recorded faithfully, no effect on FORK.
- Forced checkpoints: odo-ctl checkpoint 382 signed in ~3 s (~7 ms each, NOT 2.5 s). seq 5409 -> 5792.
- All three witnesses past the frozen anchor (seq 5786 / dist_a 275.842 / dist_b 288.700). Chain CHAIN OK (5793 recs).

## Beat 4 — FORK (screen: uplink tail) RESULT (PASS)
- Restarted uplink -> "FORK, anchored seq 5786: seq 5787 does not chain from the anchored seq 5786".
- This run's refused FORK uploads: 5. Registry fork incidents 20 -> 25.
- Forked export A-forked-export.bin: 5795 records, CHAIN OK (internally valid), head-statement verdict FORK.
- This run's refused totals: 57 ROLLBACK + 5 FORK. No ANCHORED signed, no receipt issued for any refused upload.

## Phone footage (in ~/Projects/clockproof-media/step5-video-20261214/, OUTSIDE repo)
- beat2-cardA-swap-7897.MOV  (1920x1080 30fps, 39s)  — card A swap-in (ROLLBACK attack)  [confirm]
- beat3-wheel-7898.MOV        (1920x1080 30fps, 46s)  — wheel/motor spin (FORK climb)     [confirm]
- Screen recordings (uplink tail ROLLBACK, FORK; + VERIFIED certificate) captured by the user separately.
- beat2-rollback-screen.mov (screen cap 13:17) — uplink tail showing ROLLBACK
- beat4-fork-screen.mov      (screen cap 13:29) — uplink tail showing FORK

## Beat 5 — RECOVER (phone: card swap; screen: VERIFIED certificate) RESULT (PASS)
- cardG.img written back (62599987200 bytes, exact). Preflight after restore: all 5 pins OK. Date 2026-12-14 20:07 UTC.
- NOTE: stack did NOT auto-start on card G (it had appeared to on card A); started manually via cp-run.sh. Minor, unexplained; manual start is the controlled path.
- Boot 29. Uplink: "sent seq 5787..5790: OK, anchored seq 5790: 4 new records" -> anchor advanced past 5786, new ANCHORED receipt signed. Then seq 5791 OK.
- G-resumed-export.bin: 5792 records, CHAIN OK. bundle-only cp-verify: head-statement OK, anchored_seq 5791, all anchor receipts VERIFIED.
- recovery-certificate.html verdict: VERIFIED.
- Registry remembers: incident counts persist 131 ROLLBACK / 25 FORK (incl. this run's 57 + 5).

## This filmed run — refused-upload counts (its own)
- 57 ROLLBACK + 5 FORK refused uploads. No ANCHORED signed / no receipt issued for any refused upload.
- beat5-recovery-swap-7899.MOV (phone, 1080p30, 38s) — card G going into Pi + power-on (recovery)
- beat5-certificate-screen.mov (screen, 3680x2392, 57s) — recovery-certificate.html VERIFIED [captured]

## Beat 6 — M5 + M7 re-takes (new logged runs) RESULT (PASS)
- M5 results/rig/m5-20261214-145553: 3/3 PASS, latency 2.234-2.309 s, baseline 121 s A487/B488 ticks 0 alarms. Chain 5875 recs CHAIN OK.
- M7 results/rig/m7-20261214-155038: 3/3 PASS, loss 0.6-1.7 m <= ~2 m allowed, device-ID 4f3a514f.. intact across 3 reboots. Last chain 5920 recs CHAIN OK, 21 POWERLOSS.
- cp-rig UI made attractive (commit dcd0420); m7 --device-id added for device-ID-resumed chains (commit e23f521).
- Footage: m5-terminal-screen.mov; m7-terminal-screen.mov + m7-powerswitch-7902.MOV. No M5 phone clip.

## M6 re-take ABANDONED (fragile IMU mount) — footage is B-ROLL ONLY
- results/rig/m6-20261214-160831: 0/3 {2} fires -> FAILED. Root cause: MPU decoupled from the motor can
  during the trials (chain fired {1} 'A stopped, B moving' = wheel WAS spinning, yet motion_q15=0 during
  the holds; coupled 32767 at pre-check, bumped reaching in to flip the toggles). NOT demo evidence.
- M6 both-feeds rule stays PROVEN by the 7 signed BLOCKER_SUSPECT{2} fires already in the chain history
  (seq 5825 and earlier). Any use of the B-roll must cite the proven M6 run, NOT this failed one.
- m6-bothswitches-broll-7903.MOV: phone, both-switches-off action. B-ROLL ONLY, no verdict claim.
