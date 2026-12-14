Overnight at-rest soak — card B, device 4f3a514f…

What this is
------------
After the Step 5 card-image restore resumed card B cleanly (anchored seq 5424),
the rig was left parked and powered overnight, uplinking every 10 s, from the
evening of 2026-12-13 to the morning of 2026-12-14 (~07:00 CST). The car never
moved: the primary odometer held 275.842 km the whole time. The point of the
soak is to show the anchor keeps advancing and every receipt stays verifiable
with the car sitting still — no drift, no spurious tamper, no stall.

Single boot (boot 28) across the whole window — no reboot.

Bundle exported (all public; no key material)
----------------------------------------------
  soak.bin         chain export read from /dev/odo/chain (read-only), 5,696 records, head seq 5695
  soak.receipts    1,368 signed registry receipts
  soak.statement   signed registry head statement
  soak-verify.json cp-verify output (below)
  soak-certificate.html  buyer-facing certificate, verdict VERIFIED

Export ordering: the chain snapshot is taken FIRST, then the receipts/statement,
so the registry's anchored seq is always >= the chain head. (Taken the other way
round on a live soak, the chain can be one anchor ahead of the receipts and that
last anchor reads as a spurious "missing receipt".)

Verify (cp-verify soak.bin --registry-pub examples/registry.pub
        --receipts soak.receipts --statement soak.statement)
------------------------------------------------------------
  overall:            VERIFIED
  anchors:            686 ANCHORED records, every one at 275.842 km, all VERIFIED
  non-verified:       0
  orphan receipts:    682 (harmless — registry receipts beyond this chain snapshot
                      and from prior card states; they match no record here)
  head statement:     OK, anchored seq 5695
  pinned registry key fingerprint: e78a:1a27:608c:3761:2214:3ff2:1f75:704d

Overnight contribution: 136 new ANCHORED records (seq 5424 -> 5695) added while
parked, the odometer unmoved.

The registry still remembers Step 5: 74 ROLLBACK and 20 FORK refused uploads in
the device's incident history, carried in the signed statement. Recovery does
not erase the incident record.
