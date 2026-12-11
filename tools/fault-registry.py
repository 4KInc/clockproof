#!/usr/bin/env python3
"""TEST/DEMO-ONLY fault injector. This is NOT the registry.

Emits a receipt entry that is genuine in every respect (well-formed, self-consistent,
internally signed) except that it is signed by a key that is NOT the pinned registry
key. A verifier or notary with the real registry key pinned must therefore reject it.
The notary verifies the receipt signature against the pinned key, which a non-registry
key fails, so it records RECEIPT_REJECTED reason 1 ("bad signature"); reason 2 ("wrong
key_id") is reached only when a signature does verify under the pinned key but the
key_id field disagrees. The verifier reports "wrong key". It exists only so the live
receipt-rejection demo has something to reject.

The real registry is tools/cp-registry.py. This tool is deliberately separate from it
(never a flag on it), imports none of its code, never touches the registry secret key,
and generates its own throwaway key unless --wrong-key-seed is given.

    fault-registry.py --anchored-seq N --recv-time T --km-a-mm A --km-b-mm B \\
                      --device-id HEX32 --head-hash HEX64 \\
                      [--wrong-key-seed FILE] [--out FILE]

The anchor fields have the same meaning as in cp-registry.build_receipt: anchored_seq is
the anchor's seq, km_a_mm/km_b_mm its dist_mm/dist_b_mm, head_hash its record hash, and
device_id the 16-byte device id (32 hex chars). Only explicit fields are supported.

stdout: the 200-byte entry (R || sig || pub) as hex, the shape of a registry reply's
`receipt` field. --out also writes it as a raw 200-byte .receipts-style file.
stderr: a TEST/DEMO banner and the key_id and fingerprint used.
"""
import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import cpchain as cc  # noqa: E402
import cpreceipt as cr  # noqa: E402

BANNER = ("*** fault-registry: TEST/DEMO fault injector. Issues receipts under a NON-registry key.\n"
          "*** This is NOT the real registry (tools/cp-registry.py). Never use for real receipts.")


def hexarg(n):
    def conv(s):
        try:
            b = bytes.fromhex(s)
        except ValueError:
            raise argparse.ArgumentTypeError("not valid hex")
        if len(b) != n:
            raise argparse.ArgumentTypeError(f"must be {n} bytes ({2 * n} hex chars)")
        return b
    return conv


def wrong_key(seed_path):
    from nacl.signing import SigningKey
    if seed_path is None:
        return SigningKey.generate()
    with open(seed_path, "rb") as f:
        seed = f.read()
    if len(seed) != 32:
        raise SystemExit(f"{seed_path} is not a 32-byte ed25519 seed")
    return SigningKey(seed)


def build_entry(sk, anchored_seq, recv_time, km_a_mm, km_b_mm, device_id, head_hash):
    """R || sig || pub, mirroring cp-registry.build_receipt but under sk's own identity."""
    pub = bytes(sk.verify_key)
    R = cr.pack_receipt(dict(status=1, anchored_seq=anchored_seq, recv_time=recv_time, km_a_mm=km_a_mm,
                             km_b_mm=km_b_mm, device_id=device_id, head_hash=head_hash,
                             key_id=cr.regkey_id(pub)))
    return R + cr.sign_receipt(sk, R) + pub


def main(argv=None):
    ap = argparse.ArgumentParser(description="TEST/DEMO-ONLY: issue a receipt under a non-registry key.")
    ap.add_argument("--anchored-seq", type=int, required=True)
    ap.add_argument("--recv-time", type=int, required=True)
    ap.add_argument("--km-a-mm", type=int, required=True)
    ap.add_argument("--km-b-mm", type=int, required=True)
    ap.add_argument("--device-id", type=hexarg(16), required=True, help="32 hex chars")
    ap.add_argument("--head-hash", type=hexarg(32), required=True, help="64 hex chars")
    ap.add_argument("--wrong-key-seed", metavar="PATH", help="32-byte seed file (default: fresh random key)")
    ap.add_argument("--out", metavar="FILE", help="also write the raw 200-byte entry here")
    a = ap.parse_args(argv)

    print(BANNER, file=sys.stderr)
    sk = wrong_key(a.wrong_key_seed)
    entry = build_entry(sk, a.anchored_seq, a.recv_time, a.km_a_mm, a.km_b_mm, a.device_id, a.head_hash)
    pub = entry[cr.RECEIPT_SIZE + 64:]
    if a.out:
        with open(a.out, "wb") as f:
            f.write(entry)
    print(entry.hex())
    print(f"*** signed with key_id {cr.regkey_id(pub).hex()} fingerprint {cc.fingerprint(pub)}"
          " (NOT the pinned registry key)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
