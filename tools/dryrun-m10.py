#!/usr/bin/env python3
"""M10 card-image rollback DRY-RUN — Mac only, no Pi, no card.

Proves the full M10 timeline end-to-end against the REAL registry server over
TCP (not a direct classify() call): image the card at seq X, drive on and get
anchored to seq Y, restore the image (ROLLBACK), let the restored car keep
driving past the anchor (FORK). Emits the exact fields M10 asks to report.

This is the oracle for the hardware run (tools/demo-rollback.sh + the card dd in
docs/local/m10-card-image.md): the real run must reproduce this ROLLBACK -> FORK
sequence with non-zero km. The registry logic itself is unit-tested
(tools/test_registry.py, 16/16); this exercises the wire protocol and the
report format a human will read on Wednesday.
"""
import importlib.util
import json
import os
import socket
import sys
import tempfile
import threading
import time

TOOLS = os.path.dirname(os.path.abspath(__file__))   # this script lives in tools/
REPO = os.path.dirname(TOOLS)
sys.path.insert(0, TOOLS)

import cpchain as cc  # noqa: E402
from test_verify import build  # noqa: E402
from test_registry import drive  # noqa: E402

spec = importlib.util.spec_from_file_location("cpreg", os.path.join(TOOLS, "cp-registry.py"))
reg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reg)

# build()/body() from test_verify stamp every record with device_id_for("TEST-VIN-1"),
# so the dry-run device uses that VIN (this is synthetic test data, not a real device).
VIN = "TEST-VIN-1"
DEV = cc.device_id_for(VIN).hex()
PORT = 47219  # distinct from the live demo's 47210

X = 10   # seq the card image is taken at (0-based -> 10 records, head seq 9)
Y = 30   # records after driving on (head seq 29)


def raws(export):
    return cc.split_export(export)[1]


def upload_tcp(host, port, device, pubkey_hex, record_bytes, n):
    """Speak CPUP/1 UPLOAD over a real socket, exactly as the Pi uplink does."""
    with socket.create_connection((host, port), timeout=10) as s:
        s.sendall(f"CPUP/1 UPLOAD {device} {pubkey_hex} {n}\n".encode() + record_bytes)
        s.shutdown(socket.SHUT_WR)
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
    return json.loads(buf.decode())


def km(mm):
    return mm / 1e6


def main():
    tmp = tempfile.mkdtemp(prefix="m10-dryrun-")
    dbpath = os.path.join(tmp, "registry.sqlite")

    # --- enroll the device (trust on first contact), anchoring the card-image state (seq X-1)
    db = reg.open_db(dbpath)
    image_chain = build(drive(X), header_key=None)          # GENESIS + (X-1) checkpoints
    res = reg.enroll(db, image_chain, VIN, now=1000)
    assert res["status"] == "ENROLLED", res
    image_head_seq = res["anchored_seq"]
    image_head_km = km(raws(image_chain) and cc.parse(raws(image_chain)[-1])["dist_mm"])
    db.close()

    print("# M10 card-image rollback DRY-RUN  (Mac only; real registry over TCP)")
    print(f"# {time.strftime('%Y-%m-%d %H:%M %Z')}  device {DEV}  vin {VIN}")
    print(f"# port {PORT}  db {dbpath}")
    print()
    print(f"[image] card imaged at seq {image_head_seq}, {image_head_km:.3f} km  (enrolled/anchored)")

    # --- start the REAL server on that db
    srv = reg.make_server(dbpath, "127.0.0.1", PORT)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        full = build(drive(Y))                               # drive on to seq Y-1
        restored = build(drive(X))                           # the restored older copy (head seq X-1)
        # Restored car keeps driving: seq 0..X-1 are the genuine imaged records
        # (identical to what was anchored up to there), but seq X.. are re-driven
        # fresh, so their timestamps/hashes differ from the anchored history.
        # The fork therefore surfaces at seq X (just past the image point).
        redriven = drive(Y + 5)
        for k in range(X, len(redriven)):
            redriven[k] = dict(redriven[k], mono=10_000 + k)  # fresh timestamps on the re-drive
        forked = build(redriven)
        pk_hex = bytes(reg.SK.verify_key).hex() if hasattr(reg, "SK") else None
        # build() signs with SigningKey(bytes(range(32))); its pubkey:
        from nacl.signing import SigningKey
        pk_hex = bytes(SigningKey(bytes(range(32))).verify_key).hex()

        def up(label, chain, note):
            rs = raws(chain)
            t0 = time.perf_counter()
            r = upload_tcp("127.0.0.1", PORT, DEV, pk_hex, b"".join(rs), len(rs))
            dt_ms = (time.perf_counter() - t0) * 1e3
            head = cc.parse(rs[-1])
            print(f"[{label}] upload head seq {head['seq']} {km(head['dist_mm']):.3f} km"
                  f"  -> {r['status']}  ({dt_ms:.1f} ms)   {note}")
            print(f"         detail: {r.get('detail','')}")
            return r

        print()
        r_drive = up("drive", full, "car drove on; anchor should advance")
        assert r_drive["status"] == "OK", r_drive
        anchored_seq, anchored_km = r_drive["anchored_seq"], km(cc.parse(raws(full)[-1])["dist_mm"])

        r_roll = up("restore", restored, "image written back; FIRST report")
        assert r_roll["status"] == "ROLLBACK", r_roll

        r_fork = up("fork", forked, "restored car writes past the anchor")
        assert r_fork["status"] == "FORK", r_fork

    finally:
        srv.shutdown()

    # --- the M10 report
    print()
    print("=" * 68)
    print("M10 RESULT (dry-run): ROLLBACK then FORK, as required.")
    print(f"  image taken at     : seq {image_head_seq}  {image_head_km:.3f} km")
    print(f"  drove/anchored to  : seq {anchored_seq}  {anchored_km:.3f} km")
    print(f"  ROLLBACK flagged at: first report after restore (head seq {X-1} < anchor {anchored_seq})")
    print(f"  FORK flagged at    : {r_fork.get('detail','')}")
    print( "  time boot->flag    : N/A in sim (one TCP round-trip, ms); on hardware it")
    print( "                       is one uplink interval after boot (demo 10 s, default 30 s)")
    print("=" * 68)
    print("\nAll asserts passed: the real registry flagged OK -> ROLLBACK -> FORK over TCP.")


if __name__ == "__main__":
    main()
