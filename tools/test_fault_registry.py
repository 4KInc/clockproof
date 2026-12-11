"""Tests for tools/fault-registry.py, the TEST/DEMO-ONLY wrong-key receipt injector."""
import contextlib
import importlib.util
import io
import os
import struct
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import cpchain as cc  # noqa: E402
import cpreceipt as cr  # noqa: E402
from test_verify import DEV, PK, build, good  # noqa: E402

spec = importlib.util.spec_from_file_location("faultreg", os.path.join(HERE, "fault-registry.py"))
fr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fr)

SEED = os.path.join(HERE, "fixtures", "test-registry.seed")
with open(os.path.join(ROOT, "examples", "registry.pub"), "rb") as _f:
    PINNED = _f.read()
NOW = 1_800_000_000


def head_rec(seq=3):
    recs, _, _ = cc.verify_export(build(good()), PK)
    return recs[seq]


def args(*extra):
    h = head_rec()
    return ["--anchored-seq", "3", "--recv-time", str(NOW), "--km-a-mm", str(h["dist_mm"]),
            "--km-b-mm", str(h["dist_b_mm"]), "--device-id", DEV.hex(), "--head-hash", h["hash"].hex(),
            *extra]


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = fr.main(argv)
    return rc, out.getvalue(), err.getvalue()


class FaultRegistryTests(unittest.TestCase):
    def test_entry_is_genuine_receipt_under_wrong_key(self):
        rc, out, err = run(args())
        self.assertEqual(rc, 0)
        e = bytes.fromhex(out.strip())
        self.assertEqual(len(e), 200)
        R, sig, pub = e[:104], e[104:168], e[168:]
        self.assertTrue(cr.check_receipt(pub, R, sig))
        r = cr.unpack_receipt(R)
        self.assertEqual(r["key_id"], cr.regkey_id(pub))
        self.assertEqual((r["anchored_seq"], r["recv_time"], r["device_id"]), (3, NOW, DEV))
        self.assertEqual(r["head_hash"], head_rec()["hash"])
        self.assertEqual(r["km_a_mm"], head_rec()["dist_mm"])

    def test_key_id_differs_from_pinned(self):
        _, out, _ = run(args())
        pub = bytes.fromhex(out.strip())[168:]
        self.assertNotEqual(cr.regkey_id(pub), cr.regkey_id(PINNED))
        self.assertNotEqual(pub, PINNED)

    def test_banner_and_key_note_on_stderr(self):
        _, out, err = run(args())
        self.assertIn("TEST/DEMO", err)
        self.assertIn("NOT the real registry", err)
        pub = bytes.fromhex(out.strip())[168:]
        self.assertIn(cc.fingerprint(pub), err)
        self.assertIn(cr.regkey_id(pub).hex(), err)
        self.assertEqual(len(out.strip().splitlines()), 1)  # stdout is the hex only

    def test_fresh_key_by_default(self):
        a = bytes.fromhex(run(args())[1].strip())[168:]
        b = bytes.fromhex(run(args())[1].strip())[168:]
        self.assertNotEqual(a, b)

    def test_seed_is_reproducible(self):
        a = bytes.fromhex(run(args("--wrong-key-seed", SEED))[1].strip())
        b = bytes.fromhex(run(args("--wrong-key-seed", SEED))[1].strip())
        self.assertEqual(a, b)  # ed25519 is deterministic
        self.assertEqual(cr.regkey_id(a[168:]), cr.regkey_id(b[168:]))

    def test_out_writes_binary_entry(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.receipts")
            _, out, _ = run(args("--out", p))
            with open(p, "rb") as f:
                self.assertEqual(f.read(), bytes.fromhex(out.strip()))

    def test_bad_seed_file_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "s")
            with open(p, "wb") as f:
                f.write(b"short")
            with self.assertRaises(SystemExit):
                run(args("--wrong-key-seed", p))

    def test_bad_field_rejected(self):
        with self.assertRaises(SystemExit):
            run(["--anchored-seq", "3", "--recv-time", "1", "--km-a-mm", "1", "--km-b-mm", "1",
                 "--device-id", "abcd", "--head-hash", "00" * 32])

    def test_end_to_end_verifier_reports_wrong_key(self):
        for extra in ([], ["--wrong-key-seed", SEED]):
            _, out, _ = run(args(*extra))
            e = bytes.fromhex(out.strip())
            c = cr.commit(e[:cr.RECEIPT_SIZE])
            ta, tb = struct.unpack("<QQ", c)
            anchor = dict(rtype=13, boot=1, mono=9, ta=ta, tb=tb, dist=20000, dist_b=20000, aux=NOW,
                          aux2=3, flags=cc.FLAG_RECEIPT)
            recs, _, _ = cc.verify_export(build(good() + [anchor]), PK)
            res = cc.verify_anchors(recs, e, None, PINNED, 86400, NOW, 300)
            self.assertEqual([a["verdict"] for a in res["anchors"]], ["wrong key"])
            self.assertEqual(res["overall"], "wrong key")
            d = res["anchors"][0]["detail"]
            self.assertEqual(d["pinned_fingerprint"], cc.fingerprint(PINNED))
            self.assertNotEqual(d["receipt_pubkey_fingerprint"], cc.fingerprint(PINNED))


if __name__ == "__main__":
    unittest.main()
