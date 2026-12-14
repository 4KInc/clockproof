#!/usr/bin/env python3
"""Every results-backed number the README states, recomputed from its file.

    .venv/bin/python tools/cp-claims.py          check: exit 1 if any claim's text is missing from its document
    .venv/bin/python tools/cp-claims.py --map    print the claim -> evidence table

Each claim is the exact text a document must contain, rebuilt from the results
file behind it, so a document that drifts from its data -- or data replaced by a
re-run -- fails `make host-test`. Numbers stated without a results file are
listed in UNBACKED with where they were recorded; they are not checked.

Coverage so far: Step 5 (full card-image rollback / fork / restore) and the
pinned registry fingerprint, all recomputed from
results/rig/step5-rollback-fork-20261213-115918/ and examples/registry.pub.
The M-series rig figures (M5/M6/M7/M9, the M6 IMU) have results files too; they
are a documented follow-up and are listed under NOT_YET_RECOMPUTED, not checked.
"""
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


def export_head(f):
    """Parse a raw chain export; return (record count, head record)."""
    _, recs = cc.split_export(open(rpath(f), "rb").read())
    rs = [cc.parse(r) for r in recs]
    return len(rs), rs[-1]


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

# Stated, with no results file behind them (where each was recorded):
UNBACKED = [
    ("README.md", "card B's head record sha256 at imaging time",
     "not captured at imaging; the restored head hash is recorded post-restore in "
     "results/rig/step5-rollback-fork-20261213-115918/5.5-RESUME-PASS.md, and the binding identity check is the OK+VERIFIED upload"),
]

# Have results files but not recomputed here yet (documented follow-up, not checked):
NOT_YET_RECOMPUTED = [
    ("M5 blocker switch", "results/rig/m5-20261209-195257/report.txt"),
    ("M6 both-feeds IMU", "results/rig/m6-20261210-fires/report.txt"),
    ("M7 power pull", "results/rig/m7-20261209-232958/report.txt"),
    ("M9 scaled feed", "results/rig/m9-20261208-233001/report.txt"),
]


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
