#!/usr/bin/env python3
"""Verify a Clockproof chain export.

    cp-verify.py chain.bin key.pub          # check against a trusted public key
    cp-verify.py chain.bin                  # v2 only: check against the key GENESIS names
    cp-verify.py chain.bin key.pub --tamper-demo
    cp-verify.py chain.bin key.pub --json

Exit code 0 if the chain is valid, 1 if not, 2 on usage or file errors.
The rules live in cpchain.py, an implementation of docs/FORMAT.md that shares
no code with the notary. Formats v1 and v2 are both understood.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cpchain as cc  # noqa: E402

RED, AMBER, GREEN, DIM, OFF = "\033[31m", "\033[33m", "\033[32m", "\033[2m", "\033[0m"
ChainError = cc.ChainError  # kept for callers of the old module


def colour(name, use):
    if not use:
        return "", ""
    if name == "TAMPER_ATTEMPT":
        return RED, OFF
    if name in ("BLOCKER_SUSPECT", "SCALED_FEED", "SENSOR_MISMATCH", "POWERLOSS", "GAP", "COUNTER_RESET"):
        return AMBER, OFF
    if name == "CHECKPOINT":
        return DIM, OFF
    return "", ""


def report(recs, use_colour, all_records):
    print(f"{'seq':>6}  {'boot':>4}  {'km (A)':>11}  {'km (B)':>11}  event")
    for r in recs:
        if not all_records and r["name"] not in cc.EVENTS and r is not recs[-1]:
            continue
        c0, c1 = colour(r["name"], use_colour)
        print(f"{c0}{r['seq']:>6}  {r['boot_id']:>4}  {r['dist_mm'] / 1e6:>11.3f}  "
              f"{r['dist_b_mm'] / 1e6:>11.3f}  {r['name']:<17} {cc.describe(r)}{c1}")
    counts = {}
    for r in recs:
        counts[r["name"]] = counts.get(r["name"], 0) + 1
    last = recs[-1]
    print()
    print(f"format v{last['version']}, records {len(recs)}, boots {last['boot_id']}, "
          f"odometer {last['dist_mm'] / 1e6:.3f} km")
    if last["device_id"]:
        print(f"device {last['device_id'].hex()}")
    gap = last["dist_b_mm"] - last["dist_mm"]
    if gap > 0:
        print(f"witness B is {gap / 1000:.1f} m ahead of the odometer")
    print("events: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items()) if k != "CHECKPOINT"))


def load_pubkey(path):
    with open(path, "rb") as f:
        raw = f.read()
    if len(raw) == 32:
        return raw
    try:
        key = bytes.fromhex(raw.decode("ascii", "replace").strip())
    except ValueError:
        key = b""
    if len(key) != 32:
        raise SystemExit(f"{path}: expected 32 raw bytes or 64 hex characters")
    return key


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("chain")
    ap.add_argument("pubkey", nargs="?")
    ap.add_argument("--tamper-demo", action="store_true",
                    help="flip one bit of a mid-chain odometer value in memory and verify that copy")
    ap.add_argument("--all", action="store_true", help="list every record, not only events")
    ap.add_argument("--json", action="store_true", help="machine-readable result")
    ap.add_argument("--no-colour", action="store_true")
    a = ap.parse_args()

    try:
        with open(a.chain, "rb") as f:
            data = bytearray(f.read())
        pk = load_pubkey(a.pubkey) if a.pubkey else None
    except OSError as e:
        print(e, file=sys.stderr)
        return 2
    use_colour = sys.stdout.isatty() and not a.no_colour

    if a.tamper_demo:
        n = (len(data) - cc.HDR) // cc.REC
        target = n // 2
        off = cc.HDR + target * cc.REC + 48  # dist_mm, low byte
        data[off] ^= 0x01
        print(f"tamper demo: flipped the low bit of dist_mm in record {target} (file offset {off})\n")

    try:
        recs, warnings, key = cc.verify_export(bytes(data), pk)
    except cc.ChainError as e:
        if a.json:
            print(json.dumps({"ok": False, "bad_index": e.index, "kind": e.kind, "error": str(e)}))
        else:
            c0, c1 = (RED, OFF) if use_colour else ("", "")
            print(f"{c0}CHAIN INVALID: {e}{c1}")
        return 1

    if a.json:
        last = recs[-1]
        print(json.dumps({
            "ok": True, "version": last["version"], "records": len(recs), "boots": last["boot_id"],
            "km": last["dist_mm"] / 1e6, "km_b": last["dist_b_mm"] / 1e6,
            "device_id": last["device_id"].hex() if last["device_id"] else None,
            "key_fingerprint": cc.fingerprint(key), "key_trusted": pk is not None, "warnings": warnings,
            "events": [{"seq": r["seq"], "type": r["name"], "km": r["dist_mm"] / 1e6, "detail": cc.describe(r)}
                       for r in recs if r["name"] in cc.EVENTS],
        }))
        return 0
    for w in warnings:
        print(f"warning: {w}")
    report(recs, use_colour, a.all)
    print(f"key {cc.fingerprint(key)}" + ("" if pk else " (named by GENESIS, not independently trusted)"))
    c0, c1 = (GREEN, OFF) if use_colour else ("", "")
    print(f"{c0}CHAIN OK: {len(recs)} records, every link and signature verified{c1}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
