"""Clockproof chain format and rules (docs/FORMAT.md), for the Mac tools.

An independent implementation of the format: it shares no code with the C
notary, so the C tests and these tests cross-check each other. Used by
cp-verify.py, cp-registry.py and cp-certificate.py.
"""
import hashlib
import struct

from nacl.exceptions import BadSignatureError
from nacl.signing import VerifyKey

REC_MAGIC = 0x46525043
VERSIONS = (1, 2)
CURRENT_VERSION = 2
BODY, SIG = 128, 64
REC = BODY + SIG
EXPORT_MAGIC = b"CLKPRF01"
HDR = 8 + 32
BODY_FMT = "<IHHQQQQQQQhHIQ32s16s"  # = 128 bytes
assert struct.calcsize(BODY_FMT) == BODY

TYPES = {
    1: "GENESIS", 2: "CHECKPOINT", 3: "GAP", 4: "RESUME", 5: "POWERLOSS",
    6: "SHUTDOWN", 7: "TAMPER_ATTEMPT", 8: "BLOCKER_SUSPECT", 9: "SENSOR_MISMATCH",
    10: "CONFIG", 11: "BOOT", 12: "BLOCKER_CLEAR",
    # version 2 only
    13: "ANCHORED", 14: "COUNTER_RESET", 15: "SCALED_FEED", 16: "SCALED_FEED_CLEAR",
    17: "TAMPER_SUMMARY", 18: "RECEIPT_REJECTED",
}
V1_MAX_TYPE = 12
EVENTS = set(TYPES.values()) - {"CHECKPOINT"}
FLAGS_KNOWN = {1: 0x0003, 2: 0x000f}
FLAG_BLOCKER, FLAG_NO_IMU, FLAG_SCALED, FLAG_RECEIPT = 1, 2, 4, 8

GAP_REASON = {1: "sampler heartbeat stale", 2: "notary restart"}
WRITE_PATH = {1: "open for write", 2: "write", 3: "chmod", 4: "unlink", 5: "rename", 6: "devctl"}
BLOCKER_SRC = {1: "A stopped, B moving", 2: "A and B stopped, IMU moving"}
# errno values from the QNX SDP 8.0 <errno.h>. Shown by number if not listed.
QNX_ERRNO = {1: "EPERM", 2: "ENOENT", 9: "EBADF", 13: "EACCES", 17: "EEXIST", 22: "EINVAL",
             30: "EROFS", 48: "ENOTSUP", 89: "ENOSYS"}

DEVICE_ID_PREFIX = b"CPDEV1:"


def device_id_for(vin):
    """16-byte device ID derived from a vehicle identifier (FORMAT.md)."""
    return hashlib.blake2b(DEVICE_ID_PREFIX + vin.encode(), digest_size=16).digest()


def rec_hash(body):
    return hashlib.blake2b(body, digest_size=32).digest()


def fingerprint(pubkey):
    """Short, human-comparable key fingerprint: BLAKE2b-256 of the key, first 16 bytes, grouped."""
    h = hashlib.blake2b(pubkey, digest_size=32).hexdigest()[:32]
    return ":".join(h[i:i + 4] for i in range(0, 32, 4))


class ChainError(Exception):
    def __init__(self, index, msg, kind="INVALID"):
        super().__init__(f"record {index}: {msg}")
        self.index = index
        self.kind = kind  # INVALID | SIGNATURE | KEY
        self.msg = msg


def parse(raw):
    body, sig = raw[:BODY], raw[BODY:REC]
    (magic, version, rtype, seq, boot_id, mono_ns, ticks_a, ticks_b, dist_mm, dist_b_mm,
     motion_q15, flags, aux, aux2, prev_hash, tail) = struct.unpack(BODY_FMT, body)
    return dict(magic=magic, version=version, type=rtype, name=TYPES.get(rtype, f"?{rtype}"),
                seq=seq, boot_id=boot_id, mono_ns=mono_ns, ticks_a=ticks_a, ticks_b=ticks_b,
                dist_mm=dist_mm, dist_b_mm=dist_b_mm, motion_q15=motion_q15, flags=flags,
                aux=aux, aux2=aux2, prev_hash=prev_hash, tail=tail,
                device_id=tail if version >= 2 else None,
                sig=sig, body=body, raw=bytes(raw[:REC]), hash=rec_hash(body))


def split_export(data):
    """Return (embedded_pubkey, [raw records]). Raises ChainError on framing errors."""
    if len(data) < HDR or data[:8] != EXPORT_MAGIC:
        raise ChainError(-1, "not a Clockproof export (bad magic)")
    payload = data[HDR:]
    if len(payload) % REC:
        raise ChainError(len(payload) // REC, f"trailing {len(payload) % REC} bytes (partial record)")
    return data[8:HDR], [payload[i:i + REC] for i in range(0, len(payload), REC)]


def genesis_key(raw):
    """The public key a version-2 GENESIS names for itself, or None."""
    r = parse(raw)
    if r["version"] == 2 and r["type"] == 1:
        return r["prev_hash"]
    return None


class Checker:
    """Checks records one at a time against the chain rules.

    Start from GENESIS (prev=None), or from an already-trusted record (prev=parsed
    record), which is how the registry continues from its last anchor.
    """

    def __init__(self, pubkey, prev=None):
        self.vk = VerifyKey(pubkey)
        self.pubkey = pubkey
        self.prev = prev
        self.last_anchor = None if prev is None else prev.get("_last_anchor")
        if prev is None:
            self.last_real_ticks = None
        elif "_last_real_ticks" in prev:
            self.last_real_ticks = prev["_last_real_ticks"]
        elif prev["name"] == "ANCHORED" and prev["flags"] & FLAG_RECEIPT:
            self.last_real_ticks = None  # its ticks are a commitment, not a floor
        else:
            self.last_real_ticks = (prev["ticks_a"], prev["ticks_b"])

    def feed(self, raw, index=None):
        r = parse(raw)
        i = r["seq"] if index is None else index
        prev = self.prev
        if r["magic"] != REC_MAGIC or r["version"] not in VERSIONS:
            raise ChainError(i, "bad magic or unknown format version")
        if prev is not None and r["version"] != prev["version"]:
            raise ChainError(i, f"format version changes from {prev['version']} to {r['version']}")
        v = r["version"]
        receipt_anchor = r["name"] == "ANCHORED" and bool(r["flags"] & FLAG_RECEIPT)
        if r["type"] not in TYPES or (v == 1 and r["type"] > V1_MAX_TYPE):
            raise ChainError(i, f"unknown record type {r['type']} for format v{v}")
        if r["flags"] & ~FLAGS_KNOWN[v]:
            raise ChainError(i, f"unknown flag bits 0x{r['flags']:04x}")
        if v == 1 and r["tail"] != bytes(16):
            raise ChainError(i, "reserved bytes not zero")
        if v == 2 and r["tail"] == bytes(16):
            raise ChainError(i, "device ID is zero")
        try:
            self.vk.verify(r["body"], r["sig"])
        except BadSignatureError:
            raise ChainError(i, "signature invalid", "SIGNATURE") from None

        if prev is None:
            if r["seq"] != 0:
                raise ChainError(i, f"chain does not start at GENESIS (first seq {r['seq']})")
            if r["type"] != 1 or r["boot_id"] != 1:
                raise ChainError(i, "first record must be GENESIS with boot_id 1")
            if v == 1 and r["prev_hash"] != bytes(32):
                raise ChainError(i, "v1 GENESIS prev_hash must be zero")
            if v == 2 and r["prev_hash"] != self.pubkey:
                raise ChainError(i, "GENESIS names a different public key than the one it is checked with", "KEY")
        else:
            if r["seq"] != prev["seq"] + 1:
                raise ChainError(i, f"seq is {r['seq']}, expected {prev['seq'] + 1}")
            if r["prev_hash"] != prev["hash"]:
                raise ChainError(i, "prev_hash does not match the previous record (chain broken)")
            if r["type"] == 1:
                raise ChainError(i, "second GENESIS")
            if v == 2 and r["device_id"] != prev["device_id"]:
                raise ChainError(i, "device ID changes inside the chain")
            if r["dist_mm"] < prev["dist_mm"]:
                raise ChainError(i, f"odometer went backwards: {prev['dist_mm']} mm -> {r['dist_mm']} mm")
            if r["dist_b_mm"] < prev["dist_b_mm"]:
                raise ChainError(i, "witness distance went backwards")
            if r["boot_id"] != prev["boot_id"]:
                if r["boot_id"] != prev["boot_id"] + 1:
                    raise ChainError(i, f"boot_id jumped {prev['boot_id']} -> {r['boot_id']}")
                want = "BOOT" if prev["name"] == "SHUTDOWN" else "POWERLOSS"
                if r["name"] != want:
                    raise ChainError(i, f"new boot starts with {r['name']}, expected {want}")
                if r["aux2"] != prev["seq"]:
                    raise ChainError(i, f"{r['name']} points at seq {r['aux2']}, previous record is {prev['seq']}")
            else:
                if r["name"] in ("BOOT", "POWERLOSS"):
                    raise ChainError(i, f"{r['name']} without a new boot_id")
                if r["mono_ns"] < prev["mono_ns"]:
                    raise ChainError(i, f"mono_ns went backwards within boot {r['boot_id']}")
                # Tick counters may only go backwards at a signed COUNTER_RESET. A receipt-flagged
                # ANCHORED holds a 16-byte commitment there, not counts: skip it.
                if r["name"] != "COUNTER_RESET" and not receipt_anchor:
                    base = self.last_real_ticks
                    if base is None and not (prev["name"] == "ANCHORED" and prev["flags"] & FLAG_RECEIPT):
                        base = (prev["ticks_a"], prev["ticks_b"])
                    for f, lo in zip(("ticks_a", "ticks_b"), base or (0, 0)):
                        if r[f] < lo:
                            raise ChainError(i, f"{f} went backwards within boot {r['boot_id']} without COUNTER_RESET")
            if r["name"] == "ANCHORED":
                if r["aux2"] >= r["seq"]:
                    raise ChainError(i, f"ANCHORED names seq {r['aux2']}, not an earlier record")
                if self.last_anchor is not None and r["aux2"] <= self.last_anchor:
                    raise ChainError(i, f"ANCHORED seq {r['aux2']} does not advance past {self.last_anchor}")
        if r["name"] == "ANCHORED":
            self.last_anchor = r["aux2"]
        if not receipt_anchor:
            self.last_real_ticks = (r["ticks_a"], r["ticks_b"])
        r["_last_anchor"] = self.last_anchor
        r["_last_real_ticks"] = self.last_real_ticks
        self.prev = r
        return r


def verify_export(data, pubkey=None):
    """Verify a whole export. pubkey=None trusts the key GENESIS names (v2 only).

    Returns (records, warnings, key_used). Raises ChainError at the first bad record.
    """
    embedded, raws = split_export(data)
    if not raws:
        raise ChainError(0, "chain is empty")
    warnings = []
    gk = genesis_key(raws[0])
    if pubkey is None:
        if gk is None:
            raise ChainError(0, "format v1 chains need a public key to check against", "KEY")
        pubkey = gk
        warnings.append("no trusted key given: checked against the key GENESIS names (self-consistent only)")
    if embedded != pubkey:
        warnings.append("export header key differs from the key used for checking")
    ck = Checker(pubkey)
    recs = [ck.feed(raw, i) for i, raw in enumerate(raws)]
    if recs[0]["version"] == 1:
        warnings.append("format v1 chain: no device identity, so it cannot be enrolled or anchored")
    return recs, warnings, pubkey


def errno_name(n):
    return QNX_ERRNO.get(n, f"errno {n}")


RECEIPT_REJECT_REASON = {
    1: "bad signature", 2: "wrong key_id", 3: "wrong device_id",
    4: "seq/head_hash mismatch", 5: "bad size", 6: "receipt required but absent",
}


def describe(r):
    n, a, a2, v = r["name"], r["aux"], r["aux2"], r["version"]
    if n == "GENESIS":
        return f"calibration {a2} um/tick"
    if n == "CONFIG":
        if a == 1:
            return f"registry key pinned, fingerprint {a2.to_bytes(8, 'little').hex()}"
        return f"calibration changed to {a2} um/tick"
    if n == "GAP":
        return f"{GAP_REASON.get(a, a)}" + (f", {a2 / 1e6:.1f} ms" if a2 else "")
    if n == "RESUME":
        return f"after {GAP_REASON.get(a, a)}"
    if n == "POWERLOSS":
        return f"previous boot ended without SHUTDOWN (last seq {a2})"
    if n == "BOOT":
        return f"clean start after SHUTDOWN at seq {a2}"
    if n == "TAMPER_ATTEMPT":
        uid, path = a2 & 0xffffffff, (a2 >> 32) & 0xffff
        what = WRITE_PATH.get(path, f"path {path}")
        if v >= 2:
            return f"pid {a} uid {uid} tried {what}: refused with {errno_name(a2 >> 48)}"
        return f"pid {a} uid {uid} tried {what}: refused (v1 records do not store the errno)"
    if n == "BLOCKER_SUSPECT":
        if a == 2:
            return f"{BLOCKER_SRC[2]}; distance cannot be measured with both feeds silent"
        return f"{BLOCKER_SRC.get(a, a)}; >= {a2 / 1000:.1f} m driven, not counted"
    if n == "BLOCKER_CLEAR":
        if a == 2:
            return "episode over (both feeds were silent: distance not measurable)"
        return f"episode over; {a2 / 1000:.1f} m driven, not counted"
    if n == "SENSOR_MISMATCH":
        if v >= 2:
            return f"A ahead of witness B: A/B = {a / 1e6:.3f}"
        return f"A and B disagree by {a / 10:.1f} %"
    if n == "ANCHORED":
        return f"registry acknowledged up to seq {a2} (registry time {a}, as reported)"
    if n == "RECEIPT_REJECTED":
        if a == 0:
            return f"{a2} further receipt rejection(s) suppressed by the rate limit; the count is signed"
        why = RECEIPT_REJECT_REASON.get(a, f"reason {a}")
        return f"registry receipt for seq {a2} refused: {why}"
    if n == "COUNTER_RESET":
        ch = "+".join(x for x, bit in (("A", 1), ("B", 2)) if a & bit) or "?"
        return (f"sampler counters went backwards ({ch}, sampler pid {a2}); odometer kept, "
                f"counting restarted from the new counters")
    if n == "SCALED_FEED":
        win, under = a2 & 0xffffffff, a2 >> 32
        return f"A/B = {a / 1e6:.3f} over the last {win / 1000:.1f} m of B; {under / 1000:.1f} m of it not counted"
    if n == "SCALED_FEED_CLEAR":
        return f"episode over: A/B = {a / 1e6:.3f}; {a2 / 1000:.1f} m driven, not counted"
    if n == "TAMPER_SUMMARY":
        span = f"spanning {a2 / 1e9:.1f} s" if a2 else "in one instant"
        return (f"{a} further tamper attempt(s) suppressed by the rate limit ({span}); "
                f"the count is signed, the individual attempts are not")
    return ""


def uncounted_mm(recs):
    """Metres the witness saw that the odometer didn't, from the signed episode records."""
    total = 0
    for r in recs:
        if r["name"] in ("BLOCKER_CLEAR", "SCALED_FEED_CLEAR"):
            total += r["aux2"]
    return total
