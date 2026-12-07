# First hour with the hardware — ordered runbook

Goal of the first hour: get from a box of parts to a **known-good board with the stack
running and the sensors proven**, then bank the quick wins. Do the phases in order — each
depends on the one before. Deeper per-milestone detail lives in the other `docs/local/`
runbooks and `docs/MILESTONES.md`; this file is just the sequence.

Commands verified 2026-12-07. Default Pi host: `qnxuser@qnxpi.local`.

---

## Phase 0 — Reflash the spare card FIRST (~10 min, Mac)
The quick-start image wedges `io-usb-otg` after hard power pulls; a fresh flash is the fix,
and every later phase needs a board that doesn't wedge. Do this before anything else.

- [ ] Follow `docs/local/reflash-spare-card.md` end to end.
- [ ] **Flash the SPARE card, never the real Lexar.** Confirm the target `/dev/rdiskN`
      against `diskutil list` before `dd`. (The runbook has the exact image + sha.)
- [ ] Boot the Pi on the freshly flashed spare card.

## Phase 1 — Liveness (~10 min)
- [ ] `ssh -o MACs=hmac-sha2-256 qnxuser@qnxpi.local uname -a`  → board answers.
- [ ] `scripts/deploy.sh qnxuser@qnxpi.local`  → stack binaries land in `~/cp`.
- [ ] On the Pi: `cd cp && ./cp-run.sh start`  → odo-notary / odo-sampler / odo-uplink up,
      `/dev/odo` exists (`ls -l /dev/odo`).
- [ ] Let it anchor a few records, then verify the chain **on the Mac** (the independent
      verifier must agree byte-for-byte). This re-confirms M0/M3 on real hardware.
- [ ] `git` nothing — logs/results get committed later per their milestone.

## Phase 2 — M1 sensor bring-up (~15 min) — the gate for trusting everything else
Nothing downstream is believable until the inputs are proven, so do M1 before M2/M5/M9.
- [ ] Hall A/B at 3.3 V — wave a magnet:  `tools/cp-rig.py m1 magnet`
      → A and B toggle. (Confirms wiring + levels before any counting test.)
- [ ] Pico count:  `tools/cp-rig.py m1 pico`
      → 1,000 pulses ⇒ count 1,000; ratio-mode check 3,600 on A / 4,000 on B, exactly.
- [ ] If counts are off: stop and fix wiring/levels now — do NOT proceed to M2.

## Phase 3 — kick off M2, the gate (~5 min to start, runs longer)
- [ ] `tools/run-m2.sh`  → 1,000,000 pulses at 1.25 kHz under full load on cores 0–2.
      Count = Pico N = analyzer count, `missed 0`; record worst late-wake. Run ×3, quote
      the worst. This can run while you wire up the next sensor.

---

## After the first hour — remaining milestones, suggested order
Each has a one-command driver or a runbook; pick by what's wired and how disruptive it is.

1. **M9 scaled feed** — `tools/cp-rig.py m9` (Pico ratio mode; reuses the Pico from M1).
2. **M5 wheel rig** — `tools/cp-rig.py m5` (two-source blocker; 10/10 flips + 10-min quiet).
3. **M6 IMU** — wire the MPU-6050, record rigs, train, then the 10/10 runs. Longest pole;
      start the recordings early so training isn't on the critical path.
4. **M7 power pulls** — `tools/cp-rig.py m7` (10 hard pulls mid-spin). Disruptive (it power-
      cycles the board); do it when you won't mind the reboots. **If it wedges io-usb-otg,
      reflash the spare card again (Phase 0) — expected, not a failure.**
5. **M10 card image** — real card swap per `docs/local/m10-card-image.md`; the logic is
      already proven by `tools/dryrun-m10.py` over TCP, so this is the physical confirmation.
6. **D6 typed image** — `scripts/build-typed-image.sh` (firmware + stack pre-staged). Lowest
      priority; it's belt-and-braces, the untyped stack already stands.

## If the board wedges at any point
`io-usb-otg` wedge after a hard power pull is the known failure. Recovery = reflash the
spare card (Phase 0). Keep the real Lexar card untouched as the reference.
