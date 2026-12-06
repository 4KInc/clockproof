"""Registry classification tests with synthetic chains (no hardware).

Each scenario builds a chain with PyNaCl, enrolls it, then uploads a
continuation, a restored older copy, a diverging copy, a chain under another
key, and so on, and checks the registry's verdict.
"""
import importlib.util
import json
import os
import socket
import sys
import tempfile
import threading
import unittest

from nacl.signing import SigningKey

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import cpchain as cc  # noqa: E402
from test_verify import build  # noqa: E402

spec = importlib.util.spec_from_file_location("cpreg", os.path.join(HERE, "cp-registry.py"))
reg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reg)

SK = SigningKey(bytes(range(32)))
OTHER = SigningKey(bytes(32))
DEV = cc.device_id_for("TEST-VIN-1").hex()


def drive(n, start_km_mm=0, extra=None):
    """GENESIS + n-1 checkpoints, 5 m per record; optional per-index overrides."""
    r = [dict(rtype=1, boot=1, mono=1, ta=0, tb=0, dist=0, dist_b=0, aux2=500000)]
    for k in range(1, n):
        d = start_km_mm + k * 5000
        r.append(dict(rtype=2, boot=1, mono=1 + k, ta=k * 10, tb=k * 10, dist=d, dist_b=d))
    for i, kw in (extra or {}).items():
        r[i].update(kw)
    return r


def raws(export):
    return cc.split_export(export)[1]


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db = reg.open_db(os.path.join(self.tmp, "r.sqlite"))
        sys.stdout = open(os.devnull, "w")  # decision log lines

    def tearDown(self):
        sys.stdout.close()
        sys.stdout = sys.__stdout__

    def enroll(self, n=10):
        res = reg.enroll(self.db, build(drive(n)), "TEST-VIN-1", now=1000)
        self.assertEqual(res["status"], "ENROLLED")
        self.assertEqual(res["anchored_seq"], n - 1)
        return res

    def upload(self, export, first=0, now=2000, key=None):
        rs = raws(export)[first:]
        return reg.classify(self.db, DEV, key or bytes(SK.verify_key), rs, now=now)

    # ---- enroll

    def test_enroll_trust_on_first(self):
        self.enroll()
        self.assertEqual(reg.enroll(self.db, build(drive(10)), now=1001)["status"], "ALREADY_ENROLLED")
        # Another key for the same device ID is not silently accepted.
        res = reg.enroll(self.db, build(drive(10), OTHER), now=1002)
        self.assertEqual(res["status"], "UNKNOWN_KEY")
        # Unless an operator replaces it explicitly, which is logged.
        res = reg.enroll(self.db, build(drive(10), OTHER), replace=True, now=1003)
        self.assertEqual(res["status"], "KEY_REPLACED")
        log = [r["status"] for r in self.db.execute("SELECT status FROM decisions ORDER BY id")]
        self.assertEqual(log, ["ENROLLED", "UNKNOWN_KEY", "KEY_REPLACED"])

    def test_enroll_wrong_vin(self):
        with self.assertRaises(SystemExit):
            reg.enroll(self.db, build(drive(5)), "SOME-OTHER-VIN")

    def test_enroll_v1_refused(self):
        with self.assertRaises((SystemExit, cc.ChainError)):
            reg.enroll(self.db, build(drive(5), version=1))

    # ---- classifications

    def test_ok_continues_and_advances(self):
        self.enroll(10)
        full = build(drive(20))
        res = self.upload(full, first=10)
        self.assertEqual(res["status"], "OK")
        self.assertEqual(res["anchored_seq"], 19)
        # Overlap with already-anchored records is fine (uplink resends after a lost ack).
        res = self.upload(build(drive(25)), first=15, now=3000)
        self.assertEqual((res["status"], res["anchored_seq"]), ("OK", 24))
        # Re-sending exactly the anchored head is OK and changes nothing.
        res = self.upload(build(drive(25)), first=24, now=3100)
        self.assertEqual((res["status"], res["anchored_seq"]), ("OK", 24))

    def test_rollback_restored_copy(self):
        """Card image taken at seq 9, car drives to seq 29 and uploads, image is restored."""
        self.enroll(10)
        self.assertEqual(self.upload(build(drive(30)), first=10)["status"], "OK")
        # Restored image: the old chain (seq 0..9) plus records written after the restore.
        restored = drive(10) + [dict(rtype=5, boot=2, mono=1, ta=0, tb=0, dist=45000, dist_b=45000, aux2=9),
                                dict(rtype=2, boot=2, mono=2, ta=10, tb=10, dist=50000, dist_b=50000)]
        res = self.upload(build(restored), first=10, now=5000)
        self.assertEqual(res["status"], "ROLLBACK", res)
        self.assertEqual(res["anchored_seq"], 29)
        self.assertIn("behind the anchor", res["detail"])
        # The device carries the flag; the anchor did not move.
        st = reg.status(self.db, 120, now=5001)[0]
        self.assertEqual((st["flag"], st["anchored_seq"]), ("ROLLBACK", 29))

    def test_rollback_by_km_only(self):
        """Restored copy that has since written MORE records than the anchor, but fewer km."""
        self.enroll(10)
        self.assertEqual(self.upload(build(drive(20)), first=10)["status"], "OK")  # 95 m
        slow = drive(10) + [dict(rtype=2, boot=1, mono=20 + k, ta=90, tb=90, dist=45000, dist_b=45000)
                            for k in range(15)]
        res = self.upload(build(slow), first=10, now=5000)
        # seq 24 > anchored 19, but 0.045 km < 0.095 km
        self.assertEqual(res["status"], "ROLLBACK", res)

    def test_fork_same_seq_different_hash(self):
        self.enroll(10)
        self.assertEqual(self.upload(build(drive(20)), first=10)["status"], "OK")
        # A different history that diverges at seq 12 (where we already hold a hash), more km.
        alt = drive(25, extra={k: dict(dist=k * 6000, dist_b=k * 6000) for k in range(12, 25)})
        res = self.upload(build(alt), first=10, now=5000)
        self.assertEqual(res["status"], "FORK", res)
        self.assertIn("seq 12", res["detail"])

    def test_fork_does_not_chain_from_anchor(self):
        self.enroll(10)
        alt = drive(20, extra={9: dict(mono=999)})  # seq 9 differs: new records don't chain from the anchor
        res = self.upload(build(alt), first=10, now=5000)
        self.assertEqual(res["status"], "FORK", res)
        self.assertIn("does not chain", res["detail"])

    def test_unknown_key(self):
        self.enroll(10)
        res = self.upload(build(drive(20), OTHER), first=10, key=bytes(OTHER.verify_key))
        self.assertEqual(res["status"], "UNKNOWN_KEY", res)
        self.assertIn(cc.fingerprint(bytes(OTHER.verify_key)), res["detail"])
        # Even if the uploader claims the enrolled key in the header.
        res = self.upload(build(drive(20), OTHER), first=0)
        self.assertEqual(res["status"], "UNKNOWN_KEY", res)

    def test_invalid_signature(self):
        self.enroll(10)
        data = bytearray(build(drive(20)))
        data[cc.HDR + 15 * cc.REC + 48] ^= 1
        res = self.upload(bytes(data), first=10)
        self.assertEqual(res["status"], "INVALID", res)

    def test_resend_gap(self):
        self.enroll(10)
        res = self.upload(build(drive(20)), first=12)
        self.assertEqual(res["status"], "RESEND")
        self.assertEqual(res["anchored_seq"], 9)

    def test_not_enrolled(self):
        res = self.upload(build(drive(5)))
        self.assertEqual(res["status"], "NOT_ENROLLED")

    def test_chain_rule_checked_after_anchor(self):
        self.enroll(10)
        bad = drive(20, extra={15: dict(dist=1000, dist_b=1000)})  # odometer backwards, correctly signed
        res = self.upload(build(bad), first=10)
        self.assertEqual(res["status"], "INVALID", res)
        self.assertIn("backwards", res["detail"])

    def test_stale(self):
        self.enroll(10)
        self.assertFalse(reg.status(self.db, 120, now=1100)[0]["stale"])
        self.assertTrue(reg.status(self.db, 120, now=1121)[0]["stale"])
        self.upload(build(drive(12)), first=10, now=1200)
        self.assertFalse(reg.status(self.db, 120, now=1300)[0]["stale"])

    def test_every_decision_logged(self):
        self.enroll(10)
        self.upload(build(drive(20)), first=10)
        self.upload(build(drive(5)), first=0, now=3000)  # rollback
        log = [r["status"] for r in self.db.execute("SELECT status FROM decisions ORDER BY id")]
        self.assertEqual(log, ["ENROLLED", "OK", "ROLLBACK"])

    # ---- wire protocol

    def test_tcp_round_trip(self):
        path = os.path.join(self.tmp, "r.sqlite")
        reg.enroll(self.db, build(drive(10)), now=1000)
        srv = reg.make_server(path, "127.0.0.1", 0)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            def req(head, payload=b""):
                with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
                    s.sendall(head + payload)
                    return json.loads(s.makefile("rb").readline())
            h = req(f"CPUP/1 HELLO {DEV}\n".encode())
            self.assertEqual((h["status"], h["anchored_seq"]), ("HELLO", 9))
            rs = raws(build(drive(15)))[10:]
            pk = bytes(SK.verify_key).hex()
            a = req(f"CPUP/1 UPLOAD {DEV} {pk} {len(rs)}\n".encode(), b"".join(rs))
            self.assertEqual((a["status"], a["anchored_seq"]), ("OK", 14))
            self.assertIn("recv_time", a)
            self.assertEqual(req(b"GARBAGE\n")["status"], "BAD_REQUEST")
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
