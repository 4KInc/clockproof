# Example chain — verify Clockproof yourself, no hardware

`chain.bin` is a small Clockproof chain export you can check with the verifier on any
machine with Python 3 and PyNaCl. It is **synthetic and signed with a throwaway demo
key** (see `make_demo_chain.py`), not the key of any real device, and it carries an
example-only device identity. It exists so the format and the verifier can be exercised
without a Pi.

- `chain.bin` — the chain export (`CLKPRF01` + 32-byte public key + 14 signed records).
- `chain.pub` — the demo public key, as hex, for an independently-trusted check.
- `make_demo_chain.py` — regenerates both, deterministically (same bytes each run).

## Verify it

```
tools/cp-verify.py examples/chain.bin examples/chain.pub
```

Expected (exit code 0):

```
   seq  boot       km (A)       km (B)  event
     0     1        0.000        0.000  GENESIS           calibration 5000 um/tick
     3     1        1.000        1.000  TAMPER_ATTEMPT    pid 4242 uid 1000 tried open for write: refused with EPERM
     5     1        1.500        1.500  BLOCKER_SUSPECT   A stopped, B moving; >= 0.0 m driven, not counted
     7     1        1.500        1.600  BLOCKER_CLEAR     episode over; 100.0 m driven, not counted
     8     2        1.500        1.600  POWERLOSS         previous boot ended without SHUTDOWN (last seq 7)
    10     2        1.600        1.700  ANCHORED          registry acknowledged up to seq 9 (registry time 1765540800, as reported)
    11     2        1.600        1.700  SHUTDOWN
    12     3        1.600        1.700  BOOT              clean start after SHUTDOWN at seq 11
    13     3        1.650        1.750  CHECKPOINT

format v2, records 14, boots 3, odometer 1.650 km
device 8946bfafbfab925f65258f4c1b435591
witness B is 100.0 m ahead of the odometer
events: ANCHORED 1, BLOCKER_CLEAR 1, BLOCKER_SUSPECT 1, BOOT 1, GENESIS 1, POWERLOSS 1, SHUTDOWN 1, TAMPER_ATTEMPT 1
key c796:6579:427f:d5fa:422f:d83d:8e97:fa33
CHAIN OK: 14 records, every link and signature verified
```

The default view shows events plus the final record; `--all` lists the CHECKPOINT
records too, and `--json` prints a machine-readable result.

The story the records tell: the car drives to 1.0 km; a rollback **write is refused and
signed** (TAMPER_ATTEMPT, EPERM); a **mileage blocker** freezes sensor A while witness B
keeps counting, so B ends 100 m ahead of the odometer; the **power is pulled** and the
chain resumes with a POWERLOSS pointing at the last durable record; the **registry
anchors** it; then a clean SHUTDOWN and BOOT.

## See a forgery caught

```
tools/cp-verify.py examples/chain.bin examples/chain.pub --tamper-demo
```

This flips one bit of a mileage value in the middle of the chain and verifies the
altered copy. It fails at that record (exit code 1):

```
tamper demo: flipped the low bit of dist_mm in record 7 (file offset 1432)

CHAIN INVALID: record 7: signature invalid
```

## Check against no key (version-2 self-consistency)

```
tools/cp-verify.py examples/chain.bin
```

A v2 chain names its own key in GENESIS, so this still checks every link and signature —
but it only proves the chain is self-consistent, not that the key belongs to a known
device. The verifier says so in a warning. To trust the key, pass `chain.pub` (above) or
enroll the chain in a registry.

registry.pub: the registry's 32-byte raw ed25519 public key (public, safe to commit). Its secret
lives only in the operator's registry data dir (registry.key, 0600, not in this repo). Production
deployments run their own `cp-registry.py keygen` and publish their own key.
