"""Canonical registry receipt and head-statement encodings (Python twin of
src/cp_receipt.c). Byte-identical to the C module; tools/test_receipt.py proves it.

Domain separation is by NUL-terminated context prefix, prepended before hashing
and signing. All integers are little-endian.
"""
import hashlib
import struct

from nacl.exceptions import BadSignatureError
from nacl.signing import VerifyKey

RECEIPT_SIZE = 104
STATEMENT_SIZE = 120
RECEIPT_ENTRY_SIZE = 200  # R || sig(64) || pubkey(32)
COMMIT_SIZE = 16
KEYID_SIZE = 16

RECEIPT_CTX = b"clockproof-receipt-v1\0"
STATEMENT_CTX = b"clockproof-headstmt-v1\0"
KEYID_CTX = b"clockproof-regkey\0"

RECEIPT_MAGIC = b"CPRC"
STATEMENT_MAGIC = b"CPHS"
VERSION = 1

RECEIPT_FMT = "<4sBBHQQQQ16s32s16s"
# Statement byte 5 (a former reserved pad byte) is enroll_method:
#   0 = VIN presented and matched at enrollment (standard)
#   1 = enrolled by VIN hash only (VIN not presented to the registry)
# method 0 is byte-identical to the old all-zero pad, so old statements parse
# unchanged. Values other than 0/1 are undefined; the parse stays lenient
# (forward-compatible) and current consumers treat any non-1 value as standard.
# Bytes 6-7 stay reserved and must be zero.
STATEMENT_FMT = "<4sBB2x16sQ32sQQQIIQ16s"
assert struct.calcsize(RECEIPT_FMT) == RECEIPT_SIZE
assert struct.calcsize(STATEMENT_FMT) == STATEMENT_SIZE


def _h16(ctx, data):
    return hashlib.blake2b(ctx + data, digest_size=16).digest()


def pack_receipt(r):
    return struct.pack(RECEIPT_FMT, RECEIPT_MAGIC, VERSION, r["status"], 0, r["anchored_seq"],
                       r["recv_time"], r["km_a_mm"], r["km_b_mm"], r["device_id"],
                       r["head_hash"], r["key_id"])


def unpack_receipt(b):
    if len(b) != RECEIPT_SIZE:
        raise ValueError("bad receipt size")
    magic, ver, status, rsv, seq, recv, ka, kb, dev, head, kid = struct.unpack(RECEIPT_FMT, b)
    if magic != RECEIPT_MAGIC or ver != VERSION or rsv != 0:
        raise ValueError("bad receipt magic/version")
    return dict(status=status, anchored_seq=seq, recv_time=recv, km_a_mm=ka, km_b_mm=kb,
                device_id=dev, head_hash=head, key_id=kid)


def commit(R):
    return _h16(RECEIPT_CTX, R)


def regkey_id(pub):
    return _h16(KEYID_CTX, pub)


def sign_receipt(sk, R):
    """sk: nacl SigningKey. Returns the 64-byte signature."""
    return sk.sign(RECEIPT_CTX + R).signature


def check_receipt(pub, R, sig):
    try:
        VerifyKey(pub).verify(RECEIPT_CTX + R, sig)
        return True
    except (BadSignatureError, ValueError):
        return False


def pack_statement(s):
    return struct.pack(STATEMENT_FMT, STATEMENT_MAGIC, VERSION, s.get("enroll_method", 0),
                       s["device_id"], s["anchored_seq"],
                       s["head_hash"], s["km_a_mm"], s["km_b_mm"], s["issued_time"],
                       s["rollback_count"], s["fork_count"], s["latest_incident_time"],
                       s["key_id"])


def unpack_statement(b):
    if len(b) != STATEMENT_SIZE:
        raise ValueError("bad statement size")
    (magic, ver, method, dev, seq, head, ka, kb, issued, rb, fk, inc, kid) = struct.unpack(STATEMENT_FMT, b)
    if magic != STATEMENT_MAGIC or ver != VERSION or b[6:8] != b"\0\0":
        raise ValueError("bad statement magic/version")
    return dict(device_id=dev, anchored_seq=seq, head_hash=head, km_a_mm=ka, km_b_mm=kb,
                issued_time=issued, rollback_count=rb, fork_count=fk,
                latest_incident_time=inc, key_id=kid, enroll_method=method)


def sign_statement(sk, S):
    return sk.sign(STATEMENT_CTX + S).signature


def check_statement(pub, S, sig):
    try:
        VerifyKey(pub).verify(STATEMENT_CTX + S, sig)
        return True
    except (BadSignatureError, ValueError):
        return False
