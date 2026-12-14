#!/usr/bin/env python3
"""Every results-backed number the README states, recomputed from its file.

    .venv/bin/python tools/cp-claims.py          check: exit 1 if any claim's text is missing from its document
    .venv/bin/python tools/cp-claims.py --map    print the claim -> evidence table

Each claim is the exact text a document must contain, rebuilt from the results
file behind it, so a document that drifts from its data -- or data replaced by a
re-run -- fails `make host-test`. Numbers stated without a results file are
listed in UNBACKED with where they were recorded; they are not checked.

Coverage: Step 5 (full card-image rollback / fork / restore), the pinned
registry fingerprint, and the M-series rig milestones (M5 blocker switch, M6
both-feeds IMU rule, M7 power pull, M9 scaled feed) — every figure recomputed
from its results file (the signed chains, the rig report tables, the IMU
recordings README) and checked against the README.
"""
import glob
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import cpchain as cc  # noqa: E402

STEP5 = "results/rig/step5-rollback-fork-20261213-115918"


def rpath(*p):
    return os.path.join(ROOT, *p)


def load_json(f):
    with open(rpath(f)) as h:
        return json.load(h)


def export_recs(f):
    """Parse a chain export file; return the full list of parsed records."""
    _, recs = cc.split_export(open(rpath(f), "rb").read())
    return [cc.parse(r) for r in recs]


def export_head(f):
    """Parse a chain export; return (record count, head record)."""
    rs = export_recs(f)
    return len(rs), rs[-1]


def table_rows(path, pattern):
    """Return the regex matches for every line of a report table matching pattern."""
    return [m for m in (re.match(pattern, ln) for ln in open(rpath(path))) if m]


# (document, claim, results file(s), the exact text the document must contain)
CLAIMS = []


def claim(doc, what, files, text):
    CLAIMS.append((doc, what, files if isinstance(files, list) else [files], text))


# --- pinned registry fingerprint, recomputed from the pinned key ---
FP = cc.fingerprint(open(rpath("examples/registry.pub"), "rb").read())
claim("README.md", "pinned registry fingerprint", "examples/registry.pub", FP)

# --- Step 5 verdicts, from the three offline certificates ---
rb_v = load_json(f"{STEP5}/rollback-verdict.json")
fk_v = load_json(f"{STEP5}/fork-verdict.json")
rs_v = load_json(f"{STEP5}/5.5-resumed-verdict.json")
claim("README.md", "step5 rollback verdict", f"{STEP5}/rollback-verdict.json", f"→ `{rb_v['verdict']}`")
claim("README.md", "step5 fork verdict", f"{STEP5}/fork-verdict.json", f"→ `{fk_v['verdict']}`")
claim("README.md", "step5 resume verdict", f"{STEP5}/5.5-resumed-verdict.json", f"certificate `{rs_v['verdict']}`")

# --- refused-upload counts (per-upload, from the registry's signed incident history) ---
inc = (rs_v.get("receipts") or {}).get("incidents") or {}
claim("README.md", "step5 refused-upload counts", f"{STEP5}/5.5-resumed-verdict.json",
      f"{inc['rollback_count']} `ROLLBACK` and {inc['fork_count']} `FORK` refused uploads")

# --- odometer, recomputed from the resumed chain's head ---
_, b_head = export_head(f"{STEP5}/B-resumed-export.bin")
claim("README.md", "step5 odometer", f"{STEP5}/B-resumed-export.bin", f"{b_head['dist_mm'] / 1e6:.3f} km")

# --- device id, recomputed from the chain export ---
dev = b_head["device_id"].hex()
claim("README.md", "step5 device id", f"{STEP5}/B-resumed-export.bin", f"device `{dev[:8]}…`")

# --- forked chain: internally valid yet rejected; record count from the export, verdict from the verify log ---
n_fork, _ = export_head(f"{STEP5}/A-forked-export.bin")
verify_txt = open(rpath(f"{STEP5}/5.4-forked-chain-verify.txt")).read()
assert "CHAIN OK" in verify_txt, "5.4 forked-chain verify no longer says CHAIN OK"
claim("README.md", "step5 forked chain internally valid", [f"{STEP5}/A-forked-export.bin", f"{STEP5}/5.4-forked-chain-verify.txt"],
      f"`CHAIN OK`, {n_fork:,} records")

# --- imaged heads of card A and card B, from the image-verify record ---
imgB = open(rpath(f"{STEP5}/cardB-image-verify.txt")).read()
b_seq = re.search(r"head seq (\d+)", imgB).group(1)
a_seq = re.search(r"A was (\d+)", imgB).group(1)
claim("README.md", "step5 card B imaged head", f"{STEP5}/cardB-image-verify.txt", f"head seq {b_seq}")
claim("README.md", "step5 card A imaged head", f"{STEP5}/cardB-image-verify.txt", f"head {a_seq}")

# Consistency guard: the pinned fingerprint in every Step 5 certificate equals the recomputed one.
for f in ("rollback-verdict.json", "fork-verdict.json", "5.5-resumed-verdict.json"):
    got = ((load_json(f"{STEP5}/{f}").get("receipts") or {}).get("pinned_fingerprint"))
    assert got == FP, f"{f} pinned_fingerprint {got} != recomputed {FP}"

# ---- M-series rig milestones, recomputed from their results files ----
M5, M6F, M6R = "results/rig/m5-20261209-195257", "results/rig/m6-20261210-fires", "results/rig/m6-20261210-recordings"
M7, M9 = "results/rig/m7-20261209-232958", "results/rig/m9-20261208-233001"

# M5 — blocker switch: trial table (trial seq latency a-tick-ms b-ticks mm result)
m5 = table_rows(f"{M5}/report.txt", r"\s*(\d+)\s+\d+\s+([\d.]+)\s+\S+\s+\d+\s+\d+\s+(PASS|FAIL)")
assert m5, "M5 trial rows not parsed"
m5_lat = [float(m.group(2)) for m in m5]
m5_pass = sum(1 for m in m5 if m.group(3) == "PASS")
claim("README.md", "M5 blocker-switch trials", f"{M5}/report.txt", f"{m5_pass}/{len(m5)} trials")
claim("README.md", "M5 blocker latency range", f"{M5}/report.txt", f"latency {min(m5_lat):.2f}-{max(m5_lat):.2f} s")
m5t = re.search(r"A (\d+) ticks, B (\d+) ticks", open(rpath(f"{M5}/report.txt")).read())
assert m5t and m5t.group(1) == m5t.group(2), "M5 normal-leg A/B ticks missing or unequal"
claim("README.md", "M5 normal-leg ticks", f"{M5}/report.txt", f"A = B = {int(m5t.group(1)):,} ticks")

# M6 — both-feeds IMU rule: chain figures recomputed from the signed chain, model metrics from the recordings README
m6recs = export_recs(f"{M6F}/chain.bin")
m6_bs2 = sum(1 for r in m6recs if r["name"] == "BLOCKER_SUSPECT" and r["aux"] == 2)
claim("README.md", "M6 signed chain length", f"{M6F}/chain.bin", f"{len(m6recs):,} records")
claim("README.md", "M6 both-feeds fires", f"{M6F}/chain.bin", f"{m6_bs2} `BLOCKER_SUSPECT{{2}}`")
m6meta = open(rpath(f"{M6R}/README.txt")).read()
m6_acc = re.search(r"accuracy (0\.\d+)", m6meta).group(1)
m6_bad, m6_tot = re.search(r"(\d+)/(\d+) still", m6meta).groups()
claim("README.md", "M6 held-out accuracy", f"{M6R}/README.txt", f"held-out accuracy {m6_acc}")
claim("README.md", "M6 still-window false positives", f"{M6R}/README.txt", f"{m6_bad} of {m6_tot} still windows")
nc = {p: len(glob.glob(os.path.join(ROOT, M6R, f"{p}-*.csv"))) for p in ("motor", "still", "tapped", "carried")}
claim("README.md", "M6 training recordings", M6R, f"{nc['motor']} motor, {nc['still']} still, {nc['tapped']} tapped, {nc['carried']} carried")

# M7 — power pull: pull table (pull reported durable powerloss loss-m allowed-m speed result)
m7 = table_rows(f"{M7}/report.txt", r"\s*(\d+)\s+\d+\s+\d+\s+\d+\s+([\d.]+)\s+[\d.]+\s+[\d.]+\s+(PASS|FAIL)")
assert m7, "M7 pull rows not parsed"
m7_loss = [float(m.group(2)) for m in m7]
m7_pass = sum(1 for m in m7 if m.group(3) == "PASS")
claim("README.md", "M7 power-pull count", f"{M7}/report.txt", f"{len(m7)} hard USB-C power pulls")
claim("README.md", "M7 metres-lost range", f"{M7}/report.txt", f"metres lost {min(m7_loss):.2f}-{max(m7_loss):.2f} m")
claim("README.md", "M7 pulls passed", f"{M7}/report.txt", f"{m7_pass}/{len(m7)}")

# M9 — scaled feed: setting table (k hz runs det latency-lo-hi ratio not-counted-mm ...)
m9 = table_rows(f"{M9}/report.txt", r"(k[\d.]+)\s+hz\d+\s+\d+\s+(\d+/\d+)\s+([\d.]+)-([\d.]+)\s+[\d.]+\s+\+-([\d.]+) mm")
assert m9, "M9 setting rows not parsed"
assert all(m.group(2) == "10/10" for m in m9), "M9: not every setting is 10/10"
assert all(float(m.group(5)) == 0.0 for m in m9), "M9: a setting counted non-zero metres"
m9_ks = []
for m in m9:
    k = m.group(1)[1:]
    if k not in m9_ks:
        m9_ks.append(k)
m9_lo = min(float(m.group(3)) for m in m9)
m9_hi = max(float(m.group(4)) for m in m9)
claim("README.md", "M9 scaled-feed ratios", f"{M9}/report.txt", "/".join(m9_ks))
claim("README.md", "M9 per-setting detection", f"{M9}/report.txt", "10/10 per setting")
claim("README.md", "M9 detection latency range", f"{M9}/report.txt", f"latency {m9_lo:.2f}-{m9_hi:.2f} s")
claim("README.md", "M9 metres not counted", f"{M9}/report.txt", "±0 mm")

# ---- overnight at-rest soak: the exported bundle verifies, every anchor ----
SOAK = "results/rig/soak-at-rest-20261214"
import time as _time  # noqa: E402


def _soak_res():
    """Verify the soak bundle offline: return (recs, verify-result dict)."""
    recs, _, _ = cc.verify_export(open(rpath(f"{SOAK}/soak.bin"), "rb").read(), None)
    sidecar = open(rpath(f"{SOAK}/soak.receipts"), "rb").read()
    stmt = open(rpath(f"{SOAK}/soak.statement"), "rb").read()
    reg = open(rpath("examples/registry.pub"), "rb").read()
    if len(reg) != 32:
        reg = bytes.fromhex(reg.decode("ascii", "replace").strip())
    # max_age huge so the claim tests the signatures, not the statement's freshness
    res = cc.verify_anchors(recs, sidecar, stmt, reg, 10 ** 12, int(_time.time()), 300)
    return recs, res


_soak_recs, _soak = _soak_res()
_soak_anch = [a for a in _soak["anchors"] if a["verdict"] == "VERIFIED"]
_soak_bad = [a for a in _soak["anchors"]
             if a["verdict"] not in ("VERIFIED", "orphan receipt (harmless)", "duplicate receipt (harmless)")]
assert not _soak_bad, f"soak bundle has non-verified anchors: {_soak_bad}"
claim("README.md", "soak anchors all verified", [f"{SOAK}/soak.bin", f"{SOAK}/soak.receipts", f"{SOAK}/soak.statement"],
      f"{len(_soak_anch)} anchors, all `VERIFIED`")
# odometer held at rest across the whole soak (head and every ANCHORED record equal)
_soak_head_km = _soak_recs[-1]["dist_mm"] / 1e6
assert all(r["dist_mm"] == _soak_recs[-1]["dist_mm"] for r in _soak_recs if r["name"] == "ANCHORED"), \
    "soak: an ANCHORED record is off the held odometer"
claim("README.md", "soak odometer held", f"{SOAK}/soak.bin", f"odometer held at {_soak_head_km:.3f} km")
# the Step 5 incident counts are still carried in the signed head statement
_si = _soak["statement"]["incidents"]
claim("README.md", "soak incidents persisted", f"{SOAK}/soak.statement",
      f"{_si['rollback_count']}/{_si['fork_count']} incident counts")

# ---- Step 5 reproduced on camera (step5-video) + M5/M7 re-takes (See it run) ----
STEP5V = "results/rig/step5-video-20261214-104908"
M5V = "results/rig/m5-20261214-145553"
M7V = "results/rig/m7-20261214-155038"

# the three filmed verdicts, recomputed from the exported chains + the bundle verdicts
_rbn, _rbh = export_head(f"{STEP5V}/A-rollback-export.bin")
_rbj = load_json(f"{STEP5V}/rollback-verify.json")
assert _rbj["statement"]["verdict"] == "ROLLBACK", "step5-video rollback not ROLLBACK"
claim("README.md", "step5-video rollback", [f"{STEP5V}/A-rollback-export.bin", f"{STEP5V}/rollback-verify.json"],
      f"head seq {_rbh['seq']} behind the anchored seq {_rbj['statement']['anchored_seq']}")

_fkn, _fkh = export_head(f"{STEP5V}/A-forked-export.bin")
_fkj = load_json(f"{STEP5V}/fork-verify.json")
assert _fkj["statement"]["verdict"] == "FORK" and _fkj["ok"], "step5-video fork not FORK/CHAIN OK"
claim("README.md", "step5-video fork", [f"{STEP5V}/A-forked-export.bin", f"{STEP5V}/fork-verify.json"],
      f"`CHAIN OK`, {_fkn:,} records")

_rsn, _rsh = export_head(f"{STEP5V}/G-resumed-export.bin")
_rsj = load_json(f"{STEP5V}/resumed-verify.json")
assert _rsj["overall"] == "VERIFIED", "step5-video resume not VERIFIED"
claim("README.md", "step5-video verified", [f"{STEP5V}/G-resumed-export.bin", f"{STEP5V}/resumed-verify.json"],
      f"`VERIFIED` at {_rsh['dist_mm'] / 1e6:.3f} km, {_rsn:,} records")

# M5 re-take: blocker-switch trial table
_m5v = table_rows(f"{M5V}/report.txt", r"\s*(\d+)\s+\d+\s+([\d.]+)\s+\S+\s+\d+\s+\d+\s+(PASS|FAIL)")
_m5v_pass = sum(1 for m in _m5v if m.group(3) == "PASS")
_m5v_lat = [float(m.group(2)) for m in _m5v]
claim("README.md", "M5 re-take trials", f"{M5V}/report.txt", f"`BLOCKER_SUSPECT` {_m5v_pass}/{len(_m5v)}")
claim("README.md", "M5 re-take latency", f"{M5V}/report.txt", f"latency {min(_m5v_lat):.2f}-{max(_m5v_lat):.2f} s")

# M7 re-take: power-pull table
_m7v = table_rows(f"{M7V}/report.txt", r"\s*(\d+)\s+\d+\s+\d+\s+\d+\s+([\d.]+)\s+[\d.]+\s+[\d.]+\s+(PASS|FAIL)")
_m7v_pass = sum(1 for m in _m7v if m.group(3) == "PASS")
_m7v_loss = [float(m.group(2)) for m in _m7v]
claim("README.md", "M7 re-take pulls", f"{M7V}/report.txt", f"one `POWERLOSS` per pull, {_m7v_pass}/{len(_m7v)}")
claim("README.md", "M7 re-take loss", f"{M7V}/report.txt", f"metres lost {min(_m7v_loss):.2f}-{max(_m7v_loss):.2f} m")

# Stated, with no results file behind them (where each was recorded):
UNBACKED = [
    ("README.md", "card B's head record sha256 at imaging time",
     "not captured at imaging; the restored head hash is recorded post-restore in "
     "results/rig/step5-rollback-fork-20261213-115918/5.5-RESUME-PASS.md, and the binding identity check is the OK+VERIFIED upload"),
]

# Have results files but not recomputed here yet (documented follow-up, not checked):
NOT_YET_RECOMPUTED = []


def main():
    docs, bad = {}, 0
    for doc, what, files, text in CLAIMS:
        docs.setdefault(doc, open(rpath(doc)).read())
        if text not in docs[doc]:
            print(f"MISMATCH {doc}: {what}\n  expected: {text!r}\n  from: {', '.join(files)}")
            bad += 1
    if "--map" in sys.argv:
        print("| Document | Claim | Results file | Checked text |\n|---|---|---|---|")
        for doc, what, files, text in CLAIMS:
            print(f"| {doc} | {what} | {', '.join(f'`{f}`' for f in files)} | `{text.replace('|', '/')[:90]}` |")
        return 1 if bad else 0
    for doc, what, where in UNBACKED:
        print(f"unbacked {doc}: {what} ({where})")
    for what, where in NOT_YET_RECOMPUTED:
        print(f"not-yet-recomputed {what} ({where})")
    print(f"claims: {len(CLAIMS) - bad} of {len(CLAIMS)} match their results files; "
          f"{len(UNBACKED)} stated without one; {len(NOT_YET_RECOMPUTED)} backed figures not recomputed yet")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
