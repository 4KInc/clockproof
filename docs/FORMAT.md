# Clockproof on-disk and export formats (version 1)

All integers are little-endian. All sizes are bytes.

## Record (192 bytes)

A record is a 128-byte **body** followed by a 64-byte **signature**.

| Offset | Size | Field | Meaning |
|---:|---:|---|---|
| 0 | 4 | `magic` | `0x46525043` (the ASCII bytes `CPRF`) |
| 4 | 2 | `version` | `1` |
| 6 | 2 | `type` | Record type, see below |
| 8 | 8 | `seq` | 0 for GENESIS, then +1 for each record. No gaps |
| 16 | 8 | `boot_id` | Boot counter: 1 at GENESIS, +1 for each notary start after a reboot |
| 24 | 8 | `mono_ns` | `CLOCK_MONOTONIC` time when the record was made (resets each boot) |
| 32 | 8 | `ticks_a` | Sampler's raw count of source A (cluster feed) this boot |
| 40 | 8 | `ticks_b` | Sampler's raw count of source B (ABS witness) this boot |
| 48 | 8 | `dist_mm` | **Odometer**: total A distance in mm since GENESIS. Never decreases |
| 56 | 8 | `dist_b_mm` | Total B distance in mm since GENESIS (witness) |
| 64 | 2 | `motion_q15` | P(moving) from the IMU classifier, Q15 (`32767` = 1.0); `-1` if no IMU |
| 66 | 2 | `flags` | Bit flags, see below |
| 68 | 4 | `aux` | Type-specific (see below) |
| 72 | 8 | `aux2` | Type-specific (see below) |
| 80 | 32 | `prev_hash` | `hash` of the previous record; all zeros in GENESIS |
| 112 | 16 | `reserved` | Must be zero |
| 128 | 64 | `sig` | Ed25519 (RFC 8032, SHA-512) signature over bytes 0–127 |

**Hash:** `hash(record) = BLAKE2b-256(body)`, the 128-byte body only, unkeyed.
The signature covers the body, the body contains `prev_hash`, and so every
signature also commits to the whole history before it.

### Types

| Value | Name | `aux` | `aux2` |
|---:|---|---|---|
| 1 | `GENESIS` | 0 | `um_per_tick` (µm of travel per tick of A and B) |
| 2 | `CHECKPOINT` | 0 | 0 |
| 3 | `GAP` | reason (1 = sampler heartbeat stale, 2 = notary restart) | gap length in ns, if known |
| 4 | `RESUME` | reason of the GAP it closes | 0 |
| 5 | `POWERLOSS` | 0 | `seq` of the last record of the previous boot |
| 6 | `SHUTDOWN` | 0 | 0 |
| 7 | `TAMPER_ATTEMPT` | client pid | `uid` in the low 32 bits, write path in the high 32 (1 open-for-write, 2 write, 3 chmod, 4 unlink, 5 rename, 6 devctl) |
| 8 | `BLOCKER_SUSPECT` | source (1 = AB, 2 = IMU) | mm driven by B since A stopped |
| 9 | `SENSOR_MISMATCH` | mismatch in 0.1 % units | 0 |
| 10 | `CONFIG` | 0 | new `um_per_tick` |
| 11 | `BOOT` | 0 | `seq` of the previous SHUTDOWN |
| 12 | `BLOCKER_CLEAR` | source | mm B drove, not counted by A, during the episode |

### Flags
- bit 0 `FLAG_BLOCKER_ACTIVE`: a BLOCKER_SUSPECT episode is open.
- bit 1 `FLAG_NO_IMU`: the IMU was not available.
- other bits must be zero.

## Chain rules (what the verifier checks)

1. Record 0 is `GENESIS`, with `seq 0`, `boot_id 1`, and an all-zero `prev_hash`.
2. For every record after it: `seq = prev.seq + 1`, and `prev_hash = hash(prev)`.
3. Every signature is valid for the one trusted public key.
4. `dist_mm` and `dist_b_mm` never decrease.
5. `boot_id` never decreases, and increases by exactly 1 when it changes.
   The first record of a new boot is `BOOT` if the previous boot ended with
   `SHUTDOWN`, otherwise `POWERLOSS`. Any other record type there is an error.
6. Within one boot: `mono_ns`, `ticks_a` and `ticks_b` never decrease.
7. `magic`, `version`, `reserved` and unknown flag bits are checked.

A failure is reported with the `seq` (index) of the first bad record.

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
partial trailing record is truncated. Then append `BOOT` or `POWERLOSS`.

## Export (`/dev/odo/chain`, `chain.bin`)

| Offset | Size | Field |
|---:|---:|---|
| 0 | 8 | ASCII `CLKPRF01` |
| 8 | 32 | Ed25519 public key |
| 40 | 192 × N | records, from GENESIS |

The embedded key is for convenience only. The verifier trusts the public key
given on its command line and reports a mismatch with the embedded one.
