"""Tests for cp-verify.py. Chains are built here with PyNaCl, independently of
the C code, and the C demo chain (build/host/demo.bin) is checked if present."""
import hashlib
import importlib.util
import os
import struct
import unittest

from nacl.signing import SigningKey

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("cpv", os.path.join(HERE, "cp-verify.py"))
cpv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cpv)

SK = SigningKey(bytes(range(32)))
PK = bytes(SK.verify_key)


def body(rtype, seq, boot, mono, ta, tb, dist, dist_b, aux=0, aux2=0, flags=0, prev=bytes(32)):
    return struct.pack(cpv.BODY_FMT, cpv.REC_MAGIC, 1, rtype, seq, boot, mono, ta, tb,
                       dist, dist_b, -1, flags, aux, aux2, prev, bytes(16))


def build(specs, sk=SK):
    """specs: list of dicts with body() kwargs except seq/prev. Returns export bytes."""
    out = bytearray(cpv.EXPORT_MAGIC + bytes(sk.verify_key))
    prev = bytes(32)
    for i, s in enumerate(specs):
        b = body(seq=s.get("seq", i), prev=s.get("prev", prev),
                 **{k: v for k, v in s.items() if k not in ("seq", "prev")})
        out += b + sk.sign(b).signature
        prev = hashlib.blake2b(b, digest_size=32).digest()
    return bytes(out)


def good():
    r = [dict(rtype=1, boot=1, mono=1, ta=0, tb=0, dist=0, dist_b=0, aux2=500000)]
    for k in range(1, 5):
        r.append(dict(rtype=2, boot=1, mono=1 + k, ta=k * 10, tb=k * 10, dist=k * 5000, dist_b=k * 5000))
    return r


class VerifyTests(unittest.TestCase):
    def bad(self, data, index, text, pk=PK):
        with self.assertRaises(cpv.ChainError) as cm:
            cpv.verify(data, pk)
        self.assertEqual(cm.exception.index, index, str(cm.exception))
        self.assertIn(text, str(cm.exception))

    def test_good(self):
        recs, warn = cpv.verify(build(good()), PK)
        self.assertEqual(len(recs), 5)
        self.assertEqual(warn, [])

    def test_wrong_key(self):
        other = SigningKey(bytes(32))
        self.bad(build(good(), other), 0, "signature invalid")
        # Trusted key differs from the embedded one: still checked against the trusted key.
        data = build(good())
        with self.assertRaises(cpv.ChainError):
            cpv.verify(data, bytes(other.verify_key))

    def test_flip_any_body_byte(self):
        data = bytearray(build(good()))
        off = cpv.HDR + 2 * cpv.REC + 48
        data[off] ^= 1
        self.bad(bytes(data), 2, "signature invalid")

    def test_resigned_rollback(self):
        # Even with the key, the odometer can't go backwards.
        s = good()
        s[3]["dist"] = 1000
        self.bad(build(s), 3, "odometer went backwards")

    def test_deleted_record(self):
        data = build(good())
        cut = data[:cpv.HDR + 2 * cpv.REC] + data[cpv.HDR + 3 * cpv.REC:]
        self.bad(cut, 2, "seq is 3")

    def test_partial(self):
        self.bad(build(good())[:-5], 4, "partial record")

    def test_reordered_prev_hash(self):
        s = good()
        s[2]["prev"] = bytes(32)
        self.bad(build(s), 2, "prev_hash")

    def test_boot_rules(self):
        s = good() + [dict(rtype=11, boot=2, mono=1, ta=0, tb=0, dist=20000, dist_b=20000, aux2=4)]
        self.bad(build(s), 5, "expected POWERLOSS")
        s[5]["rtype"] = 5
        cpv.verify(build(s), PK)
        s[5]["aux2"] = 3
        self.bad(build(s), 5, "points at seq 3")
        s = good() + [dict(rtype=2, boot=3, mono=1, ta=0, tb=0, dist=20000, dist_b=20000)]
        self.bad(build(s), 5, "boot_id jumped")
        s = good() + [dict(rtype=5, boot=1, mono=9, ta=40, tb=40, dist=20000, dist_b=20000, aux2=4)]
        self.bad(build(s), 5, "without a new boot_id")

    def test_ticks_backwards_in_boot(self):
        s = good()
        s[3]["ta"] = 5
        self.bad(build(s), 3, "ticks_a went backwards")

    def test_first_must_be_genesis(self):
        s = good()
        s[0]["rtype"] = 2
        self.bad(build(s), 0, "GENESIS")

    def test_unknown_flags(self):
        s = good()
        s[1]["flags"] = 0x80
        self.bad(build(s), 1, "flag")

    @unittest.skipUnless(os.path.exists(os.path.join(HERE, "..", "build/host/demo.bin")), "run make host-test")
    def test_c_demo_chain(self):
        root = os.path.join(HERE, "..", "build/host")
        with open(os.path.join(root, "demo.bin"), "rb") as f:
            data = f.read()
        with open(os.path.join(root, "demo/key.pub"), "rb") as f:
            pk = f.read()
        recs, warn = cpv.verify(data, pk)
        names = [r["name"] for r in recs]
        for n in ("GENESIS", "TAMPER_ATTEMPT", "BLOCKER_SUSPECT", "BLOCKER_CLEAR",
                  "SHUTDOWN", "BOOT", "POWERLOSS", "GAP", "RESUME"):
            self.assertIn(n, names)
        self.assertEqual(warn, [])


if __name__ == "__main__":
    unittest.main()
