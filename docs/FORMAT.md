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
| 10 | `CONFIG` | v1 | sub-kind: 0 = calibration, 1 = pinned registry key (v2), 2 = resumed by device ID, VIN not presented (v2) | sub-kind 0: new `um_per_tick`. Sub-kind 1: the first 8 bytes of the registry `key_id` (see Receipts below), read as a little-endian integer; written at boot and again whenever the pinned key changes. Sub-kind 2 (`aux2` = 0): the notary resumed this chain from its device ID (`odo-notary -D`) because the VIN was unavailable; the ID still had to match the chain, written once per such resume |
| 11 | `BOOT` | v1 | 0 | `seq` of the previous SHUTDOWN |
| 12 | `BLOCKER_CLEAR` | v1 | source | source 1: mm B drove that A did not count, from A's last tick to the end of the episode. Source 2: 0 |
| 13 | `ANCHORED` | v2 | registry receive time, Unix seconds **as reported by the registry** | `seq` the registry acknowledged |
| 14 | `COUNTER_RESET` | v2 | channels that went backwards (bit 0 A, bit 1 B) | pid of the sampler now running. The odometer keeps its value; the notary counts on from the new, lower counters. Ticks in the one reading interval where the reset happened are not credited |
| 15 | `SCALED_FEED` | v2 | A/B ratio in ppm over the window | window = the consecutive low ratio windows that opened the episode. Bits 0–31: its length in mm of B. Bits 32–63: mm of it A did not count |
| 16 | `SCALED_FEED_CLEAR` | v2 | A/B ratio in ppm over the whole episode | mm driven (by B) and not counted by A during the episode. If A stops completely during an episode, the episode is closed there and a `BLOCKER_SUSPECT` opens, so no distance is counted twice |
| 18 | `RECEIPT_REJECTED` | v2 | reason (1 bad signature, 2 `key_id` is not the pinned key or the key is unverifiable, 3 wrong `device_id`, 4 the receipt does not unpack, or its `seq`, `recv_time`, `head_hash` or km do not match the anchored record, or `anchored_seq` does not advance past the last anchor, 5 bad size, 6 receipt required but absent). **0 marks a summary** | the `anchored_seq` the rejected receipt named. In a summary (`aux` 0): the number of rejections suppressed by the rate limit |

`SENSOR_MISMATCH` keeps its v1 meaning for A counting **more** than B. A
counting **less** than B is `SCALED_FEED` (A still moving) or
`BLOCKER_SUSPECT` (A stopped). The rules that write these records are described
in `include/cp_notary.h`; the ratio thresholds come from `include/cp_ratio.h`.

### Flags
- bit 0 `FLAG_BLOCKER_ACTIVE`: a BLOCKER_SUSPECT episode is open.
- bit 1 `FLAG_NO_IMU`: the IMU was not available.
- bit 2 `FLAG_SCALED_ACTIVE` (v2): a SCALED_FEED episode is open.
- bit 3 `FLAG_RECEIPT` (`0x0008`, v2): this `ANCHORED` carries a registry receipt
  commitment (see below). Meaningful only on `ANCHORED` records; the verifier does not
  reject the bit on other types.
- other bits must be zero.

**A flagged `ANCHORED`** reuses fields that mean something else elsewhere:

| Field | Meaning on `ANCHORED` with `FLAG_RECEIPT` |
|---|---|
| `ticks_a`, `ticks_b` (bytes 32-47) | the 16-byte **receipt commitment**, copied verbatim as raw bytes. **Not integers**: do not read them as counters. The notary does not use them as sampler counts, and the monotonic-ticks chain rule does not apply to them |
| `dist_mm`, `dist_b_mm` | the notary's own current odometer when the record was made (not the anchored record's distance; that is in the receipt) |
| `aux` | `recv_time`, the registry's receive time (Unix seconds) |
| `aux2` | `anchored_seq` |

An unflagged `ANCHORED` (earlier chains, or an anchor without a receipt) keeps
`ticks_a`/`ticks_b` as ordinary counters.

**`RECEIPT_REJECTED`** is signed when the notary refuses a receipt it was handed.
It has its **own** rate limit (default 5 signed per second) and its own
suppressed count, separate from `TAMPER_ATTEMPT`'s. Rejections over the limit are
counted, and after a delay (default 10 s) written as one `RECEIPT_REJECTED` with
`aux` 0 and `aux2` = the number suppressed. A rejected receipt is never stored and
no `ANCHORED` is written for it.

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

## Registry receipts and head statements (v2)

The registry signs a **receipt** for each anchor it accepts. The car verifies it
against the pinned registry public key, stores it in a sidecar file, and writes an
`ANCHORED` record whose `ticks_a`/`ticks_b` carry the receipt's commitment. A buyer
with the registry's public key can then check that every anchor in the chain was
really issued by the registry. Python: `tools/cpreceipt.py`; C: `include/cp_receipt.h`,
`src/cp_receipt.c`. The two are byte-identical (`tools/test_receipt.py`).

### Domain separation

Every hash and signature below is prefixed with a NUL-terminated context string
(the trailing NUL is part of the prefix). This is a prefix on the data, not BLAKE2b
personalization.

| Use | Prefix |
|---|---|
| receipt | `clockproof-receipt-v1\0` |
| head statement | `clockproof-headstmt-v1\0` |
| registry key ID | `clockproof-regkey\0` |

- `commitment = BLAKE2b(receipt-prefix || R)`, first 16 bytes.
- `key_id = BLAKE2b(regkey-prefix || registry_pubkey)`, first 16 bytes.
- receipt signature = Ed25519 over `receipt-prefix || R`.
- statement signature = Ed25519 over `statement-prefix || S`.

### Receipt `R` (104 bytes)

| Offset | Size | Field |
|---:|---:|---|
| 0 | 4 | `magic` `CPRC` |
| 4 | 1 | `version` `1` |
| 5 | 1 | `status`: 1 OK, 2 ROLLBACK, 3 FORK. The registry currently issues only 1, and the verifier does not act on 2 or 3: rollback and fork are detected from the chain and the head statement, so an implementer need not branch on this byte |
| 6 | 2 | reserved, zero |
| 8 | 8 | `anchored_seq` |
| 16 | 8 | `recv_time`, Unix seconds, registry clock |
| 24 | 8 | `km_a_mm`, `dist_mm` of the anchored record |
| 32 | 8 | `km_b_mm`, `dist_b_mm` of the anchored record |
| 40 | 16 | `device_id` |
| 56 | 32 | `head_hash`: BLAKE2b-256 of the anchored record's body (the chain's `hash`) |
| 88 | 16 | `key_id` of the signing registry key |

### Receipts sidecar (`<chain>.receipts`)

Entries back to back, 200 bytes each: `R` (104) || `sig` (64) || registry public
key (32). A file whose size is not a multiple of 200 is rejected as malformed.

### Head statement `S` (120 bytes)

The registry's signed claim about the latest head it holds and the device's
incident history. A statement file is `S` (120) || `sig` (64) = 184 bytes.

| Offset | Size | Field |
|---:|---:|---|
| 0 | 4 | `magic` `CPHS` |
| 4 | 1 | `version` `1` |
| 5 | 1 | `enroll_method`: 0 = VIN presented and matched at enrollment; 1 = enrolled by VIN hash only (VIN not presented). 0 is byte-identical to the old all-zero pad, so older statements parse unchanged |
| 6 | 2 | reserved, zero |
| 8 | 16 | `device_id` |
| 24 | 8 | `anchored_seq` |
| 32 | 32 | `head_hash` |
| 64 | 8 | `km_a_mm` |
| 72 | 8 | `km_b_mm` |
| 80 | 8 | `issued_time`, Unix seconds, registry clock |
| 88 | 4 | `rollback_count`: number of refused uploads classified ROLLBACK for this device. The registry logs one decision per upload and the device retries on a timer, so a single staged rollback produces many refused uploads — this is an upload count, not an attack count |
| 92 | 4 | `fork_count`: number of refused uploads classified FORK (same per-upload counting as `rollback_count`) |
| 96 | 8 | `latest_incident_time`: time of the latest refused upload (ROLLBACK/FORK) or refused re-enrollment (0 if none) |
| 104 | 16 | `key_id` |

### Verifier verdicts

Inputs to `cp-verify.py` and `cp-certificate.py`: `--registry-pub PATH` (the
pinned registry key), `--receipts PATH` (default `<chain>.receipts`),
`--statement PATH`, `--max-age` (default `24h`), `--future-tolerance` (default `5m`).

Per flagged `ANCHORED`: the receipt is found by its commitment, then checked.

| Verdict | Meaning |
|---|---|
| `VERIFIED` | signature valid under the pinned key, `key_id` matches, `anchored_seq`, `head_hash`, km and `device_id` match the chain |
| `not verified (no registry key)` | no `--registry-pub` was given |
| `missing receipt` | no sidecar entry has this commitment |
| `wrong key` | signature invalid under the pinned key, or `key_id` is not that key's |
| `field mismatch` | receipt is signed but does not match the chain's record (or is malformed) |
| `receipt hash mismatch` | no entry matches the commitment, but one names the same `anchored_seq`: its bytes differ from what the car committed to |
| `swapped receipt` | valid receipt for a different `anchored_seq` than the record names |
| `anchor, no receipt (unsigned)` | an unflagged `ANCHORED`, before any receipt was seen |
| `anchor without receipt after receipts began` | an unflagged `ANCHORED` after a flagged one: a downgrade |
| `duplicate receipt (harmless)` | the sidecar holds an extra copy of a receipt |
| `orphan receipt (harmless)` | a sidecar receipt no `ANCHORED` refers to |

Head statement (with `--statement`):

| Verdict | Meaning |
|---|---|
| `OK` | signed by the pinned key, and the chain contains the statement's head record |
| `ROLLBACK` | the chain presented ends before the statement's head (lower `seq` or odometer) |
| `FORK` | the chain has no record, or a different one, at the statement's `seq` |
| `STALE STATEMENT` | applies only to an otherwise-`OK` statement: `now - issued_time` is over `--max-age`; fetch a fresh one. A stale statement that shows `ROLLBACK` or `FORK` reports that, the more serious finding, with the stale flag set |
| `CLOCK SKEW` | applies only to an otherwise-`OK` statement: `issued_time` is more than `--future-tolerance` in the future |
| `wrong key`, `wrong device`, `not verified (no registry key)` | bad signature or `key_id`, a statement for another device, or no `--registry-pub` |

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
