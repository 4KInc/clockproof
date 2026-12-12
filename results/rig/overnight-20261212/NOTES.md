# Overnight at-rest soak — real 275 km chain

**Date:** 2026-12-12 (soak started 2026-12-11 evening, ran continuously).
**Device ID (resume-by-hash):** `4f3a514f0cd16d1997fefb5d037f471a`
**Pinned registry key:** `examples/registry.pub` (fingerprint e78a:1a27:…:704d)

## What this is

The rig was left powered at rest overnight with the sampler + uplink idle and the
notary anchoring periodically against the live registry (no wheel motion). This
captures durability of the signed-anchor pipeline over a long unattended run.

## Soak behaviour (observed, every ~30 min)

- Head advanced steadily by periodic at-rest anchors (~one ANCHORED every ~5 min),
  seq **4482 → ~4731** over ~10.5 h, distance flat at **275.842 km** throughout.
- Uplink reported `OK` on every cycle (10 s interval); registry acked each head.
- Zero COUNTER_RESET, zero stalls across the whole run.

## Verification (this snapshot)

- `chain.bin` pulled from `/dev/odo/chain`: 908392 B = 40 B header + **4731 records**.
- Registry bundle exported from `registry.sqlite`: **431 receipts** + signed statement.
- Certificate built with the pinned registry key over chain + bundle.

**Result: `VERIFIED`.**

- Bundle anchors: 431 total — 215 `VERIFIED`, 216 `orphan receipt (harmless)`.
  Orphans are registry receipts with no matching in-chain flagged ANCHORED (a normal
  consequence of sidecar-first ordering); the verifier classifies them harmless.
- No FORK, no ROLLBACK, no bad-signature, no COUNTER_RESET.
- Distance: **275.842 km**.

PASS = overall verdict `VERIFIED` AND every anchor in (`VERIFIED`, `orphan receipt (harmless)`). Met.

## Files

- `chain.bin` — full chain at snapshot
- `bundle.receipts`, `bundle.statement` — registry export for this device
- `certificate.html` — human-readable certificate (verdict VERIFIED)
- `cert.json` — machine-readable facts
- `SHA256SUMS` — sha256 of all of the above

## Reproduce the verdict (needs only export + bundle + pinned key)

```
PY=~/Projects/clockproof/.venv/bin/python
cd ~/Projects/clockproof
$PY tools/cp-certificate.py results/rig/overnight-20261212/chain.bin \
   --registry-pub examples/registry.pub \
   --receipts results/rig/overnight-20261212/bundle.receipts \
   --statement results/rig/overnight-20261212/bundle.statement \
   --json | $PY -c 'import json,sys;f=json.load(sys.stdin);print(f["verdict"])'
# -> VERIFIED
```

Note: the rig was left running after this snapshot (chain continues past seq ~4731);
this certificate is a valid point-in-time attestation of the soak.
