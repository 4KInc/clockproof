#!/usr/bin/env python3
"""Generate the example Clockproof chain in examples/ (chain.bin + chain.pub).

This chain is SYNTHETIC and signed with a throwaway demo key generated here, NOT
the key of any real device. It exists so anyone can run the verifier without
hardware:

    tools/cp-verify.py examples/chain.bin examples/chain.pub
    tools/cp-verify.py examples/chain.bin examples/chain.pub --tamper-demo

It is built through the same format rules as a real export (docs/FORMAT.md), using
cpchain.py's constants. Re-running reproduces the identical bytes (fixed demo seed).

The records tell one honest story: the car drives, a rollback write is refused and
signed, a mileage blocker freezes sensor A while witness B keeps counting, the power
is pulled and the chain resumes with a POWERLOSS, the registry anchors it, then a
clean shutdown and restart.
"""
import hashlib
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))
import cpchain as cc  # noqa: E402
from nacl.signing import SigningKey  # noqa: E402

# Throwaway demo key, deterministic so the committed bytes are stable. NOT a device key.
DEMO_SEED = hashlib.blake2b(b"clockproof example demo key, not a real device", digest_size=32).digest()
SK = SigningKey(DEMO_SEED)
PK = bytes(SK.verify_key)
DEV = cc.device_id_for("CLOCKPROOF-EXAMPLE-CHAIN")  # example-only VIN, distinct from any real device
UM_PER_TICK = 5000  # 5 mm per tick; ticks shown = dist_mm / 5


def tamper_aux2(uid, path, err):
    return (uid & 0xffffffff) | ((path & 0xffff) << 32) | ((err & 0xffff) << 48)


# One row per record. dist/dist_b are millimetres; ticks are derived to stay consistent.
# (type, boot, dist_mm, dist_b_mm, aux, aux2, flags)
ROWS = [
    (1,  1,       0,       0, 0, UM_PER_TICK, 0),                  # GENESIS: calibration
    (2,  1,  500000,  500000, 0, 0, 0),                           # CHECKPOINT 0.5 km
    (2,  1, 1000000, 1000000, 0, 0, 0),                           # CHECKPOINT 1.0 km
    (7,  1, 1000000, 1000000, 4242, tamper_aux2(1000, 1, 1), 0),  # TAMPER: uid 1000 open-for-write -> EPERM
    (2,  1, 1500000, 1500000, 0, 0, 0),                           # CHECKPOINT 1.5 km
    (8,  1, 1500000, 1500000, 1, 0, 1),                           # BLOCKER_SUSPECT: A stopped, B moving
    (2,  1, 1500000, 1600000, 0, 0, 1),                           # CHECKPOINT: B +100 m, A frozen
    (12, 1, 1500000, 1600000, 1, 100000, 0),                      # BLOCKER_CLEAR: 100 m not counted
    (5,  2, 1500000, 1600000, 0, 7, 0),                           # POWERLOSS: prev boot, last durable seq 7
    (2,  2, 1600000, 1700000, 0, 0, 0),                           # CHECKPOINT: both +100 m
    (13, 2, 1600000, 1700000, 1765540800, 9, 0),                  # ANCHORED: registry acked up to seq 9
    (6,  2, 1600000, 1700000, 0, 0, 0),                           # SHUTDOWN (clean)
    (11, 3, 1600000, 1700000, 0, 11, 0),                          # BOOT: clean start after SHUTDOWN seq 11
    (2,  3, 1650000, 1750000, 0, 0, 0),                           # CHECKPOINT after restart
]


def main():
    out = bytearray(cc.EXPORT_MAGIC + PK)
    prev_hash = PK          # v2 GENESIS names the key in prev_hash
    mono = 0
    for seq, (rtype, boot, dist, dist_b, aux, aux2, flags) in enumerate(ROWS):
        mono += 60_000_000_000          # 60 s between records (resets don't matter across boots)
        ta, tb = dist // 5, dist_b // 5
        body = struct.pack(cc.BODY_FMT, cc.REC_MAGIC, 2, rtype, seq, boot, mono, ta, tb,
                           dist, dist_b, -1, flags, aux, aux2, prev_hash, DEV)
        out += body + SK.sign(body).signature
        prev_hash = cc.rec_hash(body)

    data = bytes(out)
    # Self-check before writing: it must verify against the demo key, with no warnings.
    recs, warnings, _ = cc.verify_export(data, PK)
    assert not warnings, warnings
    assert len(recs) == len(ROWS)

    with open(os.path.join(HERE, "chain.bin"), "wb") as f:
        f.write(data)
    with open(os.path.join(HERE, "chain.pub"), "w") as f:
        f.write(PK.hex() + "\n")
    print("wrote chain.bin (%d bytes, %d records) and chain.pub" % (len(data), len(recs)))
    print("demo key fingerprint:", cc.fingerprint(PK))


if __name__ == "__main__":
    main()
