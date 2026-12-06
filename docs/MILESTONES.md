# Milestones and exit tests

A milestone passes only on its measured exit test, logged in `results/`. Status as
of 2026-12-06.

| ID | What | Exit test (measured) | Status |
|---|---|---|---|
| M0 | Toolchain, repo, `hello` on the Pi | `scripts/build.sh && scripts/deploy.sh && ssh qnxpi.local cp/hello` | **Passed** ([`m0-hello.txt`](../results/m0-hello.txt)) |
| M1 | GPIO inputs at 3.3 V: Hall A, Hall B, Pico | `odo-sampler -v` shows A and B toggling on a hand-waved magnet; Pico 1,000 pulses → count 1,000 | Needs the sensors and Pico |
| M2 (gate) | 1,000,000 pulses at 1.25 kHz under full CPU load on cores 0-2 | Count = Pico N = analyzer count; `missed 0`; late-wake maximum recorded. Run 3 times, quote the worst | Needs the Pico (`tools/run-m2.sh` ready). Sampling loop measured under the same load: no samples lost, worst lateness < 25 µs ([`d1-sampler-timing.txt`](../results/d1-sampler-timing.txt)). The earlier "missed" figures were an accounting error, now fixed |
| M3 | Chain, signatures, checkpoints; verifier on the Mac | Clean run verifies; one flipped byte fails at the right seq; host tests pass | **Passed** on the host ([`host-tests.txt`](../results/host-tests.txt)); the Pi's chain verifies on the Mac ([`a2-anchor-pi.txt`](../results/a2-anchor-pi.txt)) |
| M4 | `/dev/odo` and TAMPER | A write is refused with the errno observed, a TAMPER record is present, the verifier lists it | **Passed**: errno 1 (EPERM), signed ([`d2-write-paths.txt`](../results/d2-write-paths.txt)) |
| M5 | Wheel rig and two-source blocker rule | Switch off → `BLOCKER_SUSPECT` within 2.5 s, 10/10 trials; no false alarm in 10 minutes of normal running | Rule passes in simulation (2.1 s); rig needed |
| M6 | IMU, classifier, both-feeds rule | Held-out accuracy reported; rule fires 10/10 with both lines cut and the motor on; no false alarm with the motor off | Rule passes in simulation; IMU and training data needed |
| M7 | Power pull | 10 pulls mid-spin: the chain verifies every time, a `POWERLOSS` appears each time, loss ≤ one checkpoint interval. Report the actual numbers | Needs the rig; filesystem settings logged ([`d4-mounts.txt`](../results/d4-mounts.txt)) |
| M8 | Presentation | README with the proof table filled from `results/`; the buyer's certificate generated from a real chain; the registry demo (`ROLLBACK` and `FORK`) run on the Pi and logged; dashboard; video; submission page | README, certificate, registry demo and dashboard done ([`m8-dashboard.txt`](../results/m8-dashboard.txt): live Pi, refused writes shown in red); video and submission page open |
| **M9** | Scaled feed | Pico drives A at k × B for k = 0.9, 0.8 and 0.6 at three speeds: `SCALED_FEED` within 3 s of onset in 10/10 runs per setting, metres not counted within one tick of the Pico's own count; no false alarm in 10 minutes with A = B. Report detection times and errors | Rule passes in simulation (2.2 s, exact). Pico ratio mode written (`pulsegen.ratio`, A = k × B per segment; exact counts and 80 ns alignment in a simulation of its PIO program, `tools/test_pulsegen.py`), not yet run on a Pico; training recordings needed |
| **M10** | Rollback caught by the registry | Image the card on the Mac; drive on and get anchored; write the image back and boot: the registry flags `ROLLBACK` at the first report; the restored car keeps writing past the anchor: `FORK`. Certificates for both. Report the seqs, km and time from boot to flag | Directory-restore version **passed** ([`a5-rollback.txt`](../results/a5-rollback.txt)); full card image and non-zero km still to run |
