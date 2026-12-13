# Step 4 Part A — power-pull in the fsync→ANCHORED gap (real chain)

**Date:** 2026-12-13
**Device ID (resume-by-hash):** `4f3a514f0cd16d1997fefb5d037f471a`
**Pinned registry key:** `examples/registry.pub` (fingerprint e78a:1a27:…:704d)

## What this tests

The fault binary `odo-notary-faultpull`, armed with `CP_FAULT_PULL=1`, fsyncs the
anchor sidecar and then deliberately holds **without** writing the in-chain `ANCHORED`
record ("PULL NOW, holding 30 s"). Power was pulled inside that window, so the crash
lands in the exact fsync→ANCHORED gap. The question: does an unclean power loss there
corrupt the chain or get papered over, or is it recorded honestly?

## Observed

- Armed fault notary ran as `/data/opt/clockproof/odo-notary-faultpull`; production
  `/data/opt/clockproof/odo-notary` left on disk untouched (`52105fa2…`) the whole time.
- Power pulled at the "PULL NOW" window (last durable record: seq 5330 ANCHORED).
- First boot, BEFORE starting anything: clock read 2026; production `odo-notary` still
  `52105fa2…`; nothing auto-started.
- Production resume recorded `seq 5331 POWERLOSS "previous boot ended without SHUTDOWN
  (last seq 5330)"`, then CONFIG + a fresh ANCHORED. No dangling/half-written ANCHORED.

## Verification

- `cp-verify` over `chain.bin`: **CHAIN OK, 5334 records, every link and signature verified**.
- COUNTER_RESET records: **0**. POWERLOSS records: 18 (lifetime; this crash added one).
- Certificate over `chain-after.bin` + registry bundle with the pinned key:
  **verdict `VERIFIED`**; 1022 anchors = 511 `VERIFIED` + 511 `orphan receipt (harmless)`,
  zero disallowed verdicts. The receipt for the pulled (never-written-in-chain) anchor is
  one of the harmless orphans — a normal consequence of sidecar/receipt ordering.

**PASS** = chain verifies, 0 COUNTER_RESET, no dangling ANCHORED, POWERLOSS recorded,
cert VERIFIED, pulled receipt orphan-harmless. All met.

## Operational note (runbook)

The Pi's `~/cp/cp-run.sh` was a stale copy (pre-Step-4) that lacked `NOTARY_BIN` /
`CP_FAULT_PULL` support and did not stage `odo-notary-faultpull` into the BIN dir, so the
first arm attempts silently fell back to the production notary. Fix: push the current
`scripts/target/cp-run.sh` to `~/cp/cp-run.sh` before arming (sha `95a68c8d…`). Verified by
reading the running notary's exec path (`pidin -f a_n`, as root) = `odo-notary-faultpull`
before pulling. Also note: this build fires `CP_FAULT_PULL` on the first anchor at startup
(not on a manual `odo-ctl checkpoint`), so the 30 s window opens as soon as the armed
notary comes up — have your hand on the plug before launching.

## Files

- `chain.bin` — chain as pulled on first production boot (pre-checkpoint)
- `chain-after.bin` — chain after one more anchor (certified)
- `device.receipts` — device-side receipts snapshot
- `bundle.receipts`, `bundle.statement` — registry export for this device
- `cert.json` — machine-readable certificate (verdict VERIFIED)
- `verify.txt` — full cp-verify output
- `boot-times.txt`, `prod-notary-sha-postboot.txt`, `postboot-procs.txt`, `pull-event.txt`
- `SHA256SUMS`
