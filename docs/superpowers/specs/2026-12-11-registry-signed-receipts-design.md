# Design: registry-signed anchor receipts

Date: 2026-12-11 · Status: **approved** (builder-check done; approved with five
additions, folded in — see "Approved with changes" below). Build offline-first,
then the live run the same day.

## Intent / why

Today the Pi uploads its chain, the registry replies with plain JSON
(`status`/`anchored_seq`/`recv_time`), and the **Pi self-signs** an `ANCHORED`
record with its *own* device key (odo_uplink.c:238 → `DCMD_ODO_ANCHOR` →
`cp_notary_anchored`). "The registry acknowledged seq X" is therefore only ever
the Pi's word or a private row in the registry's SQLite. A dishonest Pi owner
could fabricate `ANCHORED` records having never contacted a registry, and a
buyer cannot prove a ROLLBACK/FORK verdict from portable artifacts.

**Registry-signed receipts** give the registry its own keypair. On every
upload decision the registry signs a receipt binding the anchored head; the Pi
stores it; the device chain commits to the receipt's hash. A third party holding
only (chain export, receipts, pinned registry public key) can then prove the
registry vouched for a specific head — making OK/ROLLBACK/FORK verdicts
independently verifiable.

## Goals

- The registry signs a receipt per upload decision with a long-lived keypair.
- The device chain **commits** to each receipt (hash in the signed `ANCHORED`
  body), so a deleted, swapped or forged receipt is detectable from the chain
  alone.
- A verifier with the **pinned** registry public key reports each anchor as
  VERIFIED or a precisely named failure; it never passes an anchor silently
  when the key is absent.
- Every existing `results/` chain keeps verifying unchanged.
- C and Python produce byte-identical receipt encodings and commitments
  (cross-language test vector).

## Non-goals

- Key rotation logic. The receipt carries `key_id` so a future rotation is
  possible, but only one pinned key is supported now.
- Confidentiality / transport security of the receipt (it is a public
  attestation).
- Changing how the device key or enrollment (trust-on-first-use) works.

## Anti-goals

- No record-format version bump (chosen approach B uses a flag). A global v3
  would be a failure of this design — only `ANCHORED` changes.
- Never restore odometer **tick counters** from a flagged `ANCHORED` (its ticks
  are a receipt hash, not counts). Doing so corrupts resume and would fire a
  spurious `COUNTER_RESET`.

## Constraints

- Record body is a fixed 128 bytes, fully assigned (cp_record.c:16-37); the
  signature is a fixed 64 bytes. No room for a second signature or a new field
  → the receipt lives in a **sidecar**, and its 16-byte commitment reuses
  `ticks_a`+`ticks_b` on flagged anchors.
- Commits authored karanheart96, no AI trailers; commit only when asked.
- No secret keys committed. `examples/registry.pub` (public) is committed; the
  registry secret key is generated locally and never committed.
- **Pinned key not forgeable from the repo**: `examples/registry.pub` comes from
  a real `keygen` whose secret stays in the registry data dir (0600, never
  committed); all `results/` artifacts are signed with that real key. Tests use a
  **separate** fixture seed at `tools/fixtures/test-registry.seed` (labelled TEST
  ONLY) — never the key behind `examples/registry.pub`. A test asserts the two
  public keys differ. A deliberately-wrong-key receipt (live, Task 8) is produced
  by a separate `tools/fault-registry.py`/fixture, never a flag on the real
  `cp-registry.py`.

## Approaches considered

- **A — format version bump (v2→v3).** New `ANCHORED` records are v3 and carry
  the commitment in repurposed bytes; version gates interpretation. Touches
  `CP_REC_VERSION`, docs/FORMAT.md version table, C record code, cpchain.py,
  cp-verify.py, plus an "older format, unsigned anchor" back-compat path.
  Broadest surface; a global version change when only `ANCHORED` differs.
- **B — chosen: receipt flag on `ANCHORED`.** A new `CP_FLAG_RECEIPT = 0x0008`
  marks anchors that carry a receipt; the 16-byte commitment goes in
  `ticks_a`+`ticks_b`. No version bump; every existing chain verifies
  byte-for-byte; the change is confined to the `ANCHORED` emit path, the
  ticks-readers listed below, and the verifier. Delivers the same verifier
  verdicts A would ("unsigned anchor" = an anchor without the flag).

## The how (decided)

### 1. Flag, new event type, body layout

- `include/cp_record.h`: `#define CP_FLAG_RECEIPT 0x0008u`; extend
  `CP_FLAGS_KNOWN` (0x0007 → 0x000f). `CP_FLAGS_KNOWN_V1` unchanged. No change to
  `CP_REC_VERSION`.
- New record type `CP_RECEIPT_REJECTED = 18`; `CP_TYPE_MAX` 17 → 18; add to
  `cp_type_name` and cpchain.py. `aux` = reason code (1=bad signature,
  2=wrong key_id, 3=wrong device_id, 4=seq/head_hash mismatch, 5=bad size,
  6=receipt required but absent), `aux2` = the anchored_seq the rejected receipt
  named. **Separate rate limit**: `CP_RECEIPT_REJECTED` gets its **own** 1 s
  window and suppressed counter, independent of `TAMPER_ATTEMPT` — it must never
  suppress, or be suppressed by, tamper events. Suppressed rejections flush on the
  same latency as tamper, but the summary keeps the two counts **separate** (so a
  flood of bad receipts cannot bloat the chain, and tamper vs rejection counts are
  independently recoverable).
- A flagged `ANCHORED` record: `flags |= CP_FLAG_RECEIPT`; the 16-byte
  commitment is copied **verbatim** into the body at the `ticks_a` (bytes 0–7)
  and `ticks_b` (bytes 8–15) offsets — the raw hash bytes, **never interpreted
  as integers** by any writer or reader. (On the wire `ticks_a`/`ticks_b` are
  little-endian u64s, but these 16 offsets now hold opaque hash bytes; FORMAT.md
  and the cross-language vector pin this exactly.) `dist_mm`/`dist_b_mm` stay the
  notary's **current** odometer at emit time (exactly what `emit()` writes
  today — monotonic, so the verifier's backwards-odometer check is satisfied);
  `aux` = recv_time, `aux2` = anchored_seq (unchanged). The anchored-head's own
  km is bound by the **receipt** (`km_a/km_b`, §2), not by this record's dist.

### 2. Receipt: canonical encoding, signature, commitment

Canonical receipt blob `R` (fixed 104 bytes, all integers little-endian):

| off | size | field |
|----|----|----|
| 0  | 4  | magic "CPRC" (0x43 0x50 0x52 0x43) |
| 4  | 1  | receipt version = 1 |
| 5  | 1  | status code: 1=OK, 2=ROLLBACK, 3=FORK (others reserved) |
| 6  | 2  | reserved, zero |
| 8  | 8  | anchored_seq |
| 16 | 8  | recv_time (unix seconds) |
| 24 | 8  | km_a_mm (= dist_mm at the anchored head) |
| 32 | 8  | km_b_mm (= dist_b_mm at the anchored head) |
| 40 | 16 | device_id |
| 56 | 32 | head_hash (BLAKE2b-256 of the anchored head record body) |
| 88 | 16 | key_id = `BLAKE2b("clockproof-regkey\0" || registry_pubkey)[:16]` |

Domain separation is by **context prefix**, not BLAKE2b personalization:
monocypher exposes no personalization parameter and the context strings exceed
BLAKE2b's 16-byte personalization cap, so personalization is not an option. A
prefix is implementable identically in monocypher (`crypto_blake2b` over the
concatenation) and Python (`hashlib.blake2b(data)`), and matches the signature
scheme below.

- **Signature** (in the sidecar, not the chain): `ed25519_sign(registry_sk,
  "clockproof-receipt-v1\0" || R)` — a 64-byte detached signature over the
  context-prefixed blob. Stored with `R` in the sidecar.
- **Commitment** (in the chain): `BLAKE2b("clockproof-receipt-v1\0" || R)`
  truncated to 16 bytes. The context prefix domain-separates it from record
  hashes (which hash the bare body), so it cannot collide with any other hash
  in the system.
- **key_id**: `BLAKE2b("clockproof-regkey\0" || registry_pubkey)` truncated to
  16 bytes.
- The sidecar receipt entry = `R (104) || signature (64) || registry_pubkey
  (32)` = 200 bytes, appended per anchor. The pubkey is included for
  convenience; the verifier still checks it equals the pinned key.

### 2b. Registry head statement (the ROLLBACK/FORK proof)

Per-anchor receipts prove the honest OK timeline, but a dishonest owner who
restored an old card simply won't store the registry's ROLLBACK/FORK receipt.
ROLLBACK/FORK must therefore be provable from a **registry-issued head
statement** that reaches the buyer out-of-band, not from the device sidecar.

Canonical head-statement blob `S` (fixed, little-endian), signed with the pinned
registry key as `ed25519_sign(registry_sk, "clockproof-headstmt-v1\0" || S)`:

| field | size | meaning |
|---|---|---|
| magic "CPHS" | 4 | |
| version = 1 | 1 | |
| reserved | 3 | zero |
| device_id | 16 | |
| anchored_seq | 8 | highest seq the registry has anchored for this device |
| head_hash | 32 | BLAKE2b-256 of that anchored record's body |
| km_a_mm | 8 | dist_mm at the anchored head |
| km_b_mm | 8 | dist_b_mm at the anchored head |
| issued_time | 8 | unix seconds the statement was issued |
| rollback_count | 4 | total ROLLBACK decisions the registry has ever recorded for this device |
| fork_count | 4 | total FORK decisions ever recorded for this device |
| latest_incident_time | 8 | unix seconds of the most recent ROLLBACK/FORK/re-enroll incident, 0 if none |
| key_id | 16 | as in §2 |

The incident counts and latest-incident time are the registry's full history for
the device, independent of the chain the buyer presents: a seller can show a
currently-consistent card, but the statement still reveals that the registry has
seen a rollback or fork (or a re-enrollment attempt, §3) in the past. The
certificate always surfaces these counts.

Verifier verdict from (chain export + statement + pinned key) alone:
- **OK**: the chain contains a record at `anchored_seq` whose body hash equals
  `head_hash`, and the chain continues past it (head seq ≥ anchored_seq).
- **ROLLBACK**: the chain's head seq (or km) is **below** `anchored_seq` (km_a) —
  the presented chain is older than what the registry anchored.
- **FORK**: the chain has a record at `anchored_seq` but its body hash **differs**
  from `head_hash` — a diverged copy.
- The verdict always prints **"registry state as of <issued_time>"**.
- **STALE STATEMENT** (replay defense): a statement older than a max-age
  (default **24 h**, `--max-age`) never yields a clean OK — the verifier reports
  **"STALE STATEMENT (issued <issued_time>, older than <max-age>)"** and
  withholds the OK verdict. This closes the replay where an owner keeps an old
  statement (e.g. anchored seq 83), drives to a later anchor (seq 104), restores
  the old card, and shows the buyer the stale statement that would otherwise read
  OK. The documented buyer flow is: **fetch a fresh statement directly from the
  registry** (`issue-statement`), never accept one supplied by the seller.
- Per-anchor receipts in the bundle are checked too (full anchor history), but
  the head statement is what proves ROLLBACK/FORK.

`cp-registry.py issue-statement <device_id>` prints/writes a current signed
statement on demand (this is the fresh statement the buyer fetches).

### 3. Registry (tools/cp-registry.py)

- Keypair: a `keygen` action (or auto-generate on first serve) writes a secret
  key to the registry data dir (mode 0600, not committed) and prints the
  fingerprint. A committed copy of the **public** key lives at
  `examples/registry.pub`.
- `classify()` builds `R` for the decision, signs it, and returns `receipt`
  (hex of `R||sig||pubkey`), `key_id`, and `registry_pubkey` in the JSON reply.
  A receipt is issued only for an **OK** decision (that is the only reply that
  makes the Pi emit a flagged `ANCHORED`). ROLLBACK/FORK are carried by the head
  statement (§2b), not by a per-anchor receipt the Pi would never store.
- `enroll()`'s receipt is the registry's own write-only record (§7); it does not
  reach the device chain.
- **Re-enrollment refusal**: the registry refuses `enroll()` for a VIN/device_id
  that is **already enrolled** under a different key (a car cannot silently get a
  new key). The attempt is recorded as an **incident** that counts toward the
  statement's incident history (§2b) and sets `latest_incident_time`, so even a
  refused re-enroll is visible to a future buyer. (Enrolling the *same* key again
  is idempotent, not an incident.)
- Store issued receipts in a `receipts` table and expose
  `cp-registry.py issue-statement <device_id>` (§2b) and
  `cp-registry.py export-bundle <device_id> <out>` producing the portable bundle
  = head statement + all per-anchor receipts.

### 4. Pi (uplink + notary + resource manager)

**The notary verifies; the uplink stays read-only.** `cpuplink` remains an
unprivileged reader (never opens /data). It parses the `receipt` field from the
reply and hands the **full fixed-size receipt** (`R||sig||pubkey`, 200 bytes) to
the resource manager via `DCMD_ODO_ANCHOR`; it writes nothing itself.

- `struct odo_anchor` (include/odo_dcmd.h): instead of just a commitment, carries
  the full receipt bytes (fixed 200). The devctl **rejects any other size**.
- **Pinned registry key on the Pi**: a root-owned 0444 file under `/data/cp`
  (installed by `cp-setup.sh`), loaded once at notary start. Its fingerprint is
  signed into the chain as a **CONFIG** event at boot (recording which registry
  key the device trusted); changing it later is also a signed CONFIG event.
  Reuse `CP_CONFIG` with a sub-kind in `aux` distinguishing calibration vs
  registry-key (builder's call; keep calibration CONFIG unchanged).
- **Notary verification before committing** (`cp_notary_anchored` gains the
  receipt bytes): accept only if (1) signature valid under the pinned key over
  `"clockproof-receipt-v1\0" || R`, (2) `R.key_id` equals the pinned key's
  key_id, (3) `R.device_id` equals this device, (4) `R.anchored_seq` and
  `R.head_hash`/`km_a`/`km_b` match this notary's own chain record at that seq.
  On success: compute the 16-byte commitment, set `CP_FLAG_RECEIPT`, place the
  commitment in ticks_a/ticks_b of the emitted `ANCHORED`. On any failure:
  commit nothing, return the exact errno to the uplink, and sign a
  `CP_RECEIPT_REJECTED` event (reason code in `aux`), rate-limited on its own
  window (separate from tamper).
- **Receipt required when pinned**: when the notary has a pinned registry key, an
  empty/NULL anchor (no receipt) is itself a failure → reason 6 "receipt
  required", signed as `CP_RECEIPT_REJECTED`, no `ANCHORED` written. The legacy
  unflagged-`ANCHORED` path survives **only** when no registry key is pinned.
- **Idempotent retry**: a receipt whose `anchored_seq == last_anchor` **and**
  whose commitment equals the last flagged `ANCHORED`'s commitment is a benign
  retried upload → return success, write no new record, no sidecar entry, no
  `CP_RECEIPT_REJECTED`. Only a *different* receipt for `seq <= last_anchor` is
  reason 4.
- **Ordering / durability**: the resource manager appends the receipt to the
  sidecar and `fsync`s it **before** signing the `ANCHORED` record that commits
  to it. A crash in between leaves an orphan receipt (harmless; the verifier
  reports it), never an `ANCHORED` whose receipt is missing. Covered by an
  M7-style power-pull test.
- **Sidecar**: append-only, owned by `cpnotary`, mode 0600, under `/data/cp`,
  exported read-only through `/dev/odo` alongside the chain export. Fixed
  200-byte entries, indexed by `anchored_seq`.
- `cp_notary_anchored` with no/empty receipt behaves exactly as today (unflagged
  `ANCHORED`), preserving the older path and existing chains.

### 5. Readers of ticks_a/ticks_b — handling of a flagged ANCHORED (condition 1)

| Reader | file:line | Handling |
|---|---|---|
| Notary same-boot resume seeds `raw_a/raw_b` from `last->ticks_*` | cp_notary.c:355-356 | **FIX**: if the last record is a flagged `ANCHORED`, walk back to the most recent record that is not a flagged `ANCHORED` and seed from its ticks; `um_a/um_b` from `last->dist_*` stay (dist is preserved). |
| Notary new-boot/empty seeds `raw_*` from live obs | cp_notary.c:337 | Unaffected (reads sampler, not records). |
| `credit()` live counter compare | cp_notary.c:97-100 | Unaffected (live obs vs seeded raw); correct once resume seeds from a real-ticks record. |
| Verifier monotonic tick check | cpchain.py:169-174 | **FIX**: track `last_real_ticks`; skip the check for a flagged `ANCHORED`, and compare a normal record against `last_real_ticks` (not `prev`) so the record after an anchor is not falsely flagged. |
| Verifier ANCHORED seq checks | cpchain.py:175-180 | Unaffected (uses aux2/seq). |
| Certificate km timeline | cp-certificate.py | Unaffected (reads `dist_mm`). |
| cp-explain fact extraction | cp-explain.py | Unaffected (no ticks read). |
| Dashboard | cp-dash.py | Unaffected (no ticks read). |
| cp-rig analysis | cp-rig.py:124-177 | Reads ticks from `odo-ticks` traces/marks, not `ANCHORED` records; unaffected. Its `verify_export` call inherits the cpchain fix. |
| Live sampler / trace tools | odo_sampler.c, odo_ticks.c, odo_notary.c:264 | Generate/copy live ticks; never read `ANCHORED` records. Unaffected. |
| Host test record builders | test_chain.c, test_rig.py, test_verify.py | Test helpers; extend with the new cases (§Tests). |

Required host test (condition 1): build a chain whose **last record is a flagged
`ANCHORED`**, restart the notary same-boot, drive more ticks, and assert the
resumed odometer and counters are correct and **no** `COUNTER_RESET` is emitted.

### 6. Verifier rule (cp-verify.py / cpchain.py) — condition 2

An anchor is **VERIFIED** iff all hold:
1. the chain verifies (links + signatures),
2. a sidecar receipt exists for `anchored_seq`,
3. the receipt signature is valid under the **pinned** registry key,
4. the pinned key's `key_id` equals the receipt's `key_id`,
5. `receipt.head_hash` equals the BLAKE2b-256 of the chain record at
   `anchored_seq` (the anchored head), and `receipt.km_a/km_b` equal that
   anchored-head record's `dist_mm/dist_b_mm` (note: not the flagged `ANCHORED`
   record's own dist, which is the later current odometer),
6. the `ANCHORED` record carries `CP_FLAG_RECEIPT` and its ticks commitment
   equals `BLAKE2b(R, "clockproof-receipt-v1")[:16]`.

Named failure verdicts (each printed precisely and carried into the
certificate):
- `--registry-pub` absent → **"not verified (no registry key)"** for every
  anchor; never silently passed.
- flagged anchor but no sidecar receipt → **"missing receipt"**.
- signature invalid under the pinned key → **"wrong key"** (include both
  fingerprints).
- head_hash/km mismatch → **"field mismatch"**.
- commitment ≠ hash(R) → **"receipt hash mismatch"** (chain and receipt
  disagree; tamper).
- receipt valid but for a different seq than the anchor names → **"swapped
  receipt"**.
- **Duplicate receipts**: the same `anchored_seq` may legitimately be anchored
  more than once (a retried upload produces a second flagged `ANCHORED` for the
  same head). The verifier therefore matches receipts to anchors **by 16-byte
  commitment**, not by seq alone: each flagged `ANCHORED` is VERIFIED against the
  receipt whose `BLAKE2b(R,…)[:16]` equals that record's ticks commitment. Any
  receipt in the bundle that matches a seq but is not committed by some anchor is
  reported as **"duplicate receipt (harmless)"**, never as a failure.
- sidecar entry committed by no flagged anchor (e.g. a power cut between the
  sidecar `fsync` and the `ANCHORED`) → **"orphan receipt (harmless)"**, never a
  failure.
- head statement with `issued_time` more than the future-tolerance (default 5
  min, `--future-tolerance`) ahead of now → **"CLOCK SKEW"**, never a clean OK; a
  statement up to the tolerance in the future is treated as fresh.
- **Downgrade**: once any receipt-flagged `ANCHORED` has appeared in the chain,
  a later `ANCHORED` **without** the flag → **"anchor without receipt after
  receipts began"**. A chain that never had a receipt-flagged anchor →
  **"anchor, no receipt (unsigned)"** for its anchors.

When a **head statement** (§2b) is supplied (`--statement PATH`, part of the
bundle), the verifier additionally emits the overall OK / ROLLBACK / FORK /
STALE STATEMENT verdict per §2b against the pinned key, always printing "registry
state as of <issued_time>" and the device's incident counts (rollback/fork, and
latest-incident time). A statement older than `--max-age` (default 24 h) yields
STALE STATEMENT, never a clean OK. This is the verdict the certificate shows for
ROLLBACK/FORK.

### 7. Pinned key distribution (point 1)

- Commit `examples/registry.pub` (32-byte public key, hex or raw with a small
  header). Print its fingerprint in the README and in every certificate
  (`cp-certificate.py`).
- `cp-verify.py` and `cp-certificate.py` gain `--registry-pub PATH`; without it,
  anchors are "not verified (no registry key)".
- They also gain `--receipts PATH` for the sidecar bundle, defaulting to
  `<chain>.receipts` next to the export, `--statement PATH` for the head
  statement, and `--max-age DURATION` (default 24 h) governing STALE STATEMENT.
  These are the public input contract for a portable proof bundle (chain export +
  receipts + head statement + pinned key).
- Enrollment receipt (§3): the receipt `enroll()` returns is the registry's own
  write-only record (its DB / export); it never reaches the device chain, and
  the verifier tolerates the first/enrollment anchor predating any in-chain
  flagged `ANCHORED`.

### 8. docs/FORMAT.md (condition 4) and README (point 4)

- FORMAT.md: document `CP_FLAG_RECEIPT`; per-type field meaning for `ANCHORED`
  with the flag (ticks_a/ticks_b hold the 16-byte receipt commitment **as raw
  bytes copied verbatim at those offsets, not integers**, dist_mm/dist_b_mm =
  current odometer, aux = recv_time, aux2 = seq); the new `CP_RECEIPT_REJECTED`
  type and reason codes; the `CONFIG` sub-kind that records the trusted
  registry-key fingerprint; the canonical receipt blob `R` and head statement `S`
  tables (including the incident-history fields); the context-prefix
  domain-separation strings; the verifier verdicts (including STALE STATEMENT and
  duplicate receipt).
- README: add threat-model rows "a fabricated `ANCHORED` record" (defended by
  registry-signed receipts committed into the chain), "replaying an old head
  statement" (defended by `--max-age` / fetch-fresh), and "re-enrolling the car
  under a new key" (defended by the registry's re-enrollment refusal + incident
  history, §3); update the "how it works" diagram so the registry signs a receipt
  and the car stores it; print the pinned registry fingerprint.

## Tests

**Cross-language vector** (C + PyNaCl): one fixed `R` → a known 16-byte
commitment, a known valid signature, and a set of tampered variants; the C
verify path and the Python path must agree byte-for-byte — both accept the valid
one and reject every tampered variant. The vector also asserts the 16 commitment
bytes land at the ticks_a/ticks_b offsets of a flagged `ANCHORED` **verbatim**
(byte-for-byte, no integer round-trip) in both languages (condition #2). Same for
a head statement `S`, including its incident-history fields.

**Notary verification (host, `host/test_notary.c`)** — one case per rejection
reason, each asserting no `ANCHORED` is written, the exact errno is returned, and
a rate-limited `CP_RECEIPT_REJECTED` with the right reason code is signed:
- valid receipt → flagged `ANCHORED` committed, commitment correct.
- bad signature / wrong key_id / wrong device_id / seq-or-head_hash mismatch /
  bad size → rejected with reason 1/2/3/4/5.
- recovery from a chain whose last record is a flagged `ANCHORED` resumes with
  the correct counters and emits no `COUNTER_RESET` (condition 1).
- CONFIG event records the pinned registry key fingerprint at boot.

**Verifier / registry (host, `tools/test_registry.py` + dry-run oracle
`tools/dryrun-m10.py`)**:
- per-anchor: valid → VERIFIED; modified field → field mismatch; wrong key →
  wrong key; missing receipt → missing receipt; swapped receipt → swapped
  receipt; forked head → field mismatch; downgrade → "anchor without receipt
  after receipts began"; no `--registry-pub` → "not verified (no registry key)".
- duplicate receipt (condition #3): the same seq anchored twice (retried upload)
  — both flagged `ANCHORED` records VERIFIED by commitment match; any surplus
  receipt → "duplicate receipt (harmless)", overall still VERIFIED.
- head statement: **OK** (chain contains the anchored head and continues),
  **ROLLBACK** (old copy, head below anchored seq/km), **FORK** (record at
  anchored seq has a different hash), statement signed by a wrong key, tampered
  statement, and a chain with no anchors.
- **replay / STALE STATEMENT** (addition #1): an owner keeps the seq-83
  statement, drives to seq 104, restores the seq-83 card, presents the old
  statement → with the statement's age past `--max-age` the verdict is STALE
  STATEMENT, **not** OK; a freshly-issued statement for the restored card yields
  ROLLBACK. Assert a within-max-age OK still passes.
- **incident history** (addition #4): after the registry has recorded a ROLLBACK
  (or FORK, or refused re-enroll), a statement issued for a now-consistent chain
  still carries the nonzero incident counts and latest-incident time, and the
  certificate surfaces them.
- **re-enrollment refusal** (addition #5): enrolling a VIN already enrolled under
  a different key is refused and recorded as an incident; re-enrolling the same
  key is idempotent and is not an incident.
- all existing `results/` chains still verify (as "unsigned anchor").

**Durability**: power loss between the sidecar `fsync` and the `ANCHORED` record
leaves an orphan receipt and no dangling anchor — add this to the next M7-style
power-pull run.

Live (same day, after offline is green):
- real Pi ↔ registry run with receipts, saved to `results/`; certificate shows
  per-anchor "receipt verified" with the registry fingerprint; one run with a
  receipt deliberately signed by a wrong key → `RECEIPT_REJECTED`, saved to
  `results/`.
- re-run the rollback/fork demo and M10 (full card-image restore) with the
  bundle (statement + receipts), so OK/ROLLBACK/FORK are provable from (chain
  export, bundle, pinned key) alone; save bundles and verdicts to `results/`.

## What's left to the builder

- Exact mechanism for placing the 16-byte commitment into the emitted
  `ANCHORED` after the notary's verification passes (override ticks after
  `emit()`, or a dedicated emit variant) — either is fine if the signed body
  ends up with `CP_FLAG_RECEIPT` set and the 16 bytes in ticks_a/ticks_b.
- The exact encoding of the separate rejection summary (a new summary type, or
  `TAMPER_SUMMARY` extended with a sub-kind) — as long as tamper and rejection
  suppressed-counts are recoverable **separately** and neither window affects the
  other.
- The `CONFIG` sub-kind encoding for the registry-key fingerprint (keep existing
  calibration CONFIG bytes unchanged).
- Registry secret-key storage path and `keygen`/auto-generate ergonomics.
- Hex vs length-prefixed binary for the `receipt` field in the wire reply (must
  round-trip the fixed `R||sig||pubkey`).
- Exact byte layout of the exported bundle file (statement + receipts) as long as
  `cp-registry.py export-bundle` and the verifier agree.

## Decided during the builder-check (calls to double-check while reading)

- Domain separation is a **context prefix**, not BLAKE2b personalization (crux
  fix; §2).
- The flagged `ANCHORED` record's own `dist_mm/dist_b_mm` are the **current**
  odometer; the anchored-head km is bound by the receipt (§1, §6 rule 5).
- The notary (resource manager) verifies and persists receipts; **`cpuplink`
  stays read-only** (your pick, §4).
- The **Pi verifies the registry signature before committing**, with the pinned
  key on the Pi and its fingerprint in a CONFIG event (your pick, §4).
- ROLLBACK/FORK are proven by a **registry head statement** fetched out-of-band,
  not by a device-side receipt (your pick, §2b).
- `--receipts`/`--statement`/`--registry-pub` are the verifier's public inputs;
  enrollment receipts are registry-write-only (§7).

## Approved with changes (2026-12-11)

Approved to build with these five additions, now folded into the sections above:

1. **Head-statement replay** → `--max-age` (default 24 h) + **STALE STATEMENT**
   verdict; documented buyer flow fetches a fresh statement, never a
   seller-supplied one; replay test added (§2b, §6, §7, Tests).
2. **Commitment placement** → the 16 bytes are copied **verbatim** into the body
   at the ticks_a/ticks_b offsets, never interpreted as integers; stated in
   FORMAT.md and covered by the cross-language vector (§1, §8, Tests).
3. **Duplicate receipts** → the verifier matches receipts to anchors **by
   commitment**, not only by seq; a surplus receipt is "duplicate receipt
   (harmless)"; test added (§6, Tests).
4. **Incident history** → the head statement carries total ROLLBACK/FORK counts
   and the latest-incident time; the certificate shows them even for a presented
   chain that is currently consistent (§2b, §8, Tests).
5. **Re-enrollment** → the registry refuses a new key for an already-enrolled VIN
   and records it as an incident surfaced in the statement; README threat-model
   row added (§3, §8, Tests).
