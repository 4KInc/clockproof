#!/usr/bin/env python3
"""Verify a Clockproof chain export with one trusted public key.

    cp-verify.py chain.bin key.pub            # verify, print km timeline + events
    cp-verify.py chain.bin key.pub --tamper-demo
    cp-verify.py chain.bin key.pub --json

Exit code 0 if the chain is valid, 1 if not, 2 on usage or file errors.
This is an independent implementation of docs/FORMAT.md: it shares no code
with the notary.
"""
import argparse
import hashlib
import json
import struct
import sys

from nacl.exceptions import BadSignatureError
from nacl.signing import VerifyKey

REC_MAGIC = 0x46525043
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
}
EVENTS = {"GAP", "RESUME", "POWERLOSS", "SHUTDOWN", "TAMPER_ATTEMPT", "BLOCKER_SUSPECT",
          "SENSOR_MISMATCH", "CONFIG", "BOOT", "BLOCKER_CLEAR", "GENESIS"}
FLAGS_KNOWN = 0x0003
GAP_REASON = {1: "sampler heartbeat stale", 2: "notary restart"}
WRITE_PATH = {1: "open for write", 2: "write", 3: "chmod", 4: "unlink", 5: "rename", 6: "devctl"}
BLOCKER_SRC = {1: "A stopped, B moving", 2: "A and B stopped, IMU moving"}

RED, AMBER, GREEN, DIM, OFF = "\033[31m", "\033[33m", "\033[32m", "\033[2m", "\033[0m"


class ChainError(Exception):
    def __init__(self, index, msg):
        super().__init__(f"record {index}: {msg}")
        self.index = index


def parse(body, sig):
    (magic, version, rtype, seq, boot_id, mono_ns, ticks_a, ticks_b, dist_mm, dist_b_mm,
     motion_q15, flags, aux, aux2, prev_hash, reserved) = struct.unpack(BODY_FMT, body)
    return dict(magic=magic, version=version, type=rtype, name=TYPES.get(rtype, f"?{rtype}"),
                seq=seq, boot_id=boot_id, mono_ns=mono_ns, ticks_a=ticks_a, ticks_b=ticks_b,
                dist_mm=dist_mm, dist_b_mm=dist_b_mm, motion_q15=motion_q15, flags=flags,
                aux=aux, aux2=aux2, prev_hash=prev_hash, reserved=reserved, sig=sig)


def verify(data, pubkey):
    """Return (records, warnings). Raise ChainError at the first bad record."""
    warnings = []
    if len(data) < HDR or data[:8] != EXPORT_MAGIC:
        raise ChainError(-1, "not a Clockproof export (bad magic)")
    if data[8:HDR] != pubkey:
        warnings.append("embedded public key differs from the trusted key; using the trusted key")
    payload = data[HDR:]
    if len(payload) % REC:
        raise ChainError(len(payload) // REC, f"trailing {len(payload) % REC} bytes (partial record)")
    if not payload:
        raise ChainError(0, "chain is empty")
    vk = VerifyKey(pubkey)
    recs, prev = [], None
    prev_hash = bytes(32)
    for i in range(len(payload) // REC):
        raw = payload[i * REC:(i + 1) * REC]
        body, sig = raw[:BODY], raw[BODY:]
        r = parse(body, sig)
        if r["magic"] != REC_MAGIC or r["version"] != 1:
            raise ChainError(i, "bad magic or version")
        if r["reserved"] != bytes(16):
            raise ChainError(i, "reserved bytes not zero")
        if r["type"] not in TYPES:
            raise ChainError(i, f"unknown record type {r['type']}")
        if r["flags"] & ~FLAGS_KNOWN:
            raise ChainError(i, f"unknown flag bits 0x{r['flags']:04x}")
        if r["seq"] != i:
            raise ChainError(i, f"seq is {r['seq']}, expected {i}")
        if r["prev_hash"] != prev_hash:
            raise ChainError(i, "prev_hash does not match the previous record (chain broken)")
        try:
            vk.verify(body, sig)
        except BadSignatureError:
            raise ChainError(i, "signature invalid") from None
        if i == 0:
            if r["type"] != 1 or r["boot_id"] != 1:
                raise ChainError(i, "first record must be GENESIS with boot_id 1")
        else:
            if r["type"] == 1:
                raise ChainError(i, "second GENESIS")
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
                for f in ("mono_ns", "ticks_a", "ticks_b"):
                    if r[f] < prev[f]:
                        raise ChainError(i, f"{f} went backwards within boot {r['boot_id']}")
        prev_hash = hashlib.blake2b(body, digest_size=32).digest()
        recs.append(r)
        prev = r
    return recs, warnings


def describe(r):
    n, a, a2 = r["name"], r["aux"], r["aux2"]
    if n == "GENESIS":
        return f"calibration {a2} µm/tick"
    if n == "CONFIG":
        return f"calibration changed to {a2} µm/tick"
    if n == "GAP":
        return f"{GAP_REASON.get(a, a)}" + (f", {a2 / 1e6:.1f} ms" if a2 else "")
    if n == "RESUME":
        return f"after {GAP_REASON.get(a, a)}"
    if n == "POWERLOSS":
        return f"previous boot ended without SHUTDOWN (last seq {a2})"
    if n == "BOOT":
        return f"clean start after SHUTDOWN at seq {a2}"
    if n == "TAMPER_ATTEMPT":
        return f"pid {a} uid {a2 & 0xffffffff} tried {WRITE_PATH.get(a2 >> 32, a2 >> 32)}: refused (EPERM)"
    if n == "BLOCKER_SUSPECT":
        return f"{BLOCKER_SRC.get(a, a)}; ≥ {a2 / 1000:.1f} m driven, not counted"
    if n == "BLOCKER_CLEAR":
        return f"episode over; {a2 / 1000:.1f} m driven, not counted"
    if n == "SENSOR_MISMATCH":
        return f"A and B disagree by {a / 10:.1f} %"
    return ""


def colour(name, use):
    if not use:
        return "", ""
    if name in ("TAMPER_ATTEMPT",):
        return RED, OFF
    if name in ("BLOCKER_SUSPECT", "SENSOR_MISMATCH", "POWERLOSS", "GAP"):
        return AMBER, OFF
    if name == "CHECKPOINT":
        return DIM, OFF
    return "", ""


def report(recs, use_colour, all_records):
    print(f"{'seq':>6}  {'boot':>4}  {'km (A)':>11}  {'km (B)':>11}  event")
    for r in recs:
        if not all_records and r["name"] not in EVENTS and r is not recs[-1]:
            continue
        c0, c1 = colour(r["name"], use_colour)
        print(f"{c0}{r['seq']:>6}  {r['boot_id']:>4}  {r['dist_mm'] / 1e6:>11.3f}  "
              f"{r['dist_b_mm'] / 1e6:>11.3f}  {r['name']:<16} {describe(r)}{c1}")
    counts = {}
    for r in recs:
        counts[r["name"]] = counts.get(r["name"], 0) + 1
    last = recs[-1]
    uncounted = last["dist_b_mm"] - last["dist_mm"]
    print()
    print(f"records {len(recs)}, boots {last['boot_id']}, odometer {last['dist_mm'] / 1e6:.3f} km")
    if uncounted > 0:
        print(f"witness B is {uncounted / 1000:.1f} m ahead of the odometer")
    print("events: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items()) if k != "CHECKPOINT"))


def load_pubkey(path):
    with open(path, "rb") as f:
        raw = f.read()
    if len(raw) == 32:
        return raw
    text = raw.decode("ascii", "replace").strip()
    try:
        key = bytes.fromhex(text)
    except ValueError:
        key = b""
    if len(key) != 32:
        raise SystemExit(f"{path}: expected 32 raw bytes or 64 hex characters")
    return key


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("chain")
    ap.add_argument("pubkey")
    ap.add_argument("--tamper-demo", action="store_true",
                    help="flip one byte of a mid-chain odometer value in memory and verify that copy")
    ap.add_argument("--all", action="store_true", help="list every record, not only events")
    ap.add_argument("--json", action="store_true", help="machine-readable result")
    ap.add_argument("--no-colour", action="store_true")
    a = ap.parse_args()

    try:
        with open(a.chain, "rb") as f:
            data = bytearray(f.read())
        pk = load_pubkey(a.pubkey)
    except OSError as e:
        print(e, file=sys.stderr)
        return 2
    use_colour = sys.stdout.isatty() and not a.no_colour

    if a.tamper_demo:
        n = (len(data) - HDR) // REC
        target = n // 2
        off = HDR + target * REC + 48  # dist_mm, low byte
        data[off] ^= 0x01
        print(f"tamper demo: flipped the low bit of dist_mm in record {target} "
              f"(file offset {off})\n")

    try:
        recs, warnings = verify(bytes(data), pk)
    except ChainError as e:
        if a.json:
            print(json.dumps({"ok": False, "bad_index": e.index, "error": str(e)}))
        else:
            c0, c1 = (RED, OFF) if use_colour else ("", "")
            print(f"{c0}CHAIN INVALID: {e}{c1}")
        return 1

    if a.json:
        last = recs[-1]
        print(json.dumps({
            "ok": True, "records": len(recs), "boots": last["boot_id"],
            "km": last["dist_mm"] / 1e6, "km_b": last["dist_b_mm"] / 1e6, "warnings": warnings,
            "events": [{"seq": r["seq"], "type": r["name"], "km": r["dist_mm"] / 1e6, "detail": describe(r)}
                       for r in recs if r["name"] in EVENTS],
        }))
        return 0
    for w in warnings:
        print(f"warning: {w}")
    report(recs, use_colour, a.all)
    c0, c1 = (GREEN, OFF) if use_colour else ("", "")
    print(f"{c0}CHAIN OK: {len(recs)} records, every link and signature verified{c1}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
