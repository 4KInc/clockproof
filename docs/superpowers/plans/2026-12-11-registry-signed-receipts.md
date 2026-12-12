# Registry-Signed Anchor Receipts Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give the registry its own keypair so every anchor is a registry-signed receipt the device chain commits to, making OK/ROLLBACK/FORK verdicts provable by a third party from (chain export + receipts + head statement + pinned registry key).

**Architecture:** A new `CP_FLAG_RECEIPT` marks `ANCHORED` records that carry a receipt; the 16-byte commitment lives verbatim in the `ticks_a`/`ticks_b` offsets. A portable C module (`cp_receipt`) and a Python module (`cpreceipt`) produce byte-identical canonical encodings of the receipt blob `R`, the head-statement blob `S`, the commitment, and `key_id`, with domain separation by context prefix (monocypher has no BLAKE2b personalization). The notary verifies each receipt against the pinned key and its own chain record before committing; the registry signs receipts on OK and issues signed head statements on demand; the Mac verifier and certificate consume the portable bundle.

**Tech Stack:** C11 (monocypher vendored for BLAKE2b + ed25519), Python 3 with PyNaCl (`.venv/bin/python`), SQLite (registry). Build/test gate: `make host-test` (Makefile:97).

**Spec:** `docs/superpowers/specs/2026-12-11-registry-signed-receipts-design.md` (approved 2026-12-11 with five additions, folded in).

## Global Constraints

- Commits authored **karanheart96 <machado.h@husky.neu.edu>**, **no Co-Authored-By / AI trailers**; commit only when the user asks.
- **No secret keys committed.** The registry secret key is generated locally (mode 0600). Only the 32-byte **public** key is committed, at `examples/registry.pub`.
- **No record-format version bump.** `CP_REC_VERSION` stays `2`. Only `ANCHORED` changes (via the flag) and one new event type is added.
- **Every existing `results/` chain must keep verifying** byte-for-byte (regression gate: run `cp-verify.py` over the committed `results/**/*.bin` exports; they report "unsigned anchor", never a failure).
- **C and Python must produce byte-identical** receipt/statement encodings, commitments, and key_ids (cross-language vector, Task 2).
- **Domain separation is a context prefix**, never BLAKE2b personalization. Prefixes (NUL-terminated): receipt `"clockproof-receipt-v1\0"` (22 bytes), head statement `"clockproof-headstmt-v1\0"` (23 bytes), key_id `"clockproof-regkey\0"` (18 bytes).
- The 16 commitment bytes are copied **verbatim** into the body at the `ticks_a` (bytes 0–7) and `ticks_b` (bytes 8–15) offsets — **never interpreted as integers** by any writer or reader.
- Strip absolute home paths from any committed file.
- Verify path for a chain export: `.venv/bin/python tools/cp-verify.py <bin> <key.pub> --no-colour`. `rm -rf` any demo output directory before regenerating (the chain writes `key.pub` read-only).
- Never read, copy, or expose the device private key (`/data/cp/key`) or the registry secret key.

## Review Focus

- **Flagged `ANCHORED` as the last record, then a *new boot* (not same-boot resume).** The new-boot path (cp_notary.c:362-367) seeds counters from live obs, not `last->ticks`, and reads `last->dist_*` (preserved) — so it should be correct, but it is untested. → Task 3 adds a new-boot-after-flagged-anchor recovery test asserting no `COUNTER_RESET` and correct odometer.
- **Verbatim commitment bytes surviving the `ticks_a/ticks_b` u64 pack/unpack.** `cp_record_pack_body` serialises ticks as little-endian u64; the 16 raw hash bytes must come back identical after pack→unpack and must match Python. → Task 2 cross-language vector asserts the exact 16 body bytes at offsets 32–47, both languages.
- **A receipt that parses but is the wrong size** at the devctl boundary (reason 5) and a **truncated/`len % 200 != 0` sidecar** at the Python verifier. → Task 3 bad-size rejection test; **Task 5** malformed-sidecar test (reports error or "missing receipt", never a crash or silent pass).
- **Duplicate receipt *and* a swapped receipt present in the same bundle.** Matching anchors to receipts by commitment must pair each flagged anchor with its own receipt and label only the true extra as "duplicate receipt (harmless)". → **Task 5** combined duplicate+swapped test.
- **Head-statement max-age boundary, future `issued_time`, and clock skew.** A statement exactly at `--max-age`; one up to the future-tolerance (default 5 min) ahead of now; one further ahead. → **Task 5** asserts: age == max-age is not STALE; age > max-age is STALE; issued_time within tolerance of the future is fresh; issued_time further in the future is "CLOCK SKEW", never a clean OK.
- **Idempotent retry vs forged downgrade at the notary.** The same valid receipt delivered twice must produce exactly one `ANCHORED`/one sidecar entry/zero rejections; a NULL receipt while a key is pinned must be rejected (reason 6), not silently accepted as a legacy anchor. → Task 3 tests both.

---

## File structure

- `include/cp_receipt.h` / `src/cp_receipt.c` (new, added to `CORE`): portable C encode/decode of `R` and `S`, commitment, key_id, context-prefixed sign-check, and verify-against-record. No OS calls.
- `src/cp_sidecar.c` / `include/cp_sidecar.h` (new): append-and-fsync a fixed 200-byte receipt entry to a sidecar file in a dir; read an entry by index. Keeps the ordering guarantee in portable code so host tests exercise it.
- `include/cp_record.h`, `src/cp_record.c`: the new flag, new type, `CP_TYPE_MAX`, `cp_type_name`.
- `include/cp_notary.h`, `src/cp_notary.c`: receipt-carrying anchor, verification, resume fix, `CP_RECEIPT_REJECTED`, CONFIG-fingerprint, sidecar wiring.
- `include/odo_dcmd.h`, `src/odo_notary.c`, `src/odo_uplink.c`: QNX devctl payload + RM sidecar export + pinned-key load (live leg).
- `tools/cpreceipt.py` (new): Python twin of `cp_receipt`.
- `tools/cpchain.py`: new type/flag, describe, verifier ticks fix, and the anchor/receipt/statement verification functions.
- `tools/cp-registry.py`: registry keypair, receipt on OK, head statement, incident history, re-enroll incident, `issue-statement`, `export-bundle`.
- `tools/cp-verify.py`, `tools/cp-certificate.py`: `--registry-pub` / `--receipts` / `--statement` / `--max-age`, verdicts, incident display.
- `docs/FORMAT.md`, `README.md`: formats, verdicts, threat-model rows, pinned fingerprint.
- Tests: `host/test_chain.c`, `host/test_notary.c`, `tools/test_verify.py`, `tools/test_registry.py`, `tools/test_certificate.py`, and a new `host/test_receipt.c` + `tools/test_receipt.py` cross-language pair.

---

## Task 1: Record flag, new event type, and verifier ticks-reader fix

**Files:**
- Modify: `include/cp_record.h` (enum, `CP_TYPE_MAX`, flag defines), `src/cp_record.c` (`cp_type_name` table)
- Modify: `tools/cpchain.py` (`TYPES`, `FLAGS_KNOWN`, `describe`, `Checker.feed` ticks fix)
- Test: `host/test_chain.c`, `tools/test_verify.py`

**Interfaces:**
- Produces: `CP_FLAG_RECEIPT = 0x0008u`; `CP_FLAGS_KNOWN = 0x000fu`; `CP_RECEIPT_REJECTED = 18`; `CP_TYPE_MAX = 18`. Python: `TYPES[18]="RECEIPT_REJECTED"`, `FLAGS_KNOWN[2]=0x0f`, `FLAG_RECEIPT=0x08`.
- Consumes: nothing (foundational).

- [ ] **Step 1: Write the failing Python test** in `tools/test_verify.py`: `test_flagged_anchor_ticks_are_not_monotonic_checked` — build a v2 chain (reuse `build`/`drive` helpers) with a flagged `ANCHORED` whose `ticks_a/ticks_b` are arbitrary 16 bytes **below** the previous record's ticks, followed by a normal `CHECKPOINT` whose ticks exceed the last real ticks; assert `cc.verify_export` succeeds (no "ticks went backwards"). Add `test_receipt_rejected_describes` asserting `cc.describe` of a `RECEIPT_REJECTED` record names the reason.

- [ ] **Step 2: Run it to verify it fails** — `.venv/bin/python -m pytest tools/test_verify.py -k "flagged_anchor or receipt_rejected" -v`. Expected: FAIL (unknown flag bits 0x0008 / "ticks went backwards" / KeyError 18).

- [ ] **Step 3: Implement the C constants** in `include/cp_record.h`: add `CP_RECEIPT_REJECTED = 18` to `enum cp_type`; `#define CP_TYPE_MAX 18`; `#define CP_FLAG_RECEIPT 0x0008u`; change `CP_FLAGS_KNOWN` to `0x000fu` (leave `CP_FLAGS_KNOWN_V1` at `0x0003u`). In `src/cp_record.c` add `"RECEIPT_REJECTED"` to the `cp_type_name` names table at index 18.

- [ ] **Step 4: Implement the Python side** in `tools/cpchain.py`: `TYPES[18]="RECEIPT_REJECTED"`; `FLAGS_KNOWN = {1: 0x0003, 2: 0x000f}`; `FLAG_RECEIPT = 0x08`; a `describe` branch for `RECEIPT_REJECTED` (reason from `aux`: 1 bad signature, 2 wrong key_id, 3 wrong device_id, 4 seq/head_hash mismatch, 5 bad size, 6 receipt required but absent; `aux2` = the named anchored_seq). In `Checker.__init__` add `self.last_real_ticks = None if prev is None else (prev["ticks_a"], prev["ticks_b"])`. In `Checker.feed`, replace the monotonic ticks block (cpchain.py:169-173) so that: a record with `name=="ANCHORED"` and `flags & FLAG_RECEIPT` **skips** the ticks check and does **not** update `last_real_ticks`; every other non-`COUNTER_RESET` record compares `ticks_a/ticks_b` against `self.last_real_ticks` (falling back to `prev` when `None`) and then updates `last_real_ticks`.

- [ ] **Step 5: Run the tests to verify they pass** — `.venv/bin/python -m pytest tools/test_verify.py -v`. Expected: PASS.

- [ ] **Step 6: Regression gate** — `make -s host-test` (builds + runs C tests) and `.venv/bin/python -m pytest tools/ -q`. Expected: all green; every committed `results/**/*.bin` still verifies.

- [ ] **Step 7: Commit** `git add include/cp_record.h src/cp_record.c tools/cpchain.py tools/test_verify.py && git commit` (author karanheart96, no trailers).

---

## Task 2: Canonical receipt + head-statement encoding (C `cp_receipt`, Python `cpreceipt`) and the cross-language vector

**Files:**
- Create: `include/cp_receipt.h`, `src/cp_receipt.c`, `tools/cpreceipt.py`
- Create: `host/test_receipt.c`, `tools/test_receipt.py`
- Modify: `Makefile` (`CORE += src/cp_receipt.c`; add `build/host/test_receipt` to `host-test`)
- Test: the two new test files

**Interfaces:**
- Produces (C, `cp_receipt.h`):
  - `#define CP_RECEIPT_SIZE 104`, `CP_STATEMENT_SIZE 120`, `CP_RECEIPT_ENTRY_SIZE 200` (R||sig||pubkey), `CP_COMMIT_SIZE 16`, `CP_KEYID_SIZE 16`.
  - `typedef struct { uint8_t status; uint64_t anchored_seq, recv_time, km_a_mm, km_b_mm; uint8_t device_id[16]; uint8_t head_hash[32]; uint8_t key_id[16]; } cp_receipt_t;`
  - `void cp_receipt_pack(const cp_receipt_t *r, uint8_t out[CP_RECEIPT_SIZE]);`
  - `int cp_receipt_unpack(const uint8_t in[CP_RECEIPT_SIZE], cp_receipt_t *r);` (returns 0, -1 on bad magic/version/size).
  - `void cp_receipt_commit(const uint8_t R[CP_RECEIPT_SIZE], uint8_t out[CP_COMMIT_SIZE]);` (= `BLAKE2b("clockproof-receipt-v1\0"||R)[:16]`).
  - `void cp_regkey_id(const uint8_t pub[32], uint8_t out[CP_KEYID_SIZE]);` (= `BLAKE2b("clockproof-regkey\0"||pub)[:16]`).
  - `int cp_receipt_check_sig(const uint8_t R[CP_RECEIPT_SIZE], const uint8_t sig[64], const uint8_t pub[32]);` (ed25519 over `"clockproof-receipt-v1\0"||R`; 0 if valid).
  - Statement twin: `cp_statement_t` with `device_id[16], anchored_seq, head_hash[32], km_a_mm, km_b_mm, issued_time, rollback_count(u32), fork_count(u32), latest_incident_time, key_id[16]`; `cp_statement_pack`, `cp_statement_unpack`, `cp_statement_check_sig` (prefix `"clockproof-headstmt-v1\0"`).
- Produces (Python, `cpreceipt.py`): same constants and `pack_receipt(dict)->bytes`, `unpack_receipt(bytes)->dict`, `commit(R)->16 bytes`, `regkey_id(pub)->16 bytes`, `sign_receipt(sk, R)`, `check_receipt(pub, R, sig)`, and the statement twins. Uses `hashlib.blake2b` and `nacl.signing`.

Canonical `R` (104 B, little-endian ints): magic "CPRC"(4), ver=1(1), status(1), reserved(2,0), anchored_seq(8), recv_time(8), km_a_mm(8), km_b_mm(8), device_id(16), head_hash(32), key_id(16). Canonical `S` (120 B): magic "CPHS"(4), ver=1(1), reserved(3,0), device_id(16), anchored_seq(8), head_hash(32), km_a_mm(8), km_b_mm(8), issued_time(8), rollback_count(4), fork_count(4), latest_incident_time(8), key_id(16).

- [ ] **Step 0: Create the test-only fixture seed** `tools/fixtures/test-registry.seed` (32 raw bytes, with a sibling `README` labelling it TEST ONLY — never the key behind `examples/registry.pub`). The cross-language vector and all host tests derive their registry keypair from this seed.

- [ ] **Step 1: Write the failing cross-language vector** `tools/test_receipt.py`: load the fixture seed and hard-code one fixed `R` field set; assert (a) `cpreceipt.pack_receipt` equals a committed hex constant, (b) `commit(R)` equals a committed 16-byte hex, (c) `regkey_id(pub)` equals a committed hex, (d) a valid signature verifies and every single-bit-flipped variant of `R` fails `check_receipt`, (e) the 16 commitment bytes, when placed at a record body's offsets 32–47, round-trip through `cc.parse`/`struct` **verbatim** (compare the raw 16 bytes). Same block for `S`. Then a subprocess step runs `build/host/test_receipt emit` and asserts its stdout hex equals the Python `pack_receipt`/`commit`/`regkey_id`/`pack_statement` outputs byte-for-byte.

- [ ] **Step 2: Run it to verify it fails** — `.venv/bin/python -m pytest tools/test_receipt.py -v`. Expected: FAIL (no `cpreceipt` module / no `test_receipt` binary).

- [ ] **Step 3: Implement `cpreceipt.py`** with the layouts and context prefixes above.

- [ ] **Step 4: Implement `include/cp_receipt.h` + `src/cp_receipt.c`** using monocypher `crypto_blake2b` and `crypto_ed25519_check`; add a tiny `host/test_receipt.c` `main` whose `emit` subcommand prints the packed `R`, commitment, key_id, and packed `S` as hex for the fixed inputs (matching the Python constants). Wire `Makefile`: `CORE := src/cp_record.c src/cp_chain.c src/cp_receipt.c`; add a `build/host/test_receipt` rule (links `host/test_receipt.c $(CORE) $(MONO)`) and append it to the `host-test` target list and its run line.

- [ ] **Step 5: Run the vector to verify it passes** — `make -s build/host/test_receipt && .venv/bin/python -m pytest tools/test_receipt.py -v`. Expected: PASS, C and Python agree byte-for-byte.

- [ ] **Step 6: Commit** the five files + Makefile.

---

## Task 3: Notary — verify receipt, emit flagged `ANCHORED`, `RECEIPT_REJECTED`, resume fix, CONFIG fingerprint, sidecar ordering

**Files:**
- Create: `include/cp_sidecar.h`, `src/cp_sidecar.c`
- Modify: `include/cp_notary.h` (cfg + anchored signature + rejection state), `src/cp_notary.c`
- Modify: `Makefile` (`NOTARY`/test_notary link `src/cp_sidecar.c`)
- Test: `host/test_notary.c`

**Interfaces:**
- Consumes: Task 1 constants; Task 2 `cp_receipt` API.
- Produces:
  - `cp_notary_cfg_t` gains `const uint8_t *registry_pub;` (32 bytes, or NULL = receipts disabled) and `const char *sidecar_dir;` (NULL = none).
  - `cp_notary_anchored` signature changes to `int cp_notary_anchored(cp_notary_t *n, uint64_t now, uint64_t seq, uint32_t recv_time, const uint8_t *entry, size_t len);` — keeps `seq`/`recv_time` (the devctl scalars) and adds the fixed 200-byte `entry` (`R||sig||pubkey`) with its `len`. Existing callers migrate by appending `, NULL, 0`. `entry==NULL/len==0` = legacy unflagged anchor using `seq`/`recv_time` (allowed only when `registry_pub==NULL`, else reason 6). When `entry` is present, the verification additionally requires `R.anchored_seq==seq` and `R.recv_time==recv_time` (the devctl scalars must agree with the signed receipt).
  - `cp_sidecar_append(const char *dir, const uint8_t entry[200])` → fsync; `cp_sidecar_read(const char *dir, uint64_t index, uint8_t entry[200])`.
  - Rejection reason codes (internal): 1 bad sig, 2 wrong key_id, 3 wrong device_id, 4 seq/head_hash/km mismatch, 5 bad size.

- [ ] **Step 1: Write failing tests** in `host/test_notary.c`:
  - `test_anchor_valid_receipt`: start a notary with a `registry_pub` and `sidecar_dir`, build a receipt with the matching secret key over the notary's own record at a chosen seq, call `cp_notary_anchored(..., entry, 200)`; assert the last record is `ANCHORED` with `CP_FLAG_RECEIPT` set, its `ticks_a/ticks_b` equal `cp_receipt_commit` verbatim, and the sidecar file holds the 200-byte entry.
  - `test_anchor_reject_<reason>` ×6 (bad sig / wrong key_id / wrong device_id / seq-or-head mismatch / bad size / **receipt required** = NULL entry while a key is pinned): assert `cp_notary_anchored` returns the exact errno, **no** `ANCHORED` is appended, and a rate-limited `CP_RECEIPT_REJECTED` with the right `aux` reason code (1–6) is signed.
  - `test_anchor_null_entry_without_pinned_key_is_legacy`: with `cfg.registry_pub == NULL`, a NULL/0 entry writes a plain unflagged `ANCHORED` exactly as today (no rejection).
  - `test_anchor_idempotent_retry`: deliver the **same** valid 200-byte entry twice → exactly **one** flagged `ANCHORED`, **one** sidecar entry, **zero** `CP_RECEIPT_REJECTED` (second call returns success as a no-op because `anchored_seq == last_anchor` and the commitment matches the last flagged anchor). A *different* receipt for `seq <= last_anchor` is still reason 4.
  - `test_rejection_rate_limit_is_separate_from_tamper`: flood bad receipts past the rejection window and flood tamper past the tamper window; assert the suppressed **rejection** count and suppressed **tamper** count are tracked independently and surface as separate counts in the summary (neither window affects the other).
  - `test_resume_from_flagged_anchor_same_boot`: last record is a flagged `ANCHORED`; restart same-boot; drive ticks; assert odometer/counters correct and **no** `COUNTER_RESET`.
  - `test_recover_from_flagged_anchor_new_boot`: same but across a new boot (Review Focus).
  - `test_config_records_registry_fingerprint`: starting with a `registry_pub` signs a `CONFIG` sub-kind carrying the key fingerprint at boot.

- [ ] **Step 2: Run to verify they fail** — `make -s build/host/test_notary && ./build/host/test_notary`. Expected: FAIL (signature mismatch / old `cp_notary_anchored` arity).

- [ ] **Step 3: Implement `cp_sidecar`** (append+fsync, read-by-index; create dir file `receipts` mode 0600). When it **creates** the file, also `fsync` the parent directory so the new file's directory entry is durable before the `ANCHORED` that commits to it.

- [ ] **Step 4: Implement the notary changes** in `src/cp_notary.c`:
  - Add a static `emit_anchor_receipt` helper: after verification, `emit()` the `ANCHORED` then overwrite the just-emitted record's commitment is not possible (it is signed) — instead add an `emit` variant / extra args so the flagged record is built with `flags |= CP_FLAG_RECEIPT` and `ticks_a/ticks_b` set to the commitment bytes **before** signing. (Decide: add `static int emit_full(n, type, aux, aux2, uint16_t extra_flags, const uint8_t *ticks_override)`; `emit` calls it with 0/NULL.)
  - `cp_notary_anchored(n, now, seq, recv_time, entry, len)`: if `entry==NULL||len==0`: when `cfg.registry_pub==NULL` behave exactly as today (unflagged legacy anchor from `seq`/`recv_time`); when a key **is** pinned, reject **reason 6** (receipt required). Else require `len==200`, else reject reason 5. `cp_receipt_unpack` the first 104 bytes; verify (1) `cp_receipt_check_sig` under `cfg.registry_pub`, (2) `R.key_id==cp_regkey_id(registry_pub)`, (3) `R.device_id==chain device_id`, (4) `R.anchored_seq==seq` and `R.recv_time==recv_time` (devctl scalars agree with the receipt), (5) `cp_chain_read(seq=R.anchored_seq)` exists and its `cp_record_hash`==`R.head_hash` and `dist_mm/dist_b_mm`==`R.km_a/km_b` (any mismatch in 4/5 → reason 4). **Idempotent retry**: if `R.anchored_seq==last_anchor` and the computed commitment equals the last flagged `ANCHORED`'s commitment, return `CP_OK` as a no-op (no record, no sidecar entry, no rejection). Otherwise require `R.anchored_seq` to advance past `last_anchor`; a *different* receipt for `seq<=last_anchor` is reason 4. On success: `cp_sidecar_append` (+fsync) **then** `emit_full(CP_ANCHORED, recv_time, anchored_seq, CP_FLAG_RECEIPT, commit)`; set `last_anchor`. On any failure: append nothing, sign a `CP_RECEIPT_REJECTED` rate-limited on **its own** 1 s window + suppressed counter (distinct from the tamper window/counter; a shared summary-flush cadence is fine but the two suppressed counts must stay separate and independently recoverable — a flood of one must not suppress the other), and return the errno.
  - Resume fix (cp_notary.c:352-356): if `last` is a flagged `ANCHORED`, walk back with `cp_chain_read` to the newest record that is **not** a flagged `ANCHORED` and seed `raw_a/raw_b` from its ticks; keep `um_a/um_b` from `last->dist_*`.
  - At `cp_notary_start`, if `cfg.registry_pub != NULL`, emit a `CP_CONFIG` recording the registry key fingerprint (sub-kind in `aux`, distinct from the calibration CONFIG; keep calibration bytes unchanged). Re-emit on change.
  - Wire `Makefile` so `test_notary` and `odo-notary` link `src/cp_sidecar.c` (it is in `CORE` already if added there; if not, add to both link lines).

- [ ] **Step 5: Run to verify pass** — `./build/host/test_notary`. Expected: PASS.

- [ ] **Step 6: Regression** — `make -s host-test` (regenerates the notary demo; `rm -rf build/host/notary-demo*` is already in the target). Expected: green.

- [ ] **Step 7: Commit** the notary/sidecar/header/test/Makefile changes.

---

## Task 4: Registry — keypair, receipt on OK, head statement, incident history, re-enroll incident, `issue-statement`, `export-bundle`

**Files:**
- Modify: `tools/cp-registry.py`
- Create: `examples/registry.pub` (committed public key; secret key written to the registry data dir, **not** committed)
- Test: `tools/test_registry.py`

**Interfaces:**
- Consumes: `cpreceipt.py` (Task 2).
- Produces: wire reply `OK` gains `"receipt"` (hex of `R||sig||pubkey`), `"key_id"`, `"registry_pubkey"`. New CLI: `cp-registry.py keygen [--out PATH]`, `cp-registry.py issue-statement <device_id> [-o FILE]`, `cp-registry.py export-bundle <device_id> <out-prefix>` (writes `<prefix>.receipts` = concatenated 200-B entries and `<prefix>.statement` = `S||sig` 184 B).

- [ ] **Step 1: Write failing tests** in `tools/test_registry.py`:
  - `test_ok_upload_returns_signed_receipt`: after enroll, an OK continuation upload returns a `receipt` that `cpreceipt.check_receipt` validates under the registry public key, with `anchored_seq`/`head_hash`/`km` matching the uploaded head.
  - `test_reenroll_different_key_is_refused_and_is_an_incident`: enrolling the same VIN under a different key without `--replace` is refused **and** a later `issue-statement` shows a nonzero re-enroll incident count + `latest_incident_time`. Re-enrolling the **same** key is idempotent and adds no incident.
  - `test_statement_carries_incident_history`: after the registry records a ROLLBACK, an `issue-statement` for a now-consistent chain still reports `rollback_count>=1`.
  - `test_export_bundle_roundtrips`: `export-bundle` output `.receipts`/`.statement` parse back and the statement signature verifies under the committed `examples/registry.pub`.
  - `test_keygen_is_deterministic_and_pub_is_valid`: `keygen` from a given seed produces a public key whose `regkey_id` is deterministic; the committed `examples/registry.pub` is a valid 32-byte key.
  - `test_examples_pub_is_not_the_test_fixture`: assert `examples/registry.pub` **differs** from the public key of `tools/fixtures/test-registry.seed` (the pinned key must not be forgeable from anything the test suite knows).

- [ ] **Step 2: Run to verify they fail** — `.venv/bin/python -m pytest tools/test_registry.py -v`.

- [ ] **Step 3: Implement** in `tools/cp-registry.py`: load-or-create a `SigningKey` in the DB dir (`registry.key`, 0600) with `keygen`; add a `receipts` table; in `classify`'s `done()` for status `OK`, build and sign `R` (status=1, the new head's seq/hash/km/device_id, `recv_time`, `key_id`), store it, and add `receipt`/`key_id`/`registry_pubkey` to the reply. `issue-statement` builds `S` from the current `anchor` row plus incident counts derived from the `decisions` table (ROLLBACK/FORK) and re-enroll incidents (log a new decision `status="REENROLL_REFUSED"` in `enroll`'s refusal path), signs it, prints/writes `S||sig`. `export-bundle` writes `<prefix>.receipts` (all entries for the device, ordered by seq) and `<prefix>.statement`. Generate `examples/registry.pub` with a real `keygen` and keep its secret **only** in the registry data dir (0600, uncommitted) — it is **not** the test fixture seed. Tests sign with `tools/fixtures/test-registry.seed`; `results/` artifacts (Task 8) are signed with the real `examples` key.

- [ ] **Step 4: Run to verify pass** — `.venv/bin/python -m pytest tools/test_registry.py -v`. Expected: PASS.

- [ ] **Step 5: Commit** `tools/cp-registry.py`, `tools/test_registry.py`, `examples/registry.pub` (confirm no secret key is staged).

---

## Task 5: Mac verifier — `--registry-pub` / `--receipts` / `--statement` / `--max-age`, per-anchor verdicts, head-statement verdict, incident display

**Files:**
- Modify: `tools/cpchain.py` (add `verify_anchors(...)`), `tools/cp-verify.py` (flags + output)
- Test: `tools/test_verify.py`

**Interfaces:**
- Consumes: Task 1 verifier changes; `cpreceipt.py`.
- Produces: `cc.verify_anchors(recs, receipt_entries, statement_bytes, registry_pub, max_age, now, future_tol) -> {"anchors": [...], "overall": verdict, "stale": bool, "incidents": {...}}`. Verdict strings exactly as the spec §6: `VERIFIED`, `not verified (no registry key)`, `missing receipt`, `wrong key`, `field mismatch`, `receipt hash mismatch`, `swapped receipt`, `duplicate receipt (harmless)`, `orphan receipt (harmless)`, `anchor without receipt after receipts began`, `anchor, no receipt (unsigned)`; head statement: `OK` / `ROLLBACK` / `FORK` / `STALE STATEMENT` / `CLOCK SKEW`. A malformed receipts blob (`len % 200 != 0`, truncated) raises/returns a clean error, never crashes or passes.

- [ ] **Step 1: Write failing tests** in `tools/test_verify.py` (build chains + receipts with the `tools/fixtures/test-registry.seed` key via `cpreceipt`): per-anchor `valid→VERIFIED`, `modified field→field mismatch`, `wrong key→wrong key`, `missing receipt→missing receipt`, `swapped receipt→swapped receipt`, `commitment≠hash(R)→receipt hash mismatch`, `downgrade→anchor without receipt after receipts began`, `no --registry-pub→not verified (no registry key)`; `duplicate+swapped in one bundle` (two valid anchors for the same seq both VERIFIED by commitment, the true surplus → "duplicate receipt (harmless)", overall VERIFIED); `orphan receipt` (a sidecar entry committed by no flagged anchor → "orphan receipt (harmless)", overall unaffected); `malformed sidecar` (`len % 200 != 0` / truncated → clean error or "missing receipt", never a crash or silent pass); head statement `OK`/`ROLLBACK`/`FORK`/wrong-key/tampered/no-anchors; `STALE STATEMENT` at `age>max-age`, **not** stale at `age==max-age`; `CLOCK SKEW` when `issued_time` is beyond `future_tol` ahead of now, **fresh** when within `future_tol`; incident counts surfaced.

- [ ] **Step 2: Run to verify they fail**.

- [ ] **Step 3: Implement** `cc.verify_anchors` and wire `cp-verify.py`: add `--registry-pub`, `--receipts` (default `<chain>.receipts`), `--statement`, `--max-age` (default `24h`, parse `h`/`m`/`s`), `--future-tolerance` (default `5m`); when `--registry-pub` is present, run `verify_anchors` and print each anchor's verdict, the head-statement verdict with "registry state as of <issued_time>", and the device incident counts; include both fingerprints on a `wrong key`. Extend the `--json` output with an `anchors`/`overall`/`incidents` block. Match receipts to anchors **by 16-byte commitment**; a sidecar entry matching no anchor is "orphan receipt (harmless)"; guard the sidecar parse so a malformed blob is a clean error.

- [ ] **Step 4: Run to verify pass**.

- [ ] **Step 5: Regression** — full `make -s host-test` + `.venv/bin/python -m pytest tools/ -q`; confirm `results/**/*.bin` still verify (now reported "unsigned anchor").

- [ ] **Step 6: Commit**.

---

## Task 6: Certificate — registry-pub input, per-anchor receipt line, head-statement verdict, incident history, pinned fingerprint

**Files:**
- Modify: `tools/cp-certificate.py`
- Test: `tools/test_certificate.py`

**Interfaces:**
- Consumes: `cc.verify_anchors` (Task 5).

- [ ] **Step 1: Write failing tests** in `tools/test_certificate.py`: a cert built with `--registry-pub` + bundle shows "receipt verified" per anchor and the pinned registry fingerprint; a cert whose statement is STALE shows STALE STATEMENT not a clean pass; a cert for a consistent chain whose device has a past ROLLBACK shows the nonzero incident history; without `--registry-pub`, anchors show "not verified (no registry key)".

- [ ] **Step 2: Run to verify they fail**.

- [ ] **Step 3: Implement**: add `--registry-pub`/`--receipts`/`--statement`/`--max-age`, call `verify_anchors`, surface per-anchor receipt status, the head-statement verdict, incident counts, and the pinned fingerprint in `facts`/`render_html`.

- [ ] **Step 4: Run to verify pass**; then `.venv/bin/python -m pytest tools/ -q`.

- [ ] **Step 5: Commit**.

---

## Task 7: Documentation — FORMAT.md, README threat model, pinned fingerprint

**Files:**
- Modify: `docs/FORMAT.md`, `README.md`

- [ ] **Step 1:** FORMAT.md — document `CP_FLAG_RECEIPT`; the flagged-`ANCHORED` field meanings (ticks_a/ticks_b = 16 verbatim commitment bytes, **not integers**; dist = current odometer; aux = recv_time; aux2 = seq); `CP_RECEIPT_REJECTED` type + reason codes; the `CONFIG` registry-key sub-kind; the `R` and `S` tables (incl. incident fields); the three context-prefix strings; the verifier verdicts (incl. STALE STATEMENT and duplicate receipt).
- [ ] **Step 2:** README — add threat-model rows "a fabricated `ANCHORED` record", "replaying an old head statement" (`--max-age`/fetch-fresh), "re-enrolling the car under a new key" (refusal + incident history); update the "how it works" diagram (registry signs a receipt, car stores it); print the pinned registry fingerprint. Strip any absolute home paths.
- [ ] **Step 3:** Sanity-check any commands shown in the docs actually run; **commit**.

---

## Task 8 (live, same day — hardware-gated): Pi ↔ registry run, wrong-key run, rollback/fork demo + M10 with the bundle

> Runs on the Pi; not part of `make host-test`. Do after Tasks 1–7 are green offline. Needs the Pi + a registry process, **not** the IMU mount.

**Files:**
- Modify: `include/odo_dcmd.h` (`struct odo_anchor` carries the fixed 200-byte receipt; devctl rejects any other size), `src/odo_uplink.c` (parse `receipt` from the reply, pass bytes via `DCMD_ODO_ANCHOR`; stays read-only), `src/odo_notary.c` (RM: pass bytes to `cp_notary_anchored`; load the pinned key from a root-owned 0444 file under `/data/cp`; export the sidecar read-only via `/dev/odo`), `scripts/cp-setup.sh` (install the pinned key), `tools/fault-registry.py` (new, test/demo-only: issues wrong-key receipts for Step 3; clearly labelled, never the real registry)

- [ ] **Step 1:** Build QNX via `scripts/build.sh`; confirm clean compile of the new devctl payload and RM paths.
- [ ] **Step 2:** Real Pi ↔ registry run with receipts; save chain export + `.receipts` + `.statement` to `results/`; `cp-certificate.py --registry-pub examples/registry.pub ...` shows per-anchor "receipt verified" with the registry fingerprint.
- [ ] **Step 3:** One run with a receipt deliberately signed by a wrong key, produced by a **separate** `tools/fault-registry.py` (or a fixture), **never** a flag on the real `cp-registry.py` → `CP_RECEIPT_REJECTED` in the chain + exact errno to the uplink; save to `results/`.
- [ ] **Step 4:** Durability — a power-pull between the sidecar fsync and the `ANCHORED` leaves an orphan receipt and no dangling anchor (fold into the next M7-style run); save to `results/`.
- [ ] **Step 5:** Re-run the rollback/fork demo and M10 (full card-image restore) with the bundle so OK/ROLLBACK/FORK are provable from (export, bundle, pinned key) alone; save bundles + verdicts to `results/`.
- [ ] **Step 6:** Commit the QNX + setup changes and the `results/` artifacts.

---

## Self-review notes

- **Spec coverage:** §1 flag/type → Task 1; §2/§2b encodings → Task 2; §3 registry → Task 4; §4 notary/RM → Task 3 (host-testable core) + Task 8 (QNX glue); §5 ticks readers → Task 1 (verifier) + Task 3 (resume); §6 verifier → Task 5; §7 pinned key inputs → Tasks 5/6; §8 docs → Task 7. The five approved additions: replay/max-age → Tasks 2/5/6; verbatim bytes → Tasks 1/2; duplicate → Task 5; incident history → Tasks 2/4/5/6; re-enroll → Task 4.
- **Type consistency:** `cp_notary_anchored(entry,len)` is defined in Task 3 and consumed by Task 8; the receipt entry is 200 B everywhere (`CP_RECEIPT_ENTRY_SIZE`); `verify_anchors` is defined in Task 5 and consumed by Task 6.
- **Proportion:** the plan pins signatures, layouts, and test names; bodies are left to the builder.
- **Known builder call surfaced:** Task 3 Step 4 flags that the commitment must be set **before** signing (an `emit_full` variant), since a signed record cannot be edited after `cp_chain_append`.
- **Nine review fixes folded in (2026-12-11):** (1) test fixture key `tools/fixtures/test-registry.seed` separate from `examples/registry.pub`, with a `!=` assertion (Tasks 2/4); (2) idempotent retry (Task 3); (3) receipt-required reason 6 when a key is pinned, legacy only when unpinned (Tasks 1/3); (4) clock-skew verdict + `--future-tolerance` (Task 5); (5) orphan-receipt verdict (Task 5); (6) separate rejection rate-limit window/counter, never crossing tamper (Task 3); (7) `cp_sidecar_append` fsyncs the parent dir on create (Task 3); (8) malformed-sidecar/duplicate+swapped/max-age tests placed under Task 5; (9) wrong-key receipts come from a separate `tools/fault-registry.py` (Task 8).
