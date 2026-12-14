"""Tests for cpchain.py / cp-verify.py. Chains are built here with PyNaCl,
independently of the C code; the C demo chain (build/host/demo.bin) is checked
too when present."""
import json
import os
import struct
import subprocess
import sys
import time
import unittest

from nacl.signing import SigningKey

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import cpchain as cc  # noqa: E402
import cpreceipt as cr  # noqa: E402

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
        # every record type appears
        self.assertEqual(names, set(cc.TYPES.values()))
        self.assertEqual(recs[0]["device_id"], cc.device_id_for("CLOCKPROOF-DEMO-0001"))
        tamper = next(r for r in recs if r["name"] == "TAMPER_ATTEMPT")
        self.assertIn("EPERM", cc.describe(tamper))  # the demo stores errno 1; QNX names it EPERM
        self.assertGreater(cc.uncounted_mm(recs), 0)


with open(os.path.join(HERE, "fixtures", "test-registry.seed"), "rb") as _f:
    REG_SK = SigningKey(_f.read())
REG_PK = bytes(REG_SK.verify_key)
NOW = 1_800_000_000


class AnchorVerdictTests(unittest.TestCase):
    """cc.verify_anchors: per-anchor verdicts and the head statement."""

    @staticmethod
    def head_rec(seq=3):
        recs, _, _ = cc.verify_export(build(good()), PK)
        return recs[seq]

    def entry(self, seq=3, sk=REG_SK, **over):
        R = cr.pack_receipt(dict(status=0, anchored_seq=seq, recv_time=NOW,
                                 km_a_mm=self.head_rec(seq)["dist_mm"], km_b_mm=self.head_rec(seq)["dist_b_mm"],
                                 device_id=DEV, head_hash=self.head_rec(seq)["hash"],
                                 key_id=cr.regkey_id(bytes(sk.verify_key)), **{}) | over)
        return R + cr.sign_receipt(sk, R) + bytes(sk.verify_key)

    @staticmethod
    def anchor(entry, aux2=3, flags=cc.FLAG_RECEIPT, mono=9, dist=20000, commitment=None):
        c = commitment if commitment is not None else cr.commit(entry[:cr.RECEIPT_SIZE])
        ta, tb = struct.unpack("<QQ", c)
        return dict(rtype=13, boot=1, mono=mono, ta=ta, tb=tb, dist=dist, dist_b=dist, aux=NOW, aux2=aux2,
                    flags=flags)

    def chain(self, *anchors):
        recs, _, _ = cc.verify_export(build(good() + list(anchors)), PK)
        return recs

    def verdicts(self, recs, entries, pub=REG_PK, **kw):
        res = cc.verify_anchors(recs, b"".join(entries), None, pub, 86400, NOW, 300, **kw)
        return [a["verdict"] for a in res["anchors"]], res

    def test_valid(self):
        e = self.entry()
        v, res = self.verdicts(self.chain(self.anchor(e)), [e])
        self.assertEqual(v, ["VERIFIED"])
        self.assertEqual(res["overall"], "VERIFIED")

    def test_no_registry_key(self):
        e = self.entry()
        v, res = self.verdicts(self.chain(self.anchor(e)), [e], pub=None)
        self.assertEqual(v, ["not verified (no registry key)"])
        self.assertEqual(res["overall"], "not verified (no registry key)")

    def test_field_mismatch(self):
        e = self.entry(km_a_mm=1)  # validly signed, but not what the chain says
        v, res = self.verdicts(self.chain(self.anchor(e)), [e])
        self.assertEqual(v, ["field mismatch"])
        e = self.entry(head_hash=bytes(32))
        self.assertEqual(self.verdicts(self.chain(self.anchor(e)), [e])[0], ["field mismatch"])
        # the flagged ANCHORED's own dist is NOT what the receipt binds
        e = self.entry()
        self.assertEqual(self.verdicts(self.chain(self.anchor(e, dist=99999)), [e])[0], ["VERIFIED"])

    def test_wrong_key(self):
        other = SigningKey(bytes(range(100, 132)))
        e = self.entry(sk=other)
        v, res = self.verdicts(self.chain(self.anchor(e)), [e])
        self.assertEqual(v, ["wrong key"])
        d = res["anchors"][0]["detail"]
        self.assertEqual(d["pinned_fingerprint"], cc.fingerprint(REG_PK))
        self.assertEqual(d["receipt_pubkey_fingerprint"], cc.fingerprint(bytes(other.verify_key)))
        # right signature, wrong key_id inside
        e = self.entry(key_id=bytes(16))
        self.assertEqual(self.verdicts(self.chain(self.anchor(e)), [e])[0], ["wrong key"])

    def test_missing_receipt(self):
        e = self.entry()
        self.assertEqual(self.verdicts(self.chain(self.anchor(e)), [])[0], ["missing receipt"])

    def test_swapped_receipt(self):
        # a valid receipt for seq 2, committed by an anchor that names seq 3
        e = self.entry(seq=2)
        v, res = self.verdicts(self.chain(self.anchor(e, aux2=3)), [e])
        self.assertEqual(v, ["swapped receipt"])

    def test_receipt_hash_mismatch(self):
        e = self.entry()
        wrong = bytes(range(16))
        v, res = self.verdicts(self.chain(self.anchor(e, commitment=wrong)), [e])
        self.assertEqual(v, ["receipt hash mismatch"])
        self.assertNotEqual(res["overall"], "VERIFIED")

    def test_downgrade(self):
        e = self.entry()
        recs = self.chain(self.anchor(e), dict(rtype=13, boot=1, mono=10, ta=40, tb=40, dist=21000,
                                               dist_b=21000, aux=NOW, aux2=4))
        v, res = self.verdicts(recs, [e])
        self.assertEqual(v, ["VERIFIED", "anchor without receipt after receipts began"])
        self.assertEqual(res["overall"], "anchor without receipt after receipts began")

    def test_unsigned_chain(self):
        recs = self.chain(dict(rtype=13, boot=1, mono=9, ta=40, tb=40, dist=20000, dist_b=20000,
                               aux=NOW, aux2=3))
        v, res = self.verdicts(recs, [])
        self.assertEqual(v, ["anchor, no receipt (unsigned)"])
        self.assertEqual(res["overall"], "anchor, no receipt (unsigned)")

    def test_duplicate_and_swapped_in_one_bundle(self):
        # a retried upload: the same head receipted twice (different recv_time), plus a later head.
        # The chain can only name a seq once (it must advance), so the second same-seq receipt is the
        # true surplus.
        e1, e2 = self.entry(), self.entry(seq=4)
        surplus = self.entry(recv_time=NOW + 2)
        recs = self.chain(self.anchor(e1), self.anchor(e2, aux2=4, mono=10, dist=21000))
        v, res = self.verdicts(recs, [e1, e2, surplus])
        self.assertEqual(v, ["VERIFIED", "VERIFIED", "duplicate receipt (harmless)"])
        self.assertEqual(res["overall"], "VERIFIED")

    def test_orphan(self):
        e, orphan = self.entry(), self.entry(seq=2)
        v, res = self.verdicts(self.chain(self.anchor(e)), [orphan, e])
        self.assertEqual(sorted(v), ["VERIFIED", "orphan receipt (harmless)"])
        self.assertEqual(res["overall"], "VERIFIED")

    def test_malformed_sidecar(self):
        e = self.entry()
        recs = self.chain(self.anchor(e))
        for blob in (e[:-1], e + b"\0", e[:100]):
            with self.assertRaises(cc.ReceiptError):
                cc.verify_anchors(recs, blob, None, REG_PK, 86400, NOW, 300)

    # head statement
    def stmt(self, seq=4, sk=REG_SK, issued=NOW, **over):
        h = self.head_rec(seq)
        s = dict(device_id=DEV, anchored_seq=seq, head_hash=h["hash"], km_a_mm=h["dist_mm"],
                 km_b_mm=h["dist_b_mm"], issued_time=issued, rollback_count=0, fork_count=0,
                 latest_incident_time=0, key_id=cr.regkey_id(bytes(sk.verify_key)))
        s.update(over)
        S = cr.pack_statement(s)
        return S + cr.sign_statement(sk, S)

    def verdict(self, recs, st, now=NOW, max_age=86400, tol=300, pub=REG_PK):
        return cc.verify_anchors(recs, b"", st, pub, max_age, now, tol)

    def test_statement_ok_and_incidents(self):
        recs = self.chain()
        res = self.verdict(recs, self.stmt(rollback_count=2, fork_count=1, latest_incident_time=1234))
        self.assertEqual(res["statement"]["verdict"], "OK")
        self.assertEqual(res["statement"]["issued_time"], NOW)
        self.assertEqual(res["incidents"], dict(rollback_count=2, fork_count=1, latest_incident_time=1234,
                                                issued_time=NOW))
        self.assertEqual(res["overall"], "no anchors")

    def test_statement_rollback(self):
        recs = self.chain()  # head seq 4
        res = self.verdict(recs, self.stmt(seq=4, anchored_seq=9))
        self.assertEqual(res["statement"]["verdict"], "ROLLBACK")
        res = self.verdict(recs, self.stmt(seq=4, km_a_mm=10**9))
        self.assertEqual(res["statement"]["verdict"], "ROLLBACK")

    def test_statement_fork(self):
        res = self.verdict(self.chain(), self.stmt(head_hash=bytes(32)))
        self.assertEqual(res["statement"]["verdict"], "FORK")

    def test_statement_wrong_key_and_tampered(self):
        recs = self.chain()
        other = SigningKey(bytes(range(100, 132)))
        self.assertEqual(self.verdict(recs, self.stmt(sk=other))["statement"]["verdict"], "wrong key")
        st = bytearray(self.stmt())
        st[60] ^= 1
        self.assertEqual(self.verdict(recs, bytes(st))["statement"]["verdict"], "wrong key")
        with self.assertRaises(cc.ReceiptError):
            self.verdict(recs, bytes(st[:-1]))

    def test_statement_staleness_boundary(self):
        recs = self.chain()
        age = 3600
        st = self.stmt(issued=NOW - age)
        self.assertEqual(self.verdict(recs, st, max_age=age)["statement"]["verdict"], "OK")
        self.assertFalse(self.verdict(recs, st, max_age=age)["stale"])
        res = self.verdict(recs, st, max_age=age - 1)
        self.assertEqual(res["statement"]["verdict"], "STALE STATEMENT")
        self.assertTrue(res["stale"])

    def test_statement_clock_skew(self):
        recs = self.chain()
        self.assertEqual(self.verdict(recs, self.stmt(issued=NOW + 300))["statement"]["verdict"], "OK")
        self.assertEqual(self.verdict(recs, self.stmt(issued=NOW + 301))["statement"]["verdict"], "CLOCK SKEW")


def put(path, data):
    with open(path, "wb") as f:
        f.write(data)


class VerifyCliRegistryTests(unittest.TestCase):
    def test_cli(self):
        tmp = os.path.join(HERE, "..", "build", "test-cli-reg")
        os.makedirs(tmp, exist_ok=True)
        t = AnchorVerdictTests()
        e = t.entry()
        paths = {n: os.path.join(tmp, n) for n in ("c.bin", "k.pub", "r.pub", "c.bin.receipts", "s.stmt")}
        put(paths["c.bin"], build(good() + [t.anchor(e)]))
        put(paths["k.pub"], PK)
        put(paths["r.pub"], REG_PK)
        put(paths["c.bin.receipts"], e)
        put(paths["s.stmt"], t.stmt(seq=3, issued=int(time.time()), rollback_count=1))
        cli = [sys.executable, os.path.join(HERE, "cp-verify.py"), paths["c.bin"], paths["k.pub"],
               "--no-colour", "--registry-pub", paths["r.pub"]]
        p = subprocess.run(cli + ["--statement", paths["s.stmt"]], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("VERIFIED", p.stdout)
        self.assertIn("registry state as of", p.stdout)
        self.assertIn("refused uploads: ROLLBACK 1", p.stdout)
        j = subprocess.run(cli + ["--json", "--statement", paths["s.stmt"]], capture_output=True, text=True)
        d = json.loads(j.stdout)
        self.assertEqual(d["overall"], "VERIFIED")
        self.assertEqual(d["incidents"]["rollback_count"], 1)
        # truncated sidecar: clean error, not a traceback, not a pass
        put(paths["c.bin.receipts"], e[:150])
        p = subprocess.run(cli, capture_output=True, text=True)
        self.assertEqual(p.returncode, 2)
        self.assertNotIn("Traceback", p.stderr)
        # no --registry-pub: the chain is still fine, anchors unsigned
        p = subprocess.run(cli[:5], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0)


if __name__ == "__main__":
    unittest.main()
