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
import cpreceipt as cr  # noqa: E402
from test_verify import build  # noqa: E402

spec = importlib.util.spec_from_file_location("cpreg", os.path.join(HERE, "cp-registry.py"))
reg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reg)

ROOT = os.path.dirname(HERE)
TEST_SEED = open(os.path.join(HERE, "fixtures", "test-registry.seed"), "rb").read()
REG_SK = SigningKey(TEST_SEED)
REG_PUB = bytes(REG_SK.verify_key)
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
        reg.keygen(os.path.join(self.tmp, "registry.key"), TEST_SEED)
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
        self.assertEqual(log, ["ENROLLED", "REENROLL_REFUSED", "KEY_REPLACED"])

    def test_enroll_wrong_vin(self):
        with self.assertRaises(SystemExit):
            reg.enroll(self.db, build(drive(5)), "SOME-OTHER-VIN")

    def test_enroll_v1_refused(self):
        with self.assertRaises((SystemExit, cc.ChainError)):
            reg.enroll(self.db, build(drive(5), version=1))

    def test_enroll_by_vin_hash(self):
        # The operator asserts the expected device hash; the registry reads the
        # real hash from GENESIS and enrols only if they agree. VIN stays NULL.
        res = reg.enroll(self.db, build(drive(10)), vin_hash=DEV, now=1000)
        self.assertEqual(res["status"], "ENROLLED")
        row = self.db.execute("SELECT vin, method FROM devices WHERE device_id=?", (DEV,)).fetchone()
        self.assertIsNone(row["vin"])
        self.assertEqual(row["method"], "vin_hash")

    def test_enroll_vin_hash_mismatch_refused(self):
        with self.assertRaises(SystemExit):
            reg.enroll(self.db, build(drive(5)), vin_hash="00" * 16, now=1000)
        # nothing enrolled
        self.assertIsNone(self.db.execute("SELECT 1 FROM devices").fetchone())

    def test_enroll_by_vin_records_method(self):
        self.enroll()  # enrolled with a real VIN
        row = self.db.execute("SELECT method FROM devices WHERE device_id=?", (DEV,)).fetchone()
        self.assertEqual(row["method"], "vin")

    def test_statement_enroll_method_byte(self):
        # VIN-hash enrolment -> signed statement byte 5 == 1; the verifier reports it.
        reg.enroll(self.db, build(drive(10)), vin_hash=DEV, now=1000)
        stmt = reg.issue_statement(self.db, DEV, now=2000)
        self.assertEqual(stmt[5], 1)
        st = cr.unpack_statement(stmt[:cr.STATEMENT_SIZE])
        self.assertEqual(st["enroll_method"], 1)

    def test_statement_vin_method_byte_zero(self):
        self.enroll()  # VIN presented
        stmt = reg.issue_statement(self.db, DEV, now=2000)
        self.assertEqual(stmt[5], 0)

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

    # ---- signed receipts, statements, incidents

    def split_stmt(self, blob):
        self.assertEqual(len(blob), cr.STATEMENT_SIZE + 64)
        S, sig = blob[:cr.STATEMENT_SIZE], blob[cr.STATEMENT_SIZE:]
        self.assertTrue(cr.check_statement(REG_PUB, S, sig))
        return cr.unpack_statement(S)

    def test_ok_upload_returns_signed_receipt(self):
        self.enroll(10)
        res = self.upload(build(drive(20)), first=10)
        self.assertEqual(res["status"], "OK")
        entry = bytes.fromhex(res["receipt"])
        self.assertEqual(len(entry), cr.RECEIPT_ENTRY_SIZE)
        R, sig, pub = entry[:104], entry[104:168], entry[168:]
        self.assertEqual(pub, REG_PUB)
        self.assertEqual(res["registry_pubkey"], REG_PUB.hex())
        self.assertEqual(res["key_id"], cr.regkey_id(REG_PUB).hex())
        self.assertTrue(cr.check_receipt(pub, R, sig))
        r = cr.unpack_receipt(R)
        head = cc.parse(raws(build(drive(20)))[19])
        self.assertEqual((r["status"], r["anchored_seq"], r["km_a_mm"], r["km_b_mm"], r["recv_time"]),
                         (1, 19, head["dist_mm"], head["dist_b_mm"], 2000))
        self.assertEqual((r["head_hash"], r["device_id"].hex()), (head["hash"], DEV))

    def test_non_ok_has_no_receipt(self):
        self.enroll(10)
        self.upload(build(drive(20)), first=10)
        res = self.upload(build(drive(5)), first=0, now=3000)
        self.assertEqual(res["status"], "ROLLBACK")
        self.assertNotIn("receipt", res)

    def test_reenroll_different_key_is_refused_and_is_an_incident(self):
        self.enroll(10)
        self.assertEqual(reg.enroll(self.db, build(drive(10)), now=1500)["status"], "ALREADY_ENROLLED")
        s = self.split_stmt(reg.issue_statement(self.db, DEV, now=1600))
        self.assertEqual((s["rollback_count"], s["fork_count"], s["latest_incident_time"]), (0, 0, 0))
        self.assertEqual(reg.enroll(self.db, build(drive(10), OTHER), now=1700)["status"], "UNKNOWN_KEY")
        s = self.split_stmt(reg.issue_statement(self.db, DEV, now=1800))
        self.assertEqual(s["latest_incident_time"], 1700)
        self.assertEqual(s["issued_time"], 1800)

    def test_statement_carries_incident_history(self):
        self.enroll(10)
        self.upload(build(drive(30)), first=10)
        self.assertEqual(self.upload(build(drive(5)), first=0, now=3000)["status"], "ROLLBACK")
        self.assertEqual(self.upload(build(drive(35)), first=30, now=4000)["status"], "OK")  # consistent again
        s = self.split_stmt(reg.issue_statement(self.db, DEV, now=5000))
        self.assertEqual((s["rollback_count"], s["fork_count"], s["latest_incident_time"]), (1, 0, 3000))
        self.assertEqual(s["anchored_seq"], 34)

    def test_export_bundle_roundtrips(self):
        self.enroll(10)
        self.upload(build(drive(20)), first=10, now=2000)
        self.upload(build(drive(25)), first=20, now=3000)
        prefix = os.path.join(self.tmp, "bundle")
        self.assertEqual(reg.export_bundle(self.db, DEV, prefix, now=4000), 2)
        data = open(prefix + ".receipts", "rb").read()
        self.assertEqual(len(data), 2 * cr.RECEIPT_ENTRY_SIZE)
        seqs = []
        for i in range(0, len(data), cr.RECEIPT_ENTRY_SIZE):
            e = data[i:i + cr.RECEIPT_ENTRY_SIZE]
            self.assertTrue(cr.check_receipt(e[168:], e[:104], e[104:168]))
            seqs.append(cr.unpack_receipt(e[:104])["anchored_seq"])
        self.assertEqual(seqs, [19, 24])
        s = self.split_stmt(open(prefix + ".statement", "rb").read())
        self.assertEqual((s["anchored_seq"], s["issued_time"]), (24, 4000))

    def test_keygen_is_deterministic_and_pub_is_valid(self):
        a = reg.keygen(os.path.join(self.tmp, "a.key"), bytes(range(32)))
        b = reg.keygen(os.path.join(self.tmp, "b.key"), bytes(range(32)))
        self.assertEqual(cr.regkey_id(bytes(a.verify_key)), cr.regkey_id(bytes(b.verify_key)))
        self.assertEqual(oct(os.stat(os.path.join(self.tmp, "a.key")).st_mode & 0o777), "0o600")
        # load-or-create: an existing key is never overwritten
        self.assertEqual(bytes(reg.keygen(os.path.join(self.tmp, "a.key"), bytes(32)).verify_key), bytes(a.verify_key))
        pub = open(os.path.join(ROOT, "examples", "registry.pub"), "rb").read()
        self.assertEqual(len(pub), 32)

    def test_examples_pub_is_not_the_test_fixture(self):
        pub = open(os.path.join(ROOT, "examples", "registry.pub"), "rb").read()
        self.assertNotEqual(pub, REG_PUB)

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
