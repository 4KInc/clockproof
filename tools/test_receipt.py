"""Cross-language vector for the canonical receipt and head-statement encodings.

The expected hex below is committed, not recomputed: both the Python twin
(cpreceipt.py) and the C module (build/host/test_receipt emit) must reproduce it.
The registry key comes from tools/fixtures/test-registry.seed (TEST ONLY).
"""
import os
import struct
import subprocess
import sys
import unittest

from nacl.signing import SigningKey

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import cpchain as cc  # noqa: E402
import cpreceipt as rc  # noqa: E402

SEED_PATH = os.path.join(HERE, "fixtures", "test-registry.seed")
SK = SigningKey(open(SEED_PATH, "rb").read())
PUB = bytes(SK.verify_key)

DEV = bytes(range(0x10, 0x20))
HEAD = bytes(range(0x40, 0x60))

PUB_HEX = "16ce7449cf38284a17e85136c14142a475f16aab823008a4205440ba60c0dc00"
KEYID_HEX = "174810ddcc8fc1362382a3bdf55c6046"
R_HEX = ("43505243010100000504030201000000803bb16a0000000015cd5b070000000090b25b0700000000"
         "101112131415161718191a1b1c1d1e1f"
         "404142434445464748494a4b4c4d4e4f505152535455565758595a5b5c5d5e5f"
         "174810ddcc8fc1362382a3bdf55c6046")
COMMIT_HEX = "1f2713c7174a80cf4ddeede56b81b4e2"
S_HEX = ("4350485301000000101112131415161718191a1b1c1d1e1f0504030201000000"
         "404142434445464748494a4b4c4d4e4f505152535455565758595a5b5c5d5e5f"
         "15cd5b070000000090b25b0700000000e43bb16a000000000200000001000000b23bb16a00000000"
         "174810ddcc8fc1362382a3bdf55c6046")
SIGR_HEX = ("a60eb13829deb52aa09d6c4289a3324a1d13803b044749f88e0cd01c28ba532c"
            "ddc4d2ecc9f9cdeb0b2a80ce25c35a8cef08a530a92caeff6493515d0ea66304")
SIGS_HEX = ("a08ba55b5ebd50479c2ecf57909d9fdfdcb9ffc3ab1f9147d776458fc2f2771b"
            "835f04a79ce622eeb7738ca8c5e0ee581f9ffdd3040d41f82be7e668fd03ea06")

RECEIPT = dict(status=1, anchored_seq=0x0102030405, recv_time=1790000000, km_a_mm=123456789,
               km_b_mm=123450000, device_id=DEV, head_hash=HEAD, key_id=bytes.fromhex(KEYID_HEX))
STATEMENT = dict(device_id=DEV, anchored_seq=0x0102030405, head_hash=HEAD, km_a_mm=123456789,
                 km_b_mm=123450000, issued_time=1790000100, rollback_count=2, fork_count=1,
                 latest_incident_time=1790000050, key_id=bytes.fromhex(KEYID_HEX),
                 enroll_method=0)
BIN = os.path.join(ROOT, "build", "host", "test_receipt")


def body_with_commitment(c):
    """A record body whose ticks_a/ticks_b bytes (offsets 32-47) carry the commitment."""
    ta, tb = struct.unpack("<QQ", c)
    return struct.pack(cc.BODY_FMT, cc.REC_MAGIC, 2, 13, 5, 1, 0, ta, tb, 0, 0, 0, 8, 0, 0,
                       bytes(32), bytes(16))


class ReceiptVector(unittest.TestCase):
    def test_sizes(self):
        self.assertEqual((rc.RECEIPT_SIZE, rc.STATEMENT_SIZE, rc.RECEIPT_ENTRY_SIZE), (104, 120, 200))

    def test_key_id(self):
        self.assertEqual(PUB.hex(), PUB_HEX)
        self.assertEqual(rc.regkey_id(PUB).hex(), KEYID_HEX)

    def test_receipt_vector(self):
        R = rc.pack_receipt(RECEIPT)
        self.assertEqual(R.hex(), R_HEX)
        self.assertEqual(rc.commit(R).hex(), COMMIT_HEX)
        self.assertEqual(rc.unpack_receipt(R), RECEIPT)
        sig = rc.sign_receipt(SK, R)
        self.assertEqual(sig.hex(), SIGR_HEX)
        self.assertTrue(rc.check_receipt(PUB, R, sig))

    def test_receipt_every_bit_flip_fails(self):
        R = rc.pack_receipt(RECEIPT)
        sig = rc.sign_receipt(SK, R)
        for i in range(len(R) * 8):
            m = bytearray(R)
            m[i // 8] ^= 1 << (i % 8)
            self.assertFalse(rc.check_receipt(PUB, bytes(m), sig), f"bit {i}")

    def test_statement_vector(self):
        S = rc.pack_statement(STATEMENT)
        self.assertEqual(S.hex(), S_HEX)
        self.assertEqual(rc.unpack_statement(S), STATEMENT)
        sig = rc.sign_statement(SK, S)
        self.assertEqual(sig.hex(), SIGS_HEX)
        self.assertTrue(rc.check_statement(PUB, S, sig))
        self.assertFalse(rc.check_receipt(PUB, S[:rc.RECEIPT_SIZE], sig))  # contexts differ
        for i in range(len(S) * 8):
            m = bytearray(S)
            m[i // 8] ^= 1 << (i % 8)
            self.assertFalse(rc.check_statement(PUB, bytes(m), sig), f"bit {i}")

    def test_statement_enroll_method(self):
        # Byte 5 (a former reserved pad byte) carries enroll_method: 0 = VIN
        # presented (standard), 1 = VIN hash only. method=0 is byte-identical to
        # the old all-zero pad, so S_HEX and SIGS_HEX above are unchanged.
        s0 = rc.pack_statement(STATEMENT)
        self.assertEqual(s0[5], 0)
        self.assertEqual(s0.hex(), S_HEX)                 # method 0 == legacy bytes
        hashed = dict(STATEMENT, enroll_method=1)
        s1 = rc.pack_statement(hashed)
        self.assertEqual(s1[5], 1)
        self.assertEqual(s1[:5], s0[:5])                  # only byte 5 differs
        self.assertEqual(s1[6:], s0[6:])
        self.assertEqual(rc.unpack_statement(s1), hashed)
        self.assertEqual(rc.unpack_statement(s0)["enroll_method"], 0)
        # bytes 6-7 stay reserved: nonzero there is still rejected
        for i in (6, 7):
            bad = bytearray(s1)
            bad[i] = 1
            with self.assertRaises(ValueError):
                rc.unpack_statement(bytes(bad))

    def test_unpack_rejects_bad(self):
        R = rc.pack_receipt(RECEIPT)
        for bad in (R[:-1], b"XXXX" + R[4:], R[:4] + b"\x02" + R[5:]):
            with self.assertRaises(ValueError):
                rc.unpack_receipt(bad)

    def test_commitment_verbatim_in_body(self):
        for c in (bytes.fromhex(COMMIT_HEX), bytes(range(0xf0, 0x100)), bytes([0xff] * 16)):
            body = body_with_commitment(c)
            self.assertEqual(body[32:48], c)
            raw = body + bytes(cc.SIG)
            r = cc.parse(raw)
            self.assertEqual(struct.pack("<QQ", r["ticks_a"], r["ticks_b"]), c)


class CEmit(unittest.TestCase):
    def test_c_matches_python(self):
        self.assertTrue(os.path.exists(BIN), "build/host/test_receipt not built")
        out = subprocess.run([BIN, "emit", SEED_PATH], check=True, capture_output=True,
                             text=True).stdout.split()
        R = rc.pack_receipt(RECEIPT)
        S = rc.pack_statement(STATEMENT)
        want = [PUB_HEX, rc.regkey_id(PUB).hex(), R.hex(), rc.commit(R).hex(),
                rc.sign_receipt(SK, R).hex(), S.hex(), rc.sign_statement(SK, S).hex()]
        self.assertEqual(out, want)
        self.assertEqual(out, [PUB_HEX, KEYID_HEX, R_HEX, COMMIT_HEX, SIGR_HEX, S_HEX, SIGS_HEX])


if __name__ == "__main__":
    unittest.main()
