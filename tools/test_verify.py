"""Tests for cpchain.py / cp-verify.py. Chains are built here with PyNaCl,
independently of the C code; the C demo chain (build/host/demo.bin) is checked
too when present."""
import os
import struct
import subprocess
import sys
import unittest

from nacl.signing import SigningKey

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import cpchain as cc  # noqa: E402

SK = SigningKey(bytes(range(32)))
PK = bytes(SK.verify_key)
DEV = cc.device_id_for("TEST-VIN-1")


def body(rtype, seq, boot, mono, ta, tb, dist, dist_b, aux=0, aux2=0, flags=0, prev=bytes(32),
         version=2, tail=None):
    if tail is None:
        tail = DEV if version == 2 else bytes(16)
    return struct.pack(cc.BODY_FMT, cc.REC_MAGIC, version, rtype, seq, boot, mono, ta, tb,
                       dist, dist_b, -1, flags, aux, aux2, prev, tail)


def build(specs, sk=SigningKey(bytes(range(32))), version=2, header_key=None):
    """specs: list of dicts of body() kwargs (seq/prev optional). Returns export bytes."""
    pk = bytes(sk.verify_key)
    out = bytearray(cc.EXPORT_MAGIC + (header_key or pk))
    prev = pk if version == 2 else bytes(32)
    for i, s in enumerate(specs):
        kw = {k: v for k, v in s.items() if k not in ("seq", "prev")}
        kw.setdefault("version", version)
        b = body(seq=s.get("seq", i), prev=s.get("prev", prev), **kw)
        out += b + sk.sign(b).signature
        prev = cc.rec_hash(b)
    return bytes(out)


def good(n=5):
    r = [dict(rtype=1, boot=1, mono=1, ta=0, tb=0, dist=0, dist_b=0, aux2=500000)]
    for k in range(1, n):
        r.append(dict(rtype=2, boot=1, mono=1 + k, ta=k * 10, tb=k * 10, dist=k * 5000, dist_b=k * 5000))
    return r


class VerifyTests(unittest.TestCase):
    def bad(self, data, index, text, pk=PK, kind=None):
        with self.assertRaises(cc.ChainError) as cm:
            cc.verify_export(data, pk)
        self.assertEqual(cm.exception.index, index, str(cm.exception))
        self.assertIn(text, str(cm.exception))
        if kind:
            self.assertEqual(cm.exception.kind, kind)

    def test_device_id_vector(self):
        # Same vector as host/test_chain.c (C and Python must agree byte for byte).
        self.assertEqual(cc.device_id_for("CLOCKPROOF-DEMO-0001").hex(), "50919236885f866dc87b144f46db95ad")

    def test_good_v2(self):
        recs, warn, key = cc.verify_export(build(good()), PK)
        self.assertEqual(len(recs), 5)
        self.assertEqual(warn, [])
        self.assertEqual(recs[0]["device_id"], DEV)

    def test_self_named_key(self):
        recs, warn, key = cc.verify_export(build(good()), None)
        self.assertEqual(key, PK)
        self.assertTrue(any("self-consistent" in w for w in warn))

    def test_v1_still_explained(self):
        recs, warn, _ = cc.verify_export(build(good(), version=1), PK)
        self.assertEqual(recs[0]["version"], 1)
        self.assertTrue(any("format v1" in w for w in warn))
        # v1 needs an explicit key: GENESIS doesn't name one.
        with self.assertRaises(cc.ChainError):
            cc.verify_export(build(good(), version=1), None)
        # v2-only types are not allowed in v1.
        s = good()
        s.append(dict(rtype=13, boot=1, mono=9, ta=40, tb=40, dist=20000, dist_b=20000, aux2=2))
        self.bad(build(s, version=1), 5, "unknown record type 13")

    def test_mixed_versions(self):
        s = good()
        s[2]["version"] = 1
        s[2]["tail"] = bytes(16)
        self.bad(build(s), 2, "format version changes")

    def test_wrong_key(self):
        other = SigningKey(bytes(32))
        self.bad(build(good(), other), 0, "signature invalid", kind="SIGNATURE")
        # A chain signed by `other` that is checked against PK.
        with self.assertRaises(cc.ChainError):
            cc.verify_export(build(good()), bytes(other.verify_key))

    def test_genesis_names_other_key(self):
        s = good()
        s[0]["prev"] = bytes(SigningKey(bytes(32)).verify_key)
        self.bad(build(s), 0, "GENESIS names a different public key", kind="KEY")

    def test_device_id_rules(self):
        s = good()
        s[3]["tail"] = cc.device_id_for("OTHER")
        self.bad(build(s), 3, "device ID changes")
        s = good()
        s[0]["tail"] = bytes(16)
        self.bad(build(s), 0, "device ID is zero")

    def test_flip_any_body_byte(self):
        data = bytearray(build(good()))
        data[cc.HDR + 2 * cc.REC + 48] ^= 1
        self.bad(bytes(data), 2, "signature invalid")

    def test_resigned_rollback(self):
        s = good()
        s[3]["dist"] = 1000
        self.bad(build(s), 3, "odometer went backwards")

    def test_deleted_record(self):
        data = build(good())
        cut = data[:cc.HDR + 2 * cc.REC] + data[cc.HDR + 3 * cc.REC:]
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
        cc.verify_export(build(s), PK)
        s[5]["aux2"] = 3
        self.bad(build(s), 5, "points at seq 3")
        s = good() + [dict(rtype=2, boot=3, mono=1, ta=0, tb=0, dist=20000, dist_b=20000)]
        self.bad(build(s), 5, "boot_id jumped")
        s = good() + [dict(rtype=5, boot=1, mono=9, ta=40, tb=40, dist=20000, dist_b=20000, aux2=4)]
        self.bad(build(s), 5, "without a new boot_id")

    def test_ticks_backwards_needs_counter_reset(self):
        s = good()
        s[3]["ta"] = 5
        self.bad(build(s), 3, "without COUNTER_RESET")
        s[3]["rtype"] = 14  # COUNTER_RESET: allowed, odometer still monotonic
        s[3]["aux"] = 1
        s[4]["ta"] = 15
        s[4]["tb"] = 40
        cc.verify_export(build(s), PK)

    def test_anchored_rules(self):
        s = good() + [dict(rtype=13, boot=1, mono=9, ta=40, tb=40, dist=20000, dist_b=20000, aux=1700000000, aux2=3)]
        recs, _, _ = cc.verify_export(build(s), PK)
        self.assertIn("acknowledged up to seq 3", cc.describe(recs[5]))
        s.append(dict(rtype=13, boot=1, mono=10, ta=40, tb=40, dist=20000, dist_b=20000, aux2=3))
        self.bad(build(s), 6, "does not advance")
        s[6]["aux2"] = 6
        self.bad(build(s), 6, "not an earlier record")

    def test_flagged_anchor_ticks_are_not_monotonic_checked(self):
        # A receipt-flagged ANCHORED carries a 16-byte commitment in ticks_a/ticks_b, not counts.
        s = good() + [
            dict(rtype=13, boot=1, mono=9, ta=0x0102030405060708, tb=0x0001020304050607, dist=20000,
                 dist_b=20000, aux=1700000000, aux2=3, flags=cc.FLAG_RECEIPT),
            dict(rtype=2, boot=1, mono=10, ta=50, tb=50, dist=25000, dist_b=25000),
        ]
        s[5]["ta"], s[5]["tb"] = 1, 2  # below the last real ticks (40, 40)
        recs, _, _ = cc.verify_export(build(s), PK)
        self.assertEqual(len(recs), 7)
        # the record after it is still checked against the last REAL ticks
        s[6]["ta"] = 30
        self.bad(build(s), 6, "ticks_a went backwards")
        # an unflagged ANCHORED is still checked
        s[5]["flags"] = 0
        s[6]["ta"] = 50
        self.bad(build(s), 5, "ticks_a went backwards")

    def test_checker_resumed_from_flagged_anchor(self):
        s = good() + [
            dict(rtype=13, boot=1, mono=9, ta=0xffffffffffffffff, tb=0xffffffffffffffff, dist=20000,
                 dist_b=20000, aux2=3, flags=cc.FLAG_RECEIPT),
            dict(rtype=2, boot=1, mono=10, ta=50, tb=50, dist=25000, dist_b=25000),
            dict(rtype=2, boot=1, mono=11, ta=45, tb=60, dist=26000, dist_b=26000),
        ]
        _, raws = cc.split_export(build(s))
        parsed = []
        ck = cc.Checker(PK)
        for i, raw in enumerate(raws[:6]):
            parsed.append(ck.feed(raw, i))
        # resumed from the flagged anchor, with and without the carried context
        for strip in (False, True):
            anchor = dict(parsed[5])
            if strip:
                anchor.pop("_last_real_ticks")
            ck2 = cc.Checker(PK, prev=anchor)
            ck2.feed(raws[6], 6)  # 50 < commitment bytes, but fine as real ticks
        # monotonicity is still enforced from the carried real ticks
        ck3 = cc.Checker(PK, prev=parsed[5])
        ck3.feed(raws[6], 6)
        with self.assertRaises(cc.ChainError) as cm:
            ck3.feed(raws[7], 7)
        self.assertIn("ticks_a went backwards", str(cm.exception))
        ck4 = cc.Checker(PK, prev=parsed[4])
        self.assertEqual(ck4.last_real_ticks, (40, 40))

    def test_receipt_rejected_describes(self):
        s = good() + [dict(rtype=18, boot=1, mono=9, ta=40, tb=40, dist=20000, dist_b=20000, aux=2, aux2=3)]
        recs, _, _ = cc.verify_export(build(s), PK)
        self.assertEqual(recs[5]["name"], "RECEIPT_REJECTED")
        d = cc.describe(recs[5])
        self.assertIn("wrong key_id", d)
        self.assertIn("seq 3", d)

    def test_tamper_errno_is_reported_not_assumed(self):
        s = good() + [dict(rtype=7, boot=1, mono=9, ta=40, tb=40, dist=20000, dist_b=20000,
                           aux=77, aux2=1001 | (2 << 32) | (13 << 48))]
        recs, _, _ = cc.verify_export(build(s), PK)
        self.assertIn("EACCES", cc.describe(recs[5]))
        self.assertNotIn("EPERM", cc.describe(recs[5]))

    def test_first_must_be_genesis(self):
        s = good()
        s[0]["rtype"] = 2
        self.bad(build(s), 0, "GENESIS")

    def test_unknown_flags(self):
        s = good()
        s[1]["flags"] = 0x80
        self.bad(build(s), 1, "flag")

    def test_cli_exit_codes(self):
        tmp = os.path.join(HERE, "..", "build", "test-cli")
        os.makedirs(tmp, exist_ok=True)
        chain, key = os.path.join(tmp, "c.bin"), os.path.join(tmp, "k.pub")
        with open(chain, "wb") as f:
            f.write(build(good()))
        with open(key, "wb") as f:
            f.write(PK)
        cli = [sys.executable, os.path.join(HERE, "cp-verify.py")]
        self.assertEqual(subprocess.run(cli + [chain, key, "--no-colour"], capture_output=True).returncode, 0)
        self.assertEqual(subprocess.run(cli + [chain, key, "--tamper-demo"], capture_output=True).returncode, 1)

    @unittest.skipUnless(os.path.exists(os.path.join(HERE, "..", "build/host/demo.bin")), "run make host-test")
    def test_c_demo_chain(self):
        root = os.path.join(HERE, "..", "build/host")
        with open(os.path.join(root, "demo.bin"), "rb") as f:
            data = f.read()
        with open(os.path.join(root, "demo/key.pub"), "rb") as f:
            pk = f.read()
        recs, warn, _ = cc.verify_export(data, pk)
        names = [r["name"] for r in recs]
        for n in ("GENESIS", "TAMPER_ATTEMPT", "BLOCKER_SUSPECT", "BLOCKER_CLEAR",
                  "SHUTDOWN", "BOOT", "POWERLOSS", "GAP", "RESUME"):
            self.assertIn(n, names)
        self.assertEqual(warn, [])
        self.assertEqual(recs[0]["version"], 2)
        self.assertEqual(recs[0]["device_id"], cc.device_id_for("CLOCKPROOF-DEMO-0001"))

    @unittest.skipUnless(os.path.exists(os.path.join(HERE, "..", "build/host/notary-demo.bin")), "run make host-test")
    def test_c_notary_demo_chain(self):
        """The notary core's demo run: every rule's records, verified independently."""
        root = os.path.join(HERE, "..", "build/host")
        with open(os.path.join(root, "notary-demo.bin"), "rb") as f:
            data = f.read()
        with open(os.path.join(root, "notary-demo/key.pub"), "rb") as f:
            pk = f.read()
        recs, warn, _ = cc.verify_export(data, pk)
        self.assertEqual(warn, [])
        names = {r["name"] for r in recs}
        # every record type appears (RECEIPT_REJECTED is emitted by the notary only once receipts land)
        self.assertEqual(names, set(cc.TYPES.values()) - {"RECEIPT_REJECTED"})
        self.assertEqual(recs[0]["device_id"], cc.device_id_for("CLOCKPROOF-DEMO-0001"))
        tamper = next(r for r in recs if r["name"] == "TAMPER_ATTEMPT")
        self.assertIn("EPERM", cc.describe(tamper))  # the demo stores errno 1; QNX names it EPERM
        self.assertGreater(cc.uncounted_mm(recs), 0)


if __name__ == "__main__":
    unittest.main()
