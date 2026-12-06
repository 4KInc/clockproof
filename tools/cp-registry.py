#!/usr/bin/env python3
"""Clockproof mileage registry: the external anchor that catches rollback.

The chain proves a history was not edited. It cannot prove it is the latest
history: a restored card image is an older chain that is still perfectly valid.
The registry remembers the highest point it has acknowledged for each device
and every record hash it has seen, so an older or diverging chain is caught on
its next upload.

    cp-registry.py [--db FILE] enroll chain.bin [--vin VIN] [--replace]
    cp-registry.py [--db FILE] serve [--host H] [--port P] [--stale SECONDS]
    cp-registry.py [--db FILE] check chain.bin       # classify an export, change nothing
    cp-registry.py [--db FILE] status [--stale SECONDS] [--json]
    cp-registry.py [--db FILE] log [--device ID] [--json]

Enrollment is trust on first enroll: the first chain presented for a device ID
fixes that device's public key (and the chain presented becomes the first
anchor). A chain signed by any other key is then rejected for that device.
Replacing a key (--replace) is an explicit operator action and is logged.

Classifications (docs: README, "Rollback anchoring"):
  OK           continues from the last anchor; the anchor moves to the new head
  ROLLBACK     head seq or odometer lower than an anchored head
  FORK         a record at an anchored seq has a different hash, or the upload
               does not chain from the anchor
  UNKNOWN_KEY  signed by a key that is not enrolled for this device
  INVALID      bad signature under every key offered, or a chain rule broken
  RESEND       upload starts after the anchor (records missing); nothing changes
  NOT_ENROLLED device ID unknown
  STALE        (status only) no upload for longer than the window; not fatal

Wire protocol (TCP, one request per connection):
  "CPUP/1 HELLO <device_id_hex>\\n"                  -> one JSON line
  "CPUP/1 UPLOAD <device_id_hex> <pubkey_hex> <n>\\n" + n*192 record bytes -> one JSON line
"""
import argparse
import json
import os
import socketserver
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cpchain as cc  # noqa: E402

DEFAULT_DB = os.environ.get("CP_REGISTRY_DB", "registry.sqlite")
DEFAULT_PORT = 47210
MAX_UPLOAD = 65536  # records per request; the uplink sends larger backlogs in batches
FLAGGING = ("ROLLBACK", "FORK", "UNKNOWN_KEY")

SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
    device_id TEXT PRIMARY KEY, pubkey TEXT NOT NULL, vin TEXT,
    enrolled_at REAL NOT NULL, last_upload REAL,
    flag TEXT, flag_detail TEXT, flag_time REAL);
CREATE TABLE IF NOT EXISTS records (
    device_id TEXT NOT NULL, seq INTEGER NOT NULL, hash TEXT NOT NULL,
    PRIMARY KEY (device_id, seq));
CREATE TABLE IF NOT EXISTS anchor (
    device_id TEXT PRIMARY KEY, seq INTEGER NOT NULL, boot_id INTEGER NOT NULL,
    dist_mm INTEGER NOT NULL, dist_b_mm INTEGER NOT NULL, hash TEXT NOT NULL,
    raw BLOB NOT NULL, last_anchor INTEGER, time REAL NOT NULL);
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, time REAL NOT NULL, device_id TEXT,
    status TEXT NOT NULL, detail TEXT, first_seq INTEGER, head_seq INTEGER,
    head_km REAL, anchored_seq INTEGER);
"""


def open_db(path):
    db = sqlite3.connect(path, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    return db


def log_decision(db, now, device, res, first=None, head=None):
    db.execute("INSERT INTO decisions (time, device_id, status, detail, first_seq, head_seq, head_km, anchored_seq)"
               " VALUES (?,?,?,?,?,?,?,?)",
               (now, device, res["status"], res.get("detail"), first["seq"] if first else None,
                head["seq"] if head else None, head["dist_mm"] / 1e6 if head else None, res.get("anchored_seq")))
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(now))} {device or '-'} {res['status']}"
    if res.get("detail"):
        line += f": {res['detail']}"
    print(line, flush=True)


def anchor_of(db, device):
    a = db.execute("SELECT * FROM anchor WHERE device_id=?", (device,)).fetchone()
    if a is None:
        return None
    prev = cc.parse(a["raw"])
    prev["_last_anchor"] = a["last_anchor"]
    return a, prev


def set_anchor(db, device, r, now):
    db.execute("INSERT OR REPLACE INTO anchor (device_id, seq, boot_id, dist_mm, dist_b_mm, hash, raw, last_anchor, time)"
               " VALUES (?,?,?,?,?,?,?,?,?)",
               (device, r["seq"], r["boot_id"], r["dist_mm"], r["dist_b_mm"], r["hash"].hex(), r["raw"],
                r.get("_last_anchor"), now))


def store_hashes(db, device, recs):
    db.executemany("INSERT OR IGNORE INTO records (device_id, seq, hash) VALUES (?,?,?)",
                   [(device, r["seq"], r["hash"].hex()) for r in recs])


# ---------------------------------------------------------------- enroll

def enroll(db, data, vin=None, replace=False, now=None):
    now = time.time() if now is None else now
    recs, warnings, key = cc.verify_export(data, None)  # GENESIS names the key: trust on first enroll
    g = recs[0]
    if g["version"] < 2:
        raise SystemExit("format v1 chains carry no device identity and cannot be enrolled")
    dev = g["device_id"].hex()
    if vin is not None and cc.device_id_for(vin) != g["device_id"]:
        raise SystemExit(f"device ID {dev} is not the ID of VIN {vin!r}")
    row = db.execute("SELECT * FROM devices WHERE device_id=?", (dev,)).fetchone()
    if row is not None and row["pubkey"] == key.hex():
        return {"status": "ALREADY_ENROLLED", "device_id": dev}
    if row is not None and not replace:
        res = {"status": "UNKNOWN_KEY", "detail": f"device already enrolled with key {cc.fingerprint(bytes.fromhex(row['pubkey']))}; "
                                                  f"this chain's key is {cc.fingerprint(key)}"}
        log_decision(db, now, dev, res)
        return res
    db.execute("BEGIN")
    if row is not None:
        db.execute("DELETE FROM records WHERE device_id=?", (dev,))
        db.execute("DELETE FROM anchor WHERE device_id=?", (dev,))
        db.execute("DELETE FROM devices WHERE device_id=?", (dev,))
    db.execute("INSERT INTO devices (device_id, pubkey, vin, enrolled_at, last_upload) VALUES (?,?,?,?,?)",
               (dev, key.hex(), vin, now, now))
    store_hashes(db, dev, recs)
    set_anchor(db, dev, recs[-1], now)
    db.execute("COMMIT")
    res = {"status": "ENROLLED" if row is None else "KEY_REPLACED", "device_id": dev,
           "key": cc.fingerprint(key), "anchored_seq": recs[-1]["seq"],
           "detail": f"trust on first enroll; key {cc.fingerprint(key)}, {len(recs)} records anchored"}
    log_decision(db, now, dev, res, recs[0], recs[-1])
    return res


# ---------------------------------------------------------------- classify

def classify(db, device, offered_key, raws, now=None, commit=True):
    """Classify an upload of consecutive records. Returns a result dict."""
    now = time.time() if now is None else now

    def done(res, first=None, head=None):
        res.setdefault("anchored_seq", anchored_seq)
        res["recv_time"] = int(now)
        if commit:
            db.execute("BEGIN")
            db.execute("UPDATE devices SET last_upload=? WHERE device_id=?", (now, device))
            if res["status"] in FLAGGING:
                db.execute("UPDATE devices SET flag=?, flag_detail=?, flag_time=? WHERE device_id=?",
                           (res["status"], res.get("detail"), now, device))
            db.execute("COMMIT")
            log_decision(db, now, device, res, first, head)
        return res

    anchored_seq = None
    dev_row = db.execute("SELECT * FROM devices WHERE device_id=?", (device,)).fetchone()
    if dev_row is None:
        res = {"status": "NOT_ENROLLED", "detail": f"device {device} is not enrolled", "recv_time": int(now)}
        if commit:
            log_decision(db, now, device, res)
        return res
    enrolled = bytes.fromhex(dev_row["pubkey"])
    a_row, anchor = anchor_of(db, device)
    anchored_seq = a_row["seq"]

    if not raws:
        return done({"status": "INVALID", "detail": "empty upload"})
    recs = [cc.parse(r) for r in raws]
    first, head = recs[0], recs[-1]
    if any(r["version"] != 2 or r["device_id"] is None or r["device_id"].hex() != device for r in recs):
        return done({"status": "INVALID", "detail": "records are not all format v2 for this device ID"}, first, head)

    # 1. Signatures: enrolled key, else is it a different key?
    from nacl.exceptions import BadSignatureError
    from nacl.signing import VerifyKey

    def all_verify(key):
        vk = VerifyKey(key)
        try:
            for r in recs:
                vk.verify(r["body"], r["sig"])
            return True
        except BadSignatureError:
            return False

    if not all_verify(enrolled):
        others = {k for k in (offered_key, *(r["prev_hash"] for r in recs if r["type"] == 1)) if k and k != enrolled}
        for k in others:
            if all_verify(k):
                return done({"status": "UNKNOWN_KEY",
                             "detail": f"signed by {cc.fingerprint(k)}, enrolled key is {cc.fingerprint(enrolled)}"},
                            first, head)
        return done({"status": "INVALID", "detail": "signature invalid under the enrolled key"}, first, head)
    for i in range(1, len(recs)):
        if recs[i]["seq"] != recs[i - 1]["seq"] + 1:
            return done({"status": "INVALID", "detail": f"upload is not consecutive at seq {recs[i]['seq']}"}, first, head)

    # 2. Rollback: the device's head is behind what we already anchored.
    if head["seq"] < anchor["seq"] or head["dist_mm"] < anchor["dist_mm"] or head["dist_b_mm"] < anchor["dist_b_mm"]:
        return done({"status": "ROLLBACK",
                     "detail": f"head seq {head['seq']} at {head['dist_mm'] / 1e6:.3f} km is behind the anchor "
                               f"seq {anchor['seq']} at {anchor['dist_mm'] / 1e6:.3f} km"}, first, head)

    # 3. Fork: any record we have seen at this seq with a different hash.
    known = {row["seq"]: row["hash"] for row in db.execute(
        "SELECT seq, hash FROM records WHERE device_id=? AND seq BETWEEN ? AND ?", (device, first["seq"], head["seq"]))}
    for r in recs:
        h = known.get(r["seq"])
        if h is not None and h != r["hash"].hex():
            return done({"status": "FORK", "detail": f"record seq {r['seq']} differs from the one anchored earlier"},
                        first, head)

    # 4. Continuity from the anchor.
    if first["seq"] > anchor["seq"] + 1:
        return done({"status": "RESEND", "detail": f"upload starts at seq {first['seq']}; need {anchor['seq'] + 1}"},
                    first, head)
    new = [r for r in recs if r["seq"] > anchor["seq"]]
    if new and new[0]["prev_hash"] != anchor["hash"]:
        return done({"status": "FORK", "detail": f"seq {new[0]['seq']} does not chain from the anchored seq {anchor['seq']}"},
                    first, head)

    # 5. Chain rules from the anchor onward.
    ck = cc.Checker(enrolled, prev=anchor)
    try:
        checked = [ck.feed(r["raw"]) for r in new]
    except cc.ChainError as e:
        return done({"status": "INVALID", "detail": str(e)}, first, head)

    if commit and checked:
        db.execute("BEGIN")
        store_hashes(db, device, checked)
        set_anchor(db, device, checked[-1], now)
        db.execute("COMMIT")
    new_seq = checked[-1]["seq"] if checked else anchor["seq"]
    return done({"status": "OK", "anchored_seq": new_seq,
                 "detail": f"{len(checked)} new records; anchored seq {new_seq} at {head['dist_mm'] / 1e6:.3f} km"},
                first, head)


def hello(db, device):
    a = db.execute("SELECT seq, hash FROM anchor WHERE device_id=?", (device,)).fetchone()
    if a is None:
        return {"status": "NOT_ENROLLED"}
    d = db.execute("SELECT flag FROM devices WHERE device_id=?", (device,)).fetchone()
    return {"status": "HELLO", "anchored_seq": a["seq"], "anchored_hash": a["hash"], "flag": d["flag"]}


# ---------------------------------------------------------------- status

def status(db, stale_s, now=None):
    now = time.time() if now is None else now
    out = []
    for d in db.execute("SELECT * FROM devices ORDER BY device_id"):
        a = db.execute("SELECT * FROM anchor WHERE device_id=?", (d["device_id"],)).fetchone()
        age = now - (d["last_upload"] or d["enrolled_at"])
        out.append({
            "device_id": d["device_id"], "vin": d["vin"], "key": cc.fingerprint(bytes.fromhex(d["pubkey"])),
            "anchored_seq": a["seq"] if a else None, "anchored_km": a["dist_mm"] / 1e6 if a else None,
            "anchored_km_b": a["dist_b_mm"] / 1e6 if a else None, "anchored_boot": a["boot_id"] if a else None,
            "last_upload_age_s": round(age, 1), "stale": age > stale_s, "flag": d["flag"],
            "flag_detail": d["flag_detail"],
        })
    return out


# ---------------------------------------------------------------- server

class Handler(socketserver.StreamRequestHandler):
    timeout = 30

    def handle(self):
        db = self.server.db
        try:
            line = self.rfile.readline(512).decode("ascii", "replace").split()
            if len(line) >= 3 and line[:2] == ["CPUP/1", "HELLO"]:
                res = hello(db, line[2].lower())
            elif len(line) == 5 and line[:2] == ["CPUP/1", "UPLOAD"]:
                device, key_hex, n = line[2].lower(), line[3], int(line[4])
                if not (0 < n <= MAX_UPLOAD):
                    raise ValueError(f"record count {n} out of range")
                data = self.rfile.read(n * cc.REC)
                if len(data) != n * cc.REC:
                    raise ValueError("short upload")
                raws = [data[i:i + cc.REC] for i in range(0, len(data), cc.REC)]
                res = classify(db, device, bytes.fromhex(key_hex), raws)
            else:
                res = {"status": "BAD_REQUEST"}
        except (ValueError, OSError) as e:
            res = {"status": "BAD_REQUEST", "detail": str(e)}
        self.wfile.write((json.dumps(res) + "\n").encode())


class Server(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True


def make_server(db_path, host, port):
    """A threaded TCP server sharing one SQLite connection behind a lock."""
    import threading
    db = sqlite3.connect(db_path, isolation_level=None, check_same_thread=False)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    lock = threading.Lock()

    class LockedHandler(Handler):
        def handle(self):
            with lock:
                super().handle()

    srv = Server((host, port), LockedHandler)
    srv.db, srv.lock = db, lock
    return srv


def serve(db_path, host, port, stale_s):
    import threading
    srv = make_server(db_path, host, port)

    def stale_watch():
        warned = set()
        while True:
            with srv.lock:
                rows = status(srv.db, stale_s)
            for d in rows:
                if d["stale"] and d["device_id"] not in warned:
                    warned.add(d["device_id"])
                    print(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {d['device_id']} STALE: no upload for "
                          f"{d['last_upload_age_s']:.0f} s (window {stale_s} s)", flush=True)
                elif not d["stale"]:
                    warned.discard(d["device_id"])
            time.sleep(5)
    threading.Thread(target=stale_watch, daemon=True).start()
    print(f"registry listening on {host}:{port}, db {db_path}, stale window {stale_s} s", flush=True)
    srv.serve_forever()


# ---------------------------------------------------------------- cli

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=DEFAULT_DB)
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("enroll")
    e.add_argument("chain")
    e.add_argument("--vin")
    e.add_argument("--replace", action="store_true", help="operator action: replace an enrolled key (logged)")
    s = sub.add_parser("serve")
    s.add_argument("--host", default="0.0.0.0")
    s.add_argument("--port", type=int, default=DEFAULT_PORT)
    s.add_argument("--stale", type=int, default=120, help="seconds without an upload before a device is STALE")
    c = sub.add_parser("check")
    c.add_argument("chain")
    st = sub.add_parser("status")
    st.add_argument("--stale", type=int, default=120)
    st.add_argument("--json", action="store_true")
    lg = sub.add_parser("log")
    lg.add_argument("--device")
    lg.add_argument("--json", action="store_true")
    a = ap.parse_args()

    if a.cmd == "serve":
        serve(a.db, a.host, a.port, a.stale)
        return 0
    db = open_db(a.db)
    if a.cmd == "enroll":
        with open(a.chain, "rb") as f:
            res = enroll(db, f.read(), a.vin, a.replace)
        print(json.dumps(res))
        return 0 if res["status"] in ("ENROLLED", "ALREADY_ENROLLED", "KEY_REPLACED") else 1
    if a.cmd == "check":
        with open(a.chain, "rb") as f:
            key, raws = cc.split_export(f.read())
        if not raws:
            print(json.dumps({"status": "INVALID", "detail": "empty chain"}))
            return 1
        res = classify(db, cc.parse(raws[0])["tail"].hex(), key, raws, commit=False)
        print(json.dumps(res))
        return 0 if res["status"] == "OK" else 1
    if a.cmd == "status":
        rows = status(db, a.stale)
        if a.json:
            print(json.dumps(rows))
        for d in rows if not a.json else []:
            print(f"{d['device_id']}  {d['vin'] or '-':<22} key {d['key']}  anchored seq {d['anchored_seq']} "
                  f"at {d['anchored_km']:.3f} km  last upload {d['last_upload_age_s']:.0f} s ago"
                  f"{'  STALE' if d['stale'] else ''}{'  FLAG ' + d['flag'] if d['flag'] else ''}")
        return 0
    if a.cmd == "log":
        q, args = "SELECT * FROM decisions", ()
        if a.device:
            q, args = q + " WHERE device_id=?", (a.device,)
        rows = [dict(r) for r in db.execute(q + " ORDER BY id", args)]
        if a.json:
            print(json.dumps(rows))
        else:
            for r in rows:
                print(f"{time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(r['time']))} {r['device_id']} "
                      f"{r['status']}: {r['detail'] or ''}")
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
