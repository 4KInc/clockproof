# Clockproof

**The EU has provisionally agreed that connected cars would have to report their
mileage. The registry trusts the car. Can you trust the car?**

The EU roadworthiness package was provisionally agreed on 2 December 2026 and is
still to be formally adopted. Under it, manufacturers of connected vehicles would
transmit mileage readings to national registers "at regular intervals", and a buyer
would be able to request a car's mileage history. A register only stores what the
car tells it. If the odometer was rolled back, blocked or scaled before it reported,
the register holds a clean-looking lie. A [2018 European Parliament study](https://www.europarl.europa.eu/RegData/etudes/STUD/2018/615637/EPRS_STU(2018)615637_EN.pdf)
put the cost of odometer fraud in the EU's cross-border used-car trade at around
**€8.77 billion** in its most-probable scenario.

Clockproof is a tamper-evident odometer on QNX 8.0, demonstrated on a Raspberry Pi 5.
It counts wheel ticks from two independent sensors on a hard real-time schedule,
signs every reading into a hash chain, refuses and signs every attempt to write to
it, and reports to a registry that refuses any history older than one it has
already seen.

![The Clockproof rig: a TT-motor wheel driven on a Raspberry Pi 5, read by two independent Hall sensors](docs/media/hero-wheel.gif)

*The rig: a TT-motor wheel on a Pi 5 running QNX 8.0, read by two independent Hall sensors and an MPU-6050 IMU.*

**▶ Watch the 3-minute demo: [youtu.be/nw3Np6ECTb0](https://youtu.be/nw3Np6ECTb0)**

## See it run

The attacks and detections, reproduced on camera on the real Pi 5 and wheel. The
primary evidence is the original runs in [Proof](#proof); these are the same
events filmed live, each linked to its own logged run.

**Card-image rollback → fork → restore** ([`step5-video`](results/rig/step5-video-20261214-104908/)):

The physical attack is a 30-second card swap: pull the device's SD card, write an older image onto it, slot it back.

| ![card swap](docs/media/card-swap.gif) | ![rollback](docs/media/step5-rollback.gif) |
|:--:|:--:|
| **The attack, in hand** — pull the real card and restore an older image of the same device. Then the car reports, and the registry reacts: | **`ROLLBACK`** — every upload refused, head seq 5389 behind the anchored seq 5786. |
| ![fork](docs/media/step5-fork.gif) | ![verified](docs/media/step5-verified.gif) |
| **`FORK`** — drive the restored card past the anchor (a real wheel turn, caught on the second witness): the forked chain verifies internally (`CHAIN OK`, 5,795 records) yet the registry rejects it, seq 5787 not chaining from 5786. | **`VERIFIED`** — restore the genuine card: clean resume, certificate `VERIFIED` at 275.842 km, 5,792 records, the attack still carried in the signed incident history. |

**Detection on the real wheel** — the attack on the rig (left), then the signed verdict on screen (right):

| ![cutting a Hall feed with the blocker switch](docs/media/switch-flip.gif) | ![M5 BLOCKER_SUSPECT verdict](docs/media/m5-blocker.gif) |
|:--:|:--:|
| **The attack** — flip the SPST blocker switch to cut Hall feed A while the wheel spins. | **M5** — the second feed keeps counting: `BLOCKER_SUSPECT` 3/3, latency 2.23-2.31 s, no false alarm in the baseline leg. [`report`](results/rig/m5-20261214-145553/report.txt) |
| ![pulling the USB-C power mid-spin](docs/media/power-yank.gif) | ![M7 POWERLOSS verdict](docs/media/m7-powerloss.gif) |
| **The attack** — yank the USB-C power mid-spin. | **M7** — the chain verifies, one `POWERLOSS` per pull, 3/3, metres lost 0.60-1.70 m. [`report`](results/rig/m7-20261214-155038/report.txt) |

**Cut *both* feeds** and the onboard motion sensor still catches it:

| ![cutting both Hall feeds](docs/media/m6-bothfeeds.gif) |
|:--:|
| **M6** — cut *both* Hall feeds: the MPU-6050 motion rule still feels the wheel and signs `BLOCKER_SUSPECT{2}`. Proven on the signed chain — **5 fires** (both feeds silent, motor felt), no fire on single-feed cuts; this clip is the rig b-roll, not that run. [`report`](results/rig/m6-20261210-fires/report.txt) |

## How it works: three parties

```mermaid
flowchart LR
    subgraph CAR["CAR · QNX 8.0 · Raspberry Pi 5"]
        direction TB
        S["odo-sampler<br/>counts ticks A and B"]
        N["odo-notary<br/>signs every reading (Ed25519, hash chain)<br/>refuses writes and signs each refusal"]
        U["odo-uplink<br/>sends new records every interval"]
        S --> N --> U
    end

    subgraph REG["REGISTRY"]
        direction TB
        R["checks every signature, link and rule<br/>anchors the latest record<br/>flags ROLLBACK · FORK · UNKNOWN_KEY"]
        RC["signs a RECEIPT<br/>(Ed25519, registry key)"]
        R --> RC
    end

    subgraph BUY["BUYER"]
        B["gets the chain export and a certificate:<br/>VERIFIED · ROLLBACK · FORK · UNKNOWN KEY · TAMPERED<br/>with what was and wasn't checked"]
    end

    U -->|new records| R
    RC -->|receipt stored in the chain's receipts file,<br/>car signs ANCHORED committing to it| N
    N -.->|chain export + independent verify| B

    style CAR fill:#e8f8f8,stroke:#38c7c7,color:#0b2b2b
    style REG fill:#fff6e3,stroke:#e8b946,color:#3a2e07
    style BUY fill:#eef1f5,stroke:#9aa6b2,color:#1d2630
```

1. **The car signs.** Every record (checkpoint, boot, power loss, blocker, tamper
   attempt...) is 192 bytes, signed with the device key and linked to the one
   before it by its BLAKE2b hash. See [`docs/FORMAT.md`](docs/FORMAT.md).
2. **The registry anchors and signs a receipt.** It enrolls the car's key once, then
   accepts only histories that continue from the last record it anchored. An older
   copy is `ROLLBACK`; a different continuation is `FORK`. For each anchor it signs
   a receipt (device, `seq`, head hash, distances, receive time) with its own
   Ed25519 key. The notary checks that receipt against the registry key pinned on
   the car, keeps it in a sidecar, and signs an `ANCHORED` record carrying a
   commitment to it, so the anchor is in the chain and cannot be fabricated by the
   car alone. A buyer checks the receipts against the registry's public key
   (`--registry-pub`) and can add a fresh signed head statement (`--statement`).
   The key pinned in this repo, `examples/registry.pub`, has fingerprint
   `e78a:1a27:608c:3761:2214:3ff2:1f75:704d`. See
   [`docs/ANCHORING.md`](docs/ANCHORING.md).
3. **The buyer verifies.** `tools/cp-certificate.py` turns the export and the
   registry's state into a one-page certificate. `tools/cp-verify.py` repeats every
   signature and link check with an independent implementation (PyNaCl), so the
   buyer need not trust the car's code.
   Optionally, `tools/cp-explain.py` adds a short explanation in the buyer's
   language, written by a small open-weight model run locally and offline, checked
   number by number against the verifier's facts, with a fixed template as the
   fallback. It never decides the verdict. See [`docs/EXPLAIN.md`](docs/EXPLAIN.md).

## Proof

Every figure below comes from a run logged in [`results/`](results/). Anything not
yet measured says so.

| Claim | Measured result | Evidence |
|---|---|---|
| Runs on QNX 8.0 on the Pi 5 | QNX 8.0.0, 4 × Cortex-A76, `CLOCK_MONOTONIC` resolution 1 ms | [`m0-hello.txt`](results/m0-hello.txt) |
| Writes to the odometer are refused | `open` for write, `write`, `chmod`, `unlink` on `/dev/odo/*` as an ordinary user (uid 1000) and as the uplink user (uid 2102): errno 1 (EPERM), each signed as `TAMPER_ATTEMPT` | [`d2-write-paths.txt`](results/d2-write-paths.txt) |
| The key and chain files are out of reach | reading the key, listing or writing `/data/cp` as those users: errno 13 (EACCES) | [`d2-write-paths.txt`](results/d2-write-paths.txt) |
| The notary runs with least privilege | uid 2101, 91 process abilities denied and locked | [`d2-write-paths.txt`](results/d2-write-paths.txt) |
| No Clockproof process runs as root | the sampler maps the GPIO registers and sets up its timer as root, then switches to uid 2103 and denies and locks 91 abilities; re-mapping the registers, `setuid(0)` and raising its priority then fail with errno 1 (EPERM); sampling carries on at 10 kHz | [`d1-sampler-drop.txt`](results/d1-sampler-drop.txt) |
| The registry anchors the live chain | uploads anchored at seq 4, 10 and 22; the car signed `ANCHORED` for each; the Pi's chain verifies on the Mac | [`a2-anchor-pi.txt`](results/a2-anchor-pi.txt) |
| A restored older copy is caught | anchor at seq 104; restored copy reported seq 83: `ROLLBACK`; it wrote on to seq 105: `FORK`. Both certificates say so | [`a5-rollback.txt`](results/a5-rollback.txt), [`rollback`](results/a5-certificate-rollback.html), [`fork`](results/a5-certificate-fork.html) |
| Detection rules (simulated wheel, host) | blocker: suspect 2.1 s after A stopped, 80,400 mm not counted vs 80,450 mm truth. Scaled feed 9/10, 8/10, 6/10: detected 2.2 s after onset, metres not counted equal to truth | [`host-tests.txt`](results/host-tests.txt) |
| 1,000,000 pulses under full CPU load (M2) | 3 runs on the Pico at 1.25 kHz with full load on cores 0-2: each A = B = Pico N = 1,000,000, `missed 0`; worst-case late-wake 67 µs, gap 166 µs, p99 lateness < 3 µs | [`m2.log`](results/m2.log) |
| The sampler keeps time under full load | 60 s per run, full load on cores 0-2, no samples lost. Busy-polling (the default): worst lateness < 25 µs, worst gap between samples < 123 µs. The high-resolution timer it replaced: < 316 µs late, gaps < 399 µs, which in simulation loses ticks at the M2 rate. Later, with the notary's IMU thread added (no sensor wired), five 30 s runs at 1 MiB per core: worst 8 to 47 µs, p99.9 < 6 µs, 0 lost; whether the thread causes the rare outliers is not settled | [`d1-sampler-timing.txt`](results/d1-sampler-timing.txt), [`m6-imu-prep.txt`](results/m6-imu-prep.txt) |
| Core 3 belongs to the sampler | Kernel trace (`tracelogger`), 10 s with the full stack running and full load on cores 0-2: the sampler held core 3 for 99.999 % of the time; 4 displacements, 55.4 µs in total, the longest 37.9 µs, all from the trace starting and stopping and one clock interrupt; 1 interrupt delivered to core 3 | [`d5-trace.txt`](results/d5-trace.txt) |
| Blocker switch on the real wheel (M5) | TT-motor wheel, two KY-003 Hall sensors on GPIO 5/6, an SPST toggle in A's line: switch off → `BLOCKER_SUSPECT` in 10/10 trials, latency 2.15-2.30 s; no false alarm in a 10-minute normal leg (A = B = 2,494 ticks) | [`m5`](results/rig/m5-20261209-195257/report.txt) |
| Both feeds cut, IMU rule (M6) | MPU-6050 wired (I2C1, 0x68); model trained on 12 rig recordings (6 motor, 2 still, 2 tapped, 2 carried): **held-out accuracy 0.957** at P≥0.9, 1 of 174 still windows called moving. Live P(moving) ~0 at rest, a solid 1.000 with the motor running. **Both-feeds `{2}` detection confirmed on hardware**: the signed chain (4,002 records, verifies on the Mac) holds **5 `BLOCKER_SUSPECT{2}`** fires (both feeds cut, motor felt, alarm ~5 s after both go silent), and it correctly did not fire on single-feed cuts. The formal 10/10 consecutive run and the motor-off no-false-alarm leg are still to run (blocked by mount fragility, not the logic) | [`m6-20261210-fires`](results/rig/m6-20261210-fires/report.txt) |
| Power pull mid-spin (M7) | 10 hard USB-C power pulls mid-spin: each time the chain verifies, exactly one `POWERLOSS` whose durable seq equals the last reported record, metres lost 0.25-1.95 m, all under one checkpoint interval. **10/10** | [`m7`](results/rig/m7-20261209-232958/report.txt) |
| Scaled feed on the real rig (M9) | Pico drives A at k × B for k = 0.9/0.8/0.6 at three speeds: `SCALED_FEED` within 3 s in 10/10 per setting (latency 0.11-1.26 s), metres not counted within one tick (±0 mm); no false alarm in a 10-minute A = B leg | [`m9`](results/rig/m9-20261208-233001/report.txt) |
| Explanation grounded in the facts (Part F) | 6 runs on Pi and demo chains in 6 languages: 4 model texts passed the checker, 2 were rejected (a true number cited to the wrong record; numbers spelled out) and replaced by the template; 3.8-5.7 s each on an M1 Max | [`f-explain.txt`](results/f-explain.txt) |
| Full card-image restore (M10) | **done on the real card at 275.842 km** (Pi 5, device `4f3a514f…`), every `dd` guarded by [`tools/card-guard.sh`](tools/card-guard.sh). Image card B (head seq 5422), restore the older image A (head 5386) → `ROLLBACK`; drive A past the registry's anchor (a real wheel turn, caught on the second witness) → `FORK` — the forked chain verifies internally (`CHAIN OK`, 5,435 records) yet the registry rejects it as not chaining from the anchor; restore B → clean resume, certificate `VERIFIED`. One staged rollback and one staged fork produced **74 `ROLLBACK` and 20 `FORK` refused uploads**, because the uplink retries every 10 s — the head statement counts refused uploads, not attacks. No `ANCHORED` signed and no receipt issued for any refused upload. Left parked and uplinking overnight after the resume, the restored card B exported a bundle of **686 anchors, all `VERIFIED`** against the pinned registry key, odometer held at 275.842 km, the 74/20 incident counts still carried in the signed head statement | [`step5`](results/rig/step5-rollback-fork-20261213-115918/), [`soak`](results/rig/soak-at-rest-20261214/) |

The security and anchoring runs above had no sensors connected, so their records
read 0.000 km and the rollback was caught by record number; the rig milestones
(M5, M7, M9 and the M6 IMU) use the real TT-motor wheel with the Hall sensors and
the MPU-6050. Milestones and exit tests: [`docs/MILESTONES.md`](docs/MILESTONES.md).

## Threat model

| Attack | Defence | What it covers | What it does not |
|---|---|---|---|
| **Rollback by diagnostic write** (a tool writes a lower value) | `/dev/odo` is a QNX resource manager that refuses every write path and signs each refusal with the caller's pid, uid, path and errno | Any process using the odometer interface, root included | `rename` is refused by the path manager (EXDEV) before it reaches the notary, so it is not signed. Refusals are rate-limited to 5 signed records per second; the rest are counted in `/dev/odo/status`, not signed |
| **Mileage blocker** (cluster feed A stopped) | A second, independent feed B (the ABS witness) keeps counting. A silent for 2 s while B shows motion signs `BLOCKER_SUSPECT`; when it ends, `BLOCKER_CLEAR` records the metres driven but not counted | Interrupting one feed | Cutting both feeds (see below). Distance is never added from B: the odometer stays what A counted, and the gap is reported |
| **Scaled feed** (a module divides A's pulses) | A/B ratio over windows of B distance against a speed-banded tolerance; `SCALED_FEED` / `SCALED_FEED_CLEAR` record the ratio and metres not counted | Scaling outside the tolerance band | Scaling inside it. The band is a fixed 0.95-1.05 until a model is trained on rig data (M9) |
| **Both feeds cut** | An IMU motion classifier: P(moving) ≥ 0.9 with both feeds silent for 5 s signs `BLOCKER_SUSPECT` | Cutting both wires while the car is driven | The distance (unmeasurable, and the certificate says so). The IMU senses vibration, not steady motion |
| **Offline chain edit** | Ed25519 signature on every record and a hash link to the previous one | Changing, removing, inserting or reordering any record; the verifier names the first bad seq | Nothing more: it does not show the copy is the latest (next row) |
| **Card-image restore** (copy the card, drive, put the copy back) | The registry anchors the latest record it has seen and refuses anything behind it (`ROLLBACK`) or diverging from it (`FORK`) | Any restore that the car later reports | A restore between two reports is invisible until the next report. A car that never reports again is only `STALE`. The Pi 5 has no hardware monotonic counter to catch it offline. The uplink retries every 10 s, so one refused state logs many refused uploads. Backoff after a refusal is planned |
| **A fabricated `ANCHORED` record** (the car claims an anchor the registry never gave) | Each `ANCHORED` commits to a registry-signed receipt; the verifier needs the receipt in the sidecar, valid under the pinned registry key and matching the chain's record. The notary signs `RECEIPT_REJECTED` for any receipt it refuses | An invented, swapped or altered anchor; one with no receipt after receipts began is flagged | An anchor made before receipts existed is only `unsigned`. A buyer who does not pin the right registry key checks nothing |
| **Replaying an old head statement** (show a stale "all clear") | The statement is signed with an issue time; `--max-age` (default 24 h) downgrades an otherwise-`OK` older statement to `STALE STATEMENT`, and a future-dated one to `CLOCK SKEW` (`--future-tolerance`, default 5 min). A stale statement that shows `ROLLBACK` or `FORK` still reports that | A statement older than the window | Anything inside the window: fetch a fresh statement at the time of sale |
| **Re-enrolling the car under a new key** (wipe the registry's history by enrolling anew) | The registry refuses a different key for an enrolled device (`UNKNOWN_KEY`) and logs it; the head statement carries `rollback_count`, `fork_count` and the latest incident time, which includes refused re-enrollments. An operator's `--replace` is logged | A re-enrollment attempt leaves a trace the buyer can read | A registry operator who replaces the key and its log. Trust on first enroll stays |
| **Sampler or notary disturbed** | Sampler heartbeat; a stale heartbeat or a restart is signed as `GAP`/`RESUME`; counters going backwards as `COUNTER_RESET`; a boot without shutdown as `POWERLOSS` | The history shows every interruption | Distance driven while nothing was counting |
| **Key theft** | Out of scope on a Pi. Production keeps the key in an HSM, SHE or TPM. Here it is a file readable only by `cpnotary` | Ordinary users (EACCES above) | Root, or anyone with the card in a reader. With the key, readings after the last anchor can be forged; the anchored history cannot |
| **Swapping the wheel, both sensors or the calibration** | Calibration changes are signed (`CONFIG`) | Changes made through the notary | Physical swaps: the chain proves what was counted, not what the wheel did |

More detail on anchoring and its limits: [`docs/ANCHORING.md`](docs/ANCHORING.md).

## Privacy

The chain stores distance and boot events, not location. Each record holds tick
counts, distance in millimetres for both feeds, a monotonic timestamp, the boot
number, flags and the event fields (for a refused write: pid, uid, path and errno
on the device). There is no GNSS position, wall-clock time of day or driver data.
The device ID is a hash of the VIN; the registry's enrollment table maps one to the
other. A registry can also enrol a device by that hash alone (`enroll --vin-hash`),
without the VIN in hand — useful when a device's chain outlives the record of its
VIN. The notary has the symmetric escape hatch on the device: `odo-notary -D
<device_id_hex>` resumes an existing chain by its device ID (never creates one),
signing a `CONFIG` record "resumed by device id (VIN not presented)" into the chain.
Enrollment is the trusted install step either way; using the hash skips only the
check that the device ID is the hash of a particular car's VIN. The signed head
statement records which the registry used (`enroll_method`), the chain's `CONFIG`
records which the device used, and the certificate says "VIN not presented" for
either. The registry's receive time appears in `ANCHORED` records.

## Honest framing

- This is a demonstrator, not a certified ECU. It has not been through ISO 26262,
  ISO/SAE 21434 or type approval.
- The signing key is a file on the SD card, protected by QNX permissions only. A
  production unit would keep it in a secure element.
- No QNX security policy (secpol) is in force. Pushed at run time onto the unchanged
  image, a policy did confine the sampler to the RP1 GPIO registers, but it also kept
  the notary from attaching `/dev/odo`, and typed processes could not open sockets
  ([`d6-secpol.txt`](results/d6-secpol.txt)). A usable policy types every process from
  the boot image; that is the next step.
- Wheel ticks come from Hall sensors on a model wheel (and, for repeatable tests, a
  Raspberry Pi Pico pulse generator), not a car's ABS ring.
- A real car would add GNSS distance as a third, independent witness.
- The IMU senses vibration, not steady motion: it can tell the car is being driven,
  not how far.
- The registry is a stand-in written for this project, on a laptop, with trust on
  first enroll. A real register's enrollment and transport security are its own. The registry's
  signing key is a file on that laptop; the car pins only its public half.

## Architecture and QNX features

| Component | Runs as | What it does | QNX features |
|---|---|---|---|
| `odo-sampler` ([`src/odo_sampler.c`](src/odo_sampler.c)) | starts as root for setup, then `cpsampler` (2103), core 3, `SCHED_FIFO` 60 | Busy-polls GPIO 5 (A) and 6 (B) every 100 µs on its dedicated core, debounces, publishes counts to shared memory under a seqlock; never waits on another process | CPU affinity (runmask), `SCHED_FIFO`, `mlockall`, high-resolution timer as an option (`-m timer`), `mmap_device_memory` of the RP1 registers, POSIX shared memory, `procmgr_ability` deny-and-lock after setup |
| `odo-notary` ([`src/odo_notary.c`](src/odo_notary.c), [`src/cp_notary.c`](src/cp_notary.c)) | `cpnotary` (2101), supplementary group `i2c` only | Applies the rules every 100 ms, signs records, serves `/dev/odo/{km,status,chain}`, refuses and signs writes. A lower-priority thread reads the MPU-6050's FIFO and classifies 1 s windows; the rule thread only reads its last verdict and treats one older than 2.5 s as no IMU | Resource manager (`resmgr_attach`, iofunc handlers), `procmgr_ability` deny-and-lock, `devctl` with caller credentials, absolute `clock_nanosleep` |
| `odo-uplink` ([`src/odo_uplink.c`](src/odo_uplink.c)) | `cpuplink` (2102) | Sends new records to the registry; asks the notary to sign `ANCHORED` | Reads only `/dev/odo/chain`; the only caller the notary accepts `DCMD_ODO_ANCHOR` from |
| `cp-registry.py`, `cp-certificate.py`, `cp-verify.py`, `cp-dash.py` ([`tools/`](tools/)) | Mac | Registry, buyer's certificate, independent verifier, live dashboard (reads `/dev/odo/status` over ssh; green, amber for blocker or scaled feed, red once a refused write is signed) | |

Busy-polling makes core 3 the sampler's alone, at a price: a thread of lower priority
that pins itself to core 3 never runs. `tracelogger` does exactly that (one buffer
thread per CPU) and hung until it ran above the sampler's priority; higher-priority
threads can still land on core 3: the Pi image's display driver (`drm-rpi5`, priority
140) displaced the sampler for up to 62 µs ([`d5-trace.txt`](results/d5-trace.txt)).
[`scripts/target/cp-pin-display.sh`](scripts/target/cp-pin-display.sh) now starts the
display stack on core 1 only; in two traces afterwards no display thread ran on core 3
([`d5-display-pinned.txt`](results/d5-display-pinned.txt)). This image accepts only
one core or all four as a run mask, and drivers' interrupt threads keep their own
masks. A production image would define a cluster for cores 0-2 and start everything
but the sampler there.

Each record is appended to `/data/cp` and `fsync`ed. `/data` is a QNX6 Power-Safe filesystem; the SD
block driver runs with `commit=low` ([`d4-mounts.txt`](results/d4-mounts.txt)). Whether every
acknowledged record survives a power pull at that setting is what M7 measures.

## Build and run

Verify a chain yourself, no hardware (Python 3 with PyNaCl): a small signed example
chain is in [`examples/`](examples/). `tools/cp-verify.py examples/chain.bin
examples/chain.pub` checks every link and signature and prints the timeline; add
`--tamper-demo` to see a flipped byte caught. See [`examples/README.md`](examples/README.md).

Host tests (macOS or Linux, Python 3 with PyNaCl in `.venv`):

```sh
make host-test
```

QNX build: needs QNX SDP 8.0 in a Docker image `qnx800:latest` (licence required),
then:

```sh
scripts/build.sh                     # qcc for aarch64le, inside Docker
scripts/deploy.sh                    # copies the binaries to the Pi (qnxpi.local)
ssh qnxpi.local sudo sh cp/cp-setup.sh            # users cpnotary/cpuplink, /data/cp
tools/cp-registry.py --db reg.sqlite serve        # registry on the Mac, port 47210
ssh qnxpi.local sudo sh cp/cp-run.sh start <mac-ip> <VIN>
ssh qnxpi.local cat /dev/odo/chain > chain.bin
tools/cp-registry.py --db reg.sqlite enroll chain.bin --vin <VIN>
tools/cp-certificate.py chain.bin --db reg.sqlite -o certificate.html
tools/cp-dash.py                                  # live status of the car in the terminal
```

Wiring: Hall A (cluster feed, through the blocker switch) on GPIO 5 (header pin
29), Hall B (witness) on GPIO 6 (pin 31), scope marker on GPIO 26 (pin 37), MPU-6050
on I2C1 (SDA pin 3, SCL pin 5, AD0 to GND for address 0x68), all 3.3 V.

IMU motion model (M6): record on the Pi with `odo-imu record -s 120 -o motor-1.csv`
(motor at several speeds; motor off, desk tapped, rig carried for the still class;
`odo-imu probe` first), then on the Mac `make build/host/imu-features` and
`tools/train_motion.py --moving motor-*.csv --still off-*.csv tap-*.csv carry-*.csv`.
It reports accuracy holding out one whole recording at a time and writes
`include/cp_motion_model_gen.h`; rebuild and deploy. Without that file the notary
reports P(moving) as n/a and the both-feeds rule cannot fire. Pico pulse generator: [`pico/README.md`](pico/README.md).

Rig tests, one command each, prompting for the hands-on steps and writing evidence and a
PASS/FAIL report to `results/rig/`: `tools/cp-rig.py m1 magnet|pico` (inputs),
`tools/cp-rig.py m5` (blocker switch: latency per flip, then 10 minutes without a false
alarm), `tools/cp-rig.py m7` (power pulls), and `tools/run-m2.sh` (the counting gate).

Demos: `tools/demo-rollback.sh` (restore, `ROLLBACK`, `FORK`), `cp-verify.py
--tamper-demo` (one flipped byte), `scripts/target/cp-attack.py` (every write path).

## Repository

| Path | Contents |
|---|---|
| `src/`, `include/` | QNX programs and the shared C core (record, chain, notary rules, ratio model) |
| `host/` | C tests: tick simulation, chain, notary with a simulated two-sensor wheel, IMU features; `imu-features` (training features from the car's own code) |
| `tools/` | Python: shared chain rules (`cpchain.py`), verifier, registry, certificate, explainer, dashboard, tests |
| `scripts/` | Build, deploy and on-target scripts |
| `pico/` | Pulse generator for the counting tests |
| `docs/` | Record format, anchoring, milestones |
| `results/` | Logged runs; the only source of figures in this README |
| `third_party/monocypher` | Monocypher 4.0.2 (Ed25519, BLAKE2b) |
