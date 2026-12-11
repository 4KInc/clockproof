# Step 3 — live wrong-key receipt rejection (real 275 km rig chain)

Device 4f3a514f0cd16d1997fefb5d037f471a (resumed by device-ID hash; enrolled by VIN hash).
Pinned registry key fingerprint e78a:1a27:608c:3761:2214:3ff2:1f75:704d.

## What was done
1. Real uplink stopped; `odo-ctl checkpoint` added a non-ANCHORED head (seq 4304, CHECKPOINT).
2. A throwaway TEST/DEMO fault server (scratchpad; wraps the committed tools/fault-registry.py,
   never the real registry) served the uplink protocol on :47211 and returned a receipt signed
   by a NON-pinned key:
       wrong key_id b94626b78bd67fe553515d3a7271b9cd
       wrong fingerprint 9856:40ad:7e72:40ef:8708:b3f2:a81e:7a48  (NOT the pinned key)
   Fault server log: `FAULT: issued wrong-key receipt for seq 4304 (275.842 km)`
3. One-shot uplink (as cpuplink) against :47211 relayed that receipt to the notary.

## Result (both halves of the deliverable)
- Errno to the uplink:
      odo-uplink: sent seq 4304..4304: OK, anchored seq 4304: FAULT/DEMO wrong-key receipt
      odo-uplink: notary refused ANCHORED for seq 4304: errno 22 (Invalid argument)
- Record in the chain (chain.bin):
      seq 4305  RECEIPT_REJECTED  aux=1 (reason 1 "bad signature")  aux2=4304
      cpchain describe: "registry receipt for seq 4304 refused: bad signature"

## Why reason 1 (bad signature), not reason 2 (wrong key_id)
The notary (src/cp_notary.c:557) verifies the receipt signature against the PINNED key
before any key_id comparison, and it requires the receipt's embedded pubkey to equal the
pinned pubkey (line 559). A receipt signed by any non-registry key therefore fails the
signature check first -> reason 1. Reason 2 is reached only when a signature verifies under
the pinned key but the key_id field disagrees, or when nothing is pinned. This is the
stricter/safer outcome; fault-registry.py's docstring was corrected to match.

## Restore
Real uplink restarted at :47210. The real registry accepted the checkpoint (4304) and the
RECEIPT_REJECTED record (4305) and anchored forward:
      odo-uplink: sent seq 4304..4305: OK, anchored seq 4305: 2 new records
      odo-uplink: notary signed ANCHORED for seq 4305
Chain back to normal operation; nothing about the real chain was lost.
