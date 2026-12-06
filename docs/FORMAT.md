# Clockproof on-disk and export formats

**Current format: version 2.** The notary writes only version 2. The Mac tools
(`tools/cpchain.py`) still read and explain version 1 chains. A chain never
mixes versions.

All integers are little-endian. All sizes are bytes.

## Record (192 bytes)

A record is a 128-byte **body** followed by a 64-byte **signature**.

| Offset | Size | Field | Meaning |
|---:|---:|---|---|
| 0 | 4 | `magic` | `0x46525043` (the ASCII bytes `CPRF`) |
| 4 | 2 | `version` | `2` (or `1` for old chains) |
| 6 | 2 | `type` | Record type, see below |
| 8 | 8 | `seq` | 0 for GENESIS, then +1 for each record. No gaps |
| 16 | 8 | `boot_id` | Boot counter: 1 at GENESIS, +1 for each notary start after a reboot |
| 24 | 8 | `mono_ns` | `CLOCK_MONOTONIC` time when the record was made (resets each boot) |
| 32 | 8 | `ticks_a` | Sampler's raw count of source A (cluster feed) |
| 40 | 8 | `ticks_b` | Sampler's raw count of source B (ABS witness) |
| 48 | 8 | `dist_mm` | **Odometer**: total A distance in mm since GENESIS. Never decreases |
| 56 | 8 | `dist_b_mm` | Total B distance in mm since GENESIS (witness). Never decreases |
| 64 | 2 | `motion_q15` | P(moving) from the IMU classifier, Q15 (`32767` = 1.0); `-1` if no IMU |
| 66 | 2 | `flags` | Bit flags, see below |
| 68 | 4 | `aux` | Type-specific (see below) |
| 72 | 8 | `aux2` | Type-specific (see below) |
| 80 | 32 | `prev_hash` | `hash` of the previous record. **v2 GENESIS: the device's Ed25519 public key.** v1 GENESIS: zeros |
| 112 | 16 | `device_id` | **v2:** the device ID, identical in every record. v1: reserved, zero |
| 128 | 64 | `sig` | Ed25519 (RFC 8032, SHA-512) signature over bytes 0–127 |

**Hash:** `hash(record) = BLAKE2b-256(body)`, the 128-byte body only, unkeyed.
The signature covers the body, the body contains `prev_hash`, and so every
signature also commits to the whole history before it.

### Device identity (v2)

`device_id = BLAKE2b-128("CPDEV1:" || VIN)`, where the VIN (or any vehicle
identifier string) is configured on the device. The 16 bytes are the hash
output with digest length 16 (Python: `hashlib.blake2b(..., digest_size=16)`;
Monocypher: `crypto_blake2b_init(ctx, 16)`). Test vector:
`"CLOCKPROOF-DEMO-0001"` → `50919236885f866dc87b144f46db95ad`.

A v2 GENESIS names its own public key in `prev_hash`, so the first record
binds the device ID to the key. The registry enrolls that pair
(`tools/cp-registry.py enroll`).

### Types

| Value | Name | Since | `aux` | `aux2` |
|---:|---|---|---|---|
| 1 | `GENESIS` | v1 | 0 | `um_per_tick` (µm of travel per tick of A and B) |
| 2 | `CHECKPOINT` | v1 | 0 | 0 |
| 3 | `GAP` | v1 | reason (1 = sampler heartbeat stale, 2 = notary restart) | gap length in ns, if known |
| 4 | `RESUME` | v1 | reason of the GAP it closes | 0 |
| 5 | `POWERLOSS` | v1 | 0 | `seq` of the last record of the previous boot |
| 6 | `SHUTDOWN` | v1 | 0 | 0 |
| 7 | `TAMPER_ATTEMPT` | v1 | client pid | v2: `uid` (bits 0–31), write path (bits 32–47: 1 open-for-write, 2 write, 3 chmod, 4 unlink, 5 rename, 6 devctl), **errno returned to the client** (bits 48–63, QNX numbering). v1: uid and path only |
| 8 | `BLOCKER_SUSPECT` | v1 | source (1 = AB, 2 = IMU) | source 1: mm driven by B since A's last tick. Source 2: 0 (both feeds silent, distance not measurable) |
| 9 | `SENSOR_MISMATCH` | v1 | v2: A/B ratio in ppm of the window that opened the episode: A **ahead** of B beyond the model's band (extra pulses on A, or B failing). v1: mismatch in 0.1 % units | 0 |
| 10 | `CONFIG` | v1 | 0 | new `um_per_tick` |
| 11 | `BOOT` | v1 | 0 | `seq` of the previous SHUTDOWN |
| 12 | `BLOCKER_CLEAR` | v1 | source | source 1: mm B drove that A did not count, from A's last tick to the end of the episode. Source 2: 0 |
| 13 | `ANCHORED` | v2 | registry receive time, Unix seconds **as reported by the registry** | `seq` the registry acknowledged |
| 14 | `COUNTER_RESET` | v2 | channels that went backwards (bit 0 A, bit 1 B) | pid of the sampler now running. The odometer keeps its value; the notary counts on from the new, lower counters. Ticks in the one reading interval where the reset happened are not credited |
| 15 | `SCALED_FEED` | v2 | A/B ratio in ppm over the window | window = the consecutive low ratio windows that opened the episode. Bits 0–31: its length in mm of B. Bits 32–63: mm of it A did not count |
| 16 | `SCALED_FEED_CLEAR` | v2 | A/B ratio in ppm over the whole episode | mm driven (by B) and not counted by A during the episode. If A stops completely during an episode, the episode is closed there and a `BLOCKER_SUSPECT` opens, so no distance is counted twice |

`SENSOR_MISMATCH` keeps its v1 meaning for A counting **more** than B. A
counting **less** than B is `SCALED_FEED` (A still moving) or
`BLOCKER_SUSPECT` (A stopped). The rules that write these records are described
in `include/cp_notary.h`; the ratio thresholds come from `include/cp_ratio.h`.

### Flags
- bit 0 `FLAG_BLOCKER_ACTIVE`: a BLOCKER_SUSPECT episode is open.
- bit 1 `FLAG_NO_IMU`: the IMU was not available.
- bit 2 `FLAG_SCALED_ACTIVE` (v2): a SCALED_FEED episode is open.
- other bits must be zero.

## Chain rules (what the verifier checks)

1. Record 0 is `GENESIS`, with `seq 0` and `boot_id 1`.
   v2: its `prev_hash` is the public key the chain is checked against.
   v1: its `prev_hash` is all zeros.
2. For every record after it: `seq = prev.seq + 1`, and `prev_hash = hash(prev)`.
3. Every signature is valid for the one trusted public key.
4. Every record has the same `version`. v2: every record has the same, non-zero
   `device_id`. v1: bytes 112–127 are zero.
5. `dist_mm` and `dist_b_mm` never decrease.
6. `boot_id` never decreases, and increases by exactly 1 when it changes.
   The first record of a new boot is `BOOT` if the previous boot ended with
   `SHUTDOWN`, otherwise `POWERLOSS`, and its `aux2` is the previous record's `seq`.
   `BOOT` and `POWERLOSS` appear nowhere else.
7. Within one boot, `mono_ns` never decreases. `ticks_a` and `ticks_b` never
   decrease **except at a `COUNTER_RESET` record**, which is where the notary
   signs that the sampler's counters went backwards (v2).
8. `ANCHORED` (v2) names an earlier `seq`, and each `ANCHORED` names a higher
   `seq` than the one before it.
9. `magic`, `version`, the type (v1 types 1–12 only) and unknown flag bits are checked.

A failure is reported with the `seq` (index) of the first bad record.

**What the chain alone cannot show:** that it is the *latest* chain. A copy of
an older, valid chain (for example a restored card image) passes every rule
above. That is what the registry's anchors are for (see the README).

## Chain file on the Pi: `/data/cp/chain.log`

Records only, back to back, 192 bytes each. Appended, then `fsync`.

## Head files: `/data/cp/head.A`, `/data/cp/head.B` (64 bytes)

Written alternately (even head counter → A, odd → B), each followed by `fsync`.

| Offset | Size | Field |
|---:|---:|---|
| 0 | 4 | `magic` `0x44485043` (`CPHD`) |
| 4 | 2 | `version` `1` |
| 6 | 2 | reserved, zero |
| 8 | 8 | `seq` of the last record in the chain |
| 16 | 32 | `hash` of that record |
| 48 | 8 | `counter`: increments on each head write |
| 56 | 4 | reserved, zero |
| 60 | 4 | `crc32` (IEEE, as zlib) of bytes 0–59 |

**On boot:** take the valid head with the highest `counter`. If the chain file
holds a record at `seq` whose hash matches, any whole records after it are kept
if they still chain and verify (they were written but the head wasn't), and a
partial or non-conforming trailing record is truncated. A chain whose GENESIS
is version 1 is never extended (`CP_ERR_VERSION`). Then append `BOOT` or `POWERLOSS`.

## Export (`/dev/odo/chain`, `chain.bin`)

| Offset | Size | Field |
|---:|---:|---|
| 0 | 8 | ASCII `CLKPRF01` |
| 8 | 32 | Ed25519 public key |
| 40 | 192 × N | records, from GENESIS |

The embedded key is for convenience only. The verifier trusts the public key
given on its command line (or, for v2 without one, the key GENESIS names, and
says so), and reports a mismatch with the embedded one.
