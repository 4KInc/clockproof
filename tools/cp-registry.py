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
    cp-registry.py [--db FILE] keygen [--out PATH] [--seed-file FILE]
    cp-registry.py [--db FILE] issue-statement DEVICE_ID [-o FILE]
    cp-registry.py [--db FILE] export-bundle DEVICE_ID OUT_PREFIX

The registry signs with its own ed25519 key, <db-dir>/registry.key (32-byte seed,
mode 0600, never committed; `serve` creates it on first use). Every OK upload
returns a signed receipt; issue-statement signs the current head plus the device's
incident history (ROLLBACK, FORK, refused re-enrollment). examples/registry.pub is
the public half of a real keygen run; production deployments run their own keygen.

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
import cpreceipt as cr  # noqa: E402

DEFAULT_DB = os.environ.get("CP_REGISTRY_DB", "registry.sqlite")
DEFAULT_PORT = 47210
MAX_UPLOAD = 65536  # records per request; the uplink sends larger backlogs in batches
FLAGGING = ("ROLLBACK", "FORK", "UNKNOWN_KEY")

SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
    device_id TEXT PRIMARY KEY, pubkey TEXT NOT NULL, vin TEXT,
    enrolled_at REAL NOT NULL, last_upload REAL,
    flag TEXT, flag_detail TEXT, flag_time REAL,
    method TEXT);  -- "vin" (VIN presented and matched) or "vin_hash" (VIN not presented)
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
CREATE TABLE IF NOT EXISTS receipts (
    device_id TEXT NOT NULL, seq INTEGER NOT NULL, entry BLOB NOT NULL,
    PRIMARY KEY (device_id, seq));
"""


def open_db(path):
    db = sqlite3.connect(path, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    # Migrate a database created before the method column existed.
    if "method" not in {r["name"] for r in db.execute("PRAGMA table_info(devices)")}:
        db.execute("ALTER TABLE devices ADD COLUMN method TEXT")
    return db


# ---------------------------------------------------------------- registry key

KEY_NAME = "registry.key"
INCIDENTS = ("ROLLBACK", "FORK", "REENROLL_REFUSED")


def keygen(path, seed=None):
    """Load the ed25519 seed at path, or create it (0600) from seed / os.urandom. Returns a SigningKey."""
    from nacl.signing import SigningKey
    if not os.path.exists(path):
        seed = os.urandom(32) if seed is None else seed
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(seed)
    with open(path, "rb") as f:
        data = f.read()
    if len(data) != 32:
        raise SystemExit(f"{path} is not a 32-byte ed25519 seed")
    return SigningKey(data)


def db_dir(db):
    for _, name, file in db.execute("PRAGMA database_list"):
        if name == "main" and file:
            return os.path.dirname(os.path.abspath(file))
    raise SystemExit("registry key needs an on-disk database")


def registry_key(db):
    return keygen(os.path.join(db_dir(db), KEY_NAME))


def build_receipt(db, sk, device, now):
    """Sign a receipt for the device's current anchor, store it, return (entry, key_id, pub)."""
    a = db.execute("SELECT * FROM anchor WHERE device_id=?", (device,)).fetchone()
    pub = bytes(sk.verify_key)
    R = cr.pack_receipt(dict(status=1, anchored_seq=a["seq"], recv_time=int(now), km_a_mm=a["dist_mm"],
                             km_b_mm=a["dist_b_mm"], device_id=bytes.fromhex(device),
                             head_hash=bytes.fromhex(a["hash"]), key_id=cr.regkey_id(pub)))
    entry = R + cr.sign_receipt(sk, R) + pub
    db.execute("INSERT OR REPLACE INTO receipts (device_id, seq, entry) VALUES (?,?,?)", (device, a["seq"], entry))
    return entry, cr.regkey_id(pub), pub


def issue_statement(db, device, now=None):
    """Signed head statement S||sig (184 B): current anchor plus incident history from the decisions log."""
    now = time.time() if now is None else now
    a = db.execute("SELECT * FROM anchor WHERE device_id=?", (device,)).fetchone()
    if a is None:
        raise SystemExit(f"device {device} is not enrolled")
    d = db.execute("SELECT method FROM devices WHERE device_id=?", (device,)).fetchone()
    enroll_method = 1 if d and d["method"] == "vin_hash" else 0
    sk = registry_key(db)
    pub = bytes(sk.verify_key)
    n = {s: c for s, c in db.execute("SELECT status, COUNT(*) FROM decisions WHERE device_id=? GROUP BY status", (device,))}
    last = db.execute("SELECT MAX(time) FROM decisions WHERE device_id=? AND status IN (?,?,?)",
                      (device, *INCIDENTS)).fetchone()[0]
    S = cr.pack_statement(dict(device_id=bytes.fromhex(device), anchored_seq=a["seq"],
                               head_hash=bytes.fromhex(a["hash"]), km_a_mm=a["dist_mm"], km_b_mm=a["dist_b_mm"],
                               issued_time=int(now), rollback_count=n.get("ROLLBACK", 0),
                               fork_count=n.get("FORK", 0), latest_incident_time=int(last or 0),
                               key_id=cr.regkey_id(pub), enroll_method=enroll_method))
    return S + cr.sign_statement(sk, S)


def export_bundle(db, device, prefix, now=None):
    statement = issue_statement(db, device, now)
    entries = [r["entry"] for r in db.execute("SELECT entry FROM receipts WHERE device_id=? ORDER BY seq", (device,))]
    with open(prefix + ".receipts", "wb") as f:
        f.write(b"".join(entries))
    with open(prefix + ".statement", "wb") as f:
        f.write(statement)
    return len(entries)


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

def enroll(db, data, vin=None, replace=False, now=None, vin_hash=None):
    now = time.time() if now is None else now
    recs, warnings, key = cc.verify_export(data, None)  # GENESIS names the key: trust on first enroll
    g = recs[0]
    if g["version"] < 2:
        raise SystemExit("format v1 chains carry no device identity and cannot be enrolled")
    dev = g["device_id"].hex()
    if vin is not None and vin_hash is not None:
        raise SystemExit("give either --vin or --vin-hash, not both")
    if vin is not None and cc.device_id_for(vin) != g["device_id"]:
        raise SystemExit(f"device ID {dev} is not the ID of VIN {vin!r}")
    # The hash is always read from GENESIS; --vin-hash is the operator's assertion
    # of what it must be, and enrolment is refused if the two disagree.
    if vin_hash is not None:
        try:
            asserted = bytes.fromhex(vin_hash)
        except ValueError:
            raise SystemExit(f"--vin-hash is not hex: {vin_hash!r}")
        if asserted != g["device_id"]:
            raise SystemExit(f"--vin-hash {vin_hash} does not match this chain's device ID {dev}")
    method = "vin" if vin is not None else "vin_hash"
    row = db.execute("SELECT * FROM devices WHERE device_id=?", (dev,)).fetchone()
    if row is not None and row["pubkey"] == key.hex():
        return {"status": "ALREADY_ENROLLED", "device_id": dev}
    if row is not None and not replace:
        res = {"status": "UNKNOWN_KEY", "detail": f"device already enrolled with key {cc.fingerprint(bytes.fromhex(row['pubkey']))}; "
                                                  f"this chain's key is {cc.fingerprint(key)}"}
        log_decision(db, now, dev, dict(res, status="REENROLL_REFUSED"))  # an incident on the device's record
        return res
    db.execute("BEGIN")
    if row is not None:
        db.execute("DELETE FROM records WHERE device_id=?", (dev,))
        db.execute("DELETE FROM anchor WHERE device_id=?", (dev,))
        db.execute("DELETE FROM devices WHERE device_id=?", (dev,))
    db.execute("INSERT INTO devices (device_id, pubkey, vin, enrolled_at, last_upload, method) VALUES (?,?,?,?,?,?)",
               (dev, key.hex(), vin, now, now, method))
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
            if res["status"] == "OK":
                entry, kid, pub = build_receipt(db, registry_key(db), device, now)
                res.update(receipt=entry.hex(), key_id=kid.hex(), registry_pubkey=pub.hex())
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
    registry_key(db)  # create on first serve; fingerprint is logged by serve()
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
    eg = e.add_mutually_exclusive_group()
    eg.add_argument("--vin", help="VIN to check against the chain's device ID (records method=vin)")
    eg.add_argument("--vin-hash", dest="vin_hash",
                    help="expected device ID hex, cross-checked against GENESIS; enrol without the VIN "
                         "(records method=vin_hash; the statement and certificate say VIN not presented)")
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
    k = sub.add_parser("keygen", help="load or create the registry signing key; print its public key")
    k.add_argument("--out", help="key file (default: registry.key beside the database)")
    k.add_argument("--seed-file", help="32-byte seed to use instead of fresh randomness (tests only)")
    i = sub.add_parser("issue-statement")
    i.add_argument("device")
    i.add_argument("-o", "--output")
    x = sub.add_parser("export-bundle")
    x.add_argument("device")
    x.add_argument("prefix")
    a = ap.parse_args()

    if a.cmd == "serve":
        serve(a.db, a.host, a.port, a.stale)
        return 0
    db = open_db(a.db)
    if a.cmd == "keygen":
        seed = None
        if a.seed_file:
            with open(a.seed_file, "rb") as f:
                seed = f.read()
        pub = bytes(keygen(a.out or os.path.join(db_dir(db), KEY_NAME), seed).verify_key)
        print(json.dumps({"pubkey": pub.hex(), "key_id": cr.regkey_id(pub).hex(), "fingerprint": cc.fingerprint(pub)}))
        return 0
    if a.cmd == "issue-statement":
        out = issue_statement(db, a.device.lower())
        if a.output:
            with open(a.output, "wb") as f:
                f.write(out)
        else:
            print(out.hex())
        return 0
    if a.cmd == "export-bundle":
        n = export_bundle(db, a.device.lower(), a.prefix)
        print(f"{n} receipts, statement written to {a.prefix}.receipts / {a.prefix}.statement")
        return 0
    if a.cmd == "enroll":
        with open(a.chain, "rb") as f:
            res = enroll(db, f.read(), a.vin, a.replace, vin_hash=a.vin_hash)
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
